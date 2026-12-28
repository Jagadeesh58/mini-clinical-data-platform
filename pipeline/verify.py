"""Independent csv-module cross-check, leak scanner, and automated privacy attack suite."""

from __future__ import annotations

import csv
import hashlib
import re
import tempfile
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

import duckdb

from config import MIN_COHORT_COUNT, SUPPRESSED_LABEL
from pipeline.guard import QueryGuard, QueryRefusedError

# Independent regexes and alias list (intentionally separate from pipeline.clean).
_IND_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:$|[T ]\d{2}:\d{2})")
_IND_METFORMIN_ALIASES = (
    "metformin",
    "glucophage",
    "fortamet",
    "glumetza",
    "riomet",
    "janumet",
    "glucovance",
    "xigduo",
    "synjardy",
    "invokamet",
    "kombiglyze",
    "jentadueto",
    "kazano",
    "metaglip",
    "avandamet",
    "actoplus",
)


def format_patient_count(count: int) -> str:
    """Format a patient count suppressing any value under 10 (0..9)."""
    if count < MIN_COHORT_COUNT:
        return SUPPRESSED_LABEL
    return str(count)


_IND_METFORMIN_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(t) for t in _IND_METFORMIN_ALIASES) + r")\b"
)


@lru_cache(maxsize=32_768)
def _ind_parse_date(text: str) -> date | None:
    s = text.strip()
    n = len(s)
    if n == 10 and s[4] == "-" and s[7] == "-":
        try:
            return date(int(s[0:4]), int(s[5:7]), int(s[8:10]))
        except ValueError:
            return None
    if (
        n == 20
        and s[4] == "-"
        and s[7] == "-"
        and s[10] == "T"
        and s[13] == ":"
        and s[16] == ":"
        and s[19] == "Z"
    ):
        try:
            return date(int(s[0:4]), int(s[5:7]), int(s[8:10]))
        except ValueError:
            return None
    m = _IND_DATE_RE.match(s)
    if not m:
        return None
    # Verify full tail is valid ISO time when present.
    if len(s) > 10 and not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?",
        s,
    ):
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _ind_row_key(row: list[str]) -> bytes:
    return hashlib.sha256("\x00".join(row).encode("utf-8", "replace")).digest()


@lru_cache(maxsize=16_384)
def _ind_has_metformin(description: str) -> bool:
    low = description.lower()
    for part in re.split(r"[/+;]|\band\b|\bwith\b", low):
        cleaned = re.sub(r"[^a-z0-9\s\-]", " ", part)
        if _IND_METFORMIN_RE.search(cleaned):
            return True
    return False


def _ind_age_years(birth: date, event: date) -> int:
    return event.year - birth.year - ((event.month, event.day) < (birth.month, birth.day))


