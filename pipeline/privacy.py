"""Privacy primitives: HMAC-SHA256 pseudonyms, fixed non-zero date shifting, and safe DuckDB."""

from __future__ import annotations

import csv
import errno
import hashlib
import hmac
import os
import re
import secrets
import shutil
import tempfile
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

import duckdb

from config import AGE_CAP
from pipeline.clean import (
    CleanCondition,
    CleanMedication,
    CleanObservation,
    CleanPatient,
    completed_years,
)

DEFAULT_MAX_SHIFT_DAYS = 365
_HEX_KEY_RE = re.compile(r"^[0-9a-fA-F]+$")


def load_valid_hex_key(key_path: Path, *, min_bytes: int = 32) -> bytes:
    """Read and strictly validate a hex-encoded secret key file without echoing content."""
    try:
        raw = key_path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError("HMAC key file is unreadable or invalid encoding.") from exc
    if not raw or len(raw) % 2 != 0 or not _HEX_KEY_RE.fullmatch(raw):
        raise ValueError("HMAC key file is malformed (expected hex).")
    key = bytes.fromhex(raw)
    if len(key) < min_bytes:
        raise ValueError(f"HMAC key file is too short; expected at least {min_bytes} bytes.")
    return key


def _write_all_fsync(fd: int, data: bytes) -> None:
    view = memoryview(data)
    written = 0
    while written < len(data):
        n = os.write(fd, view[written:])
        if n <= 0:
            raise OSError("Short write while creating secret key file.")
        written += n
    os.fsync(fd)


def _restrict_key_permissions(key_path: Path) -> None:
    try:
        key_path.chmod(0o600)
    except OSError:
        pass


def load_or_create_key(
    key_path: Path,
    *,
    min_bytes: int = 32,
    max_retries: int = 50,
) -> bytes:
    """Atomically create or load a hex HMAC key across concurrent processes.

    Publishes via fsynced sibling temp file + atomic hard-link (os.link) so racing
    processes never overwrite the winner or read a partially written key.
    """
    if min_bytes < 32:
        raise ValueError("min_bytes must be at least 32.")

    if key_path.is_file():
        return load_valid_hex_key(key_path, min_bytes=min_bytes)

    key_path.parent.mkdir(parents=True, exist_ok=True)
    payload = (secrets.token_bytes(min_bytes).hex() + "\n").encode("ascii")

    for attempt in range(max_retries):
        if key_path.is_file():
            try:
                return load_valid_hex_key(key_path, min_bytes=min_bytes)
            except ValueError:
                # Only retry if another writer may be finishing an external non-atomic write.
                if attempt + 1 >= max_retries:
                    raise
                time.sleep(0.005 * min(attempt + 1, 10))
                continue

        tmp_path = key_path.parent / f".{key_path.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp"
        fd: int | None = None
        try:
            fd = os.open(
                str(tmp_path),
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
            )
            _write_all_fsync(fd, payload)
            os.close(fd)
            fd = None
            _restrict_key_permissions(tmp_path)

            try:
                os.link(str(tmp_path), str(key_path))
                _restrict_key_permissions(key_path)
                return bytes.fromhex(payload.decode("ascii").strip())
            except FileExistsError:
                # Another process won the creation race; read and validate winner's key.
                time.sleep(0.002 * min(attempt + 1, 10))
                continue
            except OSError as exc:
                if exc.errno in (errno.EEXIST,):
                    time.sleep(0.002 * min(attempt + 1, 10))
                    continue
                # Fallback for filesystems that do not support hard links: exclusive create.
                fb_fd: int | None = None
                try:
                    fb_fd = os.open(
                        str(key_path),
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                        0o600,
                    )
                    _write_all_fsync(fb_fd, payload)
                    os.close(fb_fd)
                    fb_fd = None
                    _restrict_key_permissions(key_path)
                    return bytes.fromhex(payload.decode("ascii").strip())
                except FileExistsError:
                    time.sleep(0.005 * min(attempt + 1, 10))
                    continue
                finally:
                    if fb_fd is not None:
                        os.close(fb_fd)
        finally:
            if fd is not None:
                os.close(fd)
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    return load_valid_hex_key(key_path, min_bytes=min_bytes)


