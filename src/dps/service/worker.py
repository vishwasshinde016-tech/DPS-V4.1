"""DPS worker: claims jobs from cov_dps_job, runs the page router (text lane + scanned lane), and writes every
item into cov_dps_fact together with the job's new state, in one transaction (Part 9.1, D31).
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import os
import re
import socket
import threading
import time
from pathlib import Path

from sqlalchemy import insert, select, update

# dev fallback for work files when DPS_WORK_DIR is unset: None means ./out of the current folder, the same base as
# db.py's dev database (an installed wheel's parents would be the venv's Lib folder); tests may pin it
ROOT: Path | None = None
from dps.observability import tracing  # noqa: E402
from dps.service import db  # noqa: E402
from dps.service.facts import (  # noqa: E402, F401 - re-exported for callers & tests
    KIND,
    SPEC_VERSION,
    _date,
    _decimal,
    _error_detail,
    _fact_rows,
    _item_key,
    _ms,
    _provenance,
    _route_open,
    dps_code_sha256,
)
from dps.service.facts import _attempt_dir as _attempt_dir_base  # noqa: E402

log = logging.getLogger(__name__)


@tracing.traced("catalogue suggestions")
def _suggest_catalogue(eng, job: dict, rows: list[dict]) -> None:
    """Stage 4: after discovery, each obligation gets its CTS catalogue suggestion or is marked a custom covenant
    candidate (dps.extraction.catalogue); the reviewer decides in CTS."""
    from dps.extraction import catalogue

    with eng.connect() as c:
        cat = catalogue.masters(c, job.get("cp_id"))
    if not cat:
        return
    for r in rows:
        mid, score, why = catalogue.suggest(r, cat)
        if not why:
            continue
        r["covenant_master_id"], r["match_score"] = mid, score
        r["reasons_json"] = db.dumps_list([*db.loads_list(r["reasons_json"]), why])


@tracing.traced("workflow: onboarding")
def _run_onboarding(eng, job, doc, out_dir) -> tuple[list[dict], dict]:
    from dps.extraction import certificate, deterministic, fast_pass
    from dps.pipeline import run_document  # heavy imports only when a job runs

    if (det := deterministic.settle("onboarding", doc["path"], out_dir)) is not None:
        return det  # V3 7.3: a digital DOCX with no covenant wording, settled without a model call
    summary = run_document.main(doc["path"], str(out_dir), doc.get("cp_currency"), bool(doc.get("second_extractor")))
    from dps.pipeline import routing

    pages = fast_pass.read(doc["path"])
    routed_kind = routing.classify(pages, len(pages))
    title = (
        None
        if ("agreement" in routed_kind or "amendment" in routed_kind)
        else certificate.looks_like_certificate(pages)
    )
    if title and job.get("workflow") == "onboarding":
        # Stage 6 D1: a compliance certificate read as an agreement has its reported figures unread; it must never
        # become approvable here (the facts stay visible, provisional)
        summary = {
            **summary,
            "complete": False,
            "incomplete_reasons": [*(summary.get("incomplete_reasons") or []), f"CERTIFICATE_NOT_ONBOARDING:{title}"],
        }
    return json.loads((out_dir / "items.json").read_text(encoding="utf-8")), summary


@tracing.traced("workflow: amendment")
def _run_amendment(eng, job, doc, out_dir) -> tuple[list[dict], dict]:
    """The amendment's own obligations (same lanes as onboarding) plus every change operation it states, as written
    (DPS only extracts; CTS applies each change). Scanned pages are read through the scan lane's OCR text; a page no
    lane could read makes the result incomplete."""
    from dps.extraction import amendments, fast_pass
    from dps.service import changes

    pre = None
    follow_up = doc.get("mode") == "full_exhibit"  # a reviewer's "Extract full exhibit for review" (api, batch 4b)
    if not follow_up and os.environ.get("DPS_AMENDMENT_PREFLIGHT", "1") != "0":  # "0": bulk lanes first (pre-4a)
        # only the window is read: a full fast pass of Semtech's 430 pages alone took 31-100 s (batch 4a s1/s3)
        pre = _preflight(doc["path"], fast_pass.read(doc["path"], last=PREFLIGHT_PAGES), out_dir)
        if pre["hits"]:
            conformed = _extract_conformed_amendment(eng, job, doc, out_dir, pre)
            if conformed is not None:
                return conformed
            return _redline_blocked(pre)
    # P-04 / §6.8: for long restated/amendment PDFs where deterministic ops name specific target sections/pages,
    # run covenant extraction ONLY on the targeted amendment/section subset (+ definitions), falling back to full
    # extraction when no target section is detected.
    raw_pages = fast_pass.read(doc["path"])
    pre_ops = amendments.detect(raw_pages)
    pre_amend_pages, pre_cand_count = amendments.change_sentence_pages(raw_pages)
    pre_partial = bool(pre_ops) and (
        len(pre_ops) < pre_cand_count or bool(set(pre_amend_pages) - {o.page for o in pre_ops})
    )
    # P-04 restated agreement subsetting (e.g. MUFG 235p Annexure A): if the deed amends the whole Facility/Credit
    # Agreement into an attached restated annex (> 40 pages), keep deed cover pages + financial/covenant/definition
    # pages + schedule certificates instead of scanning 200+ agency/boilerplate pages.
    is_restated_annex = (
        len(raw_pages) > 40
        and bool(pre_ops)
        and any(
            re.search(r"\b(?:facility|credit|loan|original)\s+agreement\b", str(o.target or ""), re.I)
            or re.search(r"\b(?:annex|annexure|amended\s+facility)\b", str(o.new_text or "")[:200], re.I)
            for o in pre_ops
        )
    )
    if is_restated_annex:
        pre_partial = False
    subset_back: dict[int, int] | None = None
    subset_note: str | None = None
    if (
        pre_ops
        and not pre_partial
        and not follow_up
        and str(doc["path"]).lower().endswith(".pdf")
        and len(raw_pages) > 12
        and os.environ.get("DPS_AMENDMENT_TARGETED", "1").strip().lower() not in ("0", "false", "off", "no")
    ):
        from dps.rules import reconcile

        keep_set = {p.number for p in raw_pages[: (18 if is_restated_annex else 4)] if p.kind != "BLANK"}
        if is_restated_annex:
            _COV_KEEP = re.compile(
                r"\bfinancial\s+covenants?\b|\bcompliance\s+certificate\b|\bebitda\b|\bleverage\b|"
                r"\binterest\s+cover\b|\binterest\s+expense\b|\bdscr\b|\bnet\s+worth\b|"
                r"\bfixed\s+assets?\s+cover\b|\bsecurity\s+cover\b|\bloan\s+to\s+(?:value|cost)\b",
                re.I,
            )
            for p in raw_pages[18:]:
                if p.kind == "BLANK" or not p.text:
                    continue
                if p.number <= 21 and "contents" in p.text.lower():
                    continue
                if _COV_KEEP.search(p.text):
                    for adj in (p.number - 1, p.number, p.number + 1):
                        if 1 <= adj <= len(raw_pages) and raw_pages[adj - 1].kind != "BLANK":
                            keep_set.add(adj)
        target_tokens = [
            re.sub(r"^(?:Section|Clause|Article|Schedule)\s+", "", str(o.target or ""), flags=re.I).strip()
            for o in pre_ops
            if o.target
        ]
        for o in pre_ops:
            if o.page:
                for adj in (o.page - 1, o.page, o.page + 1):
                    if 1 <= adj <= len(raw_pages):
                        keep_set.add(adj)
        if not is_restated_annex:
            for p in raw_pages:
                if p.kind == "BLANK" or not p.text:
                    continue
                if any(tok and len(tok) >= 2 and tok.lower() in p.text.lower() for tok in target_tokens):
                    keep_set.add(p.number)
        keep_pages = sorted(keep_set)
        max_keep = max(25, min(60, len(raw_pages) // 3)) if is_restated_annex else min(25, max(8, len(raw_pages) // 2))
        if 0 < len(keep_pages) <= max_keep:
            sub_pdf = out_dir / "amendment_subset.pdf"
            out_dir.mkdir(parents=True, exist_ok=True)
            reconcile.subset_pdf(doc["path"], keep_pages, sub_pdf)
            subset_back = {idx + 1: orig for idx, orig in enumerate(keep_pages)}
            items, summary = _run_onboarding(eng, job, {**doc, "path": str(sub_pdf)}, out_dir)
            for it in items:
                pno = it.get("page") or (it.get("pages") or [None])[0]
                if str(pno or "").isdigit():
                    it["page"] = subset_back.get(int(pno), pno)
                if it.get("pages"):
                    it["pages"] = [subset_back.get(int(x), x) if str(x).isdigit() else x for x in it["pages"]]
            summary = {**summary, "amendment_subset_pages": keep_pages}
            if is_restated_annex:
                # only the financial/covenant pages of the restated agreement were read: its other covenants were
                # not extracted, so the result is never complete (a checker reads the annex)
                subset_note = f"AMENDMENT_SUBSET_READ:{len(keep_pages)}/{len(raw_pages)} pages"
        else:
            items, summary = _run_onboarding(eng, job, doc, out_dir)
    else:
        items, summary = _run_onboarding(eng, job, doc, out_dir)
    pages, unread = _with_ocr_text(raw_pages, out_dir / "scan" / "ocr_pages.json")
    full = " ".join(p.text or "" for p in pages)
    effective, source = amendments.effective_date(full)
    for it in items:
        it.setdefault("effective_from", None)
        it["effective_from"] = it["effective_from"] or effective
    ops = amendments.detect(pages)
    has_amend_wording = bool(amendments.HAS_AMEND_WORDING.search(full))
    is_redline_conformed = amendments.is_conformed_copy(full)
    amend_pages, cand_count = amendments.change_sentence_pages(pages)
    uncovered_pages = sorted(set(amend_pages) - {o.page for o in ops})
    partial_detected = bool(ops) and not is_redline_conformed and (len(ops) < cand_count or bool(uncovered_pages))
    llm_report: dict = {}
    if not is_redline_conformed:
        if not ops and (has_amend_wording or amend_pages):
            ops = amendments.detect_with_llm(pages, report=llm_report)
        elif partial_detected:
            # T-01: fewer ops than change sentences; the missed one may share a page with a found op, so the model
            # reads every page holding a change sentence, not only pages without any op
            extra_pages = [p for p in pages if p.number in (uncovered_pages or amend_pages)]
            extra_ops = amendments.detect_with_llm(extra_pages, report=llm_report)
            seen_ops = {(o.op, amendments.norm_ref(o.target)) for o in ops}
            for eo in extra_ops:
                k = (eo.op, amendments.norm_ref(eo.target))
                if k not in seen_ops:
                    seen_ops.add(k)
                    ops.append(eo)
    by_ocr = {p.number for p in pages if "OCR_TEXT" in p.notes}
    for op in ops:  # a clause number read by OCR can be wrong: the reviewer checks it against the page image
        if op.page in by_ocr and "CHANGE_READ_BY_OCR" not in op.reasons:
            op.reasons.append("CHANGE_READ_BY_OCR")
        if not effective and "EFFECTIVE_DATE_UNKNOWN" not in op.reasons:
            op.reasons.append("EFFECTIVE_DATE_UNKNOWN")
    if partial_detected:  # T-01: every change row of a partly-read letter is checked by a person
        for op in ops:
            if "AMENDMENT_OPS_PARTIAL" not in op.reasons:
                op.reasons.append("AMENDMENT_OPS_PARTIAL")
    changed = changes.change_items(ops, items, effective, source)
    # R-02: 0 ops on a non-conformed amendment ALWAYS adds AMENDMENT_OPS_NOT_READ regardless of wording.
    missing_ops = not ops and not is_redline_conformed
    restated_no_diff = not ops and bool(items) and bool(is_redline_conformed)
    if restated_no_diff:
        for it in items:
            it["state"] = "NEEDS_CONFIRMATION"
            it["reasons"] = [*list(it.get("reasons") or []), "RESTATED_AGREEMENT_NO_DIFF"]
    elif missing_ops:
        for it in items:
            it["state"] = "NEEDS_CONFIRMATION"
            it["reasons"] = [*list(it.get("reasons") or []), "AMENDMENT_OPS_NOT_READ"]
    if not effective:
        for x in items + changed:
            rs = list(x.get("reasons") or [])
            if "EFFECTIVE_DATE_UNKNOWN" not in rs:
                x["reasons"] = [*rs, "EFFECTIVE_DATE_UNKNOWN"]
            x["state"] = "NEEDS_CONFIRMATION"
    summary = {
        **summary,
        "amendment": {
            "effective_date": effective,
            "date_source": source,
            "operations": len(ops),
            "conformed_copy": is_redline_conformed,
            "restated_no_diff": restated_no_diff,
            "partial_ops": partial_detected,
            "llm_truncated": bool(llm_report.get("truncated")),
            "pages_read_by_ocr": sorted(by_ocr),
            "pages_unread": unread,
            "preflight": pre and {k: pre[k] for k in ("inspected", "ocr_pages", "seconds")},
        },
    }
    reasons = []
    if missing_ops:
        reasons.append("AMENDMENT_OPS_NOT_READ")
    if subset_note:
        reasons.append(subset_note)
    if partial_detected:
        reasons.append("AMENDMENT_OPS_PARTIAL")
    if llm_report.get("truncated"):
        reasons.append("AMENDMENT_TEXT_TRUNCATED")
    if not effective:
        reasons.append("EFFECTIVE_DATE_UNKNOWN")
    # batch 4f/4g: an instrument takes effect only once its prerequisites are met (signed counterparts, a guaranty
    # reaffirmation, fees). The document states what is required, never that it happened. The result is still
    # reconciled and reviewed; application waits for separate evidence or an authorized, source-backed determination
    # per prerequisite (spring_standin.record_activation / apply_amendment)
    activation = [x for x in changed if x.get("change_op") == "ACTIVATION"]
    summary["amendment"]["activation"] = activation and {
        "prerequisites": len(activation),
        "satisfied": 0,
        "gate": "APPLICATION_REQUIRES_SATISFACTION_EVIDENCE_OR_DETERMINATION",
    }
    # a change instruction may sit on a page nobody read: never a complete result (Semtech, 243 raster pages)
    if unread:
        reasons.append(f"AMENDMENT_PAGES_UNREAD:{','.join(map(str, unread[:40]))}")
    # the changes are strike-through / underline marks on an attached conformed agreement (Talen, Evertec, Semtech):
    # the text and OCR layers do not keep the marks, so a reviewer compares the exhibit with the agreement
    redline = amendments.redline_instruction(full)
    page = next((p.number for p in pages if amendments.redline_instruction(p.text or "")), None)
    summary["amendment"]["redline_instruction"] = {"page": page, "quote": redline} if redline else None
    if redline:  # the evidence travels with the result: the page and the sentence that makes it unreadable
        reasons.append(f"AMENDMENT_REDLINE_EXHIBIT:p{page}:strike-through/underline marks not readable")
    if follow_up:
        reasons += _full_exhibit_review(eng, doc, pages, unread, items + changed, summary, bool(redline))
    if reasons:
        summary["complete"] = False
        summary["incomplete_reasons"] = [*(summary.get("incomplete_reasons") or []), *reasons]
    return items + changed, summary


def _full_exhibit_review(eng, doc: dict, pages: list, unread: list, items: list, summary: dict, redline: bool):
    """The follow-up of a preflight-blocked amendment (batch 4b): the whole document was read, for review only. Its
    coverage is recorded against the source's preflight; every extracted item is marked review-only; the redline
    blocker stays (kept from the source if the full text no longer shows it), so the job is never complete, never
    approvable, and apply_amendment refuses it."""
    src_id = doc["follow_up_of"]
    with eng.connect() as c:
        src = c.execute(select(db.cov_dps_job).where(db.cov_dps_job.c.id == src_id)).mappings().first()
    src_counts = json.loads((src and src["counts_json"]) or "{}")
    src_pre = (src_counts.get("amendment") or {}).get("preflight") or {}
    blank = sum(1 for p in pages if p.kind == "BLANK")
    summary["amendment"]["follow_up"] = {
        "follow_up_of": src_id,
        "requested_by": doc.get("requested_by"),
        "requested_at": doc.get("requested_at"),
        "pages": len(pages),
        "blank": blank,
        "pages_read": len(pages) - blank - len(unread),
        "pages_unread": len(unread),
        "source_pages_inspected": len(src_pre.get("inspected") or []),
        "source_pages_not_inspected": src_pre.get("pages_not_inspected"),
    }
    for it in items:  # obligations and candidate changes from a redline exhibit: evidence for the reviewer only
        it["reasons"] = [*(it.get("reasons") or []), "FULL_EXHIBIT_REVIEW_ONLY"]
    out = [f"FULL_EXHIBIT_REVIEW_ONLY:follow-up of {src_id}"]
    if not redline:
        out.append(f"AMENDMENT_REDLINE_EXHIBIT:kept from {src_id}:strike-through/underline marks not readable")
    return out


PREFLIGHT_PAGES = 10  # an amendment states how it amends before its exhibits: Semtech p3/p7, Talen p1, Evertec p3


@tracing.traced("amendment preflight (redline check)")
def _preflight(path: str, pages: list, out_dir: Path) -> dict:
    """Batch 4a, backlog P1 "Early blockers": a bounded first look before the bulk lanes. Reads only the first
    PREFLIGHT_PAGES pages: the text layer where it is usable, else OCR with the scan lane's own render and engine
    (run_scanned.ocr_task, so the text is the text the full scan would give) in a short-lived pool. Returns the
    redline instructions found, with page, exact quote and the layer it was read from, and which pages it read."""
    from concurrent.futures import ThreadPoolExecutor

    from dps.extraction import amendments, fast_pass
    from dps.pipeline import run_scanned

    t0 = time.perf_counter()
    window = [p for p in pages if p.number <= PREFLIGHT_PAGES and p.kind != "BLANK"]
    need = [p.number for p in window if p.kind == "SCANNED" or p.quality == "TEXT_SUSPECT"]
    texts = {p.number: (p.text or "", "text") for p in window if p.number not in need}
    errors = {}
    if need:
        # ThreadPoolExecutor reuses thread-local RapidOCR sessions (_ENGINE_TLS) under PDFIUM_LOCK
        # without spawning ~400MB Python processes or re-importing Windows __main__ callers.
        tasks = [(path, n, 1.0) for n in need]
        with ThreadPoolExecutor(max_workers=min(4, len(need)), thread_name_prefix="dps-preflight") as pool:
            rows = list(pool.map(run_scanned.ocr_task, tasks))
        for n, text, _, err, _deg in rows:
            if err or len(text.strip()) < 20:
                errors[n] = err or "NO_TEXT"
            else:
                texts[n] = (text, "scan")
    hits = []
    for n in sorted(texts):
        q = amendments.redline_instruction(texts[n][0])
        if q:
            hits.append({"page": n, "quote": q, "lane": texts[n][1]})
    res = {
        "inspected": sorted(texts),
        "ocr_pages": sorted(set(need) - set(errors)),
        "unread_in_window": sorted(errors),
        # the window's own blanks are known; pages after it are not classified yet, blank or not
        "pages_not_inspected": [p.number for p in pages if p.kind != "BLANK" and p.number not in texts]
        + list(range(len(pages) + 1, fast_pass.page_count(path) + 1)),
        "hits": hits,
        "seconds": round(time.perf_counter() - t0, 2),
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "preflight.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    return res


def _redline_blocked(pre: dict) -> tuple[list[dict], dict]:
    """The preflight found the instruction that makes the changes strike-through/underline marks DPS cannot read:
    an explicit incomplete result for review, with the instruction as source-linked evidence and no change rows. The
    bulk lanes are deferred (DPS_AMENDMENT_PREFLIGHT=0 runs them); the pages not read are listed in preflight.json."""
    first = pre["hits"][0]
    items = [
        {
            "kind": "BLOCKER",
            "clause": None,
            "page": h["page"],
            "quote": h["quote"],
            "summary": "Changes are strike-through/underline marks DPS cannot read: compare the exhibit by hand",
            "state": "NEEDS_CONFIRMATION",
            "lane": h["lane"],
            "reasons": ["AMENDMENT_REDLINE_EXHIBIT"],
        }
        for h in pre["hits"]
    ]
    not_read = pre["pages_not_inspected"]
    return items, {
        "complete": False,
        "incomplete_reasons": [
            f"AMENDMENT_REDLINE_EXHIBIT:p{first['page']}:strike-through/underline marks not readable",
            f"PREFLIGHT_BULK_DEFERRED:{len(not_read)} pages not read",
        ],
        "items_needing_confirmation": len(items),
        "amendment": {
            "operations": 0,
            "linked": 0,
            "redline_instruction": {"page": first["page"], "quote": first["quote"], "lane": first["lane"]},
            "preflight": {k: pre[k] for k in ("inspected", "ocr_pages", "unread_in_window", "seconds")}
            | {"pages_not_inspected": len(not_read)},
        },
    }


_CONF_COVENANT_HINTS = re.compile(
    r"\b(?:financial\s+covenants?|affirmative\s+covenants?|negative\s+covenants?|reporting\s+covenants?|"
    r"leverage\s+ratio|interest\s+cover(?:age)?|debt\s+service\s+cover|fixed\s+charge\s+cover|"
    r"consolidated\s+(?:net\s+)?leverage|permitted\s+indebtedness|permitted\s+liens|restricted\s+payments|"
    r"capital\s+expenditures?|minimum\s+liquidity|net\s+worth|waiv(?:e|er|ing))\b",
    re.I,
)


def _extract_conformed_amendment(eng, job, doc, out_dir: Path, pre: dict) -> tuple[list[dict], dict] | None:
    """For digital conformed/redline amendments (Talen 529p, Evertec 371p, Evercommerce 375p, Travel+Leisure 288p),
    extract the opening amendment clauses + restated financial/negative/reporting covenant pages as
    NEEDS_CONFIRMATION (`CONFORMED_REDLINE_REVIEW`) instead of dropping the whole filing to 0 rows. Purely scanned
    redlines (>50% raster pages, e.g. Semtech) still return None so _redline_blocked defers bulk OCR."""
    from dps.extraction import amendments, fast_pass
    from dps.pipeline import run_agreement
    from dps.rules import reconcile
    from dps.service import changes

    if not str(doc["path"]).lower().endswith(".pdf"):
        return None
    pages = fast_pass.read(doc["path"])
    non_blank = [p for p in pages if p.kind != "BLANK"]
    digital = [p for p in non_blank if p.kind == "DIGITAL" and (p.text or "").strip()]
    if not non_blank or len(digital) < 0.5 * len(non_blank):
        return None  # primarily scanned (e.g. Semtech 420 scanned pages): defer bulk OCR
    keep_set = {p.number for p in digital[:15]}
    for p in digital[15:]:
        if _CONF_COVENANT_HINTS.search(p.text or ""):
            keep_set.add(p.number)
    keep = sorted(keep_set)[:80]
    if not keep:
        return None
    sub_pdf = out_dir / "conformed_subset.pdf"
    reconcile.subset_pdf(doc["path"], keep, sub_pdf)
    run_agreement.main(str(sub_pdf), str(out_dir / "text"), doc.get("cp_currency"), False)
    text_items_path = out_dir / "text" / "items.json"
    if not text_items_path.is_file():
        return None
    raw_items = json.loads(text_items_path.read_text(encoding="utf-8"))
    page_back = {idx + 1: orig for idx, orig in enumerate(keep)}
    items: list[dict] = []
    for it in raw_items:
        pno = it.get("page") or (it.get("pages") or [None])[0]
        orig_p = page_back.get(int(pno)) if str(pno or "").isdigit() else None
        it = {
            **it,
            "page": orig_p or pno,
            "pages": [
                page_back.get(int(x), x) if str(x).isdigit() else x
                for x in (it.get("pages") or ([orig_p] if orig_p else []))
            ],
            "state": "NEEDS_CONFIRMATION",
            "reasons": [*list(it.get("reasons") or []), "CONFORMED_REDLINE_REVIEW"],
        }
        items.append(it)
    full = " ".join(p.text or "" for p in digital)
    effective, source = amendments.effective_date(full)
    for it in items:
        it["effective_from"] = it.get("effective_from") or effective
    ops = amendments.detect([p for p in pages if p.number in keep_set])
    changed = changes.change_items(ops, items, effective, source)
    for ch in changed:
        ch["state"] = "NEEDS_CONFIRMATION"
        ch["reasons"] = [*list(ch.get("reasons") or []), "CONFORMED_REDLINE_REVIEW"]
    first = pre["hits"][0]
    blocker_items = [
        {
            "kind": "BLOCKER",
            "clause": None,
            "page": h["page"],
            "quote": h["quote"],
            "summary": "Changes use strike-through/underline marks; restated covenant clauses extracted for review",
            "state": "NEEDS_CONFIRMATION",
            "lane": h["lane"],
            "reasons": ["AMENDMENT_REDLINE_EXHIBIT"],
        }
        for h in pre["hits"]
    ]
    all_items = blocker_items + items + changed
    return all_items, {
        "complete": False,
        "incomplete_reasons": [
            f"AMENDMENT_REDLINE_EXHIBIT:p{first['page']}:strike-through/underline marks not readable; "
            f"{len(items)} conformed clauses extracted for review",
        ],
        "items_needing_confirmation": sum(1 for x in all_items if x.get("state") != "GROUNDED"),
        "amendment": {
            "effective_date": effective,
            "date_source": source,
            "operations": len(ops),
            "conformed_copy": True,
            "conformed_pages_extracted": keep,
            "redline_instruction": {"page": first["page"], "quote": first["quote"], "lane": first["lane"]},
            "preflight": {k: pre[k] for k in ("inspected", "ocr_pages", "unread_in_window", "seconds")}
            | {"pages_not_inspected": max(0, len(pages) - len(keep))},
        },
    }


def _with_ocr_text(pages: list, ocr_file: Path) -> tuple[list, list[int]]:
    """The amendment's pages with the scan lane's OCR text in place of an empty or suspect text layer, and the
    scanned or suspect pages that have no usable text at all. Change instructions were read from the text layer only
    (cb6349e): on a raster amendment they were silently missed."""
    import dataclasses

    need = [p for p in pages if p.kind == "SCANNED" or p.quality == "TEXT_SUSPECT"]
    if not need:
        return pages, []
    ocr = json.loads(ocr_file.read_text(encoding="utf-8")) if ocr_file.exists() else {"pages": {}, "errors": {}}
    out, unread = [], []
    for p in pages:
        t = (ocr["pages"].get(str(p.number)) or "").strip() if p in need else ""
        if p in need and (len(t) < 20 or str(p.number) in ocr["errors"]):
            unread.append(p.number)
        out.append(dataclasses.replace(p, text=t, notes=[*p.notes, "OCR_TEXT"]) if p in need and len(t) >= 20 else p)
    return out, unread


@tracing.traced("workflow: financial statements")
def _run_financials(eng, job, doc, out_dir) -> tuple[list[dict], dict]:
    """The statement's own figures as dated observations (DPS only extracts; CTS tests them)."""
    from dps.extraction import deterministic, fast_pass, financials
    from dps.extraction.extractor import AzureClient, load_env
    from dps.parsing import ocr_certificate

    hint = str(job["as_of_date"]) if job.get("as_of_date") else None
    if (det := deterministic.settle("financials", doc["path"], out_dir, hint)) is not None:
        return det  # V3 7.3: a canonical CSV/XLSX table, read without a model call
    pages = fast_pass.read(doc["path"])
    ocr_pages: list[int] = []
    if not any(financials.statement_pages(pages).values()) and str(doc["path"]).lower().endswith(".pdf"):
        scan_todo = [p for p in pages if p.kind == "SCANNED" or getattr(p, "quality", None) == "TEXT_SUSPECT"][:120]
        if scan_todo:
            ocr_pages = [p.number for p in scan_todo]
            ocr_done = {p.number: p for p in ocr_certificate.read_scanned(doc["path"], scan_todo, include_suspect=True)}
            pages = [ocr_done.get(p.number, p) for p in pages]
    if not any(financials.statement_pages(pages).values()):
        from dps.extraction import certificate

        if certificate.looks_like_covenant_report(pages) or certificate.looks_like_certificate(pages):
            items, summary = certificate.extract(AzureClient(load_env()), pages, hint, path=doc["path"])
            summary.setdefault("provenance", {})["ocr_pages"] = ocr_pages
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "items.json").write_text(
                json.dumps({"items": items, "summary": summary}, indent=1, default=str), encoding="utf-8"
            )
            return items, summary
    res = financials.extract(AzureClient(load_env()), pages, hint)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "items.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    reasons = [res["meta"]["error"]] if res["meta"].get("error") else []
    for r in res["meta"].get("incomplete_reasons") or []:
        if r not in reasons:
            reasons.append(r)
    if res["meta"].get("error") == "NO_STATEMENT_PAGES" and ocr_pages:
        reasons.append("SCANNED_PDF_NO_STATEMENTS")
    return res["items"], {
        "complete": not reasons,
        "incomplete_reasons": reasons,
        "statement_pages": res["pages"],
        "ocr_pages": ocr_pages,
        "items_needing_confirmation": sum(1 for i in res["items"] if i["state"] != "GROUNDED"),
    }


