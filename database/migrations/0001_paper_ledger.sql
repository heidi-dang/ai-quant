-- Initial offline PAPER-only reservation subledger, not an execution API.
-- A migration owner provisions synthetic sleeves. No application roles are granted
-- mutation privileges here. Independent risk, authorization, identity tenancy,
-- full balanced journals, releases, reconciliation and recovery are future work.
BEGIN;
CREATE SCHEMA paper_ledger;
REVOKE ALL ON SCHEMA paper_ledger FROM PUBLIC;

-- Exact NUMERIC avoids rounding inputs before validation. Sixteen decimal places
-- preserve products of two eight-decimal domain values. All values are AUD.
CREATE DOMAIN paper_ledger.aud_amount AS numeric
    CHECK (VALUE BETWEEN 0 AND 1000000000000 AND scale(VALUE) <= 16);

CREATE TABLE paper_ledger.sleeves (
    environment text NOT NULL CHECK (environment = 'paper'),
    sleeve_id text NOT NULL CHECK (sleeve_id ~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$'),
    opening_cash_aud paper_ledger.aud_amount NOT NULL,
    capital_limit_aud paper_ledger.aud_amount NOT NULL CHECK (capital_limit_aud > 0),
    reserved_cash_aud paper_ledger.aud_amount NOT NULL DEFAULT 0,
    PRIMARY KEY (environment, sleeve_id),
    CHECK (reserved_cash_aud <= opening_cash_aud),
    CHECK (reserved_cash_aud <= capital_limit_aud)
);

CREATE TABLE paper_ledger.reservations (
    environment text NOT NULL CHECK (environment = 'paper'),
    sleeve_id text NOT NULL,
    reservation_id text NOT NULL
        CHECK (reservation_id ~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$'),
    proposal_digest text NOT NULL CHECK (proposal_digest ~ '^[a-f0-9]{64}$'),
    commitment_aud paper_ledger.aud_amount NOT NULL CHECK (commitment_aud > 0),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (environment, sleeve_id, reservation_id),
    FOREIGN KEY (environment, sleeve_id)
        REFERENCES paper_ledger.sleeves (environment, sleeve_id)
);

CREATE FUNCTION paper_ledger.reject_audit_rewrite()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, paper_ledger
AS $$
BEGIN
    RAISE EXCEPTION 'immutable reservation audit' USING ERRCODE = '55000';
END;
$$;
CREATE TRIGGER reservation_audit_immutable
BEFORE UPDATE OR DELETE OR TRUNCATE ON paper_ledger.reservations
FOR EACH STATEMENT EXECUTE FUNCTION paper_ledger.reject_audit_rewrite();

-- This function only records an already computed cash commitment. The digest
-- binds duplicate requests to their recorded payload; it is not validated
-- authorization and does not prove an independent risk decision.
-- Return true for a first reservation, false for an exact prior reservation.
-- Scope rows are updated, not merely locked: stale repeatable-read snapshots
-- fail with a serialization error rather than overspending a prior snapshot.
CREATE FUNCTION paper_ledger.reserve(
    p_environment text,
    p_sleeve_id text,
    p_reservation_id text,
    p_proposal_digest text,
    p_commitment_aud numeric
)
RETURNS boolean
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, paper_ledger
AS $$
DECLARE
    sleeve_row paper_ledger.sleeves%ROWTYPE;
    prior paper_ledger.reservations%ROWTYPE;
BEGIN
    IF p_environment IS DISTINCT FROM 'paper' THEN
        RAISE EXCEPTION 'paper only' USING ERRCODE = '22023';
    END IF;
    IF p_sleeve_id IS NULL OR p_sleeve_id !~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$' THEN
        RAISE EXCEPTION 'invalid paper sleeve' USING ERRCODE = '22023';
    END IF;
    IF p_reservation_id IS NULL OR p_reservation_id !~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$' THEN
        RAISE EXCEPTION 'invalid reservation identity' USING ERRCODE = '22023';
    END IF;
    IF p_proposal_digest IS NULL OR p_proposal_digest !~ '^[a-f0-9]{64}$' THEN
        RAISE EXCEPTION 'invalid proposal digest' USING ERRCODE = '22023';
    END IF;
    IF p_commitment_aud IS NULL OR NOT (p_commitment_aud > 0 AND
            p_commitment_aud <= 1000000000000 AND scale(p_commitment_aud) <= 16) THEN
        RAISE EXCEPTION 'invalid commitment' USING ERRCODE = '22023';
    END IF;

    SELECT * INTO sleeve_row FROM paper_ledger.sleeves
        WHERE environment = p_environment AND sleeve_id = p_sleeve_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'unknown paper sleeve' USING ERRCODE = '22023';
    END IF;
    SELECT * INTO prior FROM paper_ledger.reservations
        WHERE environment = p_environment AND sleeve_id = p_sleeve_id
        AND reservation_id = p_reservation_id;
    IF FOUND THEN
        IF prior.proposal_digest <> p_proposal_digest OR prior.commitment_aud <> p_commitment_aud THEN
            RAISE EXCEPTION 'conflicting reservation' USING ERRCODE = '23505';
        END IF;
        RETURN false;
    END IF;

    IF p_commitment_aud > sleeve_row.opening_cash_aud - sleeve_row.reserved_cash_aud THEN
        RAISE EXCEPTION 'insufficient cash' USING ERRCODE = '23514';
    END IF;
    IF p_commitment_aud > sleeve_row.capital_limit_aud - sleeve_row.reserved_cash_aud THEN
        RAISE EXCEPTION 'insufficient capital' USING ERRCODE = '23514';
    END IF;
    UPDATE paper_ledger.sleeves
        SET reserved_cash_aud = reserved_cash_aud + p_commitment_aud
        WHERE environment = p_environment AND sleeve_id = p_sleeve_id;
    INSERT INTO paper_ledger.reservations
        (environment, sleeve_id, reservation_id, proposal_digest, commitment_aud)
        VALUES (p_environment, p_sleeve_id, p_reservation_id, p_proposal_digest, p_commitment_aud);
    RETURN true;
END;
$$;

-- Independent cash/capital limits and record count for synthetic reservation
-- accounting. reserved_cash is segregated, not money spent or realized P&L.
CREATE VIEW paper_ledger.balances AS
SELECT s.environment, s.sleeve_id,
       s.opening_cash_aud - s.reserved_cash_aud AS available_cash_aud,
       s.reserved_cash_aud,
       s.capital_limit_aud - s.reserved_cash_aud AS remaining_capital_aud,
       (SELECT count(*) FROM paper_ledger.reservations r
        WHERE r.environment = s.environment AND r.sleeve_id = s.sleeve_id) AS reservation_count
FROM paper_ledger.sleeves s;

REVOKE ALL ON ALL TABLES IN SCHEMA paper_ledger FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA paper_ledger FROM PUBLIC;
REVOKE ALL ON DOMAIN paper_ledger.aud_amount FROM PUBLIC;
COMMIT;
