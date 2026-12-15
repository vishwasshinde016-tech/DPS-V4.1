"""V4 Slice 6 tests: OKF hybrid target resolution & effective_covenants + BARGAIN E4_CONSISTENCY."""

from __future__ import annotations

import json
import uuid

from dps.export import okf_graph
from dps.extraction import cascade
from tests.unit.test_bargain_router import NOTS, ROWS, _client, _pack
from tests.unit.test_extractor_http import _answer


def _doc(job_id: str, doc_type: str, created_at: str, items: list[tuple[dict, dict]]):
    return {
        "job": {
            "dps_job_id": job_id,
            "cts_job_id": f"cts-{job_id}",
            "doc_sha256": hashlib_sha(job_id),
            "created_at": created_at,
            "doc_type": doc_type,
        },
        "facts": items,
    }


def hashlib_sha(s: str) -> str:
    return uuid.uuid5(uuid.NAMESPACE_DNS, s).hex * 2


def _ev(key: str, kind: str, metric: str | None, sec: str, expr: str, sched=None, changes=None, doc_type="AGREEMENT"):
    return {
        "dpsKey": key,
        "category": kind,
        "term": expr[:40],
        "metric": metric,
        "conditionExpression": expr,
        "conditionType": "COVENANT",
        "thresholdSchedule": sched or [],
        "docType": doc_type,
        "evidence": [{"section": sec}],
        "changes": changes or [],
        "status": "ACTIVE",
        "evidenceId": f"ev-{key}",
    }


def test_okf_hybrid_links_renumbered_financial_and_schedule_non_financial() -> None:
    base_fin = (
        {"cts_item_json": {"frequency": "QUARTERLY"}, "needs_check": False},
        _ev(
            "k-fin",
            "financial",
            "NET_LEVERAGE",
            "5.01",
            "Net Leverage <= 3.50:1",
            sched=[{"from": None, "to": None, "operator": "<=", "value": 3.5, "currency": None}],
        ),
    )
    base_nf = (
        {"cts_item_json": {"frequency": "ANNUALLY"}, "needs_check": False},
        _ev(
            "k-escp",
            "non_financial",
            None,
            "Schedule 2 Section I.A",
            "Borrower shall implement the Environmental and Social Commitment Plan annually",
        ),
    )
    base_other = (
        {"cts_item_json": {"frequency": "QUARTERLY"}, "needs_check": False},
        _ev(
            "k-ins",
            "non_financial",
            None,
            "Schedule 2 Section II.B",
            "Borrower shall maintain adequate property insurance with reputable insurers",
        ),
    )
    # Amendment renumbers/omits exact sections (metric matches cross-section; ESCP matches via hybrid semantic text)
    am_fin = (
        {"cts_item_json": {"frequency": "QUARTERLY"}, "needs_check": False},
        _ev(
            "k-fin-v2",
            "financial",
            "NET_LEVERAGE",
            "9.02",
            "Net Leverage <= 4.00:1",
            sched=[{"from": None, "to": None, "operator": "<=", "value": 4.0, "currency": None}],
            changes=[{"op": "THRESHOLD", "section": "Clause 9.02", "effectiveDate": "2026-06-01", "old": "3.50:1"}],
            doc_type="AMENDMENT",
        ),
    )
    am_nf = (
        {"cts_item_json": {"frequency": "ANNUALLY"}, "needs_check": False},
        _ev(
            "k-escp-v2",
            "non_financial",
            None,
            "Schedule 2",
            "Borrower shall implement and update the Environmental and Social Commitment Plan annually",
            changes=[
                {
                    "op": "AMEND",
                    "section": "Schedule 2",
                    "effectiveDate": "2026-06-01",
                    "old": "Borrower shall implement the Environmental and Social Commitment Plan annually",
                }
            ],
            doc_type="AMENDMENT",
        ),
    )
    docs = [
        _doc("j1", "ONBOARDING", "2025-01-01T00:00:00Z", [base_fin, base_nf, base_other]),
        _doc("j2", "AMENDMENT", "2026-06-01T00:00:00Z", [am_fin, am_nf]),
    ]
    g = okf_graph.build("CP-WB-HYBRID", docs)
    edges = {e["new_dps_key"]: e for e in g["amendment_edges"]}
    assert edges["k-fin-v2"]["supersedes_dps_key"] == "k-fin"
    assert edges["k-escp-v2"]["supersedes_dps_key"] == "k-escp"

    eff = {c["dps_key"]: c for c in g["effective_covenants"]}
    assert set(eff) == {"k-fin-v2", "k-escp-v2", "k-ins"}
    assert eff["k-fin-v2"]["effective_from"] == "2026-06-01"
    assert eff["k-fin-v2"]["supersedes_dps_key"] == "k-fin"


def test_bargain_consistency_fallback_escalates_on_disagreement(monkeypatch) -> None:
    monkeypatch.setattr("dps.extraction.extractor._backoff", lambda s: None)
    wp = _pack()
    call_n = {"mini": 0}
    frontier_sids: list[str] = []

    # Second pass on tier-1 mini changes operator '>=' -> '<=' on row 1, forcing E4_CONSISTENCY escalation
    alt_row = list(ROWS[1])
    alt_row[6] = ">="

    def mini_handler(req):
        call_n["mini"] += 1
        rows = ROWS if call_n["mini"] == 1 else [ROWS[0], alt_row]
        return _answer(json.dumps({"i": rows, "n": NOTS}))

    def frontier_handler(req):
        body = json.loads(req.content)
        frontier_sids.append(body["messages"][1]["content"])
        return _answer(json.dumps({"i": ROWS, "n": NOTS}))

    res = cascade.run(
        _client(mini_handler, "mini"),
        _client(frontier_handler, "frontier"),
        {"pack-01": wp},
        workers=1,
        use_logprobs=False,
        consistency_fallback=True,
    )
    assert call_n["mini"] == 2
    assert len(frontier_sids) == 1
    _out, meta = res["pack-01"]
    assert meta["cascade"]["tier"] == "FRONTIER_T2"
    assert "E4_CONSISTENCY" in meta["cascade"]["rules"]


def test_cascade_calibrate_tau_persists_or_computes() -> None:
    # calibrate_tau returns percentile threshold cleanly across labelled sample logprobs
    samples = [(-0.05, True), (-0.12, True), (-0.85, False), (-1.20, False)]
    tau_val = cascade.calibrate_tau(samples)
    assert isinstance(tau_val, float)
    assert -1.5 <= tau_val <= 0.0
