"""V4 Slice 5 tests: planner output budget, Mahagenco schedule pruning, and conservative clause_cache."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from dps.extraction import clause_cache
from dps.pipeline import planner
from dps.values import numbers


def test_planner_splits_dense_numeric_sentences_by_output_budget() -> None:
    def _mk(sid: str, clause: str, n_nums: int):
        nums = [
            numbers.NumTag(f"N{i + 1}", "AMOUNT", f"${100 + i}", None, None, sid, i * 4, i * 4 + 3)
            for i in range(n_nums)
        ]
        return SimpleNamespace(sid=sid, clause_id=clause, page=1, region="COVENANT", text="Ratio " * 10, nums=nums)

    sents = [_mk(f"P001-S00{i + 1}", f"2.{i + 1}", 50) for i in range(3)]
    dm = SimpleNamespace(
        clauses={f"2.{i + 1}": {"region": "COVENANT", "sentences": [f"P001-S00{i + 1}"]} for i in range(3)},
        definitions={},
    )
    packs, g1 = planner.plan(sents, dm, [])
    assert g1["pass"] is True
    # 50 numbers * 45 + 15 = 1815 per sentence -> two cannot fit under B_PACK_OUTPUT_TOKENS (2800), so split to 3 packs
    assert len(packs) == 3


def test_clause_cache_hit_miss_xref_and_upper_snake(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("DPS_CLAUSE_CACHE", "1")
    monkeypatch.setenv("DPS_DB_DSN", f"sqlite:///{tmp_path / 'cache.db'}")
    clause_cache._MEM.clear()
    clause_cache._INIT_DSNS.clear()

    def _sent(sid: str, txt: str):
        tags = numbers.tag_sentence(sid, txt, [0])
        return SimpleNamespace(sid=sid, clause_id="7.1", page=1, region="COVENANT", text=txt, nums=tags)

    s1 = _sent("P005-S001", "7.1 Borrower shall maintain Interest Cover at least 3.00:1.")
    p1 = planner.Pack("pack-01", clauses=["7.1"], sids=["P005-S001"])
    by_sid1 = {"P005-S001": s1}

    # Emergent UPPER_SNAKE metric + NEEDS_CONFIRMATION state stored and re-bound accurately on another clause number
    raw_res = {
        "items": [
            {
                "kind": "FINANCIAL",
                "metric": "CUSTOM_GROUP_COVER",
                "state": "NEEDS_CONFIRMATION",
                "operator": ">=",
                "threshold_ref": s1.nums[0].tag,
                "sentence_ids": ["P005-S001"],
                "summary": "Maintain custom group cover",
            }
        ],
        "not_obligations": [],
    }
    clause_cache.store(p1, by_sid1, "gpt-6.1-sol", "wire.v4", raw_res, {"finish_reason": "stop"})

    # Same text under clause 9.4 (different sid & section number) -> cache HIT with rebound sid/tag!
    s2 = _sent("P012-S003", "9.4 Borrower shall maintain Interest Cover at least 3.00:1.")
    p2 = planner.Pack("pack-09", clauses=["9.4"], sids=["P012-S003"])
    hit = clause_cache.lookup(p2, {"P012-S003": s2}, "gpt-6.1-sol", "wire.v4")
    assert hit is not None
    res2, meta2 = hit
    assert meta2["cache_hit"] is True
    assert res2["items"][0]["sentence_ids"] == ["P012-S003"]
    assert res2["items"][0]["metric"] == "CUSTOM_GROUP_COVER"
    assert res2["items"][0]["state"] == "NEEDS_CONFIRMATION"

    # Different threshold (4.00:1) -> cache MISS
    s3 = _sent("P013-S001", "9.5 Borrower shall maintain Interest Cover at least 4.00:1.")
    p3 = planner.Pack("pack-10", clauses=["9.5"], sids=["P013-S001"])
    assert clause_cache.lookup(p3, {"P013-S001": s3}, "gpt-6.1-sol", "wire.v4") is None

    # External cross-reference ('Clause 8.2') -> never eligible for cache
    s4 = _sent("P014-S001", "9.6 Subject to Clause 8.2, Borrower shall maintain Interest Cover at least 3.00:1.")
    p4 = planner.Pack("pack-11", clauses=["9.6"], sids=["P014-S001"])
    assert clause_cache.cache_key(p4, {"P014-S001": s4}, "gpt-6.1-sol", "wire.v4")[0] is None
