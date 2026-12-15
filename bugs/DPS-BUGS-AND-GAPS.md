# DPS V4 — Remaining Open Points for Discussion & Integration

**Inspected Build:** `C:\Users\vishw\OneDrive\Desktop\Covanent\CTS APP\dps-v4`  
**Important Note on Code Names:**
- **`src/dps_v2/cts/bridge.py` is the REAL DPS worker** — it watches CTS's `cov_document_job` table, extracts covenants and monitoring numbers, saves proof into DPS's database, and posts results to CTS. (It is **not** FakeAPI.)
- **`fake_cts_api/` (the FakeAPI test simulator) has been deleted** from `CTS APP\dps-v4` because this folder runs against the real CTS application.

---

> **API addresses:** see the "API register" at the top of `CTS-BUGS-AND-CONFLICTS.md`. Only the login, the covenant callback, the job table and the DPS View API are agreed; addresses marked **[OLD API]** or **[PROPOSED API]** must be confirmed with the CTS developer and the Architect. Each tag also says whether the address is built in CTS and in DPS today.


> **Re-verified 14 Dec 2026 (after three more audit rounds and the folder restructure).** All 9 DPS-side fixes and the
> 9 "already fixed by Antigravity" items below are still in the code, in both copies: `DPS-V4` and
> `CTS APP\corp-fulkrum-cwca-service\dps-v4` (the copy moved there on 14 Dec; the old `CTS APP\dps-v4` was removed).
> Their tests pass in both (`tests/regression/test_dps_bug_file.py`, `tests/unit/test_dps_key.py`; full suites
> 583 / 0 failed and 530 / 0 failed). Same-file re-upload was re-run live: same rows updated, no duplicates, no new
> model cost. **File paths in this document use the old layout.** New locations: `src/dps_v2/` → `src/dps/`;
> `engine/numbers.py` → `values/numbers.py`; `engine/run_doc.py` → `pipeline/run_document.py`;
> `engine/certificate.py` → `extraction/certificate.py`; `engine/resolver.py` → `rules/resolver.py`;
> `service/ratelimit.py` → `service/rate_limit.py`; `tools/check_deploy.py` → `scripts/check_deploy.py`;
> `docs/last-discussion/` → `docs/decisions/meetings/`. Line numbers have moved too. The CTS-side work listed in the
> table below is unchanged and still open.

## Executive Summary (9 Points for DPS / CTS / UI) — with How to Fix

> **Updated 13 Dec 2026.** Every point was re-checked against the decisions in
> `dps-v4\docs\last-discussion\MEETING-2026-12-10-decisions-and-open-points.md`, and each point quotes the
> **meeting rule** it is based on. All points use one layout: Owner, Meeting rule, Simple Example, Technical Location
> (proof), Why Fix It, How to Fix.
>
> **Renumbered 13 Dec:** the Architect decisions (file types, one unreadable page) and the
> certificate-figures problem (`O8`: CTS answers `500`, where figures go, the `CTS_PROPOSED_APIS` setting and the replay
> command) now live **only** in `CTS APP\ARCHITECT-DECISIONS-NEEDED.md`, so this file has no
> duplicates. Old numbers → new: 5→1, 7→2, 8→3, 9→4, 10→5, 11→6, 12→7, 13→8, 14→9; the View-button location bug is point 9.
> The former point "formula uses DPS's own metric codes" was removed on 13 Dec: the owner decided DPS keeps sending its
> own metric codes, and `B4` in the meeting file was updated to say so (the printed name stays in the evidence `term`).
> The former point "`classification` is always `EXTERNAL`" was removed on 13 Dec: that is correct by CTS's own definition
> (loan-document covenants are imposed by the lender), and `B5 / B6` in the meeting file was updated to say so. A former point about
> running 4 jobs at once was withdrawn (parallel jobs are required for bulk upload; `O10` updated).

| # | Problem (simple words) | Owner | How to fix (short; details in the point below) |
|---|---|---|---|
| 1 | **Three small confirmations (`O4`, `O5`, `O11`)** with recommendations. | CTS UI + Backend | 1a progress text `NN% - Step` with short words (`0% - Claimed`, `10% - Started`, `20% - Reading`, `40% - Extracting`, `70% - Checking`, `90% - Saving`), small DPS text change; 1b `MONITORING` is the official job type (`ASSESSMENT` still accepted); 1c on "No covenants found" show the message plus the existing "Add from library" / "Add custom covenant" buttons and re-upload. No DPS change. |
| 2 | **Step-down covenants:** DPS already sends the limit valid today, but (a) `endDate` is taken from the schedule's last row instead of today's row, so CTS does not know when the current limit expires, and (b) nothing flags the next, lower limit. | DPS | Line 532: `endDate = now_row["to"]`. After line 495: add `STEP_DOWN_NEXT: <op> <value> from <date>` and `needsCheck = true` when a later limit exists. |
| 3 | **Partial result can reach CTS (`A6`):** batch 1 saved, batch 2 refused → job `ERROR` but batch-1 rows stay. | DPS (+ CTS) | Check every batch against the CTS rules before sending the first one. CTS deletes a job's rows when the job ends `ERROR` (CTS Point 25, needs CTS Point 13). |
| 4 | **DPS re-logs in with the password every 15 minutes** although `/api/v1/auth/refresh` exists (`O2`). | DPS | Use the refresh token with `POST /api/v1/auth/refresh`, and log in again only if that fails. |
| 5 | **`dpsKey` changes when the same file is uploaded again** (41 of 66 matched live), so CTS's duplicate fix alone is not enough. | DPS | Key from section + the duty's own source sentence (financial: section + metric family + MAX/MIN), never page or AI values; running number on collision; cache AI answers; CTS upserts by `dpsKey`. Goal: zero duplicates, 100% keys match on re-upload. |
| 6 | **File fingerprint check never runs with one-table access:** DPS reads the SHA-256 from `cov_document_upload`, which it may not read, and then skips the check silently, so a replaced file is processed unverified. | DPS + CTS Dev | Read `doc_sha256` from the job row (CTS Point 16), fall back to the upload table; if no fingerprint in production, fail the job `FILE_NOT_VERIFIED`; test-only switch `DPS_REQUIRE_SHA_CHECK=false` flags every row. |
| 7 | **Figures sent in one call, not batches of 50 (`B13`):** the Architect's 50-per-call limit covers everything DPS sends, but only covenants are split; certificate and statement figures go in one call. | DPS | Split figures into chunks of 50 like covenants; cap `DPS_CTS_BATCH` at 50; give each batch a fixed id for safe retries; all-or-nothing as in point 3. CTS also refuses >50 (CTS Point 23). |
| 8 | **Amendment changes incomplete** (work list item 10), re-tested 13 Dec: waived period now filled, but `old` is always empty, restated agreements are still re-sent as hundreds of "new" rows (MUFG: 244 of 246), and redline differences are not read. | DPS | Extract only what the amendment states: rows only for clauses it changes (restated ones = no row), `old` only when printed, `new` clean, waivers list every section, read redline marks. |
| 9 | **View button highlights the wrong paragraph:** in 19% of financial covenants (23 of 121), the evidence quote and box do not contain the covenant's value (e.g. NV5 p37 highlights the "Pension Plan" definition instead of the 3.75 sentence). | DPS | Before saving, check that the value is inside the quote; if not, find the line on the page that holds the value and use its box; else mark `EVIDENCE_LOCATION_UNVERIFIED`. Row fields sent to CTS stay the same. |

