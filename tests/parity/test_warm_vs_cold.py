"""Layer 5 parity: the warm daemon writes the same udr.v2 parse run as the cold `ctsdps parse` process.

Real documents from docs/samples: two digital PDFs and the first two pages of a scanned trust deed (OCR). Every
file of the run folder is compared after removing what differs between any two runs of the parser: the run id,
its creation time, and timings (every key with "seconds" in its name, and the partition checksums and sizes that
cover the timed unit records). Units and tables are compared record by record.
"""

import json
from pathlib import Path

import pytest

from dps.parsing import parser_pool
from dps.rules import reconcile

SAMPLES = Path(__file__).resolve().parents[2] / "docs" / "samples"
DIGITAL = [
    SAMPLES / "monitoring-certificate" / "no_bond_covenant_calculations_jun2025.pdf",  # 2 pages, tables
    SAMPLES / "amendment" / "us_select_comfort_waiver_2009a.pdf",  # 8 pages
]
SCANNED = SAMPLES / "onboarding" / "lk_first_capital_trust_deed_2026.pdf"  # image-only pages: OCR flow
pytestmark = pytest.mark.skipif(
    not all(p.is_file() for p in (*DIGITAL, SCANNED)),
    reason="docs/samples/ not present",
)


def _drop_timings(x):
    if isinstance(x, dict):
        return {k: _drop_timings(v) for k, v in x.items() if "seconds" not in k}
    if isinstance(x, list):
        return [_drop_timings(v) for v in x]
    return x


def snapshot(folder: Path) -> dict:
    from ctsdps.udr.store import ParseRunReader

    r = ParseRunReader(folder)
    man = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    for k in ("parse_run_id", "created_at"):
        man.pop(k)
    for part in man["content_partitions"]:
        part.pop("sha256"), part.pop("uncompressed_bytes")  # cover the unit records, which carry OCR timings
    return {
        "files": sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()),
        "manifest": man,
        "units": _drop_timings([u.model_dump() for u in r.iter_units()]),
        "tables": [t.model_dump() for t in r.iter_tables()],
        "quality": _drop_timings(json.loads((folder / "quality-report.json").read_text(encoding="utf-8"))),
        "provenance": _drop_timings(json.loads((folder / "provenance.json").read_text(encoding="utf-8"))),
        "indexes": [(folder / "indexes" / n).read_bytes() for n in ("unit-index.json", "table-index.json")],
    }


@pytest.fixture(scope="module")
def docs(tmp_path_factory):
    scan = reconcile.subset_pdf(str(SCANNED), [1, 2], tmp_path_factory.mktemp("scan") / "trust_deed_p1-2.pdf")
    return [*DIGITAL, scan]


@pytest.fixture(scope="module", autouse=True)
def _stop_pool():
    yield
    parser_pool.shutdown()


def _parse(monkeypatch, daemon: bool, doc: Path, out: Path) -> Path:
    monkeypatch.setenv("DPS_PARSER_DAEMON_ENABLED", "true" if daemon else "false")
    folder, err = reconcile.run_parser(str(doc), "DV-PARITY", out)
    assert err == "" and folder is not None, err
    return folder


def test_warm_vs_cold_ctsdps_parity(docs, tmp_path, monkeypatch):
    for i, doc in enumerate(docs):
        cold = snapshot(_parse(monkeypatch, False, doc, tmp_path / f"cold{i}"))
        warm = snapshot(_parse(monkeypatch, True, doc, tmp_path / f"warm{i}"))
        assert cold["units"], doc.name
        for part in cold:
            assert warm[part] == cold[part], f"{doc.name}: {part} differs between warm and cold"


def test_same_daemon_twice_is_identical(docs, tmp_path, monkeypatch):
    # the warm state a document leaves behind (OCR workers, caches) must not change the next document's output
    pids = set()
    for doc in docs:
        a = snapshot(_parse(monkeypatch, True, doc, tmp_path / "a"))
        b = snapshot(_parse(monkeypatch, True, doc, tmp_path / "b"))
        assert a == b, doc.name
        pids.update(parser_pool.get_pool().pids())
    assert len(pids) == 1  # every parse above was served by the same warm daemon
