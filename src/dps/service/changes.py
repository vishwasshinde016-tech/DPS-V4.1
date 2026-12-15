"""Amendment change set (workflow AMENDMENT).

DPS only extracts (meetings 9-10 Dec 2026): it has no access to the CP's approved covenants. Each change the
amendment states (amend/restate, replace words, insert, delete, waive, a restated financial threshold) is written as
found, with its target section, wording, effective date, page and sentence; CTS matches it to the covenant it acts on.
"""

from __future__ import annotations

import json
import re

from dps.extraction.amendments import Change, norm_ref


def _flat(s: str | None) -> str:
    return " ".join((s or "").lower().split())


_ADMIN_TARGET = re.compile(
    r"\b(?:applicable\s+rate|fee\s+letter|lending\s+office|administrative\s+agent|withholding|tax(?:es)?|"
    r"notice|assignment|counterparts?|l/c\s+fee|eurodollar|base\s+rate)\b",
    re.I,
)
_COV_SIGNAL = re.compile(
    r"\b(?:covenants?|leverage|interest\s+cover|dscr|icr|ebitda|net\s+worth|events?\s+of\s+default|"
    r"negative\s+pledge|permitted\s+(?:indebtedness|debt|liens?|disposals?|acquisitions?|investments?)|"
    r"restricted\s+payments?|shall\s+not\s+(?:exceed|permit|incur|create)|financial\s+statements?)\b",
    re.I,
)


def _enclosing(it: dict, changes: list[Change]) -> tuple[Change | None, int]:
    """The amendment instruction whose restated text contains this row (NV5 Amendment No. 1: the six leverage rows
    sit inside '(g) Section 7.11(a) ... is hereby amended and restated'), and how many instructions contain it."""
    q = _flat(it.get("quote"))
    if len(q) < 12:
        return None, 0
    hits = [c for c in changes if c.op in ("AMEND_RESTATE", "INSERT") and q in _flat(c.new_text)]
    return (hits[0] if len(hits) == 1 else None), len(hits)