**Fix status (13 Dec 2026): what DPS fixed, and what is still needed on the CTS side.** Both DPS copies
(`CTS APP\dps-v4` and `DPS-V4`) have the same code. No CTS code was changed; the CTS work is listed in
`CTS-BUGS-AND-CONFLICTS.md` (CTS Points named below).

| # | Fixed in DPS (13 Dec) | Remaining on the CTS side |
|---|---|---|
| 1a | Progress text is `0% - Claimed`, `10% - Started`, `20% - Reading`, `40% - Extracting`, `70% - Checking`, `90% - Saving` | Add the `error_message` column and show it as received (CTS Points 3, 5) |
| 1b | Nothing needed (DPS already accepts `MONITORING` and `ASSESSMENT`) | Upload writes `type_of_job` = `ONBOARDING` / `AMENDMENT` / `MONITORING` (CTS Point 20) |
| 1c | Nothing needed (DPS already writes "No covenants found …" with the reason) | "No covenants found" screen with the existing buttons and re-upload (CTS Point 24) |
| 2 | `endDate` = end of today's limit; `STEP_DOWN_NEXT` flag when a lower limit is coming | None for this point; a re-upload updates the same row only after CTS Point 4 |
| 3 | Every row of every batch is checked before the first batch is sent (bad row → `ERROR`, nothing sent) | Remove or hide a failed job's rows (CTS Point 25, needs the `job_id` column of CTS Point 13) |
| 4 | Renewal with `/api/v1/auth/refresh`; password only when needed | None required; recommended: refresh token accepted only on `/auth/refresh` (CTS Point 10) |
| 5 | Stable `dpsKey` from the document (section + metric family + direction; other duties: section + their own sentence); `#2` for two covenants that would share a key; finished answer reused for the same file | Build `covenantId` from `cpId + dpsKey` (CTS Point 4). Without it, CTS still duplicates rows |
| 6 | Fingerprint read from `cov_document_job.doc_sha256` first; missing → `ERROR FILE_NOT_VERIFIED` (fail closed); test-only switch | **Add `doc_sha256` to `cov_document_job` and fill it at upload (CTS Points 16, 5). Until then, with DPS's one-table access, every production job ends `FILE_NOT_VERIFIED`** |
| 7 | Figures in batches of at most 50; the limit cannot be raised | Optional: refuse more than 50 items (CTS Point 23). Figures endpoint after the Architect decides (CTS Point 17, Architect point 3) |
| 8 | Only real changes sent; printed `old` value; `new` empty for waivers/deletions; every waived section listed; redline colour marks read as change rows (`REDLINE_CHANGE`) | Amendment review screen: show the old value from CTS's own covenant and apply with history (CTS Points 26, 6); agree the `waivedPeriod` format for printed ranges |
| 9 | Evidence box moved to the line that holds the value, or flagged `EVIDENCE_LOCATION_UNVERIFIED` | View button proxy to DPS (CTS Point 15) |

**Checks done:** unit, property and metamorphic tests pass in both copies; `DPS-V4` contract tests pass. Real files:
NV5 boxes now point to the value lines; EverCommerce redline marks read (45 changes, about 3 minutes); the same-file
re-run of `lk_wb_loan_9085_covid.pdf` matched 56 of 59 keys by the new key alone (before: 41 of 69), and all with the
answer reuse (by design). **Not done yet:** a full live Azure re-run of the three amendment files and of a same-file
re-upload through the bridge. Nothing is committed.

**Already fixed by Antigravity in this copy (verified 13 Dec):**

- Number-parse crash on tokens like `2.082.8` / `7,000.000.000` (`engine/numbers.py:150-165`).
- Wrong job type now ends as a clear `ERROR` (`cts/bridge.py:706-708`).
- Scan lane no longer opens Word files (`engine/run_doc.py:60, 106`).
- Word agreements no longer held as certificates (`engine/certificate.py`, `looks_like_certificate`).
- Unreconciled facts stay flagged (`cts/payload.py:112-132`, `FACT_NOT_RECONCILED`).
- `ROUTE_UNCONFIRMED` and unread pages are now scoped per fact (`cts/payload.py:79-85`).
- Resolver uses one compiled regex (`engine/resolver.py:95`).
- Per-job model-call cap now configurable via `DPS_MAX_WORKERS_PER_JOB`, default 48 (`service/ratelimit.py:185`).
- Production check requires `DPS_ALLOWED_INPUT_ROOTS` (`tools/check_deploy.py:126-127`).

---

## Point 1 — Three Small Confirmations Still Open (`O4`, `O5`, `O11`) — With Recommendations

- **Owner:** CTS UI and Backend (confirm) + Architect (sign-off)
- **Meeting rules:** `O4` (progress text format), `O5` (exact `type_of_job` values), `O11` and `B17` (what the screen
  shows when nothing is found). All three are open in the meeting file, and DPS already works with a default for each.

### 1a. Progress text (`O4`) — Decision (owner, 13 Dec): short step words, `NN% - Step`

- **Today:** the meeting example was *"Processing 30% completed"*, and the `O4` suggestion was `Processing: N% (step)`.
  DPS writes `NN% - step` into `cov_document_job.error_message` while the job is `IN_PROGRESS`, with long step texts.
