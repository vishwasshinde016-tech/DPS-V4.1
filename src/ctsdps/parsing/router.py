"""One entry point for every accepted document: Parser.parse(path, tenant, document_version_id) -> parse run folder.

The DMS has already validated, stored and authorised the source; DPS reads it, never changes it, and publishes one
immutable parse run (all-or-nothing). Formats outside the allowlist are recorded as REJECTED, not guessed at.
"""

from __future__ import annotations

import hashlib
import platform
import time
import uuid
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path

import ctsdps
from ctsdps.parsing.common import ParseResult, detect_format, sha256_file
from ctsdps.parsing.csv_parse import parse_csv
from ctsdps.parsing.docx_parse import image_to_pdf, parse_docx
from ctsdps.parsing.pdf import flowd
from ctsdps.parsing.pdf.analyze import AnalysisPool
from ctsdps.parsing.pdf.ocr_pool import OcrPool
from ctsdps.parsing.pdf.parse import parse_pdf
from ctsdps.parsing.pdf.tables import TableFormer
from ctsdps.parsing.quality import coverage
from ctsdps.parsing.xlsx_parse import parse_xlsx
from ctsdps.settings import Settings
from ctsdps.udr.schemas import Manifest
from ctsdps.udr.store import publish, safe_id

ALLOWED = ("PDF", "DOCX", "XLSX", "CSV")
IMAGES = ("PNG", "JPEG", "TIFF")
PACKAGES = ("pypdfium2", "rapidocr", "openvino", "onnxruntime", "camelot-py", "lxml", "zstandard", "pydantic",
            "numpy", "pillow", "opencv-python-headless")


def new_parse_run_id() -> str:
    return f"PARSE-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"


def source_unit_count(path: Path, fmt: str) -> int | None:
    """The source's own unit count, independent of the parser: PDF pages, XLSX worksheets. None when unknown
    or unreadable (the parse itself then reports the problem)."""
    try:
        if fmt == "PDF":
            import pypdfium2 as pdfium

            doc = pdfium.PdfDocument(str(path))
            try:
                return len(doc)
            finally:
                doc.close()
        if fmt == "XLSX":
            import re
            import zipfile

            wb = zipfile.ZipFile(path).read("xl/workbook.xml").decode("utf-8", "replace")
            return len(re.findall(r"<(?:\w+:)?sheet\b", wb))
    except Exception:  # noqa: BLE001 - counting is best effort; the parse reports the real error
        return None
    return None


