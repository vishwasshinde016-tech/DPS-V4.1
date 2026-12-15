"""Document identification preflight (backlog P0 "Document identification and routing").

A bounded, deterministic first look (the first WINDOW pages, no model call) at what a document is: a compliance
certificate, an amendment or waiver, financial statements, or a financing agreement. Each kind needs printed evidence
(a title on the first pages, operative wording, or the statement-page detector), which is returned with its page.

route() compares that with the requested workflow:
- the requested kind is found -> proceed (another strong kind as well -> MIXED_BUNDLE, held for review);
- only another kind is found -> WORKFLOW_MISMATCH, held before extraction (a wrong route never appears complete);
- nothing is found (a scan without a text layer, an unusual title) -> proceed, recorded as ROUTING_UNCONFIRMED.
"""

from __future__ import annotations

import re

WINDOW = 15
KIND_OF = {
    "onboarding": "agreement",
    "amendment": "amendment",
    "financials": "financials",
    "certificate": "certificate",
}

_ORD = r"(?:FIRST|SECOND|THIRD|FOURTH|FIFTH|SIXTH|SEVENTH|EIGHTH|NINTH|TENTH|ELEVENTH|TWELFTH|THIRTEENTH)"
_AMEND_TITLE = re.compile(
    rf"\bAMENDMENT\s+NO\.?\s*\d+\b|\b{_ORD}\s+AMENDMENT\b|\bAMENDMENT\s+(?:AND\s+WAIVER\s+)?(?:TO|OF)\b"
    r"|\bAMENDMENT\s+AGREEMENT\b|\bletter\s+of\s+amendment\b|^\s*WAIVER\s*$|\bLIMITED\s+WAIVER\b|\bWAIVER\s+AND\s+"
    r"AMENDMENT\b|\bThis\s+Waiver\b",
    re.I | re.M,
)
_AMEND_OPERATIVE = re.compile(
    r"\b(?:is|are|shall\s+be)\s+(?:hereby\s+)?(?:further\s+)?(?:amended|waived|deleted|modified)"
    r"|\bhereby\s+(?:waive|amend)s?\b|\bis\s+amended\b",
    re.I,
)
_AGREEMENT_TITLE = re.compile(
    r"\b(?:CREDIT|LOAN|FACILIT(?:Y|IES)|TERM\s+LOAN|FINANCING|NOTE\s+PURCHASE|SENIOR\s+FACILITIES|PROJECT)\s+"
    r"(?:AGREEMENT|DEED)\b"
    r"|\bSYNDICATED\s+FACILIT(?:Y|IES)\s+(?:AGREEMENT|DEED)\b|\bCOMMON\s+TERMS\s+(?:DEED|AGREEMENT)\b"
    r"|\b(?:DEBENTURE\s+)?TRUST\s+DEED\b|\bINDENTURE\b|\bBOND\s+TERMS\b|\bPROSPECTUS\b|\bDEBENTURE\s+ISSUE\b"
    r"|\bSANCTION\s+(?:LETTER|ADDENDUM)\b|\bFACILITY\s+LETTER\b"
    # a bank's standard or master terms (FAB, Tata Capital); exclude standalone Guarantee Terms (e.g. U18 SBLG)
    r"|(?<!\bGuarantee\s)(?<!\bGUARANTEE\s)\b(?:MASTER|GENERAL|STANDARD)\s+TERMS\s+AND\s+CONDITIONS\b"
    r"|\bTERMS\s+AND\s+CONDITIONS\s+FOR\s+(?:[A-Z]+\s+){0,3}(?:LOANS?|FACILIT(?:Y|IES))\b",
)
# batch 5c: the same titles in any case, but only as a short title line (a 10-Q sentence that mentions "our Credit
# Agreement" is not a title), plus project agreements and lenders' standard or master terms
_AGREEMENT_TITLE_LINE = re.compile(
    r"\b(?:credit|loan|facilit(?:y|ies)|term\s+loan|financing|note\s+purchase|senior\s+facilities|project)\s+"
    r"(?:agreement|deed)\b|\b(?:debenture\s+)?trust\s+deed\b|\bbond\s+terms\b|\bprospectus\b"
    r"|\bsanction\s+(?:letter|addendum)\b|\bfacility\s+letter\b"
    r"|(?<!guarantee\s)\b(?:master|general|standard)\s+terms(?:\s+and\s+conditions)?\b",
    re.I,
)
_AGREEMENT_OPERATIVE = re.compile(
    r"\bshall\s+not\s+permit\b|\bEvents?\s+of\s+Default\b|\bcovenants?\s+(?:and\s+)?agrees?\b"
    r"|\bthe\s+Borrower\s+shall\b|\bhereby\s+agree|\bBondholders?\b|\bDebenture\s+Holders?\b"
    r"|\b(?:Security|Bond|Debenture)\s+Trustee\b|\bIssuer\b|\bGuarantors?\b|\bObligors?\b",
    re.I,
)


