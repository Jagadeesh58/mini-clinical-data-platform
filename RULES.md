# Cleaning, Privacy, and Query Rules

> **Real dataset profile (Coherent Data Set, stored outside repo):**
> - `patients.csv`: `3,539` rows, `0` exact duplicates, `0` duplicate IDs; `BIRTHDATE` `YYYY-MM-DD` (`3,539`), `DEATHDATE` `YYYY-MM-DD` (`1,539`) / blank (`2,000`).
> - `conditions.csv`: `35,874` rows, `0` exact duplicates, `0` unknown patients; `START` `YYYY-MM-DD` (`35,874`), `STOP` blank (`22,007`).
> - `medications.csv`: `371,210` rows, `0` exact duplicates, `0` unknown patients; `START` `YYYY-MM-DDTHH:MM:SSZ` (`371,210`), `STOP` blank (`11,819`), `STOP < START` (`70`), `mentions_metformin` (`28,065`, `100%` detected, `0` missed).
> - `observations.csv`: `1,480,409` rows, `1,249` exact duplicates, `0` unknown patients; `DATE` `YYYY-MM-DDTHH:MM:SSZ` (`1,480,409`), `UNITS` blank (`51,831` text results), `VALUE` blank (`0`), `155` LOINC codes. HbA1c (`4548-4`) has `31,234` rows, all in `%`.
> - Multi-unit codes: `10834-0` Globulin (`g/L` `12,773`, `g/dL` `10` → converted `×10`); `1742-6`/`1920-8`/`6768-6` ALT/AST/ALP (`U/L` `14,574` each, `[iU]/L` `10` each → converted `1:1`); `33914-3` eGFR (`mL/min/{1.73_m2}` `17,164`, `mL/min` `14,640` → for LOINC `33914-3`, `mL/min` and `mL/min/{1.73_m2}` are the same quantity and the value is unchanged).

## 1. Research Question

Count distinct patients who satisfy all four criteria:

1. Condition SNOMED code `44054006` (Type 2 diabetes / "Diabetes") on **any** date.
2. First metformin `START` date = earliest valid `START` across **any** medication row whose derived generic ingredients contain `metformin` (including brand-only names and combination drugs).
3. Age in **completed years** on the first metformin `START` date is **>= 18**. Patients with unknown birth date are excluded from age filters.
4. At least one HbA1c observation (LOINC `4548-4`) strictly above `5.7` (in `%`, unrounded after unit conversion) taken on a **strictly later calendar day** (`obs_date > first_metformin_date`).

All dates and timestamps are interpreted as the **calendar date as written** (`YYYY-MM-DD`), with **no time zone conversion**.

## 2. Input Validation

All four required CSV files must exist, be valid UTF-8, and contain their required columns before processing starts:

| File | Required columns |
| --- | --- |
| `patients.csv` | `Id`, `BIRTHDATE` |
| `conditions.csv` | `PATIENT`, `CODE`, `START` |
| `medications.csv` | `PATIENT`, `CODE`, `DESCRIPTION`, `START` |
| `observations.csv` | `PATIENT`, `DATE`, `CODE`, `VALUE` |

Missing files or missing required columns fail immediately with a clear error message and non-zero exit code without publishing any new output.

## 3. Row Numbering and Rejection Log

- `row_number` in the rejection log is the 1-based **data row index** inside each CSV file (the first row after the header is row `1`).
- The rejection log (`rejection_log.csv`) contains **only** three columns: `file`, `row_number`, `rule`. No raw values, names, addresses, or patient IDs are written.
- Reconciliation invariant for every file:

  `rows_read == rows_kept + rows_removed_or_rejected`

- Rows modified in place (`changed_rows`) are counted **separately** from removed/rejected rows, and every rule reports its affected count.

## 4. Cleaning Rules

