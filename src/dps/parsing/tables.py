"""Deterministic reading of covenant tables in compliance certificates (8 Dec 2026).

rc4 measured by independent keys: certificates print most covenant figures in tables (Southern Water: 3 of 42 key
facts found, Maithon 2 of 14). The model named a figure by its tag but lost which column it sat in. This module reads
rows and columns from the page itself, with no model:

1. Words and their x positions come from the PDF text layer (pypdfium2: one character box per character of the
   page text, so every number keeps the line and offset that financials.tag_pages tags).
2. A column header is a short line of column words: dated columns ("31 Mar" over "2020", "December 31," over
   "2024") and threshold-level columns ("Trigger", "Default", "Lock-up", "Requirement as per Trust Deed",
   "Minimum", "Maximum"), with continuation lines under it ("per Trust Deed", "£m").
3. Each line below is a row. Each cell is placed in the column whose header spans it. The row label is the text
   left of the columns, or the label lines just above a row that has none ("Class A Adjusted ICR" above
   "Historic: (B-C+F)/D ... 1.3 N/A 4.2 ..."); formulas, references and operator words are dropped from it.
4. A covenant row is a row with a threshold cell. Its figures: the cell in the latest actual dated column (the
   latest column dated on or before the reference date and not marked projected), and each threshold cell with
   its level and operator. Earlier and projected columns are kept on the row, not reported.

Never guess. A row is held (Row.held, a reason) when its columns cannot be told apart: a value under no column or
two values under one, a cell that spans columns ("<<<< 22.7% >>>>"), or several dated columns with no reference
date to pick the actual one. A held row's figures that depend on the missing fact are not produced.

Operators: printed in the cell ("> 1.25", "<=3.50") first; else the row's own words ("no more than:") or the column's
("Minimum"); else the order of escalating levels on the row (lock-up < trigger < default rising means each is a
maximum); else the metric's convention (an interest or debt-service cover is a floor, a gearing or asset ratio a
ceiling), which a reviewer confirms. Contradicting evidence leaves the operator unset.

Two tiers (V3 7.4, read_tiers): a table Parser V1 already read as a grid (udr.v2 Table, structure_score >= 0.70) is
read from its rows (classify_structured_grid); the per-character reader above runs only on the other digital pages.
Every figure keeps its cell: (table_id, row_idx, col_idx, column header, column x span).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from dps.extraction.financials import _NUM, _PCT, _value
from dps.values import metrics, periods

# threshold-level column words -> level name (the certificate prompt's threshold_level words where they exist)
_LEVEL_WORDS = {
    "lock-up": "lock_up", "lockup": "lock_up", "trigger": "trigger", "default": "default",
    "requirement": "requirement", "required": "requirement", "minimum": "minimum", "maximum": "maximum",
    "min": "minimum", "max": "maximum", "threshold": "threshold", "covenant": "threshold", "limit": "threshold",
}  # fmt: skip
_SEVERITY = {"lock_up": 0, "trigger": 1, "default": 2}  # the escalation of one covenant's levels
_HEADER_FILLER = {"no", "sl", "s", "particulars", "description", "ratio", "ratios", "as", "at", "per", "of", "the",
                  "for", "year", "years", "ended", "ending", "period", "quarter", "actual", "historic", "projected",
                  "applicable", "trust", "deed", "and"}  # fmt: skip
_GE = re.compile(r"\b(minimum|at least|not less than|no less than|floor)\b", re.I)
_LE = re.compile(r"\b(maximum|not exceed|not more than|no more than|at most|ceiling)\b", re.I)
_OP_BEFORE = re.compile(r"(?<![<>])(>=|<=|≥|≤|>|<)\s*$")  # not the end of a "<<<<" span run
_TEXT_BEFORE = re.compile(r"[A-Za-z]{2,}\s*$")  # "NCD 1": a number that ends a word cell is text, not a value
_OPS = {"≥": ">=", "≤": "<="}
_EMPTY = re.compile(r"(?<![\w/])(?:N/A|n/a|NA)(?![\w/])")
_YEAR = re.compile(r"^((?:19|20)\d{2})(\*?)$")
_DAY = re.compile(r"^(\d{1,2}),?$")
_SPAN = re.compile(r"<{3,}|>{3,}")
TOL = 3.0  # points a cell may stand outside its header's span


@dataclass
class Column:
    kind: str  # "date" | "level" | "other"
    x0: float
    x1: float
    text: str
    date: str | None = None  # ISO date of a dated column
    marked: bool = False  # its year is marked ("2026*"): a projection
    level: str | None = None  # threshold level of a level column
    role: str | None = None  # dated columns: actual | prior_period | projected | unknown
    index: int | None = None  # its place in its table, left to right (Parser V1 tables: the column of Table.rows)
    geo: bool = True  # x0 / x1 are page positions (False: a Parser V1 column, which has no geometry)


@dataclass
class Cell:
    line_no: int  # index in page.text.splitlines()
    start: int  # offset of the number in that line (financials.tag_pages tags the same match)
    raw: str  # as printed ("1,888.6", "(862)", "-2.1"); "" for an empty cell ("N/A")
    value: Decimal | None
    x0: float
    x1: float
    percent: bool = False
    operator: str | None = None  # printed right before it ("> 1.25")
    column: Column | None = None
    span: bool = False  # between "<<<" and ">>>" runs: spans several columns
    after_word: bool = False  # right after a word ("NCD 1"): part of a text cell when under no column


@dataclass
class Figure:
    role: str  # "actual" | "threshold"
    raw: str
    value: Decimal
    line_no: int
    start: int
    percent: bool = False
    period: str | None = None  # actual: its column's date
    level: str | None = None  # threshold: lock_up | trigger | default | requirement | minimum | maximum | threshold
    operator: str | None = None
    op_source: str | None = None  # printed | words | header_words | level_order | convention
    column: str = ""  # the header text of its column
    # strict column provenance (V3 7.4): the table, row and column the value was read from, the column's header and
    # its x span on the page (None where the reader has no column geometry: Parser V1 tables carry none)
    table_id: str | None = None
    row_idx: int | None = None
    col_idx: int | None = None
    column_x: tuple[float, float] | None = None


@dataclass
class Row:
    page: int
    line_no: int
    quote: str  # the row's own line, as printed
    label: str  # cleaned label ("Class A Adjusted ICR")
    label_raw: str
    figures: list[Figure] = field(default_factory=list)
    cells: list[Cell] = field(default_factory=list)
    held: str | None = None
    table_id: str | None = None
    row_idx: int | None = None  # page_boxes: the page line; structured_grid: the index into Table.rows
    tier: str = "page_boxes"  # page_boxes (per-character boxes) | structured_grid (Parser V1 table rows)
    # (line_no, start) of printed values whose column is not settled: a figure citing one goes to review
    ambiguous: list[tuple[int, int]] = field(default_factory=list)


def clean_label(text: str) -> str:
    """The name of a row from its label text: no formula ("Historic: (B-C+F)/D Projected: ..."), no references in
    brackets ("(Refer note (i) below and Annexure 1B)"), no serial number, no operator words or trailing colons."""
    t = re.split(r"\b(?:Historic|Projected)\b", text, maxsplit=1)[0]
    prev = None
    while prev != t:  # innermost brackets first: "(Refer note (i) below)"
        prev, t = t, re.sub(r"\([^()]*\)", " ", t)
    t = re.sub(r"\(.*$", " ", t)  # an unclosed bracket runs to the end of the label
    t = re.sub(r"^[^(]*\)", " ", t) if t.count(")") else t
    t = _GE.sub(" ", _LE.sub(" ", t))
    t = re.sub(r"^\s*(?:\d{1,2}|[A-Z]|\(?[a-z]\))\s+(?=[A-Za-z])", "", t.strip())  # "1 Debt ...", "G Class A ..."
    t = re.sub(r"[\s:;,.-]+$", "", " ".join(t.split()))
    return t.strip(" :")


def convention_operator(code: str | None) -> str | None:
    """The direction a covenant of this metric always has: a cover ratio (interest, debt service, asset coverage) is
    a floor; a gearing, leverage, regulatory asset or debt-to ratio a ceiling. None when the name says neither."""
    toks = set(metrics.normalise(code).split("_"))
    floor = bool(toks & {"ICR", "DSCR", "COVER", "COVERAGE", "LLCR", "PLCR"})
    ceiling = bool(toks & {"RAR", "GEARING", "LEVERAGE", "LTV"}) or ("DEBT" in toks and bool(toks & {"TO", "EQUITY"}))
    return ">=" if floor and not ceiling else "<=" if ceiling and not floor else None


def level_order_operator(levels: dict[str, Decimal]) -> str | None:
    """'<=' when a row's escalating levels rise with severity (lock-up 0.850, trigger 0.900, default 0.950), '>=' when
    they fall; None with fewer than two ranked levels or no strict order."""
    ranked = [v for _, v in sorted((_SEVERITY[k], v) for k, v in levels.items() if k in _SEVERITY)]
    if len(ranked) < 2:
        return None
    pairs = list(zip(ranked, ranked[1:], strict=False))
    if all(a < b for a, b in pairs):
        return "<="
    if all(a > b for a, b in pairs):
        return ">="
    return None


# -- the page: lines, words and their x positions ------------------------------------------------------------------


@dataclass
class _Word:
    text: str
    start: int  # offset in its line
    x0: float
    x1: float


def _lines(text: str) -> list[tuple[int, str]]:
    """(offset in the page text, line) for each line of text.splitlines(), the split tag_pages uses."""
    out, at = [], 0
    for part in text.splitlines(keepends=True):
        line = part.splitlines()[0] if part.splitlines() else ""
        out.append((at, line))
        at += len(part)
    return out


def _span_x(boxes, a: int, b: int) -> tuple[float, float] | None:
    xs = [boxes[i] for i in range(a, b) if i < len(boxes) and boxes[i] is not None]
    return (min(x[0] for x in xs), max(x[1] for x in xs)) if xs else None


def _words(boxes, off: int, line: str) -> list[_Word]:
    out = []
    for m in re.finditer(r"\S+", line):
        x = _span_x(boxes, off + m.start(), off + m.end())
        if x:
            out.append(_Word(m.group(0), m.start(), *x))
    return out


def _level_of(word: str) -> str | None:
    return _LEVEL_WORDS.get(re.sub(r"[^a-z-]", "", word.lower()).strip("-"))


def _date_columns(lines, words, i: int) -> list[Column]:
    """Dated columns whose month is on line i: its day beside it, its year beside it or on one of the next 3 lines
    under it ("31 Mar" / "2020", "December 31," / "2024", "Mar 2024")."""
    ws, out = words[i], []
    for k, w in enumerate(ws):
        mon = periods._month(re.sub(r"[^A-Za-z]", "", w.text)) if re.fullmatch(r"[A-Za-z]{3,9}\.?,?", w.text) else None
        if not mon:
            continue
        day, parts = None, [w]
        for j in (k - 1, k + 1):
            near = 0 <= j < len(ws) and abs((ws[j].x0 + ws[j].x1) / 2 - (w.x0 + w.x1) / 2) < 40
            if near and (d := _DAY.match(ws[j].text)):
                day, parts = int(d.group(1)), parts + [ws[j]]
                break
        x0, x1 = min(p.x0 for p in parts), max(p.x1 for p in parts)
        year = None
        nxt = ws[k + 1 : k + 3]
        for cand in [c for c in nxt if c not in parts][:1] + [
            c for n in range(i + 1, min(i + 4, len(words))) for c in words[n] if c.x0 < x1 + TOL and c.x1 > x0 - TOL
        ]:
            if (y := _YEAR.match(cand.text)) is not None:
                year = (int(y.group(1)), bool(y.group(2)), cand)
                break
        if year is None:
            continue
        y, marked, yw = year
        try:
            when = date(y, mon, day) if day else (date(y + (mon == 12), mon % 12 + 1, 1) - timedelta(days=1))
        except ValueError:
            continue
        x0, x1 = min(x0, yw.x0), max(x1, yw.x1)
        label = " ".join(p.text for p in sorted(parts, key=lambda p: p.x0)) + f" {yw.text}"
        out.append(Column("date", x0, x1, label, when.isoformat(), marked))
    return out


def _header_at(lines, words, i: int) -> tuple[list[Column], int] | None:
    """The columns of a header whose dated columns are on line i, and the last header line; None when line i is
    not a short line of column words (a sentence naming a date is no header)."""
    dates = _date_columns(lines, words, i)
    if not dates:
        return None
    used = {id(w) for w in words[i] if any(c.x0 - TOL <= (w.x0 + w.x1) / 2 <= c.x1 + TOL for c in dates)}
    others = [w for w in words[i] if id(w) not in used and not _level_of(w.text)]
    if sum(1 for w in others if re.sub(r"[^a-z]", "", w.text.lower()) not in _HEADER_FILLER) > 1:
        return None
    cols = list(dates)
    end = i
    # the year line, continuation lines and level words: up to 4 lines below without a value, and the 2 lines above
    span = [n for n in range(max(0, i - 2), min(len(lines), i + 5))]
    for n in span:
        if n > i and n > end + 1:
            break
        line = lines[n][1]
        if n > i and _NUM.search(re.sub(r"(?<![\d.])(?:19|20)\d{2}\*?(?![\d.])", "", line)):
            break  # a value: the rows begin
        if n > i:
            end = n
        for k, w in enumerate(words[n]):
            lvl = _level_of(w.text)
            if lvl and not any(c.x0 - TOL <= (w.x0 + w.x1) / 2 <= c.x1 + TOL for c in cols):
                x0, x1, j = w.x0, w.x1, k + 1  # "Requirement as": the words joined to it on its line
                while j < len(words[n]) and words[n][j].x0 - x1 < 6 and not _level_of(words[n][j].text):
                    x1, j = words[n][j].x1, j + 1
                cols.append(Column("level", x0, x1, " ".join(x.text for x in words[n][k:j]), level=lvl))
    if not any(c.kind == "level" for c in cols):
        return None  # no threshold column: not a covenant table this reader takes
    left = min(c.x0 for c in cols)
    for n in range(max(0, i - 2), end + 1):  # other column words right of the label area ("Applicable for")
        for w in words[n]:
            mid = (w.x0 + w.x1) / 2
            inside = any(c.x0 - TOL <= mid <= c.x1 + TOL for c in cols)
            if w.x0 >= left - TOL and not inside and not _YEAR.match(w.text):
                cols.append(Column("other", w.x0, w.x1, w.text))
    for n in range(end + 1, min(len(lines), end + 4)):  # 'Applicable' / 'for' stacked under the header, no value
        if _NUM.search(lines[n][1]) or not words[n] or any(w.x0 < left - TOL for w in words[n]):
            break
        for w in words[n]:
            if not any(c.x0 - TOL <= (w.x0 + w.x1) / 2 <= c.x1 + TOL for c in cols):
                cols.append(Column("other", w.x0, w.x1, w.text))
        end = n
    return sorted(cols, key=lambda c: c.x0), end


def _cells(boxes, off: int, line_no: int, line: str) -> list[Cell]:
    out = []
    spans = [m.span() for m in _SPAN.finditer(line)]
    for m in _NUM.finditer(line):
        raw = m.group(0)
        if re.fullmatch(r"\(?(?:19|20)\d\d\)?", raw):
            continue  # tag_pages skips years too: the offsets stay aligned with its tags
        x = _span_x(boxes, off + m.start(), off + m.end())
        if x is None:
            continue
        op = _OP_BEFORE.search(line[: m.start()])
        between = len(spans) >= 2 and spans[0][1] <= m.start() and m.end() <= spans[-1][0]
        out.append(Cell(line_no, m.start(), raw, _value(raw), *x, percent=bool(_PCT.match(line, m.end())),
                        operator=_OPS.get(op.group(1), op.group(1)) if op else None, span=between,
                        after_word=bool(_TEXT_BEFORE.search(line[: m.start()]))))  # fmt: skip
    for m in _EMPTY.finditer(line):
        x = _span_x(boxes, off + m.start(), off + m.end())
        if x:
            out.append(Cell(line_no, m.start(), "", None, *x))
    return sorted(out, key=lambda c: c.x0)


def _place(cell: Cell, cols: list[Column]) -> list[Column]:
    mid = (cell.x0 + cell.x1) / 2
    return [c for c in cols if c.x0 - TOL <= mid <= c.x1 + TOL]


def read_page(text: str, boxes, page: int, ref: str | None) -> list[Row]:
    """The covenant rows of one page. `boxes[i]` is (x0, x1) of character i of `text` (None for a space or a
    generated line break); `ref` is the certificate's reference date (ISO) or None."""
    lines = _lines(text)
    words = [_words(boxes, off, line) for off, line in lines]
    rows: list[Row] = []
    i = 0
    while i < len(lines):
        head = _header_at(lines, words, i)
        if head is None:
            i += 1
            continue
        cols, end = head
        table_id = f"p{page}h{i + 1}"  # the page and the header's first line: the table's id on this page
        for k, c in enumerate(cols):
            c.index = k
        dated = [c for c in cols if c.kind == "date"]
        actual = [c for c in dated if not c.marked and ref and c.date <= ref]
        latest = max((c.date for c in actual), default=None)
        for c in dated:
            c.role = ("unknown" if not ref and len(dated) > 1 else "projected" if c.marked or (ref and c.date > ref)
                      else "actual" if (c.date == latest or len(dated) == 1) else "prior_period")  # fmt: skip
        left = min(c.x0 for c in cols if c.kind != "other")
        label_lines: list[str] = []
        n = end + 1
        while n < len(lines):
            if _header_at(lines, words, n):
                break
            off, line = lines[n]
            cells = _cells(boxes, off, n, line)
            body = [c for c in cells if c.x1 > left - TOL]  # cells right of the label area
            for c in body:
                c.column = (_place(c, cols) or [None])[0] if len(_place(c, cols)) <= 1 else None
            placed = [c for c in body if c.column and c.column.kind in ("date", "level")]
            if not placed and not any(c.span for c in body):
                label_lines = (label_lines + [line.strip()])[-4:] if line.strip() else label_lines
                n += 1
                continue
            own = _OP_BEFORE.sub("", line[: min(c.start for c in body)]).strip() if body else line.strip()
            raw_label = own if clean_label(own) else " ".join(label_lines + [own]).strip()
            row = Row(page, n, line.strip(), clean_label(raw_label), raw_label, cells=body, table_id=table_id,
                      row_idx=n)  # fmt: skip
            label_lines = []
            n += 1
            if not any(c.column and c.column.kind == "level" and c.value is not None for c in body):
                continue  # no threshold printed on the row: an input line, not a covenant row
            _figures(row, body, cols, dated)
            rows.append(row)
        i = n
    return rows


