"""Cleaning, normalization, rejection logging, and reconciliation rules."""

from __future__ import annotations

import csv
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path

from config import HBA1C_CANONICAL_UNIT, HBA1C_CODE
from pipeline.ingest import get_cell, iter_csv_rows, row_digest

_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_ISO_TS_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?$"
)

# Short, explicit brand-to-generic alias map (lowercase keys).
BRAND_ALIASES: dict[str, tuple[str, ...]] = {
    "glucophage xr": ("metformin",),
    "glucophage": ("metformin",),
    "fortamet": ("metformin",),
    "glumetza": ("metformin",),
    "riomet": ("metformin",),
    "janumet": ("metformin", "sitagliptin"),
    "glucovance": ("glyburide", "metformin"),
    "xigduo": ("dapagliflozin", "metformin"),
    "synjardy": ("empagliflozin", "metformin"),
    "invokamet": ("canagliflozin", "metformin"),
    "kombiglyze": ("metformin", "saxagliptin"),
    "jentadueto": ("linagliptin", "metformin"),
    "kazano": ("alogliptin", "metformin"),
    "metaglip": ("glipizide", "metformin"),
    "avandamet": ("metformin", "rosiglitazone"),
    "actoplus": ("metformin", "pioglitazone"),
    "epogen": ("epoetin alfa",),
    "januvia": ("sitagliptin",),
    "jardiance": ("empagliflozin",),
    "farxiga": ("dapagliflozin",),
    "invokana": ("canagliflozin",),
    "ozempic": ("semaglutide",),
    "wegovy": ("semaglutide",),
    "rybelsus": ("semaglutide",),
    "glucotrol": ("glipizide",),
    "amaryl": ("glimepiride",),
    "lantus": ("insulin glargine",),
    "humalog": ("insulin lispro",),
    "novolog": ("insulin aspart",),
    "lipitor": ("atorvastatin",),
    "crestor": ("rosuvastatin",),
    "zocor": ("simvastatin",),
    "prinivil": ("lisinopril",),
    "zestril": ("lisinopril",),
    "norvasc": ("amlodipine",),
    "cozaar": ("losartan",),
    "tylenol": ("acetaminophen",),
    "advil": ("ibuprofen",),
    "motrin": ("ibuprofen",),
    "lasix": ("furosemide",),
    "synthroid": ("levothyroxine",),
    "prilosec": ("omeprazole",),
    "nexium": ("esomeprazole",),
    "plavix": ("clopidogrel",),
    "coumadin": ("warfarin",),
    "eliquis": ("apixaban",),
    "xarelto": ("rivaroxaban",),
}

