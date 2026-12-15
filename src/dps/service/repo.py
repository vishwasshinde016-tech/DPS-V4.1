"""The unified DPS store (DPS V3 spec section 4): one database for the job ledger, the evidence the View button reads,
the extracted facts, the delivery outbox, the cluster rate bucket and the CTS login token. PostgreSQL 15+ for several
workers (`DPS_DB_DSN=postgresql+psycopg://...`), SQLite in WAL mode for one node, development and CI.

Owner decision D1 (11 Dec 2026): threads, not asyncio. One SQLAlchemy Core adapter serves both dialects; row locks are
`SELECT ... FOR UPDATE [SKIP LOCKED]` on PostgreSQL and `BEGIN IMMEDIATE` on SQLite (`tx(lock=True)`).

Type mapping (spec 4.2): UUID -> TEXT, JSONB -> TEXT (JSON), TIMESTAMPTZ -> TEXT 'YYYY-MM-DDTHH:MM:SS.ffffffZ',
BIGSERIAL -> INTEGER PRIMARY KEY AUTOINCREMENT. The same DDL as SQL files: migrations/postgres/001_init.sql and
migrations/sqlite/001_init.sql (tests/integration/test_repo_store.py keeps the three in step).

Nothing here ever touches a CTS database: CTS MySQL is reached only through cts/bridge.py.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from sqlalchemy import (
    CHAR,
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    SmallInteger,
    String,
    Table,
    Text,
    TypeDecorator,
    UniqueConstraint,
    case,
    create_engine,
    event,
    false,
    select,
    update,
)
from sqlalchemy.dialects import mysql, postgresql

md = MetaData()

UUIDT = String(36).with_variant(postgresql.UUID(as_uuid=False), "postgresql")
JSONT = JSON().with_variant(postgresql.JSONB(), "postgresql")
SERIAL = BigInteger().with_variant(Integer(), "sqlite")  # SQLite autoincrements only an INTEGER PRIMARY KEY
_ISO = "%Y-%m-%dT%H:%M:%S.%fZ"


class UtcTs(TypeDecorator):
    """TIMESTAMPTZ on PostgreSQL; on SQLite fixed-width ISO-8601 UTC text, so string order is time order."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "sqlite":
            return dialect.type_descriptor(Text())
        if dialect.name == "mysql":  # MySQL has no time-zone type: microsecond DATETIME holding UTC
            return dialect.type_descriptor(mysql.DATETIME(fsp=6))
        return dialect.type_descriptor(DateTime(timezone=True))

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        value = value if value.tzinfo else value.replace(tzinfo=UTC)
        if dialect.name == "sqlite":
            return value.astimezone(UTC).strftime(_ISO)
        if dialect.name == "mysql":
            return value.astimezone(UTC).replace(tzinfo=None)
        return value

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, str):
            return datetime.strptime(value, _ISO).replace(tzinfo=UTC)
        return value if value.tzinfo else value.replace(tzinfo=UTC)


def utcnow() -> datetime:
    return datetime.now(UTC)


# ---------- 1. job ledger and lease fencing ----------
ACTIVE = ("PARSING", "EXTRACTING", "VERIFYING", "DELIVERING")
TERMINAL = ("COMPLETED", "ERROR", "CANCELLED")
STATUSES = ("QUEUED", *ACTIVE, *TERMINAL)

cov_dps_job = Table(
    "cov_dps_job", md,
    Column("dps_job_id", UUIDT, primary_key=True),
    Column("cts_job_id", String(64), nullable=False, unique=True),
    Column("cp_id", String(64), nullable=False),
    Column("doc_sha256", CHAR(64), nullable=False),
    Column("file_path", Text, nullable=False),
    Column("file_size_bytes", BigInteger, nullable=False),
    Column("page_count", Integer, nullable=False, default=0, server_default="0"),
    Column("doc_type", String(32), nullable=False, default="UNKNOWN", server_default="UNKNOWN"),
    Column("lane", String(16), nullable=False, default="SINGLE", server_default="SINGLE"),
    Column("priority", Integer, nullable=False, default=100, server_default="100"),
    Column("status", String(24), nullable=False),
    Column("lease_owner", String(128)),
    Column("lease_token", UUIDT),
    Column("lease_expires_at", UtcTs),
    Column("parser_engine_used", String(24)),
    Column("parser_code_sha", CHAR(64)),
    Column("udr_schema_ver", String(32)),
    Column("progress_pct", SmallInteger, nullable=False, default=0, server_default="0"),
    Column("stage_detail", String(160)),
    Column("error_code", String(48)),
    Column("error_message", Text),
    Column("metrics_json", JSONT, nullable=False, default=dict, server_default="{}"),
    Column("created_at", UtcTs, nullable=False, default=utcnow),
    Column("started_at", UtcTs),
    Column("finished_at", UtcTs),
    Column("updated_at", UtcTs, nullable=False, default=utcnow, onupdate=utcnow),
    CheckConstraint("file_size_bytes >= 0", name="ck_dps_job_size"),
    CheckConstraint("progress_pct BETWEEN 0 AND 100", name="ck_dps_job_pct"),
)  # fmt: skip
Index("idx_dps_job_queue", cov_dps_job.c.status, cov_dps_job.c.priority.desc(), cov_dps_job.c.created_at,
      postgresql_where=cov_dps_job.c.status.in_(("QUEUED", "DELIVERING")),
      sqlite_where=cov_dps_job.c.status.in_(("QUEUED", "DELIVERING")))  # fmt: skip
