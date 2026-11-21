# ADR-004: Send confirmation emails from a bounded queue

- Status: accepted
- Date: 2026-11-21
- Extends ADR-003 (the booking rule in the database).

## Context
Sending the confirmation email inside the booking request made a booking of a few
milliseconds take a full second (1.02 s; 30 bookings took 30.5 s, `docs/queue-trace.md`).
The guest waits for a mail server for no reason: the room is theirs the moment the
reservation commits, and a mail server that is down makes a successful booking look failed.
The obvious first fix, an unbounded queue, trades a slow request for an unbounded memory
leak: a burst of 30 left 29 jobs in memory, and nothing would refuse 30,000.

## Decision
Send confirmations from a **bounded in-memory queue** drained by a background worker
(`QueuedNotificationSender` in the Notifications module).
- The queue holds 10 jobs (`HOTEL_QUEUE_CAPACITY`) and there is 1 worker (`HOTEL_WORKERS`).
- When the queue is full a job is **refused and counted**, never waited for. The booking
  still succeeds: a confirmation is not a booking (R6).
- `GET /stats` publishes four counters: accepted, rejected, completed and queued, with the
  invariant `accepted = completed + queued` once nothing is in flight.
- Stopping the app drains the queue before the worker stops.

## Alternatives considered
**No queue: keep sending inside the request.** Rejected by the measurement: every guest
waits a second, and a mail server outage becomes a booking outage.

**An unbounded queue.** It has no answer to a consumer slower than the producer: memory
grows until the process dies. The limit becomes the machine, chosen by accident.

**An actor per room.** It would serialise a room's bookings, which moves the booking rule
out of the database that ADR-003 just chose, and it is far more than one email needs.

**A reactive pipeline.** Backpressure is built into the protocol, which pays off with many
stages. This work has exactly one stage.

**Fork-join.** It splits one piece of work and waits for all the parts. The email is not
part of the booking, and nobody waits for it.

**Structured concurrency.** The right default for work a request owns, because a task cannot
outlive its scope. That is exactly why it does not fit: the email must outlive the request.

**Software transactional memory.** It composes shared in-memory state. There is no shared
state to compose; the queue is the only shared thing and it is already thread-safe.

## Consequences
- A booking answers in about 10 ms and no longer depends on the mail server being up.
- Under a burst, some guests get a room and **no email** (19 of 30 in the measured burst).
  That is now a counted, visible number (`notificationsRejected`) rather than a silent delay.
- The counters are the monitoring: rejected above zero in normal running means the bound,
  the worker count or the sender is wrong.
- The queue is in memory. A clean shutdown drains it; **`kill -9` loses it**, and nothing
  records what was lost.
- A drained shutdown takes as long as the queued emails take to send (about 9 s measured).
- Each instance has its own queue and counters.

## When to revisit
- When a lost confirmation stops being acceptable: the transactional outbox (P17).
- When `notificationsRejected` is regularly above zero.
- When a second kind of background job appears: then a real job runner becomes cheaper
  than hand-rolled workers.
