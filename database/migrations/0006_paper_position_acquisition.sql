-- Immutable acquisition-only position evidence for the offline PAPER fixture.
-- The existing settlement is the sole cash/fee journal effect. These records
-- project units and costs from independently replayable synthetic evidence;
-- they do not post a second journal, authorize exposure, mark assets, dispose
-- of positions, or authenticate any external market or execution evidence.
BEGIN;
DO $$
BEGIN
    IF current_setting('listen_addresses') <> '' OR
       current_setting('unix_socket_directories') !~ '^/tmp/ai-quant-((pg|driver)\.[A-Za-z0-9]+|role-[A-Za-z0-9_-]+)/socket$'
       OR current_database() NOT IN ('postgres','ai_quant_paper_fixture',
          'ai_quant_paper_authority_fixture','ai_quant_paper_position_fixture') THEN
        RAISE EXCEPTION 'paper position migration requires a private non-listening fixture cluster';
    END IF;
END;
$$;

ALTER TABLE paper_ledger.sleeves
    ADD COLUMN position_revision bigint NOT NULL DEFAULT 0 CHECK (position_revision >= 0);
ALTER TABLE paper_ledger.settlements
    ADD UNIQUE (environment,sleeve_id,reservation_id,settlement_id,evidence_digest,
                commitment_aud,spend_aud,fee_aud);
ALTER TABLE paper_ledger.event_inbox
    ADD UNIQUE (environment,sleeve_id,reservation_id,event_id,envelope_digest,payload_digest);

CREATE TABLE paper_ledger.position_acquisitions (
    environment text NOT NULL CHECK (environment='paper'),
    sleeve_id text NOT NULL,
    reservation_id text NOT NULL,
    settlement_id text NOT NULL,
    terminal_event_id uuid NOT NULL CHECK (settlement_id=terminal_event_id::text),
    terminal_envelope_digest text NOT NULL CHECK (terminal_envelope_digest ~ '^[a-f0-9]{64}$'),
    terminal_payload_digest text NOT NULL CHECK (terminal_payload_digest ~ '^[a-f0-9]{64}$'),
    intent_digest text NOT NULL CHECK (intent_digest ~ '^[a-f0-9]{64}$'),
    intent_json text NOT NULL CHECK (octet_length(intent_json) BETWEEN 1 AND 65536),
    replay_digest text NOT NULL CHECK (replay_digest ~ '^[a-f0-9]{64}$'),
    settlement_evidence_digest text NOT NULL CHECK (settlement_evidence_digest ~ '^[a-f0-9]{64}$'),
    venue text NOT NULL CHECK (venue ~ '^synthetic-[A-Za-z0-9_.-]{1,54}$'),
    symbol text NOT NULL CHECK (symbol ~ '^[A-Z0-9][A-Z0-9.-]{0,31}/AUD$' AND symbol <> 'AUD/AUD'),
    quantity numeric NOT NULL CHECK (quantity > 0 AND quantity <= 1000000000000 AND scale(quantity) <= 8),
    commitment_aud paper_ledger.aud_amount NOT NULL,
    principal_aud paper_ledger.aud_amount NOT NULL CHECK (principal_aud > 0),
    fee_aud paper_ledger.aud_amount NOT NULL,
    total_cost_aud numeric GENERATED ALWAYS AS (principal_aud+fee_aud) STORED,
    acquired_at timestamptz NOT NULL CHECK (isfinite(acquired_at)),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (environment,sleeve_id,reservation_id),
    UNIQUE (environment,sleeve_id,settlement_id),
    FOREIGN KEY (environment,sleeve_id,reservation_id,intent_digest,commitment_aud)
        REFERENCES paper_ledger.reservations (environment,sleeve_id,reservation_id,proposal_digest,commitment_aud),
    FOREIGN KEY (environment,sleeve_id,reservation_id,settlement_id,settlement_evidence_digest,
                 commitment_aud,principal_aud,fee_aud)
        REFERENCES paper_ledger.settlements (environment,sleeve_id,reservation_id,settlement_id,
                 evidence_digest,commitment_aud,spend_aud,fee_aud),
    FOREIGN KEY (environment,sleeve_id,reservation_id,terminal_event_id,terminal_envelope_digest,
                 terminal_payload_digest)
        REFERENCES paper_ledger.event_inbox
            (environment,sleeve_id,reservation_id,event_id,envelope_digest,payload_digest),
    CHECK (intent_digest=encode(sha256(convert_to(intent_json,'UTF8')),'hex')),
    CHECK (principal_aud+fee_aud <= commitment_aud)
);

CREATE FUNCTION paper_ledger.reject_position_rewrite() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,paper_ledger,pg_temp AS $$
BEGIN
    RAISE EXCEPTION 'immutable position acquisition' USING ERRCODE='55000';
END;
$$;
CREATE TRIGGER position_acquisition_immutable
BEFORE UPDATE OR DELETE OR TRUNCATE ON paper_ledger.position_acquisitions
FOR EACH STATEMENT EXECUTE FUNCTION paper_ledger.reject_position_rewrite();

-- PostgreSQL JSON numbers are not the wire format for financial values.
-- Parse only bounded nonnegative fixed-point strings; reject implicit rounding.
CREATE FUNCTION paper_ledger.position_number(p_value jsonb,p_scale integer,p_positive boolean DEFAULT false)
RETURNS numeric LANGUAGE plpgsql IMMUTABLE
SET search_path=pg_catalog,paper_ledger,pg_temp AS $$
DECLARE
    t text;
    n numeric;
BEGIN
    IF p_value IS NULL OR jsonb_typeof(p_value)<>'string' THEN
        RAISE EXCEPTION 'invalid position financial wire value' USING ERRCODE='22023';
    END IF;
    t := p_value #>> '{}';
    IF t !~ '^(0|[1-9][0-9]{0,12})(\.[0-9]{1,16})?$' THEN
        RAISE EXCEPTION 'invalid position financial wire value' USING ERRCODE='22023';
    END IF;
    n := t::numeric;
    IF n > 1000000000000 OR scale(n)>p_scale OR (p_positive AND n=0) THEN
        RAISE EXCEPTION 'invalid position financial wire value' USING ERRCODE='22023';
    END IF;
    RETURN n;
END;
$$;

CREATE FUNCTION paper_ledger.position_timestamp(p_value jsonb) RETURNS timestamptz
LANGUAGE plpgsql IMMUTABLE SET search_path=pg_catalog,paper_ledger,pg_temp AS $$
DECLARE
    t text;
    stamp timestamptz;
BEGIN
    IF p_value IS NULL OR jsonb_typeof(p_value)<>'string' THEN
        RAISE EXCEPTION 'invalid position wire timestamp' USING ERRCODE='22023';
    END IF;
    t := p_value #>> '{}';
    IF t !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z$' THEN
        RAISE EXCEPTION 'invalid position wire timestamp' USING ERRCODE='22023';
    END IF;
    stamp := t::timestamptz;
    IF to_char(stamp AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"')<>t THEN
        RAISE EXCEPTION 'invalid position wire timestamp' USING ERRCODE='22023';
    END IF;
    RETURN stamp;
END;
$$;

-- Reconstruct the relevant v1 lifecycle from immutable canonical data. The
-- exact candidate preimage ties the otherwise-absent symbol, instrument,
-- quantity and risk cash bound to the original reservation.
CREATE FUNCTION paper_ledger.acquire_position(
    p_environment text,p_sleeve_id text,p_reservation_id text,p_settlement_id text,p_intent_json text)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,paper_ledger,pg_temp AS $$
DECLARE
    r paper_ledger.reservations%ROWTYPE;
    s paper_ledger.settlements%ROWTYPE;
    prior paper_ledger.position_acquisitions%ROWTYPE;
    ev paper_ledger.event_inbox%ROWTYPE;
    terminal paper_ledger.event_inbox%ROWTYPE;
    body jsonb;
    proposal jsonb;
    instrument jsonb;
    scope_json jsonb;
    expected_envelope jsonb;
    expected_metadata jsonb;
    payload jsonb;
    intent_hash text;
    replay_hash text;
    settlement_hash text;
    replay_intent jsonb;
    envelopes jsonb;
    venue_name text;
    symbol_name text;
    target_qty numeric;
    entry_bound numeric;
    fee_bound numeric;
    tick numeric;
    lot numeric;
    max_qty numeric;
    q numeric;
    price numeric;
    fee numeric;
    units numeric:=0;
    principal numeric:=0;
    fees numeric:=0;
    lifecycle text:='open';
    terminal_kind text;
    expected_seq bigint:=1;
    fill_ids text[]:=ARRAY[]::text[];
    fill_id text;
    previous_occurred timestamptz;
    previous_observed timestamptz;
BEGIN
    IF p_environment IS DISTINCT FROM 'paper' THEN
        RAISE EXCEPTION 'paper only' USING ERRCODE='22023';
    END IF;
    IF p_reservation_id IS NULL OR p_settlement_id IS NULL OR
       p_reservation_id !~ '^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$' OR
       p_settlement_id !~ '^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$' OR
       p_reservation_id='00000000-0000-0000-0000-000000000000' OR
       p_settlement_id='00000000-0000-0000-0000-000000000000' OR
       p_intent_json IS NULL OR octet_length(p_intent_json) NOT BETWEEN 1 AND 65536 THEN
        RAISE EXCEPTION 'invalid position acquisition binding' USING ERRCODE='22023';
    END IF;
    PERFORM paper_ledger.lock_authority_scope(p_environment,p_sleeve_id);
    SELECT * INTO r FROM paper_ledger.reservations WHERE environment=p_environment
        AND sleeve_id=p_sleeve_id AND reservation_id=p_reservation_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'unknown paper reservation' USING ERRCODE='22023';
    END IF;
    intent_hash := encode(sha256(convert_to(p_intent_json,'UTF8')),'hex');
    IF intent_hash<>r.proposal_digest THEN
        RAISE EXCEPTION 'position intent digest mismatch' USING ERRCODE='22023';
    END IF;

    SELECT * INTO prior FROM paper_ledger.position_acquisitions WHERE environment=p_environment
        AND sleeve_id=p_sleeve_id AND reservation_id=p_reservation_id;
    IF FOUND THEN
        IF prior.settlement_id<>p_settlement_id OR prior.intent_json<>p_intent_json THEN
            RAISE EXCEPTION 'conflicting position acquisition' USING ERRCODE='23505';
        END IF;
        RETURN false;
    END IF;
    SELECT * INTO s FROM paper_ledger.settlements WHERE environment=p_environment
        AND sleeve_id=p_sleeve_id AND reservation_id=p_reservation_id AND settlement_id=p_settlement_id;
    IF NOT FOUND OR s.terminal_status NOT IN ('filled','cancelled') THEN
        RAISE EXCEPTION 'missing confirmed paper settlement' USING ERRCODE='55000';
    END IF;
    body := p_intent_json::jsonb;
    IF paper_ledger.canonical_event_json(body)<>p_intent_json OR jsonb_typeof(body)<>'object'
       OR NOT (body @> '{"contract":"paper-candidate","schema_version":1,"risk_policy":"paper-fixture-v1"}'::jsonb)
       OR NOT (body ?& ARRAY['order','mandate','snapshot','instrument','expected_venue','instrument_observed_at','risk'])
       OR (SELECT count(*) FROM jsonb_object_keys(body))<>10 THEN
        RAISE EXCEPTION 'invalid canonical position intent' USING ERRCODE='22023';
    END IF;
    proposal := body#>'{order,proposal}';
    instrument := body->'instrument';
    scope_json := jsonb_build_object('environment',p_environment,'sleeve',p_sleeve_id);
    IF jsonb_typeof(body->'order') IS DISTINCT FROM 'object'
       OR jsonb_typeof(proposal) IS DISTINCT FROM 'object'
       OR jsonb_typeof(instrument) IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'invalid position intent structure' USING ERRCODE='22023';
    END IF;
    IF (SELECT count(*) FROM jsonb_object_keys(body->'order'))<>3
       OR NOT ((body->'order') ?& ARRAY['order_id','created_at','proposal'])
       OR (SELECT count(*) FROM jsonb_object_keys(proposal))<>11
       OR NOT (proposal ?& ARRAY['proposal_id','position_group_id','scope','symbol','quantity',
               'entry_price_aud','stop_price_aud','cost_buffer_aud','win_probability','observed_at','expires_at'])
       OR (SELECT count(*) FROM jsonb_object_keys(instrument))<>15
       OR NOT (instrument ?& ARRAY['schema_version','venue','base','quote','product','settlement',
          'multiplier','inverse','price_precision','quantity_precision','tick_size','lot_size',
          'min_quantity','max_quantity','min_notional_aud']) THEN
        RAISE EXCEPTION 'invalid position intent structure' USING ERRCODE='22023';
    END IF;
    IF body#>'{order,order_id}' IS DISTINCT FROM to_jsonb(p_reservation_id)
       OR proposal->'scope' IS DISTINCT FROM scope_json
       OR body#>'{snapshot,scope}' IS DISTINCT FROM scope_json
       OR jsonb_typeof(proposal->'symbol') IS DISTINCT FROM 'string'
       OR jsonb_typeof(instrument->'venue') IS DISTINCT FROM 'string'
       OR jsonb_typeof(instrument->'base') IS DISTINCT FROM 'string'
       OR NOT coalesce(instrument @> '{"schema_version":1,"product":"spot","settlement":"AUD","quote":"AUD","multiplier":"1","inverse":false}'::jsonb,false) THEN
        RAISE EXCEPTION 'position intent scope or instrument mismatch' USING ERRCODE='22023';
    END IF;
    venue_name := instrument->>'venue';
    symbol_name := proposal->>'symbol';
    IF venue_name !~ '^synthetic-[A-Za-z0-9_.-]{1,54}$'
       OR body->'expected_venue' IS DISTINCT FROM to_jsonb(venue_name)
       OR symbol_name !~ '^[A-Z0-9][A-Z0-9.-]{0,31}/AUD$' OR symbol_name='AUD/AUD'
       OR symbol_name<>(instrument->>'base')||'/AUD' THEN
        RAISE EXCEPTION 'position intent scope or instrument mismatch' USING ERRCODE='22023';
    END IF;
    target_qty := paper_ledger.position_number(proposal->'quantity',8,true);
    entry_bound := paper_ledger.position_number(proposal->'entry_price_aud',8,true);
    fee_bound := paper_ledger.position_number(proposal->'cost_buffer_aud',8,true);
    tick := paper_ledger.position_number(instrument->'tick_size',8,true);
    lot := paper_ledger.position_number(instrument->'lot_size',8,true);
    max_qty := paper_ledger.position_number(instrument->'max_quantity',8,true);
    IF target_qty>max_qty OR target_qty<paper_ledger.position_number(instrument->'min_quantity',8,true)
       OR target_qty*entry_bound<paper_ledger.position_number(instrument->'min_notional_aud',8,true)
       OR mod(target_qty,lot)<>0 OR mod(entry_bound,tick)<>0
       OR target_qty*entry_bound+fee_bound<>r.commitment_aud
       OR paper_ledger.position_number(body#>'{risk,cash_commitment_aud}',16,true)<>r.commitment_aud
       OR paper_ledger.position_number(body#>'{risk,notional_aud}',16,true)<>target_qty*entry_bound THEN
        RAISE EXCEPTION 'position intent commitment mismatch' USING ERRCODE='22023';
    END IF;
    previous_occurred := paper_ledger.position_timestamp(body#>'{order,created_at}');

    FOR ev IN SELECT * FROM paper_ledger.event_inbox WHERE environment=p_environment
        AND sleeve_id=p_sleeve_id AND reservation_id=p_reservation_id ORDER BY source_seq LOOP
        IF ev.source_seq<>expected_seq OR ev.source_seq>10000 OR lifecycle='terminal'
           OR ev.occurred_at<previous_occurred
           OR (previous_observed IS NOT NULL AND ev.observed_at<previous_observed) THEN
            RAISE EXCEPTION 'invalid position event chronology or sequence' USING ERRCODE='22023';
        END IF;
        payload := ev.payload_json::jsonb;
        expected_envelope := jsonb_build_object('schema_version',1,'event_id',ev.event_id::text,
            'scope',scope_json,'occurred_at',to_char(ev.occurred_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
            'observed_at',to_char(ev.observed_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
            'source_seq',ev.source_seq,'correlation_id',p_reservation_id,'payload_hash',ev.payload_digest);
        expected_metadata := jsonb_build_object('schema_version',1,'event_id',ev.event_id::text,
            'sleeve',p_sleeve_id,'environment',p_environment,'order_id',p_reservation_id,
            'sequence',ev.source_seq,'occurred_at',expected_envelope->'occurred_at',
            'observed_at',expected_envelope->'observed_at');
        IF paper_ledger.canonical_event_json(expected_envelope)<>ev.envelope_json
           OR paper_ledger.canonical_event_json(payload)<>ev.payload_json
           OR encode(sha256(convert_to(ev.envelope_json,'UTF8')),'hex')<>ev.envelope_digest
           OR encode(sha256(convert_to(ev.payload_json,'UTF8')),'hex')<>ev.payload_digest
           OR jsonb_typeof(payload)<>'object' OR NOT (payload @> expected_metadata) THEN
            RAISE EXCEPTION 'position event wire binding mismatch' USING ERRCODE='22023';
        END IF;
        CASE payload->>'kind'
        WHEN 'fill' THEN
            IF lifecycle='filled' OR jsonb_typeof(payload->'fill_id') IS DISTINCT FROM 'string'
               OR (SELECT count(*) FROM jsonb_object_keys(payload))<>13 THEN
                RAISE EXCEPTION 'invalid position fill evidence' USING ERRCODE='22023';
            END IF;
            fill_id := payload->>'fill_id';
            IF fill_id !~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$' OR fill_id=ANY(fill_ids) THEN
                RAISE EXCEPTION 'duplicate or invalid position fill identity' USING ERRCODE='22023';
            END IF;
            fill_ids := array_append(fill_ids,fill_id);
            q := paper_ledger.position_number(payload->'quantity',8,true);
            price := paper_ledger.position_number(payload->'price_aud',8,true);
            fee := paper_ledger.position_number(payload->'fee_aud',8,false);
            units := units+q;
            principal := principal+q*price;
            fees := fees+fee;
            IF units>target_qty OR price>entry_bound OR fees>fee_bound
               OR principal+fees>r.commitment_aud OR mod(q,lot)<>0 OR mod(price,tick)<>0 THEN
                RAISE EXCEPTION 'position fill exceeds intent bounds' USING ERRCODE='23514';
            END IF;
            IF units=target_qty THEN lifecycle:='filled';
            ELSIF lifecycle NOT IN ('cancel_pending','cancel_acknowledged') THEN lifecycle:='partially_filled';
            END IF;
        WHEN 'cancel' THEN
            IF (SELECT count(*) FROM jsonb_object_keys(payload))<>10 THEN
                RAISE EXCEPTION 'invalid position cancellation evidence' USING ERRCODE='22023';
            END IF;
            IF payload->>'phase'='requested' AND lifecycle IN ('open','partially_filled') THEN
                lifecycle:='cancel_pending';
            ELSIF payload->>'phase'='acknowledged' AND lifecycle='cancel_pending' THEN
                lifecycle:='cancel_acknowledged';
            ELSE
                RAISE EXCEPTION 'invalid position cancellation transition' USING ERRCODE='22023';
            END IF;
        WHEN 'finalize' THEN
            IF (SELECT count(*) FROM jsonb_object_keys(payload))<>12
               OR lifecycle NOT IN ('filled','cancel_acknowledged') OR ev.event_id::text<>p_settlement_id
               OR paper_ledger.position_number(payload->'filled_quantity',8,false)<>units
               OR paper_ledger.position_number(payload->'fees_aud',8,false)<>fees
               OR paper_ledger.position_number(payload->'cash_spent_aud',16,false)<>principal+fees THEN
                RAISE EXCEPTION 'invalid terminal position evidence' USING ERRCODE='22023';
            END IF;
            terminal_kind := CASE WHEN lifecycle='filled' THEN 'filled' ELSE 'cancelled' END;
            lifecycle:='terminal';
            terminal:=ev;
        ELSE
            RAISE EXCEPTION 'unknown position event kind' USING ERRCODE='22023';
        END CASE;
        previous_occurred:=ev.occurred_at;
        previous_observed:=ev.observed_at;
        expected_seq:=expected_seq+1;
    END LOOP;
    IF lifecycle<>'terminal' OR terminal_kind<>s.terminal_status
       OR units<=0 OR principal<=0 OR principal<>s.spend_aud OR fees<>s.fee_aud THEN
        RAISE EXCEPTION 'position lacks matching positive terminal settlement evidence' USING ERRCODE='55000';
    END IF;

    replay_intent := jsonb_build_object('order_id',p_reservation_id,'created_at',body#>'{order,created_at}',
                       'scope',scope_json,'proposal',proposal-'scope');
    SELECT jsonb_agg(envelope_json::jsonb ORDER BY source_seq) INTO envelopes
        FROM paper_ledger.event_inbox WHERE environment=p_environment AND sleeve_id=p_sleeve_id
        AND reservation_id=p_reservation_id;
    replay_hash := encode(sha256(convert_to(paper_ledger.canonical_event_json(
        jsonb_build_object('schema_version',1,'kind','paper_order_replay',
                           'intent',replay_intent,'events',envelopes)),'UTF8')),'hex');
    settlement_hash := encode(sha256(convert_to(paper_ledger.canonical_event_json(
        jsonb_build_object('kind','paper-fixture-settlement','schema_version',1,
          'intent_digest',intent_hash,'replay_hash',replay_hash,'settlement_event_id',p_settlement_id)),
          'UTF8')),'hex');
    IF settlement_hash<>s.evidence_digest THEN
        RAISE EXCEPTION 'position settlement replay digest mismatch' USING ERRCODE='22023';
    END IF;

    UPDATE paper_ledger.sleeves SET position_revision=position_revision+1
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id;
    INSERT INTO paper_ledger.position_acquisitions
        (environment,sleeve_id,reservation_id,settlement_id,terminal_event_id,
         terminal_envelope_digest,terminal_payload_digest,intent_digest,intent_json,replay_digest,
         settlement_evidence_digest,venue,symbol,quantity,commitment_aud,principal_aud,fee_aud,acquired_at)
        VALUES(p_environment,p_sleeve_id,p_reservation_id,p_settlement_id,terminal.event_id,
               terminal.envelope_digest,terminal.payload_digest,intent_hash,p_intent_json,replay_hash,
               settlement_hash,venue_name,symbol_name,units,r.commitment_aud,principal,fees,terminal.occurred_at);
    RETURN true;
END;
$$;

-- This is cumulative acquisition evidence, not net tradable position or P&L.
CREATE VIEW paper_ledger.position_balances AS
SELECT environment,sleeve_id,venue,symbol,sum(quantity) AS acquired_quantity,
       sum(principal_aud) AS principal_aud,sum(fee_aud) AS fee_aud,
       sum(total_cost_aud) AS total_cost_aud,count(*) AS acquisition_count
FROM paper_ledger.position_acquisitions GROUP BY environment,sleeve_id,venue,symbol;

CREATE ROLE ai_quant_paper_position_recorder NOLOGIN NOINHERIT;
REVOKE ALL ON paper_ledger.position_acquisitions,paper_ledger.position_balances FROM PUBLIC;
REVOKE ALL ON FUNCTION paper_ledger.reject_position_rewrite(),
    paper_ledger.position_number(jsonb,integer,boolean),paper_ledger.position_timestamp(jsonb),
    paper_ledger.acquire_position(text,text,text,text,text) FROM PUBLIC;
GRANT USAGE ON SCHEMA paper_ledger TO ai_quant_paper_position_recorder;
GRANT EXECUTE ON FUNCTION paper_ledger.acquire_position(text,text,text,text,text)
    TO ai_quant_paper_position_recorder;
GRANT SELECT ON paper_ledger.position_acquisitions,paper_ledger.position_balances
    TO ai_quant_paper_position_recorder;
COMMIT;
