# DPS V4 (`4.0.0`) Release Architecture & Rollback Guide

**Scope:** CPU-first Windows laptop target (`Intel Core i5-1135G7` 4C/8T, ~15.8 GiB RAM, 2 GB VRAM) running inside `DPS-V4` while preserving frozen `src/ctsdps/**` (`code_sha256 = 57372c217c2d66b293488d05d72655eb87806365a6a58a92c89ca0015e3a1e28`) and CTS MySQL / `:9315` gateway boundaries intact.

## 1. Current vs V4 Architecture Flows

### Baseline (V3 Before V4)
```mermaid
flowchart TB
    CTS["CTS MySQL (cov_document_job)"] --> Poll["bridge.py Poller"]
    Poll --> Worker["worker.py (Threads)"]
    Worker --> Preflight["fast_pass._quality (ASCII vowels only)"]
    Worker --> Extract["LLM Extraction -> Serialize -> Wait"]
    Extract --> Parser["Sequential UDR Parse (warm daemon / uncalibrated v3_hybrid)"]
    Parser --> Reconcile["reconcile.py (compact text only)"]
    Reconcile --> Deliver["CTS Callback :9315 / Evidence :8765"]
```

### V4 (`4.0.0`) Architecture (Implemented)
```mermaid
flowchart TB
    CTS["CTS MySQL (cov_document_job)"] --> Poll["bridge.py Single/Bulk Fair Scheduler"]
    Poll --> Worker["worker.py (_process)"]

    subgraph Parallel_Ingest["Parallel Intake + Speculative Parse [DPS_SPECULATIVE_PARSE=1]"]
        Fast["fast_pass.py: Unicode/Acronym _quality() + Sniffed CSV + OOXML Audit"]
        Det["deterministic.py: Multi-Encoding CSV + Visible-Only XLSX"]
        UDR_Spec["Concurrent UDR Parse: frozen_ctsdps OR v3_hybrid (cached RapidOCR + rotated OCR + geotable)"]
    end

    Worker --> Parallel_Ingest
    Fast --> Prune["run_agreement.py: Flattened Schedule Pruning + structure.prune_regions"]
    Prune --> Plan["planner.py: B_PACK_OUTPUT_TOKENS (2800 tok) Split Guardrail"]
    Plan --> Cache{"clause_cache.py\n[DPS_CLAUSE_CACHE]"}
    Cache -- "Isolated 1-Clause Hit + Valid Tags" --> Gates
    Cache -- "Miss / Cross-Ref" --> Cascade["cascade.py: BARGAIN T1 -> Logprobs / E4_CONSISTENCY -> T2"]
    Cascade --> Gates["gates.py + resolve + schedules"]
    Fast -. "Statements / German IFRS" .-> Fin["financials.py + metrics.py (IFRS/German Anchors)"]
    Fast -. "90/270 Rotated Scan" .-> Scan["vision.ocr_pil_oriented + run_scanned Upright Rotation"]
    Fin --> Gates
    Scan --> Gates
    UDR_Spec --> Reconcile["reconcile.py: Verified v3_hybrid code_sha256 + PASSED Table Row Match"]
    Gates --> Reconcile
    Reconcile --> Commit["repo.py Outbox -> CTS :9315 / OKF Deal Graph (_target Hybrid + effective_covenants)"]
```

## 2. Failure & Recovery Controls
- **Parser Integrity Fail-Closed:** `reconcile.parser_identity()` checks `EXPECTED_PARSER` (`57372c21...`) unless BOTH `DPS_PARSER_ENGINE=v3_hybrid` and `DPS_ENFORCE_FROZEN_PARSER=false`, in which case it requires `provenance["code_sha256"] == hybrid_parser.code_sha256()`. Any tampered hash raises `PARSER_IDENTITY_MISMATCH`.
- **Native Structural Hazard Visibility:** OOXML tracked changes (`<w:delText>` -> `<w:ins>`), nested tables, hidden/veryHidden XLSX sheets/rows, and `cp1252` assumed CSV encodings surface explicit warnings / `NEEDS_CONFIRMATION` flags instead of silent drops.
- **Speculative Parse Cancellation:** Any live job cancellation (`cancelled.is_set()`) or runner exception propagates immediately to `spec_cancel`, bounding parser teardown cleanly.
- **Output Budget Protection:** `planner.B_PACK_OUTPUT_TOKENS = 2800` splits dense numeric packs before Azure `max_completion_tokens` truncation, while flattened deterministic schedule paragraphs on `clean_sched_pages` without modals prune under `DET_SCHEDULE_ROW` with `100%` G1 conservation.
- **Non-Logprob Cascade Fallback:** When `logprobs` are unavailable (`use_logprobs=False`) and `DPS_CASCADE_CONSISTENCY=1`, `cascade.run` runs a reversed-sentence Tier-1 check (`E4_CONSISTENCY`) and escalates divergences to Tier-2 Frontier.

