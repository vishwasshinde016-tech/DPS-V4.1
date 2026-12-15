"""payload.check: every branch that decides whether a row reaches CTS clean (needsCheck=false). These tests are also
run by the mutation gate (tests/mutation/run_mutation_gate.py), so each condition is pinned by a failing case."""

from __future__ import annotations

import json

from dps.cts import payload

SCOPED = json.dumps(["CRITICAL_EVIDENCE_UNRESOLVED:3"])  # a scoped job gap: clean reconciled rows stay clean


def _job(state="review_ready", detail=SCOPED, stage="reconcile_blocked"):
    return {"state": state, "stage": stage, "error_detail": detail}


def _fact(**kw):
    base = {"state": "grounded", "reasons_json": json.dumps(["RECONCILED"]), "category": "non_financial",
            "fact_kind": "obligation", "num_value": None, "str_value": "Borrower keeps proper books", "quote": "q",
            "page_no": 3}  # fmt: skip
    return {**base, **kw}


def test_reconciled_fact_in_scoped_review_job_is_clean():
    assert payload.check(_fact(), _job()) == (False, [])


def test_det_fast_fact_counts_as_reconciled():
    assert payload.check(_fact(reasons_json=json.dumps(["TIER:DET_FAST"])), _job()) == (False, [])


def test_fact_without_reason_fields_counts_as_reconciled_once_reconciling_is_over():
    f = {k: v for k, v in _fact().items() if k != "reasons_json"}
    assert payload.check(f, _job()) == (False, [])
    needs, why = payload.check(f, _job(stage="reconciling"))
    assert needs and "FACT_NOT_RECONCILED" in why


def test_unreconciled_fact_is_held():
    needs, why = payload.check(_fact(reasons_json=json.dumps(["KIND:AFFIRMATIVE"])), _job())
    assert needs and "FACT_NOT_RECONCILED" in why


def test_only_a_review_ready_job_can_release_clean_rows():
    needs, why = payload.check(_fact(), _job(state="incomplete"))
    assert needs and "JOB_INCOMPLETE" in why


def test_unscoped_blocker_holds_every_row():
    needs, why = payload.check(_fact(), _job(detail=json.dumps(["LANE_ERROR:text"])))
    assert needs and "JOB_REVIEW_READY" in why


def test_approvable_job_clean_fact_is_clean():
    assert payload.check(_fact(), _job(state="approvable", detail="[]", stage="reconciled")) == (False, [])


def test_representation_by_kind_or_reason_is_held():
    job = _job(state="approvable", detail="[]", stage="reconciled")
    for f in (
        _fact(fact_kind="representation"),
        _fact(reasons_json=json.dumps(["RECONCILED", "REPRESENTATION"])),
        _fact(reasons_json=json.dumps(["RECONCILED", "REPRESENTATION_SECTION"])),
    ):
        needs, why = payload.check(f, job)
        assert needs and why.count("REPRESENTATION_SECTION") == 1


def test_always_check_reason_is_carried_once():
    job = _job(state="approvable", detail="[]", stage="reconciled")
    needs, why = payload.check(_fact(reasons_json=json.dumps(["RECONCILED", "SECTION_ID_UNVERIFIED"])), job)
    assert needs and why == ["SECTION_ID_UNVERIFIED"]


def test_procedural_by_summary_quote_or_condition_precedent():
    job = _job(state="approvable", detail="[]", stage="reconciled")
    for f in (
        _fact(str_value="Condition precedent to drawdown"),
        _fact(quote="18.5 English language 18.5.1 Any notice must be in English."),
        _fact(reasons_json=json.dumps(["RECONCILED", "CONDITION_PRECEDENT"])),
    ):
        needs, why = payload.check(f, job)
        assert needs and why == ["NON_COVENANT_PROCEDURAL"]


def test_condition_precedent_with_a_figure_or_financial_is_not_procedural():
    job = _job(state="approvable", detail="[]", stage="reconciled")
    rs = json.dumps(["RECONCILED", "CONDITION_PRECEDENT"])
    assert "NON_COVENANT_PROCEDURAL" not in payload.check(_fact(reasons_json=rs, num_value=5), job)[1]
    assert "NON_COVENANT_PROCEDURAL" not in payload.check(_fact(reasons_json=rs, category="financial"), job)[1]


def test_held_fact_state_is_reported():
    needs, why = payload.check(_fact(state="needs_confirmation"), _job(state="approvable", detail="[]"))
    assert needs and why == ["FACT_NEEDS_CONFIRMATION"]


def test_financial_obligation_without_value_is_value_not_stated():
    job = _job(state="approvable", detail="[]", stage="reconciled")
    needs, why = payload.check(_fact(category="financial", str_value="Leverage within the limit"), job)
    assert needs and why == ["VALUE_NOT_STATED"]