@tracing.traced("workflow: compliance certificate")
def _run_certificate(eng, job, doc, out_dir, preparsed_fn=None) -> tuple[list[dict], dict]:
    """Reported covenant figures with their period, scale, currency, page and sentence (dps.extraction.certificate).
    DPS only extracts; CTS tests each figure against the covenant's threshold."""
    from dps.extraction import certificate, fast_pass
    from dps.extraction.extractor import AzureClient, load_env
    from dps.parsing import ocr_certificate

    pages = fast_pass.read(doc["path"])
    is_pdf = str(doc["path"]).lower().endswith(".pdf")
    hint = str(job["as_of_date"]) if job.get("as_of_date") else None
    # a figure may sit in an image table (Maithon p10): image/suspect pages are OCR'd BEFORE the one AI call (PDF only)
    ocr_pages = (
        [p.number for p in pages if p.kind == "SCANNED" or getattr(p, "quality", None) == "TEXT_SUSPECT"]
        if is_pdf
        else []
    )
    if ocr_pages and len(pages) <= certificate.MAX_PAGES:
        pages = ocr_certificate.read_scanned(doc["path"], pages, include_suspect=True)
    # spec 7.4 tier 1: reuse speculative UDR parse when running inside _process, avoiding parsing the PDF twice
    udr_tables, tier1_note = None, None
    if certificate.geotable_enabled() and is_pdf:
        from dps.rules import reconcile

        try:
            folder, err = (
                preparsed_fn()
                if preparsed_fn is not None
                else reconcile.run_parser(doc["path"], doc["document_version_id"], out_dir / "udr-cert")
            )
            udr_tables = reconcile.parse_tables(folder) if folder else None
            tier1_note = None if folder else f"TIER1_PARSE_UNAVAILABLE:{str(err)[:80]}"
        except Exception as e:  # noqa: BLE001 - tier 2 reads every page; the reason is kept
            tier1_note = f"TIER1_PARSE_UNAVAILABLE:{type(e).__name__}"
    items, summary = certificate.extract(AzureClient(load_env()), pages, hint, path=doc["path"],
                                         udr_tables=udr_tables)  # fmt: skip
    summary["provenance"]["ocr_pages"] = ocr_pages
    summary["provenance"]["tier1_tables"] = len(udr_tables or [])
    if tier1_note:
        summary["provenance"]["tier1_note"] = tier1_note
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "items.json").write_text(json.dumps({"items": items, "summary": summary}, indent=1, default=str),
                                        encoding="utf-8")  # fmt: skip
    return items, summary


