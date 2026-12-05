-- Slice 9: daily VO2 max import table & lazy report coach-summary cache (additive, idempotent).

CREATE TABLE IF NOT EXISTS daily_vo2_max (
    date                  TEXT PRIMARY KEY CHECK (length(date) = 10),
    vo2_max               REAL NOT NULL CHECK (vo2_max > 0 AND vo2_max <= 100),
    cardio_fitness_level  TEXT NULL CHECK (
        cardio_fitness_level IS NULL
        OR cardio_fitness_level IN ('POOR', 'FAIR', 'AVERAGE', 'GOOD', 'VERY_GOOD', 'EXCELLENT')
    ),
    estimated             INTEGER NULL CHECK (estimated IS NULL OR estimated IN (0, 1)),
    vo2_max_covariance    REAL NULL CHECK (vo2_max_covariance IS NULL OR vo2_max_covariance >= 0)
);

CREATE TABLE IF NOT EXISTS report_summaries (
    period_type   TEXT NOT NULL CHECK (period_type IN ('weekly', 'monthly')),
    period_start  TEXT NOT NULL CHECK (length(period_start) = 10),
    period_end    TEXT NOT NULL CHECK (length(period_end) = 10),
    summary_text  TEXT NOT NULL CHECK (length(trim(summary_text)) > 0),
    model         TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    PRIMARY KEY (period_type, period_start, period_end)
);

CREATE INDEX IF NOT EXISTS idx_report_summaries_created
    ON report_summaries (created_at DESC);
