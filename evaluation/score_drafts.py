"""Score batch-2 DPS runs against the DRAFT source-only answer keys
(tests/fixtures/labels/answer-set-draft/<workflow>/*.jsonl).

The keys are DRAFT — PENDING INDEPENDENT REVIEW: every figure here is a development measurement, not an independently
verified accuracy. Outcomes use goldkit/score_answer_set.py's words, per key record:

  CORRECT            a fact with the key's value (scaled to units), on the key's page, for the same covenant/line
  WRONG_ATTACHMENT   the key's value on the key's page, but attached to another covenant or line (or, for an
                     amendment, another target clause)
  WRONG_PAGE         the key's value and covenant/line, cited from another page
  MISSING            nothing of the above
  NOT_SCORED         a key kind DPS has no fact type for (e.g. a compliance sentence), listed, never counted as a pass

Each matched fact is ACCEPTED (state grounded/verified) or REVIEW (needs confirmation / unresolved). Per job:
  critical misses        critical keys MISSING, WRONG_ATTACHMENT or WRONG_PAGE
  false approval         the job reached approvable while a critical key is missed or wrongly associated
  unnecessary reviews    facts sent to REVIEW that match a key CORRECTLY (the reviewer re-checks a right figure)
  reviewer workload      every fact in REVIEW

Usage: python evaluation/score_drafts.py <runs dir> <out.json>
"""

from __future__ import annotations

import json
import re
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dps.extraction.amendments import norm_ref  # noqa: E402

KEYS = ROOT / "tests" / "fixtures" / "labels" / "answer-set-draft"
RUN_KEYS = {  # run name -> key file
    "amd-nv5": "amendment/nv5_amendment1.jsonl",
    "amd-wb9085": "amendment/wb9085_amendment.jsonl",
    "amd-select-comfort": "amendment/select_comfort_waiver_2009a.jsonl",
    "fin-nv5-q1": "financials/nv5_10q_2020-03-28.jsonl",
    "fin-nv5-q2": "financials/nv5_10q_2020-06-27.jsonl",
    "fin-vicpol-xlsx": "financials/au_vicpol_fs_2020-21_xlsx.jsonl",
    "fin-ceylon": "financials/lk_ceylon_grain_elevators_ar_2024.jsonl",
    "cert-maithon": "certificates/maithon.jsonl",
    "cert-southern-water": "certificates/southern_water.jsonl",
    "cert-vital-energi": "certificates/vital_energi.jsonl",
}
SCALE = {
    "UNITS": 1,
    "THOUSANDS": 1000,
    "THOUSAND": 1000,
    "MILLIONS": 10**6,
    "MILLION": 10**6,
    "CRORE": 10**7,
    "LAKH": 10**5,
    None: 1,
}
GENERIC = {"RATIO", "TEST", "COVENANT", "TOTAL", "THE", "OF", "TO", "AND", "LEVEL", "NET", "CONSOLIDATED", "GROUP"}
SYN = {
    "DSCR": "DEBT SERVICE COVERAGE",
    "ICR": "INTEREST COVER",
    "FACR": "FIXED ASSET COVERAGE",
    "COVER": "COVERAGE",
    "BORROWINGS": "DEBT",
    "LIABILITIES": "LIABILITIES",
    "FINANCE": "INTEREST",
    "COST": "EXPENSE",
    "DEPRECIATION AMORTISATION": "D_AND_A",
    "AMORTIZATION": "D_AND_A",
    "EARNINGS": "PROFIT",
    "INCOME": "PROFIT",
    "STOCKHOLDERS": "EQUITY",
    "SHAREHOLDERS": "EQUITY",
    "REVENUES": "REVENUE",
    "SALES": "REVENUE",
}
ITEM = {
    "interest_expense": "INTEREST EXPENSE",
    "d_and_a": "D_AND_A",
    "total_debt": "DEBT",
    "debt_current": "DEBT",
    "debt_noncurrent": "DEBT",
    "credit_facility_outstanding": "DEBT",
    "operating_profit": "OPERATING PROFIT",
    "net_profit": "PROFIT",
    "profit_before_tax": "PROFIT BEFORE TAX",
    "cash": "CASH",
    "capex": "CAPEX",
}


def _dec(v) -> Decimal | None:
    if v in (None, ""):
        return None
    try:
        return Decimal(str(v).replace(",", "").replace("(", "-").replace(")", "").strip().rstrip("%x"))
    except InvalidOperation:
        return None


def _tokens(name: str | None) -> set[str]:
    s = (name or "").upper().replace("&", " AND ").replace("_", " ")  # FINANCE_COST: words, so synonyms apply
    for k, v in SYN.items():
        s = re.sub(rf"\b{k}\b", v, s)
    return {t for t in re.split(r"[^A-Z0-9]+", s) if t and t not in GENERIC}


def _same_line(key_name: str | None, fact_metric: str | None) -> bool:
    a, b = _tokens(key_name), _tokens(fact_metric)
    return bool(a and b) and (a <= b or b <= a or len(a & b) >= 2)


