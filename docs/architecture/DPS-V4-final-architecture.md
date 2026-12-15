# DPS V4 (`4.0.0`) Deep Final Architecture Specification & Implementation Plan

> **Document Status:** Authoritative Final Architecture Blueprint (`DPS-V4-FINAL-ARCH`)
> **Target Repository & Package:** `DPS-V4` (branch `main`, formerly `v4-release`, package `dps == 4.0.0`, frozen `src/ctsdps/**` preserved byte-exact at `code_sha256 = 57372c217c2d66b293488d05d72655eb87806365a6a58a92c89ca0015e3a1e28`).
> **Companion Visual Guide:** See [../architecture-guide.md](architecture-guide.md) and verified diagrams in [../diagrams/](diagrams) (`01`–`08`).
> **Target Hardware:** CPU-first Windows / Linux laptop & single-node server (`~16 GB` RAM, `2 GB` VRAM, zero GPU requirement for extraction or OCR).

---

## 1. System Boundary & Strict CTS Isolation Contract

DPS is strictly an **extraction and evidence-verification engine**. It **never** reads approved covenant baselines from CTS (`cov_covenant_master` is never accessed), **never** creates tables inside CTS MySQL, and **never** mutates CTS domain tables outside the narrow agreed interface.

| Boundary | Exact Interface | Guarantees & Constraints |
|---|---|---|
| **CTS DB (`CTS_DB_URL`)** | `SELECT` & fenced optimistic `UPDATE` on `cov_document_job` (`status`, `updated_at`, `error_message`) + optional read of `cov_document_upload.sha256` | Single-table grant compatible (`_has_column` + try/except fallback when `cov_document_upload` is absent). Fenced CAS (`WHERE status = :s AND updated_at = :u`) prevents split-brain double claims. One-line sanitized progress/errors (`<= 255` chars, secrets & SQL stripped). |
| **CTS Auth (`:9315`)** | `POST /api/v1/auth/login` | Unified DB-locked single-flight token cache (`dps_auth_token`, encrypted via Fernet/key), proactive refresh before expiry, single 401 re-login, and `AUTH_PAUSE_S` circuit breaker (`auth_blocked_gauge`). |
| **CTS Covenant Save (`:9315`)** | `POST /api/v1/document-jobs/{jobId}/intermediate-covenants` | Batches of `<= 50`. Strictly omits `covenantId`, `onboardingStatus`, `thresholdSource`, and `cronExpression`. `snapshotJson` `< 200` chars carrying `evidenceId`. Verifies `jobId`, `cpId`, and `createdCount + updatedCount == sent` (`SaveIncomplete` retry on mismatch). |
| **CTS Monitoring Save (`:9315`)** | `POST /api/v1/document-jobs/{jobId}/staging-values` | Optional (`DPS_STAGING_OPTIONAL=true`, `CTS_PROPOSED_APIS=1`): persists compliance certificate / financial statement extracted figures without crashing on `404/405/501`. |
| **DPS Unified Store (`DPS_DB_DSN`)** | Separate PostgreSQL 15+ or SQLite WAL (`./work/dps.db`) | Holds `cov_dps_job` (incl. per-job `metrics_json["usage"]` tokens + USD cost, `DPS_RETENTION_DAYS=90`), `cov_dps_evidence`, `cov_dps_fact`, `dps_retry`, `dps_rate_bucket`, `dps_auth_token`, `dps_cascade_calibration`, and `okf_deal_graph`. Atomic outbox commit **before** any CTS HTTP callback. |
| **DPS View & Graph API (`:8765`)** | `GET /dps/v1/covenant-evidence/{evidenceId}`<br/>`GET /dps/v1/deal-graph/{cpId}`<br/>`GET /dps/v1/health`, `/ready`, `/metrics` | Bearer token (`DPS_SERVICE_TOKEN`). Sets security headers (`nosniff`, `DENY`, `no-store`, `no-referrer`) + RPM rate limit (`DPS_API_RATE_LIMIT_RPM=600`). Serves bounding-box/page locators, definition chains, formula ASTs, and optional OKF v0.3 graphs. |

---

## 2. End-to-End Architecture & Routing Topologies

### 2.1 System Component Architecture

