"""P11: idempotency keys, so a booking that is sent twice is made once.

A client makes one key when the guest taps Book and sends it unchanged on every attempt at that
booking. The key is claimed in the SAME transaction as the booking, so either both exist or neither.
"""
from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass
from typing import Protocol


def hash_request(guest_name: str, guest_email: str, room: str, check_in: str, check_out: str) -> str:
    """md5 of guestName|guestEmail|room|checkIn|checkOut, in that order.

    Nothing that changes between attempts (a timestamp, an attempt counter) may be part of it, or
    every retry would look like a different request. md5 catches client mistakes; it is not security.
    """
    text = "|".join((guest_name, guest_email, room, check_in, check_out))
    return hashlib.md5(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class KeyClaim:
    """What the server found when it tried to claim a key.

      claimed = True     nobody had used this key: this is a new request, so do the work
      claimed = False    the key is already there, with the hash and the answer stored under it
    """
    claimed: bool
    stored_hash: str | None = None
    stored_reservation_id: str | None = None


class IdempotencyStore(Protocol):
    """The store of idempotency keys.

    It lives in the Reservations module, next to the reservations, because the key and the booking
    must be written in the same transaction, and two modules holding two connections cannot promise that.
    """

    def claim(self, key: str, request_hash: str) -> KeyClaim:
        """Try to claim the key. In PostgreSQL the key is the primary key, so a second claim collides
        in the database - and a SIMULTANEOUS second claim waits for the first transaction to end."""
        ...

    def complete(self, key: str, reservation_id: str) -> None:
        """The booking succeeded: record which reservation this key produced."""
        ...

    def release(self, key: str) -> None:
        """The booking was refused, so the key must not stay behind: a later attempt has to be free
        to try again. A rolled-back transaction also undoes the claim; this is the orderly case."""
        ...

    def release_for(self, reservation_id: str) -> None:
        """P12c: the saga decided "not booked" for this reservation, after its key was completed. The
        key is freed in that same transaction, so a later attempt with it books afresh."""
        ...


class InMemoryIdempotencyStore:
    """Keeps idempotency keys in a dictionary, as InMemoryReservationStore keeps reservations in a
    list. The tests use it; the real app uses PostgresIdempotencyStore."""

    def __init__(self) -> None:
        # key -> (request hash, reservation id once the booking is made)
        self._keys: dict[str, tuple[str, str | None]] = {}
        # Checking and adding under one lock is this store's version of the primary key.
        self._lock = threading.Lock()

    def claim(self, key: str, request_hash: str) -> KeyClaim:
        with self._lock:
            if key in self._keys:
                stored_hash, stored_reservation_id = self._keys[key]
                return KeyClaim(False, stored_hash, stored_reservation_id)
            self._keys[key] = (request_hash, None)
            return KeyClaim(True)

    def complete(self, key: str, reservation_id: str) -> None:
        with self._lock:
            self._keys[key] = (self._keys[key][0], reservation_id)

    def release(self, key: str) -> None:
        with self._lock:
            self._keys.pop(key, None)

    def release_for(self, reservation_id: str) -> None:
        with self._lock:
            for key in [key for key, (_, stored) in self._keys.items() if stored == reservation_id]:
                del self._keys[key]
