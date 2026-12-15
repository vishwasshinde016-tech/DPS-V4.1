"""V3 7.3 deterministic zero-LLM fast path. Real documents decide the negative cases (a statement workbook, analyst
sheets, an agreement DOCX). No real canonical table or covenant-free DOCX exists in docs/samples, so the positive
cases are built here from real content: the Victoria Police 2020-21 balance-sheet figures and the text of its
workbook's introduction. Offline: no parser run, no model call."""

from __future__ import annotations

import csv
import json
import zipfile
from decimal import Decimal
from pathlib import Path
from xml.sax.saxutils import escape

import openpyxl
import pytest

from dps.extraction import deterministic as fd

ROOT = Path(__file__).resolve().parents[2]
VICPOL = ROOT / "docs" / "samples" / "monitoring-statements" / "Attachment_1_Financial_Statements_2020-21.xlsx"
NATWEST = ROOT / "docs" / "samples" / "onboarding" / "natwest_property_investment.docx"
ANALYST = ROOT / "evaluation" / "goldkit" / "sheets" / "AGR-007_analyst-A.xlsx"
QUESTIONS = ROOT / "docs" / "decisions" / "architect-questions" / "DPS-questions-for-CTS-developer-and-architect.xlsx"
_NEED_VICPOL = pytest.mark.skipif(not VICPOL.is_file(), reason="docs/samples/ not present")
_NEED_NATWEST = pytest.mark.skipif(not NATWEST.is_file(), reason="docs/samples/ not present")
_NEED_BOTH = pytest.mark.skipif(not (VICPOL.is_file() and NATWEST.is_file()), reason="docs/samples/ not present")


@pytest.fixture(autouse=True)
def _flag_default(monkeypatch):
    monkeypatch.delenv("DPS_DET_FASTPATH", raising=False)


def _vicpol_balance_sheet() -> dict[str, float]:
    wb = openpyxl.load_workbook(VICPOL, read_only=True, data_only=True)
    try:
        rows = [[c for c in r if c is not None] for r in wb["Balance Sheet"].iter_rows(values_only=True)]
    finally:
        wb.close()
    # label, note reference, 2021, 2020: the 2021 figure is the first amount after the label
    first = {r[0]: next((v for v in r[1:] if isinstance(v, float) and v > 1000), None) for r in rows if r}
    return {k: first[k] for k in ("Cash and deposits", "Borrowings", "Net worth")}


HEADER = ["Metric", "Value", "Period End", "Currency", "Scale"]


def _rows() -> list[list[str]]:
    bs = _vicpol_balance_sheet()
    return [
        list(HEADER),
        ["CASH", f"{bs['Cash and deposits']:.2f}", "2021-06-30", "AUD", "UNITS"],
        ["TOTAL_BORROWINGS", f"{bs['Borrowings']:.2f}", "2021-06-30", "AUD", "UNITS"],
        ["NET_WORTH", f"{bs['Net worth']:.2f}", "2021-06-30", "AUD", "UNITS"],
    ]


