# hotel_booking/api.py
"""The HTTP API: three endpoints that turn HTTP requests into BookingService calls and back,
and GET /stats with what the searches cost (P08).

It lives outside the four modules and uses only their public contracts. main.py decides
which store the endpoints use, through unit_of_work.

P11: POST /reservations reads an optional Idempotency-Key header, and every handler hands its
answer back to the unit of work, which commits a 2xx and rolls back anything else.

P12: reads that may be a moment old - a search that misses the cache, GET /reservations/{id} - go
through reads, to the database ReadYourWrites chooses. Writes keep the unit of work, on the primary.

P12c: POST /reservations runs the booking saga (api_saga.py) - three commits on two systems - instead
of one unit of work, and PUT /reservations/{id}/special-request compares version vectors.
"""
from __future__ import annotations

import re
import threading
from datetime import date
from pathlib import Path
from typing import Any, Callable

from fastapi import Body, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from hotel_booking.api_cache import AvailabilityCache
from hotel_booking.api_reads import READ_FROM_HEADER, ReadWork, ReadYourWrites, answered
from hotel_booking.api_saga import BookingSaga, Outcome, SagaAnswer
from hotel_booking.notifications import NotificationCounts
from hotel_booking.reservations import (BookingService, DateRange, Guest, IdempotencyStore, Reservation,
                                       ReservationStore, SpecialRequestEdit, SpecialRequestState, hash_request)
from hotel_booking.rooms import Room

# One request's work. The endpoint passes a function that gets a BookingService and the idempotency
# key store - both on ONE transaction - and returns the answer. The unit of work commits when the
# answer is 2xx and rolls back otherwise (P11), then hands the answer back. P12c: always_commit=True
# commits a refusal too - an edit's 409 EditClash has written the clash down, and that write must stay.
Work = Callable[[BookingService, IdempotencyStore], Response]
UnitOfWork = Callable[..., Response]

FIELDS = ("guestName", "guestEmail", "room", "checkIn", "checkOut")
BODY_DETAIL = "The body must be JSON with guestName, guestEmail, room, checkIn and checkOut."
DATE_DETAIL = "checkIn and checkOut must be dates such as 2026-11-12."
KEY_HEADER = "Idempotency-Key"
KEY_DETAIL = "Idempotency-Key must be 1 to 200 visible characters."
SPECIAL_REQUEST_LIMIT = 200
MAX_COUNTER = 1_000_000
EDIT_DETAIL = ("The body must be JSON with specialRequest (1 to 200 characters, or null) and basedOn "
               "(the version you read, such as {\"A\": 1}).")


class Stats:
    """The four counters of GET /stats. FastAPI runs requests on several threads at once,
    so a lock makes every += 1 exact."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts = {"searches": 0, "databaseQueries": 0, "cacheHits": 0, "cacheMisses": 0}

    def add(self, name: str) -> None:
        with self._lock:
            self._counts[name] += 1

    def as_dict(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counts)


class CountingReservationStore:
    """Passes every call on to the real store and counts it: each call is one question to the database."""

    def __init__(self, store: ReservationStore, stats: Stats) -> None:
        self._store = store
        self._stats = stats

    def count(self) -> int:
        self._stats.add("databaseQueries")
        return self._store.count()

    def has_overlap(self, room: Room, stay: DateRange) -> bool:
        self._stats.add("databaseQueries")
        return self._store.has_overlap(room, stay)

    def next_reservation_id(self) -> str:
        self._stats.add("databaseQueries")
        return self._store.next_reservation_id()

    def save(self, reservation: Reservation) -> None:
        self._stats.add("databaseQueries")
        self._store.save(reservation)

    def find(self, reservation_id: str) -> Reservation | None:
        self._stats.add("databaseQueries")
        return self._store.find(reservation_id)

    def count_confirmed(self, room: Room, stay: DateRange) -> int:
        self._stats.add("databaseQueries")
        return self._store.count_confirmed(room, stay)

    def lock_special_request(self, reservation_id: str) -> SpecialRequestState | None:
        self._stats.add("databaseQueries")
        return self._store.lock_special_request(reservation_id)

    def write_special_request(self, reservation_id: str, request_text: str | None, version: dict[str, int]) -> None:
        self._stats.add("databaseQueries")
        self._store.write_special_request(reservation_id, request_text, version)

    def keep_clash(self, reservation_id: str, kept: SpecialRequestState, other_text: str | None,
                   other_version: dict[str, int]) -> None:
        self._stats.add("databaseQueries")
        self._store.keep_clash(reservation_id, kept, other_text, other_version)


def problem(status: int, title: str, detail: str) -> JSONResponse:
    """Problem details (RFC 9457): every error has the same three keys."""
    return JSONResponse({"title": title, "status": status, "detail": detail}, status,
                        media_type="application/problem+json")


def parse_date(text: Any) -> date | None:
    """A date written exactly like 2026-11-12, otherwise None."""
    if not isinstance(text, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def to_http(answer: SagaAnswer) -> JSONResponse:
    """Turns the saga's answer into an HTTP status code and a JSON body (L04)."""
    if answer.outcome == Outcome.BOOKED:
        # The confirmation is a row in the same commit as the booking (the outbox): it cannot fail apart.
        return JSONResponse({"id": answer.reservation_id, "status": "Confirmed", "notificationFailed": False}, 201)
    if answer.outcome == Outcome.DEPOSIT_DECLINED:
        return problem(402, "DepositDeclined", "The card company declined the deposit for this stay. Nothing was taken.")
    if answer.outcome == Outcome.ROOM_WITHDRAWN:
        return problem(409, "RoomWithdrawn", "The room went out of service before the booking could be confirmed. "
                                             "Any deposit taken is being refunded.")
    if answer.outcome == Outcome.DEPOSIT_UNCONFIRMED:
        return problem(503, "DepositUnconfirmed", "The card company did not answer, so nothing was booked. "
                                                  "Any deposit it took will be refunded.")
    if answer.in_progress:
        response = problem(409, "BookingInProgress", "This booking is still being made. Send the same request "
                                                     "again in a moment.")
        response.headers["Retry-After"] = "1"
        return response
    if answer.key_reused:
        return problem(422, "IdempotencyKeyReused", "This key was used for a different request.")
    if answer.refused == "Unavailable":
        return problem(409, "Unavailable", "The room is booked, or out of service, for at least one night of this stay.")
    return problem(400, "InvalidDates", "checkOut must be after checkIn.")


