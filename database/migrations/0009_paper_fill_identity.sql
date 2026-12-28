-- Preserve the exact position projection's conservative sleeve-wide uniqueness
-- of synthetic fill identities. Backfill existing confirmed acquisitions only;
-- a historical conflict fails migration rather than rewriting evidence.
BEGIN;
CREATE TABLE paper_ledger.position_fill_identities (
    environment text NOT NULL CHECK(environment='paper'),
    sleeve_id text NOT NULL,
    fill_id text NOT NULL CHECK(fill_id ~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$'),
    reservation_id text NOT NULL,
    event_id uuid NOT NULL,
    envelope_digest text NOT NULL,
    payload_digest text NOT NULL,
    PRIMARY KEY(environment,sleeve_id,fill_id),
    UNIQUE(environment,sleeve_id,event_id),
    FOREIGN KEY(environment,sleeve_id,reservation_id)
        REFERENCES paper_ledger.position_acquisitions(environment,sleeve_id,reservation_id),
    FOREIGN KEY(environment,sleeve_id,reservation_id,event_id,envelope_digest,payload_digest)
        REFERENCES paper_ledger.event_inbox(environment,sleeve_id,reservation_id,event_id,envelope_digest,payload_digest)
);
INSERT INTO paper_ledger.position_fill_identities
SELECT a.environment,a.sleeve_id,e.payload_json::jsonb->>'fill_id',
       a.reservation_id,e.event_id,e.envelope_digest,e.payload_digest
FROM paper_ledger.position_acquisitions a
JOIN paper_ledger.event_inbox e USING(environment,sleeve_id,reservation_id)
WHERE e.payload_json::jsonb->>'kind'='fill';

CREATE FUNCTION paper_ledger.record_position_fill_identities()
RETURNS trigger LANGUAGE plpgsql
SET search_path=pg_catalog,paper_ledger,pg_temp AS $$
BEGIN
    INSERT INTO paper_ledger.position_fill_identities
    SELECT NEW.environment,NEW.sleeve_id,e.payload_json::jsonb->>'fill_id',
           NEW.reservation_id,e.event_id,e.envelope_digest,e.payload_digest
    FROM paper_ledger.event_inbox e
    WHERE e.environment=NEW.environment AND e.sleeve_id=NEW.sleeve_id
      AND e.reservation_id=NEW.reservation_id AND e.payload_json::jsonb->>'kind'='fill';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'position acquisition has no positive fill evidence' USING ERRCODE='55000';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER unique_position_fill_identity AFTER INSERT ON paper_ledger.position_acquisitions
FOR EACH ROW EXECUTE FUNCTION paper_ledger.record_position_fill_identities();
CREATE TRIGGER position_fill_identities_immutable
BEFORE UPDATE OR DELETE OR TRUNCATE ON paper_ledger.position_fill_identities
FOR EACH STATEMENT EXECUTE FUNCTION paper_ledger.reject_audit_rewrite();
REVOKE ALL ON paper_ledger.position_fill_identities FROM PUBLIC;
REVOKE ALL ON FUNCTION paper_ledger.record_position_fill_identities() FROM PUBLIC;
COMMIT;
