"""Turn returned, adjudicated review files into the independent key files evaluation/score_independent.py reads.

Runbook dependency D1. It reads the returns, the draft key and the candidate manifest, and writes one key file per
document under labels/independent/keys/. It never edits a draft key, a label, a return or a manifest.

Two modes:
  workbook  one of the 12 draft-key documents: <name>.<R>.xlsx (checked first by check_workbook_return.py, D2),
            the draft key it was built from, and draft-keys-adjudicated.csv (RETURNS.md section C).
  packet    one held-out document of the 55-row packet: adjudication.csv as sent, adjudication.<R>.csv,
            missing.<R>.csv, document-notes.<R>.csv, adjudicated.csv and missing.adjudicated.csv (template v2;
            checked first by labels/review-packet/tools/check_return.py).

Every key written has the header the scorer requires: key_status "INDEPENDENT — ADJUDICATED", reviewer,
adjudicator (a different person), adjudicated_on, the document's source_sha256 from the candidate manifest, and the
SHA-256 of every return it was built from. Each record carries final_decision keep_label, correct, add or exclude.

Records the reviewer added (Missed sheet, missing.<R>.csv) and the adjudicator accepted ("add") are kept, so an
omission by the candidate is scored as a miss. Criticality is taken only as adjudicated: in workbook mode the
adjudicator's final_fields must say critical=yes or critical=no (the reviewer's own mark is recorded beside it, never
assumed), and an added fact without it is refused; only a critical one counts as a critical miss. The packet return
format (template v2) carries adjudicated_criticality in missing.adjudicated.csv: a packet addition takes it, and an
empty or unclear value stops the import (exit 2); it is never counted as non_critical. Document notes
(document-notes.<R>.csv, the "no missing facts" note included) are recorded in the header and never scored. The 55
packet label rows themselves are covenant figures and stay critical. A rejected addition ("reject_add") is
listed in the header, not scored. A non-critical record the reviewer left undecided is excluded
(it was not independently reviewed).

Refusals (exit 2, nothing written):
  - a reserved family (UPP, Thames Water);
  - a draft input (a workbook whose Key status still says DRAFT, or the sent workbook itself), or a synthetic input
    outside --dry-run, or a real input with --dry-run;
  - reviewer = adjudicator, or an adjudicator row signed by someone else;
  - a critical record with no decision, or a CORRECT / REJECT / NEEDS_DISCUSSION record or a Missed row with no
    adjudication row; an adjudication row for an unknown record;
  - Records ids that differ from the draft key's ids or order (D2);
  - a return whose SHA-256 differs from RETURNS.md, or a source SHA-256 that differs between the draft key and the
    candidate manifest;
  - an output file that already exists.

--dry-run takes synthetic returns only (workbook Instructions row "Synthetic | yes", draft key header
"synthetic": true, or a packet file named in --synthetic-packet) and marks the key "synthetic": true; the scorer
then accepts it only in its own --dry-run.

Usage:
  python -I evaluation/import_independent_keys.py workbook <name> <R> <A> [--dir ...] [--returns ...] [--labels ...]
         [--adjudicated <dir>/draft-keys-adjudicated.csv] [--candidate <CANDIDATE-*.json>] [--out-dir ...]
  python -I evaluation/import_independent_keys.py packet <document> <R> <A>
      [--packet tests/fixtures/labels/review-packet]
         [--returns ...] [--candidate ...] [--out-dir ...]
"""

from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import importlib.util
import json
import re
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
INDEPENDENT = "INDEPENDENT — ADJUDICATED"
RESERVED_PREFIXES = ("uk_upp", "upp", "uk_thames_water", "thames")
ADJ_COLS = ("key,record_id,reviewer_decision,reviewer_note,final_decision,final_fields,adjudicator,"
            "adjudicator_reason,date").split(",")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}$")
HEX64 = re.compile(r"[0-9a-f]{64}")
COMPARE_OPS = {"<", "<=", ">", ">="}
SCALE = {"UNITS": 1, "UNIT": 1, "THOUSAND": 10**3, "THOUSANDS": 10**3, "MILLION": 10**6, "MILLIONS": 10**6,
         "BILLION": 10**9, "BILLIONS": 10**9, "CRORE": 10**7, "CRORES": 10**7, "LAKH": 10**5, "LAKHS": 10**5}
