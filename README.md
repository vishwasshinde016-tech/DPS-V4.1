# DPS V4: covenant document reader for CTS

**Folder `DPS-V4` (branch `main`, version `4.0.0`; the branch was named `v4-release` until 14 Dec 2026). Setup & GitHub Copilot instructions: [docs/setup.md](docs/setup.md).**
The Python package is `dps` (renamed from `dps_v2` on 14 Dec 2026). Parser Version One (`src/ctsdps`, code_sha256 `57372c21…`) is unchanged alongside the V4 `v3_hybrid` CPU-first engine.

- Beginner-Friendly Architecture Guide & Diagrams (`.mmd` + `.svg`): [docs/architecture/architecture-guide.md](docs/architecture/architecture-guide.md)
- Final V4 Architecture: [docs/architecture/DPS-V4-final-architecture.md](docs/architecture/DPS-V4-final-architecture.md)
- Release & Rollback Guide: [docs/architecture/DPS-V4-release-architecture.md](docs/architecture/DPS-V4-release-architecture.md)
- Primary Research & Benchmarks: [docs/architecture/DPS-V4-primary-research.md](docs/architecture/DPS-V4-primary-research.md) and [docs/research/why-this-build-is-faster/DPS-V4-AI-design-speed-research.pdf](docs/research/why-this-build-is-faster/DPS-V4-AI-design-speed-research.pdf)
- Readers & Reconciliation: [docs/architecture/readers-and-reconciliation.md](docs/architecture/readers-and-reconciliation.md) (CTS wire/evidence contract: [docs/integration/cts-integration.md](docs/integration/cts-integration.md))
- Environment template: [.env.example](.env.example) (copy to `.env` or run `.\scripts\setup.ps1`; Arize Phoenix is optional via `requirements/phoenix.txt`).

DPS reads covenant documents (loan agreements, amendments and waivers, compliance certificates, financial statements).
It only extracts: it finds the covenants, changes and figures in them, each with its page and exact sentence, and
reads no approved covenants (CTS applies changes and tests figures). It checks every critical figure
against the pinned Parser Version One. It saves the result into CTS through the CTS gateway, for a person to review
and publish.

## How it follows the CTS contract

As agreed with the CTS developer and the architect on 9-10 Dec 2026 ([docs/prd.md](docs/prd.md)):

1. Core inserts a row in `cov_document_job` after an upload (status `PENDING`).
2. The DPS worker claims the job and sets `IN_PROGRESS`; while it works, `error_message` shows the progress
   (`Processing: 40% (...)`).
3. DPS reads the file at `document_location` and runs its engine.
4. DPS writes one evidence row per covenant in its own table `cov_dps_evidence`, logs in
   (`POST /api/v1/auth/login`) and posts the covenants to
   `POST /api/v1/document-jobs/{jobId}/intermediate-covenants` in batches of 50. Each row's `snapshotJson` carries
   only the `evidenceId`; the UI's View button reads the rest from `GET /dps/v1/covenant-evidence/{evidenceId}`.
   Monitoring figures go to the proposed `POST /api/v1/document-jobs/{jobId}/staging-values`.
5. DPS sets the job `COMPLETED`, or `ERROR` with a reason the user can act on.

**DPS creates no tables in the CTS database.** Its own tables and files live in its own folder (`DPS_WORK_DIR`).
Integration guide and prompt for the CTS team: [docs/integration/INTEGRATION-PROMPT.md](docs/integration/INTEGRATION-PROMPT.md).

## Job types

| `type_of_job` | DPS reads | Sends to CTS |
|---|---|---|
| `ONBOARDING` | loan agreement, facility agreement, trust deed | covenant rows: one per covenant (conditions precedent as `PRECEDENT`), with its printed name and dated thresholds in the evidence row |
| `AMENDMENT` | amendment, waiver | the changed covenants, with each change (operation, old/new value, waived period, page, sentence) in the evidence row; CTS maker-checker applies them |
| `MONITORING` (or `ASSESSMENT`) | compliance certificate or financial statements (DPS tells them apart) | figures, statements and printed thresholds (proposed API); no covenant rows. CTS tests the figures |

File types: PDF (text and scanned, with OCR), Word (DOCX), Excel (XLSX), CSV.

