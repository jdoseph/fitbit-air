"""Env-file loader and ``fitbit-air-serve`` startup tests (Slice 3 AC-10)."""

from __future__ import annotations

import os
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from fitbit_air import config, db, server

KEYS = (
    "FITBIT_AIR_DB",
    "FITBIT_AIR_API_TOKEN",
    "FITBIT_AIR_BACKUP_DIR",
    "FITBIT_AIR_BACKUP_RETENTION",
    "FITBIT_AIR_HOST",
    "FITBIT_AIR_PORT",
    "FITBIT_AIR_STALE_HOURS",
    "FITBIT_AIR_ENV_FILE",
)
# Optional (commented-out in .env.example) keys a developer shell may export; never leak them in.
OPTIONAL_KEYS = (
    "GOOGLE_OAUTH_CLIENT_ID",
    "GOOGLE_OAUTH_CLIENT_SECRET",
    "FITBIT_AIR_GOOGLE_TOKEN_PATH",
    "FITBIT_AIR_SYNC_INTERVAL_HOURS",
)
REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in (*KEYS, *OPTIONAL_KEYS):
        # setenv first so monkeypatch also undoes values server.main() loads from an env file.
        monkeypatch.setenv(key, "")
        monkeypatch.delenv(key)


def test_parse_env_text() -> None:
    text = """
    # comment
    FITBIT_AIR_PORT=9000
    export FITBIT_AIR_HOST = 127.0.0.1
    QUOTED="a b"
    SINGLE='x'
    novalue
    """
    assert config.parse_env_text(text) == {
        "FITBIT_AIR_PORT": "9000",
        "FITBIT_AIR_HOST": "127.0.0.1",
        "QUOTED": "a b",
        "SINGLE": "x",
    }


def test_load_env_file_respects_existing_env_and_expands_paths(tmp_path, monkeypatch) -> None:
    env = tmp_path / "env"
    env.write_text("FITBIT_AIR_DB=~/data/fa.db\nFITBIT_AIR_API_TOKEN=from-file\nFITBIT_AIR_PORT=9001\n")
    monkeypatch.setenv("FITBIT_AIR_PORT", "8123")
    applied = config.load_env_file(env)
    assert os.environ["FITBIT_AIR_DB"] == os.path.expanduser("~/data/fa.db")
    assert os.environ["FITBIT_AIR_API_TOKEN"] == "from-file"
    assert os.environ["FITBIT_AIR_PORT"] == "8123"  # existing env wins
    assert "FITBIT_AIR_PORT" not in applied


def test_load_env_file_missing_is_noop(tmp_path) -> None:
    assert config.load_env_file(tmp_path / "nope") == {}


def test_import_does_not_load_user_env_file(tmp_path) -> None:
    home = tmp_path / "home"
    (home / ".config" / "fitbit-air").mkdir(parents=True)
    (home / ".config" / "fitbit-air" / "env").write_text("FITBIT_AIR_API_TOKEN=leaked\n")
    env = {k: v for k, v in os.environ.items() if k not in KEYS}
    env["HOME"] = str(home)
    code = (
        "import os, fitbit_air.api, fitbit_air.server, fitbit_air.jobs, fitbit_air.backup;"
        "print('FITBIT_AIR_API_TOKEN' in os.environ)"
    )
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"


def test_env_example_has_placeholders_only() -> None:
    text = (REPO_ROOT / ".env.example").read_text()
    values = config.parse_env_text(text)
    assert values["FITBIT_AIR_API_TOKEN"] == "replace-with-token-generated-by-install-script"
    assert values["FITBIT_AIR_HOST"] == "127.0.0.1"
    assert set(values) == set(KEYS) - {"FITBIT_AIR_ENV_FILE"}


def test_env_example_documents_sync_interval() -> None:
    text = (REPO_ROOT / ".env.example").read_text()
    assert "# FITBIT_AIR_SYNC_INTERVAL_HOURS=2" in text.splitlines()
    assert "FITBIT_AIR_SYNC_INTERVAL_HOURS" not in config.parse_env_text(text)


