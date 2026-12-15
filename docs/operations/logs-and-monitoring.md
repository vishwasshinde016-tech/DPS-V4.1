# Logs and monitoring: watching DPS while documents are processed

Run every command from the repository root (`DPS-V4\`). DPS has four places to look.

## 1. The live log (terminal and one .log file per job)

Every `scripts\start.ps1` mode turns the live log on (`DPS_LIVE_LOG=1`), so every job, whatever the file
(PDF, Word, Excel, CSV, scanned PDF) and whatever the flow (onboarding, amendment, certificate, financials), is shown
in colour in the window DPS runs in and is saved as plain text. `-NoLive` turns it off.

```powershell
.\scripts\start.ps1 -Mode local                                  # fake CTS + worker in one window (no real CTS)
.\scripts\start.ps1 -Mode local -File <document> -JobType AMENDMENT
.\scripts\start.ps1 -Mode bridge                                 # real CTS (settings from .env)
.\scripts\start.ps1 -Mode bridge -FakeCts                        # local fake CTS (start it first: -Mode fake-cts)
.\scripts\start.ps1 -Mode api                                    # jobs sent to the DPS View API
.\scripts\start.ps1 -Mode demo                                   # sample documents, no CTS
.\scripts\start.ps1 -Mode bridge -NoLive                         # without the live log
```

What you see:

- **While a job runs:** one short line per event (job start, each step, each AI request, the result).
- **When the job ends:** its report, one box per step, in the order DPS works:

| Step | What the box shows |
|---|---|
| 1 CTS bridge | the job row DPS claimed (every attribute; the lease as `***`), the full payload handed to the engine, the final status written back |
| 2 Checks | a table of every check with its value and limit: job type, file type, size against `DPS_MAX_FILE_BYTES`, pages against `DPS_MAX_PAGES`, allowed folder, SHA-256 fingerprint |
| 3 Routing | the readers and parser engines DPS has, which ones it chose, and the first look (no AI) at the first pages |
| 4 Parser V1 | the UDR v2 output: format, text units, tables, quality, and the folder it was saved in |
| 5 Reading | how the pages were sorted (DIGITAL, SCANNED, BLANK, TEXT_SUSPECT) and which lane read them |
| 6 Prepare | what DPS's own rules did before any AI request: sentences, number tags, duty sentences, what was left out and why, the packs |
| 7 AI | one line per request (what was sent, tokens, seconds, retries), whether every planned pack was answered, and one request explained in four parts |
| 8 Rules | rows built, rows a person must review and why (`needsCheck` reasons in plain words) |
| 9 CTS API | every call with its full request and full response (the Bearer token as `***`) |
| 10 Saved | every folder and table the job wrote to |
| ★ Summary | how long the whole job took, how long each step took, AI requests, tokens and an estimated cost |

Each box starts with **What happens here** and four points (**Input, Program, Libraries, Output**) and ends with
`⏱ this step: <time> · job time so far: <time>`.

Where the files are (`<work>` is `DPS_WORK_DIR`, by default `work\`):

- `<work>\logs\jobs\<date>-<time>-<document>-<job id>.log`: the report of one job (same text as the terminal, no colour)
- `<work>\logs\dps-live.log`: the short live lines of every job

```powershell
Get-ChildItem work\logs\jobs | Sort-Object LastWriteTime | Select-Object -Last 5
Get-Content work\logs\dps-live.log -Wait -Tail 50      # follow all jobs from a second window
```

What is never written: the Azure API key, request headers, CTS passwords, access or refresh tokens, or the lease.
Examples that quote the document's text are shown only in the local modes (`local`, `demo`, `-FakeCts`:
`DPS_LIVE_SAMPLE=1`); against a real CTS the report has counts, timings and tokens only.

The usual Python log (warnings and errors only while the live log is on) still goes to the same window. To keep a
copy of the whole window as well:

```powershell
.\scripts\start.ps1 -Mode bridge *>&1 | Tee-Object -FilePath work\bridge.log
```

## 2. Job progress (what the CTS screen shows)

While a job runs, DPS writes its progress into `cov_document_job.error_message`:
`0% - Claimed`, `10% - Started`, `20% - Reading`, `40% - Extracting`, `70% - Checking`, `90% - Saving`.
When it ends, the same column holds the result ("Extracted 5 covenants (5 flagged); ...") or the reason for `ERROR`.
The CTS UI shows it on refresh.

With the local fake CTS:

```powershell
.\scripts\start.ps1 -Mode fake-show               # all jobs
.\scripts\start.ps1 -Mode fake-show -Job <job id> # one job with its saved covenants
```

Live updates from the DPS API (needs the API running, `.\scripts\start.ps1 -Mode api`, and `DPS_SERVICE_TOKEN`):
`GET /dps/v1/jobs/{dps job id}/events` sends one server-sent event whenever the job's state, stage or counts change;
`GET /dps/v1/jobs/{dps job id}` returns the current state. Both need `Authorization: Bearer <DPS_SERVICE_TOKEN>`.

## 3. Per-job files (what happened inside one job)

Each job works in `work\jobs\<dps job id>\attempt-0\`:

| File | What it holds |
|---|---|
| `text\run_summary.json` | Steps, timings, the AI pack calls with their attempts (HTTP 429 retries) and errors |
| `azure_usage.json` | AI calls, prompt / cached / completion tokens for the job |
| `items.json` (certificate, statement and amendment jobs) | What was extracted, before it is sent to CTS |

DPS deletes a COMPLETED job's folder at once and keeps an ERROR job's folder for
`DPS_KEEP_ERROR_WORKDIR_HOURS` (default 24). To keep every folder while testing, set this in `.env` before starting:

```
DPS_KEEP_WORKDIR=1
```

## 4. Visual traces (optional, Arize Phoenix)

Phoenix is optional and not installed by default (see [tracing.md](tracing.md)). When installed:

```powershell
.\scripts\start.ps1 -Mode phoenix          # window 1: Phoenix UI on http://localhost:6006
.\scripts\start.ps1 -Mode bridge -Trace    # window 2: the worker, sending traces
```

Open http://localhost:6006 to see each document's steps and AI calls with timings and tokens.
`python scripts\phoenix_report.py` summarises where time and tokens went.

## Try it end to end locally (fake CTS, no real CTS needed)

One window (fake CTS + worker, live log below):

```powershell
.\scripts\start.ps1 -Mode local -File "C:\path\to\document.pdf" -JobType ONBOARDING
```

A second window to add documents and see results:

```powershell
.\scripts\start.ps1 -Mode fake-job -File "C:\path\to\other.pdf" -JobType MONITORING
.\scripts\start.ps1 -Mode fake-show
```

The fake CTS exists only in the development repository (`tests/fakes/fake_cts_api`), not in the CTS integration copy.
