"""PDF page classification and native text, with pypdfium2 (ported unchanged from the tested extraction engine).

DIGITAL   text layer, little image (or a short page with real text: signature block, cover)
HYBRID    text layer plus images covering 10-50% of the page
OCR_LAYER text layer on a page that is 50%+ image (a searchable scan): flow D checks the old layer
BROKEN    text layer with > 5% replacement/private-use characters or < 55% letters and digits
SCANNED   no usable text, a big image or visible ink
BLANK     no text, no big image and (almost) no ink
"""

from __future__ import annotations

import re

from ctsdps.parsing.common import NUMBER, WORD
from ctsdps.parsing.pdf.native import page_geometry

# old-layer page-number rule (owner-approved 25 Nov 2026): see layers.py
MARGIN_BAND = 0.08
MARGIN_INT = re.compile(r"\d{1,4}")


def margin_only_ints(page, geometry: dict | None = None) -> list[str]:
    """Plain 1-4 digit integers whose every occurrence on the page is in the top or bottom MARGIN_BAND."""
    h = page.get_height() or 1.0
    g = geometry or page_geometry(page)
    inside, body = set(), set()
    for w in g["words"]:
        if not w["box"]:
            continue
        mid = (w["box"][1] + w["box"][3]) / 2 / h  # 0 = top of the page, 1 = bottom
        for n in NUMBER.findall(w["text"]):
            (inside if mid < MARGIN_BAND or mid > 1 - MARGIN_BAND else body).add(n)
    return sorted(n for n in inside - body if MARGIN_INT.fullmatch(n))


def classify_page(page, pdfium_raw, geometry: dict | None = None) -> tuple[str, str, dict]:
    """One page: (kind, native text, measurements). geometry: page_geometry(page), computed here when needed."""
    w, h = page.get_size()
    if geometry is not None:
        text = geometry["raw_text"]  # FPDFText_GetText over the whole page: the same string get_text_range gives
    else:
        tp = page.get_textpage()
        try:
            text = tp.get_text_range()
        finally:
            tp.close()
    words = len(WORD.findall(text))
    stripped = re.sub(r"\s", "", text)
    bad = sum(1 for c in stripped if c == "�" or 0xE000 <= ord(c) <= 0xF8FF or (ord(c) < 32))
    # fill-in lines of forms ("......", "_____") are not broken text: drop repeated punctuation before the ratio
    letters_view = re.sub(r"(_|[^\w])\1{2,}", "", stripped)
    alnum = sum(1 for c in letters_view if c.isalnum())
    img_area = 0.0
    for obj in page.get_objects(filter=[pdfium_raw.FPDF_PAGEOBJ_IMAGE], max_depth=5):
        left, bottom, right, top = obj.get_bounds()
        img_area += max(0.0, right - left) * max(0.0, top - bottom)
    cover = min(1.0, img_area / (w * h)) if w and h else 0.0
    m = {"text_chars": words, "image_cover": round(cover, 3),
         "bad_char_ratio": round(bad / len(stripped), 3) if stripped else 0.0,
         "alnum_ratio": round(alnum / len(letters_view), 3) if letters_view else 0.0}
    if words >= 200 and (m["bad_char_ratio"] > 0.05 or m["alnum_ratio"] < 0.55):
        return "BROKEN", text, m
    if words >= 200 and cover >= 0.5:
        m["margin_ints"] = margin_only_ints(page, geometry)
        return "OCR_LAYER", text, m
    if words >= 200 and cover >= 0.1:
        return "HYBRID", text, m
    if words >= 30:
        return "DIGITAL", text, m
    if cover >= 0.1:
        return "SCANNED", text, m
    if words > 0:
        # a short page with real text (signature block, cover, "Intentionally left blank"): keep its text
        return "DIGITAL", text, m
    # little text and no big image: blank, or text drawn as vector outlines (render and look for ink)
    bitmap = page.render(scale=1, grayscale=True)
    try:
        ink = float((bitmap.to_numpy() < 200).mean())
    finally:
        bitmap.close()
    m["ink"] = round(ink, 4)
    return ("SCANNED" if ink > 0.005 else "BLANK"), text, m


def native_lines(page, geometry: dict | None = None) -> list[dict]:
    """The text layer as lines with their boxes ([x0, y0, x1, y1] PDF points, origin top-left) for evidence.
    The page text itself is get_text_range (tested); lines come from the single-pass reader in native.py."""
    g = geometry or page_geometry(page)
    return [{"text": ln["text"], "box": ln["box"]} for ln in g["lines"] if ln["box"]]


def is_outside_page(box, width: float, height: float, edge: float = 0.5) -> bool:
    """A word box ([x0, y0, x1, y1], origin top-left) lying wholly off the visible page."""
    return bool(box) and (box[0] >= width - edge or box[2] <= edge or box[1] >= height - edge or box[3] <= edge)


def outside_page_words(geometry: dict, width: float, height: float) -> int:
    """Words in the text layer drawn wholly off the page: clipped content no reader sees (e.g. the right half
    of a table from a spread, 161 of 523 words on lk_eb_creasy p110; 6 of 25 corpus PDFs have such pages).
    Kept as text (it is data in the file), but it is not visual evidence and an OCR of the page cannot see it."""
    return sum(1 for w in geometry["words"] if w["box"] and any(c.isalnum() for c in w["text"])
               and is_outside_page(w["box"], width, height))


def text_visibility(geometry: dict) -> dict:
    """Share of words drawn smaller than 1.5 pt (invisible to a reader: squashed or hidden text layers).
    Only words with letters or digits count (a dash or rule glyph is thin by design), and only from 10 words."""
    hs = [w["box"][3] - w["box"][1] for w in geometry["words"] if w["box"] and any(c.isalnum() for c in w["text"])]
    if len(hs) < 10:
        return {}
    tiny = sum(1 for x in hs if x < 1.5) / len(hs)
    return {"tiny_text_ratio": round(tiny, 3), "text_visible": tiny < 0.5}
