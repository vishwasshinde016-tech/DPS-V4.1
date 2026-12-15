# ruff: noqa: E501  (box text is data: long lines read better than wrapped ones)
"""Draw the whole DPS V2 flow on one page: docs/architecture/dps-v2-full-flow.{svg,html} (PNG: see --png).

Every box says what happens, the rule, the library and the code file; every arrow is drawn. Facts are from the code
(10 Dec 2026) and the traced full run (docs/architecture/token-matrix.md). Standard library only.
Usage: python scripts/draw_full_flow.py [--png]   (--png needs Google Chrome)
"""

from __future__ import annotations

import argparse
import html
import subprocess
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "docs" / "architecture" / "dps-v2-full-flow"
BW, BH = 270, 104  # box size
COLX = {"a": 40, "b": 360, "c": 680, "d": 1000, "e": 1320}  # flow columns
PANEL_X = 1700  # right-hand explanation panels
STYLE = {  # kind -> (fill, stroke, title colour)
    "cts": ("#e8eaef", "#6b7280", "#1f2937"),
    "step": ("#eef7f4", "#2f8f73", "#14513f"),
    "check": ("#fdf0f2", "#c2415d", "#7a1d33"),
    "ai": ("#fff4d6", "#c98a00", "#6b4700"),
    "store": ("#efedfb", "#6a5acd", "#3b2f8f"),
    "parser": ("#e8f1fb", "#2f6fb5", "#173f6e"),
    "error": ("#fbe3e6", "#c2415d", "#8f1d33"),
    "done": ("#dff3e6", "#2f8f4e", "#155c2c"),
    "lane": ("#f7f7f9", "#c9ccd3", "#374151"),
}
BOXES: dict[str, dict] = {}
EDGES: list[tuple] = []
NOTES: list[str] = []


def box(bid, kind, x, y, title, lines, code=None, w=BW, h=BH):
    BOXES[bid] = {"kind": kind, "x": x, "y": y, "w": w, "h": h, "title": title, "lines": lines, "code": code}


def edge(a, b, label=None, kind="main", side=None):
    EDGES.append((a, b, label, kind, side))


def row(r: int) -> int:
    return 520 + r * 136 + (50 if r >= 2 else 0) + (50 if r >= 15 else 0)


# ---------------- A. CTS and the bridge (row of steps) ----------------
A_Y, A2_Y = 110, 270
ax = [40 + i * 300 for i in range(10)]
box(
    "job",
    "cts",
    ax[0],
    A_Y,
    "CTS job row",
    [
        "cov_document_job: status PENDING",
        "type_of_job, cp_id, doc_id",
        "document_location = file path",
        "written by CTS Core on upload",
    ],
)
box(
    "claim",
    "step",
    ax[1],
    A_Y,
    "1. Claim the job",
    [
        "oldest PENDING (or NULL) job first",
        "fenced UPDATE: status IN_PROGRESS",
        "progress text 'Processing: 10%'",
        "attempts counted in work/bridge.db",
    ],
    "cts/bridge.py claim()",
)
box(
    "type",
    "check",
    ax[2],
    A_Y,
    "2. Job type known?",
    ["ONBOARDING, AMENDMENT, MONITORING", "any case; ASSESSMENT = MONITORING", "else: ERROR 'Unknown job type'"],
    "bridge.py TYPES",
)
box(
    "file",
    "check",
    ax[3],
    A_Y,
    "3. File found, type read?",
    ["file exists at document_location", "PDF, DOCX, XLSX or CSV", "else: ERROR with one sentence"],
    "bridge.py _prepare()",
)
box(
    "sha",
    "check",
    ax[4],
    A_Y,
    "4. Same file as uploaded?",
    ["sha256 of the file", "= cov_document_upload.sha256", "(when CTS keeps one)"],
    "bridge.py _sha_of()",
)
box(
    "pdf",
    "check",
    ax[5],
    A_Y,
    "5. PDF opens?",
    ["PDFium opens it without password", "password: 'upload an unlocked copy'", "damaged: 'upload a readable copy'"],
    "bridge.py _check_pdf_opens()",
)
box(
    "cached",
    "check",
    ax[6],
    A_Y,
    "6. Done before?",
    ["same job + same sha256 cached", "in work/bridge-sent/", "yes: resend the same set"],
    "bridge.py _cache_get()",
)
box(
    "which",
    "step",
    ax[7],
    A_Y,
    "7. Workflow from type",
    ["ONBOARDING -> onboarding", "AMENDMENT -> amendment", "MONITORING -> certificate or", "statements (test below)"],
    "bridge.py workflow_of()",
)
box(
    "queue",
    "store",
    ax[8],
    A_Y,
    "7c. Engine job queued",
    [
        "api.submit -> cov_dps_job (DPS DB)",
        "same request twice = same job",
        "lease: one worker runs it",
        "worker.process() starts",
    ],
    "service/api.py submit()",
)
box(
    "stale",
    "step",
    ax[1],
    A2_Y,
    "Stale job taken over",
    ["IN_PROGRESS untouched 5 min", "(its worker stopped)", "claimed again by another worker"],
    "bridge.py STALE_S",
)
box("e_type", "error", ax[2], A2_Y, "ERROR", ["Unknown job type", "written to error_message"])
box(
    "e_file",
    "error",
    ax[3],
    A2_Y,
    "ERROR",
    ["not found / type not supported", "'please upload PDF, Word, Excel or CSV'"],
)
box("e_sha", "error", ax[4], A2_Y, "ERROR", ["file changed after upload", "'upload it again'"])
box("e_pdf", "error", ax[5], A2_Y, "ERROR", ["password-protected or damaged PDF"])
box("resend", "done", ax[6], A2_Y, "Resend saved set", ["no engine run, same evidence ids", "goes straight to step 13"])
box(
    "mon",
    "step",
    ax[7],
    A2_Y,
    "Certificate or statements?",
    ["certificate title on page 1", "and 30 pages or less: certificate", "otherwise: financial statements"],
    "certificate.looks_like_certificate()",
)
box(
    "beat",
    "step",
    ax[8],
    A2_Y,
    "Heartbeat every 30 s",
    ["updated_at + progress text", "lost job (another worker): stop,", "cancel the engine job"],
    "bridge.py _heartbeat()",
)
for a, b, lab in [("job", "claim", None), ("claim", "type", None), ("type", "file", None), ("file", "sha", None),
                  ("sha", "pdf", None), ("pdf", "cached", None), ("cached", "which", None),
                  ("which", "queue", None)]:  # fmt: skip
    edge(a, b, lab)
