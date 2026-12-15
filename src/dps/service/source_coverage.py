"""Independent source inventory. A matching quote is evidence of coverage, never a business verdict."""

import gzip
import hashlib
import json
import re
import time
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from dps.extraction import fast_pass
from dps.parsing import structure

_DUTY = re.compile(
    r"\b(?:shall|must|undertakes?|agrees? to|may not|prohibited|without (?:prior |written )*consent|"
    r"will (?:provide|maintain|ensure|deliver|furnish|pay|notify|not)|hereby (?:guarantees?|covenants?)|"
    r"no dividends|entregará|deberá|remettra|devra|payment dates? (?:are|shall)|"
    r"events? of (?:default|acceleration|suspension)|not (?:less|more) than|not exceeding)\b",
    re.I,
)
_CHANGE = re.compile(
    r"\b(?:amended|restated|deleted|inserted|replaced|waiv(?:es?|ed)|effective upon|"
    r"conditions precedent|termination event|shall expire|shall become effective)\b",
    re.I,
)
_DECLARATION = re.compile(
    r"\b(?:certif(?:y|ies)|confirm(?:s)? that|breach|non.compliance|in compliance|"
    r"no (?:event of )?default|waiv(?:er|ed)|complied|not complied)\b",
    re.I,
)
_METRIC = re.compile(
    r"\b(?:ebitda|ebit|cash|assets?|liabilities|revenue|income|expenses?|sales|turnover|"
    r"profit|loss|debt|equity|borrowings?|interest|leverage|liquidity|ratio|dscr|cover|"
    r"retained earnings|reserves?|capital work[ -]in[ -]progress|bank balances?|deposits?|inventories|inventory|"
    r"gearing|capex|capital expenditure|net worth|net assets|margin|receivables?|payables?)\b",
    re.I,
)
_LEG = re.compile(r"(?=\s\((?:[a-zA-Z]|[ivx]{2,4}|[1-9])\)\s)")
_SENTENCE = re.compile(r"(?<=[.;!?])\s+(?=[A-Z(0-9])|\n(?=\s*\d+\.\d+\b)")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*%?")
_WORD = re.compile(r"[<>]=?|[≤≥£$€₹−+%-]|\w+(?:[.,]\d+)*%?", re.UNICODE)


def _tokens(text):
    text = re.sub(r"\(([\d,.]+)\)", r"minus \1", text)
    return _WORD.findall(re.sub(r"(\d)[.,](?=\s|$)", r"\1", text.casefold()))


_CELL = re.compile(r"^([A-Z]{1,3})(\d+)\t(.+)$")
_NUMERIC = re.compile(r"(?<!\w)[(£$€₹−+-]?\d[\d,.]*[%)]?(?!\w)")
_LIST = re.compile(r"^\s*\((?:[a-zA-Z]|[ivx]{2,4}|[1-9])\)\s+")


def _monitoring(flow, text):
    cells = defaultdict(list)
    table = False
    for line in text.splitlines():
        line = line.strip()
        cell = _CELL.match(line)
        if cell:
            cells[cell[2]].append((cell[1], cell[3], line))
            continue
        if not line:
            continue
        metric = _METRIC.search(line)
        if re.fullmatch(r"(?:[£$€]?['’]?000\s*)+", line):
            continue
        if flow == "certificate" and _DECLARATION.search(line):
            yield "declaration", line
        elif metric and _NUMERIC.search(line):
            yield "figure", line
        elif table and len(_NUMERIC.findall(line)) >= 2:
            yield "table_row", line
        elif metric:
            table = True
        elif not _NUMERIC.search(line):
            table = False
    # Sheet coordinates are not values. Compare each amount under a period header independently.
    periods = set()
    target = re.compile(
        r"\b(?:borrowings?|loans?|total equity|current (?:assets|liabilities)|cash (?:and|equivalents)|"
        r"revenue|turnover|operating profit|depreciation|amortisation|finance costs?|interest expense|"
        r"profit|net result|purchase of|capital expenditure)\b",
        re.I,
    )
    for row in cells.values():
        headers = {col: val for col, val, _ in row if re.fullmatch(r"(?:19|20)\d\d", val)}
        if (
            headers
            and (len(headers) >= 2 or any(v.lower() == "notes" for _, v, _ in row))
            and not any(_METRIC.search(v) for _, v, _ in row)
        ):
            periods = {col for col, year in headers.items() if year == max(headers.values())}
            continue
        if not any((target if periods and flow == "financials" else _METRIC).search(v) for _, v, _ in row):
            continue
        if not periods:
            if any(_NUMERIC.search(v) for _, v, _ in row):
                yield "record", " ".join(v for _, v, _ in row)
            continue
        for col, val, line in row:
            if col in periods and _NUMERIC.fullmatch(val):
                yield "cell", line


_DATE = r"(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},?\s+\d{4}"
_RANGE = rf"(?P<start>Closing Date|{_DATE})(?:,?\s*through\s+(?P<end>{_DATE})|\s+and thereafter)?"
_SCHEDULE = re.compile(rf"\b{_RANGE}\s+(?P<value>\d+(?:\.\d+)?)(?P<unit>%|\s+to\s+1(?:\.0+)?(?![\d.]))", re.I)


