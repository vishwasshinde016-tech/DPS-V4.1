# DPS V4 Developer & GitHub Copilot Setup Guide

This folder (`DPS-V4/`) is completely self-contained. Everything needed to install, configure, test, and run DPS V4 against local or live CTS lives inside this folder.

---

## Instructions for GitHub Copilot (Runbook)

When a developer asks GitHub Copilot (or any AI setup assistant) to set up DPS V4 from this folder:

1. **Install everything DPS needs** (Python 3.12). A developer runs the first line: at the end it asks whether to
   install the optional Arize Phoenix tracing (default No). An AI assistant runs the second line, which never prompts and
   never installs Phoenix:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1
   powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -NonInteractive
   ```
   It creates `.venv`, installs every library at its exact version from `requirements/lock.txt`, links `src` into the
   environment (`dps_src.pth`), checks the frozen parser and the OCR model checksums, creates `.env` from
   `.env.example` if missing, and imports every required library. Add `-InstallPython` if Python 3.12 is missing, or
   `-Wheelhouse <folder>` for an offline install.
   *(By hand: `py -3.12 -m venv .venv`, `.\.venv\Scripts\python.exe -m pip install -r requirements/lock.txt`, write the
   full path of `src` into `.venv\Lib\site-packages\dps_src.pth`, then `.\.venv\Scripts\python.exe -m pip check`.)*
2. **Fill in `.env`** (never committed: `.gitignore` ignores `.env`, `.env.*` except `.env.example`, `.dps/`, `work/`,
   `out/`, `*.db`): `AZURE_*`, `CTS_DB_URL`, `CTS_API_BASE`, `CTS_API_USER`, `CTS_API_PASSWORD`, `DPS_SERVICE_TOKEN`,
   and optionally PostgreSQL `DPS_DB_DSN`.
3. **Verify before handing off:**
   ```powershell
   .\scripts\start.ps1 -Mode check
   .\scripts\start.ps1 -Mode check -Production   # when validating production MySQL TLS + HTTPS CTS settings
   .\.venv\Scripts\python.exe -m pytest
   ```
   *(Custom port / host options when running locally: `-ApiHost 0.0.0.0 -ApiPort 8765 -CtsPort 9315`.)*
   To watch jobs while testing (live log, progress, per-job files): [operations/logs-and-monitoring.md](operations/logs-and-monitoring.md).
3b. **No real CTS on this laptop? Run DPS locally against the fake CTS (one command):**
   ```powershell
   .\scripts\start.ps1 -Mode local
   .\scripts\start.ps1 -Mode local -File "C:\path\to\document.pdf" -JobType AMENDMENT   # and queue a document
   ```
   It starts the fake CTS (which creates `work\fake-cts.db` with the CTS job table) and the worker in one window.
   Add more documents from a second window with `.\scripts\start.ps1 -Mode fake-job -File <document> -JobType
   ONBOARDING|AMENDMENT|MONITORING`; see results with `.\scripts\start.ps1 -Mode fake-show`. Documents are copied
   into `test-docs\` (git-ignored) when they are elsewhere.
   **Do not run plain `-Mode check` first when testing locally:** with a fake-CTS `.env` it fails with
   `JOB_TABLE_UNAVAILABLE` until the fake CTS has been started (`-Mode check -FakeCts` checks against the running
   fake CTS). The check's `hint` field says what to do.
4. **Ask the user about Arize Phoenix (human in the loop).** Phoenix tracing is optional and not every developer needs
   it. After `-NonInteractive` setup, the assistant MUST ask:
   > *"Core DPS V4 setup is complete and verified. Arize Phoenix / OpenTelemetry tracing is optional and not installed.
   > Would you like me to install it (`requirements/phoenix.txt` inside `.venv`), or leave it out?"*
   Only on **Yes**: `powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -SkipPackages -WithPhoenix`
   (or `.\.venv\Scripts\python.exe -m pip install -r requirements/phoenix.txt`). Details:
   [operations/tracing.md](operations/tracing.md).

---

## Architecture & CTS Integration Summary

- **Separate Databases (Zero CTS Schema Changes):**
  - **CTS MySQL (`CTS_DB_URL`):** DPS reads/updates **only** `cov_document_job` (`status`, `updated_at`, `error_message`) and the upload fingerprint (`cov_document_job.doc_sha256`, else `cov_document_upload.sha256`); with no fingerprint the job ends `ERROR FILE_NOT_VERIFIED` (fail closed). DPS creates **no** tables in CTS and never reads `cov_covenant_master` from CTS.
  - **DPS Unified Store (`DPS_DB_DSN`):** Separate SQLite WAL (`./work/dps.db` default) or PostgreSQL 15+ (`postgresql+psycopg://...`) holding `cov_dps_job`, `cov_dps_evidence`, `cov_dps_fact`, `dps_retry`, `dps_rate_bucket`, `dps_auth_token`, `dps_cascade_calibration`, and `okf_deal_graph`.
