"""What DPS saves in CTS: its findings as covenant rows of the intermediate-covenants callback and its monitoring
figures as staging values. Pure functions of the DPS facts (no database, no network); the bridge (dps.cts.bridge)
owns the flow and imports these names from here.

Callback rows follow the meetings of 9-10 Dec 2026: no covenantId (Covenant Service generates it), no onboardingStatus,
no thresholdSource, no cronExpression (CTS decides the test day); dates only when the document states them. snapshotJson
is small: {"source": "DPS", "evidenceId", "dpsKey", "needsCheck"}. Everything else (page, boxes, quote, section, the
threshold schedule, amendment changes, the "please check" reasons) is the covenant's evidence row in DPS's own table
cov_dps_evidence, read by the UI with that evidenceId."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import Counter
from datetime import date

CLEAN = {"grounded", "grounded_fuzzy"}  # fact states that need no check once the job itself is approvable
# evidenceId: uuid5(NS, job|dpsKey), the same id on every retry of a job. dpsKey itself is compute_dps_key (D2); it
# was uuid5(NS, cp|key) until 11 Dec 2026 (keys reset once, accepted while CTS is in development)
NS = uuid.UUID("6f1c3d2e-8a51-4b8e-9a63-2d0c7e4b5a10")

# Schedule as read (normalised: upper case, "-" and spaces as "_") -> (CTS frequency, cronExpression). DPS sends only
# the frequency (meeting 10 Dec 2026: CTS decides the test day); the cron is kept for callers. Not listed: CUSTOM.
CADENCE = {
    "DAILY": ("DAILY", "0 0 2 * * ?"),
    "WEEKLY": ("WEEKLY", "0 0 2 ? * MON"),
    "MONTHLY": ("MONTHLY", "0 0 2 1 * ?"),
    "QUARTERLY": ("QUARTERLY", "0 0 2 1 1,4,7,10 ?"),
    "ANNUAL": ("YEARLY", "0 0 2 1 1 ?"),
    "ANNUALLY": ("YEARLY", "0 0 2 1 1 ?"),
    "YEARLY": ("YEARLY", "0 0 2 1 1 ?"),
    "HALF_YEARLY": ("CUSTOM", "0 0 2 1 1,7 ?"),
    "SEMI_ANNUAL": ("CUSTOM", "0 0 2 1 1,7 ?"),
    "SEMI_ANNUALLY": ("CUSTOM", "0 0 2 1 1,7 ?"),
    "SEMIANNUAL": ("CUSTOM", "0 0 2 1 1,7 ?"),
    "SEMIANNUALLY": ("CUSTOM", "0 0 2 1 1,7 ?"),
}
FREQUENCY = {k: v[0] for k, v in CADENCE.items()}  # kept for callers: read frequency -> CTS frequency
CRON = {k: v[1] for k, v in CADENCE.items()}  # kept for callers: read frequency -> cronExpression

# An amendment's change operation (cov_dps_fact.str_value JSON "op", written by dps.service.changes) -> what it does
# to the covenant (kept in the evidence row for the reviewer; CTS maker-checker applies it). None: not a covenant change
# (an event that ends a waiver, a precondition, a renumbering): no row is sent; it is listed in the job's message.
CHANGE_STATUS = {
    "THRESHOLD": "ACTIVE",
    "AMEND_RESTATE": "ACTIVE",
    "REPLACE_WORDS": "ACTIVE",
    "INSERT": "ACTIVE",
    "WAIVE": "SUSPENDED",
    "DELETE": "EXPIRED",
    "CONDITION": None,
    "ACTIVATION": None,
    "RENUMBER": None,
}
STATUS_RANK = {"ACTIVE": 0, "SUSPENDED": 1, "EXPIRED": 2}  # several ops on one covenant: the strongest wins
# the operation names agreed for amendments (A1, 10 Dec 2026): UPDATE, DELETE, WAIVE, ADD
OPERATION = {"THRESHOLD": "UPDATE", "AMEND_RESTATE": "UPDATE", "REPLACE_WORDS": "UPDATE", "INSERT": "ADD",
             "WAIVE": "WAIVE", "DELETE": "DELETE"}  # fmt: skip
CAP_LIST, CAP_QUOTE, CAP_TEXT = 10, 400, 1000  # snapshotJson bounds per covenant (evidence, changes, notes; text)


def _blockers(dps_job: dict) -> list[str]:
    """The DPS job's blockers (error_detail). Also used by bridge._outcome, which imports it from here."""
    try:
        return [str(b) for b in json.loads(dps_job.get("error_detail") or "[]")]
    except ValueError:
        return [str(dps_job.get("error_detail"))]


def _exact(f: dict) -> str | None:
    from dps.service.api import _exact as exact

    return exact(f.get("num_value"), f.get("reasons_json"), False)


_SCOPED_GAP_PREFIXES = (
    "CRITICAL_EVIDENCE_UNRESOLVED:",
    "COUNT_CHECK_GAPS",
    "LEDGER_UNEXPLAINED:",
    "ROUTE_UNCONFIRMED",
    # source sentences with no row are a job-level review list (job message "Source review required for N
    # unmatched checks" + sourceCoverage on the evidence); they say nothing about a reconciled row that was found,
    # so they no longer flag every row (CP-1001: 73 of 73 flagged)
    "SOURCE_COVERAGE_OPEN:",
)
_UNREAD_PAGES_RE = re.compile(r"(?:^|:)UNREAD_PAGES:\s*\[([^\]]*)\]")


def _unread_pages(blockers: list[str]) -> set[int]:
    pages: set[int] = set()
    for b in blockers:
        m = _UNREAD_PAGES_RE.search(b)
        if m:
            pages.update(int(x) for x in re.findall(r"\d+", m.group(1)))
    return pages


def _blocker_is_scoped(b: str, page_no, unread: set[int]) -> bool:
    core = b.removeprefix("text:").removeprefix("scan:")
    if core.startswith(_SCOPED_GAP_PREFIXES):
        return True
    if core.startswith("UNREAD_PAGES:") and page_no is not None:
        return int(page_no) not in unread
    return False


