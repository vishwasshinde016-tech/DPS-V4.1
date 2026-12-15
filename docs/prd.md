# DPS V4 (`4.0.0`) Product Requirements (Extending the Dec 9–10 CTS Contract)

> **V4 Note:** The functional CTS contract below (`F1–F24`, `O1–O11`) remains intact in **DPS V4 (`4.0.0`)**. Internally, DPS V4 ships the unified PostgreSQL/SQLite WAL store (`repo.py`), dual-lane scheduler (`DPS_JOB_SLOTS=4`, `DPS_SINGLE_RESERVED_SLOTS=2`, dynamic idle bulk yield `DPS_DYNAMIC_BULK_SLOTS=1`), CPU-first `v3_hybrid` parser (`63–149 MB` RSS, `frozen_ctsdps` toggleable fallback), OCR-text-first scan lane (`DPS_MAX_VISION_IMAGES=60`), bounded `MONITORING` OCR triage + narrative review fallback, compact wire + prefix caching + per-pack effort/cap/dedupe, per-job token/cost accounting (`metrics_json["usage"]`), magic-byte intake checks, and optional `BARGAIN` cascade / `OKF v0.3` deal graph. See [architecture/DPS-V4-final-architecture.md](architecture/DPS-V4-final-architecture.md) and [architecture/DPS-V4-release-architecture.md](architecture/DPS-V4-release-architecture.md).

DPS (Document Processing Service) reads loan documents uploaded in CTS and proposes covenants, amendment changes and
monitoring figures for a person to review. This document is the requirement set agreed with the CTS developer, the
architect and the UI team in the meetings of 9 and 10 Dec 2026. Each requirement names its source and how DPS meets it.

Sources: [last-discussion/MEETING-2026-12-10-decisions-and-open-points.md](decisions/meetings/MEETING-2026-12-10-decisions-and-open-points.md),
the CTS developer's API mail (10 Dec 2026), and the question workbook in `developer-architect-questions/`.

## 1. Scope

| In scope | Not in scope |
|---|---|
| Read PDF (text and scanned), DOCX, XLSX, CSV | Images and XLS uploads (O6: later, if needed) |
| Onboarding: every covenant of an agreement, financial and non-financial | Deciding the test day (`cronExpression`): CTS |
| Amendment: the changes, as extracted facts for review | Changing approved covenants: CTS maker-checker |
| Monitoring: figures from compliance certificates and financial statements | Testing covenants: the CTS formula engine |
| Evidence for the View button (page, box, sentence) | The viewer itself: UI team (PDF viewer library) |
| Progress and error text for the job screen | Publishing: the user in CTS |
| Tracing of every job and model call (Arize Phoenix, local) | Production hosting (decided when a client comes) |

## 2. Roles

| Who | Owns |
|---|---|
| Core (CTS) | Upload, file storage, `cov_document_job` row with status `PENDING`, covenant ids, publishing, testing |
| DPS | Statuses `IN_PROGRESS`, `COMPLETED`, `ERROR`; extraction; evidence rows; callback calls |
| UI team | Job screen (progress text on refresh), review screen, View button, "please check" display |
| Architect | Amendment approval flow, monitoring endpoint, deployment |

## 3. Functional requirements

