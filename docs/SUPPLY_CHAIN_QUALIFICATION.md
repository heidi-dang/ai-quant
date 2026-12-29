# Initial source and dependency inventory (WP61 / G19)

**G19 remains unqualified.** No vulnerability database or scanner was run.
No assertion is made that critical/high vulnerabilities are absent, that
artefacts are signed, or that the enabled distribution closure is complete.

## Reproducible scope

The standard-library-only `scripts/check_supply_chain.py` emits an initial,
project-specific SBOM inventory for a committed Git candidate. It is not a
CycloneDX/SPDX formal document, a deployed-host inventory or a release
attestation. It enumerates every committed regular file (including SQL,
workflows, tests, docs and scripts), mode, byte count, Git blob identity and
SHA-256 over exact blob bytes. The Git blob SHA-1 is independently recomputed
to check identity; that is not a signature. The full commit and tree IDs bind
the inventory. Uncommitted/ignored material is deliberately not read.
Symlinks, submodule entries and unsupported file modes are refused. Only full
commit SHAs or HEAD are accepted.

It also records static absolute import roots from all committed Python files,
classified as project, standard library or reviewed wheel; an unreviewed
absolute import is refused. This is a static AST check on the observed Python
3.12.3 interpreter, not a complete resolver: dynamic imports, native linkage,
shell binaries, platform dependencies and runtime configuration require
separate evidence. The source path inventory contains no file contents.

The current scope is Linux CPython 3.12/3.13, baseline
`671b7f3739dc1dc8dd9229abc9895b974ac68784`. The project manifest declares
zero third-party core Python requirements. All three selected optional wheel
pins and markers are read from the two existing committed requirement locks and
matched to the reviewed artefact records. Unknown, missing, duplicate or
changed lock entries are refused. The CI workflow's action commit pins and
two exact PostgreSQL package hashes are inventoried separately. The workflow
parser recognizes the current reviewed simple acquisition syntax; it is not
a general YAML interpreter or proof of arbitrary CI shell semantics. Any new
workflow/lock or altered package pin requires a review.

## Component inventory

| Component | Exact pin | Scope | Licence evidence |
|---|---|---|---|
| coverage | 7.10.7 | optional development | Apache-2.0, wheel metadata and licence |
| psycopg | 3.3.11 | optional Linux paper driver | LGPL-3.0-only, wheel metadata and licence |
| typing-extensions | 4.16.0 | driver transitive, Python <3.13 | PSF-2.0, wheel metadata and licence |
| PostgreSQL server / client | 16.16-0ubuntu0.24.04.1 amd64 | isolated CI fixture | upstream PostgreSQL licence; combined distro package licence NOASSERTION |
| actions/checkout | fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09 | CI | exact action-pin licence NOASSERTION |
| actions/setup-python | ece7cb06caefa5fff74198d8649806c4678c61a1 | CI | exact action-pin licence NOASSERTION |

