# A clash, reported

On R101 (Maya, R7, 12-14 November), on the isolated stack, 2026-12-05.

| Edit | Based on | Stored then | Answer |
|---|---|---|---|
| Maya's phone: late checkout | {} | {} | 200, version {"A":1} |
| Maya's phone: early check-in | {} | {"A":1} | 409 VersionStale: older |
| The tablet: extra bed | {"B":1} | {"A":1} | 409 EditClash: kept both |
| The tablet again: extra bed | {"B":1} | {"A":1} | 409 EditClash: still one clash row |

`GET /reservations/R101` still says `"specialRequest":"late checkout","version":{"A":1}`. The clashes
table holds one row for the front desk: kept "late checkout" {"A": 1}, other "extra bed" {"B": 1}.
The clash row survives its own 409 because the edit's unit of work commits whatever the answer
(`always_commit=True` in main.py); a refusal that wrote nothing has nothing to commit.

## The same two edits, decided by a clock instead - worked out, not observed

| Edit | Stamped | Kept by last-write-wins |
|---|---|---|
| Maya's late checkout, machine A | 10:00:00.04 (A's clock is right) | |
| The tablet's extra bed, machine B | 10:00:00.20 (B's clock runs 200 ms fast) | extra bed |

With a timestamp, the tablet's fast clock would have won, and the late checkout would have disappeared
without an error or a log line.
