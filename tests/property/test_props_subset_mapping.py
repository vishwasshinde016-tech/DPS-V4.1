"""P4 (V3 spec 13, layer 2): any page subset of a real document remaps subset_page -> orig_page one to one, the
subset parse is accepted, and any forged digest or reordered subset file is rejected."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from dps.pipeline import preflight as pf

SAMPLES = Path(__file__).resolve().parents[2] / "docs" / "samples"
SOUTHERN = SAMPLES / "monitoring-certificate" / "uk_southern_water_compliance_sep2024.pdf"  # 21 digital pages
SCAN = SAMPLES / "onboarding" / "lk_first_capital_trust_deed_2026.pdf"  # 21 pages, 20 without text
if not SOUTHERN.is_file() or not SCAN.is_file():
    pytest.skip("docs/samples/ not present", allow_module_level=True)
N = 21
ORIG = {n: t for n, t in pf.page_texts(SOUTHERN).items()}

subsets = st.lists(st.integers(1, N), min_size=1, max_size=N, unique=True)


@settings(max_examples=30, deadline=None)  # ~0.7 s per example on a real PDF
@given(pages=subsets, data=st.data())
def test_any_subset_remaps_bijectively_and_rejects_forgery(pages, data):
    with tempfile.TemporaryDirectory() as d:
        s = pf.build_subset(SOUTHERN, pages, Path(d) / "sub.pdf")
        # bijection: subset pages 1..k, each onto a distinct original page, in the order asked
        assert list(s.page_map) == list(range(1, len(pages) + 1))
        assert list(s.page_map.values()) == pages
        texts = pf.page_texts(s.path)
        assert {k: " ".join(texts[k].split()) for k in texts} == {
            k: " ".join(ORIG[n].split()) for k, n in s.page_map.items()
        }
        assert pf.verify_subset(s, texts) is True
        # one forged digest
        victim = data.draw(st.sampled_from(pages))
        bad = data.draw(
            st.text(alphabet="0123456789abcdef", min_size=64, max_size=64).filter(lambda h: h != s.page_digest[victim])
        )
        assert pf.verify_subset(pf.Subset(s.path, s.page_map, {**s.page_digest, victim: bad}), texts) is False
        # a page map that points one subset page at a page outside the subset (digests as built)
        if len(pages) < N:
            other = data.draw(st.sampled_from(sorted(set(range(1, N + 1)) - set(pages))))
            k = data.draw(st.sampled_from(sorted(s.page_map)))
            assert pf.verify_subset(pf.Subset(s.path, {**s.page_map, k: other}, s.page_digest), texts) is False
        # two subset pages credited to each other's original page
        if len(pages) >= 2:
            a, b = data.draw(st.lists(st.sampled_from(sorted(s.page_map)), min_size=2, max_size=2, unique=True))
            if s.page_digest[s.page_map[a]] != s.page_digest[s.page_map[b]]:
                swapped = {**s.page_map, a: s.page_map[b], b: s.page_map[a]}
                assert pf.verify_subset(pf.Subset(s.path, swapped, s.page_digest), texts) is False


@settings(max_examples=10, deadline=None)  # each scanned page is rendered (~0.15 s)
@given(pages=st.lists(st.integers(2, N), min_size=2, max_size=4, unique=True), data=st.data())
def test_reordered_scanned_subset_is_rejected(pages, data):
    """Text-less scanned pages: the render digest still pins each subset page to its original page."""
    order = data.draw(st.permutations(pages).filter(lambda p: list(p) != pages))
    with tempfile.TemporaryDirectory() as d:
        s = pf.build_subset(SCAN, pages, Path(d) / "sub.pdf")
        assert pf.verify_subset(s, pf.page_texts(s.path)) is True
        wrong = pf.build_subset(SCAN, list(order), Path(d) / "wrong.pdf")
        assert pf.verify_subset(pf.Subset(wrong.path, s.page_map, s.page_digest), pf.page_texts(wrong.path)) is False
