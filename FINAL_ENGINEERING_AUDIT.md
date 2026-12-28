# Final Engineering Audit — Mini Clinical Data Platform

## Summary Matrix

| Remaining Issue | Fix Implemented | Regression Test / Evidence | Actual Status |
| --- | --- | --- | --- |
| Lab query restrictions | Added `APPROVED_LAB_ALLOWLIST` + `APPROVED_LAB_OPS` in `config.py` and optional `unit` validation across `pipeline/guard.py`, `api.py`, and `query.py`. Default `approved_templates` allows the official research query, pure single-filter counts, and single-dimension allowlisted lab-threshold queries (e.g., HbA1c `4548-4` in `%` at `{5.7, 6.0, 6.5, 7.0, 8.0, 9.0}`, operators `>`, `>=`, `<`, `<=`). Blocks unsupported labs, incompatible units, exact `=`, non-finite numbers, threshold walking, and small/complement/pairwise differences via SQLite history. | `test_approved_lab_queries_validation_and_threshold_differencing` + real Coherent CLI checks (`4548-4 > 6.5%` → `84`, `6.3` → exit `2`, `mmol/mol` → exit `1`) | **PASS** |
| Key creation race | Implemented shared atomic `load_or_create_key()` and `load_valid_hex_key()` in `pipeline/privacy.py` (fsynced sibling temp file via `O_CREAT \| O_EXCL` + atomic `os.link` publication, `0o600` permissions where supported, strict hex/length validation, bounded retries, zero key leakage in exceptions). Reused in `pipeline/guard.py` and `pipeline/certificate.py`. | `test_atomic_key_creation_multiprocessing_and_malformed_recovery` (6 spawned processes with `multiprocessing.Barrier`, 3 rounds, identical 32-byte keys, intact SQLite `PRAGMA integrity_check == 'ok'`) | **PASS** |
| Exposed keys in outer archives | Deleted old local `state/` (`hmac.key`, `history.key`, `history.sqlite`) and `out/`, regenerated fresh cryptographic keys and rebuilt full Coherent Data Set outputs (fresh pseudonyms, shifted DuckDB, rejection log, certificates, SQLite history). Verified old key fingerprints differ (`1BD01499` → `1F32B8A1`, `2AC9BC2C` → `F56F695C`). Removed nested `clinical-platform/submission.zip`. | Key SHA-256 fingerprint check + Git history scan (`0` forbidden filenames, `0` secret patterns, `0` 64-hex literals) | **PASS** |
| Certificate schema validation | Added `schema_version: "1.0"` and strict `_validate_certificate_schema()` checking exact top-level key set (missing and unexpected extra fields), field types (rejecting `bool` as `int`), strict 64-char lowercase hex hashes and signature, safe basenames (rejecting `../` and unexpected output files), and resolved-path containment — plus HMAC, DuckDB/rejection-log SHA-256, and Markdown match. | `test_full_run_publishes_certificate_and_clean_log` (11+ tampering/schema scenarios) + CLI `CERT_EXIT=0` (`VALID`) | **PASS** |
| ZIP contamination | Built single canonical source-only archive `clinical-platform-final.zip` outside both repos (single root `clinical-platform/`), excluding `.git/`, datasets, DBs, SQLite files, keys, caches, venvs, PDFs, and nested zips. Verified by extracting to a fresh temp directory and running the full test suite. | Archive entry scan + isolated extraction test run | **PASS** |
| Git tracking & `.gitignore` | Expanded `.gitignore` (`*.sqlite3`, `.env.*`, `!.env.example`, `.mypy_cache/`, dataset CSV names, archive formats, `coherent-clinical-data-csv/`, `clinical_stage_*`) and added `scripts/check_repo_clean.py`. | `git ls-files` + `git check-ignore -v` + `scripts/check_repo_clean.py` (`CLEAN: 30 tracked files`) | **PASS** |
| CI workflow | Updated `.github/workflows/ci.yml` to run `scripts/check_repo_clean.py`, module import validation, `ruff check .`, `ruff format --check .`, `pytest -v`, and `python demo_bad_inputs.py`. | Local equivalent verified (`EC_LINT=0`, `EC_CLEAN=0`, `EC_TEST=0`, `EC_DEMO=0`) | **PASS** |

## Modified & Added Files