## 3. Observed Before/After Verification Results (V4)
- **Digital & Hybrid Parsing Speed + Parity:**
  - `ASX 140p` annual report: `frozen_ctsdps` `166.6s` (and pre-V4 `v3_hybrid` `>300s` timeout) -> V4 `v3_hybrid` **`10.932s`** (`140` pages, `108` tables, only `3` OCR pages `[1, 50, 75]`, cached `onnxruntime` RapidOCR).
  - `AED440M 151p`: `frozen_ctsdps` `2.71s` vs V4 `v3_hybrid` `3.04s`, **`shadow_parity = 1.0`** (`151/151` pages, `pass: True`).
- **False `TEXT_SUSPECT` Elimination (`fast_pass._quality`):**
  - Eliminated false `TEXT_SUSPECT` triggers across `au_mac_syndicated_facility_2023.pdf`, `uk_dwf_senior_facilities_agreement.pdf`, `uk_southern_water_compliance_sep2024.pdf`, `lk_sierra_cables_annual_report_2024_25.pdf`, and `2023031501193.pdf` (`0` false pages) while retaining genuine stamp-page detection (`in_rec_sanction_addendum_mahagenco.pdf` p5).
- **Schedule Truncation Elimination (Live Azure `gpt-6.1-sol`):**
  - `in_rec_sanction_addendum_mahagenco.pdf`: `17.91s`, **`complete: true`**, `incomplete_reasons: []`, `packs: 2`, `pruned_audited: 3` (`DET_SCHEDULE_ROW`), `g1_coverage_pass: true`.
- **Adjudicated Accuracy (Live Azure `gpt-6.1-sol`):**
  - `ae_aed440m_term_facility.pdf` (`v3_hybrid` + speculative parse): `69.27s` end-to-end, **`recall: 94.19%` (`81/86`)**, **`exact: 81.40%` (`70/86`)**, **`false_passes: 0`**.
- **OKF Deal Graph Linking & Materialized Effective State (`CP-WB-9085` live):**
  - `wb_ca` (`18.04s`, `77` facts) + `wb_am` (`14.34s`, `81` facts) -> `edges_total: 9`, **`edges_linked: 2`** (up from `1/9`), **`effective_covenants: 129`**.
- **Multilingual / Multi-Format Native (`de-bvb`, non-Latin scripts, CSV/XLSX/DOCX):**
  - German/IFRS `cfs-konzernabschluss-bvb-gb2425.xlsx`: `statement_pages = {'BALANCE_SHEET': [2], 'INCOME': [3], 'CASH_FLOW': [4]}` (recovered previously missed Sheet 2 Balance Sheet).
  - Pembroke compliance certificate (`au_pembroke_compliance_q3_2025.pdf`, non-reserved): `15.73s` (`v3_hybrid` + speculative parse), `facts: 8`, `state: ["review_ready", "reconcile_blocked"]` (`2` items requiring confirmation).

## 4. Rollback & Toggle Matrix
Every V4 behavioral enhancement is independently toggleable via `.env` with zero schema breaking changes:
- **Parser Engine Rollback (instant):** Set `DPS_PARSER_ENGINE=frozen_ctsdps` and `DPS_ENFORCE_FROZEN_PARSER=true`.
- **Speculative Parse Rollback:** Set `DPS_SPECULATIVE_PARSE=0` to revert to sequential post-extraction parse.
- **Clause Cache Toggle:** Controlled via `DPS_CLAUSE_CACHE=0` (default off; `1` enables SQLite/PostgreSQL isolated single-clause cache).
- **BARGAIN Consistency Fallback:** Controlled via `DPS_CASCADE_CONSISTENCY=0` (default off; `1` enables reversed-pass check when logprobs are absent).
- **Rollback & Active Release Anchor:** Primary rollback target on `main` (formerly `v4-release`) is toggleable via `.env` with zero code/DB changes; historical Wave-2 baseline tag/commit `ca0793b` (`v3-wave2`), V4 hardening `e485d3d` -> `814acba` -> docs/setup verification `a8f50d7` / `5f87a37` on `v4-release`.
- **Companion Architecture Guide & Diagrams:** [../architecture-guide.md](architecture-guide.md) and [../diagrams/](diagrams) (`01`–`08`).

