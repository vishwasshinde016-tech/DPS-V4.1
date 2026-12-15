"""Shared pytest set-up.

On Windows, pytest's default temp folder (under %TEMP%, plus long test names) can pass the 260-character path limit,
and some tests then fail for that reason alone. Unless --basetemp is given, each run gets its own short folder
(%SystemDrive%\\dps-pytest\\<checkout>-<process>), so two runs at the same time never delete each other's files;
folders of earlier runs older than a day are removed.
"""

import hashlib
import os
import shutil
import time
from pathlib import Path

import pytest


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    if os.name != "nt" or config.option.basetemp:
        return
    root = Path(os.environ.get("SystemDrive", "C:") + "\\") / "dps-pytest"
    tag = hashlib.sha256(str(config.rootpath).encode()).hexdigest()[:8]
    root.mkdir(exist_ok=True)  # pytest creates the run's own folder, but not its parent
    if root.is_dir():
        for old in root.iterdir():
            try:
                if old.is_dir() and time.time() - old.stat().st_mtime > 86_400:
                    shutil.rmtree(old, ignore_errors=True)
            except OSError:
                pass
    config.option.basetemp = str(root / f"{tag}-{os.getpid()}")
