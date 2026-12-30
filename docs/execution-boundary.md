# Execution boundary and CLI inventory

This page documents the public inspect-then-run contract implemented by the
SDK and CLI. The test-owned `PublicLeafCase`/`PUBLIC_LEAF_CASES` matrix is the exhaustive leaf inventory for
characterization and traceability; this page is an explanatory mirror, not a
second source of truth. Production has no runtime operation registry. If a
leaf changes, update its Click registration and test-owned characterization
row together.

## Inspect-then-run contract

Every eligible bounded leaf resolves inputs once and captures one immutable
`Command` before confirmation or mutation. `--dry-run` emits its redacted
`ExecutionPlan` and does not call `.run()`, prompt, or launch a process, except
for the explicit `update` read-only resolve/preflight stage described below.
The normal path confirms only after planning and runs that same command object.
`--format json` is the only JSON selector; removed `--json` is a Click usage
error with exit code `2`. Rich, JSON, and TOON are projections, not independent
planners.

The live main-project `run` leaf has a narrow endpoint-preparation exception:
before it constructs the instance and captures the command, it selects the
HTTP endpoint under the project lifecycle lock, persists an automatic
`assigned_http_port`, and reconciles an owned generated config. This keeps the
captured command bound to the endpoint selected and persisted in the project
manifest. This does not reserve the socket: another process can claim the port
between the availability probe and process bind, so the final availability
check fails closed if the endpoint is no longer free. Preview
performs only the pure selection and emits the prospective plan; it does not
persist the assignment, reconcile config, or execute any action. The plan's
`project_http_port.revalidate_and_repair_owned_config` action describes the
remaining post-capture work: under the same lock it rejects stale project
state, rechecks endpoint availability without selecting another port, and
repairs owned generated config if it has drifted. It is marked mutating because
that repair can write config. The action does not represent the earlier live
assignment persistence; that has already completed before command capture.
Explicit pins still fail closed if unavailable, and the final spawn check
remains in place.

`update` with a mutable ref is the explicit two-stage exception: it first runs
the captured read-only resolver command, then captures the resolved full-SHA
mutation command. The second command is the only command shown for mutation
preview, confirmation, and execution; `update --dry-run` may run the captured
read-only resolver and preflight phases, then shows the immutable install and
migration steps without running either. Exact-SHA ancestry validation is also
represented by captured Git `ProcessStep`s. Their ephemeral object-store
setup/fetch steps are explicitly marked as mutating, their temporary-store
cleanup is an explicit mutating `ActionStep`, and no unvalidated provenance
URL reaches `git fetch`. Local VCS provenance verifies its exact `origin` via
a captured read-only preflight step before ancestry resolution. Downgrades are
fail-closed unless the snapshot can restore the complete current state. A user-triggered
migrate journal also resumes through this coordinator; direct maintenance is
reserved for the explicit `ODCLI_MAINTENANCE=1` hand-off.

Plans preserve ordered process/action steps, argv boundaries, sanitized
environment policy, multiline stdin/source previews, observations, warnings,
classification flags, and a redacted fingerprint. Private callbacks,
snapshots, secret values, and executor ledgers are never serialized. A stale
captured precondition raises a typed error before the first effect rather than
reselecting or rebuilding the command.

## Eligible CLI leaves

The following entries are the current `PUBLIC_LEAF_CASES` members whose
classification is bounded and whose contract requires `--dry-run`:

| CLI leaf | canonical classification |
| --- | --- |
| `init` | mutating-or-spawning |
| `remove` (`rm` alias) | mutating-or-spawning; exact project confirmation for purge |
| `prepare-venv` | mutating-or-spawning |
| `remote add/update/remove` | mutating-or-spawning |
| `backup retention/pin/unpin/prune` | mutating-or-spawning |
| `stop` | mutating-or-spawning |
| `env create` | mutating-or-spawning |
| `env rm` | mutating-or-spawning |
| `env sync` | mutating-or-spawning |
| `backup rm` | mutating-or-spawning |
| `db refresh` | mutating-or-spawning |
| `db restore` | mutating-or-spawning |
| `db rm` | guarded mutating-or-spawning |
| `db reset-admin-password` | mutating-or-spawning |
| `db init-monitoring` | mutating-or-spawning |
| `eval` | process-previewable-read-only |
| `exec` | mutating-or-spawning |
| `test` | process-previewable-read-only |
| `module ls` | process-previewable-read-only |
| `module update` | mutating-or-spawning |
| `module test` | mutating-or-spawning |
| `module install-order` | process-previewable-read-only |
| `translations export` | mutating-or-spawning |
| `deps verify` | process-previewable-read-only |
| `vscode generate` | mutating-or-spawning |
| `postgres approve-image` | mutating-or-spawning |
| `postgres up` | mutating-or-spawning |
| `postgres stop` | mutating-or-spawning |
| `git commit` | mutating-or-spawning |
| `git absorb` | mutating-or-spawning |
| `git sync` | mutating-or-spawning |
| `bug-report init` | mutating-or-spawning |
| `bug-report submit` | mutating-or-spawning |
| `publish` | mutating-or-spawning |
| `unpublish` | mutating-or-spawning; explicit `--yes` confirmation |
| `update` | mutating-or-spawning (`update --check` is process-previewable-read-only) |
| `psql` | native-passthrough |
| `run` | native-passthrough |
| `shell` | native-passthrough |

PostgreSQL database diagnostics (`db locks`, `db stats`, and `db bloat`) are
bounded read-only typed documents and use the same resolver, captured
`Command`, redacted plan, and shared output projections. `db init-monitoring`
is a mutating leaf: it requires explicit confirmation, is inert in dry-run,
and is rejected before planning for external clusters. The root `psql` leaf
is a native inherited-stream transport; its passthrough arguments are checked
by the private grammar, but document formatting is rejected on normal runs.
All four diagnostics and native `psql` preserve the instance-bound cluster
identity and do not accept replacement host/user/password flags.

Numbered tool allocation is outside this public leaf inventory. The checked-in
developer-only `scripts/odcli_agent_tools/numbered_tool.py` wrapper validates
the canonical installation and delegates allocation, checkout linkage, and
selective removal to the private package coordinator. Ordinary user guidance
does not expose this workflow, and numbered management is not a public CLI
surface.

The backup catalogue leaves (`backup ls`, `backup inspect`, and `backup validate`)
are bounded read-only documents independent of Odoo/worktree context. They
resolve complete UUIDs through the state-aware catalogue projection; `backup
rm` adds the same immutable preview and explicit confirmation contract as
the other guarded mutations.

`db rm` is a guarded database mutation. Its plan records the bounded,
read-only planning inspection as an observation; execution retains separate
revalidation, optional target-session termination, drop, and absence-verification
steps. Dry-run performs only the planning inspection and never mutates the
cluster or catalogue. `backup rm`, `db rm`, and `env rm` additionally accept
variadic multi-target arguments: each target is resolved and previewed
independently. Planning/preflight failures abort before mutation; once
execution starts, a guarded failure is recorded for that target and the
remaining prepared targets continue. The aggregate result exits non-zero when
any target fails and does not claim to roll back earlier targets.

Initialization-created `tmp` is removable through `odcli db rm tmp
--force-default --yes` only for a stopped, SDK-owned Compose project whose
latest exact `database_events` row is the matching `bootstrapped` event. The
event is published after this invocation creates `tmp` and passes the existing
readiness check; already-ready, legacy, external, dry-run, and failed paths do
not adopt it. `--force-connections` remains an explicit opt-in. Missing,
foreign, changed, active-bound, or later `restored`/`dropped` evidence fails
closed before mutation, while ordinary restored databases retain their current
restore-binding requirements.

`ps` and `postgres ps` are bounded read-only leaves. Root `ps` is backed by
the public `EnvironmentMonitor.processes_command()` SDK primitive; `postgres ps`
is backed by `PostgresCluster.status_command()`. Both project typed read-only
inventory without `--dry-run` and support Rich, JSON, and TOON output where
applicable.

The complete shipped CLI also contains `doctor` and `env ls` as bounded
read only leaves, plus `resource ls`, `resource doctor`, `run`, `shell`,
`logs`, and `monitor` native/stream leaves. They remain in `PUBLIC_LEAF_CASES` with their explicit classifications
and reasons; no parallel eligibility table is permitted.

