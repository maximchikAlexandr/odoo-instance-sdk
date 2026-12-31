## Purpose

Click CLI adapter over the SDK for project init, environment lifecycle, diagnostics, and local Odoo automation.
## Requirements
### Requirement: Click entry point

SDK MUST добавлять один Click entry point:

```toml
[project.scripts]
odcli = "odoo_instance_sdk.cli:cli"
```

CLI — тонкий adapter над SDK, не оркестратор процессов.

Help и synopsis MUST показывать полный command surface:

```text
odcli [--project PATH] COMMAND
odcli [--project PATH] [--env SELECTOR] <instance-command>

odcli init [OPTIONS]
odcli remove|rm (--project PATH | --project-id ID) [--purge] [OPTIONS]
odcli env checkout BRANCH [OPTIONS]
odcli env sync [ENVIRONMENT] [OPTIONS]
odcli env list [OPTIONS]
odcli env remove [ENVIRONMENT]... [OPTIONS]
odcli run [OPTIONS]
odcli logs [-n|--tail N] [-f|--follow]
odcli shell [-- ODOO_ARGS...]
odcli doctor [OPTIONS]
odcli monitor [--headless] [--host HOST] [--port PORT] [--no-open]
odcli eval EXPRESSION [OPTIONS]
odcli exec SCRIPT [-- SCRIPT_ARGS...]
odcli test [TARGET] [OPTIONS]
odcli module list [MODULE...] [OPTIONS]
odcli module update MODULE... [OPTIONS]
odcli module test MODULE... [OPTIONS]
odcli translations export --module MODULE... [OPTIONS]
odcli deps verify [OPTIONS]
odcli vscode generate [OPTIONS]
odcli debug start [OPTIONS]
odcli debug continue [OPTIONS] [-- COMMAND...]
odcli debug context [OPTIONS]
odcli debug eval EXPR [OPTIONS]
odcli debug step [over|in|out]
odcli debug pause
odcli debug restart
odcli debug stop
odcli ps [OPTIONS]
```

#### Scenario: Help shows full command surface

- **WHEN** `odcli --help` runs
- **THEN** shows init, canonical remove with alternate spelling rm, env, run, logs, shell, doctor, monitor, eval, exec, test, module, translations, deps, vscode, debug, ps

### Requirement: CLI not a third runtime

`odcli` MUST NOT: стартовать/останавливать/регистрировать процессы сам, держать process table, писать generated config в обход `EnvironmentResource`, реализовывать Git/`uv`/lock API, угадывать environment по recency или по «единственному ready».

`odcli` MAY: резолвить project/environment по двум правилам, печатать human text или один JSON envelope, вызывать `EnvironmentResource` и `OdooInstance`. CLI MUST NOT acquire flock.

#### Scenario: No process table in CLI

- **WHEN** `odcli run` executes
- **THEN** CLI calls `from_environment()` + `run_foreground()`, does not register/manage process itself

### Requirement: Context-aware command resolution

Instance commands MUST resolve one runtime context in this order:

1. An explicit `--env SELECTOR`; failure to resolve it MUST be terminal and MUST NOT fall back.
2. The exact registered worktree containing the current directory.
3. An explicit `--project PATH`, or otherwise the nearest initialized project manifest found upward from the current directory to the Git/filesystem boundary.
4. Otherwise an actionable context-resolution error.

The first two cases produce an environment context; the third produces a project context. Resolution MUST NOT select an environment by recency or because it is the only ready environment. Project fallback MUST NOT create or catalogue a synthetic environment.

#### Scenario: Explicit environment wins

- **WHEN** an instance command receives a valid explicit `--env` while current directory is inside an initialized project
- **THEN** it uses the selected environment and does not fall back to project context

#### Scenario: Invalid explicit environment does not fall back

- **WHEN** an instance command receives an unknown or ambiguous explicit `--env`
- **THEN** it fails with the environment resolution error before project resolution or runtime work

#### Scenario: Exact worktree wins over project

- **WHEN** an instance command runs inside an exact registered worktree with no explicit environment
- **THEN** project and environment are inferred from that worktree record

#### Scenario: Main checkout uses project context

- **WHEN** `odcli run` executes in an initialized main checkout with no explicit environment and no exact worktree match
- **THEN** it resolves the nearest project manifest and uses project context

#### Scenario: Project is not an environment

- **WHEN** an instance command resolves project context
- **THEN** no environment record is created, selected, or added to `odcli env list`

#### Scenario: Inside registered worktree

- **WHEN** `odcli run` executes inside an exact registered worktree
- **THEN** project and environment are inferred from the worktree record

#### Scenario: Outside worktree without flags

- **WHEN** `odcli run` executes outside an initialized project and registered worktree without `--env` or `--project`
- **THEN** it fails with guidance to initialize/select a project or select/cd into an environment

#### Scenario: Single ready not silently selected

- **WHEN** a project has exactly one ready environment, current directory is not in its worktree, and no `--env` is supplied
- **THEN** that environment is never selected implicitly and project fallback is used only when the project itself is initialized

### Requirement: SDK-first CLI leaf contract

Every entry in the test-owned `PUBLIC_LEAF_CASES` SHALL carry exactly one of: an `sdk_primitive` referencing the public typed SDK call the CLI delegates to, or a `cli_only_reason` with a concrete transport/presentation reason why the operation stays CLI-only. A generic formulation such as "convenient for CLI" SHALL NOT be accepted. A new CLI leaf SHALL NOT pass contract tests without one of these two values.

CLI callbacks SHALL NOT build a self-contained domain read/mutation/spawn operation through `internal.*` when a public typed SDK primitive applies. The SDK SHALL own typed inputs/results, `Command`, immutable plans, revalidation, process/actions, cleanup, and failure semantics. Convenience methods SHALL delegate to the corresponding `*_command()` sibling and SHALL NOT rebuild the snapshot. The public SDK SHALL NOT export Click context, Rich renderables, CLI envelopes, or private executor callbacks.

#### Scenario: Every leaf has a primitive or reason

- **WHEN** the `PUBLIC_LEAF_CASES` contract test runs
- **THEN** every entry has either a non-empty `sdk_primitive` or a concrete `cli_only_reason`

#### Scenario: New leaf without primitive or reason is rejected

- **WHEN** a new CLI leaf is added without `sdk_primitive` or `cli_only_reason`
- **THEN** the contract test fails

#### Scenario: CLI-only reason is concrete

- **WHEN** a `cli_only_reason` is inspected
- **THEN** it names a specific transport or presentation boundary, not a general convenience statement

### Requirement: Project resolution order

Project resolution MUST follow this order.

1. Explicit global `--project PATH` (любой путь внутри project).
2. Exact registered worktree containing current directory, resolved через canonical Git common dir.
3. Ближайший `.odcli/project.toml` от current directory вверх до Git/filesystem boundary.
4. Иначе — ошибка с подсказкой `odcli init` или `--project`.

This is the project-identity projection of the instance-command order: explicit `--env` → exact registered worktree → explicit `--project`/nearest manifest → error.

#### Scenario: Explicit --project

- **WHEN** `odcli --project /path/to/repo env list`
- **THEN** project resolved from explicit flag

#### Scenario: Nearest project.toml

- **WHEN** `odcli env list` in subdir of repo with `.odcli/project.toml` and no exact registered worktree
- **THEN** project resolved from nearest manifest upward

#### Scenario: Exact worktree wins over nearest manifest

- **WHEN** cwd is inside an exact registered worktree that also has a nearest `.odcli/project.toml`
- **THEN** project identity comes from that worktree record rather than walking to a different manifest

### Requirement: Environment resolution for instance commands

Instance commands (`run`, `logs`, `shell`, `eval`, `exec`, `test`, `module`, `translations`, `deps verify`, `vscode generate`, and `debug`) MUST consume the shared `environment | project` resolver. Commands whose required state is available from either context MUST operate on both. A command that requires environment-owned state or lifecycle metadata MUST reject project context with an actionable error and MUST NOT fabricate an environment. `debug` requires a ready environment UUID and MUST reject project-only context before creating a session.

Test target, working-directory, and addon resolution MUST begin only after runtime context is resolved and MUST NOT select a different environment or project.

#### Scenario: Explicit environment precedes addon selection

- **WHEN** `odcli --env <uuid> test sale` runs
- **THEN** environment resolution completes before addon selection

#### Scenario: Project-capable command accepts main checkout

- **WHEN** a project-capable instance command runs under an initialized main checkout without `--env`
- **THEN** it uses the project runtime configuration

#### Scenario: Environment-only command rejects project context

- **WHEN** a command requiring environment-owned artifacts resolves only a project context
- **THEN** it returns an actionable error without catalog mutation or subprocess launch

#### Scenario: Explicit --env

- **WHEN** `odcli --env <uuid> test sale` runs
- **THEN** the environment is resolved from the explicit selector before addon selection

#### Scenario: Ambiguous name

- **WHEN** `odcli --env "feat" test sale` matches two environments
- **THEN** it fails with the candidate list and performs no addon, Git, preflight, project fallback, or Odoo work

#### Scenario: Debug rejects a project-only checkout

- **WHEN** `odcli debug start` resolves only an initialized project
- **THEN** it fails before daemon or Odoo spawn and does not invent an environment id

### Requirement: Command-specific context rules

Command-specific context handling MUST follow these rules.

- `env checkout BRANCH` и `doctor` требуют project context;
- `env list` вне project context эквивалентен `env list --all-projects` и читает durable global registry; `--all` означает include removed;
- lifecycle `env sync/remove [ENVIRONMENT]` используют positional selector; без него команда разрешена только из exact registered worktree. Root `--env` с lifecycle command — usage error;
- root context options `--project`/`--env` должны появляться в resolved plan/JSON provenance как `explicit` или `cwd`; поле `defaulted` для environment не используется.

#### Scenario: --env with lifecycle command

- **WHEN** `odcli --env <uuid> env remove`
- **THEN** usage error; lifecycle commands use positional selector

#### Scenario: env sync from worktree without positional

- **WHEN** `odcli env sync` inside exact registered worktree (no positional ENVIRONMENT)
- **THEN** command allowed; environment inferred from worktree

#### Scenario: env list --all-projects from anywhere

- **WHEN** `odcli env list --all-projects` executed outside any project
- **THEN** reads durable global registry, no project context required

### Requirement: Stable machine output

The bounded structured leaf inventory SHALL be the current test-owned `PUBLIC_LEAF_CASES` entries classified as document-capable, including their declared dry-run variants; this change SHALL NOT create or freeze a second leaf-name list. Each bounded leaf SHALL accept its registered command-local `--format rich|json|toon`; `rich` SHALL be the default. Removed `--json` SHALL be an ordinary Click usage error with exit code `2`. `--format json` SHALL be the only JSON selector. Supplying `--json` with `--format` SHALL also be a Click usage error with exit code `2`. During normal execution, `run`, interactive `shell`, `psql`, and `logs --follow` SHALL remain raw-streaming and SHALL not emit document output or use a Rich live wrapper. Eligible spawning `run` and `shell` SHALL accept document-format options only together with `--dry-run`; those dry-run paths SHALL suppress native execution and emit one bounded plan document in Rich, JSON, or TOON. `psql --dry-run` SHALL remain an explicit plan-only exception that emits the shared sanitized native command plan without spawning; normal `psql` remains raw passthrough and SHALL continue to reject `--format` and `--json`.

The CLI SHALL define one CLI-only `OutputMode` with values `rich`, `json`, and `toon`. The mode and envelope types SHALL NOT become public SDK models or FastAPI response models. Each successful or failed bounded operation SHALL first build one JSON-safe CLI envelope v1 containing `schema_version`, `ok`, `command`, `context`, `provenance`, `dry_run`, and `warnings`; success SHALL contain equal `result` and `data`, while failure SHALL omit top-level `result` and `data` and SHALL contain stable `error.code` and sanitized `error.message`. `error` SHALL additionally contain an operation-specific JSON-safe `details` field when the capability contract requires structured diagnostics; failures without structured details SHALL omit it and retain their existing v1 shape.

JSON and TOON SHALL serialize that exact envelope without building format-specific result graphs. Decoding a TOON document with the selected strict decoder SHALL yield the same JSON value as decoding JSON output for the same operation. Machine modes SHALL emit exactly one UTF-8 document to stdout with no ANSI, prompt, status, progress, or external log text; diagnostics SHALL go to stderr. Renderer selection SHALL NOT change operation execution, exception mapping, or exit code. When a canonical bounded leaf or its supported dry-run has a valid explicit `--format json` or `--format toon`, parameter conversion, required-argument, range, choice, and typed `--fields` validation failures SHALL emit the same envelope with `error.code="usage_error"`, exit `2`, and no operation effects. The JSON and TOON documents SHALL encode the same envelope. Unknown commands, invalid or missing format selectors, and normal native/live modes outside the bounded contract SHALL retain Click's stderr usage output and exit `2`. The implementation SHALL reuse Click's command tree and the shared output pipeline and SHALL NOT parse argv a second time.

For `remove`, `env remove`, `backup delete`, `db restore`, and `db drop`, JSON and TOON document modes SHALL never call `click.confirm`. Without the operation's required explicit confirmation, they SHALL NOT execute mutation and SHALL emit exactly one sanitized failure envelope with `error.code="confirmation_required"` and exit code `1`. `remove --purge` SHALL require the exact `--confirm-project` token and SHALL NOT accept `--yes` as a substitute. Other listed lifecycle commands retain their existing `--yes` contract. Dry-run SHALL never prompt and SHALL remain non-mutating.

Rich renderers SHALL remain adjacent to the concrete commands whose typed results they render. They SHALL use `Table`, `Status`, `Progress`, and `Live` only when appropriate to the operation and SHALL NOT introduce a generic renderer interface, registry, or DSL. `db stats` and `db bloat` SHALL render separate tables and indexes tables rather than one sparse combined table.

#### Scenario: JSON envelope

- **WHEN** `odcli env list --format json` executes
- **THEN** stdout contains exactly one versioned envelope and no progress or log text

#### Scenario: JSON alias preserves envelope v1

- **WHEN** `odcli env list --json` is invoked
- **THEN** Click exits `2` before the operation runs
- **AND** `odcli env list --format json` against the same frozen result emits envelope v1 with no ANSI or diagnostic text

#### Scenario: TOON is semantically equal to JSON

- **WHEN** a bounded command succeeds or fails once and its envelope is emitted as JSON and TOON
- **THEN** strict TOON decoding and JSON decoding produce equal Python builtins including `result`/`data`, context, provenance, warnings, and error fields

#### Scenario: Conflicting alias is usage error

- **WHEN** a caller supplies `--json --format toon`
- **THEN** Click exits `2`, does not execute the operation, and does not emit a partial machine document

#### Scenario: Machine diagnostics stay on stderr

- **WHEN** a bounded machine-mode operation reports a sanitized diagnostic in addition to its result
- **THEN** stdout contains one JSON or TOON envelope and the diagnostic is written only to stderr

#### Scenario: Structured failure details preserve the failure variant

- **WHEN** a bounded operation has structured diagnostics required by its capability contract
- **THEN** the machine document has `ok=false`, omits top-level `result` and `data`, retains `error.code` and sanitized `error.message`, and stores those diagnostics only in JSON-safe `error.details`
- **AND** a failure without such diagnostics omits `error.details`

#### Scenario: Machine mutation requires explicit confirmation

- **WHEN** `remove`, `env remove`, `backup delete`, `db restore`, or `db drop` runs in JSON/TOON mode without its required explicit confirmation and without `--dry-run`
- **THEN** no prompt or mutation occurs, stdout contains one `confirmation_required` failure envelope, and the command exits `1`

#### Scenario: Explicit machine mutation executes

- **WHEN** a supported mutating lifecycle leaf is invoked with its required explicit confirmation in JSON/TOON mode
- **THEN** the same operation runs once and its result is emitted under the normal renderer-independent exit mapping

#### Scenario: Machine remove requires exact project confirmation

- **WHEN** `odcli remove --purge --project-id ID --format json|toon` is invoked without the exact `--confirm-project` token
- **THEN** no prompt is rendered, removal is not called, stdout contains one failure envelope with `error.code="confirmation_required"`, and the command exits `1`

#### Scenario: Explicit machine project purge executes

- **WHEN** `odcli remove --purge --project-id ID --confirm-project TOKEN --format json|toon` receives the exact token
- **THEN** the same captured removal command runs once and its result is emitted as one document under the normal renderer-independent exit mapping

#### Scenario: Secrets redacted

- **WHEN** an error occurs during checkout or resource lifecycle execution
- **THEN** every machine or Rich error message redacts passwords, config bodies, sensitive environment values, and captured secrets before emission

#### Scenario: Diagnostic machine formats share one result graph

- **WHEN** one frozen diagnostic or resource result is projected as JSON and TOON
- **THEN** both decoded envelopes contain equal typed fields, numeric byte fields, warnings, and completeness state

#### Scenario: Native command dry-run supports every bounded format

- **WHEN** `odcli run --dry-run` or spawning `odcli shell --dry-run` is requested with `--format rich|json|toon`
- **THEN** output contains exactly one bounded plan with `dry_run=true` in the selected format
- **AND** `--json` is a Click usage error with exit code `2`
- **AND** no native child stream starts

#### Scenario: Normal native command stays raw

- **WHEN** `odcli run` or interactive `odcli shell` executes without `--dry-run`
- **THEN** its inherited stream is not wrapped in a bounded document or Rich live view

#### Scenario: Normal native command rejects machine options

- **WHEN** `odcli run` or spawning `odcli shell` is invoked with `--format` or `--json` but without `--dry-run`
- **THEN** Click exits `2` before invoking SDK code or starting a process

#### Scenario: Canonical bounded inventory remains single-source

- **WHEN** the stable machine-output characterization gate compares the documented normal-execution leaves
- **THEN** they equal test-owned `PUBLIC_LEAF_CASES`, including `remove` and every backup, database, resource, and `ps` leaf
- **AND** no second bounded-leaf table is introduced

#### Scenario: Mutating lifecycle dry-runs are canonical leaves

- **WHEN** the characterization gate exercises `remove --purge`, `backup delete`, `db restore`, or `db drop` with `--dry-run` in every shared format
- **THEN** each appears exactly once in test-owned `PUBLIC_LEAF_CASES` as `mutating-or-spawning` with required dry-run support
- **AND** no file, database, configuration, process, route, container, volume, or catalogue mutation occurs

#### Scenario: Debug leaves are bounded

- **WHEN** the characterization gate exercises every `debug` verb with `--dry-run` in Rich, JSON, and TOON
- **THEN** each verb appears once in `PUBLIC_LEAF_CASES` with a public debug SDK primitive and required dry-run support
- **AND** `--json` on a debug verb exits `2` before any session work

#### Scenario: Database drop is a canonical bounded leaf

- **WHEN** the stable machine-output characterization gate exercises `db drop DATABASE --dry-run` in every shared format
- **THEN** `db drop` appears exactly once in test-owned `PUBLIC_LEAF_CASES` as `mutating-or-spawning` with required dry-run support
- **AND** no database, session, or catalogue mutation occurs

#### Scenario: Machine remove requires explicit confirmation

- **WHEN** `odcli env remove ENV --format json` or `--format toon` is invoked without `--yes`
- **THEN** no prompt is rendered, removal is not called, stdout contains one failure envelope with `error.code="confirmation_required"`, and the command exits `1`

#### Scenario: Explicit machine remove executes

- **WHEN** `odcli env remove ENV --yes --format json` or `--format toon` is invoked
- **THEN** the same removal operation runs once and its result is emitted as one document under the normal renderer-independent exit mapping

#### Scenario: Supported machine usage error
- **WHEN** a canonical bounded leaf with valid explicit JSON or TOON format receives an invalid number, rejected range, unknown typed field, or missing required argument
- **THEN** stdout contains exactly one v1 failure document with `error.code="usage_error"`, exit code is `2`, stderr has no competing Rich usage document, and no operation runs

#### Scenario: Unsupported parse boundary stays native
- **WHEN** the command is unknown, the format selector is invalid or unresolved, or a native/live path has no supported document contract
- **THEN** Click writes its normal human usage error to stderr, exits `2`, and no machine document is invented

#### Scenario: TOON usage error is semantically equal to JSON
- **WHEN** the same supported validation failure is emitted once as JSON and once as TOON
- **THEN** strict TOON decoding and JSON decoding produce equal envelope values

#### Scenario: Secrets remain redacted
- **WHEN** any bounded success, operation failure, or supported usage failure is emitted
- **THEN** every machine or Rich message redacts passwords, config bodies, sensitive environment values, captured secrets, and unsafe terminal control text

### Requirement: Exit codes

CLI commands MUST use the following exit codes.

Exit codes:

- `0` — success;
- `1` — failure;
- `2` — Click usage error;
- `130` — interrupt (Ctrl+C).

Raw run/shell передают Odoo streams как есть.

#### Scenario: Success exit 0

- **WHEN** `odcli env list` succeeds
- **THEN** exit code 0

#### Scenario: Usage error exit 2

- **WHEN** `odcli env checkout` без branch argument
- **THEN** exit code 2 (Click usage)

#### Scenario: Ctrl+C exit 130

- **WHEN** `odcli run` interrupted by Ctrl+C
- **THEN** foreground process group stopped, exit code 130

### Requirement: `odcli run`

`odcli run` SHALL launch the resolved Odoo runtime from either a ready environment or an initialized project. For project context, it SHALL derive the Python executable, Odoo entry point, source Odoo config, runtime working directory, preferred HTTP port, default database, default run arguments, and project PostgreSQL binding from `.odcli/project.toml` and the referenced config. Missing required runtime fields or files SHALL fail before process construction with a sanitized actionable error.

The command SHALL preserve the existing literal `--` delimiter rule, exact passthrough argument order, protected runtime-identity validation, free-port preflight, dry-run rendering, inherited native streams, foreground process-group cleanup, and exit-code behavior. Project context has no environment use metadata, so it SHALL NOT call `EnvironmentResource.record_use()`; environment context SHALL retain its existing record-use behavior after successful preflight and before execution.

The command SHALL accept `-d, --detach` to launch Odoo detached. When the effective `odoo.conf` has an explicit non-empty `logfile`, that path SHALL be used. When `logfile` is absent or empty, the command SHALL choose `odoo.log` next to the effective `odoo.conf`, create the missing parent directory and file before spawn, and pass `--logfile {path}` via `resolve_effective_logfile()` in `resources/instance/runtime.py` after the protected-option check (user `--logfile` after `--` remains rejected) WITHOUT editing the user's `odoo.conf`. The same resolver SHALL be used by `odcli logs`, the structured result, and runtime metadata. New isolated environments SHALL write an environment-owned `<environment-root>/odoo.log` into generated `odoo.conf` and create the file with the other artifacts. The same fallback SHALL apply to old/partial isolated configs. Two isolated environments of one project SHALL use different logfiles. `--dry-run` SHALL show the resolved logfile path without creating the directory or file. An unwritable fallback SHALL fail before spawn with a clear message and the exact path. `-d` after the literal `--` SHALL be treated as a native Odoo argument and SHALL NOT be interpreted as the OdCLI option.

#### Scenario: Project run needs no runtime path arguments

- **WHEN** `odcli run` executes from an initialized main checkout whose manifest references valid Python, Odoo entry point, and config
- **THEN** it constructs and launches the foreground command without requiring those paths as CLI arguments

#### Scenario: Project defaults and passthrough compose deterministically

- **WHEN** project context defines default run arguments and the caller supplies allowed arguments after `--`
- **THEN** the captured command contains project defaults followed by the exact caller arguments in their original order

#### Scenario: Project dry-run has no side effects

- **WHEN** `odcli run --dry-run` resolves project context
- **THEN** it emits the bounded execution plan without starting Odoo, mutating the environment catalogue, or writing use metadata

#### Scenario: Environment run retains metadata behavior

- **WHEN** `odcli run` resolves a ready environment and the port preflight succeeds
- **THEN** it records environment use exactly once before executing the captured foreground command

#### Scenario: Native process contract is context-independent

