# DPS in CTS: integration handoff for the CTS developer

DPS (Document Processing Service) reads one uploaded document and turns it into covenant rows or reported
figures for CTS. It runs as a separate Python service next to the CTS Spring services. This page describes the
build in `CTS-DPS-V4` (DPS code in `dps-v4/`) as of 15 Dec 2026.

Read with: `WHAT-DPS-SENDS-TO-CTS.md` (real payloads from local runs), `dps-v4/docs/integration/cts-integration.md`.

## 1. The pieces

| Piece | Where | Port | Role |
|---|---|---|---|
| CTS frontend | `frontend/` (Vite) | 9312 | Upload screen, review screen |
| CTS API gateway | `api-gateway/` | 9315 | Single entry for the UI **and for DPS** (JWT) |
| CTS auth service | `auth-service/` | 9320 | Login, users, roles (`cov_users` DB) |
| CTS covenant service | `covenant-service/` | 9310 | Uploads, jobs, covenant rows, figures (`cov_monitoring` DB) |
| **DPS bridge (worker)** | `dps-v4`, `python -m dps.cts.bridge` | none | Polls CTS for jobs, extracts, posts results |
| **DPS View API** | `dps-v4`, `uvicorn dps.service.api:app` | 8765 | Evidence for the CTS "View" button |
| DPS store | MySQL DB `dps_store` | 3306 | DPS's own tables (never in `cov_monitoring`) |
| Azure OpenAI | external | HTTPS | The AI that reads the sentences |

Start DPS (both bridge and View API): `dps-v4\scripts\start.ps1 -Mode all`, with the settings of section 6.

## 2. The contract in one picture

```
User uploads in CTS UI
  -> CTS covenant-service: POST /api/v1/credit-proposals/{cpId}/document-upload   (onboarding / amendment)
                           POST /api/v1/monitoring/cp/{cpId}/compliance-certificate (monitoring)
     saves file + cov_document_upload (sha256), inserts cov_document_job (status PENDING)
  -> DPS bridge polls cov_document_job, claims the job (IN_PROGRESS), reads the file, extracts
  -> DPS posts results through the CTS gateway (JWT of the dps-service user):
        POST /api/v1/document-jobs/{jobId}/intermediate-covenants   (covenant rows, batches of 50)
        POST /api/v1/document-jobs/{jobId}/staging-values           (reported figures)
  -> DPS sets cov_document_job.status = COMPLETED (or ERROR) + error_message (one line for the user)
  -> CTS UI polls GET /api/v1/document-jobs/{jobId}, shows the rows
  -> "View" on a row: covenant-service calls DPS View API
        GET /dps/v1/covenant-evidence/{evidenceId}   (page, clause, quote, boxes)
```

DPS has **no tables in the CTS database** and never inserts covenant or figure rows directly: all saves go through
the CTS API, so CTS validation and audit apply.

## 3. CTS tables DPS touches

| Table (`cov_monitoring`) | DPS access | What for |
|---|---|---|
| `cov_document_job` | SELECT + UPDATE (`status`, `updated_at`, `error_message` only) | The job queue |
| `cov_document_upload` | SELECT `sha256` (only on older builds without `cov_document_job.doc_sha256`) | File fingerprint |
| `cov_applied_covenant_intermediate` | none (written by CTS from the API call) | Covenant rows DPS sends |
| `cov_staging_value` | none (written by CTS from the API call) | Figures DPS sends |

Job queue rules (`dps-v4/src/dps/cts/bridge.py`):
- Picks `status IS NULL OR 'PENDING'`, or `IN_PROGRESS` untouched for `DPS_STALE_S` (300 s: its worker died).
- Claim: `UPDATE ... SET status='IN_PROGRESS', error_message='0% - Claimed'`. Every later update is fenced on the
  `updated_at` it wrote last, so two workers never own one job.
- While running, `error_message` holds progress (`40% - Extracting`); at the end the result line, e.g.
  `Extracted 73 covenants (12 flagged); Source review required for 44 unmatched checks`.
- File check: SHA-256 of `document_location` must equal `cov_document_job.doc_sha256`, else ERROR.
- Duplicate guard (CTS side): `active_doc_key` = `cp_id|doc_sha256` while PENDING/IN_PROGRESS, unique
  (`db/integration/cts_dps_v4_job_fingerprint.sql`); upload answers 409 `JOB_ALREADY_RUNNING`.

DB grants DPS needs on CTS: SELECT, UPDATE on `cov_document_job` (and SELECT on `cov_document_upload` for older
builds). Nothing else.

## 4. Flow by flow (`cov_document_job.type_of_job`)

