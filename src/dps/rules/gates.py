"""Gates on model output (Part 8, D57, D58, D50): fill quotes and values from the source,
check operators against the cited text, settle the ledger, run the count check."""

from __future__ import annotations

import json
import os
import re
import unicodedata
from decimal import Decimal, InvalidOperation

from rapidfuzz import fuzz

from dps.parsing import structure
from dps.rules import governs, inverse
from dps.values import metrics, numbers, periods

_OP_PHRASES = {
    "<=": re.compile(
        r"not (?:to |be )?exceed|not\b[^.;]{0,40}?\bexceed|not (?:be )?(?:more|greater) than|no more than|maximum|"
        r"\bno(?:t)?\s+later\s+than|\bwithin\b|up to|≤|<=|below",
        re.I,
    ),
    ">=": re.compile(
        r"not (?:be )?(?:less|lower) than|at least|minimum|no less than|not (?:fall |be )?below|≥|>=|above", re.I
    ),
}
_COMPARISONS = ("<=", ">=", "<", ">")
_MULTIPLE_INCREMENT = re.compile(
    r"(?:whole|integral)\s+multiples?\s+of|in\s+(?:any\s+)?multiples?\s+of|(?:any\s+)?increments?\s+of", re.I
)
_PLACEHOLDER_PAT = re.compile(r"\[[•*_.\-–—xX\s]{1,12}\]|_{4,}")
_REDACTED_PAT = re.compile(
    r"\b(?:unspecified(?:\s+limit)?|redacted|to\s+be\s+(?:agreed|confirmed|determined)|"
    r"incomplete|missing(?:\s+from\s+(?:ocr|text|supplied))?|not\s+legible|illegible)\b"
    r"|\[(?:redacted|blank|omitted|tbd|tba|•+|\*+|_+)\]|\[[•*_.\-–—xX\s]{1,12}\]|_{4,}|●+",
    re.I,
)
_AMBIG_OP = re.compile(
    r"\b(?:not|no)\s+(?:more|greater|less|lower)\s+than\s+or\s+equal\s+to\b",
    re.I,
)
_DUP_UNIT_WORDS = re.compile(r"\b(days?|months?|years?)\s+\1\b", re.I)
_COUNT_UNIT_FOLLOW = re.compile(r"^\s*(?:occasions?|times?|scrutineers?|members?|directors?|signatories?)\b", re.I)
_PROCEDURAL_METRIC = re.compile(r"^(?:SCRUTINEER|MEMBER|DIRECTOR|QUORUM|MEETING)_COUNT$")
_STATE = {">=": "<", "<=": ">"}  # the state a ">=" covenant prohibits or exempts is "<", and the reverse
KINDS = {
    "FINANCIAL",
    "REPORTING",
    "AFFIRMATIVE",
    "NEGATIVE",
    "SECURITY",
    "PREPAYMENT",
    "EVENT_OF_DEFAULT",
    "SCHEDULE_TERM",
    "DEFINITION",
    "CONDITIONAL",
    "INSURANCE",
}


_PERIOD_WORD = re.compile(
    r"\)?\s*(?:\(\s?[a-z\- ]{1,30}\s?\)\s*)?(business days?|calendar days?|days?|months?|years?)\b",
    re.I,
)
_PERIOD_UNIT = {"business": "BUSINESS_DAYS", "calendar": "DAYS", "day": "DAYS", "month": "MONTHS", "year": "YEARS"}


def _deadline(it: dict, sids: list[str], by_sid: dict, tags: dict):
    """(tag, unit) of the item's deadline_ref when it is a number of days, Business Days, months or years in a cited
    sentence ("three (3) Business Days", "120 days"), else None."""
    t = tags.get(it.get("deadline_ref") or "")
    if t is None or t.sentence_id not in sids or t.value is None:
        return None
    m = _PERIOD_WORD.match(by_sid[t.sentence_id].text[t.end : t.end + 30])
    if not m:
        return None
    word = m.group(1).lower()
    return t, next(u for k, u in _PERIOD_UNIT.items() if word.startswith(k))


def _governed_figures(quote: str, sids: list[str], by_sid: dict, op: str) -> list[str]:
    """Every figure in the cited sentences (joined as `quote`) that `op` governs, in order. Day, year and hour numbers
    of a date or time are not figures."""
    out, off = [], 0
    for x in sids:
        s = by_sid[x]
        for t in s.nums:
            if t.value is None or t.kind == "NUMBER" and governs.part_of_date_or_time(s.text, t.start, t.end):
                continue
            if governs.governing(quote, off + t.start, off + t.end)["op"] == op:
                out.append(t.raw.rstrip(",.;"))
        off += len(s.text) + 1
    return out


def _governed_figure(quote: str, sids: list[str], by_sid: dict, op: str) -> str | None:
    """The first figure in the cited sentences that `op` governs, else None."""
    figures = _governed_figures(quote, sids, by_sid, op)
    return figures[0] if figures else None


def _comparisons(quote: str, op: str) -> int:
    """How many comparison phrases in the text read as `op` (before any negation flip)."""
    return sum(1 for m in governs._CMP.finditer(quote) if governs._SYM[m.lastgroup] == op)


def _figures_bound_elsewhere(out: list[dict], by_sid: dict) -> None:
    """SIM-048 (NV5 7.05(e)): one sentence can hold two comparisons with the same operator, "at least 75% ... shall be
    cash" and "not less than the fair market value". A figure SIM-047 credited to the unbound one is taken back only
    on evidence: another fact citing the same sentence, with the same operator, binds that very figure; the text has
    at least two such comparisons (so this fact has its own); and every figure the operator governs there is bound by
    such a fact. Anything less keeps the hold: the association stays uncertain."""
    for it in out:
        held = [r for r in it["_blocking"] if r.startswith(UNBOUND_FIGURE + ":")]
        if not held or not it.get("sentence_ids"):
            continue
        op, sids = it.get("operator"), it["sentence_ids"]
        bound = {}  # figure as printed -> the metric of the fact that binds it
        for o in out:
            if o is it or o.get("operator") != op or not o.get("value_tag") or not set(sids) & set(o["sentence_ids"]):
                continue
            bound.setdefault(o["value_tag"].split(":", 1)[1].rstrip(",.;"), o.get("metric"))
        figures = _governed_figures(it["quote"], sids, by_sid, op)
        if not figures or not all(f in bound for f in figures) or _comparisons(it["quote"], op) < 2:
            continue
        fig = held[0].split(":", 1)[1]
        note = f"COMPARISON_FIGURE_BOUND_ELSEWHERE:{fig}|{bound[fig]}"
        it["reasons"] = [note if r == held[0] else r for r in it["reasons"]]
        it["_blocking"] = [r for r in it["_blocking"] if r != held[0]]
        if not it["_blocking"]:
            it["state"] = "GROUNDED"


_TAG_ID = re.compile(r"(?<![\w-])n\d{1,5}(?![\w-])")


def _tag_text(tag_id: str, tags: dict, sids: list[str]) -> str | None:
    t = tags.get(tag_id)
    return t.raw.rstrip(",.;") if t is not None and t.sentence_id in sids else None


# Stage 1 (document text has no authority): the only fields a model item may set. Everything DPS stores about where a
# fact is and what it says (page, quote, value, dates, currency, state, review status) is derived from the source here
# and in reconciliation; a key the model adds ("page", "effective_from", "state", "approved", ...) is dropped and noted.
MODEL_KEYS = frozenset(
    {
        "kind", "clause", "sentence_ids", "summary", "metric", "operator", "threshold_ref", "deadline_ref",
        "frequency", "period_label", "applicability", "pack", "term",
        "expr",  # V3 wire column 3: the clause as a short expression; checked against the source by R1 below
    }
)  # fmt: skip


