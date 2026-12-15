"""Regression tests for independent audit Batch A release blockers (A-01 .. A-09)."""

from __future__ import annotations

import json
import zipfile
from types import SimpleNamespace

import pytest

from dps.cts import payload
from dps.extraction import amendments, certificate, fast_pass, financials
from dps.parsing import structure
from dps.pipeline import preflight, routing, run_scanned
from dps.values import numbers


def test_a01_amendment_detector_world_bank_and_no_ops_never_approvable(tmp_path, monkeypatch) -> None:
    """A-01: World Bank letters detect all changes; a short letter with 'hereby amended' and 0 ops is
    marked AMENDMENT_OPS_NOT_READ and never conformed_copy or approvable."""
    u05_p1 = (
        "We also refer to: (iii) PGFN's opinion Parecer SEI, received on June 20, 2024.\n"
        "1. Article VI, Section 6.02, of the Loan Agreement is hereby amended to read as follows:\n"
        '"The Borrower\'s address is: 25-Jun-2024"\n'
        "2. The disbursement table set out in paragraph 2 of Section IV.A.2 of Schedule 2 to the Loan Agreement "
        "is hereby amended and restated to read as per Annex 1 to this Amendment Letter, provided that such "
        "revised version shall only apply to payments made on or after January 1, 2024.\n"
        "The provisions set forth in this Amendment Letter shall become effective as of the later of the three dates "
        "on which the Borrower, the Guarantor and the Bank signed this Amendment Letter.\n"
        "26-Jun-2024   26-jun-2024\n"
    )
    ops_u05 = amendments.detect([SimpleNamespace(number=1, text=u05_p1)])
    assert [(o.op, o.target) for o in ops_u05] == [
        ("AMEND_RESTATE", "Article VI, Section 6.02"),
        ("AMEND_RESTATE", "paragraph 2 of Section IV.A.2 of Schedule 2"),
    ]

    u04_p1 = (
        "I. The preamble of the Loan Agreement is hereby amended by deleting 'and' and adding EUR 100,000,000.\n"
        "2. Section LB. I of Schedule 2 to the Loan Agreement is hereby amended to read as follows:\n"
        '"1. No later than one (1) month after the Effective Date, the Borrower shall adopt the Manual."\n'
    )
    u04_p2 = (
        "The table in Section Ill.A Schedule 2 to the Loan Agreement is hereby amended to read as follows:\n"
        '"Category ... TOTAL AMOUNT 100,000,000"\n'
        "4. Section III.8.8 of Schedule 2 to the Loan Agreement is hereby amended to read as follows:\n"
        '"8. The Closing Date is December 23, 2026."\n'
        "5. The following new paragraphs are hereby added in alphabetical order to the Definitions Section "
        "of the Appendix to the Agreement:\n"
        '"Co-financier means CEB and KEXIM."\n'
        "The provisions in this Amendment Letter shall become effective as of the date of the countersignature.\n"
        "AGREED: UKRAINE\n"
    )
    ops_u04 = amendments.detect([SimpleNamespace(number=1, text=u04_p1), SimpleNamespace(number=2, text=u04_p2)])
    assert len(ops_u04) >= 4
    targets = [o.target for o in ops_u04]
    assert "The preamble" in targets
    assert any("Schedule 2" in t for t in targets)
    assert any("III.8.8" in t for t in targets)

    from dps.service import worker

    monkeypatch.setenv("DPS_AMENDMENT_PREFLIGHT", "0")
    monkeypatch.setattr(
        worker,
        "_run_onboarding",
        lambda *_a, **_kw: (
            [
                {
                    "kind": "AFFIRMATIVE",
                    "clause": "1",
                    "quote": "Please confirm your agreement.",
                    "page": 1,
                    "state": "GROUNDED",
                }
            ],
            {"complete": True, "incomplete_reasons": [], "page_kinds": {"DIGITAL": 1}},
        ),
    )
    monkeypatch.setattr(
        fast_pass,
        "read",
        lambda _p: [
            SimpleNamespace(
                number=1,
                text="The Facility Agreement is hereby amended in an unusual manner.",
                kind="DIGITAL",
                quality="TEXT_OK",
                notes=[],
            )
        ],
    )
    monkeypatch.setattr(amendments, "detect_with_llm", lambda *_a, **_kw: [])
    _items, summary = worker._run_amendment(None, {}, {"path": str(tmp_path / "letter.pdf")}, tmp_path)
    assert summary["amendment"]["conformed_copy"] is False
    assert summary["complete"] is False
    assert "AMENDMENT_OPS_NOT_READ" in summary["incomplete_reasons"]


