# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Shared user-level GreenMail service with `odcli mail up`, `status`, `down`, and per-database `configure` / `--undo`
- Automatic main-project HTTP port assignment with persisted restart reuse,
  explicit-pin conflict guidance, and detached output provenance
- CLI-first project and environment workflows, including changed-test selection,
  module operations, dependency verification, translation export, and VS Code generation
- Manifest-safe module discovery, deterministic dependency planning, optional `msgfmt`
  validation, and staged Odoo Git commit/check/absorb/sync workflows
- Unified `~/.odcli/` user storage with locked, journaled migration and safe retry
  evidence for legacy locations, conflicts, and interrupted stages
- SDK-owned PostgreSQL lifecycle with digest approval, status, start, and stop commands
- Environment database refresh and administrator-password reset workflows
- Typed multi-project monitor snapshots, local headless API, optional dashboard, and pgAdmin launch
- Complete shipped CLI command inventory and public Python SDK examples
- Focused `odcli env show` projection for selected environment details
- Project-local `.odcli/.env` support with owner-only permissions, bounded parsing,
  child-process scoping, and master-password consumption before spawn
- Project-owned runtime summaries in monitor snapshots and the existing dashboard
- Structured Rich/JSON/TOON output for `eval` and `exec`, including captured user output,
  bounded source-aware errors, and truncation state
- Guarded cluster-bound `odcli db rm` with dry-run planning, exact-target session
  termination, confirmation, and post-drop catalogue reconciliation
- Streamed backup acquisition with checksum/size verification, atomic publication,
  interrupt-safe cleanup, and typed retained-artifact failures
- Exact-UUID backup ls/inspect/validate/rm and local database restore workflows,
  including immutable previews, nullable ownership provenance, and admin reset
- Read-only `resource ls` and `resource doctor` projections for retained backups,
  databases, environments, logs, filestores, and owned volumes
- GitHub #61 lifecycle recovery contracts: owned-runtime readiness, direct COPY
  cleanup/retry, compatible aliases, selected process-tree memory, stopped COPY
  replacement, ownership-proven `stop`, deterministic Ticket Allocation,
  versioned applied-settings evidence, and read-only doctor drift diagnosis

### Changed
- Document the supported JSON/TOON usage-error boundary, sanitized expected
  failures, project-scoped `env show` collection, lightweight metadata startup,
  and inherited `-h`/`--help` examples and constraints.
- Make identical Compose init resumable and keep no-op `dry_run` metadata
  truthful; retain exact `incomplete` restore evidence for guarded diagnosis,
  retry, and drop, and synchronize project-owned generated `db_name`/`dbfilter`
  with a successful default switch. User-managed source configs remain
  unchanged, and the documented crash window between atomic file replacements
  remains recoverable by later drift repair.
- Managed foreground and detached runtime stops now validate the immutable,
  secret-free launch identity captured at spawn time; legacy live rows without
  that evidence remain fail-closed with sanitized diagnostics.
- BREAKING: replace the removed `--json` compatibility option with explicit
  leaf-local `--format rich|json|toon`; eligible bounded machine results may use
  typed `--fields` projection only with explicit JSON or TOON
- BREAKING: make `env create`/`env checkout` use tracker-neutral Ticket Allocation
  terminology and canonical short resource spellings (`ls`, `inspect`, and `rm`)
- Add focused environment details, structured doctor remediations, absolute machine
  paths, adaptive Rich presentation, and command-tree shell completion guidance
- Documentation now treats executable command help as the source of truth for exact flags
- Project-context commands resolve registered project runtime data directly without
  fabricating an environment; explicit environment selectors retain precedence
- Bounded CLI failures preserve one v1 envelope across Rich, JSON, and TOON while
  redacting result, output, source, and diagnostic fields
- Process-backed commands now expose bounded progress while JSON/TOON remain one
  progress-free document; transaction finalization and Ctrl-C/retention states are
  represented explicitly
