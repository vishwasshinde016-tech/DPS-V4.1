"""Reconciliation with Parser Version One (udr.v2) — Part 7.0 / D-reconcile.

The fast pass gives provisional results quickly. The parser then reads the same immutable file, and every fact's
evidence is checked against the parser's output:

1. Binding: the parse run must name the job's document_version_id and the same source SHA-256, and be COMPLETED.
2. Coverage: every page of the file must be published by the parser; missing or failed pages are listed.
3. Evidence: each fact's quote must be found in the parser's words on its page (or the next/previous page, for a
   quote that runs over a page break); its threshold or value digits must be there too. The matched lines give
   the fact its parser locator (bbox).
4. Gate: a job is approvable only when the parse is bound and complete and no CRITICAL fact (a threshold, a
   change, an observation) is unresolved. Everything unresolved stays visible with its reason.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

from dps.observability import tracing

log = logging.getLogger(__name__)

# reasons that hold a reconciled critical fact for a checker: its unit scale is unresolved or contradicted, or a
# certificate figure disagrees with its own printed workings
REVIEW_BLOCKING = (
    "SCALE_UNRESOLVED",
    "SCALE_CONFLICT",
    "SCALE_DISAGREES",
    "CERT_RECOMPUTE_MISMATCH",
    "SECTION_ID_UNVERIFIED",
    "EFFECTIVE_DATE_UNKNOWN",
    "AMENDMENT_EXTRACTED_BY_MODEL",
    "AMENDMENT_TEXT_TRUNCATED",
    "AMENDMENT_OPS_NOT_READ",
    "AMENDMENT_OPS_PARTIAL",
)

# The authoritative parser: the frozen Version One release (ctsdps 0.2.0rc1), shipped in this build as src/ctsdps
# (byte-exact from the released wheel, SHA-256 15595dc4...). Its identity is checked before every run (code hash of
# its files) and after it (the run's own provenance), and a job is never approvable when either differs.
#
# Where it lives: DPS_PARSER_HOME (the folder that holds ctsdps/) and DPS_PARSER_MODELS (its OCR model files). When
# a variable is unset, the copy in this build is used (src/ and models/ next to it) if it exists; anywhere else an
# unset variable is a configuration error, never a silent wrong path. scripts/check_deploy.py --production requires
# both variables to be set.
_BUILD = Path(__file__).resolve().parents[3]  # the build folder: src/dps/rules/reconcile.py -> <build>
DEV_FALLBACK_PARSER_HOME = _BUILD / "src"
DEV_FALLBACK_PARSER_MODELS = _BUILD / "models"
# the files the parser's OCR flow loads from the models folder (ctsdps/parsing/pdf/flowd.py)
EXPECTED_MODEL_FILES = (
    "PP-OCRv6_det_tiny.onnx",
    "PP-OCRv6_det_small.onnx",
    "PP-OCRv6_rec_tiny.onnx",
    "PP-OCRv6_rec_small.onnx",
    "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
)


class ParserConfigError(RuntimeError):
    """The parser or its models folder is not configured on this server."""


def _configured(var: str, dev_fallback: Path, what: str) -> Path:
    v = os.environ.get(var)
    if v:
        return Path(v).resolve()
    if dev_fallback.is_dir():
        return dev_fallback.resolve()
    raise ParserConfigError(
        f"{var} is not set: set it to the {what} on this server (scripts/check_deploy.py verifies it)"
    )


def parser_home() -> Path:
    """The installed Parser Version One folder (read at call time)."""
    return _configured("DPS_PARSER_HOME", DEV_FALLBACK_PARSER_HOME, "folder the ctsdps 0.2.0rc1 wheel is installed in")


def parser_models() -> Path:
    """The parser's OCR models folder (read at call time)."""
    return _configured("DPS_PARSER_MODELS", DEV_FALLBACK_PARSER_MODELS, "parser's OCR models folder")


def _or_none(f):
    try:
        return f()
    except ParserConfigError:
        return None


# import-time values for scripts and tests that read them; the engine itself calls parser_home() / parser_models()
PARSER_HOME = _or_none(parser_home)
PARSER_MODELS = _or_none(parser_models)
EXPECTED_PARSER = {
    "ctsdps": "0.2.0rc1",
    "code_sha256": "57372c217c2d66b293488d05d72655eb87806365a6a58a92c89ca0015e3a1e28",
    "schema_version": "udr.v2",
}
_HOME_SHA: dict[str, str] = {}