@pytest.mark.parametrize(
    ("raw", "expected"), [(None, 2), ("", 2), ("0", 0), ("1", 1), ("6", 6), ("-1", 2), ("abc", 2), ("2.5", 2)]
)
def test_sync_interval_hours(monkeypatch, raw, expected) -> None:
    if raw is not None:
        monkeypatch.setenv("FITBIT_AIR_SYNC_INTERVAL_HOURS", raw)
    assert config.DEFAULT_SYNC_INTERVAL_HOURS == 2
    assert config.sync_interval_hours() == expected


def _job_names(registry) -> list[str]:
    return [job.name for job in registry.list_jobs()]


def test_server_registry_requires_google_credentials_and_positive_interval(monkeypatch) -> None:
    assert _job_names(server.build_server_registry()) == ["sqlite_backup"]  # clean env: no OAuth client
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "test-client-id")
    assert _job_names(server.build_server_registry()) == ["sqlite_backup"]  # secret still missing
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "test-client-secret")
    registry = server.build_server_registry()
    assert _job_names(registry) == ["sqlite_backup", "google_health_sync"]
    assert registry.get("google_health_sync").category == "sync"
    monkeypatch.setenv("FITBIT_AIR_SYNC_INTERVAL_HOURS", "0")
    assert _job_names(server.build_server_registry()) == ["sqlite_backup"]
    assert _job_names(server.build_server_registry(sync_interval_hours=4)) == ["sqlite_backup", "google_health_sync"]
    assert _job_names(server.build_server_registry(sync_interval_hours=4, include_google_sync=False)) == [
        "sqlite_backup"
    ]


def _google_env(tmp_path: Path, dbfile: Path, extra: str = "") -> Path:
    env = tmp_path / "env"
    env.write_text(
        f"FITBIT_AIR_DB={dbfile}\nFITBIT_AIR_API_TOKEN=abc\nFITBIT_AIR_BACKUP_DIR={tmp_path / 'backups'}\n"
        "GOOGLE_OAUTH_CLIENT_ID=test-client-id\nGOOGLE_OAUTH_CLIENT_SECRET=test-client-secret\n"
        f"FITBIT_AIR_GOOGLE_TOKEN_PATH={tmp_path / 'no-tokens.json'}\n{extra}"
    )
    return env


def _seed_sync_job_state(dbfile: Path) -> None:
    from datetime import UTC, datetime

    from fitbit_air import jobs

    t = datetime(2026, 3, 8, 12, 0, tzinfo=UTC)
    with closing(db.get_connection(dbfile)) as conn:
        jobs.record_job_run(
            conn, job_name="google_health_sync", category="sync", trigger="scheduled", started_at=t,
            finished_at=t, status="ok", next_scheduled_at=datetime(2026, 3, 8, 14, 0, tzinfo=UTC),
        )


def _sync_state_row(dbfile: Path) -> tuple:
    with closing(db.get_connection(dbfile)) as conn:
        row = conn.execute(
            "SELECT last_success_at, next_scheduled_at FROM job_state WHERE job_name = 'google_health_sync'"
        ).fetchone()
    return tuple(row)


def test_serve_no_jobs_runs_nothing_even_with_google_sync_enabled(tmp_path, monkeypatch) -> None:
    dbfile = tmp_path / "data" / "fa.db"
    env = _google_env(tmp_path, dbfile, "FITBIT_AIR_SYNC_INTERVAL_HOURS=2\n")
    _seed_sync_job_state(dbfile)
    import uvicorn

    monkeypatch.setattr(uvicorn, "run", lambda app, host, port: None)

    def boom(**_kw):
        raise AssertionError("--no-jobs must not build a job registry")

    monkeypatch.setattr(server, "build_server_registry", boom)
    monkeypatch.setattr(server.SchedulerThread, "start", lambda self: pytest.fail("scheduler started"))
    assert server.main(["--env-file", str(env), "--no-jobs"]) == 0
    with closing(db.get_connection(dbfile)) as conn:
        runs = [tuple(r) for r in conn.execute("SELECT job_name, trigger FROM job_runs")]
    assert runs == [("google_health_sync", "scheduled")]  # only the seeded row
    assert _sync_state_row(dbfile) == ("2026-03-08T12:00:00Z", "2026-03-08T14:00:00Z")  # untouched


