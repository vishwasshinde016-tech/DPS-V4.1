"""Pack planner (Part 7.1, D22): split at clause boundaries, at most N expected items per pack,
token budget per pack, gate G1 (every operative sentence in a pack)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

N_PACK_ITEMS = 15  # measured 2026-12-01: ~1.4 s per item written; 47 items took 73 s
N_PACK_SENTENCES = 30  # tuning (2026-12-01): list-heavy clauses yield ~3-4 items per ledger candidate,
# so the ledger estimate alone let one pack write 66 items in 72 s
B_PACK_TOKENS = 40_000
B_PACK_OUTPUT_TOKENS = 2_800  # hard output guardrail well below WIRE_MAX_TOKENS so dense tables cannot truncate


def _est_output_tokens(sids: list[str], by_sid: dict, expected_items: float) -> int:
    """Conservative upper-bound estimate of LLM output tokens for a pack's sentences."""
    num_budget = sum(min(1800, max(15, len(getattr(by_sid[s], "nums", ())) * 45 + 15)) for s in sids)
    return num_budget + int(round(expected_items * 110))


@dataclass
class Pack:
    pack_id: str
    clauses: list[str] = field(default_factory=list)
    sids: list[str] = field(default_factory=list)
    expected_items: float = 0.0
    tokens: int = 0
    hint: str = ""  # V3 8.3: an "N-first" line for representations, closing mechanics or definitions text
    n_first_only: bool = False  # every clause of the pack is representations, closing mechanics or definitions


def _content(sids, by_sid) -> int:
    """Sentences that can carry an obligation (4+ words); list markers like '1.' or '(a)' do not count."""
    return sum(1 for sid in sids if _FOUR_WORDS.match(by_sid[sid].text))


_FOUR_WORDS = re.compile(r"\s*\S+\s+\S+\s+\S+\s+\S")  # len(text.split()) >= 4, without splitting a long text


# a sentence that opens a sub-clause: "(b) ...", "b. ...", "(iii) ...". A clause too big for one pack is cut only
# before one of these, so a sub-clause, its list items and its provisos ("; provided that ...") stay in one pack
_SUB_START = re.compile(r"^\s*(?:\([a-z]{1,3}\)|\([ivx]+\)|[a-z]\.)\s")


def _split_clause(sids, by_sid, per_item: float) -> list[list[str]]:
    """A clause's sentences as parts that each fit one pack. Every part after the first is sent with the clause's
    first sentence (its lead-in), so that sentence counts against each later part's caps. A part is cut at the last
    sub-clause start that fits, else at the sentence that would overflow. A single sentence over a cap is its own
    part (the only case a pack can exceed a cap)."""

    def fits(part, lead):
        whole = ([sids[0]] if lead else []) + part
        return (
            _content(whole, by_sid) <= N_PACK_SENTENCES
            and per_item * len(whole) <= N_PACK_ITEMS
            and sum(len(by_sid[x].text) for x in whole) // 4 <= B_PACK_TOKENS
            and (len(whole) <= 1 or _est_output_tokens(whole, by_sid, per_item * len(whole)) <= B_PACK_OUTPUT_TOKENS)
        )

    parts: list[list[str]] = []
    buf: list[str] = []
    for sid in sids:
        if buf and not fits(buf + [sid], bool(parts)):
            cut = next((j for j in range(len(buf) - 1, 0, -1) if _SUB_START.match(by_sid[buf[j]].text)), len(buf))
            parts.append(buf[:cut])
            buf = buf[cut:]
            if buf and not fits(buf + [sid], True):
                parts.append(buf)
                buf = []
        buf.append(sid)
    if buf or not parts:
        parts.append(buf)
    return parts


