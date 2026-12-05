# hotel_booking/reservations/internal.py
from __future__ import annotations

import json
import threading
from datetime import date

from sqlalchemy import delete, exists, func, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from hotel_booking.reservations.booking import OverlapRejected
from hotel_booking.reservations.domain import HOLDS_THE_ROOM, DateRange, Guest, Reservation, ReservationStatus
from hotel_booking.reservations.idempotency import KeyClaim
from hotel_booking.reservations.versions import SpecialRequestState
from hotel_booking.rooms import Room

# The name of the exclusion constraint in db/init.sql. The store recognises this one violation
# and turns it into OverlapRejected; any other IntegrityError is a real fault and is re-raised.
NO_OVERLAP_CONSTRAINT = "reservations_no_overlap"
EXCLUSION_VIOLATION = "23P01"  # SQLSTATE exclusion_violation; a duplicate id would be 23505
UNIQUE_VIOLATION = "23505"     # P11: a second claim of the same idempotency key
DEADLOCK_DETECTED = "40P01"    # P11: two overlapping INSERTs each waiting on the other's index entry


class InMemoryReservationStore:
    """Keeps reservations in a list. PostgresReservationStore below has the same methods."""

    def __init__(self) -> None:
        self._rows: list[Reservation] = []
        # P12c Step 5: (reservation, kept request, kept version, other request, other version)
        self.clashes: list[tuple[str, str | None, dict[str, int], str | None, dict[str, int]]] = []
        # save must check and append without another thread fitting in between: this list is the
        # whole database here, so this lock is this store's version of the exclusion constraint.
        self._lock = threading.Lock()

    def count(self) -> int:
        return len(self._rows)

    def has_overlap(self, room: Room, stay: DateRange) -> bool:
        return any(row.blocks(room, stay) for row in self._rows)

    def next_reservation_id(self) -> str:
        with self._lock:
            return f"R{101 + len(self._rows)}"

    def save(self, reservation: Reservation) -> None:
        with self._lock:
            if self.has_overlap(reservation.room, reservation.stay):
                raise OverlapRejected(
                    f"{reservation.room.number} already has a confirmed reservation for these nights.")
            self._rows.append(reservation)

    def find(self, reservation_id: str) -> Reservation | None:
        return next((row for row in self._rows if row.id == reservation_id), None)

    def count_confirmed(self, room: Room, stay: DateRange) -> int:
        return sum(1 for row in self._rows if row.blocks(room, stay))

    def lock_special_request(self, reservation_id: str) -> SpecialRequestState | None:
        found = self.find(reservation_id)
        if found is None:
            return None
        return SpecialRequestState(found.status, found.special_request, dict(found.version))

    def write_special_request(self, reservation_id: str, request_text: str | None, version: dict[str, int]) -> None:
        found = self.find(reservation_id)
        found.special_request, found.version = request_text, dict(version)

    def keep_clash(self, reservation_id: str, kept: SpecialRequestState, other_text: str | None,
                   other_version: dict[str, int]) -> None:
        clash = (reservation_id, kept.text, kept.version, other_text, other_version)
        if not any(row[0] == reservation_id and row[3:] == clash[3:] for row in self.clashes):
            self.clashes.append(clash)


class ReservationsTables(DeclarativeBase):
    """The tables the Reservations module owns."""


class ReservationRow(ReservationsTables):
    """One row of the reservations table in db/init.sql."""
    __tablename__ = "reservations"
    id: Mapped[str] = mapped_column(primary_key=True)
    guest_name: Mapped[str]
    guest_email: Mapped[str]
    room: Mapped[str]
    check_in: Mapped[date]
    check_out: Mapped[date]
    status: Mapped[str]
    special_request: Mapped[str | None]  # P12c Step 5
    version: Mapped[dict] = mapped_column(JSONB)


