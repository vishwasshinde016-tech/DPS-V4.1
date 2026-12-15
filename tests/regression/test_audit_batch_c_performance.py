"""Unit and regression tests for audit Batch C performance & token fixes (P-01..P-06, §6.8)."""

from __future__ import annotations

import io
import json
from types import SimpleNamespace

import httpx
from PIL import Image

from dps.cts import bridge
from dps.export import wire
from dps.extraction import extractor, fast_pass
from dps.parsing import redline, structure, vision
from dps.pipeline import run_agreement, run_scanned
from dps.service import worker


def test_p01_p02_ocr_text_first_lazy_render_cap_and_skip(tmp_path, monkeypatch) -> None:
    """P-01/P-02: clean OCR prose goes via _text_call (0 vision images), stamp/signature pages skip OCR/vision,
    and vision renders lazily only for low-conf or tabular pages under DPS_MAX_VISION_IMAGES."""
    assert run_scanned.is_skippable_scan_page("INDIA NON JUDICIAL\ne-Stamp Certificate No. IN-DL12345")
    assert not run_scanned.is_skippable_scan_page("INDIA NON JUDICIAL\nThe Borrower shall maintain DSCR >= 1.25x")

    prose = " ".join(
        ["The Borrower shall furnish audited financial statements within 120 days of financial year end."] * 3
    )
    assert not run_scanned.needs_vision(prose, conf=0.95)
    assert run_scanned.needs_vision(prose, conf=0.65)
    assert run_scanned.needs_vision("EBITDA Ratio | 2.50x 3.00x\nDebt | 100m 200m\nCover | 1.50x 1.25x", conf=0.95)

    pdf_p = tmp_path / "scan_mix.pdf"
    pdf_p.write_bytes(b"%PDF-1.4\n%test")
    pgs = [
        fast_pass.Page(1, prose, len(prose), True, "SCANNED", "NO_TEXT"),
        fast_pass.Page(2, "EBITDA 2.50x 3.00x\nDebt 100m 200m", 40, True, "SCANNED", "NO_TEXT"),
        fast_pass.Page(3, "INDIA NON JUDICIAL e-Stamp Certificate No. 99", 44, True, "DIGITAL", "TEXT_SUSPECT"),
    ]
    monkeypatch.setattr(fast_pass, "read", lambda _p: pgs)
    ocr_called: list[int] = []

    def fake_ocr(args):
        p = args[1]
        ocr_called.append(p)
        if p == 1:
            return p, prose, 0.01, None, 0
        return p, "Leverage Ratio 2.50x 3.00x EBITDA 100m 200m Cover 1.50x 1.25x " + prose, 0.01, None, 0

    rendered_pages: list[int] = []

    def fake_render(_pdf, grp):
        rendered_pages.extend(grp)
        return {p: b"jpeg" for p in grp}

    monkeypatch.setattr(run_scanned, "ocr_task", fake_ocr)
    monkeypatch.setattr(
        run_scanned,
        "ProcessPoolExecutor",
        lambda max_workers=2, **_kw: run_scanned.ThreadPoolExecutor(max_workers=max_workers),
    )
    monkeypatch.setattr(vision, "render", fake_render)
    monkeypatch.setattr(vision, "ocr_cache_get", lambda _s, _p: {"conf": 0.96})
    monkeypatch.setenv("DPS_MAX_VISION_IMAGES", "1")
    monkeypatch.setenv("AZURE_API_BASE", "https://example.invalid")
    monkeypatch.setenv("AZURE_API_KEY", "k")
    monkeypatch.setenv("AZURE_DEPLOYMENT", "d")
    monkeypatch.setenv("AZURE_API_VERSION", "v")
    monkeypatch.setattr(
        run_scanned, "_text_call", lambda _c, txt: ("text", {"items": []}, {"usage": {"prompt_tokens": 10}})
    )
    monkeypatch.setattr(
        run_scanned,
        "_vision_call",
        lambda _c, rd, grp, _sys, _imgs: (rd, {"items": []}, {"usage": {"prompt_tokens": 20}}),
    )
    out_dir = tmp_path / "out"
    run_scanned.main(str(pdf_p), str(out_dir))
    summary = json.loads((out_dir / "run_summary.json").read_text(encoding="utf-8"))
    # Page 3 (digital TEXT_SUSPECT stamp page) skipped OCR completely (P-02)
    assert 3 not in ocr_called
    # Page 1 went via OCR text (0 images), only page 2 rendered lazily and capped at 1 image (P-01)
    assert 1 in summary["pages_sent_as_ocr_text"]
    assert rendered_pages == [2]
    assert summary["vision_images_sent"] == 1


