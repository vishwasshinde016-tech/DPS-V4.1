"""Old OCR layers (searchable scans) and hybrid pages: how flow D's reading and the page's own text layer combine.

Ported unchanged from the tested extraction engine, including the page-number rule (owner-approved 25 Nov 2026).
"""

from __future__ import annotations

import re
from collections import Counter

from ctsdps.parsing.common import word_bag_agreement

WORDS = re.compile(r"\w+")

LAYER_AGREEMENT = 0.9
FRAGMENT_SHARE, LONGEST_LINE = 0.25, 1000
FORGIVE_WORD_BAG = 0.9


def layer_is_healthy(text: str) -> bool:
    """Not split into 1-2 character lines (US credit agreement) and not one huge line (Talen)."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return False
    fragmented = sum(1 for ln in lines if len(ln) <= 2) / len(lines) >= FRAGMENT_SHARE
    return not fragmented and max(len(ln) for ln in lines) <= LONGEST_LINE


# words whose presence or count changes legal meaning: any difference between the layer and flow D rejects the layer
CRITICAL_TERMS = re.compile(r"\b(not|no|nor|never|neither|none|cannot|except|unless|without|least|most|minimum|"
                            r"maximum|less|more|greater|exceed|exceeds|exceeding|below|above|prior|after|before)\b")
# a number with its sign and kind kept: (4,324) / -3 / 9.5% / 4.50:1 / 1,250
SIGNED_NUMBER = re.compile(r"[(\-]?\d+(?:[.,]\d+)*(?::\d+(?:\.\d+)?)?\)?%?")
PLAIN_INT = re.compile(r"\d{1,4}")
MINUS_SIGNS = str.maketrans({"−": "-", "–": "-"})  # minus sign, en dash used as minus


def _numbers(text: str) -> Counter:
    return Counter(SIGNED_NUMBER.findall(text.translate(MINUS_SIGNS)))


def _words(text: str) -> Counter:
    return Counter(w for w in WORDS.findall(text.lower()) if not w.isdigit())


def decide_old_layer(layer: str, ocr_text: str, margin_ints: list[str]) -> dict:
    """Keep the old OCR layer only when flow D agrees with it: words, numbers and legal operators.

    Changed 26 Nov 2026 (independent review): the tested engine compared sets of single characters, so "shall pay"
    and "shall not pay" agreed 1.0, and numbers as sets, so a duplicated amount could vanish. Now:
    - words: shared / all, each word counted as often as it occurs (numbers excluded), >= LAYER_AGREEMENT;
    - numbers: every signed number of the layer (count included) must be in flow D's reading; plain 1-4 digit
      integers found only in the page margins may be missing (page-number rule, owner-approved 25 Nov 2026) when
      the layer is healthy and the words agree at FORGIVE_WORD_BAG;
    - critical terms (not, except, at least, minimum, ...): the same count in both, or the layer is rejected.
    A rejected layer is read again in full by flow D; the layer is never the only reading of a disputed page."""
    lw, ow = _words(layer), _words(ocr_text)
    agree = sum((lw & ow).values()) / max(1, sum((lw | ow).values()))
    missing_c = _numbers(layer) - _numbers(ocr_text)
    missing = sorted(set(missing_c.elements()))
    plain_missing = {re.sub(r"[()\-%]", "", m) for m in missing}
    forgiven = (bool(missing) and all(PLAIN_INT.fullmatch(m) for m in missing) and plain_missing <= set(margin_ints)
                and layer_is_healthy(layer) and word_bag_agreement(layer, ocr_text) >= FORGIVE_WORD_BAG)
    lc, oc = Counter(CRITICAL_TERMS.findall(layer.lower())), Counter(CRITICAL_TERMS.findall(ocr_text.lower()))
    critical = sorted(set(((lc - oc) + (oc - lc)).elements()))
    keep = agree >= LAYER_AGREEMENT and (not missing or forgiven) and not critical
    out = {"keep_layer": keep, "layer_agreement": round(agree, 3)}
    if missing:
        out["layer_numbers_missing_in_ocr"] = missing
    if forgiven:
        out["layer_margin_numbers_ignored"] = missing
    if critical:
        out["layer_critical_terms_differ"] = critical
    return out


def _overlap(a: list[float], b: list[float]) -> float:
    """Intersection area / the smaller box's area (boxes [x0, y0, x1, y1])."""
    iw, ih = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    if iw <= 0 or ih <= 0:
        return 0.0
    small = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return iw * ih / max(small, 1e-6)


def hybrid_merge(native_lines: list[dict], ocr_lines: list[dict], px_to_pt: float) -> dict:
    """Which flow D lines of a hybrid page add content, matched by position first, then by text.

    native_lines: [{'text', 'box' [x0, y0, x1, y1] PDF points}]; ocr_lines: flow D lines (4-point boxes, pixels).
    An OCR line that overlaps no native line is new (an image region: stamp, scanned table); one that overlaps
    native lines with the same words is a duplicate; one that overlaps but reads differently is disputed and kept
    next to the native text, with its numbers compared. Changed 26 Nov 2026 (independent review): the page-wide
    vocabulary rule dropped "Revenue 200 Expense 100" because every word already occurred on the page.
    Returns {'new': [i], 'disputed': [i], 'disputed_numbers': [i], 'duplicates': n}."""
    out: dict = {"new": [], "disputed": [], "disputed_numbers": [], "duplicates": 0}
    for i, ln in enumerate(ocr_lines):
        xs, ys = [p[0] * px_to_pt for p in ln["box"]], [p[1] * px_to_pt for p in ln["box"]]
        box = [min(xs), min(ys), max(xs), max(ys)]
        near = [n for n in native_lines if n.get("box") and _overlap(box, n["box"]) >= 0.3]
        if not near:
            out["new"].append(i)
            continue
        near_text = " ".join(n["text"] for n in near)
        ow, nw = _words(ln["text"]), _words(near_text)
        numbers_differ = bool(_numbers(ln["text"]) - _numbers(near_text))
        if not numbers_differ and sum((ow & nw).values()) >= 0.6 * max(1, sum(ow.values())):
            out["duplicates"] += 1
            continue
        out["disputed"].append(i)
        if numbers_differ:
            out["disputed_numbers"].append(i)
    return out