Index("idx_dps_job_lease", cov_dps_job.c.lease_expires_at,
      postgresql_where=cov_dps_job.c.status.in_(ACTIVE), sqlite_where=cov_dps_job.c.status.in_(ACTIVE))  # fmt: skip
Index("idx_dps_job_cp_time", cov_dps_job.c.cp_id, cov_dps_job.c.created_at.desc())

# ---------- 2. evidence: committed before the first CTS POST ----------
cov_dps_evidence = Table(
    "cov_dps_evidence", md,
    Column("evidence_id", UUIDT, primary_key=True),
    Column("dps_job_id", UUIDT, ForeignKey("cov_dps_job.dps_job_id", ondelete="CASCADE"), nullable=False),
    Column("cts_job_id", String(64), nullable=False),
    Column("cp_id", String(64), nullable=False),
    Column("dps_key", CHAR(32), nullable=False),
    Column("payload_json", JSONT, nullable=False),
    Column("schema_version", String(16), nullable=False, default="ev.v3", server_default="ev.v3"),
    Column("created_at", UtcTs, nullable=False, default=utcnow),
    UniqueConstraint("cts_job_id", "dps_key", name="uq_dps_evidence_job_key"),
)  # fmt: skip
Index("idx_dps_evidence_cp_key", cov_dps_evidence.c.cp_id, cov_dps_evidence.c.dps_key)

# ---------- 3. extracted canonical facts ----------
cov_dps_fact = Table(
    "cov_dps_fact", md,
    Column("fact_id", UUIDT, primary_key=True),
    Column("dps_job_id", UUIDT, ForeignKey("cov_dps_job.dps_job_id", ondelete="CASCADE"), nullable=False),
    Column("evidence_id", UUIDT, ForeignKey("cov_dps_evidence.evidence_id", ondelete="RESTRICT"), nullable=False),
    Column("dps_key", CHAR(32), nullable=False),
    Column("fact_index", Integer, nullable=False),
    Column("category", String(24), nullable=False),
    Column("cts_target", String(24), nullable=False),
    Column("cts_item_json", JSONT, nullable=False),
    Column("tier_resolved_by", String(24), nullable=False),
    Column("needs_check", Boolean, nullable=False, default=False, server_default=false()),
    Column("r_status", String(12), nullable=False),
    Column("confidence", Numeric(4, 3), nullable=False),
    Column("created_at", UtcTs, nullable=False, default=utcnow),
    UniqueConstraint("dps_job_id", "dps_key", name="uq_dps_fact_job_key"),
    CheckConstraint("confidence BETWEEN 0.0 AND 1.0", name="ck_dps_fact_conf"),
)  # fmt: skip

# ---------- 4. transactional delivery outbox ----------
ENDPOINT_ORDER = ("INTERMEDIATE_COV", "STAGING_VALUES", "FINALIZE_JOB")
dps_retry = Table(
    "dps_retry", md,
    Column("outbox_id", SERIAL, primary_key=True, autoincrement=True),
    Column("dps_job_id", UUIDT, ForeignKey("cov_dps_job.dps_job_id", ondelete="CASCADE"), nullable=False),
    Column("cts_job_id", String(64), nullable=False),
    Column("cp_id", String(64), nullable=False),
    Column("lease_token", UUIDT, nullable=False),
    Column("endpoint_kind", String(24), nullable=False),
    Column("batch_index", Integer, nullable=False),
    Column("payload_json", JSONT, nullable=False),
    Column("state", String(16), nullable=False, default="PENDING", server_default="PENDING"),
    Column("attempt_count", SmallInteger, nullable=False, default=0, server_default="0"),
    Column("next_attempt_at", UtcTs, nullable=False, default=utcnow),
    Column("last_http_status", Integer),
    Column("last_error", Text),
    Column("acked_at", UtcTs),
    UniqueConstraint("dps_job_id", "endpoint_kind", "batch_index", name="uq_dps_retry_batch"),
    sqlite_autoincrement=True,
)  # fmt: skip
Index("idx_dps_retry_due", dps_retry.c.next_attempt_at,
      postgresql_where=dps_retry.c.state == "PENDING", sqlite_where=dps_retry.c.state == "PENDING")  # fmt: skip