## 5. Deep Architecture Keep / Fix / Replace Audit (Dec 2026)

| Layer | Component | Decision | Evidence & Root Cause |
|---|---|---|---|
| **Intake & Preflight** | `preflight.py`, `api.py` single-flight & exhibit keys | **KEEP + FIXED** | Streaming 64 KiB SHA-256 and `reconcile.active_parser_id()` wired into `single_flight_key()` and `full_exhibit_key()`, isolating `frozen_ctsdps` vs `v3_hybrid` caches cleanly. |
| **Native Formats** | `fast_pass.py`, `deterministic.py` | **FIXED** | Added namespace-agnostic Strict/Transitional OOXML audit (`tracked_changes`, nested tables), visible-sheet-only `SheetVisibleEnum.Visible` `python-calamine` pre-screen (`11–14x` faster XLSX), and multi-encoding CSV delimiter sniffing. |
| **PDF & OCR** | `vision.py`, `ocr_certificate.py`, `hybrid_parser.py` vs `frozen_ctsdps` | **FIXED (`v3_hybrid` Default)** | Fixed silent `RapidOCR 3.10.0` `numpy.ndarray` boolean crash in BOTH `vision.py` and `ocr_certificate.py`, added thread-local parallel OCR + `1800px` clamp + `TEXT_SUSPECT` OCR recovery + fail-closed `REVIEW_REQUIRED`. On `SLT-232p`, `v3_hybrid` ran in **`33.68s`** (`0` review, `149.3 MB` RSS) vs warm `frozen_ctsdps` **`100.62s`** (`59` false `TEXT_SUSPECT` review pages). Runtime `.env`/`.env.example` set `DPS_PARSER_ENGINE=v3_hybrid`, `DPS_ENFORCE_FROZEN_PARSER=false` (eliminating `frozen_ctsdps` `4,524 MB` load RSS spike). |
| **Structure & Extraction** | `run_agreement.py`, `wire.py`, `structure.py` | **FIXED** | Scoped `DEFINITION_ONLY` forgiveness strictly to `structure.definitions_article()` (keeping operational/financial-definition clauses like AED `23.1` governed) and updated `wire.py` Rule 1 for multi-bound triggers/caps/deadlines. Lifted live `AED-440M` recall **`94.19%` -> `96.51%`** (`exact` `80.23%` -> `83.72%`, `0` false passes). |
| **Verification Gates** | `gates.py`, `reconcile.py` | **FIXED** | Fixed `gates.count_check()` so valueless `GROUNDED`/`VERIFIED` items (`threshold=None, deadline=None`) cannot clear `instant` governed sentences; enforced strict `RECONCILED` evidence checks. |
| **Monitoring Classification & Reuse** | `bridge.workflow_of()`, `certificate.py`, `worker.py` | **FIXED** | Added bounded OCR triage (`ocr_certificate.read_scanned(..., include_suspect=True)`) on scanned/suspect PDFs inside `workflow_of()` & `_run_financials()`, widened `certificate.looks_like_certificate()` (pages `1..3`) & `looks_like_covenant_report()`, surfaced `SCANNED_PDF_NO_STATEMENTS` explicitly, and eliminated double PDF parsing by reusing `_process` speculative `udr` inside `_run_certificate()`. Recovered `in_iifcl` (`0.43s` `NO_STATEMENT_PAGES` -> `56.83s` `8` facts held for review); cut 5-doc certificate wall time `404.5s -> 161s` (`2.5x` faster). |
| **Scheduler & Persistence** | `bridge.py`, `repo.py`, `rate_limit.py` | **KEEP + CONFIG FIXED** | `SQLite WAL` + fenced CTS lease + SQL token bucket achieved `0` DB lock errors and `0` unhandled HTTP `429`s. Configured `.env`/`.env.example` with `DPS_JOB_SLOTS=4` and `DPS_SINGLE_RESERVED_SLOTS=2`: 10-doc load blast passed **all `5/5` gates (`pass: true`, `2.1s` P95 interactive wait, `56 -> 60 MB` parser RSS)**. |
| **Telemetry & Evals** | `telemetry.py`, `run_agreement.py`, `tests/` | **FIXED** | Wired `telemetry.cache_hit(ratio, "AGREEMENT")` in `run_agreement.py`; added regression & golden trap tests (`test_t6`, strict OOXML, calamine visible-sheet check, RapidOCR numpy + fail-closed OCR, `single_flight_key`, scanned `MONITORING` triage & `_run_certificate` parse reuse). |
| **Final Audit Fixes** | `worker.py`, `run_document.py`, `run_scanned.py`, `vision.py`, `ocr_certificate.py`, `routing.py`, `bridge.py`, `deterministic.py` | **FIXED** | Fixed 5-tuple unpack crash on `run_scanned.ocr_task` in `_preflight()` & `run_document.py`; replaced Windows `spawn` process preflight with thread-safe `ThreadPoolExecutor` + `PDFIUM_LOCK` + `threading.local()` `_ENGINE_TLS`; scoped `routing._amend_title` to cover/headings with earlier-page agreement precedence (fixing long DOCX agreements like `VicDTF` from misrouting); serialized `DPS_DOC_ROOT` inside `bridge._SUBMIT_LOCK`; wired `metrics.canonical` alias resolution & `_confirm_route` confirmation for `DET_TABLE` CSV/XLSX. |
| **Principal Audit: Speed, Precision & Review UX** | `gates.py`, `extractor.py`, `wire.py`, `hybrid_parser.py`, `worker.py`, `payload.py`, `bridge.py`, `cts/client.py`, `service/facts.py` | **FIXED** | Counted `NEEDS_CONFIRMATION` items with bound `value_tag`/`deadline` as covered in `gates.count_check` (fixing false `NV5` `P058-S006` gaps); memoized `r1_verify` source window anchors (`gates_and_ledger` `4.2x–7.4x` faster); added Block B error hints & live-verified `strict_schema` (`strict: true`) rescue on failed tuple micro-retries; inverse-rotated `90/180/270°` OCR boxes in `hybrid_parser` back to original PDF points; kept UDR reconciliation running on partial sentence gaps while holding jobs strictly non-approvable (`review_ready`) & unflagging clean reconciled items (`2,245 -> 508` flagged across 4 deals, **`77.4%` reviewer click reduction** with `2,074` UDR-verified facts); extracted `cts/client.py` & `service/facts.py`. |

