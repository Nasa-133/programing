# What two-phase commit costs (P12b)

Measured with `python tools/commit_cost.py`: the same job (one row in each database) 200 times each
way, after 20 to warm up. Both databases ran in Docker Desktop on one laptop (macOS).

| Run | One after the other (median) | Two-phase commit (median) | Two-phase adds | 2PC 95th percentile |
|-----|------------------------------|---------------------------|----------------|---------------------|
| 1   | 2.0 ms                       | 3.4 ms                    | 1.4 ms         | 3.9 ms              |
| 2   | 2.0 ms                       | 3.4 ms                    | 1.4 ms         | 4.4 ms              |
| 3   | 2.0 ms                       | 3.4 ms                    | 1.4 ms         | 5.1 ms              |

**Why about 1.7 times as long:** one after the other writes to disk twice (two commits). Two-phase
commit writes five times: two PREPAREs, the decision row and two COMMIT PREPAREDs, and each write
waits for its own disk. (The course laptop measured 5.2 → 12.8 ms; a faster disk shrinks the gap, but
the count of writes stays five against two.)

**What the number does not show:** for the whole exchange the room and the guest's money are locked,
not just for a moment at the end. A coordinator that dies between the phases turns 3.4 ms into
"until somebody finishes it". In Step 5 that was 15.6 s for Omar. With the two databases in different
cities, every one of the five writes would also wait for the network.
