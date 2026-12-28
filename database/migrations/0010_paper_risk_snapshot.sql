-- Durable, independently attested PAPER fixture ledger observations.
-- No market valuation, external source authentication or admission authority is
-- derived from acquisition cost or from a digest. The independent fixture
-- reconciler must supply its exact observed state and source evidence digest;
-- verification here is equality with the locked ledger, not source provenance.
BEGIN;
DO $$
BEGIN
    IF current_setting('listen_addresses') <> '' OR
       current_setting('unix_socket_directories') !~ '^/tmp/ai-quant-((pg|driver)\.[A-Za-z0-9]+|role-[A-Za-z0-9_-]+)/socket$'
       OR current_database() NOT IN ('postgres','ai_quant_paper_fixture',
          'ai_quant_paper_authority_fixture','ai_quant_paper_position_fixture') THEN
        RAISE EXCEPTION 'paper risk snapshot migration requires a private non-listening fixture cluster';
    END IF;
END;
$$;

-- A scope revision is intentionally conservative: every sleeve write and every
-- append to its related financial/evidence records advances it transactionally.
-- Existing rows start at revision one; legacy evidence values remain unchanged.
ALTER TABLE paper_ledger.sleeves
    ADD COLUMN risk_state_revision bigint NOT NULL DEFAULT 1 CHECK (risk_state_revision>0),
    ADD COLUMN risk_state_changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    ADD COLUMN risk_snapshot_generation bigint NOT NULL DEFAULT 0 CHECK(risk_snapshot_generation>=0);

CREATE FUNCTION paper_ledger.bump_sleeve_risk_revision() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,paper_ledger,pg_temp AS $$
BEGIN
    -- Snapshot writes must fence stale repeatable-read transactions but must
    -- not invalidate the very financial revision they just reconciled.
    IF NEW.risk_snapshot_generation=OLD.risk_snapshot_generation+1
       AND (to_jsonb(NEW)-ARRAY['risk_snapshot_generation','risk_state_revision','risk_state_changed_at'])
           IS NOT DISTINCT FROM
           (to_jsonb(OLD)-ARRAY['risk_snapshot_generation','risk_state_revision','risk_state_changed_at']) THEN
        NEW.risk_state_revision:=OLD.risk_state_revision;
        NEW.risk_state_changed_at:=OLD.risk_state_changed_at;
    ELSE
        NEW.risk_state_revision:=OLD.risk_state_revision+1;
        NEW.risk_state_changed_at:=clock_timestamp();
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER risk_state_revision_on_sleeve BEFORE UPDATE ON paper_ledger.sleeves
FOR EACH ROW EXECUTE FUNCTION paper_ledger.bump_sleeve_risk_revision();

CREATE FUNCTION paper_ledger.bump_related_risk_revision() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,paper_ledger,pg_temp AS $$
BEGIN
    UPDATE paper_ledger.sleeves SET risk_state_revision=risk_state_revision
        WHERE environment=NEW.environment AND sleeve_id=NEW.sleeve_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'risk revision scope missing' USING ERRCODE='55000';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER risk_revision_reservation AFTER INSERT ON paper_ledger.reservations
FOR EACH ROW EXECUTE FUNCTION paper_ledger.bump_related_risk_revision();
CREATE TRIGGER risk_revision_settlement AFTER INSERT ON paper_ledger.settlements
FOR EACH ROW EXECUTE FUNCTION paper_ledger.bump_related_risk_revision();
CREATE TRIGGER risk_revision_events AFTER INSERT ON paper_ledger.event_inbox
FOR EACH ROW EXECUTE FUNCTION paper_ledger.bump_related_risk_revision();
CREATE TRIGGER risk_revision_bound AFTER INSERT ON paper_ledger.bound_risk_receipts
FOR EACH ROW EXECUTE FUNCTION paper_ledger.bump_related_risk_revision();
CREATE TRIGGER risk_revision_position AFTER INSERT ON paper_ledger.position_acquisitions
FOR EACH ROW EXECUTE FUNCTION paper_ledger.bump_related_risk_revision();
CREATE TRIGGER risk_revision_fill AFTER INSERT ON paper_ledger.position_fill_identities
FOR EACH ROW EXECUTE FUNCTION paper_ledger.bump_related_risk_revision();
CREATE TRIGGER risk_revision_mandate AFTER INSERT ON paper_ledger.mandates
FOR EACH ROW EXECUTE FUNCTION paper_ledger.bump_related_risk_revision();
CREATE TRIGGER risk_revision_authority AFTER INSERT OR UPDATE ON paper_ledger.authority_state
FOR EACH ROW EXECUTE FUNCTION paper_ledger.bump_related_risk_revision();
CREATE TRIGGER risk_revision_revocation AFTER INSERT ON paper_ledger.mandate_revocations
FOR EACH ROW EXECUTE FUNCTION paper_ledger.bump_related_risk_revision();
CREATE TRIGGER risk_revision_grant AFTER INSERT ON paper_ledger.authorizations
FOR EACH ROW EXECUTE FUNCTION paper_ledger.bump_related_risk_revision();
CREATE TRIGGER risk_revision_consumption AFTER INSERT ON paper_ledger.authorization_consumptions
FOR EACH ROW EXECUTE FUNCTION paper_ledger.bump_related_risk_revision();

