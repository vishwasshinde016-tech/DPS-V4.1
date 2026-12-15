"""Comprehensive regression tests covering DPS-V4 audit findings (B-01..B-38, S-01..S-07, security guards)."""

from __future__ import annotations

import io
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest


def test_numbers_grouping_rejects_multi_dot_in_fraction_b01() -> None:
    from dps.values import numbers

    for bad in ("2.082.8", "7,000.000.000", "02.130.1"):
        assert numbers.grouping_ok(bad) is False
        assert numbers._parse_decimal(bad) is None


def test_numbers_lkr_lakhs_crores_and_ambiguous_eu_dot_b05_b10() -> None:
    from dps.values import numbers

    tags = numbers.tag_sentence(
        "s1", "LKR. 500 Mn and Rupees 25 lakh and 50 crores and EUR 1.500", [10]
    )
    vals = [t.value for t in tags]
    assert Decimal("500000000") in vals
    assert Decimal("2500000") in vals
    assert Decimal("500000000") in vals
    assert any(t.unit == "LKR" for t in tags)
    assert numbers.is_ambiguous_eu_single_dot("EUR 1.500", "AMOUNT") is True
    assert numbers.is_ambiguous_eu_single_dot("EUR 1.500,00", "AMOUNT") is False


def test_financials_ratio_x_tag_unit_headers_and_8dp_b08_b11_b37() -> None:
    from dps.extraction import financials

    _, ftags, _ = financials.tag_pages(
        [SimpleNamespace(number=1, text="Leverage 0.2x Cover 13.1x")], [1]
    )
    assert [t.raw for t in ftags.values()] == ["0.2", "13.1"]
    for hdr in ("£000", "LKR (000)", "Rs.000", "Rs 000s", "(In thousands of U.S. dollars)"):
        assert financials.unit_header(hdr) is not None, hdr


def test_certificate_ratio_metric_kind_pepco_and_stmt_dedup_b07_b38() -> None:
    from dps.extraction import certificate

    long_cash = (
        "AGGREGATE_VALUE_OF_FREE_CASH_AND_SHORT_TERM_FINANCIAL_INSTRUMENTS"
        "_EQUIVALENT_TO_FREE_CASH"
    )
    assert certificate.metric_kind(long_cash) == "amount"
    assert certificate.metric_kind("DEBT_TO_EQUITY") == "ratio"
    kind, _why = certificate._kind(
        long_cash, SimpleNamespace(currency="EUR", unit_scale="THOUSANDS", percent=False)
    )
    assert kind == "amount"

    class _FakeClient:
        def call(self, system, user, max_tokens=2000):
            return {
                "test_date": "2025-12-31",
                "reported": [],
                "statements": [
                    {"type": "NO_DEFAULT", "quote": "No Default has occurred and is continuing."},
                    {"type": "NO_DEFAULT", "quote": "No Default has occurred and is continuing."},
                ],
            }, {"model": "m", "seconds": 0.1, "finish_reason": "stop"}

    pages = [
        SimpleNamespace(
            number=1,
            text="COMPLIANCE CERTIFICATE\nNo Default has occurred and is continuing.\n",
            notes=[],
        )
    ]
    items, _ = certificate.extract(_FakeClient(), pages)
    stmts = [i for i in items if i["summary"] == "NO_DEFAULT"]
    assert len(stmts) == 1


def test_structure_wrapped_schedule_ref_and_gates_multiple_b06() -> None:
    from dps.extraction import fast_pass
    from dps.parsing import structure
    from dps.rules import gates
    from dps.values import numbers

    pg = fast_pass.Page(
        1,
        "1.1 The Borrower shall maintain Liquidity.\nSchedule\n1 (The Original Lenders) holds commitments.",
        100,
        False,
        "DIGITAL",
        "TEXT_OK",
    )
    sents = structure.split_sentences([pg])
    dm = structure.build_map(sents)
    assert sents[0].clause_id == "1.1"
    assert sents[1].clause_id == "1.1"
    assert "1.1" in dm.clauses

    s_mult = structure.Sentence(
        sid="P001-S001",
        page=1,
        text="Each borrowing shall be in a whole multiple of $1,000,000.",
        clause_id="1.1",
    )
    s_mult.nums = numbers.tag_sentence("P001-S001", s_mult.text, [1])
    tags = {n.tag: n for n in s_mult.nums}
    res = gates.apply(
        [
            {
                "kind": "AFFIRMATIVE",
                "sentence_ids": ["P001-S001"],
                "quote": s_mult.text,
                "operator": "=",
                "threshold_ref": s_mult.nums[0].tag,
            }
        ],
        {"P001-S001": s_mult},
        tags,
    )
    assert res[0]["state"] == "NEEDS_CONFIRMATION"
    assert any("MULTIPLE" in r for r in res[0]["reasons"])


