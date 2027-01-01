## 1. Baseline and dependency proof

- [ ] 1.1 Resolve current `origin/main` in a clean worktree. Reproduce the four named audit unit failures at the diagnosed baseline, inspect the scheduled full-tier failure and record exact revisions, commands and diagnostics. Reconcile any main drift with the approved scope.
- [ ] 1.2 Rerun the pinned scanner on the baseline Odoo lock and recheck fixed releases, compatibility and wheel availability against the pinned source/target. Map each old advisory to the proposed version. Escalate unresolved Pillow/PyPDF2 or other findings with concrete owner decisions before a bundle is promoted.

## 2. Refresh and runtime audit

- [ ] 2.1 Update the existing refresh dispatch to generate from the immutable source and reviewed overrides in private staging before any audit decision on the candidate. Keep the SDK lock check separate. Publish the validated generated bundle only after success and fail with bounded diagnostics and no bundle on error.
- [ ] 2.2 Reuse the pinned scan and manifest validation rules for the exact staged lock. Verify report coverage, exit and manifest identities. Retire only proved fixed entries, preserve retained metadata, and enforce exact findings and live expiry. Permit the approved reduced or empty set in runtime while preserving eligible-package bounds, both committed digest gates and fail-before-provisioning.
- [ ] 2.3 Generate the compatible fixture override/lock/manifest bundle and update the matching pin digests together after validation. Describe the staged workflow, residual-risk stop and full verification in `docs/real-odoo-e2e.md`.

## 3. Regression and acceptance

- [ ] 3.1 Implement clock-independent audit fixtures and specific assertions in `tests/unit/test_real_odoo_cache_audit.py`, including deterministic valid/current, expiry-boundary and expired cases, malformed metadata, reduced/empty acceptance, and the previous scanner, identity and digest regressions.
- [ ] 3.2 Extend the refresh unit tests and workflow assertions in `tests/unit/test_real_odoo_ci_components.py` to cover expired-input generation, successful retirement, exact retained metadata, unknown/missing/drifted or incomplete scan results, scanner exit handling and success-only upload. Keep those tests in the existing offline and compatibility jobs.
- [ ] 3.3 Extend the existing source-backed critical path only for changed dependencies whose Odoo integration it does not already exercise. Verify the exact reviewed hash-lock through public checkout/sync and benign application operations. Keep the current full-tier runner, readiness, lifecycle, budgets and leak audit.
- [ ] 3.4 On the separate published PR revision, collect the refresh result, fresh pinned Odoo-lock scan, normal CI including Linux and macOS, mandatory full-tier result, independent security review and Tester evidence. For an unresolved candidate, record the blocker instead of successful promotion.
- [ ] 3.5 After authorized integration, provide the merged revision and audit/CI evidence to the MYL-651 and MYL-634 owners for their own rechecks.
