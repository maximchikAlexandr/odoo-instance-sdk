## Why

An expired exception stops both runtime bootstrap and the maintenance workflow that should generate its replacement. Unit cases sharing the checked-in manifest also fail or pass for the wrong reason as the calendar advances.

## What Changes

- Generate and scan a staged Odoo resolution before applying the publication gate. Allow retirement of exception findings resolved by an approved fixed pin and a complete scan of the new lock.
- Keep source-backed runtime fail-closed and allow a reviewed empty or reduced exception set. Preserve scope, owner, expiry and exact advisory equality checks.
- Decouple audit unit inputs from the dated fixture and verify the hash-locked resolution with real Odoo in the existing Linux full tier.
- Replace the direct PyPDF2 requirement with a reviewed fixed pypdf pin in the Linux real-Odoo fixture and verify Odoo's PDF report merge on the installed resolution.
- Keep the existing source, Python, architecture and scanner pins. Route unresolved advisories or required changes to the dependency or exception policy for a separate owner decision.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `real-odoo-e2e-verification` gains a gated dependency refresh and clarifies runtime acceptance of reduced reviewed exception sets.

## Impact

The maintenance workflow, real-Odoo audit/bootstrap scripts, fixture overrides, lock and manifest, pin digests and audit verification tests are affected. The SDK lock remains a separate CI input. Public SDK and CLI contracts, unrelated readiness work and PRs #202/#203 are outside scope.
