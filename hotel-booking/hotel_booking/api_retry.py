"""P11 Step 6: retrying without making the problem worse.

  backoff   wait longer after each failure - 100 ms, 200, 400 ... up to a 3200 ms ceiling
  jitter    wait a RANDOM time between 0 and that ceiling (full jitter), so clients that failed
            together do not come back together and re-create the overload that caused the failure
  deadline  stop when the next wait would end past the moment the caller stops waiting

The deadline is measured on a clock started before the first attempt, so it counts the attempts
as well as the waits: an attempt that takes 5 s to fail uses 5 s of a 10 s deadline.

Retry only what might succeed next time - a timeout, a refused connection, a 503 - never a 400 or
a 422: is_retryable decides, and by default every exception is.
"""
from __future__ import annotations

import random
import time
from typing import Callable, TypeVar

BASE_MS = 100
CEILING_MS = 3200

T = TypeVar("T")


def with_backoff(operation: Callable[[], T], deadline_ms: int,
                 wait: Callable[[int], int] | None = None,
                 sleep: Callable[[int], None] | None = None,
                 now: Callable[[], float] | None = None,
                 is_retryable: Callable[[Exception], bool] = lambda error: True) -> T:
    """Runs operation until it returns without raising, or until the deadline.

    The last failure is re-raised: a caller that has run out of budget is told why, not given a
    silent None. wait picks the pause for a ceiling, sleep takes it and now reads the clock in
    milliseconds; a test passes its own to count them.
    """
    wait = wait or (lambda ceiling: random.randint(0, ceiling))  # full jitter
    sleep = sleep or (lambda ms: time.sleep(ms / 1000))
    now = now or (lambda: time.monotonic() * 1000)  # monotonic: it never jumps back

    start = now()
    ceiling = BASE_MS
    while True:
        try:
            return operation()
        except Exception as error:
            if not is_retryable(error):
                raise
            pause = wait(ceiling)
            # Ask BEFORE waiting: a wait that ends past the deadline is time spent on an answer
            # nobody will read. The clock has also run during the attempt itself.
            if now() - start + pause > deadline_ms:
                raise
            sleep(pause)
            ceiling = min(ceiling * 2, CEILING_MS)  # doubled up to the cap, never a power that overflows