| Rule name | Applies to | Action | Counted as |
| --- | --- | --- | --- |
| `exact_duplicate` | All 4 files | Keep the first exact occurrence (matching raw column values); remove subsequent repeats | Removed |
| `conflicting_patient_merged` | `patients.csv` | When distinct non-duplicate rows share one `Id`, keep one consolidated patient row and log extra rows | Removed |
| `conflicting_patient_field` | `patients.csv` | Set every field that disagrees across conflicting rows of one `Id` to unknown (`None` for birth date, `"UNKNOWN"` otherwise) | Changed |
| `birth_date_unknown` | `patients.csv` | Missing, invalid, or post-`--as-of` birth date sets age to unknown; patient is excluded from age filters | Changed |
| `unknown_patient` | Conditions, medications, observations | Blank `PATIENT` or `PATIENT` not present in `patients.csv` | Rejected |
| `invalid_date` | Conditions, medications, observations | Non-ISO or impossible calendar date (e.g., `2025-02-30`) in `START`, `STOP`, or `DATE` | Rejected |
| `date_before_birth` | Conditions, medications, observations | Valid event date earlier than known patient birth date | Rejected |
| `date_after_as_of` | Conditions, medications, observations | Valid event `START`/`DATE` later than an explicitly provided `--as-of` cutoff (default: no cutoff — all valid calendar dates accepted) | Rejected |
| `stop_before_start_blanked` | Conditions, medications | Valid `STOP < START`: blank `STOP` and keep the row | Changed |
| `invalid_stop_blanked` | Conditions, medications | Invalid calendar date in `STOP`: blank `STOP` and keep the row | Changed |
| `stop_before_birth_blanked` | Conditions, medications | Valid `STOP` earlier than known birth date: blank `STOP` and keep the row | Changed |
| `stop_after_as_of_blanked` | Conditions, medications | Valid `STOP` later than `--as-of`: blank `STOP` and keep the row | Changed |
| Blank `STOP` | Conditions, medications | Keep row as ongoing | Kept |
| `blank_lab_value` | Observations | Empty/whitespace `VALUE` | Rejected |
| `negative_hba1c` | Observations (`4548-4`) | HbA1c value `< 0` | Rejected |
| `invalid_lab_value` | Observations (`4548-4`) | Non-numeric HbA1c value | Rejected |
| `drug_normalized` | Medications | Derived generic ingredients from brand alias / salt / form / combination splitting (counted as changed only when output differs from normalized raw string) | Changed |
| `unparsed_drug_name` | Medications | No known generic or brand alias matched (kept as-is and counted in aggregate report; not counted in `changed_rows`) | Flagged |
| `unit_converted` | Observations | Converted numeric value to canonical unit for its LOINC code | Changed |
| `missing_numeric_unit` | Observations | Numeric value with missing unit or no established canonical unit for its LOINC code | Rejected |
| `unconvertible_unit` | Observations | Numeric value with unit not convertible to the LOINC canonical unit | Rejected |
| Text results | Observations | `TYPE == "text"` or non-numeric value (excluding `4548-4`) requires no unit | Kept |

## 5. Drug Normalization

- Descriptions are split on `/`, `+`, `;`, ` with `, and ` and `.
- Brand aliases map to generic ingredients (e.g., `Glucophage` -> `metformin`, `Janumet` -> `metformin + sitagliptin`, `Glucovance` -> `glyburide + metformin`, `Synjardy` -> `empagliflozin + metformin`, `Xigduo` -> `dapagliflozin + metformin`, `Invokamet` -> `canagliflozin + metformin`).
- Dosage, route, form, and salt tokens (`HCl`, `hydrochloride`, `mg`, `oral tablet`, `extended release`, etc.) are stripped/ignored during matching.
- Unseen combinations containing a known generic (e.g., `NovelBrand 50 mg / Metformin HCl 500 mg Oral Tablet`) still yield the matched generic ingredient (`metformin`).
- Descriptions with zero matched ingredients are counted under `unparsed_drug_name` without printing patient identifiers.

## 6. Unit Normalization

