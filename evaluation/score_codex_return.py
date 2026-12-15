"""Check and score a judging packet returned by Codex (built by evaluation/build_codex_packet.py).

Valid return: every item row has a verdict from the allowed list (WRONG_VALUE with correct_value, WRONG_PAGE with a
whole-number correct_page), the DPS columns are unchanged (their hash matches MANIFEST.json), and every missed row has
a page and a quote. Prints per document: items judged, correct %, wrong by type, missed count and a recall estimate
correct / (correct + missed). Exit 1 on an invalid return, with the reasons.

Usage: python evaluation/score_codex_return.py <packet folder> [--manifest <MANIFEST.json kept from the issued packet>]
Pass --manifest with the owner's own copy, so a manifest edited inside the returned folder cannot hide a change.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_codex_packet import (  # noqa: E402
    DPS_COLUMNS,
    ITEM_COLUMNS,
    MISSED_COLUMNS,
    VERDICTS,
    dps_columns_sha256,
)

WRONG = [v for v in VERDICTS if v != "CORRECT"]


def _read(path: Path) -> tuple[list[str], list[dict]]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        r = csv.DictReader(f)
        return list(r.fieldnames or []), list(r)


def _page(v: str) -> bool:
    v = (v or "").strip()
    return v.isdigit() and int(v) >= 1


def check_document(packet: Path, d: dict) -> tuple[dict, list[str]]:
    doc, errs = d["doc"], []
    ip, mp = packet / d["items_csv"], packet / d["missed_csv"]
    if not ip.exists():
        return {}, [f"{doc}: {d['items_csv']} missing"]
    if not mp.exists():
        return {}, [f"{doc}: {d['missed_csv']} missing"]
    cols, items = _read(ip)
    if cols[: len(ITEM_COLUMNS)] != ITEM_COLUMNS:
        errs.append(f"{doc}: item columns changed: {cols}")
    if dps_columns_sha256(items) != d["items_dps_columns_sha256"]:
        errs.append(f"{doc}: DPS columns ({', '.join(DPS_COLUMNS)}) edited, or rows added/removed")
    counts = dict.fromkeys(VERDICTS, 0)
    for n, r in enumerate(items, start=2):
        v = (r.get("verdict") or "").strip().upper()
        where = f"{doc}: {d['items_csv']} line {n} (item {r.get('item_id')})"
        if not v:
            errs.append(f"{where}: no verdict")
            continue
        if v not in VERDICTS:
            errs.append(f"{where}: verdict {v!r} not one of {VERDICTS}")
            continue
        if v == "WRONG_VALUE" and not (r.get("correct_value") or "").strip():
            errs.append(f"{where}: WRONG_VALUE without correct_value")
        if v == "WRONG_PAGE" and not _page(r.get("correct_page")):
            errs.append(f"{where}: WRONG_PAGE without a whole-number correct_page")
        counts[v] += 1
    mcols, missed = _read(mp)
    if mcols[: len(MISSED_COLUMNS)] != MISSED_COLUMNS:
        errs.append(f"{doc}: missed columns changed: {mcols}")
    missed = [r for r in missed if any((x or "").strip() for x in r.values() if isinstance(x, str))]
    for n, r in enumerate(missed, start=2):
        if not _page(r.get("page")):
            errs.append(f"{doc}: {d['missed_csv']} row {n}: no whole-number page")
        if not (r.get("quote") or "").strip():
            errs.append(f"{doc}: {d['missed_csv']} row {n}: no quote")
    judged, ok, m = len(items), counts["CORRECT"], len(missed)
    score = {
        "doc": doc,
        "items_judged": judged,
        "correct": ok,
        "correct_pct": round(100 * ok / judged, 1) if judged else None,
        "wrong": {k: counts[k] for k in WRONG},
        "missed": m,
        "recall_estimate": round(ok / (ok + m), 3) if ok + m else None,
    }
    return score, errs


def score(packet: Path, manifest_path: Path | None = None) -> tuple[list[dict], list[str]]:
    mp = manifest_path or packet / "MANIFEST.json"
    if not mp.exists():
        return [], [f"no MANIFEST.json at {mp}"]
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    scores, errs = [], []
    for d in manifest["documents"]:
        s, e = check_document(packet, d)
        errs += e
        if s:
            scores.append(s)
    return scores, errs


def _fmt(s: dict) -> str:
    pct = "n/a" if s["correct_pct"] is None else f"{s['correct_pct']}%"
    rec = "n/a" if s["recall_estimate"] is None else f"{s['recall_estimate']:.3f}"
    wrong = ", ".join(f"{k} {v}" for k, v in s["wrong"].items())
    return (f"{s['doc']}: judged {s['items_judged']}, correct {s['correct']} ({pct}); wrong: {wrong}; "
            f"missed {s['missed']}; recall estimate {rec}")  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("packet", type=Path)
    ap.add_argument("--manifest", type=Path, default=None)
    a = ap.parse_args(argv)
    scores, errs = score(a.packet, a.manifest)
    if errs:
        print(f"INVALID RETURN ({len(errs)} problems):")
        for e in errs:
            print("  " + e)
        return 1
    for s in scores:
        print(_fmt(s))
    tot = {"doc": "ALL", "items_judged": sum(s["items_judged"] for s in scores),
           "correct": sum(s["correct"] for s in scores), "missed": sum(s["missed"] for s in scores),
           "wrong": {k: sum(s["wrong"][k] for s in scores) for k in WRONG}}  # fmt: skip
    tot["correct_pct"] = round(100 * tot["correct"] / tot["items_judged"], 1) if tot["items_judged"] else None
    c, m = tot["correct"], tot["missed"]
    tot["recall_estimate"] = round(c / (c + m), 3) if c + m else None
    print(_fmt(tot))
    return 0


if __name__ == "__main__":
    sys.exit(main())
