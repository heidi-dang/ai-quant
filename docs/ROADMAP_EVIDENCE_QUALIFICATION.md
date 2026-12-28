# Roadmap register and G11 evidence verification

## Scope

Independent read-only verification of the committed G11 synthetic local paper measurement receipt and the status register at baseline `ffbde4ca1ea6fe2417c1ebf519fa9cb78557ea4e`. This is evidence validation, not a new financial, security, live-account or concurrency execution qualification. No external data, network access, credentials, orders, database changes or service changes were used.

## Register reconciliation

All 144 roadmap identifiers have exactly one register row, in original order. The original roadmap contains the complete WP01–WP96 and G01–G48 sequences with no duplicate or missing identifiers.

| Category | Accepted | Partial | Pending | Conditional | Total |
| --- | ---: | ---: | ---: | ---: | ---: |
| Work packages | 1 | 40 | 52 | 3 | 96 |
| Release gates | 1 | 29 | 16 | 2 | 48 |

WP35 and G11 are the only accepted entries. Each explicitly names the synthetic paper scope and the same short source identity, which resolves through the linked receipt to full Git commit `8a0a5b1465ef7b02c2d891e9a33649aa1193b90c`. This commit was present in local Git history and verified as an ancestor of the review baseline. SHA-256 hashes of all nine migration files matched both the historical candidate Git blobs and current repository bytes. The two entries share one measurement; they are not two independent runs. Work-package acceptance and gate acceptance use different denominators, cannot be combined into an overall project-completion percentage, and do not qualify full product release.

## Independent receipt and raw evidence checks

The committed receipt has a strict field inventory, scope, candidate identity, version and time bounds, exact integer counts, lower-case SHA-256 digests, six schedule and observed lock categories, and eight distinct lane identities. The validator verifies the strict-snapshot distributions, consistent rounded throughput, exact F11 both-order results, stale transaction isolation outcomes, and zero recorded overspend, duplicate effects or oracle mismatches. It rejects malformed JSON, duplicate keys, nonfinite or out-of-range numbers, inconsistent totals, changed migration hashes, mismatching raw lane digests, and malformed case records even when their bytes are rehashed.

The original retained local evidence was located independently by matching its lane-hash inventory. All eight files contained 1,250 case records, for 10,000 total unique indices and fingerprints. The validator checked each lane's SHA-256, independently regenerated the complete seeded case sequence (seed 20261228), and independently reconstructed expected per-case outcomes and exact balances from the strict-snapshot lock ordering. All 10,000 records matched the independent outcome and balance oracle and all 20,000 replay checks were accounted for once. Distribution totals matched the committed receipt:

| Schedule | Cases |
| --- | ---: |
| ABR | 1,629 |
| ARB | 1,652 |
| BAR | 1,672 |
| BRA | 1,706 |
| RAB | 1,683 |
| RBA | 1,658 |
| **Total** | **10,000** |

The first observed lock pair is the schedule's first two actions. Strict snapshot admitted one reservation in 6,659 cases and none in 3,341 cases; no case is counted again for its duplicate replay. The retained F11 and isolation files matched committed summaries, and the original stop log recorded server shutdown. The historical run reported 93.810 seconds at 106.598 cases/s, PostgreSQL 16.16, psycopg 3.3.11 and Python 3.12.3. Those timings are the historical measured result, not a speed measurement of this review.

## Reproduction and observed tests

```sh
PYTHONPATH=src python3 -m unittest tests.test_roadmap_evidence -v
# The raw lane files are retained locally, not committed; select the authorized original evidence directory.
AI_QUANT_G11_EVIDENCE_DIR=/path/to/original/local/fixture \
  PYTHONPATH=src python3 -m unittest tests.test_roadmap_evidence -v
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 -m compileall -q src tests
git diff --check
```

On Python 3.12.3, all five review methods passed with the original local lane artifacts present (0.304 seconds). Full ordinary discovery found 399 tests, 308 passing and 91 skipped (existing opt-in fixtures and the new optional raw-lane check), in 2.679 seconds. Compilation and whitespace checks passed. The historical-source comparison is explicitly skipped when the historical commit object is missing in a shallow checkout; the current migration bytes are still checked before that skip. On this local full-history checkout, the historical comparison passed.

## Qualification limits

The raw artifacts are not committed; ordinary CI cannot independently recover them from hashes alone. The receipt and its artifacts demonstrate consistent recorded evidence, not a signed provenance chain, independent authentication of the evidence creator, or a re-execution of the actual database workload during this review. Future acceptances need their own qualified receipt types and corresponding independent checks; the tests intentionally do not silently accept unrelated newly marked rows. Full adversarial catalogue, real-market data rights, demo/live readiness and integrated-release acceptance remain unqualified. LIVE_TRADING_ENABLED=false; RELEASE_QUALIFIED=false.
