"""Production metrics of DPS V3 (spec section 12.3), as optional OpenTelemetry instruments.

Off unless DPS_METRICS_ENDPOINT is set AND opentelemetry packages (`[phoenix]`) are installed: without either, every
function here is a harmless no-op so core DPS runs without Phoenix/OpenTelemetry installed.

  dps.job.duration_seconds{doc_type,lane,parser_engine}  histogram, one per finished CTS job
  dps.llm.cache_hit_ratio{doc_type}                       histogram, cached / prompt tokens of a job's model calls
  dps.cascade.escalation_ratio{doc_type}                  histogram, BARGAIN Tier-2 escalation share per job
  dps.verify.false_pass_candidates_total{guard}           counter: facts held by a guard
  dps.outbox.dead_letter_total                            counter: outbox rows given up (job ERROR); P1 if > 0
  dps.cts.auth_blocked_gauge                              1 while CTS logins are blocked after a refusal; P1 if 1
"""

from __future__ import annotations

import logging
import os
import threading

try:
    from opentelemetry import metrics
except ImportError:  # Phoenix/OpenTelemetry optional: degrade cleanly to no-op metrics
    metrics = None  # type: ignore[assignment]

log = logging.getLogger("dps.telemetry")

FALSE_PASS_GUARDS = ("ANCHOR_MISMATCH", "SUBJECT_NOT_OBLIGOR", "SCHEDULE_ROW_WITHOUT_PERIOD", "PERIOD_PARTIAL_DATES")

_lock = threading.Lock()
_inst: dict = {}
_auth_blocked = {"value": 0}


class _NoOpInstrument:
    def record(self, *args, **kwargs) -> None:
        return None

    def add(self, *args, **kwargs) -> None:
        return None


_NOOP_INST = {
    "duration": _NoOpInstrument(),
    "cache": _NoOpInstrument(),
    "cascade": _NoOpInstrument(),
    "false_pass": _NoOpInstrument(),
    "dead_letter": _NoOpInstrument(),
}


def _setup() -> None:
    """Install the exporting provider once, when an endpoint and OpenTelemetry packages are both present."""
    if metrics is None:
        return
    endpoint = (os.environ.get("DPS_METRICS_ENDPOINT") or "").strip()
    if not endpoint:
        return
    try:
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    except ImportError as e:
        log.warning("DPS_METRICS_ENDPOINT is set but OpenTelemetry SDK is not installed (%s): metrics off", e)
        return

    interval = float(os.environ.get("DPS_METRICS_INTERVAL_S") or 30) * 1000
    reader = PeriodicExportingMetricReader(OTLPMetricExporter(endpoint=endpoint), export_interval_millis=interval)
    metrics.set_meter_provider(MeterProvider(metric_readers=[reader]))


def _instruments() -> dict:
    if metrics is None:
        return _NOOP_INST
    with _lock:
        if not _inst:
            _setup()
            m = metrics.get_meter("dps")
            _inst["duration"] = m.create_histogram("dps.job.duration_seconds", unit="s")
            _inst["cache"] = m.create_histogram("dps.llm.cache_hit_ratio")
            _inst["cascade"] = m.create_histogram("dps.cascade.escalation_ratio")
            _inst["false_pass"] = m.create_counter("dps.verify.false_pass_candidates_total")
            _inst["dead_letter"] = m.create_counter("dps.outbox.dead_letter_total")
            m.create_observable_gauge(
                "dps.cts.auth_blocked_gauge",
                callbacks=[lambda _o: [metrics.Observation(_auth_blocked["value"])]],
            )
        return _inst


def job_finished(seconds: float, doc_type: str | None, lane: str | None, parser_engine: str | None) -> None:
    _instruments()["duration"].record(
        seconds,
        {
            "doc_type": doc_type or "UNKNOWN",
            "lane": lane or "SINGLE",
            "parser_engine": parser_engine or "frozen_ctsdps",
        },
    )


def cache_hit(ratio: float, doc_type: str | None = None) -> None:
    _instruments()["cache"].record(ratio, {"doc_type": doc_type or "UNKNOWN"})


def cascade_ratio(ratio: float, doc_type: str | None = None) -> None:
    _instruments()["cascade"].record(ratio, {"doc_type": doc_type or "UNKNOWN"})


def held_by_guards(reasons_per_fact: list[list[str]]) -> int:
    """Count the facts a false-pass guard held; returns the count (also exported)."""
    n = 0
    for reasons in reasons_per_fact:
        for guard in FALSE_PASS_GUARDS:
            if any(str(r).startswith(guard) for r in reasons):
                _instruments()["false_pass"].add(1, {"guard": guard})
                n += 1
                break
    return n


def dead_letters(n: int) -> None:
    if n > 0:
        _instruments()["dead_letter"].add(n)


def auth_blocked(blocked: bool) -> None:
    _instruments()
    _auth_blocked["value"] = 1 if blocked else 0
