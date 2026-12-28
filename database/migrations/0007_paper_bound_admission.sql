-- Restrict paper admission to the canonical candidate already authorized.
-- Grant issuance remains a trusted synthetic risk decision. The new boundary
-- independently checks the actual stored mandate and candidate time fence
-- while holding the existing sleeve lock, without an external side effect.
BEGIN;

CREATE FUNCTION paper_ledger.consume_bound_authorization(
    p_environment text,p_sleeve_id text,p_authorization_id text,p_reservation_id text,
    p_intent_digest text,p_version bigint,p_epoch bigint,p_commitment_aud numeric,
    p_candidate_json text
)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog,paper_ledger,pg_temp
AS $$
DECLARE
    candidate jsonb;
    policy jsonb;
    proposal jsonb;
    snap jsonb;
    m paper_ledger.mandates%ROWTYPE;
    grant_row paper_ledger.authorizations%ROWTYPE;
    stamp_text text;
    stamp timestamptz;
    deadline timestamptz;
    observed_now timestamptz;
    created boolean;
    canonical_timestamp constant text := '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z$';
    numeric_wire constant text := '^(0|[1-9][0-9]{0,12})(\.[0-9]{1,16})?$';
BEGIN
    PERFORM paper_ledger.lock_authority_scope(p_environment,p_sleeve_id);
    PERFORM paper_ledger.validate_authorization_binding(p_authorization_id,p_reservation_id,
        p_intent_digest,p_version,p_epoch,p_commitment_aud);
    IF p_candidate_json IS NULL OR octet_length(p_candidate_json) NOT BETWEEN 1 AND 65536
        OR encode(sha256(convert_to(p_candidate_json,'UTF8')),'hex') <> p_intent_digest THEN
        RAISE EXCEPTION 'candidate preimage digest mismatch' USING ERRCODE='22023';
    END IF;
    candidate := p_candidate_json::jsonb;
    IF paper_ledger.canonical_event_json(candidate) <> p_candidate_json
        OR jsonb_typeof(candidate) IS DISTINCT FROM 'object'
        OR candidate->>'contract' IS DISTINCT FROM 'paper-candidate'
        OR candidate->'schema_version' IS DISTINCT FROM '1'::jsonb
        OR candidate->>'risk_policy' IS DISTINCT FROM 'paper-fixture-v1'
        OR candidate#>>'{order,order_id}' IS DISTINCT FROM p_reservation_id
        OR candidate#>'{order,proposal,scope}' IS DISTINCT FROM
            jsonb_build_object('environment',p_environment,'sleeve',p_sleeve_id)
        OR candidate#>'{snapshot,scope}' IS DISTINCT FROM
            jsonb_build_object('environment',p_environment,'sleeve',p_sleeve_id)
        OR candidate#>'{snapshot,reconciled}' IS DISTINCT FROM 'true'::jsonb
        OR candidate#>'{snapshot,unknown_commitments}' IS DISTINCT FROM 'false'::jsonb
        OR candidate#>>'{risk,cash_commitment_aud}' IS NULL
        OR candidate#>>'{risk,cash_commitment_aud}' !~ numeric_wire
        OR (candidate#>>'{risk,cash_commitment_aud}')::numeric <> p_commitment_aud
        THEN
        RAISE EXCEPTION 'candidate scope or binding mismatch' USING ERRCODE='22023';
    END IF;
    SELECT * INTO grant_row FROM paper_ledger.authorizations
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id AND authorization_id=p_authorization_id;
    IF NOT FOUND OR grant_row.reservation_id <> p_reservation_id OR grant_row.intent_digest <> p_intent_digest
        OR grant_row.mandate_version <> p_version OR grant_row.epoch <> p_epoch
        OR grant_row.commitment_aud <> p_commitment_aud THEN
        RAISE EXCEPTION 'missing or conflicting authorization binding' USING ERRCODE='22023';
    END IF;
    -- Historical duplicate is only a read of an existing receipt; no new risk.
    IF EXISTS (SELECT 1 FROM paper_ledger.authorization_consumptions
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id AND authorization_id=p_authorization_id) THEN
        RETURN false;
    END IF;
    m := paper_ledger.current_mandate(p_environment,p_sleeve_id,p_version,p_epoch);
    policy := candidate->'mandate';
    proposal := candidate#>'{order,proposal}';
    snap := candidate->'snapshot';
    IF (policy->>'min_win_probability') IS NULL OR policy->>'min_win_probability' !~ numeric_wire
       OR (policy->>'capital_aud') IS NULL OR policy->>'capital_aud' !~ numeric_wire
       OR (policy->>'max_notional_pct') IS NULL OR policy->>'max_notional_pct' !~ numeric_wire
       OR (policy->>'max_loss_pct') IS NULL OR policy->>'max_loss_pct' !~ numeric_wire
       OR (policy->>'min_win_probability')::numeric IS DISTINCT FROM m.p_min
       OR (policy->>'capital_aud')::numeric IS DISTINCT FROM m.capital_aud
       OR (policy->>'max_notional_pct')::numeric IS DISTINCT FROM m.max_notional_pct
       OR (policy->>'max_loss_pct')::numeric IS DISTINCT FROM m.max_loss_pct
       OR proposal->>'win_probability' IS NULL OR proposal->>'win_probability' !~ numeric_wire
       OR (proposal->>'win_probability')::numeric NOT BETWEEN m.p_min AND 1
       THEN
       RAISE EXCEPTION 'candidate does not match current paper mandate' USING ERRCODE='55000';
    END IF;
    observed_now := clock_timestamp();
    deadline := least(m.expires_at,grant_row.expires_at);
    FOREACH stamp_text IN ARRAY ARRAY[
        candidate#>>'{order,created_at}',proposal->>'observed_at',snap->>'observed_at',
        candidate->>'instrument_observed_at'
    ] LOOP
        IF stamp_text IS NULL OR stamp_text !~ canonical_timestamp THEN
            RAISE EXCEPTION 'invalid candidate observation' USING ERRCODE='22023';
        END IF;
        stamp := stamp_text::timestamptz;
        IF to_char(stamp AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"') <> stamp_text
           OR stamp > observed_now THEN
            RAISE EXCEPTION 'invalid or future candidate observation' USING ERRCODE='22023';
        END IF;
        deadline := least(deadline,stamp+interval '60 seconds');
    END LOOP;
    stamp_text := proposal->>'expires_at';
    IF stamp_text IS NULL OR stamp_text !~ canonical_timestamp THEN
        RAISE EXCEPTION 'invalid candidate expiration' USING ERRCODE='22023';
    END IF;
    stamp := stamp_text::timestamptz;
    IF to_char(stamp AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"') <> stamp_text THEN
        RAISE EXCEPTION 'invalid candidate expiration' USING ERRCODE='22023';
    END IF;
    deadline := least(deadline,stamp);
    IF observed_now >= deadline THEN
        RAISE EXCEPTION 'candidate expired before reservation' USING ERRCODE='55000';
    END IF;
    created := paper_ledger.consume_authorization(p_environment,p_sleeve_id,p_authorization_id,
        p_reservation_id,p_intent_digest,p_version,p_epoch,p_commitment_aud);
    IF created AND clock_timestamp() >= deadline THEN
        RAISE EXCEPTION 'candidate expired during reservation' USING ERRCODE='55000';
    END IF;
    RETURN created;
END;
$$;

REVOKE ALL ON FUNCTION paper_ledger.consume_bound_authorization(text,text,text,text,text,bigint,bigint,numeric,text) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION paper_ledger.consume_authorization(text,text,text,text,text,bigint,bigint,numeric) FROM ai_quant_paper_admitter;
GRANT EXECUTE ON FUNCTION paper_ledger.consume_bound_authorization(text,text,text,text,text,bigint,bigint,numeric,text) TO ai_quant_paper_admitter;
COMMIT;
