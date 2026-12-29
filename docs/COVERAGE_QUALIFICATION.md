# Python coverage qualification (Sprint 08)

**G20 remains unqualified.** Its original requirements are at least 90% overall
line coverage, at least 95% critical branch coverage, passing enabled invariant
fixtures, and proposed mutation testing for critical checks. Do not substitute
combined coverage for either numeric measure.

## Scope and measurement

Measured on the source candidate at PR #10
`e49462c7c8241dd7f6e2e8379ce4f55c76ac30a2`, with this qualification-only harness
and its tests added, on Ubuntu 24.04.5, Linux CPython 3.12.3. No edits to the
measured production modules, no data collection, and no system/global installs.

The denominator is all 34 Python files under `src/ai_quant`. The script checks
the JSON inventory against every Python source file on disk; missing/extra
files and empty or invalid counts fail closed. No source file exclusions and no
source-level coverage pragmas were found in that candidate. Tests, scripts, SQL,
generated files outside the source package, and dependencies are not application
Python statements. PostgreSQL procedure coverage is not measured.

Critical scope conservatively includes every `paper_*.py` file, plus
`contracts.py`, `domain.py`, `event_wire.py`, `recovery_wire.py`, `risk.py`,
`market_admission.py`. This is a proposed initial G20 critical inventory, not
permission to remove future critical modules. It covers mandate and capital
authorization, financial contracts, lifecycle, exact event/recovery encoding,
durable workflow, reservations, disposal, positions, valuation, risk and
reconciliation. Review the inventory whenever new financial or authority code
is added. The remaining source contributes to overall coverage.

Coverage.py records executed statements and line-to-line branch arcs in the
main Python process (including test threads). Report separate covered/total
integers; threshold tests use integer comparisons before rounding. Standard
coverage.py line/arc behavior applies, not condition/decision or path coverage.
Subprocess-only code, SQL functions, omitted optional fixture processes, and
external runtimes are not instrumented by this harness. Coverage does not
prove business logic, concurrency, authentication, correct assertions, or
mutant detection.

## Pinned test dependency and reproducibility

Coverage.py 7.10.7, pure Python wheel (no C extension), Apache-2.0, Python >=3.9.
Official release metadata: <https://pypi.org/pypi/coverage/7.10.7/json>.
Official project documentation: <https://coverage.readthedocs.io/en/7.10.7/>.
The wheel metadata has no required runtime dependencies on this CPython version
without extras. Verified official artifact:
`coverage-7.10.7-py3-none-any.whl` SHA256
`f7941f6f2fe6dd6807a1208737b8a0cbcf1cc6d7b07d24998ad2d63590868260`.
The exact pin is in `requirements/coverage.txt`. It is a development-only
optional tool, not a runtime dependency. The driver-enabled measurement used
the existing separately hash-locked psycopg 3.3.11 (pure Python) and
typing-extensions 4.16.0 wheels; see [driver qualification](POSTGRES_DRIVER_QUALIFICATION.md).

From the checkout, prepare a private virtual environment and official artifacts.
Artifact acquisition is a separate networked step; measurement is offline and
uses synthetic tests only. No global packages or services are changed.

```bash
umask 077
root=$(mktemp -d /tmp/ai-quant-coverage.XXXXXXXX)
mkdir "$root/wheels" "$root/home"
env -i PATH="$PATH" HOME="$root/home" LC_ALL=C python3 -m venv "$root/venv"
venv="$root/venv/bin/python"
curl -fsSL 'https://files.pythonhosted.org/packages/ec/16/114df1c291c22cac3b0c127a73e0af5c12ed7bbb6558d310429a0ae24023/coverage-7.10.7-py3-none-any.whl' \
  -o "$root/wheels/coverage-7.10.7-py3-none-any.whl"
# For driver mode, copy previously verified locked driver wheels into wheels/.
# Or fetch via the existing driver qualification procedure.
sha256sum "$root"/wheels/*.whl
env -i PATH="$PATH" HOME="$root/home" LC_ALL=C PIP_CONFIG_FILE=/dev/null \
  "$venv" -I -m pip --isolated --disable-pip-version-check install \
  --no-index --find-links "$root/wheels" --only-binary=:all: --require-hashes \
  -r requirements/coverage.txt -r requirements/paper-postgres.txt
"$venv" -I -m pip --isolated check
"$venv" -I -m coverage --version
"$venv" -I scripts/check_coverage.py
# Optional: known trusted PostgreSQL 16 server binaries, no system installation.
"$venv" -I scripts/check_coverage.py --pg-bindir "$PG_BINDIR" --pg-sharedir "$PG_SHAREDIR"
```