| **Final Hardening: Currency, Locale, Date, Breach Guard, Concurrency & RSS (`e485d3d`)** | `numbers.py`, `periods.py`, `gates.py`, `run_agreement.py`, `wire.py`, `financials.py`, `reconcile.py`, `certificate.py`, `bridge.py`, `parser_pool.py` | **FIXED** | Blocked false passes on contradicted compliance statements (`Maithon` `"not in compliance"` → `COVENANTS_NOT_COMPLIED`), undefined ambiguous currencies (`$`/`Rs.`/`¥` and `($ thousand)` → `CURRENCY_AMBIGUOUS`), and ambiguous numeric dates (`04/05/2025` → `PERIOD_AMBIGUOUS_FORMAT`); added `BPS` unit tagging, German/EU decimals (`1.234,56`, `600,00`, `TEUR`), and `AED' million` headers; fixed TOCTOU bulk-slot starvation (`106.7s -> 1.8s` P95 wait) and warm-daemon `4,481 MB` OCR RSS bloat via `gc.collect()` + `DPS_PARSER_MAX_RSS_MB=3072` (`107 MB` ending RSS). |

## 6. Reproducible Verification & Final Scorecard

| Benchmark / Suite | Result | Notes |
|---|---|---|
| **2026-12-13 Audit Remediation (`A-01..A-19`, `P-01..P-06`, `§6.8`, `O-01..O-06`)** | **22/22 new unit regression tests passing**, `ruff check src tools tests` **exit 0**, `ruff format --check src` **exit 0**, `S314` **0**, full offline suite **exit 0** (`DPS-V4` + `CTS APP\dps-v4` `309 passed, 101 skipped`), `A01`/`A02`/`verify_prior_unit` (`PASS 38 FAIL 0`) **exit 0**, PEP 427 wheel rebuilt (`scripts/build_wheel.py`) | Offline unit/contract checks verified across all batches; `16` Postgres tests require live Docker `postgres:16` (`ci.yml` configured; Docker daemon down locally); live Azure corpus re-run for `P-01..P-04`/`§6.8`/`A-11` pending. |
| **Current Docs, Setup & Walkthrough (`a8f50d7` / `5f87a37`)** | **`409 passed, 16 skipped`**, `ruff check src tests tools` **clean**, `cert-maithon` **`64.5 s`** (`13` figures), `onb-wb9085` **`17.5 s`** (`57` covs, `57%` cache), `pip check` clean, 8 SVG/Mermaid diagrams + 5-page research PDF visually verified | Verified after setup/startup script hardening (`scripts/setup.ps1`, `scripts/start.ps1`) on `v4-release`. `tests/performance` and `tests/eval` excluded from the quick offline pass. |
| **Post-Audit Hardening (`814acba`)** | **`410 passed, 16 skipped (+1 live load_test module skip), 0 failed`**, `ruff check` **clean**, wheel `dps-4.0.0-py3-none-any.whl` (`441,257` B), `AED` `96.51%` recall / `83.72%` exact / `0` false passes, `NV5` `97.85%` recall / `84.95%` exact / `0` false passes, `uk_dwf` resolver `228.5s -> 5.4s`, `20/20` corpus jobs | Fixed P0–P2 audit findings (`DPS_ALLOWED_INPUT_ROOTS`, zip bomb bounds, PII tag-preserving masking, extended `S110`/`DTZ007`/`E501` ruff hygiene, cross-thread OCR cache, `tests/unit/test_v4_audit_regressions.py`). |
| **Offline Regression & Package Gates (`e485d3d`)** | **`399 passed, 16 skipped, 0 failed`**, `ruff check` **clean**, **`39/40` (`0.975`)** mutation gate, warm-vs-cold parity **`2/2`** (`32.63s`), wheel `dps-4.0.0-py3-none-any.whl` (`430,414` B) | `15` Postgres tests skipped (`DPS_TEST_PG_DSN` unset while Docker stopped); `1` standalone mutation gate test run directly. |
| **Live Dev Answer Sets Final (`gpt-6.1-sol`)** | **`NV5`:** **`98.92%` recall** (`+3.22%` vs `95.70%`), **`88.17%` exact** (`+1.07%`), **`0` false passes**, `116.66s` (`570` items, `50 USD`); **`AED-440M`:** **`95.35%` recall**, **`82.56%` exact**, **`0` false passes**, **`40.91s`** (`1.64×` faster than `67.30s`, `482` items, `44 AED / 6 USD`) | Zero `CURRENCY_AMBIGUOUS` false holds on explicit/defined docs; prompt cache hits `52.9%–53.2%` cold, `99.3%–99.9%` warm. |
| **9-Doc Multi-Format & Tricky Locale E2E (`Fake CTS + gpt-6.1-sol`)** | **`9 / 9 COMPLETED`** in `95.65s` (`515.2 MB` peak RSS), `0` errors: `CP-ADQ-149` (`approvable`, `11 G / 4 NC / 0 U`), `CP-BVB-XLSX` (`approvable`, `EUR`, `13 G / 8 NC / 0 U`), `CP-TRICKY-EURFS` (`1.234,56` & `600,00` `EUR THOUSANDS`, `0 U`), `CP-MAITHON-CERT` (breach held), `CP-VICPOL-XLSX` (`CURRENCY_AMBIGUOUS:$` held), `CP-TRICKY-ONB` (`$5M` held, `125 bps`, `EUR 1.234.567,89`, `2,25%`, `04/05/2025` held), `CP-VICDTF-DOCX`, `CP-CSV-FAST` (`0.1s`), `CP-MEMO-FAST` (`0.2s`) | End-to-end persistence & CTS contracts verified across PDF, DOCX, XLSX, CSV. |
| **10-Doc Live Concurrency Blast (`--docs 8 --slots 4 --reserved 2`)** | **`pass: true` (`5/5` gates GREEN)**, `10/10 COMPLETED`, waits **`[1.3s, 1.8s]` (`P95 = 1.8s`)**, bulk median `339.25s`, `0` DB locks, `0` unhandled `429`s (`164` retried), daemon RSS **`293 MB -> 107 MB` (`parser_recycled: true`)**, `385.2s` wall | Fixes both the `106.7s` TOCTOU interactive wait and the `4,481 MB` warm-daemon OCR spike. |
| **Blind `HOLDOUT.lock` (7 docs, totals only)** | **`7/7 COMPLETED`** (`517.8s`), `recall = 0.9412` (`16/17`), `exact = 0.5882` (`10/17`), **`0` wrong value/operator**, **`0` wrong attachment** | Draft labels cover 17 financial covenants only (`98` non-financial accepted items marked `unsupported`); zero critical false passes. |
|---|---|---|
| **Principal Audit Before/After (`Fake CTS + gpt-6.1-sol`)** | `onb-nv5`: `451/451 (100%)` flagged -> **`108/464 (23.3%)`** (`490` UDR facts, `0.8s`); `onb-aed440m`: `457/457 (100%)` -> **`51/456 (11.2%)`** (`433` UDR facts, `0.5s`); `tpcl-74p-rot`: `261/261 (100%)` -> **`56/256 (21.9%)`** (`222` UDR facts, `0.4s`); `dwf-396p`: `1,076/1,076 (100%)` -> **`293/1,070 (27.4%)`** (`929` UDR facts, `1.3s`) | **77.4% reduction** in unnecessary flags (`2,245 -> 508`); restored UDR evidence boxes on all 4 agreements (`ev.v3` HTTP `200`) while holding `COUNT_CHECK_GAPS` non-approvable (`review_ready`). Peak RSS `1,153.7 MB` across 4 concurrent large jobs. |
| **Live Dev Answer Sets Post-Fix (`gpt-6.1-sol`)** | `NV5`: **`95.70%` recall**, **`87.10%` exact** (`+2.15%`), **`0` false passes**, `91.64s` (`gates_and_ledger` `7.51s -> 1.02s`); `AED-440M`: **`96.51%` recall**, **`82.56%` exact**, **`0` false passes**, `67.30s` (`gates_and_ledger` `1.97s -> 0.47s`) | `call_wire` `strict_schema` rescue recovered live `NV5` tuple micro-retry (`missing_after_retry == []`). |
| **CPU Hard & Giant PDFs (`v3_hybrid`, in-process)** | `DWF-396p`: `5.06s` (`64.5 MB` RSS); `GS-302p`: `3.84s` (`72.5 MB` RSS); `ADQ-149p`: `8.01s` (`122` tables, `192 MB`); `Cargills-296p`: `10.84s` (`219.3 MB`); `Credit117-281p`: `28.29s` (`232.9 MB`); `FirstCap-21p-scan`: `84.22s` (`21/21`, `232 MB`); `SLT-232p`: `33.68s` (`149.3 MB`) vs warm `ctsdps` `100.62s` (`59` false review) | `PDFIUM_LOCK` + `_ENGINE_TLS` keep CPU RSS `< 235 MB` even on `296–396p` filings; `q=PASSED` across all runs. |
| **16-Job Multi-Format Live E2E Stress (`Fake CTS + gpt-6.1-sol`)** | **`16 / 16` expected statuses (`517.6s` wall)**: `wb-dl-loan` (`177` covs), `wb-dl-amend` (`7` covs), `dwf-396p` (`1,076` covs), `tpcl-74p-rot` (`261` covs), `mahagenco-mix` (`191` covs), `vicdtf-docx` (`91` covs), `adq-149p-fs` (`15` figs), `bvb-xlsx` (`21` figs), `vicpol-xlsx` (`5` figs), `maithon-scan-cert` (`13` figs), `csv-fastpath` (`2` figs, `$0` LLM), `docx-zero-llm` (`$0` LLM, `ROUTE_UNCONFIRMED`), `talen-529p-amd` (redline review blocker), `3/3` corrupt/empty/`.xls` -> `ERROR` | `:8765` View API `12/12` HTTP `200` (`ev.v3`); OKF Deal Graph `184` World Bank covenants; `0` DPS tables in CTS DB; `0` unhandled `429`s. |
| **Native `fast_pass` (`DOCX`/`XLSX`)** | `VicDTF DOCX`: `0.758s`; `NatWest DOCX`: `0.276s`; `VicPol XLSX`: `0.099s` (flagged `EXTERNAL_LINKS`, `HIDDEN_ROWS:12`); `BVB XLSX`: `0.044s`; `L&G XLSX`: `0.422s` | `python-calamine` pre-screen `11–14x` faster than `openpyxl` alone; pinned `python-calamine==0.9.1` in `pyproject.toml`. |
| **Live 4-Flow Showcase (`scripts/demo.py`, Fake CTS)** | **`4/4 COMPLETED`** in **`63.9s`** vs `126.3s` ref (**`2.0x` faster**): `onb-wb9085` `18.8s` (`68` covs), `amd-wb9085` `19.7s` (`64` covs), `fin-nv5-q2` `10.6s` (`21` figs), `cert-vital-energi` `14.8s` (`6` figs) | Verified zero DPS tables created in CTS (`no cov_dps_* table`); strict intermediate callback contract intact. |
| **Live Dev Answer Sets (`gpt-6.1-sol`)** | `AED-440M`: **`96.51%` recall**, **`83.72%` exact**, **`0` false passes** (`49.18s`, `53.3%` cache hit); `NV5`: **`95.70%` recall**, **`84.95%` exact**, **`0` false passes** (`117.66s`, `53.8%` cache hit) | `AED` improved `+2.32%` recall & `+3.49%` exact over prior `94.19% / 80.23%`. |
| **10-Doc Load Blast (`v3_hybrid`, `--slots 4 --reserved 2`, earlier baseline)** | `10/10 COMPLETED`, `2.1s` P95 wait (`[0.3, 2.1]`), `56 -> 60 MB` RSS (`5.9%` drift), `397.0s` total | Superseded by final `load_v4_final3` (`1.8s` P95, `385.2s`, `107 MB` recycled). |
| **Frozen `HOLDOUT.lock` (7 docs, totals only)** | **`0` wrong value**, **`0` wrong attachment**, `recall = 0.8824` (`15/17`), `exact_rate = 0.5882` (`10/17`), `22` financial-label-scope `unsupported` (`au_mac` & `us_core_labs` `1.0/1.0`) | Zero real false passes; `holdout_check.py` exits non-zero because draft labels omit non-financial obligations. |
| **Non-Reserved `certs-fresh` Post-Fix (`5` docs, `v3_hybrid`)** | **`0` false passes**, **`0` false approvability**, wall time **`161s`** (down from `404.5s`, `2.5x` faster): `in_iifcl` recovered (`56.83s`, `8` facts incl. `SECURITY_COVER=7.09`), `in_kpi_global` (`16.03s`, `8` facts), `in_lichfl` (`35.63s`), `au_pembroke` (`15.40s`, `8` facts), `uk_affinity_water` (`34.51s`, `["NO_STATEMENT_PAGES", "SCANNED_PDF_NO_STATEMENTS"]`) | Eliminated the silent `0.43s` zero-trace drop; `0/6` exact label match stems from label metric aliases, column date headers, and image-table pages beyond the 10-page OCR triage cap (`uk_affinity_water`), all held safely (`REVIEW`). |

## 7. Final Release Status

- **Overall Decision:** **Conditional `GO`** (SQLite WAL / local Windows host, `ruff check` + `ruff format --check src` + `S314` clean, verified offline unit/contract/repro suite). **HOLD** only on (1) live PostgreSQL 15+ rollout until Docker/CI `postgres:16` passes `test_okf_graph.py` & `test_repo_store.py` (`0` skips), and (2) live Azure corpus re-audit confirming timed `P-01..P-04`, `§6.8`, and `A-11` metrics.
- **Pre-Production Operational Checklists:**
  1. Start PostgreSQL 15+ (`DPS_TEST_PG_DSN`) and verify `pytest tests/integration/test_okf_graph.py tests/integration/test_repo_store.py` passes with `0` skips when deploying on Postgres (see `.github/workflows/ci.yml`).
  2. Configure real CTS endpoints/credentials (`CTS_DB_URL`, `CTS_API_BASE`, `CTS_API_USER`/`CTS_API_PASSWORD`, `DPS_SERVICE_TOKEN`, `AZURE_*`) in `.env` and verify `python scripts\check_deploy.py --production` exits `0`.
