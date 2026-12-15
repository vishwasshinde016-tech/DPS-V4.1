"""Stage 1 preflight (V3 spec 7.3): streaming SHA-256, the input resource guard, one cheap pypdfium2 pass that
classes each page, and the bijective page-subset protocol.

- sha256_file reads 64 KiB at a time: a 150 MB upload hashed with read_bytes() held the whole file in RAM (fast_pass,
  bridge._prepare).
- check_input refuses a file outside DPS_ALLOWED_INPUT_ROOTS, an empty file, a file over DPS_MAX_FILE_BYTES or a PDF
  over DPS_MAX_PAGES, with a one-line user message that names no path.
- inspect classes each PDF page DIGITAL, SCANNED_IMAGE or MIXED from its character count and image area, so later
  stages can send only image pages to OCR.
- build_subset / verify_subset: a subset PDF records which original page each of its pages is
  (subset_page -> orig_page) and a digest of each original page; a parse of the subset is accepted only when every
  page maps back and every digest matches, else the caller parses the whole document (DPS_SUBSET_SCAN_ENABLED).
"""

from __future__ import annotations

import codecs
import hashlib
import os
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from dps.parsing.pdf_lock import PDFIUM_LOCK

CHUNK = 64 * 1024
MAX_FILE_BYTES = 150 * 1024 * 1024
MAX_PAGES = 1500
KINDS = {".pdf": "pdf", ".docx": "docx", ".xlsx": "xlsx", ".csv": "csv"}

# spec 7.2: a page with almost no text layer under a raster that covers much of the page needs OCR
SCAN_MAX_CHARS = 40
SCAN_MIN_IMAGE_SHARE = 0.35
DIGITAL, SCANNED_IMAGE, MIXED = "DIGITAL", "SCANNED_IMAGE", "MIXED"
RASTER_SCALE = 0.25  # digest of a page without text: its low-resolution render (deterministic for one PDFium build)


class PreflightError(RuntimeError):
    """A file DPS refuses before reading it. `user_message` is one line and names no path (it is shown to the user)."""

    def __init__(self, code: str, user_message: str):
        super().__init__(f"{code}: {user_message}")
        self.code = code
        self.user_message = user_message


