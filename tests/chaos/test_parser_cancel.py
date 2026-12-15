"""Layer 4 chaos: cancel, timeout, crash and bad input stay inside one warm parser daemon (spec 5.1, 7.1)."""

import threading
import time
from pathlib import Path

import psutil
import pytest

from dps.parsing import parser_pool
from dps.rules import reconcile

SAMPLES = Path(__file__).resolve().parents[2] / "docs" / "samples"
SMALL = SAMPLES / "monitoring-certificate" / "no_bond_covenant_calculations_jun2025.pdf"
SCANNED = SAMPLES / "onboarding" / "lk_first_capital_trust_deed_2026.pdf"
_NEED_SAMPLES = pytest.mark.skipif(
    not (SMALL.is_file() and SCANNED.is_file()),
    reason="docs/samples/ not present",
)


@pytest.fixture
def pool():
    p = parser_pool.ParserPool(procs=1, max_tasks=25)
    yield p
    pids = p.pids()
    p.shutdown()
    assert not any(psutil.pid_exists(x) for x in pids)


def _tree(pid: int) -> list[int]:
    proc = psutil.Process(pid)
    return [pid, *(c.pid for c in proc.children(recursive=True))]


def _gone(pids: list[int]) -> bool:
    _, alive = psutil.wait_procs([psutil.Process(x) for x in pids if psutil.pid_exists(x)], timeout=10)
    return not alive


def _ok(pool, out: Path, dv: str = "DV-OK") -> Path:
    folder, err = pool.parse(str(SMALL), dv, out)
    assert err == "" and folder is not None, err
    return folder


@_NEED_SAMPLES
def test_cancel_mid_parse_kills_only_that_daemon(pool, tmp_path):
    _ok(pool, tmp_path / "warmup")
    [pid] = pool.pids()
    scan = reconcile.subset_pdf(str(SCANNED), [1, 2, 3], tmp_path / "scan.pdf")
    cancel, result, tree = threading.Event(), {}, []

    def run():
        result["r"] = pool.parse(str(scan), "DV-CANCEL", tmp_path / "out", cancel=cancel)

    t = threading.Thread(target=run)
    t.start()
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline and len(tree) < 2:  # wait until the OCR workers are running
        time.sleep(0.5)
        tree = _tree(pid)
    assert len(tree) >= 2, "the scanned document never reached OCR"
    cancel.set()
    t.join(30)
    assert result["r"] == (None, "PARSER_CANCELLED")
    assert _gone(tree)  # the daemon and its OCR workers: no orphans
    _ok(pool, tmp_path / "after")  # a warm replacement serves the next request
    assert pool.pids() and pool.pids() != [pid]


@_NEED_SAMPLES
def test_timeout_kills_and_respawns(pool, tmp_path):
    scan = reconcile.subset_pdf(str(SCANNED), [1], tmp_path / "scan.pdf")
    _ok(pool, tmp_path / "warmup")
    [pid] = pool.pids()
    folder, err = pool.parse(str(scan), "DV-TIMEOUT", tmp_path / "out", timeout_s=1)
    assert (folder, err) == (None, "PARSER_TIMEOUT:1s")
    assert _gone([pid])
    _ok(pool, tmp_path / "after")


@_NEED_SAMPLES
def test_bad_inputs_do_not_kill_the_pool(pool, tmp_path):
    from ctsdps.udr.store import ParseRunReader

    _ok(pool, tmp_path / "warmup")
    [pid] = pool.pids()
    zero = tmp_path / "zero.pdf"
    zero.write_bytes(b"")
    trunc = tmp_path / "truncated.pdf"
    trunc.write_bytes(SMALL.read_bytes()[:5000])
    for bad in (zero, trunc):
        # as the cold CLI does, the parser publishes an unreadable document as a FAILED or REJECTED run (reconcile
        # then reports the parse as not COMPLETED); the daemon survives it
        folder, err = pool.parse(str(bad), "DV-BAD", tmp_path / bad.stem)
        assert err == "", err
        assert ParseRunReader(folder).manifest.status in ("FAILED", "REJECTED")
    # a request the parser itself raises on gets an error reply, not a dead daemon
    folder, err = pool.parse(str(tmp_path / "missing.pdf"), "DV-MISSING", tmp_path / "missing")
    assert folder is None and err.startswith("PARSE_FAILED:DPS_PARSE_FAILED:FileNotFoundError")
    assert pool.pids() == [pid]
    _ok(pool, tmp_path / "after")


@_NEED_SAMPLES
def test_crashed_daemon_is_replaced(pool, tmp_path):
    _ok(pool, tmp_path / "warmup")
    [pid] = pool.pids()
    parser_pool.kill_tree(pid)  # dies while idle (e.g. out of memory)
    _ok(pool, tmp_path / "after")
    assert pool.pids() and pool.pids() != [pid]


@_NEED_SAMPLES
def test_daemon_retires_after_max_tasks(tmp_path):
    pool = parser_pool.ParserPool(procs=1, max_tasks=2)
    try:
        _ok(pool, tmp_path / "1")
        [first] = pool.pids()
        _ok(pool, tmp_path / "2")  # its last document: it exits after replying, a successor is warming
        _ok(pool, tmp_path / "3")
        assert _gone([first])
        assert pool.pids() and first not in pool.pids()
    finally:
        pool.shutdown()


def test_one_parser_daemon_by_default(monkeypatch):
    """Owner decision D12: one warm daemon on every host unless DPS_PARSER_PROCS says otherwise."""
    from dps.parsing import parser_pool

    monkeypatch.delenv("DPS_PARSER_PROCS", raising=False)
    assert parser_pool.default_procs() == 1
    monkeypatch.setenv("DPS_PARSER_PROCS", "2")
    assert parser_pool.default_procs() == 2
