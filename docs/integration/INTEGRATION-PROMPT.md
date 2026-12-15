# DPS V4 ↔ CTS: integration guide and prompt

For the CTS developer (Hitendra) and the UI team. Part 1 is a ready prompt for Copilot/Claude/ChatGPT; Parts 2–5 summarize the contract and test checklist.

---

## Part 1. Prompt (copy everything in the box)

```text
You are integrating DPS V4 (4.0.0, a Python service in this repository) with our CTS application (Spring Boot, MySQL,
API gateway on http://localhost:9315). Read these files first, in this order:
  docs/integration/cts-integration.md, docs/integration/INTEGRATION-PROMPT.md,
  docs/decisions/meetings/MEETING-2026-12-10-decisions-and-open-points.md, docs/prd.md,
  docs/architecture/DPS-V4-final-architecture.md.

Facts that are already agreed (do not change them):
1. Core inserts a row in cov_document_job with status 'PENDING' for every uploaded document. Only DPS writes
   IN_PROGRESS, COMPLETED and ERROR. DPS also writes updated_at (every 30 s) and error_message.
   DPS needs SELECT/UPDATE on cov_document_job only (it creates zero tables in CTS and skips cov_document_upload
   gracefully if inaccessible).
2. While IN_PROGRESS, error_message holds fixed progress strings ("0% - Claimed by DPS", "40% - Extracting covenants",
   etc.). At COMPLETED it is empty or a short summary ("No covenants found in this document", "N items saved; ...").
   At ERROR it is one sanitized line without tracebacks, file paths, SQL, or tokens.
3. DPS logs in with POST /api/v1/auth/login {username, password} and sends Authorization: Bearer <accessToken>.
   It re-authenticates 2 minutes before accessTokenExpiresAt and once more after a 401.
4. DPS calls POST /api/v1/document-jobs/{jobId}/intermediate-covenants with {cpId, items} (<= 50 items/call).
   It sets COMPLETED only after every batch answers HTTP 200 with createdCount + updatedCount == sent.
5. Each item carries: frequency, startDate, endDate, effectiveDate, maturityDate (dates only when stated in the
   document), conditionExpression, conditionType (PRECEDENT | SUBSEQUENT), classification (EXTERNAL), snapshotJson.
   DPS does NOT send covenantId, onboardingStatus, thresholdSource or cronExpression.
6. snapshotJson is compact (< 200 chars): {"source":"DPS","evidenceId":"<uuid>","dpsKey":"<32-hex>","needsCheck":true}.
   dpsKey is deterministic and independent of LLM phrasing variations; evidenceId points to DPS's evidence row
   committed atomically BEFORE the first callback POST.
7. View button (:8765): GET http://<dps-host>:8765/dps/v1/covenant-evidence/{evidenceId} with
   Authorization: Bearer <DPS_SERVICE_TOKEN>. Returns document metadata, page/pageSize/boxes/quote/section/clause,
   thresholdSchedule, changes, needsCheck/checkReasons, and additive ev.v3 fields (referencedDefinitions, formulaAst).

Your tasks:
A. CTS backend: verify cov_document_job.error_message, return 4xx on invalid requests, generate covenantId on save
   (keyed from cpId + snapshotJson.dpsKey for clean idempotent updates), provide a dedicated service account (O2),
   and clarify remaining open points (O1 validate API, O5 type_of_job enum, O8 staging-values spec).
B. UI: show error_message during IN_PROGRESS, block concurrent duplicate uploads, wire View button to :8765.
C. Joint test: fill .env (or .dps\cts.env), run `.\scripts\start.ps1 -Mode check`, start `-Mode api` and `-Mode bridge`.
```

---

## Part 2. Key V4 Integration Guarantees

| Guarantee | Details |
|---|---|
| No `covenantId`, `onboardingStatus`, `thresholdSource`, `cronExpression` | Omitted cleanly (`payload.py`); CTS assigns defaults (`ACTIVE`, `MASTER`) |
| Single-table CTS grant support | `bridge.claim` / `_finish` touch only `cov_document_job`; `cov_document_upload` lookup degrades cleanly if inaccessible |
| Commit-before-callback (`:8765` never 404s) | `repo.commit_results` saves `cov_dps_evidence`, `cov_dps_fact`, and `dps_retry` in one ACID transaction prior to first `:9315` POST |
| Stale `DELIVERING` recovery | If a worker stops after committing results, the next owner resumes outbox delivery with zero re-parse and zero LLM calls |
| Extract-only amendments & monitoring | Changes stored on evidence `changes[]`; monitoring figures routed to `/staging-values` (`DPS_STAGING_OPTIONAL=true`) |

## Part 3. Settings (`.env` or `.dps\cts.env`, never committed)

Copy [.env.example](../../.env.example) to `.env` (or populate `.dps\cts.env`):

```ini
CTS_DB_URL=mysql+pymysql://<dps_user>:<password>@<host>:3306/cov_monitoring
CTS_API_BASE=http://localhost:9315
CTS_API_USER=<dps service account>
CTS_API_PASSWORD=<its password>
DPS_SERVICE_TOKEN=<long random token shared with CTS UI>
# Optional separate Postgres 15+ unified DPS store (empty = SQLite WAL in ./work/dps.db):
DPS_DB_DSN=
```

## Part 4. DPS's Own Separate Store (`cov_dps_evidence` & Companion Tables)

Created automatically by DPS in its own database (`DPS_DB_DSN` — PostgreSQL 15+ via `migrations/postgres/001_init.sql` or SQLite WAL via `migrations/sqlite/001_init.sql`). Zero tables are created in CTS.

## Part 5. Joint Test Checklist

1. `.\scripts\start.ps1 -Mode check` → `{"status": "PREFLIGHT_PASS", ...}`
2. Start View API and Bridge together (`.\scripts\start.ps1 -Mode all`, or separately `.\scripts\start.ps1 -Mode api` + `.\scripts\start.ps1 -Mode bridge`).
3. Upload `ONBOARDING`, `AMENDMENT`, and `MONITORING` documents in CTS: verify `IN_PROGRESS` progress updates, `COMPLETED` terminal state, rows in `cov_applied_covenant_intermediate`, per-job `cov_dps_job.metrics_json["usage"]`, and `:8765` View-button highlight boxes.
4. Upload a corrupted/password-protected/mismatched-extension PDF: verify immediate `ERROR` with actionable single-line `error_message` and zero callback rows.
