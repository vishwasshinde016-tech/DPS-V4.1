"""Regression tests for independent audit Batch B accuracy fixes (A-10 .. A-19)."""

from __future__ import annotations

import json
from datetime import date

import httpx

from dps.cts import bridge, payload
from dps.export import wire
from dps.extraction import extractor, fast_pass, financials
from dps.parsing import structure
from dps.rules import gates, governs, reconcile
from dps.values import metrics, numbers, periods


def test_a10_financial_covenants_count_check_and_compound_limits() -> None:
    """A-10: FIXED_ASSETS_COVER stays distinct from SECURITY_COVER; Financial Covenants count-check catches bare
    numbers; lower-of/min(X, Y/10) models alternative limits and flags standalone divisor 10."""
    assert metrics.canonical("Fixed Assets Coverage Ratio") == "FIXED_ASSETS_COVER"
    assert metrics.canonical("Security Cover") == "SECURITY_COVER"

    txt = (
        "5.1 Financial Covenants\n"
        "The Borrower shall ensure that the Fixed Assets Coverage Ratio should not be less than 1.25.\n"
    )
    sents = structure.split_sentences([fast_pass.Page(51, txt, len(txt), False, "DIGITAL", "TEXT_OK")])
    cands = structure.instant_candidates(sents)
    assert len(cands) == 1 and cands[0]["operator"] == ">=" and cands[0]["value"] == "1.25"

    q = "Investments shall not exceed the lower of (a) Rs. 3,000 crore and (b) 10% of Tangible Net Worth divided by 10."
    legs = governs.compound_limits(q)
    assert len(legs) == 2
    assert legs[0]["value"] == "30000000000"
    assert legs[1]["kind"] == "formula"

    s_comp = structure.Sentence("P010-S001", 10, q, "2.1.10(d)")
    s_comp.nums = numbers.tag_sentence("P010-S001", q, [0])
    by_sid = {"P010-S001": s_comp}
    tags = {n.tag: n for n in s_comp.nums}
    div_tag = next(n for n in s_comp.nums if n.raw == "10")
    checked = gates.apply(
        [
            {
                "kind": "FINANCIAL",
                "clause": "2.1.10(d)",
                "metric": "INVESTMENT_LIMIT",
                "sentence_ids": ["P010-S001"],
                "operator": "<=",
                "threshold_ref": div_tag.tag,
                "summary": "Investments <= 10",
            }
        ],
        by_sid,
        tags,
    )[0]
    assert checked["state"] == "NEEDS_CONFIRMATION"
    assert any(r.startswith("THRESHOLD_FORMULA:") for r in checked["reasons"])
    assert any(r.startswith("COMPOUND_LIMITS:") for r in checked["reasons"])


