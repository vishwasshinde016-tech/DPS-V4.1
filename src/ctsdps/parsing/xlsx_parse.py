"""XLSX route: one streaming pass over the workbook's own XML (lxml iterparse), one content unit per worksheet.

Every non-empty cell keeps:
- value: the string stored in the file, exactly (5200000 stays "5200000", 0.1 stays "0.1": no float round trip);
  shared and inline strings resolved; booleans "TRUE"/"FALSE"; errors as written ("#DIV/0!");
- value_type: number | string | bool | error | date (ISO stored) | formula_string;
- formula: the formula text ("=SUM(F10:F23)"); a shared formula's followers get the master's text and ref;
  cached values are flagged CACHED_UNVERIFIED and never recalculated;
- number_format: the display format code (accounting, percentage, dates) and, for date formats, date_value
  (ISO, using the workbook's 1900/1904 date system);
- comment: the cell note text, if any.
Per sheet: visibility (visible / hidden / veryHidden), merged ranges, hidden rows and columns.
Macros, external links and formulas are never executed; DTDs and entities are not resolved.

Measured on the test workbooks (Erste Bank disclosures, benchmarks/bench_xlsx.py): 0.15-0.37 s per workbook vs
5-8 s for the earlier calamine + openpyxl formula pass; every one of 6,977 values equal to python-calamine.
"""

from __future__ import annotations

import functools
import posixpath
import re
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from lxml import etree

from ctsdps.parsing.common import ParseResult
from ctsdps.udr.schemas import Cell, ContentUnit

M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PR = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True)
WHOLE_PARSE_BYTES = 32 * 1024 * 1024  # sheets up to this size are parsed in one call; larger ones are streamed

# built-in number formats (ECMA-376 18.8.30)
BUILTIN_FORMATS = {
    0: "General", 1: "0", 2: "0.00", 3: "#,##0", 4: "#,##0.00", 9: "0%", 10: "0.00%", 11: "0.00E+00",
    12: "# ?/?", 13: "# ??/??", 14: "mm-dd-yy", 15: "d-mmm-yy", 16: "d-mmm", 17: "mmm-yy", 18: "h:mm AM/PM",
    19: "h:mm:ss AM/PM", 20: "h:mm", 21: "h:mm:ss", 22: "m/d/yy h:mm", 37: "#,##0 ;(#,##0)",
    38: "#,##0 ;[Red](#,##0)", 39: "#,##0.00;(#,##0.00)", 40: "#,##0.00;[Red](#,##0.00)", 45: "mm:ss",
    46: "[h]:mm:ss", 47: "mmss.0", 48: "##0.0E+0", 49: "@",
}
_DATE_TOKENS = re.compile(r"[dmyhs]", re.I)


@functools.lru_cache(maxsize=4096)
def _is_date_format(code: str | None) -> bool:
    if not code or code == "General":
        return False
    first = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]', "", code.split(";")[0])  # quoted text, escapes, [colour]/[$-409]
    return bool(_DATE_TOKENS.search(first)) and not re.search(r"[0#?]", first)


