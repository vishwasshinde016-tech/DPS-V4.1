"""Covenant-facts scope rows for the independent adjudicator, and the scope sidecars built from the decided rows
(owner decision 8 Dec 2026, labels/independent/COVENANT-SCOPE-RULE.md).

  propose <keys dir> <rows.csv>                  one row per record of every frozen key, in_scope left empty
  build <decided.csv> <keys dir> <report.json>   writes <doc>.scope.json beside each key (bound to its SHA-256)

build refuses (exit 2, nothing written) a row whose key_sha256 is not the frozen key's, an adjudicator who is not the
key's, an in_scope other than yes/no, an empty reason, a record of a key left undecided, or a must_block record put
out of scope. Keys are never changed; the scorer validates each sidecar again (score_independent.load_scope).
"""

from __future__ import annotations

import csv
import importlib.util
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RULE_FILE = "tests/fixtures/labels/independent/COVENANT-SCOPE-RULE.md"
_spec = importlib.util.spec_from_file_location("score_independent", HERE / "score_independent.py")
SI = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(SI)
Refused = SI.Refused
COLUMNS = ["document", "record_id", "key_sha256", "kind", "metric", "value", "operator", "page", "quote", "critical",
           "in_scope", "reason", "adjudicator", "date"]  # fmt: skip


def _keys(keys: Path) -> dict[str, tuple[Path, dict, list[dict]]]:
    out = {}
    for p in sorted(keys.glob("*.jsonl")):
        head, recs = SI.load_key(p)
        out[head["document"]] = (p, head, recs)
    return out


def propose(keys: Path, rows_csv: Path) -> int:
    n = 0
    with rows_csv.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        for doc, (p, _, recs) in _keys(keys).items():
            sha = SI.sha256_file(p)
            for r in recs:
                w.writerow({"document": doc, "record_id": r["id"], "key_sha256": sha, "kind": r.get("kind"),
                            "metric": r.get("metric"), "value": r.get("value"), "operator": r.get("operator"),
                            "page": r.get("page"), "quote": r.get("quote"), "critical": r.get("critical")})  # fmt: skip
                n += 1
    return n


def build(decided_csv: Path, keys: Path, report: Path) -> dict:
    rows = list(csv.DictReader(decided_csv.open(encoding="utf-8-sig")))
    by_doc: dict[str, dict[str, dict]] = {}
    for r in rows:
        by_doc.setdefault(r["document"], {})[r["record_id"]] = r
    sides, counts = {}, {}
    for doc, (p, head, recs) in _keys(keys).items():
        got, sha, adj = by_doc.get(doc, {}), SI.sha256_file(p), head.get("adjudicator")
        decisions = []
        for rec in recs:
            r = got.get(rec["id"])
            if r is None:
                raise Refused(f"{doc}: record {rec['id']} undecided")
            if r["key_sha256"] != sha:
                raise Refused(f"{doc} {rec['id']}: key_sha256 is not the frozen key's")
            if r["adjudicator"] != adj:
                raise Refused(f"{doc} {rec['id']}: adjudicator {r['adjudicator']!r} is not the key's {adj!r}")
            if r["in_scope"] not in ("yes", "no"):
                raise Refused(f"{doc} {rec['id']}: in_scope must be yes or no, not {r['in_scope']!r}")
            if not r["reason"].strip():
                raise Refused(f"{doc} {rec['id']}: a reason is required")
            if rec.get("kind") == "must_block" and r["in_scope"] == "no":
                raise Refused(f"{doc} {rec['id']}: a must_block record is always in scope")
            decisions.append({"record_id": rec["id"], "in_scope": r["in_scope"] == "yes", "reason": r["reason"],
                              "decided_by": r["adjudicator"], "date": r["date"]})  # fmt: skip
        unknown = set(got) - {rec["id"] for rec in recs}
        if unknown:
            raise Refused(f"{doc}: rows for records not in the key: {sorted(unknown)[:5]}")
        sides[p.with_name(p.stem + ".scope.json")] = {"key_sha256": sha, "adjudicator": adj,
                                                       "rule": RULE_FILE,
                                                       "decisions": decisions}  # fmt: skip
        counts[doc] = {"in_scope": sum(d["in_scope"] for d in decisions),
                       "out_of_scope": sum(not d["in_scope"] for d in decisions)}  # fmt: skip
    unknown_docs = set(by_doc) - set(counts)
    if unknown_docs:
        raise Refused(f"rows for documents without a key: {sorted(unknown_docs)}")
    for path, side in sides.items():  # only after every key passed: nothing is written on a refusal
        path.write_text(json.dumps(side, indent=1, ensure_ascii=False), encoding="utf-8")
    report.write_text(json.dumps(counts, indent=1), encoding="utf-8")
    return counts


def main(argv: list[str]) -> int:
    try:
        if argv[:1] == ["propose"] and len(argv) == 3:
            print(f"{propose(Path(argv[1]), Path(argv[2]))} rows -> {argv[2]}")
            return 0
        if argv[:1] == ["build"] and len(argv) == 4:
            for doc, c in build(Path(argv[1]), Path(argv[2]), Path(argv[3])).items():
                print(doc, c)
            return 0
    except Refused as e:
        print(f"REFUSED: {e}")
        return 2
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
