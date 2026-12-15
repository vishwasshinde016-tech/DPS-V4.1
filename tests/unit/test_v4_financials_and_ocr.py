"""V4 Slice 4 tests: German/IFRS statement_pages, vision sideways scan orientation, and reconcile table row match."""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image, ImageDraw

from dps.extraction import certificate, fast_pass, financials
from dps.parsing import hybrid_parser, ocr_certificate, vision
from dps.rules import reconcile
from dps.values import metrics


def test_financials_statement_pages_detects_ifrs_and_german_sheets() -> None:
    ifrs_bs = (
        "Consolidated statement of financial position\nEUR '000\n"
        "Non-current assets " + " ".join(str(100 + i) for i in range(28)) + "\n"
        "Current assets 500 400\nEQUITY AND LIABILITIES\nCurrent liabilities 200 180\n"
    )
    german_bs = (
        "Konzernbilanz zum 30.06.2025\nTEUR\n"
        "Aktiva Anlagevermögen " + " ".join(str(100 + i) for i in range(28)) + "\n"
        "Eigenkapital 326327 327013\nPassiva Fremdkapital 289323 262671\n"
    )
    pages = [
        fast_pass.Page(1, "Index only", 10, False, "DIGITAL", "TEXT_OK"),
        fast_pass.Page(2, ifrs_bs, len(ifrs_bs), False, "DIGITAL", "TEXT_OK"),
        fast_pass.Page(3, german_bs, len(german_bs), False, "DIGITAL", "TEXT_OK"),
    ]
    found = financials.statement_pages(pages, max_per_kind=2)
    assert 2 in found["BALANCE_SHEET"]
    assert 3 in found["BALANCE_SHEET"]


def test_metrics_canonical_folds_german_aliases() -> None:
    assert metrics.canonical("TOTAL_ASSETS") == "TOTAL_ASSETS"
    assert metrics.canonical("DEBT_TO_EIGENKAPITAL") == "DEBT_TO_EQUITY"
    assert metrics.canonical("FREMDKAPITAL_TO_AKTIVA") == "LIABILITIES_TO_ASSETS"


def test_vision_ocr_one_oriented_detects_sideways_scan(monkeypatch) -> None:
    class _Res:
        def __init__(self, txts, boxes, scores):
            self.txts = txts
            self.boxes = boxes
            self.scores = scores

    class _FakeEngine:
        def __call__(self, arr):
            _h, w = arr.shape[:2]
            if w == 200:
                tall = [[10, 10], [24, 10], [24, 110], [10, 110]]
                return _Res(["COVENANT", "CHECK", "TEST"], [tall, tall, tall], [0.5, 0.5, 0.5])
            wide = [[10, 10], [140, 10], [140, 26], [10, 26]]
            return _Res(["DSCR >= 1.25x"], [wide], [0.96])

    monkeypatch.setattr(vision, "_get_engine", lambda: _FakeEngine())
    buf = io.BytesIO()
    Image.new("RGB", (200, 400), "white").save(buf, "JPEG")
    page, text, _secs, deg = vision.ocr_one_oriented((7, buf.getvalue()))
    assert page == 7
    assert deg in (90, 270)
    assert "DSCR >= 1.25x" in text


def test_reconcile_table_rows_verify_value_neighbourhood(tmp_path: Path, monkeypatch) -> None:
    from dps.rules.reconcile import PageWords

    pw = PageWords(
        words=["minimum", "dscr", "leverage", "1.85", "3.50"],
        boxes=[[10.0, 10.0, 100.0, 20.0]] * 5,
        text="Minimum DSCR leverage 1.85 3.50",
        compact="MinimumDSCRleverage1.853.50",
        status="PASSED",
        table_rows=[("PASSED", ["Minimum DSCR", ">= 1.85"])],
        table_words={"minimum", "dscr", "1.85"},
    )
    man = SimpleNamespace(
        parse_run_id="run-1",
        status="COMPLETED",
        quality_status="PASSED",
        document_version_id="dv-1",
        source={"sha256": "a" * 64},
        tables=[],
        warnings=[],
        coverage=SimpleNamespace(
            units_total=1,
            units_missing=0,
            units_failed=0,
            units_blank=0,
            units_read=1,
            units_passed=1,
            units_review=0,
            tables_total=1,
            tables_review=0,
        ),
    )
    monkeypatch.setattr(reconcile, "load_parse", lambda _folder: (man, {1: pw}))
    monkeypatch.setattr(reconcile, "parser_identity", lambda _folder: ({"ctsdps": "0.2.0rc1"}, []))

    facts = [
        {
            "id": "f1",
            "fact_kind": "obligation",
            "metric_code": "DSCR",
            "category": "FINANCIAL",
            "operator": ">=",
            "quote": "Minimum DSCR | >= 1.85",
            "page_no": 1,
            "num_value": 1.85,
            "reasons_json": json.dumps(["VALUE_TAG:RATIO:1.85"]),
            "state": "grounded",
            "unit_raw": "ratio",
        }
    ]
    res = reconcile.reconcile(facts, tmp_path, "", "dv-1", "a" * 64, 1)
    assert res.facts["f1"]["state"] == "reconciled", res.facts["f1"]["reasons"]
    assert res.blockers == []


