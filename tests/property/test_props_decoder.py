"""Layer 2, P3 (spec 13): whatever the model sends back (malformed JSON, truncated arrays, out-of-bounds sids,
injection text), decode_rows returns a validated object or raises WireDecodeError; never IndexError, KeyError or
TypeError. Offline."""

from __future__ import annotations

import json

from hypothesis import given, settings
from hypothesis import strategies as st

from dps.export import wire

_scalars = st.none() | st.booleans() | st.integers(-5, 40) | st.floats(allow_nan=True) | st.text(max_size=12)
_json = st.recursive(_scalars, lambda c: st.lists(c, max_size=12) | st.dictionaries(st.text(max_size=3), c, max_size=6),
                     max_leaves=40)  # fmt: skip
# rows near the real shape, so validation is exercised column by column, not only at the first type check
_near_row = st.lists(
    st.sampled_from(["F", "Z", "P", "", None, 0, 1, [0], [99], [-1], "n17", "3.00", "<=", "IN", "QUARTERLY", "B",
                     ["2024-01-01", None], ["2024-13-40"], "'; DROP TABLE cov_dps_fact; --", True]),
    min_size=0, max_size=13,
)  # fmt: skip
_near_obj = st.dictionaries(st.sampled_from(list("ktsemvoqadfxr")), _json, max_size=12)
_answer = st.fixed_dictionaries(
    {"i": st.lists(_near_row | _near_obj | _json, max_size=6), "n": st.lists(_json | st.lists(_json, max_size=3))}
)


def _check(raw, n: int, fmt: str) -> None:
    try:
        d = wire.decode_rows(raw, n, fmt)
    except wire.WireDecodeError:
        return
    assert isinstance(d, wire.Decoded)
    covered = {i for r in d.items for i in r.sids} | set(d.nots)
    assert all(0 <= i < n for i in covered)
    assert d.missing_sids == [i for i in range(n) if i not in covered]
    for r in d.items:
        assert r.kind in wire.KIND_CODE and r.applies in wire.APPLIES_CODES and r.flag in (0, 1)
        assert r.thresh is None or wire._TAG.match(r.thresh)
    sids = [f"S{i}" for i in range(n)]
    out = wire.to_items(d, sids, {s: _NoNums() for s in sids})  # translation cannot fail on a validated object
    assert isinstance(out["items"], list) and isinstance(out["not_obligations"], list)


class _NoNums:
    nums: list = []
    text = ""


@settings(max_examples=500, deadline=None)
@given(raw=_answer, n=st.integers(0, 30), fmt=st.sampled_from(["compact_tuple", "strict_schema"]))
def test_near_shaped_answers(raw, n, fmt):
    _check(raw, n, fmt)
    _check(json.dumps(raw), n, fmt)


@settings(max_examples=500, deadline=None)
@given(raw=_json, n=st.integers(0, 30))
def test_arbitrary_json_values(raw, n):
    _check(raw, n, "compact_tuple")


@settings(max_examples=500, deadline=None)
@given(raw=_answer, cut=st.integers(0, 400), n=st.integers(1, 30))
def test_truncated_and_garbled_text(raw, cut, n):
    text = json.dumps(raw)
    _check(text[:cut], n, "compact_tuple")  # an answer cut off mid-array
    _check(text.replace("]", "", 1), n, "compact_tuple")


@settings(max_examples=300, deadline=None)
@given(raw=st.text(max_size=200) | st.binary(max_size=200), n=st.integers(0, 30))
def test_arbitrary_text_and_bytes(raw, n):
    _check(raw, n, "strict_schema")
