"""Lane D: what the pinned parser itself says it spent, per parse run (no parser import, JSON files only).

Every Parser Version One run writes `provenance.json` (stage seconds, settings) and `quality-report.json` (per page:
OCR method, render / primary / fallback seconds, how many lines each pass read). This lists them side by side, so two
runs of the same document can be compared on *work done* (pages OCR'd, fallback passes, lines read) separately from
*time taken*. Same work in more seconds points at throughput (CPU, memory); different work points at the parse path.

Usage: python -I scripts/parse_run_metrics.py <out json> <folder> [<folder> ...]
A folder may be a parse run, an attempt directory, or a job directory: every parse run below it is listed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def parse_runs(root: Path) -> list[Path]:
    """Every parse-run folder at or below `root` (the folder holding provenance.json and manifest.json)."""
    root = Path(root)
    if (root / "provenance.json").exists() and (root / "manifest.json").exists():
        return [root]
    return sorted(p.parent for p in root.rglob("provenance.json") if (p.parent / "manifest.json").exists())


def reconciliation_summary(runs: list[Path], parse_run_id: str | None, source_sha256: str | None) -> dict | None:
    """Resolve the full parse DPS used, even when a preview or an older attempt sorts first."""
    if not parse_run_id or not source_sha256:
        return None
    matches = []
    for run in runs:
        manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
        digest = (manifest.get("source") or {}).get("sha256")
        if manifest.get("parse_run_id") == parse_run_id and digest == source_sha256:
            matches.append(run)
    return summary(matches[0]) if len(matches) == 1 else None


def summary(run: Path) -> dict:
    prov = json.loads((run / "provenance.json").read_text(encoding="utf-8"))
    man = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    q = json.loads((run / "quality-report.json").read_text(encoding="utf-8"))
    pages = []
    for u in q.get("units", []):
        qq = u.get("quality") or {}
        s = qq.get("ocr_seconds") or {}
        pages.append(
            {
                "unit": u.get("unit_id"),
                "method": u.get("method"),
                "status": u.get("status"),
                "render_s": s.get("render"),
                "primary_s": s.get("primary"),
                "fallback_s": s.get("fallback"),
                "total_s": s.get("total"),
                "ocr_lines": qq.get("ocr_lines"),
                "second_pass_lines": qq.get("second_pass_lines"),
                "weak_lines": qq.get("weak_lines"),
            }
        )
    work = [(p["unit"], p["method"], p["ocr_lines"], p["second_pass_lines"]) for p in pages]
    m = prov.get("metrics") or {}
    return {
        "parse_run_id": man.get("parse_run_id"),
        "folder": str(run),
        "created_at": man.get("created_at"),
        "source_sha256": (man.get("source") or {}).get("sha256"),
        "code_sha256": prov.get("code_sha256"),
        "settings": prov.get("settings"),
        "seconds": {k: v for k, v in m.items() if k.startswith("seconds_")},
        "ocr_pages": m.get("ocr_pages"),
        "page_ocr_total_s": round(sum(p["total_s"] or 0 for p in pages), 2),
        "page_primary_s": round(sum(p["primary_s"] or 0 for p in pages), 2),
        "page_fallback_s": round(sum(p["fallback_s"] or 0 for p in pages), 2),
        "work_signature": json.dumps(work),
        "pages": pages,
    }


def main(out: str, *folders: str) -> None:
    runs = [summary(r) for f in folders for r in parse_runs(Path(f))]
    Path(out).write_text(json.dumps(runs, indent=1), encoding="utf-8")
    sigs = {r["work_signature"] for r in runs}
    for r in runs:
        print(
            r["parse_run_id"],
            "ocr_wait", r["seconds"].get("seconds_ocr_wait"),
            "primary", r["page_primary_s"],
            "fallback", r["page_fallback_s"],
            "work#", sorted(sigs).index(r["work_signature"]),
        )  # fmt: skip
    print(f"{len(runs)} runs, {len(sigs)} distinct work signatures")


if __name__ == "__main__":
    main(*sys.argv[1:])