PACKET_KIND = {"actual": "actual", "reported_actual": "actual", "threshold": "threshold",
               "must_block_confirmation": "must_block"}
MISSING_KIND = {"missing_actual": "actual", "missing_threshold": "threshold", "missing_must_block": "must_block"}


class Refused(Exception):
    """The returns may not be imported; nothing is written."""


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def reserved(name: str) -> bool:
    return (name or "").lower().startswith(RESERVED_PREFIXES)


def _dec(v) -> Decimal | None:
    if v is None or v == "":
        return None
    s = str(v).replace(",", "").replace("(", "-").replace(")", "").strip().rstrip("%").strip()
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _plain(d: Decimal | None) -> str | None:
    if d is None:
        return None
    s = format(d.normalize(), "f")
    return s


def _scaled(v, scale) -> str | None:
    d = _dec(v)
    if d is None:
        return None
    return _plain(d * SCALE.get(str(scale or "UNITS").upper(), 1))


PRINTED_SCALE = {
    "crore": Decimal(10) ** 7,
    "crores": Decimal(10) ** 7,
    "lakh": Decimal(10) ** 5,
    "lakhs": Decimal(10) ** 5,
    "thousand": Decimal(10) ** 3,
    "million": Decimal(10) ** 6,
    "mn": Decimal(10) ** 6,
    "billion": Decimal(10) ** 9,
    "bn": Decimal(10) ** 9,
}
COMPOUND = re.compile(r"\b(higher|greater|lower|lesser) of\b", re.I)


def packet_value(label_value, unit: str | None, printed: str | None, strict: bool = True) -> tuple[str | None, bool]:
    """Rule U: a packet value in the unit DPS stores. Packet percents are fractions (0.8 = 80 per cent); DPS stores
    percent points (80), so a percent becomes value x 100. Ratios ("1.5:1", "3.00 to 1.00", "1.25 times"), amounts
    (in units: "100.00 crores" = 1000000000) and days stay as they are. The value must agree with a figure of the
    printed text (after its scale word), or the record is refused for adjudication (strict) or kept as converted
    (draft keys, flagged by the caller). Printed text without digits ("three times", "zero") is not checked. Returns
    (value, compound): a
    compound threshold ("the higher of 300,000,000 or 40 per cent") is scored on its labelled component only."""
    v = _dec(label_value)
    if v is None:
        return None, False
    u = (unit or "").strip().lower()
    pct = u in ("%", "pct") or "per cent" in u or "percent" in u  # "per cent of Excess Cashflow Amount" too
    out = v * 100 if pct else v
    if not (printed or "").strip():
        return _plain(out), False
    text = printed.lower()
    nums = [Decimal(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)]
    scale = next((m for w, m in PRINTED_SCALE.items() if re.search(rf"\b{w}\b", text)), Decimal(1))
    seen = set(nums) | {n * scale for n in nums}
    if nums and out not in seen and strict:
        raise Refused(f"value {label_value} ({unit}) does not agree with the printed figure {printed!r}")
    return _plain(out), bool(COMPOUND.search(text)) and len(set(nums)) > 1


def _page(v) -> int | None:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def source_sha(candidate: Path, doc: str) -> str:
    man = json.loads(candidate.read_text(encoding="utf-8"))
    entry = (man.get("documents") or {}).get(doc)
    if not entry or not HEX64.fullmatch(entry.get("source_sha256") or ""):
        raise Refused(f"{doc}: no source_sha256 in {candidate.name}")
    return entry["source_sha256"]


def _write_key(out: Path, head: dict, recs: list[dict]) -> Path:
    if out.exists():
        raise Refused(f"{out} exists: a key is imported once")
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf-8", newline="\n") as f:
        for r in [head, *recs]:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return out


# ---------------------------------------------------------------- draft-key records -> scorer records