def plan(sentences, docmap, ledger, pruned: dict[str, str] | None = None) -> tuple[list[Pack], dict]:
    """Packs of whole clauses in document order, and the G1 accounting. `pruned` ({sid: reason}, from
    structure.prune_regions) is left out of the packs; every sentence is then in a pack, an execution line outside
    every pack, or pruned with a reason, and in only one of them (V3 8.2: packed + execution + pruned == all)."""
    from dps.parsing import structure

    pruned = pruned or {}
    cand_per_clause: dict[str, int] = {}
    for c in ledger:
        cand_per_clause[c["clause"]] = cand_per_clause.get(c["clause"], 0) + 1
    by_sid = {s.sid: s for s in sentences}
    kinds = structure.n_first_sections(sentences, docmap)
    packs: list[Pack] = []
    cur = Pack("pack-01")
    for clause, info in docmap.clauses.items():
        if info["region"] == "EXECUTION":
            continue
        sids = [x for x in info["sentences"] if x not in pruned]
        if not sids:
            continue
        exp = cand_per_clause.get(clause, 0) * 1.3
        per_item = exp / len(sids)
        for k, part in enumerate(_split_clause(sids, by_sid, per_item)):
            if k > 0:
                part = [sids[0]] + part
            toks = sum(len(by_sid[sid].text) for sid in part) // 4
            pexp = per_item * len(part)
            cur_out = _est_output_tokens(cur.sids, by_sid, cur.expected_items)
            part_out = _est_output_tokens(part, by_sid, pexp)
            if cur.clauses and (
                cur.expected_items + pexp > N_PACK_ITEMS
                or _content(cur.sids, by_sid) + _content(part, by_sid) > N_PACK_SENTENCES
                or cur.tokens + toks > B_PACK_TOKENS
                or cur_out + part_out > B_PACK_OUTPUT_TOKENS
            ):
                packs.append(cur)
                cur = Pack(f"pack-{len(packs) + 1:02d}")
            cur.clauses.append(clause)
            cur.sids.extend(part)
            cur.expected_items += pexp
            cur.tokens += toks
    if cur.clauses:
        packs.append(cur)
    for p in packs:
        p.hint = _hint(p, kinds)
        p.n_first_only = bool(p.clauses) and all(c in kinds for c in p.clauses)
    # G1 coverage proof
    in_packs = {sid for p in packs for sid in p.sids}
    # an execution line inside a body clause stays in its clause's pack, as before V3; only those outside every pack
    # count as execution-skipped, so the three sets never overlap
    excluded = [s.sid for s in sentences if s.region == "EXECUTION" and s.sid not in in_packs]
    audited = [s.sid for s in sentences if s.sid in pruned]
    operative = [s.sid for s in sentences if s.region != "EXECUTION" and s.sid not in pruned]
    missing = [sid for sid in operative if sid not in in_packs]
    overlap = sorted(in_packs & (set(excluded) | set(audited)))
    conserved = len(in_packs) + len(excluded) + len(audited) == len(sentences) and not overlap
    g1 = {
        "operative_sentences": len(operative),
        "in_packs": len(in_packs),
        "missing": missing,
        "excluded_non_operative": len(excluded),
        "pruned_audited": len(audited),
        "overlap": overlap,
        "pass": not missing and conserved,
    }
    return packs, g1


_N_FIRST_LABEL = {"REPS": "representations and warranties", "CLOSING": "closing mechanics / conditions",
                  "DEFINITIONS": "definitions"}  # fmt: skip


def _hint(pack: Pack, kinds: dict[str, str]) -> str:
    """V3 8.3: the "N-first" line for a pack holding representations, closing mechanics or definitions text."""
    found = sorted({kinds[c] for c in pack.clauses if c in kinds})
    if not found:
        return ""
    names = " and ".join(_N_FIRST_LABEL[k] for k in found)
    return (
        f"⟦hint⟧ Mostly {names} text: settle each sentence that only states, defines or conditions with a one-line "
        "not-obligation entry first; still extract any sentence that binds the obligor or sets a level, limit or date."
    )


def dispatch_order(packs: list[Pack], by_sid, ledger) -> list[Pack]:
    """Packs in the order to send them: the most numbers and ledger candidates first (SIM-008).

    With more packs than workers, a pack planned late waits for a free worker. AED's SCHEDULE 6 pack (171 numbers, no
    ledger candidate) was planned last, waited 16-40 s and then took 38-64 s, so it decided the stage time. A pack's
    numbers and candidates are a cheap estimate of how much the model writes; the sort is stable, so ties keep the plan
    order."""
    cands: dict[str, int] = {}
    for c in ledger:
        cands[c["sid"]] = cands.get(c["sid"], 0) + 1
    return sorted(packs, key=lambda p: -sum(len(by_sid[x].nums) + cands.get(x, 0) for x in p.sids))


N_RESIDUAL_SENTENCES = 4  # SIM-009: one call for 14-17 AED sentences wrote 8-11 facts in 26-48 s


def residual_packs(residual_sids: list[str], lead_of: dict) -> list[tuple[Pack, list[str]]]:
    """The second pass as small packs sent in parallel: (pack, the sentences it must explain).

    Sentences under the same lead-in stay together, and every pack repeats the lead-in before them, so a list item is
    read with its duty. A pack holds at most N_RESIDUAL_SENTENCES sentences to explain."""
    groups: dict[str, list[str]] = {}
    for sid in residual_sids:
        groups.setdefault(lead_of.get(sid) or sid, []).append(sid)
    out: list[tuple[Pack, list[str]]] = []
    targets: list[str] = []
    for group in groups.values():
        for k in range(0, len(group), N_RESIDUAL_SENTENCES):
            part = group[k : k + N_RESIDUAL_SENTENCES]
            if len(targets) + len(part) > N_RESIDUAL_SENTENCES:
                out.append(_residual_pack(len(out), targets, lead_of))
                targets = []
            targets = targets + part
    if targets:
        out.append(_residual_pack(len(out), targets, lead_of))
    return out


def _residual_pack(n: int, targets: list[str], lead_of: dict) -> tuple[Pack, list[str]]:
    sids: list[str] = []
    for sid in targets:
        for x in (lead_of.get(sid), sid):
            if x and x not in sids:
                sids.append(x)
    return Pack(f"residual-{n + 1:02d}", sids=sids), targets


def render_pack(pack: Pack, by_sid) -> str:
    """Pack body for the model: every sentence and number carries its id (D57, D58)."""
    lines = [pack.hint] if pack.hint else []
    for sid in pack.sids:
        s = by_sid[sid]
        text = s.text
        for n in sorted(s.nums, key=lambda x: x.start, reverse=True):
            text = text[: n.start] + f"⟦{n.tag}⟧" + text[n.start :]
        lines.append(f"⟦s:{sid}⟧ {text}")
    return "\n".join(lines)
