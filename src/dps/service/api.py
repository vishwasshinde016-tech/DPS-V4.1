"""DPS service API (Part 33.6), plus GET /dps/v1/covenant-evidence/{id} for the CTS View button (10 Dec 2026).

Run (local):  DPS_RUN_WORKER=1 python -m uvicorn dps.service.api:app --port 8765
Spring calls these; the browser never calls DPS directly. Results are read by Spring from cov_dps_fact.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import re
import threading
import time
from contextlib import asynccontextmanager
from datetime import date

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, insert, inspect, select, text, update
from sqlalchemy.exc import IntegrityError

from dps.service import db
from dps.service.worker import RUNNERS, SPEC_VERSION, run_forever

DOC_ONLY = {"onboarding"}  # other workflows also depend on the CP and the request date, so they are CP-specific
# P0 routing (batch 5b): only a workflow with a runner is accepted; an unknown name used to be queued and processed
# as onboarding ("identify" had no runner either: it was listed here only)
SUPPORTED_WORKFLOWS = frozenset(RUNNERS)
ACTIVE = {"queued", "running", "provisional", "review_ready", "approvable"}
ENG = db.engine()
_stop = threading.Event()


@asynccontextmanager
async def lifespan(_app):
    from dps.config import configure_logging

    configure_logging("dps-api")
    t = None
    if os.environ.get("DPS_RUN_WORKER") == "1":
        t = threading.Thread(target=run_forever, args=(ENG, _stop), daemon=True)
        t.start()
    yield
    _stop.set()


def require_token(request: Request) -> None:
    """Service-to-service token (review fix 3). Fails closed: with no DPS_SERVICE_TOKEN configured, every
    endpoint except health is refused. Spring sends `Authorization: Bearer <token>`."""
    if request.url.path == "/dps/v1/health":
        return
    expected = os.environ.get("DPS_SERVICE_TOKEN")
    got = request.headers.get("authorization", "")
    if not expected or not hmac.compare_digest(got, f"Bearer {expected}"):
        raise HTTPException(401, "missing or wrong service token")


app = FastAPI(title="DPS", version=SPEC_VERSION, lifespan=lifespan, dependencies=[Depends(require_token)])

_RATE_LOCK = threading.Lock()
_RATE_BUCKETS: dict[str, list[float]] = {}


def _rate_limit_key(request: Request) -> str:
    """R-10: key rate limiting on authenticated client identity + forwarded origin rather than gateway socket IP.

    Note: limits are tracked in memory per API worker process; multi-replica deployments enforce global limits at
    the ingress/API gateway layer."""
    auth = (request.headers.get("authorization") or "").strip()
    token_id = hashlib.sha256(auth.encode("utf-8")).hexdigest()[:12] if auth.lower().startswith("bearer ") else "anon"
    peer = request.client.host if request.client else "unknown"
    # X-Forwarded-For is set by the caller and can be anything: it is used only when the socket peer is a proxy this
    # deployment trusts (DPS_TRUSTED_PROXIES, comma-separated addresses)
    trusted = {x.strip() for x in (os.environ.get("DPS_TRUSTED_PROXIES") or "").split(",") if x.strip()}
    fwd = (request.headers.get("x-forwarded-for") or "").split(",", 1)[0].strip() if peer in trusted else ""
    return f"{token_id}:{fwd or peer}"


@app.middleware("http")
async def _security_and_rate_limit(request: Request, call_next):
    """O-03 / S-04 / R-10: attach security headers to every response and apply per-client RPM rate limit."""
    rpm = int(os.environ.get("DPS_API_RATE_LIMIT_RPM", "600") or "600")
    if rpm > 0 and request.url.path != "/dps/v1/health":
        client_key = _rate_limit_key(request)
        now = time.monotonic()
        with _RATE_LOCK:
            if len(_RATE_BUCKETS) > 1000:  # forget clients with no request in the last minute (bounded memory)
                for k in [k for k, v in _RATE_BUCKETS.items() if not v or now - v[-1] >= 60.0]:
                    del _RATE_BUCKETS[k]
            hits = [t for t in _RATE_BUCKETS.get(client_key, []) if now - t < 60.0]
            if len(hits) >= rpm:
                _RATE_BUCKETS[client_key] = hits
                return JSONResponse(
                    status_code=429,
                    content={"detail": "rate limit exceeded"},
                    headers={"Retry-After": "60"},
                )
            hits.append(now)
            _RATE_BUCKETS[client_key] = hits
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Cache-Control", "no-store")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    return resp


def resolve_document(document_version_id: str, sha256: str, file_path: str | None, cp_id: str | None = None) -> str:
    """Where the stored file is (review fix 3). Production: the path comes from the DMS record in
    cov_document_upload, never from the caller. Local tests: a caller path is allowed only inside DPS_DOC_ROOT.
    The file's SHA-256 must match the request, so a job can only read the document it names."""
    path = None
    with ENG.connect() as c:
        if inspect(c).has_table("cov_document_upload"):
            row = (
                c.execute(
                    text("SELECT * FROM cov_document_upload WHERE document_version_id = :d"),
                    {"d": document_version_id},
                )
                .mappings()
                .first()
            )
            if not row or not row.get("storage_path"):
                raise HTTPException(404, "document_version_id not found in cov_document_upload")
            path = row["storage_path"]
            # P0 intake: the accepted version belongs to one case; a request for another CP never reaches it
            if cp_id and row.get("cp_id") and row["cp_id"] != cp_id:
                raise HTTPException(403, "document_version_id belongs to another counterparty")
            if row.get("sha256") and row["sha256"].lower() != sha256.lower():
                raise HTTPException(409, "sha256 does not match the accepted document version")
    if path is None:
        allowed_raw = (os.environ.get("DPS_ALLOWED_INPUT_ROOTS") or "").strip()
        root = os.environ.get("DPS_DOC_ROOT")
        roots = (
            [os.path.realpath(r) for r in allowed_raw.split(os.pathsep) if r.strip()]
            if allowed_raw
            else ([os.path.realpath(root)] if root else [])
        )
        if not roots or not file_path:
            raise HTTPException(400, "no DMS table and no DPS_DOC_ROOT/file_path for local use")
        real = os.path.realpath(file_path)
        ok = real.lower().endswith((".pdf", ".docx", ".xlsx", ".csv"))  # Stage 3: native formats through the parser
        inside = False
        for base in roots:
            try:
                if os.path.commonpath([real, base]) == base:
                    inside = True
                    break
            except ValueError:  # another drive (Windows): outside the root, a refusal, not a server error
                continue
        if not inside or not ok or not os.path.isfile(real):
            raise HTTPException(400, "file_path must be an existing PDF, DOCX, XLSX or CSV inside DPS_DOC_ROOT")
        path = real
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    if h.hexdigest() != sha256.lower():
        raise HTTPException(409, "sha256 does not match the stored document")
    return path


