"""OKF v0.3 deal graph (V3 spec 11.3, Layer 4 chaos_okf_concurrent_cp_blast, spec 14 DPS_ENABLE_OKF_EXPORT=false) on
SQLite WAL and, when DPS_TEST_PG_DSN is set, PostgreSQL. Facts are real payload rows (payload.covenant_rows on fact
dicts shaped like the engine's) committed through bridge._results and Repo.commit_results. Offline: no CTS, no model."""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import random
import tempfile
import threading
import time
import uuid
from pathlib import Path

WORK = Path(tempfile.mkdtemp(prefix="dps-okf-"))
os.environ.setdefault("DPS_WORK_DIR", str(WORK))

import pytest  # noqa: E402
from sqlalchemy import create_engine, func, select  # noqa: E402

from dps.cts import bridge, payload  # noqa: E402
from dps.export import okf_graph  # noqa: E402
from dps.service import repo as R  # noqa: E402

fake_cts = pytest.importorskip("fake_cts_api.fake_cts")

CP = "CP-1001"
DPS_JOB = {"id": "dps-1", "state": "approvable", "stage": "reconciled", "error_detail": "[]"}
NS = uuid.UUID("0b7d5c1e-4f3a-4e8b-9d2c-6a1f0e3b7c55")


def _fact(i: int, **kw) -> dict:
    f = {"id": f"f{i}", "fact_kind": "obligation", "category": "financial", "metric_code": "NET_LEVERAGE",
         "operator": "<=", "num_value": 3.75, "reasons_json": "[]", "clause": "7.11(a)",
         "quote": "The Net Leverage Ratio shall not exceed 3.75:1.00", "str_value": None, "item_key": f"k{i}",
         "effective_from": None, "effective_to": None, "currency": None, "frequency": "quarterly",
         "state": "grounded", "page_no": 12, "bbox": "[72.0, 100.5, 540.0, 130.0]", "as_of_date": None}  # fmt: skip
    return {**f, **kw}


def _threshold(i: int, value: float, effective: str) -> dict:
    """An amendment restating the leverage covenant (changes.change_items' THRESHOLD record)."""
    return _fact(i, fact_kind="change", num_value=value, clause="Section 7.11(a)", page_no=3,
                 quote=f"The Net Leverage Ratio shall not exceed {value:.2f}:1.00", effective_from=effective,
                 str_value=json.dumps({"op": "THRESHOLD", "metric": "NET_LEVERAGE", "operator": "<=",
                                       "threshold": str(value)}))  # fmt: skip


CREDIT = [_fact(1), _fact(2, category="non_financial", metric_code=None, operator=None, num_value=None, clause="6.01",
                         quote="The Borrower shall deliver audited accounts within 120 days", page_no=40,
                         frequency="annually")]  # fmt: skip
AMEND_1 = [_threshold(10, 4.25, "2025-03-01")]
AMEND_2 = [_threshold(20, 4.5, "2025-09-01"),
           _fact(21, fact_kind="change", category="non_financial", metric_code=None, operator=None, num_value=None,
                 clause="Section 6.01", page_no=2, effective_from="2025-09-01", as_of_date="2024-12-31",
                 quote="The Lenders waive compliance with Section 6.01 for the fiscal year 2024",
                 str_value=json.dumps({"op": "WAIVE", "target": "Section 6.01"}))]  # fmt: skip
DOCS = [("ca", "onboarding", CREDIT), ("a1", "amendment", AMEND_1), ("a2", "amendment", AMEND_2)]


@pytest.fixture(params=["sqlite", "postgresql"])
def store(request, tmp_path, monkeypatch):
    if request.param == "postgresql":
        dsn = os.environ.get("DPS_TEST_PG_DSN")
        if not dsn:
            pytest.skip("DPS_TEST_PG_DSN not set")
    else:
        dsn = f"sqlite:///{(tmp_path / 'store.db').as_posix()}"
    monkeypatch.setenv("DPS_ENABLE_OKF_EXPORT", "true")
    rp = R.Repo(dsn)
    R.md.drop_all(rp.eng)
    rp.init()
    yield rp
    R.md.drop_all(rp.eng)
    rp.eng.dispose()


