"""L10 bulk blast (V3 spec 13, gate W1-P3): N real documents uploaded at once as bulk uploads, plus 2 interactive
uploads INJECT_AFTER_S later, through the real bridge (run_forever, DPS_JOB_SLOTS slots, live model, warm Parser V1)
against the fake CTS. Live and paid, so pytest skips it unless DPS_LIVE_LOAD=1.

    python tests/performance/load_test.py <out_dir> [--docs 20] [--slots 4] [--reserved 2] [--inject-after 10]

Gates (exit code 0 only when all hold):
  - interactive P95 queue wait (CTS insert -> DPS claim) < 15 s
  - 0 "database is locked" errors in the log
  - 0 unhandled 429s (a pack that failed on a 429 after its retries)
  - warm parser daemon RSS drift < 15% between the first finished job and the end (unless the daemon recycled)
  - every job ends COMPLETED or ERROR, none still IN_PROGRESS
Writes <out_dir>/load_report.json.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import statistics
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

if "pytest" in sys.modules and os.environ.get("DPS_LIVE_LOAD") != "1":
    import pytest

    pytest.skip("live, paid load test: run it directly, or set DPS_LIVE_LOAD=1", allow_module_level=True)

ROOT = Path(__file__).resolve().parents[2]
for _p in (str(ROOT), str(ROOT / "src"), str(ROOT / "tests" / "fakes")):  # run directly, sys.path lacks them
    if _p not in sys.path:
        sys.path.insert(0, _p)
SAMPLES = ROOT / "docs" / "samples"
INTERACTIVE = ("cert-vital-energi", "amd-select-comfort")  # short documents a user would upload one at a time
GATE_WAIT_S, GATE_RSS = 15.0, 0.15


class _Locks(logging.Handler):
    def __init__(self):
        super().__init__()
        self.count = 0

    def emit(self, record):
        text = record.getMessage() + (self.format(record) if record.exc_info else "")
        if "database is locked" in text:
            self.count += 1


def _rss(pids: list[int]) -> int:
    import psutil

    total = 0
    for pid in pids:
        try:
            p = psutil.Process(pid)
            total += p.memory_info().rss + sum(c.memory_info().rss for c in p.children(recursive=True))
        except psutil.Error:
            pass
    return total


def run(out: Path, n_docs: int, slots: int, reserved: int, inject_after: float, timeout_s: float = 5400) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    os.environ["DPS_WORK_DIR"] = str(out / "work")
    os.environ["DPS_JOB_SLOTS"] = str(slots)
    os.environ["DPS_SINGLE_RESERVED_SLOTS"] = str(reserved)
    os.environ.setdefault("DPS_KEEP_WORKDIR", "1")  # the run summaries are read below
    for stale in ("cts.db", "cts.db-wal", "cts.db-shm"):
        (out / stale).unlink(missing_ok=True)
    from sqlalchemy import create_engine

    from dps.cts import bridge
    from dps.parsing import parser_pool
    from dps.service.repo import get_repo

    manifest = json.loads((SAMPLES / "manifest.json").read_text(encoding="utf-8"))["documents"]
    docs = [d for d in manifest if (SAMPLES / d["file"]).is_file()]
    by_name = {d["name"]: d for d in docs}
    blast = [docs[i % len(docs)] for i in range(n_docs)]
    cdb = out / "cts.db"
    from fake_cts_api import fake_cts  # noqa: E402

    token, password = os.urandom(16).hex(), os.urandom(16).hex()
    srv, base = fake_cts.serve(cdb, token, extras=True, user="dps-service", password=password)
    cts = create_engine(f"sqlite:///{cdb.as_posix()}", future=True)
    api = bridge.CtsApi(base, user="dps-service", password=password)
    locks = _Locks()
    logging.getLogger().addHandler(locks)
    jobs: list[dict] = []
    t0 = time.time()
    for i, d in enumerate(blast):  # two bulk uploads of n/2 documents each (same cp_id within 60 s: BULK lane)
        cp = "CP-BLAST-A" if i < n_docs // 2 else "CP-BLAST-B"
        jid = fake_cts.add_job(cdb, fake_cts.add_document(cdb, SAMPLES / d["file"], cp), cp, d["type_of_job"])
        jobs.append({"job_id": jid, "name": d["name"], "kind": "BULK", "inserted": time.time()})
    stop = threading.Event()
    loop = threading.Thread(target=bridge.run_forever, kwargs={"stop": stop, "poll_s": 2.0, "cts": cts,
                                                              "api_client": api}, daemon=True)  # fmt: skip
    loop.start()
    time.sleep(inject_after)
    for k, name in enumerate(INTERACTIVE):
        d = by_name[name]
        cp = f"CP-ONE-{k}"
        jid = fake_cts.add_job(cdb, fake_cts.add_document(cdb, SAMPLES / d["file"], cp), cp, d["type_of_job"])
        jobs.append({"job_id": jid, "name": name, "kind": "SINGLE", "inserted": time.time()})
    rss_first, rss_pids_first, rss_last = None, None, None
    worker_peak_rss = 0
    while time.time() - t0 < timeout_s:
        states = {j["job_id"]: fake_cts.job(cdb, j["job_id"])["status"] for j in jobs}
        done = [s for s in states.values() if s in ("COMPLETED", "ERROR")]
        pids = parser_pool.get_pool().pids() if hasattr(parser_pool.get_pool(), "pids") else []
        worker_peak_rss = max(worker_peak_rss, _rss([os.getpid()]))
        if done and rss_first is None and pids:
            rss_first, rss_pids_first = _rss(pids), sorted(pids)
        if pids:
            rss_last, rss_pids_last = _rss(pids), sorted(pids)
        if len(done) == len(jobs):
            break
        time.sleep(5)
    stop.set()
    loop.join(timeout=120)
    srv.shutdown()

    repo = get_repo()
    for j in jobs:
        row = fake_cts.job(cdb, j["job_id"])
        led = repo.job(cts_job_id=j["job_id"]) or {}
        started = led.get("started_at")
        j["status"], j["message"] = row["status"], row.get("error_message")
        j["lane"] = led.get("lane")
        j["claim_wait_s"] = round(started.timestamp() - j["inserted"], 1) if started else None
        j["finished_s"] = round((led["finished_at"].timestamp() - j["inserted"]), 1) if led.get("finished_at") else None
        j["inserted"] = datetime.fromtimestamp(j["inserted"], UTC).isoformat()
    throttled = failed_429 = 0
    for f in (out / "work" / "jobs").glob("*/attempt-*/text/run_summary.json"):
        s = json.loads(f.read_text(encoding="utf-8"))
        for meta in (s.get("pack_calls") or {}).values():
            throttled += sum(1 for a in meta.get("attempts") or [] if a.get("status") == 429)
            failed_429 += int("HTTP 429" in str(meta.get("error") or ""))
    waits = sorted(j["claim_wait_s"] for j in jobs if j["kind"] == "SINGLE" and j["claim_wait_s"] is not None)
    finishes = sorted(j["finished_s"] for j in jobs if j["kind"] == "SINGLE" and j["finished_s"] is not None)
    p95 = waits[min(len(waits) - 1, int(round(0.95 * (len(waits) - 1))))] if waits else None
    p95_finish = finishes[min(len(finishes) - 1, int(round(0.95 * (len(finishes) - 1))))] if finishes else None
    recycled = rss_pids_first is not None and rss_pids_first != rss_pids_last
    drift = None if not rss_first or recycled else round((rss_last - rss_first) / rss_first, 3)
    report = {
        "docs": n_docs, "slots": slots, "reserved_for_interactive": reserved, "wall_s": round(time.time() - t0, 1),
        "statuses": {s: sum(1 for j in jobs if j["status"] == s) for s in {j["status"] for j in jobs}},
        "interactive_waits_s": waits, "interactive_p95_wait_s": p95,
        "interactive_finishes_s": finishes, "interactive_p95_finish_s": p95_finish,
        "worker_process_peak_rss_mb": round(worker_peak_rss / 2**20),
        "bulk_median_finish_s": statistics.median([j["finished_s"] for j in jobs
                                                   if j["kind"] == "BULK" and j["finished_s"]] or [0]),
        "db_lock_errors": locks.count, "http_429_retried": throttled, "packs_failed_on_429": failed_429,
        "parser_rss_first_mb": rss_first and round(rss_first / 2**20), "parser_rss_last_mb": rss_last and round(
            rss_last / 2**20), "parser_recycled": recycled, "parser_rss_drift": drift,
        "jobs": jobs,
    }  # fmt: skip
    gates = {
        "interactive_p95_wait_lt_15s": p95 is not None and p95 < GATE_WAIT_S,
        "interactive_p95_finish_lt_120s": p95_finish is not None and p95_finish < 120.0,
        "no_db_lock_errors": locks.count == 0,
        "no_unhandled_429": failed_429 == 0,
        "parser_rss_drift_lt_15pct": drift is None or drift < GATE_RSS,
        "all_jobs_finished": all(j["status"] in ("COMPLETED", "ERROR") for j in jobs),
    }
    report["gates"] = gates
    report["pass"] = all(gates.values())
    (out / "load_report.json").write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("out")
    ap.add_argument("--docs", type=int, default=20)
    ap.add_argument("--slots", type=int, default=4)
    ap.add_argument("--reserved", type=int, default=2)
    ap.add_argument("--inject-after", type=float, default=10.0)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING)
    r = run(Path(a.out), a.docs, a.slots, a.reserved, a.inject_after)
    print(json.dumps({k: v for k, v in r.items() if k != "jobs"}, indent=1, default=str))
    return 0 if r["pass"] else 1


def test_blast():  # collected only with DPS_LIVE_LOAD=1
    assert run(Path(os.environ.get("DPS_LOAD_OUT") or "out/load"), 20, 4, 2, 10.0)["pass"]


if __name__ == "__main__":
    sys.exit(main())
