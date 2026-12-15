"""Thresholds the agreement states by their inverse (Part 45.4.3 open evidence, AED 440m 24.5.5 and NV5 7.11(b)).

Two forms, each recognised only where the text shows it, with the governing text kept as a second source link:

- prohibition lead-in: an article opens "no Loan Party shall, nor shall it permit any Subsidiary to, directly or
  indirectly:" and its item says "Permit the Consolidated Fixed Charge Coverage Ratio ... to be less than 1.20 to 1.00".
  The covenant is the opposite of the prohibited state: "less than X" prohibited -> `>= X`; "greater than X" or
  "exceed X" prohibited -> `<= X`. X itself is allowed (the prohibition is strict), so the operator includes it.
- shared exemption: "No Event of Default will occur under this Clause 24.5 if the aggregate amount ... falling within
  sub-Clauses 24.5.1 to 24.5.4 is less than AED7,500,000". Below the amount there is no Event of Default; at or above
  it (`>= amount`) the underlying condition of 24.5.1-24.5.4 must still occur. The amount alone is never a default.

- list lead-in (lane B): "account for at least (i) 90% of the total assets ... and (ii) 90% of the revenue" (NV5
  6.12(b), pp98-100). The comparison printed before "(i)" governs (ii), whose own page does not print it.

Anything else (no lead-in found, a lead-in of another article, both directions in one item, an exception in the item,
a value that is not in the governing sentence) returns None and the operator gate keeps the fact blocked.
"""

from __future__ import annotations

import re

_ROMAN = {1: "I", 2: "II", 3: "III", 4: "IV", 5: "V", 6: "VI", 7: "VII", 8: "VIII", 9: "IX", 10: "X", 11: "XI"}
_ROMAN.update({12: "XII", 13: "XIII", 14: "XIV", 15: "XV"})
_PERMIT = re.compile(
    r"^\s*(?:\(?[a-z0-9]{1,3}[.)]\s+)?Permit\b[^.;]*?\bto (?:be )?(?P<dir>less than|greater than|exceed)\b", re.I
)
_BOTH = re.compile(r"\bless than\b.*\b(?:greater than|exceed)|\b(?:greater than|exceed)\b.*\bless than\b", re.I)
_CARVE_OUT = re.compile(r"\b(?:except|unless|other than|provided that)\b", re.I)
_PROHIBITION = re.compile(r"\b(?:no [A-Z][\w ]{0,30}? shall|shall not|will not|may not)\b[^.]{0,80}?\bpermit\b", re.I)
_EXEMPT = re.compile(
    r"\bNo Event of Default (?:will|shall) occur under (?:this )?Clause (?P<clause>\d+(?:\.\d+)*)"
    r" if the aggregate amount\b[^.]*?\b(?:falling within|referred to in) (?:sub-?)?Clauses?"
    r" (?P<a>\d+(?:\.\d+)+) to (?P<b>\d+(?:\.\d+)+) is less than\b",
    re.I,
)
_NUMBERED = re.compile(r"^\s*(\d+(?:\.\d+)+)\s")


def _clause(s) -> str:
    m = _NUMBERED.match(s.text)
    return m.group(1) if m else (s.clause_id or "")


def _in_range(clause: str, a: str, b: str) -> bool:
    """24.5.3 is in 24.5.1 to 24.5.4: same parent, last number between."""
    pa, pb, pc = a.rsplit(".", 1), b.rsplit(".", 1), clause.rsplit(".", 1)
    if len(pc) != 2 or pa[0] != pb[0] or pc[0] != pa[0] or not pc[1].isdigit():
        return False
    return int(pa[1]) <= int(pc[1]) <= int(pb[1])


def _link(kind: str, clause: str, s, phrase: str) -> str:
    return f"LINKED_SOURCE:{kind}|{clause}|p{s.page}|{s.sid}|{phrase[:80]}"


def _lead_in(order: list[str], by_sid: dict, start: int, article: int):
    """Walk back to the nearest article heading. It must be the item's own article and state the prohibition."""
    for k in range(start - 1, -1, -1):
        s = by_sid[order[k]]
        if (s.clause_id or "").upper().startswith("ARTICLE") or s.text.upper().startswith("ARTICLE "):
            want = f"ARTICLE {_ROMAN.get(article, '')}"
            head = s.text.upper()
            if not _ROMAN.get(article) or not re.match(rf"{want}\b", head):
                return None
            m = _PROHIBITION.search(s.text)
            return (s, m.group(0), want) if m and s.text.rstrip().endswith((":", "to,")) else None
    return None


