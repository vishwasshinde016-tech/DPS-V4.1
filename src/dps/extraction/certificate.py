"""Compliance certificates (workflow CERTIFICATE, Stage 6 finding D1/D4).

A certificate reports covenant figures. DPS only extracts them (meetings 9-10 Dec 2026): DPS has no access to the
approved covenants, so CTS tests each figure against its threshold and checks that every covenant was reported.

1. Every number on every page is tagged (⟦p6n12⟧). One model call names each reported covenant figure by its tag,
   its period end, whether it is projected, the printed computation (numerator / denominator tags) and the printed
   threshold. Values are always read from the page here, never typed by the model (D58).
2. Recompute: where the certificate prints its workings, the ratio is redone. A figure the workings do not give
   (to the printed decimals) goes to review (Maithon Power, Dec 2024: DSCR printed 2.24, its own 585.60 / 271.85
   gives 2.15).
3. Scale, currency and period are read from the figure and its page; a figure whose period the page does not settle
   goes to review.
4. A reported default, trigger event or non-compliance is critical evidence that a checker confirms.
Only the latest actual period is asked for (a 21-page investor report listing every year overran the model's output);
a projected figure returned anyway is counted, not written as a fact: it is not an actual for any period.
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, timedelta
from decimal import Decimal

from dps.extraction import financials
from dps.observability import tracing
from dps.parsing import tables
from dps.values import metrics, periods

# A certificate names itself near the top of its first page ("Ratio Compliance Certificate", "Investor Report and
# Compliance Certificate", "a security cover certificate dated ..."); an agreement only describes the form one must
# deliver ("Form of Compliance Certificate", "shall deliver a Compliance Certificate").
_TITLE = re.compile(
    r"compliance\s+certificate|certificate\s+of\s+compliance|(?:security|asset)\s+cover\s+certificate"
    r"|covenant\s+(?:compliance\s+)?(?:certificate|calculations)",
    re.I,
)
_DESCRIBES = re.compile(
    r"(?:(?:form|draft|sample)\s+of|deliver|provide|submit|furnish|supply|send|accompanied\s+by"
    r"|schedule|exhibit|appendix|annex)\W*(?:\w+\W+){0,3}$"
    r"|\bdefinition\s+of\W{0,4}$|[\"“]$",
    re.I,
)
_NEG_ASSURANCE = re.compile(
    r"\bnothing\s+has\s+come\s+to\s+our\s+attention\b|\bnot\s+aware\s+of\s+any\b"
    r"|\bno\s+(?:event\s+of\s+default|default|trigger\s+event|breach|non[- ]?compliance)"
    r"(?:\s+(?:with|of|under)\b[^.;\n]{0,60})?\s+(?:has|have|is)\s+(?:occurred|continuing|exists?|outstanding|subsisting)\b"
    r"|\bnot\s+in\s+(?:breach|default)\b"
    r"|\bno\s+non[- ]?compliance\b",
    re.I,
)
_BREACH_PHRASE = re.compile(
    r"\b(?:is|are|was|were)\s+not\s+in\s+compliance\b|\bnot\s+in\s+compliance\b"
    r"|\bhas\s+not\s+complied\s+with\b|\bhave\s+not\s+complied\s+with\b"
    r"|\bfailed\s+to\s+comply\b|\bcovenants?\s+(?:was|were|is|are)\s+not\s+met\b"
    r"|\bexceeded\s+the\s+permitted\s+(?:maximum|level|limit|ratio)\b"
    r"|(?:(?<!\bno\s)(?<!\bno\s\s)(?<!\bnot\s))\b(?:in\s+breach|non[- ]?compliance)\b"
    r"|\ba\s+breach\s+of\b[^.;\n]{0,60}?\bhas\s+occurred\b"
    r"|\bbreach(?:ed)?\s+(?:of\s+)?(?:the\s+)?(?:financial\s+)?covenants?\b"
    r"|(?:(?<!\bno\s))\b(?:event\s+of\s+default|trigger\s+event|default)\s+(?:has\s+occurred|is\s+continuing|exists|is\s+outstanding)\b",
    re.I,
)
MAX_PAGES = 30
MAX_CERT_CHARS = 80_000


_REPORT_COVENANT = re.compile(
    r"\b(?:covenant\s+information\s+sheet|as\s+per\s+compliance\s+certificate|trigger\s+event\s+ratio|"
    r"compliance\s+certificate|security\s+cover|asset\s+cover|interest\s+cover|leverage\s+ratio|"
    r"net\s+debt\s+to\s+ebitda|pmicr|icr|dscr|rar|gearing)\b",
    re.I,
)


def looks_like_certificate(pages) -> str | None:
    """The certificate title found on pages 1-3 of a short document, or None. Used to keep a certificate sent to the
    onboarding workflow from ever becoming approvable (D1)."""
    if not pages or len(pages) > MAX_PAGES:
        return None
    total_chars = sum(len((p.text or "").strip()) for p in pages)
    if total_chars > MAX_CERT_CHARS:
        return None
    # Dense DOCX/XLSX pseudo-pages pack many PDF pages per unit; only inspect the opening cover header
    head_pages = pages[:1] if (len(pages) <= 10 and total_chars > 30_000) else pages[:3]
    for idx, p in enumerate(head_pages):
        text = " ".join((p.text or "").split())
        if idx == 0 and total_chars > 30_000 and len(pages) <= 10:
            text = text[:4500]
        for m in _TITLE.finditer(text):
            before = text[max(0, m.start() - 60) : m.start()]
            after = text[m.end() : m.end() + 30]
            if re.match(r'\s*["”]\s+(?:means?|shall\s+mean|has\s+the\s+meaning)\b', after, re.I):
                continue
            if not _DESCRIBES.search(before):
                return m.group(0)
    return None


def looks_like_covenant_report(pages) -> bool:
    """True when a monitoring investor report prints covenant/ratio calculation sheets without standalone statements."""
    if not pages or len(pages) > 60:
        return False
    hits = sum(1 for p in pages if _REPORT_COVENANT.search(p.text or ""))
    return hits >= 2


# a covenant's metric is a ratio (never scaled) or an amount (scaled by the unit printed with it or the page's
# '(₹ in crore)' header). Ratio words are checked first: NET_DEBT_TO_EBITDA is a ratio, MINIMUM_LIQUIDITY an amount
_RATIO_METRIC = re.compile(
    r"RATIO|COVER|DSCR|ICR|RAR|LTV|LLCR|PLCR|LEVERAGE|GEARING|SOLVENCY|PERCENT|MARGIN|YIELD|COVERAGE"
    r"|(?:DEBT|NET_DEBT|LEVERAGE|ASSETS?|LIABILITIES|EQUITY|LOAN|EBITDA|EBIT|FCF|CASHFLOW|CAPEX|INTEREST|RENT|EARNINGS)_TO_"
    r"|_TO_(?:EBITDA|EBIT|EQUITY|ASSETS|LIABILITIES|VALUE|CAPITAL|REVENUE|DEBT|TNW|NET_WORTH|EARNINGS)"
)
_AMOUNT_METRIC = re.compile(
    r"CASH|LIQUIDITY|NET_?WORTH|TNW|EBITDA|REVENUE|TURNOVER|CAPITAL|BALANCE|AMOUNT|DEBT|EQUITY|ASSET|"
    r"INTEREST_PAYABLE|FINANCE_COST|OPERATING_PROFIT|PROFIT|EARNINGS"
)


def metric_kind(metric: str | None) -> str | None:
    m = (metric or "").upper()
    return "ratio" if _RATIO_METRIC.search(m) else "amount" if _AMOUNT_METRIC.search(m) else None


SYSTEM = """You read a covenant compliance certificate (or a security cover certificate, or an investor report with
covenant ratios). Each number carries a tag like ⟦p6n12⟧ placed right after it. Never write a number yourself:
cite tags only.

