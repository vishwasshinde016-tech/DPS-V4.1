"""V4 Slice 2 & 3 tests: multilingual/acronym _quality and CSV/DOCX/XLSX native upgrades."""

from __future__ import annotations

import zipfile
from pathlib import Path

import openpyxl

from dps.extraction import deterministic, fast_pass


def test_quality_handles_acronyms_diacritics_and_non_latin() -> None:
    # Financial acronyms and corporate suffixes no longer cause false TEXT_SUSPECT
    q, sc = fast_pass._quality("HSBC plc and DWF LLP confirmed MPL RCV NHH SWS KPI via www portal")
    assert q == "TEXT_OK" and sc == 1.0

    # European diacritics (German / French / Spanish)
    q_de, sc_de = fast_pass._quality("Konzernabschluss Geschäftsführung Übersicht Aktiva Passiva Eigenkapital")
    assert q_de == "TEXT_OK" and sc_de >= 0.92

    # Non-Latin Unicode scripts (Devanagari, Sinhala, Arabic, CJK)
    for sample in (
        "महावितरण वित्तीय विवरण अनुपालन प्रमाणपत्र",
        "ලංකා ණය ගිවිසුම මූල්‍ය ප්‍රකාශන",
        "اتفاقية التسهيل المالي نسبة تغطية خدمة الدين",
        "財務諸表 債務償還能力比率 四半期報告書",
    ):
        qs, scs = fast_pass._quality(sample)
        assert qs == "TEXT_OK" and scs >= 0.95


def test_quality_catches_font_corruption_and_cids() -> None:
    q_rep, _ = fast_pass._quality("Valid words \ufffd\ufffd\ufffd\ufffd\ufffd broken glyphs")
    assert q_rep == "TEXT_SUSPECT"

    q_cid, _ = fast_pass._quality("Clause 12 (cid:12) (cid:19) (cid:42) (cid:88) broken")
    assert q_cid == "TEXT_SUSPECT"

    q_gib, _ = fast_pass._quality("xzqwp kjhfd mnbvc qwertz yxcvb plokm")
    assert q_gib == "TEXT_SUSPECT"

    q_empty, sc_empty = fast_pass._quality("123456   ---")
    assert q_empty == "NO_TEXT" and sc_empty == 0.0


def test_csv_semicolon_cp1252_and_tabs(tmp_path: Path) -> None:
    p = tmp_path / "cov_semi.csv"
    raw = "metric;value;as_of_date;currency\r\nDSCR\xa0;1.45;2026-09-30;EUR\r\n"
    p.write_bytes(raw.encode("cp1252"))

    rows, enc = deterministic._csv_read(p)
    assert enc == "cp1252"
    assert rows is not None and rows[1][1] == "1.45"

    items = deterministic.tabular_items(p)
    assert items and len(items) == 1
    assert items[0]["metric"] == "DSCR"
    assert items[0]["state"] == "NEEDS_CONFIRMATION"
    assert any(r.startswith("CSV_ENCODING_ASSUMED:cp1252") for r in items[0]["reasons"])

    # fast_pass.csv_cells converts unquoted ';' -> '\t' without corrupting quoted decimals/commas
    tabbed = fast_pass.csv_cells('Metric;Value;Quote\nDSCR;1.45;"1,234.56;ok"')
    assert tabbed == 'Metric\tValue\tQuote\nDSCR\t1.45\t"1,234.56;ok"'


def test_xlsx_skips_hidden_sheets_and_flags_notes(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("DPS_WORK_DIR", str(tmp_path / "work"))
    p = tmp_path / "hidden.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Covenants"
    ws.append(["metric", "value", "as_of_date", "currency"])
    ws.append(["DSCR", 1.5, "2026-06-30", "USD"])
    ws.row_dimensions[2].hidden = False

    ws_hid = wb.create_sheet("ScratchHidden")
    ws_hid.sheet_state = "hidden"
    ws_hid.append(["internal_scratch_only", 999])
    ws_hid.row_dimensions[1].hidden = True
    wb.save(p)

    items = deterministic.tabular_items(p)
    assert items and len(items) == 1
    assert items[0]["metric"] == "DSCR"
    assert items[0]["state"] == "NEEDS_CONFIRMATION"
    assert any("HIDDEN_SHEET_SKIPPED:ScratchHidden(hidden)" in r for r in items[0]["reasons"])

    pages, _ = fast_pass.units(str(p))
    assert any("HIDDEN_SHEET:ScratchHidden(hidden)" in n for n in pages[0].notes)
    assert any("HIDDEN_ROWS:1" in n for n in pages[0].notes)


def test_docx_tracked_changes_and_nested_tables_audit(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("DPS_WORK_DIR", str(tmp_path / "work"))
    p = tmp_path / "tracked.docx"
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    )
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        "<w:p><w:r><w:t>Maximum Leverage Ratio shall not exceed </w:t></w:r>"
        '<w:del w:id="1"><w:r><w:delText>3.50x</w:delText></w:r></w:del>'
        '<w:ins w:id="2"><w:r><w:t>4.00x</w:t></w:r></w:ins></w:p>'
        "<w:tbl><w:tr><w:tc><w:tbl><w:tr><w:tc><w:p><w:r><w:t>Nested Cell</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
        "</w:tc></w:tr></w:tbl>"
        "</w:body></w:document>"
    )
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", doc_xml)

    pages, _ = fast_pass.units(str(p))
    assert "TRACKED_CHANGES" in pages[0].notes
    assert "NESTED_TABLES_DETECTED" in pages[0].notes
    assert "[DEL: 3.50x -> INS: 4.00x]" in pages[-1].text
    # Original paragraph locator still resolves cleanly
    assert fast_pass.locate(str(p), 1, "Maximum Leverage Ratio") is not None


def test_calamine_prescreen_non_canonical_xlsx_and_strict_ooxml(tmp_path: Path, monkeypatch) -> None:
    """Non-canonical workbooks skip openpyxl after calamine pre-screen; Strict OOXML namespaces also audit."""
    monkeypatch.setenv("DPS_WORK_DIR", str(tmp_path / "work"))
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Cover"
    ws.append(["Deal Name", "Notes", "Prepared By"])
    ws.append(["Project Alpha", "Internal summary only", "Analyst"])
    xlsx_path = tmp_path / "non_canonical.xlsx"
    wb.save(xlsx_path)

    # Non-canonical workbook is cleanly rejected after calamine pre-screen (returns None -> standard pipeline)
    assert deterministic._xlsx_sheets(xlsx_path) is None
    assert deterministic.tabular_items(xlsx_path) is None

    # Strict OOXML DOCX namespace (http://purl.oclc.org/ooxml/wordprocessingml/main)
    p = tmp_path / "strict.docx"
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-officedocument.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://purl.oclc.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    )
    strict_doc = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://purl.oclc.org/ooxml/wordprocessingml/main"><w:body>'
        "<w:p><w:r><w:t>DSCR shall be at least </w:t></w:r>"
        '<w:del w:id="1"><w:r><w:delText>1.10x</w:delText></w:r></w:del>'
        '<w:ins w:id="2"><w:r><w:t>1.25x</w:t></w:r></w:ins></w:p>'
        "<w:tbl><w:tr><w:tc><w:tbl><w:tr><w:tc><w:p><w:r><w:t>Nested</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
        "</w:tc></w:tr></w:tbl>"
        "</w:body></w:document>"
    )
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", strict_doc)

    has_tracked, has_nested, revs = fast_pass._docx_ooxml_audit(str(p))
    assert has_tracked is True and has_nested is True
    assert "[DEL: 1.10x -> INS: 1.25x]" in revs
