"""The pooled httpx client of extractor.AzureClient over httpx.MockTransport: legacy bytes unchanged, retries, the
rate-bucket calls (spec 6.3), the guarded hedge (6.4) and the G4 micro-retry (9.3). Offline: no model is called."""

from __future__ import annotations

import json
import threading
import time

import httpx
import pytest

from dps.export import wire
from dps.extraction import extractor
from dps.service import rate_limit
from tests.unit.test_wire_decoder import NOTS, ROWS, _doc

ENV = {"AZURE_API_BASE": "https://example.invalid/", "AZURE_API_KEY": "test-key", "AZURE_DEPLOYMENT": "dep",
       "AZURE_API_VERSION": "2025-01-01"}  # fmt: skip


def _answer(content: str, usage: dict | None = None, headers: dict | None = None) -> httpx.Response:
    data = {"choices": [{"message": {"content": content}, "finish_reason": "stop"}], "model": "m",
            "usage": usage or {"prompt_tokens": 100, "completion_tokens": 10}}  # fmt: skip
    return httpx.Response(200, json=data, headers=headers or {})


def _client(handler) -> extractor.AzureClient:
    return extractor.AzureClient(ENV, http=httpx.Client(transport=httpx.MockTransport(handler)))


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    waits: list[float] = []
    monkeypatch.setattr(extractor, "_backoff", waits.append)
    monkeypatch.setattr(extractor, "_CACHE_KEY_REJECTED", False)
    monkeypatch.delenv("DPS_PROMPT_CACHE_KEY", raising=False)
    return waits


def test_legacy_request_is_byte_for_byte_the_old_one():
    sent = []

    def handler(req):
        sent.append(req)
        return _answer('{"items": [], "not_obligations": []}')

    user = extractor.pack_prompt("⟦s:P001-S001⟧ The Borrower shall ...", ["P001-S001"], ["Borrower"])
    out, meta = _client(handler).call(extractor.SYSTEM, user)
    # the construction the urllib client used, copied here so a change to it fails this test
    old = json.dumps({"seed": extractor.SEED, **{
        "messages": [{"role": "system", "content": extractor.SYSTEM}, {"role": "user", "content": user}],
        "response_format": {"type": "json_object"},
        "max_completion_tokens": 8000,
    }}).encode("utf-8")  # fmt: skip
    assert sent[0].content == old
    assert user == ("DEFINED TERMS: Borrower\n\nLEDGER (settle every id): P001-S001\n\n"
                    "TEXT:\n⟦s:P001-S001⟧ The Borrower shall ...")  # fmt: skip
    assert sent[0].headers["api-key"] == "test-key" and sent[0].headers["content-type"] == "application/json"
    assert str(sent[0].url) == "https://example.invalid/openai/deployments/dep/chat/completions?api-version=2025-01-01"
    assert out == {"items": [], "not_obligations": []} and meta["attempt"] == 0


def test_server_errors_are_retried_with_backoff(_fast):
    codes = iter([500, 502, 200])

    def handler(req):
        code = next(codes)
        return _answer('{"items": []}') if code == 200 else httpx.Response(code, text="busy")

    out, meta = _client(handler).call("s", "u")
    assert [a["status"] for a in meta["attempts"]] == [500, 502, 200] and _fast == [2, 8]


def test_errors_keep_the_messages_callers_match_on():
    with pytest.raises(RuntimeError, match=r"^HTTP 400: bad"):
        _client(lambda req: httpx.Response(400, text="bad")).call("s", "u")

    def down(req):
        raise httpx.ConnectError("refused")

    with pytest.raises(RuntimeError, match=r"^network: refused") as e:
        _client(down).call("s", "u")
    assert len(e.value.attempts) == extractor.RETRIES + 1
    with pytest.raises(RuntimeError, match=r"^TRUNCATED"):
        _client(
            lambda req: httpx.Response(
                200, json={"choices": [{"message": {"content": "{}"}, "finish_reason": "length"}]}
            )
        ).call("s", "u")
    with pytest.raises(RuntimeError, match=r"^MALFORMED"):
        _client(lambda req: _answer('{"items": "x"}')).call("s", "u")