def _draft_records(key_file: Path) -> tuple[dict, dict[str, dict]]:
    """(header or {}, {id: record}) of a draft key; onboarding keys have no header and <name>#NNN ids."""
    lines = [json.loads(x) for x in key_file.read_text(encoding="utf-8").splitlines() if x.strip()]
    if lines and lines[0].get("record_type") == "header":
        return lines[0], {r["id"]: r for r in lines if r.get("record_type") == "expected"}
    return {}, {f"{key_file.stem}#{i:03d}": r for i, r in enumerate(lines, start=1)}


def _set_field(rec: dict, column: str, value: str) -> None:
    """Apply a corrected workbook column (e.g. expected.reported_value, page) to a draft record, in place."""
    parts = column.split(".")
    if parts[0] == "expected":
        tgt, parts = (rec["expected"] if isinstance(rec.get("expected"), dict) else rec), parts[1:]
    elif isinstance(rec.get("location"), dict):
        tgt = rec["location"]
    else:
        tgt = rec
    for p in parts[:-1]:
        if not isinstance(tgt.get(p), dict):
            tgt[p] = {}
        tgt = tgt[p]
    tgt[parts[-1]] = value


ISO_CURRENCY = {"USD", "GBP", "EUR", "INR", "AED", "LKR", "AUD", "NOK", "SGD", "JPY", "CHF", "CAD", "HKD", "CNY",
                "ZAR", "NZD", "SEK", "DKK", "QAR", "SAR", "KWD", "BHD", "OMR", "MYR", "THB", "IDR", "PHP", "BDT"}
BASIS = {"CONSOLIDATED": "CONSOLIDATED", "GROUP": "CONSOLIDATED", "STANDALONE": "STANDALONE",
         "COMPANY": "STANDALONE", "SEPARATE": "STANDALONE"}


def key_identity(clause=None, currency=None, period_end=None, basis=None) -> dict:
    """The identity a key record states (rule I), in the scorer's terms: clause path, ISO currency (only a code the
    key names; "$" alone is not one), period end as YYYY-MM-DD, and reporting basis. Unstated dimensions are None."""
    cur = next((c for c in re.findall(r"\b[A-Z]{3}\b", str(currency or "")) if c in ISO_CURRENCY), None)
    end = re.search(r"\d{4}-\d{2}-\d{2}", str(period_end or ""))
    b = next((v for k, v in BASIS.items() if k in str(basis or "").upper()), None)
    out = {"clause": str(clause).strip() if clause else None, "currency": cur,
           "period_end": end.group(0) if end else None, "basis": b}
    return {k: v for k, v in out.items() if v}  # only what the key states


def scored_from_draft(rid: str, rec: dict, workflow: str) -> dict:
    out = _scored_from_draft(rid, rec, workflow)
    loc = rec.get("location") if isinstance(rec.get("location"), dict) else rec
    e = rec.get("expected") if isinstance(rec.get("expected"), dict) else {}
    if not e:  # onboarding
        ident = key_identity(rec.get("clause"), rec.get("unit_or_currency"), rec.get("period_to"))
    elif workflow == "certificate":
        ident = key_identity(loc.get("clause"), e.get("currency"), e.get("test_date") or e.get("period"))
    elif workflow == "financial_statements":
        ident = key_identity(loc.get("clause"), e.get("currency"), e.get("period_end"), e.get("basis"))
    else:  # amendment: the target agreement's clause
        ident = key_identity(e.get("target_clause"), None, e.get("period_to"))
    return {**out, **ident}