- `config.py`: `CERTIFICATE_SCHEMA_VERSION = "1.0"`, `APPROVED_LAB_OPS`, `APPROVED_LAB_ALLOWLIST`.
- `pipeline/privacy.py`: `load_valid_hex_key()`, atomic cross-process `load_or_create_key()` (`O_EXCL` + `fsync` + `os.link`, `0o600` chmod where supported, safe errors).
- `pipeline/guard.py`: Optional `unit` parameter + validation, allowlisted lab-threshold support inside `is_approved_template()`, finite float check, delegates history key creation to `load_or_create_key()`.
- `pipeline/certificate.py`: `schema_version: "1.0"`, strict `_validate_certificate_schema()`, safe basename/path checks, delegates key loading to `load_valid_hex_key()`.
- `api.py`, `query.py`: Expose optional `unit` / `--unit` through shared `QueryGuard`.
- `scripts/check_repo_clean.py`: Stdlib-only CI check preventing tracked secrets, datasets, DBs, archives, and bytecode.
- `.gitignore`, `.github/workflows/ci.yml`: Expanded ignore rules + repo-cleanliness & import checks in CI.
- `tests/test_guard_api.py`, `tests/test_privacy.py`, `tests/test_pipeline_e2e.py`: Approved lab queries + threshold differencing + API/CLI parity; 6-process `spawn`+`Barrier` atomic key creation & malformed key recovery; expanded certificate schema/path/type/hash tampering suite.
- `README.md`, `RULES.md`, `docs/DESIGN.md`, `docs/DEMO.md`, `AI_LOG.md`, `FINAL_ENGINEERING_AUDIT.md`: Synced documentation with final verified behavior and results; removed stale internal commit-batch reference absent from public history.

## Verification Results

- `scripts/check_repo_clean.py`: **`CLEAN`** (`exit 0`)
- `ruff check .`: **`All checks passed!`** (`exit 0`)
- `ruff format --check .`: **`27 files already formatted`** (`exit 0` after formatting pass)
- `pytest -v`: **`37 passed, 1 warning`** (`49.82s`, Starlette `httpx`/`httpx2` deprecation warning; `0` failed, `0` skipped)
- `python demo_bad_inputs.py`: **`{"passed": 10, "total": 10}`** (`exit 0`)
- Real Coherent Data Set rebuild (rotated keys, `out/` regenerated):
  - `RUN_EXIT=0`, **`164.99s`**, **`research_count: "66"`**, `verification: "MATCH"`, `research_query_recorded: true`, `leak_scan: "PASS"`
  - `CERT_EXIT=0` (`VALID: release certificate signature, output hashes, and Markdown verified.`)
  - Reconciliation: `patients.csv` `3,539 = 3,539 + 0` (`changed: 0`); `conditions.csv` `35,874 = 35,874 + 0` (`changed: 0`); `medications.csv` `371,210 = 371,210 + 0` (`changed: 368,946`); `observations.csv` `1,480,409 = 1,479,160 + 1,249` (`changed: 14,680`).
  - Approved lab query checks (temp history): `4548-4 > 6.5%` → **`84`** (`exit 0`); `4548-4 > 6.3` → refused identically (`exit 2`); `4548-4` with `unit="mmol/mol"` → rejected (`exit 1`).
- Git history audit: `HIST_FORBIDDEN_FILENAMES: []`, `HIST_SECRET_PATTERN_HITS: 0`, `HIST_64HEX_ADDED_LINES: 0`.

## Remaining Honest Limitations

1. **Opt-in `pairwise` policy:** If explicitly enabled instead of default `approved_templates`, a crafted 3-query inclusion-exclusion attack bypasses pairwise checks when total `N` is known. Production unrestricted querying requires calibrated differential-privacy noise and per-user query budgets.
2. **HMAC certificate signature:** Shared-secret integrity check for the **key holder** — not a publicly verifiable asymmetric signature (e.g., Ed25519).
3. **Refusal-as-oracle:** Identical refusal messages still reveal that a privacy rule triggered.
4. **Coarse lab thresholds:** `APPROVED_LAB_ALLOWLIST` intentionally restricts lab-threshold queries to clinically standard cutoffs; arbitrary thresholds are refused under `approved_templates`.
5. **2-letter surnames:** Word-boundary leak matching can false-positive on short English words in prose reports.
6. **Out-of-scope features:** Authentication, RBAC, per-user query budgets, central audit logs, DP noise, dashboard, cloud hosting.
7. **Old outer archives outside repo:** User-created `clinical-platform.zip` and `clinical-platform-public.zip` in the parent workspace contain `.git/` and old keys; do **not** upload or share them (delete manually once `clinical-platform-final.zip` is confirmed). Because keys inside those outer archives were previously shared externally, local keys were rotated; Git history itself never contained any key or dataset.

## Final Execution Instructions

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
.\.venv\Scripts\python.exe scripts\check_repo_clean.py
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\pytest.exe -v
.\.venv\Scripts\python.exe demo_bad_inputs.py
.\.venv\Scripts\python.exe run.py --data C:\data\coherent-clinical-data-csv
.\.venv\Scripts\python.exe -m pipeline.certificate --cert out\certificate.json --key state\hmac.key --out out
```
