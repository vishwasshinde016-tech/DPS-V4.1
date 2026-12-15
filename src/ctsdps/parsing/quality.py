"""Coverage ledger: a document passes only when every unit was read and nothing needs review."""

from __future__ import annotations

from ctsdps.udr.schemas import ContentUnit, CoverageLedger, Table


def coverage(units: list[ContentUnit], tables: list[Table], rejected: bool = False,
             expected: int | None = None) -> CoverageLedger:
    """expected: the source's own unit count (PDF pages, XLSX sheets) taken before parsing; None when the format
    has no countable units up front. A run that published fewer units than the source has cannot pass."""
    total = expected if expected is not None else len(units)
    missing = max(0, total - len(units))
    blank = sum(1 for u in units if u.method == "SKIPPED_BLANK")
    failed = [u for u in units if u.status == "FAILED"]
    review = [u for u in units if u.status == "REVIEW_REQUIRED"]
    passed = [u for u in units if u.status == "PASSED"]
    t_review = sum(1 for t in tables if t.status != "PASSED")
    if rejected or failed or not units or missing:
        status = "FAILED"
    elif review or t_review:
        status = "REVIEW_REQUIRED"
    else:
        status = "PASSED"
    return CoverageLedger(
        units_total=total, units_published=len(units), units_missing=missing,
        units_read=len(units) - len(failed) - blank, units_passed=len(passed),
        units_review=len(review), units_blank=blank, units_failed=len(failed), tables_total=len(tables),
        tables_review=t_review,
        review_units=[{"unit_id": u.unit_id, "status": u.status, "reasons": u.review_reasons}
                      for u in failed + review],
        status=status)
