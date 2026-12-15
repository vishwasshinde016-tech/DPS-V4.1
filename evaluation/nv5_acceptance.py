"""NV5 acceptance: the Amendment No. 1 restatement of Section 7.11(a) must land on the 7.11(a) covenant, and only there.

The previous live check (e2e_live.py, run on cb6349e) found the covenant by metric name and scored 16/16 while all six
amended rows had been applied to the 1.01 "Permitted Acquisition" condition. This check finds each covenant by its
source evidence (the clause and printed text of the facts behind its schedule rows), never by metric name, so rows
with every date and number right still fail when they sit on the wrong covenant.

Expected, from the originals:
- Credit agreement 7.11(a) (Dec 20, 2019): "Closing Date through June 30, 2020 4.25 to 1.00", then 4.00, 3.75, 3.50.
- Amendment No. 1 (effective May 5, 2020), Section 1(g) restating 7.11(a): 4.50 through June 27, 2020; 5.00; 5.25;
  4.75; 4.00; 3.50 from July 4, 2021. The first row starts at "Closing Date"; it is applied from the effective date.
- Rule in force: <= 4.25 on 2020-03-28 (original), <= 4.50 on 2020-06-27 (amended). Verdicts stay open: no verified
  actual ratio exists for either date.
- 7.11(b) (fixed charge coverage >= 1.20) and the 1.01 acquisition condition (<= 3.75) stay as onboarded.
- 1.01(o)(i) is stored whole (batch 4d): no greater than the lesser of (x) 3.75 and (y) 0.25 less than the then
  applicable 7.11(a) maximum; the 0.25 is never a limit of its own.

check(applied, facts) -> list of failures (empty = pass). `applied`: applied-covenant rows (id, snapshot_json, status);
`facts`: fact id -> {clause, page, quote, job}.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal

ORIGINAL_ROW = "Closing Date through June 30, 2020 4.25 to 1.00"
ACQUISITION_CLAUSE, ACQUISITION_PAGE = "1.01", 37
EXPECTED = [  # (from, to, operator, value) of the 7.11(a) schedule after the amendment
    (None, "2020-05-04", "<=", "4.25"),
    ("2020-05-05", "2020-06-27", "<=", "4.50"),
    ("2020-06-28", "2020-10-03", "<=", "5.00"),
    ("2020-10-04", "2021-01-02", "<=", "5.25"),
    ("2021-01-03", "2021-04-03", "<=", "4.75"),
    ("2021-04-04", "2021-07-03", "<=", "4.00"),
    ("2021-07-04", None, "<=", "3.50"),
]
AMENDED_QUOTES = [
    "Closing Date through June 27, 2020 4.50 to 1.00",
    "June 28, 2020 through October 3, 2020 5.00 to 1.00",
    "October 4, 2020 through January 2, 2021 5.25 to 1.00",
    "January 3, 2021 through April 3, 2021 4.75 to 1.00",
    "April 4, 2021through July 3, 2021 4.00 to 1.00",
    "July 4, 2021 and thereafter 3.50 to 1.00",
]
RULE_ON = {"2020-03-28": ("<=", "4.25"), "2020-06-27": ("<=", "4.50")}
# batch 4g: the source a reviewer can cite to determine that Amendment No. 1's Section 2 conditions were met: the
# borrower's own Q1 2020 10-Q (filed with the amendment as exhibit 10.1) states that it closed on May 5, 2020
ACTIVATION_SOURCE = {
    "path": "C:/Users/vishw/OneDrive/Desktop/Covanent/DPS/same-borrower/nv5/rendered-pdf/nv5_10q_2020-03-28.pdf",
    "sha256": "0c08408b455edb4f44a24de44b437012ac45bff37965c8702cced7fcc183b667",
    "page": 26,
    "quote": 'On May 5, 2020 (the "Amendment Closing Date"), in response to the COVID-19 pandemic, the Company '
    'entered into an amendment to the A&R Credit Agreement (the "Amended A&R Credit Agreement").',
}
ACTIVATION_NOTE = (
    "Determination from the borrower's 10-Q: the amendment closed on May 5, 2020 (Amendment Closing Date), so its "
    "Section 2 conditions were satisfied or waived on that date. Not item-level evidence (no receipt, fee or invoice)."
)
FCC_QUOTE = (
    "Permit the Consolidated Fixed Charge Coverage Ratio as of the end of any Measurement Period"  # 7.11(b), p107
)


def _snap(row: dict) -> dict:
    s = row.get("snapshot_json")
    return json.loads(s) if isinstance(s, str) else (s or {})


def _norm(q: str | None) -> str:
    return " ".join((q or "").split())


def in_force(schedule: list[dict], on: str) -> dict | None:
    hits = [r for r in schedule if (r.get("from") or "0000") <= on <= (r.get("to") or "9999")]
    return hits[0] if len(hits) == 1 else None


def check(applied: list[dict], facts: dict[str, dict], amendment_job: str) -> list[str]:
    fails: list[str] = []
    rows = [r for r in applied if r.get("status") != "expired"]

    def sources(r: dict) -> list[dict]:
        return [facts.get(x.get("fact_id"), {}) for x in _snap(r).get("threshold_schedule", [])]

    target = [r for r in rows if any(_norm(f.get("quote")) == ORIGINAL_ROW for f in sources(r))]
    if len(target) != 1:
        return [f"7.11(a) covenant (schedule holding the original 4.25 row) found {len(target)} times, expected 1"]
    t = target[0]
    sched = sorted(_snap(t)["threshold_schedule"], key=lambda x: x.get("from") or "")
    got = [(x.get("from"), x.get("to"), x.get("operator"), x.get("value")) for x in sched]
    want = [(f, to, op, v) for f, to, op, v in EXPECTED]
    if [(f, to, op, Decimal(v)) for f, to, op, v in got] != [(f, to, op, Decimal(v)) for f, to, op, v in want]:
        fails.append(f"7.11(a) schedule differs from the originals: {got}")

    # contiguous, no overlap, no inverted row, open at both ends
    for a, b in zip(sched, sched[1:], strict=False):
        if not a.get("to") or not b.get("from"):
            fails.append(f"open-ended row inside the schedule: {a} / {b}")
        elif date.fromisoformat(a["to"]) + timedelta(days=1) != date.fromisoformat(b["from"]):
            fails.append(f"gap or overlap between {a['to']} and {b['from']}")
    for x in sched:
        if x.get("from") and x.get("to") and x["from"] > x["to"]:
            fails.append(f"inverted row {x['from']}..{x['to']}")

    for on, (op, v) in RULE_ON.items():
        r = in_force(sched, on)
        if r is None or r.get("operator") != op or Decimal(str(r.get("value"))) != Decimal(v):
            fails.append(f"rule in force on {on}: {r and (r.get('operator'), r.get('value'))}, expected {op} {v}")

    # the six amended rows: each from the amendment job, quoting its own printed row, on this covenant and no other
    amended = [facts.get(x.get("fact_id"), {}) for x in sched if (x.get("from") or "") >= "2020-05-05"]
    wrong_job = any(f.get("job") != amendment_job for f in amended)
    if [_norm(f.get("quote")) for f in amended] != AMENDED_QUOTES or wrong_job:
        fails.append(f"amended rows' source evidence differs: {[(f.get('job'), f.get('quote')) for f in amended]}")
    for r in rows:
        if r is t:
            continue
        stray = [f for f in sources(r) if f.get("job") == amendment_job]
        if stray:
            fails.append(f"{len(stray)} amended 7.11(a) row(s) on covenant {r['id']} (clauses "
                         f"{sorted({f.get('clause') for f in sources(r)})})")  # fmt: skip

    # the 1.01 Permitted Acquisition condition (p37) stays as onboarded
    acq = [r for r in rows if any(f.get("clause") == ACQUISITION_CLAUSE and f.get("page") == ACQUISITION_PAGE
                                  for f in sources(r))]  # fmt: skip
    # (the clause holds two limits, <= 3.75 and the 0.25 headroom; every covenant built from it must be untouched)
    found_375 = False
    for r in acq:
        s = _snap(r)
        got_a = [
            (x.get("from"), x.get("to"), x.get("operator"), x.get("value")) for x in s.get("threshold_schedule") or []
        ]
        found_375 |= [(f, to, op, Decimal(v)) for f, to, op, v in got_a] == [(None, None, "<=", Decimal("3.75"))]
        if len(got_a) != 1 or got_a[0][:2] != (None, None) or s.get("history"):
            fails.append(f"1.01 acquisition condition {r['id']} changed: schedule {got_a}, history {s.get('history')}")
    if not found_375:
        fails.append("1.01 acquisition condition <= 3.75 not found as onboarded")
    # batch 4d: stored whole: the lesser of 3.75 and 0.25 below the then applicable 7.11(a) maximum (P037-S003)
    want_legs = [{"raw": "3.75 to 1.00", "kind": "fixed"},
                 {"raw": "0.25 to 1.00", "kind": "offset", "direction": "less", "bound": "maximum",
                  "name": "Consolidated Leverage Ratio", "ref": "Section 7.11(a)"}]  # fmt: skip
    whole = [r for r in acq if (_snap(r).get("relation") or {}).get("legs") == want_legs]
    if len(whole) != 1 or (_snap(whole[0]).get("relation") or {}).get("pick") != "lesser":
        fails.append(
            f"1.01 acquisition condition not stored whole (lesser of 3.75 and 0.25 below 7.11(a)): {len(whole)}"
        )
    for r in acq:  # never a second, separate limit from the headroom
        rows_a = [(x.get("operator"), x.get("value")) for x in _snap(r).get("threshold_schedule") or []]
        if any(v is not None and Decimal(v) == Decimal("0.25") for _, v in rows_a):
            fails.append(f"1.01 headroom 0.25 stored as a limit on covenant {r['id']}: {rows_a}")

    # batch 4c: 7.11(b), the fixed charge coverage minimum, stays as onboarded: one >= 1.20 row, no history, nothing
    # from the amendment (the amendment restates 7.11(a) only)
    fcc = [r for r in rows if any(_norm(f.get("quote")).startswith(_norm(FCC_QUOTE)) for f in sources(r))]
    if len(fcc) != 1:
        fails.append(f"7.11(b) fixed charge covenant found {len(fcc)} times, expected 1")
    else:
        s = _snap(fcc[0])
        got_b = [
            (x.get("from"), x.get("to"), x.get("operator"), x.get("value")) for x in s.get("threshold_schedule") or []
        ]
        ok = [(f, to, op, Decimal(v)) for f, to, op, v in got_b] == [(None, None, ">=", Decimal("1.20"))]
        if not ok or s.get("history") or any(f.get("job") == amendment_job for f in sources(fcc[0])):
            fails.append(f"7.11(b) fixed charge covenant {fcc[0]['id']} changed: {got_b}, history {s.get('history')}")
    return fails