class JobIn(BaseModel):
    # sizes are the database columns' (V13; cov_document_upload ids are UUIDs): a value that cannot be stored is
    # refused at submit (422), never discovered by the worker after the model calls (found on MySQL; SQLite does
    # not enforce lengths)
    workflow: str = Field(max_length=16)
    document_version_id: str = Field(min_length=1, max_length=36)
    sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    file_path: str | None = None  # local tests only (inside DPS_DOC_ROOT); production uses cov_document_upload
    idempotency_key: str = Field(min_length=1, max_length=128)
    cp_id: str | None = Field(default=None, max_length=64)
    priority: str = Field(default="interactive", max_length=16)
    cp_currency: str | None = Field(default=None, max_length=8)
    as_of_date: date | None = None
    cycle_name: str | None = Field(default=None, max_length=64)
    second_extractor: bool = False


def _row(job) -> dict:
    d = dict(job)
    for k in ("counts_json", "timings_json", "document_version_ids"):
        if d.get(k):
            try:
                d[k] = json.loads(d[k])
            except ValueError:
                pass
    return {k: (str(v) if hasattr(v, "isoformat") else v) for k, v in d.items()}


def request_sha256(job: JobIn) -> str:
    """The canonical request an idempotency key is bound to: every field, normalised (workflow case-insensitive)."""
    body = {**job.model_dump(mode="json"), "workflow": job.workflow.lower(), "sha256": job.sha256.lower()}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def single_flight_key(job: JobIn) -> str:
    """Stage 4: the inputs that decide a job's answer, hashed (a finished job with the same key is reused). The
    document, workflow and spec; the DPS code and the pinned parser that produce the answer, so a code or parser
    change is never served an older result; the request fields that change it (currency, second reader); and, for
    CP-specific work, the CP context (Part 5.1, SIM-019). The model deployment
    and API version too: a model switch is never served the earlier model's result (audit 8 Dec 2026)."""
    from dps.extraction import extractor
    from dps.rules import reconcile
    from dps.service.worker import dps_code_sha256

    wf = job.workflow.lower()
    # P0 intake: a business result belongs to its accepted document version (identical bytes filed as another version
    # are another job)
    parts = [job.sha256.lower(), job.document_version_id, wf, SPEC_VERSION, dps_code_sha256(),
             reconcile.active_parser_id(), extractor.model_identity()]  # fmt: skip
    parts += [str(job.cp_currency or ""), str(bool(job.second_extractor))]
    if wf not in DOC_ONLY:
        parts += [str(job.cp_id), str(job.as_of_date)]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def answer_key(job: JobIn) -> str:
    """The inputs that decide a document's answer, without the CTS document id: the same bytes, workflow, spec, DPS
    code, parser and model (and, for CP-specific work, the CP) always give the same answer. Used to reuse a finished
    answer when the same file is uploaded again (DPS bug file point 5: the same file gives the same covenants and
    the same dpsKeys)."""
    from dps.extraction import extractor
    from dps.rules import reconcile
    from dps.service.worker import dps_code_sha256

    wf = job.workflow.lower()
    parts = [job.sha256.lower(), wf, SPEC_VERSION, dps_code_sha256(), reconcile.active_parser_id(),
             extractor.model_identity(), str(job.cp_currency or ""), str(bool(job.second_extractor))]  # fmt: skip
    if wf not in DOC_ONLY:
        parts += [str(job.cp_id), str(job.as_of_date)]
    return hashlib.sha256(("answer|" + "|".join(parts)).encode()).hexdigest()


