"""V3 7.3 preflight on the real development documents (docs/samples): streaming hash, resource guard, page classes,
certificate flag and the bijective page subset. Offline: no parser run, no model call."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from dps.pipeline import preflight as pf

SAMPLES = Path(__file__).resolve().parents[2] / "docs" / "samples"
MANIFEST = (
    {d["file"]: d for d in json.loads((SAMPLES / "manifest.json").read_text(encoding="utf-8"))["documents"]}
    if (SAMPLES / "manifest.json").is_file()
    else {}
)
AED = SAMPLES / "onboarding" / "ae_aed440m_term_facility.pdf"  # 151 digital pages, 2.4 MB
WB = SAMPLES / "onboarding" / "lk_wb_loan_9085_covid.pdf"  # 16 digital pages
SCAN = SAMPLES / "onboarding" / "lk_first_capital_trust_deed_2026.pdf"  # 21 pages, scanned
SOUTHERN = SAMPLES / "monitoring-certificate" / "uk_southern_water_compliance_sep2024.pdf"  # 21 pages, certificate
NO_BOND = SAMPLES / "monitoring-certificate" / "no_bond_covenant_calculations_jun2025.pdf"
NATWEST = SAMPLES / "onboarding" / "natwest_property_investment.docx"
_NEED_SAMPLES = pytest.mark.skipif(
    not (SAMPLES / "manifest.json").is_file()
    or not all(p.is_file() for p in (AED, WB, SCAN, SOUTHERN, NO_BOND, NATWEST)),
    reason="docs/samples/ not present",
)


@pytest.fixture(autouse=True)
def _no_limits(monkeypatch):
    for k in ("DPS_ALLOWED_INPUT_ROOTS", "DPS_MAX_FILE_BYTES", "DPS_MAX_PAGES", "DPS_SUBSET_SCAN_ENABLED"):
        monkeypatch.delenv(k, raising=False)


# ---------- streaming SHA-256 ----------


@pytest.mark.parametrize("rel", sorted(r for r in MANIFEST if (SAMPLES / r).is_file()))  # two are not in git
def test_sha256_file_matches_the_manifest(rel):
    assert pf.sha256_file(SAMPLES / rel) == MANIFEST[rel]["sha256"]


@_NEED_SAMPLES
def test_sha256_file_streams_in_64k_chunks(monkeypatch):
    """The 11 MB scan is read in 64 KiB pieces, never whole, and hashes like read_bytes did."""
    sizes = []
    real_open = open

    class Spy:
        def __init__(self, f):
            self.f = f

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.f.close()

        def read(self, n=-1):
            sizes.append(n)
            return self.f.read(n)

    monkeypatch.setattr("builtins.open", lambda p, m="r", *a, **k: Spy(real_open(p, m, *a, **k)))
    got = pf.sha256_file(SCAN)
    monkeypatch.undo()
    assert got == hashlib.sha256(SCAN.read_bytes()).hexdigest()
    assert set(sizes) == {64 * 1024} and len(sizes) > 100


# ---------- resource guard ----------


def _refused(path, code):
    with pytest.raises(pf.PreflightError) as e:
        pf.check_input(path)
    assert e.value.code == code
    msg = e.value.user_message
    assert "\n" not in msg and "\\" not in msg and "/" not in msg  # one line, no path
    return msg


@_NEED_SAMPLES
def test_guard_passes_real_documents_with_no_limits_set():
    for p in (AED, SCAN, NATWEST):
        pf.check_input(p)


@_NEED_SAMPLES
def test_guard_allowed_roots(monkeypatch):
    monkeypatch.setenv("DPS_ALLOWED_INPUT_ROOTS", str(SAMPLES / "onboarding"))
    pf.check_input(WB)
    _refused(SOUTHERN, "INPUT_OUTSIDE_ROOTS")
    # a ".." path that starts inside the root and resolves outside it
    _refused(SAMPLES / "onboarding" / ".." / "monitoring-certificate" / SOUTHERN.name, "INPUT_OUTSIDE_ROOTS")
    import os

    monkeypatch.setenv(
        "DPS_ALLOWED_INPUT_ROOTS",
        os.pathsep.join([str(SAMPLES / "amendment"), str(SAMPLES / "monitoring-certificate")]),
    )
    pf.check_input(SOUTHERN)
    _refused(WB, "INPUT_OUTSIDE_ROOTS")


@_NEED_SAMPLES
def test_guard_size_limit(monkeypatch):
    assert pf.MAX_FILE_BYTES == 150 * 1024 * 1024
    monkeypatch.setenv("DPS_MAX_FILE_BYTES", str(2 * 1024 * 1024))
    pf.check_input(WB)  # 0.46 MB
    assert "2 MB" in _refused(AED, "FILE_TOO_LARGE")  # 2.4 MB


@_NEED_SAMPLES
def test_guard_page_limit(monkeypatch):
    assert pf.MAX_PAGES == 1500
    monkeypatch.setenv("DPS_MAX_PAGES", "100")
    pf.check_input(WB)  # 16 pages
    _refused(AED, "TOO_MANY_PAGES")  # 151 pages
    pf.check_input(NATWEST)  # no page count before the parse: never refused on pages


def test_guard_empty_and_corrupt_files(tmp_path):
    empty = tmp_path / "empty.pdf"
    empty.write_bytes(b"")
    _refused(empty, "FILE_EMPTY")
    cut = tmp_path / "cut.pdf"
    cut.write_bytes(b"%PDF-1.7\n1 0 obj\n<<")  # a truncated PDF header, nothing else
    _refused(cut, "PDF_UNREADABLE")


@_NEED_SAMPLES
def test_bridge_turns_a_refused_file_into_fail(monkeypatch):
    """bridge._prepare: the guard runs before the hash; the user gets the one-line message, no path."""
    from dps.cts import bridge

    monkeypatch.setenv("DPS_MAX_PAGES", "100")
    job = {"type_of_job": "ONBOARDING", "document_location": str(AED), "job_id": "j", "doc_id": "d"}
    with pytest.raises(bridge.Fail) as e:
        bridge._prepare(None, None, job, None)
    assert str(e.value) == "the document has more than 100 pages; please split it"


# ---------- inspect ----------


@_NEED_SAMPLES
def test_inspect_digital_agreement():
    r = pf.inspect(AED)
    assert (r.kind, r.page_count, r.certificate) == ("pdf", 151, False)
    assert set(r.page_class) == set(range(1, 152)) and set(r.page_class.values()) == {pf.DIGITAL}


@_NEED_SAMPLES
def test_inspect_scanned_trust_deed():
    """First Capital trust deed: page images with no text layer. Page 1 carries a text layer over its image."""
    r = pf.inspect(SCAN)
    assert r.page_count == 21
    assert all(r.page_class[n] == pf.SCANNED_IMAGE for n in range(2, 22))
    assert r.page_class[1] == pf.MIXED


@_NEED_SAMPLES
def test_inspect_certificate_flag():
    assert pf.inspect(SOUTHERN).certificate is True
    assert pf.inspect(NO_BOND).certificate is True
    assert pf.inspect(WB).certificate is False


@_NEED_SAMPLES
def test_inspect_native_and_unsupported(tmp_path):
    assert pf.inspect(NATWEST) == pf.Preflight("docx", None)
    odd = tmp_path / "x.txt"
    odd.write_text("x")
    with pytest.raises(pf.PreflightError) as e:
        pf.inspect(odd)
    assert e.value.code == "UNSUPPORTED_TYPE"


def test_classify_page_thresholds():
    assert pf.classify_page(0, 0.9) == pf.SCANNED_IMAGE
    assert pf.classify_page(39, 0.36) == pf.SCANNED_IMAGE
    assert pf.classify_page(40, 0.36) == pf.MIXED
    assert pf.classify_page(0, 0.35) == pf.DIGITAL  # a blank or vector page: nothing to OCR
    assert pf.classify_page(2000, 0.1) == pf.DIGITAL


# ---------- bijective subset ----------


@_NEED_SAMPLES
def test_subset_of_a_digital_certificate_maps_back(tmp_path):
    s = pf.build_subset(SOUTHERN, [7, 1, 3], tmp_path / "sub.pdf")
    assert s.page_map == {1: 7, 2: 1, 3: 3} and set(s.page_digest) == {1, 3, 7}
    assert pf.page_texts(s.path)[1] == pf.page_texts(SOUTHERN, [7])[7]
    assert pf.verify_subset(s, pf.page_texts(s.path)) is True


@_NEED_SAMPLES
def test_subset_rejects_tampering(tmp_path):
    s = pf.build_subset(SOUTHERN, [7, 1, 3], tmp_path / "sub.pdf")
    texts = pf.page_texts(s.path)
    forged = pf.Subset(s.path, s.page_map, {**s.page_digest, 1: "0" * 64})
    assert pf.verify_subset(forged, texts) is False
    assert pf.verify_subset(s, {1: texts[2], 2: texts[1], 3: texts[3]}) is False  # pages read in another order
    assert pf.verify_subset(s, {1: texts[1], 2: texts[2]}) is False  # a page missing
    assert pf.verify_subset(pf.Subset(s.path, {1: 7, 2: 7, 3: 3}, s.page_digest), texts) is False  # not one to one
    other = pf.build_subset(SOUTHERN, [1, 7, 3], tmp_path / "other.pdf")  # the wrong file under the same map
    assert pf.verify_subset(pf.Subset(other.path, s.page_map, s.page_digest), pf.page_texts(other.path)) is False


@_NEED_SAMPLES
def test_subset_of_scanned_pages_uses_the_render(tmp_path):
    """Scanned pages have no text: two of them would share one text digest. The render tells them apart."""
    s = pf.build_subset(SCAN, [4, 2], tmp_path / "sub.pdf")
    texts = pf.page_texts(s.path)
    assert not "".join(texts.values()).strip()
    assert len(set(s.page_digest.values())) == 2
    assert pf.verify_subset(s, texts) is True
    swapped = pf.build_subset(SCAN, [2, 4], tmp_path / "swapped.pdf")
    assert pf.verify_subset(pf.Subset(swapped.path, s.page_map, s.page_digest), texts) is False


@_NEED_SAMPLES
def test_subset_pages_must_be_distinct_and_in_range(tmp_path):
    for bad in ([], [1, 1], [0], [22]):
        with pytest.raises(ValueError):
            pf.build_subset(SOUTHERN, bad, tmp_path / "x.pdf")


def test_subset_flag_defaults_off(monkeypatch):
    assert pf.subset_enabled() is False
    monkeypatch.setenv("DPS_SUBSET_SCAN_ENABLED", "true")
    assert pf.subset_enabled() is True
