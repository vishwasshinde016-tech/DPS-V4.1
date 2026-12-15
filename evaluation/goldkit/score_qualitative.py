"""Score qualitative duties (notices, consents, restrictions, deliveries) in saved DPS runs against the source-checked
development examples in labels/answer-set/qualitative/*.jsonl.

A record is FOUND when a DPS fact cites the same text (quote overlap >= 0.5, within one page) and is split ACCEPTED /
REVIEW like the numeric scorer; else MISSING. Development evidence only: the examples were chosen after DPS runs.

Usage: python goldkit/score_qualitative.py <runs.json> <out.json>   (the runs.json format of score_answer_set.py)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import score_answer_set as S  # noqa: E402
from common import quote_overlap  # noqa: E402

QUAL = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "labels" / "answer-set" / "qualitative"


def score(records: list[dict], facts: list[dict]) -> list[dict]:
    out = []
    for r in records:
        best = max(
            (
                (quote_overlap(r["quote"], f["quote"]), f)
                for f in facts
                if not (f["page"] and abs(int(f["page"]) - int(r["page"])) > 1)
            ),
            key=lambda x: x[0],
            default=(0, None),
        )
        ov, f = best
        if f is None or ov < 0.5:
            out.append({"clause": r["clause"], "duty_type": r["duty_type"], "outcome": "MISSING"})
        else:
            out.append(
                {
                    "clause": r["clause"],
                    "duty_type": r["duty_type"],
                    "outcome": "FOUND",
                    "disposition": "ACCEPTED" if S._accepted(f) else "REVIEW",
                    "fact_clause": f["clause"],
                }
            )
    return out


def main(runs_json: str, out_path: str) -> None:
    spec = json.loads(Path(runs_json).read_text(encoding="utf-8"))
    report = []
    for run in spec["runs"]:
        qfile = QUAL / f"{run['document']}.jsonl"
        if not qfile.exists():
            continue
        records = [json.loads(x) for x in qfile.read_text(encoding="utf-8").splitlines() if x.strip()]
        p = run.get("persisted")
        facts, _ = (
            S.facts_persisted(p["db_url"], p["job_id"])
            if p
            else S.facts_reconstructed(Path(run["attempt_dir"]), spec["documents"][run["document"]]["pdf"])
        )
        res = score(records, facts)
        report.append({"label": run["label"], "results": res, "found": sum(x["outcome"] == "FOUND" for x in res)})
        print(
            run["label"], f"{report[-1]['found']}/{len(res)}", [x["clause"] for x in res if x["outcome"] == "MISSING"]
        )
    Path(out_path).write_text(json.dumps(report, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main(*sys.argv[1:])
