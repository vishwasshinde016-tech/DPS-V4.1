"""Score saved DPS runs against a source-checked analyst answer set (tests/fixtures/labels/answer-set/*.jsonl).

The answer set is value-level: one record per printed number a covenant system needs (a threshold, a step-down row,
a scheduled payment, a deadline), with clause, operator, page, period and verbatim quote. DPS facts are scored by the
same unit: facts that carry a number. Shared pieces (quote overlap, failure-rate bounds) come from common.py.

Each answer-set record is in scope or out of scope (pricing and fees; no comparison, such as "whole multiple"
increments; a number inside a definition in clause 1.1 / 1.01, which DPS links to the covenants that use it instead
of storing it as a fact: PROTOCOL.md rule 4), and ambiguous or not; out-of-scope and ambiguous records
are scored and reported separately. Each in-scope record gets one outcome:

  MISSING                 no DPS fact for it
  WRONG_VALUE_OR_OPERATOR a DPS fact for the same text with another number or comparison
  WRONG_ATTACHMENT        the right number and comparison, attached to another clause, period or page
  CORRECT                 number, comparison, clause, period and page all agree
  FOUND_WITHOUT_VALUE     a DPS fact for the same text that stores no number (e.g. a reporting deadline)

and every matched outcome is split by what DPS did with the fact: ACCEPTED (gate grounded and reconciled with the
parser, so it is served once the job is approvable) or REVIEW (sent to a reviewer). DPS facts left over are DUPLICATE
(a second fact for an already matched record), OUT_OF_SCOPE_FOUND (cited from a clause the answer set's
`scope.json` puts out of scope, such as AED tax and indemnity mechanics; never matched and never a false pass) or
UNSUPPORTED (no record; ACCEPTED or REVIEW). An ACCEPTED wrong or unsupported fact is a false pass.

A record with `period_test_dates` (month-day list, e.g. AED Quarter Dates) is compared on the test dates its period
covers, not on its literal bounds: "on a Quarter Date in 2017" is 2017-03-31..2017-12-31 or 2017-01-01..2017-12-31.

Usage: python goldkit/score_answer_set.py <runs.json> <out_dir> [--regate]
runs.json: {"documents": {name: {"answer_set": path, "pdf": path}}, "runs": [{"document", "label", "job_id",
            "attempt_dir", "persisted": null | {"db_url": ..., "job_id": ...}}]}
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import quote_overlap, sha256_file, upper_bound  # noqa: E402

_PRICING = re.compile(
    r"applicable rate|margin|\bfees?\b|interest rate|per annum|commitment fee|letter of credit fee", re.I
)


def _dec(v) -> Decimal | None:
    if v in (None, ""):
        return None
    try:
        return Decimal(str(v).replace(",", ""))
    except InvalidOperation:
        return None


def _clause_key(c) -> str:
    """'7.02(f)' -> '7.02'; '1.01 "Applicable Rate"' -> '1.01'; 'Schedule 6 row 3' -> 'schedule 6'."""
    c = str(c or "").strip().lower()
    m = re.match(r"schedule\s+(\w+)", c)
    if m:
        return f"schedule {m.group(1)}"
    m = re.match(r"(?:section|clause)?\s*(\d+(?:\.\d+)*)", c)
    return m.group(1) if m else c


def out_of_scope_clauses(path: Path) -> frozenset[str]:
    """Top-level clause numbers the owner put out of scope for this answer set
    (tests/fixtures/labels/answer-set/scope.json)."""
    f = path.parent / "scope.json"
    if not f.exists():
        return frozenset()
    doc = json.loads(f.read_text(encoding="utf-8")).get(path.stem) or {}
    return frozenset(str(c) for cs in (doc.get("out_of_scope_clauses") or {}).values() for c in cs)


def _top(clause) -> str:
    return _clause_key(clause).split(".")[0]


def _is_out(clause, out_clauses: frozenset[str]) -> bool:
    """A clause is out of scope when its top-level number is listed ("13") or it is, or is under, a listed clause
    ("20.11.2")."""
    key = _clause_key(clause)
    return _top(clause) in out_clauses or any("." in o and (key == o or key.startswith(o + ".")) for o in out_clauses)


def _test_dates(frm: str | None, to: str | None, md: list[str]):
    """The test dates a period covers, as a comparable value; an open side keeps only its nearest test date."""
    from datetime import date

    def dates(y0: int, y1: int):
        return [date(y, int(m), int(d)) for y in range(y0, y1 + 1) for m, d in (x.split("-") for x in md)]

    a = date.fromisoformat(frm) if frm else None
    b = date.fromisoformat(to) if to else None
    if a and b:
        return ("set", tuple(x for x in dates(a.year, b.year) if a <= x <= b))
    if a:
        return ("from", min(x for x in dates(a.year, a.year + 1) if x >= a))
    if b:
        return ("to", max(x for x in dates(b.year - 1, b.year) if x <= b))
    return ("any",)


def _same_period(g: dict, p: dict) -> bool:
    if g.get("period_test_dates"):
        md = g["period_test_dates"]
        return _test_dates(g["period_from"], g["period_to"], md) == _test_dates(p["period_from"], p["period_to"], md)
    return (p["period_from"], p["period_to"]) == (g["period_from"], g["period_to"])


def load_answer_set(path: Path) -> list[dict]:
    out_clauses = out_of_scope_clauses(path)
    out = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines()):
        if not line.strip():
            continue
        r = json.loads(line)
        amb = r.get("ambiguous") or {}
        text = " ".join(str(r.get(k) or "") for k in ("clause", "metric", "unit_or_currency"))
        scope = "in"
        if r.get("scope"):  # an owner decision on this record overrides the rules below (NV5 8.01(a)(ii))
            scope = r["scope"]
        elif r.get("operator") == "none":
            scope = "out:no_comparison"
        elif _PRICING.search(text):
            scope = "out:pricing_or_fee"
        elif re.match(r"1\.0?1\s", str(r.get("clause") or "")):
            scope = "out:definition"  # linked to the covenants that use it (definitions_used), not a fact itself
        elif _is_out(r.get("clause"), out_clauses):
            scope = "out:clause"
        val = r.get("value") or {}
        out.append(
            {
                "gid": f"{path.stem}#{i + 1:03d}",
                "clause": r.get("clause"),
                "metric": r.get("metric"),
                "operator": r.get("operator"),
                "value": _dec(val.get("normalised")) if not isinstance(val.get("normalised"), str) else None,
                "value_text": val.get("as_printed"),
                "percent": "%" in str(val.get("as_printed") or "")
                or "per cent" in str(r.get("unit_or_currency") or ""),
                "period_from": r.get("period_from"),
                "period_to": r.get("period_to"),
                "period_test_dates": r.get("period_test_dates"),
                "page": r.get("page"),
                "quote": r.get("quote") or "",
                "doc_sha256": r.get("doc_sha256"),
                "ambiguous": bool(amb.get("flag")),
                "ambiguous_why": amb.get("why"),
                "scope": scope,
            }
        )
    return out


def _same_value(g: dict, p: dict) -> bool:
    gv, pv = g["value"], p["value"]
    if gv is None or pv is None:
        return False
    return gv == pv or (g["percent"] and gv * 100 == pv)


def _accepted(p: dict) -> bool:
    if "delivered_accepted" in p:
        return bool(p["delivered_accepted"])
    return p["gate"] == "grounded" and p["reconciled"]


def regate_arg(run: dict, regated: bool) -> str | None:
    """The `regate` argument of facts_reconstructed: None means "do not regate", so a regated run with no currency
    gets "" (SIM-011: NV5 run specs without the key were scored with their saved gates)."""
    return (run.get("cp_currency") or "") if regated else None


def facts_reconstructed(attempt: Path, pdf: str, regate: str | None = None) -> tuple[list[dict], dict]:
    """The run's saved items as the worker stores them, reconciled against the run's own saved parse. With `regate`
    (the run's cp_currency, or "" for none), the saved model output first goes through today's gates (no model call)."""
    import pypdfium2 as pdfium

    from dps_v2.engine import reconcile
    from dps_v2.service import worker

    saved = json.loads((attempt / "items.json").read_text(encoding="utf-8"))
    if isinstance(saved, dict):  # a certificate run saves {"items": [...], "summary": {...}}
        saved = saved.get("items") or []
    if regate is not None:
        sys.path.insert(0, str(ROOT / "tools"))
        from replay_job import regate as _regate

        saved = _regate(pdf, saved, regate or None)
    rows = worker._fact_rows({"id": "EVAL", "cp_id": "EVAL"}, saved, "EVAL")
    runs = sorted((attempt / "udr").glob("dps/*/parse-runs/*")) if (attempt / "udr").exists() else []
    info = {"items_sha256": sha256_file(str(attempt / "items.json")), "parse_run": None, "parse_source_sha256": None}
    saved_summary = attempt / "doc_summary.json"  # the run's own completeness verdict (residual pass, count check)
    complete = json.loads(saved_summary.read_text(encoding="utf-8")).get("complete") if saved_summary.exists() else None
    info["run_complete"] = complete
    if not runs:
        info["job_state"] = ["incomplete" if complete is False else "review_ready", "no_parse"]
        return [_row(r, None) for r in rows], {**info, "reconciliation": "none (no saved parse)"}
    folder = runs[-1]
    man = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    n = len(pdfium.PdfDocument(pdf))
    res = reconcile.reconcile(rows, folder, "", man["document_version_id"], man["source"]["sha256"], n)
    info.update(parse_run=folder.name, parse_source_sha256=man["source"]["sha256"], reconciliation="reconstructed")
    if complete is False:  # the worker publishes an incomplete run as incomplete and never reconciles it
        info["job_state"] = ["incomplete", "incomplete"]
    else:
        info["job_state"] = ["approvable", "reconciled"] if res.approvable else ["review_ready", "reconcile_blocked"]
    return [_row(r, res.facts[r["id"]]) for r in rows], info


def facts_persisted(db_url: str, job_id: str) -> tuple[list[dict], dict]:
    """db_url may be "env:NAME" so that no password is written into runs.json."""
    import os

    from sqlalchemy import create_engine, text

    eng = create_engine(os.environ[db_url[4:]] if db_url.startswith("env:") else db_url)
    from sqlalchemy import inspect

    # V3 store: engine tables are dps_engine_job / dps_engine_fact (cov_dps_* is the V3 ledger); older runs: cov_dps_*
    jt, ft = ("dps_engine_job", "dps_engine_fact") if inspect(eng).has_table("dps_engine_job") else ("cov_dps_job",
                                                                                                    "cov_dps_fact")
    with eng.connect() as c:
        job = dict(
            c.execute(
                text(
                    "SELECT id, state, stage, error_detail, document_version_ids, result_revision "
                    f"FROM {jt} WHERE id=:j"
                ),
                {"j": job_id},
            )
            .mappings()
            .one()
        )
        rev = job["result_revision"]
        rows = [
            dict(r)
            for r in c.execute(
                text(f"SELECT * FROM {ft} WHERE job_id=:j AND revision=:r"), {"j": job_id, "r": rev}
            ).mappings()
        ]
    from dps_v2.cts import payload as cts_payload

    docs = json.loads(job["document_version_ids"])
    out = []
    for r in rows:
        reasons = json.loads(r["reasons_json"] or "[]")
        needs_check, _ = cts_payload.check(r, job)
        out.append(
            {
                "id": r["id"],
                "clause": r["clause"],
                "metric": r["metric_code"],
                "operator": r["operator"],
                "value": _dec(r["num_value"]),
                "unit": r["unit"],
                "currency": r["currency"],
                "period_from": str(r["effective_from"]) if r["effective_from"] else None,
                "period_to": str(r["effective_to"]) if r["effective_to"] else None,
                "page": r["page_no"],
                "quote": r["quote"] or "",
                "gate": r["state"],  # grounded / needs_confirmation, or unresolved once reconciliation failed
                "reconciled": "RECONCILED" in reasons,
                "delivered_accepted": not needs_check,
                "reasons": reasons,
            }
        )
    return out, {
        "job_state": [job["state"], job["stage"]],
        "document_sha256": docs[0].get("sha256"),
        "reconciliation": "persisted",
    }


def _row(r: dict, rec: dict | None) -> dict:
    return {
        "id": r["id"],
        "clause": r["clause"],
        "metric": r["metric_code"],
        "operator": r["operator"],
        "value": _dec(r["num_value"]),
        "unit": r["unit"],
        "currency": r["currency"],
        "period_from": str(r["effective_from"]) if r["effective_from"] else None,
        "period_to": str(r["effective_to"]) if r["effective_to"] else None,
        "page": (rec or {}).get("page") or r["page_no"],
        "quote": r["quote"] or "",
        "gate": r["state"],
        "reconciled": bool(rec) and rec["state"] == "reconciled",
        "reasons": (rec or {}).get("reasons", []),
    }


def score(gold: list[dict], facts: list[dict], out_clauses: frozenset[str] = frozenset()) -> dict:
    out_found = [p for p in facts if _is_out(p["clause"], out_clauses)]
    facts = [p for p in facts if not _is_out(p["clause"], out_clauses)]
    preds = [p for p in facts if p["value"] is not None]
    cands = []
    for gi, g in enumerate(gold):
        for pi, p in enumerate(preds):
            if g["page"] and p["page"] and abs(int(g["page"]) - int(p["page"])) > 1:
                continue
            same = _same_value(g, p)
            ov = quote_overlap(g["quote"], p["quote"])
            if not same and ov < 0.5:
                continue
            if same and ov < 0.3 and _clause_key(p["clause"]) != _clause_key(g["clause"]):
                continue  # an equal number in another clause on an adjacent page is another fact (AED 24.1 vs 23.5.3)
            s = (2.0 if same else 0.0) + ov + (0.5 if p["operator"] == g["operator"] else 0)
            s += 0.3 if _clause_key(p["clause"]) == _clause_key(g["clause"]) else 0
            s += 0.5 if g["period_from"] and p["period_from"] == g["period_from"] else 0
            cands.append((s, gi, pi))
    cands.sort(key=lambda x: -x[0])
    g2p: dict[int, int] = {}
    used: set[int] = set()
    for _, gi, pi in cands:
        if gi in g2p or pi in used:
            continue
        g2p[gi], _ = pi, used.add(pi)
    # a record no fact with a number matches may still be a duty DPS found without storing its number (a reporting
    # deadline kept only in the item's deadline_ref): matched on the text alone, it is FOUND_WITHOUT_VALUE
    textual = [p for p in facts if p["value"] is None]
    tcands = sorted(
        (
            (quote_overlap(g["quote"], t["quote"]), gi, ti)
            for gi, g in enumerate(gold)
            if gi not in g2p
            for ti, t in enumerate(textual)
            if not (g["page"] and t["page"] and abs(int(g["page"]) - int(t["page"])) > 1)
        ),
        key=lambda x: -x[0],
    )
    g2t: dict[int, int] = {}
    tused: set[int] = set()
    for ov, gi, ti in tcands:
        if ov >= 0.5 and gi not in g2t and ti not in tused:
            g2t[gi] = ti
            tused.add(ti)
    outcomes = []
    for gi, g in enumerate(gold):
        pi = g2p.get(gi)
        if pi is None:
            t = textual[g2t[gi]] if gi in g2t else None
            outcomes.append(
                {"gid": g["gid"], "outcome": "MISSING"}
                if t is None
                else {
                    "gid": g["gid"],
                    "outcome": "FOUND_WITHOUT_VALUE",
                    "disposition": "ACCEPTED" if _accepted(t) else "REVIEW",
                    "fact": {k: v for k, v in t.items() if k not in ("quote", "reasons", "value")},
                }
            )
            continue
        p = preds[pi]
        why = []
        if not _same_value(g, p):
            why.append(f"value {g['value_text']!s} != {p['value']}")
        if g["operator"] != p["operator"]:
            why.append(f"operator {g['operator']} != {p['operator']}")
        if why:
            kind = "WRONG_VALUE_OR_OPERATOR"
        else:
            if _clause_key(p["clause"]) != _clause_key(g["clause"]):
                why.append(f"clause {g['clause']} != {p['clause']}")
            if (g["period_from"] or g["period_to"]) and not _same_period(g, p):
                why.append(f"period {g['period_from']}..{g['period_to']} != {p['period_from']}..{p['period_to']}")
            if p["page"] != g["page"]:
                why.append(f"page {g['page']} != {p['page']}")
            kind = "WRONG_ATTACHMENT" if why else "CORRECT"
        outcomes.append(
            {
                "gid": g["gid"],
                "outcome": kind,
                "disposition": "ACCEPTED" if _accepted(p) else "REVIEW",
                "fact": {
                    k: (str(v) if isinstance(v, Decimal) else v) for k, v in p.items() if k not in ("quote", "reasons")
                },
                "fact_reasons": [x for x in p["reasons"] if not x.startswith("VALUE_TAG")][:4],
                "why": why,
            }
        )
    leftover = []
    matched_p = {pi: gi for gi, pi in g2p.items()}
    for pi, p in enumerate(preds):
        if pi in matched_p:
            continue
        # the same number and comparison as an already matched record, anywhere (a compliance-certificate form
        # restating the covenant on another page is a duplicate, not a new fact)
        dup = next(
            (
                gold[gi]["gid"]
                for gi, mpi in g2p.items()
                if _same_value(gold[gi], p) and p["operator"] == preds[mpi]["operator"]
            ),
            None,
        )
        leftover.append(
            {
                "outcome": "DUPLICATE" if dup else "UNSUPPORTED",
                "of": dup,
                "disposition": "ACCEPTED" if _accepted(p) else "REVIEW",
                "fact": {k: (str(v) if isinstance(v, Decimal) else v) for k, v in p.items() if k not in ("reasons",)},
            }
        )
    for p in out_found:
        leftover.append(
            {
                "outcome": "OUT_OF_SCOPE_FOUND",
                "of": None,
                "disposition": "ACCEPTED" if _accepted(p) else "REVIEW",
                "fact": {k: (str(v) if isinstance(v, Decimal) else v) for k, v in p.items() if k not in ("reasons",)},
            }
        )
    return {
        "outcomes": outcomes,
        "leftover": leftover,
        "facts_with_value": len(preds) + sum(p["value"] is not None for p in out_found),
        "facts_total": len(facts) + len(out_found),
    }


def summarise(gold: list[dict], scored: dict) -> dict:
    by_gid = {g["gid"]: g for g in gold}

    def tally(sel):
        t: dict[str, int] = {}
        for o in scored["outcomes"]:
            g = by_gid[o["gid"]]
            if not sel(g):
                continue
            k = o["outcome"] + (f"/{o['disposition']}" if "disposition" in o else "")
            t[k] = t.get(k, 0) + 1
        return dict(sorted(t.items()))

    core = [g for g in gold if g["scope"] == "in" and not g["ambiguous"]]
    oc = {o["gid"]: o for o in scored["outcomes"]}
    n = len(core)
    found = sum(1 for g in core if oc[g["gid"]]["outcome"] != "MISSING")
    exact = sum(1 for g in core if oc[g["gid"]]["outcome"] == "CORRECT")

    def accepted(kind):
        return sum(1 for g in core if oc[g["gid"]]["outcome"] == kind and oc[g["gid"]].get("disposition") == "ACCEPTED")

    false_pass = {
        "wrong_value_or_operator": accepted("WRONG_VALUE_OR_OPERATOR"),
        "wrong_attachment": accepted("WRONG_ATTACHMENT"),
        "unsupported": sum(
            1 for x in scored["leftover"] if x["outcome"] == "UNSUPPORTED" and x["disposition"] == "ACCEPTED"
        ),
    }
    left: dict[str, int] = {}
    for x in scored["leftover"]:
        k = f"{x['outcome']}/{x['disposition']}"
        left[k] = left.get(k, 0) + 1
    return {
        "scored_records": n,
        "found": found,
        "recall": round(found / n, 4) if n else None,
        "miss_rate_upper95": upper_bound(n - found, n),
        "exact": exact,
        "exact_rate": round(exact / n, 4) if n else None,
        "in_scope": tally(lambda g: g["scope"] == "in" and not g["ambiguous"]),
        "ambiguous_in_scope": tally(lambda g: g["scope"] == "in" and g["ambiguous"]),
        "out_of_scope": tally(lambda g: g["scope"] != "in"),
        "dps_facts_left_over": dict(sorted(left.items())),
        "false_passes": sum(false_pass.values()),
        "false_passes_by_kind": false_pass,
        "facts_with_value": scored["facts_with_value"],
        "facts_total": scored["facts_total"],
    }


JOB_CLASSES = ("approvable", "reconcile_blocked", "review_ready", "incomplete", "timed_out", "failed", "cancelled")


def job_class(job_state: list) -> str:
    """One class per job from its (state, stage) or a failure the run spec records: a failed, timed-out, incomplete or
    blocked job is scored apart from a finished one (Stage 1)."""
    state, stage = (list(job_state) + [None, None])[:2]
    text = f"{state} {stage}".lower()
    if "timeout" in text or "timed_out" in text:
        return "timed_out"
    if state in ("failed", "failed_retry", "error") or stage == "error":
        return "failed"
    if state in ("cancelled", "withdrawn"):
        return "cancelled"
    if state == "incomplete":
        return "incomplete"
    if state == "approvable":
        return "approvable"
    if stage == "reconcile_blocked":
        return "reconcile_blocked"
    return "review_ready"


def job_outcome(job_state: list, s: dict, approval: dict | None = None) -> dict:
    """Job-level result, kept apart from fact-level results:
    - class: approvable, reconcile_blocked, review_ready, incomplete, timed_out, failed or cancelled; zero_facts when
      the job stored no fact at all (a failed job is still scored: every in-scope record counts as missing);
    - wrong_fact_accepted: critical facts accepted although wrong or unsupported (fact level);
    - job_wrongly_approvable: the job is eligible for approval while it misses an in-scope record or holds such a fact;
    - actual_approval: a human approval the run spec records ({"by", "at"}), else None: Spring owns approval, and
      eligibility is never counted as approval.
    Reviews: necessary = wrong or unsupported facts sent to review; unnecessary = correct facts sent to review."""
    t = s["in_scope"]
    missing = t.get("MISSING", 0)
    cls = job_class(job_state)
    left = s["dps_facts_left_over"]
    necessary = sum(v for k, v in t.items() if k.startswith("WRONG") and k.endswith("/REVIEW"))
    necessary += left.get("UNSUPPORTED/REVIEW", 0)
    return {
        "state": job_state,
        "class": cls,
        "zero_facts": s["facts_total"] == 0,
        "wrong_fact_accepted": s["false_passes"],
        "missing_in_scope": missing,
        "job_wrongly_approvable": cls == "approvable" and (missing > 0 or s["false_passes"] > 0),
        "actual_approval": approval or None,
        "approved_while_wrong": bool(approval) and (missing > 0 or s["false_passes"] > 0),
        "reviews_necessary": necessary,
        "reviews_unnecessary": t.get("CORRECT/REVIEW", 0) + t.get("FOUND_WITHOUT_VALUE/REVIEW", 0),
    }


def jobs_by_class(runs: list[dict]) -> dict:
    """Per document: how many jobs ended in each class, and the job-level counts that matter most."""
    out: dict = {}
    for r in runs:
        j = r["job"]
        d = out.setdefault(
            r["document"],
            {**{c: 0 for c in JOB_CLASSES}, "zero_facts": 0, "wrongly_approvable": 0, "actually_approved": 0},
        )
        d[j["class"]] += 1
        d["zero_facts"] += j["zero_facts"]
        d["wrongly_approvable"] += j["job_wrongly_approvable"]
        d["actually_approved"] += bool(j["actual_approval"])
    return out


def main(runs_json: str, out_dir: str, *flags: str) -> None:
    regated = "--regate" in flags  # score what today's code makes of each saved model output
    spec = json.loads(Path(runs_json).read_text(encoding="utf-8"))
    out = Path(out_dir)
    (out / "inputs").mkdir(parents=True, exist_ok=True)
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    report = {
        "code_commit": commit,
        "evidence": "development (both documents were read while building DPS)",
        "documents": {},
        "runs": [],
    }
    golds, outs = {}, {}
    for name, d in spec["documents"].items():
        gold = load_answer_set(Path(d["answer_set"]))
        outs[name] = out_of_scope_clauses(Path(d["answer_set"]))
        pdf_sha = sha256_file(d["pdf"])
        bad = sorted({g["doc_sha256"] for g in gold} - {pdf_sha})
        if bad:
            raise SystemExit(f"{name}: answer-set records cite another file: {bad}")
        golds[name] = gold
        shutil.copy(d["answer_set"], out / "inputs" / Path(d["answer_set"]).name)
        report["documents"][name] = {
            "answer_set": d["answer_set"],
            "answer_set_sha256": sha256_file(d["answer_set"]),
            "pdf_sha256": pdf_sha,
            "out_of_scope_clauses": sorted(outs[name]),
            "records": len(gold),
            "in_scope": sum(g["scope"] == "in" for g in gold),
            "in_scope_ambiguous": sum(g["scope"] == "in" and g["ambiguous"] for g in gold),
            "out_of_scope": {
                s: sum(g["scope"] == s for g in gold) for s in sorted({g["scope"] for g in gold} - {"in"})
            },
            "need_adjudication": [
                {"gid": g["gid"], "clause": g["clause"], "why": g["ambiguous_why"]} for g in gold if g["ambiguous"]
            ],
        }
    for r in spec["runs"]:
        d = spec["documents"][r["document"]]
        att = Path(r.get("attempt_dir") or "")
        no_output = not (att / "items.json").exists() if r.get("attempt_dir") else True
        if no_output and not r.get("persisted"):
            # a job that failed or timed out before writing items is still scored: no facts, every record missing
            facts = []
            info = {"job_state": r.get("job_state") or ["failed", "no_output"], "reconciliation": "none (no output)"}
        elif no_output:
            facts, info = facts_persisted(r["persisted"]["db_url"], r["persisted"]["job_id"])
        elif r.get("persisted") and not regated:
            facts, info = facts_persisted(r["persisted"]["db_url"], r["persisted"]["job_id"])
            info["items_sha256"] = sha256_file(str(att / "items.json"))
            check, _ = facts_reconstructed(att, d["pdf"])  # the reconstruction method, checked against the record

            def key(rows):
                return sorted(
                    str((p["clause"], p["operator"], None if p["value"] is None else float(p["value"]), _accepted(p)))
                    for p in rows
                )

            same = key(facts) == key(check)
            info["reconstruction_matches_persisted"] = same
        else:
            facts, info = facts_reconstructed(att, d["pdf"], regate_arg(r, regated))
            if regated:
                info["reconciliation"] = "regated with today's gates, reconciled"
        sha = info.get("parse_source_sha256") or info.get("document_sha256")
        if sha and sha != report["documents"][r["document"]]["pdf_sha256"]:
            raise SystemExit(f"{r['label']}: run is of another file ({sha})")
        if not no_output:
            shutil.copy(att / "items.json", out / "inputs" / f"{r['label']}.items.json")
        scored = score(golds[r["document"]], facts, outs[r["document"]])
        run = {**r, **info, "summary": summarise(golds[r["document"]], scored)}
        run["job"] = job_outcome(run["job_state"], run["summary"], r.get("approval"))
        run.pop("persisted", None)
        report["runs"].append(run)
        (out / f"{r['label']}.detail.json").write_text(json.dumps(scored, indent=1, default=str), encoding="utf-8")
        s = run["summary"]
        print(
            f"{r['label']:<14} recall {s['recall']} exact {s['exact_rate']} false passes {s['false_passes']}",
            s["in_scope"],
        )
    report["jobs_by_class"] = jobs_by_class(report["runs"])
    (out / "score_report.json").write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    print("saved", out / "score_report.json")


if __name__ == "__main__":
    main(*sys.argv[1:])
