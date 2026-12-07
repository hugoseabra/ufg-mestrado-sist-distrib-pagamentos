-- Phase 2: the idempotency registry records, per key, the payment, the
-- operation and a digest of the request (D4); payments carry timestamps so
-- the resolver can find the ones left PENDING or UNKNOWN.

ALTER TABLE idempotency_keys
    ADD COLUMN payment_id   TEXT REFERENCES payments (payment_id),
    ADD COLUMN operation    TEXT,
    ADD COLUMN request_hash TEXT;

ALTER TABLE payments
    ADD COLUMN authorize_key TEXT,
    ADD COLUMN created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    ADD COLUMN updated_at    TIMESTAMPTZ NOT NULL DEFAULT now();

CREATE INDEX payments_stuck ON payments (updated_at) WHERE state IN ('PENDING', 'UNKNOWN');