def col_name(i: int) -> str:
    if i < 0:
        raise ValueError(f"column index {i} is negative")  # the loop below would not end
    s, i = "", i + 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _col_index(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n - 1


_ADDR = re.compile(r"^([A-Z]+)(\d+)$")


MAX_COL, MAX_ROW = 16384, 1048576  # XFD, Excel's last row: anything larger is a name, not a reference
# a reference: not part of a longer name (letters, digits, '_', '.' before; letters, digits, '_' after) and not a
# function call ("LOG10(", "ATAN2(" are functions even though LOG10 / ATAN2 look like cells)
_REF = re.compile(r"(?<![A-Za-z0-9_.])(\$?)([A-Z]{1,3})(\$?)(\d+)(?![A-Za-z0-9_(])")
# kept unshifted: quoted strings, quoted sheet names, structured references ("Table1[@Amount]")
_OPAQUE = re.compile(r"(\"[^\"]*\"|'[^']*'|\[[^\]]*\])")


def _shift_formula(text: str, d_row: int, d_col: int) -> str:
    """A shared formula's follower: relative A1 references moved by the follower's offset from the master.

    Function names that look like cells (LOG10, ATAN2, DAYS360) and longer names are left alone, as are quoted
    strings, quoted sheet names and structured references. Whole-column/row ranges ("A:A", "1:1") are not shifted;
    every follower keeps formula_shared_master so the derived text can be traced to the stored master formula."""
    def move(m):
        col_abs, col, row_abs, row = m.group(1), m.group(2), m.group(3), m.group(4)
        if _col_index(col) + 1 > MAX_COL or not 1 <= int(row) <= MAX_ROW:
            return m.group(0)  # out of the grid: a name such as "TAX20241231", not a reference
        if not col_abs:
            col = col_name(_col_index(col) + d_col)
        if not row_abs:
            row = str(int(row) + d_row)
        return f"{col_abs}{col}{row_abs}{row}"

    parts = _OPAQUE.split(text)
    return "".join(p if i % 2 else _REF.sub(move, p) for i, p in enumerate(parts))


def _target(base: str, target: str) -> str:
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(posixpath.join(posixpath.dirname(base), target))


def _rels(z: zipfile.ZipFile, part: str) -> dict[str, tuple[str, str]]:
    name = posixpath.join(posixpath.dirname(part), "_rels", posixpath.basename(part) + ".rels")
    if name not in z.namelist():
        return {}
    root = etree.fromstring(z.read(name), _PARSER)
    return {r.get("Id"): (r.get("Type", ""), _target(part, r.get("Target", "")))
            for r in root.findall(f"{PR}Relationship") if r.get("TargetMode") != "External"}


def _string_item(si) -> str:
    # rich text runs joined; phonetic runs (rPh) are not part of the value
    t = si.find(f"{M}t")
    if t is not None and si.find(f"{M}r") is None:
        return t.text or ""
    return "".join(x.text or "" for r in si.findall(f"{M}r") for x in r.findall(f"{M}t"))


def _shared_strings(z: zipfile.ZipFile, path: str | None) -> list[str]:
    if not path or path not in z.namelist():
        return []
    out = []
    with z.open(path) as f:
        for _, si in etree.iterparse(f, tag=f"{M}si", resolve_entities=False, huge_tree=True):
            out.append(_string_item(si))
            si.clear()
    return out


def _styles(z: zipfile.ZipFile, path: str | None) -> list[str]:
    """Number format code per cellXfs index."""
    if not path or path not in z.namelist():
        return []
    root = etree.fromstring(z.read(path), _PARSER)
    custom = {int(n.get("numFmtId")): n.get("formatCode") for n in root.iterfind(f"{M}numFmts/{M}numFmt")}
    out = []
    for xf in root.iterfind(f"{M}cellXfs/{M}xf"):
        fid = int(xf.get("numFmtId", "0"))
        out.append(custom.get(fid) or BUILTIN_FORMATS.get(fid, f"builtin:{fid}"))
    return out


def _comments(z: zipfile.ZipFile, path: str) -> dict[str, str]:
    root = etree.fromstring(z.read(path), _PARSER)
    out = {}
    for c in root.iterfind(f"{M}commentList/{M}comment"):
        text = "".join(t.text or "" for t in c.iter(f"{M}t"))
        out[c.get("ref")] = text
    return out


def _serial_to_iso(v: str, date1904: bool) -> str | None:
    """Excel date serial to ISO. 1900 system: serial 1 = 1900-01-01 and serial 60 is the fictitious 1900-02-29
    (Lotus compatibility), so serials 1-59 count from 1899-12-31 and 61+ from 1899-12-30; 60 and < 0 give None."""
    try:
        x = float(v)
    except ValueError:
        return None
    if x < 0 or (not date1904 and 60 <= x < 61):
        return None
    if date1904:
        base = datetime(1904, 1, 1)
    else:
        base = datetime(1899, 12, 31) if x < 60 else datetime(1899, 12, 30)
    try:
        d = base + timedelta(days=x)
    except OverflowError:
        return None
    return d.isoformat(timespec="seconds") if x % 1 else d.date().isoformat()


def _read_sheet(z: zipfile.ZipFile, part: str, sst: list[str], fmts: list[str], date1904: bool):
    cells: list[Cell] = []
    merged: list[str] = []
    hidden_rows: list[int] = []
    hidden_cols: list[str] = []
    shared: dict[str, tuple[str, int, int, str]] = {}  # si -> (master formula, row, col, address)
    max_row = 0
    tags = {f"{M}c", f"{M}row", f"{M}mergeCell", f"{M}col"}
    if z.getinfo(part).file_size <= WHOLE_PARSE_BYTES:
        # small sheet: one C-level parse, then a document-order walk (several times faster than iterparse)
        root = etree.fromstring(z.read(part), _PARSER)
        stream = (el for el in root.iter(*tags))
        f = None
    else:
        f = z.open(part)
        stream = (el for _, el in etree.iterparse(f, events=("end",), resolve_entities=False, huge_tree=True,
                                                  tag=tuple(tags)))
    try:
        for el in stream:
            tag = el.tag
            if tag == f"{M}c":
                addr = el.get("r") or ""
                t = el.get("t", "n")
                v_el = el.find(f"{M}v")
                f_el = el.find(f"{M}f")
                raw = v_el.text if v_el is not None and v_el.text is not None else None
                formula = formula_master = None
                if f_el is not None:
                    m = _ADDR.match(addr)
                    if f_el.get("t") == "shared" and f_el.get("si") is not None:
                        si = f_el.get("si")
                        if f_el.text:
                            if m:
                                shared[si] = (f_el.text, int(m.group(2)), _col_index(m.group(1)), addr)
                            formula = "=" + f_el.text
                        elif si in shared and m:
                            text, r0, c0, master = shared[si]
                            formula = "=" + _shift_formula(text, int(m.group(2)) - r0, _col_index(m.group(1)) - c0)
                            formula_master = master
                    elif f_el.text:
                        formula = "=" + f_el.text
                    elif f_el.get("t") == "array":
                        formula = "{array}"
                if t == "s":
                    value = sst[int(raw)] if raw is not None and raw.isdigit() and int(raw) < len(sst) else ""
                    vtype = "string"
                elif t == "inlineStr":
                    is_el = el.find(f"{M}is")
                    value = _string_item(is_el) if is_el is not None else ""
                    vtype = "string"
                elif t == "b":
                    value = "" if raw is None else ("TRUE" if raw == "1" else "FALSE")
                    vtype = "bool"
                elif t == "e":
                    value, vtype = raw or "", "error"
                elif t == "str":
                    value, vtype = raw or "", "formula_string"
                elif t == "d":
                    value, vtype = raw or "", "date"
                else:
                    value, vtype = raw or "", "number"
                s = el.get("s")
                fmt = fmts[int(s)] if s is not None and s.isdigit() and int(s) < len(fmts) else None
                if value != "" or formula:
                    cell = Cell(address=addr, value=value, value_type=vtype if value != "" else "empty",
                                formula=formula, formula_shared_master=formula_master,
                                cached_value_status="CACHED_UNVERIFIED" if formula else "NOT_A_FORMULA",
                                number_format=fmt if fmt not in (None, "General") else None)
                    if vtype == "number" and value and _is_date_format(fmt):
                        cell.date_value = _serial_to_iso(value, date1904)
                    cells.append(cell)
                if f is not None:  # streaming: free what was read; a whole parse walks a live tree
                    el.clear()
            elif tag == f"{M}row":
                r = int(el.get("r", "0") or 0)
                max_row = max(max_row, r)
                if el.get("hidden") in ("1", "true"):
                    hidden_rows.append(r)
                if f is not None:  # streaming: free what was read; a whole parse walks a live tree
                    el.clear()
            elif tag == f"{M}mergeCell":
                if el.get("ref"):
                    merged.append(el.get("ref"))
            elif tag == f"{M}col":
                if el.get("hidden") in ("1", "true"):
                    lo, hi = int(el.get("min", "1")), int(el.get("max", "1"))
                    hidden_cols += [col_name(i - 1) for i in range(lo, min(hi, lo + 200) + 1)]
    finally:
        if f is not None:
            f.close()
    return cells, merged, hidden_rows, hidden_cols, max_row


def parse_xlsx(path: Path, result: ParseResult) -> None:
    t = time.perf_counter()
    path = Path(path)
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        wb_part = "xl/workbook.xml"
        wb = etree.fromstring(z.read(wb_part), _PARSER)
        pr = wb.find(f"{M}workbookPr")
        date1904 = pr is not None and pr.get("date1904") in ("1", "true")
        rels = _rels(z, wb_part)
        sst_path = next((p for typ, p in rels.values() if typ.endswith("/sharedStrings")), None)
        sty_path = next((p for typ, p in rels.values() if typ.endswith("/styles")), None)
        sst = _shared_strings(z, sst_path)
        fmts = _styles(z, sty_path)
        if any(n.startswith("xl/vbaProject") for n in names):
            result.warn("MACROS_PRESENT", "the workbook carries a VBA project; it is never run")
        if any(typ.endswith("/externalLink") for typ, _ in rels.values()):
            result.warn("EXTERNAL_LINKS", "the workbook links to other workbooks; links are not followed")
        counts = {"cells": 0, "formulas": 0, "dates": 0, "comments": 0}
        for no, sh in enumerate(wb.iterfind(f"{M}sheets/{M}sheet"), 1):
            name = sh.get("name")
            state = sh.get("state", "visible")
            rid = sh.get(f"{R}id")
            typ, part = rels.get(rid, ("", ""))
            unit = ContentUnit(unit_id=f"SHEET-{no:05d}", unit_type="worksheet", index=no, method="XLSX_OOXML",
                               sheet_name=name, sheet_visibility=state)
            if not typ.endswith("/worksheet") or part not in names:
                # chartsheets and dialog sheets hold no cells; recorded so the sheet list stays complete
                unit.method = "XLSX_NOT_A_WORKSHEET"
                unit.measures = {"part_type": typ.rsplit("/", 1)[-1] or "missing"}
                result.units.append(unit)
                continue
            cells, merged, hrows, hcols, max_row = _read_sheet(z, part, sst, fmts, date1904)
            notes = {}
            for ctyp, cpart in _rels(z, part).values():
                if ctyp.endswith("/comments") and cpart in names:
                    notes.update(_comments(z, cpart))
            if notes:
                by = {c.address: c for c in cells}
                for ref, text in notes.items():
                    c = by.get(ref)
                    if c is None:
                        c = Cell(address=ref, value="", value_type="empty")
                        cells.append(c)
                    c.comment = text
            unit.cells = cells
            unit.merged_ranges = merged
            unit.measures = {"rows": max_row, "cells": len(cells), "hidden_rows": hrows[:500],
                             "hidden_columns": hcols, "formulas": sum(1 for c in cells if c.formula)}
            unit.text = "\n".join(f"{c.address}\t{c.value}" for c in cells if c.value != "")
            if state != "visible":
                result.warn("HIDDEN_SHEET", f"sheet {name!r} is {state}; its cells are kept", unit.unit_id)
            if hrows or hcols:
                result.warn("HIDDEN_ROWS_COLUMNS", f"sheet {name!r}: {len(hrows)} hidden rows, {len(hcols)} hidden "
                            "columns; their cells are kept", unit.unit_id)
            counts["cells"] += len(cells)
            counts["formulas"] += unit.measures["formulas"]
            counts["dates"] += sum(1 for c in cells if c.date_value)
            counts["comments"] += len(notes)
            result.units.append(unit)
    result.metrics.update(seconds_native=round(time.perf_counter() - t, 3), sheets=len(result.units),
                          date1904=date1904, **counts)