# ---------- 5. cluster rate bucket and auth lease ----------
dps_rate_bucket = Table(
    "dps_rate_bucket", md,
    Column("provider_key", String(64), primary_key=True),
    Column("rpm_limit", Integer, nullable=False),
    Column("tpm_limit", Integer, nullable=False),
    Column("tokens_remaining", BigInteger, nullable=False),
    Column("reqs_remaining", Integer, nullable=False),
    Column("window_reset_at", UtcTs, nullable=False),
    Column("cooldown_until", UtcTs),
    Column("consecutive_429", Integer, nullable=False, default=0, server_default="0"),
    Column("updated_at", UtcTs, nullable=False, default=utcnow, onupdate=utcnow),
)  # fmt: skip

dps_auth_token = Table(
    "dps_auth_token", md,
    Column("service_name", String(64), primary_key=True),
    Column("access_token_enc", Text, nullable=False),
    Column("expires_at", UtcTs, nullable=False),
    Column("refresh_token_enc", Text),
    Column("refresh_expires_at", UtcTs),
    Column("auth_blocked_until", UtcTs),
    Column("updated_at", UtcTs, nullable=False, default=utcnow, onupdate=utcnow),
)  # fmt: skip

# ---------- 6. Wave 2 (created now so the schema does not move later; unused while the flags are off) ----------
dps_cascade_calibration = Table(
    "dps_cascade_calibration", md,
    Column("calibration_id", String(64), primary_key=True),
    Column("logprob_threshold", Numeric(6, 4), nullable=False),
    Column("alpha_risk_bound", Numeric(4, 3), nullable=False, default=0.010, server_default="0.010"),
    Column("dev_sample_size", Integer, nullable=False),
    Column("calibrated_at", UtcTs, nullable=False, default=utcnow),
    Column("params_json", JSONT, nullable=False),
)  # fmt: skip

okf_deal_graph = Table(
    "okf_deal_graph", md,
    Column("cp_id", String(64), primary_key=True),
    Column("okf_version", String(8), nullable=False, default="0.3", server_default="0.3"),
    Column("latest_dps_job_id", UUIDT, ForeignKey("cov_dps_job.dps_job_id"), nullable=False),
    Column("graph_json", JSONT, nullable=False),
    Column("graph_sha256", CHAR(64), nullable=False),
    Column("updated_at", UtcTs, nullable=False, default=utcnow, onupdate=utcnow),
)  # fmt: skip


# ---------- engine and transactions ----------


def default_dsn() -> str:
    """DPS_DB_DSN (or DPS_DB_URL), else one SQLite file in DPS_WORK_DIR (default out/)."""
    dsn = os.environ.get("DPS_DB_DSN") or os.environ.get("DPS_DB_URL")
    if dsn:
        return dsn
    from pathlib import Path

    d = Path(os.environ.get("DPS_WORK_DIR") or "out").resolve()
    d.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{(d / 'dps.db').as_posix()}"


def make_engine(dsn: str | None = None):
    """An engine on the unified store. SQLite: WAL, synchronous NORMAL, foreign keys, 10 s busy timeout on every
    connection, and transactions begun by us (BEGIN, or BEGIN IMMEDIATE when tx(lock=True) asks for the write lock)."""
    dsn = dsn or default_dsn()
    if dsn.startswith("sqlite"):
        eng = create_engine(dsn, future=True, connect_args={"timeout": 10, "check_same_thread": False})

        @event.listens_for(eng, "connect")
        def _pragmas(dbapi_conn, _rec):
            dbapi_conn.isolation_level = None  # pysqlite must not open transactions itself (BEGIN IMMEDIATE below)
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA busy_timeout=10000")  # first: the statements below wait for a lock instead of failing
            try:
                cur.execute("PRAGMA journal_mode=WAL")  # persistent in the file: set by whichever connection is first
            except sqlite3.OperationalError:
                pass  # another connection is switching the same file to WAL right now (blast run 11 Dec 2026)
            for p in ("synchronous=NORMAL", "foreign_keys=ON"):
                cur.execute(f"PRAGMA {p}")
            cur.close()

        @event.listens_for(eng, "begin")
        def _begin(conn):
            conn.exec_driver_sql("BEGIN IMMEDIATE" if conn.info.pop("dps_lock", False) else "BEGIN")

        return eng
    return create_engine(dsn, future=True, pool_pre_ping=True, pool_size=10, max_overflow=20)


class _MySqlInsert:
    """The ON CONFLICT calls the store makes, on MySQL (ON DUPLICATE KEY UPDATE). A conflict on any unique key of the
    row counts, which matches the store's tables: each has one key the upserts target. `excluded` is MySQL's
    VALUES()."""

    def __init__(self, table):
        self.table = table
        self.stmt = mysql.insert(table)

    def values(self, *args, **kw):
        self.stmt = self.stmt.values(*args, **kw)
        return self

    @property
    def excluded(self):
        return self.stmt.inserted

    def on_conflict_do_nothing(self, **_):
        pk = next(iter(self.table.primary_key.columns))
        return self.stmt.on_duplicate_key_update({pk.name: self.table.c[pk.name]})  # pk = pk: changes nothing

    def on_conflict_do_update(self, index_elements=None, set_=None, where=None, **_):
        from sqlalchemy import case

        set_ = dict(set_ or {})
        if where is not None:  # only rows matching `where` take the new values (e.g. an outbox row not ACKED yet)
            set_ = {k: case((where, v), else_=self.table.c[k]) for k, v in set_.items()}
        return self.stmt.on_duplicate_key_update(set_)


