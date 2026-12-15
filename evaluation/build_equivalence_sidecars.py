"""Bind adjudicated metric equivalences to independent keys (draft packet addendum, 2026-12-07; not yet issued).

After the independent keys are adjudicated and frozen, the adjudicator decides, record by record, whether a key
record whose DPS fact carries another metric code (METRIC_CODE_DIFFERS) is that code. The decisions arrive as one CSV
(tests/fixtures/labels/review-packet-addendum-2026-12-07-DRAFT/equivalence-template.csv columns). This tool writes, for
each key
document, `<doc>.equivalence.json` beside its key, bound to the key's exact bytes (key_sha256), and validates every
mapping with the scorer's own loader (evaluation/score_independent.load_equivalence). Keys are never rewritten.

Refusals (exit 2, nothing written): an unknown document, a row whose key_sha256 is not the key's, a CSV adjudicator
who is not the key's adjudicator, a decision other than approve/reject, or a key that is not an independent key.
Rejected rows are kept in the report and never applied. Mappings the loader does not apply are listed with reasons.

Usage: python -I evaluation/build_equivalence_sidecars.py <decisions.csv> <keys dir> <report.json>
"""

from __future__ import annotations

import csv
import importlib.util
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DIMENSIONS = ("clause", "facility", "period_end", "basis", "unit", "role")


def _load_scorer():
    spec = importlib.util.spec_from_file_location("score_independent_sidecars", HERE / "score_independent.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_SI = _load_scorer()  # one instance, so its Refused is the one main() catches


def _scorer():
    return _SI


def build(decisions: Path, keys: Path, report: Path) -> dict:
    si = _scorer()
    rows = list(csv.DictReader(decisions.open(encoding="utf-8-sig")))
    by_doc: dict[str, list[dict]] = {}
    for r in rows:
        if r.get("decision") not in ("approve", "reject"):
            raise si.Refused(f"{r.get('document')}/{r.get('record_id')}: decision must be approve or reject")
        by_doc.setdefault(r["document"], []).append(r)
    out = {}
    for doc, rs in sorted(by_doc.items()):
        key = keys / f"{doc}.jsonl"
        if not key.exists():
            raise si.Refused(f"{doc}: no independent key at {key}")
        head, recs = si.load_key(key)  # refuses a draft or a key without reviewer and different adjudicator
        adj, key_sha = head.get("adjudicator"), si.sha256_file(key)
        for r in rs:
            if r.get("key_sha256") != key_sha:  # the decision was made against these exact key bytes
                raise si.Refused(f"{doc}/{r.get('record_id')}: key_sha256 {str(r.get('key_sha256'))[:12]!r} is not "
                                 f"the frozen key's {key_sha[:12]}")  # fmt: skip
            if r.get("adjudicator") != adj:
                raise si.Refused(f"{doc}/{r.get('record_id')}: adjudicator {r.get('adjudicator')!r} is not {adj!r}")
        approved = [r for r in rs if r["decision"] == "approve"]
        side = {
            "key_file": key.name,
            "key_sha256": si.sha256_file(key),
            "adjudicator": adj,
            "approved_on": max(r.get("date") or "" for r in approved) if approved else None,
            "mappings": [
                {"record_id": r["record_id"], "dps_metric_code": r["dps_metric_code"], "approved_by": r["adjudicator"],
                 "evidence": r.get("evidence"), **{d: r.get(d) or "" for d in DIMENSIONS}}
                for r in approved
            ],
        }  # fmt: skip
        path = key.with_name(key.stem + ".equivalence.json")
        path.write_text(json.dumps(side, indent=1, ensure_ascii=False), encoding="utf-8")
        check = si.load_equivalence(key, head, [dict(x) for x in recs])  # the scorer's own rules decide what applies
        out[doc] = {
            "sidecar": path.name,
            "key_sha256": side["key_sha256"],
            "approved_rows": len(approved),
            "rejected_rows": [r["record_id"] for r in rs if r["decision"] == "reject"],
            "applied": check["applied"],
            "not_applied": check["mismatches"],
        }
    report.write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    return out


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    si = _scorer()
    try:
        res = build(Path(args[0]), Path(args[1]), Path(args[2]))
    except si.Refused as e:
        print(f"REFUSED: {e}")
        return 2
    for doc, r in res.items():
        print(
            doc, "applied", len(r["applied"]), "not applied", len(r["not_applied"]), "rejected", len(r["rejected_rows"])
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