@app.post("/dps/v1/jobs", status_code=202)
def submit(job: JobIn):
    wf = job.workflow.lower()
    if wf not in SUPPORTED_WORKFLOWS:
        raise HTTPException(422, f"unsupported workflow {job.workflow!r}; supported: {sorted(SUPPORTED_WORKFLOWS)}")
    # P0 intake: the accepted document version and its case are resolved and checked before any existing job is
    # returned (a request with an invalid binding never receives another request's result)
    path = resolve_document(job.document_version_id, job.sha256, job.file_path, job.cp_id)
    sf_key = single_flight_key(job)
    existing = _existing(job, sf_key)
    if existing is not None:
        return existing
    J = db.cov_dps_job
    jid = db.new_id()
    try:
        with ENG.begin() as c:
            c.execute(
                insert(J).values(
                    id=jid,
                    cp_id=job.cp_id,
                    workflow=wf,
                    priority=job.priority,
                    state="queued",
                    stage="queued",
                    single_flight_key=sf_key,
                    idempotency_key=job.idempotency_key[:128],
                    request_sha256=request_sha256(job),
                    document_version_ids=db.dumps(
                        [
                            {
                                "document_version_id": job.document_version_id,
                                "sha256": job.sha256,
                                "path": path,
                                "cp_currency": job.cp_currency,
                                "second_extractor": job.second_extractor,
                            }
                        ]
                    ),
                    as_of_date=job.as_of_date,
                    cycle_name=job.cycle_name,
                    spec_version=SPEC_VERSION,
                    result_revision=0,
                    attempt=0,
                    **db.audit_cols("spring"),
                )
            )
    except IntegrityError:
        # review fix 8: two requests raced; MySQL's unique active-flight key let only one insert win
        existing = _existing(job, sf_key)
        if existing is not None:
            return existing
        raise
    with ENG.connect() as c:
        return _row(c.execute(select(J).where(J.c.id == jid)).mappings().one())


REUSED = "reused"  # an alias row: an idempotency key answered by another request's active job (reused_from_job_id)


def _by_key(c, job: JobIn):
    """The answer for a key already recorded: its job (or, for an alias, the job that served it), or 409."""
    J = db.cov_dps_job
    same = c.execute(select(J).where(J.c.idempotency_key == job.idempotency_key)).mappings().first()
    if not same:
        return None
    # the key is bound to its first request: an identical retry gets the original job, anything else is a
    # conflict, never a silent reuse of a job made for a different request
    if same["request_sha256"] and same["request_sha256"] != request_sha256(job):
        raise HTTPException(409, "idempotency key already used with a different request")
    if same["state"] == REUSED and same["reused_from_job_id"]:
        target = c.execute(select(J).where(J.c.id == same["reused_from_job_id"])).mappings().one()
        return JSONResponse(_row(target) | {"reused": True}, status_code=200)
    return JSONResponse(_row(same), status_code=200)


