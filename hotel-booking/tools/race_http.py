# tools/race_http.py
"""Sends two POST /reservations for the same room and the same nights at the same moment, and
prints what each one got back and how many confirmed reservations the room ended up with.

  python tools/race_http.py                             both requests to http://localhost:5080
  python tools/race_http.py http://localhost:5081        Omar's request to the second instance
  HOTEL_URL=http://localhost:5090 python tools/race_http.py    Maya's (and Omar's) base URL

Start the app with HOTEL_SLOW_STEP=1 first. Without it the gap between the check and the save is
too small to land in reliably, and the race shows up only now and then.

Maya's request goes first and Omar's 500 ms later, so the two reach the gap together and leave it
in a known order. That is what makes the output the same on every run; it is not what makes the
bug possible. The bug is possible because checking and saving are two separate statements.

A warm-up request is sent before the two bookings: the very first request to a freshly started app
pays for connection pools and import work, which can cost more than Maya's head start.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.request

MAYA = {"guestName": "Maya", "guestEmail": "maya@example.com", "room": "R7",
        "checkIn": "2026-11-12", "checkOut": "2026-11-14"}
OMAR = {**MAYA, "guestName": "Omar", "guestEmail": "omar@example.com"}
REASONS = {201: "201 Created", 409: "409 Conflict", 400: "400 Bad Request"}


def book(base: str, body: dict) -> str:
    request = urllib.request.Request(f"{base}/reservations", method="POST",
                                     data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request) as response:
            return f"{REASONS.get(response.status, response.status)}   {response.read().decode()}"
    except urllib.error.HTTPError as error:
        return f"{REASONS.get(error.code, error.code)}  {error.read().decode()}"


def main() -> None:
    maya_base = os.getenv("HOTEL_URL", "http://localhost:5080")
    omar_base = sys.argv[1] if len(sys.argv) > 1 else maya_base
    answers: dict[str, str] = {}

    for base in {maya_base, omar_base}:  # see the note at the top
        with urllib.request.urlopen(f"{base}/stats") as warm_up:
            warm_up.read()

    print("Two bookings for R7, 2026-11-12 to 2026-11-14, sent at the same moment.")
    if omar_base != maya_base:
        print(f"Maya -> {maya_base}   Omar -> {omar_base}")
    print()

    maya_request = threading.Thread(target=lambda: answers.update(Maya=book(maya_base, MAYA)))
    omar_request = threading.Thread(target=lambda: answers.update(Omar=book(omar_base, OMAR)))
    maya_request.start()
    threading.Event().wait(0.5)  # Omar clicks a moment after Maya
    omar_request.start()
    maya_request.join()
    omar_request.join()

    print(f"Maya -> {answers['Maya']}")
    print(f"Omar -> {answers['Omar']}")
    print()
    accepted = sum(1 for answer in answers.values() if answer.startswith("201"))
    print(f"Confirmed reservations for R7 on 12-14 Nov: {accepted}")
    print("DOUBLE BOOKED: the room has two confirmed reservations for the same nights."
          if accepted > 1 else "CORRECT: one booking was accepted and one was refused.")


if __name__ == "__main__":
    main()