```mermaid
flowchart TB
    CTS_UI["CTS Core / Portal"] -->|"1. INSERT PENDING\n(cov_document_job)"| CTS_MY[("CTS MySQL / SQLite\ncov_document_job ONLY")]
    CTS_UI -.->|"View Evidence / Deal Graph\nBearer DPS_SERVICE_TOKEN"| DPS_API["DPS FastAPI :8765\nEvidence + OKF v0.3 + Health + OTEL"]

    subgraph ORCH["Layer 1: Fair Dual-Lane Orchestrator & Outbox (bridge.py + repo.py)"]
        POLL["Adaptive Poller & Burst Detector\n(SINGLE vs BULK lanes, slots >= 4, reserved >= 2)"]
        CLAIM["Fenced CAS Claim + 30s Heartbeat\n(Stale 300s Resume DELIVERING if Outbox Committed)"]
        WF_TRIAGE["Monitoring Triage (workflow_of + Bounded OCR)\nPDF Digital + Scanned/Suspect -> Certificate vs Financials"]
        POLL --> CLAIM --> WF_TRIAGE
    end

    CTS_MY <-->|"Fenced SQL Claim / Progress / Terminal"| ORCH
    ORCH <--> DPS_DB[("Separate DPS Unified Store\nPostgreSQL 15+ / SQLite WAL\ncov_dps_job, cov_dps_evidence, cov_dps_fact,\ndps_retry, dps_rate_bucket, dps_auth_token, okf_deal_graph")]
    DPS_API --> DPS_DB

    subgraph INGEST["Layer 2: Streaming Intake & Zero-LLM Native Fast Paths"]
        PRE["Streaming 64 KiB SHA-256 + Root/Size/Page Guard\n+ Parser-Aware Single-Flight Key"]
        FP["fast_pass.py: Unicode/Acronym _quality(), Sniffed CSV,\nStrict+Transitional OOXML Audit, Hidden Sheet Audit"]
        DET["deterministic.py: Multi-Enc CSV + Calamine Visible-Sheet\nXLSX Screen (~11-14x) + Zero-LLM Non-Cov DOCX"]
        PRE --> FP --> DET
    end

    WF_TRIAGE --> INGEST

    subgraph PARSER["Layer 3: Dual-Engine CPU-First Parser Layer (Shared Parse Run -> Certificate & Reconcile)"]
        ENG_HYB["Default Production (v3_hybrid): In-Process PDFium + geotable\n+ Thread-Safe RapidOCR (1800px Clamp, 63-149 MB RSS, Fail-Closed REVIEW_REQUIRED)"]
        ENG_CTSDPS["Legacy / Audit Fallback (frozen_ctsdps 0.2.0rc1)\nWarm python -I Daemon + SHA-256 Guard (57372c21...)"]
    end

    INGEST -.->|"Speculative Parallel PDF Parse (shared with _run_certificate & _reconcile_job)"| PARSER

    subgraph FLOWS["Layer 4: 4 Workflow Engines"]
        F_ONB["ONBOARDING\nstructure (xpage, latch prune) -> planner (2800 tok cap)\n-> wire prefix cache + residual + resolver AST (depth-3 BFS)"]
        F_AMD["AMENDMENT\nChange ops (UPDATE/ADD/WAIVE/DELETE) + Redline OCR Preflight\n-> OKF v0.3 Chronology Graph (Optional: DPS_ENABLE_OKF_EXPORT=false)"]
        F_CERT["MONITORING: certificate\nTier-1 geotable (shared parse) + ocr_certificate (numpy-safe)\n-> Math Recompute + Printed Level Hold"]
        F_FIN["MONITORING: financials\nBounded Scanned/Suspect OCR Fallback -> IFRS/German/Multilingual\nBasis/Scale/Duration Binding + Derived Ratios (NEEDS_CONFIRMATION)"]
    end

    DET -- "Non-Canonical / PDF / Complex DOCX" --> FLOWS
    DET -- "Canonical Table / Zero-Covenant DOCX" --> VERIFY

    subgraph VERIFY["Layer 5: Verification, Reconciliation & Atomic CTS Delivery"]
        GATES["gates.py: G1 Coverage, Valueless Count-Check Block,\nLender Subject Hold, Period Completion, R1 Anchor"]
        REC["reconcile.py: Exact File/Version/Parser Identity + Number/Unit/Table\nGrounding -> approvable vs review_ready Blockers"]
        DELIV["repo.commit_results() -> Atomic Outbox -> POST /auth/login\n-> POST /intermediate-covenants (<=50) /staging-values -> Terminal CTS Status"]
        GATES --> REC --> DELIV
    end

    FLOWS --> VERIFY
    PARSER --> F_CERT
    PARSER --> REC
    DELIV --> CTS_MY
```

