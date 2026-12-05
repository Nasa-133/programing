"""P12c Step 5: version vectors on the guest's special request - one counter per machine.

The front desk's tablet keeps its own copy of a booking while the Wi-Fi is down and counts its own
changes as machine B; this app counts its changes as machine A. Every edit says which version it was
based on, and the two are compared counter by counter - never by a clock.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from hotel_booking.reservations.domain import ReservationStatus

MACHINE = "A"  # this app instance's own counter: only A counts A's changes


class Comparison(Enum):
    SAME = "same"    # the edit saw exactly what is stored
    OLDER = "older"  # the edit missed a change that is stored: refuse it
    NEWER = "newer"  # the edit saw everything stored, and more
    CLASH = "clash"  # each side has a change the other never saw: keep both


def compare(based_on: dict[str, int], stored: dict[str, int]) -> Comparison:
    """Counter by counter; a machine missing from one side counts as 0 there."""
    machines = set(based_on) | set(stored)
    pairs = [(based_on.get(machine, 0), stored.get(machine, 0)) for machine in machines]
    if all(mine == theirs for mine, theirs in pairs):
        return Comparison.SAME
    if all(mine <= theirs for mine, theirs in pairs):
        return Comparison.OLDER
    if all(mine >= theirs for mine, theirs in pairs):
        return Comparison.NEWER
    return Comparison.CLASH


def advance(based_on: dict[str, int], stored: dict[str, int], machine: str = MACHINE) -> dict[str, int]:
    """The version after this machine accepts an edit: every change either side has seen, plus one."""
    merged = {name: max(based_on.get(name, 0), stored.get(name, 0)) for name in set(based_on) | set(stored)}
    merged[machine] = merged.get(machine, 0) + 1
    return dict(sorted(merged.items()))


@dataclass(frozen=True)
class SpecialRequestState:
    """What the store holds for one reservation, read under a lock."""
    status: ReservationStatus
    text: str | None
    version: dict[str, int]


@dataclass(frozen=True)
class SpecialRequestEdit:
    """What happened to one edit: Applied, Stale, Clash, Ahead or NotFound."""
    outcome: str
    text: str | None = None
    version: dict[str, int] | None = None
