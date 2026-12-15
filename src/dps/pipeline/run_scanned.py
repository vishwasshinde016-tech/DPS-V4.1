"""Scanned lane with a local privacy gate (round 22).

Every page is OCR'd locally at low resolution first (one pass, used twice: privacy gate and digit check).
Pages that clear the gate are sent as images in packs of 5 as soon as 5 are ready; execution / witness /
ID pages are never sent as images: their OCR text, with ID numbers masked, goes to the model as text.
Usage: python run_scanned.py <pdf> <out_dir> [ocr_scale]
"""

from __future__ import annotations

import io
import json
import multiprocessing
import os
import re
import sys
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, ThreadPoolExecutor, wait
from pathlib import Path

import pypdfium2 as pdfium

from dps.extraction import fast_pass
from dps.extraction.extractor import AzureClient, current_usage_ledger, init_worker_thread, job_stop_event, load_env
from dps.observability import tracing
from dps.parsing import vision
from dps.rules import privacy
from dps.values import metrics, periods
from dps.values.numbers import tag_sentence

HERE = Path(__file__).parent
PACK = 2  # send as soon as 2 pages clear the privacy gate

TEXT_SYSTEM = (
    vision.VISION_SYSTEM.replace("You read scanned pages", "You read OCR text of scanned pages")
    + "\nThe text is OCR output with ID numbers masked as ⟦PII:…⟧; copy quotes exactly as given."
)


def ocr_jpeg(pdf_path, page, scale):
    from dps.parsing.pdf_lock import PDFIUM_LOCK

    with PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(pdf_path)
        try:
            pg = pdf[page - 1]
            w_pt, h_pt = float(pg.get_width()), float(pg.get_height())
            img = pg.render(scale=scale).to_pil().convert("RGB")
        finally:
            pdf.close()
    b = io.BytesIO()
    img.save(b, "JPEG", quality=85)
    return b.getvalue(), w_pt, h_pt


def ocr_task(args):
    """OCR one page (3-tuple or 7-tuple with pre-rendered JPEG); checks/populates shared OCR cache."""
    from PIL import Image

    from dps.pipeline import preflight

    if len(args) == 7:
        pdf_path, page, scale, jpeg, w_pt, h_pt, sha = args
    else:
        pdf_path, page, scale = args
        jpeg = None
        w_pt = h_pt = None
        sha = preflight.sha256_file(pdf_path) if os.path.isfile(pdf_path) and os.path.getsize(pdf_path) >= 512 else ""
    t = time.perf_counter()
    try:
        cached = vision.ocr_cache_get(sha, page) if sha else None
        if cached and cached.get("text"):
            return page, str(cached["text"]), round(time.perf_counter() - t, 2), None, int(cached.get("deg", 0))
        if jpeg is None:
            got = ocr_jpeg(pdf_path, page, scale)
            jpeg, w_pt, h_pt = got if isinstance(got, tuple) else (got, None, None)
        with Image.open(io.BytesIO(jpeg)) as im:
            txts, boxes, scores, deg = vision.ocr_pil_oriented(vision._get_engine(), im.convert("RGB"))
        text = " ".join(str(x) for x in txts)
        sc_vals = [float(s) for s in scores if s is not None] if scores is not None else []
        conf = sum(sc_vals) / len(sc_vals) if sc_vals else 0.0
        _OCR_CONF[(pdf_path, page)] = conf
        if sha and w_pt and h_pt:
            lines_pt = vision.boxes_to_lines_pt(txts, boxes, float(w_pt), float(h_pt), float(scale), deg)
            cache_text = "\n".join(ln for ln, _ in lines_pt) or text
            vision.ocr_cache_put(sha, page, {"text": cache_text, "lines": lines_pt, "deg": deg, "conf": round(conf, 4)})
        return page, text, round(time.perf_counter() - t, 2), None, deg
    except Exception as e:  # noqa: BLE001
        return page, "", round(time.perf_counter() - t, 2), repr(e)[:300], 0


