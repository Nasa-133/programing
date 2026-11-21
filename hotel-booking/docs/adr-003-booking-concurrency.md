# ADR-003: Protect the booking rule in the database

- Status: accepted
- Date: 2026-11-21
- Extends ADR-001 (the modular monolith) and ADR-002 (the cache).

## Context
The booking rule is: a room never has two Confirmed reservations covering the
same night. Until now that rule lived only in `BookingService.reserve`, which
checks for an overlap and then saves. With two requests at the same moment both
read "no clash", both insert, both commit, and the room is double-booked.
`tools/race_http.py` reproduces it every run; `docs/interleaving.md` has the trace.
The anomaly is write skew, so Repeatable Read does not stop it, and
`SELECT ... FOR UPDATE` on the reservations does not either: at check time there
is no overlapping row to lock.

## Decision
Enforce the rule in PostgreSQL with an exclusion constraint:

```sql
CREATE EXTENSION IF NOT EXISTS btree_gist;
ALTER TABLE reservations
    ADD CONSTRAINT reservations_no_overlap
    EXCLUDE USING gist (
        room WITH =,
        daterange(check_in, check_out, '[)') WITH &&
    ) WHERE (status = 'Confirmed');
```

Keep the pre-check in `BookingService.reserve`: it answers the ordinary case with
a readable `409 Unavailable`. When the constraint fires (SQLSTATE 23P01 on
`reservations_no_overlap`), the PostgreSQL store raises `OverlapRejected` and
`BookingService` answers the same `Unavailable`. Reservation ids come from the
`reservation_ids` sequence instead of counting rows.

## Alternatives considered
**An in-process lock.** Correct with one instance and worthless with two: we
started a second instance on port 5081 and watched the double booking return.
Rejected: `docs/capacity.md` already assumes we can add instances.

**`SELECT ... FOR UPDATE` on a guard row.** Correct, and the repair to reach for
when a rule does not fit in a constraint. Rejected because it serialises every
booking for a room (the loser waited 0.91 s), holds the lock until commit, and
needs a guard row for every room forever.

**Optimistic version checking.** Correct, and nobody waits; the loser redoes its
work (2 attempts instead of 1). Rejected because every write path needs the
version check and a bounded retry loop, and the rule still holds only in code
that remembers to do it.

**Serializable isolation.** Correct with no schema change, but every transaction
in the app would have to handle serialization failures and retry. Worth
revisiting if a second write-skew rule appears.

## Consequences
- The rule is true no matter which code path writes a reservation, including a
  `psql` session and any future endpoint or background job.
- A booking can fail with a constraint violation that the app must map to `409`;
  two tests cover the promise (`test_api.py`, P09 section).
- The constraint only covers a rule that lives inside the `reservations` table.
- Writing a reservation also maintains a GiST index; at the capacity in
  `docs/capacity.md` this does not matter.
- `db/init.sql` and the running database must both change; `db/p09-upgrade.sql`
  does it for a database created before P09.
- The constraint could not be added while R7 already had two overlapping
  Confirmed reservations: one had to be cancelled before `ALTER TABLE` ran.

## When to revisit
- When a second rule needs protecting that does not fit in one table.
- When bookings become frequent enough for the GiST index writes to show up in a measurement.
- When reservations are written from more than one service.
