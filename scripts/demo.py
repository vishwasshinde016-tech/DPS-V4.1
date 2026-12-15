"""Demo: real covenant documents (docs/samples) through DPS and a local copy of the CTS contract.

    python scripts/demo.py [out dir]                     the 4-document showcase (one per flow)
    python scripts/demo.py [out dir] --all               all documents in docs/samples/manifest.json, in its order
    python scripts/demo.py [out dir] --flow amendment    every document of one flow (repeatable)
    python scripts/demo.py [out dir] --doc onb-aed440m   one document by its manifest name (repeatable)

Default out dir: out/demo. The documents, their CP ids and the outcome of the reference live run come from
docs/samples/manifest.json.

Per document, as Core would in CTS:
1. the fake CTS runs (fake_cts_api.fake_cts: SQLite file <out>/cts.db with the error_message column, local HTTP);
2. the upload is recorded (cov_document_upload) and a cov_document_job inserted (status PENDING);
3. one DPS bridge step runs (dps.cts.bridge.process_one): claim, read, engine, POST, COMPLETED or ERROR.
DPS reads no approved covenants (meetings 9-10 Dec 2026: "DPS only extracts"): each document is read on its own.

A document the manifest marks "in_repository": false (too large for git) is run only when its file has been placed at
its path; otherwise it is listed as NOT_RUN. After the run: <out>/report.json
(the format evaluation/build_codex_packet.py
reads), the tables of scripts/demo_show.py, and per document this run's status, seconds, covenant rows and figures next
to the reference run's. DPS_WORK_DIR is <out>/work; a rerun into the same out dir may reuse the engine's earlier answer
for an unchanged document, so use a new out dir for a fresh read.

Needs the live engine settings from the environment: Azure OpenAI (AZURE_* variables or DPS_ENV_FILE) and Parser
Version One (DPS_PARSER_HOME, DPS_PARSER_MODELS). Nothing is written to any real CTS database. Exit code 0 when every
run document ends with the reference run's status and CTS holds no DPS table; 1 otherwise; 2 when a setting or a
sample file is missing or changed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "src", ROOT, ROOT / "tests" / "fakes"):  # run from a checkout without an install
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
SAMPLES = ROOT / "docs" / "samples"
FLOWS = ("onboarding", "amendment", "monitoring-certificate", "monitoring-statements")


def load_manifest(samples: Path = SAMPLES) -> list[dict]:
    return json.loads((samples / "manifest.json").read_text(encoding="utf-8"))["documents"]


def plan(manifest: list[dict], flows: list[str] | None = None, everything: bool = False,
         names: list[str] | None = None) -> list[dict]:  # fmt: skip
    """The documents to run, in manifest order: all, the named ones, those of the given flows, or the showcase."""
    if everything:
        want = {d["name"] for d in manifest}
    elif names:
        known = {d["name"] for d in manifest}
        unknown = sorted(set(names) - known)
        if unknown:
            raise SystemExit(f"unknown document(s) {unknown}; names: {', '.join(sorted(known))}")
        want = set(names)
    elif flows:
        want = {d["name"] for d in manifest if d["flow"] in flows}
    else:
        want = {d["name"] for d in manifest if d.get("showcase")}
    return [d for d in manifest if d["name"] in want]


def present(d: dict, samples: Path = SAMPLES) -> bool:
    return (samples / d["file"]).is_file()


def check_samples(docs: list[dict], samples: Path = SAMPLES) -> list[str]:
    """Each document in the repository exists and is the file the manifest names (SHA-256). A document kept out of
    the repository is checked only when its file has been placed."""
    problems = []
    for d in docs:
        f = samples / d["file"]
        if not f.is_file():
            if d.get("in_repository", True):
                problems.append(f"{d['name']}: sample file missing: docs/samples/{d['file']}")
        elif hashlib.sha256(f.read_bytes()).hexdigest() != d["sha256"]:
            problems.append(f"{d['name']}: docs/samples/{d['file']} differs from the manifest (SHA-256)")
    return problems


def check_engine() -> list[str]:
    """The live engine's settings are present. Only presence is checked; no setting is read or printed."""
    from dps.extraction import extractor
    from dps.rules import reconcile

    problems = []
    if not extractor.settings_path().exists() and not all(os.environ.get(k) for k in extractor.AZURE_KEYS):
        problems.append(f"Azure OpenAI settings: set {', '.join(extractor.AZURE_KEYS)} or DPS_ENV_FILE")
    for what in (reconcile.parser_home, reconcile.parser_models):
        try:
            if not what().is_dir():
                problems.append(f"Parser Version One: {what.__name__} folder does not exist")
        except reconcile.ParserConfigError as e:
            problems.append(f"Parser Version One: {e}")
    return problems


