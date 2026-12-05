# ADR-005: a booking can be retried safely

## Status
Accepted (P11)

## Context
A client that receives no reply cannot tell whether its booking was made. L06
listed the three cases it cannot tell apart: the request was lost, the server
stopped before COMMIT, or the booking committed and the reply was lost. Only
the third leaves a reservation, and nothing the client can see says which one
happened.

A blind retry is right in two of those cases and wrong in the third. There,
P09's exclusion constraint refuses the retry with 409, because the room is
already booked by the same guest. She is told the room is taken while the
hotel holds it for her. The Step 1 test reproduced this: the retry got
`409 Unavailable` for Maya's own R7.

## Decision
A client may send an `Idempotency-Key` header with `POST /reservations`. The
client generates the key once, when the guest taps Book, and sends it unchanged
on every attempt at that booking. A request without the header behaves exactly
as in P10.

The server claims the key and makes the booking in ONE transaction:
`INSERT idempotency_keys` → book (the P09 pre-check, the id sequence, the INSERT
guarded by the exclusion constraint) → write `reservation_id` next to the key →
COMMIT. The unit of work in `main.py` commits only a 2xx answer. Anything else
is rolled back, so a refused booking leaves no key behind.

The key is the primary key of `idempotency_keys`, so a repeat collides there
with SQLSTATE 23505. The server catches exactly that error, rolls back to the
savepoint and reads the stored row. It then compares the stored hash
(md5 of `guestName|guestEmail|room|checkIn|checkOut`) with the hash of this
request:
  - the hash matches → answer 201 with the reservation it already made, and book nothing
  - the hash differs → answer 422 `IdempotencyKeyReused`

Two requests with the same key at the same moment cannot both book. The second
INSERT of the key waits for the first transaction, then finds the key taken and
answers like any retry.

The repeat answers with the stored reservation id and the status of a
successful booking. It does not replay the first answer from storage. If the
reservation was cancelled in between, the repeat still says Confirmed, and GET
or DELETE is how a client learns the current state.

Clients retry with `hotel_booking/api_retry.py`:
  - exponential backoff from 100 ms, doubling to a 3200 ms cap;
  - full jitter (a random wait between 0 and the current ceiling);
  - a deadline measured on a monotonic clock, which counts the attempts as well as the waits;
  - only errors that might succeed next time are retried (a timeout, a refused connection, a 503), never a 400 or a 422.

## Consequences
A retry after a lost reply gets the booking the first attempt made. The guest
is never told her own room is taken, and the client does not have to work out
what happened.

It costs a table, a row per booking attempt, and a cleanup job. Keys are kept
24 hours, which comfortably exceeds how long any client keeps retrying; the
`DELETE ... WHERE created_at < now() - interval '24 hours'` is in
`db/p11-upgrade.sql`. A key deleted too early turns a late retry back into a
new booking, so the lifetime must not be shortened to save space.

Each request now runs in one explicit transaction. A refused INSERT must not
poison it, so both the key claim and the reservation INSERT run inside a
savepoint. Two overlapping INSERTs inside transactions can deadlock on the
exclusion constraint's index (40P01). The store retries that INSERT once, and
by then the other transaction has finished and the constraint gives its usual
answer.

The guarantee covers only what happens inside this one database. The
confirmation email is handed to the in-memory queue before COMMIT, so it is
unaffected (P10, ADR-004). Once a step calls a payment provider, no transaction
spans both: the attempt must be recorded before the call and marked complete
after it (P12b and P12c).

It does not replace the exclusion constraint from P09. The constraint stops
two bookings of one room for the same nights; the key makes a repeated request
get the answer the first one got. Both are needed, and neither does the
other's job.

## Rejected
- **Checking whether a matching booking already exists.** The check travels over the same
  network that just failed, and "a booking like this one" is not well defined when a guest
  may genuinely want two.
- **Making the client ask before retrying.** It has nobody to ask, which is the situation
  that started this.
- **Writing and committing the key first, then booking.** If the server stops between the
  two, every retry is answered with a reservation that was never made.
- **Retrying at once, or a fixed number of times.** Clients that failed together come back
  together and keep the overload going (a retry storm). Backoff needs jitter, and the loop
  needs a deadline.
