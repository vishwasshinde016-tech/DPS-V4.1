# Architect Decisions Needed — DPS ↔ CTS Integration

**For:** the Architect.
**Date:** 13 Dec 2026.
**Moved from:** `CTS APP\DPS-BUGS-AND-GAPS.md` (removed there on 13 Dec so nothing is duplicated). Point 3 (the `O8` decision) was added on 13 Dec; it also replaces the former DPS bug point about certificates failing on `500`, and is linked from CTS bug file points 2, 15 and 17.

**Removed 13 Dec (owner decision):** the former point 1, "DPS does not call CTS's formula check (`B4`, `O1`)". DPS only
extracts what the document says; it does not check formulas. `B4` and `O1` in the meeting file were updated to say so.

> **API addresses:** see the "API register" at the top of `CTS-BUGS-AND-CONFLICTS.md`. Only the login, the covenant callback, the job table and the DPS View API are agreed; addresses marked **[OLD API]** or **[PROPOSED API]** must be confirmed with the CTS developer and the Architect. Each tag also says whether the address is built in CTS and in DPS today.

**Meeting reference:** `dps-v4\docs\last-discussion\MEETING-2026-12-10-decisions-and-open-points.md`.

These three points cannot be fixed by the DPS or CTS developers until the Architect decides. Each point gives the
meeting rule, a plain example, the proof in code, and the options. A short "agree with the recommendation" per point is
enough.

| # | Decision needed | Recommendation |
|---|---|---|
| 1 | Which file types may be uploaded for DPS jobs (`O6`)? | Option A: only `.pdf .docx .xlsx .csv` for now. CTS removes the other types from the upload screens. |
| 2 | One unreadable page in a good document: `ERROR` (`A6`) or `COMPLETED` + "please check" (`O7`)? | **Owner agrees (13 Dec):** `O7` + a limit. File problem, more than 20% unreadable pages, or an unreadable financial covenants page → `ERROR`; a few bad pages → `COMPLETED` + "please check" naming the pages. Update `A6`; DPS adds the limit. |
| 3 | Where do certificate and statement figures go (`A2`, `O8`)? Who builds the endpoint, to which spec, by when? | **Yes, CTS builds one figures API** (`POST …/staging-values`, same pattern as covenants, 50 per call, spec in point 3). **Until then:** CTS answers `404`, DPS sets `CTS_PROPOSED_APIS=0`, and the CTS screen reads figures from DPS. Never through the covenant API. |

---

## Point 1 — CTS Accepts File Types DPS Cannot Read (`C9 / D8`, `O6`)

- **Owner:** Architect decides → CTS Developer (Option A) or DPS Team (Option B)
- **Meeting rule:** `C9 / D8` (confirm) and open point `O6`. The DPS suggestion is *"PDF, DOCX, XLSX, CSV for now.
  Images through DPS's scan lane later, once tested on real images; XLS only if a client needs it."*
- **Simple Example:**
  A banker uploads a phone photo of a certificate (`page1.jpg`) or an old spreadsheet (`financials.xls`). CTS says
  "Upload OK" and creates a job. A few seconds later DPS ends the job with
  `ERROR: "file type .jpg is not supported; please upload PDF, Word, Excel or CSV"`. The user did nothing wrong
  according to the CTS screen.
- **Comparison:**

  | File type | CTS onboarding screen | CTS backend | CTS monitoring attachments | DPS |
  |---|---|---|---|---|
  | `.pdf` `.docx` `.xlsx` `.csv` | allowed | allowed | allowed | **reads** |
  | `.xls` | allowed | allowed | allowed | **ERROR** |
  | `.png` `.jpg` `.jpeg` | allowed | allowed | allowed | **ERROR** |
  | `.doc` `.txt` | blocked | blocked | allowed | **ERROR** |
