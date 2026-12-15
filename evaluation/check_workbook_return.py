"""Check one returned draft-key workbook (<name>.<R>.xlsx) against the workbook as sent, before any key is imported.

Runbook dependency D2. It reads only and writes nothing. It prints OK and exits 0, or it prints every problem and
exits 2.

Checks:
  - file: the return is named <name>.<R>.xlsx and sits beside the sent <name>.xlsx; <R> is letters and digits;
    <name> is a row of RETURNS.md section B, and the recorded reviewer is <R>; the return is not the sent workbook
    unchanged;
  - hashes, kept apart: the ISSUED workbook <name>.xlsx is verified against its SHA-256 as sent (RETURNS.md column
    "SHA-256 as sent", and the packet manifest's packet_files when it lists the workbook). The RETURNED workbook's
    SHA-256 is computed and reported in its own field (returned_sha256); when RETURNS.md column "SHA-256 as returned"
    holds a value, it must equal that. The returned hash is never checked in place of the issued one;
  - structure: the same sheets, in the same order, and the same header row on Records, Missed and Pages;
  - ids: the Records ids equal the key file's record ids, in the same order (draft keys: the "expected" ids;
    onboarding keys: <name>#NNN, the line number in the key file);
  - decisions: every critical row has a DECISION (every row of an onboarding key, whose critical is "not assigned");
    every DECISION is ACCEPT, CORRECT, REJECT or NEEDS_DISCUSSION; every decided row has the reviewer's initials
    (<R>) and a YYYY-MM-DD date; a CORRECT row gives its corrected fields as field=value pairs separated by ";", each
    field a Records column; a corrected value keeps a source page and a quote (a moved page needs a new quote);
  - Missed sheet: every filled row has a page, a location, the exact quote, the expected fields, critical yes/no,
    initials <R> and a date;
  - marker: the Instructions "Key status" cell no longer says DRAFT or PENDING; it reads "REVIEWED BY <R> <date>";
  - frozen cells: every Records cell left of DECISION, every Pages cell except "page checked", and every other
    Instructions cell equal the sent workbook's.

Usage: python -I evaluation/check_workbook_return.py <name> <R>
       [--dir tests/fixtures/labels/review-packet/draft-keys-2026-12-05]
       [--returns labels/independent/RETURNS.md] [--labels labels]
       [--packet-manifest labels/review-packet/MANIFEST.json]
On OK it also prints issued_sha256=<hex> and returned_sha256=<hex>; record the second in RETURNS.md column
"SHA-256 as returned" (the importer, D1, refuses a return whose hash is not recorded there).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

DECISIONS = ("ACCEPT", "CORRECT", "REJECT", "NEEDS_DISCUSSION")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}$")
INITIALS = re.compile(r"[A-Za-z0-9]+$")
HEX64 = re.compile(r"[0-9a-f]{64}")
SHEETS = ("Instructions", "Records", "Missed", "Pages")
REVIEWER_COLS = ("DECISION", "corrected value / fields", "reviewer note", "reviewer initials", "date (YYYY-MM-DD)")
MISSED_REQUIRED = ("page", "location (clause / table / row / column / cell / sheet)", "exact quote",
                   "expected (fields and values)", "critical? (yes/no)", "reviewer initials", "date")


def sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _cell(v) -> str:
    return "" if v is None else str(v).strip()


def returns_row(returns_md: Path, name: str) -> dict:
    """The RETURNS.md section B row of workbook <name>.xlsx, as a dict of its columns."""
    cols = ("n", "workbook", "sha_sent", "key_file", "key_sha", "records", "must_decide", "return_file",
            "sha_returned", "reviewer", "status")
    for line in returns_md.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == len(cols) and cells[1] == f"`{name}.xlsx`":
            row = dict(zip(cols, cells, strict=True))
            return {k: v.strip("`") for k, v in row.items()}
    return {}


def key_ids(key_file: Path) -> list[str]:
    """Record ids of a key file: draft keys give "expected" ids; onboarding keys give <name>#NNN (line numbers)."""
    lines = [json.loads(x) for x in key_file.read_text(encoding="utf-8").splitlines() if x.strip()]
    if lines and lines[0].get("record_type") == "header":
        return [r["id"] for r in lines if r.get("record_type") == "expected"]
    return [f"{key_file.stem}#{i:03d}" for i in range(1, len(lines) + 1)]


