# Final Engineering Audit — Mini Clinical Data Platform

## Summary Matrix

| Area | Before | After | Verification Evidence |
| --- | --- | --- | --- |
| Clinical correctness | Default `as_of=2026-12-31` could drop valid future-dated records; bad `STOP` dates initially rejected rows | Default `as_of=None` accepts all valid calendar dates (cutoff optional via `--as-of`); invalid, future, before-birth, and pre-start `STOP` dates are blanked and rows kept in both SQL & independent `csv` check | `test_no_default_as_of_keeps_future_valid_dates`, `test_bad_stop_dates_are_blanked_and_kept`, real-data `MATCH: 66` |
| Privacy & disclosure policy | Pairwise guard allowed arbitrary overlapping exact queries (3-query bypass) | Default `approved_templates` policy permits only the official research template and single-filter counts; arbitrary overlapping multi-filter combinations refused identically; opt-in `pairwise` kept for honest bypass demos | `test_approved_templates_blocks_arbitrary_multi_filter`, `demo_bad_inputs.py` (`10/10`), `attack_results` (7 checks) |
| Concurrency & history | Non-atomic JSON read-modify-write with unkeyed SHA-256 member hashes | Transactional SQLite (`history.sqlite`, `BEGIN IMMEDIATE`, WAL, `synchronous=FULL`, configurable timeout) with keyed HMAC-SHA256 member fingerprints (`state/history.key`) | `test_concurrent_sqlite_guard_threads_and_processes` (both threads & subprocesses) |
| Release certificate | Verified HMAC signature only; did not hash actual output files or check Markdown | `verify_certificate_integrity()` checks JSON schema, key format/length (`>=32` bytes), HMAC signature, actual `clinical.duckdb` & `rejection_log.csv` SHA-256 hashes, missing files, and exact `certificate.md` match | `test_full_run_publishes_certificate_and_clean_log` (7 tampering cases), CLI `CERT_VERIFY_EXIT=0` |
| Laboratory units | Numeric codes where every row had blank units slipped through with empty `unit` | Rejects numeric observations with blank unit or no established canonical unit (`missing_numeric_unit`); text observations remain unit-less; HbA1c `%` unrounded; `33914-3` `mL/min ↔ mL/min/{1.73_m2}` unchanged | `test_missing_numeric_unit_rejected_for_all_and_partial_blanks`, real-data `unit_converted: 14,680` |
| Secrets & packaging | Local key rotated after audit; old outer zip contained `.git/` | Local key/state/out rotated and regenerated; clean source-only `clinical-platform-final.zip` verified free of `.git`, datasets, DBs, keys, state, caches, nested zips, and PDFs | Archive inspection (`0` sensitive entries) |
| Reliability | `--out` path collisions were unchecked before work | `_validate_out_dir()` runs before any work, refuses equal/inside/containing `--data`, existing file, or non-empty dir without `.clinical_platform_out` marker; never deletes on refusal | `test_out_dir_safety_checks_and_normal_rerun` |
| CI & quality | `ruff check`, `pytest`, `demo_bad_inputs.py` | Added `ruff format --check .` alongside lint, tests, and adversarial demo; all files formatted | `RUFF_ALL_EXIT=0`, `35 passed`, `demo_bad_inputs.py` `10/10` |

## Modified Files & Purpose