- **Why Fix It:** the user should never be allowed to upload something that is guaranteed to fail.
- **Technical Location (proof):**
  - CTS: `frontend/src/pages/onboarding/CpOnboardingWizard.tsx` line `622`, `covenant-service/.../service/DocumentUploadService.java` lines `35–36`, `.../service/DocumentProcessingService.java` lines `33–41`, `frontend/src/pages/monitoring/attachments.tsx` line `33`.
  - DPS: `src/dps_v2/cts/bridge.py` line `115` (`SUPPORTED = (".pdf", ".docx", ".xlsx", ".csv")`), `src/dps_v2/engine/preflight.py` line `30`, `src/dps_v2/service/api.py` line `94`. The refusal message is at `bridge.py` line `668`.
- **How to Fix (pick one):**
  - **Option A (fastest, matches the `O6` suggestion):** CTS allows only `.pdf .docx .xlsx .csv` in the four CTS places above, and keeps `.doc`/`.txt` attachments out of DPS jobs.
  - **Option B (if banks need photos or old Excel):** DPS adds an image intake (send `.png`/`.jpg` to the existing OCR scan lane) and an `.xls` reader, tested on real files before go-live.
  - Size is not a conflict: CTS max 25 MB; DPS max 150 MB and 1,500 pages.

---

## Point 2 — One Unreadable Page: `ERROR` or `COMPLETED` with "Please Check"? (`A6` vs `O7`)

- **Owner:** Architect confirms → DPS Team adds the "too many bad pages" limit
- **Owner's position (13 Dec 2026):** agrees with the recommendation below (`O7` + a limit). The Architect only needs to confirm it.
- **Meeting rules (they disagree on paper):**
  - `A6`: *"No partial result. A job is either COMPLETED or ERROR. A password-protected or unreadable file ends in ERROR."*
  - `O7` (DPS suggestion, *"implemented this way; needs the architect's OK"*): file-level problem → `ERROR`; one bad page in a good file → `COMPLETED` plus a "please check" item naming the page.
- **The problem in plain words:** long documents sometimes have **one bad page**: a blurred scan, a torn or rotated page,
  a page OCR cannot read. Read strictly, `A6` fails the **whole** job for that one page. `O7` keeps the good results and
  flags the bad page. Both rules are written in the meeting file, so someone may later "fix" DPS the wrong way.
- **Simple Example:** a 200-page loan agreement has one blurred scanned page (page 84).
  - Strict `A6`: the whole job fails; the 199 good pages are lost and the user must find and re-scan the page before getting anything.
  - `O7`: the job completes; every covenant on or next to page 84 is marked *"please check: page 84 could not be read"*, and the job message says *"Completed: 42 covenants, page 84 could not be read"*.
- **Standard practice (how document-processing systems normally handle it):**

  | Situation | Result | Example message |
  |---|---|---|
  | **File-level problem**: password-protected, corrupt, not a real PDF/DOCX/XLSX, or no readable text at all | `ERROR` | *"DPS could not read this document (password protected); please upload an unlocked copy"* |
  | **A few bad pages** in a readable file | `COMPLETED` + "please check" on the covenants on or next to those pages, and the pages listed in the job message | *"Completed: 42 covenants, page 84 could not be read"* |
  | **Too many bad pages** (more than the limit, default **20%** of pages) | `ERROR` | *"Scan quality too low: 61 of 200 pages could not be read; please upload a better copy"* |
  | **A bad page inside the financial covenants section** (for example the page of "Section 7.11 Financial Covenants") | `ERROR` | *"Page 107 (Section 7.11 Financial Covenants) could not be read; please upload a better copy"* |

  Why: a few bad pages should not throw away good work, because a person reviews every covenant anyway (`B2`). But a mostly
  unreadable document, or a missing covenant page, must not look like a successful job.
- **What DPS does today:**
  - File-level problems → `ERROR` (`src/dps_v2/cts/bridge.py` lines `612–613`, `_outcome`). ✔
  - One bad page → `COMPLETED`, with the unread pages scoped to the covenants on or next to them (`src/dps_v2/cts/payload.py` lines `85–91`, `UNREAD_PAGES`). ✔
  - **No limit:** a document with 61 of 200 pages unreadable still ends `COMPLETED`. ✘
  - **No special rule** for an unread page inside the financial covenants section. ✘
