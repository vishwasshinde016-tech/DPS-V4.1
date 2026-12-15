"""The DPS -> CTS contract as decided on 9-10 Dec 2026 (docs/decisions/meetings). Offline: fake CTS, no model calls."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path

WORK = Path(tempfile.mkdtemp(prefix="dps-contract-"))
os.environ["DPS_WORK_DIR"] = str(WORK)
os.environ["DPS_DB_URL"] = f"sqlite:///{(WORK / 'engine.db').as_posix()}"  # the bridge's own DPS database

import pytest  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402

from dps.cts import bridge, payload  # noqa: E402

fake_cts = pytest.importorskip("fake_cts_api.fake_cts")

FORBIDDEN = {"covenantId", "onboardingStatus", "thresholdSource", "cronExpression"}


def _fact(i: int, **kw) -> dict:
    f = {"id": f"f{i}", "fact_kind": "obligation", "category": "financial", "metric_code": "NET_LEVERAGE",
         "operator": "<=", "num_value": 3.75, "reasons_json": "[]", "clause": "7.11(a)",
         "quote": "The Net Leverage Ratio shall not exceed 3.75:1.00", "str_value": None, "item_key": f"k{i}",
         "effective_from": None, "effective_to": None, "currency": None, "frequency": "quarterly",
         "state": "grounded", "page_no": 12, "bbox": "[72.0, 100.5, 540.0, 130.0]", "as_of_date": None}  # fmt: skip
    return {**f, **kw}


JOB = {"job_id": "job-1", "cp_id": "CP-1001", "doc_id": "doc-1"}
DPS_JOB = {"id": "dps-1", "state": "approvable", "stage": "reconciled", "error_detail": "[]"}


def test_callback_row_follows_the_meeting():
    facts = [_fact(1), _fact(2, category="non_financial", metric_code=None, operator=None, num_value=None,
                                clause="6.01", quote="Deliver accounts within 120 days", page_no=40)]  # fmt: skip
    rows = payload.covenant_rows(facts, DPS_JOB, JOB)
    assert len(rows) == 2
    for row, detail in rows:
        assert not FORBIDDEN & row.keys()
        assert row["startDate"] is None and row["effectiveDate"] is None  # no date printed: none invented
        snap = json.loads(row["snapshotJson"])
        assert snap == {"source": "DPS", "evidenceId": detail["evidenceId"], "dpsKey": detail["dpsKey"],
                        "needsCheck": False}  # fmt: skip
        assert len(row["snapshotJson"]) < 300  # far under the 4000-character column
    fin = next(d for r, d in rows if r["conditionExpression"])
    assert fin["evidence"][0]["boxes"] == [[72.0, 100.5, 540.0, 130.0]] and fin["evidence"][0]["section"] == "7.11"
    again = payload.covenant_rows(facts, DPS_JOB, JOB)  # a retry: the same ids
    assert [d["evidenceId"] for _, d in again] == [d["evidenceId"] for _, d in rows]


def test_job_rules():
    assert bridge.TYPES["ASSESSMENT".lower()] == "monitoring" and bridge.TYPES["onboarding"] == "onboarding"
    assert bridge.nothing_found("onboarding", [], []) == "No covenants found in this document"
    assert bridge.nothing_found("certificate", [], []) == "No figures found in this document"
    assert bridge._expiry("2026-12-10T11:56:51.207108300Z").isoformat() == "2026-12-10T11:56:51"
    assert bridge.BATCH == 50 and bridge.RETRY_DELAYS_S == (10, 20, 40)


@pytest.fixture()
def cts(tmp_path):
    db = tmp_path / "cts.db"
    srv, base = fake_cts.serve(db, "tok-1", extras=True, user="dps-service", password="pw")
    doc = tmp_path / "agreement.pdf"
    doc.write_bytes(b"%PDF-1.4 test")
    did = fake_cts.add_document(db, doc, "CP-1001")
    jid = fake_cts.add_job(db, did, "CP-1001", "ONBOARDING", status="PENDING")
    yield db, base, jid
    srv.shutdown()


def test_login_and_resend_updates(cts):
    db, base, jid = cts
    api = bridge.CtsApi(base, user="dps-service", password="pw")
    items = [r for r, _ in payload.covenant_rows([_fact(1)], DPS_JOB, {**JOB, "job_id": jid})]
    assert api.save_covenants(jid, "CP-1001", items)["createdCount"] == 1
    api.token = "expired"  # the gateway answers 401: DPS logs in again and sends once more
    assert api.save_covenants(jid, "CP-1001", items)["updatedCount"] == 1  # same dpsKey: the same covenant
    assert len(fake_cts.covenants(db, jid)) == 1
    with pytest.raises(bridge.CtsError) as e:
        bridge.CtsApi(base, user="dps-service", password="wrong").save_covenants(jid, "CP-1001", items)
    assert e.value.code == 401


def _claimed(db, jid):
    cts = create_engine(f"sqlite:///{db.as_posix()}", future=True)
    job = bridge.claim(cts)
    assert job and job["job_id"] == jid and job["has_error_column"]
    return cts, job


def test_batches_of_50_evidence_and_completed(cts, monkeypatch):
    db, base, jid = cts
    cts_eng, job = _claimed(db, jid)
    facts = [_fact(i, clause=f"7.{i}", metric_code=f"M{i}") for i in range(120)]
    rows = payload.covenant_rows(facts, DPS_JOB, job)
    entry = {"items": [r for r, _ in rows], "evidence": [d for _, d in rows], "values": [], "notes": [],
             "dps_job": DPS_JOB, "empty": None}  # fmt: skip
    monkeypatch.setattr(bridge, "_prepare", lambda *a: entry)
    api = bridge.CtsApi(base, user="dps-service", password="pw")
    bridge._carry(cts_eng, api, job, threading.Event())
    final = fake_cts.job(db, jid)
    assert final["status"] == "COMPLETED" and final["error_message"] == "Extracted 120 covenants (0 flagged)"
    assert len(fake_cts.covenants(db, jid)) == 120
    assert fake_cts.calls(db).count(("POST", "intermediate-covenants")) == 3  # 50 + 50 + 20
    ev = bridge.evidence_detail(json.loads(fake_cts.covenants(db, jid)[0]["snapshot_json"])["evidenceId"])
    assert ev and ev["evidence"][0]["page"] == 12


def test_nothing_found_is_completed_with_message(cts, monkeypatch):
    db, base, jid = cts
    cts_eng, job = _claimed(db, jid)
    entry = {"items": [], "evidence": [], "values": [], "notes": [], "dps_job": DPS_JOB,
             "empty": "No covenants found in this document"}  # fmt: skip
    monkeypatch.setattr(bridge, "_prepare", lambda *a: entry)
    bridge._carry(cts_eng, bridge.CtsApi(base, user="dps-service", password="pw"), job, threading.Event())
    final = fake_cts.job(db, jid)
    assert (final["status"], final["error_message"]) == ("COMPLETED", "No covenants found in this document")


def test_progress_then_gateway_gives_up_after_three_retries(cts, monkeypatch):
    db, base, jid = cts
    cts_eng, job = _claimed(db, jid)
    assert bridge._beat(cts_eng, job)
    assert fake_cts.job(db, jid)["error_message"] == "10% - Started"  # V3 spec 2.1: "NN% - stage"

    def down(*a):
        raise bridge.CtsError(503, "POST", "/x", "down")

    monkeypatch.setattr(bridge, "_carry", down)
    monkeypatch.setattr(bridge, "_retries_used", lambda _job: len(bridge.RETRY_DELAYS_S))
    bridge._process_claimed(cts_eng, None, job)
    final = fake_cts.job(db, jid)
    assert final["status"] == "ERROR" and final["error_message"].startswith("CTS could not be reached after 3 retries")


def test_unreadable_or_locked_pdf_is_error_with_reason(tmp_path, monkeypatch):
    bad = tmp_path / "broken.pdf"
    bad.write_bytes(b"%PDF-1.4 not really")
    with pytest.raises(bridge.Fail, match="could not be opened"):
        bridge._check_pdf_opens(bad)
    import pypdfium2 as pdfium

    def locked(*_a, **_k):  # what PDFium answers for an encrypted file opened without its password
        raise pdfium.PdfiumError("Failed to load document (PDFium: Incorrect password error).")

    monkeypatch.setattr(pdfium, "PdfDocument", locked)
    with pytest.raises(bridge.Fail, match="password-protected"):
        bridge._check_pdf_opens(bad)


def test_fake_cts_checks_like_the_real_api(cts):
    """The fake answers what the developer's API answers, so DPS is checked against the same rules."""
    import urllib.error
    import urllib.request

    db, base, jid = cts

    def post(path, body, token=None):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json",
                                              **({"Authorization": f"Bearer {token}"} if token else {})})  # fmt: skip
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, None

    code, login = post("/api/v1/auth/login", {"username": "dps-service", "password": "pw"})
    assert code == 200 and {"accessToken", "accessTokenExpiresAt", "refreshToken", "refreshTokenExpiresAt", "roles",
                            "userId", "username"} <= login.keys()  # fmt: skip
    tok, cb = login["accessToken"], f"/api/v1/document-jobs/{jid}/intermediate-covenants"
    good = {"frequency": "MONTHLY", "snapshotJson": '{"source":"DPS"}', "conditionExpression": "DSCR >= 1.5",
            "startDate": "2026-12-01", "effectiveDate": "2026-12-01T00:00:00Z"}  # fmt: skip
    assert post("/api/v1/auth/login", {"username": "dps-service", "password": "x"})[0] == 401
    assert post(cb, {"cpId": "CP-1001", "items": [good]})[0] == 401  # no token
    nope = "/api/v1/document-jobs/nope/intermediate-covenants"
    assert post(nope, {"cpId": "CP-1001", "items": [good]}, tok)[0] == 404
    assert post(cb, {"cpId": "CP-9", "items": [good]}, tok)[0] == 400
    assert post(cb, {"cpId": "CP-1001", "items": []}, tok)[0] == 400
    assert post(cb, {"cpId": "CP-1001", "items": [{**good, "startDate": "01/12/2026"}]}, tok)[0] == 400
    assert post(cb, {"cpId": "CP-1001", "items": [{**good, "snapshotJson": "x" * 4001}]}, tok)[0] == 400
    code, saved = post(cb, {"cpId": "CP-1001", "items": [good]}, tok)
    assert code == 200 and saved == {"jobId": jid, "cpId": "CP-1001", "createdCount": 1, "updatedCount": 0}
    row = fake_cts.covenants(db, jid)[0]
    assert row["onboarding_status"] == "ACTIVE" and row["threshold_source"] == "MASTER" and row["covenant_id"]
    assert fake_cts.job(db, jid)["status"] == "PENDING"


