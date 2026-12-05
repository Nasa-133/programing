-- P12c: brings a hotel database created before P12c up to date without losing its bookings.
--   docker compose exec -T db psql -U hotel -d hotel < db/p12c-upgrade.sql
-- (A fresh database gets all of this from db/init.sql.)
ALTER TABLE rooms ADD COLUMN IF NOT EXISTS in_service boolean NOT NULL DEFAULT true;

ALTER TABLE reservations DROP CONSTRAINT IF EXISTS reservations_status_check;
ALTER TABLE reservations ADD CONSTRAINT reservations_status_check
    CHECK (status IN ('Pending', 'Confirmed', 'Cancelled'));
ALTER TABLE reservations ADD COLUMN IF NOT EXISTS special_request text
    CHECK (char_length(special_request) BETWEEN 1 AND 200);
ALTER TABLE reservations ADD COLUMN IF NOT EXISTS version jsonb NOT NULL DEFAULT '{}';
ALTER TABLE reservations DROP CONSTRAINT IF EXISTS reservations_no_overlap;
ALTER TABLE reservations ADD CONSTRAINT reservations_no_overlap EXCLUDE USING gist (
    room WITH =,
    daterange(check_in, check_out, '[)') WITH &&
) WHERE (status IN ('Pending', 'Confirmed'));

CREATE TABLE IF NOT EXISTS outbox (
    id             bigint      GENERATED ALWAYS AS IDENTITY (START WITH 9001) PRIMARY KEY,
    event          text        NOT NULL,
    reservation_id text        NOT NULL,
    payload        jsonb       NOT NULL,
    sent           boolean     NOT NULL DEFAULT false,
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (reservation_id, event)
);
CREATE TABLE IF NOT EXISTS emails (
    note_id        bigint      PRIMARY KEY,
    reservation_id text        NOT NULL,
    sent_at        timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS saga_runs (
    reservation_id text          PRIMARY KEY,
    state          text          NOT NULL CHECK (state IN ('room_reserved', 'charged', 'done',
                                                           'compensating', 'compensated', 'stuck')),
    guest_email    text          NOT NULL,
    amount         numeric(10,2) NOT NULL,
    charge_request text          NOT NULL,
    refund_request text,
    outcome        text          CHECK (outcome IN ('Booked', 'DepositDeclined', 'RoomWithdrawn', 'DepositUnconfirmed')),
    note           text,
    updated_at     timestamptz   NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS clashes (
    id             bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    reservation_id text        NOT NULL,
    kept_request   text,
    kept_version   jsonb       NOT NULL,
    other_request  text,
    other_version  jsonb       NOT NULL,
    noticed_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE NULLS NOT DISTINCT (reservation_id, other_version, other_request)
);
