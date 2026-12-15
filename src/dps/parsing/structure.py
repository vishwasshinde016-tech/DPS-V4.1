"""Sentence ids (D57), document map (Part 6.4), duty ledger candidates (Part 8.2, 22.6)
and instant candidates (D37, D49). All deterministic."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, replace

from dps.rules import inverse
from dps.values.numbers import NumTag, tag_sentence

# ---------- sentences ----------
_ABBR_END = re.compile(r"\b(?:Rs|No|Nos|Cl|Sr|Mr|Ms|Dr|Ltd|Pvt|Co|i\.e|e\.g|viz|etc|Art|Sec|Sch|p\.a|approx)\.$")
_SPLIT_RAW = re.compile(r"(?<=[.;:])\s+(?=[\"(A-Z\d])")
_PER_CENT_END = re.compile(r"\bper\s?cent\.$", re.I)
_FIGURE = re.compile(r"\(\s*\d[\d,.]*\s*%\s*\)")


class _Splitter:
    """Split at sentence ends, but re-join pieces that end in a known abbreviation (Rs., Ltd., i.e.)."""

    @staticmethod
    def split(text: str) -> list[str]:
        parts: list[str] = []
        for piece in _SPLIT_RAW.split(text):
            if parts and _ABBR_END.search(parts[-1]):
                parts[-1] = parts[-1] + " " + piece
            else:
                parts.append(piece)
        return parts


_SPLIT = _Splitter()
# A line that starts with a number followed by a scale or unit word is a wrapped amount ("...exceeding INR" /
# "50 Crores in respect of ..."), never a clause number: splitting there cut AGR-007 5.3.2 into "INR" and "50".
_UNIT_WORD = r"crores?|lakhs?|lacs?|millions?|billions?|thousand|per\s?cent|percent|days?|months?|years?|weeks?"
_WRAPPED_AMOUNT = rf"(?!\d[\d,]*(?:\.\d+)?\s+(?i:{_UNIT_WORD})\b)"
_CLAUSE_START = re.compile(
    rf"\n(?=\s*(?:{_WRAPPED_AMOUNT}\d+(?:\.\d+)*\.?\s+[A-Z(]"
    # a dotted sub-clause number at a line start before lower-case text ("10.2 any of the Financial Covenants ...",
    # CP-1001): otherwise it was glued to the previous "...; or" and its clause was never seen
    rf"|{_WRAPPED_AMOUNT}(?!\d[\d,]*(?:\.\d+)?\s+(?:times|x)\b)\d{{1,3}}(?:\.\d{{1,3}})+\.?\s+[a-z]"
    r"|\([a-z]{1,3}\)\s|\([ivx]+\)\s|ARTICLE\s|SCHEDULE\s|ANNEXURE\s))"
)


@dataclass
class PageSpan:
    """One page a sentence is printed on: its text starts at `start` in the sentence text. bbox (left, bottom, right,
    top in PDF points) is None while the text lane reads page text without positions."""

    page: int
    bbox: tuple[float, float, float, float] | None = None
    start: int = 0


@dataclass
class Sentence:
    sid: str
    page: int  # the first page it is printed on; `spans` has every page (a sentence stitched over a page break)
    text: str
    clause_id: str = ""
    region: str = "BODY"
    nums: list[NumTag] = field(default_factory=list)
    form: bool = False  # inside a "FORM OF ..." schedule: template text, not an obligation (SIM-010)
    spans: list[PageSpan] = field(default_factory=list)

    @property
    def pages(self) -> list[int]:
        return [sp.page for sp in self.spans] or [self.page]

    def page_at(self, offset: int) -> int:
        """The page the character at `offset` of the text is printed on."""
        return next((sp.page for sp in reversed(self.spans) if sp.start <= offset), self.page)


def flag(name: str, default: bool = True) -> bool:
    """A V3 feature flag from the environment, read at call time: "0", "false", "no" or "off" turn it off."""
    v = os.environ.get(name)
    return default if v is None else v.strip().lower() not in ("0", "false", "no", "off", "")


# a blank to fill in: "[Borrower name]", "____", "[•]" / "[●]" (SIM-010: AED SCHEDULE 7 "ending [•] exceeds 1.9 to 1")
_PLACEHOLDER = re.compile(r"\[[A-Za-z ]{2,30}\]|\[\s*[•●·….]+\s*\]|_{4,}|to be inserted", re.I)
_FORM_OF = re.compile(r"\bFORM OF\b", re.I)


# V3 8.1 cross-page stitcher. A page's first sentence continues the last one of the page before when that one has no
# sentence end (or ends inside an open bracket or quote, or on "<=", ">=", ":") and the new one is no heading and starts
# like a continuation. Clause numbers are headings; a ratio or figure ("3.75:1.00", "4.25 to 1.00", "25%") is not.
_XPAGE_HEADING = re.compile(
    r"^\s*(?:Section\s|SECTION\s|Article\s|ARTICLE\s|\d+(?:\.\d+)+\.?\s+[A-Z(\"“]|\d+\.\s+[A-Z]|\([a-z0-9]+\)\s)"
)
_XPAGE_CONT = re.compile(
    r"^\s*(?:[a-z]|[;,)\]%$€£¥]|\d[\d,]*(?:\.\d+)?(?:\s*(?::|to)\s*\d|\s*%|\s+[a-z])"
    r"|(?:USD|US\$|EUR|GBP|AED|INR|Rs\.?)\s?\d|(?i:provided\b|excluding\b|measured as of\b))"
)
_XPAGE_OPEN_END = re.compile(r"(?:<=|>=|:)$")
_XPAGE_END = re.compile(r"[.?!;]$")


def _open_tail(text: str) -> bool:
    """The sentence runs on: no sentence end, or it ends inside an open bracket or quote, or on "<=", ">=", ":"."""
    t = text.rstrip()
    if t.count("(") > t.count(")") or t.count("“") > t.count("”") or t.count('"') % 2:
        return True
    return bool(_XPAGE_OPEN_END.search(t)) or not _XPAGE_END.search(t)


def continues(prev: str, first: str) -> bool:
    """`first` (a page's first body sentence) continues `prev` (the last one of the page before)."""
    return (
        _open_tail(prev)
        and not _XPAGE_HEADING.match(first)
        and bool(_XPAGE_CONT.match(first))
        and len(first.split()) >= 2  # a lone figure left over is a page number, not a continuation
    )


def split_sentences(pages, stitch: bool | None = None) -> list[Sentence]:
    """Sentences of the DIGITAL pages, in reading order. With `stitch` (default: flag DPS_XPAGE_STITCH) a sentence cut
    by a page break is joined again and keeps one PageSpan per page; off, sentences never cross a page."""
    stitch = flag("DPS_XPAGE_STITCH") if stitch is None else stitch
    out: list[Sentence] = []
    counter = [0]
    tail_open = False  # out[-1] ends the last page that had text, with only text-free DIGITAL pages after it
    for p in pages:
        if p.kind != "DIGITAL":
            tail_open = False  # never across a scanned page: its text is not read here
            continue
        native = any(str(n).startswith("UNIT:") for n in getattr(p, "notes", None) or ())
        chunks = _CLAUSE_START.split(p.text)
        k = 0
        for chunk in chunks:
            flat = re.sub(r"\s+", " ", chunk).strip()
            if not flat:
                continue
            for piece in _SPLIT.split(flat):
                piece = piece.strip()
                if len(piece) < 2:
                    continue
                k += 1
                sid = f"P{p.number:03d}-S{k:03d}"
                nums = tag_sentence(sid, piece, counter)
                prev = out[-1] if out and out[-1].pages[-1] == p.number else None
                joined = prev and _PER_CENT_END.search(prev.text) and _FIGURE.match(piece)
                if not joined and k == 1 and stitch and tail_open and not native and continues(out[-1].text, piece):
                    prev = joined = out[-1]
                    prev.spans.append(PageSpan(p.number, start=len(prev.text) + 1))
                if joined:
                    # SIM-010: "one hundred per cent. (100%) of the share capital" is one sentence (AED 8.2.2(b)(i) was
                    # cut at "per cent."); V3 8.1: a sentence cut by a page break is one sentence. The joined piece
                    # still uses up its id and its tags keep theirs, so every other sentence and tag id is unchanged.
                    shift = len(prev.text) + 1
                    for n in nums:
                        n.start, n.end, n.sentence_id = n.start + shift, n.end + shift, prev.sid
                    prev.text = prev.text + " " + piece
                    prev.nums = prev.nums + nums
                    continue
                s = Sentence(sid, p.number, piece, spans=[PageSpan(p.number)])
                s.nums = nums
                out.append(s)
        if k:
            tail_open = True
    return out


# ---------- V3 8.1 running headers and footers ----------
EDGE_BAND = 0.08  # top and bottom share of the page height that running headers and footers sit in
_PAGE_NO = re.compile(r"^(?:[-–—]\s*)?(?:page\s+)?(?:#|(?-i:[ivxlc]{1,6}))(?:\s+of\s+#)?(?:\s*[-–—])?$", re.I)
_CONFIDENTIAL = re.compile(r"^(?:strictly\s+|highly\s+)?(?:private\s+(?:and|&)\s+)?confidential\b.{0,60}$", re.I)


def _norm_line(line: str) -> str:
    return re.sub(r"\d+", "#", " ".join(line.split()))


def edge_lines(pdf: str) -> dict[int, dict[str, list[str]]]:
    """Per page number, the text lines printed in the top and bottom EDGE_BAND of a PDF page: {"top": [...],
    "bottom": [...]}. Empty for a DOCX, XLSX or CSV: their units carry no positions, so nothing is stripped there."""
    if str(pdf).lower().endswith((".docx", ".xlsx", ".csv")):
        return {}
    import pypdfium2 as pdfium

    from dps.parsing.pdf_lock import PDFIUM_LOCK

    out: dict[int, dict[str, list[str]]] = {}
    with PDFIUM_LOCK:
        doc = pdfium.PdfDocument(pdf)
        try:
            for i in range(len(doc)):
                page = doc[i]
                tp = page.get_textpage()
                w, h = page.get_width(), page.get_height()
                bands = {"top": (h * (1 - EDGE_BAND), h), "bottom": (0.0, h * EDGE_BAND)}
                out[i + 1] = {
                    k: [x.strip() for x in re.split(r"[\r\n]+", tp.get_text_bounded(0, b, w, t)) if x.strip()]
                    for k, (b, t) in bands.items()
                }
                tp.close()
                page.close()
        finally:
            doc.close()
    return out


def header_footer(edges: dict[int, dict[str, list[str]]], pages) -> dict[int, dict[str, list[str]]]:
    """The lines that are running headers or footers (role HEADER_FOOTER), per page and band ("top"/"bottom"):

    - an edge line found, digits read as "#", in the same band on >= max(3, 0.25 * page count) pages;
    - an edge line that is a standalone page number ("12", "- 3 -", "Page 4 of 9", "iv") or a confidentiality header;
    - a page whose first or last text line is a bare page number in sequence with another page's within 3 pages: a
      document printed from HTML puts the number right under the last body line, above the edge band (NV5 p61 "44"
      at 13% of the page height, which cut "after giving effect thereto and 44 to any concurrent prepayments")."""
    seen: dict[tuple[str, str], int] = {}
    for bands in edges.values():
        for band, lines in bands.items():
            for key in {_norm_line(x) for x in lines}:
                seen[(band, key)] = seen.get((band, key), 0) + 1
    need = max(3, 0.25 * len(pages))
    out: dict[int, dict[str, list[str]]] = {}
    for n, bands in edges.items():
        for band, lines in bands.items():
            hits = [
                x
                for x in lines
                if seen[(band, _norm_line(x))] >= need or _PAGE_NO.match(_norm_line(x)) or _CONFIDENTIAL.match(x)
            ]
            if hits:
                out.setdefault(n, {})[band] = hits
    # A running header printed below the edge band (a letterhead sits lower; CP-1001 "Master (Term) Base Rate Facility
    # Letter Standard Terms" at ~10% of the height) is still the first text line of most pages: without this it was
    # glued to the first sentence of each page and hid clause headings such as "9.8".
    firsts: dict[str, list[tuple[int, str]]] = {}
    for p in pages:
        lines = [x.strip() for x in p.text.splitlines() if x.strip()] if p.kind == "DIGITAL" else []
        if lines and 10 <= len(lines[0]) <= 120 and not re.fullmatch(r"\d{1,4}", lines[0]):
            firsts.setdefault(_norm_line(lines[0]), []).append((p.number, lines[0]))
    for hits in firsts.values():
        if len(hits) >= need:
            for pg, x in hits:
                have = out.setdefault(pg, {}).setdefault("top", [])
                if x not in have:
                    have.append(x)
    numbers: list[tuple[int, str, str]] = []  # (page, band, line)
    for p in pages:
        lines = [x.strip() for x in p.text.splitlines() if x.strip()] if p.kind == "DIGITAL" else []
        for band, x in (("bottom", lines[-1]), ("top", lines[0])) if lines else ():
            if (
                re.fullmatch(r"\d{1,4}", x)
                and int(x) <= p.number + 2
                and (p.number, x) not in {(a, c) for a, _, c in numbers}
            ):
                numbers.append((p.number, band, x))
    for pg, band, x in numbers:
        if any(0 < abs(q - pg) <= 3 and abs((int(y) - int(x)) - (q - pg)) <= 1 for q, _, y in numbers):
            have = out.setdefault(pg, {}).setdefault(band, [])
            if x not in have:
                have.append(x)
    return out


def strip_header_footer(pages, hf: dict[int, dict[str, list[str]]]):
    """(copies of the pages with their running header and footer lines taken out of the reading flow, the lines taken
    out per page). A line goes only where it is a whole line of the page text: a top line from the page's start, a
    bottom line from its end. The original pages are not changed; the lines stay in the source for evidence."""
    out, removed = [], {}
    for p in pages:
        bands = hf.get(p.number)
        if not bands or p.kind != "DIGITAL":
            out.append(p)
            continue
        lines = p.text.splitlines()
        gone: list[str] = []
        for band, wanted in bands.items():
            order = range(len(lines)) if band == "top" else range(len(lines) - 1, -1, -1)
            for x in wanted:
                key = " ".join(x.split())
                i = next((i for i in order if lines[i] is not None and " ".join(lines[i].split()) == key), None)
                if i is not None:
                    gone.append(lines[i].strip())
                    lines[i] = None
        if gone:
            removed[p.number] = gone
            out.append(replace(p, text="\n".join(x for x in lines if x is not None), notes=list(p.notes)))
        else:
            out.append(p)
    return out, removed


def body_pages(pdf: str, pages):
    """The pages as the sentence splitter reads them: with flag DPS_XPAGE_STITCH (default on) running headers and
    footers are taken out (PDF only); off, the pages unchanged. Returns (pages, {page: lines taken out})."""
    if not flag("DPS_XPAGE_STITCH"):
        return pages, {}
    edges = edge_lines(pdf)
    return strip_header_footer(pages, header_footer(edges, pages)) if edges else (pages, {})


# ---------- document map ----------
_ARTICLE = re.compile(r"^(?:ARTICLE|Article)\s+([0-9IVXL]+)\b", re.M)
_MONTHS = r"(?:January|February|March|April|May|June|July|August|September|October|November|December)\b"
# 1-3 digits: "20433 United States" is an address; a day before a month ("13 January 2020", a date wrapped to the start
# of a line in HKEX 2023 p5) is a date, not clause 13; a wrapped reference "Schedule\n1 (The Original Lenders)" without
# dot before "(" must not downgrade an active sub-clause back to bare "1".
_HEAD = re.compile(rf"^(?:(\d{{1,3}}(?:\.\d+)+)\.?|(\d{{1,3}})\.)\s+(?!{_MONTHS})(?=[A-Z(])")
# the splitter leaves a clause number alone when the text starts on the next line ("3.01." then "The Borrower ...")
_NUM_ONLY = re.compile(r"^(\d+\.\d+(?:\.\d+){0,2})\.?$")
_SEC_ROMAN = re.compile(r"(?:^|\s)Section\s+([IVX]+)\.?$")
_PART = re.compile(r"^Part\s+(\d+)\s*[:.]")
_LETTER = re.compile(r"(?:^|\s)([A-H])\.$")
_SCHED = re.compile(r"^(SCHEDULE|ANNEXURE|Annexure|Schedule|APPENDIX)\s+([A-Z0-9IVX\-]+)")
_DEF = re.compile(
    r"[\"“]([A-Z][A-Za-z0-9 \-/&()']{1,60})[\"”]\s+(?:means?|shall mean|shall have the meaning|has the meaning)\b"
)
_XREF = re.compile(
    r"\b([Cc]lause|[Ss]ection|[Aa]rticle|[Ss]chedule|[Aa]nnexure|CLAUSE|SECTION|ARTICLE|SCHEDULE|ANNEXURE)\s+"
    r"(\d+(?:\.\d+)*(?:\([a-z]+\))?|[IVXL]+\b|[A-H]\b)"
)
_STATUTE = re.compile(r"^\s*(?:\([a-z0-9]+\)\s*)?of the [A-Z][A-Za-z ,]*Act")
_EXEC = re.compile(r"\bIN WITNESS WHEREOF\b|\bSIGNED AND DELIVERED\b|\bWitness(?:es)?\b\s*:", re.I)


@dataclass
class DocMap:
    clauses: dict[str, dict] = field(default_factory=dict)
    definitions: dict[str, list[str]] = field(default_factory=dict)
    xrefs: list[tuple[str, str, str]] = field(default_factory=list)  # (sid, kind, target)
    broken_xrefs: list[tuple[str, str]] = field(default_factory=list)


_BARE_NUM = re.compile(r"^(\d{1,3})\.?$")
_CAPS_TITLE = re.compile(r"^[A-Z][A-Z&,'\-]+(?:\s+[A-Z][A-Z&,'\-]+)+\b")


def _next_article(t: str, clause: str, nxt: list[Sentence]):
    """A bare article number split off its title ("24." then "EVENTS OF DEFAULT Each of ...", AED p84) opens that
    article, but only when it is the next article after the current clause and the next sentence starts with an
    all-caps title: a numbered list ("1.", "2.") never does both. Without this the title and its lead-in sentence
    stayed in the previous clause (23.5.3) and every Event of Default citing it was filed there (V3 AED score)."""
    m = _BARE_NUM.match(t)
    top = clause.split(".")[0]
    if not (m and nxt and top.isdigit() and int(m.group(1)) == int(top) + 1 and _CAPS_TITLE.match(nxt[0].text)):
        return None
    return m


_LOWER_SUB = re.compile(
    rf"^(\d{{1,3}}(?:\.\d{{1,3}})+)\.?\s+(?!(?i:{_UNIT_WORD}|times|x)\b)(?=[a-z])"
)
_BARE_TITLE = re.compile(r"^(\d{1,3})\s+(?=[A-Z][A-Z&,'\-]+\b(?!\.))")


def _seq_head(t: str, clause: str):
    """A heading _HEAD misses, accepted only in numbering order after the current clause:

    - a sub-clause whose text starts in lower case ("9.1 you shall use the Loan ..."): the same article, numbered
      after the current clause (at most 3 ahead), or the first sub-clause of the next article ("9.1" after "8.3");
    - a top-level number without a dot followed by an all-caps title ("9 UNDERTAKINGS You undertake ..."): the next
      article only.

    UK standard-terms letters (CP-1001) write every undertaking this way; before, clauses 9 to 15 were filed under 8.3
    (Representations) and the payload dropped them as representations. The order check keeps amounts and
    back-references ("2.5 times ...", "12 months ...", "7 DAYS notice") in the clause they belong to."""
    cur = clause.split(".")
    if not all(x.isdigit() for x in cur):
        return None
    cur_n = [int(x) for x in cur]
    m = _LOWER_SUB.match(t)
    if m:
        cand = [int(x) for x in m.group(1).split(".")]
        if cand[0] == cur_n[0]:
            ahead = cand[1] - (cur_n[1] if len(cur_n) > 1 else 0)
            return m if cand > cur_n and ahead <= 3 else None
        return m if cand[0] == cur_n[0] + 1 and all(x == 1 for x in cand[1:]) else None
    m = _BARE_TITLE.match(t)
    if m and int(m.group(1)) == cur_n[0] + 1:
        return m
    return None


def build_map(sentences: list[Sentence]) -> DocMap:
    dm = DocMap()
    clause, region = "PREAMBLE", "PREAMBLE"
    sched, path = None, []  # inside a schedule: Section I / A / 1  ->  "SCHEDULE 2/I.A.1"
    form = False
    for i, s in enumerate(sentences):
        t = s.text
        m_s = _SCHED.match(t)
        m_a = _ARTICLE.match(t)
        m_h_raw = (
            _HEAD.match(t)
            or _NUM_ONLY.match(t)
            or _next_article(t, clause, sentences[i + 1 : i + 2])
            or _seq_head(t, clause)
        )
        m_h = (
            (m_h_raw.group(1) or m_h_raw.group(2))
            if (m_h_raw and m_h_raw.lastindex and m_h_raw.lastindex >= 2)
            else (m_h_raw.group(1) if m_h_raw else None)
        )
        # Never treat DD.MM.YYYY calendar dates ("08.10.2020.") as a clause number
        if m_h and re.fullmatch(r"(?:0?[1-9]|[12]\d|3[01])\.(?:0?[1-9]|1[0-2])\.(?:19|20)\d{2}", m_h):
            m_h = None
        if m_s:
            clause = sched = f"{m_s.group(1).upper()} {m_s.group(2)}"
            path = []
            region = "SCHEDULE"
            form = bool(_FORM_OF.search(t[:120]))  # "SCHEDULE 7 FORM OF COMPLIANCE CERTIFICATE"
            m_sec = _SEC_ROMAN.search(t)  # "SCHEDULE 2 Project Execution Section I."
            if m_sec:
                path = [m_sec.group(1)]
                clause = f"{sched}/{'.'.join(path)}"
        elif m_a:
            clause = f"ARTICLE {m_a.group(1)}"
            region, sched, form = "BODY", None, False
        elif sched and (m_sec := _SEC_ROMAN.search(t)) and len(t) < 80:
            path = [m_sec.group(1)]
            clause = f"{sched}/{path[0]}"
        elif sched and (m_p := _PART.match(t)):
            path = [m_p.group(1)]
            clause = f"{sched}/{path[0]}"
        elif sched and path and (m_l := _LETTER.search(t)) and len(t) < 80:
            path = path[:1] + [m_l.group(1)]
            clause = f"{sched}/{'.'.join(path)}"
        elif sched and path and (m_n := re.match(r"^(\d+)\.$", t)):
            path = path[:2] + [m_n.group(1)]
            clause = f"{sched}/{'.'.join(path)}"
        elif m_h and (region != "SCHEDULE" or "." in m_h):
            clause = m_h
            if region == "PREAMBLE":
                region = "BODY"
        # Execution is marked per sentence, never carried forward: a "Witness:" line inside a form or
        # an annexure must not hide the operative text that follows it (round-21 recall bug).
        s.clause_id = clause
        s.region = "EXECUTION" if _EXEC.search(t) else region
        s.form = form and region == "SCHEDULE"
        c = dm.clauses.setdefault(clause, {"region": region, "sentences": [], "pages": set()})
        c["sentences"].append(s.sid)
        c["pages"].update(s.pages)
        for d in _DEF.findall(t):
            dm.definitions.setdefault(d.strip(), []).append(s.sid)
        for m in _XREF.finditer(t):
            if _STATUTE.match(t[m.end() :]):
                continue  # "Section 179 of the Companies Act" is a statute, not this document
            dm.xrefs.append((s.sid, m.group(1).title(), m.group(2)))
    known = set(dm.clauses)
    for sid, kind, target in dm.xrefs:
        if kind in ("Clause", "Section") and target not in known and not any(k.startswith(target + ".") for k in known):
            dm.broken_xrefs.append((sid, f"{kind} {target}"))
    return dm


# ---------- duty ledger candidates (G4) ----------
_DUTY = re.compile(
    r"\b(shall|must|undertakes?|agrees? to|covenants?|shall not|may not|without the prior (?:written )?consent|"
    r"at all times|not less than|not exceeding|shall not exceed|at least|within \d+|on or before|is to be|are to be)\b",
    re.I,
)
_OBLIGOR = re.compile(
    r"\b(Borrower|Company|Obligor|Guarantor|Issuer|Promoters?|it|Security Provider"
    r"|Loan Part(?:y|ies)|Credit Part(?:y|ies))\b"
)
_SHALL = re.compile(r"\bshall\b", re.I)
_COLON_END = re.compile(r":\s*(?:\(?[a-z0-9]{1,4}[.)])?\s*$")
_NON_OPERATIVE = re.compile(
    r"\b(represents and warrants|hereby represents|it is hereby agreed that the Lender|the Lender shall be entitled|"
    r"shall have delivered|condition precedent)\b",
    re.I,
)


_LEAD_IN = re.compile(
    r"\b(Borrower|Company|Obligor|Guarantor|Issuer|Loan Part(?:y|ies))\b[^.;]{0,80}"
    r"\b(shall|undertakes|covenants|agrees)\b"
    r"|each of the following[^.;]{0,80}(Event of Default|shall (?:constitute|be))"
    r"|\bEvents? of Default\b[^.;]{0,40}:\s*$"
    r"|the following (?:events|matters|actions)[^.;]{0,80}(?:prior (?:written )?consent|Event of Default)",
    re.I,
)
# Second nets (round-22 recall work): sentences that are obligations without naming the obligor.
_PASSIVE_DUTY = re.compile(
    r"\bshall (?:not )?(?:be (?:maintained|delivered|furnished|submitted|provided|kept|"
    r"created|perfected|registered|insured|paid)|fall below|exceed|be less than|be more than)\b"
    r"|\b(?:is|are) to be (?:maintained|delivered|furnished|submitted|provided|paid)\b",
    re.I,
)
_CONSENT = re.compile(
    r"without (?:the )?(?:prior )?(?:written )?(?:consent|approval) of the (?:Lender|Lenders|Agent|"
    r"Trustee|Debenture Trustee|Bank|Majority Lenders)",
    re.I,
)
_EOD = re.compile(r"\b(?:shall )?constitutes? an Event of Default\b|\bis an Event of Default\b", re.I)
_PROCURE = re.compile(r"\b(?:shall|will) (?:procure|ensure|cause)\b", re.I)
_HEADING_ONLY = re.compile(r"^[\d.()a-z ]*[A-Z][A-Za-z ,&/\-]{0,60}:$")
_LIST_MARK = re.compile(r"^(?:\d+\.?|\([a-z0-9ivx]+\))$")


def _article_number(cid: str) -> str | None:
    """'ARTICLE VII' -> '7' (the numbered clauses of an article are 7.01, 7.02, ...)."""
    m = re.match(r"ARTICLE\s+([IVXL]+)\b", cid or "", re.I)
    if not m:
        return None
    n = next((k for k, v in inverse._ROMAN.items() if v == m.group(1).upper()), None)
    return str(n) if n else None


_MEANS = re.compile(
    r"^\W{0,6}(?:[\"“][^\"”]{2,90}[\"”]\s+(?:means|shall mean|has the meaning|includes)\b"
    # an unquoted (bold) defined term, HKEX 2023 "Acceleration Event means ...": only the "means" verbs count
    r"|[A-Z][\w'\-/&]*(?:\s+[A-Za-z][\w'\-/&]*){0,7}\s+(?:means|shall mean|has the meaning)\b)"
)


# Stage 3: bracketed optional text per 1,000 words. Published templates 5.27-11.39 (DTF Victoria, NatWest x2); executed
# agreements 0.00-0.54 (AED, NV5, HKEX, Tata Power, Nuvama, Hayleys, CDB, World Bank x2)
_BRACKET = re.compile(r"\[[^\[\]\n]{3,200}\]")
TEMPLATE_MIN = 3.0


def template_density(pages) -> float:
    text = "\n".join(p.text for p in pages)
    return 1000 * len(_BRACKET.findall(text)) / max(len(text.split()), 1)


DEFINITION_LIST_MIN = 10  # a clause with this many '"X" means' lines is a definitions list (AED 23.1: 29)


def definitions_article(sentences: list[Sentence]) -> str | None:
    """The top-level clause that holds most '"X" means ...' sentences: the agreement's definitions article (AED "1",
    NV5 "1" for 1.01, FAB "2"), found from the document, not from a clause number."""
    tops = [s.clause_id.split(".")[0] for s in sentences if s.clause_id and _MEANS.search(s.text)]
    return max(set(tops), key=tops.count) if tops else None


def definition_clauses(sentences: list[Sentence]) -> set[str]:
    """The definitions article plus every clause that is itself a definitions list (AED 23.1 "Financial definitions").
    A clause with a few local definitions "for the purposes of this Clause" (AED 8.2.2, 8.3.3) is not one: its
    definitions set the trigger of the duty next to them."""
    found = [s.clause_id for s in sentences if s.clause_id and _MEANS.search(s.text)]
    lists = {c for c in set(found) if found.count(c) >= DEFINITION_LIST_MIN}
    art = definitions_article(sentences)
    return lists | ({art} if art else set())


_SUB_OPEN = re.compile(r"^\(([a-z])\)\s|^([a-z])\.\s")  # "(b) Minimum Consolidated ..." / "e. other Dispositions ..."
# "7.11 Financial Covenants. a." / "... installment of the Term Loans ... b.": the text layer leaves the next item's
# list label at the end of the sentence before it, so the letter starts with the NEXT sentence
_SUB_TAIL = re.compile(r"(?:^|\s)([a-z])\.$")


def sub_clause(clause_sentences: list[Sentence], sids: list[str]) -> tuple[str | None, str | None]:
    """The lettered sub-clause of a numbered clause that holds every cited sentence, read from the sub-clause labels
    in the source, and the id of the sentence carrying that label (NV5 7.11: "7.11 Financial Covenants. a." ... "(b)
    Minimum Consolidated Fixed Charge Coverage Ratio."). A label opening a sentence starts the sub-clause there; a
    label closing one starts it at the next sentence. The letters must run a, b, c ... in order; a bare (i), (v) or (x)
    out of turn is a nested roman item and keeps the current letter. None when the cited sentences sit before the
    first label or in two sub-clauses, or when the letters break order: the parent clause stays, for review."""
    want, hits = set(sids), {}
    state = {"cur": None, "expect": "a", "n": 0}  # n: sentences since the current sub-clause started
    labels = set()  # every label in the clause: (i) after (h) is a letter only if (j) follows (NV5 6.02's proviso (i))
    for s in clause_sentences:
        for m in (_SUB_OPEN.match(s.text), _SUB_TAIL.search(s.text)):
            if m:
                labels.add(next(g for g in m.groups() if g))

    def label(letter: str, sid: str) -> bool:
        if letter in "ivx" and chr(ord(letter) + 1) not in labels:
            return True  # a nested roman item, not the next letter
        if letter == state["expect"]:
            state["cur"], state["expect"], state["n"] = (letter, sid), chr(ord(letter) + 1), 0
            return True
        return letter in "ivx"  # a nested roman item; any other letter out of turn: not one list

    for s in clause_sentences:
        m_open = _SUB_OPEN.match(s.text)
        m_tail = None if m_open else _SUB_TAIL.search(s.text)
        if m_open and not label(m_open.group(1) or m_open.group(2), s.sid):
            return None, None
        if s.sid in want:
            hits[s.sid] = (state["cur"], state["n"])
        state["n"] += 1
        if m_tail and not label(m_tail.group(1), s.sid):
            return None, None
    found = {h for h, _ in hits.values()}
    if len(hits) != len(want) or len(found) != 1 or None in found:
        return None, None
    (sub,) = found
    # the last sub-clause has no next label to end it: an unlabelled paragraph after it (NV5 6.02's "Documents
    # required to be delivered ...") reads the same as more of its text. Only its label sentence and the one after it
    # are trusted (7.11(b): the heading and "Permit ... less than 1.20 to 1.00"); later text keeps the parent
    if sub == state["cur"] and any(n > 1 for _, n in hits.values()):
        return None, None
    return sub


def refine_clause(clause: str | None, sids: list[str], by_clause: dict[str, list[Sentence]]) -> tuple[str | None, str]:
    """Batch 4c: a numbered clause ("7.11") narrowed to the lettered sub-clause its cited sentences sit under, from the
    source's own headings (NV5 7.11(a) leverage, 7.11(b) fixed charge), with the reason naming the heading sentence.
    Evidence that supports only the parent leaves the parent, for review: never a guess from the metric name."""
    if not clause or not sids or not re.fullmatch(r"\d+(?:\.\d+)+", clause):
        return clause, ""
    sub, heading = sub_clause(by_clause.get(clause, []), sids)
    if not sub:
        return clause, ""
    return f"{clause}({sub})", f"CLAUSE_FROM_SUB_HEADING:{clause}->{clause}({sub}):{heading}"


def has_reference(ref: str, by_clause: dict[str, list[Sentence]]) -> bool:
    """A cross-reference ("Section 7.11(a)") resolves in this document: its numbered clause has sentences and, for a
    lettered sub-clause, that clause carries the letter's label ("7.11 Financial Covenants. a.")."""
    m = re.search(r"(\d+(?:\.\d+)*)((?:\([a-z0-9]+\))*)", ref or "")
    if not m or not by_clause.get(m.group(1)):
        return False
    letters = re.findall(r"\(([a-z])\)", m.group(2))
    if not letters:
        return True
    found = set()
    for s in by_clause[m.group(1)]:
        for x in (_SUB_OPEN.match(s.text), _SUB_TAIL.search(s.text)):
            if x:
                found.add(next(g for g in x.groups() if g))
    return letters[0] in found


def in_article(clause_id: str | None, article: str | set[str] | None) -> bool:
    arts = {article} if isinstance(article, str) else set(article or ())
    return bool(clause_id and any(clause_id == a or clause_id.startswith(a + ".") for a in arts))


def ledger_candidates(sentences: list[Sentence]) -> list[dict]:
    """Duty-sentence candidates (G4).

    A sentence qualifies on its own (duty wording + obligor), or because it sits inside the scope of a
    lead-in such as "The Borrower shall not, without the prior written consent of the Lender:" — list
    items under a lead-in ("Incur any Indebtedness…", "Create any Encumbrance…") carry the duty of the
    lead-in (round-21 phase-1 fix: Article 8 of AGR-007 was missed without this).
    """
    out = []
    scope: str | None = None  # clause prefix the current lead-in governs, e.g. "8.2"
    scope_sid: str | None = None  # the lead-in sentence itself, given to the second pass as context
    for s in sentences:
        if s.region in ("EXECUTION", "PREAMBLE"):
            continue
        cid = s.clause_id
        if scope and not (cid == scope or cid.startswith(scope + ".")):
            scope = None
        # an article heading that prohibits ("no Loan Party shall, nor shall it permit any Subsidiary to, directly or
        # indirectly:") governs every numbered clause of that article: ARTICLE VII -> 7.01 ... 7.11 (NV5, run 5
        # missed 7.11 and no check noticed: the items start "Permit ...", their duty is in the heading)
        article = _article_number(cid)
        # ends in ":" (or ":" then the first list marker the splitter attached: "... (each, an Event of Default): a.")
        colon_lead = bool(_COLON_END.search(s.text)) and bool(
            _SHALL.search(s.text) or inverse._PROHIBITION.search(s.text)
        )
        # Action 1: an affirmative article heading ("such Loan Party shall, and shall cause each of its Subsidiaries
        # to:", NV5 Article VI) governs its clauses like the Article VII prohibition; inside a clause, a "shall ...:"
        # lead-in governs its list items ("shall be the lower of: ... (A) ... USD5,000,000;", AED 7.2.3(b))
        prohibits = bool(article and colon_lead)
        if (_LEAD_IN.search(s.text) or prohibits or colon_lead) and (scope is None or article):
            # Only open a scope when none is active: a "Borrower shall …" sentence inside 8.1.2 must not
            # narrow the 8.1 lead-in, or 8.1.3's list items lose their duty (tuning bug, 2026-12-01).
            scope, scope_sid = article or cid, s.sid
        elif scope and colon_lead:  # a nearer lead-in inside the scope ("shall be the lower of:") is the better context
            scope_sid = s.sid
        own = bool(_DUTY.search(s.text) and _OBLIGOR.search(s.text))
        metric_op = bool(any(rx.search(s.text) for _, rx in _METRICS) and any(rx.search(s.text) for rx, _ in _OPERATOR))
        other = (
            metric_op
            or _PASSIVE_DUTY.search(s.text)
            or _CONSENT.search(s.text)
            or _EOD.search(s.text)
            or _PROCURE.search(s.text)
            or inverse._EXEMPT.search(s.text)  # "No Event of Default ... if ... is less than AED7,500,000" (AED 24.5.5)
        )
        inherited = (
            scope is not None
            and not own
            and len(s.text.split()) >= 4
            and not _HEADING_ONLY.match(s.text)
            and not _LIST_MARK.match(s.text)
        )
        if own or other or inherited:
            reason = "LIKELY_EXCLUDED" if _NON_OPERATIVE.search(s.text) else None
            basis = "OWN" if own else ("NET" if other else f"LEAD_IN:{scope}")
            lead = scope_sid if inherited and not (own or other) else None
            out.append({"sid": s.sid, "clause": cid, "page": s.page, "hint": reason, "basis": basis, "lead_sid": lead})
    return out


# ---------- instant candidates (D37, D49) ----------
_OPERATOR = [
    (
        re.compile(
            r"not\s+(?:to\s+|be\s+)?exceed(?:ing)?|shall\s+not\s+exceed|not\s+(?:be\s+)?(?:more|greater)\s+than|"
            r"no\s+(?:more|greater)\s+than|maximum\s+of|up\s+to|≤|<=",
            re.I,
        ),
        "<=",
    ),
    (
        re.compile(
            r"not\s+(?:be\s+)?(?:less|lower)\s+than|at\s+least|minimum\s+of|no\s+(?:less|lower)\s+than|≥|>=",
            re.I,
        ),
        ">=",
    ),
]
_METRICS = [
    ("DEBT_TO_EQUITY", re.compile(r"debt[\s\-]*(?:to|/)[\s\-]*equity|\bD/?E\b|gearing", re.I)),
    ("DSCR", re.compile(r"debt service coverage|\bDSCR\b", re.I)),
    ("INTEREST_COVER", re.compile(r"interest (?:service )?coverage|\bICR\b", re.I)),
    ("NET_LEVERAGE", re.compile(r"(?:total |net )?debt\s*(?:to|/)\s*EBITDA|leverage ratio", re.I)),
    ("CURRENT_RATIO", re.compile(r"current ratio", re.I)),
    ("TANGIBLE_NET_WORTH", re.compile(r"(?:tangible )?net worth", re.I)),
    ("SECURITY_COVER", re.compile(r"security cover|asset cover|collateral cover", re.I)),
]


_ROW_OP = re.compile(r"not (?:more|less) than|not exceeding|at least|minimum of|maximum of|≤|≥|<=|>=", re.I)


def table_rows(sentences: list[Sentence]) -> list[dict]:
    """Covenant tables flattened into one line by the text layer (for example AGR-007 Schedule V:
    "Debt Service Coverage Ratio Not less than 1.5:1 [Ratio] … Total Debt to EBITDA Not more than 3.5:1 …").

    The line is cut at each metric name; a row whose metric, operator phrase and value are all found
    becomes a deterministic FINANCIAL candidate. No model is involved.
    """
    rows = []
    for s in sentences:
        hits = sorted((m.start(), name) for name, rx in _METRICS for m in rx.finditer(s.text))
        hits = [h for i, h in enumerate(hits) if i == 0 or h[0] - hits[i - 1][0] > 3]
        if len(hits) < 2 or not _ROW_OP.search(s.text):
            continue
        for i, (start, metric) in enumerate(hits):
            end = hits[i + 1][0] if i + 1 < len(hits) else len(s.text)
            seg = s.text[start:end]
            mop = _ROW_OP.search(seg)
            if not mop:
                continue
            phrase = mop.group(0).lower()
            op = "<=" if any(w in phrase for w in ("more", "exceeding", "maximum", "≤", "<=")) else ">="
            vals = [
                n
                for n in s.nums
                if start <= n.start < end and n.kind in ("RATIO", "TIMES", "AMOUNT", "PERCENT", "WORDS")
            ]
            if not vals:
                continue
            rows.append(
                {
                    "sid": s.sid,
                    "clause": s.clause_id,
                    "page": s.page,
                    "metric": metric,
                    "operator": op,
                    "value_tag": vals[0].tag,
                    "value": str(vals[0].value),
                    "unit": vals[0].unit,
                    "row_text": seg.strip(),
                }
            )
    return rows


# a bare number that counts a period, or occurrences ("up to three times", SIM-010)
_PERIOD_AFTER = re.compile(r"\)?\s*(?:(?:business\s+|calendar\s+)?(?:days?|months?|years?)|times|occasions?)\b", re.I)


def _governed_numbers(s: Sentence) -> list[tuple[NumTag, str]]:
    """(tag, operator) for each threshold-like number in the sentence that a comparison governs: amounts, ratios,
    percentages, and bare numbers that count a period ("(5) Business Days"). Dates, times and formula terms are not."""
    from dps.rules import governs

    out = []
    for n in s.nums:
        period = n.kind == "NUMBER" and _PERIOD_AFTER.match(s.text[n.end : n.end + 30])
        if n.kind not in ("RATIO", "TIMES", "AMOUNT", "PERCENT", "WORDS") and not period:
            continue
        if governs.part_of_date_or_time(s.text, n.start, n.end):
            continue
        g = governs.governing(s.text, n.start, n.end)
        if g["op"] and not g["formula"] and not g["offset"]:
            out.append((n, g["op"]))
    return out


_FIN_COV_SEC = re.compile(r"\bfinancial\s+(?:covenants?|ratios?|undertakings?)\b", re.I)


def instant_candidates(sentences: list[Sentence]) -> list[dict]:
    from dps.rules import governs

    out = []
    in_fin_sec = False
    last_cid = ""
    for s in sentences:
        if s.region in ("EXECUTION",) or _PLACEHOLDER.search(s.text):
            continue
        cid = s.clause_id or ""
        if cid != last_cid:
            last_cid = cid
            t0 = (s.text or "").splitlines()[0][:100]
            if cid and (_article_number(cid) == cid or re.fullmatch(r"\d+(?:\.\d+)?", cid)):
                if _FIN_COV_SEC.search(t0):
                    in_fin_sec = True
                elif len(t0.split()) <= 10 and re.search(
                    r"\b(?:representations?|events?\s+of\s+default|miscellaneous|definitions?|notices?|conditions?)\b",
                    t0,
                    re.I,
                ):
                    in_fin_sec = False
        sec_fin = in_fin_sec or bool(_FIN_COV_SEC.search(s.text[:100]))
        op = next((sym for rx, sym in _OPERATOR if rx.search(s.text)), None)
        permit = inverse._PERMIT.search(s.text)
        if not op and permit:  # "Permit the ... Ratio ... to be less than 1.20 to 1.00": the prohibited state
            op = ">=" if permit["dir"].lower() == "less than" else "<="
        if not op and inverse._EXEMPT.search(s.text):  # an Event of Default only at or above the exempt amount
            op = ">="
        vals = [n for n in s.nums if n.kind in ("RATIO", "TIMES", "AMOUNT", "PERCENT", "WORDS")]
        if sec_fin and op and not vals:
            vals = [
                n
                for n in s.nums
                if n.kind == "NUMBER"
                and n.value is not None
                and not governs.part_of_date_or_time(s.text, n.start, n.end)
                and not re.fullmatch(r"\d+(?:\.\d+){2,}", n.raw)
            ]
        if not op or not vals:
            # Action 1: a number its own wording governs with a comparison ("within five (5) Business Days", "in
            # excess of $1,000,000", "not less than ten (10) days prior"), as the gate reads it (governs.py)
            governed = _governed_numbers(s)
            if not governed:
                continue
            op, vals = governed[0][1], [governed[0][0]]
        metric = next((name for name, rx in _METRICS if rx.search(s.text)), None)
        out.append(
            {
                "sid": s.sid,
                "clause": s.clause_id,
                "page": s.page,
                "operator": op,
                "metric": metric,
                "value_tag": vals[0].tag,
                "value": str(vals[0].value),
                "unit": vals[0].unit,
                "status": "BEING_CHECKED",
            }
        )
    return out


_GENERIC = {"guara", "cover", "ratio", "minim", "maxim", "conso", "ensur", "subje", "borro", "subsi", "opera",
            "domes", "alter", "total", "their", "which", "basis", "amoun", "other", "lesse", "repre", "calcu",
            "perio", "measu", "least", "meets", "requi"}  # fmt: skip


def _stems(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[a-z]{4,}", (text or "").lower().replace("_", " "))} - _GENERIC


def inline_subclause(clause: str | None, sids: list[str], by_sid: dict, raw: str, subject: str, at=None):
    """Batch 11: a figure printed inside a long sentence after inline labels ("... (b) the Borrower and ... account
    for at least (i) 90% of the total assets ... and (ii) 90% of the revenue ...", NV5 6.12, pp98 and 100) binds to
    its own sub-clause, page and phrase. The occurrence is the one printed right after a roman label whose next words
    name the item's own subject (stems of its metric and summary, generic words removed); the letter is the last
    single-letter label printed before it in the cited text. Exactly one occurrence must match, else None and the
    parent clause stays for review. Returns (clause, sentence id, page, phrase).

    `at` (sentence id, offset) is the model's own cited occurrence (its threshold or deadline tag). When given, only
    that occurrence can bind: the subject words are not needed to pick it, and a figure printed twice in the cited
    text can no longer hide it (integrated run 4e3888b: the NV5 (ii) revenue item's summary also named "assets", so
    "(i) 90% of the total assets" matched too and nothing bound)."""
    if not clause or not raw or not re.fullmatch(r"\d+(?:\.\d+)+", clause):
        return None
    want, hits, before = _stems(subject), [], ""
    for sid in sids:
        s = by_sid.get(sid)
        if s is None:
            continue
        for m in re.finditer(re.escape(raw), s.text):
            rom = re.search(r"\(([ivx]{1,4})\)\s*$", s.text[max(0, m.start() - 8) : m.start()])
            mine = (sid, m.start()) == tuple(at) if at else bool(want & _stems(s.text[m.end() : m.end() + 60]))
            if rom and mine:
                hits.append((sid, s, m, rom, before + s.text[: m.start()]))
        before += s.text + " "
    if len(hits) != 1:
        return None
    sid, s, m, rom, prefix = hits[0]
    head = prefix[: len(prefix) - len(rom.group(0))]
    # a label, not a reference: "subject to clause (a) above" names another list item
    letters = [x.group(1) for x in re.finditer(r"\(([a-h])\)", head)
               if not re.search(r"(?:clause|section|paragraph|of)\s*$", head[: x.start()], re.I)
               and not re.match(r"\s*(?:above|below)\b", head[x.end() :], re.I)]  # fmt: skip
    if not letters:
        return None
    start = m.start() - len(rom.group(0))
    # the comparison words printed just before the label govern the figure ("account for at least (i) 90%"): the
    # phrase keeps them, so the operator is checked against the printed text; none on this page, none quoted
    ops = list(re.finditer(r"\b(?:at\s+least|not\s+less\s+than|no\s+less\s+than|at\s+most|not\s+more\s+than)\b",
                           s.text[max(0, start - 60) : start], re.I))  # fmt: skip
    op = ops[-1] if ops else None
    if op:
        start = max(0, start - 60) + op.start()
    end = min(len(s.text), m.end() + 90)
    if end < len(s.text):  # end on a whole word
        end = s.text.rfind(" ", m.end(), end) if s.text.rfind(" ", m.end(), end) > m.end() else end
    phrase = " ".join(s.text[start:end].split())
    return f"{clause}({letters[-1]})({rom.group(1)})", sid, s.page_at(m.start()), phrase


# ---------- V3 8.2 audited pruning (G1: every sentence is packed, an execution line or pruned with a reason) ----------
# a heading that names a standard boilerplate article: the name opens the title, capitalised as a heading prints it
# ("11.15 Waiver of Jury Trial", "43.1 Jurisdiction of English courts", "29. NOTICES"); a numbered sentence that only
# mentions one ("8.8.2 The Borrower shall promptly notify ... notice") is no heading
_BOILERPLATE = re.compile(
    r"(?:(?:Waiver\s+of|Submission\s+to|Consent\s+to|Contractual\s+Recognition\s+of|Acknowledge?ment\s+and\s+Consent"
    r"\s+to|Acknowledge?ment\s+Regarding\s+Any\s+Supported|USA|WAIVER\s+OF)\s+)?"
    r"(?P<name>Notices?|Counterparts?|Governing\s+[Ll]aw|Jurisdiction|Jury\s+Trial|Severability|Headings|PATRIOT\s+Act"
    r"|Bail-?In|QFCs?|Erroneous\s+Payments?|NOTICES?|COUNTERPARTS?|GOVERNING\s+LAW|JURISDICTION|JURY\s+TRIAL"
    r"|SEVERABILITY|HEADINGS)\b"
)
# the financial safety latch: one of these anywhere in a candidate section keeps the whole section
_LATCH = re.compile(
    r"EBITDA|\bDSCR\b|Leverage|Interest\s+Coverage|Liquidity|Net\s+Worth|\bDebt\b|Indebtedness|\bLiens?\b|Dividend"
    r"|Restricted\s+Payment|Compliance\s+Certificate|Financial\s+Statements|\bCapEx\b|Capital\s+Expenditure"
    r"|\bwithin\s+\d+\s+days\b",
    re.I,
)
_MODAL = re.compile(r"\b(?:shall|must|will|agrees?|covenants?|undertakes?|may\s+not)\b", re.I)
_TOC_LINE = re.compile(r"\.{4,}\s*\d+\s*$")
_TOC_LEADER = re.compile(r"\.{4,}\s*\d+")
TOC_SHARE = 0.40  # a page is a table of contents when more than this share of its lines end in a dot leader + page


def _title(cid: str, text: str) -> str | None:
    """The title a clause's heading sentence prints after its number ("11.02 Notices; Effectiveness ..." -> "Notices;
    Effectiveness ..."), up to its first full stop; None when the sentence does not start with the clause number."""
    m = re.match(rf"\s*(?:Section\s+|SECTION\s+|Clause\s+|CLAUSE\s+)?{re.escape(cid)}\.?\s+(.{{2,}})", text)
    return re.split(r"\.\s", m.group(1), maxsplit=1)[0][:120] if m else None


def prune_regions(sentences: list[Sentence], dm: DocMap, ledger: list[dict], pages) -> tuple[dict, dict]:
    """V3 8.2 deterministic, audited pruning before packing. Returns ({sid: reason} for every sentence left out of the
    packs, {section: why it was kept} for each candidate section the safety latch or a covenant lead-in kept).

    Left out: a table of contents page's dot-leader lines (TOC), the cover pages before any modal verb (COVER_ONLY),
    and the sentences of a standard boilerplate section (BOILERPLATE:<clause> <title>: Notices, Counterparts, Governing
    Law, Jurisdiction, Jury Trial Waiver, Severability, Headings, USA PATRIOT Act, Bail-In, QFC, Erroneous Payments).
    A cover page or section with any financial trigger word (_LATCH) is kept whole, and so is a section whose sentences
    carry a duty from a covenant lead-in (NV5 6.03 "Notices" is a reporting covenant under Article VI). Execution
    blocks are never listed here: the planner already skips them. Flag DPS_PRUNE_BOILERPLATE=false prunes nothing."""
    if not flag("DPS_PRUNE_BOILERPLATE"):
        return {}, {}
    pruned: dict[str, str] = {}
    kept: dict[str, str] = {}
    live = [s for s in sentences if s.region != "EXECUTION"]
    # TOC: only the dot-leader lines of a page that is mostly such lines
    toc = set()
    for p in pages:
        lines = [x for x in p.text.splitlines() if x.strip()] if p.kind == "DIGITAL" else []
        if lines and sum(1 for x in lines if _TOC_LINE.search(x)) > TOC_SHARE * len(lines):
            toc.add(p.number)
    for s in live:
        if set(s.pages) <= toc and _TOC_LEADER.search(s.text):
            pruned[s.sid] = "TOC"
    # COVER_ONLY: the leading pages of preamble text with no modal verb at all
    by_page: dict[int, list[Sentence]] = {}
    for s in live:
        by_page.setdefault(s.pages[-1], []).append(s)
    for n in sorted(by_page):
        page = [s for s in by_page[n] if s.sid not in pruned]
        if any(s.region != "PREAMBLE" or _MODAL.search(s.text) for s in page):
            break
        hit = next((m.group(0) for s in page if (m := _LATCH.search(s.text))), None)
        if hit:
            kept[f"page {n}"] = f"LATCH:{hit}"
            break
        for s in page:
            pruned[s.sid] = "COVER_ONLY"
    # boilerplate sections: the clause whose heading names one, with every clause numbered under it
    lead_in = {c["sid"] for c in ledger if str(c.get("basis", "")).startswith("LEAD_IN:")}
    by_sid = {s.sid: s for s in sentences}
    roots: list[tuple[str, str, list[str]]] = []  # (clause, boilerplate name, heading sentences outside the clause)
    for root, info in dm.clauses.items():
        if info["region"] == "BODY" and info["sentences"]:
            m = _BOILERPLATE.match(_title(root, by_sid[info["sentences"][0]].text) or "")
            if m:
                roots.append((root, m.group("name"), []))
    # a heading printed on its own line without its number (AED p116 "NOTICES", then "34.1 Communications in
    # writing"): the section is the top-level clause of the next sentence
    for s, nxt in zip(live, live[1:], strict=False):
        m = _BOILERPLATE.fullmatch(s.text.strip())
        top = re.match(r"(\d+)\.\d", nxt.clause_id)
        if m and top and s.region == "BODY" and m.group("name").isupper():
            roots.append((top.group(1), m.group("name"), [s.sid]))
    for root, name, heading in roots:
        section = [
            s
            for s in live
            if (s.sid in heading or s.clause_id == root or s.clause_id.startswith(root + ".")) and s.sid not in pruned
        ]
        hit = next((x.group(0) for s in section if (x := _LATCH.search(s.text))), None)
        if hit or any(s.sid in lead_in for s in section):
            kept[root] = f"LATCH:{hit}" if hit else "COVENANT_LEAD_IN"
            continue
        for s in section:
            pruned[s.sid] = f"BOILERPLATE:{root} {name}"
    return pruned, kept


# ---------- V3 8.3 sections where most sentences are no covenant ----------
_N_FIRST = [
    ("REPS", re.compile(r"\bREPRESENTATIONS?\b(?:\s+AND\s+WARRANTIES)?", re.I)),
    (
        "CLOSING",
        re.compile(r"\bCONDITIONS\s+(?:PRECEDENT|OF\s+LENDING|TO\b)|\bCLOSING\s+(?:MECHANICS|CONDITIONS)\b", re.I),
    ),
]
_REPS_EXCLUDES_COVENANT = re.compile(r"\b(?:COVENANTS?|UNDERTAKINGS?)\b", re.I)


def _match_nfirst(text: str) -> str | None:
    """Tag REPS only when the heading names representations/warranties and NOT covenants or undertakings."""
    for kind, rx in _N_FIRST:
        if kind == "REPS" and _REPS_EXCLUDES_COVENANT.search(text):
            continue
        if rx.search(text):
            return kind
    return None


def n_first_sections(sentences: list[Sentence], dm: DocMap) -> dict[str, str]:
    """{clause: "REPS" | "CLOSING" | "DEFINITIONS"} for body clauses where most sentences are not covenants: the
    definitions clauses, and every clause under an article heading (or its own heading) naming representations and
    warranties (without naming covenants or undertakings) or conditions precedent / closing. Sub-clause headings (e.g.
    '5.07 No Default.') must not wipe an active Article heading, and body Article headers after a Table of Contents
    update the active heading cleanly (R-01)."""
    out = {c: "DEFINITIONS" for c in definition_clauses(sentences) if c in dm.clauses}
    heading = ""
    seen: set[str] = set()
    _art_prefix = re.compile(r"^(?:ARTICLE\s+[IVX0-9]+\b|SECTION\s+\d+\b(?!\.))", re.I)
    _toc_trailing_page = re.compile(r"\s+\d{1,4}\s*$")
    for k, s in enumerate(sentences):
        cid = s.clause_id
        first = cid not in seen
        seen.add(cid)
        t = s.text.strip()
        line0 = t.splitlines()[0].strip() if t else ""
        nxt = sentences[k + 1].text.strip() if k + 1 < len(sentences) else ""
        if line0.endswith((";", ",")) and nxt and nxt.isupper() and len(nxt.split()) <= 6:
            # T-13: the splitter cut a heading at ";" ("REPRESENTATIONS AND WARRANTIES; COVENANTS"): read it whole
            line0 = f"{line0} {nxt.splitlines()[0].strip()}"
        top = cid.startswith("ARTICLE") or bool(re.fullmatch(r"\d+", cid)) or bool(_art_prefix.match(line0))
        is_all_caps_heading = (
            t.isupper()
            and len(t.split()) <= 8
            and bool(re.search(r"[A-Z]{4}", t))
            and not re.match(r"^\d+\.\d+", line0)
        )
        # Update active article heading on top-level article/section lines or explicit Financial Covenants sections
        if re.match(r"^(?:[ivx]+\.\s*)?(?:financial|affirmative|negative)\s+covenants?\b", line0, re.I):
            heading = line0[:120]
        elif not _toc_trailing_page.search(line0) and (top or is_all_caps_heading):
            heading = line0[:120]
        elif first and _toc_trailing_page.search(line0) and top:
            heading = line0[:120]
        if s.region != "BODY":
            continue
        if cid in out and out[cid] == "DEFINITIONS":
            continue
        # Evaluate body clauses (even if their bare clause id appeared earlier in TOC before body ARTICLE headers).
        in_toc_line = bool(_toc_trailing_page.search(line0)) and first and len(line0.split()) <= 14
        if not first and (top or cid in out or in_toc_line):
            # Re-evaluate when a real body clause starts after a TOC line with the same cid
            pass
        own = _title(cid, t) or ""
        kind = _match_nfirst(own[:120]) or _match_nfirst(heading)
        if kind == "REPS" and (top or is_all_caps_heading) and _REPS_EXCLUDES_COVENANT.search(line0[:160]):
            kind = None  # T-13: "REPRESENTATIONS AND WARRANTIES; COVENANTS": the title alone stops at the ';'
        if kind and (first or cid not in out):
            out[cid] = kind
        elif not kind and first and cid in out and top:
            out.pop(cid, None)
    return out
