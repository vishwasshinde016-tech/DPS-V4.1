"""BARGAIN cascade (spec 10, Wave 2): E1-E4 triggers, the logprob probe and its fallback, tier-2 scope and merge,
the tier-1 slot freed before tier 2 is sent, and a tier-2 failure keeping tier 1. Offline: httpx.MockTransport."""

from __future__ import annotations

import json
import threading

import httpx
import pytest

from dps.export import wire
from dps.extraction import cascade, extractor
from tests.unit.test_extractor_http import ENV, _answer
from tests.unit.test_wire_decoder import NOTS, _doc, _sentence
from tests.unit.test_wire_decoder import ROWS as _ROWS

# the fixture rows with row 1 worded as printed (R1 exact): only the trigger under test fires
ROWS = [_ROWS[0], _ROWS[1][:3] + ["supply its audited financial statements within n7 days"] + _ROWS[1][4:]]


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(extractor, "_backoff", lambda s: None)
    monkeypatch.setattr(extractor, "_CACHE_KEY_REJECTED", False)
    monkeypatch.delenv("DPS_PROMPT_CACHE_KEY", raising=False)
    for k in ("DPS_BARGAIN_CASCADE_ENABLED", "DPS_MODEL_SUPPORTS_LOGPROBS", "DPS_MINI_MODEL", "DPS_FRONTIER_MODEL",
              "DPS_BARGAIN_TAU"):  # fmt: skip
        monkeypatch.delenv(k, raising=False)
    cascade._PROBED.clear()


def _client(handler, deployment="dep") -> extractor.AzureClient:
    return extractor.AzureClient({**ENV, "AZURE_DEPLOYMENT": deployment},
                                 http=httpx.Client(transport=httpx.MockTransport(handler)))  # fmt: skip


def _pack(by_sid=None) -> wire.WirePack:
    by_sid = by_sid or _doc()
    return wire.WirePack("compact_tuple", "H\n", list(by_sid), by_sid)


def _items(rows, wp) -> dict:
    return wire.to_items(wire.decode_rows(json.dumps({"i": rows, "n": NOTS}), len(wp.sids), wp.fmt), wp.sids, wp.by_sid)


def test_off_by_default():
    assert cascade.enabled() is False


def test_clean_rows_do_not_escalate():
    wp = _pack()
    assert cascade.triggers(wp, _items(ROWS, wp), {}, -0.35) == ([], {})


def test_e1_flag_escalates_the_row_with_two_sentences_either_side():
    wp = _pack()
    rows = [ROWS[0][:10] + [1], ROWS[1]]
    idx, why = cascade.triggers(wp, _items(rows, wp), {}, -0.35)
    assert why == {"E1": 1} and idx == [0, 1, 2]


def test_e2_anchor_mismatch_and_near_miss_escalate():
    wp = _pack()
    out = _items(ROWS, wp)
    out["items"][0]["expr"] = "Leverage Ratio <= 3.50:1"  # 3.50 is not printed in the cited sentence
    assert cascade.triggers(wp, out, {}, -0.35)[1] == {"E2": 1}
    near = _items(_ROWS, wp)  # "deliver audited statements within 120 days": a paraphrase, R1 78.6
    assert cascade.triggers(wp, near, {}, -0.35) == ([0, 1, 2, 3], {"E2": 1})


def test_e3_amendment_replacement_wording_escalates():
    s = _sentence("P009-S001", "Section 7.11(a) is hereby deleted in its entirety and replaced with: the Leverage "
                  "Ratio shall not exceed 3.00:1.", [("n41", "3.00:1", "RATIO")])  # fmt: skip
    wp = _pack({s.sid: s})
    row = ["F", "Leverage Ratio", [0], "Leverage Ratio <= n41", "NET_LEVERAGE", "n41", "<=", "QUARTERLY", "B", None, 0]
    out = wire.to_items(wire.decode_rows(json.dumps({"i": [row], "n": []}), 1, wp.fmt), wp.sids, wp.by_sid)
    assert cascade.triggers(wp, out, {}, -0.35)[1] == {"E3": 1}


