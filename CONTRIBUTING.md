# Contributing

Changes should be small enough to review and supported by a repeatable test. Work in a branch, use a descriptive commit message, and open a pull request against main.

Before opening a pull request:

1. Read the relevant work package in the master roadmap.
2. Add a regression test for the change. Keep financial and security tests deterministic.
3. Run the complete local test suite.
4. Update implementation status only for acceptance criteria supported by evidence.
5. Review the diff for credentials, private datasets, account identifiers and generated files.

Use clear, ordinary technical language in code, commit messages and documentation. Do not copy third-party source into this project without verifying its licence.

Never test against a funded exchange account. Changes to risk limits, authorization, or environmental isolation require explicit review. A passing simulation does not authorize deployment.
