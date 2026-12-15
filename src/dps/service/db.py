"""The engine's working tables, dps_engine_job and dps_engine_fact (Part 33.5; called cov_dps_job / cov_dps_fact before
V3). They live in DPS's unified store beside the V3 ledger, evidence, facts and outbox (service/repo.py, DPS V3 spec
section 4), never in a CTS or office database. In production `python -m dps.cts.bridge` points DPS_DB_URL at the
store (DPS_DB_DSN, else `<DPS_WORK_DIR>/dps.db`) before this module is imported, and the tables are created here with
create_all. Without DPS_DB_URL (local development) the file is `out/dps_dev.db`. The Python names cov_dps_job and
cov_dps_fact are kept so callers do not change.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    Column,
    Date,
    DateTime,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    text,
    update,
)

md = MetaData()

cov_dps_job = Table(
    "dps_engine_job",
    md,
    Column("id", String(36), primary_key=True),
    Column("cp_id", String(64)),
    Column("workflow", String(16), nullable=False),
    Column("priority", String(16), nullable=False),
    Column("state", String(16), nullable=False),
    Column("stage", String(32)),
    Column("single_flight_key", String(128), nullable=False),
    Column("idempotency_key", String(128), nullable=False, unique=True),
    Column("request_sha256", String(64)),  # the request the idempotency key was first used for
    Column("document_version_ids", String(2000), nullable=False),
    Column("as_of_date", Date),
    Column("cycle_name", String(64)),
    Column("spec_version", String(32), nullable=False),
    Column("parse_run_id", String(64)),
    Column("parse_fingerprint", String(128)),
    Column("reused_from_job_id", String(36)),
    Column("result_revision", Integer, nullable=False, default=0),
    Column("result_uri", String(512)),
    Column("counts_json", String(2000)),
    Column("timings_json", String(4000)),
    Column("attempt", Integer, nullable=False, default=0),
    Column("lease_until", DateTime),
    Column("worker_id", String(64)),
    Column("error_code", String(64)),
    Column("error_detail", String(2000)),
    Column("created_date", DateTime, nullable=False),
    Column("created_by", String(50), nullable=False),
    Column("modified_date", DateTime, nullable=False),
    Column("modified_by", String(50), nullable=False),
    Column("version", String(36), nullable=False),
)

# one ACTIVE job per single-flight key, as a SQLite partial unique index (P0 intake: concurrent identical submissions
# give one job)
Index(
    "uk_dps_job_active_flight_sqlite",
    cov_dps_job.c.single_flight_key,
    unique=True,
    sqlite_where=cov_dps_job.c.state.in_(("queued", "running", "provisional", "review_ready", "approvable")),
    postgresql_where=cov_dps_job.c.state.in_(("queued", "running", "provisional", "review_ready", "approvable")),
    mysql_length=None,
    info={"sqlite_only": True},
)

cov_dps_fact = Table(
    "dps_engine_fact",
    md,
    Column("id", String(36), primary_key=True),
    Column("job_id", String(36), nullable=False),
    Column("revision", Integer, nullable=False),
    Column("cp_id", String(64)),
    Column("fact_kind", String(16), nullable=False),
    Column("item_key", String(64), nullable=False),
    Column("category", String(32)),
    Column("taxonomy_code", String(64)),
    Column("clause", String(64)),
    Column("metric_code", String(64)),
    Column("operator", String(8)),
    Column("num_value", Numeric(38, 6)),
    Column("str_value", String(2000)),
    Column("unit", String(32)),
    Column("scale", String(16)),
    Column("currency", String(8)),
    Column("as_of_date", Date),
    Column("effective_from", Date),
    Column("effective_to", Date),
    Column("frequency", String(16)),
    Column("condition_expression", String(2000)),
    Column("covenant_master_id", String(36)),
    Column("match_score", Numeric(5, 4)),
    Column("document_version_id", String(36), nullable=False),
    Column("page_no", Integer),
    Column("bbox", String(64)),
    Column("locator_source", String(16)),
    Column("quote", String(2000), nullable=False),
    Column("state", String(24), nullable=False),
    Column("stage", String(16), nullable=False),
    Column("reasons_json", String(1000)),
    Column("detail_uri", String(512)),
    Column("review_status", String(16), nullable=False, default="pending"),
    Column("corrected_json", String(4000)),
    Column("reviewed_by", String(50)),
    Column("reviewed_at", DateTime),
    Column("created_date", DateTime, nullable=False),
    Column("created_by", String(50), nullable=False),
    Column("modified_date", DateTime, nullable=False),
    Column("modified_by", String(50), nullable=False),
    Column("version", String(36), nullable=False),
)


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def engine(url: str | None = None):
    if not (url or os.environ.get("DPS_DB_URL")):
        from pathlib import Path

        Path("out").mkdir(exist_ok=True)  # default dev database: a fresh clone has no out/ (lane E clean-clone check)
    url = url or os.environ.get("DPS_DB_URL") or "sqlite:///out/dps_dev.db"
    from dps.service.repo import make_engine

    eng = make_engine(url)  # the unified store's engine (SQLite: WAL, foreign keys, busy timeout)
    if eng.dialect.name in ("sqlite", "postgresql"):
        md.create_all(eng)  # DPS's own store: the engine creates and owns its working tables
    return eng


def audit_cols(user: str = "dps") -> dict:
    t = now()
    return {"created_date": t, "created_by": user, "modified_date": t, "modified_by": user, "version": "0"}


LEASE_SECONDS = 300
MAX_ATTEMPTS = 3


def claim_next_job(conn, worker_id: str, lease_seconds: int = LEASE_SECONDS, job_id: str | None = None):
    """Claim the next job by priority: a queued job, or a running job whose worker stopped renewing its lease
    (review fix 4: a crashed worker no longer leaves a job 'running' forever). After MAX_ATTEMPTS a job is failed
    instead of retried forever. With job_id, only that job is claimed (same lease and attempt rules), so two
    processes sharing one working file never run each other's jobs."""
    from datetime import timedelta

    order = (
        "CASE priority WHEN 'interactive' THEN 0 WHEN 'assessment' THEN 1 WHEN 'bulk' THEN 2 ELSE 3 END, created_date"
    )
    # a job whose facts are written but whose parser reconciliation lost its worker is reclaimed for that step only
    where = (
        "(state='queued' OR (state='running' AND lease_until < :now)"
        " OR (state='review_ready' AND stage='reconciling' AND lease_until < :now))"
    )
    params = {"now": now()}
    if job_id is not None:
        where = f"id = :job_id AND {where}"
        params["job_id"] = job_id
    # MySQL row lock: unused in bridge mode (the working file is SQLite); kept for a shared-database deployment
    lock = " FOR UPDATE SKIP LOCKED" if conn.dialect.name == "mysql" else ""
    row = conn.execute(
        text(f"SELECT id, state, attempt FROM {cov_dps_job.name} WHERE {where} ORDER BY {order} LIMIT 1{lock}"), params
    ).first()
    if not row:
        return None
    reconciling = row.state == "review_ready"
    if row.attempt >= MAX_ATTEMPTS:
        conn.execute(
            update(cov_dps_job)
            .where(cov_dps_job.c.id == row.id)
            .values(  # facts already written stay reviewable, but never approvable without reconciliation
                state="review_ready" if reconciling else "failed_retry",
                stage="reconcile_failed" if reconciling else "error",
                error_code="MAX_ATTEMPTS",
                error_detail=f"worker lease expired {row.attempt} times",
                modified_date=now(),
            )
        )
        return None
    n = conn.execute(
        update(cov_dps_job)
        .where(cov_dps_job.c.id == row.id, cov_dps_job.c.state == row.state, cov_dps_job.c.attempt == row.attempt)
        .values(
            state=row.state if reconciling else "running",
            stage="reconciling" if reconciling else "started",
            worker_id=worker_id,
            lease_until=now() + timedelta(seconds=lease_seconds),
            attempt=cov_dps_job.c.attempt + 1,
            modified_date=now(),
            modified_by=worker_id,
        )
    )
    return row.id if n.rowcount == 1 else None