- **How to Fix (once the Architect confirms):**
  1. **Architect** confirms the table above.
  2. **Meeting file:** change the `A6` row to *"ERROR for file-level problems, too many unreadable pages (more than 20%), or an unreadable financial covenants page. One or a few bad pages = COMPLETED + please check."*
  3. **DPS:** in `_outcome` (`bridge.py` line `608`), end the job `ERROR` when the unread pages exceed `DPS_MAX_UNREAD_PAGE_SHARE` (setting, default `0.20`), or when an unread page falls inside the section that holds the financial covenants. Otherwise keep today's behaviour.
  4. **DPS:** put the unread page numbers in the job message (*"page 84 could not be read"*), not only on the covenants.
  5. **Tests:** a good file with 1 blurred page → `COMPLETED`, page listed, nearby covenants flagged; 61 of 200 pages blurred → `ERROR` "scan quality too low"; blurred financial covenants page → `ERROR`; password-protected file → `ERROR`.

---

## Point 3 — Where Should Certificate and Statement Figures Go? (`A2`, `O8`)

- **Owner:** Architect decides → CTS Developer builds the endpoint → DPS Team sends to it
- **Short answer:** **Yes, CTS has to build one API for figures.** It is a separate endpoint, built the same way as the
  covenant endpoint that already works. Until it exists, the CTS screen reads the figures from DPS, so nothing is lost
  and no certificate job fails. Figures must **not** be pushed through the covenant API.

### 1. What the decision is about

- **Meeting rules:**
  - `A2` (Architect, recorded in `docs/PRD-DPS-V4.md` F16 and `fake_cts_api/README.md`): monitoring figures go to **a separate endpoint**, not the covenant endpoint.
  - `O8` (still open, "For: Architect"): *"Monitoring figures (A2): who builds the endpoint, and when is the spec ready?"*
  - The address `POST /api/v1/document-jobs/{jobId}/staging-values` **[PROPOSED API: built in CTS: NO; built in DPS: yes (DPS already sends it); confirm with CTS developer and Architect]** is only the **DPS proposal**. CTS has not agreed to it or built it.
- **Two different kinds of results:**

  | | Covenant (a rule) | Figure (a measured result) |
  |---|---|---|
  | Example | "DSCR must stay **at least 1.20**, tested quarterly" | "DSCR **was 1.62** on 30 June 2025" |
  | Comes from | Loan agreement, amendment | Compliance certificate, financial statement |
  | What CTS does with it | Stores it as a rule to monitor for years | Tests it once against the rule, for that date |
  | Fields | frequency, condition (`>= 1.20`), condition type, classification, start and maturity dates | metric, value, date, currency, scale, page, quote |
  | CTS endpoint today | `intermediate-covenants` (**built**) | **none** (`O8` not decided) |

### 2. The problem today (simple example)

1. A user uploads a compliance certificate. DPS reads it correctly: *"DSCR = 1.62 on 30 June 2025"*, page 2, with the sentence.
2. CTS has **no place** to receive this figure.
3. DPS tries its proposed `/staging-values`. CTS answers `500` instead of `404` (CTS bug file Point 2), so DPS retries 3 times and marks the **whole certificate job `ERROR`**.
4. The user sees "ERROR" for a document that was read correctly, and the figure never reaches CTS.

### 3. Why not send figures through the covenant API?

1. **Required fields do not exist for a figure:** `frequency`, `startDate`, `effectiveDate` and `maturityDate` are mandatory in `UpsertIntermediateCovenantsRequest.java` (lines `25–36`). DPS would have to invent them, which breaks `D3` ("never invent a date").
2. **It creates fake covenants:** "DSCR = 1.62" would appear in the review list as a new rule. If someone approved it, CTS would monitor a rule that does not exist.
3. **It already went wrong once:** in the 9 Dec demo, certificate statements sent as covenant rows were rejected; DPS was changed to send zero covenant rows for monitoring documents (`dps-v4/src/dps_v2/cts/payload.py`, `staging_items`).
4. **It goes against `A2`.**

### 4. Standard practice