RUNNERS = {
    "onboarding": _run_onboarding,
    "amendment": _run_amendment,
    "financials": _run_financials,
    "certificate": _run_certificate,
}


def _mine(job_id: str, worker_id: str, attempt: int):
    """Every write a worker makes is conditional on still owning THIS attempt: a worker whose lease expired and
    whose job was claimed again (a new attempt) can no longer change the job, publish facts or reconcile them."""
    J = db.cov_dps_job
    return (J.c.id == job_id) & (J.c.worker_id == worker_id) & (J.c.attempt == attempt)


def _attempt_dir(job_id: str, attempt: int) -> Path:
    return _attempt_dir_base(job_id, attempt, root=ROOT)


@tracing.traced("Parser V1 reconciliation (all facts)")
def _reconcile_job(eng, job_id: str, worker_id: str, attempt: int, doc: dict, preparsed: tuple | None = None) -> None:
    """Parser Version One on the same immutable file, then every fact's evidence checked against its output.
    approvable only when the parse is bound to this document version and hash, complete, and no critical fact is
    unresolved; otherwise the job stays review_ready with the blockers visible (CTS cannot approve it).
    Only the published revision is reconciled, and only by the current owner of the current attempt."""
    from dps.extraction import fast_pass
    from dps.rules import reconcile

    J, F = db.cov_dps_job, db.cov_dps_fact
    n_pages = fast_pass.page_count(doc["path"])  # PDF pages, or the parser's units of a DOCX / XLSX / CSV (Stage 3)
    t0 = time.perf_counter()
    if preparsed is not None:
        folder, err = preparsed
    else:
        cancelled, done = _cancel_watch(eng, job_id, worker_id, attempt)  # cancel kills warm parser tree
        try:
            out = _attempt_dir(job_id, attempt) / "udr"
            folder, err = reconcile.run_parser(doc["path"], doc["document_version_id"], out, cancel=cancelled)
        finally:
            done.set()
    with eng.connect() as c:
        row = c.execute(select(J.c.result_revision, J.c.counts_json, J.c.error_detail).where(J.c.id == job_id)).first()
        revision = row[0]
        counts = json.loads(row[1] or "{}")
        prior_incomplete = [b for b in db.loads_list(row[2]) if b]
        facts = [dict(r) for r in c.execute(select(F).where(F.c.job_id == job_id, F.c.revision == revision)).mappings()]
    ocr_texts: dict[int, str] = {}
    scan_dir = _attempt_dir(job_id, attempt) / "scan"
    for fname in ("ocr.json", "ocr_pages.json"):
        fp = scan_dir / fname
        if fp.is_file():
            try:
                raw_ocr = json.loads(fp.read_text(encoding="utf-8"))
                page_map = (
                    raw_ocr.get("pages") if "pages" in raw_ocr and isinstance(raw_ocr["pages"], dict) else raw_ocr
                )
                if isinstance(page_map, dict):
                    for k, v in page_map.items():
                        if str(k).isdigit() and isinstance(v, str) and v.strip():
                            ocr_texts.setdefault(int(k), v)
            except Exception:  # noqa: BLE001
                pass
    res = reconcile.reconcile(
        facts, folder, err, doc["document_version_id"], doc["sha256"], n_pages, ocr_texts=ocr_texts or None
    )
    counts["reconcile"] = {**res.summary, "seconds": round(time.perf_counter() - t0, 1), "attempt": attempt}
    # batch 5c: a reconciled job on an unconfirmed route stays reviewable and is never approvable until an authorized
    # checker confirms the document type; prior extraction gaps (COUNT_CHECK_GAPS, LEDGER_UNEXPLAINED) also keep
    # the job non-approvable while preserving verified UDR bounding boxes for extracted items.
    route_open = _route_open(counts)
    ok = res.approvable and not route_open and not prior_incomplete
    blockers = [*prior_incomplete, *([route_open] if route_open else []), *res.blockers]
    with eng.begin() as c:
        # the job row first, conditionally: if this attempt no longer owns the job, nothing below is written
        n = c.execute(
            update(J)
            .where(_mine(job_id, worker_id, attempt), J.c.state == "review_ready", J.c.stage == "reconciling")
            .values(
                state="approvable" if ok else "review_ready",
                stage=(
                    "reconciled"
                    if ok
                    else ("reconcile_blocked" if (res.blockers or prior_incomplete) else "route_unconfirmed")
                ),
                parse_run_id=res.summary.get("parse_run_id"),
                counts_json=db.dumps_fit(counts, 2000),
                error_code=(
                    None if ok else ("RECONCILE_BLOCKED" if (res.blockers or prior_incomplete) else "ROUTE_UNCONFIRMED")
                ),
                error_detail=None if ok else db.dumps_list(blockers, 2000),
                modified_date=db.now(),
            )
        ).rowcount
        if n != 1:
            return  # withdrawn, or a newer attempt owns the job: its result stands
        for f in facts:
            v = res.facts[f["id"]]
            old = db.loads_list(f["reasons_json"])
            c.execute(
                update(F)
                .where(F.c.id == f["id"])
                .values(
                    state=f["state"] if v["state"] == "reconciled" else "unresolved",
                    bbox=json.dumps(v["bbox"]) if v["bbox"] else f["bbox"],
                    page_no=v["page"] or f["page_no"],
                    locator_source="udr" if v["state"] == "reconciled" else f["locator_source"],
                    reasons_json=db.dumps_list(
                        old + ["RECONCILED" if v["state"] == "reconciled" else "UNRESOLVED"] + v["reasons"]
                    ),
                    modified_date=db.now(),
                )
            )


