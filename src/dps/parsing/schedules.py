"""Repayment schedules (scheduled payments), read deterministically from the page text.

A repayment schedule is a table of dates and amounts ("Repayment Date | Repayment Instalment (AED)"). Its rows are
scheduled payments, not threshold tests: each row is "on <date> the Borrower pays <amount>", operator "=", dated to
that day, linked to the clause that imposes the schedule (AED 440m: 6.1.1 "repay ... the relevant Repayment Instalment
on each Repayment Date"). The model's reading of such a table is replaced, because it is not reliable on a long
table (AED 440m Schedule 6: read as 23 rows in one run and 30 items with "≥" in another).

The text layer may print a table's last rows as a block of dates followed by a block of amounts; dates without an
amount are queued and paired in order with the amount-only lines that follow. If the counts differ, the rows are
not paired: they are returned as findings for review, never guessed. A table may continue on the next page without
its header; when that page's text layer is letter-spaced (one character per line, AED 440m page 144), it is read
with every space removed. Reconciliation then requires each row to be a row of a parser table the parser passed, or,
where the parser built no table, the date immediately followed by the amount in the parser's own text.
"""

from __future__ import annotations

import calendar
import re
from datetime import date

_MON = "January|February|March|April|May|June|July|August|September|October|November|December"
_DATE = re.compile(rf"^(\d{{1,2}})\s+({_MON})\s+(\d{{4}})$")
_DATE_AMOUNT = re.compile(rf"^(\d{{1,2}}\s+(?:{_MON})\s+\d{{4}})\s+(\(?\d[\d,]*(?:\.\d+)?\)?)$")
_AMOUNT = re.compile(r"^\(?\d{1,3}(?:,\d{3})+(?:\.\d+)?\)?$")
_HEAD = re.compile(r"repayment\s+date|payment\s+date|instalment\s+date", re.I)
_HEAD_AMOUNT = re.compile(r"repayment\s+instalment|instalment|repayment\s+amount|amount", re.I)
_CUR = re.compile(r"\(\s*([A-Z]{3})\s*\)")
_MONTHS = {m: i for i, m in enumerate(_MON.split("|"), 1)}
# a continuation page whose text layer puts every character on its own line, read with all spaces removed
_COMPACT_ROW = re.compile(rf"(\d{{1,2}})({_MON})(\d{{4}})(\d{{1,3}}(?:,\d{{3}})+(?:\.\d+)?)")
_COMPACT_DATE = re.compile(rf"\d{{1,2}}(?:{_MON})\d{{4}}")


