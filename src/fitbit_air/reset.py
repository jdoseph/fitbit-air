"""``fitbit-air-reset``: clear sample wearable data, then backfill real Google Health history.

Daily tables carry no provenance column, so seeded rows cannot be told apart from real ones.
Instead every wearable table (plus the per-type sync cursors) is cleared in one transaction
after an OAuth pre-flight check and an automatic backup, and real history is re-fetched.
User profile, coach memory/feed, the API budget ledger, job history and journal tags are
never touched; journal entries are cleared only with ``--clear-journal``.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import httpx

from fitbit_air import config, db
from fitbit_air import google_health_sync as ghsync
from fitbit_air.backup import backup_sqlite
from fitbit_air.google_auth import ensure_valid_access_token
from fitbit_air.google_health_sync import GoogleHealthSyncResult, run_google_health_sync

DEFAULT_BACKFILL_DAYS = 60

WEARABLE_DATA_TABLES: tuple[str, ...] = (
    "daily_sleep",
    "daily_rhr",
    "daily_hrv",
    "workouts",
    "sleep_stages",
    "daily_respiratory_rate",
    "daily_spo2",
    "daily_skin_temp",
    "daily_activity",
    "hr_samples",
    "google_health_sync_state",
)
JOURNAL_ENTRIES_TABLE = "journal_entries"
PRESERVED_NOTE = (
    "user_profile, coach goals/plans/constraints/notes/feed, api_usage_ledger, "
    "job_state, job_runs, journal_tags"
)


@dataclass(slots=True)
class ClearSummary:
    db_path: str
    deleted_rows: dict[str, int]
    dry_run: bool

    @property
    def total_deleted(self) -> int:
        return sum(self.deleted_rows.values())


@dataclass(slots=True)
class ResetResult:
    db_path: str
    backup_path: Path | None
    cleared: ClearSummary
    sync: GoogleHealthSyncResult | None
    dry_run: bool
    start_date: date | None = None
    end_date: date | None = None


class BackfillError(RuntimeError):
    """The clear committed but the Google Health backfill failed; ``__cause__`` is the error."""

    def __init__(self, result: ResetResult) -> None:
        super().__init__("Google Health backfill failed after wearable data was cleared")
        self.result = result


def _existing_tables(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def clear_wearable_data(
    conn: sqlite3.Connection,
    *,
    clear_journal: bool = False,
    dry_run: bool = False,
    commit: bool = True,
) -> dict[str, int]:
    """Count (and unless ``dry_run``, delete) every row in the wearable tables.

    Missing tables count as 0 so an unmigrated read-only DB can be previewed.
    """
    targets = WEARABLE_DATA_TABLES + ((JOURNAL_ENTRIES_TABLE,) if clear_journal else ())
    existing = _existing_tables(conn)
    counts = {
        t: int(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]) if t in existing else 0
        for t in targets
    }
    if dry_run:
        return counts

    def delete() -> None:
        for t in targets:
            if t in existing:
                conn.execute(f"DELETE FROM {t}")
        # sqlite_sequence only exists once an AUTOINCREMENT table has had a row.
        if "sqlite_sequence" in existing:
            conn.execute("DELETE FROM sqlite_sequence WHERE name = 'workouts'")

    if commit:
        with conn:
            delete()
    else:
        delete()
    return counts


def _dry_run_counts(db_path: str, clear_journal: bool) -> dict[str, int]:
    if db_path == ":memory:" or not Path(db_path).is_file():
        targets = WEARABLE_DATA_TABLES + ((JOURNAL_ENTRIES_TABLE,) if clear_journal else ())
        return dict.fromkeys(targets, 0)
    with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        return clear_wearable_data(conn, clear_journal=clear_journal, dry_run=True)


def reset_and_backfill(
    db_path: Path | str | None = None,
    *,
    days: int | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    clear_only: bool = False,
    clear_journal: bool = False,
    dry_run: bool = False,
    backup: bool = True,
    backup_dir: Path | str | None = None,
    token_path: Path | str | None = None,
    http_client: httpx.Client | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> ResetResult:
    """Back up, clear wearable tables, then backfill an inclusive ``America/Chicago`` window.

    Raises ``ValueError`` for bad arguments, ``GoogleAuthError`` (before anything is touched)
    when OAuth is not usable, and :class:`BackfillError` if the sync fails after the clear.
    """
    # 1. Validate and resolve the window.
    if clear_only and (start_date or end_date or days is not None):
        raise ValueError("clear_only cannot be combined with days, start_date or end_date")
    if start_date is not None and days is not None:
        raise ValueError("pass either days or start_date, not both")
    if days is not None and days < 1:
        raise ValueError("days must be >= 1")
    resolved_start = resolved_end = None
    if not clear_only:
        resolved_end = end_date or ghsync._today_chicago()
        if start_date is None:
            lookback = DEFAULT_BACKFILL_DAYS if days is None else days
            resolved_start = resolved_end - timedelta(days=lookback - 1)
        else:
            resolved_start = start_date
        if resolved_start > resolved_end:
            raise ValueError(
                f"start date {resolved_start.isoformat()} is after end date {resolved_end.isoformat()}"
            )

    resolved_db = str(db_path) if db_path else config.db_path()
    own_client = http_client is None and not clear_only
    http = http_client or (None if clear_only else httpx.Client(timeout=30.0))
    try:
        # 2. OAuth pre-flight: fail before any backup or delete.
        if not clear_only:
            ensure_valid_access_token(token_path=token_path, http_client=http)

        # 3. Backup.
        backup_path = None
        if not dry_run and backup and resolved_db != ":memory:" and Path(resolved_db).is_file():
            backup_path = backup_sqlite(
                resolved_db, backup_dir=backup_dir, retention=config.backup_retention()
            ).path

        # 4. Clear.
        if dry_run:
            counts = _dry_run_counts(resolved_db, clear_journal)
        else:
            with closing(db.get_connection(resolved_db)) as conn:
                counts = clear_wearable_data(conn, clear_journal=clear_journal)
        result = ResetResult(
            db_path=resolved_db,
            backup_path=backup_path,
            cleared=ClearSummary(resolved_db, counts, dry_run),
            sync=None,
            dry_run=dry_run,
            start_date=resolved_start,
            end_date=resolved_end,
        )

        # 5. Backfill.
        if not clear_only:
            try:
                result.sync = run_google_health_sync(
                    resolved_db,
                    start_date=resolved_start,
                    end_date=resolved_end,
                    dry_run=dry_run,
                    token_path=token_path,
                    http_client=http,
                    sleep_fn=sleep_fn,
                )
            except Exception as exc:
                if dry_run:
                    raise
                raise BackfillError(result) from exc
        return result
    finally:
        if own_client and http is not None:
            http.close()


# --- CLI ------------------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fitbit-air-reset",
        description="Clear sample/old wearable data (after a backup) and backfill real Google Health history.",
    )
    window = parser.add_mutually_exclusive_group()
    window.add_argument(
        "--days",
        type=ghsync._positive_int,
        default=None,
        help=f"inclusive America/Chicago lookback ending --to (default: {DEFAULT_BACKFILL_DAYS})",
    )
    window.add_argument(
        "--from", dest="start_date", type=ghsync._parse_date, default=None,
        help="inclusive start date YYYY-MM-DD, America/Chicago",
    )
    parser.add_argument(
        "--to", dest="end_date", type=ghsync._parse_date, default=None,
        help="inclusive end date YYYY-MM-DD, America/Chicago (default: today)",
    )
    parser.add_argument("--clear-only", action="store_true", help="clear without contacting Google Health")
    parser.add_argument("--clear-journal", action="store_true", help="also clear journal_entries")
    parser.add_argument(
        "--dry-run", action="store_true", help="show what would be cleared and fetched; change nothing"
    )
    parser.add_argument("--no-backup", action="store_true", help="skip the automatic pre-clear backup")
    parser.add_argument("--backup-dir", default=None, help="backup directory (default: $FITBIT_AIR_BACKUP_DIR)")
    parser.add_argument("--db", default=None, help="SQLite path (default: $FITBIT_AIR_DB)")
    parser.add_argument("--token-path", default=None, help="OAuth token file")
    parser.add_argument("--env-file", default=None, help="env file (default: ~/.config/fitbit-air/env)")
    return parser


def _print_result(result: ResetResult, args: argparse.Namespace) -> None:
    if result.backup_path is not None:
        print(f"Backup: {result.backup_path}")
    else:
        why = "--dry-run" if args.dry_run else "--no-backup" if args.no_backup else "no existing database"
        print(f"Backup: skipped ({why})")
    verb = "Would clear" if result.dry_run else "Cleared"
    print(f"{verb} {result.cleared.total_deleted} rows from {result.db_path}:")
    for table, n in result.cleared.deleted_rows.items():
        print(f"  {table:<26} {n}")
    kept = PRESERVED_NOTE if args.clear_journal else f"{PRESERVED_NOTE}, journal_entries"
    print(f"Preserved: {kept}")
    if result.sync is not None:
        for warning in result.sync.warnings:
            print(f"fitbit-air-reset: warning: {warning}", file=sys.stderr)
        ghsync._print_summary(result.sync)


def main(
    argv: Sequence[str] | None = None,
    *,
    http_client: httpx.Client | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config.load_env_file(config.env_file_path(args.env_file))
    if args.clear_only and (args.days is not None or args.start_date or args.end_date):
        parser.error("--clear-only cannot be combined with --days, --from or --to")
    if args.start_date and args.end_date and args.start_date > args.end_date:
        parser.error("--from must be on or before --to")
    try:
        result = reset_and_backfill(
            args.db,
            days=args.days,
            start_date=args.start_date,
            end_date=args.end_date,
            clear_only=args.clear_only,
            clear_journal=args.clear_journal,
            dry_run=args.dry_run,
            backup=not args.no_backup,
            backup_dir=args.backup_dir,
            token_path=args.token_path,
            http_client=http_client,
            sleep_fn=sleep_fn,
        )
    except BackfillError as exc:
        partial = exc.result
        print(
            f"fitbit-air-reset: cleared {partial.cleared.total_deleted} rows, but the backfill failed.",
            file=sys.stderr,
        )
        rc = ghsync.report_sync_error("fitbit-air-reset", exc.__cause__, args.token_path)
        if partial.backup_path is not None:
            print(f"fitbit-air-reset: pre-clear backup: {partial.backup_path}", file=sys.stderr)
        print(
            "fitbit-air-reset: to finish the backfill without clearing again, run: "
            f"uv run fitbit-air-sync --from {partial.start_date.isoformat()} --to {partial.end_date.isoformat()}",
            file=sys.stderr,
        )
        return rc
    except Exception as exc:
        return ghsync.report_sync_error("fitbit-air-reset", exc, args.token_path, "reset")
    _print_result(result, args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