def _figures(row: Row, body: list[Cell], cols: list[Column], dated: list[Column]) -> None:
    unplaced = [c for c in body if c.column is None and not c.span and c.value is not None and not c.after_word]
    taken: dict[int, int] = {}
    for c in body:
        if c.column is not None:
            taken[id(c.column)] = taken.get(id(c.column), 0) + 1
    shared = [c for c in body if c.column is not None and taken[id(c.column)] > 1 and c.value is not None]
    if unplaced:
        row.held = f"CELL_UNPLACED:{unplaced[0].raw}"
    elif shared:
        row.held = "TWO_CELLS_ONE_COLUMN"
    row.ambiguous += [(c.line_no, c.start) for c in unplaced + shared]
    row.ambiguous += [(c.line_no, c.start) for c in body if c.span and c.value is not None]
    if row.held:
        return  # the columns cannot be told apart: no figure from this row

    def where(c: Cell) -> dict:
        col = c.column
        return {"table_id": row.table_id, "row_idx": row.row_idx, "col_idx": col.index,
                "column_x": (round(col.x0, 2), round(col.x1, 2)) if col.geo else None}  # fmt: skip

    levels = [c for c in body if c.column and c.column.kind == "level" and c.value is not None]
    code = metrics.canonical(row.label)
    words_op = _GE.search(row.label_raw), _LE.search(row.label_raw)
    order = level_order_operator({c.column.level: c.value for c in levels})
    conv = convention_operator(code)
    for c in levels:
        hdr = c.column.level in ("minimum", "maximum")
        if c.operator:
            op, src = c.operator, "printed"
        elif bool(words_op[0]) != bool(words_op[1]):
            op, src = (">=" if words_op[0] else "<="), "words"
        elif hdr:
            op, src = (">=" if c.column.level == "minimum" else "<="), "header_words"
        elif order and conv and order != conv:
            op, src = None, None  # the levels and the metric's convention disagree: a person decides
        elif order:
            op, src = order, "level_order"
        else:
            op, src = conv, ("convention" if conv else None)
        row.figures.append(Figure("threshold", c.raw, c.value, c.line_no, c.start, c.percent, level=c.column.level,
                                  operator=op, op_source=src, column=c.column.text, **where(c)))  # fmt: skip
    span = [c for c in body if c.span and c.value is not None]
    if span:
        row.held = f"CELL_SPANS_COLUMNS:{span[0].raw}"
        for c in span:  # the value is printed; which period it belongs to is not
            row.figures.append(Figure("actual", c.raw, c.value, c.line_no, c.start, c.percent, column="(spans)"))
        return
    if any(c.role == "unknown" for c in dated):
        row.held = "PERIOD_REFERENCE_UNKNOWN"
        return
    for c in body:
        if c.column and c.column.kind == "date" and c.column.role == "actual" and c.value is not None:
            row.figures.insert(0, Figure("actual", c.raw, c.value, c.line_no, c.start, c.percent,
                                         period=c.column.date, column=c.column.text, **where(c)))  # fmt: skip


