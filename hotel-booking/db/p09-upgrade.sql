-- P09: bring a database created before P09 up to db/init.sql.
-- init.sql runs only when the database is first created, so an existing database needs these
-- statements once:   docker compose exec -T db psql -U hotel -d hotel < db/p09-upgrade.sql
--
-- If the ALTER TABLE fails with "could not create exclusion constraint", the table already holds
-- overlapping Confirmed reservations. Find them, decide which guest keeps the room, and cancel the
-- other one (UPDATE reservations SET status = 'Cancelled' WHERE id = '...') before running it again.

CREATE SEQUENCE IF NOT EXISTS reservation_ids START 101;
-- Start above the ids that already exist, so the sequence never collides with them.
SELECT setval('reservation_ids',
              GREATEST(101, (SELECT coalesce(max(substring(id FROM 2)::int), 100) + 1 FROM reservations)),
              false);

CREATE EXTENSION IF NOT EXISTS btree_gist;
ALTER TABLE reservations
    ADD CONSTRAINT reservations_no_overlap
    EXCLUDE USING gist (
        room WITH =,
        daterange(check_in, check_out, '[)') WITH &&
    ) WHERE (status = 'Confirmed');
