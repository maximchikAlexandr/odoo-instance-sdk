# Python SDK examples

These examples use only the public `odoo_instance_sdk` package. They are
syntax-checked and import-checked in the offline test suite. Operations that
connect to Odoo, Git, Docker, or PostgreSQL require the corresponding local
service and configuration. Global SDK state is stored below `~/.odcli`; the
first catalogue-backed operation migrates legacy platformdirs locations with a
locked, journaled, retry-safe migration. Repository-local `.odcli` manifests
are separate project data and are never migrated into that global root.

The CLI characterization and real-Odoo traceability matrix are test-owned;
production commands remain direct SDK/resource entrypoints with no runtime
operation registry or provider-discovery layer.

## Project inputs and the primary virtual environment

`ProjectConfig` optionally stores ordered project-relative or absolute `addon_roots`
and ordered `server_wide_modules`. `odcli init --addons-root PATH
--server-wide-module NAME` repeats these options in the desired order; omitted
options retain the stored tuples. Compose's generated `.odcli/odoo.conf`
overlays the resolved addon paths and server-wide modules while preserving the
source config. Absolute external addon roots remain external in managed checkouts;
their module and immediate-parent requirements are discovered within the declared
root. Relative roots remain confined to the project. A missing or stale generated config is repaired independently
of an unchanged manifest.

Integrated initialization is the primary agent bootstrap. It remains opt-in so
callers that omit `venv` retain the existing init contract:

```python
from odoo_instance_sdk import init_project_command

command = init_project_command(".", config, postgres_allocated=False, venv=".venv")
print(command.plan)
result = command.run()
print(result["interpreter"])
```

`python`/`--python` is the creation selector for a missing venv. An existing
valid venv is refreshed without recreation; its validated platform-specific
interpreter is the runtime truth recorded in the manifest and used by Odoo.
The primary venv preparation is captured before mutation, so dry-run shows the
manifest, venv, dependency, persistence, and later lifecycle steps without
side effects.

The standalone preparation operation remains the explicit refresh and recovery
path, using the same immutable SDK boundary as the CLI:

```python
from odoo_instance_sdk import prepare_venv_command

command = prepare_venv_command(".", python="3.12", venv=".venv")
print(command.plan)
result = command.run()
print(result["interpreter"])
```

`odcli prepare-venv --python 3.12 --venv .venv` discovers dependency inputs in
this exact order: recursive addon modules and each module's immediate-parent
`requirements.txt`, then requirements beside the configured `odoo-bin`, then
explicit project requirement files. Paths are canonicalized and the first
occurrence wins when inputs repeat. It jointly resolves the result with Odoo
and explicit requirements, refreshes an existing environment without
recreating it, and records the interpreter only after successful preparation.
`--dry-run` is mutation-free and supports the normal Rich, JSON, and TOON
transports.

## Create a client and instance

```python
from odoo_instance_sdk import OdooClient, OdooClientConfig

client = OdooClient(config=OdooClientConfig(executable="odoo-bin"))
instance = client.instance.from_config("./odoo.conf")
print(instance)
```

For an already-running endpoint, construct the instance directly:

```python
from odoo_instance_sdk import OdooClient, OdooClientConfig

client = OdooClient(config=OdooClientConfig(executable="odoo-bin"))
instance = client.instance("http://127.0.0.1:8069", master_password="from-secret-store")
print(instance.databases.names())
```

## Inspect then run

Finite SDK operations expose an immutable `*_command()` sibling. Inspect its
public plan before calling `.run()`; the private callback, secrets, and exact
executor snapshot are not part of serialization or `repr`.

```python
from odoo_instance_sdk import OdooClient, OdooClientConfig

client = OdooClient(config=OdooClientConfig(executable="odoo-bin"))
instance = client.instance.from_config("./odoo.conf")

command = instance.run_command(["--stop-after-init"], cwd=".")
print(command.plan)  # redacted, ordered ExecutionPlan
print(command.commands)  # captured process steps only
result = command.run()  # runs that same captured snapshot
print(result.returncode)
```

For a native foreground Odoo run, pass a sequence through the keyword-only
`args` parameter. It is frozen into the one captured process step, so the
preview and execution keep identical boundaries, order, and repeated values:

```python
native = instance.run_foreground_command(
    args=("--dev=reload", "--log-level", "debug", "--stop-after-init")
)
print(native.plan)  # redacted native argv
result = native.run()  # inherited stdin/stdout/stderr, native exit code
print(result)
```

