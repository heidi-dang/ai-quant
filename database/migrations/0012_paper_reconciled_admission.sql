-- Separately scoped PAPER fixture admission requiring a current independent
-- ledger reconciliation pin. This is no external valuation, owner identity,
-- production risk certification or order execution capability. Legacy owner
-- and fixture admission paths remain for prior tests; this new role cannot
-- invoke them, issue grants, reconcile its own data or mutate tables directly.
BEGIN;
DO $$
BEGIN
    IF current_setting('listen_addresses') <> '' OR
       current_setting('unix_socket_directories') !~ '^/tmp/ai-quant-((pg|driver)\.[A-Za-z0-9]+|role-[A-Za-z0-9_-]+)/socket$'
       OR current_database() NOT IN ('postgres','ai_quant_paper_fixture','ai_quant_paper_authority_fixture') THEN
        RAISE EXCEPTION 'reconciled admission requires a private non-listening paper fixture cluster';
    END IF;
END;
$$;

ALTER TABLE paper_ledger.authorizations ADD UNIQUE
    (environment,sleeve_id,authorization_id,reservation_id,intent_digest,
     commitment_aud,mandate_version,epoch);
ALTER TABLE paper_ledger.authorization_consumptions ADD UNIQUE
    (environment,sleeve_id,authorization_id,reservation_id,intent_digest,commitment_aud,consumed_at);
ALTER TABLE paper_ledger.risk_snapshots ADD UNIQUE
    (environment,sleeve_id,snapshot_id,version,state_revision,snapshot_digest,state_digest,
     reconciliation_evidence_digest,observed_at,expires_at);

CREATE TABLE paper_ledger.reconciled_admission_receipts (
    environment text NOT NULL CHECK(environment='paper'),
    sleeve_id text NOT NULL,
    authorization_id text NOT NULL,
    reservation_id text NOT NULL,
    intent_digest text NOT NULL CHECK(intent_digest ~ '^[a-f0-9]{64}$'),
    candidate_json text NOT NULL CHECK(octet_length(candidate_json) BETWEEN 1 AND 65536),
    commitment_aud paper_ledger.aud_amount NOT NULL CHECK(commitment_aud>0),
    mandate_version bigint NOT NULL CHECK(mandate_version>0),
    epoch bigint NOT NULL CHECK(epoch>0),
    snapshot_id text NOT NULL,
    snapshot_version bigint NOT NULL CHECK(snapshot_version>0),
    snapshot_state_revision bigint NOT NULL CHECK(snapshot_state_revision>0),
    snapshot_digest text NOT NULL CHECK(snapshot_digest ~ '^[a-f0-9]{64}$'),
    state_digest text NOT NULL CHECK(state_digest ~ '^[a-f0-9]{64}$'),
    reconciliation_evidence_digest text NOT NULL CHECK(reconciliation_evidence_digest ~ '^[a-f0-9]{64}$'),
    snapshot_observed_at timestamptz NOT NULL CHECK(isfinite(snapshot_observed_at)),
    snapshot_expires_at timestamptz NOT NULL CHECK(isfinite(snapshot_expires_at)),
    consumed_at timestamptz NOT NULL CHECK(isfinite(consumed_at)),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(environment,sleeve_id,authorization_id),
    UNIQUE(environment,sleeve_id,reservation_id),
    UNIQUE(environment,sleeve_id,intent_digest),
    UNIQUE(environment,sleeve_id,snapshot_id),
    FOREIGN KEY(environment,sleeve_id,authorization_id,reservation_id,intent_digest,
                commitment_aud,mandate_version,epoch)
        REFERENCES paper_ledger.authorizations(environment,sleeve_id,authorization_id,reservation_id,
                   intent_digest,commitment_aud,mandate_version,epoch),
    FOREIGN KEY(environment,sleeve_id,authorization_id,reservation_id,intent_digest,
                commitment_aud,consumed_at)
        REFERENCES paper_ledger.authorization_consumptions(environment,sleeve_id,authorization_id,
                   reservation_id,intent_digest,commitment_aud,consumed_at),
    FOREIGN KEY(environment,sleeve_id,snapshot_id,snapshot_version,snapshot_state_revision,
                snapshot_digest,state_digest,reconciliation_evidence_digest,snapshot_observed_at,snapshot_expires_at)
        REFERENCES paper_ledger.risk_snapshots(environment,sleeve_id,snapshot_id,version,state_revision,
                   snapshot_digest,state_digest,reconciliation_evidence_digest,observed_at,expires_at),
    CHECK(intent_digest=encode(sha256(convert_to(candidate_json,'UTF8')),'hex')),
    CHECK(snapshot_observed_at<=consumed_at AND consumed_at<=recorded_at
          AND recorded_at<snapshot_expires_at)
);
CREATE TRIGGER reconciled_admission_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
ON paper_ledger.reconciled_admission_receipts FOR EACH STATEMENT EXECUTE FUNCTION paper_ledger.reject_audit_rewrite();
CREATE TRIGGER reconciled_admission_revision AFTER INSERT
ON paper_ledger.reconciled_admission_receipts FOR EACH ROW EXECUTE FUNCTION paper_ledger.bump_related_risk_revision();

CREATE FUNCTION paper_ledger.consume_reconciled_authorization(
    p_environment text,p_sleeve_id text,p_authorization_id text,p_reservation_id text,
    p_intent_digest text,p_version bigint,p_epoch bigint,p_commitment_aud numeric,p_candidate_json text,
    p_snapshot_id text,p_snapshot_version bigint,p_snapshot_state_revision bigint,p_snapshot_digest text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,paper_ledger,pg_temp AS $$
DECLARE
    prior paper_ledger.reconciled_admission_receipts%ROWTYPE;
    grant_row paper_ledger.authorizations%ROWTYPE;
    saved paper_ledger.risk_snapshots%ROWTYPE;
    mandate_row paper_ledger.mandates%ROWTYPE;
    consumption paper_ledger.authorization_consumptions%ROWTYPE;
    candidate jsonb;
    candidate_snapshot jsonb;
    verified_state jsonb;
    balance jsonb;
    deadline timestamptz;
    created boolean;
BEGIN
    PERFORM paper_ledger.lock_authority_scope(p_environment,p_sleeve_id);
    PERFORM paper_ledger.validate_authorization_binding(p_authorization_id,p_reservation_id,
        p_intent_digest,p_version,p_epoch,p_commitment_aud);
    IF p_candidate_json IS NULL OR octet_length(p_candidate_json) NOT BETWEEN 1 AND 65536
       OR encode(sha256(convert_to(p_candidate_json,'UTF8')),'hex')<>p_intent_digest
       OR p_snapshot_id IS NULL OR p_snapshot_id !~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$'
       OR p_snapshot_version IS NULL OR p_snapshot_version<=0
       OR p_snapshot_state_revision IS NULL OR p_snapshot_state_revision<=0
       OR p_snapshot_digest IS NULL OR p_snapshot_digest !~ '^[a-f0-9]{64}$' THEN
        RAISE EXCEPTION 'invalid reconciled admission binding' USING ERRCODE='22023';
    END IF;
    candidate:=p_candidate_json::jsonb;
    IF paper_ledger.canonical_event_json(candidate)<>p_candidate_json OR jsonb_typeof(candidate)<>'object' THEN
        RAISE EXCEPTION 'invalid reconciled candidate preimage' USING ERRCODE='22023';
    END IF;

    -- An existing exact receipt only acknowledges historical consumption.
    -- Do not convert legacy consumption into a reconciled receipt, and never
    -- allow a changed pin to acquire a second admission.
    SELECT * INTO prior FROM paper_ledger.reconciled_admission_receipts
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id AND authorization_id=p_authorization_id;
    IF FOUND THEN
        IF prior.reservation_id<>p_reservation_id OR prior.intent_digest<>p_intent_digest
           OR prior.candidate_json<>p_candidate_json OR prior.commitment_aud<>p_commitment_aud
           OR prior.mandate_version<>p_version OR prior.epoch<>p_epoch
           OR prior.snapshot_id<>p_snapshot_id OR prior.snapshot_version<>p_snapshot_version
           OR prior.snapshot_state_revision<>p_snapshot_state_revision OR prior.snapshot_digest<>p_snapshot_digest THEN
            RAISE EXCEPTION 'conflicting reconciled admission receipt' USING ERRCODE='23505';
        END IF;
        RETURN false;
    END IF;
    IF EXISTS(SELECT 1 FROM paper_ledger.authorization_consumptions
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id
        AND (authorization_id=p_authorization_id OR reservation_id=p_reservation_id OR intent_digest=p_intent_digest)) THEN
        RAISE EXCEPTION 'existing consumption lacks matching reconciled admission receipt' USING ERRCODE='23505';
    END IF;
    IF EXISTS(SELECT 1 FROM paper_ledger.reconciled_admission_receipts
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id AND snapshot_id=p_snapshot_id) THEN
        RAISE EXCEPTION 'risk snapshot is already consumed for admission' USING ERRCODE='55000';
    END IF;

    SELECT * INTO grant_row FROM paper_ledger.authorizations WHERE environment=p_environment
        AND sleeve_id=p_sleeve_id AND authorization_id=p_authorization_id;
    IF NOT FOUND OR grant_row.reservation_id<>p_reservation_id OR grant_row.intent_digest<>p_intent_digest
       OR grant_row.mandate_version<>p_version OR grant_row.epoch<>p_epoch
       OR grant_row.commitment_aud<>p_commitment_aud THEN
        RAISE EXCEPTION 'missing or conflicting reconciled authorization binding' USING ERRCODE='22023';
    END IF;
    mandate_row:=paper_ledger.current_mandate(p_environment,p_sleeve_id,p_version,p_epoch);
    IF grant_row.expires_at<=clock_timestamp() THEN
        RAISE EXCEPTION 'paper authorization expired' USING ERRCODE='55000';
    END IF;

    -- verify_risk_snapshot locks the same row (already held), checks current
    -- latest version, revision, complete evidence, content digest and expiry.
    -- The verified ledger cannot change before reservation and receipt commit.
    verified_state:=paper_ledger.verify_risk_snapshot(p_environment,p_sleeve_id,p_snapshot_id,
                     p_snapshot_version,p_snapshot_state_revision,p_snapshot_digest)::jsonb;
    SELECT * INTO saved FROM paper_ledger.risk_snapshots WHERE environment=p_environment
        AND sleeve_id=p_sleeve_id AND snapshot_id=p_snapshot_id;
    IF NOT FOUND OR saved.observed_at<grant_row.authorized_at OR saved.recorded_at<grant_row.authorized_at
       OR saved.unknown_liabilities OR saved.outstanding_liabilities_aud<>0 OR NOT saved.ledger_reconciled THEN
        RAISE EXCEPTION 'reconciliation does not bind the issued grant' USING ERRCODE='55000';
    END IF;
    -- Scope, amounts and exact original planned risk match the locked
    -- reconciled ledger, not just a caller assertion. No rounded bridge is
    -- accepted. Unvalued held positions cannot supply equity for expansion.
    candidate_snapshot:=candidate->'snapshot';
    balance:=verified_state->'balance';
    IF verified_state->>'valuation_status' IS DISTINCT FROM 'not_applicable' THEN
        RAISE EXCEPTION 'reconciled paper position lacks independent valuation' USING ERRCODE='55000';
    END IF;
    IF candidate_snapshot->'scope' IS DISTINCT FROM verified_state->'scope'
       OR candidate_snapshot->'reconciled' IS DISTINCT FROM 'true'::jsonb
       OR candidate_snapshot->'unknown_commitments' IS DISTINCT FROM 'false'::jsonb
       OR paper_ledger.position_number(candidate_snapshot->'available_cash_aud',8)
            <>paper_ledger.position_number(balance->'available_cash_aud',16)
       OR paper_ledger.position_number(candidate_snapshot->'committed_capital_aud',8)
            <>paper_ledger.position_number(balance->'committed_capital_aud',16)
       OR paper_ledger.position_number(candidate_snapshot->'open_planned_risk_aud',8)
            <>paper_ledger.position_number(verified_state->'original_open_planned_risk_aud',16)
       OR paper_ledger.position_number(candidate_snapshot->'equity_aud',8)
            >paper_ledger.position_number(balance->'cash_balance_aud',16)
       OR paper_ledger.position_timestamp(candidate_snapshot->'observed_at')>saved.observed_at THEN
        RAISE EXCEPTION 'candidate differs from independent reconciled paper ledger' USING ERRCODE='55000';
    END IF;

    deadline:=least(saved.expires_at,grant_row.expires_at,mandate_row.expires_at,
        paper_ledger.position_timestamp(candidate#>'{order,proposal,expires_at}'),
        paper_ledger.position_timestamp(candidate#>'{order,proposal,observed_at}')+interval '60 seconds',
        paper_ledger.position_timestamp(candidate_snapshot->'observed_at')+interval '60 seconds',
        paper_ledger.position_timestamp(candidate->'instrument_observed_at')+interval '60 seconds',
        paper_ledger.position_timestamp(candidate#>'{order,created_at}')+interval '60 seconds');
    IF clock_timestamp()>=deadline THEN
        RAISE EXCEPTION 'reconciled admission expired before reservation' USING ERRCODE='55000';
    END IF;
    created:=paper_ledger.consume_bound_authorization(p_environment,p_sleeve_id,p_authorization_id,
        p_reservation_id,p_intent_digest,p_version,p_epoch,p_commitment_aud,p_candidate_json);
    IF created IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'reconciled admission did not create an exact consumption' USING ERRCODE='55000';
    END IF;
    SELECT * INTO consumption FROM paper_ledger.authorization_consumptions WHERE environment=p_environment
        AND sleeve_id=p_sleeve_id AND authorization_id=p_authorization_id;
    IF NOT FOUND OR consumption.reservation_id<>p_reservation_id OR consumption.intent_digest<>p_intent_digest
       OR consumption.commitment_aud<>p_commitment_aud OR clock_timestamp()>=deadline THEN
        RAISE EXCEPTION 'reconciled admission consumption mismatch or expiry' USING ERRCODE='55000';
    END IF;
    INSERT INTO paper_ledger.reconciled_admission_receipts
        (environment,sleeve_id,authorization_id,reservation_id,intent_digest,candidate_json,commitment_aud,
         mandate_version,epoch,snapshot_id,snapshot_version,snapshot_state_revision,snapshot_digest,state_digest,
         reconciliation_evidence_digest,snapshot_observed_at,snapshot_expires_at,consumed_at)
        VALUES(p_environment,p_sleeve_id,p_authorization_id,p_reservation_id,p_intent_digest,p_candidate_json,
         p_commitment_aud,p_version,p_epoch,p_snapshot_id,p_snapshot_version,p_snapshot_state_revision,
         p_snapshot_digest,saved.state_digest,saved.reconciliation_evidence_digest,saved.observed_at,
         saved.expires_at,consumption.consumed_at);
    IF clock_timestamp()>=deadline THEN
        RAISE EXCEPTION 'reconciled admission expired during receipt recording' USING ERRCODE='55000';
    END IF;
    RETURN true;
END;
$$;

CREATE ROLE ai_quant_paper_reconciled_admitter NOLOGIN NOINHERIT;
REVOKE ALL ON paper_ledger.reconciled_admission_receipts FROM PUBLIC;
REVOKE ALL ON FUNCTION paper_ledger.consume_reconciled_authorization(
    text,text,text,text,text,bigint,bigint,numeric,text,text,bigint,bigint,text) FROM PUBLIC;
GRANT USAGE ON SCHEMA paper_ledger TO ai_quant_paper_reconciled_admitter;
GRANT EXECUTE ON FUNCTION paper_ledger.consume_reconciled_authorization(
    text,text,text,text,text,bigint,bigint,numeric,text,text,bigint,bigint,text)
    TO ai_quant_paper_reconciled_admitter;
GRANT SELECT ON paper_ledger.reconciled_admission_receipts TO ai_quant_paper_reconciled_admitter;
COMMIT;
