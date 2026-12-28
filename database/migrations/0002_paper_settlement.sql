-- Confirmed terminal synthetic PAPER spot acquisition settlement.
-- This is not an order gateway, independent authorization, P&L, position
-- accounting, venue reconciliation, signed evidence validation, or full ledger.
-- A trusted fixture caller must supply terminal simulated evidence. Unknown
-- outcomes cannot release reserves. Consumed cash remains committed indefinitely
-- until a future qualified position and disposal/accounting lifecycle exists.
BEGIN;
ALTER TABLE paper_ledger.sleeves
    ADD COLUMN consumed_cash_aud paper_ledger.aud_amount NOT NULL DEFAULT 0,
    ADD CONSTRAINT paper_total_cash_limit
        CHECK (reserved_cash_aud + consumed_cash_aud <= opening_cash_aud),
    ADD CONSTRAINT paper_total_capital_limit
        CHECK (reserved_cash_aud + consumed_cash_aud <= capital_limit_aud);

-- Keep the historical reservation immutable and bind the audit record to its
-- exact original amount, not merely its ID.
ALTER TABLE paper_ledger.reservations
    ADD UNIQUE (environment, sleeve_id, reservation_id, commitment_aud);

CREATE TABLE paper_ledger.settlements (
    environment text NOT NULL CHECK (environment = 'paper'),
    sleeve_id text NOT NULL,
    reservation_id text NOT NULL,
    settlement_id text NOT NULL
        CHECK (settlement_id ~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$'),
    evidence_digest text NOT NULL CHECK (evidence_digest ~ '^[a-f0-9]{64}$'),
    terminal_status text NOT NULL CHECK (terminal_status IN ('filled', 'cancelled', 'rejected')),
    commitment_aud paper_ledger.aud_amount NOT NULL,
    spend_aud paper_ledger.aud_amount NOT NULL,
    fee_aud paper_ledger.aud_amount NOT NULL,
    released_cash_aud numeric GENERATED ALWAYS AS (commitment_aud - spend_aud - fee_aud) STORED,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (environment, sleeve_id, settlement_id),
    UNIQUE (environment, sleeve_id, reservation_id),
    UNIQUE (environment, sleeve_id, evidence_digest),
    FOREIGN KEY (environment, sleeve_id, reservation_id, commitment_aud)
        REFERENCES paper_ledger.reservations (environment, sleeve_id, reservation_id, commitment_aud),
    CHECK (spend_aud + fee_aud <= commitment_aud),
    CHECK (terminal_status <> 'filled' OR spend_aud > 0),
    CHECK (terminal_status <> 'rejected' OR (spend_aud = 0 AND fee_aud = 0))
);

CREATE FUNCTION paper_ledger.reject_settlement_rewrite()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, paper_ledger
AS $$
BEGIN
    RAISE EXCEPTION 'immutable settlement audit' USING ERRCODE = '55000';
END;
$$;
CREATE TRIGGER settlement_audit_immutable
BEFORE UPDATE OR DELETE OR TRUNCATE ON paper_ledger.settlements
FOR EACH STATEMENT EXECUTE FUNCTION paper_ledger.reject_settlement_rewrite();

-- The existing admission function is extended below to deduct consumed capital.
CREATE OR REPLACE FUNCTION paper_ledger.reserve(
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

    IF p_commitment_aud > sleeve_row.opening_cash_aud - sleeve_row.reserved_cash_aud - sleeve_row.consumed_cash_aud THEN
        RAISE EXCEPTION 'insufficient cash' USING ERRCODE = '23514';
    END IF;
    IF p_commitment_aud > sleeve_row.capital_limit_aud - sleeve_row.reserved_cash_aud - sleeve_row.consumed_cash_aud THEN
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

CREATE FUNCTION paper_ledger.settle(
    p_environment text,
    p_sleeve_id text,
    p_reservation_id text,
    p_settlement_id text,
    p_evidence_digest text,
    p_terminal_status text,
    p_spend_aud numeric,
    p_fee_aud numeric
)
RETURNS boolean
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, paper_ledger
AS $$
DECLARE
    sleeve_row paper_ledger.sleeves%ROWTYPE;
    reservation_row paper_ledger.reservations%ROWTYPE;
    prior paper_ledger.settlements%ROWTYPE;
BEGIN
    IF p_environment IS DISTINCT FROM 'paper' THEN
        RAISE EXCEPTION 'paper only' USING ERRCODE = '22023';
    END IF;
    IF p_sleeve_id IS NULL OR p_sleeve_id !~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$' THEN
        RAISE EXCEPTION 'invalid paper sleeve' USING ERRCODE = '22023';
    END IF;
    IF p_reservation_id IS NULL OR p_reservation_id !~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$'
            OR p_settlement_id IS NULL OR p_settlement_id !~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$' THEN
        RAISE EXCEPTION 'invalid settlement identity' USING ERRCODE = '22023';
    END IF;
    IF p_evidence_digest IS NULL OR p_evidence_digest !~ '^[a-f0-9]{64}$' THEN
        RAISE EXCEPTION 'invalid terminal evidence digest' USING ERRCODE = '22023';
    END IF;
    IF p_terminal_status IS NULL OR p_terminal_status NOT IN ('filled', 'cancelled', 'rejected') THEN
        RAISE EXCEPTION 'invalid terminal status' USING ERRCODE = '22023';
    END IF;
    IF p_spend_aud IS NULL OR p_fee_aud IS NULL
            OR NOT (p_spend_aud BETWEEN 0 AND 1000000000000 AND scale(p_spend_aud) <= 16
                AND p_fee_aud BETWEEN 0 AND 1000000000000 AND scale(p_fee_aud) <= 16) THEN
        RAISE EXCEPTION 'invalid settlement amount' USING ERRCODE = '22023';
    END IF;
    IF (p_terminal_status = 'filled' AND p_spend_aud = 0) OR
            (p_terminal_status = 'rejected' AND (p_spend_aud <> 0 OR p_fee_aud <> 0)) THEN
        RAISE EXCEPTION 'invalid terminal amounts' USING ERRCODE = '22023';
    END IF;

    -- Same row lock as reserve(). All financial writes are serialized in scope.
    SELECT * INTO sleeve_row FROM paper_ledger.sleeves
        WHERE environment = p_environment AND sleeve_id = p_sleeve_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'unknown paper sleeve' USING ERRCODE = '22023';
    END IF;
    SELECT * INTO prior FROM paper_ledger.settlements
        WHERE environment = p_environment AND sleeve_id = p_sleeve_id
        AND settlement_id = p_settlement_id;
    IF FOUND THEN
        IF prior.reservation_id <> p_reservation_id OR prior.evidence_digest <> p_evidence_digest
                OR prior.terminal_status <> p_terminal_status OR prior.spend_aud <> p_spend_aud
                OR prior.fee_aud <> p_fee_aud THEN
            RAISE EXCEPTION 'conflicting settlement identity' USING ERRCODE = '23505';
        END IF;
        RETURN false;
    END IF;
    IF EXISTS (SELECT 1 FROM paper_ledger.settlements
             WHERE environment = p_environment AND sleeve_id = p_sleeve_id
             AND reservation_id = p_reservation_id) THEN
        RAISE EXCEPTION 'conflicting settlement for reservation' USING ERRCODE = '23505';
    END IF;
    IF EXISTS (SELECT 1 FROM paper_ledger.settlements
             WHERE environment = p_environment AND sleeve_id = p_sleeve_id
             AND evidence_digest = p_evidence_digest) THEN
        RAISE EXCEPTION 'conflicting settlement evidence' USING ERRCODE = '23505';
    END IF;

    SELECT * INTO reservation_row FROM paper_ledger.reservations
        WHERE environment = p_environment AND sleeve_id = p_sleeve_id
        AND reservation_id = p_reservation_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'unknown paper reservation' USING ERRCODE = '22023';
    END IF;
    IF p_spend_aud + p_fee_aud > reservation_row.commitment_aud THEN
        RAISE EXCEPTION 'settlement exceeds reservation' USING ERRCODE = '23514';
    END IF;
    IF reservation_row.commitment_aud > sleeve_row.reserved_cash_aud THEN
        RAISE EXCEPTION 'inconsistent reserved cash' USING ERRCODE = '23514';
    END IF;

    -- Move actual spend+fee into consumed capital. The only difference in
    -- available cash is the confirmed unused original commitment.
    UPDATE paper_ledger.sleeves SET
        reserved_cash_aud = reserved_cash_aud - reservation_row.commitment_aud,
        consumed_cash_aud = consumed_cash_aud + p_spend_aud + p_fee_aud
        WHERE environment = p_environment AND sleeve_id = p_sleeve_id;
    INSERT INTO paper_ledger.settlements
        (environment, sleeve_id, reservation_id, settlement_id, evidence_digest,
         terminal_status, commitment_aud, spend_aud, fee_aud)
        VALUES (p_environment, p_sleeve_id, p_reservation_id, p_settlement_id,
                p_evidence_digest, p_terminal_status, reservation_row.commitment_aud,
                p_spend_aud, p_fee_aud);
    RETURN true;
END;
$$;

-- An append-only settlement row deterministically projects its balanced AUD
-- acquisition and fee journal. No separate mutable lines can become unbalanced.
-- Reservations are encumbrances, not cash expenditure, and zero-spend releases
-- have no actual cash journal. Full ledger and valuation remain future work.
CREATE VIEW paper_ledger.settlement_journal AS
SELECT s.environment, s.sleeve_id, s.reservation_id, s.settlement_id, s.evidence_digest,
       s.created_at, 'AUD'::text AS currency, line.account_code, line.debit_aud, line.credit_aud
FROM paper_ledger.settlements s
CROSS JOIN LATERAL (
    VALUES ('acquired_cost'::text, s.spend_aud::numeric, 0::numeric),
           ('fee_expense'::text, s.fee_aud::numeric, 0::numeric),
           ('cash'::text, 0::numeric, s.spend_aud + s.fee_aud)
) AS line(account_code, debit_aud, credit_aud)
WHERE line.debit_aud <> 0 OR line.credit_aud <> 0;

CREATE OR REPLACE VIEW paper_ledger.balances AS
SELECT s.environment, s.sleeve_id,
       s.opening_cash_aud - s.reserved_cash_aud - s.consumed_cash_aud AS available_cash_aud,
       s.reserved_cash_aud,
       s.capital_limit_aud - s.reserved_cash_aud - s.consumed_cash_aud AS remaining_capital_aud,
       (SELECT count(*) FROM paper_ledger.reservations r
        WHERE r.environment = s.environment AND r.sleeve_id = s.sleeve_id) AS reservation_count,
       s.consumed_cash_aud,
       (SELECT count(*) FROM paper_ledger.reservations r
        WHERE r.environment = s.environment AND r.sleeve_id = s.sleeve_id
        AND NOT EXISTS (SELECT 1 FROM paper_ledger.settlements t
            WHERE t.environment = r.environment AND t.sleeve_id = r.sleeve_id
            AND t.reservation_id = r.reservation_id)) AS open_reservation_count,
       (SELECT count(*) FROM paper_ledger.settlements t
        WHERE t.environment = s.environment AND t.sleeve_id = s.sleeve_id) AS settlement_count,
       s.reserved_cash_aud + s.consumed_cash_aud AS total_committed_capital_aud
FROM paper_ledger.sleeves s;

REVOKE ALL ON ALL TABLES IN SCHEMA paper_ledger FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA paper_ledger FROM PUBLIC;
COMMIT;
