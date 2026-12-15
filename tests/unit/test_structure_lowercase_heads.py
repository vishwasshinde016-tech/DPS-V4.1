"""Clause headings whose text starts in lower case ("9.1 you shall ...") and a top-level number without a dot followed
by an all-caps title ("9 UNDERTAKINGS You undertake ...").

UK standard-terms facility letters (CP-1001, Metro Bank) write every undertaking this way. Before the fix none of
clauses 9 to 15 was recognised: all of them were filed under 8.3 (Representations and Warranties) and the payload
dropped 56 undertakings, Events of Default and cost duties as "Representation/Warranty clause, not a covenant"."""

from __future__ import annotations

from pathlib import Path

import pytest

from dps.parsing import structure
from dps.parsing.structure import Sentence, build_map

CP1001 = (
    Path(__file__).resolve().parents[3]
    / "storage"
    / "uk_metro_bank_commercial_loan_terms_11a4d8db-fc1d-4e29-b73c-837c2c9c4bb2.pdf"
)


def _map(texts: list[str]) -> list[str]:
    sents = [Sentence(f"P001-S{i:03d}", 1, t) for i, t in enumerate(texts, 1)]
    build_map(sents)
    return [s.clause_id for s in sents]


def test_lowercase_subclauses_after_bare_top_level_heading():
    ids = _map([
        "8.3 The Additional Representations and Warranties in the Special Terms shall also be deemed to be made.",
        "9 UNDERTAKINGS You undertake that so long as you owe any amounts under this Loan Agreement:",
        "9.1 you shall use the Loan only for the Purpose described in the Key Terms;",
        "9.2 you shall comply with this Loan Agreement;",
        "9.3 you shall transact all of your business banking through your account held with the Lender;",
        "9.40 per cent of the Loan is the step-down amount;",
        "10 EVENTS OF DEFAULT The Loan will become due and payable immediately on demand if:",
        "10.1 you fail to pay any amount under the Finance Documents when due; or",
    ])
    assert ids == ["8.3", "9", "9.1", "9.2", "9.3", "9.3", "10", "10.1"]


def test_lowercase_number_out_of_sequence_is_not_a_heading():
    """Amounts, ratios and back-references inside a clause stay in that clause."""
    ids = _map([
        "4.2 You shall repay the Loan by instalments.",
        "2.5 times the interest payable is the minimum cover;",
        "4.3 You may prepay the Loan.",
        "12 months after the Drawdown Date the margin steps down.",
        "7 DAYS notice is required for any prepayment.",
    ])
    assert ids == ["4.2", "4.2", "4.3", "4.3", "4.3"]


def test_uppercase_headings_unchanged():
    ids = _map([
        "1. DEFINITIONS In this Agreement:",
        "1.1 Definitions apply.",
        "2. THE FACILITY The Lender makes available a term loan.",
    ])
    assert ids == ["1.", "1.1", "2."] or ids == ["1", "1.1", "2"]


@pytest.mark.skipif(not CP1001.is_file(), reason="CP-1001 PDF not in storage/")
def test_cp1001_undertakings_are_their_own_clauses():
    from dps.extraction import fast_pass

    pages = fast_pass.read(str(CP1001))
    body, _ = structure.body_pages(str(CP1001), pages)
    sents = structure.split_sentences(body)
    dm = build_map(sents)
    for c in ("9", "9.1", "9.4", "9.9", "9.12", "9.17", "10", "10.1", "11", "14"):
        assert c in dm.clauses, f"clause {c} missing; found {sorted(dm.clauses)[:80]}"
    use = next(s for s in sents if "use the Loan only for the Purpose" in s.text)
    assert use.clause_id == "9.1"