- **Decision (owner, 13 Dec):** keep the format `NN% - Step`, but use the **short step word** only:

  | Step | Text DPS writes today | **Text DPS must write** |
  |---|---|---|
  | Claimed | `0% - Claimed by DPS` | **`0% - Claimed`** |
  | Started | `10% - Document opened` | **`10% - Started`** |
  | Reading | `20% - Reading the document` | **`20% - Reading`** |
  | Extracting | `40% - Extracting covenants` | **`40% - Extracting`** |
  | Checking | `70% - Checking every figure against the document` | **`70% - Checking`** |
  | Saving | `90% - Saving to CTS` | **`90% - Saving`** |

  Proof (today's texts): `src/dps_v2/cts/bridge.py` lines `118–124` (`PROGRESS`), line `280` (claim text) and line `469` (`progress_text()`).
- **Why:** short, the same length for every step, easy to show on a small status label, and the steps stay fixed and
  honest (not an invented smooth percentage). The same words work for every job type (covenants or figures).
- **What to do:**
  1. **DPS (small change):** in `PROGRESS` (`bridge.py` lines `119–123`) change the texts to `Started`, `Reading`, `Extracting`, `Checking`, `Saving`, and in the claim (line `280`) write `0% - Claimed`. Update the tests that check these texts.
  2. **UI:** shows the text **exactly as received** when the user refreshes the job (no parsing needed). If the UI team later wants a progress bar, read the number before `%`; the format is always the same.
  3. **CTS:** shows the text as received (CTS Points 3 and 5). No other CTS change.

### 1b. Monitoring job-type name (`O5`) — Recommendation: `MONITORING` is the official value

- **Today:** DPS accepts `ONBOARDING`, `AMENDMENT`, `MONITORING` and `ASSESSMENT`, in any letter case
  (`src/dps_v2/cts/bridge.py` line `111`). Any other value ends `ERROR "Unknown job type …"`.
- **Why `MONITORING`:** it is the name used in the meeting file (`D1`, `O5`), the PRD and all DPS documents. CTS screens use
  the word "assessment" for monitoring pages, so DPS keeps accepting `ASSESSMENT` as an alias and nothing breaks if it is sent.
- **What to do:**
  1. CTS confirms `MONITORING` as the official value written in `cov_document_job.type_of_job`.
  2. The new job-type choice on the upload screen (CTS bug file Point 20) writes `ONBOARDING`, `AMENDMENT` or `MONITORING`.
  3. **No change in DPS.**

### 1c. "No covenants found" screen (`O11`, `B17`) — Recommendation: reuse the buttons CTS already has

- **Today:** DPS ends the job `COMPLETED` with `error_message = "No covenants found in this document"` (or
  `"No figures found in this document"` for monitoring), and sends nothing (`src/dps_v2/cts/bridge.py` line `625`). When
  DPS knows why, it adds the reason, for example *"… Reason: Blocker: changes use strike-through/underline marks"*.
- **Why reuse:** the onboarding screen already has **"Add from library"** and **"Add custom covenant"** buttons
  (`frontend/src/pages/onboarding/CpOnboardingWizard.tsx`, around lines `600–608`). No new feature is needed.
- **What to do (UI only):**
  1. Show DPS's message, including the reason.
  2. Below it, highlight the two existing buttons "Add from library" and "Add custom covenant".
  3. Add an "Upload a different document" button.
  4. For monitoring jobs ("No figures found"): show the message, a manual-entry option for the figures, and re-upload.
  5. **No change in DPS.** CTS side: CTS Point 24.

### Summary of Point 1

| Item | Recommendation | Work needed |
|---|---|---|
| 1a Progress text | `NN% - Step` with short words (Claimed, Started, Reading, Extracting, Checking, Saving), shown as received | Decided by owner 13 Dec; DPS changes the texts |
| 1b Job-type name | `MONITORING` official; `ASSESSMENT` still accepted | CTS confirms; the upload screen uses it |
| 1c Nothing found | Message + existing "Add from library" / "Add custom covenant" + re-upload | Small UI change |

---

## Point 2 — Step-Down Covenants: Today's Limit Is Sent, but Without Its End Date or the Next Limit (`D3 / B11`)

- **Owner:** DPS Team (2 small code changes)
- **Meeting rule (`D3 / B11`):** *"DPS sends only the dates the document states … The UI makes the user confirm them."* A
  limit's end date is a date the document states, so it must reach CTS.
- **What a "step-down" covenant is (real example, NV5 credit agreement, section 7.11(a)):**

  | Period in the loan | Maximum Leverage |
  |---|---|
  | until 30 June 2020 | 4.25 |
  | until 31 Dec 2020 | 4.00 |
  | until 30 June 2021 | 3.75 |
  | after that | 3.50 |

  That is **one covenant with four limits**. CTS has only **one formula field** per covenant row (`conditionExpression`),
  so DPS sends **the limit that applies on the day DPS runs**. Most covenants have a single limit and are not affected.

- **What DPS already does correctly (checked in the code, 13 Dec):**

  | Behaviour | Where | Result |
  |---|---|---|
  | Picks the limit valid today; if no row covers today, the latest row already started; if all rows are in the future, the earliest | `src/dps_v2/cts/payload.py` lines `336–344` (`_now_row`) and line `483` | NV5 run today gives `<= 3.50` |
  | Never sends an empty formula while a schedule exists | lines `336–344`, `490` | (An earlier version of this point wrongly said "null when all periods are in the past"; that only happens when there is no schedule at all.) |
  | `startDate` = start of today's limit | line `532` (`now_row["from"]`) | NV5: `2021-07-01` |
  | Full dated schedule kept in the evidence | `thresholdSchedule` in the evidence row | The View button can show all 4 limits |

- **What is missing (2 gaps):**

  **Gap 1 — Wrong end date.** Line `532`:
  `start, end = now_row and now_row["from"], schedule[-1]["to"] if schedule else None`
  - `endDate` is taken from the **last** row of the schedule, not from **today's** row.
  - **Example:** a loan says *"Leverage ≤ 4.00 until 31 March 2027, then ≤ 3.50"*. Today DPS sends `<= 4.00` (correct) but `endDate = null` (the last row has no end). CTS does not know that 4.00 stops applying on 31 March 2027, so after that date CTS keeps testing against the old limit.

  **Gap 2 — No warning about the next limit.** Line `495`:
  `needs_check = any(n for n, _ in flags) or bool(r4)`
  - Nothing marks the row when a later, different limit is coming.
  - **Example:** in the same loan, the reviewer sees `<= 4.00` with no hint that it drops to 3.50 in April 2027, unless they open the evidence.

- **What DPS should send (examples as of today, 13 Dec 2026):**

  | Loan | `conditionExpression` | `startDate` | `endDate` | Flag |
  |---|---|---|---|---|
  | NV5 (all step-downs in the past) | `TOTAL_DEBT_TO_EBITDA <= 3.50` | `2021-07-01` | empty | none (no more changes) |
  | "4.00 until 31 Mar 2027, then 3.50" | `… <= 4.00` | start of that period | `2027-03-31` | `needsCheck = true`, reason `STEP_DOWN_NEXT: <= 3.50 from 2027-04-01` |
  | Single limit ("DSCR at least 1.20") | `DSCR >= 1.20` | as stated | as stated | none (unchanged) |

- **Why Fix It:**
  - CTS must know when the current limit expires, or it tests the wrong limit after that date.
  - The reviewer must see that a step-down is coming.
  - With CTS Point 4 fixed (covenant id built from `dpsKey`), re-uploading the document after the step-down **updates** the same row with the new limit instead of creating a duplicate.
- **How to Fix:**
  1. **End date (line `532`):** take the end of today's row:
     `start, end = (now_row["from"], now_row["to"]) if now_row else (None, None)`.
     Keep the existing R4 check on the next lines (start after end gives no dates).
  2. **Next-limit flag (after line `495`):** find the first schedule row that starts after today's row. If it exists and its value or operator differs, add the reason `STEP_DOWN_NEXT: <operator> <value> from <date>` to `checkReasons` and set `needs_check = True`.
  3. **Effective and maturity dates (lines `537–546`):** they already follow `start` and `end`, so they change automatically with step 1.
  4. **Tests:**
     - NV5 7.11(a) run today gives `<= 3.50`, `startDate 2021-07-01`, empty `endDate`, no `STEP_DOWN_NEXT`.
     - A schedule "4.00 until 2027-03-31, then 3.50" run today gives `<= 4.00`, `endDate 2027-03-31`, `needsCheck = true` with `STEP_DOWN_NEXT: <= 3.50 from 2027-04-01`.
     - A single-limit covenant is unchanged.

---

## Point 3 — A Partial Result Can Reach CTS (`A6` "no partial result")

- **Who fixes:** **DPS team** (plus a small CTS change)
- **Meeting rule (`A6`, `A9`):** *"No partial result. A job is either COMPLETED or ERROR."* and *"DPS sets COMPLETED only after the callback API answered with success."*
- **What the problem is (Simple Example):**
  An agreement has 120 covenants, so DPS sends 3 batches (50 + 50 + 20).
  - Batch 1 is accepted, and CTS saves 50 rows.
  - Batch 2 is refused (`400`) because one row has a bad value.
  - DPS correctly marks the job `ERROR`, but the 50 rows from batch 1 **stay in CTS**.

  The user sees "ERROR" and also 50 half-delivered covenants. This breaks the agreed rule *"a job is either COMPLETED or ERROR, no partial result"*.
- **Where in the code:** `src/dps_v2/cts/bridge.py` lines `861–887` (`_deliver` sends and confirms batches one by one).
  A refused batch (`400/404/422`) leads to `ERROR` in `_process_claimed`.
- **Why we need to fix it:** the reviewer cannot tell which covenants are complete.
- **How to fix:**
  1. **DPS:** before sending batch 1, check every row of every batch against CTS's rules (allowed `frequency`,
     `conditionType`, `classification` values, date formats, `snapshotJson` ≤ 4000 characters,
     `conditionExpression` ≤ 2000 characters). Send nothing if any row would be refused, and end `ERROR` with the reason.
  2. **CTS:** when a job ends `ERROR`, delete its rows from `cov_applied_covenant_intermediate` (CTS Point 25; needs the `job_id` column, CTS Point 13).

