"""Two-tier certificate table reader (V3 7.4) on the real sample certificates. Offline: no parser run, no model call.

Expected values were read from the rendered pages (Southern Water Sep 2024 p16 and p20, Maithon Dec 2024 p6). Tier 1
reads Parser V1's own udr.v2 tables of the same Southern Water PDF, copied verbatim into
fixtures/sw_parser_v1_tables.json (ctsdps 0.2.0rc1, code_sha256 57372c21, source sha256 3e43db18).
"""

from __future__ import annotations

import hashlib
import json
import statistics
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from dps.extraction import certificate, fast_pass
from dps.parsing import tables

ROOT = Path(__file__).resolve().parents[2]
CERTS = ROOT / "docs" / "samples" / "monitoring-certificate"
SW = CERTS / "uk_southern_water_compliance_sep2024.pdf"
MAITHON = CERTS / "in_tatapower_maithon_security_cover.pdf"
VITAL = CERTS / "no_bond_covenant_calculations_jun2025.pdf"
FIXTURE = Path(__file__).parent / "fixtures" / "sw_parser_v1_tables.json"
SW_REF = "2024-09-30"  # the report date: the latest actual column is 31 Mar 2024, 2025 and 2026 are projected
pytestmark = pytest.mark.skipif(
    not all(p.is_file() for p in (SW, MAITHON, VITAL)),
    reason="docs/samples/ not present",
)


def _udr_tables() -> dict[str, SimpleNamespace]:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert data["code_sha256"].startswith("57372c21") and data["schema_version"] == "udr.v2"
    assert data["source_sha256"] == hashlib.sha256(SW.read_bytes()).hexdigest()  # the same PDF this file tests
    return {
        t["table_id"]: SimpleNamespace(
            table_id=t["table_id"], rows=t["rows"], structure_score=t["structure_score"],
            locator=SimpleNamespace(**t["locator"]),
        )
        for t in data["tables"]
    }  # fmt: skip


@pytest.fixture(scope="module")
def sw_pages():
    return fast_pass.read(str(SW))


@pytest.fixture(scope="module")
def sw_text(sw_pages):
    return {p.number: p.text for p in sw_pages}


def _by_label(rows) -> dict[str, tables.Row]:
    return {r.label: r for r in rows}


def _fig(row, role, level=None):
    return next(f for f in row.figures if f.role == role and (level is None or f.level == level))


def _provenance(f) -> tuple:
    return f.table_id, f.row_idx, f.col_idx, f.column, f.column_x


# -- Tier 1: Parser V1's grid ----------------------------------------------------------------------------------------


def test_tier1_reads_trigger_default_and_actual_columns_on_sw_p16(sw_text):
    t = _udr_tables()["TABLE-00007"]
    assert t.structure_score >= tables.GRID_MIN_SCORE
    rows = _by_label(tables.classify_structured_grid(t.rows, t.locator, table_id=t.table_id, ref=SW_REF,
                                                     text=sw_text[16]))  # fmt: skip
    adj = rows["Class A Adjusted ICR"]  # p16: Trigger 1.3, Default N/A, 31 Mar 2024 8.8
    a, trig = _fig(adj, "actual"), _fig(adj, "threshold")
    assert (a.raw, a.period, trig.raw, trig.level, trig.operator) == ("8.8", "2024-03-31", "1.3", "trigger", ">=")
    assert [f.level for f in adj.figures if f.role == "threshold"] == ["trigger"]  # N/A under Default: no figure
    icr = rows["Class A ICR"]  # Trigger N/A, Default 1.6
    assert [(f.raw, f.level) for f in icr.figures if f.role == "threshold"] == [("1.6", "default")]
    pm = rows["Class A Post Maintenance ICR"]  # Default 1.0, 31 Mar 2024 1.9
    assert (_fig(pm, "actual").raw, _fig(pm, "threshold").raw, _fig(pm, "threshold").level) == ("1.9", "1.0", "default")
    # provenance: Parser V1's table, row and column; a Parser V1 column has no x geometry
    assert _provenance(a)[:3] == ("TABLE-00007", 12, 8) and a.column.startswith("31 Mar 2024")
    assert _provenance(trig) == ("TABLE-00007", 12, 2, "Trigger", None)
    assert _provenance(_fig(icr, "threshold"))[2:4] == (3, "Default")
    # each figure points at its printed number in the page text (the line and offset the certificate tags)
    line = sw_text[16].splitlines()[a.line_no]
    assert line[a.start : a.start + 3] == "8.8" and line[trig.start : trig.start + 3] == "1.3"


