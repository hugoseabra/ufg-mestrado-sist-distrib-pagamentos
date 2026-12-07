-- Ledger schema. Only the ledger keeps permanent state (D2).

CREATE TABLE payments (
    payment_id         TEXT PRIMARY KEY,
    state              TEXT NOT NULL,
    merchant_id        TEXT NOT NULL,
    card_token         TEXT NOT NULL,
    amount_cents       BIGINT NOT NULL CHECK (amount_cents > 0),
    currency           TEXT NOT NULL,
    provider_reference TEXT
);

-- One row per idempotency key: what the key produced (D4).
CREATE TABLE idempotency_keys (
    key            TEXT PRIMARY KEY,
    transaction_id TEXT NOT NULL
);

-- Append-only log of postings; seq is the position in the log (D7).
CREATE TABLE entries (
    seq            BIGSERIAL PRIMARY KEY,
    transaction_id TEXT NOT NULL,
    account_id     TEXT NOT NULL,
    direction      TEXT NOT NULL CHECK (direction IN ('debit', 'credit')),
    amount_cents   BIGINT NOT NULL CHECK (amount_cents > 0)
);
CREATE INDEX entries_transaction_id ON entries (transaction_id);

-- Events written in the same transaction as the entries; published in phase 4 (D12).
CREATE TABLE outbox (
    seq       BIGSERIAL PRIMARY KEY,
    event     JSONB NOT NULL,
    published BOOLEAN NOT NULL DEFAULT FALSE
);

-- Immutable: a correction is a new transaction, never an edit (D9, RF5).
CREATE FUNCTION entries_are_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'entries is append-only: % refused', TG_OP;
END;
$$;
CREATE TRIGGER entries_no_update_or_delete
    BEFORE UPDATE OR DELETE ON entries
    FOR EACH ROW EXECUTE FUNCTION entries_are_immutable();
REVOKE UPDATE, DELETE, TRUNCATE ON entries FROM PUBLIC;

-- Double entry checked by the database at commit time.
CREATE FUNCTION entries_balance() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    net BIGINT;
BEGIN
    SELECT COALESCE(SUM(CASE direction WHEN 'debit' THEN amount_cents ELSE -amount_cents END), 0)
      INTO net FROM entries WHERE transaction_id = NEW.transaction_id;
    IF net <> 0 THEN
        RAISE EXCEPTION 'transaction % is unbalanced by %', NEW.transaction_id, net;
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER entries_balanced
    AFTER INSERT ON entries DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION entries_balance();