def test_csv_fields_are_read_as_numbers():
    """Real rows of the VicPol statements as a raw-value CSV: a field comma glued to a number hid every value from the
    number reader, so no statement page was found (10 Dec 2026). Reconcile reads the parser's CSV the same way."""
    from dps.extraction import fast_pass, financials
    from dps.rules import reconcile

    raw = (",Grants from Victorian Government,2.2,4088959547.41,3718488776.87,,,\n"
           ',Sale of goods and services,2.3.1,"1,335,671.62",1896958.64,,,')  # fmt: skip
    cells = fast_pass.csv_cells(raw)
    assert len(cells) == len(raw) and cells.count("\n") == raw.count("\n")  # offsets and lines unchanged
    assert '"1,335,671.62"' in cells  # a comma inside a quoted field stays
    assert financials._NUM.findall(raw) == ["1,335,671.62"]  # only the quoted figure was seen before
    assert {"4088959547.41", "3718488776.87", '1,335,671.62', "1896958.64"} <= set(financials._NUM.findall(cells))
    assert "4088959547.41" in reconcile._words(cells) and "4088959547.41" not in reconcile._words(raw)


def test_amendment_change_without_approved_list_is_sent_in_full():
    """Meetings 9-10 Dec 2026: DPS has no approved covenants; every change is sent as extracted (A1)."""
    change = _fact(9, fact_kind="change", category="non_financial", metric_code=None, operator=None, num_value=None,
                   clause="Section 6.12", quote="Section 6.12 of the Credit Agreement is hereby deleted.",
                   str_value=json.dumps({"op": "DELETE", "target": "Section 6.12", "old_words": None,
                                         "new_words": None, "new_text": ""}), page_no=3)  # fmt: skip
    waive = _fact(10, fact_kind="change", category="non_financial", metric_code=None, operator=None, num_value=None,
                  clause="Section 7.11", quote="the Lenders hereby waive the Event of Default under Section 7.11",
                  str_value=json.dumps({"op": "WAIVE", "target": "Section 7.11"}), as_of_date="2020-03-28")  # fmt: skip
    rows = payload.covenant_rows([change, waive], DPS_JOB, JOB)
    assert len(rows) == 2 and payload.job_notes([change, waive]) == []
    ops = {d["changes"][0]["operation"]: d for _, d in rows}
    assert set(ops) == {"DELETE", "WAIVE"}
    assert ops["DELETE"]["status"] == "EXPIRED" and ops["WAIVE"]["status"] == "SUSPENDED"
    assert ops["WAIVE"]["changes"][0]["waivedPeriod"] == "2020-03-28"
    assert ops["DELETE"]["changes"][0]["section"] == "Section 6.12" and ops["DELETE"]["changes"][0]["page"] == 3


