# The confirmation that was owed

Measured on the isolated stack (`docker compose -p hotel-exp`, app on port 5090), 2026-12-05.

## Step 1: P12b's app, killed after the commit

- P12b's app was started with `HOTEL_EMAIL_SECONDS=10`. Maya booked R7, 12-14 November: 201, R101.
  /stats right after: `notificationsAccepted 1, notificationsCompleted 0`, so the email was in the queue.
- The app was killed by its process id (`kill -9`), well inside the ten seconds. After the restart:
  R101 Confirmed (`GET /reservations/R101` 200, read from the replica), Maya 260.00 in the payments
  database, /stats all 0, and eleven seconds later still all 0. Neither log has a line about an email.
- Nothing anywhere recorded that an email was owed: the queue lived only in the app's memory.

## Step 2: the outbox

Measured on a freshly created stack (`down -v`, then `up -d --wait`), after the project folder moved.

- With the broker stopped, Maya's booking still answered 201 (R101). Note 9001 waited in the outbox
  (`sent = f`) and the emails table was empty. The app said once:
  `Email service: the broker did not answer - trying again every second.` and the same for the relay.
- `docker compose start broker`: `Relay: publishing again.`, `Email for R101 sent (note 9001).`
  Note 9001 is `sent = t`, and emails holds 9001 once.
- With `HOTEL_CRASH_BEFORE_MARK=1` Nora booked R7 for 20-22 November: 201, R102. The app stopped with
  `HOTEL_CRASH_BEFORE_MARK: note 9002 is published and not marked sent - stopping now.`, and 9002 was
  `sent = f`.
- Started normally: `Email for R102 sent (note 9002).` and then
  `Note 9002 again: already handled, no second email.` The stream has the note twice (`XLEN notes` is 3:
  9001, 9002, 9002), `XPENDING notes email` is 0, and the emails table holds 9001 and 9002 once each.
- Publish first, then mark: a crash can repeat a note, never lose it. The email service's table of
  handled notes is what makes the repeat harmless.
