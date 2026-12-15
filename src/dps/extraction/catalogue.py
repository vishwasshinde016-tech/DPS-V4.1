"""Stage 4: CTS catalogue suggestions after discovery (cov_covenant_master is the contract reference).

DPS finds obligations from the document first, independent of any catalogue. Each fact then gets at most one
suggestion from the CP-visible catalogue (library rows and the CP's own custom rows), stored in the fact's existing
`covenant_master_id` and `match_score` columns, with the reason recorded:

- a financial fact (metric, comparison, number) matches a master whose `referenced_measures` holds the same measure
  family and whose condition compares in the same direction: score 0.90 (`CATALOGUE_MATCH:measure+direction`);
- a non-financial master matches when all its name words (2 or more) or 3/4 of its description words appear in
  the fact's own text (`CATALOGUE_MATCH:words`); a financial master only matches by its measure;
- an obligation that matches nothing is a custom covenant candidate (`CUSTOM_COVENANT_CANDIDATE`), with its fact,
  clause, page and quote as evidence.

A suggestion is never an approval: the reviewer accepts, changes or rejects it in CTS.
"""

from __future__ import annotations

import json
import re

# DPS metric names (from the model and the table lane) -> the CTS measure code of the same quantity. Shared concepts,
# not borrower names; longest key first, so "NET_LEVERAGE" is not read as plain "LEVERAGE".
_FAMILY = [
    ("DEBT_SERVICE", "DSCR"),
    ("DSCR", "DSCR"),
    ("INTEREST_COVER", "INTEREST_COVER"),
    ("INTEREST_COVERAGE", "INTEREST_COVER"),
    ("ICR", "INTEREST_COVER"),
    ("TANGIBLE_NET_WORTH", "TANGIBLE_NET_WORTH"),
    ("CURRENT_RATIO", "CURRENT_RATIO"),
    ("QUICK_RATIO", "QUICK_RATIO"),
    ("DEBT_TO_EQUITY", "DEBT_EQUITY"),
    ("DEBT_EQUITY", "DEBT_EQUITY"),
    ("GEARING", "DEBT_EQUITY"),
    ("NET_LEVERAGE", "NET_LEVERAGE"),
    ("NET_DEBT", "NET_LEVERAGE"),
    ("DEBT_TO_EBITDA", "DEBT_EBITDA"),
    ("DEBT_EBITDA", "DEBT_EBITDA"),
    ("BORROWINGS_TO_EBITDA", "DEBT_EBITDA"),
    ("LEVERAGE", "DEBT_EBITDA"),
]
_STOP = set(
    "a an and any are as at be by for from in into is it its of on or per shall such that the this to with within "
    "without no not must be been being agreed maintained valid minimum maximum floor ceiling".split()
)
_DIRECTION = {">=": ">", ">": ">", "<=": "<", "<": "<"}
DESCRIPTION_MIN = 0.75


def measure(metric: str | None) -> str | None:
    m = str(metric or "").upper()
    return next((code for key, code in sorted(_FAMILY, key=lambda x: -len(x[0])) if key in m), None)


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z][a-z\-]{2,}", text.lower()) if w not in _STOP}


def masters(conn, cp_id: str | None) -> list[dict]:
    """Active library rows plus this CP's custom rows, as the CTS service sees them; [] when the table is absent."""
    from sqlalchemy import inspect, text

    if not inspect(conn).has_table("cov_covenant_master"):
        return []
    rows = conn.execute(
        text(
            "SELECT id, name, category, description, condition_expression, referenced_measures, is_custom, owner_cp_id "
            "FROM cov_covenant_master WHERE active = 1 AND (is_custom = 0 OR owner_cp_id = :cp)"
        ),
        {"cp": cp_id or ""},
    ).mappings()
    out = []
    for r in rows:
        try:
            measures = json.loads(r["referenced_measures"] or "[]")
        except ValueError:
            measures = []
        expr = r["condition_expression"] or ""
        op = re.search(r"(>=|<=|==|>|<)", expr)
        out.append(
            {
                "id": r["id"],
                "name": r["name"],
                "category": r["category"],
                "measures": [str(x).upper() for x in measures],
                "direction": _DIRECTION.get(op.group(1)) if op else None,
                "name_words": _words(r["name"]),
                "words": _words(r["description"] or ""),
            }
        )
    return out


def suggest(row: dict, catalogue: list[dict]) -> tuple[str | None, float | None, str]:
    """(covenant_master_id, match_score, reason) for one fact row about to be written."""
    if row.get("fact_kind") not in ("obligation", None):
        return None, None, ""
    code = measure(row.get("metric_code"))
    direction = _DIRECTION.get(row.get("operator") or "")
    if code and row.get("num_value") is not None:
        hits = [m for m in catalogue if code in m["measures"] and m["direction"] == direction]
        if hits:
            return hits[0]["id"], 0.90, f"CATALOGUE_MATCH:measure+direction:{code}"
    have = _words(f"{row.get('str_value') or ''} {row.get('quote') or ''}")

    def share(m):
        # measured on AED and NV5 runs: partial word overlap suggested "Minimum Cash and Equivalents" for a duty to
        # deliver balance sheets. A financial master is matched only by its measure; a non-financial one when its
        # whole name (2+ words: "Negative Pledge") or 3/4 of its description is in the fact's own text
        if m["category"] != "non_financial":
            return 0.0
        name = 1.0 if len(m["name_words"]) >= 2 and m["name_words"] <= have else 0.0
        desc = len(m["words"] & have) / len(m["words"]) if m["words"] else 0.0
        return max(name, desc if desc >= DESCRIPTION_MIN else 0.0)

    best = max(((share(m), m) for m in catalogue), key=lambda x: x[0], default=(0.0, None))
    if best[1] is not None and best[0] > 0:
        return best[1]["id"], round(best[0], 4), "CATALOGUE_MATCH:words"
    return None, None, "CUSTOM_COVENANT_CANDIDATE"
