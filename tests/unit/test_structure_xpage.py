"""V3 8.1/8.2 on real documents: running headers and footers out of the reading flow, sentences stitched over page
breaks with one PageSpan per page, and audited boilerplate pruning held back by the financial safety latch."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from dps.extraction import fast_pass
from dps.parsing import structure
from dps.pipeline import planner

SAMPLES = Path(__file__).resolve().parents[2] / "docs" / "samples"
NV5 = SAMPLES / "onboarding" / "nv5_credit_agreement_2019-12-20_ex10-1.pdf"
AED = SAMPLES / "onboarding" / "ae_aed440m_term_facility.pdf"
WB = SAMPLES / "onboarding" / "lk_wb_loan_9085_covid.pdf"
_NEED_NV5 = pytest.mark.skipif(not NV5.is_file(), reason="docs/samples/ not present")
_NEED_WB = pytest.mark.skipif(not WB.is_file(), reason="docs/samples/ not present")
_NEED_AED = pytest.mark.skipif(not AED.is_file(), reason="docs/samples/ not present")


def _read(pdf: Path, stitch: bool = True):
    pages = fast_pass.read(str(pdf))
    body, removed = structure.body_pages(str(pdf), pages) if stitch else (pages, {})
    return pages, body, removed, structure.split_sentences(body, stitch=stitch)


@pytest.fixture(scope="module")
def nv5():
    return _read(NV5)


@_NEED_NV5
def test_nv5_6_12_sentence_stitched_over_page_break(nv5):
    """NV5 6.12 is one sentence printed on p98, a page holding only its page number (p99), and p100; its (ii) 90%
    revenue cover is printed on p100. Before V3 it was cut at the page break."""
    _, _, _, sents = nv5
    s = next(x for x in sents if x.sid == "P098-S013")
    assert s.pages == [98, 100] and s.page == 98
    at = s.text.index("(ii) 90% of the revenue")
    assert s.page_at(at) == 100 and s.page_at(0) == 98
    assert "(i) 90% of the total assets" in s.text
    assert structure.inline_subclause("6.12", [s.sid], {s.sid: s}, "90%", "revenue", (s.sid, at + 5))[2] == 100


@_NEED_NV5
def test_nv5_unstitched_keeps_today_behaviour():
    _, _, _, sents = _read(NV5, stitch=False)
    assert all(len(s.spans) == 1 for s in sents)
    assert not any(s.sid == "P098-S013" and "(ii) 90% of the revenue" in s.text for s in sents)


@_NEED_NV5
def test_nv5_floating_page_numbers_removed(nv5):
    """NV5 is printed from HTML: the page number sits right under the last body line (p61 "44" at 13% of the page
    height), so the old flow read "after giving effect thereto and 44 to any concurrent prepayments"."""
    pages, _, removed, sents = nv5
    assert pages[60].text.rstrip().endswith("44")
    assert removed[61] == ["44"]
    assert not any("thereto and 44 to" in s.text for s in sents)
    assert any("thereto and to any concurrent prepayments" in s.text for s in sents)
    assert not any(s.text.strip().isdigit() and len(s.text.strip()) <= 3 for s in sents)


@_NEED_WB
def test_wb_running_header_removed():
    """World Bank loan 9085: "- 2 -" ... printed at the top of every page."""
    pages, _, removed, sents = _read(WB)
    assert len(removed) >= 10 and all(structure._norm_line(x) == "- # -" for v in removed.values() for x in v)
    assert not any(s.text.startswith("- ") and s.text.endswith(" -") and len(s.text) < 8 for s in sents)
    assert any("- 2 -" in p.text for p in pages)  # the source pages are unchanged (kept for evidence)


def test_header_footer_rules():
    names = ["alpha", "beta", "gamma", "delta", "eps", "zeta", "eta", "theta", "iota"]
    edges = {n: {"top": ["ACME Facility Agreement", f"{names[n - 1]} body"], "bottom": [f"Page {n} of 9"]}
             for n in range(1, 10)}  # fmt: skip
    edges[2]["top"].append("Strictly Confidential")
    pages = [fast_pass.Page(n, "x\nBody", 6, False, "DIGITAL", "TEXT_OK") for n in range(1, 10)]
    hf = structure.header_footer(edges, pages)
    assert hf[1]["top"] == ["ACME Facility Agreement"] and hf[1]["bottom"] == ["Page 1 of 9"]
    assert "Strictly Confidential" in hf[2]["top"]
    assert "gamma body" not in hf[3]["top"]


def _page(n: int, text: str):
    return fast_pass.Page(n, text, len(text), False, "DIGITAL", "TEXT_OK")


def test_trap_t3_cross_page_proviso():
    """Layer 6 trap T3: the cap ends page 64 and its proviso opens page 65; both bounds stay in one sentence."""
    pages = [
        _page(64, "7.11 Financial Covenants.\n(a) Consolidated Leverage Ratio. Permit the Consolidated Leverage Ratio"
                  " as of the end of any fiscal quarter to exceed 3.50:1.00"),
        _page(65, "; provided, however, that during any Acquisition Holiday Period such ratio may increase to "
                  "4.25:1.00.\n7.12 Use of Proceeds. The Borrower shall use the proceeds as stated."),
    ]  # fmt: skip
    sents = structure.split_sentences(pages, stitch=True)
    s = next(x for x in sents if "3.50:1.00" in x.text)
    assert "4.25:1.00" in s.text and s.pages == [64, 65]
    assert {n.raw for n in s.nums} >= {"3.50:1.00", "4.25:1.00"} and all(n.sentence_id == s.sid for n in s.nums)
    assert s.text[s.nums[-1].start : s.nums[-1].end] == s.nums[-1].raw
    assert any(x.text.startswith("7.12 Use of Proceeds") and x.pages == [65] for x in sents)
    off = structure.split_sentences(pages, stitch=False)
    assert not any("3.50:1.00" in x.text and "4.25:1.00" in x.text for x in off)


@pytest.mark.parametrize(
    ("prev", "first", "joined"),
    [
        ("the Borrower shall not permit the ratio to exceed", "3.75:1.00 as of the last day", True),
        ("Indebtedness not exceeding", "$5,000,000 in the aggregate at any time", True),
        ("the aggregate of (a) the amount (excluding", "any Excluded Taxes) of any payment", True),
        ("the aggregate of (a) the amount (excluding", "Excluded Taxes) of any payment", False),  # spec: no capital
        ("the Borrower shall maintain the ratio.", "the next item continues", False),
        ("the Borrower shall maintain the ratio", "7.12 Use of Proceeds. The Borrower shall", False),
        ("the Borrower shall maintain the ratio", "(b) Minimum Fixed Charge Coverage Ratio", False),
        ("the Borrower shall maintain the ratio", "Section 7.12 applies", False),
        ("the Borrower shall deliver", "provided that no Default exists", True),
        ("the Borrower shall deliver", "The Agent may", False),
    ],
)
def test_continuation_rule(prev, first, joined):
    assert structure.continues(prev, first) is joined


@_NEED_NV5
def test_flags_off_is_todays_behaviour(monkeypatch, nv5):
    monkeypatch.setenv("DPS_XPAGE_STITCH", "false")
    monkeypatch.setenv("DPS_PRUNE_BOILERPLATE", "false")
    pages = fast_pass.read(str(NV5))
    body, removed = structure.body_pages(str(NV5), pages)
    assert removed == {} and [p.text for p in body] == [p.text for p in pages]
    sents = structure.split_sentences(body)
    assert all(len(s.spans) == 1 for s in sents)
    dm = structure.build_map(sents)
    assert structure.prune_regions(sents, dm, structure.ledger_candidates(sents), body) == ({}, {})


@pytest.fixture(scope="module")
def nv5_mapped(nv5):
    _, body, _, sents = nv5
    dm = structure.build_map(sents)
    return body, sents, dm, structure.ledger_candidates(sents)


@_NEED_NV5
def test_nv5_boilerplate_pruned_and_g1_conserved(nv5_mapped):
    body, sents, dm, ledger = nv5_mapped
    pruned, kept = structure.prune_regions(sents, dm, ledger, body)
    reasons = set(pruned.values())
    want = {"BOILERPLATE:11.12 Severability", "BOILERPLATE:11.15 Jury Trial", "BOILERPLATE:11.10 Counterparts"}
    assert want <= reasons
    assert kept["6.03"] == "COVENANT_LEAD_IN"  # "Notices" in Article VI is a reporting covenant, never boilerplate
    assert not any(sid.startswith(("P096", "P097")) for sid in pruned)  # Article VI text on pp96-97 is not touched
    packs, g1 = planner.plan(sents, dm, [c for c in ledger if c["sid"] not in pruned], pruned)
    packed = {x for p in packs for x in p.sids}
    exec_skipped = {s.sid for s in sents if s.region == "EXECUTION"} - packed
    assert not packed & set(pruned) and not exec_skipped & set(pruned)
    assert len(packed) + len(exec_skipped) + len(pruned) == len(sents)
    assert g1["pass"] and g1["pruned_audited"] == len(pruned)


@_NEED_NV5
def test_latch_keeps_boilerplate_with_financial_word(nv5_mapped):
    """The same real Severability section (NV5 11.12) is kept whole once one of its sentences names Indebtedness."""
    body, sents, dm, ledger = nv5_mapped
    sid = next(s.sid for s in sents if s.clause_id == "11.12" and s.page > 100)
    marked = [replace(s, text=s.text + " This applies to any Indebtedness.") if s.sid == sid else s for s in sents]
    pruned, kept = structure.prune_regions(marked, dm, ledger, body)
    assert kept["11.12"] == "LATCH:Indebtedness"
    assert not any(s.clause_id == "11.12" and s.sid in pruned for s in marked)
    assert any(r == "BOILERPLATE:11.15 Jury Trial" for r in pruned.values())


@_NEED_AED
def test_aed_notices_heading_on_own_line():
    """AED prints its article heading "NOTICES" on its own line before 34.1: the whole of clause 34 is pruned."""
    pages = fast_pass.read(str(AED))
    body, _ = structure.body_pages(str(AED), pages)
    sents = structure.split_sentences(body)
    dm = structure.build_map(sents)
    pruned, _ = structure.prune_regions(sents, dm, structure.ledger_candidates(sents), body)
    in34 = [s.sid for s in sents if s.clause_id.startswith("34.")]
    assert in34 and all(pruned.get(x) == "BOILERPLATE:34 NOTICES" for x in in34)
    assert not any(s.clause_id.startswith(("21.", "22.")) and s.sid in pruned for s in sents)  # covenants kept


@_NEED_NV5
def test_n_first_hint_on_representations(nv5_mapped):
    _, sents, dm, ledger = nv5_mapped
    kinds = structure.n_first_sections(sents, dm)
    assert kinds.get("5.01") == "REPS" and kinds.get("1.01") == "DEFINITIONS" and "7.11" not in kinds
    packs, _ = planner.plan(sents, dm, ledger)
    by_sid = {s.sid: s for s in sents}
    rep = next(p for p in packs if "5.01" in p.clauses)
    text = planner.render_pack(rep, by_sid)
    assert text.startswith("⟦hint⟧ Mostly ") and "representations and warranties" in text.splitlines()[0]
    cov = next(p for p in packs if "7.11" in p.clauses)
    assert bool(cov.hint) == any(c in kinds for c in cov.clauses)


def test_bare_article_number_opens_the_next_article_only_before_a_caps_title():
    """AED p84: "24." then "EVENTS OF DEFAULT Each of ..." opens article 24; a numbered list item does not."""
    from dps.parsing.structure import Sentence, build_map

    s = [Sentence("P083-S010", 83, "23.5.3 The Borrower may only cure a breach up to three times."),
         Sentence("P084-S001", 84, "24."),
         Sentence("P084-S002", 84, "EVENTS OF DEFAULT Each event in this Clause 24 is an Event of Default."),
         Sentence("P084-S003", 84, "24.1 Non-payment An Obligor does not pay on the due date."),
         Sentence("P084-S004", 84, "2."),
         Sentence("P084-S005", 84, "the Borrower shall pay the fees.")]  # fmt: skip
    build_map(s)
    assert [x.clause_id for x in s] == ["23.5.3", "24", "24", "24.1", "24.1", "24.1"]
