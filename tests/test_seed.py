"""Deterministic seeding & CLI tests (AC-6)."""

from __future__ import annotations

import os
import random
import sqlite3
import subprocess
import sys
from collections import Counter
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fitbit_air import config, db
from fitbit_air.api import app
from fitbit_air.seed import main, seed_database
from fitbit_air.timeutil import today_chicago

TABLES = ("user_profile", "daily_sleep", "daily_rhr", "daily_hrv", "workouts")


def dump(path: Path) -> dict[str, list[tuple]]:
    with closing(sqlite3.connect(path)) as c:
        return {t: c.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in TABLES}


def counts(path: Path) -> dict[str, int]:
    return {t: len(rows) for t, rows in dump(path).items()}


ENV_KEYS = ("FITBIT_AIR_DB", "FITBIT_AIR_ENV_FILE", "FITBIT_AIR_API_TOKEN")
INSTALLED_DB = Path(".local/share/fitbit-air/fitbit_air.db")  # relative to $HOME
TOKEN = "seed-regression-token"


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch) -> Path:
    """Fake HOME (default DB + env file live under it); never touch the real user home.

    ``main()`` loads the env file into ``os.environ`` directly, so restore it afterwards.
    """
    saved = dict(os.environ)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    yield home
    os.environ.clear()
    os.environ.update(saved)


@pytest.fixture
def seeded(tmp_path) -> Path:
    path = tmp_path / "seeded.db"
    seed_database(path)
    return path


def test_seed_summary_and_date_range(tmp_path) -> None:
    summary = seed_database(tmp_path / "s.db")
    assert (summary.start_date, summary.end_date, summary.days) == ("2026-01-01", "2026-03-01", 60)
    data = dump(tmp_path / "s.db")
    assert summary.workout_rows == len(data["workouts"])
    for table in ("daily_sleep", "daily_rhr", "daily_hrv"):
        dates = [r[0] for r in data[table]]
        assert len(dates) == 60
        assert (dates[0], dates[-1]) == ("2026-01-01", "2026-03-01")


def test_seed_value_ranges(seeded) -> None:
    data = dump(seeded)
    assert data["user_profile"] == [(1, "Joseph Do", 190, 55.0, 480)]

    needs = [r[3] for r in data["daily_sleep"]]
    assert set(needs) <= {480, None}
    assert None in needs and needs.count(480) > needs.count(None)
    for _, in_bed, asleep, _need in data["daily_sleep"]:
        assert 420 <= in_bed <= 540
        assert asleep <= in_bed
        assert 0.82 * in_bed - 1 <= asleep <= 0.96 * in_bed + 1

    rhr = [r[1] for r in data["daily_rhr"]]
    hrv = [r[1] for r in data["daily_hrv"]]
    assert all(49.0 <= v <= 62.0 for v in rhr) and 53.0 <= sum(rhr) / len(rhr) <= 57.0
    assert all(42.0 <= v <= 82.0 for v in hrv) and 56.0 <= sum(hrv) / len(hrv) <= 64.0

    workouts = data["workouts"]
    for _id, day, start, duration, avg_hr, max_hr, sport, *_extra in workouts:
        assert start.startswith(day + "T") and len(start) == 19
        assert 25 <= duration <= 90
        assert 110 <= avg_hr <= 172
        assert avg_hr <= max_hr <= 190
        assert sport in {"running", "cycling", "strength", "walking"}

    per_day = Counter(w[1] for w in workouts)
    active_days = len(per_day)
    rest_days = 60 - active_days
    assert rest_days > 0, "expected explicit rest days"
    assert any(n == 2 for n in per_day.values()), "expected occasional 2-workout days"
    assert max(per_day.values()) <= 2
    assert 3.5 <= active_days / (60 / 7) <= 5.5  # ~4-5 active days per week


def test_seed_is_deterministic_across_paths(tmp_path) -> None:
    a, b = tmp_path / "a.db", tmp_path / "b.db"
    seed_database(a)
    seed_database(b)
    assert dump(a) == dump(b)


def test_different_seed_differs(tmp_path) -> None:
    seed_database(tmp_path / "a.db", seed=42)
    seed_database(tmp_path / "b.db", seed=7)
    assert dump(tmp_path / "a.db") != dump(tmp_path / "b.db")


def test_reseed_is_idempotent(seeded) -> None:
    first = dump(seeded)
    seed_database(seeded)
    assert counts(seeded) == {t: len(r) for t, r in first.items()}
    assert dump(seeded) == first  # identical rows, including workout ids


def test_reseed_clears_foreign_rows(seeded) -> None:
    with closing(db.get_connection(seeded)) as c:
        db.upsert_rhr(c, "2025-06-01", 60.0)
        db.insert_workout(c, "2025-06-01", "2025-06-01T07:00:00", 30, 140, 160)
    seed_database(seeded)
    with closing(db.get_connection(seeded)) as c:
        assert db.get_earliest_data_date(c) == date(2026, 1, 1)


def test_seed_does_not_touch_global_random_state(tmp_path) -> None:
    random.seed(1234)
    expected = random.random()
    random.seed(1234)
    seed_database(tmp_path / "s.db")
    assert random.random() == expected


