"""Shared cohort query engine and privacy-preserving query guard for CLI and API."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import duckdb

from config import (
    AGE_CAP,
    MIN_COHORT_COUNT,
    REFUSAL_MESSAGE,
    RESEARCH_DIAGNOSIS_CODE,
    RESEARCH_DRUG,
    RESEARCH_LAB_CODE,
    RESEARCH_LAB_OP,
    RESEARCH_LAB_THRESHOLD,
    RESEARCH_LATER_THAN_START,
    RESEARCH_MIN_AGE,
)
from pipeline.clean import extract_ingredients

_CODE_RE = re.compile(r"^[A-Za-z0-9.\-]{1,40}$")
_DRUG_RE = re.compile(r"^[A-Za-z0-9 +\-]{1,64}$")
_ALLOWED_OPS: dict[str, str] = {
    ">": ">",
    ">=": ">=",
    "<": "<",
    "<=": "<=",
    "=": "=",
    "==": "=",
}


class QueryValidationError(ValueError):
    """Raised on invalid query input. Message never echoes untrusted input."""


class QueryRefusedError(PermissionError):
    """Raised when the privacy guard refuses a query."""

    def __init__(self) -> None:
        super().__init__(REFUSAL_MESSAGE)


@dataclass(frozen=True)
class CohortQuery:
    """Validated structured cohort filter (no free SQL)."""

    diagnosis_code: str | None = None
    drug: str | None = None
    min_age_at_first_start: int | None = None
    lab_code: str | None = None
    comparison: str | None = None
    threshold: float | None = None
    later_than_first_drug_start: bool = False

    def normalized_drug(self) -> str | None:
        if not self.drug:
            return None
        ingredients, ok = extract_ingredients(self.drug)
        if ok and len(ingredients) == 1:
            return ingredients[0]
        return self.drug.strip().lower()

    def canonical_dict(self) -> dict[str, Any]:
        return {
            "diagnosis_code": self.diagnosis_code,
            "drug": self.normalized_drug(),
            "min_age_at_first_start": self.min_age_at_first_start,
            "lab_code": self.lab_code,
            "comparison": self.comparison,
            "threshold": self.threshold,
            "later_than_first_drug_start": self.later_than_first_drug_start,
        }


def validate_cohort_query(
    *,
    diagnosis_code: str | None = None,
    drug: str | None = None,
    min_age_at_first_start: int | None = None,
    lab_code: str | None = None,
    comparison: str | None = None,
    threshold: float | str | Decimal | None = None,
    later_than_first_drug_start: bool = False,
) -> CohortQuery:
    """Strictly validate query parameters. Never echoes invalid input in errors."""
    diag = (
        diagnosis_code.strip()
        if isinstance(diagnosis_code, str) and diagnosis_code.strip()
        else None
    )
    if diag is not None and not _CODE_RE.fullmatch(diag):
        raise QueryValidationError("Invalid diagnosis code format.")

    drug_val = drug.strip() if isinstance(drug, str) and drug.strip() else None
    if drug_val is not None and not _DRUG_RE.fullmatch(drug_val):
        raise QueryValidationError("Invalid drug name format.")

    if min_age_at_first_start is not None:
        if isinstance(min_age_at_first_start, bool) or not isinstance(min_age_at_first_start, int):
            raise QueryValidationError("Minimum age must be an integer.")
        if min_age_at_first_start < 0 or min_age_at_first_start > AGE_CAP:
            raise QueryValidationError(f"Minimum age must be between 0 and {AGE_CAP}.")

    lab = lab_code.strip() if isinstance(lab_code, str) and lab_code.strip() else None
    if lab is not None and not _CODE_RE.fullmatch(lab):
        raise QueryValidationError("Invalid lab code format.")

    op_norm: str | None = None
    if comparison is not None and str(comparison).strip():
        raw_op = str(comparison).strip()
        op_norm = _ALLOWED_OPS.get(raw_op)
        if op_norm is None:
            raise QueryValidationError("Unsupported comparison operator.")

    thresh_float: float | None = None
    if threshold is not None and str(threshold).strip() != "":
        if isinstance(threshold, bool):
            raise QueryValidationError("Invalid threshold value.")
        try:
            dec = Decimal(str(threshold))
        except (InvalidOperation, ValueError):
            raise QueryValidationError("Invalid threshold value.") from None
        if not dec.is_finite():
            raise QueryValidationError("Invalid threshold value.")
        norm_dec = dec.normalize()
        # Allow at most 1 decimal place.
        exp = norm_dec.as_tuple().exponent
        if isinstance(exp, int) and exp < -1:
            raise QueryValidationError("Threshold allows at most one decimal place.")
        thresh_float = float(dec)

    if any(x is not None for x in (op_norm, thresh_float)) and lab is None:
        raise QueryValidationError("Lab code is required when specifying comparison or threshold.")
    if lab is not None and (op_norm is None) != (thresh_float is None):
        raise QueryValidationError("Comparison and threshold must be provided together.")
    if later_than_first_drug_start and (drug_val is None or lab is None):
        raise QueryValidationError("Drug and lab filters are required for later-than-start.")
    if min_age_at_first_start is not None and drug_val is None:
        raise QueryValidationError("Drug filter is required for minimum age at first start.")

    if not any([diag, drug_val, lab]):
        raise QueryValidationError("At least one filter (diagnosis, drug, or lab) is required.")

    return CohortQuery(
        diagnosis_code=diag,
        drug=drug_val,
        min_age_at_first_start=min_age_at_first_start,
        lab_code=lab,
        comparison=op_norm,
        threshold=thresh_float,
        later_than_first_drug_start=bool(later_than_first_drug_start),
    )


def default_research_query() -> CohortQuery:
    """Return the validated CohortQuery for the hackathon research question."""
    return validate_cohort_query(
        diagnosis_code=RESEARCH_DIAGNOSIS_CODE,
        drug=RESEARCH_DRUG,
        min_age_at_first_start=RESEARCH_MIN_AGE,
        lab_code=RESEARCH_LAB_CODE,
        comparison=RESEARCH_LAB_OP,
        threshold=RESEARCH_LAB_THRESHOLD,
        later_than_first_drug_start=RESEARCH_LATER_THAN_START,
    )


def _fetch_dataset_meta(con: duckdb.DuckDBPyConnection) -> tuple[str, int]:
    meta_rows = con.execute("SELECT key, value FROM meta").fetchall()
    meta = dict(meta_rows)
    dataset_hash = meta.get("dataset_hash", "unknown")
    total_pop = con.execute("SELECT COUNT(DISTINCT patient_id) FROM patients").fetchone()[0]
    return dataset_hash, int(total_pop)


def execute_cohort_ids(con: duckdb.DuckDBPyConnection, query: CohortQuery) -> set[str]:
    """Execute parameterized cohort SQL and return matching pseudonymized patient IDs."""
    ctes: list[str] = ["base AS (SELECT patient_id FROM patients)"]
    cte_params: list[Any] = []
    joins: list[str] = []
    wheres: list[str] = []
    where_params: list[Any] = []

    if query.diagnosis_code is not None:
        ctes.append(
            "diag AS ("
            "  SELECT DISTINCT patient_id FROM conditions WHERE code = ?"
            ")"
        )
        cte_params.append(query.diagnosis_code)
        joins.append("INNER JOIN diag ON diag.patient_id = base.patient_id")

    drug_norm = query.normalized_drug()
    if drug_norm is not None:
        # Ingredients column stores sorted pipe-delimited generic names.
        ctes.append(
            "med_rows AS ("
            "  SELECT patient_id, start_date, age_at_start "
            "  FROM medications "
            "  WHERE list_contains(string_split(ingredients, '|'), ?)"
            ")"
        )
        cte_params.append(drug_norm)
        ctes.append(
            "first_med AS ("
            "  SELECT patient_id, MIN(start_date) AS first_start "
            "  FROM med_rows "
            "  GROUP BY patient_id"
            ")"
        )
        if query.min_age_at_first_start is not None:
            # Earliest row's age (computed before shifting, capped at 90).
            ctes.append(
                "first_med_age AS ("
                "  SELECT fm.patient_id, fm.first_start, MAX(mr.age_at_start) AS age_at_first "
                "  FROM first_med fm "
                "  INNER JOIN med_rows mr "
                "    ON mr.patient_id = fm.patient_id AND mr.start_date = fm.first_start "
                "  GROUP BY fm.patient_id, fm.first_start"
                ")"
            )
            joins.append("INNER JOIN first_med_age fm ON fm.patient_id = base.patient_id")
            wheres.append("fm.age_at_first IS NOT NULL AND fm.age_at_first >= ?")
            where_params.append(query.min_age_at_first_start)
        else:
            joins.append("INNER JOIN first_med fm ON fm.patient_id = base.patient_id")

    if query.lab_code is not None:
        if query.comparison is not None and query.threshold is not None:
            op = _ALLOWED_OPS[query.comparison]
            if query.later_than_first_drug_start and drug_norm is not None:
                ctes.append(
                    f"lab_match AS ("
                    f"  SELECT DISTINCT o.patient_id "
                    f"  FROM observations o "
                    f"  INNER JOIN first_med fm ON fm.patient_id = o.patient_id "
                    f"  WHERE o.code = ? AND o.value_num IS NOT NULL "
                    f"    AND o.value_num {op} ? "
                    f"    AND o.obs_date > fm.first_start"
                    f")"
                )
                cte_params.extend([query.lab_code, query.threshold])
            else:
                ctes.append(
                    f"lab_match AS ("
                    f"  SELECT DISTINCT patient_id "
                    f"  FROM observations "
                    f"  WHERE code = ? AND value_num IS NOT NULL "
                    f"    AND value_num {op} ?"
                    f")"
                )
                cte_params.extend([query.lab_code, query.threshold])
        else:
            if query.later_than_first_drug_start and drug_norm is not None:
                ctes.append(
                    "lab_match AS ("
                    "  SELECT DISTINCT o.patient_id "
                    "  FROM observations o "
                    "  INNER JOIN first_med fm ON fm.patient_id = o.patient_id "
                    "  WHERE o.code = ? AND o.obs_date > fm.first_start"
                    ")"
                )
                cte_params.append(query.lab_code)
            else:
                ctes.append(
                    "lab_match AS ("
                    "  SELECT DISTINCT patient_id FROM observations WHERE code = ?"
                    ")"
                )
                cte_params.append(query.lab_code)
        joins.append("INNER JOIN lab_match ON lab_match.patient_id = base.patient_id")

    sql = f"WITH {', '.join(ctes)} SELECT DISTINCT base.patient_id FROM base {' '.join(joins)}"
    if wheres:
        sql += " WHERE " + " AND ".join(wheres)

    rows = con.execute(sql, cte_params + where_params).fetchall()
    return {r[0] for r in rows}


def unguarded_research_count(db_path: Path) -> int:
    """Internal helper for verification only (never printed unsuppressed if < 10)."""
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        return len(execute_cohort_ids(con, default_research_query()))
    finally:
        con.close()


def _hash_member(patient_id: str) -> str:
    return hashlib.sha256(f"hist:{patient_id}".encode()).hexdigest()[:24]


class QueryGuard:
    """Enforces small-cell, complement, and pairwise set-difference protections."""

    def __init__(self, history_dir: Path, min_count: int = MIN_COHORT_COUNT) -> None:
        self.history_dir = history_dir
        self.min_count = min_count

    def history_file(self, dataset_hash: str) -> Path:
        safe_hash = re.sub(r"[^a-f0-9]", "", dataset_hash.lower())[:32] or "unknown"
        return self.history_dir / f"history_{safe_hash}.json"

    def _load_history(self, dataset_hash: str) -> list[set[str]]:
        path = self.history_file(dataset_hash)
        if not path.is_file():
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
        return [set(entry) for entry in data.get("queries", [])]

    def _save_history(self, dataset_hash: str, history: list[set[str]]) -> None:
        self.history_dir.mkdir(parents=True, exist_ok=True)
        path = self.history_file(dataset_hash)
        payload = {
            "dataset_hash": dataset_hash,
            "queries": [sorted(entry) for entry in history],
        }
        tmp_path = path.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(payload), encoding="utf-8")
        tmp_path.replace(path)

    def evaluate_and_record(
        self,
        dataset_hash: str,
        total_population: int,
        member_ids: set[str],
    ) -> int:
        """Apply all guard checks against persisted history; record and return count if safe."""
        count = len(member_ids)
        # Rule 1: refuse counts from 0 to min_count - 1 (0..9).
        if count < self.min_count:
            raise QueryRefusedError()

        # Rule 2: refuse if the rest of the population is 1 to min_count - 1 (1..9).
        remaining = total_population - count
        if 1 <= remaining < self.min_count:
            raise QueryRefusedError()

        # Rule 3: refuse if A - B or B - A has 1 to min_count - 1 (1..9) patients.
        hashed_a = {_hash_member(pid) for pid in member_ids}
        history = self._load_history(dataset_hash)
        for hashed_b in history:
            diff_ab = len(hashed_a - hashed_b)
            diff_ba = len(hashed_b - hashed_a)
            if (1 <= diff_ab < self.min_count) or (1 <= diff_ba < self.min_count):
                raise QueryRefusedError()

        history.append(hashed_a)
        self._save_history(dataset_hash, history)
        return count

    def run_guarded_query(self, db_path: Path, query: CohortQuery) -> dict[str, Any]:
        """Run a validated cohort query through the guard and return aggregate count only."""
        con = duckdb.connect(str(db_path), read_only=True)
        try:
            dataset_hash, total_pop = _fetch_dataset_meta(con)
            member_ids = execute_cohort_ids(con, query)
        finally:
            con.close()

        count = self.evaluate_and_record(dataset_hash, total_pop, member_ids)
        return {
            "count": count,
            "filters": query.canonical_dict(),
        }