def _char_logprobs(content: str, low: str, row: int) -> list[dict]:
    """One token per character; logprob -3 on the characters of `low` inside row `row`'s span, 0 elsewhere."""
    spans = cascade._row_spans(content)
    s, e = spans[row][6]  # op column
    return [{"token": ch, "logprob": -3.0 if s <= i < e else 0.0} for i, ch in enumerate(content)]


def test_semantic_logprob_reads_only_decision_columns():
    content = json.dumps({"i": ROWS, "n": NOTS})
    spans = cascade._row_spans(content)
    assert len(spans) == 2 and content[slice(*spans[0][6])] == '"<="' and content[slice(*spans[1][2])] == "[1]"
    lp = cascade.semantic_logprob(content, _char_logprobs(content, "<=", 0))
    assert lp[0] < -0.35 < lp[1] == 0.0
    # an unsure title does not count: only kind, thresh, op and freq are decision tokens
    s, e = spans[1][1]
    toks = [{"token": ch, "logprob": -9.0 if s <= i < e else 0.0} for i, ch in enumerate(content)]
    assert cascade.semantic_logprob(content, toks) == [0.0, 0.0]


def test_e4_needs_logprobs_and_falls_back_without_them():
    wp = _pack()
    content = json.dumps({"i": ROWS, "n": NOTS})
    out = _items(ROWS, wp)
    meta = {"logprobs": _char_logprobs(content, "<=", 0)}
    assert cascade.triggers(wp, out, meta, -0.35)[1] == {"E4": 1}
    assert cascade.triggers(wp, out, {}, -0.35) == ([], {})  # no logprobs: E1-E3 only, nothing breaks


def test_probe_disables_logprobs_on_400_and_env_overrides(monkeypatch):
    calls = []

    def handler(req):
        calls.append(json.loads(req.content))
        return httpx.Response(400, text="logprobs is not supported with this model")

    c = _client(handler)
    assert cascade.logprobs_supported(c) is False and cascade.logprobs_supported(c) is False
    assert len(calls) == 1 and calls[0]["logprobs"] is True  # probed once per deployment
    assert cascade.logprobs_supported(_client(lambda r: _answer("OK"), "other")) is True
    monkeypatch.setenv("DPS_MODEL_SUPPORTS_LOGPROBS", "false")
    assert cascade.logprobs_supported(_client(lambda r: _answer("OK"), "third")) is False


def test_logprobs_only_sent_when_asked():
    wp = _pack()
    assert "logprobs" not in wp.payload(100)
    from dataclasses import replace

    assert replace(wp, logprobs=True).payload(100)["top_logprobs"] == 2


def test_tier_envs_share_one_bucket_for_one_deployment(monkeypatch):
    assert cascade.tier_envs(ENV)[2] is True
    monkeypatch.setenv("DPS_FRONTIER_MODEL", "big")
    mini, frontier, shared = cascade.tier_envs(ENV)
    assert (mini["AZURE_DEPLOYMENT"], frontier["AZURE_DEPLOYMENT"], shared) == ("dep", "big", False)


def _flagged_mini(seen_threads):
    def handler(req):
        seen_threads.append(threading.current_thread().name)
        return _answer(json.dumps({"i": [ROWS[0][:10] + [1], ROWS[1]], "n": NOTS}))

    return handler


def test_run_sends_only_the_window_to_frontier_and_merges():
    frontier_bodies, mini_threads = [], []

    def frontier(req):
        body = json.loads(req.content)
        frontier_bodies.append(body)
        # tier 2 re-reads sentences 0..2 and finds the covenant unconditional
        return _answer(json.dumps({"i": [ROWS[0], ROWS[1]], "n": [[2, "X"]]}))

    wp = _pack()
    res = cascade.run(_client(_flagged_mini(mini_threads)), _client(frontier, "big"), {"p1": wp}, workers=2,
                      use_logprobs=False, hedge_after_s=None)  # fmt: skip
    out, meta = res["p1"]
    assert meta["cascade"]["tier"] == "FRONTIER_T2" and meta["cascade"]["rules"] == {"E1": 1}
    assert meta["cascade"]["sentences"] == 3 and "logprobs" not in meta
    user = frontier_bodies[0]["messages"][1]["content"]
    assert "P007-S004" not in user and "logprobs" not in frontier_bodies[0]  # only the window; no E4 on tier 2
    assert {it["applicability"] for it in out["items"]} == {"UNCONDITIONAL"}  # tier 1's flagged row replaced
    assert len(out["items"]) == 2 and [n["sid"] for n in out["not_obligations"]].count("P007-S004") == 1