| # | Requirement | Source | DPS V4 (`4.0.0`) |
|---|---|---|---|
| F1 | Pick up jobs Core created with status `PENDING` (or NULL); only DPS writes `IN_PROGRESS`, `COMPLETED`, `ERROR` | D1, Wakad 2 recording | Done |
| F2 | Set `COMPLETED` only after the callback answered 200 for every batch | Rec 3, 00:43 | Done |
| F3 | Read the file at `document_location` (local path now; SharePoint later) | A5, C5 | Done (local path + magic-byte / OOXML content verification `A-09`) |
| F4 | Job types `ONBOARDING`, `AMENDMENT`, `MONITORING`, any case; unknown type: `ERROR` with a reason | A7, O5 | Done; `ASSESSMENT` read as monitoring until O5 is answered |
| F5 | Extract each covenant as written, financial and non-financial | B4, B12 | Done; pricing & `REPRESENTATION` articles excluded (`A-07`/`A-08`), equal financial covenants merged with all evidence (`A-13`), `"lower of"` split into `alternativeLimits` (`A-10`) |
| F6 | Do not send `covenantId`, `onboardingStatus`, `thresholdSource`, `cronExpression` | Notes 09/12, B10 | Done |
| F7 | Dates, numbers, and currencies only when the source proves them; never guessed or FX-converted silently | D3, B11 | Done (`VALUE_NOT_STATED` on redactions, `PERIOD_AMBIGUOUS_FORMAT`, `FY`/`Q`/`THEREAFTER` fiscal ranges, `CURRENCY_AMBIGUOUS`, `"Sri Lanka Rupees"` → `LKR`, EU `1.234,56` & `TEUR` `1.500`, `BPS`) |
| F8 | `conditionType` and `classification` from the loan agreement | B5, B6 | Done: conditions precedent the AI identifies become rows with `PRECEDENT`, all other covenants `SUBSEQUENT`; `EXTERNAL` (every covenant of a loan document is imposed on the borrower) |
| F9 | Frequency as read from the document | B9 | Done (`CUSTOM` when not one of the CTS values) |
| F10 | At most 50 covenants per callback; split larger sets | B13, B16 | Done (`DPS_CTS_BATCH=50`) |
| F11 | Evidence in DPS's own table; send only its id in the callback | D4, U2, Rec 3 05:58 | Done: `cov_dps_evidence`, `snapshotJson.evidenceId` |
| F12 | Evidence holds page, pageSize, boxes, quote, section, sha256; Word/Excel/CSV: locator + quote | U2, U3 | Done |
| F13 | The UI reads the evidence by id | O3 | Done: `GET /dps/v1/covenant-evidence/{id}` (DPS API) |
| F14 | "Please check" flag and reasons for the reviewer; every covenant is reviewed by a person anyway | B2, U4, Rec 3 08:14 | Done (`needsCheck` in snapshotJson; reasons in the evidence row) |
| F15 | Amendments: extract the changes (operation, old/new value, effective date, waived period, page, sentence) | A1, B3, Rec 3 09:34 | Done: widened op regexes + `detect_with_llm` fallback (`A-01`), safe `effective_date()` + `EFFECTIVE_DATE_FROM_SIGNATURES` (`A-02`), 0-op letters flagged `AMENDMENT_OPS_NOT_READ` (never `conformed_copy`), `1.3x` parallel redline OCR (`P-03`), targeted section subsetting (`P-04`) |
| F16 | Monitoring figures to a separate endpoint | A2 | Done against `staging-values`; certificates extract ratio inputs + `CERT_AMOUNT_NOT_EXTRACTED` (`A-06`), narrative financial fallback recovers results announcements (`A-05`), stable index-free figure `dpsKey` (`A-11`) |
| F17 | Nothing found: `COMPLETED` with "No covenants found", no callback | B17, Rec 3 21:27 | Done |
| F18 | No partial result: file-level failure is `ERROR` with a reason; password-protected or unreadable: ask for a new file | A6, Wakad 2 02:31 | Done; a single unreadable page stays `COMPLETED` with "please check" until O7 is answered |
| F19 | Progress text in `error_message` while `IN_PROGRESS` (10/20/40/70/90 %) | Rec 3 03:04 | Done |
| F20 | Retry a CTS failure 3 times with back-off 10, 20, 40 s, then `ERROR` with a message; configurable | B15, Rec 3 01:06 | Done (`DPS_RETRY_DELAYS_S`) |
| F21 | Heartbeat: `updated_at` every 30 s; a job untouched for 5 minutes is taken over | C3 | Done |
| F22 | Login with `POST /api/v1/auth/login`; renew before the token expires | D7, API mail | Done (log in again; no refresh endpoint yet, O2) |
| F23 | Reason for every `ERROR` in `error_message` | D6, API mail | Done |
| F24 | Validate each extracted covenant with the CTS formula-validation API; on failure the user fixes it by hand | B4, Rec 3 11:30 | **Waiting for the API spec (O1)** |

## 4. Non-functional requirements