for a, b, lab in [("type", "e_type", "unknown"), ("file", "e_file", "no"), ("sha", "e_sha", "differs"),
                  ("pdf", "e_pdf", "locked"), ("cached", "resend", "yes"), ("which", "mon", "MONITORING"),
                  ("queue", "beat", None)]:  # fmt: skip
    edge(a, b, lab, "error" if a in ("type", "file", "sha", "pdf") else "side")
edge("stale", "claim", "take over", "side")

# ---------------- B. route check and the four workflows ----------------
box(
    "route",
    "check",
    COLX["c"],
    row(0) - 70,
    "8. Route check (no AI)",
    [
        "first 15 pages, rules only:",
        "amendment title + 'is hereby amended'",
        "agreement title + duty wording",
        "2+ statement kinds; cert title p1",
    ],
    "pipeline/routing.py route()",
)
box(
    "hold",
    "error",
    COLX["e"],
    row(0) - 70,
    "Held before any AI",
    ["WORKFLOW_MISMATCH (other kind)", "MIXED_BUNDLE (two kinds)", "COMPLETED with the reason"],
)
edge("queue", "route", None, "main")
edge("route", "hold", "other kind", "error")
W_Y = row(1)
box(
    "onb",
    "lane",
    COLX["a"],
    W_Y,
    "ONBOARDING",
    ["agreement, trust deed, letter", "nothing found in window:", "go on, ROUTE_UNCONFIRMED"],
)
box("amd", "lane", COLX["b"], W_Y, "AMENDMENT", ["amendment or waiver"])
box("cert", "lane", COLX["d"], W_Y, "CERTIFICATE", ["compliance certificate"])
box("fin", "lane", COLX["e"], W_Y, "STATEMENTS", ["10-Q, annual report, XLSX, CSV"])
for b, lab in [("onb", "agreement"), ("amd", "amendment"), ("cert", "certificate"), ("fin", "statements")]:
    edge("route", b, lab, "main", "bus")