def test_a02_amendment_effective_date_ignores_recitals_and_quoted_closing_date() -> None:
    """A-02: ignore Closing Date inside quoted U04 text and 'received on June 20, 2024' recital on U05."""
    u04_text = (
        "We refer to the Loan Agreement, dated December 22, 2022. "
        "We also refer to your letter, dated August 14, 2024.\n"
        '4. Section III.B.8 of Schedule 2 is hereby amended to read as follows: "8. The Closing Date is '
        'December 23, 2026."\n'
        "This Amendment Letter shall become effective as of the date of the countersignature.\n"
        "AGREED: UKRAINE"
    )
    eff_u04, src_u04 = amendments.effective_date(u04_text)
    assert eff_u04 is None
    assert src_u04 == "EFFECTIVE_DATE_FROM_SIGNATURES"

    u05_text = (
        "We refer to (iii) opinion received on June 20, 2024 and (iv) opinion received on June 21, 2024.\n"
        "2. The disbursement table ... shall only apply to payments made on or after January 1, 2024.\n"
        "The provisions set forth in this Amendment Letter shall become effective as of the later of the three dates "
        "on which the Borrower, the Guarantor and the Bank signed this Amendment Letter.\n"
        "25-Jun-2024  AGREED: 26-Jun-2024  26-jun-2024\n"
    )
    eff_u05, src_u05 = amendments.effective_date(u05_text)
    assert eff_u05 == "2024-06-26"
    assert src_u05 == "EFFECTIVE_DATE_FROM_SIGNATURES"


def test_a03_sri_lanka_rupees_and_symbol_boundaries() -> None:
    """A-03: Sri Lanka(n) Rupees -> LKR (never SAR), SR 5,000 -> SAR, Rp 5,000 -> IDR, Rupees 5 -> AMBIGUOUS/INR."""
    assert numbers.currency_of("Sri Lanka Rupees 500 Million") == "LKR"
    assert numbers.currency_of("Sri Lankan Rupees 1,000,000") == "LKR"
    assert numbers.currency_of("SR 5,000") == "SAR"
    assert numbers.currency_of("Rp 5,000") == "IDR"
    assert numbers.currency_of("Rupees 5") == "INR"
    assert numbers.amount_currency("Rupees 5", "AMOUNT") == "AMBIGUOUS:RUPEES"


def test_a04_routing_distinguishes_citation_from_title_on_u13() -> None:
    """A-04: citing 'Bond Terms' in a calculation report stays MONITORING; cover title still holds."""
    u13_p1 = (
        "Calculations – Year ending June 2025\n"
        "We refer to the Bond Terms for the above-captioned Bonds made between Nordic Trustee AS as Bond Trustee.\n"
        "12.1 (d) Compliance Certificate – Compliance Certificate has been submitted and calculations are below.\n"
    )
    pages = [SimpleNamespace(number=1, text=u13_p1, kind="DIGITAL", quality="TEXT_OK", chars=len(u13_p1))]
    assert routing.route("certificate", pages, 2)["decision"] == "PROCEED"

    real_bond = [
        SimpleNamespace(
            number=1,
            text="BOND TERMS\nFOR\nSenior Secured Callable Bonds 2025/2030\nNordic Trustee AS as Bond Trustee",
            kind="DIGITAL",
            quality="TEXT_OK",
            chars=100,
        )
    ]
    res = routing.route("certificate", real_bond, 60)
    assert res["decision"] == "HOLD"
    assert "WORKFLOW_MISMATCH" in res["reason"]


def test_a05_financials_narrative_fallback_for_results_review() -> None:
    """A-05: narrative reports with >=5 currency amounts route to fallback reader instead of NO_STATEMENT_PAGES."""
    p1 = (
        "Financial review\n"
        "Revenue was stable at £897.9 million (2024: £898.6 million). "
        "Total sales £871.9 million (2024: £864.6 million).\n"
        "In FY2025, underlying EBITDA increased by 6.5% to £205.1 million (2024: £192.5 million).\n"
        "The EBITDA margin was 22.8%. Underlying net finance costs were £87.8 million (2024: £105.1 million).\n"
    )
    pages = [SimpleNamespace(number=1, text=p1, kind="DIGITAL", quality="TEXT_OK", chars=len(p1), notes=[])]
    assert financials.narrative_financial_pages(pages) == [1]

    class _StubClient:
        def call(self, _sys, _usr, max_tokens=8000):
            return {
                "entity": "Marston's PLC",
                "test_date": "2025-09-27",
                "ratios": [
                    {"name": "Revenue", "value_tag": "p1n1", "period_end": "2025-09-27", "projected": False},
                    {"name": "Underlying EBITDA", "value_tag": "p1n6", "period_end": "2025-09-27", "projected": False},
                ],
                "statements": [],
            }, {"model": "stub"}

    out = financials.extract(_StubClient(), pages, "2025-09-27")
    assert out["meta"].get("error") != "NO_STATEMENT_PAGES"
    assert out["meta"].get("fallback") == "narrative_certificate_reader"
    assert len(out["items"]) >= 2
    assert any(i["currency"] == "GBP" and i["scale"] == "MILLIONS" for i in out["items"])