def pseudonymize_id(raw_patient_id: str, key: bytes) -> str:
    """Return a stable HMAC-SHA256 pseudonym for a raw patient identifier."""
    digest = hmac.new(key, f"pid:{raw_patient_id}".encode(), hashlib.sha256).hexdigest()
    return f"P_{digest[:24]}"


def patient_date_offset_days(
    raw_patient_id: str,
    key: bytes,
    max_shift_days: int = DEFAULT_MAX_SHIFT_DAYS,
) -> int:
    """Derive a deterministic, fixed, non-zero day offset per patient across all tables."""
    if max_shift_days < 1:
        raise ValueError("max_shift_days must be at least 1.")
    digest = hmac.new(key, f"shift:{raw_patient_id}".encode(), hashlib.sha256).digest()
    span = 2 * max_shift_days
    bucket = int.from_bytes(digest[:8], "big") % span
    if bucket < max_shift_days:
        return -(max_shift_days - bucket)
    return (bucket - max_shift_days) + 1


def shift_date(value: date | None, offset_days: int) -> date | None:
    """Apply a patient's fixed day offset to a calendar date."""
    if value is None:
        return None
    return value + timedelta(days=offset_days)


def capped_age_at(birth_date: date | None, event_date: date) -> int | None:
    """Compute completed years before shifting and cap at AGE_CAP (90 represents 90+)."""
    if birth_date is None:
        return None
    age = completed_years(birth_date, event_date)
    if age < 0:
        return None
    return min(age, AGE_CAP)