# ---------------- C. inside each workflow ----------------
box(
    "read",
    "step",
    COLX["a"],
    row(2),
    "Read the file",
    [
        "PDF: pypdfium2 text, page by page",
        "DOCX/XLSX/CSV: Parser V1 units",
        "(Word section, sheet, CSV rows)",
        "CSV field commas -> tabs",
    ],
    "extraction/fast_pass.py read(), units()",
)
box(
    "redline",
    "check",
    COLX["b"],
    row(2),
    "Redline check (no AI)",
    ["pages 1-10: text, or local OCR", "'stricken text / double-underlined'?", "yes: stop, compare by hand"],
    "worker._preflight()",
)
box(
    "stopred",
    "done",
    COLX["c"],
    row(2),
    "COMPLETED, nothing sent",
    ["'No covenants found. Reason:", "redline ... compare by hand'", "no AI call, no Parser V1"],
)
box(
    "kind",
    "check",
    COLX["a"],
    row(3),
    "Each page: which lane?",
    [
        "text, 92%+ real words: TEXT",
        "no text + image/ink > 1%: SCAN",
        "poor text layer: SCAN",
        "no text, no ink: BLANK",
    ],
    "pipeline/run_document.py, fast_pass._read",
)
edge("onb", "read")
edge("amd", "redline")
edge("redline", "stopred", "redline", "error")
edge("redline", "kind", "clean", "side")
edge("read", "kind")
box("blank", "step", COLX["c"], row(4), "Blank page", ["recorded as BLANK", "never sent anywhere"])
# text lane
TL = [
    ("t1", "step", "T1. Fast pass", ["page text from pypdfium2", "(or Parser V1 unit text)"], "fast_pass.py"),
    (
        "t2",
        "step",
        "T2. Sentences + number tags",
        ["ids like P034-S011", "numbers tagged n17 = 2.0:1", "values read by DPS, never typed"],
        "structure.py, numbers.py",
    ),
    (
        "t3",
        "step",
        "T3. Map + duty ledger",
        ["articles, definitions, execution", "pages; sentences that look like", "duties ('shall', 'not permit')"],
        "structure.py",
    ),
    (
        "t4",
        "step",
        "T4. Pack plan",
        ["split at clause boundaries", "30 content sentences, 15 items,", "40k tokens max per pack"],
        "planner.py",
    ),
    (
        "t5",
        "ai",
        "T5. AI: one call per pack",
        [
            "sent: pack sentences + defined terms",
            "(80 max) + ledger ids; never file",
            "48 calls at once; hedge after 40 s",
            "answer: ids + tags (JSON)",
        ],
        "extractor.py run_packs()",
    ),
    (
        "t6",
        "step",
        "T6. Gates",
        ["quote + value copied from page", "operator must match the words", "printed name kept only if in", "the sentence word for word"],
        "gates.py",
    ),
    (
        "t6b",
        "step",
        "T6b. Operator, dates, code",
        [
            "governs: which phrase rules value",
            "inverse: 'shall not permit < 1.2'",
            "periods: step-down dates; 72 codes",
        ],
        "governs.py inverse.py periods.py",
    ),
    (
        "t7",
        "ai",
        "T7. AI: residual pass",
        ["only sentences no pack explained", "same prompt shape, few calls"],
        "run_agreement.py",
    ),
    (
        "t8",
        "step",
        "T8. Count check + tables",
        ["conditions precedent -> rows", "(conditionType PRECEDENT)", "tables, schedules, currency"],
        "run_agreement.py",
    ),
]
for i, (bid, kind, t, lines, code) in enumerate(TL):
    box(bid, kind, COLX["a"], row(4 + i), t, lines, code)
edge("kind", "t1", "TEXT")
for a, b in zip([x[0] for x in TL], [x[0] for x in TL][1:], strict=False):
    edge(a, b)
# scan lane
SL = [
    (
        "s1",
        "step",
        "S1. Render scanned pages",
        ["pypdfium2, 1.4x JPEG", "images stay on this machine", "until the privacy gate clears"],
        "vision.py render()",
    ),
    (
        "s2",
        "step",
        "S2. Local OCR (every page)",
        ["RapidOCR + ONNX Runtime", "PP-OCRv6 det/rec small + cls", "one process per core"],
        "run_scanned.py ocr_task()",
    ),
    (
        "s3",
        "check",
        "S3. Privacy gate",
        ["ID, signature, witness, KYC page?", "yes: never sent as image", "ID numbers masked in its text"],
        "privacy.py",
    ),
    (
        "s4",
        "ai",
        "S4. AI: page images",
        ["2 pages per call, as images", "read twice: reader 1 and", "reader 2 (pages reversed)"],
        "run_scanned.py _vision_call()",
    ),
    (
        "s5",
        "step",
        "S5. Merge two readers",
        ["reader 2 adds what 1 missed", "(same page, kind, quote 85%)"],
        "run_scanned.py",
    ),
    (
        "s6",
        "check",
        "S6. Check against OCR",
        ["quote vs OCR text >= 85% similar", "every digit identical", "else NEEDS_CONFIRMATION"],
        "run_scanned.check_items()",
    ),
]
for i, (bid, kind, t, lines, code) in enumerate(SL):
    box(bid, kind, COLX["b"], row(4 + i), t, lines, code)
box(
    "s4b",
    "ai",
    COLX["c"],
    row(7),
    "S4b. AI: masked OCR text",
    ["held pages only, as text", "ID numbers masked", "one call for all held pages"],
    "run_scanned.py _text_call()",
)
edge("kind", "s1", "SCAN", "main", "bus")
edge("kind", "blank", "BLANK", "side", "bus")
for a, b in zip([x[0] for x in SL], [x[0] for x in SL][1:], strict=False):
    edge(a, b)
