"""Layer 8 tests: validate Promptfoo drift-matrix config & run every evaluation case offline."""

from __future__ import annotations

import json
from pathlib import Path

from tests.eval import assert_compact, mock_provider

CFG = Path(__file__).with_name("promptfooconfig.yaml")


def _parse_simple_test_cases() -> list[dict]:
    """Read `tests:` vars blocks from promptfooconfig.yaml without requiring PyYAML."""
    cases: list[dict] = []
    cur: dict | None = None
    in_vars = False
    for raw in CFG.read_text(encoding="utf-8").splitlines():
        s = raw.strip()
        if s.startswith("- description:"):
            if cur:
                cases.append(cur)
            cur = {"description": s.split(":", 1)[1].strip().strip('"')}
            in_vars = False
        elif cur is not None and s == "vars:":
            in_vars = True
        elif cur is not None and s == "assert:":
            in_vars = False
        elif cur is not None and in_vars and ":" in s:
            k, v = s.split(":", 1)
            cur[k.strip()] = v.strip().strip("'\"")
    if cur:
        cases.append(cur)
    return cases


def test_promptfoo_matrix_offline_all_cases_pass():
    text = CFG.read_text(encoding="utf-8")
    assert "compact_tuple" in text and "strict_schema" in text
    cases = _parse_simple_test_cases()
    assert len(cases) >= 10
    for case in cases:
        texts = json.loads(case["texts"])
        res = mock_provider.call_api(case["prompt_text"], {}, {"vars": {**case, "texts": texts}})
        assert "output" in res, f"{case['description']}: {res}"
        verdict = assert_compact.get_assert(res["output"], {"vars": {**case, "texts": texts}})
        assert verdict["pass"], f"{case['description']}: {verdict}"