### 2.2 Four-Workflow Routing, Fallback & Failure Recovery State Machine

```mermaid
flowchart LR
    JOB["CTS PENDING Job\n(type_of_job)"] --> T{"type_of_job?"}

    T -- "ONBOARDING / AMENDMENT" --> NATIVE_CHK{"DOCX / XLSX / CSV?"}
    NATIVE_CHK -- "Yes & Non-Cov / Canonical" --> DET_OUT["DET_FAST Zero-LLM Settlement\n(+ OOXML / Hidden / Encoding Audit)"]
    NATIVE_CHK -- "PDF or Covenant Text" --> SPEC_PARSE["Start Speculative UDR Parse\n(Cancelled on Abort/Incomplete)"]
    SPEC_PARSE --> ROUTE{"_route(): Window Agreement vs Cert\n& _confirm_route()"}
    ROUTE -- "MISMATCH" --> HOLD_R["incomplete (Facts Preserved Provisional)"]
    ROUTE -- "OK / AMBIGUOUS" --> LLM_PASS["Cross-Page Split + Prune Latch\n-> Compact Wire / BARGAIN Cascade -> Residual"]

    T -- "MONITORING / ASSESSMENT" --> DIG["fast_pass.read() Digital Text Check"]
    DIG -- "Cert Title (p1-p3) or\nCovenant Report (>=2 hits)" --> CERT_FLOW["certificate.extract\n(Shared UDR Tables + ocr_certificate)"]
    DIG -- "Digital Statement Headings" --> FIN_FLOW["financials.extract"]
    DIG -- "No Digital Match & PDF Has\nSCANNED or TEXT_SUSPECT" --> OCR_TRIAGE["Bounded OCR Triage\n(First <= 30 Scan/Suspect Pages)"]
    OCR_TRIAGE -- "Cert / Covenant Report Detected" --> CERT_FLOW
    OCR_TRIAGE -- "No Cert Heading Found" --> FIN_OCR["financials with Scan/Suspect OCR\n(Up to 120 Pages Before NO_STATEMENT_PAGES)"]

    DET_OUT --> RECON["reconcile() Verification"]
    LLM_PASS --> RECON
    CERT_FLOW --> RECON
    FIN_FLOW --> RECON
    FIN_OCR --> RECON

    RECON -->|"All Packs Failed (After Retries)"| ERR["CTS ERROR (Sanitized Message, 0 Callbacks)"]
    RECON -->|"Incomplete Checks"| INC["CTS COMPLETED (incomplete_reasons surfaced, Review Required)"]
    RECON -->|"review_ready / approvable"| OUTBOX["Atomic DB Outbox -> Sequential Batch Callback\nRetry 10s,20s,40s -> ACKED -> CTS COMPLETED"]
```

### 2.3 Complete Data Flow Diagrams (DFD Level 0, Level 1, Level 2)

#### Level 0: Context DFD (External Entities & Trust Boundaries)

```mermaid
flowchart LR
    DEV["CTS Users / Maker-Checker"] -->|"Upload Document (PDF/DOCX/XLSX/CSV)"| CTS_PORTAL["CTS Portal & Core Backend"]
    CTS_PORTAL -->|"INSERT PENDING row\n(job_id, doc_id, document_location, cp_id, type_of_job)"| CTS_DB[("CTS MySQL\ncov_document_job ONLY")]
    DPS(("DPS V4 System\n4.0.0")) <-->|"Fenced Claim / 30s Heartbeat / Progress\nTerminal Status (COMPLETED | ERROR)"| CTS_DB
    DPS -->|"POST /api/v1/auth/login\nPOST /intermediate-covenants (<=50/batch)\nPOST /staging-values (optional)"| CTS_GW["CTS API Gateway (:9315)"]
    CTS_PORTAL -->|"GET /dps/v1/covenant-evidence/{evidenceId}\nGET /dps/v1/deal-graph/{cpId} (:8765)"| DPS
    DPS -->|"HTTPS Prompts (compact_tuple / vision masked)\nNo Secrets or PII Pages Sent"| AZURE["Azure OpenAI\n(gpt-6.1-sol / Tier-1 + Tier-2)"]
    AZURE -->|"Extracted Structured JSON Rows & Reasons"| DPS
    DPS <-->|"Read/Write Own Persistent State\n(No CTS Tables Created)"| DPS_STORE[("DPS Unified Store\nPostgreSQL 15+ / SQLite WAL")]
```

