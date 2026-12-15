"""Architect point 2 (unreadable pages) and CTS point 19 (locked Office files) on the DPS side."""

import json

import pytest

from dps.cts import bridge
from dps.pipeline import preflight


def _job(unread):
    return {"state": "review_ready", "error_detail": json.dumps([f"scan:UNREAD_PAGES:{unread}"] if unread else [])}


def test_a_few_unread_pages_complete_and_are_named():
    status, lead = bridge._outcome(_job([84]), 10)
    assert status == "COMPLETED"
    assert "page 84 could not be read" in lead
    assert bridge.unread_limit(_job([84]), [{"category": "financial", "page_no": 120}], 200) is None


def test_too_many_unread_pages_end_error(monkeypatch):
    monkeypatch.delenv("DPS_MAX_UNREAD_PAGE_SHARE", raising=False)
    msg = bridge.unread_limit(_job(list(range(1, 62))), [], 200)
    assert msg and msg.startswith("Scan quality too low: 61 of 200 pages")


def test_unread_page_inside_financial_covenants_ends_error():
    facts = [{"category": "financial", "page_no": 100}, {"category": "financial", "page_no": 110}]
    msg = bridge.unread_limit(_job([107]), facts, 200)
    assert msg and "Page 107 (inside the financial covenants, pages 100-110)" in msg


def test_no_unread_pages_no_limit():
    assert bridge.unread_limit(_job([]), [], 200) is None


@pytest.mark.parametrize("ext,app", [(".docx", "Word"), (".xlsx", "Excel")])
def test_locked_office_file_has_a_clear_message(tmp_path, ext, app):
    f = tmp_path / f"locked{ext}"
    f.write_bytes(bytes.fromhex("D0CF11E0A1B11AE1") + b"\0" * 64)
    with pytest.raises(preflight.PreflightError) as e:
        preflight._check_content(f, f.read_bytes()[:2048])
    assert f"The {app} file is password-protected" in e.value.user_message


def test_whole_agreement_restatement_is_not_a_change_row():
    from dps.cts import payload

    whole = {"op": "AMEND_RESTATE", "target": "The Facility Agreement"}
    wrapper = {"fact_kind": "change", "str_value": json.dumps(whole)}
    clause = {"fact_kind": "change", "str_value": json.dumps({"op": "AMEND_RESTATE", "target": "20.6"})}
    threshold = {"fact_kind": "change", "str_value": json.dumps({"op": "THRESHOLD"}), "clause": "20.6"}
    assert payload._whole_agreement_restatement(wrapper)
    assert not payload._whole_agreement_restatement(clause)
    assert not payload._whole_agreement_restatement(threshold)


def test_final_message_groups_notes_and_never_cuts_mid_word():
    rep = "Representation/Warranty clause: shown for review, not a covenant (clause 8.3, page {})"
    msg = bridge.final_message("Extracted 26 covenants (9 flagged)", [rep.format(p) for p in range(6, 12)])
    assert msg == "Extracted 26 covenants (9 flagged); Representation/Warranty clause (x6)"
    long = bridge.final_message("Extracted 3 covenants", [f"note{i}: " + "word " * 30 for i in range(8)])
    assert len(long) <= bridge.MESSAGE_MAX and long.endswith("…") and " wor…" not in long


def test_only_covenant_redline_marks_become_rows():
    from dps.cts import payload

    assert payload.covenant_mark({"new": "the Consolidated Total Net Leverage Ratio shall not exceed 4.00 to 1.00"})
    assert not payload.covenant_mark({"new": "(d)"})
    assert not payload.covenant_mark({"new": "16+162"})
    assert not payload.covenant_mark({"new": "Term B-1 Loans is $533,500,000."})
    assert not payload.covenant_mark({"new": '"Amendment No. 3" means Amendment No. 3, dated as of December'})


def test_section_is_checked_against_the_page():
    page = (
        "15.FINANCIAL COVENANTS\n15.1Minimum Interest Coverage Ratio\n"
        "The Guarantor shall not permit the ratio of EBITDA to Interest Expense to be less than 3.00"
    )
    assert bridge.section_on_page(page, "EBITDA to Interest Expense to be less than 3.00", "15.1") == ("15.1", None)
    section, reason = bridge.section_on_page(page, "EBITDA to Interest Expense to be less than 3.00", "20.6")
    assert section == "15.1" and reason.startswith("SECTION_CORRECTED")


def test_a_limit_imposed_by_the_waiver_is_an_add():
    from dps.cts import payload

    f = {
        "id": "f1",
        "fact_kind": "change",
        "str_value": json.dumps({"op": "THRESHOLD", "target": "1.2"}),
        "quote": "without giving effect to the waiver set forth in Section 1.1, the Revolving Loans shall not exceed",
        "page_no": 1,
        "effective_from": None,
        "as_of_date": None,
    }
    assert payload._change_detail(f)["operation"] == "ADD"


def test_a_quote_starting_with_its_heading_names_its_clause():
    page = "SECTION 22 FINANCIAL COVENANTS\n15.1Minimum Interest Coverage Ratio\n15.2Consolidated Total Debt to EBITDA"
    q1 = "SECTION 22 FINANCIAL COVENANTS 15.FINANCIAL COVENANTS 15.1Minimum Interest Coverage Ratio The Original"
    q2 = "15.2Consolidated Total Debt to Consolidated EBITDA Ratio The Original Guarantor will not permit"
    assert bridge.section_on_page(page, q1, "20.6")[0] == "15.1"
    assert bridge.section_on_page(page, q2, "20.6")[0] == "15.2"