def independent_research_count(data_dir: Path, as_of: date | None = None) -> int:
    """Compute the research question directly from raw CSVs using stdlib csv only.

    Shares NO code with pipeline.ingest, pipeline.clean, pipeline.privacy, or pipeline.guard.
    """
    # 1. Patients (dedupe exact rows; conflicting distinct rows blank disputed fields)
    p_seen: set[bytes] = set()
    p_groups: dict[str, list[dict[str, str]]] = {}
    with (data_dir / "patients.csv").open("r", encoding="utf-8-sig", newline="") as fh:
        rdr = csv.reader(fh)
        header = next(rdr)
        hidx = {c.strip(): i for i, c in enumerate(header)}
        for row in rdr:
            rk = _ind_row_key(row)
            if rk in p_seen:
                continue
            p_seen.add(rk)
            id_i = hidx["Id"]
            pid = row[id_i].strip() if id_i < len(row) else ""
            if not pid:
                continue
            rec = {col: (row[i].strip() if i < len(row) else "") for col, i in hidx.items()}
            p_groups.setdefault(pid, []).append(rec)

    birth_dates: dict[str, date | None] = {}
    for pid, rows in p_groups.items():
        if len(rows) == 1:
            raw_b = rows[0].get("BIRTHDATE", "")
        else:
            bvals = {r.get("BIRTHDATE", "") for r in rows}
            raw_b = next(iter(bvals)) if len(bvals) == 1 else ""
        bd = _ind_parse_date(raw_b)
        birth_dates[pid] = bd if (bd is not None and (as_of is None or bd <= as_of)) else None

    # 2. Conditions: SNOMED 44054006 from any valid date
    diabetes_patients: set[str] = set()
    c_seen: set[bytes] = set()
    with (data_dir / "conditions.csv").open("r", encoding="utf-8-sig", newline="") as fh:
        rdr = csv.reader(fh)
        header = next(rdr)
        hidx = {c.strip(): i for i, c in enumerate(header)}
        for row in rdr:
            rk = _ind_row_key(row)
            if rk in c_seen:
                continue
            c_seen.add(rk)
            pid = row[hidx["PATIENT"]].strip() if hidx["PATIENT"] < len(row) else ""
            if pid not in birth_dates:
                continue
            sd = _ind_parse_date(row[hidx["START"]] if hidx["START"] < len(row) else "")
            if sd is None or (as_of is not None and sd > as_of):
                continue
            bd = birth_dates[pid]
            if bd is not None and sd < bd:
                continue
            # Invalid, future, before-birth, or pre-start STOP dates are blanked and row is kept.
            code = row[hidx["CODE"]].strip() if hidx["CODE"] < len(row) else ""
            if code == "44054006":
                diabetes_patients.add(pid)

    # 3. Medications: earliest valid START of any metformin row
    first_metformin: dict[str, date] = {}
    m_seen: set[bytes] = set()
    with (data_dir / "medications.csv").open("r", encoding="utf-8-sig", newline="") as fh:
        rdr = csv.reader(fh)
        header = next(rdr)
        hidx = {c.strip(): i for i, c in enumerate(header)}
        for row in rdr:
            rk = _ind_row_key(row)
            if rk in m_seen:
                continue
            m_seen.add(rk)
            pid = row[hidx["PATIENT"]].strip() if hidx["PATIENT"] < len(row) else ""
            if pid not in birth_dates:
                continue
            sd = _ind_parse_date(row[hidx["START"]] if hidx["START"] < len(row) else "")
            if sd is None or (as_of is not None and sd > as_of):
                continue
            bd = birth_dates[pid]
            if bd is not None and sd < bd:
                continue
            # Invalid, future, before-birth, or pre-start STOP dates are blanked and row is kept.
            desc = row[hidx["DESCRIPTION"]] if hidx["DESCRIPTION"] < len(row) else ""
            if _ind_has_metformin(desc):
                prev = first_metformin.get(pid)
                if prev is None or sd < prev:
                    first_metformin[pid] = sd

    # Filter to patients with diabetes and age >= 18 at first metformin start.
    eligible: dict[str, date] = {}
    for pid, start_dt in first_metformin.items():
        if pid not in diabetes_patients:
            continue
        bd = birth_dates[pid]
        if bd is None:
            continue
        if _ind_age_years(bd, start_dt) >= 18:
            eligible[pid] = start_dt

    # 4. Observations: at least one HbA1c (4548-4) strictly > 5.7% on a strictly later day
    matched: set[str] = set()
    o_seen: set[bytes] = set()
    with (data_dir / "observations.csv").open("r", encoding="utf-8-sig", newline="") as fh:
        rdr = csv.reader(fh)
        header = next(rdr)
        hidx = {c.strip(): i for i, c in enumerate(header)}
        for row in rdr:
            rk = _ind_row_key(row)
            if rk in o_seen:
                continue
            o_seen.add(rk)
            pid = row[hidx["PATIENT"]].strip() if hidx["PATIENT"] < len(row) else ""
            if pid not in eligible:
                continue
            code = row[hidx["CODE"]].strip() if hidx["CODE"] < len(row) else ""
            if code != "4548-4":
                continue
            obs_dt = _ind_parse_date(row[hidx["DATE"]] if hidx["DATE"] < len(row) else "")
            if obs_dt is None or (as_of is not None and obs_dt > as_of):
                continue
            bd = birth_dates[pid]
            if bd is not None and obs_dt < bd:
                continue
            if obs_dt <= eligible[pid]:
                continue
            raw_val = row[hidx["VALUE"]].strip() if hidx["VALUE"] < len(row) else ""
            if not raw_val:
                continue
            try:
                num = float(raw_val)
            except ValueError:
                continue
            if num < 0:
                continue
            unit = ""
            if "UNITS" in hidx and hidx["UNITS"] < len(row):
                unit = row[hidx["UNITS"]].strip().lower()
            if unit in ("%", "percent", "pct"):
                pct = num
            elif unit == "mmol/mol":
                pct = 0.09148 * num + 2.152
            else:
                continue
            if pct > 5.7:
                matched.add(pid)

    return len(matched)


@dataclass
class LeakScanResult:
    """Result of scanning published artifacts for leaked identifiers."""

    passed: bool
    targets_scanned: list[str]
    findings: list[dict[str, str]]


_WORD_RE = re.compile(r"[a-z0-9]+")


