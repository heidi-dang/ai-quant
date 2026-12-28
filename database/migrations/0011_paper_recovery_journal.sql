-- Durable evidence for one synthetic hypothetical attempt. Only the pure
-- recovery reducer interprets state transitions; this inbox verifies identity,
-- scope, sequence, canonical bytes and exact predecessor. It cannot reserve,
-- settle, authorize or send an order. The fixture role is not a dispatch role.
BEGIN;
DO $$
BEGIN
    IF current_setting('listen_addresses') <> '' OR
       current_setting('unix_socket_directories') !~ '^/tmp/ai-quant-((pg|driver)\.[A-Za-z0-9]+|role-[A-Za-z0-9_-]+)/socket$'
       OR current_database() NOT IN ('postgres','ai_quant_paper_fixture','ai_quant_paper_authority_fixture') THEN
        RAISE EXCEPTION 'paper recovery migration requires a private non-listening fixture cluster';
    END IF;
END;
$$;
ALTER TABLE paper_ledger.sleeves
    ADD COLUMN recovery_revision bigint NOT NULL DEFAULT 0 CHECK(recovery_revision>=0);
CREATE TABLE paper_ledger.recovery_journal (
    environment text NOT NULL CHECK(environment='paper'),
    sleeve_id text NOT NULL,
    reservation_id text NOT NULL,
    candidate_digest text NOT NULL,
    commitment_aud paper_ledger.aud_amount NOT NULL,
    recovery_intent_digest text NOT NULL CHECK(recovery_intent_digest ~ '^[a-f0-9]{64}$'),
    sequence bigint NOT NULL CHECK(sequence BETWEEN 1 AND 10000),
    event_id uuid NOT NULL,
    observed_at timestamptz NOT NULL CHECK(isfinite(observed_at)),
    previous_digest text CHECK(previous_digest ~ '^[a-f0-9]{64}$'),
    record_digest text NOT NULL CHECK(record_digest ~ '^[a-f0-9]{64}$'),
    record_json text NOT NULL CHECK(octet_length(record_json) BETWEEN 1 AND 12288),
    PRIMARY KEY(environment,sleeve_id,event_id),
    UNIQUE(environment,sleeve_id,reservation_id,sequence),
    FOREIGN KEY(environment,sleeve_id,reservation_id,candidate_digest,commitment_aud)
        REFERENCES paper_ledger.reservations(environment,sleeve_id,reservation_id,proposal_digest,commitment_aud),
    CHECK(record_digest=encode(sha256(convert_to(record_json,'UTF8')),'hex'))
);
CREATE TRIGGER recovery_journal_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
ON paper_ledger.recovery_journal FOR EACH STATEMENT EXECUTE FUNCTION paper_ledger.reject_audit_rewrite();

