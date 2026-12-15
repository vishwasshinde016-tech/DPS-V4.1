"""Command line.

  ctsdps parse <file> [--tenant T] [--doc-version-id ID]     parse one file, print the parse run folder
  ctsdps parse-many <list.txt> [--tenant T]                   one file path per line; one warm OCR pool for all
  ctsdps show <parse-run-folder> [--unit ID]                  manifest summary, or one unit as JSON
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from ctsdps.parsing.common import sha256_file
from ctsdps.parsing.router import Parser
from ctsdps.udr.store import ParseRunReader


class _ResourceMonitor:
    """Samples this process tree's resident memory (the parser and its OCR / analysis workers) and the system CPU
    load every 0.5 s while one file is parsed: peak RAM, and whether runs being compared saw comparable load.
    Needs psutil (a dev dependency); without it nothing is recorded."""

    def __init__(self, every: float = 0.5):
        self.every, self.peak, self.cpu, self._stop = every, 0, [], None

    def __enter__(self):
        try:
            import threading

            import psutil
        except ImportError:
            return self
        me, self._stop = psutil.Process(), threading.Event()
        psutil.cpu_percent(None)

        def sample():
            total = 0
            for p in [me, *me.children(recursive=True)]:
                try:
                    total += p.memory_info().rss
                except psutil.Error:
                    pass
            self.peak = max(self.peak, total)

        def run():
            sample()  # a file parsed in well under 0.5 s still gets one reading
            while not self._stop.wait(self.every):
                sample()
                self.cpu.append(psutil.cpu_percent(None))
            sample()

        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc):
        if self._stop is not None:
            self._stop.set()
            self._thread.join()
        return False

    def result(self) -> dict:
        if self._stop is None:
            return {}
        return {"peak_tree_rss_mb": round(self.peak / 2**20, 1),
                "system_cpu_mean": round(sum(self.cpu) / len(self.cpu), 1) if self.cpu else None}


def _doc_id(path: Path) -> str:
    # stand-in when no DMS document_version_id is given: the source's own hash (same bytes -> same id)
    return f"DOC-{sha256_file(path)[:24]}"


def _summary(folder: Path) -> dict:
    m = ParseRunReader(folder).manifest
    c = m.coverage
    return {"file": m.source["file_name"], "format": m.source["format"], "status": m.status,
            "quality": m.quality_status, "units": c.units_total, "passed": c.units_passed, "review": c.units_review,
            "blank": c.units_blank, "failed": c.units_failed, "tables": c.tables_total,
            "warnings": len(m.warnings), "folder": str(folder)}


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="ctsdps")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p1 = sub.add_parser("parse")
    p1.add_argument("file")
    p1.add_argument("--tenant", default="local")
    p1.add_argument("--doc-version-id")
    p2 = sub.add_parser("parse-many")
    p2.add_argument("list")
    p2.add_argument("--tenant", default="local")
    p2.add_argument("--summary", help="write a JSON summary of every file here")
    p3 = sub.add_parser("show")
    p3.add_argument("folder")
    p3.add_argument("--unit")
    a = ap.parse_args(argv)

    if a.cmd == "show":
        r = ParseRunReader(Path(a.folder))
        print(r.get_unit(a.unit).model_dump_json(indent=1) if a.unit else json.dumps(_summary(Path(a.folder)),
                                                                                     indent=1))
        return 0
    with Parser() as parser:
        if a.cmd == "parse":
            path = Path(a.file)
            folder = parser.parse(path, a.tenant, a.doc_version_id or _doc_id(path))
            print(json.dumps(_summary(folder), indent=1))
            return 0
        files = [Path(x.strip()) for x in Path(a.list).read_text(encoding="utf-8").splitlines() if x.strip()]
        rows, t0 = [], time.perf_counter()
        for n, path in enumerate(files, 1):
            t = time.perf_counter()
            with _ResourceMonitor() as mon:
                try:
                    row = _summary(parser.parse(path, a.tenant, _doc_id(path)))
                except Exception as ex:  # noqa: BLE001 - one file failing must not stop the batch
                    row = {"file": path.name, "status": "ERROR", "error": f"{type(ex).__name__}: {ex}"[:300]}
            row["seconds"] = round(time.perf_counter() - t, 2)
            row.update(mon.result())
            rows.append(row)
            print(f"[{n}/{len(files)}] {row.get('file')} {row.get('status')} {row.get('quality', '')} "
                  f"units={row.get('units')} review={row.get('review')} tables={row.get('tables')} "
                  f"{row['seconds']}s", flush=True)
            if a.summary:
                # written after every file: a run stopped part way keeps the record of every file it finished, and
                # the files not yet reached are listed, so every document is accounted for
                Path(a.summary).write_text(json.dumps(
                    {"seconds": round(time.perf_counter() - t0, 1), "complete": n == len(files), "files": rows,
                     "not_reached": [p.name for p in files[n:]]}, indent=1), encoding="utf-8")
    # a batch with a document that errored or failed is not a success, whatever wraps this process
    return 1 if any(r.get("status") == "ERROR" or r.get("quality") == "FAILED" for r in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
