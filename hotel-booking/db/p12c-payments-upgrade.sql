-- P12c: turns a P12b payments database into the card company without losing its balances.
--   docker compose exec -T payments psql -U hotel -d payments < db/p12c-payments-upgrade.sql
-- The P12b payments table is left as it was: its rows are the deposits taken by two-phase commit.
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS closed boolean NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS charges (
    request_id     text          PRIMARY KEY,
    reservation_id text          NOT NULL,
    guest_email    text          NOT NULL,
    kind           text          NOT NULL CHECK (kind IN ('charge', 'declined', 'refund', 'void')),
    amount         numeric(10,2) NOT NULL CHECK (amount >= 0)
);
