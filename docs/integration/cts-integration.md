# CTS integration (DPS V4)

DPS follows the CTS developer's contract of 8 Dec 2026, the meetings of 9–10 Dec 2026, and the developer's API mail of 10 Dec 2026 ([last-discussion/MEETING-2026-12-10-decisions-and-open-points.md](../decisions/meetings/MEETING-2026-12-10-decisions-and-open-points.md)).

**DPS creates zero tables in the CTS database.** DPS uses its own unified store (`DPS_DB_DSN` — PostgreSQL 15+ or `<DPS_WORK_DIR>\dps.db` in SQLite WAL mode): `cov_dps_job`, `cov_dps_fact`, `cov_dps_evidence`, `dps_retry`, `dps_rate_bucket`, `dps_auth_token`, `dps_cascade_calibration`, and `okf_deal_graph` (plus engine scratch tables `dps_engine_job` and `dps_engine_fact`).

## The handshake table: `cov_document_job`

Core inserts one row per uploaded document, with status `PENDING` (D1). DPS reads these columns:

| Column | Use |
|---|---|
| `job_id` | `{jobId}` in the callback URL (`VARCHAR(36)` / text). |
| `doc_id` | Links to optional `cov_document_upload` (for `sha256` verification when read permission exists; safely skipped on single-table grants covering `cov_document_job` only). |
| `document_location` | File DPS reads (local path; verified by magic bytes/OOXML ZIP contents (`A-09`), size/page limits, and optional `DPS_ALLOWED_INPUT_ROOTS`). |
| `cp_id` | `cpId` in every callback call and `dpsKey` / OKF graph key. |
| `status` | `PENDING` (Core) → `IN_PROGRESS` → `COMPLETED` or `ERROR` (only DPS writes these three). |
| `type_of_job` | `ONBOARDING`, `AMENDMENT`, `MONITORING` (any case). `ASSESSMENT` routes as monitoring until `O5` is finalized. |
| `created_at` | Scheduling order + same-`cp_id` burst detection (`SINGLE` vs `BULK` lane). |
| `updated_at` | Heartbeat every `30 s`, and ownership fence (`300 s` stale takeover). |
| `error_message` | Progress text while `IN_PROGRESS`; sanitized 1-line outcome or reason at completion/`ERROR`. |

DPS updates **only** `status`, `updated_at`, and `error_message` on `cov_document_job`.

## End-to-End Handshake Flow

```text
User uploads -> Core writes cov_document_job (status = PENDING)
             -> DPS bridge claims (status = IN_PROGRESS, error_message = "0% - Claimed by DPS")
             -> Heartbeat updates updated_at + progress every 30 s ("10%" -> "90%")
             -> Checks document_location (+ cov_document_upload.sha256 when accessible)
             -> Routes by type_of_job: onboarding | amendment | certificate | financials
             -> Reconciles critical figures against frozen Parser V1 (57372c21)
             -> Commits cov_dps_evidence + cov_dps_fact + dps_retry atomically (DELIVERING)
             -> POST /api/v1/auth/login (DB-locked refresh 120 s prior to expiry / on 401)
             -> POST /api/v1/document-jobs/{jobId}/intermediate-covenants (<= 50 items/call)
             -> POST /api/v1/document-jobs/{jobId}/staging-values (monitoring figures, optional)
             -> Sets COMPLETED only after every outbox batch ACKs, else retries (10,20,40 s) -> ERROR
User reviews -> CTS View button calls GET /dps/v1/covenant-evidence/{evidenceId} (:8765)
             -> Maker-checker approves -> Core publishes to master tables
```

*(Crash recovery invariant: if a worker stops after results commit to `cov_dps_evidence` + `dps_retry` while status is `DELIVERING`, the next worker resumes outbox delivery directly with zero re-parse and zero duplicate LLM calls.)*

## Endpoints DPS Calls (`CTS_API_BASE`, e.g. `:9315`)