# ---------- R1 (V3 spec 11.1): the model's expression against the cited text ----------
# The quote is filled from the source, so it cannot be wrong; the model's own expression ("Consolidated Total Leverage
# Ratio <= 4.50:1.00") can. R1a: the expression is in the cited window word for word once both are normalised
# (confidence 1.0). R1b: rapidfuzz partial_ratio of the expression against the window; under R1B_MIN it is noted. Both
# stages ALSO require every number and every comparison in the expression to be in the window (R1a too: "4.5" is a
# substring of "4.55"). A score is a similarity, never proof of a value: a changed threshold or an inverted operator
# scores above 90, so only the anchors decide that, and any anchor miss holds the fact (false_passes must stay 0).
R1B_MIN = 88.0
R1_LOW = "R1_LOW_MATCH"  # shown, not blocking (owner decision 11 Dec 2026): the wording is far from the cited text
ANCHOR_MISMATCH = "ANCHOR_MISMATCH"  # blocking: a number or a comparison of the expression is not the source's
_DASHES = dict.fromkeys(map(ord, "‐‑‒–—―−"), "-")
_QUOTES = {ord("‘"): "'", ord("’"): "'", ord("‛"): "'", ord("“"): '"', ord("”"): '"', ord("„"): '"'}
_BARE_CMP = (("<=", "≤"), (">=", "≥"), ("<", " less than "), (">", " more than "))  # "<" and ">" are not in _CMP
_BARE_NUM = re.compile(r"(?<![\w.])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![\w])")  # "29," is 29


def r1_enabled() -> bool:
    """DPS_R1_VERIFY (default true): false restores the gates as they were before R1."""
    return os.environ.get("DPS_R1_VERIFY", "true").strip().lower() not in ("0", "false", "no", "off")


def r1_normalise(text: str, lower: bool = True) -> str:
    """NFKC, straight quotes, one kind of hyphen, comparison symbols as the comparison reader knows them, single
    spaces and (for matching) lower case: print variants are not differences. Anchors are read with case kept, so a
    currency code is still read as one."""
    t = unicodedata.normalize("NFKC", str(text or "")).translate(_DASHES).translate(_QUOTES)
    for sym, words in _BARE_CMP:  # "<=" before "<": the inclusive forms are replaced first
        t = t.replace(sym, words)
    t = " ".join(t.split())
    return t.lower() if lower else t


def _anchor_class(t, text: str) -> tuple:
    """(class, qualifier) of a number tag: one class per kind of quantity, so 3.5x and 3.50:1.00 are one RATIO and
    "45 days" and "forty-five (45) days" one PERIOD, while "30 days" and "30 Business Days" stay different."""
    if t.kind in ("AMOUNT", "WORDS"):
        return "AMOUNT", t.unit
    if t.kind in ("RATIO", "TIMES"):
        return "RATIO", None
    if t.kind == "PERCENT":
        return "PERCENT", None
    if t.kind == "BPS":
        return "BPS", None
    m = _PERIOD_WORD.match(text[t.end : t.end + 30])
    if t.kind == "DAYS" or m:
        word = (m.group(1) if m else t.raw).lower()
        return "PERIOD", next((u for k, u in _PERIOD_UNIT.items() if k in word), "DAYS")
    return "NUMBER", None


def r1_anchors(text: str) -> list[dict]:
    """Every number in the text with its class and the comparison that governs it there. numbers.tag_sentence gives
    the typed figures; any other run of digits (it skips "4.50" as a clause-like number) is a plain NUMBER, so no
    printed digit escapes the check."""
    out, taken = [], []
    for t in numbers.tag_sentence("r1", text, [0]):
        if t.value is None:
            continue
        cls, qual = _anchor_class(t, text)
        out.append({"raw": t.raw.rstrip(",.;"), "value": t.value, "cls": cls, "qual": qual,
                    "start": t.start, "end": t.end})  # fmt: skip
        taken.append((t.start, t.end))
    for m in _BARE_NUM.finditer(text):
        if any(m.start() < e and m.end() > s for s, e in taken):
            continue
        try:
            value = Decimal(m.group(0).replace(",", ""))
        except InvalidOperation:
            continue
        out.append({"raw": m.group(0), "value": value, "cls": "NUMBER", "qual": None,
                    "start": m.start(), "end": m.end()})  # fmt: skip
    for a in out:
        a["op"] = governs.governing(text, a["start"], a["end"])["op"]
    return out


def _same_quantity(a: dict, s: dict) -> bool:
    """The expression's number `a` is the source's number `s`: equal value (Decimal: 4.5 == 4.50) and the same kind
    of quantity. A bare number states no unit, so it may be any quantity of that value."""
    if a["value"] != s["value"]:
        return False
    if a["cls"] == "NUMBER":
        return True
    if a["cls"] != s["cls"]:
        return False
    if a["cls"] == "AMOUNT":
        return not (a["qual"] and s["qual"] and a["qual"] != s["qual"])
    return a["qual"] == s["qual"]


def _polarities(text: str) -> set[str]:
    """Every comparison the text states, read as governs.governing reads one ("shall not ... more than" is <=)."""
    out = set()
    for m in governs._CMP.finditer(text):
        op = governs._SYM[m.lastgroup]
        seg = text[text.rfind(";", 0, m.start()) + 1 : m.start()]
        if m.lastgroup in governs._FLIP and (governs._NEGATION.search(seg) or governs._NOR.search(seg)):
            op = governs._FLIP[m.lastgroup]
        out.add(op)
    if governs._AFTER_EVENT.search(text) or governs._SUFFIX_LE.search(text):
        out.add("<=")
    if governs._NOTICE_AFTER.search(text) or governs._SUFFIX_GE.search(text):
        out.add(">=")
    return out


# R1b compares wording, so a comparison written as a symbol ("<= 3.00:1") and as legal words ("does not exceed 3.00:1")
# must read the same; whether the polarity is right is the anchor check's job below, never the fuzzy score's
_OP_WORDS = (
    (
        re.compile(
            r"(?:shall|will|does|do|must|may)?\s*not\s+(?:exceed|be\s+(?:more|greater)\s+than)|not\s+more\s+than"
            r"|no\s+(?:more|greater)\s+than|at\s+most|less\s+than\s+or\s+equal\s+to|<=|≤"
        ),
        " le ",
    ),
    (
        re.compile(
            r"(?:shall|will|does|do|must|may)?\s*not\s+(?:be\s+)?(?:less|lower)\s+than|no\s+(?:less|lower)\s+than"
            r"|at\s+least|greater\s+than\s+or\s+equal\s+to|>=|≥"
        ),
        " ge ",
    ),
)


def _canon_ops(text: str) -> str:
    for pat, word in _OP_WORDS:
        text = pat.sub(word, text)
    return " ".join(text.split())


