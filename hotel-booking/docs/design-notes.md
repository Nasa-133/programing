## Why design before code

Low-level design decides which classes the system needs, what data each class stores, which methods it provides, and how the classes call each other.

## 2.1 User
- Data: id, name, email, age, role
- Methods: create(), update()

## 2.2 Room
- Data: id, name, price, status
- Methods: getDetails(), checkAvailability()

## 2.3 Booking
- Data: id, userId, roomId, startDate, endDate, status
- Methods: create(), cancel()

## 2.4 BookingService
- Methods: createBooking(), cancelBooking()
- Interactions: checks room availability and creates or cancels bookings.

## Where the methods live

The draw.io page "Classes" holds the final version 1 model (Guest, Room,
DateRange, Reservation, ReservationStatus, ReservationStore, EmailSender,
BookingService).

- `Cancel()` lives in Reservation, because cancelling changes the reservation's
  own status and only the reservation owns that status.
- `HasOverlap(room, stay)` lives in ReservationStore, because only the store can
  see all the reservations; it asks each one `Blocks(room, stay)`, which uses
  `DateRange.Overlaps(other)`.

## Activity traces

Page "Activity - book". Maya already has R7 for 12–14 November.

- Omar, R7, 13–15 November: check-out after check-in? Yes. A Confirmed booking
  shares a night? Yes (the night of the 13th). Ends at "Unavailable · save
  nothing".
- Nora, R7, 14–16 November: check-out after check-in? Yes. A Confirmed booking
  shares a night? No (Maya leaves on the 14th, the range is `[)`). Saved as
  Confirmed, email sent, ends at "Accepted + reservation id".
- Omar, R8, 15–15 November: check-out after check-in? No. Ends at
  "InvalidDates · save nothing".

# P04 design notes

These notes are reconstructed from the supplied P04 code; the original P03
notes above are retained. P03's User/Booking sketches correspond to the current
Guest/Reservation model. Proposed fields such as age, role, price and service
status are not present in the current app.

- BookingService depends on ReservationStore and NotificationSender protocols;
  main.py selects the in-memory store and simulated email sender.
- DateRange, Guest and Room are immutable values. Reservation owns Confirmed /
  Cancelled status, overlap blocking and cancellation.
- Notification errors are caught only after saving: acceptance and its id remain
  visible, with notification_failed=True.
- The six earlier behaviour examples are covered by the final eight P04 tests.
  The old Step2 file refers to the pre-refactoring concrete names and is kept
  only in the original source folder, not in this runnable project.
- Checking overlap and saving are separate operations. Refactoring preserves the
  race; it does not provide concurrent booking safety.

# P06 design notes

## Before

Checked on 31 October 2026 in the original P04 folder, with Python 3.11.9:

1. Tests: `python -m unittest -v` — 8 passed.
2. Demo: `python main.py` — the nine lines below, unchanged.
3. Race: `python main.py --race` — two Confirmed reservations, Double booking.

```text
Free rooms 12-14 Nov: R7, R8
Maya books R7 12-14 Nov: Accepted R101
Omar books R7 13-15 Nov: Unavailable
Nora books R7 14-16 Nov: Accepted R102
Omar books R8 15-15 Nov: InvalidDates
Free rooms 12-14 Nov: R8
Maya cancels R101: True
Free rooms 12-14 Nov: R7, R8
Confirmation emails sent: 2
```

```text
Maya and Omar both book R7 for 12-14 Nov at the same moment...
Maya: Accepted R101
Omar: Accepted R102
Confirmed reservations for R7 on 12-14 Nov: 2
Double booking! Both requests checked before either one saved.
```

## Modules

| Module | Public contract | Internal code |
|---|---|---|
| Rooms | Room, RoomCatalog | InMemoryRoomCatalog |
| Reservations | BookingService, BookingResult, Reservation, DateRange, Guest, ReservationStatus, ReservationStore | InMemoryReservationStore |
| Payments | PaymentStatus, PaymentService | SimulatedPaymentService |
| Notifications | Confirmation, NotificationSender | EmailNotificationSender, SmsNotificationSender |

Each package has an `__init__.py` contract. Reservations' booking/domain files
and Rooms' catalog file define the types re-exported by those contracts. The
root package contains only its docstring; it does not re-export all classes.

## Moves and wiring

The supplied P06 snapshot already contains the module moves. It is reused here
as the final code, together with P03/P05 documentation, rather than preserving
several conflicting copies of the app in the runnable folder.

