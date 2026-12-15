"""DPS in the CTS flow (CTS developer's contract, 8 Dec 2026; meetings and API mail of 9-10 Dec 2026; DPS V3 spec
sections 2, 5, 6.1 and 12.1): DPS has no tables in the CTS database.

    Core inserts cov_document_job (status PENDING)  ->  this bridge claims it (IN_PROGRESS, '0% - Claimed')  ->
    the ledger claim in DPS's own store mints a lease (NEW, RESTART, or DELIVER when the results are already
    committed)  ->  reads the file at document_location (SHA-256 checked against cov_document_job.doc_sha256, else
    cov_document_upload.sha256; no fingerprint = ERROR)  ->  runs
    the DPS engine  ->  groups the findings into covenants  ->  ONE transaction in DPS's store: evidence
    (cov_dps_evidence), facts (cov_dps_fact) and every outbox row (dps_retry), status DELIVERING  ->  the outbox is
    sent in order: POST /api/v1/document-jobs/{jobId}/intermediate-covenants in batches of DPS_CTS_BATCH (50), the
    staging values, then the final status: COMPLETED only after every batch is confirmed, else ERROR with one line.

What DPS touches in CTS (`CTS_DB_URL`): reads `cov_document_job` (its `doc_sha256`; `cov_document_upload.sha256` on
older CTS builds);
updates only `cov_document_job.status`, `updated_at` and `error_message` (when the column exists). While a job is
IN_PROGRESS, error_message carries the progress ("40% - Extracting"); the UI shows it on refresh. Every
update is fenced on the `updated_at` value this worker wrote last, so two workers never both own a job. The gateway
(`CTS_API_BASE`) receives the saves; DPS logs in with `CTS_API_USER` / `CTS_API_PASSWORD` (POST /api/v1/auth/login):
one login for every DPS process, the token kept encrypted in the store (`CTS_API_TOKEN`: a fixed token instead, for a
gateway without login). One endpoint is OUR PROPOSAL (the architect agreed to it, A2; spec pending, O8): the
monitoring figures, POST /document-jobs/{jobId}/staging-values. `CTS_PROPOSED_APIS=0` turns it off; a 404/405/501
means "not there yet": DPS goes on and says so in the job's message. DPS reads no approved covenants from CTS
(meetings 9-10 Dec 2026: "DPS only extracts").

Status the bridge picks up: NULL or PENDING (A2), or IN_PROGRESS untouched for STALE_S (its worker stopped), highest
priority first: SINGLE (interactive) before BULK (a bulk upload), both ageing with the wait (spec 6.1). On a failure
(review 9 Dec 2026):
- the user's to fix (unknown type, missing or changed file, a file type DPS does not read, a document DPS refuses,
  CTS refusing a call with 400/404/409/422): ERROR at once, with one short sentence;
- the gateway down, 5xx, 429, a network error, or a 2xx that does not match what was sent: the job stays IN_PROGRESS
  and is retried after RETRY_DELAYS_S (10, 20, 40 seconds; DPS_RETRY_DELAYS_S); after the last one it is ERROR and
  the undelivered outbox rows are DEAD_LETTER (meeting 10 Dec 2026). These never count as attempts. A job released
  after its results were committed stays DELIVERING: whoever takes it next only delivers (no parse, no model call);
- 401/403 (DPS's token): no attempt is burnt, the job is released and run_forever pauses AUTH_PAUSE_S;
- an engine hiccup: counted, retried after the same growing delay, ERROR after MAX_ATTEMPTS.
Retry times, attempts, the outbox and the token are in DPS's store (`DPS_DB_DSN`: PostgreSQL for several hosts, or one
SQLite file in `DPS_WORK_DIR`), never in CTS.

Run: `python -m dps.cts.bridge` (DPS_JOB_SLOTS jobs at once per process; run more processes for more throughput).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import re
import shutil
import socket
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import Column, DateTime, MetaData, String, Table, create_engine, select, text
from sqlalchemy.exc import OperationalError

from dps.cts.client import (  # noqa: F401 - re-exported for callers and tests
    AUTH_PAUSE_S,
    GENERIC_MESSAGE,
    MESSAGE_MAX,
    MISSING,
    NOT_AVAILABLE,
    TOKEN_MARGIN_S,
    CtsApi,
    CtsError,
    Fail,
    GatewayAuth,
    Lost,
    SaveIncomplete,
    _decrypt,
    _encrypt,
    _expiry,
    _fernet,
    _proposed,
    _user_message,
    sanitize_error,
    work_dir,
)
from dps.cts.payload import (  # noqa: F401 - the payload lives in cts_payload; re-exported for callers
    CAP_LIST,
    CLEAN,
    CRON,
    FREQUENCY,
    NS,
    _blockers,
    _covenant_key,
    _exact,
    _iso,
    _section,
    _unread_pages,
    check,
    covenant_items,
    covenant_mark,
    covenant_rows,
    job_notes,
    precheck_items,
    redline_rows,
    staging_items,
)
from dps.observability import telemetry, tracing
from dps.service import rate_limit
from dps.service.repo import get_repo, utcnow

log = logging.getLogger("dps.bridge")

STALE_S = int(os.environ.get("DPS_STALE_S") or 300)  # IN_PROGRESS job untouched this long is taken over
HEARTBEAT_S = int(os.environ.get("DPS_HEARTBEAT_S") or 30)
MAX_ATTEMPTS = int(os.environ.get("DPS_MAX_ATTEMPTS") or 3)
# items per POST, covenants and figures alike (B13/B16, confirmed 13 Dec 2026: at most 50); a setting can only lower it
BATCH = max(1, min(int(os.environ.get("DPS_CTS_BATCH") or 50), 50))
TS = "%Y-%m-%d %H:%M:%S"
NEW = ("PENDING",)  # with NULL: a job Core created and nobody picked (D1: Core writes PENDING)
# type_of_job (any case) -> DPS workflow; monitoring (assessment) is a certificate or statements (workflow_of). The
# exact CTS values are question O5: "assessment" is accepted as monitoring until it is answered.
TYPES = {"onboarding": "onboarding", "amendment": "amendment", "monitoring": "monitoring", "assessment": "monitoring"}
TERMINAL = {"approvable", "review_ready", "incomplete", "failed_source", "failed_retry", "cancelled", "withdrawn"}
# wait before the n-th retry of a job; after the last one a gateway failure is ERROR
RETRY_DELAYS_S = tuple(int(x) for x in (os.environ.get("DPS_RETRY_DELAYS_S") or "10,20,40").split(",") if x.strip())
SUPPORTED = (".pdf", ".docx", ".xlsx", ".csv")  # what api.submit reads (Stage 3 native formats)
# DPS engine stage -> (percent, stage) shown while the job is IN_PROGRESS as "NN% - stage" (V3 spec 2.1; O4: fixed
# steps, never invented; short step words, owner 13 Dec 2026), and the ledger status of cov_dps_job at that step
# (spec 5)
PROGRESS = {
    "started": (10, "Started"),
    "queued": (20, "Reading"),
    "extracting": (40, "Extracting"),
    "reconciling": (70, "Checking"),
    "saving": (90, "Saving"),
}
LEDGER_STATUS = {"started": "PARSING", "queued": "PARSING", "extracting": "EXTRACTING", "reconciling": "VERIFYING"}
JOB_SLOTS = int(os.environ.get("DPS_JOB_SLOTS") or 1)  # jobs one bridge process runs at once
RESERVED_SLOTS = int(os.environ.get("DPS_SINGLE_RESERVED_SLOTS") or 1)  # of those, kept for interactive uploads
BULK_THRESHOLD_DOCS = int(os.environ.get("DPS_BULK_THRESHOLD_DOCS") or 4)  # same cp_id within 60 s: a bulk upload
BULK_TOTAL_PENDING = 8
KEEP_ERROR_WORKDIR_HOURS = float(os.environ.get("DPS_KEEP_ERROR_WORKDIR_HOURS") or 24)


def _utcnow() -> datetime:
    """UTC now without a time zone (the job table's DATETIME has none); datetime.utcnow() is deprecated."""
    return datetime.now(UTC).replace(tzinfo=None)


def _ts(dt: datetime | None = None) -> str:
    return (dt or _utcnow()).strftime(TS)


def _ts_text(v) -> str:
    """updated_at as DPS wrote it (SQLite answers text, MySQL a datetime)."""
    return v.strftime(TS) if isinstance(v, datetime) else str(v)


# UTC now in the stored updated_at format (TS), asked of the CTS database itself, so every host takes over and fences
# on one clock (hosts' own clocks may differ by minutes).
# No "%" in these: a format-paramstyle driver (pymysql) would read it as a placeholder.
_DB_NOW = {
    "sqlite": "SELECT datetime('now')",  # UTC, 'YYYY-MM-DD HH:MM:SS' (the TS format)
    "mysql": "SELECT UTC_TIMESTAMP()",  # DATETIME, whole seconds
    "mariadb": "SELECT UTC_TIMESTAMP()",
    "postgresql": "SELECT CAST(timezone('UTC', now()) AS timestamp(0))",
}


def _db_now(c) -> datetime:
    """The database's UTC now (whole seconds, no time zone); the host's clock only for a dialect not listed."""
    q = _DB_NOW.get(c.dialect.name)
    if q is None:
        log.warning("no database clock for dialect %s; using this host's clock", c.dialect.name)
        return _utcnow().replace(microsecond=0)
    v = c.exec_driver_sql(q).scalar()
    return v.replace(microsecond=0, tzinfo=None) if isinstance(v, datetime) else datetime.fromisoformat(str(v)[:19])


# CTS HTTP client & token vault live in dps.cts.client (re-exported above).


# ---------- cov_document_job ----------


def _has_column(cts, table: str, column: str) -> bool:
    try:
        with cts.connect() as c:
            c.execute(text(f"SELECT {column} FROM {table} LIMIT 0"))  # noqa: S608 - constants
        return True
    except Exception:  # noqa: BLE001
        return False


def _retries() -> tuple[list[str], dict[str, str]]:
    """(waiting, due): jobs released for a retry whose retry time is still ahead, and those due, with the updated_at
    this host left on them (a due job is taken back only while nobody else has touched it). Kept in the store
    (cov_dps_job.metrics_json), so every DPS process sees the same retry times."""
    now = _ts()
    waiting, due = [], {}
    for jid, m in get_repo().released():
        nb = m.get("not_before")
        if not nb:
            continue
        if nb > now:
            waiting.append(jid)
        else:
            due[jid] = m.get("fence")
    return waiting, due


_COLS = "job_id, doc_id, document_location, cp_id, status, type_of_job, created_at, updated_at"


def _lane(r, pending: list, now: datetime, recent: list | None = None) -> tuple[str, int]:
    """(lane, priority) of a waiting job (spec 6.1). BULK: at least DPS_BULK_THRESHOLD_DOCS jobs of the same cp_id
    created within 60 s of each other, or a backlog of BULK_TOTAL_PENDING jobs of which this cp_id has two or more.
    Spec fix (11 Dec 2026): the spec's 'any 8 pending jobs make every job BULK' would also put a lone interactive
    upload made during a bulk upload in the slow lane, against its own interactive-latency gate; a cp_id with a single
    waiting job stays SINGLE. Priority ages with the wait: SINGLE 1000 + 50 per 30 s, BULK 100 + 1 per 60 s."""
    created = _naive(r["created_at"])
    same = [p for p in pending if p["cp_id"] == r["cp_id"]]
    # the burst counts every job of the upload, claimed or not: judged from waiting jobs only, the last jobs of a
    # 20-document bulk upload became SINGLE once the others were claimed (blast run 11 Dec 2026)
    burst = sum(
        1
        for p in (recent if recent is not None else pending)
        if p["cp_id"] == r["cp_id"] and abs((_naive(p["created_at"]) - created).total_seconds()) <= 60
    )
    bulk = burst >= BULK_THRESHOLD_DOCS or (len(pending) >= BULK_TOTAL_PENDING and len(same) >= 2)
    wait = max(0.0, (now - created).total_seconds())
    if bulk:
        return "BULK", 100 + int(wait // 60)
    return "SINGLE", 1000 + int(wait // 30) * 50


def _naive(v) -> datetime:
    """A CTS timestamp (DATETIME, or text in the fake) as naive UTC."""
    if isinstance(v, datetime):
        return v.replace(tzinfo=None)
    return datetime.fromisoformat(str(v)[:19])


def claim(cts, allow_bulk: bool = True) -> dict | None:
    """The waiting job with the highest priority (spec 6.1): a new job (status NULL or PENDING), an IN_PROGRESS job
    nobody touched for STALE_S, or a job released here whose retry time has come (RETRY: 500 + 25 per 30 s). The CTS
    claim is a conditional update on the status and updated_at just read, so two workers never both win; then the
    store's ledger claim mints this attempt's lease and says how it starts (repo.Repo.claim: NEW, RESTART, DELIVER).
    allow_bulk=False skips BULK jobs (a slot kept for interactive uploads)."""
    while True:
        waiting, due = _retries()
        has_error_column = _has_column(cts, "cov_document_job", "error_message")
        with cts.begin() as c:
            now = _db_now(c)
            stale = _ts(now - timedelta(seconds=STALE_S))
            where = "(status IS NULL OR status IN :new OR (status = 'IN_PROGRESS' AND updated_at < :stale))"
            q = text(f"SELECT {_COLS} FROM cov_document_job WHERE {where}"  # noqa: S608 - constants
                     + (" AND job_id NOT IN :waiting" if waiting else "")
                     + " ORDER BY created_at LIMIT 500")  # fmt: skip
            q = q.bindparams(_expanding("new"), *([_expanding("waiting")] if waiting else []))
            rows = list(c.execute(q, {"new": list(NEW), "stale": stale, "waiting": waiting}).mappings())
            pending = [r for r in rows if r["status"] in (None, *NEW)]
            since = _ts(now - timedelta(hours=6))
            recent = list(c.execute(text("SELECT cp_id, created_at FROM cov_document_job WHERE created_at >= :since"
                                         " LIMIT 5000"), {"since": since}).mappings())  # fmt: skip
            ranked = []
            for r in rows:
                lane, prio = _lane(r, pending, now, recent)
                ranked.append((r, lane, prio))
            if due:
                back = text(f"SELECT {_COLS} FROM cov_document_job WHERE status = 'IN_PROGRESS'"  # noqa: S608
                            " AND job_id IN :due").bindparams(_expanding("due"))  # fmt: skip
                for r in c.execute(back, {"due": list(due)}).mappings():
                    if _ts_text(r["updated_at"]) == due.get(str(r["job_id"])):
                        wait = max(0.0, (now - _naive(r["created_at"])).total_seconds())
                        # RETRY priority, but the job's own lane: a retried bulk job never takes a slot kept for
                        # interactive uploads (blast run 11 Dec 2026: interactive waits of 21-23 s)
                        ranked.append((r, _lane(r, pending, now, recent)[0], 500 + int(wait // 30) * 25))
            ranked = [x for x in ranked if allow_bulk or x[1] != "BULK"]
            if not ranked:
                return None
            r, lane, prio = max(ranked, key=lambda x: (x[2], -_naive(x[0]["created_at"]).timestamp()))
            mine = _ts(now)
            sets = "status = 'IN_PROGRESS', updated_at = :now" + (", error_message = :m" if has_error_column else "")
            n = c.execute(
                text(
                    f"UPDATE cov_document_job SET {sets} WHERE job_id = :id"  # noqa: S608 - constants
                    " AND (status = :s OR (status IS NULL AND :s IS NULL))"
                    " AND (updated_at = :u OR (updated_at IS NULL AND :u IS NULL))"
                ),
                {"now": mine, "id": r["job_id"], "s": r["status"], "u": r["updated_at"], "m": "0% - Claimed"},
            ).rowcount
        if n != 1:
            return None  # another worker claimed it first
        job = {**dict(r), "row_id": r["job_id"], "fence": mine, "lock": threading.Lock(), "lane": lane,
               "priority": prio, "has_error_column": has_error_column, "progress": "started"}  # fmt: skip
        for k in ("job_id", "doc_id", "cp_id"):  # ids are text from here on, whatever type CTS keeps them in
            job[k] = None if job[k] is None else str(job[k])
        path = Path(str(job.get("document_location") or ""))
        size = path.stat().st_size if path.is_file() else 0
        led = get_repo().claim({**job, "file_size_bytes": size}, _owner(), lease_s=STALE_S)
        job.update(ledger_id=led.dps_job_id, lease=led.lease_token, mode=led.mode, attempt=led.attempts)
        if led.mode == "DELIVER":
            job["progress"] = "saving"  # the results are committed: the user sees "90% - Saving" at once
        if job["attempt"] > MAX_ATTEMPTS:
            _finish(cts, job, "ERROR", f"DPS stopped {MAX_ATTEMPTS} times on this document; please upload it again")
            continue
        return job


def _owner() -> str:
    return f"bridge-{socket.gethostname()}-{os.getpid()}-{threading.get_ident()}"[:128]


def _expanding(name: str):
    from sqlalchemy import bindparam

    return bindparam(name, expanding=True)


def _fenced(cts, job: dict, sets: str, params: dict) -> bool:
    """One update of this job, only while this worker owns it (updated_at is still the value it wrote last)."""
    with job["lock"]:
        with cts.begin() as c:
            now = _ts(_db_now(c))
            n = c.execute(
                text(
                    f"UPDATE cov_document_job SET {sets}, updated_at = :now WHERE job_id = :id AND updated_at = :mine"
                    " AND status = 'IN_PROGRESS'"
                ),  # fmt: skip
                {**params, "now": now, "id": job["row_id"], "mine": job["fence"]},
            ).rowcount
        if n == 1:
            job["fence"] = now
        return n == 1


def _finish(cts, job: dict, status: str, message: str | None) -> bool:
    """The CTS job's terminal status (only by the owner), then the ledger's."""
    log.info("CTS bridge: %s", f"wrote the final result to cov_document_job (job {job['job_id']}):")  # fmt: skip
    if status == "ERROR":
        log.error("job %s: %s", job["job_id"], message)  # the full reason is always in DPS's log (A3)
    message = sanitize_error(message)  # the user reads one line, never a traceback, a path or a token
    if job.setdefault("has_error_column", _has_column(cts, "cov_document_job", "error_message")):
        ok = _fenced(cts, job, "status = :s, error_message = :m", {"s": status, "m": message})
    else:
        ok = _fenced(cts, job, "status = :s", {"s": status})
    if ok and job.get("ledger_id"):
        r = get_repo()
        if status == "ERROR":
            telemetry.dead_letters(r.dead_letter(job["ledger_id"], job["lease"], message or status))
        r.finish(job["ledger_id"], job["lease"], status, message,
                 error_code=(message or "").split(":")[0][:48] if status == "ERROR" else None)  # fmt: skip
        if status == "COMPLETED":
            _clean_workdir(job)
            _deal_graph(job)
    return ok


def _deal_graph(job: dict) -> None:
    """Wave 2 (DPS_ENABLE_OKF_EXPORT, default off): rebuild the cp_id's OKF deal graph in DPS's own store. The job is
    already COMPLETED in CTS; a failure here is logged and never changes that."""
    from dps.export import okf_graph

    if not okf_graph.enabled():
        return
    try:
        okf_graph.recompute(get_repo(), job.get("cp_id") or "", job["ledger_id"])
    except Exception:  # noqa: BLE001 - the deal graph is a read-only view; the job's outcome stands
        log.warning("job %s: OKF deal graph not rebuilt", job["job_id"], exc_info=True)


def _clean_workdir(job: dict) -> None:
    """A COMPLETED job's engine folder goes at once (spec 4.2: evidence never reads it); ERROR folders are kept for
    DPS_KEEP_ERROR_WORKDIR_HOURS (sweep_workdirs). DPS_KEEP_WORKDIR=1 keeps every folder (debugging)."""
    if os.environ.get("DPS_KEEP_WORKDIR") == "1" or not job.get("dps_job_id"):
        return
    shutil.rmtree(work_dir() / "jobs" / str(job["dps_job_id"]), ignore_errors=True)


def sweep_workdirs() -> int:
    """Engine folders older than DPS_KEEP_ERROR_WORKDIR_HOURS go (ERROR jobs keep theirs that long for diagnosis)."""
    if os.environ.get("DPS_KEEP_WORKDIR") == "1":
        return 0
    root, n = work_dir() / "jobs", 0
    cutoff = time.time() - KEEP_ERROR_WORKDIR_HOURS * 3600
    for d in root.glob("*") if root.is_dir() else []:
        if d.is_dir() and d.stat().st_mtime < cutoff:
            shutil.rmtree(d, ignore_errors=True)
            n += 1
    return n


def _stop_beat(job: dict) -> None:
    if job.get("stop"):
        job["stop"].set()
    if job.get("beat"):
        job["beat"].join(timeout=10)


def _release(job: dict, counted: bool, delay: float | None = None) -> float:
    """Give the job back for a later retry: it stays IN_PROGRESS (the user's view is unchanged) and CTS is not written.
    The retry time is kept in the store (cov_dps_job.metrics_json): this host skips the job until then; any other host
    takes it once it is STALE_S old. A DELIVERING job stays DELIVERING, so the next owner only delivers. A failure that
    is not the document's (gateway, network, token) does not count as an attempt. Returns the delay in seconds."""
    _stop_beat(job)  # no beat after this: the updated_at kept here stays the job's
    with job["lock"]:
        fence = job["fence"]
    r = get_repo()
    m = dict((r.job(dps_job_id=job["ledger_id"]) or {}).get("metrics_json") or {})
    if not counted:
        m["attempts"] = max(0, int(m.get("attempts", 1)) - 1)
    n = int(m.get("retry_n", 0)) + 1
    wait = RETRY_DELAYS_S[min(n, len(RETRY_DELAYS_S)) - 1] if delay is None else delay
    m.update(retry_n=n, not_before=_ts(_utcnow() + timedelta(seconds=wait)), fence=fence)
    r.release(job["ledger_id"], job["lease"], m)
    log.warning("job %s: retry %d in %s s", job["job_id"], n, wait)
    return wait


def _retries_used(job: dict) -> int:
    """How often this job was released for a retry (store)."""
    m = (get_repo().job(dps_job_id=job["ledger_id"]) or {}).get("metrics_json") or {}
    return int(m.get("retry_n", 0))


def _cancel_dps(job: dict) -> None:
    """Cancel this attempt's DPS engine job (when it is known): the worker's cancel watch then stops it. A job already
    finished, or one the API does not cancel (reconciling: only the parser's timeout ends it), is left as it is."""
    jid = job.get("dps_job_id")
    if not jid:
        return  # not submitted yet: run_engine sees `lost` before it starts
    from dps.service import api

    try:
        api.cancel(jid)
        log.warning("job %s was lost; DPS job %s cancelled", job["job_id"], jid)
    except Exception as e:  # noqa: BLE001 - 409 (not queued or running) and the like
        log.warning("job %s was lost; DPS job %s not cancelled (%s)", job["job_id"], jid, e)


def _heartbeat(cts, job: dict) -> tuple[threading.Event, threading.Event]:
    """(stop, lost): every HEARTBEAT_S the CTS row's updated_at (with the progress line) AND the ledger lease are
    renewed (spec 5.1 item 2); `lost` is set as soon as either is owned by someone else, and the engine job stops."""
    stop, lost = threading.Event(), threading.Event()

    def beat():
        while not stop.wait(HEARTBEAT_S):
            try:
                if not _beat(cts, job):
                    lost.set()
                    _cancel_dps(job)  # stop the engine now, not when its run (model, parser) ends
                    return
            except Exception:  # noqa: BLE001 - a missed beat is retried; STALE_S is ten beats
                log.warning("heartbeat failed for job %s", job["job_id"], exc_info=True)

    try:
        _beat(cts, job)  # the first progress line at once, not after HEARTBEAT_S
    except Exception:  # noqa: BLE001 - the beat thread tries again
        log.warning("first heartbeat failed for job %s", job["job_id"], exc_info=True)
    t = threading.Thread(target=beat, daemon=True, name=f"cts-beat-{job['job_id'][:8]}")
    job["stop"], job["beat"] = stop, t
    t.start()
    return stop, lost


def _step(job: dict) -> str:
    step = job.get("progress") or "started"
    if step == "queued" and job.get("dps_job_id"):
        try:
            from dps.service import api, db

            J = db.cov_dps_job
            with api.ENG.connect() as c:
                row = c.execute(J.select().where(J.c.id == job["dps_job_id"])).mappings().first()
            if row and row["stage"] in PROGRESS:
                step = row["stage"]
        except Exception as exc:  # noqa: BLE001 - progress is a courtesy, never a failure
            log.debug("progress lookup skipped: %s", type(exc).__name__)
    return step if step in PROGRESS else "started"


def progress_text(job: dict) -> str:
    """'NN% - stage' from the bridge step, or while the engine runs, from the DPS engine job's stage."""
    pct, label = PROGRESS[_step(job)]
    return f"{pct}% - {label}"


def _beat(cts, job: dict) -> bool:
    """One heartbeat: the CTS row (updated_at, and the progress in error_message when the column exists) and the
    ledger row (lease, status, percent). False once this worker no longer owns either."""
    if job.get("has_error_column"):
        ok = _fenced(cts, job, "status = 'IN_PROGRESS', error_message = :m", {"m": progress_text(job)})
    else:
        ok = _fenced(cts, job, "status = 'IN_PROGRESS'", {})
    if ok and job.get("ledger_id"):
        step = _step(job)
        pct, label = PROGRESS[step]
        ok = get_repo().stage(job["ledger_id"], job["lease"], status=LEDGER_STATUS.get(step), pct=pct, detail=label,
                              lease_expires_at=utcnow() + timedelta(seconds=STALE_S))  # fmt: skip
    return ok


# ---------- the engine on its private scratch database ----------


def _engine_modules():
    """api, db, worker bound to DPS's own unified store (DPS_DB_DSN; never a CTS database): the engine's working
    tables live beside the ledger, evidence and outbox (spec 4: one store)."""
    from dps.service.repo import default_dsn

    os.environ["DPS_DB_URL"] = default_dsn()
    from dps.service import api, db, worker

    return api, db, worker


def workflow_of(job: dict, path: Path) -> str:
    """type_of_job -> DPS workflow. Monitoring is a certificate or financial statements: DPS tells them apart (R4)."""
    t = TYPES[(job["type_of_job"] or "").strip().lower()]
    if t != "monitoring":
        return t
    if path.suffix.lower() == ".csv":
        return "financials"
    from dps.extraction import certificate, fast_pass, financials
    from dps.parsing import ocr_certificate

    try:
        pages = fast_pass.read(str(path))
    except Exception as e:  # noqa: BLE001 - a file that cannot be opened is the user's to fix, not a hiccup
        raise Fail(f"the document could not be opened ({type(e).__name__}); please upload a readable copy") from None
    if certificate.looks_like_certificate(pages):
        return "certificate"
    if not any(financials.statement_pages(pages).values()):
        if certificate.looks_like_covenant_report(pages):
            return "certificate"
        head = pages[: min(len(pages), 30)]
        if path.suffix.lower() == ".pdf" and any(
            p.kind == "SCANNED" or getattr(p, "quality", None) == "TEXT_SUSPECT" for p in head
        ):
            try:
                triage_pages = ocr_certificate.read_scanned(str(path), head, include_suspect=True) + pages[len(head) :]
                if certificate.looks_like_certificate(triage_pages) or (
                    not any(financials.statement_pages(triage_pages).values())
                    and certificate.looks_like_covenant_report(triage_pages)
                ):
                    return "certificate"
            except Exception as e:  # noqa: BLE001 - falls back cleanly if triage OCR fails
                log.warning("monitoring OCR triage skipped for %s: %s", path.name, type(e).__name__)
    return "financials"


_SUBMIT_LOCK = threading.Lock()


def run_engine(job: dict, workflow: str, path: Path, sha256: str,
               lost: threading.Event) -> dict:  # fmt: skip
    """Submit and process one DPS job on the scratch database; returns the finished DPS job row and its facts. Only
    this DPS job is run (never another one queued there); once the CTS job is lost, the DPS job is cancelled."""
    from fastapi import HTTPException

    api, db, worker = _engine_modules()
    job_in = api.JobIn(
        workflow=workflow,
        document_version_id=str(job["doc_id"])[:36],
        sha256=sha256,
        file_path=str(path),
        idempotency_key=f"cts:{job['job_id']}:{job['attempt']}"[:128],
        cp_id=job["cp_id"],
    )
    log.info("CTS bridge: %s", "handed the document to the DPS engine (its own job queue in the DPS store); the full "
                                "payload:")  # fmt: skip
    key = api.answer_key(job_in) if _answer_cache_on() else None
    reused = _cached_answer(api, db, key) if key else None
    if reused:  # the same file again (same bytes, code, parser, model, CP): the same answer, the same dpsKeys
        job["dps_job_id"] = reused["job"]["id"]
        log.info("job %s: reusing the finished answer of DPS job %s (same file)", job["job_id"], reused["job"]["id"])
        return {**reused, "reused": True}
    try:
        with _SUBMIT_LOCK:
            if not os.environ.get("DPS_ALLOWED_INPUT_ROOTS"):
                os.environ["DPS_DOC_ROOT"] = str(path.parent)
            resp = api.submit(job_in)
    except HTTPException as e:  # DPS refuses the document itself: the user's to fix, never a retry
        if 400 <= e.status_code < 500:
            raise Fail(f"DPS did not accept this document: {e.detail}") from None
        raise
    jid = (resp if isinstance(resp, dict) else json.loads(resp.body))["id"]
    job["dps_job_id"] = jid  # the heartbeat cancels it at once if the CTS job is lost
    job["progress"] = "queued"
    J, F = db.cov_dps_job, db.cov_dps_fact
    wid = f"bridge-{socket.gethostname()}-{os.getpid()}"[:64]
    while True:  # this process runs one job at a time: claim until this DPS job is finished
        if lost.is_set():
            try:
                api.cancel(jid)  # the CTS job has a new owner: this attempt's DPS job stops
            except HTTPException:
                pass  # already finished
            raise Lost(job["job_id"])
        with api.ENG.connect() as c:
            row = c.execute(J.select().where(J.c.id == jid)).mappings().one()
        if row["state"] in TERMINAL and not (row["state"] == "review_ready" and row["stage"] == "reconciling"):
            break
        try:
            with api.ENG.connect() as c:
                c.info["dps_lock"] = True  # BEGIN IMMEDIATE: the claim reads then writes (blast run: SQLite refused
                with c.begin():  # the read-to-write upgrade with "database is locked" and failed the job)
                    claimed = db.claim_next_job(c, wid, job_id=jid)
        except OperationalError as e:
            if "locked" not in str(e):
                raise
            claimed = None  # another slot holds the write lock this instant: poll again
        if claimed:
            worker.process(api.ENG, claimed, wid)
        else:
            time.sleep(1)  # a crashed earlier attempt still holds its lease (db.LEASE_SECONDS)
    with api.ENG.connect() as c:
        facts = [
            dict(f)
            for f in c.execute(
                F.select().where(F.c.job_id == jid, F.c.revision == row["result_revision"]).order_by(F.c.item_key)
            ).mappings()
        ]
    if key and row["state"] in REUSABLE:
        _remember_answer(api, key, jid)
    return {"job": dict(row), "facts": facts}


REUSABLE = ("approvable", "review_ready")  # finished, usable answers (a failed or partial one is never reused)
_ANSWER_MD = MetaData()
dps_answer_cache = Table(
    "dps_answer_cache", _ANSWER_MD,
    Column("answer_key", String(64), primary_key=True),
    Column("dps_job_id", String(36), nullable=False),
    Column("created_at", DateTime, nullable=False),
)  # fmt: skip


def _answer_cache_on() -> bool:
    """DPS_ANSWER_CACHE=0 turns off the reuse of a finished answer for the same file (on by default)."""
    return (os.environ.get("DPS_ANSWER_CACHE") or "1").strip() != "0"


def _cached_answer(api, db, key: str) -> dict | None:
    """The finished answer stored for this key (its DPS job row and facts), or None."""
    try:
        _ANSWER_MD.create_all(api.ENG, checkfirst=True)
        J, F = db.cov_dps_job, db.cov_dps_fact
        with api.ENG.connect() as c:
            jid = c.execute(select(dps_answer_cache.c.dps_job_id).where(dps_answer_cache.c.answer_key == key)).scalar()
            row = c.execute(J.select().where(J.c.id == jid)).mappings().first() if jid else None
            if not row or row["state"] not in REUSABLE:
                return None
            if not row["result_uri"] or not Path(str(row["result_uri"])).is_dir():
                return None  # its work folder was swept: definitions and page assets are gone, so run again
            facts = [dict(f) for f in c.execute(F.select().where(F.c.job_id == jid, F.c.revision ==
                                                row["result_revision"]).order_by(F.c.item_key)).mappings()]  # fmt: skip
        return {"job": dict(row), "facts": facts}
    except Exception:  # noqa: BLE001 - no cache: the engine runs as usual
        log.warning("answer cache not readable", exc_info=True)
        return None


def _remember_answer(api, key: str, dps_job_id: str) -> None:
    try:
        _ANSWER_MD.create_all(api.ENG, checkfirst=True)
        with api.ENG.begin() as c:
            if not c.execute(select(dps_answer_cache.c.answer_key).where(dps_answer_cache.c.answer_key == key)).first():
                c.execute(dps_answer_cache.insert().values(answer_key=key, dps_job_id=dps_job_id, created_at=utcnow()))
    except Exception:  # noqa: BLE001 - a lost cache entry only means the next upload runs the engine again
        log.warning("answer cache not written", exc_info=True)


# ---------- what is saved in CTS ----------


def _outcome(dps_job: dict, n_saved: int) -> tuple[str, str]:
    """(cov_document_job status, message or lead). ERROR: the reason. COMPLETED: a lead the final message starts with
    (empty, or why not every check finished; the reasons are on the covenants marked 'needs check')."""
    state = dps_job["state"]
    if state in ("failed_source", "cancelled", "withdrawn"):
        return "ERROR", f"DPS could not read this document ({dps_job.get('error_code') or state}); please check it"
    has_gap = state == "incomplete" or any(
        b.removeprefix("text:").startswith(("COUNT_CHECK_GAPS", "LEDGER_UNEXPLAINED", "SCHEDULE_ROWS_NOT_PAIRED"))
        for b in _blockers(dps_job)
    )
    unread = sorted(_unread_pages(_blockers(dps_job)))
    pages = (
        f"page{'s' if len(unread) > 1 else ''} {', '.join(map(str, unread[:10]))}"
        + (" …" if len(unread) > 10 else "")
        + " could not be read; "
        if unread
        else ""
    )  # Architect point 2: the unread pages are named in the job message, not only on the covenants
    return "COMPLETED", pages + ("DPS could not finish every check; " if has_gap else "")


def final_message(lead: str | None, notes: list) -> str | None:
    """The job's one-line result (NEW-BUGS 16): the summary first, then the notes grouped by kind (a note repeated for
    several clauses is shown once with its count), cut at a word boundary within the column's limit, never mid-word.
    The full notes stay on the rows (evidence) and in DPS's log."""
    groups: dict[str, list[str]] = {}
    for n in notes:
        if n:
            groups.setdefault(str(n).split(":", 1)[0].strip(), []).append(str(n))
    parts = [lead] if lead else []
    for kind, items in groups.items():
        if len(items) > 1:
            parts.append(f"{kind} (x{len(items)})")
        else:
            one = items[0]
            parts.append(one if len(one) <= 90 else one[:89].rsplit(" ", 1)[0].rstrip(" ;,") + "…")
    text = "; ".join(parts)
    if len(text) <= MESSAGE_MAX:
        return text or None
    cut = text[: MESSAGE_MAX - 1].rsplit(" ", 1)[0].rstrip(" ;,")
    return cut + "…"


def max_unread_share() -> float:
    """Architect point 2: more than this share of a document's pages unreadable ends the job ERROR (default 20%)."""
    try:
        v = float(os.environ.get("DPS_MAX_UNREAD_PAGE_SHARE") or 0.20)
    except ValueError:
        return 0.20
    return min(max(v, 0.0), 1.0)


def unread_limit(dps_job: dict, facts: list[dict], total_pages: int) -> str | None:
    """Architect point 2 (standard document-processing practice): a few unreadable pages keep the job COMPLETED with
    those pages named; too many (more than DPS_MAX_UNREAD_PAGE_SHARE of the pages), or an unreadable page inside the
    pages that hold the financial covenants, end it ERROR with a message the user can act on. None = within limits."""
    unread = sorted(_unread_pages(_blockers(dps_job)))
    if not unread:
        return None
    if total_pages and len(unread) > max_unread_share() * total_pages:
        return (f"Scan quality too low: {len(unread)} of {total_pages} pages could not be read; "
                "please upload a better copy")  # fmt: skip
    fin = sorted({int(f["page_no"]) for f in facts if f.get("category") == "financial" and f.get("page_no")})
    hit = [p for p in unread if fin and fin[0] <= p <= fin[-1]]
    if hit:
        return (f"Page {hit[0]} (inside the financial covenants, pages {fin[0]}-{fin[-1]}) could not be read; "
                "please upload a better copy")  # fmt: skip
    return None


def nothing_found(workflow: str, items: list[dict], values: list[dict]) -> str | None:
    """The message for a document in which DPS found nothing (meeting 10 Dec 2026: the job is COMPLETED, no callback,
    the message says so). None when something was found."""
    if workflow in ("onboarding", "amendment") and not items:
        return "No covenants found in this document"
    if workflow in ("certificate", "financials") and not values:
        return "No figures found in this document"
    return None


def _require_sha() -> bool:
    """The file fingerprint check is mandatory ("fail closed"); DPS_REQUIRE_SHA_CHECK=0 is for test environments only
    (refused by the production check, scripts/check_deploy.py)."""
    return (os.environ.get("DPS_REQUIRE_SHA_CHECK") or "1").strip() != "0"


def _sha_of(cts, job: dict) -> tuple[str | None, str]:
    """(SHA-256 CTS recorded at upload, why it is missing). First the job row's own doc_sha256 (CTS Point 16: the
    fingerprint travels with the job, so a grant on cov_document_job alone is enough); else cov_document_upload.sha256
    by doc_id (older CTS builds). Never raises: a missing value is reported, the caller decides."""
    why = []
    if _has_column(cts, "cov_document_job", "doc_sha256"):
        try:
            with cts.connect() as c:
                v = c.execute(text("SELECT doc_sha256 FROM cov_document_job WHERE job_id = :j"),
                              {"j": job["job_id"]}).scalar()  # fmt: skip
            if v:
                return str(v), ""
            why.append("cov_document_job.doc_sha256 is empty")
        except Exception as e:  # noqa: BLE001
            why.append(f"cov_document_job.doc_sha256 not readable ({type(e).__name__})")
    else:
        why.append("cov_document_job has no doc_sha256 column")
    if not _has_column(cts, "cov_document_upload", "sha256"):
        why.append("cov_document_upload.sha256 not readable (no table, no column or no permission)")
        return None, "; ".join(why)
    try:
        with cts.connect() as c:
            v = c.execute(text("SELECT sha256 FROM cov_document_upload WHERE id = :d"), {"d": job["doc_id"]}).scalar()
    except Exception as e:  # noqa: BLE001
        why.append(f"cov_document_upload not readable ({type(e).__name__})")
        return None, "; ".join(why)
    if v:
        return str(v), ""
    why.append("no cov_document_upload row with sha256 for doc_id")
    return None, "; ".join(why)


def fingerprint_source(cts) -> str | None:
    """Where DPS can read upload fingerprints from, or None (checked once at start-up so the gap shows on day one)."""
    if _has_column(cts, "cov_document_job", "doc_sha256"):
        return "cov_document_job.doc_sha256"
    if _has_column(cts, "cov_document_upload", "sha256"):
        return "cov_document_upload.sha256"
    return None


def _mark_unverified(entry_items: list[dict], evidence: list[dict], values: list[dict]) -> None:
    """Test environments only (DPS_REQUIRE_SHA_CHECK=0): every result says the file was not verified."""
    for d in evidence:
        d["needsCheck"] = True
        d["checkReasons"] = ["FILE_NOT_VERIFIED", *(d.get("checkReasons") or [])][:10]
    for item in entry_items:
        snap = json.loads(item.get("snapshotJson") or "{}")
        snap["needsCheck"] = True
        item["snapshotJson"] = json.dumps(snap)
    for v in values:
        v["needsCheck"] = True
        v["checkReasons"] = ["FILE_NOT_VERIFIED", *(v.get("checkReasons") or [])]


def _check_saved(r, sent: int, job: dict | None = None) -> None:
    """A 2xx is a save only when the answer matches what was sent (spec 12.1): jobId and cpId when the answer has
    them, and createdCount + updatedCount == sent when it has both (the answer's shape is question B15)."""
    if not isinstance(r, dict):
        return
    if job is not None:
        if "jobId" in r and str(r["jobId"]) != str(job["job_id"]):
            raise SaveIncomplete(f"CTS answered for job {r['jobId']}")
        if "cpId" in r and job.get("cp_id") is not None and str(r["cpId"]) != str(job["cp_id"]):
            raise SaveIncomplete(f"CTS answered for cpId {r['cpId']}")
    if "createdCount" in r and "updatedCount" in r:
        saved = (r["createdCount"] or 0) + (r["updatedCount"] or 0)
        if saved != sent:
            raise SaveIncomplete(f"CTS saved {saved} of {sent} covenants")


def _prepare(cts, api_client: CtsApi, job: dict, lost: threading.Event) -> dict:
    """Everything before the first save: checks, the engine, the outcome, the covenant set (cached, or reused from an
    earlier attempt of this job, so every attempt sends the same set)."""
    if (job["type_of_job"] or "").strip().lower() not in TYPES:
        raise Fail(f"Unknown job type {job['type_of_job']!r}; expected ONBOARDING, AMENDMENT or MONITORING")
    path = Path(str(job["document_location"] or ""))
    if not path.is_file():
        raise Fail("the document was not found at its location; please upload it again")
    ext = path.suffix.lower()
    if ext not in SUPPORTED:
        what = f"file type {ext}" if ext else "a file without an extension"
        raise Fail(f"{what} is not supported; please upload PDF, Word, Excel or CSV")
    from dps.pipeline import preflight

    log.info("Checks: %s", f"job type {job['type_of_job']} known, file found, file type {ext} supported")  # fmt: skip
    try:  # V3 7.3: allowed roots, empty, size and page limits before the file is hashed or read
        preflight.check_input(path)
    except preflight.PreflightError as e:
        log.error("Checks: %s", f"preflight refused the file: {e.user_message}")
        raise Fail(e.user_message) from None
    log.info("[job %s] preflight passed: allowed folder, not empty, within size and page limits", job.get("job_id"))
    sha = preflight.sha256_file(path)  # streamed in 64 KiB chunks, never the whole file in memory
    if job.get("ledger_id") and job.get("lease"):
        get_repo().stage(job["ledger_id"], job["lease"], doc_sha256=sha)
    job["progress"] = "started"
    stored, why = _sha_of(cts, job)
    if stored and stored.strip().lower() != sha.lower():
        raise Fail("the file at the document location is not the uploaded file (SHA-256 differs); upload again")
    unverified = not stored
    log.info("[job %s] SHA-256 %s… %s", job.get("job_id"), sha[:16],
             "matches the upload" if stored else f"cannot be verified ({why})")  # fmt: skip
    if unverified:  # fail closed: a file that cannot be verified is never processed silently (DPS bug file point 6)
        log.warning("job %s: no upload fingerprint (%s)", job["job_id"], why)
        if _require_sha():
            raise Fail("FILE_NOT_VERIFIED: no SHA-256 for this job; CTS must fill cov_document_job.doc_sha256")
    workflow = workflow_of(job, path)
    log.info("Routing: %s", f"CTS job type {job['type_of_job']} → DPS workflow '{workflow}'")  # fmt: skip
    notes: list[str] = []
    # P-03: conformed/redline amendments run redline OCR (~100s on 288p) alongside text/parser extraction
    # so bridge delivery never waits sequentially after worker.process (cuts R14 wall by ~60s).
    redline_ex = None
    redline_fut = None
    if workflow == "amendment" and ext == ".pdf":
        from concurrent.futures import ThreadPoolExecutor

        from dps.extraction import amendments, fast_pass
        from dps.parsing import redline

        head_txt = "\n".join(p.text or "" for p in fast_pass.read(str(path), last=6))
        if amendments.is_conformed_copy(head_txt):
            redline_ex = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dps-redline-spec")
            redline_fut = redline_ex.submit(redline.read_changes, path)
            log.info("Reading: %s", "conformed (marked-up) amendment: reading strike-through / underline marks in "
                                     "the background while the text is extracted")  # fmt: skip
            # T-16: no further work is ever submitted; shutting down now lets the worker thread end on its own on every
            # exit path (a Fail or an exception later in _prepare), while the running read still completes
            redline_ex.shutdown(wait=False)
    res = run_engine(job, workflow, path, sha, lost)
    dps_job = res["job"]
    if res.get("reused"):
        log.info("CTS bridge: %s", "same file, code and model as an earlier job: its finished answer is reused "
                                    "(no parsing, no AI calls)")  # fmt: skip
    log.info("Rules: %s", f"engine finished: state '{dps_job['state']}', stage '{dps_job.get('stage')}', "
                           f"{len(res['facts'])} facts")  # fmt: skip
    if dps_job["state"] == "failed_retry":  # a model or network hiccup inside the engine: try again
        raise RuntimeError(f"DPS_FAILED_RETRY:{dps_job.get('error_code') or 'error'}")
    status, message = _outcome(dps_job, 0)
    if status == "ERROR":  # decided before anything is sent: an ERROR job leaves nothing in CTS
        raise Fail(message)
    try:
        from dps.extraction import fast_pass as _fp

        total_pages = _fp.page_count(str(path))
    except Exception:  # noqa: BLE001 - the share check then uses the financial-pages rule only
        total_pages = 0
    too_many = unread_limit(dps_job, res["facts"], total_pages)
    if too_many:
        raise Fail(too_many)
    monitoring = workflow in ("certificate", "financials")  # a monitoring document proposes no covenants
    from dps.rules import resolver

    # spec 11.2: definition chains and formula ASTs in the evidence (the text lane saves the document's index)
    defs = resolver.load_index(Path(str(dps_job.get("result_uri") or "")) / "text" / "definitions.json")
    rows = [] if monitoring else covenant_rows(res["facts"], dps_job, job, definitions=defs)
    items, evidence = [r for r, _ in rows], [d for _, d in rows]
    _add_page_sizes(evidence, path, sha)
    _locate_evidence(items, evidence, path)
    if workflow == "amendment" and path.suffix.lower() == ".pdf":
        _verify_change_sections(evidence, path)
    values = staging_items(res["facts"], dps_job, monitoring=monitoring)
    if unverified:
        _mark_unverified(items, evidence, values)
    notes += job_notes(res["facts"])  # blockers and change operations DPS does not send as covenants
    if workflow == "amendment" and any(("strike" in s.lower() or "underline" in s.lower())
                                       for s in notes + _blockers(dps_job)):  # fmt: skip
        # DPS bug file point 8: a conformed (redline) amendment states its changes as coloured strike-through /
        # underline marks: each mark becomes a change row with the old and new text as the page shows them
        from dps.parsing import redline

        known = {d["dpsKey"] for d in evidence}
        raw_changes = redline_fut.result() if redline_fut is not None else redline.read_changes(path)
        relevant = [c for c in raw_changes if covenant_mark(c)]
        other_pages = sorted({c.get("page") for c in raw_changes if not covenant_mark(c) and c.get("page")})
        marked = [(r, d) for r, d in redline_rows(relevant, dps_job, job) if d["dpsKey"] not in known]
        items += [r for r, _ in marked]
        evidence += [d for _, d in marked]
        if marked:
            _add_page_sizes(evidence, path, sha)
            notes = [n for n in notes if "strike" not in n.lower() and "underline" not in n.lower()]
            notes.append(f"{len(marked)} changes read from the strike-through / underline marks; please review each")
        if len(raw_changes) > len(relevant):
            pages = ", ".join(map(str, other_pages[:12]))
            notes.append(f"{len(raw_changes) - len(relevant)} other marked edits (wording, definitions, numbering) "
                         f"are not covenant changes and were not sent: pages {pages}")  # fmt: skip
    coverage = _source_coverage(dps_job)
    if coverage:
        if coverage["gaps"]:
            notes.insert(0, f"Source review required for {len(coverage['gaps'])} unmatched checks")
        if evidence:
            evidence[0]["sourceCoverage"] = coverage
            for detail in evidence:
                detail["sourceCoverageEvidenceId"] = evidence[0]["evidenceId"]
    problems = precheck_items(items)  # A6: check every batch before the first is sent, so CTS never keeps half a job
    if problems:
        log.error("Rules: %s", "rows refused before sending: " + "; ".join(problems[:2]))
        raise Fail("DPS output rejected before sending: " + "; ".join(problems[:2]))
    if dps_job["state"] == "incomplete" and not items and not values:
        blockers = _blockers(dps_job)
        lane_errs = [b for b in blockers if b.startswith("LANE_ERROR:")]
        if lane_errs:
            raise RuntimeError(f"DPS_LANE_ERROR:{','.join(lane_errs[:3])}")
        mismatch = [b for b in blockers if b.startswith("WORKFLOW_MISMATCH:")]
        if mismatch:
            raise Fail(f"{mismatch[0]}; please upload this document under the matching job type")
    log.info("every row checked against the CTS rules before the first save")
    empty = nothing_found(workflow, items, values)
    if empty:  # say why when DPS knows it (e.g. a redline page it cannot read)
        why = "; ".join(notes) or "; ".join(_blockers(dps_job)[:2])
        empty = f"{empty}. Reason: {why}" if why else empty
    keep = ("id", "state", "stage", "error_code", "error_detail", "result_uri")
    entry = {"sha": sha, "workflow": workflow, "dps_job": {k: dps_job.get(k) for k in keep}, "items": items,
             "reused": bool(res.get("reused")),
             "evidence": evidence, "values": values, "notes": notes, "empty": empty}  # fmt: skip
    return entry


def _collect_job_usage(result_uri: str | None) -> dict:
    """Aggregate LLM calls, token counts (prompt/cached/completion/reasoning), and estimated USD cost (O-01 / R-08).
    Prefers exact live HTTP counter (azure_usage.json, written from AzureClient excluding cached_pack hits),
    falling back to run_summary.json aggregates when analyzing older folders."""
    out = {"calls": 0, "prompt_tokens": 0, "cached_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0}
    if not result_uri:
        return {**out, "estimated_cost_usd": 0.0}
    base = Path(str(result_uri))
    exact_file = base / "azure_usage.json"
    if exact_file.is_file():
        try:
            u = json.loads(exact_file.read_text(encoding="utf-8"))
            for k in ("calls", "prompt_tokens", "cached_tokens", "completion_tokens", "reasoning_tokens"):
                out[k] = int(u.get(k) or 0)
            r_in = float(os.environ.get("DPS_COST_PROMPT_PER_1M", "1.25") or "1.25")
            r_cat = float(os.environ.get("DPS_COST_CACHED_PER_1M", "0.125") or "0.125")
            r_out = float(os.environ.get("DPS_COST_COMPLETION_PER_1M", "10.0") or "10.0")
            uncached = max(0, out["prompt_tokens"] - out["cached_tokens"])
            cost = (uncached * r_in + out["cached_tokens"] * r_cat + out["completion_tokens"] * r_out) / 1_000_000.0
            return {**out, "estimated_cost_usd": round(cost, 6)}
        except (OSError, ValueError):
            out = dict.fromkeys(out, 0)
        # the live counter is exact (cached packs excluded); the lane summaries are only for folders without one
        r_in = float(os.environ.get("DPS_COST_PROMPT_PER_1M", "1.25") or "1.25")
        r_cat = float(os.environ.get("DPS_COST_CACHED_PER_1M", "0.125") or "0.125")
        r_out = float(os.environ.get("DPS_COST_COMPLETION_PER_1M", "10.0") or "10.0")
        uncached = max(0, out["prompt_tokens"] - out["cached_tokens"])
        cost = (uncached * r_in + out["cached_tokens"] * r_cat + out["completion_tokens"] * r_out) / 1_000_000.0
        return {**out, "estimated_cost_usd": round(cost, 6)}
    for sub in ("text", "scan"):
        sp = base / sub / "run_summary.json"
        if not sp.is_file():
            continue
        try:
            data = json.loads(sp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if sub == "text":
            out["calls"] += len(data.get("pack_calls") or {})
            up = data.get("usage_packs") or {}
            for k in ("prompt_tokens", "cached_tokens", "completion_tokens", "reasoning_tokens"):
                out[k] += int(up.get(k) or 0)
            rc = data.get("residual_call") or {}
            if isinstance(rc, dict) and isinstance(rc.get("calls"), dict):
                out["calls"] += len(rc["calls"])
                for cm in rc["calls"].values():
                    u = (cm or {}).get("usage") or {}
                    out["prompt_tokens"] += int(u.get("prompt_tokens") or 0)
                    out["completion_tokens"] += int(u.get("completion_tokens") or 0)
                    out["cached_tokens"] += int((u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
                    out["reasoning_tokens"] += int(
                        (u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
                    )
        else:
            out["calls"] += int(data.get("calls") or 0)
            u = data.get("usage") or {}
            for k in ("prompt_tokens", "cached_tokens", "completion_tokens", "reasoning_tokens"):
                out[k] += int(u.get(k) or 0)
    r_in = float(os.environ.get("DPS_COST_PROMPT_PER_1M", "1.25") or "1.25")
    r_cat = float(os.environ.get("DPS_COST_CACHED_PER_1M", "0.125") or "0.125")
    r_out = float(os.environ.get("DPS_COST_COMPLETION_PER_1M", "10.0") or "10.0")
    uncached = max(0, out["prompt_tokens"] - out["cached_tokens"])
    cost = (uncached * r_in + out["cached_tokens"] * r_cat + out["completion_tokens"] * r_out) / 1_000_000.0
    return {**out, "estimated_cost_usd": round(cost, 6)}


def _check_pdf_opens(path: Path) -> None:
    """A password-protected or broken PDF is the user's to fix (Wakad 2 meeting, 10 Dec 2026): ERROR at once."""
    import pypdfium2 as pdfium

    from dps.parsing.pdf_lock import PDFIUM_LOCK

    try:
        with PDFIUM_LOCK:
            pdfium.PdfDocument(str(path)).close()
    except pdfium.PdfiumError as e:
        if "password" in str(e).lower():
            raise Fail("The file is password-protected; please upload an unlocked copy") from None
        raise Fail("The file could not be opened (it may be damaged); please upload a readable copy") from None


def _add_page_sizes(evidence: list[dict], path: Path, sha: str) -> None:
    """pageSize {width, height} in PDF points for every cited PDF page, and the file's sha256, on each evidence row."""
    sizes: dict[int, dict] = {}
    pages = {e["page"] for d in evidence for e in d["evidence"] if e.get("page")}
    if pages and path.suffix.lower() == ".pdf":
        import pypdfium2 as pdfium

        from dps.parsing.pdf_lock import PDFIUM_LOCK

        try:
            with PDFIUM_LOCK:
                pdf = pdfium.PdfDocument(str(path))
                try:
                    for n in pages:
                        if 1 <= n <= len(pdf):
                            w, h = pdf[n - 1].get_size()
                            sizes[n] = {"width": round(w, 2), "height": round(h, 2)}
                finally:
                    pdf.close()
        except Exception:  # noqa: BLE001 - no size: the UI falls back to the quote
            log.warning("page sizes not read for %s", path.name, exc_info=True)
    for d in evidence:
        d["document"] = {"name": path.name, "type": path.suffix.lower().lstrip("."), "sha256": sha}
        for e in d["evidence"]:
            e["pageSize"] = sizes.get(e.get("page"))


def _value_pattern(value: str) -> re.Pattern | None:
    """A covenant value as it may be printed: 3.5 also matches 3.50, 4 also matches 4.00, 1000000 also 1,000,000."""
    v = (value or "").strip().lstrip("+")
    if not re.fullmatch(r"-?\d+(\.\d+)?", v):
        return None
    whole, _, frac = v.partition(".")
    grouped = f"{int(whole.lstrip('-') or 0):,}"
    whole_re = "(?:" + re.escape(whole.lstrip("-")) + "|" + re.escape(grouped) + ")"
    frac_re = r"\." + re.escape(frac.rstrip("0")) + "0*" if frac.rstrip("0") else r"(?:\.0+)?"
    return re.compile(r"(?<![\d.,])" + whole_re + frac_re + r"(?!\d|[.,]\d)")


def _term_words(term: str | None, metric: str | None = None) -> list[str]:
    stop = {"ratio", "shall", "than", "with", "under", "from", "total", "minimum", "maximum"}
    base = f"{term or ''} {(metric or '').replace('_', ' ')}"
    return list(dict.fromkeys(w for w in re.findall(r"[a-z]{4,}", base.lower()) if w not in stop))


def _expected_unit_kind(d: dict) -> str | None:
    """Detect whether a financial covenant expects PERCENT ('%'), TIMES ('x'/'times'/ratio), or CURRENCY."""
    cond = (d.get("conditionExpression") or "").lower()
    metric = (d.get("metric") or "").lower()
    quotes = " ".join((e.get("quote") or "").lower() for e in (d.get("evidence") or [])[:2])
    if "percent" in metric or "ratio" in metric and "%" in quotes or "%" in cond:
        return "PERCENT"
    if any(w in metric for w in ("cover", "dscr", "icr", "leverage", "gearing", "exposure")):
        if re.search(r"\btimes\b|:\s*1\b|\d\s*x\b", quotes):
            return "TIMES"
    sched = d.get("thresholdSchedule") or []
    if any(r.get("currency") for r in sched):
        return "CURRENCY"
    return None


def _sentence_at(text: str, start: int, end: int) -> str:
    lo = max(text.rfind(". ", 0, start), text.rfind("; ", 0, start), text.rfind("\n\n", 0, start))
    hi_candidates = [pos for sep in (". ", "; ", "\n\n") if (pos := text.find(sep, end)) >= 0]
    hi = min(hi_candidates) if hi_candidates else len(text)
    return text[(lo + 2 if lo >= 0 else 0) : hi]


def _unit_compatible(sent: str, m_start: int, m_end: int, unit_kind: str | None) -> bool:
    if not unit_kind:
        return True
    after = sent[m_end : m_end + 18].lower()
    before = sent[max(0, m_start - 15) : m_start].lower()
    if unit_kind == "PERCENT":
        if re.match(r"\s*(?:x\b|times\b|:\s*1\b)", after):
            return False
        return bool(re.match(r"\s*(?:%|per\s*cent|percent)", after))
    if unit_kind == "TIMES":
        if re.match(r"\s*(?:%|per\s*cent|percent)", after):
            return False
        return bool(re.match(r"\s*(?:x\b|times\b|:\s*1\b|to\s+1\b)", after))
    if unit_kind == "CURRENCY":
        return bool(
            re.search(r"(?:[$€£₹¥]|\b(?:usd|eur|gbp|inr|lkr|aed|sar|cad|aud|sgd|nok|sek|rm|rs\.?)\b)", before + after)
        )
    return True


def _quote_verified(
    quote: str, pat: re.Pattern, words: list[str], unit_kind: str | None, title_words: list[str]
) -> bool:
    for m in pat.finditer(quote):
        sent = _sentence_at(quote, m.start(), m.end()).lower()
        kw_ok = not words or any(w in sent for w in words)
        if kw_ok and _unit_compatible(quote, m.start(), m.end(), unit_kind):
            return True
    return False


def _find_on_pages(
    path: Path, pages: list[int], pat: re.Pattern, words: list[str], unit_kind: str | None = None
) -> dict | None:
    """The printed sentence holding the value, covenant keywords, and matching unit on the cited pages."""
    import pypdfium2 as pdfium

    from dps.parsing.pdf_lock import PDFIUM_LOCK

    best = None
    with PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(str(path))
        try:
            for n in pages:
                if not 1 <= n <= len(pdf):
                    continue
                page = pdf[n - 1]
                tp = page.get_textpage()
                try:
                    count = tp.count_chars()
                    text = tp.get_text_range(0, count)
                    if len(text) != count:  # character positions would not line up with the boxes
                        continue
                    for m in pat.finditer(text):
                        if not _unit_compatible(text, m.start(), m.end(), unit_kind):
                            continue
                        sent = _sentence_at(text, m.start(), m.end()).lower()
                        score = sum(w in sent for w in words)
                        if words and score == 0:
                            continue
                        # Prefer matches whose preceding heading / clause title names the covenant
                        heading_ctx = text[max(0, m.start() - 180) : m.start()].lower()
                        heading_bonus = sum(1 for w in words if w in heading_ctx[:80])
                        total_score = score + heading_bonus
                        if best and total_score <= best["score"]:
                            continue
                        ls = text.rfind("\n", 0, m.start()) + 1
                        le = text.find("\n", m.end())
                        le = count if le == -1 else le
                        h = page.get_size()[1]
                        rects = [tp.get_rect(k) for k in range(tp.count_rects(ls, le - ls))]
                        if not rects:
                            continue
                        left, right = min(r[0] for r in rects), max(r[2] for r in rects)
                        bottom, top = min(r[1] for r in rects), max(r[3] for r in rects)
                        qs = max(0, m.start() - 200)
                        w = page.get_size()[0]
                        best = {
                            "score": total_score,
                            "page": n,
                            "pageSize": {"width": round(w, 2), "height": round(h, 2)},
                            "boxes": [[round(left, 2), round(h - top, 2), round(right, 2), round(h - bottom, 2)]],
                            "quote": " ".join(text[qs : m.end() + 80].split())[:400],
                        }
                finally:
                    tp.close()
        finally:
            pdf.close()
    return best


_HEADING = re.compile(r"(?m)^\s*(?:Clause|Section)?\s*(\d+(?:\.\d+)+)(?![\d.])")


def section_on_page(page_text: str, quote: str, claimed: str | None) -> tuple[str | None, str | None]:
    """(section, reason) for an amendment change (NEW-BUGS 15, MUFG: the model said 20.6 'Litigation' for a financial
    covenant on a page headed 15.1). The claimed section is kept when it is printed on the cited page; otherwise the
    nearest numbered heading above the quote on that page is used (SECTION_CORRECTED), else none
    (SECTION_UNVERIFIED)."""
    text = page_text or ""
    if claimed and re.search(r"(?<![\d.])" + re.escape(claimed) + r"(?![\d])", text):
        return claimed, None
    # a quote that starts with its own heading ("15.1Minimum Interest Coverage Ratio ...") names its clause
    own = re.findall(r"(?<![\d.])(\d+(?:\.\d+)+)(?=\s*[A-Z])", (quote or "")[:120])
    words = re.findall(r"\w+", quote or "")[:6]
    m = re.search(r"\W+".join(map(re.escape, words)), text) if len(words) >= 3 else None
    heads = own or (_HEADING.findall(text[: m.start()]) if m else [])
    if heads:
        return heads[-1], f"SECTION_CORRECTED: the model said {claimed or 'nothing'}; the page shows {heads[-1]}"
    return None, (f"SECTION_UNVERIFIED: section {claimed} is not printed on the cited page" if claimed else None)


def _verify_change_sections(evidence: list[dict], path: Path) -> None:
    """Every amendment change's section is checked against the page it cites (section_on_page)."""
    from dps.extraction import fast_pass

    try:
        pages = {p.number: p.text or "" for p in fast_pass.read(str(path))}
    except Exception:  # noqa: BLE001 - the check never fails the job; the reviewer still sees the page
        return
    for d in evidence:
        for ch in d.get("changes") or []:
            if ch.get("operation") == "WAIVE" or not ch.get("page"):
                continue
            section, reason = section_on_page(pages.get(int(ch["page"]), ""), ch.get("quote") or "", ch.get("section"))
            if reason:
                ch["section"] = section
                ch["sections"] = [section] if section else []
                d["needsCheck"] = True
                d["checkReasons"] = [*(d.get("checkReasons") or []), reason][:CAP_LIST]


def _locate_evidence(items: list[dict], evidence: list[dict], path: Path) -> None:
    """Ensure the View evidence highlights the exact sentence holding the covenant value, keyword, and unit (A-14)."""
    for item, d in zip(items, evidence, strict=False):
        cond = d.get("conditionExpression") or ""
        if d.get("category") != "financial" or not cond:
            continue
        pat = _value_pattern(cond.split()[-1])
        if pat is None:
            continue
        words = _term_words(d.get("term"), d.get("metric"))
        unit_kind = _expected_unit_kind(d)
        pieces = d.get("evidence") or []
        hit = next((e for e in pieces if _quote_verified(e.get("quote") or "", pat, words, unit_kind, words)), None)
        if hit:
            if pieces[0] is not hit:
                pieces.remove(hit)
                pieces.insert(0, hit)
            continue
        found = None
        if path.suffix.lower() == ".pdf":
            cited = sorted({e["page"] for e in pieces if e.get("page")})
            near = sorted({p + k for p in cited for k in (0, -1, 1) if p + k >= 1}, key=lambda p: (p not in cited, p))
            try:
                found = _find_on_pages(path, near, pat, words, unit_kind=unit_kind)
            except Exception:  # noqa: BLE001 - keep the parser's evidence and flag it
                log.warning("evidence location search failed for %s", path.name, exc_info=True)
        if found:
            size = found["pageSize"]
            pieces.insert(
                0,
                {
                    "factId": None,
                    "page": found["page"],
                    "pageSize": size,
                    "boxes": found["boxes"],
                    "quote": found["quote"],
                    "section": pieces[0].get("section") if pieces else None,
                    "clause": pieces[0].get("clause") if pieces else None,
                    "locator": None,
                    "located": "VALUE_LINE",
                },
            )
            continue
        d["needsCheck"] = True
        d["checkReasons"] = [*(d.get("checkReasons") or []), "EVIDENCE_LOCATION_UNVERIFIED"][:10]
        snap = json.loads(item.get("snapshotJson") or "{}")
        snap["needsCheck"] = True
        item["snapshotJson"] = json.dumps(snap)


def _source_coverage(job):
    """The job's source-coverage report (from DPS-V4): written by the worker next to items.json. A redline job that was
    deferred has its preflight hits as the gaps instead; a job flagged with open coverage but without its report fails,
    so a missed covenant is never delivered silently."""
    uri = job.get("result_uri")
    report = Path(uri) / "source-coverage.json" if uri else None
    if report and report.is_file():
        return json.loads(report.read_text(encoding="utf8"))
    if any(b.startswith("PREFLIGHT_BULK_DEFERRED:") for b in _blockers(job)):
        preflight = Path(uri) / "preflight.json" if uri else None
        if not preflight or not preflight.is_file():
            raise Fail("Missing redline preflight evidence. Manual review required.")
        pre = json.loads(preflight.read_text(encoding="utf8"))
        # A redline instruction is evidence of a hold, never a verified amendment.
        gaps = [{"reason": "REDLINE_INSTRUCTION", "page": hit["page"], "quote": hit["quote"]}
                for hit in pre["hits"]]
        gaps.extend({"reason": "PREFLIGHT_BULK_DEFERRED", "page": n} for n in pre["pages_not_inspected"])
        if not pre["hits"]:
            raise Fail("Missing redline instruction. Manual review required.")
        return {
            "workflow": "amendment", "pages": len(pre["inspected"]), "scope": "PREFLIGHT_ONLY",
            "candidates": 0, "matched": 0, "records": [], "gaps": gaps, "elapsedMs": None,
        }
    if any(b.startswith("SOURCE_COVERAGE_OPEN:") for b in _blockers(job)):
        raise Fail("Missing source coverage evidence. Manual review required.")
    return None


def evidence_detail(evidence_id: str) -> dict | None:
    """One covenant's evidence row (what GET /dps/v1/covenant-evidence/{id} answers)."""
    return get_repo().evidence(evidence_id)


DOC_TYPE = {"onboarding": "CREDIT_AGREEMENT", "amendment": "AMENDMENT", "certificate": "CERTIFICATE",
            "financials": "MONITORING"}  # fmt: skip
_ANCHOR = re.compile(r"\d[\d,]*(?:\.\d+)?(?:\s*(?::|to)\s*\d+(?:\.\d+)?)?\s*%?")


def ev_v3(d: dict, workflow: str | None) -> dict:
    """The spec's ev.v3 keys (V2 doc 11.3), built from the evidence row DPS already writes. Added beside the existing
    keys, never instead of them: CTS's View button reads the agreed shape (meeting 10 Dec 2026)."""
    spans = d.get("evidence") or []
    res = d.get("resolver") or {}
    anchors = [m.group(0).strip() for s in spans for m in _ANCHOR.finditer(d.get("conditionExpression") or "")
               if m.group(0).strip() and m.group(0).strip() in (s.get("quote") or "")]  # fmt: skip
    return {
        "schemaVersion": "ev.v3",
        "docSha256": (d.get("document") or {}).get("sha256"),
        "docType": DOC_TYPE.get(workflow or "", "UNKNOWN"),
        "verification": {
            "rStatus": "R1_FUZZ" if d.get("needsCheck") else "R1_EXACT",
            "confidence": 0.5 if d.get("needsCheck") else 1.0,
            "needsCheck": bool(d.get("needsCheck")),
            "checkReasons": list(d.get("checkReasons") or []),
            "numericAnchorsMatched": sorted(set(anchors)),
        },
        "sourceSpans": [
            {
                "sid": s.get("factId"),
                "section": s.get("section"),
                "page": s.get("page"),
                "bbox": (s.get("boxes") or [None])[0],
                "text": s.get("quote"),
            }
            for s in spans
        ],  # fmt: skip
        "formulaAst": res.get("formula_ast"),
        "referencedDefinitions": [
            {"term": x.get("term"), "sid": x.get("sid"), "page": x.get("page"), "excerpt": (x.get("text") or "")[:300]}
            for x in res.get("definitions") or []
        ],
    }


def _results(job: dict, entry: dict) -> tuple[list[dict], list[dict], list[dict]]:
    """(evidence, facts, outbox) of a finished engine run, committed in one transaction before anything is sent."""
    items, details, values = entry["items"], entry.get("evidence") or [], entry["values"]
    evidence = [{"evidence_id": d["evidenceId"], "dps_key": d["dpsKey"],
                 "payload_json": {**d, **ev_v3(d, entry.get("workflow"))}} for d in details]  # fmt: skip
    telemetry.held_by_guards([d.get("checkReasons") or [] for d in details])
    facts = []
    for i, (item, d) in enumerate(zip(items, details, strict=True)):
        flagged = bool(d.get("needsCheck"))
        facts.append({"fact_id": str(uuid.uuid4()), "evidence_id": d["evidenceId"], "dps_key": d["dpsKey"],
                      "fact_index": i, "cts_target": "INTERMEDIATE", "cts_item_json": item,
                      "category": "CONDITION" if item.get("conditionType") == "PRECEDENT" else "COVENANT",
                      "tier_resolved_by": d.get("tier") or "MINI_T1", "needs_check": flagged,
                      "r_status": d.get("rStatus") or ("R1_FUZZ" if flagged else "R1_EXACT"),
                      "confidence": 0.5 if flagged else 1.0})  # fmt: skip
    seen_fig_keys: set[str] = set()
    for v in values:  # a monitoring figure: stable key without list index (A-11)
        ev_id = str(uuid.uuid4())
        fig_norm = "|".join(
            [
                str(job.get("cp_id") or ""),
                str(v.get("kind") or "MONITORING_VALUE"),
                str(v.get("metric") or v.get("type") or ""),
                str(v.get("periodEnd") or v.get("asOfDate") or ""),
                str(v.get("page") or ""),
                " ".join(str(v.get("quote") or "").lower().split())[:160],
                str(v.get("valueExact") if v.get("valueExact") is not None else v.get("value") or ""),
                str(v.get("currency") or ""),
                str(v.get("scale") or ""),
            ]
        )
        key = hashlib.sha256(fig_norm.encode("utf-8")).hexdigest()[:32]
        if key in seen_fig_keys:
            suffix = 2
            while hashlib.sha256(f"{fig_norm}#{suffix}".encode()).hexdigest()[:32] in seen_fig_keys:
                suffix += 1
            key = hashlib.sha256(f"{fig_norm}#{suffix}".encode()).hexdigest()[:32]
        seen_fig_keys.add(key)
        j = len(seen_fig_keys) - 1
        v_flagged = bool(v.get("needsCheck"))
        evidence.append({"evidence_id": ev_id, "dps_key": key, "payload_json": v})
        facts.append({"fact_id": str(uuid.uuid4()), "evidence_id": ev_id, "dps_key": key, "fact_index": len(items) + j,
                      "category": "MONITORING_VALUE", "cts_target": "STAGING_VALUE", "cts_item_json": v,
                      "tier_resolved_by": v.get("tier_resolved_by") or "MINI_T1", "needs_check": v_flagged,
                      "r_status": "R4_REVIEW" if v_flagged else "R4_PASS",
                      "confidence": 0.5 if v_flagged else 1.0})  # fmt: skip
    cp = job.get("cp_id") or ""
    if entry.get("empty"):
        return (
            evidence,
            facts,
            [
                {
                    "endpoint_kind": "FINALIZE_JOB",
                    "batch_index": 0,
                    "payload_json": {"status": "COMPLETED", "message": entry["empty"], "notes": []},
                }
            ],
        )
    outbox = [
        {
            "endpoint_kind": "INTERMEDIATE_COV",
            "batch_index": i // BATCH,
            "payload_json": {"cpId": cp, "items": items[i : i + BATCH]},
        }
        for i in range(0, len(items), BATCH)
    ]
    # figures go in batches of at most 50 too; every batch keeps its index and its items' stable keys, so a resent
    # batch (after a network error) carries the same content and CTS upserts it instead of duplicating it
    outbox += [
        {
            "endpoint_kind": "STAGING_VALUES",
            "batch_index": i // BATCH,
            "payload_json": {"cpId": cp, "items": values[i : i + BATCH]},
        }
        for i in range(0, len(values), BATCH)
    ]
    status, lead = _outcome(entry["dps_job"], len(items) + len(values))
    flagged = (
        sum(1 for d in details if d.get("needsCheck"))
        if (items or not values)
        else sum(1 for v in values if v.get("needsCheck"))
    )
    what = f"{len(items)} covenants" if items or not values else f"{len(values)} figures"
    message = f"{lead}Extracted {what} ({flagged} flagged)"
    outbox.append(
        {
            "endpoint_kind": "FINALIZE_JOB",
            "batch_index": 0,
            "payload_json": {"status": status, "message": message, "notes": list(entry["notes"])},
        }
    )
    return evidence, facts, outbox


def _carry(cts, api_client: CtsApi, job: dict, lost: threading.Event) -> None:
    """Run (unless the results are already committed), commit everything in one transaction, then deliver."""
    if job.get("mode") != "DELIVER":
        entry = _prepare(cts, api_client, job, lost)
        if lost.is_set():
            raise Lost(job["job_id"])
        evidence, facts, outbox = _results(job, entry)
        if not get_repo().commit_results(job["ledger_id"], job["lease"], job["job_id"], job.get("cp_id") or "",
                                         evidence, facts, outbox):  # fmt: skip
            raise Lost(job["job_id"])
        # a reused answer made no model call: its usage is the earlier job's, never counted again
        usage = _collect_job_usage(None if entry.get("reused") else (entry.get("dps_job") or {}).get("result_uri"))
        get_repo().merge_metrics(job["ledger_id"], job["lease"], {"usage": usage})
    else:
        log.info("job %s: results already committed; delivering only (no parse, no model call)", job["job_id"])
    job["progress"] = "saving"
    _deliver(cts, api_client, job, lost)


def _deliver(cts, api_client: CtsApi, job: dict, lost: threading.Event) -> None:
    """Send every unacked outbox row in order (covenants, staging values, final status); each row is ACKED only
    after CTS confirmed it. A gateway failure propagates (the job is released and retried, still DELIVERING)."""
    r = get_repo()
    for row in r.outbox(job["ledger_id"]):
        if lost.is_set():
            raise Lost(job["job_id"])
        kind, body = row["endpoint_kind"], row["payload_json"]
        try:
            if kind == "INTERMEDIATE_COV":
                _check_saved(api_client.save_covenants(job["job_id"], job["cp_id"], body["items"]),
                             len(body["items"]), job)  # fmt: skip
            elif kind == "STAGING_VALUES":
                if _proposed("staging-values", api_client.save_staging_values, job["job_id"], job["cp_id"],
                             body["items"]) is MISSING:  # fmt: skip
                    r.merge_metrics(job["ledger_id"], job["lease"], {"staging_note": (
                        f"the CTS staging-values API is not available, so {len(body['items'])} figures were not "
                        "saved")})  # fmt: skip
            else:
                note = ((r.job(dps_job_id=job["ledger_id"]) or {}).get("metrics_json") or {}).get("staging_note")
                message = final_message(body.get("message"), [*body.get("notes", []), note])
                if not _finish(cts, job, body["status"], message):  # COMPLETED only after every row, by the owner
                    raise Lost(job["job_id"])
        except CtsError as e:
            r.outbox_mark(row["outbox_id"], job["lease"], "PENDING", e.code, str(e), retry_in_s=0)
            raise
        r.outbox_mark(row["outbox_id"], job["lease"], "ACKED", 200)


def process_one(
    cts, api_client: CtsApi, allow_bulk: bool = True, counter=None, *, pre_reserved_bulk: bool = False
) -> str | None:
    """Claim one job and carry it to COMPLETED or ERROR, or release it for a later retry. Returns the job id, or None
    when nothing was waiting. Raises GatewayAuth when the gateway refused DPS's token (the job is released).
    With tracing on, a claimed job is one trace (its CTS job id is the Phoenix session), sent when the job ends."""
    held_bulk = pre_reserved_bulk and counter is not None
    try:
        job = claim(cts, allow_bulk=allow_bulk)
        if not job:
            return None
        is_bulk = job.get("lane") == "BULK" and counter is not None
        if job.get("lane") != "BULK":
            global _LAST_INTERACTIVE_AT
            _LAST_INTERACTIVE_AT = time.monotonic()
        if held_bulk and not is_bulk:
            with counter[1]:
                counter[0][0] -= 1
            held_bulk = False
        elif not held_bulk and is_bulk:
            with counter[1]:
                counter[0][0] += 1
            held_bulk = True
        name = Path(str(job.get("document_location") or "")).name
        attrs = {
            "session.id": str(job["job_id"]),
            "dps.cts.job_id": str(job["job_id"]),
            "dps.cts.cp_id": job.get("cp_id"),
            "dps.cts.doc_id": job.get("doc_id"),
            "dps.cts.type_of_job": job.get("type_of_job"),
            "dps.cts.attempt": job.get("attempt"),
            "dps.document": name,
            "dps.lane": job.get("lane"),
            "metadata": {"document": name, "type_of_job": job.get("type_of_job"), "cp_id": job.get("cp_id")},
        }
        t_job = time.perf_counter()
        try:
            with tracing.span(
                f"CTS job {job.get('type_of_job')}: {name}",
                "AGENT",
                attrs,
                input={"job_id": job["job_id"], "document": name},
            ) as s:
                log.info("[job %s] claimed: %s, cp %s, document %s, attempt %s", job["job_id"],
                         job.get("type_of_job"), job.get("cp_id"), name, job.get("attempt"))  # fmt: skip
                _process_claimed(cts, api_client, job)
                final = _job_status(cts, job["job_id"])
                tracing.set_attrs(
                    s,
                    {"dps.cts.final_status": final.get("status"), "dps.cts.message": final.get("error_message")},
                )
                tracing.set_io(s, output=final)
        finally:
            tracing.flush()
            telemetry.job_finished(
                time.perf_counter() - t_job,
                (job.get("type_of_job") or "").upper() or None,
                job.get("lane"),
                os.environ.get("DPS_PARSER_ENGINE") or "frozen_ctsdps",
            )
        return job["job_id"]
    finally:
        if held_bulk:
            with counter[1]:
                counter[0][0] -= 1


def _job_status(cts, job_id) -> dict:
    """The CTS job row's status (and error_message when the column exists), for the trace's output."""
    cols = "status" + (", error_message" if _has_column(cts, "cov_document_job", "error_message") else "")
    try:
        with cts.connect() as c:
            sql = text(f"SELECT {cols} FROM cov_document_job WHERE job_id = :j")  # noqa: S608 - fixed column names
            row = c.execute(sql, {"j": job_id}).mappings().first()
        return dict(row) if row else {}
    except Exception:  # noqa: BLE001 - the trace never fails the job
        return {}


def _process_claimed(cts, api_client: CtsApi, job: dict) -> None:
    rate_limit.set_job_lane(job.get("lane"))  # the engine's model calls share the cluster budget by lane (spec 6.2)
    _, lost = _heartbeat(cts, job)
    try:
        _carry(cts, api_client, job, lost)
    except Lost:
        log.warning("job %s was taken over by another worker; this attempt stops", job["job_id"])
    except Fail as e:
        _finish(cts, job, "ERROR", str(e))
    except CtsError as e:
        if e.auth:
            log.critical("CTS refused DPS's login (%s): check CTS_API_USER / CTS_API_PASSWORD (or CTS_API_TOKEN);"
                         " job %s waits", e, job["job_id"])  # fmt: skip
            _release(job, counted=False, delay=0)
            raise GatewayAuth(str(e)) from None
        if e.transient and _retries_used(job) >= len(RETRY_DELAYS_S):  # tried every delay: tell the user
            log.error("job %s: CTS gateway still failing after %d retries (%s)", job["job_id"],
                      len(RETRY_DELAYS_S), e)  # fmt: skip
            why = (
                e.user_message()
                if isinstance(e, SaveIncomplete)
                else f"CTS could not be reached after {len(RETRY_DELAYS_S)} retries; please upload the document again"
            )
            _finish(cts, job, "ERROR", why)  # the undelivered outbox rows become DEAD_LETTER
        elif e.transient:  # the gateway or the network: never the document's fault, never an attempt
            log.warning("job %s: CTS gateway unavailable (%s)", job["job_id"], e)
            _release(job, counted=False)
        else:  # CTS refused the request (400/404/409/422): retrying sends the same request again
            log.error("job %s: %s", job["job_id"], e)
            _finish(cts, job, "ERROR", e.user_message())
    except (ArithmeticError, UnicodeError, json.JSONDecodeError) as e:
        # deterministic parse/math errors: fail once cleanly
        log.exception("job %s failed deterministically (%s)", job["job_id"], type(e).__name__)
        _finish(cts, job, "ERROR", f"DPS could not process this document ({type(e).__name__}); please check it")
    except Exception as e:  # noqa: BLE001 - an engine hiccup: retried later (still IN_PROGRESS) until MAX_ATTEMPTS
        if type(e).__name__ in ("PdfiumError", "BadZipFile"):
            log.exception("job %s failed deterministically (%s)", job["job_id"], type(e).__name__)
            _finish(cts, job, "ERROR", f"DPS could not process this document ({type(e).__name__}); please check it")
            return
        log.exception("job %s attempt %d failed", job["job_id"], job["attempt"])
        if job["attempt"] < MAX_ATTEMPTS:
            _release(job, counted=True)  # the user keeps seeing "in progress"
        else:
            why = f"DPS failed {MAX_ATTEMPTS} times on this document ({type(e).__name__}); please upload it again"
            _finish(cts, job, "ERROR", why)
    finally:
        _stop_beat(job)
        rate_limit.set_job_lane(None)


_INTERACTIVE_HOLD_S = float(os.environ.get("DPS_INTERACTIVE_HOLD_S", "30") or "30")
_DYNAMIC_BULK = os.environ.get("DPS_DYNAMIC_BULK_SLOTS", "1").strip().lower() not in ("0", "false", "no", "off")
_LAST_INTERACTIVE_AT = time.monotonic()


def slot_may_take_bulk(
    slots: int,
    bulk_running: int,
    reserved: int = 1,
    *,
    idle_s: float | None = None,
    hold_s: float | None = None,
) -> bool:
    """Spec 6.1 item 4 + P-06 dynamic reservation: with two or more slots, `reserved` (DPS_SINGLE_RESERVED_SLOTS,
    default 1, at most slots - 1) normally stay free for interactive (SINGLE) uploads. When `idle_s >= hold_s` (no
    interactive job has waited in the last `hold_s` seconds, default 30 s), bulk bursts may use all `slots`."""
    if slots <= 1:
        return True
    eff_reserved = max(1, min(reserved, slots - 1))
    if idle_s is not None and hold_s is not None and idle_s >= hold_s:
        eff_reserved = 0
    return bulk_running < slots - eff_reserved


def run_forever(stop: threading.Event | None = None, poll_s: float = 2.0, cts=None, api_client=None) -> None:
    """DPS_JOB_SLOTS job slots in this process (default 1). With two or more, one slot never takes a BULK job, so an
    interactive upload always finds a free slot during a bulk upload (spec 6.1 item 4). Polling backs off from
    poll_s/4 to poll_s with jitter while nothing waits (spec 6.1)."""
    cts = cts or create_engine(os.environ["CTS_DB_URL"], pool_pre_ping=True, future=True)
    api_client = api_client or CtsApi.from_env()
    stop = stop or threading.Event()
    if not fingerprint_source(cts):
        log.error("DPS cannot read upload fingerprints: CTS must add cov_document_job.doc_sha256 (or grant SELECT on "
                  "cov_document_upload.sha256); every job will end FILE_NOT_VERIFIED")  # fmt: skip
    if (
        getattr(api_client, "user", None)
        and getattr(api_client, "password", None)
        and os.environ.get("DPS_STARTUP_AUTH_CHECK", "1").strip().lower() not in ("0", "false", "no", "off")
    ):
        try:
            api_client._bearer()
        except Exception as e:  # noqa: BLE001 - B-32: surface bad CTS credentials immediately at start-up
            log.critical("start-up CTS login check failed (%s): verify CTS_API_USER / CTS_API_PASSWORD", e)
            if os.environ.get("DPS_STRICT_STARTUP_AUTH", "0").strip() in ("1", "true", "yes"):
                raise
    bulk_running = [0]
    lock = threading.Lock()

    def slot(i: int) -> None:
        idle = poll_s / 4
        while not stop.is_set():
            try:
                with lock:
                    idle_s = (time.monotonic() - _LAST_INTERACTIVE_AT) if _DYNAMIC_BULK else None
                    allow_bulk = slot_may_take_bulk(
                        JOB_SLOTS, bulk_running[0], RESERVED_SLOTS, idle_s=idle_s, hold_s=_INTERACTIVE_HOLD_S
                    )
                    if allow_bulk:
                        bulk_running[0] += 1
                done = process_one(
                    cts,
                    api_client,
                    allow_bulk=allow_bulk,
                    counter=(bulk_running, lock),
                    pre_reserved_bulk=allow_bulk,
                )
                if done is None:
                    stop.wait(idle + random.uniform(0, idle / 2))  # noqa: S311 - jitter, not security
                    idle = min(poll_s, idle * 2)
                else:
                    idle = poll_s / 4
            except GatewayAuth:  # every save would be refused: pause instead of erroring the queue
                stop.wait(AUTH_PAUSE_S)
            except Exception:  # noqa: BLE001 - the loop outlives a database hiccup
                log.exception("bridge loop error; continuing")
                stop.wait(poll_s * 5)

    threads = [threading.Thread(target=slot, args=(i,), daemon=True, name=f"dps-slot-{i}") for i in range(JOB_SLOTS)]
    for t in threads:
        t.start()
    last_sweep = 0.0
    while not stop.wait(5):
        if time.time() - last_sweep > 3600:
            last_sweep = time.time()
            try:
                sweep_workdirs()
                raw_days = os.environ.get("DPS_RETENTION_DAYS")
                days = 90 if raw_days is None or raw_days.strip() == "" else int(raw_days)
                if days > 0:
                    purged = get_repo().purge_terminal(days)
                    if purged:
                        log.info("retention sweep removed %d expired terminal jobs (>%d days)", purged, days)
            except Exception:  # noqa: BLE001
                log.warning("work folder sweep failed", exc_info=True)
    for t in threads:
        t.join(timeout=10)


def main(argv: list[str] | None = None) -> None:
    """Console entry point (`dps-bridge`, or `python -m dps.cts.bridge`)."""
    import argparse

    p = argparse.ArgumentParser(prog="dps-bridge", description="Run the DPS V4 CTS polling bridge.")
    p.add_argument("--poll-s", type=float, default=1.0, help="CTS polling interval in seconds (default: 1.0).")
    args = p.parse_args(argv)

    from dps.config import configure_logging, load_runtime_env

    load_runtime_env()
    configure_logging("dps-bridge")
    run_forever(poll_s=args.poll_s)


if __name__ == "__main__":
    main()
