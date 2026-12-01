-- Slice 5: sleep stages & nightly vitals tables (PR #4-compatible, additive, idempotent).

CREATE TABLE IF NOT EXISTS daily_respiratory_rate (
    date             TEXT PRIMARY KEY CHECK (length(date) = 10),
    breaths_per_min  REAL NOT NULL CHECK (breaths_per_min > 0)
);

CREATE TABLE IF NOT EXISTS daily_spo2 (
    date             TEXT PRIMARY KEY CHECK (length(date) = 10),
    avg_pct          REAL NOT NULL CHECK (avg_pct > 0 AND avg_pct <= 100),
    lower_bound_pct  REAL NULL     CHECK (lower_bound_pct IS NULL OR (lower_bound_pct > 0 AND lower_bound_pct <= 100)),
    upper_bound_pct  REAL NULL     CHECK (upper_bound_pct IS NULL OR (upper_bound_pct > 0 AND upper_bound_pct <= 100)),
    stddev_pct       REAL NULL     CHECK (stddev_pct IS NULL OR stddev_pct >= 0)
);

CREATE TABLE IF NOT EXISTS daily_skin_temp (
    date                 TEXT PRIMARY KEY CHECK (length(date) = 10),
    nightly_c            REAL NOT NULL,
    baseline_c           REAL NULL,
    delta_c              REAL NULL,
    relative_stddev_30d  REAL NULL CHECK (relative_stddev_30d IS NULL OR relative_stddev_30d >= 0)
);

CREATE TABLE IF NOT EXISTS sleep_stages (
    date                TEXT    PRIMARY KEY CHECK (length(date) = 10),
    external_id         TEXT    NULL,
    start_time          TEXT    NULL,
    end_time            TEXT    NULL,
    awake_min           INTEGER NOT NULL DEFAULT 0 CHECK (awake_min >= 0),
    light_min           INTEGER NOT NULL DEFAULT 0 CHECK (light_min >= 0),
    deep_min            INTEGER NOT NULL DEFAULT 0 CHECK (deep_min >= 0),
    rem_min             INTEGER NOT NULL DEFAULT 0 CHECK (rem_min >= 0),
    to_fall_asleep_min  INTEGER NULL CHECK (to_fall_asleep_min IS NULL OR to_fall_asleep_min >= 0),
    after_wake_up_min   INTEGER NULL CHECK (after_wake_up_min IS NULL OR after_wake_up_min >= 0)
);