| type_of_job | DPS workflow | Input files | What DPS extracts | Where it lands in CTS |
|---|---|---|---|---|
| `ONBOARDING` | onboarding | Loan / facility agreement: PDF (digital or scanned), DOCX | Covenants: financial (ratio + limit, e.g. `INTEREST_COVER >= 3`) and non-financial (undertakings: reporting, negative, affirmative, insurance), conditions precedent | `cov_applied_covenant_intermediate` via `intermediate-covenants` |
| `AMENDMENT` | amendment | Amendment / waiver letter, redline PDF | Changes to covenants: new threshold, waiver (SUSPENDED), deletion (EXPIRED), new covenant | Same table, rows carry `changes` and status |
| `MONITORING` | certificate **or** financials (DPS decides from the content) | Compliance certificate (PDF), financial statements (PDF, XLSX, CSV) | Reported figures (EBITDA, debt, ratios as reported, "no default" statements) with as-of date | `cov_staging_value` via `staging-values` |

Steps inside DPS for every flow:

1. **Checks / preflight**: file exists, type allowed (PDF, DOCX, XLSX, CSV), not password-protected, size/page limits
   (`DPS_MAX_FILE_BYTES`, `DPS_MAX_PAGES`), SHA-256 matches.
2. **Routing**: first pages read without AI: confirms the job type fits the document (a certificate sent as
   ONBOARDING is held with `WORKFLOW_MISMATCH`).
3. **Reading lanes**: each page sorted DIGITAL (text layer), SCANNED (image: OCR with PP-OCR models in
   `dps-v4/models`) or BLANK. Frozen Parser V1 (`src/ctsdps`) produces the reference text (UDR v2) used later to
   verify quotes.
4. **Prepare**: running headers/footers removed, sentences split, clause map built (`9.1`, `10.2`...), numbers
   tagged (the AI may only cite tags, never type a number), duty sentences ("shall", "must", "will not") listed in a
   ledger that must each get an answer, sentences grouped by clause into packs.
5. **AI**: one Azure OpenAI request per pack (parallel, retries, hedge after 35 s, answer cache). The model returns
   compact rows: kind, sentence ids, metric, operator, number tag, frequency, dates.
6. **Rules / gates**: values bound back to the printed numbers, clause and page from the source (not from the AI),
   dates only when printed (never invented), representations and procedural clauses kept out of covenants,
   `needsCheck` + reasons for anything not proven.
7. **Reconcile**: every quote matched word by word against Parser V1's text; a value not found = flagged.
8. **Source coverage**: an independent list of duty sentences; any with no row is reported in the job message and
   on the evidence (`sourceCoverage`) for a reviewer.
9. **Deliver**: one transaction in DPS's store (evidence + facts + outbox), then the outbox is POSTed in order,
   then the final status.

## 5. What DPS sends (API payloads)

