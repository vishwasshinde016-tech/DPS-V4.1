"""Regression tests for real-document bugs uncovered across the master test corpus."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine

from dps import config as dps_env
from dps.cts import bridge, payload
from dps.export import okf_graph
from dps.extraction import amendments, certificate, financials
from dps.parsing import schedules
from dps.pipeline import routing
from dps.rules import gates, reconcile
from dps.service import repo as repo_mod
from dps.service import worker


def test_relative_parser_paths_resolve_to_absolute(monkeypatch, tmp_path):
    """Relative DPS_PARSER_HOME / DPS_PARSER_MODELS in .env must resolve before parser_pool runs with cwd=home."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "models").mkdir()
    monkeypatch.setenv("DPS_PARSER_HOME", "./src")
    monkeypatch.setenv("DPS_PARSER_MODELS", "./models")
    assert reconcile.parser_home() == (tmp_path / "src").resolve()
    assert reconcile.parser_models() == (tmp_path / "models").resolve()


def test_routing_and_amendments_match_shall_be_amended_and_restated():
    """Amendments phrased 'Section X shall be amended and restated' must route and extract."""
    p1 = (
        "SIXTH AMENDMENT TO THIRD AMENDED AND RESTATED REVOLVING CREDIT AGREEMENT\n"
        'THIS SIXTH AMENDMENT TO CREDIT AGREEMENT (this "Amendment") is effective August 10, 2018.\n'
        "SECTION 1. Amendment. Effective as of the Effective Date Section 9.01(c) of the Credit Agreement "
        "shall be amended and restated in its entirety as follows:\n"
        "(c) Consolidated Interest Coverage Ratio. The Borrower will not permit the ratio to be less than 1.50:1.\n"
    )
    pages = [SimpleNamespace(number=1, text=p1, kind="DIGITAL", quality="TEXT_OK", notes=[])]
    dec = routing.route("amendment", pages, 1)
    assert dec["decision"] == "PROCEED" and dec["reason"] is None
    ops = amendments.detect(pages)
    assert any(o.op == "AMEND_RESTATE" and "9.01(c)" in o.target for o in ops)


