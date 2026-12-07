-- Phase 3: what the ledger mirrors of each hold (D18): its validity, as the
-- bank stated it, and the amounts captured and refunded.

ALTER TABLE payments
    ADD COLUMN hold_expires_at DOUBLE PRECISION,
    ADD COLUMN captured_cents  BIGINT NOT NULL DEFAULT 0 CHECK (captured_cents >= 0),
    ADD COLUMN refunded_cents  BIGINT NOT NULL DEFAULT 0 CHECK (refunded_cents >= 0),
    ADD CONSTRAINT captured_within_amount CHECK (captured_cents <= amount_cents),
    ADD CONSTRAINT refunded_within_captured CHECK (refunded_cents <= captured_cents);

CREATE INDEX payments_authorized ON payments (updated_at) WHERE state = 'AUTHORIZED';
