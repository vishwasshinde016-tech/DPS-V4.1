"""Two-analyst agreement (Part 21.2 step 3): F1 on matched atomic items, critical-field agreement, and an
adjudication workbook listing every difference.
Usage: python goldkit/agreement.py <gold_A.json> <gold_B.json> <adjudication.xlsx>
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import CRITICAL_FIELDS, match, norm, norm_num  # noqa: E402


def compare(a: dict, b: dict) -> dict:
    A, B = a["items"], b["items"]
    pairs = match(A, B)
    tp = len(pairs)
    f1 = 2 * tp / (len(A) + len(B)) if (A or B) else 1.0
    field_diff = []
    for gi, pi, _ in pairs:
        for f in CRITICAL_FIELDS + ["kind"]:
            va, vb = A[gi].get(f), B[pi].get(f)
            same = (norm_num(va) == norm_num(vb)) if f == "threshold" else (norm(va) == norm(vb))
            if not same:
                field_diff.append((A[gi]["gold_id"], B[pi]["gold_id"], f, va, vb))
    only_a = [A[i] for i in range(len(A)) if i not in {p[0] for p in pairs}]
    only_b = [B[i] for i in range(len(B)) if i not in {p[1] for p in pairs}]
    return {
        "items_A": len(A),
        "items_B": len(B),
        "matched": tp,
        "f1": round(f1, 4),
        "critical_field_differences": len(field_diff),
        "only_A": only_a,
        "only_B": only_b,
        "field_diff": field_diff,
    }


if __name__ == "__main__":
    a = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    b = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    r = compare(a, b)
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    for k in ("items_A", "items_B", "matched", "f1", "critical_field_differences"):
        ws.append([k, r[k]])
    for name, rows in (("Only_A", r["only_A"]), ("Only_B", r["only_B"])):
        s = wb.create_sheet(name)
        s.append(["gold_id", "page", "clause", "kind", "quote", "threshold", "ADJUDICATION (KEEP/DROP)", "note"])
        for it in rows:
            s.append(
                [
                    it["gold_id"],
                    it.get("page"),
                    it.get("clause"),
                    it.get("kind"),
                    it.get("quote"),
                    it.get("threshold"),
                    "",
                    "",
                ]
            )
    s = wb.create_sheet("Field_differences")
    s.append(["A_id", "B_id", "field", "A_value", "B_value", "ADJUDICATED_VALUE"])
    for row in r["field_diff"]:
        s.append(list(row) + [""])
    wb.save(sys.argv[3])
    print(
        {k: r[k] for k in ("items_A", "items_B", "matched", "f1", "critical_field_differences")},
        "only_A",
        len(r["only_A"]),
        "only_B",
        len(r["only_B"]),
    )
