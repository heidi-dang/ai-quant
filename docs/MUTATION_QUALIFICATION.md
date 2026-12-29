# Bounded synthetic mutation qualification

Six reviewed mutations were applied separately to temporary copies of pure synthetic financial or causal research code, with no change to repository source. Each exact baseline regression passed and the mutant failed at its independently specified assertion, not an import, crash or syntax error. The original committed target hashes and worktree state remained unchanged.

- Fee sign reversed in the after-cost baseline.
- Fee rounded down in an exact depth estimate.
- Exact-cash boundary rejected in the depth calculation.
- Indicator used before its verified observation cutoff.
- Indicator range divided by the wrong window.
- Exact zero net payoff incorrectly classified as a win.

The recorded candidate is `7040a221d08136de15d72def883cebb6fe199899`. The private JSON receipt has SHA-256 `910e17ac192453c485182ba01c4cbc2169b26e91427f7552a44eee6712df912f`. For that historical six-case result, use the harness version from that candidate; newer harness versions deliberately require all their reviewed modules. The script only changes exact reviewed synthetic expressions inside a disposable copy. No production, authorization, network or external execution behavior is mutated.

All six variants were killed by matching assertions. This selected matrix is not the full critical mutation catalogue, proof of every invariant, or G20 qualification.

## Sprint 11: extended arithmetic matrix

The exact candidate `7689d230b227d31a6ceef25bfd311323b7644c9f` expanded the
curated matrix from six to twelve cases. All 12 original-source regressions
passed; all 12 separately mutated regressions then produced the expected
assertion failures, with no skips, import errors, syntax crashes or timeouts.
The independently verified private copies included 61 committed regular
Python files; all original target digests and the original worktree status
were unchanged. The observed elapsed time was 2.529 seconds on the ASUS
CPython 3.12.3 host.

| Added mutant | Specific invariant asserted | Mutation's observed failure |
|---|---|---|
| Raw fills counted as block support | Four fills over length-two blocks have support two | 4 != 2 |
| Upper uncertainty endpoint rounded down | Outward upper rounding at two-thirds | 0.666666666666 != 0.666666666667 |
| Trial multiplicity omitted | Three declared trials count even if failed/no-trade | 1/4 != 3/4 |
| Wrong paired-mean divisor | Two paired scores (2, 0) have mean advantage one | 2 != 1 |
| Drawdown current-equity denominator | 110 loss against 1000 HWM is 11% | 12.359550561798 != 11 |
| Incremental risk double counted | 5 realized loss + 8 open + 7 candidate = 20, not 35 | 35 != 20 |

These additions only mutate exact arithmetic expressions inside the private
pure synthetic research/fixture copies. No identity, permissions, auth,
network, provider or external action controls are mutated. The runner now
independently verifies that both the exact target module and exact test module
were loaded from the private copy by path and SHA-256; it records test
assertion line numbers and messages. It requires one matching assertion
failure, not just a nonzero process exit. The subprocess receives a minimal
environment and isolated Python import mode; this is not an OS security
sandbox. Run only the reviewed synthetic tests on trusted committed source.

Reproduce and retain the receipt privately:

```bash
umask 077
receipt=$(mktemp -d /tmp/ai-quant-mutation-receipt.XXXXXXXX)
python3 scripts/check_mutation_qualification.py \
  --revision 7689d230b227d31a6ceef25bfd311323b7644c9f > "$receipt/matrix.json"
sha256sum "$receipt/matrix.json"
PYTHONPATH=src python3 -m unittest tests.test_mutation_qualification -v
```

Actual receipt SHA-256:
`e1962965279f0c50edf600b46aa5c46703371702660498aac6f40b56c0a51799`.
Three harness tests passed. This is 12/12 of the **curated matrix**, not a
global mutation score, full critical catalogue, or G20 acceptance. The original
90% overall line and 95% critical branch targets and independent fixture
requirements remain unchanged.

## Integrated Sprint 11 requalification

All twelve reviewed mutations passed the intended-assertion checks again against source/test candidate `8960f065d4d06996b5aa28b4c2c0a009ed1dc48e`. The original committed source remained unchanged. The private canonical receipt SHA-256 is `d5ccce6588ff94c95573ad2fccae06eb7b05a8f30c081cc9052ec8aa75dfa9de`. Rerun the same harness with this exact candidate to reproduce the matrix; elapsed time is an observation and may vary. This does not establish a global mutation score or qualify G20 in full.

## Integrated Sprint 12 requalification

The twelve curated mutations passed the intended-assertion checks against exact source/test candidate `36024abb4d14967cadd0fe1de4705c51bf29fc09`; the original source was unchanged. Private receipt SHA-256 `063e42bf8db774c3691a017882dc1deb8480f79fda50f5d4e7d69c7e11f12bc1`. The full mutation catalogue and invariant qualification remain open.

## Serial instrument revision qualification

Two additional curated regressions exercise the exact endpoint of the
synthetic metadata validity interval and the use of the requested quantity
rather than an allowed instrument bound. The unmodified tests pass. A
mutant that accepts the exact expiry instant fails the expected stale
revision assertion; a mutant that substitutes the maximum valid quantity
for the requested off-lot quantity fails the expected invalid-lattice
assertion. Both mutations run only in the harness's private committed
source copy and neither adds any operational permission.

All 14 curated mutations were detected at their intended assertions against
candidate `627dfa909f732604896f2b54f0e5271723b2865b`.
Original source and Git status remained unchanged. The private receipt SHA-256
is `7da29a49884d41862a6cfbd65d4d8558650820f475831dcf4a2f6a9b117423fe`.
The exact assertion requirement was retained; an earlier quantity mutant
failed at the wrong assertion and was not counted. The replacement isolates
the intended off-lot defect. This is not a global mutation score or full
G20 acceptance.

## Recovered Sprint 13 integration

All 14 curated mutation checks passed against the exact source/test
candidate `644404889c729fba745ed7cceabe61163f146460`; original source and
Git status remained unchanged. Private receipt SHA-256
`34a93c19d2773ab2e36e73a67c4273cd0e68b7b9bdb448cdfa9e126850a1c04d`.
This is not full G20 qualification.

## Recovered Sprint 14 integration

All 14 reviewed mutations passed the intended-assertion checks against
candidate `8d4ad54be8593aa7b85a2f65bad3d5dd7f76bc28`; original source and
Git status remained unchanged. Private receipt SHA-256
`03f1eb31a73724a586c1e0882fb3623139e817b649fd859efb2eaf632a429796`.
The complete mutation catalogue remains unqualified.