def test_vision_ocr_handles_numpy_arrays_and_parallel_fail_closed(tmp_path: Path, monkeypatch) -> None:
    """RapidOCR returns numpy arrays for boxes/scores/txts; hybrid_parser marks OCR errors REVIEW_REQUIRED."""

    class _NpRes:
        def __init__(self, txts, boxes, scores):
            self.txts = np.array(txts, dtype=object)
            self.boxes = np.array(boxes, dtype=float)
            self.scores = np.array(scores, dtype=float)

    class _NpEngine:
        def __call__(self, _arr):
            box = [[10, 10], [180, 10], [180, 28], [10, 28]]
            return _NpRes(["Interest Coverage >= 2.00x"], [box], [0.95])

    monkeypatch.setattr(vision, "_get_engine", lambda: _NpEngine())
    im = Image.new("RGB", (400, 200), "white")
    ImageDraw.Draw(im).rectangle([20, 40, 360, 160], fill="black")
    im2 = Image.new("RGB", (400, 200), "white")
    ImageDraw.Draw(im2).rectangle([20, 40, 360, 160], fill="black")
    pdf_path = tmp_path / "scan2p.pdf"
    im.save(pdf_path, "PDF", save_all=True, append_images=[im2])

    # 1. Numpy arrays from RapidOCR no longer raise ValueError: ambiguous truth value
    buf = io.BytesIO()
    im.save(buf, "PNG")
    pno, text, _secs, _deg = vision.ocr_one_oriented((1, buf.getvalue()))
    assert pno == 1 and "Interest Coverage >= 2.00x" in text

    # 2. Multi-page OCR executes parallel path cleanly and preserves OCR text without loading ONNX models
    monkeypatch.setattr(hybrid_parser, "_get_ocr", lambda parallel=False: _NpEngine())
    monkeypatch.setattr(
        vision,
        "ocr_pil_oriented",
        lambda _eng, _im: (["DSCR >= 1.50x"], [[[10, 10], [180, 10], [180, 28], [10, 28]]], [0.95], 0),
    )
    folder_ok, err_ok = hybrid_parser.parse_pdf(pdf_path, "dv-ok", tmp_path / "out_ok", "run-ok")
    assert err_ok == "" and folder_ok is not None
    man_ok, pages_ok = reconcile.load_parse(folder_ok)
    assert man_ok.quality_status == "PASSED"
    assert man_ok.coverage.units_review == 0
    assert "DSCR >= 1.50x" in pages_ok[2].text

    # 3. Any OCR failure fails closed -> ContentUnit + manifest REVIEW_REQUIRED
    def _boom(_eng, _im):
        raise RuntimeError("ocr boom")

    monkeypatch.setattr(vision, "ocr_pil_oriented", _boom)
    folder_err, err_msg = hybrid_parser.parse_pdf(pdf_path, "dv-err", tmp_path / "out_err", "run-err")
    assert err_msg == "" and folder_err is not None
    man_err, pages_err = reconcile.load_parse(folder_err)
    assert man_err.quality_status == "REVIEW_REQUIRED"
    assert man_err.coverage.units_review == 2
    assert pages_err[1].status == "REVIEW_REQUIRED" and pages_err[2].status == "REVIEW_REQUIRED"


