"""Online SQLite backups (``Connection.backup``) with Chicago-time filenames and retention."""

from __future__ import annotations

import os
import sqlite3
import tempfile
from contextlib import closing
from dataclasses import dataclass
from datetime import time
from pathlib import Path

from fitbit_air import config
from fitbit_air.jobs import ChicagoSchedule, JobContext, JobDefinition
from fitbit_air.timeutil import APP_TZ, Clock, now_utc

BACKUP_PREFIX = "fitbit_air-"
BACKUP_SUFFIX = ".db"
BACKUP_GLOB = f"{BACKUP_PREFIX}*{BACKUP_SUFFIX}"


@dataclass(frozen=True)
class BackupResult:
    path: Path
    deleted: tuple[Path, ...]


def _target_path(backup_dir: Path, stamp: str) -> Path:
    candidate = backup_dir / f"{BACKUP_PREFIX}{stamp}{BACKUP_SUFFIX}"
    n = 0
    while candidate.exists():
        n += 1
        candidate = backup_dir / f"{BACKUP_PREFIX}{stamp}-{n}{BACKUP_SUFFIX}"
    return candidate


def prune_backups(backup_dir: Path, retention: int) -> tuple[Path, ...]:
    """Delete the oldest ``fitbit_air-*.db`` files beyond the newest ``retention``."""
    if retention < 1:
        raise ValueError("retention must be >= 1")
    files = sorted(p for p in backup_dir.glob(BACKUP_GLOB) if p.is_file())
    doomed = tuple(files[:-retention]) if len(files) > retention else ()
    for path in doomed:
        path.unlink(missing_ok=True)
    return doomed


def backup_sqlite(
    db_path: str | os.PathLike[str],
    backup_dir: str | os.PathLike[str] | None = None,
    *,
    retention: int = config.DEFAULT_BACKUP_RETENTION,
    clock: Clock | None = None,
) -> BackupResult:
    """Copy ``db_path`` into ``backup_dir`` via SQLite's online backup API, then prune."""
    if retention < 1:
        raise ValueError("retention must be >= 1")
    source = Path(db_path).expanduser()
    if not source.is_file():
        raise FileNotFoundError(f"database not found: {source}")
    target_dir = (config.backup_dir() if backup_dir is None else Path(backup_dir)).expanduser()
    target_dir.mkdir(parents=True, exist_ok=True)

    stamp = now_utc(clock).astimezone(APP_TZ).strftime("%Y%m%d-%H%M%S")
    fd, tmp_name = tempfile.mkstemp(prefix=".fitbit_air-", suffix=".db.tmp", dir=target_dir)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        with closing(sqlite3.connect(str(source))) as src, closing(sqlite3.connect(str(tmp))) as dst:
            src.backup(dst)
        final = _target_path(target_dir, stamp)
        os.replace(tmp, final)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return BackupResult(path=final, deleted=prune_backups(target_dir, retention))


def _sqlite_backup_handler(ctx: JobContext) -> str:
    result = backup_sqlite(
        ctx.db_path,
        config.backup_dir(),
        retention=config.backup_retention(),
        clock=lambda: ctx.now,
    )
    return result.path.name


# 03:30 America/Chicago sits outside the 02:00 DST fold/gap.
SQLITE_BACKUP_JOB = JobDefinition(
    name="sqlite_backup",
    schedule=ChicagoSchedule.daily_at(time(3, 30)),
    handler=_sqlite_backup_handler,
    category="maintenance",
)
