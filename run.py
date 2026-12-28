"""Single-command pipeline runner with safe staging, leak scanning, and release certificate."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import uuid
from datetime import date
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from api import create_app
from config import (
    DEFAULT_AS_OF,
    DEFAULT_CERT_JSON_NAME,
    DEFAULT_CERT_MD_NAME,
    DEFAULT_DB_NAME,
    DEFAULT_KEY_FILE,
    DEFAULT_OUT_DIR,
    DEFAULT_REJECTION_LOG_NAME,
    DEFAULT_STATE_DIR,
    RESEARCH_DIAGNOSIS_CODE,
    RESEARCH_DRUG,
    RESEARCH_LAB_CODE,
    RESEARCH_LAB_OP,
    RESEARCH_LAB_THRESHOLD,
    RESEARCH_LATER_THAN_START,
    RESEARCH_MIN_AGE,
)
from pipeline.certificate import build_certificate_data, sign_certificate, write_certificate
from pipeline.clean import (
    CleaningStats,
    clean_conditions,
    clean_medications,
    clean_patients,
    iter_clean_observations,
    parse_calendar_date,
    write_rejection_log,
)
from pipeline.guard import (
    QueryGuard,
    QueryRefusedError,
    default_research_query,
    unguarded_research_count,
)
from pipeline.ingest import (
    InputValidationError,
    compute_dataset_hash,
    compute_file_sha256,
    validate_input_dir,
)
from pipeline.privacy import build_clean_duckdb, load_or_create_key
from pipeline.verify import (
    format_patient_count,
    independent_research_count,
    run_attack_suite,
    scan_for_leaks,
)


class PipelineFailureError(RuntimeError):
    """Raised when reconciliation, verification, attacks, or leak scan fails."""


def _collect_sample_api_responses(db_path: Path) -> list[tuple[str, str]]:
    """Call /count and /cohort via TestClient using an isolated temporary history."""
    with tempfile.TemporaryDirectory(prefix="clinical_api_scan_") as tmp:
        client = TestClient(create_app(db_path=db_path, history_dir=Path(tmp)))
        payload = {
            "diagnosis_code": RESEARCH_DIAGNOSIS_CODE,
            "drug": RESEARCH_DRUG,
            "min_age_at_first_start": RESEARCH_MIN_AGE,
            "lab_code": RESEARCH_LAB_CODE,
            "comparison": RESEARCH_LAB_OP,
            "threshold": RESEARCH_LAB_THRESHOLD,
            "later_than_first_drug_start": RESEARCH_LATER_THAN_START,
        }
        r1 = client.post("/count", json=payload)
        r2 = client.post("/cohort", json=payload)
        # Also sample an intentionally refused small/invalid response.
        r3 = client.post("/count", json={"diagnosis_code": "INVALID$CODE"})
        return [
            ("api:/count", r1.text),
            ("api:/cohort", r2.text),
            ("api:/count_error", r3.text),
        ]


OUT_MARKER_NAME = ".clinical_platform_out"


def _validate_out_dir(data_dir: Path, out_dir: Path) -> None:
    """Refuse unsafe --out paths before any work; never deletes existing files."""
    data_resolved = data_dir.resolve()
    out_resolved = out_dir.resolve()

    if out_resolved == data_resolved:
        raise InputValidationError("--out cannot be the same as --data.")
    if out_resolved.is_relative_to(data_resolved):
        raise InputValidationError("--out cannot be inside --data.")
    if data_resolved.is_relative_to(out_resolved):
        raise InputValidationError("--out cannot contain --data.")
    if out_resolved.exists() and not out_resolved.is_dir():
        raise InputValidationError("--out path exists and is a file, not a directory.")
    if out_resolved.is_dir():
        entries = list(out_resolved.iterdir())
        if entries and not (out_resolved / OUT_MARKER_NAME).is_file():
            raise InputValidationError(
                "--out is a non-empty directory without a pipeline marker file."
            )


def _atomic_publish(stage_dir: Path, out_dir: Path) -> None:
    """Replace out_dir with stage_dir atomically where supported, rolling back on failure."""
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    backup_dir: Path | None = None
    if out_dir.exists():
        backup_dir = out_dir.parent / f".{out_dir.name}.bak_{uuid.uuid4().hex[:8]}"
        out_dir.rename(backup_dir)
    try:
        shutil.move(str(stage_dir), str(out_dir))
    except Exception:
        if backup_dir is not None and backup_dir.exists() and not out_dir.exists():
            backup_dir.rename(out_dir)
        raise
    else:
        if backup_dir is not None and backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)


def run_pipeline(
    data_dir: Path,
    *,
    out_dir: Path = DEFAULT_OUT_DIR,
    key_file: Path = DEFAULT_KEY_FILE,
    history_dir: Path = DEFAULT_STATE_DIR,
    as_of: date | None = DEFAULT_AS_OF,
    extra_leak_injector=None,
) -> dict[str, Any]:
    """Execute full clinical pipeline in staging and publish only if every check passes."""
    _validate_out_dir(data_dir, out_dir)
    shift_dates = True
    paths = validate_input_dir(data_dir)
    dataset_hash, input_hashes = compute_dataset_hash(data_dir)
    key = load_or_create_key(key_file)

    stage_dir = Path(tempfile.mkdtemp(prefix="clinical_stage_"))
    published = False
    try:
        stats = CleaningStats()
        patients, pii_values = clean_patients(paths["patients.csv"], as_of, stats)
        conditions = clean_conditions(paths["conditions.csv"], patients, as_of, stats)
        medications = clean_medications(paths["medications.csv"], patients, as_of, stats)
        obs_iter = iter_clean_observations(paths["observations.csv"], patients, as_of, stats)

        db_path = stage_dir / DEFAULT_DB_NAME
        build_clean_duckdb(
            db_path=db_path,
            patients=patients,
            conditions=conditions,
            medications=medications,
            observations_iter=obs_iter,
            key=key,
            dataset_hash=dataset_hash,
            as_of=as_of,
            shift_dates=shift_dates,
        )

        if not stats.all_reconciled():
            raise PipelineFailureError("Reconciliation check failed.")

        rej_path = stage_dir / DEFAULT_REJECTION_LOG_NAME
        write_rejection_log(stats.rejection_entries, rej_path)

        sql_count = unguarded_research_count(db_path)
        ind_count = independent_research_count(data_dir, as_of=as_of)
        if sql_count != ind_count:
            raise PipelineFailureError(
                "Independent verification failed: SQL and CSV checks disagreed."
            )

        attack_results = run_attack_suite()
        if not all(item["ok"] for item in attack_results):
            raise PipelineFailureError("Automated privacy attack check failed.")

        output_hashes = {
            DEFAULT_DB_NAME: compute_file_sha256(db_path),
            DEFAULT_REJECTION_LOG_NAME: compute_file_sha256(rej_path),
        }
        cert = build_certificate_data(
            dataset_hash=dataset_hash,
            input_hashes=input_hashes,
            output_hashes=output_hashes,
            as_of=as_of.isoformat() if as_of is not None else "none",
            shift_dates=shift_dates,
            stats=stats,
            sql_count=sql_count,
            independent_count=ind_count,
            # Placeholder filled after leak scan passes below.
            leak_result=scan_for_leaks(pii_values),
            attack_results=attack_results,
        )
        cert_md = stage_dir / DEFAULT_CERT_MD_NAME
        cert_json = stage_dir / DEFAULT_CERT_JSON_NAME
        write_certificate(cert, cert_md, cert_json)

        # Optional test hook (used only by tests to simulate a planted leak).
        if extra_leak_injector is not None:
            extra_leak_injector(stage_dir, pii_values)

        api_responses = _collect_sample_api_responses(db_path)
        leak_result = scan_for_leaks(
            pii_values,
            db_path=db_path,
            text_files=[rej_path, cert_md, cert_json],
            api_responses=api_responses,
        )
        if not leak_result.passed:
            cats = sorted({f["category"] for f in leak_result.findings})
            raise PipelineFailureError(
                f"Leak scan failed: {len(leak_result.findings)} finding(s) in {cats}."
            )

        # Update certificate with finalized leak scan result, sign it, and re-verify for leaks.
        cert["leak_scan"] = {
            "status": "PASS",
            "targets_scanned": leak_result.targets_scanned,
            "finding_count": 0,
        }
        cert = sign_certificate(cert, key)
        write_certificate(cert, cert_md, cert_json)
        final_cert_scan = scan_for_leaks(pii_values, text_files=[cert_md, cert_json])
        if not final_cert_scan.passed:
            raise PipelineFailureError("Leak scan failed on finalized release certificate.")

        (stage_dir / OUT_MARKER_NAME).write_text("clinical-platform-output\n", encoding="utf-8")
        _atomic_publish(stage_dir, out_dir)
        published = True

        # Record the released research query in guard history (skip if suppressed/refused).
        published_db = out_dir / DEFAULT_DB_NAME
        guard = QueryGuard(history_dir=history_dir)
        try:
            guard.run_guarded_query(published_db, default_research_query())
            recorded_in_history = True
            reported_count = format_patient_count(sql_count)
        except QueryRefusedError:
            recorded_in_history = False
            reported_count = "suppressed"

        return {
            "status": "published",
            "dataset_hash": dataset_hash,
            "out_dir": str(out_dir),
            "verification": "MATCH",
            "research_count": reported_count,
            "research_query_recorded": recorded_in_history,
            "reconciliation": cert["reconciliation"],
            "rule_counts": cert["rule_counts"],
            "leak_scan": "PASS",
            "certificate_hmac_sha256": cert["certificate_hmac_sha256"],
            "attack_results": attack_results,
        }
    finally:
        if not published and stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the Mini Clinical Data Platform pipeline.")
    parser.add_argument("--data", required=True, type=Path, help="Path to input CSV folder.")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR, help="Output directory.")
    parser.add_argument("--key", type=Path, default=DEFAULT_KEY_FILE, help="HMAC key file path.")
    parser.add_argument(
        "--history-dir",
        type=Path,
        default=DEFAULT_STATE_DIR,
        help="Directory storing per-dataset query history outside out/.",
    )
    parser.add_argument(
        "--as-of",
        default=None,
        help="Optional cutoff date YYYY-MM-DD (default: none — accept all valid dates).",
    )
    args = parser.parse_args(argv)

    as_of_date: date | None = None
    if args.as_of is not None:
        as_of_date = parse_calendar_date(args.as_of)
        if as_of_date is None:
            print("Error: --as-of must be a valid YYYY-MM-DD date.", file=sys.stderr)
            return 1

    try:
        summary = run_pipeline(
            args.data,
            out_dir=args.out,
            key_file=args.key,
            history_dir=args.history_dir,
            as_of=as_of_date,
        )
    except InputValidationError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except PipelineFailureError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except Exception:
        print("Error: Pipeline failed unexpectedly; no output was published.", file=sys.stderr)
        return 1

    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