def test_condition_precedent_and_printed_term():
    cp = _fact(11, category="non_financial", metric_code=None, operator=None, num_value=None, clause="4.01(c)",
               quote="The Administrative Agent shall have received the executed Security Agreement.",
               reasons_json=json.dumps(["CONDITION_PRECEDENT"]))  # fmt: skip
    lev = _fact(12, reasons_json=json.dumps(["TERM:Consolidated Leverage Ratio"]))
    rows = {d["dpsKey"]: (r, d) for r, d in payload.covenant_rows([cp, lev], DPS_JOB, JOB)}
    by_type = {r["conditionType"]: d for r, d in rows.values()}
    assert set(by_type) == {"PRECEDENT", "SUBSEQUENT"}
    assert by_type["SUBSEQUENT"]["term"] == "Consolidated Leverage Ratio"


def test_gates_keep_a_term_only_when_printed():
    from dps.parsing.structure import Sentence
    from dps.rules import gates

    s = Sentence(sid="P001-S001", page=1, text="The Consolidated Leverage Ratio shall not exceed 3.75 to 1.00.",
                 clause_id="7.11")  # fmt: skip
    ok = gates.apply([{"kind": "FINANCIAL", "sentence_ids": ["P001-S001"], "term": "Consolidated Leverage Ratio"}],
                     {s.sid: s}, {})[0]  # fmt: skip
    bad = gates.apply([{"kind": "FINANCIAL", "sentence_ids": ["P001-S001"], "term": "Net Debt to EBITDA"}],
                      {s.sid: s}, {})[0]  # fmt: skip
    assert "TERM:Consolidated Leverage Ratio" in ok["reasons"] and "TERM_NOT_IN_SENTENCE" in bad["reasons"]