def test_429_with_retry_after_goes_through_on_throttle(monkeypatch, _fast):
    calls = []
    monkeypatch.setattr(rate_limit, "on_throttle", lambda p, s, ra: calls.append((p, s, ra)) or 11.0)
    codes = iter([429, 503, 200])

    def handler(req):
        code = next(codes)
        if code == 429:
            return httpx.Response(429, headers={"Retry-After": "7"})
        if code == 503:
            return httpx.Response(503, headers={"retry-after-ms": "1500"})
        return _answer('{"items": []}')

    _client(handler).call("s", "u")
    assert calls == [("azure:mini", 429, 7.0), ("azure:mini", 503, 1.5)]
    assert len(_fast) == 2 and all(11.0 <= w <= 11.0 * 1.25 for w in _fast)  # the breaker's wait, plus jitter


def test_quota_answers_do_not_use_up_the_failure_retries(monkeypatch, _fast):
    """NV5 live run 11 Dec 2026: 16 packs failed after four quick 429s. Five 429s and then an answer is a success;
    only more than THROTTLE_RETRIES quota answers fail the pack, and the waits grow."""
    monkeypatch.setattr(rate_limit, "on_throttle", lambda p, s, ra: 1.0)
    codes = iter([429] * 5 + [200])
    _client(lambda req: httpx.Response(429) if next(codes) == 429 else _answer('{"items": []}')).call("s", "u")
    assert len(_fast) == 5 and _fast[4] >= 32.0  # 2, 4, 8, 16, 32 s steps (Retry-After 1 s is not enough)
    _fast.clear()
    with pytest.raises(RuntimeError, match="HTTP 429"):
        _client(lambda req: httpx.Response(429)).call("s", "u")
    assert len(_fast) == extractor.THROTTLE_RETRIES


def test_budget_is_acquired_settled_and_success_reported(monkeypatch):
    log = []
    monkeypatch.setattr(rate_limit, "acquire_llm_budget", lambda p, est, cancel: log.append(("acquire", est)))
    monkeypatch.setattr(rate_limit, "settle", lambda p, est, act, rem=None: log.append(("settle", est, act, rem)))
    monkeypatch.setattr(rate_limit, "on_success", lambda p: log.append(("ok",)))
    usage = {"prompt_tokens": 1000, "completion_tokens": 50, "prompt_tokens_details": {"cached_tokens": 800}}
    _client(lambda req: _answer('{"items": []}', usage, {"x-ratelimit-remaining-tokens": "4242"})).call("s", "u")
    est = log[0][1]
    assert log == [("acquire", est), ("ok",), ("settle", est, 250, 4242)] and est > 8000


def test_cancelled_while_waiting_for_budget(monkeypatch):
    def fenced(p, est, cancel):
        raise rate_limit.JobCancelledError("Lease fenced while awaiting rate budget")

    monkeypatch.setattr(rate_limit, "acquire_llm_budget", fenced)
    with pytest.raises(RuntimeError, match=r"^CANCELLED: the job was cancelled"):
        _client(lambda req: _answer("{}")).call("s", "u")


def test_cache_key_rejected_once_is_dropped(monkeypatch):
    bodies = []

    def handler(req):
        body = json.loads(req.content)
        bodies.append(body)
        if "prompt_cache_key" in body:
            return httpx.Response(400, text="Unrecognized request argument supplied: prompt_cache_key")
        return _answer(json.dumps({"i": ROWS, "n": NOTS}))

    by_sid = _doc()
    wp = wire.WirePack("compact_tuple", "H\n", list(by_sid), by_sid)
    client = _client(handler)
    out, meta = extractor.call_wire(client, wp)
    assert [("prompt_cache_key" in b) for b in bodies] == [True, False] and len(out["items"]) == 2
    extractor.call_wire(client, wp)
    assert "prompt_cache_key" not in bodies[-1]  # remembered for the process


