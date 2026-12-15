"""The unified store (V3 spec sections 4, 5.1, 6.3, 12.1) on SQLite WAL and, when DPS_TEST_PG_DSN points at a
PostgreSQL 15+ test database, on PostgreSQL too; when DPS_TEST_MYSQL_DSN points at an empty MySQL 8 test database, on
MySQL too (tables from migrations/mysql/001_init.sql). Offline: no CTS, no model."""

from __future__ import annotations

import os
import threading
import uuid
from pathlib import Path

import pytest
from sqlalchemy import inspect, text

from dps.service import repo as R

ROOT = Path(__file__).resolve().parents[2]


def _dsns(tmp: Path) -> list[str]:
    out = [f"sqlite:///{(tmp / 'store.db').as_posix()}"]
    if os.environ.get("DPS_TEST_PG_DSN"):
        out.append(os.environ["DPS_TEST_PG_DSN"])
    return out


def _mysql_schema(eng) -> None:
    """The MySQL store is built from its migration file (DPS does not create tables on MySQL)."""
    from dps.service import db

    db.md.drop_all(eng)
    R.md.drop_all(eng)
    sql = (ROOT / "migrations" / "mysql" / "001_init.sql").read_text(encoding="utf-8")
    with eng.begin() as c:
        for stmt in sql.split(";"):
            body = "\n".join(ln for ln in stmt.splitlines() if not ln.strip().startswith("--")).strip()
            if body:
                c.execute(text(body))


@pytest.fixture(params=["sqlite", "postgresql", "mysql"])
def store(request, tmp_path):
    if request.param == "postgresql":
        dsn = os.environ.get("DPS_TEST_PG_DSN")
        if not dsn:
            pytest.skip("DPS_TEST_PG_DSN not set")
    elif request.param == "mysql":
        dsn = os.environ.get("DPS_TEST_MYSQL_DSN")
        if not dsn:
            pytest.skip("DPS_TEST_MYSQL_DSN not set")
    else:
        dsn = f"sqlite:///{(tmp_path / 'store.db').as_posix()}"
    rp = R.Repo(dsn)
    if request.param == "mysql":
        _mysql_schema(rp.eng)
    else:
        R.md.drop_all(rp.eng)
    rp.init()
    yield rp
    R.md.drop_all(rp.eng)
    rp.eng.dispose()


def _cts(job_id: str | None = None, **kw) -> dict:
    return {"job_id": job_id or f"J-{uuid.uuid4().hex[:8]}", "cp_id": "CP-1", "sha256": "a" * 64,
            "document_location": "/docs/x.pdf", "file_size_bytes": 10, **kw}  # fmt: skip


def _ev(key: str) -> dict:
    return {"evidence_id": str(uuid.uuid4()), "dps_key": key, "payload_json": {"quote": "shall not exceed 3.75:1.00"}}


def test_sql_files_match_the_metadata(tmp_path):
    """migrations/*.sql are generated from repo.md: the same tables and columns on a fresh database."""
    for name, dsn in (("sqlite", f"sqlite:///{(tmp_path / 'f.db').as_posix()}"),
                      ("postgres", os.environ.get("DPS_TEST_PG_DSN")),
                      ("mysql", os.environ.get("DPS_TEST_MYSQL_DSN"))):  # fmt: skip
        if not dsn:
            continue
        if name == "mysql":
            eng = R.make_engine(dsn)
            _mysql_schema(eng)
            from dps.service import db

            got = {t: {c["name"] for c in inspect(eng).get_columns(t)} for t in inspect(eng).get_table_names()}
            want = {t.name: {c.name for c in t.columns} for t in (*R.md.sorted_tables, *db.md.sorted_tables)}
            assert got == want, name
            continue
        sql = (ROOT / "migrations" / name / "001_init.sql").read_text(encoding="utf-8")
        eng = R.make_engine(dsn)
        R.md.drop_all(eng)
        with eng.connect() as c:
            if name == "sqlite":
                c.info["dps_lock"] = False
            with c.begin():
                for stmt in sql.split(";"):
                    body = "\n".join(ln for ln in stmt.splitlines() if not ln.strip().startswith("--")).strip()
                    if body and not body.upper().startswith("PRAGMA"):
                        c.execute(text(body))
        got = {t: {c["name"] for c in inspect(eng).get_columns(t)} for t in inspect(eng).get_table_names()}
        want = {t.name: {c.name for c in t.columns} for t in R.md.sorted_tables}
        assert got == want, name
        R.md.drop_all(eng)
        eng.dispose()


