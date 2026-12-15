"""Regression tests for the DPS bug file (CTS APP/DPS-BUGS-AND-GAPS.md, 13 Dec 2026)."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

from dps.cts import payload

JOB = {"job_id": "job-1", "cp_id": "CP-1001", "doc_id": "doc-1"}
DPS_JOB = {"id": "dps-1", "state": "approvable", "stage": "reconciled", "error_detail": "[]"}


def _fact(i, value, frm, to, op="<=", clause="7.11(a)"):
    return {
        "id": f"f{i}", "item_key": f"k{i}", "fact_kind": "obligation", "category": "financial",
        "metric_code": "TOTAL_DEBT_TO_EBITDA", "operator": op, "num_value": Decimal(value), "clause": clause,
        "quote": f"Consolidated Leverage Ratio shall not exceed {value} to 1.00", "str_value": None,
        "effective_from": frm, "effective_to": to, "frequency": "quarterly",
        "reasons_json": '["TERM:Consolidated Leverage Ratio"]', "state": "grounded", "currency": None,
        "page_no": 107, "bbox": None, "as_of_date": None,
    }  # fmt: skip


def _row(facts, today):
    rows = payload.covenant_rows(facts, DPS_JOB, JOB, today)
    assert len(rows) == 1
    return rows[0]


# point 2: a step-down sends the limit in force today, that limit's own end date, and flags the next limit
def test_step_down_future_limit_has_end_date_and_flag():
    facts = [_fact(0, "4.00", date(2026, 1, 1), date(2027, 3, 31)), _fact(1, "3.50", date(2027, 4, 1), None)]
    row, detail = _row(facts, date(2026, 12, 13))
    assert row["conditionExpression"].endswith("<= 4")
    assert row["endDate"] == "2027-03-31"
    assert detail["needsCheck"] is True
    assert "STEP_DOWN_NEXT: <= 3.5 from 2027-04-01" in detail["checkReasons"]


def test_step_down_all_in_past_sends_last_limit_without_flag():
    facts = [
        _fact(0, "4.25", date(2019, 12, 20), date(2020, 6, 30)),
        _fact(1, "4.00", date(2020, 7, 1), date(2020, 12, 31)),
        _fact(2, "3.75", date(2021, 1, 1), date(2021, 6, 30)),
        _fact(3, "3.50", date(2021, 7, 1), None),
    ]
    row, detail = _row(facts, date(2026, 12, 13))
    assert row["conditionExpression"].endswith("<= 3.5")
    assert row["startDate"] == "2021-07-01" and row["endDate"] is None
    assert not any(r.startswith("STEP_DOWN_NEXT") for r in detail["checkReasons"])


def test_single_limit_unchanged():
    row, detail = _row([_fact(0, "1.20", None, None, op=">=")], date(2026, 12, 13))
    assert row["conditionExpression"].endswith(">= 1.2")
    assert not any(r.startswith("STEP_DOWN_NEXT") for r in detail["checkReasons"])
    assert json.loads(row["snapshotJson"])["source"] == "DPS"


# point 7: figures go to CTS in batches of at most 50, like covenants, and the limit cannot be raised above 50
def test_figures_split_in_batches_of_50():
    from dps.cts import bridge

    values = [{"key": f"v{i}", "metric": "REVENUE", "valueExact": str(i), "needsCheck": False} for i in range(90)]
    entry = {"items": [], "evidence": [], "values": values, "notes": [], "dps_job": DPS_JOB, "empty": None,
             "workflow": "monitoring"}  # fmt: skip
    _, _, outbox = bridge._results({"cp_id": "CP-1001"}, entry)
    staging = [o for o in outbox if o["endpoint_kind"] == "STAGING_VALUES"]
    assert [len(o["payload_json"]["items"]) for o in staging] == [50, 40]
    assert [o["batch_index"] for o in staging] == [0, 1]


def test_batch_setting_cannot_exceed_50(monkeypatch):
    import importlib

    from dps.cts import bridge

    monkeypatch.setenv("DPS_CTS_BATCH", "200")
    try:
        assert importlib.reload(bridge).BATCH == 50
    finally:
        monkeypatch.delenv("DPS_CTS_BATCH")
        importlib.reload(bridge)


# point 6: the file fingerprint comes from the job row first, and a missing fingerprint is reported, never skipped
def _cts(tmp_path, job_cols="", upload=True):
    from sqlalchemy import create_engine, text

    eng = create_engine(f"sqlite:///{tmp_path / 'cts.db'}", future=True)
    with eng.begin() as c:
        c.execute(text(f"CREATE TABLE cov_document_job (job_id TEXT, doc_id TEXT{job_cols})"))
        if upload:
            c.execute(text("CREATE TABLE cov_document_upload (id TEXT, sha256 TEXT)"))
    return eng


def test_sha_read_from_job_row(tmp_path):
    from sqlalchemy import text

    from dps.cts import bridge

    eng = _cts(tmp_path, ", doc_sha256 TEXT", upload=False)
    with eng.begin() as c:
        c.execute(text("INSERT INTO cov_document_job VALUES ('j1', 'd1', :s)"), {"s": "a" * 64})
    assert bridge._sha_of(eng, {"job_id": "j1", "doc_id": "d1"}) == ("a" * 64, "")
    assert bridge.fingerprint_source(eng) == "cov_document_job.doc_sha256"


def test_sha_falls_back_to_upload_table(tmp_path):
    from sqlalchemy import text

    from dps.cts import bridge

    eng = _cts(tmp_path)
    with eng.begin() as c:
        c.execute(text("INSERT INTO cov_document_upload VALUES ('d1', :s)"), {"s": "b" * 64})
    assert bridge._sha_of(eng, {"job_id": "j1", "doc_id": "d1"})[0] == "b" * 64


def test_sha_missing_is_reported_with_reason(tmp_path):
    from dps.cts import bridge

    eng = _cts(tmp_path, upload=False)  # one-table grant, no doc_sha256 column
    sha, why = bridge._sha_of(eng, {"job_id": "j1", "doc_id": "d1"})
    assert sha is None and "doc_sha256" in why
    assert bridge.fingerprint_source(eng) is None


def test_sha_check_required_by_default(monkeypatch):
    from dps.cts import bridge

    monkeypatch.delenv("DPS_REQUIRE_SHA_CHECK", raising=False)
    assert bridge._require_sha() is True
    monkeypatch.setenv("DPS_REQUIRE_SHA_CHECK", "0")
    assert bridge._require_sha() is False


def test_unverified_results_are_flagged():
    from dps.cts import bridge

    items = [{"snapshotJson": json.dumps({"source": "DPS", "needsCheck": False})}]
    evidence = [{"needsCheck": False, "checkReasons": []}]
    values = [{"needsCheck": False}]
    bridge._mark_unverified(items, evidence, values)
    assert json.loads(items[0]["snapshotJson"])["needsCheck"] is True
    assert evidence[0]["checkReasons"][0] == "FILE_NOT_VERIFIED" and values[0]["needsCheck"] is True


# point 3: every row is checked against CTS's rules before the first batch is sent (no partial result)
def test_precheck_accepts_real_rows_and_empty_dates():
    rows = payload.covenant_rows([_fact(0, "3.50", None, None)], DPS_JOB, JOB, date(2026, 12, 13))
    items = [r for r, _ in rows]
    assert payload.precheck_items(items) == []


def test_precheck_finds_bad_rows():
    bad = [{"frequency": "FORTNIGHTLY", "snapshotJson": "x" * 4001, "conditionType": "OTHER",
            "startDate": "13/12/2026"}]  # fmt: skip
    problems = payload.precheck_items(bad)
    assert any("frequency" in p for p in problems) and any("snapshotJson" in p for p in problems)
    assert any("conditionType" in p for p in problems) and any("startDate" in p for p in problems)


# point 4: renew with the refresh token; the password is sent only when there is no usable refresh token
def test_refresh_used_before_password(monkeypatch):
    from datetime import UTC, datetime, timedelta

    from dps.cts.client import CtsApi, CtsError

    api = CtsApi("http://cts.test", user="dps-service", password="pw")
    calls = []

    def fake(path, payload):
        calls.append(path)
        if path.endswith("/refresh") and payload["refreshToken"] == "bad":
            raise CtsError(401, "POST", path, "refused")
        api.token = "access"

    monkeypatch.setattr(api, "_token_call", fake)
    assert api._refresh() is False and calls == []  # no refresh token yet: log in
    api.refresh_token = "good"
    api.refresh_expires = datetime.now(UTC).replace(tzinfo=None) + timedelta(days=7)
    assert api._refresh() is True and calls == ["/api/v1/auth/refresh"]
    api.refresh_token = "bad"
    assert api._refresh() is False and api.refresh_token is None  # refused: next renewal logs in with the password


# point 9: the evidence must hold the covenant's value; numbers match as printed, never inside another number
def test_value_pattern_matches_printed_forms_only():
    from dps.cts import bridge

    p = bridge._value_pattern("3.5")
    assert p.search("no greater than 3.50 to 1.00") and p.search("3.5x") and not p.search("3.55 to 1.00")
    z = bridge._value_pattern("0")
    assert not z.search("0.25 to 1.00") and z.search("greater than 0")
    big = bridge._value_pattern("125000000")
    assert big.search("$125,000,000") and not big.search("1,125,000,000")


def test_evidence_piece_with_value_goes_first():
    from dps.cts import bridge

    d = {"category": "financial", "conditionExpression": "TOTAL_DEBT_TO_EBITDA <= 3.75", "term": "Leverage Ratio",
         "evidence": [{"page": 37, "quote": "Pension Plan means any employee plan"},
                      {"page": 37, "quote": "Consolidated Leverage Ratio no greater than 3.75 to 1.00"}]}  # fmt: skip
    items = [{"snapshotJson": json.dumps({"needsCheck": False})}]
    bridge._locate_evidence(items, [d], __import__("pathlib").Path("x.docx"))
    assert "3.75" in d["evidence"][0]["quote"]
    assert json.loads(items[0]["snapshotJson"])["needsCheck"] is False


def test_evidence_without_value_is_flagged():
    from dps.cts import bridge

    d = {"category": "financial", "conditionExpression": "DSCR >= 1.2", "term": "DSCR", "checkReasons": [],
         "evidence": [{"page": 3, "quote": "Section 7.11 Financial Covenants"}]}  # fmt: skip
    items = [{"snapshotJson": json.dumps({"needsCheck": False})}]
    bridge._locate_evidence(items, [d], __import__("pathlib").Path("x.docx"))
    assert "EVIDENCE_LOCATION_UNVERIFIED" in d["checkReasons"]
    assert json.loads(items[0]["snapshotJson"])["needsCheck"] is True


# point 8: an amendment sends what the document states: printed old values, clean new values, every waived section,
# no restated-but-unchanged clauses, and the redline marks as change rows
def _change(i, op, quote, clause="6.10(a)", **js):
    return {**_fact(i, "1", None, None, clause=clause), "fact_kind": "change", "category": "non_financial",
            "metric_code": None, "operator": None, "num_value": None, "quote": quote,
            "str_value": json.dumps({"op": op, **js}), "as_of_date": date(2023, 9, 30)}  # fmt: skip


def test_waiver_lists_every_section_and_has_no_new_text():
    f = _change(0, "WAIVE", "waives any Event of Default under Section 6.10(a) or 6.10(b) of the Credit Agreement "
                "as of September 30, 2023", new_text="or 6.10(b) of the Credit Agreement as of September 30, 2023")
    d = payload._change_detail(f)
    assert d["operation"] == "WAIVE" and d["new"] is None and d["old"] is None
    assert d["sections"] == ["6.10(a)", "6.10(b)"] and d["waivedPeriod"] == "2023-09-30"


def test_printed_old_value_is_taken_never_guessed():
    f = _change(1, "REPLACE_WORDS", "Section 7.11 is amended by replacing '3.50' with '4.00'", clause="7.11")
    d = payload._change_detail(f)
    assert (d["old"], d["new"]) == ("3.50", "4.00")
    g = _change(2, "REPLACE_WORDS", "Section 7.11 is amended to read as follows", clause="7.11", new_words="4.00")
    assert payload._change_detail(g)["old"] is None  # not printed: left empty


def test_amendment_drops_restated_unchanged_clauses():
    restated = [_fact(i, "2.5", None, None, clause=f"8.{i}") for i in range(5)]
    change = {**_fact(9, "3.00", None, None, clause="15.2"), "fact_kind": "change",
              "str_value": json.dumps({"op": "THRESHOLD"})}  # fmt: skip
    dps_job = {**DPS_JOB, "workflow": "amendment"}
    rows = payload.covenant_rows(restated + [change], dps_job, JOB, date(2026, 12, 13))
    assert len(rows) == 1 and rows[0][1]["changes"]


def test_redline_marks_become_change_rows():
    from dps.parsing import redline

    marks = [{"page": 47, "kind": "deleted", "text": "4.00", "quote": "ratio 4.00 3.75", "box": [10, 100, 30, 110]},
             {"page": 47, "kind": "inserted", "text": "3.75", "quote": "ratio 4.00 3.75", "box": [32, 100, 50, 110]},
             {"page": 50, "kind": "inserted", "text": "new definition", "quote": "x", "box": [1, 1, 2, 2]}]  # fmt: skip
    changes = redline.pair_changes(marks)
    assert [(c["old"], c["new"]) for c in changes] == [("4.00", "3.75"), (None, "new definition")]
    rows = payload.redline_rows(changes, DPS_JOB, JOB)
    ops = [d["changes"][0]["operation"] for _, d in rows]
    assert sorted(ops) == ["ADD", "UPDATE"] and all(d["needsCheck"] for _, d in rows)
    assert payload.precheck_items([r for r, _ in rows]) == []
