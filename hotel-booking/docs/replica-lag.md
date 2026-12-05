# How far behind the replica runs (P12)

Measured on my laptop (macOS, Docker Desktop): PostgreSQL 18 primary and one
streaming replica on the same machine, asynchronous replication, 2026-12-05.

## Step 2 · replay_lag and bytes_behind

Run in psql on the primary, three times: a quiet moment, then right after
`INSERT ... generate_series(1, 200000)` (about 32 MB of WAL), then one second later.

| Run | Moment | replay_lag | bytes_behind |
| --- | --- | --- | --- |
| 1 | Nothing happening | 1 ms | 0 |
| 1 | Straight after inserting 200 000 rows | 2 ms (old) | 32 118 888 |
| 1 | One second later | 153 ms | 0 |
| 2 | Nothing happening | 8 ms | 0 |
| 2 | Straight after inserting 200 000 rows | 4 ms (old) | 32 102 432 |
| 2 | One second later | 145 ms | 0 |
| 3 | Nothing happening | 10 ms | 0 |
| 3 | Straight after inserting 200 000 rows | 174 ms (old: the previous burst) | 12 639 968 |
| 3 | One second later | 0.3 ms | 0 |

Timed directly, by polling the replica until it showed the last row:

- 200 000-row bursts: **108, 84 and 271 ms** until the replica had the last row.
- one-row commits, the size of a booking: **0.9–1.8 ms**.

**Which number to trust right after a large write: `bytes_behind`.** `replay_lag` is
the lag of the last change the replica *confirmed*. Straight after a burst it
still shows the quiet figure, or (run 3) the previous burst's figure, and only a
second later does it report the burst. `bytes_behind` is the distance between
two positions in the same log *right now*, so it is never stale.

So a read sent to the replica within a few hundred ms of a large write can miss
it, and a read within a millisecond or two of a single booking can too. The
5-second read-your-writes window is about 20 times the worst burst measured here.

## Step 3–4 · the empty refresh, live

With `SELECT pg_wal_replay_pause();` on the replica, Maya booked R7 (201, cookie
`hotel-wrote-at`). `GET /reservations/R101` without the cookie answered
`404 · Hotel-Read-From: replica`. With the cookie, the R102 booking page answered
`200 · Hotel-Read-From: primary`. Without the cookie it got `404 · replica`, and
`bytes_behind` was 16 192. Six seconds later, with the cookie, the answer was
`404 · replica` (the window had ended). After `pg_wal_replay_resume()` it was `200 · replica`.

## Step 5 · when a machine stops

- **Experiment 1, asynchronous (as P12 leaves it):** `docker compose stop replica`.
  `GET /reservations/R101` answered `200 · Hotel-Read-From: primary` (the app logged
  "The replica did not answer ... reading from the primary"). Booking nora-r7 answered
  `201 in 0.015 s`, and a search answered `200 in 0.009 s`. Bookings never needed the replica.
- **Experiment 2, `synchronous_commit = remote_apply`:** nora-r8 booked in 0.028 s and
  was readable on the replica straight away. With the replica stopped, ali-r7 got
  **no answer at all**: curl gave up with `000 in 10.0 s`. Meanwhile `pg_stat_activity`
  showed `SyncRep | active | COMMIT`, and `count(*)` of Ali's bookings was 0. After
  `docker compose start replica`, R105 for Ali was Confirmed, and the app logged
  `201 Created` to a client that had already left. Ali has a booking he was never
  told about: P11's lost reply, which his Idempotency-Key retry answers with R105.
  Settings reset afterwards; `sync_state = async`.

Right after `pg_reload_conf()`, `sync_state` showed `potential` for a moment
before it became `sync`.

### What one single-row commit cost (50 commits each, same laptop)

| synchronous_commit | median | p95 |
| --- | --- | --- |
| local (do not wait for the replica) | 0.56 ms | 1.66 ms |
| on (replica has it on disk) | 0.73 ms | 0.85 ms |
| remote_apply (replica has applied it) | 0.95 ms | 2.08 ms |

On one machine the wait is under half a millisecond. Between two cities it adds a
network round trip to every booking, and while the replica is down no booking is
confirmed at all.

A third measure often seen online is `now() - pg_last_xact_replay_timestamp()` on the
replica. It is the time since the last *replayed* change, so on a quiet system it
keeps growing while the replica is perfectly current.