def test_payload_check_requires_reconciled_and_scopes_unread_pages_b06_b15_b16() -> None:
    from dps.cts import payload

    job = {
        "state": "review_ready",
        "stage": "reconciled",
        "error_detail": '["ROUTE_UNCONFIRMED:check","scan:UNREAD_PAGES:[19]"]',
    }
    f_ok = {"state": "grounded", "page_no": 5, "reasons_json": '["RECONCILED"]'}
    assert payload.check(f_ok, job) == (False, [])
    f_unread = {"state": "grounded", "page_no": 19, "reasons_json": '["RECONCILED"]'}
    assert payload.check(f_unread, job)[0] is True
    f_unrec = {"state": "grounded", "page_no": 5, "reasons_json": '["KIND:AFFIRMATIVE"]'}
    needs, why = payload.check(f_unrec, job)
    assert needs is True and "FACT_NOT_RECONCILED" in why


def test_docx_csv_never_enter_pdf_scan_lane_or_false_cert_b02_b03_b04(
    tmp_path: Path, monkeypatch
) -> None:
    from dps.cts import bridge
    from dps.extraction import certificate
    from dps.pipeline import run_document, run_scanned
    from dps.service import worker

    csv_p = tmp_path / "corpus_sources.csv"
    csv_p.write_text("metric,value,period\nNET_LEVERAGE,2.5,2025-12-31\n", encoding="utf-8")
    assert bridge.workflow_of({"type_of_job": "MONITORING"}, csv_p) == "financials"

    called = []
    monkeypatch.setattr("dps.parsing.ocr_certificate.read_scanned", lambda *a, **k: called.append(1) or a[1])
    pg_csv = SimpleNamespace(
        number=1, text="CSV", chars=3, has_image=False, kind="SCANNED", quality="TEXT_SUSPECT"
    )
    monkeypatch.setattr("dps.extraction.fast_pass.read", lambda _p: [pg_csv])
    empty_cert = ([], {"complete": True, "incomplete_reasons": [], "certificate": {}, "provenance": {}})
    monkeypatch.setattr("dps.extraction.certificate.extract", lambda *a, **k: empty_cert)
    fake_env = {
        "AZURE_API_BASE": "https://x",
        "AZURE_API_KEY": "k",
        "AZURE_DEPLOYMENT": "d",
        "AZURE_API_VERSION": "v",
    }
    monkeypatch.setattr("dps.extraction.extractor.load_env", lambda: fake_env)
    worker._run_certificate(None, {}, {"path": str(csv_p)}, tmp_path / "cert_out")
    assert called == []

    huge = ("FACILITY AGREEMENT Standard Terms " + "word " * 4500) + "\nFORM OF COMPLIANCE CERTIFICATE\nSchedule 5"
    assert certificate.looks_like_certificate([SimpleNamespace(number=1, text=huge)]) is None

    docx_p = tmp_path / "natwest.docx"
    docx_p.write_bytes(b"PK\x03\x04")
    scan_calls = []
    monkeypatch.setattr(run_scanned, "main", lambda *a, **k: scan_calls.append(a))
    pg_docx = SimpleNamespace(
        number=1, text="", chars=0, has_image=False, kind="SCANNED", quality="TEXT_SUSPECT"
    )
    monkeypatch.setattr("dps.extraction.fast_pass.read", lambda _p: [pg_docx])
    monkeypatch.setattr("dps.parsing.structure.body_pages", lambda _p, pgs: (pgs, {}))
    monkeypatch.setattr("dps.parsing.structure.split_sentences", lambda _b: [])
    empty_dm = SimpleNamespace(clauses={}, definitions={}, xrefs=[], broken_xrefs=[])
    monkeypatch.setattr("dps.parsing.structure.build_map", lambda _s: empty_dm)
    monkeypatch.setattr("dps.parsing.structure.ledger_candidates", lambda _s: [])
    monkeypatch.setattr("dps.parsing.structure.instant_candidates", lambda _s: [])
    monkeypatch.setattr("dps.parsing.structure.prune_regions", lambda *a: ({}, {}))
    monkeypatch.setattr("dps.parsing.schedules.amortisation_schedules", lambda *a: ([], []))
    monkeypatch.setattr("dps.parsing.schedules.payment_schedules", lambda *a: ([], []))
    monkeypatch.setattr("dps.pipeline.planner.plan", lambda *a: ([], {"pass": True}))
    monkeypatch.setattr("dps.pipeline.run_agreement.main", lambda *a, **k: None)
    (tmp_path / "doc_out" / "text").mkdir(parents=True)
    (tmp_path / "doc_out" / "text" / "items.json").write_text("[]", encoding="utf-8")
    (tmp_path / "doc_out" / "text" / "run_summary.json").write_text(
        '{"complete": true, "incomplete_reasons": [], "items_by_kind": {}, "items_state": {}}',
        encoding="utf-8",
    )
    run_document.main(str(docx_p), str(tmp_path / "doc_out"))
    assert scan_calls == []