edge("s3", "s4b", "held", "side", "sidedown")
edge("s4b", "s5", None, "side", "bus")
box(
    "merge",
    "step",
    COLX["b"],
    row(13),
    "Merge text + scan items",
    ["both lanes ran at the same time", "one item list for the document"],
    "run_document.py",
)
box(
    "sched",
    "step",
    COLX["b"],
    row(14),
    "Payment schedules",
    ["amortisation table row by row", "targeted OCR for missing rows", "open gap = job not complete"],
    "schedules.py",
)
box(
    "chg",
    "step",
    COLX["c"],
    row(13),
    "Amendment: find changes",
    ["'amended to read', 'deleted',", "'hereby waive' (rules, no AI)", "UPDATE/DELETE/WAIVE/ADD, sent as found"],
    "amendments.py, changes.py",
)
edge("t8", "merge")
edge("s6", "merge")
edge("merge", "sched")
edge("merge", "chg", None, "side")
# certificate
CL = [
    ("c1", "step", "C1. Image pages: OCR first", ["pages without text (Maithon p10)", "RapidOCR, before the AI call"], "ocr_certificate.read_scanned()"),
    ("c2", "step", "C2. Tag every number", ["all pages, tags like p6n12", "scale per page"], "financials.tag_pages()"),
    ("c3", "step", "C3. Read covenant tables", ["rows and columns from PDF", "character boxes; no AI"], "tables.py"),
    ("c4", "ai", "C4. AI: 1 call", ["sent: WHOLE tagged text", "(no approved list: DPS only extracts)", "answer: figure name, tag, period"], "certificate.extract()"),
    ("c5", "step", "C5. Values from page", ["read by tag, never typed by AI", "scale, currency, period checked"], "certificate.py"),
    ("c6", "step", "C6. Recompute workings", ["printed computation redone", "mismatch: needs check"], "certificate.recompute()"),
    ("c7", "check", "C7. Test date known?", ["no: COMPLETED + reason", "(CTS tests every figure)"], "certificate.py"),
]
for i, (bid, kind, t, lines, code) in enumerate(CL):
    box(bid, kind, COLX["d"], row(2 + i), t, lines, code)
edge("cert", "c1")
for a, b in zip([x[0] for x in CL], [x[0] for x in CL][1:], strict=False):
    edge(a, b)
FL = [
    (
        "f1",
        "step",
        "F1. Statement pages",
        ["balance sheet, income, cash flow", "by line labels + 25+ numbers"],
        "financials.statement_pages()",
    ),
    ("f2", "step", "F2. Tag numbers + scale", ["'$ thousand', 'Rs. crore'", "per page"], "financials.tag_pages()"),
    (
        "f3",
        "ai",
        "F3. AI: 1 call",
        ["sent: statement pages ONLY", "answer: line item -> tag,", "period end"],
        "financials.extract()",
    ),
    ("f4", "step", "F4. Values from page", ["tag value x scale"], "financials.py"),
    ("f5", "step", "F5. Derived ratios", ["standard formula", "always 'needs check'"], "financials.DERIVED"),
]
for i, (bid, kind, t, lines, code) in enumerate(FL):
    box(bid, kind, COLX["e"], row(2 + i), t, lines, code)
edge("fin", "f1")
for a, b in zip([x[0] for x in FL], [x[0] for x in FL][1:], strict=False):
    edge(a, b)

# ---------------- D. result, Parser V1 check, save ----------------
box(
    "reroute",
    "check",
    COLX["c"],
    row(15),
    "8b. Route re-check",
    ["only if step 8 found nothing:", "OCR text + statement pages", "other kind: held for review"],
    "worker._confirm_route()",
)
edge("sched", "reroute", None, "main", "bus")
edge("chg", "reroute")
edge("c7", "reroute", None, "main", ("downside", -18))
edge("f5", "reroute", None, "main", ("downside", 18))
box(
    "complete",
    "check",
    COLX["c"],
    row(16),
    "9. Extraction complete?",
    ["no failed AI call", "no unread page, no hold"],
    "worker._process()",
)
box(
    "incomp",
    "done",
    COLX["a"],
    row(16),
    "COMPLETED + reasons",
    ["'DPS could not finish every check'", "all items needs check", "NO Parser V1 check -> step 12"],
)
box(
    "crash",
    "error",
    COLX["e"],
    row(16),
    "Engine failure",
    ["retried 10 / 20 / 40 s", "3rd failure: ERROR"],
    "bridge.py MAX_ATTEMPTS",
)
edge("reroute", "complete")
edge("complete", "incomp", "no", "side")
edge("complete", "crash", "crash", "error")
box(
    "save",
    "store",
    COLX["c"],
    row(17),
    "9b. Save facts",
    ["cov_dps_fact: page, quote, value,", "reasons; one library suggestion", "per fact (never an approval)"],
    "worker._fact_rows(), catalogue.py",
)
box(
    "preview",
    "parser",
    COLX["e"],
    row(17),
    "Statement preview",
    ["PDF statements: Parser V1 on", "statement pages only, boxes early"],
    "worker._preview_statements()",
)
edge("complete", "save", "yes")
edge("save", "preview", "statements", "side")
box(
    "p0",
    "parser",
    COLX["c"],
    row(18),
    "10. Run Parser V1",
    ["ctsdps 0.2.0rc1, own process", "code hash checked before + after", "reads the SAME file again"],
    "reconcile.run_parser()",
)
edge("save", "p0")
PL = [
    ("p1", "P1. PDF pages", ["pypdfium2 text layer", "kinds: DIGITAL, HYBRID,", "OCR_LAYER, SCANNED, BLANK"]),
    (
        "p2",
        "P2. OCR flow D",
        ["RapidOCR + OpenVINO, 200 DPI", "tiny models, then small for", "weak lines + every digit; 300 DPI"],
    ),
    ("p3", "P3. Tables", ["geometry from word boxes", "camelot as second opinion", "(TableFormer off)"]),
    ("p4", "P4. DOCX, XLSX, CSV", ["own readers: Word XML,", "sheet XML (lxml), csv module"]),
    ("p5", "P5. Parser output", ["every word + its box, per page", "tables, pages in review", "(udr.v2 files)"]),
]
for i, (bid, t, lines) in enumerate(PL):
    box(bid, "parser", 40 + i * 320, row(19), t, lines, "src/ctsdps/")
