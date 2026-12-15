# Who Reads the File, and What Reconciliation Means (DPS V4)

Plain-English companion to [../architecture-guide.md](architecture-guide.md), [../diagrams/05-file-format-routes.svg](diagrams/05-file-format-routes.svg), and [DPS-V4-final-architecture.md](DPS-V4-final-architecture.md). Updated cleanly for **DPS V4 (`4.0.0`)**:

- Runtime `.env` / `.env.example` configure the CPU-first **`v3_hybrid`** parser (`hybrid_parser.py`: PDFium + `geotable` + thread-safe `RapidOCR` `onnxruntime` at `150 DPI` clamped `1800px`, `~64–233 MB` RSS) with instant `.env` rollback (`DPS_PARSER_ENGINE=frozen_ctsdps`, `DPS_ENFORCE_FROZEN_PARSER=true`) to frozen **Parser Version One (`ctsdps 0.2.0rc1`, `code_sha256 = 57372c21...`)** inside [`parser_pool.py`](../../src/dps/parsing/parser_pool.py).
- [`deterministic.py`](../../src/dps/extraction/deterministic.py) handles zero-LLM canonical CSV / XLSX (`python-calamine 0.9.1` visible-sheet pre-screen) and non-covenant DOCX settlements at `$0` LLM cost.

---

## 1. The Idea in One Picture

Every PDF/document goes through **independent structural parsing (`udr.v2`) plus deterministic reconciliation** so an AI mistake cannot silently look verified:

```text
                         the uploaded file (immutable + SHA-256 verified)
                                  │                            │
                Reader 1: DPS Fast Extraction         Reader 2: UDR v2 Parse Run
                (fast_pass / tables / AI packs)        (v3_hybrid OR frozen ctsdps)
                                  │                            │
                sentences, number tags, page images   every word of every page/unit,
                                                      top-left PDF bboxes, geotables
                                  │                            │
                AI finds covenants & figures (Azure)           │
                Gates check numbers, dates, $, logic           │
                                  │                            │
                                  └──────── compare ───────────┘
                                     reconcile.py (Steps R1–R4)
                                                 │
             found & verified in UDR -> "reconciled"      mismatch / missing -> "unresolved" + needsCheck
```

Why independent reconciliation matters: an LLM can misread a table cell, drop a negative qualifier, or point at the wrong page. A critical fact becomes `approvable` only when DPS's own deterministic gates **and** the independent `udr.v2` word/digit/table aligner both agree on the exact page, value, and quote.

---

## 2. Reader 1: DPS's Fast Readers & Deterministic Fast Paths

| What | Library / Model | Where in the Code | Used For |
|---|---|---|---|
| PDF text, page kind (`DIGITAL` / `SCANNED` / `BLANK`), quality (`TEXT_OK` / `TEXT_SUSPECT` / `NO_TEXT`) | **`pypdfium2 5.15.2`** under `PDFIUM_LOCK` | [`extraction/fast_pass.py`](../../src/dps/extraction/fast_pass.py) | Page classification, T1 text lane, 15-page route check |
| Scanned page handling & images | **`run_scanned.py` + `vision.py`** (`1.4x` JPEG on demand + `90/270 deg` orientation) | [`parsing/vision.py`](../../src/dps/parsing/vision.py), [`pipeline/run_scanned.py`](../../src/dps/pipeline/run_scanned.py) | OCR-text-first prose extraction (`DPS_SCAN_OCR_FIRST=1`), stamp/signature skip (`P-01`/`P-02`), lazy vision rendering capped at `DPS_MAX_VISION_IMAGES=60` |
| Redline marks on conformed scans | **`redline.py` + `RapidOCR`** (`1.3x` coloured band parallel OCR) | [`parsing/redline.py`](../../src/dps/parsing/redline.py) | Red deletion / blue insertion extraction (`P-03`) |
| Scan & certificate OCR | **`RapidOCR 3.10.0`** on **`onnxruntime 1.32.0`** (`PP-OCRv6_det_small`, `rec_small`, `cls_mobile`) | [`parsing/vision.py`](../../src/dps/parsing/vision.py), [`pipeline/run_scanned.py`](../../src/dps/pipeline/run_scanned.py), [`parsing/ocr_certificate.py`](../../src/dps/parsing/ocr_certificate.py) | `S2` privacy gate, `S6` digit cross-check, `216 DPI` cert OCR & up to `30p`/`120p` monitoring OCR triage |
| Certificate tables | Tier 1 (`udr.v2` `structured_grid` `>=0.70`) + Tier 2 (`pypdfium2` char boxes) | [`parsing/tables.py`](../../src/dps/parsing/tables.py) | Row/column matching in [`extraction/certificate.py`](../../src/dps/extraction/certificate.py) + `CERT_AMOUNT_NOT_EXTRACTED` gate |
| Zero-LLM XLSX / CSV / DOCX fast paths | **`python-calamine 0.9.1`**, **`openpyxl 3.1.5`**, Python `csv`, XXE-safe `lxml` XML (`zipfile`) | [`extraction/deterministic.py`](../../src/dps/extraction/deterministic.py), [`extraction/fast_pass.py`](../../src/dps/extraction/fast_pass.py) | Canonical monitoring sheets (`DET_TABLE`), keyword-free onboarding DOCX (`DET_NO_COVENANTS`), OOXML audit (`S314=0`) |
| Page size for `:8765` View API | **`pypdfium2`** | [`cts/bridge.py`](../../src/dps/cts/bridge.py) | Exact PDF point `pageSize` on `cov_dps_evidence` |