#### Level 1: System & 4-Workflow Process DFD

```mermaid
flowchart TB
    EXT_FS[("Document Storage\nPDF / DOCX / XLSX / CSV")] -->|"64 KiB Streamed Bytes"| P1["1.0 Preflight & SHA-256 Guard\n(preflight.py)"]
    D_CTS[("CTS cov_document_job")] -->|"PENDING / Stale Row"| P0["0.0 Dual-Lane Scheduler\n(bridge.py: SINGLE >= BULK, slots=4, res=2)"]
    P0 -->|"Job Context + File Path"| P1
    P1 -->|"Verified SHA + Workflow Triage (workflow_of + Bounded OCR)"| P2{"2.0 Workflow Router & Fast Path"}

    P2 -->|"Canonical CSV/XLSX or Zero-Cov DOCX ($0 LLM)"| P3A["3A. DET_FAST Extractor\n(deterministic.py + calamine)"]
    P2 -->|"ONBOARDING PDF/DOCX"| P3B["3B. Agreement Pipeline\n(structure -> planner -> wire + resolver)"]
    P2 -->|"AMENDMENT PDF/DOCX"| P3C["3C. Amendment Pipeline\n(amendments -> redline preflight + OKF v0.3)"]
    P2 -->|"MONITORING: Certificate"| P3D["3D. Certificate Pipeline\n(shared UDR geotable + ocr_certificate -> recompute)"]
    P2 -->|"MONITORING: Financials"| P3E["3E. Financials Pipeline\n(bounded scan OCR -> IFRS/scale/basis -> DERIVED)"]

    P3B & P3C & P3D & P3E -->|"Candidate Facts & Locators"| P4["4.0 Deterministic Gates & Reconcile\n(gates.py + reconcile.py + v3_hybrid/ctsdps)"]
    P3A -->|"DET_CALC Items"| P4
    P4 -->|"Verified / Held Facts + Evidence + Outbox"| D_DPS[("D2: DPS Unified Store\ncov_dps_job, cov_dps_fact,\ncov_dps_evidence, dps_retry")]
    D_DPS -->|"Unacked Outbox Rows"| P5["5.0 Delivery & View Server\n(bridge._deliver + api.py :8765)"]
    P5 -->|"JWT Auth + <=50-row Callbacks"| EXT_GW["CTS Gateway :9315"]
    P5 -->|"Evidence JSON (ev.v3) & OKF Graph"| CTS_UI["CTS UI (:8765 Client)"]
```

#### Level 2: Extraction, Parsing, Verification & Atomic Outbox Delivery DFD

```mermaid
flowchart LR
    IN["PDF / Native File"] --> SPLIT["2.1 Split Native Digital vs Scan/Suspect\n(fast_pass.py + preflight.py)"]
    SPLIT -->|"Digital PDF / Native"| SPEC["2.2 Speculative UDR Parse (v3_hybrid PDFium + geotable)\nReused by _run_certificate & reconcile"]
    SPLIT -->|"Digital Text Pages"| STR["2.3 Cross-Page Stitch & Safety-Latched Pruner\n(structure.py: 100% G1 Coverage)"]
    SPLIT -->|"Scanned / TEXT_SUSPECT Pages"| SCAN["2.4 OCR-Text-First & On-Demand Lazy Render\n(run_scanned.py / ocr_certificate.py / vision.py; <=60 images)"]
    SCAN -->|"Privacy Gate Masking (privacy.py)"| VLM["2.5 Masked Vision / Text Calls\n(SQL Rate Bucket + AIMD 429 Breaker)"]
    STR --> PACK["2.6 Budget-Capped Planner + Prefix Cache\n(planner.py 2800 tok + wire.py >=1200 tok + cascade.py)"]
    PACK --> LLM["Azure OpenAI Structured Calls\n+ Residual Missed-Candidate Pass"]
    VLM & LLM & SPEC --> GATES["2.7 Verification Guards\n(R1 Numeric/Op, Count-Check Valueless Block,\nSubject Hold, Period Ranges, Recompute)"]
    GATES --> REC["2.8 Exact Reconcile Against Active Parser UDR\n(file SHA + code SHA -> approvable vs review_ready)"]
    REC -->|"ACID Transaction (commit_results)"| STORE[("cov_dps_evidence + cov_dps_fact\n+ dps_retry (DELIVERING)")]
    STORE -->|"Idempotent Loop (10s,20s,40s)"| POST["POST /intermediate-covenants & /staging-values\n(createdCount + updatedCount == sent)"]
    POST -->|"All Batches ACKed"| DONE["CTS COMPLETED / ERROR"]
```