1. Rooms owns Room and RoomCatalog; main.py creates InMemoryRoomCatalog and
   passes `CATALOG.all()` to BookingService. The service still accepts a list,
   preserving the supplied P04/P06 constructor behaviour.
2. Notifications has an immutable Confirmation containing exactly five fields:
   reservation id, guest email, room number, check-in and check-out. Its senders
   never import Reservation. The fake sender records confirmation.reservation_id.
3. Reservations owns the booking/domain/store code. Within its own module,
   internal code may use the domain classes directly.
4. Payments exposes a Decimal-based deposit protocol and Paid/Declined results.
   Its simulated adapter is available for tests/future wiring; the demo does not
   instantiate or call it. The integration is deferred to P17 in the source.
5. main.py imports the catalogue, reservation-store and email adapters.
   Tests may import adapters. Other modules use only public contracts.

The final suite keeps all eight original P04 test methods and their assertions;
only imports and the fake sender's Confirmation parameter/id access adapt.

## Three architecture checks

`pyproject.toml` contains three forbidden-import contracts:

1. **Modules do not import another module's internal code.** Every module is a
   source and every `internal.py` is protected; a module may use its own internals.
   This strengthens the supplied P06 check, which protected only imports made by
   Reservations. Main and tests are outside the hotel_booking graph.
2. **Rooms does not depend on any other module.**
3. **Payments and Notifications do not depend on Reservations.**

