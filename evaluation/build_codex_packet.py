"""Build a judging packet so Codex (another AI) can judge the accuracy of a DPS run against the original documents.

Owner decision 8 Dec 2026: no human labeller; the accuracy verdict comes from Codex's return only. This script turns
one saved DPS run into a packet Codex fills in; evaluation/score_codex_return.py checks and scores the returned packet.

Input, either of the two saved run formats:
  * evaluation/run_workflows.py: <run>/runs.json and <run>/<job>/facts.json (one item per DPS fact)
  * evaluation/bridge_e2e.py:   <run>/report.json and <run>/cts.db (one item per threshold row of each covenant in
    cov_applied_covenant_intermediate.snapshot_json, one per covenant without thresholds, one per cov_staging_value)

Output (<out>):
  README.md             the task for Codex in plain words, the rules and the return format
  items-<doc>.csv       what DPS found; DPS columns then empty judge columns
  missed-<doc>.csv      empty template for covenants DPS missed
  MANIFEST.json         each original document's path and SHA-256, the DPS build, item counts, CSV hashes

Reserved families (UPP, Thames Water) and anything under labels/holdout/ are never opened or packed.
No model is called. Usage: python evaluation/build_codex_packet.py <run folder> <out folder> [--build-commit SHA]
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import sqlite3
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

DPS_COLUMNS = ["item_id", "kind", "metric", "operator", "value_exact", "period", "page", "quote", "needs_check"]
JUDGE_COLUMNS = ["verdict", "correct_value", "correct_page", "judge_note"]
ITEM_COLUMNS = DPS_COLUMNS + JUDGE_COLUMNS
MISSED_COLUMNS = ["metric", "operator", "value_as_printed", "period", "page", "quote", "why_it_matters"]
VERDICTS = ["CORRECT", "WRONG_VALUE", "WRONG_PAGE", "NOT_IN_DOCUMENT", "NOT_A_COVENANT"]
NEEDS_CHECK_STATES = {"unresolved", "needs_confirmation"}
PACKET_VERSION = "codex-judge.v1"

# reserved document families: never opened, hashed or packed
_RESERVED = [
    re.compile(r"(^|[\\/_\-\s.])upp([\\/_\-\s.]|$)", re.I),
    re.compile(r"thames", re.I),
    re.compile(r"labels[\\/]+holdout([\\/]|$)", re.I),
]


def reserved(path: str) -> bool:
    return any(p.search(path) for p in _RESERVED)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def dps_columns_sha256(rows: list[dict]) -> str:
    """Hash of the DPS columns only, independent of row order, quoting and line endings, so a CSV Codex re-saves
    with its judge columns filled still matches when no DPS cell was changed."""
    canon = sorted(json.dumps([str(r.get(c) or "") for c in DPS_COLUMNS], ensure_ascii=False) for r in rows)
    return hashlib.sha256("\n".join(canon).encode("utf-8")).hexdigest()


def _num(v) -> str:
    if v is None or v == "":
        return ""
    try:
        d = Decimal(str(v))
    except InvalidOperation:
        return str(v)
    s = format(d, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def _period(frm=None, to=None, as_of=None) -> str:
    if frm or to:
        return f"{frm or '...'} to {to or '...'}"
    return f"as of {as_of}" if as_of else ""


def _yes(flag: bool) -> str:
    return "yes" if flag else "no"


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-") or "doc"


# --- run_workflows.py format ---------------------------------------------------------------------------------------


def _fact_item(f: dict) -> dict:
    num = _num(f.get("num_value"))
    if num:
        tags = list(dict.fromkeys(t for t in (f.get("currency"), f.get("unit"), f.get("scale")) if t))
        value = " ".join([num, *tags])
    else:
        value = f.get("str_value") or ""
    return {
        "item_id": f["id"],
        "kind": "/".join(x for x in (f.get("fact_kind"), f.get("category")) if x),
        "metric": f.get("metric_code") or "",
        "operator": f.get("operator") or "",
        "value_exact": value,
        "period": _period(f.get("effective_from"), f.get("effective_to"), f.get("as_of_date")),
        "page": f.get("page_no") or "",
        "quote": f.get("quote") or "",
        "needs_check": _yes(f.get("state") in NEEDS_CHECK_STATES),
    }


def read_workflows_run(run: Path) -> tuple[list[dict], dict]:
    data = json.loads((run / "runs.json").read_text(encoding="utf-8"))
    docs, info = [], {"format": "run_workflows", "dps_code_sha256": set(), "parser_code_sha256": set()}
    for r in data.get("runs", []):
        doc = {"name": r["name"], "workflow": r.get("workflow"), "path": r.get("file"), "run_sha256": r.get("sha256")}
        prov = (r.get("timings") or {}).get("provenance") or {}
        for k in ("dps_code_sha256", "parser_code_sha256"):
            if prov.get(k):
                info[k].add(prov[k])
        ff = run / r["name"] / "facts.json"
        if not ff.exists():
            doc["skip"] = f"no facts.json (state {r.get('state')})"
        else:
            doc["items"] = [_fact_item(f) for f in json.loads(ff.read_text(encoding="utf-8"))]
        docs.append(doc)
    return docs, info


# --- bridge_e2e.py format ------------------------------------------------------------------------------------------


def _covenant_items(cov_id: str, snap: dict) -> list[dict]:
    ev = {e.get("fact_id"): e for e in snap.get("evidence") or []}
    first = (snap.get("evidence") or [{}])[0]
    kind = f"covenant/{snap.get('category') or ''}".rstrip("/")
    common = {"kind": kind, "metric": snap.get("metric") or "", "needs_check": _yes(bool(snap.get("needs_check")))}
    rows = snap.get("threshold_schedule") or []
    if not rows:
        return [{**common, "item_id": cov_id, "operator": "", "value_exact": snap.get("text") or "", "period": "",
                 "page": first.get("page") or "", "quote": first.get("quote") or ""}]  # fmt: skip
    out = []
    for i, t in enumerate(rows):
        e = ev.get(t.get("fact_id")) or first
        value = " ".join(x for x in (_num(t.get("value")), t.get("currency")) if x)
        out.append({**common, "item_id": t.get("fact_id") or f"{cov_id}#{i + 1}", "operator": t.get("operator") or "",
                    "value_exact": value, "period": _period(t.get("from"), t.get("to")),
                    "page": e.get("page") or "", "quote": e.get("quote") or ""})  # fmt: skip
    return out


def _value_item(key: str, p: dict) -> dict:
    tags = [t for t in (p.get("currency"), p.get("scale")) if t]
    return {
        "item_id": p.get("dpsFactId") or key,
        "kind": "value",
        "metric": p.get("metric") or "",
        "operator": "",
        "value_exact": " ".join([_num(p.get("valueExact")), *tags]).strip(),
        "period": _period(as_of=p.get("asOfDate")),
        "page": p.get("page") or "",
        "quote": p.get("quote") or "",
        "needs_check": _yes(bool(p.get("needsCheck"))),
    }


def read_bridge_run(run: Path) -> tuple[list[dict], dict]:
    rep = json.loads((run / "report.json").read_text(encoding="utf-8"))
    names = [j["name"] for j in (rep.get("jobs", []) if isinstance(rep, dict) else rep)]
    con = sqlite3.connect(f"file:{(run / 'cts.db').as_posix()}?mode=ro", uri=True)
    try:
        jobs = con.execute(
            "SELECT j.job_id, j.document_location, j.type_of_job, u.sha256 FROM cov_document_job j "
            "LEFT JOIN cov_document_upload u ON u.id = j.doc_id ORDER BY j.rowid"
        ).fetchall()
        docs = []
        for i, (jid, loc, typ, sha) in enumerate(jobs):
            name = names[i] if len(names) == len(jobs) else Path(loc).stem
            items = []
            for cov_id, snap in con.execute(
                "SELECT covenant_id, snapshot_json FROM cov_applied_covenant_intermediate WHERE job_id = ? "
                "ORDER BY covenant_id",
                (jid,),
            ):
                items += _covenant_items(cov_id, json.loads(snap or "{}"))
            for key, payload in con.execute(
                "SELECT item_key, payload_json FROM cov_staging_value WHERE job_id = ? ORDER BY item_key", (jid,)
            ):
                items.append(_value_item(key, json.loads(payload)))
            docs.append({"name": name, "workflow": typ, "path": loc, "run_sha256": sha, "items": items})
    finally:
        con.close()
    return docs, {"format": "bridge_e2e", "dps_code_sha256": set(), "parser_code_sha256": set()}


# --- packet --------------------------------------------------------------------------------------------------------


def find_build_commit(run: Path) -> str | None:
    for d in (run, *list(run.parents)[:2]):
        b = d / "BUILD.txt"
        if b.exists():
            first = b.read_text(encoding="utf-8").strip().splitlines()[:1]
            if first and re.fullmatch(r"[0-9a-f]{7,40}", first[0].strip()):
                return first[0].strip()
    return None


def _unique_ids(items: list[dict]) -> None:
    seen: dict[str, int] = {}
    for it in items:
        base = str(it["item_id"])
        n = seen.get(base, 0)
        seen[base] = n + 1
        if n:
            it["item_id"] = f"{base}#{n + 1}"


def _sort_key(it: dict):
    p = it["page"]
    return (int(p) if str(p).isdigit() else 10**9, it["kind"], it["metric"], str(it["item_id"]))


def _csv_text(columns: list[str], rows: list[dict]) -> str:
    buf = io.StringIO(newline="")
    w = csv.DictWriter(buf, fieldnames=columns, lineterminator="\r\n")
    w.writeheader()
    for r in rows:
        w.writerow({c: r.get(c, "") for c in columns})
    return buf.getvalue()


def build(run: Path, out: Path, build_commit: str | None = None) -> dict:
    run, out = run.resolve(), out.resolve()
    if (run / "runs.json").exists():
        docs, info = read_workflows_run(run)
    elif (run / "report.json").exists() and (run / "cts.db").exists():
        docs, info = read_bridge_run(run)
    else:
        raise SystemExit(f"not a DPS run folder (no runs.json, nor report.json + cts.db): {run}")
    out.mkdir(parents=True, exist_ok=True)
    if any(out.glob("items-*.csv")) or (out / "MANIFEST.json").exists():
        raise SystemExit(f"packet folder already holds a packet; use an empty folder: {out}")
    manifest = {
        "packet_version": PACKET_VERSION,
        "run_folder": str(run),
        "run_format": info["format"],
        "dps_build_commit": build_commit or find_build_commit(run),
        "dps_code_sha256": sorted(info["dps_code_sha256"]),
        "parser_code_sha256": sorted(info["parser_code_sha256"]),
        "verdicts": VERDICTS,
        "item_columns": ITEM_COLUMNS,
        "dps_columns": DPS_COLUMNS,
        "missed_columns": MISSED_COLUMNS,
        "documents": [],
        "skipped": [],
    }
    used: set[str] = set()
    for d in docs:
        path = d.get("path") or ""
        if reserved(path) or reserved(d["name"]):
            manifest["skipped"].append({"name": d["name"], "why": "reserved family or holdout; not opened"})
            continue
        if "skip" in d:
            manifest["skipped"].append({"name": d["name"], "why": d["skip"]})
            continue
        src = Path(path)
        if not src.is_file():
            manifest["skipped"].append({"name": d["name"], "why": f"original document missing: {path}"})
            continue
        doc = _safe(d["name"])
        while doc in used:
            doc += "-x"
        used.add(doc)
        items = sorted(d["items"], key=_sort_key)
        _unique_ids(items)
        items_csv, missed_csv = f"items-{doc}.csv", f"missed-{doc}.csv"
        (out / items_csv).write_text(_csv_text(ITEM_COLUMNS, items), encoding="utf-8", newline="")
        (out / missed_csv).write_text(_csv_text(MISSED_COLUMNS, []), encoding="utf-8", newline="")
        sha = sha256_file(src)
        manifest["documents"].append({
            "doc": doc,
            "workflow": d.get("workflow"),
            "document_path": str(src.resolve()),
            "document_sha256": sha,
            "sha256_matches_run": (sha == d["run_sha256"]) if d.get("run_sha256") else None,
            "items": len(items),
            "items_needing_check": sum(it["needs_check"] == "yes" for it in items),
            "items_csv": items_csv,
            "items_csv_sha256": sha256_file(out / items_csv),
            "items_dps_columns_sha256": dps_columns_sha256(items),
            "missed_csv": missed_csv,
            "missed_csv_sha256": sha256_file(out / missed_csv),
        })  # fmt: skip
    manifest["total_items"] = sum(x["items"] for x in manifest["documents"])
    (out / "README.md").write_text(readme(manifest), encoding="utf-8")
    manifest["readme_sha256"] = sha256_file(out / "README.md")
    (out / "MANIFEST.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False), encoding="utf-8")
    return manifest


def readme(m: dict) -> str:
    rows = "\n".join(
        f"| `{d['doc']}` | {d['workflow'] or ''} | {d['items']} | `{d['document_path']}` "
        f"| `{d['document_sha256'][:16]}...` |"
        for d in m["documents"]
    )
    return f"""# DPS accuracy judging packet

