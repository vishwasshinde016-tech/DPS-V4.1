# Tracing & Metrics in DPS V4 (Optional Arize Phoenix / OpenTelemetry)

Arize Phoenix & OpenTelemetry packages are **100% optional** and are **NOT** installed with core DPS dependencies ([../setup.md](../setup.md)). When uninstalled or when `DPS_TRACE_ENDPOINT` / `DPS_METRICS_ENDPOINT` are unset, `tracing.py` and `telemetry.py` run cleanly as zero-overhead no-ops.

## Optional Install

Install optional client SDKs only if you want trace/metric export:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements/phoenix.txt
```

And run Phoenix in an optional folder-local virtual environment (only if desired):

```powershell
py -3.12 -m venv .phoenix-venv
.\.phoenix-venv\Scripts\python.exe -m pip install arize-phoenix
powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1 -Mode phoenix                         # window 1 (:6006)
powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1 -Mode demo -Doc onb-aed440m -Trace    # window 2
```

## Settings

| Setting | Default | What |
|---|---|---|
| `DPS_TRACE_ENDPOINT` | unset (off) | OTLP/HTTP traces endpoint, e.g. `http://localhost:6006/v1/traces` |
| `DPS_TRACE_PROJECT` | `dps-v4` | Project name recorded on spans (`dps-v4` recommended in `.env`) |
| `DPS_TRACE_CONTENT` | `1` | `0`: record token counts, sizes, and timings without prompt/answer text |
| `DPS_METRICS_ENDPOINT` | unset (off) | OTLP/HTTP metrics endpoint (`http://collector:4318/v1/metrics`, exported every `DPS_METRICS_INTERVAL_S=30` s) |

Never traced: Azure keys, request headers, CTS tokens, raw image bytes (only sizes).

## What Spans & Metrics Capture

- **Trace Hierarchy (`tracing.py`):** CTS job (`AGENT`) → `worker.process` (`CHAIN`) → `route`, workflow (`onboarding` / `amendment` / `financials` / `certificate`), parallel `run_agreement` / `run_scanned` / `cascade` (`BARGAIN` Tier 2 when enabled), `Parser V1 (ctsdps)` (`TOOL`), and CTS gateway HTTP batches (`TOOL`).
- **OpenTelemetry Production Metrics (`telemetry.py`):**
  - `dps.job.duration_seconds{doc_type,lane,parser_engine}` (histogram)
  - `dps.llm.cache_hit_ratio{doc_type}` (histogram)
  - `dps.cascade.escalation_ratio{doc_type}` (histogram)
  - `dps.verify.false_pass_candidates_total{guard}` (`ANCHOR_MISMATCH`, `SUBJECT_NOT_OBLIGOR`, `SCHEDULE_ROW_WITHOUT_PERIOD`, `PERIOD_PARTIAL_DATES`)
  - `dps.outbox.dead_letter_total` (counter)
  - `dps.cts.auth_blocked_gauge` (`1` while CTS login blocked)
