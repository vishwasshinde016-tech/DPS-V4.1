"""Fake CTS: the CTS side of the DPS integration, for local tests only. NOT production code; never deployed.
Delete the whole `tests/fakes/fake_cts_api/` folder when DPS runs against the real CTS: DPS itself (src/dps) never imports it.

What is copied from the CTS developer (contract of 8 Dec 2026, API mail of 10 Dec 2026, meetings 9-10 Dec 2026):
- `cov_document_upload` and `cov_document_job` (job_id, doc_id, document_location, cp_id, status, type_of_job,
  created_at, updated_at, error_message). Core inserts a job with status PENDING.
- `POST /api/v1/auth/login` {username, password} -> {accessToken, accessTokenExpiresAt, refreshToken,
  refreshTokenExpiresAt, roles, userId, username}; the access token lives 15 minutes (FAKE_CTS_TOKEN_MINUTES).
- `POST /api/v1/document-jobs/{jobId}/intermediate-covenants` with `Authorization: Bearer <accessToken>`:
  {cpId, items[]} -> 200 {jobId, cpId, createdCount, updatedCount}. Checks: 401 without a valid token; 404 when
  jobId is not in cov_document_job; 400 when cpId is not that job's cp_id, items is empty, an enum value is wrong,
  a date is malformed, or a text is longer than its column. covenantId is generated here when the item has none
  (Covenant Service generates it); this fake builds it from snapshotJson.dpsKey, so a re-sent covenant updates its row.
  onboardingStatus defaults to ACTIVE, thresholdSource to MASTER.

What is OUR PROPOSAL (agreed by the architect, A2; spec not given yet, O8):
- `POST /api/v1/document-jobs/{jobId}/staging-values` (monitoring figures).
There is no approved-covenants endpoint: DPS reads no approved covenants (meetings 9-10 Dec 2026).
Command line: `python -m fake_cts_api --help` (serve, add-job, show).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sqlite3
import sys
import threading
import uuid
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

TS = "%Y-%m-%d %H:%M:%S"
TOKEN_MINUTES = float(os.environ.get("FAKE_CTS_TOKEN_MINUTES") or 15)  # the sample: 15-minute access token
SIZES = {"snapshotJson": 4000, "conditionExpression": 2000, "cronExpression": 64}  # column sizes (B19, D4)
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")  # startDate, endDate (LocalDate)
INSTANT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")  # effectiveDate, maturityDate (Instant)
ENUMS = {
    "frequency": {"DAILY", "WEEKLY", "MONTHLY", "QUARTERLY", "YEARLY", "CUSTOM"},
    "onboardingStatus": {"ACTIVE", "SUSPENDED", "EXPIRED"},
    "conditionType": {"PRECEDENT", "SUBSEQUENT"},
    "classification": {"EXTERNAL", "INTERNAL"},
    "thresholdSource": {"MASTER", "USER", "ML"},
}
COLUMNS = {  # request field -> column of cov_applied_covenant_intermediate
    "frequency": "frequency", "cronExpression": "cron_expression", "startDate": "start_date", "endDate": "end_date",
    "onboardingStatus": "onboarding_status", "snapshotJson": "snapshot_json",
    "conditionExpression": "condition_expression", "conditionType": "condition_type",
    "classification": "classification", "thresholdSource": "threshold_source", "effectiveDate": "effective_date",
    "maturityDate": "maturity_date",
}  # fmt: skip

SCHEMA = """
CREATE TABLE IF NOT EXISTS cov_document_upload (
    id TEXT PRIMARY KEY, cp_id TEXT NOT NULL, file_name TEXT NOT NULL, document_location TEXT NOT NULL,
    sha256 TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cov_document_job (
    job_id TEXT PRIMARY KEY, doc_id TEXT NOT NULL REFERENCES cov_document_upload(id), document_location TEXT NOT NULL,
    cp_id TEXT NOT NULL, status TEXT, type_of_job TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT,
    error_message TEXT, doc_sha256 TEXT);
CREATE TABLE IF NOT EXISTS cov_applied_covenant_intermediate (
    id TEXT PRIMARY KEY, cp_id TEXT NOT NULL, covenant_id TEXT NOT NULL, job_id TEXT NOT NULL,
    frequency TEXT, cron_expression TEXT, start_date TEXT, end_date TEXT, onboarding_status TEXT, snapshot_json TEXT,
    condition_expression TEXT, condition_type TEXT, classification TEXT, threshold_source TEXT, effective_date TEXT,
    maturity_date TEXT, writes INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    UNIQUE (cp_id, covenant_id));
CREATE TABLE IF NOT EXISTS cov_staging_value (
    job_id TEXT NOT NULL, item_key TEXT NOT NULL, cp_id TEXT NOT NULL, payload_json TEXT NOT NULL,
    writes INTEGER NOT NULL DEFAULT 1, updated_at TEXT NOT NULL, PRIMARY KEY (job_id, item_key));
"""
EXTRAS = """
CREATE UNIQUE INDEX IF NOT EXISTS uk_document_job_active ON cov_document_job (doc_id)
    WHERE status IS NULL OR status IN ('PENDING', 'IN_PROGRESS');
"""


def _now() -> str:
    # the text form DPS writes, so times compare as text in SQLite
    return datetime.now(UTC).replace(tzinfo=None).strftime(TS)


def connect(path: str | Path, extras: bool = False, int_job_id: bool = False) -> sqlite3.Connection:
    c = sqlite3.connect(str(path), timeout=30, check_same_thread=False, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript(SCHEMA.replace("job_id TEXT PRIMARY KEY", "job_id INTEGER PRIMARY KEY") if int_job_id else SCHEMA)
    cols = {r[1] for r in c.execute("PRAGMA table_info(cov_document_job)")}
    if "error_message" not in cols:  # an older file
        c.execute("ALTER TABLE cov_document_job ADD COLUMN error_message TEXT")
    if "doc_sha256" not in cols:  # CTS Point 16: the upload's fingerprint travels with the job
        c.execute("ALTER TABLE cov_document_job ADD COLUMN doc_sha256 TEXT")
    if extras:  # one active job per document (the UI blocks a second upload; C4)
        c.executescript(EXTRAS)
    return c


# ---------- what Core does around DPS (test helpers) ----------


def add_document(db: str | Path, src: str | Path, cp_id: str, with_sha: bool = True) -> str:
    """The user's upload: metadata in cov_document_upload; the file stays at its document_location."""
    src = Path(src).resolve()
    did = str(uuid.uuid4())
    sha = hashlib.sha256(src.read_bytes()).hexdigest() if with_sha else None
    with connect(db) as c:
        c.execute("INSERT INTO cov_document_upload VALUES (?,?,?,?,?,?)", (did, cp_id, src.name, str(src), sha, _now()))
    return did


def add_job(db: str | Path, doc_id: str, cp_id: str, type_of_job: str, status: str | None = "PENDING") -> str:
    """Core's insert after an upload: a new job with status PENDING (D1). An INTEGER job_id is numbered by the
    database (returned as text)."""
    with connect(db) as c:
        loc, sha = c.execute("SELECT document_location, sha256 FROM cov_document_upload WHERE id = ?", (doc_id,)).fetchone()
        cols = c.execute("PRAGMA table_info(cov_document_job)").fetchall()
        numbered = any(r[1] == "job_id" and r[2].upper() == "INTEGER" for r in cols)
        jid = None if numbered else str(uuid.uuid4())
        cur = c.execute(
            "INSERT INTO cov_document_job (job_id, doc_id, document_location, cp_id, status, type_of_job, created_at,"
            " updated_at, doc_sha256) VALUES (?,?,?,?,?,?,?,?,?)",
            (jid, doc_id, loc, cp_id, status, type_of_job, _now(), _now(), sha),
        )
    return str(cur.lastrowid) if numbered else jid


def job(db: str | Path, job_id: str) -> dict:
    with connect(db) as c:
        return dict(c.execute("SELECT * FROM cov_document_job WHERE job_id = ?", (job_id,)).fetchone())


def covenants(db: str | Path, job_id: str) -> list[dict]:
    with connect(db) as c:
        rows = c.execute(
            "SELECT * FROM cov_applied_covenant_intermediate WHERE job_id = ? ORDER BY covenant_id", (job_id,)
        ).fetchall()
    return [{**dict(r), "snapshot": json.loads(r["snapshot_json"] or "{}")} for r in rows]


def staging_values(db: str | Path, job_id: str) -> list[dict]:
    with connect(db) as c:
        rows = c.execute("SELECT * FROM cov_staging_value WHERE job_id = ? ORDER BY item_key", (job_id,)).fetchall()
    return [{**dict(r), "payload": json.loads(r["payload_json"])} for r in rows]


def item_errors(it: dict) -> list[str]:
    """What the CTS request validation would refuse in one callback item (400)."""
    out = []
    for f in ("startDate", "endDate"):
        if it.get(f) is not None and not DATE.match(str(it[f])):
            out.append(f"{f} must be YYYY-MM-DD")
    for f in ("effectiveDate", "maturityDate"):
        if it.get(f) is not None and not INSTANT.match(str(it[f])):
            out.append(f"{f} must be an ISO instant such as 2026-12-01T00:00:00Z")
    for f, n in SIZES.items():
        if it.get(f) is not None and len(str(it[f])) > n:
            out.append(f"{f} is longer than {n} characters")
    if it.get("snapshotJson") is not None:
        try:
            json.loads(it["snapshotJson"])
        except (TypeError, ValueError):
            out.append("snapshotJson must be JSON text")
    return out


# ---------- the HTTP side DPS calls ----------


class _Handler(BaseHTTPRequestHandler):
    db: str = ""
    token: str = ""
    user: str | None = None
    password: str | None = None
    calls: list = []
    issued: dict = {}  # access token -> expiry (UTC)

    def log_message(self, *a):  # quiet test output
        pass

    def _auth(self) -> bool:
        got = self.headers.get("Authorization", "")
        tok = got[7:] if got.startswith("Bearer ") else ""
        live = self.issued.get(tok)
        ok = (bool(self.token) and hmac.compare_digest(got, f"Bearer {self.token}")) or bool(
            live and live > datetime.now(UTC)
        )
        if not ok:
            self._json(401, {"error": "missing or wrong token"})
        return ok

    def _json(self, code: int, body) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _parts(self) -> list[str]:
        return [unquote(p) for p in urlparse(self.path).path.strip("/").split("/")]

    def do_GET(self):  # noqa: N802 - http.server API
        if not self._auth():
            return None
        p = self._parts()
        self.calls.append(("GET", "/".join(p[:3])))
        return self._json(404, {"error": "no such endpoint"})

    def do_POST(self):  # noqa: N802 - http.server API
        # read the whole body before any answer: answering first makes Windows reset the client's connection
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        p = self._parts()
        if p == ["api", "v1", "auth", "login"]:
            self.calls.append(("POST", "login"))
            try:
                creds = json.loads(raw or b"{}")
            except ValueError:
                creds = {}
            ok = bool(self.user) and creds.get("username") == self.user and creds.get("password") == self.password
            if not ok:
                return self._json(401, {"error": "Invalid credentials"})
            now = datetime.now(UTC)
            exp, rexp = now + timedelta(minutes=TOKEN_MINUTES), now + timedelta(days=7)
            tok = "fake-" + uuid.uuid4().hex
            self.issued[tok] = exp
            iso = "%Y-%m-%dT%H:%M:%S.%f000Z"  # 9 fraction digits, as in the developer's sample
            return self._json(200, {"accessToken": tok, "accessTokenExpiresAt": exp.strftime(iso),
                                    "refreshToken": "fake-refresh-" + uuid.uuid4().hex,
                                    "refreshTokenExpiresAt": rexp.strftime(iso),
                                    "roles": ["ADMIN"], "userId": str(uuid.uuid5(uuid.NAMESPACE_DNS, self.user)),
                                    "username": self.user})  # fmt: skip
        if not self._auth():
            return None
        kind = p[4] if len(p) == 5 else ""
        self.calls.append(("POST", kind))
        if p[:3] != ["api", "v1", "document-jobs"] or kind not in ("intermediate-covenants", "staging-values"):
            return self._json(404, {"error": "no such endpoint"})
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            return self._json(400, {"error": "body is not JSON"})
        job_id = p[3]
        with connect(self.db) as c:
            j = c.execute("SELECT cp_id FROM cov_document_job WHERE job_id = ?", (job_id,)).fetchone()
            if not j:
                return self._json(404, {"error": "Document job not found"})
            if body.get("cpId") != j["cp_id"]:
                return self._json(400, {"error": "cpId does not match the document job"})
            items = body.get("items")
            if not isinstance(items, list) or not items:  # @NotEmpty
                return self._json(400, {"error": "items must be a non-empty list"})
            if kind == "staging-values":  # PROPOSAL (R3)
                for it in items:
                    c.execute(
                        "INSERT INTO cov_staging_value (job_id, item_key, cp_id, payload_json, updated_at)"
                        " VALUES (?,?,?,?,?) ON CONFLICT (job_id, item_key) DO UPDATE SET"
                        " payload_json = excluded.payload_json, writes = writes + 1, updated_at = excluded.updated_at",
                        (job_id, it["key"], j["cp_id"], json.dumps(it), _now()),
                    )
                return self._json(200, {"jobId": job_id, "cpId": j["cp_id"], "savedCount": len(items)})
            for it in items:
                if not it.get("covenantId"):
                    try:
                        key = json.loads(it.get("snapshotJson") or "{}").get("dpsKey")
                    except ValueError:
                        key = None
                    it["covenantId"] = key or str(uuid.uuid4())
                for field, allowed in ENUMS.items():
                    if it.get(field) is not None and it[field] not in allowed:
                        return self._json(400, {"error": f"{field} must be one of {sorted(allowed)}"})
                bad = item_errors(it)
                if bad:
                    return self._json(400, {"error": "; ".join(bad)})
            created = updated = 0
            c.execute("BEGIN")
            for it in items:
                vals = {col: it.get(f) for f, col in COLUMNS.items()}
                vals["onboarding_status"] = vals["onboarding_status"] or "ACTIVE"  # API default (09/12)
                vals["threshold_source"] = vals["threshold_source"] or "MASTER"  # service default (09/12)
                old = c.execute(
                    "SELECT id FROM cov_applied_covenant_intermediate WHERE cp_id = ? AND covenant_id = ?",
                    (j["cp_id"], it["covenantId"]),
                ).fetchone()
                if old:
                    sets = ", ".join(f"{k} = ?" for k in vals)
                    c.execute(
                        f"UPDATE cov_applied_covenant_intermediate SET {sets}, job_id = ?, writes = writes + 1,"  # noqa: S608
                        " updated_at = ? WHERE id = ?",
                        (*vals.values(), job_id, _now(), old["id"]),
                    )
                    updated += 1
                else:
                    marks = ", ".join("?" * len(vals))
                    c.execute(
                        f"INSERT INTO cov_applied_covenant_intermediate (id, cp_id, covenant_id, job_id,"  # noqa: S608
                        f" {', '.join(vals)}, created_at, updated_at) VALUES (?,?,?,?,{marks},?,?)",
                        (str(uuid.uuid4()), j["cp_id"], it["covenantId"], job_id, *vals.values(), _now(), _now()),
                    )
                    created += 1
            c.execute("COMMIT")
        return self._json(200, {"jobId": job_id, "cpId": j["cp_id"], "createdCount": created, "updatedCount": updated})


_SERVERS: dict[str, type] = {}


def calls(db: str | Path) -> list[tuple[str, str]]:
    """(method, endpoint) of every call the fake CTS serving `db` received."""
    return list(_SERVERS[str(db)].calls)


def serve(db: str | Path, token: str, port: int = 0, extras: bool = False, int_job_id: bool = False,
          user: str | None = None, password: str | None = None) -> tuple[ThreadingHTTPServer, str]:  # fmt: skip
    """Start the fake CTS API in a background thread; returns (server, gateway base url). Stop with shutdown().
    With `user` and `password`, POST /api/v1/auth/login hands out `token`."""
    connect(db, extras, int_job_id).close()
    handler = type("FakeCts", (_Handler,), {"db": str(db), "token": token, "calls": [], "user": user,
                                            "password": password, "issued": {}})  # fmt: skip
    _SERVERS[str(db)] = handler
    srv = ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=srv.serve_forever, daemon=True, name="fake-cts").start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


if __name__ == "__main__":
    from fake_cts_api.__main__ import main

    sys.exit(main())
