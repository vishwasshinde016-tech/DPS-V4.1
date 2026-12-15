"""Print what a demo run left in the fake CTS, in plain tables: the jobs and the covenant rows DPS saved.

Usage: python scripts/demo_show.py <out dir of scripts/demo.py> [--rows N]   (default: 5 rows per job)

Reads only <out>/cts.db (the fake CTS database). Shows, per job, the cov_document_job status and message, and for the
first N covenant rows: the condition, frequency, status, whether a person must check it, and the page and sentence it
comes from (from snapshotJson).
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path


def _cut(text, n: int) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[: n - 3] + "..."


def bridge_evidence(snapshot: dict) -> dict:
    from scripts.demo import bridge_evidence as ev

    return ev(snapshot)


def show(out: Path, rows: int = 5) -> int:
    db = out / "cts.db"
    if not db.exists():
        print(f"no fake CTS database at {db}; run scripts/demo.py first")
        return 1
    c = sqlite3.connect(str(db))
    c.row_factory = sqlite3.Row
    jobs = c.execute(
        "SELECT j.*, u.file_name FROM cov_document_job j LEFT JOIN cov_document_upload u ON u.id = j.doc_id"
        " ORDER BY j.created_at"
    ).fetchall()
    cols = {r[1] for r in c.execute("PRAGMA table_info(cov_document_job)")}
    print(f"\ncov_document_job: {len(jobs)} job(s)\n")
    print(f"{'document':42} {'type':11} {'status':10} covenants  figures  message")
    for j in jobs:
        n_cov = c.execute("SELECT COUNT(*) FROM cov_applied_covenant_intermediate WHERE job_id = ?",
                          (j["job_id"],)).fetchone()[0]  # fmt: skip
        n_val = c.execute("SELECT COUNT(*) FROM cov_staging_value WHERE job_id = ?", (j["job_id"],)).fetchone()[0]
        msg = j["error_message"] if "error_message" in cols else ""
        print(f"{_cut(j['file_name'], 42):42} {j['type_of_job']:11} {str(j['status']):10} {n_cov:9}  {n_val:7}  "
              f"{_cut(msg, 60)}")  # fmt: skip
    for j in jobs:
        covs = c.execute(
            "SELECT * FROM cov_applied_covenant_intermediate WHERE job_id = ? ORDER BY condition_expression IS NULL,"
            " covenant_id LIMIT ?",
            (j["job_id"], rows),
        ).fetchall()
        if not covs:
            continue
        print(f"\n{j['file_name']}  (job {j['job_id']}, first {len(covs)} covenant rows)")
        for r in covs:
            snap = bridge_evidence(json.loads(r["snapshot_json"] or "{}"))  # the covenant's row in cov_dps_evidence
            ev = (snap.get("evidence") or [{}])[0]
            check = "CHECK" if snap.get("needsCheck") else "ok"
            cond = r["condition_expression"] or _cut(snap.get("text"), 40) or "(non-financial)"
            print(f"  - {_cut(cond, 44):44} {str(r['frequency']):9} {str(snap.get('status')):9} {check:5} "
                  f"p.{ev.get('page')}: \"{_cut(ev.get('quote'), 70)}\"")  # fmt: skip
    tables = sorted(r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'"))
    print(f"\nTables in the CTS database: {', '.join(tables)}")
    print("DPS created none of them: no cov_dps_* table." if not any(t.startswith("cov_dps_") for t in tables)
          else "WARNING: a cov_dps_* table exists in CTS")  # fmt: skip
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("out", type=Path)
    ap.add_argument("--rows", type=int, default=5)
    a = ap.parse_args(argv)
    return show(a.out, a.rows)


if __name__ == "__main__":
    sys.exit(main())
