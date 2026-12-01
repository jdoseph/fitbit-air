-- Slice 6: coach memory, feed and API usage ledger (additive only).
CREATE TABLE IF NOT EXISTS coach_goals (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL DEFAULT 1 CHECK (user_id = 1) REFERENCES user_profile(id),
    title       TEXT    NOT NULL CHECK (length(trim(title)) > 0),
    detail      TEXT    NOT NULL DEFAULT '',
    target_date TEXT    NULL     CHECK (target_date IS NULL OR length(target_date) = 10),
    status      TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'completed', 'archived')),
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS coach_plans (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL DEFAULT 1 CHECK (user_id = 1) REFERENCES user_profile(id),
    title       TEXT    NOT NULL CHECK (length(trim(title)) > 0),
    summary     TEXT    NOT NULL CHECK (length(trim(summary)) > 0),
    status      TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'superseded', 'completed')),
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS coach_constraints (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL DEFAULT 1 CHECK (user_id = 1) REFERENCES user_profile(id),
    kind        TEXT    NOT NULL DEFAULT 'constraint' CHECK (kind IN ('injury', 'constraint')),
    description TEXT    NOT NULL CHECK (length(trim(description)) > 0),
    status      TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'resolved')),
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS coach_feed (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL DEFAULT 1 CHECK (user_id = 1) REFERENCES user_profile(id),
    card_type     TEXT    NOT NULL CHECK (card_type IN ('insight', 'plan_change', 'qa', 'budget_paused')),
    title         TEXT    NOT NULL CHECK (length(trim(title)) > 0),
    body          TEXT    NOT NULL CHECK (length(trim(body)) > 0),
    question      TEXT    NULL,
    target_date   TEXT    NULL CHECK (target_date IS NULL OR length(target_date) = 10),
    chicago_month TEXT    NULL CHECK (chicago_month IS NULL OR length(chicago_month) = 7),
    created_at    TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS coach_notes (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        INTEGER NOT NULL DEFAULT 1 CHECK (user_id = 1) REFERENCES user_profile(id),
    note_date      TEXT    NOT NULL CHECK (length(note_date) = 10),
    content        TEXT    NOT NULL CHECK (length(trim(content)) > 0),
    source_card_id INTEGER NULL REFERENCES coach_feed(id),
    created_at     TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS api_usage_ledger (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    source                      TEXT    NOT NULL DEFAULT 'coach' CHECK (source IN ('coach', 'eval')),
    operation                   TEXT    NOT NULL,
    model                       TEXT    NOT NULL,
    input_tokens                INTEGER NOT NULL CHECK (input_tokens >= 0),
    output_tokens               INTEGER NOT NULL CHECK (output_tokens >= 0),
    cache_creation_input_tokens INTEGER NOT NULL DEFAULT 0 CHECK (cache_creation_input_tokens >= 0),
    cache_read_input_tokens     INTEGER NOT NULL DEFAULT 0 CHECK (cache_read_input_tokens >= 0),
    thinking_tokens             INTEGER NOT NULL DEFAULT 0 CHECK (thinking_tokens >= 0),
    cost_usd                    REAL    NOT NULL CHECK (cost_usd >= 0.0),
    chicago_date                TEXT    NOT NULL CHECK (length(chicago_date) = 10),
    chicago_month               TEXT    NOT NULL CHECK (length(chicago_month) = 7),
    created_at                  TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_coach_feed_created ON coach_feed (created_at DESC, id DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_coach_feed_budget_paused_month
    ON coach_feed (chicago_month)
    WHERE card_type = 'budget_paused';
CREATE INDEX IF NOT EXISTS idx_coach_notes_date ON coach_notes (note_date);
CREATE INDEX IF NOT EXISTS idx_api_usage_chicago_month ON api_usage_ledger (chicago_month);
CREATE INDEX IF NOT EXISTS idx_api_usage_source_date ON api_usage_ledger (source, chicago_date);
