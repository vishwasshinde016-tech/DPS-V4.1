"""PDF route: every page is classified on its own and read the cheapest way that is still reliable.

DIGITAL         text layer (single-pass native geometry), no OCR
HYBRID          text layer + flow D lines whose words the layer lacks (full-page OCR: region OCR lost ~8% of text)
OCR_LAYER       a cheap flow D first pass checks the old layer; kept only if it agrees, numbers included
                (layers.py). A rejected layer is read again by full flow D and replaced.
SCANNED/BROKEN  flow D
BLANK           nothing to read (recorded, not dropped)

Pipeline (measured, benchmarks/): pages are analysed in ranges (in parallel for long documents); OCR pages are sent
to the warm OCR pool as soon as their range is analysed, so analysis, OCR and table reading overlap.
Tables: geometry-first (geotable.py) from the words already read: text-layer pages from native words, OCR pages
from flow D's line boxes. A table-like digital page where geometry finds nothing gets camelot stream as a second
opinion. A scanned table page where geometry finds nothing goes to TableFormer when the heavy venv is installed.
"""

from __future__ import annotations

import re
import time
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FuturesTimeout
from pathlib import Path

from ctsdps.parsing.common import ParseResult
from ctsdps.parsing.pdf import flowd
from ctsdps.parsing.pdf.analyze import AnalysisPool, analyze_range
from ctsdps.parsing.pdf.geotable import FIGURE, YEAR, extract_tables, sequence_gaps
from ctsdps.parsing.pdf.layers import decide_old_layer, hybrid_merge
from ctsdps.parsing.pdf.ocr_pool import OcrPool, OcrUnavailable
from ctsdps.parsing.pdf.tables import TableFormer, flow_t_camelot_stream, looks_like_table_page, structure_score
from ctsdps.udr.schemas import Block, ContentUnit, HeaderSource, HeaderSpan, Locator, Table

OCR_KINDS = ("SCANNED", "HYBRID", "OCR_LAYER", "BROKEN")
# deadlines on waiting for a worker (s): the slowest genuine page seen took 86 s under 90% host load (in_rec_sanction
# p3, 300 DPI retries); a page past this holds its worker, so the page fails with the reason and the workers restart
OCR_PAGE_DEADLINE_S = 600
OCR_WAIT_SLICE_S = 5.0  # how often a wait looks at which pages are running
OCR_MAX_RESTARTS = 3  # worker restarts allowed per document before the remaining pages fail with the reason
# no page result and no start report from any worker for this long: the pool is stuck even if no start was seen
OCR_NO_PROGRESS_S = OCR_PAGE_DEADLINE_S + 120
TABLE_CHECK_DEADLINE_S = 300
PX_TO_PT = 72 / flowd.DPI
PARALLEL_FROM_PAGES = 48  # shorter documents are analysed inline (process start-up would cost more than it saves)
OUTSIDE_PAGE_WARN = 10  # alphanumeric words off the page before TEXT_OUTSIDE_PAGE is raised (a stray marker is not)
RANGE_PAGES = 24
ANALYSE_RANGE_DEADLINE_S = 600  # native analysis of one range takes seconds; past this its worker is stuck


def _page_id(n: int) -> str:
    return f"PAGE-{n:05d}"


def _native_blocks(page_no: int, lines: list[dict], method: str) -> list[Block]:
    return [Block(block_id=f"P{page_no:05d}-B{k:04d}", block_type="line", reading_order=k, text=ln["text"],
                  source_method=method, locator=Locator(kind="pdf_page", page=page_no, bbox=ln["box"]))
            for k, ln in enumerate(lines, 1)]


def _block_text(b: dict) -> str:
    return b["text"] if b["type"] != "table" else "\n".join(" | ".join(r) for r in b["rows"])


def _ocr_blocks(page_no: int, layout: list[dict], start: int = 1, method: str = "flow_d_ocr") -> list[Block]:
    out = []
    for k, b in enumerate(layout, start):
        xs = [p[0] for ln in b["lines"] for p in ln["box"]]
        ys = [p[1] for ln in b["lines"] for p in ln["box"]]
        bbox = [round(min(xs) * PX_TO_PT, 2), round(min(ys) * PX_TO_PT, 2),
                round(max(xs) * PX_TO_PT, 2), round(max(ys) * PX_TO_PT, 2)] if xs else None
        out.append(Block(block_id=f"P{page_no:05d}-B{k:04d}", block_type=b["type"], reading_order=k,
                         text=_block_text(b), source_method=method,
                         confidence=min((ln["conf"] for ln in b["lines"]), default=None),
                         locator=Locator(kind="pdf_page", page=page_no, bbox=bbox)))
    return out


def _ocr_words(lines: list[dict]) -> list[dict]:
    """flow D line boxes (200-DPI pixels) as geometry words in PDF points, for geotable."""
    out = []
    for ln in lines:
        xs, ys = [p[0] for p in ln["box"]], [p[1] for p in ln["box"]]
        out.append({"text": ln["text"], "conf": ln["conf"],
                    "box": [min(xs) * PX_TO_PT, min(ys) * PX_TO_PT, max(xs) * PX_TO_PT, max(ys) * PX_TO_PT]})
    return out


REGION_COVER = 0.5  # a table region counts as read when extracted tables cover this share of its area


def _area(b) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _cover(tb, rb) -> float:
    """Share of region rb's area inside table box tb."""
    inter = [max(tb[0], rb[0]), max(tb[1], rb[1]), min(tb[2], rb[2]), min(tb[3], rb[3])]
    return _area(inter) / max(1e-6, _area(rb)) if inter[2] > inter[0] and inter[3] > inter[1] else 0.0


class _PageStalled(Exception):
    """An OCR page ran past its deadline."""


def _contained_ocr_tables(lines: list[dict], p: dict) -> tuple[list[dict], dict | None]:
    """_ocr_tables, with a failure kept on its page: the page keeps its OCR text and blocks, has no geometry tables,
    and records the error (p["table_error"]) for review; the document goes on with the next page."""
    try:
        return _ocr_tables(lines, p["width"])
    except Exception as e:  # noqa: BLE001 - one page's table reader failing must not fail the document
        p["table_error"] = f"{type(e).__name__}: {e}"
        return [], None


