## ADDED Requirements

### Requirement: Gated maintenance refresh of the Odoo resolution

The dependency refresh dispatch SHALL verify immutable source and toolchain inputs, resolve reviewed overrides into a private staging lock with hashes, and scan that exact staged lock using the pinned scanner before producing an uploadable candidate. Completion SHALL require matching source, Python, platform, scanner, lock bytes, override versions, package coverage and audit manifest identities. Candidate generation SHALL use read-only repository permissions and SHALL leave tracked files and runtime pins untouched.

#### Scenario: An expired checkout can generate a candidate

- **WHEN** maintenance starts with a checked-in manifest containing an expired entry and verified source and toolchain inputs
- **THEN** the workflow SHALL reach generation and scan of the staged lock without using the expired manifest to authorize any runtime provisioning

#### Scenario: A reviewed fixed version retires an exception

- **WHEN** the staged lock changes an excepted dependency to a reviewed fixed version and the complete scan confirms that all advisories for the old entry are absent
- **THEN** generation SHALL omit that entry from the candidate and preserve the original metadata of all remaining entries exactly
- **THEN** the workflow SHALL publish the generated candidate only after all surviving exceptions and the exact scanner result pass validation

#### Scenario: Invalid or unapproved data blocks candidate upload

- **WHEN** the staged inputs or scan are missing, malformed, incomplete, drifted, inconsistent with the scanner exit status, or contain an unapproved finding, an unexplained missing finding or an expired retained entry
- **THEN** refresh SHALL exit unsuccessfully, report bounded sanitized diagnostics and SHALL NOT upload an installable bundle or update the reviewed pins
- **THEN** a remaining finding requiring new policy or a changed source/dependency contract SHALL be returned for an explicit owner decision while the gate remains closed

## MODIFIED Requirements

### Requirement: Live audited Python resolution gate

Before provisioning any source-backed full-tier resource, the immutable pin manifest SHALL contain the exact scanner distribution pin `pip-audit==2.10.1` alongside the pinned Odoo/Python/platform hash-lock digest and audit-report digest. Bootstrap SHALL verify those values, invoke that exact scanner distribution against that exact lock, and fail unless the scanner completes successfully with parseable machine output. The gate SHALL normalize package names, retain exact versions and advisory identifiers, deduplicate tuples, and require exact set equality between scanned `(package, version, advisory ID)` tuples and the audit report's non-expired reviewed exceptions. The checked-in report SHALL require a non-empty owner, bounded scope and rationale, valid expiry date, exact package/version, and non-empty advisory set for every exception.

#### Scenario: Pinned scanner failure stops before provisioning

- **WHEN** the scanner distribution differs from the manifest value `pip-audit==2.10.1`, execution fails, output is malformed, or the scanned lock/digest differs from the pinned input
- **THEN** bootstrap SHALL fail before creating a run id, cache mutation, process, container, network, volume, port, database, filestore, worktree, XDG root, or catalogue record

#### Scenario: Scanner and reviewed exceptions are exactly equal

- **WHEN** the scanner returns a canonical tuple absent from the reviewed exceptions, an exception tuple is absent from scanner output, or a package/advisory appears at a different version
- **THEN** bootstrap SHALL fail and report only sanitized bounded tuple differences
- **THEN** no unknown advisory, stale/missing exception, or version mismatch SHALL be accepted by updating only the report digest

#### Scenario: Exception metadata is valid and current

- **WHEN** an exception has a malformed or expired date, empty owner/scope/rationale/advisory set, duplicate tuple, or malformed package/version/advisory value
- **THEN** bootstrap SHALL fail before provisioning even when the audit-report SHA-256 matches the pin manifest

#### Scenario: Approved scan permits provisioning

- **WHEN** the pinned scanner succeeds and its canonical tuple set exactly equals all valid non-expired reviewed exception tuples
- **THEN** bootstrap SHALL record scanner/lock/report identities and the equality result in bounded evidence before provisioning proceeds

#### Scenario: A reviewed reduced exception set permits provisioning

- **WHEN** the pinned report contains a reduced or empty exception list after approved retirement, and the current pinned scan exactly matches that reviewed list
- **THEN** bootstrap SHALL apply the same digest, scanner, tuple and metadata gates and accept the reduced list without requiring retired packages to have exception entries
- **THEN** the supported full-tier path SHALL install the matching reviewed lock with hash verification through the existing public checkout and synchronization contract
