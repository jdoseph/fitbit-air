"""Stdlib-only env-file loader and typed config readers.

``load_env_file`` is invoked explicitly by ``fitbit-air-serve`` and ``fitbit-air-seed``
``main()``; it is never run on import, so tests never pick up a developer's personal
``~/.config/fitbit-air/env``.
"""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_ENV_FILE = "~/.config/fitbit-air/env"
# Single shared default so ``fitbit-air-seed``, ``fitbit-air-serve`` and the API agree.
DEFAULT_DB_PATH = "~/.local/share/fitbit-air/fitbit_air.db"
DEFAULT_BACKUP_DIR = "~/.local/share/fitbit-air/backups"
DEFAULT_BACKUP_RETENTION = 14
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
DEFAULT_STALE_HOURS = 4
DEFAULT_SYNC_INTERVAL_HOURS = 2

# Variables holding filesystem paths; ``~`` is expanded when loaded from the env file.
PATH_KEYS = frozenset({"FITBIT_AIR_DB", "FITBIT_AIR_BACKUP_DIR", "FITBIT_AIR_ENV_FILE", "FITBIT_AIR_GOOGLE_TOKEN_PATH"})


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def parse_env_text(text: str) -> dict[str, str]:
    """Parse ``KEY=VALUE`` lines (``#`` comments, blank lines, optional ``export``)."""
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not key:
            continue
        values[key] = _unquote(value.strip())
    return values


def load_env_file(path: str | os.PathLike[str] | None, *, override: bool = False) -> dict[str, str]:
    """Load ``path`` into ``os.environ``; existing non-blank env values win unless ``override``.

    Returns the values that were applied. A missing file is not an error.
    """
    if path is None:
        return {}
    file = Path(path).expanduser()
    if not file.is_file():
        return {}
    applied: dict[str, str] = {}
    for key, value in parse_env_text(file.read_text(encoding="utf-8")).items():
        if key in PATH_KEYS and value:
            value = os.path.expanduser(value)
        # A blank existing value counts as unset (matches ``get_str``), so it does not
        # mask the env file's value.
        if not override and os.environ.get(key, "").strip():
            continue
        os.environ[key] = value
        applied[key] = value
    return applied


def env_file_path(explicit: str | None = None) -> str:
    """Env file to load: ``explicit``, else ``$FITBIT_AIR_ENV_FILE``, else :data:`DEFAULT_ENV_FILE`."""
    return explicit or get_str("FITBIT_AIR_ENV_FILE") or DEFAULT_ENV_FILE


def get_str(name: str, default: str = "") -> str:
    value = os.environ.get(name, "").strip()
    return value or default


def get_path(name: str, default: str) -> Path:
    return Path(os.path.expanduser(get_str(name, default)))


def get_int(name: str, default: int, *, minimum: int | None = None) -> int:
    """Integer env value; falls back to ``default`` when unset, non-integer, or below ``minimum``."""
    raw = get_str(name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    if minimum is not None and value < minimum:
        return default
    return value


def db_path() -> str:
    """SQLite path: ``$FITBIT_AIR_DB`` (empty = unset), else :data:`DEFAULT_DB_PATH`; ``~`` expanded."""
    return str(get_path("FITBIT_AIR_DB", DEFAULT_DB_PATH))


def api_token() -> str:
    return get_str("FITBIT_AIR_API_TOKEN")


def backup_dir() -> Path:
    return get_path("FITBIT_AIR_BACKUP_DIR", DEFAULT_BACKUP_DIR)


def backup_retention() -> int:
    return get_int("FITBIT_AIR_BACKUP_RETENTION", DEFAULT_BACKUP_RETENTION, minimum=1)


def stale_hours() -> int:
    return get_int("FITBIT_AIR_STALE_HOURS", DEFAULT_STALE_HOURS, minimum=1)


def sync_interval_hours() -> int:
    """Scheduled Google Health sync interval in hours (0 disables automatic sync)."""
    return get_int("FITBIT_AIR_SYNC_INTERVAL_HOURS", DEFAULT_SYNC_INTERVAL_HOURS, minimum=0)
