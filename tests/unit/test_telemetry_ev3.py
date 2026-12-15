"""Spec 12.3 metrics (with & without optional OpenTelemetry) and the ev.v3 evidence keys (V2 doc 11.3)."""

from __future__ import annotations

import pytest

from dps.cts import bridge
from dps.observability import telemetry


def _values(reader) -> dict:
    out = {}
    for rm in reader.get_metrics_data().resource_metrics:
        for sm in rm.scope_metrics:
            for m in sm.metrics:
                out[m.name] = [p for p in m.data.data_points]
    return out


def test_telemetry_noop_when_opentelemetry_missing(monkeypatch):
    """DPS never requires OpenTelemetry/Phoenix: calls are safe no-ops when telemetry.metrics is None."""
    monkeypatch.setattr(telemetry, "metrics", None)
    monkeypatch.setattr(telemetry, "_inst", {})
    telemetry.job_finished(1.2, "ONBOARDING", "SINGLE", "frozen_ctsdps")
    telemetry.cache_hit(0.75, "ONBOARDING")
    telemetry.cascade_ratio(0.15, "ONBOARDING")
    assert telemetry.held_by_guards([["ANCHOR_MISMATCH:NUMBER:4.8"], ["SUBJECT_NOT_OBLIGOR"]]) == 2
    telemetry.dead_letters(1)
    telemetry.auth_blocked(True)
    telemetry.auth_blocked(False)


def test_metrics_are_recorded(monkeypatch):
    otel_metrics = pytest.importorskip("opentelemetry.sdk.metrics")
    otel_export = pytest.importorskip("opentelemetry.sdk.metrics.export")

    reader = otel_export.InMemoryMetricReader()
    provider = otel_metrics.MeterProvider(metric_readers=[reader])
    monkeypatch.setattr(telemetry.metrics, "get_meter", provider.get_meter)
    monkeypatch.setattr(telemetry, "_inst", {})
    telemetry.job_finished(12.5, "ONBOARDING", "SINGLE", "frozen_ctsdps")
    telemetry.cache_hit(0.9, "ONBOARDING")
    assert telemetry.held_by_guards([["ANCHOR_MISMATCH:NUMBER:4.8"], ["SUBJECT_NOT_OBLIGOR"], ["TERM:x"]]) == 2
    telemetry.dead_letters(3)
    telemetry.auth_blocked(True)
    v = _values(reader)
    assert v["dps.job.duration_seconds"][0].sum == 12.5
    assert sum(p.value for p in v["dps.verify.false_pass_candidates_total"]) == 2
    assert v["dps.outbox.dead_letter_total"][0].value == 3
    assert v["dps.cts.auth_blocked_gauge"][0].value == 1
    telemetry.auth_blocked(False)


def test_ev_v3_keys_are_added_beside_the_agreed_shape():
    d = {
        "evidenceId": "e1",
        "dpsKey": "k" * 32,
        "conditionExpression": "NET_LEVERAGE <= 3.75",
        "needsCheck": False,
        "checkReasons": [],
        "document": {"sha256": "a" * 64},
        "evidence": [
            {
                "factId": "f1",
                "page": 12,
                "boxes": [[1, 2, 3, 4]],
                "quote": "shall not exceed 3.75:1.00",
                "section": "7.11",
            }
        ],
        "resolver": {
            "formula_ast": "Expression(...)",
            "definitions": [{"term": "Leverage", "sid": "P001-S001", "page": 1, "text": "means"}],
        },
    }
    ev = bridge.ev_v3(d, "onboarding")
    assert ev["schemaVersion"] == "ev.v3" and ev["docType"] == "CREDIT_AGREEMENT" and ev["docSha256"] == "a" * 64
    assert ev["verification"]["rStatus"] == "R1_EXACT" and ev["verification"]["numericAnchorsMatched"] == ["3.75"]
    assert ev["sourceSpans"][0] == {
        "sid": "f1",
        "section": "7.11",
        "page": 12,
        "bbox": [1, 2, 3, 4],
        "text": "shall not exceed 3.75:1.00",
    }
    assert ev["referencedDefinitions"][0]["term"] == "Leverage" and ev["formulaAst"] == "Expression(...)"
    assert not set(ev) & set(d)  # nothing the View button reads is replaced