_PRICING_METRIC = re.compile(
    r"^(?:INTEREST_RATE|INTEREST_DAY_COUNT|DAY_COUNT|MARGIN|APPLICABLE_MARGIN|INTEREST_MARGIN|"
    r"FEE|FEE_AMOUNT|COMMITMENT_FEE|AGENCY_FEE|UPFRONT_FEE|PRICING)$"
)
_REDACTED_PAT = re.compile(
    r"\b(?:unspecified(?:\s+limit)?|redacted|to\s+be\s+(?:agreed|confirmed|determined)|"
    # T-11: "missing"/"incomplete" only about the value itself ("the limit is missing from the supplied OCR"), never a
    # covenant's own words ("cure any missing payment", "an incomplete Utilisation Request")
    r"missing\s+from\s+(?:the\s+)?(?:supplied\s+)?(?:ocr|text|copy|document)|"
    r"(?:limit|value|figure|threshold|percentage)\s+(?:is\s+|was\s+)?(?:missing|incomplete|blank)|"
    r"(?:is|are|was)\s+incomplete\s+on\s+page|"
    r"not\s+legible|illegible)\b"
    r"|\[(?:redacted|blank|omitted|tbd|tba|insert[^\]]{0,40}|•+|\*+|_+)\]|\[[•*_.\-–—xX\s]{1,12}\]|_{4,}|●+"
    r"|\{[\s•*_.]{0,6}\}|\b[Xx]{2,}\s*(?:%|per\s*cent)",
    re.I,
)
# R-14: boilerplate procedural rows (notices, language, business-day convention, generic drawdown CP, transfer)
_PROCEDURAL_BOILERPLATE = re.compile(
    r"(?:"
    r"\bcommunications?\s+must\s+be\s+in\s+(?:writing|english)\b|"
    r"\bdocuments?\s+in\s+english\b|\bcertified\s+translation\b|"
    r"\bdocuments?\s+requir(?:e|es)\s+(?:english|certified\s+english)\b|"
    r"\badjusted\s+business\s+day\b|\bbusiness\s+day\s+convention\b|"
    r"\baddress\s+(?:change\s+)?notice\b|\bsubstitution\s+notice\b|"
    r"\bcondition\s+precedent\s+to\s+drawdown\b|"
    r"\bexecutes?\s+transfer\s+upon\s+lender\s+request\b|"
    r"\bappoint\s+(?:[\w-]+\s+){0,2}?(?:replacement|process)\s+agent\b|"
    r"\bhas\s+not\s+relied\b|"
    # T-08: the clause wording itself, not only the model's summary of it (U18 and unseen wordings)
    r"\bnotices?\s+(?:shall|must|will|may)\s+be\s+(?:delivered|given|sent|made|in\s+writing)\b|"
    r"\b(?:in|into)\s+the\s+english\s+language\b|\bmust\s+be\s+in\s+english\b|"
    r"\bnotify\s+(?:the\s+)?\w+\s+of\s+any\s+change\s+(?:to|in)\s+its\s+(?:contact|address|notice)\b|"
    r"\bunless\s+the\s+conditions?\s+precedent\b|\bprocess\s+agent\b|"
    r"\bchange\s+its\s+address\s+for\s+service\b|\baddress[-\s]change\s+notice\b|"
    r"\bcommunications?\s+in\s+writing\b|"
    # the clause's own heading at the start of its quote (U18 18.2 / 18.3 / 18.5): boilerplate sections only, never
    # a plain "Notices" heading (a notice-of-default duty is a covenant)
    r"^\W*[\d.()a-z]{0,12}\s*(?:english\s+language|language|addresses|service\s+of\s+process|process\s+agent)\b"
    r")",
    re.I,
)
_LENDER_LED = re.compile(
    r"\s*(?:the\s+)?(?:lenders?|agent|facility\s+agent|security\s+agent|trustee|bank|arrangers?|issuing\s+bank)\b"
    r"(?!\s*(?:'s|’s))",
    re.I,
)
_ALWAYS_CHECK_REASONS = (
    "SECTION_ID_UNVERIFIED",
    "EFFECTIVE_DATE_UNKNOWN",
    "AMENDMENT_EXTRACTED_BY_MODEL",
    "AMENDMENT_TEXT_TRUNCATED",
    "AMENDMENT_OPS_NOT_READ",
    "AMENDMENT_OPS_PARTIAL",
    "PAGE_NEEDED_VISION_CAP_REACHED",
    "NON_COVENANT_PROCEDURAL",
)


_SUMMARY_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
_SCALES = (1, 1e3, 1e5, 1e6, 1e7, 1e9, 1e12)


def _summary_disagrees(summary: str, exact) -> bool:
    """True when the row's own text prints numbers and none of them (at any common scale) is the stored value."""
    if exact is None or not summary:
        return False
    try:
        want = float(exact)
    except (TypeError, ValueError):
        return False
    nums = []
    for m in _SUMMARY_NUM.findall(summary):
        try:
            nums.append(float(m.replace(",", "")))
        except ValueError:
            continue
    if not nums:
        return False
    return not any(abs(n * k - want) <= 1e-6 * max(1.0, abs(want)) for n in nums for k in _SCALES)


def check(f: dict, dps_job: dict) -> tuple[bool, list[str]]:
    """(needs_check, reasons): clean facts are unchecked only when the whole job is approvable or when a reconciled
    review_ready job blocks solely on scoped job/page gaps and this fact is RECONCILED (or DET_FAST) on a read page."""
    state = dps_job["state"]
    blockers = _blockers(dps_job)
    rs = _reasons(f)
    unread = _unread_pages(blockers)
    page_no = f.get("page_no")
    fact_reconciled = (
        "RECONCILED" in rs
        or "TIER:DET_FAST" in rs
        or ("reasons_json" not in f and "reasons" not in f and dps_job.get("stage") != "reconciling")
    )
    fact_only = (
        state == "review_ready"
        and fact_reconciled
        and bool(blockers)
        and all(_blocker_is_scoped(b, page_no, unread) for b in blockers)
    )
    why = [] if f["state"] in CLEAN else [f"FACT_{str(f['state']).upper()}"]
    if (
        f.get("fact_kind") == "representation" or "REPRESENTATION_SECTION" in rs or "REPRESENTATION" in rs
    ) and "REPRESENTATION_SECTION" not in why:
        why.append("REPRESENTATION_SECTION")
    for tag in _ALWAYS_CHECK_REASONS:
        if tag in rs and tag not in why:
            why.append(tag)
    procedural = (
        _PROCEDURAL_BOILERPLATE.search(str(f.get("str_value") or ""))
        or _PROCEDURAL_BOILERPLATE.search(str(f.get("quote") or ""))
        # a condition precedent with no figure of its own is procedural; one with a figure is still checked as one
        or (f.get("category") != "financial" and not f.get("num_value") and "CONDITION_PRECEDENT" in rs)
    )
    if procedural and "NON_COVENANT_PROCEDURAL" not in why:
        why.append("NON_COVENANT_PROCEDURAL")
    summary_txt = str(f.get("str_value") or "")
    if (
        f.get("category") == "financial"
        and f.get("fact_kind") == "obligation"  # a figure's summary is JSON (page and line numbers), not row text
        and not summary_txt.lstrip().startswith("{")
        and _summary_disagrees(summary_txt, _exact(f))
    ):
        why.append("SUMMARY_VALUE_MISMATCH")  # T-15: U02 row text "< 30 percent" stored with the value 10
    if _LENDER_LED.match(str(f.get("str_value") or "")) and "SUBJECT_NOT_OBLIGOR" not in why:
        why.append("SUBJECT_NOT_OBLIGOR")  # T-08: a duty the model wrote as the lender's is never a clean covenant
    if (
        "VALUE_NOT_STATED" in rs
        or _REDACTED_PAT.search(str(f.get("quote") or ""))
        or _REDACTED_PAT.search(str(f.get("str_value") or ""))
    ) and "VALUE_NOT_STATED" not in why:
        why.append("VALUE_NOT_STATED")
    if (f.get("category") == "financial" and _exact(f) is None and f.get("fact_kind") == "obligation") and (
        "VALUE_NOT_STATED" not in why
    ):
        why.append("VALUE_NOT_STATED")
    if state != "approvable" and not fact_reconciled and "FACT_UNRESOLVED" not in why:
        why.append("FACT_NOT_RECONCILED")
    if state != "approvable" and (not fact_only or bool(why)):
        why += [f"JOB_{state.upper()}", *blockers[:5]]
    return bool(why), why


def _section(clause: str | None) -> str:
    """'7.11(a)' and '7.11' -> '7.11'; 'Section 2.16(b)(iii)' -> '2.16'."""
    m = re.search(r"\d+(?:\.\d+)*", clause or "")
    return m.group(0) if m else " ".join((clause or "").lower().split())


def _iso(d) -> str | None:
    return str(d)[:10] if d else None


