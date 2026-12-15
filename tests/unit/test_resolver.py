"""Resolver (V3 spec 11.2): depth-3 cycle-safe definition expansion and the safe formula AST. Nothing is evaluated."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from dps.cts import payload
from dps.extraction import fast_pass
from dps.parsing import structure
from dps.parsing.structure import Sentence
from dps.rules import resolver

SAMPLES = Path(__file__).resolve().parents[2] / "docs" / "samples"
NV5 = SAMPLES / "onboarding" / "nv5_credit_agreement_2019-12-20_ex10-1.pdf"


@pytest.mark.parametrize(
    "text",
    ["__import__('os')", "__import__('os').system('x')", "a.b", "f(x)", "lambda x: x", "x[0]", "a < b",
     "'abc'", "[a, b]", "a ** b", "a // b", "a, b", "", "{a}", "a; b", "a = 1"],
)  # fmt: skip
def test_allowlist_rejects_everything_but_arithmetic(text):
    with pytest.raises(resolver.UnsafeFormula):
        resolver.parse_formula(text)


def test_words_are_only_ever_names():
    # a run of words is one defined term, never Python syntax: "not", "if" and "True" cannot become code
    for text in ("a if b else c", "not a", "True / 2"):
        tree = resolver.parse_formula(text)
        assert {type(n) for n in ast.walk(tree)} <= set(resolver._ALLOWED)


def test_printed_formula_becomes_names_and_operators():
    tree = resolver.parse_formula("(Consolidated EBITDA - Capital Expenditures) / Consolidated Fixed Charges")
    names = sorted(n.id for n in ast.walk(tree) if isinstance(n, ast.Name))
    assert names == ["CAPITAL_EXPENDITURES", "CONSOLIDATED_EBITDA", "CONSOLIDATED_FIXED_CHARGES"]
    assert isinstance(tree.body, ast.BinOp) and isinstance(tree.body.op, ast.Div)
    assert ast.dump(resolver.parse_formula("-1.5 * TOTAL_DEBT")).startswith("Expression(body=BinOp(left=UnaryOp")


def _defs(*texts: str) -> list[Sentence]:
    return [Sentence(sid=f"P001-S{k:03d}", page=1, text=t, clause_id="1.01") for k, t in enumerate(texts, 1)]


def test_expansion_stops_at_depth_three_and_survives_cycles():
    idx = resolver.index_definitions(_defs(
        '"Leverage Ratio" means Total Debt divided by EBITDA.',
        '"Total Debt" means all Indebtedness.',
        '"Indebtedness" means borrowed money and any Guarantee.',
        '"Guarantee" means a guarantee of Indebtedness.',  # Indebtedness <-> Guarantee: a cycle
        '"EBITDA" means net income plus Leverage Ratio adjustments.',  # back to the start: a cycle
    ))  # fmt: skip
    got = [(d, s.term) for d, s in resolver.expand("leverage ratio", idx)]
    assert got == [(1, "Leverage Ratio"), (2, "Total Debt"), (2, "EBITDA"), (3, "Indebtedness")]
    assert [s.term for _, s in resolver.expand("Leverage Ratio", idx, max_depth=5)][-1] == "Guarantee"
    assert resolver.expand("Unknown Term", idx) == []


@pytest.mark.skipif(not NV5.is_file(), reason="docs/samples/ not present")
def test_real_definitions_of_nv5():
    sentences = structure.split_sentences(fast_pass.read(str(NV5), last=35))
    structure.build_map(sentences)
    idx = resolver.index_definitions(sentences)
    assert len(idx) > 150  # the definitions article of the NV5 credit agreement (1.01), pp 9-35
    got = {s.term: d for d, s in resolver.expand("Consolidated Leverage Ratio", idx)}
    assert got["Consolidated Leverage Ratio"] == 1
    assert got["Consolidated Funded Indebtedness"] == 2 and got["Consolidated EBITDA"] == 2
    assert max(got.values()) == 3
    span = idx["consolidated leverage ratio"]
    assert span.text.startswith("“Consolidated Leverage Ratio” means") and span.page == 17


def test_payload_evidence_carries_definitions_and_formula(monkeypatch):
    idx = resolver.index_definitions(_defs('"Total Borrowings" means all borrowed money.',
                                           '"Total Equity" means paid-up capital and reserves.'))  # fmt: skip
    fact = {"id": "f1", "fact_kind": "obligation", "category": "financial", "metric_code": "DEBT_TO_EQUITY",
            "operator": "<=", "num_value": 2.0, "reasons_json": "[]", "clause": "21.1",
            "quote": "The ratio of Total Borrowings to Total Equity shall not exceed 2:1", "str_value": None,
            "item_key": "k1", "effective_from": None, "effective_to": None, "currency": None, "frequency": None,
            "state": "grounded", "page_no": 3, "bbox": None, "as_of_date": None}  # fmt: skip
    job, dps_job = {"job_id": "j", "cp_id": "CP", "doc_id": "d"}, {"id": "x", "state": "approvable", "stage": "r"}
    (_, detail), = payload.covenant_rows([fact], dps_job, job, definitions=idx)  # fmt: skip
    res = detail["resolver"]
    assert [d["term"] for d in res["definitions"]] == ["Total Borrowings", "Total Equity"]
    assert "Name(id='TOTAL_BORROWINGS'" in res["formula_ast"]  # financials.DERIVED's registered formula
    json.dumps(detail)  # stored as detail_json
    monkeypatch.setenv("DPS_RESOLVER", "false")
    (_, detail), = payload.covenant_rows([fact], dps_job, job, definitions=idx)  # fmt: skip
    assert "resolver" not in detail


def test_index_round_trips_through_the_run_folder(tmp_path):
    """run_agreement saves the index beside its items; the bridge loads it for the evidence rows (spec 11.2)."""
    from dps.rules import resolver as rs

    idx = {"leverage ratio": rs.DefinitionSpan("P001-S001", '"Leverage Ratio" means Debt / EBITDA.', 1,
                                               term="Leverage Ratio")}  # fmt: skip
    rs.dump_index(idx, tmp_path / "definitions.json")
    assert rs.load_index(tmp_path / "definitions.json") == idx
    assert rs.load_index(tmp_path / "missing.json") is None
