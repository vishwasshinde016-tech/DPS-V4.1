"""OCR for certificate pages that have no text layer (SIM-025, fresh finding F5).

A certificate's covenant table is often an image: Maithon Power's Annexure 1A (p10) is a scanned table printed
sideways, and the figure "Cover on Book Value [(i)/(ii)] 2.89" exists nowhere in the text layer. This module reads
such a page with the local OCR models (RapidOCR, the same package the scanned-page lane uses; no download).
- Turn: text boxes found on a small render tell whether the text runs sideways (most boxes taller than wide); the
  largest boxes, read both ways up (90/270 or 0/180), decide the turn. 2 s instead of four full reads (35 s).
- Rows: boxes are joined into lines by their vertical centre, left to right, so a table row reads as one line
  ("Total (i) 1,216.47 2,687.75 458.29 4,362.51").
OCR drops decimal points ("9079" for 90.79 on the same page), so a figure read this way is never accepted on its
own: the certificate route marks it CERT_VALUE_FROM_OCR and sends it to review.
"""

from __future__ import annotations

import dataclasses
import threading

import pypdfium2 as pdfium

PROBE_SCALE, READ_SCALE = 0.8, 3.0
MIN_CONFIDENCE = 0.80  # mean box confidence below this: the OCR text is not used
_ENGINE = None
_ENGINE_TLS = threading.local()
ALL = {"use_det": True, "use_cls": True, "use_rec": True}  # the engine keeps flags between calls: always pass all


def _engine():
    if _ENGINE is not None:
        return _ENGINE
    eng = getattr(_ENGINE_TLS, "engine", None)
    if eng is None:
        from rapidocr import RapidOCR

        eng = RapidOCR()
        _ENGINE_TLS.engine = eng
    return eng


def _turn(small, big) -> int:
    import numpy as np

    det = _engine()(np.array(small), use_det=True, use_cls=False, use_rec=False)
    boxes = [] if det.boxes is None else list(det.boxes)
    if not boxes:
        return 0
    wh = [(b[:, 0].max() - b[:, 0].min(), b[:, 1].max() - b[:, 1].min()) for b in boxes]
    sideways = sum(1 for w, h in wh if h > 1.5 * w) > len(boxes) / 2
    k = READ_SCALE / PROBE_SCALE
    largest = sorted(range(len(boxes)), key=lambda i: -max(wh[i]))[:8]
    score = {}
    for r in (90, 270) if sideways else (0, 180):
        s = []
        for i in largest:
            b = boxes[i] * k
            crop = big.crop((int(b[:, 0].min()), int(b[:, 1].min()), int(b[:, 0].max()) + 1, int(b[:, 1].max()) + 1))
            res = _engine()(np.array(crop.rotate(r, expand=True)), use_det=False, use_cls=False, use_rec=True)
            if res.scores is not None:
                s += [float(x) for x in res.scores]
        score[r] = sum(s) / len(s) if s else 0.0
    return max(score, key=score.get)


def _lines(boxes, txts) -> list[str]:
    items = sorted(
        (float(b[:, 1].mean()), float(b[:, 0].min()), float(b[:, 1].max() - b[:, 1].min()), t)
        for b, t in zip(boxes, txts, strict=True)
    )
    rows, cur = [], []
    for y, x, h, t in items:
        if cur and y - cur[-1][0] > max(h, 8) * 0.6:
            rows.append(cur)
            cur = []
        cur.append((y, x, h, t))
    if cur:
        rows.append(cur)
    return [" ".join(t for *_, t in sorted(r, key=lambda z: z[1])) for r in rows]


def read_scanned(path: str, pages: list, include_suspect: bool = False) -> list:
    """The pages with OCR text in place of an empty text layer (fast_pass kind SCANNED, or TEXT_SUSPECT when
    `include_suspect=True`), each noted 'OCR:rot<deg>:conf<mean>'. Pages with clean text, blank pages and pages OCR
    cannot read confidently are unchanged."""
    todo = [
        p for p in pages if p.kind == "SCANNED" or (include_suspect and getattr(p, "quality", None) == "TEXT_SUSPECT")
    ]
    if not todo:
        return pages
    import os

    import numpy as np

    from dps.parsing import vision
    from dps.parsing.pdf_lock import PDFIUM_LOCK
    from dps.pipeline import preflight

    sha = preflight.sha256_file(path) if os.path.isfile(path) and os.path.getsize(path) >= 512 else ""
    out = {}
    for p in todo:
        cached = vision.ocr_cache_get(sha, p.number) if sha else None
        if cached and cached.get("text") and float(cached.get("conf", 1.0)) >= MIN_CONFIDENCE:
            text = str(cached["text"])
            rot = int(cached.get("deg", 0))
            conf = float(cached.get("conf", 1.0))
            out[p.number] = dataclasses.replace(
                p, text=text, chars=len(text), notes=[*p.notes, f"OCR:rot{rot}:conf{conf:.3f}"]
            )
            continue
        with PDFIUM_LOCK:
            pdf = pdfium.PdfDocument(path)
            try:
                pg = pdf[p.number - 1]
                small = pg.render(scale=PROBE_SCALE).to_pil().convert("RGB")
                big = pg.render(scale=READ_SCALE).to_pil().convert("RGB")
                w_pt = float(pg.get_width()) if hasattr(pg, "get_width") else big.width / READ_SCALE
                h_pt = float(pg.get_height()) if hasattr(pg, "get_height") else big.height / READ_SCALE
            finally:
                pdf.close()
        rot = _turn(small, big)
        res = _engine()(np.array(big.rotate(rot, expand=True)), **ALL)
        txts = list(res.txts) if res.txts is not None else []
        boxes = list(res.boxes) if res.boxes is not None else []
        scores = [float(x) for x in res.scores] if res.scores is not None else []
        conf = sum(scores) / len(scores) if scores else 0.0
        if not txts or conf < MIN_CONFIDENCE:
            out[p.number] = dataclasses.replace(p, notes=[*p.notes, f"OCR_LOW_CONFIDENCE:{conf:.3f}"])
            continue
        text = "\n".join(_lines(boxes, txts))
        lines_pt = vision.boxes_to_lines_pt(txts, boxes, w_pt, h_pt, READ_SCALE, rot)
        if sha:
            vision.ocr_cache_put(sha, p.number, {"text": text, "lines": lines_pt, "deg": rot, "conf": conf})
        out[p.number] = dataclasses.replace(
            p, text=text, chars=len(text), notes=[*p.notes, f"OCR:rot{rot}:conf{conf:.3f}"]
        )
    return [out.get(p.number, p) for p in pages]
