"""OKF v0.3 deal graph (DPS V3 spec 11.3, V2 spec 12; Wave 2, `DPS_ENABLE_OKF_EXPORT`, default false): DPS's read-only
view of what it extracted for one counterparty, across every document of that cp_id. Never written to CTS: DPS only
extracts and CTS (maker-checker) owns approval, so this graph is what DPS read, not what CTS approved.

Race-free: each recompute holds a per-cp_id lock (the okf_deal_graph row, FOR UPDATE on PostgreSQL; BEGIN IMMEDIATE on
SQLite) and rebuilds the whole graph from the committed facts. A recompute never patches the previous graph, so five
documents of one cp_id finishing at once in a bulk blast cannot lose each other's edges, and the result does not depend
on which job finished first.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re

from rapidfuzz import fuzz
from sqlalchemy import select, update

from dps.cts.payload import _direction, _section
from dps.service.repo import cov_dps_evidence, cov_dps_fact, cov_dps_job, okf_deal_graph, utcnow

log = logging.getLogger(__name__)

OKF_VERSION = "0.3"
COMMITTED = ("DELIVERING", "COMPLETED")  # results committed in full; ERROR, CANCELLED and unfinished runs never count
_PLACEHOLDER_SHA = "0" * 64  # the row inserted only so there is something to lock (see recompute)
# an amendment change's operation (payload._change_detail "op") -> the edge's delta type
DELTA = {"THRESHOLD": "MODIFIED_THRESHOLD", "AMEND_RESTATE": "RESTATED", "REPLACE_WORDS": "MODIFIED_WORDS",
         "INSERT": "ADDED", "WAIVE": "WAIVED", "DELETE": "DELETED"}  # fmt: skip


def enabled() -> bool:
    return os.environ.get("DPS_ENABLE_OKF_EXPORT", "false").strip().lower() in ("1", "true", "yes", "on")


def canonical(graph: dict) -> str:
    return json.dumps(graph, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _effective(evs: list[dict]) -> str | None:
    """The document's effective date as printed: the earliest effective date its amendment changes carry (they take it
    from the amendment's own effective date). A credit agreement's covenants carry no agreement date: None."""
    dates = [str(c["effectiveDate"])[:10] for e in evs for c in e.get("changes") or [] if c.get("effectiveDate")]
    return min(dates) if dates else None


def _is_amendment(job: dict, evs: list[dict]) -> bool:
    return any(e.get("docType") == "AMENDMENT" or e.get("changes") for e in evs) or job.get("doc_type") == "AMENDMENT"


def _order(doc: dict) -> tuple:
    """Chronology: base documents before amendments (an amendment cannot precede what it amends, and a credit
    agreement rarely prints a date DPS reads, so NULLS LAST alone would put it after its amendments), then effective
    date NULLS LAST, then the job's created_at, then dps_job_id: a total order, the same in any completion order."""
    return (doc["amendment"], doc["effective_date"] is None, doc["effective_date"] or "", doc["created_at"],
            doc["dps_job_id"])  # fmt: skip


def _bound(e: dict) -> str:
    """'min' or 'max' of a financial covenant (payload groups a minimum and a maximum of one metric apart)."""
    ops = {_direction(r.get("operator")) for r in e.get("thresholdSchedule") or []}
    return ",".join(sorted(ops))


def _node(e: dict, fact: dict, dps_job_id: str) -> dict:
    item = fact.get("cts_item_json") or {}
    res = e.get("resolver") or {}
    spans = e.get("evidence") or []
    return {
        "dps_key": e["dpsKey"],
        "kind": "FINANCIAL" if e.get("category") == "financial" else "NON_FINANCIAL",
        "title": e.get("term"),
        "metric": e.get("metric"),
        "section": next((s.get("section") for s in spans if s.get("section")), None),
        "condition_expression": e.get("conditionExpression"),
        "condition_type": e.get("conditionType"),
        "threshold_schedule": [
            {k: r.get(k) for k in ("from", "to", "operator", "value", "currency")}
            for r in e.get("thresholdSchedule") or []
        ],  # fmt: skip
        "frequency": item.get("frequency"),
        "status": e.get("status") or "ACTIVE",
        "formula_ast": res.get("formula_ast"),
        "needs_check": bool(fact.get("needs_check")),
        "evidence_id": e.get("evidenceId") or fact.get("evidence_id"),
        "dps_job_id": dps_job_id,
        "supersedes_dps_key": None,
    }


_ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10}


def _norm_section(raw: str | None) -> str:
    """Hierarchical section signature: distinguishes 'Schedule 2, Section I.A.2' from bare '2'."""
    if not raw:
        return ""
    s = " ".join(str(raw).lower().split())
    if not any(k in s for k in ("schedule", "part", "annex", "exhibit", "appendix", "article")):
        return _section(raw)
    toks = re.findall(
        r"schedule|part|annex|exhibit|appendix|section|article|paragraph|\b[ivx]+\b|[a-z]|\d+(?:\.\d+)*", s
    )
    out = []
    for t in toks:
        if t in ("section", "article", "paragraph"):
            continue
        out.append(str(_ROMAN[t]) if t in _ROMAN else t)
    return ".".join(out) if out else _section(raw)


def _target(node: dict, change: dict, active: dict) -> str | None:
    """The active covenant an amendment change acts on, or None when no confident match exists.

    Matches dpsKey -> exact (metric+section+bound) -> cross-section (metric+bound) -> hierarchical/exact
    section -> conservative hybrid semantic + section/metric affinity matching.
    """
    from dps.values import metrics

    if node["dps_key"] in active:
        return node["dps_key"]
    raw_sec = change.get("section") or node["section"]
    section = _section(change.get("section")) if change.get("section") else node["section"]
    hier = _norm_section(raw_sec)
    node_canon = metrics.canonical(node["metric"]) if node.get("metric") else None
    if node["kind"] == "FINANCIAL" and node["metric"]:
        hits = [
            k
            for k, a in active.items()
            if a["kind"] == "FINANCIAL"
            and (
                a["metric"] == node["metric"] or (node_canon and metrics.canonical(a.get("metric") or "") == node_canon)
            )
            and a["section"] == section
            and a["_bound"] == node["_bound"]
        ]
        # Cross-section fallback when section was omitted or renumbered in the amendment
        if not hits:
            hits = [
                k
                for k, a in active.items()
                if a["kind"] == "FINANCIAL"
                and (
                    a["metric"] == node["metric"]
                    or (node_canon and metrics.canonical(a.get("metric") or "") == node_canon)
                )
                and a["_bound"] == node["_bound"]
            ]
        # Section match across FINANCIAL even when bound direction was omitted/normalized differently
        if not hits and (hier or section):
            hits = [
                k
                for k, a in active.items()
                if a["kind"] == "FINANCIAL"
                and (
                    (hier and _norm_section(a.get("clause") or a["section"]) == hier)
                    or (section and a["section"] == section)
                )
            ]
    elif hier or section:
        hits = [
            k
            for k, a in active.items()
            if a["kind"] == "NON_FINANCIAL" and hier and _norm_section(a.get("clause") or a["section"]) == hier
        ]
        if not hits and section:
            hits = [k for k, a in active.items() if a["kind"] == "NON_FINANCIAL" and a["section"] == section]
        # Cross-kind section fallback (e.g. RESTATED/MODIFIED financial clause modeled as NON_FINANCIAL change node)
        if not hits and hier:
            hits = [k for k, a in active.items() if _norm_section(a.get("clause") or a["section"]) == hier]
        if not hits and section:
            hits = [k for k, a in active.items() if a["section"] == section]
    else:
        hits = []
    if len(hits) == 1:
        return hits[0]

    raw_expr = change.get("old") or change.get("new") or node.get("condition_expression") or node.get("title") or ""
    cand_txt = " ".join(str(raw_expr).split())
    if len(hits) > 1 and cand_txt:
        scored = sorted(
            (
                (
                    fuzz.token_set_ratio(
                        cand_txt, active[k].get("condition_expression") or active[k].get("title") or ""
                    ),
                    k,
                )
                for k in hits
            ),
            reverse=True,
        )
        if scored[0][0] >= 75 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 5):
            return scored[0][1]

    # Hybrid semantic + section/metric fallback when no section equality matched (common in WB/schedule amendments)
    if not hits and cand_txt:
        pool = [
            k
            for k, a in active.items()
            if a["kind"] == node["kind"] and (not node.get("metric") or a.get("metric") == node.get("metric"))
        ]
        if pool:
            scored = []
            sec_prefix = (hier or section or "").split(".")[0]
            for k in pool:
                a = active[k]
                t_txt = " ".join(filter(None, [a.get("title"), a.get("condition_expression")]))
                sim = max(fuzz.token_set_ratio(cand_txt, t_txt), fuzz.partial_ratio(cand_txt, t_txt))
                a_hier = (_norm_section(a.get("clause") or a.get("section")) or a.get("section") or "").split(".")[0]
                bonus = 12 if sec_prefix and a_hier == sec_prefix else 0
                if node.get("frequency") and a.get("frequency") == node.get("frequency"):
                    bonus += 6
                scored.append((sim + bonus, sim, k))
            scored.sort(reverse=True)
            best_tot, best_sim, best_k = scored[0]
            if best_sim >= 78 and best_tot >= 80 and (len(scored) == 1 or best_tot - scored[1][0] >= 8):
                return best_k
    return None


