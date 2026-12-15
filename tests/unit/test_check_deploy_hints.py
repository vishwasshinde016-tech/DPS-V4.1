"""check_deploy tells "cannot connect" apart from "connected, but no job table", with a hint for each, and never
prints the connection string (office-laptop report, 14 Dec 2026)."""

from pathlib import Path

from scripts import check_deploy


def _env(monkeypatch, url: str) -> None:
    monkeypatch.setenv("CTS_DB_URL", url)
    monkeypatch.setenv("CTS_API_BASE", "http://127.0.0.1:9")
    monkeypatch.setenv("CTS_API_USER", "dps-service")
    monkeypatch.setenv("CTS_API_PASSWORD", "secret-pass-123")


def test_sqlite_without_job_table_points_to_the_fake_cts(tmp_path: Path, monkeypatch) -> None:
    _env(monkeypatch, f"sqlite:///{(tmp_path / 'fake-cts.db').as_posix()}")  # never started: no tables yet
    code, res = check_deploy.check(production=False)
    assert code == 1 and res["status"] == "JOB_TABLE_UNAVAILABLE"
    assert "-Mode fake-cts" in res["hint"] and "-Mode local" in res["hint"]


def test_unreachable_database_is_its_own_status(tmp_path: Path, monkeypatch) -> None:
    _env(monkeypatch, f"sqlite:///{(tmp_path / 'no-such-folder' / 'cts.db').as_posix()}")
    code, res = check_deploy.check(production=False)
    assert code == 1 and res["status"] == "CTS_DB_UNREACHABLE"
    assert "folder" in res["hint"]


def test_hints_never_carry_the_url_or_password(tmp_path: Path, monkeypatch) -> None:
    _env(monkeypatch, f"sqlite:///{(tmp_path / 'fake-cts.db').as_posix()}")
    _code, res = check_deploy.check(production=False)
    text = str(res)
    assert "secret-pass-123" not in text and "sqlite:///" not in text


def test_mysql_hints_name_the_usual_causes() -> None:
    assert "%23" in check_deploy._connect_hint("mysql") and "VPN" in check_deploy._connect_hint("mysql")
    assert "grants" in check_deploy._table_hint("mysql")
