"""One document, every page down the right lane (round 22 router).

Digital pages with a clean text layer -> text lane (run_agreement). Scanned pages and suspect text -> scanned lane
with the privacy gate (run_scanned). Confirmed-blank pages -> recorded, not sent. Both lanes run at the same
time; the result is one merged item list and one summary.
Usage: python run_document.py <pdf> <out_dir> [cp_currency] [--second-extractor]
"""

from __future__ import annotations

import contextvars
import json
import logging
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dps.extraction import fast_pass
from dps.extraction.extractor import job_stop_event, set_job_stop
from dps.observability import tracing
from dps.parsing import schedules
from dps.pipeline import run_agreement, run_scanned

log = logging.getLogger(__name__)


def main(pdf: str, out_dir: str, cp_currency: str | None = None, second: bool = False) -> dict:
    """One document through its lanes; with tracing on, one span per lane (they run at the same time)."""
    with tracing.span("document: route pages to lanes (run_doc)", "CHAIN", {"dps.pdf": pdf}) as s:
        summary = _main(pdf, out_dir, cp_currency, second)
        log.info("Reading: %s", f"{summary.get('pages')} pages split by kind and read in lanes at the same time: "
                                 f"{_fmt_lanes(summary.get('lanes_run'))}")  # fmt: skip
        tracing.set_attrs(
            s,
            {
                f"dps.{k}": summary.get(k)
                for k in (
                    "pages",
                    "page_kinds",
                    "lanes_run",
                    "lane_errors",
                    "items_total",
                    "complete",
                    "incomplete_reasons",
                    "items_needing_confirmation",
                    "wall_seconds",
                )
            },
        )
        tracing.set_io(
            s,
            output={
                k: summary.get(k)
                for k in (
                    "pages",
                    "page_kinds",
                    "lanes_run",
                    "items_total",
                    "complete",
                    "incomplete_reasons",
                    "wall_seconds",
                )
            },
        )
        return summary


def _fmt_lanes(lanes) -> str:
    """Lane names in words, for the live log."""
    words = {"text": "text lane (digital pages → AI)", "scan": "scan lane (OCR, then AI on the page images)"}
    return ", ".join(words.get(x, x) for x in lanes or []) or "none"