You are the accuracy judge for DPS, a system that reads loan documents (agreements, amendments, financial
statements, compliance certificates) and extracts covenants and values. For each document below you check every
item DPS found against the original document, then list the covenants DPS missed. Your return is the final accuracy
verdict; nobody else re-checks the document. Be strict and exact.

DPS build: `{m["dps_build_commit"] or "unknown"}`. Documents: {len(m["documents"])}. Items to judge: {m["total_items"]}.

| doc | workflow | items | original document | SHA-256 |
|---|---|---|---|---|
{rows}

Before you start, check that each original document's SHA-256 matches the table (full hash in `MANIFEST.json`).
If it does not match, stop and report that document as `HASH_MISMATCH`.

## Task, per document

1. Open the original document at the path above. Judge only from that file. For a spreadsheet (`.xlsx`), `page`
   is the sheet number (1 = first sheet) and `quote` starts with the cell reference (for example `E8`). For a Word
   file (`.docx`), `page` is the section number as DPS split the file (1 = first section), not a printed page; judge
   the item by its quote and value and do not mark `WRONG_PAGE` unless the quote is not in that section.
2. Open `items-<doc>.csv`. Each row is one item DPS found. For every row, find the page given in `page` (page 1 is
   the first page of the file) and fill `verdict` with exactly one of:
   - `CORRECT`: the item is a real covenant, obligation or reported value in this document, the value
     (`value_exact`, with `operator` and `period` where given) matches what is printed, and it is on `page`.
   - `WRONG_VALUE`: the item is real but the number, operator, unit, currency, scale or period is wrong. Put the
     value as printed in `correct_value` (required).
   - `WRONG_PAGE`: the item and value are right but they are printed on another page. Put that page number in
     `correct_page` (required).
   - `NOT_IN_DOCUMENT`: you cannot find the item or its quote anywhere in the document.
   - `NOT_A_COVENANT`: the text is in the document, but it is not a covenant, obligation or reported value (for
     example a definition, a recital or boilerplate).
   If more than one problem applies, use the first that applies in this order: `NOT_IN_DOCUMENT`,
   `NOT_A_COVENANT`, `WRONG_VALUE`, `WRONG_PAGE`.
