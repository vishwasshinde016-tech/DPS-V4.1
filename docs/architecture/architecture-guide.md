# DPS V4 Complete Architecture Guide

> **Practical question this guide answers:**
> *"When I submit this document, where does it go, what reads it, which decisions change its route, what gets saved, and how do I know the result is trustworthy?"*

- **Inspected Repository Revision:** Commit `63b9d663e3896dfafe8f2a374608d9f18ab7e646` (`v4-release`, package `dps == 4.0.0`, frozen parser `ctsdps == 0.2.0rc1` at `code_sha256 = 57372c217c2d66b293488d05d72655eb87806365a6a58a92c89ca0015e3a1e28`, Python `3.12`).
- **Scope Rule:** Every diagram and claim below reflects **implemented code and live execution artifacts** observed at revision `63b9d66`. Proposed enhancements and open CTS decisions live strictly in the [Appendix](#appendix-proposed-changes--unresolved-open-questions).

---

## Visual Legend & Diagram Index

Across all diagrams, node colors and borders distinguish implementation status:

| Style | Meaning |
|---|---|
| **Green (solid border)** | Verified Python code implemented inside [`src/dps/`](file:///C:/Users/vishw/OneDrive/Desktop/Covanent/DPS-V4/src/dps) |
| **Blue (solid border)** | Frozen Parser Version One ([`src/ctsdps/`](file:///C:/Users/vishw/OneDrive/Desktop/Covanent/DPS-V4/src/ctsdps)) or local ONNX weights ([`models/`](file:///C:/Users/vishw/OneDrive/Desktop/Covanent/DPS-V4/models)) |
| **Slate / Gray (solid border)** | External system outside DPS (`CTS Portal / Java Core`, `CTS MySQL`, `Azure OpenAI`, input documents) |
| **Amber (dashed border)** | Implemented optional or default-off capability (`PostgreSQL`, `Arize Phoenix`, `BARGAIN cascade`, `OKF v0.3`, `OpenVINO`) |
| **Rose / Red (dotted or solid)** | Error terminal state, unsupported format behavior, or planned API/feature **not implemented/active** in this build |

### Diagram Index (Editable Mermaid `.mmd` + Standalone `.svg`)

| # | Diagram | Focus | Editable Source | Rendered SVG |
|---|---|---|---|---|
| 01 | **One Document's Journey** | Step-by-step sequence for a genuine mixed PDF (`10` digital + `1` scanned page) | [01-document-journey-sequence.mmd](diagrams/01-document-journey-sequence.mmd) | [01-document-journey-sequence.svg](diagrams/01-document-journey-sequence.svg) |
| 02 | **System Overview (Level 1)** | Entry points, parser boundary, workers, models, storage, external & unimplemented bounds | [02-system-overview.mmd](diagrams/02-system-overview.mmd) | [02-system-overview.svg](diagrams/02-system-overview.svg) |
| 03 | **Component Architecture (Level 2)** | Actual Python modules, IPC pipes, disk I/O, queued batches, and boundary payloads | [03-component-architecture.mmd](diagrams/03-component-architecture.mmd) | [03-component-architecture.svg](diagrams/03-component-architecture.svg) |
| 04 | **Execution Flow (Level 3)** | Priority lanes, retries, exact routing branches, fallbacks, rejection & completion | [04-execution-flow.mmd](diagrams/04-execution-flow.mmd) | [04-execution-flow.svg](diagrams/04-execution-flow.svg) |
| 05 | **File Format Routes** | PDF, DOCX, XLSX, CSV parsing internals (`v3_hybrid` vs `ctsdps` vs `deterministic`) & gaps | [05-file-format-routes.mmd](diagrams/05-file-format-routes.mmd) | [05-file-format-routes.svg](diagrams/05-file-format-routes.svg) |
| 06 | **Business Document Workflows** | `ONBOARDING`, `AMENDMENT` (incl. `WAIVE`), `MONITORING` / `ASSESSMENT`, Sanction Letters | [06-business-document-workflows.mmd](diagrams/06-business-document-workflows.mmd) | [06-business-document-workflows.svg](diagrams/06-business-document-workflows.svg) |
| 07 | **Status, Failure & Recovery** | Every status string, crash resume (`DELIVER`), auth pause, `DEAD_LETTER`, quality vs approval | [07-status-failure-recovery.mmd](diagrams/07-status-failure-recovery.mmd) | [07-status-failure-recovery.svg](diagrams/07-status-failure-recovery.svg) |
| 08 | **Data & Provenance Lineage (ERD)** | File SHA-256 -> `udr.v2` -> `dps_engine_*` -> `cov_dps_*` -> `dps_retry` -> CTS row | [08-data-provenance-lineage.mmd](diagrams/08-data-provenance-lineage.mmd) | [08-data-provenance-lineage.svg](diagrams/08-data-provenance-lineage.svg) |

---

## Glossary for New Developers

- **`cov_document_job` (CTS database):** The **only** shared handshake table between CTS and DPS. CTS Core inserts `PENDING`; DPS reads it and updates only `status`, `updated_at`, and `error_message` ([`bridge.py:204`](../../src/dps/cts/bridge.py#L204)). Zero `cov_dps_*` tables ever exist in CTS.
- **CTS vs DPS Unified Store vs Engine Store:**
  - *CTS DB (`CTS_DB_URL`):* External CTS MySQL (or local `fake-cts.db`). Owned by CTS.
  - *DPS Store (`DPS_DB_DSN`, default SQLite WAL `./work/dps.db` or PostgreSQL 15+):* Contains **both** the unified CTS delivery/ledger tables (`cov_dps_job`, `cov_dps_fact`, `cov_dps_evidence`, `dps_retry`, `dps_rate_bucket`, `dps_auth_token`, `dps_cascade_calibration`, `okf_deal_graph` in [`repo.py`](../../src/dps/service/repo.py)) **and** internal per-extraction working tables physically named `dps_engine_job` and `dps_engine_fact` ([`db.py:32-123`](../../src/dps/service/db.py#L32-L123)).
- **Parser Version One (`ctsdps` `0.2.0rc1`):** Frozen parser package inside [`src/ctsdps/`](file:///C:/Users/vishw/OneDrive/Desktop/Covanent/DPS-V4/src/ctsdps), protected by code SHA-256 `57372c21...` and executed via a `python -I` subprocess pool ([`parser_pool.py`](../../src/dps/parsing/parser_pool.py)).
- **`v3_hybrid` Parser ([`hybrid_parser.py`](../../src/dps/parsing/hybrid_parser.py)):** CPU-first in-process PDF parser enabled in the default runtime [`.env.example`](../../.env.example) (`DPS_PARSER_ENGINE=v3_hybrid`, `DPS_ENFORCE_FROZEN_PARSER=false`; code default stays `"frozen_ctsdps"` when env vars are unset). Combines PDFium text geometry, `geotable` tables, and PP-OCRv6 ONNX OCR at <=150 DPI (`1800px` cap), outputting standard `udr.v2` zstd partitions.
- **`udr.v2` Parse Run:** Immutable folder written per parse (`manifest.json`, `provenance.json`, `quality-report.json`, `content/partition-*.jsonl.zst`, `tables/partition-*.jsonl.zst`, indexes) storing every word, bounding box, and table cell with SHA-256 integrity ([`store.py`](../../src/ctsdps/udr/store.py)).
- **`dpsKey`:** Deterministic 32-hex key (`SHA-256(cp_id|category|metric|op|thresh|freq|anchor)[:32]`) so re-sending an unchanged covenant updates rather than duplicates CTS rows ([`payload.py:248-276`](../../src/dps/cts/payload.py#L248-L276)).
- **`approvable` vs `review_ready` vs Business Approval:** DPS never approves covenants for master business tables. `approvable` means every critical fact passed DPS quality gates and independent parser reconciliation; `review_ready` (`needsCheck=true`) flags specific items for the **external CTS Maker-Checker UI**.

---

## 1. One Document's Journey (End-to-End Trace)

To see every moving part without guessing, we executed a genuine sample on commit `63b9d66`:
- **Document:** [`in_tatapower_maithon_security_cover.pdf`](../samples/monitoring-certificate/in_tatapower_maithon_security_cover.pdf) (`cert-maithon`, `11` pages: **`10 DIGITAL` text pages + `1 SCANNED` OCR page at Page 11**, counterparty `CP-MAI`, SHA-256 `f4d4fc0897c65f0ea91547711d22fe9433117c2b4d84ee80ca9f1d6806e98bb6`)
- **Command Run (with `.env` loaded: `DPS_PARSER_ENGINE=v3_hybrid`, `DPS_ENFORCE_FROZEN_PARSER=false`):**
  ```powershell
  .\.venv\Scripts\python.exe scripts\demo.py out\guide-trace-maithon --doc cert-maithon
  ```
- **Observed Result:** `COMPLETED` in `64.5 s` -> `0` covenant rows, **`13` staging figures (`12` flagged `needsCheck=true`)**, zero DPS tables created in CTS.
- **Traced Value Followed Through Every Layer:** **`SECURITY_COVER = 2.89` (paired threshold `> 1.25`)** on **Page 6, line 15** (`"1 Security Cover Ratio (Refer Annexure 1A) 2.89 > 1.25"`), plus comparison with structured table cell **`Debt-Equity Ratio = 2.00`** (`TABLE-00001`, row `14`, col `3`, column `"December 31, 2024"`) and **Page 11 (`p0010`) OCR**.

[![Document Journey Sequence](diagrams/01-document-journey-sequence.svg)](diagrams/01-document-journey-sequence.svg)
*(Editable source: [01-document-journey-sequence.mmd](diagrams/01-document-journey-sequence.mmd))*

### Step-by-Step Walkthrough (Synchronized to Sequence Numbers `[1]–[14]`)

1. **`[1]` Upstream Upload (`Fake CTS` / External CTS Core):**
   CTS writes `cov_document_job` (`job_id='a56ed153-ab85-47b1-8c30-ce01fca9551c'`, `cp_id='CP-MAI'`, `type_of_job='monitoring'`, `status='PENDING'`) pointing `document_location` at the PDF on disk, plus `cov_document_upload` (`doc_id='39917e8f-...'`, `sha256='f4d4fc08...'`).
2. **`[2]` Priority Scheduling & Fenced CTS Claim ([`bridge.py:243-281`](../../src/dps/cts/bridge.py#L243-L281)):**
   `bridge.claim()` inspects pending rows. Since only 1 `CP-MAI` job arrived (below `DPS_BULK_THRESHOLD_DOCS=4`), it stays in lane `SINGLE` (`priority=1000`). A fenced SQL `UPDATE ... WHERE job_id=:id AND status='PENDING' AND updated_at=:u` sets `status='IN_PROGRESS'` and `error_message='0% - Claimed by DPS'`.
3. **`[3]` DPS Lease Minting & Heartbeat ([`repo.py:310-355`](../../src/dps/service/repo.py#L310-L355), [`bridge.py:475-487`](../../src/dps/cts/bridge.py#L475-L487)):**
   `repo.claim()` inserts `cov_dps_job` (`dps_job_id='67535df3-1a3e-45b5-a338-fef3421f1da0'`, `status='PARSING'`, unique `lease_token='6d9701a0-...'`) and spawns a background heartbeat thread renewing `cov_document_job.updated_at` every `30 s` (`STALE_S=300 s`).
4. **`[4]` File Read & Monitoring Route Classification ([`bridge.py:504-535`](../../src/dps/cts/bridge.py#L504-L535), [`fast_pass.py:443-484`](../../src/dps/extraction/fast_pass.py#L443-L484)):**
   `fast_pass.read()` opens the PDF under `PDFIUM_LOCK` (`pypdfium2 5.15.2`). Pages `1–10` contain extractable characters (`DIGITAL`), while Page `11` (`0`-based index `10`) has `chars == 0` and ink/image coverage -> marked `SCANNED`. `certificate.looks_like_certificate(pages)` matches the compliance certificate header, so `workflow_of()` chooses **`certificate`** instead of **`financials`**.
5. **`[5]` SHA-256 Check, Routing Window & Engine Job Creation ([`routing.py:171-186`](../../src/dps/pipeline/routing.py#L171-L186), [`worker.py:783-835`](../../src/dps/service/worker.py#L783-L835)):**
   Bridge verifies file existence, `.pdf` extension, `DPS_ALLOWED_INPUT_ROOTS` (if configured), and streaming SHA-256 against `cov_document_upload.sha256`. `routing.route('certificate', ...)` returns `PROCEED`, and `dps_engine_job` (`id='2ae6c0c8-b0f9-4e4a-aa61-b1be718a9743'`) is created in SQLite WAL.
6. **`[6]` Background Speculative Parse -> `udr.v2` ([`hybrid_parser.py:191-469`](../../src/dps/parsing/hybrid_parser.py#L191-L469), [`worker.py:473-485`](../../src/dps/service/worker.py#L473-L485)):**
   A speculative background thread invokes `hybrid_parser.parse_pdf()` (`v3_hybrid`), emitting `parse_run_id='hybrid-88eee5e0f893'` (`udr.v2`). Pages `1–10` run `native.page_geometry()` + `geotable.extract_tables()`; Page `11` triggers OCR (`method='flow_d_ocr'`). `_run_certificate()` reuses that exact parse run so the 11-page PDF is never parsed twice.
7. **`[7]` Scanned Page OCR (`Page 11` / `p0010.json`) ([`ocr_certificate.py`](../../src/dps/parsing/ocr_certificate.py)):**
   Because Page `11` was `SCANNED`, `ocr_certificate.read_scanned()` renders it at `READ_SCALE = 3.0` (`216 DPI`), detects text orientation, runs `RapidOCR 3.10.0` (`onnxruntime 1.32.0`) using `PP-OCRv6_det_small.onnx`, `PP-OCRv6_rec_small.onnx`, and `ch_ppocr_mobile_v2.0_cls_mobile.onnx`, and caches the extracted text/lines (`"(₹ In crores)\n2,748.98..."`, CFO signature block) in `work/cache/ocr/f4d4fc0897c65f0e/p0010.json`.
8. **`[8]` Table Reading & Native Page Evidence ([`tables.py:646-702`](../../src/dps/parsing/tables.py#L646-L702), [`numbers.py:426-460`](../../src/dps/values/numbers.py#L426-L460)):**
   On Page `6`, `tables.read_tiers()` Tier 1 reads structured grid `TABLE-00001` from the UDR parse (identifying e.g. Debt-Equity `2.00 <= 3.50` in `row_idx=14, col_idx=3`, column `"December 31, 2024"`). Meanwhile `numbers.tag_sentence()` tags Page `6` line `15` (`"1 Security Cover Ratio (Refer Annexure 1A) 2.89 > 1.25"`) with number tags `p6n16` (`2.89`) and `p6n17` (`1.25`).
9. **`[9]` LLM Certificate Extraction & Wording Contradiction Guard ([`certificate.py:672-957`](../../src/dps/extraction/certificate.py#L672-L957)):**
   `extractor` sends compact tagged text + table context to Azure `gpt-6.1-sol`. The model extracts reported ratio `SECURITY_COVER = 2.89`, paired printed threshold `> 1.25`, entity `"Maithon Power Limited"`, and header test date `"2024-12-31"` (`"as at December 31, 2024"`). `certificate.py` also detects attention flags (`["COVENANTS_NOT_COMPLIED"]`) elsewhere in the text.
10. **`[10]` Deterministic Recompute & Quality Gate Verdict ([`certificate.py:783`](../../src/dps/extraction/certificate.py#L783)):**
    DPS independently recomputes Security Cover from underlying balance-sheet inputs (`2.888517`) and compares to printed `2.89`, recording `CERT_RECOMPUTE_ROUNDED:2.888517|2.89`. Because `"1.25"` is a printed certificate threshold whose operator came from the model (`OPERATOR_FROM_MODEL`, `OPERATOR_UNPROVEN`), its `printed_level` sibling (`fact_id='c254689c-...'`) is held as `needs_confirmation` (`REVIEW_ONLY`).
11. **`[11]` Independent Reconciliation & Bounding Box Recovery ([`reconcile.py:576-792`](../../src/dps/rules/reconcile.py#L576-L792)):**
    `reconcile()` verifies `source_sha256` + `11/11` parsed pages (`pages_missing=[]`, `pages_failed=[]`), locates quote `"Annexure 1A) 2.89 > 1.25"` on Page `6` of the UDR words, and attaches exact top-left PDF points `bbox = [146.84, 194.33, 460.49, 211.15]` (locator `PDFIUM`). Six critical facts remain unresolved (`UNRESOLVED`, `BASIS_NOT_STATED`), so `reconcile` marks `dps_engine_job` `state='review_ready'`, `stage='reconcile_blocked'`.
12. **`[12]` Atomic Unified Store Commit ([`repo.py:382-407`](../../src/dps/service/repo.py#L382-L407)):**
    In **one transaction**, DPS writes `13` rows to `cov_dps_evidence`, `13` rows to `cov_dps_fact`, and `2` rows to `dps_retry` (`endpoint_kind='STAGING_VALUES'`, `'FINALIZE_JOB'`), advancing `cov_dps_job.status` -> `'DELIVERING'`.
13. **`[13]` CTS Outbox Delivery ([`bridge.py:861-888`](../../src/dps/cts/bridge.py#L861-L888), [`client.py:223-323`](../../src/dps/cts/client.py#L223-L323)):**
    `_deliver()` logs in via `POST /api/v1/auth/login`, then sends the 13 figures to `POST /api/v1/document-jobs/a56ed153-.../staging-values` -> HTTP `200`, marking `dps_retry` `state='ACKED'`. In CTS `cov_staging_value`, the figure sits with `valueExact="2.89"`, `page=6`, `dpsFactId="ce64a07c-1c40-4beb-b267-195256f0c7d5"`, and `checkReasons=["FACT_UNRESOLVED", "JOB_REVIEW_READY", "CRITICAL_EVIDENCE_UNRESOLVED:6"]`.
14. **`[14]` Terminal Job State (`COMPLETED`):**
    Outbox row 2 (`FINALIZE_JOB`) executes a fenced SQL update on CTS `cov_document_job`: `status='COMPLETED'`, `error_message='Extracted 13 figures (12 flagged)'` (plus `COVENANTS_NOT_COMPLIED` note if any). Downstream reviewers inspect the full `ev.v3` payload in `cov_dps_evidence` (or via `:8765` for covenant rows).

> **Onboarding Contrast (`intermediate-covenants` + View Button `:8765`):**
> When we ran genuine onboarding PDF [`lk_wb_loan_9085_covid.pdf`](../samples/onboarding/lk_wb_loan_9085_covid.pdf) (`onb-wb9085`, `16 DIGITAL` pages, `17.5 s`) on commit `63b9d66`, `57` covenant rows went to `POST /intermediate-covenants` with `snapshotJson = {"source": "DPS", "evidenceId": "86d6be92-ac02-5c77-a860-4812db3e20ab", "dpsKey": "004de5b7f6cc338dbfc8aef01fa4c5f4", "needsCheck": false}`. Calling `GET /dps/v1/covenant-evidence/86d6be92-ac02-5c77-a860-4812db3e20ab` returns `ev.v3` JSON pointing directly to `Page 10`, `pageSize={"width": 612.0, "height": 792.0}`, `boxes=[[90.6, 348.12, 522.21, 395.66]]`, `section="2"`, `clause="SCHEDULE 2/II"`.

---

## 2. The Complete System at Three Levels

### Level 1 — System Overview & Verified Boundaries

[![System Overview Level 1](diagrams/02-system-overview.svg)](diagrams/02-system-overview.svg)
*(Editable source: [02-system-overview.mmd](diagrams/02-system-overview.mmd))*

**What is actually connected vs external vs unimplemented:**
- **CTS Entry & Output Boundaries (Connected):** DPS polls CTS MySQL (`cov_document_job`, plus optional read of `cov_document_upload.sha256` if granted) via [`bridge.py`](../../src/dps/cts/bridge.py) and pushes covenants/figures back over HTTP `:9315` (`/api/v1/auth/login`, `/intermediate-covenants`, and `/staging-values` when `CTS_PROPOSED_APIS=1`).
- **Evidence Viewer Service (Connected):** FastAPI app [`api.py`](../../src/dps/service/api.py) on `:8765` (Bearer token required on all routes except `/dps/v1/health`) serves `GET /dps/v1/covenant-evidence/{evidenceId}`, `GET /dps/v1/evidence/{factId}` (live PDFium PNG crop or native DOCX/XLSX/CSV JSON locator), `/dps/v1/jobs/*`, `/api/data/values`, `/ready`, `/metrics`.
- **Parser Boundary (Connected, Configurable):** Controlled by `DPS_PARSER_ENGINE` (`v3_hybrid` in `.env.example`, `frozen_ctsdps` default in code) and `DPS_ENFORCE_FROZEN_PARSER`. When `frozen_ctsdps` runs, [`parser_pool.py`](../../src/dps/parsing/parser_pool.py) isolates [`src/ctsdps/`](file:///C:/Users/vishw/OneDrive/Desktop/Covanent/DPS-V4/src/ctsdps) inside `python -I` subprocesses and verifies `code_sha256 == 57372c21...`.
- **Upload Service, Queue & Human Approval:**
  - *Upload Service:* **External** (CTS Portal uploads files and inserts `cov_document_job` rows; DPS never accepts file byte uploads over HTTP — `POST /dps/v1/jobs` takes a local path resolved inside `cov_document_upload` or `DPS_ALLOWED_INPUT_ROOTS`/`DPS_DOC_ROOT`).
  - *Queue:* Implemented as SQL polling tables (`cov_document_job` in CTS + `cov_dps_job` / `dps_engine_job` / `dps_retry` in SQLite WAL or PostgreSQL) — there is no external RabbitMQ/Kafka broker.
  - *Human Maker-Checker Approval:* **External** in the CTS UI/Java service. While `dps_engine_fact.review_status` (`pending` -> `accepted`/`edited`) is read by `POST /api/data/values` ([`api.py:664`](../../src/dps/service/api.py#L664)), DPS exposes **no** HTTP approval/edit endpoint itself.
  - *Unimplemented / Disabled Items:* CTS Formula Validation (`O1`), CTS Token Refresh endpoint (`/auth/refresh`, `O2`), and Docling `TableFormer` (`tableformer_worker.py`, `CTSDPS_HEAVY_PYTHON=""` uninstalled). Default-off features: BARGAIN 2-tier cascade (`DPS_BARGAIN_CASCADE_ENABLED=false`) and OKF `v0.3` deal graph export (`DPS_ENABLE_OKF_EXPORT=false`).

### Level 2 — Component Architecture & Inter-Process Boundaries

[![Component Architecture Level 2](diagrams/03-component-architecture.svg)](diagrams/03-component-architecture.svg)
*(Editable source: [03-component-architecture.mmd](diagrams/03-component-architecture.mmd))*

Key communication mechanics:
1. **CTS MySQL <-> `bridge.py` (`SQLAlchemy` Core + `PyMySQL`):** Poll + fenced `UPDATE` every heartbeat (`30 s`), guarded by CTS DB's own clock (`_db_now()`).
2. **`worker.py` -> `hybrid_parser.py` (in-process thread) OR `parser_pool.py -> ctsdps` (`python -I` JSON-lines IPC):** Sends `{"req_id", "doc_path", "out_dir", "dv_id", "timeout_s"}` on stdin; receives `{"req_id", "ok", "out_dir"}` on fd-1 private pipe (`stdout` redirected to `stderr`). Output always lands on disk as compressed `udr.v2` (`*.jsonl.zst`).
3. **`extractor.py` <-> `rate_limit.py` -> Azure OpenAI:** Acquires per-pack token & request reservations from `dps_rate_bucket` (`tx(lock=True)`), calls Azure over `HTTP/1.1` (default `DPS_HTTP2=0`) with cached `SYSTEM_PREFIX` + Block A header, settles actual token delta, and runs AIMD backoff (`CLUSTER_MAX_LLM_INFLIGHT=48`, floor `4`) on `429`/`503`.
4. **`bridge.py` -> `repo.py` -> `client.py` (Atomic Outbox):** `commit_results()` writes `cov_dps_evidence`, `cov_dps_fact`, and `dps_retry` in one database transaction before any HTTP POST leaves DPS.

### Level 3 — Execution Flow, Lanes, Decisions & Retries

[![Execution Flow Level 3](diagrams/04-execution-flow.svg)](diagrams/04-execution-flow.mmd)
*(Editable source: [04-execution-flow.mmd](diagrams/04-execution-flow.mmd))*

Every route decision is governed by explicit thresholds in code:
- **Lane & Bulk Burst Isolation ([`bridge.py:207-224, 1011-1041`](../../src/dps/cts/bridge.py#L207-L224)):** Same `cp_id` bursting `>= 4` jobs within `60 s` (or total pending `>= 8` with `>= 2` same-`cp_id`) classifies as `BULK` (`priority 100 + wait//60`); interactive jobs stay `SINGLE` (`priority 1000 + wait//30 * 50`). When `DPS_JOB_SLOTS >= 2`, `slot_may_take_bulk()` atomically pre-reserves `DPS_SINGLE_RESERVED_SLOTS` (`2` in `.env.example`, `1` code default) so bulk blasts cannot starve interactive uploads.
- **Zero-LLM Short-Circuits ([`deterministic.py`](../../src/dps/extraction/deterministic.py)):** Digital `.docx` onboarding files with zero covenant keywords exit via `DET_NO_COVENANTS`; canonical `.xlsx`/`.csv` monitoring files with `METRIC`/`VALUE`/`PERIOD_END` columns settle via `DET_TABLE`.
- **Fail-Closed Gates:** Password-protected PDFs, corrupt ZIPs, unknown `type_of_job`, files outside `DPS_ALLOWED_INPUT_ROOTS`, `WORKFLOW_MISMATCH`, or CTS `400`/`404`/`409`/`422` refusals stop immediately (`ERROR` with sanitized single-line `error_message`). If 100% of LLM packs fail in [`run_agreement.py`](../../src/dps/pipeline/run_agreement.py), the job routes to `failed_retry` (up to `MAX_ATTEMPTS = 3`), never silent `COMPLETED`.

---

## 3. File Format Routes vs. Business Document Types

File **format** decides *how* bytes become text, tables, and coordinates; **business document type (`type_of_job`)** decides *which specialist extractor and CTS endpoint* receives the extracted facts.

### File Format Parsing Routes (PDF, DOCX, XLSX, CSV)

[![File Format Routes](diagrams/05-file-format-routes.svg)](diagrams/05-file-format-routes.svg)
*(Editable source: [05-file-format-routes.mmd](diagrams/05-file-format-routes.mmd))*

| Format | Primary Readers (`src/dps` vs `src/ctsdps`) | Supported Mechanisms (Code-Verified) | Explicitly Unsupported / Disabled |
|---|---|---|---|
| **PDF** (`.pdf`) | `fast_pass.py`, `preflight.py`, `hybrid_parser.py` (`v3_hybrid`), `vision.py`, `ocr_certificate.py`, `tables.py`, vs `ctsdps/parsing/pdf/*` (`frozen_ctsdps`) | Per-page classification (`DIGITAL`, `HYBRID`/`MIXED`, `OCR_LAYER`, `SCANNED`, `BLANK`, `TEXT_SUSPECT`); PDFium char-level reading order; `geotable` geometry + Camelot stream (`frozen_ctsdps` only); PP-OCRv6 small (`150 DPI` / `216 DPI` cert) or Flow D `200->300 DPI` tiny/small cascade (`frozen_ctsdps`); inverse rotated box projection (`90/180/270 deg`); `8%` header/footer stripping & cross-page prose stitching (`structure.py`); cross-page table `_carry_header` (`frozen_ctsdps` only) | `TableFormer` scanned-table ML (`CTSDPS_HEAVY_PYTHON=""` disabled); password-encrypted or unreadable PDFs (`PdfiumError` -> fail-closed `ERROR`); cross-page table header carryover inside `v3_hybrid` and `tables.py` |
| **DOCX** (`.docx`) | `deterministic.py`, `fast_pass.py` (`_docx_ooxml_audit`), `ctsdps/parsing/docx_parse.py` + `docx_numbering.py` | ZIP bomb check (`200 MB`, `2500` parts); zero-LLM `DET_NO_COVENANTS` when keyword-free & clean; OOXML paragraphs (`200`/unit), full Flow W numbering inheritance (`basedOn`, `lvlOverride`, Roman/letter/decimal); `w:tbl` cells + cell numbering + merged spans; footnotes, endnotes, comments (`[author:]`), text boxes (`w:txbxContent`), headers/footers; `w:ins` accepted + up to 80 `[DEL -> INS]` revision notes; embedded `.png/.jpg/.tif > 20 KB` sent to Flow D OCR (`600 s` doc budget) | Nested `w:tbl` inside `w:tbl` flattened into outer cell text (flagged `NESTED_TABLES_DETECTED`, not nested `Table` objects); embedded images `<= 20 KB` or `.emf/.wmf/.svg/.bmp/.gif`; `word/embeddings/`, `altChunk`, charts, SmartArt |
| **XLSX** (`.xlsx`) | `deterministic.py` (`python-calamine` + `openpyxl`), `fast_pass.py` (`_xlsx_hidden_audit`), `ctsdps/parsing/xlsx_parse.py` (`lxml`) | `python-calamine` visible-sheet header pre-screen (`DET_TABLE` for canonical monitoring sheets); streaming `lxml` OOXML (`>32 MiB`); visible, hidden & `veryHidden` sheets retained + flagged (`HIDDEN_SHEET`, `HIDDEN_ROWS_COLUMNS`); verbatim `<v>` cached string + `<f>` formula (`cached_value_status='CACHED_UNVERIFIED'`); `1900` (Lotus leap-bug aware) & `1904` Excel date serials + custom `numFmts`; `<mergeCell>` ranges & cell comments | Formula evaluation (never recalculated — uncached formulas fall out of fastpath and stay `CACHED_UNVERIFIED`); VBA macros (`MACROS_PRESENT`, never run); external links (`EXTERNAL_LINKS`, never followed); charts, drawings, pivot caches, embedded images, legacy `.xls` |
| **CSV** (`.csv`) | `deterministic.py`, `fast_pass.csv_cells`, `ctsdps/parsing/csv_parse.py` | Encodings (`utf-8-sig`, `cp1252`, plus `utf-16` in `deterministic`); delimiter sniffing (`,`, `;`, `\t`, `\|`); `cp1252` high-byte flagging (`CSV_ENCODING_ASSUMED`); ragged rows preserved & flagged (`CSV_RAGGED_ROWS`); `5000`-row `RECORDS-nnnnn` batches & CSV round-trip integrity check in Parser V1 | Encodings outside UTF-8/`cp1252` inside Parser V1 (no `utf-16` in `csv_parse.py`); headerless CSV files (row `1` unconditionally treated as header); numeric/date type inference in Parser V1; multi-line quoted fields in `deterministic` (`splitlines()`) |

### Business Document Workflows

[![Business Document Workflows](diagrams/06-business-document-workflows.svg)](diagrams/06-business-document-workflows.svg)
*(Editable source: [06-business-document-workflows.mmd](diagrams/06-business-document-workflows.mmd))*

- **`ONBOARDING` (`workflow='onboarding'`):** Runs [`_run_onboarding`](../../src/dps/service/worker.py#L60-L89) -> `run_document.main()` (parallel `run_agreement` text lane + `run_scanned` OCR lane + schedule table check). Matches loan/facility/trust deeds **and Sanction Letters** (`routing.py:42, 52` maps `\bSANCTION\s+(?:LETTER|ADDENDUM)\b` directly to `kind='agreement'`, i.e., **there is no separate Sanction Letter workflow**). Outputs covenants & conditions precedent to `POST /intermediate-covenants`.
- **`AMENDMENT` (`workflow='amendment'`):** Runs [`_run_amendment`](../../src/dps/service/worker.py#L92-L168). Covers **Waivers** (`WAIVE` operations are extracted inside [`amendments.py`](../../src/dps/extraction/amendments.py) and mapped to covenant `status='SUSPENDED'` in `payload.py`; there is no separate `WAIVER` `type_of_job`). Runs a 10-page redline preflight first: digital conformed agreements extract with `CONFORMED_REDLINE_REVIEW` + `BLOCKER`; heavily scanned redlines stop early (`PREFLIGHT_BULK_DEFERRED`) and unlock `POST /dps/v1/jobs/{id}/full-exhibit`.
- **`MONITORING` & `ASSESSMENT` (`workflow_of` auto-split):** `ASSESSMENT` maps identically to `monitoring` in `bridge.TYPES` ([`bridge.py:111`](../../src/dps/cts/bridge.py#L111)). For PDF/DOCX/XLSX, `workflow_of()` inspects page headers (and up to `30` head scanned/suspect pages via `ocr_certificate`) to pick **`certificate`** (`_run_certificate` -> `tables.py` + `certificate.py`) or **`financials`** (`_run_financials` -> `deterministic.py` or `financials.py` with auto-OCR fallback up to `120` pages). Outputs figures to `POST /staging-values` (`CTS_PROPOSED_APIS=1`).

### Compact Lookup Table ("Which Document Enters Where?")

| I have this document... | Enters via `type_of_job` / Format | Deciding checks | Terminal Output & CTS Destination | Open Diagram |
|---|---|---|---|---|
| Digital/scanned Credit Agreement, Trust Deed, or **Sanction Letter** (`.pdf` / `.docx`) | `ONBOARDING` -> `bridge.py` | `routing.route(15p)` -> `deterministic` (keyword-free DOCX?) -> `run_document` (`run_agreement` + `run_scanned`) -> `reconcile` | Covenants & CPs (`<=50`/call) -> `POST /intermediate-covenants`; View box at `:8765` | [04](diagrams/04-execution-flow.svg), [06](diagrams/06-business-document-workflows.svg) |
| Amendment, Supplemental Deed, or **Waiver** (`.pdf` / `.docx`) | `AMENDMENT` -> `bridge.py` | `_preflight` (10p redline?) -> conformed extract vs `run_document` + `amendments.detect()` (`ADD/UPDATE/WAIVE/DELETE`) | Obligations + changes (`WAIVE` -> `SUSPENDED`) -> `POST /intermediate-covenants` + `evidence.changes[]` | [06](diagrams/06-business-document-workflows.svg) |
| Compliance / Security Cover Certificate (`.pdf`, e.g., `cert-maithon`) | `MONITORING` / `ASSESSMENT` | `workflow_of()` matches `looks_like_certificate()` -> `tables.py` (`udr` Tier 1 / PDFium Tier 2) + `ocr_certificate` + recompute + breach guard | Reported figures & held printed levels -> `POST /staging-values` | [01](diagrams/01-document-journey-sequence.svg), [06](diagrams/06-business-document-workflows.svg) |
| Financial Statements / Balance Sheet (`.pdf` / `.xlsx` / `.csv`) | `MONITORING` / `ASSESSMENT` | CSV -> `financials`; XLSX/PDF -> `deterministic` (`DET_TABLE` via `calamine`) else `financials.extract()` (<=120p OCR if scanned) | Balance-sheet / P&L / derived metrics -> `POST /staging-values` | [05](diagrams/05-file-format-routes.svg), [06](diagrams/06-business-document-workflows.svg) |
| Wrong flow upload / Password PDF / Unsupported `.doc`/`.xls` / Outside `DPS_ALLOWED_INPUT_ROOTS` | Any | `bridge.claim` validation OR `routing.route` (`WORKFLOW_MISMATCH`) | Zero callbacks; CTS `cov_document_job.status='ERROR'` with 1-line `error_message` | [04](diagrams/04-execution-flow.svg), [07](diagrams/07-status-failure-recovery.svg) |

---

## 4. Verified Technology, Models & Deterministic Rule Inventory

Every component, dependency version, model checksum, runtime, and deterministic rule below was directly verified from imports, `importlib.metadata`, [`models/SHA256SUMS`](../../models/SHA256SUMS), and source files at commit `63b9d66`.

| ID | Purpose & Module / Function | Lang | Verified Library & Version | Model / Runtime | Inputs -> Outputs | Execution Location & Mode | Deterministic Rules / Key Source |
|---|---|---|---|---|---|---|---|
| **B1** | CTS poller, priority lane scheduler & outbox ([`cts/bridge.py`](../../src/dps/cts/bridge.py), [`cts/client.py`](../../src/dps/cts/client.py), `main`, `process_one`) | Py | `SQLAlchemy 2.1.9`, `PyMySQL 1.2.4`, `cryptography 50.0.2`, `httpx 0.29.0` | — (Fernet AES token cache) | `cov_document_job` rows -> `cov_dps_*` DB commit + CTS HTTP JSON | Local Host Process (**Default**, `dps-bridge`) | `SINGLE` vs `BULK` burst (`>=4` in 60s), `slot_may_take_bulk()`, fenced `updated_at` (`30s` beat / `300s` stale), `10,20,40s` backoff |
| **A1** | Evidence View & Job API ([`service/api.py`](../../src/dps/service/api.py)) | Py | `fastapi 0.165.0`, `starlette 1.10.0`, `uvicorn 0.55.0`, `pydantic 2.12.5`, `pypdfium2 5.15.2` | — | HTTP Bearer + `evidence_id`/`fact_id` -> `ev.v3` JSON or PNG image | Local Host `:8765` (**Default** via `uvicorn`; worker opt `DPS_RUN_WORKER=1`) | Constant-time `hmac.compare_digest` Bearer check, fail-closed `DPS_ALLOWED_INPUT_ROOTS` ([`api.py:48-100`](../../src/dps/service/api.py#L48-L100)) |
| **S1** | Unified & Engine SQL store ([`service/repo.py`](../../src/dps/service/repo.py), [`service/db.py`](../../src/dps/service/db.py), [`service/rate_limit.py`](../../src/dps/service/rate_limit.py)) | Py/SQL | `SQLAlchemy 2.1.9`, SQLite stdlib WAL, `psycopg 3.3.10` | — | Leases, facts, evidence, outbox, cluster rate reservations -> SQL rows | In-process SQL (**Default:** SQLite WAL; **Opt:** Postgres 15+ via `DPS_DB_DSN`) | Dialect-neutral `tx(lock=True)` (`BEGIN IMMEDIATE` / `FOR UPDATE`), AIMD cluster TPM/RPM bucket (`250k TPM / 250 RPM` in `scripts/start.ps1`) |
| **P1** | `v3_hybrid` PDF parser ([`parsing/hybrid_parser.py`](../../src/dps/parsing/hybrid_parser.py), `parse_pdf`) | Py | `pypdfium2 5.15.2`, `rapidocr 3.10.0`, `pillow 13.0.0`, `numpy 2.5.5`, `zstandard 0.23.0` | Bundled/local `PP-OCRv6` small ONNX on `onnxruntime 1.32.0` (opt `openvino 2026.4.1` via `DPS_OCR_RUNTIME`) | PDF path + SHA -> `udr.v2` zstd partitions + `tables` | In-process thread (**Default in `.env.example`:** `DPS_PARSER_ENGINE=v3_hybrid`) | `PDFIUM_LOCK`, `150 DPI` clamped `1800px`, orientation retry `90/180/270` + inverse pt projection, `geotable.extract_tables()` |
| **P2** | Frozen Parser V1 ([`src/ctsdps/`](../../src/ctsdps), [`parsing/parser_pool.py`](../../src/dps/parsing/parser_pool.py)) | Py | `pypdfium2 5.15.2`, `rapidocr 3.10.0`, `openvino 2026.4.1`, `onnxruntime 1.32.0`, `camelot-py 2.2.0`, `pdfplumber 0.11.11`, `pdfminer.six 20260107`, `lxml 6.1.3`, `shapely 2.2.0`, `pyclipper 1.4.0`, `psutil 7.2.2`, `zstandard 0.23.0` | **5 ONNX models (`models/SHA256SUMS`):** `PP-OCRv6_det_tiny/small`, `rec_tiny/small`, `ch_ppocr_mobile_v2.0_cls_mobile` on `openvino` (def) / `onnxruntime` | Document path -> `udr.v2` (`content/`, `tables/`, `quality-report.json`, `provenance.json`) | Isolated `python -I` subprocess daemon (**Code Default**, `DPS_PARSER_PROCS=1`, `3072 MB` RSS / `25` task recycle) | Flow D `200->300 DPI` digit/weak-line retry (`<0.85`), `geotable` + Camelot (`>=0.6`), Flow W `docx_numbering`, streaming OOXML `xlsx_parse`, `csv_parse` |
| **P3** | `TableFormer` scan table ML ([`ctsdps/.../tableformer_worker.py`](../../src/ctsdps/parsing/pdf/tableformer_worker.py)) | Py | Uninstalled (`docling` not in `requirements/lock.txt`) | Docling `TableFormerMode.ACCURATE` | Cropped table image -> cell grid | Subprocess via `CTSDPS_HEAVY_PYTHON` (**Disabled/Unimplemented** in this build: `""`) | Falls back safely to `geotable` on OCR lines |
| **F1** | Fast inspection, preflight & zero-LLM fast paths ([`fast_pass.py`](../../src/dps/extraction/fast_pass.py), [`preflight.py`](../../src/dps/pipeline/preflight.py), [`deterministic.py`](../../src/dps/extraction/deterministic.py), [`routing.py`](../../src/dps/pipeline/routing.py)) | Py | `pypdfium2 5.15.2`, `python-calamine 0.9.1`, `openpyxl 3.1.5`, `python-docx 1.2.0` | — | File path -> `Page[]`, OOXML flags, `DET_TABLE` / `DET_NO_COVENANTS` | In-process (**Default**; `DPS_SUBSET_SCAN_ENABLED` false in code, true in `.env.example`) | ZIP bounds (`200 MB / 2500 parts`), `image_share > 0.35`, canonical header map, 15-page `routing.route()` |
| **E1** | Structure, PII masking & LLM dispatch ([`structure.py`](../../src/dps/parsing/structure.py), [`planner.py`](../../src/dps/pipeline/planner.py), [`privacy.py`](../../src/dps/rules/privacy.py), [`wire.py`](../../src/dps/export/wire.py), [`extractor.py`](../../src/dps/extraction/extractor.py)) | Py | `httpx 0.29.0`, `h2 4.4.1`, `openai-compatible HTTPS` | **External:** `AZURE_DEPLOYMENT` (`gpt-6.1-sol`, API `2025-04-01-preview` — remote model internals & exact weights cannot be verified locally) | Tagged sentences / masked packs -> raw covenant items & exclusions | In-process + **External HTTPS** (**Default** on non-fastpath jobs; `DPS_HTTP2=0`) | `8%` edge strip, cross-page stitch, G1 coverage conservation, `⟦PII:…⟧` masking, `2800`-tok packs, `compact_tuple`/`strict_schema`, G4 micro-retry + `35s` hedge |
| **W1** | Certificate, financials & amendment extractors ([`certificate.py`](../../src/dps/extraction/certificate.py), [`tables.py`](../../src/dps/parsing/tables.py), [`ocr_certificate.py`](../../src/dps/parsing/ocr_certificate.py), [`financials.py`](../../src/dps/extraction/financials.py), [`amendments.py`](../../src/dps/extraction/amendments.py)) | Py | `pypdfium2 5.15.2`, `rapidocr 3.10.0`, `onnxruntime 1.32.0` | Same `PP-OCRv6` small / `cls` ONNX + external Azure LLM | Pages + UDR tables -> figures, compliance flags, change ops | In-process (**Default** per `workflow_of`) | Tier 1 UDR grid + Tier 2 char boxes, `READ_SCALE=3.0` (`216 DPI`) OCR, certificate ratio recompute, `COVENANTS_NOT_COMPLIED`, 10-page redline check |
| **V1** | Quality gates, normalizers & reconciliation ([`gates.py`](../../src/dps/rules/gates.py), [`numbers.py`](../../src/dps/values/numbers.py), [`periods.py`](../../src/dps/values/periods.py), [`resolver.py`](../../src/dps/rules/resolver.py), [`reconcile.py`](../../src/dps/rules/reconcile.py)) | Py | `rapidfuzz 3.14.6`, Python `ast` | — | Model items + UDR parse -> grounded/flagged `facts`, `bbox`, `approvable` | In-process (**Default**) | R1 `partial_ratio >= 88`, US/Indian/EU numerals, ambiguous `$` & `dd/mm` holds, depth-3 BFS defs & safe `ast.parse`, `>=85%` word / digit UDR align |
| **C1 / G1 / T1** | Optional add-ons: [`cascade.py`](../../src/dps/extraction/cascade.py), [`okf_graph.py`](../../src/dps/export/okf_graph.py), [`tracing.py`](../../src/dps/observability/tracing.py), [`telemetry.py`](../../src/dps/observability/telemetry.py) | Py | Optional: `opentelemetry-sdk 1.45.2`, `opentelemetry-exporter-otlp-proto-http 1.45.2`, `opentelemetry-instrumentation-threading 0.66b2` | External Phoenix UI (`localhost:6006`) + Frontier Azure endpoint | Committed facts -> E1–E4 escalation, OKF JSON, OTLP traces/metrics | **Default OFF** (`DPS_BARGAIN_CASCADE_ENABLED`, `DPS_ENABLE_OKF_EXPORT`, `DPS_TRACE_ENDPOINT`, `DPS_METRICS_ENDPOINT`) | `cascade.py` E1–E4 + logprob/consistency fallback; `okf_graph.py` chronological graph; OTel no-op if unconfigured |

*Unverifiable external internals:* Azure OpenAI server-side model weights, quantization, and Microsoft prompt-cache eviction rules are external to DPS (`gpt-6.1-sol-2026-09-29` was reported by API responses in our live trace); the CTS Java Core backend (`:9315`) is also external and tested locally via [`tests/fakes/fake_cts_api/fake_cts.py`](../../tests/fakes/fake_cts_api/fake_cts.py).

---

## 5. Failure, Status, Recovery, Evidence & Provenance

### Job Lifecycle, Failures & Crash Recovery

[![Status, Failure & Recovery](diagrams/07-status-failure-recovery.svg)](diagrams/07-status-failure-recovery.svg)
*(Editable source: [07-status-failure-recovery.mmd](diagrams/07-status-failure-recovery.mmd))*

A critical design principle in DPS V4 is **keeping four distinct concepts separate**:

1. **Process Execution / Worker Survival (`cov_dps_job.status` + leases):**
   - If a worker crashes mid-extract (`QUEUED`/`PARSING`/`EXTRACTING`/`VERIFYING`), CTS `updated_at` expires after `STALE_S = 300 s`, allowing another worker to reclaim in **`RESTART`** mode.
   - If a worker crashes **after** `repo.commit_results()` moved `cov_dps_job.status` to **`DELIVERING`**, the next worker's `repo.claim()` returns **`mode="DELIVER"`** and resends only un-ACKed `dps_retry` rows — **zero re-parse and zero duplicate LLM calls**.
   - On HTTP `401/403` from CTS, DPS burns **zero attempts**, releases the lease, and pauses `AUTH_PAUSE_S = 300 s` before re-logging in. On `5xx`/`429`/timeout, outbox retries at `10, 20, 40 s` (`DPS_RETRY_DELAYS_S`), marking `ERROR` + `DEAD_LETTER` only when exhausted.
2. **Job Completion (`cov_document_job.status`):** Binary to CTS — strictly `COMPLETED` (with all outbox batches verified) or `ERROR` (sanitized 1-line reason; zero partial rows treated as complete).
3. **Extraction & Reconciliation Quality (`dps_engine_job.state`, `fact.state`, `needsCheck`):** Inside `COMPLETED` results, DPS explicitly exposes quality:
   - `approvable`: all critical facts reconciled + zero routing/completeness gaps.
   - `review_ready`: results preserved, specific items carry `needsCheck=true` + `checkReasons` (e.g., `GATE_NEEDS_CONFIRMATION`, `CURRENCY_AMBIGUOUS`, `PERIOD_AMBIGUOUS_FORMAT`, `OPERATOR_UNPROVEN`, `FACT_UNRESOLVED`, `COVENANTS_NOT_COMPLIED`), and `cov_document_job.error_message` warns `"N items saved; items marked 'needs check' must be confirmed: ..."`.
   - `incomplete`: `"DPS could not finish every check; ..."` — readable pages saved, unread/failed regions blocked from `approvable`.
   - **Code precision check:** `dps_engine_fact.state` only ever stores `"grounded"`, `"grounded_fuzzy"`, `"needs_confirmation"`, or `"unresolved"`. The string `"VERIFIED"` appears only in a read-check guard (`gates.py:848`) and comment; `"REVIEW_REQUIRED"` and `"REJECTED"` belong solely to `udr.v2` parser quality/manifests ([`schemas.py:22,185`](../../src/ctsdps/udr/schemas.py#L22)); `"partial_failure"` does not exist anywhere in `src/`.
4. **Business Approval (`review_status` / CTS Maker-Checker):** Performed externally by human reviewers in CTS UI.

### Saved Data Relationships & Reverse Source Traceability

[![Data Provenance Lineage](diagrams/08-data-provenance-lineage.svg)](diagrams/08-data-provenance-lineage.svg)
*(Editable source: [08-data-provenance-lineage.mmd](diagrams/08-data-provenance-lineage.mmd))*

**How to trace any CTS value back to the exact original source:**
1. **Start at CTS (`cov_applied_covenant_intermediate` or `cov_staging_value`):**
   - For a covenant row, inspect `snapshot_json` -> read `evidenceId` and `dpsKey`. Call `GET /dps/v1/covenant-evidence/{evidenceId}` (on `:8765`, reading `cov_dps_evidence.payload_json`).
   - For a staging figure, read `payload_json.dpsFactId` (or look up `cov_dps_fact` by `dps_job_id` + `dps_key`).
2. **Locate exact document coordinates inside `evidence[]`:**
   - **PDF:** use `page` (`1`-based), `pageSize` (`width`, `height` in PDF points), `boxes` (top-left `[x0, y0, x1, y1]`), `quote`, `section`, `clause` — or fetch the highlighted crop PNG at `GET /dps/v1/evidence/{factId}`.
   - **DOCX / XLSX / CSV:** read `locator` (e.g. `docx_block:...`, `xlsx_cell:Sheet1!C14`) — or query `GET /dps/v1/evidence/{factId}` for exact JSON cell formula / `CACHED_UNVERIFIED` status / source text.
3. **Audit why any flag fired (`needsCheck = true`):**
   - Read `checkReasons` on `:8765` / CTS payload, or join `factId` -> `dps_engine_fact.reasons_json` (which retains every recompute delta, ambiguity tag, and `R1–R4` status) and `dps_engine_job.parse_run_id` -> `udr.v2` `manifest.json` + `quality-report.json`.

---

## 6. Inspection Basis, Verification Coverage & Remaining Gaps

- **Inspected Git Revision:** `63b9d663e3896dfafe8f2a374608d9f18ab7e646` (branch `v4-release`, post-setup/doc hardening commit).
- **Verified by Live Execution on `63b9d66`:**
  - Mixed PDF (`DIGITAL + SCANNED OCR + structured_grid table + recompute + breach guard`) monitoring certificate route: `scripts/demo.py out/guide-trace-maithon --doc cert-maithon` (`64.5 s`, `COMPLETED`, `13` figures).
  - Onboarding digital PDF (`ONBOARDING` + `udr.v2` + `intermediate-covenants` + `cov_dps_evidence` `ev.v3` locator): `scripts/demo.py out/guide-trace-wb9085 --doc onb-wb9085` (`17.5 s`, `COMPLETED`, `57` covenants).
  - Setup & offline suite run on `63b9d66`: `scripts/setup.ps1 -SkipPackages -NonInteractive` (`0`), `ruff check src tests tools` (clean), `pytest --ignore=tests/performance --ignore=tests/eval` (`409 passed, 16 skipped`).
- **Verified by Direct Source Inspection Only (Not Freshly Re-executed for This Guide):**
  - `frozen_ctsdps` `parser_pool.py` IPC JSON-lines protocol (active `.env` ran `v3_hybrid`, whereas offline unit/contract tests exercise `parser_pool` + `ctsdps` readers).
  - Live PostgreSQL 15+ dialect execution (`15` Postgres tests skipped while Docker is stopped; verified via SQLite WAL + schema inspection of `repo.py` / `migrations/*.sql`).
  - Live `AMENDMENT`, `XLSX`, `DOCX`, `CSV`, optional `BARGAIN` cascade (`DPS_BARGAIN_CASCADE_ENABLED`), optional `OKF v0.3` export (`DPS_ENABLE_OKF_EXPORT`), and optional Arize Phoenix / OTel emitters.
- **Confirmed Implementation Gaps Found While Inspecting (at baseline `63b9d66`, plus 2026-12-13 Addendum below):**
  1. No `POST` review/approval endpoint in `api.py` (human approval updates are external to DPS even though `/api/data/values` queries `review_status IN ('accepted', 'edited')`).
  2. CTS `O1` formula-validation API and `O2` `/auth/refresh` endpoint are not called (refresh columns in `dps_auth_token` sit unused).
  3. `TableFormer` (`CTSDPS_HEAVY_PYTHON`) is absent/uninstalled, `v3_hybrid` omits cross-page table `_carry_header` and Camelot fallback, and `csv_parse.py` omits `utf-16` support present in `deterministic.py`.

### Revision Addendum: `2026-12-13` Post-Audit Hardening (`A-01..A-19`, `P-01..P-06`, `§6.8`, `O-01..O-06`)

Following the 2026-12-13 independent audit, DPS V4 (`4.0.0`) added these verified code changes across `src/dps/` while preserving frozen `src/ctsdps/` (`57372c21`):
- **Amendments & Routing (`A-01`, `A-02`, `A-04`, `P-03`, `P-04`):** Widened `amendments.py` change patterns + `detect_with_llm` fallback (`AMENDMENT_OPS_NOT_READ` when `0 ops` on letters; never `conformed_copy`), safe `effective_date()` excluding recitals/quoted Closing Dates (`EFFECTIVE_DATE_FROM_SIGNATURES`), `redline.py` `1.3x` parallel band OCR, `worker.py` targeted section subsetting (`DPS_AMENDMENT_TARGETED=1`), and cover-title vs citation separation in `routing.py` (plus skipping leading blank cover pages).
- **Currencies, Locales, Financial & Certificate Guards (`A-03`, `A-05`, `A-06`, `A-07`, `A-08`, `A-10`, `A-17`, `A-18`, `A-19`):** `"Sri Lanka Rupees"` (`LKR`) checked before `SR` (`SAR`) with word boundaries; `financials.py` `narrative_financial_pages()` fallback (`A-05`); `certificate.py` ratio numerator/denominator extraction + `CERT_AMOUNT_NOT_EXTRACTED` coverage gate (`A-06`); redacted `VALUE_NOT_STATED` + pricing/representation exclusion; `structure.py` decimal count-check fix & `compound_limits()` (`alternativeLimits`); `periods.py` fiscal ranges & `THEREAFTER`; `TEUR` single-dot locale ambiguity; scoped `_waived_sections`.
- **Stability, Dedupe, Reconciliation & Intake (`A-09`, `A-11`, `A-12`, `A-13`, `A-14`, `A-15`, `A-16`):** Magic-byte & OOXML ZIP content checks in `preflight.py`; order-independent figure `dpsKey`, `OPERATOR_AMBIGUOUS`, `temperature=0` fallback & cross-store pack cache; section CP collapse (`CP_COLLAPSED`) & multi-evidence financial covenant merge; sentence keyword+unit evidence check (`bridge._locate_evidence`); DOCX `b.label`/table `unit_seq` alignment, OCR quote resolution, and `_GATE_CRITICAL_PREFIXES` scoping in `reconcile.py`.
- **Throughput, Tokens & Operations (`P-01`, `P-02`, `P-06`, `§6.8`, `O-01..O-06`):** `run_scanned.py` switched to OCR-text-first + lazy per-page rendering + `DPS_MAX_VISION_IMAGES=60` + stamp/signature page skipping; `run_agreement.py` added `DPS_EFFORT_PACKS=low`, per-pack `max_tokens` caps, and sentence dedupe (`DUPLICATE_OF`); `bridge.py` added idle dynamic bulk slot yield (`DPS_DYNAMIC_BULK_SLOTS=1`), startup CTS auth check, `DPS_RETENTION_DAYS=90` default, and per-job `cov_dps_job.metrics_json["usage"]`; `fast_pass.py`/`deterministic.py` switched to XXE-safe `lxml` (`S314=0`); `api.py` added security headers & RPM rate limiting; non-holdout answer sets committed under `tests/fixtures/labels/answer-set/`, `scripts/build_wheel.py` rebuilt `dist/dps-4.0.0-py3-none-any.whl`, and `.github/workflows/ci.yml` configured.

---

## Appendix: Proposed Changes & Unresolved Open Questions

*(Strictly separated from verified current behavior above. See [`MEETING-2026-12-10-decisions-and-open-points.md`](../decisions/meetings/MEETING-2026-12-10-decisions-and-open-points.md) and [`known-issues.md`](../operations/known-issues.md) for full developer/architect history.)*

- **Open CTS Integration Items (`O1–O8`, `R1–R9`):**
  - **`O1` Formula Validation API:** Waiting for CTS endpoint contract.
  - **`O2` Token Refresh / Service Account:** Currently re-logs in cleanly via `/api/v1/auth/login` when `<120 s` to expiry; refresh endpoint contract pending.
  - **`O5` `ASSESSMENT` Job Type:** Aliased to `monitoring` until final confirmation.
  - **`O8` Staging-Values Endpoint:** Implemented (`CTS_PROPOSED_APIS=1`) and accepted gracefully on `404/405/501` while staging API finalizes in all environments.
- **Deferred Architecture Enhancements (Not Enabled by Default):**
  - Enabling **PostgreSQL 15+** (`DPS_DB_DSN`) across multi-worker hosts after staging PG verification (`0` skips).
  - Evaluating **BARGAIN Tier-2 Cascade** (`DPS_BARGAIN_CASCADE_ENABLED=true`) and **OKF `v0.3` Deal Graph Export** (`DPS_ENABLE_OKF_EXPORT=true`) once Phase-2 rollout gates are approved.
  - Supporting `v3_hybrid` cross-page table header carryover and scanned-table `TableFormer` only if CPU/RAM budgets permit (`DPS_PARSER_MAX_RSS_MB=3072`).