def compact(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _iso(text: str) -> str:
    d, m, y = _DATE.match(text).groups()
    return date(int(y), _MONTHS[m], int(d)).isoformat()


def _compact_rows(text: str) -> list[tuple[str, str, str]]:
    """Rows of a letter-spaced continuation page: 'date amount' pairs, in order, from the spaceless text."""
    return [(f"{int(d)} {m} {y}", a, f"{int(d)} {m} {y} {a}") for d, m, y, a in _COMPACT_ROW.findall(compact(text))]


def _governing_clause(sentences) -> str | None:
    """The operative clause that imposes the schedule: a duty sentence outside the schedules that names the
    instalment and the repayment date (AED 440m 6.1.1)."""
    for s in sentences:
        t = s.text
        if (s.clause_id or "").upper().startswith("SCHEDULE"):
            continue
        if re.search(r"Repayment\s+Instalment", t) and re.search(r"Repayment\s+Date", t) and re.search(r"\bshall\b", t):
            return s.clause_id
    return None


def _items(rows, page: int, clause: str, currency: str | None, governing: str | None, continued: bool) -> list[dict]:
    out = []
    for d, a, row_text in rows:
        value = a.strip("()").replace(",", "")
        out.append(
            {
                "kind": "SCHEDULE_TERM",
                "metric": "REPAYMENT_INSTALMENT",
                "operator": "=",
                "threshold": value,
                "unit": currency,
                "currency": currency,
                "frequency": "ON_DATE",
                "period_label": d,
                "effective_from": _iso(d),
                "effective_to": _iso(d),
                "clause": clause,
                "page": page,
                "pages": [page],
                "quote": row_text,
                "summary": f"Scheduled repayment of {currency or ''} {a} on {d}".replace("  ", " "),
                "value_tag": f"NUMBER:{a}",
                "state": "GROUNDED" if currency and governing else "NEEDS_CONFIRMATION",
                "reasons": ["SCHEDULED_PAYMENT", f"SCHEDULE_ROW:{d}|{a}"]
                + ([f"LINKED_CLAUSE:{governing}"] if governing else ["GOVERNING_CLAUSE_NOT_FOUND"])
                + ([f"CURRENCY_FROM_TABLE_HEADER:{currency}"] if currency else ["CURRENCY_NOT_IN_TABLE"])
                + (["SCHEDULE_CONTINUED_FROM_PREVIOUS_PAGE"] if continued else []),
                "lane": "text",
                "source": "schedule_reader",
            }
        )
    return out


def payment_schedules(pages, sentences) -> tuple[list[dict], list[dict]]:
    """(items, findings) for every repayment-schedule table in the fast-pass text, continuation pages included."""
    items, findings = [], []
    governing = _governing_clause(sentences)
    clause_of_page = {}
    for s in sentences:
        if (s.clause_id or "").upper().startswith("SCHEDULE"):
            clause_of_page.setdefault(s.page, s.clause_id.split("/")[0])
    open_table = None  # (clause, currency, page) of a schedule table that may continue on the next page
    for p in pages:
        lines = [ln.strip() for ln in (p.text or "").splitlines() if ln.strip()]
        head = next((i for i, ln in enumerate(lines) if _HEAD.search(ln) and _HEAD_AMOUNT.search(ln)), None)
        if head is None:
            follows = bool(open_table) and open_table[2] == p.number - 1
            more = _compact_rows(p.text) if follows else []
            dates = len(_COMPACT_DATE.findall(compact(p.text))) if follows else 0
            if len(more) >= 2 and dates == len(more):  # the next page continues the table without a header
                items += _items(more, p.number, open_table[0], open_table[1], governing, continued=True)
                open_table = (open_table[0], open_table[1], p.number)
            else:
                if follows and dates > len(more) and more:  # some dates on it have no amount we could pair
                    findings.append(
                        {"page": p.number, "finding": "SCHEDULE_ROWS_NOT_PAIRED", "dates": dates, "rows": len(more)}
                    )
                open_table = None
            continue
        cur_m = _CUR.search(" ".join(lines[head : head + 3]))
        currency = cur_m.group(1) if cur_m else None
        rows, waiting, amounts = [], [], []
        for ln in lines[head + 1 :]:
            m = _DATE_AMOUNT.match(ln)
            if m:
                rows.append((m.group(1), m.group(2), ln))
            elif _DATE.match(ln):
                waiting.append(ln)
            elif _AMOUNT.match(ln) and waiting:
                amounts.append(ln)
        if waiting:
            if len(waiting) == len(amounts):  # a split block: dates first, then their amounts, in order
                rows += [(d, a, f"{d} {a}") for d, a in zip(waiting, amounts, strict=True)]
            else:
                findings.append(
                    {"page": p.number, "finding": "SCHEDULE_ROWS_NOT_PAIRED", "dates": waiting, "amounts": amounts}
                )
        if len(rows) < 2:
            open_table = None
            continue
        clause = clause_of_page.get(p.number) or f"PAGE {p.number}"
        items += _items(rows, p.number, clause, currency, governing, continued=False)
        open_table = (clause, currency, p.number)
    return items, findings


def replaces(item: dict, rows: list[dict]) -> bool:
    """A model item that reads one of these schedule rows: same page, a repayment-type item, and its quote holds a
    row's date and amount (also when the text layer is letter-spaced). Only such items are superseded; any other
    model item on the page, even a repayment one that matches no row, stays visible for review."""
    if not re.search(r"REPAY|INSTAL|AMORTI|PAYMENT", str(item.get("metric") or "")):  # Mahagenco: TOTAL_PAYMENT
        return False
    pages = set(item.get("pages") or [item.get("page")])
    quote = compact(item.get("quote", ""))
    on_page: dict[int, list[tuple[str, str]]] = {}
    for r in rows:
        d, a = r["reasons"][1].split(":", 1)[1].split("|", 1)  # SCHEDULE_ROW:<date>|<amount>
        if r["page"] in pages and compact(d) in quote and compact(a) in quote:
            return True
        on_page.setdefault(r["page"], []).append((compact(d), compact(a)))
    # a letter-spaced page splits into sentences one character off the rows (AED 440m p144: "1 M a r c h 2 0 2 2
    # 1 6 , 5 0 0 , 0 0 0 3" is the end of "31 March 2022 16,500,000" and the "3" of the next date). Such a fragment
    # is a row of this schedule when it lies wholly inside the page's verified rows, in their order, and holds a full
    # row amount; the printed page number may follow only the page's last row.
    for p in pages & set(on_page):
        run = "".join(d + a for d, a in on_page[p])
        if not quote or not any(a in quote for _, a in on_page[p]):
            continue
        if quote in run or (run.endswith(re.sub(r"\d{1,3}$", "", quote)) and re.search(r"\d$", quote)):
            return True
    return False


# ---------------------------------------------------------------------------------------------------------------
# Batch 6b: amortisation tables (an Indian lender's "Repayment Schedule": Instalment No | Month Start | Month End |
# FY | Opening Debt | rate | Principal Repayment Instalment | Closing Debt | Interest | Interest + Principal, "in Rs.").
# REC / Mahagenco prints 180 rows over pages 3-6 of a scanned letter whose text layer is an OCR layer: digits split by
# spaces ("1 22561 30000"), letters for digits ("o1-10-2027", "3't", "9B"). Only page 5 reached the scan lane, so DPS
# served 50 of 180 instalments and named no gap. Each row is read here from the text layer; its digit runs are split
# by the row's own arithmetic (closing = opening - principal, total = interest + principal, opening = the previous
# closing), so a split that does not add up is never accepted. The schedule must also close: instalments 1..N with no
# gap, the first opening = the sum of the principal instalments, the last closing = 0. Anything else is a finding that
# keeps the job incomplete, naming the instalments and pages.
# ---------------------------------------------------------------------------------------------------------------

_AMORT_HEAD = re.compile(r"opening", re.I)
_AMORT_HEAD2 = re.compile(r"closing", re.I)
_AMORT_HEAD3 = re.compile(r"[il1]nstalment", re.I)
_RATE = re.compile(r"[0oO]\s?[.,]?\s?[5s]\s?6\s?(?:%|0/o|o/o|To|9/o|Yo)")
_NOISE = str.maketrans({"o": "0", "O": "0", "I": "1", "l": "1", "|": "1", "B": "8", "s": "5", "S": "5"})
_DMY = re.compile(r"(\d\s?\d)\s?[-,.]\s?(\d\s?\d)\s?[-,.]\s?(\d\s?\d\s?\d\s?\d)")
_CUR_RS = re.compile(r"\(\s*in\s+(?:Rs\.?|INR|₹)\s*\)", re.I)


def _clean(line: str) -> str:
    """Digits the text layer misprinted as letters, in a schedule row only: 3't -> 31, 'l -> 1, o1 -> 01, 9B -> 98."""
    t = re.sub(r"['\"’`]\s?[t1lr]", "1", line).replace("'", "").replace('"', "").replace("’", "").replace("#", "")
    return t.translate(_NOISE)


def _months(a: date, b: date) -> int:
    return (b.year - a.year) * 12 + b.month - a.month


def _dmy(token: str) -> date | None:
    d, m, y = (re.sub(r"\s", "", x) for x in token)
    try:
        return date(int(y), int(m), int(d))
    except ValueError:
        return None


def _split(digits: str, opening: int) -> list[tuple[int, int, int, int]]:
    """Every (principal, closing, interest, total) the digit run can be split into that adds up."""
    if not digits or len(digits) > 80:
        return []
    out = []
    for i in range(1, len(digits)):
        principal = int(digits[:i])
        closing = opening - principal
        if closing < 0:
            break
        cs = str(closing)
        if not digits.startswith(cs, i):
            continue
        rest = digits[i + len(cs) :]
        for m in range(1, len(rest)):
            if rest[m] == "0" and m < len(rest) - 1:
                continue
            interest, total = int(rest[:m]), int(rest[m:])
            if total == interest + principal:
                out.append((principal, closing, interest, total))
    return out


def _amort_row(line: str, expected_opening: int | None) -> dict | None:
    """One row read from a text-layer line, or None when the line is not a schedule row."""
    raw = line.strip()
    rate = _RATE.search(raw)
    if not rate:
        return None
    left, right = _clean(raw[: rate.start()]), _clean(raw[rate.end() :])
    dates = list(_DMY.finditer(left))
    if not dates:
        return None
    if len(dates) < 2:  # the month end is garbled ("31-l',t-2025"): what follows the start date is read past it
        tail = re.search(r"\S+\s+(?=\d\s?\d\s?\d\s?\d\s)", left[dates[0].end() :])
        if not tail:
            return None
        cut = dates[0].end() + tail.end()
        dates = [dates[0], None]
    else:
        cut = dates[1].end()
    inst_txt = re.sub(r"\D", "", left[: dates[0].start()])
    after = left[cut:].strip()
    fy = re.match(r"(\d\s?\d\s?\d\s?\d)", after)
    opening_txt = re.sub(r"\D", "", after[fy.end() :] if fy else after)
    digits = re.sub(r"\D", "", right)
    if not opening_txt or not digits or "\n" in raw or len(opening_txt) > 30 or len(digits) > 80:
        return None
    opening = int(opening_txt)
    splits = _split(digits, opening)
    if expected_opening is not None and opening != expected_opening:
        alt = _split(digits, expected_opening)  # the opening's own digits misread; the chain fixes it if it adds up
        if alt:
            opening, splits = expected_opening, alt
    return {
        "instalment_text": inst_txt,
        "start": _dmy(dates[0].groups()),
        "end": _dmy(dates[1].groups()) if dates[1] else None,
        "fy": int(re.sub(r"\s", "", fy.group(1))) if fy else None,
        "opening": opening,
        "digits": digits,
        "rate": (lambda d: f"{d[0]}.{d[1:]}%")(re.sub(r"\D", "", _clean(rate.group(0)))),
        "splits": splits,
        "text": raw,
    }


def _amort_items(rows: list[dict], currency: str | None) -> list[dict]:
    out = []
    for r in rows:
        due = r["end"].strftime("%d-%m-%Y")
        canonical = (f"{r['n']} {r['start'].strftime('%d-%m-%Y')} {due} {r['fy']} {r['opening']} {r['rate']} "
                     f"{r['principal']} {r['closing']} {r['interest']} {r['total']}")  # fmt: skip
        out.append({
            "kind": "SCHEDULE_TERM",
            "metric": "SCHEDULED_PAYMENT",
            "operator": "=",
            "threshold": str(r["total"]),
            "unit": currency,
            "currency": currency,
            "scale": "UNITS",
            "frequency": "ON_DATE",
            "period_label": due,
            "effective_from": r["end"].isoformat(),
            "effective_to": r["end"].isoformat(),
            "clause": str(r["n"]),
            "page": r["page"],
            "pages": [r["page"]],
            "quote": canonical,
            "summary": (f"Instalment {r['n']}: interest + principal {currency or ''} {r['total']} due {due} (principal "
                        f"{r['principal']}, interest {r['interest']}, closing debt {r['closing']})"),  # fmt: skip
            "value_tag": f"NUMBER:{r['total']}",
            "state": "GROUNDED" if currency and not r["flags"] else "NEEDS_CONFIRMATION",
            "reasons": ["SCHEDULED_PAYMENT", f"SCHEDULE_ROW:{due}|{r['total']}", f"INSTALMENT:{r['n']}",
                        f"PRINCIPAL:{r['principal']}", f"INTEREST:{r['interest']}", f"OPENING:{r['opening']}",
                        f"CLOSING:{r['closing']}", "SCALE:UNITS", "ARITHMETIC_CHECKED",
                        f"TEXT_LAYER:{r['text'][:160]}"]
            + ([f"CURRENCY_FROM_TABLE_HEADER:{currency}"] if currency else ["CURRENCY_NOT_IN_TABLE"])
            + r["flags"],
            "lane": "text",
            "source": "schedule_reader",
        })  # fmt: skip
    return out


def amortisation_schedules(pages, ocr_text: dict | None = None) -> tuple[list[dict], list[dict]]:
    """(items, findings) for an amortisation repayment schedule and its continuation pages (no header repeated).
    `ocr_text` ({page number: text}) is OCR the scan lane already made: its lines are read after the text layer's and
    only fill rows the text layer lacks (a second read that agrees is dropped; one that disagrees is reported)."""
    rows: dict[int, dict] = {}
    findings, currency, open_table, base = [], None, False, None
    unread: dict[int, list[str]] = {}
    for p in pages:
        text = p.text or ""
        head = _AMORT_HEAD.search(text) and _AMORT_HEAD2.search(text) and _AMORT_HEAD3.search(text)
        if head and _CUR_RS.search(text):
            currency = "INR"
        if not (head or open_table):
            continue
        found = 0
        sources = [("text_layer", text)] + ([("scan_ocr", ocr_text[str(p.number)])] if ocr_text and
                                            ocr_text.get(str(p.number)) else [])  # fmt: skip
        for source, body in sources:
            for line in body.splitlines():
                r = _amort_row(line, None)
                if r is None:
                    if source == "text_layer" and _RATE.search(line) and len(_DMY.findall(_clean(line))) >= 2:
                        unread.setdefault(p.number, []).append(line.strip()[:120])
                    continue
                found += 1
                flags = [] if source == "text_layer" else ["READ_FROM_SCAN_OCR"]
                start, end = r["start"], r["end"]
                same_month = bool(start and end and (start.year, start.month) == (end.year, end.month))
                # an unread FY ("2n)a") is no evidence either way; a read one must agree with the month end
                fy_ok = end is not None and (r["fy"] is None or r["fy"] == (end.year + (end.month >= 4)))
                start_fy_ok = r["fy"] is not None and start is not None and r["fy"] == (start.year + (start.month >= 4))
                if (
                    start is not None
                    and start.day == 1
                    and (end is None or not (same_month and fy_ok))
                    and (end is None or start_fy_ok)
                ):
                    # the month end is garbled or misread (Mahagenco p3 OCR "30-04-2028" on the row whose month start
                    # is 01-04-2026 and FY 2027); the month start, agreeing with the FY, names the month
                    last = calendar.monthrange(start.year, start.month)[1]
                    r["end"] = start.replace(day=last)
                    flags.append("DUE_DATE_FROM_MONTH_START")
                elif end is not None and not (same_month and fy_ok):
                    unread.setdefault(p.number, []).append(f"{source}: a row whose dates disagree ({r['text'][:60]})")
                    continue
                if r["end"] is None:
                    unread.setdefault(p.number, []).append(f"{source}: a row whose date is unread")
                    continue
                n_txt = int(r["instalment_text"]) if r["instalment_text"].isdigit() else None
                # the instalment is the row's month in the schedule (from the first row read), so a row lost on the
                # way never shifts the rows after it; the printed number is the check ("9B", "qo", "t)" misread)
                n = (base["n"] + _months(base["end"], r["end"])) if base else (n_txt or 1)
                if n_txt != n:
                    flags.append(f"INSTALMENT_FROM_DUE_DATE:printed '{r['instalment_text']}'")
                before = rows.get(n - 1)
                splits = r["splits"]
                if before and r["opening"] != before["closing"]:  # the opening's digits misread: the chain gives it
                    alt = _split(r["digits"], before["closing"])
                    if alt:
                        r["opening"], splits = before["closing"], alt
                if len(splits) != 1:
                    if n not in rows:
                        unread.setdefault(p.number, []).append(f"instalment {n}: amounts do not add up ({len(splits)})")
                    continue
                principal, closing, interest, total = splits[0]
                twin = next((m for m, x in rows.items() if m != n and x["opening"] == r["opening"]), None)
                if twin is not None:  # an amortising schedule never repeats an opening balance: a misdated copy
                    unread.setdefault(p.number, []).append(f"{source}: a row dated as instalment {n} repeats the "
                                                           f"balances of instalment {twin}")  # fmt: skip
                    continue
                if n in rows:  # two reads of one month: an agreeing one is dropped, a different one is reported
                    if rows[n]["total"] != total:
                        unread.setdefault(p.number, []).append(f"instalment {n}: {source} reads {total}, "
                                                               f"{rows[n]['source']} {rows[n]['total']}")  # fmt: skip
                    continue
                rows[n] = {**r, "n": n, "page": p.number, "principal": principal, "closing": closing,
                           "interest": interest, "total": total, "flags": flags, "source": source}  # fmt: skip
                base = base or rows[n]
        open_table = bool(found) or (head and not found)
    # rows the OCR filled clear the text layer's unread notes for them
    for pg in list(unread):
        unread[pg] = [u for u in unread[pg] if not any(u.startswith(f"instalment {n}:") for n in rows)] or []
        if not unread[pg]:
            del unread[pg]
    rows = [rows[n] for n in sorted(rows)]
    if not rows:
        return [], []
    ids = [r["n"] for r in rows]
    gaps = [f"{a + 1}-{b - 1}" for a, b in zip(ids, ids[1:], strict=False) if b != a + 1]
    pages_of = sorted({r["page"] for r in rows})
    missing_pages = [n for n in range(pages_of[0], pages_of[-1] + 1) if n not in pages_of]
    for pg, what in unread.items():
        findings.append({"page": pg, "finding": "SCHEDULE_ROWS_UNREAD", "rows": what[:20], "count": len(what)})
    if gaps or missing_pages:
        findings.append({"page": pages_of[0], "finding": "SCHEDULE_GAP", "instalments": gaps,
                         "pages_without_rows": missing_pages})  # fmt: skip
    closes = rows[-1]["closing"] == 0
    sums = rows[0]["opening"] == sum(r["principal"] for r in rows) and ids[0] == 1
    if not (closes and sums):
        findings.append({"page": rows[-1]["page"], "finding": "SCHEDULE_NOT_COMPLETE", "first_instalment": ids[0],
                         "last_instalment": ids[-1], "last_closing": rows[-1]["closing"], "opening": rows[0]["opening"],
                         "sum_principal": sum(r["principal"] for r in rows)})  # fmt: skip
    return _amort_items(rows, currency), findings


def ocr_rows(raw: str) -> str:
    """The scan lane's raw OCR of a page (scan/ocr.json, one run of words) as one schedule row per line: a new line
    before each "<instalment> <dd-mm-yyyy>"."""
    return re.sub(r"\s(?=\d{1,3}\s\d{2}-\d{2}-\d{4}\s)", "\n", raw or "")


def pages_to_ocr(items: list[dict], findings: list[dict]) -> set[int]:
    """Pages worth a local OCR read: those with unread rows, and those holding the rows on either side of a gap."""
    pages = {f["page"] for f in findings if f["finding"] == "SCHEDULE_ROWS_UNREAD"}
    page_of = {int(i["clause"]): i["page"] for i in items}
    for f in findings:
        if f["finding"] == "SCHEDULE_GAP":
            for span in f["instalments"]:
                a, b = (int(x) for x in span.split("-"))
                pages |= {page_of[n] for n in (a - 1, b + 1) if n in page_of}
            pages |= set(f.get("pages_without_rows") or [])
    return pages
