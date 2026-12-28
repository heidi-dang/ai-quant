-- Durable PAPER fixture authority. This migration assumes a private synthetic
-- database and a trusted migration owner. It does not authenticate users,
-- certify the four risk parameters, verify digital signatures, or execute orders.
-- The legacy owner-only reserve() API remains available for historical fixtures;
-- the three new non-login capability roles cannot use it or write tables.
BEGIN;

-- Deliberately refuse a listening or non-fixture cluster before role creation.
-- The scripts create these private paths with mode 0700 and no TCP listener.
DO $$
BEGIN
    IF current_setting('listen_addresses') <> '' OR
       current_setting('unix_socket_directories') !~ '^/tmp/ai-quant-((pg|driver)\.[A-Za-z0-9]+|role-[A-Za-z0-9_-]+)/socket$'
       OR current_database() NOT IN ('postgres','ai_quant_paper_fixture','ai_quant_paper_authority_fixture') THEN
        RAISE EXCEPTION 'paper authority migration requires a private non-listening fixture cluster';
    END IF;
END;
$$;

ALTER TABLE paper_ledger.sleeves
    ADD COLUMN authority_revision bigint NOT NULL DEFAULT 0 CHECK (authority_revision >= 0);

-- Preserve the user's requested percentages, not a relaxed risk policy. The
-- independent paper risk evaluator applies the tighter 10% notional / 1% loss
-- caps; these stored fields do not themselves certify an intent.
CREATE TABLE paper_ledger.mandates (
    environment text NOT NULL CHECK (environment = 'paper'),
    sleeve_id text NOT NULL,
    version bigint NOT NULL CHECK (version > 0),
    epoch bigint NOT NULL CHECK (epoch > 0),
    expires_at timestamptz NOT NULL CHECK (isfinite(expires_at)),
    p_min numeric NOT NULL CHECK (p_min BETWEEN 0 AND 1 AND scale(p_min) <= 8),
    capital_aud paper_ledger.aud_amount NOT NULL CHECK (capital_aud > 0 AND scale(capital_aud) <= 8),
    max_notional_pct numeric NOT NULL CHECK (max_notional_pct > 0 AND max_notional_pct <= 100
                                            AND scale(max_notional_pct) <= 8),
    max_loss_pct numeric NOT NULL CHECK (max_loss_pct > 0 AND max_loss_pct <= 100
                                         AND scale(max_loss_pct) <= 8),
    activated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (environment, sleeve_id, version),
    UNIQUE (environment, sleeve_id, version, epoch),
    FOREIGN KEY (environment, sleeve_id) REFERENCES paper_ledger.sleeves (environment, sleeve_id),
    CHECK (expires_at > activated_at)
);

CREATE TABLE paper_ledger.authority_state (
    environment text NOT NULL CHECK (environment = 'paper'),
    sleeve_id text NOT NULL,
    version bigint NOT NULL CHECK (version > 0),
    epoch bigint NOT NULL CHECK (epoch > 0),
    active boolean NOT NULL,
    PRIMARY KEY (environment, sleeve_id),
    FOREIGN KEY (environment, sleeve_id, version)
        REFERENCES paper_ledger.mandates (environment, sleeve_id, version)
);

CREATE TABLE paper_ledger.mandate_revocations (
    environment text NOT NULL CHECK (environment = 'paper'),
    sleeve_id text NOT NULL,
    version bigint NOT NULL,
    revoked_epoch bigint NOT NULL,
    new_epoch bigint NOT NULL CHECK (new_epoch = revoked_epoch + 1),
    revoked_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (environment, sleeve_id, version, revoked_epoch),
    FOREIGN KEY (environment, sleeve_id, version, revoked_epoch)
        REFERENCES paper_ledger.mandates (environment, sleeve_id, version, epoch)
);