def _norm(v) -> str:
    return " ".join(str(v or "").lower().split())


def _quote(f: dict) -> str:
    q = _norm(f.get("quote"))
    return "" if q == "(no quote)" else q  # worker._fact_rows stores "(no quote)" when the item had none


def _digest(v: str) -> str:
    return hashlib.sha256(v.encode("utf-8")).hexdigest()[:20]


def _direction(op: str | None) -> str:
    """'>=' and '>' are a minimum, '<=' and '<' a maximum: a min and a max of one metric are two covenants."""
    op = (op or "").strip()
    return "min" if op.startswith(">") else "max" if op.startswith("<") else op


def _anchor(f: dict) -> str:
    """dpsKey anchor of a non-financial covenant: its section and a digest of its quote. The quote is the cited
    sentences' own text (filled from the source, never typed by the model), so it stands for the anchor sentence and
    survives a renumbering of sentence ids; with no quote, the section; with neither, the fact's own item key."""
    quote = _quote(f)
    if not (f.get("clause") or "").strip() and not quote:
        return f"item:{f.get('item_key') or f['id']}"
    return f"{_section(f['clause'])}|{_digest(quote)}" if quote else _section(f["clause"])


# coarse families for the key: the model may name one ratio NET_LEVERAGE on one run and TOTAL_DEBT_TO_EBITDA on the next
_KEY_FAMILY = {"NET_LEVERAGE": "LEVERAGE", "DEBT_EBITDA": "LEVERAGE"}


def _metric_family(metric) -> str:
    """The family of a metric code (catalogue.measure: DSCR, INTEREST_COVER, LEVERAGE, ...), else the code itself."""
    from dps.extraction import catalogue

    fam = catalogue.measure(metric)
    # T-14: "CAPITAL_ADEQUACY" and "CAPITAL_ADEQUACY_RATIO" are one test (U07 sent both at >= 15%)
    return _KEY_FAMILY.get(fam, fam) if fam else re.sub(r"_ratio$", "", _canon_metric(metric))


_PIECE = re.compile(r"(?<=[.;:])\s+(?=\(?[A-Za-z0-9])")  # sentence and sub-item ends; "(90) days" stays whole
_SKIP = set("the a an and or of to in on for by with shall will must be is are any all its such that this".split())


def _content_words(s: str) -> set[str]:
    return {w for w in re.findall(r"[\w]{3,}", s.lower()) if w not in _SKIP}


def _anchor_text(f: dict) -> str:
    """The sentence (or lettered sub-item) of the cited text that holds this duty, normalised (punctuation and spaces
    collapsed, any script), first 120 characters. A paragraph often holds several duties: the piece whose words best
    match the duty is the anchor, so two duties in one paragraph stay two covenants. The text itself is the
    document's own, so it does not move with page numbers, sentence ids or the model's exact wording."""
    q = (f.get("quote") or "").strip()
    pieces = [p for p in _PIECE.split(q) if p and p.strip()] if q and _quote(f) else []
    if len(pieces) > 1:
        want = _content_words(str(f.get("str_value") or ""))
        best = max(pieces, key=lambda p: (len(want & _content_words(p)), -pieces.index(p)))
    else:
        best = q if _quote(f) else ""
    return re.sub(r"[\W_]+", " ", best.lower()).strip()[:120]  # any script's letters and digits (Arabic, Hindi, ...)


def _fact_basis(f: dict) -> str:
    """Basis (consolidated vs standalone) from source/reasons only, never model phrasing (R-05)."""
    for r in _reasons(f):
        if r.startswith("BASIS_FROM_SOURCE:"):
            return r.split(":", 2)[1].upper()
    q = _quote(f)
    has_c = bool(re.search(r"\bconsolidated\b", q))
    has_s = bool(re.search(r"\bstandalone\b", q))
    if has_c and not has_s:
        return "CONSOLIDATED"
    if has_s and not has_c:
        return "STANDALONE"
    return ""


_ENTITY_QUOTES = (
    ("BIL", re.compile(r"\bBIL\b|\bBombay\s+Burmah\b", re.I)),
    ("PROMOTER_GROUP", re.compile(r"\bPromoter\s+Group\b", re.I)),
    ("HOLDCO", re.compile(r"\bHold(?:co|ing\s+Company)\b", re.I)),
    ("GUARANTOR", re.compile(r"\bGuarantor\b", re.I)),
    ("PARENT", re.compile(r"\bParent\b", re.I)),
    ("TRANCHE_A", re.compile(r"\b(?:Tranche|Series|Facility)\s+[A1]\b", re.I)),
    ("TRANCHE_B", re.compile(r"\b(?:Tranche|Series|Facility)\s+[B2]\b", re.I)),
)


def _fact_entity(f: dict) -> str:
    """Distinct subject entity/tranche/subclause for covenants sharing section & family (e.g. U08 Promoter vs BIL)."""
    q_raw = str(f.get("quote") or "")
    tags = [name for name, rx in _ENTITY_QUOTES if rx.search(q_raw)]
    if tags:
        return ",".join(tags)
    return ""


def _covenant_key(f: dict) -> tuple[str, bool]:
    """(grouping key, financial). Owner decision 13 Dec 2026 (zero duplicates; R-05): derived from fixed document facts
    (section, metric family, exact comparison operator, basis, entity), never model prose or summary wording."""
    value = _exact(f)
    financial = bool(f["category"] == "financial" and f["metric_code"] and f["operator"] and value is not None)
    if financial:
        return "fin:" + json.dumps([_section(f["clause"]), _metric_family(f["metric_code"]),
                                    _canon_op(f["operator"]), _fact_basis(f), _fact_entity(f)],
                                   ensure_ascii=False), True  # fmt: skip
    if not (f.get("clause") or "").strip() and not _quote(f):
        return "text:" + json.dumps(["", f"item:{f.get('item_key') or f['id']}"], ensure_ascii=False), False
    # Two distinct duties in one sentence where one states a quantified metric limit (e.g. U08 2.1.10(h) BIL >= 45%
    # alongside free from Encumbrance) must not collapse onto the unquantified duty.
    if f.get("metric_code") and value is not None and f.get("operator"):
        return "text:" + json.dumps(
            [_section(f["clause"]), _anchor_text(f), _metric_family(f["metric_code"]), _canon_op(f["operator"])],
            ensure_ascii=False,
        ), False
    return "text:" + json.dumps([_section(f["clause"]), _anchor_text(f)], ensure_ascii=False), False


# ---------- dpsKey (V3 spec 11.3, decision D2) ----------
_OPS = {
    "<=": ("<=", "=<", "≤", "le", "lte", "max", "maximum", "at most", "not exceed", "no more than", "not more than"),
    ">=": (">=", "=>", "≥", "ge", "gte", "min", "minimum", "at least", "no less than", "not less than"),
    "<": ("<", "lt", "less than", "below"),
    ">": (">", "gt", "more than", "greater than", "above", "exceeds"),
    "=": ("=", "==", "eq", "equal", "equals"),
}
_OP_CANON = {alias: op for op, aliases in _OPS.items() for alias in aliases}
# one name per frequency (the V3 wire enum); read spellings fold onto it
_FREQ = {"DAILY": "DAILY", "WEEKLY": "WEEKLY", "MONTHLY": "MONTHLY", "QUARTERLY": "QUARTERLY",
         "HALF_YEARLY": "SEMI_ANNUAL", "SEMI_ANNUAL": "SEMI_ANNUAL", "SEMI_ANNUALLY": "SEMI_ANNUAL",
         "SEMIANNUAL": "SEMI_ANNUAL", "SEMIANNUALLY": "SEMI_ANNUAL", "ANNUAL": "ANNUAL", "ANNUALLY": "ANNUAL",
         "YEARLY": "ANNUAL", "AD_HOC": "AD_HOC", "ONCE": "ONCE", "AT_CLOSE": "AT_CLOSE"}  # fmt: skip