def _ocr_tables(lines: list[dict], width: float) -> tuple[list[dict], dict]:
    """Geometry tables on flow D lines, checked region by region against flow D's own layout.

    flow D's reconstruct lays out every run of 3+ rows with 3+ cells as a table block. Each such region must be
    covered by an extracted table. An uncovered region is read again on its own words, where 2 value rows are
    enough (the region is already known to be tabular); a region still not read is returned as unresolved with its
    box and rows as evidence. Real defect, 27 Nov 2026: ae_adq p118 had 3 tables, geometry kept 2 (the 2-row
    swaps table fell under the 3-value-row rule) and the page passed because any saved table resolved it."""
    words = _ocr_words(lines)
    tables = extract_tables(words, width)
    ledger = {"regions": 0, "covered": 0, "recovered": 0, "unresolved": []}
    for b in flowd.reconstruct(lines):
        if b["type"] != "table":
            continue
        g = [flowd._line_geom(ln) for ln in b["lines"]]
        reg = [round(min(x[0] for x in g) * PX_TO_PT, 2), round(min(x[1] for x in g) * PX_TO_PT, 2),
               round(max(x[2] for x in g) * PX_TO_PT, 2), round(max(x[3] for x in g) * PX_TO_PT, 2)]
        ledger["regions"] += 1
        if sum(_cover(t["bbox"], reg) for t in tables) >= REGION_COVER:
            ledger["covered"] += 1
            continue
        inside = [w for w in words if reg[0] - 2 <= (w["box"][0] + w["box"][2]) / 2 <= reg[2] + 2
                  and reg[1] - 2 <= (w["box"][1] + w["box"][3]) / 2 <= reg[3] + 2]
        extra = [t for t in extract_tables(inside, width, min_num_rows=2) if _cover(t["bbox"], reg) >= REGION_COVER]
        if extra:
            for t in extra:
                t["notes"] = ["read again on its own region: the whole-page pass missed it"]
            tables += extra
            ledger["recovered"] += 1
        else:
            values = [w for w in inside if re.search(r"\d", w["text"])
                      and not re.fullmatch(r"\s*(19|20)\d\d\s*", w["text"])]
            # no value in the region: a header block whose table did not take it (ae_adq p120: the column
            # headers FVTPL, FVTOCI ... stayed off the saved table)
            ledger["unresolved"].append({"bbox": reg, "rows": b["rows"], "kind": "values" if values else "headers"})
    tables.sort(key=lambda t: t["bbox"][1])
    return tables, ledger


UNIT_ROW = re.compile(r"((aed|usd|eur|gbp|inr|rs|sar|qar|kwd|omr|bhd|egp)?(million|thousand|billion|000|mn|bn|m)?)+")


def _unit_only(text: str) -> bool:
    """A header cell made only of currency/scale words ("AED' AED' million AED' million"): the same unit sits over
    every column it covers, so no column association is at stake."""
    t = re.sub(r"[^a-z0-9]", "", text.lower())
    return bool(t) and UNIT_ROW.fullmatch(t) is not None and any(u in t for u in ("million", "thousand", "billion",
                                                                                   "000", "mn", "bn"))


def _label_overflow(words: list[dict], label: str, box: list[float]) -> bool:
    """True when the ink in an empty value cell is the row's own label running into the column (ae_adq p64, p91):
    every read word overlapping the cell is part of column 0's text, so it is not a value."""
    hit = [w for w in words if _cover(w["box"], box) >= 0.3]
    return bool(hit) and all(w["text"].strip() and w["text"].strip() in label for w in hit)


def _glyph_guard(tables: list[dict], words: list[dict]) -> None:
    """A header or value cell (column 1+) that still mixes ASCII and non-ASCII letters after flow D's re-reads is
    not taken as read: the table goes to review with the cell's box (ae_adq p118 kept "AÊD' million" over
    the 2023 carrying amount and passed). Column 0 labels may be genuinely accented names and are not held."""
    for t in tables:
        for r, row in enumerate(t["rows"]):
            for c, v in enumerate(row):
                if c == 0 or not v or not flowd.odd_glyph(v):
                    continue
                at = next((w["box"] for w in words if w["text"].strip() == v.strip()
                           and _cover(t["bbox"], w["box"]) > 0.5), t["bbox"])
                t["status"] = "REVIEW_REQUIRED"
                t.setdefault("notes", []).append(
                    f"row {r + 1} column {c + 1}: {v!r} has a character not confirmed on the image, not verified; "
                    f"evidence box {[round(x, 1) for x in at]}")


def _repeated_header_review(tables: list[dict]) -> None:
    """A year header repeated inside one geometry table: maybe two tables, maybe one; not split on a guess
    (no break row before it, or the part after the break is too short to be a table on its own)."""
    for t in tables:
        for r in t.get("repeated_headers", []):
            t["status"] = "REVIEW_REQUIRED"
            t.setdefault("notes", []).append(
                f"row {r + 1}: year header {' | '.join(v for v in t['rows'][r] if v)} repeats inside the table, "
                f"table boundary not verified; evidence box "
                f"{[round(v, 1) for v in (t['bbox'][0], t['row_y'][r][0], t['bbox'][2], t['row_y'][r][1])]}")
        for s in t.get("year_spans", []):
            t["status"] = "REVIEW_REQUIRED"
            t.setdefault("notes", []).append(
                f"row {s['row'] + 1}: year header '{s['text']}' sits between value columns, which columns it covers "
                f"not verified; evidence box {[round(v, 1) for v in s['box']]}")
        for c in t.get("checks", []):
            t["status"] = "REVIEW_REQUIRED"
            t.setdefault("notes", []).append(f"{c['note']}; evidence box {c['box']}")
        for s in t.get("year_spans_filled", []):
            t.setdefault("notes", []).append(
                f"row {s['row'] + 1}: year header '{s['text']}' is centred over {len(s['cols'])} columns that each "
                f"have their own header below it; written into each")


TEXT = re.compile(r"[^\W\d_]{2}")  # two letters: a word, not a figure, a unit sign or "n/a"
DATE = re.compile(r"^\(?\d{1,2}[./]\d{1,2}[./]\d{2,4}\)?$")  # "16.12.2024": a date, not an amount (lk_sierra p90)
RATE = re.compile(r"^[+-]?\s?\d{1,2}(\.\d{1,2})?%$")  # "1%", "0.5%": a scenario in a heading, not an amount


def _counted(row: list[str], k: int) -> bool:
    """A figure in cell k that is a value: not a year (a row label or a header), and to the right of the row's
    first word, so a section number in front of its title ("25 | LONG TERM LOANS", lk_sierra p139; "5. | Operating
    Profit", lk_ceylon p202) is not read as the table's first value."""
    if k >= len(row) or not FIGURE.match(row[k]) or YEAR.match(row[k]) or DATE.match(row[k]):
        return False
    first_word = next((j for j, c in enumerate(row) if TEXT.search(c)), None)
    return first_word is None or k > first_word