def test_a11_stability_figure_key_temperature_and_operator_ambiguous(monkeypatch) -> None:
    """A-11: monitoring figure dpsKey is independent of list order; ambiguous operators flag OPERATOR_AMBIGUOUS;
    AzureClient sends temperature=0 and auto-disables on 400 rejection."""
    job = {"cp_id": "CP-1"}
    v1 = {
        "kind": "figure",
        "metric": "EBITDA",
        "periodEnd": "2025-06-30",
        "page": 2,
        "quote": "EBITDA £415.6m",
        "value": "415600000",
    }
    v2 = {
        "kind": "figure",
        "metric": "NET_DEBT",
        "periodEnd": "2025-06-30",
        "page": 2,
        "quote": "Debt £2564.5m",
        "value": "2564500000",
    }
    d1 = {"evidenceId": "e1", "dpsKey": "k1", "needsCheck": False, "checkReasons": []}
    dps_job = {"id": "d1", "state": "approvable", "error_detail": "[]"}
    _, facts_a, _ = bridge._results(
        job, {"items": [{}], "evidence": [d1], "values": [v1, v2], "dps_job": dps_job, "notes": []}
    )
    _, facts_b, _ = bridge._results(
        job, {"items": [{}], "evidence": [d1], "values": [v2, v1], "dps_job": dps_job, "notes": []}
    )
    ka = {f["cts_item_json"]["metric"]: f["dps_key"] for f in facts_a if f["category"] == "MONITORING_VALUE"}
    kb = {f["cts_item_json"]["metric"]: f["dps_key"] for f in facts_b if f["category"] == "MONITORING_VALUE"}
    assert ka == kb

    q = "10.11(c) Debt shall be not more than or equal to 4.00:1."
    s = structure.Sentence("P040-S001", 40, q, "10.11(c)")
    s.nums = numbers.tag_sentence("P040-S001", q, [0])
    out = gates.apply(
        [
            {
                "kind": "FINANCIAL",
                "clause": "10.11(c)",
                "metric": "TOTAL_DEBT_TO_EBITDA",
                "sentence_ids": ["P040-S001"],
                "operator": "<=",
                "threshold_ref": s.nums[0].tag,
                "summary": "Debt <= 4.00:1",
            }
        ],
        {"P040-S001": s},
        {n.tag: n for n in s.nums},
    )[0]
    assert out["state"] == "NEEDS_CONFIRMATION"
    assert "OPERATOR_AMBIGUOUS" in out["reasons"]

    calls: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        calls.append(body)
        if "temperature" in body:
            return httpx.Response(400, json={"error": {"message": "Unsupported parameter: 'temperature'"}})
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"items":[],"not_obligations":[]}'}, "finish_reason": "stop"}],
                "usage": {},
            },
        )

    monkeypatch.setattr(extractor, "_TEMPERATURE_REJECTED", False)
    client = extractor.AzureClient(
        {
            "AZURE_API_BASE": "https://example.invalid",
            "AZURE_API_KEY": "k",
            "AZURE_DEPLOYMENT": "d",
            "AZURE_API_VERSION": "v",
        },
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    client.call_raw(
        {
            "messages": [{"role": "system", "content": "sys"}, {"role": "user", "content": "usr"}],
            "response_format": {"type": "json_object"},
            "prompt_cache_key": "k",
        }
    )
    assert "temperature" in calls[0] and calls[0]["temperature"] == 0.0
    assert "temperature" not in calls[1]
    assert extractor._TEMPERATURE_REJECTED is True


def test_a12_a13_dedupe_merge_cp_and_days_days() -> None:
    """A-12/A-13: no 'days days'; section dedupe; equal financial covenants merge across sections with all evidence."""
    s = structure.Sentence("P001-S001", 1, "Deliver within 30 days.", "6.1")
    s.nums = numbers.tag_sentence("P001-S001", s.text, [0])
    dec = wire.decode_rows(
        json.dumps(
            {"i": [["R", "", [0], "Deliver within n1 days", None, "n1", "<=", "MONTHLY", "B", None, 0]], "n": []}
        ),
        1,
        "compact_tuple",
    )
    it = wire.to_items(dec, ["P001-S001"], {"P001-S001": s})["items"][0]
    assert "days days" not in it["summary"].lower()

    dps_job = {"id": "d1", "state": "approvable", "stage": "reconciled", "workflow": "onboarding", "error_detail": "[]"}
    job = {"job_id": "j1", "cp_id": "CP-1", "doc_id": "DOC-1"}
    facts = [
        {
            "id": f"f-{pg}",
            "fact_kind": "obligation",
            "category": "financial",
            "clause": cl,
            "metric_code": "SECURITY_COVER",
            "operator": ">=",
            "num_value": 1.0,
            "str_value": "Security cover >= 1.0x",
            "quote": f"Security cover shall be at least 1.0x (p{pg}).",
            "currency": None,
            "frequency": "QUARTERLY",
            "effective_from": None,
            "effective_to": None,
            "as_of_date": None,
            "page_no": pg,
            "state": "grounded",
            "reasons_json": json.dumps(["RECONCILED"]),
        }
        for pg, cl in ((4, "Recital"), (23, "5.2"), (45, "11.4"), (66, "Schedule 1"))
    ]
    rows = payload.covenant_rows(facts, dps_job, job)
    assert len(rows) == 1
    assert len(rows[0][1]["evidence"]) == 4


def test_a14_evidence_checks_keyword_and_unit_compat(tmp_path) -> None:
    """A-14: '10 times' quote does not verify a 10% limit; sets EVIDENCE_LOCATION_UNVERIFIED."""
    item = {"snapshotJson": json.dumps({"needsCheck": False})}
    detail = {
        "term": "Directed Credit Funding",
        "metric": "DIRECTED_CREDIT_FUNDING",
        "category": "financial",
        "conditionExpression": "DIRECTED_CREDIT_FUNDING <= 10",
        "thresholdSchedule": [{"operator": "<=", "value": "10", "currency": None}],
        "evidence": [{"factId": "f1", "page": 12, "quote": "Large exposures 10 times in 1995 and 8 times in 1996."}],
        "needsCheck": False,
        "checkReasons": [],
    }
    bridge._locate_evidence([item], [detail], tmp_path / "missing.txt")
    assert detail["needsCheck"] is True
    assert "EVIDENCE_LOCATION_UNVERIFIED" in detail["checkReasons"]


def test_a15_a16_docx_labels_ocr_quotes_and_non_blocking_template(tmp_path) -> None:
    """A-15/A-16: load_parse prepends b.label and places DOCX tables on their unit; OCR texts resolve scanned quotes;
    third-pass audit T-03/T-05 (13 Dec 2026): a held template value keeps the job in review (fail closed), and a quote
    found only in DPS's own OCR is not independent evidence (EVIDENCE_OCR_ONLY)."""
    from datetime import UTC, datetime

    from ctsdps.udr import schemas, store

    unit = schemas.ContentUnit(
        unit_id="SECTION-00001",
        unit_type="section",
        index=1,
        status="PASSED",
        text="insure property",
        blocks=[
            schemas.Block(
                block_id="DOCX-B00001",
                block_type="list_item",
                reading_order=1,
                label="15.2.1",
                text="insure property within 30 days",
                source_method="native_ooxml",
                locator=schemas.Locator(kind="docx_block", block_index=1),
            )
        ],
    )
    tbl = schemas.Table(
        table_id="TABLE-00001",
        unit_id="SECTION-00001",
        method="docx",
        rows=[["Ratio", "1.25:1"]],
        structure_score=0.9,
        locator=schemas.Locator(kind="docx_block", page=None, block_index=2),
    )
    prov = {
        "ctsdps": reconcile.EXPECTED_PARSER["ctsdps"],
        "code_sha256": reconcile.EXPECTED_PARSER["code_sha256"],
    }
    cov = schemas.CoverageLedger(
        units_total=1,
        units_published=1,
        units_missing=0,
        units_read=1,
        units_passed=1,
        units_review=0,
        units_blank=0,
        units_failed=0,
        tables_total=1,
        tables_review=0,
        status="PASSED",
    )

    def build_manifest(c_refs, t_refs, indexes):
        return schemas.Manifest(
            schema_version=schemas.SCHEMA_VERSION,
            tenant="dps",
            document_version_id="dv-docx",
            parse_run_id="pr-1",
            created_at=datetime.now(UTC).isoformat(),
            source={"file_name": "d.docx", "format": "docx", "sha256": "a" * 64, "bytes": 100, "unit_count": 1},
            status="COMPLETED",
            quality_status="PASSED",
            content_partitions=c_refs,
            table_partitions=t_refs,
            indexes=indexes,
            quality_report="quality-report.json",
            provenance="provenance.json",
            coverage=cov,
        )

    run_dir = store.publish(
        root=tmp_path / "run",
        tenant="dps",
        document_version_id="dv-docx",
        parse_run_id="pr-1",
        units=[unit],
        tables=[tbl],
        build_manifest=build_manifest,
        quality_report={"status": "PASSED", "units_total": 1, "tables_total": 1},
        provenance=prov,
        max_units=250,
        target_bytes=2 * 1024 * 1024,
        zstd_level=3,
    )
    _man, pages = reconcile.load_parse(run_dir)
    assert "15.2.1" in pages[1].text or "15.2" in pages[1].words
    assert len(pages[1].table_rows) == 1

    facts = [
        {
            "id": "f-tmpl",
            "fact_kind": "obligation",
            "metric_code": "INSURANCE",
            "num_value": 30,
            "operator": "<=",
            "quote": "15.2.1 insure property within 30 days [•]",
            "state": "needs_confirmation",
            "page_no": 1,
            "effective_from": None,
            "effective_to": None,
            "as_of_date": None,
            "reasons_json": json.dumps(["TEMPLATE_PLACEHOLDER", "VALUE_TAG:DAYS:30 days"]),
        }
    ]
    res = reconcile.reconcile(facts, run_dir, "", "dv-docx", "a" * 64, 1)
    assert res.approvable is False
    assert "GATE_NEEDS_CONFIRMATION" in res.facts["f-tmpl"]["reasons"]

    # OCR fallback resolves scanned page quote
    res_ocr = reconcile.reconcile(
        [
            {
                "id": "f-ocr",
                "fact_kind": "obligation",
                "num_value": 1.25,
                "operator": ">=",
                "quote": "Interest Cover >= 1.25x scanned clause",
                "state": "grounded_fuzzy",
                "page_no": 1,
                "effective_from": None,
                "effective_to": None,
                "as_of_date": None,
                "reasons_json": "[]",
            }
        ],
        run_dir,
        "",
        "dv-docx",
        "a" * 64,
        1,
        ocr_texts={1: "Interest Cover >= 1.25x scanned clause"},
    )
    assert res_ocr.facts["f-ocr"]["state"] == "unresolved"
    assert "EVIDENCE_OCR_ONLY" in res_ocr.facts["f-ocr"]["reasons"]


def test_a17_a18_a19_periods_eur_header_and_enhabit_waiver() -> None:
    """A-17/A-18/A-19: FY labels + thereafter anchor; TEUR ambiguity; Enhabit waiver section deduplication."""
    assert periods.parse_label("FY 2024-25") == (date(2024, 4, 1), date(2025, 3, 31), "RANGE")
    assert periods.parse_label("FY25") == (date(2024, 4, 1), date(2025, 3, 31), "RANGE")
    assert periods.parse_label("Q1 FY2025") == (date(2024, 4, 1), date(2024, 6, 30), "RANGE")
    assert periods.parse_label("H1 2025") == (date(2025, 1, 1), date(2025, 6, 30), "RANGE")
    assert periods.parse_label("year ended 31 December 2024 and thereafter") == (
        date(2024, 12, 31),
        None,
        "THEREAFTER",
    )

    assert numbers.is_ambiguous_eu_single_dot("1.500", "AMOUNT") is True
    assert financials.unit_header("TEUR") == {"currency": "EUR", "scale": "THOUSANDS"}

    waive_fact = {
        "quote": (
            "WHEREAS Borrower did not comply with Section 6.10 of the Credit Agreement; "
            "the Lenders hereby waive compliance with Section 6.10(a) or 6.10(b)."
        ),
        "clause": "Section 6.10(a)",
    }
    assert payload._waived_sections(waive_fact, {"target": "Section 6.10(a)"}) == ["6.10(a)", "6.10(b)"]
