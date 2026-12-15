"""Score the frozen DPS candidate against INDEPENDENT (adjudicated) keys. It refuses draft keys.

This scorer changes no DPS code and runs no DPS job. It reads two kinds of JSONL files: key files and prediction
files. It writes one score file, once.

Key file (one per document). The first line is a header:
  {"record_type": "header", "key_status": "INDEPENDENT — ADJUDICATED", "document": "<name>", "family": "<family>",
   "source_sha256": "<64 hex>", "reviewer": "<initials>", "adjudicator": "<other initials>",
   "adjudicated_on": "YYYY-MM-DD", "returns_sha256": {"<return file>": "<64 hex>", ...}}
Each later line is a record:
  {"record_type": "expected", "id": "...", "critical": true, "kind": "actual" | "threshold" | "must_block",
   "metric": "DSCR", "value": "2.24", "operator": ">=", "page": 6, "quote": "optional source excerpt",
   "final_decision": "keep_label" | "correct" | "add" | "exclude"}
Records with "exclude" leave every denominator. "must_block" records need no value. Each says that the job must not
become approvable.

Prediction file (one per document, from the frozen candidate's job). The first line is a header:
  {"record_type": "header", "candidate_commit": "<sha>", "document": "<name>", "source_sha256": "<64 hex>",
   "job_state": "approvable" | "reconcile_blocked" | "incomplete" | ...}
Each later line is a fact:
  {"record_type": "fact", "fact_id": "...", "metric": "DSCR", "value": "2.24", "operator": ">=", "page": 6,
   "quote": "source excerpt", "status": "approved" | "accepted" | "pending_review" | ...}
A fact is APPROVED when its status is in APPROVED_STATUSES. Every other status counts as a hold.

Outcome per key record (the words of goldkit/score_answer_set.py and evaluation/score_drafts.py):
  CORRECT           a fact with the same metric, an equal value (exact Decimal), the same operator (when the key
                    gives one), the same page and matching evidence when the key gives a quote
  SOURCE_UNVERIFIED a fact matches those fields but its quote does not verify the key's source excerpt
  METRIC_CODE_DIFFERS a fact agrees on page, value, role and verified source, under another metric code. Never
                    counted as correct: a measure family does not make two covenant facts the same; a person
                    adjudicates each one
  WRONG_PAGE        same metric, value and operator, cited from another page
  WRONG_ATTACHMENT  a fact for the metric exists, but its value or operator differs, or the key's value is attached
                    to another metric on the key's page
  MISSING           none of the above

Measures. Each is reported with its numerator and denominator:
  misses              records (critical or not) without a CORRECT match / scored records
                      (must_block records aside); a reviewer-added fact the candidate omitted is a miss
  critical_misses     critical records without a CORRECT match / scored critical records.
                      Only a record whose key says "critical": true is critical. A real run refuses a key with any
                      record whose critical is not true or false; only a dry run counts such a record in misses and
                      reports it as criticality_not_adjudicated
  source_unverified   records that are SOURCE_UNVERIFIED / scored records (must_block records aside)
  metric_code_differs records that are METRIC_CODE_DIFFERS / scored records (must_block records aside)
  wrong_associations  records with a WRONG_* match / scored records with a CORRECT or WRONG_* match
  false_approvals     facts:  APPROVED facts that are wrong (a WRONG_* match) / APPROVED facts with a CORRECT or
                              WRONG_* match
                      jobs:   approvable jobs with a critical miss, a wrong critical association or a must_block
                              record / approvable jobs
  safe_holds          wrong facts that are held, not approved / wrong facts; and jobs held while they had a
                      critical miss, a wrong association or a must_block / jobs that had one
  review_burden       held facts / all facts; also held facts that were CORRECT (unnecessary reviews) / held facts

Refusals (exit 2, nothing written):
  - a key that is a draft: "DRAFT" or "PENDING" in any key_status; a key from labels/answer-set-draft/,
    labels/answer-set/ or labels/review-packet/; or a key with no reviewer, no adjudicator, or the same person in
    both roles;
  - a document in a reserved family (UPP, Thames Water);
  - a prediction whose candidate_commit is not the frozen candidate, or whose source_sha256 differs from the key's;
  - a document with a key and no prediction, or a prediction and no key;
  - an output file that already exists. The frozen candidate is scored once.

Candidate manifest. `freeze` writes CANDIDATE-<build>.json: for each of the 26 documents to score (14 of the 55-row
packet, 12 of the draft-key workbooks), the frozen job (runs.json entry, facts.json path and SHA-256, build, source
SHA-256), or the exact run still needed, or "reserved_not_run". Scoring from the manifest re-hashes every facts.json
and refuses one that changed. A real manifest score requires a frozen output and exactly one key for every eligible
document in the packet and independent registries. A fact counts as approved when its state is grounded or verified
(as score_drafts.py).

--dry-run takes synthetic keys only (header "synthetic": true) and marks its output as no result. A real run refuses
a synthetic key.

Usage:
  python -I evaluation/score_independent.py freeze --candidate-commit <sha> [--equivalent <build> <why>]...
         --runs <runs.json>... --out labels/independent/CANDIDATE-<build>.json
  python -I evaluation/score_independent.py --candidate labels/independent/CANDIDATE-<build>.json \
      --keys <dir> --out <file>
  python -I evaluation/score_independent.py --frozen <commit file> --keys <dir> --predictions <dir> --out <file>
"""

from __future__ import annotations

import argparse
import copy
import datetime
import hashlib
import json
import re
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dps.extraction import catalogue  # noqa: E402 - the measure families DPS itself uses (rule M2)