# Known generic ingredients sorted longest-first during matching.
KNOWN_GENERICS: tuple[str, ...] = tuple(
    sorted(
        {
            "metformin",
            "sitagliptin",
            "saxagliptin",
            "linagliptin",
            "alogliptin",
            "empagliflozin",
            "dapagliflozin",
            "canagliflozin",
            "glyburide",
            "glipizide",
            "glimepiride",
            "pioglitazone",
            "rosiglitazone",
            "semaglutide",
            "liraglutide",
            "dulaglutide",
            "exenatide",
            "insulin glargine",
            "insulin lispro",
            "insulin aspart",
            "insulin detemir",
            "insulin isophane",
            "insulin human",
            "insulin",
            "lisinopril",
            "enalapril",
            "ramipril",
            "losartan",
            "valsartan",
            "amlodipine",
            "hydrochlorothiazide",
            "furosemide",
            "chlorthalidone",
            "metoprolol",
            "atenolol",
            "carvedilol",
            "propranolol",
            "atorvastatin",
            "simvastatin",
            "rosuvastatin",
            "pravastatin",
            "aspirin",
            "clopidogrel",
            "warfarin",
            "apixaban",
            "rivaroxaban",
            "heparin",
            "enoxaparin",
            "acetaminophen",
            "ibuprofen",
            "naproxen",
            "amoxicillin",
            "clavulanate",
            "azithromycin",
            "ciprofloxacin",
            "levothyroxine",
            "omeprazole",
            "pantoprazole",
            "esomeprazole",
            "albuterol",
            "fluticasone",
            "montelukast",
            "prednisone",
            "dexamethasone",
            "sertraline",
            "fluoxetine",
            "escitalopram",
            "citalopram",
            "bupropion",
            "gabapentin",
            "pregabalin",
            "oxycodone",
            "morphine",
            "tramadol",
            "naloxone",
            "buprenorphine",
            "epinephrine",
            "nitroglycerin",
            "potassium chloride",
            "sodium chloride",
            "ferrous sulfate",
            "folic acid",
            "cholecalciferol",
            "cyanocobalamin",
            "ergocalciferol",
            "calcium carbonate",
            "sildenafil",
            "tamsulosin",
            "finasteride",
            "diphenhydramine",
            "cetirizine",
            "loratadine",
            "ondansetron",
            "ceftriaxone",
            "penicillin",
            "doxycycline",
            "metronidazole",
            "vancomycin",
            "fluconazole",
            "acyclovir",
            "tenofovir",
            "emtricitabine",
            "efavirenz",
            "levonorgestrel",
            "ethinyl estradiol",
            "norethindrone",
            "tamoxifen",
            "paclitaxel",
            "cisplatin",
            "docetaxel",
            "carboplatin",
            "gemcitabine",
            "trastuzumab",
            "bevacizumab",
            "alendronate",
            "allopurinol",
            "colchicine",
            "digoxin",
            "spironolactone",
            "diltiazem",
            "verapamil",
            "hydralazine",
            "clonidine",
            "epoetin alfa",
            "etoposide",
            "alteplase",
            "alendronic acid",
            "leuprolide",
            "meperidine",
            "galantamine",
            "captopril",
            "leucovorin",
            "oxaliplatin",
            "medroxyprogesterone",
            "memantine",
            "etonogestrel",
            "nicotine",
            "donepezil",
            "nitrofurantoin",
            "phenazopyridine",
            "hydrocortisone",
            "mestranol",
            "norethynodrel",
            "epirubicin",
            "atropine",
            "amiodarone",
        },
        key=len,
        reverse=True,
    )
)

_COMBO_SPLIT_RE = re.compile(r"\s*(?:/|\+|;|\bwith\b|\band\b)\s*", re.IGNORECASE)

_UNIT_ALIASES: dict[str, str] = {
    "%": "%",
    "percent": "%",
    "pct": "%",
    "mmol/mol": "mmol/mol",
    "mmol/l": "mmol/L",
    "mg/dl": "mg/dL",
    "mg/l": "mg/L",
    "g/dl": "g/dL",
    "g/l": "g/L",
    "umol/l": "umol/L",
    "µmol/l": "umol/L",
    "cm": "cm",
    "m": "m",
    "in": "[in_i]",
    "[in_i]": "[in_i]",
    "kg": "kg",
    "g": "g",
    "lb": "[lb_av]",
    "lbs": "[lb_av]",
    "[lb_av]": "[lb_av]",
    "cel": "Cel",
    "c": "Cel",
    "degc": "Cel",
    "deg c": "Cel",
    "°c": "Cel",
    "[degf]": "[degF]",
    "f": "[degF]",
    "degf": "[degF]",
    "deg f": "[degF]",
    "°f": "[degF]",
    "mmhg": "mm[Hg]",
    "mm[hg]": "mm[Hg]",
}

# Factor maps convert unit -> base unit within each physical dimension.
_LINEAR_GROUPS: tuple[dict[str, float], ...] = (
    {"m": 1.0, "cm": 0.01, "[in_i]": 0.0254},
    {"kg": 1.0, "g": 0.001, "[lb_av]": 0.45359237},
    {"g/L": 1.0, "g/dL": 10.0, "mg/dL": 0.01, "mg/L": 0.001},
    {"U/L": 1.0, "[iU]/L": 1.0},
)

# Code-specific molar-to-mass conversion factors: mg/dL = other * factor.
_CODE_MGDL_FACTORS: dict[str, tuple[str, float]] = {
    "2339-0": ("mmol/L", 18.0182),
    "2345-7": ("mmol/L", 18.0182),
    "1558-6": ("mmol/L", 18.0182),
    "2093-3": ("mmol/L", 38.67),
    "18262-6": ("mmol/L", 38.67),
    "2085-9": ("mmol/L", 38.67),
    "2571-8": ("mmol/L", 88.57),
    "2160-0": ("umol/L", 1.0 / 88.4),
    "38483-4": ("umol/L", 1.0 / 88.4),
}


