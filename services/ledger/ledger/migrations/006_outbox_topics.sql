-- Phase 7: the outbox carries events for more than one topic (payment
-- changes, transfers to another region), each with its partition key.
ALTER TABLE outbox
    ADD COLUMN topic TEXT NOT NULL DEFAULT 'payments.events',
    ADD COLUMN key   TEXT;
UPDATE outbox SET key = event->>'payment_id' WHERE key IS NULL;
