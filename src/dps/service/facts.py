"""Stateless worker helpers: provenance, item key hashing, fact-row normalization, and path/error formatting."""

from __future__ import annotations

import hashlib
import os
import sys
import time
import traceback
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from dps.service import db

SPEC_VERSION = "phase1-2026-12-01"
_SRC = Path(__file__).resolve().parents[1]
_CODE_SHA: list[str] = []

KIND = {"OBSERVATION": "observation", "CHANGE": "change", "BLOCKER": "blocker", "PRINTED_LEVEL": "printed_level"}


def dps_code_sha256() -> str:
    """Hash all DPS engine and service source files once per process for attempt provenance."""
    if not _CODE_SHA:
        h = hashlib.sha256()
        files = [
            f
            for d in ("pipeline", "parsing", "extraction", "rules", "values", "export", "service")
            for f in _SRC.glob(f"{d}/*.py")
        ]
        for f in sorted(files):
            h.update(f.relative_to(_SRC).as_posix().encode() + b"\0" + f.read_bytes() + b"\0")
        _CODE_SHA.append(h.hexdigest())
    return _CODE_SHA[0]


def _provenance(summary: dict) -> dict:
    """Record code, active parser, and lane model provenance for one attempt."""
    from dps.rules import reconcile

    return {
        "spec_version": SPEC_VERSION,
        "dps_code_sha256": dps_code_sha256(),
        "parser_code_sha256": reconcile.active_parser_id(),
        "lanes": summary.get("provenance") or {},
    }


def _decimal(v):
    if v in (None, ""):
        return None
    try:
        return Decimal(str(v).replace(",", ""))
    except (InvalidOperation, ValueError):
        return None


def _date(v):
    try:
        return date.fromisoformat(v) if v else None
    except (TypeError, ValueError):
        return None


def _item_key(it: dict) -> str:
    """Stable content hash for one extracted item, ignoring summary wording variation when quote anchors it."""
    q = " ".join(str(it.get("quote") or "").lower().split())[:300]
    summary_part = (
        " ".join(str(it.get("summary") or "").lower().split())[:300] if (it.get("kind") == "CHANGE" or not q) else ""
    )
    raw = (
        "|".join(
            str(it.get(k) or "")
            for k in (
                "kind",
                "clause",
                "metric",
                "operator",
                "threshold",
                "value",
                "period_label",
                "effective_from",
                "as_of_date",
                "change_op",
            )
        )
        + "|"
        + q
        + "|"
        + summary_part
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


def _fact_rows(job: dict, items: list[dict], dvid: str, revision: int = 1) -> list[dict]:
    """Convert extracted engine items into deduplicated `cov_dps_fact` insert rows."""
    rows, seen = [], set()
    for it in items:
        key = _item_key(it)
        if key in seen:
            continue
        seen.add(key)
        page = it.get("page") or (it.get("pages") or [None])[0]
        kind = KIND.get(it.get("kind"), "obligation")
        if kind == "obligation" and (
            it.get("kind") == "REPRESENTATION"
            or "REPRESENTATION" in (it.get("reasons") or [])
            or "REPRESENTATION_SECTION" in (it.get("reasons") or [])
        ):
            kind = "representation"
        financial = it.get("kind") in ("FINANCIAL", "OBSERVATION") or (kind == "change" and bool(it.get("metric")))
        rows.append(
            {
                "id": db.new_id(),
                "job_id": job["id"],
                "revision": revision,
                "cp_id": job["cp_id"],
                "fact_kind": kind,
                "item_key": key,
                "category": "financial" if financial else "non_financial",
                "clause": (str(it.get("clause") or "")[:64]) or None,
                "metric_code": (it.get("metric") or None) and str(it["metric"])[:64],
                "operator": (it.get("operator") or None) and str(it["operator"])[:8],
                "num_value": _decimal(it.get("value") if kind == "observation" else it.get("threshold")),
                "str_value": (it.get("summary") or "")[:2000] or None,
                "unit": (it.get("unit") or None) and str(it["unit"])[:32],
                "scale": (it.get("scale") or None) and str(it["scale"])[:16],
                "currency": (it.get("currency") or None) and str(it["currency"])[:8],
                "frequency": (it.get("frequency") or None) and str(it["frequency"])[:16],
                "as_of_date": _date(it.get("as_of_date")),
                "effective_from": _date(it.get("effective_from")),
                "effective_to": _date(it.get("effective_to")),
                "covenant_master_id": None,
                "match_score": None,
                "document_version_id": dvid,
                "page_no": int(page) if str(page or "").isdigit() else None,
                "locator_source": "PDFIUM" if it.get("lane", "text") == "text" else "EVIDENCE_OCR",
                "quote": (it.get("quote") or "")[:2000] or "(no quote)",
                "state": str(it.get("state") or "GROUNDED").lower(),
                "stage": "review_ready",
                "reasons_json": db.dumps_list(
                    ([f"VALUE_TAG:{it['value_tag']}"] if it.get("value_tag") else []) + list(it.get("reasons") or [])
                ),
                "review_status": "pending",
                **db.audit_cols(),
            }
        )
    return rows


def _error_detail(limit: int = 2000) -> str:
    """Format the exception summary followed by the tail of the traceback."""
    exc = sys.exc_info()[1]
    orig = getattr(exc, "orig", None)
    head = f"{type(exc).__name__}: {orig if orig is not None else exc}"[:600]
    return (head + "\n...\n" + traceback.format_exc()[-(limit - len(head) - 5) :])[:limit]


def _attempt_dir(job_id: str, attempt: int, root: Path | None = None) -> Path:
    """Per-attempt artifact directory under DPS_WORK_DIR or local ./out fallback."""
    work = os.environ.get("DPS_WORK_DIR")
    base = Path(work) if work else (root or Path.cwd()) / "out"
    return base / "jobs" / job_id / f"attempt-{attempt:02d}"


def _ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000, 1)


def _route_open(counts: dict) -> str | None:
    """Return unconfirmed-route blocker string when a job still lacks type confirmation, else None."""
    r = counts.get("routing")
    if r is None:
        return "ROUTE_UNCONFIRMED:route record not stored" if "routing" in (counts.get("dropped") or []) else None
    if r.get("reason") == "ROUTING_UNCONFIRMED" and not r.get("confirmed"):
        return "ROUTE_UNCONFIRMED:document type not identified from its pages; an authorized checker must confirm it"
    return None