@dataclass
class CleanPatient:
    """Internal cleaned patient record (never written raw to output DB)."""

    raw_id: str
    birth_date: date | None
    birth_date_known: bool
    disputed_fields: tuple[str, ...] = ()


@dataclass
class CleanCondition:
    """Cleaned condition row before pseudonymization and date shifting."""

    raw_patient_id: str
    code: str
    start_date: date
    stop_date: date | None
    birth_date: date | None


@dataclass
class CleanMedication:
    """Cleaned medication row before pseudonymization and date shifting."""

    raw_patient_id: str
    code: str
    ingredients: tuple[str, ...]
    start_date: date
    stop_date: date | None
    birth_date: date | None


@dataclass
class CleanObservation:
    """Cleaned observation row before pseudonymization and date shifting."""

    raw_patient_id: str
    code: str
    value_num: float | None
    value_text: str | None
    unit: str
    obs_date: date
    birth_date: date | None


@dataclass
class FileReconciliation:
    """Row accounting for a single input file."""

    file: str
    rows_read: int = 0
    rows_kept: int = 0
    rows_removed_or_rejected: int = 0
    changed_rows: int = 0

    @property
    def reconciled(self) -> bool:
        return self.rows_read == (self.rows_kept + self.rows_removed_or_rejected)


@dataclass
class CleaningStats:
    """Aggregated reconciliation, rule counts, unit report, and drug report."""

    reconciliation: dict[str, FileReconciliation] = field(default_factory=dict)
    rule_counts: Counter[str] = field(default_factory=Counter)
    canonical_units: dict[str, str] = field(default_factory=dict)
    unparsed_drug_rows: int = 0
    unique_unparsed_drug_names: int = 0
    rejection_entries: list[tuple[str, int, str]] = field(default_factory=list)

    def reject(self, filename: str, row_number: int, rule: str) -> None:
        self.rejection_entries.append((filename, row_number, rule))
        self.rule_counts[rule] += 1
        self.reconciliation[filename].rows_removed_or_rejected += 1

    def note_change(self, rule: str) -> None:
        self.rule_counts[rule] += 1

    def all_reconciled(self) -> bool:
        return all(rec.reconciled for rec in self.reconciliation.values())


def write_rejection_log(entries: list[tuple[str, int, str]], path: Path) -> None:
    """Write rejection log with strictly three columns: file, row_number, rule."""
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["file", "row_number", "rule"])
        writer.writerows(entries)


@lru_cache(maxsize=32_768)
def _parse_calendar_date_cached(text: str) -> date | None:
    n = len(text)
    if n == 10 and text[4] == "-" and text[7] == "-":
        try:
            return date(int(text[0:4]), int(text[5:7]), int(text[8:10]))
        except ValueError:
            return None
    if (
        n == 20
        and text[4] == "-"
        and text[7] == "-"
        and text[10] == "T"
        and text[13] == ":"
        and text[16] == ":"
        and text[19] == "Z"
    ):
        try:
            return date(int(text[0:4]), int(text[5:7]), int(text[8:10]))
        except ValueError:
            return None
    match = _ISO_DATE_RE.match(text) or _ISO_TS_RE.match(text)
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def parse_calendar_date(raw: str) -> date | None:
    """Parse an ISO date or timestamp into a calendar date as written (no timezone shift)."""
    text = raw.strip()
    if not text:
        return None
    return _parse_calendar_date_cached(text)


def completed_years(birth: date, event: date) -> int:
    """Return completed years at event date.

    Leap-day rule: born Feb 29 turns age N on Mar 1 in non-leap years.
    """
    return event.year - birth.year - ((event.month, event.day) < (birth.month, birth.day))


def normalize_unit_label(raw: str) -> str:
    """Trim and normalize common unit spellings without altering semantics."""
    text = raw.strip()
    if not text:
        return ""
    return _UNIT_ALIASES.get(text.lower(), text)


