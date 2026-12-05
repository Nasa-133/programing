# ADR-006: reads that may be a moment old go to a replica

## Status
Accepted (P12)

## Context
The hotel app sends every read and every write to one PostgreSQL. Reads far
outnumber writes: every booking is preceded by searches, and every booking page
is refreshed. A second PostgreSQL that copies the first (a replica) can take the
reads, but it copies them a moment later.

Measured on my laptop (docs/replica-lag.md):
  - a one-row commit reached the replica in about 1–2 ms;
  - a 200 000-row burst took 84–271 ms.

A guest who books and refreshes within that moment is told her booking does not
exist. With the replica's replay paused, `GET /reservations/R101` answered 404
right after the 201.

## Decision
Writes go to the primary, and so does every read inside a write: the pre-check,
the idempotency key (ADR-005) and the INSERT all run in the booking's
transaction there.

Reads that may be a moment old go to the replica:
  - `GET /rooms/availability`, on a cache miss
  - `GET /reservations/{id}`, the guest's booking page (new in P12)

There is one exception: a guest who has just written. A booking (201) or a
cancel (204) sets the cookie `hotel-wrote-at`, and for 5 seconds after it
(`HOTEL_READ_YOUR_WRITES_SECONDS`) that client's reads go to the primary. Five
seconds is about twenty times the worst lag measured.

If the replica is stopped, restarting or refusing connections, the read is
asked again on the primary (a 2 s connect timeout, then `OperationalError`).
Every database read answers with `Hotel-Read-From: primary` or `replica`.

The primary does not wait for the replica before it confirms a booking
(asynchronous replication).

## Consequences
The replica takes every read except those of guests who wrote in the last five
seconds. A guest always sees her own booking and her own cancel on the device
she made them from.

Someone else may see the hotel up to the replica's lag behind. A search that
misses the cache straight after a booking can read the replica before it has
the booking. That answer then goes into Redis and stays for the cache's 30
seconds. The guest who acts on it is refused with 409 by the primary's
exclusion constraint, so the room is never sold twice; she is just told late.
The stale cached answer reaches the guest who booked too, because her search
with the cookie still asks Redis first. Her booking page is never cached, so it
is always right.

The promise belongs to the device. Maya on her laptop has no cookie and reads
the replica like anybody else.

Five seconds is a guess about the future. A replica that falls further behind
than that (a long burst, a replica catching up after a restart) breaks the
promise again.

A replica that accepts the connection and then never answers (frozen, or
behind a network that silently drops packets) is not detected. Reads sent to it
wait, and in this Python app a waiting read holds a worker thread the bookings
also need. Limiting that wait is a read timeout (L06.1), which P12 does not add.

If the primary is lost, bookings the replica had not received yet are lost with
it, although the guests were told they were made. A replica for reads does not
protect bookings.

The replica costs a second server, a replication slot that holds up to 1 GB of
WAL while the replica is down (`max_slot_wal_keep_size`), and a `pg_hba.conf`
line for the replication user.

## Rejected
- **Every read on the primary.** Correct, but the replica does nothing.
- **Waiting for the replica before confirming (`synchronous_commit = remote_apply`).**
  No read is ever stale, but every booking waits for a second machine, and while the
  replica is down no booking is confirmed at all. Step 5 showed a COMMIT waiting in
  `SyncRep` for 10 s with no answer. The booking was then saved after the guest had given up.
- **Remembering the guest's last write position (the LSN).** The replica would be used only
  once it has replayed that far: precise, with no window to guess. It needs a query to the
  replica on every read and the position carried in the cookie. Worth it when five seconds
  is too long or too short to be safe.
- **Keeping the "she wrote recently" note in the app's memory.** With two app instances
  (P09), instance 2 cannot see instance 1's memory. A cookie arrives at whichever instance
  answers.
