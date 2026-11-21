# Cache experiment: the free-room search

PostgreSQL is the source of truth. Redis keeps copies of search answers for 30 seconds.

## Measurements

1,000 searches for 12–14 Nov, one after another, with `python tools/measure.py`.
Measured on 2026-11-21 on one laptop (macOS, PostgreSQL 18 and Redis 8 in Docker); yours will differ.

| Run | Searches | Database queries | Cache hits | Average | p95 |
|---|---|---|---|---|---|
| No cache | 1,000 | 2,000 | 0 | 1.6 ms | 3.0 ms |
| Cache-aside, TTL 30 s | 1,000 | 2 | 999 | 0.7 ms | 1.0 ms |

S1 asks for p95 ≤ 1 second: both runs meet it here, with two rooms and one user.
The cache removes 1,998 of 2,000 database queries. With 40 rooms it would remove
39,960 of 40,000.

The "No cache" row was measured with the P08 code and a cache that never keeps
a copy, so GET /stats also counted 1,000 cache misses; the database queries are
the same as in P07.

## Stale result (Step 5, before invalidation)

Run on an empty database and an empty cache, with invalidation switched off:

1. Search 12–14 Nov: R7 and R8 (a miss: the answer is cached for 30 s).
2. Maya books R7 for 12–14 Nov: 201 R101.
3. Search again within 30 s: R7 and R8. STALE: R7 is booked.
4. Omar asks for R7 for 13–15 Nov: 409 Unavailable. Booking reads PostgreSQL,
   not the cache, so the booking rule still holds.

## After invalidation (Step 6)

The same four requests after POST and DELETE raise `availability:version`:

1. Search 12–14 Nov: R7 and R8.
2. Maya books R7: 201 R101, then `INCR availability:version` (version 1).
3. Search again: R8 only. The key is now `availability:v1:…`, so it missed and asked PostgreSQL.
4. Omar asks for R7: 409 Unavailable.

Removing the invalidate line makes `test_a_booking_and_a_cancel_make_the_next_search_fresh` fail.

## Hot key and the next bottleneck (Step 7)

- New Year: everyone searches 31 Dec–2 Jan, so one key answers almost every search:
  `availability:v{version}:2026-12-31:2027-01-02`. Measured: 1,000 searches, 2 queries,
  999 hits, p95 0.8 ms.
- `KEYS "availability:*"` showed `availability:version`, the old `v0` key and the
  new `v1` keys side by side; the old one disappears when its 30 seconds are over.
- Every booking raises the version, so in a busy sale each booking throws that copy
  away and the next search asks PostgreSQL again.
- Searches now cost Redis, not PostgreSQL. What is left for PostgreSQL is
  POST /reservations: 3 questions per booking, and they must be exact.
  That is the next bottleneck: P09.