The CLI spelling is `odcli run -- --dev=reload`; the literal `--` delimiter is
required for non-empty native argv. `--dry-run` previews without recording use
or launching Odoo. SDK and CLI validation rejects managed config and
database/credential, addons/upgrade/data-path, HTTP/gevent/longpolling bind or
port, and logfile option families; ordinary Odoo flags such as repeated
`--dev`, `--log-level`, and terminating `--stop-after-init` pass unchanged.

The same pattern applies to `instance.start_command()`,
`run_foreground_command()`, `shell_command()`,
`run_shell_script_command()`, `stop_command()`, and
`stop_environment_command()`; to `client.environments.checkout_command()`,
`sync_python_command()`, `refresh_database_command()`,
`replace_copy_database_command()`, and `snapshot_command()`; to
`client.backups.inspect_command()`, `DatabaseResource.list_inventory_command()`,
`run_odoo_tests_command()`, and `verify_deps_command()`; and to PostgreSQL,
database, backup, preparation, environment-removal, and pgAdmin command
siblings. Convenience methods such as `instance.run()`, `monitor.processes()`,
and `client.backups.inspect()` delegate once to their sibling, so preview and
execution cannot silently rebuild different argv or inputs.

Plans redact passwords, secret-file contents and sensitive paths while
preserving argument boundaries and multiline stdin/source previews. Planning
observations identify read-only probes and their classifications. A changed
Git revision, path, port, database/provenance fact, or other captured
precondition raises a typed stale-plan error before the first mutation; the
command is not replanned or replaced.

## Inspection and test profiling

The bounded inspector is available directly on the instance. It returns typed
identity/metadata models and never exposes arbitrary record fields. Inspection
is limited to one model, field, or XML ID and bounded metadata; it does not
return record values, execute SQL, write data, or traverse relations. SDK
profiling is opt-in through `OdooTestSpec.profile`; `OdooTestResult.profile` is
`None` when profiling was not requested.

```python
from odoo_instance_sdk import OdooClient, OdooClientConfig, OdooTestSpec
from odoo_instance_sdk.resources.testing import run_odoo_tests_command

client = OdooClient(config=OdooClientConfig(executable="odoo-bin"))
instance = client.instance.from_config("./odoo.conf")

model = instance.inspector.model("res.partner")
field = instance.inspector.field("res.partner", "email")
reference = instance.inspector.ref("base.user_admin")

spec = OdooTestSpec(modules=("sale",), test_tags="/sale", profile=True)
result, diagnostic = run_odoo_tests_command(instance, spec).run()
if diagnostic is not None:
    print(f"Test runner diagnostic: {diagnostic}")
if result.profile is not None:
    print(result.profile.total_duration, result.profile.total_query_count)
```

`ActionStep` is used for honest in-process effects such as locks, catalog
updates, filesystem changes, signals, and compensation. It is not disguised
shell text. `ProcessStep` is used for captured children and includes the
redacted argv, cwd, environment policy, stdin preview, timeout, and execution
mode.

## Database operations

```python
from pathlib import Path

from odoo_instance_sdk import OdooClient, OdooClientConfig

client = OdooClient(config=OdooClientConfig(executable="odoo-bin"))
instance = client.instance.from_config("./odoo.conf")

database = instance.databases.current()
backup = instance.databases.backup(database.name, destination=Path("./backups"))
validation = client.backups.validate(backup)
print(backup.path, validation.status)
```

Inspect one catalogue UUID, list the project-cluster inventory, and verify
dependencies through the same public command boundary:

```python
from odoo_instance_sdk import OdooClient, OdooClientConfig, OdooTestSpec
from odoo_instance_sdk.resources.deps import verify_deps_command
from odoo_instance_sdk.resources.testing import run_odoo_tests_command

client = OdooClient(config=OdooClientConfig(executable="odoo-bin"))
instance = client.instance.from_config("./odoo.conf")

inspect = client.backups.inspect_command("00000000-0000-0000-0000-000000000001")
inventory = instance.databases.list_inventory_command(".", tracked=True)
deps = verify_deps_command(
    recorded_python=instance.config.python_executable,
    worktree_root=Path("."),
)
tests = run_odoo_tests_command(
    instance,
    OdooTestSpec(modules=("sale",), test_tags="/sale"),
)

print(inspect.plan)
print(inventory.plan)
print(deps.plan)
print(tests.plan)
```

Restore and drop are intentionally restricted to local instances:

