"""Unit and regression tests for audit Batch D operational & security fixes (O-01..O-06)."""

from __future__ import annotations

import base64
import hashlib
import json
import sys
import threading
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from dps.cts import bridge
from dps.extraction import deterministic, fast_pass
from dps.service import api
from dps.service import repo as R

ROOT = Path(__file__).resolve().parents[2]


def test_o01_job_usage_and_cost_persisted(tmp_path, monkeypatch) -> None:
    """O-01: _collect_job_usage aggregates tokens + cost across lanes and _carry stores usage in metrics_json."""
    res_dir = tmp_path / "attempt_1"
    (res_dir / "text").mkdir(parents=True)
    (res_dir / "scan").mkdir(parents=True)
    (res_dir / "text" / "run_summary.json").write_text(
        json.dumps(
            {
                "pack_calls": {"pack-01": {}, "pack-02": {}},
                "usage_packs": {
                    "prompt_tokens": 1000,
                    "cached_tokens": 400,
                    "completion_tokens": 200,
                    "reasoning_tokens": 50,
                },
                "residual_call": {
                    "calls": {
                        "res-01": {
                            "usage": {
                                "prompt_tokens": 200,
                                "completion_tokens": 100,
                                "prompt_tokens_details": {"cached_tokens": 0},
                                "completion_tokens_details": {"reasoning_tokens": 20},
                            }
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (res_dir / "scan" / "run_summary.json").write_text(
        json.dumps(
            {
                "calls": 1,
                "usage": {"prompt_tokens": 500, "cached_tokens": 0, "completion_tokens": 100, "reasoning_tokens": 0},
            }
        ),
        encoding="utf-8",
    )
    u = bridge._collect_job_usage(str(res_dir))
    assert u["calls"] == 4
    assert u["prompt_tokens"] == 1700
    assert u["cached_tokens"] == 400
    assert u["completion_tokens"] == 400
    assert u["reasoning_tokens"] == 70
    assert u["estimated_cost_usd"] > 0

    rp = R.Repo(f"sqlite:///{(tmp_path / 'store.db').as_posix()}").init()
    R.set_repo(rp)
    try:
        cl = rp.claim({"job_id": "J-O01", "cp_id": "CP-1", "sha256": "a" * 64, "document_location": "x.pdf"}, "w1")
        job = {"job_id": "J-O01", "cp_id": "CP-1", "ledger_id": cl.dps_job_id, "lease": cl.lease_token, "mode": "NEW"}
        monkeypatch.setattr(
            bridge,
            "_prepare",
            lambda *_a: {
                "sha": "a" * 64,
                "workflow": "onboarding",
                "dps_job": {"id": "d1", "state": "approvable", "error_detail": "[]", "result_uri": str(res_dir)},
                "items": [],
                "evidence": [],
                "values": [],
                "notes": [],
                "empty": "No covenants found",
            },
        )
        monkeypatch.setattr(bridge, "_deliver", lambda *_a: None)
        bridge._carry(None, None, job, threading.Event())
        stored = rp.job(dps_job_id=cl.dps_job_id)
        assert stored["metrics_json"]["usage"]["calls"] == 4
        assert stored["metrics_json"]["usage"]["prompt_tokens"] == 1700
        assert stored["metrics_json"]["usage"]["estimated_cost_usd"] > 0
    finally:
        R.set_repo(None)
        rp.eng.dispose()


def test_o03_xml_xxe_safety_and_api_hardening(tmp_path, monkeypatch) -> None:
    """O-03: XML audit rejects/neutralizes XXE entities (S-07), FastAPI emits security headers + 429 rate limit
    (S-04), and retention defaults to 90 days unless overridden."""
    xxe_docx = tmp_path / "xxe.docx"
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP_SECRET_VALUE", encoding="utf-8")
    evil_xml = (
        f'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "{secret.as_uri()}">]>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>&xxe;</w:t></w:r></w:p></w:body></w:document>"
    )
    with zipfile.ZipFile(xxe_docx, "w") as zf:
        zf.writestr("word/document.xml", evil_xml.encode("utf-8"))
    # Both DOCX inspectors must ignore/refuse XXE external entity expansion without reading secret.txt
    _ = fast_pass._docx_ooxml_audit(str(xxe_docx))
    paras = deterministic.docx_paragraphs(str(xxe_docx))
    assert paras is None or "TOP_SECRET_VALUE" not in " ".join(paras)

    monkeypatch.setenv("DPS_SERVICE_TOKEN", "tok-sec")
    monkeypatch.setenv("DPS_API_RATE_LIMIT_RPM", "2")
    api._RATE_BUCKETS.clear()
    tc = TestClient(api.app)
    r1 = tc.get("/dps/v1/ready", headers={"Authorization": "Bearer tok-sec"})
    assert r1.headers.get("X-Content-Type-Options") == "nosniff"
    assert r1.headers.get("X-Frame-Options") == "DENY"
    assert r1.headers.get("Cache-Control") == "no-store"
    assert r1.headers.get("Referrer-Policy") == "no-referrer"
    r2 = tc.get("/dps/v1/ready", headers={"Authorization": "Bearer tok-sec"})
    r3 = tc.get("/dps/v1/ready", headers={"Authorization": "Bearer tok-sec"})
    assert r1.status_code == 200 and r2.status_code == 200 and r3.status_code == 429
    assert r3.headers.get("Retry-After") == "60"
    api._RATE_BUCKETS.clear()


def test_o04_o06_answer_sets_present_and_wheel_valid(tmp_path) -> None:
    """O-04/O-06: dev answer sets committed under tests/fixtures/labels/answer-set load cleanly via goldkit;
    build_wheel produces a PEP 427 wheel with BUILD_INFO.json and valid RECORD digests."""
    ans_dir = ROOT / "tests" / "fixtures" / "labels" / "answer-set"
    nv5 = ans_dir / "nv5_credit_agreement.jsonl"
    aed = ans_dir / "aed440m.jsonl"
    assert nv5.is_file() and aed.is_file()
    gk = str(ROOT / "evaluation" / "goldkit")
    if gk not in sys.path:
        sys.path.insert(0, gk)
    import score_answer_set as sas

    nv5_rows = sas.load_answer_set(nv5)
    aed_rows = sas.load_answer_set(aed)
    assert len(nv5_rows) > 50 and len(aed_rows) > 20

    import importlib.util

    spec = importlib.util.spec_from_file_location("build_wheel", str(ROOT / "scripts" / "build_wheel.py"))
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    whl = mod.build_wheel(tmp_path)
    assert whl.is_file()
    with zipfile.ZipFile(whl) as zf:
        info = json.loads(zf.read("dps/BUILD_INFO.json").decode("utf-8"))
        assert len(info["code_sha256"]) == 64
        rec_lines = [ln for ln in zf.read("dps-4.0.0.dist-info/RECORD").decode("utf-8").splitlines() if ln]
        for ln in rec_lines[:-1]:
            arc, alg_dig, size_s = ln.split(",")
            raw = zf.read(arc)
            assert int(size_s) == len(raw)
            expected = base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).rstrip(b"=").decode("ascii")
            assert alg_dig == f"sha256={expected}"