| # | Requirement | DPS V4 (`4.0.0`) |
|---|---|---|
| N1 | Every timing and limit configurable (retry delays, batch size, token margin, heartbeat) | Settings in [cts-integration.md](integration/cts-integration.md#settings) |
| N2 | No secret in git, logs or traces (CTS password, database URL, Azure key) | `.dps\` is git-ignored; the login body is never traced |
| N3 | Traceable: one trace per CTS job with every stage, pack and model call, tokens and cost | Arize Phoenix ([tracing.md](operations/tracing.md)) | Arize Phoenix optional + persistent per-job `cov_dps_job.metrics_json["usage"]` (`O-01`) |
| N4 | Safe with several workers | Fenced updates on `updated_at` |
| N5 | A retry never sends a different covenant set | Cached set and evidence ids per job |
| N6 | Runs on the DPS laptop now; container later | `scripts/start.ps1`; deployment decided when a client comes (R9) |
| N7 | Concurrent dual-lane jobs (`SINGLE` prioritized over `BULK` bursts); parallel LLM packs within jobs | Configurable via `DPS_JOB_SLOTS`, `DPS_SINGLE_RESERVED_SLOTS` |

## 5. DPS database (DPS's own unified store, not CTS)

Tables live in `DPS_DB_DSN` (PostgreSQL 15+ or SQLite WAL `<DPS_WORK_DIR>\dps.db`) via `repo.py` and `migrations/*.sql`:

| Table | Holds |
|---|---|
| `cov_dps_job` | Unified CTS ledger, lease fence, workflow status (`QUEUED`/`PARSING`/`EXTRACTING`/`VERIFYING`/`DELIVERING`/`COMPLETED`/`ERROR`/`CANCELLED`) |
| `cov_dps_fact` | Every extracted finding with tier provenance (`MINI_T1`, `FRONTIER_T2`, `DET_FAST`), guard state, and reasons |
| `cov_dps_evidence` | One row per covenant sent to CTS (`id` = `snapshotJson.evidenceId`, `detail_json` = `:8765` View JSON `ev.v3`) |
| `dps_retry`, `dps_rate_bucket`, `dps_auth_token`, `dps_cascade_calibration`, `okf_deal_graph` | Transactional callback outbox, cluster LLM rate bucket, encrypted CTS JWT lock, Wave-2 BARGAIN calibration, and Wave-2 OKF deal graph |

## 6. Open points (do not block the integration build)

| # | Question | DPS default until answered |
|---|---|---|
| O1 | Validate API spec | Not called; CTS can validate on save |
| O2 | Service account and refresh endpoint | Logs in with the account in `.dps\cts.env`; logs in again before expiry |
| O3 | UI reads evidence via the DPS API or the DPS database | DPS API endpoint |
| O4 | Progress text format | `Processing: N% (step)` |
| O5 | Exact `type_of_job` values | Any case; `ASSESSMENT` = monitoring |
| O6 | Allowed file types | PDF, DOCX, XLSX, CSV; others `ERROR` with a reason |
| O7 | One unreadable page | `COMPLETED` + "please check" |
| O8 | Monitoring endpoint spec | Proposed `staging-values`; job completes and says so if missing |
| O9 | Batch of 50 confirmed | 50 |
| O10 | Parallel jobs | Dual-lane concurrent slots (`DPS_JOB_SLOTS=4`, `DPS_SINGLE_RESERVED_SLOTS=2` atomic reservation) + parallel LLM packs inside each job |
| O11 | No covenants: what the UI shows | DPS only writes the message |

## 7. Acceptance

1. `ruff check src tests tools`, `pytest --ignore=tests/performance --ignore=tests/eval`, and `python tests/mutation/run_mutation_gate.py` pass (include live Postgres `DPS_TEST_PG_DSN` in CI/staging).
2. `.\scripts\start.ps1 -Mode demo -Doc onb-aed440m,onb-natwest-docx,cert-vital-energi -Trace`: every job `COMPLETED`; each covenant has an `evidenceId` with page/quote (boxes and pageSize for PDFs); no callback carries `covenantId`, `onboardingStatus`, `thresholdSource`, or `cronExpression`.
3. Against real CTS: `.\scripts\start.ps1 -Mode check` exits `0`, then live upload reaches `COMPLETED` cleanly.
