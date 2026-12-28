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
