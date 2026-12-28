# Isolated paper PostgreSQL backup and restore evidence

Observed 28 December 2026 UTC against baseline `ffbde4ca1ea6fe2417c1ebf519fa9cb78557ea4e`. Scope is an actual logical recovery of the disposable synthetic paper ledger on one workstation using PostgreSQL 16.16, not production disaster recovery. No real data, credentials, external network, global services or installations were involved.

## Reproduction

With the previously checksum-verified private PostgreSQL 16 runtime, set `PG_BINDIR` and `PG_SHAREDIR`; the existing system PostgreSQL client package supplies psql, pg_dump and pg_restore (optional `PG_CLIENT_BINDIR` override). The harness checks version 16, requires a non-root user and explicit opt-in.

```bash
PYTHONPATH=src python3 -m unittest tests.test_paper_backup_restore -v
python3 scripts/check_paper_backup_restore.py --postgres
```

The harness creates a new source cluster and an independent new restore cluster, both in private mode-0700 directories with no TCP listener, socket-only fixture access, sanitized subprocess environment and bounded command durations. Migrations 0001–0009 are applied from exact local bytes. Three synthetic sleeves represent a settled position, a pending consumed reservation and a valid unconsumed authorization. Candidate and event preimages use the existing Python/domain replay contracts; source admission uses the restricted role and bound-risk SQL. The separate backup contains the complete paper_ledger schema, its data and ACLs in PostgreSQL custom format; cluster-global roles are intentionally not archived. The restore harness recreates only the known fixture NOLOGIN groups and explicit membership, leaving the admitter login disabled.

Before restoration, the harness checks the archive size and SHA-256 against its separate recorded receipt and verifies the archive table of contents. Tampered and truncated copies are rejected before pg_restore is invoked. The original backup is restored with `--exit-on-error --single-transaction`. It compares all ledger table/view row counts and SHA-256 digests of deterministic sorted JSON row snapshots, independently checks exact balances, and verifies the migration bytes did not change. An intentionally changed expected snapshot and attempts at admission while the target login is NOLOGIN are denied. A mode-0600 reconciliation receipt is persisted and fsynced before opening the admitter login. Only after these checks does actual consumption of the pending bound authorization succeed; exact retry is idempotent. The source and restore servers stop in cleanup; synthetic backup/manifest/log evidence remains in the private directories. No existing resource is deleted or restarted.

## Measured evidence

Two actual source-to-new-cluster runs passed. The final run used PostgreSQL server 16.16 from the private Ubuntu package extraction and psql/pg_dump/pg_restore 16.16 from Ubuntu package `16.16-0ubuntu0.24.04.1`.

| Measure | Final observation |
| --- | --- |
| Custom archive | 144,298 bytes, SHA-256 `52710747cd47b4c50d1293ff6c5a3ea27ab930e8507b40c6a3727117e2cf5bdb` |
| Dump duration | 0.065274 s, monotonic elapsed time |
| Gate ready | 1.024071 s from completion of source shutdown through new-cluster startup, restore, exact reconciliation receipt and opening the local role |
| Fixture RTO | 1.057877 s from source shutdown completion until confirmed post-reconciliation consumption and idempotent retry |
| Fixture recovery point | 2026-12-28T11:08:32.282665Z observed source cutoff; the only possible lost committed effects would be after this cutoff, and there were no writes after it. Exact restored snapshots match: zero committed fixture effects lost (quiesced workload). |
| Snapshot aggregate digest | `dd092c1a0915c7dd0e88c525d536f97aff6916ea3906139ef019c17b0f61fe19` over canonical sorted map of all relation counts/digests, identical on source and restore |
| Backup manifest SHA-256 | `06f454bed8eb3605b69792e1ae8f154615b38604b1d5af305bbe146b845daa83` |
| Reconciliation evidence SHA-256 | `02608dd5720c18910e22ebf3341f407454cc89e4823bb24ec5a96fa804f536fc` |
| Restore manifest SHA-256 | `0014ee6d15fc76f7f5e1709404a7000ab914bb3de9cddf15a5ed67788e6baf0e` |

The first iteration recorded an archive of 144,303 bytes, dump 0.064719 s and 1.012480 s to opening the role; the final run above includes fsynced reconciliation evidence and measures actual resumed admission separately. No time extrapolation or production service-level target is inferred.

Exact tested relation counts before resumed admission:

| Relation | Rows | Relation | Rows |
| --- | ---: | --- | ---: |
| sleeves | 3 | balances | 3 |
| reservations | 2 | settlements | 1 |
| settlement_journal | 3 | event_inbox | 2 |
| mandates | 3 | authority_state | 3 |
| mandate_revocations | 0 | authorizations | 3 |
| authorization_consumptions | 2 | authorization_receipts | 2 |
| bound_risk_receipts | 2 | position_acquisitions | 1 |
| position_balances | 1 | position_fill_identities | 1 |

Exact restored AUD balances (available/reserved/consumed/reservation count): reserved sleeve 959/41/0/1; settled sleeve 961.5/0/38.5/1; unconsumed sleeve 1000/0/0/0. All sixteen relation-level count/digest pairs matched. Both main fixtures were checked after cleanup: private directory permissions 0700, shutdown log present, no postmaster.pid; the final three receipt files are 0600.

### Exact migration hashes