---

## 3. Deep Keep / Fix / Replace Audit Across All 8 Architecture Layers

| # | Layer & Key Modules | Decision | Root Cause / Empirical Justification |
|---|---|---|---|
| **1** | **Orchestrator & Fair Scheduler** (`bridge.py`, `repo.py`, `rate_limit.py`) | **KEEP + FIXED** | Fenced CAS + SQLite WAL / PostgreSQL `repo.py` + DB-locked rate bucket delivered `0` DB lock errors and `0` unhandled HTTP `429`s. Atomic pre-claim bulk slot reservation + `DPS_JOB_SLOTS=4` / `DPS_SINGLE_RESERVED_SLOTS=2` cut interactive P95 wait to **`1.8 s`** (`[1.3s, 1.8s]`), and `bridge._results` mirrors `needsCheck` onto `MONITORING_VALUE` rows. |
| **2** | **Intake & Preflight** (`preflight.py`, `api.py`) | **KEEP + FIXED** | 64 KiB streaming SHA-256 avoids RAM spikes on `150 MB` PDFs; `reconcile.active_parser_id()` is included in `single_flight_key()` and `full_exhibit_key()` so `v3_hybrid` vs `frozen_ctsdps` caches never collide. |
| **3** | **Native Format Engine** (`fast_pass.py`, `deterministic.py`, `pyproject.toml`) | **FIXED** | Added namespace-agnostic Strict/Transitional OOXML audit (`tracked_changes`, nested tables), visible-sheet-only `SheetVisibleEnum.Visible` `python-calamine` XLSX pre-screen (`11–14x` faster), and multi-encoding CSV delimiter sniffing. Pinning missing `python-calamine==0.9.1` in `pyproject.toml` prevents install drift on developer machines. |
| **4** | **CPU-First PDF & OCR Parser** (`hybrid_parser.py`, `vision.py`, `ocr_certificate.py`, `parser_pool.py`) | **REPLACE DEFAULT ENGINE (`v3_hybrid`) + FIX DAEMON** | On `SLT-232p`, `v3_hybrid` ran `2.99x` faster (`33.68s`, `0` false review, `149.3 MB` RSS) than warm `frozen_ctsdps` (`100.62s`, `59` false `TEXT_SUSPECT` pages). Added post-task `gc.collect()` and RSS-ceiling recycling (`DPS_PARSER_MAX_RSS_MB=3072`) in `parser_pool.py` (ending daemon RSS `107 MB`, down from `4,481 MB`). Kept `frozen_ctsdps` byte-exact (`57372c21...`) as an instant toggleable fallback. |
| **5** | **Monitoring Classification & Financial/Cert Pipelines** (`bridge.py`, `certificate.py`, `worker.py`) | **FIX CRITICAL SILENT MISS + DEDUPLICATE PARSE** | **(a)** `workflow_of()` & `_run_financials()` previously skipped OCR on scanned/suspect PDFs -> `0.43s` silent `NO_STATEMENT_PAGES` drops (`uk_affinity_water`, `in_iifcl`). Added bounded OCR triage in `workflow_of()`, multi-page title/covenant-report detection (p1–p3) in `certificate.py`, and scan/suspect OCR recovery in `_run_financials()`. **(b)** `_run_certificate()` and `_process()` previously parsed certificate PDFs twice (`udr-cert` + speculative `udr`); sharing speculative parse output halves certificate CPU/RAM cost. |
| **6** | **Agreement Structure & Prompt Wire Protocol** (`structure.py`, `planner.py`, `wire.py`, `run_agreement.py`, `clause_cache.py`) | **KEEP + FIXED** | Cross-page stitching, `8%` header/footer stripping, safety-latched `100%` G1-conserving pruning, `2800`-token pack splitting (`planner.py`), `>=1200`-tok prefix cache (~`53–99%` cache hits), strict `DEFINITION_ONLY` scoping (`structure.definitions_article()`), and multi-bound Rule 1 (`8.6.1`) raised live `AED-440M` recall `94.19% -> 96.51%` (`0` false passes). |
| **7** | **Verification, Normalization & OKF Graph** (`numbers.py`, `periods.py`, `gates.py`, `reconcile.py`, `financials.py`, `certificate.py`, `cascade.py`, `okf_graph.py`) | **KEEP + HARDENED** | Enforced ambiguous currency holding (`$`/`Rs.`/`¥` and `($ thousand)` → `CURRENCY_AMBIGUOUS`), source-verified financial statement headers (`AED' million`, `TEUR`/`T€`), `BPS` unit tagging, European locale decimals (`1.234.567,89`, `2,25%`), ambiguous numeric date holding (`04/05/2025` → `PERIOD_AMBIGUOUS_FORMAT`), certificate wording-contradiction detection (`COVENANTS_NOT_COMPLIED`), valueless `count_check()` blocking, and `SUBJECT_NOT_OBLIGOR` holds. |
| **8** | **Telemetry, Evals & Developer Setup** (`telemetry.py`, `tracing.py`, `scripts/setup.ps1`, `scripts/start.ps1`, `docs/setup.md`, `README.md`) | **IMPLEMENTED** | Wired `telemetry.cache_hit()`, synced `pyproject.toml`, unified `DPS-V4` branding/paths across setup & docs (keeping optional Arize Phoenix strictly opt-in), rebuilt `dps-4.0.0-py3-none-any.whl`, and passed offline, E2E, load, and holdout gates. |