class Parser:
    """Keeps the OCR worker pool and the TableFormer worker warm across documents. Close it when done."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings()
        self.ocr = OcrPool(self.settings.ocr_workers, self.settings.ocr_threads_per_worker, self.settings.models_dir,
                           self.settings.ocr_runtime, self.settings.ocr_pages_per_worker or None)
        self.tf = TableFormer(self.settings.heavy_python)
        self.analysis = AnalysisPool(self.settings.analysis_workers)
        self._model_hashes: dict[str, str] | None = None

    def close(self) -> None:
        self.ocr.close()
        self.tf.close()
        self.analysis.close()

    def __enter__(self) -> Parser:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _models(self) -> dict[str, str]:
        if self._model_hashes is None:
            self._model_hashes = {}
            for name in sorted(flowd.MODEL_FILES):
                p = self.settings.models_dir / name
                self._model_hashes[name] = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "MISSING"
        return self._model_hashes

    def parse(self, path: Path, tenant: str, document_version_id: str, parse_run_id: str | None = None) -> Path:
        path = Path(path)
        safe_id(tenant, "tenant")
        safe_id(document_version_id, "document_version_id")
        run_id = parse_run_id or new_parse_run_id()
        t0 = time.perf_counter()
        fmt = detect_format(path)
        result = ParseResult()
        status = "COMPLETED"
        expected = source_unit_count(path, fmt)  # counted before parsing, so an aborted run still reports it
        try:
            if fmt == "PDF":
                parse_pdf(path, result, self.ocr, self.tf, self.settings.table_score_threshold, self.analysis)
            elif fmt == "DOCX":
                parse_docx(path, result, self.ocr)
            elif fmt == "XLSX":
                parse_xlsx(path, result)
            elif fmt == "CSV":
                parse_csv(path, result, self.settings.csv_batch_rows)
            elif fmt in IMAGES and self.settings.allow_images:
                parse_pdf(image_to_pdf(path.read_bytes(), path.suffix.lower()), result, self.ocr, self.tf,
                          self.settings.table_score_threshold, self.analysis)
            else:
                status = "REJECTED"
                result.warn("FORMAT_NOT_ALLOWED", f"{fmt} is not on the allowlist {ALLOWED}"
                            + ("" if fmt not in IMAGES else " (images: CTSDPS_ALLOW_IMAGES)"))
        except Exception as ex:  # noqa: BLE001 - a document that cannot be read is published as FAILED
            status = "FAILED"
            result.warn("PARSE_FAILED", f"{type(ex).__name__}: {ex}")
        seconds = round(time.perf_counter() - t0, 3)
        ledger = coverage(result.units, result.tables, rejected=status != "COMPLETED",
                          expected=None if status == "REJECTED" else expected)
        source = {"file_name": path.name, "format": fmt, "sha256": sha256_file(path), "bytes": path.stat().st_size,
                  "unit_count": expected if expected is not None else len(result.units),
                  "units_published": len(result.units)}
        quality_report = {"coverage": ledger.model_dump(),
                          "units": [{"unit_id": u.unit_id, "kind": u.kind, "method": u.method, "status": u.status,
                                     "reasons": u.review_reasons, "quality": u.quality} for u in result.units],
                          "warnings": [w.model_dump() for w in result.warnings]}
        provenance = {"ctsdps": ctsdps.__version__, "code_sha256": code_sha256(),
                      "python": platform.python_version(),
                      "platform": platform.platform(),
                      "packages": {p: _version(p) for p in PACKAGES},
                      "flow_d_models_sha256": self._models() if fmt in ("PDF", "DOCX", *IMAGES) else {},
                      "settings": {"ocr_workers": self.settings.ocr_workers, "ocr_runtime": self.settings.ocr_runtime,
                                   "analysis_workers": self.settings.analysis_workers,
                                   "ocr_pages_per_worker": self.settings.ocr_pages_per_worker,
                                   "ocr_threads_per_worker": self.settings.ocr_threads_per_worker,
                                   "table_score_threshold": self.settings.table_score_threshold,
                                   "tableformer_available": self.tf.available,
                                   "allow_images": self.settings.allow_images},
                      "metrics": result.metrics, "seconds_total": seconds}

        def build(c_refs, t_refs, indexes) -> Manifest:
            return Manifest(tenant=tenant, document_version_id=document_version_id, parse_run_id=run_id,
                            created_at=datetime.now(UTC).isoformat(timespec="seconds"), source=source,
                            status=status, quality_status=ledger.status, content_partitions=c_refs,
                            table_partitions=t_refs, indexes=indexes, quality_report="quality-report.json",
                            provenance="provenance.json", coverage=ledger, warnings=result.warnings)

        s = self.settings
        return publish(root=s.derived_root, tenant=tenant, document_version_id=document_version_id,
                       parse_run_id=run_id, units=result.units, tables=result.tables, build_manifest=build,
                       quality_report=quality_report, provenance=provenance, max_units=s.partition_max_units,
                       target_bytes=s.partition_target_bytes, zstd_level=s.zstd_level)


_CODE_SHA: str | None = None


def code_sha256() -> str:
    """SHA-256 over the engine's own source files (path and bytes, sorted): the exact code a run used, whether or
    not it was committed."""
    global _CODE_SHA
    if _CODE_SHA is None:
        root = Path(ctsdps.__file__).resolve().parent
        h = hashlib.sha256()
        for f in sorted(root.rglob("*.py")):
            h.update(f.relative_to(root).as_posix().encode() + b"\0" + f.read_bytes() + b"\0")
        _CODE_SHA = h.hexdigest()
    return _CODE_SHA


def _version(name: str) -> str:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return "not installed"
