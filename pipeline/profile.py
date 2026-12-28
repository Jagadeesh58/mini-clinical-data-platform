"""Aggregate-only dataset profiler. Never prints raw patient rows or small patient counts."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from config import MIN_COHORT_COUNT, REQUIRED_FILES, SUPPRESSED_LABEL


def _format_patient_count(count: int) -> int | str:
    if 0 < count < MIN_COHORT_COUNT:
        return SUPPRESSED_LABEL
    return count


def _date_pattern(value: str) -> str:
    text = value.strip()
    if not text:
        return "<blank>"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return "YYYY-MM-DD"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", text):
        return "YYYY-MM-DDTHH:MM:SSZ"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}", text):
        return "YYYY-MM-DDTHH:MM:SS±HH:MM"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}[ T].+", text):
        return "YYYY-MM-DD <time>"
    return "other"


def _row_digest(row: list[str]) -> bytes:
    h = hashlib.blake2b(digest_size=16)
    for cell in row:
        h.update(cell.encode("utf-8", errors="replace"))
        h.update(b"\x1f")
    return h.digest()


def profile_dataset(data_dir: Path) -> dict[str, Any]:
    """Compute aggregate-only profiling statistics across the four input CSV files."""
    if not data_dir.is_dir():
        raise FileNotFoundError(f"Data directory not found: {data_dir}")

    report: dict[str, Any] = {"files": {}}
    known_patients: set[str] = set()
    patient_id_counts: Counter[str] = Counter()

    # Profile patients.csv first to build the known-patient set (in memory only).
    patients_path = data_dir / "patients.csv"
    if not patients_path.is_file():
        raise FileNotFoundError("Missing required file: patients.csv")

    with patients_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        if header is None:
            raise ValueError("Empty CSV file: patients.csv")
        id_idx = header.index("Id") if "Id" in header else -1
        bday_idx = header.index("BIRTHDATE") if "BIRTHDATE" in header else -1
        dday_idx = header.index("DEATHDATE") if "DEATHDATE" in header else -1

        blanks: Counter[str] = Counter()
        seen_digests: set[bytes] = set()
        dup_rows = 0
        row_count = 0
        date_patterns: dict[str, Counter[str]] = defaultdict(Counter)

        for row in reader:
            row_count += 1
            digest = _row_digest(row)
            if digest in seen_digests:
                dup_rows += 1
            else:
                seen_digests.add(digest)
            for idx, col in enumerate(header):
                val = row[idx] if idx < len(row) else ""
                if not val.strip():
                    blanks[col] += 1
            if id_idx >= 0 and id_idx < len(row):
                pid = row[id_idx].strip()
                if pid:
                    known_patients.add(pid)
                    patient_id_counts[pid] += 1
            if bday_idx >= 0 and bday_idx < len(row):
                date_patterns["BIRTHDATE"][_date_pattern(row[bday_idx])] += 1
            if dday_idx >= 0 and dday_idx < len(row):
                date_patterns["DEATHDATE"][_date_pattern(row[dday_idx])] += 1

    conflicting_ids = sum(1 for c in patient_id_counts.values() if c > 1)
    report["files"]["patients.csv"] = {
        "columns": header,
        "rows": row_count,
        "exact_duplicate_rows": dup_rows,
        "distinct_patients": _format_patient_count(len(known_patients)),
        "patient_ids_appearing_multiple_times": _format_patient_count(conflicting_ids),
        "blank_counts": dict(blanks),
        "date_patterns": {k: dict(v) for k, v in date_patterns.items()},
    }

    for filename in ("conditions.csv", "medications.csv", "observations.csv"):
        path = data_dir / filename
        if not path.is_file():
            raise FileNotFoundError(f"Missing required file: {filename}")
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.reader(fh)
            header = next(reader, None)
            if header is None:
                raise ValueError(f"Empty CSV file: {filename}")

            col_idx = {name: i for i, name in enumerate(header)}
            blanks = Counter()
            seen_digests = set()
            dup_rows = 0
            row_count = 0
            unknown_patient_rows = 0
            date_patterns = defaultdict(Counter)
            units_by_code: dict[str, Counter[str]] = defaultdict(Counter)
            drug_delimiters: Counter[str] = Counter()

            for row in reader:
                row_count += 1
                digest = _row_digest(row)
                if digest in seen_digests:
                    dup_rows += 1
                else:
                    seen_digests.add(digest)
                for idx, col in enumerate(header):
                    val = row[idx] if idx < len(row) else ""
                    if not val.strip():
                        blanks[col] += 1
                p_idx = col_idx.get("PATIENT", -1)
                pid = row[p_idx].strip() if 0 <= p_idx < len(row) else ""
                if not pid or pid not in known_patients:
                    unknown_patient_rows += 1

                for dcol in ("START", "STOP", "DATE"):
                    di = col_idx.get(dcol, -1)
                    if 0 <= di:
                        val = row[di] if di < len(row) else ""
                        date_patterns[dcol][_date_pattern(val)] += 1

                if filename == "observations.csv":
                    ci = col_idx.get("CODE", -1)
                    ui = col_idx.get("UNITS", -1)
                    if ci >= 0 and ui >= 0:
                        code = row[ci].strip() if ci < len(row) else ""
                        unit = row[ui].strip() if ui < len(row) else "<blank>"
                        if not unit:
                            unit = "<blank>"
                        if code:
                            units_by_code[code][unit] += 1

                if filename == "medications.csv":
                    di = col_idx.get("DESCRIPTION", -1)
                    if di >= 0 and di < len(row):
                        desc = row[di]
                        if "/" in desc:
                            drug_delimiters["slash_combo"] += 1
                        if "+" in desc:
                            drug_delimiters["plus_combo"] += 1
                        if "Oral Tablet" in desc:
                            drug_delimiters["oral_tablet_form"] += 1
                        if "Injection" in desc or "Injector" in desc:
                            drug_delimiters["injection_form"] += 1
                        if "metformin" in desc.lower():
                            drug_delimiters["mentions_metformin"] += 1
                        if "glucophage" in desc.lower():
                            drug_delimiters["mentions_glucophage"] += 1

            info: dict[str, Any] = {
                "columns": header,
                "rows": row_count,
                "exact_duplicate_rows": dup_rows,
                "unknown_patient_rows": unknown_patient_rows,
                "blank_counts": dict(blanks),
                "date_patterns": {k: dict(v) for k, v in date_patterns.items()},
            }
            if filename == "observations.csv":
                multi_unit_codes = {
                    code: dict(cnt.most_common(5))
                    for code, cnt in sorted(units_by_code.items())
                    if len(cnt) > 1 or code == "4548-4"
                }
                info["distinct_loinc_codes"] = len(units_by_code)
                info["multi_unit_or_hba1c_codes"] = multi_unit_codes
            if filename == "medications.csv":
                info["drug_name_patterns"] = dict(drug_delimiters)
            report["files"][filename] = info

    report["required_files_checked"] = sorted(REQUIRED_FILES.keys())
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Aggregate-only profiler for clinical CSV files.")
    parser.add_argument("--data", required=True, type=Path, help="Path to CSV data folder.")
    args = parser.parse_args()
    result = profile_dataset(args.data)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
