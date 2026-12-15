"""V4 / Wave 2 hybrid parser adapter (v3_hybrid, udr.v2 compatible).

Default engine stays DPS_PARSER_ENGINE=frozen_ctsdps with DPS_ENFORCE_FROZEN_PARSER=true for rollback safety.
When DPS_PARSER_ENGINE=v3_hybrid and DPS_ENFORCE_FROZEN_PARSER=false:
- Digital pages extract single-pass character/line geometry (`native.page_geometry`) with top-left `[x0, y0, x1, y1]`
  bounding boxes matching frozen `ctsdps` for CTS View-button highlights (`>= 99.5%` shadow parity).
- Pages that are scanned (`SCANNED_IMAGE` / `MIXED` without usable text) OR fail text-layer quality (`TEXT_SUSPECT`)
  render once under `PDFIUM_LOCK` and run outside the lock via a cached process-wide RapidOCR singleton (default
  onnxruntime, tested 2x faster than OpenVINO on dynamic crops on i5-1135G7 CPU), with automatic 90/270-degree
  sideways scan orientation recovery and line-level bounding boxes.
- Tabular pages run geometric table extraction (`geotable.extract_tables`) to populate `udr.v2` `Table` objects so
  Tier-1 structured certificate/statement grids work cleanly without running full `TableFormer` over prose pages.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import statistics
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from difflib import SequenceMatcher
from pathlib import Path

from dps.extraction import fast_pass
from dps.parsing.pdf_lock import PDFIUM_LOCK
from dps.pipeline import preflight

MODES = ("frozen_ctsdps", "v3_hybrid")
PARITY_MIN = 0.995
_OCR_LOCK = threading.Lock()
_OCR_ENGINE = None
_OCR_TLS = threading.local()
_CODE_SHA: str | None = None


def code_sha256() -> str:
    """Deterministic hash covering hybrid adapter, helper modules, frozen ctsdps baseline, and OCR models."""
    global _CODE_SHA
    if _CODE_SHA is None:
        from dps.rules import reconcile

        h = hashlib.sha256()
        pkg = Path(__file__).resolve().parents[1]  # src/dps
        for rel in (
            "parsing/hybrid_parser.py",
            "extraction/fast_pass.py",
            "pipeline/preflight.py",
            "parsing/vision.py",
        ):
            p = pkg / rel
            if p.is_file():
                h.update(rel.encode() + b"\0" + p.read_bytes() + b"\0")
        h.update(reconcile.EXPECTED_PARSER["code_sha256"].encode() + b"\0")
        sums = Path(__file__).resolve().parents[3] / "models" / "SHA256SUMS"
        if sums.is_file():
            h.update(sums.read_bytes())
        _CODE_SHA = h.hexdigest()
    return _CODE_SHA


def engine_mode() -> str:
    mode = (os.environ.get("DPS_PARSER_ENGINE") or "frozen_ctsdps").strip()
    if mode not in MODES:
        raise ValueError(f"DPS_PARSER_ENGINE must be one of {MODES}, got {mode!r}")
    return mode


def frozen_enforced() -> bool:
    return (os.environ.get("DPS_ENFORCE_FROZEN_PARSER") or "true").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


def _ensure_udr():
    from dps.rules.reconcile import parser_home

    home = str(parser_home())
    if home not in sys.path:
        sys.path.insert(0, home)
    from ctsdps.parsing.pdf import geotable, native
    from ctsdps.parsing.pdf.tables import looks_like_table_page
    from ctsdps.udr import schemas, store

    return schemas, store, native, geotable, looks_like_table_page


def _build_ocr(threads: int):
    from rapidocr import RapidOCR

    if os.environ.get("DPS_OCR_RUNTIME", "onnxruntime") == "openvino":
        from rapidocr import EngineType

        params = {
            **{f"{t}.engine_type": EngineType.OPENVINO for t in ("Det", "Cls", "Rec")},
            "EngineConfig.openvino.inference_num_threads": threads,
            "EngineConfig.openvino.num_streams": 1,
        }
    else:
        params = {
            "EngineConfig.onnxruntime.intra_op_num_threads": threads,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        }
    return RapidOCR(params=params)


def _get_ocr(parallel: bool = False):
    """Cached RapidOCR instance per process (sequential) or per worker thread (parallel pool)."""
    if parallel:
        eng = getattr(_OCR_TLS, "engine", None)
        if eng is None:
            eng = _build_ocr(threads=1)
            _OCR_TLS.engine = eng
        return eng
    global _OCR_ENGINE
    with _OCR_LOCK:
        if _OCR_ENGINE is not None:
            return _OCR_ENGINE
        _OCR_ENGINE = _build_ocr(threads=int(os.environ.get("DPS_OCR_THREADS", "2")))
        return _OCR_ENGINE


def _unrotate_pt(px: float, py: float, w_pt: float, h_pt: float, scale: float, deg: int) -> tuple[float, float]:
    """Map pixel coordinates from PIL.Image.rotate(deg, expand=True) back into unrotated PDF points."""
    rx, ry = px / scale, py / scale
    if deg == 90:
        return w_pt - ry, rx
    if deg == 270:
        return ry, h_pt - rx
    if deg == 180:
        return w_pt - rx, h_pt - ry
    return rx, ry


def _ocr_lines_with_boxes(
    pil_img, w_pt: float, h_pt: float, scale: float, *, parallel: bool = False
) -> list[tuple[str, list[float]]]:
    """Run RapidOCR on a rendered PIL image (with shared 90/270 sideways scan orientation recovery)."""
    from dps.parsing import vision

    ocr_eng = _get_ocr(parallel=True) if parallel else _get_ocr()
    txts, boxes, _, chosen_deg = vision.ocr_pil_oriented(ocr_eng, pil_img)

    out: list[tuple[str, list[float]]] = []
    for i, raw_t in enumerate(txts):
        s = str(raw_t).strip()
        if not s:
            continue
        box = [0.0, 0.0, w_pt, h_pt]
        if i < len(boxes) and len(boxes[i]) >= 4:
            mapped = [_unrotate_pt(float(p[0]), float(p[1]), w_pt, h_pt, scale, chosen_deg) for p in boxes[i]]
            xs = [pt[0] for pt in mapped]
            ys = [pt[1] for pt in mapped]
            box = [
                round(max(0.0, min(w_pt, min(xs))), 2),
                round(max(0.0, min(h_pt, min(ys))), 2),
                round(max(0.0, min(w_pt, max(xs))), 2),
                round(max(0.0, min(h_pt, max(ys))), 2),
            ]
        out.append((s, box))
    return out


_MAYBE_TABLE = re.compile(r"\d+(?:\.\d+)?")


def _append_geotables(tables_out: list, schemas, pno: int, method: str, geotables: list[dict]) -> None:
    """Convert raw geotable dicts into udr.v2 Table objects."""
    for gt in geotables:
        rows = gt.get("rows") or []
        if not rows:
            continue
        widths = {len(r) for r in rows}
        # Uniform columns (>=2 cols) indicate clean structured grid
        score = 0.85 if len(widths) == 1 and max(widths) >= 2 else 0.72
        tid = f"TABLE-{len(tables_out) + 1:05d}"
        tables_out.append(
            schemas.Table(
                table_id=tid,
                unit_id=f"PAGE-{pno:04d}",
                method=method,
                rows=rows,
                structure_score=score,
                locator=schemas.Locator(kind="pdf_page", page=pno, bbox=gt.get("bbox")),
            )
        )


def parse_pdf(
    pdf_path: str | Path,
    document_version_id: str,
    out_root: str | Path,
    parse_run_id: str | None = None,
    cancel=None,
) -> tuple[Path | None, str]:
    """Emit strict udr.v2 output for a PDF using native PDFium line geometry and RapidOCR only where needed."""
    schemas, store, native, geotable, looks_like_table_page = _ensure_udr()
    src = Path(pdf_path)
    if not src.is_file():
        return None, f"HYBRID_MISSING_FILE:{src.name}"

    info = preflight.inspect(src)
    if info.kind != "pdf":
        return None, f"HYBRID_UNSUPPORTED_KIND:{info.kind}"

    import pypdfium2 as pdfium
    from PIL import Image

    sha = preflight.sha256_file(src)
    run_id = parse_run_id or f"hybrid-{uuid.uuid4().hex[:12]}"
    render_scale = 150.0 / 72.0

    from dps.parsing import vision

    # Stage A: under PDFIUM_LOCK read native geometry for digital pages & JPEG bytes only for pages needing OCR
    page_records: list[dict] = []
    ocr_jobs: list[tuple[int, bytes, float, float, float]] = []
    cached_ocr_lines: dict[int, list[tuple[str, list[float]]]] = {}
    with PDFIUM_LOCK:
        doc = pdfium.PdfDocument(str(src))
        try:
            for idx in range(len(doc)):
                if cancel is not None and cancel.is_set():
                    return None, "HYBRID_CANCELLED"
                pno = idx + 1
                pkind = info.page_class.get(pno, preflight.DIGITAL)
                page = doc[idx]
                try:
                    w, h = float(page.get_width()), float(page.get_height())
                    geom = native.page_geometry(page)
                    raw_text = geom["text"].strip()
                    q, _ = fast_pass._quality(raw_text) if raw_text else ("NO_TEXT", 0.0)
                    # Native digital page OR MIXED page with substantial clean vector text (>=200 chars or >=12 lines)
                    # keeps zero-OCR native geometry (~5ms/p); sparse letterheads above large pasted images merge/OCR.
                    has_rich_native = (pkind == preflight.DIGITAL and raw_text and q != "TEXT_SUSPECT") or (
                        pkind == preflight.MIXED
                        and q != "TEXT_SUSPECT"
                        and (len(raw_text) >= 200 or len(geom["lines"]) >= 12)
                    )
                    if has_rich_native:
                        bands = geotable.page_bands(page) if raw_text and looks_like_table_page(raw_text) else None
                        page_records.append(
                            {
                                "pno": pno,
                                "kind": pkind,
                                "method": "native",
                                "w": w,
                                "h": h,
                                "geom": geom,
                                "bands": bands,
                            }
                        )
                        continue
                    # Skip OCR on confirmed blank scanned sheets (ink < BLANK_SCAN_INK)
                    if not raw_text:
                        tiny = page.render(scale=0.15).to_pil().convert("L")
                        hist = tiny.histogram()
                        ink = sum(hist[:200]) / max(sum(hist), 1)
                        if ink < fast_pass.BLANK_SCAN_INK:
                            page_records.append(
                                {"pno": pno, "kind": "BLANK", "method": "native", "w": w, "h": h, "geom": geom}
                            )
                            continue
                    # Genuine scanned or suspect/hybrid image-heavy page -> reuse shared OCR cache if present
                    if pkind == preflight.DIGITAL:
                        pkind = preflight.MIXED
                    cached = vision.ocr_cache_get(sha, pno) if src.stat().st_size >= 512 else None
                    if cached and cached.get("lines"):
                        cached_ocr_lines[pno] = [(str(t), list(b)) for t, b in cached["lines"]]
                        page_records.append(
                            {"pno": pno, "kind": pkind, "method": "flow_d_ocr", "w": w, "h": h, "geom": None}
                        )
                        continue
                    # Bound max pixel dimension at 1800px so oversized poster spreads stay responsive on CPU
                    page_scale = min(render_scale, 1800.0 / max(w, h, 1.0))
                    im = page.render(scale=page_scale).to_pil().convert("RGB")
                    buf = io.BytesIO()
                    im.save(buf, "PNG")
                    ocr_jobs.append((pno, buf.getvalue(), w, h, page_scale))
                    page_records.append(
                        {"pno": pno, "kind": pkind, "method": "flow_d_ocr", "w": w, "h": h, "geom": None}
                    )
                finally:
                    page.close()
        finally:
            doc.close()

    # Stage B: run thread-safe RapidOCR outside PDFIUM_LOCK (reverse order so concurrent scan lane meets in middle)
    ocr_results: dict[int, list[tuple[str, list[float]]]] = dict(cached_ocr_lines)
    ocr_errors: dict[int, str] = {}
    can_cache = src.stat().st_size >= 512

    def _run_ocr_job(job: tuple[int, bytes, float, float, float], use_parallel: bool):
        pno, img_bytes, w, h, p_scale = job
        if cancel is not None and cancel.is_set():
            return pno, None, "HYBRID_CANCELLED"
        cached = vision.ocr_cache_get(sha, pno) if can_cache else None
        if cached and cached.get("lines"):
            return pno, [(str(t), list(b)) for t, b in cached["lines"]], None
        try:
            with Image.open(io.BytesIO(img_bytes)) as im:
                lines_out = _ocr_lines_with_boxes(im, w, h, p_scale, parallel=use_parallel)
                if can_cache and lines_out:
                    vision.ocr_cache_put(
                        sha,
                        pno,
                        {"text": "\n".join(t for t, _ in lines_out), "lines": [[t, b] for t, b in lines_out], "deg": 0},
                    )
                return pno, lines_out, None
        except Exception as exc:  # noqa: BLE001 - fail closed via unit REVIEW_REQUIRED status
            return pno, [], f"OCR_FAILED:{type(exc).__name__}:{exc}"[:200]

    rev_jobs = list(reversed(ocr_jobs))
    if len(rev_jobs) >= 2:
        workers = min(len(rev_jobs), max(2, (os.cpu_count() or 4) // 2))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="v3-hybrid-ocr") as ex:
            for pno, res_lines, err in ex.map(lambda j: _run_ocr_job(j, True), rev_jobs):
                if err == "HYBRID_CANCELLED":
                    return None, "HYBRID_CANCELLED"
                if err:
                    ocr_errors[pno] = err
                ocr_results[pno] = res_lines or []
    else:
        for job in rev_jobs:
            pno, res_lines, err = _run_ocr_job(job, False)
            if err == "HYBRID_CANCELLED":
                return None, "HYBRID_CANCELLED"
            if err:
                ocr_errors[pno] = err
            ocr_results[pno] = res_lines or []

    # Stage C: assemble ContentUnits (line bounding boxes) and structured grid Tables
    units: list = []
    tables_out: list = []
    for rec in page_records:
        pno, w, h, pkind, method = rec["pno"], rec["w"], rec["h"], rec["kind"], rec["method"]
        blocks: list = []
        if rec["geom"] is not None:
            geom = rec["geom"]
            lines = geom["lines"]
            text = geom["text"]
            for order, ln in enumerate(lines, 1):
                blocks.append(
                    schemas.Block(
                        block_id=f"P{pno:04d}-B{order:04d}",
                        block_type="line",
                        reading_order=order,
                        text=ln["text"],
                        source_method="native",
                        confidence=1.0,
                        locator=schemas.Locator(
                            kind="pdf_page",
                            page=pno,
                            bbox=ln["box"] or [0.0, 0.0, w, h],
                        ),
                    )
                )
            # Extract geometric tables only on candidate table pages (mirrors frozen analyze_page + page_bands)
            words = geom["words"]
            if rec.get("bands") is not None or looks_like_table_page(text):
                _append_geotables(
                    tables_out, schemas, pno, "geotable", geotable.extract_tables(words, w, bands=rec.get("bands"))
                )
        else:
            ocr_lines = ocr_results.get(pno, [])
            text = "\n".join(t for t, _ in ocr_lines)
            for order, (ln, box) in enumerate(ocr_lines, 1):
                blocks.append(
                    schemas.Block(
                        block_id=f"P{pno:04d}-B{order:04d}",
                        block_type="line",
                        reading_order=order,
                        text=ln,
                        source_method="flow_d_ocr",
                        confidence=0.9,
                        locator=schemas.Locator(kind="pdf_page", page=pno, bbox=box),
                    )
                )
            if ocr_lines and looks_like_table_page(text):
                ocr_words = [{"text": ln, "box": box} for ln, box in ocr_lines]
                _append_geotables(
                    tables_out, schemas, pno, "geometry_on_ocr_lines", geotable.extract_tables(ocr_words, w)
                )

        u_status = "REVIEW_REQUIRED" if pno in ocr_errors else "PASSED"
        u_reasons = [ocr_errors[pno]] if pno in ocr_errors else []
        units.append(
            schemas.ContentUnit(
                unit_id=f"PAGE-{pno:04d}",
                unit_type="page",
                index=pno,
                kind=pkind,
                method=method,
                text=text,
                blocks=blocks,
                width=w,
                height=h,
                status=u_status,
                review_reasons=u_reasons,
            )
        )

    total = len(units)
    n_review = sum(1 for u in units if u.status != "PASSED")
    overall_q = "REVIEW_REQUIRED" if n_review else "PASSED"
    cov = schemas.CoverageLedger(
        units_total=total,
        units_published=total,
        units_missing=0,
        units_read=total,
        units_passed=total - n_review,
        units_review=n_review,
        units_blank=sum(1 for u in units if not u.text),
        units_failed=0,
        tables_total=len(tables_out),
        tables_review=sum(1 for t in tables_out if t.structure_score < 0.7),
        status=overall_q,
    )

    def build_manifest(c_refs, t_refs, indexes):
        return schemas.Manifest(
            schema_version=schemas.SCHEMA_VERSION,
            tenant="dps",
            document_version_id=document_version_id,
            parse_run_id=run_id,
            created_at=datetime.now(UTC).isoformat(),
            source={
                "file_name": src.name,
                "format": "pdf",
                "sha256": sha,
                "bytes": src.stat().st_size,
                "unit_count": total,
            },
            status="COMPLETED",
            quality_status=overall_q,
            content_partitions=c_refs,
            table_partitions=t_refs,
            indexes=indexes,
            quality_report="quality-report.json",
            provenance="provenance.json",
            coverage=cov,
        )

    provenance = {
        "engine": "v3_hybrid",
        "ctsdps": "0.2.0rc1+v3_hybrid",
        "code_sha256": code_sha256(),
        "schema_version": schemas.SCHEMA_VERSION,
        "ocr_pages": sorted([p for p, _, _, _, _ in ocr_jobs] + list(cached_ocr_lines)),
    }
    folder = store.publish(
        root=Path(out_root),
        tenant="dps",
        document_version_id=document_version_id,
        parse_run_id=run_id,
        units=units,
        tables=tables_out,
        build_manifest=build_manifest,
        quality_report={"status": overall_q, "units_total": total, "tables_total": len(tables_out)},
        provenance=provenance,
        max_units=250,
        target_bytes=2 * 1024 * 1024,
        zstd_level=3,
    )
    return folder, ""


def shadow_parity(frozen_folder: Path, hybrid_folder: Path) -> dict:
    """Normalized token agreement between frozen_ctsdps and v3_hybrid udr.v2 outputs (>= 99.5% gate)."""
    from dps.rules import reconcile

    _, ref_pages = reconcile.load_parse(frozen_folder)
    _, hyp_pages = reconcile.load_parse(hybrid_folder)
    scores: list[float] = []
    for pno in sorted(set(ref_pages) | set(hyp_pages)):
        w_ref = ref_pages[pno].words if pno in ref_pages else []
        w_hyp = hyp_pages[pno].words if pno in hyp_pages else []
        if not w_ref and not w_hyp:
            scores.append(1.0)
        elif not w_ref or not w_hyp:
            scores.append(0.0)
        elif w_ref == w_hyp:
            scores.append(1.0)
        else:
            scores.append(SequenceMatcher(None, w_ref, w_hyp, autojunk=False).ratio())
    parity = statistics.fmean(scores) if scores else 0.0
    return {
        "pages_checked": len(scores),
        "parity": round(parity, 5),
        "threshold": PARITY_MIN,
        "pass": len(scores) > 0 and parity >= PARITY_MIN,
    }
