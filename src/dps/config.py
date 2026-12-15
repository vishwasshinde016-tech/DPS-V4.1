"""Project .env loader for CLI entrypoints (bridge, api, check_deploy).

Precedence (existing process environment variables always win so tests, CI and container secrets override files):
  1. Process os.environ
  2. Explicit DPS_ENV_FILE (when set)
  3. <repo>/.env
  4. <repo>/.dps/cts.env and <repo>/.dps/.env
"""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _parse_and_set(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        key = k.strip()
        val = v.strip()
        if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
            val = val[1:-1]
        if key and val and not os.environ.get(key):
            os.environ[key] = val


def load_runtime_env() -> None:
    """Populate missing env vars from project .env / .dps/*.env files (called by CLI entrypoints only)."""
    explicit = (os.environ.get("DPS_ENV_FILE") or "").strip()
    candidates = [Path(explicit)] if explicit else []
    candidates += [
        ROOT / ".env",
        ROOT / ".dps" / "cts.env",
        ROOT / ".dps" / ".env",
    ]
    for p in candidates:
        _parse_and_set(p)


LOG_FORMAT = "%(asctime)s %(levelname)-5s [%(threadName)s] %(name)s : %(message)s"


def configure_logging(file_name: str) -> None:
    """Standard Python logging: INFO to the console, plus a rotating file <LOG_FILES_DIR>/<file_name>.log (10 MB, 7
    files kept) when LOG_FILES_DIR is set; the same setting the CTS services use for Spring Boot's log file."""
    import logging
    import logging.handlers

    root = logging.getLogger()
    if getattr(root, "_dps_configured", False):
        return
    root.setLevel(logging.INFO)
    fmt = logging.Formatter(LOG_FORMAT)
    if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler) for h in root.handlers):
        console = logging.StreamHandler()
        console.setFormatter(fmt)
        root.addHandler(console)
    folder = (os.environ.get("LOG_FILES_DIR") or "").strip()
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
        f = logging.handlers.RotatingFileHandler(
            Path(folder) / f"{file_name}.log", maxBytes=10 * 1024 * 1024, backupCount=7, encoding="utf-8"
        )
        f.setFormatter(fmt)
        root.addHandler(f)
    logging.getLogger("RapidOCR").setLevel(logging.WARNING)
    root._dps_configured = True