- **WHEN** an environment-based or project-based foreground run exits non-zero or is interrupted
- **THEN** native streams are preserved, the actual exit code is returned, and interrupt cleanup returns exit `130`

#### Scenario: Port conflict deterministic error

- **WHEN** `odcli run -- --dev=reload` finds the effective bound port occupied
- **THEN** it returns `port-conflict` with ownership unknown and performs no foreground command construction, use update, config change, or process launch

#### Scenario: Free port starts Odoo

- **WHEN** `odcli run -- --dev=reload --log-level debug --dev=xml` finds the effective port free
- **THEN** it captures `run_foreground_command` once with the exact delimiter arguments and executes that captured command

#### Scenario: Delimiter is required for native arguments

- **WHEN** a caller invokes `odcli run --dev=reload` without the `--` delimiter
- **THEN** Click reports an unknown-option usage error with exit code `2` before SDK resolution or launch

#### Scenario: Bare positional input is rejected

- **WHEN** a caller invokes `odcli run sale` without a literal `--`
- **THEN** the command reports a usage error with exit code `2` and performs no SDK resolution, use update, command construction, or launch

#### Scenario: Protected override is rejected before spawn

- **WHEN** `odcli run -- --database other` or another protected runtime-identity override is invoked
- **THEN** the SDK validator returns a sanitized error before command execution and no child process starts

#### Scenario: Dry-run and execution use one captured argv

- **WHEN** the same allowed delimiter arguments are supplied to dry-run and normal execution under a recording executor
- **THEN** dry-run displays the exact captured foreground step and normal execution consumes it without reconstructing argv

#### Scenario: Native TTY and exit behavior remain unchanged

- **WHEN** `odcli run -- --workers=2` executes normally, exits non-zero, or is interrupted
- **THEN** inherited stdin/stdout/stderr remain native, the real exit code is returned, and interrupt cleanup preserves exit `130`

#### Scenario: Detached flag after literal delimiter is native

- **WHEN** `odcli run -- -d` is invoked
- **THEN** `-d` is passed to Odoo as a native argument and is not interpreted as the detach option

#### Scenario: Detached run provisions an effective logfile

- **WHEN** `odcli run --detach` runs with an `odoo.conf` that has no `logfile`
- **THEN** the command chooses `odoo.log` next to the effective config, creates the parent directory and file before spawn, passes the path to Odoo without editing the user's config, and uses the same path for `logs`, the structured result, and runtime metadata

#### Scenario: Explicit logfile has priority

- **WHEN** `odcli run --detach` runs with an `odoo.conf` that has a non-empty `logfile`
- **THEN** the explicit path is used and no fallback path is created

#### Scenario: Detached dry-run shows the resolved logfile

- **WHEN** `odcli run --detach --dry-run` runs
- **THEN** the resolved logfile path is shown and no directory or file is created

#### Scenario: Unwritable logfile fallback fails before spawn

- **WHEN** the chosen fallback logfile path cannot be created or opened
- **THEN** the command fails before spawn with `logfile_unwritable` and the exact path

#### Scenario: Two isolated environments use different logfiles

- **WHEN** two isolated environments of one project run detached
- **THEN** each writes to its own `<environment-root>/odoo.log` and their outputs do not mix

### Requirement: `odcli logs`

```bash
odcli logs
odcli logs --tail 50
odcli logs --follow
odcli --project PATH --env SELECTOR logs --follow
```

`odcli logs` MUST remain the raw-text reader and MUST become a Click group whose bare invocation still accepts the existing tail and follow options.

Without `[logging.odoo]`, the bare command MUST:

- resolve the ready environment through the same `ready_instance` path as `run` and `shell`;
- call `instance.iter_logs(tail=N, follow=F)` and write raw log text to stdout;
- accept `-n, --tail INTEGER` (default 100, MUST be `>= 1`) and `-f, --follow`;
- send diagnostics to stderr and use a non-zero failure status;
- exit 130 when follow is interrupted by Ctrl+C;
- avoid asking for config, database, worktree, or Python paths again;
- avoid `record_use`, port preflight, and `postgres up`;
- avoid creating or changing the logfile;
- reject `--grep`, `--errors`, `--since`, and a JSON snapshot on the bare command.

With structured Odoo logging enabled, the bare command MUST keep that raw-text output and those limits, but MUST read `current` when an active run exists and otherwise `last`. It MUST NOT accept an arbitrary filesystem path. Filtering on the bare command remains shell composition: `odcli logs | rg ERROR`.

#### Scenario: Logs inside worktree
- **WHEN** `odcli logs` runs inside a registered worktree with a readable configured logfile and structured logging is off
- **THEN** the last 100 lines of that file are printed on stdout

#### Scenario: Logs follow
- **WHEN** `odcli logs --follow` runs
- **THEN** the CLI streams appended lines until interrupted and exits 130 on Ctrl+C

#### Scenario: Logs missing logfile
- **WHEN** the bound logfile is absent, empty, missing, or unreadable and structured logging is off
- **THEN** the command returns a non-zero error with the resolved path and reason and creates no file

#### Scenario: Invalid tail
- **WHEN** `odcli logs --tail 0` runs
- **THEN** the command returns a deterministic non-zero error

#### Scenario: Structured bare logs select a run
- **WHEN** structured logging is on and `odcli logs` is run without a subcommand
- **THEN** raw text comes from the active run, or from the latest run when none is active, and no JSON snapshot is written

### Requirement: Structured log commands
`odcli logs` SHALL expose `search`, `cursor`, and a nested `mark` group with `create`, `show`, `list`, and `delete`. Search, cursor, and mark reads SHALL use the public instance log operations and SHALL NOT gain a dry-run planner. Mark create, replace, and delete SHALL use one inspectable command whose dry-run changes nothing. Bounded Rich, JSON, and TOON search results SHALL use the shared envelope. The bare logs command and `logs search --follow` SHALL remain streaming exceptions. No separate `errors`, `summary`, `show`, or `around` log command SHALL be added.

#### Scenario: Search uses the shared page
- **WHEN** `odcli logs search --format json` returns a bounded page
- **THEN** the result contains `events`, `next_cursor`, `has_more`, `window_end_cursor`, and `complete`

#### Scenario: Mark dry-run writes nothing
- **WHEN** `odcli logs mark create before-tests --dry-run` runs
- **THEN** the plan is shown and no mark file is created

### Requirement: `odcli shell`

`odcli shell` MUST follow the behavior below.

```bash
odcli shell
odcli --env <environment-id> shell -- --log-level=debug
```

Алгоритм:

1. Выполнить тот же selector/config/Python preflight, что и `run`, без HTTP port check и без `sync_python`.
2. Использовать БД, привязанную к environment: source DB для `shared`, target DB для `copy`.
3. Построить обычный `OdooInstance` через `from_environment()`.
4. Вызвать `OdooInstance.shell()` с `[recorded-python, odoo-bin]`, одним config/DB. Passthrough config/database overrides запрещены.
5. Наследовать stdin/stdout/stderr, signals и exit code штатного `odoo-bin shell`.

#### Scenario: Shell from worktree

- **WHEN** `odcli shell` inside registered worktree
- **THEN** environment + DB inferred, `instance.shell()` executes with bound config/DB

### Requirement: `odcli doctor`

`odcli doctor` MUST follow the behavior below.

```bash
odcli doctor
odcli doctor --json
odcli --project /path/to/repo doctor
```

Read-only checks покрывают manifest, worktrees, `uv`, recorded Python/ownership, dependencies, Odoo/config, catalog, DB/backups, ports и orphaned artifacts.

`doctor` — CLI coordinator над `list`/`get` и filesystem checks, plus internal catalog events. Это не `client.doctor` и не public resource.

Errors дают non-zero; warnings остаются в output. `doctor --fix` не добавляется.

#### Scenario: Doctor detects missing worktree

- **WHEN** `odcli doctor` для environment с missing worktree
- **THEN** warning/error в output, non-zero if error

#### Scenario: Doctor detects missing generated config

- **WHEN** `odcli doctor` для environment с missing generated `odoo.conf`
- **THEN** warning в output

#### Scenario: Doctor detects missing uv

- **WHEN** `odcli doctor` и `uv` not found in PATH
- **THEN** warning/error в output

#### Scenario: Doctor detects recorded Python missing or ownership mismatch

- **WHEN** `odcli doctor` для environment где recorded Python path не существует OR ownership flag mismatched (owned=true но path outside environment root)
- **THEN** warning/error в output

#### Scenario: Doctor detects missing dependency lock

- **WHEN** `odcli doctor` для environment с missing `requirements.lock`
- **THEN** warning в output

#### Scenario: Doctor detects orphaned artifacts

- **WHEN** `odcli doctor` и environment directory существует в `user_data_dir/environments/` но нет matching catalog row
- **THEN** warning об orphaned artifact

#### Scenario: Doctor detects occupied port

- **WHEN** `odcli doctor` для environment с allocated port и `socket.bind` fails
- **THEN** port-occupied в output (diagnostic, не error)

#### Scenario: Doctor detects missing owned backup

- **WHEN** `odcli doctor` для copy environment где owned backup file missing
- **THEN** warning в output

#### Scenario: Doctor shows migrated legacy DB

- **WHEN** `odcli doctor` после cache→data migration
- **THEN** legacy DB shown как migrated legacy artifact

### Requirement: Doctor reports effective Odoo logging
`odcli doctor` structured output SHALL include the effective Odoo logging settings `structured`, `level`, and `handlers`. An absent `[logging.odoo]` section SHALL be reported as structured logging disabled without failing the doctor run for that reason. Doctor SHALL NOT gain a mutable logging configuration command.

#### Scenario: Absent logging section
- **WHEN** `odcli doctor --format json` runs for a project without `[logging.odoo]`
- **THEN** the result reports structured Odoo logging as disabled and the command's success still depends only on the existing checks

#### Scenario: Configured logging section
- **WHEN** the manifest enables structured logging with a level and handlers
- **THEN** the doctor JSON result reports those effective values

### Requirement: Automation commands

`eval`, `exec`, `test`, `module`, `translations export`, `deps verify` и `vscode generate` MUST входить в CLI. Those shell-automation commands MUST NOT add a new public resource. The headless debug capability MAY add one public debug resource, and that resource MUST NOT replace or wrap `eval` or `exec`. RPC fallback MUST NOT использоваться. `eval`/`exec`/`test`/`module`/`translations` MUST использовать `run_shell_script()` или существующий exclusive variant того же Odoo shell primitive.

#### Scenario: Help lists automation commands

- **WHEN** `odcli --help` runs
- **THEN** shows `eval`, `exec`, `test`, `module`, `translations`, `deps`, `vscode`, `debug`

### Requirement: `eval` and `exec`

```bash
odcli eval "env['res.users'].search_count([])"
odcli exec ./script.py -- arg1 arg2
```

- `eval` MUST вычислять одно Python expression в Odoo shell context (`env`, `odoo`, `self`) и возвращать scalar/collection JSON либо typed recordset summary `{model, ids, count}`; unknown objects MUST получать bounded sanitized `repr`.
- `eval` SHALL return captured user stdout separately from the expression result, including print-only `exec(...)`, Unicode/multiline output, and output emitted before an exception.
- Eval failure SHALL distinguish Odoo startup failure from user-code failure and preserve the exception type, message, and relevant traceback/source context after bounded truncation; startup-log prefixes SHALL NOT replace the actual exception. A valid framed user-code exception SHALL produce envelope v1 with `ok=false`, no top-level `result` or `data`, `error.code="eval_user_code_failed"`, and `error.details` containing exactly `result=null`, bounded `user_stdout`, non-null structured `user_error`, and boolean `truncated`. A non-zero eval without a valid framed user-code error SHALL use `error.code="eval_startup_failed"` and SHALL NOT fabricate framed details.
- Rich SHALL label user output separately; JSON and TOON SHALL carry it as a structured field and SHALL never inject raw prints into machine stdout.
- `exec` MUST читать explicit file (`-` означает caller stdin), передавать script через shell stdin и устанавливать predictable `sys.argv` из tokens после `--`.
- `exec` SHALL apply the same framed failure shape and exit behavior as `eval`: a valid framed user-code exception SHALL exit `1` with `ok=false`, no top-level `result` or `data`, `error.code="exec_user_code_failed"`, and `error.details` containing exactly `result=null`, bounded `user_stdout`, non-null structured `user_error`, and boolean `truncated`; a non-zero exec without a valid framed user-code error SHALL use `error.code="exec_startup_failed"` and SHALL NOT fabricate `error.details`.
- default MUST быть best-effort shell rollback. Explicit `--commit` MUST быть виден в plan.
- project config MUST NOT автоматически подставлять eval/exec source.
- All output and diagnostics SHALL remain secret-redacted, and failures SHALL remain non-zero.

#### Scenario: Eval expression
- **WHEN** `odcli eval "1+1"` executes in a supported environment or project context
- **THEN** result `2` is returned separately from an empty captured user-output field and no RPC is used

#### Scenario: Print then fail
- **WHEN** eval runs `exec("print('before'); raise ValueError('failure')")`
- **THEN** the command exits `1` and JSON/TOON emit one failure envelope with `ok=false`, no top-level `result` or `data`, and `error.code="eval_user_code_failed"`
- **AND** `error.details.result` is null, `error.details.user_stdout` contains `before`, `error.details.user_error` identifies `ValueError: failure` with relevant source context, and `error.details.truncated` reports bounded truncation
- **AND** Rich renders those same redacted details as separate result, output, and error sections

#### Scenario: Startup failure has no user-code payload
- **WHEN** eval exits non-zero before producing a valid framed user-code error
- **THEN** the command exits `1` with one failure envelope using `error.code="eval_startup_failed"`, a sanitized message, no top-level `result` or `data`, and no fabricated `error.details`

#### Scenario: Exec script prints then fails
- **WHEN** `odcli exec` runs a script that prints `before` and then raises `ValueError("failure")`
- **THEN** the command exits `1` and JSON/TOON emit one failure envelope with `ok=false`, no top-level `result` or `data`, and `error.code="exec_user_code_failed"`
- **AND** `error.details` contains exactly `result=null`, bounded `user_stdout` containing `before`, non-null structured `user_error` identifying `ValueError: failure` with relevant source context, and boolean `truncated`
- **AND** Rich renders those same redacted details as separate result, output, and error sections

#### Scenario: Exec startup failure has no user-code payload
- **WHEN** exec exits non-zero before producing a valid framed user-code error
- **THEN** the command exits `1` with one failure envelope using `error.code="exec_startup_failed"`, a sanitized message, no top-level `result` or `data`, and no fabricated `error.details`

### Requirement: `module` commands

`odcli module list`, `odcli module update`, and `odcli module test` SHALL remain bounded structured leaves. `module update` SHALL prioritize a valid nonce-framed payload and use the `user_error` or `finalization_error` from the common shell wrapper; when the payload is missing or malformed, it SHALL fall back to the last `_TIMEOUT_TAIL_BYTES = 8192` redacted bytes of `stderr`, not the first N characters. Full unlimited tracebacks SHALL NOT be emitted and existing redaction SHALL NOT be weakened. Rich, JSON, and TOON SHALL return the same stable error code and safe details. Secrets, terminal escapes, and sensitive paths SHALL remain sanitized. The common shell-error contract SHALL be reused; no separate parser for `module update` SHALL be added.

#### Scenario: Module list

- **WHEN** `odcli module list --state installed` executes
- **THEN** installed modules are listed via local Odoo shell

#### Scenario: Requested names remain a list

- **WHEN** `odcli module update sale --yes` builds its Odoo shell source
- **THEN** the search domain receives `['sale']` as a list rather than the string `'["sale"]'`

#### Scenario: Empty recordset is not success

- **WHEN** Odoo returns no upgraded record for a requested module
- **THEN** the command exits non-zero with a sanitized failure and does not emit `ok=true` or claim that module was updated

#### Scenario: Project-context update

- **WHEN** `odcli module update sale --yes` runs from an initialized main checkout without an exact environment
- **THEN** it uses the project runtime and configured database through the existing update command path

#### Scenario: Module test compatibility

- **WHEN** an existing caller invokes `odcli module test comerta_base --test-tags /comerta_base`
- **THEN** the request reaches the same preflight, `OdooTestSpec`, runner, and result path as the top-level command

#### Scenario: long startup log does not hide the traceback

- **WHEN** `odcli module update <MODULE> --yes` fails with a startup log longer than the limit and a traceback at the end
- **THEN** the final error contains the exception type and the root cause

#### Scenario: framed payload has priority

- **WHEN** a valid nonce-framed `user_error` payload is present
- **THEN** it is used with priority over the general `stderr` tail

#### Scenario: fallback uses bounded tail

- **WHEN** the framed payload is missing or malformed
- **THEN** a bounded redacted tail of `stderr` is used and truncation is reported explicitly

#### Scenario: same error code across formats

- **WHEN** `module update` fails and is rendered in Rich, JSON, and TOON
- **THEN** all three return the same stable error code and safe details

### Requirement: `translations export`

```bash
odcli translations export --module comerta_base --language ru_RU
```

Команда MUST подавать exporter через non-TTY stdin в `run_shell_script()`. MUST NOT использовать `--shell-file`. PO имя MUST браться из wizard `name`/`tools.get_iso_codes()` (`ru_RU` → `ru.po`). Public `TranslationResource` MUST NOT существовать.

#### Scenario: ru_RU writes ru.po

- **WHEN** `odcli translations export --module comerta_base --language ru_RU` succeeds
- **THEN** file `ru.po` is written, not `ru_RU.po`

### Requirement: `deps verify`

```bash
odcli deps verify
odcli deps verify --json
```

Команда MUST запускать `uv pip check` плюс imports из addon `external_dependencies['python']` в recorded interpreter.

#### Scenario: Missing import reported

- **WHEN** an addon declares `external_dependencies['python']` import that is missing
- **THEN** `deps verify` reports module/import name and exits non-zero

### Requirement: `vscode generate`

```bash
odcli vscode generate
odcli vscode generate --write
```

The command SHALL accept the shared `environment | project` context. In project context it SHALL derive Python, Odoo entry point, source config, repository root, and configured database from the initialized project; in environment context it SHALL preserve existing generated-config and recorded-runtime behavior. The generated profile SHALL reuse the same resolved runtime/argv source as `odcli run`, including safe `default_run_args` from the resolved project manifest, which SHALL appear in `args` exactly once. An empty `default_run_args` list SHALL add no arguments. Validation of disallowed managed-override families SHALL be preserved. The profile SHALL NOT include automatic module update/install arguments or secrets. Default SHALL print one debugpy profile. Rich, JSON, and TOON SHALL use the shared output contract.

`--write` SHALL create a missing `.vscode/launch.json`. When the file exists and has no SDK-owned Odoo profile, `--write` SHALL insert one while preserving unrelated configurations, compounds, JSONC comments, and other settings. Ownership SHALL be a stable SDK identity bound to the project or environment. A display name SHALL NOT prove ownership, and an unrelated profile with the same name SHALL remain untouched.

The file SHALL retain enough information about the last successfully generated profile to distinguish a resolved-runtime change from a manual edit. An unchanged managed profile SHALL be updated. A profile that already matches the resolved runtime SHALL produce no write. A manual edit SHALL be reported as a field-level conflict and SHALL NOT be overwritten. Invalid or ambiguous JSONC SHALL fail without modification. The write SHALL be atomic and SHALL recheck that the source bytes have not changed between planning and replacement.

`--dry-run` SHALL report create, update, no-op, or conflict, including the exact changed fields, and SHALL use the same captured change and resolved runtime as apply. The implementation SHALL edit only the SDK-owned profile and SHALL NOT serialize the whole document as plain JSON.

#### Scenario: Print profile

- **WHEN** `odcli vscode generate` runs from a complete initialized project with no exact environment
- **THEN** one profile derived from project values is printed and no file is written

#### Scenario: Existing JSONC is preserved

- **WHEN** `--write` targets an existing `.vscode/launch.json`
- **THEN** comments, compounds, unrelated profiles, and a same-name profile without the SDK identity stay byte-stable except for the inserted or updated SDK-owned profile

#### Scenario: Missing file is created

- **WHEN** `--write` targets a project whose `.vscode/launch.json` is absent
- **THEN** the file is created atomically with one SDK-owned profile

#### Scenario: User profiles stay beside the managed profile

- **WHEN** `--write` finds an existing JSONC file with comments, compounds, and profiles that lack the SDK identity
- **THEN** those parts are unchanged and one owned profile is inserted

#### Scenario: Manual edit conflicts

- **WHEN** the SDK-owned profile differs from the last generated profile by a manual field edit
- **THEN** the command reports the conflicting fields and does not modify the file

#### Scenario: Current profile is a no-op

- **WHEN** the SDK-owned profile already matches the resolved runtime
- **THEN** `--write` reports a no-op and does not change the file bytes

#### Scenario: Project default_run_args appear in profile

- **WHEN** `odcli vscode generate` runs from a project with `default_run_args = ["--dev=qweb,xml"]`
- **THEN** the generated profile `args` contain `--dev=qweb,xml` exactly once

#### Scenario: Empty default_run_args add nothing

- **WHEN** `odcli vscode generate` runs from a project with an empty `default_run_args` list
- **THEN** the generated profile `args` contain no extra arguments beyond the required runtime arguments

#### Scenario: Disallowed overrides are rejected

- **WHEN** `default_run_args` contains a managed-override family such as `--config`
- **THEN** the command fails before profile generation with a sanitized actionable error

#### Scenario: Dry-run and apply share one change

- **WHEN** `odcli vscode generate --write --dry-run` reports an update
- **THEN** no file is written, and a later apply of that same captured change writes only the reported fields

### Requirement: Instance commands share one ready path

Project-capable instance commands MUST obtain the client, resolved `environment | project` context, and `OdooInstance` through one shared internal path. Command bodies MUST NOT duplicate context precedence, runtime verification, instance construction, or client construction. Environment-only commands MUST narrow the shared result explicitly and reject project context.

HTTP port preflight applies to `run` and to `debug start`. Both MUST use the existing free-port check before spawn.

#### Scenario: Eval and run share resolve

- **WHEN** `odcli eval 1` and `odcli run` execute under the same supported context
- **THEN** both resolve that context through the shared path rather than command-specific helpers

#### Scenario: Lifecycle remains environment-only

- **WHEN** an environment lifecycle operation is invoked from only the main project checkout without an environment selector
- **THEN** it does not treat the project as a development environment

#### Scenario: Debug start checks the HTTP port

- **WHEN** `odcli debug start` finds the resolved HTTP port occupied
- **THEN** it fails with the existing port conflict before Odoo spawn

### Requirement: CLI does not open the catalog

CLI command bodies, printers и env-list rendering MUST NOT вызывать `get_catalog()` и MUST NOT писать `last_used_at` или environment events напрямую.

`odcli run` MUST вызвать `EnvironmentResource.record_use()` после free-port preflight и MUST NOT вызывать его при `port-conflict`. `odcli debug start` MUST call the same `EnvironmentResource.record_use()` after its free-port preflight succeeds and MUST NOT call it when preflight fails. Other instance commands MUST NOT record `use`.

JSON envelope v1 MUST остаться: `schema_version`, `ok`, `command`, `context`, `provenance`, `dry_run`, `warnings`; success — одинаковые `result` и `data`; error — `error.code` + sanitized `error.message`. Один shared emit path.

Entry point MUST остаться `odoo_instance_sdk.cli:cli`. Имена команд и `from odoo_instance_sdk.cli import cli` MUST сохраниться.

#### Scenario: List JSON does not open catalog

- **WHEN** `odcli env list --format json` prints the envelope
- **THEN** the command does not call `get_catalog()` and does not write environment events

#### Scenario: Port conflict skips use

- **WHEN** `odcli run` hits an occupied port
- **THEN** output is `port-conflict` / ownership-unknown and `record_use` is not called

#### Scenario: Successful run records use on the environment resource

- **WHEN** `odcli run` finds a free port
- **THEN** `EnvironmentResource.record_use()` writes `last_used_at` and `use/succeeded` before `run_foreground()`

#### Scenario: Successful debug start records use