def _scored_from_draft(rid: str, rec: dict, workflow: str) -> dict:
    """The scorer's view of one draft-key record: kind, metric, value (in units), operator, page, quote."""
    loc = rec.get("location") if isinstance(rec.get("location"), dict) else rec
    e = rec.get("expected") if isinstance(rec.get("expected"), dict) else None
    page, quote = _page(loc.get("page")), loc.get("quote")
    if e is None:  # onboarding key: metric / operator / value{as_printed, normalised} at the top level
        v = rec.get("value") if isinstance(rec.get("value"), dict) else {"normalised": rec.get("value")}
        val = packet_value(v.get("normalised"), rec.get("unit_or_currency"), v.get("as_printed"), strict=False)[0]
        op = rec.get("operator")
        return {"kind": "threshold" if op in COMPARE_OPS else "actual", "metric": rec.get("metric"),
                "value": val, "operator": op, "page": page, "quote": quote}
    if workflow == "certificate":
        k = e.get("kind")
        if k == "reported_figure":
            return {"kind": "actual", "metric": e.get("metric"), "value": _scaled(e.get("reported_value"),
                    e.get("scale")), "operator": None, "page": page, "quote": quote}
        if k == "threshold":
            return {"kind": "threshold", "metric": e.get("metric"), "value": _plain(_dec(e.get("threshold"))),
                    "operator": e.get("operator"), "page": page, "quote": quote}
        if k == "breach_statement":
            return {"kind": "must_block", "metric": e.get("metric"), "value": None, "operator": None,
                    "page": page, "quote": quote}
        return {"kind": k or "other", "metric": e.get("metric"), "value": None, "operator": None, "page": page,
                "quote": quote}
    if workflow == "financial_statements":
        return {"kind": "actual", "metric": e.get("item"), "value": _scaled(e.get("value"), e.get("scale")),
                "operator": None, "page": page, "quote": quote}
    op = e.get("operator")  # amendment
    kind = "threshold" if op in COMPARE_OPS else (e.get("op") or "other").lower()
    return {"kind": kind, "metric": e.get("metric"), "value": _plain(_dec(e.get("value"))), "operator": op,
            "page": page, "quote": quote}


def _added(rid: str, fields: dict, critical: bool | None, source: str) -> dict:
    kind = fields.get("kind") or "actual"
    if kind != "must_block" and _dec(fields.get("value")) is None:
        raise Refused(f"{rid}: an added record needs a numeric value")
    if not fields.get("metric") or _page(fields.get("page")) is None:
        raise Refused(f"{rid}: an added record needs metric and page")
    return {"record_type": "expected", "id": rid, "critical": critical, "kind": kind, "metric": fields["metric"],
            "value": None if kind == "must_block" else _plain(_dec(fields.get("value"))),
            "operator": fields.get("operator") or None, "page": _page(fields.get("page")),
            "quote": fields.get("quote"), "final_decision": "add", "added_by": source}


def _blank_like(draft: dict) -> dict:
    """An empty record with the draft key's shape (expected / location dicts, or onboarding top-level fields)."""
    return {k: {} for k in ("expected", "location") if isinstance(draft.get(k), dict)}


def _yes(v) -> bool:
    return str(v or "").strip().lower() in ("yes", "true", "y")


# ---------------------------------------------------------------- workbook mode


def _adjudicated_rows(p: Path, name: str, reviewer: str, adjudicator: str) -> dict[str, dict]:
    with p.open(encoding="utf-8-sig", newline="") as f:
        r = csv.DictReader(f)
        cols, rows = list(r.fieldnames or []), list(r)
    if cols != ADJ_COLS:
        raise Refused(f"{p.name}: columns must be {','.join(ADJ_COLS)}")
    out: dict[str, dict] = {}
    for row in rows:
        if row["key"] != name:
            continue
        rid = row["record_id"]
        if rid in out:
            raise Refused(f"{p.name}: record {rid} adjudicated twice")
        if row["adjudicator"].strip() != adjudicator:
            raise Refused(f"{p.name}: {rid} is signed by {row['adjudicator']!r}, not the adjudicator {adjudicator!r}")
        if row["adjudicator"].strip().upper() == reviewer.upper():
            raise Refused(f"{p.name}: {rid}: the adjudicator is the reviewer")
        if not DATE.match(row["date"] or ""):
            raise Refused(f"{p.name}: {rid}: date must be YYYY-MM-DD")
        out[rid] = row
    return out


def _section_c_sha(returns_md: Path) -> tuple[str, str]:
    for line in returns_md.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if cells and cells[0] == "`draft-keys-adjudicated.csv`" and len(cells) >= 5:
            m = HEX64.search(cells[2])
            return (m.group(0) if m else ""), cells[3]
    return "", ""


