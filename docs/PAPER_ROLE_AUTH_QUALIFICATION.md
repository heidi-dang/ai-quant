# Authenticated paper authority role qualification

Observed 28 December 2026 UTC on the Ubuntu qualification host against baseline 8784413bcbd9e66079f85df17a200f7817136b97. This narrows the fixture local-trust gap identified in [paper isolation qualification](PAPER_ISOLATION_QUALIFICATION.md). It does not replace the existing trust-based migration harnesses, provision production identities, or qualify G13/G14.

## Reproduction

The script requires a non-root Linux user, Python and an already authorized PostgreSQL 16 fixture runtime. Use the previously verified private extraction through `PG_BINDIR` and `PG_SHAREDIR` if a system server is not installed; the existing PostgreSQL client is sufficient. No package or service installation is performed.

```bash
PYTHONPATH=src python3 -m unittest tests.test_paper_role_auth -v
python3 scripts/check_paper_role_auth.py --postgres
```

The explicit flag is mandatory. The harness starts a fresh private socket-only cluster using PostgreSQL 16 SCRAM authentication for all local connections, rejects TCP hosts, and requires SCRAM in libpq. It applies existing migrations 0001–0005 without changing them, verifies the local HBA rules and TCP listener absence, and creates five separate fixture logins. The three service logins inherit exactly one corresponding existing NOLOGIN capability role; membership ADMIN and SET options are false. Research receives no authority grants.

All five passwords and four additional verifier salts are generated independently at runtime. Only the initial bootstrap password is passed via initdb's private password file; subsequent role provisioning sends SCRAM verifiers over stdin rather than plaintext SQL or shell arguments. Each client uses an exclusive mode-0600 password file inside a mode-0700 temporary directory; the process environment carries only its path, not a password. Logging of statements and provisioning errors is suppressed; no secrets, password verifiers, real credentials or private absolute paths are included in source or output. The harness explicitly strips inherited credentials, disables password prompts, bounds subprocess calls, and always removes fixture plaintext files in cleanup; it stops and removes its own temporary cluster on normal completion. On shutdown failure the cluster data is retained instead of deleting a potentially active server.

## Measured acceptance

Two successful iterations against the previously checksum-verified Ubuntu PostgreSQL 16.16 server extraction and system libpq/client 16.16, followed by the final run including authority-record checks, established:

| Check | Observed result |
| --- | --- |
| Login separation | Five independently authenticated login sessions reported matching session/current identities; all three capability roles were verified NOLOGIN and memberships had inherit=true, set=false, admin=false. |
| Missing or incorrect credentials | 14 authentication denials: five no-password attempts, six research/admitter password impersonation attempts targeting owner/admin/authorizer, three NOLOGIN capability group attempts. |
| Privilege separation | 21 SQLSTATE 42501 denials across research and service actors: unauthorized mandate/grant/consume/revoke calls, direct ledger reserve/write/read, SET ROLE escalation including the admitter's own group, SET SESSION AUTHORIZATION and unauthorized GRANT. |
| State after denials | Reserved cash and reservation count unchanged at zero; mandate, grant, consumption and reservation tables unchanged/empty. |
| Authorized positive path | Actual admin login activated epoch 1; actual authorizer granted one synthetic commitment; actual admitter consumed it and read the receipt. Exact retry was idempotent (false), reserved AUD 40 once, one reservation, and admin revocation succeeded. No superuser SET ROLE was used to simulate these positive calls. |
| Lifecycle and cleanup | No TCP listener; private cluster stopped and all temporary fixture credentials and cluster files removed. No external network request or persistent/global service. |

The initial host run was rejected by the existing migration's socket-directory fixture guard because the proposed temporary prefix was not recognized. The harness now uses the existing designated private role-fixture prefix; no migration guard was changed or bypassed. The four unit tests check the deterministic SCRAM verifier derivation, exclusive private file mode, explicit opt-in and CLI availability. Standard discovery reported 286 tests: 221 passed, 65 expected fixture skips. Compilation and Git diff checks passed. The dedicated authenticated integration run is separate from the ordinary discovery skips.

## Limits and next acceptance

The fixture exercises actual database authentication and authorization, but every temporary actor runs under the same Linux UID as its parent. A hostile same-UID process could read password files, attach to processes or tamper with the private server; local file mode alone does not separate workload identities. Removing fixture files is normal cleanup, not secure memory erasure or a guarantee after SIGKILL/host loss. No production credential storage, key rotation, service provisioning, Unix-user separation, TLS/networked authentication, account onboarding or persistent database identity is qualified. The owner is a fixture superuser and must never be a production research/admitter identity.

The NOLOGIN capability group memberships are test-only; they neither implement per-user/tenant/sleeve authorization nor prove an independent genuine risk evaluation. The next step is distinct workload users, isolated files/processes, durable authenticated service identities, scoped authority, audit/revocation, OS egress/IPC denial and a deployed entry-point adversarial test. The existing migrations deliberately remain fixture-only. Live trading and release qualification remain disabled.


## Integrated sprint 05 extension

The private fixture was rerun with migrations 0001–0007 and a real project-authored, canonical synthetic candidate preimage. It passed fourteen credential denials and twenty-two privilege denials, including direct access to the legacy unbound grant consumption function. An independently authenticated admitter consumed the matching bound grant once, returned the historical receipt on repeat, and the ledger reserved A$41 in the synthetic sleeve. The generated fixture credentials and cluster were removed on shutdown. No production identity or credential access is qualified.