def test_a06_certificate_computation_amounts_and_coverage_gate() -> None:
    """A-06: extract computation amounts, keep '(next 12 months)' look-forward covenants, and flag uncovered amounts."""
    p1 = (
        "3. We confirm the ratios for the 12 months ending 30 June 2025:\n"
        "Senior Interest Cover 3.6\n"
        "Senior Interest Cover (next 12 months) 3.1\n"
        "Leverage 5.7\n"
    )
    p2 = (
        "= Adjusted EBITDA / Senior Net Interest Payable (refer to Appendix A)\n"
        "= £415.6m / £115.2m\n"
        "= Senior UK Consolidated Net Debt / Consolidated EBITDA (refer to Appendix B)\n"
        "= £2,564.5m / £447.1m\n"
        "Extra unreported metric cash balance £99.5m\n"
    )
    pages = [
        SimpleNamespace(number=1, text=p1, kind="DIGITAL", quality="TEXT_OK", chars=len(p1), notes=[]),
        SimpleNamespace(number=2, text=p2, kind="DIGITAL", quality="TEXT_OK", chars=len(p2), notes=[]),
    ]

    class _StubSita:
        def call(self, _sys, _usr, max_tokens=8000):
            return {
                "entity": "SITA",
                "test_date": "2025-06-30",
                "ratios": [
                    {"name": "Senior Interest Cover", "value_tag": "p1n2", "period_end": "2025-06-30"},
                    {
                        "name": "Senior Interest Cover (next 12 months)",
                        "value_tag": "p1n4",
                        "period_end": "2025-06-30",
                        "projected": True,
                    },
                    {"name": "Leverage", "value_tag": "p1n5", "period_end": "2025-06-30"},
                ],
                "statements": [],
            }, {"model": "stub"}

    items, summary = certificate.extract(_StubSita(), pages, "2025-06-30")
    obs = [i for i in items if i["kind"] == "OBSERVATION"]
    assert len(obs) == 7
    amts = [i for i in obs if i["currency"] == "GBP" and i["scale"] == "MILLIONS"]
    assert len(amts) == 4
    assert any("CERT_AMOUNT_NOT_EXTRACTED" in r and "99.5" in r for r in summary["incomplete_reasons"])
    assert summary["complete"] is False


