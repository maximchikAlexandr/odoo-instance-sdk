# Recover an interrupted Odoo 13 COPY

`EnvironmentResource.recover_command()` and `odcli env recover` finish an
already restored, caller-owned COPY in place. They neither restore nor DROP a
database, change Git, nor start Odoo. Failed/cleanup-failed environments and
already-ready retries are supported; fresh command snapshots must be built
after a successful recovery.

```bash
odcli --project /path/to/primary env recover ENVIRONMENT_UUID \
  --expected-commit EXACT_CLEAN_CHECKOUT_SHA \
  --neutralization-profile odoo13_extended \
  --allow-missing-manifest /path/to/approved-historical-store-fnames.txt \
  --dry-run --format json
# Inspect the plan, then repeat without --dry-run.
```

The missing-file manifest is explicit project authorization, not a wildcard
ignore switch. It contains one `aa/<40 lowercase hex digits>` store_fname per
line. It is captured immutably with the command; omission keeps strict
filestore verification. An unlisted missing file, symlink, traversal, unsafe
root, unreadable file or invalid reference still fails. Missing references are
reported and retained; attachment records and original files are never deleted.

Before mutation, recovery revalidates the adopted project/checkouts and common
Git directory, clean branch/exact SHA and ancestry, private configuration,
restore journal/provenance, database OID and PostgreSQL cluster ownership.
Runtime/other consumers and replacement rollback artifacts are refused.
Provisioning and environment locks serialize recovery. PostgreSQL verifies
the target name/OID and absence of other connections again inside its
neutralization transaction. Failure does not publish a ready lifecycle.

The `odoo13` profile requires installed Odoo 13 `base`, disables cron and
automated actions, outgoing/incoming mail servers, pending mail, payment
acquirers and pending queue jobs when their tables exist. The `odoo13_extended`
profile also disables SMS providers and clears the LimeSurvey endpoint and
credentials in the local copy. Verification precedes writing
`database.is_neutralized=true`, in the same SQL transaction. External SMTP
fallbacks in the generated config are refused. This is a baseline against
automatic external effects, not a network sandbox for arbitrary custom code;
projects with additional connectors need an audited profile extension.

Only after SQL read-back and filesystem/identity checks does the SDK atomically
finalize the retained journal, applied settings and lifecycle and record the
recovery evidence. A subsequent module/HTTP check should use that environment,
then stop it. Planning approval/READY remains owned by the planning verifier.

Odoo 13 does not expose `/web/health`. For a 404 only, the readiness poller uses
the existing version endpoint and accepts a verified Odoo 13 response. It never
uses this fallback to mask a 500 or to accept another unknown legacy version.

Verification: `tests/unit/resources/test_environment_recovery.py`,
`tests/unit/internal/test_health.py`, the CLI leaf/output contracts, existing
filestore security tests, and source-backed recovery/module/HTTP/stop evidence
for UNI-114. No production package is modified in place; build/install the
wheel through the normal package manager.