# -- Tier 1 (V3 7.4): a covenant table Parser V1 already read as a grid -----------------------------------------------

GRID_MIN_SCORE = 0.70  # udr.v2 Table.structure_score a grid must reach to be read from its rows
TIER2_BUDGET_S = 0.15  # the per-character reader's time budget per page (measured and reported)
_SEVERE = {"lock_up", "trigger", "default"}
_OP_CELL = re.compile(r"^\s*(>=|<=|≥|≤|>|<)\s*")
_MARK_WORDS = {"projected", "projection", "forecast", "budget"}


def _grid_cell(text: str) -> tuple[str | None, str, bool] | None:
    """(printed operator, number as printed, percent) of a grid cell holding one number ("<=3.50", "-2.1", "63%");
    ("", "", False) for an empty cell ("N/A"); None for any other cell."""
    t = " ".join((text or "").split())
    if _EMPTY.fullmatch(t):
        return None, "", False
    m = _OP_CELL.match(t)
    op, rest = (_OPS.get(m.group(1), m.group(1)) if m else None), t[m.end() :] if m else t
    pct = rest.endswith("%")
    rest = rest.rstrip("%").strip()
    if not rest or _YEAR.match(rest) or not _NUM.fullmatch(rest):
        return None
    return op, rest, pct