@tracing.traced("statement preview (Parser V1 on statement pages)")
def _preview_statements(eng, job_id: str, worker_id: str, attempt: int, doc: dict, statement_pages, t0: float):
    """Statement-first preview (Part 45.4.3: on Cargills 3.9 s instead of 724 s, nothing missed): the parser reads
    only the statement pages (a derived copy of them), and each statement value it confirms gets its source page and
    box at once. Provisional by design: the copy is not the document, so the job can never become approvable from
    it and fact states are not changed; the full parse that follows re-checks every fact and replaces these links.
    `DPS_STATEMENT_PREVIEW=0` turns it off."""
    from dps.rules import reconcile

    keep = sorted({int(n) for v in (statement_pages or {}).values() for n in v})
    if not keep or os.environ.get("DPS_STATEMENT_PREVIEW", "1") == "0" or not doc["path"].lower().endswith(".pdf"):
        return  # the preview is a page subset of a PDF; a native document goes straight to the full reconciliation
    J, F = db.cov_dps_job, db.cov_dps_fact
    t1 = time.perf_counter()
    d = _attempt_dir(job_id, attempt) / "preview"
    sub = reconcile.subset_pdf(doc["path"], keep, d / "statement_pages.pdf")
    sha = hashlib.sha256(sub.read_bytes()).hexdigest()
    pv = f"PV-{sha[:33]}"
    folder, err = reconcile.run_parser(str(sub), pv, d / "udr", timeout_s=600)
    to_copy = {orig: k + 1 for k, orig in enumerate(keep)}
    back = {k: orig for orig, k in to_copy.items()}
    with eng.connect() as c:
        revision = c.execute(select(J.c.result_revision).where(J.c.id == job_id)).scalar()
        facts = [dict(r) for r in c.execute(select(F).where(F.c.job_id == job_id, F.c.revision == revision)).mappings()]
        counts = json.loads(c.execute(select(J.c.counts_json).where(J.c.id == job_id)).scalar() or "{}")
    on_pages = [{**f, "page_no": to_copy[f["page_no"]]} for f in facts if f["page_no"] in to_copy]
    res = reconcile.reconcile(on_pages, folder, err, pv, sha, len(keep))
    linked = [f for f in on_pages if res.facts[f["id"]]["state"] == "reconciled" and res.facts[f["id"]]["bbox"]]
    counts["preview"] = {
        "provisional": True,
        "linked": len(linked),
        "of": len(on_pages),
        "pages": keep,
        "parse_run_id": res.summary.get("parse_run_id"),
        "parse_error": err or None,
        "seconds": round(time.perf_counter() - t1, 1),
        "linked_at_s": round(time.perf_counter() - t0, 1),
    }
    with eng.begin() as c:
        n = c.execute(  # only while this attempt owns the job and the full reconciliation has not finished
            update(J)
            .where(_mine(job_id, worker_id, attempt), J.c.state == "review_ready", J.c.stage == "reconciling")
            .values(counts_json=db.dumps_fit(counts, 2000), modified_date=db.now())
        ).rowcount
        if n != 1:
            return
        for f in linked:
            v = res.facts[f["id"]]
            old = db.loads_list(next(x["reasons_json"] for x in facts if x["id"] == f["id"]))
            c.execute(
                update(F)
                .where(F.c.id == f["id"], F.c.revision == revision)
                .values(
                    bbox=json.dumps(v["bbox"]),
                    page_no=back[v["page"]],
                    reasons_json=db.dumps_list(old + [f"PREVIEW_SOURCE_LINKED:{res.summary.get('parse_run_id')}"]),
                    modified_date=db.now(),
                )
            )