class Repo:
    """The store's operations. Every write that depends on ownership is fenced on lease_token."""

    def __init__(self, dsn: str | None = None, eng=None):
        self.eng = eng or make_engine(dsn)
        self.dialect = self.eng.dialect.name

    def init(self) -> Repo:
        if self.dialect == "mysql":  # a server database: the tables come from migrations/mysql/001_init.sql (DBA)
            from sqlalchemy import inspect

            missing = sorted(set(md.tables) - set(inspect(self.eng).get_table_names()))
            if missing:
                raise RuntimeError(f"DPS store tables missing on MySQL: {missing}; run migrations/mysql/001_init.sql")
            return self
        md.create_all(self.eng)
        return self

    @contextmanager
    def tx(self, lock: bool = False) -> Iterator:
        """One transaction. lock=True takes the write lock up front on SQLite (BEGIN IMMEDIATE), so a read-then-write
        is atomic; on PostgreSQL the statements themselves lock rows (FOR UPDATE)."""
        with self.eng.connect() as c:
            if self.dialect == "sqlite":
                c.info["dps_lock"] = lock
            with c.begin():
                yield c

    def _for_update(self, q, skip_locked: bool = False):
        return q.with_for_update(skip_locked=skip_locked) if self.dialect in ("postgresql", "mysql") else q

    # ---------- job ledger (spec 5.1) ----------

    def claim(self, cts: dict, owner: str, lease_s: int = 300) -> Claim:
        """After the fenced CTS claim succeeded: mint a new lease and decide how this attempt starts.
        NEW: no ledger row yet. RESTART: an earlier attempt stopped before its results were committed (its partial
        rows are wiped). DELIVER: results already committed (DELIVERING): no re-parse, no model call; every unacked
        outbox row moves to the new lease. A terminal row is reopened as RESTART (CTS gave the job to DPS again)."""
        lease, now = str(uuid.uuid4()), utcnow()
        J = cov_dps_job
        with self.tx(lock=True) as c:
            row = c.execute(self._for_update(select(J).where(J.c.cts_job_id == str(cts["job_id"])))).mappings().first()
            common = {"lease_owner": owner[:128], "lease_token": lease, "updated_at": now,
                      "lease_expires_at": now + timedelta(seconds=lease_s)}  # fmt: skip
            if row is None:
                dps_job_id = str(uuid.uuid4())
                c.execute(J.insert().values(
                    dps_job_id=dps_job_id, cts_job_id=str(cts["job_id"]), cp_id=str(cts.get("cp_id") or ""),
                    doc_sha256=cts.get("sha256") or "", file_path=str(cts.get("document_location") or ""),
                    file_size_bytes=int(cts.get("file_size_bytes") or 0), lane=cts.get("lane") or "SINGLE",
                    priority=int(cts.get("priority") or 1000), status="PARSING", started_at=now,
                    metrics_json={"attempts": 1}, created_at=now, **common))  # fmt: skip
                return Claim(dps_job_id, lease, "NEW", 1)
            attempts = int((row["metrics_json"] or {}).get("attempts", 0)) + 1
            metrics = {**(row["metrics_json"] or {}), "attempts": attempts}
            if row["status"] == "DELIVERING":
                c.execute(update(J).where(J.c.dps_job_id == row["dps_job_id"]).values(metrics_json=metrics, **common))
                c.execute(update(dps_retry).where(dps_retry.c.dps_job_id == row["dps_job_id"],
                                                  dps_retry.c.state != "ACKED")
                          .values(lease_token=lease, state="PENDING", next_attempt_at=now))  # fmt: skip
                return Claim(row["dps_job_id"], lease, "DELIVER", attempts)
            self._wipe(c, row["dps_job_id"])
            c.execute(update(J).where(J.c.dps_job_id == row["dps_job_id"]).values(
                status="PARSING", progress_pct=0, stage_detail=None, error_code=None, error_message=None,
                finished_at=None, started_at=now, metrics_json=metrics, lane=cts.get("lane") or row["lane"],
                priority=int(cts.get("priority") or row["priority"]), **common))  # fmt: skip
            return Claim(row["dps_job_id"], lease, "RESTART", attempts)

    @staticmethod
    def _wipe(c, dps_job_id: str) -> None:
        """An attempt that never reached DELIVERING leaves no results behind."""
        for t in (dps_retry, cov_dps_fact, cov_dps_evidence):
            c.execute(t.delete().where(t.c.dps_job_id == dps_job_id))

    def heartbeat(self, dps_job_id: str, lease: str, lease_s: int = 300) -> bool:
        """Renew the lease; False once another worker holds the job (the caller cancels its work)."""
        J = cov_dps_job
        with self.tx() as c:
            n = c.execute(update(J).where(J.c.dps_job_id == dps_job_id, J.c.lease_token == lease,
                                          J.c.status.in_(ACTIVE))
                          .values(lease_expires_at=utcnow() + timedelta(seconds=lease_s),
                                  updated_at=utcnow()))  # fmt: skip
        return n.rowcount == 1

    def stage(self, dps_job_id: str, lease: str, status: str | None = None, pct: int | None = None,
              detail: str | None = None, **values) -> bool:  # fmt: skip
        """Fenced progress update of an active job."""
        J = cov_dps_job
        given = {"progress_pct": pct, "stage_detail": detail and detail[:160]}
        vals = {k: v for k, v in given.items() if v is not None} | values
        if status is not None:  # a progress beat never moves a DELIVERING job back (its next owner would re-parse)
            vals["status"] = case((J.c.status == "DELIVERING", "DELIVERING"), else_=status)
        with self.tx() as c:
            n = c.execute(update(J).where(J.c.dps_job_id == dps_job_id, J.c.lease_token == lease,
                                          J.c.status.in_(ACTIVE)).values(updated_at=utcnow(), **vals))  # fmt: skip
        return n.rowcount == 1

    def merge_metrics(self, dps_job_id: str, lease: str, extra: dict) -> bool:
        J = cov_dps_job
        with self.tx(lock=True) as c:
            row = c.execute(self._for_update(select(J.c.metrics_json).where(
                J.c.dps_job_id == dps_job_id, J.c.lease_token == lease))).first()  # fmt: skip
            if row is None:
                return False
            c.execute(update(J).where(J.c.dps_job_id == dps_job_id).values(metrics_json={**(row[0] or {}), **extra}))
        return True

    def commit_results(self, dps_job_id: str, lease: str, cts_job_id: str, cp_id: str,
                       evidence: list[dict], facts: list[dict], outbox: list[dict]) -> bool:  # fmt: skip
        """Stage 5 -> 6 in ONE transaction (spec 12.1): evidence, facts and every outbox row, then DELIVERING. Until
        this commits nothing has left DPS, so the evidence a callback names can always be read. False when the lease
        was lost (nothing is written)."""
        J = cov_dps_job
        with self.tx(lock=True) as c:
            owned = c.execute(self._for_update(select(J.c.status).where(
                J.c.dps_job_id == dps_job_id, J.c.lease_token == lease))).first()  # fmt: skip
            if owned is None or owned[0] not in ("PARSING", "EXTRACTING", "VERIFYING"):
                return False
            self._wipe(c, dps_job_id)
            now = utcnow()
            if evidence:
                c.execute(cov_dps_evidence.insert(), [
                    {"dps_job_id": dps_job_id, "cts_job_id": cts_job_id, "cp_id": cp_id or "", "created_at": now,
                     "schema_version": "ev.v3", **e} for e in evidence])  # fmt: skip
            if facts:
                c.execute(cov_dps_fact.insert(), [{"dps_job_id": dps_job_id, "created_at": now, **f} for f in facts])
            for o in outbox:  # spec 5.1 belt and braces: a row already there (not ACKED) takes this lease and payload
                self._upsert_outbox(c, {"dps_job_id": dps_job_id, "cts_job_id": cts_job_id, "cp_id": cp_id or "",
                                        "lease_token": lease, "state": "PENDING", "attempt_count": 0,
                                        "next_attempt_at": now, **o})  # fmt: skip
            c.execute(update(J).where(J.c.dps_job_id == dps_job_id).values(
                status="DELIVERING", progress_pct=90, stage_detail="Saving to CTS", updated_at=now))  # fmt: skip
        return True

    def _insert(self, table):
        """INSERT with ON CONFLICT support on every dialect (MySQL: translated to ON DUPLICATE KEY UPDATE)."""
        if self.dialect == "postgresql":
            return postgresql.insert(table)
        if self.dialect == "mysql":
            return _MySqlInsert(table)
        from sqlalchemy.dialects.sqlite import insert

        return insert(table)

    def _upsert_outbox(self, c, row: dict) -> None:
        ins = self._insert(dps_retry).values(**row)
        c.execute(ins.on_conflict_do_update(
            index_elements=["dps_job_id", "endpoint_kind", "batch_index"],
            set_={"lease_token": ins.excluded.lease_token, "payload_json": ins.excluded.payload_json},
            where=dps_retry.c.state != "ACKED"))  # fmt: skip

    # ---------- outbox (spec 12.1) ----------

    def outbox(self, dps_job_id: str) -> list[dict]:
        """Unacked rows in delivery order: covenants, then staging values, then the final status."""
        R = dps_retry
        with self.tx() as c:
            rows = [dict(r) for r in c.execute(select(R).where(R.c.dps_job_id == dps_job_id, R.c.state != "ACKED"))
                    .mappings()]  # fmt: skip
        return sorted(rows, key=lambda r: (ENDPOINT_ORDER.index(r["endpoint_kind"]), r["batch_index"]))

    def outbox_mark(self, outbox_id: int, lease: str, state: str, http_status: int | None = None,
                    error: str | None = None, retry_in_s: float | None = None) -> bool:  # fmt: skip
        """Move one outbox row (fenced on its lease). ACKED stamps acked_at; a retry counts an attempt."""
        R = dps_retry
        vals: dict = {"state": state, "last_http_status": http_status, "last_error": error and error[:2000]}
        if state == "ACKED":
            vals["acked_at"] = utcnow()
        if retry_in_s is not None:
            vals["attempt_count"] = R.c.attempt_count + 1
            vals["next_attempt_at"] = utcnow() + timedelta(seconds=retry_in_s)
        with self.tx() as c:
            n = c.execute(update(R).where(R.c.outbox_id == outbox_id, R.c.lease_token == lease).values(**vals))
        return n.rowcount == 1

    def release(self, dps_job_id: str, lease: str, metrics: dict) -> bool:
        """Give the job back for a later retry (gateway down, engine hiccup): the lease is dropped, the retry time is in
        metrics_json. A DELIVERING job stays DELIVERING, so whoever takes it next only delivers; any other goes back to
        QUEUED and its partial rows are wiped by the next claim."""
        J = cov_dps_job
        with self.tx() as c:
            n = c.execute(update(J).where(J.c.dps_job_id == dps_job_id, J.c.lease_token == lease).values(
                status=case((J.c.status == "DELIVERING", "DELIVERING"), else_="QUEUED"), lease_token=None,
                lease_expires_at=None, metrics_json=metrics, updated_at=utcnow()))  # fmt: skip
        return n.rowcount == 1

    def released(self) -> list[tuple[str, dict]]:
        """(cts_job_id, metrics) of every job released for a retry and not taken back yet."""
        J = cov_dps_job
        with self.tx() as c:
            rows = c.execute(select(J.c.cts_job_id, J.c.metrics_json).where(
                J.c.status.in_(("QUEUED", "DELIVERING")), J.c.lease_token.is_(None))).all()  # fmt: skip
        return [(r[0], r[1] or {}) for r in rows]

    def dead_letter(self, dps_job_id: str, lease: str, error: str) -> int:
        """Every row not yet delivered is given up (the job is ERROR in CTS). Returns how many rows."""
        R = dps_retry
        with self.tx() as c:
            n = c.execute(update(R).where(R.c.dps_job_id == dps_job_id, R.c.lease_token == lease, R.c.state != "ACKED")
                          .values(state="DEAD_LETTER", last_error=error[:2000])).rowcount  # fmt: skip
        return n

    def finish(self, dps_job_id: str, lease: str, status: str, message: str | None = None,
               error_code: str | None = None) -> bool:  # fmt: skip
        assert status in TERMINAL
        J = cov_dps_job
        with self.tx() as c:
            n = c.execute(update(J).where(J.c.dps_job_id == dps_job_id, J.c.lease_token == lease).values(
                status=status, progress_pct=100 if status == "COMPLETED" else J.c.progress_pct, finished_at=utcnow(),
                error_code=error_code, error_message=message and message[:240], updated_at=utcnow(),
                lease_expires_at=None))  # fmt: skip
        return n.rowcount == 1

    def job(self, *, dps_job_id: str | None = None, cts_job_id: str | None = None) -> dict | None:
        J = cov_dps_job
        cond = J.c.dps_job_id == dps_job_id if dps_job_id else J.c.cts_job_id == str(cts_job_id)
        with self.tx() as c:
            row = c.execute(select(J).where(cond)).mappings().first()
        return dict(row) if row else None

    def active_counts(self) -> dict[str, int]:
        """Jobs being worked on now, by lane (the fair-share weights, spec 6.2)."""
        J = cov_dps_job
        with self.tx() as c:
            rows = c.execute(select(J.c.lane).where(J.c.status.in_(("PARSING", "EXTRACTING", "VERIFYING")),
                                                    J.c.lease_expires_at > utcnow())).all()  # fmt: skip
        out = {"SINGLE": 0, "BULK": 0}
        for (lane,) in rows:
            out[lane] = out.get(lane, 0) + 1
        return out

    # ---------- evidence ----------

    def evidence(self, evidence_id: str) -> dict | None:
        E = cov_dps_evidence
        try:
            uuid.UUID(str(evidence_id))
        except ValueError:
            return None  # PostgreSQL would refuse a malformed UUID with an error; it is simply not there
        with self.tx() as c:
            row = c.execute(select(E.c.payload_json).where(E.c.evidence_id == str(evidence_id))).first()
        return row[0] if row else None

    def evidence_for_cts_job(self, cts_job_id: str) -> list[dict]:
        """Every evidence payload DPS committed for one CTS job (one per covenant row sent to CTS), oldest first."""
        E = cov_dps_evidence
        with self.tx() as c:
            rows = c.execute(
                select(E.c.payload_json).where(E.c.cts_job_id == str(cts_job_id)).order_by(E.c.created_at, E.c.dps_key)
            ).all()
        return [r[0] for r in rows]

    def deal_graph(self, cp_id: str) -> dict | None:
        """The cp_id's stored OKF graph (export/okf_graph.py); None while only the lock placeholder exists."""
        G = okf_deal_graph
        with self.tx() as c:
            row = c.execute(select(G.c.graph_json, G.c.graph_sha256).where(G.c.cp_id == cp_id)).first()
        return row[0] if row and row[0] and row[1] != "0" * 64 else None

    def cascade_cutoff(self, calibration_id: str) -> float | None:
        """Read calibrated BARGAIN cutoff tau from dps_cascade_calibration, if present."""
        C = dps_cascade_calibration
        with self.tx() as c:
            val = c.execute(select(C.c.logprob_threshold).where(C.c.calibration_id == calibration_id)).scalar()
        return float(val) if val is not None else None

    def save_cascade_cutoff(
        self, calibration_id: str, threshold: float, sample_size: int, alpha: float = 0.010, params: dict | None = None
    ) -> None:
        """Upsert calibrated BARGAIN cutoff tau into dps_cascade_calibration."""
        C = dps_cascade_calibration
        vals = {
            "calibration_id": calibration_id,
            "logprob_threshold": threshold,
            "alpha_risk_bound": alpha,
            "dev_sample_size": sample_size,
            "calibrated_at": utcnow(),
            "params_json": params or {},
        }
        with self.tx(lock=True) as c:
            c.execute(
                self._insert(C)
                .values(**vals)
                .on_conflict_do_update(
                    index_elements=[C.c.calibration_id],
                    set_={k: v for k, v in vals.items() if k != "calibration_id"},
                )
            )

    # ---------- rate bucket (spec 6.3) ----------

    def try_reserve_bucket(self, provider_key: str, est_tokens: int, rpm: int, tpm: int) -> Decision:
        """Atomically take est_tokens and one request from the provider's minute window, unless a cooldown is set."""
        B = dps_rate_bucket
        with self.tx() as c:  # a row must exist to be locked (see auth_row); it opens with a full minute window
            first = utcnow()
            c.execute(self._insert(B).values(provider_key=provider_key, rpm_limit=rpm, tpm_limit=tpm,
                                             tokens_remaining=tpm, reqs_remaining=rpm,
                                             window_reset_at=first + timedelta(seconds=60),
                                             consecutive_429=0).on_conflict_do_nothing())  # fmt: skip
        with self.tx(lock=True) as c:
            row = c.execute(self._for_update(select(B).where(B.c.provider_key == provider_key))).mappings().one()
            # the clock is read under the lock: read before it, a thread could see the window as expired after
            # another had already refilled it, and refill it twice (Postgres suite, 11 Dec 2026: 11 grants of 10)
            now = utcnow()
            if row["cooldown_until"] and row["cooldown_until"] > now:
                return Decision(False, (row["cooldown_until"] - now).total_seconds())
            tokens, reqs, reset = row["tokens_remaining"], row["reqs_remaining"], row["window_reset_at"]
            if reset <= now:  # a new minute: the window refills to the configured limits
                tokens, reqs, reset = tpm, rpm, now + timedelta(seconds=60)
            need = min(est_tokens, tpm)  # one request larger than the whole window still runs alone in a fresh window
            if reqs < 1 or tokens < need:
                c.execute(update(B).where(B.c.provider_key == provider_key).values(
                    tokens_remaining=tokens, reqs_remaining=reqs, window_reset_at=reset, rpm_limit=rpm,
                    tpm_limit=tpm, updated_at=now))  # fmt: skip
                return Decision(False, max(0.05, (reset - now).total_seconds()))
            c.execute(update(B).where(B.c.provider_key == provider_key).values(
                tokens_remaining=tokens - need, reqs_remaining=reqs - 1, window_reset_at=reset, rpm_limit=rpm,
                tpm_limit=tpm, updated_at=now))  # fmt: skip
        return Decision(True, 0.0)

    def refund_bucket(self, provider_key: str, tokens: int, remaining_header: int | None = None) -> None:
        """Give back unused tokens; the endpoint's own count (x-ratelimit-remaining-tokens) wins when lower."""
        B = dps_rate_bucket
        with self.tx(lock=True) as c:
            row = c.execute(self._for_update(select(B.c.tokens_remaining, B.c.tpm_limit)
                                             .where(B.c.provider_key == provider_key))).first()  # fmt: skip
            if row is None:
                return
            left = min(row[1], row[0] + max(0, tokens))
            if remaining_header is not None:
                left = min(left, remaining_header)
            c.execute(update(B).where(B.c.provider_key == provider_key).values(tokens_remaining=left))

    def throttle_bucket(self, provider_key: str, cooldown_s: float) -> int:
        """A 429/503: every worker pauses until cooldown_until. Returns consecutive_429 after this one."""
        B, now = dps_rate_bucket, utcnow()
        with self.tx(lock=True) as c:
            row = c.execute(self._for_update(select(B.c.consecutive_429)
                                             .where(B.c.provider_key == provider_key))).first()  # fmt: skip
            n = (row[0] if row else 0) + 1
            if row is None:
                return n
            c.execute(update(B).where(B.c.provider_key == provider_key).values(
                cooldown_until=now + timedelta(seconds=cooldown_s), consecutive_429=n, updated_at=now))  # fmt: skip
        return n

    def bucket_ok(self, provider_key: str) -> None:
        B = dps_rate_bucket
        with self.tx() as c:
            c.execute(update(B).where(B.c.provider_key == provider_key, B.c.consecutive_429 != 0)
                      .values(consecutive_429=0, cooldown_until=None))  # fmt: skip

    def bucket(self, provider_key: str) -> dict | None:
        B = dps_rate_bucket
        with self.tx() as c:
            row = c.execute(select(B).where(B.c.provider_key == provider_key)).mappings().first()
        return dict(row) if row else None

    # ---------- CTS login token (spec 12.1) ----------

    @contextmanager
    def auth_row(self, service_name: str) -> Iterator:
        """The token row (always there; access_token_enc "" until the first login) under a write lock for the whole
        block: one login across every process."""
        A = dps_auth_token
        with self.tx() as c:  # a row must exist to be locked: FOR UPDATE on no row locks nothing on PostgreSQL
            c.execute(
                self._insert(A)
                .values(service_name=service_name, access_token_enc="", expires_at=datetime(1970, 1, 1, tzinfo=UTC))
                .on_conflict_do_nothing()
            )
        with self.tx(lock=True) as c:
            row = c.execute(self._for_update(select(A).where(A.c.service_name == service_name))).mappings().first()
            yield c, dict(row)  # access_token_enc "" = no token yet; auth_blocked_until may still be set

    def save_token(self, c, service_name: str, access_enc: str, expires_at: datetime,
                   refresh_enc: str | None = None, refresh_expires_at: datetime | None = None,
                   blocked_until: datetime | None = None) -> None:  # fmt: skip
        A = dps_auth_token
        vals = {
            "access_token_enc": access_enc,
            "expires_at": expires_at,
            "refresh_token_enc": refresh_enc,
            "refresh_expires_at": refresh_expires_at,
            "auth_blocked_until": blocked_until,
            "updated_at": utcnow(),
        }
        if c.execute(update(A).where(A.c.service_name == service_name).values(**vals)).rowcount == 0:
            c.execute(A.insert().values(service_name=service_name, **vals))

    # ---------- housekeeping ----------

    def purge_terminal(self, older_than_days: int) -> int:
        """Retention: terminal jobs older than this go, with their evidence, facts and outbox rows (cascade)."""
        J, cutoff = cov_dps_job, utcnow() - timedelta(days=older_than_days)
        with self.tx(lock=True) as c:
            ids = [r[0] for r in c.execute(select(J.c.dps_job_id).where(J.c.status.in_(TERMINAL),
                                                                         J.c.finished_at < cutoff))]  # fmt: skip
            for i in ids:  # explicit: SQLite cascades only with foreign_keys=ON, set on every connection above
                self._wipe(c, i)
            if ids:
                c.execute(okf_deal_graph.delete().where(okf_deal_graph.c.latest_dps_job_id.in_(ids)))
                c.execute(J.delete().where(J.c.dps_job_id.in_(ids)))
        return len(ids)


class Claim(NamedTuple):
    dps_job_id: str
    lease_token: str
    mode: str  # NEW | RESTART | DELIVER
    attempts: int


class Decision(NamedTuple):
    granted: bool
    wait_seconds: float


_REPO: Repo | None = None


_REPO_LOCK = threading.Lock()


def get_repo() -> Repo:
    """The process-wide store on DPS_DB_DSN (tables created on first use). Thread-safe: in the blast run of
    11 Dec 2026 four job slots each built a store at once and raced on create_all ("database is locked")."""
    global _REPO
    if _REPO is None:
        with _REPO_LOCK:
            if _REPO is None:
                _REPO = Repo().init()
    return _REPO


def set_repo(repo: Repo | None) -> None:
    """Tests and the bridge bind the store explicitly."""
    global _REPO
    _REPO = repo


def dumps(v) -> str:
    return json.dumps(v, default=str, ensure_ascii=False)
