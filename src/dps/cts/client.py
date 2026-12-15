"""CTS gateway HTTP client, token encryption at rest, error sanitization, and work folder resolution."""

from __future__ import annotations

import hashlib
import http.client
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from dps.observability import telemetry, tracing
from dps.service.repo import get_repo, utcnow

log = logging.getLogger("dps.bridge")

TOKEN_MARGIN_S = 120  # log in again when the access token has less than this left
AUTH_PAUSE_S = 300  # the gateway refused DPS's token: no job is taken for this long
GENERIC_MESSAGE = "DPS could not process this document; please upload it again"
NOT_AVAILABLE = (404, 405, 501)  # a proposed endpoint answering this is not there (yet)
MESSAGE_MAX = 240  # error_message: one sanitized line (spec 5.1 item 3)

_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")
_SQL = re.compile(r"\b(?:SELECT|INSERT INTO|UPDATE|DELETE FROM|CREATE TABLE|DROP TABLE)\b.*")
_PATH = re.compile(r"(?:[A-Za-z]:[\\/]|\\\\|(?<![\w.])/(?:[^\s/;,'\"()]+/)+)[^\s;,'\"()]*")
MISSING = object()


class Lost(RuntimeError):
    """This worker no longer owns the job (another worker took it over)."""


class Fail(RuntimeError):
    """A failure the user must act on (no retry): the message is shown as the job's error."""


class GatewayAuth(RuntimeError):
    """The gateway refused DPS's token (401/403): no job can be saved until it is fixed; the loop pauses."""


def _utcnow() -> datetime:
    """UTC now without tzinfo (matching DATETIME columns)."""
    return datetime.now(UTC).replace(tzinfo=None)


def sanitize_error(message: str | None) -> str | None:
    """One sanitized line for the user: no traceback, file path, bearer token, or SQL statement."""
    if not message:
        return None
    line = " ".join(str(message).split("Traceback")[0].split())
    line = _BEARER.sub("Bearer <redacted>", line)
    line = _SQL.sub("<sql>", line)
    line = _PATH.sub("<path>", line).strip(" :;")
    return line[:MESSAGE_MAX] or GENERIC_MESSAGE


_user_message = sanitize_error


def work_dir() -> Path:
    """DPS's private working folder, exported so engine components use one consistent directory."""
    d = Path(os.environ.get("DPS_WORK_DIR") or "out").resolve()
    d.mkdir(parents=True, exist_ok=True)
    os.environ["DPS_WORK_DIR"] = str(d)
    return d


class CtsError(RuntimeError):
    """A gateway call that failed: `code` is the HTTP status, None when unreachable."""

    def __init__(self, code: int | None, method: str, path: str, detail: str):
        self.code, self.method, self.path = code, method, path
        super().__init__(f"CTS_API_{code or 'UNREACHABLE'}:{method} {path}: {detail}")

    @property
    def transient(self) -> bool:
        return self.code is None or self.code in (408, 429) or self.code >= 500

    @property
    def auth(self) -> bool:
        return self.code in (401, 403)

    def user_message(self) -> str:
        call = self.path.rstrip("/").rsplit("/", 1)[-1]
        return f"CTS_API_{self.code}: CTS refused DPS's {call} call; please upload the document again"


class SaveIncomplete(CtsError):
    """2xx response whose body disagrees with what was sent (retried like a gateway failure)."""

    def __init__(self, detail: str):
        super().__init__(200, "POST", "intermediate-covenants", detail)
        self.detail = detail

    @property
    def transient(self) -> bool:
        return True

    def user_message(self) -> str:
        return f"CTS_SAVE_INCOMPLETE: {self.detail}; please upload the document again"


def _expiry(v) -> datetime:
    """accessTokenExpiresAt as naive UTC; falls back to 10 minutes ahead when unreadable."""
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)", str(v or ""))
    if not m:
        return _utcnow() + timedelta(minutes=10)
    return datetime.strptime(f"{m.group(1)}+0000", "%Y-%m-%dT%H:%M:%S%z").replace(tzinfo=None)