The measured installation used the hash-verified wheel via direct official
artifact URL and existing verified driver wheels, with `pip --no-index
--require-hashes`; pip check had no broken requirements. The Python tracer is
explicitly selected with `timid=True`. No external fixture connection settings
are inherited. Driver mode initializes a new PG16 socket-only cluster under a
new mode-0700 private directory, host auth rejected, local fixture trust only,
private socket 0700, no external listener, no real credentials. Its tests
exercise actual application driver operations; the cluster stops in a
`finally` block. This is not production authentication qualification.

Each run prints the private report directory and records coverage data,
coverage.json, summary.json and tests.log there (0600 files); no generated
reports belong in Git. The script returns nonzero for test failure, empty runs,
skips, expected failures or either numerical threshold failure. A zero exit
would mean the selected Python measurement passed that limited check, not that
G20's other gates are met.

## Observed results

| Mode | Executed successful / discovered | Skipped | Line coverage | All branches | Critical branches | Exit |
|---|---:|---:|---:|---:|---:|---:|
| Offline, no DB | 363 / 469 | 106 | 4612 / 4923 = 93.68% | 1513 / 1748 = 86.56% | 1048 / 1224 = 85.62% | 1 |
| Private PostgreSQL 16.16 driver | 379 / 469 | 90 | 4715 / 4923 = 95.77% | 1541 / 1748 = 88.16% | 1076 / 1224 = 87.91% | 1 |

Both corrected runs had zero failures/errors. Driver mode activated 16
additional tests and stopped cleanly, with the fixture postmaster PID file
absent. Offline mode retained 106 fixture-dependent skips; driver mode retained
90, including other psql/G11 fixture-dependent cases. They must remain explicit
and be separately qualified. An earlier attempt incorrectly omitted the
repository source from child subprocess PYTHONPATH and failed two existing
tests; that harness defect was fixed before the above clean measurements.

At the existing 1,224 critical-arc denominator, 1,163 arcs must be covered to
meet 95%. The better driver baseline needs **87 additional distinct covered
arcs** (the no-driver baseline needs 115), assuming no denominator changes.

## Priority gaps

Missing arc counts in the better driver measurement, sorted by number missed.
The categories below are directly derived from the missing arc locations.
Prefer meaningful adversarial assertions and actual fixture evidence, not
synthetic calls solely to turn a percentage green.

| Critical module | Covered / total | Missed | Specific uncovered rejection/transition categories |
|---|---:|---:|---|
| paper_recovery.py | 83/102 | 19 | UUID/digest validity, typed intent/scope/sequence/journal bounds, duplicate/missing connection and attempt state transitions, backwards observation, reconciliation dispatch, non-tuple journal |
| paper_disposal.py | 74/90 | 16 | UUID/type/precision/fill validation; scope and instrument mismatch; wrong evidence/digest; lot quantity bounds; duplicate order/event/disposal IDs; bounded order/fill input; conservation invariant |
| paper_postgres.py | 31/44 | 13 | Non-Decimal and invalid terminal spend/status; malformed SQL receipts; missing/mismatched sleeve or commitment; event scope/correlation mismatch; oversized/malformed or out-of-sequence reads |
| paper_reconciliation.py | 88/100 | 12 | Malformed identifiers, symbol/venue/digest/status; wrong observation/scope/cash types; completeness booleans; invalid expected venue |
| paper_exposure.py | 84/96 | 12 | Invalid digest/version/decimal/verification types; unsorted/duplicate row keys, pending/held overlap and held-set mismatch; wrong mandate/proposal types; aggregate risk invariant |
| paper_recovery_store.py | 13/22 | 9 | Disallowed connection identity/host, wrong intent/admission binding, wrong role, journal size/chaining/digest/sequence errors, malformed result receipt |
| recovery_wire.py | 78/86 | 8 | Depth/length bounds; financial type/range/precision; wrong proof/event types; unexpected wire digest; noncanonical serialized representation |
| paper_valuation.py | 69/76 | 7 | Currency/form validation, reversed FX rate bounds, verified flag, typed request/mark/FX, unexpected expected-FX digest |
| paper_mandate.py | 77/84 | 7 | Approval evidence/receipt/mandate typing; invalid recorded approval time; malformed state/clock; wrong replacement/approval argument |
| paper_event_replay.py | 44/50 | 6 | Noncanonical UUID, invalid event and envelope/payload type, instrument mismatch, malformed or oversized event sequence |
| paper_workflow.py | 13/18 | 5 | Venue/order-ID/request typing and validation, receipt/intent mismatch |
| paper_authorized.py | 5/10 | 5 | Mandate version/epoch, socket/host guard, role identity, stale timestamps, malformed consume receipt |
| domain.py | 45/50 | 5 | Scope and identity types, probability above one, expiry before/equal observation |
| paper_positions.py | 36/40 | 4 | Consult per-file missing-branch arcs |
| paper_lifecycle.py | 56/60 | 4 | Consult per-file missing-branch arcs |
| risk.py | 47/50 | 3 | Consult per-file missing-branch arcs |
| paper_risk_snapshot.py | 67/70 | 3 | Consult per-file missing-branch arcs |
| paper_bars.py | 25/28 | 3 | Consult per-file missing-branch arcs |
| contracts.py | 75/78 | 3 | Consult per-file missing-branch arcs |
| event_wire.py | 40/42 | 2 | Consult per-file missing-branch arcs |
| paper_durable.py | 1/2 | 1 | Consult per-file missing-branch arcs |
| market_admission.py | 7/8 | 1 | Consult per-file missing-branch arcs |
| paper_candidate.py | 18/18 | 0 | Coverage criterion only; not proof of complete behavior |