def test_seed_custom_args(tmp_path) -> None:
    summary = seed_database(tmp_path / "s.db", days=10, seed=1, end_date=date(2026, 5, 10))
    assert (summary.start_date, summary.end_date) == ("2026-05-01", "2026-05-10")
    assert counts(tmp_path / "s.db")["daily_sleep"] == 10


def test_seed_rejects_non_positive_days(tmp_path) -> None:
    with pytest.raises(ValueError):
        seed_database(tmp_path / "s.db", days=0)


def test_main_flags(tmp_path, capsys) -> None:
    path = tmp_path / "cli.db"
    assert main(["--db", str(path), "--days", "14", "--seed", "3", "--end-date", "2026-02-14"]) == 0
    assert "2026-02-01" in capsys.readouterr().out
    assert counts(path)["daily_rhr"] == 14


def test_main_uses_env_db_default(tmp_path, monkeypatch) -> None:
    path = tmp_path / "env.db"
    monkeypatch.setenv("FITBIT_AIR_DB", str(path))
    assert main([]) == 0
    assert counts(path)["daily_hrv"] == 60


def _run(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in ENV_KEYS}
    return subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, check=True)


def test_console_script_entry_point(tmp_path) -> None:
    script = Path(sys.executable).parent / ("fitbit-air-seed.exe" if os.name == "nt" else "fitbit-air-seed")
    assert script.exists(), "fitbit-air-seed console script not installed"
    before = today_chicago().isoformat()
    a = tmp_path / "cli_a.db"
    _run([str(script), "--db", str(a)], cwd=tmp_path)
    b = tmp_path / "cli_b.db"
    _run([sys.executable, "-m", "fitbit_air.seed", "--db", str(b)], cwd=tmp_path)
    assert counts(a)["daily_sleep"] == 60
    assert dump(a) == dump(b)
    # CLI --end-date defaults to today in America/Chicago; tolerate a midnight rollover.
    assert dump(a)["daily_sleep"][-1][0] in {before, today_chicago().isoformat()}


def test_cli_end_date_defaults_to_today(tmp_path, monkeypatch, capsys) -> None:
    import fitbit_air.seed as seed_mod

    monkeypatch.setattr(seed_mod, "_today", lambda: date(2026, 7, 4))
    path = tmp_path / "today.db"
    assert main(["--db", str(path), "--days", "5"]) == 0
    assert "2026-06-30 .. 2026-07-04" in capsys.readouterr().out
    dates = [r[0] for r in dump(path)["daily_sleep"]]
    assert (dates[0], dates[-1]) == ("2026-06-30", "2026-07-04")

    # Library default stays pinned to the deterministic Slice 1 window.
    assert seed_database(tmp_path / "lib.db").end_date == "2026-03-01"


def test_cli_end_date_unpatched_is_real_today(tmp_path) -> None:
    before = today_chicago().isoformat()
    assert main(["--db", str(tmp_path / "real.db"), "--days", "1"]) == 0
    assert dump(tmp_path / "real.db")["daily_sleep"][-1][0] in {before, today_chicago().isoformat()}


def test_cli_today_is_america_chicago(tmp_path, monkeypatch) -> None:
    import fitbit_air.seed as seed_mod

    # 2026-03-02 03:00 UTC is still 2026-03-01 in Chicago (UTC-6).
    monkeypatch.setattr(
        seed_mod, "today_chicago", lambda: today_chicago(lambda: datetime(2026, 3, 2, 3, 0, tzinfo=UTC))
    )
    assert seed_mod._today() == date(2026, 3, 1)


def test_cli_default_db_path(tmp_path, isolated_home) -> None:
    """No FITBIT_AIR_DB and no env file: default is the shared installed path, not cwd."""
    _run([sys.executable, "-m", "fitbit_air.seed", "--days", "3"], cwd=tmp_path)
    assert counts(isolated_home / INSTALLED_DB)["daily_sleep"] == 3
    assert not (tmp_path / "fitbit_air.db").exists()


def test_default_db_path_is_shared_by_seed_and_server() -> None:
    import fitbit_air.api as api_mod
    import fitbit_air.seed as seed_mod

    assert seed_mod.DEFAULT_DB_PATH == api_mod.DEFAULT_DB_PATH == config.DEFAULT_DB_PATH
    assert config.DEFAULT_DB_PATH == "~/.local/share/fitbit-air/fitbit_air.db"
    assert api_mod.get_db_path() == config.db_path() == os.path.expanduser(config.DEFAULT_DB_PATH)


