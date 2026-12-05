-- P12b upgrade for a hotel database created before P12b, without deleting its bookings:
--   docker compose exec -T db psql -U hotel -d hotel < db/p12b-upgrade.sql
-- The payments database is new, so db/payments.sql runs on its own first start.
CREATE TABLE IF NOT EXISTS decisions (
    reservation_id text        PRIMARY KEY,
    decision       text        NOT NULL CHECK (decision IN ('commit', 'abort')),
    decided_at     timestamptz NOT NULL DEFAULT now()
);
