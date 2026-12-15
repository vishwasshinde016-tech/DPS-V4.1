"""dpsKey (V3 spec 11.3, decision D2): SHA-256(cp_id|category|metric|op|thresh|freq|anchor)[:32]. The same covenant
gets the same key whatever the model's title, summary or phrasing; a different threshold, bound, frequency, metric or
anchor is a different covenant. Offline: no database, no model."""

from __future__ import annotations

import re

import pytest

from dps.cts import payload

BASE = ("CP-1001", "financial", "NET_LEVERAGE", "<=", "3.75", "QUARTERLY", "7.11")
JOB = {"job_id": "job-1", "cp_id": "CP-1001", "doc_id": "doc-1"}
DPS_JOB = {"id": "dps-1", "state": "approvable", "stage": "reconciled", "error_detail": "[]"}


def _fact(i: int, **kw) -> dict:
    f = {"id": f"f{i}", "fact_kind": "obligation", "category": "financial", "metric_code": "NET_LEVERAGE",
         "operator": "<=", "num_value": 3.75, "reasons_json": "[]", "clause": "7.11(a)",
         "quote": "The Net Leverage Ratio shall not exceed 3.75:1.00", "str_value": None, "item_key": f"k{i}",
         "effective_from": None, "effective_to": None, "currency": None, "frequency": "quarterly",
         "state": "grounded", "page_no": 12, "bbox": None, "as_of_date": None}  # fmt: skip
    return {**f, **kw}


def _keys(facts: list[dict]) -> list[str]:
    return [d["dpsKey"] for _, d in payload.covenant_rows(facts, DPS_JOB, JOB)]


def test_key_is_32_lowercase_hex():
    assert re.fullmatch(r"[0-9a-f]{32}", payload.compute_dps_key(*BASE))


@pytest.mark.parametrize(
    "same",
    [
        ("cp-1001 ", "Financial", "net leverage", "le", 3.75, "Quarterly", "7.11"),  # spelling and case
        ("CP-1001", "financial", "NET_LEVERAGE", "not exceed", "3.750", "quarterly", " 7.11 "),
        ("CP-1001", "financial", "NET_LEVERAGE", "≤", "3.75:1.00", "QUARTERLY", "7.11"),  # 3.75:1.00 == 3.75
        ("CP-1001", "financial", "NET_LEVERAGE", "<=", "3.75x", "QUARTERLY", "7.11"),
    ],
)
def test_same_covenant_same_key(same):
    assert payload.compute_dps_key(*same) == payload.compute_dps_key(*BASE)


@pytest.mark.parametrize(
    "position, other",
    [
        (4, "4.00"),  # threshold
        (3, ">="),  # operator polarity
        (3, "<"),  # strictness
        (5, "ANNUAL"),  # frequency
        (2, "TOTAL_DEBT_TO_EBITDA"),  # metric
        (6, "7.12"),  # anchor
        (1, "non_financial"),  # category
        (0, "CP-1002"),  # counterparty
    ],
)
def test_any_identity_part_changes_the_key(position, other):
    parts = list(BASE)
    parts[position] = other
    assert payload.compute_dps_key(*parts) != payload.compute_dps_key(*BASE)


def test_title_summary_and_phrasing_do_not_change_the_key():
    a = _fact(1, str_value="Borrower must keep net leverage at or below 3.75x",
              reasons_json='["TERM:Consolidated Net Leverage Ratio"]')  # fmt: skip
    b = _fact(1, str_value="Net Leverage Ratio shall not exceed 3.75 to 1.00 as of quarter end", item_key="other")
    assert _keys([a]) == _keys([b])
    # an obligation without a metric: the summary is the model's prose and is not part of the key
    duty = _fact(2, category="non_financial", metric_code=None, operator=None, num_value=None, clause="6.01(a)",
                 quote="Deliver to the Administrative Agent within ninety (90) days after the end of each fiscal year",
                 frequency="annually")  # fmt: skip
    assert _keys([{**duty, "str_value": "Annual audited accounts within 90 days"}]) == _keys(
        [{**duty, "str_value": "Provide yearly financial statements no later than 90 days after FY end"}]
    )


