"""Layer 9 (DPS V3 spec 13): Mutation Testing Gate (>= 90% mutant kill rate on critical logic).

`pyproject.toml` configures [tool.mutmut] for Linux/macOS CI (`mutmut run`), since mutmut 3.x relies
on POSIX os.fork(). This cross-platform harness runs single-mutant AST mutations in memory (swapping
target `__code__` objects cleanly and restoring them in `finally:`) and executes the real pytest suite
in-process so both Windows and Linux verify >= 90.0% kill rate on `payload.py` and `reconcile.py`
without modifying `src/`.
"""

from __future__ import annotations

import ast
import copy
import importlib
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = ROOT / "src"

TARGET_SPECS: list[tuple[str, str, set[str], list[str]]] = [
    (
        "dps.cts.payload",
        "dps/cts/payload.py",
        {"check", "_direction", "_anchor", "_covenant_key", "_canon_op", "_canon_freq", "compute_dps_key", "change_op"},
        ["tests/unit/test_dps_key.py", "tests/unit/test_payload_check_contract.py"],
    ),
    (
        "dps.rules.reconcile",
        "dps/rules/reconcile.py",
        {"critical", "_fits", "_overlaps", "_currency_reasons", "value_reasons", "code_sha256_of"},
        ["tests/unit/test_reconcile_unit.py", "tests/unit/test_r1_anchor.py"],
    ),
]


@dataclass(frozen=True)
class Mutant:
    module_name: str
    rel_path: str
    fn_name: str
    lineno: int
    desc: str
    fn_ast_source: str


def _collect_mutants(module_name: str, rel_path: str, fn_names: set[str], limit: int = 20) -> list[Mutant]:
    src_text = (SRC_ROOT / rel_path).read_text(encoding="utf-8")
    tree = ast.parse(src_text)
    mutants: list[Mutant] = []

    fn_map = {
        node.name: node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in fn_names
    }

    for fn_name, fn_node in fn_map.items():
        for node in ast.walk(fn_node):
            if len(mutants) >= limit:
                break
            if isinstance(node, ast.Compare) and len(node.ops) == 1:
                op = node.ops[0]
                swap = None
                if isinstance(op, ast.Eq):
                    swap = ast.NotEq()
                elif isinstance(op, ast.NotEq):
                    swap = ast.Eq()
                elif isinstance(op, ast.Lt):
                    swap = ast.GtE()
                elif isinstance(op, ast.GtE):
                    swap = ast.Lt()
                elif isinstance(op, ast.In):
                    swap = ast.NotIn()
                elif isinstance(op, ast.NotIn):
                    swap = ast.In()
                if swap is not None:
                    orig_op = node.ops[0]
                    node.ops[0] = swap
                    mutants.append(
                        Mutant(
                            module_name,
                            rel_path,
                            fn_name,
                            node.lineno,
                            f"{type(orig_op).__name__}->{type(swap).__name__}",
                            ast.unparse(ast.Module(body=[fn_node], type_ignores=[])),
                        )
                    )
                    node.ops[0] = orig_op
            elif isinstance(node, ast.BoolOp):
                orig_op = node.op
                swap = ast.Or() if isinstance(orig_op, ast.And) else ast.And()
                node.op = swap
                mutants.append(
                    Mutant(
                        module_name,
                        rel_path,
                        fn_name,
                        node.lineno,
                        f"{type(orig_op).__name__}->{type(swap).__name__}",
                        ast.unparse(ast.Module(body=[fn_node], type_ignores=[])),
                    )
                )
                node.op = orig_op
            elif isinstance(node, ast.Constant) and isinstance(node.value, bool):
                orig_val = node.value
                node.value = not orig_val
                mutants.append(
                    Mutant(
                        module_name,
                        rel_path,
                        fn_name,
                        node.lineno,
                        f"bool:{orig_val}->{node.value}",
                        ast.unparse(ast.Module(body=[fn_node], type_ignores=[])),
                    )
                )
                node.value = orig_val
    return copy.deepcopy(mutants)


def run_mutation_gate(threshold: float = 0.90) -> dict:
    total = 0
    killed = 0
    survived: list[dict] = []

    for module_name, rel_path, fn_names, test_files in TARGET_SPECS:
        mod = importlib.import_module(module_name)
        mutants = _collect_mutants(module_name, rel_path, fn_names)
        for m in mutants:
            total += 1
            fn_obj = getattr(mod, m.fn_name)
            orig_code = fn_obj.__code__
            ns = dict(mod.__dict__)
            exec(compile(m.fn_ast_source, mod.__file__ or m.rel_path, "exec"), ns)
            mut_code = ns[m.fn_name].__code__
            try:
                fn_obj.__code__ = mut_code
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    rc = pytest.main(["-x", "-q", *test_files])
            finally:
                fn_obj.__code__ = orig_code
            if rc != 0:
                killed += 1
            else:
                survived.append({"file": m.rel_path, "fn": m.fn_name, "line": m.lineno, "mutation": m.desc})

    score = (killed / total) if total else 0.0
    return {
        "total": total,
        "killed": killed,
        "survived": survived,
        "kill_rate": round(score, 4),
        "threshold": threshold,
        "pass": total > 0 and score >= threshold,
    }


if __name__ == "__main__":
    res = run_mutation_gate()
    print(json.dumps(res, indent=2), flush=True)
    raise SystemExit(0 if res["pass"] else 1)