For complex **DOCX, non-canonical XLSX, and non-canonical CSV**, `fast_pass.units()` reuses the cached `udr.v2` parse from Parser V1 (`ctsdps`), preserving OOXML numbering inheritance, hidden sheet/row audits (`_xlsx_hidden_audit`), tracked-change revision audits (`_docx_ooxml_audit`), and encoded cell/record locators.

---

## 3. Reader 2: Active `udr.v2` Parser (`v3_hybrid` vs. Frozen `ctsdps`)

Controlled by `.env` ([`rules/reconcile.py:173-214`](../../src/dps/rules/reconcile.py#L173-L214)):

1. **Default `.env` Engine — `v3_hybrid` ([`parsing/hybrid_parser.py`](../../src/dps/parsing/hybrid_parser.py)):**
   - Activated when `DPS_PARSER_ENGINE=v3_hybrid` and `DPS_ENFORCE_FROZEN_PARSER=false` on `.pdf` files.
   - Runs in-process (`64–233 MB` RSS): extracts native text blocks (`ctsdps/parsing/pdf/native.py`) and geometric tables (`geotable.py` with `page_bands`), detects genuinely blank pages (`ink < 0.001`), and runs `RapidOCR` (`onnxruntime` default, `150 DPI` clamped `1800px` with inverse `90/180/270 deg` box projection) **only** on `SCANNED` or `TEXT_SUSPECT` pages. Publishes compressed `udr.v2` zstd partitions with `code_sha256` verified at reconcile time.
2. **Code-Default / Rollback Engine — Frozen Parser V1 (`src/ctsdps/`, `ctsdps 0.2.0rc1`):**
   - Frozen byte-exact (`code_sha256 = 57372c21...`, verified pre- and post-run; runs inside isolated `python -I` subprocess pool [`parser_pool.py`](../../src/dps/parsing/parser_pool.py) with `3072 MB` RSS / `25`-task recycling).
   - Adds Flow D multi-pass OCR (`200 -> 300 DPI` tiny/small/cls cascade on `OpenVINO` or `ONNXRuntime`), `camelot-py` stream fallback (`structure_score >= 0.6`), cross-page `_carry_header` for multi-page digital PDF tables, Flow W DOCX numbering (`docx_numbering.py`), streaming `lxml` XLSX parsing (`>32 MiB`), and `csv_parse.py`. *(Docling `TableFormer` remains disabled because `CTSDPS_HEAVY_PYTHON=""` is uninstalled.)*

Both engines verify all 5 local model files in [`models/SHA256SUMS`](../../models/SHA256SUMS) (`PP-OCRv6_det_tiny/small`, `rec_tiny/small`, `ch_ppocr_mobile_v2.0_cls_mobile`).

---

## 4. Reconciliation Step by Step (`R1–R4` and Criticality)

Executed in [`service/worker.py`](../../src/dps/service/worker.py#L517-L592) (`_reconcile_job()` -> [`rules/reconcile.py`](../../src/dps/rules/reconcile.py#L576-L807)):

| Step | Question | Exact Code Rule | Failure Flag (`needsCheck=true`) |
|---|---|---|---|
| **R1** | Is this parse authentic & complete? | `parser_identity()` matches active engine (`frozen_ctsdps` `57372c21...` or `v3_hybrid`), `source.sha256` matches file, `document_version_id` matches, `manifest.status == "COMPLETED"`, zero missing/failed pages | `PARSER_IDENTITY_MISMATCH`, `PARSE_SOURCE_HASH_MISMATCH`, `PAGES_MISSING_IN_PARSE` |
| **R2** | Is the quote really on its page? | Normalized quote words matched against UDR page, +/-1 neighbor, and page-break join (`MATCH_MIN = 0.85` sequential or `>= 0.95` bag overlap) | `QUOTE_NOT_IN_PARSE:<in_order>/<present>` |
| **R3** | Is every printed number present & boxed? | Every digit sequence in `quote` appears verbatim in UDR page text (page furniture ignored); `>=3`-word matching span produces union top-left `bbox` | `VALUE_NOT_IN_PARSE:[digits]` |
| **R4** | Do value, operator, currency, table & wording align? | `VALUE_TAG:`/`VALUE_RAW:` * scale equals `num_value`; operator passes `governs.check`; schedule row matches parsed table/text; source is not inside a parser-flagged review area; no critical `GATE_NEEDS_CONFIRMATION` | `OPERATOR_NOT_IN_TEXT`, `SCHEDULE_ROW_NOT_IN_PARSER_TABLE`, `PARSER_EVIDENCE_NEEDS_REVIEW`, `GATE_NEEDS_CONFIRMATION` |
| **Gate** | Can the job be marked `approvable`? | `ok = res.approvable and not _route_open(counts) and not prior_incomplete` | Job stays `review_ready` (`reconcile_blocked` or `route_unconfirmed`); message warns `"N items saved; items marked 'needs check' must be confirmed: <reasons>"` |

Reconciliation never silently drops extracted items — it retains useful partial extractions, attaches exact PDF coordinates/locators, and surfaces explicit blockers so CTS reviewers know exactly what needs verification.

---

## 5. Observed Live V4 Examples (Verified on Commit `63b9d66` / `e485d3d` Corpus)

| Document | Engine & Flow | Verified Behaviour & Timing |
|---|---|---|
| [`in_tatapower_maithon_security_cover.pdf`](../samples/monitoring-certificate/in_tatapower_maithon_security_cover.pdf) (`11p`: `10 DIGITAL` + `1 SCANNED`) | `v3_hybrid` + `certificate` *(commit `63b9d66`)* | Completed in **`64.5 s`** (`13` figures -> `cov_staging_value`); `Page 11` OCR'd at `216 DPI` into `p0010.json`; Page 6 `SECURITY_COVER = 2.89 > 1.25` recomputed (`2.888517` `CERT_RECOMPUTE_ROUNDED`), breach wording flagged (`COVENANTS_NOT_COMPLIED`), printed level `1.25` held `REVIEW_ONLY`, job held `review_ready / reconcile_blocked`. |
| [`lk_wb_loan_9085_covid.pdf`](../samples/onboarding/lk_wb_loan_9085_covid.pdf) (`16 DIGITAL p.`) | `v3_hybrid` + `onboarding` *(commit `63b9d66`)* | Completed in **`17.5 s`** (`57` covenants, `2` flagged, `0` false passes); Page 10 obligation stored in `cov_dps_evidence` (`boxes=[[90.6, 348.12, 522.21, 395.66]]`, `pageSize={width:612.0, height:792.0}`) ready for CTS `:8765` View button. |
| `SLT-232p` (`232` mixed pages) | `v3_hybrid` vs `frozen_ctsdps` | `v3_hybrid`: **`33.68 s`** (`0` false review, `149.3 MB` RSS) vs warm `frozen_ctsdps` `100.62 s` (`59` false `TEXT_SUSPECT` pages) — **`2.99x` faster** on CPU. |
| [`ae_aed440m_term_facility.pdf`](../samples/onboarding/ae_aed440m_term_facility.pdf) (`151 DIGITAL p.`) | `v3_hybrid` + `onboarding` | **`40.91 s`** (`95.35%` recall, `82.56%` exact, **`0` false passes**); UDR geometry parity `1.00000` (`151/151` pages). |

---

## 6. When Speculative Parsing & Reconciliation Run (`service/worker.py`)

- **Speculative PDF parse (`DPS_SPECULATIVE_PARSE=1`):** Starts parsing in background concurrently with LLM extraction so [`_run_certificate()`](../../src/dps/service/worker.py#L449-L495) and `_reconcile_job()` reuse the same `udr.v2` run without double-parsing. Cancelled cleanly if the job aborts (`WORKFLOW_MISMATCH`, `ALL_PACKS_FAILED`, redline stop).
- **Isolated extraction gaps:** Even if a job has isolated `COUNT_CHECK_GAPS` or `LEDGER_UNEXPLAINED` while producing valid rows (`should_reconcile = True`), `_reconcile_job()` **still runs** so valid covenants retain verified PDF highlight boxes, while keeping the job strictly non-approvable (`review_ready`).
- **Hard incomplete stops / bad files:** Password-protected PDFs, missing/corrupted files, `WORKFLOW_MISMATCH`, and `ALL_PACKS_FAILED` (after retries) skip reconciliation, emit `ERROR` (or provisional unapprovable state where specified), and never appear `approvable` in CTS.
