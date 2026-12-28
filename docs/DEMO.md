# 3-Minute Demo Script (Isolated History)

All demo queries use a temporary `--history-dir` so they **never** pollute or consume the real `state/` query history.

## PowerShell (Windows)

```powershell
$data = "C:\path\to\coherent-clinical-data-csv"
$demoHist = Join-Path $env:TEMP ("demo_hist_" + [guid]::NewGuid().ToString("N").Substring(0,8))
New-Item -ItemType Directory -Force $demoHist | Out-Null

# 1. Single-command pipeline: clean, bulk COPY, verify, attacks, leak scan, signed cert (~45s-4m)
.\.venv\Scripts\python.exe run.py --data $data --history-dir $demoHist

# 2. Release certificate + full integrity check (HMAC, DuckDB/log SHA-256, Markdown)
Get-Content out\certificate.md
.\.venv\Scripts\python.exe -m pipeline.certificate --cert out\certificate.json --key state\hmac.key --out out

# 3. All bad inputs & attacks in one zero-setup script (10/10 PASS)
.\.venv\Scripts\python.exe demo_bad_inputs.py

# 4. Bad CLI inputs (20s)
.\.venv\Scripts\python.exe run.py --data "$env:TEMP\missing_folder" --out "$env:TEMP\no_out"
.\.venv\Scripts\python.exe query.py --history-dir $demoHist --lab 4548-4 --op ">" --threshold 5.75
.\.venv\Scripts\python.exe run.py --data $data --no-shift

# 5. Refused narrow query, unapproved multi-filter query & threshold walking under approved_templates
.\.venv\Scripts\python.exe query.py --history-dir $demoHist --diagnosis 44054006 --drug metformin --min-age 18 --lab 4548-4 --op ">" --threshold 99.0 --later-than-start
.\.venv\Scripts\python.exe query.py --history-dir $demoHist --diagnosis 44054006 --drug lisinopril --min-age 40
.\.venv\Scripts\python.exe query.py --history-dir $demoHist --lab 4548-4 --op ">" --threshold 6.3

# 6. Approved single-filter & allowlisted lab-threshold queries
.\.venv\Scripts\python.exe query.py --history-dir $demoHist --drug lisinopril
.\.venv\Scripts\python.exe query.py --history-dir $demoHist --lab 4548-4 --unit "%" --op ">" --threshold 6.5

# 7. Cleanup temporary demo history
Remove-Item -Recurse -Force $demoHist
```

## Bash (macOS / Linux)

```bash
DATA=/path/to/coherent-clinical-data-csv
DEMO_HIST=$(mktemp -d)
.venv/bin/python run.py --data "$DATA" --history-dir "$DEMO_HIST"
.venv/bin/python -m pipeline.certificate --cert out/certificate.json --key state/hmac.key --out out
.venv/bin/python demo_bad_inputs.py
.venv/bin/python query.py --history-dir "$DEMO_HIST" --lab 4548-4 --unit "%" --op ">" --threshold 6.5
.venv/bin/python query.py --history-dir "$DEMO_HIST" --diagnosis 44054006 --drug metformin --min-age 18 --lab 4548-4 --op ">" --threshold 99.0 --later-than-start
rm -rf "$DEMO_HIST"
```