def convert_unit(code: str, value: float, src_unit: str, target_unit: str) -> float | None:
    """Convert numeric lab value from src_unit to target_unit, or None if unconvertible."""
    if not target_unit:
        return value
    if not src_unit:
        return None
    if src_unit == target_unit:
        return value

    # LOINC 33914-3 is defined per 1.73 m2, so a bare mL/min label is the same quantity.
    egfr_units = {"mL/min", "mL/min/{1.73_m2}"}
    if code == "33914-3" and src_unit in egfr_units and target_unit in egfr_units:
        return value

    # HbA1c fixed formula (unrounded)
    if code == HBA1C_CODE:
        if target_unit == HBA1C_CANONICAL_UNIT and src_unit == "mmol/mol":
            return 0.09148 * value + 2.152
        return None

    # Temperature
    if src_unit == "[degF]" and target_unit == "Cel":
        return (value - 32.0) * 5.0 / 9.0
    if src_unit == "Cel" and target_unit == "[degF]":
        return value * 9.0 / 5.0 + 32.0

    # Generic linear dimension groups
    for group in _LINEAR_GROUPS:
        if src_unit in group and target_unit in group:
            return value * group[src_unit] / group[target_unit]

    # Code-specific molar/mass conversions
    if code in _CODE_MGDL_FACTORS:
        other_unit, factor = _CODE_MGDL_FACTORS[code]
        if src_unit == other_unit and target_unit == "mg/dL":
            return value * factor
        if src_unit == "mg/dL" and target_unit == other_unit:
            return value / factor

    return None


_SORTED_ALIAS_KEYS = sorted(BRAND_ALIASES.keys(), key=len, reverse=True)
_ALIAS_RE = re.compile(r"\b(?:" + "|".join(re.escape(k) for k in _SORTED_ALIAS_KEYS) + r")\b")
_GENERIC_RE = re.compile(r"\b(?:" + "|".join(re.escape(g) for g in KNOWN_GENERICS) + r")\b")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s\-]")
_WS_RE = re.compile(r"\s+")


_DOSE_UNIT_RE = re.compile(
    r"\b(?:"
    r"\d+(?:\.\d+)?|"
    r"mg|mcg|ug|g|kg|ml|l|unt|unit|units|iu|hr|hrs|meq|pct|actuat|per|"
    r"oral|tablet|tablets|tab|capsule|capsules|cap|solution|suspension|syrup|elixir|"
    r"injection|injectable|prefilled|syringe|cartridge|pen|injector|autoinjector|"
    r"extended|delayed|immediate|controlled|modified|sustained|release|er|xr|sr|dr|xl|"
    r"transdermal|patch|system|implant|cream|ointment|gel|lotion|spray|foam|"
    r"inhaler|inhalation|aerosol|powder|topical|ophthalmic|otic|nasal|vaginal|ring|"
    r"rectal|chewable|disintegrating|enteric|coated|film|sublingual|buccal|"
    r"intravenous|intramuscular|subcutaneous|intrauterine|drug|medicated|"
    r"day|days|pack|packs|dose|doses|metered|meter|box|kit|"
    r"hcl|hydrochloride|hydrocholoride|sodium|potassium|calcium|magnesium|"
    r"acetate|sulfate|phosphate|maleate|tartrate|fumarate|succinate|mesylate|"
    r"besylate|citrate|bromide|chloride"
    r")\b",
    re.IGNORECASE,
)


def _strip_strength_and_form(text: str) -> tuple[str, ...]:
    """Strip strength, dosage, route, pack, and salt tokens from an unmatched drug description."""
    kept: list[str] = []
    for seg in _COMBO_SPLIT_RE.split(text):
        cleaned = _NON_ALNUM_RE.sub(" ", seg)
        cleaned = _DOSE_UNIT_RE.sub(" ", cleaned)
        cleaned = _WS_RE.sub(" ", cleaned).strip(" -")
        if cleaned and cleaned not in kept:
            kept.append(cleaned)
    if kept:
        return tuple(sorted(kept))
    fallback = _WS_RE.sub(" ", text).strip()
    return (fallback,) if fallback else ()


