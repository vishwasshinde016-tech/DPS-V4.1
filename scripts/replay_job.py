"""Replay a saved job on the current code without calling the model: its saved model items go through the gates
again (sentences re-read from the same PDF), become fact rows as the worker writes them, and are reconciled against
the job's saved parser run. Prints the facts whose state changed and whether the job would be approvable.

Usage: python scripts/replay_job.py <pdf> <job attempt dir> <out.json> [cp_currency as the job had it]
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def regate(pdf: str, saved: list[dict], cp_currency: str | None = None) -> list[dict]:
    """The saved model items through today's gates and deterministic lanes (no model call); only the model's own
    output is kept from the saved run. Schedule rows read deterministically are kept as saved."""
    from dps.extraction import fast_pass
    from dps.parsing import schedules, structure
    from dps.rules import gates
    from dps.values import periods

    sentences = structure.split_sentences(structure.body_pages(pdf, fast_pass.read(pdf))[0])  # as run_agreement does
    dm = structure.build_map(sentences)
    by_sid = {s.sid: s for s in sentences}
    tags = {n.tag: n for s in sentences for n in s.nums}
    derived = {"reasons", "state", "quote", "pages", "threshold", "value_tag", "clause", "currency"}
    derived |= {"definitions_used", "effective_from", "effective_to", "period_kind"}
    model = [i for i in saved if i.get("sentence_ids")]
    # only what the model itself sent (Stage 1: gates.MODEL_KEYS); everything else is derived again
    regated = gates.apply(
        [{k: v for k, v in i.items() if k not in derived and k in gates.MODEL_KEYS} for i in model], by_sid, tags
    )
    gates.apply_currency(regated, tags, cp_currency)
    gates.link_definitions(regated, dm.definitions, by_sid)
    periods.apply(regated)
    sched = [
        i
        for i in saved
        if not i.get("sentence_ids") and any(str(r).startswith("SCHEDULE_ROW:") for r in i.get("reasons") or [])
    ]
    regated = [i for i in regated if not schedules.replaces(i, sched)]  # as run_agreement does
    return regated + [i for i in saved if not i.get("sentence_ids")]


def main(pdf: str, attempt_dir: str, out_json: str, cp_currency: str | None = None) -> int:
    import pypdfium2 as pdfium

    from dps.rules import reconcile
    from dps.service import worker

    att = Path(attempt_dir)
    saved = json.loads((att / "items.json").read_text(encoding="utf-8"))
    folder = next((att / "udr").glob("dps/*/parse-runs/*"))
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    dvid = manifest["document_version_id"]
    sha = hashlib.sha256(Path(pdf).read_bytes()).hexdigest()
    items = regate(pdf, saved, cp_currency)
    job = {"id": "REPLAY", "cp_id": "REPLAY"}
    before = worker._fact_rows(job, saved, dvid)
    after = worker._fact_rows(job, items, dvid)
    n_pages = len(pdfium.PdfDocument(pdf))
    res_b = reconcile.reconcile(before, folder, "", dvid, sha, n_pages)
    res_a = reconcile.reconcile(after, folder, "", dvid, sha, n_pages)

    def view(rows, res):
        return {
            r["item_key"]: {
                "clause": r["clause"],
                "metric": r["metric_code"],
                "operator": r["operator"],
                "value": None if r["num_value"] is None else str(r["num_value"]),
                "gate": r["state"],
                "state": res.facts[r["id"]]["state"],
                "critical": reconcile.critical(r),
                "reasons": res.facts[r["id"]]["reasons"],
                "links": [x for x in json.loads(r["reasons_json"]) if x.startswith(("LINKED_SOURCE", "OPERATOR_FROM"))],
            }
            for r in rows
        }

    vb, va = view(before, res_b), view(after, res_a)

    def crit(v):
        return sum(x["critical"] and x["state"] != "reconciled" for x in v.values())

    changed = {
        k: {"before": vb.get(k), "after": va.get(k)} for k in sorted(set(vb) | set(va)) if vb.get(k) != va.get(k)
    }
    report = {
        "pdf": pdf,
        "sha256": sha,
        "parse_run": folder.name,
        "facts": [len(vb), len(va)],
        "reconciled": [
            sum(v["state"] == "reconciled" for v in vb.values()),
            sum(v["state"] == "reconciled" for v in va.values()),
        ],
        "unresolved_critical": [crit(vb), crit(va)],
        "approvable": [res_b.approvable, res_a.approvable],
        "changed": changed,
        "still_blocked": {k: v for k, v in va.items() if v["critical"] and v["state"] != "reconciled"},
    }
    Path(out_json).write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("facts", "reconciled", "unresolved_critical", "approvable")}))
    for v in changed.values():
        b, a = v["before"] or {}, v["after"] or {}
        print(
            f"CHANGED {a.get('clause') or b.get('clause')} {a.get('operator')} {a.get('value')}: "
            f"{b.get('gate')}/{b.get('state')} -> {a.get('gate')}/{a.get('state')} {a.get('links')}"
        )
    for v in report["still_blocked"].values():
        print(f"BLOCKED {v['clause']} {v['operator']} {v['value']}: {[r[:90] for r in v['reasons']][:3]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