| Endpoint | Body DPS sends | DPS expects |
|---|---|---|
| `POST /api/v1/auth/login` | `{"username", "password"}` (`CTS_API_USER`, `CTS_API_PASSWORD`) | `accessToken`, `accessTokenExpiresAt` (`15 min` in developer sample) |
| `POST /api/v1/document-jobs/{jobId}/intermediate-covenants` | `{"cpId": ..., "items": [<= 50 covenant rows]}` with `Authorization: Bearer <accessToken>` | HTTP `200` `{jobId, cpId, createdCount, updatedCount}`; `createdCount + updatedCount == sent` |
| `POST /api/v1/document-jobs/{jobId}/staging-values` | `{"cpId": ..., "items": [figures]}` | Any `2xx` (`404/405/501` treated gracefully as not implemented yet under `DPS_STAGING_OPTIONAL=true`) |

## Endpoints DPS Serves (`:8765`, `Authorization: Bearer <DPS_SERVICE_TOKEN>`)

- **`GET /dps/v1/covenant-evidence/{evidenceId}`** (CTS View button): returns full evidence (`ev.v2` + additive `ev.v3` metadata):

```json
{
  "evidenceId": "4f0c...", "dpsKey": "6c1f...", "source": "DPS",
  "ctsJobId": "393bad84-...", "cpId": "CP-1001", "docId": "...",
  "document": {"name": "agreement.pdf", "type": "pdf", "sha256": "9b1e..."},
  "term": "Consolidated Net Leverage Ratio",
  "category": "financial", "metric": "NET_LEVERAGE", "conditionExpression": "NET_LEVERAGE <= 3.75",
  "conditionType": "SUBSEQUENT", "status": "ACTIVE",
  "evidence": [{"page": 107, "pageSize": {"width": 612.0, "height": 792.0},
                "boxes": [[72.0, 100.5, 540.0, 130.0]], "quote": "The Net Leverage Ratio shall not exceed ...",
                "section": "7.11", "clause": "7.11(a)", "locator": null, "factId": "..."}],
  "thresholdSchedule": [{"from": "2020-01-01", "to": "2020-12-31", "operator": "<=", "value": "4"},
                        {"from": "2021-01-01", "to": null, "operator": "<=", "value": "3.75"}],
  "changes": [], "text": null,
  "needsCheck": true, "checkReasons": ["..."],
  "dpsJob": {"id": "...", "state": "approvable", "stage": "reconciled"},
  "schemaVersion": "ev.v3", "referencedDefinitions": [...], "formulaAst": "..."
}
```

- **`GET /dps/v1/deal-graph/{cpId}`** (Wave 2, off unless `DPS_ENABLE_OKF_EXPORT=true`): returns serialized OKF `v0.3` chronological counterparty graph across committed agreements and amendments.
- **Ops:** `GET /dps/v1/health` (unauthenticated), `GET /dps/v1/ready`, `GET /dps/v1/metrics`. All `:8765` HTTP responses attach `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Cache-Control: no-store`, `Referrer-Policy: no-referrer`, and enforce sliding-window per-IP RPM limits (`DPS_API_RATE_LIMIT_RPM=600`, `429 Retry-After: 60`).

## Covenant Row (`intermediate-covenants`)

| Field | Value DPS sends |
|---|---|
| `frequency` | `DAILY`, `WEEKLY`, `MONTHLY`, `QUARTERLY`, `YEARLY`, else `CUSTOM` |
| `startDate`, `endDate` | `YYYY-MM-DD` only when stated in the document (else `null`) |
| `effectiveDate`, `maturityDate` | `YYYY-MM-DDT00:00:00Z` only when stated (else `null`) |
| `conditionExpression` | `METRIC op value` (or `null` for non-financial duties) |
| `conditionType` | `PRECEDENT` for conditions precedent, else `SUBSEQUENT` |
| `classification` | `EXTERNAL` |
| `snapshotJson` | `{"source": "DPS", "evidenceId": "...", "dpsKey": "...", "needsCheck": true}` (`< 200` chars) |