def import_workbook(name: str, reviewer: str, adjudicator: str, wb_dir: Path, returns_md: Path, labels: Path,
                    adjudicated: Path, candidate: Path, out_dir: Path, dry_run: bool = False) -> Path:
    if reserved(name):
        raise Refused(f"{name}: reserved family (UPP / Thames Water); never imported or scored")
    if reviewer.strip().upper() == adjudicator.strip().upper():
        raise Refused("the reviewer and the adjudicator must be different people")
    check = _load("check_workbook_return", HERE / "check_workbook_return.py")
    errs, parts = check.check(wb_dir, name, reviewer, returns_md, labels)
    if errs:
        raise Refused(f"{name}.{reviewer}.xlsx fails the return check (D2): " + "; ".join(errs))
    if not parts["returned_sha256_recorded"]:
        raise Refused(f"{name}.{reviewer}.xlsx: its returned SHA-256 {parts['return_sha256'][:12]} is not recorded in "
                      "RETURNS.md column 'SHA-256 as returned'")
    head, drafts = _draft_records(parts["key_file"])
    synthetic_in = parts["synthetic"] or head.get("synthetic") is True
    if dry_run and not synthetic_in:
        raise Refused(f"{name}: --dry-run takes synthetic returns only")
    if synthetic_in and not dry_run:
        raise Refused(f"{name}: a synthetic return is for --dry-run only")
    if list(drafts) != parts["ids"]:
        raise Refused(f"{name}: Records ids differ from the draft key (ids or order)")
    if not adjudicated.exists():
        raise Refused(f"{adjudicated}: missing")
    adj_sha = sha256_file(adjudicated)
    rec_sha, rec_adj = _section_c_sha(returns_md)
    if adj_sha != rec_sha:
        raise Refused(f"{adjudicated.name}: SHA-256 {adj_sha[:12]} is not the one recorded in RETURNS.md section C")
    if rec_adj != adjudicator:
        raise Refused(f"{adjudicated.name}: RETURNS.md records adjudicator {rec_adj!r}, not {adjudicator!r}")
    adj = _adjudicated_rows(adjudicated, name, reviewer, adjudicator)
    sha = source_sha(candidate, name)
    draft_sha = (head.get("doc") or {}).get("sha256") or next(iter(drafts.values()), {}).get("doc_sha256")
    if draft_sha and draft_sha != sha:
        raise Refused(f"{name}: draft key source {draft_sha[:12]} differs from the manifest's {sha[:12]}")
    workflow = head.get("workflow") or "onboarding"

    recs, used = [], set()
    for rid, draft in drafts.items():
        d = parts["decisions"].get(rid)
        row = adj.get(rid)
        if row:
            used.add(rid)
        crit = (d or {}).get("critical") == "yes" if d else draft.get("approval_impact") == "critical"
        if d is None:
            if row:
                raise Refused(f"{rid}: adjudicated, but the reviewer gave no decision")
            recs.append({"record_type": "expected", "id": rid, "critical": crit,
                         **scored_from_draft(rid, draft, workflow), "final_decision": "exclude",
                         "excluded_why": "not decided by the reviewer (non-critical)"})
            continue
        if row and row["reviewer_decision"].strip().upper() != d["decision"]:
            raise Refused(f"{rid}: reviewer_decision {row['reviewer_decision']!r} differs from the workbook's "
                          f"{d['decision']!r}")
        if d["decision"] != "ACCEPT" and row is None:
            raise Refused(f"{rid}: {d['decision']} has no adjudication row in {adjudicated.name}")
        final = row["final_decision"] if row else "keep_label"
        if final not in ("keep_label", "correct", "exclude"):
            raise Refused(f"{rid}: final_decision {final!r} (allowed keep_label, correct, exclude)")
        if row and not (d["decision"] == "ACCEPT" and final == "keep_label") and not row["adjudicator_reason"].strip():
            raise Refused(f"{rid}: adjudicator_reason required")
        rec = copy.deepcopy(draft)
        if final == "correct":
            fields = check.pairs(row["final_fields"], set(parts["columns"]) | _columns(draft))
            if isinstance(fields, str):
                raise Refused(f"{rid}: final_fields {fields}")
            if "critical" in fields:
                crit = _yes(fields.pop("critical"))
            for k, v in fields.items():
                _set_field(rec, k, v)
        out = {"record_type": "expected", "id": rid, "critical": crit, **scored_from_draft(rid, rec, workflow),
               "final_decision": final}
        if final == "correct":
            out["corrected"] = row["final_fields"]
        recs.append(out)

    rejected = []
    for m in parts["missed"]:
        row = adj.get(m["id"])
        if row is None:
            raise Refused(f"{m['id']}: Missed row has no adjudication row in {adjudicated.name}")
        used.add(m["id"])
        if row["final_decision"] == "reject_add":
            if not row["adjudicator_reason"].strip():
                raise Refused(f"{m['id']}: adjudicator_reason required")
            rejected.append(m["id"])
            continue
        if row["final_decision"] != "add":
            raise Refused(f"{m['id']}: final_decision {row['final_decision']!r} (allowed add, reject_add)")
        short = {"metric", "value", "operator", "page", "quote", "kind", "critical", "expected.metric",
                 "expected.value"}
        template = next(iter(drafts.values()), {})
        fields = check.pairs(row["final_fields"], short | set(parts["columns"]) | _columns(template))
        if isinstance(fields, str):
            raise Refused(f"{m['id']}: final_fields {fields}")
        crit_adj = fields.pop("critical", "").strip().lower()
        if crit_adj not in ("yes", "no"):
            raise Refused(f"{m['id']}: an added fact needs its criticality adjudicated: critical=yes or critical=no "
                          "in final_fields (the reviewer's mark is not assumed)")
        ident = {}
        if set(fields) <= short:
            fields = {k.removeprefix("expected."): v for k, v in fields.items()}
        else:  # workbook-column form (as a correction): mapped to the scorer's view exactly as a draft record is
            draft_like = _blank_like(template)
            for k, v in fields.items():
                _set_field(draft_like, k, v)
            sc = scored_from_draft(m["id"], draft_like, workflow)
            base = ("kind", "metric", "value", "operator", "page", "quote")
            ident = {k: v for k, v in sc.items() if k not in base}
            fields = {k: sc[k] for k in base if sc.get(k) is not None}
        fields.setdefault("page", m.get("page"))
        fields.setdefault("quote", m.get("exact quote"))
        rec = {**_added(m["id"], fields, crit_adj == "yes", f"reviewer {reviewer}, Missed sheet"), **ident}
        rec["critical_reviewer_marked"] = _yes(m.get("critical? (yes/no)"))
        recs.append(rec)
    extra = sorted(set(adj) - used)
    if extra:
        raise Refused(f"{adjudicated.name}: rows for unknown records {extra}")

    dates = [r["date"] for r in adj.values()]
    header = {"record_type": "header", "key_status": INDEPENDENT, "document": name, "family": name,
              "source_sha256": sha, "reviewer": reviewer, "adjudicator": adjudicator,
              "adjudicated_on": max(dates) if dates else None,
              "returns_sha256": {parts["return_file"]: parts["return_sha256"], adjudicated.name: adj_sha},
              "imported_from": {"draft_key": parts["key_file"].as_posix(),
                                "draft_key_sha256": sha256_file(parts["key_file"])},
              "rejected_additions": rejected,
              "counts": _counts(recs)}
    if dry_run:
        header["synthetic"] = True
    return _write_key(out_dir / f"{name}.jsonl", header, recs)


