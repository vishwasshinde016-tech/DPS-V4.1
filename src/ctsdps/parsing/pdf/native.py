"""Single-pass native text geometry for one PDF page (pypdfium2 raw API).

Replaces the earlier per-rectangle reader (get_text_bounded per rect re-scans the whole page: O(rects x chars),
3.4 s on a dense page, and it returned overlapping duplicate lines). Here every character is visited once: its
Unicode value and box come from the same text page, so words, lines and text stay index-aligned. Cost is linear in
characters (~5-20 ms per page).

Rules (checked on 6,423 corpus pages: the non-space characters of `text` equal pdfium's raw text on every page,
and no number is split):
- a gap is measured against the word's height, never a single glyph's (a comma's box is tiny: measuring against it
  split "107,051,866" into "107,051 ,866");
- a space between a digit and ",ddd" / ".dd" narrower than 0.45 x height is kerning and does not split the number;
- layers without line breaks (one huge line): a new line starts when the baseline moves by more than 0.6 x height.

Output boxes are PDF points with the origin at the top-left: [x0, y0, x1, y1].
"""

from __future__ import annotations

import ctypes

import pypdfium2.raw as raw

_NEWLINE = {"\r", "\n"}
JOIN_GAP = 0.45  # x glyph height: a "space" narrower than this inside a number is kerning, not a separator
LINE_JUMP = 0.6  # x glyph height: baseline move that starts a new line
SPLIT_GAP = 0.9  # x glyph height: a gap this wide with no space character still separates two words


def _text(tp, n: int) -> str:
    """The whole page text in one call, one UTF-16 unit per character index (pdfium's own indexing)."""
    if n <= 0:
        return ""
    buf = ctypes.create_string_buffer(n * 2 + 2)
    got = raw.FPDFText_GetText(tp, 0, n, ctypes.cast(buf, ctypes.POINTER(ctypes.c_ushort)))
    return buf.raw[: max(0, got - 1) * 2].decode("utf-16-le", errors="replace")


def _chars(tp, n: int) -> list[str]:
    """Per-index characters when the page has characters outside the BMP: pdfium gives each UTF-16 half its own
    index. A pair becomes one character at the first index and "" at the second; a lone half becomes U+FFFD."""
    units = [raw.FPDFText_GetUnicode(tp, i) for i in range(n)]
    out = []
    i = 0
    while i < n:
        u = units[i]
        if 0xD800 <= u <= 0xDBFF and i + 1 < n and 0xDC00 <= units[i + 1] <= 0xDFFF:
            out += [chr(0x10000 + ((u - 0xD800) << 10) + (units[i + 1] - 0xDC00)), ""]
            i += 2
            continue
        out.append("�" if 0xD800 <= u <= 0xDFFF else chr(u))
        i += 1
    return out


def page_geometry(page) -> dict:
    """{'raw_text', 'text', 'words', 'lines'} for one pypdfium2 page.

    raw_text: pdfium's text exactly (what classification measures); text: the lines joined by newlines, with the
    number fix applied. word: {'text', 'box'}; line: {'text', 'box', 'words': [word indexes]}.
    """
    h = page.get_height()
    tp_obj = page.get_textpage()
    try:
        tp = tp_obj.raw
        n = raw.FPDFText_CountChars(tp)
        text = _text(tp, n)
        chars = list(text) if len(text) == n else _chars(tp, n)  # one entry per pdfium character index
        left, right, bottom, top = ctypes.c_double(), ctypes.c_double(), ctypes.c_double(), ctypes.c_double()
        pl, pr, pb, pt = ctypes.byref(left), ctypes.byref(right), ctypes.byref(bottom), ctypes.byref(top)
        get_box = raw.FPDFText_GetCharBox
        words: list[dict] = []
        lines: list[dict] = []
        line_words: list[int] = []
        w_chars: list[str] = []
        w_box: list[float] | None = None  # pdf coords: left, bottom, right, top
        pending_space = False

        def end_word():
            nonlocal w_chars, w_box
            if w_chars:
                line_words.append(len(words))
                box = None if w_box is None else [round(w_box[0], 2), round(h - w_box[3], 2),
                                                  round(w_box[2], 2), round(h - w_box[1], 2)]
                words.append({"text": "".join(w_chars), "box": box})
            w_chars, w_box = [], None

        def end_line():
            nonlocal line_words
            end_word()
            if line_words:
                ws = [words[k] for k in line_words]
                bs = [w["box"] for w in ws if w["box"]]
                lines.append({"text": " ".join(w["text"] for w in ws),
                              "box": [min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs),
                                      max(b[3] for b in bs)] if bs else None,
                              "words": line_words})
            line_words = []

        for i in range(n):
            ch = chars[i]
            if not ch:  # second half of a surrogate pair, already part of the previous character
                continue
            if ch in _NEWLINE:
                end_line()
                pending_space = False
                continue
            if ch.isspace() or ch == "\x00":
                if w_chars:
                    pending_space = True
                continue
            has_box = bool(get_box(tp, i, pl, pr, pb, pt))
            if not has_box:
                if pending_space:
                    end_word()
                    pending_space = False
                w_chars.append(ch)
                continue
            lo, ro, bo, to = left.value, right.value, bottom.value, top.value
            ht = max(to - bo, 0.5)
            if w_box is not None:
                gap = lo - w_box[2]
                wh = max(w_box[3] - w_box[1], ht)
                if pending_space:
                    kerned_number = (w_chars and w_chars[-1].isdigit() and ch in ",." and gap < JOIN_GAP * wh
                                     and abs((w_box[1] + w_box[3]) / 2 - (bo + to) / 2) < 0.3 * wh)
                    if not kerned_number:
                        end_word()
                elif gap > max(2.0, SPLIT_GAP * wh):  # columns pdfium did not separate with a space
                    end_word()
            pending_space = False
            if w_box is None:
                # a layer without line breaks (one huge line): start a new line when the baseline moves
                if line_words:
                    lb = words[line_words[-1]]["box"]
                    if lb is not None:
                        lh = max(lb[3] - lb[1], ht, 1.0)
                        if abs((h - (lb[1] + lb[3]) / 2) - (bo + to) / 2) > LINE_JUMP * lh:
                            end_line()
                w_box = [lo, bo, ro, to]
            else:
                w_box[0], w_box[1] = min(w_box[0], lo), min(w_box[1], bo)
                w_box[2], w_box[3] = max(w_box[2], ro), max(w_box[3], to)
            w_chars.append(ch)
        end_line()
        return {"raw_text": text, "text": "\n".join(ln["text"] for ln in lines), "words": words, "lines": lines}
    finally:
        tp_obj.close()