@lru_cache(maxsize=16_384)
def _extract_ingredients_cached(text: str) -> tuple[tuple[str, ...], bool]:
    found: set[str] = set()
    for seg in _COMBO_SPLIT_RE.split(text):
        seg_clean = _WS_RE.sub(" ", _NON_ALNUM_RE.sub(" ", seg)).strip()
        if not seg_clean:
            continue
        alias_match = _ALIAS_RE.search(seg_clean)
        if alias_match:
            found.update(BRAND_ALIASES[alias_match.group(0)])
            continue
        for generic_match in _GENERIC_RE.finditer(seg_clean):
            found.add(generic_match.group(0))
    if found:
        return tuple(sorted(found)), True
    return _strip_strength_and_form(text), False


def extract_ingredients(description: str) -> tuple[tuple[str, ...], bool]:
    """Derive sorted unique generic drug ingredients from a medication description."""
    text = description.strip().lower()
    if not text:
        return (), False
    return _extract_ingredients_cached(text)


def _try_parse_float(raw: str) -> float | None:
    text = raw.strip()
    if not text:
        return None
    try:
        val = float(text)
    except ValueError:
        return None
    if math.isnan(val) or math.isinf(val):
        return None
    return val


def clean_patients(
    path: Path,
    as_of: date | None,
    stats: CleaningStats,
) -> tuple[dict[str, CleanPatient], dict[str, set[str]]]:
    """Clean patients.csv and extract in-memory PII tokens for leak scanning."""
    filename = "patients.csv"
    rec = FileReconciliation(file=filename)
    stats.reconciliation[filename] = rec

    seen_digests: set[bytes] = set()
    rows_by_id: dict[str, list[tuple[int, dict[str, str]]]] = defaultdict(list)

    for row_number, raw_row, col_index in iter_csv_rows(path):
        rec.rows_read += 1
        digest = row_digest(raw_row)
        if digest in seen_digests:
            stats.reject(filename, row_number, "exact_duplicate")
            continue
        seen_digests.add(digest)

        row_map = {col: get_cell(raw_row, col_index, col) for col in col_index}
        pid = row_map.get("Id", "").strip()
        if not pid:
            stats.reject(filename, row_number, "unknown_patient")
            continue
        rows_by_id[pid].append((row_number, row_map))

    patients: dict[str, CleanPatient] = {}
    pii_values: dict[str, set[str]] = {
        "patient_ids": set(),
        "full_names": set(),
        "surnames": set(),
        "addresses": set(),
        "id_numbers": set(),
    }

    for pid, entries in rows_by_id.items():
        # Collect all PII across all rows of this patient (even disputed ones) for leak scanning.
        pii_values["patient_ids"].add(pid)
        for _, rmap in entries:
            first = rmap.get("FIRST", "").strip()
            last = rmap.get("LAST", "").strip()
            maiden = rmap.get("MAIDEN", "").strip()
            if first and last:
                pii_values["full_names"].add(f"{first} {last}")
                pii_values["full_names"].add(f"{last} {first}")
                pii_values["full_names"].add(f"{last}, {first}")
            if last:
                pii_values["surnames"].add(last)
            if maiden:
                pii_values["surnames"].add(maiden)
            addr = rmap.get("ADDRESS", "").strip()
            if addr:
                pii_values["addresses"].add(addr)
            for id_col in ("SSN", "DRIVERS", "PASSPORT"):
                id_val = rmap.get(id_col, "").strip()
                if id_val:
                    pii_values["id_numbers"].add(id_val)

        # Consolidate conflicting distinct rows sharing one patient Id.
        all_cols = sorted({k for _, rmap in entries for k in rmap})
        disputed: list[str] = []
        consolidated: dict[str, str] = {}
        if len(entries) > 1:
            for extra_row_num, _ in entries[1:]:
                stats.reject(filename, extra_row_num, "conflicting_patient_merged")
            for col in all_cols:
                vals = {rmap.get(col, "").strip() for _, rmap in entries}
                if len(vals) > 1:
                    disputed.append(col)
                    consolidated[col] = "" if col in ("BIRTHDATE", "DEATHDATE") else "UNKNOWN"
                else:
                    consolidated[col] = next(iter(vals))
        else:
            consolidated = {col: entries[0][1].get(col, "").strip() for col in all_cols}

        changed = False
        if disputed:
            stats.note_change("conflicting_patient_field")
            changed = True

        raw_birth = consolidated.get("BIRTHDATE", "").strip()
        birth_date = parse_calendar_date(raw_birth)
        if birth_date is None or (as_of is not None and birth_date > as_of):
            birth_date = None
            stats.note_change("birth_date_unknown")
            changed = True

        if changed:
            rec.changed_rows += 1
        rec.rows_kept += 1
        patients[pid] = CleanPatient(
            raw_id=pid,
            birth_date=birth_date,
            birth_date_known=birth_date is not None,
            disputed_fields=tuple(disputed),
        )

    return patients, pii_values