Never sent: `covenantId`, `onboardingStatus`, `thresholdSource`, `cronExpression`. Pricing (`INTEREST_RATE`, `MARGIN`, `FEE`, `DAY_COUNT`) and `REPRESENTATION` clauses are excluded from covenant rows (`A-07`, `A-08`). `dpsKey` is summary-free (`SHA-256(cp_id|category|metric|op|thresh|freq|anchor)[:32]`) across covenants and monitoring figures (no list index, `A-11`), equal financial covenants merge across sections preserving all evidence (`A-13`), and `"lower of / min(...)"` clauses populate `alternativeLimits` (`A-10`).

## Status & `error_message` Matrix

| Moment | `status` | `error_message` |
|---|---|---|
| Waiting | `PENDING` | Ignored by UI |
| Working | `IN_PROGRESS` | `0% - Claimed by DPS`, `10% - Document opened`, `20% - Reading the document`, `40% - Extracting covenants`, `70% - Checking every figure against the document`, `90% - Saving to CTS` |
| Clean completion | `COMPLETED` | Empty |
| Needs human confirmation | `COMPLETED` | `N items saved; items marked 'needs check' must be confirmed: <reasons>` |
| Incomplete check (partial bad page / AI partial) | `COMPLETED` | `DPS could not finish every check; ...` |
| Nothing found | `COMPLETED` | `No covenants found in this document` (or `No figures found...`) — zero callbacks |
| Bad file / unsupported type / all packs failed / 4xx refusal | `ERROR` | Sanitized single-line user message (no paths, SQL, or tokens) |
| Gateway down / `5xx` / timeout / count mismatch | stays `IN_PROGRESS` | Retried at `10, 20, 40 s` (`DPS_RETRY_DELAYS_S`), then `ERROR` (`DEAD_LETTER` recorded) |
| Auth `401/403` | stays `IN_PROGRESS` | Pauses `AUTH_PAUSE_S` (`300 s`) without burning attempt budget |

- **Currency, Scale, Dates & Certificates:** Ambiguous currency symbols (`$`/`Rs.`/`¥`, `"Rupees 5"`, `($ thousand)`), ambiguous numeric dates (`04/05/2025`), unprinted/redacted covenant thresholds (`VALUE_NOT_STATED`), ambiguous comparison wording (`OPERATOR_AMBIGUOUS`), certificate printed thresholds, and certificate wording contradictions (`"is not in compliance"`) are preserved with `needsCheck = true` and explicit `checkReasons` (mirrored onto `cov_dps_fact`, `snapshotJson`, and `:8765` evidence payloads). `"Sri Lanka Rupees"` maps to `LKR` before `SR` (`SAR`) matching (`A-03`); `TEUR` tables flag bare single-dot `1.500` as `NUMBER_LOCALE_AMBIGUOUS` (`A-18`). No unrequested FX conversion is performed.
- **Observability, Slot Yield & Retention:** Per-job LLM calls, prompt/cached/completion/reasoning tokens, and estimated USD cost persist into `cov_dps_job.metrics_json["usage"]` (`O-01`). Reserved `SINGLE` slots dynamically yield to bulk jobs when no interactive job waited for `DPS_INTERACTIVE_HOLD_S=30` s (`DPS_DYNAMIC_BULK_SLOTS=1`, `P-06`), startup auth verifies CTS credentials (`DPS_STARTUP_AUTH_CHECK=1`, `B-32`), and terminal job cleanup defaults to `DPS_RETENTION_DAYS=90` (`0` disables, `O-03`).

## Run Commands

See [../setup.md](../setup.md) for `.env` / `.dps\` configuration, then run from `DPS-V4\`:

```powershell
.\scripts\start.ps1 -Mode check          # preflight check (-Production adds MySQL TLS + HTTPS check)
.\scripts\start.ps1 -Mode api            # DPS View API (:8765)
.\scripts\start.ps1 -Mode bridge         # DPS bridge worker
.\scripts\start.ps1 -Mode all            # runs BOTH View API (:8765) and Bridge worker against one store
```