edge("p0", "p1", "reads")
for a, b in zip([x[0] for x in PL], [x[0] for x in PL][1:], strict=False):
    edge(a, b, None, "main", "h")
R = [
    (
        "r1",
        "R1. Right file, fully read?",
        ["parse sha256 = file sha256", "every page read, none FAILED", "(asked once per document)"],
    ),
    (
        "r2",
        "R2. Sentence on its page?",
        ["85% of quote words in order", "(or all words any order)", "its page, or page +-1"],
    ),
    (
        "r3",
        "R3. Numbers on the page?",
        ["every digit of the quote in", "Parser V1 text of that page", "match = highlight box"],
    ),
    ("r4", "R4. Meaning matches?", ["value = number cited", "'not more than' = <=", "currency, table row agree"]),
]
for i, (bid, t, lines) in enumerate(R):
    box(bid, "check", COLX["c"], row(20 + i), t, lines, "reconcile.reconcile()")
edge("p5", "r1")
box("untrusted", "done", COLX["e"], row(20), "Not trusted", ["every covenant: needs check", "-> step 11 'some not'"])
box(
    "factchk",
    "done",
    COLX["a"],
    row(22),
    "This covenant: needs check",
    ["saved with the reason:", "QUOTE_NOT_IN_PARSE,", "VALUE_NOT_IN_PARSE, ..."],
)
edge("r1", "untrusted", "no", "error")
edge("r1", "r2", "yes")
edge("r2", "r3", "yes")
edge("r3", "r4", "yes")
edge("r2", "factchk", "no", "error", "sidedown")
edge("r3", "factchk", "no", "error")
edge("r4", "factchk", "no", "error", "sideup")
box(
    "crit",
    "check",
    COLX["c"],
    row(24),
    "11. All critical facts pass?",
    ["critical = threshold, change,", "statement figure (has a number)"],
    "worker._reconcile()",
)
box(
    "review",
    "done",
    COLX["e"],
    row(24),
    "COMPLETED + needs check",
    ["'N items saved; items marked", "needs check must be confirmed'"],
)
edge("r4", "crit", "yes")
edge("crit", "review", "some not", "side")
box(
    "found",
    "check",
    COLX["c"],
    row(25),
    "12. Anything found?",
    ["covenants (agreement, amendment)", "or figures (monitoring)"],
    "bridge.nothing_found()",
)
box("none", "done", COLX["e"], row(25), "COMPLETED, no callback", ["'No covenants found'", "(or figures) + reason"])
edge("crit", "found", "all")
edge("found", "none", "nothing", "side")
box(
    "group",
    "step",
    COLX["c"],
    row(26),
    "12b. One row per covenant",
    ["metric + section + direction", "PRECEDENT / SUBSEQUENT, name as", "printed, schedule, changes; cached"],
    "cts/payload.covenant_rows()",
)
box(
    "staging",
    "cts",
    COLX["a"],
    row(26),
    "POST figures",
    ["/document-jobs/{id}/staging-values", "(our proposal) -> COMPLETED"],
    "bridge.py _carry()",
)
edge("found", "group", "covenants")
edge("found", "staging", "figures", "side", "sidedown")
box(
    "evid",
    "store",
    COLX["c"],
    row(27),
    "13. Evidence rows",
    ["cov_dps_evidence (DPS DB)", "page, pageSize, boxes, quote,", "section, sha256 -> evidenceId"],
    "bridge.save_evidence()",
)
box(
    "dpsapi",
    "step",
    COLX["e"],
    row(27),
    "DPS API for View button",
    ["GET /dps/v1/covenant-evidence/{id}", "UI opens PDF, highlights in yellow"],
    "service/api.py",
)
edge("group", "evid")
edge("evid", "dpsapi", "read by UI", "side")
box(
    "login",
    "cts",
    COLX["c"],
    row(28),
    "14. Login if needed",
    ["POST /api/v1/auth/login", "again when token < 2 min left", "and once on 401"],
    "bridge.CtsApi._bearer()",
)
box(
    "post",
    "cts",
    COLX["c"],
    row(29),
    "15. POST batches of 50",
    ["/document-jobs/{jobId}/", "intermediate-covenants", "snapshotJson = {evidenceId, ...}"],
    "bridge._carry()",
)
box("retry", "error", COLX["a"], row(29), "CTS down: retry", ["5xx / network: 10, 20, 40 s", "then ERROR"])
box("refused", "error", COLX["e"], row(29), "ERROR", ["CTS refused: 400, 404, 422"])
box(
    "done",
    "done",
    COLX["c"],
    row(30),
    "COMPLETED",
    ["only after every batch is saved", "error_message: empty or reasons"],
)
edge("evid", "login")
edge("login", "post")
edge("post", "retry", "5xx", "error")
edge("post", "refused", "4xx", "error")
edge("post", "done", "200")