def clean_conditions(
    path: Path,
    patients: dict[str, CleanPatient],
    as_of: date | None,
    stats: CleaningStats,
) -> list[CleanCondition]:
    """Clean conditions.csv with deduplication, patient check, and date validation."""
    filename = "conditions.csv"
    rec = FileReconciliation(file=filename)
    stats.reconciliation[filename] = rec
    seen_digests: set[bytes] = set()
    cleaned: list[CleanCondition] = []

    for row_number, raw_row, col_index in iter_csv_rows(path):
        rec.rows_read += 1
        digest = row_digest(raw_row)
        if digest in seen_digests:
            stats.reject(filename, row_number, "exact_duplicate")
            continue
        seen_digests.add(digest)

        pid = get_cell(raw_row, col_index, "PATIENT").strip()
        patient = patients.get(pid)
        if patient is None:
            stats.reject(filename, row_number, "unknown_patient")
            continue

        code = get_cell(raw_row, col_index, "CODE").strip()
        start_raw = get_cell(raw_row, col_index, "START").strip()
        stop_raw = get_cell(raw_row, col_index, "STOP").strip()

        start_date = parse_calendar_date(start_raw)
        if start_date is None:
            stats.reject(filename, row_number, "invalid_date")
            continue
        if patient.birth_date is not None and start_date < patient.birth_date:
            stats.reject(filename, row_number, "date_before_birth")
            continue
        if as_of is not None and start_date > as_of:
            stats.reject(filename, row_number, "date_after_as_of")
            continue

        stop_date: date | None = None
        changed = False
        if stop_raw:
            parsed_stop = parse_calendar_date(stop_raw)
            if parsed_stop is None:
                stop_date = None
                stats.note_change("invalid_stop_blanked")
                changed = True
            elif patient.birth_date is not None and parsed_stop < patient.birth_date:
                stop_date = None
                stats.note_change("stop_before_birth_blanked")
                changed = True
            elif as_of is not None and parsed_stop > as_of:
                stop_date = None
                stats.note_change("stop_after_as_of_blanked")
                changed = True
            elif parsed_stop < start_date:
                stop_date = None
                stats.note_change("stop_before_start_blanked")
                changed = True
            else:
                stop_date = parsed_stop

        if changed:
            rec.changed_rows += 1
        rec.rows_kept += 1
        cleaned.append(
            CleanCondition(
                raw_patient_id=pid,
                code=code,
                start_date=start_date,
                stop_date=stop_date,
                birth_date=patient.birth_date,
            )
        )

    return cleaned