def _existing(job: JobIn, sf_key: str):
    """The same request (idempotency key) or an active job for the same document (single-flight)."""
    J = db.cov_dps_job
    with ENG.begin() as c:
        known = _by_key(c, job)
        if known is not None:
            return known
        running = (
            c.execute(
                select(J).where(J.c.single_flight_key == sf_key, J.c.state.in_(ACTIVE)).order_by(J.c.created_date)
            )
            .mappings()
            .first()
        )
        if not running:
            return None
        changes = {}
        if running["cp_id"] is None and job.cp_id:
            changes["cp_id"] = job.cp_id  # link on Save (D36)
        if (
            job.priority == "interactive"
            and running["priority"] != "interactive"
            and running["state"] in ("queued", "running")
        ):
            changes["priority"] = "interactive"  # promotion (D77)
        if changes:
            c.execute(update(J).where(J.c.id == running["id"]).values(**changes, modified_date=db.now()))
            running = c.execute(select(J).where(J.c.id == running["id"])).mappings().one()
        # rehearsal finding (7 Dec 2026): record this key against the job that serves it, in V13's own columns (no
        # migration). A later request with this key and another body is then refused; the unique idempotency_key
        # settles a race, and the request that lost it is answered from the row that won
        try:
            with c.begin_nested():
                c.execute(insert(J).values(
                    id=db.new_id(), cp_id=running["cp_id"], workflow=running["workflow"],
                    priority=running["priority"], state=REUSED, stage=REUSED, single_flight_key=sf_key,
                    idempotency_key=job.idempotency_key[:128], request_sha256=request_sha256(job),
                    document_version_ids=db.dumps(running["document_version_ids"])
                    if not isinstance(running["document_version_ids"], str) else running["document_version_ids"],
                    spec_version=running["spec_version"], reused_from_job_id=running["id"], result_revision=0,
                    attempt=0, **db.audit_cols("spring"),
                ))  # fmt: skip
        except IntegrityError:
            running = None  # another request recorded this key first: answered below, from a fresh snapshot
        if running is not None:
            out = _row(running)
            out["reused"] = True
            return out
    # MySQL REPEATABLE READ: the transaction above still sees its first snapshot, without the winning row
    with ENG.connect() as c:
        known = _by_key(c, job)
    if known is None:
        raise HTTPException(409, "idempotency key race could not be resolved; retry the request")
    return known


@app.get("/dps/v1/jobs/{job_id}")
def get_job(job_id: str):
    J = db.cov_dps_job
    with ENG.connect() as c:
        r = c.execute(select(J).where(J.c.id == job_id)).mappings().first()
        if not r:
            raise HTTPException(404, "job not found")
        out = _row(r)
        if _bulk_deferred(r):  # the blocked result links its follow-up, once one was requested
            f = _full_exhibit_rows(c, full_exhibit_key(r))[:1]
            f = f[0] if f else None
            out["full_exhibit_job"] = f and {k: str(f[k]) for k in ("id", "state", "created_by", "created_date")}
    return out


# ---------- Batch 4b: "Extract full exhibit for review" (backlog P1 "Early blockers and incremental results")
class FullExhibitIn(BaseModel):
    requested_by: str = Field(min_length=1, max_length=50)  # the signed-in reviewer, as Spring relays them
    cp_id: str = Field(min_length=1, max_length=64)  # the counterparty the reviewer is authorized for


def _bulk_deferred(job) -> bool:
    try:
        reasons = json.loads(job["error_detail"] or "[]")
    except ValueError:
        return False
    return (
        job["workflow"] == "amendment"
        and job["state"] == "incomplete"
        and any(str(x).startswith("PREFLIGHT_BULK_DEFERRED") for x in reasons)
    )


def full_exhibit_key(job) -> str:
    """One follow-up per source and context: the immutable document version and its SHA-256, the counterparty, the
    plus the spec, DPS code and pinned parser (as
    single_flight_key: a code change is never served an older result), and the model identity (a model switch is
    never served the earlier model's result). Not the source job id: a second blocked job for the same document and
    context reuses the same follow-up."""
    from dps.extraction import extractor
    from dps.rules import reconcile
    from dps.service.worker import dps_code_sha256

    doc = json.loads(job["document_version_ids"])[0]
    parts = [
        "full-exhibit",
        doc["document_version_id"],
        doc["sha256"].lower(),
        str(job["cp_id"]),
        SPEC_VERSION,
        dps_code_sha256(),
        reconcile.active_parser_id(),
        extractor.model_identity(),
    ]
    return "full-exhibit:" + hashlib.sha256("|".join(parts).encode()).hexdigest()


def _full_exhibit_rows(c, key: str) -> list:
    """Every follow-up filed under `key`, newest first: the first under the key itself, re-runs (after one ended
    failed_retry or cancelled) under "<key>:<n>" because idempotency_key is unique over the whole table."""
    J = db.cov_dps_job
    q = select(J).where((J.c.idempotency_key == key) | J.c.idempotency_key.like(key + ":%"))
    return list(c.execute(q.order_by(J.c.created_date.desc(), J.c.idempotency_key.desc())).mappings())