def _reconcile_safely(
    eng, job_id: str, worker_id: str, attempt: int, doc: dict, preparsed: tuple | None = None
) -> None:
    """A reconciliation error never loses the written facts: the job stays review_ready, blocked, with the error.
    The error is recorded only while this attempt still owns the job."""
    try:
        _reconcile_job(eng, job_id, worker_id, attempt, doc, preparsed=preparsed)
    except Exception:  # noqa: BLE001
        with eng.begin() as c:
            c.execute(
                update(db.cov_dps_job)
                .where(
                    _mine(job_id, worker_id, attempt),
                    db.cov_dps_job.c.state == "review_ready",
                    db.cov_dps_job.c.stage == "reconciling",
                )
                .values(
                    stage="reconcile_blocked",
                    error_code="RECONCILE_ERROR",
                    error_detail=_error_detail(),
                    modified_date=db.now(),
                )
            )


HEARTBEAT_S = 60  # how often a running attempt renews its lease


def _heartbeat(eng, job_id: str, worker_id: str, attempt: int) -> threading.Event:
    """Keep this attempt's lease while it works (review fix 4); stops by itself once the attempt is not current.
    A transient database error is logged and the next beat retries (one error used to end the thread, so the lease
    expired while the job still ran)."""
    stop = threading.Event()

    def beat():
        while not stop.wait(HEARTBEAT_S):
            try:
                with eng.begin() as c:
                    if not db.renew_lease(c, job_id, worker_id, attempt=attempt):
                        return
            except Exception as e:  # noqa: BLE001 - a missed renewal is retried on the next beat
                log.warning("job %s: lease renewal failed (%s); retrying", job_id, type(e).__name__)

    threading.Thread(target=beat, daemon=True).start()
    return stop