def sha256_file(path: str | Path) -> str:
    """SHA-256 of a file, streamed in 64 KiB chunks (constant memory whatever the file size)."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _env_int(name: str, default: int) -> int:
    v = os.environ.get(name, "").strip()
    return int(v) if v else default


def _allowed_roots() -> list[Path]:
    raw = os.environ.get("DPS_ALLOWED_INPUT_ROOTS", "")
    return [Path(r).resolve() for r in raw.split(os.pathsep) if r.strip()]


def _open_pdf(path: Path) -> pdfium.PdfDocument:
    """Caller holds PDFIUM_LOCK. A password-protected or broken PDF is the user's to fix (same messages as
    bridge._check_pdf_opens)."""
    try:
        return pdfium.PdfDocument(str(path))
    except pdfium.PdfiumError as e:
        if "password" in str(e).lower():
            raise PreflightError(
                "PDF_PASSWORD", "The file is password-protected; please upload an unlocked copy"
            ) from None
        raise PreflightError(
            "PDF_UNREADABLE", "The file could not be opened (it may be damaged); please upload a readable copy"
        ) from None


_OLE_MAGIC = bytes.fromhex("D0CF11E0A1B11AE1")  # a password-protected .docx / .xlsx is stored in an OLE container


def _check_content(p: Path, head: bytes) -> None:
    """Reject disguised files whose content does not match their extension (A-09), and say plainly when a Word or
    Excel file is password-protected (CTS refuses it at upload too; this is the safety net)."""
    ext = p.suffix.lower()
    if ext in (".docx", ".xlsx") and head.startswith(_OLE_MAGIC):
        app = "Word" if ext == ".docx" else "Excel"
        raise PreflightError(
            "OFFICE_PASSWORD",
            f"The {app} file is password-protected (or in the old .doc / .xls format); please upload an unlocked "
            f"{ext} copy",
        )
    if ext == ".pdf":
        if b"%PDF-" not in head[:1024]:
            raise PreflightError(
                "INVALID_FILE_CONTENT", "the file's content does not match its type (expected a PDF document)"
            )
    elif ext == ".docx":
        if not head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
            raise PreflightError(
                "INVALID_FILE_CONTENT", "the file's content does not match its type (expected a Word .docx file)"
            )
        try:
            with zipfile.ZipFile(p) as zf:
                if "word/document.xml" not in zf.namelist():
                    raise PreflightError(
                        "INVALID_FILE_CONTENT",
                        "the file's content does not match its type (missing Word document body)",
                    )
        except zipfile.BadZipFile:
            raise PreflightError(
                "INVALID_FILE_CONTENT", "the file's content does not match its type (corrupt or non-DOCX archive)"
            ) from None
    elif ext == ".xlsx":
        if not head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
            raise PreflightError(
                "INVALID_FILE_CONTENT", "the file's content does not match its type (expected an Excel .xlsx file)"
            )
        try:
            with zipfile.ZipFile(p) as zf:
                if "xl/workbook.xml" not in zf.namelist():
                    raise PreflightError(
                        "INVALID_FILE_CONTENT",
                        "the file's content does not match its type (missing Excel workbook body)",
                    )
        except zipfile.BadZipFile:
            raise PreflightError(
                "INVALID_FILE_CONTENT", "the file's content does not match its type (corrupt or non-XLSX archive)"
            ) from None
    elif ext == ".csv":
        if (
            b"\x00" in head
            or head.lstrip().startswith(b"%PDF-")
            or head.startswith((b"PK\x03\x04", b"\x89PNG\r\n", b"\xff\xd8\xff", b"GIF8"))
        ):
            raise PreflightError(
                "INVALID_FILE_CONTENT", "the file's content does not match its type (expected text CSV content)"
            )
        try:
            # the 4 KB head may end inside a multibyte character: an incremental decoder does not fail on that
            codecs.getincrementaldecoder("utf-8")().decode(head, final=False)
        except UnicodeDecodeError:
            try:
                codecs.getincrementaldecoder("cp1252")().decode(head, final=False)
            except UnicodeDecodeError:
                raise PreflightError(
                    "INVALID_FILE_CONTENT", "the file's content does not match its type (unreadable CSV text)"
                ) from None


def check_input(path: str | Path) -> None:
    """Resource guard, read at call time from the environment. Unset DPS_ALLOWED_INPUT_ROOTS means no root check
    (today's behaviour). Validates magic bytes / container signatures before opening PDFs."""
    p = Path(path).resolve()
    roots = _allowed_roots()
    # resolve() first: a symlink or "..\" inside an allowed root that points outside it is refused
    if roots and not any(p.is_relative_to(r) for r in roots):
        raise PreflightError(
            "INPUT_OUTSIDE_ROOTS", "the document is not in an allowed input folder; please upload it again"
        )
    size = p.stat().st_size
    if size == 0:
        raise PreflightError("FILE_EMPTY", "the file is empty; please upload the document again")
    limit = _env_int("DPS_MAX_FILE_BYTES", MAX_FILE_BYTES)
    if size > limit:
        raise PreflightError(
            "FILE_TOO_LARGE",
            f"the file is larger than the {limit // (1024 * 1024)} MB limit; please upload a smaller file",
        )
    with p.open("rb") as fh:
        head = fh.read(4096)
    _check_content(p, head)
    if p.suffix.lower() == ".pdf":
        max_pages = _env_int("DPS_MAX_PAGES", MAX_PAGES)
        with PDFIUM_LOCK:
            pdf = _open_pdf(p)
            try:
                n = len(pdf)
            finally:
                pdf.close()
        if n > max_pages:
            raise PreflightError("TOO_MANY_PAGES", f"the document has more than {max_pages} pages; please split it")


@dataclass
class Preflight:
    kind: str  # pdf | docx | xlsx | csv
    page_count: int | None  # PDF pages; None for DOCX/XLSX/CSV (known only after the parse)
    page_class: dict[int, str] = field(default_factory=dict)  # 1-based page -> DIGITAL | SCANNED_IMAGE | MIXED
    certificate: bool = False  # page 1 carries a compliance-certificate title (certificate.looks_like_certificate)


def _image_share(page: pdfium.PdfPage) -> float:
    """Share of the page covered by raster images (top-level image objects, and form objects holding one). Raw
    calls: wrapping every text object in Python (get_objects) took 4.7 s on the 151-page AED agreement."""
    w, h = page.get_size()
    if w <= 0 or h <= 0:
        return 0.0
    area = 0.0
    for j in range(pdfium_c.FPDFPage_CountObjects(page.raw)):
        obj = pdfium_c.FPDFPage_GetObject(page.raw, j)
        t = pdfium_c.FPDFPageObj_GetType(obj)
        if t == pdfium_c.FPDF_PAGEOBJ_FORM and not _form_has_image(obj):
            continue
        if t not in (pdfium_c.FPDF_PAGEOBJ_IMAGE, pdfium_c.FPDF_PAGEOBJ_FORM):
            continue
        box = [pdfium_c.FS_FLOAT() for _ in range(4)]
        if not pdfium_c.FPDFPageObj_GetBounds(obj, *box):
            continue
        left, bottom, right, top = (b.value for b in box)
        area += max(0.0, min(right, w) - max(left, 0.0)) * max(0.0, min(top, h) - max(bottom, 0.0))
    return min(area / (w * h), 1.0)  # overlapping images can sum past the page


def _form_has_image(form, depth: int = 0) -> bool:
    for j in range(pdfium_c.FPDFFormObj_CountObjects(form)):
        obj = pdfium_c.FPDFFormObj_GetObject(form, j)
        t = pdfium_c.FPDFPageObj_GetType(obj)
        if t == pdfium_c.FPDF_PAGEOBJ_IMAGE or (
            t == pdfium_c.FPDF_PAGEOBJ_FORM and depth < 4 and _form_has_image(obj, depth + 1)
        ):
            return True
    return False


def classify_page(chars: int, image_share: float) -> str:
    if image_share > SCAN_MIN_IMAGE_SHARE:
        return SCANNED_IMAGE if chars < SCAN_MAX_CHARS else MIXED
    return DIGITAL


def inspect(path: str | Path) -> Preflight:
    """Kind, page count, per-page class and the certificate flag, in one pypdfium2 pass (no render, no parse)."""
    p = Path(path)
    kind = KINDS.get(p.suffix.lower())
    if kind is None:
        raise PreflightError(
            "UNSUPPORTED_TYPE", "this file type is not supported; please upload PDF, Word, Excel or CSV"
        )
    if kind != "pdf":
        return Preflight(kind, None)
    classes: dict[int, str] = {}
    first_text = ""
    with PDFIUM_LOCK:
        pdf = _open_pdf(p)
        try:
            n = len(pdf)
            for i in range(n):
                page = pdf[i]
                try:
                    tp = page.get_textpage()
                    try:
                        text = tp.get_text_range()
                    finally:
                        tp.close()
                    if i == 0:
                        first_text = text
                    classes[i + 1] = classify_page(len(text.strip()), _image_share(page))
                finally:
                    page.close()
        finally:
            pdf.close()
    return Preflight(kind, n, classes, _certificate_title(first_text))


def _certificate_title(first_page_text: str) -> bool:
    """The certificate title rule on page 1 only. certificate.looks_like_certificate also refuses documents over 30
    pages (its routing use); a packet is flagged by its first page here, whatever its length."""
    from types import SimpleNamespace

    from dps.extraction import certificate

    return certificate.looks_like_certificate([SimpleNamespace(text=first_page_text)]) is not None


# ---------- bijective page subset (DPS_SUBSET_SCAN_ENABLED) ----------


def subset_enabled() -> bool:
    return os.environ.get("DPS_SUBSET_SCAN_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Subset:
    path: Path
    page_map: dict[int, int]  # subset page (1-based) -> original page (1-based)
    page_digest: dict[int, str]  # original page -> sha256 of its text (or of its render when it has no text)


def _digest(pdf: pdfium.PdfDocument, index: int, text: str) -> str:
    """Caller holds PDFIUM_LOCK. The page's text (whitespace folded) or, for a page without text, its render: two
    blank-text scanned pages would otherwise share one digest and could be swapped unnoticed."""
    t = " ".join(text.split())
    if t:
        return hashlib.sha256(b"text\0" + t.encode("utf-8")).hexdigest()
    page = pdf[index]
    try:
        bitmap = page.render(scale=RASTER_SCALE, grayscale=True)
        try:
            return hashlib.sha256(b"raster\0" + bytes(bitmap.buffer)).hexdigest()
        finally:
            bitmap.close()
    finally:
        page.close()


def page_texts(path: str | Path, pages: list[int] | None = None) -> dict[int, str]:
    """1-based page -> pypdfium2 text of that page (all pages when `pages` is None)."""
    with PDFIUM_LOCK:
        pdf = _open_pdf(Path(path))
        try:
            want = pages if pages is not None else range(1, len(pdf) + 1)
            out = {}
            for n in want:
                page = pdf[n - 1]
                tp = page.get_textpage()
                try:
                    out[n] = tp.get_text_range()
                finally:
                    tp.close()
                    page.close()
            return out
        finally:
            pdf.close()


def _digests(path: Path, texts: dict[int, str], index_of: dict[int, int]) -> dict[int, str]:
    """page -> digest, where index_of maps each page number of `texts` to its 0-based index in `path`."""
    with PDFIUM_LOCK:
        pdf = _open_pdf(path)
        try:
            return {n: _digest(pdf, index_of[n], t) for n, t in texts.items()}
        finally:
            pdf.close()


def build_subset(src: str | Path, pages: list[int], dest: str | Path) -> Subset:
    """A PDF of only `pages` (original 1-based numbers, in the order given) with its page map and the original
    pages' digests. Pages are copied whole by reconcile.subset_pdf, so a box on subset page k is the same box on
    original page page_map[k]."""
    from dps.rules import reconcile

    src = Path(src)
    with PDFIUM_LOCK:
        pdf = _open_pdf(src)
        total = len(pdf)
        pdf.close()
    if not pages or len(set(pages)) != len(pages) or any(not 1 <= n <= total for n in pages):
        raise ValueError(f"subset pages must be distinct and within 1..{total}")
    orig_texts = page_texts(src, list(pages))
    digest = _digests(src, orig_texts, {n: n - 1 for n in pages})
    out = reconcile.subset_pdf(str(src), list(pages), Path(dest))
    return Subset(out, {k: n for k, n in enumerate(pages, 1)}, digest)


def verify_subset(subset: Subset, parsed_pages: dict[int, str]) -> bool:
    """True only when the subset's pages map back one to one onto the original pages and each page's digest
    matches. `parsed_pages` is subset page -> its text as read from the subset by pypdfium2 (page_texts(subset.path)):
    the digests were taken with the same reader, so any other reader's text would never match. False means: do not
    use the subset parse, parse the whole document."""
    pm = subset.page_map
    if set(parsed_pages) != set(pm) or set(pm) != set(range(1, len(pm) + 1)):
        return False  # a page missing, extra or out of range
    if len(set(pm.values())) != len(pm) or set(pm.values()) != set(subset.page_digest):
        return False  # not a bijection onto the digested original pages
    try:
        got = _digests(Path(subset.path), parsed_pages, {k: k - 1 for k in parsed_pages})
    except (PreflightError, IndexError, ValueError, pdfium.PdfiumError):
        return False
    return all(got[k] == subset.page_digest[pm[k]] for k in pm)