Login (once, token kept encrypted in DPS's store, refreshed): `POST /api/v1/auth/login`
`{"username": CTS_API_USER, "password": CTS_API_PASSWORD}`, then `POST /api/v1/auth/refresh`.
DPS's CTS user is `dps-service` with role `DPS_SERVICE` (`db/integration/auth_dps_service_role.sql`).

**Covenant rows**: `POST /api/v1/document-jobs/{jobId}/intermediate-covenants` (max 50 items per call)

```json
{ "cpId": "CP-1006",
  "items": [ {
    "conditionExpression": "INTEREST_COVER >= 3",     // null for non-financial
    "conditionType": "SUBSEQUENT",                     // or PRECEDENT
    "classification": "EXTERNAL",
    "frequency": "QUARTERLY",                          // CUSTOM when not printed
    "startDate": "2018-12-05", "endDate": null,        // only when printed, else null
    "effectiveDate": "2018-12-05T00:00:00Z", "maturityDate": null,
    "snapshotJson": "{\"source\":\"DPS\",\"evidenceId\":\"...\",\"dpsKey\":\"...\",\"needsCheck\":true}"
  } ] }
```

`category` (financial / non_financial), page, clause, quote, `needsCheck` and `checkReasons` live in DPS's evidence
row; CTS reads them with the `evidenceId` from `snapshotJson`.

**Figures**: `POST /api/v1/document-jobs/{jobId}/staging-values`
items with `key, kind, metric, valueExact, asOfDate, currency, scale, page, quote, needsCheck, checkReasons,
dpsFactId`. CTS stores them in `cov_staging_value`. (Proposed endpoint, agreed with the architect;
`CTS_PROPOSED_APIS=0` switches it off.)

**Errors**: 400/404/409/422 from CTS = ERROR at once with one line. 5xx, 429, network = job stays IN_PROGRESS and
is retried after 10, 20, 40 s (`DPS_RETRY_DELAYS_S`), then ERROR. 401/403 = DPS pauses, job released, no attempt
lost. Every batch must be confirmed before COMPLETED.

**DPS View API** (port 8765, header `Authorization: Bearer <DPS_SERVICE_TOKEN>`; every endpoint except health
refuses a missing or wrong token):

| Endpoint | Used by |
|---|---|
| `GET /dps/v1/covenant-evidence/{evidenceId}` | CTS "View" on a row (`DpsClient.java`) |
| `GET /dps/v1/cts-jobs/{ctsJobId}/covenant-evidence` | CTS review screen, all rows of a job |
| `GET /dps/v1/evidence/{factId}` | One extracted fact |
| `GET /dps/v1/deal-graph/{cpId}` | Optional: covenants of a CP as a graph |
| `POST /dps/v1/jobs`, `GET /dps/v1/jobs/{id}`, `.../events`, `.../cancel`, `.../full-exhibit` | Direct DPS jobs (not used by the CTS upload flow) |
| `POST /api/data/values` | Local stand-in for the staging API (tests only) |
| `GET /dps/v1/health`, `/ready`, `/metrics` | Ops (health needs no token) |

## 6. Settings (one `.env` at `CTS-DPS-V4/.env`; never commit it)

| Key | Meaning |
|---|---|
| `CTS_DB_URL` | CTS MySQL for `cov_document_job` (DPS's DB user, SELECT/UPDATE on that table only) |
| `CTS_API_BASE` | CTS gateway, e.g. `http://localhost:9315` |
| `CTS_API_USER`, `CTS_API_PASSWORD` | DPS's CTS login (`dps-service`) |
| `DPS_DB_DSN` | DPS store (MySQL `dps_store`, user with CRUD on its own tables) |
| `DPS_SERVICE_TOKEN` | Shared token: covenant-service -> DPS View API |
| `DPS_VIEW_API_URL` | Where covenant-service finds DPS (default `http://127.0.0.1:8765`) |
| `AZURE_API_BASE`, `AZURE_API_KEY`, `AZURE_DEPLOYMENT`, `AZURE_API_VERSION` | Azure OpenAI |
| `DPS_CTS_BATCH` (50), `DPS_JOB_SLOTS`, `DPS_STALE_S` (300), `DPS_RETRY_DELAYS_S` | Throughput and retries |
| `DPS_ALLOWED_INPUT_ROOTS` | Folders DPS may read files from (set it to the CTS storage folder; unset = the job file's own folder) |
| `LOG_FILES_DIR`, `PHOENIX_ENABLED`, `LOKI_ENABLED` | Logs, AI traces (Phoenix), Loki/Grafana |

## 7. DPS's own tables (`dps_store`, created by `dps-v4/migrations/mysql/001_init.sql`)

| Table | Holds |
|---|---|
| `cov_dps_job` | One row per CTS job DPS ran (lease, stage, metrics, cost) |
| `cov_dps_fact` | Every extracted fact (category, needs_check, confidence) |
| `cov_dps_evidence` | What the View button shows (page, clause, quote, boxes, reasons, source coverage) |
| `dps_retry` | Outbox: every API call to CTS, its state and HTTP answer |
| `dps_engine_job`, `dps_engine_fact` | Engine internals per attempt |
| `dps_auth_token` | The CTS token, encrypted |
| `dps_rate_bucket` | Azure rate limit shared by all workers |
| `dps_cascade_calibration`, `okf_deal_graph` | Model calibration, optional deal graph |
| `dps_answer_cache`, `dps_clause_cache` | AI answer caches (**not in `001_init.sql` yet**: add them, or the caches stay off) |

## 8. CTS database changes this build needs (`db/integration/`)

| Script | Change |
|---|---|
| `cts_dps_v4_job_fingerprint.sql` | `cov_document_job.doc_sha256`, `active_doc_key` + unique key, FK to `cov_document_upload` |
| `cts_dps_v4_schema_changes.sql` | `cov_applied_covenant_intermediate`: `job_id`, `doc_id`, `evidence_id`, `applied_covenant_id`; `start_date`, `effective_date`, `maturity_date` nullable (dates are never invented) |
| `cts_dps_v4_covenant_history.sql` | `review_status`, `review_note`; `cov_applied_covenant.bound_direction`, `active_key` (replaces `uk_applied_per_cp`) |
| `auth_dps_service_role.sql` | Role `DPS_SERVICE` for the `dps-service` user |
| `dps_figures_source.sql` | Figure source for DPS staging values |
| `cts_dps_v4_remove_ml.sql` | Removes the old ML threshold parts (**not run locally yet**) |

## 9. Known open points (15 Dec 2026)

- Onboarding sends every borrower obligation as a row, including Events of Default and loan mechanics (repay at
  term end, prepayment notice). Decide whether CTS wants only monitorable covenants; the filter is in
  `dps-v4/src/dps/cts/payload.py` (`_plan`).
- A financial covenant whose ratio is in a separate document (e.g. "Key Terms") comes as non-financial with
  `VALUE_NOT_STATED`.
- `dps_answer_cache` / `dps_clause_cache` missing from `001_init.sql`.
- `start.bat` needs `java` and `mvn` on PATH (portable copies are in `.tools/`).