---

## Point 4 — DPS Logs In With the Password Every 15 Minutes, Though a Refresh Endpoint Exists (`O2`)

- **Who fixes:** **DPS team**
- **Meeting rule (`D7 / C1`, `O2`):** *"DPS logs in with POST /api/v1/auth/login … renew the token before it expires, log in again on 401."* `O2` asked whether a refresh endpoint exists; it does.
- **What the problem is (Simple Example):**
  CTS access tokens last 15 minutes. DPS logs in again with username and password about 2 minutes before expiry, which
  is about 96 password logins a day. CTS already has `POST /api/v1/auth/refresh`, which swaps the 7-day refresh token
  for a new access token without sending the password.
- **Where in the code:**
  - CTS: `auth-service/src/main/java/com/crisil/authserver/api/AuthController.java` line `38` (`@PostMapping("/refresh")`), allowed without a token at the gateway (`api-gateway/.../JwtValidationFilter.java` line `52`).
  - DPS: `src/dps_v2/cts/client.py` uses only `/api/v1/auth/login`.
- **Why we need to fix it:** fewer password logins means less exposure, and it follows the CTS design.
- **How to fix:**
  1. Store the `refreshToken` from the login answer (encrypted, as DPS already does for the access token in `dps_auth_token`).
  2. Before expiry, call `/api/v1/auth/refresh`.
  3. Log in with the password only if refresh fails.
  - Coordinate with CTS Point 10: after CTS stops accepting refresh tokens as access tokens, the refresh token will only work on this endpoint, which is correct.

---

## Point 5 — `dpsKey` Changes When the Same File Is Uploaded Again (`D2 / A1 / C4`)

- **Who fixes:** **DPS team** (must land together with CTS Point 4)
- **Meeting rule (`D2 / A1`, `C4 / C33`):** CTS generates `covenantId`; the same document may be uploaded again after its job completes. DPS's own record says `dpsKey` keeps *"re-runs idempotent across phrasing variations"* (`docs/cts-integration.md`).
- **What the problem is (Simple Example):**
  `dpsKey` is meant to be the covenant's permanent fingerprint, so a re-upload *updates* the same CTS row instead of
  creating a new one. In a live test on 12 Dec, the same PDF (`lk_wb_loan_9085_covid.pdf`) uploaded twice to the same CP
  kept only **41 of 66** keys. 25 keys disappeared and 28 new ones appeared. With CTS's planned fix (key rows by
  `dpsKey`), that re-upload would still create **28 duplicate covenants** and leave **25 orphans**.