def _level_words(text: str) -> set[str]:
    return {lv for w in text.split() if (lv := _level_of(w))}


def _grid_column(j: int, text: str) -> Column:
    """A grid column from its header text: dated ("31 Mar 2024", "December 31, 2024"), a threshold level
    ("Trigger", "Requirement as per Trust Deed"), or other. A header naming two levels ("Lock-up Trigger") or a level
    and a date ("Default 31 Mar 2020"), which a merged header cell prints, is ambiguous: its values are not read."""
    levels = _level_words(text)
    toks = re.findall(r"[A-Za-z]+|\d+\*?", text)
    mon = next((m for t in toks if (m := periods._month(t))), None)
    yr = next((y for t in toks if (y := _YEAR.match(t))), None)
    day = next((int(t) for t in toks if t.isdigit() and 1 <= int(t) <= 31), None)
    when, marked = None, False
    if mon and yr:
        y = int(yr.group(1))
        marked = bool(yr.group(2)) or bool({t.lower() for t in toks} & _MARK_WORDS)
        try:
            end = date(y, mon, day) if day else date(y + (mon == 12), mon % 12 + 1, 1) - timedelta(days=1)
            when = end.isoformat()
        except ValueError:
            when = None
    severe = levels & _SEVERE
    col = Column("other", float(j), float(j), text, index=j, geo=False)
    if len(severe) > 1 or (levels and when):
        col.kind = "ambiguous"
    elif when:
        col.kind, col.date, col.marked = "date", when, marked
    elif levels:
        pick = severe or (levels & {"minimum", "maximum"}) or levels
        col.kind, col.level = "level", sorted(pick)[0]
    return col