@app.post("/dps/v1/jobs/{job_id}/full-exhibit", status_code=202)
def request_full_exhibit(job_id: str, req: FullExhibitIn):
    """A reviewer asks for the bulk extraction the preflight deferred on a redline amendment. A separate job linked
    to the blocked one; the blocked result is never changed. The follow-up reads the whole document, keeps the
    redline blocker, and stays incomplete: its obligations and candidate changes are review evidence only and can
    never be applied (apply_amendment requires an approvable job). Repeats reuse the same follow-up while it is
    active; once it ended (failed_retry, cancelled, ...) a new one is filed under the key plus a numeric suffix."""
    J = db.cov_dps_job
    with ENG.connect() as c:
        src = c.execute(select(J).where(J.c.id == job_id)).mappings().first()
    if not src:
        raise HTTPException(404, "job not found")
    if src["cp_id"] != req.cp_id:  # the request's counterparty context must be the job's own
        raise HTTPException(403, "job belongs to another counterparty")
    if not _bulk_deferred(src):
        raise HTTPException(409, "only an amendment blocked by the preflight has a deferred full extraction")
    key = full_exhibit_key(src)
    new_key = key

    def reuse():
        nonlocal new_key
        with ENG.begin() as c:
            rows = _full_exhibit_rows(c, key)
            # a finished follow-up always ends "incomplete" (review-only): reused; an ended one (failed_*, cancelled)
            # is not, so the reviewer can run it again
            same = next((r for r in rows if r["state"] in ACTIVE | {"incomplete"}), None)
            if not same:
                new_key = key if not rows else f"{key}:{len(rows) + 1}"
                return None
            # the job keeps its first requester (created_by/created_date); each click is CTS's audit_log (CTS-LATER.md)
            out = _row(same)
        out["reused"] = True
        return JSONResponse(out, status_code=200)

    existing = reuse()
    if existing is not None:
        return existing
    doc = json.loads(src["document_version_ids"])[0]
    path = resolve_document(doc["document_version_id"], doc["sha256"], doc.get("path"))  # same bytes, re-verified
    jid, now = db.new_id(), db.now()
    try:
        with ENG.begin() as c:
            c.execute(
                insert(J).values(
                    id=jid,
                    cp_id=src["cp_id"],
                    workflow="amendment",
                    priority=src["priority"],
                    state="queued",
                    stage="queued",
                    single_flight_key=new_key[:128],
                    idempotency_key=new_key,
                    request_sha256=hashlib.sha256(new_key.encode()).hexdigest(),
                    document_version_ids=db.dumps(
                        [
                            {
                                **doc,
                                "path": path,
                                "mode": "full_exhibit",
                                "follow_up_of": job_id,
                                "requested_by": req.requested_by,
                                "requested_at": str(now),
                            }
                        ]
                    ),
                    as_of_date=src["as_of_date"],
                    cycle_name=src["cycle_name"],
                    spec_version=SPEC_VERSION,
                    result_revision=0,
                    attempt=0,
                    **db.audit_cols(req.requested_by),
                )
            )
    except IntegrityError:  # two requests raced: the unique idempotency key let one insert win
        existing = reuse()
        if existing is not None:
            return existing
        raise
    with ENG.connect() as c:
        return _row(c.execute(select(J).where(J.c.id == jid)).mappings().one())


EVENTS_MAX_S = 60  # one stream holds one server thread at most this long; the browser then reconnects by itself
EVENTS_RETRY_MS = 1000


def event_stream(job_id: str, max_s: float = EVENTS_MAX_S, poll_s: float = 0.5):
    """Server-sent events: one event whenever the job's state, stage or counts change (polled, so it works across
    separate worker processes). A plain generator, so the framework runs it in a worker thread and the database call
    never blocks other requests (review fix 7). Audit 8 Dec 2026: a stream used to poll for up to 30 minutes, so about
    40 open review screens took every server thread and submit stopped answering; a stream now ends after `max_s`
    and the `retry:` line makes the browser's EventSource reconnect, receiving the current state again."""
    yield f"retry: {EVENTS_RETRY_MS}\n\n"
    last = None
    for _ in range(max(1, int(max_s / poll_s))):
        with ENG.connect() as c:
            r = c.execute(
                select(db.cov_dps_job.c.state, db.cov_dps_job.c.stage, db.cov_dps_job.c.counts_json).where(
                    db.cov_dps_job.c.id == job_id
                )
            ).first()
        if r is None:
            yield 'event: error\ndata: {"error": "job not found"}\n\n'
            return
        cur = (r.state, r.stage, r.counts_json)
        if cur != last:
            payload = json.dumps({"state": r.state, "stage": r.stage, "counts": r.counts_json})
            yield f"data: {payload}\n\n"
            last = cur
        # review_ready while the parser reconciles is not the end: the stream ends at approvable or blocked
        if (r.state == "review_ready" and r.stage != "reconciling") or r.state in (
            "approvable",
            "incomplete",
            "failed_source",
            "failed_retry",
            "cancelled",
            "withdrawn",
        ):
            return
        time.sleep(poll_s)


