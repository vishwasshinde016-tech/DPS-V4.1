"""R1 (V3 spec 11.1) on real sentences of the development documents: the model's expression must say what the cited
text says. Offline: the PDFs are read with PDFium, no model call. Every anchor miss holds the fact (false_passes 0)."""

from __future__ import annotations

from difflib import SequenceMatcher
from pathlib import Path

import pytest
from rapidfuzz.distance import Indel

from dps.extraction import fast_pass
from dps.parsing import structure
from dps.rules import gates
from dps.rules.reconcile import _words

SAMPLES = Path(__file__).resolve().parents[2] / "docs" / "samples"
AED = SAMPLES / "onboarding" / "ae_aed440m_term_facility.pdf"
NV5_AMENDMENT = SAMPLES / "amendment" / "nv5_amendment1_2020-05-05_ex10-1.pdf"
NV5 = SAMPLES / "onboarding" / "nv5_credit_agreement_2019-12-20_ex10-1.pdf"
_NEED_AED = pytest.mark.skipif(not AED.is_file(), reason="docs/samples/ not present")
_NEED_NV5_AMEND = pytest.mark.skipif(not NV5_AMENDMENT.is_file(), reason="docs/samples/ not present")
_NEED_BOTH = pytest.mark.skipif(
    not (AED.is_file() and NV5_AMENDMENT.is_file()),
    reason="docs/samples/ not present",
)


def _sentences(path: Path, last: int) -> dict:
    return {s.sid: s for s in structure.split_sentences(fast_pass.read(str(path), last=last))}


@pytest.fixture(scope="module")
def aed():
    by_sid = _sentences(AED, 83)
    s = by_sid["P083-S001"]  # AED 440m 23.4.5, p83
    assert "Debt Service Cover Ratio" in s.text and "is not less than 1.25:1" in s.text
    return by_sid


@pytest.fixture(scope="module")
def nv5_table():
    by_sid = _sentences(NV5_AMENDMENT, 3)
    s = by_sid["P003-S007"]  # NV5 Amendment No. 1, restated 7.11(a) table, p3
    assert "June 27, 2020 4.50 to 1.00" in s.text and "thereafter 3.50 to 1.00" in s.text
    return by_sid


def _window(by_sid: dict, sid: str) -> str:
    seq = list(by_sid)
    order = {x: k for k, x in enumerate(seq)}
    return gates._window([sid], order, seq, by_sid)


@_NEED_AED
def test_exact_expression_passes(aed):
    w = _window(aed, "P083-S001")
    conf, why = gates.r1_verify("Borrower Debt Service Cover Ratio for any Relevant Measurement Period is not less "
                                "than 1.25:1", w)  # fmt: skip
    assert (conf, why) == (1.0, [])


@_NEED_AED
def test_inverted_operator_is_held(aed):
    w = _window(aed, "P083-S001")
    _, why = gates.r1_verify("Borrower Debt Service Cover Ratio for any Relevant Measurement Period is not more "
                             "than 1.25:1", w)  # fmt: skip
    assert any(r.startswith("ANCHOR_MISMATCH:OPERATOR:<=") for r in why)
    _, why = gates.r1_verify("Debt Service Cover Ratio for any Relevant Measurement Period <= 1.25:1", w)
    assert any(r.startswith("ANCHOR_MISMATCH:OPERATOR:<=") for r in why)


@_NEED_AED
def test_strictness_is_part_of_the_operator(aed):
    _, why = gates.r1_verify("Borrower Debt Service Cover Ratio for any Relevant Measurement Period is more than "
                             "1.25:1", _window(aed, "P083-S001"))  # fmt: skip
    assert any(r.startswith("ANCHOR_MISMATCH:OPERATOR:>") for r in why)


@_NEED_BOTH
def test_ratio_forms_are_one_quantity(aed, nv5_table):
    # 1.25x == 1.25:1, 3.5x == 3.50 to 1.00, 4.5:1.00 == 4.50 to 1.00 (numbers.py parsing, Decimal equality)
    conf, why = gates.r1_verify("Borrower Debt Service Cover Ratio for any Relevant Measurement Period is not less "
                                "than 1.25x", _window(aed, "P083-S001"))  # fmt: skip
    assert why == [] and 0.88 <= conf < 1.0
    w = _window(nv5_table, "P003-S007")
    assert gates.r1_verify("July 4, 2021 and thereafter 3.5x", w)[1] == []
    four_and_a_half = "Maximum Consolidated Leverage Ratio Closing Date through June 27, 2020 4.5:1.00"
    assert gates.r1_verify(four_and_a_half, w)[1] == []


