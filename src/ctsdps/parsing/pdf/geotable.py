"""Geometry-first tables from the native words already read for the page (no second PDF open, no rendering).

Financial statements are mostly borderless: values are aligned in columns, labels on the left. Steps:
1. rows: words grouped by baseline (centre within 0.5 x the median word height);
2. cells: words of a row split where the horizontal gap exceeds 0.8 x height; a number never shares a cell with the
   next number;
3. tables: runs of rows that carry numbers (a row with 1+ number cell and 2+ cells), with up to 3 text-only rows
   inside (section titles, wrapped labels) and up to 3 header rows above; a wide prose line ends the table;
4. columns: the x-ranges covered by the body cells, merged where they overlap (whitespace columns);
5. every cell goes to the column it overlaps most; two cells landing in one column are joined with a space.

Values are copied exactly as written (no number parsing, no rounding). Each table keeps its box for evidence.
The result is scored by Flow T's structure check; a low score sends the page to the other Flow T readers.
"""

from __future__ import annotations

import collections
import re
import statistics

# a value cell: 1,250  (4,324)  -3  9.5%  $1.2  4.50:1  1.00:1.00  3.50x  and dash placeholders
# and cents: "244.8c" (au_asx p130: the Basic and Diluted EPS rows were read as header text and dropped)
VAL = re.compile(r"^[\(\-—–]?[$€£₹]?\s?\d[\d,.\s]*(?:[xX]|c|\s?:\s?\d+(?:\.\d+)?)?\)?%?$|^[\-—–]+$")
CELL_GAP = 0.8
MAX_TEXT_ROWS_INSIDE = 3
MAX_HEADER_ROWS = 3
MAX_ROW_GAP = 4.0  # x text height: a wider vertical gap ends the table (page footer, next block)
CONTINUATION_GAP = 0.5  # x text height: a wrapped label line sits this close under the line it continues
MAX_LABEL_WRAP = 2  # wrapped label lines taken under a table's last value row
FIGURE = re.compile(r"^\(?[-+]?[\d,.]*\d[\d,.]*c?\)?%?$")  # a value cell: "1,234", "(36)", "4.5%", "244.8c"
PROSE_SHARE = 0.55  # a text cell wider than this share of the page width is prose, not a table cell


def _rows(words: list[dict], hm: float) -> list[list[dict]]:
    ws = sorted((w for w in words if w["box"]), key=lambda w: ((w["box"][1] + w["box"][3]) / 2, w["box"][0]))
    rows: list[list[dict]] = []
    centre = None
    for w in ws:
        c = (w["box"][1] + w["box"][3]) / 2
        if rows and abs(c - centre) <= 0.5 * hm:
            rows[-1].append(w)
            centre = (centre * (len(rows[-1]) - 1) + c) / len(rows[-1])
        else:
            rows.append([w])
            centre = c
    return [sorted(r, key=lambda w: w["box"][0]) for r in rows]


PLAIN_INT = re.compile(r"^\d{1,4}[.,;:)]?$")
WORD_PCT = re.compile(r"^\d{1,3}(\.\d+)?%$")
# a rate joins the text before it only after a preposition ("Change in Interest Rate by 1%", lk_ceylon p234): after
# anything else it is a value ("Percentage Renewable (%): 0%", lk_ceylon p166, where joining it cost the table)
RATE_AFTER = re.compile(r"\b(by|at|of|to|than|from|over|under|up|down|above|below)$", re.IGNORECASE)


def _space(rows: list[list[dict]], hm: float) -> float:
    """The page's ordinary word space: median gap between neighbouring text words on one baseline."""
    gaps = [b["box"][0] - a["box"][2] for r in rows for a, b in zip(r, r[1:], strict=False)
            if not VAL.match(a["text"]) and not VAL.match(b["text"]) and 0 < b["box"][0] - a["box"][2] < hm]
    return statistics.median(gaps) if gaps else 0.3 * hm


def _cells(row: list[dict], hm: float, space: float) -> list[dict]:
    cells: list[dict] = []
    for w in row:
        num = bool(VAL.match(w["text"]))
        if cells:
            last = cells[-1]
            gap = w["box"][0] - last["x1"]
            # a number joins the text before it only at an ordinary word space and when it is a plain integer
            # ("31 July 2024", "Column 1", "Clause 26.2"): a value column is never that close to its label
            joins_text = (not last["num"] and gap <= 1.6 * space
                          and bool(PLAIN_INT.match(w["text"])
                                   or (WORD_PCT.match(w["text"]) and RATE_AFTER.search(last["text"]))))
            if gap <= CELL_GAP * hm and not (num and last["num"]) and (not num or joins_text):
                last["text"] += " " + w["text"]
                last["x1"] = max(last["x1"], w["box"][2])
                last["y0"], last["y1"] = min(last["y0"], w["box"][1]), max(last["y1"], w["box"][3])
                last["num"] = bool(VAL.match(last["text"]))
                continue
        cells.append({"text": w["text"], "x0": w["box"][0], "x1": w["box"][2], "y0": w["box"][1],
                      "y1": w["box"][3], "num": num})
    return _ranges(cells, space)


RANGE_INT = re.compile(r"^\d{1,3}$")
RANGE_DASH = re.compile(r"^[-–—]$")


