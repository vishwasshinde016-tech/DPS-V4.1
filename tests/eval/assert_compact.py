"""Promptfoo Python assertion validating real DPS V3 wire.decode_rows, wire.to_items, and gates.apply."""

from __future__ import annotations

from dps.export import wire
from dps.parsing import structure
from dps.rules import gates
from dps.values import numbers


def get_assert(output: str, context: dict) -> dict:
    vars_dict = (context or {}).get("vars") or {}
    fmt = vars_dict.get("fmt", "compact_tuple")
    sids_raw: list[str] = list(vars_dict.get("texts") or [])
    if isinstance(sids_raw, str):
        import json

        sids_raw = json.loads(sids_raw)

    sents = {}
    sid_list = []
    counter = [0]
    for idx, txt in enumerate(sids_raw):
        sid = f"P010-S{idx + 1:03d}"
        tags = numbers.tag_sentence(sid, txt, counter)
        s = structure.Sentence(sid=sid, page=10, text=txt, clause_id=vars_dict.get("clause", "7.01"), nums=tags)
        sents[sid] = s
        sid_list.append(sid)

    decoded = wire.decode_rows(output, len(sid_list), fmt)
    if decoded.errors:
        return {"pass": False, "score": 0.0, "reason": f"wire decode errors: {decoded.errors}"}
    if decoded.missing_sids:
        return {"pass": False, "score": 0.0, "reason": f"G4 missing_sids: {decoded.missing_sids}"}

    internal = wire.to_items(decoded, sid_list, sents)
    tags_map = {t.tag: t for s in sents.values() for t in s.nums}
    gated = gates.apply(internal["items"], sents, tags_map)

    want_kind = vars_dict.get("expect_kind")
    want_state = vars_dict.get("expect_state")
    want_reason = vars_dict.get("expect_reason")

    if want_kind == "NOT_OBLIGATION":
        if gated:
            return {"pass": False, "score": 0.0, "reason": f"expected 0 items, got {len(gated)}"}
        if not internal["not_obligations"] or internal["not_obligations"][0]["reason"] != want_reason:
            return {"pass": False, "score": 0.0, "reason": f"unexpected not_obligations: {internal['not_obligations']}"}
        return {"pass": True, "score": 1.0, "reason": "ok"}

    if not gated:
        return {"pass": False, "score": 0.0, "reason": f"no gated rows emitted (internal={internal})"}
    row = gated[0]
    if want_kind and row.get("kind") != want_kind:
        return {"pass": False, "score": 0.0, "reason": f"kind {row.get('kind')} != {want_kind}"}
    if want_state and row.get("state") != want_state:
        return {"pass": False, "score": 0.0, "reason": f"state {row.get('state')} != {want_state}"}
    if want_reason and want_reason not in (row.get("reasons") or []):
        return {"pass": False, "score": 0.0, "reason": f"missing reason {want_reason!r} in {row.get('reasons')}"}
    return {"pass": True, "score": 1.0, "reason": "ok"}
