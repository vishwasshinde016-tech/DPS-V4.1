"""Conservative normalized single-clause memoization cache (V4 Slice 5, gated by DPS_CLAUSE_CACHE=1).

Only caches isolated single-clause packs without external cross-references (Clause/Section/Schedule/Annex/Exhibit)
and validates every numeric tag and quote against the target pack's real sentences on lookup (fail closed on mismatch).
Compatible with SQLite WAL and PostgreSQL via SQLAlchemy table `dps_clause_cache`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import OrderedDict

from sqlalchemy import Column, DateTime, Integer, MetaData, String, Table, Text, select

from dps.service import db

_XREF = re.compile(
    r"\b(?:clause|section|schedule|annex|exhibit|appendix|article|defined\s+in|hereinbefore|aforesaid)\b",
    re.IGNORECASE,
)
_LEADING_NUM = re.compile(r"^\s*(?:clause|section|article)?\s*\d+(?:\.\d+)*(?:\([a-z0-9ivx]+\))*\s*[:.\-]?\s*", re.I)
_MAX_CLAUSE_CHARS = 1200
_LRU_MAX = 256

_md = MetaData()
dps_clause_cache = Table(
    "dps_clause_cache",
    _md,
    Column("clause_sha", String(64), primary_key=True),
    Column("model_key", String(128), nullable=False),
    Column("schema_version", String(64), nullable=False),
    Column("sids_count", Integer, nullable=False),
    Column("payload_json", Text, nullable=False),
    Column("hit_count", Integer, nullable=False, default=1),
    Column("created_at", DateTime, nullable=False),
)

_MEM: OrderedDict[str, tuple[list[str], dict]] = OrderedDict()
_INIT_DSNS: set[str] = set()


def enabled() -> bool:
    v = os.environ.get("DPS_CLAUSE_CACHE", "0").strip().lower()
    return v in ("1", "true", "yes", "on")


def _engine():
    from dps.service import repo

    dsn = repo.default_dsn()
    eng = db.engine(dsn)
    if dsn not in _INIT_DSNS:
        _md.create_all(eng, checkfirst=True)
        _INIT_DSNS.add(dsn)
    return eng


def normalize_clause(texts: list[str]) -> str | None:
    """Strip section prefix on first sentence and collapse whitespace while keeping all numbers/operators verbatim."""
    if not texts:
        return None
    joined = " ".join(re.sub(r"\s+", " ", t).strip() for t in texts if t and t.strip())
    if not joined or len(joined) > _MAX_CLAUSE_CHARS or _XREF.search(joined):
        return None
    norm = _LEADING_NUM.sub("[SEC] ", joined).strip()
    return re.sub(r"\s+", " ", norm)


def cache_key(pack, by_sid: dict, model_key: str, schema_version: str) -> tuple[str | None, list[str]]:
    """Return (sha256_key, sids_in_order) when pack is an isolated single-clause cache candidate, else (None, [])."""
    if len(getattr(pack, "clauses", []) or []) != 1 or not getattr(pack, "sids", None):
        return None, []
    texts = [by_sid[sid].text for sid in pack.sids if sid in by_sid]
    if len(texts) != len(pack.sids):
        return None, []
    norm = normalize_clause(texts)
    if norm is None:
        return None, []
    raw = f"{schema_version}|{model_key}|{len(pack.sids)}|{norm}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest(), list(pack.sids)


def _rebind_payload(payload: dict, cached_sids: list[str], target_sids: list[str], by_sid: dict) -> dict | None:
    """Rebind cached sentence_ids and verify every item's threshold/quote still matches the target sentences."""
    if len(cached_sids) != len(target_sids):
        return None
    sid_map = dict(zip(cached_sids, target_sids, strict=True))
    res = payload.get("result")
    if not isinstance(res, dict):
        return None
    out_items: list[dict] = []
    for it in res.get("items") or []:
        if not isinstance(it, dict):
            return None
        new_it = dict(it)
        if "sid" in new_it and new_it["sid"] is not None:
            mapped = sid_map.get(new_it["sid"])
            if not mapped:
                return None
            new_it["sid"] = mapped
        if "sentence_ids" in new_it and isinstance(new_it["sentence_ids"], list):
            mapped_sids = [sid_map.get(s) for s in new_it["sentence_ids"]]
            if any(m is None for m in mapped_sids):
                return None
            new_it["sentence_ids"] = mapped_sids
        # Rebind numeric tag ref (e.g. N1) or verify raw digits match target sentence
        tref = new_it.get("threshold_ref")
        if tref:
            check_sids = new_it.get("sentence_ids") or ([new_it["sid"]] if new_it.get("sid") else target_sids)
            joined_target = " ".join(by_sid[s].text for s in check_sids if s in by_sid)
            num_raw = payload.get("tag_raws", {}).get(str(tref))
            if num_raw and num_raw not in joined_target:
                return None
            if check_sids:
                tags_here = [n for s in check_sids if s in by_sid for n in by_sid[s].nums]
                if num_raw:
                    matched_tag = next((n.tag for n in tags_here if n.raw == num_raw), None)
                    if not matched_tag:
                        return None
                    new_it["threshold_ref"] = matched_tag
        out_items.append(new_it)

    out_ne: list[dict] = []
    for ne in res.get("not_obligations") or []:
        if not isinstance(ne, dict) or not ne.get("sid"):
            continue
        mapped = sid_map.get(ne["sid"])
        if not mapped:
            return None
        out_ne.append({**ne, "sid": mapped})
    return {"items": out_items, "not_obligations": out_ne}


