"""Offline tests for ``fitbit-air-reset`` and ``fitbit-air-sync --days`` (strict Google Health v4 mock)."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from test_google_health_sync import (
    END,
    START,
    _build_fixture_transport,
    _load_fixtures,
    _write_valid_tokens,
)

from fitbit_air import db, reset
from fitbit_air import google_health_db as ghdb
from fitbit_air import google_health_sync as ghsync
from fitbit_air.api import app
from fitbit_air.seed import seed_database

PRESERVED_TABLES = (
    "user_profile",
    "coach_goals",
    "coach_plans",
    "coach_constraints",
    "coach_feed",
    "coach_notes",
    "api_usage_ledger",
    "job_state",
    "job_runs",
    "journal_tags",
    "journal_entries",
    "schema_migrations",
)
TS = "2026-03-01T12:00:00+00:00"


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("FITBIT_AIR_ENV_FILE", str(tmp_path / "no-env"))  # never read the developer's env
    monkeypatch.setenv("FITBIT_AIR_BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setattr(ghsync, "_today_chicago", lambda: END)


@pytest.fixture
def token_path(tmp_path: Path) -> Path:
    return _write_valid_tokens(tmp_path / "tokens" / "google_tokens.json")


def _seeded_db(tmp_path: Path) -> Path:
    """60 seeded days ending END, plus stale rows in the tables seed does not touch and
    non-default rows in every table that must survive a reset."""
    path = tmp_path / "fitbit_air.db"
    seed_database(path, days=60, end_date=END)
    with closing(db.get_connection(path)) as conn, conn:
        db.upsert_user_profile(
            conn, name="Joseph", max_hr_bpm=187, default_rhr_bpm=52.0, default_sleep_need_min=500, commit=False
        )
        conn.execute("INSERT INTO coach_goals (title, created_at, updated_at) VALUES ('Sub-20 5k', ?, ?)", (TS, TS))
        conn.execute(
            "INSERT INTO coach_plans (title, summary, created_at, updated_at) VALUES ('Base', 'Easy miles', ?, ?)",
            (TS, TS),
        )
        conn.execute(
            "INSERT INTO coach_constraints (kind, description, created_at, updated_at) "
            "VALUES ('injury', 'Left knee', ?, ?)",
            (TS, TS),
        )
        conn.execute(
            "INSERT INTO coach_feed (card_type, title, body, created_at) VALUES ('insight', 'Hi', 'Body', ?)", (TS,)
        )
        conn.execute(
            "INSERT INTO coach_notes (note_date, content, source_card_id, created_at) VALUES ('2026-03-01', 'n', 1, ?)",
            (TS,),
        )
        conn.execute(
            "INSERT INTO api_usage_ledger (operation, model, input_tokens, output_tokens, cost_usd, "
            "chicago_date, chicago_month, created_at) VALUES ('insight', 'claude-haiku', 1000, 200, 1.25, "
            "'2026-03-01', '2026-03', ?)",
            (TS,),
        )
        conn.execute(
            "INSERT INTO job_state (job_name, last_success_at, last_status) VALUES ('sqlite_backup', ?, 'ok')", (TS,)
        )
        conn.execute(
            "INSERT INTO job_runs (job_name, trigger, started_at, status) VALUES ('sqlite_backup', 'manual', ?, 'ok')",
            (TS,),
        )
        conn.execute("INSERT INTO daily_activity (date, steps) VALUES ('2026-01-10', 4321)")
        conn.execute(
            "INSERT INTO hr_samples (sample_time, date, bpm) VALUES ('2026-01-10T15:00:00Z', '2026-01-10', 99)"
        )
        ghdb.update_sync_state(conn, "daily-resting-heart-rate", last_status="ok", last_synced_date="2026-01-10")
    return path


def _snapshot(path: Path, tables: tuple[str, ...] = PRESERVED_TABLES) -> dict[str, list[tuple[Any, ...]]]:
    with closing(sqlite3.connect(path)) as conn:
        return {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY rowid")] for t in tables}


def _counts(path: Path, tables: tuple[str, ...] = reset.WEARABLE_DATA_TABLES) -> dict[str, int]:
    with closing(sqlite3.connect(path)) as conn:
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}


def _no_http() -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(lambda req: pytest.fail(f"no HTTP expected: {req.url}")))


# --- Clear + backfill ---------------------------------------------------------------------------


def test_reset_replaces_all_sample_data_and_preserves_everything_else(
    tmp_path: Path, token_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _seeded_db(tmp_path)
    preserved_before = _snapshot(path)
    before = _counts(path)
    assert before["workouts"] > 0 and before["sleep_stages"] > 0 and before["daily_sleep"] == 60

    transport, _ = _build_fixture_transport()
    with httpx.Client(transport=transport) as http:
        rc = reset.main(
            ["--db", str(path), "--from", "2026-03-01", "--to", "2026-03-08", "--token-path", str(token_path)],
            http_client=http,
            sleep_fn=lambda _: None,
        )
    out = capsys.readouterr()
    assert rc == 0, out.err
    # The backfill records a manual google_health_sync run; every pre-existing row is kept.
    after_snapshot = _snapshot(path)
    for table in ("job_state", "job_runs"):
        before_rows = preserved_before[table]
        assert after_snapshot[table][: len(before_rows)] == before_rows  # sqlite_backup untouched
        (new_row,) = after_snapshot[table][len(before_rows) :]
        assert "google_health_sync" in new_row
    other = tuple(t for t in PRESERVED_TABLES if t not in ("job_state", "job_runs"))
    assert {t: after_snapshot[t] for t in other} == {t: preserved_before[t] for t in other}

    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM workouts WHERE external_id IS NULL").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM sleep_stages WHERE external_id LIKE 'seed-sleep-%'").fetchone()[0] == 0
        for table in ("daily_sleep", "daily_rhr", "daily_hrv", "daily_respiratory_rate", "daily_spo2",
                      "daily_skin_temp", "daily_activity", "hr_samples", "sleep_stages", "workouts"):
            outside = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE date < '2026-03-01' OR date > '2026-03-08'"
            ).fetchone()[0]
            assert outside == 0, table
        state = conn.execute(
            "SELECT last_synced_date FROM google_health_sync_state WHERE data_type = 'daily-resting-heart-rate'"
        ).fetchone()
        assert state[0] == "2026-03-08"
    after = _counts(path)
    assert after["daily_rhr"] == 8 and after["workouts"] == 3  # fixture: ride, run, walk

    backups = list((tmp_path / "backups").glob("fitbit_air-*.db"))
    assert len(backups) == 1
    assert f"Backup: {backups[0]}" in out.out
    assert _counts(backups[0])["daily_sleep"] == 60  # the backup holds the pre-clear data
    assert f"Cleared {sum(before.values())} rows" in out.out
    assert "journal_entries" in out.out.split("Preserved:")[1]
    assert "status=ok" in out.out


def test_clear_journal_deletes_entries_but_keeps_tags(tmp_path: Path) -> None:
    path = _seeded_db(tmp_path)
    assert _counts(path, ("journal_entries",))["journal_entries"] > 0
    assert reset.main(["--db", str(path), "--clear-only", "--clear-journal"], http_client=_no_http()) == 0
    assert _counts(path, ("journal_entries", "journal_tags")) == {"journal_entries": 0, "journal_tags": 10}


def test_acwr_reports_insufficient_baseline_after_short_real_history(
    tmp_path: Path, token_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _seeded_db(tmp_path)
    api = _api(path, monkeypatch)
    assert api.get("/today", params={"date": "2026-03-08"}).json()["acwr"]["status"] == "ok"  # skewed by seed

    transport, _ = _build_fixture_transport()
    with httpx.Client(transport=transport) as http:
        reset.reset_and_backfill(
            path, start_date=START, end_date=END, token_path=token_path, http_client=http, sleep_fn=lambda _: None
        )
    body = api.get("/today", params={"date": "2026-03-08"}).json()
    assert body["acwr"]["status"] == "insufficient_baseline"
    assert body["acwr"]["detail"] == "Need 28 days of history (have 8)."


def test_acwr_and_recovery_use_only_real_data_with_long_history(
    tmp_path: Path, token_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _seeded_db(tmp_path)
    fixtures = _load_fixtures()
    # A real RHR reading 36 days back gives >= 28 days of real history.
    fixtures["daily-resting-heart-rate"]["dataPoints"].insert(0, {
        "dataPointName": "users/me/dataTypes/daily-resting-heart-rate/dataPoints/2026-02-01",
        "dailyRestingHeartRate": {"date": {"year": 2026, "month": 2, "day": 1}, "beatsPerMinute": "57"},
    })
    transport, _ = _build_fixture_transport(fixtures)
    with httpx.Client(transport=transport) as http:
        reset.reset_and_backfill(
            path, days=36, end_date=END, token_path=token_path, http_client=http, sleep_fn=lambda _: None
        )
    api = _api(path, monkeypatch)
    body = api.get("/today", params={"date": "2026-03-08"}).json()
    # Every real workout (03-06 ride, 03-08 run + walk) is inside the 7-day acute window and the
    # other 21 chronic days are real zero-load days, so acute/chronic = 28/7 exactly. Any
    # leftover seeded workout would pull the ratio below 4.0.
    acwr = body["acwr"]
    assert acwr["status"] == "ok"
    assert acwr["value"] == 4.0
    assert acwr["acute_load"] * 7 == pytest.approx(acwr["chronic_load"] * 28, abs=0.2)
    # Recovery baseline is the fixture's 7 real days only (hand-verified 82 in the sync tests).
    assert body["recovery"]["value"] == 82 and body["recovery"]["zone"] == "green"


def _api(path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("FITBIT_AIR_DB", str(path))
    monkeypatch.setenv("FITBIT_AIR_API_TOKEN", "test-token-reset")
    return TestClient(app, headers={"Authorization": "Bearer test-token-reset"})


# --- Safety ------------------------------------------------------------------------------------


@pytest.mark.parametrize("case", ["missing_token", "unconfigured"])
def test_auth_failure_exits_3_before_backup_or_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    path = _seeded_db(tmp_path)
    before = _counts(path)
    if case == "missing_token":
        tokens = tmp_path / "missing.json"
    else:
        monkeypatch.delenv("GOOGLE_OAUTH_CLIENT_ID")
        monkeypatch.delenv("GOOGLE_OAUTH_CLIENT_SECRET")
        tokens = _write_valid_tokens(tmp_path / "expired.json", expires_delta=timedelta(minutes=-5))
    rc = reset.main(["--db", str(path), "--token-path", str(tokens)], http_client=_no_http())
    err = capsys.readouterr().err
    assert rc == 3
    assert _counts(path) == before
    assert not (tmp_path / "backups").exists()
    assert "/auth/google/start" in err if case == "missing_token" else "GOOGLE_OAUTH_CLIENT_ID" in err


def test_sync_failure_after_clear_prints_backup_and_resume_command(
    tmp_path: Path, token_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _seeded_db(tmp_path)
    transport, _ = _build_fixture_transport(
        overrides={"daily-resting-heart-rate": httpx.Response(500, json={"error": {"message": "boom"}})}
    )
    with httpx.Client(transport=transport) as http:
        rc = reset.main(
            ["--db", str(path), "--days", "8", "--token-path", str(token_path)],
            http_client=http,
            sleep_fn=lambda _: None,
        )
    err = capsys.readouterr().err
    assert rc == 1
    (backup,) = (tmp_path / "backups").glob("fitbit_air-*.db")
    assert f"pre-clear backup: {backup}" in err
    assert "uv run fitbit-air-sync --from 2026-03-01 --to 2026-03-08" in err
    assert "sync failed" in err


def test_dry_run_is_strictly_read_only(tmp_path: Path, token_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = _seeded_db(tmp_path)
    before_bytes = path.read_bytes()
    before = _counts(path)
    transport, _ = _build_fixture_transport()
    with httpx.Client(transport=transport) as http:
        rc = reset.main(
            ["--db", str(path), "--dry-run", "--days", "8", "--token-path", str(token_path)],
            http_client=http,
            sleep_fn=lambda _: None,
        )
    out = capsys.readouterr().out
    assert rc == 0
    assert path.read_bytes() == before_bytes
    assert not (tmp_path / "backups").exists()
    assert f"Would clear {sum(before.values())} rows" in out
    assert "Backup: skipped (--dry-run)" in out
    assert "dry run, nothing written" in out

    missing = tmp_path / "nope" / "new.db"
    assert reset.main(["--db", str(missing), "--dry-run", "--clear-only"], http_client=_no_http()) == 0
    assert not missing.exists() and not missing.parent.exists()


def test_clear_only_needs_no_oauth_and_rejects_window_flags(tmp_path: Path) -> None:
    path = _seeded_db(tmp_path)
    for flags in (["--days", "5"], ["--from", "2026-03-01"], ["--to", "2026-03-08"]):
        with pytest.raises(SystemExit) as exc:
            reset.main(["--db", str(path), "--clear-only", *flags])
        assert exc.value.code == 2
    with pytest.raises(ValueError):
        reset.reset_and_backfill(path, clear_only=True, days=5)

    jobs_before = _snapshot(path, ("job_state", "job_runs"))
    rc = reset.main(["--db", str(path), "--clear-only", "--token-path", str(tmp_path / "missing.json")],
                    http_client=_no_http())
    assert rc == 0
    assert set(_counts(path).values()) == {0}
    assert _snapshot(path, ("job_state", "job_runs")) == jobs_before
    assert _counts(path, ("journal_entries",))["journal_entries"] > 0


def test_fresh_db_without_sqlite_sequence_clears_cleanly(tmp_path: Path) -> None:
    # A bare DB: no tables yet, so no sqlite_sequence either.
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE workouts (id INTEGER PRIMARY KEY, date TEXT)")
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'sqlite_sequence'").fetchone() is None
        assert set(reset.clear_wearable_data(conn).values()) == {0}
    path = tmp_path / "fresh.db"
    assert reset.main(["--db", str(path), "--clear-only", "--no-backup"], http_client=_no_http()) == 0
    assert path.is_file()


def test_invalid_arguments(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        reset.reset_and_backfill(tmp_path / "x.db", days=0)
    with pytest.raises(ValueError):
        reset.reset_and_backfill(tmp_path / "x.db", days=3, start_date=START)
    with pytest.raises(ValueError):
        reset.reset_and_backfill(tmp_path / "x.db", start_date=END, end_date=START)
    for argv in (["--days", "0"], ["--days", "3", "--from", "2026-03-01"], ["--from", "2026-03-09", "--to", "2026-03-08"]):
        with pytest.raises(SystemExit) as exc:
            reset.main(argv)
        assert exc.value.code == 2
    assert not (tmp_path / "x.db").exists()


# --- 60-day strict-mock backfill ---------------------------------------------------------------


def test_default_60_day_backfill_uses_strict_chunking(tmp_path: Path, token_path: Path) -> None:
    path = _seeded_db(tmp_path)
    transport, captured = _build_fixture_transport()
    with httpx.Client(transport=transport) as http:
        result = reset.reset_and_backfill(path, token_path=token_path, http_client=http, sleep_fn=lambda _: None)
    assert (result.start_date, result.end_date) == (END - timedelta(days=59), END) == (date(2026, 1, 8), END)
    assert result.sync is not None and result.sync.status == "ok"

    rollups = [r for r in captured if r.url.path.endswith(":dailyRollUp")]
    for data_type in ("steps", "active-zone-minutes"):
        bodies = [json.loads(r.content) for r in rollups if f"/{data_type}/" in r.url.path]
        assert len(bodies) == 5  # 14+14+14+14+4 days
        spans = [
            (date(**b["range"]["end"]["date"]) - date(**b["range"]["start"]["date"])).days for b in bodies
        ]
        assert spans == [14, 14, 14, 14, 4]
        assert date(**bodies[0]["range"]["start"]["date"]) == date(2026, 1, 8)
        assert date(**bodies[-1]["range"]["end"]["date"]) == END + timedelta(days=1)

    hr_first_pages = [
        parse_qs(urlparse(str(r.url)).query)["filter"][0]
        for r in captured
        if "/heart-rate/" in r.url.path and "pageToken" not in parse_qs(urlparse(str(r.url)).query)
    ]
    assert len(hr_first_pages) == 60
    for filt in hr_first_pages:
        assert ">=" in filt and "<" in filt and "<=" not in filt

    with closing(db.get_connection(path)) as conn:
        for data_type in ghsync.ALL_DATA_TYPES:
            state = ghdb.get_sync_state(conn, data_type)
            assert state is not None and state["last_status"] == "ok" and state["last_synced_date"] == "2026-03-08"


# --- fitbit-air-sync --days ----------------------------------------------------------------------


def test_sync_days_flag_window_and_exclusivity(
    tmp_path: Path, token_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport, _ = _build_fixture_transport()
    seen: list[tuple[date | None, date | None]] = []
    real = ghsync.run_google_health_sync

    def spy(*args: Any, **kwargs: Any) -> ghsync.GoogleHealthSyncResult:
        seen.append((kwargs["start_date"], kwargs["end_date"]))
        return real(*args, **kwargs)

    monkeypatch.setattr(ghsync, "run_google_health_sync", spy)
    with httpx.Client(transport=transport) as http:
        base = ["--db", str(tmp_path / "s.db"), "--token-path", str(token_path)]
        assert ghsync.main([*base, "--days", "8"], http_client=http, sleep_fn=lambda _: None) == 0
        assert ghsync.main([*base, "--days", "3", "--to", "2026-03-05"], http_client=http) == 0
        assert ghsync.main(base, http_client=http) == 0
    assert seen == [(START, None), (date(2026, 3, 3), date(2026, 3, 5)), (None, None)]
    for argv in (["--days", "3", "--from", "2026-03-01"], ["--days", "0"], ["--days", "x"]):
        with pytest.raises(SystemExit) as exc:
            ghsync.main(argv)
        assert exc.value.code == 2


def test_entry_points_are_runnable() -> None:
    script = str(Path(sys.executable).with_name("fitbit-air-reset"))
    for cmd in ([sys.executable, "-m", "fitbit_air.reset", "--help"], [script, "--help"]):
        out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
        assert "--clear-journal" in out and "--days" in out