def _row(d: dict, jid: str, got, cdb: Path, secs: float) -> dict:
    from fake_cts_api import fake_cts

    j = fake_cts.job(cdb, jid)
    covs = fake_cts.covenants(cdb, jid)
    values = fake_cts.staging_values(cdb, jid)
    snaps = [bridge_evidence(c["snapshot"]) for c in covs]
    dps = (snaps[0].get("dpsJob") if snaps else None) or {}
    return {
        "name": d["name"],
        "flow": d["flow"],
        "file": d["file"],
        "cp_id": d["cp_id"],
        "type_of_job": d["type_of_job"],
        "job_id": jid,
        "claimed": got == jid,
        "status": j["status"],
        "message": j.get("error_message"),
        "dps_state": f"{dps.get('state')}/{dps.get('stage')}" if dps else None,
        "covenants_saved": len(covs),
        "financial_covenants": sum(bool(c["condition_expression"]) for c in covs),
        "staging_values_saved": len(values),
        "covenants_needing_check": sum(bool(s.get("needsCheck")) for s in snaps),
        "values_needing_check": sum(bool(v["payload"].get("needsCheck")) for v in values),
        "covenants_with_evidence": sum(
            any(e.get("page") and e.get("quote") for e in s.get("evidence", [])) for s in snaps
        ),
        "values_with_page_and_quote": sum(bool(v["payload"].get("page") and v["payload"].get("quote")) for v in values),
        "seconds": secs,
        "expected": d.get("expected"),
    }


def bridge_evidence(snapshot: dict) -> dict:
    """A covenant's evidence row in DPS's table (by snapshotJson.evidenceId), as the CTS View button reads it."""
    from dps.cts import bridge

    return (snapshot.get("evidenceId") and bridge.evidence_detail(snapshot["evidenceId"])) or {}


def compare(report: list[dict]) -> str:
    """This run next to the reference run, one line per document."""
    head = f"{'document':28} {'status (reference)':24} {'seconds (ref)':15} {'covenants (ref)':16} figures (ref)"
    lines = ["", "This run against the reference run (docs/samples/manifest.json 'expected'):", "", head]
    for r in report:
        x = r.get("expected") or {}
        if r["status"] == "NOT_RUN":
            lines.append(f"{r['name']:28} NOT_RUN: {r['message']}")
            continue
        lines.append(
            f"{r['name']:28} {str(r['status']) + ' (' + str(x.get('status')) + ')':24} "
            f"{str(r['seconds']) + ' (' + str(x.get('seconds')) + ')':15} "
            f"{str(r['covenants_saved']) + ' (' + str(x.get('covenants_saved')) + ')':16} "
            f"{r['staging_values_saved']} ({x.get('staging_values_saved')})"
        )
    lines.append("Certificates: the reference run sent certificate statements as covenant rows; they are figures now.")
    return "\n".join(lines)