def edit_to_http(edit: SpecialRequestEdit, reservation_id: str) -> JSONResponse:
    """P12c Step 5: what happened to one special-request edit."""
    if edit.outcome == "Applied":
        return JSONResponse({"id": reservation_id, "specialRequest": edit.text, "version": edit.version})
    if edit.outcome == "Stale":
        return problem(409, "VersionStale", "Your copy is older than the reservation's: read it again, then make "
                                            "your change.")
    if edit.outcome == "Clash":
        return problem(409, "EditClash", "This change and the reservation's were made without seeing each other. "
                                         "Both are kept; the front desk will decide.")
    if edit.outcome == "Ahead":
        return problem(400, "InvalidRequest", "basedOn counts changes on machine A that machine A never made.")
    return problem(404, "NotFound", f"There is no confirmed reservation {reservation_id}.")


def parse_edit(body: Any) -> tuple[str | None, dict[str, int]] | None:
    """The special request and the version it was based on, or None if the body is not that."""
    if not isinstance(body, dict) or "specialRequest" not in body or "basedOn" not in body:
        return None
    request_text, based_on = body["specialRequest"], body["basedOn"]
    # null is the only way to say "nothing": an empty text is refused, not stored as a second "nothing".
    if request_text is not None and (not isinstance(request_text, str)
                                     or not 1 <= len(request_text) <= SPECIAL_REQUEST_LIMIT):
        return None
    if not isinstance(based_on, dict) or not all(
            isinstance(name, str) and type(count) is int and 0 <= count <= MAX_COUNTER
            for name, count in based_on.items()):
        return None
    return request_text, based_on