```python
from odoo_instance_sdk import OdooClient, OdooClientConfig

client = OdooClient(config=OdooClientConfig(executable="odoo-bin"))
instance = client.instance.from_config("./odoo.conf")
backup = client.backups.latest(database_name="source_database")

if backup is not None:
    instance.databases.restore(backup, "restored_database")
    instance.databases.drop("restored_database")
```

## Process lifecycle

```python
from odoo_instance_sdk import OdooClient, OdooClientConfig, StartConfig

client = OdooClient(config=OdooClientConfig(executable="odoo-bin"))
instance = client.instance.from_config("./odoo.conf")
process = instance.start(StartConfig(database="development", http_port=8071))

try:
    readiness = instance.wait_ready(process, timeout=60)
    print(readiness)
finally:
    instance.stop(process)
```

For a command sibling, `Command.run()` returns the native typed result and
preserves captured, inherited, foreground, and long-running stream semantics.
Use the CLI dry-run for a bounded plan; normal foreground and interactive
shell calls intentionally keep their native streams.

## Projects, environments, and PostgreSQL

```python
from odoo_instance_sdk import OdooClient, OdooClientConfig, PostgresCluster, ProjectConfig

project = ProjectConfig.load(".")
client = OdooClient(config=OdooClientConfig(executable="odoo-bin"))
environments = client.environments.list(project.repository_root)
cluster = PostgresCluster.from_project(project)

print([environment.name for environment in environments])
print(cluster.status())
```

Starting an SDK-owned Compose cluster requires prior image approval; external
clusters remain externally managed.

Database diagnostics use the instance-bound cluster and a shared resolver. An
explicit database name changes only the database while host, port, user, and
cluster ownership remain bound to the instance:

```python
instance = client.instance.from_config("./odoo.conf")
database = instance.databases
locks = database.locks("postgres", top=20)
stats = database.stats("postgres", top=20)
bloat = database.bloat("postgres", top=20, exact_max_scan_mb=64)

print(locks.rows)
print(stats.summary.database_bytes, stats.warnings)
print([(row.table, row.method) for row in bloat.tables])
```

`stats` bytes are numeric and its counters are cumulative; cache fields are
nullable only when the cache capability cannot be measured. Bloat estimates
are bounded by default and exact scans are opt-in and bounded. Results are
frozen typed models with closed warnings/capabilities, so JSON and TOON CLI
projections preserve the same values and failure exit semantics.

`init_monitoring("postgres")` is a mutating, SDK-owned-cluster operation and
must be explicitly confirmed at the CLI with `--yes`. It reports sorted,
disjoint `installed`, `already_present`, and privilege/availability `skipped`
extensions; an unavailable extension is never created. A dry-run is inert and
redacts secrets. For native terminal use, `database.psql(("-c", "SELECT current_database();"))`
delegates to native `psql`, preserving its streams,
signals, and exit code. Native `psql` does not accept document formatting;
the SDK removes ambient `PGOPTIONS` and never exposes the password in plans or
errors.

## CLI resource diagnosis and lifecycle safety

Resource inventory and doctor are intentionally CLI-private read-only
projections; no `ResourceInventory` method is added to the public SDK. Use the
CLI from an initialized project when local ownership and storage evidence is
needed:

```bash
odcli resource ls --format json
odcli resource doctor --format toon
```

Both commands combine typed observations without reconciling catalogue state,
deleting files, or stopping processes. Paths and diagnostics are sanitized;
logical PostgreSQL size is labeled separately from measured host bytes, and
unknown ownership stays retained. For remote backup acquisition, the CLI
streams into an exclusive temporary file and publishes only after checksum,
size, fsync, and close succeed. A failed or interrupted transfer closes its
handles and retains any already-published backup.

Use `db restore UUID --dry-run` to inspect a retained-backup restore, or
`db restore --file ./backup.zip --dry-run` to inspect a caller-owned local Odoo
ZIP before confirmation. The two forms are mutually exclusive; `--replace`
remains available only with a retained backup UUID. At the SDK boundary, pass
`LocalArchiveRestoreSource(path="./backup.zip")` to the existing
`EnvironmentResource.refresh_database_command()` method. The archive is
validated and consumed through a private snapshot without creating a catalogue
backup row or exposing the source path in output.

When import, verification, filestore restore, and neutralization succeeded but
an administrator reset or default publication failed, inspect the retained
target before retrying:

```bash
odcli db restore --complete restored_db --dry-run
odcli db restore --complete restored_db --update-module base --yes
```

