"""Financial statements (workflow FINANCIALS): statement line values as dated observation facts.

1. Find the primary statement pages by their headings (balance sheet, income statement, cash flow), preferring the
   consolidated / group statements. No model call for this.
2. Tag every number on those pages (⟦p12n3⟧); detect the scale ("Rs. '000", "in millions") per page.
3. One model call maps the statement's line items to tags and names the column's period end. The model
   cites tags only: every value is read from the page text here, never typed by the model (D58).
4. Derived ratios use a standard formula and are marked NEEDS_CONFIRMATION: the agreement's own definition
   (for example of EBITDA or Total Debt) decides, and the reviewer confirms or corrects.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal

from dps.observability import tracing

HEADINGS = {
    "BALANCE_SHEET": re.compile(
        r"statements?\s+of\s+financial\s+position|balance\s+sheets?|konzernbilanz|\bbilanz\b|vermögenslage",
        re.I,
    ),
    "INCOME": re.compile(
        r"(?:income\s+statements?|statements?\s+of\s+(?:profit\s+or\s+loss|comprehensive\s+income|"
        r"income|operations)|gewinn[- ]und\s+verlustrechnung|gesamtergebnisrechnung|erfolgsrechnung)",
        re.I,
    ),
    "CASH_FLOW": re.compile(
        r"statements?\s+of\s+cash\s+flows?|cash\s+flow\s+statements?|kapitalflussrechnung|geldflussrechnung",
        re.I,
    ),
}
# the line labels each primary statement must show; headings are often drawn as graphics and missing from the text
ANCHORS = {
    "BALANCE_SHEET": re.compile(
        r"(?:total\s+)?non[- ]current\s+assets|(?:total\s+)?current\s+assets|total\s+assets|"
        r"(?:total\s+)?equity\s+and\s+liabilities|(?:total\s+)?non[- ]current\s+liabilities|"
        r"(?:total\s+)?current\s+liabilities|total\s+liabilities|"
        r"\baktiva\b|\bpassiva\b|\beigenkapital\b|\bbilanzsumme\b|\bfremdkapital\b",
        re.I,
    ),
    "INCOME": re.compile(
        r"\brevenue\b|\bturnover\b|gross\s+profit|profit\s+before\s+(?:income\s+)?tax|finance\s+(?:cost|expense)s?|"
        r"income\s+tax\s+expense|umsatzerlöse|gesamtergebnis|jahresüberschuss|betriebsergebnis|finanzergebnis",
        re.I,
    ),
    "CASH_FLOW": re.compile(
        r"cash\s+flows?\s+(?:from|used\s+in)\s+(?:operating|investing|financing)|net\s+cash\s+(?:generated|from|used)|"
        r"cashflow\s+aus\s+laufender\s+geschäftstätigkeit|cashflow\s+aus\s+(?:investitions|finanzierungs)tätigkeit",
        re.I,
    ),
}
_NOT_PRIMARY = re.compile(
    r"notes?\s+to\s+the\s+(?:consolidated\s+)?financial\s+statements|segment\s+(?:reporting|information|results)|"
    r"ten[- ]year|five[- ]year|"
    r"decade\s+at\s+a\s+glance|statement\s+of\s+changes\s+in\s+equity|quarterly\s+analysis",
    re.I,
)
_NUM = re.compile(
    # "£43.7m", "2bn", "12cr": an amount with its unit letters attached (Vital Energi p1 "£43.7m" was not tagged)
    r"(?<![\w.,])\(?[-–−]?\d[\d,]*(?:\.\d+)?\)?(?=(?:mn|bn|m|k|cr)\b)|"
    # "0.2x", "13.1x", "2x": leverage / cover ratios printed with 'x' attached (Pepco Mar 2026)
    r"(?<![\w.,])\(?[-–−]?\d+(?:\.\d+)?\)?(?=[xX]\b)|"
    # European / German formatting: "1.234,56", "1.234.567,89", "(123.456,00)", "1.234.567", or 1-2 digit comma dec
    r"(?<![\w.,])\(?[-–−]?\d{1,3}(?:\.\d{3})+,\d+(?![,.]\d)\)?(?![\w])"
    r"|(?<![\w.,])\(?[-–−]?\d{1,3}(?:\.\d{3}){2,}(?![,.]\d)\)?(?![\w])"
    r"|(?<![\w.,])\(?[-–−]?\d{1,9},\d{1,2}(?![,.]\d)\)?(?![\w])|"
    # review 9 Dec 2026: an en dash or minus sign is a sign too ("–5,000" was 5000); a figure whose grouping runs on
    # ("$25,000,0001", a footnote mark) is not tagged rather than read in part; Indian lakh grouping (1,00,000)
    r"(?<![\w.,])\(?[-–−]?(?:\d{1,3}(?:,\d{3})+|\d{1,3}(?:,\d{3})*(?:,\d{2})+,\d{3})(?:\.\d+)?(?![,.]\d)\)?(?![\w])"
    r"|(?<![\w.,])\(?[-–−]?\d+\.\d+(?![,.]\d)\)?(?![\w])"
    # "-15%" is -15 (Vital Energi p2), not 15. Page marks "-2-" and ranges "35%-55%" stay as they were
    r"|(?<![\w.,%])[-–−]\d{1,9}(?=\s?%)"
    r"|(?<![\w.,])\(?\d{1,9}\)?(?![\w.,])"
)
_PCT = re.compile(r"\s?(?:%|per\s?cent\b)", re.I)
# the unit printed right after an amount: words may follow a space ("500 crore"), letters must touch ("43.7m")
_UNIT_AFTER = re.compile(r"\s?(crores?|lakhs?|lacs?|millions?|billions?|thousand)\b|(mn|bn|m|k|cr)\b", re.I)
_UNIT_SCALE = {"crore": "CRORES", "crores": "CRORES", "cr": "CRORES", "lakh": "LAKHS", "lakhs": "LAKHS",
               "lac": "LAKHS", "lacs": "LAKHS", "million": "MILLIONS", "millions": "MILLIONS", "mn": "MILLIONS",
               "m": "MILLIONS", "billion": "BILLIONS", "billions": "BILLIONS", "bn": "BILLIONS",
               "thousand": "THOUSANDS", "k": "THOUSANDS"}  # fmt: skip
SCALE_FACTOR = {"UNITS": Decimal(1), "THOUSANDS": Decimal(10) ** 3, "LAKHS": Decimal(10) ** 5,
                "MILLIONS": Decimal(10) ** 6, "CRORES": Decimal(10) ** 7, "BILLIONS": Decimal(10) ** 9}  # fmt: skip
_CRORE, _LAKH = r"(?:crores?|cr\.?)", r"(?:lakhs?|lacs?)"
# a currency spelled out before the scale: "All amounts in Sri Lankan Rupees thousands" (Ceylon Grain Elevators 2024,
# every primary statement). Without it the pages read as UNITS and every figure was stored 1,000 times too small, on a
# job that still reconciled to approvable (batch 2)
_CUR_WORDS = (
    r"(?:(?:sri\s+lankan|indian|pakistani|nepalese|us|u\.s\.|united\s+states|australian|singapore|hong\s+kong"
    r"|new\s+zealand|canadian)\s+)?(?:rupees?|dollars?|pounds?(?:\s+sterling)?|euros?|dirhams?|riyals?|rand|yen|francs?"
    r"|ringgit|baht)"
)
_SCALE = [
    # Indian statements and certificates: "(₹ in crore)", "Rs. in Lakhs", "(INR crores)". Header forms only: an amount
    # with its own unit in the text ("₹ 42.99 Crores", Maithon Annexure 1A) does not set the page scale
    *(
        (
            re.compile(
                rf"\bin\s+{w}(?![\w])|[(\[][^)\]\n\d]{{0,12}}\b{w}(?![\w])[^)\]\n\d]{{0,5}}[)\]]"
                rf"|(?:₹|\brs\.?|\binr)\s*(?:in\s+)?{w}(?![\w])",
                re.I,
            ),
            f,
            name,
        )
        for w, f, name in ((_CRORE, Decimal(10) ** 7, "CRORES"), (_LAKH, Decimal(10) ** 5, "LAKHS"))
    ),
    # "Rs.'000" / "£000" / "LKR (000)" / "Rs.000" / "Rs 000s" / "(In thousands of U.S. dollars)"
    # Stage 3: "EUR ‘000" (left quote, BVB 2024/25), "TEUR" / "T€" / "in Tsd" (German statements)
    (
        re.compile(
            r"['’‘´`]000s?\b|(?:[£$€¥₹]|\b(?:GBP|USD|EUR|AUD|INR|LKR|PKR|NPR|AED|SGD|HKD)\b|Rs\.?)['‘’]?\s*000s?\b"
            r"|(?:\b(?:GBP|USD|EUR|AUD|INR|LKR|PKR|NPR|AED|SGD|HKD)\b|Rs\.?)\s*\(\s*000s?\s*\)"
            rf"|in\s+thousands|thousands\s+of|\bTEUR\b|\bT€|\bin\s+Tsd\b|\bTsd\.?\s*(?:EUR|€)"
            rf"|\bin\s+{_CUR_WORDS}\s+thousands?\b"  # "in Sri Lankan Rupees thousands"
            r"|[(\[][^)\]\n]{0,12}\bthousands?\b[^)\]\n]{0,12}[)\]]",  # "($ thousand)", "(in thousands)"
            re.I,
        ),
        Decimal(1000),
        "THOUSANDS",
    ),
    # Stage 3: "£m" (Legal & General 2025), "$m", "EURm", "USD m"
    (
        re.compile(
            r"\b(?:mn|million|millions|mio)\b|in\s+millions|[£$€¥₹]\s?m\b|\b(?:GBP|USD|EUR|AUD|INR|LKR|AED|HKD|SGD)\s?m\b"
            rf"|\bin\s+{_CUR_WORDS}\s+millions?\b",
            re.I,
        ),
        Decimal(10) ** 6,
        "MILLIONS",
    ),
    (re.compile(r"\b(?:bn|billion|billions)\b", re.I), Decimal(10) ** 9, "BILLIONS"),
]


# review 9 Dec 2026: "(In millions, except per share data; shares in thousands)" was read as THOUSANDS. A scale word
# attached to a share count ("shares in thousands", "share data in thousands", "thousands of shares") is not the scale
# of the amounts
_SHARE_SCALE = re.compile(
    r"\b(?:per[- ]share|shares?)\b[^;,()\n]{0,20}?\bin\s+(?:thousands?|millions?|billions?)\b"
    r"|\b(?:thousands?|millions?|billions?)\s+of\s+shares\b",
    re.I,
)


def scale_in(text: str) -> tuple[Decimal, str] | None:
    """(factor, name) of the scale a text names, ignoring a scale stated for share counts; None when it names none."""
    t = _SHARE_SCALE.sub(lambda m: " " * len(m.group(0)), text or "")
    return next(((f, name) for rx, f, name in _SCALE if rx.search(t)), None)


def scale_of(text: str) -> str | None:
    """The scale a unit text names ("EUR ‘000" -> THOUSANDS, "£m" -> MILLIONS), "UNITS" for a plain currency, or None
    when the text says nothing (no cross-check is possible)."""
    if not text.strip():
        return None
    return (scale_in(text) or (None, "UNITS"))[1]


# line items the covenant metrics need, and the standard formula of each ratio (confirmed by the reviewer)
LINE_ITEMS = {
    "TOTAL_BORROWINGS": "all interest-bearing borrowings and loans (current + non-current; cite every line to add)",
    "TOTAL_EQUITY": "total equity (attributable to owners plus non-controlling interest if shown as total equity)",
    "CURRENT_ASSETS": "total current assets",
    "CURRENT_LIABILITIES": "total current liabilities",
    "CASH": "cash and cash equivalents (balance sheet)",
    "REVENUE": "revenue / turnover",
    "OPERATING_PROFIT": "operating profit / results from operating activities (before finance cost)",
    "DEPRECIATION_AMORTISATION": "depreciation plus amortisation (cash flow or income statement; cite every line)",
    "FINANCE_COST": "finance cost / interest expense",
    "PRINCIPAL_REPAID": "repayment of borrowings / loans in the cash flow statement",
    # owner scope decision (8 Dec 2026): capex limits and net-profit tests are common covenants
    "PROFIT_BEFORE_TAX": "profit / (loss) before tax",
    "NET_PROFIT": "profit / (loss) for the year after tax (before other comprehensive income)",
    "CAPITAL_EXPENDITURES": "purchase of property, plant and equipment (and of intangible assets when shown; cite "
    "every line to add) in the investing section of the cash flow statement",
}
OUTFLOWS = ("FINANCE_COST", "PRINCIPAL_REPAID", "DEPRECIATION_AMORTISATION", "CAPITAL_EXPENDITURES")
DERIVED = {  # metric -> (formula text, function of line items)
    "EBITDA": (
        "OPERATING_PROFIT + DEPRECIATION_AMORTISATION",
        lambda v: v["OPERATING_PROFIT"] + v["DEPRECIATION_AMORTISATION"],
    ),
    "NET_WORTH": ("TOTAL_EQUITY", lambda v: v["TOTAL_EQUITY"]),
    "DEBT_TO_EQUITY": ("TOTAL_BORROWINGS / TOTAL_EQUITY", lambda v: v["TOTAL_BORROWINGS"] / v["TOTAL_EQUITY"]),
    "CURRENT_RATIO": ("CURRENT_ASSETS / CURRENT_LIABILITIES", lambda v: v["CURRENT_ASSETS"] / v["CURRENT_LIABILITIES"]),
    "INTEREST_COVER": (
        "(OPERATING_PROFIT + DEPRECIATION_AMORTISATION) / FINANCE_COST",
        lambda v: (v["OPERATING_PROFIT"] + v["DEPRECIATION_AMORTISATION"]) / v["FINANCE_COST"],
    ),
    "TOTAL_DEBT_TO_EBITDA": (
        "TOTAL_BORROWINGS / (OPERATING_PROFIT + DEPRECIATION_AMORTISATION)",
        lambda v: v["TOTAL_BORROWINGS"] / (v["OPERATING_PROFIT"] + v["DEPRECIATION_AMORTISATION"]),
    ),
    "NET_LEVERAGE": (
        "(TOTAL_BORROWINGS - CASH) / (OPERATING_PROFIT + DEPRECIATION_AMORTISATION)",
        lambda v: (v["TOTAL_BORROWINGS"] - v["CASH"]) / (v["OPERATING_PROFIT"] + v["DEPRECIATION_AMORTISATION"]),
    ),
    "DSCR": (
        "(OPERATING_PROFIT + DEPRECIATION_AMORTISATION) / (FINANCE_COST + PRINCIPAL_REPAID)",
        lambda v: (v["OPERATING_PROFIT"] + v["DEPRECIATION_AMORTISATION"])
        / (v["FINANCE_COST"] + v["PRINCIPAL_REPAID"]),
    ),
}

_PERIODIC = re.compile(r"RATIO|COVER|LEVERAGE|DSCR|NET_WORTH|GEARING|EBITDA|LIQUIDITY|WORKING_CAPITAL|DEBT_TO|SOLVENCY")
_NOT_STATEMENT = re.compile(r"SECURITY|ASSET_COVER|COLLATERAL|LOAN_TO_VALUE|HEDG|RESERVE_TAIL|LEASE_PAYMENT")


def is_statement_metric(metric: str | None) -> bool:
    """A covenant tested periodically from the financial statements (ratios, net worth, leverage), as opposed to
    an event threshold (a transaction cap, a fee, a tenure) or a test on collateral values."""
    m = (metric or "").upper()
    return m in DERIVED or (bool(_PERIODIC.search(m)) and not _NOT_STATEMENT.search(m))


SYSTEM = """You read primary financial statements. Each number carries a tag like ⟦p12n3⟧ placed right after it.
For each requested line item, cite the tag(s) of the CONSOLIDATED / GROUP figure for the LATEST period column.
When a quarter ("Three Months Ended") and a year-to-date ("Six / Nine Months Ended") column end on the same date,
cite the quarter column. If a line item is the sum of several lines, cite every tag to add. Never write a number yourself; cite tags only.
Name the period end of the column you used as YYYY-MM-DD, and copy the exact unit text of the page (e.g. "Rs.'000").
Copy the reporting entity's legal name as printed on the statements. For each item say which column you used:
"basis": "CONSOLIDATED" (group / consolidated) or "STANDALONE" (company only).
If an item is not on these pages, leave it out. Return JSON:
{"entity": "Cargills (Ceylon) PLC", "currency": "LKR", "unit_text": "Rs.'000", "items": [{"code": "TOTAL_EQUITY",
 "tags": ["p12n33"], "line": "Total equity", "period_end": "2024-03-31", "basis": "CONSOLIDATED"}]}"""  # noqa: E501


STORED_PLACES = Decimal("0.000001")  # cov_dps_fact.num_value DECIMAL(38,6)


def _one_basis(formula: str, bases: dict) -> str | None:
    found = {bases.get(m) for m in re.findall(r"[A-Z][A-Z_]{2,}", formula)}
    return found.pop() if len(found) == 1 else None


@dataclass
class Tag:
    tag: str
    page: int
    raw: str
    value: Decimal
    line: str
    percent: bool = False  # printed with a percent sign or "per cent" right after it
    unit_scale: str | None = None  # a scale printed right after it: "43.7m" MILLIONS, "500 crore" CRORES
    currency: str | None = None  # printed with the figure: "£43.7m" GBP, "Rs. 500 crore" INR, "25 million USD" USD
    header: dict | None = None  # the unit header governing it: {"line", "text", "currency", "scale"} (see unit_header)
    basis: tuple[str, str] | None = None  # (CONSOLIDATED | STANDALONE, citation) bound from the page (see _Basis)
    duration: dict | None = None  # {"months", "date", "line", "cite"}: the column's period length (see _Duration)


# Independent score of cec7abc (8 Dec 2026): the basis was the model's reading, stored uncited and compared by Spring
# with the covenant's. It is bound from the page instead: a column header of basis words ("Group Company") with the
# year columns under it, or a statement heading naming one basis ("Condensed Consolidated Balance Sheets")
_BASIS_WORD = {"group": "CONSOLIDATED", "consolidated": "CONSOLIDATED", "company": "STANDALONE",
               "standalone": "STANDALONE", "parent": "STANDALONE"}  # fmt: skip
_BASIS_HEADER = re.compile(r"^\W*(?:(?:the\s+)?(?:group|consolidated|company|standalone|parent)\b\W*){1,4}$", re.I)
_HEADING_BASIS = (
    (re.compile(r"\bconsolidated\b", re.I), "CONSOLIDATED"),
    (re.compile(r"\bstand-?alone\b|\bunconsolidated\b|\bseparate financial statements\b", re.I), "STANDALONE"),
)
_YEAR = re.compile(r"(?<!\d)\(?(?:19|20)\d\d\)?(?!\d)")


class _Basis:
    """Basis state while one page is read top to bottom (tag_pages)."""

    def __init__(self, page: int):
        self.page, self.columns, self.heading, self.lines = page, None, None, 0

    def see(self, line: str) -> None:
        self.lines += 1
        s = line.strip()
        if _BASIS_HEADER.match(s):  # a column header replaces any earlier one; its year line follows
            self.columns = {"words": re.findall(r"group|consolidated|company|standalone|parent", s, re.I),
                            "text": s[:80], "n": None, "wait": 4}  # fmt: skip
            return
        c = self.columns
        if c and c["n"] is None and c["wait"] > 0:
            c["wait"] -= 1
            years = len(_YEAR.findall(s))
            if years >= len(c["words"]):
                c["n"] = years
            return
        if self.lines <= 10 and not c and self.heading is None:
            found = {b for rx, b in _HEADING_BASIS if rx.search(s)}
            self.heading = (found.pop(), s[:80]) if len(found) == 1 else ("", "") if found else None

    def bind(self, line: str, values: list, idx: int) -> tuple[str, str] | None:
        """The basis of the idx-th value on the line: its column counted from the right, under the column header."""
        c = self.columns
        if c is not None:
            n, k = c["n"], len(c["words"])
            if not n or n % k or len(values) < n or len(values) - 1 - idx >= n:
                return None
            last = values[-n:]
            gaps = [line[a.end() : b.start()] for a, b in zip(last, last[1:], strict=False)] + [line[last[-1].end() :]]
            if "".join(gaps).strip():  # a blank or dash cell shifts the columns: never guess the column
                return None
            col = n - (len(values) - idx)
            basis = _BASIS_WORD[c["words"][col // (n // k)].lower()]
            return basis, f"p{self.page}:{c['text']}|column {col + 1} of {n}"
        if self.heading and self.heading[0]:
            return self.heading[0], f"p{self.page}:{self.heading[1]}"
        return None


def cited_basis(tags: dict, cited: list[str]) -> tuple[str, str] | None:
    """The one basis the page binds for every cited figure, with its citation, or None."""
    found = [tags[t].basis for t in cited]
    if not found or any(b is None for b in found) or len({b[0] for b in found}) != 1:
        return None
    return found[0]


# rc5 stability run (8 Dec 2026): NV5's Q2 10-Q (p7) prints "Three Months Ended" and "Six Months Ended" columns that
# both end June 27, 2020; the model took the six-month column as the "latest" one, and revenue 328,169 was stored for
# the quarter (162,689). A column's period length is bound from its header, as the basis is (see _Basis)
_DURATION = re.compile(
    r"\b(three|six|nine|twelve|3|6|9|12)[\s-]+months?\s+end(?:ed|ing)\b|\b(quarters?)\s+end(?:ed|ing)\b"
    r"|\b((?:fiscal\s+)?years?)\s+end(?:ed|ing)\b",
    re.I,
)
_MONTHS_OF = {"three": 3, "six": 6, "nine": 9, "twelve": 12, "3": 3, "6": 6, "9": 9, "12": 12}
_COL_DATE = re.compile(
    r"[A-Za-z]{3,9}\.?\s+\d{1,2},?\s+(?:19|20)\d\d(?!\d)|(?<!\d)\d{1,2}\s+[A-Za-z]{3,9}\.?,?\s+(?:19|20)\d\d(?!\d)"
    r"|(?<!\d)(?:19|20)\d\d(?!\d)"
)
# period items (a balance has no duration); a 10-Q's cash flow statement is year-to-date only
_FLOW = {"REVENUE", "OPERATING_PROFIT", "DEPRECIATION_AMORTISATION", "FINANCE_COST", "PRINCIPAL_REPAID",
         "PROFIT_BEFORE_TAX", "NET_PROFIT", "CAPITAL_EXPENDITURES"}  # fmt: skip


class _Duration:
    """Column period lengths while one page is read top to bottom (tag_pages): a header line of duration words
    ("Three Months Ended Six Months Ended") and the date line under it."""

    def __init__(self, page: int):
        self.page, self.columns = page, None

    def see(self, line: str) -> None:
        s = line.strip()
        found = list(_DURATION.finditer(s))
        if found and re.fullmatch(r"[\W_]*(?:(?:for|the|and)[\W_]*)*", _DURATION.sub(" ", s), re.I):
            months = [_MONTHS_OF[m.group(1).lower()] if m.group(1) else 3 if m.group(2) else 12 for m in found]
            self.columns = {"months": months, "text": s[:80], "dates": None, "wait": 4}
            return
        c = self.columns
        if c and c["dates"] is None and c["wait"] > 0:
            c["wait"] -= 1
            dates = [" ".join(m.group(0).split()) for m in _COL_DATE.finditer(s)]
            if dates and len(dates) % len(c["months"]) == 0:
                c["dates"] = dates

    def bind(self, line: str, values: list, idx: int, line_no: int) -> dict | None:
        """The duration of the idx-th value on the line: its column counted from the right, under the header."""
        c = self.columns
        if not c or not c["dates"]:
            return None
        n, k = len(c["dates"]), len(c["months"])
        if len(values) < n or len(values) - 1 - idx >= n:
            return None
        last = values[-n:]
        gaps = [line[a.end() : b.start()] for a, b in zip(last, last[1:], strict=False)] + [line[last[-1].end() :]]
        if re.sub(r"[\s$£€¥₹]", "", "".join(gaps)):  # a blank or dash cell shifts the columns: never guess the column
            return None
        col = n - (len(values) - idx)
        return {"months": c["months"][col // (n // k)], "date": c["dates"][col], "line": line_no,
                "cite": f"p{self.page}:{c['text']}|column {col + 1} of {n}"}  # fmt: skip


def duration_reasons(tags: dict, cited: list[str], code: str) -> tuple[list[str], list[str], int | None]:
    """(cited tags, reasons, months) for a period item on statements that print more than one column duration.
    A cited longer (year-to-date) column moves to the same row's shortest (quarter) column ending on the same date;
    with no such column, or no bound duration, the citation is kept and held. One printed duration: no change."""
    printed = {t.duration["months"] for t in tags.values() if t.duration}
    if code not in _FLOW or len(printed) < 2:
        return cited, [], None
    short, out, reasons = min(printed), [], []
    for t in cited:
        d = tags[t].duration
        if d is None:
            return cited, [f"PERIOD_DURATION_UNRESOLVED:{t}|printed:{'/'.join(f'{m}M' for m in sorted(printed))}"], None
        if d["months"] != short:
            same = [u for u, x in tags.items() if x.page == tags[t].page and x.duration and x.duration["line"] ==
                    d["line"] and x.duration["months"] == short and x.duration["date"] == d["date"]]  # fmt: skip
            if len(same) != 1:
                return cited, [f"PERIOD_DURATION_YEAR_TO_DATE:{d['months']}M|quarter:{short}M:{d['cite']}"], d["months"]
            reasons.append(f"PERIOD_DURATION_REBOUND:{d['months']}M->{short}M:{t}->{same[0]}")
            t = same[0]
        out.append(t)
    cites = " + ".join(dict.fromkeys(tags[t].duration["cite"] for t in out))
    return out, [*reasons, f"PERIOD_DURATION_FROM_SOURCE:{short}M:{cites}"], short


_NOTE_SECTION = re.compile(
    r"^\s*(?:[A-Z]\d+(?:\.\d+)?|\d+(?:\.\d+)+)\.\s+|\bdeed\s+of\s+cross\s+guarantee\b|\bclosed\s+group\b",
    re.I,
)


def statement_pages(pages, max_per_kind: int = 1) -> dict[str, list[int]]:
    """The primary statement pages: many numbers and the statement's own line labels (distinct ones); a heading,
    'consolidated' / 'group', and proximity to the other primary statement pages add to the score. Note subsections and
    changes-in-equity pages are penalised or skipped."""
    found: dict[str, list[tuple[float, int]]] = {k: [] for k in ANCHORS}
    for p in pages:
        text = re.sub(r"\s+", " ", p.text or "")
        nums = len(_NUM.findall(text))
        words = len(re.findall(r"[^\W\d_]{3,}", text, re.UNICODE))
        if nums < 25 or _NOT_PRIMARY.search(text[:300]) or nums < 0.3 * words:  # notes, summaries, prose
            continue
        for kind, rx in ANCHORS.items():
            labels = {m.group(0).lower() for m in rx.finditer(text)}
            has_heading = bool(HEADINGS[kind].search(text[:500]))
            need = 1 if (kind == "CASH_FLOW" or has_heading) else 2
            if len(labels) < need:
                continue
            score = (
                30 * len(labels)
                + min(nums, 200)
                + (40 if has_heading else 0)
                + (20 if re.search(r"consolidated|\bgroup\b|\bkonzern", text[:600], re.I) else 0)
                - (80 if _NOTE_SECTION.search(text[:250]) else 0)
            )
            found[kind].append((score, p.number))
    # Cluster primary statements together (e.g. IS/BS/CF within 8 pages) so Note closed-group balance sheets never
    # outscore the real Group balance sheet purely on raw line-item count.
    top_cands = {k: [n for _, n in sorted(v, reverse=True)[:5]] for k, v in found.items()}
    rescored: dict[str, list[tuple[float, int]]] = {}
    for kind, items in found.items():
        rescored[kind] = []
        for score, pno in items:
            nearby = sum(
                1
                for other_k, cand_ps in top_cands.items()
                if other_k != kind and any(abs(pno - op) <= 8 for op in cand_ps)
            )
            rescored[kind].append((score + 120 * nearby, pno))
    out = {k: sorted(n for _, n in sorted(v, reverse=True)[:max_per_kind]) for k, v in rescored.items()}
    by_no = {p.number: re.sub(r"\s+", " ", p.text or "") for p in pages}
    tails = {"CASH_FLOW": r"financing\s+activities", "BALANCE_SHEET": r"total\s+equity|total\s+liabilities"}
    for kind, rx in tails.items():  # a statement that runs onto the next page: take that page too
        for n in list(out[kind]):
            if not re.search(rx, by_no[n], re.I) and re.search(rx, by_no.get(n + 1, ""), re.I):
                out[kind].append(n + 1)
    # batch 6: the page chosen can be the continuation itself. Sierra Cables 2024/25 prints its statement of financial
    # position over p98 (assets, equity) and p99 (liabilities); p99 alone was chosen, so Total Current Assets and Total
    # Equity were never read and the job was still approvable. Take the page before when it holds the statement's head
    heads = {"BALANCE_SHEET": r"total\s+(?:current\s+)?assets"}
    for kind, rx in heads.items():
        for n in list(out[kind]):
            head_before = re.search(rx, by_no.get(n - 1, ""), re.I)
            if n - 1 not in out[kind] and not re.search(rx, by_no[n], re.I) and head_before:
                out[kind] = sorted([*out[kind], n - 1])
    return out


_EU_NUM = re.compile(r"\d{1,3}(?:\.\d{3})+,\d+|\d+,\d{1,2}")
_EU_MULTI_INT = re.compile(r"\d{1,3}(?:\.\d{3}){2,}")
_EU_SINGLE_DOT_INT = re.compile(r"\d{1,3}\.\d{3}")
_EU_CURRENCIES = frozenset({"EUR", "CHF", "SEK", "NOK", "DKK", "PLN", "BRL", "IDR", "VND", "RUB", "TRY"})


def _value(raw: str) -> Decimal:
    neg = raw.startswith("(") and raw.endswith(")") or raw[:1] in "-–−"
    core = raw.strip("()-–−")
    if _EU_NUM.fullmatch(core):
        norm = core.replace(".", "").replace(",", ".")
    elif _EU_MULTI_INT.fullmatch(core):
        norm = core.replace(".", "")
    else:
        norm = core.replace(",", "")
    v = Decimal(norm)
    return -v if neg else v


_ISO = r"(?:INR|USD|EUR|GBP|JPY|CNY|HKD|SGD|AUD|NZD|CAD|CHF|AED|SAR|QAR|LKR|PKR|BDT|MYR|IDR|THB|ZAR|NOK|SEK|DKK)"
_CUR_TOKEN = rf"(?:(?<![A-Za-z]){_ISO}(?![A-Za-z])|US\$|[₹£€$¥]|(?<![A-Za-z])Rs\.?(?![A-Za-z]))"
_HDR_SCALE = (
    r"(?:crores?|cr\.?|lakhs?|lacs?|millions?|mn|m|bn|billions?|thousands?|k"
    r"|['‘’]?\s*000s?|\(\s*000s?\s*\))(?![A-Za-z])"
)
_TEUR_HDR = re.compile(r"\b(?:TEUR|Tsd\.?\s*(?:EUR|€))\b|T€", re.I)
# a line that DECLARES the unit of the numbers under it, as opposed to an amount: "£m £m £m", "EBITDA, £k",
# "(₹ in crores)", "( in crores)" (Maithon p8: the ₹ glyph is not in the text layer), "Rs. in Lakh", "£'000", "£000",
# "LKR (000)", "Rs.000", "Rs 000s", "(In thousands of U.S. dollars)", "(INR)", "amounts in USD", "TEUR", "in T€".
_UNIT_HEADER = re.compile(
    rf"{_CUR_TOKEN}['‘’]?\s*(?:in\s+)?{_HDR_SCALE}"
    rf"|\(\s*(?:{_CUR_TOKEN}\s*)?in\s+(?:{_CUR_TOKEN}\s*)?{_HDR_SCALE}(?:\s+of\s+{_CUR_WORDS})?\s*\)"
    rf"|\(\s*(?:in\s+)?{_CUR_TOKEN}\s*\)|\b(?:amounts?|figures?)\s+(?:are\s+)?in\s+{_CUR_TOKEN}(?!\s?\d)"
    rf"|\b(?:amounts?|figures?)\s+(?:are\s+)?(?:stated\s+)?in\s+(?:{_CUR_WORDS}(?:\s+{_HDR_SCALE})?|{_HDR_SCALE}\s+of\s+{_CUR_WORDS})(?!\s?\d)"
    rf"|\b(?:TEUR|Tsd\.?\s*(?:EUR|€))\b|T€"
    # SIM-030: a short line or bracket naming only a scale: "(Amount in Lakh)", "Rs. in Lakhs", "All figures in
    # millions" (not prose such as "an increase in millions of customers": the line must end at the scale word)
    r"|^\W*(?:[A-Za-z.]+\s){0,4}in\s+(?:crores?|lakhs?|lacs?|millions?|billions?|thousands?)\W*$",
    re.I,
)
_K = re.compile(rf"(?:[£$€¥₹]|\b{_ISO})\s?k(?![A-Za-z])", re.I)  # "EBITDA, £k": thousands
_OWN_BEFORE = re.compile(rf"({_CUR_TOKEN})\s?\(?$", re.I)
_ISO_AFTER = re.compile(rf"\s?(?:(?:crores?|lakhs?|millions?|billions?|thousand|mn|bn|m|k|cr)\s?)?({_ISO})\b", re.I)


# symbols several currencies print ("Rs." is INR, LKR or PKR; Cargills, Sri Lanka, prints "Rs. Mn." for LKR; "$m" is
# AUD in an ASX report): never mapped to one currency on their own
AMBIGUOUS = {
    "$": {"USD", "AUD", "CAD", "SGD", "HKD", "NZD"},
    "DOLLARS": {"USD", "AUD", "CAD", "SGD", "HKD", "NZD"},
    "RS": {"INR", "LKR", "PKR", "NPR"},
    "RUPEES": {"INR", "LKR", "PKR", "NPR"},
    "¥": {"JPY", "CNY"},
}


def _iso_of(token: str) -> str:
    """ISO code of a currency token, or 'AMBIGUOUS:<symbol>' for a symbol several currencies use."""
    from dps.values.numbers import currency_of

    key = token.strip().rstrip(".").upper()
    if key in AMBIGUOUS:
        return f"AMBIGUOUS:{key}"
    return currency_of(token) or key


def unit_header(line: str) -> dict | None:
    """The unit a header line declares: {"currency": ISO, "CONFLICT" (two currencies) or None, "scale": name or
    None}, or None when the line declares no unit."""
    if not _UNIT_HEADER.search(line):
        return None
    curs = {_iso_of(m.group(0)) for m in re.finditer(_CUR_TOKEN, line, re.I) if not re.match(r"\s?\d", line[m.end() :])}
    if not curs:
        from dps.values.numbers import amount_currency

        wc = amount_currency(line, "AMOUNT")
        if wc:
            curs.add(wc)
    if _TEUR_HDR.search(line):
        curs.add("EUR")
    specific = {c for c in curs if not c.startswith("AMBIGUOUS:")}
    curs = specific | {
        c for c in curs - specific if not specific & AMBIGUOUS.get(c.split(":", 1)[1], set())
    }  # '$m ... USD'
    return {
        "currency": next(iter(curs)) if len(curs) == 1 else ("CONFLICT" if curs else None),
        "scale": (scale_in(line) or (None, "THOUSANDS" if (_K.search(line) or _TEUR_HDR.search(line)) else None))[1],
    }


def tag_pages(pages, numbers: list[int]) -> tuple[str, dict[str, Tag], dict[int, tuple[Decimal, str]]]:
    """Statement text with number tags, the tag table, and the scale found on each page."""
    by_no = {p.number: p for p in pages}
    out, tags, scales = [], {}, {}
    for n in numbers:
        text = by_no[n].text or ""
        scales[n] = scale_in(text[:1500]) or (Decimal(1), "UNITS")
        out.append(f"=== PAGE {n} ===")
        k, hdr, bs, du = 0, None, _Basis(n), _Duration(n)
        for i, line in enumerate(text.splitlines()):
            h = unit_header(line)
            if h:  # the nearest unit header above a figure, on its page, governs it (a new header replaces it)
                hdr = {"line": i + 1, "text": line.strip()[:120], **h}
            bs.see(line)
            du.see(line)
            values = [m for m in _NUM.finditer(line) if not re.fullmatch(r"\(?(?:19|20)\d\d\)?", m.group(0))]
            at = {m.start(): j for j, m in enumerate(values)}

            def sub(m, line=line, n=n, hdr=hdr, values=values, at=at, bs=bs, du=du, i=i):
                nonlocal k
                raw = m.group(0)
                if re.fullmatch(r"\(?(?:19|20)\d\d\)?", raw):  # a year in a column heading is not a value
                    return raw
                k += 1
                t = f"p{n}n{k}"
                pct = bool(_PCT.match(line, m.end()))
                u = _UNIT_AFTER.match(line, m.end())
                unit = _UNIT_SCALE[(u.group(1) or u.group(2)).lower()] if u else None
                own = _OWN_BEFORE.search(line[max(0, m.start() - 6) : m.start()])
                after = _ISO_AFTER.match(line, m.end())
                cur = _iso_of(own.group(1)) if own else (after.group(1).upper() if after else None)
                j = at[m.start()]
                tags[t] = Tag(t, n, raw, _value(raw), line.strip()[:200], pct, unit, cur, hdr,
                              bs.bind(line, values, j), du.bind(line, values, j, i))  # fmt: skip
                return f"{raw}⟦{t}⟧"

            out.append(_NUM.sub(sub, line))
    return "\n".join(out), tags, scales


def _statement_currency(cited: list[str], tags: dict, raw_model_cur: str | None) -> tuple[str | None, list[str]]:
    """Source-verify the currency of cited statement figures against figure/header provenance.

    Ambiguous headers/symbols ('$ thousand', 'Rs.') are never settled silently by the LLM's currency guess;
    they return (None, ['CURRENCY_AMBIGUOUS:...']) so the figure stays in review rather than risking USD/AUD swaps.
    """
    m_clean = re.sub(r"[^A-Z]", "", str(raw_model_cur or "").upper())
    model_cur = m_clean if len(m_clean) == 3 else None
    raw_owns = {tags[t].currency for t in cited if tags[t].currency}
    raw_hdrs = {tags[t].header.get("currency") for t in cited if tags[t].header and tags[t].header.get("currency")}
    if "CONFLICT" in raw_hdrs:
        return None, ["CURRENCY_CONFLICT:header"]
    all_src = raw_owns | raw_hdrs
    specific = {c for c in all_src if not str(c).startswith("AMBIGUOUS:")}
    unresolved_amb = [
        c.split(":", 1)[1] for c in all_src - specific if not (specific & AMBIGUOUS.get(c.split(":", 1)[1], set()))
    ]
    if unresolved_amb:
        return None, [f"CURRENCY_AMBIGUOUS:{sorted(unresolved_amb)[0]}"]
    if len(specific) > 1:
        return None, [f"CURRENCY_CONFLICT:{'/'.join(sorted(specific))}"]
    if len(specific) == 1:
        src_cur = next(iter(specific))
        if model_cur and model_cur != src_cur:
            return src_cur, [f"CURRENCY_CONFLICT:model={model_cur}|source={src_cur}"]
        return src_cur, []
    if model_cur:
        return model_cur, ["CURRENCY_ASSUMED"]
    return None, []


_NARRATIVE_METRIC = re.compile(
    r"\b(?:revenue|turnover|ebitda|operating\s+profit|net\s+finance\s+costs?|finance\s+costs?|net\s+debt|"
    r"gross\s+debt|leverage|gearing|interest\s+cover|liquidity|ebitda\s+margin|cash\s+flow|"
    r"capital\s+expenditure|capex|total\s+debt)\b",
    re.I,
)
_NARRATIVE_CURRENCY_AMT = re.compile(
    r"(?:[£€$₹]|(?:USD|EUR|GBP|INR|NOK|SEK|AUD|CAD|LKR|AED|SAR)\b)\s*[\(\[]?\s*\d[\d,.]*"
    r"(?:\s*(?:m|mn|mm|k|bn|million|billion|thousand|crores?|lakhs?)\b)?",
    re.I,
)


def narrative_financial_pages(pages, max_pages: int = 15) -> list[int]:
    """Pages of a narrative report (A-05: no Balance Sheet / Income Statement headings) holding >= 5 currency amounts
    alongside covenant metric words, or holding >= 5 currency amounts anywhere in the document."""
    scored: list[tuple[int, int]] = []
    any_amt_pages: list[tuple[int, int]] = []
    has_metric_anywhere = False
    total_amts = 0
    for p in pages:
        txt = p.text or ""
        if not txt.strip():
            continue
        amts = len(_NARRATIVE_CURRENCY_AMT.findall(txt))
        if not amts:
            continue
        total_amts += amts
        any_amt_pages.append((amts, p.number))
        if _NARRATIVE_METRIC.search(txt):
            has_metric_anywhere = True
            scored.append((amts, p.number))
    if total_amts < 5:
        return []
    chosen = scored if (scored and has_metric_anywhere) else any_amt_pages
    # keep top max_pages by amount density, sorted in document order
    top = sorted(chosen, key=lambda x: (-x[0], x[1]))[:max_pages]
    return sorted(pg for _, pg in top)


@tracing.traced("financial statements: read figures")
def extract(client, pages, as_of_hint: str | None = None) -> dict:
    """Observation items for the statement's line items and the standard derived ratios. Returns {"items", "pages",
    "meta"}."""
    sp = statement_pages(pages)
    numbers = sorted({n for v in sp.values() for n in v})
    if not numbers:
        narr = narrative_financial_pages(pages)
        if narr:
            from dps.extraction import certificate

            narr_pages = [p for p in pages if p.number in set(narr)]
            cert_items, cert_sum = certificate.extract(client, narr_pages, as_of_hint)
            return {
                "items": cert_items,
                "pages": {**sp, "NARRATIVE": narr},
                "meta": {
                    **(cert_sum.get("provenance") or {}),
                    "fallback": "narrative_certificate_reader",
                    "complete": cert_sum.get("complete", False),
                    "incomplete_reasons": cert_sum.get("incomplete_reasons") or [],
                },
            }
        return {"items": [], "pages": sp, "meta": {"error": "NO_STATEMENT_PAGES"}}
    text, tags, scales = tag_pages(pages, numbers)
    by_no = {p.number: p for p in pages}  # a page whose own text names its scale (else UNITS is only a default)
    page_named = {n: scale_in((by_no[n].text or "")[:1500]) is not None for n in numbers}
    scaled_cells = {  # XLSX cells whose display format divides the stored value (fast_pass "SCALED_CELLS:" note)
        p.number: set(n.split(":", 1)[1].split(","))
        for p in pages
        for n in getattr(p, "notes", [])
        if n.startswith("SCALED_CELLS:")
    }
    want = list(LINE_ITEMS)
    user = (
        "LINE ITEMS:\n"
        + "\n".join(f"- {c}: {LINE_ITEMS[c]}" for c in want)
        + (f"\nEXPECTED PERIOD END: {as_of_hint}" if as_of_hint else "")
        + "\n\nSTATEMENTS:\n"
        + text
    )
    res, meta = client.call(SYSTEM, user, max_tokens=4000)
    items, values, bases, durations = [], {}, {}, {}
    entity = (res.get("entity") or "").strip()[:200] or None
    for it in res.get("items", []):
        code, cited = it.get("code"), [t for t in it.get("tags", []) if t in tags]
        if code not in LINE_ITEMS or not cited:
            continue
        cited, dur_reasons, durations[code] = duration_reasons(tags, cited, code)
        pages_used = {tags[t].page for t in cited}
        factor, scale_name = scales[min(pages_used)]
        cells = [re.match(r"([A-Z]{1,3}\d{1,7})\t", tags[t].line) for t in cited]
        display_scaled = any(
            m and m.group(1) in scaled_cells.get(tags[t].page, ()) for m, t in zip(cells, cited, strict=True)
        )
        if display_scaled:
            # Stage 3: an XLSX cell formatted "#,##0," stores units and only shows thousands under a "($ thousand)"
            # header (Victoria Police 2020-21): the stored value is used as it is, and a checker confirms the scale
            factor, scale_name = Decimal(1), "UNITS"
        value = sum(tags[t].value for t in cited) * factor
        reasons = ["XLSX_DISPLAY_SCALE"] if display_scaled else []
        if len(cited) > 1:
            reasons += ["DERIVED_SUM", f"COMPOSITE_TAGS:{len(cited)}"]
        reasons += [
            f"VALUE_RAW:{'+'.join(tags[t].raw for t in cited)}",
            f"TAGS:{'+'.join(cited)}",
            f"SCALE:{scale_name}",
        ]
        if len(cited) != len(it.get("tags", [])):
            reasons.append("SOME_CITED_TAGS_UNKNOWN")
        stated = scale_of(res.get("unit_text") or "")
        if stated is not None and stated != scale_name:
            # Stage 3: the page scale and the unit the reader copied disagree (BVB "EUR ‘000" read as UNITS): never
            # served unchecked, a 1,000x error in a covenant input
            reasons.append(f"SCALE_DISAGREES:{scale_name}|unit_text:{stated}")
        if not display_scaled:
            # batch 2: a statement page that names no unit at all was read as UNITS and served (Ceylon "All amounts in
            # Sri Lankan Rupees thousands"); a unit header that contradicts the page scale, or figures from pages
            # with different scales, are the same 1,000x risk. Both hold the figure for a checker (reconcile blocks)
            heads = {tags[t].header.get("scale") for t in cited if tags[t].header and tags[t].header.get("scale")}
            page_scales = {scales[p][1] for p in pages_used}
            if len(page_scales) > 1 or (heads and heads != {scale_name}):
                reasons.append(f"SCALE_CONFLICT:page:{'/'.join(sorted(page_scales))}|header:{'/'.join(sorted(heads))}")
            elif not page_named[min(pages_used)] and not any(tags[t].header for t in cited) and stated is None:
                reasons.append("SCALE_UNRESOLVED:no unit on the page or in a header")
        period = it.get("period_end") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(it.get("period_end"))) else as_of_hint
        if as_of_hint and period != as_of_hint:
            reasons.append(f"PERIOD_DIFFERS_FROM_EXPECTED:{as_of_hint}")
        if code in OUTFLOWS:
            value = abs(value)  # shown as (x) outflows; the formulas use magnitudes
        values[code] = value
        read = str(it.get("basis") or "").upper()
        read = read if read in ("CONSOLIDATED", "STANDALONE") else None
        bound = cited_basis(tags, cited)  # the page's own basis for these figures, never the model's reading
        if bound:
            reasons.append(f"BASIS_FROM_SOURCE:{bound[0]}:{bound[1]}")
            if read and read != bound[0]:  # the reader meant another column: the figure may be the wrong one
                reasons.append(f"BASIS_READ_DIFFERS:{read}|source:{bound[0]}")
        else:
            reasons.append("BASIS_NOT_STATED")
        reasons += dur_reasons
        bases[code] = bound[0] if bound else None
        item_cur, cur_reasons = _statement_currency(cited, tags, res.get("currency"))
        reasons += cur_reasons
        hdr_blob = (res.get("unit_text") or "") + " " + " ".join((tags[t].header or {}).get("text", "") for t in cited)
        if any(_EU_SINGLE_DOT_INT.fullmatch(tags[t].raw.strip("()-–−")) for t in cited) and (
            item_cur in _EU_CURRENCIES or _TEUR_HDR.search(hdr_blob)
        ):
            reasons.append("NUMBER_LOCALE_AMBIGUOUS:single_dot_thousands")
        items.append(
            {
                "kind": "OBSERVATION",
                "metric": code,
                "value": str(value),
                "as_of_date": period,
                "currency": item_cur,
                "scale": scale_name,
                "page": min(pages_used),
                "quote": " | ".join(dict.fromkeys(tags[t].line for t in cited))[:2000],
                "state": "NEEDS_CONFIRMATION"
                if any(
                    r.startswith(
                        (
                            "SCALE_DISAGREES",
                            "XLSX_DISPLAY_SCALE",
                            "SCALE_CONFLICT",
                            "SCALE_UNRESOLVED",
                            "BASIS_READ_DIFFERS",
                            "PERIOD_DURATION_UNRESOLVED",
                            "PERIOD_DURATION_YEAR_TO_DATE",
                            "PERIOD_DURATION_REBOUND",
                            "CURRENCY_",
                            "DERIVED_SUM",
                            "NUMBER_LOCALE_AMBIGUOUS",
                        )
                    )  # fmt: skip
                    for r in reasons
                )
                else "GROUNDED",
                "reasons": reasons,
                "summary": json.dumps(
                    {"entity": entity, "basis": bases[code]}
                    | ({"basis_read": read} if read and read != bases[code] else {})  # shown, never served as basis
                ),
            }
        )
    period = next((i["as_of_date"] for i in items if i["as_of_date"]), as_of_hint)
    by_code_cur = {i["metric"]: i["currency"] for i in items}
    for metric, (formula, fn) in DERIVED.items():
        try:
            v = fn(values)
        except (KeyError, ArithmeticError):  # an input is missing or zero: no ratio rather than a wrong one
            continue
        # release push: the value is kept at the stored precision (DECIMAL(38,6)), not rounded to 4 places (Sierra's
        # current ratio 1.93637358... was served as 1.9364, above its exact value); when even 6 places round it, the
        # exact quotient travels with the fact, so a comparison near a threshold can use it
        stored = v.quantize(STORED_PLACES)
        exact = [] if stored == v else [f"DERIVED_EXACT:{v.quantize(Decimal('0.00000001'))}"]
        used_metrics = re.findall(r"[A-Z][A-Z_]{2,}", formula)
        spans = {durations.get(m) for m in used_metrics} - {None}
        if len(spans) > 1:  # a quarter figure added to a year-to-date one (NV5 Q2: income statement + cash flow)
            exact.append(f"PERIOD_DURATION_MIXED:{'/'.join(f'{m}M' for m in sorted(spans))}")
        in_curs = {by_code_cur.get(m) for m in used_metrics if by_code_cur.get(m)}
        if len(in_curs) > 1:
            exact.append(f"CURRENCY_CONFLICT:{'/'.join(sorted(in_curs))}")
        der_cur = next(iter(in_curs)) if (metric in ("EBITDA", "NET_WORTH") and len(in_curs) == 1) else None
        items.append(
            {
                "kind": "OBSERVATION",
                "metric": metric,
                "value": str(stored),
                "as_of_date": period,
                "currency": der_cur,
                "scale": "UNITS",
                "page": None,
                "quote": f"derived: {formula}",
                # a ratio has one basis only when every input was read from the same column
                "summary": json.dumps({"entity": entity, "basis": _one_basis(formula, bases)}),
                "state": "NEEDS_CONFIRMATION",
                "reasons": ["DERIVED_STANDARD_FORMULA", "CONFIRM_AGAINST_AGREEMENT_DEFINITION", f"FORMULA:{formula}"]
                + exact,
            }
        )
    return {
        "items": items,
        "pages": sp,
        "meta": {**meta, "unit_text": res.get("unit_text"), "scales": {k: v[1] for k, v in scales.items()}},
    }