def _ranges(cells: list[dict], space: float) -> list[dict]:
    """A range heading set at ordinary word spaces ("6 - 12", "1 - 2", "2 - 5" over maturity columns) is one text
    cell, not three values: read as values, the heading row became a value row and its digits and dashes opened
    columns of their own (lk_ceylon p231, 8 printed columns saved as 13). Values in a table stand a column gap
    apart, far wider than a word space, so a row of figures is not joined."""
    out: list[dict] = []
    k = 0
    while k < len(cells):
        a = cells[k]
        if k + 2 < len(cells):
            d, b = cells[k + 1], cells[k + 2]
            if (RANGE_INT.match(a["text"]) and RANGE_DASH.match(d["text"]) and RANGE_INT.match(b["text"])
                    and d["x0"] - a["x1"] <= 1.6 * space and b["x0"] - d["x1"] <= 1.6 * space):
                out.append({"text": f"{a['text']} {d['text']} {b['text']}", "x0": a["x0"], "x1": b["x1"],
                            "y0": min(a["y0"], d["y0"], b["y0"]), "y1": max(a["y1"], d["y1"], b["y1"]),
                            "num": False})
                k += 3
                continue
        out.append(a)
        k += 1
    return out


def _top(cells: list[dict]) -> float:
    return min(c["y0"] for c in cells)


def _bottom(cells: list[dict]) -> float:
    return max(c["y1"] for c in cells)


def _is_numeric_row(cells: list[dict]) -> bool:
    return len(cells) >= 2 and any(c["num"] and re.search(r"\d", c["text"]) for c in cells)


YEAR = re.compile(r"^(19|20)\d\d$")


def _years(cells: list[dict]) -> tuple[str, ...] | None:
    """The years of a header row made only of years, two or more ("2024 | 2023"), else None. One year alone is not
    taken as a period header (lk_ceylon p162: "GRI 201 ... 2016" standard versions in a GRI index)."""
    nums = [c["text"].strip() for c in cells if c["num"]]
    if len(nums) < 2 or not all(YEAR.match(t) for t in nums):
        return None
    return tuple(nums)


def _merge(spans: list[list[float]]) -> list[list[float]]:
    out: list[list[float]] = []
    for x0, x1 in sorted(spans):
        if out and x0 <= out[-1][1] + 1.0:
            out[-1][1] = max(out[-1][1], x1)
        else:
            out.append([x0, x1])
    return out


NIL_SNAP = 4.0  # points: a nil dash this close to a figures column belongs to it


def _columns(body: list[list[dict]]) -> list[list[float]]:
    """Value columns from the number cells; text columns from text cells that do not cross a value column
    (a footnote or prose line sharing a baseline with the table must not swallow the columns it crosses)."""
    nil = [c for row in body for c in row if c["num"] and c["text"].strip(" -–—") == ""]
    num = _merge([[c["x0"], c["x1"]] for row in body for c in row if c["num"] and c not in nil])
    # a nil dash is narrow: right-aligned under a column of figures its box can end a few points past theirs
    # without touching them, and it must not open a column of its own (lk_sierra p150: dashes at 368-370 beside
    # figures ending at 367 split "Between 1-2 years" into two columns)
    num = _merge(num + [[c["x0"], c["x1"]] for c in nil
                        if not any(a - NIL_SNAP <= c["x0"] and c["x1"] <= b + NIL_SNAP for a, b in num)])

    def crosses(c):
        return any(min(b, c["x1"]) - max(a, c["x0"]) > 0 for a, b in num)

    text = _merge([[c["x0"], c["x1"]] for row in body for c in row if not c["num"] and not crosses(c)])
    return sorted(num + text)


def _assign(cell: dict, cols: list[list[float]]) -> int:
    best, best_ov = 0, -1e9
    for k, (a, b) in enumerate(cols):
        ov = min(b, cell["x1"]) - max(a, cell["x0"])
        if ov <= 0:  # no overlap: distance, negative
            ov = -min(abs(a - cell["x1"]), abs(cell["x0"] - b))
        if ov > best_ov:
            best, best_ov = k, ov
    return best


SPAN_COVER = 0.5  # a text cell covering this share of 2+ value columns' widths spans them


def _spans(grid_rows: list[list[dict]], cols: list[list[float]], num_cols: list[list[float]], h0: int) -> list[dict]:
    """Text cells that cover 2+ value columns. On OCR lines this is how two neighbouring column headers read as one
    box ("100 bp increase 100 bp decrease", ae_adq p118) show up; a group header ("Carrying amount") looks the same,
    so the caller decides with image evidence and the rest of the row."""
    # a value column is one holding value cells; its span is measured on those values only. A year header can widen
    # the column itself ("2024" over increase/decrease, ae_adq p118), and matching spans exactly then lost it
    vspan = {}
    for k, (a, b) in enumerate(cols):
        hit = [s for s in num_cols if min(b, s[1]) - max(a, s[0]) > 0]
        if hit:
            vspan[k] = [min(s[0] for s in hit), max(s[1] for s in hit)]
    out = []
    for r, cells in enumerate(grid_rows):
        for c in cells:
            if c["num"]:
                continue
            cover = [k for k, (a, b) in vspan.items() if min(b, c["x1"]) - max(a, c["x0"]) >= SPAN_COVER * (b - a)]
            if len(cover) >= 2:
                # the image check needs the value edges themselves: a column's span also holds year headers
                # centred over two columns ("2024" over increase/decrease), so edges come from the value cells
                # below this row only
                edges = []
                for k in cover:
                    below = [d for rr in grid_rows[r + 1:] for d in rr if d["num"] and _assign(d, cols) == k]
                    edges.append([min(d["x0"] for d in below), max(d["x1"] for d in below)] if below else cols[k])
                out.append({"row": h0 + r, "cols": cover, "text": c["text"],
                            "box": [c["x0"], c["y0"], c["x1"], c["y1"]], "col_spans": edges})
    return out


