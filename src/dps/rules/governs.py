"""Which comparison governs a cited value (SIM-001, docs/SIM-LOG.md).

The operator check used to accept a comparison phrase anywhere in the quote. NV5 run 5 accepted "leverage <= 0.25"
from "no greater than the lesser of (x) 3.75 to 1.00 and (y) 0.25 to 1.00 less than the then applicable maximum ...":
"<=" was supported by the word "maximum" after the value, and a sibling ">= 0.25" by "at least" 836 characters away.

`governing(text, start, end)` looks only at the words before the value in its own segment (since the last ";"):
- the nearest comparison phrase before it (negated forms first: "no greater than" is "<=", not ">"), close to the value
  (at most 12 words) with no other threshold-like number between, or introducing a table ("set out below ...:");
- a formula: the phrase is followed by "the lesser of" / "the greater of" before the value; the printed formula is
  returned whole so it can be kept with the fact;
- an offset: the value is followed by "less than the ..." / "more than the ..." (a difference from another quantity).
"""

from __future__ import annotations

import re

_CMP = re.compile(
    # review 9 Dec 2026: the inclusive forms come first, so "less than or equal to" is "<=", not "<"
    r"(?P<le>(?:less|lower|fewer) than or equal to|equal to or (?:less|lower|fewer) than"
    r"|not (?:to |be )?exceed(?:ing)?|not\b[^.;]{0,40}?\bexceed(?:ing)?|not (?:be )?(?:more|greater) than"
    r"|no (?:more|greater) than|not in excess of|maximum(?: of)?|up to|at most|within|(?:by )?(?:no|not) later than"
    r"|≤|<=)"
    r"|(?P<ge>(?:greater|more|higher) than or equal to|equal to or (?:greater|more|higher) than"
    r"|not (?:be )?(?:less|lower) than|no (?:less|lower) than|at least|minimum(?: of)?|not (?:fall |be )?below"
    r"|continues?\b[^.;]{0,60}?\bfor"
    r"|≥|>=)"
    r"|(?P<gt>more than|greater than|in excess of|exceed(?:s|ing)?\b)"
    r"|(?P<lt>less than|lower than|fewer than"
    # SIM-012: "the Guarantor ceases to legally and beneficially own one hundred per cent. (100%)" (AED 8.2.2(b)(i)):
    # the event is ownership below the stated share
    r"|ceases? to (?:\w+ ){0,4}?(?:own|hold))",
    re.I,
)
_SYM = {"le": "<=", "ge": ">=", "gt": ">", "lt": "<"}
_FORMULA = re.compile(r"\b(?:the\s+)?(?:lesser|greater|lower|higher|minimum|maximum)\s+of\b|\bmin(?:imum)?\s*\(", re.I)
_DIVISOR_BEFORE = re.compile(r"(?:/|÷|\bdivided\s+by|\bmultiplied\s+by)\s*$", re.I)
_THRESHOLDISH = re.compile(
    r"\d[\d,]*(?:\.\d+)?\s*(?::\s*1\b|to 1(?:\.0+)?\b|%|per cent)|(?:US\$|[$€£]|\b(?:USD|AED|INR|LKR|EUR|GBP))\s?\d",
    re.I,
)
_TABLE_INTRO = re.compile(r"(?:set (?:out|forth)|specified|opposite)[^:;]{0,160}:", re.I)
# an amount restated in words right after its figures: "INR 5,000 Crores (Indian Rupees Five Thousand Crores Only)"
_RESTATED = re.compile(
    r"(?:US\$|[$€£]|\b(?:USD|AED|INR|LKR|EUR|GBP))\s?[\d,.]+(?:\s*(?:crores?|lakhs?|million|billion))?\s*\(\s*$", re.I
)
# a strict comparison under a local prohibition states the forbidden state: "may not deliver a Utilisation Request if
# ... more than two (2) Loans would be outstanding" (AED 4.3) is "<= 2"
# "shall at no time be less than 1.20:1" is ">= 1.20"; "not greater than 3.0:1 nor less than 1.0:1" is ">= 1.0"
_NEGATION = re.compile(
    r"\b(?:may not|shall not|will not|must not|cannot|at no time|no \w+(?: \w+)? (?:shall|may|will))\b", re.I
)
_NOR = re.compile(r"\bnor\s+$", re.I)
_FLIP = {"gt": "<=", "lt": ">="}
_OFFSET = re.compile(r"\s*(?:to 1(?:\.0+)?\s*)?(?:less|more|greater) than the\b", re.I)
_NOTICE_AFTER = re.compile(
    r"\s*\)?\s*(?:business\s+|calendar\s+)?(?:days?|months?)'?\s*(?:'s\s+)?(?:prior|in advance|before)\b", re.I
)
_AFTER_EVENT = re.compile(
    r"\s*\)?\s*(?:business\s+|calendar\s+)?(?:days?|months?)\s+(?:after|following|from|of)\b", re.I
)
# suffix comparison right after a value: "45 per cent. or less", "1.25x or more", "3.0:1 or lower" (R-07 U15 5.5.5)
_SUFFIX_LE = re.compile(r"^\s*\.?\s*,?\s*or\s+(?:less|fewer|lower|below)\b", re.I)
_SUFFIX_GE = re.compile(r"^\s*\.?\s*,?\s*or\s+(?:more|greater|higher|above)\b", re.I)
_LATER = re.compile(r"(?:by )?(?:no|not) later than", re.I)
NEAR_WORDS = 12


