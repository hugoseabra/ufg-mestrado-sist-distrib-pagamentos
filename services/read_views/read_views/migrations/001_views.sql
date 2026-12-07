-- Read views (D11): derived from the event stream, rebuildable from the ledger.
CREATE TABLE IF NOT EXISTS payment_views (
    payment_id     TEXT PRIMARY KEY,
    merchant_id    TEXT NOT NULL,
    state          TEXT NOT NULL,
    amount_cents   BIGINT NOT NULL,
    captured_cents BIGINT NOT NULL,
    refunded_cents BIGINT NOT NULL,
    last_seq       BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS payment_views_merchant ON payment_views (merchant_id);
