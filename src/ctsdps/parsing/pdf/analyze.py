"""Page analysis: one pass per page that classifies it, reads its text geometry and its native tables.

Runs inline for short documents and in a process pool for long ones (page ranges, one PDF open per range: PDFium is
not thread-safe, processes are). Everything returned is plain data, so it crosses process boundaries cheaply.

Per page: {index, kind, text, raw_text, measures, lines, words?, tables, width, height}
- text: the fixed native text (lines joined; see native.py), raw_text: pdfium's own text (used by the checks
  that were tested on it: classification and the old-OCR-layer decision);
- tables: geometry-first tables (geotable.py) for pages whose text layer is used and that look like tables;
- words are dropped before returning (only lines with boxes are kept for evidence) to keep transfers small.
"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor

from ctsdps.parsing.pdf.classify import classify_page, outside_page_words, text_visibility
from ctsdps.parsing.pdf.geotable import (
    RULE_STACK_MIN,
    extract_tables,
    grid_evidence,
    page_bands,
    ruling_evidence,
)
from ctsdps.parsing.pdf.native import page_geometry
from ctsdps.parsing.pdf.tables import looks_like_table_page

TEXT_KINDS = ("DIGITAL", "HYBRID", "OCR_LAYER")


def analyze_page(page, pdfium_raw, index: int) -> dict:
    g = page_geometry(page)
    kind, raw_text, m = classify_page(page, pdfium_raw, g)
    w, h = page.get_size()
    out = {"index": index, "kind": kind, "raw_text": raw_text, "text": g["text"], "measures": m,
           "lines": [], "tables": [], "width": w, "height": h}
    if kind in TEXT_KINDS:
        out["lines"] = [{"text": ln["text"], "box": ln["box"]} for ln in g["lines"] if ln["box"]]
        vis = text_visibility(g)
        m.update(vis)
        off = outside_page_words(g, w, h)
        if off:
            m["words_outside_page"] = off
        if kind in ("DIGITAL", "HYBRID") and looks_like_table_page(g["text"]):
            try:
                out["tables"] = extract_tables(g["words"], w, bands=page_bands(page))
            except Exception as e:  # noqa: BLE001 - one page's table reader failing must not fail the document
                # the page keeps its text; its tables go to the second reader and the page to review with the error
                out["tables"], out["table_error"] = [], f"{type(e).__name__}: {e}"
            # a candidate the geometry reader could not read stays one only with local table evidence (aligned
            # cell edges or stacked rules/bars); real labels, 26 Nov 2026: the number-per-line rule alone flagged
            # 23 of 23 non-table pages, with evidence 7 of 23, keeping 17 of 17 real tables
            ev = grid_evidence(g)
            rules = ruling_evidence(page, g)
            m["table_evidence"] = {"grid_rows": ev["grid_rows"], "rule_stack": rules}
            out["table_candidate"] = (bool(out["tables"]) or ev["has_grid"] or rules >= RULE_STACK_MIN
                                      or "table_error" in out)
    return out


def analyze_range(job: tuple[str, int, int]) -> list[dict]:
    """Pages [start, end) of one PDF, opened once."""
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_raw

    path, start, end = job
    pdf = pdfium.PdfDocument(path)
    out = []
    try:
        for i in range(start, end):
            page = pdf[i]
            try:
                out.append(analyze_page(page, pdfium_raw, i))
            finally:
                page.close()
    finally:
        pdf.close()
    return out


class AnalysisPool:
    """Warm process pool for page analysis of long PDFs (no models: starts in well under a second)."""

    def __init__(self, workers: int) -> None:
        self.workers = workers
        self._pool: ProcessPoolExecutor | None = None

    def get(self) -> ProcessPoolExecutor:
        if self._pool is not None and getattr(self._pool, "_broken", False):
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None
        if self._pool is None:
            self._pool = ProcessPoolExecutor(self.workers)
        return self._pool

    def restart(self) -> None:
        """Stops every worker now (a range that never returns holds its worker); the next get() starts a new pool."""
        if self._pool is None:
            return
        for proc in list(getattr(self._pool, "_processes", {}).values()):
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001,S110 - already gone
                pass
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._pool = None

    def close(self) -> None:
        if self._pool is not None:
            self._pool.shutdown()
            self._pool = None
