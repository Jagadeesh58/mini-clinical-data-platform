"""Tests for ingestion validation, every cleaning rule, and exact row reconciliation."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from pipeline.clean import (
    CleaningStats,
    clean_conditions,
    clean_medications,
    clean_patients,
    convert_unit,
    extract_ingredients,
    iter_clean_observations,
    parse_calendar_date,
)
from pipeline.ingest import InputValidationError, validate_input_dir
from tests.fixtures import write_csv_folder


def test_missing_file_fails_clearly(tmp_path: Path) -> None:
    write_csv_folder(tmp_path, [], [], [], [])
    (tmp_path / "observations.csv").unlink()
    with pytest.raises(InputValidationError, match="observations.csv"):
        validate_input_dir(tmp_path)


def test_missing_required_column_fails_clearly(tmp_path: Path) -> None:
    write_csv_folder(tmp_path, [], [], [], [])
    (tmp_path / "observations.csv").write_text("DATE,PATIENT,CODE\n", encoding="utf-8")
    with pytest.raises(InputValidationError, match="VALUE"):
        validate_input_dir(tmp_path)


def test_date_parsing_calendar_as_written() -> None:
    assert parse_calendar_date("2025-02-28") == date(2025, 2, 28)
    assert parse_calendar_date("2025-02-28T23:59:59-08:00") == date(2025, 2, 28)
    assert parse_calendar_date("2025-02-30") is None
    assert parse_calendar_date("not-a-date") is None
    assert parse_calendar_date("") is None


def test_drug_normalization_aliases_combos_and_unparsed() -> None:
    assert extract_ingredients("Glucophage 500 MG Oral Tablet") == (("metformin",), True)
    assert extract_ingredients("Janumet 50/500 MG Oral Tablet") == (
        ("metformin", "sitagliptin"),
        True,
    )
    assert extract_ingredients("NovelUnknownX 10 MG / Metformin HCl 500 MG Oral Tablet") == (
        ("metformin",),
        True,
    )
    assert extract_ingredients("CompletelyFakeDrug 99 MG") == ((), False)


def test_unit_conversion_hba1c_unrounded_and_rejected() -> None:
    converted = convert_unit("4548-4", 39.0, "mmol/mol", "%")
    assert converted == pytest.approx(0.09148 * 39.0 + 2.152, abs=1e-12)
    assert convert_unit("4548-4", 6.5, "unknown_unit", "%") is None
    assert convert_unit("4548-4", 6.5, "", "%") is None


def test_all_cleaning_rules_and_reconciliation(fake_data_dir: Path) -> None:
    as_of = date(2026, 12, 31)
    stats = CleaningStats()
    patients, _ = clean_patients(fake_data_dir / "patients.csv", as_of, stats)
    clean_conditions(fake_data_dir / "conditions.csv", patients, as_of, stats)
    clean_medications(fake_data_dir / "medications.csv", patients, as_of, stats)
    obs = list(iter_clean_observations(fake_data_dir / "observations.csv", patients, as_of, stats))

    assert stats.all_reconciled()
    assert stats.rule_counts["exact_duplicate"] >= 4
    assert stats.rule_counts["conflicting_patient_merged"] == 1
    assert stats.rule_counts["conflicting_patient_field"] == 1
    assert stats.rule_counts["birth_date_unknown"] == 1
    assert stats.rule_counts["unknown_patient"] == 3
    assert stats.rule_counts["invalid_date"] >= 1
    assert stats.rule_counts["date_before_birth"] >= 1
    assert stats.rule_counts["date_after_as_of"] >= 1
    assert stats.rule_counts["stop_before_start_blanked"] >= 2
    assert stats.rule_counts["blank_lab_value"] >= 1
    assert stats.rule_counts["negative_hba1c"] >= 1
    assert stats.rule_counts["unconvertible_unit"] >= 1
    assert stats.rule_counts["unit_converted"] >= 2
    assert stats.rule_counts["unparsed_drug_name"] >= 1
    assert any(o.value_text == "Negative" and o.unit == "" for o in obs)


def test_canonical_unit_tie_breaks_alphabetically(tmp_path: Path) -> None:
    write_csv_folder(
        tmp_path,
        patients=[["P1", "1980-01-01", "", "", "", "", "A", "B", "Addr", "M"]],
        conditions=[],
        medications=[],
        observations=[
            ["2020-01-01", "P1", "2339-0", "Glucose", "100", "mg/dL", "numeric"],
            ["2020-01-02", "P1", "2339-0", "Glucose", "5.5", "mmol/L", "numeric"],
        ],
    )
    stats = CleaningStats()
    patients, _ = clean_patients(tmp_path / "patients.csv", date(2026, 12, 31), stats)
    obs = list(
        iter_clean_observations(tmp_path / "observations.csv", patients, date(2026, 12, 31), stats)
    )
    assert stats.canonical_units["2339-0"] == "mg/dL"
    assert len(obs) == 2
    assert all(o.unit == "mg/dL" for o in obs)
    assert stats.rule_counts["unit_converted"] == 1


def test_real_data_unit_rules_and_medication_changed_rows(tmp_path: Path) -> None:
    write_csv_folder(
        tmp_path,
        patients=[["P1", "1980-01-01", "", "", "", "", "A", "B", "Addr", "M"]],
        conditions=[],
        medications=[
            # Already normalized -> NOT counted as changed
            ["2020-01-01", "", "P1", "1", "metformin"],
            # Unparsed kept as-is -> NOT counted as changed
            ["2020-01-02", "", "P1", "2", "CompletelyFakeDrug 99 MG"],
            # Normalized from brand/salt/form -> counted as changed
            ["2020-01-03", "", "P1", "3", "Glucophage 500 MG Oral Tablet"],
            # Unparsed BUT stop before start blanked -> counted as changed
            ["2020-01-05", "2020-01-04", "P1", "4", "CompletelyFakeDrug 99 MG"],
        ],
        observations=[
            # ALT: [iU]/L converts 1:1 to U/L
            ["2020-01-01", "P1", "1742-6", "ALT", "25", "U/L", "numeric"],
            ["2020-01-02", "P1", "1742-6", "ALT", "30", "U/L", "numeric"],
            ["2020-01-03", "P1", "1742-6", "ALT", "40", "[iU]/L", "numeric"],
            # eGFR 33914-3 is defined per 1.73 m2: bare mL/min relabels 1:1 to mL/min/{1.73_m2}
            ["2020-01-01", "P1", "33914-3", "eGFR", "85", "mL/min/{1.73_m2}", "numeric"],
            ["2020-01-02", "P1", "33914-3", "eGFR", "80", "mL/min/{1.73_m2}", "numeric"],
            ["2020-01-03", "P1", "33914-3", "eGFR", "75", "mL/min", "numeric"],
        ],
    )
    as_of = date(2026, 12, 31)
    stats = CleaningStats()
    patients, _ = clean_patients(tmp_path / "patients.csv", as_of, stats)
    clean_medications(tmp_path / "medications.csv", patients, as_of, stats)
    obs = list(iter_clean_observations(tmp_path / "observations.csv", patients, as_of, stats))

    assert stats.reconciliation["medications.csv"].changed_rows == 2
    assert stats.rule_counts["drug_normalized"] == 1
    assert stats.rule_counts["unparsed_drug_name"] == 2
    assert stats.rule_counts["stop_before_start_blanked"] == 1
    assert stats.rule_counts["unit_converted"] == 2
    assert stats.rule_counts["unconvertible_unit"] == 0
    assert len(obs) == 6
    assert stats.all_reconciled()