def test_cert_ocr_numpy_arrays_and_multi_page_certificate_detection(tmp_path: Path, monkeypatch) -> None:
    """ocr_certificate handles RapidOCR numpy arrays & TEXT_SUSPECT pages; certificate matches titles on pages 1-3."""

    class _NpRes:
        def __init__(self, txts, boxes, scores):
            self.txts = np.array(txts, dtype=object) if txts is not None else None
            self.boxes = np.array(boxes, dtype=float) if boxes is not None else None
            self.scores = np.array(scores, dtype=float) if scores is not None else None

    class _CertOcrEngine:
        def __call__(self, arr, **_kw):
            box = [[10, 10], [180, 10], [180, 28], [10, 28]]
            return _NpRes(["Security Cover Ratio 1.25"], [box], [0.95])

    im1 = Image.new("RGB", (300, 200), "white")
    ImageDraw.Draw(im1).rectangle([10, 10, 250, 150], fill="black")
    pdf_path = tmp_path / "cert_scan.pdf"
    im1.save(pdf_path, "PDF")

    monkeypatch.setattr(ocr_certificate, "_engine", lambda: _CertOcrEngine())
    pages_in = [
        fast_pass.Page(1, "", 0, False, "SCANNED", "NO_TEXT"),
        fast_pass.Page(2, "(cid:12) broken glyphs", 20, False, "DIGITAL", "TEXT_SUSPECT"),
    ]
    # Also ensure _lines only zips first 1 page and page 2 maps cleanly via monkeypatched pdfium render
    class _FakePix:
        def to_pil(self):
            return im1

    class _FakePage:
        def render(self, scale=1.0):
            return _FakePix()

    class _FakeDoc:
        def __getitem__(self, _i):
            return _FakePage()

        def close(self):
            pass

    monkeypatch.setattr(ocr_certificate.pdfium, "PdfDocument", lambda _p: _FakeDoc())
    out = ocr_certificate.read_scanned(str(pdf_path), pages_in, include_suspect=True)
    assert all("Security Cover Ratio 1.25" in p.text for p in out)
    assert all(any(n.startswith("OCR:rot") for n in p.notes) for p in out)

    # Multi-page certificate title check matches page 2 cover-plus-cert while refusing "Form of ..."
    multi = [
        fast_pass.Page(1, "Investor Report March 2025", 25, False, "DIGITAL", "TEXT_OK"),
        fast_pass.Page(2, "Compliance Certificate for the Period Ended 31 March 2025", 57, False, "DIGITAL", "TEXT_OK"),
    ]
    assert certificate.looks_like_certificate(multi) is not None
    form_only = [
        fast_pass.Page(1, "Schedule 7", 10, False, "DIGITAL", "TEXT_OK"),
        fast_pass.Page(2, "Form of Compliance Certificate attached hereto.", 45, False, "DIGITAL", "TEXT_OK"),
    ]
    assert certificate.looks_like_certificate(form_only) is None

    rep = [
        fast_pass.Page(1, "Investor Summary", 16, False, "DIGITAL", "TEXT_OK"),
        fast_pass.Page(2, "Security Cover Ratio 1.27x", 24, False, "DIGITAL", "TEXT_OK"),
        fast_pass.Page(3, "Interest Cover covenant table", 29, False, "DIGITAL", "TEXT_OK"),
    ]
    assert certificate.looks_like_covenant_report(rep) is True


def test_preflight_and_run_doc_unpack_5tuple_ocr_task(tmp_path: Path, monkeypatch) -> None:
    """worker._preflight and run_document._main unpack the 5-tuple returned by run_scanned.ocr_task without ValueError,
    and worker._provenance reflects reconcile.active_parser_id()."""
    from dps.parsing import schedules
    from dps.pipeline import run_document, run_scanned
    from dps.service import worker

    pdf_path = tmp_path / "am.pdf"
    pdf_path.write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(fast_pass, "page_count", lambda _p: 1)
    pages_in = [fast_pass.Page(1, "", 0, False, "SCANNED", "NO_TEXT")]

    class _FakeExec:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def map(self, fn, items):
            return [fn(it) for it in items]

    monkeypatch.setattr("concurrent.futures.ThreadPoolExecutor", _FakeExec)
    monkeypatch.setattr(
        run_scanned,
        "ocr_task",
        lambda a: (
            a[1],
            "Section 5.01 is amended to delete the stricken text and double-underlined text.",
            0.1,
            None,
            90,
        ),
    )
    pre = worker._preflight(str(pdf_path), pages_in, tmp_path / "pre_out")
    assert pre["ocr_pages"] == [1] and len(pre["hits"]) == 1

    # Also verify worker._provenance tracks active_parser_id()
    monkeypatch.setenv("DPS_PARSER_ENGINE", "v3_hybrid")
    monkeypatch.setenv("DPS_ENFORCE_FROZEN_PARSER", "false")
    prov = worker._provenance({})
    assert prov["parser_code_sha256"] == reconcile.active_parser_id()

    # Verify run_document targeted schedule OCR also unpacks 5-tuple cleanly
    monkeypatch.setattr(fast_pass, "read", lambda _p: [])
    monkeypatch.setattr(schedules, "amortisation_schedules", lambda _p, _r: ([], []))
    monkeypatch.setattr(schedules, "pages_to_ocr", lambda _s, _f: {1})
    monkeypatch.setattr(schedules, "ocr_rows", lambda t: t)
    monkeypatch.setattr(run_scanned, "ocr_task", lambda a: (a[1], "1 01-01-2026 100.00", 0.05, None, 0))
    doc_summary = run_document.main(str(pdf_path), str(tmp_path / "run_doc_out"))
    assert doc_summary["schedule"]["targeted_ocr"]["pages"] == [1]


