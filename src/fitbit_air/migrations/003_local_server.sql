-- Slice 3: job runner state & run history (additive, idempotent).
CREATE TABLE IF NOT EXISTS job_state (
    job_name          TEXT PRIMARY KEY,
    category          TEXT NOT NULL DEFAULT 'maintenance' CHECK (category IN ('sync', 'maintenance', 'coach')),
    last_attempt_at   TEXT NULL,
    last_success_at   TEXT NULL,
    last_error_at     TEXT NULL,
    last_error        TEXT NULL,
    last_status       TEXT NULL CHECK (last_status IN ('ok', 'error')),
    next_scheduled_at TEXT NULL
);

CREATE TABLE IF NOT EXISTS job_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_name    TEXT NOT NULL,
    trigger     TEXT NOT NULL CHECK (trigger IN ('scheduled', 'catch_up', 'manual')),
    started_at  TEXT NOT NULL,
    finished_at TEXT NULL,
    status      TEXT NOT NULL CHECK (status IN ('ok', 'error')),
    error       TEXT NULL,
    detail      TEXT NULL
);

CREATE INDEX IF NOT EXISTS idx_job_runs_name_started
    ON job_runs (job_name, started_at DESC);