def test_tier1_and_tier2_agree_on_sw_p16_p17(sw_text):
    udr = _udr_tables()
    for tid, page in (("TABLE-00007", 16), ("TABLE-00008", 17)):
        t = udr[tid]
        t1 = tables.classify_structured_grid(t.rows, t.locator, table_id=tid, ref=SW_REF, text=sw_text[page])
        text, boxes = tables.page_boxes(str(SW), page)
        t2 = tables.read_page(text, boxes, page, SW_REF)

        def key(rows):
            return sorted((r.label, f.role, f.raw, f.level, f.period, f.operator, f.line_no, f.start)
                          for r in rows for f in r.figures)  # fmt: skip

        assert len(t1) == len(t2) == 6
        assert key(t1) == key(t2)


def test_tier1_merged_header_is_ambiguous_not_guessed(sw_text):
    """Parser V1 merged p20's header cells ("Lock-up Trigger", "Default 31 Mar 2020"): the classifier gives none of
    those values to a column; it holds the rows and lists the values as ambiguous."""
    t = _udr_tables()["TABLE-00012"]
    assert t.structure_score < tables.GRID_MIN_SCORE  # read_tiers would not use it; the classifier still refuses
    rows = tables.classify_structured_grid(t.rows, t.locator, table_id=t.table_id, ref=SW_REF, text=sw_text[20])
    assert rows and all(r.held and r.held.startswith("TABLE_COLUMN_AMBIGUOUS") for r in rows)
    assert all(not r.figures for r in rows)
    lines = sw_text[20].splitlines()
    held_values = {lines[li][st:].split()[0] for r in rows for li, st in r.ambiguous}
    assert "3,450.8" in held_values  # the 31 Mar 2020 Class A Net Indebtedness, printed under no single header


# -- Tier 2: per-character boxes ---------------------------------------------------------------------------------


def test_tier2_lockup_trigger_default_columns_on_sw_p20():
    text, boxes = tables.page_boxes(str(SW), 20)
    rows = _by_label(tables.read_page(text, boxes, 20, SW_REF))
    senior = rows["Senior RAR"]  # Lock-up 0.850, Trigger 0.900, Default 0.950, 31 Mar 2024 0.695
    levels = {f.level: f for f in senior.figures if f.role == "threshold"}
    assert {k: f.raw for k, f in levels.items()} == {"lock_up": "0.850", "trigger": "0.900", "default": "0.950"}
    assert {f.operator for f in levels.values()} == {"<="}
    actual = _fig(senior, "actual")
    assert (actual.raw, actual.period) == ("0.695", "2024-03-31")
    class_a = rows["Class A RAR"]  # Trigger 0.750, Default 0.950: nothing under Lock-up
    got = {f.level: f.raw for f in class_a.figures if f.role == "threshold"}
    assert got == {"trigger": "0.750", "default": "0.950"}
    # provenance: one table, the row's line, each column's index, header and x span; spans ordered as printed
    figs = [levels["lock_up"], levels["trigger"], levels["default"], actual]
    assert len({f.table_id for f in figs}) == 1 and figs[0].table_id.startswith("p20h")
    assert all(f.row_idx == senior.line_no for f in figs)
    assert [f.column for f in figs[:3]] == ["Lock-up", "Trigger", "Default"]
    xs = [f.column_x for f in figs]
    assert all(x and x[0] < x[1] for x in xs) and [x[0] for x in xs] == sorted(x[0] for x in xs)
    assert [f.col_idx for f in figs] == sorted(f.col_idx for f in figs)