TITLE_MAX_WORDS = 6


def _is_title(cells: list[dict]) -> bool:
    """A short heading line: one or two cells, a few words, not a sentence introducing what follows."""
    text = " ".join(c["text"] for c in cells).strip()
    return 0 < len(cells) <= 2 and len(text.split()) <= TITLE_MAX_WORDS and not text.endswith((":", "."))


def _prune_year_columns(cols: list[list[float]], body: list[list[dict]],
                        year_rows: list[list[dict]]) -> list[list[float]]:
    """Drops a column that only a year header cell made, when the year can join a value column without sharing it
    with another cell of its row. ae_adq p145: a centred "2023" over narrow right-aligned values made an empty
    column of its own. A year with no value column of its own stays (lk_sierra p35 chart axis: dropping it read
    "2024 2025" as one cell)."""
    for k in range(len(cols) - 1, -1, -1):
        if any(_assign(c, cols) == k for r in body for c in r):
            continue
        rest = cols[:k] + cols[k + 1:]
        if all(len({_assign(c, rest) for c in r}) == len(r) for r in year_rows):
            cols = rest
    return cols


def _year_spans(year_row: list[dict], value_cols: dict) -> list[dict]:
    """Year header cells centred over 2+ value columns (ae_adq p109: "2024" over increase | decrease). Each year
    owns the value columns whose centres lie nearer to it than to its neighbouring years; the grid gives the year
    one cell, so its other columns would read without a year. A notes column left of the years is outside every
    year's reach (ae_adq p59), and one value column per year is the usual layout (ae_adq p145)."""
    years = sorted((c for c in year_row if c["num"] and YEAR.match(c["text"])), key=lambda c: c["x0"] + c["x1"])
    mids = [(c["x0"] + c["x1"]) / 2 for c in years]
    out = []
    for n, c in enumerate(years):
        reach = min(abs(mids[n] - m) for k, m in enumerate(mids) if k != n) / 2
        owned = [k for k, (a, b) in value_cols.items() if abs((a + b) / 2 - mids[n]) < reach]
        if len(owned) >= 2:
            out.append({"text": c["text"], "box": [c["x0"], c["y0"], c["x1"], c["y1"]], "cols": owned})
    return out


STUB_HEIGHT = 2.0  # x text height: a stub caption line is body-sized (lk_ceylon p182 title: 15 pt on 6.3)
MAX_STACKED_HEADER = 8  # header rows taken in all when the rows above the first 3 are column headers only
VERTICAL = 1.3  # a word of 2+ characters this many times taller than wide is set vertically (rotated)


def _vertical(w: dict) -> bool:
    b = w["box"]
    return len(w["text"]) >= 2 and (b[3] - b[1]) > VERTICAL * max(b[2] - b[0], 0.1)


def _rotated_bands(boxed: list[dict]) -> tuple[list[dict], list[dict]]:
    """(words kept, rotated words set aside). Rotated words, and the short words in the same narrow band as one,
    are side navigation printed up the page margin (lk_ceylon p241 "Management Discussion and Analysis"): read
    horizontally they become rows and columns of the table beside them, and their rows broke one table in two.
    They stay in the page text; a rotated word inside a table's value area sends that table to review."""
    rot = [w for w in boxed if _vertical(w)]
    if not rot:
        return boxed, []
    bands = _merge([[w["box"][0], w["box"][2]] for w in rot])
    keep, aside = [], []
    for w in boxed:
        in_band = any(a - 1.0 <= w["box"][0] and w["box"][2] <= b + 1.0 for a, b in bands)
        if _vertical(w) or (in_band and not VAL.match(w["text"])):
            aside.append(w)
        else:
            keep.append(w)
    return keep, aside


BAND_MAX_H = 25.0  # points: a heading band (filled box) or a rule is at most this tall
RULE_JOIN = 2.0  # points: collinear rules this close end to end are one rule (column rules drawn per column)


def page_bands(page) -> list[list[float]]:
    """Filled boxes and horizontal rules of a native page, as [x0, y0, x1, y1] (points, origin top-left). Rules on
    one baseline that touch end to end are joined: a heading's underline is often drawn as one rule per column it
    spans (lk_ceylon p234: four rules under "Change in Interest Rate by 1%")."""
    import pypdfium2.raw as raw

    _, h = page.get_size()
    boxes, rules = [], []
    for o in page.get_objects(filter=[raw.FPDF_PAGEOBJ_PATH], max_depth=5):
        left, bottom, right, top = o.get_bounds()
        y0, y1 = h - top, h - bottom
        if right - left < 5 or y1 - y0 > BAND_MAX_H:
            continue
        (rules if y1 - y0 <= 3.0 else boxes).append([left, y0, right, y1])
    rules.sort(key=lambda r: (round(r[1]), r[0]))
    joined: list[list[float]] = []
    for r in rules:
        last = joined[-1] if joined else None
        if last and abs(last[1] - r[1]) <= 0.5 and r[0] - last[2] <= RULE_JOIN:
            last[2], last[3] = max(last[2], r[2]), max(last[3], r[3])
        else:
            joined.append(list(r))
    return boxes + joined


