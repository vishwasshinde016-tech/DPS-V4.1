"""V3 bridge contract and chaos tests (spec 5.1, 6.1, 12.1; Layers 3 and 4): evidence before callback, strict batch
check, one login for 32 workers, resume of a DELIVERING job without re-parse, split-brain fencing. Offline: fake CTS,
no model calls."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

WORK = Path(tempfile.mkdtemp(prefix="dps-v3-contract-"))
os.environ.setdefault("DPS_WORK_DIR", str(WORK))

import pytest  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

from dps.cts import bridge, payload  # noqa: E402
from dps.service import repo as R  # noqa: E402

fake_cts = pytest.importorskip("fake_cts_api.fake_cts")

DPS_JOB = {"id": "dps-1", "state": "approvable", "stage": "reconciled", "error_detail": "[]"}


def _fact(i: int) -> dict:
    return {"id": f"f{i}", "fact_kind": "obligation", "category": "financial", "metric_code": f"M{i}",
            "operator": "<=", "num_value": 3.75, "reasons_json": "[]", "clause": f"7.{i}",
            "quote": "The Net Leverage Ratio shall not exceed 3.75:1.00", "str_value": None, "item_key": f"k{i}",
            "effective_from": None, "effective_to": None, "currency": None, "frequency": "quarterly",
            "state": "grounded", "page_no": 12, "bbox": "[72.0, 100.5, 540.0, 130.0]", "as_of_date": None}  # fmt: skip


@pytest.fixture()
def cts(tmp_path):
    R.set_repo(R.Repo(f"sqlite:///{(tmp_path / 'store.db').as_posix()}").init())
    db = tmp_path / "cts.db"
    srv, base = fake_cts.serve(db, "tok-1", extras=True, user="dps-service", password="pw")
    doc = tmp_path / "agreement.pdf"
    doc.write_bytes(b"%PDF-1.4 test")
    did = fake_cts.add_document(db, doc, "CP-1001")
    jid = fake_cts.add_job(db, did, "CP-1001", "ONBOARDING", status="PENDING")
    yield db, base, jid
    srv.shutdown()
    R.set_repo(None)


def _entry(job: dict, n: int) -> dict:
    rows = payload.covenant_rows([_fact(i) for i in range(n)], DPS_JOB, job)
    return {"items": [r for r, _ in rows], "evidence": [d for _, d in rows], "values": [], "notes": [],
            "dps_job": DPS_JOB, "empty": None}  # fmt: skip


def _claim(db) -> tuple:
    eng = create_engine(f"sqlite:///{db.as_posix()}", future=True)
    return eng, bridge.claim(eng)


def _api(base):
    return bridge.CtsApi(base, user="dps-service", password="pw")


def _make_stale(db, jid):
    with create_engine(f"sqlite:///{db.as_posix()}", future=True).begin() as c:
        old = (datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=bridge.STALE_S + 60)).strftime(bridge.TS)
        c.execute(text("UPDATE cov_document_job SET updated_at = :o WHERE job_id = :j"), {"o": old, "j": jid})
    return old


def test_claim_writes_claimed_message_and_ledger(cts):
    db, _, jid = cts
    _, job = _claim(db)
    assert fake_cts.job(db, jid)["error_message"] == "0% - Claimed"
    led = R.get_repo().job(cts_job_id=jid)
    assert led["status"] == "PARSING" and led["lease_token"] == job["lease"] and job["mode"] == "NEW"


def test_evidence_committed_before_cts_callback(cts, monkeypatch):
    """Every evidenceId CTS receives can already be read through the View API while the POST is in flight."""
    from fastapi.testclient import TestClient

    from dps.service import api as dps_api

    db, base, jid = cts
    eng, job = _claim(db)
    entry = _entry(job, 7)
    monkeypatch.setattr(bridge, "_prepare", lambda *a: entry)
    monkeypatch.setenv("DPS_SERVICE_TOKEN", "svc")
    client = TestClient(dps_api.app)
    api = _api(base)
    real = api.save_covenants
    seen = []

    def checked(job_id, cp_id, items):
        for it in items:
            ev = json.loads(it["snapshotJson"])["evidenceId"]
            r = client.get(f"/dps/v1/covenant-evidence/{ev}", headers={"Authorization": "Bearer svc"})
            assert r.status_code == 200, r.text
            seen.append(ev)
        return real(job_id, cp_id, items)

    monkeypatch.setattr(api, "save_covenants", checked)
    bridge._carry(eng, api, job, threading.Event())
    assert len(seen) == 7 and fake_cts.job(db, jid)["status"] == "COMPLETED"


def test_batch_chunk_and_created_plus_updated_strict(cts, monkeypatch):
    """130 items go as 50 + 50 + 30; an answer whose counts do not match is retried and ends ERROR, never COMPLETED."""
    db, base, jid = cts
    monkeypatch.setattr(bridge, "RETRY_DELAYS_S", (0, 0, 0))  # retry at once; still three retries
    eng, job = _claim(db)
    monkeypatch.setattr(bridge, "_prepare", lambda *a: _entry(job, 130))
    api = _api(base)
    sizes = []

    def short(job_id, cp_id, items):
        sizes.append(len(items))
        return {"jobId": job_id, "cpId": cp_id, "createdCount": len(items) - 1, "updatedCount": 0}

    monkeypatch.setattr(api, "save_covenants", short)
    bridge._process_claimed(eng, api, job)  # first failure: released for a retry, still IN_PROGRESS
    assert fake_cts.job(db, jid)["status"] == "IN_PROGRESS" and sizes == [50]
    led = R.get_repo().job(cts_job_id=jid)
    assert led["status"] == "DELIVERING" and led["metrics_json"]["retry_n"] == 1
    for _ in range(len(bridge.RETRY_DELAYS_S)):  # every retry fails the same way: DELIVERING resumes only deliver
        _make_stale(db, jid)
        eng, job = _claim(db)
        assert job["mode"] == "DELIVER"
        bridge._process_claimed(eng, api, job)
    final = fake_cts.job(db, jid)
    assert final["status"] == "ERROR" and final["error_message"].startswith("CTS_SAVE_INCOMPLETE")
    states = {r["state"] for r in R.get_repo().outbox(led["dps_job_id"])}
    assert states == {"DEAD_LETTER"}
    assert R.get_repo().job(cts_job_id=jid)["status"] == "ERROR"


def test_batches_are_50_50_30(cts, monkeypatch):
    db, base, jid = cts
    eng, job = _claim(db)
    monkeypatch.setattr(bridge, "_prepare", lambda *a: _entry(job, 130))
    bridge._carry(eng, _api(base), job, threading.Event())
    assert fake_cts.calls(db).count(("POST", "intermediate-covenants")) == 3
    assert len(fake_cts.covenants(db, jid)) == 130
    assert fake_cts.job(db, jid)["error_message"] == "Extracted 130 covenants (0 flagged)"


def test_auth_stampede_lock(cts):
    """32 workers (separate clients, as separate processes would be) with no token: exactly one login."""
    db, base, _ = cts
    barrier = threading.Barrier(32)
    tokens, errors = [], []

    def go():
        try:
            barrier.wait()
            tokens.append(_api(base)._bearer())
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    ts = [threading.Thread(target=go) for _ in range(32)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors and len(set(tokens)) == 1
    assert fake_cts.calls(db).count(("POST", "login")) == 1


def test_refused_login_blocks_further_logins(cts):
    db, base, _ = cts
    bad = bridge.CtsApi(base, user="dps-service", password="wrong")
    with pytest.raises(bridge.CtsError):
        bad._bearer()
    with pytest.raises(bridge.CtsError) as e:
        bridge.CtsApi(base, user="dps-service", password="wrong")._bearer()
    assert "blocked" in str(e.value)
    assert fake_cts.calls(db).count(("POST", "login")) == 1


def test_stale_delivering_resume_without_reparse(cts, monkeypatch):
    """Worker A commits evidence, facts and outbox, sends one batch and dies. Worker B takes the job after STALE_S:
    0 parser or model calls, the remaining batches only, one COMPLETED."""
    db, base, jid = cts
    eng, job_a = _claim(db)
    entry = _entry(job_a, 120)
    runs = []
    monkeypatch.setattr(bridge, "_prepare", lambda *a: runs.append(1) or entry)
    api = _api(base)
    real = api.save_covenants
    sent = []

    def die_after_first(job_id, cp_id, items):
        if sent:
            raise KeyboardInterrupt("worker A dies")
        sent.append(len(items))
        return real(job_id, cp_id, items)

    monkeypatch.setattr(api, "save_covenants", die_after_first)
    with pytest.raises(KeyboardInterrupt):
        bridge._carry(eng, api, job_a, threading.Event())
    bridge._stop_beat(job_a)
    assert runs == [1] and R.get_repo().job(cts_job_id=jid)["status"] == "DELIVERING"
    _make_stale(db, jid)
    eng, job_b = _claim(db)
    assert job_b["mode"] == "DELIVER" and job_b["lease"] != job_a["lease"]
    monkeypatch.setattr(api, "save_covenants", real)
    bridge._process_claimed(eng, api, job_b)
    assert runs == [1]  # no re-parse, no model call
    assert fake_cts.job(db, jid)["status"] == "COMPLETED"
    assert fake_cts.calls(db).count(("POST", "intermediate-covenants")) == 3  # 50 by A, then 50 + 20 by B
    assert len(fake_cts.covenants(db, jid)) == 120


def test_split_brain_old_worker_is_fenced(cts, monkeypatch):
    """Worker A stalls past STALE_S; B takes the job. A's commit and A's COMPLETED are refused."""
    db, base, jid = cts
    eng, job_a = _claim(db)
    old = _make_stale(db, jid)
    job_a["fence"] = old  # A's last write was STALE_S ago (A stalled)
    eng_b, job_b = _claim(db)
    assert job_b and job_b["mode"] == "RESTART"
    monkeypatch.setattr(bridge, "_prepare", lambda *a: _entry(job_a, 3))
    with pytest.raises(bridge.Lost):
        bridge._carry(eng, _api(base), job_a, threading.Event())
    assert not bridge._finish(eng, job_a, "COMPLETED", "x")
    assert fake_cts.job(db, jid)["status"] == "IN_PROGRESS"
    assert R.get_repo().outbox(job_b["ledger_id"]) == []  # A wrote nothing


def test_lane_rules():
    now = datetime(2026, 12, 11, 12, 0, 0)
    pend = [{"cp_id": "CP-A", "created_at": now - timedelta(seconds=i)} for i in range(5)]
    lone = {"cp_id": "CP-Z", "created_at": now - timedelta(seconds=40)}
    assert bridge._lane(pend[0], pend + [lone], now)[0] == "BULK"
    lane, prio = bridge._lane(lone, pend + [lone], now)
    assert lane == "SINGLE" and prio == 1050  # a lone upload during a bulk burst stays interactive, aged 40 s
    many = [{"cp_id": f"CP-{i % 4}", "created_at": now - timedelta(minutes=10 * i)} for i in range(8)]
    assert bridge._lane(many[0], many, now)[0] == "BULK"


def test_sanitize_error():
    msg = ("boom at C:\\dps\\work\\x.pdf with Bearer eyJhbGciOi.abc.def during UPDATE cov_document_job SET x=1\n"
           "Traceback (most recent call last): secret")  # fmt: skip
    out = bridge.sanitize_error(msg)
    assert "eyJ" not in out and "C:\\" not in out and "cov_document_job" not in out and "Traceback" not in out
    assert len(bridge.sanitize_error("x" * 1000)) == 240


def test_solo_job_uses_the_whole_cap(monkeypatch):
    """Owner decision 11 Dec 2026: a job alone is not held to the spec's 24 calls; shared jobs still split the cap."""
    from dps.service import rate_limit

    class Store:
        def __init__(self, active):
            self.active = active

        def active_counts(self):
            return self.active

    monkeypatch.setattr(rate_limit, "_repo", lambda: Store({"SINGLE": 1, "BULK": 0}))
    rate_limit.set_job_lane("SINGLE")
    assert rate_limit.fair_workers(86) == rate_limit.aimd_cap()
    monkeypatch.setattr(rate_limit, "_repo", lambda: Store({"SINGLE": 1, "BULK": 20}))
    assert rate_limit.fair_workers(86) <= 24
    rate_limit.set_job_lane("BULK")
    assert rate_limit.fair_workers(86) <= int(rate_limit.aimd_cap() * 0.65) // 20 + 4
    rate_limit.set_job_lane(None)


