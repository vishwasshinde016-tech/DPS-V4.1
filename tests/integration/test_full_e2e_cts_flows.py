"""Full end-to-end CTS integration verification across all 4 workflows, single-table access, Auth, View API,
ERROR handling, and setup/env helpers (offline deterministic fakes for LLM & CTS HTTP gateway)."""

from __future__ import annotations

import json
import os
import threading
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from dps import config as dps_env
from dps.cts import bridge, payload
from dps.extraction import extractor
from dps.service import api as dps_api
from dps.service import repo as repo_mod
from scripts import check_deploy

fake_cts = pytest.importorskip("fake_cts_api.fake_cts")


def _sample_fact(fid: str, kind: str = "obligation", clause: str = "7.01", num: float | None = 3.75,
                 extra: str | None = None, as_of: str | None = None, metric: str = "NET_LEVERAGE") -> dict:
    return {
        "id": fid,
        "fact_kind": kind,
        "category": "financial" if kind != "observation" else "financial",
        "metric_code": metric,
        "operator": "<=" if num is not None and kind != "observation" else None,
        "num_value": num,
        "reasons_json": "[]",
        "clause": clause,
        "quote": "The Consolidated Leverage Ratio shall not exceed 3.75:1.00.",
        "str_value": extra,
        "item_key": f"k-{fid}",
        "effective_from": None,
        "effective_to": None,
        "currency": None,
        "frequency": "quarterly",
        "state": "grounded",
        "page_no": 12,
        "bbox": "[72.0, 100.0, 520.0, 125.0]",
        "as_of_date": as_of,
        "scale": None,
    }


def _drop_upload_table(db_path: Path) -> None:
    """Simulate a restrictive CTS MySQL grant where ONLY cov_document_job is accessible (no cov_document_upload)."""
    with create_engine(f"sqlite:///{db_path.as_posix()}", future=True).begin() as c:
        c.execute(text("PRAGMA foreign_keys=OFF"))
        c.execute(text("DROP TABLE IF EXISTS cov_document_upload"))