def test_a07_a08_redacted_flagged_pricing_and_representations_excluded() -> None:
    """A-07: redacted thresholds flagged VALUE_NOT_STATED; pricing metrics filtered. A-08: REPS excluded."""
    scan_items = run_scanned.check_items(
        [
            {
                "kind": "FINANCIAL",
                "page": 51,
                "quote": "15.1 Loan to Value shall not exceed unspecified limit.",
                "metric": "LOAN_TO_VALUE",
                "operator": "<=",
                "threshold": "unspecified limit",
                "summary": "Loan to Value <= unspecified limit",
            }
        ],
        {51: "15.1 Loan to Value shall not exceed unspecified limit."},
    )
    assert scan_items[0]["state"] == "NEEDS_CONFIRMATION"
    assert "VALUE_NOT_STATED" in scan_items[0]["reasons"]

    # Mixed-case Article V Representations heading -> REPS
    txt = "Article V Representations and Warranties\n5.12(a) Margin Stock shall not exceed 25% of assets."
    sents = structure.split_sentences([fast_pass.Page(90, txt, len(txt), False, "DIGITAL", "TEXT_OK")])
    dm = structure.build_map(sents)
    nfirst = structure.n_first_sections(sents, dm)
    assert any(v == "REPS" for v in nfirst.values())

    dps_job = {"id": "d1", "state": "approvable", "stage": "reconciled", "workflow": "onboarding", "error_detail": "[]"}
    job = {"job_id": "j1", "cp_id": "CP-1", "doc_id": "DOC-1"}
    facts = [
        {
            "id": "f-ltv",
            "fact_kind": "obligation",
            "category": "financial",
            "clause": "15.1",
            "metric_code": "LOAN_TO_VALUE",
            "operator": "<=",
            "num_value": None,
            "str_value": "Loan to Value <= unspecified limit",
            "quote": "15.1 Loan to Value shall not exceed [REDACTED].",
            "currency": None,
            "frequency": None,
            "effective_from": None,
            "effective_to": None,
            "as_of_date": None,
            "page_no": 51,
            "state": "grounded",
            "reasons_json": json.dumps(["VALUE_NOT_STATED", "RECONCILED"]),
        },
        {
            "id": "f-rate",
            "fact_kind": "obligation",
            "category": "financial",
            "clause": "2.08",
            "metric_code": "INTEREST_RATE",
            "operator": "=",
            "num_value": 2,
            "str_value": "Interest rate 2%",
            "quote": "The applicable interest rate is 2%.",
            "currency": None,
            "frequency": None,
            "effective_from": None,
            "effective_to": None,
            "as_of_date": None,
            "page_no": 20,
            "state": "grounded",
            "reasons_json": json.dumps(["RECONCILED"]),
        },
        {
            "id": "f-rep",
            "fact_kind": "representation",
            "category": "financial",
            "clause": "5.12(a)",
            "metric_code": "MARGIN_STOCK_RATIO",
            "operator": "<=",
            "num_value": 25,
            "str_value": "Margin stock <= 25%",
            "quote": "5.12(a) No Margin Stock exceeds 25% of assets.",
            "currency": None,
            "frequency": None,
            "effective_from": None,
            "effective_to": None,
            "as_of_date": None,
            "page_no": 90,
            "state": "needs_confirmation",
            "reasons_json": json.dumps(["REPRESENTATION"]),
        },
        {
            "id": "f-rep-nonfin",
            "fact_kind": "representation",
            "category": "non_financial",
            "clause": "5.01",
            "metric_code": None,
            "operator": None,
            "num_value": None,
            "str_value": "Duly organized in Delaware.",
            "quote": "5.01 Each Loan Party is duly organized.",
            "currency": None,
            "frequency": None,
            "effective_from": None,
            "effective_to": None,
            "as_of_date": None,
            "page_no": 87,
            "state": "needs_confirmation",
            "reasons_json": json.dumps(["REPRESENTATION"]),
        },
    ]
    rows = payload.covenant_rows(facts, dps_job, job)
    by_clause = {d["evidence"][0]["clause"]: d for _, d in rows}
    assert len(rows) == 2
    assert by_clause["15.1"]["metric"] == "LOAN_TO_VALUE"
    assert by_clause["15.1"]["needsCheck"] is True
    assert "VALUE_NOT_STATED" in by_clause["15.1"]["checkReasons"]
    assert by_clause["5.12(a)"]["metric"] == "MARGIN_STOCK_RATIO"
    assert by_clause["5.12(a)"]["needsCheck"] is True
    assert "REPRESENTATION_SECTION" in by_clause["5.12(a)"]["checkReasons"]
    assert "5.01" not in by_clause


def test_a09_preflight_magic_byte_validation(tmp_path) -> None:
    """A-09: PDF bytes disguised as .docx and garbage disguised as .xlsx/.pdf/.csv must fail preflight cleanly."""
    spoof_docx = tmp_path / "L3_fake.docx"
    spoof_docx.write_bytes(b"%PDF-1.4 fake document content")
    with pytest.raises(preflight.PreflightError) as ei:
        preflight.check_input(spoof_docx)
    assert ei.value.code == "INVALID_FILE_CONTENT"

    bad_zip = tmp_path / "wrong_zip.docx"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("xl/workbook.xml", "<workbook/>")
    with pytest.raises(preflight.PreflightError) as ei2:
        preflight.check_input(bad_zip)
    assert ei2.value.code == "INVALID_FILE_CONTENT"

    good_docx = tmp_path / "valid.docx"
    with zipfile.ZipFile(good_docx, "w") as zf:
        zf.writestr("word/document.xml", "<w:document/>")
    preflight.check_input(good_docx)

    spoof_csv = tmp_path / "spoof.csv"
    spoof_csv.write_bytes(b"%PDF-1.7 binary")
    with pytest.raises(preflight.PreflightError) as ei3:
        preflight.check_input(spoof_csv)
    assert ei3.value.code == "INVALID_FILE_CONTENT"
