"""Generate a one-page release certificate (Markdown + JSON) without small patient counts."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pipeline.clean import CleaningStats
from pipeline.verify import LeakScanResult, format_patient_count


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


def verify_certificate_signature(cert_json_path: Path, key_path: Path) -> bool:
    """Verify the HMAC-SHA256 signature of a published certificate.json file."""
    cert = json.loads(cert_json_path.read_text(encoding="utf-8"))
    actual = str(cert.get("certificate_hmac_sha256", ""))
    if not actual:
        return False
    key = bytes.fromhex(key_path.read_text(encoding="ascii").strip())
    expected = hmac.new(key, _canonical_cert_bytes(cert), hashlib.sha256).hexdigest()
    return hmac.compare_digest(actual, expected)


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
    parser = argparse.ArgumentParser(description="Verify a release certificate HMAC signature.")
    parser.add_argument("--cert", required=True, type=Path, help="Path to certificate.json.")
    parser.add_argument("--key", required=True, type=Path, help="Path to local HMAC key file.")
    args = parser.parse_args(argv)

    if not args.cert.is_file() or not args.key.is_file():
        print("Error: Certificate or key file not found.", file=sys.stderr)
        return 1
    try:
        valid = verify_certificate_signature(args.cert, args.key)
    except Exception:
        print("Error: Failed to verify certificate signature.", file=sys.stderr)
        return 1

    if valid:
        print("VALID: release certificate signature verified.")
        return 0
    print(
        "INVALID: release certificate signature mismatch (tampered or wrong key).",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
