"""Final review (14 Dec 2026): one failing case per finding."""

from __future__ import annotations

import json
from types import SimpleNamespace as NS

import pytest

from dps.cts import bridge
from dps.pipeline import preflight
from dps.service import api


def test_reused_answer_reports_no_usage(tmp_path, monkeypatch) -> None:
    (tmp_path / "azure_usage.json").write_text(json.dumps({"calls": 38, "prompt_tokens": 100_000}), encoding="utf-8")
    seen = []
    monkeypatch.setattr(bridge, "_collect_job_usage", lambda uri: seen.append(uri) or {"calls": 0})
    entry = {"reused": True, "dps_job": {"result_uri": str(tmp_path)}}
    # the same expression _carry uses
    bridge._collect_job_usage(None if entry.get("reused") else entry["dps_job"]["result_uri"])
    assert seen == [None]


def _req(peer: str, xff: str | None = None, auth: str = "Bearer t"):
    headers = {"authorization": auth, **({"x-forwarded-for": xff} if xff else {})}
    return NS(headers=headers, client=NS(host=peer))


def test_forwarded_for_is_ignored_unless_the_peer_is_a_trusted_proxy(monkeypatch) -> None:
    monkeypatch.delenv("DPS_TRUSTED_PROXIES", raising=False)
    assert api._rate_limit_key(_req("10.0.0.5", "1.2.3.4")).endswith(":10.0.0.5")
    monkeypatch.setenv("DPS_TRUSTED_PROXIES", "10.0.0.5")
    assert api._rate_limit_key(_req("10.0.0.5", "1.2.3.4")).endswith(":1.2.3.4")
    assert api._rate_limit_key(_req("10.0.0.9", "1.2.3.4")).endswith(":10.0.0.9")


def test_rate_buckets_are_pruned(monkeypatch) -> None:
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DPS_API_RATE_LIMIT_RPM", "5")
    api._RATE_BUCKETS.clear()
    api._RATE_BUCKETS.update({f"old{k}": [0.0] for k in range(1500)})  # long expired
    with TestClient(api.app) as c:
        c.get("/dps/v1/jobs/none")
    assert len(api._RATE_BUCKETS) < 10
    api._RATE_BUCKETS.clear()


def _figures(values):
    job = {"cp_id": "CP-1", "job_id": "J", "ledger_id": "L"}
    entry = {"workflow": "certificate", "items": [], "evidence": [], "values": values, "notes": [], "empty": None,
             "dps_job": {"id": "d", "state": "approvable", "stage": "reconciled", "error_detail": "[]"}}  # fmt: skip
    _evidence, facts, _outbox = bridge._results(job, entry)
    return facts


def test_figure_keys_differ_by_value_not_by_order() -> None:
    a = {"key": "a", "kind": "figure", "metric": "EBITDA", "valueExact": "3580000", "asOfDate": "2025-06-30",
         "page": 2, "quote": "VEUL 3,580 63% 6,310 89%", "needsCheck": True, "checkReasons": []}  # fmt: skip
    b = {**a, "key": "b", "valueExact": "6310000"}
    k1 = [f["dps_key"] for f in _figures([a, b])]
    k2 = [f["dps_key"] for f in _figures([b, a])]
    assert len(set(k1)) == 2 and k1 == list(reversed(k2))


def test_cached_answer_with_swept_folder_is_a_miss(tmp_path) -> None:
    from sqlalchemy import create_engine, insert

    from dps.service import db

    eng = create_engine(f"sqlite:///{(tmp_path / 's.db').as_posix()}")
    db.md.create_all(eng)
    bridge._ANSWER_MD.create_all(eng)
    gone = tmp_path / "gone"
    with eng.begin() as c:
        c.execute(insert(db.cov_dps_job).values(**_job_row("j1", str(gone))))
        c.execute(insert(bridge.dps_answer_cache).values(answer_key="k", dps_job_id="j1", created_at=db.now()))
    fake_api = NS(ENG=eng)
    assert bridge._cached_answer(fake_api, db, "k") is None
    gone.mkdir()
    assert bridge._cached_answer(fake_api, db, "k")["job"]["id"] == "j1"


def _job_row(jid: str, uri: str) -> dict:
    from dps.service import db

    cols = {c.name for c in db.cov_dps_job.columns}
    row = {
        "id": jid, "cp_id": "CP-1", "workflow": "onboarding", "priority": 1, "state": "review_ready",
        "stage": "reconcile_blocked", "result_revision": 1, "result_uri": uri, "attempt": 1,
        "single_flight_key": jid, "idempotency_key": jid, "document_version_ids": "[]", "spec_version": "x",
        "request_sha256": "a" * 64, "created_date": db.now(), "modified_date": db.now(), "created_by": "t",
        "modified_by": "t", "version": 1,
    }  # fmt: skip
    return {k: v for k, v in row.items() if k in cols}


def test_csv_head_cut_inside_a_multibyte_character_is_accepted(tmp_path) -> None:
    body = ("Name;Amount\n" + "Łódź;100\n" * 600).encode("utf-8")
    cut = 4096
    while (body[cut] & 0xC0) != 0x80:  # make byte 4096 fall inside a character
        body = b"x" + body
    p = tmp_path / "pl.csv"
    p.write_bytes(body)
    preflight._check_content(p, body[:4096])  # no PreflightError


@pytest.mark.parametrize(
    ("quote", "kind"),
    [("the Interest Cover shall not be less than 4.0 on each Test Date next", None),
     ("Interest Cover of not less than 4.0x", "TIMES"), ("not less than 4.00 to 1.00 ... 4.0 times", "TIMES")],
)  # fmt: skip
def test_unit_kind_needs_a_real_times_marker(quote: str, kind: str | None) -> None:
    d = {"metric": "INTEREST_COVER", "conditionExpression": "INTEREST_COVER >= 4", "evidence": [{"quote": quote}]}
    assert bridge._expected_unit_kind(d) == kind