def test_tier2_maithon_p6_actual_and_requirement():
    text, boxes = tables.page_boxes(str(MAITHON), 6)
    rows = _by_label(tables.read_page(text, boxes, 6, "2024-12-31"))
    want = {  # p6: December 31, 2024 | Requirement as per Trust Deed
        "Security Cover Ratio": ("2.89", "1.25", ">"),
        "Debt Equity Ratio": ("0.57", "1.91", "<"),
        "Fixed Asset Coverage Ratio": ("2.60", "1.15", ">"),
        "Debt Service Coverage Ratio": ("2.24", "1.20", ">="),
        "Total Debt to EBITDA": ("2.00", "3.50", "<="),
    }
    for label, (act, req, op) in want.items():
        a, r = _fig(rows[label], "actual"), _fig(rows[label], "threshold")
        assert (a.raw, a.period, r.raw, r.level, r.operator) == (act, "2024-12-31", req, "requirement", op)
        assert r.column_x and a.column_x and a.column_x[1] < r.column_x[0]  # the date column is left of the deed's


def test_tier2_span_cell_is_ambiguous():
    text, boxes = tables.page_boxes(str(SW), 20)
    row = next(r for r in tables.read_page(text, boxes, 20, SW_REF) if "regulatory period" in r.label)
    assert row.held.startswith("CELL_SPANS_COLUMNS") and row.ambiguous  # "<<<< 22.7% >>>>" spans 2021-2025


# -- the two tiers together, the filter and the time -----------------------------------------------------------------


def test_read_tiers_uses_parser_tables_first(sw_pages, sw_text):
    digital = [p.number for p in sw_pages if p.kind == "DIGITAL"]
    rows, info = tables.read_tiers(str(SW), digital, SW_REF, sw_text, udr_tables=list(_udr_tables().values()))
    assert info["tier1_tables"] == ["TABLE-00007", "TABLE-00008"]  # TABLE-00012 (score 0.0) is not trusted
    assert 16 not in info["tier2_pages"] and 17 not in info["tier2_pages"] and 20 in info["tier2_pages"]
    assert {r.tier for r in rows if r.page in (16, 17)} == {"structured_grid"}
    alone, info2 = tables.read_tiers(str(SW), digital, SW_REF, sw_text)
    assert not info2["tier1_tables"]

    def key(rs):
        return sorted((r.page, r.label, f.role, f.raw, f.level, f.line_no, f.start) for r in rs for f in r.figures)

    assert key(rows) == key(alone)  # same figures either way


@pytest.mark.parametrize("pdf", [SW, MAITHON, VITAL], ids=lambda p: p.stem[:12])
def test_page_filter_never_drops_a_table_page(pdf):
    for p in fast_pass.read(str(pdf)):
        if p.kind != "DIGITAL":
            continue
        text, boxes = tables.page_boxes(str(pdf), p.number)
        if tables.read_page(text, boxes, p.number, "2025-06-30"):
            assert tables.may_hold_table(text), p.number


def test_tier2_time_per_page(sw_pages, sw_text):
    """Tier 2 measured per page (boxes + read_page) on the Southern Water pages the filter keeps."""
    digital = [p.number for p in sw_pages if p.kind == "DIGITAL"]
    runs = [tables.read_tiers(str(SW), digital, SW_REF, sw_text)[1] for _ in range(3)]
    per_page = [r["tier2_seconds"] / len(r["tier2_pages"]) for r in runs]
    print(f"tier2 pages={runs[0]['tier2_pages']} ruled_out={runs[0]['tier2_ruled_out']}",
          f"total_s={[r['tier2_seconds'] for r in runs]} max_page_s={[r['tier2_max_page_s'] for r in runs]}")
    assert statistics.median(per_page) < tables.TIER2_BUDGET_S


