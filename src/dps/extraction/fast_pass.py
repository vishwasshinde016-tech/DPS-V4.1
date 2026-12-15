"""Fast pass (D21): per-page text, page kind and a simple text-quality check, with pypdfium2."""

from __future__ import annotations

import os
import re
import unicodedata
import zipfile
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from pathlib import Path

import pypdfium2 as pdfium
from lxml import etree as _lxml_etree

_SAFE_XML_PARSER = _lxml_etree.XMLParser(
    resolve_entities=False,
    no_network=True,
    dtd_validation=False,
    load_dtd=False,
    huge_tree=False,
)


def _parse_xml_safe(data: bytes):
    """Parse XML bytes safely with external entity/DTD resolution and network access disabled (S-07)."""
    return _lxml_etree.fromstring(data, parser=_SAFE_XML_PARSER)


_VOWEL = re.compile(r"[aeiouyAEIOUY]")
_ROMAN = re.compile(r"^[ivxlcdm]{2,7}$")
_CID = re.compile(r"\(?\bcid:\d+\)?", re.IGNORECASE)
_BAD_CHAR = re.compile(r"[\ufffd\ue000-\uf8ff\x00-\x08\x0b\x0e-\x1f]")
_CJK_CHAR = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
_VOWELLESS_OK = frozenset(
    {
        "plc",
        "ltd",
        "pvt",
        "llp",
        "bhd",
        "sdn",
        "gmbh",
        "kgaa",
        "srl",
        "www",
        "bps",
        "kwh",
        "mwh",
        "gwh",
        "hrs",
        "qty",
        "sqft",
        "sqm",
        "pct",
        "mfg",
        "blvd",
        "mrs",
        "nth",
        "thm",
        "sync",
        "lynx",
    }
)


def _valid_word(w: str) -> bool:
    """True for legitimate Latin/accented/acronym/Roman words and non-Latin Unicode scripts."""
    if any(ord(ch) >= 0x0250 and unicodedata.category(ch).startswith("L") for ch in w):
        return True
    folded = unicodedata.normalize("NFKD", w)
    ascii_part = "".join(ch for ch in folded if "a" <= ch.lower() <= "z")
    if not ascii_part:
        return True
    if _VOWEL.search(ascii_part):
        return True
    # Uppercase acronyms (HSBC, MPL, RCV, DSCR, LLP, BNP, DBS) and corporate/unit abbreviations (plc, www)
    if w.isupper() and 2 <= len(ascii_part) <= 8:
        return True
    lw = ascii_part.lower()
    return lw in _VOWELLESS_OK or bool(_ROMAN.fullmatch(lw))


@dataclass
class Page:
    number: int  # 1-based
    text: str
    chars: int
    has_image: bool
    kind: str  # DIGITAL | SCANNED | BLANK
    quality: str  # TEXT_OK | TEXT_SUSPECT | NO_TEXT
    quality_score: float = 0.0
    notes: list[str] = field(default_factory=list)


def _extract_words(text: str) -> list[str]:
    """Extract alphabetic tokens preserving combining marks (Indic matras, Arabic vowel marks, accents)."""
    words: list[str] = []
    cur: list[str] = []
    for ch in text:
        cat = unicodedata.category(ch)
        if cat[0] in ("L", "M"):
            cur.append(ch)
        elif cur:
            tok = "".join(cur)
            if len(tok) >= 3 or _CJK_CHAR.search(tok):
                words.append(tok)
            cur = []
    if cur:
        tok = "".join(cur)
        if len(tok) >= 3 or _CJK_CHAR.search(tok):
            words.append(tok)
    return words


def _quality(text: str) -> tuple[str, float]:
    """Text-quality classifier handling Latin/diacritics, financial acronyms, and non-Latin Unicode scripts."""
    if not text or not text.strip():
        return "NO_TEXT", 0.0
    cid_hits = len(_CID.findall(text))
    bad_chars = len(_BAD_CHAR.findall(text))
    corrupt = cid_hits + bad_chars
    words = _extract_words(text)
    if not words:
        return ("TEXT_SUSPECT", 0.0) if corrupt > 0 else ("NO_TEXT", 0.0)
    good = sum(1 for w in words if _valid_word(w))
    denom = len(words) + corrupt
    score = good / denom
    if corrupt > max(1, int(0.02 * len(words))):
        return "TEXT_SUSPECT", round(min(score, 0.91), 4)
    return ("TEXT_OK" if score >= 0.92 else "TEXT_SUSPECT"), round(score, 4)


