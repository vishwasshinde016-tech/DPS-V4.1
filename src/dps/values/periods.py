"""Effective periods for step-down / step-up thresholds (D15, D69, acceptance case 1).

The model copies each threshold's period label exactly as printed ("31 December 2016", "on a Quarter Date in
2017", "Thereafter"); this module turns labels into dates deterministically, per (clause, metric) schedule:
  - a full date            -> effective_from = effective_to = that test date
  - a year ("in 2017")     -> 1 Jan .. 31 Dec of that year
  - "from X to Y"          -> X .. Y
  - "thereafter"           -> the day after the latest end in the same schedule .. open
A label that cannot be dated is flagged PERIOD_UNPARSED (NEEDS_CONFIRMATION), never guessed.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

_MONTHS = {
    m: i
    for i, m in enumerate(
        [
            "january",
            "february",
            "march",
            "april",
            "may",
            "june",
            "july",
            "august",
            "september",
            "october",
            "november",
            "december",
        ],
        start=1,
    )
}
_MON = {k[:3]: v for k, v in _MONTHS.items()}
# a date may touch the next word in the text layer ("April 4, 2021through July 3, 2021", NV5 Amendment No. 1 7.11(a);
# "throughJune 30"), so the year ends at its last digit, not at a word boundary, and a month may follow a lower-case
# letter when the month starts with a capital
_ML = r"(?:(?<![A-Za-z])|(?<=[a-z])(?=[A-Z]))"
_D_MON_Y = re.compile(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?[\s-]+([A-Za-z]{3,9})\.?,?[\s-]*(\d{4})(?!\d)")
_MON_D_Y = re.compile(_ML + r"([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,\s*|\s+)(\d{4})(?!\d)")
_NUMERIC = re.compile(r"(?<!\d)(\d{1,2})([/.-])(\d{1,2})\2(\d{2}|\d{4})(?!\d)")
_ISO_DATE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
# review 9 Dec 2026: "12/31/2020", "Q4 2021", "H2 2021", "FY 2021" were stored as the whole year. A label with a
# numeric date this module cannot read, or a quarter, half or fiscal-year token, is UNPARSED, never the year
_NOT_A_YEAR = re.compile(
    r"(?<!\d)\d{1,4}[/.-]\d{1,2}[/.-]\d{1,4}(?!\d)|\b[Qq][1-4]\b|\b[Hh][12]\b|\bFY\s?'?\d{2,4}(?:-\d{2,4})?\b"
)
_YEAR = re.compile(r"\b(19|20)\d{2}\b")
# a month name next to a day-like token ("March ⟦31⟧", "[30] June"): a dated label, whether or not it can be read
_M = (
    r"(?:january|february|march|april|may|june|july|august|september|october|november|december"
    r"|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\.?"
)
_MONTH_WORD = re.compile(rf"\b{_M}\W{{0,3}}[\d⟦\[]|[\d⟧\]]\W{{0,3}}{_M}\b", re.I)
# "X through <date>" / "<date> until X": a range with one side named by a defined term ("Closing Date"), not a date
# the range word may touch a date on either side ("2021through", "2022to", "throughJune"): a lower-case word may be
# followed by a capital, a capitalised or upper-case one only by a non-letter ("TOTAL" is not "TO")
_RANGE_WORD = re.compile(
    r"(?<!\bup )(?<![A-Za-z])(?:(?:through|until|till|to)(?![a-z])"
    r"|(?:Through|Until|Till|To|THROUGH|UNTIL|TILL|TO)(?![A-Za-z]))"
)
_THEREAFTER = re.compile(r"\bthereafter\b|\beach (?:subsequent|following)\b|\bat any time after\b|\bafter that\b", re.I)
_FY_SPAN = re.compile(r"\bFY\s*['’]?(?P<y1>(?:19|20)?\d{2})\s*[-/]\s*(?P<y2>(?:19|20)?\d{2})\b", re.I)
_Q_FY = re.compile(r"\bQ(?P<q>[1-4])[\s-]+FY\s*['’]?(?P<y>(?:19|20)?\d{2})\b", re.I)
_HALF = re.compile(r"\bH(?P<h>[12])[\s-]+(?:CY|FY)?\s*(?P<y>(?:19|20)\d{2})\b", re.I)
_FY_SINGLE = re.compile(r"\bFY\s*['’]?(?P<y>(?:19|20)?\d{2})\b", re.I)


def _month(name: str) -> int | None:
    """A month's full name, its three-letter form or "Sept"; any other word is not a month (review 8 Dec 2026:
    "decrease", "Margin" and "Novation" were read as December, March and November)."""
    n = name.lower().rstrip(".")
    return _MONTHS.get(n) or _MON.get(n) or (9 if n == "sept" else None)


def _norm_year(y_raw: str) -> int:
    y = int(y_raw)
    if len(y_raw) == 2:
        return (2000 + y) if y < 70 else (1900 + y)
    return y


def has_ambiguous_numeric_date(label: str) -> bool:
    """True when `label` contains a numeric date a/b/YY(YY) with 1 <= a, b <= 12 and a != b without an
    unambiguous DMY/MDY marker (>12) in the same label (e.g. '04/05/2025' or '4/5/25')."""
    pairs = [(int(a), int(b)) for a, _, b, _y in _NUMERIC.findall(label or "")]
    if not pairs:
        return False
    has_dmy = any(a > 12 for a, _ in pairs)
    has_mdy = any(b > 12 for _, b in pairs)
    if (has_dmy and not has_mdy) or (has_mdy and not has_dmy):
        return False
    return any(1 <= a <= 12 and 1 <= b <= 12 and a != b for a, b in pairs)


def _dates(label: str, strict: bool = False) -> list[date]:
    """The dates a label prints. A date that does not exist ("February 30, 2021") or an ambiguous MDY/DMY numeric
    date ("04/05/2025", "4/5/25") is skipped, or raises ValueError when `strict` (parse_label: then UNPARSED, never
    guessed). Unambiguous DMY (31/12/24) and unambiguous MDY (03/31/2025) are both parsed."""
    found = [(int(y), _month(m), int(d)) for d, m, y in _D_MON_Y.findall(label) if _month(m)]
    found += [(int(y), _month(m), int(d)) for m, d, y in _MON_D_Y.findall(label) if _month(m)]
    num_pairs = [(int(a), int(b), _norm_year(y_raw)) for a, _, b, y_raw in _NUMERIC.findall(label)]
    has_dmy = any(a > 12 for a, _, _ in num_pairs)
    has_mdy = any(b > 12 for _, b, _ in num_pairs)
    for a, b, y in num_pairs:
        if has_mdy and not has_dmy:
            found.append((y, a, b))  # US mm/dd/yyyy proven in the same label (03/31/2025)
            continue
        if 1 <= a <= 12 and 1 <= b <= 12 and a != b and not (has_dmy and not has_mdy):
            if strict:
                raise ValueError(f"ambiguous numeric date: {a}/{b}/{y}")
            continue
        found.append((y, b, a))  # dd/mm/yyyy when a > 12, a == b, or DMY proven in the same label
    found += [(int(y), int(m), int(d)) for y, m, d in _ISO_DATE.findall(label)]
    out = []
    for y, m, d in found:
        try:
            out.append(date(y, m, d))
        except ValueError:
            if strict:
                raise
    return sorted(set(out))


def _month_end(y: int, m: int) -> date:
    return (date(y + (m == 12), m % 12 + 1, 1)) - timedelta(days=1)


def _fiscal_period(label: str, fy_start_month: int = 4) -> tuple[date, date, str] | None:
    """Parse FY 2024-25, FY25, Q1 FY2025, H1 2025 using documented FY convention (default India/Sri Lanka Apr-Mar)."""
    if m := _Q_FY.search(label):
        q = int(m.group("q"))
        end_yr = _norm_year(m.group("y"))
        start_yr = end_yr - 1 if fy_start_month > 1 else end_yr
        sm = ((fy_start_month - 1) + 3 * (q - 1)) % 12 + 1
        sy = start_yr + (((fy_start_month - 1) + 3 * (q - 1)) // 12)
        em = ((sm - 1) + 2) % 12 + 1
        ey = sy + (((sm - 1) + 2) // 12)
        return date(sy, sm, 1), _month_end(ey, em), "RANGE"
    if m := _FY_SPAN.search(label):
        y1 = _norm_year(m.group("y1"))
        y2 = _norm_year(m.group("y2"))
        if y2 < y1:
            y2 += (y1 // 100) * 100
        return date(y1, fy_start_month, 1), _month_end(y2, (fy_start_month - 2) % 12 + 1), "RANGE"
    if m := _HALF.search(label):
        h, y = int(m.group("h")), int(m.group("y"))
        return (date(y, 1, 1), date(y, 6, 30), "RANGE") if h == 1 else (date(y, 7, 1), date(y, 12, 31), "RANGE")
    if m := _FY_SINGLE.search(label):
        ey = _norm_year(m.group("y"))
        if fy_start_month == 1:
            return date(ey, 1, 1), date(ey, 12, 31), "RANGE"
        return date(ey - 1, fy_start_month, 1), _month_end(ey, fy_start_month - 1), "RANGE"
    return None


def parse_label(label: str, fy_start_month: int = 4) -> tuple[date | None, date | None, str]:
    """(from, to, kind) for one label; kind is DATE, RANGE, RANGE_OPEN_START, RANGE_OPEN_END, YEAR, THEREAFTER or
    UNPARSED."""
    label = label or ""
    if _THEREAFTER.search(label):
        ds_there = _dates(label)
        return (ds_there[-1], None, "THEREAFTER") if ds_there else (None, None, "THEREAFTER")
    if fp := _fiscal_period(label, fy_start_month=fy_start_month):
        # T-12: a printed year-end wins over the April-March default ("FY2025 (ending 31 December 2025)")
        try:
            printed = _dates(label, strict=True)
        except ValueError:
            printed = []
        if len(printed) == 1 and fp[2] == "RANGE" and printed[0] != fp[1]:
            end = printed[0]
            try:
                start = end.replace(year=end.year - 1) + timedelta(days=1)
            except ValueError:  # 29 February
                start = date(end.year - 1, 3, 1)
            return start, end, "RANGE"
        return fp
    try:
        ds = _dates(label, strict=True)
    except ValueError:
        return None, None, "UNPARSED"
    if len(ds) >= 2:
        return ds[0], ds[-1], "RANGE"
    if len(ds) == 1:
        m = _RANGE_WORD.search(label)
        if m:  # SIM-012: NV5 7.11(a) "Closing Date through June 30, 2020" was stored as the one day 2020-06-30
            left, right = label[: m.start()].strip(" ,"), label[m.end() :].strip(" ,")
            if left and right:
                undated = right if _dates(left) == ds else left if _dates(right) == ds else None
                if undated is None or re.search(r"\d", undated):
                    # a side that holds a date which cannot be read ("April 4, 2O21 through ..."): review, never a
                    # one-day period and never an open start the amendment date would fill
                    return None, None, "UNPARSED"
                return (None, ds[0], "RANGE_OPEN_START") if undated is left else (ds[0], None, "RANGE_OPEN_END")
        return ds[0], ds[0], "DATE"
    if _MONTH_WORD.search(label) or _NOT_A_YEAR.search(label):
        # SIM-011: a label that names a month but cannot be read is not "the whole year": "March ⟦31⟧, ⟦2020⟧" was
        # stored as 2020-01-01..2020-12-31 for each quarterly instalment of NV5 2.07(a)
        return None, None, "UNPARSED"
    years = [int(m.group(0)) for m in _YEAR.finditer(label)]
    if len(years) == 1:
        return date(years[0], 1, 1), date(years[0], 12, 31), "YEAR"
    if len(years) >= 2:
        return date(min(years), 1, 1), date(max(years), 12, 31), "RANGE"
    return None, None, "UNPARSED"


_MAR_YEAR_END = re.compile(
    r"\b(?:31(?:st)?\s+March|March\s+31(?:st)?|31[-/]03|year\s+end(?:ing|ed)\s+(?:on\s+)?(?:31\s+)?March)\b",
    re.I,
)


def fiscal_year_assumed(label: str | None, doc_text: str = "") -> bool:
    """True when a bare FY label (e.g. 'FY25', 'Q1 FY2025') uses the Apr-Mar default without an explicit 31 March
    year-end statement in the document (R-06)."""
    if not label:
        return False
    try:
        if _dates(label, strict=True):  # the label prints its own year-end: nothing is assumed (T-12)
            return False
    except ValueError:
        pass
    if _FY_SPAN.search(label):
        return False
    if _Q_FY.search(label) or _FY_SINGLE.search(label):
        return not _MAR_YEAR_END.search(doc_text or "")
    # "fiscal 2025" / "financial year 2025" with no year-end anywhere: read as the calendar year, which is a guess
    if _FISCAL_WORD_YEAR.search(label):
        # only a 31 December year-end makes the calendar-year reading right; a March year-end makes it wrong
        return not _OTHER_YEAR_END.search(doc_text or "")
    return False


_FISCAL_WORD_YEAR = re.compile(r"\b(?:fiscal|financial)(?:\s+year)?\s+(?:19|20)\d{2}\b", re.I)
_OTHER_YEAR_END = re.compile(
    r"\b(?:fiscal|financial)\s+year\s+(?:end(?:s|ing|ed)?|shall\s+end)\s+(?:on\s+)?(?:31(?:st)?\s+December|December\s+31)",
    re.I,
)


def apply(items: list[dict], doc_text: str = "") -> int:
    """Set effective_from / effective_to on items that carry a period_label. Returns how many were dated."""
    groups: dict = {}
    for it in items:
        if it.get("period_label"):
            groups.setdefault((str(it.get("clause")), it.get("metric")), []).append(it)
    dated = 0
    for group in groups.values():
        parsed = [(it, *parse_label(it["period_label"])) for it in group]
        ends = [t for _, _, t, k in parsed if t and k != "THEREAFTER"]
        for it, frm, to, kind in parsed:
            if kind == "THEREAFTER":
                own_ds = _dates(it["period_label"])
                if own_ds and (
                    not ends or re.search(r"\b(?:year|period|quarter|half)\s+end(?:ed|ing)\b", it["period_label"], re.I)
                ):
                    frm, to = own_ds[-1], None
                    it.setdefault("reasons", []).append("PERIOD_END_UNDATED")
                    it["state"] = "NEEDS_CONFIRMATION"
                elif ends:
                    frm, to = max(ends) + timedelta(days=1), None
                else:
                    it.setdefault("reasons", []).append("PERIOD_UNPARSED")
                    it["state"] = "NEEDS_CONFIRMATION"
                    continue
            elif kind == "UNPARSED":
                it.setdefault("reasons", []).append("PERIOD_UNPARSED")
                if has_ambiguous_numeric_date(it["period_label"]):
                    it["reasons"].append("PERIOD_AMBIGUOUS_FORMAT")
                it["state"] = "NEEDS_CONFIRMATION"
                continue
            _row_quote(it)
            it["effective_from"] = frm.isoformat() if frm else None
            it["effective_to"] = to.isoformat() if to else None
            it["period_kind"] = kind
            if kind in ("RANGE_OPEN_START", "RANGE_OPEN_END"):  # the known side is kept; the named side is not guessed
                it.setdefault("reasons", []).append("PERIOD_START_UNDATED" if frm is None else "PERIOD_END_UNDATED")
                it["state"] = "NEEDS_CONFIRMATION"
            if fiscal_year_assumed(it.get("period_label"), doc_text):
                it.setdefault("reasons", []).append("FISCAL_YEAR_ASSUMED")
                it["state"] = "NEEDS_CONFIRMATION"
            dated += 1
    return dated


def _row_quote(it: dict) -> None:
    """A schedule row quotes its own printed row, not the whole table: from its period label to its value as printed
    (the VALUE_TAG text, else the threshold). Narrowed only when the label is found once and the value after it."""
    q = " ".join(str(it.get("quote") or "").split())
    label = " ".join(str(it.get("period_label") or "").split())
    tag = str(it.get("value_tag") or "")
    value = tag.split(":", 1)[1] if ":" in tag else str(it.get("threshold") or "")
    if not q or not label or not value or q.count(label) != 1:
        return
    start = q.index(label)
    end = q.find(value, start + len(label))
    if end < 0:
        return
    row = q[start : end + len(value)]
    if row != q:
        it["quote"] = row
        it.setdefault("reasons", []).append("QUOTE_NARROWED_TO_SCHEDULE_ROW")
