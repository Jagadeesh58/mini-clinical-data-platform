"""Synthetic CSV dataset generators for testing (never uses real patient data)."""

from __future__ import annotations

import csv
import random
from datetime import date, timedelta
from pathlib import Path

PATIENT_HEADER = [
    "Id",
    "BIRTHDATE",
    "DEATHDATE",
    "SSN",
    "DRIVERS",
    "PASSPORT",
    "FIRST",
    "LAST",
    "ADDRESS",
    "GENDER",
]
COND_HEADER = ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"]
MED_HEADER = ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"]
OBS_HEADER = ["DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE", "UNITS", "TYPE"]


def write_csv_folder(
    out_dir: Path,
    patients: list[list[str]],
    conditions: list[list[str]],
    medications: list[list[str]],
    observations: list[list[str]],
) -> Path:
    """Write the four standard clinical CSV files into out_dir."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, header, rows in (
        ("patients.csv", PATIENT_HEADER, patients),
        ("conditions.csv", COND_HEADER, conditions),
        ("medications.csv", MED_HEADER, medications),
        ("observations.csv", OBS_HEADER, observations),
    ):
        with (out_dir / name).open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(header)
            writer.writerows(rows)
    return out_dir


def generate_fake_dataset(out_dir: Path, seed: int = 42, extra_patients: int = 0) -> Path:
    """Generate a synthetic dataset with >= 50 patients covering cleaning, privacy & guard rules.

    Cohort structure (with seed=42, extra_patients=0):
    - 15 core eligible patients (diabetes 44054006, age >= 18 at first metformin, HbA1c > 5.7 later)
    - 2 brand-only (Glucophage) eligible patients
    - 2 unseen metformin-combination eligible patients
    - 2 mmol/mol HbA1c eligible patients (39 mmol/mol -> 5.71972% > 5.7; unrounded!)
    - 1 leap-day birthday patient turning 18 on 2018-03-01 (eligible)
    - 1 leap-day birthday patient starting 2018-02-28 (age 17 -> excluded)
    - 1 patient turning 18 on exact first metformin date (eligible)
    - 1 patient starting 1 day before 18th birthday (excluded)
    - 1 patient with HbA1c exactly 5.7 (excluded)
    - 1 patient with HbA1c > 5.7 on same calendar day as first metformin (excluded)
    - 1 patient with missing/invalid birth date (excluded from age filter)
    - 1 conflicting patient ID (two distinct rows with same Id, disputed FIRST)
    - 20 non-diabetic / control patients (so complements stay safe for guard testing)
    - Plus exact duplicates, stop-before-start, unknown patient, invalid dates, date before birth,
      date after --as-of, blank lab value, negative HbA1c, unknown unit, text result, unparsed drug.
    """
    rng = random.Random(seed)
    patients: list[list[str]] = []
    conditions: list[list[str]] = []
    medications: list[list[str]] = []
    observations: list[list[str]] = []

    def add_patient(pid: str, birth: str, idx: int, death: str = "", last_override: str = ""):
        first = f"SynthFirst{idx}"
        last = last_override or f"SynthSurname{idx:03d}X"
        patients.append(
            [
                pid,
                birth,
                death,
                f"999-{idx % 90 + 10:02d}-{idx % 9000 + 1000:04d}",
                f"DL{seed}{idx:05d}",
                f"PP{seed}{idx:05d}",
                first,
                last,
                f"{100 + idx} Oakridge Test Way Apt {idx}",
                "F" if idx % 2 == 0 else "M",
            ]
        )

    idx = 0

    # 15 core eligible patients (some aged 92 to exercise 90+ age cap)
    for k in range(15 + extra_patients):
        idx += 1
        pid = f"SYNTH-ELIG-{seed}-{k:03d}"
        birth_year = 1928 if k == 0 else rng.randint(1955, 1995)
        add_patient(pid, f"{birth_year}-06-15", idx)
        conditions.append(["2019-01-10", "", pid, "44054006", "Diabetes"])
        medications.append(
            [
                "2020-03-10T23:30:00Z",
                "2021-03-10T08:00:00Z",
                pid,
                "860975",
                "metformin hydrochloride 500 MG Oral Tablet",
            ]
        )
        # Same calendar day timestamp test on first patient does NOT disqualify later row
        observations.append(
            [
                "2020-03-11T00:05:00Z",
                pid,
                "4548-4",
                "Hemoglobin A1c",
                "6.4",
                "%",
                "numeric",
            ]
        )
        # Extra observation in kg/lb to test unit conversion
        observations.append(
            [
                "2020-03-15",
                pid,
                "29463-7",
                "Body Weight",
                "70" if k % 3 != 0 else "154.32",
                "kg" if k % 3 != 0 else "lb",
                "numeric",
            ]
        )

    # 2 brand-only Glucophage eligible patients
    for k in range(2):
        idx += 1
        pid = f"SYNTH-BRAND-{seed}-{k:02d}"
        add_patient(pid, "1980-04-20", idx)
        conditions.append(["2018-05-01", "", pid, "44054006", "Diabetes"])
        medications.append(["2020-02-01", "", pid, "861004", "Glucophage 500 MG Oral Tablet"])
        observations.append(["2020-02-02", pid, "4548-4", "HbA1c", "6.1", "%", "numeric"])

    # 2 unseen metformin combination eligible patients
    for k in range(2):
        idx += 1
        pid = f"SYNTH-COMBO-{seed}-{k:02d}"
        add_patient(pid, "1975-08-12", idx)
        conditions.append(["2019-09-01", "", pid, "44054006", "Diabetes"])
        medications.append(
            ["2020-04-01", "", pid, "999999", "ZetaNovelX 25 MG / Metformin HCl 500 MG Oral Tablet"]
        )
        observations.append(["2020-05-01", pid, "4548-4", "HbA1c", "7.0", "%", "numeric"])

    # 2 mmol/mol HbA1c eligible patients (39 mmol/mol -> 5.71972% > 5.7, unrounded!)
    for k in range(2):
        idx += 1
        pid = f"SYNTH-MMOL-{seed}-{k:02d}"
        add_patient(pid, "1978-11-05", idx)
        conditions.append(["2019-01-01", "", pid, "44054006", "Diabetes"])
        medications.append(["2020-01-10", "", pid, "860975", "Metformin 500 MG Oral Tablet"])
        observations.append(["2020-01-11", pid, "4548-4", "HbA1c", "39", "mmol/mol", "numeric"])

    # Leap-day birthday turning 18 on 2018-03-01 (eligible)
    idx += 1
    pid = f"SYNTH-LEAP-OK-{seed}"
    add_patient(pid, "2000-02-29", idx)
    conditions.append(["2017-01-01", "", pid, "44054006", "Diabetes"])
    medications.append(["2018-03-01", "", pid, "860975", "Metformin 500 MG"])
    observations.append(["2018-03-02", pid, "4548-4", "HbA1c", "6.2", "%", "numeric"])

    # Leap-day birthday starting 2018-02-28 (age 17 -> excluded)
    idx += 1
    pid = f"SYNTH-LEAP-NO-{seed}"
    add_patient(pid, "2000-02-29", idx)
    conditions.append(["2017-01-01", "", pid, "44054006", "Diabetes"])
    medications.append(["2018-02-28", "", pid, "860975", "Metformin 500 MG"])
    observations.append(["2018-03-05", pid, "4548-4", "HbA1c", "6.2", "%", "numeric"])

    # On 18th birthday (eligible)
    idx += 1
    pid = f"SYNTH-AGE18-OK-{seed}"
    add_patient(pid, "2000-06-10", idx)
    conditions.append(["2017-05-01", "", pid, "44054006", "Diabetes"])
    medications.append(["2018-06-10", "", pid, "860975", "Metformin 500 MG"])
    observations.append(["2018-06-11", pid, "4548-4", "HbA1c", "5.8", "%", "numeric"])

    # One day before 18th birthday (excluded)
    idx += 1
    pid = f"SYNTH-AGE18-NO-{seed}"
    add_patient(pid, "2000-06-10", idx)
    conditions.append(["2017-05-01", "", pid, "44054006", "Diabetes"])
    medications.append(["2018-06-09", "", pid, "860975", "Metformin 500 MG"])
    observations.append(["2018-06-15", pid, "4548-4", "HbA1c", "6.5", "%", "numeric"])

    # HbA1c exactly 5.7 (excluded)
    idx += 1
    pid = f"SYNTH-EXACT57-{seed}"
    add_patient(pid, "1985-01-01", idx)
    conditions.append(["2019-01-01", "", pid, "44054006", "Diabetes"])
    medications.append(["2020-01-01", "", pid, "860975", "Metformin 500 MG"])
    observations.append(["2020-02-01", pid, "4548-4", "HbA1c", "5.7", "%", "numeric"])

    # HbA1c > 5.7 on exact same calendar day as first metformin (excluded)
    idx += 1
    pid = f"SYNTH-SAMEDAY-{seed}"
    add_patient(pid, "1985-02-02", idx)
    conditions.append(["2019-01-01", "", pid, "44054006", "Diabetes"])
    medications.append(["2020-05-10T01:00:00Z", "", pid, "860975", "Metformin 500 MG"])
    observations.append(["2020-05-10T23:59:00Z", pid, "4548-4", "HbA1c", "8.1", "%", "numeric"])

    # Missing birth date patient (excluded from age filter)
    idx += 1
    pid = f"SYNTH-NOBIRTH-{seed}"
    add_patient(pid, "", idx)
    conditions.append(["2019-01-01", "", pid, "44054006", "Diabetes"])
    medications.append(["2020-01-01", "", pid, "860975", "Metformin 500 MG"])
    observations.append(["2020-02-01", pid, "4548-4", "HbA1c", "7.5", "%", "numeric"])

    # Conflicting patient ID (two distinct rows with different FIRST)
    idx += 1
    conflict_pid = f"SYNTH-CONFLICT-{seed}"
    add_patient(conflict_pid, "1982-03-03", idx, last_override="ConflictSurnameVal")
    idx += 1
    patients.append(
        [
            conflict_pid,
            "1982-03-03",
            "",
            f"999-88-{idx:04d}",
            f"DL{seed}{idx:05d}",
            f"PP{seed}{idx:05d}",
            "DifferentFirst",
            "ConflictSurnameVal",
            "200 Conflict Lane",
            "F",
        ]
    )

    # 20 control patients (no diabetes, keep complement safe)
    for k in range(20):
        idx += 1
        pid = f"SYNTH-CTRL-{seed}-{k:03d}"
        bday = date(1970, 1, 1) + timedelta(days=k * 200)
        add_patient(pid, bday.isoformat(), idx)
        conditions.append(["2020-01-15", "2020-02-15", pid, "59621000", "Hypertension"])
        if k == 0:
            # Stop before start (blanked and kept)
            conditions.append(["2021-05-10", "2021-05-01", pid, "195662009", "Acute sinusitis"])
            medications.append(
                ["2021-06-10", "2021-06-01", pid, "111", "MysteryUnparsedDrug 10 MG"]
            )
            # Text lab result without unit
            observations.append(
                ["2021-07-01", pid, "5792-7", "Urine Glucose", "Negative", "", "text"]
            )
            # Exact duplicate rows
            conditions.append(list(conditions[-1]))
            medications.append(list(medications[-1]))
            observations.append(list(observations[-1]))
        if k == 1:
            # Invalid date, date before birth, date after as-of
            conditions.append(["2025-02-30", "", pid, "59621000", "Bad calendar date"])
            conditions.append(["1960-01-01", "", pid, "59621000", "Before birth"])
            conditions.append(["2027-01-01", "", pid, "59621000", "After as-of"])
            # Blank lab value, negative HbA1c, unknown unit
            observations.append(["2021-01-01", pid, "4548-4", "HbA1c", "", "%", "numeric"])
            observations.append(["2021-01-02", pid, "4548-4", "HbA1c", "-1.2", "%", "numeric"])
            observations.append(
                ["2021-01-03", pid, "4548-4", "HbA1c", "6.5", "furlongs", "numeric"]
            )

    # Exact duplicate patient row
    patients.append(list(patients[0]))

    # Unknown patient rows
    conditions.append(["2020-01-01", "", "GHOST-UNKNOWN-999", "44054006", "Diabetes"])
    medications.append(["2020-01-01", "", "GHOST-UNKNOWN-999", "860975", "Metformin 500 MG"])
    observations.append(
        ["2020-02-01", "GHOST-UNKNOWN-999", "4548-4", "HbA1c", "7.0", "%", "numeric"]
    )

    return write_csv_folder(out_dir, patients, conditions, medications, observations)
