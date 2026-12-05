-- The card company's database (P12c) - a second PostgreSQL, standing in for another company's system
-- that holds the guests' money. PostgreSQL runs this file once, when the payments database is first created.
-- (P12b used it as the hotel's own payments database; P12c turns it into the card company.)

-- What each guest has on their card. Nobody may spend money they do not have, and a closed card can
-- neither be charged nor refunded.
CREATE TABLE accounts (
    guest_email text          PRIMARY KEY,
    balance     numeric(10,2) NOT NULL CHECK (balance >= 0),
    closed      boolean       NOT NULL DEFAULT false
);

-- Every decision the card company made, under the request id the hotel sent: a charge, a declined charge,
-- a refund, or a void (a refund of a charge that never arrived). Asked again, it answers from here.
CREATE TABLE charges (
    request_id     text          PRIMARY KEY,
    reservation_id text          NOT NULL,
    guest_email    text          NOT NULL,
    kind           text          NOT NULL CHECK (kind IN ('charge', 'declined', 'refund', 'void')),
    amount         numeric(10,2) NOT NULL CHECK (amount >= 0)
);
INSERT INTO accounts (guest_email, balance) VALUES
    ('maya@example.com', 500),
    ('omar@example.com', 500),
    ('nora@example.com', 500),
    ('ali@example.com', 100);

-- P10's tools/burst.py books as guest1R7@example.com ... guest15R8@example.com. They get accounts too,
-- so it still books.
INSERT INTO accounts (guest_email, balance)
SELECT format('guest%s%s@example.com', night, room), 500
FROM generate_series(1, 15) AS night, unnest(ARRAY['R7', 'R8']) AS room;
