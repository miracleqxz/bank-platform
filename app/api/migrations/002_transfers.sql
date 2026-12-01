-- 002_transfers.sql: integrity rules for accounts + asynchronous transfers

-- One account per username (also lets INSERT ... ON CONFLICT and foreign keys work)
CREATE UNIQUE INDEX IF NOT EXISTS users_username_key ON users (username);

-- Balances and debts can never go negative, whatever the code does
ALTER TABLE users ADD CONSTRAINT users_own_non_negative  CHECK (own  >= 0);
ALTER TABLE users ADD CONSTRAINT users_debt_non_negative CHECK (debt >= 0);

CREATE TABLE transfers (
    id              UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    idempotency_key TEXT        NOT NULL,
    from_user       TEXT        NOT NULL REFERENCES users (username),
    to_user         TEXT        NOT NULL REFERENCES users (username),
    amount          BIGINT      NOT NULL,
    fee             BIGINT      NOT NULL,
    status          TEXT        NOT NULL DEFAULT 'pending',
    failure_reason  TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT transfers_amount_gt_fee   CHECK (fee >= 0 AND amount > fee),
    CONSTRAINT transfers_not_to_self     CHECK (from_user <> to_user),
    CONSTRAINT transfers_status_valid    CHECK (status IN ('pending', 'completed', 'failed'))
);

-- A retried request with the same Idempotency-Key maps to the same transfer
CREATE UNIQUE INDEX transfers_idempotency ON transfers (from_user, idempotency_key);

-- Monitoring / reconciliation: find transfers stuck in pending
CREATE INDEX transfers_pending_created ON transfers (created_at) WHERE status = 'pending';

-- transfer_status lookups by the receiving side
CREATE INDEX transfers_to_user ON transfers (to_user);