PANELS = [
    (
        "AI calls: what is sent (Azure OpenAI, gpt-6.1-sol)",
        [
            "T5 packs: ~30 sentences + defined terms + ledger ids; system prompt 6.6k chars (72 metric codes), cached",
            "T7 residual: only unexplained sentences",
            "S4 scan: page images, 2 per call, read twice (2 readers)",
            "S4b scan: masked OCR text of held pages, one call",
            "C4 certificate: whole tagged text (image pages OCR'd first), one call; no approved list (DPS only extracts)",
            "F3 statements: statement pages only, one call",
            "Never: the whole agreement file; never values typed by the AI (DPS copies them from the page)",
            "Settings: JSON answers, fixed seed, max 8000 output tokens, 48 parallel, hedge 40 s",
        ],
    ),
    (
        "Libraries and models: who calls them",
        [
            "pypdfium2 (DPS direct): T1 text, S1 images, page kind, C2 tables, page sizes, PDF opens check",
            "RapidOCR + ONNX Runtime (DPS direct): S2 OCR, redline check, certificate OCR; PP-OCRv6 det/rec SMALL + cls, one pass",
            "Parser V1 (ctsdps 0.2.0rc1, frozen): DOCX/XLSX/CSV first reading, and P1-P5 for the check",
            "Inside Parser V1: pypdfium2, RapidOCR + OpenVINO flow D (TINY then SMALL, 200-300 DPI), camelot, lxml, csv",
            "Same 5 model files in models/ (same sha256); no local AI model",
            "Stores: cov_dps_job, cov_dps_fact, cov_dps_evidence in work/engine.db; bridge.db; bridge-sent/",
        ],
    ),
    (
        "When Parser V1 does NOT check (step 10 skipped)",
        [
            "extraction incomplete (failed AI call, unread page, unknown certificate test date)",
            "redline amendment stopped (Semtech, Talen today)",
            "held by the route check; stopped by steps 2-5 (ERROR); resent from cache (step 6)",
            "then every item goes to CTS as 'needs check'",
        ],
    ),
    (
        "R1-R4 in plain words (example: NV5 p90 'not more than twenty-five percent (25%)', value 25)",
        [
            "R1 Right file, fully read? Parser V1 read exactly this file (same sha256), every page. NV5: yes, 151 pages",
            "R2 Sentence on its page? 85 of every 100 quote words in Parser V1's text of that page, same order. NV5: found on p90",
            "R3 Numbers on the page? every digit of the quote there; catches 35 read for 25. NV5: '25' found; its line box = highlight",
            "R4 Meaning matches? stored 25 = number cited; 'not more than' = <=; currency agrees. NV5: <= 25, yes",
            "All yes: checked. Any no: saved anyway, marked 'needs check' with the reason; a person confirms it in CTS",
        ],
    ),
    (
        "What the CTS user sees (cov_document_job)",
        [
            "PENDING: waiting | IN_PROGRESS: 'Processing: 10% ... 20% ... 40% ... 70% ... 90%' (heartbeat every 30 s)",
            "COMPLETED, empty message: every critical covenant confirmed by Parser V1",
            "COMPLETED + 'N items saved; items marked needs check must be confirmed: <reasons>'",
            "COMPLETED + 'DPS could not finish every check' (no Parser V1 check) | COMPLETED 'No covenants found ...'",
            "ERROR + one sentence: unknown type, file missing / changed / locked, CTS refused (4xx), CTS down after 3 retries, 3 engine failures",
        ],
    ),
    (
        "Tokens per AI step (today's 18 jobs, list price)",
        [
            "T5 pack calls: 198 calls, 684k in (486k cached), 258k out, $3.02 (82%)",
            "S4 scan images: 20 calls, 84k in, 31k out, $0.48 (13%) | C4 certificate: 3 calls, $0.10 | F3 statements: 4 calls, $0.07",
            "T7 residual: 10 calls, $0.04 (but 5-13 s added after the packs) | S4b masked text: 1 call",
            "Per document: NV5 agreement $1.61, AED 440m $0.78, First Capital scan $0.49, NatWest DOCX $0.23, certificates < $0.07",
        ],
    ),
    (
        "Today's full run (Phoenix, 18 jobs)",
        [
            "236 AI calls; 842k input tokens (60% cached), 299k output; $3.71 at list price",
            "T5 pack calls: 82% of the cost; output tokens: 81% of the cost",
            "1,613 facts; 1,447 confirmed by Parser V1 (R1-R4); 133 open by DPS gates; 4 not in Parser V1",
            "slowest step on scans: Parser V1 flow D (Ceylon 128 s of 143 s)",
        ],
    ),
]


