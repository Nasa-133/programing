-- P12 upgrade for a database created before P12, without deleting its bookings:
--   docker compose exec -T db psql -U hotel -d hotel < db/p12-upgrade.sql
-- Run it BEFORE the replica's first start. A new database gets the slot from db/init.sql.
-- The replica's place in the primary's memory: the primary keeps every change the replica has not
-- received yet (at most max_slot_wal_keep_size, 1 GB, set in docker-compose.yml).
SELECT pg_create_physical_replication_slot('replica')
WHERE NOT EXISTS (SELECT 1 FROM pg_replication_slots WHERE slot_name = 'replica');
