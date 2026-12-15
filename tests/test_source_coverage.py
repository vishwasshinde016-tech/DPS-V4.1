"""Copied from DPS-V4 tests/test_source_coverage.py (15 Dec 2026). Left out: the tests of V4 parts not ported
to this copy (the /source-coverage API endpoint, scripts/replay_source_coverage.py, V4 statement roles and
staged-total reasons)."""
"""Source checks use independent page text. No model calls or network."""

import json
from types import SimpleNamespace

import pytest

from dps.service.source_coverage import assess, inventory


def scan(flow, text, quotes=()):
    page = SimpleNamespace(number=3, text=text)
    rows = [{"id": str(i), "quote": quote, "page_no": page_no} for i, (page_no, quote) in enumerate(quotes)]
    return inventory(flow, [page], rows)


def test_repayment_link_cannot_be_replaced_by_schedule():
    text = "The principal amount of the Loan shall be repaid in accordance with Schedule 3 to this Agreement."
    assert scan("onboarding", text, [(3, "Schedule 3"), (4, text)])["gaps"][0]["quote"] == text
    assert not scan("onboarding", text, [(3, text)])["gaps"]


def test_distinct_suspension_legs_do_not_disappear_under_acceleration():
    title = "The Additional Events of Suspension consist of the following:"
    a = "(a) The PIE legislation has been suspended."
    b = "(b) The Kwenda Program has been amended."
    report = scan("onboarding", " ".join([title, a, b]), [(3, title + " " + a), (3, "Events of acceleration")])
    assert [g["quote"] for g in report["gaps"]] == [b]


@pytest.mark.parametrize(
    "flow,source,wrong",
    [
        ("onboarding", "The guarantor shall not borrow.", "The guarantor shall borrow."),
        ("amendment", "Section 6 is deleted.", "Section 7 is deleted."),
        ("certificate", "The borrower is in breach.", "The borrower is in compliance."),
        ("financials", "Revenue 1,750", "Revenue 1,751"),
        ("financials", "Operating profit (123)", "Operating profit 123"),
        ("certificate", "DSCR ratio > 1.0", "DSCR ratio < 1.0"),
        ("onboarding", "La société remettra ses comptes.", "Annual accounts"),
        ("onboarding", "El prestatario entregará los estados financieros.", "Reports"),
    ],
)
def test_wrong_source_never_clears(flow, source, wrong):
    assert scan(flow, source, [(3, wrong)])["gaps"]
    assert scan(flow, source, [(3, source)])["matched"] == 1


def test_latest_cell_and_column_are_both_required():
    text = "A1\tNotes\nB1\t2020\nC1\t2021\nA2\tTotal equity\nB2\t100\nC2\t100"
    result = scan("financials", text, [(3, "B2\t100")])
    assert result["candidates"] == 1
    assert result["gaps"][0]["quote"] == "C2\t100"
    assert not scan("financials", text, [(3, "C2\t100")])["gaps"]


def test_confirmed_ocr_reused_and_unread_reported(tmp_path):
    pages = [
        SimpleNamespace(number=i, kind="SCANNED", text="Debt 20", notes=n)
        for i, n in enumerate([["OCR:rot0:conf0.99"], []], 1)
    ]
    result = assess("financials", "unused", tmp_path, [], None, pages=pages)
    assert [r["page"] for r in result["gaps"] if r["reason"] == "UNVERIFIED_PAGE"] == [2]
    assert json.loads((tmp_path / "source-coverage.json").read_text("utf8")) == result


def test_review_hints_are_literal_and_separate():
    from dps.service.source_coverage import review_hints

    gap = {"quote": "The Borrower shall deliver within 30 days subject to Schedule 3."}
    assert review_hints(gap) == {
        "partiesMentioned": ["Borrower"],
        "timeLimits": ["30 days"],
        "qualifiers": ["subject to"],
        "crossReferences": ["Schedule 3"],
    }
    assert review_hints({"kind": "cell", "quote": "C2\t-100"})["cell"] == {"address": "C2", "raw": "-100"}
    assert review_hints({"reason": "UNVERIFIED_PAGE"}) == {}


def test_shared_table_quote_does_not_clear_a_missing_or_wrong_period():
    text = "April 4, 2021through July 3, 2021 4.00 to 1.00\nJuly 4, 2021 and thereafter 3.50 to 1.00"
    page = SimpleNamespace(number=3, text=text)
    fact = dict(
        id="a", page_no=3, quote=text, num_value=4, unit="RATIO", effective_from="2021-04-04", effective_to="2021-07-03"
    )
    report = inventory("amendment", [page], [fact])
    assert report["matched"] == 1 and report["gaps"][0]["quote"].startswith("July 4")
    for bad in [dict(num_value=3.5), dict(effective_to="2021-07-04"), dict(unit="PERCENT")]:
        assert inventory("amendment", [page], [fact | bad])["matched"] == 0


