-- Durable, immutable synthetic PAPER event inbox. It verifies canonical wire
-- content and stream ordering, not financial semantics, source authenticity
-- or independent authorization. Appending evidence never places orders,
-- settles a reservation, changes exposure or releases capital.
BEGIN;

-- Serialize append with existing reserve/settle on the same sleeve lock.
-- Advancing a revision ensures a stale REPEATABLE READ snapshot fails rather
-- than operating on a prior stream horizon; financial amounts remain unchanged.
ALTER TABLE paper_ledger.sleeves
    ADD COLUMN event_inbox_revision bigint NOT NULL DEFAULT 0
        CHECK (event_inbox_revision >= 0);

CREATE TABLE paper_ledger.event_inbox (
    environment text NOT NULL CHECK (environment = 'paper'),
    sleeve_id text NOT NULL,
    reservation_id text NOT NULL,
    event_id uuid NOT NULL CHECK (event_id <> '00000000-0000-0000-0000-000000000000'),
    source_seq bigint NOT NULL CHECK (source_seq > 0),
    occurred_at timestamptz NOT NULL CHECK (isfinite(occurred_at)),
    observed_at timestamptz NOT NULL CHECK (isfinite(observed_at) AND observed_at >= occurred_at),
    envelope_digest text NOT NULL CHECK (envelope_digest ~ '^[a-f0-9]{64}$'),
    payload_digest text NOT NULL CHECK (payload_digest ~ '^[a-f0-9]{64}$'),
    envelope_json text NOT NULL CHECK (octet_length(envelope_json) BETWEEN 1 AND 4096),
    payload_json text NOT NULL CHECK (octet_length(payload_json) BETWEEN 1 AND 65536),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (environment, sleeve_id, event_id),
    UNIQUE (environment, sleeve_id, reservation_id, source_seq),
    FOREIGN KEY (environment, sleeve_id, reservation_id)
        REFERENCES paper_ledger.reservations (environment, sleeve_id, reservation_id),
    CHECK (envelope_digest = encode(sha256(convert_to(envelope_json, 'UTF8')), 'hex')),
    CHECK (payload_digest = encode(sha256(convert_to(payload_json, 'UTF8')), 'hex'))
);

CREATE FUNCTION paper_ledger.reject_event_rewrite()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, paper_ledger
AS $$
BEGIN
    RAISE EXCEPTION 'immutable event inbox' USING ERRCODE = '55000';
END;
$$;
CREATE TRIGGER event_inbox_immutable
BEFORE UPDATE OR DELETE OR TRUNCATE ON paper_ledger.event_inbox
FOR EACH STATEMENT EXECUTE FUNCTION paper_ledger.reject_event_rewrite();

-- Recreate the project's bounded v1 compact, key-sorted JSON format rather than
-- hashing PostgreSQL's JSONB serialization (which has a different key order).
-- The Python wire contract allows strings, booleans, null, signed 64-bit ints,
-- objects and arrays; fractional financial values travel as strings. JSONB
-- conversion plus exact text comparison also rejects duplicate keys.
CREATE FUNCTION paper_ledger.canonical_event_json(p_value jsonb, p_depth integer DEFAULT 0)
RETURNS text
LANGUAGE plpgsql
IMMUTABLE STRICT
SET search_path = pg_catalog, paper_ledger
AS $$
DECLARE
    result text;
BEGIN
    IF p_depth > 64 THEN
        RAISE EXCEPTION 'canonical event nesting exceeds supported depth' USING ERRCODE = '22023';
    END IF;
    CASE jsonb_typeof(p_value)
        WHEN 'object' THEN
            SELECT '{' || coalesce(string_agg(to_jsonb(k)::text || ':' ||
                   paper_ledger.canonical_event_json(v, p_depth + 1), ',' ORDER BY k COLLATE "C"), '') || '}'
                INTO result FROM jsonb_each(p_value) AS item(k, v);
        WHEN 'array' THEN
            SELECT '[' || coalesce(string_agg(paper_ledger.canonical_event_json(v, p_depth + 1),
                   ',' ORDER BY n), '') || ']'
                INTO result FROM jsonb_array_elements(p_value) WITH ORDINALITY AS item(v, n);
        WHEN 'number' THEN
            result := p_value::text;
            IF result !~ '^-?(0|[1-9][0-9]*)$' OR
                    result::numeric NOT BETWEEN -9223372036854775808 AND 9223372036854775807 THEN
                RAISE EXCEPTION 'canonical event numbers must be signed 64-bit integers' USING ERRCODE = '22023';
            END IF;
        ELSE
            result := p_value::text;
    END CASE;
    RETURN result;
