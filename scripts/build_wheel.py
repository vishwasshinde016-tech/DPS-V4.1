"""Rebuild the pure-Python PEP 427 release wheel (`dist/dps-<version>-py3-none-any.whl`, O-06).

Uses Python stdlib (`tomllib`, `zipfile`, `hashlib`) so offline environments without `build`/`setuptools`
can produce a valid wheel embedding `dps/BUILD_INFO.json` (version, git/source SHA-256, built timestamp)
and verified PEP 427 `RECORD` digests. Ships `src/dps` only
(never `tests/fakes/fake_cts_api/`, `evaluation/`, `tests/`).
"""

from __future__ import annotations

import base64
import hashlib
import json
import tomllib
import zipfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _source_sha256(pkg_dir: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(pkg_dir.rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        rel = p.relative_to(pkg_dir).as_posix()
        h.update(rel.encode("utf-8") + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def _record_line(arcname: str, data: bytes) -> str:
    digest = hashlib.sha256(data).digest()
    b64 = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return f"{arcname},sha256={b64},{len(data)}"


def build_wheel(out_dir: Path | None = None) -> Path:
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    proj = meta["project"]
    name_raw = proj["name"]
    pkg_norm = name_raw.replace("-", "_")
    version = proj["version"]
    out_dir = out_dir or (ROOT / "dist")
    out_dir.mkdir(parents=True, exist_ok=True)
    whl_path = out_dir / f"{pkg_norm}-{version}-py3-none-any.whl"
    dist_info = f"{pkg_norm}-{version}.dist-info"
    src_pkg = ROOT / "src" / "dps"
    code_sha = _source_sha256(src_pkg)

    build_info = json.dumps(
        {
            "package": name_raw,
            "version": version,
            "code_sha256": code_sha,
            "built_at": datetime.now(UTC).isoformat(),
        },
        indent=2,
    ).encode("utf-8")

    readme = (ROOT / "README.md").read_text(encoding="utf-8") if (ROOT / "README.md").is_file() else ""
    md_lines = [
        "Metadata-Version: 2.4",
        f"Name: {name_raw}",
        f"Version: {version}",
        f"Summary: {proj.get('description', '')}",
        f"Requires-Python: {proj.get('requires-python', '>=3.12')}",
        "Description-Content-Type: text/markdown",
        *[f"Requires-Dist: {dep}" for dep in proj.get("dependencies", [])],
        "",
        readme,
    ]
    metadata_bytes = "\n".join(md_lines).encode("utf-8")
    wheel_bytes = b"Wheel-Version: 1.0\nGenerator: scripts/build_wheel.py\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    ep_lines = ["[console_scripts]"] + [f"{k} = {v}" for k, v in (proj.get("scripts") or {}).items()]
    entry_bytes = ("\n".join(ep_lines) + "\n").encode("utf-8")
    top_bytes = b"dps\n"

    records: list[str] = []
    with zipfile.ZipFile(whl_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(src_pkg.rglob("*")):
            if not file_path.is_file() or "__pycache__" in file_path.parts or file_path.suffix == ".pyc":
                continue
            arc = "dps/" + file_path.relative_to(src_pkg).as_posix()
            data = file_path.read_bytes()
            zf.writestr(arc, data)
            records.append(_record_line(arc, data))
        zf.writestr("dps/BUILD_INFO.json", build_info)
        records.append(_record_line("dps/BUILD_INFO.json", build_info))
        for fname, data in (
            (f"{dist_info}/METADATA", metadata_bytes),
            (f"{dist_info}/WHEEL", wheel_bytes),
            (f"{dist_info}/entry_points.txt", entry_bytes),
            (f"{dist_info}/top_level.txt", top_bytes),
        ):
            zf.writestr(fname, data)
            records.append(_record_line(fname, data))
        records.append(f"{dist_info}/RECORD,,")
        zf.writestr(f"{dist_info}/RECORD", ("\n".join(records) + "\n").encode("utf-8"))
    return whl_path


if __name__ == "__main__":
    p = build_wheel()
    print(f"built {p}")
