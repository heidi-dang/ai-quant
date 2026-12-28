# Bounded synthetic mutation qualification

Six reviewed mutations were applied separately to temporary copies of pure synthetic financial or causal research code, with no change to repository source. Each exact baseline regression passed and the mutant failed at its independently specified assertion, not an import, crash or syntax error. The original committed target hashes and worktree state remained unchanged.

- Fee sign reversed in the after-cost baseline.
- Fee rounded down in an exact depth estimate.
- Exact-cash boundary rejected in the depth calculation.
- Indicator used before its verified observation cutoff.
- Indicator range divided by the wrong window.
- Exact zero net payoff incorrectly classified as a win.

The recorded candidate is `7040a221d08136de15d72def883cebb6fe199899`. The private JSON receipt has SHA-256 `910e17ac192453c485182ba01c4cbc2169b26e91427f7552a44eee6712df912f`. Reproduce with `python3 scripts/check_mutation_qualification.py --revision 7040a221d08136de15d72def883cebb6fe199899`. The script only changes exact reviewed synthetic expressions inside a disposable copy. No production, authorization, network or external execution behavior is mutated.

All six variants were killed by matching assertions. This selected matrix is not the full critical mutation catalogue, proof of every invariant, or G20 qualification.