def _first_body_row(t: dict) -> int | None:
    """The first row holding a value (see _counted) in a value column: rows above it are the header. A figure with
    words after it in the same row is prose or a reference, not a value ("disclosed in Note | 32.1 | - Financial
    instruments", lk_ceylon p218; "Total STVR awarded | 1,2 | Cash payable", au_asx p60), and a row whose only
    figure is a small rate beside words in a value column is a header line ("Change in Interest Rate by | 1%",
    lk_ceylon p234). If no row qualifies, the first row with any value is the body, so a table whose rows end in a
    text column is still checked for headers."""
    vc, vr = t.get("value_cols") or {}, t.get("value_rows", [])
    first = None
    for r, row in enumerate(t["rows"]):
        if vr[r:r + 1] != [True]:
            continue
        hits = [k for k in vc if _counted(row, k)]
        if not hits:
            continue
        first = r if first is None else first
        if any(TEXT.search(c) for c in row[max(hits) + 1:]):
            continue
        if len(hits) == 1 and RATE.match(row[hits[0]]) and any(k < len(row) and TEXT.search(row[k]) for k in vc):
            continue
        return r
    return first


def _missing_headers(t: dict) -> list[int]:
    """Value columns holding values in the body with no header text above the first body row: their values have
    no year, entity or measure in the UDR (38 of 464 PASSED geometry tables on the audit set, 27 Nov 2026). A
    column of row-label years or section numbers holds no values (ae_adq p118: 2024 / 2023 down the first
    column) and needs no header."""
    vc, fv = t.get("value_cols") or {}, _first_body_row(t)
    if not vc or fv is None:
        return []
    rows = t["rows"]
    return [k for k in sorted(vc) if any(_counted(rows[r], k) for r in range(fv, len(rows)))
            and not any(_heading(rows[r][k]) for r in range(fv) if k < len(rows[r]))]


def _heading(v: str) -> bool:
    """Header text: a word, a year, a rate or a sign ("%", "$"); an amount above the body is not a heading, and
    neither is a nil dash (lk_sierra p90: "-" rows above 598,078 had passed as its header)."""
    v = v.strip()
    if not v or v.strip("-–— ") == "":
        return False
    return not FIGURE.match(v) or bool(YEAR.match(v)) or bool(RATE.match(v))


PROSE_ROWS = 2  # at least this many rows, and at least half the rows with figures, have words both sides
# of a figure; a numbered list ("1. | To re-elect") or a numbered sub-note ("1.1 | Item | 100") does not


def _prose_review(t: dict) -> None:
    """Figures inside running text: a prose or chart region read as a table (lk_sierra p35: "rose from Rs. | 5.03
    billion to Rs. | 6.21 | | managing risk."; chart ticks beside the narrative). Its numbers are not linked to
    rows and columns, so the table is held with its box. A figure counts only when words sit on both sides of it in
    the row and its own column holds words in other body rows: a table with a text column after its figures keeps
    each column to one kind (ae_adq p88 "18.7% | Fair value through OCI"; au_asx p121 "100% | Australian";
    lk_ceylon p215 "100% | - | 100% | Provides storage facilities.")."""
    fv = _first_body_row(t) or 0
    body = t["rows"][fv:]
    wordy = {k for row in body for k, c in enumerate(row) if TEXT.search(c)}
    runs = total = 0
    for row in body:
        words = [k for k, c in enumerate(row) if TEXT.search(c)]
        figs = [k for k, c in enumerate(row) if FIGURE.match(c) and not YEAR.match(c)]
        if not figs:
            continue
        total += 1
        runs += bool(words) and any(words[0] < k < words[-1] and k in wordy for k in figs)
    if runs >= PROSE_ROWS and 2 * runs >= total:
        t["status"] = "REVIEW_REQUIRED"
        t.setdefault("notes", []).append(
            f"{runs} of {total} rows with figures run on into words: a prose or chart region read as a table, which "
            f"row and column each figure belongs to is not verified; evidence box "
            f"{[round(v, 1) for v in t['bbox']] if t.get('bbox') else None}")


DASH = re.compile(r"^[-–—]$")


def _split_heading_review(t: dict) -> None:
    """A heading cut into columns: a bare dash between two heading cells in a header row is the dash of a range
    heading ("6 | - | 12 | months" for "6-12 months", lk_ceylon p231 maturity tables), so the header has more
    columns than the page prints and which column each body cell belongs to is not verified. A dash printed as a
    nil value sits in the body, below the first body row, and is not looked at here; nor is a row of nil dashes
    after its label ("Balance at the beginning of the year | - | -", lk_ceylon p211)."""
    fv = _first_body_row(t)
    for r in range(fv if fv is not None else 0):
        row = t["rows"][r]
        cut = [k for k in range(2, len(row) - 1) if DASH.match(row[k].strip())
               and row[k - 1].strip() and row[k + 1].strip() and not DASH.match(row[k + 1].strip())]
        if not cut:
            continue
        ys = t.get("row_y") or []
        y = ys[r] if r < len(ys) and ys[r] else (t["bbox"][1], t["bbox"][3]) if t.get("bbox") else None
        box = [round(v, 1) for v in (t["bbox"][0], y[0], t["bbox"][2], y[1])] if y and t.get("bbox") else None
        t["status"] = "REVIEW_REQUIRED"
        t.setdefault("notes", []).append(
            f"row {r + 1}: heading split into columns at a dash ("
            f"{' | '.join(row[cut[0] - 1:cut[0] + 2])}): the page prints fewer columns, which column each value "
            f"belongs to "
            f"is not verified; evidence box {box}")
        return


HEADER_ALIGN_PT = 4.0  # value column edges of two fragments within this many points: the same columns


def _same_columns(a: dict, b: dict) -> bool:
    va, vb = a.get("value_cols") or {}, b.get("value_cols") or {}
    if not va or sorted(va) != sorted(vb) or len(a["rows"][0]) != len(b["rows"][0]):
        return False
    return all(abs(va[k][1] - vb[k][1]) <= HEADER_ALIGN_PT or abs(va[k][0] - vb[k][0]) <= HEADER_ALIGN_PT
               for k in va)