def _fernet():
    """Fernet cipher key for encrypted CTS tokens at rest."""
    from cryptography.fernet import Fernet

    key = os.environ.get("DPS_TOKEN_KEY")
    if not key:
        p = work_dir() / ".dps-token.key"
        try:
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(Fernet.generate_key())
        except FileExistsError:
            pass
        key = p.read_bytes().strip()
    return Fernet(key)


def _encrypt(token: str | None) -> str:
    return _fernet().encrypt((token or "").encode()).decode()


def _decrypt(blob: str | None) -> str | None:
    if not blob:
        return None
    try:
        return _fernet().decrypt(blob.encode()).decode()
    except Exception:  # noqa: BLE001 - damaged row or rotated key triggers re-login
        return None


class CtsApi:
    """CTS gateway client with shared encrypted token store and exponential-backoff retries."""

    def __init__(
        self,
        base: str,
        token: str | None = None,
        timeout: float = 120,
        retries: int = 3,
        user: str | None = None,
        password: str | None = None,
    ):
        self.base, self.token, self.timeout, self.retries = base.rstrip("/"), token, timeout, retries
        self.user, self.password = user, password
        self.expires: datetime | None = None
        # the 7-day refresh token from the last login (kept in this process only): renewing with it does not resend
        # the password every 15 minutes (DPS bug file point 4; CTS POST /api/v1/auth/refresh)
        self.refresh_token: str | None = None
        self.refresh_expires: datetime | None = None
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls) -> CtsApi:
        user, password = os.environ.get("CTS_API_USER"), os.environ.get("CTS_API_PASSWORD")
        if user and password:
            return cls(os.environ["CTS_API_BASE"], user=user, password=password)
        return cls(os.environ["CTS_API_BASE"], os.environ["CTS_API_TOKEN"])

    def _bearer(self, renew: bool = False) -> str:
        """Obtain or renew the shared JWT access token safely across threads and hosts."""
        if not self.user:
            return self.token or ""
        with self._lock:
            rejected = self.token if renew else None
            if not renew and self.token and not self._soon(self.expires):
                return self.token
            refused = None
            with get_repo().auth_row(self._service) as (c, row):
                now = utcnow()
                if row["auth_blocked_until"] and row["auth_blocked_until"] > now:
                    telemetry.auth_blocked(True)
                    refused = CtsError(401, "POST", "/api/v1/auth/login", "login blocked after a refused login")
                elif (
                    row["access_token_enc"]
                    and not self._soon(row["expires_at"])
                    and _decrypt(row["access_token_enc"]) not in (None, rejected)
                ):
                    self.token, self.expires = _decrypt(row["access_token_enc"]), row["expires_at"]
                else:
                    try:
                        if not self._refresh():  # the password is sent only when there is no usable refresh token
                            self._login()
                        get_repo().save_token(c, self._service, _encrypt(self.token), self.expires)
                        telemetry.auth_blocked(False)
                    except CtsError as e:
                        if e.auth:
                            telemetry.auth_blocked(True)
                            get_repo().save_token(
                                c,
                                self._service,
                                row["access_token_enc"],
                                row["expires_at"],
                                blocked_until=now + timedelta(seconds=AUTH_PAUSE_S),
                            )
                        refused = e
            if refused is not None:
                raise refused
            return self.token or ""

    @property
    def _service(self) -> str:
        return "cts:" + hashlib.sha256(f"{self.base}|{self.user}|{self.password}".encode()).hexdigest()[:32]

    @staticmethod
    def _soon(expires: datetime | None) -> bool:
        if expires is None:
            return True
        expires = expires if expires.tzinfo else expires.replace(tzinfo=UTC)
        return expires - utcnow() < timedelta(seconds=TOKEN_MARGIN_S)

    def _token_call(self, path: str, payload: dict) -> None:
        """POST a login or refresh request and keep the tokens of the answer (CTS LoginResponse)."""
        attrs = {"http.method": "POST", "http.route": path}
        with tracing.span(f"CTS API POST {path}", "TOOL", attrs):
            req = urllib.request.Request(
                self.base + path,
                method="POST",
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json", "Accept": "application/json"},
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    body = json.loads(r.read() or b"{}")
            except urllib.error.HTTPError as e:
                raise CtsError(e.code, "POST", path, "login refused") from None
            except (OSError, http.client.HTTPException, ValueError) as e:
                raise CtsError(None, "POST", path, str(e)) from None
        token = body.get("accessToken")
        if not token:
            raise CtsError(401, "POST", path, "no accessToken in the answer")
        self.token, self.expires = token, _expiry(body.get("accessTokenExpiresAt"))
        if body.get("refreshToken"):
            self.refresh_token = body["refreshToken"]
            self.refresh_expires = _expiry(body.get("refreshTokenExpiresAt"))

    def _login(self) -> None:
        self._token_call("/api/v1/auth/login", {"username": self.user, "password": self.password})

    def _refresh(self) -> bool:
        """Renew the access token with the refresh token; False (log in with the password instead) when there is no
        usable refresh token or CTS refuses it."""
        if not self.refresh_token or self._soon(self.refresh_expires):
            return False
        try:
            self._token_call("/api/v1/auth/refresh", {"refreshToken": self.refresh_token})
            return True
        except CtsError as e:
            log.info("CTS refresh refused (%s); logging in again", e.code)
            self.refresh_token = self.refresh_expires = None
            return False

    def _call(self, method: str, path: str, body: dict | None = None) -> dict | list:
        where = path.split("?")[0]
        route = re.sub(r"/(document-jobs|cps)/[^/]+", r"/\1/{id}", where)
        attrs = {
            "http.method": method,
            "http.route": route,
            "http.target": where,
            "dps.cts.items": len(body.get("items") or []) if isinstance(body, dict) else None,
        }
        with tracing.span(f"CTS API {method} {route}", "TOOL", attrs, input=body) as s:
            try:
                out = self._send(method, path, body)
            except CtsError as e:
                log.error("CTS API %s %s failed (%s)", method, route, e.code or "no answer")
                raise
            log.info("CTS API %s %s ok (%s item(s))", method, route, attrs["dps.cts.items"] or 0)
            tracing.set_io(s, output=out)
            return out

    def _send(self, method: str, path: str, body: dict | None = None) -> dict | list:
        data = None if body is None else json.dumps(body, default=str).encode()
        delay, where, renewed = 1.0, path.split("?")[0], False
        for attempt in range(self.retries + 1):
            req = urllib.request.Request(
                self.base + path,
                data=data,
                method=method,
                headers={
                    "Authorization": f"Bearer {self._bearer()}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    raw = r.read()
                try:
                    return json.loads(raw) if raw else {}
                except ValueError:
                    return {}
            except urllib.error.HTTPError as e:
                try:
                    detail = e.read().decode("utf-8", "replace")[:200]
                except Exception:  # noqa: BLE001
                    detail = ""
                err = CtsError(e.code, method, where, detail)
            except (OSError, http.client.HTTPException) as e:
                err = CtsError(None, method, where, str(e))
            if err.code == 401 and self.user and not renewed:
                renewed = True
                self._bearer(renew=True)
                continue
            if err.transient and attempt < self.retries:
                time.sleep(delay)
                delay *= 2
                continue
            raise err
        raise RuntimeError("unreachable")

    def save_covenants(self, job_id: str, cp_id: str, items: list[dict]) -> dict:
        return self._call(
            "POST",
            f"/api/v1/document-jobs/{quote(job_id, safe='')}/intermediate-covenants",
            {"cpId": cp_id, "items": items},
        )

    def save_staging_values(self, job_id: str, cp_id: str, items: list[dict]) -> dict:
        return self._call(
            "POST",
            f"/api/v1/document-jobs/{quote(job_id, safe='')}/staging-values",
            {"cpId": cp_id, "items": items},
        )


def _proposed(name: str, call, *args):
    """Run an optional proposed CTS endpoint; return MISSING if disabled or HTTP 404/405/501."""
    if os.environ.get("CTS_PROPOSED_APIS", "1").strip() == "0":
        return MISSING
    try:
        return call(*args)
    except CtsError as e:
        if e.code not in NOT_AVAILABLE:
            raise
        log.warning("the proposed CTS %s API is not available (%s); DPS goes on without it", name, e)
        return MISSING