def test_routing_docx_long_agreement_ignores_midbody_amendment_phrase() -> None:
    """Long DOCX section pages mentioning 'amendment to' in mid-body prose must still route as agreement."""
    from types import SimpleNamespace

    from dps.pipeline import routing

    filler = " ".join(["covenant obligation borrower facility clause payment schedule"] * 80)
    pages = [
        SimpleNamespace(
            number=1,
            text="LOAN AGREEMENT\nStandard Terms and Conditions\nThe Borrower shall pay interest and principal.\n"
            + filler,
            kind="DIGITAL",
            quality="TEXT_OK",
            notes=[],
        ),
        SimpleNamespace(number=2, text=filler, kind="DIGITAL", quality="TEXT_OK", notes=[]),
        SimpleNamespace(
            number=3,
            text=filler + "\n15.2 Any amendment to this Agreement requires written lender consent.",
            kind="DIGITAL",
            quality="TEXT_OK",
            notes=[],
        ),
    ]
    found = routing.classify(pages, 3)
    assert "agreement" in found and "amendment" not in found
    assert routing.route("onboarding", pages, 3)["decision"] == "PROCEED"

    # Real cover-page amendment still routes as amendment even though the title names a Credit Agreement
    amend_pages = [
        SimpleNamespace(
            number=1,
            text="FIRST AMENDMENT TO CREDIT AGREEMENT\nSection 5.01 is hereby amended as follows: DSCR >= 1.25x.\n",
            kind="DIGITAL",
            quality="TEXT_OK",
            notes=[],
        )
    ]
    found_amd = routing.classify(amend_pages, 1)
    assert "amendment" in found_amd
    assert routing.route("amendment", amend_pages, 1)["decision"] == "PROCEED"


def test_csv_fastpath_canonical_metric_alias_and_confirm_route(tmp_path: Path) -> None:
    """Canonical CSV with metric alias resolves via DET_TABLE and confirms route."""
    from dps.extraction import deterministic
    from dps.service import worker

    csv_p = tmp_path / "cov.csv"
    csv_p.write_text(
        "metric;value;as_of_date;currency\nDSCR;1.62;2026-09-30;USD\nLEVERAGE;2.85;2026-09-30;USD\n",
        encoding="utf-8",
    )
    items = deterministic.tabular_items(csv_p)
    assert items is not None and len(items) == 2
    assert [it["metric"] for it in items] == ["DSCR", "TOTAL_DEBT_TO_EBITDA"]
    out = worker._confirm_route(
        {"workflow": "financials"},
        {"pages": fast_pass.read(str(csv_p)), "total": 1, "path": str(csv_p)},
        {"fastpath": "DET_TABLE"},
        tmp_path,
    )
    assert out.get("confirmed") == "runner_evidence" and "mismatch" not in out


def test_gates_count_check_value_tag_and_r1_cache_parity() -> None:
    """NEEDS_CONFIRMATION items carrying value_tag count as covered and cached r1_verify matches uncached."""
    from dps.rules import gates

    inst = [{"sid": "P058-S006"}]
    items = [
        {
            "state": "NEEDS_CONFIRMATION",
            "threshold": None,
            "value_tag": "AMOUNT:$100,000",
            "reasons": ["CURRENCY_ASSUMED"],
            "sentence_ids": ["P058-S006"],
        }
    ]
    assert gates.count_check(inst, items, {})["clear"] is True

    win = "The Borrower shall ensure the Leverage Ratio does not exceed 3.00:1 at any time."
    cache: dict = {}
    uncached = gates.r1_verify("Leverage Ratio <= 3.00:1", win)
    c1 = gates.r1_verify("Leverage Ratio <= 3.00:1", win, _win_cache=cache)
    c2 = gates.r1_verify("Leverage Ratio >= 3.00:1", win, _win_cache=cache)
    assert c1 == uncached and c2 == gates.r1_verify("Leverage Ratio >= 3.00:1", win)


