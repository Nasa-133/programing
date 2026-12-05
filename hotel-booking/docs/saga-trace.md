# The booking as a saga

Measured on the isolated stack (`docker compose -p hotel-exp`, app on port 5090), freshly created, 2026-12-05.

## Step 3: hold, charge, confirm

| Booking | What happened | saga_runs | Card company |
|---|---|---|---|
| R101, Maya, R7, 12-14 Nov | 201 | done, Booked | c-R101 charge 240.00 |
| R102, Ali, R7, 25-27 Nov | 402 DepositDeclined: 100 on his card | compensated, DepositDeclined | c-R102 declined 0.00 |

Ali's reservation is Cancelled, written in the same transaction as the decision - the room did not wait.
Balances afterwards: Maya 260.00, Ali 100.00.

## Step 4: a later step refused

- Nora booked R8, 20-22 November, with `HOTEL_CRASH_AFTER_CHARGE=1`. The card company took 240 under
  c-R103 and the app died: curl got no answer at all, the run stayed at room_reserved, R103 Pending.
- While the app was down, R103 held R8: the overlapping `INSERT` of R999 (R8, 21-23 November) typed in
  psql was refused by `reservations_no_overlap`.
- R8 out of service (`UPDATE rooms SET in_service = false`), Nora's card closed
  (`UPDATE accounts SET closed = true`), app started: its first line was
  `Recovery: R103 was room_reserved, now stuck.` The charge was asked again under c-R103 and answered from
  the card company's record - c-R103 is still one row. R103 is Cancelled; the refund r-R103 was refused
  because the card is closed. Nora has 260.00.
- The in-tray lists only R103: `stuck | RoomWithdrawn | refund r-R103 refused: the card is closed`.
  Nora is owed 240, and a person has to pay it some other way.
- The same crash with Maya's open card (R104, R8 12-14 November, R8 taken out of service while the app
  was down): `Recovery: R104 was room_reserved, now compensated.` The card company has c-R104 charge
  240.00 and r-R104 refund 240.00; Maya is back at 260.00.

## One more: the card company does not answer

Not in the course's steps; tried because no test reaches it.

- With the payments service stopped, Omar booked R7, 20-22 November: after the 2 s connect timeout,
  503 DepositUnconfirmed. R105 is Cancelled at once (the room is free again), and the run waits at
  compensating, outcome DepositUnconfirmed.
- Payments started, app restarted: `Recovery: R105 was compensating, now compensated.` The card company
  never got the charge, so the refund voided it: `c-R105 void 0.00`. Omar still has 500.00, and a
  charge c-R105 arriving late would now be answered Declined.

## The checks at the end

- `SELECT count(*) FROM outbox WHERE NOT sent` is 0, and every note is in emails once.
- The in-tray holds only R103, left stuck on purpose.
- Every balance is 500 minus its charges plus its refunds: Maya 260.00, Nora 260.00, Omar 500.00
  (Ali 100.00, declined).
