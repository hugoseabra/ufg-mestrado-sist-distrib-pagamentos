-- Phase 5: the highest lock token seen per account (D8). A posting that
-- carries a lower token comes from a holder that lost its lock: refused.
CREATE TABLE account_fences (
    account_id TEXT PRIMARY KEY,
    fence      BIGINT NOT NULL
);

-- The time the writer believed it was, stored as information only (D7, D16):
-- the order of the log is seq, never this column.
ALTER TABLE entries ADD COLUMN client_time DOUBLE PRECISION;
