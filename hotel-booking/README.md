# Hotel booking · P03–P12c

Python 3.11+ loyihasi: Rooms, Reservations, Payments va Notifications modullari.
P07 FastAPI orqali qidirish, bron qilish va bekor qilishni taqdim etadi;
bronlar PostgreSQL 18 da saqlanadi. P08 qidiruvni Redis 8 da keshlaydi, P09 bron
qoidasini PostgreSQL exclusion constraint bilan himoyalaydi, P10 tasdiq xatini
chegaralangan fon navbatiga (queue) o‘tkazadi. P11 bronni `Idempotency-Key` bilan
xavfsiz qayta yuboriladigan qiladi. P12 o‘qishlarni PostgreSQL replikasiga
yo‘naltiradi, bron qilgan mehmon esa 5 soniya davomida primary’dan o‘qiydi.
P12b har bir bronda alohida to‘lov bazasidan depozit (kechasiga 120 EUR) oladi va
ikkala bazani two-phase commit bilan birga commit qiladi. P12c pulni "karta kompaniyasi"ga
o‘tkazadi: bron endi saga (hold → charge → confirm), tasdiq xati outbox jadvali, relay va
broker (ikkinchi Redis) orqali yuboriladi, maxsus so‘rov (special request) esa version
vector bilan himoyalanadi.

## 1. Muhitni tayyorlash (birinchi marta)

Docker Desktop’ni oching. PyCharm’da `hotel-booking` papkasini loyiha sifatida
oching va pastdagi Terminal oynasiga o‘ting. Terminal shu papkada bo‘lsin.
Ko‘chirilgan eski `.venv` boshqa kompyuterga tegishli bo‘lishi mumkin, shuning
uchun yangi muhitdan foydalanamiz.

macOS/Linux:

```sh
python3 -m venv .venv-p07
source .venv-p07/bin/activate
python -m pip install -r requirements.txt
```

Windows PowerShell:

```powershell
python -m venv .venv-p07
.venv-p07\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

PyCharm interpreter sifatida loyiha ichidagi `.venv-p07/bin/python` ni tanlang
(Windows: `.venv-p07\Scripts\python.exe`). `main.py` Run konfiguratsiyasida
working directory — `hotel-booking`, script — `main.py`, parameters — bo‘sh.

## 2. PostgreSQL’ni yoqish

```sh
docker compose up -d --wait
docker compose ps
```

`db`, `replica` (5433-port, faqat o‘qish uchun nusxa), `payments` (5434-port, karta
kompaniyasi), `cache` (Redis) va `broker` (6380-port, diskka yozadigan ikkinchi Redis) servislari `healthy` bo‘lishi kerak. Birinchi ishga tushishda R7 va R8 yaratiladi.
P09 dan oldin yaratilgan bazani bir marta yangilang:
`docker compose exec -T db psql -U hotel -d hotel < db/p09-upgrade.sql`.
P11 dan oldingi bazaga `idempotency_keys` jadvalini qo‘shish:
`docker compose exec -T db psql -U hotel -d hotel < db/p11-upgrade.sql`.
P12 dan oldin yaratilgan bazada replika uchun slot kerak. Tartib muhim: avval faqat `db`,
keyin slot, keyin qolgan servislar:

```sh
docker compose up -d --wait db
docker compose exec -T db psql -U hotel -d hotel < db/p12-upgrade.sql
docker compose exec -T db psql -U hotel -d hotel < db/p12b-upgrade.sql
docker compose exec -T db psql -U hotel -d hotel < db/p12c-upgrade.sql
docker compose up -d --wait
docker compose exec -T payments psql -U hotel -d payments < db/p12c-payments-upgrade.sql
```

Barcha upgrade skriptlarini qayta ishlatish xavfsiz: borini o‘tkazib yuboradi.

P12b/P12c: `payments` bazasi (karta kompaniyasi) birinchi ishga tushishda `db/payments.sql`
dan yaratiladi. Unda Maya, Omar va Nora uchun 500 EUR, Ali uchun 100 EUR bo‘ladi. Pul tugasa
yoki karta yopilgan bo‘lsa, hisoblarni qayta tiklash:
`docker compose exec payments psql -U hotel -d payments -c "UPDATE accounts SET closed = false, balance = CASE guest_email WHEN 'ali@example.com' THEN 100 ELSE 500 END;"`
Oldingi bronlar mavjud bo‘lsa saqlanadi. PyCharm’dan bazaga ulanish uchun ham
shu servis ishlashi kerak; API serverini yoqish shart emas.

## 3. API va Swagger’ni ochish

Virtual muhit faollashtirilgan terminalda:

```sh
python main.py
```

Terminalni ochiq qoldiring. Brauzerda **http://localhost:5080/docs** ni oching.
http://localhost:5080 ham Swagger’ga yo‘naltiradi. API kontrakti:
http://localhost:5080/openapi.yaml.

Swagger UI JavaScript/CSS fayllarini CDN’dan yuklaydi, shuning uchun sahifani
birinchi ochishda internet kerak. Endpointlar lokal API va PostgreSQL bilan ishlaydi.

## 4. Swagger orqali ketma-ket sinash

1. **GET /rooms/availability** ni oching, kerak bo‘lsa **Try it out** bosing.
   `checkIn`: `2026-12-12`, `checkOut`: `2026-12-14`, `limit`: `20`;
   `after` ni bo‘sh qoldiring. **Execute** bosing. `200` javobida bo‘sh xonalar chiqadi.
2. **POST /reservations** ni oching. Request body’ga quyidagini kiriting va
   **Execute** bosing:

   ```json
   {
     "guestName": "Maya",
     "guestEmail": "maya@example.com",
     "room": "R7",
     "checkIn": "2026-12-12",
     "checkOut": "2026-12-14"
   }
   ```

   `201` javobidagi `id` ni nusxalang. ID doim R101 bo‘lmaydi: avvalgi bronlarga
   qarab o‘zgaradi. Agar `409 Unavailable` kelsa, shu sanalarda xona band;
   GET natijasidan bo‘sh xona tanlang yoki boshqa sanalar ishlating.
3. Xuddi shu POST’ni qayta yuboring: `409 Unavailable` keladi.
4. GET’ni o‘sha sanalar bilan takrorlang: band qilingan xona ro‘yxatda chiqmaydi.
5. **DELETE /reservations/{id}** ni oching. POST javobidan olgan `id` ni kiriting
   va **Execute** bosing. `204` — bron bekor qilindi, response body bo‘sh.
6. GET’ni takrorlang: xona yana bo‘sh. Shu ID’ni yana DELETE qilsangiz, `404 NotFound`.
7. Xato sanani sinash uchun POST’da `checkOut` ni `checkIn` bilan bir xil qiling:
   `400 InvalidDates` qaytadi.
8. P11: POST’da `Idempotency-Key` maydoniga masalan `k-7f3a` yozib bron qiling, so‘ng
   aynan shu so‘rovni yana yuboring: ikkinchi javob ham `201` va o‘sha `id` (yangi bron
   qilinmaydi). Shu kalit bilan boshqa xona yuborilsa — `422 IdempotencyKeyReused`.
9. P12: **GET /reservations/{id}** — bron sahifasi. Javobdagi `hotel-read-from`
   sarlavhasi qaysi baza javob berganini ko‘rsatadi: bron qilgandan keyin 5 soniya
   `primary`, keyin `replica`.
10. P12c: har bir bron kechasiga 120 EUR depozit oladi (2 kecha = 240), karta kompaniyasi
    `c-R<n>` so‘rov id’si bilan. Pul yetmasa `402 DepositDeclined` (bron `Cancelled`),
    karta kompaniyasi javob bermasa `503 DepositUnconfirmed`, xona depozit olinayotganda
    xizmatdan chiqsa `409 RoomWithdrawn` (pul qaytariladi).
11. P12c: **PUT /reservations/{id}/special-request** — body
    `{"specialRequest": "late checkout", "basedOn": {}}`. Javobda yangi `version`
    (`{"A": 1}`). Eski versiyaga asoslangan tahrir `409 VersionStale`, boshqa qurilmaning
    (masalan `{"B": 1}`) tahriri bilan to‘qnashsa `409 EditClash` (ikkalasi `clashes`
    jadvalida saqlanadi).

Har bir so‘rovdan keyin Swagger’dagi **Server response → Code / Response body**
bo‘limini tekshiring. **Schemas** bo‘limi so‘rov va javob formatlarini ko‘rsatadi.
Swagger’dan yuborilgan bronlar haqiqiy lokal bazada saqlanadi.

## 5. PostgreSQL’ni PyCharm’ga ulash

1. PostgreSQL ishlayotganiga ishonch hosil qiling: `docker compose ps`.
2. **View → Tool Windows → Database** oynasini oching.
3. **+ → Data Source → PostgreSQL** ni tanlang.
4. Quyidagi qiymatlarni kiriting:

   | Maydon | Qiymat |
   |---|---|
   | Name | Hotel local |
   | Host | `localhost` |
   | Port | `5432` |
   | Authentication | User & Password |
   | User | `hotel` |
   | Password | `hotel` |
   | Database | `hotel` |
   | Schema | `public` |
   | SSL | Disable (lokal Docker bazasi) |

   JDBC URL: `jdbc:postgresql://localhost:5432/hotel`.
   PostgreSQL URI: `postgresql://hotel:hotel@localhost:5432/hotel`.
   Bu qiymatlar `docker-compose.yml` dagi lokal o‘quv bazasiga tegishli.