- **WHEN** `odcli debug start` passes the free-port preflight
- **THEN** `EnvironmentResource.record_use()` writes `last_used_at` and `use/succeeded` before the daemon spawn

#### Scenario: Help still lists full command surface

- **WHEN** `odcli --help` runs
- **THEN** shows init, env, run, logs, shell, doctor, monitor, eval, exec, test, module, translations, deps, vscode, debug, ps

### Requirement: `odcli env list`

```bash
odcli env list [--format rich|json|toon]
odcli env list --all [--format rich|json|toon]
odcli env list --all-projects [--format rich|json|toon]
odcli env list --watch [--interval SECONDS]
```

The command SHALL project one frozen `CheckoutInventory` model for Rich, JSON, and TOON. It SHALL invoke `EnvironmentMonitor.snapshot()` exactly once per one-shot rendering and once per live refresh as the canonical source, then build `CheckoutInventory` from that snapshot plus Git facts of the main checkout. It SHALL NOT instantiate `OdooClient` to read backups/environments, query `BackupCatalog`, run Git/Docker/filesystem reconciliation, probe ports, regroup catalog rows into an alternative model, or perform any other collection after the snapshot returns.

The main checkout of each selected project SHALL appear as the first typed row of its group with `kind = main | environment`, a stable `project_id`, and a nullable `environment_id`. The main checkout SHALL NOT be modelled as a synthetic environment. The base row SHALL contain only working identity and state: kind/name and project; branch, short SHA, and canonical worktree path; commits ahead of the base branch plus added and deleted lines; a compact Odoo status `running | stopped | unavailable` without PID or metrics; and the bound database/DB mode when applicable.

Rich SHALL NOT show `OBSERVED`, `ODOO_PID`, `CPU`, `RAM`, `SIZE`, or detailed process/artifact columns; those values live in `odcli ps`. Rich SHALL remain a readable `Table` with headers and checkout rows on both normal and compact terminal widths and SHALL NOT replace the table with `branch=... state=...` blocks. The same table contract SHALL hold under `--watch`. Rich color/ANSI SHALL be enabled only when supported by the output terminal.

`--all-projects` and project-context behavior SHALL remain unchanged. `--all` SHALL request `include_removed=True` only for Rich output so the existing observable contract remains: Rich includes removed rows, while JSON/TOON wrap the default non-removed `CheckoutInventory`. JSON and TOON SHALL use `command="env.list"` and project the same frozen `CheckoutInventory` as Rich; TOON differs only in serialization. The raw `EnvironmentMonitor.snapshot()` SHALL remain the canonical source for `odcli ps`, the Python SDK, FastAPI, and the dashboard. A separate monitor or collector SHALL NOT be added.

#### Scenario: Main checkout is the first row

- **WHEN** `odcli env list` runs inside a project with one environment
- **THEN** the first row of that project's group is the main checkout with `kind=main` and no synthetic environment is created

#### Scenario: Rich drops process columns

- **WHEN** `odcli env list` renders a Rich table
- **THEN** the columns `OBSERVED`, `ODOO_PID`, `CPU`, `RAM`, and `SIZE` are absent

#### Scenario: One frozen model across formats

- **WHEN** `odcli env list --format json` and `odcli env list --format toon` run
- **THEN** both wrap the same `CheckoutInventory` model, not three different field sets

#### Scenario: --all human includes removed, JSON does not

- **WHEN** `odcli env list --all` prints human table and `odcli env list --format json --all` emits JSON
- **THEN** human table includes `STATE=removed` rows; JSON `CheckoutInventory` rows contain only non-removed checkouts

#### Scenario: Stopped checkout stays visible

- **WHEN** `odcli env list` runs and the main checkout's Odoo is stopped
- **THEN** the main checkout row remains visible with `running | stopped | unavailable` status and no PID

#### Scenario: Watch uses one snapshot per sample

- **WHEN** `odcli env list --watch` refreshes
- **THEN** it calls `EnvironmentMonitor.snapshot()` once and builds `CheckoutInventory` from that single sample without a second collector

#### Scenario: Grouped by project with cluster header

- **WHEN** `env list` runs with two projects
- **THEN** output has two `Project <name>` headers each followed by a `PostgreSQL ...` cluster summary line, then that project's checkout rows

#### Scenario: JSON parity with monitor snapshot

- **WHEN** `odcli env list --format json --all-projects` runs
- **THEN** `result`/`data` payload is the frozen `CheckoutInventory` built from the same `EnvironmentMonitor.snapshot()` and `GET /api/v1/snapshot` remains the raw snapshot for `odcli ps`

#### Scenario: Grouped Rich table uses one result

- **WHEN** Rich `env list` runs with two projects
- **THEN** output has two project sections and all displayed fields originate from one `CheckoutInventory` built from one `EnvironmentMonitor.snapshot()` result

#### Scenario: JSON and TOON parity with monitor snapshot

- **WHEN** `odcli env list --format json --all-projects` and `--format toon --all-projects` render the same sample
- **THEN** decoded `result`/`data` equal the JSON-safe `CheckoutInventory` object with main checkout and environment rows, cluster summaries, and Git facts

#### Scenario: --all compatibility

- **WHEN** `odcli env list --all` renders Rich and `odcli env list --all --format json` or `--format toon` renders a machine document
- **THEN** Rich includes `lifecycle_state="removed"` rows while both machine documents contain only non-removed `CheckoutInventory` rows

#### Scenario: CLI does not recollect inventory

- **WHEN** the `env list` command and renderers are exercised with a supplied typed snapshot
- **THEN** no CLI code opens the catalog, lists backups/environments, calls Git or Docker, probes a port, or performs filesystem reconciliation

### Requirement: `odcli postgres status`

```bash
odcli postgres status [--json]
```

`status` MUST быть read-only (не меняет cluster state). `status` MUST NOT вызывать Docker в external mode (только TCP probe).

Human и `--json` output дополнительно возвращают read-only cluster container fields (parity с monitor cluster snapshot): container ID/name/image, Docker-reported init PID + PID scope, CPU/memory/volume metrics, `sampled_at`, `unavailability_reason`.

`postgres status` MUST call both `cluster.status()` and `cluster.resource_snapshot()`, then emit a `ClusterSnapshot`-shaped object. External → `unavailability_reason="external_not_owned"`. Stopped/missing/docker-unavailable — diagnostic exit 0.

#### Scenario: Status JSON envelope with container fields

- **WHEN** `odcli postgres status --json` runs on a healthy compose cluster
- **THEN** JSON envelope v1 `result` contains `state`, `mode`, `owned`, `endpoint`, `container`, `metrics`, `sampled_at`

#### Scenario: Status external does not invoke Docker

- **WHEN** `odcli postgres status` on external mode
- **THEN** only TCP probe is performed, container/resource fields `null` with `unavailability_reason="external_not_owned"`

#### Scenario: Parity with monitor cluster snapshot

- **WHEN** `odcli postgres status --json` and `odcli monitor --headless` `GET /api/v1/snapshot` run in the same instant for the same project
- **THEN** container PID/resource values match between the two outputs

### Requirement: `odcli postgres` command group

`odcli` MUST предоставлять command group `postgres` с подкомандами:

```text
odcli postgres status [--json]
odcli postgres up [--wait-timeout SECONDS]
odcli postgres stop [--timeout SECONDS]
odcli postgres approve-image --image-digest REPOSITORY@sha256:DIGEST [--timeout SECONDS] [--json]
```

Все три MUST использовать existing project resolution rules (`resolve_project_path`) — без project argument внутри initialized project или registered worktree.

`status` MUST быть read-only (не меняет cluster state). `status` MUST NOT вызывать Docker в external mode (только TCP probe). Human и `--json` output дополнительно возвращают read-only cluster container fields (parity с monitor cluster snapshot): container ID/name/image, Docker-reported init PID + PID scope, CPU/memory/volume metrics, `sampled_at`, `unavailability_reason`.

`postgres status` MUST call both `cluster.status()` and `cluster.resource_snapshot()`, then emit a `ClusterSnapshot`-shaped object. External mode — container/resource fields `null` with `unavailability_reason="external_not_owned"`. Stopped/missing/docker-unavailable — diagnostic exit 0.

`up` MUST быть idempotent. Для managed (compose) cluster — вызывает `PostgresCluster.ensure_running(timeout)` (Compose `up --detach --wait`). Для external cluster — только reachability check (вызывает `status()`), не вызывает Docker. `--wait-timeout SECONDS` переходит в `ensure_running(timeout=...)`.

`stop` MUST быть allowed только для SDK-owned (compose) cluster. Для external — typed error, exit 1. `--timeout SECONDS` переходит в `stop(timeout=...)`. `stop` MUST preserves container data/volume (никогда `down -v`).

JSON envelope v1 MUST остаться (`emit_json_envelope`/`fail`). Entry point `odoo_instance_sdk.cli:cli` MUST сохраниться.

`postgres` group MUST NOT дублировать preflight, который уже делает `OdooInstance` перед spawn Odoo. Команды `run`/`shell`/`eval`/`exec`/`module`/`translations` не вызывают `postgres up` явно — preflight в `OdooInstance` обрабатывает readiness.

`approve-image` MUST resolve the manifest reference through Docker within its bounded `--timeout`, require `--image-digest` to exactly equal the OCI RepoDigest, and persist the approval outside the repository. Human and JSON responses MUST show the exact reference and digest. `up` and Odoo preflight MUST fail closed until approval exists and MUST re-resolve the image at every start.

#### Scenario: Status inside initialized project

- **WHEN** `odcli postgres status` runs inside a project with `[postgres] mode="compose"`
- **THEN** output reports `state`, `mode`, `owned`, `endpoint`, container ID/name/image/PID+scope, CPU, memory, optional volume without starting/stopping cluster

#### Scenario: Status JSON envelope with container fields

- **WHEN** `odcli postgres status --json` runs on a healthy compose cluster
- **THEN** JSON envelope v1 `result` contains `state`, `mode`, `owned`, `endpoint`, `container`, `metrics`, `sampled_at`

#### Scenario: Status external does not invoke Docker

- **WHEN** `odcli postgres status` on external mode
- **THEN** only TCP probe is performed, container/resource fields `null` with `unavailability_reason="external_not_owned"`, no `docker compose`/`docker inspect` invocation

#### Scenario: Status stopped compose

- **WHEN** `odcli postgres status` on a stopped compose cluster
- **THEN** `state=stopped`, container/resource fields `null`, `unavailability_reason="stopped"`, exit 0

#### Scenario: Docker unavailable is diagnostic not error

- **WHEN** `odcli postgres status` on compose mode and `docker` not in PATH
- **THEN** `unavailability_reason="docker_unavailable"`, exit 0 (not 1)

#### Scenario: Parity with monitor cluster snapshot

- **WHEN** `odcli postgres status --json` and `odcli monitor --headless` `GET /api/v1/snapshot` run in the same instant for the same project
- **THEN** container PID/resource values match between the two outputs

#### Scenario: Up compose starts cluster

- **WHEN** `odcli postgres up --wait-timeout 60` on compose mode with `STOPPED` cluster
- **THEN** runs `docker compose up --detach --wait`, polls until healthy, exits 0

#### Scenario: Up external checks reachability only

- **WHEN** `odcli postgres up` on external mode with reachable endpoint
- **THEN** no Docker invocation, exits 0

#### Scenario: Up external unreachable fails

- **WHEN** `odcli postgres up` on external mode with unreachable endpoint
- **THEN** exits 1 with typed `PostgresClusterUnreachableError` message

#### Scenario: Stop compose preserves volume

- **WHEN** `odcli postgres stop --timeout 30` on a running compose cluster
- **THEN** runs `docker compose stop`, named volume persists, exits 0

#### Scenario: Stop external fails

- **WHEN** `odcli postgres stop` on external mode
- **THEN** exits 1 with `PostgresClusterNotOwnedError` message

#### Scenario: Commands resolve project without --project

- **WHEN** `odcli postgres status` runs inside an initialized project
- **THEN** project is resolved via existing two-rule context, no `--project` required

### Requirement: `odcli monitor` command

```bash
odcli monitor [--headless] [--host HOST] [--port PORT] [--no-open]
```

`odcli monitor` MUST запускать FastAPI server с `GET /api/v1/snapshot` (typed `Snapshot` JSON, optional `?project_id=`) и `GET /healthz` (`{"status":"ok"}`).

Default UI mode: serves API + React SPA, bind `127.0.0.1`, auto port `8069` then `8100`–`8120` (never `8070`–`8099`), opens browser unless `--no-open`. `--headless`: API only, no static mount, no browser. Built-in server accepts only loopback bind addresses (`127.0.0.1`, `localhost`, `::1`) and loopback HTTP Host headers because it has no authentication. Requires `dashboard` extra (`pip install odoo-instance-sdk[dashboard]`); missing extra → exit 1 with actionable hint.

#### Scenario: Default UI mode serves SPA and API

- **WHEN** `odcli monitor` runs without `--headless`
- **THEN** FastAPI serves `/api/v1/snapshot`, `/healthz` and the React SPA; browser opens on `http://127.0.0.1:<port>/`

#### Scenario: Headless serves API only

- **WHEN** `odcli monitor --headless --no-open` runs
- **THEN** `/api/v1/snapshot` and `/healthz` respond; static assets not mounted; browser not opened

#### Scenario: Missing dashboard extra actionable hint

- **WHEN** `odcli monitor` runs and `fastapi`/`uvicorn` not installed
- **THEN** exits 1 with message containing `pip install odoo-instance-sdk[dashboard]`

### Requirement: `init` wires `--postgres*` options

`odcli init` SHALL accept `--from-vscode`, `--launch-name`, `--postgres`, `--postgres-image`, `--no-input`, `--yes`, `--dry-run`, and the existing options. It SHALL additionally accept `--test-url URL`, `--test-database NAME`, `--test-branch BRANCH`, `--local-config`, and `--allow-partial`. `--yes` SHALL also confirm the selected Compose image after OCI digest resolution. Interactive Rich init without `--yes` SHALL request image consent when the resolved digest is not already approved. Resolution and approval SHALL precede project/venv writes in the same init plan; dry-run SHALL neither resolve nor approve. Noninteractive init without `--yes` SHALL NOT implicitly approve an image. `--test-url`, `--test-database`, and `--test-branch` SHALL fill the existing `[test_instance]` without a new config format. `--local-config` SHALL select self-contained project config: generated `.odcli/odoo.conf` becomes the effective local `source_config`, with existing protections for untracked regular file and `0600` mode, and SHALL NOT create source/target aliases outside the selected mode. For a remote origin, the command SHALL create or update `.odcli/.env` with `ODCLI_TEST_INSTANCE_ORIGIN_PINS` under `0600` and Git-ignored. The master password SHALL NOT be accepted as a CLI argument and SHALL NOT be stored in manifest/history; interactive RICH mode MAY prompt it hidden with `getpass`; in `--no-input` an empty `ODCLI_TEST_MASTER_PASSWORD=` SHALL be left with a clear next command, or an already-set value SHALL be used. Secrets SHALL NOT appear in argv, manifest, Rich/JSON/TOON, plan, or process-environment diagnostics.

For a self-contained Compose setup, `init` SHALL create bootstrap database `tmp` with `base` installed as specified in the `project-init` `tmp` requirement (design D5a).

Before any file write, the command SHALL compute missing groups `test_url`, `test_branch`, `local_config`, `dotenv_origin`, and `postgres_mode_image` as defined in design D5. `--dry-run` completeness SHALL NOT call `DatabaseResource.names()` (no HTTP); on `--dry-run`, `test_database` is missing when it is absent from CLI flags and the manifest. Execute MAY call `names()` as an HTTP ActionStep and drop `test_database` from the missing set when the list has exactly one name. If the set is incomplete, interactive `init` (`no_input` false and RICH) SHALL stop before any writes and ask Click confirm with default cancel (cancel vs continue partially). In `--no-input`, incomplete setup SHALL fail with `init_incomplete` before writes unless `--allow-partial` is explicit; `--yes` SHALL NOT bypass the check; `--dry-run` SHALL NOT prompt. Non-RICH output (`json`/`toon`) SHALL use the `--no-input` completeness path. A fully-specified setup SHALL NOT ask the question. Re-running `init` without test-instance options SHALL preserve an existing valid `[test_instance]`; explicit new options SHALL replace it atomically after validation. External PostgreSQL/source-config remains a supported full profile when chosen explicitly; missing remote test instance SHALL still require cancel-vs-partial or `--allow-partial`.

#### Scenario: Init with postgres and vscode import

- **WHEN** `odcli init --from-vscode launch.json --postgres compose --postgres-image ...` runs
- **THEN** both VS Code import and postgres section are persisted; provenance records both sources

#### Scenario: Init provenance records postgres option

- **WHEN** `odcli init --postgres compose --postgres-image ... --dry-run --json` runs
- **THEN** provenance includes `option` entry for `postgres`

#### Scenario: init full self-contained setup

- **WHEN** `odcli init --from-vscode .vscode/launch.json --launch-name "Odoo bunasta_ce" --postgres compose --postgres-image postgres:12 --test-url http://example --test-database db --test-branch main --local-config --yes` runs
- **THEN** the project gets an owned Compose cluster, generated local config, a valid `[test_instance]`, a `.odcli/.env` under `0600`, `data_dir` `{project_root}/.odcli/filestore`, and bootstrap database `tmp`

#### Scenario: init interactive incomplete asks cancel-vs-partial

- **WHEN** interactive `init` runs with an incomplete setup
- **THEN** before any write it shows the missing groups and asks one blocking question with cancel (recommended) and continue-partial choices

#### Scenario: init no-input incomplete fails

- **WHEN** `odcli init --no-input --yes` runs with an incomplete setup and without `--allow-partial`
- **THEN** it fails before writes and changes no manifest, config, dotenv, catalog, or cluster resources

#### Scenario: init allow-partial is the only non-interactive opt-out

- **WHEN** `odcli init --no-input --allow-partial` runs with an incomplete setup
- **THEN** partial initialization proceeds and the result contains a `partial initialization` warning with the missing capabilities

#### Scenario: init re-run preserves test_instance

- **WHEN** `odcli init` runs again without test-instance options and an existing valid `[test_instance]` is present
- **THEN** the existing `[test_instance]` is preserved

#### Scenario: init dry-run shows actions without writes

- **WHEN** `odcli init --dry-run` runs
- **THEN** completeness follows design D5 (no `names()` HTTP), manifest/config/dotenv/`tmp` steps are shown, and no file, secret, cluster, or HTTP mutation occurs

### Requirement: Lightweight CLI transport boundary

The CLI SHALL remain a Click inbound adapter with `odoo_instance_sdk.cli:cli` as the stable import and entry point. `cli.py` SHALL own registration and composition, while `commands/context.py`, `commands/output.py`, and `commands/env.py` SHALL own only the affected CLI context, output policy, and environment command adapter responsibilities.

On the affected canonical environment inventory path, `EnvironmentMonitor` and its reusable private collectors SHALL return typed operation results and SHALL NOT import Click or FastAPI, print output, inspect transport flags, or return CLI-envelope or React-shaped dictionaries. Existing result-building inside unrelated legacy `--json` callbacks MAY remain while those callbacks adopt the shared CLI envelope/emitter. CLI callbacks MAY parse syntax, resolve CLI context, select output mode, invoke public resources, render the result, and map SDK exceptions to exit codes. The change SHALL NOT add a DI container, command bus, handler registry, renderer interface/registry/DSL, generic application/service/provider layer, or a second implementation interface.

Unrelated command groups SHALL remain in their current modules unless the output helper must be reused; empty or symmetry-only modules SHALL NOT be created.

#### Scenario: Resource operation is transport independent

- **WHEN** `EnvironmentMonitor.snapshot()` is invoked from Python without the CLI
- **THEN** it returns the same typed inventory consumed by `env list` and imports neither Click nor FastAPI

#### Scenario: Stable Click entry point

- **WHEN** callers import `cli` from `odoo_instance_sdk.cli` or execute the installed `odcli` script
- **THEN** the same Click command tree is available through `odoo_instance_sdk.cli:cli`

#### Scenario: No speculative framework

- **WHEN** the CLI boundary implementation is inspected
- **THEN** it contains direct Click-to-resource composition and no generic registry, command bus, DI container, or single-implementation provider hierarchy

### Requirement: Typed CLI context on affected paths

The root Click callback SHALL create one small typed CLI context carrying the explicit project selector, explicit environment selector, resolved project/environment values when available, and their provenance. A native Click typed passing mechanism such as `make_pass_decorator` SHALL replace direct untyped `ctx.obj` dictionary access on every path touched by this change.

Reusable resolvers and workflows SHALL accept Python values and SHALL NOT accept `click.Context` or read transport flags. Existing project and environment resolution order and provenance values SHALL remain unchanged. Migrating an unrelated callback from `ctx.obj` is out of scope unless required to keep a shared resolver correct.

#### Scenario: Explicit project provenance survives typed context

- **WHEN** `odcli --project /path/to/repo env list --format json` resolves the project
- **THEN** the envelope reports `project_source="explicit"` without a callback reading a dictionary key from `ctx.obj`

#### Scenario: Resolver is Click-free

- **WHEN** a project or environment resolver is imported and called in a Python test
- **THEN** its signature contains no `click.Context` and it resolves from typed Python inputs

### Requirement: Live Rich environment inventory

`odcli env list` SHALL accept `--watch` and `--interval SECONDS`. `--watch` SHALL be valid only for `rich` mode when stdout is an interactive TTY. `--interval` SHALL default to `2.0` and SHALL reject values below `0.1` as a Click usage error with exit code `2`.

The live loop SHALL use `rich.live.Live` and repeatedly invoke the same `EnvironmentMonitor.snapshot(project_id=..., include_removed=...)` query used by the one-shot command, then project that snapshot plus Git facts into `CheckoutInventory`. Every refresh SHALL retain the original project selection, `--all`, `--all-projects`, and deterministic project/checkout ordering; this change SHALL NOT add a separate live query or a new sort option. The live table SHALL use the same checkout-inventory columns as one-shot Rich `env list`.

After at least one successful sample, a collection failure SHALL keep the last successful table visible, display a sanitized diagnostic in the live region or stderr, and retry at the selected interval. Failure of the initial sample SHALL exit `1`. The loop SHALL use `Live(..., transient=True)` or explicit equivalent cleanup. `Ctrl-C` SHALL stop polling, close the Live context, restore the terminal, remove the live region and last table, leave no task/thread/process behind, and exit `130`.

The live renderer SHALL use `Table` and `Live`; it SHALL use `Status` or `Progress` only for an operation with real measurable progress and SHALL NOT show a fabricated progress bar during snapshot polling.

#### Scenario: Watch refreshes the canonical query

- **WHEN** `odcli env list --watch --interval 2` runs in an interactive terminal
- **THEN** one Rich live checkout-inventory table is refreshed from successive canonical snapshots with the original filters and deterministic ordering

#### Scenario: Watch rejects machine output

- **WHEN** `odcli env list --watch --format json` or `--format toon` is invoked
- **THEN** Click exits `2` without starting a live loop or emitting a partial machine document

#### Scenario: Watch rejects non-interactive output

- **WHEN** `odcli env list --watch` is invoked with stdout redirected or captured
- **THEN** the command exits `1` with a sanitized diagnostic and leaves stdout free of a partial live display

#### Scenario: Later sample failure retains data

- **WHEN** a successful live sample is followed by a monitor failure
- **THEN** the last successful inventory remains displayed and the loop retries without replacing it with an empty graph

#### Scenario: Watch interrupt cleans up

- **WHEN** the user presses Ctrl-C during live refresh or interval waiting
- **THEN** Rich restores the terminal, removes the live region so the last table is not left in scrollback, the polling loop exits, no background work remains, and the command exits `130`

### Requirement: CLI compatibility characterization

Before move-only changes, automated characterization tests SHALL pin the root/subcommand help and command tree, exit codes `0`, `1`, `2`, and `130`, stdout/stderr routing, JSON success/error envelope v1, `--json` behavior, cwd/project/environment resolution, `env list --all`/`--all-projects`, redaction, public imports, and native streams for `run`, `shell`, and `logs --follow`.

