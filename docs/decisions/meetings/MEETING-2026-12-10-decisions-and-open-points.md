# DPS ↔ CTS: decisions from the meetings of 9–10 Dec 2026 and the points still open

Sources (all checked against each other):

- Meeting notes, 09/12/2026 (covenantId, onboardingStatus, thresholdSource).
- CTS developer's API mail, 10 Dec 2026 (login API, intermediate-covenants callback, `error_message` column).
- Owner's notes typed into the Topic column of the questions workbook (copy "DPS-questions-for-CTS-developer-and-architect 1.xlsx").
- Recording "Wakad 2" (5 min) and recording "Standard recording 3" (29 min). Both were transcribed offline on the laptop. Some lines are unclear in the transcript; those points are marked **(confirm)**.

The rows the owner marked in red in the workbook are kept as they are (still open, not covered here unless the recording answered them; see section 4).

---

## 1. Decided: what DPS will do

| ID | Topic | Decision | Source | DPS change needed |
|---|---|---|---|---|
| D1 / A2 | Status of a new job | Core writes `PENDING` when it creates the row. Only DPS writes `IN_PROGRESS`, `COMPLETED` and `ERROR`. One owner per status, so nothing conflicts. | Wakad 2 (00:16), owner | None: DPS already picks up `PENDING`. |
| A9 / C9 | Who sets COMPLETED | DPS. DPS sets `COMPLETED` **only after** the callback API answered with success. | Rec 3 (00:43) | None: already so. |
| D2 / A1 | covenantId | DPS does not send it. Covenant Service generates it during save. | Notes 09/12 | Remove `covenantId` from the payload. |
| — | onboardingStatus | DPS does not send it. Default `ACTIVE` on save. | Notes 09/12 | Remove `onboardingStatus`. |
| D11 / B7 | thresholdSource | DPS does not send it. Covenant Service applies its own default. | Notes 09/12 | Remove `thresholdSource`. |
| B10 / C20 | cronExpression | CTS decides the test day. DPS leaves it empty. | Rec 3 (17:17), Excel | Stop filling `cronExpression`. |
| D3 / B11 | Dates | Not mandatory in the API. DPS sends only the dates the document states. The UI makes the user confirm them. | Rec 3 (17:24–17:57), Excel "not man(datory)" | Never invent a date; leave empty when not stated. |
| D6 / A3 / C8 | Reason for an error | `error_message` column now exists in `cov_document_job`. DPS fills it when it sets `ERROR`. | API mail, Wakad 2 (00:51) | Already supported (DPS writes it when the column exists). |
| A5 / C9 | Where the file is | `document_location` is a local path for now. SharePoint comes later, when a client needs it. | Wakad 2 (01:35), Excel "local" | None now. |
| A6 | Partial result | **No partial result.** A job is either `COMPLETED` or `ERROR`. A password-protected or unreadable file ends in `ERROR` with a clear reason (e.g. "unreadable, please upload a new file"). A network or service failure is retried later. | Wakad 2 (02:31–05:00) | Changes the round-1 answer ("COMPLETED + reason"). See open point O7. |
| — | Password-protected files | The upload screen should check for a password at upload ("small check"). CTS cannot store passwords. | Wakad 2 (03:34–04:03) | DPS keeps its own check and ends in `ERROR` with a reason. |
| B15 / D5 | Retries | Retry 3 times with exponential back-off, then `ERROR` with a message to the user. Normal back-off: 10 s, 20 s, 40 s. Must be **configurable**. | Rec 3 (01:06–02:10) | Today DPS waits 60/120/300/600 s. Change to 10/20/40 s, 3 tries, from settings. |
| C3 | Heartbeat | DPS updates `updated_at` every 30 s while it works. Accepted. | Rec 3 (02:17–02:56) | None. |
| **new** | Progress for the screen | While the job is `IN_PROGRESS`, DPS writes a progress text into `error_message`, e.g. "Processing 30% completed". The UI shows it when the user refreshes (no auto-refresh). `PENDING`: the UI ignores the column. `IN_PROGRESS` with empty column: UI shows "document extraction is in progress". | Rec 3 (03:04–04:38), Excel C10 "10-20 % completion" | **New work:** write progress % with the heartbeat. |
| D4 / U2 / B1 | Evidence for the View button | DPS stores the evidence (page, pageSize, boxes, quote, section, sha256) in **its own table** in the DPS database (a third DPS table). In the callback DPS sends **only an ID** to that row. The UI team reads the evidence by that ID. Later CTS will add a mapping between the published covenant and the DPS evidence row. | Rec 3 (04:50–08:07), owner | **New work:** evidence table + send its ID. snapshotJson stays small (solves the 4000-character limit). |
| U1 | View button | The UI team (Hitendra Kalyan Kasar) opens the file with a PDF viewer library in the browser and highlights the sentence in yellow. | Owner | None for DPS beyond the evidence table. |
| B2 / U4 | "Please check" | Every extracted covenant is reviewed by a human before it is applied, whatever the confidence (even 1.0). Nothing goes into the main covenant tables without human approval. The flag only tells the reviewer where to look first. | Rec 3 (08:14–09:33) | Keep sending `needs_check` and reasons. |
| B3 / A1 / R1–R2 | Step-down thresholds and amendments | DPS only extracts. Maker-checker already exists in CTS: reducing or changing a covenant goes to approval. An amended agreement is not always uploaded; when it is, DPS extracts it. Architect: "you don't need to worry about it". | Rec 3 (09:34–11:23), Excel "amm - leave it just extract" | Keep: DPS extracts changes into `snapshotJson.changes`. |
| B4 | Names in conditionExpression | **Updated 13 Dec 2026 (owner decisions):** No name list. In `conditionExpression` DPS sends **its own standard metric code** with the operator and value (for example `TOTAL_DEBT_TO_EBITDA <= 3.75`). The covenant's **name as printed in the document** (for example "Consolidated Leverage Ratio") is kept word for word in the evidence row (`term`) and shown by the View button. **DPS only extracts what the document says; it does not call CTS's formula-validation API** (owner, 13 Dec). CTS checks formulas itself at Publish, and the user maps a failed formula to the right CTS measure by hand. *(Replaces the earlier wording "DPS sends the names as written" and "DPS should call the validate API for each covenant".)* | Rec 3 (11:30–14:05), Excel "Hitendra needs to take care - manually"; owner 13 Dec 2026 | None: DPS already does this (no validate call). |
| B5 / B6 | conditionType and classification | `conditionType`: set from the loan agreement (`PRECEDENT` for conditions precedent, else `SUBSEQUENT`). `classification`: **updated 13 Dec 2026 (owner decision):** DPS always sends `EXTERNAL`, because every covenant in a loan document is imposed by the lender (CTS's own definition: *"EXTERNAL = imposed by an external party, INTERNAL = set internally"*, `CovenantClassification.java`). `INTERNAL` covenants are the bank's own and never appear in loan documents; the user adds or changes them in CTS with the existing External/Internal dropdown on the onboarding screen. | Rec 3 (14:06–14:53), Excel "loan doc need to follow"; owner 13 Dec 2026 | None: DPS already does this. |
| B9 | frequency | Values taken from the document. | Excel C19 | None. |
| B12 | Non-financial covenants | Send all: financial and non-financial. | Rec 3 (18:13–18:31), Excel "all" | None. |
| B13 / B16 | Size of one call | **Up to 50 items per call, for everything DPS sends to CTS:** covenants (`intermediate-covenants`) **and** extracted monitoring figures (`staging-values`, `O8`). More than 50: split into several calls. *(Architect, confirmed by the owner on 13 Dec 2026: the 50 limit applies to all extracted items, not only covenants.)* | Rec 3 (18:37–19:04), Excel "50 per batch" | Covenants: done (`BATCH = 50`). Figures: still sent in one call; must be split into batches of 50 (DPS bug file point 7). |
| B14 | Sending again after a network error | Yes, send again. | Rec 3 (19:17–19:46) | None. |
| B15 | Success answer and error codes | Success = HTTP 200. Errors must carry the right code (400, 404, 422). Hitendra takes care of it. | Rec 3 (19:50–20:47), Excel | None once CTS returns 4xx. |
| B17 | No covenants found | Job `COMPLETED`, with the message "No covenants found" in `error_message`. No callback. | Rec 3 (21:27–21:56), Excel "message not found" | Set `COMPLETED` (not `ERROR`) with that message. |
| B18 (red) | Re-sending an existing covenant | CTS never overwrites the main table. Each save creates a new record. A published covenant is made inactive (effective today) and a new record is written ("Type 2"). This is CTS's side. | Rec 3 (22:17–23:23) | None. |
| D7 / C1 | Login | Auth is on. DPS logs in with `POST /api/v1/auth/login` and sends `Authorization: Bearer <accessToken>`. Tested by CTS in Postman. Can later move to an external identity provider (Azure, etc.). | API mail, Rec 3 (24:14–24:52) | **New work:** log in, renew the token before it expires, log in again on 401. |
| C4 / C33 | Double upload | The UI blocks re-upload while the job is in progress. The same document may be uploaded again after the job is completed. | Rec 3 (26:52–27:29), Excel | None. |
| C9 / D8 | File types | For now DPS reads what CTS uploads locally. **(confirm)** the owner's note mentions XLS, CSV and PNG; see O6. | Owner | Depends on O6. |
| R9 | Where DPS runs | Not decided. Decided when a client comes (container if the client accepts it). All DPS timings, limits and token settings must be configurable. | Rec 3 (25:26–26:47) | Keep every timing and limit in settings. |

## 2. API as given by the CTS developer (10 Dec 2026)

1. **Login** `POST http://localhost:9315/api/v1/auth/login`, body `{"username", "password"}`.
   Answer: `accessToken`, `accessTokenExpiresAt`, `refreshToken`, `refreshTokenExpiresAt`, `roles`, `userId`, `username`.
   In the sample the access token lives **15 minutes** and the refresh token **7 days**.
2. **Callback** `POST http://localhost:9315/api/v1/document-jobs/{jobId}/intermediate-covenants`,
   headers `Content-Type: application/json` and `Authorization: Bearer <accessToken>`.
   Body: `cpId` and `items` (frequency, cronExpression, startDate, endDate, snapshotJson, conditionExpression, conditionType, classification, effectiveDate, maturityDate).
   Answer: `{jobId, cpId, createdCount, updatedCount}`.
   Checks: `jobId` must exist in `cov_document_job.job_id`; `cpId` must match that job's `cp_id`.
3. **DB**: `error_message` column added to `cov_document_job`.

What DPS sends per item (implemented): `frequency`, `startDate`/`endDate`/`effectiveDate`/`maturityDate` only when stated, `conditionExpression`, `conditionType`, `classification`, and a small `snapshotJson`: `{"source":"DPS","evidenceId":"...","dpsKey":"...","needsCheck":true}`. No `covenantId`, `onboardingStatus`, `thresholdSource` or `cronExpression`.

Notes on the mail:

- The sample `cronExpression` reads `"0 0 2 1  ?"` (one field missing, probably a lost `*`). DPS leaves the field empty, so this does not matter for DPS.
- The login in the mail is the `superadmin` account. The password is kept only in the local, git-ignored `.dps\cts.env`, never in this document or in git. A separate service account for DPS is still asked (O2).

## 3. Still open, with the DPS suggestion

Each point has a suggestion, so a short "agree" is enough. DPS V2 already works with the suggested default.

| # | For | Question | DPS suggestion (and what DPS does until answered) |
|---|---|---|---|
| O1 | CTS developer | **Validate API:** URL, request body, answer and error format of the formula-validation API. Once per covenant or with a list? | **Closed 13 Dec 2026 (owner decision):** DPS will **not** call the validate API. DPS only extracts; formula checking stays in CTS (at Publish). |
| O2 | CTS developer | **Service account and refresh:** can DPS get its own account instead of `superadmin`? Is there a refresh endpoint? | A service account (e.g. `dps-service`) with only the roles the callback API needs (validate API dropped 13 Dec). Without a refresh endpoint, DPS logs in again 2 minutes before the 15-minute token expires, and once more on a 401. *Implemented.* |
| O3 | CTS developer + UI | **Evidence ID:** where in the callback, and how does the UI read it? | `snapshotJson.evidenceId` (no API change). The UI reads it from the DPS API `GET /dps/v1/covenant-evidence/{id}` (bearer token), not from the DPS database: no database password for the UI, and DPS can change its table without breaking the screen. *Implemented.* |
| O4 | CTS developer + UI | **Progress text format** in `error_message`. | **Updated 13 Dec 2026 (owner decision):** `NN% - Step` with short step words: `0% - Claimed`, `10% - Started`, `20% - Reading`, `40% - Extracting`, `70% - Checking`, `90% - Saving`. Fixed steps are honest; a smooth percentage would be invented. DPS changes its current longer texts (DPS bug file point 1a). The UI shows the text as received. |
| O5 | CTS developer | **type_of_job values:** exact spelling. Is `MONITORING` now `ASSESSMENT`? | Upper case: `ONBOARDING`, `AMENDMENT`, `MONITORING` (or `ASSESSMENT`). DPS reads any case and takes both `MONITORING` and `ASSESSMENT` as monitoring; an unknown value is `ERROR` "Unknown job type ...". *Implemented.* |
| O6 | CTS developer | **File types** allowed at upload for covenant jobs. | PDF, DOCX, XLSX, CSV for now. Images through DPS's scan lane later, once tested on real images; XLS only if a client needs it. Other types: `ERROR` "File type .png is not supported; please upload PDF, Word, Excel or CSV". *Implemented.* |
| O7 | Architect | **One unreadable page:** whole job `ERROR`, or `COMPLETED` with "please check"? | File-level problem (password, damaged, mostly unreadable): `ERROR` with the reason. One bad page in an otherwise good file: `COMPLETED` with a "please check" item naming the page. Failing a 200-page agreement for one page loses the rest, and every covenant is reviewed anyway. *Implemented this way; needs the architect's OK.* |
| O8 | Architect | **Monitoring figures (A2):** who builds the endpoint, and when is the spec ready? | `POST /api/v1/document-jobs/{jobId}/staging-values`, one row per figure (metric, value, period end, page, quote, needsCheck), batches of 50. Until it exists, DPS keeps the figures in its own database and the job message says they were not saved. *Implemented against the proposal.* |
| O9 | CTS developer | **Batch of 50** fine for the engine? | 50 now, as a setting (`DPS_CTS_BATCH`): lowered without a code change if needed. *Implemented.* |
| O10 | DPS (us) | **Parallel jobs** (needed for bulk upload). | **Updated 13 Dec 2026 (owner decision):** DPS must handle bulk uploads, so one DPS process runs several jobs at once: `DPS_JOB_SLOTS` (this build: `4`). `DPS_SINGLE_RESERVED_SLOTS` (`2`) are always kept free for single uploads, so a user uploading one document is not stuck behind a bulk upload. A burst of `DPS_BULK_THRESHOLD_DOCS` (`4`) or more jobs of one `cp_id` within 60 s goes to the bulk lane. Model calls also run in parallel inside each job. More processes or servers can be added later; the job claim is safe for several workers (fenced updates, `C3`). All three values are settings (`R9`). *Implemented.* |
| O11 | CTS developer + UI | **No covenants found:** should the UI then offer the master covenant list? | DPS sets `COMPLETED` with "No covenants found in this document" and sends nothing. What the screen offers next is a UI decision. *Implemented.* |

## 4. Red rows in the workbook (kept as they are)

A8 (id types), B6 (classification), B7 (thresholdSource), B18 (upsert overwrite), B19 (formats), C1 (database access), C5 (production address), C10 (attempts counter), R1–R5 (amendment and monitoring), R9 (where DPS runs).

The recording touched some of them. The answers are in section 1 only for the record; the rows stay red:

- B6: set from the loan agreement.
- B7: closed by the 09/12 notes.
- B18: CTS writes a new record each time ("Type 2").
- R1–R2: DPS only extracts; maker-checker in CTS.
- R9: not decided; keep everything configurable.

## 5. DPS work list after these answers (done in DPS V2, 10 Dec 2026)

| # | Work | Status |
|---|---|---|
| 1 | Payload: no `covenantId`, `onboardingStatus`, `thresholdSource`, `cronExpression`; dates only when stated; `"source": "DPS"` | Done |
| 2 | Evidence table `cov_dps_evidence` in the DPS database; its id in `snapshotJson`; `GET /dps/v1/covenant-evidence/{id}` | Done |
| 3 | Login with `/api/v1/auth/login`; log in again before the 15-minute expiry and once on a 401 | Done |
| 4 | Batch size 50 (was 100), configurable | Done |
| 5 | Retry 10 s / 20 s / 40 s, then `ERROR` with a message; configurable | Done |
| 6 | Progress text in `error_message` while `IN_PROGRESS` | Done |
| 7 | No covenants: `COMPLETED` + "No covenants found" | Done |
| 8 | Password-protected or damaged PDF: `ERROR` with a clear reason | Done |
| 9 | Call the validate API for each covenant | **Dropped 13 Dec (owner):** DPS only extracts; CTS checks formulas |
| 10 | DPS only extracts (B3 / A1 / R1-R2): no approved covenants read; every amendment change sent as found (UPDATE, DELETE, WAIVE, ADD with section, old and new wording, effective date, waived period, page, sentence); every certificate figure sent for CTS to test. The engine code that matched and tested against approved covenants was removed | Done (10-11 Dec 2026) |
| 11 | `conditionType` from the document (B5): `PRECEDENT` for conditions precedent | Done (10 Dec 2026) |
| 12 | The covenant's name as printed ("as written", B4) in the evidence row (`term`) | Done (10 Dec 2026) |

Requirements: [../PRD-DPS-V4.md](../../prd.md). Integration guide and prompt for the CTS team:
[../integration/INTEGRATION-PROMPT.md](../../integration/INTEGRATION-PROMPT.md).
