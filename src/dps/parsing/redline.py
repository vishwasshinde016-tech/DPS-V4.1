"""Redline marks on an amendment's conformed agreement (DPS bug file point 8, 13 Dec 2026).

Some amendments say "delete the stricken text and add the double-underlined text" and attach the whole agreement with
the changes marked: deleted words red with a line through them, inserted words blue and double-underlined (EverCommerce
2024). The text layer of such scans carries no usable positions, so the marks are found on the rendered page by their
colour, and the marked words are read with the engine's own OCR (RapidOCR). Only what the page shows is reported:
the deleted text (old), the inserted text (new), the page, the line it sits on (quote) and a box.
"""

from __future__ import annotations

import atexit
import logging
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

log = logging.getLogger("dps.redline")

_REDLINE_POOL: ThreadPoolExecutor | None = None
_REDLINE_POOL_LOCK = threading.Lock()


def _redline_pool() -> ThreadPoolExecutor:
    """Persistent thread pool so RapidOCR ONNX sessions stay warm across bands & calls (P-03)."""
    global _REDLINE_POOL
    with _REDLINE_POOL_LOCK:
        if _REDLINE_POOL is None:
            w = max(2, min(4, (os.cpu_count() or 4) // 2))
            _REDLINE_POOL = ThreadPoolExecutor(max_workers=w, thread_name_prefix="dps-redline")
            atexit.register(lambda p=_REDLINE_POOL: p.shutdown(wait=False))
        return _REDLINE_POOL


SCAN_SCALE = 0.6  # quick colour scan of every page
READ_SCALE = 1.3  # P-03: balanced sharpness for band OCR (was 1.6)
MIN_PIXELS = 15  # fewer coloured pixels on a page at SCAN_SCALE: no marks there


def _masks(rgb):
    import numpy as np

    a = rgb.astype(np.int16)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    red = (r > 150) & (g < 110) & (b < 110)
    blue = (b > 140) & (r < 110) & (g < 150)
    return red, blue


def read_marks(path: Path, rendered: dict[int, bytes] | None = None) -> list[dict]:
    """Every red (deleted) or blue (inserted) text group: page, kind, text, box (PDF points, origin top-left) and the
    text line it sits on (quote). Empty for a document without coloured marks.

    P-03: renders at 1.3x (reusing pre-rendered images when supplied) and OCRs marked bands in parallel threads."""
    import io

    import numpy as np
    import pypdfium2 as pdfium
    from PIL import Image

    from dps.parsing.pdf_lock import PDFIUM_LOCK
    from dps.parsing.vision import _get_engine, ocr_pil_oriented

    marks: list[dict] = []
    images: dict[int, Image.Image] = {}
    if rendered:
        for n, raw in sorted(rendered.items()):
            with Image.open(io.BytesIO(raw)) as im:
                rgb_im = im.convert("RGB")
                red, blue = _masks(np.asarray(rgb_im))
                if red.sum() > MIN_PIXELS or blue.sum() > MIN_PIXELS:
                    images[int(n)] = rgb_im.copy()
    else:
        with PDFIUM_LOCK:
            pdf = pdfium.PdfDocument(str(path))
            try:
                pages = []
                for n in range(1, len(pdf) + 1):
                    red, blue = _masks(np.asarray(pdf[n - 1].render(scale=SCAN_SCALE).to_pil().convert("RGB")))
                    if red.sum() > MIN_PIXELS or blue.sum() > MIN_PIXELS:
                        pages.append(n)
                images = {n: pdf[n - 1].render(scale=READ_SCALE).to_pil().convert("RGB") for n in pages}
            finally:
                pdf.close()
    if not images:
        return []

    page_state: dict[int, tuple] = {}
    band_jobs: list[tuple[int, int, Image.Image]] = []
    for n, img in sorted(images.items()):
        rgb = np.asarray(img)
        red, blue = _masks(rgb)
        ink = rgb.astype(np.int16).sum(axis=2) < 600  # every non-white pixel (black, red or blue text)
        page_state[n] = (red, blue, ink)
        for top, bottom in _bands(red | blue, gap=100):  # merge nearby marked lines to cut OCR overhead
            band_jobs.append((n, top, img.crop((0, top, img.size[0], bottom))))
    if not band_jobs:
        return []

    def _run_band(job: tuple[int, int, Image.Image]):
        n, top, crop = job
        txts, boxes, _scores, deg = ocr_pil_oriented(_get_engine(), crop)
        return n, top, txts, boxes, deg

    band_results = list(_redline_pool().map(_run_band, band_jobs)) if len(band_jobs) > 1 else [_run_band(band_jobs[0])]

    for n, top, txts, boxes, deg in sorted(band_results, key=lambda r: (r[0], r[1])):
        if deg:
            continue  # a rotated crop: its boxes do not line up with the colour masks
        red, blue, ink = page_state[n]
        _classify(marks, n, txts, boxes, top, red, blue, ink)
    marks.sort(key=lambda m: (m["page"], m["box"][1], m["box"][0]))
    return marks


def _bands(mask, gap: int = 60, pad: int = 24) -> list[tuple[int, int]]:
    """Vertical page ranges (pixels) that hold coloured marks, with a margin for the surrounding line."""
    rows = [i for i, v in enumerate(mask.any(axis=1)) if v]
    out: list[list[int]] = []
    for y in rows:
        if out and y - out[-1][1] < gap:
            out[-1][1] = y
        else:
            out.append([y, y])
    h = mask.shape[0]
    return [(max(0, a - pad), min(h, b + pad)) for a, b in out]


def _classify(marks: list[dict], page: int, txts, boxes, top: int, red, blue, ink) -> None:
    """Each OCR text box is deleted (mostly red ink), inserted (mostly blue ink) or plain text."""
    prev, s = "", 1 / READ_SCALE
    for txt, poly in zip(txts, boxes, strict=False):
        text = str(txt).strip()
        xs, ys = [int(pt[0]) for pt in poly], [int(pt[1]) + top for pt in poly]
        x0, x1, y0, y1 = max(0, min(xs)), max(xs), max(0, min(ys)), max(ys)
        area = ink[y0:y1, x0:x1].sum()
        if not text or area < 20:
            prev = text or prev
            continue
        r, b = red[y0:y1, x0:x1].sum() / area, blue[y0:y1, x0:x1].sum() / area
        kind = "deleted" if r > 0.3 else "inserted" if b > 0.3 else None
        if kind and re.search(r"\w", text):
            box = [round(x0 * s, 2), round(y0 * s, 2), round(x1 * s, 2), round(y1 * s, 2)]
            quote = f"{prev} {text}".strip()[:400]
            marks.append({"page": page, "kind": kind, "text": text, "quote": quote, "box": box})
        prev = text


def pair_changes(marks: list[dict]) -> list[dict]:
    """Deleted text followed by inserted text on the same line (or the next one) is one change: old -> new. A deletion
    alone is a removal (new empty); an insertion alone is an addition (old empty)."""
    out: list[dict] = []
    i = 0
    while i < len(marks):
        m = marks[i]
        nxt = marks[i + 1] if i + 1 < len(marks) else None
        same_place = nxt and nxt["page"] == m["page"] and abs(nxt["box"][1] - m["box"][1]) < 30
        if m["kind"] == "deleted" and nxt and nxt["kind"] == "inserted" and same_place:
            out.append({"page": m["page"], "old": m["text"], "new": nxt["text"], "quote": m["quote"] or nxt["quote"],
                        "boxes": [m["box"], nxt["box"]]})  # fmt: skip
            i += 2
            continue
        old, new = (m["text"], None) if m["kind"] == "deleted" else (None, m["text"])
        out.append({"page": m["page"], "old": old, "new": new, "quote": m["quote"], "boxes": [m["box"]]})
        i += 1
    return out


def read_changes(path: Path) -> list[dict]:
    """The redline changes of a PDF (see read_marks and pair_changes); [] when it has no coloured marks or is not a
    PDF. Never raises: a failure is logged and reported as no changes found."""
    if path.suffix.lower() != ".pdf":
        return []
    try:
        return pair_changes(read_marks(path))
    except Exception:  # noqa: BLE001 - the amendment's other findings are still sent
        log.warning("redline marks not read for %s", path.name, exc_info=True)
        return []
