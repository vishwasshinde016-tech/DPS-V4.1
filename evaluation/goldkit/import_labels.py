"""Read a filled review workbook into the gold format (JSON).

A gold item comes from every Suggestions row marked CORRECT or EDIT (with the analyst's fixes applied) and
from every row of Missed. The workbook is refused if any page is not ticked as read.
Usage: python goldkit/import_labels.py <filled.xlsx> <out_gold.json>
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import KINDS  # noqa: E402


def rows(ws):
    head = [c.value for c in ws[1]]
    for r in ws.iter_rows(min_row=2, values_only=True):
        if any(v not in (None, "") for v in r):
            yield dict(zip(head, r, strict=False))


def load(path: str) -> dict:
    wb = load_workbook(path, data_only=True)
    meta = {r[0]: r[1] for r in wb["meta"].iter_rows(values_only=True)}
    unread = [r["page"] for r in rows(wb["Pages"]) if str(r.get("read fully (Y)") or "").upper() != "Y"]
    problems = []
    if unread:
        problems.append(f"pages not ticked as read: {unread[:20]}{'…' if len(unread) > 20 else ''}")
    items = []
    for r in rows(wb["Suggestions"]):
        d = str(r.get("DECISION") or "").upper()
        if d not in ("CORRECT", "EDIT", "NOT_A_COVENANT", "DUPLICATE"):
            problems.append(f"{r.get('dps_id')}: no DECISION")
            continue
        if d in ("CORRECT", "EDIT"):
            it = {
                k: r.get(k)
                for k in ("page", "clause", "kind", "quote", "metric", "operator", "threshold", "unit", "currency")
            }
            if d == "EDIT":
                for f in ("kind", "metric", "operator", "threshold", "unit", "currency"):
                    if r.get(f + "_fix") not in (None, ""):
                        it[f] = r[f + "_fix"]
            it["source"] = f"SUGGESTION:{r.get('dps_id')}:{d}"
            it["comment"] = r.get("comment")
            items.append(it)
    for r in rows(wb["Missed"]):
        it = {
            "page": r.get("page"),
            "clause": r.get("clause"),
            "kind": r.get("kind"),
            "quote": r.get("quote (exact from the page)"),
            "metric": r.get("metric"),
            "operator": r.get("operator"),
            "threshold": r.get("threshold"),
            "unit": r.get("unit"),
            "currency": r.get("currency"),
            "frequency": r.get("frequency"),
            "comment": r.get("comment"),
            "source": "MISSED_BY_DPS",
        }
        if not it["quote"] or not it["page"]:
            problems.append(f"Missed row without page or quote: {it}")
            continue
        if it["kind"] and it["kind"] not in KINDS:
            problems.append(f"Missed row with unknown kind {it['kind']}")
        items.append(it)
    for i, it in enumerate(items, start=1):
        it["gold_id"] = f"G{i:04d}"
    return {
        "document": meta.get("document"),
        "sha256": meta.get("sha256"),
        "pages": meta.get("pages"),
        "analyst": meta.get("analyst"),
        "split": meta.get("split"),
        "items": items,
        "problems": problems,
    }


if __name__ == "__main__":
    gold = load(sys.argv[1])
    Path(sys.argv[2]).write_text(json.dumps(gold, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print(f"{len(gold['items'])} gold items; {len(gold['problems'])} problems")
    for p in gold["problems"][:20]:
        print("  PROBLEM:", p)
    sys.exit(1 if gold["problems"] else 0)
