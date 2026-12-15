"""Printed certificate levels (holdout adjudication 11 Dec 2026, general fixes): a level is accepted only when the page
proves its operator; standard comparative wording is read; a leading sub-clause number becomes the clause."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest

from dps.extraction import certificate as c


@pytest.mark.parametrize(("words", "src", "state"), [
    (("<=", "no more than"), None, "GROUNDED"),       # the threshold's own words
    (None, "printed", "GROUNDED"),                    # a table source that reads the page
    (None, "header_words", "GROUNDED"),
    (None, "level_order", "NEEDS_CONFIRMATION"),      # only the order of the row's levels
    (None, "convention", "NEEDS_CONFIRMATION"),       # only the metric's usual direction
    (None, None, "NEEDS_CONFIRMATION"),               # the model's operator, or none: never accepted unreviewed
])  # fmt: skip
def test_only_a_proven_operator_grounds_a_level(words, src, state):
    assert c._level_state(words, src) == state


@pytest.mark.parametrize(("line", "raw", "op"), [
    ("The Leverage Ratio shall be no greater than 3.50:1", "3.50:1", "<="),
    ("Gearing not greater than 60%", "60%", "<="),
    ("Interest cover no lower than 4.0x", "4.0x", ">="),
    ("the Leverage Ratio shall not exceed 3.50:1", "3.50:1", "<="),
    ("Net worth of no less than GBP 20m", "GBP 20m", ">="),
])  # fmt: skip
def test_standard_comparative_wording(line, raw, op):
    assert c.printed_operator(line, raw)[0] == op


def _stated(line: str, raw: str):
    return SimpleNamespace(value=Decimal("3.5"), page=2, line=line, raw=raw, tag="n5")


@pytest.mark.parametrize(("line", "clause"), [
    ("1.4 (a) The Leverage Ratio is no greater than 3.50:1", "1.4(a)"),
    ("7.11(a)(ii) Leverage no greater than 3.50:1", "7.11(a)(ii)"),
    ("23.4 Leverage no greater than 3.50:1", "23.4"),
    ("The Leverage Ratio is no greater than 3.50:1", None),
    ("3.50:1 maximum leverage", None),  # a figure first is not a clause number
    ("3.50 times EBITDA at most", None),
])  # fmt: skip
def test_leading_sub_clause_becomes_the_clause(line, clause):
    raw = "3.50 times" if line.startswith("3.50 times") else "3.50:1"
    lv = c._printed_level(_stated(line, raw), "<=", "OPERATOR_FROM_WORDS:no greater than", None, "NET_LEVERAGE",
                          "2025-03-31", "Leverage", None, "text")  # fmt: skip
    assert lv["clause"] == clause and lv["kind"] == "PRINTED_LEVEL"


def test_a_printed_level_is_never_accepted_on_its_own():
    """Review evidence (REVIEW_ONLY) is always confirmed by a person; operator proof is kept as a reason."""
    line = "The Leverage Ratio is no greater than 3.50:1"
    proven = c._printed_level(_stated(line, "3.50:1"), "<=", "OPERATOR_FROM_WORDS:no greater than", None,
                              "NET_LEVERAGE", None, "Leverage", None, "text", "GROUNDED")  # fmt: skip
    unproven = c._printed_level(_stated(line, "3.50:1"), "<=", "OPERATOR_FROM_MODEL", None, None, None, "Leverage",
                                None, "text", "NEEDS_CONFIRMATION")  # fmt: skip
    assert proven["state"] == unproven["state"] == "NEEDS_CONFIRMATION"
    assert "OPERATOR_PROVEN" in proven["reasons"] and "OPERATOR_UNPROVEN" in unproven["reasons"]
    assert "REVIEW_ONLY" in proven["reasons"]


def test_enclosing_section_heading_is_tracked_across_lines_and_pages():
    pages = {
        1: "Compliance Certificate\nWe refer to the facility agreement.\nSchedule 2\nFinancial covenants",
        2: "1.4 (a) The Leverage Ratio is no greater than 3.50:1\nPart B\n2.1 Interest cover no lower than 4.0x",
        3: "as set out in Schedule 5 to the agreement\n3.2 Gearing not greater than 60%",
    }
    assert c.enclosing_section(pages, 2, "1.4 (a) The Leverage Ratio is no greater than 3.50:1") == "Schedule 2"
    assert c.enclosing_section(pages, 2, "2.1 Interest cover no lower than 4.0x") == "Part B"
    assert c.enclosing_section(pages, 3, "3.2 Gearing not greater than 60%") == "Part B"  # a mid-line reference
    assert c.enclosing_section({1: "Leverage no greater than 3.50:1"}, 1, "Leverage no greater than 3.50:1") is None


@pytest.mark.parametrize(("line", "section", "clause"), [
    ("1.4 (a) The Leverage Ratio is no greater than 3.50:1", "Schedule 2", "Schedule 2 1.4(a)"),
    ("The Leverage Ratio is no greater than 3.50:1", "Schedule 2", "Schedule 2"),
    ("1.4 (a) The Leverage Ratio is no greater than 3.50:1", None, "1.4(a)"),
])  # fmt: skip
def test_clause_is_section_plus_sub_clause(line, section, clause):
    lv = c._printed_level(_stated(line, "3.50:1"), "<=", "OPERATOR_FROM_WORDS:no greater than", None, "NET_LEVERAGE",
                          None, "Leverage", None, "text", "GROUNDED", section)  # fmt: skip
    assert lv["clause"] == clause