def _carry_header(t: dict, src: dict, where: str) -> bool:
    """Header rows of the table this one continues (the last table of the previous page), when the value columns
    line up and this part has no words of its own in any value column: a local heading or a new section vetoes the
    carry and the table goes to review instead (lk_ceylon p234: an interest-rate sensitivity table under its own
    Group / Company, +1% / -1% heading had taken p233's Carrying amount 2024 / 2023 rows). The rows are copied above
    this table's rows; the note names the fragment they came from and t["_header_source"] the table and region
    where they were printed (a schedule over several pages points at its first page). Row numbers in notes
    written before are shifted to match."""
    vc = t.get("value_cols") or {}
    if any(k < len(row) and TEXT.search(row[k]) for row in t["rows"] for k in vc):
        return False
    fv = _first_body_row(src)
    if fv is None or _missing_headers(src) or not _same_columns(t, src):
        return False
    kept = [i for i in range(fv) if any(src["rows"][i][k] for k in src["value_cols"])]
    head = [list(src["rows"][i]) for i in kept]
    if not head:
        return False
    n = len(head)
    t["rows"] = head + t["rows"]
    # the spanning headings travel with the header rows they were printed in
    t["header_spans"] = ([dict(s, row=kept.index(s["row"])) for s in src.get("header_spans", []) if s["row"] in kept]
                         + [dict(s, row=s["row"] + n) for s in t.get("header_spans", [])])
    t["value_rows"] = [False] * n + t.get("value_rows", [])
    t["row_y"] = [None] * n + t.get("row_y", [])
    t["notes"] = [re.sub(r"^row (\d+)", lambda m: f"row {int(m.group(1)) + n}", x) for x in t.get("notes", [])]
    origin = src.get("_header_source") or {"table_id": src.get("_tid"), "page": src.get("_page"),
                                           "bbox": src.get("bbox")}
    t["_header_source"] = {**origin, "rows": n}
    t["notes"].insert(0, f"rows 1-{n}: column headers carried from {where} (printed on page {origin['page']} in "
                         f"{origin['table_id']}): same value columns (edges within {HEADER_ALIGN_PT:g} pt); this part "
                         f"has no heading words of its own")
    return True


def _header_source(t: dict) -> HeaderSource | None:
    h = t.get("_header_source")
    if not h:
        return None
    return HeaderSource(table_id=h["table_id"], rows=h["rows"],
                        locator=Locator(kind="pdf_page", page=h["page"], bbox=h["bbox"]))


def _header_review(t: dict) -> None:
    missing = _missing_headers(t)
    if not missing:
        return
    fv = _first_body_row(t)
    vc = t["value_cols"]
    y1 = t["row_y"][fv][1] if t.get("row_y") and t["row_y"][fv] else t["bbox"][3]
    box = [round(min(vc[k][0] for k in missing), 1), round(t["bbox"][1], 1),
           round(max(vc[k][1] for k in missing), 1), round(y1, 1)]
    t["status"] = "REVIEW_REQUIRED"
    t.setdefault("notes", []).append(
        f"no column header over value column(s) {', '.join(str(k + 1) for k in missing)}: which year, entity or "
        f"measure the values belong to is not verified; evidence box {box}")


def _check_tables(ocr: OcrPool, path: Path, index: int, tables: list[dict], lines: list[dict] | None = None) -> float:
    """Image checks on the OCR tables of one page (flowd.table_check, one 300 DPI render):

    - text cells covering 2+ value columns are split when the image confirms it; otherwise, when other value
      columns of the same row carry their own text, the cell has swallowed a column's header and the table goes
      to review with the cell's box. A cell alone on its row is a group header and stays as it is.
    - empty cells in value rows and value columns: a printed dash becomes "-" (ae_adq p89: every nil dash was an
      empty cell, so a printed nil and a missing value looked the same); unread ink sends the table to review."""
    words = _ocr_words(lines or [])
    _glyph_guard(tables, words)
    todo = []
    for t in tables:
        for s in t.get("spans", []):
            if not _unit_only(s["text"]):
                todo.append((t, s))
            elif any(v for c, v in enumerate(t["rows"][s["row"]]) if c and v.strip() != s["text"].strip()):
                # not split: a cut through repeated unit words cannot be told right from wrong (ae_adq p72 read
                # "AED' AED' million" as AED'AED' | million), and every column it covers has the same unit
                t.setdefault("notes", []).append(
                    f"row {s['row'] + 1}: unit text '{s['text']}' covers {len(s['cols'])} value columns, kept as "
                    "one cell (the same unit for each column)")
    empties = [(t, r, c) for t in tables for r, row in enumerate(t["rows"])
               if _body_row(t, r) for c in t.get("value_cols", {}) if not row[c]]
    empties = [(t, r, c) for t, r, c in empties
               if not _label_overflow(words, t["rows"][r][0], _cell_box(t, r, c))]
    if not todo and not empties:
        return 0.0
    t0 = time.perf_counter()
    req = {"splits": [{"text": s["text"], "box": [v / PX_TO_PT for v in s["box"]],
                       "cols": [[a / PX_TO_PT, b / PX_TO_PT] for a, b in s["col_spans"]]} for _, s in todo],
           "empties": [{"box": [v / PX_TO_PT for v in _cell_box(t, r, c)]} for t, r, c in empties]}
    try:
        got = ocr.submit_table_check(path, index, req).result(timeout=TABLE_CHECK_DEADLINE_S)
    except Exception as ex:  # noqa: BLE001 - no image check: spanning cells stay unverified, empties unknown
        if isinstance(ex, FuturesTimeout):
            ocr.restart()  # the check holds a worker; OCR results were all collected before table checks run
        why = f"image check failed: {type(ex).__name__}"
        got = {"splits": [{"verified": False, "reason": why}] * len(todo), "empties": ["unchecked"] * len(empties)}
    _apply_splits(todo, got["splits"])
    label_rows: dict[tuple[int, int], list[str]] = {}
    for (t, r, _), kind in zip(empties, got["empties"], strict=True):
        if t.get("value_rows", [])[r:r + 1] != [True]:
            label_rows.setdefault((id(t), r), []).append(kind)
    for (t, r, c), kind in zip(empties, got["empties"], strict=True):
        row = t["rows"][r]
        if row[c]:
            continue
        if (id(t), r) in label_rows:
            # a labelled row with no number: filled only when every value column holds a printed dash. Anything
            # else stays as read: such a row is often a wrapped label's second line, whose band picks up the
            # previous row's figures (ae_adq p89 "ownership interest")
            if all(k == "dash" for k in label_rows[(id(t), r)]):
                row[c] = "-"
                t["dash_cells"] = t.get("dash_cells", 0) + 1
            continue
        if kind == "dash":
            row[c] = "-"
            t.setdefault("dash_cells", 0)
            t["dash_cells"] += 1
        elif kind != "blank":
            t["status"] = "REVIEW_REQUIRED"
            box = [round(v, 1) for v in _cell_box(t, r, c)]
            t.setdefault("notes", []).append(f"row {r + 1} column {c + 1}: empty cell, {kind} on the page, not "
                                             f"verified; evidence box {box}")
    for t in tables:
        if t.get("dash_cells"):
            t.setdefault("notes", []).append(f"{t['dash_cells']} empty value cells hold a printed dash on the image "
                                             "(one short horizontal bar), written as '-'")
    return time.perf_counter() - t0


