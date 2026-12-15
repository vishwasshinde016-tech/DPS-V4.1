"""DOCX route: direct OOXML reading (lxml), no PDF conversion and no invented page numbers.

Every story part is read: the body, headers, footers, footnotes, endnotes and comments. The body is walked in
source order, including content controls (w:sdt), inserted runs (w:ins, i.e. text as Word shows it with changes
accepted), hyperlinks, simple fields, tabs and breaks. Text boxes (w:txbxContent) become their own blocks after
the paragraph that anchors them. Deleted text (w:delText) is not content; it is counted and reported.
List and clause numbers come from Flow W (docx_numbering.py), exactly as Word renders them.
Comments are kept as their own blocks (block_type "comment"): they are never body text.
Embedded pictures large enough to hold text (> 20 KB) are read by flow D.
Content units are batches of up to BLOCKS_PER_UNIT blocks ("section" units).

Measured on the test DOCX set (benchmarks/bench_docx.py): python-docx missed footnotes, footer text boxes and
text inside text boxes; this reader returns every w:t of every story part.
"""

from __future__ import annotations

import posixpath
import tempfile
import time
import zipfile
from pathlib import Path

from lxml import etree

from ctsdps.parsing.common import ParseResult
from ctsdps.parsing.docx_numbering import W, resolve_labels
from ctsdps.parsing.pdf import flowd
from ctsdps.parsing.pdf.ocr_pool import OcrPool, OcrUnavailable
from ctsdps.udr.schemas import Block, ContentUnit, Locator, NoteRef, Table

BLOCKS_PER_UNIT = 200
MEDIA_MIN_BYTES = 20_000
IMAGE_OCR_BUDGET_S = 600  # all picture OCR waits of one document together; a picture past it holds its worker
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
# a parser that never resolves entities or fetches anything (XML hardening)
_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True, remove_comments=True)
_SKIP = {W + "delText", W + "instrText", W + "delInstrText", W + "txbxContent"}  # txbx read separately


def _xml(z: zipfile.ZipFile, name: str):
    return etree.fromstring(z.read(name), _PARSER)


NOTE_MARKS = {W + "footnoteReference": "footnote", W + "endnoteReference": "endnote"}


def _text(el, marks: list | None = None) -> str:
    """Visible text of a paragraph-like element: w:t, tabs, breaks, symbols; not deleted text, not text boxes.
    marks: if given, receives (note_type, note_id, offset) for each footnote / endnote reference mark, offset being
    the mark's position in the returned text."""
    out: list[str] = []

    def walk(e):
        for c in e:
            tag = c.tag
            if not isinstance(tag, str) or tag in _SKIP:
                continue
            if tag == W + "t":
                out.append(c.text or "")
            elif tag == W + "tab":
                out.append("\t")
            elif tag in (W + "br", W + "cr"):
                out.append("\n")
            elif tag in NOTE_MARKS:
                if marks is not None:
                    marks.append((NOTE_MARKS[tag], c.get(W + "id"), sum(map(len, out))))
            elif tag == W + "noBreakHyphen":
                out.append("-")
            elif tag == W + "sym":
                ch = c.get(W + "char")
                if ch:
                    try:
                        out.append(chr(int(ch, 16)))
                    except ValueError:
                        pass
            else:
                walk(c)

    walk(el)
    return "".join(out)


def _style_names(z: zipfile.ZipFile):
    names, root = {}, None
    if "word/styles.xml" in z.namelist():
        root = _xml(z, "word/styles.xml")
        for st in root.findall(f"{W}style"):
            n = st.find(f"{W}name")
            names[st.get(f"{W}styleId")] = n.get(f"{W}val") if n is not None else st.get(f"{W}styleId")
    return names, root


