-- P11 upgrade for a database created before P11, without deleting its bookings:
--   docker compose exec -T db psql -U hotel -d hotel < db/p11-upgrade.sql
-- A new database gets the same table from db/init.sql.
CREATE TABLE IF NOT EXISTS idempotency_keys (
    key            text PRIMARY KEY,
    request_hash   text NOT NULL,
    reservation_id text,
    created_at     timestamptz NOT NULL DEFAULT now()
);

-- The cleanup job ADR-005 promises: run it daily (cron, or by hand).
-- DELETE FROM idempotency_keys WHERE created_at < now() - interval '24 hours';