def _align(lines: list[tuple[int, str]], values: list[Decimal], after: int) -> tuple[int, list[re.Match]] | None:
    """The page line that prints a grid row's numbers in order, first looking below the previous row's line:
    (line index, the number match of each value). None when no line prints them all."""
    order = list(range(after + 1, len(lines))) + list(range(0, after + 1))
    for n in order:
        nums = [m for m in _NUM.finditer(lines[n][1]) if not re.fullmatch(r"\(?(?:19|20)\d\d\)?", m.group(0))]
        got, k = [], 0
        for m in nums:
            if k < len(values) and _value(m.group(0)) == values[k]:
                got.append(m)
                k += 1
        if values and k == len(values):
            return n, got
    return None


def classify_structured_grid(rows: list[list[str]], locator, *, table_id: str | None = None, ref: str | None = None,
                             text: str | None = None) -> list[Row]:  # fmt: skip
    """The covenant rows of a table Parser V1 read as a grid (udr.v2 Table.rows), in the shape read_page returns.

    The header rows are the leading rows without a value; each column's header is its header cells joined. A grid is
    a covenant table when it has a threshold-level column and two or more columns of numbers; otherwise []. With the
    page `text` (the text the certificate tags), each figure gets the line and offset of its printed number, so it is
    cited by the same tag as a page-box figure; a row whose numbers no line prints keeps none (its tags are not found).
    Every figure carries (table_id, row_idx, col_idx, column header); a value under an ambiguous header holds its row
    and is listed in Row.ambiguous instead of being given to either column."""
    page = getattr(locator, "page", None) or 0
    width = max((len(r) for r in rows), default=0)
    grid = [list(r) + [""] * (width - len(r)) for r in rows]

    def valued(r):
        return any((g := _grid_cell(c)) is not None and g[1] for c in r)

    head = next((k for k, r in enumerate(grid) if valued(r)), len(grid))
    if head == 0 or head >= len(grid):
        return []
    cols = [_grid_column(j, " ".join(" ".join(grid[h][j].split()) for h in range(head) if grid[h][j].strip()))
            for j in range(width)]  # fmt: skip
    numeric = sum(1 for j in range(width) if any((g := _grid_cell(r[j])) and g[1] for r in grid[head:]))
    if numeric < 2 or not any(c.kind == "level" or (c.kind == "ambiguous" and _level_words(c.text)) for c in cols):
        return []
    value_cols = [c for c in cols if c.kind in ("date", "level", "ambiguous")]
    first = min(c.index for c in value_cols)
    dated = [c for c in cols if c.kind == "date"]
    actual = [c for c in dated if not c.marked and ref and c.date <= ref]
    latest = max((c.date for c in actual), default=None)
    for c in dated:
        c.role = ("unknown" if not ref and len(dated) > 1 else "projected" if c.marked or (ref and c.date > ref)
                  else "actual" if (c.date == latest or len(dated) == 1) else "prior_period")  # fmt: skip
    lines = _lines(text) if text is not None else []
    tid = table_id or f"p{page}grid"
    out: list[Row] = []
    label_lines: list[str] = []
    last = -1
    for r_idx in range(head, len(grid)):
        r = grid[r_idx]
        body: list[Cell] = []
        for j in range(first, width):
            g = _grid_cell(r[j])
            if g is None or (cols[j].kind not in ("date", "level", "ambiguous") and not g[1]):
                continue
            op, left = g[0], r[j - 1].strip() if j > 0 else ""
            if op is None and cols[j - 1].kind == "other" and re.fullmatch(r">=|<=|≥|≤|>|<", left):
                op = _OPS.get(left, left)  # "<" printed in its own column (Maithon p6)
            body.append(Cell(-1, -1, g[1], _value(g[1]) if g[1] else None, float(j), float(j), g[2], op,
                             cols[j] if cols[j].kind != "other" else None))  # fmt: skip
        own = " ".join(" ".join(c.split()) for c in r[:first] if c.strip())
        if not any(c.value is not None and c.column is not None for c in body):
            label_lines = (label_lines + [own])[-4:] if own else label_lines
            continue
        raw_label = own if clean_label(own) else " ".join(label_lines + [own]).strip()
        label_lines = []
        amb = [c for c in body if c.value is not None and c.column is not None and c.column.kind == "ambiguous"]
        if not amb and not any(c.column and c.column.kind == "level" and c.value is not None for c in body):
            continue  # no threshold printed on the row: an input line, not a covenant row
        if lines and (hit := _align(lines, [c.value for c in body if c.value is not None], last)):
            last, ms = hit
            for c, m in zip([c for c in body if c.value is not None], ms, strict=True):
                c.line_no, c.start, c.raw = last, m.start(), m.group(0)
        line_no = next((c.line_no for c in body if c.line_no >= 0), -1)
        quote = lines[line_no][1].strip() if line_no >= 0 else " ".join(x for x in r if x.strip())
        row = Row(page, line_no, quote, clean_label(raw_label), raw_label, cells=body, table_id=tid, row_idx=r_idx,
                  tier="structured_grid")  # fmt: skip
        if amb:
            row.held = f"TABLE_COLUMN_AMBIGUOUS:{amb[0].column.text[:40]}"
            row.ambiguous += [(c.line_no, c.start) for c in amb if c.line_no >= 0]
        else:
            _figures(row, body, cols, dated)
        out.append(row)
    return out