- **Where in the code:** `src/dps_v2/cts/payload.py` lines `248–264` (`compute_dps_key`) and `162–169` (`_anchor`). The
  key mixes in values the AI model chooses (`metric`, `operator`, `frequency`, and for non-financial covenants a digest of
  the quote the model picked), and the model gives slightly different answers on each run.
- **Why we need to fix it:** re-uploads are allowed (`C4/C33`), and every re-upload would duplicate covenants for the reviewer.
- **Goal (owner, 13 Dec):** **zero duplicates.** The same covenant must always get the same `dpsKey`, and two different
  covenants must never share one.
- **How to fix (standard practice: the id comes from the source document, never from the AI's answer):**
  1. **Build the key only from fixed facts in the document text:**
     - Non-financial covenant: `section number` + the **normalised source text** (lower case, spaces and punctuation collapsed, first 120 characters) of the sentence where the covenant starts.
     - Financial covenant: `section number` + the **metric family** (for example `LEVERAGE` for both `NET_LEVERAGE` and `TOTAL_DEBT_TO_EBITDA`, `DSCR`, `INTEREST_COVER`) + direction (`MAX` or `MIN`). *(Built 13 Dec: the printed term was tried first, but the model does not always report it, which itself changed the key.)*
     - **Do not use** page number, sentence id or line position (they move when the parser, OCR or the scan changes), nor any value the AI chooses (`metric`, `operator`, `frequency`, the quote it picked).
  2. **The parser chooses the anchor sentence, not the AI.** The AI only says which covenant it found; the key's text is taken from the parser's own line where that covenant's wording starts.
  3. **No two covenants share a key:** after all keys of a job are built, if two different covenants still collide (for example a borrower and a holdco leverage test in the same section), add a running number in document order (`…#2`, `…#3`). Same document gives the same order, so the numbers are stable too.
  4. **Same file gives the same answers:** cache the AI answer per text pack (key = hash of pack text + model name + prompt version). A re-run of the same file reuses the cached answers; a new model or prompt starts a new cache.
  5. **CTS side (must land together):** CTS uses `dpsKey` as the covenant's identity on upsert (CTS Point 4). Without it, even stable keys still produce duplicates.
  6. **Tests:**
     - Run the same PDF twice: **100% of keys match** (66 of 66 on `lk_wb_loan_9085_covid.pdf`), and CTS has **no new rows** after the second run.
     - In every job, **no two rows share a `dpsKey`** (unique check before sending).
     - Changing the page layout only (same text, different page breaks) keeps every key.
---

## Point 6 — The File Fingerprint Check Never Runs With One-Table Access, and Is Skipped Silently (`A5 / C9`, `D1`)

- **Who fixes:** **DPS Team** (fail closed, read the fingerprint from the job row) **+ CTS Developer** (put the fingerprint in the job row: CTS Point 16)
- **Meeting rules:** `A5 / C9`: *"`document_location` is a local path for now."* `D1 / A2`: CTS creates the job row with
  `PENDING`; DPS picks it up. DPS has database access **only to `cov_document_job`** (owner, 13 Dec). The meeting did not
  decide how DPS proves the file on disk is the file the user uploaded; this point closes that gap.
- **What the check is for (real risk, simple example):**
  1. A user uploads **ABC Corp's** loan agreement. CTS saves it at `C:/cts/uploads/cp123/loan.pdf` and records its SHA-256 fingerprint `4cd6277d…` in `cov_document_upload.sha256`.
  2. Before DPS reads it, the file on disk is replaced: another upload with the same name overwrites it, or a storage sync puts an old version back.
  3. Without a working check, DPS reads the replaced file and sends **the wrong loan's covenants into ABC's record**. The reviewer sees normal-looking rows and approves them, so ABC is monitored against the wrong limits and dates.
  4. With the check, DPS sees that the fingerprint of the file differs from `4cd6277d…`, stops the job and says *"upload again"*.
- **What DPS does today (`src/dps_v2/cts/bridge.py`):**
  - Line `679`: `stored = _sha_of(cts, job["doc_id"])`. Lines `680–681`: if a fingerprint was found and differs → the job fails. **This part is correct.**
  - Lines `631–638` (`_sha_of`): DPS runs `SELECT sha256 FROM cov_document_upload WHERE id = :doc_id` on the **CTS** database. It returns `None` (and DPS carries on **without checking**) in four cases:

    | Case | Result today |
    |---|---|
    | DPS has no read permission on `cov_document_upload` (**the agreed one-table access**) | query error swallowed → check skipped on **every** job |
    | `doc_id` holds `document_version_id` instead of `cov_document_upload.id` | no row → check skipped |
    | the table has no `sha256` column | check skipped |
    | the row exists but `sha256` is empty | check skipped |

  - So **in production, with access to only `cov_document_job`, no file is ever verified**, and nobody is told. It worked in our tests only because the fake CTS gave DPS full access.
- **What CTS sends today (checked 13 Dec, `CTS APP\corp-fulkrum-cwca-service`):**
  - **Old route (in CTS code today):** upload calls DPS directly, `POST /dps/v1/jobs` **[OLD API: built in CTS: yes (calls the switched-off `:9400`); built in DPS: yes, but not used by the agreed flow; confirm with CTS developer and Architect]** (`DpsClient.java` lines `88–103`), with `document.sha256` in the body. **The fingerprint travels with the job: correct.**
  - **New route (agreed at the meeting):** `cov_document_job` (`V16__cov_document_job.sql`) has `job_id, doc_id, document_location, cp_id, status, type_of_job, created_at, updated_at`: **no fingerprint column**, and CTS code does not create job rows yet (CTS Point 5).
- **Standard practice:** the fingerprint **travels with the job** (as a checksum is published next to a download), and the receiver **always** checks it. If the check cannot run, the job stops (**"fail closed"**); a safety check is never skipped silently.
- **Why Fix It:** this is the only guard against processing the wrong file, and today it is switched off without anyone noticing.
- **How to Fix (DPS side: can be done now, works before and after the CTS change):**
  1. **Read the fingerprint from the job row first:** if `cov_document_job` has the column `doc_sha256` (CTS Point 16), use it. DPS already has access to that table.
  2. **Fallback (until CTS adds the column):** try `cov_document_upload.sha256` as today.
  3. **Fail closed in production:** if neither gives a non-empty fingerprint, **stop the job** with status `ERROR` and the message *"FILE_NOT_VERIFIED: no SHA-256 for this job; CTS must fill cov_document_job.doc_sha256"*. Log the exact reason (no column / no permission / no row / empty value). Never swallow the error.
  4. **Keep the existing mismatch rule:** fingerprint present but different → `ERROR` *"the file at the document location is not the uploaded file (SHA-256 differs); upload again"*.
  5. **Test environment only:** a setting `DPS_REQUIRE_SHA_CHECK=false` (default `true`; refused when `DPS_ENV=production`) lets DPS process without a fingerprint. Then every row gets `needsCheck = true` with reason `FILE_NOT_VERIFIED`, and a warning is logged per job.
  6. **Startup check:** when DPS starts in production, check once that it can get fingerprints (the `doc_sha256` column exists, or `SELECT` on `cov_document_upload` works). If not, log a clear error at startup so the gap shows on day one.
  7. **Compare case-insensitively** (`lower()` on both sides, already done for the stored value) and compute the file's SHA-256 on the exact bytes at `document_location`.
  8. **Tests:**
     - `doc_sha256` in the job row and matching → processed.
     - `doc_sha256` present but different → `ERROR` "SHA-256 differs".
     - No column, no permission, no row or empty value, in production → `ERROR` `FILE_NOT_VERIFIED`, nothing sent to CTS.
     - Same, with `DPS_REQUIRE_SHA_CHECK=false` in test → processed, every row flagged `FILE_NOT_VERIFIED`.
     - `DPS_REQUIRE_SHA_CHECK=false` with `DPS_ENV=production` → DPS refuses to start.
- **CTS side (must land with it):** CTS Point 16: add `doc_sha256` to `cov_document_job` and fill it from `cov_document_upload.sha256` when the job row is created.

---

## Point 7 — Certificate and Statement Figures Are Sent in One Call, Not Batches of 50 (`B13 / B16`, `O8`)

- **Owner:** DPS Team
- **Meeting rule (`B13 / B16`, confirmed 13 Dec):** *"Up to 50 items per call, for everything DPS sends to CTS:
  covenants and extracted monitoring figures. More than 50: split into several calls."* The Architect's limit is not
  only for covenants; it covers every extracted item.
- **What DPS sends today (two kinds of data):**

  | What | CTS endpoint | Batches of 50? |
  |---|---|---|
  | Covenants (onboarding, amendment) | `POST /api/v1/document-jobs/{jobId}/intermediate-covenants` | **Yes**, split by `BATCH = 50` |
  | Monitoring figures (certificate values, statement figures, printed thresholds) | `POST /api/v1/document-jobs/{jobId}/staging-values` **[PROPOSED API: built in CTS: NO; built in DPS: yes (DPS already sends it); confirm with CTS developer and Architect]** | **No**: all figures go in **one** call |
- **Simple Example:**
  - An annual report gives 90 figures (revenue, EBITDA, debt … for two years). DPS sends all 90 in a single call.
  - When CTS builds `/staging-values` with the agreed 50-item limit, that call is refused (`400`), and the job ends `ERROR`.
  - A certificate with 12 figures works today only because it is under 50.
- **Technical Location (proof):** `src/dps_v2/cts/bridge.py`:
  - line `106`: `BATCH = 50`, used for covenants;
  - line `830`: one `STAGING_VALUES` outbox row holding **all** `values` (`batch_index: 0`).
- **Why Fix It:** it breaks the Architect's rule, and it will fail as soon as CTS enforces the limit.
- **How to Fix:**
  1. In `_results()` (`bridge.py`, around line `830`), split `values` the same way covenants are split a few lines above: one `STAGING_VALUES` outbox row per 50 figures, with `batch_index = i // BATCH`.
  2. The delivery loop (`_deliver`, lines `861–887`) already sends outbox rows in order and confirms each one, so no other change is needed.
  3. **Cap the limit:** `BATCH` can be changed by the setting `DPS_CTS_BATCH` (line `106`). Use `min(setting, 50)`, so nobody can raise it above the agreed 50.
  4. **Safe retries:** each batch carries a fixed id (job id + kind + batch number), so a batch sent twice after a network error is saved once.
  5. **All or nothing:** if a later figures batch is refused for good after earlier ones were saved, the same rule as for covenants applies (point 3: partial result).
  6. **CTS side:** CTS will also refuse calls over 50 (CTS Point 23); DPS must split correctly regardless.
  7. Test: a document with more than 50 figures produces 2 or more `staging-values` calls, each with 50 or fewer items; `DPS_CTS_BATCH=200` still sends at most 50.

---

## Point 8 — Amendment Changes Still Miss Parts of What Was Agreed (`B3 / A1`, work list item 10)

- **Owner:** DPS Team
- **Meeting rule (work list item 10):** *"every amendment change sent as found (UPDATE, DELETE, WAIVE, ADD with section,
  old and new wording, effective date, waived period, page, sentence)"*. CTS maker-checker then applies the change (`B3`).
