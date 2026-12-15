"""Deterministic zero-LLM fast path (V3 spec 7.3, flag DPS_DET_FASTPATH, default on).

1. A CSV or XLSX laid out as one canonical table (a metric code, its value and its period end per row) is read into
   the same observation items financials.extract produces, tagged tier_resolved_by='DET_FAST', r_status='DET_CALC',
   with no model call. Anything else about the file (an unknown header, an unknown metric code, a value or date that
   is not plain, a formula without a cached value, a display-scaled cell, two values for one metric and period)
   returns None: the caller runs today's path unchanged. Nothing is guessed.
2. A digital DOCX in which no duty, consent, default, metric or threshold wording of structure.ledger_candidates
   occurs anywhere settles as "No covenants found". Any hit, any embedded object and any image-only document take
   the normal path.
"""

from __future__ import annotations

import csv
import json
import logging
import os
import re
import zipfile
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from lxml import etree as _lxml_etree

TIER, R_STATUS = "DET_FAST", "DET_CALC"


def enabled() -> bool:
    return os.environ.get("DPS_DET_FASTPATH", "true").strip().lower() not in ("0", "false", "no", "off")


# ---------- 1. canonical CSV / XLSX tables ----------

# header (metrics.normalise form) -> column role. Every non-empty header must be one of these, each role at most once
HEADERS = {
    "METRIC": "metric", "METRIC_CODE": "metric", "COVENANT_METRIC": "metric",
    "VALUE": "value", "ACTUAL": "value", "ACTUAL_VALUE": "value", "REPORTED_VALUE": "value",
    "PERIOD_END": "period", "AS_OF_DATE": "period", "TEST_DATE": "period",
    "CURRENCY": "currency",
    "SCALE": "scale",
}  # fmt: skip
REQUIRED = {"metric", "value", "period"}
_PLAIN = re.compile(r"-?\d+(?:\.\d+)?")
_GROUPED = re.compile(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_ISO_CUR = re.compile(r"[A-Z]{3}")


def _known_metrics() -> set[str]:
    from dps.extraction import financials
    from dps.values import metrics

    return set(metrics.VOCAB) | set(financials.LINE_ITEMS) | set(financials.DERIVED)


def _number(v) -> Decimal | None:
    """A plain number: 1234.5, 1,234.5, -12, (1,234) as a negative. Percent signs, units and words are refused."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int | float):
        return Decimal(str(v))
    s = str(v or "").strip()
    neg = s.startswith("(") and s.endswith(")")
    s = s[1:-1].strip() if neg else s
    if not (_PLAIN.fullmatch(s) or _GROUPED.fullmatch(s)) or (neg and s.startswith("-")):
        return None
    try:
        d = Decimal(s.replace(",", ""))
    except InvalidOperation:
        return None
    return -d if neg else d


def _period(v) -> str | None:
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    s = str(v or "").strip()
    if not _ISO_DATE.fullmatch(s):
        return None
    try:
        return date.fromisoformat(s).isoformat()
    except ValueError:
        return None


def _cell_text(v) -> str:
    return "" if v is None else str(v).strip()


def _roles(header_row: list) -> dict[str, int] | None:
    """Column role -> index for a canonical header row, else None."""
    from dps.values import metrics

    roles: dict[str, int] = {}
    for i, c in enumerate(header_row):
        h = metrics.normalise(_cell_text(c))
        if not h:
            continue
        role = HEADERS.get(h)
        if role is None or role in roles:
            return None  # a column DPS does not know (a scale note, a threshold, a comment) could change the meaning
        roles[role] = i
    return roles if REQUIRED <= set(roles) else None


def _table(rows: list[list], page: int, as_of_hint: str | None, known: set[str]) -> list[dict] | None:
    """Observation items of one canonical table (header row first), or None when it is not one."""
    from dps.extraction import certificate, financials
    from dps.values import metrics

    rows = [r for r in rows if any(_cell_text(c) for c in r)]
    roles = _roles(rows[0]) if len(rows) >= 2 else None
    if roles is None:
        return None
    header = [metrics.normalise(_cell_text(c)) for c in rows[0]]
    items, seen = [], {}
    for r in rows[1:]:
        if any(_cell_text(c) for i, c in enumerate(r) if i >= len(header) or not header[i]):
            return None  # data under no header
        cell = {role: (r[i] if i < len(r) else None) for role, i in roles.items()}
        raw_code = _cell_text(cell["metric"])
        code = metrics.normalise(raw_code)
        if code not in known:
            canon = metrics.canonical(raw_code)
            if canon in known:
                code = canon
        value, period = _number(cell["value"]), _period(cell["period"])
        if code not in known or value is None or period is None:
            return None
        cur = _cell_text(cell.get("currency")).upper() or None
        if cur is not None and not _ISO_CUR.fullmatch(cur):
            return None
        scale = metrics.normalise(_cell_text(cell.get("scale"))) or None
        if scale is not None and scale not in financials.SCALE_FACTOR:
            return None
        ratio = certificate.metric_kind(code) == "ratio"
        if ratio and scale not in (None, "UNITS"):
            return None  # a ratio is never scaled: the row contradicts itself
        if seen.setdefault((code, period), value) != value:
            return None  # two values for one metric and period
        reasons = [f"TIER:{TIER}", f"VALUE_RAW:{_cell_text(cell['value'])}", f"SCALE:{scale or 'UNITS'}",
                   "BASIS_NOT_STATED"]  # fmt: skip
        if scale is None and not ratio:
            # financials.extract's rule: an amount whose unit nothing states is held for a checker
            reasons.append("SCALE_UNRESOLVED:no unit on the page or in a header")
        if as_of_hint and period != as_of_hint:
            reasons.append(f"PERIOD_DIFFERS_FROM_EXPECTED:{as_of_hint}")
        items.append(
            {
                "kind": "OBSERVATION",
                "metric": code,
                "value": str(value * financials.SCALE_FACTOR[scale or "UNITS"]),
                "as_of_date": period,
                "currency": cur,
                "scale": scale or "UNITS",
                "page": page,
                "quote": " ".join(_cell_text(c) for c in r if _cell_text(c))[:2000],
                "state": "NEEDS_CONFIRMATION" if any(x.startswith("SCALE_UNRESOLVED") for x in reasons) else "GROUNDED",
                "reasons": reasons,
                "summary": json.dumps({"entity": None, "basis": None}),
                "tier_resolved_by": TIER,
                "r_status": R_STATUS,
            }
        )
    return items


def _csv_read(path: Path) -> tuple[list[list] | None, str | None]:
    """Read CSV with encoding fallback (utf-8-sig, utf-16, cp1252) and delimiter sniffing (, ; \\t |)."""
    for enc in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            text = path.read_text(encoding=enc)
        except (UnicodeDecodeError, UnicodeError):
            continue
        lines = [ln for ln in text.splitlines()[:10] if ln.strip()]
        if not lines:
            return [], (enc if enc == "cp1252" else None)
        sample = "\n".join(lines)
        try:
            delim = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
        except csv.Error:
            counts = {d: sum(ln.count(d) for ln in lines) for d in (";", "\t", "|", ",")}
            delim = max(counts, key=lambda d: counts[d]) if any(counts.values()) else ","
        try:
            rows = list(csv.reader(text.splitlines(), delimiter=delim))
        except csv.Error:
            return None, None
        return rows, (enc if enc == "cp1252" else None)
    return None, None


def _xlsx_sheets(path: Path) -> tuple[list[tuple[int, list[list]]], list[str]] | None:
    """Visible sheets' rows as (1-based sheet index, rows) plus any skipped hidden/veryHidden sheet names.

    Returns None when a cell holds a formula without a cached value or a display format that divides the stored value
    ("#,##0,"), or a non-canonical layout.
    """
    import openpyxl

    from dps.extraction import fast_pass

    # Fast Rust Calamine pre-screen (~11-14x faster than openpyxl) rejects non-canonical statements early
    try:
        from python_calamine import CalamineWorkbook, SheetVisibleEnum

        cw = CalamineWorkbook.from_path(path)
        for meta in cw.sheets_metadata:
            if meta.visible != SheetVisibleEnum.Visible:
                continue
            srows = cw.get_sheet_by_name(meta.name).to_python()
            first = next((r for r in srows if any(_cell_text(c) for c in r)), None)
            if first is not None and _roles(list(first)) is None:
                return None
    except Exception as exc:  # noqa: BLE001 - fall back cleanly to openpyxl below when metadata/format requires it
        logging.getLogger(__name__).debug("calamine pre-screen skipped: %s", type(exc).__name__)

    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except Exception:  # noqa: BLE001 - a workbook openpyxl cannot read goes to today's path, which reports it
        return None
    hidden_names: list[str] = []
    try:  # first look: every visible non-empty sheet must open with a canonical header row
        for ws in wb.worksheets:
            if getattr(ws, "sheet_state", "visible") != "visible":
                hidden_names.append(f"{ws.title}({ws.sheet_state})")
                continue
            first = next((r for r in ws.iter_rows(values_only=True) if any(_cell_text(c) for c in r)), None)
            if first is not None and _roles(list(first)) is None:
                wb.close()
                return None
    except Exception:  # noqa: BLE001
        wb.close()
        return None
    try:
        formulas = openpyxl.load_workbook(path, read_only=True, data_only=False)
    except Exception:  # noqa: BLE001
        wb.close()
        return None
    try:
        sheets: list[tuple[int, list[list]]] = []
        for idx, (ws, wf) in enumerate(zip(wb.worksheets, formulas.worksheets, strict=True), 1):
            if getattr(ws, "sheet_state", "visible") != "visible":
                continue
            rows = []
            for vals, cells in zip(ws.iter_rows(), wf.iter_rows(), strict=False):
                for v, c in zip(vals, cells, strict=False):
                    if fast_pass.display_scale(getattr(v, "number_format", None)):
                        return None
                    if v.value is None and isinstance(c.value, str) and c.value.startswith("="):
                        return None
                rows.append([v.value for v in vals])
            sheets.append((idx, rows))
        return sheets, hidden_names
    finally:
        wb.close()
        formulas.close()


def tabular_items(path: str | Path, as_of_hint: str | None = None) -> list[dict] | None:
    """Observation items of a canonical CSV/XLSX table, or None (not canonical: use today's path). A workbook is
    canonical only when every visible non-empty sheet is; the item's page is the sheet's 1-based position (the parser's
    unit order), 1 for a CSV."""
    p = Path(path)
    ext = p.suffix.lower()
    known = _known_metrics()
    if ext == ".csv":
        rows, assumed_enc = _csv_read(p)
        if not rows:
            return None
        items = _table(rows, 1, as_of_hint, known)
        if items and assumed_enc:
            for it in items:
                it["reasons"].append(f"CSV_ENCODING_ASSUMED:{assumed_enc}")
                it["state"] = "NEEDS_CONFIRMATION"
        return items
    if ext != ".xlsx":
        return None
    got = _xlsx_sheets(p)
    if not got:
        return None
    sheets, hidden_names = got
    if not sheets:
        return None
    items: list[dict] = []
    for n, rows in sheets:
        if not any(_cell_text(c) for r in rows for c in r):
            continue
        part = _table(rows, n, as_of_hint, known)
        if part is None:
            return None
        items += part
    if items and hidden_names:
        tag = f"HIDDEN_SHEET_SKIPPED:{','.join(hidden_names)}"
        for it in items:
            it["reasons"].append(tag)
            it["state"] = "NEEDS_CONFIRMATION"
    return items or None


# ---------- 2. DOCX with no covenant wording ----------

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MIN_TEXT_CHARS = 200  # less text than this in a DOCX with images: the content may be pictures of pages


def docx_paragraphs(path: str | Path) -> list[str] | None:
    """Every paragraph of every Word XML part (body, headers, footers, footnotes, endnotes, comments; deleted text
    too). None when the file holds content this cannot read: an embedded object, an imported chunk (altChunk), an
    image-only body, or a broken package."""
    from dps.extraction import fast_pass

    try:
        with zipfile.ZipFile(path) as z:
            fast_pass.check_zip_bounds(z)
            names = z.namelist()
            if any(n.startswith(("word/embeddings/", "word/afchunk")) or "altChunk" in n for n in names):
                return None
            parts = sorted(n for n in names if re.fullmatch(r"word/[^/]+\.xml", n))
            if "word/document.xml" not in parts:
                return None
            paras: list[str] = []
            for n in parts:
                root = fast_pass._parse_xml_safe(z.read(n))
                if root.find(f".//{_W}altChunk") is not None:
                    return None
                for p in root.iter(f"{_W}p"):
                    t = "".join(
                        (e.text or "") if e.tag in (f"{_W}t", f"{_W}delText") else " "
                        for e in p.iter()
                        if e.tag in (f"{_W}t", f"{_W}delText", f"{_W}tab", f"{_W}br")
                    )
                    if t.strip():
                        paras.append(t)
            images = any(n.startswith("word/media/") for n in names)
    except (zipfile.BadZipFile, _lxml_etree.XMLSyntaxError, KeyError, OSError):
        return None
    if images and sum(len(t.strip()) for t in paras) < MIN_TEXT_CHARS:
        return None
    return paras


def candidate_hit(text: str) -> bool:
    """Any duty, consent, default, procure, threshold or covenant-metric wording that structure.ledger_candidates
    uses. Wider than ledger_candidates on purpose: the duty words alone count (no obligor needed), every region
    counts, and one metric or operator is enough."""
    from dps.parsing import structure
    from dps.rules import inverse

    return bool(
        structure._DUTY.search(text)
        or structure._PASSIVE_DUTY.search(text)
        or structure._CONSENT.search(text)
        or structure._EOD.search(text)
        or structure._PROCURE.search(text)
        or structure._LEAD_IN.search(text)
        or inverse._EXEMPT.search(text)
        or any(rx.search(text) for _, rx in structure._METRICS)
        or any(rx.search(text) for rx, _ in structure._OPERATOR)
    )


def docx_no_covenants(path: str | Path) -> bool:
    """True only for a readable digital DOCX with text and not one candidate hit in any paragraph."""
    paras = docx_paragraphs(path)
    return bool(paras) and not any(candidate_hit(t) for t in paras)


# ---------- worker hook ----------


def settle(workflow: str, path: str, out_dir: Path, as_of_hint: str | None = None) -> tuple[list, dict] | None:
    """(items, summary) when the fast path decides the document, else None (the runner continues unchanged).
    Writes items.json like the runners do."""
    if not enabled():
        return None
    ext = Path(path).suffix.lower()
    if workflow == "financials" and ext in (".csv", ".xlsx"):
        items = tabular_items(path, as_of_hint)
        if items is None:
            return None
        summary = {"complete": True, "incomplete_reasons": [], "fastpath": "DET_TABLE",
                   "items_needing_confirmation": sum(1 for i in items if i["state"] != "GROUNDED")}  # fmt: skip
    elif workflow == "onboarding" and ext == ".docx" and docx_no_covenants(path):
        items, summary = [], {"complete": True, "incomplete_reasons": [], "fastpath": "DET_NO_COVENANTS",
                              "items_needing_confirmation": 0}  # fmt: skip
    else:
        return None
    summary["provenance"] = {"tier_resolved_by": TIER, "r_status": R_STATUS, "llm_tokens": 0}
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "items.json").write_text(json.dumps({"items": items, "summary": summary}, indent=1, default=str),
                                        encoding="utf-8")  # fmt: skip
    return items, summary
