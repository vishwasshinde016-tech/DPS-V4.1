"""V3 Layer 2, P1 and P2: the planner over arbitrary streams of sections, regions, sub-clauses and sentence sizes."""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from dps.parsing import structure
from dps.pipeline import planner

_WORDS = ["the", "Borrower", "shall", "not", "permit", "Leverage", "provided", "that", "ratio", "exceed"]


@st.composite
def streams(draw):
    """(sentences, docmap, ledger, pruned): sections in order, each with sentences of any size (some sub-clause
    starts, some list markers, some huge), random regions, ledger candidates and pruned sentences."""
    sentences, dm = [], structure.DocMap()
    for c in range(draw(st.integers(1, 8))):
        clause = f"{c + 1}.01"
        region = draw(st.sampled_from(["BODY", "BODY", "PREAMBLE", "SCHEDULE"]))
        for _ in range(draw(st.integers(1, 45))):
            n = len(sentences) + 1
            kind = draw(st.sampled_from(["text", "text", "sub", "marker", "huge"]))
            words = " ".join(_WORDS[i % len(_WORDS)] for i in range(draw(st.integers(1, 400))))
            text = {"text": words, "sub": "(b) " + words, "marker": "(a)",
                    "huge": "Leverage " * draw(st.sampled_from([1, 5_000, 20_000]))}[kind]  # fmt: skip
            s = structure.Sentence(f"P{n:03d}-S001", n, text, clause_id=clause, region=region)
            if draw(st.integers(0, 20)) == 0:
                s.region = "EXECUTION"
            sentences.append(s)
            info = dm.clauses.setdefault(clause, {"region": region, "sentences": [], "pages": set()})
            info["sentences"].append(s.sid)
    ledger = [{"sid": s.sid, "clause": s.clause_id, "basis": "OWN"} for s in sentences if draw(st.integers(0, 2)) == 0]
    pruned = {s.sid: "BOILERPLATE:test" for s in sentences if s.region != "EXECUTION" and draw(st.integers(0, 4)) == 0}
    return sentences, dm, ledger, pruned


@settings(max_examples=500, deadline=None)
@given(streams())
def test_p1_g1_conservation(stream):
    sentences, dm, ledger, pruned = stream
    packs, g1 = planner.plan(sentences, dm, [c for c in ledger if c["sid"] not in pruned], pruned)
    packed = {x for p in packs for x in p.sids}
    exec_skipped = {s.sid for s in sentences if s.region == "EXECUTION"} - packed
    audited = set(pruned)
    assert not packed & audited and not exec_skipped & audited
    assert len(packed) + len(exec_skipped) + len(audited) == len(sentences)
    assert g1["pass"] and not g1["missing"] and g1["pruned_audited"] == len(audited)


@settings(max_examples=500, deadline=None)
@given(streams())
def test_p2_pack_caps(stream):
    sentences, dm, ledger, pruned = stream
    by_sid = {s.sid: s for s in sentences}
    packs, _ = planner.plan(sentences, dm, [c for c in ledger if c["sid"] not in pruned], pruned)
    for p in packs:
        content = planner._content(p.sids, by_sid)
        tokens = sum(len(by_sid[x].text) for x in p.sids) // 4
        # the only allowed overflow: one oversized sentence (with its clause's lead-in) in a pack of its own
        oversized = len(p.clauses) == 1 and len(set(p.sids)) <= 2
        assert content <= planner.N_PACK_SENTENCES or oversized
        assert p.expected_items <= planner.N_PACK_ITEMS + 1e-9 or oversized
        assert tokens <= planner.B_PACK_TOKENS or oversized