Completion requires the exact project-owned target and a non-null checkpoint;
legacy incomplete bindings remain ineligible and continue through the guarded
ordinary restore retry. Module updates are optional and explicitly named; the
command never infers modules or runs `-u all`. Repeated completion after
publication is a no-op. The SDK exposes the same inspectable boundary through
`EnvironmentResource.complete_restore_command(project, target_database,
update_modules=(...))`.
The default changes only after restore, neutralization, postcondition, audit,
and optional admin reset complete. Ctrl-C returns exit `130`; JSON/TOON keep
one progress-free document on stdout and put sanitized diagnostics on stderr.
The public SDK exposes these typed operations directly while CLI-only resource
diagnosis remains CLI-private.

### Resumable lifecycle recovery

Project initialization and database preparation retain durable intent while
keeping success truthful. An identical Compose init resumes the existing
cluster and SQL bootstrap checks when either postcondition is missing; once
both are proven, a complete retry verifies them without recreating `tmp`. The
CLI's Rich, JSON, and TOON no-op envelopes preserve the requested `dry_run`
value.

Restore failure context and `DatabaseInventoryItem.restore_state` distinguish
an `incomplete` target from a completed restore. The state is published only
after the captured existence probe proves the exact selected database in the
active owned cluster, with the selected source provenance. It is diagnostic
and recoverable, never ready or default. The existing guarded drop/retry path
revalidates cluster, endpoint, target, provenance, volume, active-use, and
filestore containment at execution time; no exact binding means no destructive
authority.

Successful project-owned default switching updates the manifest and generated
`db_name`/`dbfilter` together under the preparation lock while preserving
unrelated settings. External source configs remain byte-for-byte unchanged.
Atomic per-file replacement and ordinary-exception compensation cover normal
write failures; a host crash between replacements is a documented recovery
window repaired by later init or preparation drift reconciliation.

## Modules and translations

Module discovery is exposed from an instance and reads safe literal manifests
on demand. It does not execute `__manifest__.py` or persist a second catalogue:

```python
for module in instance.modules.catalogue():
    print(module.name, module.path, module.depends)

order = instance.modules.install_order(("sale",))
print(order.modules)
```

The CLI adds `module info`, `module where`, `module deps`, and
`module install-order`; `module update --changed` reuses the captured changed
file selection and fails closed for unmapped or not-installed modules.
Translation export remains a CLI workflow. It optionally validates generated
PO input with an absolute `msgfmt` executable and `LC_ALL=C`; an unavailable
tool is reported as a typed result and is never installed as a package
dependency. Publication is atomic and `--dry-run` does not write output.

## Git workflow

The public instance exposes a concrete tracker-neutral Git resource. It uses
staged files, the shared immutable command boundary, and the module catalogue
for scope inference:

```python
context = instance.git.commit_context("describe the staged change", ticket="PROJ-123", tag="DOC")
print(context.message)

check = instance.git.check(base="main")
print(check.valid, check.issues)

commit = instance.git.commit_command(context)
print(commit.plan)
```

`git absorb` is an optional captured `git-absorb` adapter. `git sync` fetches,
rebases, validates the result, and can publish only the same branch to an SSH
`origin`; a stale remote lease or conflict fails without an automatic retry.
Configured ticket links use `ticket_link_enabled` and `ticket_base_url` in the
project manifest. Historical vendor-specific settings are rejected or require
actionable migration, and no external tracker or forge client is contacted.
Generated messages place the bare HTTP(S) URL in the second paragraph; history
validation also retains angle-bracketed links from existing commits and accepts
standard `Co-authored-by` trailers. Project-aware `commit_command()` accepts a
verified Multica member UUID without switching to explicit repository mode.

Machine-readable CLI output uses the explicit leaf-local `--format json` or
`--format toon` selector; the removed `--json` option is not a compatibility
alias. Eligible bounded results may additionally use typed dotted `--fields`
projection. Machine documents and `env path` preserve absolute paths; only
human Rich presentation may shorten paths beneath `HOME`.

## Snapshot monitoring

```python
from odoo_instance_sdk import EnvironmentMonitor

monitor = EnvironmentMonitor()
snapshot = monitor.snapshot()

for project in snapshot.projects:
    print(project.id, project.name)
```

For a finite, inspectable snapshot use `snapshot_command()`:

```python
command = monitor.snapshot_command()
print(command.plan)  # Git/storage/Docker/PostgreSQL probes are visible
snapshot = command.run()
```

`watch()` is the deliberate unbounded exception: each tick creates and runs a
fresh command, so probes and ledgers are never reused across ticks.

The Python monitor returns typed models. The local HTTP interface exposes the
same snapshot contract at `/api/v1/snapshot`; see the README for its security
and deployment boundaries.

