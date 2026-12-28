-- Keep durable storage within the bounded paper replay contract. Validation
-- deliberately rejects an existing oversized inbox instead of silently
-- deleting or truncating immutable evidence.
BEGIN;
ALTER TABLE paper_ledger.event_inbox
    ADD CONSTRAINT event_inbox_replay_bound CHECK (source_seq <= 10000);
COMMIT;