def _body_row(t: dict, r: int) -> bool:
    """A value row, or a labelled row between the first and last value rows: a label whose values are all printed
    dashes has no number, so it is not a value row (ae_adq p145 "Other comprehensive income  -  -")."""
    vr = t.get("value_rows", [])
    if vr[r:r + 1] == [True]:
        return True
    first = next((k for k, v in enumerate(vr) if v), None)
    last = max((k for k, v in enumerate(vr) if v), default=None)
    return (first is not None and first < r < last and bool(t["rows"][r][0].strip())
            and not any(t["rows"][r][c] for c in t.get("value_cols", {})))


def _cell_box(t: dict, r: int, c: int) -> list[float]:
    """PDF-point box of row r's cell in value column c: the column's value-cell span by the row's height."""
    return [t["value_cols"][c][0], t["row_y"][r][0], t["value_cols"][c][1], t["row_y"][r][1]]


def _apply_splits(todo: list, res: list[dict]) -> None:
    for (t, s), r in zip(todo, res, strict=True):
        row = t["rows"][s["row"]]
        at = next((c for c, v in enumerate(row) if v.strip() == s["text"].strip()), None)
        targets = s["cols"]
        if r["verified"] and at is not None and all(not row[c] or c == at for c in targets):
            row[at] = ""
            for c, part in zip(targets, r["parts"], strict=True):
                row[c] = part
            t.setdefault("notes", []).append(
                f"row {s['row'] + 1}: '{s['text']}' split on the image into {' | '.join(r['parts'])}")
            continue
        others = [v for c, v in enumerate(row) if v and c != at and c != 0]
        if others:
            t["status"] = "REVIEW_REQUIRED"
            t.setdefault("notes", []).append(
                f"row {s['row'] + 1}: '{s['text']}' covers {len(targets)} value columns, column headers not "
                f"verified ({r.get('reason', '')}); evidence box {[round(v, 1) for v in s['box']]}")


def _analyse(path: Path, n_pages: int, pool: AnalysisPool | None):
    """Yields page analyses range by range, in page order."""
    ranges = [(str(path), s, min(n_pages, s + RANGE_PAGES)) for s in range(0, n_pages, RANGE_PAGES)]
    if pool is None or n_pages < PARALLEL_FROM_PAGES:
        for job in ranges:
            yield from analyze_range(job)
        return
    futures = [pool.get().submit(analyze_range, job) for job in ranges]
    for job, f in zip(ranges, futures, strict=True):
        try:
            got = f.result(timeout=ANALYSE_RANGE_DEADLINE_S)
        except FuturesTimeout:
            # a range that never returns: the document fails with the pages named (no page is silently skipped)
            pool.restart()
            raise RuntimeError(f"page analysis of pages {job[1] + 1}-{job[2]} did not finish within "
                               f"{ANALYSE_RANGE_DEADLINE_S} s; analysis workers restarted") from None
        yield from got


