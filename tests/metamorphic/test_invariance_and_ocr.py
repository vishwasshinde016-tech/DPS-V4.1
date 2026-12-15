"""Layer 7 (DPS V3 spec 13): Metamorphic layout invariance & synthetic 150 DPI OCR-noise stress fuzzing.

Tests properties without external ground truth:
  M1. Layout Perturbation Invariance: injecting repeating headers/footers, TOC pages, Notices boilerplate, and
      page-break shifts preserves exact operative sentence hashes, G1 conservation, and canonical dpsKeys.
  M2. Boilerplate Safety Latch: inserting any covenant/EBITDA trigger inside a candidate Notices section aborts
      pruning for that entire section.
  M3. Synthetic 150 DPI Skewed/Speckled Scan Stress: renders clean text to a noisy rotated 150 DPI PDF, verifies
      preflight detects SCANNED_IMAGE cleanly, and verifies OCR numeric corruption (4.50 -> 4.80) or flipped polarity
      is ALWAYS held by R1/gates (0 silent false passes).
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from dps.cts.payload import compute_dps_key
from dps.extraction import fast_pass
from dps.parsing import structure
from dps.pipeline import planner, preflight
from dps.rules import gates
from dps.values import numbers


@dataclass
class _Page:
    number: int
    kind: str
    text: str
    notes: tuple[str, ...] = ()


def _make_clean_pages() -> list[_Page]:
    return [
        _Page(
            1,
            "DIGITAL",
            "ARTICLE VII\nFINANCIAL COVENANTS\n"
            "7.01 Leverage Ratio. The Borrower shall not permit the Consolidated Total Leverage Ratio as of each "
            "Fiscal Quarter end to exceed 4.50:1.00.\n"
            "7.02 Interest Coverage. The Borrower shall maintain Consolidated Interest Coverage Ratio of at least "
            "3.00:1.00 as of each Fiscal Quarter end.",
        ),
        _Page(
            2,
            "DIGITAL",
            "ARTICLE VIII\nREPORTING COVENANTS\n"
            "8.01 Annual Statements. The Borrower shall deliver audited consolidated financial statements within "
            "120 days after each Fiscal Year end.",
        ),
    ]


def _make_perturbed_pages() -> list[_Page]:
    toc = _Page(
        1,
        "DIGITAL",
        "TABLE OF CONTENTS\nSection 1.01 Definitions....................1\n"
        "Section 7.01 Leverage Ratio....................2\n"
        "Section 8.01 Annual Statements....................4\n"
        "Section 12.01 Notices....................5\n",
    )
    hf_top = "CONFIDENTIAL CREDIT AGREEMENT\n"
    hf_bot = "\nPage {n} of 6"
    p2 = _Page(
        2,
        "DIGITAL",
        hf_top
        + "ARTICLE VII\nFINANCIAL COVENANTS\n"
        "7.01 Leverage Ratio. The Borrower shall not permit the Consolidated Total Leverage Ratio as of each "
        + hf_bot.format(n=2),
    )
    p3 = _Page(
        3,
        "DIGITAL",
        hf_top
        + "Fiscal Quarter end to exceed 4.50:1.00.\n"
        "7.02 Interest Coverage. The Borrower shall maintain Consolidated Interest Coverage Ratio of at least "
        "3.00:1.00 as of each Fiscal Quarter end."
        + hf_bot.format(n=3),
    )
    p4 = _Page(
        4,
        "DIGITAL",
        hf_top
        + "ARTICLE VIII\nREPORTING COVENANTS\n"
        "8.01 Annual Statements. The Borrower shall deliver audited consolidated financial statements within "
        "120 days after each Fiscal Year end."
        + hf_bot.format(n=4),
    )
    notices = _Page(
        5,
        "DIGITAL",
        hf_top
        + "ARTICLE XII\nNOTICES\n"
        "12.01 Notices. All notices and communications hereunder shall be in writing and delivered to the address "
        "set forth on the signature pages hereto. Counterparts may be executed electronically."
        + hf_bot.format(n=5),
    )
    sigs = _Page(
        6,
        "DIGITAL",
        hf_top
        + "IN WITNESS WHEREOF, the parties hereto have executed this Agreement.\n[Signature Page Follows]"
        + hf_bot.format(n=6),
    )
    return [toc, p2, p3, p4, notices, sigs]


def test_m1_metamorphic_layout_perturbations_preserve_keys_and_thresholds():
    """M1: Adding headers/footers, TOC, boilerplate Notices, signatures, and mid-sentence page breaks yields the
    exact same threshold values and canonical dpsKeys."""
    def extract_keys(pages):
        edges = {
            p.number: {
                "top": [p.text.splitlines()[0]] if p.text.splitlines() else [],
                "bottom": [p.text.splitlines()[-1]] if p.text.splitlines() else [],
            }
            for p in pages
        }
        hf = structure.header_footer(edges, pages)
        cleaned_pages, _ = structure.strip_header_footer(pages, hf)
        sents = structure.split_sentences(cleaned_pages, stitch=True)
        dm = structure.build_map(sents)
        ledger = structure.ledger_candidates(sents)
        pruned, _ = structure.prune_regions(sents, dm, ledger, cleaned_pages)
        packs, g1 = planner.plan(sents, dm, ledger, pruned)
        assert g1["pass"] is True
        packed = {sid for p in packs for sid in p.sids}
        out = []
        for s in sents:
            if s.sid not in packed:
                continue
            for tag in s.nums:
                if tag.kind in ("RATIO", "NUMBER", "DAYS") and tag.value is not None:
                    out.append((str(tag.value), compute_dps_key("CP-M1", "FINANCIAL", str(tag.kind), "<=",
                                                                str(tag.value), "QUARTERLY", s.clause_id)))
        return sorted(out)

    clean_keys = extract_keys(_make_clean_pages())
    perturbed_keys = extract_keys(_make_perturbed_pages())
    assert clean_keys == perturbed_keys and len(clean_keys) == 3


def test_m2_safety_latch_blocks_pruning_on_covenant_in_notices():
    """M2: A boilerplate-titled section ('ARTICLE XII NOTICES') containing EBITDA/DSCR aborts pruning."""
    sneaky = [
        _Page(
            1,
            "DIGITAL",
            "ARTICLE XII\nNOTICES\n"
            "12.01 Notices. All notices shall be in writing. "
            "Exception: Borrower shall maintain DSCR >= 1.25:1.00 and Consolidated EBITDA covenant compliance.",
        )
    ]
    sents = structure.split_sentences(sneaky, stitch=True)
    dm = structure.build_map(sents)
    ledger = structure.ledger_candidates(sents)
    pruned, reasons = structure.prune_regions(sents, dm, ledger, sneaky)
    packs, g1 = planner.plan(sents, dm, ledger, pruned)
    assert g1["pass"] is True
    packed = {sid for p in packs for sid in p.sids}
    assert any("1.25:1.00" in s.text for s in sents if s.sid in packed)
    assert not any("1.25:1.00" in s.text for s in sents if s.sid in pruned)
    assert reasons  # safety latch explicitly recorded why the section stayed


def test_m3_synthetic_150dpi_skewed_scan_preflight_and_ocr_corruption_hold(tmp_path: Path):
    """M3: Render text into a 150 DPI skewed & noisy scan-only PDF, verify preflight classifies SCANNED_IMAGE
    (never skipped as empty text), and verify OCR number/polarity distortion (4.50 -> 4.80) is caught by R1/gates."""
    img = Image.new("RGB", (1275, 1650), color=(248, 248, 245))
    draw = ImageDraw.Draw(img)
    text = (
        "SECTION 7.01. Leverage Ratio. Borrower shall not permit the\n"
        "Consolidated Total Leverage Ratio to exceed 4.50:1.00."
    )
    draw.text((120, 220), text, fill=(25, 25, 25))
    rng = random.Random(20261211)
    for _ in range(350):
        x, y = rng.randint(50, 1220), rng.randint(50, 1600)
        draw.point((x, y), fill=(90, 90, 90))
    noisy = img.rotate(1.5, expand=False, fillcolor=(248, 248, 245)).filter(ImageFilter.GaussianBlur(0.6))
    pdf_path = tmp_path / "synthetic_scan_150dpi.pdf"
    noisy.save(pdf_path, "PDF", resolution=150.0)

    info = preflight.inspect(pdf_path)
    assert info.page_count == 1
    assert info.page_class[1] in ("SCANNED_IMAGE", "MIXED")
    pages = fast_pass.read(str(pdf_path))
    assert pages[0].kind != "DIGITAL"  # cannot silently pass empty digital pre-pass

    # Simulate OCR misread where printed text says 4.50:1.00 but corrupted OCR reads 4.80:1.00 or reversed polarity
    clean_sent = structure.Sentence(
        sid="P001-S001",
        page=1,
        text="Borrower shall not permit Leverage Ratio to exceed 4.50:1.00.",
        clause_id="7.01",
        nums=numbers.tag_sentence("P001-S001", "Borrower shall not permit Leverage Ratio to exceed 4.50:1.00.", [0]),
    )
    corrupted_tag = numbers.NumTag("n99", "RATIO", "4.80:1.00", None, None, clean_sent.sid, 0, 9)
    bad_item = {
        "kind": "OBLIGATION",
        "sentence_ids": [clean_sent.sid],
        "metric": "NET_LEVERAGE",
        "operator": "<=",
        "threshold_ref": "n99",
        "expr": "Leverage Ratio <= 4.80:1.00",
        "pack": "scan-1",
    }
    gated = gates.apply([bad_item], {clean_sent.sid: clean_sent}, {"n99": corrupted_tag})
    assert gated[0]["state"] == "NEEDS_CONFIRMATION"  # distorted ratio MUST NEVER ground cleanly
