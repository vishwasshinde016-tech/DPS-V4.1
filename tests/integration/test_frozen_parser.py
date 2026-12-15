"""Layer 3 contract: the frozen Parser Version One (ctsdps 0.2.0rc1) is shipped byte-exact (spec 2, item 4)."""

import shutil
from pathlib import Path

from dps.parsing import parser_pool
from dps.rules import reconcile

FROZEN = "57372c217c2d66b293488d05d72655eb87806365a6a58a92c89ca0015e3a1e28"
SRC = Path(__file__).resolve().parents[2] / "src"


def test_frozen_parser_sha256():
    # the literal is repeated here on purpose: editing EXPECTED_PARSER alone must not make this pass
    assert reconcile.EXPECTED_PARSER["code_sha256"] == FROZEN
    assert reconcile.code_sha256_of(SRC) == FROZEN
    assert reconcile.EXPECTED_PARSER["schema_version"] == "udr.v2"


def test_warm_pool_refuses_a_changed_parser(tmp_path, monkeypatch):
    monkeypatch.delenv("DPS_ENFORCE_FROZEN_PARSER", raising=False)
    shutil.copytree(SRC / "ctsdps", tmp_path / "ctsdps")
    (tmp_path / "ctsdps" / "__init__.py").write_text(
        (tmp_path / "ctsdps" / "__init__.py").read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
    pool = parser_pool.ParserPool(procs=1, home=tmp_path, models=tmp_path)
    try:
        folder, err = pool.parse(str(tmp_path / "x.pdf"), "DV-1", tmp_path / "out")
        assert folder is None
        assert err.startswith("PARSER_IDENTITY_MISMATCH:installed code_sha256=")
        assert pool.pids() == []  # nothing was started
    finally:
        pool.shutdown()