| Migration | SHA-256 |
| --- | --- |
| 0001_paper_ledger.sql | `e587db0ce35a7e751adbf18c492fb40a9349e9c19ce8087a209ba0808c7d1257` |
| 0002_paper_settlement.sql | `86e5ad3daafbc01a3c0f601dca8b76265f0cae3593f4958b4aa92c03b8d1d3f1` |
| 0003_paper_events.sql | `2756e5ab12bd59fd2362d3e7ebf2778498512999f72b18ea8bf589869174415e` |
| 0004_paper_authority.sql | `452ec09ea216ef04356d64c364cb113b4f41f32b4e730e96dd2971daf9341bee` |
| 0005_paper_event_replay_bound.sql | `9a1d0e4fdbe23f5defc470b2c0a6996c7bf4ce56714aea16c5d9af3fba4c3788` |
| 0006_paper_position_acquisition.sql | `0019eb79448d083c9f9301e1758e7f49731eaf6d6e4c25614f764d72a8fd31e4` |
| 0007_paper_bound_admission.sql | `b82e7b66db1305600a5de3e1d1873859bd1f973f7a3b8510c3510f88c5f02230` |
| 0008_paper_locked_risk.sql | `76e9ccb65bc3831c279445708f37473931b0179c326061898a735ed85bb1aaff` |
| 0009_paper_fill_identity.sql | `5671535950abc65d02d7f1b1d0a387079915eee3ef3918f671e1a81d35043447` |

Three dedicated regression tests cover malformed/tampered/truncated bytes, a leaf symlink and mismatched/absent snapshots; all pass. Standard discovery reported 397 tests, 307 passed and 90 fixture-dependent skips. Compilation and Git diff checks passed. Dedicated PostgreSQL evidence above is separate, not inferred from the ordinary skips.

## Limits

- The RPO result is zero committed fixture effects lost by design of a quiesced small workload. It is not a measured continuous production RPO time bound. No live writes raced the dump, failure was a controlled shutdown, and the archive remained available on the same host. A production acceptance needs interrupted-write, lost backup/storage, WAL/PITR, off-host retention, recovery under concurrent writes and tested failure detection.
- This fixture uses local trust and a common Linux UID, plus an owner capable of mutation; the NOLOGIN interlock is an orchestration/fixture guarantee, not authenticated production role or independent authority enforcement. Distinct service identities, protected restore authority, secure authentication, signed/independent reconciliation proof and a fail-closed deployed production admission gate remain necessary.
- Digest comparison guards the specific bytes against a separately trusted receipt. Both archive and receipt are local synthetic evidence; there is no cryptographic signing or independent off-host trust anchor, protection from hostile same-UID path replacement, or general backup archive parser qualification.
- Only the paper_ledger schema is backed up; cluster-global roles, grants on unrelated schemas, authentication configuration, service identity, extensions, sequences outside scope, external datasets and model artifacts would need separately qualified backup policy. The fixture recreates known roles rather than treating a data dump as login permission.
- New admissions must remain disabled in an actual recovery until independently verified reconciliation. This result is one narrow step towards WP60/G17 (also relevant to G38); full production recovery, release qualification and live authorization remain pending.

`LIVE_TRADING_ENABLED=false`, `RELEASE_QUALIFIED=false`.


## Integrated sprint 07 result

The final fixture upgraded its explicit migration tuple through 0011 and seeded both a real durable risk reconciliation snapshot and a synthetic unresolved recovery journal. All eighteen relation counts/hashes and balances matched a separately restored database. The 203,100-byte backup had SHA-256 `eb6f9b8fb1fab724e4909e70480ba0e2dd7e72ad817c8c17e137810ac513fceb`. Tampered and truncated copies were rejected; after exact reconciliation a new entry on the unknown sleeve was denied and a separate restored grant could be admitted once. Dump 0.102 seconds, reconciliation gate 1.616 seconds, resumed admission RTO 1.681 seconds, no committed effects lost at the quiescent cutoff. See [measured G17 receipt](evidence/G17-PAPER-20261228.json). Production encrypted backups, OS identities, live-write recovery and full release remain outside this scope.

## Sprint 08: reconciled admission recovery

Migration 0012 adds immutable receipts binding independent current risk snapshots to exactly-once paper admissions. The extended fixture backed up five synthetic sleeves, restored all nineteen relation digests into an independent private cluster, and kept both legacy and reconciled admission logins disabled until an exact reconciliation receipt existed. Historical replay did not change any restored relation; a separately restored pending grant was consumed once, and the unknown recovery scope remained fenced with its original A$41 commitment. The measured quiescent fixture RPO was zero lost committed effects; dump 0.070 seconds, reconciliation gate 1.183 seconds and resumed admission RTO 1.426 seconds. The 228,516-byte archive was independently checked, and tampered/truncated copies refused. Both private clusters stopped. See [the new G17 receipt](evidence/G17-PAPER-S08-20261228.json). The production limitations above still apply.

## Sprint 10: segregated hypothetical disposal recovery

Migration 0013 was included in the private source and restore clusters. All 25 relation-level counts and hashes matched exactly, including nonempty hypothetical sale, FIFO matching, basis and journal evidence. The 265,953-byte archive passed integrity validation and altered/truncated copies were refused. Both admission paths remained fenced until exact reconciliation. Historical reconciled admission and disposal replays changed no restored relation; the unresolved sleeve retained its original commitment. Actual spendable cash and consumed acquisition capital were unchanged by projected hypothetical proceeds. Quiescent fixture RPO was zero lost committed effects, dump 0.073 seconds, reconciliation gate 1.369 seconds, resumed admission RTO 1.726 seconds. Both private database instances stopped. See [the updated receipt](evidence/G17-PAPER-S10-20261228.json). No encrypted or live-write production recovery qualification is implied.