def _main(pdf: str, out_dir: str, cp_currency: str | None, second: bool) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    pages = fast_pass.read(pdf)
    is_pdf = Path(pdf).suffix.lower() == ".pdf"
    kinds = {k: [p.number for p in pages if p.kind == k] for k in ("DIGITAL", "SCANNED", "BLANK")}
    suspect = [p.number for p in pages if p.kind == "DIGITAL" and p.quality == "TEXT_SUSPECT"]
    errors = {}
    stop = job_stop_event()

    def lane(name, fn, *args):
        set_job_stop(stop)
        try:
            fn(*args)
        except Exception as e:  # noqa: BLE001 - a lane failure is reported, never hidden
            errors[name] = repr(e)
        finally:
            set_job_stop(None)

    def lane_thread(*args) -> threading.Thread:
        # R-08/T-04: a plain Thread does not inherit contextvars, so the job's usage ledger (and tracing context)
        # would be lost inside the lane; each lane runs in its own copy of the caller's context
        return threading.Thread(target=contextvars.copy_context().run, args=(lane, *args))

    log.info("Reading: %s", f"{len(pages)} pages read without AI and sorted by kind: {len(kinds['DIGITAL'])} digital "
                             f"(text layer), {len(kinds['SCANNED'])} scanned (image only, need OCR), "
                             f"{len(kinds['BLANK'])} blank; starting the lanes now")  # fmt: skip
    threads = []
    if kinds["DIGITAL"]:
        threads.append(lane_thread("text", run_agreement.main, pdf, str(out / "text"), cp_currency, second))
    if is_pdf and (kinds["SCANNED"] or suspect):
        threads.append(lane_thread("scan", run_scanned.main, pdf, str(out / "scan")))
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    fatal = [e for e in errors.values() if "ALL_PACKS_FAILED" in e]
    if fatal:  # no model answer at all is a failed run, never a result (run_agreement: spec 5 EXTRACTING -> ERROR)
        raise RuntimeError(fatal[0][:400])

    items, lanes = [], {}
    for name in ("text", "scan"):
        d = out / name
        if (d / "items.json").exists():
            lane_items = json.loads((d / "items.json").read_text(encoding="utf-8"))
            for it in lane_items:
                it["lane"] = name
            items += lane_items
            lanes[name] = json.loads((d / "run_summary.json").read_text(encoding="utf-8"))
    # batch 6b: an amortisation schedule (REC / Mahagenco Annexure-1) is read row by row from the text layer, with the
    # scan lane's own OCR filling rows the text layer lacks; its rows replace the lanes' model readings of the same
    # rows, and a schedule that does not close (a gap, an unread row, a missing continuation page) is never complete
    ocr_file = out / "scan" / "ocr.json"
    raw_ocr = json.loads(ocr_file.read_text(encoding="utf-8")) if ocr_file.exists() else {}
    ocr_rows = {k: schedules.ocr_rows(v) for k, v in raw_ocr.items()}
    sched, sched_findings = schedules.amortisation_schedules(pages, ocr_rows)
    # rows still unread: local OCR (no model call) of only the pages that hold them or border a gap, then read again
    # (Mahagenco instalments 89 on p4 and 167 on p6: the text layer's digits do not add up, and only p5 had OCR)
    targets = (schedules.pages_to_ocr(sched, sched_findings) - {int(k) for k in ocr_rows}) if is_pdf else set()
    t_ocr = time.perf_counter()
    targeted = {}
    if targets:
        ocr_span = tracing.span("schedule rows: targeted OCR", "TOOL", {"dps.pages": sorted(targets)})
        with ocr_span, ThreadPoolExecutor(max_workers=len(targets)) as ex:
            for page, text, _secs, err, _deg in ex.map(run_scanned.ocr_task, [(pdf, n, 1.0) for n in sorted(targets)]):
                if text and not err:
                    ocr_rows[str(page)] = schedules.ocr_rows(text)
                    targeted[str(page)] = text
        sched, sched_findings = schedules.amortisation_schedules(pages, ocr_rows)
    sched_ocr = {"pages": sorted(targets), "seconds": round(time.perf_counter() - t_ocr, 1)}
    if targeted:  # kept with the job, like the scan lane's ocr.json, so every row read from it can be re-checked
        out.mkdir(parents=True, exist_ok=True)
        (out / "schedule_ocr.json").write_text(json.dumps(targeted, ensure_ascii=False), encoding="utf-8")
    replaced = [i for i in items if sched and schedules.replaces(i, sched)]
    if sched:
        items = [i for i in items if not schedules.replaces(i, sched)] + sched
    needed = (["text"] if kinds["DIGITAL"] else []) + (["scan"] if (is_pdf and (kinds["SCANNED"] or suspect)) else [])
    reasons = [f"LANE_ERROR:{k}" for k in errors] + [f"LANE_MISSING:{k}" for k in needed if k not in lanes]
    for f in sched_findings:
        if f["finding"] == "SCHEDULE_GAP":
            no_rows = f"; pages without rows {f['pages_without_rows']}" if f["pages_without_rows"] else ""
            reasons.append(f"SCHEDULE_GAP:instalments {','.join(f['instalments'])}{no_rows}")
        elif f["finding"] == "SCHEDULE_ROWS_UNREAD":
            reasons.append(f"SCHEDULE_ROWS_UNREAD:p{f['page']}:{f['count']}")
        elif f["finding"] == "SCHEDULE_NOT_COMPLETE":
            reasons.append(f"SCHEDULE_NOT_COMPLETE:instalments {f['first_instalment']}-{f['last_instalment']}, "
                           f"principal {f['sum_principal']} of opening {f['opening']}, "
                           f"last closing {f['last_closing']}")  # fmt: skip
    reasons += [f"{k}:{r}" for k, v in lanes.items() for r in v.get("incomplete_reasons", [])]
    reasons += [f"{k}:NO_VERDICT" for k, v in lanes.items() if "complete" not in v]
    summary = {
        "complete": not reasons,
        "incomplete_reasons": reasons,
        "pdf": pdf,
        "pages": len(pages),
        "page_kinds": {k: len(v) for k, v in kinds.items()},
        "text_suspect_pages": suspect,
        "lanes_run": list(lanes),
        "lane_errors": errors,
        "items_total": len(items),
        "schedule": {
            "rows": len(sched),
            "rows_from_scan_ocr": sum("READ_FROM_SCAN_OCR" in i["reasons"] for i in sched),
            "model_items_replaced": len(replaced),
            "targeted_ocr": sched_ocr,
            "findings": sched_findings,
        },
        "provenance": {k: v.get("provenance") for k, v in lanes.items()},  # Action 3: per lane
        "items_needing_confirmation": sum(1 for i in items if i.get("state") == "NEEDS_CONFIRMATION"),
        "wall_seconds": round(time.perf_counter() - t0, 1),
        "lane_seconds": {
            k: v.get("timings_s", {}).get("total_to_review_ready") or v.get("timings_s", {}).get("total_checked")
            for k, v in lanes.items()
        },
    }
    (out / "items.json").write_text(json.dumps(items, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    (out / "doc_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return summary


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    main(args[0], args[1], args[2] if len(args) > 2 else None, "--second-extractor" in sys.argv)