def test_routing_periods_amendments_and_dedup_b13_b15_b18_b25() -> None:
    from dps.extraction import amendments
    from dps.pipeline import routing
    from dps.service import facts
    from dps.values import periods

    for title in (
        "DEBENTURE ISSUE AND TRUST DEED",
        "BOND TERMS dated 1 March 2025",
        "GENERAL TERMS AND CONDITIONS",
        "SYNDICATED FACILITY DEED",
    ):
        found = routing.classify([SimpleNamespace(number=1, text=title, kind="DIGITAL")], 10)
        assert "agreement" in found, title

    assert periods.parse_label("31-Dec-2024")[:2] == (date(2024, 12, 31), date(2024, 12, 31))
    assert periods.parse_label("31/12/24")[:2] == (date(2024, 12, 31), date(2024, 12, 31))
    assert periods.parse_label("03/31/2025")[:2] == (date(2025, 3, 31), date(2025, 3, 31))
    it_t = {
        "kind": "FINANCIAL",
        "quote": "Leverage <= 3.50:1 for the year ended 31 December 2024 and thereafter.",
        "period_label": "for the year ended 31 December 2024 and thereafter",
    }
    periods.apply([it_t])
    assert (
        it_t["effective_from"] == "2024-12-31"
        and it_t["effective_to"] is None
        and it_t["period_kind"] == "THEREAFTER"
    )

    am_txt = "The Lenders hereby waive compliance with Section 6.01 as of May 31, 2025."
    w_ops = [o for o in amendments.detect([SimpleNamespace(number=1, text=am_txt)]) if o.op == "WAIVE"]
    assert w_ops and w_ops[0].period_end == "2025-05-31"

    a = {
        "kind": "NEGATIVE",
        "clause": "21.2",
        "quote": "The Borrower shall not create any Security.",
        "summary": "No Security",
    }
    b = {
        "kind": "NEGATIVE",
        "clause": "21.2",
        "quote": "The Borrower shall not create any Security.",
        "summary": "Negative pledge restriction",
    }
    assert facts._item_key(a) == facts._item_key(b)


def test_resolver_speed_s01_and_okf_cross_kind_b35() -> None:
    import time

    from dps.export import okf_graph
    from dps.rules import resolver

    idx = {
        f"defined term {i}": resolver.DefinitionSpan(
            f"P{i:03d}-S001",
            f"Term depends on defined term {(i + 1) % 600}.",
            i + 1,
            term=f"Defined Term {i}",
        )
        for i in range(600)
    }
    t0 = time.perf_counter()
    for term in list(idx)[:50]:
        resolver.expand(term, idx, max_depth=3)
    assert time.perf_counter() - t0 < 1.0

    active = {
        "k1": {
            "dps_key": "k1",
            "kind": "FINANCIAL",
            "metric": "INTEREST_COVER",
            "section": "21.2",
            "clause": "21.2",
            "_bound": "min",
            "title": "Interest Cover",
            "condition_expression": "Interest Cover >= 3.0",
        }
    }
    node = {
        "dps_key": "k2",
        "kind": "FINANCIAL",
        "metric": "INTEREST_COVERAGE",
        "section": "21.2",
        "clause": "21.2",
        "_bound": "min",
        "title": "Interest Coverage",
        "condition_expression": "Interest Coverage >= 2.5",
    }
    assert okf_graph._target(node, {"section": "21.2"}, active) == "k1"


