# DPS V4 Primary-Source Research & Technique Comparison

Following the `research` and `benchmark-optimization-loop` protocols, this note captures verified primary-source findings and head-to-head CPU benchmarks (`Intel Core i5-1135G7` 4C/8T, ~15.8 GiB RAM, 2 GB VRAM MX450) justifying every keep/fix/replace decision in DPS V4.

## 1. Primary Sources Consulted

### PDF & Document Structure Parsing (CPU-First)
1. **PDFium (`pypdfium2`) vs PyMuPDF / Playa-PDF / Deep-Learning Parsers (`Docling`, `Marker`, `Kreuzberg`/`Xberg`):**
   - Primary Repos: [`py-pdf/benchmarks`](https://github.com/py-pdf/benchmarks), [`docling-project/docling`](https://github.com/docling-project/docling), [`docling-project/docling.rs`](https://github.com/docling-project/docling.rs), [`docling-project/docling-parse` benchmarks](https://github.com/docling-project/docling-parse/blob/main/docs/performance_benchmarks.md), [`VikParuchuri/marker`](https://github.com/VikParuchuri/marker), [`xberg-io/xberg`](https://github.com/xberg-io/xberg) / [`Goldziher/kreuzberg`](https://github.com/Goldziher/kreuzberg).
   - **Key Fact:** C-binding native PDF extractors (`pypdfium2`, `pymupdf`) deliver order-of-magnitude higher pages/sec and ~30–150 MB baseline RAM on clean digital text layers compared to heavy VLM/DL pipelines (`Docling` RT-DETR + `TableFormer` or `Marker` Surya stack, which require 2–4+ GB model RAM on CPU and trigger memory pressure in Python multi-worker pools). Deep layout/table models should run **selectively** (only on image/table candidates or OCR pages), never unconditionally across 150-page digital contracts.
2. **RapidOCR (`PP-OCRv4`/`v5`/`v6`) Execution Backends (`ONNXRuntime` vs `OpenVINO`):**
   - Primary Repos: [`RapidAI/RapidOCR`](https://github.com/RapidAI/RapidOCR), [`openvino-book/PP-OCRv5_OpenVINO`](https://github.com/openvino-book/PP-OCRv5_OpenVINO).
   - **Key Fact:** Both `onnxruntime` and `openvino` run the exact same local `.onnx` models (`PP-OCRv6_det_small`, `cls_mobile`, `rec_small`) on CPU without GPU dependence. Benchmark selection must be measured directly on target hardware due to dynamic-shape crop recompilation costs.

### Covenant Extraction, Structured Outputs, & Cascades
3. **Legal/Contract Extraction Benchmarks (`CUAD`, `ContractEval`, `CLAUSE`):**
   - Primary Papers/Repos: [`The-Atticus-Project/cuad`](https://github.com/The-Atticus-Project/cuad) (Hendrycks et al., NeurIPS), `ContractEval` (arXiv), `CLAUSE` (arXiv), SEC credit agreement extraction fragility studies (arXiv).
   - **Key Fact:** Frontier models & compact proxy models still fail on systematic structural traps: (a) negative/abstain misses when clause prefixes/tables span boundaries, (b) shared prompt/chunk blindspots where multi-pass voting over identical linear chunks repeats the same error, and (c) multi-obligation dense sentences (threshold + cure + notice in one sentence).
4. **Prompt Caching + Structured Outputs + BARGAIN Cascades:**
   - Primary Sources: Azure OpenAI Prompt Caching & Structured Outputs documentation (`learn.microsoft.com`, `openai.com`), **BARGAIN** (*"Cut Costs, Not Accuracy: LLM-Powered Data Processing with Guarantees"*, Zeighami et al., arXiv / GitHub), and ICML OpenReview work on heterogeneous confidence & type-aware deferral in structured attribute generation.
   - **Key Fact:** Keeping an invariant, compact prefix (`SYSTEM_PREFIX` + `doc_header` >= 1,200 tokens) isolated cleanly before per-pack variable sentences preserves Azure prompt cache hits (~67% observed cache hit ratio on live DPS runs) while compact tuple wiring (`compact_tuple`) cuts output-token waste (`~80%` cost driver). Type/decision-column logprob scoring (`E4`) + non-logprob consistency/rule deferral (`E1–E3`, `E4_CONSISTENCY`) prevent weak proxy outputs from silently bypassing verification.

## 2. Measured Hardware Head-to-Head Comparisons (This Machine)

> **Companion Document & Diagrams:** For the visual architectural comparison against external systems (`IBM Docling`, `Marker`, `Unstructured`, `LlamaParse`, `LandingAI ADE`, `Azure Content Understanding`) and multi-agent orchestrators, see [../why-this-build-is-faster/DPS-V4-AI-design-speed-research.pdf](../research/why-this-build-is-faster/DPS-V4-AI-design-speed-research.pdf) and [../why-this-build-is-faster/01-dps-v4-vs-external-systems.svg](../research/why-this-build-is-faster/01-dps-v4-vs-external-systems.svg).

| Format / Workload | Candidate A | Candidate B | Measured Result & Choice |
|---|---|---|---|
| **Digital PDF Text (AED `151p`)** | `pypdfium2` | `playa-pdf` | **`pypdfium2`: `2.144s`** vs `playa`: `22.275s` -> **Keep `pypdfium2` (10.4x faster)** |
| **OCR Backend (`in_tatapower_maithon` pp1–3)** | `onnxruntime` | `openvino` | **`onnxruntime`: `3.004s` cold p1 / `11.194s` p2–3** vs `openvino`: `5.897s` / `23.173s` -> **Keep `onnxruntime` (~2x faster)** |
| **Hybrid vs Frozen Parser (`ASX 140p`)** | `frozen_ctsdps` | V4 `v3_hybrid` | `frozen_ctsdps`: `166.6s` (old `v3_hybrid` >300s timeout) vs **V4 `v3_hybrid`: `10.932s`** (`3` OCR pages, `108` tables) -> **Adopt V4 `v3_hybrid` (15.2x faster)** |
| **Digital Fidelity Parity (`AED 151p`)** | `frozen_ctsdps` (`2.71s`) | V4 `v3_hybrid` (`3.04s`) | **`shadow_parity = 1.00000`** (`151/151` pages after `looks_like_table_page` + `page_bands`) -> **Keep exact UDR geometry parity** |
| **XLSX Workbook Reading (`3` corpus files)** | `openpyxl` (read_only) | `python-calamine` | `VicPol` (`0.101s` vs `0.007s`), `BVB` (`0.098s` vs `0.008s`), `L&G 4065 rows` (`0.573s` vs `0.052s`) -> **Use `python-calamine` pre-screen (11–14x faster)** |