def test_payload_key_comes_from_the_document_not_the_model():
    """Owner decision 13 Dec 2026 (zero duplicates): section + metric family + bound direction for a financial
    covenant. A changed threshold (an amendment), frequency or a different code of the same family keeps the key;
    another bound or another section is another covenant."""
    base = _keys([_fact(1)])
    assert _keys([_fact(1, num_value=4.0)]) == base  # threshold changed by an amendment: same covenant
    assert _keys([_fact(1, frequency="annually")]) == base  # frequency read differently: same covenant
    assert _keys([_fact(1, metric_code="TOTAL_DEBT_TO_EBITDA")]) == base  # same family (leverage)
    assert _keys([_fact(1, operator=">=")]) != base  # bound: a minimum is another covenant
    assert _keys([_fact(1, clause="7.12")]) != base  # section
    assert _keys([_fact(1, metric_code="DSCR")]) != base  # another family


def test_step_down_rows_stay_one_covenant_and_two_quotes_two_covenants():
    rows = [_fact(i, num_value=v, effective_from=f, effective_to=t)
            for i, (v, f, t) in enumerate([(4.25, "2020-01-01", "2020-06-30"), (4.0, "2020-07-01", "2020-09-30"),
                                           (3.75, "2020-10-01", None)])]  # fmt: skip
    keys = _keys(rows)
    assert len(keys) == 1  # one schedule, one key: the step-down rows are one covenant
    assert keys == _keys(list(reversed(rows)))  # independent of fact order and of today's row
    a = _fact(1, category="non_financial", metric_code=None, operator=None, num_value=None, clause="6.02",
              quote="Deliver the compliance certificate")  # fmt: skip
    b = {**a, "id": "f2", "quote": "Maintain insurance with reputable insurers"}
    assert len(set(_keys([a, b]))) == 2  # one section, two anchor sentences: two covenants, no duplicate key


def test_duplicate_key_in_one_request_is_refused(monkeypatch):
    monkeypatch.setattr(payload, "_group_key", lambda *a: "0" * 32)
    with pytest.raises(AssertionError, match="duplicate dpsKey"):
        payload.covenant_rows([_fact(1), _fact(2, metric_code="DSCR", operator=">=")], DPS_JOB, JOB)


def test_check_requires_approvable_job_and_clean_fact():
    assert payload.check({"state": "grounded"}, {"state": "approvable"}) == (False, [])
    needs, why = payload.check({"state": "needs_confirmation"}, {"state": "approvable"})
    assert needs is True and "FACT_NEEDS_CONFIRMATION" in why
    needs_job, why_job = payload.check(
        {"state": "grounded"},
        {"state": "held", "error_detail": '["QUOTE_NOT_IN_PARSE"]'},
    )
    assert needs_job is True and "JOB_HELD" in why_job and "QUOTE_NOT_IN_PARSE" in why_job


def test_direction_anchor_pipe_escaping_and_change_op():
    assert payload._direction(">=") == "min"
    assert payload._direction("<=") == "max"
    assert payload._direction("=") == "="
    assert payload._direction("") == ""
    assert payload._anchor({"id": "f1", "clause": "", "quote": "(no quote)", "item_key": "ik1"}) == "item:ik1"
    assert payload._anchor({"id": "f1", "clause": "7.01", "quote": ""}) == "7.01"
    assert payload._anchor({"id": "f2", "clause": "7.01", "quote": "Maintain insurance."}).startswith("7.01|")
    # Pipe inside category/metric/etc. is normalized to '/' before anchor
    k_pipe = payload.compute_dps_key("CP|1", "cat|a", "M|1", "<=", "3.5", "QUARTERLY", "7.01")
    k_slash = payload.compute_dps_key("CP/1", "cat/a", "M/1", "<=", "3.5", "QUARTERLY", "7.01")
    assert k_pipe == k_slash
    assert payload.change_op({"str_value": '{"op": "waive"}'}) == "WAIVE"
    assert (
        payload.change_op({"str_value": "bad-json", "metric_code": "DSCR", "operator": ">=", "num_value": 1.2})
        == "THRESHOLD"
    )
    assert payload.change_op({"str_value": None, "metric_code": None, "operator": None, "num_value": None}) is None
    assert payload.change_op({"str_value": None, "metric_code": "DSCR", "operator": ">=", "num_value": None}) is None
    # Boundary on _covenant_key: financial missing num_value is not financial; non-ASCII preserves ensure_ascii=False
    k, is_fin = payload._covenant_key(_fact(3, category="financial", metric_code="DSCR", operator=">=", num_value=None))
    assert k.startswith("text:") and is_fin is False
    k_u, _ = payload._covenant_key(
        _fact(4, category="non_financial", metric_code=None, operator=None, num_value=None, quote="Versicherung über")
    )
    assert "ü" in k_u