The configuration uses Import Linter's documented handling of overlapping
source/forbidden packages: own-module imports are allowed, cross-module imports
are rejected. See the [official forbidden-contract documentation](https://import-linter.readthedocs.io/en/stable/contract_types/forbidden/).
The checks guard Python import dependencies; they are not a runtime sandbox for
dynamic loading. No such loading is used by this project.

## Break it on purpose, then undo

Verified on a temporary copy of this project, without leaving a forbidden import
in the deliverable:

1. Add to `hotel_booking/reservations/booking.py`:

   ```python
   from hotel_booking.notifications.internal import EmailNotificationSender
   ```

2. Temporarily replace `self.notifications.send_confirmation(` with
   `EmailNotificationSender().send_confirmation(`.
3. Run `lint-imports --no-cache`. It exits with code 1 and reports:

   ```text
   Modules do not import another module's internal code BROKEN
   Rooms does not depend on any other module KEPT
   Payments and Notifications do not depend on Reservations KEPT

   Contracts: 2 kept, 1 broken.

   hotel_booking.reservations is not allowed to import
   hotel_booking.notifications.internal:

   - hotel_booking.reservations.booking -> hotel_booking.notifications.internal (l.8)
   ```

4. Remove the added import and restore `self.notifications.send_confirmation(`.
   Run lint again: `Contracts: 3 kept, 0 broken.`

Additional mutation checks attempted all 12 directed cross-module internal
imports (four modules × three foreign modules). Contract 1 rejected every one.
Separate public-import mutations from Rooms to Notifications, and from Payments
and Notifications to Reservations, were also rejected. Every mutation was undone.

## After

Final verification uses Python 3.11.9 and Import Linter 2.15:

```text
python -m unittest -v
Ran 8 tests
OK

lint-imports --no-cache
Modules do not import another module's internal code KEPT
Rooms does not depend on any other module KEPT
Payments and Notifications do not depend on Reservations KEPT
Contracts: 3 kept, 0 broken.
```

- The final demo is compared with P04 and with the nine expected lines above.
- The race still produces two accepted bookings and the same double-booking
  message. The scheduling demo uses sleeps as in P04; it is not a locking fix.
- The draw.io file retains the P03 **Use cases** page and adds **Context map**
  and **Modules**. Diagram arrows distinguish present calls/imports from planned
  business interactions.
- ADR-001 records the decision, alternatives, consequences and review triggers.
- requirements.md retains R1–R5 and appends R6 from the existing P04 behaviour.

## Remaining quality targets

S1/S3 latency and load targets are not benchmark results. S2 concurrent safety
is deliberately unmet. Real maintenance/pricing, the 30% policy, booking/payment
integration, durable state and delivery retries are outside P06. S5 is covered
for an immediate sender failure; S6 has the SMS example and import checks.

# P07 design notes

## Before

The supplied virtual environment pointed to another computer. Baseline behaviour
was checked with the local Python: all eight tests passed, the nine demo lines
matched, and the race accepted two bookings. Dependencies are now listed in
requirements.txt; requirements-dev.txt includes it.

## API decisions

- Free rooms and the `after` cursor use lexical room-number order: R10 precedes
  R7. `limit` defaults to 20, accepts 1–100, and `next` is null on the last page.
- Clients compare the stable problem `title`; `detail` is human-readable text.
  All five business/input errors use application/problem+json.
- Room type is catalog data, not a fixed API enum.
- The adapter lives outside the four modules and imports their public contracts.
  main.py selects the database adapters. Each request gets its own SQLAlchemy
  session/store; changed cancellation status is committed before returning HTTP.
- The static OpenAPI contract is resolved relative to the source file, so serving
  it does not depend on the shell's current directory.
- The database is exposed on loopback only. HOTEL_DB_PORT controls both Compose
  and the app connection, with 5432 as default.

## API tests

- Search: GET availability returns 200 and the exact R7/R8 response.
- Booking: POST Maya returns 201 R101; overlapping Omar returns 409 Unavailable.
- Dates: equal dates return 400 InvalidDates with problem details.
- Cancellation: first DELETE returns an empty 204; the next returns 404 NotFound.

## Deliberately deferred

BookingService and the P06 demo/race remain unchanged. Counting rows for ids and
checking availability before inserting are not concurrency-safe; P09 addresses
this. The sender is simulated. It runs before transaction commit, so a future
real delivery integration will need commit-aware delivery. Searches still query
once per room; P08 measures and caches them. No load measurements are claimed.

## After

- Checks: 17 tests passed (8 behaviour, 4 required API, 5 contract-edge tests),
  and 3 import contracts kept. OpenAPI 3.1 validation passed with
  openapi-spec-validator 0.9.0. Demo and race retained their P06 output.
- Seven real HTTP answers matched exactly: 200, 201, 409, 400, 200, 204, 404;
  see api-check.md. The additional tests cover invalid JSON/content types,
  strict dates/limits, unknown rooms, lexical pagination, notification failure,
  and serving the contract from another working directory.
- Restart: a new R102 booking survived stopping and starting the server process;
  search returned only R8. PostgreSQL held R101 Cancelled and R102 Confirmed.
  The database was stopped without removing its volume, ready for P08.

Validation environment: Python 3.15.0, FastAPI 0.162.0, SQLAlchemy 2.1.6,
psycopg 3.3.6, Uvicorn 0.54.0 and Import Linter 2.15. The supplied httpx 0.28.1
works with TestClient; installed Starlette emits a deprecation notice recommending
httpx2. It does not fail the tests. No dependency migration beyond P07 was made.

# P08 design notes

## Cache rule
Booking never reads the cache: POST and DELETE ask PostgreSQL; only GET /rooms/availability uses Redis.

## After
- Checks: 19 tests (8 behaviour + 11 API/contract) and 3 import contracts green.
- Measurements: 1,000 searches cost 2,000 database queries without a cache and 2 with it (docs/cache-experiment.md).
- Stale result: without invalidation a search showed booked R7 as free; raising `availability:version` after every booking and cancel fixed it, and booking was never wrong (409).

# P09 design notes

- Every P08 check sent one request at a time, so none could find the double booking; `tools/race_http.py` with `HOTEL_SLOW_STEP=1` reproduces it every run (docs/interleaving.md).
- Ids now come from the `reservation_ids` sequence (`next_reservation_id`), so two bookings are never both R101.
- `ReservationStore.save` promises to raise `OverlapRejected`: the list store checks under a lock, PostgreSQL uses the exclusion constraint `reservations_no_overlap`. BookingService turns it into `Unavailable` (409).
- Decision and rejected alternatives: [ADR-003](adr-003-booking-concurrency.md).
- Checks: 21 tests and 3 import contracts green; `--race` prints "Only one guest has R7."; the race tool against two instances gives one 201 and one 409.

# P10 design notes

- The room is the guest's the moment the reservation commits; the confirmation email was making them wait 1 s more (docs/queue-trace.md).
- Kept: a bounded in-memory queue with one worker and counted rejections — the work is not owned by the request, has one stage and needs a limit.
- Rejected: an actor per room — it would move the booking rule out of the database (ADR-003).
- Rejected: a reactive pipeline — there is only one stage.
- Rejected: fork-join — nobody waits for the email; it is not part of the booking.
- Rejected: structured concurrency — the email must outlive the request that caused it.
- Rejected: STM — there is no shared state to compose.
- Still cannot: survive the process being killed; queued confirmations vanish without a trace (transactional outbox, P17).
- Checks: 24 tests and 3 import contracts green. Decision: [ADR-004](adr-004-notification-concurrency.md).

# P11 design notes

- Step 1: the test POSTs Maya's R7 booking with `Idempotency-Key: k-7f3a`, ignores the reply and POSTs it again. Against the P10 app the retry got `409 Unavailable` for Maya's own room, and there was still exactly one reservation, so counting rows proved nothing.
- Steps 2–3: `idempotency_keys` has the key as its primary key. The key is claimed, the room booked and `reservation_id` filled in, all in ONE transaction. The unit of work commits only a 2xx answer.
- Step 4: a duplicate-key error (SQLSTATE 23505, and nothing broader) on the key INSERT now means "seen before". Roll back to the savepoint, read the stored row and answer the same 201. No second booking is made.
- Step 5: if the stored hash differs, the answer is `422 IdempotencyKeyReused`. OpenAPI is now 1.3.0.
- Step 6: `hotel_booking/api_retry.py` does exponential backoff from 100 ms to a 3200 ms cap, with full jitter. Its deadline is measured on a monotonic clock, so failed attempts count too, and it never retries a request that is wrong (4xx).
- Added beyond the course text: a refused booking releases its key, so the same key may book once the room is free. Two overlapping INSERTs that deadlock (40P01) are retried once inside their savepoint.
- Decision: [ADR-005](adr-005-idempotent-booking.md). Checks: 30 tests and 3 import contracts green.

# P12 design notes

- Step 1: a `replica` service (port 5433) copies `db` with `pg_basebackup` through the `replica` slot, then streams. Checks: `streaming | async`, `pg_is_in_recovery() = t`, and an INSERT on the replica fails with "read-only transaction".
- Step 2: right after a large write, trust `bytes_behind`, not `replay_lag`. `replay_lag` is the lag of the last change the replica *confirmed*, so it still showed the quiet figure (docs/replica-lag.md).
- Step 3: the refresh said 404 while the booking existed because it was read from the replica, which had received the change but (replay paused) not applied it. Nothing was broken; the replica was behind.
- Step 4: a 201 or 204 sets `hotel-wrote-at`. For 5 s that client's reads go to the primary; everyone else keeps reading the replica.
- Step 5: a stopped replica only moves reads to the primary. With `remote_apply`, a stopped replica held a COMMIT in `SyncRep` until curl gave up after 10 s, and the booking was saved afterwards anyway.
- Reads never open a write transaction. Nothing inside a booking or a cancel asks the router.
- Decision: [ADR-006](adr-006-read-replica.md). Checks: 35 tests and 3 import contracts green. OpenAPI is now 1.4.0.

# P12b design notes

- Step 1: a `payments` database (port 5434) holds `accounts` and `payments`. `max_prepared_transactions=10` is set on db, the replica and payments, and the hotel database has a `decisions` table.
- Step 2: committing one after the other and dying in between left R901 booked and unpaid. With PREPARE first, both promises outlived their sessions and were finished from the decision (docs/two-databases.md).
- Step 3: BookingService takes the deposit after the id and before the save. The unit of work rolls both back on a non-2xx answer, commits the hotel database alone when no deposit was taken, and otherwise hands both to the coordinator. 201 / 402 / 503 / 201 live, and nothing was left prepared.
- Step 4: 2PC costs 3.4 ms against 2.0 ms at the median (docs/two-phase-cost.md), and the locks are held for the whole exchange.
- Step 5: after a crash between the phases, Omar's INSERT waited on `pg_blocking_pids = {0}` until `COMMIT PREPARED` by hand, then got 409 after 15.6 s.
- Decision: [ADR-007](adr-007-two-phase-commit.md). Checks: 39 tests and 3 import contracts green. OpenAPI is now 1.5.0.

# P12c design notes
- Step 1: P12b's app killed by its process id after R101 committed: /stats went from accepted 1 / completed 0 to all 0, and no email was ever sent (docs/outbox-trace.md).
- Step 2: the outbox row is written in the confirm step's transaction; the relay publishes, then marks. Broker stopped: 201, the note waited, one email when it came back. Crash before the mark: note 9002 in the stream twice, one email.
- Steps 3-4: the booking is hold / charge / confirm, with saga_runs written in each hotel step. 201 and 402 live; a crash after the charge was carried on at start and ended stuck when the refund was refused (docs/saga-trace.md).
- Step 5: version vectors on the special request: 200, 409 VersionStale, 409 EditClash kept in clashes (docs/clash-report.md).
- If the hotel could keep its own money, I would move "a booking and its deposit" back inside one database: one transaction, no Pending, no refunds, no in-tray.
- Decision: [ADR-008](adr-008-sagas-and-one-database.md), which supersedes ADR-007. Checks: 54 tests and 3 import contracts green. OpenAPI is now 1.6.0.