Remaining: expand meaningful tests for these categories, repeat both
measurements on the exact integrated source, measure SQL/other enabled
invariants separately, and qualify the proposed critical mutation tests.
Neither measured result qualifies G20 or enables release/live operation.

## Integrated Sprint 08 remeasurement

The integrated source candidate `2f01c9fa2551f64998a6b74e82ddc4db5d7ce6ab` reached both numeric thresholds with the private PG16.16 driver using coverage.py 7.10.7. No source exclusions or threshold changes were made. The critical inventory expanded to include the professional rulebook and research-job fencing; the order book is included by the existing paper-module rule.

| Metric | Covered / total | Result |
|---|---:|---:|
| Overall line coverage | 5,752 / 5,891 | 97.64% |
| Overall branch coverage | 1,966 / 2,098 | 93.71% |
| Critical branch coverage | 1,501 / 1,574 | 95.36% |

The instrumented run discovered 575 methods, executed 465 successfully, retained 110 explicit opt-in skips and had no failures or errors. It returned exit 1 because the harness deliberately rejects skips, even with both numeric thresholds met. The omitted methods were independently exercised (105 migration tests, three actual G11 tests and two retained evidence tests). The uninstrumented offline/evidence run passed 450 methods with 125 fixture-dependent skips; independently running the latter gave 105 actual migration, 16 driver, three G11 and one retained-original-artifact method. All 575 distinct methods were verified across these runs, not claimed as one all-enabled execution. Neither Python coverage nor these test counts qualify SQL branch coverage, the full roadmap invariant catalogue or mutation testing. **G20 remains partial.**

One earlier instrumented attempt used an underscore in the randomly generated private path, which was correctly refused by the existing SQL migration guard. The harness now exclusively creates a private directory using an alphanumeric suffix, instead of weakening the migration guard. The isolation assertion was updated to require the enlarged list of 20 denied imports plus the new book/job fixture outputs. Both corrections have focused regression tests.

## Integrated Sprint 09 remeasurement

The new research and financial modules expanded the critical scope from 1,574 to 2,252 branches, including the reconciled driver, durable research store, rate budget, strategy and model evidence contracts, causal indicators, regimes and depth estimates. On the first integrated candidate the true critical rate was 90.54% (2,039 / 2,252), below 95%. Independent targeted regressions then covered 131 additional legitimate branches without changing production behavior or excluding source.

| Metric | Covered / total | Result |
|---|---:|---:|
| Overall lines | 7,712 / 7,862 | 98.09% |
| All branches | 2,635 / 2,776 | 94.92% |
| Critical branches | 2,170 / 2,252 | 96.36% |

Candidate `89a1704dc52f9b538b6cb436108c00ca27998737`, coverage.py 7.10.7, CPython 3.12.3, PostgreSQL 16.16. The runner instrumented both authority-driver fixtures using independent socket-only clusters, each with its own fixed fixture database. Both stopped. The full instrumented suite had 694 discovered methods, 584 passed, zero failures/errors and 110 explicit skips. Both numeric thresholds passed but the harness correctly returns exit 1 while skips remain. The separate uninstrumented suite verified the 549 offline and retained-artifact methods, 18 legacy and 19 reconciled driver methods, and the previously qualified unchanged 105 migration and three G11 test methods. Hosted CI reruns the database suite and G11. Full invariant and mutation qualification remain pending; G20 is partial.

## Integrated Sprint 10 remeasurement

The critical branch inventory expanded to 2,602 with the synthetic portfolio breakers, trial-control, uncertainty and research worker fixture. On candidate `563b0adee9279ad133cdf7347cbe7ac73469844a`, coverage.py 7.10.7 instrumented the dual private driver fixtures and all enabled Python tests.

