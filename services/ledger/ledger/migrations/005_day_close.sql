-- Phase 6: the day's cut is a position in the log, not a time (D16).
CREATE TABLE day_closes (
    day      TEXT PRIMARY KEY,
    from_seq BIGINT NOT NULL,
    to_seq   BIGINT NOT NULL
);