BAND_CENTRE = 0.2  # a spanning heading is centred on its band within this share of the band's width
BAND_BELOW = 1.5  # x text height: a rule this far under a heading's baseline underlines it


def _heading_spans(rows: list[list[dict]], h0: int, start: int, value_cols: dict, label_right: float,
                   bands: list[list[float]], hm: float) -> list[dict]:
    """Column headings printed once over 2+ value columns ("Group" over 2024 | 2023, "Change in Interest Rate by 1%"
    over four columns), placed by the drawn box the heading sits in or the rule under it, not by text position
    alone: a centred word looks the same whether it heads one column or two (in_rec_sanction p3 "Month" over
    Month End). The band must lie in the value area (right of the row labels), be centred on the heading, and hold
    no other heading of the row; it covers the value columns whose centres fall inside it."""
    out = []
    centres = {k: (a + b) / 2 for k, (a, b) in value_cols.items()}
    for k in range(h0, start):
        heads = [c for c in rows[k] if not (c["num"] and YEAR.match(c["text"].strip()))]
        for c in heads:
            if c["x0"] <= label_right:
                continue
            cx = (c["x0"] + c["x1"]) / 2
            inside = [b for b in bands if b[3] - b[1] > 3.0 and b[0] - 1 <= c["x0"] and c["x1"] <= b[2] + 1
                      and b[1] - 1 <= c["y0"] and c["y1"] <= b[3] + 1]
            under = [b for b in bands if b[3] - b[1] <= 3.0 and c["y1"] - 1 <= b[1] <= c["y1"] + BAND_BELOW * hm
                     and b[0] <= cx <= b[2]]
            band = min(inside, key=lambda b: b[2] - b[0]) if inside else (
                min(under, key=lambda b: b[1]) if under else None)
            if band is None or band[0] <= label_right:
                continue
            width = band[2] - band[0]
            if abs(cx - (band[0] + band[2]) / 2) > BAND_CENTRE * width:
                continue
            if any(d is not c and band[0] <= (d["x0"] + d["x1"]) / 2 <= band[2] for d in rows[k]):
                continue
            cols = sorted(j for j, m in centres.items() if band[0] <= m <= band[2])
            if len(cols) >= 2:
                out.append({"row": k - h0, "cols": cols, "text": c["text"],
                            "box": [round(v, 1) for v in (c["x0"], c["y0"], c["x1"], c["y1"])],
                            "band": [round(v, 1) for v in band]})
    return out


