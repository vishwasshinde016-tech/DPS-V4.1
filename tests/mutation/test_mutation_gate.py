"""Layer 9 (DPS V3 spec 13): Mutation Testing Gate verification."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from tests.mutation import run_mutation_gate


def test_mutation_targets_generate_valid_ast_mutants():
    """Always verify AST mutation generation & target coverage cleanly on every CI run."""
    all_mutants = []
    for mod_name, rel_path, fn_names, _ in run_mutation_gate.TARGET_SPECS:
        ms = run_mutation_gate._collect_mutants(mod_name, rel_path, fn_names)
        assert len(ms) >= 15, f"Expected >= 15 critical mutants for {rel_path}, got {len(ms)}"
        all_mutants.extend(ms)
    assert len(all_mutants) >= 30


@pytest.mark.skipif(
    os.environ.get("DPS_MUTATION_GATE", "0") != "1",
    reason="Full mutation sweep runs when DPS_MUTATION_GATE=1 (or via python tests/mutation/run_mutation_gate.py)",
)
def test_mutation_gate_meets_90_percent_kill_rate():
    proc = subprocess.run(
        [sys.executable, "tests/mutation/run_mutation_gate.py"],
        cwd=str(run_mutation_gate.ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert proc.returncode == 0, f"Mutation gate failed:\n{proc.stdout}\n{proc.stderr}"
