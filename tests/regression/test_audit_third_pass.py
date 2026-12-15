"""Third-pass audit (13 Dec 2026) fixes T-01 .. T-16: each test is the failing case the audit found."""

from __future__ import annotations

import json
from types import SimpleNamespace as NS

import pytest

from dps.cts import payload
from dps.extraction import amendments, extractor, fast_pass
from dps.parsing import structure
from dps.pipeline import run_agreement, run_document
from dps.rules import gates
from dps.values import numbers, periods


# T-01: a letter with two changes where only one uses a known wording; the other was lost with no flag
def test_partial_amendment_is_counted_and_flagged() -> None:
    txt = (
        '1. Section 6.02 of the Loan Agreement is amended to read as follows: "The Closing Date is 31 December 2027." '
        '2. The reference to "3.50:1" in Clause 22.2 of the Loan Agreement shall be read as a reference to "4.00:1". '
        "This Amendment is effective on 1 March 2026."
    )
    pages = [NS(number=1, text=txt, notes=[])]
    ops = amendments.detect(pages)
    _pages, candidates = amendments.change_sentence_pages(pages)
    assert candidates == 2 and len(ops) < candidates  # the worker marks this AMENDMENT_OPS_PARTIAL


@pytest.mark.parametrize(
    "wording",
    [
        'The reference to "3.50:1" in Clause 22.2 shall be read as a reference to "4.00:1".',
        'Section 7.11(a) of the Credit Agreement is hereby modified by changing "3.75" to "4.25".',
        'The period of "thirty (30) days" in Section 8.01(b) shall be extended to "sixty (60) days".',
        "Schedule 3 is supplemented by adding the following paragraph 4.",
        'The definition of "Margin" in Clause 1.1 is changed to 2.25 per cent. per annum.',
        "Article VI of the Loan Agreement is revised to read as follows:",
    ],
)
def test_change_wordings_reach_the_fallback_gate(wording: str) -> None:
    assert amendments.HAS_AMEND_WORDING.search(wording)


# T-02: U13 saved seven EBITDA values for one entity and date unflagged (one of them "150", a % share); U12 saved
# GBP 375.7m printed in thousands as 375698 with no unit
def _fig(metric, value, currency="GBP", scale="THOUSANDS", entity="Vital Energi Midco Limited"):
    return {"kind": "figure", "metric": metric, "valueExact": value, "asOfDate": "2025-06-30", "currency": currency,
            "scale": scale, "needsCheck": False, "checkReasons": [],
            "summary": json.dumps({"entity": entity})}  # fmt: skip


def test_conflicting_certificate_figures_are_held() -> None:
    rows = payload._guard_figures(
        [_fig("EBITDA", "6310000"), _fig("EBITDA", "17659000"), _fig("EBITDA", "150", None, None)]
    )
    assert all(r["needsCheck"] and "CERT_VALUE_CONFLICT" in r["checkReasons"] for r in rows)
    assert "CERT_UNIT_UNVERIFIED" in rows[2]["checkReasons"]


def test_large_figure_without_unit_is_held_and_clean_one_is_not() -> None:
    rows = payload._guard_figures(
        [_fig("GUARANTOR_ASSET_COVER", "375698", None, None, "Angel"), _fig("SENIOR_INTEREST_COVER", "3.6", None, None)]
    )
    assert rows[0]["needsCheck"] and "CERT_UNIT_UNVERIFIED" in rows[0]["checkReasons"]
    assert not rows[1]["needsCheck"]


