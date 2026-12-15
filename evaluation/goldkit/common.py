"""Shared pieces of the answer-set kit: gold format, matching and the statistics (Part 21, D18)."""

from __future__ import annotations

import difflib
import hashlib
import math
import re
from pathlib import Path

KINDS = [
    "FINANCIAL",
    "REPORTING",
    "AFFIRMATIVE",
    "NEGATIVE",
    "SECURITY",
    "INSURANCE",
    "PREPAYMENT",
    "EVENT_OF_DEFAULT",
    "SCHEDULE_TERM",
    "CONDITIONAL",
]
DECISIONS = ["CORRECT", "EDIT", "NOT_A_COVENANT", "DUPLICATE"]
CRITICAL_FIELDS = ["metric", "operator", "threshold", "unit"]


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def norm(s) -> str:
    s = "" if s is None else str(s)
    s = s.lower().replace("’", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", s).strip()


def norm_num(v) -> str | None:
    if v in (None, ""):
        return None
    s = str(v).replace(",", "").strip()
    try:
        from decimal import Decimal

        return str(Decimal(s).normalize())
    except Exception:  # noqa: BLE001 - free text thresholds stay as text
        return norm(s)


def quote_overlap(a: str, b: str) -> float:
    """Share of the shorter quote covered by the longest common block (robust to OCR noise and trimming)."""
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    if a in b or b in a:
        return 1.0
    m = difflib.SequenceMatcher(None, a, b, autojunk=False).find_longest_match(0, len(a), 0, len(b))
    return m.size / min(len(a), len(b))


def item_page(it: dict) -> int | None:
    if it.get("page") not in (None, ""):
        try:
            return int(it["page"])
        except (TypeError, ValueError):
            return None
    pages = it.get("pages") or []
    return int(pages[0]) if pages else None


def match(gold: list[dict], pred: list[dict], min_overlap: float = 0.5) -> list[tuple[int, int, float]]:
    """Greedy one-to-one matching: same page (±1), same kind family when known, best quote overlap."""
    pairs = []
    for gi, g in enumerate(gold):
        gp = item_page(g)
        for pi, p in enumerate(pred):
            pp = item_page(p)
            if gp is not None and pp is not None and abs(gp - pp) > 1:
                continue
            ov = quote_overlap(g.get("quote", ""), p.get("quote", ""))
            if ov >= min_overlap:
                bonus = 0.05 if (g.get("kind") and g.get("kind") == p.get("kind")) else 0.0
                pairs.append((ov + bonus, gi, pi))
    pairs.sort(reverse=True)
    used_g, used_p, out = set(), set(), []
    for score, gi, pi in pairs:
        if gi in used_g or pi in used_p:
            continue
        used_g.add(gi)
        used_p.add(pi)
        out.append((gi, pi, round(score, 3)))
    return out


def binom_cdf(k: int, n: int, p: float) -> float:
    return sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k + 1))


def upper_bound(failures: int, n: int, confidence: float = 0.95) -> float | None:
    """One-sided exact (Clopper-Pearson) upper bound on a failure rate. 0 of n gives about 3/n (rule of three)."""
    if n == 0:
        return None
    lo, hi = failures / n, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if binom_cdf(failures, n, mid) > 1 - confidence:
            lo = mid
        else:
            hi = mid
    return round(hi, 5)


def load_registry(path: Path) -> dict:
    import json

    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"documents": {}}