def _commit(rp: R.Repo, cts_job_id: str, workflow: str, facts: list[dict], cp: str = CP,
            final: str | None = "COMPLETED") -> str:  # fmt: skip
    """One document through the production path: covenant rows -> bridge._results -> one commit -> final status.
    The ledger row is written directly so its dps_job_id is fixed (the same job in every insertion order)."""
    job = {"job_id": cts_job_id, "cp_id": cp, "doc_id": f"doc-{cts_job_id}"}
    rows = payload.covenant_rows(facts, DPS_JOB, job)
    entry = {"items": [r for r, _ in rows], "evidence": [d for _, d in rows], "values": [], "notes": [],
             "dps_job": DPS_JOB, "empty": None, "workflow": workflow}  # fmt: skip
    dps_job_id, lease = str(uuid.uuid5(NS, cts_job_id)), str(uuid.uuid4())
    with rp.tx() as c:
        c.execute(R.cov_dps_job.insert().values(
            dps_job_id=dps_job_id, cts_job_id=cts_job_id, cp_id=cp, doc_sha256=hashlib.sha256(cts_job_id.encode())
            .hexdigest(), file_path=f"/docs/{cts_job_id}.pdf", file_size_bytes=10, status="VERIFYING",
            lease_token=lease, created_at=R.utcnow()))  # fmt: skip
    evidence, facts_rows, outbox = bridge._results({"cp_id": cp}, entry)
    assert rp.commit_results(dps_job_id, lease, cts_job_id, cp, evidence, facts_rows, outbox)
    if final:
        assert rp.finish(dps_job_id, lease, final, "x")
    return dps_job_id


def _rows(rp: R.Repo) -> int:
    with rp.tx() as c:
        return c.execute(select(func.count()).select_from(R.okf_deal_graph)).scalar()


def _stored(rp: R.Repo, cp: str = CP) -> tuple[dict, str]:
    G = R.okf_deal_graph
    with rp.tx() as c:
        row = c.execute(select(G.c.graph_json, G.c.graph_sha256).where(G.c.cp_id == cp)).one()
    return row[0], row[1]


def _check_chronology(g: dict, ids: dict[str, str]) -> None:
    """Credit agreement, amendment 1, amendment 2; every edge attached to the covenant it amends."""
    assert g["okf_version"] == "0.3" and g["source_jobs"] == [ids["ca"], ids["a1"], ids["a2"]]
    assert [d["doc_type"] for d in g["documents"]] == ["CREDIT_AGREEMENT", "AMENDMENT", "AMENDMENT"]
    assert [d["effective_date"] for d in g["documents"]] == [None, "2025-03-01", "2025-09-01"]
    cov = {c["dps_key"]: c for c in g["entities"]["covenants"]}
    by_job = {(e["dps_job_id"], e["delta_type"]): e for e in g["amendment_edges"]}
    assert len(g["amendment_edges"]) == 3 and all(e["supersedes_dps_key"] for e in g["amendment_edges"])
    t1, t2 = by_job[(ids["a1"], "MODIFIED_THRESHOLD")], by_job[(ids["a2"], "MODIFIED_THRESHOLD")]
    waive = by_job[(ids["a2"], "WAIVED")]
    assert t2["supersedes_dps_key"] == t1["new_dps_key"]  # 4.50 replaces 4.25, which replaced 3.75
    assert (t1["old"], t1["new"]) == ("NET_LEVERAGE <= 3.75", "NET_LEVERAGE <= 4.25")
    assert (t2["old"], t2["new"]) == ("NET_LEVERAGE <= 4.25", "NET_LEVERAGE <= 4.5")
    # active: the leverage covenant at 4.50 and the reporting covenant, waived (SUSPENDED); 3.75 and 4.25 are gone
    assert set(cov) == {t2["new_dps_key"], waive["new_dps_key"]}
    # owner decision 13 Dec 2026 (DPS bug file point 5): an amended threshold keeps the covenant's dpsKey, so the
    # amendments update the same covenant (no new key, nothing superseded by another key)
    assert t1["new_dps_key"] == t2["new_dps_key"] == t1["supersedes_dps_key"]
    assert cov[t2["new_dps_key"]]["supersedes_dps_key"] is None
    assert cov[waive["new_dps_key"]]["status"] == "SUSPENDED"
    assert cov[waive["new_dps_key"]]["supersedes_dps_key"] == waive["supersedes_dps_key"]


def test_flag_off_by_default(monkeypatch):
    monkeypatch.delenv("DPS_ENABLE_OKF_EXPORT", raising=False)
    assert not okf_graph.enabled()


def test_same_facts_any_order_same_graph(store):
    """Six insertion/completion orders of one deal -> byte-identical graph and graph_sha256."""
    shas = set()
    for order in itertools.permutations(DOCS):
        R.md.drop_all(store.eng)
        store.init()
        ids = {}
        for name, wf, facts in order:
            ids[name] = _commit(store, f"J-{name}", wf, facts)
            okf_graph.recompute(store, CP, ids[name])
        g, sha = _stored(store)
        assert sha == hashlib.sha256(okf_graph.canonical(g).encode()).hexdigest()
        _check_chronology(g, ids)
        shas.add(sha)
    assert len(shas) == 1