def test_p03_redline_scale_and_parallel_bands(tmp_path, monkeypatch) -> None:
    """P-03: redline READ_SCALE is 1.3 and read_marks supports pre-rendered images cleanly across multiple bands."""
    assert redline.READ_SCALE == 1.3
    im = Image.new("RGB", (200, 260), (255, 255, 255))
    # Paint one red stripe at top (y=20..30) and one blue stripe lower (y=180..190)
    for y in range(20, 32):
        for x in range(20, 60):
            im.putpixel((x, y), (220, 20, 20))
    for y in range(180, 192):
        for x in range(20, 60):
            im.putpixel((x, y), (20, 40, 220))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    monkeypatch.setattr(vision, "_get_engine", lambda: object())
    monkeypatch.setattr(
        vision,
        "ocr_pil_oriented",
        lambda _eng, crop: (
            ["oldText" if crop.size[1] < 90 else "newText"],
            [[[20, 20], [58, 20], [58, 30], [20, 30]]],
            [0.95],
            0,
        ),
    )
    marks = redline.read_marks(tmp_path / "dummy.pdf", rendered={4: buf.getvalue()})
    assert len(marks) == 2
    assert marks[0]["page"] == 4 and marks[0]["box"][1] < marks[1]["box"][1]


def test_s68_pack_effort_max_tokens_dedupe_and_reasoning_fallback(tmp_path, monkeypatch) -> None:
    """§6.8: lower reasoning_effort & tight max_tokens on packs; residual keeps None; duplicate normalized sentences
    pruned while G1 holds; AzureClient strips reasoning_effort on 400 rejection."""
    calls: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        calls.append(body)
        if "reasoning_effort" in body:
            return httpx.Response(400, json={"error": {"message": "Unsupported parameter: 'reasoning_effort'"}})
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"i":[],"n":[[0,"X"]]}'}, "finish_reason": "stop"}],
                "usage": {},
            },
        )

    monkeypatch.setattr(extractor, "_REASONING_REJECTED", False)
    client = extractor.AzureClient(
        {
            "AZURE_API_BASE": "https://example.invalid",
            "AZURE_API_KEY": "k",
            "AZURE_DEPLOYMENT": "d",
            "AZURE_API_VERSION": "v",
        },
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    s0 = SimpleNamespace(
        sid="P001-S001",
        page=1,
        text="Condition precedent to drawdown delivery.",
        clause_id="1.1",
        region="BODY",
        nums=[],
    )
    wp = wire.WirePack("compact_tuple", "H\n", ["P001-S001"], {"P001-S001": s0}, effort="low", max_tokens=1100)
    out, _ = extractor.call_wire(client, wp)
    assert calls[0]["reasoning_effort"] == "low" and calls[0]["max_completion_tokens"] == 1100
    assert "reasoning_effort" not in calls[1]
    assert extractor._REASONING_REJECTED is True
    assert out["not_obligations"] == [{"sid": "P001-S001", "reason": "NOT_AN_OBLIGATION"}]

    # Repeated normalized non-numeric sentence deduplicated cleanly in run_agreement
    dup_line = "The Borrower shall execute any further assurance document required by the Lender."
    pgs = [
        fast_pass.Page(
            1,
            f"1.1 General. {dup_line}\n1.2 Repeat. {dup_line}\n",
            220,
            False,
            "DIGITAL",
            "TEXT_OK",
        )
    ]
    monkeypatch.setattr(fast_pass, "read", lambda _p: pgs)
    monkeypatch.setattr(structure, "edge_lines", lambda _p: {})
    seen_packs: list = []

    def fake_send(prompts):
        for v in prompts.values():
            seen_packs.append(v)
        return {
            pid: ({"items": [], "not_obligations": [{"sid": s, "reason": "X"} for s in v.sids]}, {"usage": {}})
            for pid, v in prompts.items()
        }

    monkeypatch.setattr(
        run_agreement, "_clients", lambda: (SimpleNamespace(deployment="d", provenance=lambda: {}), fake_send)
    )
    monkeypatch.setenv("DPS_EFFORT_PACKS", "low")
    out_full = tmp_path / "full"
    pdf_f = tmp_path / "a.pdf"
    pdf_f.write_bytes(b"%PDF-1.4\n%x")
    run_agreement.main(str(pdf_f), str(out_full))
    full_summary = json.loads((out_full / "run_summary.json").read_text(encoding="utf-8"))
    assert full_summary["g1"]["pass"] is True
    assert any(v.startswith("DUPLICATE_OF:") for v in full_summary["pruned_regions"].values())
    assert seen_packs and seen_packs[0].effort == "low" and seen_packs[0].max_tokens < extractor.WIRE_MAX_TOKENS


def test_p06_dynamic_bulk_slots() -> None:
    """P-06: dynamic slot reservation frees reserved slot for bulk when idle_s >= hold_s."""
    assert not bridge.slot_may_take_bulk(4, 3, reserved=1)
    assert not bridge.slot_may_take_bulk(4, 3, reserved=1, idle_s=10.0, hold_s=30.0)
    assert bridge.slot_may_take_bulk(4, 3, reserved=1, idle_s=35.0, hold_s=30.0)


def test_p04_amendment_targeted_section_subset(tmp_path, monkeypatch) -> None:
    """P-04 / §6.8: >12p amendment with detected section ops runs extraction only on targeted pages and remaps pages."""
    from dps.rules import reconcile

    pdf_p = tmp_path / "mufg_restated.pdf"
    pdf_p.write_bytes(b"%PDF-1.4\n%test")
    pgs = [fast_pass.Page(i, f"Page {i} boilerplate.", 30, False, "DIGITAL", "TEXT_OK") for i in range(1, 21)]
    pgs[14] = fast_pass.Page(
        15,
        "Clause 21.2 of the Facility Agreement is hereby amended to read as follows: Leverage Ratio <= 3.0x.",
        95,
        False,
        "DIGITAL",
        "TEXT_OK",
    )
    monkeypatch.setattr(fast_pass, "read", lambda _p, last=None: pgs[:last] if last else pgs)
    monkeypatch.setattr(
        worker, "_preflight", lambda *_a: {"hits": [], "inspected": [], "ocr_pages": [], "seconds": 0.0}
    )
    seen_paths: list[str] = []

    def fake_subset(_src, keep, dst):
        dst.write_bytes(b"%PDF-1.4\n%sub")
        return dst

    monkeypatch.setattr(reconcile, "subset_pdf", fake_subset)

    def fake_onboarding(_eng, _job, d, _out):
        seen_paths.append(str(d["path"]))
        return (
            [{"kind": "FINANCIAL", "clause": "21.2", "page": 5, "pages": [5], "summary": "Leverage"}],
            {"complete": True},
        )

    monkeypatch.setattr(worker, "_run_onboarding", fake_onboarding)
    items, summary = worker._run_amendment(
        None,
        {"id": "j1"},
        {"path": str(pdf_p), "mode": None},
        tmp_path / "out",
    )
    assert seen_paths and seen_paths[0].endswith("amendment_subset.pdf")
    assert "amendment_subset_pages" in summary and 15 in summary["amendment_subset_pages"]
    # Subset page 5 mapped back to original page
    assert any(it.get("page") == summary["amendment_subset_pages"][4] for it in items)