def create_app(rooms: list[Room], unit_of_work: UnitOfWork, reads: ReadWork, own_writes: ReadYourWrites,
               stats: Stats, cache: AvailabilityCache, saga: BookingSaga,
               notification_counts: Callable[[], NotificationCounts] | None = None) -> FastAPI:
    # docs/openapi.yaml is the contract, so FastAPI must not publish one of its own.
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

    @app.get("/", include_in_schema=False)
    def home() -> RedirectResponse:
        return RedirectResponse(url="/docs")

    @app.get("/docs", include_in_schema=False)
    def swagger_ui() -> HTMLResponse:
        return get_swagger_ui_html(
            openapi_url="/openapi.yaml",
            title="Hotel booking — Swagger UI",
            swagger_ui_parameters={"tryItOutEnabled": True},
        )

    @app.exception_handler(RequestValidationError)
    def not_json(request, error) -> JSONResponse:
        return problem(400, "InvalidRequest", BODY_DETAIL)

    @app.get("/openapi.yaml")
    def contract() -> Response:
        path = Path(__file__).resolve().parent.parent / "docs" / "openapi.yaml"
        return Response(path.read_text(encoding="utf-8"), media_type="application/yaml")

    @app.get("/stats")
    def read_stats() -> JSONResponse:
        answer: dict[str, int] = stats.as_dict()
        if notification_counts is not None:  # P10: the queue's four counters, when there is a queue
            counts = notification_counts()
            answer.update(notificationsAccepted=counts.accepted, notificationsRejected=counts.rejected,
                          notificationsCompleted=counts.completed, notificationsQueued=counts.queued)
        return JSONResponse(answer)

    @app.get("/rooms/availability")
    def find_free_rooms(request: Request, checkIn: str = "", checkOut: str = "", limit: str = "20",
                        after: str = "") -> JSONResponse:
        check_in, check_out = parse_date(checkIn), parse_date(checkOut)
        if check_in is None or check_out is None:
            return problem(400, "InvalidDates", DATE_DETAIL)
        stay = DateRange(check_in, check_out)
        if not stay.is_valid():
            return problem(400, "InvalidDates", "checkOut must be after checkIn.")
        if not re.fullmatch(r"[0-9]{1,3}", limit) or not 1 <= int(limit) <= 100:
            return problem(400, "InvalidRequest", "limit must be a whole number from 1 to 100.")

        stats.add("searches")
        # Cache-aside (L04): Redis first; only on a miss ask PostgreSQL, then keep a copy.
        key = cache.key(checkIn, checkOut)
        cached = cache.get(key)
        read_from = None  # Redis answered: no database did
        if cached is not None:
            stats.add("cacheHits")
            numbers = cached.split(",")
            free = [room for room in rooms if room.number in numbers]
        else:
            stats.add("cacheMisses")
            free = []

            def search(service: BookingService) -> Response:
                free.extend(service.find_free_rooms(stay))
                return Response(status_code=200)

            # P12: the replica, or the primary for a guest who has just written.
            read_from = reads(own_writes.choose(request), search).read_from
            cache.set(key, ",".join(sorted(room.number for room in free)))
        # Cursor pagination (L04): the rooms after the last one the client has seen, in text order.
        rest = sorted((room for room in free if room.number > after), key=lambda room: room.number)
        page = rest[:int(limit)]
        answer = JSONResponse({
            "checkIn": checkIn, "checkOut": checkOut,
            "rooms": [{"number": room.number, "type": room.type} for room in page],
            "next": page[-1].number if len(rest) > len(page) else None,
        })
        if read_from is not None:
            answer.headers[READ_FROM_HEADER] = read_from.value
        return answer

    @app.post("/reservations")
    def reserve(request: Request, body: Any = Body(None)) -> Response:
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            return problem(400, "InvalidRequest", BODY_DETAIL)
        if not isinstance(body, dict) or not all(isinstance(body.get(field), str) and body[field] for field in FIELDS):
            return problem(400, "InvalidRequest", BODY_DETAIL)
        check_in, check_out = parse_date(body["checkIn"]), parse_date(body["checkOut"])
        if check_in is None or check_out is None:
            return problem(400, "InvalidDates", DATE_DETAIL)
        room = next((room for room in rooms if room.number == body["room"]), None)
        if room is None:
            return problem(400, "UnknownRoom", f"There is no room {body['room']}.")

        guest, stay = Guest(body["guestName"], body["guestEmail"]), DateRange(check_in, check_out)

        # P11: no Idempotency-Key header means exactly the P10 behaviour.
        key = request.headers.get(KEY_HEADER)
        if key is not None and not re.fullmatch(r"[\x21-\x7e]{1,200}", key):
            return problem(400, "InvalidRequest", KEY_DETAIL)
        request_hash = hash_request(*(body[field] for field in FIELDS))

        # P12c: the saga - hold, charge, confirm - each step its own commit. The cache is cleared by the
        # saga after every step that held or let go of a room, not here.
        answer = to_http(saga.book(guest, room, stay, key, request_hash))
        if answer.status_code == 201:
            own_writes.remember(answer)  # P12: her next reads go to the primary for a while
        return answer

    @app.get("/reservations/{reservation_id}")
    def read_reservation(request: Request, reservation_id: str) -> Response:
        # P12: the guest's booking page. It reads the replica, except for a guest who has just
        # written: she reads the primary, which certainly has her booking.
        def find(service: BookingService) -> Response:
            found = service.find_reservation(reservation_id)
            if found is None:
                return problem(404, "NotFound", f"There is no reservation {reservation_id}.")
            return JSONResponse({"id": found.id, "room": found.room.number,
                                 "checkIn": found.stay.check_in.isoformat(),
                                 "checkOut": found.stay.check_out.isoformat(), "status": found.status.value,
                                 "specialRequest": found.special_request, "version": found.version})

        return answered(reads(own_writes.choose(request), find))

    @app.delete("/reservations/{reservation_id}")
    def cancel(reservation_id: str) -> Response:
        def cancel_one(service: BookingService, keys: IdempotencyStore) -> Response:
            if not service.cancel(reservation_id):
                return problem(404, "NotFound", f"There is no confirmed reservation {reservation_id}.")
            return Response(status_code=204)

        answer = unit_of_work(cancel_one)
        if answer.status_code == 204:
            cache.invalidate()  # after the unit of work: the cancel is saved in PostgreSQL
            own_writes.remember(answer)  # P12: a cancel is a write too
        return answer

    @app.put("/reservations/{reservation_id}/special-request")
    def update_special_request(reservation_id: str, body: Any = Body(None)) -> Response:
        # P12c Step 5: the guest's special request, with the version it was based on.
        edit = parse_edit(body)
        if edit is None:
            return problem(400, "InvalidRequest", EDIT_DETAIL)
        request_text, based_on = edit

        def change(service: BookingService, _keys: IdempotencyStore) -> Response:
            return edit_to_http(service.edit_special_request(reservation_id, request_text, based_on), reservation_id)

        # Committed whatever the answer: only Applied and Clash write anything, and a clash must be kept.
        answer = unit_of_work(change, always_commit=True)
        if answer.status_code == 200:
            own_writes.remember(answer)  # P12: her next read must show her new version, not the replica's old one
        return answer

    return app
