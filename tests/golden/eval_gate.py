"""Layer 6 release evaluation gate checker (V3 spec 13 L6).

Validates a score_report.json / run summary against hard DPS V3 release gates:
  - false_passes == 0 (zero tolerance)
  - recall >= baseline_recall
  - exact_rate >= baseline_exact
  - output_token_ratio <= cap (0.424 W1 / 0.35 W2)
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class GateThresholds:
    min_recall: float = 0.9419
    min_exact: float = 0.7907
    max_output_ratio: float = 0.424
    max_false_passes: int = 0


def check_report(metrics: dict, thresholds: GateThresholds | None = None) -> list[str]:
    thresholds = thresholds or GateThresholds()
    errors: list[str] = []
    if int(metrics.get("false_passes", 0)) > thresholds.max_false_passes:
        errors.append(f"false_passes={metrics.get('false_passes')} > {thresholds.max_false_passes}")
    if float(metrics.get("recall", 0.0)) < thresholds.min_recall:
        errors.append(f"recall={metrics.get('recall'):.4f} < {thresholds.min_recall:.4f}")
    if float(metrics.get("exact_rate", 0.0)) < thresholds.min_exact:
        errors.append(f"exact_rate={metrics.get('exact_rate'):.4f} < {thresholds.min_exact:.4f}")
    if "output_ratio" in metrics and float(metrics["output_ratio"]) > thresholds.max_output_ratio:
        errors.append(f"output_ratio={metrics['output_ratio']:.3f} > {thresholds.max_output_ratio:.3f}")
    return errors


if __name__ == "__main__":
    data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    errs = check_report(data)
    if errs:
        print("EVAL GATE FAILED:", "; ".join(errs), file=sys.stderr)
        sys.exit(1)
    print("EVAL GATE PASSED")