class PostgresReservationStore:
    """Keeps reservations in PostgreSQL. main.py creates one per request (a unit of work): it
    remembers the reservations it hands out, and save_changes writes their changes and commits."""

    def __init__(self, session: Session, rooms: list[Room]) -> None:
        self._session = session
        self._rooms = {room.number: room for room in rooms}
        self._loaded: list[tuple[ReservationRow, Reservation]] = []

    def count(self) -> int:
        return self._session.scalar(select(func.count()).select_from(ReservationRow))

    def has_overlap(self, room: Room, stay: DateRange) -> bool:
        return self._session.scalar(select(exists(self._confirmed(room, stay))))

    def next_reservation_id(self) -> str:
        # nextval never hands the same number to two callers, and it does not wait for, or roll
        # back with, the transaction that asked for it. That is exactly what an id needs.
        return f"R{self._session.scalar(text("SELECT nextval('reservation_ids')"))}"

    def save(self, reservation: Reservation) -> None:
        try:
            self._insert(reservation)
        except IntegrityError as error:
            self._raise_if_overlap(reservation, error)
            raise  # a duplicate id, or anything else: a real fault, not a double booking
        except OperationalError as error:
            # P11: inside one transaction, two overlapping INSERTs can each insert their index entry
            # and then wait for the other's: PostgreSQL breaks that deadlock by failing one of them.
            # Only the savepoint is rolled back, so the INSERT is asked once more: by then the other
            # transaction has finished, and the exclusion constraint gives its usual answer.
            if getattr(error.orig, "sqlstate", None) != DEADLOCK_DETECTED:
                raise
            try:
                self._insert(reservation)
            except IntegrityError as again:
                self._raise_if_overlap(reservation, again)
                raise

    def _insert(self, reservation: Reservation) -> None:
        row = ReservationRow(id=reservation.id, guest_name=reservation.guest.name, guest_email=reservation.guest.email,
                             room=reservation.room.number, check_in=reservation.stay.check_in,
                             check_out=reservation.stay.check_out, status=reservation.status.value,
                             special_request=reservation.special_request, version=reservation.version)
        # A SAVEPOINT, so a refused INSERT rolls back only this statement. Without it the whole
        # request's transaction would be poisoned and could not commit.
        with self._session.begin_nested():
            self._session.add(row)
            self._session.flush()  # INSERT now: the constraint answers here, not at commit

    @staticmethod
    def _raise_if_overlap(reservation: Reservation, error: IntegrityError) -> None:
        if (getattr(error.orig, "sqlstate", None) == EXCLUSION_VIOLATION
                and NO_OVERLAP_CONSTRAINT in str(error.orig)):
            raise OverlapRejected(
                f"{reservation.room.number} already has a confirmed reservation for these nights.") from error

    def find(self, reservation_id: str) -> Reservation | None:
        row = self._session.get(ReservationRow, reservation_id)
        if row is None:
            return None
        reservation = Reservation(row.id, Guest(row.guest_name, row.guest_email), self._rooms[row.room],
                                  DateRange(row.check_in, row.check_out), ReservationStatus(row.status))
        reservation.special_request, reservation.version = row.special_request, dict(row.version or {})
        self._loaded.append((row, reservation))
        return reservation

    def count_confirmed(self, room: Room, stay: DateRange) -> int:
        return self._session.scalar(select(func.count()).select_from(self._confirmed(room, stay).subquery()))

    def save_changes(self) -> None:
        """The end of the request: copy each loaded reservation's status to its row and write what
        changed. P11: it no longer commits - the unit of work in main.py owns the transaction and
        commits only when the request succeeded, so the idempotency key and the booking go together."""
        for row, reservation in self._loaded:
            row.status = reservation.status.value
        self._session.flush()

    def lock_special_request(self, reservation_id: str) -> SpecialRequestState | None:
        # FOR UPDATE: two edits of one booking at the same moment are compared one after the other,
        # each against what the other left - never both against the same old version.
        row = self._session.execute(text(
            "SELECT status, special_request, version FROM reservations WHERE id = :id FOR UPDATE"),
            {"id": reservation_id}).first()
        if row is None:
            return None
        return SpecialRequestState(ReservationStatus(row.status), row.special_request, dict(row.version))

    def write_special_request(self, reservation_id: str, request_text: str | None, version: dict[str, int]) -> None:
        self._session.execute(text(
            "UPDATE reservations SET special_request = :request, version = CAST(:version AS jsonb) WHERE id = :id"),
            {"request": request_text, "version": json.dumps(version), "id": reservation_id})

    def keep_clash(self, reservation_id: str, kept: SpecialRequestState, other_text: str | None,
                   other_version: dict[str, int]) -> None:
        # ON CONFLICT DO NOTHING: the tablet sending the same edit twice is still one clash.
        self._session.execute(text(
            "INSERT INTO clashes (reservation_id, kept_request, kept_version, other_request, other_version)"
            " VALUES (:id, :kept, CAST(:kept_version AS jsonb), :other, CAST(:other_version AS jsonb))"
            " ON CONFLICT DO NOTHING"),
            {"id": reservation_id, "kept": kept.text, "kept_version": json.dumps(kept.version),
             "other": other_text, "other_version": json.dumps(other_version)})

    @staticmethod
    def _confirmed(room: Room, stay: DateRange):
        # Reservations of this room that hold it - Pending or Confirmed (P12c) - and share a night with the stay.
        return select(ReservationRow.id).where(
            ReservationRow.room == room.number,
            ReservationRow.status.in_([status.value for status in HOLDS_THE_ROOM]),
            ReservationRow.check_in < stay.check_out, stay.check_in < ReservationRow.check_out)


class IdempotencyKeyRow(ReservationsTables):
    """One row of the idempotency_keys table in db/init.sql (P11)."""
    __tablename__ = "idempotency_keys"
    key: Mapped[str] = mapped_column(primary_key=True)
    request_hash: Mapped[str]
    reservation_id: Mapped[str | None]


class PostgresIdempotencyStore:
    """Keeps idempotency keys in PostgreSQL, on the SAME session as PostgresReservationStore - which
    is what puts the key and the booking in one transaction."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def claim(self, key: str, request_hash: str) -> KeyClaim:
        try:
            # A SAVEPOINT, as in PostgresReservationStore.save: a failed statement would otherwise
            # poison the whole transaction, and the SELECT below could not run.
            with self._session.begin_nested():
                self._session.add(IdempotencyKeyRow(key=key, request_hash=request_hash))
                self._session.flush()  # INSERT now: the primary key answers here
        except IntegrityError as error:
            if getattr(error.orig, "sqlstate", None) != UNIQUE_VIOLATION:
                raise  # anything else is a real fault, not a retry
            # Seen before. Rolling back to the savepoint has already forgotten the refused row.
            stored = self._session.execute(
                select(IdempotencyKeyRow.request_hash, IdempotencyKeyRow.reservation_id)
                .where(IdempotencyKeyRow.key == key)).one()
            return KeyClaim(False, stored.request_hash, stored.reservation_id)
        return KeyClaim(True)

    def complete(self, key: str, reservation_id: str) -> None:
        row = self._session.get(IdempotencyKeyRow, key)
        row.reservation_id = reservation_id
        self._session.flush()

    def release(self, key: str) -> None:
        row = self._session.get(IdempotencyKeyRow, key)
        if row is None:
            return
        self._session.delete(row)
        self._session.flush()

    def release_for(self, reservation_id: str) -> None:
        self._session.execute(delete(IdempotencyKeyRow).where(IdempotencyKeyRow.reservation_id == reservation_id))
