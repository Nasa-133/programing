# Two databases, one booking (P12b)

Traced on my laptop: the hotel database and the payments database, both PostgreSQL 18 in Docker,
`max_prepared_transactions = 10` on db, the replica and payments.

## One after the other (Step 2, Part A)

Omar books R8 for the night of 24 December: booking R901 and a deposit of 120 EUR.

| Moment | Hotel database | Payments database |
|--------|----------------|-------------------|
| Both pieces of work done | R901 written, not committed | 120 taken from Omar, payment written, not committed |
| The hotel database commits | R901 committed: everybody can see it | still not committed |
| The app dies before the second COMMIT (`\q`) | R901 Confirmed | rolled back: `payments_for_r901 = 0`, Omar still has 500.00 |

A booking with no payment. Nothing anywhere records that the two belonged together, so nothing will
ever finish the second half. The only repair is by hand (`DELETE FROM reservations WHERE id = 'R901'`),
and only if somebody notices.

## Promises first (Step 2, Part B)

The same booking, R902, with `PREPARE TRANSACTION` instead of `COMMIT`.

| Moment | Hotel database | Payments database |
|--------|----------------|-------------------|
| Both prepared | booking-R902: `r902_visible = 0` | payment-R902: Omar still shows 500.00 |
| Both psql sessions closed | still in `pg_prepared_xacts` | still in `pg_prepared_xacts` |
| Decision written | decisions: R902 commit | - |
| COMMIT PREPARED on both | R902 Confirmed | 120.00 taken, Omar has 380.00; nothing left prepared |

The promises outlived the sessions that made them. Whoever comes back (a person, or a restarted
coordinator) can finish the job, because each side still holds its half.

## The app, as the coordinator (Step 3)

| Request | Answer | Hotel database | Payments database |
|---------|--------|----------------|-------------------|
| nora-r8 | 201 R101 in 65 ms | R101, decisions: commit | 240 taken, Nora 260.00 |
| ali-r7 (Ali has 100) | 402 DepositDeclined | nothing | nothing, Ali 100.00 |
| maya-r8, payments stopped | 503 NotBooked in 9 ms (connection refused) | nothing | - |
| maya-r8, payments started again | 201 R104 | R104, decisions: commit | 240 taken, Maya 260.00 |

`pg_prepared_xacts` was 0 on both afterwards. Ids R102 and R103 were used by the refused attempts and are
never handed out again: a sequence does not roll back.

## The coordinator killed between the phases (Step 5)

The app was started with `HOTEL_CRASH_BETWEEN_PHASES=1`, and Maya booked R7 for 12-14 November.

- **What was left:** the app's last line said "booking-R105 and payment-R105 are prepared and the decision
  is written". curl got an empty reply (exit 52). `pg_prepared_xacts` listed `booking-R105` on the hotel
  database and `payment-R105` on payments. Maya's balance still showed 260.00: the 240 was neither taken nor
  free.
- **Who waited, and on what:** the app was restarted normally and Omar booked R7 for 13-15 November. The
  pre-check saw no committed booking, so the app inserted. The exclusion constraint met Maya's promised row
  and waited. `pg_stat_activity` showed his INSERT with `wait_event = transactionid` and
  `pg_blocking_pids = {0}`: no process at all, a promise. No timeout ended it.
- **The locks nobody holds** (`pg_locks WHERE pid IS NULL`):
  - Hotel database (six locks): `reservations` AccessShare and RowExclusive, `reservations_pkey`,
    `reservations_no_overlap`, `reservation_ids`, and the transaction id.
  - Payments database (four locks): `accounts`, `accounts_pkey`, `payments` (RowExclusive), and the
    transaction id.
- **How it was finished:** the decisions table said `R105 | commit`, so the only correct finish was
  commit on both: `COMMIT PREPARED 'booking-R105'`, then `COMMIT PREPARED 'payment-R105'`. Omar's request
  answered **409 Unavailable after 15.6 s**. R7 is Maya's, she has 20.00, Omar 380.00, and nothing is
  left prepared.

| The decisions table says | On both databases | Why |
|---|---|---|
| commit | `COMMIT PREPARED` | The app decided before it died; a database may already have been told. |
| nothing for that reservation | `ROLLBACK PREPARED` | "commit" is always written first, so nobody was told to commit. |
| abort | `ROLLBACK PREPARED` | The app decided to undo it. |

To finish every leftover promise: list `SELECT gid FROM pg_prepared_xacts` on both databases, look each
reservation up in `decisions`, and finish it that way. Never finish the two halves in different directions.