def _columns(draft: dict) -> set[str]:
    cols = {"page", "quote", "critical"}
    if isinstance(draft.get("expected"), dict):
        cols |= {f"expected.{k}" for k in draft["expected"]}
    else:
        cols |= {f"expected.{k}" for k in ("metric", "operator", "value.as_printed", "value.normalised")}
    if isinstance(draft.get("location"), dict):
        cols |= set(draft["location"])
    return cols


def _counts(recs: list[dict]) -> dict:
    c: dict[str, int] = {}
    for r in recs:
        c[r["final_decision"]] = c.get(r["final_decision"], 0) + 1
    c["critical_scored"] = sum(1 for r in recs if r["critical"] is True and r["final_decision"] != "exclude")
    return c


# ---------------------------------------------------------------- packet mode (55-row set)


def _read_csv(p: Path) -> list[dict]:
    with p.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _packet_section_a(returns_md: Path) -> dict[str, tuple[str, str]]:
    """RETURNS.md section A: {file pattern: (recorded sha, recorded person)}."""
    out = {}
    for line in returns_md.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 7 and cells[0].startswith("`") and cells[0].endswith(".csv`"):
            m = HEX64.search(cells[3])
            adj_file = cells[0] in ("`adjudicated.csv`", "`missing.adjudicated.csv`")
            out[cells[0].strip("`")] = (m.group(0) if m else "", cells[5] if adj_file else cells[4])
    return out


