# Local resource containment qualification

WP69 and G29 require evidence that research cannot starve critical workers.
The existing logical resource budget models admission and priority reserves.
This fixture checks a smaller, complementary Linux process boundary using
actual kernel limits and a fixed, inert child workload.

Run from the repository root:

```bash
python3 -I scripts/check_resource_containment.py
PYTHONPATH=src python3 -m unittest tests.test_resource_containment -v
```

The four cases execute sequentially. Each child sets a 64 MiB virtual
address-space ceiling, a one-second soft and two-second hard CPU limit,
and disables core files. A successful start marker is emitted only after
the limits have been applied. A normal arithmetic job must finish, a double-
limit allocation must be refused, a CPU-bound job must exit on SIGXCPU,
and a deliberately sleeping child must be stopped at its bounded wall
deadline. The parent observes each exit and reaps the child. An independent
arithmetic check in the parent verifies its result during the child lifetime.
The report includes exact exit codes, elapsed time, check count and maximum
observed parent computation duration. Unknown workloads are rejected.

The fixture does not accept arbitrary commands, access external services,
run models, change existing processes, or grant financial authority. It
does not measure actual ledger/reconciliation latency, prove system-wide
memory or disk isolation, demonstrate sustained retraining saturation, or
qualify a production worker. I39, F35, F76, F77 and G29 remain partial.

## Measured local fixture

A 29 December 2026 run on a resource-constrained Linux development host
completed all four cases, with the child start marker present and the child
reaped in every case.

| Case | Outcome | Exit code | Elapsed seconds | Parent checks |
| --- | --- | ---: | ---: | ---: |
| Normal | Exact arithmetic completed | 0 | 0.041093 | 3 |
| Memory | Oversized allocation refused | 0 | 0.041023 | 3 |
| CPU | Kernel SIGXCPU | -24 | 1.126951 | 57 |
| Wall | Parent SIGTERM at deadline | -15 | 0.351625 | 19 |

All 82 parent arithmetic checks matched their independent expected result.
The maximum observed computation duration was 0.081 ms; this is not a
scheduler-delay or service-latency measurement. The private JSON receipt
SHA-256 was
`965daa23708eab6fc13ea4ed66254aa66b6a949515495a93fc107c811390b2ae`.
Timings are observations for this host and workload, not a performance SLA.