The wheel SHA-256 values are exactly those in the existing requirements files.
The machine-readable inventory also records each METADATA and embedded licence
file SHA-256, derived by reading the previously independently hash-verified
wheel archives, without extracting or executing them. Official metadata links:
[coverage](https://pypi.org/pypi/coverage/7.10.7/json),
[psycopg](https://pypi.org/pypi/psycopg/3.3.11/json),
[typing-extensions](https://pypi.org/pypi/typing-extensions/4.16.0/json).
See [dependency qualification](DEPENDENCY_QUALIFICATION.md),
[driver qualification](POSTGRES_DRIVER_QUALIFICATION.md) and
[coverage qualification](COVERAGE_QUALIFICATION.md) for previous upstream
reviews and the independently verified acquisition.

The actual Linux driver's dependency metadata requires typing-extensions
before Python 3.13 and system libpq. Windows tzdata and optional
C/binary/pool/test/dev/docs extras are outside this reviewed Linux scope.
Coverage's optional TOML extra is not enabled. No CCXT/FastAPI or other deferred
framework is a current dependency. The distro packages' pinned published
SHA-256 checksums were previously matched to APT metadata and both retained
archives were independently rehashed in this slice. This does not certify
their entire runtime system-dependency closure or the Ubuntu repository
signature chain for release use.

Host observations only (not portable pins): libpq5
16.16-0ubuntu0.24.04.1, libc6 2.39-0ubuntu8.14 and libseccomp2 2.5.5-1ubuntu3.1.
The project's own licence is NOASSERTION (no explicit licence file in the
reviewed source tree). Do not infer distribution permission from accessibility.
Review applicable notices and distribution obligations, specifically LGPL
obligations and bundled distro/native components, before release.

## Reproduce and validate locally

Use only a trusted local checkout and previously verified artifact directories.
The commands perform no network access or package installation.

```bash
umask 077
receipt=$(mktemp -d /tmp/ai-quant-sbom.XXXXXXXX)
candidate=$(git rev-parse HEAD)
python3 scripts/check_supply_chain.py --revision "$candidate" > "$receipt/sbom.json"
python3 scripts/check_supply_chain.py --revision "$candidate" --verify "$receipt/sbom.json"
# Optional exact SHA256 checks for ALL selected wheels and both fixture DEBs:
python3 scripts/check_supply_chain.py --revision "$candidate" --verify "$receipt/sbom.json" \
  --wheel-dir "$WHEEL_DIR" --deb-dir "$DEB_DIR"
sha256sum "$receipt/sbom.json"
PYTHONPATH=src python3 -m unittest tests.test_supply_chain_inventory -v
```

`--verify` compares the exact canonical bytes with a regenerated committed
inventory. It fails on omissions, altered hashes, duplicate JSON keys,
unknown fields, different source candidate or changed reviewed dependencies.
Artifact directories must contain the exact named regular files (not symlinks);
missing or altered artifacts fail. Successful validation certifies inventory
consistency and only explicitly requested artifact digests, not G19. The JSON
is deterministic without timestamps or private paths; retain generated evidence
privately outside Git. Do not mistake the manifest hash for a digital signature.

## Observed evidence and outstanding work

The baseline committed tree contained 167 regular source/document/configuration
files and 7 component entries (three wheels, two actions, two DEBs).
Five selected archives (all three wheels and both DEBs) were verified against
their exact locked SHA-256. Canonical regeneration and validation passed without
external requests. Seven dedicated tests covered exact committed blob identity,
source omission, lock/hash/marker/scope drift, unpinned actions, unknown static
imports, artifact tamper/missing refusal and invalid manifest bytes. No secrets
were read from the working tree, no scan output was transmitted and no system
package was installed.

For WP61/G19 still required:
- qualify a complete runtime, CI and distributed binary/transitive dependency
  closure with exact versions, reproducible provenance and licence notices;
- choose and lock a vulnerability scanner/database with an evidenced snapshot
  timestamp, coverage, update policy, impact assessment and remediation log;
- scan the actual release candidate; establish zero unresolved critical/high
  findings without hiding exceptions;
- establish applicable signed-artifact or signed-candidate provenance and
  verify exact integrated source and privacy-safe evidence receipts.

This first inventory deliberately reports `vulnerability_scan=NOT_RUN`,
`signature_verification=NOT_RUN`, closure UNKNOWN and `g19_qualified=false`.
No release or live trading authorization follows.

## Integrated Sprint 09 candidate inventory

The source candidate `489a889afc664836c87141e0a3d8f59bf0bf2a61` contains 187 committed regular files and 50 static import roots. All seven component entries and five requested archive hashes were independently verified against the exact locks. Canonical regeneration matched, with inventory SHA-256 `0be641397034635d73818438f9e7f237caecd0b8aa6003bb734e2d498d77b23e`. The private inventory is reproducible; this is not a signature, a vulnerability scan or complete runtime/software-distribution closure. G19 remains partial.

After the targeted regressions, candidate `89a1704dc52f9b538b6cb436108c00ca27998737` regenerated the inventory with 188 files, 50 import roots and seven component entries. All five artifact hashes reverified; canonical SHA-256 `d211182951f004374870a7e7111cb838a0caf36bceb23c1b81ea7763d291a8c5`. Remaining G19 limitations are unchanged.

The integrated Sprint 10 candidate `38ab889da5b02e4fe64473b5ac2f2c71a56bd0ec` inventory includes 207 files, 53 static import roots and seven pinned component entries. All five requested archive checks passed; canonical inventory SHA-256 `75d8a4b96cd9721591c5d9a2ba5b4dde0a192c07114e25dd7d9ec6740e2d3d86`. G19 remains partial; no vulnerability scan or signature/closure claim.

## Integrated Sprint 11 candidate inventory

The source/test candidate `8960f065d4d06996b5aa28b4c2c0a009ed1dc48e` contains 251 committed regular files, 55 static import roots and seven pinned component entries. Independent regeneration matched all five requested artifact hashes and the canonical inventory SHA-256 `3fc9ab7b85968108a1d6fad94b2755f354ff2f8d8d399aec538a983bb2c6bbfc`. This receipt identifies the measured commit before this evidence-only documentation update. No vulnerability scan, signed release attestation or full runtime closure is claimed; G19 remains partial.

## Integrated Sprint 12 candidate inventory

The source/test candidate `36024abb4d14967cadd0fe1de4705c51bf29fc09` has 282 committed regular files, 55 static import roots and seven pinned components. Canonical regeneration and all five requested artifact hashes passed; the inventory SHA-256 was `18afdfdf74e7ca6afe1338b59da9054b7bfe52069fa885a28c2963a1d02557ea`. G19 remains partial: the inventory is not a vulnerability scan, full dependency closure or signed attestation.

## Serial instrument revision test candidate

The exact source/test candidate `627dfa909f732604896f2b54f0e5271723b2865b`
contains 286 committed regular files, 55 static import roots and seven
reviewed component entries. Independent canonical verification matched
all five requested artifact hashes; the inventory SHA-256 is
`1b8b1b1492b802a2f80842e08b9511fc386ddb883439f11534f520ff17495ebc`.
No vulnerability scan, full dependency closure or signature verification
is claimed. G19 remains partial.

## Recovered Sprint 13 integration

Candidate `644404889c729fba745ed7cceabe61163f146460` contains 311 committed
regular files, 57 static import roots and seven component entries. The
canonical inventory matched independently and all five requested archive
hashes verified. Private inventory SHA-256
`09bd9979b5806394a231d2da468358cf600870469272efc15073baf3dd097d47`.
Runtime closure, vulnerability scans and signature verification remain
unqualified for G19.

## Recovered Sprint 14 inventory and SPDX candidate

Exact candidate `8d4ad54be8593aa7b85a2f65bad3d5dd7f76bc28` contains 323
committed regular files, 58 static import roots and seven reviewed
component entries. Independent canonical verification and all five
requested archive hashes passed. Inventory SHA-256
`135a934312537cd7bf9c2a58b811faf51f51c8569ac0beb5069ddf7903598ff1`.

The independently reproduced SPDX 2.3 JSON candidate contains eight
packages (project plus seven components), 323 file entries and 332
relationships. Candidate SHA-256
`5a91ac86c8948e3a3b8467ea23e49a252966493139a2a47c08169b377353ba7f`.
External SPDX schema validation was not run. Unknown licence claims remain
NOASSERTION; vulnerability scanning, runtime closure and signatures
are still required before G19 acceptance.
