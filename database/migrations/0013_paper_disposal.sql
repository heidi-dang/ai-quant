-- Hypothetical terminal PAPER disposal projection; never credits spendable cash.
-- Prior acquisition cash, mandate and admission risk remain unchanged. The
-- shadow journal and inventory are an offline accounting scenario, not a sale
-- authorization, order gateway, actual balance or independent valuation.
BEGIN;
DO $$
BEGIN
    IF current_setting('listen_addresses') <> '' OR
       current_setting('unix_socket_directories') !~ '^/tmp/ai-quant-((pg|driver)\.[A-Za-z0-9]+|role-[A-Za-z0-9_-]+)/socket$'
       OR current_database() NOT IN ('postgres','ai_quant_paper_fixture','ai_quant_paper_authority_fixture') THEN
        RAISE EXCEPTION 'paper disposal requires a private non-listening fixture cluster';
    END IF;
END;
$$;

CREATE TABLE paper_ledger.hypothetical_disposals (
    environment text NOT NULL CHECK(environment='paper'),
    sleeve_id text NOT NULL,
    disposal_id uuid NOT NULL CHECK(disposal_id <> '00000000-0000-0000-0000-000000000000'),
    evidence_json text NOT NULL CHECK(octet_length(evidence_json) BETWEEN 1 AND 4194304),
    evidence_digest text NOT NULL CHECK(evidence_digest=encode(sha256(convert_to(evidence_json,'UTF8')),'hex')),
    instrument_digest text NOT NULL CHECK(instrument_digest ~ '^[a-f0-9]{64}$'),
    terminal_at timestamptz NOT NULL CHECK(isfinite(terminal_at)),
    terminal_status text NOT NULL CHECK(terminal_status IN ('filled','cancelled')),
    quantity numeric NOT NULL CHECK(quantity BETWEEN 0 AND 1000000000000 AND scale(quantity)<=8),
    gross_proceeds_aud paper_ledger.aud_amount NOT NULL,
    disposal_fees_aud paper_ledger.aud_amount NOT NULL,
    allocated_principal_aud paper_ledger.aud_amount NOT NULL,
    allocated_fees_aud paper_ledger.aud_amount NOT NULL,
    net_proceeds_aud numeric GENERATED ALWAYS AS (gross_proceeds_aud-disposal_fees_aud) STORED,
    cost_basis_aud numeric GENERATED ALWAYS AS (allocated_principal_aud+allocated_fees_aud) STORED,
    realized_pnl_aud numeric GENERATED ALWAYS AS
       (gross_proceeds_aud-disposal_fees_aud-allocated_principal_aud-allocated_fees_aud) STORED,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(environment,sleeve_id,disposal_id),
    UNIQUE(environment,sleeve_id,evidence_digest),
    FOREIGN KEY(environment,sleeve_id) REFERENCES paper_ledger.sleeves(environment,sleeve_id)
);
CREATE TABLE paper_ledger.hypothetical_disposal_fills (
    environment text NOT NULL, sleeve_id text NOT NULL, disposal_id uuid NOT NULL,
    fill_id text NOT NULL CHECK(fill_id ~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$'),
    sequence bigint NOT NULL CHECK(sequence>0),
    occurred_at timestamptz NOT NULL CHECK(isfinite(occurred_at)),
    quantity numeric NOT NULL CHECK(quantity>0 AND quantity<=1000000000000 AND scale(quantity)<=8),
    PRIMARY KEY(environment,sleeve_id,fill_id),
    UNIQUE(environment,sleeve_id,disposal_id,sequence),
    FOREIGN KEY(environment,sleeve_id,disposal_id)
        REFERENCES paper_ledger.hypothetical_disposals(environment,sleeve_id,disposal_id)
        DEFERRABLE INITIALLY DEFERRED
);
ALTER TABLE paper_ledger.position_fill_identities ADD UNIQUE(environment,sleeve_id,reservation_id,event_id);
CREATE TABLE paper_ledger.hypothetical_fifo_matches (
    environment text NOT NULL, sleeve_id text NOT NULL,
    disposal_fill_id text NOT NULL, acquisition_order_id text NOT NULL, acquisition_event_id uuid NOT NULL,
    quantity numeric NOT NULL CHECK(quantity>0 AND quantity<=1000000000000 AND scale(quantity)<=8),
    allocated_principal_aud paper_ledger.aud_amount NOT NULL,
    allocated_fees_aud paper_ledger.aud_amount NOT NULL,
    PRIMARY KEY(environment,sleeve_id,disposal_fill_id,acquisition_event_id),
    FOREIGN KEY(environment,sleeve_id,disposal_fill_id)
        REFERENCES paper_ledger.hypothetical_disposal_fills(environment,sleeve_id,fill_id),
    FOREIGN KEY(environment,sleeve_id,acquisition_order_id)
        REFERENCES paper_ledger.position_acquisitions(environment,sleeve_id,reservation_id),
    FOREIGN KEY(environment,sleeve_id,acquisition_order_id,acquisition_event_id)
        REFERENCES paper_ledger.position_fill_identities(environment,sleeve_id,reservation_id,event_id)
);
CREATE TRIGGER hypothetical_disposal_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
ON paper_ledger.hypothetical_disposals FOR EACH STATEMENT EXECUTE FUNCTION paper_ledger.reject_audit_rewrite();
CREATE TRIGGER hypothetical_disposal_fills_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
ON paper_ledger.hypothetical_disposal_fills FOR EACH STATEMENT EXECUTE FUNCTION paper_ledger.reject_audit_rewrite();
CREATE TRIGGER hypothetical_fifo_matches_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
ON paper_ledger.hypothetical_fifo_matches FOR EACH STATEMENT EXECUTE FUNCTION paper_ledger.reject_audit_rewrite();
CREATE TRIGGER hypothetical_disposal_revision AFTER INSERT
ON paper_ledger.hypothetical_disposals FOR EACH ROW EXECUTE FUNCTION paper_ledger.bump_related_risk_revision();

-- Actual lot identity, chronology and costs come solely from the acquisition
-- replay already validated by 0006; no caller-supplied basis.
CREATE VIEW paper_ledger.hypothetical_fifo_lots AS
WITH originals AS (
    SELECT a.environment,a.sleeve_id,a.reservation_id AS acquisition_order_id,e.event_id AS acquisition_event_id,
           e.payload_json::jsonb->>'fill_id' AS acquisition_fill_id,e.source_seq,e.occurred_at AS acquired_at,
           t.observed_at AS confirmed_at,a.venue,a.symbol,
           encode(sha256(convert_to(paper_ledger.canonical_event_json(a.intent_json::jsonb->'instrument'),'UTF8')),'hex')
             AS instrument_digest,
           (e.payload_json::jsonb->>'quantity')::numeric AS original_quantity,
           (e.payload_json::jsonb->>'quantity')::numeric*(e.payload_json::jsonb->>'price_aud')::numeric AS original_principal_aud,
           (e.payload_json::jsonb->>'fee_aud')::numeric AS original_fees_aud
    FROM paper_ledger.position_acquisitions a
    JOIN paper_ledger.event_inbox e USING(environment,sleeve_id,reservation_id)
    JOIN paper_ledger.event_inbox t ON t.environment=a.environment AND t.sleeve_id=a.sleeve_id
        AND t.event_id=a.terminal_event_id
    WHERE e.payload_json::jsonb->>'kind'='fill'
), used AS (
    SELECT environment,sleeve_id,acquisition_event_id,sum(quantity) AS quantity,
           sum(allocated_principal_aud) AS principal,sum(allocated_fees_aud) AS fees
    FROM paper_ledger.hypothetical_fifo_matches GROUP BY environment,sleeve_id,acquisition_event_id
)
SELECT o.*,original_quantity-coalesce(u.quantity,0) AS remaining_quantity,
       original_principal_aud-coalesce(u.principal,0) AS remaining_principal_aud,
       original_fees_aud-coalesce(u.fees,0) AS remaining_fees_aud
FROM originals o LEFT JOIN used u USING(environment,sleeve_id,acquisition_event_id);

-- No later acquisition may silently rewrite already-finalized FIFO history,
-- including overlapping confirmation periods. Existing receipts stay immutable.
CREATE FUNCTION paper_ledger.guard_hypothetical_fifo_acquisition() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,paper_ledger,pg_temp AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM paper_ledger.hypothetical_disposals d
        JOIN paper_ledger.event_inbox e ON e.environment=NEW.environment AND e.sleeve_id=NEW.sleeve_id
          AND e.reservation_id=NEW.reservation_id
        WHERE d.environment=NEW.environment AND d.sleeve_id=NEW.sleeve_id
          AND ((e.payload_json::jsonb->>'kind'='fill' AND e.occurred_at<=d.terminal_at)
               OR e.event_id=d.disposal_id OR NEW.reservation_id=d.disposal_id::text)
    ) THEN
        RAISE EXCEPTION 'late acquisition would rewrite hypothetical FIFO history' USING ERRCODE='55000';
    END IF;
    IF EXISTS(SELECT 1 FROM paper_ledger.event_inbox e
        JOIN paper_ledger.hypothetical_disposal_fills f ON f.environment=e.environment
          AND f.sleeve_id=e.sleeve_id AND f.fill_id=e.payload_json::jsonb->>'fill_id'
        WHERE e.environment=NEW.environment AND e.sleeve_id=NEW.sleeve_id
          AND e.reservation_id=NEW.reservation_id) THEN
        RAISE EXCEPTION 'late acquisition conflicts with hypothetical disposal fill identity' USING ERRCODE='23505';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER hypothetical_fifo_acquisition_guard BEFORE INSERT ON paper_ledger.position_acquisitions