def test_main_treats_empty_env_db_as_unset(tmp_path, isolated_home, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FITBIT_AIR_DB", "")
    assert main(["--days", "3"]) == 0
    assert counts(isolated_home / INSTALLED_DB)["daily_sleep"] == 3
    assert not (tmp_path / "fitbit_air.db").exists()


def _write_env_file(path: Path, db_path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"FITBIT_AIR_DB={db_path}\nFITBIT_AIR_API_TOKEN=from-env-file\n")
    return path


def test_bare_seed_uses_installed_env_file_db(tmp_path, isolated_home) -> None:
    custom = tmp_path / "custom" / "fa.db"
    _write_env_file(isolated_home / ".config/fitbit-air/env", custom)
    _run([sys.executable, "-m", "fitbit_air.seed", "--days", "3"], cwd=tmp_path)
    assert counts(custom)["daily_sleep"] == 3
    assert not (isolated_home / INSTALLED_DB).exists()
    assert not (tmp_path / "fitbit_air.db").exists()


def test_main_loads_env_file_from_env_var_and_tilde(tmp_path, isolated_home, monkeypatch) -> None:
    env_file = tmp_path / "alt-env"
    env_file.write_text("FITBIT_AIR_DB=~/elsewhere/fa.db\n")
    monkeypatch.setenv("FITBIT_AIR_ENV_FILE", str(env_file))
    assert main(["--days", "3"]) == 0
    assert counts(isolated_home / "elsewhere/fa.db")["daily_sleep"] == 3


def test_explicit_db_beats_env_file(tmp_path, isolated_home) -> None:
    custom = tmp_path / "custom.db"
    _write_env_file(isolated_home / ".config/fitbit-air/env", custom)
    explicit = tmp_path / "explicit.db"
    _run([sys.executable, "-m", "fitbit_air.seed", "--days", "3", "--db", str(explicit)], cwd=tmp_path)
    assert counts(explicit)["daily_sleep"] == 3
    assert not custom.exists()


def test_seed_module_import_does_not_load_env_file(tmp_path, isolated_home) -> None:
    _write_env_file(isolated_home / ".config/fitbit-air/env", tmp_path / "x.db")
    env = {k: v for k, v in os.environ.items() if k not in ENV_KEYS}
    code = "import os, fitbit_air.seed; print('FITBIT_AIR_DB' in os.environ)"
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"


def test_bare_seed_then_get_today_returns_scores(tmp_path, isolated_home, monkeypatch) -> None:
    """Regression: a bare ``fitbit-air-seed`` must populate the DB that ``GET /today`` reads."""
    before = today_chicago().isoformat()
    _run([sys.executable, "-m", "fitbit_air.seed"], cwd=tmp_path)  # no --db, no FITBIT_AIR_DB
    assert not (tmp_path / "fitbit_air.db").exists()

    assert "FITBIT_AIR_DB" not in os.environ
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", TOKEN)
    client = TestClient(app, headers={"Authorization": f"Bearer {TOKEN}"})
    resp = client.get("/today")
    assert resp.status_code == 200
    body = resp.json()
    assert body["date"] in {before, today_chicago().isoformat()}
    assert body["recovery"]["status"] == "ok" and body["recovery"]["value"] is not None
    assert body["sleep"]["status"] == "ok" and body["sleep"]["value"] is not None
    # Day 60 of the deterministic seed has a workout, so strain/ACWR are non-trivial.
    assert body["strain"]["status"] == "ok" and body["strain"]["value"] > 0
    assert body["acwr"]["status"] == "ok" and body["acwr"]["value"] is not None
    assert "have 0" not in str(body)
    assert counts(isolated_home / INSTALLED_DB)["daily_sleep"] == 60


def test_reseed_is_atomic_on_failure(seeded, monkeypatch) -> None:
    before = dump(seeded)
    real_insert = db.insert_workout
    calls = 0

    def flaky_insert(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 5:
            raise RuntimeError("boom mid-seed")
        return real_insert(*args, **kwargs)

    monkeypatch.setattr(db, "insert_workout", flaky_insert)
    with pytest.raises(RuntimeError, match="boom mid-seed"):
        seed_database(seeded, seed=7)  # different seed -> would change rows if committed
    assert dump(seeded) == before  # clear + partial inserts rolled back


def test_seed_does_not_commit_per_row(tmp_path, monkeypatch) -> None:
    commits = 0
    real_connect = db.get_connection

    class CountingConn:
        def __init__(self, conn):
            self._conn = conn

        def __getattr__(self, name):
            return getattr(self._conn, name)

        def commit(self):
            nonlocal commits
            commits += 1
            self._conn.commit()

        def __enter__(self):
            return self._conn.__enter__()

        def __exit__(self, *exc):
            nonlocal commits
            if exc[0] is None:
                commits += 1
            return self._conn.__exit__(*exc)

    monkeypatch.setattr(db, "get_connection", lambda p: CountingConn(real_connect(p)))
    seed_database(tmp_path / "s.db")
    assert commits == 1


REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("rel", ["README.md", "ios/FitbitAir/TodayView.swift"])
def test_docs_and_banner_show_working_seed_command(rel) -> None:
    text = (REPO_ROOT / rel).read_text(encoding="utf-8")
    assert "uv run fitbit-air-seed`" in text or "uv run fitbit-air-seed " in text
    assert "--db fitbit_air.db" not in text
    assert "FITBIT_AIR_DB=fitbit_air.db" not in text


def test_banner_seed_command_is_exact() -> None:
    swift = (REPO_ROOT / "ios/FitbitAir/TodayView.swift").read_text(encoding="utf-8")
    assert "`uv run fitbit-air-seed`" in swift
