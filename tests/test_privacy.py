"""Tests for HMAC pseudonymization, date shifting, leap-day rule, age capping, and temp cleanup."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import duckdb
import pytest

from pipeline.clean import (
    CleaningStats,
    clean_conditions,
    clean_medications,
    clean_patients,
    iter_clean_observations,
)
from pipeline.guard import unguarded_research_count
from pipeline.privacy import (
    build_clean_duckdb,
    capped_age_at,
    load_or_create_key,
    patient_date_offset_days,
    private_duckdb_temp_dir,
    pseudonymize_id,
)
from tests.fixtures import write_csv_folder


def test_pseudonym_and_nonzero_offset_are_deterministic() -> None:
    key = b"\xab" * 32
    p1 = pseudonymize_id("RAW-123", key)
    p2 = pseudonymize_id("RAW-123", key)
    p3 = pseudonymize_id("RAW-124", key)
    assert p1 == p2
    assert p1 != p3
    assert "RAW-123" not in p1

    for i in range(200):
        off = patient_date_offset_days(f"PAT-{i}", key)
        assert off != 0
        assert -365 <= off <= 365
        assert off == patient_date_offset_days(f"PAT-{i}", key)


def test_key_persists_once_created(tmp_path: Path) -> None:
    key_path = tmp_path / "state" / "hmac.key"
    k1 = load_or_create_key(key_path)
    k2 = load_or_create_key(key_path)
    assert k1 == k2
    assert len(k1) == 32


def test_leap_day_birthday_and_age_cap_unchanged_by_shifting(tmp_path: Path) -> None:
    assert capped_age_at(date(2000, 2, 29), date(2018, 2, 28)) == 17
    assert capped_age_at(date(2000, 2, 29), date(2018, 3, 1)) == 18
    assert capped_age_at(date(1920, 1, 1), date(2020, 1, 1)) == 90

    data_dir = tmp_path / "leap"
    write_csv_folder(
        data_dir,
        patients=[
            ["LEAP_BEFORE", "2000-02-29", "", "", "", "", "L", "Before", "1 St", "F"],
            ["LEAP_ON", "2000-02-29", "", "", "", "", "L", "On", "2 St", "F"],
            ["SENIOR_92", "1928-01-01", "", "", "", "", "S", "Cap", "3 St", "M"],
        ],
        conditions=[
            ["2017-01-01", "", "LEAP_BEFORE", "44054006", "Diabetes"],
            ["2017-01-01", "", "LEAP_ON", "44054006", "Diabetes"],
            ["2019-01-01", "", "SENIOR_92", "44054006", "Diabetes"],
        ],
        medications=[
            ["2018-02-28", "", "LEAP_BEFORE", "1", "metformin 500 mg"],
            ["2018-03-01", "", "LEAP_ON", "1", "metformin 500 mg"],
            ["2020-01-01", "", "SENIOR_92", "1", "metformin 500 mg"],
        ],
        observations=[
            ["2018-03-10", "LEAP_BEFORE", "4548-4", "HbA1c", "6.5", "%", "numeric"],
            ["2018-03-02", "LEAP_ON", "4548-4", "HbA1c", "6.5", "%", "numeric"],
            ["2020-02-01", "SENIOR_92", "4548-4", "HbA1c", "6.5", "%", "numeric"],
        ],
    )

    counts: list[int] = []
    for shifted in (False, True):
        stats = CleaningStats()
        as_of = date(2026, 12, 31)
        patients, _ = clean_patients(data_dir / "patients.csv", as_of, stats)
        conditions = clean_conditions(data_dir / "conditions.csv", patients, as_of, stats)
        medications = clean_medications(data_dir / "medications.csv", patients, as_of, stats)
        obs = iter_clean_observations(data_dir / "observations.csv", patients, as_of, stats)
        db = tmp_path / f"db_{shifted}.duckdb"
        build_clean_duckdb(
            db, patients, conditions, medications, obs, b"\x05" * 32, "ds", as_of, shifted
        )
        counts.append(unguarded_research_count(db))

        con = duckdb.connect(str(db), read_only=True)
        try:
            # Verify no birth or death date columns exist anywhere.
            p_cols = [r[0].lower() for r in con.execute("DESCRIBE patients").fetchall()]
            assert "birth_date" not in p_cols and "birthdate" not in p_cols
            assert "death_date" not in p_cols and "deathdate" not in p_cols
            assert "first" not in p_cols and "last" not in p_cols and "ssn" not in p_cols
            max_age = con.execute("SELECT MAX(age_at_start) FROM medications").fetchone()[0]
            assert max_age == 90
        finally:
            con.close()

    assert counts == [2, 2]


def test_private_duckdb_temp_dir_deleted_on_error() -> None:
    captured: Path | None = None
    with pytest.raises(RuntimeError, match="boom"):
        with private_duckdb_temp_dir() as tmp:
            captured = tmp
            (tmp / "spill.tmp").write_text("secret", encoding="utf-8")
            raise RuntimeError("boom")
    assert captured is not None
    assert not captured.exists()


def test_sort_handles_mixed_blank_and_present_stop_dates(tmp_path: Path) -> None:
    """Reproduce real-data TypeError: comparing None vs date when sorting duplicate-start rows."""
    data_dir = tmp_path / "mixed_stop"
    write_csv_folder(
        data_dir,
        patients=[["P1", "1980-01-01", "", "", "", "", "A", "MixedStopX", "1 St", "F"]],
        conditions=[
            ["2020-01-01", "", "P1", "44054006", "Diabetes"],
            ["2020-01-01", "2020-06-01", "P1", "44054006", "Diabetes"],
        ],
        medications=[
            ["2020-02-01", "", "P1", "860975", "metformin 500 mg"],
            ["2020-02-01", "2020-07-01", "P1", "860975", "metformin 500 mg"],
        ],
        observations=[["2020-03-01", "P1", "4548-4", "HbA1c", "6.2", "%", "numeric"]],
    )
    as_of = date(2026, 12, 31)
    stats = CleaningStats()
    patients, _ = clean_patients(data_dir / "patients.csv", as_of, stats)
    conditions = clean_conditions(data_dir / "conditions.csv", patients, as_of, stats)
    medications = clean_medications(data_dir / "medications.csv", patients, as_of, stats)
    obs = iter_clean_observations(data_dir / "observations.csv", patients, as_of, stats)
    counts = build_clean_duckdb(
        tmp_path / "mixed.duckdb", patients, conditions, medications, obs, b"\x02" * 32, "h", as_of
    )
    assert counts["conditions"] == 2
    assert counts["medications"] == 2


def test_shuffled_rows_and_different_keys_preserve_answer(
    fake_data_dir: Path, tmp_path: Path
) -> None:
    """Research count and reconciliation must be invariant to row order and HMAC key."""
    import csv
    import random

    shuffled_dir = tmp_path / "shuffled"
    shuffled_dir.mkdir()
    rng = random.Random(12345)
    for csv_path in fake_data_dir.glob("*.csv"):
        with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.reader(fh))
        header, body = rows[0], rows[1:]
        rng.shuffle(body)
        with (shuffled_dir / csv_path.name).open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(header)
            writer.writerows(body)

    as_of = date(2026, 12, 31)
    results = []
    for idx, (folder, key) in enumerate(
        [(fake_data_dir, b"\x11" * 32), (shuffled_dir, b"\x99" * 32)]
    ):
        stats = CleaningStats()
        patients, _ = clean_patients(folder / "patients.csv", as_of, stats)
        conditions = clean_conditions(folder / "conditions.csv", patients, as_of, stats)
        medications = clean_medications(folder / "medications.csv", patients, as_of, stats)
        obs = iter_clean_observations(folder / "observations.csv", patients, as_of, stats)
        db = tmp_path / f"inv_{idx}.duckdb"
        build_clean_duckdb(db, patients, conditions, medications, obs, key, "h", as_of)
        results.append(
            (
                unguarded_research_count(db),
                {f: (r.rows_read, r.rows_kept) for f, r in stats.reconciliation.items()},
            )
        )
    assert results[0] == results[1]
