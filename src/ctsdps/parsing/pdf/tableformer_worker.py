"""Warm Docling TableFormer (accurate) worker for Flow T. Runs in the heavy venv (Docling + torch), started by
ctsdps.parsing.pdf.tables.TableFormer. Standalone on purpose: it imports nothing from ctsdps.

Reads one JSON request per line on stdin: {"pdf": path, "page": n, "ocr": bool}; writes {"tables": [...]} per line.
Unchanged from FINAL-statement-tables-flow-T/tableformer_worker.py.
"""
import json
import sys
from pathlib import Path

from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions, TableFormerMode
from docling.document_converter import DocumentConverter, PdfFormatOption


def converter(ocr: bool):
    opts = PdfPipelineOptions(do_table_structure=True, do_ocr=ocr, ocr_options=RapidOcrOptions())
    opts.table_structure_options.mode = TableFormerMode.ACCURATE
    opts.table_structure_options.do_cell_matching = True
    art = Path.home() / ".cache" / "docling" / "models"
    if art.is_dir():
        opts.artifacts_path = str(art)
    return DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)})


conv = {False: converter(False), True: converter(True)}
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    req = json.loads(line)
    try:
        doc = conv[bool(req["ocr"])].convert(req["pdf"], page_range=(req["page"], req["page"])).document
        tables = []
        for tb in doc.tables:
            df = tb.export_to_dataframe(doc=doc)
            tables.append([list(map(str, df.columns))] + [[str(c) for c in r] for r in df.values.tolist()])
        print(json.dumps({"tables": tables}), flush=True)
    except Exception as ex:  # noqa: BLE001
        print(json.dumps({"tables": [], "error": f"{type(ex).__name__}: {ex}"[:300]}), flush=True)
