# Offline paper isolation qualification

Observed 28 December 2026 UTC against sprint 04 baseline 4737daa2e4d4681581dc887423b756db814ec448 and the scoped qualification harness. This is evidence for WP04/G13, not deployment of the proposed production trust boundary. No global services, package installations, credentials, external endpoint calls, market data or funded operations were used.

## Reproduce the evidence

The standard-library fixture needs Python 3.12 or 3.13. Run from the checkout:

```bash
PYTHONPATH=src python3 -m unittest tests.test_paper_isolation -v
python3 scripts/check_paper_isolation.py
```

To require kernel socket denial and actual PostgreSQL role checks on an already authorized host, supply a PostgreSQL 16 fixture runtime (the prior checksum-verified private extraction is sufficient) through `PG_BINDIR` and, if separate, `PG_SHAREDIR`. Linux with existing libseccomp is required for the kernel mode. No package installation is performed.

```bash
python3 scripts/check_paper_isolation.py --require-kernel --postgres
```

The named options are explicit acceptance requirements, not fallbacks: missing prerequisites or failed checks fail the run. The child-only filter and isolated PostgreSQL instance are disposable and do not change a global firewall or system service. The private database directory and server log are retained; the server stops at the end.

## Observed results

| Layer | Measured evidence | Limit |
| --- | --- | --- |
| Dependency closure | Static import allowlist across nine selected data/contract modules; adding a direct authority import to a temporary copy causes rejection | AST check is not analysis of every dynamic import or malicious program |
| Research-only package | Private copy of those modules launched with Python `-I -S`, clean minimal environment, isolated working directory and closed inherited extra descriptors; actual synthetic trade replay and bar aggregation succeeds; importing six excluded authority/composite modules raises ModuleNotFoundError | Full repository still contains those modules and is accessible under the same UID; packaging alone is not a filesystem sandbox. The candidate evaluator legitimately depends on risk/lifecycle modules and is omitted from this narrower data-processing fixture, not treated as an architectural defect. |
| Python process guard | Audit hook independently rejects socket creation and selected subprocess launch events; proven socket denial | Cooperative diagnostic guard, not OS security; cannot prove denial of all native code or alternate execution routes |
| Kernel egress guard | Existing system libseccomp applied to disposable child, then direct IPv4, IPv6 and Unix socket creation each returned EPERM before any traffic. Filter denies common socket creation/connection/send/listen operations and io_uring_setup. Synthetic replay still succeeds. | Per-process experimental native syscall filter on observed Linux x86_64; not a complete sandbox, filesystem or IPC boundary, nor qualification on other kernels/architectures |
| Network namespace | Non-root `unshare -Urn -- true` failed with EPERM writing its UID map | No separate user/network namespace established; do not claim namespace-based isolation |
| PostgreSQL fixture | Existing private extracted PostgreSQL 16.16 runtime, fresh non-listening Unix-socket instance, migrations 0001–0003 applied, SQL confirms no TCP listener. Non-superuser non-inheriting research role with only schema USAGE authenticated as itself. Nine read/write, truncate, escalation and authority-function attempts denied with PostgreSQL SQLSTATE 42501. Owner's balance snapshot unchanged; reservation, settlement and event counts remain zero. Server shutdown verified. | Fixture grants only schema usage to deliberately reach ACL checks, not a new production role. The test uses local trust inside a private directory: another process under its owning UID could connect as owner. It proves SQL privilege checks for that role, not secure role identity/authentication or separate workload authority. |

The nine SQL denials covered balance SELECT, sleeve INSERT and UPDATE, reservation DELETE, event TRUNCATE, SET ROLE escalation, reserve, settle and append_event. The current migration functions use SECURITY INVOKER, so a future narrow mutation role must be designed and tested without granting arbitrary financial table writes to research. The migration revocations alone do not qualify an application role. The isolated role check runs as the test driver, not as the kernel-restricted no-socket research subprocess.

On the qualification workstation, the default test initially failed because the harness was absent, then both qualification unit tests passed. Standard discovery reported 220 tests: 176 passed and 44 fixture-dependent skips. Compilation and Git diff checks passed. The dedicated host invocation passed all three kernel socket creation denials, six import denials, the synthetic replay and nine real SQL privilege denials. No third-party destination was probed.

## Outstanding production prerequisites

- Build an independently launched research runtime with only necessary code/data; enforce filesystem access boundaries, distinct OS identities and least-privilege roles; no trade credentials, privileged service endpoints, unrestricted subprocesses, ambient credentials or mutable authorization paths.
- Replace fixture trust with verified role identity and explicit authentication policy; qualify narrowly scoped mutation authority, cross-role direct table/function denial, role impersonation denial, transaction/recovery and immutable audit state.
- Qualify complete OS-enforced egress/IPC boundaries including inherited descriptors, local proxy/MCP paths, other process access, filesystem mounts, service identity and allowed read-only input exchange. The fixture's seccomp socket checks are a measurable small slice, not a claim of complete egress containment.
- Independently test no ability to reach exchange order endpoints, access secrets, change settings, authorize execution or mutate authoritative state through the actual deployed research entry point. Continue synthetic-only input while venue rights and eligibility are unknown.

WP04/G13, release qualification and live authorization remain pending. `LIVE_TRADING_ENABLED=false` and `RELEASE_QUALIFIED=false`.


## Integrated sprint 04 result

The integration candidate extends the isolated package to ten selected modules, including the cost-adjusted synthetic baseline, and checks that nine excluded authority/composite modules cannot be imported. The independently tested PostgreSQL fixture now applies migrations 0001–0005. In addition to the nine original denials, the research role cannot activate a mandate, authorize an intent, consume an authorization or assume the admission role. All thirteen attempts returned SQLSTATE 42501, and the financial snapshot was unchanged. All three kernel socket-creation denials and synthetic baseline replay passed again on the qualification workstation. The three new capability roles are guarded fixture-only roles; no real account identity or tenant access policy has been qualified. The original scope and production limitations above still apply.