def code_sha256_of(home: Path) -> str:
    """The parser's own code-hash rule (ctsdps.parsing.router.code_sha256) over the files installed in `home`."""
    import hashlib

    root, h = Path(home) / "ctsdps", hashlib.sha256()
    for f in sorted(root.rglob("*.py")):
        h.update(f.relative_to(root).as_posix().encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()


def installed_code_sha256() -> str:
    """code_sha256_of the configured parser home, computed once per home per process."""
    home = str(parser_home())
    if home not in _HOME_SHA:
        _HOME_SHA[home] = code_sha256_of(Path(home))
    return _HOME_SHA[home]


def active_parser_id() -> str:
    """Identifier of the currently configured parser engine for single-flight / cache keying."""
    from dps.parsing import hybrid_parser

    if hybrid_parser.engine_mode() == "v3_hybrid" and not hybrid_parser.frozen_enforced():
        return f"v3_hybrid:{hybrid_parser.code_sha256()}"
    return EXPECTED_PARSER["code_sha256"]


def parser_identity(folder: Path) -> tuple[dict, list[str]]:
    """What the run says it is (provenance.json, manifest.json) and every way it differs from the configured parser."""
    from dps.parsing import hybrid_parser

    prov = json.loads((folder / "provenance.json").read_text(encoding="utf-8"))
    man = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    got = {
        "ctsdps": prov.get("ctsdps"),
        "code_sha256": prov.get("code_sha256"),
        "schema_version": man.get("schema_version"),
    }
    if (
        prov.get("engine") == "v3_hybrid"
        and hybrid_parser.engine_mode() == "v3_hybrid"
        and not hybrid_parser.frozen_enforced()
    ):
        expected = {**EXPECTED_PARSER, "ctsdps": "0.2.0rc1+v3_hybrid", "code_sha256": hybrid_parser.code_sha256()}
    else:
        expected = EXPECTED_PARSER
    bad = [f"PARSER_IDENTITY_MISMATCH:{k}={got[k]}" for k, v in expected.items() if got[k] != v]
    return {**got, "models": prov.get("flow_d_models_sha256")}, bad


_W = re.compile(r"[a-z0-9]+(?:[.,][0-9]+)*")
_DIG = re.compile(r"\d+(?:\.\d+)?")
_BOX = re.compile(r"evidence box \[([\d.,\s]+)\]")
MATCH_MIN = 0.85  # share of the quote's words found in order in the parser text


def run_parser(
    pdf: str, document_version_id: str, out_root: Path, timeout_s: int | None = None, cancel=None
) -> tuple[Path | None, str]:
    """Parser Version One; with tracing on, one TOOL span (its own process, so no spans inside it).
    timeout_s None: the warm pool's page-based limit (parser_pool.default_timeout), or 1800 s on the cold path.
    cancel (a threading.Event): the warm pool kills the daemon parsing this document when it is set."""
    attrs = {"dps.pdf": pdf, "dps.document_version_id": document_version_id, "dps.timeout_s": timeout_s or 0}
    with tracing.span("Parser V1 (ctsdps) parse", "TOOL", attrs) as s:
        t0 = time.perf_counter()
        log.info("Parser V1: %s", "frozen parser (ctsdps 0.2.0rc1) reads the document in its own process, so DPS "
                                   "can check every fact against an independent text layer")  # fmt: skip
        folder, err = _run_parser(pdf, document_version_id, out_root, timeout_s, cancel)
        log.info("Parser V1: %s", f"finished in {time.perf_counter() - t0:.1f} s"
                                   + (f" with a problem: {err}" if err else ""))  # fmt: skip
        tracing.set_attrs(s, {"dps.parse_folder": str(folder) if folder else None, "dps.parse_error": err or None})
        tracing.set_io(s, output={"folder": str(folder) if folder else None, "error": err or None})
        return folder, err


def _run_parser(
    pdf: str, document_version_id: str, out_root: Path, timeout_s: int | None = None, cancel=None
) -> tuple[Path | None, str]:
    """Parser Version One in its own process (a crash or hang never takes the worker down).
    DPS_PARSER_ENGINE=v3_hybrid routes to the post-freeze adapter ONLY when DPS_ENFORCE_FROZEN_PARSER=false."""
    from dps.parsing import hybrid_parser

    if hybrid_parser.engine_mode() == "v3_hybrid":
        if hybrid_parser.frozen_enforced():
            return None, "PARSER_FROZEN_ENFORCED:set DPS_ENFORCE_FROZEN_PARSER=false to run v3_hybrid"
        if Path(pdf).suffix.lower() == ".pdf":
            return hybrid_parser.parse_pdf(pdf, document_version_id, out_root, cancel=cancel)
    try:
        home, models = parser_home(), parser_models()
    except ParserConfigError as e:
        return None, f"PARSER_NOT_CONFIGURED:{e}"
    if (os.environ.get("DPS_PARSER_DAEMON_ENABLED") or "true").strip().lower() not in ("0", "false", "no", "off"):
        from dps.parsing import parser_pool  # imported here: it imports this module

        return parser_pool.get_pool().parse(pdf, document_version_id, out_root, timeout_s, cancel)
    timeout_s = timeout_s or 1800
    if installed_code_sha256() != EXPECTED_PARSER["code_sha256"]:
        return None, f"PARSER_IDENTITY_MISMATCH:installed code_sha256={installed_code_sha256()}"
    out_root = Path(out_root)
    out_root.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, CTSDPS_DERIVED_ROOT=str(out_root), CTSDPS_MODELS_DIR=str(models), PYTHONIOENCODING="utf-8")
    # -I: no PYTHONPATH, no user site, no script folder; ctsdps is imported only from the pinned folder
    code = (
        f"import sys; sys.path.insert(0, {str(home)!r}); from ctsdps.cli import main; "
        f"sys.exit(main(['parse', {pdf!r}, '--tenant', 'dps', '--doc-version-id', {document_version_id!r}]))"
    )
    try:
        p = subprocess.run(
            [sys.executable, "-I", "-c", code],
            env=env,
            cwd=out_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired:
        return None, f"PARSE_TIMEOUT:{timeout_s}s"
    if p.returncode != 0:
        return None, f"PARSE_FAILED:rc={p.returncode}:{(p.stderr or p.stdout)[-300:]}"
    try:
        return Path(json.loads(p.stdout[p.stdout.index("{") :])["folder"]), ""
    except (ValueError, KeyError):
        return None, f"PARSE_OUTPUT_UNREADABLE:{p.stdout[-200:]}"


def subset_pdf(src: str, keep: list[int], dest: Path) -> Path:
    """A copy of only the pages `keep` (1-based, in order). Pages are copied whole, so a box on page k of the copy
    is the same box on page keep[k-1] of the original."""
    import pypdfium2 as pdfium

    from dps.parsing.pdf_lock import PDFIUM_LOCK

    dest.parent.mkdir(parents=True, exist_ok=True)
    with PDFIUM_LOCK:
        s = pdfium.PdfDocument(src)
        d = pdfium.PdfDocument.new()
        try:
            d.import_pages(s, [n - 1 for n in keep])
            d.save(str(dest))
        finally:
            d.close()
            s.close()
    return dest


def _words(text: str) -> list[str]:
    return _W.findall((text or "").lower().replace("’", "'"))


@dataclass
class PageWords:
    words: list[str] = field(default_factory=list)
    boxes: list[list[float] | None] = field(default_factory=list)  # one per word: its line's bbox
    status: str = "PASSED"
    reasons: list[str] = field(default_factory=list)
    table_words: set[str] = field(default_factory=set)  # parser reads tables cell by cell, in its own order
    table_rows: list[tuple[str, list[str]]] = field(default_factory=list)  # (table status, normalised cells)
    compact: str = ""  # the page's parser text with every space removed (letter-spaced pages)
    text: str = ""  # the page's parser text as printed (quotes and symbols kept: currency definitions)
    furniture: set[str] = field(default_factory=set)  # page numbers the layout identifies (margin, centred)
    flagged: list[list[float]] = field(default_factory=list)  # evidence boxes the parser itself put in review


def parse_units(folder: Path) -> list:
    """The parse run's units in the parser's order (the pinned reader, as load_parse uses it)."""
    home = str(parser_home())
    if home not in sys.path:
        sys.path.insert(0, home)
    from ctsdps.udr.store import ParseRunReader

    return list(ParseRunReader(folder).iter_units())


def parse_tables(folder: Path) -> list:
    """The parse run's udr.v2 Table objects (rows, structure_score, locator.page), for the certificate table reader's
    tier 1 (spec 7.4)."""
    home = str(parser_home())
    if home not in sys.path:
        sys.path.insert(0, home)
    from ctsdps.udr.store import ParseRunReader

    return list(ParseRunReader(folder).iter_tables())


def load_parse(folder: Path) -> tuple[object, dict[int, PageWords]]:
    home = parser_home()
    if str(home) not in sys.path:
        sys.path.insert(0, str(home))
    import ctsdps
    from ctsdps.udr.store import ParseRunReader

    if Path(ctsdps.__file__).resolve().parent != (home / "ctsdps").resolve():
        raise RuntimeError(f"UDR reader resolved to {ctsdps.__file__}, not the pinned parser {home}")

    from dps.extraction.fast_pass import csv_cells

    pw_cls = PageWords
    r = ParseRunReader(folder)
    pages: dict[int, PageWords] = {}
    unit_seq: dict[str, int] = {}
    for seq, u in enumerate(r.iter_units(), 1):
        page_unit = u.unit_type == "page" or u.unit_id.startswith("PAGE-")
        # Stage 3: a DOCX section, XLSX sheet or CSV record batch is numbered by its order, as fast_pass.units does
        index = u.index if page_unit else seq
        unit_seq[u.unit_id] = index
        pw = pw_cls(status=u.status, reasons=list(u.review_reasons))
        cells = csv_cells if u.unit_type == "record_batch" else str  # CSV fields as DPS's page text has them
        for reason in u.review_reasons:
            for m in _BOX.finditer(reason):
                pw.flagged.append([float(x) for x in m.group(1).split(",")])
        block_texts: list[str] = []
        for b in u.blocks:
            bt = b.text or ""
            label = (getattr(b, "label", None) or "").strip()
            if label and re.search(r"[0-9A-Za-z]", label):  # Word numbering ("1.1", "(a)") as fast_pass.units emits
                bt = f"{label} {bt.lstrip()}"
            block_texts.append(bt)
            for w in _words(cells(bt)):
                pw.words.append(w)
                pw.boxes.append(b.locator.bbox)
        if not u.blocks and u.text:  # a page with text but no line blocks
            for w in _words(cells(u.text)):
                pw.words.append(w)
                pw.boxes.append(None)
        w, h = (u.width or 612.0), (u.height or 792.0)
        for b in u.blocks:  # a page number: digits only, centred, in the top or bottom margin of the page
            bb, t = b.locator.bbox, b.text.strip().strip("-").strip()
            if bb and re.fullmatch(r"\d{1,4}", t):
                centred = 0.35 * w <= (bb[0] + bb[2]) / 2 <= 0.65 * w
                if centred and (bb[1] >= 0.84 * h or bb[3] <= 0.10 * h):
                    pw.furniture.add(t)
        pw.text = cells(" ".join(block_texts) or u.text or "")
        pw.compact = re.sub(r"\s+", "", pw.text)
        pages[index] = pw
    for t in r.iter_tables():  # table cells also count as page text (their box is the table's)
        t_idx = (
            t.locator.page
            or unit_seq.get(getattr(t, "unit_id", None) or "")
            or unit_seq.get(getattr(t.locator, "unit_id", None) or "")
            or 0
        )
        pw = pages.setdefault(t_idx, PageWords())
        for row in t.rows:
            pw.table_rows.append((t.status, [" ".join(c.split()) for c in row]))
            for w in _words(" ".join(row)):
                pw.words.append(w)
                pw.boxes.append(t.locator.bbox)
                pw.table_words.add(w)
    return r.manifest, pages


def _find(quote_words: list[str], pw: PageWords) -> tuple[float, float, list[float] | None, set[str]]:
    """(share of the quote's words matched in order, share present anywhere on the page, union box of the matched
    lines, the page words in the matched span plus the page's table words)."""
    if not quote_words or not pw.words:
        return 0.0, 0.0, None, set()
    sm = SequenceMatcher(None, pw.words, quote_words, autojunk=False)
    idx = [b.a + k for b in sm.get_matching_blocks() for k in range(b.size)]
    page_words = set(pw.words)
    bag = sum(w in page_words for w in quote_words) / len(quote_words)
    if not idx:
        return 0.0, bag, None, set(pw.table_words)
    # the box comes from runs of 3+ consecutive matched words only: a stray "the" elsewhere on the page must not
    # stretch the evidence box over an unrelated table the parser flagged
    run = [b.a + k for b in sm.get_matching_blocks() if b.size >= 3 for k in range(b.size)] or idx
    boxes = [pw.boxes[i] for i in run if pw.boxes[i]]
    box = (
        [min(x[0] for x in boxes), min(x[1] for x in boxes), max(x[2] for x in boxes), max(x[3] for x in boxes)]
        if boxes
        else None
    )
    span = set(pw.words[max(0, min(idx) - 10) : max(idx) + 11]) | pw.table_words
    return len(idx) / len(quote_words), bag, box, span


def _join(a: PageWords, b: PageWords) -> PageWords:
    return PageWords(
        a.words + b.words,
        a.boxes + [None] * len(b.words),
        a.status,
        a.reasons + b.reasons,
        a.table_words | b.table_words,
        a.flagged,
    )


def _overlaps(a: list[float] | None, b: list[float]) -> bool:
    return bool(a) and a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


_COMPATIBLE = {  # stored unit -> tag kinds that can support it
    "PERCENT": {"PERCENT"},
    "BPS": {"BPS", "NUMBER"},
    "RATIO": {"RATIO", "TIMES", "NUMBER"},
    "DAYS": {"DAYS", "NUMBER"},
}
_SCALE_FACTOR = {"UNITS": 1, "THOUSANDS": 10**3, "LAKHS": 10**5, "MILLIONS": 10**6, "CRORES": 10**7, "BILLIONS": 10**9}


def _reason(f: dict, prefix: str) -> str | None:
    try:
        reasons = json.loads(f.get("reasons_json") or "[]")
    except ValueError:  # written before whole-item trimming: unreadable, so the reference counts as missing
        reasons = []
    for r in reasons:
        if r.startswith(prefix):
            return r[len(prefix) :]
    return None


def _dec(v):
    from decimal import Decimal, InvalidOperation

    try:
        return None if v is None else Decimal(str(v))
    except InvalidOperation:
        return None


def _plain(d) -> str:
    return format(d.normalize(), "f")  # 50, not 5E+1


def _fits(f: dict, tag, defs: dict | None = None) -> bool:
    """The cited number can support the stored value: same kind of quantity and, for amounts, the same currency.
    An ambiguous currency ("$", "Rs.") the document does not settle can fit any currency it allows; the value
    check then holds it (VALUE_CURRENCY_AMBIGUOUS)."""
    from dps.values import numbers

    unit = (f.get("unit") or "").upper()
    kinds = _COMPATIBLE.get(unit)
    if kinds is not None:
        return tag.kind in kinds
    if tag.kind in ("AMOUNT", "WORDS"):
        raw_cur = numbers.amount_currency(tag.raw, tag.kind)
        cur, _ = numbers.settle_currency(raw_cur, f.get("quote", ""), defs)
        want = (f.get("currency") or "").upper()
        if cur is None and raw_cur and raw_cur.startswith("AMBIGUOUS:"):
            return not want or want in numbers.AMBIGUOUS.get(raw_cur.split(":", 1)[1], set())
        return not (cur and want and cur.upper() != want)
    return tag.kind in ("NUMBER", "TIMES", "RATIO", "PERCENT", "DAYS") or not unit


def _containing_amount(quote: str, raw: str):
    """The amount tag of the whole quote that contains the cited text, when EVERY occurrence of the cited text is
    only part of a larger amount (AGR-007 5.3: "50" in "INR 50 Crores"). A number that also stands on its own in the
    quote ("360 days" beside "AED18,360,000") is a genuine citation of that number."""
    from dps.values import numbers

    spots = [m.start() for m in re.finditer(r"(?<![\d.,])" + re.escape(raw) + r"(?![\d])", quote)] or [
        m.start() for m in re.finditer(re.escape(raw), quote)
    ]
    amounts = [t for t in numbers.tag_sentence("q", quote, [0]) if t.kind in ("AMOUNT", "WORDS") and t.raw != raw]
    inside = [[t for t in amounts if t.start <= p and p + len(raw) <= t.end] for p in spots]
    if not spots or not all(inside):
        return None
    return max((t for ts in inside for t in ts), key=lambda t: t.end - t.start)


def _value_neighbourhood(f: dict, furniture: set[str]) -> str | None:
    """The cited value with the words printed just before it, spaces removed ("exceed$15,000,000"): it must be in
    the parser text as one run, so a neighbouring number or a different occurrence cannot stand in for it."""
    raw = _reason(f, "VALUE_TAG:")
    if not raw:
        return None
    raw = raw.split(":", 1)[1]
    q = f.get("quote") or ""
    k = q.find(raw)
    if k < 0:
        return None
    before = [w for w in re.findall(r"\S+", q[:k]) if w.strip("(),.;:") not in furniture][-2:]
    return re.sub(r"\s+", "", "".join(before) + raw)


def _currency_reasons(f: dict, kind: str, raw: str, defs: dict | None) -> list[str]:
    """An amount is only the cited value in its own currency. A bare "$", "Rs." or "Rupees" is settled only by the
    document's definition or a specific code in the same quote; otherwise the fact is held, never assumed."""
    from dps.values import numbers

    raw_cur = numbers.amount_currency(raw, kind)
    cur, _ = numbers.settle_currency(raw_cur, f.get("quote", ""), defs)
    want = (f.get("currency") or "").upper()
    if raw_cur and raw_cur.startswith("AMBIGUOUS:") and cur is None:
        return [f"VALUE_CURRENCY_AMBIGUOUS:{raw_cur.split(':', 1)[1]}|fact:{want or '-'}"]
    if cur and not want:
        return [f"VALUE_CURRENCY_MISSING:{cur}"]
    if cur and want != cur.upper():
        return [f"VALUE_CURRENCY_MISMATCH:{want}!={cur}"]
    return []


def value_reasons(f: dict, seen_digits: set[str], defs: dict | None = None) -> list[str]:
    """The stored number must be the number the evidence cites (review: 0.25% cited, 0.35 stored was accepted).
    Obligation / change facts: the cited tag (VALUE_TAG) re-parses to the stored value with the existing normaliser,
    is in the quote and in the parser text; without a tag reference, exactly one kind of number in the quote must
    equal it. Statement values: the cited cells times the page scale give the stored value. The operator must be
    supported by the wording. Derived ratios are checked separately (formula and inputs)."""
    from dps.rules import governs
    from dps.rules.gates import _OP_PHRASES
    from dps.values import numbers

    stored = _dec(f.get("num_value"))
    if stored is None or f.get("quote", "").startswith("derived:"):
        return []
    why = []
    op = f.get("operator")
    # a threshold stated by its inverse carries its governing text as a linked source (inverse.py); that link is
    # checked against the parse in reconcile(), so here the operator is accepted only when the link names this op
    implied = (_reason(f, "OPERATOR_FROM:") or "").rsplit(":", 1)[-1]
    linked = _reason(f, "LINKED_SOURCE:") is not None
    tagged = _reason(f, "VALUE_TAG:")
    raw = tagged.split(":", 1)[1] if tagged else None
    q = f.get("quote") or ""
    spots = [m.start() for m in re.finditer(re.escape(raw), q)] if raw and op in ("<=", ">=", "<", ">") else []
    if linked and implied == op:
        pass  # the governing lead-in or exemption is a linked source, checked in the parse by reconcile()
    elif spots:  # SIM-001: the comparison that governs the cited value, at one of its places in the quote
        checks = [governs.check(q, k, k + len(raw), op) for k in spots]
        if all(checks):
            why += [f"OPERATOR_NOT_IN_TEXT:{op}", *checks[0]]
    elif op in _OP_PHRASES and not _OP_PHRASES[op].search(q):
        why.append(f"OPERATOR_NOT_IN_TEXT:{op}")
    if not op and f.get("fact_kind", "obligation") == "obligation":
        why.append("OPERATOR_MISSING")  # an obligation's number without a comparison cannot be tested
    if tagged and tagged.startswith("NUMBER:") and raw:
        places = [m.start() for m in re.finditer(rf"(?<![\d.]){re.escape(raw)}(?![\d.])", q)]
        if places and all(governs.part_of_date_or_time(q, k, k + len(raw)) for k in places):
            why.append("VALUE_IS_PART_OF_DATE_OR_TIME")  # "= 31" from "31 December", "11" from "11:00 a.m."
    if f.get("fact_kind") == "observation":
        raw = _reason(f, "VALUE_RAW:")
        if raw is None:
            return why + ["VALUE_REF_MISSING"]
        from decimal import Decimal, InvalidOperation

        from dps.extraction.financials import OUTFLOWS, _value  # statement sign/EU/Anglo grouping & magnitudes

        parts = raw.split("+")
        total = Decimal(0)
        for r in parts:
            try:
                total += _value(r)
            except (InvalidOperation, ValueError):
                pass
        total *= _SCALE_FACTOR.get((f.get("scale") or "UNITS").upper(), 0) or 0
        if f.get("metric_code") in OUTFLOWS:
            total = abs(total)
        if total != stored:
            why.append(f"VALUE_NOT_CITED:{raw}x{f.get('scale')}!={_plain(stored)}")
        missing = {d for r in parts for d in _DIG.findall(r.replace(",", ""))} - seen_digits
        if missing:
            why.append(f"VALUE_NOT_IN_PARSE:{sorted(missing)[:5]}")
        return why
    ref = _reason(f, "VALUE_TAG:")
    if ref:
        kind, raw = ref.split(":", 1)
        # an amount in words ("Indian Rupees Five Thousand Crores") has no digits: its own normaliser
        if kind == "WORDS":  # same extraction as numbers.tag_sentence: the number words inside the phrase
            m = numbers.WORD_AMOUNT.search(raw)
            val = numbers.words_to_number(m.group(1) or m.group(2) or "") if m else None
        else:
            val = numbers.parse_value(kind, raw)[0]
        if raw not in f["quote"]:
            why.append("VALUE_TAG_NOT_IN_QUOTE")
        # The quote is re-read as a whole: a cited number that is part of a larger amount in it is that amount
        # (AGR-007 5.3: "INR" ended one line, "50 Crores" began the next, the model cited the bare "50").
        whole = _containing_amount(f["quote"], raw)
        if whole is not None:
            kind, raw, val = whole.kind, whole.raw, whole.value
        if val is None or val != stored:
            why.append(f"VALUE_NOT_CITED:{raw}!={_plain(stored)}")
        if kind in ("AMOUNT", "WORDS"):  # an amount is only the cited value in its own currency
            why += _currency_reasons(f, kind, raw, defs)
        if set(_DIG.findall(raw.replace(",", ""))) - seen_digits:
            why.append(f"VALUE_NOT_IN_PARSE:{raw}")
        return why
    tags = [t for t in numbers.tag_sentence("q", f["quote"], [0]) if t.value is not None and _fits(f, t, defs)]
    match = [t for t in tags if t.value == stored]
    if not match:
        why.append(f"VALUE_NOT_CITED:{_plain(stored)}")
    elif all(t.kind in ("AMOUNT", "WORDS") for t in match):  # settled by any one form ("$5m" and "US$5m")
        found = [_currency_reasons(f, t.kind, t.raw, defs) for t in match]
        why += [] if any(not r for r in found) else found[0]
    elif len({(t.unit or "").upper() for t in match}) > 1:  # same amount in figures and words is consistent
        why.append("VALUE_AMBIGUOUS:" + "|".join(sorted({t.raw for t in match}))[:120])
    return why


def critical(fact: dict) -> bool:
    """Evidence a covenant test depends on: a number- or date-bearing covenant fact, a threshold still to be bound,
    an amendment change, or a statement value. Pure qualitative obligations and printed levels are non-critical."""
    if fact.get("fact_kind") == "printed_level":
        return False
    return (
        fact.get("fact_kind") in ("change", "observation")
        or fact.get("num_value") is not None
        or fact.get("effective_from") is not None
        or fact.get("effective_to") is not None
        or fact.get("as_of_date") is not None
        or "COMPARISON_FIGURE_NOT_BOUND" in (fact.get("reasons_json") or "")
    )


# T-05: reasons that say a held fact is not a covenant of the obligor; such a fact never blocks the job
_NON_COVENANT_REASONS = ("NON_COVENANT_PROCEDURAL", "SUBJECT_NOT_OBLIGOR")


@dataclass
class Result:
    approvable: bool
    blockers: list[str]
    facts: dict[str, dict]  # fact id -> {"state", "bbox", "reasons", "page"}
    summary: dict


def reconcile(
    facts: list[dict],
    folder: Path | None,
    parse_error: str,
    document_version_id: str,
    sha256: str,
    page_count: int,
    ocr_texts: dict[int, str] | None = None,
) -> Result:
    """Check every fact against the parse run. `facts` are cov_dps_fact rows (dicts)."""
    blockers: list[str] = []
    if folder is None:
        blockers.append(parse_error or "PARSE_FAILED")
        return Result(
            False,
            blockers,
            {
                f["id"]: {
                    "state": f["state"],
                    "bbox": None,
                    "page": f["page_no"],
                    "reasons": ["NOT_RECONCILED:" + blockers[0]],
                }
                for f in facts
            },
            {"parse": parse_error},
        )
    identity, bad_identity = parser_identity(folder)
    blockers += bad_identity
    manifest, pages = load_parse(folder)
    if manifest.source.get("sha256", "").lower() != sha256.lower():
        blockers.append("PARSE_SOURCE_HASH_MISMATCH")
    if manifest.document_version_id != document_version_id:
        blockers.append("PARSE_DOCUMENT_VERSION_MISMATCH")
    if manifest.status != "COMPLETED":
        blockers.append(f"PARSE_STATUS:{manifest.status}")
    missing = sorted(set(range(1, page_count + 1)) - set(pages))
    failed = sorted(n for n, p in pages.items() if p.status == "FAILED")
    if missing:
        blockers.append(f"PAGES_MISSING_IN_PARSE:{missing[:50]}")
    if failed:
        blockers.append(f"PAGES_FAILED_IN_PARSE:{failed[:50]}")
    out, unresolved_critical = {}, []
    # the document's own currency definitions ('"Dollar" and "$" mean lawful money of the United States')
    from dps.values import numbers

    defs = numbers.currency_definitions(" ".join(pages[n].text for n in sorted(pages)))
    derived = [f for f in facts if f["quote"].startswith("derived:")]
    for f in facts:
        if f in derived:
            continue
        qw = _words(f["quote"])[:120]
        page = f["page_no"]
        best, best_pw = (0.0, 0.0, None, set(), page), None
        # its page, the next or previous page, or both pages joined: a quote can start on one page and end on the
        # next (a lead-in on page 64, its list item on page 65)
        cands = (
            [(page,), (page + 1,), (page - 1,), (page, page + 1), (page - 1, page)]
            if page
            else [(n,) for n in sorted(pages)]
        )
        for ns in cands:
            if all(n in pages for n in ns):
                pw = pages[ns[0]] if len(ns) == 1 else _join(pages[ns[0]], pages[ns[1]])
                found = _find(qw, pw)
                if (found[0], found[1]) > (best[0] + 0.01, best[1]):  # in-order match first, then words present
                    best, best_pw = (*found, ns[0]), pw
            if best[0] >= 0.98:
                break
        share, bag, box, got, at = best
        ocr_verified = False
        if (share < MATCH_MIN and bag < 0.95) and ocr_texts and page and page in ocr_texts:
            ocr_str = ocr_texts[page]
            ocr_pw = PageWords(
                words=_words(ocr_str),
                boxes=[None] * len(_words(ocr_str)),
                text=ocr_str,
                compact=re.sub(r"\s+", "", ocr_str),
            )
            oshare, obag, obox, ogot = _find(qw, ocr_pw)
            if oshare >= MATCH_MIN or obag >= 0.95:
                share, bag, box, got, at = oshare, obag, obox, ogot, page
                ocr_verified = True
        if share < MATCH_MIN and bag >= 0.95 and best_pw is not None:
            # accepted with its sentences in another order than the page (item quoted before its lead-in,
            # AED 440m 23.3.3): the in-order span covers only part of it, so digits are checked on the matched page
            got = got | set(best_pw.words)
        reasons = []
        if page and page in missing:
            reasons.append("PAGE_MISSING_IN_PARSE")
        if share < MATCH_MIN and bag < 0.95:  # out of order is fine when every word is there (tables, columns)
            reasons.append(f"QUOTE_NOT_IN_PARSE:{share:.2f}/{bag:.2f}")
        # every number printed in the quote must be in the parser text of the page(s) the quote matched, digit
        # for digit (the stored value may be scaled, e.g. "Rs 5,000 crore" -> 50000000000, so printed digits are
        # compared). A page number the layout identifies (NV5 p103 "83" inside a sentence that runs over the page
        # break) is page furniture, not evidence; nothing else is ignored.
        span_pages = [n for n in dict.fromkeys([at, at + 1 if at else None, page]) if n in pages]
        printed = set(_DIG.findall(f["quote"].replace(",", "")))
        seen = set(_DIG.findall(" ".join(got).replace(",", "")))  # same tokenizer on both sides ("6.2.1")
        for n in span_pages:
            seen |= set(_DIG.findall(" ".join(pages[n].words).replace(",", "")))
        if ocr_verified and page in (ocr_texts or {}):
            seen |= set(_DIG.findall((ocr_texts[page] or "").replace(",", "")))
        furniture = {d for n in span_pages + [n - 1 for n in span_pages if n - 1 in pages] for d in pages[n].furniture}
        if critical(f) and printed - seen - furniture:
            reasons.append(f"VALUE_NOT_IN_PARSE:{sorted(printed - seen - furniture)[:5]}")
        if critical(f):
            reasons += [r for r in value_reasons(f, seen, defs) if r not in reasons]
            # a schedule row has its own, stronger check below (one row of a table the parser passed)
            near = None if _reason(f, "SCHEDULE_ROW:") else _value_neighbourhood(f, furniture)
            if near and not (
                any(near in pages[n].compact for n in span_pages)
                or any(
                    st == "PASSED" and re.sub(r"[\s|]+", "", near) in re.sub(r"[\s|]+", "", "".join(cells))
                    for n in span_pages
                    for st, cells in pages[n].table_rows
                )
            ):
                reasons.append(f"VALUE_CONTEXT_NOT_IN_PARSE:{near[:60]}")
        row_notes: list[str] = []
        row = _reason(f, "SCHEDULE_ROW:")
        if row:  # a scheduled payment: its date AND amount must be one row of a table the parser passed, or,
            # where the parser built no table (letter-spaced page), the date immediately followed by the amount in
            # the parser's own text of a page it passed
            d, a = row.split("|", 1)
            near = [n for n in dict.fromkeys([page, at, (page or 0) + 1, (page or 0) - 1]) if n in pages]
            table_at = [
                n for n in near for st, cells in pages[n].table_rows if st == "PASSED" and d in cells and a in cells
            ]
            text_at = [n for n in near if re.sub(r"\s+", "", d + a) in pages[n].compact and pages[n].status == "PASSED"]
            hits = [st for n in near for st, cells in pages[n].table_rows if d in cells and a in cells]
            if table_at or text_at:
                # the page link is where the exact row was found, not where similar rows matched best
                at = (table_at or text_at)[0]
                # the exact row is in the parser output: it supersedes word-by-word matching of the quote
                reasons = [r for r in reasons if not r.startswith(("QUOTE_NOT_IN_PARSE", "VALUE_NOT_IN_PARSE"))]
                if not table_at:
                    row_notes.append("NOTE_SCHEDULE_ROW_VERIFIED_IN_PARSER_TEXT")
                    box = None  # the line box of similar rows elsewhere would be a wrong highlight
            else:
                reasons.append("SCHEDULE_ROW_NOT_IN_PARSER_TABLE" if not hits else f"SCHEDULE_TABLE_{hits[0]}")
        # the parser put part of this page in review (table structure: which column a value belongs to). That
        # blocks a fact that takes a VALUE from the flagged area; for text-only evidence it stays visible as a note
        # (WB 9085 amendment p2: prose read as a table, flagged, while the quote matched word for word)
        notes = list(row_notes)
        if ocr_verified:
            # T-05: the authoritative parser did not show this evidence; DPS's own OCR is not independent proof
            reasons.append("EVIDENCE_OCR_ONLY")
        link = _reason(f, "LINKED_SOURCE:")
        if link:  # the governing lead-in or exemption must be in the parser text of its own page, in order
            kind, lclause, lpage, _sid, phrase = (link.split("|", 4) + [""] * 5)[:5]
            n = int(lpage[1:]) if lpage[1:].isdigit() else None
            lw = _words(phrase)
            hit = _find(lw, pages[n]) if n in pages and lw else (0.0, 0.0, None, set())
            if hit[0] >= MATCH_MIN:
                notes.append(f"NOTE_LINKED_SOURCE:{kind}|{lclause}|p{n}|{[round(x, 1) for x in hit[2] or []]}")
            else:
                reasons.append(f"LINKED_SOURCE_NOT_IN_PARSE:{kind}|{lclause}|{lpage}")
        if at in pages and any(_overlaps(box, fb) for fb in pages[at].flagged):
            flag = "PARSER_EVIDENCE_NEEDS_REVIEW:" + "; ".join(pages[at].reasons)[:300]
            carries_value = f.get("num_value") is not None or f.get("fact_kind") == "observation"
            (reasons if carries_value else notes).append(flag if carries_value else "NOTE_" + flag)
        if critical(f) and str(f.get("state") or "").lower() == "needs_confirmation":
            # Stage 2: genuine verification/evidence ambiguities keep the job in review; non-evidence flags (e.g.
            # TEMPLATE_PLACEHOLDER on drafting forms) flag only that individual row via payload.check without
            # blocking clean covenants across the whole agreement (A-15/A-16).
            # T-05: fail closed. Only a fact the gates marked as not a covenant at all (a procedural clause, a
            # lender-side duty) is exempt; every other held critical fact keeps the job in review
            try:
                f_reasons = [str(x) for x in json.loads(f.get("reasons_json") or "[]")]
            except ValueError:
                f_reasons = []
            if not any(x.startswith(_NON_COVENANT_REASONS) for x in f_reasons):
                reasons.append("GATE_NEEDS_CONFIRMATION")
        ok = not reasons
        reasons = reasons + notes
        state = "reconciled" if ok else "unresolved"
        if not ok and critical(f):
            unresolved_critical.append(f["id"])
        # the source link is the page that prints the cited value, not the page where a quote with its lead-in starts
        # (NV5 6.01: "Deliver to the Administrative Agent ...:" on p93, "within forty-five (45) days" on p94)
        cited_raw = (_reason(f, "VALUE_TAG:") or ":").split(":", 1)[1]
        # the value with the words printed before it ("withinthree(3"): a bare "3" is on almost every page (AED 24.1)
        key = _value_neighbourhood(f, set()) or re.sub(r"\s+", "", cited_raw)
        if ok and key and at in pages and at + 1 in pages:
            if key not in pages[at].compact and key in pages[at + 1].compact:
                at, box = at + 1, None  # the line box of the start page would point at the lead-in
        op = _reason(f, "OPERATIVE_PAGE:")
        if ok and op and op.isdigit() and int(op) == at + 1:
            # a duty quoted with its article's lead-in ("9 UNDERTAKINGS You undertake ..." p6 + "9.15 you shall ..."
            # p7, CP-1001): the link is the duty's own page; the lead-in's line box would point at the wrong page
            at, box = at + 1, None
        out[f["id"]] = {
            "state": state,
            "bbox": box,
            "page": at if ok else page,
            "reasons": reasons,
            "share": round(share, 3),
            "bag": round(bag, 3),
        }
    # a derived ratio has no printed quote: it is reconciled when its formula is the registered one, every input
    # it names is reconciled, and the formula recomputed from those inputs' stored values gives its stored value
    from dps.extraction.financials import DERIVED

    by_metric = {f["metric_code"]: f for f in facts if f not in derived and f.get("metric_code")}
    for f in derived:
        formula = f["quote"].split(":", 1)[1].strip()
        inputs = sorted(set(re.findall(r"[A-Z][A-Z_]{2,}", formula)))
        why = [
            f"INPUT_NOT_RECONCILED:{m}"
            for m in inputs
            if m not in by_metric or out[by_metric[m]["id"]]["state"] != "reconciled"
        ]
        reg = DERIVED.get(f["metric_code"])
        if reg is None or reg[0] != formula:
            why.append(f"FORMULA_NOT_REGISTERED:{f['metric_code']}")
        elif not why:
            try:
                want = reg[1]({m: _dec(by_metric[m]["num_value"]) for m in inputs})
                if abs(want - _dec(f["num_value"])) > _dec("0.0001"):
                    why.append(f"DERIVED_VALUE_MISMATCH:{round(want, 4)}!={_plain(_dec(f['num_value']))}")
            except (ArithmeticError, TypeError):
                why.append("DERIVED_NOT_COMPUTABLE")
        out[f["id"]] = {
            "state": "unresolved" if why else "reconciled",
            "bbox": None,
            "page": None,
            "share": None,
            "bag": None,
            "reasons": why,
            "inputs": [by_metric[m]["id"] for m in inputs if m in by_metric],
        }
        if why:
            unresolved_critical.append(f["id"])
    # a figure found in the parse can still be wrong by its unit or its own workings: such a flag is a blocker until a
    # checker confirms the fact (batch 2: Ceylon's figures 1,000x too small reached approvable; Maithon's DSCR 2.24 is
    # 2.15 by its own p9 workings)
    for f in facts:
        flags = [r for r in json.loads(f.get("reasons_json") or "[]") if str(r).startswith(REVIEW_BLOCKING)]
        if flags and f["id"] in out and out[f["id"]]["state"] == "reconciled":
            held = [f"REVIEW_FLAG:{x}"[:120] for x in flags]
            out[f["id"]] = {**out[f["id"]], "state": "unresolved", "reasons": [*out[f["id"]]["reasons"], *held]}
            unresolved_critical.append(f["id"])
    if unresolved_critical:
        blockers.append(f"CRITICAL_EVIDENCE_UNRESOLVED:{len(unresolved_critical)}")
    summary = {
        "parse_run_id": manifest.parse_run_id,
        "parse_quality": manifest.quality_status,
        "parser": identity,
        "document_version_id": manifest.document_version_id,
        "source_sha256": manifest.source.get("sha256"),
        "pages_parsed": len(pages),
        "pages_missing": missing,
        "pages_failed": failed,
        "facts": len(facts),
        "reconciled": sum(1 for v in out.values() if v["state"] == "reconciled"),
        "unresolved": sum(1 for v in out.values() if v["state"] != "reconciled"),
        "unresolved_critical": len(unresolved_critical),
    }
    return Result(not blockers, blockers, out, summary)
