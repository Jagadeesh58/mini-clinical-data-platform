# Mini Clinical Data Platform

A clean, privacy-preserving clinical data pipeline that transforms four raw Synthea/Coherent CSV files (`patients.csv`, `conditions.csv`, `medications.csv`, `observations.csv`) into a pseudonymized, date-shifted DuckDB database with:

- Complete row reconciliation (`rows_read == rows_kept + rows_removed_or_rejected`) and a 3-column rejection log (`file`, `row_number`, `rule`).
- An independent stdlib `csv` cross-check sharing no code with the pipeline.
- HMAC-SHA256 pseudonymization, fixed non-zero per-patient date shifting, pre-shift age computation capped at `90+`, atomic cross-process key creation (`os.link` + `fsync`), and private temp directory cleanup even on failure.
- A shared query guard (`pipeline/guard.py`) backed by **transactional SQLite** (`state/history.sqlite`, `BEGIN IMMEDIATE`, WAL, `synchronous=FULL`, keyed HMAC-SHA256 member fingerprints) enforcing small-cell (`0..9`), complement (`1..9`), pairwise set-difference (`A - B` / `B - A` in `1..9`), and a default **`approved_templates`** release policy (official research query + single-filter counts + coarse allowlisted lab-threshold queries like HbA1c `4548-4 > 6.5%`) across both CLI (`query.py`) and localhost API (`api.py`).
- A one-page release certificate (`out/certificate.md` + `out/certificate.json`, schema version `1.0`) with strict schema/type/path validation and an HMAC-SHA256 signature that lets the key holder detect changes (`python -m pipeline.certificate --cert out/certificate.json --key state/hmac.key --out out`; also recalculates actual DuckDB & rejection-log SHA-256 hashes and verifies exact Markdown match — not a public signature that judges can verify on their own), plus a one-pass `DISTINCT`-column leak scanner covering the DuckDB database, rejection log, certificate, and live API responses.
- Zero-setup adversarial demo (`python demo_bad_inputs.py`), repository hygiene check (`scripts/check_repo_clean.py`), and GitHub Actions CI (`.github/workflows/ci.yml`).

## Requirements

- Python 3.11+
- Git
- Data kept **outside** the repository (never committed).

## Setup

### Windows (PowerShell)

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
```

### macOS / Linux

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Run the Pipeline

1. *(Optional, aggregate-only profile of a new folder)*:
   ```powershell
   .\.venv\Scripts\python.exe -m pipeline.profile --data C:\path\to\coherent-clinical-data-csv
   ```
2. Build, verify, attack-test, leak-scan, and publish:
   ```powershell
   .\.venv\Scripts\python.exe run.py --data C:\path\to\coherent-clinical-data-csv
   ```
   Optional flags:
   - `--out <dir>` (default: `out/`; validated safe before work and requires `.clinical_platform_out` marker on non-empty dirs)
   - `--key <path>` (default: `state/hmac.key`, auto-generated 32-byte key, validated hex, git-ignored)
   - `--history-dir <dir>` (default: `state/`, stores transactional SQLite `history.sqlite` outside `out/`)
   - `--as-of YYYY-MM-DD` (default: none — accept all valid calendar dates)

   **Key rotation:** Rotating `state/hmac.key` changes pseudonyms, date offsets, and certificate HMACs. Delete stale `state/` and `out/` outputs, then rerun `python run.py --data <folder>` to generate a fresh key, DB, history, and certificate.

   Outputs in `out/` (git-ignored):
   - `clinical.duckdb` — pseudonymized, date-shifted clean store
   - `rejection_log.csv` — strictly `file`, `row_number`, `rule`
   - `certificate.md` / `certificate.json` — one-page release certificate

## Query (CLI and Localhost API)

### CLI (`query.py`)

```powershell
.\.venv\Scripts\python.exe query.py `
  --diagnosis 44054006 `
  --drug metformin `
  --min-age 18 `
  --lab 4548-4 `
  --op ">" `
  --threshold 5.7 `
  --later-than-start

# Approved allowlisted lab-threshold count query (HbA1c > 6.5%):
.\.venv\Scripts\python.exe query.py --lab 4548-4 --unit "%" --op ">" --threshold 6.5
```