Move-only and semantic output/watch changes SHALL be kept in separate commits on `feat/MYL-55-cli-output-boundary` so regressions can be attributed independently.

#### Scenario: Passthrough streams remain native

- **WHEN** characterization tests execute `run`, interactive `shell`, or `logs --follow`
- **THEN** their stdin/stdout/stderr and exit/interrupt behavior match the pre-change contract and no envelope or Rich live wrapper is introduced

#### Scenario: Help tree remains stable

- **WHEN** characterization tests compare root and subcommand help after the refactor
- **THEN** all existing command names and required options remain present, with only the specified additive format/watch options

### Requirement: Mail test commands delegate to the SDK

The Click group `odcli mail` MUST register `up`, `status`, `down`, and `configure`. `configure` MUST accept `--undo` and `--dry-run`. Every leaf MUST call the matching public SDK command (`mail_up_command`, `mail_status_command`, `mail_down_command`, or `mail_configure_command`) and MUST emit that command through the shared output pipeline. The callbacks MUST NOT construct Docker arguments, Odoo shell source, or mailbox secrets themselves. Machine-readable output MUST be `--format json`.

#### Scenario: Configure selects the current OdCLI context

- **WHEN** `odcli mail configure` runs without `--project` or `--env` from a project checkout
- **THEN** the callback passes the instance resolved by the normal OdCLI context rules to `mail_configure_command`

### Requirement: Top-level Odoo test command and shared adapter

The Click command tree SHALL add this bounded structured command:

```text
odcli test [TARGET] [--tags TAGS] [--reload-tests] [--allow-empty]
           [--changed [--base REF] [--dry-run]] [--format rich|json|toon]
```

`odcli test` SHALL resolve the typed MYL-55 CLI project/environment context, delegate selection and execution to the `local-odoo-testing` capability, and render through the shared MYL-55 output adapter. `TARGET` SHALL be optional and singular. `--changed` with `TARGET`, `--base` without `--changed`, `--dry-run` without `--changed`, and a test-file target with `--tags` SHALL be Click usage errors with exit code `2` before selection or execution.

The command SHALL be added beside the existing command groups through the stable `odoo_instance_sdk.cli:cli` registration/composition entry point. The test adapter SHALL live in focused `commands/test.py`; reusable selection/preflight/execution helpers SHALL not import Click, Rich, or the CLI envelope.

#### Scenario: Root help exposes test command

- **WHEN** `odcli --help` and `odcli test --help` run
- **THEN** the root lists `test` and its help exposes target, native tags, changed/base/dry-run, reload, empty-result, and shared format options

#### Scenario: Invalid changed combination is a usage error

- **WHEN** `odcli test sale --changed` is invoked
- **THEN** Click exits `2` before environment selection, Git collection, preflight, or Odoo execution

### Requirement: Test output uses the shared CLI contract

Both `odcli test` and `odcli module test` SHALL be bounded structured leaves under the MYL-55 `OutputMode` and CLI envelope v1 contract. They SHALL accept command-local `--format rich|json|toon`, reject removed `--json` as an ordinary Click usage error, reject conflicting format flags through the shared option resolver, and use the shared sanitized error/exit mapping. The command name in new-path envelopes SHALL be `test`; the compatibility path SHALL retain `module.test` while `result` and execution semantics remain equal for equivalent inputs.

Every success machine result SHALL contain `owner_kind: "environment" | "project"`, canonical `project_id`, nullable `environment_id` and `environment_name`, `worktree_root`, `database`, `http_url`, `command_prefix: list[str]`, selector kind/value and provenance, modules, and exit code. For an environment owner both environment fields SHALL identify the resolved environment; for a project owner both SHALL be null. All common worktree/runtime fields SHALL describe the same resolved owner and SHALL NOT fabricate an environment. An executed result SHALL additionally contain effective native test tags, `reload_tests`, `allow_empty`, counts, and failure/zero-tests flags from `OdooTestResult`. A successful `--changed --dry-run` result SHALL instead contain `dry_run=true` plus complete base/Git provenance and SHALL omit `test_tags`, `reload_tests`, `allow_empty`, counts, and failure/zero-tests flags. A successful changed selection with no addons SHALL contain `reason="no_addon_changes"`, complete base/Git provenance, empty modules, and `exit_code=0`, and SHALL omit those same execution-only fields; if it is also a dry-run it MAY additionally contain `dry_run=true`. Neither non-executed state SHALL construct or imply an `OdooTestResult`, fabricate zero counts/false flags, or emit execution progress. JSON and strict-decoded TOON SHALL be semantically equal in all three states. Raw sanitized Odoo diagnostics SHALL be written only to stderr; machine stdout SHALL contain exactly one document without ANSI, prompts, progress, or embedded raw logs.

Rich output SHALL show the same owner identity, project, nullable environment identity, common worktree/runtime context, selection/modules, and exit status. It SHALL show final counts only for executed results; `--changed --dry-run` and `no_addon_changes` MAY use a Rich table but SHALL not display fabricated counts or execution progress.

#### Scenario: JSON and TOON test parity

- **WHEN** equivalent frozen test results are emitted with `--format json` and `--format toon`
- **THEN** decoded envelope-v1 values are equal, stdout contains one document, diagnostics are only on stderr, and both commands return the typed result's exit code

#### Scenario: Changed no-op is a successful document

- **WHEN** `odcli test --changed --format json` finds only docs/non-addon paths
- **THEN** stdout contains one success envelope with `reason="no_addon_changes"`, selected modules is empty, and no Odoo diagnostics/process are produced

#### Scenario: Dry-run machine shape has no execution fields

- **WHEN** `odcli test --changed --dry-run --format json` safely selects one or more addons
- **THEN** stdout contains selection/base provenance, modules, `dry_run=true`, and `exit_code=0`, omits tags/options/counts/failure/zero flags, and produces no execution progress or Odoo diagnostics

#### Scenario: Environment and project owner shapes are explicit

- **WHEN** equivalent executed tests resolve once to an environment and once to its initialized project
- **THEN** every format reports `owner_kind`, the same canonical project/common runtime fields, non-null environment identity only for the environment owner, and null environment identity only for the project owner

#### Scenario: Owner fields have parity in non-executed states

- **WHEN** changed selection returns a no-addon no-op or dry-run for either owner kind
- **THEN** JSON, strict-decoded TOON, and Rich expose the same owner/common context while execution-only fields and progress remain absent

### Requirement: `module test` is a compatibility alias

`odcli module test MODULE...` SHALL remain available with its existing plural positional module form and existing `--test-tags`, `--reload-tests`, `--allow-empty`, and MYL-55 `--format` options. It SHALL validate each module through the same eligible-addon boundary, build the same `OdooTestSpec`, use the same installed-state preflight and single runner, and return the same `OdooTestResult` as `odcli test MODULE --tags ...` for an equivalent one-module request.

The alias SHALL continue to require at least one module and `--test-tags`. It SHALL not accept cwd/file inference, `--changed`, `--base`, or `--dry-run`, and SHALL not retain a second `run_module_tests` behavior branch after migration.

#### Scenario: Legacy command delegates to the same path

- **WHEN** `odcli module test sale --test-tags /sale --reload-tests` and `odcli test sale --tags /sale --reload-tests` run against the same frozen environment/runner
- **THEN** they perform the same selection validation, preflight, and one runner call and produce equivalent typed results and exit codes

#### Scenario: Legacy plural modules remain supported

- **WHEN** `odcli module test sale stock --test-tags standard` is invoked
- **THEN** both exact eligible addons are sorted/deduplicated into one `OdooTestSpec` and one runner call

### Requirement: `odcli db` command group

The Click adapter SHALL add:

```text
odcli db refresh [--restore] [--reset-admin-password] [--source-branch BRANCH]
odcli db reset-admin-password
odcli db drop DATABASE [--force-default] [--force-connections] [--yes] [--dry-run]
```

`commands/db.py` SHALL parse options, resolve project/environment context, call existing public resources for refresh/password reset, call the CLI-private cluster-bound PostgreSQL operation for guarded drop, render typed results, and map typed exceptions. The guarded drop path SHALL NOT call, replace, or change the public Odoo HTTP `DatabaseResource.drop/drop_command` methods. It SHALL not download, restore, acquire locks, run ORM scripts, edit manifests, or construct alternate result dictionaries itself. The group SHALL be registered through the stable `odoo_instance_sdk.cli:cli` entry point after rebasing the MYL-55 CLI foundation.

#### Scenario: Help exposes database commands

- **WHEN** `odcli db --help` runs
- **THEN** it lists `refresh`, `reset-admin-password`, and `drop` with the documented options

### Requirement: `odcli db refresh` option and context rules

`db refresh` SHALL require project context through explicit `--project`, nearest manifest, or exact registered worktree. It SHALL source the remote instance only from project `[test_instance]`. `--source-branch` SHALL override its configured branch. `--reset-admin-password` without `--restore` SHALL be a Click usage error with exit code 2 before SDK/network/catalog mutation.

Without `--restore`, the command SHALL download only. With `--restore`, it SHALL request the complete preparation flow. It SHALL not prompt for the Odoo master password and SHALL never accept a master password option. When `--reset-admin-password` is combined with `--restore`, the admin reset SHALL use the explicit-secret mechanism from the `Context-aware odcli db reset-admin-password` requirement: interactive mode SHALL prompt hidden for the new admin password with confirmation; non-interactive mode SHALL read `ODCLI_ADMIN_PASSWORD` through the existing project dotenv/redaction boundary. The master-password prompt prohibition applies to the Odoo master password only; the admin-reset secret is a separate, explicit assignment and SHALL NOT fall back to `admin` or any other common value.

`db refresh` SHALL accept an optional `test_instance.database`. If it is explicitly set in `.odcli/project.toml`, it SHALL be used without requiring database list availability. If it is absent, remote-refresh preflight SHALL obtain names through the existing `DatabaseResource.names()`; exactly one database SHALL be selected for the current operation; zero databases SHALL fail with `remote_database_none`; multiple databases SHALL fail with `remote_database_ambiguous` listing available names; an unavailable list SHALL fail with `remote_database_list_unavailable`. All three fail before download. The auto-detected name SHALL be reflected in plan/result and backup provenance but SHALL NOT be written back to `project.toml`. Manifest round-trip SHALL NOT add `database` when it was not set.

#### Scenario: Download-only refresh

- **WHEN** `odcli db refresh` runs in a configured project
- **THEN** it downloads/catalogs a backup and does not touch local databases or the project default

#### Scenario: Reset flag requires restore

- **WHEN** `odcli db refresh --reset-admin-password` runs without `--restore`
- **THEN** Click exits 2 with a usage error before any operation begins

#### Scenario: explicit database has priority

- **WHEN** `odcli db refresh` runs with an explicit `test_instance.database`
- **THEN** that name is used and database list availability is not required

#### Scenario: single database auto-selected

- **WHEN** `odcli db refresh` runs without `test_instance.database` and the instance exposes exactly one database
- **THEN** that database is selected for the current operation and the name appears in plan/result and backup provenance

#### Scenario: zero databases actionable error

- **WHEN** `odcli db refresh` runs without `test_instance.database` and the instance exposes zero databases
- **THEN** the command fails before download with `remote_database_none`

#### Scenario: many databases list names

- **WHEN** `odcli db refresh` runs without `test_instance.database` and the instance exposes multiple databases
- **THEN** the command fails before download with `remote_database_ambiguous`, lists the available names, and asks to set `test_instance.database` explicitly

#### Scenario: unavailable database list is a distinct error

- **WHEN** `odcli db refresh` runs without `test_instance.database` and the database list is unavailable
- **THEN** the command fails before download with `remote_database_list_unavailable`, and does not guess a name

#### Scenario: auto-detected name is not written back

- **WHEN** a name is auto-detected and the operation completes
- **THEN** `project.toml` is unchanged and manifest round-trip does not add `database`

### Requirement: Context-aware `odcli db reset-admin-password`

`odcli db reset-admin-password` SHALL require an explicit secret. Prompt with `getpass` twice only when output mode is RICH and `--no-input` is false. `--format json|toon`, `--no-input`, and `--dry-run` SHALL NOT prompt. `--yes` SHALL NOT skip the prompt. Non-prompt paths SHALL read process `ODCLI_ADMIN_PASSWORD` then project `.odcli/.env`. If the secret is absent, the command SHALL fail with `admin_password_required` before any mutation. The secret SHALL NOT appear in argv, shell history, manifest, catalog, plan, Rich/JSON/TOON output, logs, or exception text. The result SHALL report only the fact of success and a safe provenance (`prompt` or `environment`). No implicit fallback to `admin` or any other common value SHALL remain. The same mechanism SHALL serve restore and COPY replacement. After a successful reset, a user SHALL be able to log in as `base.user_admin` with that secret (Odoo 13 and 19 regression via the real-Odoo XML-RPC test-support probe).

#### Scenario: Reset from registered worktree

- **WHEN** the command runs inside one ready registered worktree
- **THEN** it resets that environment's single bound database through the resource and ORM

#### Scenario: Project root is not enough

- **WHEN** the command runs outside a registered worktree without `--env`
- **THEN** it fails with candidate guidance and modifies no database

#### Scenario: interactive prompt hidden with confirmation

- **WHEN** `odcli db reset-admin-password` runs interactively
- **THEN** the password is prompted hidden with confirmation and is not echoed

#### Scenario: non-interactive without secret fails before mutation

- **WHEN** `odcli db reset-admin-password --yes` runs without `ODCLI_ADMIN_PASSWORD`
- **THEN** it fails before any mutation with an actionable error

#### Scenario: secret provenance is reported, not the secret

- **WHEN** a reset succeeds
- **THEN** the result reports the fact and provenance (`prompt` or `environment`) and the secret is absent from all outputs

### Requirement: Database command output and redaction

Database commands SHALL use the accepted MYL-55 output contract: Rich for human structured output and the same CLI envelope for JSON/TOON. Successful refresh output SHALL contain backup ID/path/size/checksum/downloaded timestamp, nullable source branch and branch origin, plus optional restored database, reset/default-switch state, provenance status, warnings, and retained-artifact state. Machine formats SHALL be semantically equal and contain no ANSI or prompt.

Passwords, secret environment values, multipart bodies, complete Odoo config content, and ORM script source SHALL never appear in output, errors, traceback summaries, or Rich renderables. Exit status SHALL follow the foundation's renderer-independent policy.

#### Scenario: Machine refresh output is complete and secret-free

- **WHEN** download-only refresh succeeds in JSON and TOON modes
- **THEN** decoded envelopes contain equal backup/provenance data and neither contains the remote password

#### Scenario: Retained artifact failure output

- **WHEN** reset fails after restore
- **THEN** the failure identifies retained backup/database and unchanged default without including `admin` as a password field/value

### Requirement: Shared confirmation ordering

For commands requiring confirmation, plan construction SHALL occur before confirmation. Machine modes and dry-run SHALL never prompt; dry-run SHALL stop after valid plan emission, while normal machine mode SHALL retain each command's existing explicit-confirmation requirement.

#### Scenario: Dry-run of destructive command

- **WHEN** a destructive command is invoked with `--dry-run` and without its apply/yes flag
- **THEN** the valid plan is emitted without prompting or mutating

#### Scenario: Normal machine removal lacks confirmation

- **WHEN** `env remove` runs in JSON or TOON mode without `--yes` and without `--dry-run`
- **THEN** it retains the existing `confirmation_required` failure and performs no removal

### Requirement: PostgreSQL CLI leaves use current project and database context

The CLI SHALL expose `odcli db locks [DATABASE]`, `odcli db stats [DATABASE]`, `odcli db bloat [DATABASE]`, `odcli db init-monitoring [DATABASE] --yes`, root `odcli psql [PSQL_ARGS...]`, and the enriched existing `odcli postgres status`. These leaves SHALL reuse current cwd/project/environment resolution and SHALL NOT add a PostgreSQL-specific `--env`, host, port, user, password, or database-connection selector.

In a registered worktree, omitted `DATABASE` SHALL use the generated environment database. In a project root, omission SHALL work only for an unambiguous project default. An explicit database SHALL stay within the resolved cluster. Diagnostics SHALL work while Odoo is stopped if PostgreSQL is available.

#### Scenario: Worktree omission uses generated database

- **WHEN** `odcli db locks` runs in a registered worktree whose generated config binds database `feature_42`
- **THEN** the command queries `feature_42` on that worktree's resolved project cluster

#### Scenario: No PostgreSQL environment selector

- **WHEN** help is rendered for diagnostics and `psql`
- **THEN** no new PostgreSQL-specific environment or connection-identity selector is offered

### Requirement: Native psql is a raw passthrough command

`odcli psql` SHALL accept, without a mandatory `--`, exactly the closed zero-value and one-value non-identity option set specified by `database-management`, pass those tokens with exact boundaries to `DatabaseResource.psql_command()`, inherit stdin/stdout/stderr and TTY, and return the native exit code. It is a bounded native-option passthrough: protected connection aliases, positional database/user/connection strings, unknown options, missing option values, and operands after `--` SHALL fail before spawn. It SHALL accept neither `--format` nor `--json`.

Running `odcli psql` is the explicit trust boundary for potentially mutating SQL; the CLI SHALL NOT add a per-statement confirmation, custom REPL, Rich wrapper, or machine envelope. Missing binary, unreachable cluster, missing/ambiguous database, and protected connection flags SHALL produce short sanitized actionable errors before spawn.

#### Scenario: Interactive psql inherits the terminal

- **WHEN** `odcli psql` runs with no native arguments in a valid TTY context
- **THEN** native psql owns the terminal streams, completion/history/signals work, and its exit code becomes the CLI exit code

#### Scenario: One-shot native query passes through

- **WHEN** `odcli psql -c 'SELECT current_database();'` runs
- **THEN** psql receives the exact `-c` argument plus SDK-bound connection identity and its native stdout/stderr/exit code are preserved

#### Scenario: Connection override fails before spawn

- **WHEN** `odcli psql --dbname other` or an equivalent protected option is supplied
- **THEN** Click exits with an actionable usage error and no psql process starts

#### Scenario: Positional identity fails before spawn

- **WHEN** `odcli psql other_db`, `odcli psql postgresql://other/db`, `odcli psql -- other_db`, or a second native positional username is supplied
- **THEN** Click exits with an actionable usage error and no psql process starts

#### Scenario: Declared value-taking options do not become positional identity

- **WHEN** `odcli psql -c 'SELECT 1' -f query.sql -v ON_ERROR_STOP=1 -F '|' -Pborder=2 --record-separator=:: -T class=compact` is supplied
- **THEN** token-aware validation consumes each option value at its native arity and preserves every boundary in the planned argv

#### Scenario: Unknown native option fails closed

- **WHEN** `odcli psql` receives an option not listed in the supported grammar
- **THEN** Click exits with an actionable usage error and no psql process starts

### Requirement: Monitoring initialization uses shared confirmation and dry-run

`odcli db init-monitoring [DATABASE]` SHALL be mutating and SHALL require `--yes` for execution in every noninteractive/machine context. Without `--yes`, machine modes SHALL emit one `confirmation_required` failure document without prompting or mutation; Rich interactive mode MAY use the existing confirmation behavior. `--dry-run` SHALL build and render the exact shared command plan without prompt, process spawn, or database mutation, and SHALL not require `--yes`.

Pure read-only `db locks`, `db stats`, `db bloat`, and `postgres status` SHALL NOT add a redundant `--dry-run`. `odcli psql --dry-run ...` SHALL be supported by the shared native command-plan option while normal `psql` remains raw passthrough.

#### Scenario: Machine initialization requires yes

- **WHEN** `odcli db init-monitoring --format json` is invoked without `--yes`
- **THEN** no prompt or PostgreSQL process occurs and one failure envelope reports `confirmation_required`

#### Scenario: Initialization dry-run is exact and inert

- **WHEN** `odcli db init-monitoring --dry-run` is invoked for a valid SDK-owned database
- **THEN** the exact sanitized process/action plan is rendered and no extension is created

#### Scenario: Psql dry-run preserves planned native argv

- **WHEN** `odcli psql --dry-run -c 'SELECT 1'` is invoked
- **THEN** the shared plan shows the exact sanitized native psql step that normal execution would consume and does not spawn it

### Requirement: Project restore postconditions use the database authority

When `odcli db refresh --restore` targets a project PostgreSQL cluster, existence checks before and after restore MUST query that PostgreSQL endpoint directly when a PostgreSQL probe is available. The checks MUST NOT infer absence solely from the running Odoo database-manager list because an Odoo process constrained by `--database` can omit a newly restored database. An inconclusive PostgreSQL probe MUST fail closed rather than silently converting the result into confirmed absence.

#### Scenario: Running Odoo is restricted to the previous database

- **WHEN** restore creates the target in the project PostgreSQL cluster but `/web/database/list` only returns the database selected when Odoo started
- **THEN** the post-restore check confirms the target through PostgreSQL and the refresh proceeds to its remaining steps

#### Scenario: Direct probe confirms absence

- **WHEN** the planned PostgreSQL post-restore probe completes successfully with no matching database
- **THEN** restore fails with the retained-backup and retained-database safety context

### Requirement: Rich Click help and validation errors

The root command and every nested group and command SHALL use `rich-click>=1.9,<2` for Click-generated help, usage, and validation errors. Every visible entry SHALL have a useful one-line description; existing option types, metavars, defaults, required markers, choices, ranges, command names, parsing, exit codes, completion behavior, and `--help` behavior SHALL remain intact. Help MAY use at most four stable task-oriented panels and SHALL leave small pages ungrouped. Command results, output envelopes, passthrough streams, logs, and progress SHALL continue through their existing boundaries and SHALL NOT be rendered by `rich-click`.

#### Scenario: Typed leaf help remains informative
- **WHEN** a typed nested leaf is rendered at a narrow terminal width
- **THEN** its description, required/default/type metadata, and options remain readable without changing parsing

#### Scenario: Redirected help has no ANSI
- **WHEN** help or a Click validation error is redirected or color is disabled
- **THEN** the output is readable, contains no ANSI escapes, and retains Click's exit code

### Requirement: Shared human dry-run projection

Default Rich dry-run output SHALL use one shared projection showing the command goal, resolved project/environment/database/modules, intended mutations, preconditions, warnings, and the exact sanitized `display` of every captured `ProcessStep` in plan order. It SHALL collapse implementation-only probes and omit repeated classifications, executable, cwd, timeout, environment, stdin, and fingerprint details, but semantic summaries SHALL NOT replace or hide real subprocess commands. Argument boundaries and secret redaction SHALL come from the immutable process-step projection. JSON and TOON SHALL retain the complete immutable plan and remain semantically equal.

#### Scenario: Human plan is decision-oriented and executable-aware

- **WHEN** a mutating command with process steps is invoked with `--dry-run` in default Rich mode
- **THEN** the user sees targets, mutations, preconditions, warnings, and every exact sanitized process display without the remaining low-level fields

#### Scenario: Human plan is decision-oriented

- **WHEN** a mutating command is invoked with `--dry-run` in default Rich mode
- **THEN** the user sees targets, mutations, preconditions, and warnings without low-level execution fields

#### Scenario: Confirmed dry-run command families are visible

- **WHEN** Rich dry-run is invoked for `run`, `env checkout`, `postgres up`, `postgres stop`, `module update`, or `translations export` and its immutable plan contains a process step
- **THEN** output is non-empty and contains every such process display even when a precondition fails or a command-specific summary exists

#### Scenario: Conditional process branches are visible

- **WHEN** recording or fake execution proves that `env sync`, `env remove`, `db drop`, `test`, or a project/environment run variant contains a conditional process step
- **THEN** the same Rich contract shows that process display and does not replace it with only a semantic summary

#### Scenario: Machine plan remains complete

- **WHEN** the same dry-run is emitted as JSON or TOON
- **THEN** the full immutable execution snapshot, including exact redacted process details and fingerprint, is present and both decoded documents are equal

### Requirement: Dry-run reports failed runtime preconditions

`odcli run --dry-run` SHALL finish plan construction when the effective HTTP port is occupied and represent the conflict as a failed precondition or warning without spawning Odoo or changing state. Normal `odcli run` SHALL continue to fail before spawn.

