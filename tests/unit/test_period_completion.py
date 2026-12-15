"""A schedule row's period printed as two dates before its own figure (holdout adjudication 11 Dec 2026, general):
a label that kept one date is completed from the row's own words, never from an earlier row's, and an unclear
pre-figure slice holds the fact instead of accepting a truncated single date."""

from __future__ import annotations

from dps.parsing.structure import Sentence
from dps.rules import gates
from dps.values import numbers, periods


def _sentence(text: str) -> Sentence:
    return Sentence("P107-S010", 107, text, nums=numbers.tag_sentence("P107-S010", text, [0]))


def _tag(s: Sentence, raw: str):
    return next(n for n in s.nums if s.text[n.start : n.end].startswith(raw))


def test_two_dates_joined_by_and_complete_a_one_date_label():
    s = _sentence("January 1, 2021 and March 31, 2021 3.50 to 1.00")
    label, why = gates.complete_period("2021-01-01", _tag(s, "3.50"), {s.sid: s})
    assert (label, why) == ("2021-01-01 to 2021-03-31", None)
    assert periods.parse_label(label)[2] == "RANGE"


def test_an_earlier_rows_dates_never_bleed_into_the_next_row():
    s = _sentence("March 31, 2020 and June 30, 2020 4.25 to 1.00; July 1, 2020 4.00 to 1.00")
    label, why = gates.complete_period("2020-07-01", _tag(s, "4.00"), {s.sid: s})
    assert (label, why) == ("2020-07-01", None)  # only its own date: left as it is
    s2 = _sentence("Closing Date to June 30, 2020 4.25 to 1.00 July 1, 2020 and September 30, 2020 4.00 to 1.00")
    label, why = gates.complete_period("2020-07-01", _tag(s2, "4.00"), {s2.sid: s2})
    assert (label, why) == ("2020-07-01 to 2020-09-30", None)  # stops at the previous figure 4.25 to 1.00


def test_unclear_dates_hold_the_fact():
    s = _sentence("December 31, 2019, March 31, 2020 and June 30, 2020 4.50 to 1.00")
    assert gates.complete_period("2019-12-31", _tag(s, "4.50"), {s.sid: s}) == ("2019-12-31", "PERIOD_PARTIAL_DATES")
    s = _sentence("June 30, 2020 and September 30, 2020 4.50 to 1.00")
    assert gates.complete_period("2021-01-01", _tag(s, "4.50"), {s.sid: s})[1] == "PERIOD_PARTIAL_DATES"


def test_ranges_and_unparsed_labels_are_left_alone():
    s = _sentence("January 1, 2021 and March 31, 2021 3.50 to 1.00")
    assert gates.complete_period("2021-01-01 to 2021-03-31", _tag(s, "3.50"), {s.sid: s}) == (
        "2021-01-01 to 2021-03-31", None)  # fmt: skip
    assert gates.complete_period("Thereafter", _tag(s, "3.50"), {s.sid: s}) == ("Thereafter", None)
    assert gates.complete_period(None, _tag(s, "3.50"), {s.sid: s}) == (None, None)
