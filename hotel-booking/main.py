"""Hotel booking: the HTTP API with PostgreSQL and Redis, plus the P06 demo and race on a list.

  python main.py             the HTTP API on http://localhost:5080 (HOTEL_PORT changes the port)
  python main.py --demo      the P06 demo, on a list in memory
  python main.py --race      the P06 race, on a list in memory

HOTEL_SLOW_STEP makes every booking wait that many seconds between checking and saving, which is
what makes the race in tools/race_http.py happen on every run instead of now and then (P09).
HOTEL_EMAIL_SECONDS makes the confirmation sender as slow as a real mail server; HOTEL_QUEUE_CAPACITY
and HOTEL_WORKERS size the background queue that keeps it out of the request (P10).
HOTEL_REPLICA_PORT is the read replica (P12, default 5433), and HOTEL_READ_YOUR_WRITES_SECONDS how
long a guest's own reads stay on the primary after she books or cancels (default 5).
HOTEL_PAYMENTS_PORT is the payments database (P12b, default 5434); HOTEL_CRASH_BETWEEN_PHASES=1 stops
the app between the two phases of a booking's two-phase commit (P12b Step 5).
"""
from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone

import uvicorn
from fastapi.responses import Response
from redis import Redis
from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from hotel_booking.api import CountingReservationStore, Stats, Work, create_app, problem
from hotel_booking.api_cache import AvailabilityCache, RedisKeyValueStore
from hotel_booking.api_commit import Outcome, PostgresDecisionLog, PostgresParticipant, TwoPhaseCommit
from hotel_booking.api_reads import ReadAnswer, ReadFrom, ReadYourWrites
from hotel_booking.notifications.internal import EmailNotificationSender, QueuedNotificationSender
from hotel_booking.payments.internal import PostgresPaymentService
from hotel_booking.reservations import BookingResult, BookingService, DateRange, Guest
from hotel_booking.reservations.internal import (InMemoryReservationStore, PostgresIdempotencyStore,
                                                PostgresReservationStore)
from hotel_booking.rooms import Room
from hotel_booking.rooms.internal import InMemoryRoomCatalog, PostgresRoomCatalog

R7 = Room("R7", "Standard")
R8 = Room("R8", "Deluxe")
MAYA = Guest("Maya", "maya@example.com")
OMAR = Guest("Omar", "omar@example.com")
NORA = Guest("Nora", "nora@example.com")

# The wiring: the only app code that imports the internal modules.
CATALOG = InMemoryRoomCatalog([R7, R8])


def nov(check_in: int, check_out: int) -> DateRange:
    return DateRange(date(2026, 11, check_in), date(2026, 11, check_out))


def names(rooms: list[Room]) -> str:
    return ", ".join(room.number for room in rooms)


def run_demo() -> None:
    store = InMemoryReservationStore()
    email = EmailNotificationSender()
    service = BookingService(CATALOG.all(), store, email)

    print(f"Free rooms 12-14 Nov: {names(service.find_free_rooms(nov(12, 14)))}")
    print(f"Maya books R7 12-14 Nov: {service.reserve(MAYA, R7, nov(12, 14))}")
    print(f"Omar books R7 13-15 Nov: {service.reserve(OMAR, R7, nov(13, 15))}")
    print(f"Nora books R7 14-16 Nov: {service.reserve(NORA, R7, nov(14, 16))}")
    print(f"Omar books R8 15-15 Nov: {service.reserve(OMAR, R8, nov(15, 15))}")
    print(f"Free rooms 12-14 Nov: {names(service.find_free_rooms(nov(12, 14)))}")
    print(f"Maya cancels R101: {service.cancel('R101')}")
    print(f"Free rooms 12-14 Nov: {names(service.find_free_rooms(nov(12, 14)))}")
    print(f"Confirmation emails sent: {email.sent}")


