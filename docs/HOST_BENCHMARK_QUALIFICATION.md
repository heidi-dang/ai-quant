# Bounded synthetic host benchmark (WP62 / G21)

**G21 and G29 remain unqualified.** These observations are microbenchmarks of
existing synthetic research computations, not measurements of real ingress,
live data latency, order handling, authoritative risk admission, cached MCP,
screen completion, production throughput, or coordinated workload saturation.

## Reproduce

The standard-library harness imports the real project implementation; all
input is invented and deterministic. It uses a monotonic nanosecond
clock, no external network, no services, no existing database and no global
install. SQLite uses a new mode-0700 temporary fixture directory only;
the actual store retains its own path/permission constraints and closes
before temporary-directory cleanup. The current process environment may run
other independent work; no system tuning, CPU pinning or cache flushing.

```bash
umask 077
receipt=$(mktemp -d /tmp/ai-quant-benchmark-receipt.XXXXXXXX)
python3 scripts/check_host_benchmark.py --cold 50 --warm 100 > "$receipt/measurement.json"
sha256sum "$receipt/measurement.json"
PYTHONPATH=src python3 -m unittest tests.test_host_benchmark -v
```

Use 1–100 samples per phase, with bounded workload sizes. "Cold" means
fresh in-process fixture construction, operation and teardown timed together;
it does **not** mean cold process, OS page cache, CPU cache, storage cache or
fresh host boot. "Warm" excludes fixture construction and teardown, after
one untimed warmup, and measures the operation on the prepared fixture.
Rate-window accounting state is newly constructed per operation even when
its immutable policy is reused. SQLite warm operations use distinct jobs in
one growing private database, 101 jobs including the warmup, not duplicate
idempotent replay or cached result retrieval.

An independent closed-form or tabulated oracle is checked before and after
each group and against every timed result, outside the measurement interval
(except ordinary calculation/receipt formation in the implementation).
Any mismatch raises an error; there is no success receipt on a failed case.
Quantiles use nearest rank, calculated over raw integer nanosecond samples;
the JSON holds every sample, sample counts, min/max, p50/p95/p99, exact Git
commit, host metadata and elapsed duration. Times below are milliseconds,
rounded only for display. At 50 cold samples p99 is the maximum; these
observations do not justify a population-tail estimate.

## Workloads and verified oracle

- **Causal indicators:** 32 closed ten-second bars, 98 synthetic trades
  (including initial and closing witnesses), fast 2 and slow 3. The
  increasing prices 10, 12, …, 72 give latest close 72, fast SMA 71,
  slow SMA and EMA 70, mean true range and base volume 3, relative range
  0.041666666667 and relative SMA spread 0.014285714286. The final witness
  price 999 does not enter the feature history.
- **Depth cost:** 16 ordered ask levels from 10.01 to 10.16 with unit size,
  one bid, then a bid-size delta. Hypothetical eight-unit cost is 80.36,
  100-bps fees 0.8036, total 81.1636, and 18.8364 remaining from 100.
  Eight slices; no real order or fill.
- **Shared rate budget:** 56 public unit-weight requests across two accounts
  sharing venue/IP, 48 grants and eight reserve denials; 20 reconcile
  requests, 16 grants and four capacity denials. Synthetic throttle
  blocks health until tick 1001, then normal admission resumes. No request
  was dispatched, no provider-specific rates or actual 429 observed.
- **SQLite research journal:** one distinct synthetic job submitted,
  claimed and completed, then read with exactly two events, fence 1,
  immutable logical artifact digest and identical completed/read state
  digest. No real research process, external artifact or account state.

## Actual host result

Measured 2026-12-28 UTC on the ASUS Linux x86_64 host, Intel Core i7-8750H
2.20 GHz, 12 logical CPUs, kernel 7.0.0-56-generic, CPython 3.12.3, SQLite
3.45.1. Total memory 16,217,304 KiB; available 13,910,536 KiB before and
13,900,216 KiB after. Swap total/free 4,194,300 KiB, unchanged.
Observed host load averages before (1/5/15 min) 0.172/0.411/0.610 and after
0.239/0.421/0.612. Process high-water RSS 25,204 KiB after the run.
These are host observations, not controlled exclusive resource usage.

Exact source candidate containing benchmark:
`1ae219b7aa12c8ecf9f88f66824e4f518642e419`, based on
`fce07aba096100cd218c5e36068c96e85ffa7b2b`.
All 600 timed samples met their respective independent oracles.
Elapsed 5.036 seconds including setup, untimed validation and reporting
preparation. Private JSON SHA-256:
`238f66cba68b9975afcc14930c7ac79f4b737880e2bcedf5ecb0c811f2515a06`.

| Workload | Phase / n | P50 ms | P95 ms | P99 ms | Max ms |
|---|---:|---:|---:|---:|---:|
| Causal indicator | Cold 50 | 3.116 | 3.180 | 3.501 | 3.501 |
| Causal indicator | Warm 100 | 1.187 | 1.243 | 1.277 | 1.295 |
| Book depth | Cold 50 | 0.951 | 1.025 | 1.056 | 1.056 |
| Book depth | Warm 100 | 0.401 | 0.459 | 0.469 | 0.608 |
| Shared rate window | Cold 50 | 0.311 | 0.320 | 0.337 | 0.337 |
| Shared rate window | Warm 100 | 0.299 | 0.308 | 0.319 | 0.321 |
| SQLite research journal | Cold 50 | 36.932 | 45.964 | 48.645 | 48.645 |
| SQLite research journal | Warm 100 | 25.792 | 30.061 | 32.313 | 37.430 |

A separate preliminary 20-cold/100-warm run also met all oracles. Three
dedicated harness tests passed, including invalid sample counts, falsified
oracle rejection, nearest-rank computation and execution of each real path.

## Remaining qualification

All observed P95 microbenchmarks are numerically below 100 ms, but they
are not the G21 end-to-end internal/risk path. The original gate still requires
selected actual initial workload, P95 internal/risk <=100 ms, cached local
MCP <=500 ms, screen <=60 s, P99 and saturation, with external latency
separately excluded. G29 also needs explicit workload shedding and ingress
resource limits. Run integrated causal ingress → independent risk →
transactional admission workloads, authorized local MCP/screen benchmarks,
bounded producer/consumer saturation tests, and repeat under representative
controlled and concurrent host loads before marking either gate qualified.
No external account activity or network probes occurred.
