# DPS V4 Selective Architecture Documentation

Only verified, current **DPS V4 (`4.0.0`)** specifications are kept in this folder. Legacy V2 and V3 historical drafts were removed cleanly so developers and auditors have a single source of truth.

| Document | Audience | What It Covers |
|---|---|---|
| **[../architecture-guide.md](architecture-guide.md)** | New developers, auditors | **Beginner-Friendly End-to-End Architecture Guide & 8 Verified Diagrams** ([`../diagrams/`](diagrams)): 1-document trace (`cert-maithon` + `onb-wb9085`), 3-level architecture/IPC/flow views, format vs business workflow routing, technology inventory, status/recovery, and ERD provenance |
| **[diagrams/deep-flow-libraries-payloads.png](diagrams/deep-flow-libraries-payloads.png)** ([HTML](diagrams/deep-flow-libraries-payloads.html)) | Everyone, demos | **One-page deep flow**: the 10 steps block by block (Input, Program, Libraries, Output), every library and engine (Python, C, C++, Rust, OCR models, Azure OpenAI) and the real payloads at each hand-over (CTS job row, engine payload, AI request and answer, CTS API login, covenants, figures, final status) |
| **[DPS-V4-final-architecture.md](DPS-V4-final-architecture.md)** | Architects, engineers | **Authoritative DPS V4 (`4.0.0`) Architecture Specification**: 4-flow routing, dual-engine parser (`v3_hybrid` + frozen `ctsdps` `57372c21`), Level 0–2 DFDs, storage/security boundaries, and executed milestones (`FIX-1`–`FIX-10`) |
| **[DPS-V4-release-architecture.md](DPS-V4-release-architecture.md)** | Architects, DevOps | **V4 Release Verification & Rollback Guide**: verified live corpus, 2026-12-13 audit remediation (`A-01..A-19`, `P-01..P-06`, `O-01..O-06`), 10-doc concurrency blast, `HOLDOUT.lock` scorecard, failure recovery, and `.env` toggle rollback matrix |
| **[DPS-V4-primary-research.md](DPS-V4-primary-research.md)** | AI / parser engineers | **Primary-Source CPU & Library Benchmarks**: `pypdfium2` vs `playa-pdf`, `onnxruntime` vs `openvino`, `python-calamine` vs `openpyxl`, and `BARGAIN` cascade notes (companion to [../why-this-build-is-faster/DPS-V4-AI-design-speed-research.pdf](../research/why-this-build-is-faster/DPS-V4-AI-design-speed-research.pdf)) |
| **[readers-and-reconciliation.md](readers-and-reconciliation.md)** | Everyone | **Plain-English Parsing & Reconciliation Guide**: how `v3_hybrid` / frozen Parser Version One (`ctsdps`) and `reconcile.py` (`R1–R4`) check quotes, digits, tables, and highlight boxes |

> **Runtime Defaults in `.env.example`:** `DPS_PARSER_ENGINE=v3_hybrid`, `DPS_ENFORCE_FROZEN_PARSER=false` (instant `.env` rollback to `frozen_ctsdps`), `DPS_JOB_SLOTS=4`, `DPS_SINGLE_RESERVED_SLOTS=2`, `DPS_BARGAIN_CASCADE_ENABLED=false`, `DPS_ENABLE_OKF_EXPORT=false`.