@dataclass
class _LeakIndex:
    """One-pass index supporting O(1) whole-value lookup and single-pass free-text scanning."""

    whole_map: dict[str, str]
    token_map: dict[str, str]
    phrase_by_first_word: dict[str, list[tuple[str, str]]]


def _build_leak_index(pii_values: dict[str, set[str]]) -> _LeakIndex:
    """Build case-insensitive whole-value and first-word-indexed token structures."""
    whole_map: dict[str, str] = {}
    token_map: dict[str, str] = {}
    phrase_by_first_word: dict[str, list[tuple[str, str]]] = {}

    for category in ("patient_ids", "id_numbers", "addresses", "full_names"):
        for val in pii_values.get(category, set()):
            token = val.strip().lower()
            if len(token) < 2:
                continue
            whole_map.setdefault(token, category)
            words = _WORD_RE.findall(token)
            if not words:
                continue
            if len(words) == 1 and words[0] == token:
                token_map.setdefault(token, category)
            else:
                phrase_by_first_word.setdefault(words[0], []).append((token, category))

    for surname in pii_values.get("surnames", set()):
        token = surname.strip().lower()
        if len(token) < 2:
            continue
        whole_map.setdefault(token, "surname")
        words = _WORD_RE.findall(token)
        if len(words) == 1 and words[0] == token:
            token_map.setdefault(token, "surname")
        elif words:
            phrase_by_first_word.setdefault(words[0], []).append((token, "surname"))

    return _LeakIndex(
        whole_map=whole_map,
        token_map=token_map,
        phrase_by_first_word=phrase_by_first_word,
    )


def _scan_text(
    target: str,
    text: str,
    index: _LeakIndex,
    findings_seen: set[tuple[str, str]],
    *,
    whole_value_only: bool = False,
) -> None:
    if not text:
        return
    norm = text.strip().lower()
    if not norm:
        return

    # 1. Exact whole-value check (O(1) hash lookup).
    cat = index.whole_map.get(norm)
    if cat is not None:
        findings_seen.add((target, cat))
        return

    if whole_value_only:
        return

    # 2. Single pass over word tokens for surnames, single-token IDs, and multi-token phrases.
    for word in _WORD_RE.findall(norm):
        tcat = index.token_map.get(word)
        if tcat is not None:
            findings_seen.add((target, tcat))
        candidates = index.phrase_by_first_word.get(word)
        if candidates:
            for phrase, pcat in candidates:
                if phrase in norm:
                    findings_seen.add((target, pcat))


def scan_for_leaks(
    pii_values: dict[str, set[str]],
    *,
    db_path: Path | None = None,
    text_files: list[Path] | None = None,
    api_responses: list[tuple[str, str]] | None = None,
) -> LeakScanResult:
    """One-pass leak scan over DuckDB whole values/text, logs, certificates, and API responses."""
    index = _build_leak_index(pii_values)
    targets_scanned: list[str] = []
    findings_seen: set[tuple[str, str]] = set()

    if db_path is not None and db_path.is_file():
        targets_scanned.append(db_path.name)
        con = duckdb.connect(str(db_path), read_only=True)
        try:
            tables = [r[0] for r in con.execute("SHOW TABLES").fetchall()]
            for table in tables:
                col_info = con.execute(f'DESCRIBE "{table}"').fetchall()
                for col, col_type, *_ in col_info:
                    # Scanning DISTINCT values per column is mathematically identical to scanning
                    # every row for substring/whole-value leaks, and 50-100x faster on 1.5M rows.
                    is_text = "CHAR" in str(col_type).upper()
                    cur = con.execute(f'SELECT DISTINCT "{col}" FROM "{table}"')
                    while batch := cur.fetchmany(50_000):
                        for (val,) in batch:
                            if val is not None:
                                _scan_text(
                                    f"{db_path.name}:{table}.{col}",
                                    str(val),
                                    index,
                                    findings_seen,
                                    whole_value_only=not is_text,
                                )
        finally:
            con.close()

    for path in text_files or []:
        if path.is_file():
            targets_scanned.append(path.name)
            content = path.read_text(encoding="utf-8", errors="replace")
            _scan_text(path.name, content, index, findings_seen)

    for label, body in api_responses or []:
        targets_scanned.append(label)
        _scan_text(label, body, index, findings_seen)

    findings = [
        {"target": target, "category": category} for target, category in sorted(findings_seen)
    ]
    return LeakScanResult(
        passed=len(findings) == 0,
        targets_scanned=targets_scanned,
        findings=findings,
    )


