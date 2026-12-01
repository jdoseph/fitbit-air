"""``fitbit-air-serve``: load env, migrate, catch up jobs, schedule, and serve on 127.0.0.1."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Sequence
from contextlib import closing

from fitbit_air import config, db
from fitbit_air.jobs import JobRunner, SchedulerThread, build_default_registry

log = logging.getLogger("fitbit_air.server")

SCHEDULER_INTERVAL_SECONDS = 60.0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fitbit-air-serve", description="Run the Fitbit Air API with its job scheduler."
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="env file to load (default: $FITBIT_AIR_ENV_FILE or ~/.config/fitbit-air/env)",
    )
    parser.add_argument("--host", default=None, help="bind host (default: $FITBIT_AIR_HOST or 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="bind port (default: $FITBIT_AIR_PORT or 8000)")
    parser.add_argument("--no-jobs", action="store_true", help="disable catch-up and the job scheduler")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    env_file = args.env_file or os.environ.get("FITBIT_AIR_ENV_FILE") or config.DEFAULT_ENV_FILE
    config.load_env_file(env_file)

    if not config.api_token():
        print(
            f"fitbit-air-serve: FITBIT_AIR_API_TOKEN is not set (looked in {os.path.expanduser(env_file)}).\n"
            "Run ./scripts/install-launchagent.sh to generate one, or export FITBIT_AIR_API_TOKEN.",
            file=sys.stderr,
        )
        return 2

    host = args.host or config.get_str("FITBIT_AIR_HOST", config.DEFAULT_HOST)
    port = args.port if args.port is not None else config.get_int("FITBIT_AIR_PORT", config.DEFAULT_PORT)

    from fitbit_air.api import app, get_db_path

    db_path = os.path.expanduser(get_db_path())
    os.environ["FITBIT_AIR_DB"] = db_path
    with closing(db.get_connection(db_path)):
        pass  # create + migrate
    log.info("database ready at %s", db_path)

    scheduler: SchedulerThread | None = None
    if not args.no_jobs:
        runner = JobRunner(db_path, build_default_registry())
        scheduler = SchedulerThread(runner, interval=SCHEDULER_INTERVAL_SECONDS)
        scheduler.tick("catch_up")
        scheduler.start()

    import uvicorn

    try:
        uvicorn.run(app, host=host, port=port)
    finally:
        if scheduler is not None:
            scheduler.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
