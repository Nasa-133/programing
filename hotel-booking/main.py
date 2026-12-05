"""Hotel booking: the HTTP API with PostgreSQL and Redis, plus the P06 demo and race on a list.

  python main.py             the HTTP API on http://localhost:5080 (HOTEL_PORT changes the port)
  python main.py --demo      the P06 demo, on a list in memory
  python main.py --race      the P06 race, on a list in memory

HOTEL_SLOW_STEP makes every booking wait that many seconds between checking and saving, which is
what makes the race in tools/race_http.py happen on every run instead of now and then (P09).
HOTEL_EMAIL_SECONDS makes the email service's sender as slow as a real mail server. (P10's
HOTEL_QUEUE_CAPACITY and HOTEL_WORKERS are no longer read: P12c replaced the queue with the outbox.)
HOTEL_REPLICA_PORT is the read replica (P12, default 5433), and HOTEL_READ_YOUR_WRITES_SECONDS how
long a guest's own reads stay on the primary after she books or cancels (default 5).
HOTEL_PAYMENTS_PORT is the card company's database (P12b/P12c, default 5434), HOTEL_BROKER_PORT the
message broker (P12c, default 6380). HOTEL_CRASH_BEFORE_MARK=1 stops the app after the relay has
published a note and before it marks it sent (P12c Step 2); HOTEL_CRASH_AFTER_CHARGE=1 stops it after the
card company has taken a deposit and before the saga writes it down (P12c Step 4).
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
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry
from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from hotel_booking.api import CountingReservationStore, Stats, Work, create_app
from hotel_booking.api_cache import AvailabilityCache, RedisKeyValueStore
from hotel_booking.api_reads import ReadAnswer, ReadFrom, ReadYourWrites
from hotel_booking.api_saga import BookingSaga, HotelWork, PostgresSagaLog
from hotel_booking.notifications import NotificationCounts
from hotel_booking.notifications.broker import RedisStreamBroker
from hotel_booking.notifications.email_service import EmailService
from hotel_booking.notifications.internal import EmailNotificationSender
from hotel_booking.notifications.outbox import OutboxNotificationSender, OutboxRelay
from hotel_booking.payments.internal import PostgresCardCompany
from hotel_booking.reservations import BookingResult, BookingService, DateRange, Guest
from hotel_booking.reservations.internal import (InMemoryReservationStore, PostgresIdempotencyStore,
                                                PostgresReservationStore)
from hotel_booking.rooms import Room
from hotel_booking.rooms.internal import InMemoryRoomCatalog, PostgresFrontDesk, PostgresRoomCatalog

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
    stats = Stats()
    redis = Redis(host="localhost", port=int(os.getenv("HOTEL_REDIS_PORT", "6379")), decode_responses=True)
    redis.ping()  # stop here if Redis is not running
    cache = AvailabilityCache(RedisKeyValueStore(redis))
    # P09 Step 1 widens the gap between the check and the save, so the race happens every run.
    slow_step = float(os.getenv("HOTEL_SLOW_STEP", "0"))

    def new_service(session: Session) -> tuple[PostgresReservationStore, BookingService]:
        # One transaction's booking service: the store, the front desk and the outbox all on its session.
        store = PostgresReservationStore(session, rooms)
        return store, BookingService(rooms, CountingReservationStore(store, stats), OutboxNotificationSender(session),
                                     slow_step_seconds=slow_step, front_desk=PostgresFrontDesk(session))

    def unit_of_work(work: Work, always_commit: bool = False) -> Response:
        # One request that changes only the hotel database - a cancel, a special-request edit. P11: one
        # transaction, committed only when the request succeeded (or, for an edit, always: a clash it
        # wrote down must survive the 409).
        with Session(engine) as session:
            transaction = session.begin()
            store, service = new_service(session)
            answer = work(service, PostgresIdempotencyStore(session))
            store.save_changes()
            if always_commit or 200 <= answer.status_code < 300:
                transaction.commit()
            else:
                transaction.rollback()
            return answer

    # P12c Step 3: one step of the saga is one hotel transaction - the reservations, the keys, saga_runs
    # and the outbox on one session. It commits when work returns; an exception rolls everything back.
    def hotel(work):
        with Session(engine) as session, session.begin():
            store, service = new_service(session)
            done = work(HotelWork(service, PostgresIdempotencyStore(session), PostgresSagaLog(session)))
            store.save_changes()
            return done

    # P12c: the card company's database. A stopped one must answer at once, so a booking is refused in
    # two seconds rather than hanging; pool_pre_ping connects afresh after a restart.
    card = PostgresCardCompany(create_engine(
        f"postgresql+psycopg://hotel:hotel@localhost:{os.getenv('HOTEL_PAYMENTS_PORT', '5434')}/payments",
        pool_pre_ping=True, connect_args={"connect_timeout": 2}))

    def after_charge(charge_request: str) -> None:
        # Step 4: the card company has taken the money, and the saga has not written it down yet.
        # os._exit stops the process at once, the way a crash does: nothing unwinds, nothing is sent.
        if os.getenv("HOTEL_CRASH_AFTER_CHARGE") == "1":
            print(f"HOTEL_CRASH_AFTER_CHARGE: {charge_request} is charged and the run still says room_reserved"
                  " - stopping now.", flush=True)
            os._exit(1)

    def rooms_changed() -> None:
        # The search cache must not decide a booking. A cache that cannot be reached is said once per
        # step and skipped: the answer it could not clear expires by itself within 30 seconds.
        try:
            cache.invalidate()
        except RedisError:
            print("Search cache: not cleared - a search can be up to 30 seconds old.", flush=True)

    saga = BookingSaga(hotel, card, after_charge, rooms_changed=rooms_changed)

    # P12c Step 4: before the app takes a single request, every booking a crash left halfway is carried
    # on from what saga_runs says - the same code a request runs, so a resumed charge is the same charge.
    for reservation_id, found, ended in saga.resume_unfinished():
        print(f"Recovery: {reservation_id} was {found}, now {ended}.", flush=True)

    # P12c Step 2: the relay and the email service, each on its own connections - one to the hotel
    # database, one to the broker - so neither ever waits for a connection a request is holding.
    def new_broker() -> RedisStreamBroker:
        # No retries inside the Redis client, and two-second timeouts: a broker that is down shows up
        # in the relay's and the email service's own loops, which say so once and try every second.
        port = int(os.getenv("HOTEL_BROKER_PORT", "6380"))
        return RedisStreamBroker(lambda: Redis(host="localhost", port=port, decode_responses=True,
                                               retry=Retry(NoBackoff(), 0), socket_connect_timeout=2,
                                               socket_timeout=2))

    def before_mark(note_id: int) -> None:
        # Step 2: the relay dies after the broker has the note and before the outbox says so.
        if os.getenv("HOTEL_CRASH_BEFORE_MARK") == "1":
            print(f"HOTEL_CRASH_BEFORE_MARK: note {note_id} is published and not marked sent - stopping now.",
                  flush=True)
            os._exit(1)

    # HOTEL_EMAIL_SECONDS makes the mail server as slow as a real one; only the email service waits for it.
    email = EmailNotificationSender(send_seconds=float(os.getenv("HOTEL_EMAIL_SECONDS", "0")))
    relay = OutboxRelay(create_engine(engine.url, pool_size=1, max_overflow=0, pool_pre_ping=True),
                        new_broker(), before_mark)
    emails = EmailService(create_engine(engine.url, pool_size=1, max_overflow=0, pool_pre_ping=True),
                          new_broker(), email)
    relay.start()
    emails.start()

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
            return work(BookingService(rooms, CountingReservationStore(store, stats), OutboxNotificationSender(session)))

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

    # P12c: the queue in memory is gone - the outbox owes the emails now - so its four counters on
    # GET /stats stay 0 (docs/adr-008-sagas-and-one-database.md).
    no_queue = NotificationCounts(0, 0, 0, 0)

    # P09 Step 4 starts a second instance with HOTEL_PORT=5081, against the same database.
    try:
        uvicorn.run(create_app(rooms, unit_of_work, reads, own_writes, stats, cache, saga, lambda: no_queue),
                    host="localhost", port=int(os.getenv("HOTEL_PORT", "5080")))
    finally:
        # A polite shutdown stops the two loops. A crash stops them too, and loses nothing: what is
        # owed is in the outbox and in the broker, not in this process.
        relay.stop()
        emails.stop()


if __name__ == "__main__":
    if "--race" in sys.argv:
        run_race()
    elif "--demo" in sys.argv:
        run_demo()
    else:
        run_api()