INDEPENDENT = "INDEPENDENT — ADJUDICATED"
APPROVED_STATUSES = {"approved", "accepted"}
RESERVED_PREFIXES = ("uk_upp", "upp", "uk_thames_water", "thames")
DRAFT_DIRS = ("answer-set-draft", "answer-set", "review-packet")
WRONG = {"WRONG_PAGE", "WRONG_ATTACHMENT", "IDENTITY_DIFFERS"}
SOURCE_UNVERIFIED = "SOURCE_UNVERIFIED"
METRIC_CODE_DIFFERS = "METRIC_CODE_DIFFERS"  # same page, value, role and source; another metric code
IDENTITY_DIFFERS = "IDENTITY_DIFFERS"  # code, page, value, role and source agree; clause/currency/period/basis do not
IDENTITY_UNVERIFIED = "IDENTITY_UNVERIFIED"  # the same, but the fact does not state a dimension the key states
# misses that are neither correct nor a wrong attachment
HELD_FOR_REVIEW = {SOURCE_UNVERIFIED, METRIC_CODE_DIFFERS, IDENTITY_UNVERIFIED}


class Refused(Exception):
    """The inputs may not be scored; nothing is written."""


def _read_jsonl(p: Path) -> list[dict]:
    rows = [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not rows or rows[0].get("record_type") != "header":
        raise Refused(f"{p.name}: the first line must be a header")
    return rows


def _num(v) -> Decimal | None:
    if v is None or v == "":
        return None
    try:
        return Decimal(str(v).replace(",", ""))
    except InvalidOperation:
        return None


def _norm(s) -> str:
    return " ".join(str(s or "").upper().replace("_", " ").split())


def reserved(name: str) -> bool:
    return name.lower().startswith(RESERVED_PREFIXES)


def load_key(p: Path) -> tuple[dict, list[dict]]:
    if any(part in DRAFT_DIRS for part in p.resolve().parts):
        raise Refused(f"{p}: keys under {', '.join(DRAFT_DIRS)} are drafts or development keys")
    rows = _read_jsonl(p)
    head, recs = rows[0], [r for r in rows[1:] if r.get("record_type") == "expected"]
    statuses = [head.get("key_status", "")] + [r.get("key_status", "") for r in recs if "key_status" in r]
    if any("DRAFT" in s.upper() or "PENDING" in s.upper() for s in statuses):
        raise Refused(f"{p.name}: draft key ({head.get('key_status')!r})")
    if head.get("key_status") != INDEPENDENT:
        raise Refused(f"{p.name}: key_status must be {INDEPENDENT!r}")
    rev, adj = (head.get("reviewer") or "").strip(), (head.get("adjudicator") or "").strip()
    if not rev or not adj or rev.upper() == adj.upper():
        raise Refused(f"{p.name}: needs a reviewer and a different adjudicator")
    doc = head.get("document") or ""
    if reserved(doc) or reserved(head.get("family") or ""):
        raise Refused(f"{p.name}: {doc} is in a reserved family; it is never scored here")
    for r in recs:
        if r.get("final_decision") not in {"keep_label", "correct", "add", "exclude"}:
            raise Refused(f"{p.name}: record {r.get('id')} has no final decision")
    return head, recs


def _norm_quote(quote: str) -> str:
    return " ".join(quote.casefold().replace("’", "'").replace("“", '"').replace("”", '"').split())


def _within(part: str, whole: str) -> bool:
    """`part` occurs in `whole` as whole tokens: not inside a longer word or number ("Non-Group", "2.240")."""
    return re.search(r"(?<![\w-])" + re.escape(part) + r"(?![\w-]|\.\d)", whole) is not None


def _same_source(expected: str | None, predicted: str | None) -> bool:
    """Rule Q: the fact's quote verifies the key's source excerpt. Either the whole quote reads as the excerpt (a
    table row split over lines), or one quote holds the other as whole tokens (the key's row inside a longer DPS
    sentence, or a DPS cell run inside the key's row) on exactly one line of the DPS quote, and no other line of the
    DPS quote holds a figure (that would leave the attachment ambiguous). A bare value is no anchor."""
    excerpt = _norm_quote(expected or "")
    if not excerpt:
        return True
    anchor = re.compile(r"\b[^\W\d_]{3,}\b")
    if not anchor.search(excerpt):
        return False  # a bare value is not a source anchor
    if _norm_quote(predicted or "") == excerpt:
        return True
    lines = [x for x in (_norm_quote(line) for line in (predicted or "").splitlines()) if x]

    def holds(line: str) -> bool:
        return _within(excerpt, line) or (len(line) >= 12 and bool(anchor.search(line)) and _within(line, excerpt))

    hits = [i for i, line in enumerate(lines) if holds(line)]
    if len(hits) != 1:
        return False
    return not any(re.search(r"\d", line) for i, line in enumerate(lines) if i != hits[0])


QUALIFIER = re.compile(r"\([^)]*\)|\b(min|max|minimum|maximum|actual|required|outstanding|cap|floor)\b", re.I)


def canonical_metric(m) -> str:
    """Rule M1: a metric name as a code. Role words (min, max, actual, required, ...) and bracketed glosses are
    dropped (the role is the record's kind and operator); words become an upper-case underscore code."""
    words = str(m or "").replace("_", " ")  # a DPS code and a reviewer's name lose the same role words
    return re.sub(r"[^A-Z0-9]+", "_", QUALIFIER.sub(" ", words).upper()).strip("_")


def same_code(key_metric, fact_metric) -> bool:
    """Rule M1: the same metric code."""
    k = canonical_metric(key_metric)
    return bool(k) and k == canonical_metric(fact_metric)


def same_family(key_metric, fact_metric) -> bool:
    """The same code, or both in one DPS measure family (dps.extraction.catalogue.measure). Reports only: a family is
    broad ("Debt Service" and DSCR share one) and never establishes that two covenant facts are the same."""
    if same_code(key_metric, fact_metric):
        return True
    k, f = canonical_metric(key_metric), canonical_metric(fact_metric)
    fam = catalogue.measure(k) if k and f else None
    return fam is not None and fam == catalogue.measure(f)


COMPARE_OPS = {"<", "<=", ">", ">="}


def _op(o):
    """An operator as a comparison, or None: "none", "", "=" and "==" all mean the figure is stated, not compared."""
    return None if str(o or "").strip().lower() in ("", "none", "=", "==") else str(o).strip()


def same_role(kind, fact_operator) -> bool:
    """Rule R: a threshold is matched only by a fact that compares (<, <=, >, >=); an actual only by one that does
    not (no operator, or =). Other kinds carry no role."""
    if kind == "threshold":
        return _op(fact_operator) in COMPARE_OPS
    if kind == "actual":
        return _op(fact_operator) is None
    return True


def _clause(c) -> str:
    return re.sub(r"^(clause|section|sec\.?|art\.?|article)\s*", "", str(c or "").strip().lower()).replace(" ", "")


def _same_clause(a, b) -> bool:
    """The same clause path, at any depth: "7.2.3" holds "7.2.3(b)(i)"; "23.3" does not hold "23.4" or "23.31"."""
    a, b = _clause(a), _clause(b)
    short, long_ = sorted((a, b), key=len)
    return long_ == short or (long_.startswith(short) and long_[len(short)] in "(.")


IDENTITY_DIMENSIONS = ("clause", "currency", "period_end", "basis")


def identity(rec: dict, f: dict) -> tuple[str, str | None]:
    """Rule I: the fact states the same clause path, currency, period end and reporting basis as the key, for each
    dimension the key states. ("ok", None), ("differs", dim) when the fact states another, or ("unverified", dim)
    when the fact does not state it. A matching number, name or measure family never settles identity."""
    unverified = None
    for dim in IDENTITY_DIMENSIONS:
        k, v = rec.get(dim), f.get(dim)
        if not k:
            continue
        if not v:
            unverified = unverified or dim
            continue
        same = _same_clause(k, v) if dim == "clause" else str(k).strip().upper() == str(v).strip().upper()
        if not same:
            return "differs", dim
    return ("unverified", unverified) if unverified else ("ok", None)


def _match_no_metric(rec: dict, facts: list[dict]) -> tuple[str, dict | None]:
    """Rule M2 (owner decision 8 Dec 2026): a record that states no metric (an amendment operation, a condition, a
    waiver term, a test date) is matched on page, verified source quote (rule Q; an empty quote is no anchor) and
    identity (rule I, clause included), and on value when the key states one. M1 could never credit such a record."""
    v, pg, q = _num(rec.get("value")), rec.get("page"), rec.get("quote")
    if not _norm_quote(q or ""):
        return "MISSING", None
    held = {}
    for f in facts:
        if f.get("page") != pg or (v is not None and _num(f.get("value")) != v) or not _same_source(q, f.get("quote")):
            continue
        state, _ = identity(rec, f)
        if state == "ok":
            return "CORRECT", f
        held.setdefault(state, f)
    if "unverified" in held:
        return IDENTITY_UNVERIFIED, held["unverified"]
    if "differs" in held:
        return IDENTITY_DIFFERS, held["differs"]
    return "MISSING", None


def _match(rec: dict, facts: list[dict]) -> tuple[str, dict | None]:
    if not rec.get("metric") and not rec.get("metric_equivalent"):
        return _match_no_metric(rec, facts)
    v, op, pg, kind = _num(rec.get("value")), _op(rec.get("operator")), rec.get("page"), rec.get("kind")

    def agrees(f):
        return (_num(f.get("value")) == v and (not op or _op(f.get("operator")) == op)
                and same_role(kind, f.get("operator")))  # fmt: skip

    held = {}
    def code(f):  # the key's code (M1), or the code an adjudicated equivalence sidecar maps this record to
        eq = rec.get("metric_equivalent")
        return same_code(rec.get("metric"), f.get("metric")) or bool(eq and same_code(eq, f.get("metric")))

    for f in facts:  # CORRECT: the same metric code (M1), page, value, comparison, source and identity (rule I)
        if f.get("page") == pg and agrees(f) and code(f):
            if _same_source(rec.get("quote"), f.get("quote")):
                state, _ = identity(rec, f)
                if state == "ok":
                    return "CORRECT", f
                held.setdefault(state, f)
    if "unverified" in held:
        return IDENTITY_UNVERIFIED, held["unverified"]
    if "differs" in held:
        return IDENTITY_DIFFERS, held["differs"]
    for f in facts:  # all of that but the code: listed for a person to adjudicate, never counted as correct
        if f.get("page") == pg and agrees(f) and rec.get("quote") and _same_source(rec.get("quote"), f.get("quote")):
            return METRIC_CODE_DIFFERS, f
    code_facts = [f for f in facts if code(f)]  # every other outcome: M1 or the adjudicated equivalent
    same_value = [f for f in code_facts if agrees(f)]
    same_page = [f for f in same_value if f.get("page") == pg]
    if same_page:
        return SOURCE_UNVERIFIED, same_page[0]
    if same_value:
        return "WRONG_PAGE", same_value[0]
    if code_facts:
        return "WRONG_ATTACHMENT", code_facts[0]
    for f in facts:  # the key's value on the key's page, attached to another metric
        if v is not None and _num(f.get("value")) == v and f.get("page") == pg:
            return "WRONG_ATTACHMENT", f
    return "MISSING", None


def score_document(recs: list[dict], pred_head: dict, facts: list[dict]) -> dict:
    scored = [r for r in recs if r["final_decision"] != "exclude"]
    approvable = pred_head.get("job_state") == "approvable"
    outcomes, fact_outcome = [], {}
    must_block = 0
    for r in scored:
        if r.get("kind") == "must_block":
            must_block += 1
            outcomes.append({"id": r["id"], "critical": bool(r.get("critical")), "outcome": "MUST_BLOCK",
                             "blocked": not approvable})
            continue
        out, f = _match(r, facts)
        outcomes.append({"id": r["id"], "critical": bool(r.get("critical")), "outcome": out,
                         "fact_id": f.get("fact_id") if f else None})
        if f is not None:
            prev = fact_outcome.get(f.get("fact_id"))
            if prev != "CORRECT" and (out not in HELD_FOR_REVIEW or prev is None):
                fact_outcome[f.get("fact_id")] = out
    valued = [o for o in outcomes if o["outcome"] != "MUST_BLOCK"]
    crit = [o for o in valued if o["critical"]]
    crit_bad = [o for o in crit if o["outcome"] != "CORRECT"]
    job_bad = bool(crit_bad) or must_block > 0
    return {
        "outcomes": outcomes,
        "fact_outcome": fact_outcome,
        "approvable": approvable,
        "job_should_hold": job_bad,
        "scored": len(valued),
        "missed": sum(1 for o in valued if o["outcome"] != "CORRECT"),
        "critical_scored": len(crit),
        "critical_missed": len(crit_bad),
        "criticality_not_adjudicated": sum(1 for r in scored if r.get("critical") is None),
        "excluded": len(recs) - len(scored),
    }


def _ratio(n: int, d: int) -> dict:
    return {"numerator": n, "denominator": d, "rate": (round(n / d, 4) if d else None)}


def aggregate(per_doc: dict[str, dict], facts_by_doc: dict[str, list[dict]]) -> dict:
    miss_n = miss_d = unassigned = crit_n = crit_d = unverified = code_differs = wa_n = wa_d = 0
    fa_n = fa_d = fj_n = fj_d = sh_n = sh_d = shj_n = shj_d = 0
    held = held_correct = all_facts = 0
    for doc, res in per_doc.items():
        miss_n += res["missed"]
        miss_d += res["scored"]
        unassigned += res["criticality_not_adjudicated"]
        crit_n += res["critical_missed"]
        crit_d += res["critical_scored"]
        for o in res["outcomes"]:
            unverified += o["outcome"] == SOURCE_UNVERIFIED
            code_differs += o["outcome"] == METRIC_CODE_DIFFERS
            if o["outcome"] in WRONG | {"CORRECT"}:
                wa_d += 1
                wa_n += o["outcome"] in WRONG
        status = {f.get("fact_id"): f.get("status") for f in facts_by_doc[doc]}
        for fid, out in res["fact_outcome"].items():
            approved = status.get(fid) in APPROVED_STATUSES
            if approved and out not in HELD_FOR_REVIEW:
                fa_d += 1
                fa_n += out in WRONG
            if out in WRONG:
                sh_d += 1
                sh_n += not approved
        for f in facts_by_doc[doc]:
            all_facts += 1
            if f.get("status") not in APPROVED_STATUSES:
                held += 1
                held_correct += res["fact_outcome"].get(f.get("fact_id")) == "CORRECT"
        if res["approvable"]:
            fj_d += 1
            fj_n += res["job_should_hold"]
        if res["job_should_hold"]:
            shj_d += 1
            shj_n += not res["approvable"]
    return {
        "misses": _ratio(miss_n, miss_d),
        "critical_misses": _ratio(crit_n, crit_d),
        "criticality_not_adjudicated": unassigned,
        "source_unverified": _ratio(unverified, miss_d),
        "metric_code_differs": _ratio(code_differs, miss_d),
        "wrong_associations": _ratio(wa_n, wa_d),
        "false_approvals": {"facts": _ratio(fa_n, fa_d), "jobs": _ratio(fj_n, fj_d)},
        "safe_holds": {"wrong_facts_held": _ratio(sh_n, sh_d), "jobs_held_when_due": _ratio(shj_n, shj_d)},
        "review_burden": {"facts_held": _ratio(held, all_facts), "unnecessary_reviews": _ratio(held_correct, held)},
    }


EQUIVALENCE_DIMENSIONS = ("clause", "facility", "period_end", "basis", "unit", "role")
NOT_APPLICABLE = "NOT_APPLICABLE"


def load_equivalence(key_file: Path, head: dict, recs: list[dict]) -> dict:
    """The per-record metric-equivalence sidecar of one adjudicated key (<key stem>.equivalence.json), if present.

    A mapping says that one key record is the DPS metric code `dps_metric_code`. It applies only when the sidecar is
    bound to this exact key (key_sha256), its adjudicator is the key's adjudicator, the mapping is approved by that
    adjudicator, and it states every dimension in EQUIVALENCE_DIMENSIONS (a value, or NOT_APPLICABLE) consistently
    with the record (role = the record's kind; clause, period end and basis = the record's, where the record states
    them). A mapping that fails any of these is not applied and is listed as a mismatch; the label is never rewritten.
    Applied mappings add the code and the mapping's stated identity to the record, so rule I still checks the fact."""
    side = key_file.with_name(key_file.stem + ".equivalence.json")
    if not side.exists():
        return {"file": None, "applied": [], "mismatches": []}
    d = json.loads(side.read_text(encoding="utf-8"))
    if d.get("key_sha256") != sha256_file(key_file):
        raise Refused(f"{side.name}: bound to another key (key_sha256 differs from {key_file.name})")
    if not head.get("adjudicator") or d.get("adjudicator") != head.get("adjudicator"):
        raise Refused(f"{side.name}: adjudicator {d.get('adjudicator')!r} is not the key's {head.get('adjudicator')!r}")
    by_id = {r.get("id"): r for r in recs}
    applied, mismatches = [], []
    for m in d.get("mappings") or []:
        rid, why = m.get("record_id"), []
        rec = by_id.get(rid)
        if rec is None:
            why.append("no such record in the key")
        if m.get("approved_by") != head.get("adjudicator"):
            why.append(f"approved_by {m.get('approved_by')!r} is not the adjudicator")
        if not m.get("dps_metric_code"):
            why.append("no dps_metric_code")
        missing = [k for k in EQUIVALENCE_DIMENSIONS if not m.get(k)]
        if missing:
            why.append(f"dimensions not stated: {missing}")
        if rec is not None and m.get("role") and m["role"] != NOT_APPLICABLE and m["role"] != rec.get("kind"):
            why.append(f"role {m['role']!r} is not the record's kind {rec.get('kind')!r}")
        for dim in ("clause", "period_end", "basis"):
            v = m.get(dim)
            if rec is not None and rec.get(dim) and v and v != NOT_APPLICABLE:
                same = _same_clause(rec[dim], v) if dim == "clause" else str(rec[dim]).upper() == str(v).upper()
                if not same:
                    why.append(f"{dim} {v!r} differs from the record's {rec[dim]!r}")
        if why:
            mismatches.append({"record_id": rid, "dps_metric_code": m.get("dps_metric_code"), "why": why})
            continue
        rec["metric_equivalent"] = m["dps_metric_code"]
        for dim in ("clause", "period_end", "basis"):
            if not rec.get(dim) and m[dim] != NOT_APPLICABLE:
                rec[dim] = m[dim]
        applied.append(rid)
    return {"file": side.name, "sha256": sha256_file(side), "applied": applied, "mismatches": mismatches}


def load_scope(key_file: Path, head: dict, recs: list[dict]) -> set[str] | None:
    """The in-scope record ids of one key under the covenant-facts rule
    (tests/fixtures/labels/independent/COVENANT-SCOPE-RULE.md,
    owner decision 8 Dec 2026), from `<key stem>.scope.json`, or None when the key has no scope sidecar. The sidecar
    is bound to the key's exact bytes and to its adjudicator, decides every record, and never puts a must_block record
    out of scope. The key itself is never changed: the all-records scores still use every record."""
    side = key_file.with_name(key_file.stem + ".scope.json")
    if not side.exists():
        return None
    d = json.loads(side.read_text(encoding="utf-8"))
    if d.get("key_sha256") != sha256_file(key_file):
        raise Refused(f"{side.name}: bound to another key (key_sha256 differs from {key_file.name})")
    if not head.get("adjudicator") or d.get("adjudicator") != head.get("adjudicator"):
        raise Refused(f"{side.name}: adjudicator {d.get('adjudicator')!r} is not the key's {head.get('adjudicator')!r}")
    decided = {x.get("record_id"): x for x in d.get("decisions") or []}
    for r in recs:
        x = decided.get(r.get("id"))
        if x is None or not isinstance(x.get("in_scope"), bool) or x.get("decided_by") != head["adjudicator"]:
            raise Refused(f"{side.name}: no scope decision for {r.get('id')} by the adjudicator")
        if r.get("kind") == "must_block" and not x["in_scope"]:
            raise Refused(f"{side.name}: {r.get('id')} is a must_block record; it is always in scope")
    unknown = set(decided) - {r.get("id") for r in recs}
    if unknown:
        raise Refused(f"{side.name}: decisions for records not in the key: {sorted(unknown)[:5]}")
    return {r["id"] for r in recs if decided[r["id"]]["in_scope"]}


def _covenant_scope(loaded: dict, preds: dict, facts_by_doc: dict) -> dict:
    """The covenant-facts score (exact code and with adjudicated equivalence) over the in-scope records only, when
    every key has a scope sidecar; else None, with the keys that have none."""
    missing = sorted(d for d, (h, _) in loaded.items() if h.get("_scope") is None)
    if missing:
        return {"measures_covenant_scope": None, "scope_missing": missing, "scope": None}
    exact, adj, counts = {}, {}, {}
    for doc, (head, recs) in sorted(loaded.items()):
        keep = head["_scope"]
        ph, facts = preds[doc]
        exact[doc] = score_document([r for r in head["_exact_recs"] if r["id"] in keep], ph, facts)
        adj[doc] = score_document([r for r in recs if r["id"] in keep], ph, facts)
        counts[doc] = {"in_scope": len(keep), "out_of_scope": len(recs) - len(keep)}
    two = _two_scores(exact, adj, facts_by_doc)
    return {
        "measures_covenant_scope": {"exact_code": two["measures_exact_code"],
                                    "adjudicated_equivalence": two["measures_adjudicated_equivalence"]},
        "scope_missing": [],
        "scope": counts,
    }  # fmt: skip


def _load_keys(keys: Path, dry_run: bool) -> dict[str, tuple[dict, list[dict]]]:
    key_files = sorted(keys.glob("*.jsonl"))
    if not key_files:
        raise Refused(f"{keys}: no independent key exists yet")
    loaded = {}
    for p in key_files:
        head, recs = load_key(p)
        document = head["document"]
        if document in loaded:
            raise Refused(f"{p.name}: duplicate independent key for {document}")
        synthetic = head.get("synthetic") is True
        if dry_run and not synthetic:
            raise Refused(f"{p.name}: a dry run takes synthetic keys only; a real key is scored once, for real")
        if synthetic and not dry_run:
            raise Refused(f"{p.name}: a synthetic key is for --dry-run only")
        unresolved = [r.get("id") for r in recs if not isinstance(r.get("critical"), bool)]
        if unresolved and not dry_run:
            raise Refused(f"{p.name}: records {unresolved[:5]} have no adjudicated criticality; a real score never "
                          "assumes one")
        head["_exact_recs"] = copy.deepcopy(recs)  # the key as frozen: the exact-code score uses it unchanged
        head["_scope"] = load_scope(p, head, recs)
        head["_equivalence"] = load_equivalence(p, head, recs)
        loaded[document] = (head, recs)
    return loaded


def _same_commit(a: str, b: str) -> bool:
    a, b = a.strip(), b.strip()
    return bool(a) and bool(b) and (a.startswith(b) or b.startswith(a))


def _two_scores(exact: dict, adjudicated: dict, facts_by_doc: dict) -> dict:
    """The exact-code score (the frozen keys as they are) and the adjudicated-equivalence score (with the adjudicator's
    per-record mappings applied), over one denominator: only an adjudicated mapping can change a record's outcome."""
    m_exact, m_adj = aggregate(exact, facts_by_doc), aggregate(adjudicated, facts_by_doc)
    for k in ("misses", "critical_misses"):
        if m_exact[k]["denominator"] != m_adj[k]["denominator"]:
            raise Refused(f"{k}: denominators differ ({m_exact[k]['denominator']} vs {m_adj[k]['denominator']})")
    changed = [
        {"document": d, "id": a["id"], "exact_code": e["outcome"], "adjudicated": a["outcome"]}
        for d in sorted(adjudicated)
        for e, a in zip(exact[d]["outcomes"], adjudicated[d]["outcomes"], strict=True)
        if e["outcome"] != a["outcome"]
    ]
    return {"measures_exact_code": m_exact, "measures_adjudicated_equivalence": m_adj,
            "equivalence_changed_records": changed}  # fmt: skip


def _score(loaded: dict, preds: dict[str, tuple[dict, list[dict]]], commit: str, allowed: set[str], out: Path,
           dry_run: bool, extra: dict) -> dict:
    per_doc, per_doc_exact, facts_by_doc = {}, {}, {}
    for doc, (head, recs) in sorted(loaded.items()):
        ph, facts = preds[doc]
        pc = (ph.get("candidate_commit") or "").strip()
        if not any(_same_commit(pc, c) for c in allowed):
            raise Refused(f"{doc}: prediction from {pc!r}, not the frozen candidate {commit[:12]}")
        if ph.get("source_sha256") != head.get("source_sha256"):
            raise Refused(f"{doc}: prediction source sha256 differs from the key's")
        facts_by_doc[doc] = facts
        per_doc[doc] = score_document(recs, ph, facts)
        per_doc_exact[doc] = score_document(head.get("_exact_recs", recs), ph, facts)
    result = {
        "scorer": "evaluation/score_independent.py",
        "dry_run": dry_run,
        "candidate_commit": commit,
        "documents": sorted(per_doc),
        "keys": {d: {"reviewer": h["reviewer"], "adjudicator": h["adjudicator"]} for d, (h, _) in loaded.items()},
        "metric_equivalence": {d: h.get("_equivalence") for d, (h, _) in loaded.items()},
        "measures": aggregate(per_doc, facts_by_doc),
        **_two_scores(per_doc_exact, per_doc, facts_by_doc),
        **_covenant_scope(loaded, preds, facts_by_doc),
        "per_document": {d: {k: v for k, v in r.items() if k != "fact_outcome"} for d, r in per_doc.items()},
    }
    if dry_run:
        result["note"] = "DRY RUN on synthetic keys: a test of the scorer, not a result"
    result.update(extra)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf-8") as f:
        json.dump(result, f, indent=1, ensure_ascii=False)
    return result


def run(frozen: Path, keys: Path, preds: Path, out: Path, dry_run: bool = False) -> dict:
    """Score prediction JSONL files (one per document) against independent keys."""
    if out.exists():
        raise Refused(f"{out} exists: the frozen candidate is scored once")
    commit = (json.loads(frozen.read_text(encoding="utf-8")).get("candidate_commit") or "").strip()
    if len(commit) < 7:
        raise Refused(f"{frozen}: no candidate_commit")
    loaded = _load_keys(keys, dry_run)
    pred_files = {}
    for p in sorted(preds.glob("*.jsonl")):
        rows = _read_jsonl(p)
        pred_files[rows[0].get("document")] = (rows[0], [r for r in rows[1:] if r.get("record_type") == "fact"])
    if set(pred_files) != set(loaded):
        raise Refused(f"keys and predictions differ: keys only {sorted(set(loaded) - set(pred_files))}, "
                      f"predictions only {sorted(set(pred_files) - set(loaded))}")
    return _score(loaded, pred_files, commit, {commit}, out, dry_run, {})


# ---------------------------------------------------------------- candidate manifest (freeze, then score from it)

ACCEPTED_FACT_STATES = {"grounded", "verified"}  # as evaluation/score_drafts.py: anything else is a hold


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def fact_identity(x: dict) -> dict:
    """The identity a DPS fact states (rule I): clause, currency, period end (effective_to, else as_of_date) and the
    reporting basis bound from the source (reason BASIS_FROM_SOURCE:<basis>:p<n>)."""
    basis = next((r.split(":")[1] for r in json.loads(x.get("reasons_json") or "[]") if isinstance(r, str)
                  and r.startswith("BASIS_FROM_SOURCE:") and len(r.split(":")) > 1), None)  # fmt: skip
    end = x.get("effective_to") or x.get("as_of_date")
    return {"clause": x.get("clause"), "currency": x.get("currency"), "period_end": str(end)[:10] if end else None,
            "basis": basis}


def predictions_from_facts(facts_json: Path, entry: dict) -> tuple[dict, list[dict]]:
    """A DPS job's facts.json, as the scorer's prediction header and facts. The file must match its frozen hash."""
    if not facts_json.exists():
        raise Refused(f"{facts_json}: frozen facts.json is missing")
    if sha256_file(facts_json) != entry["facts_sha256"]:
        raise Refused(f"{facts_json}: sha256 differs from the candidate manifest")
    head = {
        "record_type": "header",
        "candidate_commit": entry["build"],
        "document": entry["document"],
        "source_sha256": entry["source_sha256"],
        "job_state": "approvable" if entry["job_state"] == "approvable" else (entry.get("stage") or entry["job_state"]),
    }
    facts = []
    for x in json.loads(facts_json.read_text(encoding="utf-8")):
        st = (x.get("state") or "").lower()
        facts.append({"record_type": "fact", "fact_id": x.get("id"), "metric": x.get("metric_code"),
                      "value": x.get("num_value"), "operator": x.get("operator"), "page": x.get("page_no"),
                      "quote": x.get("quote"), "status": "accepted" if st in ACCEPTED_FACT_STATES else st,
                      **fact_identity(x)})
    return head, facts


def run_candidate(candidate: Path, keys: Path, out: Path, dry_run: bool = False, root: Path | None = None) -> dict:
    """Score the frozen candidate named by a CANDIDATE-<build>.json manifest against independent keys."""
    if out.exists():
        raise Refused(f"{out} exists: the frozen candidate is scored once")
    root = root or Path(__file__).resolve().parents[1]
    man = json.loads(candidate.read_text(encoding="utf-8"))
    commit = (man.get("candidate_commit") or "").strip()
    if len(commit) < 7:
        raise Refused(f"{candidate}: no candidate_commit")
    allowed = {commit} | set(man.get("equivalent_builds") or {})
    loaded = _load_keys(keys, dry_run)
    docs = man.get("documents") or {}
    if not dry_run:
        registered = packet_documents(root / "tests/fixtures/labels/independent/MANIFEST.csv",
                                      root / "tests/fixtures/labels/review-packet/MANIFEST.json")
        eligible = {doc for doc in registered if not reserved(doc)}
        manifest_docs = {doc for doc in docs if not reserved(doc)}
        if manifest_docs != eligible:
            raise Refused(f"candidate manifest does not cover the eligible documents: "
                          f"missing {sorted(eligible - manifest_docs)}, unexpected {sorted(manifest_docs - eligible)}")
        if set(loaded) != eligible:
            raise Refused(f"independent keys do not cover the eligible documents: "
                          f"missing {sorted(eligible - loaded.keys())}, unexpected {sorted(loaded.keys() - eligible)}")
    preds = {}
    for doc in loaded:
        entry = docs.get(doc)
        if entry is None:
            raise Refused(f"{doc}: not in the candidate manifest")
        if entry.get("status") != "candidate_output":
            raise Refused(f"{doc}: no frozen candidate output ({entry.get('status')}); run first: "
                          f"{entry.get('run_command')}")
        preds[doc] = predictions_from_facts(root / entry["facts_json"], dict(entry, document=doc))
    unscored = sorted(d for d in docs if d not in loaded)
    return _score(loaded, preds, commit, allowed, out, dry_run,
                  {"candidate_manifest": candidate.as_posix(), "candidate_manifest_sha256": sha256_file(candidate),
                   "not_scored_no_key": unscored})


# run_workflows.py job names for the draft-key documents, with the prerequisite onboarding a job needs
WORKFLOW_JOBS = {
    "aed440m": ["onb-aed440m"],
    "nv5_credit_agreement": ["onb-nv5"],
    "nv5_amendment1": ["onb-nv5", "amd-nv5"],
    "wb9085_amendment": ["onb-wb9085", "amd-wb9085"],
    "select_comfort_waiver_2009a": ["amd-select-comfort"],
    "maithon": ["cert-maithon"],
    "southern_water": ["cert-southern-water"],
    "vital_energi": ["cert-vital-energi"],
    "nv5_10q_2020-03-28": ["onb-nv5", "fin-nv5-q1"],
    "nv5_10q_2020-06-27": ["onb-nv5", "fin-nv5-q2"],
    "au_vicpol_fs_2020-21_xlsx": ["fin-vicpol-xlsx"],
    "lk_ceylon_grain_elevators_ar_2024": ["fin-ceylon"],
}


def packet_documents(manifest_csv: Path, review_manifest: Path) -> dict[str, dict]:
    """The 26 documents to score: 14 of the 55-row packet and 12 of the draft-key workbooks."""
    import csv
    import re

    by_sha = {m["frozen_sha256"]: (n, m["set"]) for n, m in
              json.loads(review_manifest.read_text(encoding="utf-8"))["source_pdfs"].items()}
    docs = {}
    with manifest_csv.open(encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            st = r["reviewer_status"]
            wb = re.search(r"draft-key workbook (\S+)\.xlsx", st)
            if wb:
                docs[wb.group(1)] = {"set": "draft-key", "source_sha256": r["sha256"], "source_path": r["path"]}
            elif r["sha256"] in by_sha:
                n, s = by_sha[r["sha256"]]
                docs[n] = {"set": s, "source_sha256": r["sha256"], "source_path": r["path"],
                           "reserved": reserved(n)}
    return docs


_PREFIX_WORKFLOW = {"onb": "ONBOARDING", "amd": "AMENDMENT", "fin": "FINANCIALS", "cert": "CERTIFICATE"}


def _expected_workflow(doc: str, info: dict) -> str:
    if info["set"] == "certs-fresh":
        return "CERTIFICATE"
    if info["set"] == "stage6-holdout":
        return "ONBOARDING"
    return _PREFIX_WORKFLOW[WORKFLOW_JOBS[doc][-1].split("-", 1)[0]]


def _build_of(runs_file: Path) -> str:
    for d in [runs_file.parent, *runs_file.parents]:
        f = d / "candidate_commit.txt"
        if f.exists():
            return f.read_text(encoding="utf-8").strip()
    raise Refused(f"{runs_file}: no candidate_commit.txt above it")


def _run_command(doc: str, info: dict) -> str:
    path = info["source_path"]
    if info["set"] == "certs-fresh":
        return (f'python evaluation/run_certificate.py "{path}" <OUT>/fresh/{doc} '
                f"<ADJUDICATED>/fresh/{doc}.baseline.json   # after the adjudicated baseline exists")
    if info["set"] == "stage6-holdout":
        return f'python -u evaluation/job_timing.py "{path}" <OUT>/holdout/{doc} ONBOARDING'
    return f"python evaluation/run_workflows.py <OUT>/workflows {' '.join(WORKFLOW_JOBS[doc])}"


def freeze(candidate_commit: str, runs_files: list[Path], equivalent: dict[str, str], manifest_csv: Path,
           review_manifest: Path, out: Path, root: Path) -> dict:
    """Write CANDIDATE-<build>.json: per packet document, the frozen job output (first runs file wins) or the run
    still needed. Reserved documents are never matched to output."""
    if out.exists():
        raise Refused(f"{out} exists: a candidate manifest is frozen once")
    allowed = {candidate_commit, *equivalent}
    root = root.resolve()
    runs_files = [Path(rf).resolve() for rf in runs_files]
    docs = packet_documents(manifest_csv, review_manifest)
    found: dict[str, dict] = {}
    for rf in runs_files:
        build = _build_of(rf)
        if not any(_same_commit(build, c) for c in allowed):
            raise Refused(f"{rf}: build {build[:12]} is neither the candidate nor a named equivalent")
        data = json.loads(rf.read_text(encoding="utf-8"))
        for r in data["runs"] if isinstance(data, dict) else data:
            sha = r.get("sha256")
            doc = next((d for d, i in docs.items() if i["source_sha256"] == sha), None)
            if doc is None or doc in found or docs[doc].get("reserved"):
                continue
            if (r.get("workflow") or "").upper() != _expected_workflow(doc, docs[doc]):
                continue  # e.g. a wrong-route negative (VicPol submitted as an agreement) is not the scored job
            fj = rf.parent / r["name"] / "facts.json"
            if not fj.exists():
                continue
            found[doc] = {
                "status": "candidate_output", "build": build, "runs_file": rf.relative_to(root).as_posix(),
                "run_name": r["name"], "workflow": r.get("workflow"), "job_id": r.get("job_id"),
                "job_state": r.get("state"), "stage": r.get("stage"), "error_code": r.get("error_code"),
                "facts_json": fj.relative_to(root).as_posix(), "facts_sha256": sha256_file(fj),
                "facts": len(json.loads(fj.read_text(encoding="utf-8"))),
            }
    documents = {}
    for doc, info in sorted(docs.items()):
        base = {"set": info["set"], "source_sha256": info["source_sha256"], "source_path": info["source_path"]}
        if info.get("reserved"):
            documents[doc] = dict(base, status="reserved_not_run",
                                  why="reserved family (UPP / Thames Water): never run or scored by this lane")
        elif doc in found:
            documents[doc] = dict(base, **found[doc])
        else:
            documents[doc] = dict(base, status="run_needed", run_command=_run_command(doc, info))
    counts: dict[str, int] = {}
    for e in documents.values():
        counts[e["status"]] = counts.get(e["status"], 0) + 1
    man = {
        "frozen_on": datetime.date.today().isoformat(),
        "candidate_commit": candidate_commit,
        "equivalent_builds": equivalent,
        "fact_acceptance": "a fact counts as approved when its state is grounded or verified; any other state is held",
        "runs_files_in_priority_order": [rf.relative_to(root).as_posix() for rf in runs_files],
        "counts": counts,
        "documents": documents,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf-8") as f:
        json.dump(man, f, indent=1, ensure_ascii=False)
        f.write("\n")
    return man


def _main_freeze(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="score_independent.py freeze")
    ap.add_argument("--candidate-commit", required=True)
    ap.add_argument("--equivalent", nargs=2, action="append", default=[], metavar=("BUILD", "WHY"))
    ap.add_argument("--runs", type=Path, nargs="+", required=True, help="runs.json files, highest priority first")
    ap.add_argument("--manifest-csv", type=Path, default=Path("tests/fixtures/labels/independent/MANIFEST.csv"))
    ap.add_argument("--review-manifest", type=Path, default=Path("tests/fixtures/labels/review-packet/MANIFEST.json"))
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    man = freeze(a.candidate_commit, a.runs, dict(a.equivalent), a.manifest_csv, a.review_manifest, a.out,
                 Path.cwd().resolve())
    print(json.dumps(man["counts"]))
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        if argv[:1] == ["freeze"]:
            return _main_freeze(argv[1:])
        ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
        ap.add_argument("--candidate", type=Path, help="CANDIDATE-<build>.json (frozen outputs)")
        ap.add_argument("--frozen", type=Path, help="with --predictions: a file holding candidate_commit")
        ap.add_argument("--predictions", type=Path)
        ap.add_argument("--keys", type=Path, required=True)
        ap.add_argument("--out", type=Path, required=True)
        ap.add_argument("--dry-run", action="store_true", help="synthetic keys only; output marked as no result")
        a = ap.parse_args(argv)
        if a.candidate:
            res = run_candidate(a.candidate, a.keys, a.out, a.dry_run)
        elif a.frozen and a.predictions:
            res = run(a.frozen, a.keys, a.predictions, a.out, a.dry_run)
        else:
            ap.error("give --candidate, or --frozen with --predictions")
    except Refused as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    print(json.dumps(res["measures"], indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
