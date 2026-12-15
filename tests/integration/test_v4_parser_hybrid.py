"""V4 Slice 1 verification tests for v3_hybrid parser, reconcile identity gating, and speculative parse."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from dps.parsing import hybrid_parser
from dps.rules import reconcile
from dps.service import db, worker

_ROOT = Path(__file__).resolve().parents[2]
_AED = _ROOT / "docs/samples/onboarding/ae_aed440m_term_facility.pdf"
_NV5_AMEND = _ROOT / "docs/samples/amendment/nv5_amendment1_2020-05-05_ex10-1.pdf"


@pytest.mark.skipif(not _AED.is_file(), reason="docs/samples/ not present")
def test_v3_hybrid_line_bboxes_and_tables(tmp_path: Path) -> None:
    pdf = _AED
    out, err = hybrid_parser.parse_pdf(pdf, "dv-aed-test", tmp_path)
    assert err == ""
    assert out is not None

    manifest, pages = reconcile.load_parse(out)
    assert manifest.source["unit_count"] == 151
    prov = json.loads((out / "provenance.json").read_text(encoding="utf-8"))
    assert prov["engine"] == "v3_hybrid"
    assert prov["code_sha256"] == hybrid_parser.code_sha256()
    assert prov["ocr_pages"] == []

    # Line bounding boxes must be real line coordinates, not degenerate full-page fallbacks
    page1_boxes = [b for b in pages[1].boxes if b is not None]
    assert page1_boxes
    assert any(b[0] > 0.0 or b[2] < 500.0 for b in page1_boxes)
    # Table rows extracted via geotable match the genuine numeric schedule pages
    assert any(pages[p].table_rows for p in pages)


def test_v3_hybrid_sideways_scan_orientation_recovery(monkeypatch) -> None:
    class _Res:
        def __init__(self, txts, boxes, scores):
            self.txts = txts
            self.boxes = boxes
            self.scores = scores

    calls: list[tuple[int, int]] = []

    class _FakeOcr:
        def __call__(self, arr):
            h, w = arr.shape[:2]
            calls.append((w, h))
            # Sideways input (w < h, tall narrow boxes) vs rotated upright (w > h, wide boxes)
            if w == 200:
                tall = [[10, 10], [25, 10], [25, 120], [10, 120]]
                return _Res(["COVENANT", "RATIO", "TEST"], [tall, tall, tall], [0.55, 0.50, 0.52])
            wide = [[10, 10], [150, 10], [150, 28], [10, 28]]
            return _Res(["DSCR >= 1.50x", "Leverage <= 3.00x"], [wide, wide], [0.95, 0.96])

    monkeypatch.setattr(hybrid_parser, "_get_ocr", lambda: _FakeOcr())
    im = Image.new("RGB", (200, 400), color="white")
    lines = hybrid_parser._ocr_lines_with_boxes(im, 612.0, 792.0, 2.0)
    assert [t for t, _ in lines] == ["DSCR >= 1.50x", "Leverage <= 3.00x"]
    assert any(w == 400 for w, _ in calls)


@pytest.mark.skipif(not _NV5_AMEND.is_file(), reason="docs/samples/ not present")
def test_reconcile_parser_identity_accepts_v3_hybrid_and_rejects_tamper(tmp_path: Path, monkeypatch) -> None:
    pdf = _NV5_AMEND
    out, err = hybrid_parser.parse_pdf(pdf, "dv-nv5-id", tmp_path)
    assert err == "" and out is not None

    # Default frozen enforcement rejects non-ctsdps provenance
    monkeypatch.setenv("DPS_PARSER_ENGINE", "v3_hybrid")
    monkeypatch.setenv("DPS_ENFORCE_FROZEN_PARSER", "true")
    _, bad_frozen = reconcile.parser_identity(out)
    assert any("PARSER_IDENTITY_MISMATCH" in b for b in bad_frozen)

    # Disabling frozen enforcement accepts verified v3_hybrid code_sha256
    monkeypatch.setenv("DPS_ENFORCE_FROZEN_PARSER", "false")
    _, ok_hybrid = reconcile.parser_identity(out)
    assert ok_hybrid == []

    # Tampering code_sha256 fails closed even in v3_hybrid mode
    prov_path = out / "provenance.json"
    prov = json.loads(prov_path.read_text(encoding="utf-8"))
    prov["code_sha256"] = "0" * 64
    prov_path.write_text(json.dumps(prov), encoding="utf-8")
    _, bad_tamper = reconcile.parser_identity(out)
    assert any("PARSER_IDENTITY_MISMATCH" in b for b in bad_tamper)


def test_worker_speculative_parse_runs_for_pdf(tmp_path: Path, monkeypatch) -> None:
    db_file = tmp_path / "spec.db"
    eng = db.engine(f"sqlite:///{db_file}")
    db.md.create_all(eng)
    pdf = tmp_path / "dummy.pdf"
    # The coverage pass reads the source even with a stubbed extractor. Use a real blank page.
    import pypdfium2 as pdfium

    blank = pdfium.PdfDocument.new()
    blank.new_page(300, 300).close()
    blank.save(str(pdf))
    blank.close()

    seen: dict[str, object] = {}

    def _fake_parse(doc_path, dv_id, out_root, cancel=None):
        seen["called"] = (doc_path, dv_id, cancel is not None)
        out_root.mkdir(parents=True, exist_ok=True)
        return out_root, ""

    monkeypatch.setenv("DPS_SPECULATIVE_PARSE", "1")
    monkeypatch.setenv("DPS_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setattr(reconcile, "run_parser", _fake_parse)
    monkeypatch.setattr(worker, "_reconcile_safely", lambda *a, **kw: seen.setdefault("preparsed", kw.get("preparsed")))
    monkeypatch.setattr(
        worker,
        "_route",
        lambda *_a, **_kw: {
            "decision": "PROCEED",
            "reason": None,
            "confirmed": "first_pages",
            "total": 1,
            "found": {},
            "read_ms": 0.1,
        },
    )
    monkeypatch.setitem(
        worker.RUNNERS,
        "onboarding",
        lambda *_a, **_kw: (
            [],
            {"complete": True, "incomplete_reasons": [], "lane_seconds": {}, "statement_pages": {}},
        ),
    )

    now = db.now()
    with eng.begin() as c:
        c.execute(
            db.cov_dps_job.insert().values(
                id="job-spec-1",
                cp_id="CP-1",
                workflow="onboarding",
                priority="SINGLE",
                state="running",
                stage="running",
                single_flight_key="sf-1",
                idempotency_key="ik-1",
                document_version_ids=json.dumps([{"path": str(pdf), "document_version_id": "dv-1"}]),
                spec_version="v4",
                attempt=1,
                worker_id="w1",
                created_date=now,
                created_by="test",
                modified_date=now,
                modified_by="test",
                version="v1",
            )
        )
    worker._process(eng, "job-spec-1", "w1")
    with eng.connect() as c:
        row = c.execute(db.cov_dps_job.select()).mappings().first()
        assert row is not None and row["error_detail"] is None, row["error_detail"]
    assert seen["called"] == (str(pdf), "dv-1", True)
    assert seen["preparsed"] is not None and seen["preparsed"][1] == ""