def test_quota_from_env_else_learned_from_the_endpoint(monkeypatch):
    from dps.service import rate_limit

    monkeypatch.delenv("DPS_AZURE_TPM", raising=False)
    monkeypatch.delenv("DPS_AZURE_RPM", raising=False)
    monkeypatch.setattr(rate_limit, "_LEARNED", {"rpm": 0, "tpm": 0})
    assert rate_limit._limits() == (rate_limit._NO_LIMIT_RPM, rate_limit._NO_LIMIT_TPM)
    rate_limit.learn_limits(250000, 250)
    assert rate_limit._limits() == (250, 250000)
    monkeypatch.setenv("DPS_AZURE_TPM", "100000")
    assert rate_limit._limits() == (250, 100000)


@pytest.mark.skipif(
    not (Path(__file__).resolve().parents[2] / "docs/samples/amendment/us_select_comfort_waiver_2009a.pdf").is_file(),
    reason="docs/samples/ not present",
)
def test_all_model_calls_failed_is_error_with_no_callback(tmp_path, monkeypatch):
    """Spec 5 (EXTRACTING -> ERROR): a run in which every model call failed is retried and ends ERROR; nothing is
    committed or sent to CTS (v3 runs 11 Dec 2026 ended COMPLETED with only code-found items)."""
    from dps.pipeline import run_agreement, run_document

    pdf = Path(__file__).resolve().parents[2] / "docs/samples/amendment/us_select_comfort_waiver_2009a.pdf"
    monkeypatch.setattr(run_agreement, "main", lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("ALL_PACKS_FAILED: all 3 model calls failed (HTTP 400)")))  # fmt: skip
    with pytest.raises(RuntimeError, match="ALL_PACKS_FAILED"):
        run_document.main(str(pdf), str(tmp_path / "run"))

    R.set_repo(R.Repo(f"sqlite:///{(tmp_path / 'store.db').as_posix()}").init())
    db = tmp_path / "cts.db"
    srv, base = fake_cts.serve(db, "tok-1", extras=True, user="dps-service", password="pw")
    try:
        did = fake_cts.add_document(db, pdf, "CP-1001")
        jid = fake_cts.add_job(db, did, "CP-1001", "ONBOARDING", status="PENDING")
        monkeypatch.setattr(bridge, "RETRY_DELAYS_S", (0, 0, 0))
        monkeypatch.setattr(bridge, "run_engine", lambda *a, **k: {
            "job": {"id": "e1", "state": "failed_retry", "stage": "error", "error_code": "RuntimeError"},
            "facts": []})  # fmt: skip
        for _ in range(bridge.MAX_ATTEMPTS + 1):
            eng, job = _claim(db)
            if job is None:
                break
            bridge._process_claimed(eng, _api(base), job)
            if fake_cts.job(db, jid)["status"] == "ERROR":
                break
            _make_stale(db, jid)
        final = fake_cts.job(db, jid)
        assert final["status"] == "ERROR" and "failed" in final["error_message"]
        assert fake_cts.calls(db).count(("POST", "intermediate-covenants")) == 0
        assert fake_cts.covenants(db, jid) == []
        assert R.get_repo().job(cts_job_id=jid)["status"] == "ERROR"
    finally:
        srv.shutdown()
        R.set_repo(None)