def test_micro_retry_sends_only_missing_sentences_and_merges():
    bodies = []

    def handler(req):
        body = json.loads(req.content)
        bodies.append(body)
        if len(bodies) == 1:  # the first answer leaves sentences 1 and 3 unsettled
            return _answer(json.dumps({"i": [ROWS[0]], "n": [[2, "X"]]}),
                           {"prompt_tokens": 900, "completion_tokens": 40})  # fmt: skip
        return _answer(json.dumps({"i": [ROWS[1][:2] + [[0]] + ROWS[1][3:]], "n": [[1, "D"]]}),
                       {"prompt_tokens": 300, "completion_tokens": 20})  # fmt: skip

    by_sid = _doc()
    sids = list(by_sid)
    out, meta = extractor.call_wire(_client(handler), wire.WirePack("compact_tuple", "H\n", sids, by_sid, sids[:2]))
    retry = bodies[1]
    assert retry["max_completion_tokens"] == 1500 and bodies[0]["max_completion_tokens"] == extractor.WIRE_MAX_TOKENS
    assert retry["messages"][0] == bodies[0]["messages"][0]
    assert "N = 2;" in retry["messages"][1]["content"] and "may assign" not in retry["messages"][1]["content"]
    assert [i["sentence_ids"] for i in out["items"]] == [[sids[0]], [sids[1]]]
    assert meta["wire"]["missing_first"] == [sids[1], sids[3]] and meta["wire"]["missing_after_retry"] == []
    assert meta["usage"]["prompt_tokens"] == 1200 and meta["usage"]["completion_tokens"] == 60


def test_failed_micro_retry_keeps_the_first_answer():
    n = {"k": 0}

    def handler(req):
        n["k"] += 1
        return _answer(json.dumps({"i": [ROWS[0]], "n": []})) if n["k"] == 1 else httpx.Response(400, text="no")

    by_sid = _doc()
    out, meta = extractor.call_wire(_client(handler), wire.WirePack("compact_tuple", "H\n", list(by_sid), by_sid))
    assert len(out["items"]) == 1 and "error" not in meta and meta["micro_retry"]["error"].startswith("HTTP 400")
    assert len(meta["wire"]["missing_after_retry"]) == 3


def test_malformed_compact_answer_fails_the_pack():
    by_sid = _doc()
    with pytest.raises(RuntimeError, match=r"^MALFORMED: "):
        extractor.call_wire(
            _client(lambda req: _answer("[1]")), wire.WirePack("compact_tuple", "", list(by_sid), by_sid)
        )


@pytest.mark.parametrize("allowed, expected", [(False, 1), (True, 2)])
def test_hedge_only_when_the_bucket_allows(monkeypatch, allowed, expected):
    monkeypatch.setattr(rate_limit, "hedge_allowed", lambda p, est: allowed)
    sent, lock = [], threading.Lock()

    def handler(req):
        with lock:
            sent.append(1)
            first = len(sent) == 1
        if first:
            time.sleep(1.6)  # slow first request: past the hedge time
        return _answer('{"items": [], "not_obligations": []}')

    res = extractor.run_packs(_client(handler), {"p1": "u"}, workers=4, hedge_after_s=0.2)
    time.sleep(1.8)  # let a losing request end before counting
    assert len(sent) == expected and "error" not in res["p1"][1]
    assert res["p1"][1]["hedge"] is (expected == 2)


def test_shared_client_is_one_pool_http1_by_default(monkeypatch):
    """One pool per process; HTTP/1.1 unless DPS_HTTP2=1 (HTTP/2 measured twice as slow on AED, 11 Dec 2026)."""
    monkeypatch.setattr(extractor, "_HTTP", None)
    monkeypatch.delenv("DPS_HTTP2", raising=False)
    c = extractor.http_client()
    assert c is extractor.http_client()
    assert c._transport._pool._http2 is False  # httpx keeps the flag on its connection pool
    monkeypatch.setattr(extractor, "_HTTP", None)
    monkeypatch.setenv("DPS_HTTP2", "1")
    assert extractor.http_client()._transport._pool._http2 is True
    monkeypatch.setattr(extractor, "_HTTP", None)