def test_rotated_ocr_bbox_maps_back_to_pdf_points(monkeypatch) -> None:
    """90/270-degree rotated scan OCR lines map back into original PDF coordinates instead of full page."""
    from PIL import Image

    from dps.parsing import hybrid_parser, vision

    img = Image.new("RGB", (600, 800), "white")
    fake_boxes = [[[10.0, 20.0], [110.0, 20.0], [110.0, 40.0], [10.0, 40.0]]]
    monkeypatch.setattr(hybrid_parser, "_get_ocr", lambda parallel=False: object())

    for deg, expected_x0_less_than_w in ((90, True), (270, True), (180, True)):
        monkeypatch.setattr(
            vision,
            "ocr_pil_oriented",
            lambda _eng, _im, d=deg: (["Covenant line"], fake_boxes, [0.99], d),
        )
        lines = hybrid_parser._ocr_lines_with_boxes(img, 600.0, 800.0, 1.0)
        assert len(lines) == 1
        _txt, box = lines[0]
        assert box != [0.0, 0.0, 600.0, 800.0]
        assert 0.0 <= box[0] < box[2] <= 600.0 and expected_x0_less_than_w
        assert 0.0 <= box[1] < box[3] <= 800.0


def test_call_wire_strict_rescue_on_micro_retry_syntax_error() -> None:
    """When tuple micro-retry emits invalid syntax (e.g. scalar sids), strict_schema rescue recovers it."""
    import json
    from types import SimpleNamespace

    from dps.export import wire
    from dps.extraction import extractor

    calls = []

    class _FakeClient:
        provider = "azure:test"

        def call_raw(self, payload, check=None):
            calls.append(payload)
            if len(calls) == 1:
                row0 = ["G", "Lien", [0], "no liens", None, None, "NONE", None, "B", None, 0]
                raw = json.dumps({"i": [row0], "n": []})
            elif len(calls) == 2:
                # Tuple micro-retry emits scalar 0 for sids -> decoded.errors & still missing index 1
                bad_row = ["R", "Cert", 0, "deliver cert", None, None, "DELIVER", None, "B", None, 0]
                raw = json.dumps({"i": [bad_row], "n": []})
            else:
                # Third call uses strict_schema
                assert payload["response_format"]["type"] == "json_schema"
                raw = json.dumps({
                    "i": [{
                        "k": "R", "t": "Cert", "s": [0], "e": "deliver cert", "m": None,
                        "v": None, "o": "DELIVER", "q": "QUARTERLY", "a": "B", "d": None, "f": 0,
                    }],
                    "n": [],
                })
            return check(raw), {"seconds": 0.1, "usage": {"prompt_tokens": 10, "completion_tokens": 5}}

    by_sid = {
        "P001-S001": SimpleNamespace(sid="P001-S001", text="No liens permitted.", clause_id="7.1", page=1, nums=[]),
        "P001-S002": SimpleNamespace(sid="P001-S002", text="Deliver certificate.", clause_id="7.2", page=1, nums=[]),
    }
    wp = wire.WirePack("compact_tuple", "H\n", ["P001-S001", "P001-S002"], by_sid, ["P001-S001", "P001-S002"])
    out, meta = extractor.call_wire(_FakeClient(), wp)
    assert len(calls) == 3
    assert meta["micro_retry"]["strict_rescue"] == 1
    assert meta["wire"]["missing_after_retry"] == []
    assert [it["sentence_ids"] for it in out["items"]] == [["P001-S001"], ["P001-S002"]]


def test_partial_gap_reconciles_safely_and_scopes_clean_facts() -> None:
    """Partial COUNT_CHECK_GAPS keeps job review_ready (non-approvable) while reconciled clean facts stay unchecked."""
    from dps.cts import bridge, payload

    job = {"state": "review_ready", "error_detail": '["text:COUNT_CHECK_GAPS:P104-S001"]'}
    assert payload.check({"state": "grounded"}, job) == (False, [])
    assert payload.check({"state": "unresolved"}, job)[0] is True
    status, msg = bridge._outcome(job, 10)
    assert status == "COMPLETED" and msg.startswith("DPS could not finish every check")

    # Failed packs still flag every fact
    bad = {"state": "review_ready", "error_detail": '["text:FAILED_OR_TRUNCATED_PACKS:pack-01"]'}
    assert payload.check({"state": "grounded"}, bad)[0] is True


def test_bridge_cli_help_exits_without_polling() -> None:
    """`dps-bridge --help` parses CLI flags cleanly instead of entering run_forever()."""
    import pytest

    from dps.cts import bridge

    with pytest.raises(SystemExit) as exc:
        bridge.main(["--help"])
    assert exc.value.code == 0
