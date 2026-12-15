"""Where DPS spends time and tokens: a report from the Phoenix traces of one project (one trace per CTS job).

Usage: python scripts/phoenix_report.py [project] [--since 2026-12-10T15:00] [--out docs/architecture/token-matrix]
       (Phoenix at DPS_PHOENIX_URL, default http://localhost:6006)

Per job: document, type, file type, wall time, model calls, input / cached / output / reasoning tokens, cost, the
time of the main steps (Parser V1, text lane, scan lane, model calls, residual pass), and per AI step where the
tokens went (pack extraction, residual pass, scan-lane vision, scan-lane OCR text, certificate, statements).
Prices are the gpt-6.1-sol list prices used in docs/operations/tracing.md (USD per million tokens);
change PRICE when they change.
Writes <out>.md and <out>.json.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime
from pathlib import Path

PRICE = {"input": 2.00, "cached": 0.10, "output": 10.00}  # USD per 1M tokens (list price, docs/operations/tracing.md)

# span name prefix -> the AI step an LLM call belongs to (the nearest ancestor that matches wins)
AI_STEP = [
    ("residual pass", "text lane: residual pass"),
    ("pack ", "text lane: pack extraction"),
    ("vision reader", "scan lane: page images (vision)"),
    ("scan text reader", "scan lane: OCR text"),
    ("certificate: read reported figures", "certificate: reported figures"),
    ("financial statements: read figures", "statements: line items"),
]
# span name prefix -> step whose duration is reported
STEP = [
    ("Parser V1 (ctsdps) parse", "Parser V1 parse"),
    ("text lane (run_full)", "text lane"),
    ("scan lane (run_scan2)", "scan lane"),
    ("model calls:", "model calls (packs)"),
    ("residual pass", "residual pass"),
    ("fast pass: read pages", "fast pass"),
    ("schedule rows: targeted OCR", "targeted OCR"),
    ("certificate: read reported figures", "certificate step"),
    ("financial statements: read figures", "statements step"),
    ("Parser V1 reconciliation (all facts)", "reconciliation"),
]


def _spans(base: str, project: str) -> list[dict]:
    out, cursor = [], None
    while True:
        q = {"limit": 1000, **({"cursor": cursor} if cursor else {})}
        url = f"{base}/v1/projects/{urllib.parse.quote(project)}/spans?{urllib.parse.urlencode(q)}"
        with urllib.request.urlopen(url, timeout=60) as r:
            d = json.loads(r.read().decode("utf-8"))
        out += d["data"]
        cursor = d.get("next_cursor")
        if not cursor:
            return out


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s)


def _secs(s: dict) -> float:
    return (_t(s["end_time"]) - _t(s["start_time"])).total_seconds()


def _match(name: str, table) -> str | None:
    return next((label for prefix, label in table if name.startswith(prefix)), None)


def report(spans: list[dict], since: str | None = None) -> list[dict]:
    by_trace: dict[str, list[dict]] = defaultdict(list)
    for s in spans:
        by_trace[s["context"]["trace_id"]].append(s)
    jobs = []
    for ss in by_trace.values():
        root = next((s for s in ss if s["name"].startswith("CTS job") and not s["parent_id"]), None)
        if not root or (since and root["start_time"] < since):
            continue
        by_id = {s["context"]["span_id"]: s for s in ss}
        a = root["attributes"]
        doc = a.get("dps.document") or root["name"].split(": ", 1)[-1]
        job = {"document": doc, "type": a.get("dps.cts.type_of_job"), "file": Path(doc).suffix.lstrip(".").lower(),
               "status": a.get("dps.cts.final_status"), "start": root["start_time"], "seconds": round(_secs(root), 1),
               "llm_calls": 0, "input": 0, "cached": 0, "output": 0, "reasoning": 0, "llm_seconds": 0.0,
               "steps": defaultdict(float), "ai": defaultdict(lambda: defaultdict(float)),
               "packs": 0, "residual_packs": 0,
               "images": 0, "errors": sum(1 for s in ss if s["status_code"] == "ERROR")}  # fmt: skip
        for s in ss:
            step = _match(s["name"], STEP)
            if step:
                job["steps"][step] += _secs(s)
            if s["name"].startswith("pack ") and not s["name"].endswith("(hedge)"):
                job["packs" if _ai_step(s, by_id) == "text lane: pack extraction" else "residual_packs"] += 1
            if s["span_kind"] != "LLM":
                continue
            at = s["attributes"]
            tin, tout = at.get("llm.token_count.prompt") or 0, at.get("llm.token_count.completion") or 0
            cached = at.get("llm.token_count.prompt_details.cache_read") or 0
            reason = at.get("llm.token_count.completion_details.reasoning") or 0
            job["llm_calls"] += 1
            job["input"] += tin
            job["cached"] += cached
            job["output"] += tout
            job["reasoning"] += reason
            job["llm_seconds"] += _secs(s)
            job["images"] += at.get("dps.llm.images") or 0
            label = _ai_step(s, by_id)
            g = job["ai"][label or "other"]
            g["calls"] += 1
            g["input"] += tin
            g["cached"] += cached
            g["output"] += tout
            g["reasoning"] += reason
            g["cost"] += _cost(tin, cached, tout)
        job["cost"] = round(_cost(job["input"], job["cached"], job["output"]), 4)
        job["steps"] = {k: round(v, 1) for k, v in job["steps"].items()}
        job["ai"] = {k: {kk: round(vv, 4) for kk, vv in v.items()} for k, v in job["ai"].items()}
        job["llm_seconds"] = round(job["llm_seconds"], 1)
        jobs.append(job)
    return sorted(jobs, key=lambda j: j["start"])


def _ai_step(s: dict, by_id: dict) -> str | None:
    """The AI step of a span: AI_STEP's first entry that any ancestor (or the span itself) matches, so a residual-pass
    pack counts as residual pass, not as pack extraction."""
    names, p = [], s
    while p is not None:
        names.append(p["name"])
        p = by_id.get(p["parent_id"]) if p["parent_id"] else None
    return next((label for prefix, label in AI_STEP if any(n.startswith(prefix) for n in names)), None)


def _cost(tin: float, cached: float, tout: float) -> float:
    return ((tin - cached) * PRICE["input"] + cached * PRICE["cached"] + tout * PRICE["output"]) / 1e6


def markdown(jobs: list[dict], project: str) -> str:
    tot = {k: sum(j[k] for j in jobs) for k in ("seconds", "llm_calls", "input", "cached", "output", "reasoning",
                                                  "cost")}  # fmt: skip
    lines = [f"# Token and time matrix (Phoenix project `{project}`, {len(jobs)} jobs)", "",
             f"Prices: input ${PRICE['input']}/M, cached input ${PRICE['cached']}/M, output ${PRICE['output']}/M "
             "(list price; output includes reasoning tokens).", "",
             "## Per document", "",
             "| Document | Type | File | Status | Wall s | Model calls | Packs | Images | Input tok | Cached | "
             "Output tok | Reasoning | Cost $ |",
             "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]  # fmt: skip
    for j in jobs:
        lines.append(f"| {j['document']} | {j['type']} | {j['file']} | {j['status']} | {j['seconds']} | "
                     f"{j['llm_calls']} | {j['packs']} | {j['images']} | {j['input']:,} | {j['cached']:,} | "
                     f"{j['output']:,} | {j['reasoning']:,} | {j['cost']:.3f} |")  # fmt: skip
    lines.append(f"| **Total** | | | | {tot['seconds']:.0f} | {tot['llm_calls']} | | | {tot['input']:,} | "
                 f"{tot['cached']:,} | {tot['output']:,} | {tot['reasoning']:,} | {tot['cost']:.3f} |")  # fmt: skip
    ai: dict[str, dict] = defaultdict(lambda: defaultdict(float))
    for j in jobs:
        for k, v in j["ai"].items():
            for kk, vv in v.items():
                ai[k][kk] += vv
    lines += ["", "## Where the tokens go (all jobs, by AI step)", "",
              "| AI step | Calls | Input tok | Cached | Output tok | Reasoning | Cost $ | Share of cost |",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]  # fmt: skip
    for k, v in sorted(ai.items(), key=lambda x: -x[1]["cost"]):
        share = v["cost"] / tot["cost"] * 100 if tot["cost"] else 0
        lines.append(f"| {k} | {v['calls']:.0f} | {v['input']:,.0f} | {v['cached']:,.0f} | {v['output']:,.0f} | "
                     f"{v['reasoning']:,.0f} | {v['cost']:.3f} | {share:.0f}% |")  # fmt: skip
    in_cost = sum((v["input"] - v["cached"]) * PRICE["input"] + v["cached"] * PRICE["cached"] for v in ai.values())
    lines += ["", f"Cost split: input {in_cost / 1e6:.3f} $, output {tot['output'] * PRICE['output'] / 1e6:.3f} $ "
              f"({tot['output'] * PRICE['output'] / 1e6 / tot['cost'] * 100 if tot['cost'] else 0:.0f}% of the cost "
              f"is output). Cache hit on input: {tot['cached'] / tot['input'] * 100 if tot['input'] else 0:.0f}%.", "",
              "## Time per step (seconds)", "",
              "| Document | Wall | Parser V1 parse | Text lane | Model calls (packs) | Residual pass | Scan lane | "
              "Targeted OCR | Certificate | Statements | Reconciliation |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]  # fmt: skip
    cols = ["Parser V1 parse", "text lane", "model calls (packs)", "residual pass", "scan lane", "targeted OCR",
            "certificate step", "statements step", "reconciliation"]  # fmt: skip
    for j in jobs:
        cells = " | ".join(str(j["steps"].get(c, "")) for c in cols)
        lines.append(f"| {j['document']} | {j['seconds']} | {cells} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("project", nargs="?", default=os.environ.get("DPS_TRACE_PROJECT", "dps-v2"))
    ap.add_argument("--since", help="only jobs started at or after this ISO time (UTC)")
    ap.add_argument("--out", type=Path, default=Path("docs/architecture/token-matrix"))
    a = ap.parse_args(argv)
    base = os.environ.get("DPS_PHOENIX_URL", "http://localhost:6006").rstrip("/")
    jobs = report(_spans(base, a.project), a.since)
    if not jobs:
        print("no CTS job traces found", file=sys.stderr)
        return 1
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.with_suffix(".json").write_text(json.dumps(jobs, indent=1), encoding="utf-8")
    md = markdown(jobs, a.project)
    a.out.with_suffix(".md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