CANCEL_POLL_S = 0.5  # how often a running attempt looks for a recorded cancellation


CANCEL_SEEN: dict[str, tuple[float, str]] = {}  # job id -> (perf_counter, reason) when its stop was set


def _cancel_watch(eng, job_id: str, worker_id: str, attempt: int) -> tuple[threading.Event, threading.Event]:
    """(cancelled, done): `cancelled` is set as soon as this attempt is no longer the running owner of the job (a
    cancel recorded by the API, or a newer attempt took over). The extractor stops scheduling model requests on it.
    Set `done` to end the watch."""
    cancelled, done = threading.Event(), threading.Event()
    J = db.cov_dps_job

    def watch():
        while not done.wait(CANCEL_POLL_S):
            try:
                with eng.connect() as c:
                    row = c.execute(select(J.c.state).where(_mine(job_id, worker_id, attempt))).first()
            except Exception:  # noqa: BLE001 - a missed poll is retried; it never cancels a job by itself
                continue
            if row is None or row[0] == "cancelled":
                reason = "cancelled" if row is not None else "not_this_attempt"
                CANCEL_SEEN[job_id] = (time.perf_counter(), reason)
                log.warning("job %s: stop set (%s)", job_id, reason)
                cancelled.set()
                return

    threading.Thread(target=watch, daemon=True, name=f"cancel-watch-{job_id[:8]}").start()
    return cancelled, done


def _fmt_route(v) -> str:
    """A routing value in a few words, for the live log."""
    if isinstance(v, list) and v and all(isinstance(x, str) for x in v):
        from collections import Counter

        return ", ".join(f"{k} x{n}" for k, n in Counter(v).items())
    return str(v)[:300]


def _route(job: dict, doc: dict) -> dict:
    """P0 routing (batch 5b): a bounded first look (routing.WINDOW pages, no model call) at what the document is,
    before any runner. A document that reads as another kind, or as two kinds, is held before extraction."""
    from dps.extraction import fast_pass
    from dps.pipeline import routing

    t0 = time.perf_counter()
    path = doc["path"]
    pages, total = fast_pass.read(path, last=routing.WINDOW), fast_pass.page_count(path)
    r = routing.route(job["workflow"], pages, total)
    confirmed = "first_pages" if r["decision"] == "PROCEED" and r["reason"] is None else None
    return {**r, "pages": pages, "total": total, "confirmed": confirmed, "path": path, "read_ms": _ms(t0)}


def _confirm_route(job: dict, routed: dict, summary: dict, out_dir: Path) -> dict:
    """Batch 5c: an unconfirmed route checked again after the runner, from evidence the runner already produced and
    without another read: the scan lane's OCR text for the routing window (a raster document) and the statement
    pages the financials runner found (an annual report whose statements start after the window). The requested kind
    alone -> confirmed; another kind -> WORKFLOW_MISMATCH after extraction; nothing -> still unconfirmed, and the job
    can be reviewed but not approved until an authorized checker confirms the document type (spring_standin)."""
    from dps.pipeline import routing

    t0 = time.perf_counter()
    pages, _ = _with_ocr_text(routed["pages"], out_dir / "scan" / "ocr_pages.json")
    found = routing.classify(pages, routed["total"])
    st = {k: v for k, v in (summary.get("statement_pages") or {}).items() if v}
    if len(st) >= 2 and "financials" not in found:  # the same two-kind rule as the first look, over every page
        ev = "runner statement pages: " + ", ".join(f"{k} p{v[0]}" for k, v in st.items())
        found["financials"] = {"page": min(min(v) for v in st.values()), "evidence": ev}
    if job["workflow"] == "financials" and summary.get("fastpath") == "DET_TABLE" and "financials" not in found:
        found["financials"] = {"page": 1, "evidence": "canonical tabular statement (DET_TABLE)"}
    cert = summary.get("certificate") or {}
    if job["workflow"] == "certificate" and cert.get("reported") and "certificate" not in found and routed.get("path"):
        # Covenant calculation schedules inside investor/compliance reports (>15p window) confirmed by extraction
        from dps.extraction import certificate, fast_pass

        if title := certificate.looks_like_covenant_report(fast_pass.read(routed["path"])):
            found["certificate"] = {"page": 1, "evidence": f"covenant report ({title}; {cert['reported']} reported)"}
    want = routing.KIND_OF[job["workflow"]]
    others = sorted(k for k in found if k != want)
    out = {"found_after": {k: v["page"] for k, v in found.items()}, "confirm_ms": _ms(t0)}
    if others:
        ev = found[others[0]]
        out["mismatch"] = (f"WORKFLOW_MISMATCH:requested {job['workflow']}, document reads as {others[0]} after "
                           f"extraction (p{ev['page']}: '{ev['evidence'][:60]}')")  # fmt: skip
    elif want in found:
        out["confirmed"] = "runner_evidence"
    return out


