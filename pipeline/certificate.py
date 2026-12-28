"""Generate a one-page release certificate (Markdown + JSON) without small patient counts."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from config import (
    CERTIFICATE_SCHEMA_VERSION,
    DEFAULT_CERT_MD_NAME,
    DEFAULT_DB_NAME,
    DEFAULT_REJECTION_LOG_NAME,
)
from pipeline.clean import CleaningStats
from pipeline.ingest import compute_file_sha256
from pipeline.privacy import load_valid_hex_key
from pipeline.verify import LeakScanResult, format_patient_count

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_ALLOWED_OUTPUT_FILES = frozenset({DEFAULT_DB_NAME, DEFAULT_REJECTION_LOG_NAME})

_REQUIRED_CERT_KEYS = frozenset(
    {
        "schema_version",
        "generated_at_utc",
        "dataset_hash",
        "as_of",
        "date_shifted",
        "input_file_hashes",
        "output_file_hashes",
        "reconciliation",
        "all_reconciled",
        "rule_counts",
        "unit_report",
        "drug_report",
        "verification",
        "leak_scan",
        "attack_results",
        "known_limits",
        "certificate_hmac_sha256",
    }
)


def _canonical_cert_bytes(cert: dict[str, Any]) -> bytes:
    """Serialize certificate deterministically without the signature field."""
    unsigned = {k: v for k, v in cert.items() if k != "certificate_hmac_sha256"}
    return json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode()


def sign_certificate(cert: dict[str, Any], key: bytes) -> dict[str, Any]:
    """Attach an HMAC-SHA256 tamper-evidence signature to the certificate dict."""
    sig = hmac.new(key, _canonical_cert_bytes(cert), hashlib.sha256).hexdigest()
    signed = dict(cert)
    signed["certificate_hmac_sha256"] = sig
    return signed


def _is_nonneg_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val >= 0


def _is_safe_basename(name: Any) -> bool:
    if not isinstance(name, str) or not name or name in (".", ".."):
        return False
    if "/" in name or "\\" in name or "\x00" in name:
        return False
    return Path(name).name == name


def _is_hex64(val: Any) -> bool:
    return isinstance(val, str) and bool(_HEX64_RE.fullmatch(val))


def _validate_certificate_schema(cert: dict[str, Any]) -> list[str]:
    """Strictly validate certificate schema version, field sets, types, paths, and hash formats."""
    errors: list[str] = []
    keys = set(cert.keys())
    missing = sorted(_REQUIRED_CERT_KEYS - keys)
    extra = sorted(keys - _REQUIRED_CERT_KEYS)
    if missing:
        errors.append(f"Certificate missing required field(s): {', '.join(missing)}")
    if extra:
        errors.append(f"Certificate contains unexpected field(s): {', '.join(extra)}")
    if errors:
        return errors

    if cert["schema_version"] != CERTIFICATE_SCHEMA_VERSION:
        errors.append("Unsupported certificate schema_version.")
    if not isinstance(cert["generated_at_utc"], str) or not cert["generated_at_utc"].strip():
        errors.append("Certificate generated_at_utc must be a non-empty string.")
    if not _is_hex64(cert["dataset_hash"]):
        errors.append("Certificate dataset_hash must be a 64-character lowercase hex string.")
    if not isinstance(cert["as_of"], str) or not cert["as_of"].strip():
        errors.append("Certificate as_of must be a non-empty string.")
    if not isinstance(cert["date_shifted"], bool):
        errors.append("Certificate date_shifted must be a boolean.")
    if not isinstance(cert["all_reconciled"], bool):
        errors.append("Certificate all_reconciled must be a boolean.")
    if not _is_hex64(cert["certificate_hmac_sha256"]):
        errors.append("Certificate HMAC signature must be a 64-character lowercase hex string.")

    in_hashes = cert["input_file_hashes"]
    if not isinstance(in_hashes, dict) or not in_hashes:
        errors.append("Certificate input_file_hashes must be a non-empty object.")
    else:
        for fname, digest in in_hashes.items():
            if not _is_safe_basename(fname):
                errors.append(f"Unsafe input filename in certificate: {fname!r}")
            if not _is_hex64(digest):
                errors.append(f"Invalid SHA-256 hash format for input file: {fname!r}")

    out_hashes = cert["output_file_hashes"]
    if not isinstance(out_hashes, dict):
        errors.append("Certificate output_file_hashes must be an object.")
    else:
        out_keys = set(out_hashes.keys())
        for fname in sorted(out_keys):
            if not _is_safe_basename(fname) or fname not in _ALLOWED_OUTPUT_FILES:
                errors.append(f"Unexpected or unsafe output file path in certificate: {fname!r}")
        for req_file in sorted(_ALLOWED_OUTPUT_FILES):
            if req_file not in out_hashes:
                errors.append(f"Certificate missing hash for required output: {req_file}")
            elif not _is_hex64(out_hashes[req_file]):
                errors.append(f"Invalid SHA-256 hash format for output file: {req_file}")

    rec = cert["reconciliation"]
    req_rec_keys = {
        "file",
        "rows_read",
        "rows_kept",
        "rows_removed_or_rejected",
        "changed_rows",
        "reconciled",
    }
    if not isinstance(rec, list) or not rec:
        errors.append("Certificate reconciliation must be a non-empty list.")
    else:
        for row in rec:
            if not isinstance(row, dict) or set(row.keys()) != req_rec_keys:
                errors.append("Certificate reconciliation entry has invalid structure.")
                break
            if (
                not _is_safe_basename(row["file"])
                or not _is_nonneg_int(row["rows_read"])
                or not _is_nonneg_int(row["rows_kept"])
                or not _is_nonneg_int(row["rows_removed_or_rejected"])
                or not _is_nonneg_int(row["changed_rows"])
                or not isinstance(row["reconciled"], bool)
            ):
                errors.append("Certificate reconciliation entry has invalid field types.")
                break

    rule_counts = cert["rule_counts"]
    if not isinstance(rule_counts, dict):
        errors.append("Certificate rule_counts must be an object.")
    else:
        for rname, rcount in rule_counts.items():
            if not isinstance(rname, str) or not rname or not _is_nonneg_int(rcount):
                errors.append("Certificate rule_counts has invalid entry.")
                break

    unit_report = cert["unit_report"]
    if (
        not isinstance(unit_report, dict)
        or set(unit_report.keys()) != {"canonical_unit_count", "hba1c_unit"}
        or not _is_nonneg_int(unit_report["canonical_unit_count"])
        or not isinstance(unit_report["hba1c_unit"], str)
    ):
        errors.append("Certificate unit_report has invalid structure or types.")

    drug_report = cert["drug_report"]
    if (
        not isinstance(drug_report, dict)
        or set(drug_report.keys()) != {"unparsed_drug_rows", "unique_unparsed_drug_names"}
        or not _is_nonneg_int(drug_report["unparsed_drug_rows"])
        or not _is_nonneg_int(drug_report["unique_unparsed_drug_names"])
    ):
        errors.append("Certificate drug_report has invalid structure or types.")

    ver = cert["verification"]
    if (
        not isinstance(ver, dict)
        or set(ver.keys()) != {"status", "sql_count", "independent_csv_count"}
        or ver["status"] not in ("MATCH", "FAIL")
        or not isinstance(ver["sql_count"], str)
        or not isinstance(ver["independent_csv_count"], str)
    ):
        errors.append("Certificate verification section has invalid structure or types.")

    ls = cert["leak_scan"]
    if (
        not isinstance(ls, dict)
        or set(ls.keys()) != {"status", "targets_scanned", "finding_count"}
        or ls["status"] not in ("PASS", "FAIL")
        or not isinstance(ls["targets_scanned"], list)
        or not all(isinstance(t, str) for t in ls["targets_scanned"])
        or not _is_nonneg_int(ls["finding_count"])
    ):
        errors.append("Certificate leak_scan section has invalid structure or types.")

    attacks = cert["attack_results"]
    req_atk_keys = {"name", "expected", "actual", "ok"}
    if not isinstance(attacks, list) or not attacks:
        errors.append("Certificate attack_results must be a non-empty list.")
    else:
        for atk in attacks:
            if (
                not isinstance(atk, dict)
                or set(atk.keys()) != req_atk_keys
                or not isinstance(atk["name"], str)
                or not isinstance(atk["expected"], str)
                or not isinstance(atk["actual"], str)
                or not isinstance(atk["ok"], bool)
            ):
                errors.append("Certificate attack_results entry has invalid structure or types.")
                break

    limits = cert["known_limits"]
    if not isinstance(limits, list) or not limits or not all(isinstance(x, str) for x in limits):
        errors.append("Certificate known_limits must be a non-empty list of strings.")

    return errors


def verify_certificate_integrity(
    cert_json_path: Path,
    key_path: Path,
    *,
    out_dir: Path | None = None,
    check_hashes: bool = True,
    check_markdown: bool = True,
) -> tuple[bool, list[str]]:
    """Verify certificate schema, HMAC signature, actual output file hashes, and Markdown copy."""
    errors: list[str] = []
    try:
        cert = json.loads(cert_json_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False, ["Certificate JSON is missing or malformed."]

    if not isinstance(cert, dict):
        return False, ["Certificate JSON must be an object."]

    schema_errors = _validate_certificate_schema(cert)
    if schema_errors:
        return False, schema_errors

    actual_sig: str = cert["certificate_hmac_sha256"]

    try:
        key = load_valid_hex_key(key_path)
    except ValueError:
        return False, ["Signing key file is missing or malformed."]

    expected_sig = hmac.new(key, _canonical_cert_bytes(cert), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(actual_sig, expected_sig):
        errors.append("HMAC signature mismatch (certificate tampered or wrong key).")

    base_dir = (out_dir if out_dir is not None else cert_json_path.parent).resolve()
    if check_hashes:
        out_hashes: dict[str, str] = cert["output_file_hashes"]
        for req_file in sorted(_ALLOWED_OUTPUT_FILES):
            target = (base_dir / req_file).resolve()
            if target.parent != base_dir:
                errors.append(f"Unsafe resolved output path: {req_file}")
                continue
            if not target.is_file():
                errors.append(f"Missing output file: {req_file}")
                continue
            actual_hash = compute_file_sha256(target)
            if not hmac.compare_digest(actual_hash, out_hashes[req_file]):
                errors.append(f"SHA-256 hash mismatch for output file: {req_file}")

    if check_markdown:
        md_path = (base_dir / DEFAULT_CERT_MD_NAME).resolve()
        if md_path.parent != base_dir or not md_path.is_file():
            errors.append(f"Missing Markdown certificate: {DEFAULT_CERT_MD_NAME}")
        else:
            actual_md = md_path.read_text(encoding="utf-8")
            expected_md = render_certificate_markdown(cert)
            if actual_md != expected_md:
                errors.append("Markdown certificate does not match certificate.json.")

    return len(errors) == 0, errors


def verify_certificate_signature(cert_json_path: Path, key_path: Path) -> bool:
    """Verify HMAC signature only (use verify_certificate_integrity for full output checks)."""
    ok, _ = verify_certificate_integrity(
        cert_json_path, key_path, check_hashes=False, check_markdown=False
    )
    return ok


def build_certificate_data(
    *,
    dataset_hash: str,
    input_hashes: dict[str, str],
    output_hashes: dict[str, str],
    as_of: str,
    shift_dates: bool,
    stats: CleaningStats,
    sql_count: int,
    independent_count: int,
    leak_result: LeakScanResult,
    attack_results: list[dict[str, Any]],
) -> dict[str, Any]:
    """Assemble structured release certificate payload with suppressed small patient counts."""
    checks_match = sql_count == independent_count
    reconciliation_rows = [
        {
            "file": fname,
            "rows_read": rec.rows_read,
            "rows_kept": rec.rows_kept,
            "rows_removed_or_rejected": rec.rows_removed_or_rejected,
            "changed_rows": rec.changed_rows,
            "reconciled": rec.reconciled,
        }
        for fname, rec in sorted(stats.reconciliation.items())
    ]

    return {
        "schema_version": CERTIFICATE_SCHEMA_VERSION,
        "generated_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "dataset_hash": dataset_hash,
        "as_of": as_of,
        "date_shifted": shift_dates,
        "input_file_hashes": dict(sorted(input_hashes.items())),
        "output_file_hashes": dict(sorted(output_hashes.items())),
        "reconciliation": reconciliation_rows,
        "all_reconciled": stats.all_reconciled(),
        "rule_counts": dict(sorted(stats.rule_counts.items())),
        "unit_report": {
            "canonical_unit_count": len(stats.canonical_units),
            "hba1c_unit": stats.canonical_units.get("4548-4", "%"),
        },
        "drug_report": {
            "unparsed_drug_rows": stats.unparsed_drug_rows,
            "unique_unparsed_drug_names": stats.unique_unparsed_drug_names,
        },
        "verification": {
            "status": "MATCH" if checks_match else "FAIL",
            "sql_count": format_patient_count(sql_count),
            "independent_csv_count": format_patient_count(independent_count),
        },
        "leak_scan": {
            "status": "PASS" if leak_result.passed else "FAIL",
            "targets_scanned": leak_result.targets_scanned,
            "finding_count": len(leak_result.findings),
        },
        "attack_results": attack_results,
        "known_limits": [
            (
                "Pairwise set-difference checks do not block a crafted 3-query inclusion-exclusion "
                "attack when total population N is known (tested honestly above)."
            ),
            (
                "Identical refusal messages still reveal that a query hit a privacy boundary "
                "(refusal-as-oracle side channel)."
            ),
            (
                "Production deployments require authentication, per-user query budgets, "
                "audit logs, and calibrated differential-privacy noise."
            ),
        ],
    }


def render_certificate_markdown(cert: dict[str, Any]) -> str:
    """Render a concise one-page Markdown release certificate."""
    lines = [
        "# Release Certificate",
        "",
        f"- **Schema version:** `{cert['schema_version']}`",
        f"- **Generated (UTC):** `{cert['generated_at_utc']}`",
        f"- **Dataset hash:** `{cert['dataset_hash']}`",
        f"- **As-of date:** `{cert['as_of']}`",
        f"- **Date shifted:** `{cert['date_shifted']}`",
        f"- **Reconciliation:** `{'PASS' if cert['all_reconciled'] else 'FAIL'}`",
        f"- **Independent verification:** `{cert['verification']['status']}` "
        f"(SQL: `{cert['verification']['sql_count']}`, "
        f"CSV: `{cert['verification']['independent_csv_count']}`)",
        f"- **Leak scan:** `{cert['leak_scan']['status']}` "
        f"(findings: `{cert['leak_scan']['finding_count']}`)",
    ]
    if cert.get("certificate_hmac_sha256"):
        lines.append(f"- **Signature (HMAC-SHA256):** `{cert['certificate_hmac_sha256']}`")
    lines.extend(
        [
            "",
            "## File Hashes (SHA-256)",
            "",
            "| Kind | File | SHA-256 |",
            "| --- | --- | --- |",
        ]
    )
    for name, digest in cert["input_file_hashes"].items():
        lines.append(f"| input | `{name}` | `{digest}` |")
    for name, digest in cert["output_file_hashes"].items():
        lines.append(f"| output | `{name}` | `{digest}` |")

    lines.extend(
        [
            "",
            "## Reconciliation",
            "",
            "| File | Read | Kept | Removed/Rejected | Changed | OK |",
            "| --- | ---: | ---: | ---: | ---: | --- |",
        ]
    )
    for row in cert["reconciliation"]:
        lines.append(
            f"| `{row['file']}` | {row['rows_read']} | {row['rows_kept']} | "
            f"{row['rows_removed_or_rejected']} | {row['changed_rows']} | "
            f"{'yes' if row['reconciled'] else 'NO'} |"
        )

    lines.extend(
        [
            "",
            "## Rows Affected per Rule",
            "",
            "| Rule | Rows |",
            "| --- | ---: |",
        ]
    )
    for rule, count in cert["rule_counts"].items():
        lines.append(f"| `{rule}` | {count} |")

    lines.extend(
        [
            "",
            "## Automated Privacy Attacks (Temporary History)",
            "",
            "| Attack | Expected | Actual |",
            "| --- | --- | --- |",
        ]
    )
    for atk in cert["attack_results"]:
        lines.append(f"| `{atk['name']}` | `{atk['expected']}` | `{atk['actual']}` |")

    lines.extend(["", "## Known Limits", ""])
    for limit in cert["known_limits"]:
        lines.append(f"- {limit}")

    lines.append("")
    return "\n".join(lines)


def write_certificate(cert: dict[str, Any], md_path: Path, json_path: Path) -> None:
    """Write both Markdown and JSON release certificates."""
    md_path.write_text(render_certificate_markdown(cert), encoding="utf-8")
    json_path.write_text(json.dumps(cert, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify release certificate HMAC signature, output hashes, and Markdown."
    )
    parser.add_argument("--cert", required=True, type=Path, help="Path to certificate.json.")
    parser.add_argument("--key", required=True, type=Path, help="Path to local HMAC key file.")
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output directory containing clinical.duckdb and rejection_log.csv.",
    )
    args = parser.parse_args(argv)

    valid, errors = verify_certificate_integrity(args.cert, args.key, out_dir=args.out)
    if valid:
        print("VALID: release certificate signature, output hashes, and Markdown verified.")
        return 0
    for err in errors:
        print(f"INVALID: {err}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
