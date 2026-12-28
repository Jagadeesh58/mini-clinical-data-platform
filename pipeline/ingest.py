"""Input validation, streaming CSV reading, and dataset hashing."""

from __future__ import annotations

import csv
import hashlib
from collections.abc import Iterator
from pathlib import Path

from config import REQUIRED_FILES


class InputValidationError(ValueError):
    """Raised when input files or required columns are missing or unreadable."""


def compute_file_sha256(path: Path) -> str:
    """Compute SHA-256 hex digest of a file using chunked streaming."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def compute_dataset_hash(data_dir: Path) -> tuple[str, dict[str, str]]:
    """Return (overall_dataset_hash, {filename: sha256}) for the four required files."""
    file_hashes: dict[str, str] = {}
    combined = hashlib.sha256()
    for filename in sorted(REQUIRED_FILES.keys()):
        path = data_dir / filename
        fhash = compute_file_sha256(path)
        file_hashes[filename] = fhash
        combined.update(f"{filename}:{fhash}\n".encode("ascii"))
    return combined.hexdigest(), file_hashes


def validate_input_dir(data_dir: Path) -> dict[str, Path]:
    """Verify all four required CSV files exist, are valid UTF-8, and have required columns."""
    if not data_dir.exists() or not data_dir.is_dir():
        raise InputValidationError(f"Data directory not found: {data_dir}")

    paths: dict[str, Path] = {}
    missing_files: list[str] = []
    for filename in REQUIRED_FILES:
        path = data_dir / filename
        if not path.is_file():
            missing_files.append(filename)
        else:
            paths[filename] = path

    if missing_files:
        joined = ", ".join(missing_files)
        raise InputValidationError(f"Missing required input file(s): {joined}")

    errors: list[str] = []
    for filename, required_cols in REQUIRED_FILES.items():
        path = paths[filename]
        try:
            with path.open("r", encoding="utf-8-sig", newline="") as fh:
                reader = csv.reader(fh)
                header = next(reader, None)
        except UnicodeDecodeError as exc:
            raise InputValidationError(f"File {filename} is not valid UTF-8.") from exc
        except OSError as exc:
            raise InputValidationError(f"Unable to read file {filename}.") from exc

        if header is None:
            errors.append(f"{filename}: file is empty (no header row)")
            continue

        header_set = {col.strip() for col in header}
        missing_cols = [col for col in required_cols if col not in header_set]
        if missing_cols:
            errors.append(f"{filename}: missing required column(s): {', '.join(missing_cols)}")

    if errors:
        raise InputValidationError("Input validation failed: " + "; ".join(errors))

    return paths


def iter_csv_rows(path: Path) -> Iterator[tuple[int, list[str], dict[str, int]]]:
    """Stream (1-based data row_number, raw_row, header_index_map) from a CSV file."""
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        if header is None:
            raise InputValidationError(f"File {path.name} is empty (no header row).")
        col_index = {col.strip(): idx for idx, col in enumerate(header)}
        for row_number, row in enumerate(reader, start=1):
            yield row_number, row, col_index


def get_cell(row: list[str], col_index: dict[str, int], name: str) -> str:
    """Safely fetch a column value from a raw CSV row list."""
    idx = col_index.get(name)
    if idx is None or idx >= len(row):
        return ""
    return row[idx]


def row_digest(row: list[str]) -> bytes:
    """Compact deterministic digest of a raw row for exact duplicate detection."""
    return hashlib.blake2b("\x1f".join(row).encode("utf-8", "replace"), digest_size=16).digest()