def governing(text: str, start: int, end: int) -> dict:
    """{"op": the governing operator or None, "phrase", "formula": printed formula or None, "offset": bool}."""
    seg = text.rfind(";", 0, start) + 1
    before = text[seg:start]
    restated = _RESTATED.search(before)
    if restated:  # the words repeat the figures before them: the figures' place is the value's place
        before = before[: restated.start()]
    offset = bool(_OFFSET.match(text[end : end + 60]))
    after = text[end : end + 50]
    period = _NOTICE_AFTER.match(after) or _AFTER_EVENT.match(after)
    bare = list(_FORMULA.finditer(before))
    # Do not let a formula combinator ("the minimum of ...", "the maximum of ...") match standalone _CMP ge/le!
    found = [
        cm
        for cm in _CMP.finditer(before)
        if not any(b.start() <= cm.start() < b.end() or cm.start() <= b.start() < cm.end() for b in bare)
    ]
    if bare and (not found or found[-1].end() < bare[-1].start()) and len(before[bare[-1].end() :].split()) <= 30:
        # a formula with no comparison phrase of its own: "shall be the lower of: (i) ... fifty per cent. (50%)"
        stop = re.search(r"[;,]|\.\s", text[end:])
        formula = re.sub(r"\s+", " ", text[seg + bare[-1].start() : end + (stop.start() if stop else 120)]).strip()
        if not found:
            return {"op": None, "phrase": None, "formula": formula, "offset": offset}
    if not found or (period and not _CMP.search(before[-80:])):
        # a period whose comparison follows it: "thirty (30) days prior written notice" (at least: >=), "ten (10) days
        # from receipt", "fifteen (15) days after the date required" (by then: <=)
        if period:
            op = ">=" if _NOTICE_AFTER.match(after) else "<="
            return {"op": op, "phrase": period.group(0).strip(), "formula": None, "offset": offset}
        if m_suf := (_SUFFIX_LE.match(after) or _SUFFIX_GE.match(after)):
            op = "<=" if _SUFFIX_LE.match(after) else ">="
            return {"op": op, "phrase": m_suf.group(0).strip(), "formula": None, "offset": offset}
        return {"op": None, "phrase": None, "formula": None, "offset": offset}
    if _DIVISOR_BEFORE.search(before):
        ctx = " ".join(text[seg : min(len(text), end + 80)].split())
        return {"op": None, "phrase": None, "formula": f"DIVISOR_LEG:{ctx[:180]}", "offset": offset}
    m = found[-1]
    between = before[m.end() :]
    formula = None
    if _FORMULA.search(between):
        stop = re.search(r"[;,]|\.\s", text[end:])
        formula = re.sub(r"\s+", " ", text[seg + m.start() : end + (stop.start() if stop else 120)]).strip()
    near = len(between.split()) <= NEAR_WORDS and not _THRESHOLDISH.search(between)
    table = bool(_TABLE_INTRO.search(between))
    op = _SYM[m.lastgroup]
    if m.lastgroup in _FLIP and (_NEGATION.search(before[: m.start()]) or _NOR.search(before[: m.start()])):
        op = _FLIP[m.lastgroup]
    if op == "<=" and _LATER.fullmatch(m.group(0)) and _NOTICE_AFTER.match(after):
        # SIM-012: "not later than 11:00 a.m. five (5) Business Days prior to the date" (NV5 2.06(a), 2.05(a)): the
        # deadline is a date before the event, so the notice is given at least N days ahead: ">=", not "<="
        op = ">="
    return {
        "op": op if (near or table) else None,
        "phrase": m.group(0),
        "formula": formula,
        "offset": offset,
    }


