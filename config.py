"""Configuration constants for the Mini Clinical Data Platform."""

from __future__ import annotations

from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_OUT_DIR = PROJECT_ROOT / "out"
DEFAULT_STATE_DIR = PROJECT_ROOT / "state"
DEFAULT_KEY_FILE = DEFAULT_STATE_DIR / "hmac.key"
DEFAULT_DB_NAME = "clinical.duckdb"
DEFAULT_REJECTION_LOG_NAME = "rejection_log.csv"
DEFAULT_CERT_MD_NAME = "certificate.md"
DEFAULT_CERT_JSON_NAME = "certificate.json"

DEFAULT_AS_OF: date | None = None
MIN_COHORT_COUNT = 10
AGE_CAP = 90
SUPPRESSED_LABEL = "suppressed"
REFUSAL_MESSAGE = "Query refused to protect patient privacy."
DEFAULT_GUARD_POLICY = "approved_templates"
DEFAULT_SQLITE_TIMEOUT = 10.0
CERTIFICATE_SCHEMA_VERSION = "1.0"

# Allowlist of supported numeric lab codes, canonical units, comparison operators, and coarse
# approved thresholds for single-dimension lab-count queries under approved_templates.
APPROVED_LAB_OPS: frozenset[str] = frozenset({">", ">=", "<", "<="})
APPROVED_LAB_ALLOWLIST: dict[str, dict[str, object]] = {
    # HbA1c (%)
    "4548-4": {
        "unit": "%",
        "thresholds": frozenset({5.7, 6.0, 6.5, 7.0, 8.0, 9.0}),
    },
    # Glucose (mg/dL)
    "2339-0": {
        "unit": "mg/dL",
        "thresholds": frozenset({70.0, 100.0, 126.0, 140.0, 200.0}),
    },
    "2345-7": {
        "unit": "mg/dL",
        "thresholds": frozenset({70.0, 100.0, 126.0, 140.0, 200.0}),
    },
    "1558-6": {
        "unit": "mg/dL",
        "thresholds": frozenset({70.0, 100.0, 126.0, 140.0, 200.0}),
    },
    # eGFR (mL/min/{1.73_m2})
    "33914-3": {
        "unit": "mL/min/{1.73_m2}",
        "thresholds": frozenset({15.0, 30.0, 45.0, 60.0, 90.0}),
    },
    # Total cholesterol / LDL / HDL (mg/dL)
    "2093-3": {
        "unit": "mg/dL",
        "thresholds": frozenset({150.0, 200.0, 240.0}),
    },
    "18262-6": {
        "unit": "mg/dL",
        "thresholds": frozenset({70.0, 100.0, 130.0, 160.0, 190.0}),
    },
    "2085-9": {
        "unit": "mg/dL",
        "thresholds": frozenset({40.0, 50.0, 60.0}),
    },
    # Triglycerides (mg/dL)
    "2571-8": {
        "unit": "mg/dL",
        "thresholds": frozenset({150.0, 200.0, 500.0}),
    },
    # Serum creatinine (mg/dL)
    "2160-0": {
        "unit": "mg/dL",
        "thresholds": frozenset({0.8, 1.0, 1.2, 1.5, 2.0}),
    },
    # Body weight (kg)
    "29463-7": {
        "unit": "kg",
        "thresholds": frozenset({50.0, 60.0, 70.0, 80.0, 90.0, 100.0, 120.0}),
    },
}

# Canonical required files and required columns (Synthea / Coherent layout).
REQUIRED_FILES: dict[str, tuple[str, ...]] = {
    "patients.csv": ("Id", "BIRTHDATE"),
    "conditions.csv": ("PATIENT", "CODE", "START"),
    "medications.csv": ("PATIENT", "CODE", "DESCRIPTION", "START"),
    "observations.csv": ("PATIENT", "DATE", "CODE", "VALUE"),
}

# Research question defaults
RESEARCH_DIAGNOSIS_CODE = "44054006"
RESEARCH_DRUG = "metformin"
RESEARCH_MIN_AGE = 18
RESEARCH_LAB_CODE = "4548-4"
RESEARCH_LAB_OP = ">"
RESEARCH_LAB_THRESHOLD = 5.7
RESEARCH_LATER_THAN_START = True

HBA1C_CODE = "4548-4"
HBA1C_CANONICAL_UNIT = "%"