# T-04: the lane threads lost the job's usage ledger (Python threads do not inherit contextvars)
def test_usage_ledger_reaches_the_text_lane(tmp_path, monkeypatch) -> None:
    page = fast_pass.Page(1, "The Borrower shall pay.", 23, False, "DIGITAL", "TEXT_OK")
    monkeypatch.setattr(fast_pass, "read", lambda *_a, **_k: [page])

    def fake_text_lane(pdf, out, *_a):
        extractor.current_usage_ledger().record({"prompt_tokens": 10, "completion_tokens": 2})
        from pathlib import Path

        Path(out).mkdir(parents=True, exist_ok=True)
        (Path(out) / "items.json").write_text("[]", encoding="utf-8")
        (Path(out) / "run_summary.json").write_text(json.dumps({"complete": True}), encoding="utf-8")

    monkeypatch.setattr(run_agreement, "main", fake_text_lane)
    token, ledger = extractor.begin_job_usage()
    try:
        run_document._main(str(tmp_path / "a.docx"), str(tmp_path / "out"), None, False)
    finally:
        extractor.end_job_usage(token)
    assert ledger.snapshot()["calls"] == 1 and ledger.snapshot()["prompt_tokens"] == 10


def test_bridge_usage_live_counter_wins_and_summaries_only_without_it(tmp_path) -> None:
    """Final review: a live counter of 0 (every pack served from the pack cache) is the truth; the lane summaries,
    which also list cached packs, are read only for a folder with no live counter."""
    from dps.cts import bridge

    (tmp_path / "text").mkdir()
    (tmp_path / "text" / "run_summary.json").write_text(
        json.dumps({"pack_calls": {"p1": {}, "p2": {}}, "usage_packs": {"prompt_tokens": 500}}), encoding="utf-8"
    )
    u = bridge._collect_job_usage(str(tmp_path))
    assert u["calls"] == 2 and u["prompt_tokens"] == 500
    (tmp_path / "azure_usage.json").write_text(json.dumps({"calls": 0}), encoding="utf-8")
    u = bridge._collect_job_usage(str(tmp_path))
    assert u["calls"] == 0 and u["prompt_tokens"] == 0 and u["estimated_cost_usd"] == 0.0


# T-06: U15 4.3.1(d) "the Loan to Cost will not exceed per cent." (blank in the FOI copy) had no row at all
@pytest.mark.parametrize(
    ("text", "blank"),
    [
        ("(d) the Loan to Cost will not exceed per cent.; and", True),
        ("Loan to Value shall not exceed [ ] per cent", True),
        ("LTV shall not exceed 45 per cent", False),
    ],
)
def test_blank_limit_detected(text: str, blank: bool) -> None:
    assert bool(run_agreement._BLANK_LIMIT.search(text)) is blank


# T-08: a duty the model wrote as the lender's is held; notice, language and CP wordings are procedural
def _fact(**kw):
    base = {"state": "grounded", "reasons_json": json.dumps(["RECONCILED"]), "category": "non_financial",
            "num_value": None, "str_value": "Borrower keeps books", "quote": "q", "fact_kind": "obligation",
            "page_no": 3}  # fmt: skip
    return {**base, **kw}


def test_lender_led_summary_is_held() -> None:
    job = {"state": "approvable", "stage": "reconciled", "error_detail": "[]"}
    needs, why = payload.check(_fact(str_value="Lender provides proof of process agent appointment"), job)
    assert needs and "SUBJECT_NOT_OBLIGOR" in why


@pytest.mark.parametrize(
    "quote",
    [
        "All notices shall be delivered to the address set out in Schedule 1",
        "Any notice must be given in the English language",
        "The Borrower may not deliver a Utilisation Request unless the conditions precedent are satisfied",
    ],
)
def test_procedural_boilerplate_wordings(quote: str) -> None:
    assert payload._PROCEDURAL_BOILERPLATE.search(quote)


# T-09 garbled section ids
@pytest.mark.parametrize(
    ("target", "garbled"),
    [
        ("Section Ill.A Schedule 2", True),
        ("Section III.8.8 of Schedule 2", True),
        ("Section LB. I of Schedule 2", True),
        ("Section l.B.1 of Schedule 2", True),
        ("Section 1II.A", True),
        ("Sectlon 5.01", True),
        ("Section III.B.8 of Schedule 2", False),
        ("Section II.A.8", False),
        ("Article VI, Section 6.02", False),
        ("paragraph 2 of Section IV.A.2 of Schedule 2", False),
    ],
)
def test_garbled_section_ids(target: str, garbled: bool) -> None:
    assert amendments.has_garbled_section_id(target) is garbled