def build(cp_id: str, docs: list[dict]) -> dict:
    """The graph of one cp_id, a pure function of its committed documents. Each doc: {"job": cov_dps_job row,
    "facts": [(cov_dps_fact row, evidence payload)]}."""
    rows = []
    for d in docs:
        evs = [e for _, e in d["facts"]]
        rows.append({**d, "dps_job_id": str(d["job"]["dps_job_id"]), "effective_date": _effective(evs),
                     "created_at": str(d["job"]["created_at"]), "amendment": _is_amendment(d["job"], evs)})  # fmt: skip
    rows.sort(key=_order)
    active: dict[str, dict] = {}
    edges: list[dict] = []
    documents = []
    for d in rows:
        evs = [e for _, e in d["facts"]]
        documents.append({"dps_job_id": d["dps_job_id"], "cts_job_id": d["job"]["cts_job_id"],
                          "doc_sha256": d["job"]["doc_sha256"], "effective_date": d["effective_date"],
                          "doc_type": next((e["docType"] for e in evs if e.get("docType") not in (None, "UNKNOWN")),
                                           d["job"].get("doc_type") or "UNKNOWN")})  # fmt: skip
        before = dict(active)  # an amendment acts on what was in force before it, not on its own other covenants
        for fact, e in sorted(d["facts"], key=lambda fe: fe[1]["dpsKey"]):
            node = {**_node(e, fact, d["dps_job_id"]), "_bound": _bound(e), "_defs": (e.get("resolver") or {})
                    .get("definitions") or [], "_effective": d["effective_date"]}  # fmt: skip
            for c in sorted(e.get("changes") or [], key=lambda c: canonical(c)):
                old_key = _target(node, c, before)
                old = before.get(old_key) if old_key else None
                edges.append({
                    "supersedes_dps_key": old_key,
                    "new_dps_key": node["dps_key"],
                    "old": c.get("old") or (old and old["condition_expression"]),
                    "new": c.get("new") or node["condition_expression"],
                    "delta_type": DELTA.get(c.get("op") or "", c.get("op") or c.get("operation")),
                    "section": c.get("section"),
                    "effective_date": c.get("effectiveDate"),
                    "dps_job_id": d["dps_job_id"],
                })  # fmt: skip
                if c.get("effectiveDate") and not node["_effective"]:
                    node["_effective"] = str(c["effectiveDate"])[:10]
                if old_key and old_key != node["dps_key"]:
                    node["supersedes_dps_key"] = node["supersedes_dps_key"] or old_key
                    active.pop(old_key, None)
            if node["status"] == "EXPIRED":  # a deleted covenant is no longer in force; its edge stays
                active.pop(node["dps_key"], None)
            else:
                active[node["dps_key"]] = node  # the latest version of a dpsKey wins
    definitions: dict[str, dict] = {}
    for key in sorted(active):
        for x in active[key]["_defs"]:
            term = x.get("term")
            if not term:
                continue
            dfn = definitions.setdefault(term, {"sid": x.get("sid"), "page": x.get("page"), "referenced_by": []})
            dfn["referenced_by"].append(key)
    covenants = [{k: v for k, v in active[key].items() if not k.startswith("_")} for key in sorted(active)]
    effective_covenants = [
        {
            "dps_key": active[key]["dps_key"],
            "kind": active[key]["kind"],
            "title": active[key]["title"],
            "metric": active[key]["metric"],
            "section": active[key]["section"],
            "condition_expression": active[key]["condition_expression"],
            "condition_type": active[key]["condition_type"],
            "threshold_schedule": active[key]["threshold_schedule"],
            "frequency": active[key]["frequency"],
            "status": active[key]["status"],
            "effective_from": active[key].get("_effective"),
            "supersedes_dps_key": active[key]["supersedes_dps_key"],
            "source_dps_job_id": active[key]["dps_job_id"],
            "evidence_id": active[key]["evidence_id"],
        }
        for key in sorted(active)
    ]
    return {  # edges are already in chronological order: documents, then dpsKey, then change
        "okf_version": OKF_VERSION,
        "cp_id": cp_id,
        "source_jobs": [r["dps_job_id"] for r in rows],
        "documents": documents,
        "entities": {"covenants": covenants, "definitions": definitions},
        "effective_covenants": effective_covenants,
        "amendment_edges": edges,
    }


