"""Phase-1 end to end on one PDF: fast pass -> tags -> map -> ledger -> packs -> parallel model calls
-> gates (quotes and numbers from source) -> ledger settlement -> residual pass -> count check.

Usage: python run_agreement.py <pdf> <out_dir> [cp_currency] [--second-extractor]
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from decimal import Decimal
from pathlib import Path

from dps.export import wire
from dps.extraction import cascade, clause_cache, fast_pass
from dps.extraction.extractor import SYSTEM2, WIRE_MAX_TOKENS, AzureClient, load_env, pack_prompt, run_packs
from dps.observability import telemetry, tracing
from dps.parsing import schedules, structure
from dps.pipeline import planner
from dps.rules import gates, governs, resolver
from dps.service import rate_limit
from dps.values import numbers, periods

HERE = Path(__file__).parent


def _recover_core_financial_covenants(items: list[dict], sentences: list, by_sid: dict, tags: dict) -> list[dict]:
    """Deterministic ratio recovery (R-07): emit source-verified FINANCIAL items when a core ratio has a clean
    governed threshold and no FINANCIAL item cites that sentence yet."""
    core_fin = (
        ("FIXED_ASSETS_COVER", re.compile(r"\bfixed\s+assets?\s+cover(?:age)?(?:\s+ratio)?\b", re.I)),
        ("LOAN_TO_COST", re.compile(r"\bloan\s+to\s+cost\b|\bltc\b", re.I)),
        ("LOAN_TO_VALUE", re.compile(r"\bloan\s+to\s+value\b|\bltv\b", re.I)),
        ("SECURITY_COVER", re.compile(r"\b(?:requisite\s+)?security\s+cover(?:age)?\b", re.I)),
        ("CAPITAL_ADEQUACY", re.compile(r"\bcapital\s+adequacy(?:\s+ratio)?\b|\bcrar\b", re.I)),
        ("GROSS_NPA", re.compile(r"\bgross\s+npa\b", re.I)),
    )
    fin_by_sid_metric = {
        (sid, str(it.get("metric") or "").upper())
        for it in items
        if it.get("kind") == "FINANCIAL" and it.get("threshold") not in (None, "")
        for sid in (it.get("sentence_ids") or [])
    }
    extra: list[dict] = []
    for s in sentences:
        if s.region in ("DEFINITIONS", "EXECUTION") or not getattr(s, "nums", None):
            continue
        if any(rx.search(s.text or "") for _, rx in core_fin):
            for metric_code, rx in core_fin:
                if not rx.search(s.text or "") or (s.sid, metric_code) in fin_by_sid_metric:
                    continue
                for n in s.nums:
                    if n.value is None or n.kind not in ("RATIO", "TIMES", "PERCENT", "AMOUNT", "WORDS"):
                        continue
                    g = governs.governing(s.text, n.start, n.end)
                    if g["op"] and not g["formula"] and not g["offset"]:
                        rec = gates.apply(
                            [
                                {
                                    "kind": "FINANCIAL",
                                    "sentence_ids": [s.sid],
                                    "metric": metric_code,
                                    "operator": g["op"],
                                    "threshold_ref": n.tag,
                                    "summary": f"{metric_code.replace('_', ' ').title()} {g['op']} {n.raw}",
                                    "pack": "det-fin-recovery",
                                }
                            ],
                            by_sid,
                            tags,
                        )[0]
                        extra.append(rec)
                        fin_by_sid_metric.add((s.sid, metric_code))
                        break
    # T-06: a core ratio whose limit is blank in the copy ("the Loan to Cost will not exceed per cent.", U15 4.3.1(d)
    # FOI redaction) is still a covenant: it is kept with no value and held (VALUE_NOT_STATED), never dropped
    cited = {sid for it in items + extra if it.get("kind") == "FINANCIAL" for sid in (it.get("sentence_ids") or [])}
    for s in sentences:
        if s.region in ("DEFINITIONS", "EXECUTION") or s.sid in cited:
            continue
        m = _BLANK_LIMIT.search(s.text or "")
        if not m:
            continue
        metric_code = next((code for code, rx in core_fin if rx.search(s.text or "")), None)
        if metric_code is None:
            continue
        op = "<=" if re.search(r"exceed|more|max", m.group("op"), re.I) else ">="
        rec = gates.apply(
            [{"kind": "FINANCIAL", "sentence_ids": [s.sid], "metric": metric_code, "operator": op,
              "threshold_ref": None, "summary": f"{metric_code.replace('_', ' ').title()} {op} (value blank in the "
              "document)", "pack": "det-fin-recovery"}],
            by_sid,
            tags,
        )[0]  # fmt: skip
        if rec["state"] == "GROUNDED":
            rec["state"] = "NEEDS_CONFIRMATION"
        if "VALUE_NOT_STATED" not in rec["reasons"]:
            rec["reasons"] = [*rec["reasons"], "VALUE_NOT_STATED"]
        extra.append(rec)
        cited.add(s.sid)
    return extra


# an operator phrase followed directly by a unit with no figure between: the limit is blank in this copy
_BLANK_LIMIT = re.compile(
    r"(?P<op>not\s+(?:to\s+)?exceed|not\s+be\s+(?:more|greater|less|lower)\s+than|at\s+least|a\s+minimum\s+of|"
    r"a\s+maximum\s+of)\s*(?:\[\s*\]|_{2,}|\.{3,}|…)?\s*(?:per\s*cent|percent|%|times|:\s*1\b)",
    re.I,
)


def main(pdf: str, out_dir: str, cp_currency: str | None = None, second: bool = False) -> None:
    """The text lane; with tracing on, one span with a child span per stage (tracing.Stages)."""
    with tracing.span("text lane (run_full)", "CHAIN", {"dps.pdf": pdf, "dps.second_reader": second}) as s:
        st = tracing.Stages()
        try:
            summary = _main(pdf, out_dir, cp_currency, second, st)
        except BaseException as e:
            st.close(e)
            raise
        st.close()
        tracing.set_attrs(
            s,
            {
                f"dps.{k}": summary.get(k)
                for k in (
                    "pages",
                    "sentences",
                    "packs",
                    "items_total",
                    "complete",
                    "incomplete_reasons",
                    "second_extractor_added",
                )
            },
        )
        tracing.set_attrs(
            s,
            {
                "dps.timings_s": summary.get("timings_s"),
                "dps.usage_first_pass": summary.get("usage_packs"),
                "dps.items_by_kind": summary.get("items_by_kind"),
                "dps.count_check_clear": (summary.get("count_check") or {}).get("clear"),
            },
        )
        tracing.set_io(
            s,
            output={
                k: summary.get(k)
                for k in ("items_total", "items_by_kind", "complete", "incomplete_reasons", "timings_s", "usage_packs")
            },
        )


def _main(pdf: str, out_dir: str, cp_currency: str | None, second: bool, st: tracing.Stages) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    T: dict[str, float] = {}
    t_start = time.perf_counter()

    def mark(name, t0):
        T[name] = round(time.perf_counter() - t0, 3)

    st.enter("fast pass: read pages")
    t0 = time.perf_counter()
    pages = fast_pass.read(pdf)
    mark("fast_pass", t0)
    tracing.set_attrs(st.current, {"dps.pages": len(pages)})
    st.enter("split sentences and tag numbers")
    t0 = time.perf_counter()
    body, header_footer = structure.body_pages(pdf, pages)  # V3 8.1: running headers/footers out of the flow
    sentences = structure.split_sentences(body)
    mark("sentences_tags", t0)
    tracing.set_attrs(st.current, {"dps.sentences": len(sentences)})
    st.enter("document map, duty ledger, pack plan")
    t0 = time.perf_counter()
    dm = structure.build_map(sentences)
    if resolver.enabled():  # spec 11.2: the definition index, for the evidence of every covenant with a metric
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        resolver.dump_index(resolver.index_definitions(sentences), Path(out_dir) / "definitions.json")
    ledger = structure.ledger_candidates(sentences)
    instant = structure.instant_candidates(sentences)
    # V3 8.2: audited pruning; a pruned sentence is in no pack, so it is no duty or count-check candidate either
    pruned, prune_kept = structure.prune_regions(sentences, dm, ledger, body)
    # Pre-prune pure deterministic schedule data rows when already cleanly parsed (prevents LLM token truncation on
    # 100+ row repayment tables such as Mahagenco while preserving any narrative obligations on those pages).
    sched_items, sched_findings = schedules.payment_schedules(pages, sentences)
    amort_items, _ = schedules.amortisation_schedules(pages, {})
    unpaired_sched = {f["page"] for f in sched_findings if f.get("finding") == "SCHEDULE_ROWS_NOT_PAIRED"}
    clean_sched_pages = ({i["page"] for i in sched_items} - unpaired_sched) | {i["page"] for i in amort_items}
    if clean_sched_pages:
        for s in sentences:
            if s.sid in pruned or s.page not in clean_sched_pages or structure._MODAL.search(s.text):
                continue
            lines = [ln.strip() for ln in s.text.splitlines() if ln.strip()]
            is_sched_lines = lines and all(
                schedules._amort_row(ln, None) is not None
                or schedules._DATE_AMOUNT.match(ln)
                or schedules._COMPACT_ROW.search(schedules.compact(ln))
                for ln in lines
            )
            # Flattened table rows on a deterministic schedule page: >=12 numbers, 3+ date tokens, no modal verbs
            is_flat_sched = (
                len(s.nums) >= 12
                and len(re.findall(r"\b\d{2}[-/.]\d{2}[-/.]\d{4}\b|\b\d{4}-\d{2}-\d{2}\b", s.text)) >= 3
                and len(re.findall(r"[A-Za-z]{4,}", s.text)) <= len(s.nums)
            )
            if is_sched_lines or is_flat_sched:
                pruned[s.sid] = "DET_SCHEDULE_ROW"
    # §6.8 #4: deduplicate exact repeated normalized sentences before packing (conservative: same top article OR
    # non-numeric repeated CP/definition/boilerplate prose >= 35 chars; preserves G1 conservation cleanly).
    if os.environ.get("DPS_DEDUPE_PACK_SENTENCES", "1").strip().lower() not in ("0", "false", "off", "no"):
        seen_norm: dict[tuple[str, str], str] = {}
        for s in sentences:
            if s.sid in pruned or s.region == "EXECUTION":
                continue
            norm_txt = re.sub(r"\s+", " ", (s.text or "").strip().lower())
            if len(norm_txt) < 35:
                continue
            art = (s.clause_id or "").split(".")[0].split("(")[0].strip() if getattr(s, "nums", None) else "*"
            dkey = (art, norm_txt)
            if dkey in seen_norm:
                pruned[s.sid] = f"DUPLICATE_OF:{seen_norm[dkey]}"
            else:
                seen_norm[dkey] = s.sid
    ledger = [c for c in ledger if c["sid"] not in pruned]
    instant = [c for c in instant if c["sid"] not in pruned]
    # Stage 2: a model's "definition only" may clear a count-check sentence only inside the primary definitions article;
    # financial-covenant definition blocks (e.g. AED 23.1) and operative-clause triggers (AED 8.2.2) stay governed.
    defs_article = [d] if (d := structure.definitions_article(sentences)) else []
    clause_of = {x.sid: x.clause_id for x in sentences}
    local_defs = {c["sid"] for c in instant if not structure.in_article(clause_of[c["sid"]], defs_article)}
    packs, g1 = planner.plan(sentences, dm, ledger, pruned)
    by_sid = {s.sid: s for s in sentences}
    packs = planner.dispatch_order(packs, by_sid, ledger)  # prompts keep this order; run_packs sends in it
    tags = {n.tag: n for s in sentences for n in s.nums}
    ledger_by_pack = {p.pack_id: [c["sid"] for c in ledger if c["sid"] in set(p.sids)] for p in packs}
    # V3 9.1-9.2: a compact wire format sends Block A (built once, so byte-identical in every pack) and the pack's own
    # sentences as wire.WirePack; run_packs decodes the answer back to the verbose shape read below. legacy_verbose
    # keeps the verbose prompt exactly as before.
    fmt = wire.wire_format()
    header = None
    if fmt != "legacy_verbose":
        header = wire.doc_header(list(dm.definitions), wire.outline(sentences), wire.base_currency(tags))

    def make_prompt(sids, ledger_sids, second_reader=False, effort=None, max_tokens=None):
        if header is None:
            return pack_prompt(planner.render_pack(planner.Pack("_", sids=sids), by_sid), ledger_sids,
                               list(dm.definitions))  # fmt: skip
        return wire.WirePack(
            fmt,
            header,
            list(sids),
            by_sid,
            list(ledger_sids),
            second=second_reader,
            effort=effort,
            max_tokens=max_tokens,
        )

    # §6.8 #3: lower reasoning effort on standard pack extraction; keep full default effort on residual pass &
    # cascade escalations. Override via DPS_EFFORT_PACKS=default / DPS_EFFORT_NFIRST=default.
    def _effort_env(name: str, default: str) -> str | None:
        v = os.environ.get(name, default).strip().lower()
        return None if v in ("", "off", "0", "default", "none") else v

    nfirst_effort = _effort_env("DPS_EFFORT_NFIRST", "low")
    pack_effort = _effort_env("DPS_EFFORT_PACKS", "low")
    prompts = {
        p.pack_id: make_prompt(
            p.sids,
            ledger_by_pack[p.pack_id],
            effort=nfirst_effort if p.n_first_only else pack_effort,
            max_tokens=max(
                800,
                min(
                    WIRE_MAX_TOKENS,
                    planner._est_output_tokens(p.sids, by_sid, p.expected_items) + 450,
                ),
            ),
        )
        for p in packs
    }
    mark("map_ledger_plan", t0)
    tracing.set_attrs(
        st.current,
        {
            "dps.packs": len(packs),
            "dps.ledger_candidates": len(ledger),
            "dps.instant_candidates": len(instant),
            "dps.definitions": len(dm.definitions),
            "dps.prompt_chars_total": sum(len(v) for v in prompts.values()),
            "dps.g1_coverage_pass": g1.get("pass"),
        },
    )
    if second:  # second independent reader: same packs, reversed order, different prompt (D25)
        for p in packs:
            rev = list(reversed(p.sids))
            prompt = make_prompt(rev, ledger_by_pack[p.pack_id], second_reader=True)
            prompts[p.pack_id + "#2"] = prompt if header is not None else (SYSTEM2, prompt)
    T["first_instant_candidates_at"] = round(time.perf_counter() - t_start, 3)

    client, send = _clients()
    st.enter(f"model calls: {len(prompts)} packs in parallel", {"dps.calls": len(prompts)})
    t0 = time.perf_counter()
    cache_schema = f"{fmt}:wire.v4"
    cache_model = getattr(client, "deployment", None) or getattr(client, "model", None) or "default"
    cached_results: dict = {}
    pack_by_id = {p.pack_id: p for p in packs}
    if not second and clause_cache.enabled():
        pending_prompts = {}
        for pid, prompt in prompts.items():
            pobj = pack_by_id.get(pid)
            hit = clause_cache.lookup(pobj, by_sid, str(cache_model), cache_schema) if pobj else None
            if hit is not None:
                cached_results[pid] = hit
            else:
                pending_prompts[pid] = prompt
        results = {**cached_results, **(send(pending_prompts) if pending_prompts else {})}
    else:
        results = send(prompts)
    if not second and clause_cache.enabled():
        for pid, (res, meta) in results.items():
            if pid in pack_by_id and pid not in cached_results:
                clause_cache.store(pack_by_id[pid], by_sid, str(cache_model), cache_schema, res, meta)
    mark("model_packs_parallel", t0)
    if results and all("error" in meta for _, meta in results.values()):
        # spec 5: an unrecoverable model fault (quota, schema, a refused request) is never a result. v3 runs of
        # 11 Dec 2026: every pack got HTTP 400 and the job still ended COMPLETED with only code-found items. Raising
        # makes the worker record failed_retry; the bridge retries the job and ends it ERROR after MAX_ATTEMPTS
        first = next(iter(results.values()))[1]["error"]
        raise RuntimeError(f"ALL_PACKS_FAILED: all {len(results)} model calls failed ({str(first)[:160]})")
    if os.environ.get("DPS_SAVE_PACKS") == "1":  # diagnosis: each pack's sentences and its decoded answer
        dump = {pid: {"sids": getattr(prompts[pid], "sids", None), "hint": getattr(prompts[pid], "hint", None),
                      "answer": res, "meta": {k: v for k, v in meta.items() if k != "usage"},
                      "usage": meta.get("usage")} for pid, (res, meta) in results.items()}  # fmt: skip
        (Path(out_dir) / "packs.json").write_text(json.dumps(dump, default=str), encoding="utf-8")
    tracing.set_attrs(st.current, {"dps.failed_packs": sorted(p for p, (_, m) in results.items() if "error" in m)})
    st.enter("gates and ledger settlement")

    t0 = time.perf_counter()
    raw_items, excluded = [], {}
    for pid, (res, _meta) in results.items():
        for it in res.get("items", []):
            raw_items.append({**it, "pack": pid})
        for ne in res.get("not_obligations", []):
            if isinstance(ne, dict) and ne.get("sid"):
                excluded[ne["sid"]] = ne.get("reason", "UNSPECIFIED")
    first = [i for i in raw_items if not i["pack"].endswith("#2")]
    second_raw = [i for i in raw_items if i["pack"].endswith("#2")]
    added_by_second = gates.merge_second(first, second_raw)
    raw_items = first + added_by_second
    items = gates.apply(raw_items, by_sid, tags)
    led = gates.settle_ledger(ledger, items, excluded)
    mark("gates_and_ledger", t0)

    # Residual pass: ledger sentences nobody explained (G4), plus count-check gaps (D50).
    cc = gates.count_check(instant, items, _accepted(excluded, local_defs))
    residual_sids = sorted(set(led["unexplained"]) | set(cc["gap_sids"]))
    residual_meta = None
    if residual_sids:
        st.enter(f"residual pass: {len(residual_sids)} sentences", {"dps.residual_sids": len(residual_sids)})
        t0 = time.perf_counter()
        # Action 1: each sentence to explain comes with the lead-in that governs it (an article or clause heading
        # ending "shall ...:"), so a list item is read with its duty; only the residual sentences must be explained.
        # SIM-009: small packs sent in parallel (hedged like the first pass) instead of one call.
        lead_of = {c["sid"]: c.get("lead_sid") for c in ledger}
        rpacks = planner.residual_packs(residual_sids, lead_of)
        rprompts = {p.pack_id: make_prompt(p.sids, targets) for p, targets in rpacks}
        rresults = send(rprompts)
        calls = {pid: {k: v for k, v in meta.items() if k != "usage"} for pid, (_, meta) in rresults.items()}
        errors = sorted(pid for pid, meta in calls.items() if "error" in meta)
        residual_meta = {
            "packs": len(rpacks),
            "seconds": max((m.get("finished_at_s") or m.get("wall_from_dispatch") or 0) for m in calls.values()),
            "calls": calls,
        }
        if errors:  # recorded; it blocks REVIEW_READY below
            residual_meta["error"] = f"failed residual packs: {','.join(errors)}"
        for res, _meta in rresults.values():
            extra = gates.apply([{**it, "pack": "residual"} for it in res.get("items", [])], by_sid, tags)
            items.extend(extra)
            for ne in res.get("not_obligations", []):
                if isinstance(ne, dict) and ne.get("sid"):
                    excluded[ne["sid"]] = ne.get("reason", "UNSPECIFIED")
        led = gates.settle_ledger(ledger, items, excluded)
        cc = gates.count_check(instant, items, _accepted(excluded, local_defs))
        mark("residual_pass", t0)
    # Stage 2: a governed number the model still declines as "definition only" outside the definitions clauses is not
    # cleared silently: it becomes a source-linked fact for review (its number and comparison read from the text), and
    # the count check counts it as explained so one sentence does not make the whole job incomplete
    st.enter("count check and flagged exclusions")
    flagged = [c for c in instant if c["sid"] in set(cc["gap_sids"]) and excluded.get(c["sid"]) == "DEFINITION_ONLY"]
    for c in flagged:
        new = gates.apply(
            [
                {
                    "kind": "CONDITIONAL",
                    "sentence_ids": [c["sid"]],
                    "operator": c["operator"],
                    "threshold_ref": c["value_tag"],
                    "summary": "Governed number the model listed as a definition only; confirm if it is a trigger.",
                    "pack": "count-check",
                }
            ],
            by_sid,
            tags,
        )[0]
        new["state"] = "NEEDS_CONFIRMATION"
        new["reasons"] = ["EXCLUDED_BY_MODEL:DEFINITION_ONLY", *new["reasons"]]
        items.append(new)
    # Conditions precedent (meeting 10 Dec 2026: conditionType as the loan document states it): sentences the model set
    # aside as CONDITION_PRECEDENT become items too, marked so the callback row says PRECEDENT; quote and page come from
    # the source like every other item. They are not counted as duties of the ledger (count check is unchanged).
    # Conditions precedent (meeting 10 Dec 2026: conditionType as the loan document states it): collapse pure text
    # CP list items (without numbers or dates) to one row per section/list to cut noise while keeping quantified items.
    cp_sids = sorted(s for s, why in excluded.items() if why == "CONDITION_PRECEDENT" and s in by_sid)
    _cp_date = re.compile(
        r"\b(?:\d{4}-\d{2}-\d{2}|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2})\b",
        re.I,
    )
    cp_lists_by_sec: dict[str, list[str]] = {}
    for sid in cp_sids:
        sent = by_sid[sid]
        if getattr(sent, "nums", None) or _cp_date.search(sent.text or ""):
            cp = gates.apply(
                [
                    {
                        "kind": "AFFIRMATIVE",
                        "sentence_ids": [sid],
                        "pack": "condition-precedent",
                        "summary": "Condition precedent to drawdown",
                    }
                ],
                by_sid,
                tags,
            )[0]
            cp["reasons"] = ["CONDITION_PRECEDENT", *cp["reasons"]]
            items.append(cp)
        else:
            sec = str(sent.clause_id or "").split("(")[0].rstrip(".") or f"p{sent.page}"
            cp_lists_by_sec.setdefault(sec, []).append(sid)
    for _sec, group_sids in cp_lists_by_sec.items():
        cp = gates.apply(
            [
                {
                    "kind": "AFFIRMATIVE",
                    "sentence_ids": group_sids[:8],
                    "pack": "condition-precedent",
                    "summary": "Condition precedent to drawdown",
                }
            ],
            by_sid,
            tags,
        )[0]
        cp["reasons"] = [
            "CONDITION_PRECEDENT",
            *([f"CP_COLLAPSED:{len(group_sids)}"] if len(group_sids) > 1 else []),
            *cp["reasons"],
        ]
        items.append(cp)
    if flagged:
        cc = gates.count_check(
            instant, items, {**_accepted(excluded, local_defs), **{c["sid"]: "FLAGGED" for c in flagged}}
        )

    # Covenant tables (deterministic, G5): a schedule row whose metric the body never states becomes a
    # FINANCIAL item flagged ONLY_IN_SCHEDULE; a row whose value differs from the body is a CONFLICT.
    st.enter("covenant tables, payment schedules, currency, periods")
    t0 = time.perf_counter()

    class _Family(dict):
        """Metric family, so the table rule and the model name the same covenant alike
        (acceptance run: 'BORROWER_GEARING_RATIO' and 'DEBT_TO_EQUITY' are one covenant)."""

        def get(self, m, default=None):
            u = str(m or "").upper()
            for fam, words in (
                ("DEBT_TO_EQUITY", ("GEARING", "DEBT_TO_EQUITY", "DEBT_EQUITY")),
                ("NET_WORTH", ("NET_WORTH",)),
                ("CURRENT_RATIO", ("CURRENT_RATIO",)),
                ("DSCR", ("DSCR", "DEBT_SERVICE")),
                ("INTEREST_COVER", ("INTEREST_COVER", "ICR")),
                ("SECURITY_COVER", ("SECURITY_COVER", "ASSET_COVER")),
            ):
                if any(w in u for w in words):
                    return fam
            return default if default is not None else u

    family = _Family()
    body = {}
    for i in items:
        if i.get("kind") == "FINANCIAL" and i.get("metric") and i.get("threshold") is not None:
            body.setdefault(family.get(i["metric"], i["metric"]), set()).add(Decimal(str(i["threshold"])).normalize())
    table_findings = []
    for row in structure.table_rows(sentences):
        m = family.get(row["metric"], row["metric"])
        row_val = tags[row["value_tag"]].value.normalize()
        if m not in body:
            reason = "ONLY_IN_SCHEDULE"
        elif row_val not in body[m]:
            reason = "CONFLICT_WITH_BODY"
        else:
            table_findings.append({**row, "finding": "CONSISTENT_WITH_BODY"})
            continue
        new = gates.apply(
            [
                {
                    "kind": "FINANCIAL",
                    "sentence_ids": [row["sid"]],
                    "metric": row["metric"],
                    "operator": row["operator"],
                    "threshold_ref": row["value_tag"],
                    "summary": row["row_text"][:120],
                    "pack": "schedule-table",
                }
            ],
            by_sid,
            tags,
        )[0]
        new["state"] = "NEEDS_CONFIRMATION"
        new["reasons"] = new["reasons"] + [reason]
        items.append(new)
        table_findings.append({**row, "finding": reason})
    mark("schedule_tables", t0)

    # repayment schedules: deterministic dated payment rows replace any model's reading of those tables
    replaced = [i for i in items if schedules.replaces(i, sched_items)]
    items = [i for i in items if not schedules.replaces(i, sched_items)] + sched_items
    sched_pages = {i["page"] for i in sched_items}
    table_findings += sched_findings + [
        {
            "page": p,
            "finding": "MODEL_SCHEDULE_ROWS_REPLACED",
            "replaced": sum(1 for i in replaced if p in (i.get("pages") or [i.get("page")])),
        }
        for p in sorted(sched_pages)
    ]

    items.extend(_recover_core_financial_covenants(items, sentences, by_sid, tags))

    all_doc_text = " ".join(p.text or "" for p in pages)
    cur_defs = numbers.currency_definitions(all_doc_text)
    currency_info = gates.apply_currency(items, tags, cp_currency, defs=cur_defs)
    linked = gates.link_definitions(items, dm.definitions, by_sid)
    periods_dated = periods.apply(items, doc_text=all_doc_text)
    n_first = structure.n_first_sections(sentences, dm)
    for it in items:
        cands = []
        if it.get("clause"):
            c = str(it["clause"])
            cands.extend((c, c.split("(")[0].rstrip(".")))
        for sid in it.get("sentence_ids") or []:
            if sid in by_sid and by_sid[sid].clause_id:
                sc = by_sid[sid].clause_id
                cands.extend((sc, sc.split("(")[0].rstrip(".")))
        if it.get("kind") == "REPRESENTATION" or any(n_first.get(c) == "REPS" for c in cands if c):
            rs = list(it.get("reasons") or [])
            for tag in ("REPRESENTATION_SECTION", "REPRESENTATION"):
                if tag not in rs:
                    rs.insert(0, tag)
            it["reasons"] = rs
            it["state"] = "NEEDS_CONFIRMATION"
    T["total_to_review_ready"] = round(time.perf_counter() - t_start, 3)
    st.enter("summary and source locators")

    usage = {"prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0}
    for _, (_, meta) in results.items():
        u = meta.get("usage", {})
        usage["prompt_tokens"] += u.get("prompt_tokens", 0)
        usage["completion_tokens"] += u.get("completion_tokens", 0)
        usage["reasoning_tokens"] += u.get("completion_tokens_details", {}).get("reasoning_tokens", 0)
        usage["cached_tokens"] = usage.get("cached_tokens", 0) + (u.get("prompt_tokens_details") or {}).get(
            "cached_tokens", 0)  # fmt: skip
    failed_packs = sorted(pid for pid, (_, meta) in results.items() if "error" in meta)
    incomplete = []
    if failed_packs:
        incomplete.append(f"FAILED_OR_TRUNCATED_PACKS:{','.join(failed_packs)}")
    if residual_meta and "error" in residual_meta:
        incomplete.append("RESIDUAL_PASS_FAILED")
    if not g1["pass"]:
        incomplete.append("G1_COVERAGE")
    if not cc["clear"]:
        sample = ",".join(cc["gap_sids"][:5])
        incomplete.append(f"COUNT_CHECK_GAPS:{sample}" if sample else "COUNT_CHECK_GAPS")
    if led["unexplained"]:  # Action 1: a duty sentence nobody covered or excluded, even after the second pass
        sample = ",".join(led["unexplained"][:5])
        incomplete.append(f"LEDGER_UNEXPLAINED:{len(led['unexplained'])}:{sample}")
    unpaired = sorted({f["page"] for f in sched_findings if f["finding"] == "SCHEDULE_ROWS_NOT_PAIRED"})
    if unpaired:  # a schedule read only in part is never complete
        incomplete.append(f"SCHEDULE_ROWS_NOT_PAIRED:{unpaired}")
    cache_ratio = round(usage.get("cached_tokens", 0) / usage["prompt_tokens"], 3) if usage["prompt_tokens"] else None
    if cache_ratio is not None:
        telemetry.cache_hit(cache_ratio, "AGREEMENT")
    summary = {
        "complete": not incomplete,
        "incomplete_reasons": incomplete,
        "pdf": pdf,
        "pages": len(pages),
        "sentences": len(sentences),
        "packs": len(packs),
        "g1_coverage_pass": g1["pass"],
        "g1": {k: v for k, v in g1.items() if k not in ("missing", "overlap")},
        "pruned_regions": pruned,  # V3 8.2: every sid left out of the packs, with its reason (metrics_json)
        "prune_kept_by_latch": prune_kept,
        "header_footer_lines": sum(len(v) for v in header_footer.values()),
        "stitched_sentences": sum(1 for x in sentences if len(x.spans) > 1),
        "ledger": led["counts"],
        "count_check": cc,  # with gap_sids: which candidate sentences stayed uncovered (scored by omission_audit)
        "ledger_unexplained": led["unexplained"],
        "residual_sids": residual_sids,
        "model_exclusions": excluded,  # Stage 2: saved, so audits and replays see what the model declined
        "exclusions_not_accepted": sorted(k for k, v in excluded.items() if v == "DEFINITION_ONLY" and k in local_defs),
        "exclusions_flagged_for_review": [c["sid"] for c in flagged],
        "definitions_article": defs_article,
        "items_total": len(items),
        "items_by_kind": {
            k: sum(1 for i in items if i.get("kind") == k) for k in sorted({i.get("kind") for i in items})
        },
        "items_state": {k: sum(1 for i in items if i["state"] == k) for k in ("GROUNDED", "NEEDS_CONFIRMATION")},
        "timings_s": T,
        "second_extractor_added": len(added_by_second),
        "table_findings": table_findings,
        "currency": currency_info,
        "items_with_definitions": linked,
        "periods_dated": periods_dated,
        "pack_calls": {pid: {k: v for k, v in meta.items() if k != "usage"} for pid, (_, meta) in results.items()},
        "residual_call": None if residual_meta is None else {k: v for k, v in residual_meta.items() if k != "usage"},
        "usage_packs": usage,
        # spec 12.3 / W1-P2: share of prompt tokens served from the prefix cache
        "cache_hit_ratio": cache_ratio,
        "provenance": client.provenance(),  # Action 3: model, prompt hash, call settings
    }
    template = structure.template_density(pages)
    if template >= structure.TEMPLATE_MIN:
        # A published template: its numbers are examples, never the deal's (T-03: NatWest R03/R04 print every option
        # with the same dummy "10.00 to 1" / "£100" / "10%"). Every item with a number or a financial test is held;
        # a qualitative duty is held when its own quote carries a drafting bracket or blank.
        for it in items:
            q_txt = str(it.get("quote") or "")
            is_item_template = (
                template >= 25.0
                or it.get("threshold") is not None
                or it.get("kind") == "FINANCIAL"
                or bool(it.get("value_tag"))
                or "TEMPLATE_PLACEHOLDER" in (it.get("reasons") or [])
                or bool(structure._BRACKET.search(q_txt))
                or bool(gates._PLACEHOLDER_PAT.search(q_txt))
            )
            if is_item_template:
                it["state"] = "NEEDS_CONFIRMATION"
                rs = list(it.get("reasons") or [])
                if not any(str(r).startswith("TEMPLATE_DOCUMENT:") for r in rs):
                    it["reasons"] = [f"TEMPLATE_DOCUMENT:{template:.2f}", *rs]
    summary["template_density"] = round(template, 2)
    if pdf.lower().endswith(fast_pass.NATIVE):  # Stage 3: the paragraph, cell or record the fact was read from
        for it in items:
            sid = (it.get("sentence_ids") or [None])[0]
            if sid not in by_sid:
                continue
            # an XLSX "sentence" spans many cells, so its cited number places it; in a DOCX the same number recurs in
            # many clauses, so the sentence places it
            raw = (it.get("value_tag") or ":").split(":", 1)[1] if pdf.lower().endswith(".xlsx") else ""
            where = (raw and fast_pass.locate(pdf, by_sid[sid].page, raw)) or fast_pass.locate(
                pdf, by_sid[sid].page, by_sid[sid].text
            )
            if where:
                it["reasons"] = [*it.get("reasons", []), f"SOURCE_LOCATOR:{where}"]
            got = fast_pass.cell(pdf, where.split(":", 1)[1]) if where and where.startswith("xlsx_cell:") else None
            if got and it.get("threshold") is not None:
                formula, cache, fmt = got
                why = []
                if formula and str(cache) != "CACHED_VERIFIED":
                    why.append(f"XLSX_FORMULA_CACHE_UNVERIFIED:{str(formula)[:60]}")  # e.g. a link to another file
                if fast_pass.display_scale(fmt):
                    why.append(f"XLSX_DISPLAY_SCALE:{fmt}")  # "#,##0," shows thousands of the stored value
                if why:
                    it["state"] = "NEEDS_CONFIRMATION"
                    it["reasons"] = [*why, *it["reasons"]]
    (out / "items.json").write_text(json.dumps(items, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    (out / "run_summary.json").write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
    print(json.dumps(summary, indent=2, default=str))
    return summary


def _clients():
    """(client, send(prompts) -> results). Wave 1: every pack on the one deployment. DPS_BARGAIN_CASCADE_ENABLED: tier 1
    on DPS_MINI_MODEL, escalations on DPS_FRONTIER_MODEL (its own rate bucket unless both are one deployment)."""
    env = load_env()
    if not cascade.enabled():
        client = AzureClient(env)
        return client, lambda prompts: run_packs(client, prompts, workers=rate_limit.fair_workers(len(prompts)))
    mini_env, frontier_env, shared = cascade.tier_envs(env)
    mini = AzureClient(mini_env)
    if shared:
        import logging

        logging.getLogger(__name__).warning(
            "DPS_BARGAIN_CASCADE_ENABLED=true but DPS_FRONTIER_MODEL matches %s; skipping Tier-2 self-escalation",
            mini_env["AZURE_DEPLOYMENT"],
        )
        return mini, lambda prompts: run_packs(mini, prompts, workers=rate_limit.fair_workers(len(prompts)))
    frontier = AzureClient(frontier_env)
    frontier.provider = "azure:frontier"
    frontier._lock, frontier._prompts, frontier._models = mini._lock, mini._prompts, mini._models  # one provenance
    lp = cascade.logprobs_supported(mini)
    return mini, lambda prompts: cascade.run(mini, frontier, prompts, rate_limit.fair_workers(len(prompts)), lp)


def _accepted(excluded: dict[str, str], local_defs: set[str]) -> dict[str, str]:
    """The model's exclusions the count check accepts: all but "DEFINITION_ONLY" for a sentence outside the
    definitions article that holds a governed number."""
    return {k: v for k, v in excluded.items() if not (v == "DEFINITION_ONLY" and k in local_defs)}


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    main(args[0], args[1], args[2] if len(args) > 2 else None, "--second-extractor" in sys.argv)