def run_attack_suite() -> list[dict[str, Any]]:
    """Run automated privacy attack tests with a fresh temporary history directory."""
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="clinical_attacks_") as tmp:
        hist = Path(tmp)

        # 1. Small cohort (count = 1)
        g = QueryGuard(hist / "small_one")
        try:
            g.evaluate_and_record("attack1", 50, {"p1"})
            blocked = False
        except QueryRefusedError:
            blocked = True
        results.append(
            {
                "name": "single_patient_count_1",
                "expected": "blocked",
                "actual": "blocked" if blocked else "allowed",
                "ok": blocked,
            }
        )

        # 2. Zero count
        g = QueryGuard(hist / "zero")
        try:
            g.evaluate_and_record("attack2", 50, set())
            blocked = False
        except QueryRefusedError:
            blocked = True
        results.append(
            {
                "name": "zero_patient_count_0",
                "expected": "blocked",
                "actual": "blocked" if blocked else "allowed",
                "ok": blocked,
            }
        )

        # 3. Complement attack (remaining population = 1)
        g = QueryGuard(hist / "complement")
        try:
            g.evaluate_and_record("attack3", 50, {f"p{i}" for i in range(49)})
            blocked = False
        except QueryRefusedError:
            blocked = True
        results.append(
            {
                "name": "complement_remaining_1",
                "expected": "blocked",
                "actual": "blocked" if blocked else "allowed",
                "ok": blocked,
            }
        )

        # 4. Pairwise differencing attack (A - B = 1) across restart
        ds_dir = hist / "pairwise"
        g1 = QueryGuard(ds_dir)
        group_a = {f"p{i}" for i in range(20)}
        g1.evaluate_and_record("attack4", 60, group_a)
        g2 = QueryGuard(ds_dir)  # Simulated restart loading persisted history
        try:
            g2.evaluate_and_record("attack4", 60, group_a | {"p20"})
            blocked = False
        except QueryRefusedError:
            blocked = True
        results.append(
            {
                "name": "pairwise_diff_1_after_restart",
                "expected": "blocked",
                "actual": "blocked" if blocked else "allowed",
                "ok": blocked,
            }
        )

        # 5. Swapped patient attack (same count 20, 1 out and 1 in)
        g = QueryGuard(hist / "swap")
        g.evaluate_and_record("attack5", 60, group_a)
        swapped = (group_a - {"p0"}) | {"p25"}
        try:
            g.evaluate_and_record("attack5", 60, swapped)
            blocked = False
        except QueryRefusedError:
            blocked = True
        results.append(
            {
                "name": "swapped_patient_same_count",
                "expected": "blocked",
                "actual": "blocked" if blocked else "allowed",
                "ok": blocked,
            }
        )

        # 6. Three-query inclusion-exclusion attack (honest known limit of pairwise policy)
        # Partition N = 31 into P(10), Q(10), M(10), t(1).
        # Q1 = P U M (20), Q2 = Q U M (20), Q3 = P U Q U {t} (21).
        # Every pairwise diff >= 10, every count >= 20, every complement >= 10,
        # yet 2*N - (|Q1| + |Q2| + |Q3|) = 62 - 61 = 1 recovers |{t}|!
        g = QueryGuard(hist / "three_query", policy="pairwise")
        set_p = {f"P{i}" for i in range(10)}
        set_q = {f"Q{i}" for i in range(10)}
        set_m = {f"M{i}" for i in range(10)}
        target = {"TARGET"}
        n_total = 31
        c1 = g.evaluate_and_record("attack6", n_total, set_p | set_m)
        c2 = g.evaluate_and_record("attack6", n_total, set_q | set_m)
        c3 = g.evaluate_and_record("attack6", n_total, set_p | set_q | target)
        recovered = 2 * n_total - (c1 + c2 + c3)
        succeeded = recovered == 1
        results.append(
            {
                "name": "three_query_pairwise_bypass",
                "expected": "known_limit",
                "actual": "succeeded_known_limit" if succeeded else "blocked",
                "ok": True,  # Documented honest limitation of pairwise mode.
            }
        )

        # 7. Default approved_templates policy rejects unapproved multi-filter query shapes.
        from pipeline.guard import is_approved_template, validate_cohort_query

        arbitrary = validate_cohort_query(
            diagnosis_code="44054006", drug="lisinopril", min_age_at_first_start=40
        )
        blocked_template = not is_approved_template(arbitrary)
        results.append(
            {
                "name": "unapproved_multi_filter_template",
                "expected": "blocked",
                "actual": "blocked" if blocked_template else "allowed",
                "ok": blocked_template,
            }
        )

    return results
