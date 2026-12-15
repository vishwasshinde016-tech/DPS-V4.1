"""Export the blind runs of labels/eval/adjudicated-rerun/run.sh into the layout `score_independent.py freeze` reads.

Runbook dependency D3. run.sh writes, under its output folder <OUT>:
  fresh/<doc>/result.json + run.db      (evaluation/run_certificate.py, certs-fresh)
  holdout/<doc>/timing.json + run.db    (evaluation/job_timing.py, Stage 6 holdout)
  fresh.log, holdout.log                ("=== fresh <doc> start ..." then "rc=<exit> end ..." per document)
This tool writes, under <EXPORT> (inside the repository, so freeze can record relative paths):
  <set>/runs.json                       one entry per document: name, workflow, file, sha256, job_id, state, stage,
                                        error_code, error_detail, counts, exit_code, parser and DPS code SHA-256,
                                        run.db SHA-256, facts
  <set>/<doc>/facts.json                every fact of the job (the columns run_workflows.py keeps, page and quote
                                        included)
  <set>/candidate_commit.txt            the frozen worktree's HEAD
It reads run.db read-only (sqlite URI mode=ro) and never opens a source document. It imports no DPS code.

Refusals (exit 2, nothing written):
  - the frozen worktree's HEAD is not FROZEN-CANDIDATE.json's candidate_commit, or it has local changes;
  - a run.db whose parser identity (provenance parser_code_sha256) is not 57372c21..., or whose DPS code SHA-256
    differs from the one computed over the frozen worktree (the build differs from the frozen candidate);
  - a run.db with other than one job, or whose source SHA-256 is not the frozen document's;
  - a document folder with no exit code in the run log;
  - a document not in FROZEN-CANDIDATE.json for its set;
  - an export folder that already exists.
Reserved documents (UPP, Thames Water) are skipped without being opened and listed in the summary.

Usage: python -I evaluation/export_blind_runs.py <OUT> <EXPORT> [--frozen-worktree C:/Users/vishw/dps-timing/wt-frozen]
       [--frozen-candidate labels/eval/adjudicated-rerun/FROZEN-CANDIDATE.json]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

PARSER_ID = "57372c21"
RESERVED_PREFIXES = ("uk_upp", "upp", "uk_thames_water", "thames")
SETS = {"fresh": ("certs-fresh", "CERTIFICATE"), "holdout": ("stage6-holdout", "ONBOARDING")}
FACT_COLS = ("id", "fact_kind", "category", "clause", "metric_code", "operator", "num_value", "str_value", "unit",
             "scale", "currency", "as_of_date", "effective_from", "effective_to", "page_no", "bbox",
             "quote", "state", "reasons_json", "document_version_id")
JOB_COLS = ("id", "workflow", "state", "stage", "error_code", "error_detail", "counts_json", "timings_json",
            "document_version_ids", "parse_run_id", "spec_version")


class Refused(Exception):
    """The runs may not be exported; nothing is written."""


def reserved(name: str) -> bool:
    return name.lower().startswith(RESERVED_PREFIXES)


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def dps_code_sha256(src: Path) -> str:
    """The old worker's dps_code_sha256 (then src/dps_v2/service/worker.py), recomputed over a source tree of the
    old layout without importing it."""
    h = hashlib.sha256()
    files = [*src.glob("src/dps_v2/engine/*.py"), *src.glob("src/dps_v2/service/*.py")]  # old layout
    files += [src / n for n in ("run_doc.py", "run_full.py", "run_scan2.py")]
    for f in sorted(files):
        h.update(f.relative_to(src).as_posix().encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()


def _git(wt: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(wt), *args], capture_output=True, text=True, check=True).stdout.strip()


def exit_codes(log: Path, kind: str) -> dict[str, int]:
    """{doc: exit code} from run.sh's log: '=== <kind> <doc> start ...' followed by 'rc=<n> end ...'."""
    out, cur = {}, None
    if not log.exists():
        return out
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.match(rf"=== {kind} (\S+) start", line)
        if m:
            cur = m.group(1)
            continue
        m = re.match(r"rc=(\d+) end", line)
        if m and cur:
            out[cur] = int(m.group(1))
            cur = None
    return out