def pairs(s: str, allowed: set[str]) -> dict | str:
    """'expected.value=4.75; page=7' -> {'expected.value': '4.75', 'page': '7'}; an error message if malformed."""
    out = {}
    for part in [x.strip() for x in s.split(";") if x.strip()]:
        if "=" not in part:
            return f"not field=value: {part!r}"
        k, v = (x.strip() for x in part.split("=", 1))
        if k not in allowed and f"expected.{k}" not in allowed:
            return f"unknown field {k!r}"
        if not v:
            return f"empty value for {k}"
        if k == "page" and not v.isdigit():
            return f"page must be a number: {v!r}"
        out[k] = v
    return out or "no field=value pair"


def _rows(ws) -> list[list]:
    return [list(r) for r in ws.iter_rows(values_only=True)]


def load_workbook(p: Path):
    import openpyxl

    return openpyxl.load_workbook(p, data_only=False)


def _manifest_sha(packet_manifest: Path | None, wb_dir: Path, name: str) -> str | None:
    """The workbook's SHA-256 as sent in the packet manifest (packet_files), or None when it is not listed."""
    if packet_manifest is None or not packet_manifest.exists():
        return None
    files = json.loads(packet_manifest.read_text(encoding="utf-8")).get("packet_files") or {}
    for k in (f"{wb_dir.name}/{name}.xlsx", f"{name}.xlsx"):
        if k in files:
            return files[k]
    return None