def _many(v) -> list:
    return list(v) if isinstance(v, list | tuple | set | frozenset) else [v]


def _canon_op(op) -> str:
    """'<=', 'le', 'not exceed' -> '<='; several (a schedule's rows) -> their sorted set; unknown -> upper case."""
    out = set()
    for o in _many(op):
        t = " ".join(str(o or "").strip().lower().split())
        if t:
            out.add(_OP_CANON.get(t, t.upper()))
    return ",".join(sorted(out))


def _canon_thresh(v) -> str:
    """One string per number: 4.5, 4.50, '4.50:1.00' and '4.5x' -> '4.5'; '$1,000,000' -> '1000000'. Several (a
    schedule's rows) -> their sorted set. Text that holds no number is kept normalised."""
    from decimal import Decimal, InvalidOperation

    from dps.values import numbers

    out = set()
    for x in _many(v):
        if x is None or str(x).strip() == "":
            continue
        try:
            d = Decimal(str(x).strip())
        except InvalidOperation:
            tags = [t for t in numbers.tag_sentence("k", str(x), [0]) if t.value is not None]
            d = tags[0].value if tags else None
        out.add(format(d.normalize(), "f") if d is not None else _norm(x))
    return ",".join(sorted(out))


def _canon_metric(metric) -> str:
    return re.sub(r"[\s\-]+", "_", _norm(metric))


def _canon_freq(freq) -> str:
    t = re.sub(r"[\s\-]+", "_", str(freq or "").strip().upper())
    return _FREQ.get(t, t)


def compute_dps_key(cp_id, category, metric, op, thresh, freq, anchor) -> str:
    """SHA-256(cp_id|category|norm_metric|norm_op|norm_thresh|norm_freq|anchor)[:32], lower-case hex (decision D2):
    the same covenant gets the same key on every run whatever the model's title, summary or phrasing; a different
    threshold, bound, frequency, metric or anchor is a different key. `op` and `thresh` may be lists (a financial
    covenant's schedule rows). Anchor: the section for a financial covenant (its step-down rows stay one covenant),
    the section and quote digest for any other (see _anchor)."""
    parts = [
        _norm(cp_id),
        _norm(category),
        _canon_metric(metric),
        _canon_op(op),
        _canon_thresh(thresh),
        _canon_freq(freq),
        _norm(anchor),
    ]
    raw = "|".join(p.replace("|", "/") if k < 6 else p for k, p in enumerate(parts))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _group_key(cp_id, key: str, fs: list[dict], financial: bool, schedule: list[dict]) -> str:
    """The dpsKey of one covenant group: SHA-256(cp_id|group key)[:32], lower-case hex (see _covenant_key)."""
    return hashlib.sha256(f"{_norm(cp_id)}|{key}".encode()).hexdigest()[:32]


def _split_same_dates(groups: dict[str, list[dict]], fin: dict[str, bool]) -> None:
    """Two different covenants can share section, term and direction (a borrower and a holdco leverage test in one
    section): their rows cover the same dates with different limits. Such a group is split, in document order, and
    every later part gets a running number ("#2", "#3"); the same document always gives the same order."""
    for key in [k for k in groups if fin.get(k)]:
        parts: list[list[dict]] = []
        for f in sorted(groups[key], key=lambda f: (f.get("page_no") or 0, _quote(f), str(f.get("id")))):
            slot = (_iso(f.get("effective_from")), _iso(f.get("effective_to")))
            val = _exact(f)
            for part in parts:
                if not any((_iso(g.get("effective_from")), _iso(g.get("effective_to"))) == slot and _exact(g) != val
                           for g in part):  # fmt: skip
                    part.append(f)
                    break
            else:
                parts.append([f])
        if len(parts) > 1:
            groups[key] = parts[0]
            for n, part in enumerate(parts[1:], 2):
                groups[f"{key}#{n}"] = part
                fin[f"{key}#{n}"] = True


def change_op(f: dict) -> str | None:
    """A change fact's operation, from its JSON summary (str_value); a change carrying a metric, operator and value
    without a readable op is a THRESHOLD change (its new threshold is in the fact); else None."""
    try:
        op = json.loads(f.get("str_value") or "{}").get("op")
    except (ValueError, AttributeError):
        op = None
    if op:
        return str(op).upper()
    return "THRESHOLD" if f.get("metric_code") and f.get("operator") and f.get("num_value") is not None else None


def _reasons(f: dict) -> list[str]:
    try:
        return [str(r) for r in json.loads(f.get("reasons_json") or "[]")]
    except ValueError:
        return []


def _cadence(fs: list[dict]) -> tuple[str, str | None]:
    read = Counter(re.sub(r"[\s\-]+", "_", str(f["frequency"]).strip().upper()) for f in fs if f.get("frequency"))
    return CADENCE.get(read.most_common(1)[0][0], ("CUSTOM", None)) if read else ("CUSTOM", None)


def _note(f: dict, what: str) -> str:
    return f"{what} (clause {f.get('clause') or '-'}, page {f.get('page_no') or '-'})"


def _plan(facts: list[dict]):
    """(groups, financial-by-key, notes): which facts become which covenant row, and what is told to the user instead
    of being sent (blockers, and change operations that are not covenant changes)."""
    groups: dict[str, list[dict]] = {}
    fin: dict[str, bool] = {}
    notes: list[str] = []
    seen_sec_summary: dict[tuple[str, str], str] = {}
    for f in facts:
        kind = f["fact_kind"]
        if kind == "blocker":  # a reason the job could not finish (redline exhibit): never a covenant
            notes.append(_note(f, f"Blocker: {f.get('str_value') or f.get('quote')}"))
            continue
        if kind == "representation" or "REPRESENTATION" in _reasons(f) or "REPRESENTATION_SECTION" in _reasons(f):
            # R-01: Never drop an item that has a financial metric and a value: keep it with needsCheck=true and
            # reason REPRESENTATION_SECTION. Pure non-financial representations stay in job notes only.
            if not (bool(f.get("metric_code")) and f.get("num_value") is not None):
                notes.append(_note(f, "Representation/Warranty clause: shown for review, not a covenant"))
                continue
        if kind not in ("obligation", "change", "representation"):
            continue
        if kind == "obligation" and _PRICING_METRIC.match(str(f.get("metric_code") or "").upper()):  # A-07 pricing
            notes.append(_note(f, f"Pricing term ({f.get('metric_code')}): not a covenant"))
            continue
        if kind == "change":
            op = change_op(f)
            if CHANGE_STATUS.get(op or "") is None:
                notes.append(_note(f, f"{op or 'Unreadable change'}: shown for review, not a covenant change"))
                continue
        key, financial = _covenant_key(f)
        # A-12: merge identical normalized non-financial obligations within the same section (e.g. repeated CP items)
        if (
            not financial
            and f.get("num_value") is None
            and f.get("effective_from") is None
            and f.get("effective_to") is None
        ):
            norm_str = _norm(f.get("str_value") or _anchor_text(f))
            sec = _section(f.get("clause"))
            if norm_str:
                dup_sig = (sec, norm_str[:160])
                if dup_sig in seen_sec_summary:
                    key = seen_sec_summary[dup_sig]
                else:
                    seen_sec_summary[dup_sig] = key
        groups.setdefault(key, []).append(f)
        fin[key] = fin.get(key, False) or financial
    _split_same_dates(groups, fin)
    return groups, fin, list(dict.fromkeys(notes))