# T-10 currency words and capital-only ISO codes
@pytest.mark.parametrize(
    ("raw", "iso"),
    [
        ("Bangladesh Taka 1,000", "BDT"),
        ("Tk 1,000", "BDT"),
        ("Kshs 1,000", "KES"),
        ("Rupees Sri Lanka 1,000", "LKR"),
        ("Sri Lanka Rupees 500 Million", "LKR"),
        ("the Borrower shall try to pay 5,000", None),
        ("sek 100", None),
        ("SEK 100", "SEK"),
    ],
)
def test_currency_words(raw: str, iso: str | None) -> None:
    assert numbers.currency_of(raw) == iso


# T-11 redaction / placeholder pattern
@pytest.mark.parametrize(
    ("text", "hit"),
    [
        ("LTV shall not exceed [Insert]%", True),
        ("LTV shall not exceed XX%", True),
        ("Leverage shall not exceed {•}", True),
        ("Maintain the Loan to Value covenant; the limit is missing from the supplied OCR.", True),
        ("The Borrower shall cure any missing payment within 5 days", False),
        ("an incomplete Utilisation Request shall be rejected", False),
    ],
)
def test_redaction_pattern(text: str, hit: bool) -> None:
    assert bool(payload._REDACTED_PAT.search(text)) is hit


# T-12: a printed year-end wins over the April-March default
def test_fiscal_label_with_printed_year_end() -> None:
    start, end, kind = periods.parse_label("FY2025 (ending 31 December 2025)")
    assert (str(start), str(end), kind) == ("2025-01-01", "2025-12-31", "RANGE")


# T-14 / T-15
def test_ratio_suffix_shares_one_merge_family() -> None:
    assert payload._metric_family("CAPITAL_ADEQUACY") == payload._metric_family("CAPITAL_ADEQUACY_RATIO")


@pytest.mark.parametrize(
    ("summary", "value", "mismatch"),
    [
        ("single shareholder/director loans < 30 percent", "10", True),
        ("Standalone Net Debt <= Rs. 700,00,00,000", "7000000000", False),
        ("equity capital >= $5 million", "5000000", False),
        ("Consolidated Net Debt to Equity ratio <= 1.75:1", "1.75", False),
        ("Leverage below the limit", "3.5", False),
    ],
)
def test_summary_value_mismatch(summary: str, value: str, mismatch: bool) -> None:
    assert payload._summary_disagrees(summary, value) is mismatch


# residuals closed after the fix report (13 Dec 2026)
def _n_first(heading: str) -> dict:
    txt = (
        heading + "\n6.12 Leverage Ratio. The Company shall not permit the Leverage Ratio to exceed 3.00 to 1.00 as at "
        "the last day of any Fiscal Quarter."
    )
    sents = structure.split_sentences([fast_pass.Page(40, txt, len(txt), False, "DIGITAL", "TEXT_OK")])
    return structure.n_first_sections(sents, structure.build_map(sents))


@pytest.mark.parametrize(
    ("heading", "reps"),
    [
        ("ARTICLE V REPRESENTATIONS AND WARRANTIES; COVENANTS", False),
        ("ARTICLE V REPRESENTATIONS, WARRANTIES, AND COVENANTS", False),
        ("ARTICLE V REPRESENTATIONS AND WARRANTIES", True),
        ("ARTICLE V REPRESENTATIONS AND WARRANTIES;", True),
    ],
)
def test_heading_cut_at_semicolon_is_read_whole(heading: str, reps: bool) -> None:
    assert ("REPS" in _n_first(heading).values()) is reps


@pytest.mark.parametrize(
    ("raw", "iso"),
    [("a Php 5,000 limit", "PHP"), ("Usd 2,000", "USD"), ("Inr. 500", "INR"), ("Try 5,000 lira", None),
     ("Rub 50", None), ("Section 5 of Php", None)],
)  # fmt: skip
def test_title_case_code_before_a_figure(raw: str, iso: str | None) -> None:
    assert numbers.currency_of(raw) == iso