@app.get("/dps/v1/jobs/{job_id}/events")
def events(job_id: str):
    return StreamingResponse(event_stream(job_id), media_type="text/event-stream")


@app.post("/dps/v1/jobs/{job_id}/cancel")
def cancel(job_id: str):
    J = db.cov_dps_job
    with ENG.begin() as c:
        n = c.execute(
            update(J)
            .where(J.c.id == job_id, J.c.state.in_(("queued", "running")))
            .values(state="cancelled", stage="cancelled", modified_date=db.now())
        ).rowcount
    if not n:
        raise HTTPException(409, "job is not queued or running")
    return {"id": job_id, "state": "cancelled"}


EVIDENCE_SCALE = (0.5, 3.0)


@app.get("/dps/v1/evidence/{fact_id}")
def evidence(fact_id: str, scale: float = 1.4):
    """Page image of a fact's source page (the viewer draws the highlight from page_no / bbox). The zoom is bounded
    (audit 8 Dec 2026): scale=50 rendered a huge bitmap while holding the process-wide PDFium lock the worker needs."""
    import pypdfium2 as pdfium

    if not EVIDENCE_SCALE[0] <= scale <= EVIDENCE_SCALE[1]:  # also refuses NaN
        raise HTTPException(422, f"scale must be between {EVIDENCE_SCALE[0]} and {EVIDENCE_SCALE[1]}")

    F, J = db.cov_dps_fact, db.cov_dps_job
    with ENG.connect() as c:
        r = c.execute(
            select(F.c.page_no, F.c.quote, F.c.reasons_json, J.c.document_version_ids)
            .join(J, J.c.id == F.c.job_id)
            .where(F.c.id == fact_id)
        ).first()
    if not r or not r.page_no:
        raise HTTPException(404, "fact or page not found")
    path = json.loads(r.document_version_ids)[0]["path"]
    from dps.extraction import fast_pass

    if path.lower().endswith(fast_pass.NATIVE):
        return _native_evidence(path, r.page_no, r.quote or "", r.reasons_json)
    from dps.parsing.pdf_lock import PDFIUM_LOCK

    with PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(path)
        img = pdf[r.page_no - 1].render(scale=scale).to_pil()
        pdf.close()
    b = io.BytesIO()
    img.save(b, "PNG")
    return Response(b.getvalue(), media_type="image/png")


@app.get("/dps/v1/covenant-evidence/{evidence_id}")
def covenant_evidence(evidence_id: str):
    """What the View button shows for one covenant DPS sent to CTS (snapshotJson.evidenceId): the document (name, type,
    sha256), and per cited sentence its page (1 = first page), pageSize and boxes (PDF points, origin top-left), quote,
    section and, for Word / Excel / CSV, its locator; plus the threshold schedule, amendment changes and the "please
    check" reasons. Read from DPS's unified store (cov_dps_evidence, committed before CTS got the evidenceId)."""
    from dps.service.repo import get_repo

    detail = get_repo().evidence(evidence_id)
    if detail is None:
        raise HTTPException(404, "evidence not found")
    return detail


@app.get("/dps/v1/cts-jobs/{cts_job_id}/covenant-evidence")
def cts_job_evidence(cts_job_id: str):
    """All evidence of one CTS document job in one call (the CTS screen builds its review list from it): one entry per
    covenant row DPS sent, with the term, metric, condition, quote, page, boxes and the "please check" reasons."""
    from dps.service.repo import get_repo

    return {"ctsJobId": cts_job_id, "items": get_repo().evidence_for_cts_job(cts_job_id)}


@app.get("/dps/v1/deal-graph/{cp_id}")
def deal_graph(cp_id: str):
    """The cp_id's OKF v0.3 deal graph (V3 spec 11.3): DPS's read-only view of what it extracted from every committed
    document of the counterparty, in chronological order. 404 when DPS_ENABLE_OKF_EXPORT is off or none is stored."""
    from dps.export import okf_graph
    from dps.service.repo import get_repo

    graph = get_repo().deal_graph(cp_id) if okf_graph.enabled() else None
    if graph is None:
        raise HTTPException(404, "deal graph not found")
    return graph