CREATE FUNCTION paper_ledger.append_recovery_record(
    p_environment text,p_sleeve_id text,p_reservation_id text,p_candidate_digest text,
    p_commitment_aud numeric,p_recovery_intent_digest text,p_previous_digest text,p_record_json text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,paper_ledger,pg_temp AS $$
DECLARE
    body jsonb; e jsonb; rid uuid; seq bigint; observed timestamptz; raw_digest text;
    prior paper_ledger.recovery_journal%ROWTYPE;
    last_record paper_ledger.recovery_journal%ROWTYPE;
BEGIN
    PERFORM paper_ledger.lock_authority_scope(p_environment,p_sleeve_id);
    IF p_record_json IS NULL OR octet_length(p_record_json) NOT BETWEEN 1 AND 12288
          OR p_recovery_intent_digest IS NULL OR p_recovery_intent_digest !~ '^[a-f0-9]{64}$'
          OR p_candidate_digest IS NULL OR p_candidate_digest !~ '^[a-f0-9]{64}$'
          OR (p_previous_digest IS NOT NULL AND p_previous_digest !~ '^[a-f0-9]{64}$')
          OR p_commitment_aud IS NULL OR p_commitment_aud<=0 THEN
        RAISE EXCEPTION 'invalid recovery record binding' USING ERRCODE='22023';
    END IF;
    PERFORM 1 FROM paper_ledger.reservations WHERE environment=p_environment AND sleeve_id=p_sleeve_id
       AND reservation_id=p_reservation_id AND proposal_digest=p_candidate_digest AND commitment_aud=p_commitment_aud;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'recovery record does not match paper reservation' USING ERRCODE='55000';
    END IF;
    body:=p_record_json::jsonb; e:=body-'event_hash';
    IF paper_ledger.canonical_event_json(body)<>p_record_json
       OR NOT paper_ledger.exact_candidate_fields(body,ARRAY['schema_version','event_id','scope','order_id','intent_digest','sequence','observed_at','kind','wire_record','wire_digest','terminal_proof','event_hash'])
       OR body->'schema_version' IS DISTINCT FROM '1'::jsonb
       OR jsonb_typeof(e) IS DISTINCT FROM 'object'
       OR jsonb_typeof(body->'event_hash') IS DISTINCT FROM 'string'
       OR body->>'event_hash'<>encode(sha256(convert_to(paper_ledger.canonical_event_json(e),'UTF8')),'hex')
       OR e->'scope' IS DISTINCT FROM jsonb_build_object('environment',p_environment,'sleeve',p_sleeve_id)
       OR e->'order_id' IS DISTINCT FROM to_jsonb(p_reservation_id)
       OR e->'intent_digest' IS DISTINCT FROM to_jsonb(p_recovery_intent_digest)
       OR jsonb_typeof(e->'event_id') IS DISTINCT FROM 'string'
       OR e->>'event_id' !~ '^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$'
       OR e->>'event_id'='00000000-0000-0000-0000-000000000000'
       OR jsonb_typeof(e->'kind') IS DISTINCT FROM 'string'
       OR e->>'kind' NOT IN ('attempt_recorded','ack_received','ack_lost','disconnected','reconnected','restarted','wire_observed','reconciliation_confirmed')
       OR (e->>'kind'='wire_observed' AND (
           jsonb_typeof(e->'wire_record') IS DISTINCT FROM 'string'
           OR jsonb_typeof(e->'wire_digest') IS DISTINCT FROM 'string'
           OR e->>'wire_digest'<>encode(sha256(convert_to(e->>'wire_record','UTF8')),'hex')
           OR e->'terminal_proof' IS DISTINCT FROM 'null'::jsonb))
       OR (e->>'kind'='reconciliation_confirmed' AND (
           jsonb_typeof(e->'terminal_proof') IS DISTINCT FROM 'object'
           OR e->'wire_record' IS DISTINCT FROM 'null'::jsonb OR e->'wire_digest' IS DISTINCT FROM 'null'::jsonb))
       OR (e->>'kind' NOT IN ('wire_observed','reconciliation_confirmed') AND (
           e->'wire_record' IS DISTINCT FROM 'null'::jsonb OR e->'wire_digest' IS DISTINCT FROM 'null'::jsonb
           OR e->'terminal_proof' IS DISTINCT FROM 'null'::jsonb))
       OR jsonb_typeof(e->'sequence') IS DISTINCT FROM 'number'
       OR e->>'sequence' !~ '^[1-9][0-9]{0,4}$'
       OR (e->>'sequence')::bigint>10000 THEN
        RAISE EXCEPTION 'invalid canonical recovery record' USING ERRCODE='22023';
    END IF;
    rid:=(e->>'event_id')::uuid; seq:=(e->>'sequence')::bigint;
    observed:=paper_ledger.position_timestamp(e->'observed_at');
    raw_digest:=encode(sha256(convert_to(p_record_json,'UTF8')),'hex');
    SELECT * INTO prior FROM paper_ledger.recovery_journal
       WHERE environment=p_environment AND sleeve_id=p_sleeve_id AND event_id=rid;
    IF FOUND THEN
        IF prior.reservation_id<>p_reservation_id OR prior.recovery_intent_digest<>p_recovery_intent_digest
            OR prior.record_digest<>raw_digest OR prior.record_json<>p_record_json
            OR prior.previous_digest IS DISTINCT FROM p_previous_digest THEN
            RAISE EXCEPTION 'conflicting recovery event identity' USING ERRCODE='23505';
        END IF;
        RETURN false;
    END IF;
    SELECT * INTO last_record FROM paper_ledger.recovery_journal WHERE environment=p_environment
       AND sleeve_id=p_sleeve_id AND reservation_id=p_reservation_id ORDER BY sequence DESC LIMIT 1;
    IF FOUND THEN
        IF seq<>last_record.sequence+1 OR observed<last_record.observed_at
           OR last_record.record_digest IS DISTINCT FROM p_previous_digest
           OR last_record.recovery_intent_digest<>p_recovery_intent_digest
           OR (last_record.record_json::jsonb->>'kind')='reconciliation_confirmed' THEN
            RAISE EXCEPTION 'recovery predecessor or chronology mismatch' USING ERRCODE='55000';
        END IF;
    ELSIF seq<>1 OR p_previous_digest IS NOT NULL THEN
        RAISE EXCEPTION 'recovery journal must start at its first record' USING ERRCODE='55000';
    END IF;
    IF EXISTS(SELECT 1 FROM paper_ledger.settlements WHERE environment=p_environment
       AND sleeve_id=p_sleeve_id AND reservation_id=p_reservation_id) THEN
        RAISE EXCEPTION 'recovery journal already settled' USING ERRCODE='55000';
    END IF;
    UPDATE paper_ledger.sleeves SET recovery_revision=recovery_revision+1
      WHERE environment=p_environment AND sleeve_id=p_sleeve_id;
    INSERT INTO paper_ledger.recovery_journal VALUES
        (p_environment,p_sleeve_id,p_reservation_id,p_candidate_digest,p_commitment_aud,
         p_recovery_intent_digest,seq,rid,observed,p_previous_digest,raw_digest,p_record_json);
    RETURN true;
END;
$$;
-- An unresolved hypothetical attempt blocks new exposure for its sleeve.
-- A confirmed control record alone cannot establish durable settlement.
ALTER FUNCTION paper_ledger.consume_bound_authorization(text,text,text,text,text,bigint,bigint,numeric,text)
 RENAME TO consume_bound_authorization_pre_recovery;
REVOKE EXECUTE ON FUNCTION paper_ledger.consume_bound_authorization_pre_recovery(text,text,text,text,text,bigint,bigint,numeric,text)
 FROM ai_quant_paper_admitter;
CREATE FUNCTION paper_ledger.consume_bound_authorization(
    p_environment text,p_sleeve_id text,p_authorization_id text,p_reservation_id text,
    p_intent_digest text,p_version bigint,p_epoch bigint,p_commitment_aud numeric,p_candidate_json text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,paper_ledger,pg_temp AS $$
BEGIN
    PERFORM paper_ledger.lock_authority_scope(p_environment,p_sleeve_id);
    IF NOT EXISTS(SELECT 1 FROM paper_ledger.authorization_consumptions
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id AND authorization_id=p_authorization_id)
       AND EXISTS(SELECT 1 FROM paper_ledger.recovery_journal j
          LEFT JOIN paper_ledger.settlements t USING(environment,sleeve_id,reservation_id)
          WHERE j.environment=p_environment AND j.sleeve_id=p_sleeve_id AND t.reservation_id IS NULL) THEN
        RAISE EXCEPTION 'paper sleeve has an unresolved recovery journal' USING ERRCODE='55000';
    END IF;
    RETURN paper_ledger.consume_bound_authorization_pre_recovery(p_environment,p_sleeve_id,p_authorization_id,
        p_reservation_id,p_intent_digest,p_version,p_epoch,p_commitment_aud,p_candidate_json);
END;
$$;
REVOKE ALL ON FUNCTION paper_ledger.consume_bound_authorization(text,text,text,text,text,bigint,bigint,numeric,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION paper_ledger.consume_bound_authorization(text,text,text,text,text,bigint,bigint,numeric,text)
 TO ai_quant_paper_admitter;

CREATE ROLE ai_quant_paper_recovery_recorder NOLOGIN NOINHERIT;
REVOKE ALL ON paper_ledger.recovery_journal FROM PUBLIC;
REVOKE ALL ON FUNCTION paper_ledger.append_recovery_record(text,text,text,text,numeric,text,text,text) FROM PUBLIC;
GRANT USAGE ON SCHEMA paper_ledger TO ai_quant_paper_recovery_recorder;
GRANT SELECT ON paper_ledger.recovery_journal TO ai_quant_paper_recovery_recorder;
GRANT EXECUTE ON FUNCTION paper_ledger.append_recovery_record(text,text,text,text,numeric,text,text,text)
 TO ai_quant_paper_recovery_recorder;
COMMIT;