def extract_tables(words: list[dict], page_width: float, min_num_rows: int = 3,
                   bands: list[list[float]] | None = None) -> list[dict]:
    """Tables of one page: [{'rows': [[str]], 'bbox': [x0, y0, x1, y1], 'spans': [...]}] in reading order.

    min_num_rows: value rows needed to call a run a table. 3 on a whole page; a region that another reader
    already laid out as a table (flow D's 3+ rows of 3+ cells) may use 2 (ae_adq p118: a 2-year swaps table)."""
    boxed = [w for w in words if w["box"]]
    boxed, rotated = _rotated_bands(boxed)
    if len(boxed) < 6:
        return []
    hm = statistics.median(w["box"][3] - w["box"][1] for w in boxed) or 1.0
    raw_rows = _rows(boxed, hm)
    space = _space(raw_rows, hm)
    rows = [_cells(r, hm, space) for r in raw_rows]
    prose_w = PROSE_SHARE * page_width
    kinds = []
    for cells in rows:
        if _is_numeric_row(cells):
            kinds.append("num")
        elif any(not c["num"] and c["x1"] - c["x0"] > prose_w for c in cells):
            kinds.append("prose")
        else:
            kinds.append("text")
    out = []

    def run(i: int, split: bool) -> tuple[int, int, list[int], bool]:
        """One table run from value row i: (last row, first row after it, repeated year headers, split here)."""
        end, j, text_run = i, i + 1, 0
        seen_years = {_years(rows[i])} - {None}
        values_seen, repeats = _years(rows[i]) is None, []
        while j < len(rows) and kinds[j] != "prose" and _top(rows[j]) - _bottom(rows[j - 1]) <= MAX_ROW_GAP * hm:
            if kinds[j] == "num":
                yr = _years(rows[j])
                if yr is not None and yr in seen_years and values_seen:
                    if text_run and split:
                        # the same year header again after value rows and a break row (a sentence introducing the
                        # next table): a second table starts here (ae_adq p145: results, then "The net cashflows
                        # of the disposal groups are as follows:", then 2024 | 2023 again)
                        return end, j, repeats, True
                    repeats.append(j)  # repeated header kept inside the table, sent to review in parse
                if yr is not None:
                    seen_years.add(yr)
                else:
                    values_seen = True
                end, text_run = j, 0
            else:
                text_run += 1
                if text_run > MAX_TEXT_ROWS_INSIDE:
                    break
            j += 1
        return end, j, repeats, False

    def next_value_row(k: int) -> int | None:
        """The first value row (not a year header) after row k, when only a few text rows lie between, each
        within the table gap; else None."""
        m, texts = k + 1, 0
        while m < len(rows) and kinds[m] == "text" and _top(rows[m]) - _bottom(rows[m - 1]) <= MAX_ROW_GAP * hm:
            m, texts = m + 1, texts + 1
        if (m < len(rows) and texts <= MAX_TEXT_ROWS_INSIDE + 1 and kinds[m] == "num" and _years(rows[m]) is None
                and _top(rows[m]) - _bottom(rows[m - 1]) <= MAX_ROW_GAP * hm):
            return m
        return None

    i = floor = soft = 0
    carry: int | None = None  # a year header row given to the next table (see below)
    joined: list[int] | None = None  # rows of a too-short table kept with the next one: [first, last]
    while i < len(rows):
        if kinds[i] != "num":
            i += 1
            continue
        start = i
        end, j, repeats, broke = run(i, True)
        if broke:
            # split only when the part after the break is a table on its own; a short remainder (lk_ceylon p227: an
            # NCI percentage line under its own 2024 | 2023) stays in this table with its repeated header in review
            nxt_end = run(j, True)[0]
            if sum(1 for k in range(j, nxt_end + 1) if kinds[k] == "num") < min_num_rows:
                end, j, repeats, broke = run(i, False)
        # a repeated year header that ENDS the run, followed by a few title rows and then values, heads the table
        # below, not the one above (lk_ceylon p241: "2024 | % | 2023 | % ..." over the value distribution table was
        # saved as the last row of the value added table, and the table under it had no column headers)
        handoff = None
        if not broke and end in repeats and end > start:
            m = next_value_row(end)
            prev_val = max((k for k in range(start, end) if kinds[k] == "num"), default=None)
            # only when the part below is a table on its own (lk_ceylon p227: one NCI line under its own 2024 | 2023
            # stays in this table, its repeated header in review)
            below = run(m, True)[0] if m is not None else None
            if (m is not None and prev_val is not None
                    and sum(1 for k in range(m, below + 1) if kinds[k] == "num") >= min_num_rows):
                handoff = (end, m)
                repeats = [k for k in repeats if k != end]
                end = prev_val
        short = sum(1 for k in range(start, end + 1) if kinds[k] == "num") < min_num_rows
        if short and _years(rows[start]) is not None:
            # a year header standing alone heads the values after the title rows under it (lk_ceylon p241). A year
            # header with one or two value rows (too short to be a table) is kept with the table below, so its rows
            # are not lost, and that table goes to review: which header the rows below belong to is not verified
            # (lk_ceylon p227: the NCI percentage line, then the summarised statements)
            m = next_value_row(end)
            below = run(m, True)[0] if m is not None else None
            if m is not None and sum(1 for k in range(m, below + 1) if kinds[k] == "num") >= min_num_rows:
                carry, i, floor, soft = start, m, start, start
                joined = [start, end] if end > start else None
                continue
        body_idx = [k for k in range(start, end + 1)]
        if sum(1 for k in body_idx if kinds[k] == "num") >= min_num_rows:
            body = [rows[k] for k in body_idx if kinds[k] == "num"]
            year_rows = [r for r in body if _years(r) is not None]
            body = [r for r in body if _years(r) is None] or body
            value_x0 = min((c["x0"] for row in body for c in row if c["num"]), default=0.0)
            # a label that wraps below its value row belongs to that row's table: one line, label area only, set at
            # the paragraph's own line spacing (ae_adq p59 "liabilities/deferred revenue at the beginning of the
            # year" under "Revenue recognised ... contract | 3,499 | 3,550"; a split left it out of both tables)
            # (not a sentence introducing what follows, not a lone year or date heading the next block: ae_adq p63)
            label_x0 = [c["x0"] for k in body_idx for c in rows[k] if not c["num"]]
            last_value = end
            while (end + 1 < len(rows) and end - last_value < MAX_LABEL_WRAP and kinds[end + 1] == "text"
                   and len(rows[end + 1]) == 1 and rows[end + 1][0]["x1"] < value_x0 - hm
                   and not rows[end + 1][0]["text"].rstrip().endswith(":")
                   and not re.search(r"(19|20)\d\d$", rows[end + 1][0]["text"].strip())
                   and any(abs(rows[end + 1][0]["x0"] - x) <= hm for x in label_x0)
                   and _top(rows[end + 1]) - _bottom(rows[end]) <= CONTINUATION_GAP * hm):
                end += 1
            h0 = start
            while (h0 - 1 >= floor and start - (h0 - 1) <= MAX_HEADER_ROWS and kinds[h0 - 1] == "text"
                   and _top(rows[h0]) - _bottom(rows[h0 - 1]) <= MAX_ROW_GAP * hm):
                # rows between a split and the repeated year header: a column header ("Group | Company") starts
                # over the value columns and belongs to this table; in the label area only a short title is
                # taken, as the top row: it names the table's entity or note (lk_sierra p137 "Company" then
                # "Group" over two identical layouts; ae_adq p59 "8. Staff costs"). A sentence ends the walk
                # (ae_adq p145 "The net cashflows of the disposal groups are as follows:")
                if h0 - 1 < soft and not any(c["x0"] >= value_x0 - hm for c in rows[h0 - 1]):
                    if _is_title(rows[h0 - 1]):
                        h0 -= 1
                    break
                h0 -= 1
            # column headers stacked deeper than 3 lines (ae_adq p107: "Monetary grants / related to / operating /
            # expenses / AED' million", 5 lines; the first 3 were cut and the table passed without "Monetary",
            # "Non-monetary" and "Total"): rows above are taken while no cell starts in the label column
            label_left = min((c["x0"] for r in body for c in r if not c["num"]), default=0.0)
            header_cut, lowest = None, max(floor, soft)
            if start - h0 == MAX_HEADER_ROWS:
                while (h0 - 1 >= lowest and kinds[h0 - 1] == "text"
                       and _top(rows[h0]) - _bottom(rows[h0 - 1]) <= MAX_ROW_GAP * hm):
                    above = rows[h0 - 1]
                    # a stub caption in the label column ("As at 31st March 2025") on the top line of the column
                    # headers, with 2+ headings over the value columns, is that line, and the last one taken
                    # (lk_sierra p150: "Carrying | Within 1 year | Between | Between | More than | Total" was cut)
                    stub = (_bottom(above) - _top(above) <= STUB_HEIGHT * hm  # not a page title in large type
                            and sum(c["x0"] >= value_x0 - hm for c in above) >= 2
                            and all(c["x0"] > label_left + 2 * hm or c["x1"] < value_x0 - hm for c in above))
                    if not (stub or all(c["x0"] > label_left + 2 * hm for c in above)):
                        break
                    if start - (h0 - 1) > MAX_STACKED_HEADER:
                        header_cut = h0 - 1  # still header text above the cap: not verified, review
                        break
                    h0 -= 1
                    if any(c["x0"] <= label_left + 2 * hm for c in above):
                        break
            carried, joined_rows = None, None
            if carry is not None and floor <= carry < start:
                h0, carried, joined_rows = carry, carry, joined
            carry = joined = None
            if carried is not None and carried not in body_idx:
                year_rows = year_rows + [rows[carried]]
            cols = _prune_year_columns(_columns(body + [r for r in year_rows if r not in body]), body, year_rows)
            if len(cols) >= 2:
                grid = []
                for k in range(h0, end + 1):
                    r = [""] * len(cols)
                    for c in rows[k]:
                        a = _assign(c, cols)
                        r[a] = (r[a] + " " + c["text"]).strip()
                    grid.append(r)
                cells_all = [c for k in range(h0, end + 1) for c in rows[k]]
                num_cols = _merge([[c["x0"], c["x1"]] for row in body for c in row if c["num"]])
                value_cols = {k: [min(c["x0"] for c in cs), max(c["x1"] for c in cs)] for k in range(len(cols))
                              if (cs := [c for row in body for c in row if c["num"] and _assign(c, cols) == k])}
                year_spans = [dict(s, row=k - h0) for k in range(h0, end + 1)
                              if kinds[k] == "num" and _years(rows[k]) is not None
                              for s in _year_spans(rows[k], value_cols)]
                # the year is written into each column it covers when every one of them has its own column header
                # under it ("Temporary difference | Tax effect", "NZD | USD | EUR", "Impact on profit | on equity"):
                # those headers are the evidence that the columns are the year's parts. Otherwise review.
                # A column with its own header on the year's row is not the year's ("2024 | Movement | 2023",
                # lk_ceylon p215); header rows end at the first row with a figure under the year (a header may hold
                # digits: "100 bp increase", ae_adq p118).
                spans_filled = []
                for s in year_spans:
                    s["cols"] = [k for k in s["cols"] if grid[s["row"]][k] in ("", s["text"])]
                    sub = []
                    for r in grid[s["row"] + 1:]:
                        if any(FIGURE.match(r[k]) for k in s["cols"]):
                            break
                        sub.append(r)
                    if sub and all(any(r[k] for r in sub) for k in s["cols"]):
                        for k in s["cols"]:
                            grid[s["row"]][k] = s["text"]
                        spans_filled.append(s)
                year_spans = [s for s in year_spans if s not in spans_filled and len(s["cols"]) >= 2]
                header_spans = []
                if bands:
                    label_right = max((c["x1"] for r in body for c in r if not c["num"] and c["x1"] < value_x0),
                                      default=0.0)
                    for s in _heading_spans(rows, h0, start, value_cols, label_right, bands, hm):
                        # written into each covered column whose cell on that row is empty or holds the heading
                        # (not `j`: it holds the run's next row index, read after this block)
                        if all(grid[s["row"]][col] in ("", s["text"]) for col in s["cols"]):
                            for col in s["cols"]:
                                grid[s["row"]][col] = s["text"]
                            header_spans.append(s)
                checks = []  # header associations this reader could not verify: review, with the source box
                if carried is not None:
                    # the moved header row is kept only as a verified association: each of its figures (years)
                    # sits over a value column of this table and no two share one
                    figs = [c for c in rows[carried] if c["num"]]
                    hit = [next((k for k, (a, b) in value_cols.items() if min(b, c["x1"]) - max(a, c["x0"]) > 0),
                                None) for c in figs]
                    if None in hit or len(set(hit)) != len(hit):
                        checks.append(("row 1: year header taken from above this table's title rows, but its "
                                       "years do not each sit over one value column; column headers not verified",
                                       [_box(rows[carried])]))
                if joined_rows is not None:
                    first, last = joined_rows
                    checks.append((f"rows 1-{last - first + 1}: a short table under its own header is kept with the "
                                   "table below it; which header the rows below belong to is not verified",
                                   [_box(rows[k]) for k in range(first, last + 1)]))
                if header_cut is not None:
                    checks.append((f"column headers continue above the {MAX_STACKED_HEADER} header rows kept; "
                                   "header not verified", [_box(rows[header_cut])]))
                if value_cols:
                    vx0 = min(a for a, _ in value_cols.values())
                    vx1 = max(b for _, b in value_cols.values())
                    ty0, ty1 = _top(rows[h0]), _bottom(rows[end])
                    inside = [w for w in rotated if vx0 <= (w["box"][0] + w["box"][2]) / 2 <= vx1
                              and ty0 <= (w["box"][1] + w["box"][3]) / 2 <= ty1]
                    if inside:
                        checks.append((f"{len(inside)} rotated words inside the value area were not placed in the "
                                       "table; cells not verified", [w["box"] for w in inside]))
                out.append({"checks": [{"note": n, "box": [round(min(b[0] for b in bs), 1),
                                                            round(min(b[1] for b in bs), 1),
                                                            round(max(b[2] for b in bs), 1),
                                                            round(max(b[3] for b in bs), 1)]}
                                       for n, bs in checks],
                            "header_carried": carried is not None,
                            "rows": grid,
                            "bbox": [round(min(c["x0"] for c in cells_all), 2),
                                     round(min(c["y0"] for c in cells_all), 2),
                                     round(max(c["x1"] for c in cells_all), 2),
                                     round(max(c["y1"] for c in cells_all), 2)],
                            "spans": _spans([rows[k] for k in range(h0, end + 1)], cols, num_cols, 0),
                            # geometry for image checks of empty value cells (printed dash vs blank)
                            "row_y": [[_top(rows[k]), _bottom(rows[k])] for k in range(h0, end + 1)],
                            "value_rows": [kinds[k] == "num" for k in range(h0, end + 1)],
                            "repeated_headers": [k - h0 for k in repeats],
                            "year_spans": year_spans,  # unresolved: review
                            "year_spans_filled": spans_filled,
                            "header_spans": header_spans,  # headings over 2+ columns, placed by a drawn band
                            "value_cols": value_cols})
        # after a split the rows between this table and the repeated year header may hold the next table's column
        # header; only rows that reach the value columns are taken (see the header walk above)
        floor, soft = end + 1, (j if broke else end + 1)
        i = j if broke else end + 1
        if handoff is not None:
            carry, i = handoff
            floor = soft = carry
        if i <= start:
            # the scan must move past the table it just read: a backward step re-reads the same rows forever (27 Nov
            # 2026: a span loop reused `j`, lk_ceylon p210 hung and ran out of memory). Fail the page, never drop rows
            raise RuntimeError(f"table scan did not advance: next row {i} after a table starting at row {start}")
    return out