def _num(v) -> str | None:
    """num_value as run_workflows.py writes it (SQLAlchemy Numeric(38, 6) read back: six decimals)."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return f"{v:.6f}"
    return str(v)


def read_run_db(db: Path) -> tuple[dict, list[dict]]:
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        jobs = [dict(r) for r in con.execute(f"select {', '.join(JOB_COLS)} from cov_dps_job")]
        if len(jobs) != 1:
            raise Refused(f"{db}: {len(jobs)} jobs; one run.db holds exactly one job")
        facts = [dict(r) for r in con.execute(
            f"select {', '.join(FACT_COLS)} from cov_dps_fact where job_id = ? order by rowid", (jobs[0]["id"],))]
    except sqlite3.Error as e:
        raise Refused(f"{db}: not a DPS run.db ({e})") from e
    finally:
        con.close()
    for f in facts:
        f["num_value"] = _num(f["num_value"])
    return jobs[0], facts


def export(out_root: Path, export_root: Path, frozen_wt: Path, frozen_candidate: Path) -> dict:
    if export_root.exists():
        raise Refused(f"{export_root} exists: the blind runs are exported once")
    fc = json.loads(frozen_candidate.read_text(encoding="utf-8"))
    commit = fc["candidate_commit"]
    head = _git(frozen_wt, "rev-parse", "HEAD")
    if head != commit:
        raise Refused(f"{frozen_wt}: HEAD {head[:12]} is not the frozen candidate {commit[:12]}")
    if _git(frozen_wt, "status", "--porcelain", "--untracked-files=no"):
        raise Refused(f"{frozen_wt}: the frozen worktree has local changes")
    want_code = dps_code_sha256(frozen_wt)
    plan: dict[str, list[dict]] = {}
    skipped = []
    for sub, (set_name, workflow) in SETS.items():
        base = out_root / sub
        if not base.is_dir():
            continue
        docs = (fc.get("documents") or {}).get(set_name) or {}
        rcs = exit_codes(out_root / f"{sub}.log", sub)
        entries = []
        for d in sorted(p for p in base.iterdir() if p.is_dir()):
            name = d.name
            if reserved(name):
                skipped.append(f"{sub}/{name}: reserved family, not opened")
                continue
            if name not in docs:
                raise Refused(f"{sub}/{name}: not a {set_name} document of {frozen_candidate.name}")
            if name not in rcs:
                raise Refused(f"{sub}/{name}: no exit code in {sub}.log")
            entry = {"name": name, "workflow": workflow, "file": docs[name]["path"], "sha256": docs[name]["sha256"],
                     "exit_code": rcs[name], "run_db": None, "facts": 0}
            db = d / "run.db"
            if not db.exists():
                entry["harness_error"] = f"no run.db (exit {rcs[name]})"
                entries.append({"entry": entry, "facts": None})
                continue
            job, facts = read_run_db(db)
            timings = json.loads(job["timings_json"] or "{}")
            counts = json.loads(job["counts_json"] or "{}")
            prov = timings.get("provenance") or {}
            parser = prov.get("parser_code_sha256") or ""
            rec_parser = ((counts.get("reconcile") or {}).get("parser") or {}).get("code_sha256")
            if not parser.startswith(PARSER_ID) or (rec_parser and not rec_parser.startswith(PARSER_ID)):
                raise Refused(f"{sub}/{name}: parser identity {(parser or rec_parser or 'none')[:12]} is not "
                              f"{PARSER_ID}")
            if prov.get("dps_code_sha256") != want_code:
                raise Refused(f"{sub}/{name}: DPS code {str(prov.get('dps_code_sha256'))[:12]} differs from the "
                              f"frozen build's {want_code[:12]}")
            dvs = json.loads(job["document_version_ids"] or "[]")
            src = dvs[0].get("sha256") if dvs else None
            if src != docs[name]["sha256"]:
                raise Refused(f"{sub}/{name}: run.db source {str(src)[:12]} is not the frozen document's "
                              f"{docs[name]['sha256'][:12]}")
            if (job["workflow"] or "").upper() != workflow:
                raise Refused(f"{sub}/{name}: workflow {job['workflow']!r}, expected {workflow}")
            entry.update({"job_id": job["id"], "state": job["state"], "stage": job["stage"],
                          "error_code": job["error_code"], "error_detail": job["error_detail"], "counts": counts,
                          "parse_run_id": job["parse_run_id"], "spec_version": job["spec_version"],
                          "parser_code_sha256": parser, "dps_code_sha256": prov.get("dps_code_sha256"),
                          "run_db": db.relative_to(out_root).as_posix(), "run_db_sha256": sha256_file(db),
                          "facts": len(facts)})
            entries.append({"entry": entry, "facts": facts})
        plan[sub] = entries
    if not plan:
        raise Refused(f"{out_root}: no fresh/ or holdout/ folder")
    for sub, entries in plan.items():
        tgt = export_root / sub
        tgt.mkdir(parents=True)
        (tgt / "candidate_commit.txt").write_text(head + "\n", encoding="utf-8", newline="\n")
        for e in entries:
            if e["facts"] is not None:
                (tgt / e["entry"]["name"]).mkdir()
                (tgt / e["entry"]["name"] / "facts.json").write_text(
                    json.dumps(e["facts"], indent=1, default=str), encoding="utf-8", newline="\n")
        runs = {"exported_from": out_root.as_posix(), "candidate_commit": head, "parser_identity": PARSER_ID,
                "dps_code_sha256": want_code, "runs": [e["entry"] for e in entries]}
        (tgt / "runs.json").write_text(json.dumps(runs, indent=1, ensure_ascii=False) + "\n", encoding="utf-8",
                                       newline="\n")
    return {"candidate_commit": head, "exported": {s: [e["entry"]["name"] for e in v] for s, v in plan.items()},
            "skipped": skipped}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("out_root", type=Path)
    ap.add_argument("export_root", type=Path)
    ap.add_argument("--frozen-worktree", type=Path, default=Path("C:/Users/vishw/dps-timing/wt-frozen"))
    ap.add_argument("--frozen-candidate", type=Path,
                    default=Path("tests/fixtures/labels/eval/adjudicated-rerun/FROZEN-CANDIDATE.json"))
    a = ap.parse_args(argv)
    try:
        res = export(a.out_root, a.export_root, a.frozen_worktree, a.frozen_candidate)
    except Refused as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    print(json.dumps(res, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