def _table_rows(tbl, marks: list | None = None, labels: dict | None = None) -> list[list[str]]:
    """Rows of cell texts. A horizontally merged cell (gridSpan) is one cell; a vertical merge continuation is "".
    marks: if given, receives (note_type, note_id, row, col) for each note reference mark in a cell.
    labels: list labels by paragraph (docx_numbering.resolve_labels); a numbered paragraph inside a cell is written
    "<label> <text>", as Word draws it. Without this, vic_dtf's schedule "Item 1" ... "Item 11" and uk_msc's 573
    cell clause labels ("(a)", "(ii)") were dropped while the table passed (checked against Word, 27 Nov 2026)."""
    rows = []
    for tr in tbl.findall(f"{W}tr"):
        cells = []
        for tc in tr.findall(f"{W}tc"):
            vm = tc.find(f"{W}tcPr/{W}vMerge")
            if vm is not None and vm.get(f"{W}val") in (None, "continue"):
                cells.append("")
                continue
            texts = []
            for p in tc.iter(f"{W}p"):
                found: list = []
                text = _text(p, found).strip()
                label = (labels or {}).get(p)
                texts.append(f"{label} {text}".strip() if label else text)
                if marks is not None:
                    marks += [(kind, ident, len(rows), len(cells)) for kind, ident, _ in found]
            cells.append("\n".join(t for t in texts if t))
        rows.append(cells)
    return rows


def _iter_body(container):
    """Paragraphs and tables in source order, looking through content controls and custom XML."""
    for el in container:
        tag = el.tag
        if tag in (W + "p", W + "tbl"):
            yield el
        elif tag in (W + "sdt", W + "customXml", W + "sdtContent", W + "smartTag", W + "ins"):
            inner = el.find(f"{W}sdtContent") if tag == W + "sdt" else el
            if inner is not None:
                yield from _iter_body(inner)


def image_to_pdf(data: bytes, suffix: str) -> Path:
    """A picture as a one-page PDF at its own resolution, so flow D reads it exactly like a scanned page."""
    from PIL import Image, ImageSequence

    src = Path(tempfile.mkdtemp(prefix="ctsdps-img-")) / f"image{suffix}"
    src.write_bytes(data)
    with Image.open(src) as im:
        dpi = int(round((im.info.get("dpi") or (200, 200))[0])) or 200
        frames = [f.convert("RGB") for f in ImageSequence.Iterator(im)]
    out = src.with_suffix(".pdf")
    frames[0].save(out, "PDF", resolution=max(72, min(dpi, 600)), save_all=True, append_images=frames[1:])
    return out


def _story_parts(z: zipfile.ZipFile) -> list[tuple[str, str]]:
    """(kind, part name) for headers, footers, footnotes, endnotes, comments, from the document's relationships."""
    rels_name = "word/_rels/document.xml.rels"
    if rels_name not in z.namelist():
        return []
    kinds = {"/header": "header", "/footer": "footer", "/footnotes": "footnote", "/endnotes": "endnote",
             "/comments": "comment"}
    out = []
    for r in _xml(z, rels_name).findall(f"{PKG_REL}Relationship"):
        if r.get("TargetMode") == "External":
            continue
        typ = r.get("Type", "")
        for suffix, kind in kinds.items():
            if typ.endswith(suffix):
                name = posixpath.normpath(posixpath.join("word", r.get("Target", "").lstrip("/")))
                if name.startswith("word/word/"):
                    name = name[5:]
                if name in z.namelist():
                    out.append((kind, name))
    order = {"header": 0, "footer": 1, "footnote": 2, "endnote": 3, "comment": 4}
    return sorted(set(out), key=lambda x: (order[x[0]], x[1]))


def _link_notes(blocks: list[Block], result: ParseResult) -> list[str]:
    """Links each footnote / endnote reference mark to its note block and back. A mark with no note body is a
    review reason (the note text is missing); a note body that no mark points to is reported as a warning."""
    notes = {(b.block_type, b.locator.note_id): b for b in blocks if b.block_type in ("footnote", "endnote")}
    review, linked = [], set()
    for b in blocks:
        for ref in b.note_refs:
            note = notes.get((ref.note_type, ref.note_id))
            if note is None:
                review.append(f"{ref.note_type} reference id {ref.note_id} in block {b.block_id} has no "
                              f"{ref.note_type} text in the file, not verified")
                continue
            ref.note_block_id = note.block_id
            if b.block_id not in note.referenced_by:
                note.referenced_by.append(b.block_id)
            linked.add(note.block_id)
    unreferenced = [k for k, b in notes.items() if b.block_id not in linked]
    if unreferenced:
        result.warn("NOTE_NOT_REFERENCED", f"{len(unreferenced)} note bodies have no reference mark in the "
                    f"document: {', '.join(f'{t} {i}' for t, i in unreferenced)}"[:300])
    result.metrics["note_links"] = len(linked)
    return review


