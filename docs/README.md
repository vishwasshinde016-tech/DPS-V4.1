# DPS V4 Documentation

| Document | For whom | What |
|---|---|---|
| [setup.md](setup.md) | developers, GitHub Copilot | Complete standalone setup, `.env.example` wiring, mandatory packages, and optional Arize Phoenix prompt |
| [architecture-guide.md](architecture/architecture-guide.md) | new developers, reviewers | **Beginner-Friendly End-to-End Architecture Guide & 8 Verified Diagrams (`.mmd` + `.svg`)**: 1-document walkthrough, 3-level system/IPC/flow views, formats vs business types, verified tech versions, failure/lineage |
| [architecture/DPS-V4-final-architecture.md](architecture/DPS-V4-final-architecture.md) | architect, DPS team | **Authoritative DPS V4 (`4.0.0`) Deep Architecture**: 4-flow routing, complete Level 0–2 DFDs, dual-engine `v3_hybrid` + `frozen_ctsdps`, Keep/Fix/Replace audit, currency/locale/breach guards |
| [architecture/DPS-V4-release-architecture.md](architecture/DPS-V4-release-architecture.md) | architect, operations | Verified V4 release scorecard, currency/locale/date/breach hardening, concurrency blast & RSS-recycle metrics, holdout totals, rollback guide |
| [architecture/DPS-V4-primary-research.md](architecture/DPS-V4-primary-research.md) | architect, AI engineers | Primary-source benchmarks: `pypdfium2` vs `playa-pdf`, `onnxruntime` vs `openvino`, `python-calamine` vs `openpyxl`, BARGAIN |
| [architecture/readers-and-reconciliation.md](architecture/readers-and-reconciliation.md) | everyone | Plain-English guide: DPS fast paths vs `v3_hybrid` / frozen Parser Version One (`ctsdps` `57372c21`) and `R1–R4` reconciliation |
| [diagrams/](architecture/diagrams) | everyone | Eight code-verified Mermaid sources (`.mmd`) & standalone `.svg` diagrams: sequence walkthrough, 3-level architecture/IPC/flow, file formats, workflows, recovery, and provenance ERD |
| [cts-integration.md](integration/cts-integration.md) | CTS developer | Exact integration contract: `cov_document_job`, gateway APIs, retries, outbox, evidence API (`:8765` rate limit + security headers), `metrics_json["usage"]`, statuses & `-Mode all` |
| [integration/INTEGRATION-PROMPT.md](integration/INTEGRATION-PROMPT.md) | CTS developer, UI team | Ready-to-use integration guide, `.env` settings, `cov_dps_evidence`, and joint test checklist |
| [PRD-DPS-V4.md](prd.md) | everyone | DPS V4 (`4.0.0`) product requirements extending the Dec 9–10 CTS contract (`F1–F24`, `N1–N7`, `O1–O11`) |
| [last-discussion/MEETING-2026-12-10-decisions-and-open-points.md](decisions/meetings/MEETING-2026-12-10-decisions-and-open-points.md) | everyone | Meeting decisions & open points with CTS developer and architect (10 Dec 2026) |
| [demo.md](operations/demo.md) | presenters | Run the local demo (`.\scripts\start.ps1 -Mode demo` / `python scripts/demo.py`) |
| [samples/manifest.json](samples/manifest.json) | everyone | Real sample development corpus across flows and reference baseline metrics |
| [known-issues.md](operations/known-issues.md) | everyone | Current limits, feature toggles, and pending CTS integration items |
| [tracing.md](operations/tracing.md) | developers | Optional Arize Phoenix tracing & OpenTelemetry metrics setup |
| [logs-and-monitoring.md](operations/logs-and-monitoring.md) | developers, testers | Watch DPS while documents are processed: live log, job progress, per-job files, traces |
| [codex-judge.md](operations/codex-judge.md) | DPS team | Accuracy judging workflow: packet export and scoring |
| [developer-architect-questions/README.md](decisions/architect-questions/README.md) | CTS developer, architect | Open-questions workbook (`O1–O11`) |
| [why-this-build-is-faster/README.md](research/why-this-build-is-faster/README.md) | architects, reviewers | **Updated V4 Speed & AI Design Research** ([DPS-V4-AI-design-speed-research.pdf](research/why-this-build-is-faster/DPS-V4-AI-design-speed-research.pdf) + diagrams): compares DPS V4 against multi-agent orchestrators, Docling/Marker/Unstructured, and LlamaParse/ADE/Azure ACU with sources |

Start with [architecture-guide.md](architecture/architecture-guide.md) and [setup.md](setup.md). For deep internals and DFDs, read [architecture/DPS-V4-final-architecture.md](architecture/DPS-V4-final-architecture.md).
