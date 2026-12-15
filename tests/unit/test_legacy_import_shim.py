"""The old package name `dps_v2` only exists for the hash-pinned holdout scorer
(evaluation/goldkit/score_answer_set.py), which imports `dps_v2.engine.reconcile`. These tests keep that import
working and pointing at the real module."""

import importlib

import pytest


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("dps_v2.engine.reconcile", "dps.rules.reconcile"),
        ("dps_v2.engine.catalogue", "dps.extraction.catalogue"),
        ("dps_v2.engine.run_scan2", "dps.pipeline.run_scanned"),
        ("dps_v2.env", "dps.config"),
        ("dps_v2.cts.payload", "dps.cts.payload"),
    ],
)
def test_old_name_is_the_new_module(old, new):
    assert importlib.import_module(old) is importlib.import_module(new)


def test_scorer_style_import():
    from dps_v2.engine import reconcile

    from dps.rules import reconcile as real

    assert reconcile is real


def test_unknown_old_name_still_fails():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("dps_v2.engine.no_such_module")