def _native_evidence(path: str, unit: int, quote: str, reasons_json: str | None) -> dict:
    """Release push: the exact source of a fact read from a DOCX, XLSX or CSV original (the PDF page image does not
    exist): the Word block, the sheet cell with its formula, cached-value status and number format, or the CSV
    record, with the source text there. The stored locator is used; a fact without one is placed from its quote."""
    from dps.extraction import fast_pass

    fmt = path.lower().rsplit(".", 1)[-1]
    where = next((x.split(":", 1)[1] for x in json.loads(reasons_json or "[]") if str(x).startswith("SOURCE_LOCATOR:")),
                 None) or fast_pass.locate(path, unit, quote)  # fmt: skip
    pages, spans = fast_pass.units(path)
    body = pages[unit - 1].text if 1 <= unit <= len(pages) else ""
    words = quote.split()[:8]
    m = re.search(r"\s+".join(map(re.escape, words)), body) if words else None
    text = None
    if where and where.startswith("docx_block:"):
        bid = where.split(":")[1]
        text = next((body[a:b] for a, b, block, _ in spans[unit - 1] if block == bid), None)
    elif m:
        start = body.rfind(chr(10), 0, m.start()) + 1
        end = body.find(chr(10), m.end())
        text = body[start : end if end >= 0 else len(body)]
    out = {"format": fmt, "unit": unit, "locator": where, "quote": quote, "source_text": text}
    if where and where.startswith("xlsx_cell:"):
        formula, cache, number_format = fast_pass.cell(path, where.split(":", 1)[1]) or (None, None, None)
        out["cell"] = {"formula": formula, "cache_status": cache, "number_format": number_format}
    if not where or text is None:
        raise HTTPException(404, f"source location not found in the {fmt} original")
    return out


def _exact(val, reasons_json: str | None, corrected: bool) -> str | None:
    """The exact decimal of a served value: a derived ratio's full quotient when storage rounded it (and no reviewer
    replaced the value), otherwise the stored or corrected value, normalised so 1.200000 and 1.2 are one value."""
    from decimal import Decimal, InvalidOperation

    if val is None:
        return None
    if not corrected:
        for r in json.loads(reasons_json or "[]"):
            if str(r).startswith("DERIVED_EXACT:"):
                return r.split(":", 1)[1]
    try:
        d = Decimal(str(val))
    except InvalidOperation:
        return str(val)
    return format(d.normalize(), "f")


def _reconciled_job(state: str, stage: str | None, detail: str | None, route_confirmed: bool = False) -> bool:
    """A job whose facts may be served: reconciled with the parser, or blocked only by critical evidence (each such
    fact then needs the checker's confirmation, checked per fact). Superseded, withdrawn, incomplete, failed and
    still-reconciling jobs are never served. Batch 5c: a job whose document type was not confirmed is served only
    for facts carrying an authorized checker's route confirmation."""
    if state == "approvable":
        return True
    if state != "review_ready" or stage not in ("reconcile_blocked", "route_unconfirmed"):
        return False
    try:
        blockers = json.loads(detail or "[]")
    except ValueError:
        return False
    rest = [b for b in blockers if not str(b).startswith("ROUTE_UNCONFIRMED")]
    if len(rest) < len(blockers) and not route_confirmed:
        return False
    if stage == "route_unconfirmed":
        return not rest
    return bool(rest) and all(str(b).startswith("CRITICAL_EVIDENCE_UNRESOLVED") for b in rest)