# -- Tier 2: per-character boxes from the PDF text layer ------------------------------------------------------------

_LEVEL_TEXT = re.compile(r"(?i)\b(?:lock-?up|trigger|default|requirement|required|minimum|maximum|min|max|threshold"
                         r"|covenant|limit)\b")  # fmt: skip
_YEAR_TEXT = re.compile(r"(?:19|20)\d{2}")


def may_hold_table(text: str) -> bool:
    """False only when read_page cannot find a covenant header on the page. _header_at needs a month word on some
    line (the same word rule as _date_columns), a year on it or on one of the 3 lines below, and a threshold-level
    word within 2 lines above to 4 below. The check costs microseconds; the per-character boxes it saves cost tens of
    milliseconds a page."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if not any(re.fullmatch(r"[A-Za-z]{3,9}\.?,?", w) and periods._month(re.sub(r"[^A-Za-z]", "", w))
                   for w in line.split()):  # fmt: skip
            continue
        below, near = " ".join(lines[i : i + 4]), " ".join(lines[max(0, i - 2) : i + 5])
        if _YEAR_TEXT.search(below) and _LEVEL_TEXT.search(near):
            return True
    return False


def _boxes_of(pdf, page_no: int) -> tuple[str, list]:
    page = pdf[page_no - 1]
    tp = page.get_textpage()
    try:
        text = tp.get_text_range()
        boxes = []
        for k in range(tp.count_chars()):
            if text[k : k + 1].isspace():
                boxes.append(None)
                continue
            left, _, right, _ = tp.get_charbox(k)
            boxes.append((left, right) if right > left or left else None)
    finally:
        tp.close()
        page.close()
    return text, boxes


def page_boxes(path: str, page_no: int) -> tuple[str, list]:
    """(text, per-character (x0, x1) or None) of one PDF page, from the same text layer fast_pass reads."""
    import pypdfium2 as pdfium

    from dps.parsing.pdf_lock import PDFIUM_LOCK

    with PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(path)
        try:
            return _boxes_of(pdf, page_no)
        finally:
            pdf.close()


def read(path: str, page_numbers: list[int], ref: str | None, texts: dict[int, str] | None = None) -> list[Row]:
    """The covenant rows of the given pages of a PDF (digital pages: a scanned page has no text layer). With `texts`
    (page -> the text the caller tagged), a page whose text layer reads differently is skipped: every figure must
    point at the same line and offset as the caller's number tags."""
    out = []
    for n in page_numbers:
        text, boxes = page_boxes(path, n)
        if text.strip() and (texts is None or texts.get(n) == text):
            out += read_page(text, boxes, n, ref)
    return out