`run` is a native foreground/stream leaf, but `run -d` / `--detach` is a
bounded detached launch: its `--dry-run` captures the detached plan without
spawning, and execution returns a typed `DetachedLaunchResult` once Odoo is
alive. The SDK sibling is `instance.run_detached_command()`. On Unix the
owned runtime is a foreground child of OdCLI's private Supervisor. Ctrl-C in
foreground `run` exits 130 and leaves that program running. `monitor start`
is the native monitor leaf; `monitor stop`, `monitor restart`, `monitor status`,
and `monitor logs` are bounded Supervisor leaves. Windows has no managed
Supervisor lifecycle. A reboot does not start the private daemon.
`resolve_effective_logfile()` chooses one path for detached spawn, `logs`,
structured results, and runtime metadata: explicit non-empty `logfile` in
effective `odoo.conf` wins; otherwise `odoo.log` next to the effective config
is created before spawn and passed through `--logfile` without editing the
user's config.

`bug-report init` and `bug-report submit` are bounded mutating leaves backed by
`bug_report_init_command()` and `bug_report_submit_command()`. Submit locks
`get_locks_dir()/bug-report-{REPORT_ID}.lock` without Expression, records submit
intent as an ActionStep, and invokes `gh` through `internal/proc` with
`--body-file -`.

`update` is a bounded mutating leaf backed by `update_command()`. Mutating
execution acquires `get_locks_dir()/odcli-update.lock`, snapshots affected
metadata under `get_user_root()/update/`, and runs maintenance as a child
`odcli update --format json` with `ODCLI_MAINTENANCE=1`.

The Git workflow leaves use the same captured-plan boundary: `git clone`,
`git commit`, `git sync`, and `git mr create` require explicit confirmation for
mutation, while `git check` is read-only. Clone captures the exact HTTPS
repository and validated recursive credential frontier; sync captures fetch,
integration, validation, and optional same-name publication; MR publication
captures lookup, optional project upload, and one create/update action. Dry-run
emits the complete Git plan without launching clone, fetch, rebase, commit,
upload, or publication steps.

Generic GitLab operations resolve a selected member from
`~/.odcli/credentials/gitlab-credentials.toml` and its owner-only `.env` token
file. `/api/v4/user` verification binds the configured login to the commit
identity before a credentialed child or HTTP mutation. Public plans redact
tokens, askpass paths, authorization values, and secret-derived fingerprints;
submodule hosts must each have an exact mapping for that same member. MR image
uploads are action steps and their digest marker is kept outside Git.

Resource inventory and doctor are observation-only projections. They report
logical versus measured bytes, ownership confidence, retained data, and
incomplete probes, but never turn an observation into a lifecycle mutation.
Age-based backup pruning, log rotation, and `postgres destroy` remain separate
evidence-gated future changes: each needs its own immutable preview, ownership
proof, active-reference protection, and postcondition-tested cleanup policy.

## Migration and failure notes

The catalogue migration is additive and preserves legacy rows with nullable
cluster and restore provenance. Older rows remain readable as unknown; no
second store is introduced. The schema is managed by Alembic migrations; the
first catalogue-backed operation stamps the current revision and applies any
pending upgrade under one locked, journaled transaction. Deployments should
retain the existing catalogue backup before applying a schema migration and
restore that backup before running older code. No migration deletes backups,
restores, databases, filestores, volumes, or audit history.

Streaming failures retain the exact backup UUID and sanitized state context.
The `.part` file is removed only for a handled pre-publication failure; a
published backup is retained. Restore and drop failures retain confirmed
artifacts and return typed partial outcomes rather than claiming rollback of
remote or filesystem effects. Ctrl-C closes owned progress, locks, response,
and file handles and returns `130` where the command owns the interruption.

These notes describe the shipped boundary, not an authorization for automatic
cleanup. Prune, log rotation, and `postgres destroy` require separate
evidence-gated changes with their own preview, ownership proof, active-reference
checks, and postcondition tests.

## Reasoned native and stream exceptions

