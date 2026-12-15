"""The HOLDOUT.lock check (V3 spec 13 L6, gate W1-P3): the frozen holdout documents through the real bridge (fake CTS,
live model), scored against their frozen labels. Totals only.

    python evaluation/holdout_check.py <out_dir>            run and score; print totals
    python evaluation/holdout_check.py --write-lock         (once) pin documents, labels and scorer in HOLDOUT.lock

Rules (cts-dps-v2/labels/holdout/FROZEN.json): labels were drafted from the originals before any DPS run; no DPS change
is made from holdout results; per-record outcomes are written to <out_dir>/holdout-detail/ for the independent
reviewer and never printed here, so whoever tunes prompts sees totals only. Every hash in HOLDOUT.lock is checked
first; any change refuses the run.
"""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "HOLDOUT.lock"
LABELS = Path("C:/Users/vishw/OneDrive/Desktop/Covanent/cts-dps-v2/labels/holdout")
SCORER = ROOT / "evaluation" / "goldkit" / "score_answer_set.py"
CERT_WORDS = ("compliance", "asset_cover", "certificate")  # the three compliance-certificate holdouts


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def write_lock() -> None:
    if LOCK.exists():
        sys.exit("HOLDOUT.lock exists; it is written once")
    frozen = json.loads((LABELS / "FROZEN.json").read_text(encoding="utf-8"))
    docs = {}
    for name, d in frozen["holdout_documents"].items():
        if sha256(Path(d["path"])) != d["sha256"]:
            sys.exit(f"{name}: document differs from FROZEN.json")
        docs[name] = {"path": d["path"], "sha256": d["sha256"], "label": str(LABELS / f"{name}.jsonl"),
                      "label_sha256": sha256(LABELS / f"{name}.jsonl"),
                      "type_of_job": "MONITORING" if any(w in name for w in CERT_WORDS) else "ONBOARDING"}  # fmt: skip
    lock = {"locked_on": date.today().isoformat(), "frozen_json_sha256": sha256(LABELS / "FROZEN.json"),
            "scorer_sha256": sha256(SCORER), "documents": docs, "rules": frozen["rules"],
            "note": "labels are DRAFT (not yet independently adjudicated); 24 records in all, far below the 300 "
                    "PROTOCOL.md asks for a 99% recall claim"}  # fmt: skip
    LOCK.write_text(json.dumps(lock, indent=1), encoding="utf-8")
    print(f"wrote {LOCK}")


def check_lock() -> dict:
    lock = json.loads(LOCK.read_text(encoding="utf-8"))
    bad = [n for n, d in lock["documents"].items()
           if sha256(Path(d["path"])) != d["sha256"] or sha256(Path(d["label"])) != d["label_sha256"]]  # fmt: skip
    if sha256(SCORER) != lock["scorer_sha256"]:
        bad.append("scorer")
    if bad:
        sys.exit(f"HOLDOUT.lock refuses the run: changed {bad}")
    return lock


def run(out: Path) -> dict:
    lock = check_lock()
    sys.path.insert(0, str(ROOT / "scripts"))
    sys.path.insert(0, str(ROOT))
    import demo  # scripts/demo.py: one bridge step per document against a fresh fake CTS

    docs = [{"name": n, "flow": d["type_of_job"].lower(), "file": d["path"], "cp_id": f"CP-HOLD-{i}",
             "type_of_job": d["type_of_job"], "expected": {}} for i, (n, d) in enumerate(lock["documents"].items())]
    demo.run(out, docs, samples=Path("/"), show_rows=0)
    db = out / "work" / "dps.db"
    c = sqlite3.connect(db)
    runs, documents = [], {}
    for n, d in lock["documents"].items():
        documents[n] = {"answer_set": d["label"], "pdf": d["path"]}
        row = c.execute("SELECT id FROM dps_engine_job WHERE document_version_ids LIKE ? ORDER BY created_date DESC",
                        (f"%{d['sha256']}%",)).fetchone()  # fmt: skip
        if not row:
            continue
        att = sorted(glob.glob(str(out / "work" / "jobs" / row[0] / "attempt-*")))[-1]
        runs.append({"document": n, "label": f"holdout-{n}", "job_id": row[0], "attempt_dir": att,
                     "persisted": {"db_url": f"sqlite:///{db.as_posix()}", "job_id": row[0]}})  # fmt: skip
    detail = out / "holdout-detail"
    (out / "runs.json").write_text(json.dumps({"documents": documents, "runs": runs}, indent=1), encoding="utf-8")
    subprocess.run([sys.executable, str(SCORER), str(out / "runs.json"), str(detail)], check=True,
                   capture_output=True)  # fmt: skip
    rep = json.loads((detail / "score_report.json").read_text(encoding="utf-8"))
    tot = {"documents": len(lock["documents"]), "scored_runs": len(runs), "records": 0, "found": 0, "exact": 0,
           "false_passes": 0}  # fmt: skip
    for r in rep["runs"]:
        s = r["summary"]
        tot["records"] += s["scored_records"]
        tot["found"] += s["found"]
        tot["exact"] += s["exact"]
        tot["false_passes"] += s["false_passes"]
    tot["recall"] = round(tot["found"] / tot["records"], 4) if tot["records"] else None
    tot["exact_rate"] = round(tot["exact"] / tot["records"], 4) if tot["records"] else None
    tot["pass_false_passes_zero"] = tot["false_passes"] == 0
    (out / "holdout_totals.json").write_text(json.dumps(tot, indent=1), encoding="utf-8")
    return tot


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", nargs="?")
    ap.add_argument("--write-lock", action="store_true")
    a = ap.parse_args(argv)
    if a.write_lock:
        write_lock()
        return 0
    os.environ.setdefault("DPS_KEEP_WORKDIR", "1")
    tot = run(Path(a.out or "out/holdout"))
    print(json.dumps(tot, indent=1))
    return 0 if tot["pass_false_passes_zero"] else 1


if __name__ == "__main__":
    sys.exit(main())