@app.post("/api/data/values")
def data_values(req: dict):
    """Spring's REST data-source contract: confirmed or corrected financial observations, every dated point in
    [from, to] (D65, D68). Only eligible facts are served: from the job's published revision (not provisional, not
    an earlier attempt), of a reconciled job (not superseded or withdrawn), reviewed (accepted / edited), and, for a
    fact the parser could not confirm, confirmed by the checker. Eligible facts that disagree on one key and date
    are not served: they are listed under `conflicts` with every candidate and source."""
    F, J = db.cov_dps_fact, db.cov_dps_job
    frm, to, keys = req.get("from"), req.get("to"), req.get("keys") or []
    q = (
        select(
            F,
            J.c.state.label("job_state"),
            J.c.stage.label("job_stage"),
            J.c.error_detail.label("job_detail"),
            J.c.parse_run_id.label("parse_run_id"),
        )
        .join(J, J.c.id == F.c.job_id)
        .where(
            F.c.cp_id == req.get("cpId"),
            F.c.fact_kind == "observation",
            F.c.metric_code.in_(keys),
            F.c.stage == "review_ready",
            F.c.revision == J.c.result_revision,
            # only a checker's decision makes a fact servable (audit 8 Dec 2026: an "or state == verified" branch
            # would have served unreviewed and rejected facts the moment any code set that state)
            F.c.review_status.in_(("accepted", "edited")),
        )
    )
    if to:
        q = q.where(F.c.as_of_date <= to)
    if frm:
        q = q.where(F.c.as_of_date >= frm)
    cands: dict[tuple[str, str], list[dict]] = {}
    changed = None
    with ENG.connect() as c:
        for r in c.execute(q.order_by(F.c.as_of_date)).mappings():
            corrected = {}
            if r["corrected_json"]:
                try:
                    corrected = json.loads(r["corrected_json"])
                except ValueError:
                    corrected = {}
            route_ok = bool((corrected.get("route") or {}).get("confirmed"))
            if not _reconciled_job(r["job_state"], r["job_stage"], r["job_detail"], route_ok):
                continue
            if r["state"] == "unresolved" and not corrected.get("evidence_confirmed"):
                continue  # the parser could not confirm it and no checker has
            val = corrected.get("value", r["num_value"])
            try:
                tags = json.loads(r["str_value"] or "{}")
            except ValueError:
                tags = {}
            cands.setdefault((str(r["as_of_date"]), r["metric_code"]), []).append(
                {
                    "value": float(val) if val is not None else None,
                    # release push: the exact decimal as text, additive to the float Spring reads today; conflicts are
                    # decided on it (two values a float cannot tell apart are still two values)
                    "valueExact": _exact(val, r["reasons_json"], "value" in corrected),
                    # what Spring must check before comparing, and the exact source of the value
                    "meta": {
                        "fact_id": r["id"],
                        "job_id": r["job_id"],
                        "revision": r["revision"],
                        "document_version_id": r["document_version_id"],
                        "parse_run_id": r["parse_run_id"],
                        "page": r["page_no"],
                        "currency": r["currency"],
                        "scale": r["scale"],
                        "entity": tags.get("entity"),
                        # batch 11: a basis an authorized checker recorded, with its citation, else the source's own
                        "basis": (corrected.get("basis") or {}).get("value") or tags.get("basis"),
                    },
                }
            )
            stamp = r["reviewed_at"] or r["modified_date"]
            changed = max(changed, stamp) if changed and stamp else (stamp or changed)
    points, meta, conflicts = {}, {}, []
    for (d, key), cs in sorted(cands.items()):
        # agreement means the same value, currency, scale, basis AND reporting entity: equal amounts reported by
        # two different entities are a conflict, not a confirmation
        distinct = {
            (
                x["valueExact"],
                x["meta"]["currency"],
                x["meta"]["scale"],
                x["meta"]["basis"],
                " ".join((x["meta"]["entity"] or "").lower().split()),
            )
            for x in cs
        }
        if len(distinct) > 1:
            conflicts.append({"asOfDate": d, "key": key, "candidates": cs})
            continue
        pick = sorted(cs, key=lambda x: x["meta"]["fact_id"])[0]  # agreeing duplicates: one stable source
        points.setdefault(d, {})[key] = pick["value"]
        meta.setdefault(d, {})[key] = {**pick["meta"], "agreeing_sources": len(cs), "valueExact": pick["valueExact"]}
    if not frm and points:  # no 'from' => only the latest point <= to
        last = max(points)
        points = {last: points[last]}
    present = {k for v in points.values() for k in v}
    return {
        "cpId": req.get("cpId"),
        "points": [{"asOfDate": d, "values": v, "meta": meta.get(d, {})} for d, v in sorted(points.items())],
        "missingKeys": [k for k in keys if k not in present],
        "sourceChangedAt": changed.isoformat() + "Z" if changed else None,
        "conflicts": conflicts,  # additive: Spring's DTOs ignore unknown fields; a conflicted key is not served
    }


@app.get("/dps/v1/health")
def health():
    return {"status": "ok", "spec_version": SPEC_VERSION}


@app.get("/dps/v1/ready")
def ready():
    """Ready to take jobs: the engine database answers."""
    with ENG.connect() as c:
        c.execute(select(func.count()).select_from(db.cov_dps_job))
    return {"ready": True}


@app.get("/dps/v1/metrics")
def metrics():
    J = db.cov_dps_job
    with ENG.connect() as c:
        rows = c.execute(select(J.c.state, func.count()).group_by(J.c.state)).all()
    return {"jobs_by_state": {s: n for s, n in rows}}