| Metric | Covered / total | Result |
|---|---:|---:|
| Overall lines | 8,784 / 8,970 | 97.93% |
| All branches | 2,943 / 3,126 | 94.15% |
| Critical branches | 2,478 / 2,602 | 95.23% |

Both numeric thresholds met without exclusions. 761 discovered methods, 641 successful instrumented methods, 120 explicit skips, zero failures/errors. Both socket-only clusters stopped. The separate local runs verified the 606 offline and retained-evidence methods, 115 migration methods through 0013, 18 legacy and 19 reconciled driver methods and three actual G11 methods. Six narrowly reviewed synthetic mutations were individually detected at the intended assertion; see [mutation qualification](MUTATION_QUALIFICATION.md). The full G20 invariant, SQL branch and mutation catalogue is not qualified.

## Integrated Sprint 11 remeasurement

Exact source/test candidate `8960f065d4d06996b5aa28b4c2c0a009ed1dc48e` adds the synthetic financial, research, resource, eligibility and view contracts to the critical inventory. Every application source file remains in the overall denominator. Coverage.py 7.10.7 on CPython 3.12.3 instrumented the two separate private PostgreSQL 16.16 driver fixtures as well as the enabled Python methods.

| Metric | Covered / total | Result |
|---|---:|---:|
| Overall lines | 14,759 / 14,994 | 98.43% |
| All branches | 5,094 / 5,326 | 95.64% |
| Critical branches | 4,629 / 4,802 | 96.40% |

Both numeric thresholds passed. The final instrumented run found 1,082 methods, 962 passed, zero failures or errors, and 120 explicit skips. As designed, the harness returned exit 1 because the separate opt-in methods were not all instrumented. The separate offline/retained evidence run passed 927 methods, with 155 opt-ins separately covered by the unchanged 115 SQL migration methods, 37 actual driver methods and three G11 methods. The exact hosted offline discovery command also passed, with 157 skips including two private retained-artifact tests. Compile and diff checks passed. Twelve reviewed synthetic mutants were killed at their intended regression assertions. No source exclusions, adjusted thresholds or globally representative mutation score are claimed. G20 remains partial pending the full invariant catalogue and independent release qualification.

## Integrated Sprint 12 remeasurement

Exact source/test candidate `36024abb4d14967cadd0fe1de4705c51bf29fc09` extends the critical inventory to thirteen new synthetic research and interface contracts, including complete matched trial evidence, independent validation, outcome learning, counterfactual evidence and read-only projections. All application files remain in the overall denominator. Coverage.py 7.10.7 on CPython 3.12.3 instrumented both isolated PostgreSQL 16.16 driver fixtures and all enabled Python tests, including the complete 1,000-slot competition retention case.

| Metric | Covered / total | Result |
|---|---:|---:|
| Overall lines | 18,612 / 18,875 | 98.61% |
| All branches | 6,501 / 6,750 | 96.31% |
| Critical branches | 6,036 / 6,226 | 96.95% |

Both numeric thresholds passed. The instrumented run found 1,280 methods, 1,160 passed, zero failures or errors, and 120 explicit skips. Harness exit 1 represents the separately executed opt-ins, not a test failure or numerical threshold failure. The offline/retained evidence run passed 1,125 methods; the unchanged 115 actual migration methods, 37 actual driver methods, and three G11 methods account for the remaining 155. Twelve reviewed mutations were killed at their intended assertions. Compile and diff checks passed. No source was excluded and G20 still requires the full independent invariant/mutation catalogue.

## Recovered integrated Sprint 13

Source/test candidate `644404889c729fba745ed7cceabe61163f146460` combines
the recovered Sprint 13 source with the serial development changes.
The pinned dual-driver run measured 21,999/22,292 source lines (98.69%),
7,702/7,972 overall branch arcs and 7,237/7,448 critical arcs (97.17%).
1,332 of 1,452 discovered methods passed; 120 separate opt-ins, no failures
or errors. The raw gate remains nonzero until all opt-ins and the complete
invariant/mutation catalogue qualify. No source exclusions were added.

## Recovered Sprint 14 integration

Exact source/test candidate `8d4ad54be8593aa7b85a2f65bad3d5dd7f76bc28`
passed 1,373 of 1,493 discovered methods (120 separate opt-ins), no
failures/errors. Overall lines 22,954/23,316 (98.45%), all branch arcs
7,969/8,292, critical arcs 7,504/7,768 (96.60%). The five new boundary
modules are included in the critical inventory. The unchanged real-clock
integration runs in an untraced child to preserve its exact physical
cadence; eight focused traced methods, including overrun rejection,
passed. No source coverage exclusions were added. G20 remains partial.