### Localhost API (`api.py`)

```powershell
.\.venv\Scripts\python.exe api.py --port 8000
```

Binds strictly to `127.0.0.1`. Exposed endpoints:
- `GET /health` — returns `{"status": "ok"}` (no dataset metadata)
- `POST /count` — returns `{"count": <int>}`
- `POST /cohort` — returns `{"count": <int>, "filters": {...}}`

Example request body:

```json
{
  "diagnosis_code": "44054006",
  "drug": "metformin",
  "min_age_at_first_start": 18,
  "lab_code": "4548-4",
  "comparison": ">",
  "threshold": 5.7,
  "later_than_first_drug_start": true
}
```

Refused queries return HTTP `403` with the identical message `Query refused to protect patient privacy.`.

## Tests & Lint

```powershell
.\.venv\Scripts\python.exe scripts\check_repo_clean.py
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\pytest.exe -v
.\.venv\Scripts\python.exe demo_bad_inputs.py
.\.venv\Scripts\python.exe -m pipeline.certificate --cert out\certificate.json --key state\hmac.key --out out
```

## Clean-Clone Verification

Verified from a fresh `git clone` / clean source-only extraction on Windows (Python 3.11.9):

- `scripts/check_repo_clean.py`: **CLEAN** (0 forbidden files or secret patterns)
- `ruff check .` & `ruff format --check .`: passed
- `pytest -v`: **37 passed, 1 warning** (Starlette `httpx`/`httpx2` deprecation warning)
- `demo_bad_inputs.py`: **10/10 PASS**

## Real Coherent Data Set Results

Dataset stored **outside** the repository at `C:\data\coherent-clinical-data-csv` (never committed):

- **Research answer:** **`66`** distinct patients (`verification: MATCH` between DuckDB SQL on shifted pseudonyms and independent stdlib `csv` check; `leak_scan: PASS`; `research_query_recorded: true`; certificate `VALID` after key rotation)
- **Runtime:** **164.99s** (full 1.89M rows: validate, clean, bulk `COPY`, verify, 7 attacks, signed certificate, leak scan, atomic publish)
- **Approved lab-threshold query check:** `--lab 4548-4 --unit "%" --op ">" --threshold 6.5` → **`84`** patients (isolated temp history); unapproved cutoff `6.3` refused identically; incompatible unit `mmol/mol` rejected cleanly.
- **Reconciliation:**
  - `patients.csv`: `3,539` read = `3,539` kept + `0` removed/rejected (`changed: 0`)
  - `conditions.csv`: `35,874` read = `35,874` kept + `0` removed/rejected (`changed: 0`)
  - `medications.csv`: `371,210` read = `371,210` kept + `0` removed/rejected (`changed: 368,946`)
  - `observations.csv`: `1,480,409` read = `1,479,160` kept + `1,249` removed/rejected (`changed: 14,680`)
- **Rule counts:** `drug_normalized: 368,946`, `unparsed_drug_name: 2,264` (`0` metformin missed out of `28,065`), `exact_duplicate: 1,249`, `stop_before_start_blanked: 70`, `unit_converted: 14,680` (`10` Globulin `g/dL→g/L`, `30` ALT/AST/ALP `[iU]/L→U/L`, `14,640` eGFR `33914-3` `mL/min→mL/min/{1.73_m2}`).

See [docs/DESIGN.md](docs/DESIGN.md) for the one-page design note, limits, and AI log summary, and [docs/DEMO.md](docs/DEMO.md) for the isolated-history 3-minute demo script (never pollutes `state/`).