def lookup(pack, by_sid: dict, model_key: str, schema_version: str) -> tuple[dict, dict] | None:
    """Return a cached (result, meta) rebound onto target pack sids, or None on miss/mismatch."""
    if not enabled():
        return None
    key, target_sids = cache_key(pack, by_sid, model_key, schema_version)
    if key is None:
        return None
    cached = _MEM.get(key)
    if cached is not None:
        _MEM.move_to_end(key)
        cached_sids, payload = cached
    else:
        eng = _engine()
        with eng.connect() as c:
            row = c.execute(select(dps_clause_cache.c.payload_json).where(dps_clause_cache.c.clause_sha == key)).first()
        if row is None:
            return None
        payload = json.loads(row[0])
        cached_sids = list(payload.get("sids") or [])
        _MEM[key] = (cached_sids, payload)
        if len(_MEM) > _LRU_MAX:
            _MEM.popitem(last=False)

    rebound = _rebind_payload(payload, cached_sids, target_sids, by_sid)
    if rebound is None:
        return None
    meta = {
        "cache_hit": True,
        "clause_sha": key,
        "model": model_key,
        "usage": {"prompt_tokens": 0, "completion_tokens": 0},
    }
    return rebound, meta


def store(pack, by_sid: dict, model_key: str, schema_version: str, result: dict, meta: dict) -> None:
    """Persist a clean single-clause verification result (never caches failed or truncated packs)."""
    if not enabled() or "error" in meta or meta.get("finish_reason") == "length" or meta.get("cache_hit"):
        return
    key, sids = cache_key(pack, by_sid, model_key, schema_version)
    if key is None:
        return
    tag_raws = {n.tag: n.raw for s in sids if s in by_sid for n in by_sid[s].nums}
    payload = {"sids": sids, "tag_raws": tag_raws, "result": result}
    _MEM[key] = (sids, payload)
    if len(_MEM) > _LRU_MAX:
        _MEM.popitem(last=False)
    eng = _engine()
    raw = json.dumps(payload, default=str)
    with eng.begin() as c:
        existing = c.execute(select(dps_clause_cache.c.hit_count).where(dps_clause_cache.c.clause_sha == key)).first()
        if existing is None:
            c.execute(
                dps_clause_cache.insert().values(
                    clause_sha=key,
                    model_key=model_key[:128],
                    schema_version=schema_version[:64],
                    sids_count=len(sids),
                    payload_json=raw,
                    hit_count=1,
                    created_at=db.now(),
                )
            )