# ---------------- drawing ----------------
def anchor(b, side):
    x, y, w, h = b["x"], b["y"], b["w"], b["h"]
    return {"top": (x + w / 2, y), "bottom": (x + w / 2, y + h), "left": (x, y + h / 2), "right": (x + w, y + h / 2)}[
        side
    ]


def path(a, b, side_hint):
    A, B = BOXES[a], BOXES[b]
    ay, by = A["y"], B["y"]
    right = B["x"] > A["x"]
    if side_hint == "bus":  # bottom, across in the gap above the target, down
        (x1, y1), (x2, y2) = anchor(A, "bottom"), anchor(B, "top")
        mid = y2 - 22
        return [(x1, y1), (x1, mid), (x2, mid), (x2, y2)]
    if side_hint == "sidedown":  # out of the side, across, down into the top
        x1, y1 = anchor(A, "right" if right else "left")
        x2, y2 = anchor(B, "top")
        return [(x1, y1), (x2, y1), (x2, y2)]
    if side_hint == "sideup":  # out of the side, across, up into the bottom
        x1, y1 = anchor(A, "right" if right else "left")
        x2, y2 = anchor(B, "bottom")
        return [(x1, y1), (x2, y1), (x2, y2)]
    if isinstance(side_hint, tuple) and side_hint[0] == "downside":  # down its own column, into the target's side
        x1, y1 = anchor(A, "bottom")
        tx, ty = anchor(B, "right" if A["x"] > B["x"] else "left")
        ty += side_hint[1]
        return [(x1, y1), (x1, ty), (tx, ty)]
    if side_hint == "h" or (abs(ay - by) < 5):  # same row: side to side
        if B["x"] > A["x"]:
            (x1, y1), (x2, y2) = anchor(A, "right"), anchor(B, "left")
        else:
            (x1, y1), (x2, y2) = anchor(A, "left"), anchor(B, "right")
        return [(x1, y1), (x2, y2)]
    if by < ay:  # going up (a return): leave from the side
        (x1, y1), (x2, y2) = anchor(A, "right" if B["x"] >= A["x"] else "left"), anchor(B, "bottom")
        return [(x1, y1), (x2, y1), (x2, y2)]
    (x1, y1), (x2, y2) = anchor(A, "bottom"), anchor(B, "top")
    if abs(x1 - x2) < 2:
        return [(x1, y1), (x2, y2)]
    if by - (ay + A["h"]) > 60 and abs(B["x"] - A["x"]) > 10:  # far below and sideways: leave from the side
        sx, sy = anchor(A, "right" if B["x"] > A["x"] else "left")
        return [(sx, sy), (x2, sy), (x2, y2)]
    mid = y1 + 16
    return [(x1, y1), (x1, mid), (x2, mid), (x2, y2)]


COLORS = {"main": "#2f8f73", "side": "#6b7280", "error": "#c2415d"}