def _schedule_rows(text):
    """A quote covering the entire schedule cannot by itself verify an individual row."""
    flat = " ".join(text.split())
    repayments = re.search(r"instalments? share|installments? share|principal repayment", flat, re.I)
    for match in _SCHEDULE.finditer(flat):
        if match["unit"] != "%":
            yield "ratio_period", match.group()
        elif repayments:
            yield "repayment_period", match.group()


def _period_match(kind, source, row):
    match = _SCHEDULE.fullmatch(source)
    repayment = kind == "repayment_period"
    if repayment and row.get("metric_code") != "REPAYMENT_INSTALMENT":
        return False
    if row.get("unit") != ("PERCENT" if repayment else "RATIO") or row.get("num_value") is None:
        return False
    if Decimal(str(row["num_value"])) != Decimal(match["value"]):
        return False
    start, end = match["start"], match["end"]
    if repayment and not end and "thereafter" not in source.lower():
        end = start
    for date, field in ((start, "effective_from"), (end, "effective_to")):
        if date and date.lower() == "closing date":
            continue  # A symbolic date still needs confirmation in the amendment workflow.
        if date:
            try:
                date = datetime.strptime(date.replace(",", ""), "%B %d %Y").date().isoformat()
            except ValueError:
                return False
        if (str(row[field]) if row.get(field) else None) != date:
            return False
    return True


def candidates(flow, text):
    """Keep list children separate, never combine non-contiguous snippets into a quote."""
    if flow in ("financials", "certificate"):
        yield from _monitoring(flow, text)
        return
    if flow not in ("onboarding", "amendment"):
        raise ValueError("Unsupported source workflow")
    yield from _schedule_rows(text)
    parent = None
    for segment in _SENTENCE.split(text):
        segment = " ".join(segment.split())
        if not segment:
            continue
        for piece in _LEG.split(segment):
            piece = piece.strip()
            if not _LIST.match(piece):
                parent = None
            role = "change" if flow == "amendment" and _CHANGE.search(piece) else None
            if not role and (_DUTY.search(piece) or structure._PASSIVE_DUTY.search(piece)):
                role = "duty"
            role = role or parent
            if role:
                yield role, piece
                if piece.endswith(":"):
                    parent = role


def _index(rows):
    by_page = defaultdict(list)
    for row in rows:
        tokens = _tokens(row.get("quote") or "")
        if tokens:
            by_page[row.get("page_no")].append((row["id"], set(tokens), " ".join(tokens)))
    return by_page


def _match(source, quotes):
    tokens = _tokens(source)
    words = set(tokens)
    numbers = {t for t in words if t[0].isdigit()}
    critical = numbers | words.intersection({"not", "no", "unless", "except", "without", "suspension", "acceleration"})
    normalized = " ".join(tokens)
    if not normalized:
        return []
    result = []
    for key, terms, quote in quotes:
        if not critical <= terms:
            continue
        if f" {normalized} " in f" {quote} ":
            result.append(key)
    return result


def inventory(flow, pages, rows, unread=(), cancelled=None):
    indexed = _index(rows)
    facts = {row["id"]: row for row in rows}
    gaps, records = [], []
    missing = set(unread)
    previous = None
    seen = set()
    for page in pages:
        if cancelled is not None and cancelled.is_set():
            gaps.append({"reason": "CANCELLED"})
            break
        if previous is not None and page.number != previous + 1:
            gaps.append({"page": page.number, "previousPage": previous, "reason": "PAGE_SEQUENCE_UNVERIFIED"})
        previous = page.number
        if page.number in missing:
            gaps.append({"page": page.number, "reason": "UNVERIFIED_PAGE"})
        for n, (kind, text) in enumerate(candidates(flow, page.text or ""), 1):
            ids = _match(text, indexed[page.number])
            if kind in ("ratio_period", "repayment_period"):
                ids = [key for key in ids if _period_match(kind, text, facts[key])]
            item = {
                "page": page.number,
                "ordinal": n,
                "kind": kind,
                "sha256": hashlib.sha256(text.encode()).hexdigest(),
                "factIds": ids,
            }
            identity = (page.number, kind, item["sha256"])
            if identity in seen:
                ids = item["factIds"] = []
                reason = "REPEATED_SOURCE_REQUIRES_REVIEW"
            elif kind.endswith("_period"):
                reason = "SCHEDULE_ROW_UNVERIFIED"
            else:
                reason = "SOURCE_QUOTE_UNMATCHED"
            seen.add(identity)
            records.append(item)
            if not ids:
                gap = {**item, "quote": text, "reason": reason}
                # Match fragments for human navigation only. A fragment cannot satisfy a complete source check.
                if kind in ("change", "duty", "declaration", "figure", "table_row"):
                    full = " " + " ".join(_tokens(text)) + " "
                    partial = [key for key, _, q in indexed[page.number] if q.count(" ") >= 5 and f" {q} " in full]
                    if partial:
                        gap["partialFactIds"] = partial
                gaps.append(gap)
    if not pages:
        gaps.append({"reason": "NO_SOURCE_PAGES"})
    return {
        "workflow": flow,
        "pages": len(pages),
        "candidates": len(records),
        "matched": sum(bool(x["factIds"]) for x in records),
        "records": records,
        "gaps": gaps,
    }


