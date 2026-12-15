"""Unit tests covering reconcile.py boundary logic (_overlaps, _fits, _currency_reasons, value_reasons, critical)."""

from __future__ import annotations

from dps.rules import reconcile
from dps.values import numbers


def test_overlaps_boundaries():
    assert reconcile._overlaps(None, [0, 0, 10, 10]) is False
    assert reconcile._overlaps([0, 0, 5, 5], [5, 5, 10, 10]) is True
    assert reconcile._overlaps([0, 0, 4, 4], [5, 0, 10, 4]) is False
    assert reconcile._overlaps([0, 0, 10, 4], [0, 5, 10, 10]) is False


def test_fits_unit_and_currency_matching():
    t_pct = numbers.NumTag("n1", "PERCENT", "25%", None, None, "s1", 0, 3)
    t_rat = numbers.NumTag("n2", "RATIO", "3.50:1.00", None, None, "s1", 0, 9)
    t_amt = numbers.NumTag("n3", "AMOUNT", "$5,000,000", None, None, "s1", 0, 10)
    t_usd = numbers.NumTag("n4", "AMOUNT", "USD 5,000,000", None, None, "s1", 0, 15)

    assert reconcile._fits({"unit": "PERCENT"}, t_pct) is True
    assert reconcile._fits({"unit": "PERCENT"}, t_rat) is False
    assert reconcile._fits({"unit": "RATIO"}, t_rat) is True
    assert reconcile._fits({"unit": "USD", "currency": "USD", "quote": "exceed $5,000,000"}, t_amt) is True
    assert reconcile._fits({"unit": "JPY", "currency": "JPY", "quote": "exceed $5,000,000"}, t_amt) is False
    assert reconcile._fits({"unit": "USD", "currency": "EUR", "quote": "exceed USD 5,000,000"}, t_usd) is False
    assert reconcile._fits({"unit": "USD", "currency": "USD", "quote": "exceed USD 5,000,000"}, t_usd) is True
    assert reconcile._fits({"unit": ""}, t_rat) is True
    from types import SimpleNamespace

    assert reconcile._fits({"unit": "SHARES"}, t_rat) is True
    assert reconcile._fits({"unit": "SHARES"}, SimpleNamespace(kind="OTHER", raw="x")) is False
    assert reconcile._fits({"unit": ""}, SimpleNamespace(kind="OTHER", raw="x")) is True


def test_currency_reasons():
    ambig = reconcile._currency_reasons({"currency": "USD", "quote": "Up to $5,000,000"}, "AMOUNT", "$5,000,000", None)
    assert any(r.startswith("VALUE_CURRENCY_AMBIGUOUS:") for r in ambig)
    ambig_empty = reconcile._currency_reasons(
        {"currency": "", "quote": "Up to $5,000,000"}, "AMOUNT", "$5,000,000", None
    )
    assert ambig_empty[0].endswith("|fact:-")
    missing = reconcile._currency_reasons(
        {"currency": "", "quote": "Up to USD 5,000,000"}, "AMOUNT", "USD 5,000,000", None
    )
    assert missing == ["VALUE_CURRENCY_MISSING:USD"]
    mismatch = reconcile._currency_reasons(
        {"currency": "EUR", "quote": "Up to USD 5,000,000"}, "AMOUNT", "USD 5,000,000", None
    )
    assert mismatch == ["VALUE_CURRENCY_MISMATCH:EUR!=USD"]
    ok = reconcile._currency_reasons(
        {"currency": "USD", "quote": "Up to USD 5,000,000"}, "AMOUNT", "USD 5,000,000", None
    )
    assert ok == []


def test_value_reasons_and_critical_flags():
    assert reconcile.value_reasons({"num_value": None, "quote": "Borrower shall maintain insurance"}, set()) == []
    assert reconcile.value_reasons({"num_value": 3.5, "quote": "derived:formula"}, set()) == []
    assert (
        reconcile.value_reasons(
            {"fact_kind": "obligation", "num_value": 3.5, "operator": "<=", "quote": "Leverage Ratio <= 3.50:1.00"},
            {"3.50"},
        )
        == []
    )
    assert "OPERATOR_MISSING" in reconcile.value_reasons(
        {"fact_kind": "obligation", "num_value": 3.5, "operator": None, "quote": "Leverage Ratio 3.50:1.00"}, {"3.50"}
    )
    bad = reconcile.value_reasons(
        {
            "fact_kind": "obligation",
            "num_value": 4.25,
            "operator": "<=",
            "quote": "Leverage Ratio shall not exceed 3.50:1.00",
            "reasons_json": '["VALUE_TAG:RATIO:3.50:1.00"]',
        },
        {"3.50", "1.00"},
    )
    assert any(r.startswith("VALUE_NOT_CITED:") for r in bad)

    assert reconcile.critical({"fact_kind": "printed_level", "num_value": 3.5}) is False
    assert reconcile.critical({"fact_kind": "change", "num_value": None}) is True
    assert reconcile.critical({"fact_kind": "observation", "num_value": None}) is True
    assert reconcile.critical({"fact_kind": "obligation", "num_value": 3.5}) is True
    assert (
        reconcile.critical(
            {"fact_kind": "obligation", "num_value": None, "reasons_json": '["COMPARISON_FIGURE_NOT_BOUND"]'}
        )
        is True
    )
    assert reconcile.critical({"fact_kind": "obligation", "num_value": None, "reasons_json": "[]"}) is False


def test_frozen_parser_code_sha256_matches_manifest():
    h = reconcile.code_sha256_of(reconcile.DEV_FALLBACK_PARSER_HOME)
    assert h == reconcile.EXPECTED_PARSER["code_sha256"]


def test_single_flight_and_exhibit_key_include_active_parser(monkeypatch):
    from dps.service import api

    job = api.JobIn(
        workflow="ONBOARDING",
        document_version_id="dv-1",
        sha256="a" * 64,
        idempotency_key="k1",
        cp_id="CP-1",
    )
    job_row = {
        "document_version_ids": '[{"document_version_id": "dv-1", "sha256": "' + ("a" * 64) + '"}]',
        "cp_id": "CP-1",
    }
    monkeypatch.setenv("DPS_PARSER_ENGINE", "frozen_ctsdps")
    k_frozen = api.single_flight_key(job)
    ex_frozen = api.full_exhibit_key(job_row)

    monkeypatch.setenv("DPS_PARSER_ENGINE", "v3_hybrid")
    monkeypatch.setenv("DPS_ENFORCE_FROZEN_PARSER", "false")
    k_hybrid = api.single_flight_key(job)
    ex_hybrid = api.full_exhibit_key(job_row)

    assert k_frozen != k_hybrid
    assert ex_frozen != ex_hybrid