def r1_verify(
    expr: str, window: str, _win_cache: dict[str, tuple[str, list[dict], set[str]]] | None = None
) -> tuple[float, list[str]]:
    """(confidence, blocking reasons) of the model's expression against the cited window. Confidence is 1.0 for an
    exact normalised substring (R1a), else partial_ratio / 100 (R1b). Reasons: R1_LOW_MATCH:<score> below R1B_MIN;
    ANCHOR_MISMATCH:NUMBER:<raw> for a number the window does not print as that quantity; ANCHOR_MISMATCH:OPERATOR:
    <op>|<raw>|<source ops> for a comparison the window does not state for that number."""
    e = _canon_ops(r1_normalise(expr))
    if not e or not (window or "").strip():
        return 0.0, [f"{R1_LOW}:0.0"]
    cached = _win_cache.get(window) if _win_cache is not None else None
    if cached is not None:
        w, src, src_polarity = cached
    else:
        w = _canon_ops(r1_normalise(window))
        if not w:
            return 0.0, [f"{R1_LOW}:0.0"]
        w_raw = r1_normalise(window, lower=False)
        src = r1_anchors(w_raw)
        src_polarity = _polarities(w_raw)
        if _win_cache is not None:
            _win_cache[window] = (w, src, src_polarity)
    why: list[str] = []
    if e in w:
        conf = 1.0
    else:
        score = round(fuzz.partial_ratio(e, w), 1)
        conf = score / 100
        if score < R1B_MIN:
            why.append(f"{R1_LOW}:{score}")
    e_raw = r1_normalise(expr, lower=False)
    flagged_ops = set()
    for a in r1_anchors(e_raw):
        same = [s for s in src if _same_quantity(a, s)]
        if not same:
            why.append(f"{ANCHOR_MISMATCH}:NUMBER:{a['raw']}")
            continue
        if a["op"] is None:
            continue
        ops = {s["op"] for s in same}
        # the comparison that governs this very number in the source; only when the source gives none for it (a
        # table under a heading far away) is any comparison the window states enough
        if a["op"] not in ops and (ops - {None} or a["op"] not in src_polarity):
            why.append(f"{ANCHOR_MISMATCH}:OPERATOR:{a['op']}|{a['raw']}|{','.join(sorted(o or '-' for o in ops))}")
            flagged_ops.add(a["op"])
    for op in sorted(_polarities(e_raw) - src_polarity - flagged_ops):  # a comparison with no number of its own
        why.append(f"{ANCHOR_MISMATCH}:OPERATOR:{op}")
    return conf, list(dict.fromkeys(why))


def _window(sids: list[str], order: dict[str, int], seq: list[str], by_sid: dict) -> str:
    """The cited sentences and each one's neighbour before and after (spec 11.1: +/-1), in document order."""
    keep = sorted({k for x in sids for k in (order[x] - 1, order[x], order[x] + 1) if 0 <= k < len(seq)})
    return " ".join(by_sid[seq[k]].text for k in keep)


# a reading of the offset leg as the difference itself ("headroom >= 0.25"), not as a limit on the ratio
_DIFFERENCE = re.compile(r"HEADROOM|CUSHION|BUFFER|DIFFERENCE|SPREAD|MARGIN|ROOM|GAP", re.I)  # d2 2.16: _MARGIN
RELATIVE_CRITICAL = ("OFFSET_READ_AS_LIMIT", "RELATIVE_REFERENCE_UNRESOLVED")  # approval refuses these (spring_standin)


def _relative(rel: dict, metric: str | None, op: str | None, by_clause: dict) -> tuple[list[str], list[str]]:
    """Batch 4d. The value sits in "<comparison> the lesser/greater of (x) A and (y) B less/more than the then
    applicable maximum/minimum <ratio> pursuant to <Section>" (governs.relative_limit). The offset leg B is never a
    limit on the ratio itself: only "<difference metric> >= B" reads it (c5 stored "CONSOLIDATED_LEVERAGE <= 0.25").
    Every referenced section must resolve in this document. Returns (critical reasons, links): the link keeps the whole
    condition (pick, comparison, each leg, its direction, bound, ratio and reference) with the fact."""
    leg = rel["legs"][rel["cited"]]
    critical = []
    if leg["kind"] == "offset" and not (op == ">=" and _DIFFERENCE.search(metric or "")):
        critical.append(
            f"OFFSET_READ_AS_LIMIT:{leg['raw']} {leg['direction']} than the {leg['bound']} {leg['name']} ({leg['ref']})"
            f" read as {metric} {op}"
        )
    refs = [x["ref"] for x in rel["legs"] if x["kind"] == "offset"]
    unresolved = [r for r in refs if not structure.has_reference(r, by_clause)]
    if unresolved:
        critical.append(f"RELATIVE_REFERENCE_UNRESOLVED:{','.join(unresolved)}")
        return critical, []
    cond = {"pick": rel["pick"], "op": rel["op"], "legs": rel["legs"], "cited": rel["cited"]}
    return critical, ["RELATIVE_LIMIT:" + json.dumps(cond, separators=(",", ":"), ensure_ascii=False)]


# NV5 2.03(a), 2 of 3 runs on 11 Dec 2026: "The L/C Issuer shall not issue any Letter of Credit if ... more than twelve
# (12) months ..." was accepted as a covenant. structure._OBLIGOR counts any "Issuer" (a bond issuer is the obligor),
# so the subject is read here: a sentence that opens with a lender-side party binding itself is held, never accepted
_LEAD = r"^\W*(?:\(?[0-9a-z]{1,4}[.)]\s*)*(?:\d+(?:\.\d+)+(?:\([a-z0-9]+\))*\s+)?(?:[A-Z][\w/-]*\s+){0,4}?"
_LENDER_WORDS = (
    r"(?:L/C Issuer|Issuing Bank|Swing ?Line Lender|"
    r"(?:Administrative|Facility|Security|Collateral)\s+Agent|Agent|Arrangers?|Trustee|"
    r"(?:Required|Majority|Revolving|Term)?\s*Lenders?|Hedge Counterpart(?:y|ies))"
)
_LENDER_SUBJECT = re.compile(
    rf"{_LEAD}(?:(?:(?:the\s+)?obligations?\s+of\s+)?(?:the\s+)?{_LENDER_WORDS}"
    rf"(?:\s+(?:and|or)\s+(?:each|any|the)\s+\w+){{0,2}}"
    rf"\s+(?:shall|may|will|must|agrees?|to\s+make\b|is\s+subject\s+to\b)\b"
    rf"|(?:Unless|Provided(?:\s+that)?|If|Once|Where)\b[^.;]{{0,140}}?\b(?:the\s+)?{_LENDER_WORDS}"
    rf"\s+(?:has\s+(?:not\s+)?received|shall|may|will|must|determines?)\b)",
    re.I,
)
_OBLIGOR_SUBJECT = re.compile(
    _LEAD + r"(?:the\s+|each\s+|no\s+)?(?:Borrower|Company|Obligor|Guarantor|Loan Part(?:y|ies)|Credit Part(?:y|ies))"
    r"\s+(?:shall|may|will|must|agrees?)\b",
    re.I,
)
PERIOD_LOOKBACK = 160  # characters before a row's own figure that can print its period
_PERIOD_JOIN = re.compile(r"\b(?:and|through|to|until)\b|[-\u2013]", re.I)


def complete_period(label: str | None, cited, by_sid: dict) -> tuple[str | None, str | None]:
    """(label, hold reason). A schedule row printed as "<d1> and <d2> 3.50 to 1.00" whose label kept only <d1> (one
    day, kind DATE) is completed to "<d1> to <d2>" from the row's own words: the text right before its figure, after
    the previous figure or semicolon of the sentence, so a date of an earlier row is never read (holdout adjudication
    11 Dec 2026, sister of wire._keep_thereafter). More than two dates there, or two that do not include the label's,
    hold the fact (PERIOD_PARTIAL_DATES): a truncated single date is never accepted. Anything else is left as it is."""
    if not label or cited is None:
        return label, None
    frm, _to, kind = periods.parse_label(label)
    if kind != "DATE":
        return label, None
    s = by_sid.get(cited.sentence_id)
    if s is None:
        return label, None
    text, start = s.text, max(0, cited.start - PERIOD_LOOKBACK)
    for n in getattr(s, "nums", []) or []:  # a previous figure (not a date's day or year) ends the previous row
        date_part = n.raw.rstrip(",.;").isdigit() and governs.part_of_date_or_time(text, n.start, n.end)  # day/year
        if n.end <= cited.start and n.tag != cited.tag and not date_part:  # "4.25 to 1.00 July 1" is a figure
            start = max(start, n.end)
    semi = text.rfind(";", start, cited.start)
    near = text[(semi + 1 if semi >= 0 else start) : cited.start]
    found = set(periods._dates(near))
    if len(found) <= 1:
        return label, None
    if len(found) == 2 and frm in found and _PERIOD_JOIN.search(near):
        lo, hi = sorted(found)
        return f"{lo.isoformat()} to {hi.isoformat()}", None
    return label, "PERIOD_PARTIAL_DATES"


