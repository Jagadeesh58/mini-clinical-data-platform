"""Zero-setup adversarial demo exercising bad inputs, leak blocking, and guard attacks.

Runs entirely inside a temporary directory and never touches out/, state/, or real data.
"""

from __future__ import annotations

import json
import tempfile
from datetime import date
from pathlib import Path

from config import REFUSAL_MESSAGE
from pipeline.clean import (
    CleaningStats,
    clean_conditions,
    clean_medications,
    clean_patients,
    iter_clean_observations,
)
from pipeline.guard import QueryGuard, QueryRefusedError
from run import PipelineFailureError, run_pipeline
from tests.fixtures import generate_fake_dataset, write_csv_folder


def _run_case(name: str, expected: str, actual: str, ok: bool) -> dict[str, object]:
    status = "PASS" if ok else "FAIL"
    print(f"[{status}] {name:<36} expected={expected:<18} actual={actual}")
    return {"name": name, "expected": expected, "actual": actual, "ok": ok}


def main() -> int:
    results: list[dict[str, object]] = []
    with tempfile.TemporaryDirectory(prefix="clinical_demo_bad_") as tmp:
        root = Path(tmp)

        # 1. Bad clinical records: wrong unit, impossible date, negative HbA1c, unknown patient
        bad_dir = root / "bad_records"
        write_csv_folder(
            bad_dir,
            patients=[
                ["DEMO-P1", "1980-01-01", "", "", "", "", "Alex", "DemoSurnameX", "1 Rd", "F"]
            ],
            conditions=[
                ["2025-02-30", "", "DEMO-P1", "44054006", "Impossible calendar date"],
                ["2020-01-01", "", "GHOST-UNKNOWN-999", "44054006", "Unknown patient"],
            ],
            medications=[["2020-01-01", "", "GHOST-UNKNOWN-999", "860975", "metformin 500 mg"]],
            observations=[
                ["2020-02-01", "DEMO-P1", "4548-4", "HbA1c", "6.5", "furlongs", "numeric"],
                ["2020-02-02", "DEMO-P1", "4548-4", "HbA1c", "-1.2", "%", "numeric"],
                ["2020-02-03", "GHOST-UNKNOWN-999", "4548-4", "HbA1c", "7.0", "%", "numeric"],
            ],
        )
        as_of = date(2026, 12, 31)
        stats = CleaningStats()
        patients, _ = clean_patients(bad_dir / "patients.csv", as_of, stats)
        clean_conditions(bad_dir / "conditions.csv", patients, as_of, stats)
        clean_medications(bad_dir / "medications.csv", patients, as_of, stats)
        list(iter_clean_observations(bad_dir / "observations.csv", patients, as_of, stats))

        results.append(
            _run_case(
                "wrong_unit_on_hba1c",
                "rejected(>=1)",
                f"unconvertible_unit={stats.rule_counts['unconvertible_unit']}",
                stats.rule_counts["unconvertible_unit"] >= 1,
            )
        )
        results.append(
            _run_case(
                "impossible_date_2025_02_30",
                "rejected(>=1)",
                f"invalid_date={stats.rule_counts['invalid_date']}",
                stats.rule_counts["invalid_date"] >= 1,
            )
        )
        results.append(
            _run_case(
                "negative_hba1c",
                "rejected(>=1)",
                f"negative_hba1c={stats.rule_counts['negative_hba1c']}",
                stats.rule_counts["negative_hba1c"] >= 1,
            )
        )
        results.append(
            _run_case(
                "unknown_patient_rows",
                "rejected(3)",
                f"unknown_patient={stats.rule_counts['unknown_patient']}",
                stats.rule_counts["unknown_patient"] == 3,
            )
        )

        # 2. Missing required input file
        missing_dir = root / "missing_file"
        write_csv_folder(missing_dir, [], [], [], [])
        (missing_dir / "medications.csv").unlink()
        try:
            run_pipeline(
                missing_dir,
                out_dir=root / "out_missing",
                key_file=root / "state" / "hmac.key",
                history_dir=root / "state",
            )
            missing_ok = False
        except Exception:
            missing_ok = not (root / "out_missing").exists()
        results.append(
            _run_case(
                "missing_file_stops_safely",
                "no_publish",
                "no_publish" if missing_ok else "published",
                missing_ok,
            )
        )

        # 3. Planted surname leak inside staged certificate -> run fails, nothing published
        synth_dir = root / "synth"
        generate_fake_dataset(synth_dir, seed=42)
        leak_out = root / "out_leak"

        def _inject_surname(stage_dir: Path, pii_values: dict[str, set[str]]) -> None:
            leaked = sorted(pii_values["surnames"])[0]
            cert_md = stage_dir / "certificate.md"
            cert_md.write_text(cert_md.read_text(encoding="utf-8") + f"\n{leaked}\n", "utf-8")

        try:
            run_pipeline(
                synth_dir,
                out_dir=leak_out,
                key_file=root / "state" / "hmac.key",
                history_dir=root / "state",
                extra_leak_injector=_inject_surname,
            )
            leak_blocked = False
        except PipelineFailureError:
            leak_blocked = not leak_out.exists()
        results.append(
            _run_case(
                "planted_surname_leak",
                "blocked_no_publish",
                "blocked_no_publish" if leak_blocked else "leaked",
                leak_blocked,
            )
        )

        # 4. Query guard attacks (single-patient, complement, swap across restart)
        g_hist = root / "guard_hist"
        g = QueryGuard(g_hist, policy="pairwise")
        try:
            g.evaluate_and_record("demo", 60, {"p1"})
            single_blocked = False
        except QueryRefusedError as exc:
            single_blocked = str(exc) == REFUSAL_MESSAGE
        results.append(
            _run_case(
                "single_patient_query_count_1",
                "refused_identical",
                "refused_identical" if single_blocked else "allowed",
                single_blocked,
            )
        )

        base = {f"p{i}" for i in range(20)}
        g.evaluate_and_record("demo", 60, base)
        g_restart = QueryGuard(g_hist, policy="pairwise")
        try:
            g_restart.evaluate_and_record("demo", 60, (base - {"p0"}) | {"p30"})
            swap_blocked = False
        except QueryRefusedError as exc:
            swap_blocked = str(exc) == REFUSAL_MESSAGE
        results.append(
            _run_case(
                "swapped_patient_after_restart",
                "refused_identical",
                "refused_identical" if swap_blocked else "allowed",
                swap_blocked,
            )
        )

        # 5. Honest known limit of pairwise policy: 3-query inclusion-exclusion bypass
        g3 = QueryGuard(root / "guard_3q", policy="pairwise")
        p = {f"P{i}" for i in range(10)}
        q = {f"Q{i}" for i in range(10)}
        m = {f"M{i}" for i in range(10)}
        n_total = 31
        c1 = g3.evaluate_and_record("demo3q", n_total, p | m)
        c2 = g3.evaluate_and_record("demo3q", n_total, q | m)
        c3 = g3.evaluate_and_record("demo3q", n_total, p | q | {"TARGET"})
        recovered = 2 * n_total - (c1 + c2 + c3)
        results.append(
            _run_case(
                "three_query_bypass_honest_limit",
                "known_limit(1)",
                f"recovered={recovered}",
                recovered == 1,
            )
        )

        # 6. Default approved_templates policy blocks arbitrary multi-filter queries
        from pipeline.guard import is_approved_template, validate_cohort_query

        arbitrary = validate_cohort_query(
            diagnosis_code="44054006", drug="lisinopril", min_age_at_first_start=40
        )
        tmpl_blocked = not is_approved_template(arbitrary)
        results.append(
            _run_case(
                "unapproved_multi_filter_blocked",
                "blocked",
                "blocked" if tmpl_blocked else "allowed",
                tmpl_blocked,
            )
        )

    all_ok = all(bool(r["ok"]) for r in results)
    print(json.dumps({"passed": sum(1 for r in results if r["ok"]), "total": len(results)}))
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