def check(text: str, start: int, end: int, op: str) -> list[str]:
    """Blocking reasons for reading the value at text[start:end] with `op` ([] when the text supports it)."""
    g = governing(text, start, end)
    if g["formula"]:
        return [f"THRESHOLD_FORMULA:{g['formula'][:200]}"]
    if g["offset"]:
        return ["VALUE_IS_OFFSET"]
    return [] if g["op"] == op else [f"OPERATOR_NOT_GOVERNING_VALUE:{g['op'] or 'none'}"]


# ---------- batch 4d: a limit stated relative to another covenant's limit ----------
# NV5 1.01 "Permitted Acquisition" (o)(i): "the Consolidated Leverage Ratio shall be no greater than the lesser of (x)
# 3.75 to 1.00 and (y) 0.25 to 1.00 less than the then applicable maximum Consolidated Leverage Ratio pursuant to
# Section 7.11(a)". The 0.25 is a headroom below the 7.11(a) limit in force, never a limit on the ratio by itself (c5
# stored "CONSOLIDATED_LEVERAGE <= 0.25").
_LEG = re.compile(r"(?<![\w)])\((?:[a-z]|[ivx]{1,4})\)\s*")  # "(y) ", never the "(a)" of "7.11(a)"
_LEG_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?(?:\s*(?:to\s*1(?:\.0+)?|:\s*1(?:\.0+)?|%|per\s*cent\.?))?", re.I)
_OFFSET_OF = re.compile(
    r"^\s*(?P<dir>less|more|greater|lower|higher)\s+than\s+the\s+(?:then[- ])?(?:applicable\s+|then-applicable\s+)?"
    r"(?P<bound>maximum|minimum)\s+(?P<name>[A-Z][\w\-’' ]{2,80}?)\s+"
    r"(?:pursuant\s+to|under|set\s+forth\s+in|required\s+(?:by|under)|in)\s+"
    r"(?P<ref>(?:Section|Clause|Article|paragraph)\s+\d+(?:\.\d+)*(?:\([a-z0-9]+\))*)",
    re.I,
)