## Quick start (Windows, one command)

Put this repository at `DPS-V4` (e.g. `C:\DPS-V4`), then in PowerShell:

```
cd C:\DPS-V4
powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1          # installs everything (add -InstallPython if Python 3.12 is missing)
notepad .\.dps\.env                                                                   # fill in the four Azure OpenAI values
.\scripts\start.ps1 -Mode local                                  # DPS on this laptop with no real CTS (fake CTS + worker, one window)
.\scripts\start.ps1 -Mode demo                                   # 4 real documents through a local copy of the CTS contract
.\scripts\start.ps1 -Mode demo-all                               # all sample documents, compared with the reference run
.\scripts\start.ps1 -Mode bridge                                 # the worker against the real CTS (fill .dps\cts.env first)
.\scripts\start.ps1 -Mode api                                    # the DPS API for the UI's View button (port 8765)
```

`scripts/setup.ps1` creates `.venv` with every library at its exact version (`requirements/lock.txt`), gives the DPS scan
lane its OCR models, creates the settings files in `.dps\` (ignored by git, so secrets never go to GitHub), and checks
the installation, including Parser Version One's fingerprint. Add `-Wheelhouse <folder>` to install offline from a
folder of wheels.

| Folder | What |
|---|---|
| `src/dps/` | DPS V4 (`dps` package): bridge, engine, hybrid parser, AI extraction, rules, reconciliation, covenant rows |
| `src/ctsdps/` | Parser Version One (ctsdps 0.2.0rc1), frozen and byte-exact from its release; DPS checks its fingerprint before and after every run |
| `models/` | The five PP-OCRv6 OCR model files used by Parser Version One and the DPS scan lane |

## Settings

| Variable | What |
|---|---|
| `CTS_DB_URL` | The CTS database (for `cov_document_job`) |
| `CTS_API_BASE` | The CTS gateway, e.g. `http://localhost:9315` |
| `CTS_API_USER`, `CTS_API_PASSWORD` | DPS's login (`POST /api/v1/auth/login`); or `CTS_API_TOKEN`, a fixed bearer token |
| `DPS_CTS_BATCH`, `DPS_RETRY_DELAYS_S` | Covenants per callback (default `50`); retry waits in seconds (default `10,20,40`, then ERROR) |
| `DPS_SERVICE_TOKEN` | Bearer token the UI sends to the DPS API (`-Mode api`) |
| `CTS_PROPOSED_APIS` | `0` turns off the proposed staging-values endpoint (default `1`) |
| `DPS_WORK_DIR` | DPS's private working folder (default `./work`) |
| `AZURE_API_BASE`, `AZURE_API_KEY`, `AZURE_DEPLOYMENT`, `AZURE_API_VERSION` | Azure OpenAI; or a settings file named by `DPS_ENV_FILE` |
| `DPS_PARSER_HOME`, `DPS_PARSER_MODELS` | Parser Version One and its OCR models |
| `DPS_TRACE_ENDPOINT` | Tracing on: OTLP/HTTP endpoint, e.g. `http://localhost:6006/v1/traces` (unset = off) |
| `DPS_TRACE_PROJECT`, `DPS_TRACE_CONTENT` | Phoenix project (`dps-v4` in `.env`, fallback `dps-v2` in `tracing.py`); `0` records token counts without prompt/answer text |

Details: [docs/architecture/DPS-V4-final-architecture.md](docs/architecture/DPS-V4-final-architecture.md) and [.env.example](.env.example).

## Tracing (Arize Phoenix)