def main(pdf: str, out_dir: str, ocr_scale: float = 1.0) -> None:
    """The scanned-page lane; with tracing on, one span holding its OCR and vision/text model calls."""
    with tracing.span("scan lane (run_scan2)", "CHAIN", {"dps.pdf": pdf, "dps.ocr_scale": ocr_scale}) as s:
        _main(pdf, out_dir, ocr_scale)
        summary = Path(out_dir) / "run_summary.json"
        if summary.exists():
            got = json.loads(summary.read_text(encoding="utf-8"))
            tracing.set_attrs(
                s,
                {
                    f"dps.{k}": got.get(k)
                    for k in ("scanned_pages", "items_total", "complete", "incomplete_reasons", "timings_s", "usage")
                },
            )
            tracing.set_io(s, output={k: got.get(k) for k in ("scanned_pages", "items_total", "complete", "usage")})


_OCR_CONF: dict[tuple[str, int], float] = {}

_STAMP_OR_SIG = re.compile(
    r"\b(?:india\s+non\s+judicial|e-stamp|stamp\s+duty\s+paid|certificate\s+no\.|"
    r"in\s+witness\s+whereof|authorised\s+signator(?:y|ies)|common\s+seal|"
    r"executed\s+as\s+a\s+deed\s+by)\b",
    re.I,
)
_FORM_EXHIBIT = re.compile(
    r"\bform\s+of\s+(?:compliance\s+certificate|utilisation\s+request|transfer\s+certificate|"
    r"assignment\s+agreement|accession\s+letter|resignation\s+letter)\b",
    re.I,
)
_COV_KEEP = re.compile(
    r"\b(?:shall\s+(?:maintain|ensure|not|deliver|furnish|provide|comply|notify)|covenant|"
    r"leverage\s+ratio|interest\s+cover|dscr|debt\s+service|security\s+cover|"
    r"not\s+(?:exceed|less\s+than|more\s+than)|event\s+of\s+default)\b",
    re.I,
)
_NUMERIC_TABLE_SCAN = re.compile(
    r"(?:\d[\d.,]*\s*(?:%|x|:1|\bm\b|\bmn\b|\bk\b)\s+){2,}"
    r"|(?:FY\s*\d{2,4}|\b20\d{2}\b.*\b20\d{2}\b)"
    r"|(?:\[redacted\]|\.{3,}|_{3,})",
    re.I,
)


def is_skippable_scan_page(text: str) -> bool:
    """True for stamp-paper, execution/witness, or blank form-exhibit scanned pages carrying no covenant wording."""
    t = (text or "").strip()
    if not t or _COV_KEEP.search(t):
        return False
    if _STAMP_OR_SIG.search(t):
        return True
    return bool(_FORM_EXHIBIT.search(t) and len(re.findall(r"\d+(?:\.\d+)?%?", t)) < 3)


def needs_vision(text: str, conf: float | None = None, conf_threshold: float = 0.82) -> bool:
    """OCR-text-first (P-01, §6.8): use page images only for low OCR confidence, suspect text, or numeric tables."""
    t = (text or "").strip()
    if len(t) < 80:
        return True
    if conf is not None and conf < conf_threshold:
        return True
    qual, _score = fast_pass._quality(t)
    if qual != "TEXT_OK":
        return True
    lines = [ln for ln in t.splitlines() if ln.strip()]
    if len(lines) >= 3 and sum(1 for ln in lines if _NUMERIC_TABLE_SCAN.search(ln)) >= 2:
        return True
    return bool(_NUMERIC_TABLE_SCAN.search(t))