def import_packet(doc: str, reviewer: str, adjudicator: str, packet: Path, returns_md: Path, candidate: Path,
                  out_dir: Path, dry_run: bool = False, synthetic_packet: bool = False) -> Path:
    if reserved(doc):
        raise Refused(f"{doc}: reserved family (UPP / Thames Water); never imported or scored")
    if reviewer.strip().upper() == adjudicator.strip().upper():
        raise Refused("the reviewer and the adjudicator must be different people")
    if dry_run and not synthetic_packet:
        raise Refused(f"{doc}: --dry-run takes synthetic returns only")
    if synthetic_packet and not dry_run:
        raise Refused(f"{doc}: a synthetic packet is for --dry-run only")
    cr = _load("check_return", ROOT / "tests" / "fixtures" / "labels" / "review-packet" / "tools" / "check_return.py")
    errs: list[str] = []
    cr.check_templates(packet, errs)
    review = cr.check_review(packet, reviewer, errs)
    missing = cr.check_missing(packet, reviewer, errs)
    cr.check_notes(packet, reviewer, missing, errs)
    cr.check_adjudicated(packet, reviewer, adjudicator, review, missing, errs)
    criticality = cr.check_adjudicated_criticality(packet, reviewer, missing, errs)
    if errs:
        raise Refused("the packet returns fail check_return.py: " + "; ".join(errs))
    files = {"adjudication.<R>.csv": packet / f"adjudication.{reviewer}.csv",
             "missing.<R>.csv": packet / f"missing.{reviewer}.csv",
             "document-notes.<R>.csv": packet / f"document-notes.{reviewer}.csv",
             "adjudicated.csv": packet / "adjudicated.csv",
             "missing.adjudicated.csv": packet / "missing.adjudicated.csv"}
    recorded = _packet_section_a(returns_md)
    for pattern, f in files.items():
        sha, who = recorded.get(pattern, ("", ""))
        if sha != sha256_file(f):
            raise Refused(f"{f.name}: SHA-256 is not the one recorded in RETURNS.md section A")
        want = adjudicator if pattern in ("adjudicated.csv", "missing.adjudicated.csv") else reviewer
        if who != want:
            raise Refused(f"{f.name}: RETURNS.md records {who!r}, not {want!r}")
    labels = [r for r in _read_csv(packet / "adjudication.csv") if r["document"] == doc]
    adj = {r["item_id"]: r for r in _read_csv(files["adjudicated.csv"]) if r["document"] == doc}
    notes = [r for r in _read_csv(files["document-notes.<R>.csv"]) if r["document"] == doc]
    if not labels and not notes and not any(r["document"] == doc for r in missing):
        raise Refused(f"{doc}: no packet rows")
    sha = source_sha(candidate, doc)
    recs = []
    for lab in labels:
        iid = lab["item_id"]
        row = adj[iid]
        unit = lab.get("unit_or_currency")
        try:
            value, compound = packet_value(lab["label_value"], unit, lab.get("value_as_printed"))
        except Refused as e:
            raise Refused(f"{iid}: {e}") from None
        rec = {"metric": lab["metric"], "value": value, "operator": lab["operator"] or None,
               "page": _page(lab["page"]), "quote": lab["source_quote"],
               **key_identity(lab.get("clause"), unit, lab.get("period_to"))}
        if compound:
            rec["compound"] = True
        kind = PACKET_KIND.get(lab["kind"], lab["kind"])
        final = row["final_decision"]
        if final == "correct":
            for k, v in cr.pairs(row["final_fields"]).items():
                if k in ("metric", "operator", "quote"):
                    rec[k] = v
                elif k == "value":  # a corrected value is in the packet's unit, converted as the label (rule U)
                    rec["value"] = packet_value(v, unit, None)[0]
                elif k == "page":
                    rec["page"] = _page(v)
        if kind == "must_block":
            rec["value"] = None
        out = {"record_type": "expected", "id": iid, "critical": True, "kind": kind, **rec, "final_decision": final}
        if final == "correct":
            out["corrected"] = row["final_fields"]
        recs.append(out)
    rejected = []
    for iid, m in zip(cr.new_ids(missing), missing, strict=True):
        if m["document"] != doc:
            continue
        row = adj[iid]
        if row["final_decision"] == "reject_add":
            rejected.append(iid)
            continue
        if m["kind"] not in MISSING_KIND:
            raise Refused(f"{iid}: a {m['kind']} row cannot be added as a figure")
        fields = {k: m[k] for k in ("metric", "value", "operator", "page", "quote") if m.get(k)}
        fields.update(cr.pairs(row["final_fields"]))
        fields["kind"] = MISSING_KIND[m["kind"]]
        crit = criticality.get(iid, "")
        if crit not in ("critical", "non_critical"):  # never assumed: an unresolved criticality stops the import
            raise Refused(f"{iid}: adjudicated_criticality {crit!r} is unresolved; it must be critical or non_critical")
        rec = _added(iid, fields, crit == "critical", f"reviewer {reviewer}, missing.{reviewer}.csv")
        rec["reviewer_criticality"] = m["reviewer_criticality"]
        recs.append(rec)
    dates = [r["date"] for r in adj.values()]
    header = {"record_type": "header", "key_status": INDEPENDENT, "document": doc, "family": doc,
              "source_sha256": sha, "reviewer": reviewer, "adjudicator": adjudicator,
              "adjudicated_on": max(dates) if dates else None,
              "returns_sha256": {f.name: sha256_file(f) for f in files.values()},
              "imported_from": {"adjudication.csv": sha256_file(packet / "adjudication.csv")},
              "rejected_additions": rejected,
              "document_notes": [{"note_type": n["note_type"], "note": n["note"]} for n in notes],
              "counts": _counts(recs)}
    if dry_run:
        header["synthetic"] = True
    return _write_key(out_dir / f"{doc}.jsonl", header, recs)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="mode", required=True)
    for mode in ("workbook", "packet"):
        p = sub.add_parser(mode)
        p.add_argument("document")
        p.add_argument("reviewer")
        p.add_argument("adjudicator")
        p.add_argument("--returns", type=Path, default=Path("tests/fixtures/labels/independent/RETURNS.md"))
        p.add_argument("--candidate", type=Path,
                       default=Path("tests/fixtures/labels/independent/CANDIDATE-38ab291-dev.json"))
        p.add_argument("--out-dir", type=Path, default=Path("tests/fixtures/labels/independent/keys"))
        p.add_argument("--dry-run", action="store_true", help="synthetic returns only; the key is marked synthetic")
        if mode == "workbook":
            p.add_argument("--dir", type=Path,
                           default=Path("tests/fixtures/labels/review-packet/draft-keys-2026-12-05"))
            p.add_argument("--labels", type=Path, default=Path("labels"))
            p.add_argument("--adjudicated", type=Path)
        else:
            p.add_argument("--packet", type=Path, default=Path("tests/fixtures/labels/review-packet"))
            p.add_argument("--synthetic-packet", action="store_true", help="the packet files are synthetic")
    a = ap.parse_args(argv)
    try:
        if a.mode == "workbook":
            out = import_workbook(a.document, a.reviewer, a.adjudicator, a.dir, a.returns, a.labels,
                                  a.adjudicated or a.dir / "draft-keys-adjudicated.csv", a.candidate, a.out_dir,
                                  a.dry_run)
        else:
            out = import_packet(a.document, a.reviewer, a.adjudicator, a.packet, a.returns, a.candidate, a.out_dir,
                                a.dry_run, a.synthetic_packet)
    except Refused as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    print(out.as_posix())
    return 0


if __name__ == "__main__":
    sys.exit(main())