---

## 4. Executed Implementation Milestones (Completed in `DPS-V4`)

1. **FIX-1–FIX-6 (Completed):** Shipped scanned `MONITORING` OCR triage, shared speculative UDR parse reuse, `v3_hybrid` runtime defaults, `python-calamine` pinning, repo rename `DPS-V3` → `DPS-V4`, and wheel packaging.
2. **FIX-7 (Principal Accuracy, Locale, Currency & Concurrency Hardening, commit `e485d3d`):** Closed all remaining verified audit gaps: undefined `$`/statement-currency ambiguity, European dot/comma numerals + `TEUR` + `AED' million` headers, `BPS` recognition, `04/05/2025` date ambiguity, certificate breach contradiction guard (`Maithon`), `MONITORING_VALUE` `needs_check` fidelity, atomic bulk-slot pre-reservation (`1.8s` P95 wait), and warm-daemon `gc.collect()` + `DPS_PARSER_MAX_RSS_MB=3072` recycle (`107 MB` ending RSS).
3. **FIX-8 (Post-Release Audit Bugs, Speed & Security Hardening, commit `814acba`):** Fixed resolver quadratic blowup (`uk_dwf` `228.5s -> 5.4s`), cross-thread OCR cache, `DPS_ALLOWED_INPUT_ROOTS` path-boundary & zip-bomb caps, PII tag-preserving masking, extended `S110`/`DTZ007`/`E501` ruff hygiene, `test_v4_audit_regressions.py` (`410 passed`), and rebuilt wheel (`441,257` B).
4. **FIX-9 (Setup/Startup Hardening & Verified Documentation Suite):** Fixed `$Args` parameter shadowing in `scripts/setup.ps1` / `scripts/start.ps1`, added `pip check` & 31-import validation (keeping Arize Phoenix 100% opt-in), produced standalone Mermaid + SVG architecture & comparison diagrams (`docs/architecture/diagrams/`, `docs/research/why-this-build-is-faster/DPS-V4-AI-design-speed-research.pdf`), and pruned legacy V2/V3 files from `docs/architecture/`.
5. **FIX-10 (2026-12-13 Independent Audit Remediation: `A-01..A-19`, `P-01..P-06`, `§6.8`, `O-01..O-06`):**
   - *Release Blockers (`A-01..A-09`):* Widened amendment patterns + `detect_with_llm` fallback (`AMENDMENT_OPS_NOT_READ` instead of false `conformed_copy`), safe `effective_date()` (`EFFECTIVE_DATE_FROM_SIGNATURES`), `LKR` word-first + symbol boundaries, cover-title vs citation routing, `narrative_financial_pages()` fallback (`A-05`), certificate ratio inputs + `CERT_AMOUNT_NOT_EXTRACTED` gate, redacted `VALUE_NOT_STATED` + pricing/representation exclusion, and magic-byte/OOXML intake checks (`preflight.py`).
   - *Accuracy (`A-10..A-19`):* Separated `FIXED_ASSETS_COVER`, fixed single-dot decimal count checks & `compound_limits()` (`alternativeLimits`), index-free figure keys + `OPERATOR_AMBIGUOUS` + `temperature=0` fallback + cross-store pack cache, `"days days"` fix + CP collapse + multi-evidence financial merge, sentence keyword+unit `_locate_evidence`, DOCX `b.label`/table `unit_seq` + OCR quote reconciliation + critical-only `GATE_NEEDS_CONFIRMATION`, fiscal period labels, `TEUR` single-dot flagging, and normalized `_waived_sections`.
   - *Speed, Tokens & Ops (`P-01..P-06`, `§6.8`, `O-01..O-06`):* Switched `run_scanned.py` to OCR-text-first + lazy rendering + `DPS_MAX_VISION_IMAGES=60` + stamp/sig skipping; `redline.py` `1.3x` parallel band OCR; targeted >12p amendment section subsetting; `DPS_EFFORT_PACKS=low`, per-pack `max_tokens` caps, and sentence dedupe (`DUPLICATE_OF`); dynamic idle bulk slots (`DPS_DYNAMIC_BULK_SLOTS=1`); per-job `cov_dps_job.metrics_json["usage"]`; XXE-safe `lxml` (`S314=0`); API security headers + RPM rate limit; `DPS_RETENTION_DAYS=90` default; committed dev answer sets (`tests/fixtures/labels/answer-set/`); offline wheel builder (`scripts/build_wheel.py`) + `.github/workflows/ci.yml`.