def test_build_is_pure(store):
    """build() on the same documents in shuffled order: the same canonical bytes."""
    for name, wf, facts in DOCS:
        _commit(store, f"J-{name}", wf, facts)
    with store.tx() as c:
        docs = okf_graph._load(c, CP)
    want = okf_graph.canonical(okf_graph.build(CP, docs))
    for seed in range(5):
        random.Random(seed).shuffle(docs)
        assert okf_graph.canonical(okf_graph.build(CP, docs)) == want


def test_error_and_uncommitted_jobs_are_excluded(store):
    ids = {name: _commit(store, f"J-{name}", wf, facts) for name, wf, facts in DOCS[:2]}
    bad = _commit(store, "J-a2", "amendment", AMEND_2, final="ERROR")  # delivered, then CTS refused: ERROR
    _commit(store, "J-a3", "amendment", AMEND_2, final=None)  # still DELIVERING: committed, so it counts
    with store.tx() as c:  # a run that never committed (PARSING) has no facts and is not a document
        c.execute(R.cov_dps_job.insert().values(dps_job_id=str(uuid.uuid4()), cts_job_id="J-run", cp_id=CP,
                                                doc_sha256="b" * 64, file_path="/x", file_size_bytes=1,
                                                status="PARSING"))  # fmt: skip
    g = okf_graph.recompute(store, CP, ids["a1"])
    assert bad not in g["source_jobs"] and len(g["source_jobs"]) == 3
    assert g == _stored(store)[0]


def test_unmatched_change_stays_unattached(store):
    """A change DPS cannot pin to one covenant in force is recorded with supersedes_dps_key null, never guessed."""
    ca = _commit(store, "J-ca", "onboarding", CREDIT)
    odd = _fact(30, fact_kind="change", metric_code="INTEREST_COVER", operator=">=", num_value=2.0,
                clause="Section 7.12", quote="Interest Cover shall not be less than 2.00:1.00",
                effective_from="2025-03-01", str_value=json.dumps({"op": "THRESHOLD"}))  # fmt: skip
    a = _commit(store, "J-x", "amendment", [odd])
    g = okf_graph.recompute(store, CP, a)
    assert g["source_jobs"] == [ca, a]
    (edge,) = g["amendment_edges"]
    assert edge["supersedes_dps_key"] is None and edge["old"] is None and edge["delta_type"] == "MODIFIED_THRESHOLD"
    assert len(g["entities"]["covenants"]) == 3  # the credit agreement's two stay; the new one is added


def test_definitions_are_referenced_by_active_covenants(store, monkeypatch):
    from dps.rules import resolver

    spans = {"consolidated ebitda": resolver.DefinitionSpan(term="Consolidated EBITDA", sid="412", page=18, bbox=None,
                                                             text="\"Consolidated EBITDA\" means ...")}
    real = payload.covenant_rows
    monkeypatch.setattr(payload, "covenant_rows", lambda f, dj, j, **kw: real(f, dj, j, definitions=spans))
    a = _commit(store, "J-ca", "onboarding", [_fact(1, quote="Net Leverage to Consolidated EBITDA shall not exceed "
                                                             "3.75:1.00")])  # fmt: skip
    g = okf_graph.recompute(store, CP, a)
    (cov,) = g["entities"]["covenants"]
    assert g["entities"]["definitions"]["Consolidated EBITDA"] == {"sid": "412", "page": 18,
                                                                    "referenced_by": [cov["dps_key"]]}  # fmt: skip