def test_tier1_worker_is_free_before_tier2_is_sent(monkeypatch):
    """Spec 10.1 step 2: the escalation is submitted from run_packs' collector after the tier-1 worker returned."""
    order = []
    real = cascade.triggers

    def spy(*a, **k):
        order.append(("triggers", threading.current_thread().name))
        return real(*a, **k)

    monkeypatch.setattr(cascade, "triggers", spy)
    cascade.run(_client(_flagged_mini([])), _client(lambda r: _answer(json.dumps({"i": ROWS, "n": NOTS})), "big"),
                {"p1": _pack()}, workers=1, use_logprobs=False, hedge_after_s=None)  # fmt: skip
    assert order and not order[0][1].startswith(("dps-t2", "ThreadPoolExecutor"))


def test_frontier_failure_keeps_tier1():
    res = cascade.run(_client(_flagged_mini([])), _client(lambda r: httpx.Response(400, text="bad"), "big"),
                      {"p1": _pack()}, workers=2, use_logprobs=False, hedge_after_s=None)  # fmt: skip
    out, meta = res["p1"]
    assert meta["cascade"]["tier"] == "MINI_T1" and "frontier_error" in meta["cascade"]
    assert "CONDITIONAL" in {it["applicability"] for it in out["items"]}


def test_boundary_multi_sentence_closure_preserves_g4_coverage():
    """An intersecting multi-sentence tier-1 item pulls ALL its pack sentences into tier 2 so merge() never
    deletes it while tier 2 only saw part of its citation set."""
    sents = {
        f"P010-S00{i}": _sentence(f"P010-S00{i}", f"The Borrower shall maintain Leverage Ratio not exceed "
                                  f"{2 + i}.00:1.", [(f"n{i}", f"{2 + i}.00:1", "RATIO")])
        for i in range(6)
    }
    sids = list(sents)
    wp = wire.WirePack("compact_tuple", "H\n", sids, sents)
    # Item 0 cites [0, 2] cleanly; item 1 cites [4] and has flag=1 -> WINDOW=2 covers [2..5] initially, which intersects
    # item 0 at index 2 and MUST expand backward to pull index 0 into `idx`!
    row0 = ["F", "Cov 0", [0, 2], "Leverage Ratio <= n0", "NET_LEVERAGE", "n0", "<=", None, "B", None, 0]
    row1 = ["F", "Cov 4", [4], "Leverage Ratio <= n4", "NET_LEVERAGE", "n4", "<=", None, "B", None, 1]
    nots = [[1, "X"], [3, "X"], [5, "X"]]
    out1 = wire.to_items(wire.decode_rows(json.dumps({"i": [row0, row1], "n": nots}), len(sids), wp.fmt), sids, sents)
    idx, why = cascade.triggers(wp, out1, {}, -0.35)
    assert why == {"E1": 1} and idx == [0, 2, 3, 4, 5]


def test_calibration_roundtrip_and_calibrate_tau(tmp_path):
    from dps.service.repo import Repo

    cut = cascade.calibrate_tau([(-0.9, True), (-0.6, True), (-0.25, False), (-0.1, False)], alpha=0.05)
    assert cut == pytest.approx(-0.6, abs=1e-4)
    rp = Repo(f"sqlite:///{(tmp_path / 'cal.db').as_posix()}").init()
    cid = "gpt41mini_to_gpt41:CREDIT_AGREEMENT"
    rp.save_cascade_cutoff(cid, cut, sample_size=4, alpha=0.05, params={"source": "unit"})
    assert cascade.load_tau(cid, rp) == pytest.approx(cut, abs=1e-4)
    assert cascade.load_tau("missing", rp) == cascade.tau()