FOR EACH ROW EXECUTE FUNCTION paper_ledger.guard_hypothetical_fifo_acquisition();

CREATE FUNCTION paper_ledger.record_hypothetical_disposal(
    p_environment text,p_sleeve_id text,p_evidence_json text,p_evidence_digest text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,paper_ledger,pg_temp AS $$
DECLARE
    body jsonb; e jsonb; instrument jsonb; f jsonb;
    identity uuid; prior paper_ledger.hypothetical_disposals%ROWTYPE;
    instrument_hash text; terminal timestamptz; status text; last_time timestamptz; stamp timestamptz;
    target numeric; filled numeric:=0; gross numeric:=0; fees numeric:=0;
    q numeric; price numeric; fee numeric; tick numeric; lot numeric; max_q numeric;
    remaining numeric; take_q numeric; used_q numeric; before_q numeric;
    pa numeric; fa numeric; total_pa numeric:=0; total_fa numeric:=0;
    seq bigint:=0; l record; fid text; expected_fill_count bigint;
BEGIN
    PERFORM paper_ledger.lock_authority_scope(p_environment,p_sleeve_id);
    IF p_evidence_json IS NULL OR octet_length(p_evidence_json) NOT BETWEEN 1 AND 4194304
       OR p_evidence_digest IS DISTINCT FROM encode(sha256(convert_to(p_evidence_json,'UTF8')),'hex') THEN
        RAISE EXCEPTION 'invalid hypothetical disposal evidence digest' USING ERRCODE='22023';
    END IF;
    body:=p_evidence_json::jsonb; e:=body->'evidence';
    IF jsonb_typeof(body) IS DISTINCT FROM 'object' OR jsonb_typeof(e) IS DISTINCT FROM 'object'
       OR paper_ledger.canonical_event_json(body)<>p_evidence_json
       OR body IS DISTINCT FROM jsonb_build_object('schema_version',1,'kind','hypothetical_terminal_disposal','evidence',e)
       OR (SELECT count(*) FROM jsonb_object_keys(e))<>10
       OR NOT (e ?& ARRAY['disposal_id','scope','instrument','intended_quantity','terminal_status','terminal_at',
                           'fills','filled_quantity','gross_proceeds_aud','fees_aud'])
       OR e->'scope' IS DISTINCT FROM jsonb_build_object('environment',p_environment,'sleeve',p_sleeve_id)
       OR coalesce(e->>'disposal_id','') !~ '^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$'
       OR e->>'disposal_id'='00000000-0000-0000-0000-000000000000' THEN
        RAISE EXCEPTION 'invalid hypothetical disposal canonical evidence' USING ERRCODE='22023';
    END IF;
    identity:=(e->>'disposal_id')::uuid;
    SELECT * INTO prior FROM paper_ledger.hypothetical_disposals WHERE environment=p_environment
        AND sleeve_id=p_sleeve_id AND disposal_id=identity;
    IF FOUND THEN
        IF prior.evidence_json<>p_evidence_json OR prior.evidence_digest<>p_evidence_digest THEN
            RAISE EXCEPTION 'conflicting hypothetical disposal identity' USING ERRCODE='23505';
        END IF;
        RETURN false;
    END IF;
    IF EXISTS(SELECT 1 FROM paper_ledger.reservations WHERE environment=p_environment AND sleeve_id=p_sleeve_id
              AND reservation_id=identity::text)
       OR EXISTS(SELECT 1 FROM paper_ledger.event_inbox WHERE environment=p_environment AND sleeve_id=p_sleeve_id
              AND event_id=identity) THEN
        RAISE EXCEPTION 'conflicting hypothetical disposal identity' USING ERRCODE='23505';
    END IF;
    -- Older projection cannot distinguish a pending reservation from unknown
    -- inventory. Do not dispose unless every existing commitment has terminal
    -- evidence and every positive settlement has its validated acquisition.
    IF EXISTS(SELECT 1 FROM paper_ledger.reservations r
        LEFT JOIN paper_ledger.settlements s USING(environment,sleeve_id,reservation_id)
        LEFT JOIN paper_ledger.position_acquisitions a USING(environment,sleeve_id,reservation_id)
        WHERE r.environment=p_environment AND r.sleeve_id=p_sleeve_id
          AND (s.reservation_id IS NULL OR (s.spend_aud+s.fee_aud>0 AND a.reservation_id IS NULL)))
       OR EXISTS(SELECT 1 FROM paper_ledger.recovery_journal j
          LEFT JOIN paper_ledger.settlements s USING(environment,sleeve_id,reservation_id)
          WHERE j.environment=p_environment AND j.sleeve_id=p_sleeve_id AND s.reservation_id IS NULL) THEN
        RAISE EXCEPTION 'incomplete hypothetical FIFO acquisition basis' USING ERRCODE='55000';
    END IF;
    instrument:=e->'instrument';
    instrument_hash:=encode(sha256(convert_to(paper_ledger.canonical_event_json(instrument),'UTF8')),'hex');
    IF NOT EXISTS(SELECT 1 FROM paper_ledger.position_acquisitions a WHERE environment=p_environment
         AND sleeve_id=p_sleeve_id AND a.intent_json::jsonb->'instrument'=instrument) THEN
        RAISE EXCEPTION 'hypothetical disposal instrument lacks exact acquisition basis' USING ERRCODE='55000';
    END IF;
    SELECT count(*) INTO expected_fill_count FROM paper_ledger.hypothetical_disposal_fills
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id;
    IF jsonb_typeof(e->'fills') IS DISTINCT FROM 'array' OR jsonb_array_length(e->'fills')+expected_fill_count>10000
       OR (SELECT count(*) FROM paper_ledger.hypothetical_disposals WHERE environment=p_environment AND sleeve_id=p_sleeve_id)>=1000 THEN
        RAISE EXCEPTION 'hypothetical disposal evidence bound' USING ERRCODE='22023';
    END IF;
    terminal:=paper_ledger.position_timestamp(e->'terminal_at'); status:=e->>'terminal_status';
    IF status IS NULL OR status NOT IN ('filled','cancelled') THEN
        RAISE EXCEPTION 'invalid hypothetical terminal status' USING ERRCODE='22023';
    END IF;
    SELECT max(terminal_at) INTO last_time FROM paper_ledger.hypothetical_disposals
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id;
    IF last_time IS NOT NULL AND terminal<=last_time THEN
        RAISE EXCEPTION 'hypothetical disposal must append in terminal chronology' USING ERRCODE='55000';
    END IF;
    tick:=paper_ledger.position_number(instrument->'tick_size',8,true);
    lot:=paper_ledger.position_number(instrument->'lot_size',8,true);
    max_q:=paper_ledger.position_number(instrument->'max_quantity',8,true);
    target:=paper_ledger.position_number(e->'intended_quantity',8,true);
    IF target>max_q OR mod(target,lot)<>0 THEN
        RAISE EXCEPTION 'invalid hypothetical disposal quantity lattice' USING ERRCODE='22023';
    END IF;
    FOR f IN SELECT value FROM jsonb_array_elements(e->'fills') LOOP
        seq:=seq+1;
        IF jsonb_typeof(f) IS DISTINCT FROM 'object' OR (SELECT count(*) FROM jsonb_object_keys(f))<>6
           OR NOT (f ?& ARRAY['fill_id','sequence','occurred_at','quantity','price_aud','fee_aud'])
           OR f->'sequence' IS DISTINCT FROM to_jsonb(seq)
           OR jsonb_typeof(f->'fill_id') IS DISTINCT FROM 'string'
           OR coalesce(f->>'fill_id','') !~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$' THEN
            RAISE EXCEPTION 'invalid hypothetical sell fill' USING ERRCODE='22023';
        END IF;
        fid:=f->>'fill_id';
        IF EXISTS(SELECT 1 FROM paper_ledger.event_inbox WHERE environment=p_environment AND sleeve_id=p_sleeve_id
                  AND payload_json::jsonb->>'fill_id'=fid)
           OR EXISTS(SELECT 1 FROM paper_ledger.hypothetical_disposal_fills
                  WHERE environment=p_environment AND sleeve_id=p_sleeve_id AND fill_id=fid) THEN
            RAISE EXCEPTION 'conflicting hypothetical sell fill identity' USING ERRCODE='23505';
        END IF;
        stamp:=paper_ledger.position_timestamp(f->'occurred_at');
        IF stamp>terminal OR (last_time IS NOT NULL AND stamp<last_time)
           OR (seq=1 AND last_time IS NOT NULL AND stamp=last_time) THEN
            RAISE EXCEPTION 'hypothetical disposal fill chronology' USING ERRCODE='55000';
        END IF;
        last_time:=stamp;
        q:=paper_ledger.position_number(f->'quantity',8,true);
        price:=paper_ledger.position_number(f->'price_aud',8,true);
        fee:=paper_ledger.position_number(f->'fee_aud',8,false);
        IF q>max_q OR mod(q,lot)<>0 OR mod(price,tick)<>0 THEN
            RAISE EXCEPTION 'invalid hypothetical sell lattice' USING ERRCODE='22023';
        END IF;
        filled:=filled+q; gross:=gross+q*price; fees:=fees+fee;
        IF filled>target THEN RAISE EXCEPTION 'hypothetical sell exceeds intent' USING ERRCODE='23514'; END IF;
        INSERT INTO paper_ledger.hypothetical_disposal_fills VALUES(p_environment,p_sleeve_id,identity,fid,seq,stamp,q);
        remaining:=q;
        FOR l IN SELECT * FROM paper_ledger.hypothetical_fifo_lots WHERE environment=p_environment
            AND sleeve_id=p_sleeve_id AND instrument_digest=instrument_hash AND remaining_quantity>0
            ORDER BY acquired_at,acquisition_order_id COLLATE "C",source_seq LOOP
            EXIT WHEN l.acquired_at>stamp OR l.confirmed_at>stamp;
            take_q:=least(remaining,l.remaining_quantity);
            before_q:=l.original_quantity-l.remaining_quantity;
            used_q:=before_q+take_q;
            -- div() gives exact integer quotient, not rounded numeric division.
            pa:=(div(l.original_principal_aud*1e16*used_q,l.original_quantity)
                -div(l.original_principal_aud*1e16*before_q,l.original_quantity))*1e-16;
            fa:=(div(l.original_fees_aud*1e16*used_q,l.original_quantity)
                -div(l.original_fees_aud*1e16*before_q,l.original_quantity))*1e-16;
            INSERT INTO paper_ledger.hypothetical_fifo_matches VALUES
                (p_environment,p_sleeve_id,fid,l.acquisition_order_id,l.acquisition_event_id,take_q,pa,fa);
            total_pa:=total_pa+pa; total_fa:=total_fa+fa;
            remaining:=remaining-take_q;
            EXIT WHEN remaining=0;
        END LOOP;
        IF remaining<>0 THEN
            RAISE EXCEPTION 'insufficient confirmed FIFO basis' USING ERRCODE='23514';
        END IF;
    END LOOP;
    IF (status='filled')<>(filled=target) OR filled<>paper_ledger.position_number(e->'filled_quantity',8,false)
       OR gross<>paper_ledger.position_number(e->'gross_proceeds_aud',16,false)
       OR fees<>paper_ledger.position_number(e->'fees_aud',16,false) THEN
        RAISE EXCEPTION 'hypothetical disposal terminal totals mismatch' USING ERRCODE='22023';
    END IF;
    INSERT INTO paper_ledger.hypothetical_disposals(environment,sleeve_id,disposal_id,evidence_json,evidence_digest,
        instrument_digest,terminal_at,terminal_status,quantity,gross_proceeds_aud,disposal_fees_aud,
        allocated_principal_aud,allocated_fees_aud)
    VALUES(p_environment,p_sleeve_id,identity,p_evidence_json,p_evidence_digest,instrument_hash,terminal,status,
        filled,gross,fees,total_pa,total_fa);
    RETURN true;
END;
$$;

CREATE VIEW paper_ledger.hypothetical_disposal_journal AS
SELECT d.environment,d.sleeve_id,d.disposal_id,j.account_code,j.debit_aud,j.credit_aud
FROM paper_ledger.hypothetical_disposals d CROSS JOIN LATERAL (VALUES
    ('hypothetical_cash',greatest(d.net_proceeds_aud,0),greatest(-d.net_proceeds_aud,0)),
    ('hypothetical_inventory',0::numeric,d.cost_basis_aud),
    ('hypothetical_realized_pnl',greatest(-d.realized_pnl_aud,0),greatest(d.realized_pnl_aud,0))
) j(account_code,debit_aud,credit_aud);
CREATE VIEW paper_ledger.hypothetical_disposal_balances AS
WITH scoped AS (
    SELECT b.*, NOT EXISTS(SELECT 1 FROM paper_ledger.reservations r
        LEFT JOIN paper_ledger.settlements s USING(environment,sleeve_id,reservation_id)
        LEFT JOIN paper_ledger.position_acquisitions a USING(environment,sleeve_id,reservation_id)
        WHERE r.environment=b.environment AND r.sleeve_id=b.sleeve_id
          AND (s.reservation_id IS NULL OR (s.spend_aud+s.fee_aud>0 AND a.reservation_id IS NULL))) AS basis_complete
    FROM paper_ledger.balances b
)
SELECT b.environment,b.sleeve_id,b.available_cash_aud AS actual_available_cash_aud,
       b.consumed_cash_aud AS actual_consumed_cash_aud,
       coalesce(d.net,0) AS hypothetical_net_proceeds_aud,
       CASE WHEN b.basis_complete THEN b.available_cash_aud+coalesce(d.net,0) END AS hypothetical_available_cash_aud,
       CASE WHEN b.basis_complete THEN coalesce(l.basis,0) END AS hypothetical_remaining_basis_aud,
       coalesce(d.pnl,0) AS hypothetical_realized_pnl_aud,b.basis_complete
FROM scoped b
LEFT JOIN (SELECT environment,sleeve_id,sum(net_proceeds_aud) net,sum(realized_pnl_aud) pnl
           FROM paper_ledger.hypothetical_disposals GROUP BY environment,sleeve_id) d USING(environment,sleeve_id)
LEFT JOIN (SELECT environment,sleeve_id,sum(remaining_principal_aud+remaining_fees_aud) basis
           FROM paper_ledger.hypothetical_fifo_lots GROUP BY environment,sleeve_id) l USING(environment,sleeve_id);
CREATE ROLE ai_quant_paper_disposal_recorder NOLOGIN NOINHERIT;
GRANT USAGE ON SCHEMA paper_ledger TO ai_quant_paper_disposal_recorder;
REVOKE ALL ON FUNCTION paper_ledger.record_hypothetical_disposal(text,text,text,text),
  paper_ledger.guard_hypothetical_fifo_acquisition() FROM PUBLIC;
REVOKE ALL ON paper_ledger.hypothetical_disposals,paper_ledger.hypothetical_disposal_fills,
  paper_ledger.hypothetical_fifo_matches,paper_ledger.hypothetical_fifo_lots,
  paper_ledger.hypothetical_disposal_journal,paper_ledger.hypothetical_disposal_balances FROM PUBLIC;
GRANT EXECUTE ON FUNCTION paper_ledger.record_hypothetical_disposal(text,text,text,text),
  paper_ledger.canonical_event_json(jsonb,integer)
  TO ai_quant_paper_disposal_recorder;
GRANT SELECT ON paper_ledger.hypothetical_disposals,paper_ledger.hypothetical_disposal_fills,
  paper_ledger.hypothetical_fifo_matches,paper_ledger.hypothetical_fifo_lots,
  paper_ledger.hypothetical_disposal_journal,paper_ledger.hypothetical_disposal_balances
  TO ai_quant_paper_disposal_recorder;
COMMIT;