_REF_PREFIX = re.compile(
    r"(?:we\s+(?:also\s+)?refer\s+to|pursuant\s+to|under|from|of|in|defined\s+in|meaning\s+ascribed\s+"
    r"(?:to\s+them\s+)?in|terms\s+of|attached\s+to|annexed\s+to|in\s+accordance\s+with)\s+"
    r"(?:the\s+|our\s+|said\s+|such\s+|above-?referenced\s+)?$",
    re.I,
)


def _is_citation(txt: str, start: int) -> bool:
    return bool(_REF_PREFIX.search(txt[max(0, start - 70) : start]))


def _agreement_title(p):
    """Match an agreement title only on cover header lines or standalone headings, never inside a citation or def."""
    txt = p.text or ""
    if re.search(r"\b(?:buyer\s+loan\s+guarantee|guarantee\s+standard\s+terms)\b", txt[:600], re.I):
        return None
    # First: short standalone heading lines anywhere on pages 1-3 (not ending with punctuation or definitions/citations)
    for line in txt.splitlines():
        t = " ".join(line.split())
        if not t or len(t) > 100 or t.endswith((".", ";", ":", ",")):
            continue
        if re.search(r"\b(?:means|has\s+the\s+meaning|guaranteed\s+facility)\b", t, re.I):
            continue
        for rx in (_AGREEMENT_TITLE, _AGREEMENT_TITLE_LINE):
            for m in rx.finditer(t):
                if not _is_citation(t, m.start()):
                    return m.group(0)
    # Second: uppercase cover title block in top 450 chars (e.g. unwrapped cover "CREDIT AGREEMENT dated as of ...")
    top = " ".join(txt[:450].split())
    for m in _AGREEMENT_TITLE.finditer(top):
        if not _is_citation(top, m.start()):
            return m.group(0)
    return None


# batch 5d: wording that shows a document's type when a checker cites it to confirm a route
_FINANCIALS_EVIDENCE = re.compile(
    r"\b(?:balance\s+sheet|income\s+statement|cash\s+flow\s+statement|operating\s+statement|financial\s+statements"
    r"|disclosure\s+requirements\s+for\s+the\s+group|comprehensive\s+operating\s+statement"
    r"|statement\s+of\s+(?:financial\s+position|comprehensive\s+income|profit\s+or\s+loss|cash\s+flows?"
    r"|changes\s+in\s+equity))\b",
    re.I,
)
_CERTIFICATE_EVIDENCE = re.compile(
    r"\b(?:compliance|covenant|security\s+cover|asset\s+cover)\s+certificate\b|\bcertif(?:y|ies)\s+that\b", re.I
)
_SUPPORT = {
    "agreement": (_AGREEMENT_TITLE, _AGREEMENT_TITLE_LINE, _AGREEMENT_OPERATIVE),
    "amendment": (_AMEND_TITLE, _AMEND_OPERATIVE),
    "financials": (_FINANCIALS_EVIDENCE,),
    "certificate": (_CERTIFICATE_EVIDENCE,),
}


def supports(kind: str, quote: str) -> str | None:
    """The words in a cited quote that show the document is `kind` (a title, operative wording, a statement name),
    or None. A quote that is printed in the document but says nothing about its type confirms nothing."""
    t = " ".join((quote or "").split())
    for rx in _SUPPORT.get(kind, ()):
        if m := rx.search(t):
            return m.group(0)
    return None


