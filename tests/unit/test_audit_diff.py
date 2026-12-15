"""Unit tests for Layer-10 HTML visual audit diff & Layer-6 eval gate threshold enforcement."""

from __future__ import annotations

from pathlib import Path

from tests.golden.eval_gate import GateThresholds, check_report
from tests.reports.audit_diff import render_audit_html


def test_audit_html_renders_and_escapes_script_injection(tmp_path: Path):
    out = tmp_path / "diff.html"
    body = render_audit_html(
        "Audit <script>alert(1)</script>",
        [
            {
                "gid": "doc#001",
                "status": "FALSE_PASS",
                "doc": "test.pdf",
                "page": 64,
                "clause": "7.01",
                "expected_summary": "NET_LEVERAGE <= 4.50",
                "actual_summary": "NET_LEVERAGE <= 4.80",
                "quote": "<script>xss()</script> Ratio <= 4.50",
                "tier": "FRONTIER_T2",
                "r_status": "R1_FUZZ",
                "reasons": ["ANCHOR_MISMATCH"],
            }
        ],
        out_path=out,
    )
    assert out.exists() and "<script>" not in body and "&lt;script&gt;" in body
    assert "False Passes: <b>1</b>" in body and "ANCHOR_MISMATCH" in body


def test_eval_gate_blocks_false_passes_and_high_output_ratio():
    assert check_report({"false_passes": 0, "recall": 0.95, "exact_rate": 0.83, "output_ratio": 0.38}) == []
    errs = check_report(
        {"false_passes": 1, "recall": 0.91, "exact_rate": 0.75, "output_ratio": 0.55},
        GateThresholds(),
    )
    assert len(errs) == 4