END;
$$;

CREATE FUNCTION paper_ledger.append_event(
    p_environment text,
    p_sleeve_id text,
    p_reservation_id text,
    p_envelope_json text,
    p_envelope_digest text,
    p_payload_json text
)
RETURNS boolean
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, paper_ledger
AS $$
DECLARE
    envelope jsonb;
    payload jsonb;
    event_uuid uuid;
    sequence_number bigint;
    occurred_text text;
    observed_text text;
    occurred timestamptz;
    observed timestamptz;
    payload_hash text;
    prior paper_ledger.event_inbox%ROWTYPE;
    last_event paper_ledger.event_inbox%ROWTYPE;
    canonical_uuid constant text := '^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$';
    canonical_timestamp constant text := '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z$';
BEGIN
    IF p_environment IS DISTINCT FROM 'paper' THEN
        RAISE EXCEPTION 'paper only' USING ERRCODE = '22023';
    END IF;
    IF p_sleeve_id IS NULL OR p_sleeve_id !~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$'
            OR p_reservation_id IS NULL OR p_reservation_id !~ canonical_uuid
            OR p_reservation_id = '00000000-0000-0000-0000-000000000000' THEN
        RAISE EXCEPTION 'invalid event reservation scope' USING ERRCODE = '22023';
    END IF;
    IF p_envelope_json IS NULL OR octet_length(p_envelope_json) NOT BETWEEN 1 AND 4096
            OR p_payload_json IS NULL OR octet_length(p_payload_json) NOT BETWEEN 1 AND 65536 THEN
        RAISE EXCEPTION 'invalid event wire size' USING ERRCODE = '22023';
    END IF;
    IF p_envelope_digest IS NULL OR p_envelope_digest !~ '^[a-f0-9]{64}$' OR
            p_envelope_digest <> encode(sha256(convert_to(p_envelope_json, 'UTF8')), 'hex') THEN
        RAISE EXCEPTION 'envelope digest mismatch' USING ERRCODE = '22023';
    END IF;
    envelope := p_envelope_json::jsonb;
    payload := p_payload_json::jsonb;
    IF paper_ledger.canonical_event_json(envelope) <> p_envelope_json OR
            paper_ledger.canonical_event_json(payload) <> p_payload_json THEN
        RAISE EXCEPTION 'noncanonical event wire JSON' USING ERRCODE = '22023';
    END IF;
    IF jsonb_typeof(envelope) <> 'object' OR jsonb_typeof(payload) <> 'object' THEN
        RAISE EXCEPTION 'invalid event wire object' USING ERRCODE = '22023';
    END IF;
    IF NOT (envelope ?& ARRAY['schema_version','event_id','scope','occurred_at','observed_at',
                             'source_seq','correlation_id','payload_hash'])
            OR (SELECT count(*) FROM jsonb_object_keys(envelope)) <> 8
            OR envelope->'schema_version' <> '1'::jsonb
            OR jsonb_typeof(envelope->'event_id') <> 'string'
            OR jsonb_typeof(envelope->'correlation_id') <> 'string'
            OR jsonb_typeof(envelope->'occurred_at') <> 'string'
            OR jsonb_typeof(envelope->'observed_at') <> 'string'
            OR jsonb_typeof(envelope->'payload_hash') <> 'string'
            OR jsonb_typeof(envelope->'source_seq') <> 'number' THEN
        RAISE EXCEPTION 'invalid v1 event envelope' USING ERRCODE = '22023';
    END IF;
    IF envelope->'scope' <> jsonb_build_object('sleeve',p_sleeve_id,'environment',p_environment)
            OR envelope->>'correlation_id' <> p_reservation_id THEN
        RAISE EXCEPTION 'event envelope scope mismatch' USING ERRCODE = '22023';
    END IF;
    IF envelope->>'event_id' !~ canonical_uuid
            OR envelope->>'event_id' = '00000000-0000-0000-0000-000000000000' THEN
        RAISE EXCEPTION 'invalid event identity' USING ERRCODE = '22023';
    END IF;
    event_uuid := (envelope->>'event_id')::uuid;
    sequence_number := (envelope->>'source_seq')::bigint;
    IF sequence_number <= 0 THEN
        RAISE EXCEPTION 'invalid event sequence' USING ERRCODE = '22023';
    END IF;
    occurred_text := envelope->>'occurred_at';
    observed_text := envelope->>'observed_at';
    IF occurred_text !~ canonical_timestamp OR observed_text !~ canonical_timestamp THEN
        RAISE EXCEPTION 'invalid canonical UTC event timestamp' USING ERRCODE = '22023';
    END IF;
    occurred := occurred_text::timestamptz;
    observed := observed_text::timestamptz;
    IF to_char(occurred AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"') <> occurred_text
            OR to_char(observed AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"') <> observed_text
            OR observed < occurred THEN
        RAISE EXCEPTION 'invalid event chronology' USING ERRCODE = '22023';
    END IF;
    payload_hash := envelope->>'payload_hash';
    IF payload_hash !~ '^[a-f0-9]{64}$' OR payload_hash <> encode(sha256(convert_to(p_payload_json, 'UTF8')), 'hex') THEN
        RAISE EXCEPTION 'payload digest mismatch' USING ERRCODE = '22023';
    END IF;
    IF NOT (payload @> jsonb_build_object('schema_version', 1, 'event_id', envelope->>'event_id',
                 'sleeve',p_sleeve_id,'environment',p_environment,'order_id',p_reservation_id,
                 'sequence',sequence_number,'occurred_at',occurred_text,'observed_at',observed_text)) THEN
        RAISE EXCEPTION 'event payload metadata mismatch' USING ERRCODE = '22023';
    END IF;

    PERFORM 1 FROM paper_ledger.sleeves
        WHERE environment = p_environment AND sleeve_id = p_sleeve_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'unknown paper sleeve' USING ERRCODE = '22023';
    END IF;
    PERFORM 1 FROM paper_ledger.reservations
        WHERE environment = p_environment AND sleeve_id = p_sleeve_id AND reservation_id = p_reservation_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'unknown paper reservation' USING ERRCODE = '22023';
    END IF;

    SELECT * INTO prior FROM paper_ledger.event_inbox
        WHERE environment = p_environment AND sleeve_id = p_sleeve_id AND event_id = event_uuid;
    IF FOUND THEN
        IF prior.reservation_id <> p_reservation_id OR prior.envelope_digest <> p_envelope_digest
                OR prior.payload_digest <> payload_hash OR prior.envelope_json <> p_envelope_json
                OR prior.payload_json <> p_payload_json THEN
            RAISE EXCEPTION 'conflicting event identity' USING ERRCODE = '23505';
        END IF;
        RETURN false;
    END IF;
    IF EXISTS (SELECT 1 FROM paper_ledger.settlements WHERE environment = p_environment
            AND sleeve_id = p_sleeve_id AND reservation_id = p_reservation_id) THEN
        RAISE EXCEPTION 'paper reservation already settled' USING ERRCODE = '55000';
    END IF;
    SELECT * INTO last_event FROM paper_ledger.event_inbox
        WHERE environment = p_environment AND sleeve_id = p_sleeve_id AND reservation_id = p_reservation_id
        ORDER BY source_seq DESC LIMIT 1;
    IF FOUND THEN
        IF sequence_number <= last_event.source_seq THEN
            RAISE EXCEPTION 'conflicting event sequence' USING ERRCODE = '23505';
        END IF;
        IF sequence_number - last_event.source_seq <> 1 THEN
            RAISE EXCEPTION 'event sequence gap' USING ERRCODE = '22023';
        END IF;
        IF occurred < last_event.occurred_at OR observed < last_event.observed_at THEN
            RAISE EXCEPTION 'event chronology regressed' USING ERRCODE = '22023';
        END IF;
    ELSIF sequence_number <> 1 THEN
        RAISE EXCEPTION 'event sequence gap' USING ERRCODE = '22023';
    END IF;

    UPDATE paper_ledger.sleeves SET event_inbox_revision = event_inbox_revision + 1
        WHERE environment = p_environment AND sleeve_id = p_sleeve_id;
    INSERT INTO paper_ledger.event_inbox (environment,sleeve_id,reservation_id,event_id,
          source_seq,occurred_at,observed_at,envelope_digest,payload_digest,envelope_json,payload_json)
        VALUES (p_environment,p_sleeve_id,p_reservation_id,event_uuid,sequence_number,
          occurred,observed,p_envelope_digest,payload_hash,p_envelope_json,p_payload_json);
    RETURN true;
END;
$$;

REVOKE ALL ON ALL TABLES IN SCHEMA paper_ledger FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA paper_ledger FROM PUBLIC;
COMMIT;