def process(eng, job_id: str, worker_id: str = "dps") -> None:
    """One DPS job (the CTS bridge and the DPS View API both end here)."""
    _process_traced(eng, job_id, worker_id)


def _process_traced(eng, job_id: str, worker_id: str = "dps") -> None:
    """One DPS job; with tracing on, one span holding every stage, lane, pack and model call of the job."""
    with tracing.span("DPS job (worker.process)", "CHAIN", {"dps.job_id": job_id, "dps.worker_id": worker_id}) as s:
        _process(eng, job_id, worker_id)
        with eng.connect() as c:
            row = c.execute(select(db.cov_dps_job).where(db.cov_dps_job.c.id == job_id)).mappings().first()
        if row:
            tracing.set_attrs(
                s,
                {
                    "dps.workflow": row["workflow"],
                    "dps.state": row["state"],
                    "dps.stage": row["stage"],
                    "dps.attempt": row["attempt"],
                    "dps.error_code": row["error_code"],
                    "dps.counts": row["counts_json"],
                    "dps.timings": row["timings_json"],
                },
            )
            tracing.set_io(
                s,
                output={
                    "state": row["state"],
                    "stage": row["stage"],
                    "error_code": row["error_code"],
                    "error_detail": row["error_detail"],
                },
            )


def _process(eng, job_id: str, worker_id: str = "dps") -> None:
    with eng.begin() as c:
        job = dict(c.execute(select(db.cov_dps_job).where(db.cov_dps_job.c.id == job_id)).mappings().one())
    if job["worker_id"] != worker_id:
        return  # not claimed by this worker
    attempt = job["attempt"]
    doc = json.loads(job["document_version_ids"])[0]
    out_dir = _attempt_dir(job_id, attempt)  # each attempt writes its own artifacts; none overwrites another's
    t0 = time.perf_counter()
    stop_beat = _heartbeat(eng, job_id, worker_id, attempt)
    cancelled, stop_watch = _cancel_watch(eng, job_id, worker_id, attempt)
    J = db.cov_dps_job
    from dps.extraction import extractor

    extractor.set_job_stop(cancelled)  # cooperative cancel: no new model request once cancellation is recorded
    usage_token, usage_ledger = extractor.begin_job_usage()
    try:
        if job["state"] == "review_ready" and job["stage"] == "reconciling":  # reclaimed after a lost worker
            _reconcile_safely(eng, job_id, worker_id, attempt, doc)
            return
        with eng.begin() as c:
            c.execute(
                update(J)
                .where(_mine(job_id, worker_id, attempt), J.c.state == "running")
                .values(stage="extracting", modified_date=db.now())
            )
        runner = RUNNERS.get(job["workflow"])  # no fallback: an unknown workflow is never run as onboarding
        routed = _route(job, doc) if runner else None
        held = None
        if runner is None:
            held = f"UNSUPPORTED_WORKFLOW:{job['workflow']}"
        elif routed["decision"] == "HOLD":
            held = routed["reason"]  # WORKFLOW_MISMATCH / MIXED_BUNDLE: held before extraction
        if held:
            items, summary = [], {"complete": False, "incomplete_reasons": [held]}
            spec_thread, spec_out, spec_cancel = None, None, None
        else:
            # Start speculative UDR parse concurrently with LLM calls for PDFs so parse cost hides behind network I/O
            spec_out: dict = {}
            spec_thread = None
            spec_cancel = None
            if doc["path"].lower().endswith(".pdf") and os.environ.get("DPS_SPECULATIVE_PARSE", "1") != "0":
                from dps.extraction import fast_pass
                from dps.rules import reconcile

                # Only run concurrent speculative OCR/parse when scanned pages < 10; on scan-heavy PDFs (e.g. U15
                # 144p), running v3_hybrid OCR simultaneously with run_scanned doubles RapidOCR RAM (~+700 MB) and
                # contends on CPU. Deferring until after run_scanned lets v3_hybrid reuse warm vision.ocr_cache.
                try:
                    scanned_cnt = sum(1 for p in fast_pass.read(doc["path"]) if p.kind == "SCANNED")
                except Exception:
                    scanned_cnt = 0
                if scanned_cnt < 10:
                    spec_cancel = threading.Event()
                    udr_dir = out_dir / "udr"

                    def _spec_parse():
                        try:
                            if cancelled.is_set():
                                spec_cancel.set()
                            spec_out["res"] = reconcile.run_parser(
                                doc["path"], doc["document_version_id"], udr_dir, cancel=spec_cancel
                            )
                        except Exception as ex:  # noqa: BLE001
                            spec_out["res"] = (None, f"PARSE_FAILED:{type(ex).__name__}")

                    spec_thread = threading.Thread(  # copy_context: the parse logs under this job (live log)
                        target=contextvars.copy_context().run, args=(_spec_parse,), daemon=True,
                        name=f"spec-parse-{job_id[:8]}",
                    )  # fmt: skip
                    spec_thread.start()

            def _wait_spec():
                if spec_thread is not None:
                    while spec_thread.is_alive():
                        if cancelled.is_set():
                            if spec_cancel is not None:
                                spec_cancel.set()
                            return None, "PARSER_CANCELLED"
                        spec_thread.join(timeout=0.25)
                return spec_out.get("res", (None, "PARSE_UNAVAILABLE"))

            try:
                if runner is _run_certificate and spec_thread is not None:
                    items, summary = runner(eng, job, doc, out_dir, preparsed_fn=_wait_spec)
                else:
                    items, summary = runner(eng, job, doc, out_dir)
            except Exception:
                if spec_cancel is not None:
                    spec_cancel.set()
                if spec_thread is not None:
                    spec_thread.join(timeout=5)
                raise
            if cancelled.is_set():
                if spec_cancel is not None:
                    spec_cancel.set()
                if spec_thread is not None:
                    spec_thread.join(timeout=5)
                return  # cancelled while extracting: nothing is published (the publish below is conditional too)
            moved = None
            if routed["reason"] == "ROUTING_UNCONFIRMED":
                routed = {**routed, **_confirm_route(job, routed, summary, out_dir)}
                moved = routed.get("mismatch")  # facts stay visible, provisional, for review
            if moved:
                summary = {**summary, "complete": False,
                           "incomplete_reasons": [*(summary.get("incomplete_reasons") or []), moved]}  # fmt: skip
        incomplete_reasons = list(summary.get("incomplete_reasons") or [])
        complete = bool(summary.get("complete"))
        log.info("Reading: %s", f"{job['workflow']} reader finished: {len(items)} item(s) read, "
                                 + ("complete" if complete else "NOT complete (kept for review)"))  # fmt: skip
        # Isolated count/ledger/schedule gaps on a document with extracted items still reconcile cleanly against UDR
        # while staying non-approvable (`review_ready`); hard lane errors, workflows mismatches, or redlines do not.
        _hard_incomplete = (
            "AMENDMENT_REDLINE_EXHIBIT",
            "AMENDMENT_OPS_NOT_READ",
            "PREFLIGHT_BULK_DEFERRED",
            "WORKFLOW_MISMATCH",
            "LANE_ERROR",
            "LANE_MISSING",
            "ALL_PACKS_FAILED",
            "FAILED_OR_TRUNCATED_PACKS",
            "RESIDUAL_PASS_FAILED",
            "G1_COVERAGE",
            "NO_STATEMENT_PAGES",
            "CERT_TEST_DATE_UNKNOWN",
            "CERTIFICATE_NOT_ONBOARDING",
        )
        rows = _fact_rows(job, items, doc["document_version_id"], revision=attempt)
        # Source coverage (from DPS-V4): an independent inventory of duty / change / declaration / figure sentences in
        # the source; one with no matching row is a gap, the job is not complete and every row says why, so a missed
        # covenant is never silent. Kept off the redline-deferred path, which has its own evidence.
        coverage = None
        if not held and not any(str(b).startswith("PREFLIGHT_BULK_DEFERRED") for b in incomplete_reasons):
            from dps.service import source_coverage

            if cancelled.is_set():
                if spec_cancel is not None:
                    spec_cancel.set()
                return
            coverage = source_coverage.assess(
                job["workflow"], doc["path"], out_dir, rows, _with_ocr_text,
                pages=summary.pop("_coverage_pages", None), cancelled=cancelled,
            )
            if cancelled.is_set():
                if spec_cancel is not None:
                    spec_cancel.set()
                return
            if coverage["gaps"]:
                incomplete_reasons.insert(0, f"SOURCE_COVERAGE_OPEN:{len(coverage['gaps'])}")
                complete = False
            log.info("Rules: %s", f"source coverage: {coverage['matched']} of {coverage['candidates']} duty "
                                  f"sentences matched, {len(coverage['gaps'])} open")  # fmt: skip
        should_reconcile = complete or (
            bool(rows)
            and not any(str(r).removeprefix("text:").startswith(_hard_incomplete) for r in incomplete_reasons)
        )
        if not should_reconcile and spec_cancel is not None:
            spec_cancel.set()
            if spec_thread is not None:
                spec_thread.join(timeout=5)
        if job["workflow"] != "certificate":  # a certificate's figures are reported values, not covenants
            _suggest_catalogue(eng, job, rows)
        if not should_reconcile:
            for r in rows:
                r["stage"] = "provisional"
        log.info("Rules: %s", f"{len(rows)} facts saved in DPS's own store; "
                               + ("next: check each against Parser V1's text (reconcile)" if should_reconcile
                                  else "kept provisional (not approvable)"))  # fmt: skip
        with eng.begin() as c:
            # state first, conditionally on owning this attempt; facts only if it succeeded (same transaction)
            n = c.execute(
                update(J)
                .where(_mine(job_id, worker_id, attempt), J.c.state == "running")
                .values(
                    state="review_ready" if should_reconcile else "incomplete",  # facts kept, stage provisional
                    stage="reconciling" if should_reconcile else "incomplete",
                    result_revision=attempt,
                    result_uri=str(out_dir),
                    counts_json=db.dumps_fit(
                        {
                            "facts": len(rows),
                            "source_coverage": {
                                "candidates": coverage["candidates"], "matched": coverage["matched"],
                                "open": len(coverage["gaps"]), "ms": coverage["elapsedMs"],
                            } if coverage else None,
                            "needs_confirmation": summary.get("items_needing_confirmation"),
                            "page_kinds": summary.get("page_kinds"),
                            "amendment": summary.get("amendment"),
                            "statement_pages": summary.get("statement_pages"),
                            "certificate": summary.get("certificate"),
                            # ROUTING_UNCONFIRMED (nothing recognisable in the window) proceeds and is shown here
                            "routing": routed
                            and {
                                "decision": routed["decision"],
                                "reason": routed["reason"],
                                "found": {k: v["page"] for k, v in routed["found"].items()},
                                "confirmed": routed.get("confirmed"),
                                **{k: routed[k] for k in ("found_after", "read_ms", "confirm_ms") if k in routed},
                            },
                            "attempt": attempt,
                        },
                        2000,
                    ),
                    timings_json=db.dumps_fit(
                        {
                            "wall_s": round(time.perf_counter() - t0, 1),
                            "lanes": summary.get("lane_seconds"),
                            "provenance": _provenance(summary),
                        },
                        4000,
                    ),
                    error_code=None if complete else "INCOMPLETE",
                    error_detail=None if complete else db.dumps_list(incomplete_reasons, 2000),
                    modified_date=db.now(),
                )
            ).rowcount
            if n != 1:
                return  # cancelled, or a newer attempt owns the job: never publish over it
            for i in range(0, len(rows), 500):  # one multi-row insert per batch
                c.execute(insert(db.cov_dps_fact), rows[i : i + 500])
        if should_reconcile:
            preparsed = None
            if spec_thread is not None:
                # Forward live job cancellations to speculative parse worker while joining
                while spec_thread.is_alive():
                    if cancelled.is_set():
                        if spec_cancel is not None:
                            spec_cancel.set()
                        break
                    spec_thread.join(timeout=0.25)
                if not cancelled.is_set() and "res" in spec_out:
                    preparsed = spec_out["res"]
            if summary.get("statement_pages") and not (preparsed and preparsed[0] is not None and preparsed[1] == ""):
                try:
                    _preview_statements(eng, job_id, worker_id, attempt, doc, summary["statement_pages"], t0)
                except Exception:  # noqa: BLE001 - a preview failure never stops the authoritative reconciliation
                    log.warning("statement preview failed for %s: %s", job_id, _error_detail(300))
            _reconcile_safely(eng, job_id, worker_id, attempt, doc, preparsed=preparsed)
    except Exception as e:  # noqa: BLE001
        with eng.begin() as c:
            c.execute(  # a late failure of a superseded attempt changes nothing
                update(J)
                .where(_mine(job_id, worker_id, attempt), J.c.state == "running")
                .values(
                    state="failed_retry",
                    stage="error",
                    error_code=type(e).__name__,
                    error_detail=_error_detail(),
                    modified_date=db.now(),
                )
            )
    finally:
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "azure_usage.json").write_text(json.dumps(usage_ledger.snapshot()), encoding="utf-8")
        except OSError:
            pass
        extractor.end_job_usage(usage_token)
        stop_beat.set()
        stop_watch.set()
        extractor.set_job_stop(None)


