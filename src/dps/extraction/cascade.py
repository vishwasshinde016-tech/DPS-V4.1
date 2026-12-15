"""BARGAIN 2-tier cascade (DPS V3 spec 10, Wave 2). Off by default: DPS_BARGAIN_CASCADE_ENABLED=false.

Tier 1 runs every pack on DPS_MINI_MODEL. When a pack has its winning answer, extractor.run_packs calls `on_winner`
from its collector loop, after the tier-1 worker thread has returned: the tier-1 slot is already free (spec 10.1
step 2), so tier 2 never holds a mini slot while it waits for the frontier bucket. The hook checks E1-E4 and submits
ONLY the triggering sentences (+/- 2 inside the pack) to DPS_FRONTIER_MODEL on its own executor, while the other
tier-1 packs keep running. Tier-2 rows replace the tier-1 rows of those sentences; a tier-2 failure keeps tier 1.

Triggers (spec 10.1 step 3):
- E1 an item the model flagged (flag 1 -> applicability CONDITIONAL)
- E2 R1 near miss: the item's expr against its cited text scores in [72, 87.9], or an ANCHOR_MISMATCH
- E3 a step-down grid or amendment replacement wording in a cited sentence
- E4 mean logprob over the semantic columns only (kind, thresh, op, freq) below tau; compact_tuple answers only,
  and only when the boot probe found logprobs supported (a reasoning model answers 400 to logprobs=true)
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from dps.export import wire
from dps.observability import telemetry
from dps.rules import gates

log = logging.getLogger(__name__)

NEAR_MISS = (72.0, 87.9)
WINDOW = 2  # sentences either side of a trigger
SEMANTIC_COLS = (0, 5, 6, 7)  # kind, thresh, op, freq (wire.py column table)
_E3 = re.compile(
    r"\bfrom\b[^.;]{0,80}\b(?:through|to|until)\b|\bfiscal quarters? ending\b[^.;]{0,120}\band thereafter\b"
    r"|\bdeleted in (?:its|their) entirety\b|\bamended and restated in (?:its|their) entirety\b"
    r"|\bis hereby (?:amended|replaced)\b",
    re.I,
)
_PROBED: dict[str, bool] = {}


def enabled() -> bool:
    return os.environ.get("DPS_BARGAIN_CASCADE_ENABLED", "false").strip().lower() in ("1", "true", "yes")


def tau() -> float:
    return float(os.environ.get("DPS_BARGAIN_TAU", "-0.35"))


def load_tau(calibration_id: str | None = None, repo=None) -> float:
    """Resolve calibrated logprob cutoff: DB dps_cascade_calibration -> DPS_BARGAIN_TAU -> -0.35."""
    if calibration_id and repo is not None:
        val = repo.cascade_cutoff(calibration_id)
        if val is not None:
            return float(val)
    return tau()


def calibrate_tau(observations: list[tuple[float, bool]], alpha: float = 0.01) -> float:
    """Calibrate BARGAIN logprob threshold `tau` over `(semantic_logprob, tier1_wrong)` dev samples so that the
    un-escalated miss rate stays <= `alpha`, choosing the smallest `tau` (fewest Tier-2 escalations)."""
    if not observations:
        return tau()
    ordered = sorted(observations, key=lambda x: x[0])
    total = len(ordered)
    errors_above = sum(1 for _, wrong in ordered if wrong)
    if (errors_above / total) <= alpha:
        return round(float(ordered[0][0] - 0.01), 4)
    for lp, wrong in ordered:
        if wrong:
            errors_above -= 1
        if (errors_above / total) <= alpha:
            return round(float(lp), 4)
    return round(float(ordered[-1][0] + 0.01), 4)


def tier_envs(env: dict) -> tuple[dict, dict, bool]:
    """(mini env, frontier env, shared bucket). Unset model ids fall back to AZURE_DEPLOYMENT. One deployment for both
    tiers means one quota, so the frontier client keeps the mini bucket (spec 6.3: a shared key for one TPM pool)."""
    mini = {**env, "AZURE_DEPLOYMENT": os.environ.get("DPS_MINI_MODEL") or env["AZURE_DEPLOYMENT"]}
    frontier = {**env, "AZURE_DEPLOYMENT": os.environ.get("DPS_FRONTIER_MODEL") or env["AZURE_DEPLOYMENT"]}
    return mini, frontier, mini["AZURE_DEPLOYMENT"] == frontier["AZURE_DEPLOYMENT"]


def logprobs_supported(client) -> bool:
    """DPS_MODEL_SUPPORTS_LOGPROBS: true / false, or auto = one tiny request with logprobs=true, once per deployment.
    Any 4xx/5xx or transport error means no: E4 is then skipped and E1-E3 still run."""
    mode = os.environ.get("DPS_MODEL_SUPPORTS_LOGPROBS", "auto").strip().lower()
    if mode in ("true", "false"):
        return mode == "true"
    if client.deployment not in _PROBED:
        body = {"messages": [{"role": "user", "content": "Reply with OK."}], "max_completion_tokens": 16,
                "logprobs": True, "top_logprobs": 1}  # fmt: skip
        try:
            r = client._http.post(client.url, content=json.dumps(body),
                                  headers={"Content-Type": "application/json", "api-key": client.key})  # fmt: skip
            _PROBED[client.deployment] = r.status_code == 200
        except Exception as e:  # noqa: BLE001 - a failed probe disables E4, never the job
            log.warning("logprob probe failed: %s", type(e).__name__)
            _PROBED[client.deployment] = False
    return _PROBED[client.deployment]


def _row_spans(content: str) -> list[dict[int, tuple[int, int]]]:
    """Character span of each column of each "i" row in a compact_tuple answer: [{col: (start, end)}]. A small JSON
    lexer, because json.loads keeps no positions. [] when the answer is not the tuple shape."""
    k = content.find('"i"')
    k = content.find("[", k) if k >= 0 else -1
    if k < 0:
        return []
    rows, depth, i, col, start = [], 0, k, 0, None
    while i < len(content):
        c = content[i]
        if c == '"':
            j = i + 1
            while j < len(content) and content[j] != '"':
                j += 2 if content[j] == "\\" else 1
            if depth == 2 and start is None:
                start = i
            i = j + 1
            continue
        if c == "[":
            depth += 1
            if depth == 2:
                rows.append({})
                col, start = 0, None
            elif depth == 3 and start is None:
                start = i
        elif c == "]":
            if depth == 2 and start is not None:
                rows[-1][col] = (start, i)
            depth -= 1
            if depth == 0:
                break
            if depth == 2 and start is not None and content[start] == "[":
                rows[-1][col], start = (start, i + 1), None
        elif c == "," and depth == 2:
            if start is not None:
                rows[-1][col] = (start, i)
            col, start = col + 1, None
        elif depth == 2 and start is None and not c.isspace():
            start = i
        i += 1
    return rows


def semantic_logprob(content: str, logprobs: list[dict]) -> list[float | None]:
    """Per "i" row: mean token logprob over the kind, thresh, op and freq columns only (spec E4: never over brackets,
    punctuation or titles). None for a row no token maps to."""
    offs, pos = [], 0
    for t in logprobs:
        offs.append((pos, pos + len(t.get("token", "")), t.get("logprob")))
        pos += len(t.get("token", ""))
    out = []
    for row in _row_spans(content):
        spans = [row[c] for c in SEMANTIC_COLS if c in row]
        lps = [lp for a, b, lp in offs if lp is not None and any(a < e and b > s for s, e in spans)
               and content[a:b].strip(' ,[]"')]  # fmt: skip
        out.append(sum(lps) / len(lps) if lps else None)
    return out


def consistency_diverged(items1: list[dict], items2: list[dict]) -> list[str]:
    """Return sentence IDs where two tier-1 parses disagree on metric/kind, operator, or threshold."""

    def _sigs(items: list[dict]) -> dict[str, set[tuple]]:
        by_s: dict[str, set[tuple]] = {}
        for it in items:
            sig = (
                str(it.get("metric") or it.get("kind") or ""),
                str(it.get("operator") or ""),
                str(it.get("threshold_ref") or ""),
            )
            for s in it.get("sentence_ids") or []:
                by_s.setdefault(s, set()).add(sig)
        return by_s

    m1, m2 = _sigs(items1), _sigs(items2)
    return sorted(s for s in set(m1) | set(m2) if m1.get(s) != m2.get(s))


def triggers(
    wp: wire.WirePack, out: dict, meta: dict, cutoff: float, alt_out: dict | None = None
) -> tuple[list[int], dict[str, int]]:
    """(pack indices to re-read on tier 2, count per rule). Indices include WINDOW sentences either side."""
    pos = {sid: i for i, sid in enumerate(wp.sids)}
    hit, why = set(), {}

    def mark(rule: str, sids) -> None:
        idx = [pos[s] for s in sids if s in pos]
        if idx:
            hit.update(idx)
            why[rule] = why.get(rule, 0) + 1

    items = out.get("items") or []
    for it in items:
        cited = it.get("sentence_ids") or []
        text = " ".join(wp.by_sid[s].text for s in cited if s in wp.by_sid)
        near = sorted({k for s in cited if s in pos for k in (pos[s] - 1, pos[s], pos[s] + 1) if 0 <= k < len(wp.sids)})
        window = " ".join(wp.by_sid[wp.sids[k]].text for k in near)  # gates._window's +/-1, inside the pack
        if it.get("applicability") == "CONDITIONAL":
            mark("E1", cited)
        if it.get("expr") and window:
            conf, reasons = gates.r1_verify(" ".join(str(it["expr"]).split())[:300], window)
            if NEAR_MISS[0] <= conf * 100 <= NEAR_MISS[1] or any(r.startswith("ANCHOR_MISMATCH") for r in reasons):
                mark("E2", cited)
        if _E3.search(text):
            mark("E3", cited)
    if meta.get("logprobs") and wp.fmt == "compact_tuple":
        content = "".join(t.get("token", "") for t in meta["logprobs"])
        for it, lp in zip(items, semantic_logprob(content, meta["logprobs"]), strict=False):
            if lp is not None and (math.isnan(lp) or lp < cutoff):
                mark("E4", it.get("sentence_ids") or [])
    elif alt_out is not None:
        diverged = consistency_diverged(items, alt_out.get("items") or [])
        if diverged:
            mark("E4_CONSISTENCY", diverged)
    wide = {j for i in hit for j in range(max(0, i - WINDOW), min(len(wp.sids), i + WINDOW + 1))}
    # Fixed-point closure: if a multi-sentence tier-1 item touches `wide`, merge() will replace it, so pull ALL of its
    # pack sentences into `wide` so tier 2 re-reads every one and never leaves an orphaned sentence for G4.
    changed = True
    while changed:
        changed = False
        wide_sids = {wp.sids[j] for j in wide}
        for it in items:
            raw_cited = set(it.get("sentence_ids") or [])
            if wide_sids & raw_cited:
                for s in raw_cited:
                    if s in pos and pos[s] not in wide:
                        wide.add(pos[s])
                        changed = True
    return sorted(wide), why


def merge(out1: dict, out2: dict, sids: list[str]) -> dict:
    """Tier-2 answer for `sids` replaces every tier-1 item or not-obligation that cites one of them."""
    redo = set(sids)
    keep = [it for it in out1.get("items") or [] if not redo & set(it.get("sentence_ids") or [])]
    nots = [n for n in out1.get("not_obligations") or [] if n.get("sid") not in redo]
    return {**out1, "items": keep + list(out2.get("items") or []),
            "not_obligations": nots + list(out2.get("not_obligations") or [])}  # fmt: skip


def run(
    mini,
    frontier,
    prompts: dict,
    workers: int,
    use_logprobs: bool,
    cutoff: float | None = None,
    calibration_id: str | None = None,
    repo=None,
    consistency_fallback: bool | None = None,
    **kw,
) -> dict[str, tuple[dict, dict]]:
    """extractor.run_packs on tier 1 with the escalation hook; same result shape. meta["cascade"] records the tier
    that resolved each pack (MINI_T1 / FRONTIER_T2), the rules that fired and tier-2 usage or error."""
    from dps.extraction.extractor import (  # extractor imports nothing from here
        call_wire,
        current_usage_ledger,
        init_worker_thread,
        job_stop_event,
        run_packs,
    )

    if use_logprobs:
        prompts = {p: (replace(v, logprobs=True) if isinstance(v, wire.WirePack) else v) for p, v in prompts.items()}
    if consistency_fallback is None:
        consistency_fallback = os.environ.get("DPS_CASCADE_CONSISTENCY", "0").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
    cutoff_val = cutoff if cutoff is not None else load_tau(calibration_id, repo)
    escalated = {}
    ex2 = ThreadPoolExecutor(
        max_workers=max(1, workers),
        thread_name_prefix="dps-t2",
        initializer=init_worker_thread,
        initargs=(job_stop_event(), current_usage_ledger()),
    )

    def on_winner(pid: str, out: dict, meta: dict) -> None:
        wp = prompts[pid]
        if not isinstance(wp, wire.WirePack):
            return
        idx, why = triggers(wp, out, meta, cutoff_val)
        if not idx and consistency_fallback and not meta.get("logprobs") and (out.get("items") or []):
            # Non-logprob semantic consistency probe: reversed sentence pass on tier-1 mini model
            try:
                rev_wp = replace(wp, sids=list(reversed(wp.sids)), second=True, logprobs=False)
                alt_out, _m_alt = call_wire(mini, rev_wp)
                idx, why = triggers(wp, out, meta, cutoff_val, alt_out=alt_out)
            except Exception as exc:  # noqa: BLE001 - consistency probe failure keeps tier-1 output
                log.debug("consistency probe skipped: %s", type(exc).__name__)
        if idx:
            sub = replace(wp.subset(idx), logprobs=False)
            escalated[pid] = (ex2.submit(call_wire, frontier, sub), sub.sids, why)

    try:
        results = run_packs(mini, prompts, workers=workers, on_winner=on_winner, **kw)
        t2_count = 0
        for pid, (out, meta) in list(results.items()):
            meta.pop("logprobs", None)  # large; read above, never kept in a run summary
            if pid not in escalated:
                meta["cascade"] = {"tier": "MINI_T1"}
                continue
            fut, sids, why = escalated[pid]
            try:
                out2, m2 = fut.result()
                results[pid] = (merge(out, out2, sids), meta)
                meta["cascade"] = {"tier": "FRONTIER_T2", "rules": why, "sentences": len(sids),
                                   "usage": m2.get("usage"), "seconds": m2.get("seconds")}  # fmt: skip
                t2_count += 1
            except Exception as e:  # noqa: BLE001 - tier 1 stands; the failure is recorded on the pack
                meta["cascade"] = {"tier": "MINI_T1", "rules": why, "frontier_error": str(e)[:300]}
        if results:
            telemetry.cascade_ratio(t2_count / len(results))
    finally:
        ex2.shutdown(wait=False, cancel_futures=True)
    return results