def parse_pdf(path: Path, result: ParseResult, ocr: OcrPool, tf: TableFormer, table_threshold: float,
              analysis: AnalysisPool | None = None) -> None:
    import pypdfium2 as pdfium

    t0 = time.perf_counter()
    pdf = pdfium.PdfDocument(str(path))
    try:
        n_pages = len(pdf)
    finally:
        pdf.close()

    # 1. analysis, with OCR submitted as pages become known (pipeline)
    pages: list[dict] = []
    futures: dict[int, Future] = {}
    ocr_error: str | None = None

    jobs: dict[int, tuple] = {}  # the job of each page's latest OCR submission, to resubmit after a worker restart

    def submit(i: int, mode: str) -> None:
        nonlocal ocr_error
        if ocr_error:
            return
        try:
            jobs[i] = (mode, None)
            futures[i] = ocr.submit(path, i, mode)
        except OcrUnavailable as ex:
            ocr_error = str(ex)
            result.warn("OCR_UNAVAILABLE", ocr_error)

    for p in _analyse(path, n_pages, analysis):
        pages.append(p)
        if p["kind"] in OCR_KINDS:
            submit(p["index"], "verify" if p["kind"] == "OCR_LAYER" else "full")
    result.metrics["seconds_analyse"] = round(time.perf_counter() - t0, 3)

    # 2. while OCR runs: second opinion on digital table pages where geometry found nothing
    t = time.perf_counter()
    camelot_pages = 0
    for p in pages:
        if p.get("table_candidate"):
            p["table_experts"] = ["geometry"]
        if p.get("table_candidate") and not p["tables"]:
            p["table_experts"].append("camelot_stream")
            job = flow_t_camelot_stream(path, p["index"] + 1, table_threshold)
            if job["tables"]:
                p["tables"] = [{"rows": rows, "bbox": None} for rows in job["tables"]]
                p["table_method"] = "camelot_stream"
                p["table_score"] = job["score"]
            camelot_pages += 1
    result.metrics["seconds_table_second_opinion"] = round(time.perf_counter() - t, 3)

    # 3. collect OCR; a rejected old layer is read again in full
    t = time.perf_counter()
    ocr_results: dict[int, dict] = {}
    ocr_failed: dict[int, str] = {}
    layer_decisions: dict[int, dict] = {}
    pending = dict(futures)
    reread: set[int] = set()
    running_since: dict[int, float] = {}  # without worker start reports: when a future was first seen running
    started_at = getattr(ocr, "started_at", None)
    last_start = getattr(ocr, "last_start", None)
    last_progress = time.monotonic()  # the latest page result received (or the start of this wait)
    restarts = 0
    while pending:
        i, fut = next(iter(pending.items()))
        del pending[i]
        try:
            while True:
                try:
                    r = fut.result(timeout=OCR_WAIT_SLICE_S)
                    break
                except FuturesTimeout:
                    # the deadline counts from when a page starts running, not from when this loop reaches it: a
                    # healthy page queued behind a stalled one is not blamed for it (Codex inbox 28 Nov 02:17)
                    # execution starts when a worker reports it (OcrPool.started_at): a future reads as running
                    # while still on the executor's call queue (Codex inbox 28 Nov 02:23)
                    now = time.monotonic()
                    began = started_at(fut) if started_at else (running_since.setdefault(id(fut), now)
                                                                if fut.running() else None)
                    if began is not None and now - began > OCR_PAGE_DEADLINE_S:
                        raise _PageStalled() from None
                    # no page finished and no worker reported a start for longer than a page may run: the pool
                    # makes no progress (a lost start report or a stuck pool), so this page fails with that
                    # reason; queued pages behind healthy work never reach this (Codex inbox 28 Nov 02:33)
                    seen = max(filter(None, (last_progress, last_start() if last_start else None)))
                    if now - seen > OCR_NO_PROGRESS_S:
                        raise _PageStalled("no OCR progress") from None
            last_progress = time.monotonic()
        except _PageStalled as stall:
            # a page that never returns holds its worker: the page fails with the reason, the workers restart, and
            # every page not yet returned is submitted again (pages already returned keep their results). After
            # OCR_MAX_RESTARTS restarts in one document the pages still out fail with the reason instead
            restarts += 1
            what = (f"no OCR progress for {OCR_NO_PROGRESS_S} s" if stall.args
                    else f"OCR ran over {OCR_PAGE_DEADLINE_S} s")
            ocr_failed[i] = f"{what}; worker restarted ({restarts} of {OCR_MAX_RESTARTS} restarts allowed)"
            last_progress = time.monotonic()
            ocr.restart()
            for j in list(pending):
                if pending[j].done() and pending[j].exception() is None:
                    continue  # returned before the restart: kept
                if restarts >= OCR_MAX_RESTARTS:
                    del pending[j]
                    ocr_failed[j] = f"OCR not attempted again: {OCR_MAX_RESTARTS} worker restarts in this document"
                    continue
                mode, prior = jobs[j]
                try:
                    pending[j] = ocr.submit(path, j, mode, prior)
                except Exception as ex:  # noqa: BLE001
                    del pending[j]
                    ocr_failed[j] = f"{type(ex).__name__}: {ex}"[:300]
            continue
        except Exception as ex:  # noqa: BLE001 - one page failing must not stop the document
            ocr_failed[i] = f"{type(ex).__name__}: {ex}"[:300]
            continue
        if r.get("mode") == "verify":
            p = pages[i]
            d = decide_old_layer(p["raw_text"], flowd.blocks_text(flowd.reconstruct(r["lines"])),
                                 p["measures"].get("margin_ints", []))
            d["checked_with"] = "flow_d_first_pass"
            layer_decisions[i] = d
            if d["keep_layer"]:
                ocr_results[i] = r
            elif i in reread:
                # a page is re-read in full once; a second "verify" answer would cycle forever
                ocr_failed[i] = "full OCR re-read returned a verify result again"
            else:
                reread.add(i)
                try:
                    jobs[i] = ("full", r.get("first_pass"))
                    pending[i] = ocr.submit(path, i, "full", r.get("first_pass"))
                except Exception as ex:  # noqa: BLE001
                    ocr_failed[i] = f"{type(ex).__name__}: {ex}"[:300]
            continue
        ocr_results[i] = r
    if ocr_error:
        for p in pages:
            if p["kind"] in OCR_KINDS and p["index"] not in ocr_results:
                ocr_failed.setdefault(p["index"], ocr_error)
    result.metrics["seconds_ocr_wait"] = round(time.perf_counter() - t, 3)

    # 4. assemble units and tables
    t = time.perf_counter()
    counts: dict[str, int] = {}
    hidden_pages: list[int] = []
    unresolved_tables: list[int] = []
    outside_pages: list[int] = []
    tf_pages = 0
    check_s, check_pages = 0.0, 0  # image checks of OCR tables (spanning headers, empty value cells)
    prev_last: tuple[int, dict] | None = None  # (page, last table) of the page before: a schedule continues
    for p in pages:
        i, kind, m = p["index"], p["kind"], p["measures"]
        no = i + 1
        counts[kind] = counts.get(kind, 0) + 1
        unit = ContentUnit(unit_id=_page_id(no), unit_type="page", index=no, kind=kind, width=p["width"],
                           height=p["height"], measures=m)
        tables: list[dict] = []
        regions: dict | None = None  # OCR pages: table regions flow D laid out vs regions read as tables
        table_method, table_status, table_notes = p.get("table_method", "geometry"), "PASSED", []
        # table-candidate ledger, kept apart from extracted tables: a candidate nothing could read must not pass
        candidate = bool(p.get("table_candidate")) and kind in ("DIGITAL", "HYBRID")
        experts = list(p.get("table_experts", []))
        if m.get("text_visible") is False:
            hidden_pages.append(no)  # one warning per file below; the page keeps its measures
        if m.get("words_outside_page", 0) >= OUTSIDE_PAGE_WARN:
            outside_pages.append(no)
        if kind == "BLANK":
            unit.method = "SKIPPED_BLANK"
        elif kind == "DIGITAL":
            unit.method, unit.text = "TEXT_LAYER", p["text"]
            unit.blocks = _native_blocks(no, p["lines"], "native")
            tables = p["tables"]
        elif i in ocr_failed:
            has_text = bool(p["text"].strip())
            unit.method = "TEXT_LAYER_AFTER_OCR_FAILED" if has_text else "OCR_FAILED"
            unit.text = p["text"]
            unit.blocks = _native_blocks(no, p["lines"], "native") if has_text else []
            unit.status = "REVIEW_REQUIRED" if has_text else "FAILED"
            unit.review_reasons.append(f"flow D failed: {ocr_failed[i]}")
            result.warn("OCR_FAILED", ocr_failed[i], unit.unit_id)
            tables = p["tables"]
        else:
            r = ocr_results[i]
            q = dict(r["quality"])
            q["ocr_seconds"] = r["seconds"]
            q["ocr_lines"] = len(r["lines"])
            unit.quality = q
            if kind == "OCR_LAYER" and layer_decisions.get(i, {}).get("keep_layer"):
                unit.quality.update({k: v for k, v in layer_decisions[i].items() if k != "keep_layer"})
                unit.method, unit.text = "LAYER_VERIFIED", p["text"]
                if m.get("text_visible") is False:
                    # the layer agrees with the image but is drawn squashed/invisible: its boxes point nowhere,
                    # so evidence boxes come from the OCR lines of the same page
                    unit.blocks = _ocr_blocks(no, flowd.reconstruct(r["lines"]), method="layer_verified")
                    unit.quality["evidence_boxes"] = "ocr_first_pass (layer boxes not visual)"
                else:
                    unit.blocks = _native_blocks(no, p["lines"], "layer_verified")
                if looks_like_table_page(p["text"]):
                    # layer boxes may be squashed: tables come from the OCR lines of the same page
                    tables, regions = _contained_ocr_tables(r["lines"], p)
                    check_s += _check_tables(ocr, path, i, tables, r["lines"])
                    check_pages += 1
                    table_method = "geometry_on_ocr_lines"
            else:
                layout = flowd.reconstruct(r["lines"])
                ocr_text = flowd.blocks_text(layout)
                if kind == "OCR_LAYER":
                    unit.quality.update({k: v for k, v in layer_decisions.get(i, {}).items() if k != "keep_layer"})
                    unit.method, unit.text = "LAYER_REPLACED_BY_OCR", ocr_text
                    unit.blocks = _ocr_blocks(no, layout)
                elif kind == "HYBRID":
                    mg = hybrid_merge(p["lines"], r["lines"], PX_TO_PT)
                    new = [r["lines"][k] for k in mg["new"]]
                    disputed = [r["lines"][k] for k in mg["disputed"]]
                    unit.method = "TEXT_LAYER+OCR_REGIONS"
                    # OCR-only regions are added in reading order; where OCR overlaps the page's own digital text
                    # and reads it differently, the text layer is kept (real pages, 26 Nov 2026: lk_cargills p9-p14
                    # disputes were OCR misreads such as "201O", "4Oth") and the OCR reading stays as evidence
                    unit.text = _merge_in_reading_order(p["lines"], new) if new else p["text"]
                    unit.quality.update(ocr_lines_added=len(new), ocr_lines_disputed=len(disputed),
                                        ocr_lines_disputed_numbers=len(mg["disputed_numbers"]),
                                        ocr_lines_duplicate=mg["duplicates"])
                    unit.blocks = (_native_blocks(no, p["lines"], "native")
                                   + _ocr_blocks(no, flowd.reconstruct(new), start=len(p["lines"]) + 1,
                                                 method="native+ocr")
                                   + _ocr_blocks(no, flowd.reconstruct(disputed),
                                                 start=len(p["lines"]) + len(new) + 1, method="ocr_disputed"))
                    if mg["disputed_numbers"] and m.get("text_visible") is False:
                        # the text layer is hidden or squashed: it cannot outrank what the page shows
                        unit.status = "REVIEW_REQUIRED"
                        unit.review_reasons.append(
                            f"{len(mg['disputed_numbers'])} OCR lines read numbers that differ from a hidden text "
                            "layer at the same position")
                    tables = p["tables"]
                else:
                    unit.method, unit.text = "FLOW_D_OCR", ocr_text
                    unit.blocks = _ocr_blocks(no, layout)
                if q.get("weak_lines_after_retry", 0) > 0:
                    unit.status = "REVIEW_REQUIRED"
                    unit.review_reasons.append(f"{q['weak_lines_after_retry']} OCR lines still under 0.85 "
                                               "confidence after the retry")
                if q.get("separator_suspects_after_retry", 0) > 0:
                    unit.status = "REVIEW_REQUIRED"
                    unit.review_reasons.append(f"{q['separator_suspects_after_retry']} OCR numbers grouped with '.' "
                                               "on a page that groups thousands with ',' (comma read as period?)")
                if q.get("skipped_regions", 0) > 0:
                    unit.status = "REVIEW_REQUIRED"
                    unit.review_reasons.append(f"{q['skipped_regions']} OCR retry regions could not be read")
                if q.get("unresolved_text_regions", 0) > 0:
                    unit.status = "REVIEW_REQUIRED"
                    unit.review_reasons.append(f"{q['unresolved_text_regions']} regions with text that could not be "
                                               "read even at 300 DPI")
                if q.get("passed") is False and unit.status == "PASSED":
                    # any other unresolved state flow D reports (final quality, after recovery)
                    unit.status = "REVIEW_REQUIRED"
                    unit.review_reasons.append(f"flow D quality not passed after retry (coverage "
                                               f"{q.get('coverage_after_retry', q.get('coverage'))})")
                if kind != "HYBRID" and (looks_like_table_page(ocr_text)
                                        or any(b["type"] == "table" for b in layout)):
                    candidate, experts = True, ["geometry_on_ocr_lines"]
                    tables, regions = _contained_ocr_tables(r["lines"], p)
                    check_s += _check_tables(ocr, path, i, tables, r["lines"])
                    check_pages += 1
                    table_method = "geometry_on_ocr_lines"
                    weak = [ln for ln in r["lines"] if ln["conf"] < flowd.CONF_MIN]
                    if not tables and tf.available:
                        experts.append("tableformer")
                        job = _tableformer(tf, path, no)
                        tf_pages += 1
                        tables = [{"rows": rows, "bbox": None} for rows in job["tables"]]
                        table_method, table_notes = job["method"], job["notes"]
                        table_status = job["status"]
                    elif weak and tables:
                        table_status = "REVIEW_REQUIRED"
                        table_notes = [f"{len(weak)} OCR lines on the page under {flowd.CONF_MIN} confidence"]
        _repeated_header_review(tables)
        for k, tb in enumerate(tables):
            if _missing_headers(tb):
                # a table with no column headers of its own: the first table of a page takes them from the table it
                # continues at the end of the previous page when the value columns line up; otherwise review
                # (lk_ceylon p241: the value distribution table passed with no year or % header). Not from a table
                # above on the same page: lk_ceylon p227 (c) would have taken (a)'s "Group" heading
                if k == 0 and prev_last is not None and prev_last[0] == no - 1:
                    _carry_header(tb, prev_last[1], f"{prev_last[1].get('_tid', 'the last table')} on page {no - 1}")
                _header_review(tb)
            _prose_review(tb)
            _split_heading_review(tb)
            rows = [[("" if c is None else str(c)).strip() for c in row] for row in tb["rows"]]
            keep = [i for i, row in enumerate(rows) if any(row)]
            rows = [rows[i] for i in keep]
            for sp in tb.get("header_spans", []):
                sp.setdefault("page", no)  # a carried span keeps the page it was printed on
            spans = [HeaderSpan(row=keep.index(sp["row"]), cols=sp["cols"], text=sp["text"], page=sp["page"],
                                box=sp["box"], band=sp["band"])
                     for sp in tb.get("header_spans", []) if sp["row"] in keep]
            if len(rows) < 2 or max(len(row) for row in rows) < 2:
                continue
            tid = f"TABLE-{len(result.tables) + 1:05d}"
            tb["_tid"], tb["_page"] = tid, no
            t_status, t_notes = table_status, list(table_notes) + list(tb.get("notes", []))
            if tb.get("status") == "REVIEW_REQUIRED":
                t_status = "REVIEW_REQUIRED"
                if unit.status == "PASSED":
                    unit.status = "REVIEW_REQUIRED"
                unit.review_reasons += [f"table {tid}: {n}" for n in tb.get("notes", []) if "not verified" in n]
            if table_method.startswith("geometry_on_ocr"):
                gaps = sequence_gaps(rows)  # an OCR'd numbered schedule must not lose a row silently
                if gaps:
                    t_status = "REVIEW_REQUIRED"
                    t_notes += [f"sequence gap, verify against the page: {g}" for g in gaps]
                    if unit.status == "PASSED":
                        unit.status = "REVIEW_REQUIRED"
                    unit.review_reasons += [f"table {tid}: sequence gap ({g})" for g in gaps]
            result.tables.append(Table(table_id=tid, unit_id=unit.unit_id, method=table_method,
                                       structure_score=p.get("table_score", structure_score([rows])), rows=rows,
                                       status=t_status, notes=t_notes,
                                       locator=Locator(kind="pdf_page", page=no, bbox=tb.get("bbox")),
                                       header_source=_header_source(tb), header_spans=spans))
            unit.table_ids.append(tid)
        if table_status != "PASSED" and unit.table_ids:
            if unit.status == "PASSED":
                unit.status = "REVIEW_REQUIRED"
            unit.review_reasons += [f"table: {n}" for n in table_notes] or ["table needs review"]
        if regions is not None:
            unit.quality["table_regions"] = {k: v for k, v in regions.items() if k != "unresolved"}
            if regions["unresolved"]:
                # kept as evidence: the region's box (PDF points) and the rows flow D laid out there
                unit.quality["table_regions"]["unresolved"] = regions["unresolved"]
                if unit.status == "PASSED":
                    unit.status = "REVIEW_REQUIRED"
                unit.review_reasons += [
                    f"table headers not attached to a table, verify against the page: box {u['bbox']}"
                    if u.get("kind") == "headers" else
                    f"table region not read as a table, verify against the page: box {u['bbox']}"
                    for u in regions["unresolved"]]
        if p.get("table_error"):
            # the geometry reader failed on this page (a defect, recorded, never hidden): text is kept, the tables
            # come from the second reader at most, and the page is reviewed
            unit.quality["table_error"] = p["table_error"]
            if unit.status == "PASSED":
                unit.status = "REVIEW_REQUIRED"
            unit.review_reasons.append(f"table reader failed on this page ({p['table_error']}); tables not verified")
        if candidate:
            resolved = bool(unit.table_ids) and not (regions and regions["unresolved"])
            unit.quality["table_candidate"] = {"experts": experts, "resolved": resolved}
            if not resolved:
                unresolved_tables.append(no)
                if unit.status == "PASSED":
                    unit.status = "REVIEW_REQUIRED"
                unit.review_reasons.append(f"table candidate unresolved: no table structure from {', '.join(experts)}")
        prev_last = (no, tables[-1]) if tables else None
        result.units.append(unit)
    if hidden_pages:
        result.warn("TEXT_NOT_VISIBLE", f"{len(hidden_pages)} page(s) with the text layer drawn smaller than 1.5 pt "
                    f"(hidden or squashed): pages {_page_ranges(hidden_pages)}; text kept, its boxes are not visual "
                    "evidence (per-page tiny_text_ratio in measures)")
    if outside_pages:
        result.warn("TEXT_OUTSIDE_PAGE", f"{len(outside_pages)} page(s) with text drawn off the visible page "
                    f"(clipped content): pages {_page_ranges(outside_pages)}; kept as text, not visible on the page "
                    "(per-page words_outside_page in measures)")
    result.metrics.update(seconds_assemble=round(time.perf_counter() - t, 3), page_count=n_pages,
                          page_kinds=counts, ocr_pages=len(ocr_results), ocr_failed=len(ocr_failed),
                          layers_checked=len(layer_decisions),
                          layers_kept=sum(1 for d in layer_decisions.values() if d["keep_layer"]),
                          camelot_second_opinion_pages=camelot_pages, tableformer_pages=tf_pages,
                          seconds_table_checks=round(check_s, 3), table_check_pages=check_pages,
                          hidden_text_pages=len(hidden_pages), outside_page_text_pages=len(outside_pages),
                          unresolved_table_candidates=len(unresolved_tables),
                          tables=len(result.tables))