def _box(cells: list[dict]) -> list[float]:
    return [min(c["x0"] for c in cells), _top(cells), max(c["x1"] for c in cells), _bottom(cells)]


GRID_ANCHOR_PT = 4.0  # cell edges within this many points count as the same column edge
GRID_MIN_ROWS = 3
SHORT_CELL = 25  # characters: a 2-cell row is a table row only when both cells are this short
VALUE_COLUMN_MIN = 2  # aligned value cells needed: multi-column prose aligns, but its cells are not values
WIDE_ROW_CELLS = 4  # rows this wide: 2 of them sharing column edges are already a grid
LIST_MARKER = re.compile(r"^(\(?[0-9a-zA-Z]{1,3}[.)]|[0-9]+(\.[0-9]+)*\.?|[-•])$")


def _baseline_rows(words: list[dict]) -> list[list[dict]]:
    """Words grouped into visual rows by vertical centre (pdfium may emit each table cell as its own line)."""
    ws = sorted((w for w in words if w["box"]), key=lambda w: (w["box"][1] + w["box"][3]) / 2)
    rows: list[list[dict]] = []
    for w in ws:
        c, hgt = (w["box"][1] + w["box"][3]) / 2, max(1.0, w["box"][3] - w["box"][1])
        if rows:
            r = rows[-1]
            rc = sum((x["box"][1] + x["box"][3]) / 2 for x in r) / len(r)
            if abs(c - rc) < 0.5 * hgt:
                r.append(w)
                continue
        rows.append([w])
    return rows