3. After all rows, read the whole document and list in `missed-<doc>.csv` every covenant, obligation with a number
   or deadline, financial threshold or reported covenant value that DPS did not find. One row per missed item:
   `metric` (plain name), `operator`, `value_as_printed`, `period`, `page` (required), `quote` (required, copied
   exactly from the page), `why_it_matters` (one short sentence).

## How to read the item columns (do not edit them)

- `item_id`: DPS's id for the item. `kind`: what DPS thinks it is (`obligation/financial`, `change`,
  `observation`, `covenant/financial`, `value`, ...). `metric`: DPS's metric code, may be empty.
- `operator`, `value_exact`: the test and the exact value DPS stored, with unit, currency and scale words where
  DPS stored them (for example `25 PERCENT`, `109389000 USD THOUSANDS` means DPS stored 109,389,000 in a column
  printed in thousands). For items without a number, `value_exact` is DPS's one-line summary of the obligation:
  judge whether the summary is a fair reading of the quoted text.
- `period`: the dates the value applies to, when DPS stored any. `page`, `quote`: where DPS says it found the item
  and the text it took. `needs_check`: `yes` if DPS itself flagged the item as uncertain. Judge it the same way.

## Strict rules

- Judge only from the original document at the path above. Do not use memory, other documents or the internet.
- Never guess. If you cannot decide, still pick the verdict the document supports and explain in `judge_note`.
- Quote exactly: copy text from the page character for character; do not paraphrase inside `quote`.
- One row per item. Do not add, delete, merge, split or reorder item rows. Do not edit the columns `item_id`
  through `needs_check`; the packet's hashes in `MANIFEST.json` detect any change and the return is rejected.
- Fill only `verdict`, `correct_value`, `correct_page`, `judge_note` in `items-<doc>.csv`, and add rows to
  `missed-<doc>.csv`. Leave `MANIFEST.json` and this README unchanged.
- `correct_page` and missed `page` are whole page numbers of the file (page 1 = first page).

## Return format

Return this same folder with, for every document, `items-<doc>.csv` (every row has a verdict) and
`missed-<doc>.csv` (header row plus your missed rows; header only if DPS missed nothing). Keep the CSV format:
UTF-8, comma separated, a header row, fields with commas or quotes in double quotes. Then add one line per document
to your reply: `<doc>: judged N items, M missed`.
"""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--build-commit", default=None, help="DPS build commit (default: BUILD.txt beside the run)")
    a = ap.parse_args(argv)
    m = build(a.run, a.out, a.build_commit)
    for d in m["documents"]:
        print(f"{d['doc']}: {d['items']} items ({d['items_needing_check']} flagged by DPS)")
    for s in m["skipped"]:
        print(f"skipped {s['name']}: {s['why']}")
    print(f"packet {a.out.resolve()}: {len(m['documents'])} documents, {m['total_items']} items, "
          f"build {m['dps_build_commit']}")  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
