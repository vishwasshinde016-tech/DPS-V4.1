"""Unified Document Representation, version 2 (udr.v2).

One logical document = a manifest + content units in partitions + tables + indexes + a quality report.
A content unit is format-specific: a PDF page, an XLSX worksheet, a DOCX section of blocks, a CSV record batch.
No PDF-style page numbers are invented for DOCX, XLSX or CSV: each value points back with its own locator.
Every value is kept as written (numbers stay strings); nothing is rounded, converted or inferred here.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = "udr.v2"

UnitType = Literal["page", "worksheet", "section", "record_batch"]
BlockType = Literal["heading", "paragraph", "line", "table", "header", "footer", "footnote", "endnote", "comment",
                    "image_ocr", "list_item"]
# ocr_disputed: an OCR reading kept as evidence where it differs from the page's own text layer (not in page text)
SourceMethod = Literal["native", "flow_d_ocr", "layer_verified", "native+ocr", "native_ooxml", "ocr_disputed"]
QualityStatus = Literal["PASSED", "REVIEW_REQUIRED", "FAILED"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Locator(_Model):
    """Where a value came from, in the source file's own terms."""

    kind: Literal["pdf_page", "docx_block", "xlsx_cell", "xlsx_sheet", "csv_record"]
    page: int | None = None  # 1-based PDF page
    bbox: list[float] | None = None  # PDF points, origin top-left: [x0, y0, x1, y1]
    part: str | None = None  # DOCX/XLSX package part, e.g. word/document.xml
    block_index: int | None = None  # DOCX: position among the body's paragraphs and tables (1-based)
    sheet: str | None = None
    cell: str | None = None  # XLSX address, e.g. F24
    record: int | None = None  # CSV logical record number (1-based, header excluded)
    note_id: str | None = None  # DOCX footnote / endnote / comment id (w:id) of a note block


class NoteRef(_Model):
    """A footnote or endnote reference mark inside a block, linked to the note block it points to."""

    note_type: Literal["footnote", "endnote"]
    note_id: str  # w:id of the w:footnoteReference / w:endnoteReference, as in the file
    note_block_id: str | None = None  # the note's block; None when the file has no body for this id (in review)
    offset: int | None = None  # character position of the mark in the referring block's text (paragraphs)
    row: int | None = None  # table blocks: 0-based row and column of the cell holding the mark
    col: int | None = None


class Block(_Model):
    block_id: str
    block_type: BlockType
    reading_order: int
    text: str
    label: str | None = None  # DOCX list/clause number exactly as Word shows it ("1.1", "(a)")
    style: str | None = None
    source_method: SourceMethod
    confidence: float | None = None  # OCR recognition score (not a calibrated probability)
    locator: Locator
    note_refs: list[NoteRef] = Field(default_factory=list)  # reference marks in this block, in reading order
    referenced_by: list[str] = Field(default_factory=list)  # note blocks: the block ids whose marks point here


class Cell(_Model):
    """One worksheet cell, exactly as stored in the file."""

    address: str
    value: str  # the stored string ("5200000", "0.1", "TRUE", "#DIV/0!"); shared/inline strings resolved
    value_type: str  # number | string | bool | error | date | formula_string | empty
    formula: str | None = None
    formula_shared_master: str | None = None  # a shared-formula follower: the master cell whose formula was shifted
    cached_value_status: Literal["CACHED_UNVERIFIED", "NOT_A_FORMULA"] = "NOT_A_FORMULA"
    number_format: str | None = None  # display format code, e.g. "#,##0;(#,##0)", "0.00%", "dd/mm/yyyy"
    date_value: str | None = None  # ISO date for a number shown with a date format (workbook date system)
    comment: str | None = None


class HeaderSource(_Model):
    """Where a table's inherited header rows were printed: the original table and its region, not the fragment
    that passed them on (a schedule running over several pages names its first page here)."""

    table_id: str
    locator: Locator
    rows: int  # how many of the table's first rows are the inherited header rows