#### Scenario: Occupied port is visible in dry-run
- **WHEN** `odcli run --dry-run` resolves an occupied configured HTTP port
- **THEN** it emits a side-effect-free plan identifying the failed port precondition instead of returning before the plan

### Requirement: Restore progress and command streams

Rich `odcli db refresh --restore` SHALL show logical step progress. On an interactive TTY it SHALL use live current/completed-step rendering; on non-TTY Rich output it SHALL emit deterministic step-prefixed sanitized lines without `Live` or cursor control. An explicit `--show-command-output` SHALL stream sanitized, step-prefixed stdout/stderr only in Rich mode. Combining `--show-command-output` with `--format json` or `--format toon` SHALL be a Click usage error with exit code `2` before SDK work. JSON and TOON without the flag SHALL emit one deterministic final document without Rich rendering or raw stream injection. Existing execution exit codes, captured subprocess results, and redaction SHALL remain unchanged.

#### Scenario: Interactive restore shows plan progress
- **WHEN** restore runs in an interactive Rich terminal without the stream flag
- **THEN** current and completed logical steps are displayed without dumping subprocess output

#### Scenario: Machine restore remains bounded
- **WHEN** restore runs in JSON or TOON mode
- **THEN** stdout contains exactly one parseable document and no live progress or raw command stream

#### Scenario: Stream flag is Rich-only
- **WHEN** `--show-command-output` is combined with JSON or TOON
- **THEN** Click exits `2` before restore planning/execution and emits no partial machine document

#### Scenario: Redirected Rich output is line-oriented
- **WHEN** Rich restore output is not attached to a TTY
- **THEN** progress and enabled command streams use sanitized step-prefixed lines without `Live`, ANSI cursor control, or unassociated chunks

### Requirement: Safe database-drop command

The CLI SHALL expose `odcli db drop DATABASE [DATABASE...] [--force-default] [--force-connections] [--yes] [--dry-run]`. It SHALL require exact database names, resolve only the current project PostgreSQL cluster, reject system/template databases, display the cluster and databases before mutation, require interactive Rich confirmation by default, and require `--yes` for machine execution. Multiple names SHALL follow the multi-target deletion contract: one planning preflight, one confirmation, sequential per-database revalidation, per-target results, and a non-zero exit on partial failure. JSON and TOON document modes SHALL always be noninteractive and SHALL never call `click.confirm`. A normal machine-mode drop without `--yes` SHALL perform zero SDK/transport/catalogue work, emit exactly one sanitized CLI envelope v1 with `error.code="confirmation_required"`, and exit `1`; with `--yes` it SHALL execute through the normal renderer-independent path. Dry-run in every format SHALL require neither confirmation nor `--yes` and SHALL remain side-effect-free. Dropping the configured project default SHALL additionally require `--force-default`; terminating active sessions SHALL additionally require `--force-connections`. `--force-default` and `--force-connections` SHALL apply to the whole set but SHALL be checked per database. Rich, JSON, and TOON SHALL otherwise use the shared output and confirmation contracts.

#### Scenario: Protected default database is refused

- **WHEN** the exact target is the configured project default and `--force-default` is absent
- **THEN** the command fails before termination or drop and identifies the protection

#### Scenario: Dry-run needs no confirmation

- **WHEN** a valid drop target is invoked with `--dry-run` without force or yes flags unrelated to observed conditions
- **THEN** the command emits the resolved guarded plan without prompt, connection termination, database mutation, or catalogue write

#### Scenario: Machine drop requires explicit confirmation

- **WHEN** normal `db drop` is invoked with JSON or TOON without `--yes`
- **THEN** no prompt or SDK work occurs, stdout contains exactly one sanitized `confirmation_required` envelope, and the command exits `1`

#### Scenario: Explicit machine confirmation executes

- **WHEN** normal `db drop` is invoked in a machine format with `--yes` and all safety preconditions pass
- **THEN** the guarded operation executes once and emits exactly one success or failure envelope under the normal exit mapping

### Requirement: Dependency verification uses the selected Python correctly

`deps verify` SHALL run distribution validation through the configured `uv_executable`. For an explicit Python filesystem path it SHALL execute `uv pip check --python <path>` and SHALL NOT ask that interpreter to execute `pip` as a script. For an existing uv Python selector it SHALL use a valid selector-aware uv invocation. The command SHALL succeed only when `pip_check_ok=true` and `missing_imports` is empty, and SHALL expose concrete distribution diagnostics and missing module/import pairs without installing packages.

#### Scenario: Explicit virtual environment path

- **WHEN** project resolution selects an explicit virtual-environment Python path
- **THEN** the captured distribution step starts with the configured uv executable and contains `pip check --python <exact-path>`

#### Scenario: Distribution conflict

- **WHEN** uv pip check exits non-zero and import probes succeed
- **THEN** Rich, JSON, and TOON report failure, include sanitized distribution diagnostics, and the CLI exits 1

#### Scenario: Missing import

- **WHEN** pip check succeeds but a declared external import probe fails
- **THEN** the result identifies the module/import, the envelope has `ok=false`, and the CLI exits 1

#### Scenario: Dependency verification succeeds

- **WHEN** pip check and every import probe succeed
- **THEN** all formats report `pip_check_ok=true`, no missing imports, `ok=true`, and exit 0

### Requirement: Truthful progress for long bounded commands

Normal Rich execution SHALL use the shared observer for `env checkout`, `env sync`, `test`, `module test`, `module update`, `exec`, `eval`, `translations export`, `db refresh --restore`, `db restore`, `postgres up`, and `postgres approve-image`. It SHALL show the current logical step, completed steps, and elapsed time until termination. It SHALL use a spinner/status when duration is unknown and SHALL show percentage only from a trustworthy total. Non-TTY Rich SHALL emit sparse deterministic lines; machine modes and dry-run SHALL emit no runtime progress. Fast read-only commands SHALL remain excluded unless measured evidence classifies them as long.

#### Scenario: Controlled slow step

- **WHEN** a fake long step pauses after its started event
- **THEN** Rich output is observable before completion and later closes the step with elapsed time

#### Scenario: Logical steps are not time percentages

- **WHEN** a command completes two of five planned steps but has no reliable duration total
- **THEN** output may report step counts but does not label the command 40 percent complete

#### Scenario: Progress command fails

- **WHEN** a long bounded command raises or returns failure
- **THEN** the renderer closes, the active step is failed, and existing error/exit semantics remain authoritative

### Requirement: Concise Rich completion line

After a successful bounded command finishes in Rich mode, the CLI SHALL emit exactly one terminal completion line derived from the existing `OutputDocument`. The line SHALL include `status=success` and only applicable fields among `database`, `url`, `backup`, and `modules`; successful `exec` SHALL additionally include `transaction=rollback|commit`. It SHALL not introduce a second result model or command-specific completion formatter. JSON/TOON and native streaming commands SHALL remain unchanged.

#### Scenario: Exec commits successfully

- **WHEN** bounded `exec` succeeds with commit requested
- **THEN** its final Rich completion line contains `status=success transaction=commit` and only applicable summary fields

#### Scenario: Command has no optional summary field

- **WHEN** a bounded command succeeds without database, URL, backup, modules, or transaction data
- **THEN** its final Rich completion line is exactly the common success status without empty placeholders

#### Scenario: Machine output is unchanged

- **WHEN** the same bounded success is emitted as JSON or TOON
- **THEN** stdout remains the one existing envelope and contains no additional completion line

### Requirement: Backup lifecycle CLI

`odcli backup list [--source URL] [--database NAME] [--all] [--limit N] [--cursor CURSOR]`, `backup show <BACKUP_UUID>`, and `backup validate <BACKUP_UUID>` SHALL be read-only bounded leaves usable without running Odoo or requiring a worktree. List SHALL show full UUID, source database/base URL, catalogue time, format, recorded size, state, and actual file presence; show SHALL add sanitized path, checksum, branch, history, and restore/environment relationships. Validate SHALL distinguish an unavailable validator from an invalid archive. `backup delete` / `backup rm` SHALL accept one or more full UUIDs, reuse the existing single-target deletion command for each UUID, and follow the multi-target deletion contract for preflight, confirmation, sequential execution, partial failure, and dry-run.

#### Scenario: Default backup list

- **WHEN** `backup list` runs without `--all`
- **THEN** it deterministically returns only available catalogue records and separately reports actual file presence

#### Scenario: Backup details

- **WHEN** `backup show` receives a known UUID
- **THEN** every format represents the same record, audit history, and known relationships without starting Odoo

#### Scenario: Validator is unavailable

- **WHEN** dump validation requires `pg_restore` and it is not available
- **THEN** the command reports validation unavailable rather than labelling the archive corrupt

#### Scenario: Backup deletion preview

- **WHEN** `backup delete UUID --dry-run` executes
- **THEN** the plan identifies the exact file, recorded size, state, and relationships without prompting or mutation

#### Scenario: Backup deletion preview of several UUIDs

- **WHEN** `backup rm UUID1 UUID2 --dry-run` executes
- **THEN** one ordered aggregate plan covers both UUIDs and no file or catalogue mutation occurs

### Requirement: Database inventory and registered restore CLI

`odcli db list [--tracked]` SHALL project the read-only project-cluster inventory in all bounded formats. `odcli db restore [BACKUP_UUID] [--file PATH] [--target DATABASE] [--reset-admin-password] [--dry-run] [--yes]` SHALL require exactly one restore source: a complete retained-backup UUID or a local archive path. UUID selection SHALL invoke the existing registered-backup path; file selection SHALL invoke the same public `EnvironmentResource.refresh_database_command()` boundary with a typed local-archive source. `--replace` SHALL remain restricted to a retained backup UUID and SHALL reject `--file`. Normal Rich execution SHALL confirm unless `--yes`, machine execution SHALL require `--yes`, and dry-run SHALL not prompt. A successful restore SHALL switch the project default only after all restore postconditions and optional administrator reset succeed. The existing `db restore` row in `PUBLIC_LEAF_CASES` SHALL remain the only inventory row for this leaf.

#### Scenario: Database list is read-only

- **WHEN** `db list` encounters a PostgreSQL database absent from catalogue provenance
- **THEN** it reports unknown origin and writes no dropped audit event

#### Scenario: Tracked list

- **WHEN** `db list --tracked` runs
- **THEN** it returns only exact cluster/database identities having proven restore or lifecycle relationships

#### Scenario: Restore default target

- **WHEN** `db restore UUID --yes` omits `--target`
- **THEN** it restores to a generated collision-free name, preserves the backup and prior database, and switches default after full success

#### Scenario: File restore dry-run

- **WHEN** `db restore --file BACKUP.zip --target restored_db --dry-run` receives a valid supported Odoo ZIP
- **THEN** it emits the same bounded redacted restore-plan shape as UUID restore, performs no mutation, and does not prompt

#### Scenario: Exactly one source is required

- **WHEN** `db restore` receives both `BACKUP_UUID` and `--file`, or receives neither
- **THEN** Click exits with status 2 and a clear usage error before project, catalogue, database, filestore, or configuration mutation

#### Scenario: Replacement remains catalogue-only

- **WHEN** `db restore --file BACKUP.zip --replace` is invoked
- **THEN** Click exits with status 2 before environment resolution or mutation

#### Scenario: Restore preflight fails

- **WHEN** the selected UUID or local archive fails identity, readability, checksum, format, cluster binding, or target-name preflight
- **THEN** the command exits 1 with no database or project-config mutation

### Requirement: Resource inspection CLI

`odcli resource list` and `odcli resource doctor` SHALL be bounded read-only leaves available from initialized project context and SHALL project the `local-resource-lifecycle` results through Rich, JSON, and TOON. They SHALL never prompt, delete, repair, register, or reconcile lifecycle state.

#### Scenario: Resource list machine parity

- **WHEN** one frozen resource inventory is emitted as JSON and TOON
- **THEN** decoded envelopes are equal and distinguish logical bytes, measured bytes, completeness, ownership, active use, and reclaimability

#### Scenario: Doctor finds leftovers

- **WHEN** doctor detects missing catalogue files, owned `.part` leftovers, unknown owned-directory files, filestore uncertainty, or cleanup-failed environments
- **THEN** Rich output gives sanitized actionable findings and machine output contains the same typed findings without changing them

### Requirement: CLI init tests use an isolated catalogue

All tests that invoke `odcli init` SHALL replace the `get_catalog_path()` symbol used by the CLI and use controlled worker-local XDG/data roots and sentinel catalogue paths through one shared fixture. Parallel full-suite execution SHALL not resolve, open, read, write, or modify the production-resolved user catalogue path, and monitor tests SHALL not observe projects registered by another test worker.

#### Scenario: Parallel init suite preserves user data

- **WHEN** the full init-related suite runs in parallel under a spy that rejects access to the production-resolved catalogue path
- **THEN** every catalogue open/read/write targets a controlled worker-local sentinel path and the production path is never opened or snapshotted

#### Scenario: Worker catalogues are isolated

- **WHEN** two test workers initialize different temporary projects
- **THEN** each worker's monitor fixtures see only their own temporary catalogue records

### Requirement: Project-owned catalogue scope

Commands that list catalogue records carrying project ownership SHALL resolve the current project by default and return only records owned by that project. `backup list` and `resource list` SHALL follow the existing `env list` project-selection pattern; global output SHALL require explicit `--all-projects`. Outside any project, the command SHALL require `--all-projects` rather than silently selecting a global page. Already project-bound commands such as `db list` SHALL remain project-bound and SHALL not gain a redundant scope switch. Filters, pagination, and read-only behavior SHALL remain unchanged. Machine schemas SHALL remain unchanged except for the additive CLI `env list.worktree_path` field and the new CLI `env path` envelope defined by CLI worktree path access.

#### Scenario: Backup list defaults to current project

- **WHEN** `backup list` runs inside an initialized project without `--all-projects`
- **THEN** every returned record belongs to the resolved project and unrelated catalogue records are absent

#### Scenario: Resource list defaults to current project

- **WHEN** `resource list` runs inside an initialized project without `--all-projects`
- **THEN** its inventory is limited to the resolved project using the existing ownership identities

#### Scenario: Global catalogue output is explicit

- **WHEN** an owned catalogue list is run with `--all-projects`
- **THEN** it may return records from all projects and its provenance reports the explicit cross-project selection

#### Scenario: Outside project fails without global opt-in

- **WHEN** `backup list` or `resource list` runs outside project context without `--all-projects`
- **THEN** it exits actionably without returning a global catalogue page

### Requirement: Rich list presentation contract

Every CLI command named `list` SHALL render its bounded Rich result as exactly one readable Rich table per logical result set, with stable title/heading and columns appropriate to its records. The audited inventory SHALL include `env list`, `backup list`, `db list`, `resource list`, and `module list`. Filesystem or storage byte counts SHALL use the existing shared human-readable byte formatter in Rich mode. `db list` SHALL show its bound cluster once in the title or heading and columns for database, size, sessions, default, and origin. JSON and TOON SHALL preserve exact integer byte values and existing list schemas except for the single approved additive change to an existing list schema: CLI `env list` SHALL add `worktree_path` as defined by CLI worktree path access. Every other list schema SHALL remain unchanged. The separately approved new `env path` leaf SHALL use its new envelope contract and SHALL NOT alter another leaf's schema.

#### Scenario: Backup list has one table

- **WHEN** one Rich `backup list` invocation returns records
- **THEN** it emits exactly one table and every byte-size cell is human-readable

#### Scenario: Database list does not repeat cluster

- **WHEN** Rich `db list` returns multiple databases from one bound cluster
- **THEN** the cluster appears once and each database occupies one row with database, human size, sessions, default, and origin columns

#### Scenario: All list families follow one contract

- **WHEN** the parameterized presentation inventory renders representative `env`, `backup`, `db`, `resource`, and `module` list results
- **THEN** each Rich result is tabular, non-duplicated, and uses human sizes wherever it displays filesystem or storage bytes

#### Scenario: Machine bytes remain exact

- **WHEN** the same list result is emitted as JSON and TOON
- **THEN** byte fields remain exact integers and strict-decoded documents are semantically equal; `env list` differs only by its approved additive `worktree_path`, while every other existing list schema is unchanged and the new `env path` envelope changes no list schema

### Requirement: Project-bound HTTP endpoint precedence

Every project-bound command that resolves the local Odoo endpoint SHALL apply one rule: an explicit command override first, then `ProjectConfig.preferred_http_port`, then `http_port` from the effective generated or source Odoo config, then the existing Odoo default only when neither configured value exists. The selected interface SHALL retain existing safe local-interface rules. Commands SHALL share the existing project runtime resolution path and SHALL NOT add another port setting or configuration abstraction.

#### Scenario: Preferred project port wins for restore

- **WHEN** `project.toml` specifies `preferred_http_port=8068`, the Odoo config omits `http_port`, and `db restore` performs project-bound postconditions
- **THEN** it uses the local Odoo endpoint on port 8068 rather than defaulting to 8069

#### Scenario: Explicit override wins

- **WHEN** an affected command accepts and receives an explicit endpoint or port override while the project also has a preferred port
- **THEN** the explicit value is used

#### Scenario: Odoo config remains fallback

- **WHEN** no explicit override and no preferred project port exist but the effective Odoo config contains `http_port`
- **THEN** every affected project-bound command uses that config port

#### Scenario: Affected commands share precedence

- **WHEN** a parameterized contract exercises every CLI path that reads `http_port` or infers a project-local Odoo endpoint
- **THEN** all paths resolve the same effective endpoint for equivalent inputs

### Requirement: CLI worktree path access

`odcli env list` SHALL add a `WORKTREE` column in Rich output and a CLI-only `worktree_path` field for every environment result in JSON and TOON. This field SHALL be the sole approved additive change to the existing `env list` machine schema. Values SHALL come from the existing catalogue `DevelopmentEnvironment.worktree_path` joined by stable environment ID, not directory-name inference. This CLI enrichment SHALL not add the path to canonical monitor, FastAPI, or dashboard snapshots and SHALL perform no second metrics collection.

The CLI SHALL add read-only `odcli env path [ENVIRONMENT]`. From inside an exact registered worktree, omission of the selector SHALL resolve that environment. From a project root or elsewhere, the positional selector SHALL use the existing environment name-or-UUID resolver. Unknown, ambiguous, removed, missing, or non-directory worktrees SHALL fail actionably; no arbitrary environment SHALL be selected. Root `--env` SHALL not become a command-local substitute.

Rich/default success SHALL write exactly one plain absolute path followed by one newline, with no label, table, ANSI, progress, or completion summary, so command substitution works even when the path contains spaces. JSON and TOON SHALL emit the approved new ordinary single-document `env path` envelope whose `result` contains exactly `environment_id`, `name`, and `worktree_path`; the existing standard envelope fields remain required, and this new leaf contract SHALL NOT modify any existing machine payload or schema. The CLI SHALL not add `env cd` or a nested shell.

#### Scenario: Path from registered worktree

- **WHEN** `odcli env path` runs anywhere inside a registered environment worktree
- **THEN** stdout is exactly that environment's absolute stored path plus a newline

#### Scenario: Positional name and UUID selection

- **WHEN** `env path` receives an unambiguous existing environment name or UUID from the project root
- **THEN** both selectors resolve the same stored path without guessing storage layout

#### Scenario: Invalid environment is not guessed

- **WHEN** selection is unknown, ambiguous, removed, or has a missing/non-directory worktree
- **THEN** the command exits non-zero with an actionable sanitized error and emits no path

#### Scenario: Path with spaces supports shell command substitution

- **WHEN** the stored absolute worktree path contains spaces and Rich/default `env path` succeeds
- **THEN** it emits the path without quoting or ANSI so `cd "$(odcli env path <environment>)"` selects the directory

#### Scenario: Machine path parity

- **WHEN** `env path` succeeds in JSON and TOON modes
- **THEN** each emits one standard new-leaf envelope whose `result` contains exactly equal `environment_id`, `name`, and absolute `worktree_path`, and no existing leaf schema changes

#### Scenario: Help documents normal shell flow

- **WHEN** the user reads `env path --help` or the short README example
- **THEN** it shows path retrieval and ordinary shell `cd` without advertising an `env cd` command

### Requirement: Human-oriented Rich bounded output

Every bounded CLI leaf SHALL render Rich output as a human-oriented summary using an appropriate table, labelled panel, concise sentence, and spacing for distinct sections. Rich SHALL NOT use raw JSON, concatenated structured documents, or unstructured key-value dumps as the primary result. Genuinely nested details MAY include contained pretty-printed JSON only when converting them would hide useful structure. JSON and TOON SHALL preserve their complete existing payloads, schemas, and single-document parity except for exactly two approved CLI-only worktree contracts: additive `worktree_path` in each `env list` environment result and the new `env path` envelope whose `result` contains `environment_id`, `name`, and `worktree_path`. Every other bounded-leaf machine payload and schema SHALL remain unchanged. Existing shared emitters and command-local renderers SHALL be corrected in place; no parallel renderer framework SHALL be introduced.

#### Scenario: Restore result is a human summary

- **WHEN** bounded Rich `db restore` completes
- **THEN** its primary result is a concise labelled summary or panel rather than a JSON-shaped payload

#### Scenario: Structured families remain separated

- **WHEN** a Rich result contains a summary plus nested details or multiple logical sections
- **THEN** labels, indentation, and whitespace make the sections distinct without concatenated documents

#### Scenario: Presentation inventory covers bounded CLI

- **WHEN** the shared parameterized presentation contract renders every bounded command family
- **THEN** none has empty output, raw primary JSON, concatenated documents, or an unstructured key-value dump

#### Scenario: Machine documents are unchanged

- **WHEN** the same results are emitted in JSON and TOON
- **THEN** complete structured payloads, schemas, exit semantics, and decoded parity remain unchanged except for the additive `env list.worktree_path` field and the new `env path` envelope; no other machine contract changes

### Requirement: Canonical resource command aliases

The CLI SHALL expose the following canonical names while retaining each existing name as a compatible alias of the same Click command object: `env create`/`env checkout`, `env ls`/`env list`, `env rm`/`env remove`, `backup ls`/`backup list`, `backup inspect`/`backup show`, `backup rm`/`backup delete`, `db ls`/`db list`, `db rm`/`db drop`, `postgres ps`/`postgres status`, `resource ls`/`resource list`, and `module ls`/`module list`. Each pair SHALL share callback, parameters, validation, confirmation, immutable plan, stdout, stderr, exit code, dry-run behavior and the existing stable machine `command` identifier. Help SHALL present one operation with its alternate spelling rather than two independent operations. `postgres up`, `postgres stop`, domain-specific verbs, and existing top-level concise verbs SHALL remain unchanged.

#### Scenario: Alias pair has identical observable behavior

- **WHEN** either spelling in a canonical/compatible pair receives the same arguments and input
- **THEN** both invocations produce semantically identical Rich, JSON and TOON results, errors, plans, prompts and exit codes

#### Scenario: Existing script keeps working

- **WHEN** a script invokes an existing compatible spelling after the aliases are added
- **THEN** validation and the stable machine `command` identifier remain unchanged

#### Scenario: Destructive aliases preserve safety

- **WHEN** `env rm`, `backup rm`, or `db rm` is invoked without the confirmation required by its existing command
- **THEN** the alias enforces the same `--yes`, prompt, dry-run and machine-mode refusal contract as the compatible spelling

### Requirement: Replace a selected isolated environment backup

`odcli db restore BACKUP_UUID --replace` SHALL resolve exactly one registered environment from cwd or the existing root `--env` selector and SHALL accept only a non-removed `db_mode=copy` environment with an exact recorded target database. It SHALL reject project context, shared environments, ambiguous selectors, mismatched generated configuration/catalogue data, unavailable or invalid backup artifacts, a live owned runtime, active target-database sessions, and `--target` before mutation. Because no explicit force contract exists, replacement SHALL NOT terminate active sessions. The existing `--reset-admin-password` option SHALL retain its restore compatibility and SHALL complete before final replacement provenance is committed. Rich confirmation, machine-mode `--yes`, dry-run, redaction, progress, output and exit codes SHALL use the existing restore contracts; no command-local environment selector SHALL be added.