def check(wb_dir: Path, name: str, reviewer: str, returns_md: Path, labels: Path,
          packet_manifest: Path | None = None) -> tuple[list[str], dict]:
    """Every problem with the return, and (when it can be read) its parts for the importer."""
    errs: list[str] = []
    if not INITIALS.match(reviewer or ""):
        return [f"reviewer initials {reviewer!r}: letters and digits only"], {}
    sent_p, ret_p = wb_dir / f"{name}.xlsx", wb_dir / f"{name}.{reviewer}.xlsx"
    row = returns_row(returns_md, name)
    if not row:
        return [f"{name}: not a workbook of RETURNS.md section B"], {}
    for p in (sent_p, ret_p):
        if not p.exists():
            errs.append(f"{p.name}: missing")
    if errs:
        return errs, {}
    issued_sha, ret_sha = sha256_file(sent_p), sha256_file(ret_p)
    if issued_sha != row["sha_sent"]:
        errs.append(f"{sent_p.name}: issued workbook SHA-256 {issued_sha[:12]} is not its SHA-256 as sent in "
                    f"RETURNS.md {row['sha_sent'][:12]}")
    man_sha = _manifest_sha(packet_manifest, wb_dir, name)
    if man_sha is not None and issued_sha != man_sha:
        errs.append(f"{sent_p.name}: issued workbook SHA-256 {issued_sha[:12]} is not its SHA-256 in the packet "
                    f"manifest {man_sha[:12]}")
    if ret_sha == issued_sha:
        errs.append(f"{ret_p.name}: identical to the sent workbook; nothing was decided")
    recorded = HEX64.search(row["sha_returned"])
    if recorded and recorded.group(0) != ret_sha:
        errs.append(f"{ret_p.name}: returned workbook SHA-256 {ret_sha[:12]} differs from RETURNS.md column "
                    f"'SHA-256 as returned' {recorded.group(0)[:12]}")
    if row["reviewer"] != reviewer:
        errs.append(f"{ret_p.name}: RETURNS.md records reviewer {row['reviewer']!r}, not {reviewer!r}")
    key_file = labels / row["key_file"]
    if not key_file.exists():
        return errs + [f"{row['key_file']}: key file missing"], {}

    sent, ret = load_workbook(sent_p), load_workbook(ret_p)
    if tuple(sent.sheetnames) != SHEETS or tuple(ret.sheetnames) != SHEETS:
        return errs + [f"{ret_p.name}: sheets {ret.sheetnames} differ from {list(SHEETS)}"], {}
    S = {s: _rows(sent[s]) for s in SHEETS}
    R = {s: _rows(ret[s]) for s in SHEETS}
    for s in ("Records", "Missed", "Pages"):
        if R[s][:1] != S[s][:1]:
            errs.append(f"{ret_p.name}: {s} header row differs from the sent workbook")
    if errs:
        return errs, {}

    head = [_cell(c) for c in S["Records"][0]]
    col = {h: i for i, h in enumerate(head)}
    if any(c not in col for c in (*REVIEWER_COLS, "id", "critical", "page", "quote")):
        return errs + [f"{ret_p.name}: Records lacks a reviewer column"], {}
    frozen_upto = col["DECISION"]
    s_recs = [r for r in S["Records"][1:] if any(c is not None for c in r)]
    r_recs = [r for r in R["Records"][1:] if any(c is not None for c in r)]
    ids = [_cell(r[col["id"]]) for r in r_recs]
    want = key_ids(key_file)
    if ids != want:
        errs.append(f"{ret_p.name}: Records ids differ from {row['key_file']} (ids or order)")
    if len(s_recs) != len(r_recs):
        errs.append(f"{ret_p.name}: {len(r_recs)} Records rows, sent {len(s_recs)}")
    allowed = set(head[:frozen_upto])
    decisions = {}
    for i, (s, r) in enumerate(zip(s_recs, r_recs, strict=False), start=2):
        rid = _cell(r[col["id"]])
        if [_cell(c) for c in s[:frozen_upto]] != [_cell(c) for c in r[:frozen_upto]]:
            errs.append(f"Records row {i} ({rid}): a frozen cell (left of DECISION) was edited")
        crit = _cell(r[col["critical"]]).lower()
        must = crit in ("yes", "not assigned")
        dec = _cell(r[col["DECISION"]]).upper()
        if not dec:
            if must:
                errs.append(f"Records row {i} ({rid}): critical record has no DECISION")
            continue
        if dec not in DECISIONS:
            errs.append(f"Records row {i} ({rid}): DECISION {dec!r} is not one of {', '.join(DECISIONS)}")
            continue
        if _cell(r[col["reviewer initials"]]) != reviewer:
            errs.append(f"Records row {i} ({rid}): reviewer initials must be {reviewer!r}")
        if not DATE.match(_cell(r[col["date (YYYY-MM-DD)"]])):
            errs.append(f"Records row {i} ({rid}): date must be YYYY-MM-DD")
        fields = {}
        if dec == "CORRECT":
            got = pairs(_cell(r[col["corrected value / fields"]]), allowed)
            if isinstance(got, str):
                errs.append(f"Records row {i} ({rid}): corrected fields: {got}")
            else:
                fields = got
                page = fields.get("page") or _cell(r[col["page"]])
                quote = fields.get("quote") or _cell(r[col["quote"]])
                if not page or not quote:
                    errs.append(f"Records row {i} ({rid}): a corrected value needs a source page and a quote")
                if "page" in fields and "quote" not in fields:
                    errs.append(f"Records row {i} ({rid}): a moved page needs the quote from the new page")
        if dec in ("REJECT", "NEEDS_DISCUSSION") and not _cell(r[col["reviewer note"]]):
            errs.append(f"Records row {i} ({rid}): {dec} needs a reviewer note")
        decisions[rid] = {"decision": dec, "fields": fields, "note": _cell(r[col["reviewer note"]]),
                          "critical": crit}

    mhead = [_cell(c) for c in S["Missed"][0]]
    mcol = {h: i for i, h in enumerate(mhead)}
    missed = []
    for i, r in enumerate(R["Missed"][1:], start=2):
        if not any(_cell(c) for c in r):
            continue
        cells = {h: _cell(r[j]) if j < len(r) else "" for h, j in mcol.items()}
        gaps = [h for h in MISSED_REQUIRED if not cells.get(h)]
        if gaps:
            errs.append(f"Missed row {i}: {', '.join(gaps)} missing")
        if cells.get("page") and not cells["page"].isdigit():
            errs.append(f"Missed row {i}: page must be a number")
        if cells.get("critical? (yes/no)", "").lower() not in ("yes", "no"):
            errs.append(f"Missed row {i}: critical? must be yes or no")
        if cells.get("reviewer initials") and cells["reviewer initials"] != reviewer:
            errs.append(f"Missed row {i}: reviewer initials must be {reviewer!r}")
        if cells.get("date") and not DATE.match(cells["date"]):
            errs.append(f"Missed row {i}: date must be YYYY-MM-DD")
        missed.append({"id": f"{name}#NEW{len(missed) + 1:02d}", **cells})

    phead = [_cell(c) for c in S["Pages"][0]]
    checked = phead.index("page checked") if "page checked" in phead else -1
    s_pages, r_pages = S["Pages"][1:], R["Pages"][1:]
    if len(s_pages) != len(r_pages):
        errs.append("Pages: rows were added or removed")
    for i, (s, r) in enumerate(zip(s_pages, r_pages, strict=False), start=2):
        if [_cell(c) for j, c in enumerate(s) if j != checked] != [_cell(c) for j, c in enumerate(r) if j != checked]:
            errs.append(f"Pages row {i}: a frozen cell was edited")

    s_ins, r_ins = S["Instructions"], R["Instructions"]
    status = ""
    if len(s_ins) != len(r_ins):
        errs.append("Instructions: rows were added or removed")
    for i, (s, r) in enumerate(zip(s_ins, r_ins, strict=False), start=1):
        if _cell(s[0]) == "Key status":
            status = _cell(r[1])
        elif [_cell(c) for c in s] != [_cell(c) for c in r]:
            errs.append(f"Instructions row {i}: a frozen cell was edited")
    if "DRAFT" in status.upper() or "PENDING" in status.upper():
        errs.append("Instructions Key status still carries the DRAFT marker")
    elif not re.fullmatch(rf"REVIEWED BY {re.escape(reviewer)} \d{{4}}-\d{{2}}-\d{{2}}", status):
        errs.append(f"Instructions Key status {status!r} must read 'REVIEWED BY {reviewer} YYYY-MM-DD'")
    synthetic = any(_cell(r[0]).lower() == "synthetic" and _cell(r[1]).lower() == "yes" for r in r_ins if r)
    parts = {"name": name, "reviewer": reviewer, "return_file": ret_p.name, "return_sha256": ret_sha,
             "returned_sha256_recorded": bool(recorded), "issued_sha256": issued_sha,
             "issued_in_packet_manifest": man_sha is not None,
             "key_file": key_file, "ids": ids, "columns": head[:frozen_upto], "decisions": decisions,
             "missed": missed, "synthetic": synthetic}
    return errs, parts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("name")
    ap.add_argument("reviewer")
    ap.add_argument("--dir", type=Path, default=Path("tests/fixtures/labels/review-packet/draft-keys-2026-12-05"))
    ap.add_argument("--returns", type=Path, default=Path("tests/fixtures/labels/independent/RETURNS.md"))
    ap.add_argument("--labels", type=Path, default=Path("labels"))
    ap.add_argument("--packet-manifest", type=Path, default=Path("tests/fixtures/labels/review-packet/MANIFEST.json"))
    a = ap.parse_args(argv)
    errs, parts = check(a.dir, a.name, a.reviewer, a.returns, a.labels, a.packet_manifest)
    if errs:
        for e in errs:
            print(f"REFUSED: {e}")
        return 2
    print("OK")
    print(f"issued_sha256={parts['issued_sha256']}")
    print(f"returned_sha256={parts['return_sha256']}"
          + ("" if parts["returned_sha256_recorded"] else "  (not yet recorded in RETURNS.md: record it)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