For each covenant figure the document REPORTS (ratio, cover, amount) for its MOST RECENT ACTUAL period, give one
entry, AND also give one separate entry for each reported currency-amount component (EBITDA, Adjusted EBITDA,
Consolidated EBITDA, Net Debt, Senior Net Debt, Net Interest Payable, Revenue, Net Finance Costs, Cash, and
reported margins such as EBITDA Margin) printed in
the text or formula computation lines (for example, "= Adjusted EBITDA / Senior Net Interest Payable" followed by
"= £415.6m / £115.2m" yields BOTH the ratio AND separate entries for Adjusted EBITDA = £415.6m and Senior Net Interest
Payable = £115.2m). Leave out multi-year historical/budget columns and forecast columns (a table of several years gives
only its latest actual column), EXCEPT named forward covenant tests that the certificate explicitly tests today (such
as "Senior Interest Cover (next 12 months)" or "Projected ICR"), which must be included with "projected": false.
Each entry:
- "name": the figure's name as printed;
- "value_tag": the tag of the reported figure; "period_end": YYYY-MM-DD of that column or date;
- "projected": true ONLY for multi-year forecast/budget columns, false for actual and named forward covenant tests;
- "numerator_tags" / "denominator_tags": only when the document prints the computation of this figure, the tags
  of the values it divides (e.g. "Total (A)" and "Total (B)"), for the same column; a tag the printed formula
  subtracts gets a leading "-" (formula (B-G+F)/D -> numerator ["pXnB", "-pXnG", "pXnF"]); otherwise [];
- "threshold_tag": the tag of the required level printed next to the figure, else null; "threshold_operator":
  ">=", ">", "<=" or "<" as printed, else null; "threshold_level": "default", "trigger", "lock_up" or null;