- **4 Extraction Flows (`type_of_job` -> workflow):**
  - `ONBOARDING` -> `onboarding` (full loan/facility agreements & CPs)
  - `AMENDMENT` -> `amendment` (new obligations + structured change ops `UPDATE`/`ADD`/`WAIVE`/`DELETE`)
  - `MONITORING` / `ASSESSMENT` -> auto-routes between `certificate` (compliance certificates) and `financials` (financial statements / CSV / XLSX)
- **CTS HTTP APIs Called by DPS (`CTS_API_BASE`, e.g. `http://localhost:9315`):**
  1. `POST /api/v1/auth/login` (`{"username", "password"}` -> Bearer `accessToken`)
  2. `POST /api/v1/document-jobs/{jobId}/intermediate-covenants` (`{"cpId", "items": [<=50]}` — excludes `covenantId`, `onboardingStatus`, `thresholdSource`, `cronExpression`; asserts `createdCount + updatedCount == sent`)
  3. `POST /api/v1/document-jobs/{jobId}/staging-values` (optional monitoring values; gracefully handles 404/405/501)
- **DPS API Served to CTS UI (`:8765`, `Authorization: Bearer <DPS_SERVICE_TOKEN>`):**
  - `GET /dps/v1/covenant-evidence/{evidenceId}` — Evidence details for the CTS View button (committed atomically before CTS callback POST)
  - `GET /dps/v1/deal-graph/{cpId}` — Wave 2 chronological OKF v0.3 graph (off unless `DPS_ENABLE_OKF_EXPORT=true`)
  - `GET /dps/v1/health`, `/ready`, `/metrics`

---

## Quick Start Commands (After `.env` is configured)

1. **Test locally with included Fake CTS (no CTS MySQL needed):**
   - Terminal 1: `.\scripts\start.ps1 -Mode fake-cts`
   - Terminal 2: `.\scripts\start.ps1 -Mode api`
   - Terminal 3:
     ```powershell
     .\scripts\start.ps1 -Mode fake-job -File docs\samples\<doc>.pdf -Cp CP-1001 -JobType ONBOARDING
     .\scripts\start.ps1 -Mode bridge -FakeCts
     .\scripts\start.ps1 -Mode fake-show
     ```
2. **Run against real local/staging CTS (`http://localhost:9315` + MySQL `cov_monitoring`):**
   - Fill `.env` (`CTS_DB_URL`, `CTS_API_BASE=http://localhost:9315`, `CTS_API_USER=superadmin`, `CTS_API_PASSWORD=...`, `DPS_SERVICE_TOKEN=...`, `DPS_ALLOWED_INPUT_ROOTS=...`, `AZURE_*`).
   - **Important `.env` tip:** If the MySQL password contains `#` (for example `p#ss1`), URL-encode `#` as `%23` in `CTS_DB_URL` (`p%23ss1`), and set `DPS_ALLOWED_INPUT_ROOTS` to match CTS's `covenant.document-storage.base-path`.
   - Run preflight: `.\scripts\start.ps1 -Mode check`
   - **1-click start (recommended — launches BOTH View API `:8765` and Bridge worker sharing the same `.env`/store):**
     ```powershell
     .\scripts\start.ps1 -Mode all
     ```
   - Or run separately (if hosting on two different machines, point both to one shared PostgreSQL `DPS_DB_DSN`):
     - Terminal 1 (View API `:8765`): `.\scripts\start.ps1 -Mode api`
     - Terminal 2 (Worker Bridge): `.\scripts\start.ps1 -Mode bridge`