def renew_lease(
    conn, job_id: str, worker_id: str, lease_seconds: int = LEASE_SECONDS, attempt: int | None = None
) -> bool:
    """Heartbeat: extend the lease while this worker still owns the running (or reconciling) job."""
    from datetime import timedelta

    n = conn.execute(
        update(cov_dps_job)
        .where(
            cov_dps_job.c.id == job_id,
            cov_dps_job.c.worker_id == worker_id,
            (cov_dps_job.c.attempt == attempt) if attempt is not None else True,
            (cov_dps_job.c.state == "running")
            | ((cov_dps_job.c.state == "review_ready") & (cov_dps_job.c.stage == "reconciling")),
        )
        .values(lease_until=now() + timedelta(seconds=lease_seconds))
    )
    return n.rowcount == 1


def new_id() -> str:
    return str(uuid.uuid4())


def dumps(v) -> str:
    return json.dumps(v, default=str, ensure_ascii=False)


# reasons read back after storage (reconciliation, criticality, review blocking, the stand-in's relative limits, the
# source locator): when a list is too long these are kept and the others are dropped first (review 8 Dec 2026: a
# long list could drop COMPARISON_FIGURE_NOT_BOUND, and reconcile.critical then missed an unbound limit)
KEPT_REASONS = (
    "VALUE_TAG:",
    "TERM:",
    "CONDITION_PRECEDENT",
    "COMPARISON_FIGURE_NOT_BOUND",
    "RELATIVE_LIMIT:",
    "SOURCE_LOCATOR:",
    "SCALE_UNRESOLVED",
    "SCALE_CONFLICT",
    "SCALE_DISAGREES",
    "CERT_RECOMPUTE_MISMATCH",
)


