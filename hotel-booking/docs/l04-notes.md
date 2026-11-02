# L04 notes (reconstructed for P07)

Peak: 3.33 searches per second, or 200 per minute (S1).

The original L04 answers were not present in the supplied P06 project. These
notes reconstruct the three topics from the P07 assumptions; they are estimates,
not measurements or a claim that the original L04 exercise was available.

1. Load: 1,440 visitors/day × 20 searches ÷ 86,400 seconds × 10 peak factor.
2. A search reaches the HTTP endpoint, then BookingService, then the reservation
   store once per room. For 40 rooms the estimate is 133 overlap queries/second.
3. Two app processes need a shared durable database. Separate in-memory lists
   disagree and disappear on restart. PostgreSQL shares state, but checking and
   inserting still need concurrency protection in P09.
