"""Regression tests for ambiguous currencies, locale numbers, bps, ambiguous dates, and cert breach guard."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from dps.export import wire
from dps.extraction import certificate, financials
from dps.parsing import structure
from dps.rules import gates, reconcile
from dps.values import numbers, periods


@dataclass
class _Page:
    number: int
    text: str
    kind: str = "DIGITAL"
    quality: str = "TEXT_OK"
    notes: tuple[str, ...] = ()


class _StubClient:
    def __init__(self, res: dict):
        self.res = res

    def call(self, _system, _user, max_tokens=4000):  # noqa: ARG002
        return self.res, {"model": "stub", "seconds": 0.01, "usage": {}}


def test_ambiguous_dollar_held_when_undefined_and_settled_when_defined() -> None:
    s = structure.Sentence("P010-S001", 10, "Debt shall not exceed $5,000,000 at any time.", clause_id="7.01")
    s.nums = numbers.tag_sentence(s.sid, s.text, [0])
    tags = {t.tag: t for t in s.nums}
    by_sid = {s.sid: s}
    raw_item = {
        "kind": "NEGATIVE",
        "sentence_ids": [s.sid],
        "metric": "TOTAL_DEBT",
        "operator": "<=",
        "threshold_ref": s.nums[0].tag,
        "summary": "Debt <= $5,000,000",
    }

    # Ambiguous "$5,000,000" clears unit too so USD is never left on ambiguous currency
    items_ambig = gates.apply([dict(raw_item)], by_sid, tags)
    gates.apply_currency(items_ambig, tags, cp_currency="AUD", defs={})
    assert items_ambig[0]["unit"] is None
    assert items_ambig[0]["currency"] is None
    assert "CURRENCY_AMBIGUOUS:$" in items_ambig[0]["reasons"]
    assert items_ambig[0]["state"] == "NEEDS_CONFIRMATION"

    # Explicit agreement definition '"Dollars" and "$" mean lawful money of the United States' -> settled cleanly
    defs = numbers.currency_definitions('"Dollars" and "$" mean lawful money of the United States.')
    assert defs == {"DOLLARS": "USD", "$": "USD"}
    items_def = gates.apply([dict(raw_item)], by_sid, tags)
    info = gates.apply_currency(items_def, tags, cp_currency="USD", defs=defs)
    assert items_def[0]["currency"] == "USD"
    assert items_def[0]["state"] == "GROUNDED"
    assert info["document_main_currency"] == "USD"


def test_wire_base_currency_ignores_ambiguous_word_amount() -> None:
    tags = numbers.tag_sentence("P001-S001", "Facility limit is Dollars Five Million.", [0])
    assert wire.base_currency({t.tag: t for t in tags}) is None


def test_european_numbers_and_basis_points_normalize_cleanly() -> None:
    text = (
        "Margin 125 bps (or 25 b.p. / 50 basis points), fee 2,25%, limit EUR 1.234.567,89 "
        "and Swiss/EU 1.234,56 but not $25,000,0001 or $25,00."
    )
    tags = numbers.tag_sentence("P020-S001", text, [0])
    by_raw = {t.raw: (t.kind, t.value, t.unit) for t in tags}

    assert by_raw["125 bps"] == ("BPS", Decimal("125"), "BPS")
    assert by_raw["25 b.p."] == ("BPS", Decimal("25"), "BPS")
    assert by_raw["50 basis points"] == ("BPS", Decimal("50"), "BPS")
    assert by_raw["2,25%"] == ("PERCENT", Decimal("2.25"), "PERCENT")
    assert by_raw["EUR 1.234.567,89"] == ("AMOUNT", Decimal("1234567.89"), "EUR")
    assert by_raw["1.234,56"] == ("NUMBER", Decimal("1234.56"), None)
    assert by_raw["$25,000,0001"][1] is None
    assert by_raw["$25,00"][1] is None

    # BPS unit does not accidentally reconcile against PERCENT in reconcile._fits
    bps_tag = next(t for t in tags if t.raw == "125 bps")
    pct_tag = next(t for t in tags if t.raw == "2,25%")
    assert reconcile._fits({"unit": "BPS"}, bps_tag) is True
    assert reconcile._fits({"unit": "BPS"}, pct_tag) is False


def test_financials_teur_german_numbers_and_currency_provenance() -> None:
    pages = [
        _Page(
            1,
            "Konzernbilanz zum 30.06.2025\n"
            "TEUR\n"
            "Aktiva Anlagevermögen " + " ".join(str(100 + i) for i in range(25)) + "\n"
            "Current assets 1.234,56\n"
            "Eigenkapital 3.000,00\n"
            "Total current liabilities 600,00\n",
        ),
        _Page(
            2,
            "Konzern-Gewinn- und Verlustrechnung\n"
            "TEUR\n"
            "Umsatzerlöse Revenue 5.500,00\n"
            "Gross profit " + " ".join(str(200 + i) for i in range(25)) + "\n"
            "Operating profit 900,00\n"
            "Finance costs (250,00)\n"
            "Profit before tax 650,00\n",
        ),
        _Page(
            3,
            "Consolidated statement of financial position\n"
            "($ thousand)\n"
            "Total assets " + " ".join(str(100 + i) for i in range(25)) + "\n"
            "Current assets 400\n"
            "Total equity 500\n"
            "Current liabilities 200\n",
        ),
    ]
    # German TEUR extraction verifies EUR + 1,000x + European decimals + outflow sign magnitude
    cl_eur = _StubClient(
        {
            "entity": "Borussia Dortmund GmbH",
            "currency": "EUR",
            "unit_text": "TEUR",
            "items": [
                {"code": "CURRENT_ASSETS", "tags": ["p1n26"], "period_end": "2025-06-30", "basis": "CONSOLIDATED"},
                {"code": "TOTAL_EQUITY", "tags": ["p1n27"], "period_end": "2025-06-30", "basis": "CONSOLIDATED"},
                {
                    "code": "CURRENT_LIABILITIES",
                    "tags": ["p1n28"],
                    "period_end": "2025-06-30",
                    "basis": "CONSOLIDATED",
                },
                {"code": "FINANCE_COST", "tags": ["p2n28"], "period_end": "2025-06-30", "basis": "CONSOLIDATED"},
            ],
        }
    )
    out = financials.extract(cl_eur, pages[:2], "2025-06-30")
    by_m = {i["metric"]: i for i in out["items"]}
    assert by_m["CURRENT_ASSETS"]["value"] == "1234560.00"
    assert by_m["CURRENT_ASSETS"]["currency"] == "EUR"
    assert by_m["CURRENT_ASSETS"]["scale"] == "THOUSANDS"
    assert by_m["CURRENT_ASSETS"]["state"] == "GROUNDED"
    assert by_m["FINANCE_COST"]["value"] == "250000.00"
    assert by_m["FINANCE_COST"]["currency"] == "EUR"

    # Model hallucinating USD on an ambiguous "($ thousand)" header must NEVER pass as GROUNDED USD
    cl_ambig = _StubClient(
        {
            "entity": "Vic State Entity",
            "currency": "USD",
            "unit_text": "($ thousand)",
            "items": [{"code": "TOTAL_EQUITY", "tags": ["p3n27"], "period_end": "2025-06-30", "basis": "CONSOLIDATED"}],
        }
    )
    amb_out = financials.extract(cl_ambig, [pages[2]], "2025-06-30")
    eq = [i for i in amb_out["items"] if i["metric"] == "TOTAL_EQUITY"][0]
    assert eq["currency"] is None
    assert "CURRENCY_AMBIGUOUS:$" in eq["reasons"]
    assert eq["state"] == "NEEDS_CONFIRMATION"


def test_ambiguous_numeric_dates_are_unparsed_not_silently_swapped() -> None:
    assert periods.parse_label("04/05/2025") == (None, None, "UNPARSED")
    assert periods.parse_label("03-07-2026") == (None, None, "UNPARSED")
    assert periods.parse_label("31/03/2025") == (date(2025, 3, 31), date(2025, 3, 31), "DATE")
    assert periods.parse_label("01/01/2026") == (date(2026, 1, 1), date(2026, 1, 1), "DATE")
    assert periods.parse_label("01-04-2026 to 30-06-2026") == (date(2026, 4, 1), date(2026, 6, 30), "RANGE")

    items = [{"period_label": "04/05/2025", "clause": "7.1", "metric": "DSCR", "state": "GROUNDED", "reasons": []}]
    assert periods.apply(items) == 0
    assert items[0]["state"] == "NEEDS_CONFIRMATION"
    assert "PERIOD_AMBIGUOUS_FORMAT" in items[0]["reasons"]
    assert certificate.period_ends("As at 04/05/2025") == set()


def test_certificate_contradicted_compliance_statement_never_grounds() -> None:
    page1 = _Page(
        1,
        "Compliance Certificate as at December 31, 2024\n"
        "b) As at December 31, 2024, the Company is not in compliance with the financial covenants.\n"
        "c) Nothing has come to our attention that causes us to believe that the Company "
        "is not in compliance with clause 5.\n",
    )
    cl = _StubClient(
        {
            "entity": "Maithon Test Ltd",
            "test_date": "2024-12-31",
            "ratios": [],
            "statements": [
                {
                    "type": "COVENANTS_COMPLIED",
                    "quote": "b) As at December 31, 2024, the Company is not in compliance with "
                    "the financial covenants.",
                },
                {
                    "type": "COVENANTS_COMPLIED",
                    "quote": "c) Nothing has come to our attention that causes us to believe that "
                    "the Company is not in compliance with clause 5.",
                },
            ],
        }
    )
    items, summary = certificate.extract(cl, [page1], as_of_hint="2024-12-31")
    b_stmt = next(i for i in items if "is not in compliance with the financial covenants" in i["quote"])
    c_stmt = next(i for i in items if "Nothing has come to our attention" in i["quote"])

    assert b_stmt["kind"] == "OBSERVATION"
    assert b_stmt["state"] == "NEEDS_CONFIRMATION"
    assert "CERT_STATEMENT_WORDING_CONTRADICTED:COVENANTS_COMPLIED" in b_stmt["reasons"]
    assert "COVENANTS_NOT_COMPLIED" in summary["certificate"]["attention"]

    assert c_stmt["kind"] == "CERTIFICATION"
    assert c_stmt["state"] == "GROUNDED"
    assert certificate._decimals("1,90") == 2


def test_adq_apostrophe_header_and_eu_observation_reconcile() -> None:
    hdr = financials.unit_header("Notes AED' million AED' million")
    assert hdr == {"currency": "AED", "scale": "MILLIONS"}

    obs_reasons = reconcile.value_reasons(
        {
            "fact_kind": "observation",
            "metric_code": "CURRENT_LIABILITIES",
            "num_value": 600000,
            "scale": "THOUSANDS",
            "currency": "EUR",
            "quote": "Total current liabilities 600,00 500,00",
            "reasons_json": '["VALUE_RAW:600,00", "SCALE:THOUSANDS"]',
        },
        {"60000", "50000", "600", "500"},
    )
    assert obs_reasons == []


def test_bridge_results_preserves_monitoring_needs_check_flag() -> None:
    from dps.cts import bridge

    job = {"job_id": "j1", "cp_id": "CP-1", "doc_id": "d1"}
    entry = {
        "workflow": "financials",
        "items": [],
        "evidence": [],
        "values": [
            {"key": "k1", "kind": "figure", "metric": "CASH", "valueExact": 100.0, "needsCheck": True},
            {
                "key": "k2",
                "kind": "figure",
                "metric": "DSCR",
                "valueExact": 1.62,
                "needsCheck": False,
                "tier_resolved_by": "DET_FAST",
            },
        ],
        "dps_job": {"id": "dj1", "state": "review_ready", "stage": "reconcile_blocked", "error_detail": "[]"},
        "notes": [],
    }
    _ev, facts, _out = bridge._results(job, entry)
    by_k = {f["cts_item_json"]["key"]: f for f in facts}
    assert by_k["k1"]["needs_check"] is True and by_k["k1"]["r_status"] == "R4_REVIEW"
    assert by_k["k1"]["confidence"] == 0.5
    assert by_k["k2"]["needs_check"] is False and by_k["k2"]["tier_resolved_by"] == "DET_FAST"


def test_parser_pool_recycles_daemon_when_rss_exceeds_ceiling(monkeypatch) -> None:
    from types import SimpleNamespace

    from dps.parsing import parser_pool

    spawned, retired = [], []
    pool = object.__new__(parser_pool.ParserPool)
    pool.max_rss_mb = 1536
    pool._closed = False
    pool._idle = __import__("queue").Queue()
    pool._spawn_async = lambda: spawned.append(1)
    pool._retire = lambda d: retired.append(d.pid)

    monkeypatch.setattr(parser_pool, "_tree_rss_mb", lambda pid: 4200.0 if pid == 99 else 250.0)
    d_bloated = SimpleNamespace(pid=99, replaced=False)
    d_small = SimpleNamespace(pid=42, replaced=False)

    pool._release(d_small)
    assert d_small.replaced is False and not spawned

    pool._release(d_bloated)
    assert d_bloated.replaced is True and len(spawned) == 1
    for _ in range(20):
        if retired:
            break
        __import__("time").sleep(0.02)
    assert retired == [99]


def test_bridge_bulk_reservation_prevents_slot_starvation(monkeypatch) -> None:
    import threading
    import time

    from dps.cts import bridge

    monkeypatch.setattr(bridge, "JOB_SLOTS", 4)
    monkeypatch.setattr(bridge, "RESERVED_SLOTS", 2)
    bulk_running = [0]
    lock = threading.Lock()
    allow_results = []
    barrier = threading.Barrier(4)

    def _slot():
        barrier.wait()
        with lock:
            allow = bridge.slot_may_take_bulk(bridge.JOB_SLOTS, bulk_running[0], bridge.RESERVED_SLOTS)
            if allow:
                bulk_running[0] += 1
        allow_results.append(allow)

    monkeypatch.setattr(bridge, "claim", lambda _cts, allow_bulk=True: None)
    threads = [threading.Thread(target=_slot) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=2)
    assert allow_results.count(True) == 2 and allow_results.count(False) == 2

    # Release on empty claim returns bulk_running to 0 cleanly
    c = [1]
    assert bridge.process_one(None, None, allow_bulk=True, counter=(c, lock), pre_reserved_bulk=True) is None
    time.sleep(0.01)
    assert c[0] == 0