@_NEED_NV5_AMEND
def test_changed_threshold_is_held(nv5_table):
    w = _window(nv5_table, "P003-S007")
    ok = "Maximum Consolidated Leverage Ratio Closing Date through June 27, 2020 4.50 to 1.00"
    assert gates.r1_verify(ok, w) == (1.0, [])
    conf, why = gates.r1_verify(ok.replace("4.50", "4.80"), w)
    assert conf >= 0.88  # the score alone would pass it: only the anchor catches the changed figure
    assert why == ["ANCHOR_MISMATCH:NUMBER:4.80 to 1.00"]
    # a percentage is not a ratio of the same value, and a date the table does not print is not grounded
    assert "ANCHOR_MISMATCH:NUMBER:4.50%" in gates.r1_verify(ok.replace("4.50 to 1.00", "4.50%"), w)[1]
    assert "ANCHOR_MISMATCH:NUMBER:29" in gates.r1_verify(ok.replace("June 27", "June 29"), w)[1]


@_NEED_AED
def test_ocr_distortion_is_held(aed):
    w = _window(aed, "P083-S001")
    # a misread digit with otherwise faithful text: high score, held by the number anchor
    conf, why = gates.r1_verify("Borrower Debt Servlce Cover Ratio for any Relevant Measurernent Period is not less "
                                "than 1.26:1", w)  # fmt: skip
    assert conf >= 0.88 and "ANCHOR_MISMATCH:NUMBER:1.26:1" in why
    # heavy letter noise: below the R1b score
    _, why = gates.r1_verify("B0rr0wer Dbt Srvc C0vr Rt10 f0r any Rlvnt Msrmnt Prd 1s n0t lss thn 1.25:1", w)
    assert any(r.startswith("R1_LOW_MATCH:") for r in why)


@_NEED_AED
def test_gates_hold_an_item_whose_expression_misreads_the_text(aed, monkeypatch):
    item = {"kind": "FINANCIAL", "sentence_ids": ["P083-S001"]}
    good = "Borrower Debt Service Cover Ratio for any Relevant Measurement Period is not less than 1.25:1"
    ok = gates.apply([{**item, "expr": good}], aed, {})[0]
    assert ok["state"] == "GROUNDED" and "R1_EXACT" in ok["reasons"]
    bad = gates.apply([{**item, "expr": good.replace("1.25", "1.50")}], aed, {})[0]
    assert bad["state"] == "NEEDS_CONFIRMATION" and "ANCHOR_MISMATCH:NUMBER:1.50:1" in bad["reasons"]
    monkeypatch.setenv("DPS_R1_VERIFY", "false")  # the switch restores the gates as they were
    off = gates.apply([{**item, "expr": good.replace("1.25", "1.50")}], aed, {})[0]
    assert not any(r.startswith(("R1_", "ANCHOR_")) for r in off["reasons"])
    # 14 Dec 2026: the sentence's 1.25:1 is stored by no row (the expression says 1.50), so the row is still held by
    # the value-capture gate, which does not depend on the R1 switch
    assert off["state"] == "NEEDS_CONFIRMATION" and off["reasons"] == ["VALUE_NOT_CAPTURED"]


def test_negative_period_is_held():
    s = structure.Sentence(sid="P001-S001", page=1, text="The Borrower shall deliver the accounts within -30 days.")
    s.nums = __import__("dps.values.numbers", fromlist=["x"]).tag_sentence(s.sid, s.text, [0])
    tag = next(t for t in s.nums if t.kind == "DAYS")
    assert tag.value < 0
    it = gates.apply([{"kind": "REPORTING", "sentence_ids": [s.sid], "threshold_ref": tag.tag, "operator": "<="}],
                     {s.sid: s}, {tag.tag: tag})[0]  # fmt: skip
    assert it["state"] == "NEEDS_CONFIRMATION" and any(r.startswith("R4_NEGATIVE_PERIOD:") for r in it["reasons"])


@pytest.mark.skipif(not NV5.is_file(), reason="docs/samples/ not present")
def test_find_keeps_sequencematcher_because_rapidfuzz_aligns_differently():
    """reconcile._find stays on difflib: rapidfuzz's Indel alignment (an optimal LCS) is not Ratcliff-Obershelp, and
    on real NV5 pages it matches other and more words for the same quote. That would raise the in-order share
    _find reports and move the evidence box, so the swap is not a refactor (11 Dec 2026: 1,541 of 3,330 sentence
    alignments differed on NV5)."""
    pages = fast_pass.read(str(NV5), last=6)
    words = {p.number: _words(p.text) for p in pages}
    differ = 0
    for s in structure.split_sentences(pages):
        for page in (s.page, s.page + 1):
            pw, qw = words.get(page), _words(s.text)[:120]
            if not pw or not qw:
                continue
            sm = SequenceMatcher(None, pw, qw, autojunk=False)
            a = sorted(b.a + k for b in sm.get_matching_blocks() for k in range(b.size))
            b = sorted(k for o in Indel.opcodes(pw, qw) if o.tag == "equal" for k in range(o.src_start, o.src_end))
            differ += a != b
    assert differ > 0