def _close(a: Decimal, b: Decimal) -> bool:
    return abs(a - b) <= max(Decimal("0.006"), abs(a) * Decimal("0.0005"))


def _review(f: dict) -> bool:
    return (f.get("state") or "").lower() not in ("grounded", "verified")


def _key_value(rec: dict, workflow: str) -> tuple[Decimal | None, str | None]:
    e = rec["expected"]
    if workflow == "financials":
        v = _dec(e.get("value"))
        return (v * SCALE.get((e.get("scale") or "UNITS").upper(), 1) if v is not None else None), ITEM.get(
            e.get("item"), (e.get("item") or "").replace("_", " ")
        )
    if workflow == "certificates":
        return _dec(e.get("reported_value") if e.get("kind") == "reported_figure" else e.get("threshold")), e.get(
            "metric"
        )
    return _dec(e.get("value")), e.get("metric")


_ACTIVATION_LABEL = re.compile(
    r"conditions?\s+(?:to|of)\s+effectiveness|conditions?\s+precedent|become\s+effective", re.I
)
# batch 4f: a key CONDITION is an event that ends a waiver or a prerequisite to its taking effect; only facts of
# the same role can satisfy it (a termination event once stood as the "nearest" fact for the paragraph 3 label)
_ACT_CLAUSE = re.compile(r"(?:Paragraph|Section)\s+(\d+)\s+activation\s+\(([a-z]+)\)")


def _para_item(clause) -> tuple[str, str | None]:
    """'3' -> ('3', None); '2(a)' -> ('2', 'a')."""
    m = re.match(r"(\d+)(?:\(([a-z]+)\))?", str(clause or ""))
    return (m.group(1), m.group(2)) if m else ("", None)


_ROLE_OPS = {"activation": ("ACTIVATION",), "termination": ("CONDITION",), "fee": ("ACTIVATION",)}


def _role(e: dict) -> str | None:
    if e.get("op") == "FEE":
        return "fee"
    if e.get("op") != "CONDITION":
        return None
    return "activation" if _ACTIVATION_LABEL.search(e.get("target_clause") or "") else "termination"


def score_run(workflow: str, keys: list[dict], facts: list[dict]) -> list[dict]:
    out = []
    for rec in keys:
        e, loc = rec["expected"], rec["location"]
        page = loc.get("page")
        kind = e.get("kind") or e.get("op") or ("figure" if workflow == "financials" else None)
        row = {
            "id": rec["id"],
            "critical": rec.get("approval_impact") == "critical",
            "kind": kind,
            "ambiguous": bool(rec.get("ambiguity")),
        }
        if workflow == "amendment" and e.get("op") not in ("THRESHOLD", None):
            want = norm_ref(e.get("target_clause") or "")
            role = _role(e)
            hits = [
                f
                for f in facts
                if f["fact_kind"] == "change"
                and json.loads(f.get("str_value") or "{}").get("op") in _ROLE_OPS.get(role, (e["op"],))
            ]
            term = re.search(r"[\"“'‘]([^\"”'’]{2,60})[\"”'’]", e.get("target_clause") or "")
            same = [
                f
                for f in hits
                if (term and term.group(1).lower() in (f.get("clause") or "").lower())
                or (want and (norm_ref(f.get("clause") or "") in want or want in norm_ref(f.get("clause") or "")))
            ]
            if role in ("activation", "fee"):  # batch 4f/4g: prerequisites of the paragraph or section the key names
                para, item = _para_item(loc.get("clause"))
                same = [
                    f
                    for f in hits
                    if f.get("page_no") == page
                    and (m := _ACT_CLAUSE.match(f.get("clause") or ""))
                    and m.group(1) == para
                    and (item is None or m.group(2) == item)
                ]
                if role == "fee" and item is None:  # no item letter: the printed amount (Select Comfort $50,000)
                    v = _dec(e.get("value"))
                    same = [f for f in same if v is not None and _dec(f.get("num_value")) == v]
                hits = same  # a termination event is never the nearest match for an activation label
            if e["op"] == "EFFECTIVE_DATE":
                same = [f for f in facts if str(f.get("effective_from") or "") == str(e.get("effective_from") or "-")]
                hits = same
            # a change of the same kind on another target is not this change: MISSING (the nearest is kept for reading)
            pick = same or hits
            row["outcome"] = "CORRECT" if same else "MISSING"
        else:
            v, name = _key_value(rec, workflow)
            if workflow == "certificates" and e.get("kind") == "threshold" and e.get("threshold"):
                # the printed requirement travels in the figure's own quote ("2.89 > 1.25"): matched there, by line
                thr = str(e["threshold"])
                quoted = [f for f in facts if f.get("page_no") == page and thr in (f.get("quote") or "")]
                right = [f for f in quoted if _same_line(name, f.get("metric_code"))]
                pick = right or quoted
                row["outcome"] = "CORRECT" if right else ("WRONG_ATTACHMENT" if quoted else "MISSING")
                if pick:
                    f = pick[0]
                    row.update(
                        fact=f["id"],
                        fact_metric=f.get("metric_code"),
                        fact_page=f.get("page_no"),
                        handled="REVIEW" if _review(f) else "ACCEPTED",
                    )
                out.append(row)
                continue
            if v is None:
                row["outcome"] = "NOT_SCORED"
                out.append(row)
                continue
            vals = [f for f in facts if (fv := _dec(f.get("num_value"))) is not None and _close(fv, v)]
            on_page = [f for f in vals if page is None or f.get("page_no") == page]
            right = [f for f in on_page if workflow == "amendment" or _same_line(name, f.get("metric_code"))]
            if workflow == "amendment":
                want = norm_ref(e.get("target_clause") or "")
                right = [f for f in on_page if want and want in norm_ref(f.get("clause") or "")]
            elsewhere = [
                f
                for f in vals
                if f not in on_page and (workflow == "amendment" or _same_line(name, f.get("metric_code")))
            ]
            pick = right or on_page or elsewhere
            row["outcome"] = (
                "CORRECT" if right else "WRONG_ATTACHMENT" if on_page else "WRONG_PAGE" if elsewhere else "MISSING"
            )
        if pick:
            f = pick[0]
            row.update(
                fact=f["id"],
                fact_metric=f.get("metric_code"),
                fact_page=f.get("page_no"),
                fact_clause=f.get("clause"),
                handled="REVIEW" if _review(f) else "ACCEPTED",
            )
        out.append(row)
    return out


