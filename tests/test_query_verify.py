"""Tests for research query logic and independent csv-module cross-check."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from pipeline.clean import (
    CleaningStats,
    clean_conditions,
    clean_medications,
    clean_patients,
    iter_clean_observations,
)
from pipeline.guard import unguarded_research_count
from pipeline.privacy import build_clean_duckdb
from pipeline.verify import independent_research_count
from tests.fixtures import write_csv_folder


def _build_and_compare(data_dir: Path, db_path: Path, shift_dates: bool) -> tuple[int, int]:
    as_of = date(2026, 12, 31)
    stats = CleaningStats()
    patients, _ = clean_patients(data_dir / "patients.csv", as_of, stats)
    conditions = clean_conditions(data_dir / "conditions.csv", patients, as_of, stats)
    medications = clean_medications(data_dir / "medications.csv", patients, as_of, stats)
    obs_iter = iter_clean_observations(data_dir / "observations.csv", patients, as_of, stats)
    build_clean_duckdb(
        db_path=db_path,
        patients=patients,
        conditions=conditions,
        medications=medications,
        observations_iter=obs_iter,
        key=b"\x01" * 32,
        dataset_hash="test_hash",
        as_of=as_of,
        shift_dates=shift_dates,
    )
    assert stats.all_reconciled()
    return unguarded_research_count(db_path), independent_research_count(data_dir, as_of=as_of)


def test_sql_and_independent_csv_match_on_fake_dataset(fake_data_dir: Path, tmp_path: Path) -> None:
    sql_shifted, csv_count = _build_and_compare(
        fake_data_dir, tmp_path / "shifted.duckdb", shift_dates=True
    )
    sql_unshifted, _ = _build_and_compare(
        fake_data_dir, tmp_path / "unshifted.duckdb", shift_dates=False
    )
    # 15 core + 2 brand + 2 combo + 2 mmol/mol + 1 leap-ok + 1 age18-ok = 23
    assert sql_shifted == 23
    assert sql_unshifted == 23
    assert csv_count == 23


def test_edge_cases_in_isolation(tmp_path: Path) -> None:
    data_dir = tmp_path / "edges"
    write_csv_folder(
        data_dir,
        patients=[
            ["P_EXACT_57", "1980-01-01", "", "", "", "", "A", "One", "1 St", "M"],
            ["P_SAME_DAY", "1980-01-01", "", "", "", "", "B", "Two", "2 St", "M"],
            ["P_DAY_BEFORE_18", "2000-06-10", "", "", "", "", "C", "Three", "3 St", "F"],
            ["P_ON_18", "2000-06-10", "", "", "", "", "D", "Four", "4 St", "F"],
            ["P_BRAND", "1985-05-05", "", "", "", "", "E", "Five", "5 St", "M"],
            ["P_COMBO", "1985-05-05", "", "", "", "", "F", "Six", "6 St", "F"],
            ["P_MMOL_JUST_OVER", "1985-05-05", "", "", "", "", "G", "Seven", "7 St", "F"],
            ["P_EARLIER_BRAND_NO_AGE", "2005-06-01", "", "", "", "", "H", "Eight", "8 St", "M"],
        ],
        conditions=[
            ["2019-01-01", "", pid, "44054006", "Diabetes"]
            for pid in [
                "P_EXACT_57",
                "P_SAME_DAY",
                "P_DAY_BEFORE_18",
                "P_ON_18",
                "P_BRAND",
                "P_COMBO",
                "P_MMOL_JUST_OVER",
                "P_EARLIER_BRAND_NO_AGE",
            ]
        ],
        medications=[
            ["2020-01-01", "", "P_EXACT_57", "1", "metformin 500 mg"],
            ["2020-01-01T00:00:00Z", "", "P_SAME_DAY", "1", "metformin 500 mg"],
            ["2018-06-09", "", "P_DAY_BEFORE_18", "1", "metformin 500 mg"],
            ["2018-06-10", "", "P_ON_18", "1", "metformin 500 mg"],
            ["2020-01-01", "", "P_BRAND", "1", "Glucophage XR 500 MG"],
            ["2020-01-01", "", "P_COMBO", "1", "BrandMystery / metformin HCl 1000 mg"],
            ["2020-01-01", "", "P_MMOL_JUST_OVER", "1", "metformin 500 mg"],
            # First metformin start at age 17 (brand), later generic at age 19 -> MUST exclude!
            ["2022-06-02", "", "P_EARLIER_BRAND_NO_AGE", "1", "Glucophage 500 mg"],
            ["2024-07-01", "", "P_EARLIER_BRAND_NO_AGE", "1", "metformin 500 mg"],
        ],
        observations=[
            ["2020-02-01", "P_EXACT_57", "4548-4", "HbA1c", "5.7", "%", "numeric"],
            ["2020-01-01T23:59:59Z", "P_SAME_DAY", "4548-4", "HbA1c", "9.0", "%", "numeric"],
            ["2018-06-20", "P_DAY_BEFORE_18", "4548-4", "HbA1c", "6.5", "%", "numeric"],
            ["2018-06-11", "P_ON_18", "4548-4", "HbA1c", "5.8", "%", "numeric"],
            ["2020-01-02", "P_BRAND", "4548-4", "HbA1c", "6.0", "%", "numeric"],
            ["2020-01-02", "P_COMBO", "4548-4", "HbA1c", "6.0", "%", "numeric"],
            # 39 mmol/mol = 5.71972% (strictly > 5.7, would be wrongly 5.7 if rounded to 1 decimal)
            ["2020-01-02", "P_MMOL_JUST_OVER", "4548-4", "HbA1c", "39", "mmol/mol", "numeric"],
            ["2024-08-01", "P_EARLIER_BRAND_NO_AGE", "4548-4", "HbA1c", "7.5", "%", "numeric"],
        ],
    )
    sql_count, csv_count = _build_and_compare(data_dir, tmp_path / "edges.duckdb", shift_dates=True)
    # Included: P_ON_18, P_BRAND, P_COMBO, P_MMOL_JUST_OVER -> 4
    assert sql_count == 4
    assert csv_count == 4