def clean_medications(
    path: Path,
    patients: dict[str, CleanPatient],
    as_of: date | None,
    stats: CleaningStats,
) -> list[CleanMedication]:
    """Clean medications.csv and derive normalized generic drug ingredients."""
    filename = "medications.csv"
    rec = FileReconciliation(file=filename)
    stats.reconciliation[filename] = rec
    seen_digests: set[bytes] = set()
    unparsed_names: set[str] = set()
    cleaned: list[CleanMedication] = []

    for row_number, raw_row, col_index in iter_csv_rows(path):
        rec.rows_read += 1
        digest = row_digest(raw_row)
        if digest in seen_digests:
            stats.reject(filename, row_number, "exact_duplicate")
            continue
        seen_digests.add(digest)

        pid = get_cell(raw_row, col_index, "PATIENT").strip()
        patient = patients.get(pid)
        if patient is None:
            stats.reject(filename, row_number, "unknown_patient")
            continue

        start_raw = get_cell(raw_row, col_index, "START").strip()
        stop_raw = get_cell(raw_row, col_index, "STOP").strip()

        start_date = parse_calendar_date(start_raw)
        if start_date is None:
            stats.reject(filename, row_number, "invalid_date")
            continue
        if patient.birth_date is not None and start_date < patient.birth_date:
            stats.reject(filename, row_number, "date_before_birth")
            continue
        if as_of is not None and start_date > as_of:
            stats.reject(filename, row_number, "date_after_as_of")
            continue

        stop_date: date | None = None
        changed = False
        if stop_raw:
            parsed_stop = parse_calendar_date(stop_raw)
            if parsed_stop is None:
                stop_date = None
                stats.note_change("invalid_stop_blanked")
                changed = True
            elif patient.birth_date is not None and parsed_stop < patient.birth_date:
                stop_date = None
                stats.note_change("stop_before_birth_blanked")
                changed = True
            elif as_of is not None and parsed_stop > as_of:
                stop_date = None
                stats.note_change("stop_after_as_of_blanked")
                changed = True
            elif parsed_stop < start_date:
                stop_date = None
                stats.note_change("stop_before_start_blanked")
                changed = True
            else:
                stop_date = parsed_stop

        code = get_cell(raw_row, col_index, "CODE").strip()
        desc = get_cell(raw_row, col_index, "DESCRIPTION").strip()
        ingredients, parsed = extract_ingredients(desc)
        if parsed:
            raw_norm = _WS_RE.sub(" ", desc.lower()).strip()
            ing_norm = " + ".join(ingredients) if len(ingredients) > 1 else ingredients[0]
            if raw_norm != ing_norm:
                stats.note_change("drug_normalized")
                changed = True
        else:
            stats.note_change("unparsed_drug_name")
            stats.unparsed_drug_rows += 1
            if desc:
                unparsed_names.add(desc.lower())

        if changed:
            rec.changed_rows += 1
        rec.rows_kept += 1
        cleaned.append(
            CleanMedication(
                raw_patient_id=pid,
                code=code,
                ingredients=ingredients,
                start_date=start_date,
                stop_date=stop_date,
                birth_date=patient.birth_date,
            )
        )

    stats.unique_unparsed_drug_names = len(unparsed_names)
    return cleaned


def _determine_canonical_units(
    path: Path,
    patients: dict[str, CleanPatient],
    as_of: date | None,
) -> dict[str, str]:
    """Pass 1 over observations.csv to determine one canonical unit per numeric LOINC code."""
    seen_digests: set[bytes] = set()
    unit_counts: dict[str, Counter[str]] = defaultdict(Counter)

    for _, raw_row, col_index in iter_csv_rows(path):
        digest = row_digest(raw_row)
        if digest in seen_digests:
            continue
        seen_digests.add(digest)

        pid = get_cell(raw_row, col_index, "PATIENT").strip()
        patient = patients.get(pid)
        if patient is None:
            continue
        obs_date = parse_calendar_date(get_cell(raw_row, col_index, "DATE"))
        if obs_date is None or (as_of is not None and obs_date > as_of):
            continue
        if patient.birth_date is not None and obs_date < patient.birth_date:
            continue

        code = get_cell(raw_row, col_index, "CODE").strip()
        raw_val = get_cell(raw_row, col_index, "VALUE").strip()
        obs_type = get_cell(raw_row, col_index, "TYPE").strip().lower()
        if not raw_val or obs_type == "text":
            continue
        num_val = _try_parse_float(raw_val)
        if num_val is None:
            continue
        if code == HBA1C_CODE:
            continue

        norm_unit = normalize_unit_label(get_cell(raw_row, col_index, "UNITS"))
        if norm_unit:
            unit_counts[code][norm_unit] += 1

    canonical: dict[str, str] = {HBA1C_CODE: HBA1C_CANONICAL_UNIT}
    for code, counts in unit_counts.items():
        # Most common unit wins; ties broken alphabetically.
        canonical[code] = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
    return canonical