QUOTE_MAX = 2000  # cov_dps_fact.quote


def _fit_quote(texts: list[str]) -> str:
    """The cited sentences, joined. Over QUOTE_MAX, the lead-ins are shortened (each cut ends with " …") and the
    obligation's own sentence, cited last, stays whole: NV5 8.01(e)(ii) cites the Events of Default lead-in and the
    long (i) before its own (ii), and the stored quote was cut before (ii) (3 runs, 11 Dec 2026)."""
    quote = " ".join(texts)
    if len(quote) <= QUOTE_MAX or len(texts) < 2:
        return quote
    last, head = texts[-1], texts[:-1]
    each = max(40, (QUOTE_MAX - len(last) - 3 * len(head)) // len(head))
    return " ".join([t if len(t) <= each else t[:each].rstrip() + " …" for t in head] + [last])


def apply(items: list[dict], by_sid: dict, tags: dict) -> list[dict]:
    """Each model item cites sentence ids and (optionally) a threshold tag. Returns checked items."""
    out = []
    by_clause: dict[str, list] = {}  # each clause's sentences in document order (by_sid keeps it)
    for s in by_sid.values():
        by_clause.setdefault(s.clause_id, []).append(s)
    seq = list(by_sid)  # document order, for R1's +/-1 sentence window
    order = {x: k for k, x in enumerate(seq)}
    r1_on = r1_enabled()
    win_cache: dict[str, tuple[str, list[dict], set[str]]] = {}
    for raw in items:
        extra = sorted(k for k in raw if k not in MODEL_KEYS)
        it = {k: v for k, v in raw.items() if k in MODEL_KEYS}
        reasons = []
        sids = [x for x in it.get("sentence_ids", []) if x in by_sid]
        if not sids:
            reasons.append("NO_VALID_SENTENCE_ID")
        quote = _fit_quote([by_sid[x].text for x in sids])  # filled from source, never typed
        if any(getattr(by_sid[x], "form", False) for x in sids) or structure._PLACEHOLDER.search(quote):
            # SIM-010: a form to fill in ("FORM OF COMPLIANCE CERTIFICATE ... exceeds 1.9 to 1, and is [•]") restates a
            # covenant; it is not one. A reviewer decides; it is never accepted on its own.
            reasons.append("FORM_TEXT")
        if it.get("kind") not in KINDS:
            reasons.append("SCHEMA_KIND")
        value = unit = value_tag = None
        cited = None  # the tag of the threshold, when it is in a cited sentence
        ref = it.get("threshold_ref")
        if ref:
            t = tags.get(ref)
            if t is None or t.sentence_id not in sids:
                reasons.append("THRESHOLD_REF_NOT_IN_CITED_SENTENCE")
            else:
                value, unit, cited = t.value, t.unit, t
                value_tag = f"{t.kind}:{t.raw}"  # the exact cited number, kept so reconciliation can re-check it
        notes: list[str] = []  # visible, not blocking
        expr = " ".join(str(it.get("expr") or "").split())
        if r1_on and expr and sids:  # R1: the model's expression must say what the cited text says
            conf, r1_why = r1_verify(expr[:300], _window(sids, order, seq, by_sid), _win_cache=win_cache)
            notes.append("R1_EXACT" if conf == 1.0 else f"R1_FUZZY:{conf:.3f}")
            # owner decision 11 Dec 2026: the anchors hold the fact; a low wording score is shown, never blocking
            # (a correct normalised expression often scores 70-85 against legal wording)
            notes += [r for r in r1_why if r.startswith(R1_LOW)]
            reasons += [r for r in r1_why if not r.startswith(R1_LOW)]
        # the covenant's name as printed (meeting 10 Dec 2026: extract each covenant as written). The model copies it;
        # it is kept only when it is in the cited sentence word for word (case and spacing aside), never trusted blind
        term = " ".join(str(it.get("term") or "").split())
        if term:
            found = term.lower() in " ".join(quote.split()).lower()
            notes.append(f"TERM:{term[:120]}" if found else "TERM_NOT_IN_SENTENCE")
        ignored = [f"MODEL_FIELDS_IGNORED:{','.join(extra)[:120]}"] if extra else []
        # one code per concept, stable between runs (metrics.py); the model's own name stays visible
        note = metrics.apply_canonical(it)
        if note:
            notes.append(note)
        if cited is not None and cited.kind == "NUMBER":
            if governs.part_of_date_or_time(by_sid[cited.sentence_id].text, cited.start, cited.end):
                # SIM-004: "31" of "31 December", "11" of "11:00 a.m." is not a quantity: the duty stays, as text
                notes.append(f"VALUE_DROPPED_DATE_OR_TIME:{cited.raw}")
                value = unit = value_tag = cited = None
        op = it.get("operator") if not any(n.startswith("VALUE_DROPPED") for n in notes) else None
        deadline = _deadline(it, sids, by_sid, tags) if value is None else None
        if deadline:  # "within one hundred and twenty (120) days": the number was kept only in deadline_ref
            cited, unit = deadline
            value, value_tag = cited.value, f"{cited.kind}:{cited.raw}"
            notes.append("DEADLINE")
            if not op:  # the comparison the wording gives ("within" / "not later than" <=, "not less than" >=)
                at = sum(len(by_sid[x].text) + 1 for x in sids[: sids.index(cited.sentence_id)]) + cited.start
                op = governs.governing(quote, at, at + cited.end - cited.start)["op"]
        if (
            cited is not None and value is not None and value < 0
            and _anchor_class(cited, by_sid[cited.sentence_id].text)[0] == "PERIOD"
        ):  # fmt: skip
            # R4: a period cannot be negative ("-30 days" is a misread sign or a range dash): never a deadline as read
            reasons.append(f"R4_NEGATIVE_PERIOD:{cited.raw}")
        links: list[str] = []  # a lead-in or exemption that states the threshold by its inverse (inverse.py)
        # SIM-001: the comparison must be the one that governs the cited value, not any phrase in the quote
        context = None
        if cited is not None and op in _COMPARISONS:  # read in the joined quote: a lead-in, or "per cent. (46.10%)"
            at = sum(len(by_sid[x].text) + 1 for x in sids[: sids.index(cited.sentence_id)]) + cited.start
            context = governs.check(quote, at, at + cited.end - cited.start, op)
        elif cited is not None and op == "=":  # an exact value can still be one leg of a formula (AED 7.2.3(b)(i))
            at = sum(len(by_sid[x].text) + 1 for x in sids[: sids.index(cited.sentence_id)]) + cited.start
            g = governs.governing(quote, at, at + cited.end - cited.start)
            if _MULTIPLE_INCREMENT.search(quote[max(0, at - 60) : at]):
                # NV5 2.06(a)/2.16(a)(ii): "whole multiple of $1,000,000" / "increment of $5,000,000" is not '='
                reasons.append("MULTIPLE_INCREMENT_NOT_EQUALITY")
            elif g["formula"]:
                reasons.append(f"THRESHOLD_FORMULA:{g['formula'][:200]}")
            elif g["op"] in _COMPARISONS:
                # Stage 2: "= 100%" where the text says "ceases to own ... (100%)" (AED 8.2.2(b)(i), fresh runs
                # s2b cand 1 and 3, accepted): an exact value the wording governs with a comparison is not exact
                reasons.append(f"OPERATOR_NOT_GOVERNING_VALUE:{g['op']}")
            elif cited.kind == "DAYS" or str(it.get("metric") or "") in (
                "CURE_PERIOD",
                "NOTICE_PERIOD",
                "REPORTING_DEADLINE",
                "PAYMENT_DEADLINE",
            ):
                # Grace/cure/notice periods ("period of 10 consecutive days") cannot pass silently as '='
                reasons.append("OPERATOR_NOT_GOVERNING_VALUE:=")
        if cited is not None and numbers.is_ambiguous_eu_single_dot(cited.raw, cited.kind):
            reasons.append("NUMBER_LOCALE_AMBIGUOUS:single_dot_thousands")
        if _PLACEHOLDER_PAT.search(quote):
            reasons.append("TEMPLATE_PLACEHOLDER")
        if _REDACTED_PAT.search(quote) or _REDACTED_PAT.search(str(it.get("summary") or "")):
            reasons.append("VALUE_NOT_STATED")
        elif it.get("kind") == "FINANCIAL" and value is None and op in _COMPARISONS:
            reasons.append("VALUE_NOT_STATED")
        m_name = str(it.get("metric") or "")
        if _PROCEDURAL_METRIC.match(m_name):
            reasons.append("NON_COVENANT_PROCEDURAL")
        if cited is not None and m_name:
            is_amt_metric = not m_name.startswith("LOAN_TO_") and (
                m_name.endswith(("_AMOUNT", "_LIMIT", "_DEBT", "_BALANCE", "_VALUE"))
                or m_name
                in {
                    "DISPOSAL_LIMIT",
                    "RESTRICTED_PAYMENTS",
                    "INVESTMENT_LIMIT",
                    "ACQUISITION_LIMIT",
                    "LIEN_LIMIT",
                }
            )
            if is_amt_metric and (
                cited.kind == "PERCENT"
                or (
                    cited.kind == "NUMBER"
                    and _COUNT_UNIT_FOLLOW.match(by_sid[cited.sentence_id].text[cited.end : cited.end + 25])
                )
            ):
                reasons.append(f"METRIC_UNIT_MISMATCH:{m_name}|{cited.kind}")
                if cited.kind == "PERCENT":
                    unit = "PERCENT"
        if _AMBIG_OP.search(quote):
            reasons.append("OPERATOR_AMBIGUOUS")
        comp_legs = governs.compound_limits(quote) if it.get("kind") == "FINANCIAL" else []
        if comp_legs:
            notes.append("COMPOUND_LIMITS:" + json.dumps(comp_legs, separators=(",", ":"), ensure_ascii=False))
        summary_clean = _DUP_UNIT_WORDS.sub(r"\1", str(it.get("summary") or ""))
        if summary_clean != it.get("summary"):
            it["summary"] = summary_clean
        if context is None:
            unsupported = op in _OP_PHRASES and not _OP_PHRASES[op].search(quote)
        else:
            unsupported = bool(context)
        implied = (
            inverse.implied_operator(it, sids, by_sid, tags)
            if sids and (unsupported or op in _STATE.values())
            else None
        )
        if implied and implied["op"] == op:
            links = implied["reasons"]
        elif implied and op == _STATE[implied["op"]] and not implied["reasons"][0].startswith("OPERATOR_FROM:LIST_"):
            # the model stored the exempt or prohibited state ("< AED7,500,000", "< 1.20"): the covenant is its
            # opposite, which the governing text proves (AED fresh run 6 read 24.5.5 as "<", unchecked)
            links = [f"OPERATOR_NORMALISED:{op}|{implied['op']}", *implied["reasons"]]
            op = implied["op"]
        elif unsupported:
            reasons += ["OPERATOR_NOT_SUPPORTED_BY_TEXT", *(context or [])]
        elif implied:  # a strict reading the governing text contradicts ("> 1.20" under "less than" prohibited)
            reasons.append(f"OPERATOR_CONTRADICTS_GOVERNING_TEXT:{implied['op']}")
        if cited is not None:  # batch 4d: a limit stated relative to another covenant's limit (NV5 1.01(o))
            at = sum(len(by_sid[x].text) + 1 for x in sids[: sids.index(cited.sentence_id)]) + cited.start
            rel = governs.relative_limit(quote, at, at + cited.end - cited.start)
            if rel:
                critical, rel_links = _relative(rel, it.get("metric"), op, by_clause)
                reasons = critical + reasons  # first: never trimmed off the stored reasons
                links = [*links, *rel_links]
        if value is not None and not op and it.get("kind") not in ("OBSERVATION", "CHANGE"):
            # a number with no comparison is not a threshold anyone can test (AED 24.5.x "7,500,000", NV5 2.03 "11"
            # from "11:00 a.m.", 6.01 "2019"): never accepted unchecked
            reasons.append("OPERATOR_MISSING")
        if value is None and op in _COMPARISONS and sids:
            # SIM-047: AED 23.5.3 "up to three times" came back as CURE_COUNT "<=" with no threshold_ref and was
            # GROUNDED with no value: the limit was lost silently. A figure printed in the cited text and governed by
            # this same comparison must be bound or reviewed; DPS does not bind one the model did not cite.
            # A comparison with a defined term ("not more than the Available Facility") prints no such figure.
            fig = _governed_figure(quote, sids, by_sid, op)
            if fig:
                reasons.append(f"COMPARISON_FIGURE_NOT_BOUND:{fig}")
        label = it.get("period_label")
        if label and _TAG_ID.search(label):  # NV5 run 6: "March n504, n505" -> "March 31, 2020" (cited tags only)
            label = _TAG_ID.sub(lambda m, s=sids: _tag_text(m.group(0), tags, s) or m.group(0), label)
        if label and "⟦" in label:  # SIM-011: the pack's number markers copied into the label: "March ⟦31⟧, ⟦2020⟧"
            label = re.sub(r"⟦([^⟧]*)⟧", r"\1", label)
        label, period_why = complete_period(label, cited, by_sid)
        if period_why:
            reasons.append(period_why)
        lead_lender = False
        if sids and not _OBLIGOR_SUBJECT.match(by_sid[sids[0]].text):
            if _LENDER_SUBJECT.match(by_sid[sids[0]].text):
                lead_lender = True
            else:
                ref_sent = by_sid[cited.sentence_id] if cited is not None else by_sid[sids[-1]]
                ref_page = getattr(ref_sent, "page", None) or 0
                ref_ord = order.get(ref_sent.sid, 0)
                near = [
                    h
                    for h in (by_clause.get(ref_sent.clause_id) or ())
                    if abs(ref_page - (getattr(h, "page", None) or 0)) <= 3 and order.get(h.sid, 0) <= ref_ord
                ]
                for h in near[:3]:
                    if h is by_sid[sids[0]]:
                        continue
                    if _OBLIGOR_SUBJECT.match(h.text):
                        break
                    if _LENDER_SUBJECT.match(h.text):
                        lead_lender = True
                        break
        if lead_lender:
            reasons.append("SUBJECT_NOT_OBLIGOR")  # a lender-side duty is out of scope; a reviewer decides
        state = "GROUNDED" if not reasons else "NEEDS_CONFIRMATION"
        clause = by_sid[sids[0]].clause_id if sids else it.get("clause")  # clause by reference, not typed
        refine_sids = sids
        if cited is not None and clause:  # the value sits in a sub-clause of the lead-in cited first: 23.3 -> 23.3.3
            own = by_sid[cited.sentence_id].clause_id or ""
            if own.startswith(clause + "."):
                clause = own
            elif (
                (art := structure._article_number(clause))
                and own.split(".")[0] == art
                and re.fullmatch(r"\d+(?:\.\d+)+", own)
            ):
                # lane B: the article's lead-in cited first ("ARTICLE VI ... the Loan Parties shall ...", NV5 p93)
                # does not make the article the clause of a value printed in 6.01(a) on p94 (saved run 20bbda8c
                # stored and accepted "<= 90 days" and "<= 45 days" under "ARTICLE VI"). The value's own clause
                # governs, and its sub-clause is read from the value's own sentence
                clause, refine_sids = own, [cited.sentence_id]
            elif re.fullmatch(r"\d+(?:\.\d+)+", own) and not own.startswith(clause + "."):
                # V3 compact rows cite a lead-in first even across articles (AED: the Clause 24 lead-in filed under
                # 23.5.3 carried 24.1, 24.3.2 and 24.5.5 values there): the numbered clause of the value's own
                # sentence governs whenever the lead-in is not its ancestor
                clause, refine_sids = own, [cited.sentence_id]
        operative = None
        if cited is None and clause and len(sids) > 1:
            # a duty with no figure cites its article's lead-in first ("9 UNDERTAKINGS You undertake that ...", CP-1001
            # p6) and then its own sub-clause ("9.15 you shall transact all of your business banking ...", p7): the
            # sub-clause and its page govern, else every undertaking of the article was filed as "9, page 6"
            operative = next((x for x in sids[1:] if (by_sid[x].clause_id or "").startswith(clause + ".")), None)
            if operative is not None:
                clause, refine_sids = by_sid[operative].clause_id, [x for x in sids if x != sids[0]]
        clause, why = structure.refine_clause(clause, refine_sids, by_clause)
        if not why and cited is not None and len(refine_sids) > 1 and cited.sentence_id in refine_sids:
            # the cited sentences together sit under the parent only ("Deliver ... :" lead-in p93 + "(b) within
            # forty-five (45) days" p94, integrated run 4e3888b): the value's own sentence decides its sub-clause
            clause, why = structure.refine_clause(clause, [cited.sentence_id], by_clause)
        links = [*links, why] if why else links
        pages = sorted({p for x in sids for p in by_sid[x].pages})  # a stitched sentence spans two pages
        if cited is not None:  # the fact's page is where its figure is printed (AED 23.4.6: p83, not the p82 start)
            vp = by_sid[cited.sentence_id].page_at(cited.start)
            pages = [vp, *(p for p in pages if p != vp)]
        elif operative is not None:
            op_page = by_sid[operative].page
            pages = [op_page, *(p for p in pages if p != op_page)]
            if op_page != by_sid[sids[0]].page:  # reconcile links the duty's own page, not the lead-in's
                links = [*links, f"OPERATIVE_PAGE:{op_page}"]
        raw = (value_tag or ":").split(":", 1)[1]
        subject = f"{it.get('metric') or ''} {it.get('summary') or ''}"
        at = (cited.sentence_id, cited.start) if cited is not None else None
        inline = None if why else structure.inline_subclause(clause, sids, by_sid, raw, subject, at)
        if inline:  # batch 11: NV5 6.12(b)(i) p98 and 6.12(b)(ii) p100, each with its own printed phrase
            clause, sid, page, phrase = inline
            quote, pages = phrase, [page]
            links = [*links, f"CLAUSE_FROM_INLINE_LABEL:{sid}:{clause}"]
        elif any(x.startswith("OPERATOR_FROM:LIST_") for x in links):
            # a list item's operator is linked from a lead-in on another page; its own figure must then be its quote,
            # else the quote is the lead-in, whose "(i)" figure can stand in for this one (integrated run 4e3888b:
            # NV5 revenue cover grounded on p98 by the asset cover's 90%)
            state = "NEEDS_CONFIRMATION"
            reasons.append("LIST_ITEM_NOT_BOUND")
        out.append(
            {
                **it,
                "clause": clause,
                "period_label": label,
                "operator": op,
                "clause_model": it.get("clause"),
                "quote": quote,
                "pages": pages,
                "threshold": None if value is None else str(value),
                "value_tag": value_tag,
                "unit": unit or it.get("unit"),
                "state": state,
                # links first: the stored reasons are trimmed from the end, so the non-blocking note on ignored model
                # fields goes last
                "reasons": links + notes + reasons + ignored,
                "_blocking": list(reasons) if state != "GROUNDED" else [],
            }
        )
    _figures_bound_elsewhere(out, by_sid)
    _hold_undated_schedule_rows(out)
    _hold_unbound_comparisons(out)
    _hold_uncaptured_values(out, by_sid)
    for it in out:
        it.pop("_blocking", None)
    return out


_EXPR_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
_VALUE_KINDS = ("AMOUNT", "DAYS", "PERCENT", "RATIO", "TIMES", "WORDS")
_WORD_DEADLINE = re.compile(
    r"\b(?:within|not\s+later\s+than|no\s+later\s+than|at\s+least|not\s+less\s+than|not\s+more\s+than)\s+"
    r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fourteen|fifteen|twenty|thirty|forty|"
    r"forty-five|sixty|ninety|one\s+hundred(?:\s+and)?\s+\w+)\s+(?:\(\d+\)\s+)?(?:business\s+|banking\s+|calendar\s+)?"
    r"(?:days?|months?|weeks?|years?)\b",
    re.I,
)


def _hold_uncaptured_values(out: list[dict], by_sid: dict) -> None:
    """A clean row with no value whose own cited sentence prints a governed figure that no row of the sentence stores
    ("Each requested Loan must be at least £100,000", U15; "fails to pay ... within three Business Days", NV5 8.01):
    the figure would be lost, so the row is held (VALUE_NOT_CAPTURED). A figure another row binds is not counted."""
    bound: dict[str, set[str]] = {}
    for it in out:
        if it.get("value_tag"):
            raw = str(it["value_tag"]).split(":", 1)[-1].rstrip(",.;: ")
            for sid in it.get("sentence_ids") or []:
                bound.setdefault(sid, set()).add(raw)
    for it in out:
        if it["state"] != "GROUNDED" or it.get("threshold") is not None or it.get("value_tag"):
            continue
        for sid in it.get("sentence_ids") or []:
            s = by_sid.get(sid)
            if s is None:
                continue
            # a figure the row's own R1-checked expression carries is captured there ("DSCR >= 1.25:1")
            taken = bound.get(sid, set()) | {
                format(Decimal(x.replace(",", "")).normalize(), "f")
                for x in _EXPR_NUM.findall(str(it.get("expr") or ""))
            }
            governed = any(
                n.value is not None
                and n.kind in _VALUE_KINDS
                and n.raw.rstrip(",.;: ") not in taken
                and format(n.value.normalize(), "f") not in taken
                and governs.governing(s.text, n.start, n.end).get("op")
                for n in getattr(s, "nums", None) or []
            )
            if governed or (_WORD_DEADLINE.search(s.text) and not taken):
                it["state"] = "NEEDS_CONFIRMATION"
                it["reasons"] = [*it["reasons"], "VALUE_NOT_CAPTURED"]
                break


def _hold_unbound_comparisons(out: list[dict]) -> None:
    """A comparison with no figure of its own ("Indebtedness in excess of the Threshold Amount", "Swingline Loans not
    exceeding the Swingline Sublimit") takes its limit from a defined term: the row is kept and held so a checker
    reads the definition (NV5 8.01: four cross-default / judgment / ERISA triggers were accepted with no value)."""
    for it in out:
        if (
            it.get("operator") in ("<", "<=", ">", ">=")
            and it.get("threshold") is None
            and not it.get("period_label")
            and it["state"] == "GROUNDED"
        ):
            it["state"] = "NEEDS_CONFIRMATION"
            it["reasons"] = [*it["reasons"], "THRESHOLD_BY_REFERENCE"]


def _hold_undated_schedule_rows(out: list[dict]) -> None:
    """Rows of one schedule (same clause, metric and comparison, two or more rows) that carry no period cannot be
    told apart: each is held for a check. NV5 live run 11 Dec 2026: the 2.07(a) instalment table came back as 24
    undated $1,875,000 / $2,812,500 rows and two were accepted on the wrong date (false passes)."""
    groups: dict = {}
    for it in out:
        if (
            it.get("threshold") is not None
            and it.get("clause")
            and (it.get("kind") == "FINANCIAL" or it.get("metric") == "REPAYMENT_INSTALMENT")
        ):
            groups.setdefault((it["clause"], it.get("metric"), it.get("operator")), []).append(it)
    for rows in groups.values():
        if len(rows) < 2:
            continue
        for it in rows:
            if not it.get("period_label") and it["state"] == "GROUNDED":
                it["state"] = "NEEDS_CONFIRMATION"
                it["reasons"] = [*it["reasons"], "SCHEDULE_ROW_WITHOUT_PERIOD"]


def merge_second(first: list[dict], second: list[dict]) -> list[dict]:
    """Second-reader items to add (review fix 1). A reader-2 item is a duplicate only when reader 1 has an item
    with the same cited sentences, kind, metric and threshold tag AND a similar summary. Two different duties
    from one sentence ("maintain DSCR >= 1.5 and ICR >= 2.5", or two restrictions) are both kept."""
    import difflib

    def key(i):
        return (frozenset(i.get("sentence_ids", [])), i.get("kind"), i.get("metric"), i.get("threshold_ref"))

    by_key: dict = {}
    for i in first:
        by_key.setdefault(key(i), []).append((i.get("summary") or "").lower())
    added = []
    for i in second:
        s = (i.get("summary") or "").lower()
        twins = by_key.get(key(i), [])
        if any(difflib.SequenceMatcher(None, s, t).ratio() >= 0.6 for t in twins):
            continue
        i["source"] = "SECOND_EXTRACTOR_ONLY"
        added.append(i)
    return added


def apply_currency(items: list[dict], tags: dict, cp_currency: str | None, defs: dict[str, str] | None = None) -> dict:
    """Currency rule (round 22 + V4 ambiguity fix): settle ambiguous symbols ('$', 'Rs.', '¥', 'Dollars', 'Rupees')
    against document definitions / nearby explicit ISO codes via numbers.amount_currency + settle_currency.

    - unambiguous or settled currency -> kept; flagged CURRENCY_DIFFERS_FROM_CP if it differs from the CP
    - unsettled ambiguous symbol      -> left None; flagged CURRENCY_AMBIGUOUS:<sym> and NEEDS_CONFIRMATION (never
                                         silently stamped USD/INR/JPY)
    - amount with no currency printed -> document's main currency, else the CP's; flagged CURRENCY_ASSUMED
    """
    from collections import Counter

    seen: Counter[str] = Counter()
    for t in tags.values():
        if t.kind not in ("AMOUNT", "WORDS"):
            continue
        raw_cur = numbers.amount_currency(t.raw, t.kind)
        cur, _ = numbers.settle_currency(raw_cur, t.raw, defs)
        if not cur and not raw_cur and t.unit and not str(t.unit).startswith("AMBIGUOUS:"):
            cur = t.unit
        if cur and not str(cur).startswith("AMBIGUOUS:"):
            seen[cur] += 1
    doc_main = seen.most_common(1)[0][0] if seen else None
    for it in items:
        ref = it.get("threshold_ref")
        t = tags.get(ref) if ref else None
        if t is None and it.get("threshold") is not None and it.get("quote"):
            # Fallback when threshold_ref was dropped or item came from a tagless path (e.g. "Absolute INR 5,000")
            q_tags = [x for x in numbers.tag_sentence("c", it["quote"], [0]) if x.kind in ("AMOUNT", "WORDS")]
            want = str(it["threshold"])
            t = next((x for x in q_tags if x.value is not None and str(x.value) == want), None)
        if t is None or t.kind not in ("AMOUNT", "WORDS", "NUMBER"):
            continue
        if t.kind == "NUMBER" and not it.get("metric"):
            continue
        if t.kind in ("AMOUNT", "WORDS"):
            raw_cur = numbers.amount_currency(t.raw, t.kind)
            cur, _ = numbers.settle_currency(raw_cur, it.get("quote", ""), defs)
            if raw_cur and raw_cur.startswith("AMBIGUOUS:") and cur is None:
                key = raw_cur.split(":", 1)[1]
                it["unit"] = None
                it["currency"] = None
                it["reasons"] = it["reasons"] + [f"CURRENCY_AMBIGUOUS:{key}"]
                it["state"] = "NEEDS_CONFIRMATION"
                continue
            resolved = cur or (t.unit if t.unit and not str(t.unit).startswith("AMBIGUOUS:") else None)
            if resolved:
                it["currency"] = resolved
                if cp_currency and resolved != cp_currency.upper():
                    it["reasons"] = it["reasons"] + ["CURRENCY_DIFFERS_FROM_CP"]
                continue
        if t.kind != "NUMBER" or any(
            str(m or "").endswith(("WORTH", "AMOUNT", "BALANCE", "INDEBTEDNESS"))
            for m in (it.get("metric"), it.get("metric_read"))
        ):  # the model's own name too: a canonical code must not lose an amount's currency check
            it["currency"] = doc_main or (cp_currency.upper() if cp_currency else None)
            it["reasons"] = it["reasons"] + ["CURRENCY_ASSUMED"]
            it["state"] = "NEEDS_CONFIRMATION"
    return {"document_main_currency": doc_main, "cp_currency": cp_currency, "currencies_seen": dict(seen)}


def link_definitions(items: list[dict], definitions: dict[str, list[str]], by_sid: dict) -> int:
    """Attach to each item the defined terms its text uses, with every amount, ratio or percentage stated
    in those definitions (round 22: the $250M "Material Acquisition" threshold lives in a definition, not
    in the covenant sentence). Deterministic: term match plus the definitions' own number tags."""
    terms = sorted(definitions, key=len, reverse=True)
    rx = {t: re.compile(r"\b" + re.escape(t) + r"s?\b") for t in terms}
    linked = 0
    for it in items:
        quote = it.get("quote", "")
        found = []
        for t in terms:
            if rx[t].search(quote):
                vals = [
                    {"tag": n.tag, "raw": n.raw, "value": str(n.value), "unit": n.unit, "sid": sid}
                    for sid in definitions[t]
                    for n in by_sid[sid].nums
                    if n.kind in ("AMOUNT", "RATIO", "TIMES", "PERCENT", "WORDS", "DAYS")
                ]
                found.append({"term": t, "definition_sids": definitions[t], "values": vals})
        if found:
            it["definitions_used"] = found
            linked += 1
    leverage_from_definitions(items, definitions, by_sid)
    basis_from_words(items, by_sid)
    return linked


# Net vs gross leverage (8 Dec 2026): the agreement's definition decides, not the covenant's name. GPTADJ rejected
# aed440m's "Borrower Leverage Ratio" as gross leverage: its Borrower Total Debt is "(d) deducting the aggregate amount
# of Cash and Cash Equivalent Investments" (p75). A deduction verb must govern "cash" ("taxes paid in cash" is not one)
_DEDUCT_CASH = re.compile(r"\b(?:deduct\w*|less|minus|net of|reduced by)\b[^.;:]{0,60}?\bcash\b", re.I)
_DEBT_TERM = re.compile(r"leverage|debt|indebtedness|borrowings", re.I)


def _definition_text(term: str, definitions: dict, order: list[str], starts: list[int], by_sid: dict) -> tuple:
    """The definition of `term`: from its own '"term" means' to the next definition (at most 8 sentences); sids."""
    sids = definitions.get(term) or []
    i = {s: k for k, s in enumerate(order)}.get(sids[0]) if sids else None
    if i is None:
        return "", []
    nxt = next((j for j in starts if j > i), len(order))
    span = order[i : min(nxt, i + 8)]
    text = " ".join(by_sid[s].text for s in span)
    at = re.search(r"[\"“]" + re.escape(term) + r"[\"”]\s+(?:means|shall mean)", text)
    return (text[at.start() :] if at else text), span


def leverage_from_definitions(items: list[dict], definitions: dict[str, list[str]], by_sid: dict) -> None:
    """A gross leverage item (TOTAL_DEBT_TO_EBITDA) whose leverage or debt term, or a debt term inside that term's
    definition, deducts cash is net leverage (NET_LEVERAGE), with the definition cited. The terms are looked for in the
    item's quote and in the sentences of its own clause (a step-down row quotes only its date and ratio)."""
    lev = [it for it in items if it.get("metric") == "TOTAL_DEBT_TO_EBITDA"]
    if not lev or not definitions:
        return
    order = list(by_sid)
    pos = {s: k for k, s in enumerate(order)}
    starts = sorted(pos[v[0]] for v in definitions.values() if v and v[0] in pos)
    debt_terms = sorted((t for t in definitions if _DEBT_TERM.search(t)), key=len, reverse=True)
    rx = {t: re.compile(r"\b" + re.escape(t) + r"s?\b") for t in debt_terms}
    clause_text: dict[str, str] = {}
    for s in by_sid.values():
        clause_text[s.clause_id] = clause_text.get(s.clause_id, "") + " " + s.text
    for it in lev:
        clauses = {by_sid[s].clause_id for s in it.get("sentence_ids") or [] if s in by_sid}
        pool = " ".join([it.get("quote", ""), *(clause_text.get(c, "") for c in clauses)])
        for t in [t for t in debt_terms if rx[t].search(pool)]:
            text, span = _definition_text(t, definitions, order, starts, by_sid)
            inner = [u for u in debt_terms if u != t and rx[u].search(text)]
            for name, (body, sids) in [(t, (text, span))] + [
                (u, _definition_text(u, definitions, order, starts, by_sid)) for u in inner
            ]:
                hit = _DEDUCT_CASH.search(body)
                if hit:
                    sid = next((s for s in sids if hit.group(0)[:20] in by_sid[s].text), sids[0] if sids else "")
                    it["metric"] = "NET_LEVERAGE"
                    it["reasons"] = [*it.get("reasons", []), f"METRIC_FROM_DEFINITION:NET_LEVERAGE|{name}|{sid}"]
                    break
            if it["metric"] == "NET_LEVERAGE":
                break


def settle_ledger(ledger: list[dict], items: list[dict], excluded: dict[str, str]) -> dict:
    covered = {sid for it in items for sid in it.get("sentence_ids", [])}
    rows = {"COVERED": 0, "EXCLUDED": 0, "UNEXPLAINED": 0}
    unexplained = []
    for c in ledger:
        if c["sid"] in covered:
            rows["COVERED"] += 1
        elif c["sid"] in excluded:
            rows["EXCLUDED"] += 1
        else:
            rows["UNEXPLAINED"] += 1
            unexplained.append(c["sid"])
    return {"counts": rows, "unexplained": unexplained}


UNBOUND_FIGURE = "COMPARISON_FIGURE_NOT_BOUND"


def count_check(instant: list[dict], items: list[dict], excluded: dict[str, str] | None = None) -> dict:
    """D50: every instant numeric candidate must be covered by a confirmed item or explained."""
    # Stage 3: a fact sent to review with its number (HKEX 2023 23.24 "exceeds US$10,000,000": the model's ">" against
    # the governing "<=") covers its sentence: it is visible, and as critical evidence it blocks eligibility until a
    # checker confirms it (reconcile GATE_NEEDS_CONFIRMATION); the whole job is not made incomplete for it
    # SIM-047 follow-up: a comparison held because its own printed figure is unbound names that figure in its reason;
    # it is visible and critical (reconcile.critical), so it covers its sentence instead of voiding the whole job
    covered = {
        sid
        for it in items
        if (
            it["state"] in ("GROUNDED", "VERIFIED")
            and (
                it.get("threshold") is not None
                or it.get("deadline") is not None
                or bool(it.get("value_tag"))
                or bool(it.get("deadline_ref"))
            )
        )
        or (
            it["state"] == "NEEDS_CONFIRMATION"
            and (
                it.get("threshold") is not None
                or it.get("deadline") is not None
                or bool(it.get("value_tag"))
                or bool(it.get("deadline_ref"))
                or any(r.startswith(UNBOUND_FIGURE) for r in it.get("reasons") or [])
            )
        )
        for sid in it.get("sentence_ids", [])
    }
    explained = set(excluded or {})
    gaps = [c for c in instant if c["sid"] not in covered and c["sid"] not in explained]
    return {"instant": len(instant), "gaps": len(gaps), "gap_sids": [g["sid"] for g in gaps], "clear": not gaps}


# Covenant basis from its own words (8 Dec 2026): NV5 Amendment No. 1 7.11(a) restates the "Consolidated Leverage
# Ratio", yet its facts stated no basis, so an adjudicated CONSOLIDATED identity could not be verified. "consolidated"
# as a word names the basis; the verb ("merge or consolidate with") does not; two bases in one text give none
_BASIS_WORDS = (
    (re.compile(r"\bconsolidated\b(?!\s+(?:with|into)\b)", re.I), "CONSOLIDATED"),
    (re.compile(r"\bstand-?alone\b|\bunconsolidated\b|\bseparate financial statements\b", re.I), "STANDALONE"),
)


def covenant_basis(text: str) -> tuple[str, str] | None:
    """(basis, the words that state it) when the text names exactly one reporting basis, else None."""
    found = {b: m.group(0) for rx, b in _BASIS_WORDS if (m := rx.search(text or ""))}
    return next(iter(found.items())) if len(found) == 1 else None


def basis_from_words(items: list[dict], by_sid: dict) -> None:
    """A ratio or statement covenant cites the basis its own quote states, else the basis its clause states
    (BASIS_FROM_SOURCE:<basis>:p<n>:<words>, the form certificates use). Nothing is assumed when neither says."""
    from dps.extraction.financials import is_statement_metric

    by_clause: dict[str, list] = {}
    for s in by_sid.values():
        by_clause.setdefault(s.clause_id, []).append(s)
    for it in items:
        if not is_statement_metric(it.get("metric")) or any(
            str(r).startswith("BASIS_FROM_SOURCE:") for r in it.get("reasons") or []
        ):
            continue
        hit = covenant_basis(it.get("quote", ""))
        page = (it.get("pages") or [it.get("page")])[0]
        if hit is None:
            clauses = {by_sid[x].clause_id for x in it.get("sentence_ids") or [] if x in by_sid}
            sents = [s for c in clauses for s in by_clause.get(c, [])]
            hit = covenant_basis(" ".join(s.text for s in sents))
            page = next((s.page for s in sents if hit and hit[1] in s.text), page)
        if hit:
            it["reasons"] = [*it.get("reasons", []), f"BASIS_FROM_SOURCE:{hit[0]}:p{page}:{hit[1].replace(':', ' ')}"]