def test_interactive_slot_is_reserved_during_a_bulk_upload(tmp_path):
    """Spec 6.1 item 4 with DPS_JOB_SLOTS >= 2: a slot never takes the last free place with a BULK job, and a claim
    that may not take BULK skips a bulk burst and takes the interactive upload."""
    assert bridge.slot_may_take_bulk(1, 0) and bridge.slot_may_take_bulk(2, 0)
    assert not bridge.slot_may_take_bulk(2, 1) and bridge.slot_may_take_bulk(3, 1)
    assert not bridge.slot_may_take_bulk(3, 2)
    assert bridge.slot_may_take_bulk(4, 1, reserved=2) and not bridge.slot_may_take_bulk(4, 2, reserved=2)
    assert not bridge.slot_may_take_bulk(2, 1, reserved=5)  # never more than slots - 1 reserved
    R.set_repo(R.Repo(f"sqlite:///{(tmp_path / 'store.db').as_posix()}").init())
    db = tmp_path / "cts.db"
    srv, _ = fake_cts.serve(db, "tok-1", extras=True, user="dps-service", password="pw")
    try:
        doc = tmp_path / "a.pdf"
        doc.write_bytes(b"%PDF-1.4 test")
        bulk = [fake_cts.add_job(db, fake_cts.add_document(db, doc, "CP-BULK"), "CP-BULK", "ONBOARDING")
                for _ in range(5)]  # fmt: skip
        eng = create_engine(f"sqlite:///{db.as_posix()}", future=True)
        assert bridge.claim(eng, allow_bulk=False) is None  # only bulk waits: the reserved slot stays free
        single = fake_cts.add_job(db, fake_cts.add_document(db, doc, "CP-ONE"), "CP-ONE", "ONBOARDING")
        job = bridge.claim(eng, allow_bulk=False)
        assert job["job_id"] == single and job["lane"] == "SINGLE"
        assert bridge.claim(eng)["lane"] == "BULK" and len(bulk) == 5
    finally:
        srv.shutdown()
        R.set_repo(None)