CREATE FUNCTION paper_ledger.risk_snapshot_time(p_time timestamptz) RETURNS text
LANGUAGE sql IMMUTABLE STRICT SET search_path=pg_catalog,paper_ledger,pg_temp AS $$
    SELECT to_char(p_time AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
$$;

-- Read exact current accounting evidence, not an equity mark. All inputs are
-- actual rows from the same locked sleeve revision. Historical legacy orders
-- lacking independent risk or confirmed position evidence are not guessed.
CREATE FUNCTION paper_ledger.read_risk_state(p_environment text,p_sleeve_id text)
RETURNS TABLE(state_revision bigint,state_json text,state_digest text,complete boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,paper_ledger,pg_temp AS $$
DECLARE
    s paper_ledger.sleeves%ROWTYPE;
    r paper_ledger.reservations%ROWTYPE;
    b paper_ledger.bound_risk_receipts%ROWTYPE;
    c paper_ledger.authorization_receipts%ROWTYPE;
    t paper_ledger.settlements%ROWTYPE;
    p paper_ledger.position_acquisitions%ROWTYPE;
    a paper_ledger.authority_state%ROWTYPE;
    m paper_ledger.mandates%ROWTYPE;
    has_risk boolean;
    has_authorization boolean;
    has_settlement boolean;
    has_position boolean;
    active boolean;
    position_count bigint:=0;
    event_count bigint;
    event_hash text;
    fill_count bigint;
    fill_hash text;
    order_count bigint;
    total_events bigint;
    recovery_count bigint:=0;
    recovery_hash text:=encode(sha256(convert_to('','UTF8')),'hex');
    recovery_unresolved boolean:=false;
    expected_reserved numeric:=0;
    expected_consumed numeric:=0;
    position_cost numeric:=0;
    open_risk numeric:=0;
    gross_notional numeric:=0;
    order_rows jsonb:='[]'::jsonb;
    reasons jsonb:='[]'::jsonb;
    risk_body jsonb;
    authorization_body jsonb;
    settlement_body jsonb;
    position_body jsonb;
    authority_body jsonb:=NULL;
    body jsonb;
BEGIN
    s:=paper_ledger.lock_authority_scope(p_environment,p_sleeve_id);
    SELECT count(*) INTO order_count FROM paper_ledger.reservations
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id;
    SELECT count(*) INTO total_events FROM paper_ledger.event_inbox
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id;
    IF order_count>1000 OR total_events>10000 THEN
        RAISE EXCEPTION 'risk snapshot fixture evidence bound exceeded' USING ERRCODE='22023';
    END IF;
    SELECT * INTO a FROM paper_ledger.authority_state
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id;
    IF FOUND THEN
        SELECT * INTO m FROM paper_ledger.mandates
            WHERE environment=p_environment AND sleeve_id=p_sleeve_id AND version=a.version;
        authority_body:=jsonb_build_object('version',a.version,'epoch',a.epoch,'active',a.active,
            'mandate_epoch',m.epoch,'mandate_expires_at',paper_ledger.risk_snapshot_time(m.expires_at),
            'minimum_probability',m.p_min::text,'capital_aud',m.capital_aud::text,
            'max_notional_pct',m.max_notional_pct::text,'max_loss_pct',m.max_loss_pct::text);
    END IF;

    FOR r IN SELECT * FROM paper_ledger.reservations WHERE environment=p_environment
        AND sleeve_id=p_sleeve_id ORDER BY reservation_id COLLATE "C" LOOP
        SELECT * INTO b FROM paper_ledger.bound_risk_receipts WHERE environment=p_environment
            AND sleeve_id=p_sleeve_id AND reservation_id=r.reservation_id;
        has_risk:=FOUND;
        SELECT * INTO c FROM paper_ledger.authorization_receipts WHERE environment=p_environment
            AND sleeve_id=p_sleeve_id AND reservation_id=r.reservation_id;
        has_authorization:=FOUND;
        SELECT * INTO t FROM paper_ledger.settlements WHERE environment=p_environment
            AND sleeve_id=p_sleeve_id AND reservation_id=r.reservation_id;
        has_settlement:=FOUND;
        SELECT * INTO p FROM paper_ledger.position_acquisitions WHERE environment=p_environment
            AND sleeve_id=p_sleeve_id AND reservation_id=r.reservation_id;
        has_position:=FOUND;
        SELECT count(*),encode(sha256(convert_to(coalesce(string_agg(
            event_id::text||':'||source_seq::text||':'||envelope_digest||':'||payload_digest,
            ',' ORDER BY source_seq),''),'UTF8')),'hex')
          INTO event_count,event_hash FROM paper_ledger.event_inbox
          WHERE environment=p_environment AND sleeve_id=p_sleeve_id
          AND reservation_id=r.reservation_id;
        SELECT count(*),encode(sha256(convert_to(coalesce(string_agg(
            fill_id||':'||event_id::text||':'||envelope_digest||':'||payload_digest,
            ',' ORDER BY fill_id COLLATE "C"),''),'UTF8')),'hex')
          INTO fill_count,fill_hash FROM paper_ledger.position_fill_identities
          WHERE environment=p_environment AND sleeve_id=p_sleeve_id
          AND reservation_id=r.reservation_id;

        risk_body:=NULL; authorization_body:=NULL; settlement_body:=NULL; position_body:=NULL;
        IF has_authorization THEN
            authorization_body:=jsonb_build_object('authorization_id',c.authorization_id,
                'reservation_id',c.reservation_id,'intent_digest',c.intent_digest,
                'mandate_version',c.mandate_version,'epoch',c.epoch,
                'expires_at',paper_ledger.risk_snapshot_time(c.expires_at),
                'commitment_aud',c.commitment_aud::text,
                'authorized_at',paper_ledger.risk_snapshot_time(c.authorized_at),
                'consumed_at',paper_ledger.risk_snapshot_time(c.consumed_at));
        END IF;
        active:=NOT has_settlement OR t.spend_aud+t.fee_aud>0;
        IF active AND (NOT has_authorization OR c.intent_digest IS DISTINCT FROM r.proposal_digest
             OR c.commitment_aud IS DISTINCT FROM r.commitment_aud) THEN
            reasons:=reasons||jsonb_build_array(jsonb_build_object(
                'order_id',r.reservation_id,'reason','missing_bound_authorization'));
        END IF;
        IF has_risk THEN
            risk_body:=jsonb_build_object('intent_digest',b.intent_digest,'commitment_aud',b.commitment_aud::text,
                'proposal_id',b.proposal_id,'position_group_id',b.position_group_id,'symbol',b.symbol,
                'notional_aud',b.notional_aud::text,'planned_loss_aud',b.planned_loss_aud::text);
            IF b.intent_digest<>r.proposal_digest OR b.commitment_aud<>r.commitment_aud
               OR b.notional_aud<=0 OR b.planned_loss_aud<=0
               OR b.notional_aud>b.commitment_aud OR b.planned_loss_aud>b.commitment_aud
               OR b.symbol !~ '^[A-Z0-9][A-Z0-9.-]{0,31}/AUD$' OR b.symbol='AUD/AUD'
               OR b.proposal_id !~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$'
               OR b.position_group_id !~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$' THEN
                reasons:=reasons||jsonb_build_array(jsonb_build_object(
                    'order_id',r.reservation_id,'reason','invalid_bound_risk'));
            END IF;
            IF active THEN
                open_risk:=open_risk+b.planned_loss_aud;
                gross_notional:=gross_notional+b.notional_aud;
            END IF;
        ELSIF active THEN
            reasons:=reasons||jsonb_build_array(jsonb_build_object(
                'order_id',r.reservation_id,'reason','untracked_active_risk'));
        END IF;
        IF has_settlement THEN
            expected_consumed:=expected_consumed+t.spend_aud+t.fee_aud;
            settlement_body:=jsonb_build_object('settlement_id',t.settlement_id,'evidence_digest',t.evidence_digest,
                'terminal_status',t.terminal_status,'commitment_aud',t.commitment_aud::text,
                'spend_aud',t.spend_aud::text,'fee_aud',t.fee_aud::text,
                'released_cash_aud',t.released_cash_aud::text,
                'created_at',paper_ledger.risk_snapshot_time(t.created_at));
            IF t.spend_aud+t.fee_aud=0 THEN
                -- 0006 verifies positive acquisition replay only; no
                -- independently stored zero-settlement replay receipt exists.
                reasons:=reasons||jsonb_build_array(jsonb_build_object(
                    'order_id',r.reservation_id,'reason','unverified_zero_settlement'));
            ELSIF NOT has_position THEN
                reasons:=reasons||jsonb_build_array(jsonb_build_object(
                    'order_id',r.reservation_id,'reason','missing_confirmed_position'));
            END IF;
        ELSE
            expected_reserved:=expected_reserved+r.commitment_aud;
            IF event_count>0 THEN
                reasons:=reasons||jsonb_build_array(jsonb_build_object(
                    'order_id',r.reservation_id,'reason','unresolved_order_events'));
            END IF;
        END IF;
        IF has_position THEN
            position_count:=position_count+1;
            position_cost:=position_cost+p.principal_aud+p.fee_aud;
            position_body:=jsonb_build_object('settlement_id',p.settlement_id,
                'terminal_event_id',p.terminal_event_id::text,
                'terminal_envelope_digest',p.terminal_envelope_digest,'terminal_payload_digest',p.terminal_payload_digest,
                'intent_digest',p.intent_digest,'replay_digest',p.replay_digest,
                'settlement_evidence_digest',p.settlement_evidence_digest,'venue',p.venue,'symbol',p.symbol,
                'quantity',p.quantity::text,'commitment_aud',p.commitment_aud::text,
                'principal_aud',p.principal_aud::text,'fee_aud',p.fee_aud::text,'total_cost_aud',p.total_cost_aud::text,
                'acquired_at',paper_ledger.risk_snapshot_time(p.acquired_at),
                'recorded_at',paper_ledger.risk_snapshot_time(p.recorded_at),
                'fill_count',fill_count,'fill_evidence_digest',fill_hash);
            IF NOT has_settlement OR NOT has_risk OR fill_count=0
               OR p.symbol IS DISTINCT FROM b.symbol
               OR p.intent_json::jsonb#>>'{order,proposal,proposal_id}' IS DISTINCT FROM b.proposal_id
               OR p.intent_json::jsonb#>>'{order,proposal,position_group_id}' IS DISTINCT FROM b.position_group_id
               OR paper_ledger.position_number(p.intent_json::jsonb#>'{risk,notional_aud}',16,true)<>b.notional_aud
               OR paper_ledger.position_number(p.intent_json::jsonb#>'{risk,planned_loss_aud}',16,true)<>b.planned_loss_aud
               OR p.principal_aud<>t.spend_aud OR p.fee_aud<>t.fee_aud THEN
                reasons:=reasons||jsonb_build_array(jsonb_build_object(
                    'order_id',r.reservation_id,'reason','position_risk_binding_mismatch'));
            END IF;
        END IF;
        order_rows:=order_rows||jsonb_build_array(jsonb_build_object(
            'order_id',r.reservation_id,'intent_digest',r.proposal_digest,'commitment_aud',r.commitment_aud::text,
            'reserved_at',paper_ledger.risk_snapshot_time(r.created_at),'active',active,
            'event_count',event_count,'event_evidence_digest',event_hash,
            'authorization',authorization_body,'risk',risk_body,'settlement',settlement_body,'position',position_body));
    END LOOP;

    IF expected_reserved<>s.reserved_cash_aud OR expected_consumed<>s.consumed_cash_aud
       OR position_cost<>s.consumed_cash_aud THEN
        reasons:=reasons||jsonb_build_array(jsonb_build_object('reason','ledger_projection_mismatch'));
    END IF;
    -- Optional later recovery migration. Static, schema-qualified SQL is
    -- evaluated only when that table exists. A journal's terminal proof is
    -- not a settlement: actual missing settlement keeps this scope blocked.
    IF to_regclass('paper_ledger.recovery_journal') IS NOT NULL THEN
        SELECT count(*) INTO recovery_count FROM paper_ledger.recovery_journal j
            WHERE j.environment=p_environment AND j.sleeve_id=p_sleeve_id;
        IF recovery_count>10000 THEN
            RAISE EXCEPTION 'risk snapshot recovery evidence bound exceeded' USING ERRCODE='22023';
        END IF;
        SELECT encode(sha256(convert_to(coalesce(string_agg(
            j.reservation_id||':'||j.sequence::text||':'||j.event_id::text||':'||
            coalesce(j.previous_digest,'')||':'||j.record_digest,
            ',' ORDER BY j.reservation_id COLLATE "C",j.sequence),''),'UTF8')),'hex')
            INTO recovery_hash FROM paper_ledger.recovery_journal j
            WHERE j.environment=p_environment AND j.sleeve_id=p_sleeve_id;
        recovery_unresolved:=EXISTS(SELECT 1 FROM paper_ledger.recovery_journal j
            LEFT JOIN paper_ledger.settlements settled_row USING(environment,sleeve_id,reservation_id)
            WHERE j.environment=p_environment AND j.sleeve_id=p_sleeve_id AND settled_row.reservation_id IS NULL);
        IF recovery_unresolved THEN
            reasons:=reasons||jsonb_build_array(jsonb_build_object('reason','unresolved_recovery_journal'));
        END IF;
    END IF;
    complete:=(jsonb_array_length(reasons)=0);
    state_revision:=s.risk_state_revision;
    body:=jsonb_build_object('schema_version',1,'kind','paper-ledger-risk-state',
        'scope',jsonb_build_object('environment',p_environment,'sleeve',p_sleeve_id),
        'state_revision',state_revision,'state_changed_at',paper_ledger.risk_snapshot_time(s.risk_state_changed_at),
        'balance',jsonb_build_object('opening_cash_aud',s.opening_cash_aud::text,
            'cash_balance_aud',(s.opening_cash_aud-s.consumed_cash_aud)::text,
            'reserved_cash_aud',s.reserved_cash_aud::text,'consumed_cash_aud',s.consumed_cash_aud::text,
            'available_cash_aud',(s.opening_cash_aud-s.reserved_cash_aud-s.consumed_cash_aud)::text,
            'committed_capital_aud',(s.reserved_cash_aud+s.consumed_cash_aud)::text,
            'capital_limit_aud',s.capital_limit_aud::text),
        'original_open_planned_risk_aud',open_risk::text,'original_gross_notional_aud',gross_notional::text,
        'position_cost_aud',position_cost::text,'authority',authority_body,'orders',order_rows,
        'recovery_journal',jsonb_build_object('record_count',recovery_count,'evidence_digest',recovery_hash,
                                             'unresolved',recovery_unresolved),
        'complete',complete,'incomplete_reasons',reasons,
        'valuation_status',CASE WHEN position_count=0 AND s.consumed_cash_aud=0 THEN 'not_applicable' ELSE 'unvalued' END,
        'admission_ready',false);
    state_json:=paper_ledger.canonical_event_json(body);
    IF octet_length(state_json)>4194304 THEN
        RAISE EXCEPTION 'risk snapshot wire evidence bound exceeded' USING ERRCODE='22023';
    END IF;
    state_digest:=encode(sha256(convert_to(state_json,'UTF8')),'hex');
    RETURN NEXT;
END;
$$;

CREATE TABLE paper_ledger.risk_snapshots (
    environment text NOT NULL CHECK(environment='paper'),
    sleeve_id text NOT NULL,
    snapshot_id text NOT NULL CHECK(snapshot_id ~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$'),
    version bigint NOT NULL CHECK(version>0),
    state_revision bigint NOT NULL CHECK(state_revision>0),
    observed_at timestamptz NOT NULL CHECK(isfinite(observed_at)),
    expires_at timestamptz NOT NULL CHECK(isfinite(expires_at)),
    state_json text NOT NULL CHECK(octet_length(state_json) BETWEEN 1 AND 4194304),
    state_digest text NOT NULL CHECK(state_digest ~ '^[a-f0-9]{64}$'),
    reconciliation_evidence_digest text NOT NULL CHECK(reconciliation_evidence_digest ~ '^[a-f0-9]{64}$'),
    snapshot_json text NOT NULL CHECK(octet_length(snapshot_json) BETWEEN 1 AND 4096),
    snapshot_digest text NOT NULL CHECK(snapshot_digest ~ '^[a-f0-9]{64}$'),
    unknown_liabilities boolean NOT NULL CHECK(NOT unknown_liabilities),
    outstanding_liabilities_aud paper_ledger.aud_amount NOT NULL CHECK(outstanding_liabilities_aud=0),
    ledger_reconciled boolean NOT NULL CHECK(ledger_reconciled),
    admission_ready boolean NOT NULL CHECK(NOT admission_ready),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(environment,sleeve_id,snapshot_id),
    UNIQUE(environment,sleeve_id,version),
    UNIQUE(environment,sleeve_id,reconciliation_evidence_digest),
    FOREIGN KEY(environment,sleeve_id) REFERENCES paper_ledger.sleeves(environment,sleeve_id),
    CHECK(observed_at<=recorded_at AND recorded_at<expires_at AND expires_at<=observed_at+interval '60 seconds'),
    CHECK(state_digest=encode(sha256(convert_to(state_json,'UTF8')),'hex')),
    CHECK(snapshot_digest=encode(sha256(convert_to(snapshot_json,'UTF8')),'hex'))
);
CREATE TRIGGER risk_snapshot_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON paper_ledger.risk_snapshots
FOR EACH STATEMENT EXECUTE FUNCTION paper_ledger.reject_audit_rewrite();

CREATE FUNCTION paper_ledger.bump_risk_snapshot_generation() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,paper_ledger,pg_temp AS $$
BEGIN
    UPDATE paper_ledger.sleeves SET risk_snapshot_generation=risk_snapshot_generation+1
        WHERE environment=NEW.environment AND sleeve_id=NEW.sleeve_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'risk snapshot scope missing' USING ERRCODE='55000';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER risk_snapshot_generation AFTER INSERT ON paper_ledger.risk_snapshots
FOR EACH ROW EXECUTE FUNCTION paper_ledger.bump_risk_snapshot_generation();

CREATE FUNCTION paper_ledger.record_risk_snapshot(
    p_environment text,p_sleeve_id text,p_snapshot_id text,p_version bigint,p_expected_revision bigint,
    p_observed_at timestamptz,p_expires_at timestamptz,p_state_json text,p_state_digest text,
    p_reconciliation_evidence_digest text,p_unknown_liabilities boolean,p_outstanding_liabilities_aud numeric)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,paper_ledger,pg_temp AS $$
DECLARE
    prior paper_ledger.risk_snapshots%ROWTYPE;
    sleeve_row paper_ledger.sleeves%ROWTYPE;
    current_state record;
    next_version bigint;
    header text;
    digest text;
BEGIN
    sleeve_row:=paper_ledger.lock_authority_scope(p_environment,p_sleeve_id);
    IF p_snapshot_id IS NULL OR p_snapshot_id !~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$'
       OR p_version IS NULL OR p_version<=0 OR p_expected_revision IS NULL OR p_expected_revision<=0
       OR p_observed_at IS NULL OR NOT isfinite(p_observed_at)
       OR p_expires_at IS NULL OR NOT isfinite(p_expires_at)
       OR p_state_json IS NULL OR octet_length(p_state_json) NOT BETWEEN 1 AND 4194304
       OR p_state_digest IS NULL OR p_state_digest !~ '^[a-f0-9]{64}$'
       OR p_state_digest<>encode(sha256(convert_to(p_state_json,'UTF8')),'hex')
       OR p_reconciliation_evidence_digest IS NULL OR p_reconciliation_evidence_digest !~ '^[a-f0-9]{64}$'
       OR p_unknown_liabilities IS DISTINCT FROM false
       OR p_outstanding_liabilities_aud IS DISTINCT FROM 0
       OR scale(p_outstanding_liabilities_aud)>16 THEN
        RAISE EXCEPTION 'invalid independent paper reconciliation evidence' USING ERRCODE='22023';
    END IF;
    SELECT * INTO prior FROM paper_ledger.risk_snapshots WHERE environment=p_environment
        AND sleeve_id=p_sleeve_id AND snapshot_id=p_snapshot_id;
    IF FOUND THEN
        IF prior.version<>p_version OR prior.state_revision<>p_expected_revision
           OR prior.observed_at<>p_observed_at OR prior.expires_at<>p_expires_at
           OR prior.state_json<>p_state_json OR prior.state_digest<>p_state_digest
           OR prior.reconciliation_evidence_digest<>p_reconciliation_evidence_digest THEN
            RAISE EXCEPTION 'conflicting risk snapshot identity' USING ERRCODE='23505';
        END IF;
        -- Historical acknowledgement only; verification never treats this as
        -- fresh reconciliation or allows new financial mutation.
        RETURN false;
    END IF;
    IF EXISTS(SELECT 1 FROM paper_ledger.risk_snapshots WHERE environment=p_environment
        AND sleeve_id=p_sleeve_id AND reconciliation_evidence_digest=p_reconciliation_evidence_digest) THEN
        RAISE EXCEPTION 'reconciliation evidence already consumed' USING ERRCODE='23505';
    END IF;
    SELECT coalesce(max(version),0)+1 INTO next_version FROM paper_ledger.risk_snapshots
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id;
    IF p_version<>next_version THEN
        RAISE EXCEPTION 'risk snapshot version conflict or gap' USING ERRCODE='23505';
    END IF;
    IF p_observed_at<sleeve_row.risk_state_changed_at OR p_observed_at>clock_timestamp() OR p_expires_at<=clock_timestamp()
       OR p_expires_at>p_observed_at+interval '60 seconds' OR p_expires_at<=p_observed_at THEN
        RAISE EXCEPTION 'stale or future risk snapshot evidence' USING ERRCODE='55000';
    END IF;
    SELECT * INTO current_state FROM paper_ledger.read_risk_state(p_environment,p_sleeve_id);
    IF current_state.state_revision<>p_expected_revision OR current_state.state_digest<>p_state_digest
       OR current_state.state_json<>p_state_json THEN
        RAISE EXCEPTION 'risk snapshot differs from locked ledger revision' USING ERRCODE='55000';
    END IF;
    IF NOT current_state.complete THEN
        RAISE EXCEPTION 'risk snapshot has unresolved accounting evidence' USING ERRCODE='55000';
    END IF;
    header:=paper_ledger.canonical_event_json(jsonb_build_object('schema_version',1,
        'kind','paper-ledger-reconciliation','scope',jsonb_build_object('environment',p_environment,'sleeve',p_sleeve_id),
        'snapshot_id',p_snapshot_id,'version',p_version,'state_revision',p_expected_revision,
        'observed_at',paper_ledger.risk_snapshot_time(p_observed_at),
        'expires_at',paper_ledger.risk_snapshot_time(p_expires_at),
        'state_digest',p_state_digest,'reconciliation_evidence_digest',p_reconciliation_evidence_digest,
        'unknown_liabilities',false,'outstanding_liabilities_aud','0','ledger_reconciled',true,'admission_ready',false));
    digest:=encode(sha256(convert_to(header,'UTF8')),'hex');
    IF clock_timestamp()>=p_expires_at THEN
        RAISE EXCEPTION 'risk snapshot expired during reconciliation' USING ERRCODE='55000';
    END IF;
    INSERT INTO paper_ledger.risk_snapshots(environment,sleeve_id,snapshot_id,version,state_revision,
        observed_at,expires_at,state_json,state_digest,reconciliation_evidence_digest,
        snapshot_json,snapshot_digest,unknown_liabilities,outstanding_liabilities_aud,ledger_reconciled,admission_ready)
        VALUES(p_environment,p_sleeve_id,p_snapshot_id,p_version,p_expected_revision,p_observed_at,p_expires_at,
            p_state_json,p_state_digest,p_reconciliation_evidence_digest,header,digest,false,0,true,false);
    IF clock_timestamp()>=p_expires_at THEN
        RAISE EXCEPTION 'risk snapshot expired during reconciliation' USING ERRCODE='55000';
    END IF;
    RETURN true;
END;
$$;

CREATE FUNCTION paper_ledger.verify_risk_snapshot(
    p_environment text,p_sleeve_id text,p_snapshot_id text,p_version bigint,
    p_expected_revision bigint,p_expected_snapshot_digest text)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,paper_ledger,pg_temp AS $$
DECLARE
    saved paper_ledger.risk_snapshots%ROWTYPE;
    current_state record;
BEGIN
    PERFORM paper_ledger.lock_authority_scope(p_environment,p_sleeve_id);
    IF p_snapshot_id IS NULL OR p_snapshot_id !~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$'
       OR p_version IS NULL OR p_version<=0 OR p_expected_revision IS NULL OR p_expected_revision<=0
       OR p_expected_snapshot_digest IS NULL OR p_expected_snapshot_digest !~ '^[a-f0-9]{64}$' THEN
        RAISE EXCEPTION 'invalid risk snapshot verification pin' USING ERRCODE='22023';
    END IF;
    SELECT * INTO saved FROM paper_ledger.risk_snapshots WHERE environment=p_environment
        AND sleeve_id=p_sleeve_id AND snapshot_id=p_snapshot_id;
    IF NOT FOUND OR saved.version<>p_version OR saved.state_revision<>p_expected_revision
       OR saved.snapshot_digest<>p_expected_snapshot_digest THEN
        RAISE EXCEPTION 'risk snapshot verification pin mismatch' USING ERRCODE='55000';
    END IF;
    IF saved.observed_at>clock_timestamp() OR saved.expires_at<=clock_timestamp()
       OR EXISTS(SELECT 1 FROM paper_ledger.risk_snapshots WHERE environment=p_environment
           AND sleeve_id=p_sleeve_id AND version>saved.version) THEN
        RAISE EXCEPTION 'risk snapshot expired or superseded' USING ERRCODE='55000';
    END IF;
    SELECT * INTO current_state FROM paper_ledger.read_risk_state(p_environment,p_sleeve_id);
    IF NOT current_state.complete OR current_state.state_revision<>saved.state_revision
       OR current_state.state_digest<>saved.state_digest OR current_state.state_json<>saved.state_json
       OR clock_timestamp()>=saved.expires_at THEN
        RAISE EXCEPTION 'risk snapshot no longer matches locked ledger' USING ERRCODE='55000';
    END IF;
    RETURN saved.state_json;
END;
$$;

CREATE ROLE ai_quant_paper_reconciler NOLOGIN NOINHERIT;
CREATE ROLE ai_quant_paper_risk_reader NOLOGIN NOINHERIT;
REVOKE ALL ON paper_ledger.risk_snapshots FROM PUBLIC;
REVOKE ALL ON FUNCTION paper_ledger.bump_sleeve_risk_revision(),paper_ledger.bump_related_risk_revision(),
    paper_ledger.risk_snapshot_time(timestamptz),paper_ledger.bump_risk_snapshot_generation(),paper_ledger.read_risk_state(text,text),
    paper_ledger.record_risk_snapshot(text,text,text,bigint,bigint,timestamptz,timestamptz,text,text,text,boolean,numeric),
    paper_ledger.verify_risk_snapshot(text,text,text,bigint,bigint,text) FROM PUBLIC;
GRANT USAGE ON SCHEMA paper_ledger TO ai_quant_paper_reconciler,ai_quant_paper_risk_reader;
GRANT EXECUTE ON FUNCTION paper_ledger.read_risk_state(text,text) TO ai_quant_paper_reconciler,ai_quant_paper_risk_reader;
GRANT EXECUTE ON FUNCTION paper_ledger.record_risk_snapshot(text,text,text,bigint,bigint,timestamptz,timestamptz,text,text,text,boolean,numeric)
    TO ai_quant_paper_reconciler;
GRANT EXECUTE ON FUNCTION paper_ledger.verify_risk_snapshot(text,text,text,bigint,bigint,text)
    TO ai_quant_paper_risk_reader;
GRANT SELECT ON paper_ledger.risk_snapshots TO ai_quant_paper_reconciler,ai_quant_paper_risk_reader;
COMMIT;
