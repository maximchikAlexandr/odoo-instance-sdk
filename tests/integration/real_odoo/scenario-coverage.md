## Scenario coverage

- E2E-SM-01..05: image-backed PR smoke; proves orchestration, backup/restore, validation, machine output, and cleanup only.
- E2E-CP-01..15: one stateful source-backed full critical path, executed in order within one serial test.
- E2E-FC-01..04: incorrect password, unreachable source, truncated/incompatible archive, occupied/repeated restore.
- E2E-FC-05..13: catalog restore, password reset, exec/module aliases (E2E-FC-08 covers alias equivalence and tagged Odoo 19 pass/fail/error result counts), deletion, diagnostics, native streams, logs, and cleanup failures.
- E2E-REC-01..03: SIGINT, timeout, and partial-publication cleanup/leak audit.
- E2E-SEC-01..03: secret-canary scan, machine-output/non-zero semantics, and bounded artifact packaging.

The generator SHALL sort by the existing tuple order, not alphabetically, so changes remain reviewable against Click registration and the canonical unit test.
