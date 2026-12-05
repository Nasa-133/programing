# ADR-008: which of the hotel's jobs are sagas, and which stay inside one database

## Status
Accepted (P12c). Supersedes ADR-007.

## Context
From P12c the guests' money is with a card company: another company's system. It commits every charge
and refund at once and offers exactly two calls, each carrying a request id the hotel makes. It will never
hold a transaction open for the hotel, so ADR-007's two-phase commit cannot include it.

Step 1 also showed a confirmation email lost for good. P12b's app was killed after R101 committed, and the
queue that owed the email lived only in the app's memory: after the restart /stats said 0 everywhere and
nothing knew an email was owed (docs/outbox-trace.md).

The front desk's tablet keeps its own copy of a booking while the Wi-Fi is down, so two edits of one
special request can be made without seeing each other.

## Decision
| Job | Decided | How |
|---|---|---|
| A room is never sold twice | Inside one database | The exclusion constraint. A Pending reservation holds the room too. |
| A booking and its deposit | A saga | Hold (Pending), charge `c-R<n>`, confirm; progress in `saga_runs`. |
| The confirmation email | The outbox | A row in the confirm step's own transaction; relay, broker, email service. |
| A cancel | Inside one database | The status changes; the deposit is not given back (ADR-007's rule, kept). |
| The guest's special request | Version vectors | One counter per machine; a clash is kept, never decided by a clock. |

- **The app orchestrates the saga** (`hotel_booking/api_saga.py`). Each step commits on its own system at
  once. Its state is written in the same hotel transaction as the step's own change, with the
  compare-and-set on `saga_runs` as the first write. A request id is made once per step and sent
  unchanged on every retry; the card company answers a request id it has seen from its own record.
- **When a later step is refused**, the transaction that decides "not booked" also lets the room go
  (Cancelled) and frees the Idempotency-Key. Only the money waits. The refund `r-R<n>` follows, and the
  run ends `compensated`, or `stuck` when the card company refuses it. When the card company did not
  answer the charge, the amends assume it may have gone through: the refund voids a charge it never got.
- **The in-tray.** A run nobody is driving - `stuck`, or left halfway - is listed by one query, which
  somebody reads every day: `SELECT * FROM saga_runs WHERE state NOT IN ('done', 'compensated')`.
- **When the app starts**, before it takes a request, it drives every unfinished run on from its state.
- **The relay publishes a note before it marks it sent**, and the email service skips a note id it has
  recorded. A note can be delivered twice, but it is recorded once, by its id. The email itself goes out
  twice only if its record fails to commit after it was sent (the service stops, or the database fails,
  in between).
- **The special request carries a version.** An edit based on an older version is refused (409
  VersionStale), and an edit that clashes is kept in `clashes` (409 EditClash). An edit's transaction
  commits whatever the answer, so the clash row survives its 409.

## Consequences
- A booking is visibly half-made while its saga runs: Pending in the database, and held. Every query
  that asks "is this room free?" has to count Pending, because the database does not know what it means.
  Step 4 showed that a Pending reservation still holds R8 with the app stopped.
- A guest's statement can show a charge and a refund for a booking that was never confirmed (R104).
- A stuck run needs a person. In Step 4 Nora is owed 240, and nothing automatic will pay it.
- Recovery happens only when the app starts, however long it was down. A refund the card company could
  not be reached for waits until then (R105). A real orchestrator would also retry on a timer.
- The outbox and emails tables grow with every booking, and nothing here deletes from them. An emails row
  must outlive every repeat of its note: delete it too early and the duplicate emails come back.
- The broker is a second Redis written to disk on every note. A booking's email can wait for it; the
  booking itself does not.
- `HOTEL_QUEUE_CAPACITY` and `HOTEL_WORKERS` are no longer read: the queue in memory is gone. The four
  notification counters on GET /stats stay 0.
- Contract 1.6.0 changes what clients see:
  - a repeat sent while its booking is still being made answers 409 BookingInProgress, where P11 waited
    and answered 201;
  - 402, 409 RoomWithdrawn and 503 leave a Cancelled reservation, and Cancelled also means "never
    confirmed";
  - RoomWithdrawn and DepositUnconfirmed can leave a charge and its refund;
  - NotBooked is no longer sent, and notificationFailed is always false. A confirmation that cannot be
    written fails the confirm step instead.

## Rejected
- **Two-phase commit with the card company.** It was not rejected for being worse: P12b showed it works.
  The card company does not speak `PREPARE TRANSACTION`, and would not let the hotel hold its locks if it
  did.
- **A choreographed saga**, each module reacting to the last one's event. Nobody would own the question
  "is this booking finished?", and the hotel's booking is a process with a name and an in-tray.
- **Keeping the confirmation in a queue in memory.** An email is owed only as long as the process lives.
- **Marking a note sent before publishing it.** A crash in between loses the email for ever; publishing
  first only repeats it, and a repeat can be made harmless.
- **Last-write-wins on the special request.** A clock would keep one edit and drop the other without a
  word (docs/clash-report.md).
- **An If-Match header for the version.** It can only say "matches" (412 otherwise) and must not act when
  it fails. This edit has four answers, and one of them records the edit.
