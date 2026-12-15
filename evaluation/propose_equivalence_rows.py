"""Propose metric-equivalence rows for the adjudicator, only from independent keys that are signed off and frozen.

A row is proposed for each key record that the frozen candidate's DPS facts read with the same page, value, role,
verified source and identity, but under another metric code (METRIC_CODE_DIFFERS in evaluation/score_independent.py).
Each row carries the record, the DPS fact's code, value, page and both quotes, and the key's SHA-256, with
`decision` and the dimensions left empty for the adjudicator (approve or reject each against the source).

`KEYS-FROZEN.json`, beside the keys, is the sign-off:
  {"frozen_on": "YYYY-MM-DD", "keys": {"<doc>.jsonl": "<sha256>", ...},
   "signed_off_by": {"adjudicator": "<A>", "owner": "<name>"}}
Refusals (exit 2, nothing written): no KEYS-FROZEN.json, a key in the folder that it does not list (or the reverse),
a key whose bytes no longer have the listed SHA-256, a missing sign-off, an adjudicator who is not each key's, or a
key that is not an independent key.

Usage: python -I evaluation/propose_equivalence_rows.py <keys dir> <candidate manifest> <out.csv>
"""

from __future__ import annotations

import csv
import importlib.util
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
COLUMNS = ["document", "record_id", "key_sha256", "key_metric", "kind", "operator", "value", "page", "key_quote",
           "dps_metric_code", "dps_value", "dps_page", "dps_quote", "dps_fact_id",
           "decision", "clause", "facility", "period_end", "basis", "unit", "role", "evidence", "adjudicator",
           "date"]  # fmt: skip


def _load_scorer():
    spec = importlib.util.spec_from_file_location("score_independent_propose", HERE / "score_independent.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


SI = _load_scorer()


def frozen_keys(keys: Path) -> dict[str, tuple[dict, list[dict], str]]:
    """The signed-off frozen keys: {document: (header, records, sha256)}. Refuses anything not signed and frozen."""
    sign = keys / "KEYS-FROZEN.json"
    if not sign.exists():
        raise SI.Refused(f"{keys}: no KEYS-FROZEN.json; equivalence rows come only after the keys are signed off")
    f = json.loads(sign.read_text(encoding="utf-8"))
    who = f.get("signed_off_by") or {}
    if not (who.get("adjudicator") and who.get("owner") and f.get("frozen_on")):
        raise SI.Refused("KEYS-FROZEN.json: needs frozen_on and signed_off_by.adjudicator and .owner")
    listed, present = dict(f.get("keys") or {}), {p.name for p in keys.glob("*.jsonl")}
    if set(listed) != present:
        raise SI.Refused(f"KEYS-FROZEN.json lists {sorted(listed)} but the folder holds {sorted(present)}")
    out = {}
    for name, sha in sorted(listed.items()):
        p = keys / name
        if SI.sha256_file(p) != sha:
            raise SI.Refused(f"{name}: its bytes no longer have the frozen SHA-256 {sha[:12]}")
        head, recs = SI.load_key(p)
        if head.get("adjudicator") != who["adjudicator"]:
            raise SI.Refused(f"{name}: adjudicator {head.get('adjudicator')!r} did not sign the freeze")
        out[head["document"]] = (head, recs, sha)
    return out


def propose(keys: Path, candidate: Path, out_csv: Path, root: Path | None = None) -> list[dict]:
    root = root or HERE.parent
    keyset = frozen_keys(keys)
    man = json.loads(candidate.read_text(encoding="utf-8"))
    docs = man.get("documents") or {}
    rows = []
    for doc, (_head, recs, sha) in keyset.items():
        entry = docs.get(doc)
        if not entry or entry.get("status") != "candidate_output":
            continue  # no frozen output for this document: nothing to propose
        _, facts = SI.predictions_from_facts(root / entry["facts_json"], dict(entry, document=doc))
        for rec in recs:
            if rec.get("final_decision") == "exclude" or rec.get("kind") == "must_block":
                continue
            out, f = SI._match(rec, facts)
            if out != SI.METRIC_CODE_DIFFERS:
                continue
            rows.append({
                "document": doc, "record_id": rec["id"], "key_sha256": sha, "key_metric": rec.get("metric"),
                "kind": rec.get("kind"), "operator": rec.get("operator"), "value": rec.get("value"),
                "page": rec.get("page"), "key_quote": rec.get("quote"), "dps_metric_code": f.get("metric"),
                "dps_value": f.get("value"), "dps_page": f.get("page"), "dps_quote": f.get("quote"),
                "dps_fact_id": f.get("fact_id"),
            })  # fmt: skip
    with out_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)
    return rows


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    try:
        rows = propose(Path(args[0]), Path(args[1]), Path(args[2]))
    except SI.Refused as e:
        print(f"REFUSED: {e}")
        return 2
    print(f"{len(rows)} proposed rows -> {args[2]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
