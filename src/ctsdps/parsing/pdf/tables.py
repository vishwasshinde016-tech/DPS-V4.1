"""Flow T, the FINAL statement-table flow (owner-approved 25 Nov 2026), ported from
Covanent\\ocr-flows\\FINAL-statement-tables-flow-T\\flow_t.py.

Digital page: camelot stream, camelot lattice and pdfplumber text-columns all run; a structure check scores each;
  the best is kept if it scores >= 0.6, otherwise Docling TableFormer (accurate) reads the page.
Scanned page: Docling TableFormer (accurate) with its own OCR.
When TableFormer is not installed (no heavy venv), the page keeps its best result and is marked for review:
nothing is dropped and nothing is passed silently.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections import Counter
from pathlib import Path

from ctsdps.parsing.common import NUMBER

VAL = re.compile(r"^[\(\-—–]?[\d][\d,.\s]*\)?%?$|^[\-—–]$")
WORKER = Path(__file__).resolve().with_name("tableformer_worker.py")


def structure_score(tables) -> float:
    """Number rows with a consistent count of number cells (+-1), times the share with a text label, times size."""
    best = 0.0
    for t in tables:
        vrows = []
        for r in t:
            cells = [str(c or "").strip() for c in r]
            nums = [c for c in cells if c and VAL.match(c)]
            labels = [c for c in cells if c and not VAL.match(c) and re.search(r"[A-Za-z]{3}", c)]
            if nums and re.search(r"\d", "".join(nums)):
                vrows.append((len(nums), bool(labels)))
        if len(vrows) < 5:
            continue
        mode = Counter(n for n, _ in vrows).most_common(1)[0][0]
        consistent = sum(1 for n, _ in vrows if abs(n - mode) <= 1) / len(vrows)
        labelled = sum(1 for _, lab in vrows if lab) / len(vrows)
        best = max(best, consistent * labelled * min(1.0, len(vrows) / 10))
    return round(best, 3)


def looks_like_table_page(text: str) -> bool:
    """The engine's candidate rule: 5 or more lines carrying 2 or more numbers."""
    return sum(1 for line in text.splitlines() if len(NUMBER.findall(line)) >= 2) >= 5


def _camelot(pdf: Path, page: int, flavor: str) -> list[list[list[str]]]:
    import camelot

    return [[[str(c) for c in r] for r in t.df.values.tolist()]
            for t in camelot.read_pdf(str(pdf), pages=str(page), flavor=flavor)]


def _plumber_text(pdf: Path, page: int) -> list[list[list[str]]]:
    import pdfplumber

    with pdfplumber.open(pdf) as d:
        p = d.pages[page - 1]
        return [[[c or "" for c in r] for r in tb] for tb in
                p.extract_tables({"vertical_strategy": "text", "horizontal_strategy": "text"})]


class TableFormer:
    """One warm Docling process (heavy venv) for a whole run: models load once."""

    def __init__(self, heavy_python: str) -> None:
        self.heavy_python = heavy_python
        self.p: subprocess.Popen | None = None

    @property
    def available(self) -> bool:
        return bool(self.heavy_python) and Path(self.heavy_python).is_file()

    def read(self, pdf: Path, page: int, ocr: bool) -> tuple[list, str | None]:
        if self.p is None:
            self.p = subprocess.Popen([self.heavy_python, "-W", "ignore", str(WORKER)], stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, text=True, encoding="utf-8")
            first = json.loads(self.p.stdout.readline() or "{}")
            if not first.get("ready"):
                raise RuntimeError("TableFormer worker did not start")
        self.p.stdin.write(json.dumps({"pdf": str(pdf), "page": page, "ocr": ocr}) + "\n")
        self.p.stdin.flush()
        reply = json.loads(self.p.stdout.readline() or '{"tables": [], "error": "worker closed"}')
        return reply.get("tables", []), reply.get("error")

    def close(self) -> None:
        if self.p is not None:
            try:
                self.p.stdin.close()
                self.p.wait(30)
            except Exception:  # noqa: BLE001 - a stuck worker is killed
                self.p.kill()
            self.p = None


def flow_t(pdf: Path, page: int, scanned: bool, tf: TableFormer, threshold: float) -> dict:
    """Tables of one page: {method, score, tables, candidates, status, notes}."""
    notes: list[str] = []
    if scanned:
        if not tf.available:
            return {"method": "none", "score": None, "tables": [], "candidates": {}, "status": "REVIEW_REQUIRED",
                    "notes": ["TableFormer not installed: scanned table not read by Flow T"]}
        tables, err = tf.read(pdf, page, ocr=True)
        if err:
            notes.append(f"TableFormer error: {err}")
        return {"method": "tableformer_accurate_ocr", "score": structure_score(tables), "tables": tables,
                "candidates": {}, "status": "REVIEW_REQUIRED" if err else "PASSED", "notes": notes}
    cands: dict[str, tuple[float, list]] = {}
    for name, fn in (("camelot_stream", lambda: _camelot(pdf, page, "stream")),
                     ("camelot_lattice", lambda: _camelot(pdf, page, "lattice")),
                     ("plumber_text", lambda: _plumber_text(pdf, page))):
        try:
            tables = fn()
        except Exception as ex:  # noqa: BLE001 - one reader failing must not stop the others
            tables = []
            notes.append(f"{name} failed: {type(ex).__name__}: {ex}"[:200])
        cands[name] = (structure_score(tables), tables)
    method = max(cands, key=lambda k: cands[k][0])  # ties keep the first: stream, lattice, plumber (as tested)
    score, tables = cands[method]
    status = "PASSED"
    if score < threshold:
        if tf.available:
            tf_tables, err = tf.read(pdf, page, ocr=False)
            if err:
                notes.append(f"TableFormer error: {err}")
                status = "REVIEW_REQUIRED"
            else:
                tables, method = tf_tables, "tableformer_accurate"
        else:
            notes.append(f"best structure score {score} < {threshold} and TableFormer not installed")
            status = "REVIEW_REQUIRED"
    return {"method": method, "score": score, "tables": tables,
            "candidates": {k: v[0] for k, v in cands.items()}, "status": status, "notes": notes}


def flow_t_camelot_stream(pdf: Path, page: int, threshold: float) -> dict:
    """Second opinion for a digital table page: camelot stream, kept only when its structure score passes."""
    try:
        tables = _camelot(pdf, page, "stream")
    except Exception as ex:  # noqa: BLE001 - a reader failing leaves the page without a table, not broken
        return {"tables": [], "score": 0.0, "error": f"{type(ex).__name__}: {ex}"[:200]}
    score = structure_score(tables)
    return {"tables": tables if score >= threshold else [], "score": score}