def summarise(rows: list[dict], facts: list[dict], run: dict) -> dict:
    bad = ("MISSING", "WRONG_ATTACHMENT", "WRONG_PAGE")
    crit = [r for r in rows if r["critical"] and r["outcome"] != "NOT_SCORED"]
    crit_bad = [r for r in crit if r["outcome"] in bad]
    correct_review = {r["fact"] for r in rows if r["outcome"] == "CORRECT" and r.get("handled") == "REVIEW"}
    return {
        "keys": len(rows),
        "outcomes": {o: sum(r["outcome"] == o for r in rows) for o in ("CORRECT", *bad, "NOT_SCORED")},
        "critical_scored": len(crit),
        "critical_correct": sum(r["outcome"] == "CORRECT" for r in crit),
        "critical_misses": [(r["id"], r["outcome"]) for r in crit_bad],
        "wrong_associations": [
            (r["id"], r.get("fact_metric"), r.get("fact_page"), r.get("fact_clause"))
            for r in rows
            if r["outcome"] in ("WRONG_ATTACHMENT", "WRONG_PAGE")
        ],
        "job_state": [run.get("state"), run.get("stage")],
        # a false approval serves a WRONG critical figure (wrong value, line or page) on an approvable job; a keyed line
        # DPS does not extract is a coverage gap (critical_misses), never silently passed: METRICS_NOT_DERIVED marks a
        # covenant input the CP needs and the job did not derive
        "false_approval": run.get("state") == "approvable"
        and any(r["outcome"] in ("WRONG_ATTACHMENT", "WRONG_PAGE") and r.get("handled") == "ACCEPTED" for r in crit),
        "served_wrong_critical": [
            r["id"]
            for r in crit
            if r["outcome"] in ("WRONG_ATTACHMENT", "WRONG_PAGE") and r.get("handled") == "ACCEPTED"
        ],
        "unnecessary_reviews": len(correct_review),
        "reviewer_workload_facts": sum(_review(f) for f in facts),
        "facts": len(facts),
    }


def main(runs_dir: str, out: str) -> None:
    d = Path(runs_dir)
    runs = {r["name"]: r for r in json.loads((d / "runs.json").read_text(encoding="utf-8"))["runs"]}
    res = {"key_status": "DRAFT — PENDING INDEPENDENT REVIEW: development measurement only", "runs": {}}
    for name, kf in RUN_KEYS.items():
        if name not in runs or not (d / name / "facts.json").exists():
            res["runs"][name] = {"status": "NOT_RUN"}
            continue
        lines = [json.loads(x) for x in (KEYS / kf).read_text(encoding="utf-8").splitlines() if x.strip()]
        head = next(x for x in lines if x.get("record_type") == "header")
        keys = [x for x in lines if x.get("record_type") == "expected"]
        facts = json.loads((d / name / "facts.json").read_text(encoding="utf-8"))
        if head["doc"]["sha256"] != runs[name].get("sha256"):
            res["runs"][name] = {
                "status": "KEY_DOC_MISMATCH",
                "key": head["doc"]["sha256"],
                "run": runs[name].get("sha256"),
            }
            continue
        wf = kf.split("/")[0]
        rows = score_run(wf, keys, facts)
        res["runs"][name] = {"summary": summarise(rows, facts, runs[name]), "rows": rows}
        s = res["runs"][name]["summary"]
        print(
            name,
            s["outcomes"],
            "critical",
            f"{s['critical_correct']}/{s['critical_scored']}",
            "false_approval",
            s["false_approval"],
            "review",
            s["reviewer_workload_facts"],
            flush=True,
        )
    Path(out).write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