CREATE TABLE paper_ledger.authorizations (
    environment text NOT NULL CHECK (environment = 'paper'),
    sleeve_id text NOT NULL,
    authorization_id text NOT NULL CHECK (authorization_id ~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$'),
    reservation_id text NOT NULL CHECK (reservation_id ~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$'),
    intent_digest text NOT NULL CHECK (intent_digest ~ '^[a-f0-9]{64}$'),
    mandate_version bigint NOT NULL,
    epoch bigint NOT NULL,
    expires_at timestamptz NOT NULL CHECK (isfinite(expires_at)),
    commitment_aud paper_ledger.aud_amount NOT NULL CHECK (commitment_aud > 0),
    authorized_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (environment, sleeve_id, authorization_id),
    UNIQUE (environment, sleeve_id, authorization_id, reservation_id, intent_digest, commitment_aud),
    FOREIGN KEY (environment, sleeve_id, mandate_version, epoch)
        REFERENCES paper_ledger.mandates (environment, sleeve_id, version, epoch),
    CHECK (expires_at > authorized_at)
);

ALTER TABLE paper_ledger.reservations
    ADD UNIQUE (environment,sleeve_id,reservation_id,proposal_digest,commitment_aud);

CREATE TABLE paper_ledger.authorization_consumptions (
    environment text NOT NULL CHECK (environment = 'paper'),
    sleeve_id text NOT NULL,
    authorization_id text NOT NULL,
    reservation_id text NOT NULL,
    intent_digest text NOT NULL,
    commitment_aud paper_ledger.aud_amount NOT NULL,
    consumed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (environment, sleeve_id, authorization_id),
    UNIQUE (environment, sleeve_id, reservation_id),
    UNIQUE (environment, sleeve_id, intent_digest),
    FOREIGN KEY (environment,sleeve_id,authorization_id,reservation_id,intent_digest,commitment_aud)
        REFERENCES paper_ledger.authorizations (environment,sleeve_id,authorization_id,reservation_id,intent_digest,commitment_aud),
    FOREIGN KEY (environment,sleeve_id,reservation_id,intent_digest,commitment_aud)
        REFERENCES paper_ledger.reservations (environment,sleeve_id,reservation_id,proposal_digest,commitment_aud)
);

CREATE FUNCTION paper_ledger.reject_authority_rewrite()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, paper_ledger, pg_temp
AS $$
BEGIN
    RAISE EXCEPTION 'immutable paper authority audit' USING ERRCODE = '55000';
END;
$$;
CREATE TRIGGER mandate_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON paper_ledger.mandates
FOR EACH STATEMENT EXECUTE FUNCTION paper_ledger.reject_authority_rewrite();
CREATE TRIGGER revocation_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON paper_ledger.mandate_revocations
FOR EACH STATEMENT EXECUTE FUNCTION paper_ledger.reject_authority_rewrite();
CREATE TRIGGER authorization_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON paper_ledger.authorizations
FOR EACH STATEMENT EXECUTE FUNCTION paper_ledger.reject_authority_rewrite();
CREATE TRIGGER consumption_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON paper_ledger.authorization_consumptions
FOR EACH STATEMENT EXECUTE FUNCTION paper_ledger.reject_authority_rewrite();

-- An exact immutable receipt is projected from two immutable records.
CREATE VIEW paper_ledger.authorization_receipts AS
SELECT a.environment,a.sleeve_id,a.authorization_id,a.reservation_id,a.intent_digest,
       a.mandate_version,a.epoch,a.expires_at,a.commitment_aud,a.authorized_at,c.consumed_at
FROM paper_ledger.authorization_consumptions c
JOIN paper_ledger.authorizations a USING (environment,sleeve_id,authorization_id,reservation_id,intent_digest,commitment_aud);

-- Private helpers are callable only by the migration owner or the guarded
-- SECURITY DEFINER entry points. All callers lock the identical sleeve row.
CREATE FUNCTION paper_ledger.lock_authority_scope(p_environment text,p_sleeve_id text)
RETURNS paper_ledger.sleeves
LANGUAGE plpgsql
SET search_path = pg_catalog, paper_ledger, pg_temp
AS $$
DECLARE
    s paper_ledger.sleeves%ROWTYPE;
BEGIN
    IF p_environment IS DISTINCT FROM 'paper' THEN
        RAISE EXCEPTION 'paper only' USING ERRCODE = '22023';
    END IF;
    IF p_sleeve_id IS NULL OR p_sleeve_id !~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$' THEN
        RAISE EXCEPTION 'invalid paper sleeve' USING ERRCODE = '22023';
    END IF;
    SELECT * INTO s FROM paper_ledger.sleeves
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'unknown paper sleeve' USING ERRCODE = '22023';
    END IF;
    RETURN s;
END;
$$;

CREATE FUNCTION paper_ledger.current_mandate(p_environment text,p_sleeve_id text,
                                             p_version bigint,p_epoch bigint)
RETURNS paper_ledger.mandates
LANGUAGE plpgsql
SET search_path = pg_catalog, paper_ledger, pg_temp
AS $$
DECLARE
    m paper_ledger.mandates%ROWTYPE;
BEGIN
    SELECT m0.* INTO m FROM paper_ledger.authority_state s
        JOIN paper_ledger.mandates m0 USING (environment,sleeve_id,version)
        WHERE s.environment=p_environment AND s.sleeve_id=p_sleeve_id
        AND s.active AND s.version=p_version AND s.epoch=p_epoch AND m0.epoch=p_epoch;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'stale or inactive paper mandate' USING ERRCODE = '55000';
    END IF;
    IF m.expires_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'paper mandate expired' USING ERRCODE = '55000';
    END IF;
    RETURN m;
END;
$$;

CREATE FUNCTION paper_ledger.validate_authorization_binding(
    p_authorization_id text,p_reservation_id text,p_intent_digest text,
    p_version bigint,p_epoch bigint,p_commitment_aud numeric)
RETURNS void
LANGUAGE plpgsql
SET search_path = pg_catalog, paper_ledger, pg_temp
AS $$
BEGIN
    IF p_authorization_id IS NULL OR p_authorization_id !~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$'
        OR p_reservation_id IS NULL OR p_reservation_id !~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$'
        OR p_intent_digest IS NULL OR p_intent_digest !~ '^[a-f0-9]{64}$'
        OR p_version IS NULL OR p_version <= 0 OR p_epoch IS NULL OR p_epoch <= 0 THEN
        RAISE EXCEPTION 'invalid authorization binding' USING ERRCODE = '22023';
    END IF;
    IF p_commitment_aud IS NULL OR NOT (p_commitment_aud > 0
           AND p_commitment_aud <= 1000000000000 AND scale(p_commitment_aud) <= 16) THEN
        RAISE EXCEPTION 'invalid authorized commitment' USING ERRCODE = '22023';
    END IF;
END;
$$;

CREATE FUNCTION paper_ledger.activate_mandate(
    p_environment text,p_sleeve_id text,p_version bigint,p_expires_at timestamptz,
    p_min numeric,p_capital_aud numeric,p_max_notional_pct numeric,p_max_loss_pct numeric)
RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, paper_ledger, pg_temp
AS $$
DECLARE
    s paper_ledger.sleeves%ROWTYPE;
    current_state paper_ledger.authority_state%ROWTYPE;
    prior paper_ledger.mandates%ROWTYPE;
    next_epoch bigint;
BEGIN
    s := paper_ledger.lock_authority_scope(p_environment,p_sleeve_id);
    IF p_version IS NULL OR p_version <= 0 OR p_expires_at IS NULL OR NOT isfinite(p_expires_at)
        OR p_min IS NULL OR NOT (p_min BETWEEN 0 AND 1 AND scale(p_min) <= 8)
        OR p_capital_aud IS NULL OR NOT (p_capital_aud > 0 AND p_capital_aud <= s.capital_limit_aud
                                         AND scale(p_capital_aud) <= 8)
        OR p_max_notional_pct IS NULL OR NOT (p_max_notional_pct > 0 AND p_max_notional_pct <= 100
                                               AND scale(p_max_notional_pct) <= 8)
        OR p_max_loss_pct IS NULL OR NOT (p_max_loss_pct > 0 AND p_max_loss_pct <= 100
                                           AND scale(p_max_loss_pct) <= 8) THEN
        RAISE EXCEPTION 'invalid paper mandate' USING ERRCODE = '22023';
    END IF;
    SELECT * INTO current_state FROM paper_ledger.authority_state
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id;
    SELECT * INTO prior FROM paper_ledger.mandates
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id AND version=p_version;
    IF FOUND THEN
        IF prior.expires_at <> p_expires_at OR prior.p_min <> p_min OR prior.capital_aud <> p_capital_aud
            OR prior.max_notional_pct <> p_max_notional_pct OR prior.max_loss_pct <> p_max_loss_pct THEN
            RAISE EXCEPTION 'conflicting mandate version' USING ERRCODE = '23505';
        END IF;
        -- Historical replay does not change active state or restore a revoked epoch.
        RETURN prior.epoch;
    END IF;
    IF p_version <> coalesce(current_state.version,0) + 1 THEN
        RAISE EXCEPTION 'mandate version gap' USING ERRCODE = '22023';
    END IF;
    IF p_expires_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'paper mandate expired' USING ERRCODE = '55000';
    END IF;
    next_epoch := coalesce(current_state.epoch,0) + 1;
    INSERT INTO paper_ledger.mandates
        (environment,sleeve_id,version,epoch,expires_at,p_min,capital_aud,max_notional_pct,max_loss_pct)
        VALUES (p_environment,p_sleeve_id,p_version,next_epoch,p_expires_at,p_min,p_capital_aud,
                p_max_notional_pct,p_max_loss_pct);
    INSERT INTO paper_ledger.authority_state(environment,sleeve_id,version,epoch,active)
        VALUES(p_environment,p_sleeve_id,p_version,next_epoch,true)
        ON CONFLICT (environment,sleeve_id) DO UPDATE SET version=excluded.version,
            epoch=excluded.epoch,active=true;
    UPDATE paper_ledger.sleeves SET authority_revision=authority_revision+1
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id;
    RETURN next_epoch;
END;
$$;

CREATE FUNCTION paper_ledger.revoke_mandate(p_environment text,p_sleeve_id text,
                                            p_version bigint,p_epoch bigint)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog,paper_ledger,pg_temp
AS $$
BEGIN
    PERFORM paper_ledger.lock_authority_scope(p_environment,p_sleeve_id);
    IF p_version IS NULL OR p_version <= 0 OR p_epoch IS NULL OR p_epoch <= 0 THEN
        RAISE EXCEPTION 'invalid revocation binding' USING ERRCODE = '22023';
    END IF;
    IF EXISTS (SELECT 1 FROM paper_ledger.mandate_revocations
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id
        AND version=p_version AND revoked_epoch=p_epoch) THEN
        RETURN false;
    END IF;
    UPDATE paper_ledger.authority_state SET epoch=epoch+1,active=false
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id
        AND version=p_version AND epoch=p_epoch AND active;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'stale or inactive paper mandate' USING ERRCODE = '55000';
    END IF;
    INSERT INTO paper_ledger.mandate_revocations
        (environment,sleeve_id,version,revoked_epoch,new_epoch)
        VALUES(p_environment,p_sleeve_id,p_version,p_epoch,p_epoch+1);
    UPDATE paper_ledger.sleeves SET authority_revision=authority_revision+1
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id;
    RETURN true;
END;
$$;

CREATE FUNCTION paper_ledger.authorize_intent(
    p_environment text,p_sleeve_id text,p_authorization_id text,p_reservation_id text,
    p_intent_digest text,p_version bigint,p_epoch bigint,p_expires_at timestamptz,
    p_commitment_aud numeric)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog,paper_ledger,pg_temp
AS $$
DECLARE
    prior paper_ledger.authorizations%ROWTYPE;
    m paper_ledger.mandates%ROWTYPE;
BEGIN
    PERFORM paper_ledger.lock_authority_scope(p_environment,p_sleeve_id);
    PERFORM paper_ledger.validate_authorization_binding(p_authorization_id,p_reservation_id,
        p_intent_digest,p_version,p_epoch,p_commitment_aud);
    IF p_expires_at IS NULL OR NOT isfinite(p_expires_at) THEN
        RAISE EXCEPTION 'invalid authorization expiry' USING ERRCODE = '22023';
    END IF;
    SELECT * INTO prior FROM paper_ledger.authorizations
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id AND authorization_id=p_authorization_id;
    IF FOUND THEN
        IF prior.reservation_id <> p_reservation_id OR prior.intent_digest <> p_intent_digest
            OR prior.mandate_version <> p_version OR prior.epoch <> p_epoch
            OR prior.expires_at <> p_expires_at OR prior.commitment_aud <> p_commitment_aud THEN
            RAISE EXCEPTION 'conflicting authorization identity' USING ERRCODE = '23505';
        END IF;
        RETURN false;
    END IF;
    m := paper_ledger.current_mandate(p_environment,p_sleeve_id,p_version,p_epoch);
    IF p_expires_at <= clock_timestamp() OR p_expires_at > m.expires_at THEN
        RAISE EXCEPTION 'invalid authorization expiry' USING ERRCODE = '22023';
    END IF;
    IF p_commitment_aud > m.capital_aud THEN
        RAISE EXCEPTION 'authorized commitment exceeds mandate capital' USING ERRCODE = '23514';
    END IF;
    IF EXISTS (SELECT 1 FROM paper_ledger.authorization_consumptions
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id AND intent_digest=p_intent_digest) THEN
        RAISE EXCEPTION 'paper intent digest already consumed' USING ERRCODE = '23505';
    END IF;
    IF EXISTS (SELECT 1 FROM paper_ledger.reservations WHERE environment=p_environment
        AND sleeve_id=p_sleeve_id AND reservation_id=p_reservation_id) THEN
        RAISE EXCEPTION 'reservation already exists' USING ERRCODE = '23505';
    END IF;
    INSERT INTO paper_ledger.authorizations
        (environment,sleeve_id,authorization_id,reservation_id,intent_digest,mandate_version,
         epoch,expires_at,commitment_aud)
        VALUES(p_environment,p_sleeve_id,p_authorization_id,p_reservation_id,p_intent_digest,
               p_version,p_epoch,p_expires_at,p_commitment_aud);
    UPDATE paper_ledger.sleeves SET authority_revision=authority_revision+1
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id;
    RETURN true;
END;
$$;

CREATE FUNCTION paper_ledger.consume_authorization(
    p_environment text,p_sleeve_id text,p_authorization_id text,p_reservation_id text,
    p_intent_digest text,p_version bigint,p_epoch bigint,p_commitment_aud numeric)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog,paper_ledger,pg_temp
AS $$
DECLARE
    s paper_ledger.sleeves%ROWTYPE;
    grant_row paper_ledger.authorizations%ROWTYPE;
    m paper_ledger.mandates%ROWTYPE;
    receipt_time timestamptz;
BEGIN
    s := paper_ledger.lock_authority_scope(p_environment,p_sleeve_id);
    PERFORM paper_ledger.validate_authorization_binding(p_authorization_id,p_reservation_id,
        p_intent_digest,p_version,p_epoch,p_commitment_aud);
    SELECT * INTO grant_row FROM paper_ledger.authorizations
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id AND authorization_id=p_authorization_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'unknown paper authorization' USING ERRCODE = '22023';
    END IF;
    IF grant_row.reservation_id <> p_reservation_id OR grant_row.intent_digest <> p_intent_digest
        OR grant_row.mandate_version <> p_version OR grant_row.epoch <> p_epoch
        OR grant_row.commitment_aud <> p_commitment_aud THEN
        RAISE EXCEPTION 'conflicting authorization binding' USING ERRCODE = '23505';
    END IF;
    -- A consumed grant can always return its exact historical receipt, even
    -- after expiry/revocation. It never creates a second reservation.
    IF EXISTS (SELECT 1 FROM paper_ledger.authorization_consumptions
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id AND authorization_id=p_authorization_id) THEN
        RETURN false;
    END IF;
    m := paper_ledger.current_mandate(p_environment,p_sleeve_id,p_version,p_epoch);
    IF grant_row.expires_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'paper authorization expired' USING ERRCODE = '55000';
    END IF;
    IF EXISTS (SELECT 1 FROM paper_ledger.authorization_consumptions
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id AND intent_digest=p_intent_digest) THEN
        RAISE EXCEPTION 'paper intent digest already consumed' USING ERRCODE = '23505';
    END IF;
    IF p_commitment_aud > m.capital_aud - s.reserved_cash_aud - s.consumed_cash_aud THEN
        RAISE EXCEPTION 'insufficient mandate capital' USING ERRCODE = '23514';
    END IF;
    IF NOT paper_ledger.reserve(p_environment,p_sleeve_id,p_reservation_id,p_intent_digest,p_commitment_aud) THEN
        RAISE EXCEPTION 'reservation already exists without matching consumption' USING ERRCODE = '23505';
    END IF;
    -- Recheck the clock after reservation writes. If a slow trigger/writer
    -- passed the expiry boundary, the entire operation must roll back.
    receipt_time := clock_timestamp();
    IF receipt_time >= grant_row.expires_at OR receipt_time >= m.expires_at THEN
        RAISE EXCEPTION 'paper authorization expired during admission' USING ERRCODE = '55000';
    END IF;
    INSERT INTO paper_ledger.authorization_consumptions
        (environment,sleeve_id,authorization_id,reservation_id,intent_digest,commitment_aud,consumed_at)
        VALUES(p_environment,p_sleeve_id,p_authorization_id,p_reservation_id,
               p_intent_digest,p_commitment_aud,receipt_time);
    UPDATE paper_ledger.sleeves SET authority_revision=authority_revision+1
        WHERE environment=p_environment AND sleeve_id=p_sleeve_id;
    RETURN true;
END;
$$;

-- These role names are intentionally new and creation fails closed if already
-- present. No login, no credentials and no memberships are created. The fixture
-- owner may SET ROLE for testing; production tenant grants/auth are future work.
CREATE ROLE ai_quant_paper_mandate_admin NOLOGIN NOINHERIT;
CREATE ROLE ai_quant_paper_authorizer NOLOGIN NOINHERIT;
CREATE ROLE ai_quant_paper_admitter NOLOGIN NOINHERIT;
REVOKE ALL ON ALL TABLES IN SCHEMA paper_ledger FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA paper_ledger FROM PUBLIC;
GRANT USAGE ON SCHEMA paper_ledger TO ai_quant_paper_mandate_admin,ai_quant_paper_authorizer,ai_quant_paper_admitter;
GRANT EXECUTE ON FUNCTION paper_ledger.activate_mandate(text,text,bigint,timestamptz,numeric,numeric,numeric,numeric),
    paper_ledger.revoke_mandate(text,text,bigint,bigint) TO ai_quant_paper_mandate_admin;
GRANT EXECUTE ON FUNCTION paper_ledger.authorize_intent(text,text,text,text,text,bigint,bigint,timestamptz,numeric)
    TO ai_quant_paper_authorizer;
GRANT EXECUTE ON FUNCTION paper_ledger.consume_authorization(text,text,text,text,text,bigint,bigint,numeric)
    TO ai_quant_paper_admitter;
GRANT SELECT ON paper_ledger.authorization_receipts TO ai_quant_paper_admitter;
COMMIT;
