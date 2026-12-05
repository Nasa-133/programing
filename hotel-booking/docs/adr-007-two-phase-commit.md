# ADR-007: a booking and its deposit commit together, with two-phase commit

## Status
Superseded by ADR-008 (P12c). Accepted in P12b.

## Context
From P12b a booking takes a deposit of 120 EUR a night from the guest's account.
The accounts live in a second PostgreSQL, the payments database, which commits
on its own. Committing the two one after the other leaves a moment in which
half the job is done. In Step 2 a crash in that moment left booking R901 with
no payment (Omar still had 500.00), and nothing anywhere recorded that the two
belonged together (docs/two-databases.md).

## Decision
- **The app is the coordinator.** A booking that took a deposit is committed with
  two-phase commit (`hotel_booking/api_commit.py`), in this order:
  1. `PREPARE TRANSACTION 'booking-R<n>'` on the hotel database and
     `'payment-R<n>'` on payments;
  2. the decision, written to the `decisions` table in its own transaction on
     the coordinator's own connection pool;
  3. `COMMIT PREPARED` on both.
- **The deposit is taken before the save**, with a conditional
  `UPDATE accounts ... WHERE balance >= amount` and then the payment row.
- **A no from either side means abort.** That covers a declined deposit, a
  payments database that does not answer within 2 s, or a PREPARE that fails.
  Everything that was asked is rolled back, nothing is booked, and the guest
  gets 402 `DepositDeclined` or 503 `NotBooked`.
- **Once the decision is written, nothing is undone.** A COMMIT PREPARED that
  fails is finished later, never rolled back, and the guest is still told 201.
- **Requests that took no deposit commit on the hotel database alone.** That
  means a cancel, or a retry answered from its Idempotency-Key (ADR-005).
- `max_prepared_transactions` is 10 on the hotel database, its replica and the
  payments database. The replica must allow at least as many as its primary.
- The deposit is not given back when a guest cancels.

## Consequences
- **No booking without its payment, and no payment without its booking, even
  through a crash.** Step 5 killed the app between the phases. Both promises
  survived, and the job was finished from the decisions row.
- **Every booking writes to disk five times instead of two.** On my laptop that
  is 3.4 ms instead of 2.0 ms at the median, 1.4 ms more
  (docs/two-phase-cost.md). Between two cities, each of the five writes would
  also wait for the network.
- **The locks are held for the whole exchange.** While a booking is prepared,
  nobody can book that room for those nights and nobody can spend that guest's
  money.
- **A dead coordinator leaves rows locked with no error and no timeout.** In
  Step 5 Omar's booking waited 15.6 s on a lock held by no process
  (`pg_blocking_pids = {0}`) until the promise was finished by hand.
- **There is no automatic recovery.** Somebody must watch `pg_prepared_xacts`
  on both databases and finish every promise as the decisions table says
  (commit → `COMMIT PREPARED`; no row or abort → `ROLLBACK PREPARED`). A
  production coordinator would do this itself on start-up; this app does not.
- **An aborted booking can still have sent an email.** The confirmation email
  is queued before the commit, so a booking aborted at its last step can have
  sent one. P12c's outbox fixes that.
- **The in-memory payment service has no transactions.** In the tests and the
  demo, a deposit taken for a booking the store then refuses stays taken. In
  PostgreSQL the unit of work rolls the two back together.
- **It works only because both databases are ours.** A card company's system
  does not speak `PREPARE TRANSACTION`. For that the answer is a saga (L06.4, P12c).

## Rejected
- **One after the other.** It gives the half-finished booking of Step 2, and no
  ordering removes the gap between the two COMMITs.
- **One database for both.** The cheapest correct answer, and the right one if
  the hotel could keep the money in its own database. Here the payments
  database stands for a separate system.
- **A saga: commit each step, and undo by compensation when a later one
  fails.** No locks are held across two systems, but the half-finished states
  are visible to others, and an undo can itself fail (L06.4).
