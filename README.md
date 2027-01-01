# odoo-instance-sdk

[![CI](https://github.com/maximchikAlexandr/odoo-instance-sdk/actions/workflows/ci.yml/badge.svg)](https://github.com/maximchikAlexandr/odoo-instance-sdk/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)

`odoo-instance-sdk` gives Odoo 19 developers one typed Python API and one
CLI, `odcli`, for repeatable local environments. It manages Git worktrees,
Python environments, Odoo processes, databases, an optional SDK-owned
PostgreSQL cluster, backups, and local observability without hiding the
underlying Odoo and PostgreSQL tools.

## Concepts

- A **Project** is a repository with an `.odcli/project.toml` manifest that
  declares Odoo, Python, database, and runtime defaults.
- An **Environment** is a registered development checkout: its own worktree,
  generated config, Python environment, port, and database policy.
- An **Odoo instance** is the typed SDK handle for one local or remote Odoo
  endpoint and its process and database operations.
- A **PostgreSQL cluster** is either an external cluster reused by the project
  or an SDK-owned Docker Compose cluster with explicit image trust.

## Requirements and installation

Use Python 3.12 or newer. Git and `uv` are needed for environment workflows;
Docker Compose is needed only for SDK-owned PostgreSQL, and Node.js is needed
only when developing the bundled dashboard.

The package is not published on PyPI yet. Install `odcli` as a user-level uv
tool directly from GitHub:

```bash
uv tool install "odoo-instance-sdk @ git+https://github.com/maximchikAlexandr/odoo-instance-sdk.git"
odcli --help
```

For the monitor dashboard, install the optional extra in a project environment:

```bash
uv add "odoo-instance-sdk[dashboard] @ git+https://github.com/maximchikAlexandr/odoo-instance-sdk.git"
uv run odcli monitor
```

## CLI-first quick start

Run these commands from the Odoo project repository. `init` writes the project
manifest. For an agent-ready self-contained bootstrap, opt in to primary venv
preparation with `--venv`; the resolved `--python` value selects creation and
the validated interpreter inside that venv drives later Compose/Odoo bootstrap.
The main checkout can still run directly from the project context.

```bash
odcli init --odoo-bin ./odoo/odoo-bin --python 3.12 --config ./odoo.conf
odcli init --odoo-bin ./odoo/odoo-bin --python 3.12 --venv .venv --config ./odoo.conf
odcli init --addons-root ./addons --server-wide-module web
odcli prepare-venv --python 3.12 --venv .venv  # refresh/recovery path
odcli doctor
odcli run --dry-run
odcli run
odcli env create PROJ-123 --dry-run
odcli env create PROJ-123
odcli --env PROJ-123 run -- --dev=reload
odcli --env PROJ-123 logs
odcli env ls
```

`odcli run` resolves context in this order: an explicit `--env`, then an exact
registered worktree, then an explicit `--project` or the nearest initialized
project manifest upward from the current directory. A
project run reads Python, `odoo-bin`, source config, working directory, port,
database, and default run arguments from `.odcli/project.toml`; it does not
create an environment or add the main checkout to `odcli env ls`.

Project-local child variables may be placed in `.odcli/.env`. The file is
ignored by Git, must be owner-readable only (`0600` or another mode with no
group/other bits), and uses a deliberately small grammar: `KEY=value`,
literal single quotes, or double quotes with only `\\`, `\"`, `\n`, `\r`, and
`\t` escapes. Blank/comment lines and empty values are supported; shell
expansion, `export`, duplicate keys, and malformed quoting are rejected.
Secrets shared across projects belong in the owner-only user dotenv at
`<ODCLI_USER_ROOT>/.env` (default `~/.odcli/.env`); project secrets stay in
`.odcli/.env`. For `ODCLI_ADMIN_PASSWORD`, selection is process environment,
then the selected project's `.odcli/.env`, then the user `.env`. The process
environment is never changed. Ordinary project values are scoped to Odoo
children; Git, PostgreSQL, Docker, editors, package tools, and other children
retain their purpose-built environments.

`ODCLI_TEST_MASTER_PASSWORD` is a restore-only secret input. It is consumed
before child creation, removed from every child environment, and never written
to plans, logs, diagnostics, fingerprints, or structured output.
`ODCLI_ADMIN_PASSWORD` is the administrator password for
`db reset-admin-password`, restore with `--reset-admin-password`, and COPY
replacement. Interactive Rich mode prompts twice with hidden input; JSON, TOON,
and `--dry-run` never prompt. Non-interactive mode reads the process
environment, then the selected project's `.odcli/.env`, then
`<ODCLI_USER_ROOT>/.env`. The secret never appears in argv, shell history,
manifest, catalog, plan, Rich/JSON/TOON output, logs, or exception text; the
result reports only the fact and provenance (`prompt` or `environment`). A
missing project or user `.env` is valid; unreadable, insecure, or malformed
files fail before work and report only the path (and parser line where
applicable).

With `--postgres compose`, init also writes the effective project runtime config
to `.odcli/odoo.conf` with owner-only permissions. It is derived from the
source config without changing its bytes, binds Odoo to the SDK-owned cluster,
and keeps the cluster password out of the manifest and command output.

Self-contained setup in one command uses the additional `init` options below.
They fill `[test_instance]`, select generated `.odcli/odoo.conf` as the
effective local `source_config` under `--local-config`, create `.odcli/.env`
with `ODCLI_TEST_INSTANCE_ORIGIN_PINS` and an empty `ODCLI_TEST_MASTER_PASSWORD=`
under `0600`, and record `data_dir` as `{project_root}/.odcli/filestore` for
Compose-owned filestore provenance. A blocking completeness check lists missing
groups before any write; re-running `init` without test-instance options
preserves an existing valid `[test_instance]`. Interactive Rich mode offers
cancel-vs-partial confirmation when setup is incomplete; `--no-input` fails with
`init_incomplete` unless `--allow-partial` is explicit. `--dry-run` shows
manifest/config/dotenv ActionSteps without writes, secret generation, cluster
mutation, or prompts:

```bash
odcli init --odoo-bin ./odoo/odoo-bin --python 3.12 --postgres compose \
  --test-url https://odoo-test.example --test-branch main --local-config --dry-run
odcli init --odoo-bin ./odoo/odoo-bin --python 3.12 --postgres compose \
  --test-url https://odoo-test.example --allow-partial
```

`odcli --version` appends the first seven characters of a PEP 610 VCS
`commit_id` when the installed package was built from a Git URL; wheel/sdist
installs without `direct_url.json` keep the package version only.

Global selectors such as `--project` and `--env` belong before the subcommand.
Exact flags are intentionally delegated to executable help, for example
`odcli env create --help`. Structured output is leaf-local, not a root command
promise: commands that support it expose `--format rich|json|toon`. The former
`--json` compatibility option is removed and fails before resolution; use
`--format json`. Supplying `--json` with `--format json` is rejected before
resolution. Eligible bounded machine-readable leaves also support typed
`--fields a.b,c` projection with an explicit JSON or TOON format. The field
schema comes from that leaf's typed result, and Rich output is never
field-filtered. TOON is the compact structured form.

For a resolved command that supports bounded JSON or TOON output, ordinary
usage errors such as an invalid number, range, or `--fields` path, and a missing
required argument, return one sanitized `usage_error` document with exit code
`2`. Unknown commands and formats, plus raw-streaming commands, retain Click's
native error output. Expected invalid-source and filesystem-access failures
are reported without tracebacks or secret values. `env show` resolves its
selector from the local catalogue before collecting metrics and samples only
the selected project. Metadata commands such as `odcli --help` and
`odcli --version` defer operation-only imports. Use `-h` or `--help` at the
root, group, and leaf levels; executable help includes examples and constraints
for `init`, `env create`, `db restore`, `run`, `exec`, and `test`.

To enter a registered environment worktree, use ordinary shell command substitution: `cd "$(odcli env path <environment>)"`.

All bounded mutating or process-backed leaves support the same inspect-first
shape: add `--dry-run` to render the captured typed plan, then omit it to run
the command. The preview contains ordered process/action steps, redacted
arguments and stdin, planning observations, warnings, classifications, and a
fingerprint. A preview never launches a process, prompts, or mutates the
workspace, except for `update`: its read-only resolver and preflight may run
to freeze the exact target before the install/migration plan is rendered.
Those mutation steps remain inert. See [execution boundary and CLI inventory](docs/execution-boundary.md)
for the complete eligibility table and the intentionally narrow exceptions.

Rich previews show the exact sanitized captured commands in execution order;
identified progress lines use the captured step ID, operation, target, elapsed
time, and process exit status. Absolute timestamps in Rich output are rendered
in the invoking user's local timezone; JSON and TOON retain the original
UTC/ISO-8601 values. For example:

```bash
odcli env create PROJ-123 --dry-run
odcli db restore 01234567-89ab-cdef-0123-456789abcdef --dry-run
odcli db restore --file ./backup.zip --target restored_db --dry-run
odcli db restore --complete restored_db --dry-run
```

### Lifecycle and recovery contracts

The current release includes the nine GitHub #61 contracts below. They all
reuse the existing captured-command, catalogue, locking, redaction, and
confirmation boundaries:

- Owned `env create --create-venv` runs one bounded `<python> <odoo-bin>
  --help` readiness probe before `ready`; shared runtimes do not receive that
  probe.
- COPY `env rm` drops only the proven target through guarded PostgreSQL
  ownership checks, does not depend on an Odoo listener or HTTP-port state, and
  retries retained `cleanup_failed` evidence idempotently.
- Canonical aliases (`env create|ls|rm`, `backup ls|inspect|rm`, `db ls|rm`,
  `postgres ps`, `resource ls`, and `module ls`) are the same Click operations
  as their retained spellings, with one command ID and one output contract.
- Monitor schema v4 exposes one nullable `memory_bytes` value: Darwin uses
  validated physical footprint and other supported platforms use the existing
  RSS total. Rich, JSON, TOON, OpenAPI, and the dashboard read that same field.
- Success and failure documents preserve the resolved `dry_run` value; a
  preview never launches a child, prompts, or mutates state, except that
  `update` may run its read-only resolver and preflight before showing the
  inert install/migration plan.
- `odcli db restore BACKUP_UUID --replace` replaces only a selected stopped
  COPY environment. Ordinary `db restore` also accepts `--file PATH` for a
  caller-owned Odoo ZIP; exactly one of `BACKUP_UUID` and `--file` is required,
  and `--replace` remains catalogue-only. Both sources preserve the exact
  target and environment identity, use matching database/filestore
  provenance, support the existing `--reset-admin-password`, and retain
  sanitized retry evidence on incomplete compensation.
- If restore import, verification, filestore restore, and neutralization finished
  but administrator reset or default publication failed, inspect
  `odcli db restore --complete TARGET --dry-run` before retrying. Completion
  requires a project-owned target with a non-null checkpoint. Optional module
  repairs use repeated `--update-module MODULE`; modules are never inferred.
  Legacy incomplete rows remain on the existing guarded reimport path.
- Top-level `odcli stop` validates the persisted owner and the secret-free
  launch identity captured when the runtime started, plus live executable,
  argv, create time, cwd, config, and (on POSIX) process-group identity.
  Checkout/configuration drift remains stoppable; legacy live rows without a
  captured identity fail closed with sanitized diagnostics.
- Ticket Allocation accepts a tracker-shaped key such as `PROJ-123`, allocates
  the next never-reused branch from local refs, catalogue history (including
  removed rows), and recorded `origin` heads, then creates it from the selected
  `--base` without fetch, ticket validation, or network configuration.
- Applied settings are versioned, normalized, and secret-free. `odcli doctor`
  reports field-specific `in_sync`, `drifted`, or `unknown` results without
  repairing or mutating anything; dependency and managed-config formatting
  that is semantically unchanged remains synchronized.

### Resumable project lifecycle recovery

Compose initialization is resumable. If an identical `odcli init` previously
published its manifest and generated config but stopped before the owned
cluster or SQL-proven `tmp` bootstrap completed, the identical retry reruns
the captured cluster/bootstrap verification. A complete retry is a true
no-op: it verifies the existing postconditions and does not recreate `tmp`.
The machine envelope keeps the requested `dry_run` value (`false` for a real
no-op), and image trust, cluster identity, and SQL checks remain fail-closed.

A restore that fails after PostgreSQL creates its selected target is reported
as an `incomplete` binding only when the captured post-failure probe proves
that exact database in the active SDK-owned cluster. The failure and
`odcli db ls --format json` inventory expose that state without treating it as
ready, successful, or a project default. `odcli db rm TARGET --yes` or a
supported retry may reconcile it only after the existing execution-time
cluster, endpoint, source, volume, active-use, and filestore guards pass;
unknown or unrelated databases remain protected.

When a successful preparation switches `default_source_database`, the
project manifest and project-owned `.odcli/odoo.conf` are updated together,
including `db_name` and `dbfilter`. A user-managed source config is never
rewritten. Each file replacement is atomic and ordinary write failures are
compensated; an operating-system crash can still occur between the two
replacements, so the next init or preparation repairs detectable drift.

`.localhost` browser-session isolation is separate research and is not part of
this delivery. Use `odcli env show` for a focused selected-environment
projection, and use `odcli doctor` for read-only drift diagnosis.

### Forget or purge a project

`odcli remove` (also `odcli rm`) removes a project registration without deleting
anything. It refuses while a runtime, publication, active environment, or
cleanup-in-progress resource would become hidden; stopped databases, backups,
source, configuration, secrets, and Compose volumes remain owned and can be
recovered by the full project id.

Use `--project PATH` for an existing canonical checkout or `--project-id ID`
when the source directory is missing. A purge requires `--purge` and the exact
token `<project-root-name>:<full-project-id>` through `--confirm-project`;
`--yes` is not a substitute. `--dry-run` never prompts or mutates and shows the
same bounded delete/retain plan later consumed by execution.

Purge stops and unpublishes owned runtimes first, then removes environments and
only deletes resources with proven exclusive SDK ownership. Shared or remote
databases, filestores, backups, Python environments, repositories, Docker
images, external clusters, caller-managed checkouts, unknown files, and
symlink escapes are retained with a reason. Partial failures leave the project
registered with completed, retained, and remaining actions; retry with the
full id. The project is marked forgotten only after required actions finish.
Successful `odcli init` on the retained canonical project reactivates the same
catalogue identity instead of creating a duplicate.

`odcli env create` (also spelled `odcli env checkout`) accepts a Ticket key
(for example `PROJ-123`) rather than a branch name. It reserves `PROJ-123` or
the next unused `PROJ-123_N` from local refs, retained catalogue history
(including removed environments), and current `origin` heads, then creates
the worktree from the selected `--base`. The generated environment name is
`<project>:<resolved-branch>`; the CLI does not expose a separate `--name`
override. Both spellings are the same Click operation and no external tracker
client is contacted.

Catalogue lists are project-scoped by default. Use `--all-projects` when a
global result is intended, for example `odcli backup ls --all-projects` or
`odcli resource ls --all-projects`; Rich tables format byte values for
people while JSON/TOON retain exact integer bytes. Project HTTP endpoints use
the same precedence everywhere: explicit override, `preferred_http_port`,
OdCLI's persisted `assigned_http_port`, the effective `odoo.conf`, then port
8069. A real main-project run reuses a free automatic assignment or selects a
replacement when it is occupied; an occupied `preferred_http_port` fails
without changing the pin. Preview does not persist an assignment. Older SDK
versions with strict manifest parsing may require removing `assigned_http_port`
before rollback.

## Common workflows

### Tests, modules, dependencies, translations, and VS Code

```bash
odcli test --changed
odcli inspect model res.partner --format toon
odcli inspect field res.partner email --format json
odcli inspect ref base.user_admin --format toon
odcli test sale --profile
odcli module ls
odcli module update sale
odcli module test sale
odcli deps verify
odcli translations export sale
odcli vscode generate
```

`test --changed` selects add-ons from the Git diff. Module commands provide an
explicit module-oriented path; dependency verification, translation export,
and VS Code generation remain separate inspectable operations. `odcli debug`
attaches one headless debugpy session to a ready environment whose recorded
interpreter already has debugpy installed. The session requires `workers = 0`
and no reload, keeps running after the command returns, and is removed by
`odcli debug stop`. Ctrl+C cancels only the current wait. `odcli debug eval`
executes arbitrary code in that trusted local Odoo process.

When a module update fails behind a long startup log, `module update` prioritizes a valid
nonce-framed `user_error` or `finalization_error` payload and otherwise falls
back to a bounded redacted tail of `stderr`, not the first characters. Rich,
JSON, and TOON return the same stable error code and safe details.

Inspection resolves the selected environment or initialized project using the
same root context rules as other commands; an explicit root `--env` keeps
precedence. The three `inspect` leaves use the configured headless Odoo shell
and roll back their transaction, so no Odoo HTTP server is required. A valid
missing model, field, or XML ID returns `exists: false` with null discovered
metadata. Inspection exposes bounded model/field metadata and XML-ID identity
only; it does not dump record values, write data, run SQL, or traverse relations.

Test profiling is opt-in and uses the native per-test duration and SQL-query
statistics from the same Odoo 19 test-runner result. Entries sort by duration
descending, then test ID. Without `--profile`, the ordinary test result is
unchanged. Profiling adds no history, thresholds, or custom profiler.

### PostgreSQL trust and lifecycle

An SDK-owned cluster will not start an unapproved mutable image.
`odcli init --yes` approves the selected image after resolving its exact digest
and continues initialization in one invocation. Interactive init asks for consent
when the digest is not already approved. Dry-run does not resolve or approve images.
Standalone approval and lifecycle operations remain available:

```bash
odcli postgres approve-image
odcli postgres up
odcli postgres ps
odcli postgres stop
```

External PostgreSQL remains externally managed; `status` reports it but `stop`
does not take ownership of it.

### PostgreSQL diagnostics and native `psql`

Diagnostics resolve the selected environment/database before any process is
planned.  When no database is given, a registered worktree binding or one
unambiguous project default is used; an ambiguous or missing binding fails
before spawn.  The read-only leaves share one typed transport:

```bash
odcli db locks --format json
odcli db stats --format toon
odcli db bloat --exact-max-scan-mb 64
odcli db init-monitoring --yes
odcli psql -c 'SELECT current_database();'
```

`locks` reports only waiting sessions and their real blocker relationships.
`stats` exposes cumulative read/hit/scan counters and numeric byte values;
optional cache data may be `null` when the capability is unavailable.
`bloat` starts with bounded estimates and performs bounded exact checks only
when requested (the default exact scan budget is 64 MiB).  Partial extension
capabilities and privilege failures remain closed, cumulative warnings rather
than hidden output.  JSON and TOON are equivalent projections of the same
typed document; progress and debug text never contaminates stdout.

`init-monitoring` is the only mutating diagnostic and requires `--yes`; its
dry-run plan is inert and never creates an extension.  Initialization is
available only for SDK-owned clusters and reports installed, already-present,
or explicitly skipped extensions.  External clusters reject mutation before
planning.  Native `psql` is deliberately different: it accepts only the
native passthrough arguments, keeps the bound host/user/database identity,
removes ambient `PGOPTIONS`, and inherits terminal streams, history behavior,
signals, and native exit status.  Do not pass document-format options to a
normal interactive `psql`; `--dry-run` is the plan-only exception and redacts
credentials.

To remove a database, use the CLI-private, cluster-bound operation:

```bash
odcli db rm feature_customer_credit --dry-run
odcli db rm feature_customer_credit --yes
odcli db rm feature_customer_credit --force-connections --yes
```

The dry-run checks the exact database name, protected `postgres`/`template0`/
`template1` names, template/default status, and active sessions without
connecting to Odoo or mutating the catalogue.  A normal Rich invocation asks
for confirmation; `--format json` and `--format toon` require `--yes` and never
prompt.
`--force-connections` terminates sessions belonging only to the exact target.
Remote instances, configured defaults, and template databases remain refused.

For a self-contained, stopped SDK-owned Compose project, the supported cleanup
for the database created by initialization is:

```bash
odcli db rm tmp --force-default --yes
```

This succeeds only when the current lifecycle record proves that this
invocation created and readied `tmp`, the active cluster and Compose labels
still match, and no environment, runtime, or unforced session uses it. A
pre-existing or legacy `tmp`, an external or active cluster, mismatched
identity, or a later `restored`/`dropped` event remains refused. Add
`--force-connections` only when terminating sessions on that exact database is
intentional. Restore-origin databases keep their existing exact restore
provenance and cleanup rules; readiness alone never adopts ownership.

`backup rm`, `db rm`, and `env rm` accept variadic multi-target arguments.
Each target is resolved and previewed independently before any mutation; a
dry-run lists every target's plan. Any guarded failure during resolution or
preflight aborts before mutation; once execution starts, prepared targets are
attempted in order, failures are reported in the ordered aggregate result, and
the command exits nonzero without silently skipping targets or claiming rollback:

```bash
odcli db rm feature_a feature_b --dry-run
odcli backup rm UUID1 UUID2 UUID3 --yes
odcli env rm PROJ-123 PROJ-456 --dry-run
odcli env rm PROJ-123 --force-connections --yes
```

`env rm --force-connections` terminates sessions on the exact COPY database
being removed and routes through the same guarded PostgreSQL drop path as
`db rm --force-connections`. Without the flag, COPY removal stays fail-closed
and the error names `--force-connections`; `odcli stop` remains the
non-terminating alternative.

### Prepare a project database

COPY provenance accepts a pinned commit SHA or `origin/<backup-branch>` when
local Git evidence places the selected commit and backup branch tip on one
linear ancestry chain. The fetched `origin` branch takes precedence over a
stale local branch. A planning HEAD containing only `openspec/` changes from
the common branch ancestor is also accepted after the remote branch advances.
Missing refs, unrelated histories, diverged runtime changes, and different
named branches remain mismatches. Adoption checks the adopted checkout's Git
repository, preserves the explicit base and resolved SHA, and never moves refs.
Branch provenance establishes lineage, not the exact commit of a backup snapshot.

Database refresh can use a pinned remote test instance while keeping its
master password outside the manifest. This complete example refreshes backups
older than 24 hours and verifies branch provenance against `main`:

```toml
[project]
default_base_ref = "main"
refresh_after_hours = 24.0

[test_instance]
base_url = "https://odoo-test.example"
git_branch = "main"
```

`test_instance.database` is optional. When it is absent, remote refresh
preflight selects exactly one remote database through the existing HTTP list;
zero, many, or unavailable lists fail before download with distinct actionable
errors. An explicit `database` in the manifest or on `init --test-database`
takes priority and does not require list availability. The auto-detected name
appears in plan/result and backup provenance but is not written back to
`project.toml`.

```bash
odcli --env feature/customer-credit db refresh
ODCLI_ADMIN_PASSWORD='from-secret-store' odcli --env feature/customer-credit db reset-admin-password
```

Refresh follows the environment's configured database policy. Destructive
database operations are local-only and validate provenance before mutation.

For two independent remote sources, keep only their non-secret connection
metadata in the project manifest and provide passwords through the existing
dotenv or process environment:

```toml
[remote_instances.lab]
base_url = "https://lab.example"
database = "lab"
git_branch = "main"

[remote_instances.staging]
base_url = "https://staging.example"
database = "staging"
git_branch = "staging"
```

```bash
odcli init --remote lab https://lab.example main
odcli remote ls
odcli remote add staging --url https://staging.example --branch staging
ODCLI_REMOTE_STAGING_MASTER_PASSWORD='from-secret-store' \
  odcli --project . db refresh --remote staging --dry-run --format json
odcli remote update staging --branch release/19
odcli remote remove staging
```

`init --remote NAME URL GIT_REF` registers a named source during initialization,
so no subsequent `remote add` is needed for that source. The existing explicit
form `init --remote NAME URL DATABASE GIT_REF` remains supported; forms can be
mixed for multiple sources. Re-running init without `--remote` preserves them.

The named source's `database` field and `remote add --database` are optional.
Omitting them defers selection to `db refresh --remote NAME`: a single exposed
database is selected automatically; an empty, ambiguous or unavailable list
fails before download. An explicit name bypasses listing. Adding a remote,
including dry-run, does not contact the server. COPY checkout planning requires
an explicit database or a retained backup selected with `--backup`; download
first with `db refresh --remote NAME` when using automatic discovery.

The derived keys are `ODCLI_REMOTE_LAB_MASTER_PASSWORD` and
`ODCLI_REMOTE_STAGING_MASTER_PASSWORD`; values are never accepted as CLI
arguments or written to the manifest. Legacy origin variables are ignored and
do not need to be migrated. `--remote` selection is exact: there is no
ordering or project-default fallback.

### Backups, restores, and retained-resource diagnosis

Backup point commands use the exact full UUID and do not require an Odoo
worktree context. List or inspect retained records before a mutation:

```bash
odcli backup ls --format toon
odcli backup inspect 01234567-89ab-cdef-0123-456789abcdef --format json
odcli backup validate 01234567-89ab-cdef-0123-456789abcdef --format json
odcli backup rm 01234567-89ab-cdef-0123-456789abcdef --dry-run --format json
```

Restore previews are immutable. Rich mode confirms only after all preflight
checks; machine formats require `--yes` and never prompt. Long restores in
Rich mode publish real stages — backup preparation, auxiliary Odoo startup,
database restore, created-database verification, filestore restore, requested
administrator reset, and project default switch — with elapsed time and a
heartbeat during blocking actions without child stdout. Percent is shown only
when streaming dump or filestore bytes provide a trustworthy total. On error,
the safe primary cause and the last stage id are preserved. JSON and TOON keep
the existing single-document contract; terminal progress does not pollute
machine stdout. A restore switches the project default only after the database,
postcondition, audit, and optional administrator reset succeed. On interruption
or a later failure, the backup and any already-confirmed database are retained;
failure documents include sanitized UUID/target/state context and Ctrl-C exits
with `130`.

COPY can acquire one named source or reuse one retained UUID without contacting
the remote again:

```bash
odcli env checkout PROJ-123 --db-mode copy --remote staging --base staging
odcli env checkout PROJ-123 --db-mode copy --backup 01234567-89ab-cdef-0123-456789abcdef --base staging
```

The resulting database and filestore remain local and independently writable;
the source name, origin, database, declared branch, resolved local commit, and
backup UUID are retained as provenance. Before marking COPY ready, the SDK
checks that each bounded file-backed attachment query resolves to a regular
file inside the target database filestore; databases without file-backed
attachments are valid. A declared branch is metadata, not proof of the code
deployed on the remote. Existing `stop`, `env rm`, and recovery commands remain
the composition surface for lifecycle cleanup.

Environment-bound detached launches may wait for the exact owned runtime and
listener to become ready. Readiness is opt-in, bounded, and fails closed when
ownership cannot be proven:

```bash
odcli --env feature/customer-credit run --detach --wait-ready --readiness-timeout 60
```

The timeout is valid only with `--wait-ready`, `--detach`, and root `--env`.

Retention settings live in the user-level `user.toml`, not in project
manifests. Automatic pruning is disabled by default. Inspect or update the
policy, protect an archive, preview candidates, then apply a confirmed prune:

```bash
odcli backup retention
odcli backup retention --days 14 --auto
odcli backup pin 01234567-89ab-cdef-0123-456789abcdef
odcli backup unpin 01234567-89ab-cdef-0123-456789abcdef
odcli backup prune --dry-run --format json
odcli backup prune --yes --format json
```

Pruning protects pinned, busy, referenced, unresolved-recovery, and newest per
historical source-group archives. Unknown or external files are skipped. A
caller-owned local archive without a catalog row is outside retention. Automatic
maintenance runs only once after a successful outer backup, refresh, restore,
or checkout; a maintenance failure is reported as a warning and does not tell
callers to repeat the primary operation.

The read-only resource projections inspect retained backups, databases,
environments, logs, filestores, and owned volumes without reconciliation or
deletion:

```bash
odcli resource ls
odcli resource ls --format json
odcli resource doctor --format toon
```

Logical database bytes are not host-reclamation claims. Unknown ownership,
unavailable probes, crash-left `.part` files, and cleanup failures remain
visible with sanitized paths and recommendations. `resource ls` and
`resource doctor` never add, repair, delete, or reclassify lifecycle state.

### Storage migration and absolute paths

Global SDK state lives below `~/.odcli/`: configuration, the SQLite catalogue,
environments, projects, backups, locks, and pgAdmin data share this root. The
catalogue schema is managed by Alembic migrations; the first
catalogue-backed operation runs one locked, journaled migration from legacy
platformdirs locations and stamps the schema revision. A conflicting
destination or interrupted stage keeps the source data and journal so the next
invocation can report the exact problem and retry safely; sources are removed
only after verification. The repository-local `.odcli/` project manifest and
generated config are not part of this migration.

Global storage paths and machine-readable output retain absolute paths. Human
Rich tables may shorten paths beneath `HOME`, but `odcli env path` always emits
the absolute worktree path for safe shell navigation. Do not copy a displayed
`~` shorthand into JSON or use a project-local `.odcli/` path as global state.

### Exact-revision numbered tools and hot fixes

Numbered management is deliberately private developer service tooling. The
checked-in `scripts/odcli_agent_tools/numbered_tool.py` wrapper validates the
trusted canonical interpreter and installed repository provenance before
calling the package-owned coordinator. Its machine-readable create, list,
inspect, and remove results contain bounded identity evidence and never secrets.
The public `odcli` command tree has no numbered-management group. Ordinary
OdCLI use and reviewed hot-fix unblocking stay in
`.agents/skills/odcli-autonomous-work`; repository developers use the separate
`.agents/skills/odcli-developer-work` instructions.

`odcli-N` and the reviewed `odcli-fix-<issue>` skill workflow use the same
installation, provenance, selector probe, manifest, launcher lock, inspection,
and fail-closed removal implementation. Their policy adapters differ only in
numbered replacement versus hot-fix review, merge, ancestry, branch, and
retirement gates. A fresh alternate root is absent until first use and never
copies canonical, legacy, numbered, or neighboring state. The process `HOME`
is unchanged, so Git, SSH, uv, and unrelated user configuration remain shared.

A failed provenance or selector check leaves no published launcher.

User-root isolation covers OdCLI-managed SQLite catalogues, configuration,
backups, environments, project runtime state, locks, bug reports, and
migration/update journals. Each numbered identity is additionally bound to an
independent checkout and SDK-owned Python environment; the caller supplies
distinct databases, filestores, and HTTP ports. Only the PostgreSQL server,
read-only Odoo source, and source backup may be shared.

### Module, translation, and Git workflows

Module discovery reads safe literal `__manifest__.py` files on demand; it does
not execute manifests or maintain a second module index. The first configured
add-ons root wins, shadowed modules are reported, dependencies are ordered
deterministically, and changed-module updates reuse the Git diff snapshot:

```bash
odcli module info sale
odcli module where sale
odcli module deps sale
odcli module install-order sale
odcli module update --changed --dry-run
```

Translation export remains a separate operation. It optionally captures the
absolute `msgfmt` executable with generated PO input and `LC_ALL=C`; missing
`msgfmt` is a typed unavailable result, not a Python dependency or an implicit
installer. Dry-run is inert and publication remains atomic:

```bash
odcli translations export --module sale --language en_US --dry-run --format json
```

Git operations are staged-only where applicable and use the shared immutable
plan boundary. Project-aware `git commit` retains its Odoo policy and accepts a
verified member identity without `--repo`, including registered native
checkouts that have no local manifest; use `--tag` to retain the explicit Odoo
commit prefix. Explicit `--repo`/`--member-id` selects the generic GitLab
workflow without `odcli init`. For every `--member-id` option, get the person's
Multica account `user_id` from `multica workspace member list --output json`;
the membership-row `id`, an agent ID, or a squad ID is not interchangeable.
Generic commit subjects are repository-neutral, while `git sync` fetches and
rebases before an optional same-name HTTPS publication. Use `--dry-run` before
mutation; a stale remote lease or conflict fails without an automatic retry:

```bash
odcli git commit "describe the staged change" --ticket PROJ-123 --dry-run
multica workspace member list --output json  # copy the person's user_id as MEMBER_USER_ID
odcli git commit "describe the staged change" --member-id MEMBER_USER_ID --tag IMP --dry-run
odcli git check --base main --format json
odcli git rename-branch ICODE-91 --dry-run
odcli git absorb --dry-run
odcli git sync --base main --push --dry-run
```

For a generic GitLab repository, credentials are selected by the exact member
`user_id` and HTTPS host. Store the non-secret mapping at
`~/.odcli/credentials/gitlab-credentials.toml` and the owner-only token value
in `<ODCLI_USER_ROOT>/.env` (default `~/.odcli/.env`). Each TOML mapping
contains exactly `user_id`, `host`, `login`, and `token_key`; the token key must
match an `ODCLI_GITLAB_TOKEN_*` entry. The former
`~/.odcli/credentials/.env` token file is compatibility-only: OdCLI warns when
the old file supplies the selected token (old-only or equal values) and rejects
conflicting old and new values. Move token entries to the recommended user
`.env`; do not keep duplicate secrets. The command verifies `/api/v4/user`
before Git or GitLab mutation and never writes credentials into an origin URL.

```bash
odcli git clone https://gitlab.example/group/repository ./repository \
  --branch dev --recurse-submodules \
  --member-id MEMBER_USER_ID --yes
odcli git commit "describe the staged change" --repo ./repository \
  --member-id MEMBER_USER_ID --yes
odcli git sync --repo ./repository --member-id MEMBER_USER_ID \
  --base main --push --yes
odcli git mr create --repo ./repository \
  --member-id MEMBER_USER_ID --target main \
  --title "Review the change" --description-file ./description.md --yes
```

`--branch` selects the initial branch before submodule discovery. Omit it to use
the remote default branch. On an existing checkout, a supplied branch must
match the current attached branch; retry never switches or resets it.

For repository A and a superproject B, clone A directly and clone B with
`--recurse-submodules`; submodule synchronization operates only on the selected
checkout. Recursive retry validates every submodule host before issuing a
credential, initializes only missing submodules, and never stages or commits B's
gitlink. The workflow intentionally has no GitHub support, no implicit
initialization, no standalone `push` command, and no hidden superproject
publication. Uploaded MR images remain outside Git and are digest-idempotent.

### Automation and shell access

```bash
odcli --env feature/customer-credit eval 'env.user.search_count([])'
odcli --env feature/customer-credit exec scripts/check_data.py
odcli --env feature/customer-credit shell
odcli --env feature/customer-credit logs --follow
```

The interactive shell requires an interactive TTY. `logs --follow` stays
attached until interrupted.

Native `run` and interactive `shell` retain their normal foreground/TTY
streams, but expose the same bounded preview contract:

```bash
odcli --env feature/customer-credit run --dry-run
odcli --env feature/customer-credit run --dry-run --format json
odcli --env feature/customer-credit run -- --dev=reload --log-level debug
odcli --env feature/customer-credit run --dry-run -- --stop-after-init -u sale
odcli --env feature/customer-credit shell --dry-run --format toon -- --dev
```

`--format json` and `--format toon` serialize the same captured plan in their
respective machine-readable forms. Supplying either output format without
`--dry-run` is rejected by Click with exit `2` before SDK resolution or process
launch. `logs
--follow`, `monitor start`, and normal interactive shell/run streams are
documented native transports because they are intentionally unbounded or
interactive rather than finite plan documents.

`run -d` / `--detach` launches Odoo in the background through the same
inspect-then-run boundary, then returns once the process is alive with its
pid, endpoint, log path, and bounded HTTP-port provenance. The additive
`DetachedLaunchResult` fields are `http_port` (the selected integer endpoint),
`http_port_selection` (`null` or `explicit`, `automatic_reused`,
`automatic_fallback`), and `http_port_fallback_reason` (`null`, `occupied`, or
`unavailable`). `occupied` means the configured endpoint is listening;
`unavailable` means it is reserved or otherwise unavailable. A foreground
Rich run prints a notice when automatic selection falls back. One shared resolver chooses the effective
logfile: an explicit non-empty `logfile` in effective `odoo.conf` wins;
otherwise `odoo.log` next to the effective config is created before spawn and
passed to Odoo through `--logfile` without editing the user's config. New
isolated environments write an environment-owned `<environment-root>/odoo.log`
into generated `odoo.conf`. `run --detach`, `logs`, structured results, and
runtime metadata use the same resolved path. `--dry-run` shows the path without
creating the directory or file; an unwritable fallback fails before spawn with
`logfile_unwritable` and the exact path. It is a bounded leaf: `--dry-run`
captures the detached plan without spawning, and the SDK sibling is
`instance.run_detached_command()` returning a typed `DetachedLaunchResult`:

```bash
odcli --env feature/customer-credit run -d --dry-run
odcli --env feature/customer-credit run -d -- --dev=reload
```

The literal `--` delimiter is required for every non-empty native Odoo argv;
the tokens after it are preserved in order and repeated values are allowed.
The SDK rejects managed runtime overrides before capture, including config and
database/credential, addons/upgrade/data-path, HTTP/gevent/longpolling bind or
port, and logfile option families. Dry-run captures and redacts the same argv
without recording use or starting Odoo. On Unix, catalogue-owned `run` and
`run --detach` register a foreground child of OdCLI's private Supervisor.
`run --detach` returns after that process is alive; HTTP readiness stays a
separate check. Foreground Ctrl-C stops log follow, exits 130, and leaves Odoo
running. `odcli stop` stops only that saved program, and a repeated stop is
success. A machine reboot does not start the daemon or any program again.
Managed run, stop, and monitor are unsupported on Windows. `odcli monitor`
starts a separate program; `monitor stop`, `restart`, `status`, and `logs`
talk to Supervisor even when the HTTP API is down, and stopping one does not
stop the other.

### Bug reports and self-upgrade

`odcli bug-report init` creates a local draft under
`~/.odcli/bug-reports/<REPORT_ID>/` with `report.md`, `metadata.json`, and
`reviews/`. It works offline from any cwd. `odcli bug-report submit` validates
structure, size (262144-byte `report.md` cap), and secret redaction; publish
requires the last `reviews/N.json` (`N` in 1..3) to be `approved` for the
payload hash. There is no `--skip-review` or `--force`. `gh` is invoked through
`internal/proc` with `--body-file -`; the default label is `bug` only.
Use the portable `odcli-bug-report` agent skill for reviewer rounds and
emergency unblock paths.

`odcli update` safely upgrades a uv-tool install: default `--ref` is `main`,
`--check` resolves without mutation, and `--dry-run` may launch only the
read-only `uv` resolver/preflight needed to freeze the immutable target; it
never launches install or maintenance `odcli` steps. Exact-SHA ancestry probes
are captured Git process steps in that preflight; their ephemeral object-store
setup and mutating cleanup action are explicit, local VCS origins are verified
through the captured read-only preflight, and no unvalidated provenance URL
reaches `git fetch`. Downgrades fail closed unless the snapshot can restore
the complete current state.
Mutating execution uses an exclusive lock on
`~/.odcli/locks/odcli-update.lock`, snapshots affected metadata, installs
through `uv tool install --force`, and runs maintenance migrations in a child
`odcli update --format json` with `ODCLI_MAINTENANCE=1`. Pip, pipx, system, and
editable installs are refused. When a supported `odcli-multica` uv tool is
installed, update pins its package and embedded SDK to the same revision,
verifies both tool environments, and retains recovery evidence if either
replacement fails. Core-only installations remain core-only.

```bash
odcli bug-report init --title "stop does not stop foreground run" --kind bug --dry-run
odcli bug-report submit 00000000-0000-0000-0000-000000000014 --dry-run
odcli update --check
odcli update --dry-run
```

`eval` and `exec` are finite shell-boundary operations and can use Rich, JSON,
or TOON output.  Their successful document keeps the expression/script result
separate from captured `user_stdout`; print-only execution reports a `null`
result.  A framed user-code exception exits `1` with a failure envelope whose
`error.details` retains the bounded output, structured exception/source
context, and truncation flag.  Startup failures use a command-specific
startup code and do not invent user-code details.  All result, output, source,
and diagnostic fields are secret-redacted.

## Shared GreenMail mail tests

`odcli mail` runs one GreenMail service for the current OS user. It publishes SMTP, IMAP, and the HTTP API on `127.0.0.1` only. A Dockerized Odoo reaches it as `odcli-greenmail` on ports `3025` and `3143`. `mail up` and `mail down` do not write an Odoo database. `mail down` stops the shared service for every test, so project cleanup must not call it. Repeat `mail up` reuses the running service.

`mail configure` selects the same project or environment as `odcli run`. It creates one mailbox, writes `ir.mail_server` and `fetchmail.server` in that database only, and deactivates other mail servers so mail cannot leave through a previous SMTP. Repeat configuration does not add a second managed server. `mail configure --undo` restores the saved active flags and removes the managed rows. It leaves GreenMail running. If `fetchmail` is not installed, configure stops before any write.

Read addresses from `odcli mail status --format json`. Do not hard-code ports. The mailbox password stays in an owner-only file and is never printed. Parallel tests use a distinct recipient and check that address plus the run id. Remove only that mailbox with `DELETE /api/user/{email}`. Do not purge or reset GreenMail. SMTP success means Odoo mail arrived in GreenMail. IMAP success means Odoo fetched the message and created a message, alias, or record. A message that only sits in GreenMail is not success. GreenMail accepts mail locally and does not validate provider delivery, SPF, DKIM, or DMARC.

```bash
odcli mail up
odcli mail status --format json
odcli mail configure
odcli mail configure --undo
```

```python
import json
import smtplib
from email.message import EmailMessage
from subprocess import check_output

from odoo_instance_sdk.resources.mail import mail_recipient

status = json.loads(check_output(["odcli", "mail", "status", "--format", "json"], text=True))
smtp = status["result"]["smtp"]
recipient = mail_recipient("demo", "run-1")
message = EmailMessage()
message["To"] = recipient
message["From"] = recipient
message["Subject"] = "run-1"
message.set_content("run-1")
with smtplib.SMTP(smtp["host"], smtp["port"], timeout=10) as client:
    client.send_message(message)
```

```python
import json
import smtplib
from email.message import EmailMessage
from subprocess import check_output

status = json.loads(check_output(["odcli", "mail", "status", "--format", "json"], text=True))
configured = json.loads(check_output(["odcli", "mail", "configure", "--format", "json"], text=True))
mailbox = configured["result"]["mailbox"]
imap = status["result"]["imap"]
message = EmailMessage()
message["To"] = mailbox
message["From"] = mailbox
message["Subject"] = "fetch-me"
message.set_content(f"fetch-me via {imap['host']}:{imap['port']}")
smtp = status["result"]["smtp"]
with smtplib.SMTP(smtp["host"], smtp["port"], timeout=10) as client:
    client.send_message(message)
check_output(["odcli", "exec", 'env["fetchmail.server"].search([])[0].fetch_mail()'])
```

The second example is complete only after a separate check finds the fetched message in `mail.message`, an alias, or the destination record.



This is the complete shipped command-path inventory. The Click object
`odoo_instance_sdk.cli:cli` is its source of truth. Every entry has one purpose
sentence; use the entry's `--help` for exact options.

<!-- cli-command-inventory:start -->
- `odcli init` — Create or update the project manifest from explicit inputs.
- `odcli remove` — Forget or ownership-safely purge one project by its canonical lifecycle command.
- `odcli rm` — Short alias for the same project forget/purge operation.
- `odcli prepare-venv` — Create or refresh the primary project virtual environment.
- `odcli scaffold` — Create an Odoo addon through the native scaffold renderer.
- `odcli config path` — Print the user configuration file path.
- `odcli doctor` — Diagnose the resolved project, runtime, and PostgreSQL setup.
- `odcli remote ls` — List named remote sources without contacting them.
- `odcli remote add` — Add one named remote source without accepting credentials.
- `odcli remote update` — Replace selected fields of one named remote source.
- `odcli remote remove` — Remove one named source configuration without deleting artifacts.
- `odcli bug-report init` — Create a local bug-report draft from explicit metadata.
- `odcli bug-report submit` — Validate and publish one local bug-report draft.
- `odcli env show` — Show one environment's selected runtime and ownership metadata.
- `odcli resource ls` — List retained local resources without lifecycle mutation.
- `odcli resource doctor` — Diagnose retained local resource findings without deletion.
- `odcli env create` — Plan or create an isolated Ticket worktree and environment (`env checkout` is the retained spelling).
- `odcli env ls` — List registered environments, active-only unless `--all` is requested.
- `odcli env path` — Print one active environment's absolute worktree path.
- `odcli env recover` — Finish a restored caller-owned COPY in place without DROP or Odoo startup.
- `odcli env rm` — Remove a registered environment and its owned artifacts safely.
- `odcli env sync` — Rebuild or synchronize an environment's Python dependencies.
- `odcli stop` — Stop the selected project- or environment-owned proven runtime.
- `odcli backup ls` — List retained backup records with state and file presence.
- `odcli backup inspect` — Show one exact backup UUID with history and relationships.
- `odcli backup validate` — Validate one exact backup and report invalid versus unavailable.
- `odcli backup rm` — Preview, confirm, and delete one exact retained backup UUID.
- `odcli backup retention` — Inspect or update user-level retention settings.
- `odcli backup pin` — Protect one retained archive from pruning.
- `odcli backup unpin` — Release one retained archive from pruning protection.
- `odcli backup prune` — Preview or remove eligible archives with execution-time rechecks.
- `odcli run` — Start resolved Odoo in the foreground from a project or environment.
- `odcli logs` — Read retained Odoo logs, optionally following new output.
- `odcli logs search` — Search structured Odoo log events inside a frozen cursor window.
- `odcli logs cursor` — Print one opaque cursor for the current or selected run boundary.
- `odcli logs mark create` — Create or replace one private structured-log mark.
- `odcli logs mark show` — Show one private structured-log mark.
- `odcli logs mark list` — List private structured-log marks for the selected environment.
- `odcli logs mark delete` — Delete one private structured-log mark.
- `odcli shell` — Open an interactive Odoo shell in the selected environment.
- `odcli eval` — Evaluate one Python expression through the Odoo shell boundary.
- `odcli exec` — Execute a Python script through the Odoo shell boundary.
- `odcli test` — Select and run Odoo tests, including changed-add-on selection.
- `odcli test --profile` — Include native Odoo test duration and SQL-query counts.
- `odcli inspect model` — Read one model's bounded registry metadata with rollback.
- `odcli inspect field` — Read one field's bounded metadata without record values.
- `odcli inspect ref` — Resolve one XML ID to bounded display metadata with rollback.
- `odcli module ls` — Discover installable modules visible to the environment.
- `odcli module info` — Show one safely discovered module and manifest metadata.
- `odcli module where` — Show the resolved absolute path for one module.
- `odcli module deps` — Show direct dependencies and missing manifests.
- `odcli module install-order` — Plan a stable dependency installation order.
- `odcli module test` — Run tests for explicitly named modules.
- `odcli module update` — Upgrade explicitly named modules in the selected database.
- `odcli module context` — Show repository, Git, dependency, and installed-module context.
- `odcli git commit` — Create one staged Odoo commit with a checked message.
- `odcli git check` — Validate Odoo commit history and branch safety.
- `odcli git rename-branch` — Rename the selected project/environment's current local branch to the next free ticket name; idempotent when already matching, collision-safe, and local-only. Supports `--dry-run`; invoke as `odcli git rename-branch TICKET`.
- `odcli git absorb` — Absorb staged hunks with optional `git-absorb`.
- `odcli git clone` — Clone or safely retry an authenticated GitLab repository.
- `odcli git sync` — Fetch, rebase, validate, and optionally publish a branch.
- `odcli git mr create` — Create or update one exact GitLab merge request.
- `odcli translations export` — Export translations for a selected module and languages.
- `odcli deps verify` — Verify Python and add-on dependency readiness.
- `odcli vscode generate` — Generate VS Code launch configuration from project settings.
- `odcli debug start` — Start one headless debug session for the selected environment.
- `odcli debug context` — Show the current debug snapshot without resuming.
- `odcli debug continue` — Resume a stopped target and optionally wait.
- `odcli debug step` — Step over, into, or out of the stopped target.
- `odcli debug pause` — Pause the running target and wait for the stop.
- `odcli debug eval` — Evaluate one expression in the stopped trusted process.
- `odcli debug restart` — Relaunch the target and keep session breakpoints.
- `odcli debug stop` — Stop the session and remove its private files.
- `odcli postgres approve-image` — Pin trust to the resolved PostgreSQL image digest.
- `odcli postgres ps` — Report the configured PostgreSQL cluster state and endpoint.
- `odcli postgres up` — Start or verify the configured PostgreSQL cluster.
- `odcli postgres stop` — Stop an SDK-owned PostgreSQL cluster without deleting its volume.
- `odcli psql` — Run native `psql` with inherited terminal streams and bound identity.
- `odcli db locks` — Show bounded waiting-session blocker relationships.
- `odcli db stats` — Show bounded table/index statistics and cumulative counters.
- `odcli db bloat` — Show estimated bloat and optional bounded exact measurements.
- `odcli db init-monitoring` — Idempotently initialize supported monitoring extensions on an owned cluster.
- `odcli db refresh` — Refresh an environment database from its configured source policy.
- `odcli db ls` — List databases from the bound PostgreSQL cluster and known provenance.
- `odcli db restore` — Restore one exact retained backup or local Odoo ZIP into a selected database target.
- `odcli db reset-admin-password` — Reset the Odoo administrator password in the selected database.
- `odcli db rm` — Safely remove one exact local cluster database after guarded checks.
- `odcli publish` — Publish a ready project or environment through the owned Caddy route.
- `odcli unpublish` — Remove an owned Caddy publication idempotently.
- `odcli ps` — Show process and resource inventory from one monitor snapshot.
- `odcli mail up` — Start or reuse this user's shared GreenMail service.
- `odcli mail status` — Show loopback GreenMail endpoints without secrets.
- `odcli mail down` — Stop only this user's shared GreenMail service.
- `odcli mail configure` — Point the selected database at GreenMail or restore its previous mail settings.
- `odcli monitor start` — Start the observability monitor in headless or dashboard mode.
- `odcli monitor stop` — Stop the supervised monitor without stopping Odoo.
- `odcli monitor restart` — Restart the supervised monitor without rereading its command.
- `odcli monitor status` — Show Supervisor status for the monitor.
- `odcli monitor logs` — Show the captured monitor log.
- `odcli update` — Self-upgrade an OdCLI uv-tool install.
<!-- cli-command-inventory:end -->

Executable help is the source of truth for flags and retained aliases:

```bash
odcli --help
odcli env create --help
odcli module --help
odcli git --help
```

Click also supplies shell completion from the same command tree. Generate the
script with the shell-specific completion mode and install it using that
shell's normal completion directory, for example:

```bash
_ODCLI_COMPLETE=zsh_source odcli
_ODCLI_COMPLETE=bash_source odcli
_ODCLI_COMPLETE=fish_source odcli
```

### Scaffold an addon

`odcli scaffold` composes a known Odoo 19 addon and lets the configured `odoo-bin scaffold --template` renderer write it. The destination defaults to the current directory. Baseline files are `__manifest__.py`, `__init__.py`, `models`, `security`, and `views`. Optional bundles are `wizard`, `controllers`, `data`, `demo`, `report`, `tests`, and `static/description`.

User defaults live in the file printed by `odcli config path` (`~/.odcli/config/config.toml`, or under `ODCLI_USER_ROOT`). A missing file means built-in defaults. The same `[scaffold]` table in `.odcli/project.toml` overrides the user file, and command flags override both. Manifest keys are shallow overrides. `include`, `exclude`, and `omit_manifest` apply at each layer, and a higher layer can reverse an earlier optional component. `name`, `author`, and `license` cannot be omitted. `author` must be set in user config, project config, or `--manifest`. `data` and `demo` follow the selected files.

```toml
[scaffold]
include = ["wizard", "tests"]
exclude = ["demo"]

[scaffold.manifest]
author = "My Company"
license = "LGPL-3"
depends = ["base"]
```

```bash
odcli config path
odcli scaffold sale_extension --dry-run
odcli scaffold sale_extension ./addons --with wizard --without demo \
  --manifest summary="Sale workflow extensions" \
  --manifest 'depends=["base", "sale"]'
```

```python
from pathlib import Path

from odoo_instance_sdk import OdooClient, OdooClientConfig
from odoo_instance_sdk.project import ProjectConfig

client = OdooClient(config=OdooClientConfig(executable="odoo-bin"))
command = client.scaffolds.create_command(
    project=ProjectConfig.load("."),
    module_name="sale_extension",
    destination=Path("addons"),
    include=("wizard",),
    manifest={"summary": "Sale workflow extensions", "depends": ["base", "sale"]},
)
print(command.plan)
result = command.run()
```

## Python SDK

The public SDK mirrors the same resources without going through Click. Start
with `OdooClient`, create an instance directly or from `odoo.conf`, and use its
typed `databases`, process lifecycle, backup catalog, environment, monitor, and
PostgreSQL resources.

```python
from odoo_instance_sdk import OdooClient, OdooClientConfig

client = OdooClient(config=OdooClientConfig(executable="odoo-bin"))
instance = client.instance.from_config("./odoo.conf")

for database in instance.databases.list():
    print(database.name, database.backup)
```

For typed Python inspection and native test-profile examples, see
[Inspection and test profiling](docs/python-sdk.md#inspection-and-test-profiling).

Native runtime arguments are available through the same SDK instance. Pass a
tuple (or another sequence) to freeze the exact argv in the captured command;
the command's plan and execution use that same snapshot:

```python
command = instance.run_foreground_command(
    args=("--dev=reload", "--log-level", "debug", "--stop-after-init")
)
print(command.plan)  # redacted argv, including native arguments
result = command.run()  # native inherited stdin/stdout/stderr
print(result)
```

SDK foreground calls reject the managed config and database/credential,
addons/upgrade/data-path, HTTP/gevent/longpolling bind or port, and logfile
families. Other Odoo arguments may repeat and retain their original boundaries
and order. The CLI equivalent requires the literal `--` delimiter; its
`--dry-run` preview does not record use or execute the command.

See [Python SDK examples](docs/python-sdk.md) for runnable examples covering
database backup/restore, catalogue inspect, database inventory, dependency
verification, shared test execution, persisted environment stop, COPY database
replacement, environments, PostgreSQL, monitoring, and inspect-then-run
command siblings. The test-owned `PublicLeafCase` matrix records the SDK
primitive or CLI-only reason, dry-run metadata, and evidence disposition for
every registered leaf. The complete boundary inventory and allowlist rationale
are in [docs/execution-boundary.md](docs/execution-boundary.md).

The SDK-first rule governs that boundary: every CLI leaf records either a
public `sdk_primitive` or a concrete `cli_only_reason` for transport-only
leaves such as `run`, `shell`, `logs --follow`, and `monitor`. CLI callbacks
must not build self-contained domain read/mutation/spawn operations through
`internal.*` when a public typed SDK primitive applies; convenience methods
delegate to the corresponding `*_command()` sibling and do not rebuild argv,
cwd, environment, or actions. Production Odoo HTTP calls are centralized in
the internal `OdooHttpClient` transport layer (`internal/transport/`); it is
not a public SDK type and `httpx` remains absent after `import odoo_instance_sdk.cli`.
XML-RPC stays in test support only; `src/` contains zero `ServerProxy` call sites.

## Monitor and local API

```bash
odcli monitor --headless
odcli monitor --watch --interval 2
odcli monitor --external --settings ~/.config/odcli/publication.toml
```

The monitor binds to loopback only by default. The dashboard is an optional
extra; the headless server does not require its static assets. Stable routes
are:

- `GET /healthz` — process health.
- `GET /api/v1/snapshot` — the current typed environment snapshot, including
  `observed_port` and `artifacts`.
- `POST /api/v1/pgadmin/open` — UI-only pgAdmin launch, protected by same-origin,
  CSRF, and JSON request checks.

The default environment inventory is active-only. Registered projects are also
visible when they have no environment; a project-owned runtime is reported
directly on that project rather than through a synthetic environment.  A
missing runtime is `null`, while a recorded stopped runtime retains its typed
metrics with null/empty live values. Use explicit include-removed options where
supported. Monitor snapshots isolate component failures and never publish
 stored secrets or absolute catalog paths.

The dashboard's instance selector filters the already-fetched snapshot to
`ready` and `not_ready` runtimes without another request. Backup timestamps use
the browser's local date and time to the minute while preserving the exact ISO
value for machine readers. Resources on a main-checkout card measure only the
registered checkout; worktree cards retain their separate environment-owned
total. An unavailable or incomplete measurement is shown as incomplete, and
neither card exposes component paths or a storage breakdown.

When a project or environment has an owned, ready Caddy route, its snapshot
contains a publication state and server-supplied HTTPS URL. The panel keeps
the local runtime endpoint visible for diagnosis and enables `Open Odoo` only
for the `available` state; stopped, not-ready, missing, or unreadable routes
remain disabled. The route identity is correlated with the runtime's local
endpoint, so stale routes are never presented as usable.

For a deployment behind a trusted reverse proxy, use `monitor --external`
with the owner-only publication settings. Startup registers the selected
monitor endpoint in the OdCLI-owned Caddy route and passes an explicit
allowlist of exact external hosts and trusted proxy peers. Forwarded
host/protocol headers are accepted only from those peers, external CSRF cookies
are secure, and pgAdmin is local-only. Keep `/api` and dashboard assets
relative so the panel works under the configured external origin.

If another proxy terminates HTTPS before Caddy, set `upstream_http_port` and
`upstream_bind_address` together in the private publication settings. Set
`caddy_reload_config` to the existing top-level Caddyfile, and import the
OdCLI-owned route file from that Caddyfile. OdCLI then writes host-specific
HTTP routes on that listener while keeping the public URLs HTTPS. It validates
the candidate route file before replacement and reloads the top-level config;
on reload failure it restores the previous route file and reports an
unconfirmed live rollback if the recovery reload fails. The bind address must
be a specific local address (not a wildcard, global, multicast, reserved, or
link-local address), and only peers listed in `trusted_proxy_addresses` may
reach the generated HTTP routes; other peers receive 403. The upstream proxy
must forward the original Host header and serve HTTPS for the configured
domain.
Set `odoo_basic_auth_enabled = false` to omit Caddy Basic Auth from Odoo
runtime routes when Odoo's own authentication is sufficient. The monitor panel
route always keeps Basic Auth.

### Optional administrator and catalogue

Install the `dashboard` extra to enable the local Starlette Admin surface and
encrypted credential store:

```bash
uv sync --extra dashboard
```

Non-headless `odcli monitor` reads an owner-only
`~/.odcli/config/admin.toml`. Create it interactively so the password does not
enter shell history:

```bash
uv run --extra dashboard python scripts/bootstrap_admin_config.py
```

The bootstrap prompts twice for a password, stores only its Argon2 hash, and
creates a session key with `secrets.token_urlsafe(32)`. It refuses to replace an
existing file. To rotate credentials and invalidate every active Admin session,
stop the monitor, remove the old `admin.toml`, and run the bootstrap again.
Keep the resulting file owner-only. The SQLCipher key is kept separately
at `~/.odcli/config/secrets.key`, and encrypted records are stored at
`~/.odcli/secrets.sqlite3`. `ODCLI_USER_ROOT` selects the user root and
`ODCLI_SECRET_KEY_FILE` may select an absolute key-file path. Do not put raw
passwords, tokens, key material, private URLs, or configuration bodies in shell
history, documentation, logs, or issue evidence.

The built-in Admin sidebar and index expose five named views: Backups,
Incomplete operations, Environment history, Remote Odoo secrets, and GitLab
member secrets. The Admin link opens the canonical `/admin/` URL, including the
trailing slash. The first three are bounded read-only catalogues. Secret forms
are write-only; their detail routes use opaque, revision-bound identities that
preserve the full record key without displaying it. Remote Odoo records use the normalized base URL;
GitLab records use normalized member ID plus HTTPS host, and the internal token
key is generated by OdCLI. A remote database name is never stored in a secret
record. Concurrent edits use record revisions and stale updates are rejected;
missing or corrupt key/store state fails closed. Only an absent encrypted record
uses the existing environment/`.env` credential fallback.

Both secret views allow edits to their business identity and connection fields;
revision and storage metadata stay read-only. Leaving a password or token input
blank retains the stored secret. Changing an identity redirects to its new
record route, and the old revision-bound route is rejected.

Database cards show backup download time and age only when the current database
is proven to come from a completed catalogue restore with a surviving backup
timestamp. Bootstrap, local-archive, replacement, incomplete, mismatched, and
unknown provenance is rendered as `Backup download date unknown`; age is clamped
at zero under clock skew. The value comes from the existing monitor snapshot, so
the browser makes no second catalogue request. Core-only SDK imports and headless
monitor mode remain available without the dashboard extra.

## Security and data location

Secrets are never written to the project manifest. Generated secret config and
PostgreSQL credentials use restricted user-data files; the backup catalog uses
the canonical `~/.odcli/` root. Remote destructive database operations are
rejected. Configured remote sources use the normalized project URL; legacy
origin variables are ignored and are not rewritten. HTTP sources still emit a
warning because the master password crosses the network in cleartext; HTTPS
remains strongly recommended. Source-specific password keys are filtered from
child environments and all plans, results, logs, and diagnostics.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for setup and verification, the
[changelog](CHANGELOG.md) for shipped behavior, and
[GitHub Issues](https://github.com/maximchikAlexandr/odoo-instance-sdk/issues)
for defects and roadmap proposals. Roadmap issues describe planned work, not
features shipped by the current package.

## License

[MIT](LICENSE)