def implied_operator(it: dict, sids: list[str], by_sid: dict, tags: dict) -> dict | None:
    """The operator an item's wording implies through a lead-in or an exemption, with its reasons and links."""
    tag = tags.get(it.get("threshold_ref") or "")
    order = list(by_sid)
    pos = {sid: i for i, sid in enumerate(order)}
    for sid in sids:
        s = by_sid[sid]
        m = _EXEMPT.search(s.text)
        if m and tag is not None and tag.sentence_id == sid and tag.kind in ("AMOUNT", "WORDS"):
            k = s.text.find(tag.raw, m.end())
            if k < 0 or k - m.end() > 3:
                return None  # the amount must be the one right after "is less than"
            own = _clause(by_sid[sids[0]])
            a, b, ex = m["a"], m["b"], _clause(s)
            if own != ex and not _in_range(own, a, b):
                return None
            applies = f"{a}-{b}"
            return {
                "op": ">=",
                "reasons": [
                    "OPERATOR_FROM:EXEMPTION:>=",
                    f"EXEMPTION_BELOW:{tag.raw}",
                    f"APPLIES_TO:{applies}",
                    f"CONDITION_ALSO_REQUIRED:{own if own != ex else applies}",
                    _link("EXEMPTION", ex, s, s.text[m.start() : m.start() + 60]),
                ],
            }
    for sid in sids:
        s = by_sid[sid]
        m = _PERMIT.search(s.text)
        if not m:
            continue
        if _BOTH.search(s.text) or _CARVE_OUT.search(s.text):
            return None
        if tag is not None:  # the value is in the item, or in the line right after "opposite such period:"
            nxt = order[pos[sid] + 1] if pos[sid] + 1 < len(order) else None
            if tag.sentence_id != sid and not (s.text.rstrip().endswith(":") and tag.sentence_id == nxt):
                return None
        own = _clause(by_sid[sids[0]])
        if not re.match(r"^\d+\.", own):
            return None
        found = _lead_in(order, by_sid, pos[sid], int(own.split(".")[0]))
        if not found:
            return None
        head, phrase, article_name = found
        op = ">=" if m["dir"].lower() == "less than" else "<="
        return {
            "op": op,
            "reasons": [
                f"OPERATOR_FROM:PROHIBITION_LEAD_IN:{op}",
                f"PROHIBITED:{m['dir'].lower()}",
                _link("PROHIBITION_LEAD_IN", article_name, head, phrase),
            ],
        }
    return list_lead_in(it, sids, by_sid, tags)


_LIST_OP = re.compile(
    r"\b(?P<w>at\s+least|not\s+less\s+than|no\s+less\s+than|at\s+most|not\s+more\s+than|no\s+more\s+than)\s*$", re.I
)
# any comparison between the list's first item and this one: it could govern this item instead of the lead-in
_ANY_COMPARISON = re.compile(
    r"\b(?:at\s+least|at\s+most|(?:not|no)\s+(?:less|more|greater|fewer)\s+than|less\s+than|more\s+than|greater\s+than|"
    r"exceed\w*|minimum|maximum|up\s+to|below|above)\b",
    re.I,
)
_ROMAN_VALUE = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10}
_ROMAN_OF = {v: k for k, v in _ROMAN_VALUE.items()}


def list_lead_in(it: dict, sids: list[str], by_sid: dict, tags: dict) -> dict | None:
    """Lane B: one comparison printed before an inline list governs every item of the list. NV5 6.12(b): "... account
    for at least (i) 90% of the total assets ... (p98) ... and (ii) 90% of the revenue ..." (p100). The "at least"
    for (ii) is on another page, so (ii)'s own phrase cannot show it. Its operator comes from the lead-in, which is
    kept as a linked source. reconcile checks that source in the parser text of its own page.

    The item's value must sit right after a roman label (ii) or later. The cited text before it must hold "(i)"
    right after the comparison words, then every label between in order. The label must follow "and" (both
    conditions hold, not either). No other comparison may be printed between "(i)" and the item. Anything else
    returns None, and the item stays in review."""
    tag = tags.get(it.get("threshold_ref") or "")
    if tag is None or tag.sentence_id not in sids:
        return None
    joined, spans = "", []  # (start, sentence) of each cited sentence in the joined text
    for sid in sids:
        spans.append((len(joined), by_sid[sid]))
        joined += by_sid[sid].text + " "
    at = next(k for k, s in spans if s.sid == tag.sentence_id) + tag.start
    own = re.search(r"\(([ivx]{1,4})\)\s*$", joined[max(0, at - 8) : at])
    if not own or _ROMAN_VALUE.get(own.group(1), 0) < 2:
        return None
    label_at = at - len(own.group(0))
    k = _ROMAN_VALUE[own.group(1)]
    led = [m for m in re.finditer(r"\(i\)", joined[:label_at])]
    firsts = [m for m in led if _LIST_OP.search(joined[max(0, m.start() - 40) : m.start()])]
    if not firsts:
        return None
    first = firsts[-1]
    between = joined[first.end() : label_at]
    pos = 0
    for n in range(2, k):  # every label between (i) and this one, in order
        found = between.find(f"({_ROMAN_OF[n]})", pos)
        if found < 0:
            return None
        pos = found + 1
    if _ANY_COMPARISON.search(between) or not re.search(r"\band\s*$", between):
        return None
    word = _LIST_OP.search(joined[max(0, first.start() - 40) : first.start()])
    op = "<=" if re.match(r"at\s+most|(?:not|no)\s+more", word["w"], re.I) else ">="
    start = max(0, first.start() - 40) + word.start("w")
    head = next(s for k0, s in reversed(spans) if k0 <= start)
    clause = _clause(by_sid[sids[0]])
    phrase = " ".join(joined[start : start + 120].split())
    return {
        "op": op,
        "reasons": [
            f"OPERATOR_FROM:LIST_LEAD_IN:{op}",
            f"LIST_ITEM:({own.group(1)}) of a list led by '{' '.join(word['w'].split())} (i)' on p{head.page}",
            _link("LIST_LEAD_IN", clause, head, phrase),
        ],
    }