def _main(pdf: str, out_dir: str, ocr_scale: float = 1.0) -> None:
    stop = job_stop_event()
    if stop is not None and stop.is_set():
        return
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    T = {}
    t_start = time.perf_counter()
    pages = fast_pass.read(pdf)
    T["fast_pass"] = round(time.perf_counter() - t_start, 2)
    # scanned pages, plus digital pages whose text layer is suspect; confirmed-blank and digital non-covenant
    # stamp/signature pages (P-02) are skipped before OCR/vision.
    all_scan = [p for p in pages if p.kind == "SCANNED" or (p.kind == "DIGITAL" and p.quality == "TEXT_SUSPECT")]
    pre_skipped = [p.number for p in all_scan if p.kind == "DIGITAL" and p.text and is_skippable_scan_page(p.text)]
    scan = [p.number for p in all_scan if p.number not in set(pre_skipped)]
    if not scan:
        (out / "run_summary.json").write_text(
            json.dumps(
                {
                    "complete": True,
                    "pdf": pdf,
                    "scanned_pages": 0,
                    "pages_skipped_non_covenant": pre_skipped,
                    "vision_images_sent": 0,
                    "items_total": 0,
                    "timings_s": {"total_checked": 0},
                }
            ),
            encoding="utf-8",
        )
        (out / "items.json").write_text("[]", encoding="utf-8")
        print("no scanned pages")
        return
    from dps.pipeline import preflight

    sha = preflight.sha256_file(pdf) if os.path.isfile(pdf) and os.path.getsize(pdf) >= 512 else ""
    T["render"] = 0.0  # P-01: lazy render only for pages selected for vision (avoids upfront RAM spike)

    max_vision = max(0, int(os.environ.get("DPS_MAX_VISION_IMAGES", "60")))
    conf_thresh = float(os.environ.get("DPS_OCR_VISION_CONF", "0.82"))
    vision_second_cap = max(0, int(os.environ.get("DPS_VISION_SECOND_MAX_PAGES", "10")))
    ocr_text_first = os.environ.get("DPS_SCAN_OCR_FIRST", "1").strip().lower() not in ("0", "false", "off", "no")

    client = AzureClient(load_env())
    ocr, gate, ocr_secs, ocr_errors, rotations = {}, {}, [], {}, {}
    calls = ThreadPoolExecutor(
        max_workers=16,
        initializer=init_worker_thread,
        initargs=(stop, current_usage_ledger()),
    )
    call_futs = []
    cleared, held, ocr_text_pages, skipped_non_cov, vision_capped_pages = [], [], [], [], set()
    vision_images_sent = 0
    render_lock = threading.Lock()

    def _render_group(group: list[int]) -> dict[int, bytes]:
        t_r = time.perf_counter()
        with render_lock:
            rendered = vision.render(pdf, group)
        for pno, deg in list(rotations.items()):
            if pno in rendered and deg in (90, 270):
                from PIL import Image

                with Image.open(io.BytesIO(rendered[pno])) as im:
                    buf = io.BytesIO()
                    im.rotate(deg, expand=True).save(buf, "JPEG", quality=70)
                    rendered[pno] = buf.getvalue()
        T["render"] = round(T.get("render", 0.0) + (time.perf_counter() - t_r), 2)
        return rendered

    def submit_images(group: list[int], allow_r2: bool):
        nonlocal vision_images_sent
        if stop is not None and stop.is_set() or not group:
            return
        grp_imgs = _render_group(group)
        vision_images_sent += len(group)
        call_futs.append(calls.submit(_vision_call, client, "r1", group, vision.VISION_SYSTEM, grp_imgs))
        if allow_r2 and vision_images_sent + len(group) <= max_vision:
            vision_images_sent += len(group)
            call_futs.append(
                calls.submit(_vision_call, client, "r2", list(reversed(group)), vision.VISION_SYSTEM2, grp_imgs)
            )

    workers = max(
        2, (os.cpu_count() or 4) // 2
    )  # one single-thread OCR process per physical core (spec_thread deferred on scan-heavy PDFs)
    # spawn, never fork: a forked child on Linux would copy the parent's threads (model calls, lease beats).
    # On Windows, embedded callers lacking `if __name__ == "__main__":` raise RuntimeError on spawn bootstrapping;
    # fall back cleanly to ThreadPoolExecutor over ocr_task (ONNX Runtime C++ releases the GIL) instead of crashing.
    pool = ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn"))
    try:
        # at most `workers` pages are submitted at once: a process pool keeps one more call queued, which cannot be
        # cancelled, so submitting every page up front let a page start after the job was cancelled
        waiting, running = list(scan), {}
        ocr_log = {}  # page -> (perf_counter when its OCR ended, its OCR seconds): the cancel audit below
        submitted = {}  # page -> perf_counter when it was submitted (bounded: a free worker starts it at once)

        def log_end(f, p):
            ok = not f.cancelled() and f.exception() is None
            ocr_log.setdefault(p, (time.perf_counter(), f.result()[2] if ok else None))

        def submit_next():
            if waiting and not (stop is not None and stop.is_set()):
                p = waiting.pop(0)
                arg = (pdf, p, ocr_scale)
                try:
                    f = pool.submit(ocr_task, arg)
                except RuntimeError as e:
                    if "bootstrapping phase" not in str(e):
                        raise
                    waiting.insert(0, p)
                    raise
                submitted[p] = time.perf_counter()
                f.add_done_callback(lambda f, p=p: log_end(f, p))
                running[f] = p

        try:
            for _ in range(workers):
                submit_next()
        except RuntimeError as e:
            if "bootstrapping phase" not in str(e):
                raise
            pool.shutdown(wait=False, cancel_futures=True)
            pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="dps-ocr")
            for _ in range(min(workers, len(waiting))):
                submit_next()
        first_sent = None
        vision_sent_pages: list[int] = []
        while running and not (stop is not None and stop.is_set()):
            done, _ = wait(running, timeout=0.1, return_when=FIRST_COMPLETED)
            for f in sorted(done, key=lambda f: running[f]):
                running.pop(f)
                p, text, secs, err, deg = f.result()
                if deg in (90, 270):
                    rotations[p] = deg
                ocr[p] = text
                ocr_secs.append(secs)
                if err:
                    ocr_errors[p] = err
                cached = vision.ocr_cache_get(sha, p) if sha else None
                p_conf = _OCR_CONF.pop((pdf, p), None)
                if p_conf is None and cached and "conf" in cached:
                    p_conf = float(cached["conf"])
                g = privacy.classify_page(text)
                gate[p] = g
                if is_skippable_scan_page(text):
                    skipped_non_cov.append(p)
                elif not g["send_image"]:
                    held.append(p)
                elif not ocr_text_first or (
                    needs_vision(text, p_conf, conf_thresh) and vision_images_sent < max_vision
                ):
                    cleared.append(p)
                    vision_sent_pages.append(p)
                    if len(cleared) == PACK:
                        submit_images(sorted(cleared), allow_r2=len(scan) <= vision_second_cap)
                        cleared = []
                        first_sent = first_sent or round(time.perf_counter() - t_start, 2)
                else:
                    if ocr_text_first and needs_vision(text, p_conf, conf_thresh) and vision_images_sent >= max_vision:
                        vision_capped_pages.add(p)
                    ocr_text_pages.append(p)
                submit_next()  # after the page is handled, so a stop seen meanwhile starts nothing more
        if cleared:
            submit_images(sorted(cleared), allow_r2=len(scan) <= vision_second_cap)
            first_sent = first_sent or round(time.perf_counter() - t_start, 2)
    finally:
        # a cancelled lane does not wait for the pages already under OCR: they end in their own processes, and the
        # worker is free (02ebf3f waited 27.5 s for two pages); a normal lane waits for its pool as before
        pool.shutdown(wait=not (stop is not None and stop.is_set()), cancel_futures=True)
    if stop is not None and stop.is_set():
        calls.shutdown(wait=False, cancel_futures=True)
        # cancel audit (times on this process's perf_counter): which pages OCR read, which were never started
        audit = {"clock": "time.perf_counter", "lane_returned": time.perf_counter(),
                 "ocr": {str(k): {"ended": t, "secs": secs} for k, (t, secs) in sorted(ocr_log.items())},
                 "submitted": {str(k): t for k, t in sorted(submitted.items())},
                 "running_at_return": sorted(p for p in running.values() if p not in ocr_log),
                 "never_submitted": sorted(waiting)}  # fmt: skip
        (out / "cancelled.json").write_text(json.dumps(audit, indent=1), encoding="utf-8")
        return
    T["local_ocr_all_pages_done"] = round(time.perf_counter() - t_start, 2)
    T["first_images_sent_at"] = first_sent
    # the page text other steps need (an amendment's change instructions on scanned pages): ID numbers masked, as for
    # held pages; a page OCR could not read is listed, never left as silently empty text
    (out / "ocr_pages.json").write_text(
        json.dumps(
            {"scale": ocr_scale, "pages": {str(k): privacy.mask(v)[0] for k, v in sorted(ocr.items())},
             "errors": {str(k): v for k, v in ocr_errors.items()}},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )  # fmt: skip

    # held pages + readable OCR-text-first pages: masked OCR text in parallel 4-page packs, never images
    masks = 0
    text_candidates = sorted({p for p in held if not gate[p]["unreadable"]} | set(ocr_text_pages))
    if text_candidates and (stop is None or not stop.is_set()):
        batch: list[str] = []
        for p in text_candidates:
            m, n = privacy.mask(ocr[p])
            masks += n
            batch.append(f"PAGE {p}\n{m}")
            if len(batch) == 4:
                call_futs.append(calls.submit(_text_call, client, "\n\n".join(batch)))
                batch = []
        if batch:
            call_futs.append(calls.submit(_text_call, client, "\n\n".join(batch)))

    if stop is not None:
        pending = set(call_futs)
        while pending and not stop.is_set():
            _, pending = wait(pending, timeout=0.1)
        if stop.is_set():
            calls.shutdown(wait=False, cancel_futures=True)
            return
    results = [f.result() for f in call_futs]
    calls.shutdown()
    T["provisional_at"] = round(time.perf_counter() - t_start, 2)

    r1 = [dict(it, reader=rd) for rd, res, m in results if rd in ("r1", "text") for it in res.get("items", [])]
    r2 = [dict(it, reader="r2") for rd, res, m in results if rd == "r2" for it in res.get("items", [])]

    def same(a, b):
        return (
            a.get("page") == b.get("page")
            and a.get("kind") == b.get("kind")
            and vision.check_quote(a.get("quote", ""), b.get("quote", ""))["ratio"] >= 0.85
        )

    added = [b for b in r2 if not any(same(a, b) for a in r1)]
    items = check_items(r1 + added, ocr, vision_capped=vision_capped_pages)
    all_doc_text = "\n".join(str(v or "") for v in ocr.values())
    periods.apply(items, doc_text=all_doc_text)
    T["total_checked"] = round(time.perf_counter() - t_start, 2)

    usage = {"prompt_tokens": 0, "cached_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0}
    for _, _, m in results:
        u = m.get("usage") or {}
        usage["prompt_tokens"] += int(u.get("prompt_tokens") or 0)
        usage["completion_tokens"] += int(u.get("completion_tokens") or 0)
        usage["cached_tokens"] += int((u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        usage["reasoning_tokens"] += int((u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
    errs = [rd for rd, _, m in results if "error" in m]
    unread = sorted(p for p in scan if gate[p]["unreadable"])
    incomplete = ([f"FAILED_CALLS:{len(errs)}"] if errs else []) + ([f"UNREAD_PAGES:{unread}"] if unread else [])
    summary = {
        "complete": not incomplete,
        "incomplete_reasons": incomplete,
        "provenance": client.provenance(),  # Action 3
        "pdf": pdf,
        "ocr_scale": ocr_scale,
        "ocr_workers": workers,
        "scanned_pages": len(scan),
        "pages_sent_as_images": sorted(vision_sent_pages),
        "pages_sent_as_ocr_text": sorted(ocr_text_pages),
        "pages_needed_vision_cap_reached": sorted(vision_capped_pages),
        "pages_skipped_non_covenant": sorted(skipped_non_cov),
        "vision_images_sent": vision_images_sent,
        "pages_withheld": {p: gate[p] for p in sorted(held)},
        "pii_masks_in_text_sent": masks,
        "pages_unread_need_review": sorted(p for p in scan if gate[p]["unreadable"]),
        "ocr_errors": ocr_errors,
        "calls": len(results),
        "errors": [m.get("error") for *_, m in results if "error" in m],
        "items_total": len(items),
        "added_by_reader2": len(added),
        "states": {s: sum(1 for i in items if i["state"] == s) for s in ("GROUNDED_FUZZY", "NEEDS_CONFIRMATION")},
        "reasons": {
            r: sum(1 for i in items for x in i["reasons"] if x == r)
            for r in ("QUOTE_NOT_FOUND_IN_OCR", "DIGIT_MISMATCH", "THRESHOLD_NOT_IN_OCR")
        },
        "ocr_seconds_per_page": {"min": min(ocr_secs), "max": max(ocr_secs)} if ocr_secs else None,
        "timings_s": T,
        "usage": usage,
    }
    (out / "items.json").write_text(json.dumps(items, indent=1, ensure_ascii=False), encoding="utf-8")
    (out / "ocr.json").write_text(json.dumps(ocr, indent=1, ensure_ascii=False), encoding="utf-8")
    (out / "run_summary.json").write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
    print(json.dumps(summary, indent=2, default=str))


_REDACTED = re.compile(
    r"\b(?:unspecified(?:\s+limit)?|redacted|to\s+be\s+(?:agreed|confirmed|determined)|"
    r"incomplete|missing(?:\s+from\s+(?:ocr|text|supplied))?|not\s+legible|illegible)\b"
    r"|\[(?:redacted|blank|omitted|tbd|tba|•+|\*+|_+)\]|\[[•*_.\-–—xX\s]{1,12}\]|_{4,}|●+",
    re.I,
)


def check_items(items: list[dict], ocr: dict, vision_capped: set[int] | None = None) -> list[dict]:
    """Ground each scan-lane item in its page's OCR text (state GROUNDED_FUZZY, or NEEDS_CONFIRMATION with the
    reasons), then store its metric's vocabulary code as the text lane does (metrics.apply_canonical; rc5: the scan
    lane used to keep the model's free names, so one concept got a different code on every run). The METRIC_READ
    note is visible only; it never changes the state."""
    capped = vision_capped or set()
    for it in items:
        chk = vision.check_quote(it.get("quote", ""), ocr.get(it.get("page"), ""))
        reasons = []
        if it.get("page") in capped:
            reasons.append("PAGE_NEEDED_VISION_CAP_REACHED")
        if chk["ratio"] < 0.85:
            reasons.append("QUOTE_NOT_FOUND_IN_OCR")
        elif not chk["digits_ok"]:
            reasons.append("DIGIT_MISMATCH")
        raw_thresh = it.get("threshold")
        has_num_thresh = False
        if raw_thresh not in (None, ""):
            ov = {str(n.value) for n in tag_sentence("w", chk["window"], [0]) if n.value is not None}
            mv = {str(n.value) for n in tag_sentence("q", str(raw_thresh), [0]) if n.value is not None}
            has_num_thresh = bool(mv)
            if mv and not (mv & ov):
                reasons.append("THRESHOLD_NOT_IN_OCR")
            elif not mv:
                it["threshold"] = None
        q_str = str(it.get("quote") or "")
        s_str = str(it.get("summary") or "")
        if _REDACTED.search(q_str) or _REDACTED.search(s_str) or _REDACTED.search(str(raw_thresh or "")):
            reasons.append("VALUE_NOT_STATED")
        elif (
            it.get("kind") == "FINANCIAL" or it.get("operator") in ("<", "<=", ">", ">=", "=")
        ) and not has_num_thresh:
            reasons.append("VALUE_NOT_STATED")
        it["ocr_check"] = {"ratio": chk["ratio"], "digits_ok": chk["digits_ok"]}
        it["state"] = "GROUNDED_FUZZY" if not reasons else "NEEDS_CONFIRMATION"
        note = metrics.apply_canonical(it)
        if not it.get("currency") and it.get("threshold") and it.get("quote"):
            from dps.values import numbers

            q_tags = [x for x in numbers.tag_sentence("sc", it["quote"], [0]) if x.kind in ("AMOUNT", "WORDS")]
            want = str(it["threshold"])
            hit = next((x for x in q_tags if x.value is not None and str(x.value) == want), None)
            if hit is not None:
                cur, _ = numbers.settle_currency(numbers.amount_currency(hit.raw, hit.kind), it["quote"], {})
                if cur and not str(cur).startswith("AMBIGUOUS:"):
                    it["currency"] = cur
        it["reasons"] = reasons + ([note] if note else [])
    return items


def _vision_call(client, reader, group, system, images):
    with tracing.span(f"vision reader {reader}: pages {group[0]}-{group[-1]}", "CHAIN",
                      {"dps.reader": reader, "dps.pages": list(group)}):  # fmt: skip
        return _vision_call_inner(client, reader, group, system, images)


def _vision_call_inner(client, reader, group, system, images):
    try:
        res, meta = vision.call_vision(client, system, group, images)
    except Exception as e:  # noqa: BLE001
        if ("507" in str(e) or "413" in str(e)) and len(group) > 1:
            h = len(group) // 2
            a = _vision_call(client, reader, group[:h], system, images)
            b = _vision_call(client, reader, group[h:], system, images)
            # a half that fails keeps its error, so the lane counts the call as failed (review 8 Dec 2026)
            errors = [m["error"] for m in (a[2], b[2]) if m.get("error")]
            meta = {"split_retry": True} | ({"error": "; ".join(errors)} if errors else {})
            return reader, {"items": a[1].get("items", []) + b[1].get("items", [])}, meta
        res, meta = {"items": []}, {"error": str(e)}
    return reader, res, meta


def _text_call(client, text):
    with tracing.span("scan text reader (OCR text)", "CHAIN", {"dps.text_chars": len(text)}):
        return _text_call_inner(client, text)


def _text_call_inner(client, text):
    try:
        res, meta = client.call(TEXT_SYSTEM, text)
    except Exception as e:  # noqa: BLE001
        res, meta = {"items": []}, {"error": str(e)}
    return "text", res, meta


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], float(sys.argv[3]) if len(sys.argv) > 3 else 1.0)