# -- certificate.extract: provenance, needsCheck, the flag ------------------------------------------------------------


class _NoModel:
    """The certificate call answered with no figures: only the table reader's figures are written."""

    def __init__(self, test_date):
        self.test_date = test_date

    def call(self, system, user, max_tokens=0):
        return {"entity": None, "test_date": self.test_date, "ratios": [], "statements": []}, {"model": "none"}


def _extract(pages, monkeypatch, flag: str, udr=None):
    monkeypatch.setenv("DPS_CERT_GEOTABLE", flag)
    t0 = time.perf_counter()
    items, summary = certificate.extract(_NoModel(SW_REF), pages, None, path=str(SW), udr_tables=udr)
    return items, summary, time.perf_counter() - t0


def test_extract_cell_provenance_and_ambiguous_needs_check(sw_pages, monkeypatch):
    items, summary, _ = _extract(sw_pages, monkeypatch, "1", list(_udr_tables().values()))
    assert summary["table_reader"]["tiers"]["tier1_tables"] == ["TABLE-00007", "TABLE-00008"]
    obs = [i for i in items if i["kind"] == "OBSERVATION"]
    levels = [i for i in items if i["kind"] == "PRINTED_LEVEL"]
    assert obs and levels
    for i in obs + levels:  # every table fact: (table_id, row_idx, col_idx, column_header, column_x_range)
        cell = json.loads(i["summary"])["table_cell"]
        assert set(cell) >= {"table_id", "row_idx", "col_idx", "column_header", "column_x_range"}
        assert any(r.startswith("TABLE_CELL:") for r in i["reasons"])
    rar = next(i for i in obs if i["page"] == 20 and i["value"] == "0.695" and "Senior RAR" in str(i["reasons"]))
    cell = json.loads(rar["summary"])["table_cell"]
    assert cell["column_header"] == "31 Mar 2024" and cell["column_x_range"] and cell["tier"] == "page_boxes"
    lock = next(i for i in levels if i["value"] == "0.850")
    assert json.loads(lock["summary"])["table_cell"]["column_header"] == "Lock-up"
    p16 = next(i for i in obs if i["page"] == 16 and i["value"] == "8.8")
    assert json.loads(p16["summary"])["table_cell"]["table_id"] == "TABLE-00007"
    span = next(i for i in obs if i["value"] == "22.7")  # "<<<< 22.7% >>>>": under no single column
    assert "TABLE_COLUMN_AMBIGUOUS" in span["reasons"] and span["state"] == "NEEDS_CONFIRMATION"
    assert not any("TABLE_COLUMN_AMBIGUOUS" in i["reasons"] for i in obs if i["value"] != "22.7")


def test_flag_off_is_todays_path(sw_pages, monkeypatch):
    off, s_off, _ = _extract(sw_pages, monkeypatch, "0")
    on, s_on, _ = _extract(sw_pages, monkeypatch, "1")
    assert "tiers" not in s_off["table_reader"] and "tiers" in s_on["table_reader"]
    assert not any(r.startswith(("TABLE_CELL:", "TABLE_COLUMN_AMBIGUOUS")) for i in off for r in i["reasons"])
    assert not any("table_cell" in json.loads(i["summary"]) for i in off if i["summary"].startswith("{"))

    def strip(items):  # the flag only adds the cell provenance and the ambiguity reason
        out = []
        for i in items:
            s = json.loads(i["summary"]) if i["summary"].startswith("{") else i["summary"]
            if isinstance(s, dict):
                s.pop("table_cell", None)
            reasons = [r for r in i["reasons"] if not r.startswith(("TABLE_CELL:", "TABLE_COLUMN_AMBIGUOUS"))]
            out.append({**i, "summary": s, "reasons": reasons})
        return out

    assert strip(on) == strip(off)
