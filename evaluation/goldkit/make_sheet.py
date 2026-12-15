"""Build the analyst review workbook for one document (Part 21.2).

Sheets: Instructions · Suggestions (DPS pre-labels to accept / edit / reject) · Missed (covenants DPS did not
list, typed by the analyst from the document) · Pages (every page must be ticked as read).
Usage: python goldkit/make_sheet.py <pdf> <dps_items.json> <out.xlsx> [--analyst A] [--split dev|holdout]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pypdfium2 as pdfium  # noqa: E402
from common import DECISIONS, KINDS, item_page, sha256_file  # noqa: E402

HEAD = PatternFill("solid", fgColor="1F3864")
EDIT = PatternFill("solid", fgColor="FFF2CC")
WRAP = Alignment(wrap_text=True, vertical="top")


def clean(v):
    """Strip control characters PDF text layers carry; Excel rejects them."""
    if not isinstance(v, str):
        return v
    v = ILLEGAL_CHARACTERS_RE.sub("", v)
    return "".join(ch for ch in v if not (0xD800 <= ord(ch) <= 0xDFFF or ord(ch) in (0xFFFE, 0xFFFF)))


def _header(ws, cols, widths):
    ws.append(cols)
    for i, c in enumerate(ws[1], start=1):
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = HEAD
        c.alignment = WRAP
        ws.column_dimensions[c.column_letter].width = widths[i - 1]
    ws.freeze_panes = "A2"


def build(pdf: str, items_path: str, out: str, analyst: str, split: str) -> None:
    items = json.loads(Path(items_path).read_text(encoding="utf-8"))
    n_pages = len(pdfium.PdfDocument(pdf))
    doc_sha = sha256_file(pdf)
    holdout = split == "holdout"
    wb = Workbook()

    ws = wb.active
    ws.title = "Instructions"
    lines = [
        f"Document: {Path(pdf).name}",
        f"SHA-256: {doc_sha}",
        f"Pages: {n_pages}",
        f"Analyst: {analyst}",
        f"Split: {split.upper()}"
        + ("  (holdout: suggestions are hidden; label from the document only)" if holdout else ""),
        "",
        "1. Read EVERY page of the document from the original (not only the suggestions). Tick each page in 'Pages'.",
        "2. 'Suggestions': for each DPS row choose DECISION: CORRECT, EDIT (fix the yellow columns),",
        "   NOT_A_COVENANT, or DUPLICATE.",
        "3. 'Missed': add every covenant you find that is not in Suggestions. Copy the quote exactly from the page.",
        "4. One row = one ATOMIC obligation (split 'shall maintain X and deliver Y' into two rows).",
        "5. Include borrower/issuer/guarantor duties, restrictions, consent requirements, financial tests, reporting,",
        "   insurance, security, prepayment triggers, events of default, deadlines, cure and grace periods.",
        "   Exclude lender/trustee rights, representations, conditions precedent, fees and interest mechanics.",
        "6. Thresholds: copy the number as printed in 'threshold'; put the currency (ISO code) and unit separately.",
        "7. See PROTOCOL.md for the full rules. Do not discuss the document with the other analyst until both",
        "   are done.",
    ]
    for line in lines:
        ws.append([line])
    ws.column_dimensions["A"].width = 120

    ws = wb.create_sheet("Suggestions")
    cols = [
        "dps_id",
        "page",
        "clause",
        "kind",
        "summary",
        "quote",
        "metric",
        "operator",
        "threshold",
        "unit",
        "currency",
        "dps_state",
        "DECISION",
        "kind_fix",
        "metric_fix",
        "operator_fix",
        "threshold_fix",
        "unit_fix",
        "currency_fix",
        "comment",
    ]
    _header(ws, cols, [9, 6, 10, 15, 40, 70, 18, 8, 14, 8, 8, 16, 16, 15, 16, 10, 14, 8, 10, 30])
    if not holdout:
        for k, it in enumerate(items, start=1):
            ws.append(
                [
                    clean(v)
                    for v in [
                        f"D{k:04d}",
                        item_page(it),
                        it.get("clause"),
                        it.get("kind"),
                        it.get("summary"),
                        it.get("quote"),
                        it.get("metric"),
                        it.get("operator"),
                        it.get("threshold"),
                        it.get("unit"),
                        it.get("currency"),
                        it.get("state"),
                        "",
                        "",
                        "",
                        "",
                        "",
                        "",
                        "",
                        "",
                    ]
                ]
            )
    for row in ws.iter_rows(min_row=2, max_row=ws.max_row):
        for c in row:
            c.alignment = WRAP
        for c in row[12:19]:
            c.fill = EDIT
    dv = DataValidation(type="list", formula1='"' + ",".join(DECISIONS) + '"', allow_blank=True)
    dvk = DataValidation(type="list", formula1='"' + ",".join(KINDS) + '"', allow_blank=True)
    ws.add_data_validation(dv)
    ws.add_data_validation(dvk)
    dv.add(f"M2:M{max(2, ws.max_row + 200)}")
    dvk.add(f"N2:N{max(2, ws.max_row + 200)}")

    ws = wb.create_sheet("Missed")
    _header(
        ws,
        [
            "page",
            "clause",
            "kind",
            "quote (exact from the page)",
            "metric",
            "operator",
            "threshold",
            "unit",
            "currency",
            "frequency",
            "comment",
        ],
        [6, 10, 16, 80, 18, 8, 14, 8, 8, 12, 30],
    )
    dvk2 = DataValidation(type="list", formula1='"' + ",".join(KINDS) + '"', allow_blank=True)
    ws.add_data_validation(dvk2)
    dvk2.add("C2:C2000")

    ws = wb.create_sheet("Pages")
    _header(ws, ["page", "read fully (Y)", "comment"], [8, 16, 60])
    for p in range(1, n_pages + 1):
        ws.append([p, "", ""])
    dvy = DataValidation(type="list", formula1='"Y,N"', allow_blank=True)
    ws.add_data_validation(dvy)
    dvy.add(f"B2:B{n_pages + 1}")

    meta = wb.create_sheet("meta")
    for k, v in {
        "document": Path(pdf).name,
        "sha256": doc_sha,
        "pages": n_pages,
        "analyst": analyst,
        "split": split,
        "suggestions": 0 if holdout else len(items),
    }.items():
        meta.append([k, v])
    meta.sheet_state = "hidden"
    for sheet in wb.worksheets:  # PDF text layers carry control characters Excel rejects
        for row in sheet.iter_rows():
            for c in row:
                if isinstance(c.value, str):
                    c.value = clean(c.value)
    wb.save(out)
    print(f"wrote {out}: {0 if holdout else len(items)} suggestions, {n_pages} pages, split={split}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("items")
    ap.add_argument("out")
    ap.add_argument("--analyst", default="A")
    ap.add_argument("--split", default="dev", choices=["dev", "holdout"])
    a = ap.parse_args()
    build(a.pdf, a.items, a.out, a.analyst, a.split)
