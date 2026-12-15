"""PDFium is not thread-safe: two threads opening or rendering PDFs at the same time crash the process
(0xC0000409, seen in the stress run when the text and scanned lanes started together). Every PDFium call in
one process goes through this lock. Separate processes (the OCR pool) each have their own PDFium."""

import threading

PDFIUM_LOCK = threading.RLock()