def test_bridge_monitoring_flagged_count_and_doc_sha_and_lane_error(tmp_path, monkeypatch):
    """Monitoring error_message counts flagged staging values; cov_dps_job stores doc_sha256; LANE_ERROR fails."""
    fake_cts = pytest.importorskip("fake_cts_api.fake_cts")
    monkeypatch.setenv("DPS_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setenv("CTS_PROPOSED_APIS", "1")
    r = repo_mod.Repo(f"sqlite:///{(tmp_path / 'store.db').as_posix()}").init()
    repo_mod.set_repo(r)

    cts_db = tmp_path / "cts.db"
    srv, base = fake_cts.serve(cts_db, "unused", user="superadmin", password="admin123")
    monkeypatch.setenv("CTS_API_BASE", base)
    monkeypatch.setenv("CTS_API_USER", "superadmin")
    monkeypatch.setenv("CTS_API_PASSWORD", "admin123")
    try:
        from PIL import Image

        pdf = tmp_path / "cert.pdf"
        Image.new("RGB", (200, 200), "white").save(pdf, "PDF")
        did = fake_cts.add_document(cts_db, pdf, "CP-M1")
        jid1 = fake_cts.add_job(cts_db, did, "CP-M1", "MONITORING")
        jid2 = fake_cts.add_job(cts_db, did, "CP-M1", "ONBOARDING")

        monkeypatch.setattr(
            bridge, "workflow_of", lambda job, p: "certificate" if job["job_id"] == jid1 else "onboarding"
        )

        def fake_run(job, wf, path, sha, lost):
            if job["job_id"] == jid1:
                return {
                    "job": {"id": str(uuid.uuid4()), "state": "review_ready", "stage": "reconcile_blocked",
                            "error_detail": json.dumps(["CRITICAL_EVIDENCE_UNRESOLVED:1"])},
                    "facts": [{
                        "id": "f1", "fact_kind": "observation", "category": "financial", "metric_code": "DSCR",
                        "operator": None, "num_value": 1.8, "reasons_json": "[]", "clause": None, "quote": "DSCR 1.8",
                        "str_value": None, "item_key": "k1", "effective_from": None, "effective_to": None,
                        "currency": None, "frequency": None, "state": "unresolved", "page_no": 1, "bbox": None,
                        "as_of_date": "2026-09-30", "scale": None,
                    }],
                }
            return {
                "job": {"id": str(uuid.uuid4()), "state": "incomplete", "stage": "incomplete",
                        "error_detail": json.dumps(["LANE_ERROR:scan", "LANE_MISSING:scan"])},
                "facts": [],
            }

        monkeypatch.setattr(bridge, "run_engine", fake_run)
        eng = create_engine(f"sqlite:///{cts_db.as_posix()}", future=True)
        api_client = bridge.CtsApi.from_env()

        assert bridge.process_one(eng, api_client) == jid1
        j1 = fake_cts.job(cts_db, jid1)
        assert j1["status"] == "COMPLETED"
        assert "1 flagged" in j1["error_message"]
        ledger_row = r.job(cts_job_id=jid1)
        assert len(ledger_row["doc_sha256"]) == 64

        # Second job has LANE_ERROR and 0 facts -> must NOT become COMPLETED "No covenants found"
        assert bridge.process_one(eng, api_client) == jid2
        j2 = fake_cts.job(cts_db, jid2)
        assert j2["status"] == "IN_PROGRESS"  # released for retry (never falsely COMPLETED)
    finally:
        srv.shutdown()


def test_payload_check_scopes_per_fact_when_only_critical_evidence_unresolved():
    """On review_ready with only CRITICAL_EVIDENCE_UNRESOLVED:N, verified facts stay unchecked."""
    job = {"state": "review_ready", "error_detail": '["CRITICAL_EVIDENCE_UNRESOLVED:1"]'}
    assert payload.check({"state": "grounded"}, job) == (False, [])
    needs_bad, why_bad = payload.check({"state": "unresolved"}, job)
    assert needs_bad is True and "FACT_UNRESOLVED" in why_bad and "JOB_REVIEW_READY" in why_bad

    # Global parse blockers (e.g. PAGES_FAILED_IN_PARSE / ROUTE_UNCONFIRMED) keep flagging every fact
    global_job = {"state": "review_ready", "error_detail": '["PAGES_FAILED_IN_PARSE:[2]"]'}
    needs_global, why_global = payload.check({"state": "grounded"}, global_job)
    assert needs_global is True and "JOB_REVIEW_READY" in why_global


def test_statement_pages_prefers_consolidated_cluster_over_closed_group_note():
    """Primary BS next to IS/CF beats a closed-group note balance sheet 40 pages later even with similar line count."""
    num_block = " \n ".join(f"Line {i} 1,234.5 1,100.0" for i in range(30))
    pages = [
        SimpleNamespace(number=10, text="Income Statement Revenue Gross profit Finance costs\n" + num_block),
        SimpleNamespace(
            number=11,
            text="Consolidated balance sheet Total current assets Total assets Total equity\n" + num_block,
        ),
        SimpleNamespace(
            number=12,
            text="Cash Flows Operating activities Investing activities Financing activities\n" + num_block,
        ),
        SimpleNamespace(
            number=50,
            text="F2. Deed of Cross Guarantee Consolidated balance sheet Total current assets Total assets "
                 "Total current liabilities Total liabilities\n" + num_block,
        ),
    ]
    sel = financials.statement_pages(pages)
    assert sel["BALANCE_SHEET"] == [11]


def test_investor_report_detected_and_okf_hierarchical_section_and_gate_deadline(tmp_path, monkeypatch):
    rep_pages = [
        SimpleNamespace(number=1, text="Thames Water Utilities Limited Investor Report"),
        SimpleNamespace(number=18, text="Net Debt as per Compliance Certificate 16,071.3"),
        SimpleNamespace(number=28, text="Trigger Event Ratio Level Senior Adjusted ICR PMICR"),
        SimpleNamespace(number=34, text="Appendix 2 PMICR covenant information sheet"),
    ]
    assert certificate.looks_like_covenant_report(rep_pages) is True

    # Hierarchical section matching distinguishes Schedule 2 Section I.A.2 from Schedule 2 Section I.B
    active = {
        "k1": {"kind": "NON_FINANCIAL", "metric": None, "section": "2", "clause": "Schedule 2, Section I.A.2",
               "condition_expression": "Implement Delivery Plan", "title": "Delivery Plan", "_bound": ""},
        "k2": {"kind": "NON_FINANCIAL", "metric": None, "section": "2", "clause": "Schedule 2, Section I.B",
               "condition_expression": "Financial Management", "title": "FM", "_bound": ""},
    }
    node = {"dps_key": "k_new", "kind": "NON_FINANCIAL", "metric": None, "section": "2",
            "condition_expression": "Implement Delivery Plan as amended"}
    assert okf_graph._target(node, {"section": "Schedule 2, Section I.A.2"}, active) == "k1"

    assert gates._OP_PHRASES["<="].search("shall furnish by no later than one (1) month")
    assert gates._OP_PHRASES["<="].search("deliver within 30 days")

    # Root .env takes precedence over .dps/cts.env fallback
    (tmp_path / ".env").write_text("CTS_DB_URL=sqlite:///root.db\n", encoding="utf-8")
    (tmp_path / ".dps").mkdir()
    (tmp_path / ".dps" / "cts.env").write_text("CTS_DB_URL=mysql://fallback\nCTS_API_USER=fb\n", encoding="utf-8")
    monkeypatch.setattr(dps_env, "ROOT", tmp_path)
    monkeypatch.delenv("DPS_ENV_FILE", raising=False)
    monkeypatch.delenv("CTS_DB_URL", raising=False)
    monkeypatch.delenv("CTS_API_USER", raising=False)
    dps_env.load_runtime_env()
    assert dps_env.os.environ["CTS_DB_URL"] == "sqlite:///root.db"
    assert dps_env.os.environ["CTS_API_USER"] == "fb"


def test_schedules_huge_digits_and_multiline_guard():
    """Concatenated multi-thousand-digit table text must return None / [] without Python 4300-digit ValueError."""
    assert schedules._split("9" * 5867, 1000) == []
    huge_row = f"1 01-01-2026 31-03-2026 2026 1000 9.50% {'1' * 5000}"
    assert schedules._amort_row(huge_row, None) is None
    multi = (
        "1 01-01-2026 31-03-2026 2026 1000 9.50% 100 900 20 120\n"
        "2 01-04-2026 30-06-2026 2026 900 9.50% 100 800 18 118"
    )
    assert schedules._amort_row(multi, None) is None


def test_worker_confirm_route_covenant_report(monkeypatch):
    """Investor covenant reports (>15p) with reported figures confirm certificate route in _confirm_route."""
    p20 = [
        SimpleNamespace(
            number=i + 1,
            text=("Investor Report Covenant Calculation Sheet PMICR ICR DSCR" if i >= 16 else f"Summary page {i + 1}"),
            kind="DIGITAL",
            quality="TEXT_OK",
        )
        for i in range(25)
    ]
    monkeypatch.setattr("dps.extraction.fast_pass.read", lambda _p: p20)
    routed = {
        "pages": p20[:15],
        "total": 25,
        "path": "dummy.pdf",
        "decision": "PROCEED",
        "reason": "ROUTING_UNCONFIRMED",
        "found": {},
    }
    out = worker._confirm_route(
        {"workflow": "certificate"}, routed, {"certificate": {"reported": 12}}, worker.Path("unused")
    )
    assert out.get("confirmed") == "runner_evidence"
    assert "certificate" in out["found_after"]
    assert "mismatch" not in out