def test_sqlite_pragmas(tmp_path):
    rp = R.Repo(f"sqlite:///{(tmp_path / 'p.db').as_posix()}").init()
    with rp.eng.connect() as c:
        assert c.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
        assert c.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
        assert c.exec_driver_sql("PRAGMA busy_timeout").scalar() == 10000
        assert c.exec_driver_sql("PRAGMA synchronous").scalar() == 1  # NORMAL


def test_claim_new_then_restart_wipes_partial_rows(store):
    cts = _cts()
    a = store.claim(cts, "w1")
    assert a.mode == "NEW" and store.job(dps_job_id=a.dps_job_id)["status"] == "PARSING"
    b = store.claim(cts, "w2")  # the worker stopped before its results were committed
    assert b.mode == "RESTART" and b.dps_job_id == a.dps_job_id and b.lease_token != a.lease_token
    assert b.attempts == 2
    assert not store.heartbeat(a.dps_job_id, a.lease_token)  # the old lease is fenced off
    assert store.heartbeat(b.dps_job_id, b.lease_token)


def test_commit_is_atomic_and_fenced(store):
    cts = _cts()
    a = store.claim(cts, "w1")
    ev = _ev("k" * 32)
    fact = {"fact_id": str(uuid.uuid4()), "evidence_id": ev["evidence_id"], "dps_key": "k" * 32, "fact_index": 0,
            "category": "COVENANT", "cts_target": "INTERMEDIATE", "cts_item_json": {"name": "x"},
            "tier_resolved_by": "MINI_T1", "needs_check": False, "r_status": "R1_EXACT", "confidence": 1}  # fmt: skip
    out = [{"endpoint_kind": "INTERMEDIATE_COV", "batch_index": 0, "payload_json": {"cpId": "CP-1", "items": [1]}},
           {"endpoint_kind": "FINALIZE_JOB", "batch_index": 0, "payload_json": {"status": "COMPLETED"}}]
    stale = store.claim(cts, "w2")  # another worker took the job: the first one must not commit
    assert not store.commit_results(a.dps_job_id, a.lease_token, cts["job_id"], "CP-1", [ev], [fact], out)
    assert store.evidence(ev["evidence_id"]) is None
    assert store.commit_results(stale.dps_job_id, stale.lease_token, cts["job_id"], "CP-1", [ev], [fact], out)
    assert store.evidence(ev["evidence_id"]) == {"quote": "shall not exceed 3.75:1.00"}
    assert store.job(dps_job_id=a.dps_job_id)["status"] == "DELIVERING"
    assert [o["endpoint_kind"] for o in store.outbox(a.dps_job_id)] == ["INTERMEDIATE_COV", "FINALIZE_JOB"]


def test_delivering_resume_moves_outbox_to_new_lease_without_wipe(store):
    """chaos_stale_delivering_resume_without_reparse at the store level: the new owner gets every unacked row."""
    cts = _cts()
    a = store.claim(cts, "w1")
    ev = _ev("d" * 32)
    out = [{"endpoint_kind": "INTERMEDIATE_COV", "batch_index": i, "payload_json": {"i": i}} for i in range(3)]
    assert store.commit_results(a.dps_job_id, a.lease_token, cts["job_id"], "CP-1", [ev], [], out)
    first = store.outbox(a.dps_job_id)[0]
    assert store.outbox_mark(first["outbox_id"], a.lease_token, "ACKED", 200)
    b = store.claim(cts, "w2")
    assert b.mode == "DELIVER"
    assert store.stage(b.dps_job_id, b.lease_token, status="PARSING", pct=10)  # a beat with a stale step
    assert store.job(dps_job_id=b.dps_job_id)["status"] == "DELIVERING"  # never moved back
    rows = store.outbox(b.dps_job_id)
    assert [r["batch_index"] for r in rows] == [1, 2]
    assert {r["lease_token"] for r in rows} == {b.lease_token}
    assert store.evidence(ev["evidence_id"]) is not None  # evidence kept: CTS may already hold batch 0
    assert not store.outbox_mark(rows[0]["outbox_id"], a.lease_token, "ACKED", 200)  # old owner fenced
    assert store.outbox_mark(rows[0]["outbox_id"], b.lease_token, "ACKED", 200)
    assert store.finish(b.dps_job_id, b.lease_token, "COMPLETED", "Extracted 3 covenants (0 flagged)")
    assert store.job(dps_job_id=b.dps_job_id)["progress_pct"] == 100


