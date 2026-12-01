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
REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in KEYS:
        monkeypatch.delenv(key, raising=False)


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
