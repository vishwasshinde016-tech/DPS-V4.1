"""P5 (V3 spec 13, Layer 2): for any facts, every callback row keeps snapshotJson under 200 characters, carries no
forbidden field and states no date that is not one of its facts' own dates (no default or invented date, never a
start after its end). Offline: payload is pure."""

from __future__ import annotations

import json
from datetime import date

from hypothesis import given, settings
from hypothesis import strategies as st

from dps.cts import payload

FORBIDDEN = {"covenantId", "onboardingStatus", "thresholdSource", "cronExpression"}
JOB = {"job_id": "job-1", "cp_id": "CP-1001", "doc_id": "doc-1"}
DPS_JOB = {"id": "dps-1", "state": "approvable", "stage": "reconciled", "error_detail": "[]"}

dates = st.one_of(
    st.none(),
    st.dates(min_value=date(2015, 1, 1), max_value=date(2030, 12, 31)),
    st.sampled_from([date(1900, 1, 1), date(1970, 1, 1), date(9999, 12, 31)]),  # placeholder dates: never sent
)
facts = st.lists(
    st.fixed_dictionaries(
        {
            "fact_kind": st.sampled_from(["obligation", "obligation", "change", "observation", "blocker"]),
            "category": st.sampled_from(["financial", "non_financial"]),
            "metric_code": st.sampled_from([None, "NET_LEVERAGE", "DSCR", "INTEREST_COVER", "DEBT_TO_EQUITY"]),
            "operator": st.sampled_from([None, "<=", ">=", "<", ">", "="]),
            "num_value": st.one_of(st.none(), st.decimals(min_value=-10, max_value=10**9, places=2,
                                                          allow_nan=False, allow_infinity=False)),  # fmt: skip
            "clause": st.sampled_from([None, "", "7.11(a)", "7.11", "6.01", "Section 2.16(b)(iii)", "23.4.4"]),
            "quote": st.text(max_size=300),
            "str_value": st.one_of(st.none(), st.text(max_size=300)),
            "effective_from": dates,
            "effective_to": dates,
            "frequency": st.sampled_from([None, "quarterly", "Annually", "half-yearly", "monthly", "odd"]),
            "reasons_json": st.sampled_from(["[]", '["CONDITION_PRECEDENT"]', '["TERM:Leverage Ratio"]']),
            "state": st.sampled_from(["grounded", "needs_confirmation"]),
            "currency": st.sampled_from([None, "USD", "AED"]),
            "page_no": st.one_of(st.none(), st.integers(1, 400)),
        }
    ),
    max_size=12,
)


def _iso(v) -> str | None:
    return v.isoformat() if v else None


@settings(max_examples=500, deadline=None)
@given(facts, st.dates(min_value=date(2018, 1, 1), max_value=date(2032, 1, 1)))
def test_p5_payload_bounds(raw, today):
    fs = [{**f, "id": f"f{i}", "item_key": f"k{i}", "bbox": None, "as_of_date": None} for i, f in enumerate(raw)]
    rows = payload.covenant_rows(fs, DPS_JOB, JOB, today)
    printed = {_iso(f[k]) for f in fs for k in ("effective_from", "effective_to")} - {None}
    for row, _ in rows:
        assert len(row["snapshotJson"]) < 200
        assert not FORBIDDEN & row.keys()
        snap = json.loads(row["snapshotJson"])
        assert set(snap) == {"source", "evidenceId", "dpsKey", "needsCheck"} and len(snap["dpsKey"]) == 32
        sent = [row["startDate"], row["endDate"], (row["effectiveDate"] or "")[:10] or None,
                (row["maturityDate"] or "")[:10] or None]  # fmt: skip
        for d in filter(None, sent):
            assert d in printed and d not in payload.DEFAULT_DATES  # grounded in a fact, never a placeholder
        if row["startDate"] and row["endDate"]:
            assert row["startDate"] <= row["endDate"]
    assert len({d["dpsKey"] for _, d in rows}) == len(rows)  # one key per covenant