| leaf | canonical exception | removal condition |
| --- | --- | --- |
| `run` | normal execution owns inherited foreground Odoo TTY streams; dry-run remains available | remove only if Odoo foreground I/O becomes a finite bounded document without changing native exit/stream semantics |
| `shell` | normal execution owns interactive Odoo streams and delimiter/passthrough args; dry-run remains available | remove only if interactive shell is replaced by a finite protocol while preserving TTY behavior |
| `logs --follow` | read-only logfile subscription is an unbounded JSONL stream, not a finite child plan | remove when the product offers a bounded log snapshot with an explicit follow transport |
| `monitor` | long-running monitor server is an unbounded HTTP/dashboard coordinator | remove when the server is no longer a service or gains a separate finite snapshot leaf |

These are transport exceptions, not process-boundary exceptions: Odoo child
launches still go through `internal/proc`, and output-option validation for
`run`/`shell` still happens before SDK resolution.

## SDK-first leaf inventory

The test-owned `PublicLeafCase` matrix is the exhaustive CLI leaf inventory.
Every entry records either a public `sdk_primitive` or a concrete
`cli_only_reason` for transport-only leaves such as `run`, `shell`,
`logs --follow`, and `monitor`. The characterization contract rejects a leaf
without one of those two values, and an architecture gate rejects Click
callbacks that call parallel internal domain builders where a public SDK
primitive already exists.

## Checked architectural inventories and allowlists

The exact checked fixture is `tests/fixtures/architecture_inventory.py` and
the enforcing tests are `tests/unit/test_architecture_inventory.py`.

### Process launches

`DIRECT_SUBPROCESS_LAUNCHES` is an empty set outside
`src/odoo_instance_sdk/internal/proc`. The AST gate reports every unexpected
launch as `file:line`; no production process allowlist remains. The removal
condition for any future finding is to route that launch through the private
prepared-step executor before merging. `PUBLIC_PROCESS_METHODS` is also empty
because all discovered public spawning methods now delegate through command
siblings.

### Direct output writes

The only production output allowlist is line-specific and each entry is
documented by `OUTPUT_WRITE_REASONS`:

- `src/odoo_instance_sdk/commands/cli_parts/callbacks.py:401-402` — documented
  `logs --follow` JSONL stream; remove when that stream gets an explicit bounded
  transport.
- `src/odoo_instance_sdk/commands/cli_parts/registration.py:481` — documented
  `--version` metadata flag transport; remove only if `--version` gains a
  replacement centralized emitter.
- `src/odoo_instance_sdk/commands/backup.py:355` — shared Rich validation
  boundary; remove only if validation gains a replacement centralized emitter.
- `src/odoo_instance_sdk/commands/output.py:115` — in-memory Rich serialization
  boundary; it writes only to an in-memory buffer and never to terminal output.
- `src/odoo_instance_sdk/commands/output.py:289` — shared Rich output
  boundary; remove only if the output library gains a replacement emitter.
- `src/odoo_instance_sdk/commands/output.py:506` — shared JSON emitter;
  remove only with a replacement centralized serializer.
- `src/odoo_instance_sdk/commands/output.py:508` — shared TOON emitter;
  remove only with a replacement centralized serializer.
- `src/odoo_instance_sdk/commands/output.py:515` — shared diagnostic emitter;
  remove only when diagnostics have another centralized stderr adapter.
- `src/odoo_instance_sdk/commands/output.py:517` — shared diagnostic emitter;
  remove only when diagnostics have another centralized stderr adapter.
- `src/odoo_instance_sdk/internal/self_update.py:822-824` — maintenance child
  JSON stdout transport.
- `src/odoo_instance_sdk/internal/git_credential_helper.py:31-32` — Git
  credential protocol child transport.
- `src/odoo_instance_sdk/internal/git_credential_helper.py:44-45` — Git
  credential protocol child transport.
- `src/odoo_instance_sdk/internal/git_askpass.py:72` — Git askpass child
  transport; the value is selected from the owner-only credential channel and
  is never emitted by the public SDK boundary.
