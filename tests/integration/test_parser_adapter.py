"""Wave 2 post-freeze v3_hybrid parser adapter & shadow parity gate tests."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

from dps.parsing import hybrid_parser
from dps.rules import reconcile


def _make_text_pdf(tmp_path: Path, name: str = "sample.pdf") -> Path:
    img = Image.new("RGB", (612, 792), "white")
    draw = ImageDraw.Draw(img)
    draw.text((72, 100), "7.01 Leverage Ratio shall not exceed 4.25:1.00.", fill="black")
    pdf = tmp_path / name
    img.save(pdf, "PDF")
    return pdf


def test_default_engine_is_frozen_and_hybrid_blocked_when_enforced(monkeypatch, tmp_path):
    monkeypatch.delenv("DPS_PARSER_ENGINE", raising=False)
    monkeypatch.delenv("DPS_ENFORCE_FROZEN_PARSER", raising=False)
    assert hybrid_parser.engine_mode() == "frozen_ctsdps"
    assert hybrid_parser.frozen_enforced() is True

    monkeypatch.setenv("DPS_PARSER_ENGINE", "v3_hybrid")
    folder, err = reconcile._run_parser(str(_make_text_pdf(tmp_path)), "dv-1", tmp_path / "out")
    assert folder is None and err.startswith("PARSER_FROZEN_ENFORCED:")


def test_v3_hybrid_publishes_udr_v2_and_passes_shadow_parity_on_identical_digital(monkeypatch, tmp_path):
    # Create a real text-layer PDF via minimal valid PDF bytes
    pdf = tmp_path / "digital.pdf"
    stream = b"BT /F1 12 Tf 72 720 Td (7.01 Leverage Ratio <= 4.25:1.00) Tj ET"
    pdf_bytes = (
        b"%PDF-1.4\n"
        b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Count 1/Kids[3 0 R]>>endobj\n"
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]"
        b"/Resources<</Font<</F1 4 0 R>>>>/Contents 5 0 R>>endobj\n"
        b"4 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj\n"
        + f"5 0 obj<</Length {len(stream)}>>stream\n".encode("ascii")
        + stream
        + b"\nendstream endobj\n"
        b"xref\n0 6\n0000000000 65535 f \n0000000009 00000 n \n0000000056 00000 n \n"
        b"0000000111 00000 n \n0000000229 00000 n \n0000000297 00000 n \n"
        b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n395\n%%EOF\n"
    )
    pdf.write_bytes(pdf_bytes)

    monkeypatch.setenv("DPS_PARSER_ENGINE", "v3_hybrid")
    monkeypatch.setenv("DPS_ENFORCE_FROZEN_PARSER", "false")
    out_a, err_a = reconcile._run_parser(str(pdf), "dv-dig", tmp_path / "a")
    out_b, err_b = hybrid_parser.parse_pdf(str(pdf), "dv-dig", tmp_path / "b")
    assert err_a == "" and err_b == "" and out_a is not None and out_b is not None

    man, pages = reconcile.load_parse(out_a)
    assert man.schema_version == "udr.v2"
    assert man.status == "COMPLETED"
    assert 1 in pages and "4.25:1.00" in pages[1].text

    parity = hybrid_parser.shadow_parity(out_a, out_b)
    assert parity["pass"] is True and parity["parity"] >= 0.995