def test_bulk_upload_stays_bulk_after_its_first_jobs_are_claimed():
    """Blast run 11 Dec 2026: the last jobs of a bulk upload became SINGLE once the others were claimed."""
    now = datetime(2026, 12, 11, 12, 0, 0)
    upload = [{"cp_id": "CP-A", "created_at": now - timedelta(seconds=i)} for i in range(20)]
    last = upload[-1]
    assert bridge._lane(last, [last], now, recent=upload)[0] == "BULK"  # 19 already claimed, still one upload
    assert bridge._lane(last, [last], now)[0] == "SINGLE"  # the old view: only the waiting job


def test_monitoring_ocr_triage_and_certificate_preparsed_reuse(tmp_path, monkeypatch):
    """MONITORING scanned PDFs undergo bounded OCR triage instead of silent NO_STATEMENT_PAGES, _run_financials
    runs scanned OCR before failing empty, and _run_certificate reuses speculative UDR parses."""
    import dataclasses
    from types import SimpleNamespace

    from dps.extraction import certificate, fast_pass, financials
    from dps.parsing import ocr_certificate
    from dps.rules import reconcile
    from dps.service import worker

    pdf_path = tmp_path / "scanned_mon.pdf"
    pdf_path.write_bytes(b"%PDF-1.4 scanned")

    scanned_pages = [fast_pass.Page(1, "", 0, False, "SCANNED", "NO_TEXT")]
    monkeypatch.setattr(fast_pass, "read", lambda _p: scanned_pages)
    monkeypatch.setattr(
        ocr_certificate,
        "read_scanned",
        lambda _p, pages, include_suspect=False: [
            dataclasses.replace(p, text="Security Cover Certificate 1.25", chars=31) for p in pages
        ],
    )
    assert bridge.workflow_of({"type_of_job": "MONITORING"}, pdf_path) == "certificate"

    # Scanned financial PDF with no cert or statement headings reports SCANNED_PDF_NO_STATEMENTS + ocr_pages
    monkeypatch.setattr(
        ocr_certificate,
        "read_scanned",
        lambda _p, pages, include_suspect=False: [
            dataclasses.replace(p, text="General narrative notes only", chars=28) for p in pages
        ],
    )
    monkeypatch.setattr("dps.extraction.extractor.load_env", dict)  # no statement pages: no model call, no Azure keys
    monkeypatch.setattr("dps.extraction.extractor.AzureClient", lambda _e: SimpleNamespace())  # any model use fails
    items, summary = worker._run_financials(
        None,
        {"as_of_date": None},
        {"path": str(pdf_path), "document_version_id": "dv-fin"},
        tmp_path / "fin_out",
    )
    assert items == []
    assert "NO_STATEMENT_PAGES" in summary["incomplete_reasons"]
    assert "SCANNED_PDF_NO_STATEMENTS" in summary["incomplete_reasons"]
    assert summary["ocr_pages"] == [1]

    # _run_certificate reuses preparsed_fn bundle without invoking reconcile.run_parser twice
    digital_cert = [fast_pass.Page(1, "Compliance Certificate 31 March 2025", 36, False, "DIGITAL", "TEXT_OK")]
    monkeypatch.setattr(fast_pass, "read", lambda _p: digital_cert)
    monkeypatch.setenv("DPS_CERT_GEOTABLE", "true")
    called_run_parser = {"n": 0}
    monkeypatch.setattr(
        reconcile,
        "run_parser",
        lambda *_a, **_kw: (called_run_parser.__setitem__("n", called_run_parser["n"] + 1) or None, ""),
    )
    monkeypatch.setattr(reconcile, "parse_tables", lambda _f: [])
    monkeypatch.setattr(
        certificate,
        "extract",
        lambda *_a, **_kw: ([], {"complete": True, "incomplete_reasons": [], "provenance": {}}),
    )
    monkeypatch.setattr(financials, "statement_pages", lambda _p: {})
    monkeypatch.setattr("dps.extraction.extractor.load_env", dict)
    monkeypatch.setattr("dps.extraction.extractor.AzureClient", lambda _e: SimpleNamespace())

    _items, cert_summary = worker._run_certificate(
        None,
        {"as_of_date": None},
        {"path": str(pdf_path), "document_version_id": "dv-cert"},
        tmp_path / "cert_out",
        preparsed_fn=lambda: (tmp_path / "spec_udr", ""),
    )
    assert called_run_parser["n"] == 0
    assert cert_summary["provenance"]["tier1_tables"] == 0