@contextmanager
def private_duckdb_temp_dir() -> Iterator[Path]:
    """Create a private temporary directory for DuckDB spills and delete it even on failure."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="clinical_duckdb_tmp_"))
    try:
        yield tmp_dir
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


_NULL_TOKEN = r"\N"


def _fmt_cell(val: object) -> str:
    if val is None:
        return _NULL_TOKEN
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, date):
        return val.isoformat()
    return str(val)


def _bulk_copy_rows(
    con: duckdb.DuckDBPyConnection,
    table: str,
    rows: Iterable[tuple],
    temp_dir: Path,
) -> int:
    """Bulk-load already-pseudonymized, date-shifted rows via DuckDB COPY FROM CSV."""
    csv_path = temp_dir / f"{table}.csv"
    count = 0
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        for row in rows:
            writer.writerow([_fmt_cell(cell) for cell in row])
            count += 1
    if count > 0:
        path_sql = csv_path.as_posix().replace("'", "''")
        null_sql = _NULL_TOKEN.replace("'", "''")
        con.execute(
            f"COPY \"{table}\" FROM '{path_sql}' "
            f"(FORMAT CSV, HEADER false, NULL '{null_sql}', ESCAPE '\"', QUOTE '\"')"
        )
    return count


def build_clean_duckdb(
    db_path: Path,
    patients: dict[str, CleanPatient],
    conditions: list[CleanCondition],
    medications: list[CleanMedication],
    observations_iter,
    key: bytes,
    dataset_hash: str,
    as_of: date | None,
    shift_dates: bool = True,
) -> dict[str, int]:
    """Write minimal, pseudonymized, date-shifted tables into a DuckDB file via bulk COPY."""
    if db_path.exists():
        db_path.unlink()

    pseudo_map: dict[str, str] = {}
    offset_map: dict[str, int] = {}
    for raw_id in sorted(patients.keys()):
        pseudo_map[raw_id] = pseudonymize_id(raw_id, key)
        offset_map[raw_id] = patient_date_offset_days(raw_id, key) if shift_dates else 0

    with private_duckdb_temp_dir() as temp_dir:
        con = duckdb.connect(str(db_path))
        try:
            temp_posix = temp_dir.as_posix().replace("'", "''")
            con.execute(f"SET temp_directory = '{temp_posix}'")
            con.execute("SET enable_progress_bar = false")
            con.execute("SET threads = 1")

            con.execute(
                """
                CREATE TABLE meta (
                    key VARCHAR PRIMARY KEY,
                    value VARCHAR
                );
                CREATE TABLE patients (
                    patient_id VARCHAR PRIMARY KEY,
                    birth_date_known BOOLEAN NOT NULL
                );
                CREATE TABLE conditions (
                    patient_id VARCHAR NOT NULL,
                    code VARCHAR NOT NULL,
                    start_date DATE NOT NULL,
                    stop_date DATE,
                    age_at_start INTEGER
                );
                CREATE TABLE medications (
                    patient_id VARCHAR NOT NULL,
                    code VARCHAR NOT NULL,
                    ingredients VARCHAR NOT NULL,
                    start_date DATE NOT NULL,
                    stop_date DATE,
                    age_at_start INTEGER
                );
                CREATE TABLE observations (
                    patient_id VARCHAR NOT NULL,
                    code VARCHAR NOT NULL,
                    value_num DOUBLE,
                    value_text VARCHAR,
                    unit VARCHAR NOT NULL,
                    obs_date DATE NOT NULL,
                    age_at_obs INTEGER
                );
                """
            )

            con.executemany(
                "INSERT INTO meta (key, value) VALUES (?, ?)",
                [
                    ("dataset_hash", dataset_hash),
                    ("as_of", as_of.isoformat() if as_of is not None else "none"),
                    ("date_shifted", "true" if shift_dates else "false"),
                    ("age_cap", str(AGE_CAP)),
                ],
            )

            patient_rows = sorted(
                (pseudo_map[raw_id], p.birth_date_known) for raw_id, p in patients.items()
            )
            patient_count = _bulk_copy_rows(con, "patients", patient_rows, temp_dir)

            cond_rows = sorted(
                (
                    (
                        pseudo_map[c.raw_patient_id],
                        c.code,
                        shift_date(c.start_date, offset_map[c.raw_patient_id]),
                        shift_date(c.stop_date, offset_map[c.raw_patient_id]),
                        capped_age_at(c.birth_date, c.start_date),
                    )
                    for c in conditions
                ),
                key=lambda r: (
                    r[0],
                    r[1],
                    r[2],
                    r[3] is not None,
                    r[3] or date.min,
                    r[4] if r[4] is not None else -1,
                ),
            )
            cond_count = _bulk_copy_rows(con, "conditions", cond_rows, temp_dir)

            med_rows = sorted(
                (
                    (
                        pseudo_map[m.raw_patient_id],
                        m.code,
                        "|".join(m.ingredients),
                        shift_date(m.start_date, offset_map[m.raw_patient_id]),
                        shift_date(m.stop_date, offset_map[m.raw_patient_id]),
                        capped_age_at(m.birth_date, m.start_date),
                    )
                    for m in medications
                ),
                key=lambda r: (
                    r[0],
                    r[1],
                    r[2],
                    r[3],
                    r[4] is not None,
                    r[4] or date.min,
                    r[5] if r[5] is not None else -1,
                ),
            )
            med_count = _bulk_copy_rows(con, "medications", med_rows, temp_dir)

            def _iter_obs_rows() -> Iterator[tuple]:
                date_cache: dict[tuple[str, date], tuple[str, int | None]] = {}
                for obs in observations_iter:
                    obs_o: CleanObservation = obs
                    raw_pid = obs_o.raw_patient_id
                    dkey = (raw_pid, obs_o.obs_date)
                    cached = date_cache.get(dkey)
                    if cached is None:
                        shifted = (obs_o.obs_date + timedelta(days=offset_map[raw_pid])).isoformat()
                        age_val = capped_age_at(obs_o.birth_date, obs_o.obs_date)
                        cached = (shifted, age_val)
                        date_cache[dkey] = cached
                    yield (
                        pseudo_map[raw_pid],
                        obs_o.code,
                        obs_o.value_num,
                        obs_o.value_text,
                        obs_o.unit,
                        cached[0],
                        cached[1],
                    )

            obs_count = _bulk_copy_rows(con, "observations", _iter_obs_rows(), temp_dir)

            return {
                "patients": patient_count,
                "conditions": cond_count,
                "medications": med_count,
                "observations": obs_count,
            }
        finally:
            con.close()