def job_notes(facts: list[dict]) -> list[str]:
    """What DPS tells the user in the job's message instead of sending it as a covenant (see _plan)."""
    return _plan(facts)[2]


def _now_row(schedule: list[dict], today_s: str) -> dict | None:
    """The threshold in force today; when no row covers today, the latest row already started; when every row is in
    the future, the earliest."""
    if not schedule:
        return None
    start = [r for r in schedule if (r["from"] or "0000") <= today_s]
    live = [r for r in start if today_s <= (r["to"] or "9999")]
    pick = live or start
    return max(pick, key=lambda r: r["from"] or "0000") if pick else schedule[0]


def _next_row(schedule: list[dict], now_row: dict | None) -> dict | None:
    """The first later row of a step-down schedule whose limit differs from today's, or None."""
    if not now_row:
        return None
    after = [r for r in schedule if (r["from"] or "0000") > (now_row["from"] or "0000")]
    return next((r for r in after if (r["operator"], r["value"]) != (now_row["operator"], now_row["value"])), None)


def _locator(f: dict) -> str | None:
    return next((r.split(":", 1)[1] for r in _reasons(f) if r.startswith("SOURCE_LOCATOR:")), None)


def _boxes(f: dict) -> list:
    """The fact's highlight box(es): Parser Version One's [x0, y0, x1, y1] in PDF points, origin top-left."""
    try:
        box = json.loads(f.get("bbox") or "null")
    except ValueError:
        return []
    return [box] if isinstance(box, list) and len(box) == 4 else []


def covenant_items(facts: list[dict], dps_job: dict, job: dict, today: date | None = None) -> list[dict]:
    """The callback rows only (see covenant_rows)."""
    return [row for row, _ in covenant_rows(facts, dps_job, job, today)]


# "by replacing '3.50' with '4.00'", "by deleting "X" and substituting "Y"", "is amended from 3.50 to 4.00"
_REPLACED = re.compile(
    r"(?:replac\w*|delet\w*|substitut\w*)\s+(?:the\s+)?(?:figure|number|amount|ratio|words?|text|reference\s+to)?\s*"
    r"[\"“'‘]([^\"”'’]{1,200})[\"”'’]\s*(?:\)\s*)?(?:with|and\s+substitut\w*|and\s+insert\w*)\s+(?:the\s+)?"
    r"(?:figure|number|amount|ratio|words?|text)?\s*[\"“'‘]([^\"”'’]{1,200})[\"”'’]"
    r"|amended\s+from\s+([\d.,:x ]+?)\s+to\s+([\d.,:x ]+?)(?=[\s.;,]|$)",
    re.I,
)
_SECTION_REF = re.compile(r"(?:Sections?\s+|(?:,|\band\b|\bor\b)\s*)(\d+(?:\.\d+)+(?:\([a-z0-9]{1,4}\))*)", re.I)


def _printed_old_new(f: dict, js: dict) -> tuple[str | None, str | None]:
    """The old and new wording when the amendment prints both ("replacing '3.50' with '4.00'"); (None, None) else.
    Only the document's own words: nothing is guessed."""
    for text in (js.get("new_text"), f.get("quote")):
        m = _REPLACED.search(str(text or ""))
        if m:
            old, new = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
            return old.strip(), new.strip()
    return None, None


def _norm_sec_ref(ref: str) -> str:
    return re.sub(r"^(?:sections?|clauses?|articles?|paragraphs?)\s+", "", ref.strip(), flags=re.I).strip()


def _waived_sections(f: dict, js: dict) -> list[str]:
    """Every section a waiver names in the waiver clause ("Section 6.10(a) or 6.10(b)" -> ["6.10(a)", "6.10(b)"]).
    Excludes sections cited only in recitals before the waiver verb and deduplicates normalized section numbers."""
    q = str(f.get("quote") or "")
    tail = re.search(
        r"\b(?:hereby\s+(?:irrevocably\s+)?waives?|waiver\s+of|not\s+be\s+required\s+to\s+comply\s+with)\b",
        q,
        re.I,
    )
    scope = q[tail.start() :] if tail else q
    found = [_norm_sec_ref(m.group(1)) for m in _SECTION_REF.finditer(scope)]
    first = _norm_sec_ref(str(js.get("target") or f.get("clause") or ""))
    return list(dict.fromkeys(([first] if first else []) + found))[:CAP_LIST]


_WAIVER_CONDITION = re.compile(r"\bwaiver\b|\bwaived\b|waiver period", re.I)


def _whole_agreement_restatement(f: dict) -> bool:
    """A change fact that restates the whole agreement ("amended to read as set out in Annexure A"): AMEND_RESTATE
    whose target names no clause number."""
    if f.get("fact_kind") != "change" or change_op(f) != "AMEND_RESTATE":
        return False
    try:
        js = json.loads(f.get("str_value") or "{}")
    except ValueError:
        js = {}
    target = str((js.get("target") if isinstance(js, dict) else None) or f.get("clause") or "")
    return not re.search(r"\d", target)


def _change_detail(f: dict) -> dict:
    """One amendment change as agreed for the reviewer (A1): operation, section(s), old and new wording, effective
    date, the waived period, page and the exact sentence. DPS only extracts what the amendment says (owner, 13 Dec
    2026): old only when printed, new only the amended value or wording, a waiver names every waived section.
    CTS (maker-checker) compares with its own covenant and applies it."""
    try:
        js = json.loads(f.get("str_value") or "{}")
    except ValueError:
        js = {}
    if not isinstance(js, dict):  # a summary that happens to be valid JSON ("5", "[1]") is not a change record
        js = {}
    op = change_op(f)
    printed_old, printed_new = _printed_old_new(f, js)
    # the instruction's lead-in ("is amended to read as follows:", "replaced with the following:") is not the new text
    new_text = re.sub(r"^\s*(?:as follows|with the following)\s*:?\s*", "", str(js.get("new_text") or ""), flags=re.I)
    if op == "WAIVE" or op == "DELETE":
        new = None  # a waiver or a deletion has no new wording (DPS bug file point 8)
    else:
        new = (
            js.get("new_words")
            or printed_new
            or (f"{js.get('metric')} {js.get('operator')} {js.get('threshold')}" if js.get("metric") else None)
            or (new_text if op in ("AMEND_RESTATE", "INSERT") else None)  # the restated clause itself
        )
    old = js.get("old_words") or printed_old
    sections = _waived_sections(f, js) if op == "WAIVE" else [js.get("target") or f.get("clause")]
    operation = OPERATION.get(op or "", op)
    if op == "THRESHOLD" and _WAIVER_CONDITION.search(f.get("quote") or ""):
        # NEW-BUGS 17 (Enhabit): a limit the waiver itself imposes for the waived period ("... without giving effect to
        # the waiver ..., the Revolving Loans shall not exceed $230,000,000") is a NEW temporary condition, not a change
        # of an existing covenant
        operation = "ADD"
    return {
        "factId": f["id"],
        "operation": operation,  # UPDATE, DELETE, WAIVE, ADD
        "op": op,  # DPS's own finer name (THRESHOLD, AMEND_RESTATE, REPLACE_WORDS, ...)
        "section": sections[0] if sections else None,
        "sections": [s for s in sections if s],
        "old": old and str(old)[:CAP_QUOTE],
        "new": new and str(new)[:CAP_QUOTE],
        "effectiveDate": _iso(f.get("effective_from")),
        "waivedPeriod": _iso(f.get("as_of_date")) if op == "WAIVE" else None,
        "page": f["page_no"],
        "quote": (f.get("quote") or "")[:CAP_QUOTE],
    }


