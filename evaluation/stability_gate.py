"""Run-twice stability gate (audit finding 6, 8 Dec 2026).

The model deployment refuses temperature 0, so the same document can give a different answer on a second run (the
Vital Energi certificate was approvable on one run and held on the next). This gate compares two runs of the same
jobs, as `evaluation/run_workflows.py` writes them (`<run>/runs.json`, `<run>/<job>/facts.json`), and fails when:

- a job is missing from either run;
- a job's final state or stage differs (approvability must not depend on the run);
- fewer than `--min-same` of the paired valued facts keep the same metric code.

Facts with a value are paired by (kind, page, exact decimal value), as in the 32ebda2 stability report.

Usage: python evaluation/stability_gate.py <run1> <run2> [--min-same 0.9]   (exit 0 pass, 1 fail)
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path


def _value(v) -> str | None:
    if v in (None, ""):
        return None
    try:
        return format(Decimal(str(v)).normalize(), "f")
    except InvalidOperation:
        return str(v)


def _codes(facts: list[dict]) -> dict[tuple, Counter]:
    """(kind, page, value) -> the metric codes stored for it (several facts can share a key)."""
    out: dict[tuple, Counter] = defaultdict(Counter)
    for f in facts:
        v = _value(f.get("num_value"))
        if v is not None:
            out[(f.get("fact_kind"), f.get("page_no"), v)][f.get("metric_code")] += 1
    return out


def _job(first: list[dict], second: list[dict]) -> dict:
    a, b = _codes(first), _codes(second)
    paired = same = only_a = only_b = 0
    for key in a.keys() | b.keys():
        ca, cb = a.get(key, Counter()), b.get(key, Counter())
        n = min(sum(ca.values()), sum(cb.values()))
        paired += n
        same += min(n, sum((ca & cb).values()))
        only_a += sum(ca.values()) - n
        only_b += sum(cb.values()) - n
    return {"paired": paired, "same_code": same, "only_first": only_a, "only_second": only_b}


def _runs(d: Path) -> dict[str, dict]:
    return {r["name"]: r for r in json.loads((d / "runs.json").read_text(encoding="utf-8"))["runs"]}


def _facts(d: Path, name: str) -> list[dict]:
    p = d / name / "facts.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []


def compare(run1: Path, run2: Path, min_same: float = 0.9) -> dict:
    r1, r2 = _runs(Path(run1)), _runs(Path(run2))
    jobs, ok = {}, True
    for name in sorted(r1.keys() | r2.keys()):
        if name not in r1 or name not in r2:
            jobs[name] = {"missing_in": "first" if name not in r1 else "second"}
            ok = False
            continue
        j = _job(_facts(Path(run1), name), _facts(Path(run2), name))
        j["states"] = [f"{r[name].get('state')}/{r[name].get('stage')}" for r in (r1, r2)]
        j["state_differs"] = j["states"][0] != j["states"][1]
        j["share_same"] = round(j["same_code"] / j["paired"], 4) if j["paired"] else None
        j["pass"] = not j["state_differs"] and (j["share_same"] is None or j["share_same"] >= min_same)
        ok = ok and j["pass"]
        jobs[name] = j
    return {"pass": ok, "min_same": min_same, "jobs": jobs}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run1", type=Path)
    ap.add_argument("run2", type=Path)
    ap.add_argument("--min-same", type=float, default=0.9)
    a = ap.parse_args(argv)
    rep = compare(a.run1, a.run2, a.min_same)
    print(json.dumps(rep, indent=1))
    return 0 if rep["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