- `env checkout`/`env create` now accept Ticket keys and allocate a
  never-reused branch from local, catalogue, and recorded `origin` evidence;
  `.localhost` browser-session isolation remains outside this release
- `db restore BACKUP_UUID --replace` preserves a stopped COPY environment's
  identity while retaining compensating evidence for safe retry
- Monitor schema v4 names the single platform-selected process-tree value
  `memory_bytes`, and all human/machine/API/dashboard projections use it

### Security
- `.odcli/.env` values never mutate the parent process environment, are scoped only
  to permitted Odoo children, and are never persisted in plans, logs, or fingerprints
- Database deletion refuses protected/default/template targets, revalidates safety
  immediately before mutation, and requires explicit machine-mode consent
- Resource diagnosis preserves unknown ownership and incomplete measurements; backup
  pruning, automatic log rotation, and `postgres destroy` remain separate,
  evidence-gated future changes
- Replacement, stop, and COPY removal revalidate ownership at execution time;
  no port occupant, active session, shared/source database, or stale process is
  implicitly terminated
- Applied-settings fingerprints use normalized semantic inputs after canonical
  redaction; raw credentials, unsafe paths, tracker clients, fetches, and branch
  counters are not persisted or introduced

## [0.1.0] - 2026-07-15

### Added
- `instance.databases` — database operations bound to a specific Odoo instance
- `client.instance(base_url, master_password)` — create an instance by URL
- `client.instance.from_config(path)` — create an instance from `odoo.conf`
- `client.backups` — catalog resource (list, latest, history, validate, delete)
- Persistent backup catalog via SQLite (WAL mode) under `~/.cache/odoo-instance-sdk/`
- ZIP validation (`is_zipfile`, manifest, CRC) and optional `pg_restore` validation
- Audited download with UUID tracking and `.part` files for atomic completion
- `BackupEvent`, `BackupState`, `BackupFormat`, `BackupValidationStatus` enums
- `Database` and `NoBackup` models — `database.backup` provides restore-mapping per database
- `databases.current()` — returns `Database` for the first configured database name
- `databases[n]` — positional indexing from `list()` via `__getitem__`
- Restore-tracking via SQLite `restores` and `database_events` tables (schema v2)
- InstanceConfig fields `db_host`, `db_port`, `db_user`, `db_password` (cluster-key)
- Lazy reconciliation: `list()`/`exists()` detect dropped databases and record events
- Fallback `psql` verification when Odoo database manager is unreachable
- Server lifecycle management (start, stop, status, run, wait_ready)
- Readiness checks via HTTP health endpoint (`/web/health`)
- Local-only guard for destructive operations (restore, drop)

### Removed (breaking)
- `client.database` — use `instance.databases`
- `client.server` — use `instance.start()` and lifecycle methods on `OdooInstance`
- `BackupArtifact` — replaced by `Backup`
- `RemoteInstanceError` — renamed to `NonLocalInstanceError`
- HTTP Basic Auth — `master_pwd` sent only as form field

### Changed (breaking)
- `databases.list()` returns `tuple[Database, ...]` instead of `tuple[str, ...]`
- Catalog schema v2 — `PRAGMA user_version` migration from v0
- `OdooClientConfig` carries only `executable`, `backups_directory` (optional) and `http_timeout_seconds`; each `OdooInstance` provides its own `base_url` and master password
- Process registry shared across instances on `OdooClient`
- `warn_if_cleartext_auth` → `warn_if_cleartext_secret`

### Security
- `master_pwd` and `db_password` are never in `repr`, exception messages, or logs
- Destructive operations (`restore`, `drop`) guarded by `NonLocalInstanceError`
- `MasterPasswordRequiredError` raised early when password is missing
- Backup filenames start with the backup UUID; paths contained within the destination directory
- HTTP interface defaults to loopback only
- Cleartext warning fires once per process when master password is sent over HTTP to non-local hosts
- Path-traversal protection in backup() — database name validated
- `master_pwd` redacted from `DatabaseError.body`
- Catalog file and WAL/SHM sidecars are `chmod 0600`