Each project and environment snapshot also carries a publication projection:
`unpublished`, `available`, `backend_unavailable`, or `error`, with a sanitized
reason, route identity, and optional external URL. The projection is read from
the single OdCLI-owned Caddy route file and correlated with the runtime's local
HTTP endpoint; the local endpoint remains a separate diagnostic value. A route
read failure affects publication only and does not hide runtime facts.

The panel uses the external URL only when the state is `available`; otherwise
its external action is disabled. For an external panel deployment, configure
exact allowed hosts and trusted proxy peers. Forwarded origin headers from any
other peer are rejected, CSRF cookies are secure, and pgAdmin remains disabled
outside local mode. Publication and unpublication are exposed as top-level CLI
leaves and do not add a second persistence layer.

## Process and checkout inventory

`EnvironmentMonitor.processes_command()` projects one `ProcessInventory` from
a single canonical snapshot: runtime processes, CPU/memory metrics, and
resource totals. `processes()` is the convenience sibling that delegates once
to `processes_command()` and runs it:

```python
from odoo_instance_sdk import EnvironmentMonitor, ProcessInventory

monitor = EnvironmentMonitor()
command = monitor.processes_command()
print(command.plan)  # redacted single-snapshot plan
inventory: ProcessInventory = command.run()
print(inventory)
```

`EnvironmentMonitor.checkout_inventory_command()` projects one
`CheckoutInventory` from a single snapshot: the registered environments
grouped by project, with their worktree, branch, and runtime state.
`checkout_inventory()` delegates to it:

```python
from odoo_instance_sdk import CheckoutInventory

command = monitor.checkout_inventory_command()
print(command.plan)
checkouts: CheckoutInventory = command.run()
for project in checkouts.projects:
    print(project.id, [env.name for env in project.environments])
```

Both are bounded read-only leaves (the CLI `odcli ps` spelling uses
`processes_command()`) and never spawn a child or mutate state.

## Detached Odoo launch

`instance.run_detached_command()` captures one detached Odoo launch plan and
returns a `Command[DetachedLaunchResult]`. The preview is redacted and never
spawns; `.run()` launches Odoo in the background and returns once it is alive
with its pid, endpoint, log path, and bounded HTTP-port provenance:

```python
from odoo_instance_sdk import OdooClient, OdooClientConfig

client = OdooClient(config=OdooClientConfig(executable="odoo-bin"))
instance = client.instance.from_config("./odoo.conf")

command = instance.run_detached_command(args=("--dev=reload",))
print(command.plan)  # redacted detached argv
result = command.run()  # DetachedLaunchResult
print(result.pid, result.http_endpoint, result.log_path, result.http_port)
```

`http_port` is the selected integer endpoint. `http_port_selection` is `null`
for environment-owned runs, or one of `explicit`, `automatic_reused`, and
`automatic_fallback` for main-project runs. `http_port_fallback_reason` is
`null`, `occupied` (the configured endpoint is listening), or `unavailable`
(the endpoint is reserved or otherwise unavailable). These fields contain no
host paths or secrets. A foreground Rich run also prints a notice when it
falls back to another port.

`instance.run_detached()` is the convenience sibling that delegates once to
`run_detached_command()` and runs it. The CLI spelling is `odcli run -d`.

## Backup project ownership

`BackupCatalog.relink_backup_project(backup_id, project_id)` rebinds a
retained backup record to the canonical project id after a project-owned
remote download. It is a catalogue-only mutation and does not move files:

```python
from odoo_instance_sdk.storage.backup_catalog import BackupCatalog

catalog = BackupCatalog.default()
catalog.relink_backup_project("00000000-0000-0000-0000-000000000001", "my-project")
```

## Bug-report drafts and GitHub submit

`bug_report_init_command()` and `bug_report_submit_command()` are the public SDK
primitives for the bug-report workflow. The CLI delegates to them; no
`cli_only_reason` is used. `init` creates a UUID draft under
`get_user_root()/bug-reports/<REPORT_ID>/`; `submit` validates structure,
review approval, and payload hash before invoking `gh` through `internal/proc`.

```python
from odoo_instance_sdk.bug_report import (
    bug_report_init_command,
    bug_report_submit_command,
)

init = bug_report_init_command(
    title="stop does not stop foreground run",
    kind="bug",
)
print(init.plan)
draft = init.run()
print(draft.report_id, draft.report_md_path)

submit = bug_report_submit_command(draft.report_id, dry_run=True)
print(submit.plan)
preview = submit.run()
print(preview.report_valid, preview.submit_ready)
```
