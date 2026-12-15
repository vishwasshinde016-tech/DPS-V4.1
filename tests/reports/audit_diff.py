"""Layer 10 Interactive HTML Visual Audit Diff generator (V3 spec 13 L10).

Emits a single-file self-contained HTML triage report comparing Expected Reference Records vs Extracted
Tier-1 / Tier-2 Outputs, R1 proof anchors, and Hold Reasons (strictly HTML-escaped for XSS safety).
"""

from __future__ import annotations

import html
from pathlib import Path


def render_audit_html(title: str, cases: list[dict], out_path: Path | None = None) -> str:
    """Render side-by-side HTML audit report from evaluation rows.

    Each row dict supports: gid, status (PASS|FAIL|FALSE_PASS|HOLD), doc, page, clause,
    expected_summary, actual_summary, quote, tier (DET_FAST|MINI_T1|FRONTIER_T2), r_status, reasons.
    """
    counts = {
        "total": len(cases),
        "pass": sum(1 for c in cases if c.get("status") == "PASS"),
        "hold": sum(1 for c in cases if c.get("status") == "HOLD"),
        "fail": sum(1 for c in cases if c.get("status") in ("FAIL", "FALSE_PASS")),
        "false_pass": sum(1 for c in cases if c.get("status") == "FALSE_PASS"),
    }
    rows_html = []
    for c in cases:
        st = str(c.get("status") or "UNKNOWN")
        badge_cls = {
            "PASS": "badge-pass",
            "HOLD": "badge-hold",
            "FAIL": "badge-fail",
            "FALSE_PASS": "badge-fp",
        }.get(st, "badge-hold")
        reasons = ", ".join(str(r) for r in (c.get("reasons") or []))
        rows_html.append(
            "<tr>"
            f"<td><code>{html.escape(str(c.get('gid', '')))}</code><br>"
            f"<span class='meta'>{html.escape(str(c.get('doc', '')))} p.{html.escape(str(c.get('page', '')))} "
            f"{html.escape(str(c.get('clause', '')))}</span></td>"
            f"<td><span class='badge {badge_cls}'>{html.escape(st)}</span><br>"
            f"<span class='meta'>{html.escape(str(c.get('tier', '')))} / "
            f"{html.escape(str(c.get('r_status', '')))}</span></td>"
            f"<td>{html.escape(str(c.get('expected_summary', '')))}</td>"
            f"<td>{html.escape(str(c.get('actual_summary', '')))}</td>"
            f"<td><blockquote>{html.escape(str(c.get('quote', '')))}</blockquote>"
            f"<div class='reasons'>{html.escape(reasons)}</div></td>"
            "</tr>"
        )
    doc = (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>{html.escape(title)}</title>"
        "<style>"
        "body{font-family:system-ui,sans-serif;margin:24px;background:#0f172a;color:#e2e8f0}"
        "h1{margin:0 0 8px} .summary{display:flex;gap:16px;margin-bottom:18px;font-size:14px}"
        ".card{background:#1e293b;padding:10px 14px;border-radius:8px;border:1px solid #334155}"
        "table{width:100%;border-collapse:collapse;background:#1e293b;font-size:13px}"
        "th,td{border:1px solid #334155;padding:10px;vertical-align:top;text-align:left}"
        "th{background:#0b1220;color:#93c5fd}"
        ".badge{display:inline-block;padding:2px 8px;border-radius:12px;font-weight:600;font-size:11px}"
        ".badge-pass{background:#14532d;color:#86efac} .badge-hold{background:#78350f;color:#fde68a}"
        ".badge-fail{background:#7f1d1d;color:#fca5a5} .badge-fp{background:#dc2626;color:#fff}"
        ".meta,.reasons{color:#94a3b8;font-size:12px;margin-top:4px}"
        "blockquote{margin:0;padding:6px 8px;background:#0f172a;border-left:3px solid #38bdf8;white-space:pre-wrap}"
        "</style></head><body>"
        f"<h1>{html.escape(title)}</h1>"
        "<div class='summary'>"
        f"<div class='card'>Total: <b>{counts['total']}</b></div>"
        f"<div class='card'>Pass: <b>{counts['pass']}</b></div>"
        f"<div class='card'>Hold: <b>{counts['hold']}</b></div>"
        f"<div class='card'>Fail: <b>{counts['fail']}</b></div>"
        f"<div class='card'>False Passes: <b>{counts['false_pass']}</b></div>"
        "</div>"
        "<table><thead><tr><th>Record</th><th>Status / Tier</th><th>Expected</th><th>Actual</th>"
        "<th>Source Quote &amp; Guard Reasons</th></tr></thead><tbody>"
        + "".join(rows_html)
        + "</tbody></table></body></html>"
    )
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(doc, encoding="utf-8")
    return doc