def read_tiers(path: str, page_numbers: list[int], ref: str | None, texts: dict[int, str],
               udr_tables=None, max_pages: int = 30) -> tuple[list[Row], dict]:  # fmt: skip
    """The covenant rows of a certificate's digital pages, by two tiers (V3 7.4).

    Tier 1: each Parser V1 table (udr.v2 Table: table_id, rows, structure_score, locator) on these pages with
    structure_score >= GRID_MIN_SCORE, read by classify_structured_grid. Tier 2: the per-character reader (read_page)
    on the other pages, at most `max_pages`, skipping a page may_hold_table rules out. Tier 2 is timed against
    TIER2_BUDGET_S; the budget is reported, never enforced by dropping pages (a dropped page would lose figures
    silently). Returns (rows, what each tier did)."""
    import time

    wanted = set(page_numbers)
    rows: list[Row] = []
    info: dict = {"tier1_tables": [], "tier1_rows": 0, "tier2_pages": [], "tier2_ruled_out": 0,
                  "tier2_over_cap": [], "tier2_seconds": 0.0}  # fmt: skip
    covered: set[int] = set()
    for t in udr_tables or []:
        pg = getattr(t.locator, "page", None)
        if pg not in wanted or (t.structure_score or 0) < GRID_MIN_SCORE or texts.get(pg) is None:
            continue
        grid = classify_structured_grid(t.rows, t.locator, table_id=t.table_id, ref=ref, text=texts[pg])
        if grid:
            covered.add(pg)
            info["tier1_tables"].append(t.table_id)
            rows += grid
    info["tier1_rows"] = len(rows)
    todo = [n for n in page_numbers if n not in covered]
    info["tier2_over_cap"] = todo[max_pages:]
    todo = todo[:max_pages]
    ruled_out = [n for n in todo if not may_hold_table(texts.get(n) or "")]
    info["tier2_ruled_out"] = len(ruled_out)
    todo = [n for n in todo if n not in ruled_out]
    if todo:
        import pypdfium2 as pdfium

        from dps.parsing.pdf_lock import PDFIUM_LOCK

        got: list[tuple[int, str, list, float]] = []
        with PDFIUM_LOCK:  # only the PDFium calls hold the lock; read_page is plain Python
            pdf = pdfium.PdfDocument(path)
            try:
                for n in todo:
                    t0 = time.perf_counter()
                    got.append((n, *_boxes_of(pdf, n), time.perf_counter() - t0))
            finally:
                pdf.close()
        per_page = []
        for n, text, boxes, took in got:
            t0 = time.perf_counter()
            if text.strip() and texts.get(n) == text:
                rows += read_page(text, boxes, n, ref)
                info["tier2_pages"].append(n)
            per_page.append(took + time.perf_counter() - t0)
        info["tier2_seconds"] = round(sum(per_page), 4)
        info["tier2_max_page_s"] = round(max(per_page), 4)
    info["tier2_over_budget"] = info.get("tier2_max_page_s", 0.0) > TIER2_BUDGET_S
    return rows, info
