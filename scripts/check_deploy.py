"""Deployment preflight for DPS in the CTS flow (8 Dec 2026): DPS has no tables in CTS.

Checks, without writing anything in CTS:
- `CTS_DB_URL`: a MySQL service account (not root) with a CA bundle (`ssl_ca`, a verified server certificate) that can
  read the columns DPS uses in `cov_document_job` (job_id, doc_id, document_location, cp_id, status, type_of_job,
  created_at, updated_at; the CTS developer's table of 8 Dec 2026);
- `CTS_API_BASE` + `CTS_API_USER` / `CTS_API_PASSWORD` (POST /api/v1/auth/login; or a fixed `CTS_API_TOKEN`): the
  gateway accepts DPS's token (the callback for a job that does not exist must answer 404 "Document job not found",
  not 401);
- the engine's private working folder (`DPS_WORK_DIR`) is writable;
- the engine: the pinned parser in `DPS_PARSER_HOME` with the expected code hash, every OCR model file in
  `DPS_PARSER_MODELS`, and the Azure settings (environment or `DPS_ENV_FILE`) loadable; no value is printed.

Usage: python scripts/check_deploy.py [--production]     exit 0 pass; 1 failure (status names the first one)
Local mode skips the MySQL, TLS and HTTPS rules
(the fake CTS in tests/fakes/fake_cts_api/fake_cts.py is SQLite over plain HTTP).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))  # an uninstalled checkout (as scripts/demo.py)

JOB_COLUMNS = "job_id, doc_id, document_location, cp_id, status, type_of_job, created_at, updated_at"
# no such job: the gateway answers 404 when the token is good. The body matches UpsertIntermediateCovenantsRequest
# validation (@NotBlank cpId, @NotEmpty items, @NotNull frequency/dates) so Spring reaches the jobId lookup.
PROBE = "/api/v1/document-jobs/__dps_preflight_probe__/intermediate-covenants"
PROBE_BODY = {
    "cpId": "__dps_preflight_probe__",
    "items": [
        {
            "frequency": "QUARTERLY",
            "startDate": "2026-01-01",
            "snapshotJson": '{"source":"DPS","probe":true}',
            "conditionType": "SUBSEQUENT",
            "classification": "EXTERNAL",
            "effectiveDate": "2026-01-01T00:00:00Z",
            "maturityDate": "2026-12-31T00:00:00Z",
        }
    ],
}


def _api_status(base: str, token: str) -> int:
    req = urllib.request.Request(
        base.rstrip("/") + PROBE,
        data=json.dumps(PROBE_BODY).encode(),
        method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def _table_hint(backend: str) -> str:
    """What to do when the CTS database answers but cov_document_job cannot be read (no secrets in the text)."""
    if backend == "sqlite":
        return ("CTS_DB_URL is a SQLite file without the CTS job table: for local tests start the fake CTS first "
                "(.\\scripts\\start.ps1 -Mode fake-cts, or -Mode local), or point CTS_DB_URL at the CTS MySQL database")
    return ("connected, but cov_document_job is missing or this database user cannot read it: check the database "
            "name, that the CTS migrations ran (V16 cov_document_job) and the user's grants")


def _connect_hint(backend: str) -> str:
    """What to do when the CTS database cannot be reached at all (no secrets in the text)."""
    if backend == "sqlite":
        return "the SQLite file in CTS_DB_URL cannot be opened: check that its folder exists"
    return ("cannot connect to the CTS database: check host, port, VPN / office network, user, password (write # as "
            "%23 and @ as %40 in the URL) and database name")


def check(production: bool) -> tuple[int, dict]:
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    raw, base, token = (os.environ.get(k, "").strip() for k in ("CTS_DB_URL", "CTS_API_BASE", "CTS_API_TOKEN"))
    login = bool(os.environ.get("CTS_API_USER") and os.environ.get("CTS_API_PASSWORD"))
    if not raw:
        return 1, {"status": "CTS_DB_URL_REQUIRED"}
    if not base or not (token or login):
        return 1, {"status": "CTS_API_REQUIRED"}
    try:
        url = make_url(raw)
    except Exception:  # noqa: BLE001 - never print a connection string
        return 1, {"status": "INVALID_CTS_DB_URL"}
    if production:
        if url.get_backend_name() != "mysql" or not url.username or url.username.casefold() == "root":
            return 1, {"status": "MYSQL_SERVICE_ACCOUNT_REQUIRED"}
        if not url.query.get("ssl_ca"):  # PyMySQL negotiates TLS on its own but verifies no certificate without a CA
            return 1, {"status": "MYSQL_TLS_CA_REQUIRED"}
        if not base.lower().startswith("https://"):
            return 1, {"status": "CTS_API_HTTPS_REQUIRED"}
    eng = None
    try:
        eng = create_engine(url, pool_pre_ping=True, future=True)
        with eng.connect() as c:
            try:
                c.execute(text(f"SELECT {JOB_COLUMNS} FROM cov_document_job LIMIT 0"))  # noqa: S608 - constant
            except Exception as e:  # noqa: BLE001 - connected, but the job table is not readable
                return 1, {"status": "JOB_TABLE_UNAVAILABLE", "error_type": type(e).__name__,
                           "hint": _table_hint(url.get_backend_name())}  # fmt: skip
    except Exception as e:  # noqa: BLE001 - never print a connection string
        return 1, {"status": "CTS_DB_UNREACHABLE", "error_type": type(e).__name__,
                   "hint": _connect_hint(url.get_backend_name())}  # fmt: skip
    finally:
        if eng is not None:
            eng.dispose()
    try:
        if login:  # the login itself is checked here: a refused one is CTS_API_TOKEN_REFUSED below
            from dps.cts import bridge

            try:
                token = bridge.CtsApi.from_env()._bearer()
            except bridge.CtsError as e:
                if e.code in (400, 401, 403):
                    return 1, {"status": "CTS_API_LOGIN_REFUSED"}
                raise
        code = _api_status(base, token)
    except Exception as e:  # noqa: BLE001
        return 1, {"status": "CTS_API_UNREACHABLE", "error_type": type(e).__name__}
    if code in (401, 403):
        return 1, {"status": "CTS_API_TOKEN_REFUSED"}
    if code != 404:
        return 1, {"status": "CTS_API_UNEXPECTED", "http_status": code}
    from dps.cts import bridge

    try:
        (bridge.work_dir() / ".write-check").write_text("ok", encoding="utf-8")
    except OSError as e:
        return 1, {"status": "WORK_DIR_NOT_WRITABLE", "error_type": type(e).__name__}
    try:
        from dps.service.repo import get_repo

        get_repo().bucket("azure:mini")
    except Exception as e:  # noqa: BLE001
        return 1, {"status": "DPS_DB_UNAVAILABLE", "error_type": type(e).__name__}
    if production and not (os.environ.get("DPS_SERVICE_TOKEN") or "").strip():
        return 1, {"status": "DPS_SERVICE_TOKEN_REQUIRED"}
    if production and not (os.environ.get("DPS_ALLOWED_INPUT_ROOTS") or "").strip():
        return 1, {"status": "DPS_ALLOWED_INPUT_ROOTS_REQUIRED"}
    if production and (os.environ.get("DPS_REQUIRE_SHA_CHECK") or "1").strip() == "0":
        return 1, {"status": "SHA_CHECK_DISABLED_IN_PRODUCTION"}  # the fingerprint check is never off in production
    code, res = check_engine(production)
    if code:
        return code, res
    return 0, {"status": "PREFLIGHT_PASS", "mode": "production" if production else "local"}


def check_engine(production: bool = False) -> tuple[int, dict]:
    """The engine on this server: the pinned parser is installed (DPS_PARSER_HOME) with the expected code hash, its
    models folder (DPS_PARSER_MODELS) holds every model file, and the Azure settings load (values never reported).
    In production both variables must be set: the developer fallback folders are never accepted."""
    from dps.extraction import extractor
    from dps.rules import reconcile

    if production:
        unset = [k for k in ("DPS_PARSER_HOME", "DPS_PARSER_MODELS") if not os.environ.get(k)]
        if unset:
            return 1, {"status": "PARSER_NOT_CONFIGURED", "detail": f"{', '.join(unset)} not set (production)"}
    try:
        home, models = reconcile.parser_home(), reconcile.parser_models()
    except reconcile.ParserConfigError as e:
        return 1, {"status": "PARSER_NOT_CONFIGURED", "detail": str(e)}
    if not (home / "ctsdps").is_dir():
        return 1, {"status": "PARSER_HOME_MISSING", "path": str(home)}
    if reconcile.code_sha256_of(home) != reconcile.EXPECTED_PARSER["code_sha256"]:
        return 1, {"status": "PARSER_CODE_MISMATCH"}
    missing = [f for f in reconcile.EXPECTED_MODEL_FILES if not (models / f).is_file()]
    if missing:
        return 1, {"status": "PARSER_MODELS_MISSING", "missing": missing}
    try:
        env = extractor.load_env()
    except (OSError, ValueError) as e:
        return 1, {"status": "AZURE_SETTINGS_UNAVAILABLE", "error_type": type(e).__name__}
    missing = [k for k in extractor.AZURE_KEYS if not env.get(k)]
    if missing:
        return 1, {"status": "AZURE_SETTINGS_INCOMPLETE", "missing": missing}
    return 0, {"status": "ENGINE_READY"}


if __name__ == "__main__":
    from dps.config import load_runtime_env

    load_runtime_env()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--production", action="store_true", help="require MySQL with TLS CA and an HTTPS CTS API")
    code, result = check(parser.parse_args().production)
    print(json.dumps(result))
    sys.exit(code)