def iter_clean_observations(
    path: Path,
    patients: dict[str, CleanPatient],
    as_of: date | None,
    stats: CleaningStats,
):
    """Stream cleaned observations.csv in two low-memory passes."""
    filename = "observations.csv"
    rec = FileReconciliation(file=filename)
    stats.reconciliation[filename] = rec

    canonical_units = _determine_canonical_units(path, patients, as_of)
    stats.canonical_units.update(canonical_units)

    seen_digests: set[bytes] = set()
    for row_number, raw_row, col_index in iter_csv_rows(path):
        rec.rows_read += 1
        digest = row_digest(raw_row)
        if digest in seen_digests:
            stats.reject(filename, row_number, "exact_duplicate")
            continue
        seen_digests.add(digest)

        pid = get_cell(raw_row, col_index, "PATIENT").strip()
        patient = patients.get(pid)
        if patient is None:
            stats.reject(filename, row_number, "unknown_patient")
            continue

        obs_date = parse_calendar_date(get_cell(raw_row, col_index, "DATE"))
        if obs_date is None:
            stats.reject(filename, row_number, "invalid_date")
            continue
        if patient.birth_date is not None and obs_date < patient.birth_date:
            stats.reject(filename, row_number, "date_before_birth")
            continue
        if as_of is not None and obs_date > as_of:
            stats.reject(filename, row_number, "date_after_as_of")
            continue

        code = get_cell(raw_row, col_index, "CODE").strip()
        raw_val = get_cell(raw_row, col_index, "VALUE").strip()
        obs_type = get_cell(raw_row, col_index, "TYPE").strip().lower()
        norm_unit = normalize_unit_label(get_cell(raw_row, col_index, "UNITS"))

        if not raw_val:
            stats.reject(filename, row_number, "blank_lab_value")
            continue

        num_val = None if obs_type == "text" else _try_parse_float(raw_val)

        if code == HBA1C_CODE:
            if num_val is None:
                stats.reject(filename, row_number, "invalid_lab_value")
                continue
            if num_val < 0:
                stats.reject(filename, row_number, "negative_hba1c")
                continue
            if not norm_unit:
                stats.reject(filename, row_number, "missing_numeric_unit")
                continue
            converted = convert_unit(code, num_val, norm_unit, HBA1C_CANONICAL_UNIT)
            if converted is None:
                stats.reject(filename, row_number, "unconvertible_unit")
                continue
            changed = norm_unit != HBA1C_CANONICAL_UNIT
            if changed:
                stats.note_change("unit_converted")
                rec.changed_rows += 1
            rec.rows_kept += 1
            yield CleanObservation(
                raw_patient_id=pid,
                code=code,
                value_num=converted,
                value_text=None,
                unit=HBA1C_CANONICAL_UNIT,
                obs_date=obs_date,
                birth_date=patient.birth_date,
            )
            continue

        # Text result needs no unit.
        if num_val is None:
            rec.rows_kept += 1
            yield CleanObservation(
                raw_patient_id=pid,
                code=code,
                value_num=None,
                value_text=raw_val,
                unit="",
                obs_date=obs_date,
                birth_date=patient.birth_date,
            )
            continue

        target_unit = canonical_units.get(code, "")
        if not norm_unit or not target_unit:
            stats.reject(filename, row_number, "missing_numeric_unit")
            continue
        if norm_unit != target_unit:
            converted = convert_unit(code, num_val, norm_unit, target_unit)
            if converted is None:
                stats.reject(filename, row_number, "unconvertible_unit")
                continue
            stats.note_change("unit_converted")
            rec.changed_rows += 1
            rec.rows_kept += 1
            yield CleanObservation(
                raw_patient_id=pid,
                code=code,
                value_num=converted,
                value_text=None,
                unit=target_unit,
                obs_date=obs_date,
                birth_date=patient.birth_date,
            )
            continue

        rec.rows_kept += 1
        yield CleanObservation(
            raw_patient_id=pid,
            code=code,
            value_num=num_val,
            value_text=None,
            unit=target_unit or norm_unit,
            obs_date=obs_date,
            birth_date=patient.birth_date,
        )