def _csv(tmp_path: Path, rows: list[list], name: str = "monitoring.csv") -> Path:
    p = tmp_path / name
    with open(p, "w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows(rows)
    return p


# ---------- canonical tables ----------


@_NEED_VICPOL
def test_real_statement_workbook_is_not_a_canonical_table():
    """Victoria Police statements: a statement layout, not one metric per row. Today's path reads it."""
    assert fd.tabular_items(VICPOL) is None


@pytest.mark.parametrize("path", [ANALYST, QUESTIONS])
def test_real_workbooks_with_other_headers_are_left_alone(path):
    assert fd.tabular_items(path) is None  # the analyst sheet has metric/threshold columns among many others


@_NEED_VICPOL
def test_canonical_csv_gives_financials_items(tmp_path):
    items = fd.tabular_items(_csv(tmp_path, _rows()), "2021-06-30")
    assert [i["metric"] for i in items] == ["CASH", "TOTAL_BORROWINGS", "NET_WORTH"]
    cash = items[0]
    assert cash["value"] == "53852257.36" and cash["as_of_date"] == "2021-06-30" and cash["currency"] == "AUD"
    assert cash["kind"] == "OBSERVATION" and cash["scale"] == "UNITS" and cash["page"] == 1
    assert cash["state"] == "GROUNDED" and cash["quote"] == "CASH 53852257.36 2021-06-30 AUD UNITS"
    assert cash["tier_resolved_by"] == "DET_FAST" and cash["r_status"] == "DET_CALC"
    assert "TIER:DET_FAST" in cash["reasons"] and "VALUE_RAW:53852257.36" in cash["reasons"]
    assert json.loads(cash["summary"]) == {"entity": None, "basis": None}
    # the same keys financials.extract writes, so worker._fact_rows stores them the same way
    assert {"kind", "metric", "value", "as_of_date", "currency", "scale", "page", "quote", "state", "reasons",
            "summary"} <= set(cash)  # fmt: skip


def test_scale_and_missing_scale(tmp_path):
    rows = [["metric", "actual", "as_of_date", "scale"], ["EBITDA", "1,250.5", "2024-03-31", "THOUSANDS"],
            ["CURRENT_RATIO", "1.42", "2024-03-31", ""], ["REVENUE", "(12)", "2024-03-31", ""]]  # fmt: skip
    ebitda, ratio, revenue = fd.tabular_items(_csv(tmp_path, rows))
    assert Decimal(ebitda["value"]) == Decimal("1250500") and ebitda["scale"] == "THOUSANDS"
    assert ratio["state"] == "GROUNDED" and ratio["value"] == "1.42"  # a ratio has no unit
    assert revenue["value"] == "-12" and revenue["state"] == "NEEDS_CONFIRMATION"  # an amount with no unit stated
    assert any(r.startswith("SCALE_UNRESOLVED") for r in revenue["reasons"])


@_NEED_VICPOL
def test_period_other_than_expected_is_noted(tmp_path):
    items = fd.tabular_items(_csv(tmp_path, _rows()), "2021-12-31")
    assert all("PERIOD_DIFFERS_FROM_EXPECTED:2021-12-31" in i["reasons"] for i in items)


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r[0].append("Comment"),  # a column DPS does not know
        lambda r: r[0].__setitem__(1, "Amount"),  # no value column
        lambda r: r[0].__setitem__(4, "Currency"),  # a role twice
        lambda r: r[1].__setitem__(0, "Cash and deposits"),  # a label, not a metric code: never guessed
        lambda r: r[1].__setitem__(1, "12%"),
        lambda r: r[1].__setitem__(1, "1.234,56"),
        lambda r: r[1].__setitem__(2, "30/06/2021"),
        lambda r: r[1].__setitem__(2, "2021-02-30"),
        lambda r: r[1].__setitem__(3, "A$"),
        lambda r: r[1].__setitem__(4, "'000"),
        lambda r: r[1].append("stray"),  # data under no header
        lambda r: r.append(["CASH", "1.00", "2021-06-30", "AUD", "UNITS"]),  # two values for one metric and period
        lambda r: r.append(["CURRENT_RATIO", "1.5", "2021-06-30", "", "THOUSANDS"]),  # a scaled ratio
        lambda r: r.__delitem__(slice(1, None)),  # a header and no rows
    ],
)
@_NEED_VICPOL
def test_anything_not_plain_goes_to_todays_path(tmp_path, change):
    rows = _rows()
    change(rows)
    assert fd.tabular_items(_csv(tmp_path, rows)) is None


@_NEED_VICPOL
def test_canonical_xlsx(tmp_path):
    p = tmp_path / "monitoring.xlsx"
    wb = openpyxl.Workbook()
    for r in _rows():
        wb.active.append([float(c) if c[:1].isdigit() and "-" not in c else c for c in r])
    wb.save(p)
    items = fd.tabular_items(p)
    assert [i["metric"] for i in items] == ["CASH", "TOTAL_BORROWINGS", "NET_WORTH"] and items[0]["page"] == 1
    assert items[0]["value"] == "53852257.36"


@_NEED_VICPOL
def test_xlsx_display_scale_or_uncached_formula_is_refused(tmp_path):
    """ "#,##0," shows thousands of a value stored in units (financials' XLSX_DISPLAY_SCALE case); a formula written
    without a cached value has no value to read. Both go to today's path."""
    for setup in (lambda ws: setattr(ws["B2"], "number_format", "#,##0,"), lambda ws: ws.__setitem__("B3", "=B2*2")):
        p = tmp_path / "w.xlsx"
        wb = openpyxl.Workbook()
        for r in _rows():
            wb.active.append(r)
        setup(wb.active)
        wb.save(p)
        assert fd.tabular_items(p) is None


@_NEED_VICPOL
def test_xlsx_with_a_second_non_canonical_sheet_is_refused(tmp_path):
    p = tmp_path / "w.xlsx"
    wb = openpyxl.Workbook()
    for r in _rows():
        wb.active.append(r)
    wb.create_sheet("Notes").append(["Prepared by", "finance"])
    wb.save(p)
    assert fd.tabular_items(p) is None


# ---------- DOCX lexical scan ----------


def _docx(path: Path, paragraphs: list[str], media: bool = False) -> Path:
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(f'<w:p><w:r><w:t xml:space="preserve">{escape(t)}</w:t></w:r></w:p>' for t in paragraphs)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/'
                   'package/2006/content-types"/>')  # fmt: skip
        z.writestr("word/document.xml", f'<?xml version="1.0"?><w:document xmlns:w="{ns}"><w:body>{body}'
                   "</w:body></w:document>")  # fmt: skip
        if media:
            z.writestr("word/media/image1.png", b"\x89PNG")
    return path


def _vicpol_intro() -> list[str]:
    wb = openpyxl.load_workbook(VICPOL, read_only=True, data_only=True)
    try:
        text = next(c for r in wb["Introduction"].iter_rows(values_only=True) for c in r if c)
    finally:
        wb.close()
    return [t for t in text.split("\n") if t.strip()]