def svg() -> str:
    width = max(PANEL_X + 1080, max(b["x"] + b["w"] for b in BOXES.values()) + 40)
    height = max(b["y"] + b["h"] for b in BOXES.values()) + 80
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        'font-family="Segoe UI, Arial, sans-serif">',
        "<defs>"
        + "".join(
            f'<marker id="m-{k}" markerWidth="10" markerHeight="8" refX="9" refY="4" orient="auto">'
            f'<path d="M0,0 L10,4 L0,8 z" fill="{c}"/></marker>'
            for k, c in COLORS.items()
        )
        + "</defs>",
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        '<text x="40" y="52" font-size="30" font-weight="700" fill="#111827">DPS V2: the complete flow of one '
        "document, from the CTS job row to COMPLETED / ERROR</text>",
        '<text x="40" y="82" font-size="15" fill="#4b5563">Every box: what happens, the rule, the library, the code '
        "(src/dps/...). Yellow = an AI call to Azure OpenAI. Blue = Parser Version One. Red = a check or an "
        "error exit. Green = an end state. Built from the code, 10 Dec 2026.</text>",
    ]
    sections = [
        (row(0) - 110, "B. Route check and the four workflows (engine, no AI)"),
        (row(2) - 52, "C. Inside each workflow: text lane (T), scan lane (S), certificate (C), statements (F)"),
        (row(15) - 52, "D. Result: completeness, Parser V1 second reading (P), the four questions (R), save to CTS"),
    ]
    out.append(
        f'<text x="40" y="{A_Y - 12}" font-size="17" font-weight="700" fill="#374151">A. CTS and the DPS '
        "bridge: checks before the engine (no AI)</text>"
    )
    for y, t in sections:
        out.append(
            f'<line x1="30" y1="{y - 22}" x2="{width - 30}" y2="{y - 22}" stroke="#d1d5db" stroke-dasharray="6 6"/>'
        )
        out.append(f'<text x="40" y="{y}" font-size="17" font-weight="700" fill="#374151">{html.escape(t)}</text>')
    for a, b, label, kind, side in EDGES:
        pts = path(a, b, side)
        c = COLORS[kind]
        d = "M" + " L".join(f"{x:.0f},{y:.0f}" for x, y in pts)
        dash = ' stroke-dasharray="7 5"' if kind == "error" else ""
        out.append(f'<path d="{d}" fill="none" stroke="{c}" stroke-width="2"{dash} marker-end="url(#m-{kind})"/>')
        if label:
            seg = len(pts) - 2 if side == "bus" else 0
            (x1, y1), (x2, y2) = pts[seg], pts[seg + 1]
            lx, ly = (x1 + x2) / 2, (y1 + y2) / 2
            tw = 7 * len(label) + 10
            out.append(
                f'<rect x="{lx - tw / 2:.0f}" y="{ly - 10:.0f}" width="{tw}" height="18" rx="9" fill="#ffffff" '
                f'stroke="{c}"/><text x="{lx:.0f}" y="{ly + 3:.0f}" font-size="11" text-anchor="middle" '
                f'fill="{c}">{html.escape(label)}</text>'
            )
    for b in BOXES.values():
        fill, stroke, tc = STYLE[b["kind"]]
        x, y, w, h = b["x"], b["y"], b["w"], b["h"]
        out.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="{fill}" stroke="{stroke}" stroke-width="1.6"/>'
        )
        out.append(
            f'<text x="{x + 10}" y="{y + 20}" font-size="14" font-weight="700" fill="{tc}">{html.escape(b["title"])}</text>'
        )
        for i, line in enumerate(b["lines"][:4]):
            out.append(
                f'<text x="{x + 10}" y="{y + 38 + i * 15}" font-size="11.5" fill="#1f2937">{html.escape(line)}</text>'
            )
        if b["code"]:
            out.append(
                f'<text x="{x + w - 8}" y="{y + h - 6}" font-size="10" text-anchor="end" fill="#6b7280" '
                f'font-family="Consolas, monospace">{html.escape(b["code"])}</text>'
            )
    py = row(1)
    for title, items in PANELS:
        lines = []
        for it in items:  # wrap at ~125 characters
            words, cur = it.split(), ""
            for wd in words:
                if len(cur) + len(wd) > 120:
                    lines.append(cur)
                    cur = "   " + wd
                else:
                    cur = f"{cur} {wd}".strip() if cur else "• " + wd
            lines.append(cur)
        h = 46 + 19 * len(lines)
        out.append(f'<rect x="{PANEL_X}" y="{py}" width="1040" height="{h}" rx="10" fill="#f9fafb" stroke="#d1d5db"/>')
        out.append(
            f'<text x="{PANEL_X + 16}" y="{py + 28}" font-size="16" font-weight="700" fill="#111827">'
            f"{html.escape(title)}</text>"
        )
        for i, ln in enumerate(lines):
            out.append(
                f'<text x="{PANEL_X + 16}" y="{py + 52 + i * 19}" font-size="13" fill="#1f2937">{html.escape(ln)}</text>'
            )
        py += h + 24
    out.append("</svg>")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--png", action="store_true")
    a = ap.parse_args()
    s = svg()
    OUT.with_suffix(".svg").write_text(s, encoding="utf-8")
    OUT.with_suffix(".html").write_text(
        "<!doctype html><meta charset='utf-8'><title>DPS V2 full flow</title>"
        "<style>body{margin:0;background:#fff}svg{display:block;max-width:none}</style>" + s,
        encoding="utf-8",
    )
    if a.png:
        w = int(s.split('width="', 1)[1].split('"', 1)[0])
        h = int(s.split('height="', 1)[1].split('"', 1)[0])
        chrome = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
        subprocess.run([chrome, "--headless=new", "--disable-gpu", "--hide-scrollbars", f"--window-size={w},{h}",
                        f"--screenshot={OUT.with_suffix('.png')}", OUT.with_suffix(".html").as_uri()],
                       check=False, capture_output=True)  # fmt: skip
    print(OUT.with_suffix(".svg"), len(BOXES), "boxes", len(EDGES), "arrows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