def _merge_in_reading_order(native: list[dict], ocr: list[dict]) -> str:
    """Native lines in their own order, each OCR line inserted after the last native line that starts above it
    and overlaps it horizontally (else after the last line above it; else first). OCR boxes are pixels."""
    after: dict[int, list[str]] = {}
    for ln in ocr:
        xs, ys = [q[0] * PX_TO_PT for q in ln["box"]], [q[1] * PX_TO_PT for q in ln["box"]]
        x0, top, x1 = min(xs), min(ys), max(xs)
        above = [k for k, n in enumerate(native) if n["box"] and n["box"][1] <= top]
        same_col = [k for k in above if min(x1, native[k]["box"][2]) > max(x0, native[k]["box"][0])]
        after.setdefault(max(same_col or above or [-1]), []).append(ln["text"])
    out = list(after.get(-1, []))
    for k, n in enumerate(native):
        out.append(n["text"])
        out += after.get(k, [])
    return "\n".join(out)


def _page_ranges(pages: list[int]) -> str:
    """[1, 2, 3, 7, 9, 10] -> '1-3, 7, 9-10' (page numbers in a warning stay short on 500-page files)."""
    out: list[str] = []
    for n in sorted(pages):
        if out and n == int(out[-1].split("-")[-1]) + 1:
            out[-1] = f"{out[-1].split('-')[0]}-{n}"
        else:
            out.append(str(n))
    return ", ".join(out)


def _tableformer(tf: TableFormer, path: Path, page_no: int) -> dict:
    tables, err = tf.read(path, page_no, ocr=True)
    return {"method": "tableformer_accurate_ocr", "tables": tables,
            "status": "REVIEW_REQUIRED" if err else "PASSED", "notes": [f"TableFormer error: {err}"] if err else []}