def _load(c, cp_id: str) -> list[dict]:
    J, F, E = cov_dps_job, cov_dps_fact, cov_dps_evidence
    jobs = [dict(r) for r in c.execute(select(J).where(J.c.cp_id == cp_id, J.c.status.in_(COMMITTED))).mappings()]
    if not jobs:
        return []
    ids = [j["dps_job_id"] for j in jobs]
    facts: dict[str, list] = {i: [] for i in ids}
    q = (select(F, E.c.payload_json).join(E, E.c.evidence_id == F.c.evidence_id)
         .where(F.c.dps_job_id.in_(ids), F.c.category.in_(("COVENANT", "CONDITION"))))  # fmt: skip
    for r in c.execute(q).mappings():  # monitoring figures (STAGING_VALUE) are not covenants of the deal
        r = dict(r)
        facts[r["dps_job_id"]].append((r, r.pop("payload_json")))
    return [{"job": j, "facts": facts[j["dps_job_id"]]} for j in jobs]


def recompute(repo, cp_id: str, trigger_dps_job_id: str) -> dict | None:
    """Rebuild and store the cp_id's graph under its lock. Returns the graph, or None when the export is off or the
    cp_id has no committed document. Reads and writes DPS's own store only (never the CTS gateway or MySQL)."""
    if not enabled() or not cp_id:
        return None
    G = okf_deal_graph
    with repo.tx() as c:  # a row must exist to be locked: FOR UPDATE on no row locks nothing on PostgreSQL
        c.execute(
            repo._insert(G)
            .values(
                cp_id=cp_id,
                okf_version=OKF_VERSION,
                latest_dps_job_id=trigger_dps_job_id,
                graph_json={},
                graph_sha256=_PLACEHOLDER_SHA,
            )
            .on_conflict_do_nothing()
        )
    with repo.tx(lock=True) as c:
        c.execute(repo._for_update(select(G.c.cp_id).where(G.c.cp_id == cp_id))).one()
        docs = _load(c, cp_id)  # read under the lock: every result committed before it is seen
        if not docs:
            c.execute(G.delete().where(G.c.cp_id == cp_id, G.c.graph_sha256 == _PLACEHOLDER_SHA))
            return None
        graph = build(cp_id, docs)
        sha = hashlib.sha256(canonical(graph).encode("utf-8")).hexdigest()
        c.execute(update(G).where(G.c.cp_id == cp_id).values(
            okf_version=OKF_VERSION, latest_dps_job_id=graph["source_jobs"][-1], graph_json=graph,
            graph_sha256=sha, updated_at=utcnow()))  # fmt: skip
    log.info("okf graph %s: %d documents, %d covenants, %d edges (sha %s)", cp_id, len(graph["source_jobs"]),
             len(graph["entities"]["covenants"]), len(graph["amendment_edges"]), sha[:12])  # fmt: skip
    return graph