def _term(fs: list[dict]) -> str | None:
    """The covenant's name as printed in its sentence (TERM:, checked word for word by the gates), if any."""
    for f in fs:
        for r in _reasons(f):
            if r.startswith("TERM:"):
                return r[5:][:200]
    return None


def _sanity(schedule: list[dict]) -> tuple[list[dict], list[str]]:
    """R4 (V3 spec 11.1) on a covenant's dated thresholds: a placeholder date (0001-01-01, 1900-01-01, 1970-01-01,
    9999-12-31) is never printed in a loan document, so it is dropped, never sent; a row that starts after it ends,
    and two different thresholds with the same bound for the same period (two packs read the covenant differently),
    are held for a check. Returns (schedule, reasons)."""
    why: list[str] = []
    rows = []
    for r in schedule:
        r = dict(r)
        for side in ("from", "to"):
            if r[side] in DEFAULT_DATES:
                why.append(f"R4_DEFAULT_DATE:{r[side]}")
                r[side] = None
        if r["from"] and r["to"] and r["from"] > r["to"]:
            why.append(f"R4_START_AFTER_END:{r['from']}>{r['to']}")
        rows.append(r)
    seen: dict[tuple, set] = {}
    for r in rows:
        seen.setdefault((r["from"], r["to"], _direction(r["operator"])), set()).add(str(r["value"]))
    for (frm, to, _), values in seen.items():
        if len(values) > 1:
            why.append(f"R4_THRESHOLD_CONFLICT:{frm or '-'}|{to or '-'}|{','.join(sorted(values))}"[:120])
    return rows, list(dict.fromkeys(why))


DEFAULT_DATES = {"0001-01-01", "1900-01-01", "1970-01-01", "9999-12-31"}


def _resolved(metric: str | None, fs: list[dict], definitions) -> dict:
    """The resolver's evidence (V3 spec 11.2) for a covenant with a metric: the defined terms its printed name and
    quotes use, expanded to depth 3, and the registered formula of the metric as a checked AST."""
    from dps.extraction.financials import DERIVED
    from dps.rules import resolver

    formula = DERIVED.get(metric or "", (None,))[0]
    return resolver.evidence(metric, [_term(fs) or "", *(f.get("quote") or "" for f in fs[:CAP_LIST])], definitions,
                             formula)  # fmt: skip


def covenant_rows(
    facts: list[dict], dps_job: dict, job: dict, today: date | None = None, definitions: dict | None = None
) -> list[tuple[dict, dict]]:
    """DPS's findings as (callback row, evidence row) pairs, one per covenant. The callback row carries the covenant
    and a small snapshotJson with the evidenceId; the evidence row (cov_dps_evidence.detail_json) carries the proof,
    the covenant as written, the dated threshold schedule, the amendment changes and the "please check" reasons.
    DPS has no approved covenants (meetings 9-10 Dec 2026): every covenant and every change is sent as extracted.
    Blockers and operations that are not covenant changes are never rows (see job_notes).
    `definitions`: the document's definition index (resolver.index_definitions); with it, and DPS_RESOLVER on, each
    covenant with a metric carries its definitions and formula AST in its evidence row."""
    from dps.rules import resolver

    today_s = (today or date.today()).isoformat()
    groups, fin, _ = _plan(facts)
    # One threshold table read twice (an amendment's change instruction and its restated table rows: NV5 amendment p3,
    # clause "Section 7.11(a)" and clause "1") is one covenant: financial groups of the same metric and bound whose
    # threshold rows cite exactly the same sentences with the same values are merged.
    # A-13: merge financial covenants of the same metric family + direction + exact schedule across sections
    # (e.g. recital + clause + schedule restating Security Cover >= 1.0x), keeping all evidence locations in one row.
    seen_fin_cross: dict[tuple, str] = {}
    for key in sorted(list(groups)):
        if not fin.get(key):
            continue
        rows = [f for f in groups[key] if _exact(f) is not None and f["operator"]]
        if not rows or not rows[0].get("metric_code"):
            continue
        val_sig = frozenset(
            (
                _iso(f.get("effective_from")),
                _iso(f.get("effective_to")),
                str(_exact(f)),
                _canon_op(f["operator"]),
                str(f.get("currency") or ""),
            )
            for f in rows
        )
        sig = (
            _metric_family(rows[0]["metric_code"]),
            _canon_op(rows[0]["operator"]),
            _fact_basis(rows[0]),
            _fact_entity(rows[0]),
            val_sig,
        )
        if sig in seen_fin_cross and seen_fin_cross[sig] in groups:
            groups[seen_fin_cross[sig]] += groups.pop(key)
            fin.pop(key, None)
        else:
            seen_fin_cross[sig] = key
    if (dps_job.get("workflow") or "").lower() == "amendment":
        # DPS bug file point 8 (MUFG live run, 14 Dec 2026): "the Facility Agreement is amended to read as set out in
        # Annexure A" restates the WHOLE agreement; it names no clause, so it is not a change a reviewer can apply.
        # The covenants the annexure really changes are sent as their own rows; the wrapper instruction is not.
        wrapper = [k for k, fs in groups.items() if fs and all(_whole_agreement_restatement(f) for f in fs)]
        if wrapper and len(wrapper) < len(groups):
            for k in wrapper:
                groups.pop(k)
        # DPS bug file point 8: an amendment sends only the clauses it changes. A restated clause the amendment does
        # not change (a deed that restates the whole agreement) is not a change: it is not sent as a covenant row
        restated = [k for k, fs in groups.items() if not any(f["fact_kind"] == "change" for f in fs)]
        if restated and len(restated) < len(groups):
            for k in restated:
                groups.pop(k)
    out = []
    for key, fs in groups.items():
        rows = [f for f in fs if _exact(f) is not None and f["operator"]] if fin[key] else []
        schedule = sorted(
            ({"from": _iso(f["effective_from"]), "to": _iso(f["effective_to"]), "operator": f["operator"],
              "value": _exact(f), "currency": f["currency"], "fact_id": f["id"]} for f in rows),
            key=lambda r: r["from"] or "0000",
        )  # fmt: skip
        dated = {}  # one row per dated threshold (a table read twice gives each row twice)
        for r in schedule:
            dated.setdefault((r["from"], r["to"], r["operator"], r["value"], r["currency"]), r)
        schedule, r4 = _sanity(list(dated.values()))
        now_row = _now_row(schedule, today_s)
        metric = next((f["metric_code"] for f in fs if f["metric_code"]), None)
        flags = [check(f, dps_job) for f in fs]
        frequency, _ = _cadence(fs)
        ops = [change_op(f) for f in fs if f["fact_kind"] == "change"]
        status = max((CHANGE_STATUS[o] for o in ops if CHANGE_STATUS.get(o or "")), key=STATUS_RANK.get,
                     default="ACTIVE")  # fmt: skip
        condition = f"{metric} {now_row['operator']} {now_row['value']}" if now_row else None
        text = next((f["str_value"] for f in fs if f["str_value"] and f["fact_kind"] != "change"), None)
        if text:
            text = re.sub(r"\b(days?|months?|years?)\s+\1\b", r"\1", text, flags=re.I)
        alt_limits = None
        for f in fs:
            for rs in _reasons(f):
                if rs.startswith("COMPOUND_LIMITS:"):
                    try:
                        alt_limits = json.loads(rs.split(":", 1)[1])
                    except ValueError:
                        pass
                    break
            if alt_limits:
                break
        precedent = any("CONDITION_PRECEDENT" in _reasons(f) for f in fs)
        dps_key = _group_key(job["cp_id"], key, fs, fin[key], schedule)
        evidence_id = str(uuid.uuid5(NS, f"{job['job_id']}|{dps_key}"))  # the same id on every retry of this job
        needs_check = any(n for n, _ in flags) or bool(r4)
        missing_fin_val = fin[key] and (now_row is None or now_row.get("value") is None)
        redacted_reasons = ["VALUE_NOT_STATED"] if missing_fin_val else []
        if redacted_reasons:
            needs_check = True
        nxt = _next_row(schedule, now_row)
        step_down = [f"STEP_DOWN_NEXT: {nxt['operator']} {nxt['value']} from {nxt['from']}"] if nxt else []
        needs_check = needs_check or bool(step_down)  # a later, different limit is coming: the reviewer must see it
        fin_row = fin[key] or any(f.get("category") == "financial" and f.get("metric_code") for f in fs)
        detail = {
            "evidenceId": evidence_id,
            "dpsKey": dps_key,
            "source": "DPS",
            "ctsJobId": job["job_id"],
            "cpId": job["cp_id"],
            "docId": job["doc_id"],
            "term": _term(fs),  # the covenant's name as printed ("Consolidated Leverage Ratio")
            "category": "financial" if fin_row else "non_financial",
            "metric": metric if fin_row else None,
            "conditionExpression": condition,
            "conditionType": "PRECEDENT" if precedent else "SUBSEQUENT",
            "status": status,  # what an amendment does to the covenant (ACTIVE, SUSPENDED = waived, EXPIRED = deleted)
            "thresholdSchedule": schedule,
            "changes": [_change_detail(f) for f in fs if f["fact_kind"] == "change"][:CAP_LIST],
            "evidence": [
                {
                    "factId": f["id"],
                    "page": f["page_no"],  # 1 = first page of the file
                    "pageSize": None,  # filled by the bridge from the file (PDF points)
                    "boxes": _boxes(f),
                    "quote": (f["quote"] or "")[:CAP_QUOTE],
                    "section": _section(f["clause"]) or None,
                    "clause": f["clause"],
                    "locator": _locator(f),  # Word block, Excel cell or CSV row of a native file
                }
                for f in fs[:CAP_LIST]
            ],  # fmt: skip
            "text": text and text[:CAP_TEXT],
            "needsCheck": needs_check,
            "checkReasons": (redacted_reasons + r4 + step_down + sorted({r for _, rs in flags for r in rs}))[:CAP_LIST],
            "dpsJob": {"id": dps_job["id"], "state": dps_job["state"], "stage": dps_job.get("stage")},
        }
        if metric and resolver.enabled():
            detail["resolver"] = _resolved(metric, fs, definitions)
        if alt_limits:
            detail["alternativeLimits"] = alt_limits
        snap = {"source": "DPS", "evidenceId": evidence_id, "dpsKey": dps_key, "needsCheck": needs_check}
        # the dates of the limit in force today (not the end of the whole schedule): CTS must know when it expires
        start, end = (now_row["from"], now_row["to"]) if now_row else (None, None)
        if start and end and start > end:  # R4: a covenant that ends before it starts is not sent with those dates
            start = end = None
        row = {
            "frequency": frequency,
            "startDate": start,
            "endDate": end,
            "snapshotJson": json.dumps(snap),
            "conditionExpression": condition,
            # as the loan document states it (B5, meeting 10 Dec 2026): a condition precedent to drawdown or a
            # covenant in force after it
            "conditionType": detail["conditionType"],
            "classification": "EXTERNAL",  # every covenant of a loan document is imposed on the borrower (B6)
            "effectiveDate": f"{start}T00:00:00Z" if start else None,
            "maturityDate": f"{end}T00:00:00Z" if end else None,
        }
        out.append((row, detail))
    keys = [d["dpsKey"] for _, d in out]
    if len(set(keys)) != len(keys):  # CTS would keep one of two rows for the same covenant
        raise AssertionError(f"duplicate dpsKey in one request: {sorted(keys)}")
    return sorted(out, key=lambda x: x[1]["dpsKey"])