---

## 5. Storage Isolation, Status Precision & Security Invariants

1. **Zero CTS Tables Created by DPS:** `CTS_DB_URL` is touched solely via `cov_document_job` (`status`, `updated_at`, `error_message`) and optional read of `cov_document_upload.sha256`. All DPS tables (`cov_dps_job`, `cov_dps_fact`, `cov_dps_evidence`, `dps_retry`, `dps_rate_bucket`, `dps_auth_token`, `dps_cascade_calibration`, `okf_deal_graph`, plus engine scratch tables `dps_engine_job` and `dps_engine_fact`) live exclusively inside DPS's own unified store (`DPS_DB_DSN`).
2. **State Separation (Process vs CTS Job vs Quality vs Approval):**
   - *CTS `cov_document_job.status`:* `PENDING` -> `IN_PROGRESS` -> `COMPLETED` | `ERROR` (`partial_failure` does not exist anywhere in `src/`).
   - *DPS `cov_dps_job.status`:* `QUEUED` -> `PARSING` -> `EXTRACTING` -> `VERIFYING` -> `DELIVERING` -> `COMPLETED` | `ERROR` | `CANCELLED` (crashes after `commit_results()` resume directly in `DELIVER` mode with zero re-parse or duplicate LLM calls).
   - *Engine `dps_engine_job.state` & `dps_engine_fact.state`:* `approvable` vs `review_ready` vs `incomplete` (facts store `"grounded"`, `"grounded_fuzzy"`, `"needs_confirmation"`, or `"unresolved"`; `"REVIEW_REQUIRED"` and `"REJECTED"` belong exclusively to `udr.v2` parser quality/manifests).
   - *Business Approval:* External to DPS inside the CTS Portal maker-checker UI.
3. **Security & Failsafe Controls:** Bearer token authentication via `hmac.compare_digest` on `:8765`, fail-closed input root restrictions (`DPS_ALLOWED_INPUT_ROOTS` / `DPS_DOC_ROOT`), `200 MB / 2500-part` OOXML ZIP bounds, Fernet encryption for cached CTS JWTs, and regex `⟦PII:…⟧` masking preserving `⟦nN⟧` / `⟦s:...⟧` tags prior to Azure transmission.