- "stated_result": "compliant" or "breach" only when the document states it for this figure, else "not_stated".
Also list the document's confirmations in "statements": {"type": one of NO_DEFAULT, DEFAULT_OUTSTANDING,
TRIGGER_OUTSTANDING, COVENANTS_COMPLIED, COVENANTS_NOT_COMPLIED, "quote": an exact excerpt of at most 300
characters}. A negative-assurance sentence ("nothing has come to our attention that causes us to believe that ...
is not in compliance") states compliance.
Return JSON: {"entity": "...", "test_date": "YYYY-MM-DD", "ratios": [...], "statements": [...]}"""


def _decimals(raw: str) -> int:
    m = re.search(r"[.,](\d+)", raw)
    return len(m.group(1)) if m else 0


def _half(raw: str) -> Decimal:
    """Half a unit of the last printed digit: the rounding a printed figure can carry."""
    return Decimal(5) / Decimal(10) ** (_decimals(raw) + 1)


def recompute(num, den, printed: Decimal, raw: str, percent: bool = False) -> tuple[bool, Decimal | None]:
    """(agrees, computed). `num` and `den` are signed terms (value, printed text) that add up to the numerator and
    the denominator. Every printed number carries its own rounding, so the ratio is an interval: the figure agrees
    when its own rounding interval overlaps it (Southern Water Class A Post Maintenance ICR: (264.3 - 225.0 + 20.2)
    / 32.2 = 1.848 from the rounded inputs, printed 1.9). A figure printed as a percentage is compared with the
    ratio times 100 (Vital Energi p2: 3,580 / 5,714 printed 63%). A denominator that can be zero never agrees."""
    n, d = sum(v for v, _ in num), sum(v for v, _ in den)
    hn, hd = sum(_half(r) for _, r in num), sum(_half(r) for _, r in den)
    if d - hd <= 0 <= d + hd:
        return False, None
    k = Decimal(100) if percent else Decimal(1)
    ends = [k * a / b for a in (n - hn, n + hn) for b in (d - hd, d + hd)]
    hp = _half(raw)
    return min(ends) <= printed + hp and printed - hp <= max(ends), k * n / d


def _iso(v) -> str | None:
    return v if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v) else None


def _t(tag) -> str:
    """A cited tag id as the tag table keys it: the model sometimes copies the brackets ("⟦p6n16⟧")."""
    return str(tag or "").strip().strip("⟦⟧[] ")


def _terms(cited, tags) -> list[tuple[Decimal, str]] | None:
    """Signed (value, printed text) terms of cited tags ("-p16n20" subtracts); None when any tag is unknown, so a
    computation is never checked on part of its inputs."""
    out = []
    for c in cited or []:
        s = str(c or "").strip()
        neg = s.startswith("-") or _t(s).startswith("-")  # "-⟦p16n20⟧" or "⟦-p16n20⟧"
        tag = tags.get(_t(_t(s).lstrip("-")))
        if tag is None:
            return None
        out.append((-tag.value if neg else tag.value, tag.raw))
    return out


def _name(name: str, tags) -> str:
    """The figure's name without the tag marks the model copied: 'Total for the 3⟦p2n27⟧ guarantors' and 'Total for
    the ⟦p2n27⟧ guarantors' (number replaced by its mark, Vital Energi real run) both read 'Total for the 3 ...'."""

    def put(m):
        before, t = m.group(1), tags.get(m.group(2))
        raw = t.raw if t else ""
        return before if before.endswith(raw) else before + raw

    return re.sub(r"(\S*?)⟦\s*-?(p\d+n\d+)\s*⟧", put, re.sub(r"⟦(?!\s*-?p\d+n\d+\s*⟧)[^⟧]*⟧", "", name))


def _plain(v: Decimal) -> str:
    """43.7 x 10^6 -> '43700000.0' as a plain decimal string (never '4.37E+7')."""
    return format(v, "f")


def _currency(tag) -> tuple[str | None, dict | None, str]:
    """(ISO currency or None, its source evidence, reason) for an amount figure: printed with the figure ("£43.7m"),
    else declared by the unit header governing it in its table or section ("£m £m £m", "(₹ in crores)"). Currency is
    kept apart from scale. Missing, or a figure and its header naming different currencies: None, and the figure goes
    to review."""
    h = tag.header or {}
    own, gov = tag.currency, h.get("currency")
    # an ambiguous symbol ("$", "Rs.") is settled only by a specific code it allows on the other side ("$" with a
    # "USD" header); otherwise it stays unresolved
    amb = lambda c: c.split(":", 1)[1] if c and c.startswith("AMBIGUOUS:") else None  # noqa: E731
    if amb(own) and gov and not amb(gov) and gov in financials.AMBIGUOUS[amb(own)]:
        own = None
    if amb(gov) and own and not amb(own) and own in financials.AMBIGUOUS[amb(gov)]:
        gov = None
    hdr = {"page": tag.page, "line": h.get("line"), "text": h.get("text")} if h else None
    src = (
        {"from": "figure", "page": tag.page, "text": tag.line[:120]}
        if own
        else ({"from": "header", **hdr} if gov else None)
    )
    if own and gov and gov not in ("CONFLICT", own):
        return None, {"figure": src, "header": hdr}, f"CERT_CURRENCY_CONFLICT:{own}|header:{gov}"
    if not own and gov == "CONFLICT":
        return None, {"header": hdr}, f"CERT_CURRENCY_CONFLICT:header:{h.get('text')}"[:120]
    cur = own or gov
    if cur is None:
        return None, None, "CERT_CURRENCY_MISSING" + (f"|header:{h.get('text')}"[:100] if h else "")
    if amb(cur):
        return None, src, f"CERT_CURRENCY_AMBIGUOUS:{amb(cur)}|{src['from']}"
    return cur, src | {"iso": cur}, f"CERT_CURRENCY:{cur}|{src['from']}"


def _kind(metric: str | None, tag) -> tuple[str | None, str | None]:
    """(kind, reason) of a covenant figure (SIM-031). By the metric's name first; a name that is neither a ratio nor
    an amount word (FINANCE_COST, OPERATING_PROFIT, TOTAL_BORROWINGS) is an amount when the figure itself is
    printed with a currency ("£ 108.2"). A figure carrying explicit currency+scale metadata is never silently treated as
    a dimensionless ratio."""
    k = metric_kind(metric)
    if k == "ratio" and (tag.currency or tag.unit_scale) and not tag.percent:
        return None, f"CERT_KIND_CONFLICT:{metric}|figure:{tag.currency or tag.unit_scale}"
    if k:
        return k, None
    if tag.currency and not tag.percent:
        return "amount", f"CERT_KIND:amount|figure:{tag.currency}"
    return None, f"CERT_KIND_UNKNOWN:{metric}"


def _norm(s: str) -> str:
    return " ".join(s.split()).lower()


SUMMARY_MAX = 2000  # cov_dps_fact.str_value


def _summary(d: dict) -> str:
    """The fact summary as JSON that always parses: a long one shortens the certificate name, never cut mid-string."""
    s = json.dumps(d)
    if len(s) > SUMMARY_MAX:
        d = d | {"certificate_name": str(d.get("certificate_name") or "")[:200]}
        s = json.dumps(d)
    return s[:SUMMARY_MAX]


_BASIS = [
    ("CONSOLIDATED", re.compile(r"\bon\s+a\s+consolidated\s+basis\b|\bconsolidated\b", re.I)),
    ("STANDALONE", re.compile(r"\bstand[- ]?alone\b", re.I)),
]


def basis_of(page_text: str, line: str) -> tuple[str, str] | None:
    """The Group/Company basis a figure's own sentence states, with the printed phrase, or None. Only the sentence
    that holds the figure counts (Vital Energi p1: "the aggregate (on a consolidated basis) of the unrestricted ...
    Cash"); a title or a name elsewhere on the page ("For the SWS Financing Group", "Maithon Power Limited") is never
    read as a basis, and nothing is inferred from the issuer's name (batch 11)."""
    flat = " ".join((page_text or "").split())
    key = " ".join((line or "").split())[:40]
    at = flat.find(key) if key else -1
    if at < 0:
        return None
    start = max(flat.rfind(". ", 0, at), flat.rfind(" - ", 0, at), flat.rfind(" (a) ", 0, at), -1) + 1
    end = flat.find(". ", at + len(key))
    sentence = flat[start : end if end >= 0 else len(flat)]
    found = [(b, m.group(0)) for b, rx in _BASIS for m in [rx.search(sentence)] if m]
    return found[0] if len(found) == 1 else None


# Owner decision (Pembroke, 7 Dec 2026): the period a figure covers is read from its page, not only from the model.
# Quarter labels ("2Q-2025", "Q3 FY25" is not dated) are read as calendar quarters, a month and year ("Sep-25",
# "September 2025") as that month's end, and full dates as printed. A label that does not fit is not a period here.
_QUARTER = re.compile(r"(?<![A-Za-z0-9])(?:([1-4])Q|Q([1-4]))[\s'-]?((?:19|20)\d{2}|\d{2})(?![\d])", re.I)
# a two-digit year only when joined to the month ("Sep-25", "Sep'25"): "December 31," is a day, its year on the next
# line (Maithon p6), and "Mar 31, 2025" is a full date, not March 2031
_MONTH_YEAR = re.compile(
    r"(?<![A-Za-z0-9])((?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*)"
    r"(?:\.?\s?((?:19|20)\d{2})|[-'’]((?:19|20)?\d{2}))(?![\d])(?!,?\s*(?:19|20)\d{2})",
    re.I,
)


def _month_end(y: int, m: int) -> date:
    return (date(y + (m == 12), m % 12 + 1, 1)) - timedelta(days=1)


def period_ends(line: str) -> set[date]:
    """The period ends a line names, by the rules above (empty when it names none). Ambiguous numeric dates
    (e.g. '04/05/2025' where both day and month are <=12 and unequal) are skipped cleanly instead of guessed."""
    year = lambda s: int(s) if len(s) == 4 else 2000 + int(s)  # noqa: E731
    out = {_month_end(year(m[3]), 3 * int(m[1] or m[2])) for m in _QUARTER.finditer(line)}
    out |= {_month_end(year(m[2] or m[3]), mon) for m in _MONTH_YEAR.finditer(line) if (mon := periods._month(m[1]))}
    for rx, order in ((periods._D_MON_Y, "dmy"), (periods._MON_D_Y, "mdy")):
        for g in rx.findall(line):
            d, m, y = (g[0], g[1], g[2]) if order == "dmy" else (g[1], g[0], g[2])
            mon = int(m) if m.isdigit() else periods._month(m)
            try:
                out.add(date(int(y), mon, int(d))) if mon else None
            except ValueError:
                pass
    if not periods.has_ambiguous_numeric_date(line):
        for a, _sep, b, y in periods._NUMERIC.findall(line):
            try:
                ai, bi, yi = int(a), int(b), year(y)
                if 1 <= bi <= 12:
                    out.add(date(yi, bi, ai))
                elif 1 <= ai <= 12 and bi > 12:
                    out.add(date(yi, ai, bi))
            except ValueError:
                pass
    return out


_DATED_REFERENCE = re.compile(r"\bdated\b|\bagreement\b", re.I)  # "the Facility Agreement dated 20 December 2019"


def period_context(page_text: str, figure_line: str) -> tuple[dict | None, dict | None]:
    """(page heading, table header) periods for a figure: the heading is a period label among the page's first three
    lines; the header is the nearest period label at or above the figure's own line. Agreement dates are skipped."""
    heading, header, _ = period_check(page_text, figure_line)
    return heading, header


# a column header split over two lines (Southern Water p16/p20: "31 Mar 31 Mar ..." above "2020 2021 ... 2026*")
_DAY_MONTH = re.compile(
    r"(?<![\w])(\d{1,2})\s+((?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*)\.?(?![\w])", re.I
)
_YEAR_CELL = re.compile(r"(?<![\d.,])((?:19|20)\d{2})\*?(?![\d.,])")
# the cells of a table row, left to right: a printed number or an empty cell ("N/A", "-"); years are column labels
_CELL = re.compile(r"N/A|n/a|(?<![\w.])[-–](?![\w.])|\(?-?\d[\d,]*(?:\.\d+)?\)?%?")


def _split_header(lines: list[str], i: int) -> list[str] | None:
    """The column dates, left to right, of a header whose days and months are on line i and years on line i + 1."""
    days = [(d, m) for d, m in _DAY_MONTH.findall(lines[i]) if periods._month(m)]
    if len(days) < 2 or i + 1 >= len(lines):
        return None
    years = _YEAR_CELL.findall(lines[i + 1])
    if len(years) != len(days):
        return None
    try:
        return [date(int(y), periods._month(m), int(d)).isoformat() for (d, m), y in zip(days, years, strict=True)]
    except (ValueError, TypeError):
        return None


def column_period(figure_line: str, tag_index: int | None, columns: list[str]) -> str | None:
    """The column date of the figure: the row's cells are aligned to the dated columns from the right (threshold
    columns stand to the left of them). None when the row has fewer cells than columns or the figure is not in one."""
    if tag_index is None:
        return None
    cells = [c for c in _CELL.findall(figure_line) if not re.fullmatch(r"\(?(?:19|20)\d\d\)?", c)]
    numeric = [i for i, c in enumerate(cells) if any(ch.isdigit() for ch in c)]
    if len(cells) < len(columns) or tag_index >= len(numeric):
        return None
    col = numeric[tag_index] - (len(cells) - len(columns))
    return columns[col] if col >= 0 else None


def period_check(
    page_text: str, figure_line: str, tag_index: int | None = None
) -> tuple[dict | None, dict | None, str]:
    """period_context plus whether the check could run: "line_not_found" (the figure's line is not on its page),
    "no_period_label" (no label at or above it), or "labelled" (heading or header found). A split column header
    binds the figure to its own column: the header then carries "column" (that column's date)."""
    lines = page_text.splitlines()
    at = next((i for i, ln in enumerate(lines) if ln.strip()[:200] == figure_line), None)
    if at is None:
        return None, None, "line_not_found"
    found = []
    for i, ln in enumerate(lines[: at + 1]):
        cols = _split_header(lines, i) if i + 1 <= at else None
        if cols:
            text = f"{ln.strip()} / {lines[i + 1].strip()}"[:120]
            found.append({"line": i + 1, "text": text, "ends": sorted(set(cols)), "columns": cols})
        elif not _DATED_REFERENCE.search(ln) and (ends := period_ends(ln)):
            found.append({"line": i + 1, "text": ln.strip()[:120], "ends": sorted(e.isoformat() for e in ends)})
    first = [i for i, ln in enumerate(lines) if ln.strip()][:3]
    heading = next((f for f in found if f["line"] - 1 in first), None)
    header = found[-1] if found else None
    if header and header.get("columns"):
        header = header | {"column": column_period(figure_line, tag_index, header["columns"])}
    return heading, header, ("labelled" if found else "no_period_label")


def period_conflict(period: str | None, heading: dict | None, header: dict | None) -> str | None:
    """Why the figure's period is not settled by its page, or None. Its table header must name the period used, and
    a page heading must name a period the header also names (Pembroke: heading Sep-25, headers 2Q-2025 / 1Q-2025)."""
    if header is None:
        return None
    if header.get("column") and period and header["column"] != period:  # the figure's own column names another date
        return f"column:{header['column']}|header:{header['text'][:60]}|period:{period}"
    other_heading = heading if heading and heading["line"] != header["line"] else None
    if (period and period not in header["ends"]) or (
        other_heading and not set(other_heading["ends"]) & set(header["ends"])
    ):
        shown = f"|heading:{other_heading['text'][:80]}" if other_heading else ""
        return f"header:{header['text'][:80]}{shown}|period:{period}"
    return None


_GE_WORDS = re.compile(r"\b(minimum|at least|not less than|no less than|not lower than|no lower than|floor)\b", re.I)
_LE_WORDS = re.compile(
    r"\b(maximum|not exceed|not more than|no more than|not greater than|no greater than"
    r"|not higher than|no higher than|at most|ceiling)\b",
    re.I,
)


def printed_operator(line: str, raw: str) -> tuple[str, str] | None:
    """The operator a printed threshold's own words state, read just before the figure ("above the minimum required
    amount of GBP20,000,000": >=, "minimum"; "above" states the result, not the threshold), or None when the words name
    no direction or both (live runs of 13345e8: the model copied ">" from "above" on one run of two)."""
    at = (line or "").find(raw) if raw else -1
    if at < 0:
        return None
    before = line[max(0, at - 80) : at]
    ge, le = list(_GE_WORDS.finditer(before)), list(_LE_WORDS.finditer(before))
    if bool(ge) == bool(le):
        return None
    return (">=", ge[-1].group(1).lower()) if ge else ("<=", le[-1].group(1).lower())


def _sentence(raw: str, quote: str) -> str:
    """The whole sentence of the page that holds the quote (Vital Energi: the model quoted "(Financial covenants) are
    met ..." without "The financial covenants set out in Clause 14.23"), or the quote when it is not found as written.
    A sentence starts after a full stop, colon or semicolon, or at a line that does not continue the line above it
    (that line ends with a stop, or this one starts with a capital or a bracket)."""
    lines = [" ".join(x.split()) for x in (raw or "").splitlines() if x.strip()]
    starts, pos = [], 0
    for ln in lines:
        starts.append(pos)
        pos += len(ln) + 1
    flat, q = " ".join(lines), " ".join((quote or "").split())
    i = flat.find(q) if q else -1
    if i < 0:
        return quote
    k = max(n for n, st in enumerate(starts) if st <= i)
    while k > 0 and lines[k][:1].islower() and not lines[k - 1].endswith((".", ";", ":")):
        k -= 1  # a sentence continued from the line above
    start = starts[k]
    cut = max(flat.rfind(". ", start, i), flat.rfind(": ", start, i), flat.rfind("; ", start, i))
    start = cut + 2 if cut >= 0 else start
    stop = flat.find(". ", i + len(q))
    stop = stop + 1 if 0 <= stop <= i + len(q) + 300 else i + len(q)
    return flat[start:stop].strip()


def _tag_at(pages, tags) -> dict[tuple[int, int, int], object]:
    """(page, line index, offset in the line) -> the number tag financials.tag_pages gave that printed number (it
    numbers each page's matches in order, years left out)."""
    out = {}
    for p in pages:
        k = 0
        for i, line in enumerate((p.text or "").splitlines()):
            for m in financials._NUM.finditer(line):
                if re.fullmatch(r"\(?(?:19|20)\d\d\)?", m.group(0)):
                    continue
                k += 1
                if (t := tags.get(f"p{p.number}n{k}")) is not None:
                    out[(p.number, i, m.start())] = t
    return out


_TABLE_LEVEL = {"default": "default", "trigger": "trigger", "lock_up": "lock_up"}  # the prompt's threshold_level
# a held row whose columns cannot be told apart (tables.read_page / classify_structured_grid)
_COLUMN_HELD = ("CELL_UNPLACED", "TWO_CELLS_ONE_COLUMN", "CELL_SPANS_COLUMNS", "TABLE_COLUMN_AMBIGUOUS")


def geotable_enabled() -> bool:
    """DPS_CERT_GEOTABLE (default on): the two-tier table reader with column provenance (V3 7.4). Off: the
    per-character reader on every digital page, as before."""
    return os.environ.get("DPS_CERT_GEOTABLE", "1").strip().lower() not in ("0", "false", "no", "off")


def _cell(row, f) -> dict:
    """Where a table figure was read: (table_id, row_idx, col_idx, column_header, column_x_range)."""
    return {"table_id": f.table_id, "row_idx": f.row_idx, "col_idx": f.col_idx, "column_header": f.column,
            "column_x_range": list(f.column_x) if f.column_x else None, "tier": row.tier}  # fmt: skip


def _cell_reason(cell: dict) -> str:
    x = cell["column_x_range"]
    xs = f"{x[0]:.1f}-{x[1]:.1f}" if x else "none"
    return (f"TABLE_CELL:{cell['table_id']}|r{cell['row_idx']}|c{cell['col_idx']}|{cell['tier']}|x:{xs}"
            f"|{(cell['column_header'] or '')[:40]}")  # fmt: skip


def _table_entries(trows, tag_at, cells: bool = False) -> tuple[list[tuple[dict, object]], list[tuple], list[str]]:
    """Table rows as figure entries in the model answer's shape (cited by tag), the extra printed levels of each row
    (lock-up and trigger beside the default), and why a figure was not taken. With `cells`, each entry and level
    also carries its cell provenance (_cell)."""
    entries, extra, skipped = [], [], []
    for row in trows:
        info = {"page": row.page, "line": row.line_no + 1, "label": row.label, "held": row.held,
                "metric": metrics.canonical(row.label) or None}  # fmt: skip

        def tag_of(f, row=row):
            t = tag_at.get((row.page, f.line_no, f.start))
            if t is None or t.raw != f.raw:
                skipped.append(f"TABLE_TAG_NOT_FOUND:p{row.page}:{f.raw}")
                return None
            return t

        thr = [f for f in row.figures if f.role == "threshold"]
        main = next((f for f in thr if f.level == "default"), thr[0] if thr else None)
        mt = tag_of(main) if main else None
        used_main = False
        for f in (f for f in row.figures if f.role == "actual"):
            t = tag_of(f)
            if t is None:
                continue
            used_main = used_main or mt is not None
            r = {"name": row.label, "value_tag": t.tag, "period_end": f.period,
                 "projected": False, "numerator_tags": [], "denominator_tags": [], "stated_result": "not_stated",
                 "threshold_tag": mt.tag if mt else None, "threshold_operator": main.operator if mt else None,
                 "threshold_level": _TABLE_LEVEL.get(main.level) if mt else None,
                 "_table": info | {"column": f.column, "op_source": main.op_source if mt else None}
                 | ({"cell": _cell(row, f)} if cells else {})
                 | ({"threshold_cell": _cell(row, main)} if cells and mt else {})}  # fmt: skip
            entries.append((r, t))
        period = next((f.period for f in row.figures if f.role == "actual" and f.period), None)
        for f in thr:
            if f is main and used_main:
                continue  # printed through its figure's entry
            if (t := tag_of(f)) is not None:
                extra.append((f, t, info | ({"cell": _cell(row, f)} if cells else {}), period))
    return entries, extra, skipped


PROVEN_OP_SOURCES = ("printed", "words", "header_words")  # the page itself states the direction (tables.op_source)


def _level_state(words, src) -> str:
    """A printed level is GROUNDED only when the page proves its operator: the threshold's own words (`words`) or a
    table source that reads the direction from the page (PROVEN_OP_SOURCES). An operator from the row's level order,
    the metric's convention, the model, or none at all is confirmed by a person (holdout adjudication 11 Dec 2026: a
    model-given operator on a certificate level was accepted)."""
    return "GROUNDED" if words or src in PROVEN_OP_SOURCES else "NEEDS_CONFIRMATION"


# the sub-clause number that opens a printed level's quote: "1.4 (a)", "1.4", "7.11(a)(ii)", "14 (b)"
_SUB = r"\s*\([a-z0-9]{1,4}\)"
_LEAD_CLAUSE = re.compile(rf"^\s*(\d+(?:\.\d+)+(?:{_SUB})*|\d+{_SUB}(?:{_SUB})*)(?=\s+[A-Za-z(])")


_SECTION_HEAD = re.compile(r"^\s*(schedule|part|annex(?:ure)?|appendix)\s+([0-9]{1,3}|[IVXLC]{1,6}|[A-Z])\b",
                           re.I)  # fmt: skip


def enclosing_section(raw_page: dict, page: int, line: str) -> str | None:
    """The Schedule / Part / Annex / Appendix heading the line sits under: the last such heading on an earlier line of
    the same page or on an earlier page ("Schedule 2"), or None. A printed level's clause is read inside it."""
    found = None
    target = " ".join((line or "").split())
    for n in sorted(p for p in raw_page if p <= page):
        for ln in (raw_page.get(n) or "").splitlines():
            if n == page and target and target in " ".join(ln.split()):
                return found
            m = _SECTION_HEAD.match(ln)
            if m:
                found = f"{m.group(1).title()} {m.group(2).upper()}"
    return found


def _printed_level(stated, op, op_reason, level, metric, period, name, of_tag, lane, state="GROUNDED",
                   section: str | None = None) -> dict:  # fmt: skip
    """The threshold the certificate prints for a covenant, as its own cited fact: review evidence only, never tested.
    Its value is stored as a number ("threshold"); reconcile.critical skips the printed_level kind, so it never holds
    or approves a job, and the bridge never sends it as a covenant row.

    Review evidence is never accepted on its own (holdout adjudication 11 Dec 2026): the state is always
    NEEDS_CONFIRMATION; whether the page proves the operator (`state` from _level_state) is kept as a reason. The
    clause is the enclosing section plus the leading sub-clause ("Schedule 2 1.4(a)")."""
    p_val = _plain(stated.value)
    lead = _LEAD_CLAUSE.match(stated.line or "")
    if lead and (stated.line or "").strip().startswith(stated.raw or "\0"):
        lead = None  # the line opens with the level's own figure ("3.50 times EBITDA"), not a clause number
    sub = re.sub(r"\s+", "", lead.group(1)) if lead else None  # "1.4 (a) The Leverage Ratio ..." -> 1.4(a)
    clause = f"{section} {sub}" if section and sub else (sub or section)
    return {
        "kind": "PRINTED_LEVEL",
        "clause": clause,
        "metric": metric,
        "operator": op,
        "value": p_val,
        "threshold": p_val,
        "as_of_date": period,
        "page": stated.page,
        "quote": stated.line,
        "state": "NEEDS_CONFIRMATION",
        "reasons": [
            f"CERT_PRINTED_THRESHOLD:{op or ''}{p_val}",
            f"VALUE_RAW:{stated.raw}",
            f"TAGS:{stated.tag}",
            op_reason,
            "OPERATOR_PROVEN" if state == "GROUNDED" else "OPERATOR_UNPROVEN",
            f"THRESHOLD_LEVEL:{level or 'unstated'}",
            "REVIEW_ONLY",
        ],  # fmt: skip
        "lane": lane,
        "summary": _summary({"certificate_name": name, "printed_level_of": of_tag}),
    }


def _reference_date(as_of_hint, res, raw_page) -> str | None:
    """The date that splits a table's dated columns into actual and projected: the requested period, else the
    certificate's test date as the model read it, else the one period named in page 1's first three lines."""
    if _iso(as_of_hint) or _iso(res.get("test_date")):
        return _iso(as_of_hint) or _iso(res.get("test_date"))
    first = [x for x in (raw_page.get(1) or "").splitlines() if x.strip()][:3]
    ends = {e for ln in first if not _DATED_REFERENCE.search(ln) for e in period_ends(ln)}
    return next(iter(ends)).isoformat() if len(ends) == 1 else None


_REPORTED_RATIO_NAME = re.compile(
    r"\b(?:leverage\s+ratio|interest\s+cover(?:age)?(?:\s+ratio)?|debt\s+service\s+cover(?:age)?(?:\s+ratio)?"
    r"|dscr|icr|pmicr|gearing|loan\s+to\s+value|ltv|security\s+cover|asset\s+cover)\b",
    re.I,
)
_REPORTED_RATIO_VAL = re.compile(r"\d+(?:\.\d+)?\s*(?:x\b|times\b|:\s*1\b)", re.I)
_RATIO_THRESHOLD_CTX = re.compile(
    r"\b(?:not\s+exceed|no\s+more\s+than|maximum|minimum|at\s+least|required|threshold|covenant\s+level|"
    r"default\s+level|trigger\s+level|lock[- ]?up)\b|<=|>=|<|>",
    re.I,
)


def _uncited_ratio_lines(raw_page: dict[int, str], tags: dict, cited_tags: set[str]) -> list[str]:
    """Printed reported ratio values ('Leverage Ratio ... was: 0.2x') not among cited observation tags."""
    by_page_line: dict[tuple[int, str], list] = {}
    for t in tags.values():
        by_page_line.setdefault((t.page, t.line), []).append(t)
    missed = []
    for pno, text in raw_page.items():
        for raw_line in (text or "").splitlines():
            line = raw_line.strip()
            if not _REPORTED_RATIO_NAME.search(line) or not _REPORTED_RATIO_VAL.search(line):
                continue
            if _RATIO_THRESHOLD_CTX.search(line):
                continue
            line_tags = by_page_line.get((pno, line[:200]), [])
            if any(t.tag in cited_tags for t in line_tags):
                continue
            if not line_tags or any(
                _REPORTED_RATIO_VAL.search(line[m.start() : min(len(line), m.end() + 8)])
                for t in line_tags
                for m in [re.search(re.escape(t.raw), line)]
                if m
            ):
                missed.append(f"p{pno}:{line[:60]}")
    return missed


_FORWARD_COVENANT = re.compile(
    r"\bnext\s+\d+\s+months?\b|\bforward[- ]?looking\b|\bprojected\s+(?:icr|interest\s+cover|dscr|leverage)\b",
    re.I,
)
_FORMULA_PAIR = re.compile(
    r"=\s*(?P<lhs>[^=\n/]{2,90}?)\s*/\s*(?P<rhs>[^=\n]{2,90}?)"
    r"(?:\s*\([^)\n]{1,60}\))?\s*(?:\r?\n\s*)?=\s*(?P<a1>[^/\n]{2,40}?)\s*/\s*(?P<a2>[^\n]{2,40})",
    re.I,
)
_THRESHOLD_OR_HEADER_AMT = re.compile(
    r"\b(?:minimum\s+required|not\s+(?:less|more)\s+than|at\s+least|not\s+exceed|nominal\s+value|"
    r"principal\s+amount\s+of|bonds?\s+\d{4}|\bISIN\b|facility\s+agreement|loan\s+agreement|senior\s+secured\s+)"
    r"|above\s+the\s+minimum|below\s+the\s+maximum|<=|>=|<|>",
    re.I,
)


def _match_formula_tag(expr: str, page: int, tags: dict):
    """Find the currency-amount tag on `page` whose raw text matches a formula term like '£415.6m' or '£2,564.5m'."""
    want = " ".join(expr.strip().split()).rstrip(".,;)")
    if not want:
        return None
    for t in tags.values():
        if t.page == page and (t.raw == want or want.startswith(t.raw) or t.raw in want):
            if t.currency or t.unit_scale:
                return t
    return None


def _expand_formula_components(
    raw_page: dict[int, str],
    tags: dict,
    rows: list[tuple[dict, object]],
    default_period: str | None,
) -> list[tuple[dict, object]]:
    """Add missing named numerator/denominator currency amounts from computation lines ('= NameA / NameB = £X / £Y')
    on certificate pages 1-3 and from ratio rows' cited numerator/denominator tags (A-06)."""
    have = {t.tag for _, t in rows}
    extra: list[tuple[dict, object]] = []
    # 1. Deterministic computation pairs in text on pages 1-3 (if model skipped numerator/denominator tags)
    for pno in sorted(p for p in raw_page if 1 <= p <= 3):
        txt = raw_page[pno] or ""
        for m in _FORMULA_PAIR.finditer(txt):
            lhs = re.sub(r"\s*\([^)]*\)\s*$", "", " ".join(m.group("lhs").split())).strip()
            rhs = re.sub(r"\s*\([^)]*\)\s*$", "", " ".join(m.group("rhs").split())).strip()
            t1 = _match_formula_tag(m.group("a1"), pno, tags)
            t2 = _match_formula_tag(m.group("a2"), pno, tags)
            for name, tg in ((lhs, t1), (rhs, t2)):
                if tg is not None and tg.tag not in have and name:
                    have.add(tg.tag)
                    extra.append(({"name": name, "period_end": default_period, "projected": False}, tg))
    # 2. Expand single numerator/denominator currency tags cited by model ratio rows
    for r, _ in list(rows):
        parts = [p.strip() for p in re.split(r"\s*/\s*", str(r.get("name") or "")) if p.strip()]
        p_end = _iso(r.get("period_end")) or default_period
        for idx, key in enumerate(("numerator_tags", "denominator_tags")):
            cites = [tags.get(_t(str(c).lstrip("-"))) for c in (r.get(key) or [])]
            cites = [t for t in cites if t is not None and (t.currency or t.unit_scale)]
            if len(cites) == 1 and cites[0].tag not in have:
                side = "Numerator" if idx == 0 else "Denominator"
                comp_name = parts[idx] if len(parts) == 2 else f"{r.get('name', 'Ratio')} {side}"
                have.add(cites[0].tag)
                extra.append(({"name": comp_name, "period_end": p_end, "projected": False}, cites[0]))
    return extra


def _uncited_amount_lines(raw_page: dict[int, str], tags: dict, covered_tags: set[str]) -> list[str]:
    """Currency amounts on certificate pages 1-3 neither extracted nor clearly threshold/header text (A-06)."""
    missed: list[str] = []
    for t in tags.values():
        if not (1 <= t.page <= 3) or not t.currency or t.percent:
            continue
        if t.tag in covered_tags:
            continue
        if _THRESHOLD_OR_HEADER_AMT.search(t.line or ""):
            continue
        missed.append(f"p{t.page}:{t.raw}")
    return missed


@tracing.traced("certificate: read reported figures")
def extract(client, pages, as_of_hint: str | None = None, path: str | None = None,
            udr_tables=None) -> tuple[list[dict], dict]:  # fmt: skip
    """Observation items for the reported figures, certification items for the confirmations, and a summary whose
    `complete` / `incomplete_reasons` say whether the certificate could be read. With the PDF's `path`, covenant
    tables are also read row by row from the page (dps.parsing.tables): each figure with its column. With
    DPS_CERT_GEOTABLE on, Parser V1's tables (`udr_tables`, udr.v2 Table objects, when the caller has them) are read
    first (tier 1) and the per-character reader runs only on the other pages (tier 2); every table figure carries its
    cell (table, row, column, header, x range), and a figure whose column is not settled goes to review."""
    numbers = [p.number for p in pages if (p.text or "").strip()]
    ocr = {p.number for p in pages if any(str(n).startswith("OCR:") for n in p.notes)}  # ocr_certificate.read_scanned
    text, tags, _ = financials.tag_pages(pages, numbers)
    user = f"EXPECTED PERIOD END: {as_of_hint}\n\n" if as_of_hint else ""
    res, meta = client.call(SYSTEM, user + "DOCUMENT:\n" + text, max_tokens=8000)
    page_text = {p.number: _norm(p.text or "") for p in pages}
    raw_page = {p.number: p.text or "" for p in pages}
    # the certificate's own period statements: periods named in the first three lines of any of its pages
    # (Vital Energi p1 "Calculations - Year ending June 2025" covers the figures on p2, which print no period)
    doc_periods = {
        e.isoformat()
        for t in raw_page.values()
        for ln in [x for x in t.splitlines() if x.strip()][:3]
        if not _DATED_REFERENCE.search(ln)
        for e in period_ends(ln)
    }
    items, projected, rows, unbound = [], 0, [], []
    test_headers: dict[str, tuple[int, str]] = {}  # period -> (page, the header line that states it)
    for r in res.get("ratios") or []:
        if r.get("projected") and not _FORWARD_COVENANT.search(str(r.get("name") or "")):
            projected += 1
            continue
        tag = tags.get(_t(r.get("value_tag")))
        if tag is None:
            name = str(r.get("name") or "").strip()
            if name:
                unbound.append(name[:60])
            continue
        rows.append((r, tag))
    default_period = _iso(res.get("test_date")) or as_of_hint
    rows.extend(_expand_formula_components(raw_page, tags, rows, default_period))
    # covenant tables read row by row from the page (dps.parsing.tables): each figure with its column. A figure the
    # model also cited (the same tag) is one entry: the row's label, column period and printed threshold, with the
    # model's recompute tags and stated result
    reader: dict = {"rows": 0, "figures": 0, "levels": 0, "held": [], "skipped": [], "merged": 0, "error": None}
    extra_levels: list[tuple] = []
    geo = geotable_enabled()
    ambiguous: set[str] = set()  # tags of printed values whose table column is not settled
    if path and str(path).lower().endswith(".pdf"):
        ref = _reference_date(as_of_hint, res, raw_page)
        digital = [p.number for p in pages if p.kind == "DIGITAL" and p.number not in ocr and (p.text or "").strip()]
        try:
            if geo:
                trows, reader["tiers"] = tables.read_tiers(str(path), digital, ref, raw_page, udr_tables, MAX_PAGES)
            else:
                trows = tables.read(str(path), digital, ref, texts=raw_page)
        except Exception as e:  # noqa: BLE001 - the model's figures still stand; the summary says why
            trows, reader["error"] = [], f"{type(e).__name__}: {e}"[:200]
        tag_at = _tag_at(pages, tags)
        entries, extra_levels, reader["skipped"] = _table_entries(trows, tag_at, cells=geo)
        if geo:
            ambiguous = {t.tag for row in trows for li, st in row.ambiguous if (t := tag_at.get((row.page, li, st)))}
        reader |= {"rows": len(trows), "figures": len(entries), "levels": len(extra_levels), "reference_date": ref,
                   "held": [f"p{t.page}l{t.line_no + 1}:{t.label[:60]}:{t.held}" for t in trows if t.held]}  # fmt: skip
        at = {tag.tag: i for i, (_, tag) in enumerate(rows)}
        for r_t, t in entries:
            i = at.get(t.tag)
            if i is None:
                rows.append((r_t, t))
                continue
            r_m = rows[i][0]
            merged = r_t | {k: r_m[k] for k in ("numerator_tags", "denominator_tags", "stated_result") if r_m.get(k)}
            merged["_table"] = r_t["_table"] | {"model_period": _iso(r_m.get("period_end")), "merged": True}
            rows[i] = (merged, t)
            reader["merged"] += 1
    rows.sort(key=lambda rt: rt[1].page in ocr)  # figures from the text layer first, OCR'd image figures after
    printed_seen: set[tuple] = set()  # (threshold tag, period): one printed-level fact each
    for r, tag in rows:
        tab = r.get("_table")
        # a table figure's period is its column's date; a held one (a cell spanning columns) gets none, not the hint
        period = _iso(r.get("period_end")) or (None if tab else as_of_hint)
        reasons, review = ["CERT_REPORTED", f"VALUE_RAW:{tag.raw}", f"TAGS:{tag.tag}"], False
        if tag.page in ocr:  # read by OCR from an image: never accepted without a reviewer (decimals get lost)
            reasons.append("CERT_VALUE_FROM_OCR")
            review = True
        if r.get("name"):
            reasons.append(f"CERT_NAME:{_name(str(r['name']), tags)[:80]}")
        if tab:
            reasons += [f"TABLE_ROW:{tab['page']}:{tab['line']}:{tab['label'][:60]}",
                        f"TABLE_COLUMN:actual:{tab['column']}"]  # fmt: skip
            if tab.get("merged"):
                reasons.append("TABLE_SAME_FIGURE_AS_MODEL" + (f"|model_period:{tab['model_period']}"
                               if tab.get("model_period") not in (None, period) else ""))  # fmt: skip
            if tab.get("held"):
                reasons.append(f"CERT_TABLE_HELD:{tab['held']}")  # the row's columns are not settled: a person decides
                review = True
            if tab.get("cell"):
                reasons.append(_cell_reason(tab["cell"]))
            if geo and str(tab.get("held") or "").startswith(_COLUMN_HELD):
                ambiguous.add(tag.tag)
        if tag.tag in ambiguous:  # printed under no single column header: never given to Actual, Trigger or Lock-up
            reasons.append("TABLE_COLUMN_AMBIGUOUS")
            review = True
        num, den = _terms(r.get("numerator_tags"), tags), _terms(r.get("denominator_tags"), tags)
        recomp = None  # both values kept for the reviewer: the printed figure and its recomputation
        if num and den:
            ok, got = recompute(num, den, tag.value, tag.raw, tag.percent)
            recomp = {"printed": tag.raw, "computed": None if got is None else _plain(round(got, 6)),
                      "agreement": "mismatch" if not ok else ("exact" if got == tag.value else "rounded")}  # fmt: skip
            reasons.append("CERT_RECOMPUTED" if ok else f"CERT_RECOMPUTE_MISMATCH:{got and round(got, 4)}!={tag.raw}")
            review |= not ok
            if ok and got != tag.value:
                # owner decision (7 Dec 2026, rounding policy: conservative): a printed ratio that its own workings
                # give only within the printed rounding (Maithon p8 2.60 from 3,443.82 / 1,326.85 = 2.5955) goes to a
                # reviewer; only an exact recompute is accepted as is
                reasons.append(f"CERT_RECOMPUTE_ROUNDED:{_plain(round(got, 6))}|{tag.raw}")
                review = True
        if not period:  # a figure needs its period; CTS tests it against the threshold in force then
            reasons.append("CERT_PERIOD_UNKNOWN")
            review = True
        if tag.percent:
            reasons.append("CERT_PERCENT")
        # the figure's own unit ('£43.7m', '500 crore') or the page's header scale ('(₹ in crores)')
        # SIM-030: no page-wide scale from the first 1500 characters: the unit header governing the figure's table or
        # section (Vital p2 "£'000" at character 1610; Maithon p8 one "( in crores)" per computation section)
        hdr_scale = (tag.header or {}).get("scale")
        unit = tag.unit_scale or (hdr_scale if hdr_scale not in (None, "UNITS") else None)
        value, scale_name = tag.value, None
        # the figure's metric: its table row's, else its own printed name
        raw_name = _name(str(r.get("name") or ""), tags)
        m = (tab or {}).get("metric") or metrics.canonical(raw_name or None)
        if m and "AGGREGATE_NET_ASSETS" in m and "TURNOVER" in m:
            m = "GUARANTOR_ASSET_AND_TURNOVER_COVER"
        kind, kind_why = _kind(m, tag) if m else (None, None)
        if kind_why:
            reasons.append(kind_why)
            review |= kind is None  # typed evidence settles the kind; with none, the reviewer decides
        currency, cur_src = None, None
        if kind == "amount" and not tag.percent:
            scale_name = unit or "UNITS"
            value = tag.value * financials.SCALE_FACTOR[scale_name]
            if unit:
                reasons.append(f"CERT_SCALE:{scale_name}")
                h = tag.header or {}
                reasons.append(
                    "CERT_SCALE_FROM:figure"
                    if tag.unit_scale
                    else f"CERT_SCALE_FROM:header:p{tag.page}l{h.get('line')}:{(h.get('text') or '')[:40]}"
                )
            currency, cur_src, why = _currency(tag)
            reasons.append(why)
            review |= currency is None  # missing or conflicting: the reviewer decides, nothing is assumed
        elif m and kind is None and (unit or tag.currency) and not tag.percent:
            # neither a ratio nor an amount by its name, on a page or with a unit that scales amounts
            reasons.append(f"CERT_SCALE_UNCERTAIN:{m}|{unit or tag.currency}")
            review = True
        # owner decision (Pembroke): a period the page does not settle is flagged; the figure stays visible
        same_line = sorted((t for t in tags.values() if t.page == tag.page and t.line == tag.line),
                           key=lambda t: int(t.tag.rsplit("n", 1)[1]))  # fmt: skip
        idx = next((i for i, t in enumerate(same_line) if t.tag == tag.tag), None)
        heading, header, located = period_check(raw_page.get(tag.page, ""), tag.line, idx)
        why_period = period_conflict(period, heading, header) if m else None
        if m and header and period and not why_period:
            test_headers.setdefault(period, (tag.page, " ".join(str(header.get("text") or "").split())))
        # owner instruction (7 Dec): a period the source does not back (only the model's) is confirmed by a reviewer
        # (Southern Water before its split headers were read)
        unverified = bool(m) and not why_period and located != "labelled"
        if unverified and period in doc_periods:  # elsewhere in the certificate: a page heading names this period
            unverified, located = False, "document_heading"
        if m and not why_period:  # a check that ran and passed is told apart from one that could not run
            how = {"labelled": "passed:column" if (header or {}).get("column") else "passed",
                   "document_heading": "passed:document_heading"}.get(located)  # fmt: skip
            reasons.append(f"CERT_PERIOD_CHECK:{how}" if how else f"CERT_PERIOD_UNVERIFIED:{located}|period:{period}")
        if unverified:
            review = True
        if why_period:
            reasons.append(f"CERT_PERIOD_CONFLICT:{why_period}"[:200])
            review = True
        stated = tags.get(_t(r.get("threshold_tag")))
        stated_basis = basis_of(raw_page.get(tag.page, ""), tag.line)
        reasons.append(f"BASIS_FROM_SOURCE:{stated_basis[0]}:p{tag.page}:{stated_basis[1]}" if stated_basis
                       else "BASIS_NOT_STATED")  # fmt: skip
        items.append(
            {
                "kind": "OBSERVATION",
                "metric": m,
                "value": _plain(value),
                "scale": scale_name,
                "currency": currency,
                "as_of_date": period,
                "page": tag.page,
                "quote": tag.line,
                "state": "NEEDS_CONFIRMATION" if review else "GROUNDED",
                "reasons": reasons,
                "lane": "ocr" if tag.page in ocr else "text",
                "summary": _summary(
                    # first: the row's place. Southern Water prints the same Class A ICR row, word for word, on p16
                    # and p17; the worker keys an item by its text and the summary's first 300 characters, so
                    # without it the two cited figures became one fact (live run of 16c186a)
                    ({"table_row": f"p{tab['page']}l{tab['line']}"} if tab else {})
                    | ({"table_cell": tab["cell"]} if tab and tab.get("cell") else {})
                    | {
                        "certificate_name": _name(str(r["name"]), tags) if r.get("name") else r.get("name"),
                        "entity": res.get("entity"),
                    }
                    | ({"recompute": recomp} if recomp else {})
                    | ({"basis": stated_basis[0]} if stated_basis else {})
                    | ({"currency": cur_src} if cur_src else {})
                    | ({"period_header": header} if header else {})
                    | ({"page_heading": heading} if heading else {})
                    | (
                        {"stated_result": r["stated_result"]}
                        if r.get("stated_result") not in (None, "not_stated")
                        else {}
                    )
                ),  # fmt: skip
            }
        )
        pk = (stated.tag, period) if stated else None
        if pk and pk not in printed_seen:
            # the threshold the certificate prints for this figure, as its own cited fact (Vital Energi p1 "the
            # minimum required amount of GBP20,000,000"): review evidence only, never tested by DPS
            printed_seen.add(pk)
            words = printed_operator(stated.line, stated.raw)
            p_op = words[0] if words else (r.get("threshold_operator") or None)
            src = (tab or {}).get("op_source") if p_op else None
            why = (f"OPERATOR_FROM_WORDS:{words[1]}" if words else f"OPERATOR_FROM_TABLE:{src}" if src
                   else "OPERATOR_FROM_MODEL" if p_op else "OPERATOR_NOT_STATED")  # fmt: skip
            # the metric: the table's, else the observation's own (m); a level without one is incomplete evidence
            level = _printed_level(stated, p_op, why, r.get("threshold_level"), (tab or {}).get("metric") or m,
                                   period, r.get("name"), tag.tag, "ocr" if stated.page in ocr else "text",
                                   _level_state(words, src),
                                   enclosing_section(raw_page, stated.page, stated.line))  # fmt: skip
            if (tab or {}).get("threshold_cell"):
                level["reasons"].append(_cell_reason(tab["threshold_cell"]))
                level["summary"] = _summary(json.loads(level["summary"]) | {"table_cell": tab["threshold_cell"]})
            items.append(level)
    for f, stated, info, period in extra_levels:  # a table row's other printed levels (lock-up, trigger)
        pk = (stated.tag, period)
        if pk in printed_seen:
            continue
        printed_seen.add(pk)
        words = printed_operator(stated.line, stated.raw)
        p_op = words[0] if words else f.operator
        why = (f"OPERATOR_FROM_WORDS:{words[1]}" if words else f"OPERATOR_FROM_TABLE:{f.op_source}" if p_op
               else "OPERATOR_NOT_STATED")  # fmt: skip
        item = _printed_level(stated, p_op, why, _TABLE_LEVEL.get(f.level), info["metric"], period, info["label"],
                              None, "text", _level_state(words, f.op_source if p_op else None),
                              enclosing_section(raw_page, stated.page, stated.line))  # fmt: skip
        item["reasons"] += [f"TABLE_ROW:{info['page']}:{info['line']}:{info['label'][:60]}",
                            f"TABLE_COLUMN:threshold:{f.column}"]  # fmt: skip
        if info.get("cell"):
            item["reasons"].append(_cell_reason(info["cell"]))
            item["summary"] = _summary(json.loads(item["summary"]) | {"table_cell": info["cell"]})
        items.append(item)
    test_date = max((p for p in {_iso(r.get("period_end")) for r, _ in rows} if p),
                    default=None) or _iso(res.get("test_date")) or as_of_hint  # fmt: skip
    attention = []
    seen_stmts: set[tuple[str, int, str]] = set()
    for s in res.get("statements") or []:
        kind, quote = str(s.get("type") or ""), " ".join(str(s.get("quote") or "").split())
        page = next((n for n, t in page_text.items() if quote and _norm(quote) in t), None)
        if page is None:
            continue  # a confirmation is kept only with its exact words on a page
        full_quote = _sentence(raw_page.get(page, ""), quote)
        bad = kind in ("DEFAULT_OUTSTANDING", "TRIGGER_OUTSTANDING", "COVENANTS_NOT_COMPLIED")
        mapped = kind
        reasons_stmt = [f"CERT_STATEMENT:{kind}"]
        if (
            not bad
            and kind in ("NO_DEFAULT", "COVENANTS_COMPLIED")
            and _BREACH_PHRASE.search(full_quote)
            and not _NEG_ASSURANCE.search(full_quote)
        ):
            # False-pass guard (Maithon E2E): model labeled "Company is not in compliance..." as COVENANTS_COMPLIED
            bad = True
            mapped = "COVENANTS_NOT_COMPLIED" if kind == "COVENANTS_COMPLIED" else "DEFAULT_OUTSTANDING"
            reasons_stmt = [f"CERT_STATEMENT:{mapped}", f"CERT_STATEMENT_WORDING_CONTRADICTED:{kind}"]
            attention.append(mapped)
        else:
            attention += [kind] if bad else []
        stmt_key = (mapped, page, _norm(full_quote))
        if stmt_key in seen_stmts:
            continue
        seen_stmts.add(stmt_key)
        items.append(
            {
                # a reported default, trigger event or non-compliance is critical evidence (an observation) that a
                # checker confirms (Southern Water Sep 2024: the certificate reports a Trigger Event outstanding)
                "kind": "OBSERVATION" if bad else "CERTIFICATION",
                "clause": "CERTIFICATE",
                "page": page,
                "quote": full_quote,  # the whole sentence, not the model's fragment
                "as_of_date": test_date,
                "state": "NEEDS_CONFIRMATION" if bad else "GROUNDED",
                "reasons": reasons_stmt,
                "summary": mapped,
            }
        )
    if test_date in test_headers:  # the test date as a fact, cited from the header line that states it
        pg, line = test_headers[test_date]
        items.append({"kind": "CERTIFICATION", "clause": "CERTIFICATE", "page": pg, "quote": line,
                      "as_of_date": test_date, "state": "GROUNDED", "reasons": [f"CERT_TEST_DATE:{test_date}"],
                      "summary": "TEST_DATE"})  # fmt: skip
    incomplete = [] if test_date else ["CERT_TEST_DATE_UNKNOWN"]
    if unbound:
        incomplete.append(f"CERT_UNBOUND_FIGURE:{','.join(unbound[:5])}")
    missed_ratios = _uncited_ratio_lines(raw_page, tags, {tag.tag for _, tag in rows})
    if missed_ratios:
        incomplete.append(f"CERT_UNREAD_RATIOS:{','.join(missed_ratios[:5])}")
    covered_tags = (
        {tag.tag for _, tag in rows}
        | {t.tag for pk in printed_seen if (t := tags.get(pk[0]))}
        | {
            _t(str(c).lstrip("-"))
            for r, _ in rows
            for k in ("numerator_tags", "denominator_tags")
            for c in (r.get(k) or [])
        }
    )
    missed_amts = _uncited_amount_lines(raw_page, tags, covered_tags)
    if missed_amts:
        incomplete.append(f"CERT_AMOUNT_NOT_EXTRACTED:{','.join(missed_amts[:6])}")
    summary = {
        "complete": not incomplete,
        "incomplete_reasons": incomplete,
        "items_needing_confirmation": sum(1 for i in items if i["state"] != "GROUNDED"),
        "certificate": {
            "test_date": test_date,
            "reported": len(rows),
            "projected_not_written": projected,
            "attention": attention,
            "entity": res.get("entity"),
        },
        "table_reader": reader,
        "model_answer": res,  # kept in the attempt's items.json for audit
        "provenance": {"certificate_call": {k: meta.get(k) for k in ("model", "seconds", "finish_reason")}},
    }
    return items, summary