- **Re-tested on the current code (13 Dec 2026, live Azure, output in `DPS-V4\out\retest-amend3-20261213`):**

  | Document (in `C:\Users\vishw\OneDrive\Desktop\Tested Documents\02-Amendment\`) | 12 Dec result | 13 Dec result (current code) | Status |
  |---|---|---|---|
  | `waivers\USA\us_enhabit_limited_waiver_2023.pdf` (waiver of Section 6.10(a) and (b) "as of September 30, 2023") | `waivedPeriod` empty | `WAIVE` row now has `waivedPeriod = 2023-09-30`. But `new` holds a raw piece of the sentence (*"or 6.10(b) of the Credit Agreement as of September 30, 2023 … WHEREAS"*), `old` is empty, and only Section 6.10(a) is named (6.10(b) is lost) | **Partly fixed** |
  | `amendments\Australia\au_mufg_amendment_deed_2019.pdf` (deed that restates the whole agreement) | 272 of 274 rows not changes; `old` empty | **244 of 246** rows still have no change; the restated agreement is re-sent as "new" covenants (now all flagged). The 2 real `UPDATE` rows (Debt/EBITDA ≤ 3.00, Interest Cover ≥ 3.00) still have `old` empty | **Not fixed** |
  | `amendments\USA\us_evercommerce_amendment_2024.pdf` (redline: changes shown as strike-through / underline) | 0 rows | 216 restated clauses now extracted, sent as 164 flagged rows, with the note *"Changes use strike-through/underline marks; restated covenant clauses extracted for review"*. But only 3 rows carry a change (`INTEREST_COVER >= 1.75` twice, `NET_LEVERAGE <= 7.50`), all with `old` empty; the struck/underlined differences are not read | **Improved, not fixed** |
- **Simple Example of what is still wrong:**
  - **Old value:** the amendment says *"Section 7.11 is amended by replacing '3.50' with '4.00'"*. CTS needs both numbers to show the reviewer "3.50 → 4.00". DPS sends only `new = 4.00` and `old = null`, in all three documents.
  - **Restated agreements:** a deed that rewrites the whole agreement with two changes inside it should give 2 change rows. DPS gives 246 rows, so the reviewer must find the 2 real changes among 244 unchanged covenants.
  - **Waiver text:** the waiver row's `new` field should be empty or a short description ("breach waived for Test Date 30 Sep 2023"), not a cut-off sentence fragment.
- **Technical Location (proof):** `src/dps_v2/cts/payload.py` lines `366–387` (`_change_detail`):
  - `old` is filled only when the model returned `old_words`;
  - `new` falls back to the raw `new_text` sentence;
  - `waivedPeriod` is a single date (`as_of_date`), so a range "from … to …" cannot be stored.
- **Why Fix It:** without the old value and with hundreds of unchanged rows, the reviewer must reread the whole
  amendment for every change. That is exactly the work DPS is meant to remove.
- **Scope (owner, 13 Dec):** DPS has **no access** to the covenants already on file. It only **extracts what the
  amendment document itself says**. Comparing with the existing covenants is CTS's job (maker-checker, `B3`; CTS Point 26).
- **How to Fix (standard practice for extract-only: send exactly what the document states, never guess):**
  1. **Send only real changes:** a row only for a clause the amendment explicitly changes, by instruction ("Section 7.11 is amended …", "is deleted in its entirety", "is hereby waived", "a new Section 7.14 is added") or by redline marks (struck-through / underlined text). Every restated clause that the amendment does not name as changed gets **no change row**: record it as `RESTATED_IN_FULL` in the evidence only. *(MUFG: 2 rows instead of 246.)*
  2. **`old` only when the document states it:** from the replaced words ("replacing '3.50' with '4.00'" → `old = 3.50`), from "deleted in its entirety" (the deleted clause's text), or from the struck-through text in a redline. If the document does not state the old value, leave `old` empty: **never guess or invent it.**
  3. **`new` = the amended value or wording only**, never a raw piece of the sentence. For `DELETE`, `new` is empty.
  4. **Waivers (`WAIVE`):** `new` empty; list **every** waived section (Enhabit: `6.10(a)` and `6.10(b)`); `waivedPeriod` = the date or period as printed ("as of September 30, 2023" → `2023-09-30`). A printed range "from … to …" needs the `{from, to}` format: until CTS agrees that format, send the end date and add the full range to the evidence quote.
  5. **Always send the section number** exactly as printed (`7.11`, `6.10(b)`), plus the effective date and evidence (page, box, quote) for every row, so the reviewer can find the change and CTS can match it.
  6. **Redlines:** read the strike-through and underline marks from the PDF drawing (a horizontal line through the middle of a word = deleted, under the word = inserted) and build `old` and `new` per clause from them.
  7. **Test:** re-run the three documents above. Expect:
     - Enhabit: 1 `WAIVE` row naming `6.10(a)` and `6.10(b)`, `waivedPeriod 2023-09-30`, `new` empty.
     - MUFG: 2 `UPDATE` rows (Debt/EBITDA, Interest Cover), no rows for the restated unchanged clauses; `old` filled only if the deed states it.
     - EverCommerce: one change row per struck/underlined change, with `old` and `new` from the marks.
---

## Point 9 — The View Button Highlights the Wrong Paragraph (Wrong Evidence Location) (`D4 / U2 / B1`, `U1`)

- **Owner:** DPS Team
- **Meeting rules:** `D4 / U2 / B1`: DPS stores the evidence (page, pageSize, **boxes**, **quote**, section, sha256) for the
  View button. `U1`: *"The UI team opens the file with a PDF viewer library in the browser and **highlights the sentence in
  yellow**."* The highlight is only useful if the box points to the covenant's own sentence.
- **Simple Example (real, NV5 credit agreement, live run 12 Dec):**
  - DPS sent the covenant `TOTAL_DEBT_TO_EBITDA <= 3.75` (the value **3.75 is correct**).
  - Its evidence says page `37`, box `[34, 42, 579, 168]`, quote *"…the Pension Act … ERISA. 'Pension Plan' means any
    employee p…"*.
  - The text under that box in the PDF is the **Pension Plan definition** at the top of page 37, which has nothing to do
    with this covenant.
  - The real sentence is lower on the same page: *"(i) the Consolidated Leverage Ratio shall be no greater than the lesser
    of (x) **3.75** to 1.00 and (y) 0.25 to 1.00 less than…"*.
  - So when the reviewer clicks **View**, the screen highlights the Pension Plan paragraph in yellow. The reviewer must
    search the page by hand, and may think DPS took 3.75 from the wrong place.
- **How often (measured on all live runs, 12–13 Dec):**
  - **23 of 121 financial covenant rows (19%)** have evidence whose quote and box do **not contain the covenant's value**.
  - In 2 more rows the value is only in a later evidence piece, so the first box shown is the wrong one.
  - Examples on NV5 page 37: `TOTAL_DEBT_TO_EBITDA <= 3.75`, `EBITDA > 0` and `LEVERAGE_HEADROOM >= 0.25` all point to the same Pension Plan lines. On page 107, `TOTAL_DEBT_TO_EBITDA <= 3.5` points only to the heading *"7.11 Financial Covenants…"*, not to the table row that holds 3.50.
- **Why it happens (likely cause):** the covenant's text was joined with text from the start of the page (or a heading)
  when sentences were stitched across page breaks. The evidence takes its quote and box from that **first, wrong
  piece**. Nothing checks that the value actually sits inside the box.
- **Technical Location (proof):** the evidence pieces are built in `src/dps_v2/cts/payload.py` (`_boxes`, `_locator` and
  the `evidence` list in `covenant_rows`). The boxes come from the reconciled parser lines (`src/dps_v2/engine/reconcile.py`,
  `_find`). There is no check that the covenant's number is inside the chosen quote or box.
- **Why Fix It:** the View button is the reviewer's main proof (`U1`). A wrong highlight wastes review time and makes a
  correct value look wrong.
- **How to Fix:**
  1. **Check before saving:** for every financial covenant, confirm that its value (for example `3.75`) and at least one key word of its name appear in the evidence quote.
  2. **If not, find the right line:** search the cited page (and the page before and after) for the line that contains the value next to the covenant's words. Use that line's text as the quote and that line's box as the highlight.
  3. **Table rows:** for step-down tables, the box must cover the table row that holds the value (for example "Closing Date through June 30, 2020 … 4.25 to 1.00"), not only the heading.
  4. **If still not found:** keep the row, set `needsCheck = true` with the reason `EVIDENCE_LOCATION_UNVERIFIED`, so the reviewer knows the highlight may be wrong.
  5. **Test:** on NV5 page 37, the box for the 3.75 covenant must cover the "(i) the Consolidated Leverage Ratio … 3.75" line, and on all live runs the share of financial rows whose quote misses the value must drop from 19% to near 0%.
- **What does not change:** DPS keeps sending the same row fields (`frequency`, dates, `conditionExpression`,
  `conditionType`, `classification`, `snapshotJson`). Only the **evidence** behind the View button (quote and box) is corrected.

---

## Delivery & Handoff to the CTS Developer (Operational Notes, Not Bugs)

> **Status (13 Dec): planned, not written yet.** The integrated version and the integration prompt are made only after
> every open question in `ARCHITECT-DECISIONS-NEEDED.md` is answered and the fixes in both bug files are done.

### Order of work

1. **Finalise:** get the Architect's answers and the owner confirmations; fix the DPS points in this file and the CTS points in `CTS-BUGS-AND-CONFLICTS.md`.
2. **Integrate:** connect DPS with CTS end to end in one working copy and test it with real documents.
3. **Write the integration prompt:** from that working integration, write the prompt into the DPS handoff file (every CTS change, in order).
4. **Deliver** the two items below.

### What we deliver: two things

| # | Deliverable | What it is | What the CTS developer does with it |
|---|---|---|---|
| 1 | **Integrated CTS + DPS version** | One working copy of CTS with DPS already connected end to end: CTS creates the job row, DPS picks it up, DPS saves covenants through the callback API, and the View button shows the evidence. Includes the bug fixes from both bug files. | Runs it and **looks at it as the reference**: how the job table, callback, login, batches, evidence and View button are wired. |
| 2 | **DPS handoff file + integration prompt** | A separate DPS package (`dps-v4`), plus one handoff document and a ready-to-use **integration prompt**. The prompt lists every CTS change made in deliverable 1 (files, migrations, endpoints, settings) in order. | Opens **their own CTS repo** in VS Code, gives the integration prompt to the AI assistant there, and applies the same changes to their code, using deliverable 1 to compare. |

So the CTS developer does **not** copy our integrated version over their repo. They use it to **see** how the integration works,
and apply it to their own repo with the prompt.

### What the integration prompt will cover (CTS side, in order; written in step 3)

1. **Job creation at upload** (CTS Point 5): insert `cov_document_job` with `PENDING`, `doc_id = cov_document_upload.id`, `doc_sha256` (CTS Point 16), `document_location`, `cp_id`, `type_of_job`; remove the old direct `:9400` call.
2. **Database changes:** `error_message` (CTS Point 3), `doc_sha256` + foreign key (CTS Point 16), `job_id` / `evidence_id` on the intermediate table (CTS Point 13).
3. **Callback API rules:** dates optional (CTS Point 1), correct HTTP codes instead of `500` (CTS Point 2), id from `dpsKey` (CTS Point 4), refuse finished jobs (CTS Point 18), at most 50 items (CTS Point 23).
4. **DPS service user** with only `DPS_CALLBACK`, not `superadmin`, and a MySQL user with `SELECT, UPDATE` on `cov_document_job` only (CTS Point 7).
5. **View button proxy** to DPS `:8765` (CTS Point 15).
6. **Security fixes** before go-live (CTS Points 9–12).
6a. **Failed jobs and figures:** remove a failed job's rows (CTS Point 25); figures endpoint and table once the Architect confirms (CTS Point 17).
7. **UI:** job-type choice, progress text as received (`0% - Claimed` … `90% - Saving`), review screen for "please check" reasons and missing dates, "No covenants found" screen, amendment review screen (CTS Points 20–22, 24, 26).
8. **How to check it worked:** upload one real PDF → job goes `PENDING → IN_PROGRESS → COMPLETED`, covenants appear for review, View highlights the sentence.

### What the DPS handoff file will cover

- **How to run:** `.\start-dps.ps1 -Mode all` runs the View API (`:8765`) and the CTS bridge (`bridge.py`) together on one `.env` and one store (`DPS_WORK_DIR` / `DPS_DB_DSN`). On separate servers, point both to one shared PostgreSQL 15+ database and share `DPS_SERVICE_TOKEN`.
- **Settings (`.env`):**
  - Secrets (Azure key, CTS DB password, `DPS_SERVICE_TOKEN`) go only in `.env` on the server, never in the handoff file or the prompt.
  - In `CTS_DB_URL`, URL-encode special characters in the password (for example `#` as `%23`).
  - **`DPS_ALLOWED_INPUT_ROOTS` must equal CTS's `covenant.document-storage.base-path`.** Update 13 Dec: today they do **not** match (DPS allows `CTS APP\storage` and `CTS APP\dps-v4\docs`; CTS saves under `C:/Users/hitendrak/.../dps/storage`, `application.yml` line `102`), so every real upload would be refused with "the document is not in an allowed input folder". Set both to the same folder on the target server.
- **Production check:** `.\start-dps.ps1 -Mode check -Production` requires an `https://` `CTS_API_BASE`, MySQL TLS (`ssl_ca`), a non-`root` MySQL user, and explicit `DPS_ALLOWED_INPUT_ROOTS`.
- **Feature switches (`docs/known-issues.md`):** Wave-2 experimental flags (`DPS_BARGAIN_CASCADE_ENABLED=false`, `DPS_ENABLE_OKF_EXPORT=false`) stay `false` until staging sign-off; the parser runs `v3_hybrid` (`DPS_PARSER_PROCS=1`) with the rollback switch `frozen_ctsdps`; uncertain tables, dates and currencies always carry `needsCheck = true` for human review.
- **Known open items:** this bug file (DPS points) and `ARCHITECT-DECISIONS-NEEDED.md`, so the developer knows what is still pending.
