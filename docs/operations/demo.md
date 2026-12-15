# Demo (DPS V4)

The demo runs real covenant documents through DPS V4 end-to-end against `tests/fakes/fake_cts_api/fake_cts.py` (local SQLite + HTTP `:9315` mock of the CTS contract). No external CTS database is touched.

## Before the demo (once)

1. Run setup (see [../setup.md](../setup.md)): `powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1`
2. Populate Azure OpenAI credentials (`AZURE_API_BASE`, `AZURE_API_KEY`, `AZURE_DEPLOYMENT`, `AZURE_API_VERSION`) in `.env` or `.dps\.env`.

## Run it

From `DPS-V4\`:

```powershell
.\scripts\start.ps1 -Mode demo        # 4 showcase documents (~2-3 minutes)
.\scripts\start.ps1 -Mode demo-all    # full sample benchmark
```

Or run `scripts\demo.py` directly:

```powershell
.\.venv\Scripts\python.exe scripts\demo.py out\demo-cert --flow monitoring-certificate
```

| Option | Meaning |
|---|---|
| `[out dir]` | Output folder (default `out/demo`). |
| `(none)` | 4-document showcase: WB 9085 onboarding, WB 9085 amendment, NV5 Q2 10-Q, Vital Energi certificate. |
| `--all` | Run all available sample documents in `docs/samples/manifest.json`. |
| `--flow NAME` | Filter by flow (`onboarding`, `amendment`, `monitoring-certificate`, `monitoring-statements`). |
| `--rows N` | Covenant rows printed per job (default `5`; `0` suppresses tables). |

Outputs inside the demo folder:
- `report.json`: status, timings, saved covenants/figures, `needsCheck` counts, and reference comparison.
- `cts.db`: simulated CTS tables (`cov_document_job`, `cov_applied_covenant_intermediate`, `cov_staging_value`).
- `work/`: DPS's unified store (`dps.db` SQLite WAL, or `DPS_DB_DSN`) + per-job artifacts.

Print tables from a completed run later: `python scripts\demo_show.py out\demo --rows 10`.

Flow & architecture diagrams: [architecture-guide.md](../architecture/architecture-guide.md), [diagrams/02-system-overview.svg](../architecture/diagrams/02-system-overview.svg), [diagrams/04-execution-flow.svg](../architecture/diagrams/04-execution-flow.svg), [architecture/DPS-V4-final-architecture.md](../architecture/DPS-V4-final-architecture.md), and [architecture/DPS-V4-release-architecture.md](../architecture/DPS-V4-release-architecture.md).

## What to highlight

- **Zero tables created in CTS:** `cts.db` contains only CTS schema tables; DPS state/evidence lives separately in `DPS_DB_DSN` / `work\dps.db`.
- **Single covenant row + dated schedule:** Step-downs collapse into one `dpsKey` row with `thresholdSchedule` & full `ev.v3` provenance in `cov_dps_evidence` (served on `:8765`).
- **Safety & false-pass protection:** Unverified numbers, mismatched operators, lender-side subjects, partial dates, and certificate printed thresholds are marked `needsCheck=true` for human confirmation rather than auto-accepted.
- **Deterministic zero-LLM fast paths:** Canonical CSV/XLSX tables and non-covenant DOCX memos bypass model calls at `$0` LLM cost.