def test_repayment_final_instalment_separate():
    text = "Installment Share\nBeginning March 15, 2029 through March 15, 2041\n3.85%\nOn September 15, 2041 3.75%"
    page = SimpleNamespace(number=12, text=text)
    fact = dict(
        id="b",
        page_no=12,
        quote=text,
        num_value=3.75,
        unit="PERCENT",
        metric_code="REPAYMENT_INSTALMENT",
        effective_from="2041-09-15",
        effective_to="2041-09-15",
    )
    report = inventory("onboarding", [page], [fact])
    assert report["matched"] == 1 and len(report["gaps"]) == 1
    assert report["gaps"][0]["quote"].endswith("3.85%")


def test_reference_hint_retains_subclauses():
    from dps.service.source_coverage import review_hints

    assert review_hints({"quote": "See Section 7.11(a)(iii)."})["crossReferences"] == ["Section 7.11(a)(iii)"]


def test_partial_quote_for_navigation_never_closes_exception():
    clause = "The Borrower will deliver the annual accounts"
    result = scan("onboarding", clause + " unless the Agent waives delivery.", [(3, clause)])
    assert result["matched"] == 0 and result["gaps"][0]["partialFactIds"] == ["0"]


def test_repeated_duty_does_not_use_the_same_evidence_twice():
    text = "The Company shall maintain insurance."
    report = scan("onboarding", text + " " + text, [(3, text)])
    assert report["matched"] == 1
    assert report["gaps"][0]["reason"] == "REPEATED_SOURCE_REQUIRES_REVIEW"


def test_missing_intermediate_page_is_explicit():
    report = inventory("certificate", [SimpleNamespace(number=i, text="") for i in (1, 3)], [])
    assert report["gaps"] == [{"page": 3, "previousPage": 1, "reason": "PAGE_SEQUENCE_UNVERIFIED"}]


def test_redline_exposes_skipped_pages_without_treating_them_as_verified(tmp_path):
    from dps.cts.bridge import Fail, _source_coverage

    job = {"result_uri": str(tmp_path), "error_detail": json.dumps(["PREFLIGHT_BULK_DEFERRED:2 pages not read"])}
    with pytest.raises(Fail, match="Missing redline preflight"):
        _source_coverage(job)
    pre = {"inspected": [1], "hits": [{"page": 1, "quote": "delete struck text"}], "pages_not_inspected": [2, 3]}
    (tmp_path / "preflight.json").write_text(json.dumps(pre), encoding="utf8")
    result = _source_coverage(job)
    assert result["scope"] == "PREFLIGHT_ONLY" and result["matched"] == result["candidates"] == 0
    assert [g["page"] for g in result["gaps"]] == [1, 2, 3]
    assert result["gaps"][0]["quote"] == "delete struck text"


def test_reporting_proposal_requires_explicit_party_and_duty():
    from dps.service.source_coverage import reporting_proposals

    texts = [
        "La empresa presentará sus cuentas anuales.",
        "L’emprunteur devra fournir les rapports chaque mois.",
        "La société ne remettra pas ses comptes.",
        "Le dossier contient les rapports.",
        "La société remettra ses comptes si le montant dépasse 200 euros.",
        "El prestatario entregará",
    ]
    proposals = reporting_proposals([SimpleNamespace(number=i, text=t) for i, t in enumerate(texts, 1)])
    assert [it["quote"] for it in proposals] == texts[:2]
    assert all(it["state"] == "NEEDS_CONFIRMATION" and "frequency" not in it for it in proposals)


def test_certificate_component_rows_are_independent_of_total():
    rows = [
        "Free Reserves (Retained Earnings) 824.63",
        "Capital work-in-progress 694.79",
        "Bank balances 15.00",
        "Unbilled revenue 31.48",
    ]
    report = scan("certificate", "\n".join(rows), [(3, "Total (A) 1326.85")])
    assert [g["quote"] for g in report["gaps"]] == rows


def test_open_source_coverage_is_job_level_not_every_row():
    """CP-1001: 44 unmatched source sentences flagged all 73 rows. The gap list stays on the job; a reconciled row is
    clean, an unresolved one is still flagged, and a hard blocker still flags everything."""
    from dps.cts import payload

    job = {"state": "review_ready", "error_detail": '["SOURCE_COVERAGE_OPEN:44", "text:COUNT_CHECK_GAPS:P008-S004"]'}
    assert payload.check({"state": "grounded"}, job) == (False, [])
    assert payload.check({"state": "unresolved"}, job)[0] is True
    hard = {"state": "review_ready", "error_detail": '["SOURCE_COVERAGE_OPEN:44", "text:FAILED_OR_TRUNCATED_PACKS:p1"]'}
    assert payload.check({"state": "grounded"}, hard)[0] is True