@_NEED_NATWEST
def test_real_agreement_docx_has_candidates():
    paras = fd.docx_paragraphs(NATWEST)
    assert len(paras) > 300 and sum(map(fd.candidate_hit, paras)) > 50
    assert fd.docx_no_covenants(NATWEST) is False


@_NEED_VICPOL
def test_docx_without_covenant_wording_settles(tmp_path):
    intro = _vicpol_intro()
    assert intro and not any(fd.candidate_hit(t) for t in intro)
    assert fd.docx_no_covenants(_docx(tmp_path / "intro.docx", intro)) is True


@_NEED_BOTH
def test_one_real_duty_sentence_sends_the_docx_to_the_normal_path(tmp_path):
    duty = next(t for t in fd.docx_paragraphs(NATWEST) if fd.candidate_hit(t))
    assert fd.docx_no_covenants(_docx(tmp_path / "d.docx", [*_vicpol_intro(), duty])) is False


@pytest.mark.parametrize(
    "text",
    [
        "The Borrower shall maintain insurance.",  # duty word
        "Net worth was 12.",  # a covenant metric alone
        "not less than 1.2",  # an operator alone
        "Each of the following is an Event of Default:",
    ],
)
def test_candidate_hit_is_wide(text):
    assert fd.candidate_hit(text)


@_NEED_BOTH
def test_docx_that_cannot_be_read_fully_takes_the_normal_path(tmp_path):
    intro = _vicpol_intro()
    assert fd.docx_paragraphs(_docx(tmp_path / "pic.docx", ["Page 1"], media=True)) is None
    p = _docx(tmp_path / "emb.docx", intro)
    with zipfile.ZipFile(p, "a") as z:
        z.writestr("word/embeddings/sheet1.xlsx", b"PK")
    assert fd.docx_no_covenants(p) is False
    broken = tmp_path / "broken.docx"
    broken.write_bytes(NATWEST.read_bytes()[:500])
    assert fd.docx_no_covenants(broken) is False


# ---------- settle() and the worker hooks ----------


@_NEED_VICPOL
def test_settle_financials_writes_items_and_spends_no_tokens(tmp_path):
    items, summary = fd.settle("financials", str(_csv(tmp_path, _rows())), tmp_path / "out")
    assert len(items) == 3 and summary["complete"] is True and summary["fastpath"] == "DET_TABLE"
    assert summary["provenance"] == {"tier_resolved_by": "DET_FAST", "r_status": "DET_CALC", "llm_tokens": 0}
    assert json.loads((tmp_path / "out" / "items.json").read_text(encoding="utf-8"))["items"] == items


@_NEED_BOTH
def test_settle_leaves_other_documents_to_todays_path(tmp_path):
    assert fd.settle("financials", str(VICPOL), tmp_path) is None
    assert fd.settle("onboarding", str(NATWEST), tmp_path) is None
    assert fd.settle("certificate", str(_csv(tmp_path, _rows())), tmp_path) is None  # not a financials job
    assert not (tmp_path / "items.json").exists()


@_NEED_VICPOL
def test_flag_off_restores_todays_path(tmp_path, monkeypatch):
    monkeypatch.setenv("DPS_DET_FASTPATH", "false")
    assert fd.settle("financials", str(_csv(tmp_path, _rows())), tmp_path) is None
    assert fd.settle("onboarding", str(_docx(tmp_path / "i.docx", _vicpol_intro())), tmp_path) is None


@_NEED_VICPOL
def test_worker_runners_take_the_fast_path_before_any_model_call(tmp_path, monkeypatch):
    from dps.extraction import extractor
    from dps.pipeline import run_document
    from dps.service import worker

    def no_model(*a, **k):
        raise AssertionError("the model path was entered")

    # load_env first: if the fast path were skipped, the test stops before any configuration is read
    monkeypatch.setattr(extractor, "load_env", no_model)
    monkeypatch.setattr(extractor, "AzureClient", no_model)
    monkeypatch.setattr(run_document, "main", no_model)
    items, summary = worker._run_financials(None, {"as_of_date": None}, {"path": str(_csv(tmp_path, _rows()))},
                                            tmp_path / "fin")  # fmt: skip
    assert len(items) == 3 and summary["fastpath"] == "DET_TABLE"
    rows = worker._fact_rows({"id": "j", "cp_id": "CP"}, items, "dv")
    assert [r["metric_code"] for r in rows] == ["CASH", "TOTAL_BORROWINGS", "NET_WORTH"]
    assert rows[0]["fact_kind"] == "observation" and rows[0]["num_value"] == Decimal("53852257.36")
    assert "TIER:DET_FAST" in json.loads(rows[0]["reasons_json"])
    docx = _docx(tmp_path / "intro.docx", _vicpol_intro())
    items, summary = worker._run_onboarding(None, {"workflow": "onboarding"}, {"path": str(docx)}, tmp_path / "onb")
    assert items == [] and summary["fastpath"] == "DET_NO_COVENANTS" and summary["complete"] is True
