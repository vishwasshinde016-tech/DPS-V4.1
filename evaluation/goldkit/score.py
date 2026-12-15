"""Score a DPS run against an adjudicated gold file (Part 12.2, D18, D53).

Metrics: recall, precision, critical-field exactness, unflagged error rate, each with a 95% upper bound on
the failure rate (exact binomial; 0 failures of n gives about 3/n). For HOLDOUT documents only the aggregate
numbers are printed, never the missed items, so the holdout cannot leak into tuning.
Usage: python goldkit/score.py <gold.json> <dps_items.json> [--show-misses]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import CRITICAL_FIELDS, match, norm, norm_num, upper_bound  # noqa: E402


def score(gold: dict, pred: list[dict]) -> dict:
    G = gold["items"]
    pairs = match(G, pred)
    matched_g = {gi for gi, _, _ in pairs}
    matched_p = {pi for _, pi, _ in pairs}
    misses = [G[i] for i in range(len(G)) if i not in matched_g]
    extras = [pred[i] for i in range(len(pred)) if i not in matched_p]

    crit_total = crit_wrong = 0
    unflagged_wrong = 0
    wrong_examples = []
    for gi, pi, _ in pairs:
        g, p = G[gi], pred[pi]
        if g.get("kind") != "FINANCIAL" and not g.get("threshold"):
            continue
        crit_total += 1
        diffs = []
        for f in CRITICAL_FIELDS:
            gv, pv = g.get(f), p.get(f)
            if gv in (None, ""):
                continue
            same = norm_num(gv) == norm_num(pv) if f == "threshold" else norm(gv) == norm(pv)
            if not same:
                diffs.append((f, gv, pv))
        if diffs:
            crit_wrong += 1
            if p.get("state") not in ("NEEDS_CONFIRMATION", "UNRESOLVED"):
                unflagged_wrong += 1
            wrong_examples.append({"gold_id": g["gold_id"], "diffs": diffs, "dps_state": p.get("state")})
    n = len(G)
    return {
        "document": gold.get("document"),
        "split": gold.get("split"),
        "gold_items": n,
        "dps_items": len(pred),
        "matched": len(pairs),
        "recall": round(len(pairs) / n, 4) if n else None,
        "recall_miss_rate_upper95": upper_bound(len(misses), n),
        "precision": round(len(pairs) / len(pred), 4) if pred else None,
        "critical_items": crit_total,
        "critical_wrong": crit_wrong,
        "critical_exactness": round(1 - crit_wrong / crit_total, 4) if crit_total else None,
        "critical_error_upper95": upper_bound(crit_wrong, crit_total),
        "unflagged_critical_errors": unflagged_wrong,
        "misses": misses,
        "extras_count": len(extras),
        "wrong_examples": wrong_examples,
    }


if __name__ == "__main__":
    gold = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    pred = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    r = score(gold, pred)
    holdout = str(r.get("split")).lower() == "holdout"
    print(json.dumps({k: v for k, v in r.items() if k not in ("misses", "wrong_examples")}, indent=2, default=str))
    if "--show-misses" in sys.argv:
        if holdout:
            print("holdout document: item-level misses are not shown (Part 21.2, rule 5)")
        else:
            for m in r["misses"]:
                print(
                    "MISS", m.get("gold_id"), m.get("page"), m.get("clause"), m.get("kind"), str(m.get("quote"))[:100]
                )
            for w in r["wrong_examples"]:
                print("WRONG", w)