def test_security_zip_bomb_pii_mask_and_prod_roots(tmp_path: Path, monkeypatch) -> None:
    import sqlalchemy

    from dps.extraction import fast_pass
    from dps.rules import privacy
    from scripts import check_deploy

    masked, n = privacy.mask_prompt_text("⟦n17⟧3.00:1 Contact ops@borrower.com or +44 20 7946 0958")
    assert n >= 2 and "⟦n17⟧3.00:1" in masked and "ops@borrower.com" not in masked

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", "<w:document/>")
    zp = tmp_path / "ok.docx"
    zp.write_bytes(buf.getvalue())
    with zipfile.ZipFile(zp) as zf:
        with pytest.raises(zipfile.BadZipFile):
            fast_pass.check_zip_bounds(zf, max_parts=0)
        with pytest.raises(zipfile.BadZipFile):
            fast_pass.check_zip_bounds(zf, max_bytes=1)

    # S-02 Shared OCR cache avoids duplicate OCR across lanes when enabled
    monkeypatch.setenv("DPS_WORK_DIR", str(tmp_path))
    monkeypatch.setenv("DPS_OCR_CACHE", "1")
    from dps.parsing import ocr_certificate, vision

    scan_pdf = tmp_path / "cached_cert.pdf"
    scan_pdf.write_bytes(b"%PDF-1.4\n" + b"0" * 600)
    from dps.pipeline import preflight

    sha = preflight.sha256_file(scan_pdf)
    vision.ocr_cache_put(
        sha,
        1,
        {
            "text": "COMPLIANCE CERTIFICATE DSCR 2.22",
            "lines": [["COMPLIANCE CERTIFICATE", [0, 0, 10, 10]]],
            "deg": 0,
            "conf": 0.99,
        },
    )
    monkeypatch.setattr(ocr_certificate, "_engine", lambda: (_ for _ in ()).throw(AssertionError("should use cache")))
    pages_cached = ocr_certificate.read_scanned(
        str(scan_pdf), [fast_pass.Page(1, "", 0, False, "SCANNED", "NO_TEXT")]
    )
    assert "COMPLIANCE CERTIFICATE DSCR 2.22" in pages_cached[0].text

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, *_a, **_k):
            return None

    class _FakeEng:
        def connect(self):
            return _FakeConn()

        def dispose(self):
            pass

    monkeypatch.setenv("CTS_DB_URL", "mysql+pymysql://u:p@host/db?ssl_ca=ca.pem")
    monkeypatch.setenv("CTS_API_BASE", "https://cts.example.com")
    monkeypatch.setenv("CTS_API_TOKEN", "tok")
    monkeypatch.setenv("DPS_SERVICE_TOKEN", "svc")
    monkeypatch.setenv("DPS_WORK_DIR", str(tmp_path))
    monkeypatch.delenv("DPS_ALLOWED_INPUT_ROOTS", raising=False)
    monkeypatch.setattr(sqlalchemy, "create_engine", lambda *_a, **_k: _FakeEng())
    monkeypatch.setattr(check_deploy, "_api_status", lambda *_a: 404)

    class _R:
        def bucket(self, _k):
            pass

    monkeypatch.setattr("dps.service.repo.get_repo", lambda: _R())
    code, res = check_deploy.check(production=True)
    assert code == 1 and res["status"] == "DPS_ALLOWED_INPUT_ROOTS_REQUIRED"


def test_check_deploy_probe_body_satisfies_cts_bean_validation() -> None:
    from scripts import check_deploy

    body = check_deploy.PROBE_BODY
    assert isinstance(body["cpId"], str) and body["cpId"].strip()
    assert isinstance(body["items"], list) and len(body["items"]) == 1
    item = body["items"][0]
    assert item["frequency"] in {"DAILY", "WEEKLY", "MONTHLY", "QUARTERLY", "YEARLY", "CUSTOM"}
    assert item["startDate"] and item["effectiveDate"].endswith("Z") and item["maturityDate"].endswith("Z")
    assert isinstance(item["snapshotJson"], str) and item["snapshotJson"].strip()
