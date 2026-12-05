"""``fitbit-air-serve``: load env, migrate, catch up jobs, schedule, and serve on 127.0.0.1."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Sequence
from contextlib import closing

from fitbit_air import config, db, google_auth, jobs
from fitbit_air.google_health_sync import SYNC_JOB_NAME, build_google_health_sync_job
from fitbit_air.jobs import JobRegistry, JobRunner, SchedulerThread, build_default_registry

log = logging.getLogger("fitbit_air.server")

SCHEDULER_INTERVAL_SECONDS = 60.0


def build_server_registry(
    *,
    include_google_sync: bool | None = None,
    sync_interval_hours: int | None = None,
) -> JobRegistry:
    """Default jobs plus ``google_health_sync`` when enabled and Google OAuth is configured."""
    registry = build_default_registry()
    interval = config.sync_interval_hours() if sync_interval_hours is None else sync_interval_hours
    if interval <= 0:
        log.info("scheduled google_health_sync is disabled (FITBIT_AIR_SYNC_INTERVAL_HOURS=0)")
        return registry
    if include_google_sync is None:
        enabled = bool(google_auth.get_client_id() and google_auth.get_client_secret())
    else:
        enabled = include_google_sync
    if enabled and not any(job.name == SYNC_JOB_NAME for job in registry.list_jobs()):
        job = registry.register(build_google_health_sync_job(interval_hours=interval))
        log.info(
            "scheduled %s every %dh at %s America/Chicago",
            SYNC_JOB_NAME,
            interval,
            ", ".join(t.strftime("%H:%M") for t in job.schedule.times),
        )
    return registry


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

    env_file = config.env_file_path(args.env_file)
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

    db_path = get_db_path()
    os.environ["FITBIT_AIR_DB"] = db_path
    with closing(db.get_connection(db_path)):
        pass  # create + migrate
    log.info("database ready at %s", db_path)

    scheduler: SchedulerThread | None = None
    if not args.no_jobs:
        registry = build_server_registry()
        if not any(job.name == SYNC_JOB_NAME for job in registry.list_jobs()):
            # A no-longer-scheduled sync must not keep an old slot that later looks overdue.
            with closing(db.get_connection(db_path)) as conn:
                jobs.clear_next_scheduled_at(conn, SYNC_JOB_NAME)
        runner = JobRunner(db_path, registry)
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