Every job can be traced end to end in [Arize Phoenix](https://github.com/Arize-ai/phoenix), a local trace viewer: the
job, each stage, each of the parallel pack calls, every model request with its prompt, answer, input / cached / output
/ reasoning tokens and time, Parser Version One and the CTS API calls. Tracing is off unless `DPS_TRACE_ENDPOINT` is
set, so a normal run is unchanged. Phoenix runs from its own venv, outside the build folder:

```
py -3.12 -m venv C:\phoenix-venv; C:\phoenix-venv\Scripts\python.exe -m pip install arize-phoenix   # once
powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1 -Mode phoenix                        # window 1: Phoenix
powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1 -Mode demo -Doc onb-aed440m -Trace   # window 2: traced run
```

Spans follow the OpenInference conventions, so Phoenix shows token counts, latency and the call tree without
configuration. The Azure key and request headers are never recorded, images are recorded by size only, and Phoenix
listens on this machine only. See [docs/operations/tracing.md](docs/operations/tracing.md) for what each span holds.

## What DPS stores

All state lives in DPS's unified store (`DPS_DB_DSN`: PostgreSQL 15+ or `<DPS_WORK_DIR>\dps.db` in SQLite WAL mode) and per-job artifacts inside `DPS_WORK_DIR` (zero tables created in CTS):

| Store / Path | Table or folder | What it holds and why DPS needs it |
|---|---|---|
| `DPS_DB_DSN` | `cov_dps_job` | Unified job ledger: claim lease fence, attempt counter, status lifecycle (`QUEUED`/`PARSING`/`EXTRACTING`/`VERIFYING`/`DELIVERING`/`COMPLETED`/`ERROR`/`CANCELLED`), retry schedule, reuse keys, and timings. Lets a `DELIVERING` job resume callbacks without re-parsing. |
| `DPS_DB_DSN` | `cov_dps_fact` | Every extracted finding: kind, metric, operator, exact value, unit, currency, scale, dates, page, quote, highlight box, guard state (`grounded` / `needs_confirmation` / `unresolved`), and reasons. |
| `DPS_DB_DSN` | `cov_dps_evidence` | One row per covenant sent to CTS (`id` = `snapshotJson.evidenceId`): page, page size, boxes, quote, section, file SHA-256, dated `thresholdSchedule`, `changes`, definition chains, formula AST, and `checkReasons` (`ev.v3` View button payload). |
| `DPS_DB_DSN` | `dps_retry`, `dps_rate_bucket`, `dps_auth_token` | Transactional callback outbox (`10s, 20s, 40s` retries -> `DEAD_LETTER`), SQL cluster Azure RPM/TPM bucket, and Fernet-encrypted CTS JWT cache. |
| `DPS_DB_DSN` | `dps_cascade_calibration`, `okf_deal_graph` | Optional Wave-2 BARGAIN cascade calibration and OKF `v0.3` chronological amendment deal graph. |
| `DPS_DB_DSN` | `dps_engine_job`, `dps_engine_fact` | Detailed per-attempt engine runs and fact reconciliation ledger. |
| `DPS_WORK_DIR` | `jobs/`, `cache/`, `udr/` | Page text, AI wire responses, parser `udr.v2` outputs, and parsed DOCX/XLSX/CSV artifacts for audit and caching. |

DPS writes nothing of its own into the CTS database: only `status`, `updated_at`, and `error_message` on `cov_document_job`, plus callbacks through the CTS API.

## Repository layout

| Path | What |
|---|---|
| `src/dps/cts/` | The worker (`bridge.py`: claims jobs, runs the engine, calls the CTS gateway), the CTS API client and the payload (`payload.py`: findings to covenant rows and figures) |
| `src/dps/service/` | The job machinery: API (`api.py`), worker, private job store (`repo.py`, `db.py`), rate limit |
| `src/dps/pipeline/` | One document end to end: `run_document.py` routes pages to the text lane (`run_agreement.py`) and the scan lane (`run_scanned.py`); planner, routing, preflight |
| `src/dps/parsing/` | Reading files: hybrid parser adapter, warm Parser V1 pool, document structure, tables, schedules, redlines, OCR |
| `src/dps/extraction/` | Finding covenants and figures: Azure OpenAI calls (`extractor.py`), deterministic fast paths, amendments, certificates, financial statements |
| `src/dps/rules/` | Checks that hold or flag rows: gates, reconciliation with Parser V1, governing clauses, resolver, privacy |
| `src/dps/values/` | Numbers and currencies, reporting periods, metric families |
| `src/dps/export/` | Output formats: the compact wire format and the OKF graph export |
| `src/dps/observability/` | Telemetry and Arize Phoenix tracing |
| `src/dps/config.py` | Loads `.env` and the `.dps\` settings files |
| `src/ctsdps/` | Parser Version One, frozen (never edit: its fingerprint is checked) |
| `src/dps_v2/` | Old package name, only so the hash-pinned holdout scorer still imports; new code uses `dps` |
| `scripts/` | What an operator runs: `setup.ps1`, `start.ps1`, `check_deploy.py`, `build_wheel.py`, `demo.py`, `replay_job.py`, `phoenix_report.py` |
| `evaluation/` | Accuracy scoring (never shipped): `goldkit/`, holdout check, independent scoring, stability gate, Codex judging |
| `tests/` | `unit/`, `regression/` (audit-round fixes), `integration/` (CTS contract, parser, store), `property/`, `metamorphic/`, `golden/`, `chaos/`, `parity/`, `performance/`, `mutation/` |
| `tests/fakes/fake_cts_api/` | The fake CTS for local tests (never deployed; not in the CTS integration copy). See [tests/fakes/fake_cts_api/README.md](tests/fakes/fake_cts_api/README.md) |
| `migrations/` | The DPS job-store tables: `postgres/001_init.sql`, `sqlite/001_init.sql` |
| `models/` | OCR model files (PP-OCRv6) with `SHA256SUMS` |
| `requirements/` | Exact library versions: `lock.txt` (required), `phoenix.txt` (optional tracing) |
| `bugs/` | Open points for the CTS team and the Architect: `DPS-BUGS-AND-GAPS.md`, `CTS-BUGS-AND-CONFLICTS.md`, `ARCHITECT-DECISIONS-NEEDED.md` |
| `docs/` | `architecture/`, `integration/`, `operations/`, `decisions/`, `research/`, `setup.md`, `prd.md`, and the sample documents (`docs/samples`, main repository only) |

Only `src/dps` is packaged. Run `pytest` in the main repository with `docs/samples/` to execute the full corpus + unit/contract suite, or in the stripped CTS integration copy for unit/contract verification.

## Documentation

| Read | What |
|---|---|
| [docs/architecture/DPS-V4-final-architecture.md](docs/architecture/DPS-V4-final-architecture.md) | Authoritative DPS V4 (`4.0.0`) architecture, 4-flow routing, DFDs, and security boundaries |
| [docs/architecture/DPS-V4-release-architecture.md](docs/architecture/DPS-V4-release-architecture.md) | Verified V4 release scorecard, currency/locale/date/breach hardening, and rollback guide |
| [docs/prd.md](docs/prd.md) | The DPS V4 requirements extending the Dec 9–10 CTS contract and how DPS meets each |
| [docs/integration/INTEGRATION-PROMPT.md](docs/integration/INTEGRATION-PROMPT.md) | Integration guide and a ready prompt for the CTS developer and UI team |
| [docs/decisions/meetings/](docs/decisions/meetings/MEETING-2026-12-10-decisions-and-open-points.md) | The last meeting: decisions, open points and DPS suggestions |
| [docs/integration/cts-integration.md](docs/integration/cts-integration.md) | The CTS contract in detail: statuses, progress, retries, field values, evidence |
| [docs/architecture/architecture-guide.md](docs/architecture/architecture-guide.md) | Complete beginner-friendly architecture walkthrough, 8 verified SVGs (`docs/architecture/diagrams/`), and technology inventory |
| [docs/architecture/diagrams/04-execution-flow.svg](docs/architecture/diagrams/04-execution-flow.svg) | Every flow step by step: scheduling, lanes, onboarding, amendment, certificate, statements, and retries |
| [docs/operations/demo.md](docs/operations/demo.md) | Run the demo and what to point out |
| [docs/architecture/diagrams/deep-flow-libraries-payloads.png](docs/architecture/diagrams/deep-flow-libraries-payloads.png) | One image of the whole application: the 10 steps, every library and engine, the payloads at each hand-over ([HTML](docs/architecture/diagrams/deep-flow-libraries-payloads.html)) |
| [docs/operations/logs-and-monitoring.md](docs/operations/logs-and-monitoring.md) | Watch DPS while documents are processed: live log, job progress, per-job files, traces |
| [docs/operations/known-issues.md](docs/operations/known-issues.md) | What is not done yet, and why it is safe |
| [docs/decisions/architect-questions/](docs/decisions/architect-questions/README.md) | The open questions for CTS |
| [docs/README.md](docs/README.md) | Index of all documentation |