def _text(p) -> str:
    return " ".join((p.text or "").split())


def _amend_title(p) -> str | None:
    """Match an amendment title only in the opening cover block or short standalone headings."""
    txt = p.text or ""
    m = _AMEND_TITLE.search(txt[:2500])
    if m:
        return " ".join(m.group(0).split())
    for line in txt.splitlines():
        s = line.strip()
        if s and len(s) <= 100 and not s.endswith("."):
            m = _AMEND_TITLE.search(s)
            if m:
                return " ".join(m.group(0).split())
    return None


def classify(pages, total_pages: int) -> dict:
    """{kind: {"page": n, "evidence": quote}} for every kind with printed evidence in the window."""
    from dps.extraction import certificate, financials

    win = [p for p in pages if p.number <= WINDOW]
    # Use the first 4 non-empty text pages (cover stamp-paper pages 1-3 may be blank/scanned before page 4-5 DTD title)
    head = [p for p in win if (p.text or "").strip()][:4] or [p for p in win if p.number <= 3]
    found: dict[str, dict] = {}
    amend_hit: dict | None = None
    for p in head:  # an amendment names the agreement it amends: its title comes first
        am = _amend_title(p)
        if am and any(_AMEND_OPERATIVE.search(_text(q)) for q in win):
            amend_hit = {"page": p.number, "evidence": am}
            break
    st = financials.statement_pages(win)
    kinds = [k for k, v in st.items() if v]
    if len(kinds) >= 2 or (kinds and any(_FINANCIALS_EVIDENCE.search(_text(p)) for p in win[:5])):
        found["financials"] = {"page": min(n for k in kinds for n in st[k]), "evidence": "statement pages: " +
                               ", ".join(f"{k} p{st[k][0]}" for k in kinds)}  # fmt: skip
    elif any(_FINANCIALS_EVIDENCE.search(_text(p)) for p in win[:3]) and any(
        "disclosure requirements" in _text(p).lower() or "comprehensive operating statement" in _text(p).lower()
        for p in win[:3]
    ):
        found["financials"] = {"page": 1, "evidence": "financial statements / disclosure workbook"}
    agree_hit: dict | None = None
    for p in head:
        title = _agreement_title(p)
        if title and any(_AGREEMENT_OPERATIVE.search(_text(q)) for q in win):
            agree_hit = {"page": p.number, "evidence": " ".join(title.split())}
            break
    if not agree_hit:
        for p in head:
            if (title := _agreement_title(p)) and "amendment" not in found:
                agree_hit = {"page": p.number, "evidence": " ".join(title.split())}
                break
    if amend_hit and (not agree_hit or amend_hit["page"] <= agree_hit["page"]):
        found["amendment"] = amend_hit
    elif agree_hit:
        found["agreement"] = agree_hit
    # a certificate's title outranks nothing: an amendment or agreement often amends or attaches the certificate form
    # (NV5 Amendment No. 1 restates Exhibit C, "Compliance Certificate", on its first page)
    if total_pages <= certificate.MAX_PAGES and not ({"amendment", "agreement"} & set(found)):
        title = certificate.looks_like_certificate(win)
        if title:
            found["certificate"] = {"page": 1, "evidence": title}
    return found


def route(workflow: str, pages, total_pages: int) -> dict:
    """The routing decision for a requested workflow: proceed, hold (mismatch or mixed), or proceed unconfirmed."""
    want = KIND_OF.get(workflow)
    found = classify(pages, total_pages)
    others = sorted(k for k in found if k != want)
    if want in found and others:
        return {"decision": "HOLD", "reason": f"MIXED_BUNDLE:{want}+{'+'.join(others)}", "found": found}
    if want in found:
        return {"decision": "PROCEED", "reason": None, "found": found}
    if others:
        k = others[0]
        ev = found[k]
        return {"decision": "HOLD", "found": found,
                "reason": f"WORKFLOW_MISMATCH:requested {workflow}, document reads as {k} (p{ev['page']}: "
                          f"'{ev['evidence'][:60]}')"}  # fmt: skip
    return {"decision": "PROCEED", "reason": "ROUTING_UNCONFIRMED", "found": found}
