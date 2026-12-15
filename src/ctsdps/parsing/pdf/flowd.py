"""Flow D, the FINAL cascade OCR for scanned pages (owner-approved 25 Nov 2026), ported from
Covanent\\ocr-flows\\FINAL-scanned-pdf-and-image-pages-OCR-flow-D\\ocr_flow.py.

Unchanged from the FINAL flow: models, thresholds, the cascade, the retry and the tiny-crop fix.
One change, approved for New DPS: pages are rendered with pypdfium2 instead of PyMuPDF (AGPL).
The comparison-only modes of the FINAL file (flow A, Tesseract) are not carried over.

Per page, inside a worker process:
1. render at 200 DPI;
2. first pass, every line: PP-OCRv6 det tiny -> orientation classifier -> PP-OCRv6 rec tiny;
3. re-read with PP-OCRv6 rec small every line under 0.85 confidence and every line containing a digit (the rec
   small reading is kept, as in the FINAL flow; a reading that disagrees on numbers is kept on the line);
4. quality check: line confidence, ink coverage (share of ink inside boxes), ink outside every box;
5. retry what failed from a 300 DPI crop with det small + rec small; the better reading is kept.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

import numpy as np

DPI, RETRY_DPI, CONF_MIN, COVERAGE_MIN = 200, 300, 0.85, 0.95
MIN_CROP = 32  # pixels: the shortest crop sent to detection in the retry step
# straight ink runs at least this long (200 DPI pixels, 0.3 in) are ruling lines, not glyph strokes. An unread band
# whose ink is all ruling is not sent to detection (26 Nov 2026, real pages: ae_adq p60/p61/p90 had 28 such bands,
# retry 10 s -> 1.6 s per page, same added lines; one band, a thick table rule, had been read as "一" (0.34) and
# reported as unresolved text). Bands with any other ink keep the same crop (in_rec_sanction p3/p4 unchanged).
RULE_RUN = 60
MISSING_MIN_PIXELS = 150  # an unread ink band smaller than this is a speck, not text
DIGIT = re.compile(r"\d")
COMMA_GROUPED = re.compile(r"(?<![\d.,])\d{1,3}(?:,\d{3})+(?![\d,]|\.\d)")
# '.' before exactly three digits, not a percentage and not followed by more digits: "3.924", "(8.587)", "1.234.567"
DOT_GROUPED = re.compile(r"(?<![\d.,])\d{1,3}(?:\.\d{3})+(?![\d.,%])")
MODEL_FILES = {  # the FINAL flow D model set (SHA-256 checked by scripts/setup-models.ps1)
    "PP-OCRv6_det_tiny.onnx", "PP-OCRv6_det_small.onnx", "PP-OCRv6_rec_tiny.onnx", "PP-OCRv6_rec_small.onnx",
    "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
}

EMPTY_INK_PIXELS = 50  # a rendered page with fewer dark pixels than this (a speck at 200 DPI) holds no text
RUNTIMES = ("openvino", "onnxruntime")

_primary = _second = _fallback = None


def _engine(det: str, rec: str, threads: int, models_dir: str, cls: bool, runtime: str = "openvino",
            extra: dict | None = None):
    """One RapidOCR engine on the local, SHA-256 checked model files (never downloaded at run time).

    runtime: openvino (default since 26 Nov 2026: same models, 364/364 identical lines, ~20% faster per stage,
    model load 0.08 s vs 1.9 s, benchmarks/bench_ocr_runtime.py) or onnxruntime (the FINAL flow D runtime)."""
    from rapidocr import EngineType, LangDet, LangRec, ModelType, OCRVersion, RapidOCR

    if runtime not in RUNTIMES:
        raise ValueError(f"unknown OCR runtime {runtime!r}; use one of {RUNTIMES}")
    md = Path(models_dir)
    size = {"tiny": ModelType.TINY, "small": ModelType.SMALL}
    v6, et = OCRVersion.PPOCRV6, EngineType(runtime)
    params = {
        "Det.ocr_version": v6, "Det.model_type": size[det], "Det.lang_type": LangDet.EN, "Det.engine_type": et,
        "Rec.ocr_version": v6, "Rec.model_type": size[rec], "Rec.lang_type": LangRec.EN, "Rec.engine_type": et,
        "Cls.engine_type": et, "Rec.rec_batch_num": 16, "Global.model_root_dir": models_dir,
        "Det.model_path": str(md / f"PP-OCRv6_det_{det}.onnx"), "Rec.model_path": str(md / f"PP-OCRv6_rec_{rec}.onnx"),
        "Cls.model_path": str(md / "ch_ppocr_mobile_v2.0_cls_mobile.onnx"),
        "Global.text_score": 0.3, "Global.log_level": "error", "Global.use_cls": cls}
    if runtime == "onnxruntime":
        params["EngineConfig.onnxruntime.intra_op_num_threads"] = threads
        params["EngineConfig.onnxruntime.inter_op_num_threads"] = 1
    else:
        params["EngineConfig.openvino.inference_num_threads"] = threads
    params.update(extra or {})
    return RapidOCR(params=params)


def check_models(models_dir: Path) -> list[str]:
    """Names of the flow D model files missing from models_dir (empty when complete)."""
    return sorted(n for n in MODEL_FILES if not (Path(models_dir) / n).is_file())


OV_RUNTIME_CACHE_CAPACITY = 20  # see init_worker; None leaves OpenVINO's own default


def _cap_openvino_shape_cache(capacity: int | None) -> None:
    """OpenVINO's CPU plugin keeps a prepared executor for every input shape it meets; OCR crops and pages come in
    endless shapes, so a worker grew to ~6.8 GiB private in 8 ae_adq pages. Capacity 20 held it at ~3.8 GiB with the
    same text on every page (benchmarks/EVIDENCE-LOG.md, round 11). RapidOCR passes only the OpenVINO keys it knows,
    so the key is added to its CPU config here, in this worker process only."""
    if capacity is None:
        return
    from rapidocr.inference_engine.openvino import device_config

    get = getattr(device_config.CPUConfig.get_config, "__wrapped__", device_config.CPUConfig.get_config)

    def get_config(self):
        c = get(self)
        c["CPU_RUNTIME_CACHE_CAPACITY"] = str(capacity)
        return c

    get_config.__wrapped__ = get  # type: ignore[attr-defined]
    device_config.CPUConfig.get_config = get_config


def init_worker(threads: int, models_dir: str, runtime: str = "openvino",
                cache_capacity: int | None = OV_RUNTIME_CACHE_CAPACITY) -> None:
    """Loads the three engines once per worker process."""
    global _primary, _second, _fallback
    if runtime == "openvino":
        _cap_openvino_shape_cache(cache_capacity)
    _primary = _engine("tiny", "tiny", threads, models_dir, True, runtime)
    _second = _engine("tiny", "small", threads, models_dir, False, runtime)
    _fallback = _engine("small", "small", threads, models_dir, False, runtime)


def warm(_: int) -> bool:
    return _primary is not None


def render(page, dpi: int) -> np.ndarray:
    """RGB pixels of one pypdfium2 page at dpi (white background, forms and annotations drawn as displayed)."""
    bitmap = page.render(scale=dpi / 72, rev_byteorder=True, may_draw_forms=True, draw_annots=True)
    try:
        img = bitmap.to_numpy()
        if img.ndim == 3 and img.shape[2] == 4:
            img = img[:, :, :3]
        return np.ascontiguousarray(img).copy()
    finally:
        bitmap.close()


def _ink_mask(img: np.ndarray) -> np.ndarray:
    return img.mean(axis=2) < 128


def _boxes_mask(shape, boxes, pad: int = 3) -> np.ndarray:
    m = np.zeros(shape, dtype=bool)
    for b in boxes:
        xs, ys = [p[0] for p in b], [p[1] for p in b]
        m[max(0, int(min(ys)) - pad):int(max(ys)) + pad, max(0, int(min(xs)) - pad):int(max(xs)) + pad] = True
    return m


def _missing_regions(ink, covered, min_pixels: int = MISSING_MIN_PIXELS):
    """Ink outside every box, grouped into bands of rows: [(y0, y1, x0, x1)] in pixels."""
    left = ink & ~covered
    rows = np.where(left.sum(axis=1) > 3)[0]
    regions, start, prev = [], None, None
    for y in rows:
        if start is None:
            start = prev = y
        elif y - prev > 12:
            regions.append((start, prev))
            start = y
        prev = y
    if start is not None:
        regions.append((start, prev))
    out = []
    for y0, y1 in regions:
        band = left[y0:y1 + 1]
        if band.sum() < min_pixels:
            continue
        cols = np.where(band.any(axis=0))[0]
        out.append((int(y0), int(y1), int(cols.min()), int(cols.max())))
    return out


def _non_rule_ink(left: np.ndarray) -> np.ndarray:
    """Ink left after removing straight horizontal and vertical runs of RULE_RUN pixels or more."""
    import cv2

    u = left.astype(np.uint8)
    h = cv2.morphologyEx(u, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (RULE_RUN, 1)))
    v = cv2.morphologyEx(u, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, RULE_RUN)))
    return left & ~(h.astype(bool) | v.astype(bool))


def ocr_page(job: tuple) -> dict:
    """Flow D on one page of a PDF. Returns lines (text, score, box in 200-DPI pixels), size, quality, timings.

    job: (pdf_path, page_index) or (pdf_path, page_index, mode). mode "full" is flow D; mode "verify" stops after
    the first pass (det tiny + cls + rec tiny): enough to check an existing OCR text layer against the image.
    A layer that verify rejects is read again in full mode, so verify never decides what text is kept."""
    import pypdfium2 as pdfium

    pdf_path, index = job[0], job[1]
    mode = job[2] if len(job) > 2 else "full"
    prior = job[3] if len(job) > 3 else None  # a verify pass's exact first-pass result: (boxes, texts, scores)
    t0 = time.time()
    doc = pdfium.PdfDocument(pdf_path)
    try:
        page = doc[index]
        img = render(page, DPI)
        t_render = time.time() - t0
        if int(_ink_mask(img).sum()) < EMPTY_INK_PIXELS:  # nothing drawn: no detector run needed
            h, w = img.shape[:2]
            page.close()
            return {"index": index, "width": w, "height": h, "dpi": DPI, "lines": [],
                    "quality": {"passed": True, "weak_lines": 0, "weak_lines_after_retry": 0, "coverage": 1.0,
                                "missing_regions": 0, "fixed_lines": 0, "added_lines": 0, "skipped_regions": 0,
                                "second_pass_lines": 0, "empty_page": True},
                    "seconds": {"render": round(t_render, 2), "primary": 0.0, "fallback": 0.0,
                                "total": round(time.time() - t0, 2)}}

        t = time.time()
        if prior is not None and mode == "full":
            # the layer check already ran the first pass on this same render: reuse it instead of detecting and
            # recognising the page again (identical input, deterministic models: identical first pass)
            boxes, txts, scores = [list(map(list, b)) for b in prior[0]], list(prior[1]), list(prior[2])
        else:
            r = _primary(img, use_det=True, use_cls=True, use_rec=True)
            boxes = [list(map(list, b)) for b in (r.boxes if r.boxes is not None else [])]
            txts, scores = list(r.txts or []), [float(s) for s in (r.scores or [])]
        if mode == "verify":
            h, w = img.shape[:2]
            # an odd-glyph line is read again by rec small here too: a verified layer's tables are built from these
            # lines (ae_adq p18 kept "AÊD' million" this way); "first_pass" below stays the exact first pass
            vt, vs = list(txts), list(scores)
            for i, tx in enumerate(vt):
                if odd_glyph(tx):
                    xs, ys = [p[0] for p in boxes[i]], [p[1] for p in boxes[i]]
                    crop = img[int(max(0, min(ys) - 3)):int(max(ys) + 3), int(max(0, min(xs) - 3)):int(max(xs) + 3)]
                    rr = _second(crop, use_det=False, use_cls=False, use_rec=True)
                    if rr.txts and rr.scores:
                        vt[i], vs[i] = rr.txts[0], float(rr.scores[0])
            page.close()
            return {"index": index, "width": w, "height": h, "dpi": DPI, "mode": "verify",
                    "lines": [{"text": tx, "conf": round(float(sc), 3),
                               "box": [[round(float(x), 1), round(float(y), 1)] for x, y in b]}
                              for b, tx, sc in zip(boxes, vt, vs, strict=True)],
                    "first_pass": ([[[float(x), float(y)] for x, y in b] for b in boxes], txts, scores),
                    "quality": {"passed": None, "verify_only": True},
                    "seconds": {"render": round(t_render, 2), "primary": round(time.time() - t, 2), "fallback": 0.0,
                                "total": round(time.time() - t0, 2)}}
        second_pass = 0
        alts: dict[int, list[dict]] = {}  # line -> other readings that disagree on numbers (kept as evidence)
        models = ["rec_tiny"] * len(txts)
        for i, (tx, s) in enumerate(zip(txts, scores, strict=True)):
            if s >= CONF_MIN and not DIGIT.search(tx) and not odd_glyph(tx):
                continue
            xs, ys = [p[0] for p in boxes[i]], [p[1] for p in boxes[i]]
            crop = img[int(max(0, min(ys) - 3)):int(max(ys) + 3), int(max(0, min(xs) - 3)):int(max(xs) + 3)]
            rr = _second(crop, use_det=False, use_cls=False, use_rec=True)
            # FINAL flow D rule: the rec small reading replaces the first one. A "keep the more confident" variant
            # was tried on rendered (synthetic) pages only; per the 26 Nov 2026 real-documents-only policy it is
            # not promoted until genuine scans with labelled truth show it is better. Confidence is not
            # calibrated across models, so a reading that disagrees on numbers is kept on the line as evidence.
            if rr.txts and rr.scores:
                _note_disagreement(alts, i, txts[i], scores[i], models[i], rr.txts[0], float(rr.scores[0]),
                                   "rec_small")
            if rr.txts and rr.scores:
                txts[i], scores[i], models[i] = rr.txts[0], float(rr.scores[0]), "rec_small"
                second_pass += 1
        t_primary = time.time() - t

        ink = _ink_mask(img)
        covered = _boxes_mask(ink.shape, boxes)
        ink_total = int(ink.sum())
        coverage = float((ink & covered).sum() / ink_total) if ink_total else 1.0
        weak = [i for i, s in enumerate(scores) if s < CONF_MIN]
        # a comma read as a period ("3.924" among "8,587"): the 300 DPI retry reads these lines again
        suspects = suspect_separator_lines([{"text": tx} for tx in txts])
        suspects += [i for i, tx in enumerate(txts) if odd_glyph(tx)]  # still odd after rec small: 300 DPI retry
        weak = sorted(set(weak) | set(suspects))
        missing = _missing_regions(ink, covered)
        passed = not weak and coverage >= COVERAGE_MIN and not missing

        t = time.time()
        fixed_lines = new_lines = skipped_regions = 0
        still_weak = len(weak)
        suspects_left = len(suspects)
        non_text_regions = unresolved_text_regions = weak_added = rule_only_regions = 0
        coverage_after = coverage
        if not passed:
            k = RETRY_DPI / DPI
            hi = render(page, RETRY_DPI)
            h_hi, w_hi = hi.shape[:2]
            for i in weak:
                xs, ys = [p[0] for p in boxes[i]], [p[1] for p in boxes[i]]
                y0, y1 = int(max(0, min(ys) * k - 6)), int(min(h_hi, max(ys) * k + 6))
                x0, x1 = int(max(0, min(xs) * k - 6)), int(min(w_hi, max(xs) * k + 6))
                if y1 - y0 < 2 or x1 - x0 < 2:  # an empty crop cannot be read
                    skipped_regions += 1
                    continue
                try:
                    rr = _fallback(hi[y0:y1, x0:x1], use_det=False, use_cls=False, use_rec=True)
                except Exception:  # noqa: BLE001 - a retry that cannot run keeps the first reading
                    skipped_regions += 1
                    continue
                if rr.txts and rr.scores:
                    _note_disagreement(alts, i, txts[i], scores[i], models[i], rr.txts[0], float(rr.scores[0]),
                                       "rec_small_300dpi")
                if rr.txts and rr.scores and float(rr.scores[0]) > scores[i]:
                    txts[i], scores[i], models[i] = rr.txts[0], float(rr.scores[0]), "rec_small_300dpi"
                    fixed_lines += 1
            still_weak = sum(1 for i in weak if scores[i] < CONF_MIN)
            first_boxes = [list(b) for b in boxes]  # lines read so far; region retries may only add new ones
            suspects_left = len(set(suspects) & set(suspect_separator_lines([{"text": tx} for tx in txts])))
            rest = _non_rule_ink(ink & ~covered) if missing else None
            for y0, y1, x0, x1 in missing:
                if int(rest[y0:y1 + 1, x0:x1 + 1].sum()) < MISSING_MIN_PIXELS:
                    rule_only_regions += 1  # only ruling lines left unread: nothing to detect
                    non_text_regions += 1
                    continue
                # a missing-ink band can be 1-2 px tall: grow the crop to MIN_CROP px (tiny-crop fix, 25 Nov 2026)
                oy, oy1 = int(max(0, y0 * k - 8)), int(min(h_hi, y1 * k + 8))
                if oy1 - oy < MIN_CROP:
                    mid = (oy + oy1) // 2
                    oy, oy1 = max(0, mid - MIN_CROP // 2), min(h_hi, mid + MIN_CROP // 2)
                ox, ox1 = int(max(0, x0 * k - 8)), int(min(w_hi, x1 * k + 8))
                if oy1 - oy < 2 or ox1 - ox < 2:
                    skipped_regions += 1
                    continue
                try:
                    # every stage flag is explicit: RapidOCR 3.10 keeps use_det/use_cls/use_rec from the previous
                    # call when one is omitted, so after a weak-line re-read (use_det=False) this region read ran
                    # recognition only, found no boxes and was taken for "no text" (Codex, 26 Nov 2026, verified
                    # on in_rec_sanction p3)
                    rr = _fallback(hi[oy:oy1, ox:ox1], use_det=True, use_cls=False, use_rec=True)
                except Exception:  # noqa: BLE001
                    skipped_regions += 1
                    continue
                rb = getattr(rr, "boxes", None)  # a crop with no text comes back without boxes
                found = list(zip(rb if rb is not None else [], getattr(rr, "txts", None) or [],
                                 getattr(rr, "scores", None) or [], strict=False))
                if not found:
                    non_text_regions += 1  # ink the detector finds no text in: rules, logos, signatures, stamps
                    continue
                kept = already = 0
                for b, tx, s in found:
                    nb = [[(p[0] + ox) / k, (p[1] + oy) / k] for p in b]
                    if any(_box_overlap(nb, ob) >= 0.5 for ob in first_boxes):
                        # text the first pass already read (the band also holds rules, a grid or a stamp):
                        # adding it again duplicated whole tables (in_rec_sanction p4: 500 lines, 26 Nov 2026)
                        already += 1
                        continue
                    if float(s) < 0.5:
                        continue
                    boxes.append(nb)
                    txts.append(tx)
                    scores.append(float(s))
                    models.append("det_small+rec_small_300dpi")
                    new_lines += 1
                    kept += 1
                    weak_added += float(s) < CONF_MIN
                if not kept and len(found) > already:
                    unresolved_text_regions += 1  # new text detected but not readable even at 300 DPI
                elif not kept:
                    non_text_regions += 1  # only already-read text in the band: the rest of its ink is not text
            # quality after recovery, from the final set of lines (first-pass values stay as first_pass_*)
            coverage_after = float((ink & _boxes_mask(ink.shape, boxes)).sum() / ink_total) if ink_total else 1.0
        t_fallback = time.time() - t
        # accepted only when nothing readable is left unresolved; ink with no text in it (rules, logos) is
        # recorded, not counted against the page
        final_passed = (still_weak + weak_added == 0 and suspects_left == 0 and unresolved_text_regions == 0
                        and skipped_regions == 0)
        h, w = img.shape[:2]
        page.close()
    finally:
        doc.close()
    return {"index": index, "width": w, "height": h, "dpi": DPI,
            "lines": [_line_out(b, tx, s, mdl, alts.get(i))
                      for i, (b, tx, s, mdl) in enumerate(zip(boxes, txts, scores, models, strict=True))],
            "quality": {"passed": final_passed, "first_pass_passed": passed, "weak_lines": len(weak),
                        "weak_lines_after_retry": still_weak + weak_added,
                        "unresolved_text_regions": unresolved_text_regions, "non_text_regions": non_text_regions,
                        "rule_only_regions": rule_only_regions,
                        "coverage_after_retry": round(coverage_after, 3),
                        "separator_suspects": len(suspects), "separator_suspects_after_retry": suspects_left,
                        "coverage": round(coverage, 3), "missing_regions": len(missing),
                        "fixed_lines": fixed_lines, "added_lines": new_lines, "skipped_regions": skipped_regions,
                        "second_pass_lines": second_pass, "number_disagreements": len(alts)},
            "first_pass_reused": prior is not None,
            "seconds": {"render": round(t_render, 2), "primary": round(t_primary, 2),
                        "fallback": round(t_fallback, 2), "total": round(time.time() - t0, 2)}}


def _blank_runs(colink: np.ndarray, min_run: int) -> list[tuple[int, int]]:
    """[start, end) runs of ink-free columns between the first and last inked column."""
    xs = np.where(colink)[0]
    if len(xs) == 0:
        return []
    out, start = [], None
    for x in range(int(xs[0]), int(xs[-1]) + 1):
        if not colink[x]:
            start = x if start is None else start
        elif start is not None:
            if x - start >= min_run:
                out.append((start, x))
            start = None
    return out


def table_check(job: tuple) -> dict:
    """Image checks for OCR tables of one page, one 300 DPI render (job: pdf, page index, {"splits": [...],
    "empties": [...]}, boxes in 200-DPI pixels). splits: see split_cells. empties: value cells the OCR left
    empty ({"box"}): each comes back "blank" (no ink once ruling lines are removed), "dash" (one short horizontal
    bar: a printed nil, ae_adq p89, which detection never boxes) or "ink" (anything else: unread content)."""
    import pypdfium2 as pdfium

    pdf_path, index, req = job[0], job[1], job[2]
    doc = pdfium.PdfDocument(pdf_path)
    try:
        page = doc[index]
        hi = render(page, RETRY_DPI)
        page.close()
    finally:
        doc.close()
    return {"splits": split_cells((pdf_path, index, req.get("splits", [])), hi) if req.get("splits") else [],
            "empties": _empty_cells(hi, req.get("empties", []))}


def _empty_cells(hi: np.ndarray, requests: list[dict]) -> list[str]:
    import cv2

    if not requests:
        return []
    k = RETRY_DPI / DPI
    run = int(RULE_RUN * k)
    ink = _ink_mask(hi)
    u = ink.astype(np.uint8)
    rules = (cv2.morphologyEx(u, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (run, 1)))
             | cv2.morphologyEx(u, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, run))))
    rest = (ink & ~rules.astype(bool)).astype(np.uint8)
    out = []
    for rq in requests:
        x0, y0, x1, y1 = (int(v * k) for v in rq["box"])
        th = max(1, y1 - y0)  # the row's text height
        pad = int(0.15 * th)
        # rows sit close together: the crop keeps to the row's own height, and ink cut by its top or bottom edge
        # belongs to the rows above and below (ae_adq p89, 12 dashes were first taken for unread ink that way)
        cell = rest[max(0, y0):y1, max(0, x0 - pad):x1 + pad]
        n, _, stats, _ = cv2.connectedComponentsWithStats(cell, connectivity=8)
        # specks out; a superscript ("²Other movements", p89) makes the row box tall, so the floor stays low
        # enough for a 10x4 px dash at 300 DPI in a 65 px row
        comps = [s for s in stats[1:] if s[cv2.CC_STAT_AREA] >= max(8, int(0.004 * th * th))
                 and s[cv2.CC_STAT_TOP] > 0 and s[cv2.CC_STAT_TOP] + s[cv2.CC_STAT_HEIGHT] < cell.shape[0]]
        if not comps:
            out.append("blank")
        elif (len(comps) == 1 and comps[0][cv2.CC_STAT_WIDTH] >= 1.5 * comps[0][cv2.CC_STAT_HEIGHT]
              and comps[0][cv2.CC_STAT_HEIGHT] <= 0.35 * th and comps[0][cv2.CC_STAT_WIDTH] <= 1.5 * th):
            out.append("dash")
        else:
            out.append("ink")
    return out


def split_cells(job: tuple, hi: np.ndarray | None = None) -> list[dict]:
    """Image check for text cells that cover 2+ value columns (job: pdf, page index, requests; each request
    {"text", "box": [x0, y0, x1, y1], "cols": [[x0, x1], ...]} in 200-DPI pixels).

    A cell is split only when (1) the line crop at 300 DPI has an ink-free gap whose left side meets a value
    column's right edge or whose right side meets the next column's left edge, for every column boundary it
    covers, and (2) rec small reads each part and the parts rejoin to the original reading, spaces ignored.
    Otherwise the request comes back unverified with its reason, and the caller decides."""
    import pypdfium2 as pdfium

    pdf_path, index, requests = job[0], job[1], job[2]
    if hi is None:
        doc = pdfium.PdfDocument(pdf_path)
        try:
            page = doc[index]
            hi = render(page, RETRY_DPI)
            page.close()
        finally:
            doc.close()
    k = RETRY_DPI / DPI
    out = []
    for rq in requests:
        x0, y0, x1, y1 = rq["box"]
        oy, oy1 = int(max(0, y0 * k - 3)), int(min(hi.shape[0], y1 * k + 3))
        ox, ox1 = int(max(0, x0 * k - 3)), int(min(hi.shape[1], x1 * k + 3))
        crop = hi[oy:oy1, ox:ox1]
        h = max(1, oy1 - oy)
        runs = _blank_runs(_ink_mask(crop).any(axis=0), max(3, int(0.15 * h)))
        tol = 0.6 * h
        cuts = []
        for a, b in zip(rq["cols"], rq["cols"][1:], strict=False):
            right, left = a[1] * k - ox, b[0] * k - ox
            near = [(min(abs(s - right), abs(e - left)), s, e) for s, e in runs
                    if abs(s - right) <= tol or abs(e - left) <= tol]
            if not near:
                break
            _, s, e = min(near)
            cuts.append((s + e) // 2)
        if len(cuts) != len(rq["cols"]) - 1 or cuts != sorted(set(cuts)):
            out.append({"verified": False, "reason": "no ink-free gap at the column edges"})
            continue
        bounds = [0, *cuts, crop.shape[1]]
        parts, scores = [], []
        for a, b in zip(bounds, bounds[1:], strict=False):
            rr = _fallback(crop[:, a:b], use_det=False, use_cls=False, use_rec=True)
            parts.append((rr.txts[0] if rr.txts else "").strip())
            scores.append(float(rr.scores[0]) if rr.scores else 0.0)
        same = re.sub(r"\s", "", "".join(parts)) == re.sub(r"\s", "", rq["text"])
        ok = same and all(parts) and min(scores) >= CONF_MIN
        out.append({"verified": ok, "parts": parts, "scores": [round(s, 3) for s in scores],
                    "cuts_px300": [c + ox for c in cuts],
                    "reason": "" if ok else ("parts do not rejoin to the line reading" if not same
                                             else "a part is empty or under the confidence floor")})
    return out


NUMBER_TOKEN = re.compile(r"[(\-]?\d+(?:[.,]\d+)*(?::\d+(?:\.\d+)?)?\)?%?")


def _note_disagreement(alts: dict, i: int, cur: str, cur_s: float, cur_model: str, new: str, new_s: float,
                       new_model: str) -> None:
    """Two recognizers read different numbers on one line: whichever wins, the other reading is kept on the line
    (confidence is not calibrated across models; the disagreement itself is evidence)."""
    if sorted(NUMBER_TOKEN.findall(cur)) == sorted(NUMBER_TOKEN.findall(new)):
        return
    seen = {a["text"] for a in alts.get(i, [])}
    for text, sc, mdl in ((cur, cur_s, cur_model), (new, new_s, new_model)):
        if text not in seen:
            alts.setdefault(i, []).append({"text": text, "conf": round(sc, 3), "model": mdl})
            seen.add(text)


def _line_out(box, text: str, score: float, model: str, alt: list[dict] | None) -> dict:
    out = {"text": text, "conf": round(float(score), 3), "model": model,
           "box": [[round(float(x), 1), round(float(y), 1)] for x, y in box]}
    if alt:
        out["readings"] = alt  # every reading seen, the kept one included
    return out


def _box_overlap(a: list, b: list) -> float:
    """Intersection / smaller area of two 4-point boxes (axis-aligned bounds)."""
    ax0, ax1 = min(p[0] for p in a), max(p[0] for p in a)
    ay0, ay1 = min(p[1] for p in a), max(p[1] for p in a)
    bx0, bx1 = min(p[0] for p in b), max(p[0] for p in b)
    by0, by1 = min(p[1] for p in b), max(p[1] for p in b)
    iw, ih = min(ax1, bx1) - max(ax0, bx0), min(ay1, by1) - max(ay0, by0)
    if iw <= 0 or ih <= 0:
        return 0.0
    return iw * ih / max(1e-6, min((ax1 - ax0) * (ay1 - ay0), (bx1 - bx0) * (by1 - by0)))


def odd_glyph(text: str) -> bool:
    """A replacement character, or a word mixing ASCII and non-ASCII letters ("AÊD' million" for AED' million,
    ae_adq p18, p60, p94, p118: rec tiny at 0.91, above CONF_MIN, so nothing read it again). Such a line is read
    again like a line with digits; a word that really is accented ("Société") only costs that re-read."""
    if "�" in text:
        return True
    for tok in text.split():
        letters = [c for c in tok if c.isalpha()]
        if any(ord(c) < 128 for c in letters) and any(ord(c) >= 128 for c in letters):
            return True
    return False


def suspect_separator_lines(lines: list[dict]) -> list[int]:
    """Indexes of lines with a number grouped by '.' ("3.924") on a page that groups thousands by ',' elsewhere
    ("8,587"): the OCR likely read a comma as a period. Pages that group with '.' throughout are not flagged."""
    comma = sum(len(COMMA_GROUPED.findall(ln["text"])) for ln in lines)
    if comma < 3:
        return []
    return [i for i, ln in enumerate(lines) if DOT_GROUPED.search(ln["text"])]


def _line_geom(line):
    xs, ys = [p[0] for p in line["box"]], [p[1] for p in line["box"]]
    return min(xs), min(ys), max(xs), max(ys)


def reconstruct(lines: list[dict]) -> list[dict]:
    """FINAL flow D layout: reading order (rows by y, then x), rows into paragraphs by vertical gap, headings
    (short, mostly capitals), tables (3+ consecutive rows of 3+ cells). Each block keeps its source lines."""
    items = sorted(lines, key=lambda ln: (_line_geom(ln)[1], _line_geom(ln)[0]))
    rows = []
    for ln in items:
        x0, y0, x1, y1 = _line_geom(ln)
        mid = (y0 + y1) / 2
        if rows and abs(rows[-1]["mid"] - mid) < (y1 - y0) * 0.6:
            rows[-1]["cells"].append((x0, ln["text"], ln))
            rows[-1]["y1"] = max(rows[-1]["y1"], y1)
        else:
            rows.append({"mid": mid, "y0": y0, "y1": y1, "cells": [(x0, ln["text"], ln)]})
    for r in rows:
        r["cells"].sort(key=lambda c: (c[0], c[1]))  # same order as the FINAL flow: x, then text
    blocks, para, para_lines, prev = [], [], [], None
    heights = [r["y1"] - r["y0"] for r in rows] or [20]
    gap_limit = float(np.median(heights)) * 1.2

    def flush():
        nonlocal para, para_lines
        if para:
            blocks.append({"type": "paragraph", "text": " ".join(para), "lines": para_lines})
            para, para_lines = [], []

    i = 0
    while i < len(rows):
        run = i
        while run < len(rows) and len(rows[run]["cells"]) >= 3:
            run += 1
        if run - i >= 3:  # table
            flush()
            blocks.append({"type": "table", "rows": [[c[1] for c in rows[j]["cells"]] for j in range(i, run)],
                           "lines": [c[2] for j in range(i, run) for c in rows[j]["cells"]]})
            prev, i = rows[run - 1], run
            continue
        r = rows[i]
        text = " ".join(c[1] for c in r["cells"]).strip()
        letters = re.sub(r"[^A-Za-z]", "", text)
        heading = (len(text) < 80 and letters and sum(ch.isupper() for ch in letters) / len(letters) > 0.8
                   and len(letters) > 3)
        if heading:
            flush()
            if blocks and blocks[-1]["type"] == "heading" and prev is not None and r["y0"] - prev["y1"] <= gap_limit:
                blocks[-1]["text"] += " " + text  # a heading that wraps onto several lines
                blocks[-1]["lines"] += [c[2] for c in r["cells"]]
            else:
                blocks.append({"type": "heading", "text": text, "lines": [c[2] for c in r["cells"]]})
        else:
            if para and prev is not None and r["y0"] - prev["y1"] > gap_limit:
                flush()
            para.append(text)
            para_lines += [c[2] for c in r["cells"]]
        prev, i = r, i + 1
    flush()
    return blocks


def blocks_text(blocks: list[dict]) -> str:
    """Page text from layout blocks, exactly as the extraction engine built it (tables as 'a | b | c' rows)."""
    return "\n".join(b["text"] if b["type"] != "table" else "\n".join(" | ".join(c) for c in b["rows"])
                     for b in blocks)