def parse_docx(path: Path, result: ParseResult, ocr: OcrPool) -> None:
    t = time.perf_counter()
    blocks: list[Block] = []
    tables: list[tuple[int, list[list[str]]]] = []
    with zipfile.ZipFile(path) as z:
        doc = _xml(z, "word/document.xml")
        styles, styles_root = _style_names(z)
        numbering = _xml(z, "word/numbering.xml") if "word/numbering.xml" in z.namelist() else None
        labels = resolve_labels(doc, numbering, styles_root)
        body = doc.find(f"{W}body")
        n = 0

        def add_textboxes(el, n_ref: int):
            for k, tx in enumerate(el.iter(f"{W}txbxContent"), 1):
                text = "\n".join(s for s in (_text(p).strip() for p in tx.iter(f"{W}p")) if s)
                if text:
                    blocks.append(Block(block_id=f"DOCX-B{n_ref:05d}-TXBX{k:02d}", block_type="paragraph",
                                        reading_order=len(blocks) + 1, text=text, style="TextBox",
                                        source_method="native_ooxml",
                                        locator=Locator(kind="docx_block", part="word/document.xml",
                                                        block_index=n_ref)))

        for el in _iter_body(body if body is not None else doc):
            n += 1
            loc = Locator(kind="docx_block", part="word/document.xml", block_index=n)
            if el.tag == W + "p":
                marks: list = []
                text = _text(el, marks)
                ps = el.find(f"{W}pPr/{W}pStyle")
                style = styles.get(ps.get(f"{W}val"), ps.get(f"{W}val")) if ps is not None else None
                label = labels.get(el)
                if text.strip() or marks:  # a paragraph holding only a note mark keeps its block: it is the link
                    is_heading = (style or "").lower().startswith(("heading", "title"))
                    blocks.append(Block(block_id=f"DOCX-B{n:05d}",
                                        block_type="list_item" if label else ("heading" if is_heading
                                                                              else "paragraph"),
                                        reading_order=len(blocks) + 1, text=text, label=label or None,
                                        style=style, source_method="native_ooxml", locator=loc,
                                        note_refs=[NoteRef(note_type=k, note_id=i, offset=o) for k, i, o in marks]))
                add_textboxes(el, n)
            else:
                cell_marks: list = []
                rows = _table_rows(el, cell_marks, labels)
                blocks.append(Block(block_id=f"DOCX-B{n:05d}", block_type="table", reading_order=len(blocks) + 1,
                                    text="\n".join(" | ".join(r) for r in rows), source_method="native_ooxml",
                                    locator=loc, note_refs=[NoteRef(note_type=k, note_id=i, row=r, col=c)
                                                            for k, i, r, c in cell_marks]))
                tables.append((len(blocks) - 1, rows))
                add_textboxes(el, n)

        deleted = sum(len(d.text or "") for d in doc.iter(f"{W}delText"))
        inserted = len(doc.findall(f".//{W}ins"))
        if deleted or inserted:
            result.warn("TRACKED_CHANGES", f"{inserted} insertions (shown as accepted) and {deleted} deleted "
                        "characters (not content) are in the file")

        # headers, footers, notes and comments: each part once, as its own block(s)
        for kind, name in _story_parts(z):
            root = _xml(z, name)
            if kind in ("footnote", "endnote", "comment"):
                tag = {"footnote": "footnote", "endnote": "endnote", "comment": "comment"}[kind]
                for item in root.findall(f"{W}{tag}"):
                    if item.get(f"{W}type") in ("separator", "continuationSeparator", "continuationNotice"):
                        continue
                    text = "\n".join(s for s in (_text(p).strip() for p in item.iter(f"{W}p")) if s)
                    if not text:
                        continue
                    ident = item.get(f"{W}id")
                    extra = ""
                    if kind == "comment":
                        extra = f" [author: {item.get(f'{W}author') or 'unknown'}]"
                    blocks.append(Block(block_id=f"DOCX-{kind.upper()}-{ident}", block_type=kind,
                                        reading_order=len(blocks) + 1, text=text + extra,
                                        source_method="native_ooxml",
                                        locator=Locator(kind="docx_block", part=name, note_id=ident)))
            else:
                paras = [_text(p).strip() for p in root.iter(f"{W}p")]
                # _text skips text boxes; read them here too (footers often hold classification labels in one)
                for tx in root.iter(f"{W}txbxContent"):
                    paras += [_text(p).strip() for p in tx.iter(f"{W}p")]
                text = "\n".join(dict.fromkeys(s for s in paras if s))  # same line drawn twice: keep once
                if text:
                    blocks.append(Block(block_id=f"DOCX-{kind.upper()}-{Path(name).stem}", block_type=kind,
                                        reading_order=len(blocks) + 1, text=text, source_method="native_ooxml",
                                        locator=Locator(kind="docx_block", part=name)))
        note_review = _link_notes(blocks, result)
        media = [(i.filename, z.read(i)) for i in z.infolist()
                 if i.filename.startswith("word/media/") and i.file_size > MEDIA_MIN_BYTES
                 and i.filename.lower().endswith((".png", ".jpg", ".jpeg", ".tif", ".tiff"))]
    result.metrics["seconds_native"] = round(time.perf_counter() - t, 3)

    # embedded pictures through flow D
    t = time.perf_counter()
    review: list[str] = list(note_review)
    # one picture budget for the whole document (monotonic clock): each wait gets what is left, and once it is spent,
    # or a wait timed out, the remaining pictures are not tried; every picture not read is listed for review
    deadline = time.monotonic() + IMAGE_OCR_BUDGET_S
    timed_out = False
    for name, data in media:
        left = deadline - time.monotonic()
        if timed_out or left <= 0:
            why = ("an earlier picture timed out" if timed_out
                   else f"the {IMAGE_OCR_BUDGET_S} s picture OCR budget is used")
            review.append(f"{name}: not read (OCR skipped: {why})")
            result.warn("EMBEDDED_IMAGE_NOT_READ", f"{name}: skipped, {why}")
            continue
        try:
            tmp = image_to_pdf(data, Path(name).suffix.lower())
            r = ocr.submit(tmp, 0).result(timeout=left)
            text = flowd.blocks_text(flowd.reconstruct(r["lines"]))
            if text.strip():
                blocks.append(Block(block_id=f"DOCX-IMG-{Path(name).stem}", block_type="image_ocr",
                                    reading_order=len(blocks) + 1, text=text, source_method="flow_d_ocr",
                                    locator=Locator(kind="docx_block", part=name)))
            if r["quality"].get("weak_lines_after_retry", 0) > 0:
                review.append(f"{name}: OCR lines still under 0.85 after the retry")
        except (OcrUnavailable, Exception) as ex:  # noqa: BLE001 - a picture that cannot be read is reported
            if isinstance(ex, TimeoutError):
                ocr.restart()  # the picture holds its worker: free it for the next document
                timed_out = True
            review.append(f"{name}: not read ({type(ex).__name__}: {ex})"[:300])
            result.warn("EMBEDDED_IMAGE_NOT_READ", f"{name}: {type(ex).__name__}: {ex}")
    result.metrics.update(seconds_embedded_ocr=round(time.perf_counter() - t, 3), embedded_images=len(media),
                          block_count=len(blocks), numbered_paragraphs=sum(1 for b in blocks if b.label))

    for k in range(0, max(1, len(blocks)), BLOCKS_PER_UNIT):
        chunk = blocks[k:k + BLOCKS_PER_UNIT]
        no = k // BLOCKS_PER_UNIT + 1
        unit = ContentUnit(unit_id=f"SECTION-{no:05d}", unit_type="section", index=no, method="DOCX_NATIVE",
                           blocks=chunk, text="\n".join((f"{b.label} " if b.label else "") + b.text for b in chunk))
        for pos, rows in tables:
            if k <= pos < k + BLOCKS_PER_UNIT:
                tid = f"TABLE-{len(result.tables) + 1:05d}"
                result.tables.append(Table(table_id=tid, unit_id=unit.unit_id, method="docx_native", rows=rows,
                                           locator=blocks[pos].locator))
                unit.table_ids.append(tid)
        if review and no == 1:
            unit.status = "REVIEW_REQUIRED"
            unit.review_reasons += review
        result.units.append(unit)