#### Scenario: Cwd environment replacement

- **WHEN** the cwd belongs to a stopped registered COPY environment and an available exact backup UUID passes preflight
- **THEN** `db restore BACKUP_UUID --replace` restores that environment through the replacement contract without changing its identity or target database name

#### Scenario: Explicit environment replacement

- **WHEN** `odcli --env ENVIRONMENT db restore BACKUP_UUID --replace` is invoked outside the worktree
- **THEN** root context resolution selects the same environment and produces the same behavior as cwd resolution

#### Scenario: Unsafe context is rejected

- **WHEN** replacement resolves project context, a shared/removed environment, mismatched records, or a running owned process
- **THEN** it fails before database, filestore, catalogue, config, or process mutation

#### Scenario: Active database sessions fail closed

- **WHEN** replacement preflight or execution revalidation observes any active session on the exact target database
- **THEN** it fails before mutation and does not terminate any session

#### Scenario: Replacement target cannot be overridden

- **WHEN** `db restore BACKUP_UUID --replace --target OTHER_DATABASE` is invoked
- **THEN** option validation rejects the invocation before mutation because replacement must use the environment's exact recorded target

#### Scenario: Admin-password reset remains compatible

- **WHEN** replacement is invoked with `--reset-admin-password` and restore reaches that existing post-restore operation
- **THEN** the reset completes before final provenance is committed, and a reset failure follows replacement compensation without advertising the selected backup as active

### Requirement: Stop a selected environment runtime

Top-level `odcli stop` SHALL resolve exactly one initialized project or registered environment through the existing shared context rules. Its help SHALL describe the selected runtime rather than requiring an environment. It SHALL re-read the exact persisted `owner_kind`, `owner_id`, PID, create time, and versioned secret-free launch identity captured from the immutable process step used to start that runtime. At execution it SHALL terminate only when the owner and every live PID create-time, executable, captured executable-prefix/protected-argv, cwd, and config check match and, on POSIX, the live process satisfies `pgid == pid`; Windows SHALL require the same available identity checks before existing process-tree termination. It SHALL NOT reconstruct authoritative project launch identity from mutable stop-time checkout configuration and SHALL never infer ownership from a listening port.

No matching runtime row, or an absent PID still associated with the selected owner, SHALL return idempotent success and conditionally clear only that owner's stale row. Reused, partial, inaccessible, owner-changed, malformed-snapshot, missing-snapshot, or mismatched identity SHALL fail closed and SHALL NOT signal any process. Rejections SHALL provide bounded sanitized component evidence: argv differences SHALL name `executable-prefix` or the protected option name, while no raw argument value, password, secret, full argv, environment value, or unsafe path SHALL be emitted. Rich, JSON, and TOON success output SHALL continue to identify `owner_kind`, canonical `project_id`, nullable `environment_id` and `environment_name`, and status consistently.

#### Scenario: Stop cwd-owned environment runtime

- **WHEN** cwd resolves a running environment and the re-read owner/runtime/captured-launch evidence plus every required live-process identity check match
- **THEN** `odcli stop` terminates that exact owned process group through the existing process boundary, verifies exit, clears only its environment-owned runtime row, and reports environment ownership

#### Scenario: Stop explicitly selected environment runtime

- **WHEN** `odcli --env ENVIRONMENT stop` is invoked outside the worktree with matching captured and live identity
- **THEN** it has the same plan, safety, output, and exit behavior as cwd environment resolution

#### Scenario: Stop project runtime after unrelated checkout evolution

- **WHEN** cwd or `--project` resolves an initialized main checkout whose project-owned process still matches its captured launch identity after a branch switch, revision change, or mutable configuration-source change
- **THEN** `odcli stop` terminates that exact owned process group, verifies exit, clears only its project-owned runtime row, reports project ownership with null environment identity, and leaves project registration intact

#### Scenario: Already stopped is idempotent for either owner

- **WHEN** the selected project or environment has no matching runtime row, or its previously owned process is confirmed absent without PID reuse
- **THEN** `stop` succeeds without signaling a process and conditionally clears only the matching stale row when present

#### Scenario: Port occupancy is not ownership

- **WHEN** an unrelated process listens on the selected owner's recorded port or a PID has been reused
- **THEN** `stop` does not signal it and reports an ownership validation failure when stale or conflicting identity remains

#### Scenario: Protected binding mismatch is actionable and sanitized

- **WHEN** the live process changes one protected binding from the captured launch identity
- **THEN** `stop` fails without signaling or clearing the row and its Rich, JSON, and TOON error message names only the safe differing component, such as `argv: --database`

#### Scenario: Secret-bearing mismatch evidence is bounded

- **WHEN** identity validation encounters a secret-bearing argv position or attacker-controlled process text
- **THEN** every output mode emits the common redaction marker where needed, preserves the safe option name, and emits neither raw values nor the full live or captured argv

#### Scenario: Persisted owner or snapshot changes during stop

- **WHEN** the persisted owner kind, owner id, PID, create time, or captured launch identity differs between planning and execution revalidation
- **THEN** `stop` fails closed without signaling or clearing either owner's runtime row

#### Scenario: Pre-migration live row has no snapshot

- **WHEN** `odcli stop` selects a live legacy runtime row without captured launch identity
- **THEN** it reports a sanitized unavailable-identity failure, sends no signal, retains the row, and does not authorize termination from reconstructed current configuration

### Requirement: Jira-key environment creation CLI

`odcli env create JIRA_TICKET --base REF` and compatible `odcli env checkout JIRA_TICKET --base REF` SHALL accept one repository-independent uppercase Jira key, omit the public CLI `--name` option, allocate the deterministic resolved branch defined by `development-environment`, and generate the existing `<project>:<resolved-branch>` environment name. They SHALL always create the resolved new branch from the selected effective base and SHALL never attach to a matching old local or remote ticket branch. `--create-venv` SHALL remain explicit and false by default. Rich, JSON and TOON dry-run/execution output SHALL expose the same captured resolved branch and bounded source evidence without fetching or contacting Jira.

#### Scenario: Help exposes Jira input

- **WHEN** root or environment-group help is rendered
- **THEN** the positional metavariable is `JIRA_TICKET`, `--name` is absent, both command spellings describe generated naming, and `--create-venv` remains optional

#### Scenario: Existing ticket receives next iteration

- **WHEN** `env create PROJ-123 --base dev` resolves prior ticket iterations
- **THEN** all plan, Git argv, environment name, catalogue, database/provenance and final output fields use the single captured next branch created from `dev`

#### Scenario: SDK exact-branch compatibility

- **WHEN** a caller uses the public `EnvironmentResource.checkout` exact-branch API directly
- **THEN** its existing branch and optional name contracts remain unchanged by the CLI-only Jira adapter

### Requirement: Environment configuration drift diagnostics

`odcli doctor` SHALL project one read-only typed drift result for each environment component `python`, `dependencies`, `odoo_config`, `addons`, and `git_provenance`. Each component SHALL contain `status=in_sync|drifted|unknown` and a sanitized concrete reason derived from current normalized project/environment inputs, stored applied evidence, and current artifacts. Rich SHALL give the existing relevant remediation (`env sync` only for Python/dependencies; recreate or a future explicit operation for other components), while JSON and TOON SHALL encode the same component statuses/evidence. The same internal projection SHALL be reusable by a future `env show` without adding that command in this change.

Diagnosis SHALL NOT update applied evidence, repair artifacts, call sync, change lifecycle state, fetch Git, or mutate catalogue/worktree/config/dependency/database/process state. Formatting/comments that preserve normalized semantic values SHALL remain `in_sync`; changed project defaults for a database or allocated port SHALL NOT mark the recorded environment binding drifted; ordinary worktree code changes SHALL remain Git context.

#### Scenario: Applied inputs drift independently

- **WHEN** Python selection, dependency inputs, managed Odoo values, or add-on paths differ from their last successful applied evidence
- **THEN** doctor marks only the corresponding components `drifted` and reports their applicable reason/remediation

#### Scenario: Semantically equal config remains synchronized

- **WHEN** comments, whitespace or formatting change without changing normalized managed Odoo/add-on values
- **THEN** doctor reports those components `in_sync`

#### Scenario: Git work is context, not drift

- **WHEN** the resolved branch/base provenance still matches but the worktree is dirty or ahead/behind
- **THEN** `git_provenance` remains `in_sync` and the ordinary Git activity is reported separately

#### Scenario: Diagnosis is inert and format-equivalent

- **WHEN** doctor runs for current, drifted, and legacy-unknown environments in Rich, JSON and TOON
- **THEN** all formats represent the same statuses and reasons and no applied snapshot or runtime resource changes

### Requirement: Single format selector and typed field projection

Format-aware commands SHALL expose only `--format rich|json|toon`, default to Rich, and reject removed `--json` as an ordinary Click usage error, except `odcli logs search`, which SHALL also accept `--format jsonl`. Eligible bounded reads (`env list/show`, `backup list/show`, `resource list/doctor`, `db list/locks/stats/bloat`, `module list`, and `ps`) SHALL accept comma-separated documented dotted `--fields` only with explicit JSON or TOON, recursively derive every allowed root and nested path from that leaf's concrete typed result schema without a command/field registry, project only successful `result`/`data`, preserve repeated-row order and all envelope/structural metadata, and fail before execution for unknown or ineligible fields. [Source: GH#62]

#### Scenario: Project repeated fields
- **WHEN** an eligible bounded read uses valid dotted fields in JSON and TOON
- **THEN** decoded documents are equal, every repeated row retains order with only selected data, and envelope, pagination, completeness, capabilities, timestamps, warnings, context, provenance, dry-run, and errors remain unfiltered

#### Scenario: Reject invalid projection
- **WHEN** `--fields` is used with Rich, unsupported output, an unknown path, mutation, error, dry-run plan, native passthrough, interactive, or streaming command
- **THEN** Click exits `2` before the operation runs

#### Scenario: Typed schema is the field authority
- **WHEN** an eligible leaf's concrete typed result adds or removes a nested field
- **THEN** accepted dotted paths change from that schema alone, including paths through repeated structures, without updating any projection allowlist or command-name field table

#### Scenario: Logs search accepts JSONL
- **WHEN** `odcli logs search --format jsonl` runs
- **THEN** stdout contains one JSON object per line and the removed `--json` flag is still rejected