BLANK_SCAN_INK = 0.001  # share of dark pixels at scale 0.15 below which an image-only page is a blank sheet
NATIVE = (".docx", ".xlsx", ".csv")  # Stage 3: read through the pinned parser's own units (one page per unit)


# batch 9: one job read the same PDF in full several times (run_document, the text lane, the scan lane, the onboarding
# certificate check, the amendment's own read). A full read is kept for the few documents in use, keyed by the
# file's identity (resolved path, size, modification time), and every caller gets its own copies of the pages.
_READS: OrderedDict[tuple, list[Page]] = OrderedDict()
_READS_MAX = 3


def _identity(path: str) -> tuple:
    p = Path(path).resolve()
    st = p.stat()
    return (str(p), st.st_size, st.st_mtime_ns)


def read(path: str, last: int | None = None) -> list[Page]:
    """Every page, or only pages 1..last (a bounded first look: the amendment preflight)."""
    if str(path).lower().endswith(NATIVE):
        return units(path)[0][:last]
    from dps.parsing.pdf_lock import PDFIUM_LOCK

    key = _identity(path)
    with PDFIUM_LOCK:  # held while reading, so a second lane waits for the first read instead of repeating it
        full = _READS.get(key)
        if full is None and last is None:
            full = _READS[key] = _read(path)
            while len(_READS) > _READS_MAX:
                _READS.popitem(last=False)
        if full is None:
            return _read(path, last)
        _READS.move_to_end(key)
        return [replace(p, notes=list(p.notes)) for p in full[:last]]


def page_count(path: str) -> int:
    """Pages of a PDF, or units (DOCX sections, XLSX sheets, CSV record batches) of a native document."""
    if str(path).lower().endswith(NATIVE):
        return len(units(path)[0])
    from dps.parsing.pdf_lock import PDFIUM_LOCK

    with PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(path)
        try:
            return len(pdf)
        finally:
            pdf.close()


# both capped at _READS_MAX, like _READS: a long-running worker never keeps every native document it ever read
_UNITS: OrderedDict[str, tuple[list[Page], list[list[tuple[int, int, str, dict]]]]] = OrderedDict()
_CELLS: OrderedDict[str, dict[str, tuple]] = OrderedDict()  # file sha -> "SHEET-00002!D6" -> (formula, status, format)


def locate(path: str, page: int, text: str) -> str | None:
    """Exact place of `text` in a native document: the DOCX block (part and block index), the XLSX cell address, or the
    CSV record line, as "kind:id". None when it cannot be placed (the fact keeps its unit as its source)."""
    pages, spans = units(path)
    if not 1 <= page <= len(pages):
        return None
    body = pages[page - 1].text
    words = text.split()[:8]  # the sentence splitter joins lines and cells with single spaces
    m = re.search(r"\s+".join(map(re.escape, words)), body) if words else None
    if m is None:
        return None
    at = m.start()
    for start, end, block_id, loc in spans[page - 1]:
        if start <= at < end:
            return f"{loc.get('kind') or 'block'}:{block_id}:{loc.get('part') or ''}#{loc.get('block_index') or ''}"
    line_start = body.rfind("\n", 0, at) + 1
    line = body[line_start : body.find("\n", at) if "\n" in body[at:] else len(body)]
    cell = re.match(r"([A-Z]{1,3}\d{1,7})\t", line)
    unit = pages[page - 1].notes[0].removeprefix("UNIT:") if pages[page - 1].notes else f"unit{page}"
    if cell:
        return f"xlsx_cell:{unit}!{cell.group(1)}"
    return f"record_line:{unit}:{body.count(chr(10), 0, at) + 1}"


def _sniff_delimiter(text: str) -> str:
    """Detect the dominant field delimiter among comma, semicolon, tab, and pipe across sample lines."""
    sample_lines = [ln for ln in text.splitlines()[:10] if ln.strip()]
    if not sample_lines:
        return ","
    counts: dict[str, list[int]] = {d: [] for d in (",", ";", "\t", "|")}
    for ln in sample_lines:
        in_q = False
        per = {d: 0 for d in counts}
        for ch in ln:
            if ch == '"':
                in_q = not in_q
            elif not in_q and ch in per:
                per[ch] += 1
        for d, n in per.items():
            counts[d].append(n)
    best, best_score = ",", 0
    for d in (";", "\t", "|", ","):
        vals = counts[d]
        min_c = min(vals)
        total = sum(vals)
        if min_c >= 1 and total > best_score:
            best, best_score = d, total
    return best


def csv_cells(text: str, delimiter: str | None = None) -> str:
    """CSV text with each field-separating delimiter turned into a tab (one char for one, keeping offsets intact).

    Handles comma, semicolon, tab, and pipe delimited records while preserving delimiters inside quoted fields.
    """
    delim = delimiter or _sniff_delimiter(text)
    if delim == "\t":
        return text
    out, quoted = [], False
    for ch in text:
        if ch == '"':
            quoted = not quoted
        elif ch == "\n":
            quoted = False
        out.append("\t" if ch == delim and not quoted else ch)
    return "".join(out)


def display_scale(fmt) -> int:
    """Powers of 1,000 an Excel number format divides by on display: a comma right after a digit placeholder and not
    before another one ("#,##0," -> 1, "#,##0,_);(#,##0,)" -> 1, "0,," -> 2, "#,##0" -> 0); positive section only,
    with quoted text and escaped characters removed."""
    sec = str(fmt or "").split(";")[0]
    sec = re.sub(r'"[^"]*"|\\.|_.|\*.', "", sec)
    m = re.search(r"[0#](,+)(?![0#,])", sec)
    return len(m.group(1)) if m else 0


def cell(path: str, ref: str) -> tuple | None:
    """(formula, cached-value status, number format) of an XLSX cell "SHEET-00002!D6", as the parser read it."""
    from dps.pipeline.preflight import sha256_file

    units(path)
    return _CELLS.get(sha256_file(path), {}).get(ref)


def native_cache_root() -> Path:
    """Where native-format parses are cached: <DPS_WORK_DIR>/cache/udr when set (production), else ~/.dps/cache/udr
    (local development). Read at call time."""
    work = os.environ.get("DPS_WORK_DIR")
    return Path(work) / "cache" / "udr" if work else Path.home() / ".dps" / "cache" / "udr"


def _xml_has_tag(elem, local: str) -> bool:
    tag = elem.tag if isinstance(elem.tag, str) else ""
    return tag.endswith(f"}}{local}") or tag == local


_ZIP_MAX_BYTES = 200 * 1024 * 1024
_ZIP_MAX_PARTS = 2500


def check_zip_bounds(
    zf: zipfile.ZipFile, max_bytes: int = _ZIP_MAX_BYTES, max_parts: int = _ZIP_MAX_PARTS
) -> list[zipfile.ZipInfo]:
    """Guard against ZIP bombs in OOXML archives before inflating any XML part."""
    infos = zf.infolist()
    if len(infos) > max_parts:
        raise zipfile.BadZipFile(f"too many archive entries ({len(infos)} > {max_parts})")
    total = sum(max(0, info.file_size) for info in infos)
    if total > max_bytes:
        raise zipfile.BadZipFile(f"uncompressed archive exceeds cap ({total} > {max_bytes})")
    return infos


def _docx_ooxml_audit(path: str) -> tuple[bool, bool, list[str]]:
    """Inspect OOXML document parts (<10ms) for tracked revisions (<w:delText>/<w:ins>) and nested tables."""
    has_tracked = False
    has_nested = False
    revisions: list[str] = []
    try:
        with zipfile.ZipFile(path) as zf:
            check_zip_bounds(zf)
            for name in zf.namelist():
                if not name.startswith("word/") or not name.endswith(".xml"):
                    continue
                if "header" not in name and "footer" not in name and name != "word/document.xml":
                    continue
                root = _parse_xml_safe(zf.read(name))
                for tc in root.iter():
                    if _xml_has_tag(tc, "tc") and any(_xml_has_tag(sub, "tbl") for sub in tc.iter()):
                        has_nested = True
                        break
                if any(_xml_has_tag(el, "ins") or _xml_has_tag(el, "del") for el in root.iter()):
                    has_tracked = True
                for p in root.iter():
                    if not _xml_has_tag(p, "p"):
                        continue
                    dels = [
                        "".join(t.text or "" for t in d.iter() if _xml_has_tag(t, "delText"))
                        for d in p.iter()
                        if _xml_has_tag(d, "del")
                    ]
                    inss = [
                        "".join(t.text or "" for t in i.iter() if _xml_has_tag(t, "t"))
                        for i in p.iter()
                        if _xml_has_tag(i, "ins")
                    ]
                    del_s = " ".join(x.strip() for x in dels if x.strip())
                    ins_s = " ".join(x.strip() for x in inss if x.strip())
                    if del_s or ins_s:
                        has_tracked = True
                        if del_s and ins_s:
                            revisions.append(f"[DEL: {del_s[:160]} -> INS: {ins_s[:160]}]")
                        elif del_s:
                            revisions.append(f"[DEL: {del_s[:160]}]")
                        elif ins_s:
                            revisions.append(f"[INS: {ins_s[:160]}]")
                        if len(revisions) >= 80:
                            break
    except (zipfile.BadZipFile, _lxml_etree.XMLSyntaxError, OSError):
        pass
    return has_tracked, has_nested, revisions


def _xlsx_hidden_audit(path: str) -> tuple[list[str], int]:
    """Inspect XLSX workbook XML (<5ms) for hidden/veryHidden sheets and hidden rows."""
    hidden_sheets: list[str] = []
    hidden_rows = 0
    try:
        with zipfile.ZipFile(path) as zf:
            check_zip_bounds(zf)
            if "xl/workbook.xml" in zf.namelist():
                root = _parse_xml_safe(zf.read("xl/workbook.xml"))
                for elem in root.iter():
                    if _xml_has_tag(elem, "sheet"):
                        state = (elem.attrib.get("state") or "visible").lower()
                        if state in ("hidden", "veryhidden"):
                            hidden_sheets.append(f"{elem.attrib.get('name', '?')}({state})")
            for name in zf.namelist():
                if name.startswith("xl/worksheets/sheet") and name.endswith(".xml"):
                    ws_root = _parse_xml_safe(zf.read(name))
                    for elem in ws_root.iter():
                        if _xml_has_tag(elem, "row") and elem.attrib.get("hidden") in (
                            "1",
                            "true",
                            "True",
                        ):
                            hidden_rows += 1
    except (zipfile.BadZipFile, _lxml_etree.XMLSyntaxError, OSError):
        pass
    return hidden_sheets, hidden_rows


def _native_warnings(folder: Path, path: str, pages: list[Page]) -> None:
    """Propagate parser manifest warnings and OOXML/XLSX structural hazards into Page notes."""
    import json

    if not pages:
        return
    man_path = folder / "manifest.json"
    notes0 = pages[0].notes
    if man_path.is_file():
        try:
            man = json.loads(man_path.read_text(encoding="utf-8"))
            for w in man.get("warnings") or []:
                code = w.get("code") if isinstance(w, dict) else str(w)
                if code:
                    tag = f"MANIFEST_WARN:{code}"
                    if tag not in notes0:
                        notes0.append(tag)
        except Exception as exc:  # noqa: BLE001
            notes0.append(f"MANIFEST_WARN_READ_ERR:{type(exc).__name__}")
    ext = Path(path).suffix.lower()
    if ext in (".docx", ".docm"):
        has_tracked, has_nested, revisions = _docx_ooxml_audit(path)
        if has_tracked and "TRACKED_CHANGES" not in notes0:
            notes0.append("TRACKED_CHANGES")
        if has_nested and "NESTED_TABLES_DETECTED" not in notes0:
            notes0.append("NESTED_TABLES_DETECTED")
        if revisions:
            rev_text = "\n[TRACKED_REVISIONS]\n" + "\n".join(revisions)
            last = pages[-1]
            pages[-1] = replace(
                last,
                text=(last.text + rev_text).strip(),
                chars=len((last.text + rev_text).strip()),
            )
    elif ext in (".xlsx", ".xlsm"):
        hidden_sheets, hidden_rows = _xlsx_hidden_audit(path)
        for hs in hidden_sheets:
            notes0.append(f"HIDDEN_SHEET:{hs}")
        if hidden_rows:
            notes0.append(f"HIDDEN_ROWS:{hidden_rows}")


def units(path: str) -> tuple[list[Page], list[list[tuple[int, int, str, dict]]]]:
    """A DOCX, XLSX or CSV read by the pinned parser (the same reading reconciliation checks against): one Page per
    unit in the parser's order, and per page the (start, end, block_id, locator) of each block in its text, so a fact
    can be linked to its paragraph, cell or record. Cached per file hash; the parse goes to native_cache_root()/<sha>/
    (a derived copy: the original is never changed)."""
    import json

    from dps.pipeline.preflight import sha256_file
    from dps.rules import reconcile

    sha = sha256_file(path)  # streamed: read_bytes() held the whole upload in memory
    if sha in _UNITS and sha in _CELLS:
        _UNITS.move_to_end(sha)
        _CELLS.move_to_end(sha)
        return _UNITS[sha]
    # the pinned parser's identity in the folder: after a parser upgrade the older parse is never reused
    out_root = native_cache_root() / f"{sha[:16]}-{reconcile.EXPECTED_PARSER['code_sha256'][:12]}"
    runs = sorted(out_root.glob("dps/*/parse-runs/*/manifest.json"))
    folder = runs[-1].parent if runs else None
    if folder is None or json.loads(runs[-1].read_text(encoding="utf-8"))["source"]["sha256"] != sha:
        folder, err = reconcile.run_parser(str(path), f"FP-{sha[:33]}", out_root, timeout_s=600)
        if folder is None:
            raise RuntimeError(f"NATIVE_READ_FAILED:{err}")
    pages, blocks = [], []
    cells: dict[str, tuple] = {}
    for n, u in enumerate(reconcile.parse_units(folder), 1):
        for c in getattr(u, "cells", None) or []:
            cells[f"{u.unit_id}!{c.address}"] = (c.formula, c.cached_value_status, c.number_format)
        parts, spans, at = [], [], 0
        for b in u.blocks:
            t = b.text or ""
            label = (b.label or "").strip()
            if label and re.search(r"[0-9A-Za-z]", label):  # Word's own numbering ("1.1", "(a)"), as a PDF prints it
                t = f"{label} {t.lstrip()}"
            spans.append((at, at + len(t), b.block_id, dict(b.locator.__dict__) if b.locator else {}))
            parts.append(t)
            at += len(t) + 1
        text = "\n".join(parts) if parts else (u.text or "")
        if u.unit_type == "record_batch":  # CSV: a field delimiter glued to a number hid it from every number reader
            text = csv_cells(text)
        quality, score = _quality(text)
        kind = "DIGITAL" if text.strip() else "BLANK"
        # cells whose display format divides the stored value ("#,##0," shows thousands): the stored value is in units
        scaled = [c.address for c in getattr(u, "cells", None) or [] if display_scale(c.number_format)]
        notes = [f"UNIT:{u.unit_id}"] + ([f"SCALED_CELLS:{','.join(scaled)}"] if scaled else [])
        pages.append(Page(n, text, len(text.strip()), False, kind, quality, score, notes))
        blocks.append(spans)
    _native_warnings(folder, path, pages)
    _UNITS[sha] = out = (pages, blocks)
    _CELLS[sha] = cells
    for cache in (_UNITS, _CELLS):
        while len(cache) > _READS_MAX:
            cache.popitem(last=False)
    return out


def _read(path: str, last: int | None = None) -> list[Page]:
    pdf = pdfium.PdfDocument(path)
    pages: list[Page] = []
    try:
        for i in range(min(len(pdf), last or len(pdf))):
            page = pdf[i]
            textpage = page.get_textpage()
            text = textpage.get_text_range()
            textpage.close()
            has_image = any(obj.type == pdfium.raw.FPDF_PAGEOBJ_IMAGE for obj in page.get_objects())
            chars = len(text.strip())
            quality, score = _quality(text)
            notes = []
            if chars == 0:
                # Never assume blank (round 22): render small and measure ink. A page with images or more
                # than 1% ink has content the text layer does not hold -> SCANNED (needs OCR or vision).
                img = page.render(scale=0.15).to_pil().convert("L")
                hist = img.histogram()
                ink = sum(hist[:200]) / max(sum(hist), 1)
                notes.append(f"ink={ink:.4f}")
                kind = "SCANNED" if (has_image or ink > 0.01) else "BLANK"
                if has_image and ink < BLANK_SCAN_INK:
                    # Stage 3: a scanned blank sheet is an image with speckles only (CDB 2019 trust deed p2: ink
                    # 0.00000); the faintest real content page found without text had 0.00332 (a stamp page)
                    kind = "BLANK"
                    notes.append("BLANK_SCAN")
                if kind == "BLANK":
                    notes.append("BLANK_CONFIRMED")
            else:
                kind = "DIGITAL"
                if has_image and chars < 160:
                    img = page.render(scale=0.15).to_pil().convert("L")
                    hist = img.histogram()
                    ink = sum(hist[:200]) / max(sum(hist), 1)
                    if ink > 0.015:
                        quality = "TEXT_SUSPECT"
                        notes.append(f"IMAGE_SPARSE_TEXT:ink={ink:.4f}")
            pages.append(Page(i + 1, text, chars, has_image, kind, quality, score, notes))
            page.close()
    finally:
        pdf.close()
    return pages