def test_outbox_upsert_never_rewrites_an_acked_batch(store):
    cts = _cts()
    a = store.claim(cts, "w1")
    out = [{"endpoint_kind": "INTERMEDIATE_COV", "batch_index": 0, "payload_json": {"v": 1}}]
    store.commit_results(a.dps_job_id, a.lease_token, cts["job_id"], "CP-1", [], [], out)
    row = store.outbox(a.dps_job_id)[0]
    store.outbox_mark(row["outbox_id"], a.lease_token, "ACKED", 200)
    with store.tx(lock=True) as c:
        store._upsert_outbox(c, {"dps_job_id": a.dps_job_id, "cts_job_id": cts["job_id"], "cp_id": "CP-1",
                                 "lease_token": str(uuid.uuid4()), "endpoint_kind": "INTERMEDIATE_COV",
                                 "batch_index": 0, "payload_json": {"v": 2}})  # fmt: skip
        got = c.execute(R.dps_retry.select()).mappings().one()
    assert got["payload_json"] == {"v": 1} and got["state"] == "ACKED"


def test_rate_bucket_window_and_cooldown(store):
    assert store.try_reserve_bucket("azure:mini", 600, rpm=2, tpm=1000).granted
    d = store.try_reserve_bucket("azure:mini", 600, rpm=2, tpm=1000)
    assert not d.granted and 0 < d.wait_seconds <= 60  # 400 tokens left in this minute
    store.refund_bucket("azure:mini", 500)  # the first call used only 100
    assert store.try_reserve_bucket("azure:mini", 600, rpm=2, tpm=1000).granted
    assert not store.try_reserve_bucket("azure:mini", 1, rpm=2, tpm=1000).granted  # 2 requests a minute
    assert store.throttle_bucket("azure:mini", 30) == 1
    d = store.try_reserve_bucket("azure:mini", 1, rpm=1000, tpm=10**6)
    assert not d.granted and 29 < d.wait_seconds <= 30
    store.bucket_ok("azure:mini")
    assert store.bucket("azure:mini")["consecutive_429"] == 0


def test_rate_bucket_is_atomic_across_threads(store):
    granted = []
    barrier = threading.Barrier(16)

    def take():
        barrier.wait()
        if store.try_reserve_bucket("azure:race", 100, rpm=1000, tpm=1000).granted:
            granted.append(1)

    ts = [threading.Thread(target=take) for _ in range(16)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(granted) == 10  # exactly tpm / 100, never more


def test_auth_row_serialises_logins(store):
    logins = []
    barrier = threading.Barrier(8)

    def get_token():
        barrier.wait()
        with store.auth_row("cts") as (c, row):
            if not row["access_token_enc"]:
                logins.append(1)
                store.save_token(c, "cts", "enc-token", R.utcnow())

    ts = [threading.Thread(target=get_token) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(logins) == 1


def test_evidence_lookup_of_a_malformed_id_is_none(store):
    assert store.evidence("not-a-uuid") is None
    assert store.evidence(str(uuid.uuid4())) is None


def test_purge_terminal(store):
    cts = _cts()
    a = store.claim(cts, "w1")
    store.commit_results(a.dps_job_id, a.lease_token, cts["job_id"], "CP-1", [_ev("p" * 32)], [], [])
    store.finish(a.dps_job_id, a.lease_token, "COMPLETED")
    assert store.purge_terminal(-1) == 1
    assert store.job(dps_job_id=a.dps_job_id) is None


def test_get_repo_is_one_store_under_a_thread_race(tmp_path, monkeypatch):
    """Blast run 11 Dec 2026: four job slots built the store at once and hit "database is locked"."""
    monkeypatch.setenv("DPS_DB_DSN", f"sqlite:///{(tmp_path / 'race.db').as_posix()}")
    monkeypatch.setattr(R, "_REPO", None)
    got, errors = [], []
    barrier = threading.Barrier(8)

    def build():
        barrier.wait()
        try:
            got.append(R.get_repo())
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    ts = [threading.Thread(target=build) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors and len({id(r) for r in got}) == 1
    R.set_repo(None)


def test_engine_claim_under_concurrent_writers_never_hits_a_lock(tmp_path):
    """Blast run 11 Dec 2026: the engine claim (read, then write) failed with "database is locked" while other slots
    wrote. With the write lock taken first (BEGIN IMMEDIATE) concurrent claims wait instead of failing."""
    from dps.service import db

    eng = R.make_engine(f"sqlite:///{(tmp_path / 'engine.db').as_posix()}")
    db.md.create_all(eng)
    errors, barrier = [], threading.Barrier(8)

    def claim():
        barrier.wait()
        for _ in range(20):
            try:
                with eng.connect() as c:
                    c.info["dps_lock"] = True
                    with c.begin():
                        db.claim_next_job(c, "w")
                        c.exec_driver_sql("CREATE TABLE IF NOT EXISTS t (x)")
                        c.exec_driver_sql("INSERT INTO t VALUES (1)")
            except Exception as e:  # noqa: BLE001
                errors.append(e)

    ts = [threading.Thread(target=claim) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors
