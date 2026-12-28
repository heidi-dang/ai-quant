-- Stage the exact admitted risk evidence alongside its immutable reservation.
-- This is conservative paper-only exposure accounting. It retains the full
-- original planned risk for every pending or positively settled acquisition
-- until independently qualified disposal/revaluation is available.
BEGIN;
CREATE TABLE paper_ledger.bound_risk_receipts (
    environment text NOT NULL CHECK (environment='paper'),
    sleeve_id text NOT NULL,
    reservation_id text NOT NULL,
    intent_digest text NOT NULL,
    commitment_aud paper_ledger.aud_amount NOT NULL,
    proposal_id text NOT NULL,
    position_group_id text NOT NULL,
    symbol text NOT NULL,
    notional_aud paper_ledger.aud_amount NOT NULL,
    planned_loss_aud paper_ledger.aud_amount NOT NULL,
    PRIMARY KEY(environment,sleeve_id,reservation_id),
    UNIQUE(environment,sleeve_id,proposal_id),
    FOREIGN KEY(environment,sleeve_id,reservation_id,intent_digest,commitment_aud)
        REFERENCES paper_ledger.reservations(environment,sleeve_id,reservation_id,proposal_digest,commitment_aud)
);
CREATE TRIGGER bound_risk_receipt_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
ON paper_ledger.bound_risk_receipts FOR EACH STATEMENT EXECUTE FUNCTION paper_ledger.reject_audit_rewrite();

CREATE FUNCTION paper_ledger.exact_candidate_fields(body jsonb, keys text[])
RETURNS boolean LANGUAGE sql IMMUTABLE
SET search_path=pg_catalog,paper_ledger,pg_temp AS $$
    SELECT CASE WHEN jsonb_typeof(body)='object' THEN
        body ?& keys AND (SELECT count(*) FROM jsonb_object_keys(body))=cardinality(keys)
        ELSE false END
$$;

ALTER FUNCTION paper_ledger.consume_bound_authorization(text,text,text,text,text,bigint,bigint,numeric,text)
    RENAME TO consume_bound_authorization_pre_risk;
REVOKE EXECUTE ON FUNCTION paper_ledger.consume_bound_authorization_pre_risk(text,text,text,text,text,bigint,bigint,numeric,text)
    FROM ai_quant_paper_admitter;

CREATE FUNCTION paper_ledger.consume_bound_authorization(
    p_environment text,p_sleeve_id text,p_authorization_id text,p_reservation_id text,
    p_intent_digest text,p_version bigint,p_epoch bigint,p_commitment_aud numeric,p_candidate_json text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,paper_ledger,pg_temp AS $$
DECLARE
    s paper_ledger.sleeves%ROWTYPE;
    m paper_ledger.mandates%ROWTYPE;
    body jsonb; proposal jsonb; inst jsonb; snap jsonb; policy jsonb; risk jsonb;
    symbol_name text; group_name text; proposal_name text;
    qty numeric; entry_price numeric; stop_price numeric; buffer numeric; notional numeric; planned_loss numeric;
    tick numeric; lot numeric; min_qty numeric; max_qty numeric;
    eq numeric; available numeric; committed numeric; open_risk numeric;
    active_risk numeric; group_risk numeric; group_notional numeric;
    created boolean;
BEGIN
    s := paper_ledger.lock_authority_scope(p_environment,p_sleeve_id);
    PERFORM paper_ledger.validate_authorization_binding(p_authorization_id,p_reservation_id,p_intent_digest,p_version,p_epoch,p_commitment_aud);
    IF p_candidate_json IS NULL OR octet_length(p_candidate_json) NOT BETWEEN 1 AND 65536
       OR encode(sha256(convert_to(p_candidate_json,'UTF8')),'hex')<>p_intent_digest THEN
        RAISE EXCEPTION 'candidate preimage digest mismatch' USING ERRCODE='22023';
    END IF;
    body:=p_candidate_json::jsonb;
    proposal:=body#>'{order,proposal}'; inst:=body->'instrument'; snap:=body->'snapshot';
    policy:=body->'mandate'; risk:=body->'risk';
    IF paper_ledger.canonical_event_json(body)<>p_candidate_json
       OR NOT paper_ledger.exact_candidate_fields(body,ARRAY['contract','schema_version','risk_policy','order','mandate','snapshot','instrument','expected_venue','instrument_observed_at','risk'])
       OR NOT body @> '{"contract":"paper-candidate","schema_version":1,"risk_policy":"paper-fixture-v1"}'::jsonb
       OR NOT paper_ledger.exact_candidate_fields(body->'order',ARRAY['order_id','created_at','proposal'])
       OR NOT paper_ledger.exact_candidate_fields(proposal,ARRAY['proposal_id','position_group_id','scope','symbol','quantity','entry_price_aud','stop_price_aud','cost_buffer_aud','win_probability','observed_at','expires_at'])
       OR NOT paper_ledger.exact_candidate_fields(inst,ARRAY['schema_version','venue','base','quote','product','settlement','multiplier','inverse','price_precision','quantity_precision','tick_size','lot_size','min_quantity','max_quantity','min_notional_aud'])
       OR NOT paper_ledger.exact_candidate_fields(snap,ARRAY['scope','equity_aud','available_cash_aud','committed_capital_aud','open_planned_risk_aud','observed_at','reconciled','unknown_commitments'])
       OR NOT paper_ledger.exact_candidate_fields(policy,ARRAY['min_win_probability','capital_aud','max_notional_pct','max_loss_pct'])
       OR NOT paper_ledger.exact_candidate_fields(risk,ARRAY['notional_aud','planned_loss_aud','cash_commitment_aud'])
       OR body#>'{order,order_id}' IS DISTINCT FROM to_jsonb(p_reservation_id)
       OR p_reservation_id !~ '^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$'
       OR p_reservation_id = '00000000-0000-0000-0000-000000000000'
       OR proposal->'scope' IS DISTINCT FROM jsonb_build_object('environment',p_environment,'sleeve',p_sleeve_id)
       OR snap->'scope' IS DISTINCT FROM proposal->'scope'
       OR snap->'reconciled' IS DISTINCT FROM 'true'::jsonb
       OR snap->'unknown_commitments' IS DISTINCT FROM 'false'::jsonb
       THEN RAISE EXCEPTION 'invalid canonical candidate schema' USING ERRCODE='22023';
    END IF;
    IF jsonb_typeof(proposal->'proposal_id') IS DISTINCT FROM 'string'
       OR jsonb_typeof(proposal->'position_group_id') IS DISTINCT FROM 'string'
       OR jsonb_typeof(proposal->'symbol') IS DISTINCT FROM 'string'
       OR jsonb_typeof(inst->'venue') IS DISTINCT FROM 'string'
       OR jsonb_typeof(inst->'base') IS DISTINCT FROM 'string'
       OR NOT inst @> '{"schema_version":1,"product":"spot","settlement":"AUD","quote":"AUD","multiplier":"1","inverse":false}'::jsonb
       OR body->'expected_venue' IS DISTINCT FROM inst->'venue'
       OR inst->>'venue' !~ '^synthetic-[A-Za-z0-9_.-]{1,54}$'
       OR proposal->>'symbol' !~ '^[A-Z0-9][A-Z0-9.-]{0,31}/AUD$'
       OR proposal->>'symbol'='AUD/AUD' OR proposal->>'symbol'<>(inst->>'base')||'/AUD'
       OR proposal->>'proposal_id' !~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$'
       OR proposal->>'position_group_id' !~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$'
       OR jsonb_typeof(inst->'price_precision') IS DISTINCT FROM 'number'
       OR jsonb_typeof(inst->'quantity_precision') IS DISTINCT FROM 'number'
       OR (inst->>'price_precision')::numeric NOT BETWEEN 0 AND 8
       OR (inst->>'quantity_precision')::numeric NOT BETWEEN 0 AND 8
       THEN RAISE EXCEPTION 'invalid typed candidate instrument or identity' USING ERRCODE='22023';
    END IF;
    -- An exact historical retry is never a new financial effect. The previous
    -- function checks the immutable grant binding before returning false.
    IF EXISTS(SELECT 1 FROM paper_ledger.authorization_consumptions
       WHERE environment=p_environment AND sleeve_id=p_sleeve_id AND authorization_id=p_authorization_id) THEN
        RETURN paper_ledger.consume_bound_authorization_pre_risk(p_environment,p_sleeve_id,p_authorization_id,
           p_reservation_id,p_intent_digest,p_version,p_epoch,p_commitment_aud,p_candidate_json);
    END IF;
    m:=paper_ledger.current_mandate(p_environment,p_sleeve_id,p_version,p_epoch);
    IF paper_ledger.position_number(policy->'min_win_probability',8) IS DISTINCT FROM m.p_min
       OR paper_ledger.position_number(policy->'capital_aud',8,true) IS DISTINCT FROM m.capital_aud
       OR paper_ledger.position_number(policy->'max_notional_pct',8,true) IS DISTINCT FROM m.max_notional_pct
       OR paper_ledger.position_number(policy->'max_loss_pct',8,true) IS DISTINCT FROM m.max_loss_pct
       OR paper_ledger.position_number(proposal->'win_probability',8) NOT BETWEEN m.p_min AND 1
       THEN RAISE EXCEPTION 'candidate mandate mismatch' USING ERRCODE='55000';
    END IF;
    qty:=paper_ledger.position_number(proposal->'quantity',8,true);
    entry_price:=paper_ledger.position_number(proposal->'entry_price_aud',8,true);
    stop_price:=paper_ledger.position_number(proposal->'stop_price_aud',8,true);
    buffer:=paper_ledger.position_number(proposal->'cost_buffer_aud',8,true);
    tick:=paper_ledger.position_number(inst->'tick_size',8,true);
    lot:=paper_ledger.position_number(inst->'lot_size',8,true);
    min_qty:=paper_ledger.position_number(inst->'min_quantity',8,true);
    max_qty:=paper_ledger.position_number(inst->'max_quantity',8,true);
    notional:=qty*entry_price;
    planned_loss:=(entry_price-stop_price)*qty+buffer;
    IF stop_price>=entry_price OR qty NOT BETWEEN min_qty AND max_qty
       OR mod(qty,lot)<>0 OR mod(min_qty,lot)<>0 OR mod(max_qty,lot)<>0
       OR mod(entry_price,tick)<>0 OR mod(stop_price,tick)<>0
       OR mod(tick,power(10::numeric,-(inst->>'price_precision')::integer))<>0
       OR mod(lot,power(10::numeric,-(inst->>'quantity_precision')::integer))<>0
       OR notional<paper_ledger.position_number(inst->'min_notional_aud',8,true)
       OR notional<>paper_ledger.position_number(risk->'notional_aud',16,true)
       OR planned_loss<>paper_ledger.position_number(risk->'planned_loss_aud',16,true)
       OR notional+buffer<>p_commitment_aud
       OR p_commitment_aud<>paper_ledger.position_number(risk->'cash_commitment_aud',16,true)
       THEN RAISE EXCEPTION 'candidate exact arithmetic or lattice mismatch' USING ERRCODE='22023';
    END IF;
    available:=paper_ledger.position_number(snap->'available_cash_aud',8);
    committed:=paper_ledger.position_number(snap->'committed_capital_aud',8);
    eq:=least(paper_ledger.position_number(snap->'equity_aud',8),m.capital_aud,s.opening_cash_aud);
    open_risk:=paper_ledger.position_number(snap->'open_planned_risk_aud',8);
    IF available<>s.opening_cash_aud-s.reserved_cash_aud-s.consumed_cash_aud
       OR committed<>s.reserved_cash_aud+s.consumed_cash_aud THEN
        RAISE EXCEPTION 'candidate cash snapshot differs from locked ledger' USING ERRCODE='55000';
    END IF;
    -- No inferential reconstruction of historical untracked risk. A settled
    -- zero-effect order is closed, but other positions remain conservatively open.
    IF EXISTS(SELECT 1 FROM paper_ledger.reservations r
       LEFT JOIN paper_ledger.settlements t USING(environment,sleeve_id,reservation_id)
       LEFT JOIN paper_ledger.bound_risk_receipts b USING(environment,sleeve_id,reservation_id)
       WHERE r.environment=p_environment AND r.sleeve_id=p_sleeve_id
       AND (t.reservation_id IS NULL OR t.spend_aud+t.fee_aud>0) AND b.reservation_id IS NULL) THEN
        RAISE EXCEPTION 'untracked prior exposure needs reconciliation' USING ERRCODE='55000';
    END IF;
    proposal_name:=proposal->>'proposal_id'; group_name:=proposal->>'position_group_id'; symbol_name:=proposal->>'symbol';
    WITH RECURSIVE active AS (
        SELECT b.* FROM paper_ledger.bound_risk_receipts b
        LEFT JOIN paper_ledger.settlements t USING(environment,sleeve_id,reservation_id)
        WHERE b.environment=p_environment AND b.sleeve_id=p_sleeve_id
          AND (t.reservation_id IS NULL OR t.spend_aud+t.fee_aud>0)
    ), related AS (
        SELECT * FROM active WHERE symbol=symbol_name OR position_group_id=group_name
        UNION
        SELECT a.* FROM active a JOIN related r ON a.symbol=r.symbol OR a.position_group_id=r.position_group_id
    )
    SELECT coalesce((SELECT sum(planned_loss_aud) FROM active),0),
           coalesce((SELECT sum(planned_loss_aud) FROM related),0),
           coalesce((SELECT sum(notional_aud) FROM related),0)
    INTO active_risk,group_risk,group_notional;
    IF open_risk<active_risk OR p_commitment_aud>available OR committed+p_commitment_aud>eq
       OR group_notional+notional>eq*least(m.max_notional_pct,10)/100
       OR group_risk+planned_loss>eq*least(m.max_loss_pct,1)/100
       OR open_risk+planned_loss>eq*3/100 THEN
        RAISE EXCEPTION 'candidate exceeds locked paper exposure or risk' USING ERRCODE='23514';
    END IF;
    created:=paper_ledger.consume_bound_authorization_pre_risk(p_environment,p_sleeve_id,p_authorization_id,
       p_reservation_id,p_intent_digest,p_version,p_epoch,p_commitment_aud,p_candidate_json);
    IF created THEN
        INSERT INTO paper_ledger.bound_risk_receipts VALUES
            (p_environment,p_sleeve_id,p_reservation_id,p_intent_digest,p_commitment_aud,
             proposal_name,group_name,symbol_name,notional,planned_loss);
        -- The receipt insertion is part of admission; ensure the final write
        -- did not cross the already-validated time fence.
        IF clock_timestamp()>=least(m.expires_at, (SELECT expires_at FROM paper_ledger.authorizations
          WHERE environment=p_environment AND sleeve_id=p_sleeve_id AND authorization_id=p_authorization_id),
          paper_ledger.position_timestamp(proposal->'expires_at'),
          paper_ledger.position_timestamp(proposal->'observed_at')+interval '60 seconds',
          paper_ledger.position_timestamp(snap->'observed_at')+interval '60 seconds',
          paper_ledger.position_timestamp(body->'instrument_observed_at')+interval '60 seconds',
          paper_ledger.position_timestamp(body#>'{order,created_at}')+interval '60 seconds') THEN
            RAISE EXCEPTION 'candidate expired while recording risk receipt' USING ERRCODE='55000';
        END IF;
    END IF;
    RETURN created;
END;
$$;
REVOKE ALL ON paper_ledger.bound_risk_receipts FROM PUBLIC;
REVOKE ALL ON FUNCTION paper_ledger.exact_candidate_fields(jsonb,text[]),
    paper_ledger.consume_bound_authorization(text,text,text,text,text,bigint,bigint,numeric,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION paper_ledger.consume_bound_authorization(text,text,text,text,text,bigint,bigint,numeric,text) TO ai_quant_paper_admitter;
COMMIT;