def assess(flow, path, out_dir, rows, ocr_reader, *, pages=None, cancelled=None):
    start = time.perf_counter()
    monitoring_pages = pages is not None
    if pages is None:
        pages = fast_pass.read(str(path))
        pages, unread = ocr_reader(pages, out_dir / "scan" / "ocr_pages.json")
    else:
        unread = [
            p.number
            for p in pages
            if (p.kind == "SCANNED" or p.quality == "TEXT_SUSPECT") and not any(n.startswith("OCR:") for n in p.notes)
        ]
    report = inventory(flow, pages, rows, unread, cancelled)
    target = Path(out_dir) / "source-coverage.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    if monitoring_pages:
        # The hybrid parser can write a different OCR rendering of the same page to the shared cache later.
        # Keep only this attempt's OCR replacements. The other pages come from the hash-checked original.
        overrides = {str(p.number): p.text for p in pages if any(n.startswith("OCR:") for n in p.notes)}
        snapshot = gzip.compress(json.dumps({"ocr": overrides, "unread": unread}, ensure_ascii=False).encode(), mtime=0)
        target.with_name("coverage-ocr.json.gz").write_bytes(snapshot)
        report["ocrSnapshotSha256"] = hashlib.sha256(snapshot).hexdigest()
    report["elapsedMs"] = round(1000 * (time.perf_counter() - start), 2)
    target.write_text(json.dumps(report, ensure_ascii=False), encoding="utf8")
    return report


# Review hints are extracted literally from unmatched source text. They never become thresholds or releases.
_REVIEW_FIELDS = {
    "crossReferences": re.compile(
        r"\b(?:schedule|article|section|annex|exhibit|clause)\s+(?:\d+(?:\.\d+)*|[IVXLCDM]+|[A-Z])"
        r"(?:\([a-z0-9]+\))*(?!\w)",
        re.I,
    ),
    "timeLimits": re.compile(r"\b\d+\s+(?:(?:business|working|calendar)\s+)?(?:hours?|days?|months?|years?)\b", re.I),
    "qualifiers": re.compile(r"\b(?:unless|except(?: for)?|subject to|provided that|without prior consent)\b", re.I),
    "partiesMentioned": re.compile(
        r"\b(?:borrower|obligor|guarantor|lender|agent|subsidiary|company|issuer)s?\b", re.I
    ),
    "events": re.compile(r"\b(?:suspension|acceleration|breach|default|waiver|termination|repayment)\b", re.I),
    "amountsAsPrinted": re.compile(r"(?<!\w)(?:[$£€₹]|(?:[A-Z]{3})\s+)[+-]?\d[\d,]*(?:\.\d+)?|\b\d+(?:\.\d+)?%"),
}


def review_hints(gap):
    """Second pass for reviewers. Never infer a party, unit, activation or due date."""
    text = gap.get("quote") or ""
    result = {
        key: list(dict.fromkeys(m.group() for m in pattern.finditer(text))) for key, pattern in _REVIEW_FIELDS.items()
    }
    if gap.get("kind") == "cell":
        cell = _CELL.fullmatch(text)
        if cell:
            result["cell"] = {"address": cell[1] + cell[2], "raw": cell[3]}
    return {k: v for k, v in result.items() if v}


# Recover only explicit reporting duties from an otherwise empty onboarding read.
# Keep the source wording. Translation, frequency and applicability require a reviewer.
_REPORTING = re.compile(
    r"^(?:\d+(?:\.\d+)*\.?\s+)?(?P<party>(?:el|la|los|las|le|les)\s+"
    r"(?:prestatari[oa]s?|deudor(?:es)?|sociedad|empresa|société|sociétés|emprunteurs?|débiteurs?)|"
    r"l['’]emprunteur)\s+(?:entregará[n]?|presentará[n]?|remitirá[n]?|deberá[n]? (?:entregar|presentar|remitir)|"
    r"remettra|remettront|fournira|fourniront|devra (?:remettre|fournir))\s+"
    r".{0,120}?\b(?:estados financieros|cuentas|informes|comptes|états financiers|rapports)\b",
    re.I,
)


def reporting_proposals(pages):
    proposals = []
    for page in pages:
        for sentence in _SENTENCE.split(page.text or ""):
            quote = " ".join(sentence.split())
            match = _REPORTING.match(quote)
            if not match or not quote.endswith(".") or len(quote) > 800 or _NUMBER.search(quote[match.end("party") :]):
                continue
            proposals.append(
                {
                    "kind": "NON_FINANCIAL",
                    "page": page.number,
                    "quote": quote,
                    "summary": quote,
                    "obligor": match["party"],
                    "state": "NEEDS_CONFIRMATION",
                    "reasons": ["SOURCE_REPORTING_DUTY_REVIEW"],
                }
            )
    return proposals