def relative_limit(text: str, start: int, end: int) -> dict | None:
    """The "<comparison> the lesser/greater of (x) A and (y) B less/more than the then applicable maximum/minimum
    <ratio> pursuant to <Section>" structure that holds the value at text[start:end], or None. Returns the comparison,
    the pick, each leg (its value; for an offset leg, its direction, the bound, the ratio's name and the reference) and
    the index of the leg holding the value."""
    seg = text.rfind(";", 0, start) + 1
    before = text[seg:start]
    pick = list(_FORMULA.finditer(before))
    if not pick:
        return None
    of = pick[-1]
    cmp_ = list(_CMP.finditer(before[: of.start()]))
    body_start = seg + of.end()
    stop = text.find(";", end)
    body = text[body_start : stop if stop != -1 else len(text)]
    marks = list(_LEG.finditer(body))
    if len(marks) < 2:
        return None
    legs = []
    for i, m in enumerate(marks[:2]):  # (x) and (y): the two operands of the pick
        lo = m.end()
        hi = marks[i + 1].start() if i + 1 < len(marks) else len(body)
        leg = body[lo:hi]
        n = _LEG_NUM.match(leg)
        if not n:
            return None
        off = _OFFSET_OF.match(leg[n.end() :])
        legs.append(
            {
                "start": body_start + lo,
                "end": body_start + lo + n.end(),
                "raw": n.group(0),
                "kind": "offset" if off else "fixed",
                **(
                    {
                        "direction": off.group("dir").lower(),
                        "bound": off.group("bound").lower(),
                        "name": " ".join(off.group("name").split()),
                        "ref": " ".join(off.group("ref").split()),
                    }
                    if off
                    else {}
                ),
            }
        )
    cited = next((i for i, x in enumerate(legs) if x["start"] <= start < x["end"]), None)
    if cited is None:
        return None
    return {
        "op": _SYM[cmp_[-1].lastgroup] if cmp_ else None,
        "pick": of.group(0).split()[1].lower(),
        "legs": [{k: v for k, v in x.items() if k not in ("start", "end")} for x in legs],
        "cited": cited,
    }


_LEG_SPLIT = re.compile(r"\((?:[a-z]|[ivx]{1,4})\)|\band\b|,(?!\d)", re.I)


def compound_limits(quote: str) -> list[dict]:
    """Model 'lower of / minimum of / min(...)' alternative limits as a list of structured legs (A-10)."""
    from dps.values import numbers

    m = _FORMULA.search(quote or "")
    if not m:
        return []
    tail = (quote or "")[m.end() :]
    stop = re.search(r";|\.(?:\s+(?=[A-Z][a-z])|\s*$)", tail)
    body = tail[: stop.start() if stop else 400]
    legs: list[dict] = []
    for part in _LEG_SPLIT.split(body):
        p = " ".join(part.split()).strip(" :;-)")
        if not p:
            continue
        tags = [t for t in numbers.tag_sentence("cl", p, [0]) if t.value is not None]
        if not tags and not re.search(r"\d|%", p):
            continue
        has_div = bool(re.search(r"(?:/|\bdivided\s+by\b)\s*\d+", p, re.I))
        t0 = tags[0] if tags else None
        legs.append(
            {
                "raw": p[:120],
                "value": None if (has_div or t0 is None) else str(t0.value),
                "unit": t0.unit if t0 else None,
                "kind": "formula" if has_div else (t0.kind if t0 else "formula"),
            }
        )
    return legs if len(legs) >= 2 else []


_MONTH = r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
_DATE_AFTER = re.compile(
    rf"\s*(?:st|nd|rd|th)?\s+(?:day of\s+)?{_MONTH}\b|:\d\d\b|\s*(?:a\.\s?m\.|p\.\s?m\.|o'clock)", re.I
)
_DATE_BEFORE = re.compile(rf"{_MONTH}\s+(?:\d{{1,2}},?\s+)?$", re.I)


def part_of_date_or_time(text: str, start: int, end: int) -> bool:
    """A bare number that is the day, the year or the hour of a date or time, not a quantity: "31 December", "December
    31, 2019", "11:00 a.m." (AED 20.6.1 / 20.10 stored "= 31"; NV5 6.01 "2019", 2.03 "11", 2.12 "2")."""
    return bool(_DATE_AFTER.match(text[end : end + 25]) or _DATE_BEFORE.search(text[max(0, start - 25) : start]))
