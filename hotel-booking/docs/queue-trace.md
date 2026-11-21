# The confirmation email, taken out of the request

Measured on 2026-11-21 against the real app (PostgreSQL 18, Redis 8 in Docker) with
`HOTEL_EMAIL_SECONDS=1`, so the simulated sender is as slow as a real mail server.

## What the email was costing the guest

The email sent inside the request (before P10):

```
one booking: 201 in 1.016s

Sending 30 bookings, one after another...
Accepted: 30
Rejected: 0
Slowest booking: 1.04 s
Total: 30.5 s
```

Thirty seconds to do about thirty milliseconds of booking work. Every guest waited
a full second for a room that was already theirs the moment the reservation committed.

## With a queue in front of the sender

The same one-second sender behind `QueuedNotificationSender`:

```
one booking: 201 in 0.011s
GET /stats: "notificationsAccepted":1, "notificationsCompleted":0, "notificationsQueued":0
```

The email has not been sent yet (the worker has it in flight); the guest has their answer.

## Why an unbounded queue is not the answer

`HOTEL_QUEUE_CAPACITY=10000`:

```
Accepted: 30
Rejected: 0
Slowest booking: 29 ms
Total: 0.1 s
{"notificationsAccepted":30,"notificationsRejected":0,"notificationsCompleted":0,"notificationsQueued":29}
```

Every guest was answered at once, and 29 emails sat in memory waiting for a worker
that sends one a second. A burst of thirty thousand would have left thirty thousand,
until the process ran out of memory and took the bookings down with the emails.

## With a bound, and counted rejections

Default capacity 10, one worker:

```
Accepted: 30
Rejected: 0
Slowest booking: 20 ms
Total: 0.1 s
{"notificationsAccepted":11,"notificationsRejected":19,"notificationsCompleted":0,"notificationsQueued":10}
```

Eleven seconds later:

```
{"notificationsAccepted":11,"notificationsRejected":19,"notificationsCompleted":11,"notificationsQueued":0}
```

- All 30 bookings succeeded; 19 confirmations were refused by the queue, on purpose, and counted.
- `accepted + rejected = 30`, `queued` never went above 10, and once the worker caught up
  `accepted 11 = completed 11 + queued 0`.
- `notificationsRejected` above zero in normal running means the bound, the worker count or
  the sender is wrong; `notificationsQueued` says which.

## What stopping the app does

Ctrl+C (SIGINT) three seconds after the burst, with the drain:

```
GET /stats before stopping: accepted 11, completed 3, queued 7
Draining the notification queue: 7 to go
Notification worker stopped. NotificationCounts(accepted=11, rejected=19, completed=11, queued=0)
```

The shutdown took about 9 seconds, because the drain sent the 7 waiting emails first.
Nobody was owed an email.

The same stop without the drain:

```
(no drain) accepted=11 completed=4 queued=7 accepted == completed + queued: True
```

The invariant still holds at that moment: the seven confirmations are still counted as
queued. They are lost a moment later, when the process exits and the queue goes with
it, and no counter, log line or row records that seven guests were owed an email.

## What this design still loses

`kill -9` two seconds after a burst: GET /stats had said `completed 2, queued 8`. After the
kill, PostgreSQL still held all 30 reservations, and the 8 queued confirmations (plus the one
in flight) were gone with nothing recording them. The reservation is durable and the job is
not. A drain only helps a polite shutdown. The honest fix is a **transactional outbox**:
write the job into the database in the same transaction as the booking, so the two are
saved or lost together (P17).