5. **Download missing driver files** chiqsa bosing, keyin **Test Connection**.
   Ulanish muvaffaqiyatli bo‘lsa **Apply → OK** bosing.
6. `hotel → public → tables` ichidan `rooms` va `reservations` ni oching.
   Swagger’da bron qilganingizdan keyin jadvalni **Refresh** qiling.
7. Query Console’da quyidagilarni bajarib ko‘rishingiz mumkin:

   ```sql
   SELECT * FROM rooms ORDER BY number;
   SELECT id, guest_name, room, check_in, check_out, status
   FROM reservations ORDER BY id;
   ```

Database oynasi bo‘lmasa, PyCharm sozlamalarida **Database Tools and SQL**
plagini mavjud/yoqilganligini tekshiring. Imkoniyat versiya va litsenziyangizga
bog‘liq bo‘lishi mumkin.
[JetBrains ulanish qo‘llanmasi](https://www.jetbrains.com/help/pycharm/quick-start-with-database-functionality.html).

## 6. Keyingi safar ishga tushirish va to‘xtatish

macOS/Linux:

```sh
source .venv-p07/bin/activate
docker compose up -d --wait
python main.py
```

So‘ng http://localhost:5080/docs ni oching. To‘xtatish: API terminalida **Ctrl+C**,
keyin `docker compose down`. Ma’lumotlar volume’da saqlanadi.
`docker compose down -v` bazani o‘chiradi; odatiy to‘xtatishda `-v` ishlatmang.

## Ulanish ishlamasa

- **Connection refused**: Docker Desktop va `docker compose up -d --wait` ni tekshiring.
- **5432 port band**: macOS/Linux’da `export HOTEL_DB_PORT=55432`, PowerShell’da
  `$env:HOTEL_DB_PORT="55432"` o‘rnating. Xuddi shu terminaldan Compose va API’ni
  ishga tushiring. PyCharm database portini ham `55432` qiling. PyCharm Run orqali
  API ishga tushsa, uning environment variables qismiga `HOTEL_DB_PORT=55432` qo‘shing.
- **ModuleNotFoundError**: `.venv-p07` faolligini va `pip install -r requirements.txt`
  bajarilganini tekshiring; PyCharm interpreter’i ham shu muhit bo‘lsin.
- **Swagger bo‘sh sahifa**: internet/CDN ulanishini tekshiring va sahifani yangilang.
- **409 Unavailable**: xona oldingi bron bilan band. Boshqa sana/xona tanlang
  yoki kerakli bronni ID orqali bekor qiling.

To‘liq P07 HTTP misollari va restart sinovi: [API check](docs/api-check.md).

## Tekshirish

```sh
python -m unittest -v
lint-imports --no-cache
python main.py --demo
python main.py --race
```

54 test: 8 xulq testi (`test_booking_service.py`), 5 kontrakt testi, 29 API testi
(P07–P12 + 2 depozit, 1 tugallanmagan bron takrori va 4 special request testi),
3 outbox testi (`test_outbox.py`), 5 saga testi (`test_saga.py`) va 4 version vector testi
(`test_versions.py`). P12b’ning two-phase commit koordinatori va `test_commit.py` olib
tashlandi (ADR-008). 3 arxitektura kontrakti.
Testlar, demo va race uchun Docker talab qilinmaydi.
Demo hamda race list store ishlatadi; oddiy `python main.py` PostgreSQL va Redis ishlatadi.
`--race` endi "Only one guest has R7." deydi: list store lock ostida tekshiradi.
Demo va race depozitsiz `reserve()` (hold + confirm) ishlatadi; veb-ilova esa sagadan o‘tadi.
Email sender simulyatsiya, haqiqiy xabar jo‘natilmaydi: ilova terminalida
`Email for R101 sent (note 9001).` qatori chiqadi.

### O‘lchov va sinov vositalari (ilova ishlab turganda, ikkinchi terminalda)

| Buyruq | Nima qiladi |
|---|---|
| `python tools/measure.py` | 1000 ta qidiruv: o‘rtacha, p95 va GET /stats farqi (P08) |
| `HOTEL_SLOW_STEP=1 python main.py` + `python tools/race_http.py` | Ikki bir vaqtdagi bron: bitta 201, bitta 409 (P09) |
| `HOTEL_PORT=5081 python main.py` + `python tools/race_http.py http://localhost:5081` | Ikki instansiya bitta bazada (P09) |
| `python tools/burst.py` | 30 ta bron ketma-ket (P10 da navbatni o‘lchagan; P12c da navbat yo‘q, outbox bo‘shashini tekshiring) |
| `HOTEL_URL=http://localhost:5090 python tools/race_http.py` | Race’ni boshqa portdagi ilovaga yuborish |
| `python tools/commit_cost.py` | Ketma-ket commit va two-phase commit, 200 martadan (P12b) |
| `HOTEL_EMAIL_SECONDS=10 python main.py` | Sekin pochta serveri (P12c 1-qadam) |
| `HOTEL_CRASH_BEFORE_MARK=1 python main.py` | Relay xatni broker’ga yuborgach, `sent` belgilashdan oldin o‘ladi (P12c 2-qadam, [outbox-trace.md](docs/outbox-trace.md)) |
| `HOTEL_CRASH_AFTER_CHARGE=1 python main.py` | Karta kompaniyasi pulni olgach, saga yozib qo‘yishdan oldin o‘ladi (P12c 4-qadam, [saga-trace.md](docs/saga-trace.md)) |

Muhit o‘zgaruvchilari: `HOTEL_DB_PORT`, `HOTEL_REDIS_PORT`, `HOTEL_PORT`, `HOTEL_SLOW_STEP`,
`HOTEL_EMAIL_SECONDS`, `HOTEL_REPLICA_PORT` (standart 5433), `HOTEL_READ_YOUR_WRITES_SECONDS`
(standart 5), `HOTEL_PAYMENTS_PORT` (standart 5434), `HOTEL_BROKER_PORT` (standart 6380),
`HOTEL_CRASH_BEFORE_MARK`, `HOTEL_CRASH_AFTER_CHARGE`. P10 dagi `HOTEL_QUEUE_CAPACITY` va
`HOTEL_WORKERS` endi o‘qilmaydi.

Ilova bron o‘rtasida to‘xtasa, keyingi ishga tushishda u `saga_runs` dan tugallanmagan
bronlarni o‘zi davom ettiradi (`Recovery: R103 was room_reserved, now stuck.`). Odam
ko‘rishi kerak bo‘lganlar ("in-tray"):
`docker compose exec db psql -U hotel -d hotel -c "SELECT reservation_id, state, outcome, note FROM saga_runs WHERE state NOT IN ('done', 'compensated');"`
Yuborilmagan xatlar: `SELECT count(*) FROM outbox WHERE NOT sent;` (0 bo‘lishi kerak).

Replikani kuzatish (P12):

```sh
docker compose exec db psql -U hotel -d hotel -c "SELECT state, sync_state, pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn) AS bytes_behind FROM pg_stat_replication;"
docker compose exec replica psql -U hotel -d hotel -c "SELECT pg_wal_replay_pause();"    # replikani "ortda qoldirish"
docker compose exec replica psql -U hotel -d hotel -c "SELECT pg_wal_replay_resume();"   # qayta ulash
```

Ish tugaganda `docker compose down` bilan to‘xtating. Ma’lumot volume ichida
saqlanadi; `down -v` uni o‘chiradi.

## P08–P12c natijalari

| Bosqich | Nima qilindi | Hujjat |
|---|---|---|
| P08 | GET /stats, Redis cache-aside (TTL 30 s, versiya bilan invalidatsiya); 1000 qidiruv: 2000 → 2 DB so‘rovi | [cache-experiment.md](docs/cache-experiment.md), [ADR-002](docs/adr-002-cache-availability.md) |
| P09 | Double booking qayta hosil qilindi; lock, FOR UPDATE, optimistic va exclusion constraint solishtirildi; constraint saqlandi | [interleaving.md](docs/interleaving.md), [ADR-003](docs/adr-003-booking-concurrency.md) |
| P10 | Tasdiq xati chegaralangan navbatga o‘tdi: bron 1.02 s → ~10 ms; to‘rt hisoblagich; shutdown’da drain | [queue-trace.md](docs/queue-trace.md), [ADR-004](docs/adr-004-notification-concurrency.md) |
| P11 | `Idempotency-Key`: kalit va bron bitta tranzaksiyada; takror → o‘sha 201, boshqa so‘rov → 422; backoff + full jitter + deadline retry | [ADR-005](docs/adr-005-idempotent-booking.md), `hotel_booking/api_retry.py` |
| P12 | Streaming replika; lag: 1 bron ~1–2 ms, 200 000 qator 84–271 ms; `GET /reservations/{id}`; cookie bilan read-your-writes (5 s); replika to‘xtasa — primary | [replica-lag.md](docs/replica-lag.md), [ADR-006](docs/adr-006-read-replica.md) |
| P12b | To‘lov bazasi, kechasiga 120 EUR depozit; two-phase commit (PREPARE → decisions → COMMIT PREPARED); 2.0 → 3.4 ms; koordinator o‘lganda qo‘lda tugatish | [two-databases.md](docs/two-databases.md), [two-phase-cost.md](docs/two-phase-cost.md), [ADR-007](docs/adr-007-two-phase-commit.md) (ADR-008 bilan almashtirildi) |
| P12c | Xotiradagi navbat o‘ldirilganda xat yo‘qoldi; outbox + relay + broker (publish, keyin mark): broker to‘xtasa ham 201, takror xat — bitta email; bron saga sifatida (Pending, `c-R<n>`, `saga_runs`), ishga tushishda tiklash, rad etilgan refund → in-tray; version vector: 200 / VersionStale / EditClash | [outbox-trace.md](docs/outbox-trace.md), [saga-trace.md](docs/saga-trace.md), [clash-report.md](docs/clash-report.md), [ADR-008](docs/adr-008-sagas-and-one-database.md) |

## P07 natijalari

| Qism | Fayl |
|---|---|
| Yuklama taxmini | [capacity.md](docs/capacity.md), [L04 qaydlari](docs/l04-notes.md) |
| PostgreSQL 18 va boshlang‘ich jadvallar | `docker-compose.yml`, `db/init.sql` |
| Uchta endpoint va beshta xato nomi | [OpenAPI](docs/openapi.yaml), `hotel_booking/api.py` |
| PostgreSQL adapterlari | `rooms/internal.py`, `reservations/internal.py` |
| Har so‘rov uchun session va commit | `main.py` |
| HTTP testlar | `test_api.py`, `test_api_contract.py` |
| Amaliy tekshiruv | [api-check.md](docs/api-check.md) |
| Qarorlar va chegaralar | [P07 design notes](docs/design-notes.md#p07-design-notes) |

Quyidagi P05/P06 bo‘limlari oldingi bosqichlar tarixini saqlaydi.

## P05 · Bajarilgan vazifalar

| Qadam | Natija |
|---|---|
| 1. Stakeholder va S1–S6 | [O‘lchanadigan sifat ssenariylari](docs/quality-scenarios.md) |
| 2. Mehmonxona atamalari | [Words](docs/contexts.md#words) |
| 3. To‘rtta kontekst | [Four contexts](docs/contexts.md#four-contexts) |
| 4. Bir so‘zning turli ma’nolari | [Same word, different meaning](docs/contexts.md#same-word-different-meaning) |
| 5. Sakkizta qoida egasi | [Rule owners](docs/contexts.md#rule-owners) |
| 6. Kontekst xaritasi | `docs/diagrams.drawio` → **Context map** |
| 7. Chegaradan o‘tuvchi ma’lumotlar | [Between contexts](docs/contexts.md#between-contexts) |
| 8. Tekshirish va topshirish | Ushbu papka va quyidagi P06 natijalari |

## P06 · Bajarilgan vazifalar

| Qadam | Natija |
|---|---|
| 1. Boshlang‘ich holat | P04: 8 ta test, 9 qator demo, ikki bronli race tekshirildi |
| 2. Modul papkalari | Rooms, Reservations, Payments, Notifications |
| 3. Rooms va Notifications | RoomCatalog va mustaqil Confirmation xabari |
| 4. Reservations va Payments | BookingService, store, PaymentService va SimulatedPaymentService |
| 5. Wiring | `main.py` katalog, store va senderni tanlaydi |
| 6. Arxitektura tekshiruvlari | `pyproject.toml`: 3 ta kontrakt |
| 7. Ataylab buzib ko‘rish | Taqiqlangan import tekshiruvni yiqitdi; import olib tashlandi |
| 8. Yakuniy tekshiruv va qaror | 8 ta test; o‘sha demo va race; ADR-001; **Modules** diagrammasi |

Tekshiruv dalillari va 7-qadamni takrorlash tartibi:
[P06 design notes](docs/design-notes.md#p06-design-notes).

## Kutilgan demo

```text
Free rooms 12-14 Nov: R7, R8
Maya books R7 12-14 Nov: Accepted R101
Omar books R7 13-15 Nov: Unavailable
Nora books R7 14-16 Nov: Accepted R102
Omar books R8 15-15 Nov: InvalidDates
Free rooms 12-14 Nov: R8
Maya cancels R101: True
Free rooms 12-14 Nov: R7, R8
Confirmation emails sent: 2
```

P09 dan boshlab `--race` R7 uchun bitta bronni qabul qiladi va "Only one guest has R7."
deydi (P06 da u ataylab `Double booking!` ko‘rsatardi).

## Manbalar qanday birlashtirildi

| Manba | Yakuniy loyihadagi o‘rni |
|---|---|
| `p03/hotel-booking/docs/` | R1–R5, dastlabki design notes va **Use cases** sahifasi saqlandi |
| `p04/` | 8 ta test va demo/race xulqi boshlang‘ich mezon sifatida olindi |
| `p04/docs/` | P05 kontekst va sifat hujjatlari to‘ldirildi, **Context map** qo‘shildi |
| `p06/` | To‘rtta modul kodi, 8 ta moslashtirilgan test va ADR asos qilib olindi |

P03 faylida R6 yo‘q edi; u P04 kodi va testlarida mavjud confirmation qoidasidan
tiklandi. P03 design notes matni boshida saqlandi, keyin P04/P06 bo‘limlari
qo‘shildi. Eski `Step2` testlari P03 dagi `EmailSender` va konkret
`ReservationStore` nomlarini ishlatadi; yakuniy test to‘plami ularning o‘rnini
bosgan P04/P06 dagi 8 ta testdan iborat.