def test_chaos_okf_concurrent_cp_blast(store):
    """Layer 4: a credit agreement and two amendments of one cp_id commit and recompute from concurrent threads,
    completing in reverse order (amendment 2 first), five rounds -> every edge kept, 0 lost updates, and the stored
    graph equals a serial recompute."""
    for rnd in range(5):
        cp = f"CP-BLAST-{rnd}"
        ids: dict[str, str] = {}
        errors: list[BaseException] = []
        gate = threading.Barrier(len(DOCS))

        def run(k: int, name: str, wf: str, facts: list[dict], cp=cp, ids=ids, errors=errors, gate=gate) -> None:
            try:
                gate.wait()
                time.sleep(0.02 * (len(DOCS) - 1 - k))  # reverse completion: the credit agreement finishes last
                ids[name] = _commit(store, f"J-{cp}-{name}", wf, facts, cp=cp)
                for _ in range(3):  # several recomputes per job: overlapping writers on one cp_id row
                    okf_graph.recompute(store, cp, ids[name])
            except BaseException as e:  # noqa: BLE001 - surfaced by the assert below
                errors.append(e)

        threads = [threading.Thread(target=run, args=(k, *d)) for k, d in enumerate(DOCS)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        assert not errors, errors
        g, sha = _stored(store, cp)
        _check_chronology({**g, "cp_id": cp}, ids)
        serial = okf_graph.recompute(store, cp, ids["ca"])
        assert okf_graph.canonical(serial) == okf_graph.canonical(g) and _stored(store, cp)[1] == sha


# ---------- the bridge hook and the API (SQLite; fake CTS) ----------


@pytest.fixture()
def cts(tmp_path):
    R.set_repo(R.Repo(f"sqlite:///{(tmp_path / 'store.db').as_posix()}").init())
    db = tmp_path / "cts.db"
    srv, base = fake_cts.serve(db, "tok-1", extras=True, user="dps-service", password="pw")
    doc = tmp_path / "agreement.pdf"
    doc.write_bytes(b"%PDF-1.4 test")
    did = fake_cts.add_document(db, doc, CP)
    jid = fake_cts.add_job(db, did, CP, "ONBOARDING", status="PENDING")
    yield db, base, jid
    srv.shutdown()
    R.set_repo(None)


def _run_job(db, base, monkeypatch) -> dict:
    eng = create_engine(f"sqlite:///{db.as_posix()}", future=True)
    job = bridge.claim(eng)
    rows = payload.covenant_rows(CREDIT, DPS_JOB, job)
    monkeypatch.setattr(bridge, "_prepare", lambda *a: {
        "items": [r for r, _ in rows], "evidence": [d for _, d in rows], "values": [], "notes": [],
        "dps_job": DPS_JOB, "empty": None, "workflow": "onboarding"})  # fmt: skip
    bridge._carry(eng, bridge.CtsApi(base, user="dps-service", password="pw"), job, threading.Event())
    return job


def _client(monkeypatch):
    from fastapi.testclient import TestClient

    from dps.service import api as dps_api

    monkeypatch.setenv("DPS_SERVICE_TOKEN", "svc")
    return TestClient(dps_api.app)


def test_flag_off_writes_nothing_and_endpoint_404(cts, monkeypatch):
    db, base, jid = cts
    monkeypatch.delenv("DPS_ENABLE_OKF_EXPORT", raising=False)
    called = []
    monkeypatch.setattr(okf_graph, "recompute", lambda *a: called.append(a))
    _run_job(db, base, monkeypatch)
    assert fake_cts.job(db, jid)["status"] == "COMPLETED"
    assert called == [] and _rows(R.get_repo()) == 0
    r = _client(monkeypatch).get(f"/dps/v1/deal-graph/{CP}", headers={"Authorization": "Bearer svc"})
    assert r.status_code == 404


def test_flag_on_bridge_builds_graph_and_endpoint_serves_it(cts, monkeypatch):
    db, base, jid = cts
    monkeypatch.setenv("DPS_ENABLE_OKF_EXPORT", "true")
    job = _run_job(db, base, monkeypatch)
    assert fake_cts.job(db, jid)["status"] == "COMPLETED"
    client = _client(monkeypatch)
    assert client.get(f"/dps/v1/deal-graph/{CP}").status_code == 401  # the evidence endpoint's bearer auth
    r = client.get(f"/dps/v1/deal-graph/{CP}", headers={"Authorization": "Bearer svc"})
    assert r.status_code == 200 and r.json()["source_jobs"] == [job["ledger_id"]]
    assert len(r.json()["entities"]["covenants"]) == 2
    assert client.get("/dps/v1/deal-graph/CP-NONE", headers={"Authorization": "Bearer svc"}).status_code == 404
    monkeypatch.setenv("DPS_ENABLE_OKF_EXPORT", "false")  # rollback: the stored graph is no longer served
    assert client.get(f"/dps/v1/deal-graph/{CP}", headers={"Authorization": "Bearer svc"}).status_code == 404


def test_graph_failure_never_changes_the_job_outcome(cts, monkeypatch):
    db, base, jid = cts
    monkeypatch.setenv("DPS_ENABLE_OKF_EXPORT", "true")

    def boom(*a):
        raise RuntimeError("graph store down")

    monkeypatch.setattr(okf_graph, "recompute", boom)
    job = _run_job(db, base, monkeypatch)
    assert fake_cts.job(db, jid)["status"] == "COMPLETED"
    assert R.get_repo().job(dps_job_id=job["ledger_id"])["status"] == "COMPLETED"
