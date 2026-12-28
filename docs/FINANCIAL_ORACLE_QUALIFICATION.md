# Independent synthetic financial oracle verification

## Scope

Review baseline `e49462c7c8241dd7f6e2e8379ce4f55c76ac30a2`; Python 3.12.3. Independent numerical validation of existing synthetic valuation, directed currency conversion, portfolio exposure and FIFO disposal accounting, plus read-only verification of the recorded G11 requalification and G17 recovery receipts. No external market data, network access, credentials, orders, financial decisions, operational service or database changes were used.

## Arithmetic measurements

Three deterministic independent Fraction/integer oracles evaluated 1,100 generated numerical scenarios using low ambient decimal precision and trapped rounding/inexact arithmetic. All cases passed; no discrepancy or red regression was found.

| Scenario | Seed | Cases | Checked results |
| --- | ---: | ---: | --- |
| Valuation and FX | 20270103 | 400 | Lower quote assets with haircuts, upper quote notional, direct AUD and both FX directions, reciprocal interval inversion, asset and FX haircuts, separately rounded upper liabilities, safe directional 8-place rounding without intermediate quote rounding. |
| Portfolio exposure | 20270104 | 350 | Independently reconstructed graph components by breadth-first traversal, linked symbols/groups across venues, max(acquisition principal, upper mark), gross and net long notional, aggregate and correlation-bucket planned loss, cash/commitment and mandate/hard-cap veto reasons. |
| FIFO disposal | 20270105 | 350 | Two fractional acquisition lots and two disposals per case, exact cumulative proportional floor allocations at 16-place AUD precision, chronological FIFO matches, partial and total exhaustion, duplicate disposal receipt, negative or positive realized P&L, independent quantity/principal/acquisition-fee residual conservation. |
| **Total** | | **1,100** | **1,100 passed** |

The valuation oracle computes each direction using exact rational arithmetic and asserts conservative floor/ceiling bounds. The portfolio oracle uses graph traversal rather than the implementation's union-find and verifies each reason set independently. The FIFO oracle independently computes total cumulative allocations and their differences, and checks each receipt/match plus remaining separately conserved inventory, paid fees and principal. No inferred profit probability, live signal or strategy decision is evaluated.

## Requalification receipt verification

Both the historical G11 receipt and the Sprint 07 rerun were validated using the established roadmap receipt validator. The rerun and G17 identify the same full source candidate `acaf301f995e123b553a4fedd05e555bfe897c99`. That Git object exists locally and is an ancestor of the review baseline. All eleven migration hashes match both the candidate's historical Git blobs and current migration bytes.

The rerun's actual retained eight lane artifacts were located and independently validated: 10,000 unique seeded cases, 20,000 checked replays, 6,659 cases with one accepted reservation and 3,341 with none; all case identities, schedule distributions, outcomes/balances and file hashes match. The original and rerun lane hashes are identical because the same fixed workload was repeated. Do not represent them as 20,000 distinct input scenarios. The historical rerun reports 94.309 seconds at 106.035 cases/s; the original exact F11 and transaction-isolation evidence also matches the retained files. This review did not execute a new database contention workload.

The G17 receipt's retained original 203,100-byte archive SHA-256 matched, as did source and restored manifests for all eighteen relation counts and digests, exact balances, cutoff and migration hashes. Restore timings and RPO fields match the retained manifest. Source and restore shutdown logs were verified and neither private fixture had a remaining postmaster PID file. The recorded historical recovery was a quiescent synthetic local fixture, 0 committed effects lost at its cutoff, 1.616 seconds gate-ready and 1.681 seconds resumed-admission RTO. It is not a production recovery service-level claim. The recorded unknown commitment remained A$41 and fenced; these are receipt facts, not a newly performed recovery.

## Reproduction

```sh
PYTHONPATH=src python3 -m unittest tests.test_sprint08_financial_oracles -v

# Optional: authorized original retained private fixture directories, not checked into Git.
AI_QUANT_G11_RERUN_DIR=/path/to/local/g11-rerun \
AI_QUANT_G17_SOURCE_DIR=/path/to/local/g17-source \
AI_QUANT_G17_RESTORE_DIR=/path/to/local/g17-restored \
  PYTHONPATH=src python3 -m unittest tests.test_sprint08_financial_oracles -v

PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 -m compileall -q src tests
git diff --check
```

All five focused methods passed with retained evidence available (2.987 seconds). Ordinary full discovery: 469 methods, 362 passed, 107 opt-in fixture skips (5.767 seconds). Compilation and whitespace checks passed. The extra artifact check requires pre-existing local evidence; historical Git object checks explicitly skip when unavailable in a deliberately shallow checkout after verifying current hashes.

## Remaining limits

These numerical scenarios qualify only a synthetic reference-oracle slice. Finite samples cannot prove all arithmetic possibilities, nor can a digest establish authentic marks, source rights, independently verified account/position state, or real market fills. Requalification and recovery evidence validation is not a new execution measurement. No additional complete roadmap package, production adversarial fixture or full-release gate is accepted by this work. LIVE_TRADING_ENABLED=false; RELEASE_QUALIFIED=false.