_COVENANT_WORDS = re.compile(
    r"\b(?:ratio|leverage|coverage|cover|ebitda|ebit|net\s+worth|indebtedness|debt|interest|liquidity|capital\s+"
    r"expenditure|capex|dividend|distribution|covenant|financial|shall\s+not|shall\s+maintain|not\s+permit|"
    r"not\s+exceed|at\s+least|less\s+than|greater\s+than|minimum|maximum|threshold)\b",
    re.I,
)


def covenant_mark(ch: dict) -> bool:
    """A redline mark worth a change row (NEW-BUGS 14, EverCommerce live run): at least four words and covenant
    vocabulary. Numbering ("(d)"), page artefacts ("16+162"), definitions and loan mechanics are not covenant changes;
    they are counted in one job note instead of 30 rows the reviewer must dismiss."""
    text = f"{ch.get('old') or ''} {ch.get('new') or ''}"
    return len(re.findall(r"[A-Za-z]{2,}", text)) >= 4 and bool(_COVENANT_WORDS.search(text))


def redline_rows(changes: list[dict], dps_job: dict, job: dict) -> list[tuple[dict, dict]]:
    """One CTS change row per redline mark of a conformed amendment (parsing/redline.py): deleted text (old) and
    inserted text (new) exactly as the page shows them. UPDATE when both are marked, DELETE for a deletion alone, ADD
    for an insertion alone. Every row is flagged for review (REDLINE_CHANGE): the marks were read by OCR."""
    out = []
    for ch in changes:
        op = "UPDATE" if ch.get("old") and ch.get("new") else "DELETE" if ch.get("old") else "ADD"
        anchor = re.sub(r"[\W_]+", " ", f"{ch.get('old') or ''}|{ch.get('new') or ''}".lower()).strip()[:120]
        dps_key = hashlib.sha256(f"{_norm(job['cp_id'])}|redline:{ch['page']}|{anchor}".encode()).hexdigest()[:32]
        evidence_id = str(uuid.uuid5(NS, f"{job['job_id']}|{dps_key}"))
        change = {"factId": None, "operation": op, "op": f"REDLINE_{op}", "section": None, "sections": [],
                  "old": (ch.get("old") or None) and ch["old"][:CAP_QUOTE],
                  "new": (ch.get("new") or None) and ch["new"][:CAP_QUOTE], "effectiveDate": None,
                  "waivedPeriod": None, "page": ch["page"], "quote": (ch.get("quote") or "")[:CAP_QUOTE]}  # fmt: skip
        detail = {
            "evidenceId": evidence_id, "dpsKey": dps_key, "source": "DPS", "ctsJobId": job["job_id"],
            "cpId": job["cp_id"], "docId": job["doc_id"], "term": None, "category": "non_financial", "metric": None,
            "conditionExpression": None, "conditionType": "SUBSEQUENT",
            "status": "EXPIRED" if op == "DELETE" else "ACTIVE", "thresholdSchedule": [], "changes": [change],
            "evidence": [{"factId": None, "page": ch["page"], "pageSize": None, "boxes": ch.get("boxes") or [],
                          "quote": change["quote"], "section": None, "clause": None, "locator": None}],
            "text": f"{change['old'] or ''} -> {change['new'] or ''}"[:CAP_TEXT], "needsCheck": True,
            "checkReasons": ["REDLINE_CHANGE: read from strike-through / underline marks by OCR"],
            "dpsJob": {"id": dps_job["id"], "state": dps_job["state"], "stage": dps_job.get("stage")},
        }  # fmt: skip
        snap = {"source": "DPS", "evidenceId": evidence_id, "dpsKey": dps_key, "needsCheck": True}
        row = {"frequency": "CUSTOM", "startDate": None, "endDate": None, "snapshotJson": json.dumps(snap),
               "conditionExpression": None, "conditionType": "SUBSEQUENT", "classification": "EXTERNAL",
               "effectiveDate": None, "maturityDate": None}  # fmt: skip
        out.append((row, detail))
    seen: set[str] = set()
    return [(r, d) for r, d in out if not (d["dpsKey"] in seen or seen.add(d["dpsKey"]))]


