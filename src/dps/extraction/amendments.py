"""Amendment operations (workflow AMENDMENT): find each change an amendment makes, deterministically.

An amendment says what it changes in a few fixed phrasings ("Article 3.01 is amended to read as follows",
"the words X in Section 5.01 are replaced with the words Y", "Parts 1.2 and 1.3 are inserted under Part 1",
"Section 7.11 is deleted", "the Lenders hereby waive the Event of Default under Section 6.12"). Each match becomes
one change: the operation, the target reference, the new text (what follows, up to the next change), the quote
and the page. DPS only extracts (meetings 9-10 Dec 2026): CTS matches each target to the covenant it changes.

A conformed or redlined copy ("amended to delete the stricken text and add the double-underlined text") states
no per-clause operations; it is flagged CONFORMED_COPY and its obligations are extracted as written.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

_Q = "[\"“”'‘’]"
_UNIT = (
    r"(?:Part|Parts|Section|Sections|Clause|Clauses|Article|Articles|Paragraph|Paragraphs|Schedule|Exhibit|"
    r"Annex|Appendix)"
)
_ID = r"[0-9A-Za-z][0-9A-Za-z.()\-]*(?:\s+(?=[0-9I]+\s+(?:of|in|to)\b)[0-9I]+)?"
_ONE = rf"{_UNIT}\s+{_ID}(?:\s*\([A-Z][^()]{{2,60}}\))?(?:\s*(?:and|through|to)\s+{_ID})?"  # optional "(Title)"
# "Part 5 of Schedule 1", "Schedule 2, Section I.A.2", "Section III.A Schedule 2", "the definition of "EBITDA"..."
_JOIN = r"(?:\s*(?:,|of|in)\s*(?:the\s+)?|\s+(?=(?:Schedule|Appendix|Exhibit|Annex)\b))"
REF = (
    rf"(?:the\s+definition\s+of\s+{_Q}[^\"“”]{{1,80}}{_Q}(?:\s+(?:set\s+forth\s+)?in\s+{_ONE})?"
    rf"|the\s+preamble"
    rf"|the\s+(?:Facility|Credit|Loan|Original)\s+Agreement"
    rf"|{_ONE}(?:{_JOIN}{_ONE})*)"
)
_NP_SUBJ = (
    r"(?:the\s+(?:[\w-]+\s+){0,4}?(?:table|schedule|list|chart|text|wording|provisions?)\s+"
    r"(?:(?:set\s+out|contained|specified|described)\s+)?in\s+)?"
)
_AGMT = r"\s*,?\s*(?:(?:of|to)\s+the\s+[A-Z][\w \-]{2,50}?\s*)?"
_BE = r"(?:is|are|shall\s+be)\s+(?:hereby\s+)?(?:further\s+)?"

PATTERNS = [
    (
        "REPLACE_WORDS",
        re.compile(
            rf"the\s+words?\s+{_Q}(?P<old>[^\"“”]{{1,300}}){_Q}\s+in\s+(?P<target>{REF}){_AGMT}{_BE}"
            rf"(?:replaced|substituted)\s+(?:with|by)\s+the\s+words?\s+{_Q}(?P<new>[^\"“”]{{1,300}}){_Q}",
            re.I,
        ),
    ),
    (
        "REPLACE_WORDS",
        re.compile(
            rf"in\s+(?:(?:paragraph|sub-?clause|clause)\s+\([a-z0-9]+\)\s+of\s+)?(?P<target>{REF}){_AGMT},?\s+"
            rf"the\s+(?:figure|number|amount|ratio|words?|text)\s+{_Q}(?P<old>[^\"“”]{{1,200}}){_Q}\s+"
            rf"(?:is|are|shall\s+be)\s+(?:hereby\s+)?(?:replaced|substituted)\s+(?:by|with)\s+"
            rf"(?:the\s+(?:figure|number|amount|ratio|words?|text)\s+)?{_Q}(?P<new>[^\"“”]{{1,200}}){_Q}",
            re.I,
        ),
    ),
    (
        "AMEND_RESTATE",
        re.compile(
            rf"{_NP_SUBJ}(?P<target>{REF}){_AGMT}{_BE}(?:amended(?:\s+and\s+restated)?"
            rf"(?:\s+in\s+(?:its|their)\s+entirety)?(?:\s+(?:with\s+effect\s+(?:on\s+and\s+)?from|on\s+and\s+from|from)"
            rf"\s+(?:the\s+)?[A-Za-z0-9 ,\-]{{2,40}}?)?\s*,?\s*(?:to\s+read(?:\s+as\s+(?:follows|"
            rf"set\s+out\s+in\s+{_ONE}|per\s+{_ONE}))?"
            rf"|so\s+as\s+to\s+read|as\s+follows|by|"
            rf"in\s+(?:the\s+form\s+)?(?:set\s+out\s+in|accordance\s+with)\s+{_ONE})"
            rf"|deleted(?:\s+in\s+(?:its|their)\s+entirety)?\s+and\s+replaced)",
            re.I,
        ),
    ),
    (
        "AMEND_RESTATE",
        re.compile(
            rf"(?P<target>the\s+Original\s+(?:Facility\s+|Loan\s+|Credit\s+)?Agreement|{_ONE}){_AGMT}{_BE}"
            rf"amended\s+as\s+(?:set\s+out|provided|specified)\s+in\s+(?:the\s+(?:Schedule|Annex|Appendix|Exhibit)(?:\s+{_ID})?|{_ONE})",
            re.I,
        ),
    ),
    (
        "INSERT",
        re.compile(
            rf"(?:the\s+following\s+)?(?P<target>{REF})\s*{_AGMT}{_BE}(?:inserted|added)\s+(?:in|into|under|after|before|at\s+the\s+end\s+of)"
            rf"\s+(?P<where>{REF})",
            re.I,
        ),
    ),
    (
        "INSERT",
        re.compile(
            rf"the\s+following\s+(?P<target>new\s+(?:paragraphs?|clauses?|sections?|definitions?|sub-?sections?))\s+"
            rf"{_BE}(?:inserted|added)\s+(?:[^.]{{0,40}}?\s+)?(?:in|into|under|after|before|to|at\s+the\s+end\s+of)\s+"
            rf"(?P<where>the\s+Definitions?\s+Section(?:\s+of\s+(?:the\s+)?Appendix)?|{REF})",
            re.I,
        ),
    ),
    (
        "DELETE",
        re.compile(rf"{_NP_SUBJ}(?P<target>{REF}){_AGMT}{_BE}deleted(?:\s+in\s+(?:its|their)\s+entirety)?", re.I),
    ),
    ("RENUMBER", re.compile(rf"(?P<target>{REF}){_AGMT}{_BE}(?:now\s+)?renumbered", re.I)),
    # direct waivers: "shall not be required to comply with Section 6.10(a)", "waive compliance with the Financial
    # Covenants" (a defined group: every financial covenant)
    (
        "WAIVE",
        re.compile(
            rf"(?:shall\s+not\s+be\s+required\s+to\s+comply\s+with|hereby\s+waives?\s+compliance\s+with)"
            rf"\s+(?P<target>{REF}|the\s+Financial\s+Covenants?)",
            re.I,
        ),
    ),
]
# a waiver names each breach it forgives: "hereby waive the Company's (i) breach of Section 5.01(a) ..., (iv) breach
# of the financial covenant set forth in Section 6.12". Boilerplate ("waives trial by jury") names no breach.
_WAIVE = re.compile(r"\bhereby\s+(?:irrevocably\s+)?waives?\s+(?!compliance)", re.I)
_WAIVED = re.compile(rf"(?:breach|Default|non-?compliance|failure\s+to\s+comply)[^;]{{0,150}}?(?P<target>{_ONE})", re.I)
_CONFORMED = re.compile(r"stricken\s+text|double[- ]underlined\s+text|conformed\s+copy", re.I)
_MON = "January|February|March|April|May|June|July|August|September|October|November|December"
_DATE = re.compile(
    rf"\b(?:(?P<m1>{_MON})\s+(?P<d1>\d{{1,2}}),\s+(?P<y1>\d{{4}})"
    rf"|(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<m2>{_MON}),?\s+(?P<y2>\d{{4}})"
    r"|(?P<d3>\d{1,2})-(?P<m3>Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)-(?P<y3>\d{4}))",
    re.I,
)
_EFFECTIVE = re.compile(
    r"(?:shall\s+become\s+effective|become\s+effective|is\s+effective|takes?\s+effect|with\s+effect)\s+(?:as\s+of|on|from)\s+",
    re.I,
)
_LATER_SIGNING = re.compile(
    r"(?:become\s+effective|is\s+effective|takes?\s+effect)\s+(?:as\s+of|on)\s+the\s+lat(?:er|est)\s+of\s+[^.]{0,180}?\bsign(?:ed|ing|ature)?",
    re.I,
)
_ON_SIGNING = re.compile(
    r"(?:become\s+effective|is\s+effective|takes?\s+effect)\s+(?:as\s+of|on)\s+the\s+date\s+of\s+(?:the\s+)?(?:counter)?(?:signature|execution)",
    re.I,
)
HAS_AMEND_WORDING = re.compile(
    r"\b(?:hereby\s+amended|agrees?\s+to\s+amend|proposes?\s+to\s+amend|"
    r"amended\s+(?:to\s+read|as\s+follows)|"
    r"(?:is|are|shall\s+be|will\s+be)\s+(?:hereby\s+|further\s+)?"
    r"(?:amended|replaced|deleted|inserted|substituted|restated|varied|modified|changed|revised|extended|"
    r"supplemented|reduced|increased|construed|read)|"
    # T-01: other change wordings seen in real letters ("shall be read as a reference to", "revised to read",
    # "construed as if", "by deleting/inserting/replacing ...", "is replaced by", "replaced with")
    r"read\s+as\s+(?:a\s+)?references?\s+to|revised\s+to\s+read|construed\s+as\s+if|"
    r"by\s+(?:deleting|inserting|replacing|substituting|adding|changing|restating)|replaced\s+(?:by|with))\b",
    re.I,
)
# R-13: OCR-confusable section tokens ("Section LB. I", "Section Ill.A", "Section III.8.8")
_GARBLED_SEC = re.compile(
    r"\b(?:Il|Ill|ll|IIl|IlI)\b(?=\s|$|\.|,)|"
    r"\bLB\b(?=\s*\.|\s+[IVX0-9]|\s+of\b)|"
    # T-09: "III.8.8" (B read as 8 right after a roman part); a final ".8" alone is a real paragraph ("III.B.8")
    r"\b[IVX]{1,4}\.8\.|"
    # lower-case l for I or 1 inside a section number ("l.B.1", "I.B.l"), digits mixed into roman numerals ("1II.A"),
    # a doubled letter part ("III.B.B") and a misread heading word ("Sectlon")
    r"(?<![A-Za-z])l(?=\.[A-Z0-9])|(?<=\.)l\b|\b\d+[IVX]+\b|\b[IVX]+\d+\b|"
    r"\b[IVX]{1,4}\.([A-Z])\.\1\b|\bSect[l1|]on\b",
)


def has_garbled_section_id(target: str | None) -> bool:
    """Detect OCR-confusable section identifiers (e.g. 'LB. I', 'Ill.A', 'III.8.8') so humans verify them."""
    return bool(_GARBLED_SEC.search(str(target or "")))


_RECITAL_AMEND = re.compile(
    r"\bas\s+amended\b|\bamended\s+and\s+restated\s+(?:credit|loan|facility)\s+agreement\b", re.I
)


def change_sentence_pages(pages: list) -> tuple[list[int], int]:
    """(page_numbers, sentence_count) of sentences naming discrete amendment verbs outside recitals."""
    hit_pages: set[int] = set()
    count = 0
    for p in pages:
        txt = p.text or ""
        if not txt.strip():
            continue
        for sent in re.split(r"(?<=[.;])\s+|\n{2,}", txt):
            s = " ".join(sent.split())
            if len(s) < 20 or _RECITAL_AMEND.search(s):
                continue
            if HAS_AMEND_WORDING.search(s) and re.search(
                r"\b(?:Section|Clause|Article|Paragraph|Schedule|Annex|Appendix|Exhibit|Preamble|Agreement)\b", s, re.I
            ):
                count += 1
                hit_pages.add(p.number)
    return sorted(hit_pages), count


_MONTHS = {m: i for i, m in enumerate(_MON.split("|"), 1)}
_MONTHS3 = {k[:3]: v for k, v in _MONTHS.items()}


@dataclass
class Change:
    op: str
    target: str
    page: int
    quote: str
    new_text: str = ""
    old_words: str | None = None
    new_words: str | None = None
    where: str | None = None
    reasons: list[str] = field(default_factory=list)
    terms: dict | None = None  # CONDITION: the structured trigger (batch 4e)
    period_end: str | None = None  # WAIVE: the end of the fiscal period whose breach is waived (8 Dec 2026)


def _iso(m: re.Match) -> str:
    if m.group("m1"):
        y, mo, d = m.group("y1"), _MONTHS[m.group("m1").capitalize()], m.group("d1")
    elif m.group("m2"):
        y, mo, d = m.group("y2"), _MONTHS[m.group("m2").capitalize()], m.group("d2")
    else:
        y, mo, d = m.group("y3"), _MONTHS3[m.group("m3").capitalize()], m.group("d3")
    return f"{int(y):04d}-{mo:02d}-{int(d):02d}"


_PERIOD_END = re.compile(
    r"(?:(?:fiscal|financial)\s+(?:period|quarter|year|month)s?\s+end(?:ing|ed)\s+(?:on\s+)?(?:or\s+about\s+)?"
    r"|(?:as\s+of|for)\s+(?:the\s+)?)",
    re.I,
)


def waived_period(text: str, full_text: str = "") -> str | None:
    """The end date of the fiscal period a waived breach is for ("for the respective fiscal period ending on or about
    December 31, 2008", "as of September 30, 2023 (the 'Test Date')", or "as of the Test Date" defined earlier), as ISO,
    or None when the words name no period end."""
    for m in _PERIOD_END.finditer(text or ""):
        d = _DATE.match(text, m.end())
        if d:
            return _iso(d)
    if full_text:
        for tm in re.finditer(
            r"\b(?:as\s+of|for|until|through)\s+(?:the\s+)?(?P<term>(?:Test|Waiver|Measurement|Quarter|Determination)\s+Date|(?:Waiver|Relevant)\s+Period)\b",
            text or "",
        ):
            term = re.escape(tm.group("term"))
            hit = re.search(
                rf"(?P<d>(?:{_MON})\s+\d{{1,2}},\s+\d{{4}}|\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{_MON}),?\s+\d{{4}}|\d{{1,2}}-[A-Za-z]{{3}}-\d{{4}})\s*\(\s*(?:the\s+)?[\"“']?{term}[\"”']?\s*\)",
                full_text,
            )
            if hit and (dm := _DATE.search(hit.group("d"))):
                return _iso(dm)
    return None


_RECITAL_CTX = re.compile(
    r"(?:dated|received\s+on|closing\s+date\s+(?:is|shall\s+be|of)|referred\s+to\s+(?:above|herein)|opinion\b|recommendation\b)\s*$",
    re.I,
)
_QUOTED_BLOCK = re.compile(r"(?:as\s+follows|to\s+read)\s*:\s*[\"“][^\"”]{8,3000}[\"”]", re.I)


def _in_spans(pos: int, spans: list[tuple[int, int]]) -> bool:
    return any(a <= pos < b for a, b in spans)


def effective_date(text: str) -> tuple[str | None, str]:
    """Effective date from an explicit effective clause, countersignature/signature stamps after the effective-date
    clause, or document header date (excluding recitals, 'received on', and quoted amended replacement blocks)."""
    text = re.sub(r"\s+", " ", text or "")
    quoted_spans = [m.span() for m in _QUOTED_BLOCK.finditer(text)]
    recital_spans = [m.span() for m in re.finditer(r"We\s+(?:also\s+)?refer\s+to\b[^.]{0,800}\.", text, re.I)]
    excluded = quoted_spans + recital_spans
    for m in _EFFECTIVE.finditer(text):
        if _in_spans(m.start(), quoted_spans):
            continue
        d = _DATE.match(text, m.end())
        if d:
            return _iso(d), "EFFECTIVE_CLAUSE"
    sign_m = _LATER_SIGNING.search(text) or _ON_SIGNING.search(text)
    if sign_m:
        sig_tail = text[sign_m.end() :]
        # Annexes can follow signatures (e.g. U05 Annex 1 has March 10, 2021): stop before Annex/Attachment tables
        annex = re.search(r"\b(?:Annex\s*1|Attachment\s*:|Exhibit\s+[A1])\b", sig_tail, re.I)
        if annex:
            sig_tail = sig_tail[: annex.start()]
        sig_dates = [
            _iso(d)
            for d in _DATE.finditer(sig_tail)
            if not _RECITAL_CTX.search(sig_tail[max(0, d.start() - 40) : d.start()])
        ]
        if sig_dates:
            return max(sig_dates), "EFFECTIVE_DATE_FROM_SIGNATURES"
        return None, "EFFECTIVE_DATE_FROM_SIGNATURES"
    for d in _DATE.finditer(text[:5000]):
        if _in_spans(d.start(), excluded):
            continue
        ctx = text[max(0, d.start() - 40) : d.start()]
        if not _RECITAL_CTX.search(ctx):
            return _iso(d), "DOCUMENT_DATE_NEEDS_CONFIRMATION"
    return None, "NO_DATE_FOUND"


def norm_ref(ref: str) -> str:
    """A reference as a path from the outside in, without unit words:
    'Article 3.01' -> '3.01'; 'Schedule 2, Section I.A.2' -> 'schedule 2/i.a.2';
    'Paragraph 1 of Section IV of Schedule 2' -> 'schedule 2/iv/1'; 'the definition of "EBITDA" ...' -> 'def:ebitda'."""
    r = re.sub(r"\s+", " ", ref).strip().rstrip(".,;:").lower()
    if r in ("the preamble", "preamble"):
        return "preamble"
    m = re.match(r"the definitions? of [\"“'‘](.+?)[\"”'’]", r)
    if m:
        return f"def:{m.group(1)}"
    parts = []
    r = re.sub(r"\s*\([a-z][^()]{2,60}\)", "", r)  # drop "(Contingent Emergency Response)"
    r = re.sub(r"\.?\s*\(", "(", r)  # "2.06. (a)" -> "2.06(a)"
    for chunk in re.split(r",\s*", r):  # comma chains run outside -> in
        sub = [
            x.strip()
            for x in re.split(r"\s+(?:of|in)\s+(?:the\s+)?|\s+(?=(?:schedule|appendix|exhibit|annex)\b)", chunk)
        ][::-1]  # 'of' chains run inside -> out
        parts.extend(sub)
    out = []
    for p in parts:
        p = p.rstrip(".")
        out.append(
            p
            if p.startswith(("schedule", "the financial"))
            else re.sub(r"^(?:articles?|sections?|clauses?|paragraphs?|parts?) ", "", p)
        )
    return "/".join(out)


def is_conformed_copy(text: str) -> bool:
    return bool(_CONFORMED.search(text[:20000]))


# "the Credit Agreement is hereby amended to delete the stricken text (...) and to add the double-underlined text"
# (Talen 2024, Evertec 2025, Semtech 2023): the changes are the strike-through and underline marks on an attached
# conformed agreement. Neither the PDF text layer nor OCR keeps those marks, so deleted and added words read as one.
_REDLINE = re.compile(
    r"delete\s+the\s+stricken\s+text|add\s+the\s+(?:double[- ])?underlined\s+text|(?:stricken|struck)\s+text\s*\("
    r"|(?:double[- ])?underlined\s+text\s*\(indicated",
    re.I,
)


def redline_instruction(text: str) -> str | None:
    """The sentence that says the amendment's changes are strike-through / underline marks, if any."""
    m = _REDLINE.search(text)
    return " ".join(text[max(0, m.start() - 120) : m.end() + 80].split()) if m else None


def detect(pages) -> list[Change]:
    """All change operations, in document order. Page texts are joined so a quoted restatement that runs over a
    page break stays whole; each change keeps the page where its instruction starts."""
    flats, starts, acc = [], [], 0
    for p in pages:
        t = re.sub(r"\s+", " ", p.text or "")
        starts.append((acc, p.number))
        flats.append(t)
        acc += len(t) + 1
    flat = " ".join(flats)
    hits = [(m.start(), m.end(), op, m) for op, rx in PATTERNS for m in rx.finditer(flat)]
    hits.sort(key=lambda h: (h[0], -(h[1] - h[0])))
    kept, last_end = [], -1
    for h in hits:  # overlapping matches: keep the earliest, then the longest
        if h[0] >= last_end:
            kept.append(h)
            last_end = h[1]
    out = []
    for i, (s, e, op, m) in enumerate(kept):
        nxt = kept[i + 1][0] if i + 1 < len(kept) else min(len(flat), e + 4000)
        page = max((num for off, num in starts if off <= s), default=1)
        sent_start = max(flat.rfind(". ", 0, s) + 2, s - 200)
        c = Change(
            op=op,
            target=m.group("target").strip(),
            page=page,
            quote=flat[sent_start : min(e + 200, nxt)].strip()[:600],
            new_text=flat[e:nxt].strip(" :,.")[:4000],
        )
        if op == "REPLACE_WORDS":
            c.old_words, c.new_words = m.group("old").strip(), m.group("new").strip()
        if op == "INSERT":
            c.where = m.group("where").strip()
        if op == "WAIVE":
            own_w = flat[s : min(len(flat), e + 300)]
            c.period_end = waived_period(own_w, flat)
            if c.period_end:
                c.reasons.append(f"WAIVED_PERIOD:{c.period_end}")
        out.append(c)
    for w in _WAIVE.finditer(flat):
        end = flat.find(" provided", w.end(), w.end() + 2000)
        window = flat[w.end() : end if end > 0 else w.end() + 1500]
        page = max((num for off, num in starts if off <= w.start()), default=1)
        found = list(_WAIVED.finditer(window))
        for k, m in enumerate(found):
            # the waived test period is read only from this breach's own words, up to the next breach it lists
            own = window[m.end() : found[k + 1].start() if k + 1 < len(found) else m.end() + 300]
            period = waived_period(own, flat)
            out.append(
                Change(
                    op="WAIVE",
                    target=m.group("target").strip(),
                    page=page,
                    quote=window[max(0, m.start() - 80) : m.end() + 160].strip(),
                    new_text=flat[w.start() : w.start() + 2500],
                    reasons=["WAIVER_TERMS_NEED_REVIEW", *([f"WAIVED_PERIOD:{period}"] if period else [])],
                    period_end=period,
                )
            )
    out += waiver_conditions(flat, starts)
    out += activation_conditions(flat, starts)
    seen, unique = set(), []
    for c in out:  # a waiver often names its target in the heading and the body
        if has_garbled_section_id(c.target) and "SECTION_ID_UNVERIFIED" not in c.reasons:
            c.reasons.append("SECTION_ID_UNVERIFIED")
        k = (c.op, norm_ref(c.target)) if c.op == "WAIVE" else id(c)
        if k not in seen:
            seen.add(k)
            unique.append(c)
    return unique


# ---------- batch 4e: the conditions that end a waiver ----------
# Select Comfort Waiver 2009 paragraph 1: "provided such waivers shall expire on the occurrence of any Waiver
# Termination Event, and upon such expiration the terms and provisions of Sections 5.01(a), 6.09, 6.10 and 6.12 of the
# Credit Agreement shall be effective ... "Waiver Termination Event" means the earliest to occur of (A) 5 p.m. Chicago
# time on October 13, 2009, and (B) if at any time Capital Expenditures for the period commencing on the first day of
# the fiscal month for January, 2009 through the date of determination exceeds $4,000,000 in the aggregate."
_EXPIRE = re.compile(
    r"waivers?\s+(?:shall|will)\s+(?:automatically\s+)?(?:expire|terminate|cease\s+to\s+be\s+effective)\s+(?:on|upon)"
    r"\s+(?:the\s+)?(?:occurrence\s+of\s+)?(?:any|a|the|an)\s+(?P<term>[A-Z][A-Za-z ]{2,60}?)(?=\s*[,.;]|\s+and\b)",
)
_GOVERNED = re.compile(
    r"(?:terms\s+and\s+)?provisions\s+of\s+(?P<list>Sections?\s+\d[\w.()]*(?:\s*,\s*\d[\w.()]*)*(?:,?\s+and\s+\d[\w.()]*)?)",
    re.I,
)
_LEG_MARK = re.compile(r"(?<![\w)])\((?P<label>[A-Z]|[ivx]{1,4}|[a-z])\)\s*")
_AT_DATE = re.compile(
    rf"^(?P<time>\d{{1,2}}(?::\d\d)?\s*[ap]\.?\s?m\.?(?:\s+[A-Z][a-z]+)?\s+time)?\s*(?:on\s+)?(?P<date>(?:{_MON})\s+\d{{1,2}},\s+\d{{4}})"
)
_TRIGGER = re.compile(
    r"^if\s+at\s+any\s+time\s+(?P<metric>[A-Z][A-Za-z ]{2,60}?)\s+(?P<period>for\s+the\s+period\s+.+?)?\s*"
    r"(?P<cmp>exceeds?|is\s+greater\s+than|is\s+more\s+than|is\s+in\s+excess\s+of|is\s+less\s+than|falls?\s+below)\s+"
    r"(?P<amt>(?:US)?\$\s?[\d,]+(?:\.\d+)?(?:\s+(?:million|billion))?|\d[\d,]*(?:\.\d+)?\s*to\s*1(?:\.0+)?)"
    r"(?P<agg>\s+in\s+the\s+aggregate)?",
)
_CMP_OP = {"exceed": ">", "exceeds": ">", "is greater than": ">", "is more than": ">", "is in excess of": ">",
           "is less than": "<", "falls below": "<", "fall below": "<"}  # fmt: skip


def _leg_terms(text: str) -> dict:
    """One leg of an "earliest to occur of" definition, structured; kind OTHER when neither form is printed."""
    t = " ".join(text.split()).rstrip(" ,;.")
    t = re.sub(r",?\s+and$", "", t)
    d = _AT_DATE.match(t)
    if d:
        dm = _DATE.search(d.group("date"))
        return {"kind": "DATE", "date": _iso(dm), "time": d.group("time"), "operator": "at", "text": t}
    g = _TRIGGER.match(t)
    if g:
        raw = g.group("amt")
        usd = "$" in raw
        num = re.sub(r"[^\d.]", "", raw.split("to")[0])
        scale = 1_000_000 if "million" in raw else 1_000_000_000 if "billion" in raw else 1
        # exact: float gave 2009999 for "$2.01 million" (review 9 Dec 2026)
        exact = Decimal(num) * scale
        value = (format(exact.normalize(), "f") if exact % 1 else str(int(exact))) if usd and scale > 1 else num
        return {
            "kind": "TRIGGER",
            "metric": " ".join(g.group("metric").split()),
            "period": " ".join((g.group("period") or "").split()) or None,
            "operator": _CMP_OP[" ".join(g.group("cmp").lower().split())],
            "amount": value,
            "unit": "USD" if usd else "RATIO",
            "aggregate": bool(g.group("agg")),
            "text": t,
        }
    return {"kind": "OTHER", "text": t}


def waiver_conditions(flat: str, starts: list[tuple[int, int]]) -> list[Change]:
    """Each event that ends a waiver, as a CONDITION change: which waived sections it governs, and its date and time,
    or its trigger (measure, period, operator, amount, unit). A leg DPS cannot structure stays as text, for review."""
    out = []
    for e in _EXPIRE.finditer(flat):
        term = e.group("term").strip()
        gov = _GOVERNED.search(flat, e.end(), e.end() + 400)
        governs = [f"Section {x}" for x in re.findall(r"\d[\w.]*(?:\([a-z0-9]+\))*", gov.group("list"))] if gov else []
        d = re.search(
            rf"[\"“]{re.escape(term)}[\"”]\s+means\s+the\s+(?P<which>earliest|earlier|first|latest|later)\s+to\s+occur\s+of\s*",
            flat,
        )
        if not d:
            continue
        # the definition runs to the next numbered paragraph ("2. Representations"); "5 p.m. Chicago" is not its end
        stop = re.search(r"\.\s+(?=\d+\.?\s+[A-Z])", flat[d.end() :])
        body = flat[d.end() : d.end() + (stop.start() + 1 if stop else 1500)]
        marks = list(_LEG_MARK.finditer(body))
        for i, m in enumerate(marks):
            lo, hi = m.end(), (marks[i + 1].start() if i + 1 < len(marks) else len(body))
            terms = _leg_terms(body[lo:hi])
            at = d.end() + m.start()
            page = max((num for off, num in starts if off <= at), default=1)
            reasons = ["WAIVER_CONDITION", f"CONDITION_ENDS:{term}", f"CONDITION_PICK:{d.group('which')}"]
            reasons += [f"GOVERNS:{','.join(governs)}"] if governs else ["GOVERNS_UNRESOLVED"]
            if terms["kind"] == "OTHER":
                reasons.append("CONDITION_TERMS_UNSTRUCTURED")
            out.append(
                Change(
                    op="CONDITION",
                    target=f"{term} ({m.group('label')})",
                    page=page,
                    # the leg exactly as printed (a verbatim span: reconciliation finds it on the page)
                    quote=re.sub(r",?\s+and$", "", body[m.start() : hi].strip(" ,;"))[:600],
                    new_text=terms["text"],
                    where=", ".join(governs) or None,
                    reasons=reasons,
                    terms={**terms, "event": term, "pick": d.group("which"), "governs": governs},
                )
            )
    return out


# ---------- batch 4f: what must happen before a waiver takes effect ----------
# Select Comfort Waiver 2009 paragraph 3 (p2): "This Waiver shall become effective upon receipt by the Administrative
# Agent of (i) duly executed counterparts ..., (ii) the Reaffirmation of Guaranty in the form attached hereto as Exhibit
# A ..., (iii) payment ... of an amendment and waiver fee of $50,000 ..., and (iv) payment of all other fees due ...".
# A requirement is evidence of what must happen, never that it happened.
_ACTIVATE = re.compile(
    r"(?:(?:(?P<para>\d+)\.|Section\s+(?P<sec>\d+)\.)\s+(?P<head>[A-Z][A-Za-z ;,]{2,60}?)\.\s+)?"
    r"This\s+(?P<inst>Waiver|Amendment)\s+shall\s+become\s+effective\s+"
    r"(?:(?:upon|on|when)\s+(?:the\s+)?(?:receipt\s+by\s+(?:the\s+)?(?P<recipient>[A-Z][A-Za-z ]+?)\s+of"
    r"|satisfaction\s+of\s+(?:each\s+of\s+)?the\s+following(?:\s+conditions)?)"
    # NV5 Amendment No. 1 Section 2: "as of the first date when each of the following conditions shall have been
    # satisfied:" (batch 4g)
    r"|as\s+of\s+the\s+first\s+date\s+(?:when|on\s+which)\s+each\s+of\s+the\s+following\s+conditions\s+"
    r"(?:shall\s+have\s+been|has\s+been|is|are)\s+satisfied)\s*:?\s*"
)
_PARTIES = re.compile(r",\s*|\s+and\s+")
_SIGNED = re.compile(
    r"^(?:duly\s+)?executed\s+counterparts\s+of\s+(?P<doc>this\s+\w+|the\s+[A-Z][\w ]+?)\s+from\s+(?:each\s+of\s+)?"
    r"(?P<who>.+)$",
    re.I,
)
_DOC = re.compile(
    r"^(?:the\s+)?(?P<doc>[A-Z][\w ]+?)(?:\s+in\s+the\s+form\s+attached\s+hereto\s+as\s+(?P<form>Exhibit\s+[A-Z0-9]+))?"
    r"\s+(?:duly\s+)?executed\s+by\s+(?P<who>.+)$"
)
_PAY = re.compile(
    r"^payment\s+(?:to\s+(?P<payee>(?:the\s+)?[A-Z][A-Za-z ]+?)(?=,|\s+of\b|\s+in\b))?,?\s*"
    r"(?:in\s+immediately\s+available\s+funds\s*)?(?:for\s+(?P<benefit>the\s+ratable\s+benefit\s+of\s+the\s+\w+)\s*,?\s*)?"
    r"of\s+(?P<what>.+?)(?:\s+of\s+(?P<amt>(?:US)?\$\s?[\d,]+(?:\.\d+)?))?(?=,|$)",
    re.I,
)


_RECEIVED = re.compile(r"^the\s+(?P<rcv>[A-Z][A-Za-z ]+?)\s+shall\s+have\s+received,?\s*(?:\((?:i|1)\)\s*)?")
_SIGNED_BY = re.compile(
    r"^counterparts\s+of\s+(?P<doc>this\s+\w+|the\s+[A-Z][\w ]+?),?\s+(?:duly\s+)?executed\s+by\s+(?P<who>.+?)"
    r"(?:,\s+(?P<scope>which\s+.+))?$"
)
_FEE_RATE = re.compile(
    r"^(?:for\s+the\s+benefit\s+of\s+(?P<per>.+?),\s*)?(?:an?\s+)?(?P<what>[\w ]*?fee)\s+in\s+the\s+amount\s+of\s+"
    r"(?P<rate>\d+(?:\.\d+)?\s?%)\s+of\s+(?P<base>.+)$"
)
_REIMBURSE = re.compile(
    r"^reimbursement\s+from\s+(?P<payer>(?:the\s+)?[A-Z]\w+)\s+for\s+(?P<what>.+?)(?:,\s+(?P<scope>to\s+the\s+extent\s+.+))?$"
)
_ON_REQUEST = re.compile(
    r"^such\s+other\s+(?P<what>.+?)\s+as\s+(?P<who>(?:the\s+)?[A-Z][A-Za-z ]+?)\s+shall\s+reasonably\s+request"
    r"(?P<scope>.*)$"
)


def _activation_terms(text: str) -> dict:
    """One prerequisite, structured as printed: signatures on a document, a document to deliver, a payment (an amount,
    or a rate of a base the document does not quantify), a reimbursement, or documents on request."""
    t = re.sub(r"[;,]?\s+and$", "", " ".join(text.split()).rstrip(" ,;.")).rstrip(" ,;.").strip()
    got = {}
    r = _RECEIVED.match(t)
    if r:  # NV5 2(a)-(d): "the Administrative Agent shall have received ..."
        got["received_by"] = r.group("rcv")
        rest = t[r.end() :]
        m = _SIGNED_BY.match(rest)
        if m:
            who = [re.sub(r"^the\s+", "", x.strip()) for x in _PARTIES.split(m.group("who")) if x.strip()]
            return {"kind": "SIGNATURES", "document": m.group("doc"), "signatories": who, "scope": m.group("scope"),
                    **got, "text": t}  # fmt: skip
        m = _FEE_RATE.match(rest)
        if m:  # a formula: no amount until the base is verified
            return {"kind": "PAYMENT", "what": m.group("what").strip(), "amount": None, "currency": None,
                    "formula": {"rate": m.group("rate").replace(" ", ""), "of": m.group("base").strip(),
                                "per": m.group("per")}, **got, "text": t}  # fmt: skip
        m = _REIMBURSE.match(rest)
        if m:
            return {"kind": "REIMBURSEMENT", "payer": re.sub(r"^the\s+", "", m.group("payer")),
                    "what": m.group("what").strip(), "amount": None, "currency": None, "scope": m.group("scope"),
                    **got, "text": t}  # fmt: skip
        m = _ON_REQUEST.match(rest)
        if m:
            return {"kind": "DOCUMENTS_ON_REQUEST", "what": m.group("what").strip(),
                    "requested_by": re.sub(r"^the\s+", "", m.group("who")), "scope": m.group("scope").strip() or None,
                    **got, "text": t}  # fmt: skip
        return {"kind": "OTHER", **got, "text": t}
    m = _SIGNED.match(t)
    if m:
        who = [re.sub(r"^the\s+", "", x.strip()) for x in _PARTIES.split(m.group("who")) if x.strip()]
        return {"kind": "SIGNATURES", "document": m.group("doc"), "signatories": who, "text": t}
    m = _DOC.match(t)
    if m:
        return {"kind": "DOCUMENT", "document": m.group("doc").strip(), "form": m.group("form"),
                "signatories": [re.sub(r"^the\s+", "", m.group("who").strip())], "text": t}  # fmt: skip
    m = _PAY.match(t)
    if m:
        amt = m.group("amt")
        what = re.sub(r"^(?:an?|all)\s+", "", m.group("what").strip())
        return {
            "kind": "PAYMENT",
            "payee": (m.group("payee") or "").strip() or None,
            "benefit": m.group("benefit"),
            "what": what,
            "amount": re.sub(r"[^\d.]", "", amt) if amt else None,  # "all other fees due ...": no amount printed
            "currency": "USD" if amt and "$" in amt else None,
            # what the payment covers and its terms, as printed after it ("including, without limitation, all fees and
            # out-of-pocket costs and expenses of counsel ..."; "which fee shall be deemed fully earned ...")
            "scope": (t[m.end() :].strip(" ,") or None),
            "text": t,
        }
    return {"kind": "OTHER", "text": t}


_ROMAN = ["i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x"]


def _top_level(marks: list) -> list:
    """The markers of the list itself: (a), (b), (c) ... or (i), (ii) ... in sequence from the first, so an inner item
    ("(b) the Administrative Agent shall have received, (i) for the benefit of ...") does not split its parent."""
    if not marks:
        return marks
    first = marks[0].group("label")
    seq = _ROMAN if first in ("i",) else [chr(c) for c in range(ord(first), ord(first) + 26)]
    out, k = [], 0
    for m in marks:
        if k < len(seq) and m.group("label") == seq[k]:
            out.append(m)
            k += 1
    return out


def activation_conditions(flat: str, starts: list[tuple[int, int]]) -> list[Change]:
    """Each prerequisite to a waiver taking effect, as an ACTIVATION change (kept apart from the CONDITION events
    that end it). The leg is quoted exactly as printed; satisfaction needs separate evidence."""
    out = []
    for a in _ACTIVATE.finditer(flat):
        stop = re.search(r"\.\s+(?=(?:Section\s+)?\d+\.?\s+[A-Z])", flat[a.end() :])  # NV5: "... Section 4."
        body = flat[a.end() : a.end() + (stop.start() + 1 if stop else 2000)]
        marks = _top_level(list(_LEG_MARK.finditer(body)))
        para = a.group("para") or a.group("sec")
        unit = "Section" if a.group("sec") else "Paragraph"
        for i, m in enumerate(marks):
            lo, hi = m.end(), (marks[i + 1].start() if i + 1 < len(marks) else len(body))
            terms = _activation_terms(body[lo:hi])
            at = a.end() + m.start()
            page = max((num for off, num in starts if off <= at), default=1)
            reasons = [
                "ACTIVATION_CONDITION",
                f"ACTIVATES:{a.group('inst')}",
                "REQUIREMENT_NOT_EVIDENCE_OF_SATISFACTION",
                "SATISFACTION_EVIDENCE_REQUIRED",
                "APPROVAL_IMPACT_NEEDS_INDEPENDENT_REVIEW",
            ]
            if terms["kind"] == "OTHER":
                reasons.append("ACTIVATION_TERMS_UNSTRUCTURED")
            if terms.get("formula"):
                reasons.append(f"FEE_FORMULA_NOT_QUANTIFIED:{terms['formula']['rate']} of {terms['formula']['of']}")
            label = m.group("label")
            out.append(
                Change(
                    op="ACTIVATION",
                    target=(f"{unit} {para} activation ({label})" if para else f"Activation ({label})"),
                    page=page,
                    quote=re.sub(r",?\s+and$", "", body[m.start() : hi].strip(" ,;"))[:600],
                    new_text=terms["text"],
                    where=a.group("recipient"),
                    reasons=reasons,
                    terms={
                        **terms,
                        "instrument": a.group("inst"),
                        "paragraph": para,
                        "heading": a.group("head"),
                        "recipient": a.group("recipient") or terms.get("received_by"),
                        "satisfied": None,  # unknown until separate evidence (a receipt, a signed copy) is recorded
                    },
                )
            )
    return out


_AMEND_FALLBACK_SYS = """Extract every discrete change operation stated in an amendment document.
Return JSON only:
{"changes": [{"op": "AMEND_RESTATE|REPLACE_WORDS|INSERT|DELETE|RENUMBER|WAIVE|CONDITION",
              "section": "<target section/clause/schedule/preamble>",
              "old": "<words replaced, if any, else null>",
              "new": "<replacement/new text or summary>",
              "quote": "<exact verbatim substring from the document starting the instruction>",
              "page": <1-based integer page number>,
              "effective_date": "<YYYY-MM-DD if clause-specific, else null>"}]}
Rules:
- Only extract real amendment operations (do not emit signature lines or cover letters without changes).
- Quote MUST appear verbatim in the text of the cited page."""


_LLM_MAX_CHARS = 24000


def detect_with_llm(pages: list, client=None, *, report: dict | None = None) -> list[Change]:
    """Model fallback (A-01 / R-03) when deterministic patterns miss operations in an amendment document."""
    import json

    if report is not None:
        report.setdefault("truncated", False)
    if not pages:
        return []
    body = "\n".join(f"=== PAGE {p.number} ===\n{(p.text or '').strip()}" for p in pages if (p.text or "").strip())
    if not body:
        return []
    truncated = len(body) > _LLM_MAX_CHARS
    if report is not None:
        report["truncated"] = truncated
    if client is None:
        from dps.extraction import extractor

        env = extractor.load_env()
        if not (env.get("AZURE_API_KEY") and env.get("AZURE_API_BASE") and env.get("AZURE_DEPLOYMENT")):
            return []
        client = extractor.AzureClient(env)

    try:
        parsed, _ = client.call_raw(
            {
                "messages": [
                    {"role": "system", "content": _AMEND_FALLBACK_SYS},
                    {"role": "user", "content": body[:_LLM_MAX_CHARS]},
                ],
                "response_format": {"type": "json_object"},
                "max_completion_tokens": 1800,
                "seed": 42,
            },
            check=json.loads,
        )
    except Exception:  # noqa: BLE001
        return []
    by_page = {p.number: re.sub(r"\s+", " ", p.text or "") for p in pages}
    out: list[Change] = []
    allowed = {"AMEND_RESTATE", "REPLACE_WORDS", "INSERT", "DELETE", "RENUMBER", "WAIVE", "CONDITION"}
    for row in parsed.get("changes") or []:
        if not isinstance(row, dict):
            continue
        op = str(row.get("op") or "AMEND_RESTATE").upper()
        if op not in allowed:
            op = "AMEND_RESTATE"
        target = str(row.get("section") or row.get("target") or "").strip()
        quote = re.sub(r"\s+", " ", str(row.get("quote") or "")).strip()
        if not target or len(quote) < 12:
            continue
        pg = int(row.get("page") or 1)
        if quote.lower() not in by_page.get(pg, "").lower():
            matched_pg = next((n for n, txt in by_page.items() if quote.lower() in txt.lower()), None)
            if matched_pg is None:
                continue
            pg = matched_pg
        reasons = ["AMENDMENT_EXTRACTED_BY_MODEL"]
        if truncated:
            reasons.append("AMENDMENT_TEXT_TRUNCATED")
        if has_garbled_section_id(target):
            reasons.append("SECTION_ID_UNVERIFIED")
        out.append(
            Change(
                op=op,
                target=target,
                page=pg,
                quote=quote[:600],
                new_text=str(row.get("new") or "")[:4000],
                old_words=row.get("old"),
                new_words=row.get("new") if op == "REPLACE_WORDS" else None,
                reasons=reasons,
            )
        )
    return out