def grid_evidence(geometry: dict) -> dict:
    """Local grid/alignment evidence on a page, from the words already read (no rendering, ~1 ms).

    A row is a line split into 2+ cells by gaps wider than the line's normal word spacing; a row counts only if
    at least one of its cells is short or holds a digit (two-column prose gives two long text cells: no row).
    Evidence: the largest number of rows sharing 2+ column edges (left or right, within GRID_ANCHOR_PT).
    Added 26 Nov 2026 after real labels (benchmarks/labels/table-candidates-v1.jsonl): the number-count
    candidate rule fired on prose pages of an annual report; candidates now also need this evidence."""
    rows = []
    value_edges: collections.Counter = collections.Counter()
    for ws in _baseline_rows(geometry["words"]):
        if len(ws) < 2:
            continue
        ws.sort(key=lambda w: w["box"][0])
        hm = max(1.0, sorted(w["box"][3] - w["box"][1] for w in ws)[len(ws) // 2])
        gaps = [b["box"][0] - a["box"][2] for a, b in zip(ws, ws[1:], strict=False)]
        # word spacing from the smallest quarter of gaps: in a row of figures most gaps ARE column gaps
        space = sorted(gaps)[len(gaps) // 4] if gaps else 0.0
        cut = max(1.0 * hm, 3.0 * max(space, 0.5))
        cells, cur = [], [ws[0]]
        for g, w in zip(gaps, ws[1:], strict=True):
            if g > cut:
                cells.append(cur)
                cur = [w]
            else:
                cur.append(w)
        cells.append(cur)
        if len(cells) < 2:
            continue
        texts = [" ".join(w["text"] for w in c) for c in cells]
        if LIST_MARKER.match(texts[0]):  # "5." / "(a)" / "4.23.2" before a paragraph: a list, not a cell
            cells, texts = cells[1:], texts[1:]
        if len(cells) < 2:
            continue
        if len(cells) == 2 and max(len(t) for t in texts) > SHORT_CELL:
            continue  # two columns of prose (or a heading beside prose), not a two-column table
        if not any(len(t) <= SHORT_CELL for t in texts):
            continue
        edges = set()
        for c in cells:
            edges.add(("L", round(c[0]["box"][0] / GRID_ANCHOR_PT)))
            edges.add(("R", round(c[-1]["box"][2] / GRID_ANCHOR_PT)))
        rows.append((edges, len(cells)))
        for c, t in zip(cells, texts, strict=True):
            if VAL.match(t.strip()):
                value_edges[round(c[-1]["box"][2] / GRID_ANCHOR_PT)] += 1
    # a value column: 2+ value cells (amount, ratio, percentage) sharing a right edge (one bucket either side)
    value_rows = max((value_edges[k - 1] + value_edges[k] + value_edges[k + 1] for k in value_edges), default=0)
    best, has = 0, False
    for i, (e, n) in enumerate(rows):
        # rows sharing 2+ column edges with this one (one bucket of tolerance either side)
        sharing = [m for j, (r, m) in enumerate(rows)
                   if j != i and sum(1 for k, v in e if any((k, v + d) in r for d in (-1, 0, 1))) >= 2]
        best = max(best, 1 + len(sharing))
        wide = [m for m in sharing if m >= WIDE_ROW_CELLS]
        has = has or 1 + len(sharing) >= GRID_MIN_ROWS or (n >= WIDE_ROW_CELLS and len(wide) >= 1)
    return {"grid_rows": best, "value_rows": value_rows, "has_grid": has and value_rows >= VALUE_COLUMN_MIN}


RULE_STACK_MIN = 3  # stacked horizontal rules / bars with text between: a ruled or banded table


def ruling_evidence(page, geometry: dict) -> int:
    """Horizontal rules and filled bars in the content area (not the top 12% band, not the bottom 6%), at least
    15% of the page wide and at most 25 pt tall, stacked over one another with 2+ text lines between the first and
    the last. Returns the largest stack (0: none). Catches ruled tables whose cells do not align as text, e.g. a
    3-row covenant grid (uk_dwf p137) or a governance table of long text cells (lk_eb_creasy p58)."""
    import pypdfium2.raw as raw

    w, h = page.get_size()
    els = []
    for o in page.get_objects(filter=[raw.FPDF_PAGEOBJ_PATH], max_depth=5):
        left, bottom, right, top = o.get_bounds()
        y0, y1 = h - top, h - bottom
        if right - left < 0.15 * w or y1 - y0 > 25 or y0 < 0.12 * h or y1 > 0.94 * h:
            continue
        els.append((y0, y1, left, right))
    els.sort()
    boxes = [ln["box"] for ln in geometry["lines"] if ln["box"]]
    best = 0
    for i, (t0, b0, l0, r0) in enumerate(els):
        stack = [e for e in els[i:] if min(r0, e[3]) - max(l0, e[2]) >= 0.5 * min(r0 - l0, e[3] - e[2])
                 and e[0] - b0 < 400]
        if len(stack) < 2:
            continue
        last = stack[-1][0]
        between = sum(1 for bx in boxes if bx[1] >= t0 and bx[3] <= last + 2 and min(r0, bx[2]) > max(l0, bx[0]))
        if between >= 2:
            best = max(best, len(stack))
    return best


SERIAL_MIN_ROWS = 5  # a first column with this many plain integers is treated as a row sequence (1, 2, 3, ...)


def sequence_gaps(rows: list[list[str]]) -> list[str]:
    """Breaks in a numbered table's serial column, reported, never filled: a blank serial cell between n and n+2,
    or a jump of exactly one number (n, n+2). Real case, 26 Nov 2026: in_rec_sanction p3 repayment schedule lost
    instalment 34 (blank cell between 33 and 35) while the row's other cells were present and the page passed."""
    col = None
    for c in range(min(3, max((len(r) for r in rows), default=0))):
        if sum(1 for r in rows if c < len(r) and r[c].strip().isdigit()) >= SERIAL_MIN_ROWS:
            col = c
            break
    if col is None:
        return []
    seq = [(i, r[col].strip() if col < len(r) else "") for i, r in enumerate(rows)]
    nums = [(i, int(v)) for i, v in seq if v.isdigit()]
    out = []
    for (i, a), (j, b) in zip(nums, nums[1:], strict=False):
        between = [k for k, v in seq[i + 1:j] if not v]
        if b == a + 2 and between:
            out.append(f"row {between[0] + 1}: serial cell blank between {a} and {b}")
        elif b == a + 2:
            out.append(f"serial {a + 1} missing between rows {i + 1} and {j + 1}")
    return out