STAGING_KIND = {"observation": "figure", "obligation": "statement", "printed_level": "printed_threshold"}


def staging_items(facts: list[dict], dps_job: dict, monitoring: bool = False) -> list[dict]:
    """PROPOSAL (A2, staging-values): each monitoring figure with its exact value, period, page, sentence and
    "please check" flag.
    For a monitoring document (certificate, statements) every finding goes here with its kind: a figure, a statement
    the certificate makes ("covenants complied", the test date) or a printed threshold. A monitoring document never
    proposes covenants (demo printout, 9 Dec 2026: certificate statements were sent as covenant rows)."""
    out = []
    for f in facts:
        if monitoring:
            kind = STAGING_KIND.get(f["fact_kind"])
        else:
            kind = "figure" if f["fact_kind"] == "observation" else None
        if kind is None:
            continue
        needs, why = check(f, dps_job)
        if kind == "statement" and f.get("metric_code") is None and _exact(f) is None:
            # R-10: non-numeric statement declarations in values must stay flagged for human review
            needs = True
            why = sorted({*why, "STATEMENT_REQUIRES_CONFIRMATION"})
        out.append({"key": f["item_key"], "kind": kind, "metric": f["metric_code"], "valueExact": _exact(f),
                    "asOfDate": _iso(f["as_of_date"]), "currency": f["currency"], "scale": f["scale"],
                    "page": f["page_no"], "quote": f["quote"], "needsCheck": needs, "checkReasons": why,
                    "summary": f["str_value"], "dpsFactId": f["id"]})  # fmt: skip
    return _guard_figures(out)


def _summary_field(row: dict, key: str) -> str:
    try:
        v = json.loads(row.get("summary") or "{}")
    except (TypeError, ValueError):
        return ""
    return str(v.get(key) or "") if isinstance(v, dict) else ""


def _flag(row: dict, reason: str) -> None:
    row["needsCheck"] = True
    if reason not in row["checkReasons"]:
        row["checkReasons"] = sorted({*row["checkReasons"], reason})[:CAP_LIST]


_AMOUNT_METRIC = re.compile(
    r"EBITDA|EBIT\b|REVENUE|TURNOVER|SALES|DEBT|BORROWING|ASSETS|LIABILIT|EQUITY|NET_WORTH|CASH|"
    r"INCOME|PROFIT|EXPENSE|COSTS?\b|CAPEX|PAYABLE|AMOUNT"
)
_RATIO_METRIC = re.compile(r"RATIO|COVER|MARGIN|LEVERAGE|GEARING|PERCENT|_PCT|MULTIPLE|_TO_|YIELD|RATE\b|SHARE")


def _guard_figures(rows: list[dict]) -> list[dict]:
    """T-02: deterministic checks on reported figures, independent of how the model labelled them.
    - one metric, entity, basis and date with more than one value: every one of them is held (CERT_VALUE_CONFLICT;
      U13 saved seven different EBITDA figures for one entity and date, one of them a percentage share)
    - a large figure with neither currency nor scale: its unit is unknown (CERT_UNIT_UNVERIFIED; U12 p7 printed
      in GBP thousands was saved as 375698 with no unit)"""
    groups: dict[tuple, set] = {}
    for r in rows:
        if r["kind"] != "figure" or not r.get("metric") or r.get("valueExact") is None:
            continue
        key = (r["metric"], _summary_field(r, "entity").lower(), _summary_field(r, "basis").lower(), r.get("asOfDate"))
        groups.setdefault(key, set()).add(str(r["valueExact"]))
    for r in rows:
        if r["kind"] != "figure" or r.get("valueExact") is None:
            continue
        key = (r["metric"], _summary_field(r, "entity").lower(), _summary_field(r, "basis").lower(), r.get("asOfDate"))
        if r.get("metric") and len(groups.get(key, ())) > 1:
            _flag(r, "CERT_VALUE_CONFLICT")
        try:
            big = abs(float(r["valueExact"])) >= 1000
        except (TypeError, ValueError):
            big = False
        amount = bool(_AMOUNT_METRIC.search(r.get("metric") or "")) and not _RATIO_METRIC.search(r.get("metric") or "")
        if (big and r.get("scale") in (None, "", "UNITS") or amount) and not r.get("currency"):
            _flag(r, "CERT_UNIT_UNVERIFIED")
    return rows


# CTS's callback rules (UpsertIntermediateCovenantsRequest + AppliedCovenantIntermediate, CTS build of 8 Dec 2026).
# Every row of every batch is checked before the first batch is sent, so CTS never keeps half a job (A6).
CTS_FREQUENCY = {"DAILY", "WEEKLY", "MONTHLY", "QUARTERLY", "YEARLY", "CUSTOM"}
CTS_CONDITION_TYPE = {"PRECEDENT", "SUBSEQUENT"}
CTS_CLASSIFICATION = {"EXTERNAL", "INTERNAL"}
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_INSTANT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")


def precheck_items(items: list[dict]) -> list[str]:
    """Problems CTS would refuse, as "row N: field ..." texts (empty when every row is acceptable). Dates may be
    empty (D3 / B11: DPS sends only printed dates); when present they must be well formed."""
    bad = []
    for n, it in enumerate(items, 1):
        if it.get("frequency") not in CTS_FREQUENCY:
            bad.append(f"row {n}: frequency {it.get('frequency')!r} is not a CTS value")
        snap = it.get("snapshotJson") or ""
        if not snap.strip() or len(snap) > 4000:
            bad.append(f"row {n}: snapshotJson must be 1-4000 characters")
        if len(it.get("conditionExpression") or "") > 2000:
            bad.append(f"row {n}: conditionExpression is longer than 2000 characters")
        if it.get("conditionType") not in (None, *CTS_CONDITION_TYPE):
            bad.append(f"row {n}: conditionType {it.get('conditionType')!r} is not a CTS value")
        if it.get("classification") not in (None, *CTS_CLASSIFICATION):
            bad.append(f"row {n}: classification {it.get('classification')!r} is not a CTS value")
        for k in ("startDate", "endDate"):
            if it.get(k) is not None and not _ISO_DATE.match(str(it[k])):
                bad.append(f"row {n}: {k} {it[k]!r} is not a yyyy-mm-dd date")
        for k in ("effectiveDate", "maturityDate"):
            if it.get(k) is not None and not _ISO_INSTANT.match(str(it[k])):
                bad.append(f"row {n}: {k} {it[k]!r} is not an ISO instant")
    return bad
