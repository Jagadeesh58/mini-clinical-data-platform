# Design Note — Mini Clinical Data Platform

## Architecture
`4 CSVs (utf-8-sig)` → `validate_input_dir` → `clean & reconcile` → `HMAC-SHA256 pseudonyms + fixed non-zero date shift + pre-shift age (cap 90+)` → `bulk COPY to staged DuckDB (private temp dir)` → `independent stdlib csv check + attack suite + one-pass leak scan (DB, log, cert, API)` → `atomic publish to out/` → `CLI (query.py) & localhost API (api.py) behind one QueryGuard (state/)`.

## Real Coherent Dataset Results (data kept outside repo)
- **Research answer:** **`66`** distinct patients (SQL & independent `csv` check: **`MATCH`**, `research_query_recorded: true`, `leak_scan: PASS`, HMAC cert check: **`VALID`** for key holder, runtime **`288.51s`**).
- **Reconciliation:** `patients.csv` `3,539 = 3,539 + 0` (`changed: 0`); `conditions.csv` `35,874 = 35,874 + 0` (`changed: 0`); `medications.csv` `371,210 = 371,210 + 0` (`changed: 368,946`); `observations.csv` `1,480,409 = 1,479,160 + 1,249` (`changed: 14,680`).
- **Rule counts:** `drug_normalized: 368,946`, `unparsed_drug_name: 2,264` (`0` metformin missed out of `28,065`), `exact_duplicate: 1,249`, `stop_before_start_blanked: 70`, `unit_converted: 14,680` (`10` Globulin `g/dL→g/L`, `30` ALT/AST/ALP `[iU]/L→U/L`, `14,640` eGFR `33914-3` `mL/min→mL/min/{1.73_m2}`).

## Privacy & Release Certificate
- Deterministic `HMAC-SHA256` pseudonyms (`state/hmac.key`, git-ignored); no names, addresses, SSN/IDs, birth or death dates stored. Fixed non-zero day offset (`±365`) per patient across all tables; leap-day rule (Feb 29 turns `N` on Mar 1) preserves eligibility.
- `QueryGuard` refuses counts `0..9`, complements `1..9`, and pairwise `|A-B|` / `|B-A|` in `1..9` against persisted hashed history (`state/`); no free SQL, max 1 decimal threshold, no echoed input or stack traces.
- **Standout feature — Release Certificate (`out/certificate.md` + `.json`):** SHA-256 hashes, reconciliation, per-rule counts, verification status, attack suite results, leak scan status, honest known limits, **plus an HMAC-SHA256 signature** (`python -m pipeline.certificate --cert out/certificate.json --key state/hmac.key`) that lets the key holder detect changes; it is not a public signature that judges can verify on their own. Idea came from the build plan and AI-assisted brainstorming on shipping safety proof with each published dataset.

## Limits, Omissions & AI Log Summary
- **Limits:** (1) Crafted **3-query inclusion-exclusion attack** bypasses pairwise checks when total `N` is known (`2N-(c1+c2+c3)=1`); (2) identical refusals still reveal a privacy boundary (refusal-as-oracle); (3) 2-letter surnames risk false positives in prose; (4) for LOINC `33914-3` (eGFR, defined per `1.73 m2`), `mL/min` and `mL/min/{1.73_m2}` are treated as the same quantity with the value unchanged.
- **Omitted (by scope/₹0):** Auth, RBAC, query budgets, audit logs, differential-privacy noise, dashboard, hosting, AI chat layer.
- **AI log highlights** (full log: [`AI_LOG.md`](../AI_LOG.md)): Caught (1) DuckDB `cte_params`/`where_params` ordering bug, (2) uncompiled regex bottleneck (>300s on 371k meds), (3) `None` vs `date` `TypeError` sorting mixed `STOP` dates on real data, (4) `medications.csv` `changed_rows` overcounting & `[iU]/L` enzyme units, and (5) `run.py` guard-history consistency on refusal.

## 3-Minute Demo (full commands in [`docs/DEMO.md`](DEMO.md); uses temp `--history-dir`)
1. `run.py --data <DATA> --history-dir <TEMP>` → `MATCH`, `66`, cert HMAC `VALID`, `PASS` (`288.51s`).
2. `python -m pipeline.certificate --cert out\certificate.json --key state\hmac.key` → `VALID`.
3. `python demo_bad_inputs.py` → `9/9 PASS` (wrong unit, `2025-02-30`, negative HbA1c, unknown patient, missing file, planted surname leak, single-patient refusal, swap refusal, honest 3-query bypass).
4. Live-call new question with zero code changes: `query.py --history-dir <TEMP> --diagnosis 44054006 --drug lisinopril --min-age 40`.