- Exactly one canonical unit per numeric LOINC code:
  - **HbA1c (`4548-4`)**: canonical unit is `%`. Values in `mmol/mol` convert as `0.09148 * value + 2.152`, **unrounded**. Any other or blank unit is rejected.
  - **Listed conversions** (length, mass, concentration, temperature, glucose, cholesterol, triglycerides, creatinine, and `33914-3` eGFR where `mL/min` and `mL/min/{1.73_m2}` are the same quantity with the value unchanged) convert between compatible units.
  - **All other numeric LOINC codes**: choose the most common normalized unit across valid numeric observations for that code; ties are broken **alphabetically**. Rows with unconvertible units are rejected.
- Text observations require no unit.

## 7. Leap-Day Birthday Rule

Completed years at an event date are computed **before** date shifting using:

```text
age = event.year - birth.year - ((event.month, event.day) < (birth.month, birth.day))
```

For a patient born on **February 29** (e.g., `2000-02-29`):
- On **February 28** of a non-leap year (e.g., `2018-02-28`): `(2, 28) < (2, 29)`, so the patient is **17** (excluded from `>= 18`).
- On **March 1** of a non-leap year (e.g., `2018-03-01`): `(3, 1) >= (2, 29)`, so the patient is **18** (included in `>= 18`).
- In a leap year (e.g., `2020-02-29`): `(2, 29) >= (2, 29)`, so the patient turns **20** on February 29.

Because ages are computed before shifting and stored directly (capped at `90`, representing `90+`), shifting dates never changes age eligibility.

## 8. Privacy Rules

- Patient IDs are replaced with deterministic `HMAC-SHA256` pseudonyms using a locally generated, git-ignored key (`state/hmac.key`).
- Only needed columns are copied into DuckDB: no names, addresses, SSN, driver's license, passport, birth date, or death date are stored.
- Every patient receives one fixed, deterministic, **non-zero** day offset across all tables.
- Age at each event is computed before shifting and capped at `90` (`90+`).
- DuckDB uses a private temporary directory deleted in `finally` even on failure.
- Builds happen in a temporary staging folder and are published to `out/` **only** if reconciliation, independent verification, and leak scanning all pass.

## 9. Output Suppression and Query Guard

- No patient count from `0` to `9` is printed anywhere; `run.py`, `verify.py`, and certificates show `suppressed` (cleaning row counts may be shown).
- Both CLI (`query.py`) and API (`api.py`) share `pipeline/guard.py`.
- A query is refused with the single identical message `Query refused to protect patient privacy.` when:
  - `count` is `0..9`, or
  - `total_population - count` is `1..9`, or
  - for any earlier accepted query `B` in the dataset's persisted history, `|A - B|` or `|B - A|` is `1..9`.
- Query history is stored per dataset SHA-256 hash outside `out/` in transactional SQLite (`state/history.sqlite`, `BEGIN IMMEDIATE`, WAL, `synchronous=FULL`, keyed HMAC-SHA256 member fingerprints), persisting across restarts and concurrent processes.
- First-use creation of `state/hmac.key` and `state/history.key` uses an fsynced sibling temp file published atomically via `os.link` (with `O_EXCL` fallback), `0o600` permissions where supported, strict hex/length validation, and bounded retries so concurrent processes always converge on one valid key.
- Default release policy (`approved_templates`) permits:
  1. The official research query template.
  2. Single-filter counts (diagnosis-only, drug-only, or lab-code-only without thresholds).
  3. Single-dimension **allowlisted lab-threshold queries** (`APPROVED_LAB_ALLOWLIST` in `config.py`: validated LOINC code, canonical unit match, `>`, `>=`, `<`, or `<=` operator only, finite number with max 1 decimal place, and coarse clinically standard cutoffs — e.g., HbA1c `4548-4` in `%` at `{5.7, 6.0, 6.5, 7.0, 8.0, 9.0}`).
  Arbitrary multi-filter combinations, unsupported labs/units, exact `=` on continuous labs, and non-allowlisted thresholds (threshold walking) are refused with the identical privacy refusal message. Opt-in `pairwise` mode exists only for attack demonstrations and tests.