def change_items(
    changes: list[Change],
    items: list[dict],
    effective: str | None,
    date_source: str,
) -> list[dict]:
    """Change items (fact_kind 'change') ready for the fact writer."""
    out = []
    for c in changes:
        t = norm_ref(c.target)
        reasons = [date_source] + c.reasons
        if c.op == "CONDITION":  # batch 4e: an event that ends a waiver; shown for review, never applied by DPS
            terms = c.terms or {}
            out.append(
                {
                    "kind": "CHANGE",
                    "clause": c.target[:64],
                    "summary": json.dumps({"op": "CONDITION", "target": c.target, **terms}, ensure_ascii=False),
                    "quote": c.quote,
                    "page": c.page,
                    "effective_from": effective,
                    "effective_to": terms.get("date"),  # a dated event: when the waiver ends at the latest
                    "operator": terms.get("operator") if terms.get("kind") == "TRIGGER" else None,
                    "threshold": terms.get("amount"),
                    "currency": "USD" if terms.get("unit") == "USD" else None,
                    "unit": terms.get("unit"),
                    "state": "NEEDS_CONFIRMATION",
                    "reasons": reasons,
                    "change_op": "CONDITION",
                }
            )
            continue
        if c.op == "ACTIVATION":  # batch 4f: what must happen before the waiver takes effect; never bound or applied
            terms = c.terms or {}
            out.append(
                {
                    "kind": "CHANGE",
                    "clause": c.target[:64],
                    "summary": json.dumps({"op": "ACTIVATION", "target": c.target, **terms}, ensure_ascii=False),
                    "quote": c.quote,
                    "page": c.page,
                    "effective_from": effective,
                    "threshold": terms.get("amount"),  # a payment's printed amount (the fee), not a covenant limit
                    "currency": terms.get("currency"),
                    "state": "NEEDS_CONFIRMATION",
                    "reasons": reasons,
                    "change_op": "ACTIVATION",
                }
            )
            continue
        if c.op == "RENUMBER":  # structure only: the provisions it moves are changed elsewhere
            reasons.append("STRUCTURE_ONLY")
        elif c.op == "INSERT":
            reasons.append("NEW_PROVISION")
        elif c.op in ("REPLACE_WORDS", "AMEND_RESTATE"):
            body = f"{c.target} {c.old_words or ''} {c.new_words or ''} {c.new_text[:600]}"
            if _ADMIN_TARGET.search(c.target) and not _COV_SIGNAL.search(body):
                reasons.append("NON_COVENANT_ADMIN_EDIT")
        payload = {
            "op": c.op,
            "target": c.target,
            "target_norm": t,
            "old_words": c.old_words,
            "new_words": c.new_words,
            "where": c.where,
            "new_text": c.new_text[:1500],
        }
        _HOLD_CHANGE_REASONS = (
            "CHANGE_READ_BY_OCR",
            "NON_COVENANT_ADMIN_EDIT",
            "AMENDMENT_EXTRACTED_BY_MODEL",
            "AMENDMENT_TEXT_TRUNCATED",
            "SECTION_ID_UNVERIFIED",
            "EFFECTIVE_DATE_UNKNOWN",
            "AMENDMENT_OPS_NOT_READ",
            "AMENDMENT_OPS_PARTIAL",
        )
        out.append(
            {
                "kind": "CHANGE",
                "clause": c.target[:64],
                "summary": json.dumps(payload, ensure_ascii=False),
                "quote": c.quote,
                "page": c.page,
                "effective_from": effective,
                "as_of_date": c.period_end,  # WAIVE: the fiscal period whose breach is waived
                "state": (
                    "NEEDS_CONFIRMATION"
                    if any(r == p or r.startswith(f"{p}:") for r in reasons for p in _HOLD_CHANGE_REASONS)
                    else "GROUNDED"
                ),
                "reasons": reasons,
                "change_op": c.op,
            }
        )
    for it in items:  # a financial covenant restated in the amendment -> new threshold
        if it.get("kind") != "FINANCIAL" or not it.get("metric") or it.get("threshold") in (None, ""):
            continue
        metric = it["metric"]
        payload = {
            "op": "THRESHOLD",
            "metric": metric,
            "operator": it.get("operator"),
            "threshold": str(it.get("threshold")),
            "period_label": it.get("period_label"),
        }
        # the row's period flags travel with the change Spring applies: a start printed as a defined term ("Closing
        # Date through June 27, 2020", NV5 Amendment No. 1 7.11(a)) is only a proposal, the amendment's effective date,
        # until a reviewer confirms it
        period = [r for r in it.get("reasons") or [] if r in ("PERIOD_START_UNDATED", "PERIOD_END_UNDATED")]
        start = it.get("effective_from") or effective
        if "PERIOD_START_UNDATED" in period:
            period.append(f"EFFECTIVE_FROM_PROPOSED:{start}" if start else "EFFECTIVE_FROM_MISSING")
        op, _ = _enclosing(it, changes)
        out.append(
            {
                "kind": "CHANGE",
                # the clause the row restates in the amended agreement ('Section 7.11(a)'), not the amendment's own
                # section number ('1'); the row's own clause only when no instruction encloses it
                "clause": (op.target[:64] if op is not None else it.get("clause")),
                "metric": metric,
                "operator": it.get("operator"),
                "threshold": it.get("threshold"),
                "unit": it.get("unit"),
                "currency": it.get("currency"),
                "summary": json.dumps(payload),
                "quote": it.get("quote"),
                "page": it.get("page") or (it.get("pages") or [None])[0],  # the evidence page of the restated row
                "effective_from": start,
                "effective_to": it.get("effective_to"),
                "period_label": it.get("period_label"),
                "state": "NEEDS_CONFIRMATION" if period else "GROUNDED",
                "reasons": [date_source, *period]
                + [r for r in it.get("reasons") or [] if str(r).startswith("BASIS_FROM_SOURCE:")],
                "change_op": "THRESHOLD",
            }
        )
    return out
