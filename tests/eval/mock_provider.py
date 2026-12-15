"""Deterministic offline Promptfoo provider for CI regression checking of wire decoding & guard gates.
Zero external network calls; swap to an Azure provider in promptfooconfig.yaml when running live drift audits."""

from __future__ import annotations

import json

_FIXTURES = {
    "c1_financial_max_leverage": lambda t: {
        "i": [
            ["F", "Leverage Ratio", [0], f"Leverage Ratio <= {t}", "NET_LEVERAGE", t, "<=", "QUARTERLY", "B", None, 0]
        ],
        "n": [],
    },
    "c2_financial_stepdown_thereafter": lambda t: {
        "i": [
            [
                "F",
                "Fixed Charge",
                [0],
                f"Fixed Charge >= {t}",
                "FCCR",
                t,
                ">=",
                "QUARTERLY",
                "B",
                ["2027-01-01", None],
                0,
            ]
        ],
        "n": [],
    },
    "c3_reporting_deadline": lambda t: {
        "i": [
            [
                "R",
                "Audited Financials",
                [0],
                f"Deliver audited financials <= {t}",
                "AUDITED_FINANCIALS",
                t,
                "<=",
                "ANNUAL",
                "B",
                None,
                0,
            ]
        ],
        "n": [],
    },
    "c4_negative_covenant_none": lambda t: {
        "i": [["G", "No Liens", [0], "No Liens on property", None, None, "NONE", "AT_ALL_TIMES", "B", None, 0]],
        "n": [],
    },
    "c5_lender_subject_hold": lambda t: {
        "i": [["A", "Agent Notice", [0], f"Agent notify within {t}", None, t, "<=", "AD_HOC", "L", None, 0]],
        "n": [],
    },
    "c6_partial_date_hold": lambda t: {
        "i": [
            [
                "F",
                "Leverage Ratio",
                [0],
                f"Leverage Ratio <= {t}",
                "NET_LEVERAGE",
                t,
                "<=",
                "QUARTERLY",
                "B",
                ["2025-03-31", None],
                1,
            ]
        ],
        "n": [],
    },
    "c7_strict_schema_object": lambda t: {
        "i": [
            {
                "k": "F",
                "t": "DSCR",
                "s": [0],
                "e": f"DSCR >= {t}",
                "m": "DSCR",
                "v": t,
                "o": ">=",
                "q": "QUARTERLY",
                "a": "B",
                "d": None,
                "f": 0,
            }
        ],
        "n": [],
    },
    "c8_n_range_cp": lambda t: {
        "i": [],
        "n": [[0, 1, "Q"]],
    },
    "c9_eod_grace_period": lambda t: {
        "i": [["E", "Payment Default", [0], f"Payment failure > {t}", None, t, "<=", "AD_HOC", "B", None, 0]],
        "n": [],
    },
    "c10_indebtedness_cap": lambda t: {
        "i": [["G", "Debt Cap", [0], f"Indebtedness <= {t}", None, t, "<=", "AT_ALL_TIMES", "B", None, 0]],
        "n": [],
    },
}


def call_api(prompt: str, options: dict, context: dict) -> dict:
    vars_dict = (context or {}).get("vars") or {}
    case_id = vars_dict.get("case_id", "")
    tag = vars_dict.get("tag", "n1")
    builder = _FIXTURES.get(case_id)
    if builder is None:
        return {"error": f"Unknown offline fixture case_id: {case_id!r}"}
    return {"output": json.dumps(builder(tag))}