- `config.py`: Default `DEFAULT_AS_OF = None`, `DEFAULT_GUARD_POLICY = "approved_templates"`, `DEFAULT_SQLITE_TIMEOUT = 10.0`.
- `pipeline/clean.py`: Optional `as_of`, bad-`STOP` blanking (`invalid_stop_blanked`, `stop_before_birth_blanked`, `stop_after_as_of_blanked`), unmatched drug strength/form stripping (`0` empty ingredients on real data), strict `missing_numeric_unit` rejection.
- `pipeline/privacy.py`: Strict hex key validation (`load_or_create_key`), optional `as_of` metadata (`"none"` when omitted), safe bulk `COPY` with cached date/age.
- `pipeline/guard.py`: Transactional SQLite history (`BEGIN IMMEDIATE`, WAL, `synchronous=FULL`), keyed HMAC-SHA256 fingerprints, `approved_templates` default policy + opt-in `pairwise`.
- `pipeline/certificate.py`: `verify_certificate_integrity()` checking schema, key, HMAC, actual DuckDB & rejection-log SHA-256 hashes, missing files, and Markdown match.
- `pipeline/verify.py`: Optional `as_of`, bad-`STOP` parity with `clean.py`, 7th attack check (`unapproved_multi_filter_template`).
- `run.py`: `--out` path safety + `.clinical_platform_out` marker file, optional `--as-of` (default `None`).
- `query.py`, `api.py`: Expose `--policy` defaulting to `approved_templates`; shared `QueryGuard`.
- `demo_bad_inputs.py`: Expanded to 10/10 checks including `unapproved_multi_filter_blocked`.
- `.github/workflows/ci.yml`: Added `ruff format --check .`.
- `tests/test_clean.py`, `tests/test_guard_api.py`, `tests/test_pipeline_e2e.py`: Added tests for `as_of=None`, `missing_numeric_unit`, `approved_templates`, thread & multi-process SQLite concurrency, and 7 certificate tampering scenarios.
- `README.md`, `RULES.md`, `docs/DESIGN.md`, `docs/DEMO.md`, `AI_LOG.md`: Synced documentation to exact verified behavior and numbers.

## Test & Real-Data Execution Summary

- `ruff check .` → `All checks passed!` (`exit 0`)
- `ruff format --check .` → `25 files already formatted` (`exit 0`)
- `pytest -v` → **`35 passed, 1 warning`** (`exit 0`, Starlette `httpx`/`httpx2` deprecation warning)
- `python demo_bad_inputs.py` → **`{"passed": 10, "total": 10}`** (`exit 0`)
- Real Coherent Data Set (`python run.py --data <DATA_FOLDER>`) → `RUN_EXIT_CODE=0`, **`172.32s`**, **`research_count: 66`**, `verification: MATCH`, `research_query_recorded: true`, `leak_scan: PASS`, `CERT_VERIFY_EXIT=0` (`VALID: release certificate signature, output hashes, and Markdown verified.`).
- Reconciliation: `patients.csv` `3,539 = 3,539 + 0` (`changed: 0`); `conditions.csv` `35,874 = 35,874 + 0` (`changed: 0`); `medications.csv` `371,210 = 371,210 + 0` (`changed: 368,946`); `observations.csv` `1,480,409 = 1,479,160 + 1,249` (`changed: 14,680`).

## Remaining Honest Limitations

1. **Opt-in `pairwise` policy:** If explicitly enabled instead of default `approved_templates`, a crafted 3-query inclusion-exclusion attack bypasses pairwise checks when total `N` is known. Production unrestricted querying requires calibrated differential-privacy noise and per-user query budgets.
2. **HMAC certificate signature:** Shared-secret integrity check for the **key holder** — not a publicly verifiable asymmetric signature (e.g., Ed25519).
3. **Refusal-as-oracle:** Identical refusal messages still reveal that a privacy rule triggered.
4. **2-letter surnames:** Strict word-boundary leak matching can false-positive on short English words in prose reports.
5. **Key rotation:** Rotating `state/hmac.key` changes pseudonyms, date offsets, and certificate HMACs; always republish `out/` and delete stale history/keys safely when rotating.
6. **Out of scope:** Authentication, RBAC, per-user query budgets, central audit logs, DP noise, dashboard, cloud hosting.

## Exact Final Execution Instructions

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\pytest.exe -v
.\.venv\Scripts\python.exe demo_bad_inputs.py
.\.venv\Scripts\python.exe run.py --data C:\data\coherent-clinical-data-csv
.\.venv\Scripts\python.exe -m pipeline.certificate --cert out\certificate.json --key state\hmac.key --out out
```
