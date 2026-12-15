"""Layer 1 (spec 13): the compact wire decoder, the strict schema, the G4 micro-retry builder and the prompt layout
for prefix caching. Offline: no model is called."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from dps.export import wire
from dps.parsing.structure import Sentence
from dps.rules import gates
from dps.values.numbers import NumTag


def _sentence(sid: str, text: str, nums: list[tuple[str, str, str]], clause: str = "21.1") -> Sentence:
    """A sentence with number tags at the first place each raw figure is printed: (tag, raw, kind)."""
    tags = []
    for tag, raw, kind in nums:
        at = text.index(raw)
        value = Decimal(raw.split(":")[0].replace(",", "")) if raw[0].isdigit() else None
        tags.append(NumTag(tag, kind, raw, value, None, sid, at, at + len(raw)))
    return Sentence(sid=sid, page=7, text=text, clause_id=clause, nums=tags)


def _doc(prefix: str = "P007") -> dict:
    s = [
        _sentence(
            f"{prefix}-S001",
            "The Borrower shall ensure that the Leverage Ratio does not exceed 3.00:1.",
            [("n41", "3.00:1", "RATIO")],
        ),  # fmt: skip
        _sentence(
            f"{prefix}-S002",
            "The Borrower shall supply its audited financial statements within 120 days "
            "after the end of each Financial Year.",
            [("n7", "120", "NUMBER")],
        ),  # fmt: skip
        _sentence(f"{prefix}-S003", "Each Lender may assign any of its rights.", []),
        _sentence(f"{prefix}-S004", '"Leverage Ratio" means Total Net Debt divided by EBITDA.', [], clause="1.1"),
    ]
    return {x.sid: x for x in s}


ROWS = [
    ["F", "Leverage Ratio", [0], "Leverage Ratio <= n41", "NET_LEVERAGE", "n41", "<=", "QUARTERLY", "B", None, 0],
    ["R", "", [1], "deliver audited statements within n7 days", None, "n7", "<=", "ANNUAL", "B", None, 0],
]
NOTS = [[2, "X"], [3, "D"]]


def test_eleven_columns_decode_and_cover_every_sentence():
    d = wire.decode_rows(json.dumps({"i": ROWS, "n": NOTS}), 4, "compact_tuple")
    assert not d.errors and d.missing_sids == []
    assert [r.kind for r in d.items] == ["F", "R"]
    assert d.items[0].sids == (0,) and d.items[0].thresh == "n41" and d.nots == {2: "X", 3: "D"}


@pytest.mark.parametrize("cols", [9, 10])
def test_nine_and_ten_columns_take_trailing_defaults(cols):
    d = wire.decode_rows({"i": [ROWS[0][:cols]], "n": [[1, "X"], [2, "X"], [3, "D"]]}, 4, "compact_tuple")
    assert not d.errors and d.items[0].dates is None and d.items[0].flag == 0


@pytest.mark.parametrize("cols", [8, 12])
def test_wrong_column_count_is_a_row_error(cols):
    row = (ROWS[0] + [0])[:cols] if cols < 11 else ROWS[0] + [0]
    d = wire.decode_rows({"i": [row], "n": NOTS}, 4, "compact_tuple")
    assert d.items == [] and len(d.errors) == 1 and d.missing_sids == [0, 1]


@pytest.mark.parametrize(
    "col, bad",
    [(0, "Z"), (6, "~="), (7, "FORTNIGHTLY"), (8, "Q"), (10, 2), (10, True), (2, [4]), (2, [-1]), (2, []),
     (5, "3.00"), (5, 3.0), (9, ["2024-02-30"]), (9, [""]), (9, ["x" * 121]), (9, [20241231]), (3, ""), (1, "x" * 121)],
)  # fmt: skip
def test_invalid_values_are_rejected(col, bad):
    row = list(ROWS[0])
    row[col] = bad
    d = wire.decode_rows({"i": [row, ROWS[1]], "n": NOTS}, 4, "compact_tuple")
    assert len(d.items) == 1 and len(d.errors) == 1 and d.missing_sids == [0]


def test_thresh_is_a_tag_never_a_typed_number():
    """The number-tag rule (D57, D58) survives the compact wire: "3.00" typed by the model is a row error."""
    row = list(ROWS[0])
    row[5] = "3.00:1"
    assert wire.decode_rows({"i": [row], "n": []}, 4, "compact_tuple").errors


@pytest.mark.parametrize("raw", ["not json", "[1, 2]", '"x"', '{"i": {}, "n": []}', '{"i": [], "n": 5}'])
def test_wrong_overall_shape_raises_wire_decode_error(raw):
    with pytest.raises(wire.WireDecodeError):
        wire.decode_rows(raw, 4, "compact_tuple")


def test_bad_n_entries_are_errors_and_leave_sentences_missing():
    d = wire.decode_rows({"i": ROWS, "n": [[2, "Z"], [9, "X"], [3, "D"]]}, 4, "compact_tuple")
    assert len(d.errors) == 2 and d.missing_sids == [2]


def test_strict_schema_equals_compact_tuple_on_the_same_content():
    keys = "ktsemvoqadf"
    strict = {"i": [dict(zip(keys, r, strict=True)) for r in ROWS], "n": [{"s": s, "r": c} for s, c in NOTS]}
    a = wire.decode_rows(json.dumps({"i": ROWS, "n": NOTS}), 4, "compact_tuple")
    b = wire.decode_rows(json.dumps(strict), 4, "strict_schema")
    assert a == b
    by_sid = _doc()
    sids = list(by_sid)
    assert wire.to_items(a, sids, by_sid) == wire.to_items(b, sids, by_sid)


def test_strict_schema_object_with_extra_or_missing_key_is_rejected():
    obj = dict(zip("ktsemvoqadf", ROWS[0], strict=True))
    for bad in ({**obj, "x": 1}, {k: v for k, v in obj.items() if k != "d"}):
        assert wire.decode_rows({"i": [bad], "n": NOTS}, 4, "strict_schema").errors


def test_strict_schema_is_strict():
    rf = wire.response_format("strict_schema")
    assert rf["type"] == "json_schema" and rf["json_schema"]["strict"] is True
    assert rf["json_schema"]["name"] == "dps_pack_v2"
    for obj in (rf["json_schema"]["schema"], rf["json_schema"]["schema"]["properties"]["i"]["items"],
                rf["json_schema"]["schema"]["properties"]["n"]["items"]):  # fmt: skip
        assert obj["additionalProperties"] is False and sorted(obj["required"]) == sorted(obj["properties"])
    assert wire.response_format("compact_tuple") == {"type": "json_object"}


def test_micro_retry_builder_holds_only_the_missing_sentences():
    by_sid = _doc()
    sids = list(by_sid)
    wp = wire.WirePack("compact_tuple", "HEADER\n", sids, by_sid, ledger_sids=[sids[0], sids[1]])
    d = wire.decode_rows({"i": [ROWS[0]], "n": [[2, "X"]]}, 4, "compact_tuple")
    assert d.missing_sids == [1, 3]
    sub = wp.subset(d.missing_sids)
    assert sub.sids == [sids[1], sids[3]] and sub.ledger_sids == [sids[1]]
    body = sub.payload(wire.MICRO_RETRY_MAX_TOKENS)
    user = body["messages"][1]["content"]
    assert body["max_completion_tokens"] == 1500
    assert "audited financial statements" in user and 'Leverage Ratio" means' in user
    assert "does not exceed" not in user and "may assign" not in user  # settled sentences are not re-sent
    assert "[0] The Borrower shall supply" in user and "OPEN_LEDGER (settle each): 0\n" in user
    assert body["messages"][0] == wp.payload(8000)["messages"][0] and user.startswith("HEADER\n")  # cached prefix
    # the retry's answer comes back in the subset's indices and is merged in the pack's own
    d2 = wire.decode_rows({"i": [ROWS[1][:2] + [[0]] + ROWS[1][3:]], "n": [[1, "D"]]}, 2, "compact_tuple")
    merged = wire.merge(d, wire.remap(d2, d.missing_sids), 4)
    assert merged.missing_sids == [] and merged.items[1].sids == (1,) and merged.nots == {2: "X", 3: "D"}


def test_static_prefix_is_long_enough_and_the_same_for_every_document():
    for fmt in ("compact_tuple", "strict_schema"):
        doc_a, doc_b = _doc("P007"), _doc("P120")
        ha = wire.doc_header(["Leverage Ratio"], ["1", "21"], "USD")
        hb = wire.doc_header(["Borrower", "Facility"], ["1", "2", "3"], "INR")
        pa = wire.WirePack(fmt, ha, list(doc_a), doc_a).payload(8000)
        pb = wire.WirePack(fmt, hb, list(doc_b)[:2], doc_b).payload(8000)
        system = pa["messages"][0]["content"]
        assert system == pb["messages"][0]["content"] == wire.SYSTEM_PREFIX[fmt]
        assert pa["messages"][0]["role"] == "system" and len(pa["messages"]) == 2
        assert wire.approx_tokens(system) >= 1200 and len(system) // 4 >= 1200
        # Azure refuses response_format json_object unless the messages say "json" (v3-p runs, 11 Dec 2026: HTTP 400
        # on all 99 packs after a prefix trim dropped the word)
        assert "json" in system.lower()
        for code in ("FREQ:", "APPLIES:", "NOT:", "KIND:", "G4 (checked", "EXAMPLES", "METRIC CODES:"):
            assert code in system
        assert pa["prompt_cache_key"] == f"dps_v3_{fmt}_{wire.PROMPT_VER}"


def test_block_a_identical_across_packs_and_block_b_at_the_end():
    by_sid = _doc()
    sids = list(by_sid)
    header = wire.doc_header(["Leverage Ratio", "Financial Year"], wire.outline(by_sid.values()), "USD")
    u1 = wire.WirePack("compact_tuple", header, sids[:2], by_sid, [sids[0]]).user
    u2 = wire.WirePack("compact_tuple", header, sids[2:], by_sid, []).user
    assert u1.startswith(header) and u2.startswith(header)
    assert "PACK SENTENCES" not in header and "DEFINED TERMS: Leverage Ratio, Financial Year" in header
    assert "section_outline: 21, 1" in header
    assert u1.endswith("[1] The Borrower shall supply its audited financial statements within ⟦n7⟧120 days after the "
                       "end of each Financial Year.")  # fmt: skip
    assert "[0] The Borrower shall ensure that the Leverage Ratio does not exceed ⟦n41⟧3.00:1." in u1


def test_cache_key_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("DPS_PROMPT_CACHE_KEY", "0")
    by_sid = _doc()
    assert "prompt_cache_key" not in wire.WirePack("compact_tuple", "", list(by_sid), by_sid).payload(8000)


def test_wire_format_flag(monkeypatch):
    monkeypatch.delenv("DPS_WIRE_FORMAT", raising=False)
    assert wire.wire_format() == "compact_tuple"
    monkeypatch.setenv("DPS_WIRE_FORMAT", "strict_schema")
    assert wire.wire_format() == "strict_schema"
    monkeypatch.setenv("DPS_WIRE_FORMAT", "tuples")
    with pytest.raises(ValueError):
        wire.wire_format()


def test_rows_become_the_items_gates_consume():
    """Every key set is one gates.apply accepts; the threshold and deadline come from the tagged source figures."""
    by_sid = _doc()
    sids = list(by_sid)
    precedent = ["P", "", [2], "condition before first loan", None, None, "DELIVER", "ONCE", "B", None, 0]
    dated = ["F", "Leverage Ratio", [0], "Leverage Ratio <= n41", "INTEREST_COVER", "n41", "<=", None, "B",
             ["2024-01-01", "2024-12-31", None, None], 1]  # fmt: skip
    d = wire.decode_rows({"i": [*ROWS, precedent, dated], "n": [[3, "D"], [2, "C"]]}, 4, "compact_tuple")
    out = wire.to_items(d, sids, by_sid)
    fin, rep, dat = out["items"]
    assert all(set(i) <= gates.MODEL_KEYS for i in out["items"])
    assert fin["kind"] == "FINANCIAL" and fin["threshold_ref"] == "n41" and fin["deadline_ref"] is None
    assert fin["summary"] == "Leverage Ratio <= 3.00:1" and fin["term"] == "Leverage Ratio"
    assert rep["kind"] == "REPORTING" and rep["deadline_ref"] == "n7" and rep["threshold_ref"] is None
    assert rep["frequency"] == "ANNUAL" and rep["applicability"] == "UNCONDITIONAL"
    assert dat["period_label"] == "2024-01-01 to 2024-12-31" and dat["applicability"] == "CONDITIONAL"
    assert {"sid": sids[2], "reason": "CONDITION_PRECEDENT"} in out["not_obligations"]
    assert {"sid": sids[3], "reason": "DEFINITION_ONLY"} in out["not_obligations"]
    assert not any(n["sid"] == sids[2] and n["reason"] != "CONDITION_PRECEDENT" for n in out["not_obligations"])
    tags = {n.tag: n for s in by_sid.values() for n in s.nums}
    checked = gates.apply(out["items"], by_sid, tags)
    assert checked[0]["threshold"] == "3.00" and checked[0]["state"] == "GROUNDED"
    assert checked[1]["threshold"] == "120" and "DEADLINE" in checked[1]["reasons"]
    assert not any(r.startswith(("SCHEMA_KIND", "MODEL_FIELDS_IGNORED")) for i in checked for r in i["reasons"])


def test_frequency_and_operator_mapping():
    by_sid = _doc()
    row = ["G", "", [2], "no assignment", None, None, "NONE", "SEMI_ANNUAL", "L", None, 0]
    item = wire.to_items(wire.decode_rows({"i": [row]}, 4, "compact_tuple"), list(by_sid), by_sid)["items"][0]
    assert item["kind"] == "NEGATIVE" and item["operator"] is None and item["frequency"] == "HALF_YEARLY"


def test_aed_live_fixes_11_dec():
    """AED live run 11 Dec 2026: a word-number tag is a tag; a condition precedent is "n" Q and never a row kind;
    printed period words are kept as the period label."""
    by_sid = _doc()
    sids = list(by_sid)
    word = ["A", "", [0], "cure up to P007-S001.w1 times", None, "P007-S001.w1", "<=", None, "B", None, 0]
    step = ["F", "Leverage Ratio", [0], "Leverage Ratio <= n41 thereafter", "NET_LEVERAGE", "n41", "<=", "QUARTERLY",
            "B", ["Thereafter", None, None, None], 1]  # fmt: skip
    d = wire.decode_rows({"i": [word, step], "n": [[1, "Q"], [2, "X"], [3, "D"]]}, 4, "compact_tuple")
    assert not d.errors and d.missing_sids == []
    out = wire.to_items(d, sids, by_sid)
    assert out["items"][0]["threshold_ref"] == "P007-S001.w1"
    assert out["items"][1]["period_label"] == "Thereafter" and out["items"][1]["frequency"] == "QUARTERLY"
    assert {"sid": sids[1], "reason": "CONDITION_PRECEDENT"} in out["not_obligations"]
    assert "P" not in wire.ROW_KINDS
    assert "P" not in wire.STRICT_SCHEMA["properties"]["i"]["items"]["properties"]["k"]["enum"]


def test_undated_rows_of_one_schedule_are_held():
    """NV5 live run 11 Dec 2026: undated rows of one instalment table were accepted on the wrong date."""
    by_sid = _doc()
    sids = list(by_sid)
    row = ["F", "Leverage Ratio", [0], "Leverage Ratio <= n41", "NET_LEVERAGE", "n41", "<=", None, "B", None, 1]
    out = wire.to_items(wire.decode_rows({"i": [row, row], "n": [[1, "X"], [2, "X"], [3, "D"]]}, 4, "compact_tuple"),
                        sids, by_sid)  # fmt: skip
    tags = {n.tag: n for s in by_sid.values() for n in s.nums}
    checked = gates.apply(out["items"], by_sid, tags)
    assert all(i["state"] == "NEEDS_CONFIRMATION" and "SCHEDULE_ROW_WITHOUT_PERIOD" in i["reasons"] for i in checked)


def test_n_ranges_cover_runs_and_keep_g4_strict():
    """Owner decision 11 Dec 2026: "n" accepts [start, end, code] beside [index, code]; bounds stay strict."""
    d = wire.decode_rows({"i": [], "n": [[0, 2, "X"], [3, "D"]]}, 4, "compact_tuple")
    assert d.nots == {0: "X", 1: "X", 2: "X", 3: "D"} and not d.errors and d.missing_sids == []
    d = wire.decode_rows({"i": [], "n": [[0, 4, "X"], [2, 1, "X"], [3, "D"]]}, 4, "compact_tuple")
    assert len(d.errors) == 2 and d.missing_sids == [0, 1, 2]  # out of bounds and backwards cover nothing
    s = wire.decode_rows({"i": [], "n": [{"s": 0, "e": 2, "r": "X"}, {"s": 3, "e": 3, "r": "D"}]}, 4, "strict_schema")
    assert s.nots == {0: "X", 1: "X", 2: "X", 3: "D"} and not s.errors
    assert "e" in wire.STRICT_SCHEMA["properties"]["n"]["items"]["required"]


def test_thereafter_printed_beside_the_figure_is_kept():
    """NV5 7.11(a): "January 1, 2021 and thereafter 3.50 to 1.00" dated only 2021-01-01 was a one-day period."""
    from dps.values import periods

    by_sid = {"P107-S010": _sentence("P107-S010", "January 1, 2021 and thereafter 3.50 to 1.00",
                                     [("n675", "3.50", "RATIO")])}  # fmt: skip
    row = ["F", "", [0], "Consolidated Leverage Ratio <= n675", "NET_LEVERAGE", "n675", "<=", "QUARTERLY", "B",
           ["2021-01-01", None, None, None], 1]  # fmt: skip
    item = wire.to_items(wire.decode_rows({"i": [row]}, 1, "compact_tuple"), list(by_sid), by_sid)["items"][0]
    assert item["period_label"] == "2021-01-01 and thereafter"
    assert periods.parse_label(item["period_label"])[2] == "THEREAFTER"


def test_thereafter_after_the_figure_belongs_to_the_next_row():
    """AED 23.4.4: "in 2018, 5.00:1; and (c) thereafter, 4.00:1": the 2018 row must stay a 2018 row."""
    text = "(b) on any Quarter Date falling in 2018, 5.00:1; and (c) thereafter, 4.00:1."
    by_sid = {"P082-S007": _sentence("P082-S007", text, [("n33", "5.00", "RATIO"), ("n35", "4.00", "RATIO")])}
    rows = [["F", "", [0], "Leverage Ratio <= n33", "NET_LEVERAGE", "n33", "<=", "QUARTERLY", "B",
             ["Quarter Dates in 2018", None, None, None], 1],
            ["F", "", [0], "Leverage <= n35", "NET_LEVERAGE", "n35", "<=", "QUARTERLY", "B", None, 1]]  # fmt: skip
    items = wire.to_items(wire.decode_rows({"i": rows}, 1, "compact_tuple"), list(by_sid), by_sid)["items"]
    assert items[0]["period_label"] == "Quarter Dates in 2018"
    assert items[1]["period_label"] == "Thereafter"


def test_long_quote_keeps_the_obligations_own_sentence():
    """NV5 8.01(e)(ii): a long lead-in must not push the cited clause out of the stored quote."""
    lead, own = "Any of the following is an Event of Default: " + "x" * 2500, "(ii) the Swap value is large."
    q = gates._fit_quote([lead, own])
    assert q.endswith(own) and len(q) <= gates.QUOTE_MAX and " …" in q
    assert gates._fit_quote(["short.", "also short."]) == "short. also short."


def test_lender_side_duty_is_held_not_accepted():
    """NV5 2.03(a): "The L/C Issuer shall not issue any Letter of Credit ... more than twelve (12) months" is the
    issuing bank's duty, out of scope; a bond "Issuer" is still the obligor."""
    assert gates._LENDER_SUBJECT.match("2.03(a) The L/C Issuer shall not issue any Letter of Credit if:")
    assert not gates._LENDER_SUBJECT.match("The Issuer shall maintain a DSCR of at least 1.2")
    assert gates._OBLIGOR_SUBJECT.match("(b) The Borrower shall deliver its accounts")


def test_reasoning_effort_only_when_set():
    by_sid = _doc()
    plain = wire.WirePack("compact_tuple", "H", list(by_sid), by_sid).payload(4000)
    low = wire.WirePack("compact_tuple", "H", list(by_sid), by_sid, effort="low")
    assert "reasoning_effort" not in plain and low.payload(4000)["reasoning_effort"] == "low"
    assert low.subset([0]).payload(1500)["reasoning_effort"] == "low"  # a micro-retry keeps the pack's effort
