"""Flow W, the FINAL DOCX clause-numbering flow (owner-approved 25 Nov 2026), ported from
Covanent\\ocr-flows\\FINAL-docx-clause-numbering-flow-W\\flow_w.py.

Word generates list numbers ("1.", "1.1", "(a)") from word/numbering.xml; they are not in the text, and
python-docx loses them. This resolver reads abstractNum levels (start, numFmt, lvlText), num lvlOverride /
startOverride, numbering set through paragraph styles, and keeps one counter set per abstractNum, as Word does.

The algorithm is unchanged. The one difference: the FINAL file returned {first 60 characters of text: label};
here labels are keyed by the paragraph's XML element, so two paragraphs with the same opening words cannot collide.
Tested in FINAL: 56/56 labels equal to Word's own (python-docx 0/56).
"""

from __future__ import annotations

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _roman(n: int, upper: bool) -> str:
    vals = [(1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"), (50, "l"), (40, "xl"),
            (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")]
    out = ""
    for v, s in vals:
        while n >= v:
            out, n = out + s, n - v
    return out.upper() if upper else out


LIST_MAX = 32767  # Word's largest list number; a file can store any w:start, including negative ones


def _fmt(n: int, kind: str) -> str:
    if kind == "decimal" or not 1 <= n <= LIST_MAX:
        # letters and roman numerals exist for 1..LIST_MAX only: a counter at 0 or below (w:start="-1") made the
        # letter loop below run forever, and a huge one would build a roman string of millions of characters
        return str(n)
    if kind in ("lowerLetter", "upperLetter"):
        s = ""
        while n:
            n, r = divmod(n - 1, 26)
            s = chr(97 + r) + s
        return s.upper() if kind == "upperLetter" else s
    if kind in ("lowerRoman", "upperRoman"):
        return _roman(n, kind == "upperRoman")
    if kind == "decimalZero":
        return f"{n:02d}"
    return ""  # bullet / none


def _val(el, tag: str):
    child = el.find(f"{W}{tag}")
    return child.get(f"{W}val") if child is not None else None


def resolve_labels(document_root, numbering_root, styles_root) -> dict:
    """{paragraph element: label}. Only numbered paragraphs appear; bullets give ""."""
    if numbering_root is None:
        return {}
    abstract = {}
    for a in numbering_root.findall(f"{W}abstractNum"):
        lv = {}
        for lvl in a.findall(f"{W}lvl"):
            lv[int(lvl.get(f"{W}ilvl"))] = {"start": int(_val(lvl, "start") or 1),
                                           "fmt": _val(lvl, "numFmt") or "decimal",
                                           "text": _val(lvl, "lvlText") or ""}
        abstract[a.get(f"{W}abstractNumId")] = lv
    nums = {}
    for n in numbering_root.findall(f"{W}num"):
        aid = n.find(f"{W}abstractNumId").get(f"{W}val")
        over = {}
        for o in n.findall(f"{W}lvlOverride"):
            so = o.find(f"{W}startOverride")
            if so is not None:
                over[int(o.get(f"{W}ilvl"))] = int(so.get(f"{W}val"))
        nums[n.get(f"{W}numId")] = (aid, over)
    # A style's numbering is resolved through its basedOn chain, numId and ilvl separately, as Word does: uk_msc
    # "Appendix Text 2" sets only ilvl 1 and takes numId 46 from "Appendix Text 1" (412 clause numbers such as
    # "2.1" were missing and the 311 below them counted from the wrong parent, checked against Word, 27 Nov 2026)
    own: dict = {}
    if styles_root is not None:
        for st in styles_root.findall(f"{W}style"):
            np_ = st.find(f"{W}pPr/{W}numPr")
            nid = np_.find(f"{W}numId") if np_ is not None else None
            il = np_.find(f"{W}ilvl") if np_ is not None else None
            base = st.find(f"{W}basedOn")
            own[st.get(f"{W}styleId")] = (nid.get(f"{W}val") if nid is not None else None,
                                          int(il.get(f"{W}val")) if il is not None else None,
                                          base.get(f"{W}val") if base is not None else None)
    style_num = {}
    for sid in own:
        num_id = ilvl = None
        cur, hops = sid, 0
        while cur in own and hops < 20 and (num_id is None or ilvl is None):
            n, lv, base = own[cur]
            num_id = n if num_id is None else num_id
            ilvl = lv if ilvl is None else ilvl
            cur, hops = base, hops + 1
        if num_id is not None:
            style_num[sid] = (num_id, ilvl or 0)
    counters: dict = {}
    seen_num: set = set()
    out = {}
    for p in document_root.iter(f"{W}p"):
        np_ = p.find(f"{W}pPr/{W}numPr")
        num_id = ilvl = None
        if np_ is not None and np_.find(f"{W}numId") is not None:
            num_id = np_.find(f"{W}numId").get(f"{W}val")
            il = np_.find(f"{W}ilvl")
            ilvl = int(il.get(f"{W}val")) if il is not None else 0
        else:
            ps = p.find(f"{W}pPr/{W}pStyle")
            if ps is not None and ps.get(f"{W}val") in style_num:
                num_id, ilvl = style_num[ps.get(f"{W}val")]
        if num_id in (None, "0") or num_id not in nums:
            continue
        aid, over = nums[num_id]
        levels = abstract.get(aid, {})
        c = counters.setdefault(aid, {})
        if num_id not in seen_num:
            # a numId's startOverride restarts its levels the first time it is used, from the level it is first
            # used at down; the parent levels keep running. Checked against Word itself (read-only COM export):
            # natwest_property_investment overrides all 9 levels on an alternative clause 6.1 at level 1, and Word
            # shows 6.1 and then 7 for the next heading, not 0.1 and 1
            seen_num.add(num_id)
            for lvl_no, start in over.items():
                if lvl_no >= ilvl:
                    c[lvl_no] = start - 1
        lvl = levels.get(ilvl, {"start": 1, "fmt": "decimal", "text": f"%{ilvl + 1}."})
        c[ilvl] = c.get(ilvl, lvl["start"] - 1) + 1
        for deeper in [k for k in c if k > ilvl]:
            del c[deeper]
        for k in range(ilvl):
            # a parent level never used yet counts as used at its start value, as Word counts it: vic_dtf numbers
            # level-3 headings in a table before the first Heading 1, and Word then numbers that heading 2
            c.setdefault(k, levels.get(k, {"start": 1})["start"])
        label = lvl["text"]
        for k in range(ilvl + 1):
            lv = levels.get(k, {"start": 1, "fmt": "decimal"})
            label = label.replace(f"%{k + 1}", _fmt(c.get(k, lv["start"]), lv["fmt"]))
        # a bullet keeps a label so the item stays a list item: the file's own character ("-" in vic_dtf), or "•" for
        # a symbol-font glyph in the private use area (U+F0B7 in Symbol, as Word reports it for natwest)
        if lvl["fmt"] == "bullet":
            label = label if label and not any("" <= ch <= "" for ch in label) else "•"
        out[p] = "" if lvl["fmt"] == "none" else label
    return out