def test_e2e_single_table_grant_all_flows_auth_view_and_error(tmp_path, monkeypatch):
    monkeypatch.setenv("DPS_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setenv("DPS_SERVICE_TOKEN", "view-secret-token")
    monkeypatch.setenv("CTS_PROPOSED_APIS", "1")
    monkeypatch.setenv("DPS_ENABLE_OKF_EXPORT", "true")
    repo_mod.set_repo(repo_mod.Repo(f"sqlite:///{(tmp_path / 'dps_store.db').as_posix()}").init())

    cts_db = tmp_path / "cts.db"
    srv, base = fake_cts.serve(cts_db, "unused-fixed-tok", user="superadmin", password="admin123")
    try:
        # Prepare 4 realistic valid files (ONBOARDING, AMENDMENT, MONITORING cert, MONITORING financials CSV)
        from PIL import Image

        pdf_doc = tmp_path / "agreement.pdf"
        Image.new("RGB", (612, 792), "white").save(pdf_doc, "PDF")
        csv_doc = tmp_path / "financials.csv"
        csv_doc.write_text("Metric,Value,AsOf\nNET_LEVERAGE,3.10,2026-09-30\n", encoding="utf-8")

        did1 = fake_cts.add_document(cts_db, pdf_doc, "CP-1001")
        did2 = fake_cts.add_document(cts_db, pdf_doc, "CP-1001")
        did3 = fake_cts.add_document(cts_db, pdf_doc, "CP-1001")
        did4 = fake_cts.add_document(cts_db, csv_doc, "CP-1001")
        did_bad = fake_cts.add_document(cts_db, tmp_path / "missing_file.png" if False else pdf_doc, "CP-1001")

        # Insert 4 workflow jobs + 1 bad-extension job to verify ERROR populates error_message cleanly
        bad_file = tmp_path / "scan.bmp"
        bad_file.write_bytes(b"BM")
        with create_engine(f"sqlite:///{cts_db.as_posix()}", future=True).begin() as c:
            c.execute(
                text(
                    "INSERT INTO cov_document_job "
                    "(job_id, doc_id, document_location, cp_id, status, type_of_job, created_at, updated_at) "
                    "VALUES (:j, :d, :loc, 'CP-1001', 'PENDING', 'ONBOARDING', "
                    "'2026-12-11 00:00:01', '2026-12-11 00:00:01')"
                ),
                {"j": "job-bad-ext", "d": did_bad, "loc": str(bad_file)},
            )
        j_onb = fake_cts.add_job(cts_db, did1, "CP-1001", "ONBOARDING")
        j_amd = fake_cts.add_job(cts_db, did2, "CP-1001", "AMENDMENT")
        j_cert = fake_cts.add_job(cts_db, did3, "CP-1001", "MONITORING")
        j_fin = fake_cts.add_job(cts_db, did4, "CP-1001", "ASSESSMENT")

        # Drop cov_document_upload to prove single-table grant on cov_document_job only!
        _drop_upload_table(cts_db)

        # Mock run_engine + workflow_of across the 4 workflows while keeping real preflight, bridge, DB, HTTP, View API
        def fake_workflow(job, path):
            wf = bridge.TYPES[job["type_of_job"].strip().lower()]
            if wf == "monitoring":
                return "financials" if path.suffix.lower() == ".csv" else "certificate"
            return wf

        def fake_run_engine(job, workflow, path, sha256, lost):
            dps_job = {"id": str(uuid.uuid4()), "state": "approvable", "stage": "reconciled", "error_detail": "[]"}
            if workflow == "onboarding":
                facts = [_sample_fact("f-onb")]
            elif workflow == "amendment":
                facts = [
                    _sample_fact(
                        "f-amd",
                        kind="change",
                        num=3.50,
                        extra=json.dumps({"op": "THRESHOLD", "metric": "NET_LEVERAGE"}),
                    )
                ]
            elif workflow == "certificate":
                facts = [_sample_fact("f-cert", kind="observation", num=3.20, as_of="2026-09-30")]
            else:
                facts = [_sample_fact("f-fin", kind="observation", num=3.10, as_of="2026-09-30")]
            return {"job": dps_job, "facts": facts}

        monkeypatch.setattr(bridge, "workflow_of", fake_workflow)
        monkeypatch.setattr(bridge, "run_engine", fake_run_engine)
        monkeypatch.setattr(bridge, "_add_page_sizes", lambda *a: None)

        cts_eng = create_engine(f"sqlite:///{cts_db.as_posix()}", future=True)
        api_cli = bridge.CtsApi(base, user="superadmin", password="admin123")
        stop = threading.Event()

        # Run bridge until all 5 jobs reach terminal states
        processed = []
        for _ in range(10):
            jid = bridge.process_one(cts_eng, api_cli)
            if jid is None:
                break
            processed.append(jid)
        stop.set()
        assert len(processed) == 5

        # Verify ERROR job populated clean sanitized error_message without touching callbacks
        bad_row = fake_cts.job(cts_db, "job-bad-ext")
        assert bad_row["status"] == "ERROR"
        assert "not supported" in (bad_row["error_message"] or "").lower()

        # Verify ONBOARDING & AMENDMENT callbacks obeyed CTS strict contract + View API + OKF graph
        client = TestClient(dps_api.app)
        # owner decision 13 Dec 2026 (DPS bug file point 5): the amendment changes the same covenant, so it keeps the
        # onboarding row's dpsKey and CTS updates that one row instead of adding a second one
        assert fake_cts.job(cts_db, j_onb)["status"] == "COMPLETED"
        assert fake_cts.covenants(cts_db, j_onb) == []
        for jid in (j_amd,):
            row = fake_cts.job(cts_db, jid)
            assert row["status"] == "COMPLETED"
            saved = fake_cts.covenants(cts_db, jid)
            assert len(saved) == 1
            cov = saved[0]
            # CTS defaults verified when DPS omitted covenantId/onboardingStatus/thresholdSource/cronExpression
            assert cov["onboarding_status"] == "ACTIVE"
            assert cov["threshold_source"] == "MASTER"
            assert cov["cron_expression"] is None
            assert len(cov["snapshot_json"]) < 200
            snap = cov["snapshot"]
            assert snap["source"] == "DPS" and snap["evidenceId"]
            ev_resp = client.get(
                f"/dps/v1/covenant-evidence/{snap['evidenceId']}",
                headers={"Authorization": "Bearer view-secret-token"},
            )
            assert ev_resp.status_code == 200, ev_resp.text
            body = ev_resp.json()
            assert body["cpId"] == "CP-1001"
            assert body["schemaVersion"] == "ev.v3"

        # Verify MONITORING (certificate + financials) sent staging values and completed without covenant rows
        for jid in (j_cert, j_fin):
            assert fake_cts.job(cts_db, jid)["status"] == "COMPLETED"
            assert fake_cts.covenants(cts_db, jid) == []
            assert len(fake_cts.staging_values(cts_db, jid)) == 1

        # Verify Wave 2 OKF chronological graph assembled cleanly from committed ONBOARDING + AMENDMENT
        g_resp = client.get(
            "/dps/v1/deal-graph/CP-1001",
            headers={"Authorization": "Bearer view-secret-token"},
        )
        assert g_resp.status_code == 200
        assert g_resp.json()["okf_version"] == "0.3"
        assert len(g_resp.json()["amendment_edges"]) == 1

        # Verify check_deploy works against single-table CTS DB + live fake gateway + Azure mock env
        monkeypatch.setenv("CTS_DB_URL", f"sqlite:///{cts_db.as_posix()}")
        monkeypatch.setenv("CTS_API_BASE", base)
        monkeypatch.setenv("CTS_API_USER", "superadmin")
        monkeypatch.setenv("CTS_API_PASSWORD", "admin123")
        monkeypatch.setenv("AZURE_API_BASE", "https://example.openai.azure.com")
        monkeypatch.setenv("AZURE_API_KEY", "dummy-key")
        monkeypatch.setenv("AZURE_DEPLOYMENT", "gpt-5-mini")
        monkeypatch.setenv("AZURE_API_VERSION", "2025-04-01-preview")
        code, info = check_deploy.check(production=False)
        assert code == 0 and info["status"] == "PREFLIGHT_PASS", info
    finally:
        srv.shutdown()
        repo_mod.set_repo(None)


def test_runtime_env_loader_and_settings_path_quotes_and_precedence(tmp_path, monkeypatch):
    env_file = tmp_path / "custom.env"
    env_file.write_text(
        '# comment\nAZURE_API_KEY="quoted-secret"\nAZURE_API_BASE=https://test.openai.azure.com\n'
        "AZURE_DEPLOYMENT='gpt-5-mini'\nAZURE_API_VERSION=2025-04-01-preview\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("DPS_ENV_FILE", str(env_file))
    for k in extractor.AZURE_KEYS:
        monkeypatch.delenv(k, raising=False)
    loaded = extractor.load_env()
    assert loaded["AZURE_API_KEY"] == "quoted-secret"
    assert loaded["AZURE_DEPLOYMENT"] == "gpt-5-mini"

    # Explicit shell env wins over .env file when load_runtime_env runs
    monkeypatch.setenv("AZURE_DEPLOYMENT", "override-model")
    dps_env._parse_and_set(env_file)
    assert os.environ["AZURE_DEPLOYMENT"] == "override-model"
    assert os.environ["AZURE_API_KEY"] == "quoted-secret"


def test_forbids_optional_covenant_master_bypass_and_validates_payload_forbidden_fields():
    rows = payload.covenant_rows(
        [_sample_fact("f1")],
        {"id": "d1", "state": "approvable", "stage": "reconciled", "error_detail": "[]"},
        {"job_id": "j1", "cp_id": "CP-1", "doc_id": "doc-1"},
    )
    row, detail = rows[0]
    for forbidden in ("covenantId", "onboardingStatus", "thresholdSource", "cronExpression"):
        assert forbidden not in row
    assert len(row["snapshotJson"]) < 200
    assert detail["evidenceId"] in row["snapshotJson"]