def run_race() -> None:
    store = InMemoryReservationStore()
    # Each request now spends half a second between checking and saving.
    service = BookingService(CATALOG.all(), store, EmailNotificationSender(), slow_step_seconds=0.5)
    stay = nov(12, 14)
    results: dict[str, BookingResult] = {}

    print("Maya and Omar both book R7 for 12-14 Nov at the same moment...")
    maya_request = threading.Thread(target=lambda: results.update(Maya=service.reserve(MAYA, R7, stay)))
    omar_request = threading.Thread(target=lambda: results.update(Omar=service.reserve(OMAR, R7, stay)))
    maya_request.start()
    time.sleep(0.1)  # Omar clicks a moment after Maya
    omar_request.start()
    maya_request.join()
    omar_request.join()

    print(f"Maya: {results['Maya']}")
    print(f"Omar: {results['Omar']}")
    confirmed = store.count_confirmed(R7, stay)
    print(f"Confirmed reservations for R7 on 12-14 Nov: {confirmed}")
    print("Double booking! Both requests checked before either one saved."
          if confirmed > 1 else "Only one guest has R7.")


def run_api() -> None:
    # The wiring for the web app: PostgreSQL and Redis from docker-compose.yml
    # (HOTEL_DB_PORT and HOTEL_REDIS_PORT only if 5432 or 6379 is taken).
    engine = create_engine(f"postgresql+psycopg://hotel:hotel@localhost:{os.getenv('HOTEL_DB_PORT', '5432')}/hotel")
    rooms = PostgresRoomCatalog(engine).all()
    # P10: the mail server is slow, and the booking no longer waits for it. HOTEL_EMAIL_SECONDS
    # makes the sender as slow as a real one; the queue is what keeps that out of the request.
    email = EmailNotificationSender(send_seconds=float(os.getenv("HOTEL_EMAIL_SECONDS", "0")))
    notifications = QueuedNotificationSender(
        email,
        capacity=int(os.getenv("HOTEL_QUEUE_CAPACITY", "10")),
        workers=int(os.getenv("HOTEL_WORKERS", "1")),
    )
    stats = Stats()
    redis = Redis(host="localhost", port=int(os.getenv("HOTEL_REDIS_PORT", "6379")), decode_responses=True)
    redis.ping()  # stop here if Redis is not running
    cache = AvailabilityCache(RedisKeyValueStore(redis))
    # P09 Step 1 widens the gap between the check and the save, so the race happens every run.
    slow_step = float(os.getenv("HOTEL_SLOW_STEP", "0"))

    # P12b: the payments database, a second PostgreSQL that commits on its own. A stopped one answers
    # within two seconds, so the booking is refused rather than hanging. pool_pre_ping checks a pooled
    # connection before use, so a payments database that was restarted is simply connected afresh.
    payments_url = f"postgresql+psycopg://hotel:hotel@localhost:{os.getenv('HOTEL_PAYMENTS_PORT', '5434')}/payments"
    payments = create_engine(payments_url, pool_pre_ping=True, connect_args={"connect_timeout": 2})
    # P12b: the coordinator's own small pools, one per database. COMMIT PREPARED and the decision
    # never wait for a connection a request is holding, and nothing connects until it is needed.
    hotel_commits = create_engine(engine.url, pool_size=2, max_overflow=0, pool_pre_ping=True)
    payments_commits = create_engine(payments_url, pool_size=2, max_overflow=0, pool_pre_ping=True,
                                     connect_args={"connect_timeout": 2})

    def between_phases(transaction: str) -> None:
        # P12b Step 5: the coordinator dies after the decision is written and before anybody is told.
        # os._exit stops the process at once, the way a crash does: nothing unwinds, nothing is sent.
        if os.getenv("HOTEL_CRASH_BETWEEN_PHASES") == "1":
            print(f"HOTEL_CRASH_BETWEEN_PHASES: booking-{transaction} and payment-{transaction} are prepared "
                  "and the decision is written; stopping before either database is told.", flush=True)
            os._exit(1)

    coordinator = TwoPhaseCommit(PostgresDecisionLog(hotel_commits), between_phases)

    def unit_of_work(work: Work) -> Response:
        # One request: a fresh store over its own session, counted for GET /stats. P11 makes it one
        # transaction, shared by the reservations and the idempotency keys, committed only when the
        # request succeeded - so a refused booking leaves no key behind, and a crash midway leaves
        # neither the key nor the booking.
        # P12b adds a second transaction, in the payments database, opened only when a deposit is
        # taken - so a cancel never needs the payments database. If work raises, closing the
        # sessions rolls both transactions back.
        with Session(engine) as session, Session(payments) as payments_session:
            transaction = session.begin()
            store = PostgresReservationStore(session, rooms)
            keys = PostgresIdempotencyStore(session)
            deposits = PostgresPaymentService(payments_session)
            answer = work(BookingService(rooms, CountingReservationStore(store, stats), notifications,
                                         slow_step_seconds=slow_step, payments=deposits), keys)
            store.save_changes()
            if not 200 <= answer.status_code < 300:
                transaction.rollback()  # and the payments transaction, if any, when its session closes
                return answer
            if deposits.taken_for is None:
                # A cancel, or a retry answered from its key: only the hotel database changed.
                transaction.commit()
                return answer
            # P12b: two databases changed. They commit together, or neither does.
            outcome = coordinator.commit(deposits.taken_for, [
                PostgresParticipant("booking", session, hotel_commits),
                PostgresParticipant("payment", payments_session, payments_commits),
            ])
            if outcome == Outcome.ABORTED:
                return problem(503, "NotBooked",
                               "The two databases could not both promise to commit, so nothing was booked.")
            return answer

    # P12: the same tables on the replica, through a second engine: one engine is one database.
    # A short connect timeout, so a replica that is down sends the read to the primary quickly.
    replica = create_engine(
        f"postgresql+psycopg://hotel:hotel@localhost:{os.getenv('HOTEL_REPLICA_PORT', '5433')}/hotel",
        connect_args={"connect_timeout": 2}, pool_pre_ping=True)
    # P12: how long a guest's own reads stay on the primary after she writes. It must be far longer
    # than the lag measured in docs/replica-lag.md.
    own_writes = ReadYourWrites(lambda: datetime.now(timezone.utc),
                                timedelta(seconds=float(os.getenv("HOTEL_READ_YOUR_WRITES_SECONDS", "5"))))

    def read_on(database: Engine, work: Callable[[BookingService], Response]) -> Response:
        # No transaction is committed and nothing is saved: a read changes nothing. Closing the
        # session ends the read's implicit transaction.
        with Session(database) as session:
            store = PostgresReservationStore(session, rooms)
            return work(BookingService(rooms, CountingReservationStore(store, stats), notifications))

    def reads(wanted: ReadFrom, work: Callable[[BookingService], Response]) -> ReadAnswer:
        # One read, on the database the API asked for. If the replica fails to answer - stopped,
        # restarting, refusing connections - the read is asked again on the primary, which always
        # has the answer, and Hotel-Read-From says so. Anything else is a bug and is not caught.
        if wanted == ReadFrom.REPLICA:
            try:
                return ReadAnswer(read_on(replica, work), ReadFrom.REPLICA)
            except OperationalError as error:
                print(f"The replica did not answer ({' '.join(str(error.orig).split())}); reading from the primary.")
        return ReadAnswer(read_on(engine, work), ReadFrom.PRIMARY)

    # P09 Step 4 starts a second instance with HOTEL_PORT=5081, against the same database.
    try:
        uvicorn.run(create_app(rooms, unit_of_work, reads, own_writes, stats, cache, notifications.counts),
                    host="localhost", port=int(os.getenv("HOTEL_PORT", "5080")))
    finally:
        # P10 Step 6: drain the queue before the worker stops, so a polite shutdown owes nobody
        # an email. Nothing here helps with kill -9: see docs/queue-trace.md.
        print(f"Draining the notification queue: {notifications.counts().queued} to go")
        notifications.close(drain=True)
        print(f"Notification worker stopped. {notifications.counts()}")


if __name__ == "__main__":
    if "--race" in sys.argv:
        run_race()
    elif "--demo" in sys.argv:
        run_demo()
    else:
        run_api()