- `src/odoo_instance_sdk/resources/instance/foreground_runtime.py:40` — lifecycle cleanup
  diagnostic transport; remove when cleanup diagnostics have an explicit
  logger/diagnostic adapter without changing native cleanup behavior.
- `src/odoo_instance_sdk/internal/alternate_tool.py:980` — shared
  alternate-tool JSON transport used by the canonical-interpreter bootstrap.
- `src/odoo_instance_sdk/internal/alternate_tool.py:982` — shared
  alternate-tool JSON transport used by the canonical-interpreter bootstrap.
- `src/odoo_instance_sdk/internal/alternate_tool.py:984` — shared
  alternate-tool JSON transport used by the canonical-interpreter bootstrap.
- `src/odoo_instance_sdk/internal/alternate_tool.py:990` — shared
  alternate-tool JSON transport used by the canonical-interpreter bootstrap.
- `src/odoo_instance_sdk/internal/alternate_tool.py:993` — shared
  alternate-tool JSON transport used by the canonical-interpreter bootstrap;
  remove these entries only when lifecycle delegation has a centralized
  machine-output adapter.
- `src/odoo_instance_sdk/commands/plain_line.py:10` — plain stdout for one
  description piped into `odcli git commit -`; remove when that pipe uses the
  shared output boundary.

### Production type annotations

The production AST gate currently finds no imprecise annotations. It rejects
direct, qualified, and quoted `Any`/bare `object`, empty marker Protocols,
opaque-named aliases, and broad `Callable[..., ...]`; every future finding
includes `file:line`. Narrow third-party values once at their adapter boundary
to `JsonValue`, a validated model, or a concrete protocol rather than adding
an exception.

### HTTP transport and XML-RPC boundary

`DIRECT_HTTPX_USAGE` is a line-specific allowlist under
`src/odoo_instance_sdk/internal/transport/` only. Production Odoo and GitLab
HTTP calls go through their internal bounded clients; `httpx` types and
exceptions do not leak into public SDK or resource interfaces.
`import odoo_instance_sdk.cli` remains free of `httpx`. An architecture gate requires zero
`xmlrpc.client.ServerProxy` call sites in `src/`; XML-RPC verification stays in
`tests/fixtures/xmlrpc_probe.py` for real-Odoo acceptance only.

### Self-update and bug-report locks

`odcli update` acquires `get_locks_dir()/odcli-update.lock` during mutating
execution. Unfinished migration journals cause `update` to resume and other
commands to fail with `update_incomplete`. `bug-report submit` acquires
`get_locks_dir()/bug-report-{REPORT_ID}.lock` so uncertain `gh` outcomes do
not blind re-POST.

### Test-only subprocess patch seams

`MODULE_LOCAL_SUBPROCESS_PATCHES` records the remaining legacy test patch
locations while the production launch inventory is empty:

- `tests/unit/resources/test_database_resource.py:632`
- `tests/unit/test_monitor_cache_and_docker.py:119`
- `tests/unit/test_cluster_resources.py:188`
- `tests/unit/test_real_odoo_ci_components.py:40,109,151`
- `tests/unit/test_real_odoo_foundation.py:324,347,366`

These are not production launches or public behavior exceptions. Their removal
condition is migration of each fixture to the shared recording executor; the
architecture test rejects both additions and unexplained line changes.

## Startup evidence (MYL-67)

The final fresh-interpreter boundary was checked on the verification tree with
Python 3.12.13 on Darwin arm64. The exact import-time command was run three
times:

```console
$ uv run python -X importtime -c 'import odoo_instance_sdk.cli'
import time:      5887 |     352511 | odoo_instance_sdk.cli
$ uv run python -X importtime -c 'import odoo_instance_sdk.cli'
import time:      8778 |     215221 | odoo_instance_sdk.cli
$ uv run python -X importtime -c 'import odoo_instance_sdk.cli'
import time:      5942 |     211052 | odoo_instance_sdk.cli
```

These values are evidence only; no timing threshold is part of the gate. The
fresh-process module-presence check reported `execution`, `internal.proc`,
Expression, and `httpx` all absent after importing the package. The checked
startup tests separately cover `odcli --help` and `odcli --version` with the
same forbidden-module boundary.