def dumps_list(items: list, limit: int = 1000) -> str:
    """A JSON list that fits the column: whole items are dropped, never a cut mid-string (a cut string is not JSON,
    and reconciliation reads these reasons back). The last item not in KEPT_REASONS goes first; kept items go only
    when nothing else is left."""
    items = list(items)
    while items and len(dumps(items)) > limit:
        drop = next((i for i in range(len(items) - 1, -1, -1) if not str(items[i]).startswith(KEPT_REASONS)), None)
        items.pop(len(items) - 1 if drop is None else drop)
    return dumps(items)


def dumps_fit(v: dict, limit: int) -> str:
    """A JSON object that fits the column, never cut mid-string (batch 4b: Semtech's full-exhibit counts passed 2000
    chars and `[:2000]` stored unreadable JSON). Long page lists become ranges ("1-9,11"), then counts; past that,
    the largest values are dropped and the dropped keys are named."""
    out = dumps(v)
    if len(out) <= limit:
        return out

    def ranges(x):
        if isinstance(x, dict):
            return {k: ranges(w) for k, w in x.items()}
        if isinstance(x, list) and len(x) > 3 and all(isinstance(i, int) for i in x):
            xs, parts = sorted(set(x)), []
            for i in xs:
                if parts and i == parts[-1][1] + 1:
                    parts[-1][1] = i
                else:
                    parts.append([i, i])
            return ",".join(f"{a}-{b}" if a != b else str(a) for a, b in parts)
        return x

    def counts(x):
        if isinstance(x, dict):
            return {k: counts(w) for k, w in x.items()}
        return {"count": len(x)} if isinstance(x, list) and len(x) > 3 else x

    v = ranges(v)
    out = dumps(v)
    if len(out) > limit:
        v = counts(v)
        out = dumps(v)
    dropped = []
    while len(out) > limit and v:
        big = max(v, key=lambda k: len(dumps(v[k])))
        dropped.append(big)
        v = {k: w for k, w in v.items() if k != big}
        out = dumps({**v, "dropped": dropped})
    return out


def loads_list(text: str | None) -> list:
    """Reasons written before dumps_list may be cut mid-string: read what is readable, never fail the job."""
    try:
        v = json.loads(text or "[]")
        return v if isinstance(v, list) else []
    except ValueError:
        return []
