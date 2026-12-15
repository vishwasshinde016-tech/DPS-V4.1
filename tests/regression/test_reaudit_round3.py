"""Tests for Re-Audit fixes (R-01..R-14, A-15, A-16, P-04) using the real documents and pages named in the audit."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from dps.cts import payload
from dps.extraction import amendments, certificate, extractor, fast_pass
from dps.parsing import structure
from dps.pipeline import routing, run_agreement, run_scanned
from dps.rules import gates, governs
from dps.service import api, changes
from dps.values import numbers, periods

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "docs" / "samples"
NV5_PDF = SAMPLES / "onboarding" / "nv5_credit_agreement_2019-12-20_ex10-1.pdf"


def test_r12_certificate_numeric_period_end_does_not_crash() -> None:
    """R-12 (U13 / Oslo Q2 2025): four capture groups in periods._NUMERIC must not fail unpacking."""
    got = certificate.period_ends("Calculation Date: 30/06/2025")
    assert date(2025, 6, 30) in got


def test_r01_combined_rep_heading_and_nv5_rep_covenant_retention() -> None:
    """R-01: combined Rep+Covenant headings are NOT marked REPS; NV5 Article V IS REPS."""
    p_comb = fast_pass.Page(
        10,
        "ARTICLE V\nREPRESENTATIONS, WARRANTIES AND COVENANTS\n"
        "5.1 The Borrower shall maintain Debt Service Coverage Ratio of at least 1.25:1.",
        130,
        False,
        "DIGITAL",
        "TEXT_OK",
    )
    sents_comb = structure.split_sentences([p_comb])
    dm_comb = structure.build_map(sents_comb)
    assert structure.n_first_sections(sents_comb, dm_comb) == {}

    p_nv5 = fast_pass.Page(
        87,
        "ARTICLE V\nREPRESENTATIONS AND WARRANTIES\n"
        "The Loan Parties represent and warrant to the Administrative Agent and the Lenders as follows:\n"
        "5.07 No Default. None.\n"
        "5.12 Margin Stock. Margin Stock does not exceed 25% of total assets.",
        220,
        False,
        "DIGITAL",
        "TEXT_OK",
    )
    sents_nv5 = structure.split_sentences([p_nv5])
    dm_nv5 = structure.build_map(sents_nv5)
    nf = structure.n_first_sections(sents_nv5, dm_nv5)
    assert nf.get("5.07") == "REPS"
    assert nf.get("5.12") == "REPS"


@pytest.mark.skipif(not NV5_PDF.is_file(), reason="docs/samples/ not present")
def test_r01_real_nv5_article_v_vs_article_vii() -> None:
    """R-01 on genuine NV5 Credit Agreement (p87 Article V vs p93 Article VII)."""
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(NV5_PDF))
    pages = []
    for pno in range(1, min(len(doc), 120) + 1):
        txt = doc[pno - 1].get_textpage().get_text_range()
        pages.append(fast_pass.Page(pno, txt, len(txt), False, "DIGITAL", "TEXT_OK"))
    sents = structure.split_sentences(pages)
    dm = structure.build_map(sents)
    nf = structure.n_first_sections(sents, dm)
    assert nf.get("5.12") == "REPS"
    assert nf.get("7.11") != "REPS"


def test_r02_r03_r13_amendment_wording_partial_fallback_garbled_and_approvability() -> None:
    """R-02/R-03/R-13: clause replacement, MUFG Annexure A, garbled IDs, unknown effective date, model fallback."""
    t_replace = (
        "AMENDMENT AGREEMENT\n"
        'In paragraph (a) of Clause 20.2 of the Original Agreement, the figure "3.50:1" is replaced by "4.00:1".'
    )
    ops_rep = amendments.detect([fast_pass.Page(1, t_replace, len(t_replace), False, "DIGITAL", "TEXT_OK")])
    assert len(ops_rep) >= 1

    t_mufg = (
        "AMENDMENT AND RESTATEMENT DEED\n"
        "4.1 Amendment\nThe Facility Agreement is amended with effect on and from the Effective Date "
        "to read as set out in Annexure A."
    )
    assert amendments.HAS_AMEND_WORDING.search(t_mufg)
    mufg_ops = amendments.detect([fast_pass.Page(1, t_mufg, len(t_mufg), False, "DIGITAL", "TEXT_OK")])
    assert len(mufg_ops) >= 1

    assert amendments.has_garbled_section_id("LB. I") is True
    assert amendments.has_garbled_section_id("Ill.A") is True
    assert amendments.has_garbled_section_id("III.8.8") is True
    assert amendments.has_garbled_section_id("7.11(a)") is False

    for reason in (
        "AMENDMENT_EXTRACTED_BY_MODEL",
        "AMENDMENT_TEXT_TRUNCATED",
        "SECTION_ID_UNVERIFIED:Ill.A",
        "EFFECTIVE_DATE_UNKNOWN",
        "AMENDMENT_OPS_NOT_READ",
    ):
        ch = amendments.Change(
            op="AMEND_RESTATE", target="Section 7.1", page=1, quote="Section 7.1 amended", reasons=[reason]
        )
        built = changes.change_items([ch], [], effective=None, date_source="EFFECTIVE_CLAUSE")
        assert built[0]["state"] == "NEEDS_CONFIRMATION"

    pg1 = fast_pass.Page(
        1, "1. Clause 2.1 is hereby amended to read as follows: Borrower fees.", 65, False, "DIGITAL", "TEXT_OK"
    )
    pg2 = fast_pass.Page(
        2, "3. Clause 4.2 is hereby modified as set forth in Schedule B.", 60, False, "DIGITAL", "TEXT_OK"
    )
    hit_pages, hit_cnt = amendments.change_sentence_pages([pg1, pg2])
    assert 1 in hit_pages and hit_cnt >= 1


def test_r04_currency_word_table_and_indian_crore_numbers() -> None:
    """R-04 & R-07 (U08 2.1.10(d)): Mauritian/Seychelles/Kenyan/Nepalese/Surinamese/ZAR and Rs. 3000 crore."""
    assert numbers.currency_of("MUR 10,000,000") == "MUR"
    assert numbers.currency_of("Mauritian Rupees 1,000") == "MUR"
    assert numbers.currency_of("SCR 5,000,000") == "SCR"
    assert numbers.currency_of("Seychelles Rupees 1,000") == "SCR"
    assert numbers.currency_of("Kenya Shillings 1,000") == "KES"
    assert numbers.currency_of("Nepalese Rupees 1,000") == "NPR"
    assert numbers.currency_of("SRD 100,000") == "SRD"
    assert numbers.currency_of("R 1,000,000") == "ZAR"

    u08 = numbers.tag_sentence("P32-S1", "Rs. 3000,00,00,000", [0])[0]
    val, cur = numbers.parse_value(u08.kind, u08.raw)
    assert cur == "INR" and val == 30_000_000_000


def test_r05_merge_key_separates_basis_entity_operator_and_u08_bil() -> None:
    """R-05 & R-07 (U08 2.1.10(h)): Consolidated vs Standalone, Parent vs Sub, < vs <=, and BIL >= 45% stay separate."""
    f_con = {
        "fact_kind": "obligation",
        "category": "financial",
        "clause": "7.1",
        "metric_code": "LEVERAGE_RATIO",
        "operator": "<=",
        "num_value": 3.5,
        "quote": "Consolidated Leverage Ratio <= 3.50:1.",
        "str_value": "Consolidated Leverage <= 3.50",
    }
    f_std = {**f_con, "clause": "7.2", "quote": "Standalone Leverage Ratio <= 3.50:1."}
    f_lt = {**f_con, "clause": "7.3", "operator": "<"}
    f_sub = {**f_con, "clause": "7.4", "quote": "Subsidiary Leverage Ratio <= 3.50:1."}
    assert payload._covenant_key(f_con) != payload._covenant_key(f_std)
    assert payload._covenant_key(f_con) != payload._covenant_key(f_lt)
    assert payload._covenant_key(f_con) != payload._covenant_key(f_sub)

    f_lien = {
        "fact_kind": "obligation",
        "category": "non_financial",
        "clause": "2.1.10(h)",
        "metric_code": "LIEN_LIMIT",
        "operator": None,
        "num_value": None,
        "quote": "shall not create encumbrances and shall maintain 45% shareholding in BIL.",
    }
    f_bil = {
        **f_lien,
        "metric_code": "PROMOTER_SHAREHOLDING_PCT",
        "operator": ">=",
        "num_value": 45.0,
    }
    assert payload._covenant_key(f_lien) != payload._covenant_key(f_bil)


def test_r06_fiscal_year_assumption_flag() -> None:
    """R-06: FY tokens get FISCAL_YEAR_ASSUMED when document does not specify March 31 year-end."""
    it1 = {"clause": "7.1", "metric": "DSCR", "period_label": "FY26", "state": "GROUNDED", "reasons": []}
    periods.apply([it1], doc_text="Standard credit agreement ending December 31.")
    assert "FISCAL_YEAR_ASSUMED" in it1["reasons"]
    assert it1["state"] == "NEEDS_CONFIRMATION"

    it2 = {"clause": "7.1", "metric": "DSCR", "period_label": "FY26", "state": "GROUNDED", "reasons": []}
    periods.apply([it2], doc_text="Financial year ended March 31 of each year.")
    assert "FISCAL_YEAR_ASSUMED" not in it2["reasons"]


def test_r07_governs_suffix_formula_incomplete_redaction_and_vision_cap() -> None:
    """R-07 (U08 2.1.10(d), U15 5.5.5): suffix operators, Indian crore not <=10, incomplete text, and ●%."""
    s_u15 = "5.5.5 The Loan to Cost Ratio shall be 45 per cent. or less at all times."
    n1 = numbers.tag_sentence("P37-S1", s_u15, [0])
    assert governs.governing(s_u15, n1[0].start, n1[0].end)["op"] == "<="

    s_u08 = "2.1.10(d) Aggregate indebtedness shall not exceed the minimum of 10 times EBITDA and Rs. 3000,00,00,000."
    n2 = numbers.tag_sentence("P32-S2", s_u08, [0])
    cr_num = next(n for n in n2 if n.value == 30_000_000_000)
    assert governs.governing(s_u08, cr_num.start, cr_num.end)["op"] == "<="

    assert payload._REDACTED_PAT.search("LTV must not exceed ●%")
    assert not payload._REDACTED_PAT.search("otherwise omitted from calculation")
    assert payload._REDACTED_PAT.search("Condition is incomplete on page 42")

    checked = run_scanned.check_items(
        [{"page": 99, "kind": "FINANCIAL", "quote": "5.1 LTV is missing from OCR.", "summary": "incomplete"}],
        {99: "5.1 LTV is missing from OCR."},
        vision_capped={99},
    )
    assert "PAGE_NEEDED_VISION_CAP_REACHED" in checked[0]["reasons"]
    assert "VALUE_NOT_STATED" in checked[0]["reasons"]
    assert checked[0]["state"] == "NEEDS_CONFIRMATION"


def test_r08_r09_usage_ledger_excludes_cached_pack_and_reasoning_skips_temp0(monkeypatch) -> None:
    """R-08/R-09: ledger tracks HTTP 2xx across threads without cache hits; gpt-6.1-sol skips temp=0."""
    calls: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(json.loads(req.content))
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"items":[],"not_obligations":[]}'}, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": 120,
                    "completion_tokens": 30,
                    "prompt_tokens_details": {"cached_tokens": 20},
                    "completion_tokens_details": {"reasoning_tokens": 10},
                },
            },
        )

    monkeypatch.setenv("DPS_PACK_CACHE", "0")
    monkeypatch.setattr(extractor, "_TEMPERATURE_REJECTED", False)
    cl = extractor.AzureClient(
        {
            "AZURE_API_BASE": "https://example.invalid",
            "AZURE_API_KEY": "k",
            "AZURE_DEPLOYMENT": "gpt-6.1-sol",
            "AZURE_API_VERSION": "2025-04-01-preview",
        },
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    tok, ledger = extractor.begin_job_usage()
    try:
        extractor.run_packs(cl, {"p1": ("sys", json.dumps({"p": "1"}))}, workers=2, hedge_after_s=None)
        assert ledger.snapshot() == {
            "calls": 1,
            "prompt_tokens": 120,
            "cached_tokens": 20,
            "completion_tokens": 30,
            "reasoning_tokens": 10,
        }
    finally:
        extractor.end_job_usage(tok)

    assert "temperature" not in calls[0]
    # third-pass T-07: back to the spec's 35 s; at 50 s NV5 slow packs ran to 98 s (72 -> 124 s job wall)
    assert extractor.HEDGE_AFTER_S == 35.0


def test_r10_staging_statement_flagged_retention_default_and_rate_key() -> None:
    """R-10: empty statement flagged; DPS_RETENTION_DAYS=90 in .env.example; client-keyed rate limit."""
    st_fact = {
        "id": "f-st",
        "item_key": "k-st",
        "fact_kind": "obligation",
        "metric_code": None,
        "num_value": None,
        "operator": None,
        "as_of_date": date(2025, 6, 30),
        "currency": None,
        "scale": None,
        "page_no": 1,
        "quote": "No Event of Default has occurred.",
        "str_value": "NO_DEFAULT",
        "state": "grounded",
        "reasons_json": "[]",
    }
    st = payload.staging_items([st_fact], {"id": "j1", "state": "review_ready", "stage": "done"}, monitoring=True)
    assert len(st) == 1
    assert st[0]["needsCheck"] is True
    assert "STATEMENT_REQUIRES_CONFIRMATION" in st[0]["checkReasons"]

    env_ex = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "DPS_RETENTION_DAYS=90" in env_ex

    req_a = SimpleNamespace(
        headers={"authorization": "Bearer tok-a", "x-forwarded-for": "10.0.0.1"},
        client=SimpleNamespace(host="127.0.0.1"),
    )
    req_b = SimpleNamespace(
        headers={"authorization": "Bearer tok-b", "x-forwarded-for": "10.0.0.2"},
        client=SimpleNamespace(host="127.0.0.1"),
    )
    assert api._rate_limit_key(req_a) != api._rate_limit_key(req_b)


def test_r14_negative_guarantee_routing_and_boilerplate_filter() -> None:
    """R-14 (U18): Guarantee Standard Terms stays ROUTING_UNCONFIRMED; boilerplate non-reliance skipped."""
    pg = fast_pass.Page(
        1,
        "SBLG GUARANTEE STANDARD TERMS AND CONDITIONS\n"
        "Buyer Loan Guarantee means the guarantee issued pursuant to these terms.\n",
        150,
        False,
        "DIGITAL",
        "TEXT_OK",
    )
    res = routing.route("ONBOARDING", [pg], 1)
    assert res["reason"] == "ROUTING_UNCONFIRMED"

    job = {"job_id": "j-neg", "cp_id": "CP-NEG", "doc_id": "D-NEG"}
    dps_job = {"id": "d-neg", "state": "review_ready", "stage": "done", "workflow": "onboarding"}
    facts = [
        {
            "id": "f-b",
            "fact_kind": "obligation",
            "category": "non_financial",
            "clause": "12.1",
            "metric_code": None,
            "operator": None,
            "num_value": None,
            "str_value": "Borrower non-reliance clause",
            "quote": "The Borrower has not relied upon any representation by the Bank.",
            "currency": None,
            "frequency": None,
            "effective_from": None,
            "effective_to": None,
            "as_of_date": None,
            "page_no": 12,
            "state": "grounded",
            "reasons_json": json.dumps(["RECONCILED"]),
        }
    ]
    rows = payload.covenant_rows(facts, dps_job, job)
    assert len(rows) == 1
    assert rows[0][1]["needsCheck"] is True
    assert "NON_COVENANT_PROCEDURAL" in rows[0][1]["checkReasons"]


def test_a15_template_scoping_and_a16_six_months_wording_and_core_recovery() -> None:
    """A-15/A-16/R-07: '6 (six) months' grounds cleanly; core financial recovery catches U15 LTC <= 45%."""
    q = "5.23 Deliver audited accounts within 6 (six) months after the end of each financial year."
    s = structure.Sentence("P012-S001", 12, q, "5.23")
    s.nums = numbers.tag_sentence("P012-S001", q, [0])
    out = gates.apply(
        [
            {
                "kind": "REPORTING",
                "clause": "5.23",
                "sentence_ids": ["P012-S001"],
                "summary": "Deliver audited accounts within 6 months.",
            }
        ],
        {"P012-S001": s},
        {n.tag: n for n in s.nums},
    )[0]
    assert out["state"] == "GROUNDED"
    assert not any(r.startswith("ANCHOR_MISMATCH") for r in out["reasons"])

    u15_sent = structure.Sentence("P037-S018", 37, "5.5.5 The Loan to Cost Ratio shall not exceed 45%.", "5.5.5")
    u15_sent.nums = numbers.tag_sentence("P037-S018", u15_sent.text, [0])
    u15_tags = {n.tag: n for n in u15_sent.nums}
    recovered = run_agreement._recover_core_financial_covenants([], [u15_sent], {"P037-S018": u15_sent}, u15_tags)
    assert len(recovered) == 1
    assert recovered[0]["metric"] == "LOAN_TO_COST"
    assert recovered[0]["operator"] == "<="


def test_nv5_zero_false_pass_cure_period_ltv_margin_and_u18_boilerplate() -> None:
    """NV5 8.01 cure '=', LTV PERCENT, 12.1 reporting deadlines, U20 EBITDA_MARGIN, and U18 procedural."""
    from dps.values import metrics

    q_cure = "8.01 Judgments. There is a period of ten (10) consecutive days without a stay."
    sc = structure.Sentence("P111-S007", 111, q_cure, "8.01")
    sc.nums = numbers.tag_sentence("P111-S007", q_cure, [0])
    cure_out = gates.apply(
        [
            {
                "kind": "SCHEDULE_TERM",
                "clause": "8.01",
                "metric": "CURE_PERIOD",
                "operator": "=",
                "threshold_ref": sc.nums[0].tag,
                "sentence_ids": ["P111-S007"],
                "summary": "absence of stay reaches 10 consecutive days",
            }
        ],
        {"P111-S007": sc},
        {n.tag: n for n in sc.nums},
    )[0]
    assert cure_out["state"] == "NEEDS_CONFIRMATION"
    assert "OPERATOR_NOT_GOVERNING_VALUE:=" in cure_out["reasons"]

    q_ltv = "14.1.2 Bank Borrowing to Value shall not exceed 75% of Valuation."
    sl = structure.Sentence("P014-S002", 14, q_ltv, "14.1.2")
    sl.nums = numbers.tag_sentence("P014-S002", q_ltv, [0])
    ltv_out = gates.apply(
        [
            {
                "kind": "FINANCIAL",
                "clause": "14.1.2",
                "metric": "LOAN_TO_VALUE",
                "operator": "<=",
                "threshold_ref": sl.nums[0].tag,
                "sentence_ids": ["P014-S002"],
                "summary": "LTV <= 75%",
            }
        ],
        {"P014-S002": sl},
        {n.tag: n for n in sl.nums},
    )[0]
    assert ltv_out["state"] == "GROUNDED"
    assert not any(r.startswith("METRIC_UNIT_MISMATCH") for r in ltv_out["reasons"])

    q_rep = "12.1 Deliver annual accounts within 270 days and quarterly statements within 30 days."
    sr = structure.Sentence("P012-S002", 12, q_rep, "12.1")
    sr.nums = numbers.tag_sentence("P012-S002", q_rep, [0])
    rep_out = gates.apply(
        [
            {
                "kind": "REPORTING",
                "clause": "12.1",
                "metric": "REPORTING_DEADLINE",
                "operator": "<=",
                "threshold_ref": sr.nums[0].tag,
                "sentence_ids": ["P012-S002"],
                "summary": "Deliver annual accounts within 270 days",
            },
            {
                "kind": "REPORTING",
                "clause": "12.1",
                "metric": "REPORTING_DEADLINE",
                "operator": "<=",
                "threshold_ref": sr.nums[1].tag,
                "sentence_ids": ["P012-S002"],
                "summary": "Deliver quarterly statements within 30 days",
            },
        ],
        {"P012-S002": sr},
        {n.tag: n for n in sr.nums},
    )
    assert all("SCHEDULE_ROW_WITHOUT_PERIOD" not in r["reasons"] for r in rep_out)

    assert metrics.canonical("EBITDA margin") == "EBITDA_MARGIN"
    assert metrics.canonical("Underlying net finance costs") == "UNDERLYING_NET_FINANCE_COSTS"
    for s_proc in (
        "UK Export Finance documents require English or certified English translation",
        "Lender appoint replacement process agent within 10 Business Days",
        "Lender address change notice >= 20 Business Days",
    ):
        assert payload._PROCEDURAL_BOILERPLATE.search(s_proc)

    q_lc = (
        "2.03(b) Unless the L/C Issuer has received written notice at least one (1) Business Day "
        "prior to the requested date of issuance, the L/C Issuer shall issue a Letter of Credit."
    )
    slc = structure.Sentence("P052-S001", 52, q_lc, "2.03(b)")
    slc.nums = numbers.tag_sentence("P052-S001", q_lc, [0])
    lc_out = gates.apply(
        [
            {
                "kind": "SCHEDULE_TERM",
                "clause": "2.03(b)",
                "metric": "NOTICE_PERIOD",
                "operator": ">=",
                "threshold_ref": slc.nums[0].tag,
                "sentence_ids": ["P052-S001"],
                "summary": "L/C Issuer notice >= 1 Business Day",
            }
        ],
        {"P052-S001": slc},
        {n.tag: n for n in slc.nums},
    )[0]
    assert lc_out["state"] == "NEEDS_CONFIRMATION"
    assert "SUBJECT_NOT_OBLIGOR" in lc_out["reasons"]

    # Continuation sub-clause (NV5 4.01 p83/84) inherits lender/CP lead-in even when TOC (p2) precedes it
    s401_toc = structure.Sentence("P002-S042", 2, "4.01 Conditions of Initial Credit Extension", "4.01")
    s401_title = structure.Sentence("P083-S007", 83, "Conditions of Initial Credit Extension.", "4.01")
    s401_head = structure.Sentence(
        "P083-S008",
        83,
        "The obligation of the L/C Issuer and each Lender to make its initial Credit Extension hereunder "
        "is subject to satisfaction of the following conditions precedent:",
        "4.01",
    )
    s401_sub = structure.Sentence(
        "P084-S001",
        84,
        "(iv) unaudited consolidated balance sheets ended at least 45 days before the Closing Date;",
        "4.01",
    )
    s401_sub.nums = numbers.tag_sentence("P084-S001", s401_sub.text, [0])
    cp_out = gates.apply(
        [
            {
                "kind": "REPORTING",
                "clause": "4.01",
                "metric": "NOTICE_PERIOD",
                "operator": ">=",
                "threshold_ref": s401_sub.nums[0].tag,
                "sentence_ids": ["P002-S042", "P084-S001"],
                "summary": "Target unaudited balance sheets >= 45 days before Closing Date",
            }
        ],
        {"P002-S042": s401_toc, "P083-S007": s401_title, "P083-S008": s401_head, "P084-S001": s401_sub},
        {n.tag: n for n in s401_sub.nums},
    )[0]
    assert cp_out["state"] == "NEEDS_CONFIRMATION"
    assert "SUBJECT_NOT_OBLIGOR" in cp_out["reasons"]