def run(out: Path, docs: list[dict], samples: Path = SAMPLES, show_rows: int = 5) -> dict:
    """Run the documents in order against a fresh fake CTS in <out>; returns the report."""
    out.mkdir(parents=True, exist_ok=True)
    cdb = out / "cts.db"
    for stale in (cdb, out / "cts.db-wal", out / "cts.db-shm"):
        stale.unlink(missing_ok=True)
    os.environ["DPS_WORK_DIR"] = str(out / "work")
    import importlib

    from sqlalchemy import create_engine

    from dps.cts import bridge

    # fake_cts_api ships only with the development tree (the CTS handoff copy has no fake CTS)
    fake_cts = importlib.import_module("fake_cts_api.fake_cts")

    token, password = os.urandom(16).hex(), os.urandom(16).hex()
    srv, base = fake_cts.serve(cdb, token, extras=True, user="dps-service", password=password)
    cts = create_engine(f"sqlite:///{cdb.as_posix()}", future=True)
    api = bridge.CtsApi(base, user="dps-service", password=password)  # logs in as against the real CTS
    report: list[dict] = []
    try:
        for d in docs:
            if not present(d, samples):
                report.append({"name": d["name"], "flow": d["flow"], "file": d["file"], "status": "NOT_RUN",
                               "message": d.get("why_not") or "file not in docs/samples", "claimed": None,
                               "expected": d.get("expected")})  # fmt: skip
                print(f"{d['name']}: not run ({report[-1]['message']})", flush=True)
                continue
            did = fake_cts.add_document(cdb, samples / d["file"], d["cp_id"])
            jid = fake_cts.add_job(cdb, did, d["cp_id"], d["type_of_job"])
            print(f"{d['name']}: job {jid} ({d['type_of_job']}, {d['file']})", flush=True)
            t0 = time.perf_counter()
            got = bridge.process_one(cts, api)
            row = _row(d, jid, got, cdb, round(time.perf_counter() - t0, 1))
            report.append(row)
            print(f"  -> {row['status']}: {row['covenants_saved']} covenant rows, {row['staging_values_saved']} "
                  f"figures, {row['seconds']} s", flush=True)  # fmt: skip
            (out / "report.json").write_text(json.dumps({"jobs": report}, indent=1), encoding="utf-8")
        with sqlite3.connect(cdb) as c:
            tables = sorted(r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'"))
        ran = [r for r in report if r["status"] != "NOT_RUN"]
        summary = {
            "jobs": len(ran),
            "not_run": [r["name"] for r in report if r["status"] == "NOT_RUN"],
            "statuses": dict(Counter(r["status"] for r in ran)),
            "all_claimed": all(r["claimed"] for r in ran),
            "as_reference": all(r["status"] == (r.get("expected") or {}).get("status") for r in ran),
            "tables_in_cts": tables,
            "api_calls": len(srv.RequestHandlerClass.calls),
            "seconds": round(sum(r["seconds"] for r in ran), 1),
            "reference_seconds": round(sum((r.get("expected") or {}).get("seconds") or 0 for r in ran), 1),
        }
        result = {"summary": summary, "jobs": ran}  # report.json: the jobs that ran (evaluation/build_codex_packet.py)
        (out / "report.json").write_text(json.dumps({**result, "not_run": summary["not_run"]}, indent=1),
                                         encoding="utf-8")  # fmt: skip
    finally:
        srv.shutdown()
    if show_rows:
        from scripts.demo_show import show

        show(out, show_rows)
    print(compare(report))
    print(json.dumps(summary))
    return {**result, "all": report}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("out", nargs="?", type=Path, default=Path("out/demo"), help="output folder (default out/demo)")
    ap.add_argument("--all", action="store_true", help="run every document in the manifest")
    ap.add_argument("--flow", action="append", choices=FLOWS, help="run every document of this flow (repeatable)")
    ap.add_argument("--doc", action="append", help="run one document by its manifest name (repeatable)")
    ap.add_argument("--rows", type=int, default=5, help="covenant rows printed per job (0: no tables)")
    a = ap.parse_args(argv)
    docs = plan(load_manifest(), a.flow, a.all, a.doc)
    problems = check_samples(docs) + check_engine()
    if problems:
        print("demo not started:\n  " + "\n  ".join(problems))
        return 2

    s = run(a.out.resolve(), docs, show_rows=a.rows)["summary"]
    ok = s["all_claimed"] and s["as_reference"] and not any(t.startswith("cov_dps_") for t in s["tables_in_cts"])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
