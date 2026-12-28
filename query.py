"""CLI for guarded cohort queries (shares pipeline.guard with api.py)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from config import DEFAULT_DB_NAME, DEFAULT_GUARD_POLICY, DEFAULT_OUT_DIR, DEFAULT_STATE_DIR
from pipeline.guard import (
    QueryGuard,
    QueryRefusedError,
    QueryValidationError,
    validate_cohort_query,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a guarded cohort count query.")
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_OUT_DIR / DEFAULT_DB_NAME,
        help="Path to published DuckDB database.",
    )
    parser.add_argument(
        "--history-dir",
        type=Path,
        default=DEFAULT_STATE_DIR,
        help="Directory storing per-dataset query history outside out/.",
    )
    parser.add_argument("--diagnosis", default=None, help="SNOMED diagnosis code (e.g. 44054006).")
    parser.add_argument("--drug", default=None, help="Drug name or alias (e.g. metformin).")
    parser.add_argument(
        "--min-age", type=int, default=None, help="Minimum age at first drug start."
    )
    parser.add_argument("--lab", default=None, help="LOINC lab code (e.g. 4548-4).")
    parser.add_argument("--unit", default=None, help="Expected canonical lab unit (e.g. %%).")
    parser.add_argument("--op", default=None, help="Comparison operator: >, >=, <, <=, =.")
    parser.add_argument("--threshold", default=None, help="Numeric threshold (max 1 decimal).")
    parser.add_argument(
        "--policy",
        choices=("approved_templates", "pairwise"),
        default=DEFAULT_GUARD_POLICY,
        help="Disclosure policy (default: approved_templates).",
    )
    parser.add_argument(
        "--later-than-start",
        action="store_true",
        help="Require lab date strictly later than first drug start date.",
    )
    args = parser.parse_args(argv)

    if not args.db.is_file():
        print(json.dumps({"error": "Database file not found."}), file=sys.stderr)
        return 1

    try:
        query = validate_cohort_query(
            diagnosis_code=args.diagnosis,
            drug=args.drug,
            min_age_at_first_start=args.min_age,
            lab_code=args.lab,
            comparison=args.op,
            threshold=args.threshold,
            later_than_first_drug_start=args.later_than_start,
            unit=args.unit,
        )
        guard = QueryGuard(history_dir=args.history_dir, policy=args.policy)
        result = guard.run_guarded_query(args.db, query)
    except QueryRefusedError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2
    except QueryValidationError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1
    except Exception:
        print(json.dumps({"error": "Query failed."}), file=sys.stderr)
        return 1

    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
