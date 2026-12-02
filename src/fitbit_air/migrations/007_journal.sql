-- Slice 7: daily habit journal catalog & check-in entries (additive, idempotent).
CREATE TABLE IF NOT EXISTS journal_tags (
    id           INTEGER PRIMARY KEY,
    slug         TEXT    NOT NULL UNIQUE CHECK (length(slug) > 0),
    display_name TEXT    NOT NULL CHECK (length(display_name) > 0),
    sort_order   INTEGER NOT NULL UNIQUE,
    active       INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS journal_entries (
    date       TEXT    NOT NULL CHECK (length(date) = 10),
    tag_id     INTEGER NOT NULL REFERENCES journal_tags (id) ON DELETE RESTRICT,
    value      INTEGER NOT NULL CHECK (value IN (0, 1)),
    logged_at  TEXT    NOT NULL,
    PRIMARY KEY (date, tag_id)
);

CREATE INDEX IF NOT EXISTS idx_journal_entries_tag_date
    ON journal_entries (tag_id, date);

INSERT OR IGNORE INTO journal_tags (id, slug, display_name, sort_order, active) VALUES
    (1,  'alcohol',             'Alcohol',               10,  1),
    (2,  'late_caffeine',       'Late Caffeine',         20,  1),
    (3,  'late_meal',           'Late Meal',             30,  1),
    (4,  'screens_before_bed',  'Screens Before Bed',    40,  1),
    (5,  'magnesium',           'Magnesium',             50,  1),
    (6,  'melatonin',           'Melatonin',             60,  1),
    (7,  'reading_before_bed',  'Reading Before Bed',    70,  1),
    (8,  'stretching_mobility', 'Stretching / Mobility', 80,  1),
    (9,  'high_stress_day',     'High Stress Day',       90,  1),
    (10, 'travel',              'Travel',                100, 1);