- **One API per kind of data.** A rule and a measured value are different things, so each gets its own endpoint and table (the standard REST rule: one resource per entity). This is exactly what `A2` says.
- **Same pattern as the covenant endpoint, so nothing new to learn:**
  - DPS **pushes** to CTS after the job, with the same login token.
  - The address carries the job: `/document-jobs/{jobId}/…`.
  - At most **50 items per call** (`B13 / B16`); CTS refuses more (CTS Point 23).
  - **Upsert by a stable key**, so re-sending the same figure updates it instead of duplicating it.
  - Clear answers: `200` saved, `400` bad data, `404` unknown job, `409` job already finished. Never `500` for a client mistake.
- **Store, do not decide:** CTS stores each figure for review. Testing it against the covenant ("1.62 ≥ 1.20 → passed") is CTS's own monitoring step after a person confirms the figure.
- **Nothing is invented:** a missing date or currency stays empty and the figure is flagged `needsCheck`.

### 5. The solution

**Step A — Now (interim, no new CTS endpoint needed):**
1. **CTS:** answer `404` for addresses that do not exist (CTS bug file Point 2). That alone stops certificate jobs from failing.
2. **DPS:** set `CTS_PROPOSED_APIS=0` until the endpoint exists, so certificate jobs finish `COMPLETED` with the message *"Extracted 12 figures"*. DPS keeps every figure in its own database with page and quote.
3. **DPS:** add a small read endpoint for a job's figures (for example `GET /dps/v1/jobs/{jobId}/figures` **[PROPOSED API: built in CTS: not involved; built in DPS: NO; confirm with CTS developer and Architect]**). The CTS review screen shows them through the same server-side proxy as the View button (CTS bug file Point 15).

**Step B — Final (the separate endpoint, `A2`):**
1. **Architect** confirms the name, fields and owner/date (proposal below).
2. **CTS** builds the endpoint and the table `cov_dps_staging_value` (the existing `cov_staging_value` cannot hold DPS figures as it is: CTS bug file Point 17).
3. **DPS** turns `CTS_PROPOSED_APIS` back on and sends figures in batches of 50 (DPS bug file point 7).
4. **DPS** runs a one-time **replay** that sends the stored figures of earlier jobs, so no certificate has to be uploaded again.

**Proposed API (for the Architect to confirm):**

```
POST /api/v1/document-jobs/{jobId}/staging-values
Authorization: Bearer <DPS service token>

{
  "cpId": "cp123",
  "items": [                       // at most 50
    {
      "key": "f3a9…",              // stable id: same figure re-sent = update, not duplicate
      "metric": "DSCR",            // DPS metric code
      "valueExact": "1.62",        // as printed, never rounded
      "asOfDate": "2025-06-30",    // null when the document does not state it
      "currency": "USD",           // null when not stated
      "scale": "UNITS",            // UNITS / THOUSANDS / MILLIONS as printed
      "page": 2,
      "quote": "Debt Service Coverage Ratio … 1.62 to 1.00",
      "needsCheck": false,
      "checkReasons": [],
      "evidenceId": "89c1a1aa-…"   // for the View button
    }
  ]
}

200 → {"jobId": "j-777", "createdCount": 11, "updatedCount": 1}
400 → bad data (field errors listed)    404 → unknown job    409 → job already COMPLETED / ERROR
```

These are the fields DPS already builds today (`payload.py` `staging_items`, lines `573–576`), so DPS needs no new extraction work.

### 6. Options, compared

| Option | How it works | Who builds | Verdict |
|---|---|---|---|
| **A. Separate figures endpoint** | The API above + table `cov_dps_staging_value` | CTS (+ DPS sends in 50s) | **Final solution** (follows `A2`) |
| **B. CTS screen reads figures from DPS** | DPS read endpoint + CTS proxy; `CTS_PROPOSED_APIS=0` | DPS (small) + UI | **Now, until A exists** |
| **C. Push figures through the covenant API** | Invent frequency and dates; mark rows as "figure" | DPS | **Not allowed:** fake covenants, breaks `D3` and `A2` |

- **Recommendation:** **B now, A later.** The Architect confirms the API above (name, fields, batch of 50), and names who builds it and by when.