def test_serve_registers_google_sync_when_configured(tmp_path, monkeypatch) -> None:
    dbfile = tmp_path / "data" / "fa.db"
    env = _google_env(tmp_path, dbfile)
    import uvicorn

    monkeypatch.setattr(uvicorn, "run", lambda app, host, port: None)
    seen = {}
    real = server.JobRunner

    def spy(db_path, registry, *a, **kw):
        seen["jobs"] = _job_names(registry)
        return real(db_path, registry, *a, **kw)

    monkeypatch.setattr(server, "JobRunner", spy)
    assert server.main(["--env-file", str(env)]) == 0
    assert seen["jobs"] == ["sqlite_backup", "google_health_sync"]
    with closing(db.get_connection(dbfile)) as conn:
        rows = {tuple(r) for r in conn.execute("SELECT job_name, trigger, status FROM job_runs")}
        state = conn.execute(
            "SELECT last_error, next_scheduled_at FROM job_state WHERE job_name = 'google_health_sync'"
        ).fetchone()
    # No token file yet: the catch-up run fails fast offline and is visible in /status.
    assert rows == {("sqlite_backup", "catch_up", "ok"), ("google_health_sync", "catch_up", "error")}
    assert state["last_error"].startswith("GoogleAuthRequiredError") and state["next_scheduled_at"]


def test_serve_with_sync_disabled_clears_stale_next_slot(tmp_path, monkeypatch) -> None:
    dbfile = tmp_path / "data" / "fa.db"
    env = _google_env(tmp_path, dbfile, "FITBIT_AIR_SYNC_INTERVAL_HOURS=0\n")
    _seed_sync_job_state(dbfile)
    import uvicorn

    monkeypatch.setattr(uvicorn, "run", lambda app, host, port: None)
    assert server.main(["--env-file", str(env)]) == 0
    assert _sync_state_row(dbfile) == ("2026-03-08T12:00:00Z", None)
    with closing(db.get_connection(dbfile)) as conn:
        runs = {tuple(r) for r in conn.execute("SELECT job_name, trigger FROM job_runs")}
    assert runs == {("google_health_sync", "scheduled"), ("sqlite_backup", "catch_up")}

    from fitbit_air import jobs

    with closing(db.get_connection(dbfile)) as conn:
        assert jobs.compute_freshness(conn).stale_reason != jobs.STALE_OVERDUE


def test_serve_fails_fast_without_token(tmp_path, capsys) -> None:
    assert server.main(["--env-file", str(tmp_path / "missing-env"), "--no-jobs"]) == 2
    assert "FITBIT_AIR_API_TOKEN" in capsys.readouterr().err


def test_serve_startup_catch_up_and_binds_loopback(tmp_path, monkeypatch) -> None:
    dbfile = tmp_path / "data" / "fa.db"
    backups = tmp_path / "backups"
    env = tmp_path / "env"
    env.write_text(
        f"FITBIT_AIR_DB={dbfile}\nFITBIT_AIR_API_TOKEN=abc\nFITBIT_AIR_BACKUP_DIR={backups}\n"
    )
    calls = {}

    def fake_run(app, host, port):
        calls.update(host=host, port=port, app=app)

    import uvicorn

    monkeypatch.setattr(uvicorn, "run", fake_run)
    assert server.main(["--env-file", str(env)]) == 0
    assert (calls["host"], calls["port"]) == ("127.0.0.1", 8000)
    assert dbfile.exists()
    with closing(db.get_connection(dbfile)) as conn:
        row = conn.execute("SELECT job_name, trigger, status FROM job_runs").fetchone()
    assert tuple(row) == ("sqlite_backup", "catch_up", "ok")
    assert len(list(backups.glob("fitbit_air-*.db"))) == 1


def test_serve_flags_override(tmp_path, monkeypatch) -> None:
    env = tmp_path / "env"
    env.write_text(f"FITBIT_AIR_DB={tmp_path / 'x.db'}\nFITBIT_AIR_API_TOKEN=abc\nFITBIT_AIR_PORT=9100\n")
    seen = {}
    import uvicorn

    monkeypatch.setattr(uvicorn, "run", lambda app, host, port: seen.update(host=host, port=port))
    assert server.main(["--env-file", str(env), "--no-jobs"]) == 0
    assert seen == {"host": "127.0.0.1", "port": 9100}
    assert server.main(["--env-file", str(env), "--no-jobs", "--port", "9200", "--host", "127.0.0.1"]) == 0
    assert seen == {"host": "127.0.0.1", "port": 9200}