### Requirement: Structured doctor remediations
Doctor findings SHALL retain stable codes and zero or more typed secret-free remediations containing description, argv array, mutation flag, and actual dry-run support; Rich SHALL summarize them and JSON/TOON SHALL preserve equivalent objects. Doctor SHALL remain read-only and SHALL not fabricate actions or authorize execution. [Source: GH#62]

#### Scenario: Known dependency drift remediation
- **WHEN** doctor finds a condition with one safe supported corrective command
- **THEN** it returns that exact argv and safety metadata without executing it

### Requirement: Focused environment details command
`env show [ENVIRONMENT]` SHALL resolve cwd's registered worktree or require the existing positional selector elsewhere, select project/cluster/environment records from exactly one `EnvironmentMonitor.snapshot()`, show stopped environments and explicit unavailable metrics, start no process, and render compact Rich sections plus equivalent typed JSON/TOON. [Source: GH#43]

#### Scenario: Show stopped current environment
- **WHEN** `env show` runs inside a registered stopped worktree
- **THEN** one snapshot supplies all three sections, unavailable metrics remain null/warnings, and Odoo/PostgreSQL are not started

### Requirement: Human-oriented bounded presentation
Every bounded Rich leaf SHALL render a meaningful terminal-oriented summary rather than raw JSON, concatenated machine documents, unstructured mappings, or placeholder-only tables; long paths/commands/diagnostics SHALL not destroy primary content at widths 80, 120, or 180, while machine modes retain exact full values. `env list` SHALL keep identity, branch, lifecycle/runtime, port, database, Git ahead/diff, and artifact status visible and use a path-aware `~` form only in Rich. `backup validate` SHALL render validity, database/version when present, and readable errors from its existing typed result. [Source: GH#64 §4, §5, §7, §9]

#### Scenario: Presentation contract audits real leaves
- **WHEN** CLI-level presentation tests invoke every bounded leaf with realistic long and nested values at supported widths
- **THEN** output is non-empty, contentful, not raw machine syntax, and does not collapse headers or values into character columns
- **AND** JSON/TOON semantic payloads remain unchanged

### Requirement: Canonical short resource commands
The canonical Click names SHALL be `env create|ls|rm`, `backup ls|inspect|rm`, `db ls|rm`, `postgres ps`, `resource ls`, and `module ls`; existing long names SHALL remain aliases of the same command objects and callbacks. Group help SHALL list one operation with short name first, leaf help SHALL list only the alternate spelling, and behavior, parameters, confirmation, completion, exit codes, and stable machine `command` fields SHALL remain identical. [Source: GH#64 §10]

#### Scenario: Alias help and behavior parity
- **WHEN** each short or long spelling is invoked for help, completion, Rich, JSON, or TOON
- **THEN** help never aliases the invoked spelling to itself and both spellings resolve to identical behavior

### Requirement: Tracker-neutral Ticket Allocation CLI
Environment creation SHALL use positional metavariable `TICKET`, neutral Ticket/Ticket Allocation help, errors, identifiers, tests, and Rich language, and one `provenance.ticket_allocation` object with ticket, resolved branch, base ref, and bounded local/catalogue/origin evidence. It SHALL retain the existing ticket regex and iteration allocation semantics without calling an external tracker or retaining parallel Jira-specific provenance. [Source: GH#64 §11]

#### Scenario: Allocate a repeated ticket
- **WHEN** local, catalogue, and origin evidence contains prior `PROJ-123` iterations
- **THEN** allocation chooses the next non-reused `_N` branch, revalidates late collision fail-closed, and emits only neutral terminology
- **AND** every pre-existing checkout/allocation/lifecycle regression remains covered under tracker-neutral test identifiers

### Requirement: Lightweight CLI metadata startup

The `odcli --help` and `odcli --version` paths SHALL execute without resolving project context or importing operation-only HTTP and monitoring implementations. In a fresh Python interpreter, either metadata path SHALL leave `httpx` and `odoo_instance_sdk.resources.monitor` absent from `sys.modules`. The optimization SHALL preserve the existing Click entry point, root selectors, command names, command ordering, help text, and exit semantics except for the additive version option.

#### Scenario: Root help avoids operation-only modules

- **WHEN** `odcli --help` runs in a fresh interpreter outside a project
- **THEN** it exits `0` and displays the existing root command and option surface plus `--version`
- **AND** `httpx` and `odoo_instance_sdk.resources.monitor` are not loaded

#### Scenario: Version avoids operation-only modules

- **WHEN** `odcli --version` runs in a fresh interpreter outside a project
- **THEN** it exits `0` after printing the installed distribution version
- **AND** project/environment resolution is not attempted
- **AND** `httpx` and `odoo_instance_sdk.resources.monitor` are not loaded

#### Scenario: Operation command behavior remains available

- **WHEN** a caller invokes an existing operation command after the lightweight CLI module has loaded
- **THEN** the command resolves its required implementation modules and retains its existing options, output, and exit behavior

### Requirement: Startup performance is recorded without a timing gate

The repository SHALL document reproducible before-and-after `python -X importtime` measurements for importing `odoo_instance_sdk.cli`, including the measured revision, Python/OS context, exact command, cumulative results, and selected module-presence checks. CI SHALL enforce module-boundary behavior deterministically and SHALL NOT fail on a wall-clock or import-duration threshold.

#### Scenario: Maintainer reproduces the comparison

- **WHEN** a maintainer follows the documented measurement procedure on the recorded revisions
- **THEN** the document provides the baseline and final cumulative import results and identifies whether `httpx` and `odoo_instance_sdk.resources.monitor` loaded

#### Scenario: Slow CI host does not create a false failure

- **WHEN** deterministic import-boundary tests pass on a host with variable performance
- **THEN** no test fails solely because an elapsed-time threshold was exceeded

### Requirement: `odcli ps` leaf registration

The CLI SHALL register `odcli ps` as a bounded structured leaf accepting `--all-projects`, `--watch`, `--interval SECONDS`, `--format rich|json|toon`, and `--fields`. It SHALL delegate the domain operation to `EnvironmentMonitor.processes_command()` and SHALL NOT build a parallel process collector. The leaf SHALL load and render a project whose named remote omits `database` without inferring, writing, or otherwise mutating that value. Invalid explicit remote database values SHALL remain rejected by the existing project configuration validation. The leaf SHALL follow the shared output contract, exit codes, and redaction rules. It SHALL NOT appear as a second top-level process command alongside another `odcli top`.

#### Scenario: Help lists ps

- **WHEN** `odcli --help` runs
- **THEN** the command surface includes `ps`

#### Scenario: ps delegates to the SDK

- **WHEN** `odcli ps --format json` runs
- **THEN** the envelope wraps the result of `EnvironmentMonitor.processes_command()` and the CLI performs no second collection

#### Scenario: ps renders a remote without a database

- **WHEN** `odcli ps --format json` loads a project whose named remote omits `database`
- **THEN** it succeeds, renders the process result, and leaves the project manifest unchanged

#### Scenario: ps preserves explicit database validation

- **WHEN** a project contains an invalid explicit remote database value
- **THEN** project configuration validation rejects it before `ps` renders or mutates anything

### Requirement: Environment facts entry point

One narrow environment-facts entry point SHALL allow `odcli-codex` (#68), `odcli-openspec` (#69), and `odcli-multica` (#70) to attach read-only facts to `CheckoutInventory` rows. The entry point SHALL be a single explicitly typed callable/protocol discovered via Python entry points. A provider SHALL receive immutable core checkout rows and return frozen summaries; it SHALL NOT patch Click or Rich, run its own live loop, or mutate the core snapshot.

Each installed provider SHALL add at most one compact Rich column. JSON/TOON SHALL store summaries nested under a stable provider ID without dynamic top-level fields. The minimal summary SHALL contain `provider`, `state`, `text`, and concrete typed details; `Any`, `object`, and Rich renderables SHALL NOT be used. Collection SHALL have deterministic provider order, a short bounded timeout, and isolated per-provider/per-row errors. The parent SHALL consume a provider response while the provider process is running under the same overall deadline, so a valid serialized response larger than the operating-system channel buffer SHALL NOT deadlock behind process completion or be discarded. A missing optional package SHALL NOT add an empty column and SHALL NOT be an error. A failed, incompatible, or slow provider SHALL NOT hide core rows or other integrations and SHALL NOT write progress or noise to machine stdout.

This entry point SHALL NOT become a general lifecycle or provider framework; it serves only read-only facts for `CheckoutInventory`. Process groups continue to use the separate contract from the `process-inventory` capability.

#### Scenario: One provider adds one column

- **WHEN** exactly one environment-facts provider is installed
- **THEN** Rich `env list` shows at most one extra compact column from that provider

#### Scenario: Missing provider is not an error

- **WHEN** no environment-facts provider is installed
- **THEN** `env list` renders core rows with no extra column and no error

#### Scenario: Failed provider does not hide rows

- **WHEN** one environment-facts provider raises an error
- **THEN** core rows and other providers' summaries remain visible and machine stdout is uncontaminated

#### Scenario: Large provider response is collected within the deadline

- **WHEN** a provider returns a valid frozen summary whose serialized response exceeds the operating-system channel buffer before the configured deadline
- **THEN** the matching inventory row contains that summary, the child exits normally, and collection does not wait beyond the single configured deadline

### Requirement: Safe multi-target deletion

`odcli backup rm`, `odcli db rm`, and `odcli env rm` SHALL accept variadic positional arguments for their respective target types and SHALL reuse the existing single-target resolvers, validators, and command builders. A generic bulk SDK, parallel deletion, or new orchestration hierarchy SHALL NOT be added.

Before the first destructive action, the command SHALL resolve all targets and perform available planning preflight. An unknown, ambiguous, out-of-scope, or duplicate target SHALL abort the command with no changes. After successful preflight, Rich SHALL show one confirmation listing all sanitized targets; machine modes without `--yes` SHALL change nothing and SHALL emit `confirmation_required`.

Execution SHALL run single-target commands sequentially in argument order. Immediately before each deletion, the existing execution-time revalidation SHALL run. A per-target execution-time failure SHALL continue remaining prepared targets, return per-target success/failure, and produce a non-zero exit code on partial failure. `--dry-run` SHALL return one ordered aggregate plan with each target's plan and SHALL perform no destructive action. Rich SHALL show a compact per-target summary; JSON/TOON SHALL return one document with ordered per-target results/errors, not several glued envelopes.

`backup rm` SHALL accept multiple full UUIDs, including UUIDs from different projects and unowned backups, preserving existing catalog/file-state and binding checks. `db rm` SHALL accept multiple exact database names only within one resolved project cluster; cross-project database deletion, `PROJECT:DATABASE`, a new database UUID, and global name search SHALL NOT be introduced. `db rm` and copy-environment cleanup SHALL NOT start Odoo and SHALL use the existing guarded PostgreSQL path. `env rm` SHALL accept multiple full UUIDs/selectors, resolving each target's persisted repository, Git common dir, worktree, and PostgreSQL cluster independently. `env rm` without a positional argument SHALL preserve the existing cwd semantics for exactly one environment. Shared environment cleanup SHALL NOT drop the database; copy environment cleanup SHALL preserve the full database/backup/worktree cleanup contract. `--force-default` and `--force-connections` SHALL apply to the whole set but SHALL be checked per database.

Single-target calls SHALL remain backward-compatible in safety semantics, confirmation, dry-run, and exit status.

#### Scenario: Backup rm deletes multiple UUIDs

- **WHEN** `odcli backup rm UUID1 UUID2 --yes` runs with two valid backups from different projects
- **THEN** both are deleted and one document with ordered per-target results is returned

#### Scenario: Db rm is cluster-scoped

- **WHEN** `odcli db rm db1 db2 --yes` runs inside one resolved project cluster
- **THEN** only those names in that cluster are considered and same-named databases in other clusters are untouched

#### Scenario: Env rm resolves each target independently

- **WHEN** `odcli env rm UUID1 UUID2 --yes` runs with UUIDs from different projects
- **THEN** each target's repository and cluster context is resolved separately and no cwd context is applied to the whole set

#### Scenario: Env rm without arguments preserves cwd semantics

- **WHEN** `odcli env rm` runs from inside an exact registered worktree
- **THEN** it resolves exactly that environment, preserving the existing single-target behavior

#### Scenario: Planning preflight aborts before mutation

- **WHEN** one target in a multi-target call is unknown
- **THEN** the command aborts with no changes and a sanitized error

#### Scenario: Partial failure is non-zero

- **WHEN** the second of three targets fails at execution time
- **THEN** the first and third targets are still attempted and the command exits non-zero with per-target results

### Requirement: Rich absolute-time formatting

All absolute date/time values shown to humans in Rich tables, details, or panels SHALL be converted to the local timezone via `datetime.astimezone()` and formatted as `YYYY-MM-DD HH:MM`. Seconds, microseconds, the `T` separator, `Z`, and UTC offsets SHALL NOT appear in Rich absolute-time fields. Naive timestamps from SQLite created via UTC `datetime('now')` SHALL be treated as UTC first, then converted to local timezone. Duration fields (`elapsed`, uptime, timeout, intervals) SHALL NOT pass through the absolute-time formatter.

JSON and TOON SHALL keep the full timezone-aware ISO timestamp and original precision without schema changes. One small helper in the existing internal formatting module SHALL be reused; no timezone dependency, locale/config option, or separate formatting layer SHALL be added.

#### Scenario: Backup ls shows local time

- **WHEN** `odcli backup ls` renders `Catalogue time`
- **THEN** the value is in local timezone formatted as `YYYY-MM-DD HH:MM`

#### Scenario: Backup inspect formats all time fields

- **WHEN** `odcli backup inspect` renders Rich
- **THEN** `catalogue_time`, `history.occurred_at`, and `restore_links.restored_at` are in local timezone formatted as `YYYY-MM-DD HH:MM`

#### Scenario: UTC with non-zero offset crosses day boundary

- **WHEN** a UTC timestamp near midnight is rendered with a non-zero local offset
- **THEN** the displayed date and time reflect the correct local date including day-boundary crossing

#### Scenario: Naive SQLite UTC is treated as UTC

- **WHEN** a naive SQLite `datetime('now')` value is rendered in Rich
- **THEN** it is interpreted as UTC and converted to local timezone before formatting

#### Scenario: JSON keeps ISO precision

- **WHEN** `odcli backup ls --format json` runs
- **THEN** the timestamp retains the full timezone-aware ISO value and original precision

#### Scenario: Durations are not reformatted

- **WHEN** a duration field such as `elapsed` is rendered in Rich
- **THEN** it is not passed through the absolute-time formatter

### Requirement: Detached Odoo launch

`odcli run` SHALL accept `-d, --detach` to launch Odoo detached. Without the flag, the existing foreground contract SHALL be preserved. Detached mode SHALL use the existing project/environment resolution, port preflight, PostgreSQL preflight, argv construction, `internal/proc`, runtime identity, and ownership/stop mechanism. A separate daemon manager or second command-construction path SHALL NOT be introduced.

After spawn, the command SHALL confirm the process is alive and runtime identity is persisted, then return PID, project/environment identity, HTTP endpoint, and log path without waiting for Odoo to finish. If the process exits immediately, the command SHALL return an error and SHALL NOT leave a false `running` record. The Odoo lifetime SHALL NOT be tied to the terminal or CLI: exiting `odcli run -d` SHALL NOT terminate the child. Stopping SHALL work through the existing `odcli stop` and stale runtime records SHALL be recognized normally.

Logs SHALL use `resolve_effective_logfile()` from the `odcli run` requirement. Absence of `logfile` SHALL NOT be an error. `odcli logs --tail` and `odcli logs --follow` SHALL read that path. `--dry-run -d` SHALL show the sanitized process command, detached plan, and resolved logfile without spawning or creating the file.

#### Scenario: Detached run returns promptly

- **WHEN** `odcli run -d` launches successfully
- **THEN** the command returns promptly with PID, identity, endpoint, and log path while Odoo continues running

#### Scenario: Immediate exit is not success

- **WHEN** the detached Odoo process exits immediately after spawn
- **THEN** the command returns an error and leaves no stale active runtime record

#### Scenario: Stop targets the detached runtime

- **WHEN** `odcli stop` runs after a detached launch
- **THEN** it matches the launch argv including the injected effective `--logfile` and stops exactly that persisted runtime

#### Scenario: Logs work after detached launch

- **WHEN** `odcli logs --tail` and `odcli logs --follow` run after a detached launch
- **THEN** both read from the bound logfile and follow produces new lines

#### Scenario: Detached dry-run does not spawn

- **WHEN** `odcli run --dry-run -d` runs
- **THEN** the sanitized process command and detached lifecycle plan are shown and no process or runtime record is created

#### Scenario: Foreground behavior is unchanged

- **WHEN** `odcli run` runs without `-d`
- **THEN** signals, exit code, stdio, and cleanup match the existing foreground contract
#### Scenario: Detached run provisions an effective logfile

- **WHEN** `odcli run -d` runs with no configured `logfile`
- **THEN** `odoo.log` next to the effective config is created before spawn and used, without editing the user's `odoo.conf`, and absence of `logfile` is not an error

#### Scenario: Explicit logfile has priority

- **WHEN** `odcli run -d` runs with a non-empty `logfile` in the bound config
- **THEN** the explicit path is used and no fallback is created

#### Scenario: Detached dry-run shows the resolved logfile

- **WHEN** `odcli run --dry-run -d` runs
- **THEN** the resolved logfile path is shown and no process, runtime record, directory, or file is created

#### Scenario: Unwritable logfile fails fast

- **WHEN** the chosen fallback logfile path cannot be created or opened
- **THEN** the command fails before spawn with `logfile_unwritable` and the exact path

### Requirement: `odcli bug-report` command group

The CLI SHALL register `odcli bug-report init` and `odcli bug-report submit <REPORT_ID>` as bounded structured leaves following the shared output contract, exit codes, and redaction rules. `bug-report init` SHALL be classified as `mutating-or-spawning` (writes files, no child process); `bug-report submit` SHALL be classified as `mutating-or-spawning` (invokes `gh` as a child process). `PUBLIC_LEAF_CASES` SHALL set `sdk_primitive` to `bug_report_init_command` and `bug_report_submit_command` respectively; `cli_only_reason` SHALL NOT be used. `e2e_disposition` SHALL be `not-applicable` with rationale that the leaves publish GitHub issues. The group SHALL NOT create a separate `bug` resource with a `report` command. Default target SHALL be repository `maximchikAlexandr/odoo-instance-sdk` and GitHub labels `["bug"]` only (`--kind` stays in `metadata.json`, not as a label), overridable in `get_config_root()/user.toml` under `[bug_report]`. The CLI SHALL NOT expose `--skip-review` or `--force`.

#### Scenario: help lists bug-report

- **WHEN** `odcli --help` runs
- **THEN** the command surface includes `bug-report`

#### Scenario: bug-report leaves are in PUBLIC_LEAF_CASES

- **WHEN** the `PUBLIC_LEAF_CASES` contract test runs
- **THEN** `bug-report init` carries `sdk_primitive=bug_report_init_command` and `bug-report submit` carries `sdk_primitive=bug_report_submit_command`

### Requirement: `odcli update` leaf

The CLI SHALL register `odcli update` with `--check`, `--dry-run`, `--ref`, `--yes`, `--no-input`, `--allow-downgrade`, and `--format rich|json|toon`. Default `--ref` SHALL be `main`. The mutating variant SHALL be `mutating-or-spawning`. `--check` SHALL be a `PublicLeafCase` variant `process-previewable-read-only` of the same `sdk_primitive=update_command`. `cli_only_reason` SHALL NOT be used. `e2e_disposition` SHALL be `not-applicable` because the leaf mutates the operator uv tool. `--dry-run` SHALL emit the frozen plan without launching `uv` or `odcli`. Passing `--check` and `--dry-run` together SHALL be a Click usage error with exit code 2 before SDK resolution. There SHALL NOT be a second Click command for maintenance; `ODCLI_MAINTENANCE=1` selects the migrate path of this leaf.

#### Scenario: help lists update

- **WHEN** `odcli --help` runs
- **THEN** the command surface includes `update`

#### Scenario: update leaf is in PUBLIC_LEAF_CASES

- **WHEN** the `PUBLIC_LEAF_CASES` contract test runs
- **THEN** `update` carries `sdk_primitive=update_command` and a `--check` variant classified `process-previewable-read-only`

### Requirement: `odcli env remove` force-connections

`odcli env rm` SHALL expose `--force-connections` and route it through `EnvironmentManager.remove_command()` into the existing `build_database_drop_command()` with terminate scope limited to the exact COPY database. Without the flag, removal SHALL stay fail-closed and the error SHALL name `--force-connections`; it MAY also name `odcli stop`. The leaf SHALL follow the multi-target deletion contract.

#### Scenario: env rm without force-connections names the existing flag

- **WHEN** `odcli env rm <ENV>` runs without `--force-connections` against a COPY database with an active session
- **THEN** removal is blocked and the error names `--force-connections`, not a missing option

#### Scenario: env rm with force-connections terminates only the COPY database sessions

- **WHEN** `odcli env rm <ENV> --force-connections` runs
- **THEN** only sessions of the exact COPY database are terminated and other databases' sessions are untouched

### Requirement: `odcli postgres up` reports truthful state

`odcli postgres up` SHALL build its diagnostic result from the captured cluster even when `ensure_running_command()` returns `None`. The result SHALL show actual `mode`, `owned`, `state`, and `endpoint` in Rich/JSON/TOON. A failed, empty, or unparseable Docker metrics snapshot SHALL NOT imply `STOPPED`; `stopped` SHALL follow only from a successful `PostgresCluster.status_command()`.

#### Scenario: successful postgres up shows real state

- **WHEN** `odcli postgres up` succeeds
- **THEN** the result shows actual `mode`, `owned`, `state`, and `endpoint`, not `unknown`/`false`/—

#### Scenario: failed metrics do not imply stopped

- **WHEN** a running cluster has an empty or unparseable Docker metrics snapshot
- **THEN** lifecycle state comes from `PostgresCluster.status_command()` and `stats_failed` degrades only metrics

### Requirement: Unified bordered structured Rich tables

Every bounded human-readable result that presents multiple named fields or repeated records SHALL use a Rich table with a visible outer border, visible vertical separators between columns, visible horizontal separators between rows, and a visually distinct header. The contract SHALL apply to the existing structured table surface in `ps`; `env list`; backup list/inspect/validate/delete plans and results; database list/diagnostics/lifecycle summaries; PostgreSQL status/locks/stats/bloat/monitoring/image approval; module list/info/where/deps/update; resource list/doctor; Git workflow results; translation export/validation; Odoo test results; VS Code generation; and repeated multi-target plans/results.

At supported terminal widths, every table SHALL wrap or fold within the available width without dropping a primary record identity or status. Empty collections and unavailable values SHALL remain explicit within the bordered structure.

#### Scenario: Structured tables share visible geometry

- **WHEN** any audited structured Rich renderer emits a table
- **THEN** the table has an outer border, column separators, row separators, and a distinct header

#### Scenario: Representative widths remain bounded

- **WHEN** representative structured results render at 80, 120, or 180 columns with long values
- **THEN** every output line fits the requested width and primary identity and status remain readable

#### Scenario: Empty and unavailable values remain explicit

- **WHEN** an audited renderer receives an empty collection or unavailable metrics with a typed reason
- **THEN** its bordered table contains an explicit empty/unavailable row or cell and preserves the reason in details

### Requirement: Compact narrow output remains tabular

Structured human output SHALL NOT switch to unbordered prose because the terminal is narrow. At narrower supported widths, the renderer SHALL use fewer primary columns and SHALL move secondary named fields into a wrapping `Details` cell while preserving the bordered-table contract. `env list` SHALL use a bordered compact table at 80 columns and SHALL NOT emit one free-form text block per checkout.

#### Scenario: Narrow environment list is bordered

- **WHEN** `odcli env list` renders at 80 columns
- **THEN** each checkout is a row in a bordered table and branch, database, Git, provider, or path facts that do not fit primary columns appear in `Details`

#### Scenario: Narrow long values wrap without record loss

- **WHEN** a narrow structured table contains long identifiers, paths, or diagnostic details
- **THEN** Rich wraps or folds the values within the table and does not omit the record

### Requirement: Structured human facts use local tables

The Rich projections for `doctor`, `env show`, detached `run`, `deps verify`, and `module install-order` SHALL render their multiple named fields as bordered tables. `doctor` SHALL render one check table for each applicable global, project, or environment section and SHALL retain remediation/fact details. `env show` SHALL retain environment, project, runtime, and PostgreSQL facts. Detached `run` SHALL retain PID, endpoint, owner context when present, and log path. `deps verify` SHALL retain check, status, and details. `module install-order` SHALL retain deterministic ordinal and module rows. Repeated multi-target plans/results SHALL use the same row-oriented contract.

#### Scenario: Doctor groups checks into tables

- **WHEN** `odcli doctor` returns checks across global, project, or environment scopes
- **THEN** each applicable scope is rendered once as a bordered `Check | Status | Details` table with its facts and remediations preserved

#### Scenario: Environment facts remain complete

- **WHEN** `odcli env show` succeeds
- **THEN** one bordered table contains the selected environment, project, runtime, and PostgreSQL facts without changing the typed result

#### Scenario: Detached launch is a structured result

- **WHEN** `odcli run --detach` succeeds
- **THEN** one bordered table contains PID, endpoint, owner context when available, and log path

#### Scenario: Dependency checks are row-oriented

- **WHEN** `odcli deps verify` succeeds or reports issues
- **THEN** one bordered table renders each check with status and details while preserving the command exit status

#### Scenario: Install order is explicit

- **WHEN** `odcli module install-order` returns modules
- **THEN** one bordered table renders one deterministic `Order | Module` row per module

### Requirement: One human result has one emission owner

A command execution SHALL render each logical bounded Rich result exactly once. A command-local Rich projection SHALL build and serialize its renderable without writing to process stdout or stderr; the shared emitter or an explicit one-shot/live owner SHALL perform the only terminal emission. Child-process output captured as structured result data SHALL NOT also pass through as a second human result.

#### Scenario: Module list renders once

- **WHEN** `odcli module ls bcrm` completes successfully
- **THEN** the module result header and the `bcrm` result row are each rendered exactly once

#### Scenario: Projection is side-effect free

- **WHEN** a command-local Rich projection is invoked against a frozen output document
- **THEN** it returns its rendered text without writing to stdout or stderr

### Requirement: PostgreSQL human state semantics are consistent

Human projections in `ps`, `env list`, `env show`, `doctor`, and `postgres status` SHALL derive PostgreSQL lifecycle wording from the canonical typed cluster state for their source snapshot. Metric/server/query availability reasons SHALL appear separately in `Details` and SHALL NOT replace or contradict lifecycle state. The renderers SHALL show only proven ownership/attribution and SHALL keep unknown or unavailable data explicit.

#### Scenario: Healthy cluster with unavailable stats stays healthy

- **WHEN** the frozen cluster state is `healthy` and its metrics or server summary is unavailable with reason `stats_failed` or another typed reason
- **THEN** every affected human projection labels lifecycle state `healthy` and reports the availability reason separately rather than labelling the cluster `stopped`

#### Scenario: Stopped cluster is consistently stopped

- **WHEN** affected human projections receive the same frozen owned cluster state `stopped`
- **THEN** each projection labels it `stopped` and does not infer `healthy` from stale or unrelated metrics

#### Scenario: Unknown ownership is not inferred

- **WHEN** cluster ownership or process attribution is not proven in the typed source
- **THEN** the human view displays unknown/unavailable explicitly and does not claim ownership or attach the contribution to a checkout

### Requirement: Presentation changes preserve transport contracts

The bordered-table change SHALL NOT alter JSON or TOON schemas or values, CLI envelope v1, stdout/stderr routing, exit codes, operation count, prompts, or native streaming behavior. Foreground `run`, interactive `shell`, `psql`, `logs --follow`, raw `eval`/`exec` streams, and scalar `env path` SHALL retain their transport-oriented output and SHALL NOT be wrapped in tables solely for visual consistency.

#### Scenario: Machine documents are unchanged

- **WHEN** an audited bounded command emits JSON or TOON before and after the presentation change for the same frozen typed result
- **THEN** the decoded envelope values, stdout/stderr routing, and exit code are identical

#### Scenario: Native streams remain native

- **WHEN** foreground `run`, interactive `shell`, `psql`, `logs --follow`, or raw `eval`/`exec` output executes normally
- **THEN** its stream is not buffered into or decorated by a Rich table

#### Scenario: Scalar path remains scalar

- **WHEN** `odcli env path` succeeds in Rich mode
- **THEN** it prints only the validated path and no table border or label

### Requirement: Checkout exposes database copy strategy

`odcli env checkout` and `odcli env create` SHALL accept `--db-copy-strategy` with choices `backup` and `template`. The default SHALL be `backup`. Rich, JSON, and TOON preview and execution output SHALL show the same selected strategy. The flag SHALL NOT change shared-mode checkout and SHALL NOT add a filestore mode flag.

#### Scenario: Help shows the default strategy

- **WHEN** environment checkout help is rendered
- **THEN** `--db-copy-strategy` offers `backup` and `template` and shows default `backup`

#### Scenario: Template preview names the strategy

- **WHEN** checkout is previewed with `--db-mode copy --db-copy-strategy template`
- **THEN** the rendered plan strategy is `template` and no database or filestore is mutated

### Requirement: CLI MUST expose checkout from an existing backup

The existing `env checkout` leaf MUST accept `--backup BACKUP_UUID` and delegate once to the public checkout operation. It MUST preserve the SDK's validation, dry-run plan, typed failure, redaction, and output contracts.

#### Scenario: Automation checks out from a backup

- **WHEN** a caller invokes `odcli env checkout TASK-123 --db-mode copy --backup BACKUP_UUID --base staging --format json`
- **THEN** the CLI passes the exact UUID to the public checkout operation
- **AND** emits the established bounded JSON envelope

### Requirement: CLI MUST expose opt-in detached readiness

The existing `run` leaf MUST accept `--wait-ready` only for root `--env` plus `--detach`. `--readiness-timeout` MUST be positive, MUST default to 60 seconds when readiness is enabled, and MUST be rejected without `--wait-ready`. The CLI MUST delegate polling and cleanup to the public SDK operation.

#### Scenario: Automation waits for detached readiness

- **WHEN** a caller invokes `odcli --env ENVIRONMENT run --detach --wait-ready --format json`
- **THEN** the CLI emits success only after the SDK confirms readiness
- **AND** emits SDK failure without implementing its own polling or cleanup

#### Scenario: Readiness options are incompatible

- **WHEN** readiness is requested without an explicit environment and detached mode, the timeout is non-positive, or a timeout is supplied without readiness
- **THEN** the CLI rejects the invocation before starting Odoo
- **AND** returns the established usage-error contract

### Requirement: CLI exposes named remote configuration

CLI SHALL expose `remote ls`, `remote add NAME --url URL [--database DB] --branch REF`, `remote update NAME` with the same configurable fields, and `remote remove NAME`. The database option is optional; when omitted, the manifest SHALL omit `database` and refresh/init SHALL resolve it only for the current operation. Add SHALL use the public configure primitive without replace; update SHALL use the same primitive with explicit replace and preserve unspecified fields before constructing the complete typed source. Init SHALL accept repeatable named remotes in both `--remote NAME URL GIT_REF` and `--remote NAME URL DATABASE GIT_REF` forms. Every operation SHALL delegate once to a public SDK primitive; credentials SHALL NOT be accepted as literal CLI arguments.

#### Scenario: Add a remote without a database

- **WHEN** a caller runs `odcli remote add lab --url https://lab.example --branch dev`
- **THEN** the operation is offline, succeeds without contacting the remote, and the persisted entry omits `database`

#### Scenario: Init accepts both named-remote forms

- **WHEN** init receives `--remote lab https://lab.example dev` or `--remote lab https://lab.example chosen_db dev`
- **THEN** it stores respectively an omitted or explicit database while preserving the declared branch and all existing init rules

#### Scenario: Update preserves an omitted database

- **WHEN** a remote without a database is updated without a `--database` value
- **THEN** the update preserves the omission and does not invent a database

#### Scenario: Copy refuses an unresolved named database

- **WHEN** COPY checkout selects a named remote whose database is omitted
- **THEN** it refuses before download or mutation with the supported alternative to resolve the database through `db refresh --remote` or provide `--backup`

#### Scenario: Add staging after init

- **WHEN** a caller adds staging with URL, database and branch
- **THEN** the SDK atomically stores the entry and the CLI reports expected credential variable names without values

#### Scenario: Preview configuration change

- **WHEN** add, update, remove or init uses dry-run
- **THEN** the output describes the configuration change and no configuration or operational resource is mutated

#### Scenario: COPY refuses an unresolved named remote

- **WHEN** COPY checkout selects a named remote whose database is omitted and no explicit backup is supplied
- **THEN** it refuses before download or mutation and identifies `db refresh --remote` or `--backup` as the supported alternative

### Requirement: CLI exposes exact source selection and diagnostics

`db refresh` and `env checkout` SHALL accept `--remote NAME`; checkout SHALL require COPY mode and reject conflicting source flags. Existing `doctor` SHALL accept the same selector and project context. Selection SHALL NOT be inferred from prose, branch names or ordering of profiles.

#### Scenario: Checkout staging

- **WHEN** `odcli env checkout TASK-123 --db-mode copy --remote staging --format json` is invoked
- **THEN** the CLI delegates to the SDK and reports the historical source name, normalized origin/database, declared branch, resolved base commit and resulting backup/environment identities

#### Scenario: Invalid source combination

- **WHEN** checkout combines remote, backup or local source inputs
- **THEN** it fails before download or mutation with a stable actionable error

### Requirement: CLI exposes retention and pinning

CLI SHALL expose `backup retention` to inspect user settings, optional `--days N` and `--auto/--no-auto` to update them, `backup pin UUID`, `backup unpin UUID`, and project-scoped `backup prune`. Existing exact backup deletion SHALL surface the same protected reason as prune for pinned, busy, referenced or newest-per-source archives. Prune SHALL require normal destructive confirmation interactively or explicit `--yes` without input; dry-run SHALL require no confirmation and perform no deletion. Retention updates SHALL require an explicit enablement flag before enabling automatic deletion.

#### Scenario: Enable two-week retention

- **WHEN** `odcli backup retention --days 14 --auto` succeeds
- **THEN** output identifies effective user settings and their actual file path

#### Scenario: Preview and apply pruning

- **WHEN** a caller uses `backup prune --dry-run --format json`
- **THEN** output lists exact candidates, protections and bytes without deletion
- **WHEN** a later confirmed prune command is created
- **THEN** it produces its own current plan and applies only that plan after execution-time rechecks

### Requirement: New operations share the existing automation contract

Every new CLI leaf SHALL have a public typed SDK equivalent and use existing bounded human/JSON/TOON output, redaction, immutable plans and stable failure contracts. Partial pruning outcomes SHALL remain machine-readable; automatic maintenance failure SHALL be a warning alongside primary success, whereas explicit prune failure SHALL use a non-success exit. Missing non-interactive inputs SHALL produce errors without prompts or guessed defaults.

#### Scenario: Script handles cleanup warning

- **WHEN** a successful restore is followed by unsuccessful opportunistic pruning
- **THEN** machine output retains the successful restore identity and separate maintenance warning
- **AND** its exit status does not instruct the script to repeat restore

### Requirement: Public CLI excludes numbered lifecycle management
The public `odcli` command tree SHALL NOT register a `slot` group or any numbered-installation create, list, inspect, replace, allocate, or remove leaf. Public help, characterization, output-format inventories, execution-boundary documentation, and real-Odoo command matrices SHALL describe only the supported product CLI and SHALL NOT advertise the private coordinator.

#### Scenario: Root help is unchanged by numbered tooling
- **WHEN** root help and the canonical public-leaf inventory are generated
- **THEN** they contain no `slot` command and their counts and documentation match the non-slot public surface

#### Scenario: Private coordinator is not a console script
- **WHEN** wheel entry points and package command registration are inspected
- **THEN** numbered management has no Click registration or package console-script entry point

### Requirement: Alternate launchers delegate the ordinary CLI surface
The single shared launcher renderer SHALL produce both `odcli-N` and `odcli-fix-ISSUE`. Each launcher SHALL hold its lifecycle lock for the full child lifetime, set only selected-root and alternate-identity values required by the SDK, and delegate arguments and exit status without shell interpretation. Except for direct self-update, the installed revision's ordinary public CLI surface SHALL remain available.

#### Scenario: Arguments and exit status are preserved
- **WHEN** an operator invokes `odcli-N` or `odcli-fix-ISSUE` with an ordinary supported command
 - **THEN** exact argument boundaries and child exit status are preserved and the lifecycle lock remains held until the child exits

### Requirement: Main-checkout automation command surface
The root `--project PATH` selector SHALL address a main checkout for `db refresh`, `db restore`, `run --detach [--wait-ready]`, runtime status/stop, module context, `publish`, and `unpublish` without creating an environment worktree. Each bounded command SHALL have one public SDK primitive, one canonical machine envelope, project provenance, stable error code, and a typed result containing the identities required by its capability. Environment-only replacement/removal semantics SHALL continue to reject project context.

#### Scenario: Prepare then run a main checkout
- **WHEN** independently invoked project restore and detached run commands succeed
- **THEN** restore returns the published database/filestore binding and run returns the exact project runtime/readiness identity that consumed it

#### Scenario: Failed project preparation
- **WHEN** project refresh or restore fails
- **THEN** the machine failure includes backup/target/configuration facts known at failure and a stable sanitized reason while the prior binding remains active

### Requirement: Publication CLI leaves
`publish` and `unpublish` SHALL be registered as canonical core leaves with SDK primitives, dry-run support, standard confirmation in machine modes where destructive cleanup applies, and Rich/JSON/TOON parity. They SHALL require exactly one project or environment selector; implicit cwd resolution MAY select an exact registered environment but SHALL NOT select an arbitrary directory. Existing `odcli-multica env prepare` and core caller-owned checkout lifecycle SHALL remain unchanged.

#### Scenario: Publish selector conflict
- **WHEN** both `--project` and `--env` are provided or neither can be resolved exactly
- **THEN** the CLI exits with usage/context error before runtime or Caddy probes

### Requirement: Native Git and GitLab CLI routing
The existing `odcli-multica` CLI SHALL expose a `git` group that reserves literal `--` for raw native Git passthrough while preserving the core Git resource's named sync behavior. Its `gitlab mr publish` leaf SHALL accept description only through `--description-file`, accept `--issue-url` when the client has no configured server URL, expose dry-run and bounded machine output, and resolve Multica/GitLab identity without a user-ID option. Native passthrough SHALL remain a documented raw transport exception rather than a bounded CLI envelope. The core wheel SHALL NOT import the Multica extension.

#### Scenario: Existing Git subcommand remains stable
- **WHEN** a caller invokes the Multica extension's named Git sync operation with push enabled
- **THEN** Click dispatches the typed sync leaf rather than raw passthrough

#### Scenario: MR description is not file-backed
- **WHEN** a caller omits `--description-file` or supplies a missing, non-regular, symlinked, oversized, or invalid UTF-8 file
- **THEN** publication fails before GitLab lookup or mutation

### Requirement: Monitor external mode is explicit
`odcli monitor` SHALL preserve loopback-only local mode by default and SHALL add an explicit publication mode that binds only to the configured local proxy-facing interface, registers the captured monitor endpoint for the panel Caddy route, and supplies exact allowed external Host and trusted proxy settings to `run_server()`/`create_app()`. It SHALL NOT expose an unauthenticated arbitrary network bind.

#### Scenario: Default monitor remains local
- **WHEN** monitor starts without external publication mode
- **THEN** it accepts only loopback bind/Host behavior and no panel route is published

#### Scenario: External monitor configuration is incomplete
- **WHEN** external mode lacks a valid panel host, trusted proxy, Basic Auth, or publication settings
- **THEN** startup fails before network bind or Caddy mutation

### Requirement: Generic GitLab command surface

The public CLI SHALL register `odcli git clone`, repository/member options on `odcli git commit` and `odcli git sync`, and `odcli git mr create` with the exact argument families specified by this change. These leaves SHALL be represented in `PUBLIC_LEAF_CASES`, expose public typed SDK command siblings for process/mutation work, support the existing bounded Rich/JSON/TOON and dry-run conventions, and work from outside an initialized OdCLI project when their explicit inputs are complete.

#### Scenario: Help outside a project
- **WHEN** `odcli git --help` and `odcli git mr create --help` run outside any initialized project
- **THEN** they show the new commands/options without attempting project resolution, credential reads, Git, or network access

#### Scenario: Missing explicit generic context
- **WHEN** a generic-repository operation lacks its required `--repo` or `--member-id`
- **THEN** Click returns an actionable usage error before SDK, credential, Git, or GitLab work

### Requirement: README inventory matches executable CLI

README SHALL list every actual top-level and nested command in the executable Click tree, including the new GitLab examples, and SHALL describe explicit-repository use without implying GitHub support, implicit initialization, standalone push, or automatic superproject gitlink publication. A contract test SHALL compare the maintained inventory markers with registered command paths.

#### Scenario: Documentation inventory is checked
- **WHEN** the CLI/documentation contract test enumerates registered commands
- **THEN** README contains each public command exactly once and no removed or unregistered command is presented as shipped

### Requirement: Init config-generation options

`odcli init` SHALL expose repeatable `--addons-root PATH` and `--server-wide-module NAME` options that delegate to the public init SDK operation. The command SHALL preserve option order, retain stored values when an option is omitted, replace the corresponding stored tuple when one or more values are supplied, and include resolved values and generated-config actions in established Rich, JSON, and TOON planning and result output.

#### Scenario: Repeated init options preserve order
- **WHEN** a user supplies repeated addon-root or server-wide-module options
- **THEN** the CLI delegates their values to the SDK in command-line order

#### Scenario: Init dry-run reports generated config
- **WHEN** `odcli init --dry-run` is invoked with config-generation options
- **THEN** output shows the resolved stored settings and generated-config action without writing files

#### Scenario: Headless overwrite uses existing confirmation
- **WHEN** config-generation options would replace existing init artifacts in no-input mode
- **THEN** the command refuses unless `--yes` is supplied and never prompts

### Requirement: Prepare project virtual environment command

`odcli prepare-venv` SHALL accept required `--python TEXT` and `--venv PATH` inputs, delegate planning and execution to the public SDK preparation operation, support the established `--dry-run`, Rich, JSON, and TOON behavior, extend the canonical CLI leaf/output/dry-run inventories, and route every uv child process through the shared process boundary.

#### Scenario: Prepare missing venv
- **WHEN** `odcli prepare-venv --python 3.12 --venv .venv` targets a missing environment
- **THEN** the CLI presents the plan, executes the public SDK operation, and reports the persisted interpreter and dependency inputs

#### Scenario: Refresh existing venv
- **WHEN** `odcli prepare-venv` targets an existing valid environment
- **THEN** the CLI delegates a dependency refresh without recreating that environment

#### Scenario: Prepare dry-run
- **WHEN** `odcli prepare-venv --dry-run` is invoked
- **THEN** machine and human output truthfully mark dry-run and report the full redacted plan without mutation

#### Scenario: Missing explicit requirement is rendered
- **WHEN** dependency planning raises the typed missing-explicit-requirement error
- **THEN** the CLI returns the established failure envelope naming the missing path without a traceback

### Requirement: Init can prepare the primary project virtual environment

`odcli init` SHALL expose one optional `--venv PATH` input. Its presence SHALL opt into the public init SDK's integrated primary-venv plan and its absence SHALL preserve existing CLI behavior. The existing resolved `--python` input SHALL be the venv creation selector; `--venv` with no effective Python selection SHALL fail before mutation. The callback SHALL remain transport-only and SHALL support the established dry-run, Rich, JSON, TOON, redaction, confirmation, and typed-failure contracts. The separate `odcli prepare-venv` command SHALL remain available with its current signature for explicit refresh and recovery.

#### Scenario: CLI omission is backward compatible
- **WHEN** a user invokes `odcli init` without `--venv`
- **THEN** CLI parsing, SDK delegation, plan, output, and side effects retain their current behavior

#### Scenario: CLI delegates integrated preparation
- **WHEN** a user invokes `odcli init --python 3.12 --venv .venv`
- **THEN** the callback delegates one captured init command that persists project inputs, prepares `.venv`, records its concrete interpreter, and uses it before Compose/Odoo bootstrap

#### Scenario: Integrated dry-run is complete and inert
- **WHEN** a user invokes opted-in init with `--dry-run` in Rich, JSON, or TOON mode
- **THEN** output truthfully identifies dry-run and presents the full redacted ordered plan without files, locks, child processes, Compose, Odoo, or registration mutation

#### Scenario: Existing project refresh does not early-return
- **WHEN** a manifest is already identical and the user supplies `--venv`
- **THEN** init does not return the ordinary no-op before SDK execution and instead verifies the manifest and refreshes the selected environment

#### Scenario: Preparation failure uses init failure transport
- **WHEN** any integrated venv preparation stage fails
- **THEN** Rich, JSON, and TOON report a sanitized typed init failure with non-zero exit status and do not emit a successful init result

#### Scenario: Standalone recovery remains public
- **WHEN** integrated init leaves a recoverable venv after failure or a user requests an explicit later refresh
- **THEN** `odcli prepare-venv --python TEXT --venv PATH` remains available and retains its existing plan and execution contract

### Requirement: Init and remote configuration preserve secret boundaries

Remote registration, init, and refresh SHALL report only derived credential-key names and SHALL never persist, print, or place a master password in a manifest, plan, process argument, or diagnostic projection.

#### Scenario: Offline registration is secret-free

- **WHEN** a named remote is added or updated in dry-run or normal mode
- **THEN** no network request or secret read is performed and output contains no secret value

### Requirement: `ps` preserves optional remote configuration

The `odcli ps` leaf SHALL load and render a project whose named remote omits `database` without inferring, writing, or otherwise mutating that value. Invalid explicit remote database values SHALL remain rejected by the existing project configuration validation, before rendering or mutation.

#### Scenario: ps renders a remote without a database

- **WHEN** `odcli ps --format json` loads a project whose named remote omits `database`
- **THEN** it succeeds, renders the process result, and leaves the project manifest unchanged

#### Scenario: ps rejects invalid explicit database values

- **WHEN** a project contains an invalid explicit remote database value
- **THEN** project configuration validation rejects it before `ps` renders or mutates anything

### Requirement: Project-aware Git commit accepts verified member selection

`odcli git commit` SHALL accept `--member-id MEMBER_UUID` without `--repo` when the root CLI context resolves an initialized project or registered environment. That form SHALL use project-aware Odoo commit policy, allow `--tag`, preserve root `--project` and `--env UUID` selection, and route the member UUID into the verified host-scoped author/committer environment of the immutable SDK command. `--repo` SHALL continue to require `--member-id` and select explicit-repository mode; `--repo` with `--tag` SHALL remain invalid. `--member-id` SHALL be a Multica member UUID and SHALL NOT be interpreted as a GitLab numeric user ID.

#### Scenario: Project environment commit selects a member

- **WHEN** `odcli --project CORE --env UUID git commit DESCRIPTION --ticket ICODE-91 --tag DOC --member-id MEMBER_UUID --dry-run` resolves an initialized worktree and verified GitLab member
- **THEN** the plan retains the environment checkout, `[DOC] module: ICODE-91 DESCRIPTION`, configured bare ticket URL, and safe verified author/committer name and email without requiring `--repo`

#### Scenario: Project-aware member execution uses the previewed snapshot

- **WHEN** the previewed project-aware member commit is confirmed and its staged tree, worktree identity, and verified identity remain valid
- **THEN** execution runs the same captured `git commit` message and `GIT_AUTHOR_*`/`GIT_COMMITTER_*` values without replanning

#### Scenario: Explicit repository pairing remains strict

- **WHEN** `--repo` is supplied without `--member-id`, or `--repo` and `--tag` are combined
- **THEN** Click returns a usage error before SDK resolution or Git execution

#### Scenario: Member-only mode requires project context

- **WHEN** `--member-id` is supplied without `--repo` but no initialized project or registered environment can be resolved
- **THEN** the command fails before identity lookup or Git execution and does not fall back to generic repository mode

### Requirement: Root project removal CLI

Canonical `odcli remove` and its short alias `odcli rm` SHALL resolve to the same Click command object, callback and parameters. They SHALL require exactly one command-local `--project PATH` or `--project-id ID`, delegate to `OdooClient.projects.remove_command()`, and share the sole `PUBLIC_LEAF_CASES` row whose stable command identifier is `remove` and whose `sdk_primitive` is `projects.remove_command`. Both spellings SHALL accept `--purge`, `--confirm-project`, `--dry-run`, and `--format rich|json|toon`. They SHALL accept `--yes` for shared lifecycle compatibility, but `--yes` SHALL NOT satisfy purge confirmation. Help SHALL present one operation with the alternate spelling; completion, validation, prompt, plan, Rich/JSON/TOON output, stderr and exit behavior SHALL be identical. The CLI SHALL NOT enumerate, stop, unpublish, or delete resources itself, and SHALL NOT add a second callback, renderer, SDK method, inventory row, or machine command id for `rm`.

#### Scenario: Short remove alias preserves one command

- **WHEN** equivalent `odcli remove` and `odcli rm` invocations receive the same arguments and input, including help, completion, dry-run, refusal, forget, or purge paths
- **THEN** they resolve one callback and captured SDK command, produce semantically identical output, prompts, errors and exit codes, and machine envelopes keep `command="remove"`
- **AND** help exposes `rm` only as the alternate spelling of `remove` and `PUBLIC_LEAF_CASES` contains no `rm` row

#### Scenario: Selector exclusivity

- **WHEN** both selectors or neither selector is supplied
- **THEN** Click exits `2` before SDK resolution, prompt, or mutation

#### Scenario: Forget output

- **WHEN** non-purge removal succeeds in any bounded format
- **THEN** one envelope reports the forgotten state and retained resource summary from the typed SDK result

#### Scenario: Rich purge confirmation

- **WHEN** an interactive Rich purge omits `--confirm-project`
- **THEN** CLI displays the captured plan and exact token, reads one token, and passes it to the already captured SDK command without rebuilding the plan

### Requirement: Unified configuration and identity CLI guidance
CLI help and maintained documentation SHALL identify `<ODCLI_USER_ROOT>/.env` as the recommended user dotenv, state process > project > user precedence, identify the former credential dotenv as compatibility-only, and warn that both dotenv files are owner-only and secret. Every command that accepts `--member-id` SHALL explain that the value is the person's Multica account `user_id` returned by `multica workspace member list --output json`, not the membership-row `id`, agent ID, or squad ID; examples SHALL use a public placeholder such as `MEMBER_USER_ID`. Project-aware `git commit --member-id` guidance SHALL include registered native checkouts without a local manifest and SHALL retain `--tag`; MR publication guidance SHALL distinguish configured assignee from GitLab reviewer semantics and state explicit `--assignee` precedence. No help, preview, result, error, or documentation example SHALL include a real token, password, private hostname, personal email, or secret value.

#### Scenario: Help describes unified user dotenv
- **WHEN** relevant database, GitLab credential, or MR publication help/documentation is rendered
- **THEN** it names the recommended user path and precedence without instructing users to duplicate secrets

#### Scenario: Help identifies the Multica member UUID field
- **WHEN** help or maintained documentation for a command accepting `--member-id` is rendered
- **THEN** it names `multica workspace member list --output json` as the lookup command and `user_id` as the required field
- **AND** it explicitly states that the membership-row `id`, agent ID, and squad ID are different identifiers and are not valid substitutes

#### Scenario: Native commit dry-run is safe
- **WHEN** project/environment selection resolves a registered native checkout and `git commit --member-id ... --tag ... --dry-run` succeeds
- **THEN** the bounded plan shows the policy subject plus safe verified author/committer name and email and contains no credential or ambient machine identity

#### Scenario: MR result reports assignee safely
- **WHEN** `odcli-multica gitlab mr publish` applies an explicit or configured assignee
- **THEN** Rich, JSON, and TOON output report the same ID, username, and selection source without calling that user a reviewer

### Requirement: Ticket-based branch rename CLI leaf

The existing `odcli git` group SHALL register `rename-branch TICKET` as a bounded `mutating-or-spawning` leaf. It SHALL use the existing root `--project` and `--env` selectors and exact cwd resolution, delegate only to `GitResource.rename_branch_command()`, accept the established `--dry-run` and Rich/JSON/TOON output options, and SHALL NOT introduce a new top-level group, a Jira/Multica selector, a repository-only parallel implementation, or a second command authority.

#### Scenario: Project selection
- **WHEN** a caller runs `odcli --project PATH git rename-branch ICODE-91`
- **THEN** the command resolves that registered project, delegates the validated ticket to the public SDK primitive, and reports the previous and selected branch names

#### Scenario: Environment selection
- **WHEN** a caller selects an exact registered environment through `--env` or the existing cwd rules
- **THEN** the command renames only that environment checkout's current branch through the same SDK primitive

#### Scenario: Invalid ticket
- **WHEN** `TICKET` does not match the existing tracker-neutral uppercase ticket-key validation
- **THEN** Click returns an actionable usage error before SDK, catalogue, Git, or network inspection

#### Scenario: Dry-run
- **WHEN** the caller supplies `--dry-run`
- **THEN** Rich/JSON/TOON output presents the complete redacted immutable plan and selected name without renaming the branch, changing upstream configuration, or writing catalogue data

#### Scenario: Machine failure
- **WHEN** detached HEAD, unavailable evidence, changed repository state, or a stale name collision prevents rename
- **THEN** JSON/TOON returns the established bounded failure envelope and non-zero exit status without traceback or partial success output

### Requirement: Rename leaf inventory and documentation

The test-owned `PUBLIC_LEAF_CASES` SHALL contain exactly one `git rename-branch` row with `classification = mutating-or-spawning`, required dry-run coverage, `sdk_primitive = GitResource.rename_branch_command`, and an explicit E2E disposition and rationale. CLI characterization, output-mode, architecture, and README inventory contracts SHALL include the leaf without creating a production registry or duplicate matrix.

#### Scenario: Canonical inventory includes rename
- **WHEN** CLI leaf and SDK-first contract tests enumerate registered commands
- **THEN** `git rename-branch` appears exactly once with its public SDK primitive and dry-run metadata

#### Scenario: README matches executable help
- **WHEN** documentation inventory tests compare README markers with the Click command tree
- **THEN** `git rename-branch TICKET` is documented exactly once with project/environment selector and local-only behavior

### Requirement: Expected CLI failures are bounded and actionable

The CLI SHALL classify invalid UTF-8 input and expected local filesystem access failures at the existing command boundary without catching unrelated programming errors. Rich mode SHALL emit a short sanitized reason and a safe next action without traceback. Supported JSON and TOON modes SHALL emit exactly one v1 failure envelope with a stable command-specific error code, sanitized message, and non-zero exit. The boundary SHALL NOT weaken access checks, disclose secret paths or values, or use blanket `except Exception` to suppress unknown faults.

#### Scenario: Invalid exec source is controlled
- **WHEN** `odcli exec` reads a source file containing invalid UTF-8 in Rich, JSON, or TOON mode
- **THEN** the command exits non-zero without traceback, child execution, ANSI in machine stdout, or leaked source bytes, and a machine mode emits exactly one failure document

#### Scenario: Update access denial is controlled
- **WHEN** `odcli update --check` encounters an expected permission denial in its local state path
- **THEN** the command exits non-zero with a sanitized actionable diagnostic or one machine failure document and does not weaken or change the denied permissions

### Requirement: Command help is discoverable and accurate

The root, every group, and every leaf SHALL accept `-h` and `--help` through the common Click context and exit `0` without runtime resolution or mutation. A `-h` token after a literal `--` on a native passthrough command SHALL remain a child argument. Help for `init`, `env create`, `db restore`, `run`, `exec`, and `test` SHALL contain one to three parseable examples and the applicable ordering, selector, input, default/config-source, database-mode, dry-run/read-only/mutation, confirmation, and native/live format constraints. The text SHALL state that integrated `init --venv` is optional and that `prepare-venv` is its explicit refresh/recovery path; it SHALL separately state that owned-checkout `env create --create-venv` is optional. Neither option becomes a new default. Help SHALL explain `exec -` stdin, literal `--` native arguments, and `env show`'s positional selector or cwd behavior without renaming commands or options.

#### Scenario: Short help works throughout the tree
- **WHEN** `-h` is invoked at root, a representative group, and a representative leaf
- **THEN** each prints help, exits `0`, and performs no catalogue, runtime, network, snapshot, or mutation work

#### Scenario: Native child short help is preserved
- **WHEN** a passthrough command receives literal `-- -h`
- **THEN** OdCLI passes `-h` to the child unchanged rather than opening OdCLI help

#### Scenario: Documented examples match registration
- **WHEN** the added examples are parsed or dry-run under isolated fixtures
- **THEN** their options, ordering, selectors, defaults, and safety claims match the registered command and no real mutation occurs

### Requirement: SDK-first inspect command group

The CLI SHALL register `odcli inspect model MODEL`, `odcli inspect field MODEL FIELD`, and `odcli inspect ref XMLID`. Each leaf SHALL use the existing root context order, preserve explicit root `--env` precedence, and delegate to exactly one matching public `OdooInspector` operation. Inspect callbacks SHALL NOT construct Odoo scripts or require an HTTP server.

#### Scenario: Project-context model inspection

- **WHEN** `odcli inspect model res.partner --format json` runs inside an initialized default checkout with no HTTP server
- **THEN** the CLI resolves that project, delegates once to `instance.inspector.model_command("res.partner")`, and returns its bounded result

#### Scenario: Explicit environment field inspection

- **WHEN** `odcli --env ENV inspect field res.partner email --format toon` runs from outside the environment worktree
- **THEN** root environment selection wins and the CLI delegates once to the field inspector for that environment

#### Scenario: Inspect options remain narrow

- **WHEN** inspect help and parser contracts are inspected
- **THEN** no inspect leaf exposes command-local environment selection, dry-run, query/domain, field-value, write, SQL, recursive, or HTTP-server options

### Requirement: Inspect typed output parity and safety

Rich, JSON, and TOON inspect output SHALL project the same frozen SDK fields and missing-object state. Decoded JSON and TOON values SHALL be equal, and Rich SHALL add no registry or record data. Machine stdout SHALL contain one clean document; sanitized diagnostics SHALL remain on stderr. Renderer choice SHALL NOT change execution or exit status.

#### Scenario: Missing object has format parity

- **WHEN** the same missing model, field, or XML ID is inspected in Rich, JSON, and TOON modes
- **THEN** every mode reports `exists=false` with the same nullable metadata and success status
- **AND** decoded JSON and TOON results are equal

#### Scenario: Existing reference does not leak fields

- **WHEN** `odcli inspect ref base.user_admin` is rendered in every format
- **THEN** output is limited to XML ID, existence, model, record ID, and bounded display name
- **AND** it contains no login, password, token, configuration value, arbitrary record value, or callable representation

### Requirement: Canonical inspect leaf inventory

Each inspect leaf SHALL appear exactly once in test-owned `PUBLIC_LEAF_CASES` as bounded read-only with its matching `OdooInspector` SDK primitive, `requires_dry_run=false`, and a focused real-Odoo disposition covering live registry/XML-ID behavior. Production code SHALL NOT add a second command table or import the test inventory.

#### Scenario: Inspect leaves are fully classified

- **WHEN** canonical CLI characterization validates `PUBLIC_LEAF_CASES`
- **THEN** model, field, and ref each have exactly one row, one matching public SDK primitive, no CLI-only reason, no dry-run requirement, and non-empty focused E2E rationale

### Requirement: Opt-in test profile CLI projection

Top-level `odcli test [TARGET] --profile` SHALL pass `profile=true` into the existing `OdooTestSpec` and runner. Executed results SHALL add one profile object with totals and stable ordered entries. Without the option, the decoded field set SHALL remain unchanged and omit `profile`. Non-executed results SHALL NOT fabricate profile values.

#### Scenario: Profile is additive in all formats

- **WHEN** the same successful `odcli test sale --profile` run is rendered as Rich, JSON, and TOON
- **THEN** every mode contains the same totals and entry order from the typed profile, and decoded JSON/TOON results are equal

#### Scenario: Ordinary test result is unchanged

- **WHEN** `odcli test sale` executes without `--profile`
- **THEN** its result contains the pre-change fields and no `profile` key while selection, diagnostics, and exit behavior remain unchanged

#### Scenario: Profile combines with existing selection

- **WHEN** profile is requested with an explicit target or `--changed`
- **THEN** existing option validation and selection semantics remain authoritative and the selected native run alone supplies profile data

#### Scenario: Profile dry-run is one existing test plan

- **WHEN** `odcli test --changed --profile --dry-run --format json` resolves selected addons
- **THEN** the output contains the existing immutable test plan with the profile-aware fixed script, contains no fabricated profile result, and starts no Odoo process

### Requirement: Documentation of bounded diagnostics

README and CLI help SHALL show model, field, XML-ID, and test-profile examples and SHALL state the resolved project/environment context, rollback-only inspection, missing-object rule, native Odoo-stat source, and unprofiled compatibility. Documentation SHALL explicitly exclude arbitrary record inspection, writes, raw SQL, profile history, and custom profiling.

#### Scenario: User guidance states the safety boundary

- **WHEN** a developer reads inspect/test help and the SDK examples
- **THEN** they can run each supported operation and can see that inspection is bounded/read-only and profiling is opt-in/native without inferring a general ORM client or second runner