class HeaderSpan(_Model):
    """A column heading printed once over two or more columns ("Group" over 2024 | 2023), placed by the box it is
    drawn in or the rule under it. Its text is also written into each covered cell of its header row, so a reader of
    rows alone sees it; this record says it is one printed heading and which columns it covers."""

    row: int  # 0-based index into Table.rows of the header row the heading is in
    cols: list[int]  # 0-based column indexes it covers
    text: str
    page: int  # the page the heading is printed on: an earlier page for headers carried onto a continuation
    box: list[float]  # the heading's own box on that page (PDF points, origin top-left)
    band: list[float]  # the drawn box or rule on that page that fixes its extent


class Table(_Model):
    table_id: str
    unit_id: str
    method: str  # which reader produced it: camelot_stream, camelot_lattice, plumber_text, tableformer_accurate, ...
    structure_score: float | None = None  # Flow T structure check (0..1); None where not applicable
    rows: list[list[str]]
    locator: Locator
    status: QualityStatus = "PASSED"
    notes: list[str] = Field(default_factory=list)
    header_source: HeaderSource | None = None  # set when the header rows were carried from an earlier page
    header_spans: list[HeaderSpan] = Field(default_factory=list)  # headings over 2+ columns, typed


class ContentUnit(_Model):
    unit_id: str
    unit_type: UnitType
    index: int  # 1-based position within the document
    # PDF page kind (DIGITAL, SCANNED, HYBRID, OCR_LAYER, BROKEN, BLANK) and how its text was obtained
    kind: str | None = None
    method: str | None = None
    text: str = ""
    blocks: list[Block] = Field(default_factory=list)
    table_ids: list[str] = Field(default_factory=list)
    # worksheet / record batch content
    sheet_name: str | None = None
    sheet_visibility: str | None = None
    cells: list[Cell] = Field(default_factory=list)
    merged_ranges: list[str] = Field(default_factory=list)
    columns: list[str] = Field(default_factory=list)
    # CSV: the records are authoritative, one list of fields per logical record exactly as parsed. A record batch's
    # text is a derived projection, written as CSV (quoted where needed) so it parses back to the same fields
    records: list[list[str | None]] = Field(default_factory=list)
    first_record: int | None = None
    width: float | None = None  # PDF points
    height: float | None = None
    measures: dict[str, Any] = Field(default_factory=dict)
    quality: dict[str, Any] = Field(default_factory=dict)
    status: QualityStatus = "PASSED"
    review_reasons: list[str] = Field(default_factory=list)


class Warning_(_Model):
    code: str
    detail: str
    unit_id: str | None = None


class CoverageLedger(_Model):
    """Did every unit get read, and how well? Processing every page is not the same as reading it correctly."""

    units_total: int  # units in the SOURCE (pages / sheets counted from the file before parsing), not units published
    units_published: int | None = None  # units this run wrote; < units_total when a parse stopped part way
    units_missing: int = 0  # source units with no published unit: the run cannot pass
    units_read: int
    units_passed: int
    units_review: int
    units_blank: int
    units_failed: int
    tables_total: int
    tables_review: int
    review_units: list[dict[str, Any]] = Field(default_factory=list)
    status: QualityStatus


class PartitionRef(_Model):
    partition_id: str
    storage_key: str
    record_count: int
    uncompressed_bytes: int
    sha256: str  # of the stored (compressed) file
    first_id: str
    last_id: str


class Manifest(_Model):
    schema_version: str = SCHEMA_VERSION
    tenant: str
    document_version_id: str
    parse_run_id: str
    created_at: str
    source: dict[str, Any]  # file_name, format, sha256, bytes, unit_count
    status: Literal["COMPLETED", "REJECTED", "FAILED"]
    quality_status: QualityStatus
    content_partitions: list[PartitionRef]
    table_partitions: list[PartitionRef]
    indexes: dict[str, str]
    quality_report: str
    provenance: str
    coverage: CoverageLedger
    warnings: list[Warning_] = Field(default_factory=list)
