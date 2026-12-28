# Mini Clinical Data Platform

A clean, privacy-preserving clinical data pipeline that transforms four raw Synthea/Coherent CSV files (`patients.csv`, `conditions.csv`, `medications.csv`, `observations.csv`) into a pseudonymized, date-shifted DuckDB database with:

- Complete row reconciliation (`rows_read == rows_kept + rows_removed_or_rejected`) and a 3-column rejection log (`file`, `row_number`, `rule`).
- An independent stdlib `csv` cross-check sharing no code with the pipeline.
- HMAC-SHA256 pseudonymization, fixed non-zero per-patient date shifting, pre-shift age computation capped at `90+`, and private temp directory cleanup even on failure.
- A shared query guard (`pipeline/guard.py`) enforcing small-cell (`0..9`), complement (`1..9`), and pairwise set-difference (`A - B` / `B - A` in `1..9`) protections across both CLI (`query.py`) and localhost API (`api.py`).
- A one-page release certificate (`out/certificate.md` + `out/certificate.json`) with an HMAC-SHA256 signature that lets the key holder detect changes (`python -m pipeline.certificate --cert out/certificate.json --key state/hmac.key`; not a public signature that judges can verify on their own), plus a one-pass `DISTINCT`-column leak scanner covering the DuckDB database, rejection log, certificate, and live API responses.
- Zero-setup adversarial demo (`python demo_bad_inputs.py`) and GitHub Actions CI (`.github/workflows/ci.yml`).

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
   - `--out <dir>` (default: `out/`)
   - `--key <path>` (default: `state/hmac.key`, auto-generated and git-ignored)
   - `--history-dir <dir>` (default: `state/`, stores per-dataset query history)
   - `--as-of YYYY-MM-DD` (default: `2026-12-31`)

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
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\pytest.exe -v
.\.venv\Scripts\python.exe demo_bad_inputs.py
.\.venv\Scripts\python.exe -m pipeline.certificate --cert out\certificate.json --key state\hmac.key
```

## Clean-Clone Verification

Verified from a fresh `git clone` on Windows (Python 3.11.9) with a separate synthetic dataset (`seed=777`, `extra_patients=15`):

- `run.py --data <alt_dataset>` runtime: **5.9s** (`status: published`, `verification: MATCH`, `leak_scan: PASS`, `research_count: 38`, all 4 files reconciled)
- `query.py` matched `38` through the shared guard
- `ruff check .`: passed
- `pytest -q`: **29 passed**

## Real Coherent Data Set Results

Dataset stored **outside** the repository at `C:\data\coherent-clinical-data-csv` (never committed):

- **Research answer:** **`66`** distinct patients (`verification: MATCH` between DuckDB SQL on shifted pseudonyms and independent stdlib `csv` check; `leak_scan: PASS`; `research_query_recorded: true`)
- **Runtime:** **288.51s** (full 1.89M rows: validate, clean, bulk `COPY`, verify, attack suite, certificate, leak scan, atomic publish)
- **Reconciliation:**
  - `patients.csv`: `3,539` read = `3,539` kept + `0` removed/rejected (`changed: 0`)
  - `conditions.csv`: `35,874` read = `35,874` kept + `0` removed/rejected (`changed: 0`)
  - `medications.csv`: `371,210` read = `371,210` kept + `0` removed/rejected (`changed: 368,946`)
  - `observations.csv`: `1,480,409` read = `1,479,160` kept + `1,249` removed/rejected (`changed: 14,680`)
- **Rule counts:** `drug_normalized: 368,946`, `unparsed_drug_name: 2,264` (`0` metformin missed out of `28,065`), `exact_duplicate: 1,249`, `stop_before_start_blanked: 70`, `unit_converted: 14,680` (`10` Globulin `g/dL→g/L`, `30` ALT/AST/ALP `[iU]/L→U/L`, `14,640` eGFR `33914-3` `mL/min→mL/min/{1.73_m2}`).

See [docs/DESIGN.md](docs/DESIGN.md) for the one-page design note, limits, and AI log summary, and [docs/DEMO.md](docs/DEMO.md) for the isolated-history 3-minute demo script (never pollutes `state/`).
