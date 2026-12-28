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


def _mp_key_and_guard_worker(
    state_dir_str: str,
    barrier,
    out_queue,
) -> None:
    import sys

    from pipeline.guard import QueryGuard
    from pipeline.privacy import load_or_create_key

    state_dir = Path(state_dir_str)
    barrier.wait()
    hmac_key = load_or_create_key(state_dir / "hmac.key")
    hist_key = load_or_create_key(state_dir / "history.key")
    guard = QueryGuard(state_dir, timeout=15.0)
    # All processes submit the identical safe cohort (size 20 out of 50) concurrently.
    count = guard.evaluate_and_record("mp_ds", 50, {f"p{i}" for i in range(20)})
    out_queue.put(
        {
            "hmac_hex": hmac_key.hex(),
            "hist_hex": hist_key.hex(),
            "count": count,
            "pid": sys.executable,
        }
    )


def test_atomic_key_creation_multiprocessing_and_malformed_recovery(tmp_path: Path) -> None:
    """Multiple real processes starting simultaneously converge on one valid key and intact DB."""
    import multiprocessing
    import sqlite3

    from pipeline.privacy import load_valid_hex_key

    ctx = multiprocessing.get_context("spawn")
    n_procs = 6
    for round_idx in range(3):
        state_dir = tmp_path / f"mp_round_{round_idx}"
        barrier = ctx.Barrier(n_procs)
        out_q = ctx.Queue()
        procs = [
            ctx.Process(target=_mp_key_and_guard_worker, args=(str(state_dir), barrier, out_q))
            for _ in range(n_procs)
        ]
        for p in procs:
            p.start()
        for p in procs:
            p.join(timeout=30)
            assert p.exitcode == 0, f"Worker failed in round {round_idx} with exit {p.exitcode}"

        results = [out_q.get(timeout=5) for _ in range(n_procs)]
        hmac_keys = {r["hmac_hex"] for r in results}
        hist_keys = {r["hist_hex"] for r in results}
        assert len(hmac_keys) == 1
        assert len(hist_keys) == 1
        assert len(next(iter(hmac_keys))) == 64
        assert len(next(iter(hist_keys))) == 64
        assert hmac_keys != hist_keys
        assert all(r["count"] == 20 for r in results)

        with sqlite3.connect(str(state_dir / "history.sqlite")) as scon:
            assert scon.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    # Malformed key files fail safely without echoing secret content.
    bad_key = tmp_path / "bad.key"
    secret_marker = "NOT_HEX_SECRET_MARKER_ZZ"
    bad_key.write_text(secret_marker, encoding="ascii")
    with pytest.raises(ValueError) as exc:
        load_valid_hex_key(bad_key)
    assert secret_marker not in str(exc.value)

    short_key = tmp_path / "short.key"
    short_key.write_text("ab" * 16 + "\n", encoding="ascii")
    with pytest.raises(ValueError, match="short"):
        load_valid_hex_key(short_key)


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
