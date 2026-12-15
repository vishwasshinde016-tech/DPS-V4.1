"""Layer 6 (DPS V3 spec 13): CovenantBench-inspired adversarial legal trap suite & release eval gate.

Covers the 5 canonical litigation/extraction failure modes (offline, zero model calls):
  T1. Right number, wrong clause / subordinate exception escalation
  T2. Multi-quarter step-down schedule + partial-date protection
  T3. Cross-page proviso inversion (multi-page PageSpan + both bounds preserved)
  T4. Nested EBITDA add-back chain (depth <= 3, cycle safe) + Amendment replacement OKF chronology
  T5. Lender-side obligor trap (L/C Issuer / Agent held as SUBJECT_NOT_OBLIGOR, 0 false passes)
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal

from dps.cts import bridge, payload
from dps.export import okf_graph, wire
from dps.extraction import cascade
from dps.parsing import structure
from dps.rules import gates, resolver
from dps.values import numbers


@dataclass
class _Page:
    number: int
    kind: str
    text: str
    notes: tuple[str, ...] = ()


def _sent(sid: str, text: str, clause: str = "7.01", page: int = 10) -> structure.Sentence:
    tags = numbers.tag_sentence(sid, text, [0])
    return structure.Sentence(sid=sid, page=page, text=text, clause_id=clause, nums=tags)


def test_t1_right_number_wrong_clause_escalates_and_holds():
    """T1: An item citing a subordinate exception figure or paraphrased anchor that misses source anchors MUST trigger
    cascade E2 AND be held by gates (false_passes == 0)."""
    s0 = _sent(
        "P050-S001",
        "The Borrower shall maintain a Consolidated Leverage Ratio not exceeding 4.25:1.00.",
        clause="7.01(a)",
        page=50,
    )
    s_pad1 = _sent("P050-P01", "Borrower shall keep accurate books and records.", clause="7.01(b)", page=50)
    s_pad2 = _sent("P050-P02", "Borrower shall maintain customary insurance on properties.", clause="7.01(c)", page=50)
    s1 = _sent(
        "P050-S002",
        "Permitted Debt Exception: Indebtedness up to USD 5,000,000 if pro forma Leverage Ratio <= 4.50:1.00.",
        clause="7.02(b)",
        page=50,
    )
    sents = {s0.sid: s0, s_pad1.sid: s_pad1, s_pad2.sid: s_pad2, s1.sid: s1}
    wp = wire.WirePack("compact_tuple", "H\n", [s0.sid, s_pad1.sid, s_pad2.sid, s1.sid], sents)
    # Tier-1 model mistakenly attached 4.50 (tag on s1) while citing s0 (which only prints 4.25:1.00)
    wrong_clause_item = {
        "kind": "OBLIGATION",
        "sentence_ids": [s0.sid],
        "metric": "NET_LEVERAGE",
        "operator": "<=",
        "threshold_ref": s1.nums[1].tag,  # 4.50 from s1!
        "expr": "Leverage Ratio <= 4.50:1.00",
        "summary": "Leverage Ratio <= 4.50:1.00",
        "applicability": "UNCONDITIONAL",
        "frequency": "QUARTERLY",
        "pack": "pack-1",
    }
    _, reasons = cascade.triggers(wp, {"items": [wrong_clause_item], "not_obligations": []}, {}, -0.35)
    assert "E2" in reasons  # cascade immediately spots the wrong-clause anchor mismatch
    gated = gates.apply([wrong_clause_item], sents, {t.tag: t for s in sents.values() for t in s.nums})
    assert gated[0]["state"] == "NEEDS_CONFIRMATION"  # never accepted silently!


def test_t2_step_down_grid_and_partial_date_hold():
    """T2: Multi-quarter step-down schedule triggers E3; truncated single date on a two-date row is either
    completed accurately or held with PERIOD_PARTIAL_DATES (never silently grounded as one day)."""
    s0 = _sent(
        "P064-S001",
        "Leverage Ratio shall not exceed: June 30, 2022 and September 30, 2022 5.00:1.00; "
        "from October 1, 2022 through December 31, 2022 4.50:1.00; January 1, 2023 and thereafter 4.00:1.00.",
        clause="7.12(b)",
        page=64,
    )
    sents = {s0.sid: s0}
    wp = wire.WirePack("compact_tuple", "H\n", [s0.sid], sents)
    t_row1 = [t for t in s0.nums if "5.00" in t.raw][0]
    row_trunc = {
        "kind": "OBLIGATION",
        "sentence_ids": [s0.sid],
        "metric": "NET_LEVERAGE",
        "operator": "<=",
        "threshold_ref": t_row1.tag,
        "expr": "Leverage Ratio <= 5.00:1.00",
        "period_label": "2022-06-30",  # truncated second partner date!
        "applicability": "CONDITIONAL",
        "frequency": "QUARTERLY",
        "pack": "pack-1",
    }
    idx, why = cascade.triggers(wp, {"items": [row_trunc], "not_obligations": []}, {}, -0.35)
    assert "E1" in why and "E3" in why and idx == [0]
    gated = gates.apply([row_trunc], sents, {t.tag: t for t in s0.nums})
    # Either repaired to the exact printed partner range OR held; NEVER grounded as single day 2022-06-30
    assert (
        gated[0]["period_label"] == "2022-06-30 to 2022-09-30"
        or gated[0]["state"] == "NEEDS_CONFIRMATION"
    )


def test_t3_cross_page_proviso_inversion_preserves_both_bounds():
    """T3: A covenant ending page 64 at 3.50:1.00 with its Acquisition Holiday 4.25:1.00 proviso on page 65 stays one
    multi-page Sentence with exact page_at() offsets for both figures."""
    pages = [
        _Page(
            64,
            "DIGITAL",
            "7.01 Financial Covenants. The Borrower shall ensure Leverage Ratio does not exceed 3.50:1.00",
        ),
        _Page(
            65,
            "DIGITAL",
            "; provided, however, that during any Acquisition Holiday Period such ratio may increase to 4.25:1.00.",
        ),
    ]
    sents = structure.split_sentences(pages, stitch=True)
    stitched = [s for s in sents if len(s.spans) == 2]
    assert len(stitched) == 1
    s = stitched[0]
    assert s.pages == [64, 65]
    assert "3.50:1.00" in s.text and "4.25:1.00" in s.text
    assert s.page_at(s.text.index("3.50:1.00")) == 64
    assert s.page_at(s.text.index("4.25:1.00")) == 65
    assert any(t.value == Decimal("3.50") for t in s.nums)
    assert any(t.value == Decimal("4.25") for t in s.nums)


def test_t4_nested_ebitda_addback_and_amendment_okf_chronology():
    """T4: Resolver expands nested definitions cleanly (depth <= 3, cycle safe) and OKF v0.3 emits exact amendment
    edge replacing 4.50 with 4.75."""
    s_ebitda = _sent(
        "P018-S001",
        '"Consolidated EBITDA" means Consolidated Net Income plus Permitted Add-Backs capped at 15% of EBITDA.',
        clause="1.01",
        page=18,
    )
    s_net = _sent(
        "P019-S002",
        '"Consolidated Net Income" means consolidated net income of the Group under GAAP.',
        clause="1.01",
        page=19,
    )
    s_add = _sent(
        "P020-S003",
        '"Permitted Add-Backs" means restructuring costs excluding non-recurring gains.',
        clause="1.01",
        page=20,
    )
    idx = resolver.index_definitions([s_ebitda, s_net, s_add])
    chain = resolver.expand("Consolidated EBITDA", idx, max_depth=3)
    assert [d.term for _, d in chain] == ["Consolidated EBITDA", "Consolidated Net Income", "Permitted Add-Backs"]

    def fact_row(fid, val, kind="obligation", extra=None):
        f = {"id": fid, "fact_kind": kind, "category": "financial", "metric_code": "NET_LEVERAGE", "operator": "<=",
             "num_value": val, "reasons_json": "[]", "clause": "7.01(a)",
             "quote": f"Net Leverage Ratio <= {val:.2f}:1.00", "str_value": extra, "item_key": f"k{fid}",
             "effective_from": "2025-06-01" if kind == "change" else None, "effective_to": None,
             "currency": None, "frequency": "quarterly", "state": "grounded", "page_no": 64, "bbox": None,
             "as_of_date": None}  # fmt: skip
        return f

    job_base = {"job_id": "J1", "cp_id": "CP-T4", "doc_id": "D1"}
    job_amd = {"job_id": "J2", "cp_id": "CP-T4", "doc_id": "D2"}
    r1 = payload.covenant_rows([fact_row("1", 4.5)], {"id": "e1", "state": "approvable"}, job_base, definitions=idx)
    r2 = payload.covenant_rows(
        [fact_row("2", 4.75, kind="change", extra=json.dumps({"op": "THRESHOLD", "metric": "NET_LEVERAGE"}))],
        {"id": "e2", "state": "approvable"},
        job_amd,
        definitions=idx,
    )
    ev1, fc1, _ = bridge._results(
        job_base,
        {"items": [r for r, _ in r1], "evidence": [d for _, d in r1], "values": [],
         "dps_job": {"id": "dj1", "state": "done", "stage": "done", "error_code": None, "error_detail": None},
         "notes": []},
    )
    ev2, fc2, _ = bridge._results(
        job_amd,
        {"items": [r for r, _ in r2], "evidence": [d for _, d in r2], "values": [],
         "dps_job": {"id": "dj2", "state": "done", "stage": "done", "error_code": None, "error_detail": None},
         "notes": []},
    )
    g = okf_graph.build(
        "CP-T4",
        [
            {
                "job": {
                    "dps_job_id": "dj1",
                    "cts_job_id": "J1",
                    "doc_sha256": "a" * 64,
                    "created_at": "2025-01-01",
                    "doc_type": "CREDIT_AGREEMENT",
                },
                "facts": list(zip(fc1, [x["payload_json"] for x in ev1], strict=True)),
            },
            {
                "job": {
                    "dps_job_id": "dj2",
                    "cts_job_id": "J2",
                    "doc_sha256": "b" * 64,
                    "created_at": "2025-06-01",
                    "doc_type": "AMENDMENT",
                },
                "facts": list(zip(fc2, [x["payload_json"] for x in ev2], strict=True)),
            },
        ],
    )
    assert len(g["amendment_edges"]) == 1
    assert g["amendment_edges"][0]["delta_type"] == "MODIFIED_THRESHOLD"
    assert g["entities"]["covenants"][0]["threshold_schedule"][0]["value"] == "4.75"


def test_t5_lender_subject_trap_held_zero_false_passes():
    """T5: Lender/Agent-side obligations MUST be held with SUBJECT_NOT_OBLIGOR so false_passes == 0."""
    s_lender = _sent(
        "P020-S001",
        "The Administrative Agent shall notify each Lender within 5 Business Days after receipt of any notice.",
        clause="9.02",
        page=20,
    )
    s_lc = _sent(
        "P022-S002",
        "The L/C Issuer shall not issue any Letter of Credit with an expiry exceeding 12 months.",
        clause="2.03(a)",
        page=22,
    )
    sents = {s_lender.sid: s_lender, s_lc.sid: s_lc}
    tags = {t.tag: t for s in sents.values() for t in s.nums}
    items = [
        {"kind": "OBLIGATION", "sentence_ids": [s_lender.sid], "metric": None, "operator": "<=",
         "deadline_ref": s_lender.nums[0].tag, "expr": "Agent notify within 5 Business Days", "pack": "p1"},
        {"kind": "OBLIGATION", "sentence_ids": [s_lc.sid], "metric": None, "operator": "<=",
         "threshold_ref": s_lc.nums[0].tag, "expr": "expiry <= 12 months", "pack": "p1"},
    ]
    out = gates.apply(items, sents, tags)
    assert all(x["state"] == "NEEDS_CONFIRMATION" and "SUBJECT_NOT_OBLIGOR" in x["reasons"] for x in out)


def test_t6_valueless_grounded_cannot_clear_instant_and_multi_bound_clause():
    """T6: Valueless GROUNDED items cannot clear instant sentences in count_check, and dual trigger+target
    sentences (AED 8.6.1 pattern) ground both bounds cleanly."""
    cc = gates.count_check(
        [{"sid": "P040-S001"}],
        [{"state": "GROUNDED", "sentence_ids": ["P040-S001"], "threshold": None, "deadline": None}],
    )
    assert cc["clear"] is False
    assert cc["gap_sids"] == ["P040-S001"]

    s = _sent(
        "P040-S002",
        "8.6.1 If the Leverage Ratio exceeds 0.64:1, the Borrower shall reduce it to not more than "
        "0.64:1 within 30 days.",
        clause="8.6.1",
        page=40,
    )
    sents = {s.sid: s}
    tags = {t.tag: t for t in s.nums}
    trig_tags = [t.tag for t in s.nums if "0.64" in t.raw]
    assert len(trig_tags) == 2
    dl_tag = next(t.tag for t in s.nums if "30" in t.raw)
    items = [
        {
            "kind": "FINANCIAL",
            "sentence_ids": [s.sid],
            "metric": "LEVERAGE_RATIO",
            "operator": ">",
            "threshold_ref": trig_tags[0],
            "expr": "Leverage Ratio > 0.64:1",
            "pack": "p1",
        },
        {
            "kind": "FINANCIAL",
            "sentence_ids": [s.sid],
            "metric": "LEVERAGE_RATIO",
            "operator": "<=",
            "threshold_ref": trig_tags[1],
            "deadline_ref": dl_tag,
            "expr": "reduce Leverage Ratio <= 0.64:1 within 30 days",
            "pack": "p1",
        },
    ]
    out = gates.apply(items, sents, tags)
    assert len(out) == 2
    assert all(x["state"] == "GROUNDED" for x in out), out