ERROR_BACKOFF_S = (1.0, 2.0, 5.0, 10.0, 30.0)  # waits after consecutive worker-loop errors (the last one repeats)


def run_forever(eng, stop: threading.Event, poll_s: float = 1.0) -> None:
    """Claim and process jobs until `stop`. A database error while claiming (MySQL 1213 deadlock when two workers
    claim at once, 2013 lost connection) or an error escaping a job is logged and the loop goes on after a short
    back-off: the job a failed attempt held returns through its lease (db.claim_next_job). Before the 7 Dec 2026
    concurrent crash-recovery check, one deadlock ended the worker thread for good while /ready still said 200."""
    worker_id = f"{socket.gethostname()}-{threading.get_ident()}"[:64]
    errors = 0
    while not stop.is_set():
        job_id = None
        try:
            with eng.connect() as c:
                c.info["dps_lock"] = True  # BEGIN IMMEDIATE on SQLite: the claim reads then writes
                with c.begin():
                    job_id = db.claim_next_job(c, worker_id)
            if job_id:
                process(eng, job_id, worker_id)
            errors = 0
        except Exception:  # noqa: BLE001 - the worker must outlive any single claim or job
            errors += 1
            log.exception("worker %s: loop error %d (job %s); continuing", worker_id, errors, job_id)
            stop.wait(ERROR_BACKOFF_S[min(errors, len(ERROR_BACKOFF_S)) - 1] * poll_s)
            continue
        if not job_id:
            stop.wait(poll_s)