@pytest.mark.parametrize(
    ("label", "doc", "assumed"),
    [
        ("fiscal 2025", "", True),
        ("financial year 2024", "the financial year ends on 31 March", True),
        ("fiscal year 2025", "its fiscal year ends on December 31", False),
        ("FY2025 (ending 31 December 2025)", "", False),
        ("FY25", "", True),
        ("year ended 31 December 2024", "", False),
    ],
)
def test_fiscal_year_guess_is_flagged(label: str, doc: str, assumed: bool) -> None:
    assert periods.fiscal_year_assumed(label, doc) is assumed


def test_comparison_against_a_defined_term_is_held() -> None:
    rows = [
        {"operator": ">", "threshold": None, "state": "GROUNDED", "reasons": []},  # NV5 8.01 "Threshold Amount"
        {"operator": "=", "threshold": None, "state": "GROUNDED", "reasons": []},  # repay all at maturity
        {"operator": "<=", "threshold": "3.5", "state": "GROUNDED", "reasons": []},
        {"operator": "<=", "threshold": None, "period_label": "FY2025", "state": "GROUNDED", "reasons": []},
    ]
    gates._hold_unbound_comparisons(rows)
    assert [r["state"] for r in rows] == ["NEEDS_CONFIRMATION", "GROUNDED", "GROUNDED", "GROUNDED"]
    assert rows[0]["reasons"] == ["THRESHOLD_BY_REFERENCE"]


@pytest.mark.parametrize(
    ("quote", "procedural"),
    [
        ("18.2 Communications in writing Any communication or notice to be made under the Guarantee Documents", True),
        ("18.5 English language 18.5.1 Any communication or notice given must be in English.", True),
        ("18.3 Addresses 18.3.1 The address or email of UK Export Finance", True),
        ("26.2.4 If the Lender wishes to change its address for service to a different address", True),
        ("6.03 Notices. Promptly notify the Administrative Agent of the occurrence of any Default", False),
        ("The Borrower shall comply with the language of Clause 5", False),
    ],
)
def test_procedural_clause_headings(quote: str, procedural: bool) -> None:
    assert bool(payload._PROCEDURAL_BOILERPLATE.search(quote)) is procedural


def _sent(sid: str, text: str):
    return NS(sid=sid, text=text, nums=numbers.tag_sentence(sid, text, [0]))


@pytest.mark.parametrize(
    ("text", "held"),
    [
        ("Each requested Loan must be at least £100,000 unless otherwise agreed in writing.", True),
        ("The Borrower fails to pay, within three Business Days after the same becomes due, any interest.", True),
        ("The Borrower shall deliver its audited accounts within 120 days after the end of each financial year.", True),
        ("Permit representatives of the Administrative Agent to visit and inspect any of its properties.", False),
        (
            "Concurrently with the statements referred to in Sections 6.01(a) and (b), a Compliance Certificate.",
            False,
        ),
    ],
)
def test_figure_in_cited_sentence_but_not_stored_is_held(text: str, held: bool) -> None:
    s = _sent("P001-S001", text)
    rows = [{"sentence_ids": [s.sid], "threshold": None, "value_tag": None, "state": "GROUNDED", "reasons": []}]
    gates._hold_uncaptured_values(rows, {s.sid: s})
    assert (rows[0]["state"] == "NEEDS_CONFIRMATION") is held


def test_figure_bound_by_a_sibling_row_does_not_hold_the_other_row() -> None:
    s = _sent("P001-S001", "Each requested Loan must be at least £100,000 and the Borrower shall keep books.")
    rows = [
        {"sentence_ids": [s.sid], "threshold": "100000", "value_tag": "AMOUNT:£100,000", "state": "GROUNDED",
         "reasons": []},
        {"sentence_ids": [s.sid], "threshold": None, "value_tag": None, "state": "GROUNDED", "reasons": []},
    ]  # fmt: skip
    gates._hold_uncaptured_values(rows, {s.sid: s})
    assert [r["state"] for r in rows] == ["GROUNDED", "GROUNDED"]
