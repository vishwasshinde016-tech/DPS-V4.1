# CTS Application — Remaining Open Bugs & Conflicts for CTS Developer

**Inspected CTS Build:** `C:\Users\vishw\OneDrive\Desktop\Covanent\CTS APP\corp-fulkrum-cwca-service`  
**Reference Notes:** [MEETING-2026-12-10-decisions-and-open-points.md](file:///C:/Users/vishw/OneDrive/Desktop/Covanent/CTS%20APP/dps-v4/docs/last-discussion/MEETING-2026-12-10-decisions-and-open-points.md), [cts-integration.md](file:///C:/Users/vishw/OneDrive/Desktop/Covanent/CTS%20APP/dps-v4/docs/cts-integration.md)  
**How This Was Tested:** Static audit + MariaDB 11.4 startup + live end-to-end integration test (`ONBOARDING`, `AMENDMENT`, `MONITORING`, upload, auth, and `dps-tools` endpoints) inside `CTS APP`.

---

## Executive Summary (26 Action Items for CTS Team)

> **Updated 13 Dec 2026.** Every point was re-checked against the decisions in
> `dps-v4\docs\last-discussion\MEETING-2026-12-10-decisions-and-open-points.md`, and each point quotes the
> **meeting rule** it is based on. All 26 points use one layout: Owner, Meeting rule, Simple Example, Why Fix It, Technical
> Location (proof), What the developer must do, How to check. Points 1–8 are from the first review (rewritten); points 9–23 come from the gap audit;
> points 24–26 were added on 13 Dec so that **every CTS task named in `DPS-BUGS-AND-GAPS.md` and
> `ARCHITECT-DECISIONS-NEEDED.md` is also listed here** (see "Alignment" below).
>
> **Owner decisions of 13 Dec reflected here:** DPS sends its own metric codes and does **not** call the formula-check API
> (`B4`, `O1` closed); `classification` is always `EXTERNAL`; progress text uses short step words; DPS has database access
> to `cov_document_job` only; DPS extracts only what the document says (no access to covenants already in CTS).

**Priority order for the CTS developer:**

| When | Points |
|---|---|
| Before connecting DPS in any shared environment | 9, 10, 11, 12 (security) |
| Before the first real review | 1, 2, 3, 4, 5, 13, 15, 16, 18, 25 |
| Before go-live | the rest (6, 7, 8, 14, 17, 19–24, 26) |

**Alignment with the DPS and Architect files (13 Dec).** Where those files need CTS work, it is listed here:

| Source | What CTS must do | CTS point |
|---|---|---|
| DPS point 1a (`O4`) | Show `error_message` exactly as received (`0% - Claimed` … `90% - Saving`) | 3, 5 |
| DPS point 1b (`O5`) | Write `type_of_job` as `ONBOARDING` / `AMENDMENT` / `MONITORING` | 20 |
| DPS point 1c (`O11`) | "No covenants / figures found" screen | 24 |
| DPS point 2 (step-down) | Re-upload updates the same row (id from `dpsKey`) | 4 |
| DPS point 3 (partial result) | Remove a failed job's rows | 25 (needs 13) |
| DPS point 4 (refresh) | Refresh token only on `/auth/refresh` | 10, 7 |
| DPS point 5 (`dpsKey`) | Build `covenantId` from `cpId + dpsKey` | 4 |
| DPS point 6 (file fingerprint) | `doc_sha256` in the job row, `doc_id` foreign key | 16, 5 |
| DPS point 7 (batches of 50) | Refuse calls over 50 | 23 |
| DPS point 8 (amendments) | Amendment review; old value from CTS; Type 2 apply | 26, 6 |
| DPS point 9 (View highlight) | View proxy to DPS | 15 |
| DPS delivery notes | Upload folder = DPS allowed input folder; no hard-coded paths | 8 (item g) |
| Architect point 1 (file types) | Restrict upload types after the decision | 5 |
| Architect point 2 (unreadable page) | Show DPS's message with the unread pages; password check at upload | 3, 19 |
| Architect point 3 (figures) | `404` now; figures via proxy now; figures API + table later | 2, 15, 17 |

**API register (13 Dec): every address used in these files, whether it was agreed, whether it is built, and which option is best.**
Only the **Agreed** rows come from the CTS developer's mail of 10 Dec and the meeting of 9–10 Dec. Every **OLD** or
**PROPOSED** address in this file, the DPS file or the Architect file must be **confirmed with the CTS developer and the
Architect** before anyone builds or changes it. "Built" was checked in the code copies in `CTS APP` (CTS code as of 8 Dec).

| Status | Address | Who calls it | Built in CTS? | Built in DPS? | Source / note | Recommended, and why |
|---|---|---|---|---|---|---|
| **Agreed** | `POST /api/v1/auth/login` | DPS → CTS | **Yes** | **Yes** (DPS logs in) | Mail 10 Dec; meeting `D7 / C1` | **Keep.** Agreed and working. |
| **Agreed** | `POST /api/v1/document-jobs/{jobId}/intermediate-covenants` | DPS → CTS | **Yes** (8 Dec, not yet committed) | **Yes** (DPS sends covenants) | Mail 10 Dec; meeting `D2`, `B13` | **Keep.** Agreed and working; fix its rules (Points 1, 2, 4, 18, 23). |
| **Agreed** | Table `cov_document_job`: CTS inserts `PENDING` at upload | CTS (database) | Table **yes**; insert at upload **NO** (Point 5) | DPS picks up `PENDING`: **yes** | Meeting `D1 / A2` | **Keep; add the insert at upload.** It is the agreed hand-over; only the insert is missing. |
| **Agreed** | Column `cov_document_job.error_message` (status text) | DPS writes | **NO** in our copy (the mail says it was created; ask for the latest code, Point 3) | **Yes** (DPS writes it when the column exists) | Mail 10 Dec; meeting `D6 / A3`, `O4` | **Keep.** Agreed; confirm the migration is in the latest code. |
| **Agreed** | `GET /dps/v1/covenant-evidence/{evidenceId}` (DPS View API, `:8765`) | CTS screen → DPS | Screen call **NO** (Point 15) | **Yes** (`service/api.py` line `542`) | Meeting `D4 / U1 / O3` | **Keep; call it through the gateway** (`/api/v1/dps/**`), never from the browser directly: the DPS token must stay on the server. |
| Exists, not in the mail | `POST /api/v1/auth/refresh` | DPS → CTS (optional) | **Yes** (`AuthController.java` line `38`) | **NO** (DPS logs in again instead, DPS point 4) | Meeting `O2` | **Best: use it** (standard token practice: the password is not re-sent every 15 minutes). Optional; login again also works. |
| Exists, not in the mail | `POST /api/v1/dps-tools/lookups` | CTS screen only (not DPS) | **Yes** | Not used | CTS code | **Keep for the CTS screen** (master suggestions, Point 14). DPS does not need it. |
| **OLD** | `POST /api/v1/credit-proposals/{cpId}/document-upload` | CTS screen → CTS | **Yes**, but built 30 Nov for the old DPS: it saves the file, then calls the old DPS on `:9400` and fails (`500`) | — | Not from the meeting. The meeting only decided that **uploading must create the `PENDING` job row**; it did not name an address. CTS may change this API or use a new one | **Best: reuse this address and change only its last step** (save file → insert `PENDING` job row → return `jobId`). Why: the upload button already calls it, it already saves the file and SHA-256, so it is the smallest change. A new address also works if the CTS developer prefers it; the meeting only requires that upload creates the job row. |
| **OLD** | `POST /dps/v1/jobs` on `:9400` | CTS → old DPS | **Yes** (`DpsClient.java`), points at a switched-off service | DPS V4 still has it (`service/api.py` line `169`) but CTS calls the wrong port | Old direct route; to be removed (Point 5) | **Remove.** Replaced by the agreed job table; keeping two routes causes confusion and double processing. |
| **PROPOSED** | `GET /api/v1/document-jobs/{jobId}` (job status for the screen) | CTS screen → CTS | **NO** | — | This file, Point 5 | **Best: build it** (standard for background jobs: the screen asks for the status every few seconds). Without it the user cannot see progress or errors. |
| **PROPOSED** | `GET /api/v1/document-jobs/{jobId}/intermediate-covenants` (review list) | CTS screen → CTS | **NO** | — | This file, Points 13 and 22 | **Best: build it.** The review screen needs to read one job's rows; today nothing can read the table. |
| **PROPOSED** | `POST /api/v1/document-jobs/{jobId}/staging-values` (figures) | DPS → CTS | **NO** | **Yes** (DPS already tries it; off with `CTS_PROPOSED_APIS=0`) | DPS proposal, open point `O8`, Architect point 3 | **Best: build it after the Architect confirms the spec** (one API per kind of data, same pattern as covenants). Meanwhile use the interim read below. Never push figures through the covenant API. |
| **PROPOSED** | `/api/v1/dps/**` (gateway route to the DPS View API) | CTS screen → CTS gateway → DPS | **NO** | — (DPS side exists: View API) | This file, Point 15 | **Best: build it.** Standard server-side proxy: the browser never holds the DPS token and the user's CP access is checked. |
| **PROPOSED** | `GET /dps/v1/jobs/{jobId}/figures` (interim figures read) | CTS screen → DPS | — | **NO** | Architect point 3 | **Best as a stop-gap only** until the figures API exists; DPS builds it (small). |

**How to read this file (for anyone, no coding knowledge needed):**

| Word | Meaning |
|---|---|
| API / endpoint | An address on the CTS server that another program calls, for example `POST /api/v1/document-jobs/{jobId}/intermediate-covenants` (DPS sends covenants there). |
| Callback | The API that DPS calls to hand its results back to CTS. |
| Migration | A numbered database script (`V16__….sql`) that creates or changes tables. |
| HTTP code | The short answer of an API: `200` OK, `400` bad data, `401` not logged in, `403` not allowed, `404` not found, `409` conflict, `500` server crash. |
| Job row | One line in `cov_document_job`: one uploaded document waiting for, or processed by, DPS. |
| Intermediate table | `cov_applied_covenant_intermediate`: where DPS's covenants wait for a person's review before they become live. |
| `needsCheck` | A flag DPS puts on a row that a person should look at first, with the reason. |

Every point below has: **Owner**, **Meeting rule**, **Simple Example**, **Standard practice** (how this is normally done),
**Type of change** (API, database, screen, settings), **Why Fix It**, **What goes wrong if it is not fixed** (a table of real situations), **Technical Location (proof)**, **What the developer must do (step by step)** with code or screen examples, and **How to check it is done**.

In this file, `CS` means `corp-fulkrum-cwca-service/covenant-service/src/main/java/com/crisil/covenant/`.

| # | Problem (simple words) | Owner | How to fix (short; details in the point below) |
|---|---|---|---|
| 1 | **Missing dates rejected (`D3 / B11`, blocker):** a covenant with no printed date makes CTS reject the whole batch with `400`. | CTS Dev | Remove `@NotNull` from `startDate`, `effectiveDate` and `maturityDate` in `UpsertIntermediateCovenantsRequest.java` (lines 27, 35, 36), and make those 3 columns `nullable = true` in `AppliedCovenantIntermediate.java` and the SQL. |
| 2 | **Errors become `500` (`B15`, blocker):** "not found" and "endpoint not built" come back as `500`, so DPS retries and fails certificate jobs. | CTS Dev | In `GlobalExceptionHandler.java`, add handlers that return the real code: `ResponseStatusException` → its own status, `NoResourceFoundException` → `404`, `HttpRequestMethodNotSupportedException` → `405`. |
| 3 | **`error_message` column missing (`D6 / A3`):** progress and error text from DPS cannot be stored. | CTS Dev | Add `error_message VARCHAR(255)` (DPS writes at most 240 characters) to `V16__cov_document_job.sql` and map it in `DocumentJob.java`. |
| 4 | **Re-upload creates duplicates (`D2 / C4`):** CTS hashes the whole row, which changes every upload. | CTS Dev + DPS | CTS: build `covenantId` from `cpId + dpsKey` only. DPS: make `dpsKey` stable (DPS file point 5). Both are needed. |
| 5 | **Upload not wired to DPS (`D1 / A2 / O6`):** upload still calls the dead `:9400`, never creates a `PENDING` job, and accepts file types DPS rejects. | CTS Dev + UI | Upload creates a `cov_document_job` row (`PENDING`, with `doc_sha256`) instead of calling `:9400`. File types per Architect point 1. Status polling, review list, agreed `O4/O5/O11` values (points 13, 15, 20, 21, 24). |
| 6 | **No Type-2 history (`B18`), and one master per CP only:** amended covenants are skipped, and a min plus max of one metric cannot both exist. | CTS Dev | On publish, deactivate the old active row and insert a new one. Replace `UNIQUE (cp_id, covenant_master_id)` with a unique index on active rows that includes direction and facility. |
| 7 | **DPS uses `superadmin` (`O2`):** a leaked DPS password would open the whole app. Works today; not a blocker; standard way for go-live. | CTS Dev + DBA | Create `dps-service` with only `DPS_CALLBACK` on `/api/v1/document-jobs/**` (works after point 9); MySQL user with `SELECT, UPDATE` on `cov_document_job` only. Refresh endpoint already exists. |
| 8 | **Fresh install and build fail:** SQL migrations, test compile and hard-coded paths. | CTS Dev | Align the SQL with the entities and MySQL syntax, fix `GlobalExceptionHandlerTest.java`, replace hard-coded URLs and paths with `${ENV}` values, and bind the Spring Boot `repackage` goal. |
| 9 | **Gateway never checks permissions (`D7 / O2`, security):** any logged-in user can post DPS callbacks. | CTS Dev | In `JwtValidationFilter.java`, read the `permissions` claim; require `DPS_CALLBACK` for `/api/v1/document-jobs/**` (else `403`) and normal user permissions elsewhere. |
| 10 | **Refresh token works as an access token (security):** a 7-day key opens all APIs. | CTS Dev | In `JwtValidationFilter.java`, reject any token whose claim `tokenType = "refresh"` (`401`), or sign refresh tokens with a different secret. |
| 11 | **`:9310` open without login, and the audit name can be faked (security).** | CTS Dev | Set `server.address: 127.0.0.1` (or a private IP) for covenant-service. In the gateway, delete any incoming `X-User` and set it from the token's `sub`. |
| 12 | **Default JWT secret in config (security).** | CTS Dev | Use `${SECURITY_JWT_SECRET}` with no default in both `application.yml` files, and stop startup if the secret is missing or shorter than 32 characters. |
| 13 | **Intermediate rows not linked to their job or evidence, and no read API (`D4 / B2`).** | CTS Dev | Add `job_id`, `doc_id` and `evidence_id` columns (filled in the callback), an index on `(cp_id, job_id)`, and `GET /api/v1/document-jobs/{jobId}/intermediate-covenants`. |
| 14 | **A DPS row cannot be published (`D3 / B4 / B10`):** 4 rules block it (master id, past date, empty cron, formula names). | Architect → CTS Dev | Reviewer picks the master (screen may suggest via CTS lookups). Two dates (document date, monitoring start). Reviewer enters the cron for CUSTOM rows (`B10`). CTS's own formula check at Publish; reviewer maps failures by hand (`B4`; DPS does not check formulas). |
| 15 | **View button cannot call DPS from the browser (`U1 / O3`).** | CTS Dev + UI | Add a gateway route `/api/v1/dps/**` → `:8765` that adds the DPS token on the server side and checks the user's access to the `cpId`. |
| 16 | **Job row has no file fingerprint, and `doc_id` meaning not agreed (`A5 / D1`):** with one-table access DPS cannot verify the file, so a replaced file is processed unchecked. | CTS Dev + DPS | Add `cov_document_job.doc_sha256 CHAR(64) NOT NULL`, copy it from `cov_document_upload.sha256` when creating the job; agree `doc_id = cov_document_upload.id` with a foreign key. |
| 17 | **Certificate figures have no place in CTS (`A2 / O8`):** no endpoint, `cov_staging_value` does not fit, and certificate jobs end `ERROR`. | Architect → CTS Dev | Now: answer `404` (point 2) and show figures from DPS through the proxy (point 15). Final: build `POST …/staging-values` + table `cov_dps_staging_value` to the spec in Architect point 3 (50 per call, upsert by key). |
| 18 | **Callback writes into finished jobs (`A9`).** | CTS Dev | In `IntermediateCovenantService.upsert()`, return `409` unless the job status is `IN_PROGRESS`. |
| 19 | **No password check at upload (`A6`).** | CTS Dev | For PDFs, try `Loader.loadPDF(bytes)` (PDFBox). On `InvalidPasswordException`, return `400` "password-protected PDF; upload an unlocked copy". |
| 20 | **Only onboarding uploads possible (`A7 / O5`).** | UI + CTS Dev | Add a job-type choice (Onboarding, Amendment, Monitoring), and make certificate uploads on the monitoring screen create a `MONITORING` job. |
| 21 | **Double-upload lock is only a spinner (`C4 / C33`).** | UI + CTS Dev | Backend: return `409` when the same CP and SHA-256 already has a `PENDING` or `IN_PROGRESS` job. UI: disable upload until the latest job is finished. |
| 22 | **No screen for missing dates, "please check" reasons or formula failures (`D3 / B2 / B4`).** | UI | On the review grid: highlight `needsCheck` rows, show `checkReasons` (via point 15), require empty dates before Publish, show CTS's own formula-check result at Publish. |
| 23 | **CTS does not enforce the 50-items limit (`B13 / B16`):** a call with any number of items is accepted. | CTS Dev | Add `@Size(max = 50)` on `items` (and on the figures endpoint when built), answer `400` "at most 50 items per call"; DPS keeps splitting (DPS point 7). |
| 24 | **No screen for "No covenants found" / "No figures found" (`O11 / B17`).** | UI | Show DPS's message as written, highlight the existing "Add from library" / "Add custom covenant" buttons, add re-upload; for monitoring, manual entry + re-upload. |
| 25 | **Rows from a failed job stay in CTS (`A6`):** batch 1 saved, batch 2 refused → job `ERROR`, but batch-1 rows remain. | CTS Dev | With `job_id` (point 13), delete or hide a job's intermediate rows when it becomes `ERROR`; review shows only `COMPLETED` jobs. DPS pre-checks batches (DPS point 3). |
| 26 | **No review screen for amendment changes (`B3 / A1`, `B18`):** DPS sends UPDATE/DELETE/WAIVE/ADD with section, old, new, dates; nothing in CTS shows or applies them. | UI + CTS Dev | Show each change; take the old value from CTS's current covenant (DPS extracts only); apply on approval via Type 2 (point 6); agree the `waivedPeriod` format. |

---

## CTS Point 1 — Callback Rejects Covenants That Have No Printed Date (`D3 / B11` — Blocker, Proved Live)

- **Owner:** CTS Developer
- **Meeting rule (`D3 / B11`):** *"Dates: not mandatory in the API. DPS sends only the dates the document states. The UI makes the user confirm them."*
- **Simple Example:**
  A loan PDF says *"The Borrower shall maintain Interest Cover of at least 2.50x"*, with no date printed next to it. As
  agreed in the meeting (`D3 / B11`), DPS sends that covenant with `startDate`, `effectiveDate` and `maturityDate` empty
  (`null`), so the banker can fill them in on screen. CTS treats these three dates as compulsory. So instead of saving
  the row, CTS answers **`HTTP 400 VALIDATION_ERROR`** and throws away the **whole batch** (up to 50 covenants), not just
  that one row.
- **Proved live in `CTS APP`:**
  - A real onboarding (`lk_wb_loan_9085_covid.pdf`, 59 covenants) and a real amendment (`us_select_comfort_waiver_2009a.pdf`, 12 covenants) both failed.
  - The error was: `{"code":"VALIDATION_ERROR","details":[{"field":"items[9].effectiveDate","message":"must not be null"},{"field":"items[1].maturityDate","message":"must not be null"}]}`
- **Standard practice:** An API accepts empty values for anything that is optional in the business rule, and asks a person to fill them on screen. It never refuses a whole batch because of one empty optional field.
- **Type of change:** API rule change + database change (3 columns allow empty).
- **Why Fix It:** almost every real agreement leaves at least one date unstated on some covenant. Until this is fixed,
  real onboarding and amendment results cannot be saved in CTS at all.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | A loan has one covenant with no printed date | CTS refuses the **whole batch of up to 50** covenants with `400` |
  | Real onboarding of `lk_wb_loan_9085_covid.pdf` (59 covenants) | Nothing is saved; the job ends `ERROR` |
  | DPS invents a date to get past the rule | Breaks the meeting rule `D3` ("never invent a date") and the wrong date is monitored |

- **Technical Location (proof):**
  - `CS/dto/UpsertIntermediateCovenantsRequest.java` lines `27`, `35`, `36`: `@NotNull` on `startDate`, `effectiveDate`, `maturityDate`.
  - `CS/entity/AppliedCovenantIntermediate.java` lines `44`, `68`, `71`: `nullable = false` on the same 3 columns.
- **What the developer must do (step by step):**
  1. **Request class** `CS/dto/UpsertIntermediateCovenantsRequest.java`: remove `@NotNull` from the three date fields.
     ```java
     // before
     @NotNull LocalDate startDate,
     @NotNull Instant effectiveDate,
     @NotNull Instant maturityDate
     // after
     LocalDate startDate,
     Instant effectiveDate,
     Instant maturityDate
     ```
  2. **Entity** `CS/entity/AppliedCovenantIntermediate.java`: on the same three fields change `nullable = false` to `nullable = true`.
  3. **Database:** in the script that creates `cov_applied_covenant_intermediate` (Point 8, item a) declare the three columns as `NULL`:
     ```sql
     start_date      DATE        NULL,
     effective_date  DATETIME(6) NULL,
     maturity_date   DATETIME(6) NULL,
     ```
  4. **Screen:** a row with an empty date is shown with the date field empty and marked "please fill" (Point 22). Publish stays blocked until the user fills it.
- **How to check it is done:**
  - Send one covenant with `"startDate": null, "effectiveDate": null, "maturityDate": null` to `POST /api/v1/document-jobs/{jobId}/intermediate-covenants` → answer `200` with `createdCount = 1`, and the row is in the table with empty dates.
  - Re-run the real onboarding `lk_wb_loan_9085_covid.pdf` → all 59 covenants are saved (today: `400`).

---

## CTS Point 2 — Every Error Comes Back as `500`, Even "Not Found" (`B15` — Blocker, Proved Live)

- **Owner:** CTS Developer
- **Meeting rule (`B15`):** *"Success = HTTP 200. Errors must carry the right code (400, 404, 422). Hitendra takes care of it."*
- **Simple Example:**
  CTS has one central "error catcher" (`GlobalExceptionHandler`). Whatever goes wrong, it answers **`500 – server
  crashed`**, even when the real answer is *"not found" (404)* or *"this address does not exist yet" (404)*. Three
  real effects:
  1. **DPS start-up check fails:** `.\start-dps.ps1 -Mode check` asks CTS about a made-up job id and expects `404`. CTS answers `500`, so the check reports failure.
  2. **Every compliance certificate job fails:** DPS sends certificate figures to `/staging-values`, which CTS has not built yet (`O8`). The correct answer is `404`, and DPS would then simply skip it. CTS answers `500`, so DPS thinks CTS is down, retries after 10, 20 and 40 seconds, and finally marks the job `ERROR` (where figures should go: Point 17 and `ARCHITECT-DECISIONS-NEEDED.md` point 3).
  3. **Upload errors are hidden:** when the old `:9400` service is off, its `503` is reported as `500 INTERNAL_ERROR`.
- **Standard practice:** Every API answers with the true HTTP code: `400` bad data, `404` not found, `405` wrong method, `409` conflict, `500` only for a real crash. Callers decide whether to retry from this code.
- **Type of change:** Code change in one class (`GlobalExceptionHandler`).
- **Why Fix It:**
  - The meeting agreed (`B15`) that errors carry their true code (400, 404, 422).
  - DPS only retries real outages (5xx). A wrong `500` makes it retry things that can never succeed, and it fails good jobs.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | DPS asks for a job that does not exist | CTS says `500` ("crashed"); DPS thinks CTS is down and retries for nothing |
  | Every compliance certificate | Ends `ERROR` after 3 retries, although it was read correctly |
  | A real outage happens | It looks the same as a simple mistake, so nobody can tell them apart in the logs |

- **Technical Location (proof):**
  - `CS/exception/GlobalExceptionHandler.java` lines `76–85`: the catch-all `@ExceptionHandler(Exception.class)` always returns `500`.
  - `CS/service/IntermediateCovenantService.java` lines `33` and `36` throw `ResponseStatusException` (404 and 400), and the catch-all turns them into `500`.
- **What the developer must do (step by step):** in `CS/exception/GlobalExceptionHandler.java`, add three small
  handlers **above** the catch-all `handleUnexpected` (lines `76–85`). Keep the catch-all for real crashes only.
  ```java
  @ExceptionHandler(ResponseStatusException.class)
  public ResponseEntity<ErrorResponse> handleStatus(ResponseStatusException ex) {
      HttpStatus status = HttpStatus.valueOf(ex.getStatusCode().value());
      return ResponseEntity.status(status)
              .body(ErrorResponse.of(status.name(), ex.getReason() == null ? status.getReasonPhrase() : ex.getReason()));
  }

  @ExceptionHandler(NoResourceFoundException.class)          // address does not exist
  public ResponseEntity<ErrorResponse> handleNoResource(NoResourceFoundException ex) {
      return ResponseEntity.status(HttpStatus.NOT_FOUND).body(ErrorResponse.of("NOT_FOUND", "No such endpoint"));
  }

  @ExceptionHandler(HttpRequestMethodNotSupportedException.class)   // e.g. GET on a POST-only address
  public ResponseEntity<ErrorResponse> handleMethod(HttpRequestMethodNotSupportedException ex) {
      return ResponseEntity.status(HttpStatus.METHOD_NOT_ALLOWED).body(ErrorResponse.of("METHOD_NOT_ALLOWED", ex.getMessage()));
  }
  ```
- **How to check it is done:**

  | Call | Answer today | Answer after the fix |
  |---|---|---|
  | `POST /api/v1/document-jobs/does-not-exist/intermediate-covenants` | `500` | **`404`** "Document job not found" |
  | `POST /api/v1/document-jobs/{jobId}/staging-values` **[PROPOSED API: built in CTS: NO; built in DPS: yes (DPS already sends it); confirm with CTS developer and Architect]** (not built yet) | `500` | **`404`** "No such endpoint" |
  | Callback with a `cpId` that is not the job's CP | `500` | **`400`** "cpId does not match the document job" |
  | A real crash (database down) | `500` | `500` (unchanged) |

  Also: `.\start-dps.ps1 -Mode check` passes, and a compliance-certificate job ends `COMPLETED` instead of `ERROR`.

---

## CTS Point 3 — The `error_message` Column Is Missing (`D6 / A3 / C8 / B17`)

- **Owner:** CTS Developer
- **Meeting rule (`D6 / A3 / C8`, progress decision):** *"`error_message` column now exists in `cov_document_job`."* (CTS developer's API mail, 10 Dec). DPS writes progress into it while `IN_PROGRESS`. **Difference found:** the mail says the column exists, but the CTS code and migrations in this build do not have it.
- **Simple Example:**
  While DPS reads a 150-page PDF, it writes progress into `cov_document_job.error_message`, for example
  *"40% - Extracting"* (short step words decided 13 Dec: `0% - Claimed`, `10% - Started`, `20% - Reading`, `40% - Extracting`, `70% - Checking`, `90% - Saving`). At the end it writes the outcome, for example *"No covenants found in this
  document"* or *"The file is password-protected; please upload an unlocked copy"*. On a fresh CTS database this
  column does not exist, so DPS silently skips it and the user never sees progress or the reason a job failed.
- **Standard practice:** Every background job stores a human-readable status text next to its status, so the screen can show progress and the reason for a failure.
- **Type of change:** Database change (one new column) + small code change.
- **Why Fix It:** the meetings agreed (`D6`, the progress-text decision) that users see progress and a clear reason
  for every error.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | DPS is reading a 150-page PDF | The user sees no progress and thinks the app is frozen |
  | A job fails (for example password-protected file) | The user never sees the reason, only "ERROR" |
  | Support gets a complaint | No message is stored, so nobody can tell what happened |

- **Technical Location (proof):**
  - `CS/../resources/db/migration/V16__cov_document_job.sql` lines `1–18`: no `error_message` column.
  - `CS/entity/DocumentJob.java` lines `12–42`: no field for it.
- **What the developer must do (step by step):**
  1. **New migration** (next free number, for example `V18__cov_document_job_error_message.sql`):
     ```sql
     ALTER TABLE cov_document_job ADD COLUMN error_message VARCHAR(255) NULL;
     ```
  2. **Entity** `CS/entity/DocumentJob.java`: add the field with getter and setter.
     ```java
     @Column(name = "error_message", length = 255)
     private String errorMessage;
     ```
  3. **Status read API** (Point 5, step 3) returns it as `"message"`. The screen shows it **exactly as written**; no parsing needed.
- **What the user will see (example for one job):**

  | `status` | `error_message` written by DPS | Screen shows |
  |---|---|---|
  | `PENDING` | (empty) | "Waiting" |
  | `IN_PROGRESS` | `40% - Extracting` | "40% - Extracting" |
  | `COMPLETED` | `Extracted 42 covenants (5 flagged)` | that text |
  | `ERROR` | `The file is password-protected; please upload an unlocked copy` | that text, in red |
- **How to check it is done:** start CTS on an empty database → the column exists; run one DPS job → the column fills with `0% - Claimed` … and then the final text.

---

## CTS Point 4 — Uploading the Same Document Again Creates Duplicate Covenants (`D2 / A1 / C4`)

- **Owner:** CTS Developer + DPS Team (both changes needed)
- **Meeting rule (`D2 / A1`, `C4 / C33`):** *"DPS does not send covenantId. Covenant Service generates it during save."* and *"The same document may be uploaded again after the job is completed."*
- **Simple Example:**
  - A banker uploads `Loan.pdf` (job 101). DPS sends each covenant with a small `snapshotJson` that contains an `evidenceId`, for example `"aaa…"`.
  - Next week the banker uploads the same `Loan.pdf` again (job 102). The same covenants now carry new evidence ids (`"bbb…"`).
  - CTS makes its covenant id from a hash of the **whole row, including `snapshotJson`**. Because `snapshotJson` changed, the id changes too, so CTS inserts **new rows** instead of updating the old ones.
  - The reviewer now sees every covenant twice.
- **Standard practice:** A record coming from another system is identified by that system's stable key (here `dpsKey`), never by a hash of all its fields. Sending the same record again updates it ("idempotent upsert").
- **Type of change:** Code change in one method (`resolveCovenantId`).
- **Why Fix It:** the meeting allowed re-uploading a document after its job finishes (`C4/C33`). A re-upload must
  *update* (`updatedCount`), not duplicate.
  - **No conflict with `B18`:** `B18` ("never overwrite, Type 2") is about the **main** table `cov_applied_covenant`.
    This point is about the **intermediate** table, which CTS itself designed as an upsert ("Upsert key: cp_id +
    covenant_id", `CS/controller/DocumentJobController.java` line `29`).
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | The same `Loan.pdf` is uploaded again next week | Every covenant appears **twice** in the review list |
  | The reviewer approves both copies | CTS monitors the same rule twice and sends double alerts |
  | A step-down limit changes and the file is re-uploaded | A new row is added instead of the old one being updated |

- **Technical Location (proof):**
  - `CS/service/IntermediateCovenantService.java` lines `83–100` (`resolveCovenantId`): the id is a hash of `cpId`, frequency, cron, all four dates, `conditionExpression`, `conditionType`, `classification` **and** `snapshotJson`.
- **What the developer must do (step by step):** replace the body of `resolveCovenantId` in
  `CS/service/IntermediateCovenantService.java` (lines `83–100`) so that the id comes **only** from `cpId` + `dpsKey`.
  ```java
  static String resolveCovenantId(String cpId, UpsertIntermediateCovenantsRequest.Item item) {
      if (item.covenantId() != null && !item.covenantId().isBlank()) {
          return item.covenantId().trim();
      }
      String dpsKey = readDpsKey(item.snapshotJson());          // {"source":"DPS","evidenceId":"…","dpsKey":"5d00…"}
      if (dpsKey != null) {
          return UUID.nameUUIDFromBytes((cpId + "|" + dpsKey).getBytes(StandardCharsets.UTF_8)).toString();
      }
      return contentHash(cpId, item);                            // old behaviour, only when dpsKey is missing
  }
  // readDpsKey: parse snapshotJson with the existing Jackson ObjectMapper and return the "dpsKey" text, or null.
  ```
- **Example:**

  | Upload | `dpsKey` in `snapshotJson` | `evidenceId` | Covenant id today | Covenant id after the fix |
  |---|---|---|---|---|
  | Job 101, `Loan.pdf` | `5d00…` | `aaa…` | `id-1` | `id-X` |
  | Job 102, same `Loan.pdf` | `5d00…` | `bbb…` | `id-2` (**new row, duplicate**) | `id-X` (**same row, updated**) |

- **Must land together with DPS:** DPS makes `dpsKey` stable (`DPS-BUGS-AND-GAPS.md` point 5). Today only 41 of 66 keys match on re-upload.
- **How to check it is done:** upload the same PDF twice to the same CP → the second callback answers `createdCount = 0`, `updatedCount = N`, and the review list shows each covenant once.

---

## CTS Point 5 — Upload Is Not Connected to DPS V4 (`D1 / A2`, `D4 / O3`, `O6`)

- **Owner:** CTS Developer + UI
- **Meeting rule (`D1 / A2`, `D4 / U1 / O3`, `O6`):** *"Core writes PENDING when it creates the row."* The UI reads evidence by the id in `snapshotJson`, from the DPS API. File types are open point `O6`.
- **Simple Example (three separate problems):**
  1. **Upload goes to a service that no longer exists:** the "Financial document upload" button calls `POST /api/v1/credit-proposals/{cpId}/document-upload` **[OLD API: built in CTS: yes, built 30 Nov for the old DPS (calls `:9400`, fails with `500`); not from the 9–10 Dec meeting; built in DPS: not involved; confirm with CTS developer and Architect]** (`RecommendationController.java` lines `33` and `100`). That code still calls the old DPS service on `:9400`, which is switched off, so the upload fails with **`HTTP 500`**. No code anywhere in CTS (Java or TypeScript) creates the `PENDING` row in `cov_document_job` that DPS V4 waits for. Nothing shows the job's status, and nothing reads the saved covenants back.
  2. **No View button wiring:** DPS's evidence API (`GET /dps/v1/covenant-evidence/{evidenceId}` on `:8765`) works and returns the page, the highlight boxes and the sentence. But no CTS code calls it or opens the PDF at the highlighted box.
  3. **File types DPS cannot read are accepted:** CTS accepts `.xls`, `.png`, `.jpg`, `.jpeg` (and `.doc`, `.txt` on the monitoring attachments screen). DPS reads only `.pdf`, `.docx`, `.xlsx`, `.csv`. A user uploads `photo.jpg`, CTS says "OK", and minutes later DPS ends the job with *"file type .jpg is not supported"*.
- **Standard practice:** Long work runs in the background: the upload saves the file, creates a job and returns at once; the screen then checks the job status. The user never waits on a spinner for minutes.
- **Type of change:** Code change (upload creates the job row) + new read API for job status + screen changes.
- **Why Fix It:** this is the main connection between CTS and DPS V4. Without it, no document reaches DPS through the app.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | A user uploads a document today | CTS calls the old `:9400` service, which is switched off → `500` |
  | DPS V4 is running and waiting | It never receives a job, because no `PENDING` row is ever created |
  | A user uploads a `.jpg` | CTS says "OK", then the job fails minutes later |

- **Technical Location (proof):**
  - `CS/controller/RecommendationController.java` lines `100–111` and `CS/service/DocumentProcessingService.java` (calls `DpsClient` on `:9400`).
  - `api-gateway/src/main/resources/application.yml` lines `14–22`: no route for DPS.
  - Allowed types: `frontend/src/pages/onboarding/CpOnboardingWizard.tsx` line `622`, `CS/service/DocumentUploadService.java` lines `35–36`, `CS/service/DocumentProcessingService.java` lines `33–41`, `frontend/src/pages/monitoring/attachments.tsx` line `33`.
- **What the developer must do (step by step):**
  1. **Upload creates a job instead of calling `:9400`.** The meeting only decided *"uploading creates the `PENDING` job row"*, not the address. Example below uses today's upload code **[OLD API: built in CTS: yes, built 30 Nov for the old DPS (calls `:9400`, fails with `500`); not from the 9–10 Dec meeting; built in DPS: not involved; confirm with CTS developer and Architect]**. In `CS/controller/RecommendationController.java` (`uploadDocument`, lines `100–111`), keep `documentUploadService.upload(...)` (it already saves the file and its SHA-256), then **remove** the call to `documentProcessingService.extractAndMerge(...)` and insert the job row:
     ```java
     DocumentUploadResponse stored = documentUploadService.upload(cpId, covenantId, file);
     DocumentJob job = DocumentJob.pending(                // new public factory in DocumentJob.java
             UUID.randomUUID().toString(),                 // job_id
             stored.id(),                                  // doc_id = cov_document_upload.id   (Point 16)
             stored.sha256(),                              // doc_sha256                         (Point 16)
             <full path of the saved file>,                // document_location (what DocumentUpload stores)
             cpId,
             jobType);                                     // ONBOARDING / AMENDMENT / MONITORING (Point 20)
     documentJobRepository.save(job);                      // status = 'PENDING'
     return new UploadAccepted(job.getJobId(), "PENDING");
     ```
     The upload now answers in about a second: `{"jobId": "j-777", "status": "PENDING"}`.
  2. **Remove the old direct DPS client** (`CS/service/DocumentProcessingService.java`, `CS/service/dps/DpsClient.java`, the `covenant.dps.*` settings) once step 1 works.
  3. **New status API** for the screen:
     ```
     GET /api/v1/document-jobs/{jobId}
     200 → {"jobId":"j-777","cpId":"cp123","type":"ONBOARDING","status":"IN_PROGRESS","message":"40% - Extracting"}
     ```
  4. **Screen:** after upload, poll that API every 5 seconds and show `message` (Point 3). When `status` is `COMPLETED`, load the rows with `GET /api/v1/document-jobs/{jobId}/intermediate-covenants` **[PROPOSED API: built in CTS: NO (read API); built in DPS: not involved; confirm with CTS developer and Architect]** (Point 13) and open the review list. When `ERROR`, show the message in red with a re-upload button.
  5. **File types:** allow only `.pdf .docx .xlsx .csv` in the four places listed above, unless the Architect decides otherwise (`ARCHITECT-DECISIONS-NEEDED.md` point 1).
  6. **Agreed values:** show `error_message` exactly as received (`O4`); `type_of_job` = `ONBOARDING`, `AMENDMENT` or `MONITORING` (`O5`, Point 20); "No covenants found" screen (`O11`, Point 24).
- **How to check it is done:** upload a real PDF → a `PENDING` row appears in `cov_document_job` with `doc_id`, `doc_sha256`, path and type → DPS changes it to `IN_PROGRESS` and then `COMPLETED` → the screen shows the progress text and then the covenant list. No call to `:9400` is made.

---

## CTS Point 6 — Covenant History (Type 2) Is Not Built, and One Master per CP Only (`B18`)

- **Owner:** CTS Developer
- **Meeting rule (`B18`):** *"CTS never overwrites the main table … A published covenant is made inactive (effective today) and a new record is written ('Type 2'). This is CTS's side."*
- **Simple Example:**
  - **History:** a borrower has *"Debt/EBITDA ≤ 3.50x"* active. An amendment changes it to 4.00x. The meeting agreed
    (`B18`) that CTS should mark the 3.50x row inactive (kept for history) and insert a new active 4.00x row. Today
    CTS sees that this covenant already exists for the CP and **skips** the new one, so the amendment is silently lost.
  - **Two covenants of one kind:** the same rule also blocks a loan that says *"Leverage at least 1.5x **and** at most
    3.5x"*. That is a minimum and a maximum of one metric, and DPS sends them as two rows. The same ratio on two
    facilities is another case. Only one of them can be published.
- **Standard practice:** Changes to important records keep history ("Type 2"): the old row is closed with an end date and a new row is opened. Nothing is overwritten or silently skipped.
- **Type of change:** Code change in publish + database change (unique rule on active rows).
- **Why Fix It:** amendments must replace covenants with history kept, and real loans often have a min and a max
  (or several facilities) for the same metric.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | An amendment changes Debt/EBITDA from 3.50 to 4.00 | The 4.00 is **silently skipped**; CTS keeps monitoring the old 3.50 |
  | Auditors ask what the limit was last year | No history exists, because nothing is ever closed and re-opened |
  | A loan has a minimum 1.5x **and** a maximum 3.5x leverage | Only one can be published; the other is never monitored |

- **Technical Location (proof):**
  - `CS/../resources/db/migration/V1__baseline.sql` line `190`: `CONSTRAINT uk_applied_per_cp UNIQUE (cp_id, covenant_master_id)`.
  - `CS/service/AppliedCovenantService.java` lines `73–75`: `if (appliedRepo.existsByCpIdAndCovenantMasterId(...)) { continue; }`.
- **The problem in plain words:** CTS allows **only one row per CP per master covenant, ever**. So it cannot (a) keep the
  old version when an amendment changes a covenant, or (b) hold a minimum **and** a maximum of the same ratio.
- **What should happen (example):**

  | Moment | Rows in `cov_applied_covenant` for CP `cp123`, master "Debt/EBITDA" |
  |---|---|
  | After onboarding (2024) | row A: `≤ 3.50`, `status = active`, `start_date = 2024-01-01`, `end_date = empty` |
  | **Today**, amendment to 4.00 is approved | row B is **skipped**; row A stays `≤ 3.50` (the amendment is lost) |
  | **After the fix**, amendment approved on 13 Dec 2026 | row A: `≤ 3.50`, `status = expired`, `end_date = 2026-12-12` (kept as history) · row B: `≤ 4.00`, `status = active`, `start_date = 2026-12-13` |
  | Loan says "Leverage at least 1.5x and at most 3.5x" | today only one can be published; after the fix: row C `≥ 1.50` (`MIN`) and row D `≤ 3.50` (`MAX`), both active |

- **What the developer must do (step by step):**
  1. **Database** (new migration). MySQL has no "unique only for active rows" index, so use a generated column that is filled only for active rows:
     ```sql
     ALTER TABLE cov_applied_covenant
       ADD COLUMN bound_direction VARCHAR(8)  NULL,     -- 'MIN' (>, >=) or 'MAX' (<, <=), from condition_expression
       ADD COLUMN facility_ref    VARCHAR(64) NULL,     -- facility name/id when the loan states one
       DROP INDEX uk_applied_per_cp,
       ADD COLUMN active_key VARCHAR(220) AS (
           CASE WHEN status = 'active'
                THEN CONCAT(cp_id, '|', covenant_master_id, '|', COALESCE(bound_direction, ''), '|', COALESCE(facility_ref, ''))
           END) STORED,
       ADD UNIQUE KEY uk_applied_active (active_key);  -- expired rows have NULL here, so history is allowed
     ```
  2. **Fill `bound_direction`** when publishing: operator `<` or `<=` → `MAX`; `>` or `>=` → `MIN`.
  3. **Publish logic** `CS/service/AppliedCovenantService.java` (`applyBulk`, lines `73–75`): replace `continue` with:
     - find the **active** row with the same CP, master, direction and facility;
     - **none** → insert the new row (as today);
     - **same condition** (for example both `≤ 3.50`) → nothing changed, skip;
     - **different condition** → in **one transaction**: set the old row `status = 'expired'`, `end_date = yesterday`; insert the new row with `status = 'active'`, `start_date = today`; write an audit entry "replaced by amendment, job j-777".
  4. **Screens** that list covenants show only `status = 'active'` rows, with a "History" link that shows the expired ones.
  5. Align the entity with the table first (the entity maps `onboarding_status`, the table has `status`: Point 8, item d).
- **How to check it is done:**
  - Publish `≤ 3.50`, then publish `≤ 4.00` for the same CP and master → 2 rows: the first `expired` with yesterday's end date, the second `active`.
  - Publish `≥ 1.50` and `≤ 3.50` for the same master → both `active`.
  - Publish `≤ 3.50` twice → still 1 row.

---

## CTS Point 7 — DPS Uses the `superadmin` Login and Needs Its Own Limited Access (`O2`, `D1`)

- **Owner:** CTS Developer (+ DBA for the database grant)
- **Status:** DPS **works today** with the shared CTS `superadmin` login. This point is **not a blocker** for development,
  demos or testing. It is the **standard way for go-live**: a program that runs on its own gets its own login with only
  the rights it needs, even when it is part of the same application. The meeting listed it as open point `O2`.
- **Plan:** development and testing: keep the current login. Before go-live: create `dps-service` and the limited
  database user (about 10 minutes of setup); DPS only changes the username and password in its settings.
- **Meeting rule (`O2`, `D1`):** `O2`: *"A service account (e.g. `dps-service`) with only the roles the callback API needs."*
  `D1`: DPS reads and updates `cov_document_job`; database access **only to that table** (owner, 13 Dec).
- **Simple Example:** DPS logs in to CTS as `superadmin`, a user with full admin power over the whole app. If DPS's
  settings file ever leaks, someone gets full control of CTS. DPS only needs to **post covenants** to the callback API
  (and later figures, Point 17). It does not call `dps-tools` (formula check dropped 13 Dec; DPS only extracts).
- **Standard practice:** "Least privilege": each system gets its own account with only the rights it needs, both in the application and in the database. A shared admin login is never used by a machine.
- **Type of change:** New user + permission (configuration) + new database user (DBA).
- **Why Fix It:** least privilege: a leaked DPS password must not open the whole application or database.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | Someone resets or locks the `superadmin` password | DPS stops saving results without warning |
  | DPS's settings file leaks | Whoever has it can do **everything** in CTS (delete users, change covenants), not only save DPS results |
  | An auditor checks who created a covenant | Every DPS row says `superadmin`, so a person's change cannot be told apart from DPS's |

- **Technical Location (proof):**
  - `auth-service` migrations: no `dps-service` user.
  - `CS/controller/DocumentJobController.java`: the callback `POST /api/v1/document-jobs/{jobId}/intermediate-covenants` (lines `27–34`).
  - The refresh endpoint **already exists**: `auth-service/src/main/java/com/crisil/authserver/api/AuthController.java` line `38`, allowed without a token at `api-gateway/.../JwtValidationFilter.java` line `52`.
- **What the developer must do (step by step):**
  1. **Permission and user** (auth-service, through the admin screen or a migration):
     - create the permission `DPS_CALLBACK`;
     - create the role `DPS_SERVICE` with **only** that permission;
     - create the user `dps-service` with that role and a long random password.
  2. **Gateway rule** (Point 9): `/api/v1/document-jobs/**` requires `DPS_CALLBACK`.
  3. **Give DPS the new login** in `.dps\cts.env` on the DPS server only (never in a document or chat) and remove `superadmin` from DPS's settings.
  4. **Database user for DPS** (DBA), on the CTS MySQL database:
     ```sql
     CREATE USER 'dps_bridge'@'<dps-server-ip>' IDENTIFIED BY '<long random password>';
     GRANT SELECT, UPDATE ON <cts_database>.cov_document_job TO 'dps_bridge'@'<dps-server-ip>';
     ```
     DPS needs to read new jobs and update `status`, `error_message` and `updated_at`. Nothing else. That is why the file fingerprint must be in the job row (Point 16).
  5. DPS then switches to the refresh endpoint (`DPS-BUGS-AND-GAPS.md` point 4).
- **How to check it is done:**
  - Log in as `dps-service` → the access token's `permissions` list is exactly `["DPS_CALLBACK"]`.
  - With that token: callback → `200`; any other CTS API (for example the covenant master list) → `403`.
  - With the `dps_bridge` database user: `SELECT * FROM cov_document_job` works; `SELECT * FROM cov_document_upload` → "access denied".

---

## CTS Point 8 — A Fresh Install and the Build Fail Without Manual Fixes

- **Owner:** CTS Developer
- **Meeting rule (`R9`):** *"All DPS timings, limits and token settings must be configurable."* The same is needed on the CTS side for any new environment.
- **Simple Example:** a new developer or a new server tries to start CTS on an empty MySQL/MariaDB database, or runs
  `mvn clean package`. It fails in several places, and each needs a hand-patch or skipping the tests.
- **Standard practice:** A fresh install must work from the repository alone: database scripts match the code, tests compile, and every server-specific value comes from a setting, never from code.
- **Type of change:** Database scripts + build file + settings.
- **Why Fix It:** every new environment (staging, a client server, a new laptop) hits these failures before DPS can
  even be tested.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | A new server or laptop is set up | CTS does not start on an empty database (missing table, duplicate script number, wrong SQL type) |
  | A developer runs the build | Tests do not compile; people skip them, so broken code goes unnoticed |
  | CTS is deployed to a client server | It still points at `C:/Users/hitendrak/...`, an AWS database and `:9400` |

- **Technical Location (proof) and what the developer must do, item by item:**

  | # | Problem | Where (proof) | How to fix |
  |---|---|---|---|
  | a | No script creates `cov_applied_covenant_intermediate`, so `ddl-auto: validate` fails at start-up | Entity `CS/entity/AppliedCovenantIntermediate.java` exists; no `.sql` in `db/migration` creates the table | Add a migration (for example `V17__cov_applied_covenant_intermediate.sql`) matching the entity, with the date columns nullable (Point 1) and the new link columns (Point 13) |
  | b | Two migrations share the version `V14` | `V14__cp_onboarding_metadata.sql` and `V14__document_upload.sql` | Rename one to the next free number; Flyway refuses duplicate versions |
  | c | SQL Server-only syntax in MySQL migrations | `V1__baseline.sql` line `530` (`VARBINARY(MAX)`) | Use MySQL types (`LONGBLOB`) |
  | d | `cov_applied_covenant` and `cov_borrower_cp_data` columns differ from the Java entities | `V1__baseline.sql` lines `168–200` vs `AppliedCovenant.java`; `V13`/`V14` vs `BorrowerCpData.java` | Align columns and types with the entities |
  | e | `auth-service` SQL errors | `auth-service/.../db/migration/mysql_create_schema.sql` line `45` (`CREATE TABLE user_roles (s`, a typo); `V1__init_schema.sql` lines `46`, `56` (`BIGINT AUTO_INCREMENT` where the code expects `VARCHAR(36)` UUIDs) | Fix the typo, and use `VARCHAR(36)` ids consistently |
  | f | Tests do not compile | `covenant-service/src/test/.../GlobalExceptionHandlerTest.java` lines `26`, `36`, `111` call `handleApi`/`handleUnexpected` without the new `HttpServletRequest` argument | Pass a mock `HttpServletRequest` in those 3 calls, then build without `-Dmaven.test.skip=true` |
  | g | Hard-coded environment values | `covenant-service/src/main/resources/application.yml` line `7` (AWS RDS on `:3330`), line `102` (`C:/Users/hitendrak/...` storage path), line `108` (`http://127.0.0.1:9400`) | Replace each with `${ENV_VAR:default}`, for example `${COVENANT_DB_URL}`, `${DOCUMENT_STORAGE_PATH}` |
  | h | `auth-service` and `api-gateway` build non-runnable ("thin") jars | `covenant-platform/pom.xml` lines `50–78`: `spring-boot-maven-plugin` sits only in `<pluginManagement>` | Add the plugin with the `repackage` goal under `<build><plugins>` in each runnable service |

- **How to check it is done:**
  1. Create an **empty** MySQL database and start auth-service and covenant-service with only environment variables set → both start without errors and create every table.
  2. Run `mvn clean package` **without** `-Dmaven.test.skip=true` → build and tests pass.
  3. Run each service with `java -jar target/<service>.jar` → it starts (no "no main manifest attribute" error).
  4. Search the code for `hitendrak`, `:3330` and `127.0.0.1:9400` → nothing found.

- **Correction 13 Dec:** an earlier version of this point also cited `V23__extension_waiver_demo_data.sql` line `89`.
  That file does **not** exist in this build (the migrations stop at `V16`), so it is removed.

---

# Points 9–26 (Added 13 Dec 2026: Gap Audit and Alignment With the DPS and Architect Files)

In all points of this file, `CS` means
`corp-fulkrum-cwca-service/covenant-service/src/main/java/com/crisil/covenant/`. Every line number was checked against
the current code.

---

## CTS Point 9 — Gateway Checks the Login but Never the Permission (`D7 / O2` — Security)

- **Owner:** CTS Developer
- **Meeting rule (`D7 / C1`, `O2`):** login with bearer token; DPS gets *"only the roles the callback API needs"*. That only works if CTS checks roles.
- **Simple Example:**
  Think of the gateway as a building guard who checks that your ID card is real, but never checks *which floors your
  card opens*. A junior clerk logs into CTS. With the clerk's normal token, anyone can call:
  - `POST /api/v1/document-jobs/{jobId}/intermediate-covenants`, which inserts fake covenants into any customer's job;
  - any other covenant API, with no role check at all.

  The gateway allows it because it only checks that the token is genuine.
- **Standard practice:** The gateway checks two things on every call: **who** you are (login) and **what** you may do (permission). Checking only the login lets any user do anything.
- **Type of change:** Code change in the gateway filter.
- **Why Fix It:**
  - The agreed dedicated `dps-service` account (`O2`) only helps if routes check its role.
  - Today a clerk's token has the same callback power as DPS.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | A junior clerk is logged in | They can call the DPS callback and insert fake covenants into any customer's job |
  | A dedicated `dps-service` user is created (Point 7) | It gives no protection, because no route checks permissions |
  | A security review is done | It fails: "authentication only, no authorisation" |

- **Technical Location (proof):**
  - `api-gateway/src/main/java/com/crisil/apigateway/security/SecurityConfig.java` lines `30–33`: `.anyExchange().permitAll()`.
  - `api-gateway/src/main/java/com/crisil/apigateway/security/JwtValidationFilter.java` lines `58–71`: verifies signature and issuer only, and never reads the `roles` or `permissions` claims that `auth-service` puts in the token (`JwtProvider.java` lines `60–61`).
- **What the developer must do (step by step):** in `api-gateway/.../security/JwtValidationFilter.java`:
  1. Make `verifyWithFallback` (lines `82–91`) **return** the verified token (`DecodedJWT`) instead of nothing.
  2. After verification, check the permission for DPS routes:
     ```java
     DecodedJWT jwt = verifyWithFallback(token);
     List<String> perms = jwt.getClaim("permissions").asList(String.class);
     if (path.startsWith("/api/v1/document-jobs/")
             && (perms == null || !perms.contains("DPS_CALLBACK"))) {
         return forbidden(exchange, "DPS_CALLBACK permission required");   // answers 403
     }
     return chain.filter(exchange);
     ```
  3. Add the same kind of check for the other route groups with the permissions the CTS screens already use.
  4. **Production setting:** keep `SECURITY_JWT_STRICT_VALIDATION=true`. When it is `false`, the filter lets requests **without** a token through (lines `59–62`, `73–76`); this must never be off on a shared server.
- **How to check it is done:**

  | Token | `POST /api/v1/document-jobs/{jobId}/intermediate-covenants` |
  |---|---|
  | none | `401` |
  | normal clerk | **`403`** (today: `200`) |
  | `dps-service` | `200` |

---

## CTS Point 10 — 7-Day Refresh Token Works Like a 15-Minute Access Token (`D7` — Security)

- **Owner:** CTS Developer
- **Meeting rule (API mail, 10 Dec):** *"the access token lives 15 minutes and the refresh token 7 days."* The 15-minute limit is only real if a refresh token cannot be used as an access token.
- **Simple Example:**
  When a user logs in, CTS gives two keys: an **access token** (valid 15 minutes) and a **refresh token** (valid 7 days,
  only meant to get a new access token). Both are signed with the same secret. The gateway never checks which kind of
  key it got, so the 7-day refresh token opens every covenant API directly. If a refresh token leaks (logs, browser
  storage), an attacker has 7 days of full access instead of 15 minutes.
- **Standard practice:** A refresh token can only be used to get a new access token. Every other API refuses it.
- **Type of change:** Code change in the gateway filter (a few lines).
- **Why Fix It:** the 15-minute expiry is the main protection for stolen tokens. Today it can be bypassed.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | A refresh token appears in a log file or browser storage | An attacker can call every CTS API for **7 days**, not 15 minutes |
  | A user logs out | The stolen refresh token keeps working as a full key |
  | A security review is done | It fails: the 15-minute expiry can be bypassed |

- **Technical Location (proof):**
  - `auth-service/src/main/java/com/crisil/authserver/security/JwtProvider.java` lines `67–76`: the refresh token uses the same `issuer` and signing `algorithm` and only adds `tokenType = "refresh"`.
  - `auth-service/src/main/resources/application.yml` lines `40–41`: `access-token-minutes: 15`, `refresh-token-days: 7`.
  - `api-gateway/.../JwtValidationFilter.java` lines `68–71`: accepts any validly signed token and ignores `tokenType`.
- **What the developer must do (step by step):** in `JwtValidationFilter.filter()`, right after the token is verified, add:
  ```java
  if ("refresh".equals(jwt.getClaim("tokenType").asString())) {
      return unauthorized(exchange, "Refresh token cannot be used to call APIs");   // 401
  }
  ```
  `/api/v1/auth/refresh` itself is not affected: it is already let through before this check (line `52`).
  Better later: sign refresh tokens with a separate secret.
- **How to check it is done:** log in, take the `refreshToken`, and call any covenant API with it as `Bearer` → `401`. Call `/api/v1/auth/refresh` with it → a new access token, as before.

---

## CTS Point 11 — covenant-service `:9310` Is Open Without Login, and the Audit User Can Be Faked (`D7`, `AuditingConfig` — Security)

- **Owner:** CTS Developer
- **Meeting rule (`D7 / C1`):** *"Auth is on. DPS logs in … and sends `Authorization: Bearer <accessToken>`."* A service that can be called without any token breaks this.
- **Simple Example:**
  - **Back door:** the gateway (`:9315`) checks tokens, but `covenant-service` itself listens on `:9310` on every
    network card and has no security of its own. Anyone on the same network can call
    `http://<server>:9310/api/v1/document-jobs/<id>/intermediate-covenants` with **no token at all**, and CTS saves the
    rows.
  - **Fake audit name:** CTS records "who created this row" from the request header `X-User`. The gateway neither
    sets this header from the login token nor removes it. So every DPS callback row is saved as
    `created_by = "system"`, and any caller can send `X-User: auditor` to make a row look as if a real person made it.
- **Standard practice:** Internal services are reachable only through the gateway, and the user name used for audit always comes from the verified token, never from a header the caller can type.
- **Type of change:** Settings change + code change in the gateway.
- **Why Fix It:**
  - The back door makes Points 9 and 10 pointless.
  - The audit trail on `cov_applied_covenant_intermediate` (`created_by`, `modified_by`) must be trustworthy for maker-checker.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | Anyone on the office network calls `http://<server>:9310/...` | CTS saves covenants **with no login at all** |
  | A caller sends the header `X-User: auditor` | The row is saved as if a real auditor made it |
  | Points 9 and 10 are fixed | They are useless while this back door is open |

- **Technical Location (proof):**
  - `covenant-service/pom.xml`: no `spring-boot-starter-security` (only `auth-service/pom.xml` line `28` has it).
  - `covenant-service/src/main/resources/application.yml` line `41`: `port: 9310`, with no `server.address`, so it binds to all interfaces.
  - `CS/config/CurrentUserContext.java` lines `9–21`: trusts the incoming `X-User` header.
  - `CS/config/AuditingConfig.java` lines `21–23`: falls back to `"system"` when the header is missing.
  - `covenant-service/src/main/resources/application.yml` lines `106–110`: `auth-mode: DEV_HEADER` also sends `X-User` / `X-Roles` headers.
- **What the developer must do (step by step):**
  1. **Close the back door:** in `covenant-service/src/main/resources/application.yml` add
     ```yaml
     server:
       address: 127.0.0.1     # or the private IP that only the gateway can reach
       port: 9310
     ```
     If the gateway runs on another machine, use a firewall rule so that only the gateway can reach port `9310`.
  2. **Trust only the token for the user name:** in the gateway filter, after verification, replace the header:
     ```java
     ServerHttpRequest req = exchange.getRequest().mutate()
             .headers(h -> { h.remove("X-User"); h.set("X-User", jwt.getSubject()); })
             .build();
     return chain.filter(exchange.mutate().request(req).build());
     ```
  3. Remove `DEV_HEADER` mode from production settings (`application.yml` lines `106–110`).
- **How to check it is done:**
  - From another computer: `http://<server>:9310/api/v1/...` → connection refused.
  - Call the callback through the gateway as `dps-service` with an extra header `X-User: auditor` → the saved row has `created_by = dps-service`, not `auditor`.

---

## CTS Point 12 — Default JWT Secret Built Into the Config (Security)

- **Owner:** CTS Developer
- **Meeting rule (`D7 / C1`):** auth is on for every call. A public default secret would let anyone create valid tokens.
- **Simple Example:** both the gateway and auth-service say "use the env variable `SECURITY_JWT_SECRET`, and if it is
  missing, use `change-me-please-at-least-32-characters`". That default is in the source code. If someone forgets to set
  the variable on a server, anyone who has seen this repository can sign their own token with any role, including admin.
- **Standard practice:** Secrets are never written in code or settings files with a default. If the secret is missing, the application refuses to start.
- **Type of change:** Settings change + small startup check.
- **Why Fix It:** a missing env variable must stop the app, not silently fall back to a public secret.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | Someone forgets to set `SECURITY_JWT_SECRET` on a server | CTS starts with a secret that is printed in the source code |
  | Anyone who has seen the repository | Can create a valid admin token and log in as anyone |
  | The mistake | Is silent: nothing warns that the default is in use |

- **Technical Location (proof):**
  - `api-gateway/src/main/resources/application.yml` line `26`.
  - `auth-service/src/main/resources/application.yml` line `39`.
- **What the developer must do (step by step):**
  1. In `api-gateway/src/main/resources/application.yml` (line `26`) and `auth-service/src/main/resources/application.yml` (line `39`):
     ```yaml
     # before
     secret: ${SECURITY_JWT_SECRET:<default value in application.yml>}
     # after (no default)
     secret: ${SECURITY_JWT_SECRET}
     ```
  2. Add a startup check in both services: if the secret is empty or shorter than 32 characters, stop with the message *"SECURITY_JWT_SECRET missing or too short"*.
  3. Set a long random secret on each server (same value for the gateway and auth-service), kept only in the server's environment.
- **How to check it is done:** start the gateway without `SECURITY_JWT_SECRET` → it refuses to start. With the variable → it starts and logins work.

---

## CTS Point 13 — No `job_id` / `evidence_id` on `cov_applied_covenant_intermediate`, and No Way to Read It (`D4 / B2`)

- **Owner:** CTS Developer (+ Architect for the column names)
- **Meeting rule (`D4 / U2 / B1`, `B2`):** *"Later CTS will add a mapping between the published covenant and the DPS evidence row."* and *"Every extracted covenant is reviewed by a human before it is applied."*
- **Simple Example:**
  - A CP uploads its loan agreement (job A, 60 covenants) and a month later an amendment (job B, 10 changes). Both
    jobs' rows go into the same table, keyed only by `cp_id`. Nothing records which job or document a row came from.
  - So the review screen cannot show "the 10 changes from job B". It cannot delete the rows of a failed re-run. It
    cannot open the right PDF evidence without unpacking `snapshot_json` text.
  - The meeting's plan (`D4`) to later map a published covenant to its DPS evidence row has no column to store that link.
- **Standard practice:** Every saved result records where it came from (job, document, evidence), so it can be shown, traced and removed together.
- **Type of change:** Database change (3 columns + index) + small code change + new read API.
- **Why Fix It:** without these columns the human review step (`B2`) cannot be built properly.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | A CP has an onboarding job and an amendment job | The review screen cannot show "the 10 changes from the amendment" |
  | A job fails halfway | Its rows cannot be found and removed (Point 25) |
  | The View button needs the evidence | CTS must dig the id out of `snapshot_json` text every time |

- **Technical Location (proof):**
  - `CS/entity/AppliedCovenantIntermediate.java` lines `27–88`: columns are `id, cp_id, covenant_id, frequency, …`, with no `job_id`, `doc_id` or `evidence_id`.
  - `CS/repository/AppliedCovenantIntermediateRepository.java` line `11`: the only finder is `findByCpIdAndCovenantId`; there is no read endpoint anywhere.
- **What the developer must do (step by step):**
  1. **Database** (in the create script of Point 8 item a, or a new migration):
     ```sql
     ALTER TABLE cov_applied_covenant_intermediate
       ADD COLUMN job_id      VARCHAR(36) NULL,
       ADD COLUMN doc_id      VARCHAR(36) NULL,
       ADD COLUMN evidence_id VARCHAR(36) NULL,
       ADD INDEX ix_intermediate_cp_job (cp_id, job_id);
     ```
  2. **Entity** `CS/entity/AppliedCovenantIntermediate.java`: add the three fields.
  3. **Callback** `IntermediateCovenantService.upsert()`: for every row set `job_id` = the `jobId` in the URL, `doc_id` = `job.getDocId()`, `evidence_id` = the `evidenceId` inside `snapshotJson`.
  4. **New read API** for the review screen:
     ```
     GET /api/v1/document-jobs/{jobId}/intermediate-covenants
     200 → [{"covenantId":"…","conditionExpression":"TOTAL_DEBT_TO_EBITDA <= 3.50","frequency":"QUARTERLY",
             "startDate":null,"needsCheck":true,"evidenceId":"89c1a1aa-…"}, …]
     ```
  5. `job_id` is also what lets CTS remove the rows of a failed job (Point 25).
- **How to check it is done:** run one onboarding job → every saved row has `job_id`, `doc_id` and `evidence_id`; the GET API returns exactly that job's rows.

---

## CTS Point 14 — Publishing a DPS Row Is Blocked by 4 Rules (`D3 / B4 / B10 / B18`)

- **Owner:** Architect decides → CTS Developer builds
- **Meeting rules (`D3 / B11`, `B4`, `B10 / C20`, `R1–R2`):** dates only when stated, confirmed in the UI; DPS sends its own metric codes and the user maps failed formulas to CTS measures by hand (`B4`, updated 13 Dec); *"CTS decides the test day. DPS leaves [cronExpression] empty."*; DPS only extracts, CTS maker-checker applies.
- **Simple Example:**
  A 2019 credit agreement gives this DPS row:
  `startDate = 2019-12-20`, `frequency = CUSTOM` (half-yearly), `cronExpression = empty` (agreed in B10: DPS leaves it
  empty), `conditionExpression = "TOTAL_DEBT_TO_EBITDA <= 4.25"`.

  When the reviewer clicks Publish, CTS's publish code rejects it **four times over**:

  | Rule | What CTS says | Why DPS cannot satisfy it |
  |---|---|---|
  | `covenantMasterId` is required | missing | DPS only extracts and never chooses a master (R1–R2) |
  | Start date must be today or later | `INVALID_START_DATE: Monitoring start date cannot be in the past` | Agreements state past dates |
  | CUSTOM frequency needs a cron | `INVALID_CRON: Custom frequency requires a valid Quartz cron` | B10 says DPS leaves cron empty |
  | The formula must use CTS measure names | invalid measure | DPS sends its own metric codes (meeting rule `B4`, updated 13 Dec) |
- **Standard practice:** Extracted data is a **suggestion**: a person completes and approves it before it becomes live. The publish screen asks for anything the document cannot give (master, monitoring start, cron).
- **Type of change:** Publish rules + screen changes (decided with the Architect).
- **Why Fix It:** today **no DPS row can reach `cov_applied_covenant`** without a person filling four fields, and the
  screen for that does not exist (Point 22). This path was never designed.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | A reviewer clicks Publish on a DPS row | It is refused (no master, past date, no cron, unknown measure) |
  | No screen exists to fill these fields | **No DPS covenant can ever become live** |
  | Someone forces it through the database | Wrong or missing data goes into live monitoring |

- **Technical Location (proof):**
  - `CS/dto/ApplyCovenantRequest.java` lines `20–28` (`@NotNull String covenantMasterId`).
  - `CS/service/AppliedCovenantService.java` lines `177–184` (`resolveStartDate`), `187–196` (`resolveCron`) and `168–173` (`validatedOverride`, the formula check).
- **What the developer must do (step by step)** (agree each rule with the Architect first):

  | Rule that blocks Publish | What the review screen does | Backend change |
  |---|---|---|
  | `covenantMasterId` required | A "Master covenant" drop-down on each row. The screen pre-selects a suggestion using CTS's own `/api/v1/dps-tools/lookups`; the user confirms or changes it. | None (field already required) |
  | Start date must be today or later | Two date fields: **Document effective date** (from DPS, may be in the past, read-only) and **Monitoring start date** (default today, user can change, must be today or later). | Store the document date separately (for example in `snapshot_json` or a new `document_effective_date` column) |
  | `CUSTOM` frequency needs a cron | For `CUSTOM` rows, a schedule picker ("half-yearly in January and July") that builds the cron. DPS leaves it empty (`B10`). | None |
  | Formula must use CTS measure names | Show CTS's own formula check (`validatedOverride`) result next to the formula; if it fails, the user picks the CTS measure and the screen rewrites the formula. DPS does not check formulas. | None |

- **Example:** DPS row `TOTAL_DEBT_TO_EBITDA <= 4.25`, `frequency = CUSTOM`, `startDate = 2019-12-20`.
  The reviewer picks master "Leverage Ratio", keeps document date `2019-12-20`, sets monitoring start `2026-12-13`,
  picks "half-yearly, Jan/Jul", maps `TOTAL_DEBT_TO_EBITDA` to the CTS measure → Publish succeeds.
- **How to check it is done:** take one real DPS row with a past date, `CUSTOM` frequency and a DPS metric code → after the four choices on screen, Publish saves it to `cov_applied_covenant` with no error.

---

## CTS Point 15 — View Button Needs a Server-Side Proxy to DPS `:8765` (`D4 / U1 / O3`)

- **Owner:** CTS Developer + UI
- **Meeting rule (`U1`, `O3`):** *"The UI team opens the file with a PDF viewer library in the browser and highlights the sentence."* `O3`: *"The UI reads it from the DPS API … (bearer token), not from the DPS database."*
- **Simple Example:**
  - The obvious build is for the React page to call `http://dps-host:8765/dps/v1/covenant-evidence/<id>` directly.
    That fails, because DPS does not send CORS headers, so the browser blocks it.
  - The "workaround" of putting the DPS token into the React code is dangerous. That one token reads the evidence
    (page text, quotes) of **every customer**, and anyone can see it in the browser.
- **Standard practice:** The browser never holds a service secret. The server calls the other service on the user's behalf ("server-side proxy") after checking the user's access.
- **Type of change:** New gateway route (configuration + small filter).
- **Why Fix It:** the View button (`U1`) is the reviewer's main tool, and it must not leak a service secret.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | The React page calls DPS `:8765` directly | The browser blocks it (no CORS), so the View button does nothing |
  | A developer puts the DPS token in the React code to make it work | Anyone can open the browser tools, copy the token and read **every customer's** documents |
  | The reviewer cannot see the source sentence | They must search the PDF by hand for every covenant |

- **Technical Location (proof):**
  - `dps-v4/src/dps_v2/service/api.py` lines `48–56`: one shared `DPS_SERVICE_TOKEN`, with no CORS middleware anywhere in the file.
  - `api-gateway/src/main/resources/application.yml` lines `14–22`: no route for `/dps/**`.
  - `api-gateway/.../SecurityConfig.java` line `49`: CORS allows only `http://localhost:9312`.
- **What the developer must do (step by step):**
  1. **Gateway route** in `api-gateway/src/main/resources/application.yml`. Put it **before** the `covenant-service-v1` route, because that route catches every `/api/v1/**` address:
     ```yaml
     - id: dps-v1
       uri: ${DPS_BASE_URL}                      # for example http://dps-server:8765
       predicates:
         - Path=/api/v1/dps/**
       filters:
         - RewritePath=/api/v1/dps/(?<rest>.*), /dps/v1/${rest}
         - SetRequestHeader=Authorization, Bearer ${DPS_SERVICE_TOKEN}   # added on the server, never sent to the browser
     ```
  2. **Access check:** before forwarding, check that the logged-in user may see the CP of that job or evidence (the same check the CP screens already use). Otherwise answer `403`.
  3. **Screen:** the View button calls `GET /api/v1/dps/covenant-evidence/{evidenceId}` with the user's normal login token, opens the PDF at `page`, and draws the yellow box from `boxes` (scaled by `pageSize`).
  4. The same route serves the amendment change list (Point 26) and, until the figures endpoint exists, a job's figures (Point 17, interim).
- **How to check it is done:** click View on a DPS row → the PDF opens at the right page with the sentence highlighted. In the browser's network tab, no request goes to `:8765` and no DPS token is visible.

---

## CTS Point 16 — The Job Row Has No File Fingerprint, and `doc_id` Meaning Is Not Agreed (`A5 / C9`, `D1`)

- **Owner:** CTS Developer (+ DPS Team agrees the column)
- **Meeting rules:** `A5 / C9`: `document_location` is a local path. `D1 / A2`: CTS creates the job row with `PENDING`;
  DPS picks it up. DPS has database access **only to `cov_document_job`** (owner, 13 Dec).
- **Simple Example:**
  - Before reading a file, DPS must prove it is the file the user uploaded, by comparing its SHA-256 fingerprint with the one CTS recorded at upload (`cov_document_upload.sha256`).
  - Today DPS reads that value from `cov_document_upload`. With access to **only** `cov_document_job`, that read is refused, so **no file is ever verified** (DPS bug file point 6).
  - Even with access, `cov_document_upload` has two ids (`id` and `document_version_id`), and nothing says which one CTS puts into `cov_document_job.doc_id`. CTS's own DPS code uses `document_version_id` (`DocumentProcessingService.java` line `103`, `DpsSubmission.versionId`), so the lookup would find no row.
  - Risk: a replaced or wrong file on disk is processed as if it were the user's document, and the wrong covenants go into the CP's record.
- **What CTS already does right:** at upload it computes the SHA-256 (`CS/service/DocumentUploadService.java` line `68`), stores it as `NOT NULL` (`CS/entity/DocumentUpload.java` line `37`), and on the old direct route sends it to DPS with the job (`CS/service/dps/DpsClient.java` lines `88–103`, `document.sha256`). The job-table route has to do the same.
- **Standard practice:** A file's checksum travels with the job, and the receiver always checks it before use. If the check cannot run, the job stops.
- **Type of change:** Database change (one column + foreign key) + fill it when the job is created.
- **Why Fix It:** standard practice is that the fingerprint travels with the job and the receiver always checks it. The job row is the only place DPS can read.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | The file on disk is replaced after upload | DPS reads the wrong document and sends **another loan's covenants into this CP** |
  | DPS has access to the job table only | It cannot read the fingerprint, so **no file is ever checked** |
  | CTS puts `document_version_id` into `doc_id` | The lookup finds nothing and the check is skipped |

- **Technical Location (proof):**
  - `CS/../resources/db/migration/V16__cov_document_job.sql`: columns `job_id, doc_id, document_location, cp_id, status, type_of_job, created_at, updated_at`. No fingerprint, and `doc_id` (line `3`) has no foreign key.
  - `CS/entity/DocumentUpload.java` lines `14–26`: both `id` and `document_version_id`.
  - `dps-v4/src/dps_v2/cts/bridge.py` lines `631–638`: `SELECT sha256 FROM cov_document_upload WHERE id = :d`, which fails with one-table access.
- **What the developer must do (step by step):**
  1. **New migration:** `ALTER TABLE cov_document_job ADD COLUMN doc_sha256 CHAR(64) NOT NULL` (lower-case hex, 64 characters). For existing rows, fill it from `cov_document_upload` before making it `NOT NULL`.
  2. **When creating the job row (CTS Point 5, step 1):** copy `cov_document_upload.sha256` into `doc_sha256`, in the same transaction that inserts the row.
  3. **Agree `doc_id = cov_document_upload.id`** and add `FOREIGN KEY (doc_id) REFERENCES cov_document_upload(id)`.
  4. **Never change the file after the job is created:** a re-upload saves a new file and creates a new job; it does not overwrite the path of a job that is `PENDING` or `IN_PROGRESS`.
  5. **Test:** create a job → `doc_sha256` equals the uploaded file's SHA-256; replace the file on disk → DPS fails the job with "SHA-256 differs".

---

## CTS Point 17 — Certificate and Statement Figures Have No Place in CTS (`A2`, `O8`)

- **Owner:** Architect confirms → CTS Developer builds (full decision text: `ARCHITECT-DECISIONS-NEEDED.md` point 3)
- **Meeting rules:** `A2`: monitoring figures go to **a separate endpoint**, not the covenant endpoint. `O8`: who builds
  it and when. `B13 / B16`: at most 50 items per call.
- **Simple Example:** DPS reads a compliance certificate correctly, for example *"DSCR = 1.62 on 30 June 2025"*, page 2.
  CTS has no endpoint and no table for figures, so the figure never reaches CTS. Worse, the address DPS tries
  (`/staging-values`) answers `500` instead of `404` (Point 2), so the **certificate job ends `ERROR`**.
- **Standard practice:** One API and one table per kind of data. A measured figure is not a rule, so it gets its own endpoint, built the same way as the covenant callback.
- **Type of change:** New API + new table (after the Architect confirms the spec).
- **Why the existing `cov_staging_value` table does not fit (proof: `CS/../resources/db/migration/V4__staging_value.sql`
  lines `15–25`):**
  - it requires `data_source_table_id`, and there is no "DPS" data source;
  - it requires `as_of_date`, but some statements print no date (DPS then sends `asOfDate = null`);
  - its `item_code` must be a CTS measure code, not a DPS metric code;
  - its loader deletes and re-inserts all rows for a (table, entity, date), which would wipe DPS figures.
- **Why not the covenant API:** a figure has no frequency or dates, so DPS would have to invent them (breaks `D3`), and
  "DSCR = 1.62" would appear as a fake covenant.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | A compliance certificate is uploaded | CTS has nowhere to store the figures; the job ends `ERROR` (Point 2) |
  | Someone pushes figures through the covenant API | "DSCR = 1.62" appears as a fake covenant; if approved, CTS monitors a rule that does not exist |
  | Figures are put into the existing `cov_staging_value` | Its loader deletes and re-inserts rows and can wipe DPS figures |

- **What the developer must do (step by step):**
  - **Now (interim, Architect point 3, step A):**
    1. Answer `404` for addresses that do not exist (Point 2). Certificate jobs then stop failing.
    2. The review screen shows a job's figures by reading them from DPS through the proxy (Point 15). DPS sets `CTS_PROPOSED_APIS=0` meanwhile.
  - **Final (Architect point 3, step B), once the Architect confirms the spec:**
    1. Build `POST /api/v1/document-jobs/{jobId}/staging-values` **[PROPOSED API: built in CTS: NO; built in DPS: yes (DPS already sends it); confirm with CTS developer and Architect]**, same pattern as the covenant callback: bearer token, at most 50 items (Point 23), upsert by the item `key`, answers `200` / `400` / `404` / `409` (finished job, Point 18).
    2. Item fields (what DPS already builds): `key`, `metric`, `valueExact`, `asOfDate` (nullable), `currency` (nullable), `scale`, `page`, `quote`, `needsCheck`, `checkReasons`, `evidenceId`. Answer: `{"jobId", "createdCount", "updatedCount"}`.
    3. Store them in a new table `cov_dps_staging_value` (`job_id`, `cp_id`, `item_key`, `metric`, `value_exact`, `currency`, `scale`, nullable `as_of_date`, `page`, `quote`, `needs_check`, `evidence_id`), unique on (`cp_id`, `item_key`).
    4. Add a review step that maps each DPS metric to a CTS measure before the figure feeds an assessment.
    5. DPS then turns the endpoint back on and replays stored figures of earlier jobs, so no certificate is uploaded again.
- **How to check it is done:** now: a certificate job ends `COMPLETED` and its figures show on the review screen through the proxy. Final: a certificate with 90 figures arrives in 2 calls (50 + 40) and `cov_dps_staging_value` holds 90 rows; sending it again updates the same rows.

---

## CTS Point 18 — Callback Accepts Rows for Jobs Already `COMPLETED` or `ERROR` (`A9 / C9`)

- **Owner:** CTS Developer
- **Meeting rule (`A9 / C9`):** *"DPS sets COMPLETED only after the callback API answered with success."* Rows arriving after that are not part of the agreed flow.
- **Simple Example:** a DPS worker freezes. After 5 minutes another worker takes the job over and finishes it
  (`COMPLETED`). The first worker wakes up and posts its old batch. CTS accepts it, because it only checks that the job
  exists and the `cpId` matches. DPS has its own guard against this, but CTS has no second line of defence, and a manual
  replay or a test script can also write into a finished job.
- **Standard practice:** Once a job is finished, its results are frozen. Late or repeated calls for that job are refused with `409 Conflict`.
- **Type of change:** Code change (one status check).
- **Why Fix It:** results of a finished job must not change after it finished.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | A frozen DPS worker wakes up after its job was finished by another worker | It writes old rows into a finished job |
  | A test script or manual replay posts to an old job | Results of a completed, reviewed job change afterwards |
  | The reviewer already approved the job | What they approved is no longer what is stored |

- **Technical Location (proof):** `CS/service/IntermediateCovenantService.java` lines `31–38`.
- **What the developer must do (step by step):** in `CS/service/IntermediateCovenantService.java`, right after the job is loaded (lines `31–38`), add:
  ```java
  if (!"IN_PROGRESS".equalsIgnoreCase(job.getStatus())) {
      throw new ResponseStatusException(HttpStatus.CONFLICT, "Document job is not in progress: " + job.getStatus());
  }
  ```
  With Point 2 fixed, this answers `409`.
- **How to check it is done:** set a job to `COMPLETED` and post one covenant to it → `409`, and no row is saved. A job in `IN_PROGRESS` still answers `200`.

---

## CTS Point 19 — No Password Check at Upload, Though Agreed (`A6`, Wakad 2 03:34)

- **Owner:** CTS Developer
- **Meeting rule (password, Wakad 2 03:34–04:03):** *"The upload screen should check for a password at upload ('small check')."*
- **Simple Example:** a banker uploads a password-protected PDF. CTS says "Upload OK" and creates the job. Minutes
  later DPS ends it with `ERROR: The file is password-protected`. The meeting agreed the upload screen should catch this
  at once ("small check").
- **Standard practice:** Check what you can at upload time, so the user gets an instant, clear message instead of a failed job minutes later.
- **Type of change:** Code change in upload (a few lines, PDFBox library already common in Java).
- **Why Fix It:** an instant message is better than a failed job minutes later.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | A banker uploads a password-protected PDF | CTS says "Upload OK"; minutes later the job fails |
  | The banker has left the screen | They find out much later and must start again |
  | Many locked PDFs are uploaded | DPS capacity is wasted on files that can never be read |

- **Technical Location (proof):** `CS/service/DocumentUploadService.java` lines `53–112` check only size, extension and
  SHA-256. There is no encryption check anywhere in `covenant-service/src/main/java`.
- **What the developer must do (step by step):**
  1. Add the PDF library to `covenant-service/pom.xml` if it is not there yet: `org.apache.pdfbox:pdfbox` (version 3.x).
  2. In `CS/service/DocumentUploadService.java` (`upload`, after the extension check, around line `66`), for `.pdf` files:
     ```java
     if ("pdf".equals(extension)) {
         try (PDDocument ignored = Loader.loadPDF(content)) {
             // opens fine: not password-protected
         } catch (InvalidPasswordException e) {
             throw new ResponseStatusException(HttpStatus.BAD_REQUEST,
                     "This PDF is password-protected; please upload an unlocked copy");
         } catch (IOException e) {
             throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "This PDF is damaged and cannot be opened");
         }
     }
     ```
  3. No job is created when the check fails, and the screen shows the message at once.
- **How to check it is done:** upload a password-protected PDF → instant `400` with that message and no row in `cov_document_job`. A normal PDF uploads as before.

---

## CTS Point 20 — Only Onboarding Can Be Uploaded: No Amendment or Monitoring Job From the UI (`A7 / O5`)

- **Owner:** UI + CTS Developer
- **Meeting rule (`A7`, `O5`, `F4` in the PRD):** job types `ONBOARDING`, `AMENDMENT`, `MONITORING` (or `ASSESSMENT`), set by Core in `type_of_job`.
- **Simple Example:**
  - The only DPS upload button is **"Financial document upload"** inside the onboarding wizard.
  - There is no way to say "this is an **amendment**" or "this is a **compliance certificate**".
  - Certificates uploaded under Monitoring → Attachments go to the normal attachment store and never reach DPS.
  - So even after Point 5 is fixed, every job would be `ONBOARDING`, and DPS's amendment and certificate flows would never run.
- **Standard practice:** The user says what kind of document it is when uploading, so the right processing runs.
- **Type of change:** Screen change + the job row carries the type.
- **Why Fix It:** `type_of_job` (`ONBOARDING`, `AMENDMENT`, `MONITORING`) is part of the agreed contract.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | A banker uploads an amendment | It is processed as a new loan agreement (onboarding); changes are not detected |
  | A banker uploads a compliance certificate | It goes to attachments and **never reaches DPS** |
  | DPS's amendment and certificate flows | Never run, although they are built |

- **Technical Location (proof):**
  - `frontend/src/pages/onboarding/CpOnboardingWizard.tsx` lines `609–624` (the only upload button).
  - `frontend/src/pages/monitoring/attachments.tsx` lines `33` and `84` (attachments, not DPS jobs).
  - No frontend file uses `type_of_job` or `document-jobs`.
- **What the developer must do (step by step):**
  1. **Screen:** on the upload dialog add a required choice "Document type": **Loan agreement (Onboarding)**, **Amendment / waiver**, **Compliance certificate / financial statement (Monitoring)**.
  2. **Upload API** (today's upload address is the old one, **[OLD API: built in CTS: yes, built 30 Nov for the old DPS (calls `:9400`, fails with `500`); not from the 9–10 Dec meeting; built in DPS: not involved; confirm with CTS developer and Architect]**; the same rule applies to whichever upload address CTS confirms): accept it as a form field `jobType` with the values `ONBOARDING`, `AMENDMENT` or `MONITORING` (`MONITORING` is the official value; DPS also accepts `ASSESSMENT`). Any other value → `400`.
     ```
     POST /api/v1/credit-proposals/{cpId}/document-upload   (multipart: file, jobType=AMENDMENT)
     200 → {"jobId":"j-778","status":"PENDING"}
     ```
  3. **Job row:** write it into `cov_document_job.type_of_job` (Point 5, step 1).
  4. **Monitoring screen:** uploading a compliance certificate there also creates a `MONITORING` job (not only an attachment).
- **How to check it is done:** upload one file of each type → three job rows with `ONBOARDING`, `AMENDMENT` and `MONITORING`; DPS runs the matching flow for each.

---

## CTS Point 21 — Duplicate-Upload Lock Is Only a Button Spinner (`C4 / C33`)

- **Owner:** UI + CTS Developer
- **Meeting rule (`C4 / C33`):** *"The UI blocks re-upload while the job is in progress. The same document may be uploaded again after the job is completed."*
- **Simple Example:** the agreed rule is *"block re-upload while the job is in progress"*. Today the button is only
  disabled while the file is being sent (a few seconds). As soon as the upload returns, the user can upload the same
  PDF again while DPS is still reading the first one. The result is two jobs and two sets of covenants.
- **Standard practice:** The server, not only the button, prevents duplicate work: a second identical request while the first is running gets `409`.
- **Type of change:** Code change in upload + screen change.
- **Why Fix It:** it causes duplicate work and duplicate covenants for the reviewer.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | A user clicks upload twice on the same PDF | Two jobs run and the reviewer gets every covenant twice |
  | The user reloads the page and uploads again | The button lock is gone; CTS accepts the duplicate |
  | Bulk upload of many files | Duplicates multiply DPS work and AI cost |

- **Technical Location (proof):**
  - `frontend/src/pages/onboarding/CpOnboardingWizard.tsx` line `613`: `loading={uploadDocumentMutation.isPending}`.
  - `CS/service/DocumentUploadService.java` lines `53–112`: no check for an existing job.
- **What the developer must do (step by step):**
  1. **Backend** (upload, before creating the job): if a job already exists for the same `cp_id` and the same file fingerprint (`doc_sha256`, Point 16) with status `PENDING` or `IN_PROGRESS`, answer:
     ```
     409 → {"code":"JOB_ALREADY_RUNNING","message":"This document is already being processed (job j-777)"}
     ```
     Repository method, for example: `existsByCpIdAndDocSha256AndStatusIn(cpId, sha256, List.of("PENDING", "IN_PROGRESS"))`.
  2. **Screen:** disable the upload button while the CP's latest job is `PENDING` or `IN_PROGRESS`, and show "Processing… (40% - Extracting)".
  3. After the job is `COMPLETED` or `ERROR`, the same file may be uploaded again (`C4 / C33`).
- **How to check it is done:** upload a PDF and, while it is processing, upload it again (or call the API directly) → `409`. After the first job completes → the second upload is accepted.

---

## CTS Point 22 — No Screen for Missing Dates, "Please Check" Reasons or Formula Failures (`D3 / B11 / B2 / U4 / B4`)

- **Owner:** UI
- **Meeting rule (`D3 / B11`, `B2 / U4`, `B4`):** *"The UI makes the user confirm [dates]"*; the flag *"tells the reviewer where to look first"*; on failed validation *"the screen shows 'failed' and the user fixes it by hand"*.
- **Simple Example:** after Point 1 is fixed, DPS rows may arrive with no `startDate`. The meeting agreed that *"the UI
  makes the user confirm them"*. There is no such screen. There is also no place that shows DPS's
  **"please check" reasons**, for example *"currency symbol `$` not defined in the document"*, or a **formula validation
  failure**. A reviewer cannot tell which rows need attention first.
- **Standard practice:** Data that needs a person's attention is clearly marked on screen with the reason, and required fields must be filled before approval.
- **Type of change:** Screen changes.
- **Why Fix It:** the human review (`B2`) depends on showing the reviewer what to look at.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | A DPS row has no start date | The reviewer may publish it without noticing |
  | DPS flags a row "currency not stated in the document" | The reviewer never sees the reason and approves it as correct |
  | A formula fails CTS's check | Publish fails with a technical error and no explanation |

- **Technical Location (proof):** no frontend file references `needsCheck`, `checkReasons`, `evidenceId` or `covenant-evidence`.
- **What the developer must do (step by step):** on the review list (rows from `GET /api/v1/document-jobs/{jobId}/intermediate-covenants` **[PROPOSED API: built in CTS: NO (read API); built in DPS: not involved; confirm with CTS developer and Architect]**, Point 13):
  1. **Flag column:** rows with `needsCheck = true` (inside `snapshotJson`) get a yellow "Please check" badge and are sorted to the top.
  2. **Reasons:** clicking the badge shows `checkReasons` from the evidence (through the proxy, Point 15), for example *"currency symbol `$` not defined in the document"* or *"page 84 could not be read"*.
  3. **Missing dates:** empty date fields are red and required; Publish stays disabled until they are filled.
  4. **Formula check:** at Publish, show CTS's own formula-check result per row; if it fails, the user maps the formula to a CTS measure (Point 14). DPS does not check formulas.
- **How to check it is done:** open a job with flagged rows and empty dates → flagged rows on top with their reasons; Publish is blocked until every empty date is filled.

---

## CTS Point 23 — CTS Does Not Enforce the 50-Items-Per-Call Limit (`B13 / B16`)

- **Owner:** CTS Developer (safety net; DPS's own splitting is DPS bug file point 7)
- **Meeting rule (`B13 / B16`, confirmed 13 Dec):** *"Up to 50 items per call, for everything DPS sends to CTS: covenants
  and extracted monitoring figures. More than 50: split into several calls."*
- **Simple Example:** DPS splits covenants into calls of at most 50. But if any sender makes a mistake (a DPS setting
  raised to 500, a future client, a test script), CTS today accepts a call with **5,000 covenants** in one transaction:
  slow, memory-heavy, and against the agreed rule.
- **Who does what:**

  | Side | Work |
  |---|---|
  | DPS | **Send** at most 50 per call, covenants and figures (DPS point 7) |
  | CTS | **Refuse** any call with more than 50 items (this point) |

- **Standard practice:** The receiver enforces its own limits, so no sender can overload it, and documents them in the API description.
- **Type of change:** One annotation on the request + documentation.
- **Why Fix It:** standard practice is that the receiver enforces its own limit, so no sender can overload it. DPS works
  without this check, but it protects CTS and makes the rule visible in the API.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | A DPS setting is wrongly raised to 500 items per call | CTS accepts a huge request in one transaction: slow, memory-heavy |
  | A test script sends 5,000 rows | CTS may run out of memory or lock the table for a long time |
  | A future sender does not know the limit | Nothing in the API tells them |

- **Technical Location (proof):**
  - `CS/dto/UpsertIntermediateCovenantsRequest.java`: `@NotNull @NotEmpty List<@Valid Item> items`, with **no** `@Size(max = 50)`.
  - `CS/controller/DocumentJobController.java` line `32` and `CS/service/IntermediateCovenantService.java`: no size check.
- **What the developer must do (step by step):**
  1. Add `@Size(max = 50)` on `items` in `UpsertIntermediateCovenantsRequest`, so a larger call gets `400` with the message *"at most 50 items per call"* (not `500`; see Point 2).
  2. Apply the same limit to the figures endpoint when it is built (`/staging-values`, Point 17).
  3. Write the limit in the API documentation (Swagger), so every sender knows it.
  4. Test: 50 items → saved; 51 items → `400` with that message, and nothing saved.

---

## CTS Point 24 — No Screen for "No Covenants Found" / "No Figures Found" (`O11 / B17`)

- **Owner:** UI (+ CTS Developer for the job-status read, Point 5)
- **Meeting rule (`O11`, `B17`):** when DPS finds nothing, it sets the job `COMPLETED` and writes the reason in
  `error_message`; open point `O11` asked what the screen then offers. Recommendation agreed in the DPS bug file (point 1c).
- **Simple Example:** a user uploads a board resolution by mistake. DPS ends the job `COMPLETED` with
  *"No covenants found in this document"* (sometimes with a reason, for example *"… Reason: changes use
  strike-through/underline marks"*). Today the CTS screen shows nothing at all, so the user does not know whether the
  job worked, failed, or is still running.
- **Standard practice:** An empty result is never a blank screen: show what happened and offer the next step.
- **Type of change:** Screen change (reuse existing buttons).
- **Why Fix It:** an empty result must be explained, and the user needs a next step.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | A user uploads a document with no covenants | The screen stays empty; the user does not know if it worked, failed or is still running |
  | DPS gives a reason ("strike-through marks") | The user never sees it |
  | The user wants to add covenants by hand | They are not shown the buttons that already exist |

- **Technical Location (proof):** DPS writes the text (`dps-v4/src/dps_v2/cts/bridge.py` line `625`, `nothing_found`).
  The onboarding screen already has the buttons **"Add from library"** and **"Add custom covenant"**
  (`frontend/src/pages/onboarding/CpOnboardingWizard.tsx`, around lines `600–608`). No screen reads `error_message`.
- **What the developer must do (step by step):**
  1. When the job is `COMPLETED` and no rows came back, show DPS's message exactly as written, including the reason.
  2. Below it, highlight the existing **"Add from library"** and **"Add custom covenant"** buttons.
  3. Add an **"Upload a different document"** button.
  4. For monitoring jobs (*"No figures found in this document"*): show the message, a manual-entry option for the figures, and re-upload.
- **How to check it is done:** upload a document without covenants → the screen shows DPS's message, the two existing buttons and "Upload a different document".

---

## CTS Point 25 — Rows From a Failed Job Stay in CTS (`A6` "No Partial Result")

- **Owner:** CTS Developer (DPS side: DPS bug file point 3)
- **Meeting rule (`A6`, `A9`):** *"No partial result. A job is either COMPLETED or ERROR."*
- **Simple Example:** an agreement has 120 covenants, so DPS sends 3 batches (50 + 50 + 20). Batch 1 is saved; batch 2
  is refused because one row is bad. DPS correctly ends the job `ERROR`, but the 50 rows of batch 1 **stay** in
  `cov_applied_covenant_intermediate`. The user sees "ERROR" and also 50 half-delivered covenants.
- **Who does what:**

  | Side | Work |
  |---|---|
  | DPS | Check every row of every batch before sending the first one, so a refusal is rare (DPS point 3) |
  | CTS | When a job ends `ERROR`, remove or hide that job's rows (this point) |

- **Standard practice:** "All or nothing": a job either delivers its full result or nothing is shown. Results of a failed job are removed or hidden.
- **Type of change:** Code change (clean-up when a job becomes `ERROR`) + uses the column from Point 13.
- **Why Fix It:** DPS cannot delete rows in CTS (it has no delete API and only job-table access). Only CTS can keep the
  "COMPLETED or ERROR, never half" rule true.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | Batch 1 of 3 is saved, batch 2 is refused | The job shows `ERROR` but 50 half-delivered covenants stay in the review list |
  | The reviewer approves those 50 | An incomplete set of covenants goes live |
  | The document is uploaded again | The old half rows and the new rows mix |

- **Technical Location (proof):** `cov_applied_covenant_intermediate` has no `job_id` (Point 13), so CTS cannot even tell
  which rows belong to the failed job; `CS/service/IntermediateCovenantService.java` has no clean-up.
- **What the developer must do (step by step):**
  1. Add `job_id` to the intermediate table (Point 13).
  2. Add a small scheduled clean-up in covenant-service (runs every minute):
     ```java
     @Scheduled(fixedDelay = 60_000)
     @Transactional
     public void removeRowsOfFailedJobs() {
         List<String> failed = documentJobRepository.findJobIdsByStatus("ERROR");
         if (!failed.isEmpty()) {
             intermediateRepository.deleteByJobIdIn(failed);   // or set a "hidden" flag instead of deleting
         }
     }
     ```
  3. The review screen loads rows only for jobs whose status is `COMPLETED`.
- **How to check it is done:** send batch 1 of a job, then set the job to `ERROR` → within a minute no row of that job is left (or visible), and the review screen shows nothing for it.

---

## CTS Point 26 — No Review Screen for Amendment Changes (`B3 / A1`, `B18`)

- **Owner:** UI + CTS Developer (DPS side: DPS bug file point 8)
- **Meeting rules:** `B3`: *"DPS only extracts; CTS maker-checker applies the change."* Work list item 10: *"every
  amendment change sent as found (UPDATE, DELETE, WAIVE, ADD with section, old and new wording, effective date, waived
  period, page, sentence)"*. `B18`: CTS keeps history (Type 2, Point 6).
- **Scope agreed 13 Dec (owner):** DPS has **no access** to the covenants already in CTS. It only extracts what the
  amendment document says. **Comparing with the current covenant is CTS's job.**
- **Simple Example:** an amendment says *"Section 7.11 is amended so that the Leverage Ratio shall not exceed 4.00"*,
  without printing the old value. DPS sends the change: `operation = UPDATE`, `section = 7.11`, `new = 4.00`,
  `old = empty` (the document does not state it). CTS already holds *"Leverage ≤ 3.50"* for this CP. The reviewer should
  see **"3.50 (from CTS) → 4.00 (from the amendment)"**, approve it, and CTS keeps 3.50 as history. Today there is no
  screen for this at all, so amendment results cannot be reviewed or applied.
- **Where the change data is:** each amendment row's evidence (read through the View proxy, Point 15) carries a
  `changes` list: `operation` (`UPDATE` / `DELETE` / `WAIVE` / `ADD`), `section`, `old`, `new`, `effectiveDate`,
  `waivedPeriod`, `page`, `quote` (`dps-v4/src/dps_v2/cts/payload.py` lines `365–389`, `_change_detail`), and the row
  status (`ACTIVE`, `SUSPENDED` = waived, `EXPIRED` = deleted).
- **Standard practice:** The system that holds the live records compares and applies changes (maker-checker). The extracting system only reports what the document says.
- **Type of change:** New review screen + apply logic (uses Type 2 from Point 6).
- **Why Fix It:** without this screen, amendments, waivers and deletions never reach the live covenants.
- **What goes wrong if it is not fixed:**

  | Situation | What happens |
  |---|---|
  | An amendment changes a limit | Nobody sees "3.50 → 4.00"; the change is never applied |
  | A waiver is signed | The covenant is still tested and a false breach is raised |
  | A covenant is deleted by amendment | CTS keeps monitoring a rule that no longer exists |

- **What the developer must do (step by step):**
  1. **Amendment review list:** for an `AMENDMENT` job, show one line per change with operation, section, old, new, effective date and waived period, plus the View button.
  2. **Old value from CTS:** find the current covenant of this CP by section (and `dpsKey` when it matches) and show its value next to DPS's `new`. When DPS's `old` is filled (the document printed it) and differs from CTS's value, mark the line for attention.
  3. **Apply on approval (maker-checker):** `UPDATE` → Type 2 (old row inactive, new row active, Point 6); `DELETE` → old row inactive; `WAIVE` → mark the covenant waived for the waived period; `ADD` → new covenant through the normal publish path (Point 14).
  4. **Waived period format:** agree with DPS whether `waivedPeriod` stays a single date or becomes `{from, to}` for printed ranges. Until agreed, DPS sends the end date and keeps the full range in the evidence quote (DPS point 8, step 4).
  5. **No match found:** if no current covenant matches the section, show the change as "not found in CTS, please link" instead of dropping it.
  6. Test: the Enhabit waiver gives one `WAIVE` line for 6.10(a) and 6.10(b) dated 30 Sep 2023; approving it marks those covenants waived for that date.
