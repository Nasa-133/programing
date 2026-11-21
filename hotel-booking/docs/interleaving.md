# The interleaving that double-books R7

## What I ran

`tools/race_http.py` sends two `POST /reservations` for room R7, 2026-11-12 to
2026-11-14, at the same moment: one for Maya, one for Omar. The app was started
with `HOTEL_SLOW_STEP=1`, PostgreSQL had the id sequence but no constraint yet.
Run on 2026-11-21.

```
Two bookings for R7, 2026-11-12 to 2026-11-14, sent at the same moment.

Maya -> 201 Created   {"id":"R101","status":"Confirmed","notificationFailed":false}
Omar -> 201 Created   {"id":"R102","status":"Confirmed","notificationFailed":false}

Confirmed reservations for R7 on 12-14 Nov: 2
DOUBLE BOOKED: the room has two confirmed reservations for the same nights.
```

```
  id  | room |  check_in  | check_out  |  status
------+------+------------+------------+-----------
 R101 | R7   | 2026-11-12 | 2026-11-14 | Confirmed
 R102 | R7   | 2026-11-12 | 2026-11-14 | Confirmed
(2 rows)
```

## The interleaving, statement by statement

| # | Maya's request | Omar's request | What the database holds |
|---|---|---|---|
| 1 | `BEGIN` | | no confirmed reservation for R7 |
| 2 | `SELECT count(*)` -> 0 | | unchanged |
| 3 | | `BEGIN` | unchanged |
| 4 | | `SELECT count(*)` -> 0 | unchanged: Maya has inserted nothing yet |
| 5 | `nextval` -> 101, `INSERT R101` | | R101 exists, uncommitted and invisible to Omar |
| 6 | | `nextval` -> 102, `INSERT R102` | both rows exist, each invisible to the other |
| 7 | `COMMIT` | | R101 is now visible to everyone |
| 8 | | `COMMIT` | R101 and R102 are both Confirmed for the same nights |

Both requests read "no clash", and both were telling the truth when they read
it. The gap between step 2 and step 5 is the whole bug: the check and the save
are two separate statements, and another transaction fits between them.

## Which anomaly this is

Write skew: each transaction reads the same set (confirmed reservations that
overlap the stay), finds it empty, and then inserts a **different** row. No row
is overwritten, so it is not a lost update, and Repeatable Read does not stop it:
no row either transaction read ever changed. Serializable would stop it by
aborting one transaction.

## The invariant this breaks

> A room never has two Confirmed reservations covering the same night.

## Why locking the reservation rows cannot fix it

`SELECT ... FOR UPDATE` locks the rows a query returns, and at step 2 the overlap
query returns none. You cannot lock a row that does not exist yet, so Step 5
locks a guard row that always exists instead.

## The four repairs, and what each one cost

| Repair | Did it stop the double booking? | What it cost, measured |
|---|---|---|
| In-process lock | With one instance, yes (`python main.py --race`: "Only one guest has R7."). With two, no: Maya on 5080 and Omar on 5081 both got 201 (R103, R104). | Nothing, and it is worth nothing once there are two processes. |
| `SELECT ... FOR UPDATE` on a guard row | Yes | Omar waited **0.91 seconds** at his `FOR UPDATE` for a room he was never going to get. Every booking for a room queues behind the one in front. |
| Optimistic version checking | Yes | **Nobody waited** (longest version read 1.6 ms). The loser's `UPDATE ... WHERE version = 0` matched 0 rows, so it rolled back and did its work a second time (2 attempts). |
| Exclusion constraint | Yes, with one instance and with two | One table only; the violation must be mapped to 409; it would not switch on until the existing double booking was cleaned up. |

A rule several processes must obey has to live in the thing they share: the database.

The two middle repairs are the pessimistic and the optimistic answer to the same
question: one makes the loser **wait**, the other makes the loser **redo**.

### Step 5 timings (two PostgreSQL sessions)

```
 0.01s  Maya   BEGIN
 0.01s  Maya   FOR UPDATE returned: Maya holds the lock on R7
 0.01s  Maya   overlap check sees 0
 0.12s  Omar   BEGIN
 0.12s  Omar   SELECT ... FOR UPDATE ... waiting ...
 1.02s  Maya   INSERT R101
 1.02s  Maya   COMMIT, which releases the lock
 1.02s  Omar   the wait ends, Omar holds the lock
 1.02s  Omar   overlap check sees 1
 1.02s  Omar   refuses: Unavailable
Omar waited 0.91 seconds at FOR UPDATE.
```

### Step 6 timings

```
 0.01s  Maya   reads version = 0 (no lock, no wait)
 0.01s  Maya   overlap check sees 0
 0.14s  Omar   reads version = 0 (no lock, no wait)
 0.14s  Omar   overlap check sees 0
 0.14s  Omar   UPDATE ... WHERE version = 0 matched 1 row: Omar owns the claim
 0.15s  Omar   INSERT R102, COMMIT
 1.02s  Maya   UPDATE ... WHERE version = 0 matched 0 rows: somebody booked first
 1.02s  Maya   ROLLBACK, then try again
 1.02s  Maya   reads version = 1, overlap check sees 1
 1.03s  Maya   refuses: Unavailable
```

## What it took to turn the constraint on

The table still held the double booking from the two-instance race, and
PostgreSQL refused to create the constraint:

```
ERROR:  could not create exclusion constraint "reservations_no_overlap"
DETAIL:  Key (room, daterange(check_in, check_out, '[)'::text))=(R7, [2026-11-12,2026-11-14)) conflicts with key (room, daterange(check_in, check_out, '[)'::text))=(R7, [2026-11-12,2026-11-14)).
```

One of the two bookings had to be cancelled first (in a real hotel somebody
would phone that guest). After that `ALTER TABLE` succeeded, and a direct
`INSERT` typed into psql was refused:

```
ERROR:  conflicting key value violates exclusion constraint "reservations_no_overlap"
```

The same race against two instances then gave one 201 and one 409:

```
Maya -> 201 Created   {"id":"R107","status":"Confirmed","notificationFailed":false}
Omar -> 409 Conflict  {"title":"Unavailable","status":409,"detail":"The room is booked for at least one night of this stay."}
```

## What I kept

The exclusion constraint, with the pre-check left in front of it. The constraint
is the only repair no code path can forget: a new endpoint, a background job, a
migration or a `psql` session all hit it. The pre-check keeps the ordinary case
a clean `409 Unavailable`.
