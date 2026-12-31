## Purpose

Provisioning, ownership, and cleanup of isolated development environments bound to a Git worktree, Python interpreter, generated Odoo config, and catalog audit.
## Requirements
### Requirement: `DevelopmentEnvironment` public type

`DevelopmentEnvironment` MUST быть `msgspec.Struct` с `frozen=True, forbid_unknown_fields=True` и представлять provisioning record: worktree/config, reused-or-owned Python binding, port, DB ownership и cleanup audit.

Минимальные поля:

- `id: uuid.UUID`
- `name: str`
- `repository_root: str`
- `git_common_dir: str`
- `branch: str`
- `base_ref: str`
- `worktree_path: str`
- `generated_config_path: str`
- `python_environment_path: str`
- `python_environment_owned: bool`
- `dependency_lock_path: str`
- `http_interface: str`
- `http_port: int`
- `db_mode: EnvironmentDatabaseMode`
- `source_db_name: str | None`
- `target_db_name: str | None`
- `backup_id: uuid.UUID | None`
- `state: EnvironmentState`
- `created_at: datetime`
- `last_used_at: datetime | None`
- `removed_at: datetime | None`
- `last_error: str | None` — sanitized and length-limited

`DevelopmentEnvironment` MUST NOT содержать методов с side effects. Git/worktree/remove живут на `EnvironmentResource`, не на модели.

#### Scenario: Frozen provisioning record

- **WHEN** `DevelopmentEnvironment` constructed from catalog row
- **THEN** все поля immutable, mutation требует новой записи через `EnvironmentResource`

### Requirement: `EnvironmentState` enum

`EnvironmentState` MUST быть `enum.StrEnum` со значениями:

- `CREATING = "creating"`
- `READY = "ready"`
- `FAILED = "failed"`
- `REMOVING = "removing"`
- `CLEANUP_FAILED = "cleanup_failed"`
- `REMOVED = "removed"`

#### Scenario: State transitions

- **WHEN** checkout starts → `creating`; postconditions met → `ready`; checkout fails + full rollback → `failed`; partial cleanup → `cleanup_failed`; all owned artifacts gone → `removed`

### Requirement: `EnvironmentDatabaseMode` enum

`EnvironmentDatabaseMode` MUST быть `enum.StrEnum` со значениями:

- `SHARED = "shared"`
- `COPY = "copy"`

COPY ownership depends on `db_copy_strategy`. Strategy `backup` owns the target database and `backup_id`. Strategy `template` owns the target database and the recorded `target_filestore_path`, and its `backup_id` MUST stay empty.

#### Scenario: Shared mode

- **WHEN** `db_mode = SHARED`
- **THEN** environment не владеет БД, `remove` не может `drop()` source DB

#### Scenario: Copy mode

- **WHEN** `db_mode = COPY` and the strategy is `backup`
- **THEN** environment владеет target DB and `backup_id`, and `remove` drops that target DB

#### Scenario: Template copy mode

- **WHEN** `db_mode = COPY` and the strategy is `template`
- **THEN** environment owns the target DB and recorded filestore path, `backup_id` is empty, and `remove` drops only that recorded target

### Requirement: `EnvironmentCheckoutOptions` public type

`EnvironmentCheckoutOptions` MUST be a `msgspec.Struct` with `frozen=True` and these fields:

- `base_ref: str | None = None`
- `name: str | None = None`
- `config_path: Path | None = None`
- `db_mode: EnvironmentDatabaseMode = EnvironmentDatabaseMode.SHARED`
- `db_copy_strategy: DatabaseCopyStrategy = DatabaseCopyStrategy.BACKUP`
- `source_database: str | None = None`
- `target_database: str | None = None`
- `odoo_bin: Path | None = None`
- `python: str | Path | None = None`
- `create_venv: bool = False`
- `http_port: int | None = None`
- `hash_lock: Path | None = None`
- `hash_lock_sha256: str | None = None`

`DatabaseCopyStrategy` MUST be a `StrEnum` with `BACKUP = "backup"` and `TEMPLATE = "template"`. `base_ref` is the explicit per-call override; when it is `None`, checkout SHALL use `ProjectConfig.default_base_ref`, then `HEAD`. `source_database is not None` SHALL record explicit caller intent for the legacy-unknown provenance exception even when it equals the configured project default.

`create_venv` SHALL default to `false` and SHALL NOT come from a project manifest, VS Code profile, or cwd inference; only explicit `--create-venv` on the current checkout enables it. `hash_lock` and `hash_lock_sha256` SHALL default to `None`, SHALL be accepted only as a pair with `create_venv=True`, and SHALL NOT come from a manifest, profile, environment variable, or cwd inference. Checkout SHALL validate the pair, canonical regular-file path, lowercase SHA-256, and matching file bytes while constructing its immutable command and SHALL revalidate the digest immediately before the dependency process step.

`db_copy_strategy` SHALL default to `backup`. It SHALL be meaningful only for `db_mode=copy`. `shared` checkout SHALL reject `template`.

#### Scenario: Default shared checkout

- **WHEN** `EnvironmentCheckoutOptions()` is used unchanged and the project has no default base
- **THEN** `db_mode=SHARED`, `db_copy_strategy=BACKUP`, `create_venv=False`, `hash_lock=None`, `hash_lock_sha256=None`, and the effective base SHALL be `HEAD`

#### Scenario: Explicit source records legacy opt-in

- **WHEN** options explicitly contain `source_database="legacy_db"`
- **THEN** checkout MAY apply the warned unknown-provenance exception for that exact database

#### Scenario: Checkout hash-lock validation fails closed

- **WHEN** checkout receives only one paired input, a malformed or mismatched digest, a non-regular/unreadable path, or hash-lock inputs without `create_venv=True`
- **THEN** command construction SHALL fail before Git, uv, filesystem, catalogue, database, or environment mutation

#### Scenario: Checkout dry-run uses the immutable hash-lock plan

- **WHEN** public checkout dry-run receives a valid lock pair with `create_venv=True`
- **THEN** it SHALL expose the sanitized captured `uv pip sync --require-hashes` step and matching lock digest without spawning a process or changing any resource
- **THEN** later execution of that captured command SHALL consume the same argv, cwd, digest, and action order rather than rebuilding them

#### Scenario: Default copy strategy is backup

- **WHEN** checkout options select `db_mode=copy` and omit `db_copy_strategy`
- **THEN** the captured plan uses strategy `backup`

### Requirement: `EnvironmentResource` public API

`EnvironmentResource` MUST be exposed as `OdooClient.environments` and provide:

```python
def checkout(
    self,
    project: ProjectConfig | Path,
    branch: str,
    *,
    options: EnvironmentCheckoutOptions = EnvironmentCheckoutOptions(),
) -> DevelopmentEnvironment: ...


def sync_python(
    self,
    selector: EnvironmentSelector,
    *,
    upgrade: bool = False,
    hash_lock: Path | None = None,
    hash_lock_sha256: str | None = None,
) -> DevelopmentEnvironment: ...


def sync_python_command(
    self,
    selector: EnvironmentSelector,
    *,
    upgrade: bool = False,
    hash_lock: Path | None = None,
    hash_lock_sha256: str | None = None,
) -> Command[DevelopmentEnvironment]: ...


def get(self, selector: EnvironmentSelector) -> DevelopmentEnvironment: ...


def list(
    self,
    *,
    project: ProjectConfig | Path | None = None,
    include_removed: bool = False,
) -> list[DevelopmentEnvironment]: ...


def remove(self, selector: EnvironmentSelector) -> None: ...
```

Selector SHALL be a UUID or exact name (`str | DevelopmentEnvironment`); ambiguity SHALL be an error. `history()` and `list(verify=)` SHALL NOT enter the public API. Events SHALL remain in the catalogue and `doctor` SHALL read them internally. Git, uv, `fcntl.flock`, hash/digest validation, and generated configuration SHALL remain internal implementation of `EnvironmentResource`, not a public module.

`sync_python()` SHALL delegate to `sync_python_command(...).run()` with the same arguments. Checkout convenience methods SHALL consume the command captured from their `EnvironmentCheckoutOptions`; no public convenience method or CLI adapter SHALL rebuild hash-lock argv, cwd, environment, digest evidence, or action order.

#### Scenario: Checkout returns DevelopmentEnvironment

- **WHEN** `client.environments.checkout(project, "feat/x")` succeeds
- **THEN** it SHALL return a `DevelopmentEnvironment` with `state=READY`

#### Scenario: Selector ambiguity is error

- **WHEN** `client.environments.get("feat")` matches two environments by name
- **THEN** it SHALL raise `EnvironmentConflictError` with details

#### Scenario: Sync convenience and command signatures agree

- **WHEN** callers pass the same selector, upgrade value, and hash-lock pair to `sync_python()` and `sync_python_command()`
- **THEN** both SHALL represent the same public operation and `sync_python()` SHALL execute the exact command snapshot returned by its command sibling

#### Scenario: Legacy public calls retain defaults

- **WHEN** an existing caller omits both new keyword arguments or constructs default checkout options
- **THEN** source compatibility and existing dependency behavior SHALL be preserved with both hash-lock values equal to `None`

### Requirement: Prohibited public types

SDK MUST NOT добавлять public:

- `GitWorktree`
- `PythonVenv`
- `LockManager`
- `ModuleResource`
- `TranslationResource`
- environment-specific process wrapper
- interfaces/factories/repositories для единственной SQLite-реализации
- второй catalog file

Catalog остаётся internal persistence primitive; resource возвращает typed `msgspec.Struct` models.

#### Scenario: No public GitWorktree

- **WHEN** user imports `odoo_instance_sdk`
- **THEN** `GitWorktree` не доступен; worktree управляется только через `EnvironmentResource`

### Requirement: `OdooClient.environments` facade

`OdooClient` MUST expose `environments: EnvironmentResource` наравне с `instance` и `backups`. Catalog открывается internally и не экспортируется как `client.catalog`.

```text
OdooClient
├── instance          # InstanceFactory
├── backups           # BackupResource
└── environments      # EnvironmentResource
```

`EnvironmentResource.list()` остаётся источником environment rows для SDK callers. `EnvironmentMonitor` reads `BackupCatalog.list_environments` / `list_environment_runtimes` directly (via `get_catalog_path()` or injected `catalog_path`) and MUST NOT reimplement catalog schema or scan the filesystem. `odcli env list` SHALL call `EnvironmentResource.checkout_inventory_command()` (or its `checkout_inventory()` convenience), which delegates to the monitor projection without duplicating snapshot logic. `odcli monitor` and `odcli ps` consume raw `EnvironmentMonitor.snapshot()` / `processes_command()` respectively. `EnvironmentResource` does not grow runtime methods beyond the checkout-inventory delegate; `environment_runtime` is catalog-internal.

#### Scenario: Three facades

- **WHEN** `OdooClient` constructed
- **THEN** `client.instance`, `client.backups`, `client.environments` доступны; `client.catalog` отсутствует

### Requirement: Public errors

Public errors для environment operations MUST be limited to:

- existing `ConfigError`
- `EnvironmentNotFoundError`
- `EnvironmentConflictError(code, details)`

Selector не выбирается по recency и не выбирается по «единственному ready».

#### Scenario: Environment not found

- **WHEN** `client.environments.get(uuid)` для несуществующего ID
- **THEN** `EnvironmentNotFoundError`

#### Scenario: Environment conflict

- **WHEN** checkout для repo+branch с уже active environment
- **THEN** `EnvironmentConflictError` с code и details

### Requirement: Catalog current-runtime record (schema v8 → v9)

Catalog MUST хранить одну current runtime-запись на environment в таблице `environment_runtime`. The first Alembic revision SHALL create this table as part of the complete current schema. Sequential `PRAGMA user_version` v8→v9 and `CURRENT_SCHEMA_VERSION = 9` SHALL NOT remain as a production migration ledger.

`BackupCatalog` MUST предоставлять read-only `list_environments_with_runtimes()` returning each environment and its current runtime from one SQLite read snapshot using two SELECTs in that transaction, plus `get_environment_runtime()` and `list_environment_runtimes()` for their explicit read-only callers, and write `upsert_environment_runtime(...)` / `clear_environment_runtime(environment_id)` (только из `run_foreground` and the detached launch command that persists runtime identity).

Collector (`EnvironmentMonitor`) reads runtime rows read-only. PID safety: collector считает process живым только при `psutil.Process(pid).create_time() == recorded_create_time` и `psutil.pid_exists(pid)`; mismatch → `runtime.state="stopped"`.

#### Scenario: Migration adds runtime table

- **WHEN** a fresh catalogue is created or a known alpha catalogue is stamped
- **THEN** `environment_runtime` table exists, environments without a live process have no runtime row, and no `PRAGMA user_version` step runs

#### Scenario: Upsert is one-row-per-environment

- **WHEN** `upsert_environment_runtime(env_id, ...)` is called twice for the same environment
- **THEN** one row exists with the latest values (no duplicates)

#### Scenario: Collector reads runtime read-only

- **WHEN** `EnvironmentMonitor.snapshot()` runs
- **THEN** its aggregate catalog read is read-only; collector never calls `upsert`/`clear`

#### Scenario: Collector reads one aggregate snapshot

- **WHEN** `EnvironmentMonitor.snapshot()` runs
- **THEN** it calls `list_environments_with_runtimes()` once and never calls `upsert`/`clear`

### Requirement: Operation locks

SDK MUST NOT держать SQLite transaction во время Git/uv/Odoo/DB operations. На Unix MUST использоваться stdlib `fcntl.flock(fd, LOCK_SH|LOCK_EX|LOCK_NB)` над deterministic files в `user_state_dir("odoo-instance-sdk")/locks`:

- один catalog-migration lock;
- project+branch provisioning lock для checkout до появления environment ID;
- один per-environment lock.

`run` и interactive shell получают `LOCK_SH` (shared readers). `sync` и `remove` — `LOCK_EX` (exclusive writers). Conflict — fail-fast. Kernel освобождает lock при normal exit и SIGKILL, поэтому stale-lock protocol, break command, PID recovery не нужны; lock file может оставаться как безвредный inode.

Lock files и `flock` MUST быть internal implementation `EnvironmentResource`/instance runtime, не public module и не CLI `LockManager`. CLI MUST NOT acquire or call lock API; locks берутся внутри SDK methods (`checkout`/`sync_python`/`remove`/`run_foreground`/`shell`).

Lock защищает только SDK-managed artifacts, не PostgreSQL transactions или external processes. Windows locking откладывается до фактического требования поддержки Windows.

#### Scenario: Exclusive lock for checkout

- **WHEN** checkout acquires project+branch provisioning lock
- **THEN** concurrent checkout для same repo+branch fails fast (LOCK_NB)

#### Scenario: Shared lock for run

- **WHEN** `odcli run` acquires per-environment lock
- **THEN** lock is `LOCK_SH`; concurrent `run`/`shell` allowed; concurrent `sync`/`remove` fail-fast

#### Scenario: Auto-release on SIGKILL

- **WHEN** process holding lock killed by SIGKILL
- **THEN** kernel releases lock; no stale-lock protocol needed

### Requirement: Checkout preflight

До любых изменений `checkout` MUST:

1. Найти repository root и git common dir через Git CLI.
2. Проверить `git`, `uv`, ref/branch, config/Odoo paths и Python mode. Default требует существующий venv interpreter; без него checkout ошибается с подсказкой `--create-venv`.
3. Проверить, что active environment для этой пары repository + branch ещё не существует.
4. Разрешить source DB и target DB до создания артефактов.
5. Для `copy` проверить локальность source instance, master password и отсутствие target DB.

Dirty основной checkout MUST NOT блокировать создание worktree и MUST NOT изменяться командой.

#### Scenario: Missing venv interpreter

- **WHEN** default checkout не находит existing venv interpreter
- **THEN** checkout ошибается с подсказкой `--create-venv`

#### Scenario: Dirty main checkout не блокирует

- **WHEN** main checkout имеет uncommitted changes
- **THEN** worktree создаётся, main checkout не изменяется

#### Scenario: Active environment already exists

- **WHEN** checkout для repo+branch, где уже active environment
- **THEN** `EnvironmentConflictError`

### Requirement: Worktree placement

Worktree MUST храниться в пользовательском data directory:

```text
<platformdirs.user_data_dir("odoo-instance-sdk")>/environments/
└── <repo-key>/
    └── <environment-id>/
        ├── worktree/
        ├── venv/              # only with --create-venv
        ├── requirements.lock
        └── odoo.conf
```

`repo-key` MUST включать безопасный slug и короткий hash от canonical git common dir, чтобы одинаковые имена репозиториев не конфликтовали.

#### Scenario: Repo-key collision avoidance

- **WHEN** два разных репозитория с одинаковым именем "odoo-project"
- **THEN** их `repo-key` отличаются из-за hash от canonical git common dir

### Requirement: Worktree branch rules

Worktree branch handling MUST follow these rules:

- Существующая локальная branch подключается через `git worktree add`.
- Единственная подходящая remote branch создаёт tracking branch.
- Отсутствующая branch создаётся от `--base`.
- Branch, уже checkout-нутая в другом worktree, вызывает понятную ошибку.
- Никакого `--force`, `-B`, reset или удаления существующего worktree.
- Состояние читается через стабильный `git worktree list --porcelain -z`.

#### Scenario: Existing local branch

- **WHEN** checkout branch `feat/x`, которая существует locally
- **THEN** `git worktree add` подключает существующую branch

#### Scenario: Branch checked out elsewhere

- **WHEN** checkout branch `feat/x`, уже checked out в другом worktree
- **THEN** понятная error, no `--force`

### Requirement: System Git via subprocess

Использовать системный Git через `subprocess.run([...], shell=False)`. GitPython, Dulwich и pygit2 для этого scope не нужны. Git CLI, porcelain parsing и worktree paths MUST NOT экспортироваться как public module: это internal adapter `EnvironmentResource`.

#### Scenario: No shell invocation

- **WHEN** `EnvironmentResource` вызывает Git
- **THEN** `subprocess.run` с `shell=False`, args как list

### Requirement: Generated `odoo.conf`

For a new isolated environment, the generated `odoo.conf` SHALL include an environment-owned `logfile = <environment-root>/odoo.log` and the file SHALL be created together with the other environment artifacts. For an old or partial isolated config without `logfile`, the same fallback SHALL apply: `odoo.log` next to the effective config is chosen and created before detached spawn. A full self-contained `init` SHALL set `data_dir` to the absolute `{project_root}/.odcli/filestore` in the generated `odoo.conf`.

#### Scenario: Atomic 0600 config

- **WHEN** generated config записывается
- **THEN** atomic write (`os.replace`), права `0600`, исходный config не изменяется

#### Scenario: Source logfile rewritten to env-owned path

- **WHEN** source `odoo.conf` contains `logfile = /tmp/shared.log`
- **THEN** generated config has an absolute `logfile` under the environment root and the source file is unchanged; the log file itself is not created

#### Scenario: Absent logfile preserved

- **WHEN** source `odoo.conf` has no `logfile`
- **THEN** generated config also has no `logfile`

#### Scenario: Repo-local addons rebased

- **WHEN** `addons_path` содержит repo-local entry `./addons`
- **THEN** generated config содержит rebased path внутри worktree

#### Scenario: External Odoo core preserved

- **WHEN** `addons_path` содержит external `/opt/odoo/addons`
- **THEN** generated config сохраняет `/opt/odoo/addons` без изменений

#### Scenario: new environment gets an owned logfile

- **WHEN** a new isolated environment is created
- **THEN** its generated `odoo.conf` contains `logfile = <environment-root>/odoo.log` and the file is created with the other artifacts

#### Scenario: old environment without logfile uses fallback

- **WHEN** an old isolated environment without `logfile` runs detached
- **THEN** the same fallback chooses `odoo.log` next to its effective config and creates it before spawn

#### Scenario: self-contained init records data_dir

- **WHEN** a full self-contained `init` runs
- **THEN** the generated `odoo.conf` contains `data_dir` set to the absolute `{project_root}/.odcli/filestore`

### Requirement: Checkout filestore binding follows project ownership

Checkout SHALL resolve filestore provenance while building its immutable plan. WHEN the selected project declares OdCLI-managed Compose PostgreSQL, THEN both `shared` and `copy` checkout plans SHALL carry the verified absolute `{project_root}/.odcli/filestore` path and generated `odoo.conf` SHALL set `data_dir` to that path. WHEN the project does not declare managed Compose PostgreSQL, THEN checkout SHALL NOT invent a project-owned binding and SHALL preserve any explicit source `data_dir`. Checkout SHALL NOT copy, migrate, delete, or claim ownership of a shared source filestore as part of this binding.

#### Scenario: Legacy Compose source config in shared mode

- **WHEN** a managed Compose project performs `shared` checkout from a source configuration that omits `data_dir`
- **THEN** checkout writes the verified absolute `{project_root}/.odcli/filestore` path before recording the environment as `READY`

#### Scenario: Managed Compose copy uses the project binding

- **WHEN** a managed Compose project performs `copy` checkout
- **THEN** the generated environment configuration contains the same verified absolute `{project_root}/.odcli/filestore` path used by the main project

#### Scenario: External source binding is preserved

- **WHEN** a project without managed Compose PostgreSQL performs checkout from a source configuration with an explicit `data_dir`
- **THEN** the generated environment configuration preserves that exact source binding and does not substitute an environment-owned or project-owned path

#### Scenario: Unsafe managed binding fails before readiness

- **WHEN** a managed Compose checkout cannot verify the canonical project-owned `data_dir` as a contained non-symlink directory path
- **THEN** checkout fails before creating durable checkout state and SHALL NOT record the environment as `READY`

#### Scenario: Shared ownership remains unchanged

- **WHEN** a managed Compose environment is checked out in `shared` mode and later removed
- **THEN** the environment does not own, copy, migrate, delete, or drop the source database or its project filestore

### Requirement: DB name validation for copy

Для любого `copy` source/target DB name MUST быть безопасным Odoo filestore component:

- UTF-8 length ≤63 bytes;
- regex `[A-Za-z0-9_][A-Za-z0-9_.-]*`;
- не `.`/`..`;
- slash, backslash, NUL и absolute/path syntax запрещены.

До DB/filesystem mutation SDK MUST canonicalize exact `<data_dir>/filestore/<db-name>`, доказать containment под resolved filestore root и отсутствие escaping symlinks. Эти проверки дополняют PostgreSQL identifier quoting.

#### Scenario: Valid DB name

- **WHEN** target DB name `comerta_cmrt_123`
- **THEN** validation passes

#### Scenario: Path traversal blocked

- **WHEN** target DB name `../etc/passwd`
- **THEN** validation rejects, checkout aborts

### Requirement: `shared` DB mode

`shared` mode MUST follow these rules:

- backup и restore не выполняются;
- generated config указывает на исходную БД;
- environment не владеет этой БД;
- `remove` не имеет права вызывать `drop()` для исходной БД;
- результат явно предупреждает, что код/process изолированы, а БД и filestore — нет.

#### Scenario: Shared checkout

- **WHEN** `checkout --db-mode shared`
- **THEN** generated config → source DB, `backup_id=None`, `target_db_name=None`, warning о неизолированной БД

### Requirement: `copy` DB mode

COPY mode MUST select exactly one source for strategy `backup`: existing local source database, explicit named remote, or exact catalog backup UUID. The default local-source `backup` path MUST create a ZIP with filestore through the existing backup operation and record environment ownership. It MUST require a reachable local source HTTP endpoint; arbitrary remote URLs in a local source config remain rejected. The existing caller-owned local-archive restore source SHALL NOT become a fourth COPY checkout input. Strategy `template` is not a ZIP source and MUST follow `checkout-template-clone` instead of creating a backup id.

The explicit remote path MUST download through named-source preparation and retain that backup independently of environment ownership. The retained-backup path MUST skip source HTTP/download entirely. Both SHALL restore to the configured local project cluster, not the remote cluster. All `backup` paths MUST create a new target with copied filestore and neutralization, verify target existence and neutralization before ready, and never overwrite/reuse an existing target on retry.

Before creating owned checkout artifacts, every `backup` COPY source SHALL use the existing preflight target lookup and SHALL reject an existing target with `DatabaseAlreadyExistsError`. During `backup` execution, the checkout coordinator SHALL consume the immutable `database.restore.exists-before` step exactly once immediately before restore and SHALL consume `database.restore.exists-after` exactly once after restore. Selected catalog backups and named remotes SHALL NOT perform an additional nested target lookup that aliases either planned restore probe. Dry-run and execution SHALL use the same ordered command snapshot and SHALL NOT add a third existence probe or a source-specific execution context.

#### Scenario: Copy checkout success

- **WHEN** local COPY checkout selects strategy `backup`, an available local source, and a new target
- **THEN** it records an owned backup, restores and neutralizes the target and marks ready after postconditions

#### Scenario: Source Odoo unavailable

- **WHEN** local COPY strategy `backup` requires an unavailable source HTTP endpoint
- **THEN** checkout fails with auditable recovery state and can be cleaned through existing removal

#### Scenario: Remote source Odoo refused

- **WHEN** the local-source `backup` path receives a non-local source HTTP endpoint without a named remote selector
- **THEN** checkout rejects it under the existing local-only constraint

#### Scenario: Explicit named remote source

- **WHEN** COPY strategy `backup` explicitly selects a configured remote
- **THEN** only backup acquisition contacts that remote, and target mutation remains local

#### Scenario: Selected backup consumes the planned probes once

- **WHEN** COPY checkout executes strategy `backup` from an available catalog backup into an absent target
- **THEN** it consumes `database.restore.exists-before` once, restores the selected backup, consumes `database.restore.exists-after` once, and reaches the established ready result
- **THEN** its successful dry-run and execution use the same immutable ordered plan without duplicate consumption

#### Scenario: Named remote uses the coordinator-owned probes

- **WHEN** COPY checkout executes strategy `backup` from an explicitly named remote into an absent local target
- **THEN** backup acquisition is followed by the same single coordinator-owned before/after restore probe pair without a nested existence call consuming either step early

#### Scenario: Existing target remains protected

- **WHEN** any COPY source resolves to a target database that already exists during artifact-free preflight
- **THEN** checkout raises `DatabaseAlreadyExistsError` before restore or template clone and does not overwrite the target or mutate the selected/borrowed backup

### Requirement: `--source-db` inference

Local-source checkout SHALL infer the source only when the Odoo config contains exactly one database; missing or multiple names in COPY mode SHALL require explicit `--source-db`. An explicit remote selector SHALL use that profile's database instead; an exact backup UUID SHALL use its catalog provenance. Those explicit inputs SHALL NOT require or infer a local source database and SHALL reject a simultaneous local source option.

#### Scenario: Single db_name inferred

- **WHEN** local-source checkout has exactly one configured database
- **THEN** it is inferred as the source

#### Scenario: Multiple db_names without flag — error

- **WHEN** local-source checkout has multiple configured databases and no explicit source
- **THEN** it fails with guidance to supply `--source-db`

#### Scenario: Empty db_name in copy mode without flag — error

- **WHEN** local-source COPY has neither configured nor explicit source database
- **THEN** it fails before target mutation

#### Scenario: Offline retained backup

- **WHEN** COPY selects an exact backup UUID without a configured local source database
- **THEN** it resolves the source from catalog provenance without requesting `--source-db` or contacting source Odoo

### Requirement: `--target-db` safe default

`--target-db NAME` default: safe `<source>_<branch>_<short-hash>`. Default name MUST pass DB name validation (requirement выше).

#### Scenario: Auto-generated target name

- **WHEN** `checkout --db-mode copy --source-db comerta` для branch `feat/CMRT-123` без `--target-db`
- **THEN** `target_db_name` = safe slug из source, branch и short-hash, passes validation

### Requirement: Checkout creates environment in `creating` before artifacts

`DevelopmentEnvironment` row MUST создаваться в catalog со `state=creating` ДО создания первого owned artifact. Exact owned paths/names MUST фиксироваться в columns до создания.

При checkout failure выполняется best-effort cleanup только уже созданных и доказанно owned artifacts:

- Если rollback полный → environment остаётся `failed` только как audit row.
- Если неполный → `cleanup_failed` и виден в обычном `list`.

Повторный checkout для уже active repo+branch MUST возвращать существующее matching environment либо `EnvironmentConflictError`; дубликат не создаётся.

#### Scenario: Environment row before worktree

- **WHEN** checkout starts
- **THEN** `environments` row created with `state=creating`, exact paths fixed in columns, BEFORE `git worktree add`

#### Scenario: Full rollback on failure

- **WHEN** checkout fails и все created owned artifacts successfully cleaned up
- **THEN** environment state = `failed`, audit row remains

#### Scenario: Partial rollback → cleanup_failed

- **WHEN** checkout fails и some owned artifacts cannot be cleaned up
- **THEN** environment state = `cleanup_failed`, visible in `env list`, retryable `remove`

### Requirement: Port auto-allocation during checkout

Если `--http-port` не указан, checkout MUST автоматически выбирать свободный port:

1. Диапазон автоматического выбора HTTP-портов — `8000–9000` включительно. Если `preferred_http_port` из manifest находится внутри диапазона, сначала проверить его. Если preferred отсутствует, сначала проверить Odoo default `8069`. Preferred вне диапазона игнорируется.
2. Если первая попытка неуспешна, проверить весь диапазон по возрастанию, пропуская уже проверенный порт. Порт MUST быть свободен по catalog, project manifests, generated configs и live `probe_address(http_interface, port)`.
3. Только после исчерпания кандидатов вернуть `EnvironmentConflictError` с code `no_free_port` и сообщением `No available HTTP port in automatic allocation range 8000–9000; all candidates are allocated or unavailable. Pass --http-port explicitly.`
4. Явный `--http-port` MUST проверяться отдельно: без ограничения автоматическим диапазоном и без замены другим портом. Занятый или недоступный явный порт возвращает `port_in_use`.
5. Свободный port автоматически выбирается только во время checkout до первого запуска.

Port registry не гарантирует OS-level reservation между checkout и run. Повторная `socket.bind()`-проверка перед process start обязательна.

#### Scenario: Auto-allocated port

- **WHEN** `checkout` без `--http-port` и port 8069 свободен и не зарезервирован для auxiliary restore
- **THEN** `http_port = 8069` записан в environment

#### Scenario: Full-range fallback on occupied port

- **WHEN** `checkout` без `--http-port` и port 8069 занят, 8000 свободен
- **THEN** `http_port = 8000` записан в environment

#### Scenario: Preferred port within automatic range

- **WHEN** `preferred_http_port = 8168`, `--http-port` не указан и 8168 свободен
- **THEN** checkout выбирает 8168 до остальных кандидатов
- **WHEN** 8168 занят или зарезервирован, а 8000 свободен
- **THEN** checkout выбирает 8000

#### Scenario: Preferred port outside automatic range

- **WHEN** preferred находится вне `8000–9000` и `--http-port` не указан
- **THEN** checkout ищет только в полном автоматическом диапазоне, начиная с 8000

#### Scenario: Automatic range boundaries and exhaustion

- **WHEN** единственный свободный кандидат — 8000 или 9000
- **THEN** checkout выбирает этот порт
- **WHEN** все кандидаты заняты или недоступны
- **THEN** checkout возвращает `no_free_port` только после исчерпания всего диапазона

#### Scenario: Explicit port outside automatic range

- **WHEN** указан `--http-port 19069`
- **THEN** checkout проверяет только 19069 и выбирает его, если он свободен
- **THEN** занятый или недоступный 19069 возвращает `port_in_use` без автоматической замены

#### Scenario: Auto-allocated port must be unique

- **WHEN** `checkout` без `--http-port` и выбранный port уже allocated to another active environment
- **THEN** checkout пробует следующий port; `EnvironmentConflictError` если все заняты

### Requirement: Python environment reuse

Default checkout переиспользует interpreter из project manifest/`--python`. Он MUST exist и report virtual-env prefix; его location может быть external, он регистрируется как `owned=false` и NEVER удаляется SDK.

Только `--create-venv` выполняет `uv venv <environment-root>/venv --python <selector>` и регистрирует artifact как `owned=true`.

`create_venv` default всегда `false` и не может прийти из project manifest, VS Code profile или cwd inference: только explicit `--create-venv` текущего checkout.

#### Scenario: Reuse existing venv

- **WHEN** default checkout с existing project venv
- **THEN** `python_environment_owned=false`, venv never deleted by SDK

#### Scenario: Create owned venv

- **WHEN** `checkout --create-venv --python 3.12`
- **THEN** `uv venv` создаёт venv under environment root, `python_environment_owned=true`

### Requirement: Dependency compilation

Without explicit hash-lock inputs, the shared project dependency inputs in both managed Python modes SHALL be compiled by one `uv pip compile` into the environment-owned `requirements.lock`.

During checkout, `uv pip compile` SHALL receive `--python <target-python>`, where `<target-python>` is the exact resolved interpreter passed to the immediately following dependency installation step: the recorded project interpreter for a reused environment or the interpreter inside the newly created owned venv. The immutable checkout plan and its dry-run projection SHALL expose this same target without resolving or rebuilding it at execution time.

- reused venv: `uv pip install --python <project-python> -r <lock>` SHALL preserve unrelated project tools;
- owned venv: `uv pip sync --python <environment-python> <lock>` SHALL provide isolation;
- uv writes SHALL be serialized by `flock` on the canonical Python-environment path;
- repository-local dependency files SHALL be rebased into the worktree, and the lock/fingerprint SHALL refer to that worktree;
- `env sync --upgrade` SHALL update pins, regular sync SHALL preserve them, and a failed compile SHALL NOT replace a valid lock;
- `run` and `shell` SHALL NOT call `sync_python`; only checkout and `env sync` SHALL write the managed lock/venv, while `doctor` and `deps verify` report drift.

When paired `hash_lock` and `hash_lock_sha256` inputs are supplied for an owned environment, checkout and `env sync` SHALL replace the discovery/compile branch with the hash-verified `uv pip sync --require-hashes` branch defined below. Hash-lock mode SHALL NOT rewrite the reviewed lock or fall back to compilation or installation.

Runtime prefix SHALL always be `[recorded-python, odoo-bin]`. Managed-environment `uv venv`, dependency argv construction, execution, and fingerprinting SHALL remain internal implementation of the existing environment resource rather than a new public managed-venv module; the primary-checkout operation SHALL reuse only the minimum shared uv step construction and SHALL NOT add catalog lifecycle.

#### Scenario: Checkout compiles for reused Python

- **WHEN** checkout reuses an existing project virtual environment and compiles discovered dependency inputs
- **THEN** its compile and install steps SHALL both contain `--python` with the exact recorded project interpreter

#### Scenario: Checkout compiles for owned Python

- **WHEN** checkout creates an owned virtual environment and compiles discovered dependency inputs
- **THEN** its compile and sync steps SHALL both contain `--python` with the exact interpreter inside that owned environment

#### Scenario: Failed compile keeps valid lock

- **WHEN** `uv pip compile` fails in legacy mode and a valid `requirements.lock` already exists
- **THEN** the valid lock SHALL NOT be replaced and synchronization SHALL continue with that lock

#### Scenario: Hash-lock mode bypasses compilation by contract

- **WHEN** valid paired hash-lock inputs select an owned environment
- **THEN** dependency discovery and compile SHALL be absent from the immutable plan and the reviewed lock SHALL remain byte-identical

#### Scenario: Checkout and sync share discovery

- **WHEN** a managed environment is created with `--create-venv` and later processed by unhashed `env sync` at the same worktree snapshot
- **THEN** both immutable plans contain the same ordered shared dependency inputs

### Requirement: `env sync`

`env sync [ENVIRONMENT] [--upgrade] [--hash-lock PATH --hash-lock-sha256 SHA256]` MUST:

- preserve pins during regular synchronization and update them only with `--upgrade`;
- rebase repository-local dependency files into the worktree;
- serialize uv writes with `flock`;
- require `--hash-lock` and `--hash-lock-sha256` together, require a lowercase 64-hex digest and a regular readable file, and reject hash-lock mode with `--upgrade` or a reused/non-owned Python environment;
- in hash-lock mode, verify the exact file digest before mutation and capture `uv pip sync --python <owned-python> --require-hashes <canonical-lock>` through the existing immutable command/process boundary;
- in hash-lock mode, perform no Odoo/project requirement discovery, `uv pip compile`, or `uv pip install` fallback;
- expose the same paired inputs and semantics to `EnvironmentResource.sync_python()`, `sync_python_command()`, public `env sync`, and `env checkout --create-venv`, with the convenience methods delegating to the captured command rather than rebuilding it;
- preserve the existing compile/install behavior when both hash-lock inputs are absent.

#### Scenario: Sync upgrade

- **WHEN** `env sync --upgrade` runs without hash-lock inputs
- **THEN** pins SHALL be updated in `requirements.lock`

#### Scenario: Owned environment consumes an audited hash lock

- **WHEN** public checkout or `env sync` receives a regular lock file and its matching SHA-256 for an OdCLI-owned environment
- **THEN** the immutable plan SHALL contain exactly one hash-enforced dependency command using the owned interpreter and canonical lock path
- **THEN** execution SHALL use `uv pip sync --require-hashes` without discovery, compilation, or an install fallback

#### Scenario: Hash-lock validation fails before mutation

- **WHEN** either paired input is missing, the digest is malformed or mismatched, the lock is not a regular readable file, `--upgrade` is also supplied, or the environment is not owned
- **THEN** the operation SHALL fail before spawning uv or changing the environment lock, catalogue evidence, or installed packages

#### Scenario: Legacy synchronization remains compatible

- **WHEN** neither hash-lock input is supplied
- **THEN** checkout and `env sync` SHALL retain their existing discovery, compile, owned-sync, and reused-environment install behavior

### Requirement: `env list`

`env list` MUST provide the following invocations and output rules:

```bash
odcli env list
odcli env list --all
odcli env list --format rich|json|toon
odcli env list --all-projects
odcli env list --watch [--interval SECONDS]
```

The command SHALL project one frozen `CheckoutInventory` model for Rich, JSON, and TOON. The main checkout of each selected project SHALL appear as the first typed row of its group with `kind = main | environment`, a stable `project_id`, and a nullable `environment_id`. The main checkout SHALL NOT be modelled as a synthetic environment.

The base row SHALL contain only working identity and state: kind/name and project; branch, short SHA, and canonical worktree path; commits ahead of the base branch plus added and deleted lines; a compact Odoo status `running | stopped | unavailable` without PID or metrics; and the bound database/DB mode when applicable.

Rich SHALL NOT show `OBSERVED`, `ODOO_PID`, `CPU`, `RAM`, `SIZE`, or detailed process/artifact columns; those values live in `odcli ps`. Rich SHALL remain a readable `Table` with headers and checkout rows on both normal and compact terminal widths. Quick reconciliation columns (`OBSERVED`, port state, owned backup) SHALL NOT appear in `env list`; they are available in `odcli ps` and `odcli doctor`.

По умолчанию скрываются только `removed`; `failed` и `cleanup_failed` видны.

`--all-projects` (CLI-level flag, см. `cli-odcli` spec) читает durable global registry из любой directory и не требует project context.

`--all` — include `removed` environments (по умолчанию скрыты).

`CheckoutInventory` SHALL be built from one canonical `EnvironmentMonitor.snapshot()` per sample plus Git facts of the main checkout. A separate monitor or collector SHALL NOT be added. The raw `EnvironmentMonitor.snapshot()` SHALL remain the canonical source for `odcli ps`, the Python SDK, FastAPI, and the dashboard.

#### Scenario: Default hides removed

- **WHEN** `env list` без `--all`
- **THEN** `removed` environments скрыты, `failed`/`cleanup_failed` видны

#### Scenario: Main checkout is the first row

- **WHEN** `env list` runs for a project with one environment
- **THEN** the first row has `kind=main` and no synthetic environment is created

#### Scenario: Rich drops process columns

- **WHEN** `env list` renders a Rich table
- **THEN** the columns `OBSERVED`, `ODOO_PID`, `CPU`, `RAM`, and `SIZE` are absent

#### Scenario: Stopped checkout stays visible

- **WHEN** `env list` runs and the main checkout's Odoo is stopped
- **THEN** the main checkout row remains visible with `stopped` status and no PID

#### Scenario: Reconciliation detects missing worktree

- **WHEN** `env list` runs for an environment where the worktree is missing
- **THEN** the `CheckoutInventory` row reflects the missing worktree in its compact status without a separate `OBSERVED` column

#### Scenario: OBSERVED reflects live socket.bind

- **WHEN** `env list` runs for an environment with an allocated port and `socket.bind((http_interface, http_port))` succeeds
- **THEN** the compact Odoo status reflects the live port state without a dedicated `OBSERVED` column

#### Scenario: Reconciliation detects missing generated config

- **WHEN** `env list` runs for an environment where the generated `odoo.conf` is missing
- **THEN** the `CheckoutInventory` row reflects the missing config in its compact status

#### Scenario: Reconciliation detects missing owned backup

- **WHEN** `env list` runs for a copy environment where the owned backup file is missing
- **THEN** the `CheckoutInventory` row reflects the missing backup in its compact status

#### Scenario: Reconciliation detects missing Python or lock

- **WHEN** `env list` runs for an environment where the recorded Python path does not exist or `requirements.lock` is missing
- **THEN** the `CheckoutInventory` row reflects the missing Python/lock in its compact status

### Requirement: `env remove`

`EnvironmentManager.remove_command()` SHALL accept `force_connections` and route it into the existing `build_database_drop_command()` with terminate scope limited to the exact COPY database being removed. Without `force_connections`, removal SHALL stay fail-closed. The error message SHALL name `--force-connections` now that the flag exists; it MAY also name `odcli stop`. Protected/default/shared databases and sessions of other databases SHALL NOT be affected. The CLI `odcli env rm` SHALL expose `--force-connections` and follow the multi-target deletion contract.

#### Scenario: Dirty worktree blocks remove

- **WHEN** `env remove` для environment с dirty worktree
- **THEN** remove блокируется, error

#### Scenario: Occupied port blocks remove

- **WHEN** `env remove` и `socket.bind((http_interface, http_port))` fails (port occupied)
- **THEN** remove блокируется как ownership-unknown; HTTP response только diagnostic

#### Scenario: Shared source DB never dropped

- **WHEN** `env remove` для `shared` environment
- **THEN** source DB не удаляется ни при каких flags

#### Scenario: Drop postcondition checked

- **WHEN** `env remove` для `copy` environment, target DB drop succeeds
- **THEN** postcondition `exists(target_db) is False` verified; if fails → `cleanup_failed`

#### Scenario: Drop refused on cluster identity mismatch

- **WHEN** `env remove` для `copy` environment, но target DB cluster identity не совпадает с recorded (e.g. DB moved to different cluster) OR no recorded restore/backup ownership
- **THEN** drop refused, `cleanup_failed` с причиной; target DB не удаляется

#### Scenario: Idempotent missing artifact

- **WHEN** `env remove` и owned artifact уже отсутствует
- **THEN** считается идемпотентным успехом, записывается в audit

#### Scenario: Partial failure → cleanup_failed

- **WHEN** `env remove` частично fails (e.g. worktree remove error)
- **THEN** state `cleanup_failed`, повторный `remove` продолжает с оставшихся artifacts

#### Scenario: Multiple UUIDs resolved independently

- **WHEN** `env remove UUID1 UUID2` runs with UUIDs from different projects
- **THEN** each target's repository and cluster context is resolved separately

#### Scenario: No arguments preserves cwd semantics

- **WHEN** `env remove` runs from inside an exact registered worktree
- **THEN** it resolves exactly that environment

#### Scenario: Planning preflight aborts before mutation

- **WHEN** one target in a multi-target call is unknown
- **THEN** the command aborts with no changes and a sanitized error

#### Scenario: remove with force-connections terminates only the COPY database sessions

- **WHEN** `remove_command(force_connections=True)` runs for a COPY environment
- **THEN** only sessions of the exact COPY database are terminated and other databases' sessions are untouched

#### Scenario: remove without force-connections names the existing flag

- **WHEN** `remove_command()` runs against a COPY database with an active session
- **THEN** removal is blocked and the error names `--force-connections`, not a missing option

### Requirement: Checkout dry-run

`env checkout --dry-run` MUST показывать worktree/config/port/DB plan, Python mode (`reuse|create`) и ownership, dependency inputs и helper argv. Ничего не создаёт; candidate values перепроверяются при execution.

#### Scenario: Dry-run shows plan

- **WHEN** `env checkout feat/x --dry-run`
- **THEN** plan выводится, ничего не создаётся

### Requirement: Checkout examples

Checkout examples MUST document the supported modes:

Общая БД, без её копирования:

```bash
odcli --project . env checkout feat/CMRT-123 \
  --base origin/dev \
  --config ./odoo.conf \
  --db-mode shared
```

Отдельная БД в том же PostgreSQL-кластере:

```bash
odcli env checkout feat/CMRT-123 \
  --base origin/dev \
  --config ./odoo.conf \
  --db-mode copy \
  --source-db comerta \
  --target-db comerta_cmrt_123
```

Основные options:

```text
--base REF                  default: HEAD
--config PATH               default: <repo>/odoo.conf
--name TEXT                 default: <repo-name>:<branch>
--db-mode [shared|copy]     default: shared
--source-db NAME            inferred only when odoo.conf contains exactly one db_name
--target-db NAME            default: safe <source>_<branch>_<short-hash>
--odoo-bin PATH             default: project manifest
--python TEXT               existing venv interpreter; with --create-venv also accepts uv selector
--create-venv               explicit opt-in; create isolated owned venv under environment root
--http-port INTEGER         default: allocated automatically
--json                      machine-readable result for agents
```

Если project manifest отсутствует, `checkout` завершается подсказкой выполнить `odcli init`; runtime discovery не перечитывает VS Code автоматически.

#### Scenario: Missing manifest prompts init

- **WHEN** `env checkout` без `.odcli/project.toml`
- **THEN** error с подсказкой `odcli init`

### Requirement: Checkout backup provenance comparison

Before checkout creates a catalog row, worktree, config, Python environment, backup, database, or process, `EnvironmentResource` SHALL compare the effective base ref against the source branch of the backup audit row mapped to the effective source database through `restores.backup_id`. The lookup SHALL NOT require the archive to be available, readable, or in a restorable state. The typed comparison SHALL be `matched` when normalized ref texts are equal, `mismatched` when both are known and unequal, and `unknown` only when the mapping/backup audit row is absent or its recorded branch is null.

A known mismatch SHALL abort before any mutation in shared and copy modes. Checkout SHALL not automatically reset the administrator.

The recorded source branch SHALL be validated as a literal Git branch name before it is used in a ref or revision expression; revision-expression aliases SHALL fail closed even when their text matches the requested base. When normalized refs differ, a pinned commit SHALL be accepted only when it is in the lineage of the recorded source branch as resolved from `refs/remotes/origin/<branch>`; a stale local branch SHALL be considered only when that origin tracking ref is absent. A shared ancestor permits planning-only divergence only when every changed path from that ancestor to the pinned commit is under `openspec/`. Runtime, unrelated, or different-branch history SHALL remain mismatched. Adoption SHALL perform this comparison in the actual caller-owned checkout root and retain the original pinned base. Its immutable prepared Git observations SHALL capture the literal selected origin or local ref, resolved base and tip commits, merge base, and relevant pinned-side OpenSpec diff. Before its first catalogue or database mutation, adoption SHALL repeat the audit through the same prepared command snapshot and reject any change in selected ref, resolved tip, lineage, or relevant diff evidence, including a still-compatible origin advance.

#### Scenario: Known branch matches

- **WHEN** effective base and mapped backup source branch are both `release/19`
- **THEN** checkout planning reports `matched` and may continue

#### Scenario: Known mismatch aborts

- **WHEN** effective base is `release/19` and mapped backup branch is `develop`
- **THEN** checkout fails before catalog/worktree/database mutation with both non-secret refs reported

#### Scenario: Unavailable archive retains known mismatch

- **WHEN** the mapped backup records `release/18`, the effective base is `release/19`, and the archive was deleted
- **THEN** provenance is `mismatched` and checkout rejects it rather than applying the legacy-unknown exception; freshness separately reports unavailable

#### Scenario: Pinned commit follows preferred origin history
- **WHEN** the effective base is a pinned commit on the recorded source branch's origin history, even if a local branch is stale
- **THEN** provenance is `matched` using the origin tracking ref

#### Scenario: Planning-only OpenSpec divergence is allowed
- **WHEN** the pinned commit and preferred origin branch share an ancestor and its only pinned-side changes are under `openspec/`
- **THEN** provenance is `matched` for planning

#### Scenario: Runtime or unrelated history is rejected
- **WHEN** the pinned commit is unrelated, follows a different branch, or includes runtime changes after the common ancestor
- **THEN** provenance is `mismatched` and checkout rejects before mutation

#### Scenario: Compatible origin advance makes an adoption plan stale

- **WHEN** an adoption command is captured from a matched pinned base and the preferred origin ref advances to another lineage-compatible commit before execution
- **THEN** execution rejects the stale plan before catalogue or database mutation, even when the checkout HEAD, pinned base, and clean state are unchanged
- **AND** local fallback selection is revalidated when the origin tracking ref is absent

#### Scenario: Revision expressions are not source branch names

- **WHEN** recorded source branch metadata contains a Git revision expression such as `main^{commit}`, `main~1`, or `main..x`
- **THEN** provenance rejects it as an invalid branch name even when the recorded text matches the requested base

### Requirement: Legacy unknown provenance policy

Unknown provenance SHALL be accepted only when the checkout call supplies an explicit source database (`EnvironmentCheckoutOptions.source_database` / `--source-db`). Accepted unknown provenance SHALL emit a stable warning that branch compatibility cannot be verified and identify the explicit source database. A source database inferred from project default or config SHALL not satisfy this exception; checkout SHALL fail with guidance to pass `--source-db` or refresh a provenance-bearing backup.

#### Scenario: Explicit legacy source accepted

- **WHEN** a legacy mapped backup has no branch and checkout explicitly supplies its source database
- **THEN** checkout reports `unknown`, emits the compatibility warning, and may continue

#### Scenario: Inferred legacy source rejected

- **WHEN** the same legacy database is selected only from `default_source_database`
- **THEN** checkout fails before mutation with guidance to opt in explicitly or refresh

### Requirement: Checkout freshness preparation ordering

Checkout SHALL evaluate `refresh_after_hours` only after project/source/base resolution. When configured and the current default is stale, missing an available mapped backup, or missing its file, checkout SHALL invoke the shared project preparation workflow with restore enabled before producing the final checkout plan. The workflow SHALL complete any required download, restore, and default switch before checkout re-resolves the source database, provenance, target name, and remaining plan.

Checkout SHALL not create its environment row or owned artifacts until preparation succeeds. When freshness is not configured, checkout SHALL not refresh based on age. Provenance validation remains mandatory either way.

#### Scenario: Stale default refreshed before plan

- **WHEN** the mapped backup age reaches the configured threshold
- **THEN** preparation creates and selects a fresh local default before checkout calculates its final source/target and creates artifacts

#### Scenario: Preparation failure leaves checkout untouched

- **WHEN** required refresh restores a database but its post-restore step fails
- **THEN** checkout creates no environment/worktree artifacts, the prior default remains selected, and preparation retains its database/mapping for diagnosis

### Requirement: Checkout dry-run reports the same provenance decision

Public additive `EnvironmentResource.plan_checkout()` SHALL return a secret-free `EnvironmentCheckoutPlan` and resolve the same effective base, source database, audit provenance, legacy-unknown rule, and availability-aware freshness state as execution using read-only catalog access. It SHALL report whether preparation would download/restore/switch the default and then report the resulting checkout intent without performing network, catalog migration/write, manifest write, database, filesystem, Git, Python, lock-held mutation, or admin reset. Additive `checkout_with_plan()` SHALL return `EnvironmentCheckoutResult` containing the realized environment and final public plan recalculated after preparation. Canonical `checkout()` SHALL delegate to that method and continue returning only `DevelopmentEnvironment` as required by the main spec. Private `_CheckoutPlan` SHALL remain internal execution state and SHALL NOT be serialized or exposed by either public model.

The public plan SHALL expose only name, branch, effective base, database mode/source/target, create-or-reuse Python mode, typed provenance, typed freshness, prospective preparation actions, and warnings. It SHALL NOT expose parsed config values, passwords, paths, executable/argv data, or prospective identifiers.

Dry-run is an observation, not a reservation; real checkout SHALL recheck everything after acquiring the preparation lock.

#### Scenario: Dry-run known mismatch

- **WHEN** dry-run observes a known source/base mismatch
- **THEN** it returns the same rejection as execution and performs no mutation

#### Scenario: Dry-run stale plan

- **WHEN** dry-run observes a stale current default with a compatible configured test branch
- **THEN** it reports the refresh/restore/default-switch steps and subsequent checkout intent without executing them

#### Scenario: Canonical checkout remains compatible

- **WHEN** an SDK caller uses `EnvironmentResource.checkout()` after this change
- **THEN** it receives `DevelopmentEnvironment`, while `commands/env.py` may use additive `checkout_with_plan()` for the same execution plus a secret-free report

### Requirement: Executable environment commands

Every `EnvironmentResource` operation that can launch a child process SHALL expose a sibling command method, including checkout, Python synchronization, refresh/database preparation, removal, and any process-spawning pgAdmin path found by the migration audit. Existing convenience methods SHALL delegate to those commands.

#### Scenario: Checkout command is inspected and run

- **WHEN** a caller builds `checkout_command(project, branch, options=...)`, inspects it, and calls `.run()`
- **THEN** the exact captured Git, uv, Odoo, PostgreSQL, and action steps shown by the command are consumed in order

### Requirement: Checkout domain-plan compatibility

`plan_checkout()` SHALL remain the public domain projection and `checkout_with_plan()` SHALL remain compatible. Both SHALL derive from the same captured checkout command used by `checkout()`; no method SHALL rebuild executable steps independently.

#### Scenario: Existing checkout plan caller

- **WHEN** an existing caller uses `plan_checkout()` or `checkout_with_plan()`
- **THEN** it receives the documented `EnvironmentCheckoutPlan` fields
- **AND** subsequent execution uses the captured command snapshot corresponding to that plan

### Requirement: Checkout planning and stale safety

Checkout command construction SHALL create no environment root, worktree, venv, config, lock, catalog migration, database, backup, or runtime record. Execution SHALL revalidate the captured base revision, paths, port, database provenance, and identity under the existing operation locks and SHALL fail stale before mutation rather than recompute them.

#### Scenario: Checkout preview remains non-mutating

- **WHEN** checkout command construction or CLI dry-run runs against an empty target
- **THEN** every target artifact remains absent and all required read-only process probes are recorded as observations

#### Scenario: Allocated port becomes occupied

- **WHEN** the captured checkout port becomes unavailable before `.run()`
- **THEN** checkout raises `StalePlanError` before creating catalog or filesystem state
- **AND** it does not allocate a replacement port silently

### Requirement: Environment mutation progress

Normal Rich execution of `env checkout` and `env sync` SHALL observe the existing immutable command plan and report each genuinely long logical step as started, completed, or failed with elapsed time. Non-TTY Rich output SHALL use sparse deterministic lines; TTY Rich MAY update a live status. Dry-run SHALL show only the plan, and JSON/TOON SHALL emit no progress.

#### Scenario: Slow checkout step is visible

- **WHEN** a controlled checkout step remains running after it starts
- **THEN** Rich output identifies that step before it finishes and later reports its completion or failure with elapsed time

#### Scenario: Checkout dry-run

- **WHEN** `env checkout --dry-run` is rendered in any format
- **THEN** it reports planned steps but no step is presented as started or completed

#### Scenario: Environment machine output

- **WHEN** checkout or sync runs in JSON or TOON mode
- **THEN** stdout is exactly one final envelope without progress or ANSI content

### Requirement: Owned Python runtime readiness preflight

Checkout with `create_venv=true` SHALL execute exactly one bounded, immutable and inspectable preflight using the selected owned Python, the recorded Odoo entry point, the resolved worktree cwd and child environment before recording the environment as `ready`. The preflight SHALL invoke `<python> <odoo-bin> --help` through the existing process boundary with a 30-second timeout, SHALL require exit code zero, and SHALL redact its command and diagnostics through the existing projection. Shared Python environments SHALL retain their existing checkout behavior.

#### Scenario: Valid owned environment becomes ready

- **WHEN** the owned Python executes the configured Odoo entry point preflight successfully
- **THEN** checkout completes its remaining postconditions and SHALL be eligible to record `ready`

#### Scenario: Missing Odoo runtime dependency

- **WHEN** the owned Python cannot import the configured Odoo entry point and the preflight exits non-zero
- **THEN** checkout never reports `ready`, returns an actionable sanitized failure, and runs the existing rollback path

#### Scenario: Preflight timeout

- **WHEN** the owned-runtime preflight does not finish within 30 seconds
- **THEN** checkout terminates that exact preflight through the existing process boundary and leaves failed cleanup retryable

### Requirement: Direct and retryable COPY environment removal

Removal of an SDK-owned COPY environment SHALL drop its exact target database through the existing guarded direct PostgreSQL drop operation after revalidating authoritative cluster, database, environment and filestore ownership. It SHALL NOT require, start, or contact an Odoo HTTP listener, and SHALL NOT require the recorded HTTP port to be free. The same `env remove` operation SHALL accept `cleanup_failed` as a retryable source state and continue only the retained owned cleanup steps. Ownership mismatch, an active owned Odoo runtime, unsafe database sessions, unreadable destructive evidence, or a changed target SHALL fail closed without terminating a process or session implicitly.

#### Scenario: Stopped COPY environment is removed

- **WHEN** a stopped COPY environment has matching authoritative ownership and no unsafe active database use
- **THEN** `env remove` directly drops the exact target database, verifies its absence, cleans the remaining owned artifacts, and records `removed`

#### Scenario: Cleanup retry resumes

- **WHEN** an earlier removal left the environment in `cleanup_failed` with retained owned artifacts
- **THEN** a repeated `env remove` revalidates current evidence, skips already absent artifacts, and safely continues cleanup

#### Scenario: Unrelated port occupant

- **WHEN** an unrelated process occupies the environment's recorded HTTP port but no owned runtime or unsafe database use is proven
- **THEN** removal neither terminates nor contacts that process and the unrelated port alone does not block direct database cleanup

#### Scenario: Unsafe active use fails closed

- **WHEN** the exact environment owns a live Odoo runtime or current database sessions cannot be safely attributed and cleared by an existing explicit contract
- **THEN** removal performs no database drop and reports the blocking evidence

### Requirement: Jira ticket branch allocation for CLI checkout

The CLI checkout adapter SHALL validate its positional Jira ticket against `^[A-Z][A-Z0-9]+-[1-9][0-9]*$` before constructing Git or catalogue probes. Under the existing repository checkout lock it SHALL resolve branch evidence for that repository from exactly: all local branch refs, all environment catalogue rows including removed/history rows, and current `origin` branch heads obtained by recorded `git ls-remote --heads` steps without fetch or ref mutation. Only the exact ticket and `<TICKET>_<N>` with a positive decimal `N` SHALL match; the unsuffixed branch is iteration zero. The resolved branch SHALL be the unsuffixed ticket when no match exists, otherwise `<TICKET>_<max(N)+1>` across the union; gaps and removed names SHALL never be reused.

The captured resolution and per-source evidence SHALL feed the existing exact-branch `EnvironmentResource.checkout_command` and all derived worktree, catalogue, environment-name, database/provenance, output and cleanup values. Execution SHALL revalidate that the captured new name remains absent from all three sources before mutation and SHALL raise a stale/conflict error instead of choosing another suffix. The public SDK exact-branch input and `EnvironmentCheckoutOptions.name` SHALL remain compatible; only the CLI adapter imposes Jira allocation.

#### Scenario: First ticket checkout

- **WHEN** no local ref, catalogue history row, or current `origin` head matches `PROJ-123`
- **THEN** CLI checkout captures branch `PROJ-123` created from the selected base

#### Scenario: Sparse history reserves iterations

- **WHEN** matching evidence contains `PROJ-123`, `PROJ-123_1`, and a removed catalogue row for `PROJ-123_3`
- **THEN** CLI checkout captures `PROJ-123_4` and does not fill the missing iteration

#### Scenario: Invalid ticket fails before probes

- **WHEN** the positional value does not match the Jira ticket grammar
- **THEN** checkout fails as usage before Git, catalogue, worktree, filesystem, database or process planning

#### Scenario: Late branch collision

- **WHEN** a local ref, catalogue row, or current `origin` head acquires the captured branch after planning
- **THEN** execution fails stale before mutation and a later invocation performs a fresh allocation

#### Scenario: Candidate source is unavailable

- **WHEN** local-ref, catalogue-history, or `origin`-head inspection cannot complete successfully
- **THEN** checkout fails before mutation and SHALL NOT treat the unavailable source as an empty candidate set

### Requirement: Applied environment settings evidence

The catalogue SHALL store one versioned, secret-free `applied_settings_json` snapshot for each environment through the next sequential additive schema migration. Successful checkout SHALL atomically record normalized field-specific evidence for: effective Python selector/path/ownership, dependency input identities and redacted semantic fingerprints, SDK-managed Odoo config values, normalized add-on paths, and Git ticket/resolved-branch/base provenance. Successful `env sync` SHALL update only the Python/dependency evidence it actually applies and preserve the other components. A failed, interrupted or dry-run checkout/sync SHALL NOT advance any applied evidence; legacy rows without sufficient evidence SHALL remain valid and diagnose the affected component as `unknown`.

Whole-file hashes SHALL NOT define drift. Odoo settings SHALL be parsed and normalized by field, lists/paths SHALL use the existing canonicalization, and dependency fingerprints SHALL use the existing secret projection before digesting normalized semantic requirement entries so no secret enters stored evidence or a fingerprint. Allocated port and selected database SHALL compare to their recorded environment bindings rather than later project defaults. Ordinary worktree changes, ahead/behind counts and uncommitted files SHALL be reported only as Git context, not configuration drift.

#### Scenario: Checkout records applied components

- **WHEN** checkout reaches all readiness postconditions
- **THEN** its environment row atomically records complete applied evidence corresponding to the artifacts and bindings made ready

#### Scenario: Sync updates only applied dependencies

- **WHEN** `env sync` successfully applies a changed dependency input
- **THEN** Python/dependency evidence advances while Odoo config, add-on and Git applied evidence remains unchanged

#### Scenario: Failed sync preserves evidence

- **WHEN** compile or install fails during `env sync`
- **THEN** the prior applied snapshot remains authoritative and diagnostics continue to report the unapplied input as drift

#### Scenario: Legacy evidence remains unknown

- **WHEN** a pre-migration environment has no trustworthy evidence for a component
- **THEN** the component reports `unknown` with a concrete reason and no inferred applied value is backfilled

#### Scenario: Current input cannot be inspected

- **WHEN** a current project setting or managed artifact cannot be parsed or read safely
- **THEN** diagnosis reports the affected component as `unknown`, preserves applied evidence, and exposes no raw secret or unsafe path

### Requirement: Tracker-neutral ticket allocation
Environment checkout planning SHALL model ticket allocation with neutral `Ticket` names while preserving first unsuffixed branch, subsequent `_N`, maximum evidence across local/catalogue/origin, non-reuse of historical iterations, and stale-collision failure. [Source: GH#64 §11]

#### Scenario: Allocate without tracker integration
- **WHEN** a valid ticket key is supplied
- **THEN** allocation uses only Git refs and catalogue evidence and never verifies the ticket through an external API

### Requirement: Unified environment storage location
New global environment worktrees SHALL live below the unified `~/.odcli/` root while repository-local `<project>/.odcli/` remains unchanged. [Source: GH#64 §7]

#### Scenario: Create environment after migration
- **WHEN** checkout provisions a new environment
- **THEN** every SDK-owned global artifact is rooted below the canonical user root

### Requirement: Owned structured run logs
When structured Odoo logging is enabled, each run SHALL store its logfile and metadata under `<environment-root>/logs/<run_id>/`. The generated `odoo.conf` SHALL keep the environment-owned logfile and SHALL NOT be replaced by a credential-bearing copy. Environment removal SHALL delete a run directory only when it is owned by that environment and the existing removal provenance checks pass. Those run files SHALL count toward the environment `other_files_bytes` total. No retention or garbage collection SHALL be added.

#### Scenario: Generated config stays the environment logfile
- **WHEN** a structured run starts
- **THEN** the generated `odoo.conf` still points at the environment logfile and the process receives one run-specific logfile override

#### Scenario: Removal deletes owned run directories
- **WHEN** environment removal succeeds for an environment that owns structured run directories
- **THEN** those directories are removed and a run directory outside that environment is left untouched

#### Scenario: Run logs count as other files
- **WHEN** environment storage is measured and owned run logs exist
- **THEN** their bytes are included in `other_files_bytes`

### Requirement: CheckoutInventory with main checkout row

`EnvironmentResource` SHALL expose a `CheckoutInventory` projection that includes the main checkout of each selected project as the first typed row with `kind = main | environment`, a stable `project_id`, and a nullable `environment_id`. The main checkout SHALL NOT be modelled as a synthetic environment. The base row SHALL contain working identity and state: kind/name and project; branch, short SHA, and canonical worktree path; commits ahead of the base branch plus added and deleted lines; compact Odoo status `running | stopped | unavailable` without PID or metrics; and bound database/DB mode when applicable.

`CheckoutInventory` SHALL be built from one canonical `EnvironmentMonitor.snapshot()` per sample plus Git facts of the main checkout. A separate monitor or collector SHALL NOT be added. The raw `EnvironmentMonitor.snapshot()` SHALL remain the canonical source for `odcli ps`, the Python SDK, FastAPI, and the dashboard.

#### Scenario: Main checkout is the first row

- **WHEN** `CheckoutInventory` is built for a project with one environment
- **THEN** the first row has `kind=main` and no synthetic environment is created

#### Scenario: Stopped checkout stays visible

- **WHEN** the main checkout's Odoo is stopped
- **THEN** the main checkout row remains visible with status `stopped` and no PID

### Requirement: COPY checkout accepts an existing catalog backup

The public environment checkout operation MUST accept an optional complete backup UUID for COPY mode. The input MUST be mutually exclusive with live-source backup creation and MUST be captured in the same immutable command snapshot as the rest of checkout.

Planning MUST resolve the backup through the existing catalog and apply the current restore preconditions before mutation. Execution MUST reuse the existing source-neutral archive evidence, verified-snapshot restore transport, and COPY-journal pipeline without contacting source Odoo, creating another backup, or introducing a parallel extractor/verifier.

#### Scenario: Checkout restores the selected backup

- **WHEN** a caller requests COPY checkout for a new environment with an available compatible backup UUID
- **THEN** the plan identifies that exact backup and the existing restore/cleanup actions
- **AND** execution creates the environment with the backup's database and filestore
- **AND** returns the established typed environment result

#### Scenario: Backup input is invalid or incompatible

- **WHEN** the backup input conflicts with checkout mode, conflicts with live-source backup creation, or fails catalog/restore validation
- **THEN** checkout fails before creating the target environment
- **AND** returns the established typed error without exposing secrets

### Requirement: Checkout MUST preserve borrowed backups

Existing COPY-journal state MUST distinguish `owned`, `borrowed`, and migrated `unknown` backup ownership. A local-source archive created solely for that environment MUST be `owned`; a selected pre-existing or named-remote archive MUST be `borrowed`. Rollback and environment removal MUST delete a backup only when journal ownership is `owned`; borrowed or unknown-ownership backups MUST be retained.

#### Scenario: Environment cleanup retains its input backup

- **GIVEN** an environment was checked out from an existing catalog backup
- **WHEN** checkout rolls back or the environment is removed
- **THEN** owned target resources are cleaned according to current policy
- **AND** the selected backup and its catalog state are preserved

### Requirement: COPY checkout accepts an explicitly named remote

Checkout SHALL accept an exact remote name, mutually exclusive with an existing backup UUID or local source database, and only in COPY mode. It SHALL preflight the local target and source configuration, download one backup from that source, then restore directly into the new local environment without an intermediate baseline database or project-default change. Explicit backup/remote input SHALL bypass unrelated project-default freshness work. Source failure SHALL NOT trigger fallback to another source or cached backup.

#### Scenario: Isolated staging checkout

- **WHEN** checkout selects staging
- **THEN** it downloads only staging and restores into a new local database and independently writable filestore
- **AND** lab, staging, existing local environments and the project default remain unchanged

#### Scenario: Retry with retained backup

- **WHEN** a downloaded backup survives a later checkout failure
- **THEN** the error identifies its UUID and retained target resources
- **AND** a caller can deliberately use that UUID for a subsequent new checkout without contacting the remote

### Requirement: Explicit-source checkout has deterministic provenance

Named-source checkout SHALL default its base to that source's declared Git branch and resolve an exact available local commit before download. Known branch mismatch SHALL fail before mutation. A missing Git ref SHALL fail with corrective guidance, without hidden pull/merge or fallback. Retained-backup checkout SHALL reuse existing branch-match rules: unknown provenance requires an explicit base and returns an unknown warning.

Plan/results SHALL expose project, nullable historical source name, normalized origin/database, declared branch, resolved base commit and exact backup UUID when known. Declared branch SHALL NOT be represented as proof of the deployed remote commit. Changed source configuration after planning SHALL cause a stale-plan error.

#### Scenario: Staging overrides project default base

- **WHEN** project default base is develop and selected staging declares staging
- **THEN** checkout captures staging's resolved commit rather than develop

#### Scenario: Explicit base conflicts

- **WHEN** the caller requests a base known not to match the source backup's branch
- **THEN** checkout refuses before creating worktree, backup or database

#### Scenario: Legacy backup has unknown provenance

- **WHEN** the selected retained backup has no branch metadata
- **THEN** checkout requires an explicit base and reports branch compatibility as unknown

### Requirement: Explicit backup restore retains existing safety checks

Before local restore, checkout SHALL check catalog/file identity, checksum, archive safety, available disk reserve, local target absence and known Odoo major-version compatibility. It SHALL protect the input archive from concurrent deletion during validation/restore. Known version mismatch SHALL fail; unavailable version evidence SHALL be reported as unknown. Target neutralization and restore postconditions SHALL succeed before ready. Errors SHALL identify retained artifacts and an applicable existing recovery action without exposing secrets.

#### Scenario: Corrupt or incompatible backup

- **WHEN** a retained backup is corrupt or has a known incompatible Odoo major version
- **THEN** no target database is restored and the input backup is not deleted

#### Scenario: Neutralization fails

- **WHEN** restore created a target but neutralization fails
- **THEN** checkout does not mark the environment ready and reports its recoverable state and retained input UUID

### Requirement: Adopt an existing caller-owned checkout

The public environment SDK SHALL support an inspectable `adopt_command(project, checkout_path, options=...)` and delegating `adopt()` operation returning the existing frozen environment result type. Adoption SHALL prepare Odoo against an existing canonical Git working directory without creating, copying, moving, resetting or renaming its code or branch. It SHALL support both linked worktrees and independent clones. Existing SDK-owned checkout behavior SHALL remain unchanged.

Adoption SHALL require COPY mode, an explicit compatible base and exactly one explicit supported COPY source: the integrated `EnvironmentCheckoutOptions.remote_name` named-source selector or `EnvironmentCheckoutOptions.backup_id` retained catalogue UUID selector. It SHALL reuse existing source selection, credential handling, archive verification, provenance, neutralization, isolated database/filestore, Python selection, port allocation, readiness, retention and recovery semantics. It SHALL NOT enable creation of a virtual environment implicitly, change a project default database or mark a merely provisioned environment as HTTP-ready.

Adoption and ordinary checkout SHALL use the same internal provenance normalization and the same public/execution projection builders after their mode-specific validation. The captured `base_revision` SHALL populate `plan.provenance.resolved_base_revision` for both paths; adoption SHALL retain its separate caller-owned checkout and repository-identity checks.

For adoption, provenance SHALL be evaluated against the actual adopted checkout root. Before the first catalogue or database mutation, execution SHALL repeat the preferred-origin lineage audit through the immutable prepared Git command snapshot and compare it with the captured plan evidence. A changed origin ref, lineage, or relevant OpenSpec diff SHALL reject the stale plan without mutation; this revalidation SHALL retain the initial pinned base.

Removal of an adopted COPY environment on an SDK-owned Compose PostgreSQL cluster SHALL validate the exact caller-owned checkout and endpoint claim, then reuse the managed cluster's volume, restore-binding, database and filestore ownership guards. An external PostgreSQL target SHALL retain its separate exact restore-provenance guard. A foreign cluster binding or changed adoption claim SHALL fail before database mutation.

#### Scenario: COPY adoption reserves the auxiliary restore HTTP port

- **WHEN** COPY preparation captures a source Odoo HTTP port that is currently free
- **THEN** environment port allocation reserves that source port before starting the auxiliary restore Odoo, and chooses another available environment port automatically
- **AND** this applies to both caller-owned adoption and SDK-owned COPY checkout
- **AND** an explicit environment port that conflicts with the reserved source port fails without automatic substitution
- **AND** execution still revalidates the selected environment port before provisioning

#### Scenario: Explicit COPY source port conflict fails during resource planning

- **WHEN** SDK-owned COPY checkout or caller-owned COPY adoption supplies an explicit `http_port` equal to the source config HTTP port
- **THEN** the resource command raises `EnvironmentConflictError(code="port_in_use")` during planning
- **AND** no catalog row, worktree, generated config, database, auxiliary restore, or other provisioning artifact is created
- **AND** the requested port is not replaced with an automatically allocated port

#### Scenario: Adopt a native external checkout

- **WHEN** a valid existing checkout and compatible explicit COPY inputs are supplied
- **THEN** exactly that checkout supplies the Odoo code, a separate target database and writable filestore are prepared, and one environment UUID is returned without another Git checkout

#### Scenario: Adopted configuration uses task-local project code

- **WHEN** the primary project's source configuration contains absolute or relative `addons_path` or `upgrade_path` entries inside its repository
- **THEN** generated configuration rebases those entries from the primary repository root into the caller-owned checkout
- **AND** already-absolute entries outside the primary repository, including sibling platform repositories, retain their existing paths
- **AND** relative entries outside the primary repository resolve against the primary repository root and are recorded as absolute paths
- **AND** the primary source configuration remains unchanged for both linked worktrees and independent clones

#### Scenario: Independent clone belongs to the configured project

- **WHEN** the external checkout has a different Git common directory but its verified repository identity matches the explicitly selected core project
- **THEN** the environment retains that core project identity and separately records the external Git identity; source secrets are resolved from the configured project, not copied into the clone

#### Scenario: Initial checkout is not the requested input

- **WHEN** initial adoption finds the wrong repository, HEAD differs from the resolved explicit base, or uncommitted user changes exist
- **THEN** it rejects before Odoo/catalog/artifact mutation and preserves the checkout unchanged rather than resetting it

#### Scenario: Unsupported or ambiguous input

- **WHEN** adoption is asked to use SHARED mode, infer a source, or select two COPY sources
- **THEN** it fails before provisioning with an actionable typed validation result

#### Scenario: Public adoption plan retains captured base provenance

- **WHEN** `adopt_command()` captures a valid explicit base and its public plan is inspected before execution
- **THEN** `plan.provenance.resolved_base_revision` equals the captured resolved commit and the execution projection uses the same normalized provenance

#### Scenario: Adopted origin lineage changes after capture
- **WHEN** the command captures a matched pinned-base plan and only the recorded origin tracking ref moves to unrelated history before execution
- **THEN** execution rejects the stale provenance before catalogue or database mutation while preserving the caller-owned checkout

### Requirement: Code ownership is separate from environment artifact ownership

Environment evidence SHALL separately represent core project identity, actual checkout identity, code ownership (`sdk_owned`, `caller_owned`, or `unknown`) and an explicit SDK artifact root. Caller-owned code SHALL remain outside the set of removable SDK artifacts, even when its path lies under another tool's managed root. All generated config, lock, logfile and optional owned Python files SHALL use the SDK artifact root rather than the checkout's parent. Writable database and filestore ownership SHALL remain subject to existing COPY safety rules.

Migration SHALL preserve existing SDK-owned cleanup only where recorded canonical layout proves that ownership. Unknown legacy evidence SHALL NOT grant new delete rights. Normal SDK-owned checkout SHALL keep its existing placement and branch allocation; the external checkout operation is an explicit exception for code placement only.

#### Scenario: Failed adoption rolls back owned artifacts only

- **WHEN** dependency preparation or database restore fails after adoption begins
- **THEN** existing core recovery reports retained resource identities and cleans only proven SDK-owned artifacts, leaving external code, Git metadata, branches and caller-owned Python untouched

#### Scenario: Remove adopted environment with dirty or absent code

- **WHEN** removal by UUID has safe database/runtime ownership evidence but the external checkout is dirty or was removed by its owner
- **THEN** cleanup can remove only the independently proven SDK-owned artifacts without invoking Git removal/reset/prune or recursively deleting the external checkout or its parent

#### Scenario: Active Odoo process or unknown ownership

- **WHEN** an adopted environment still owns a live Odoo runtime or destructive artifact ownership cannot be proved
- **THEN** normal guarded removal refuses the unsafe operation and does not terminate unrelated activity

### Requirement: Adoption identity and retry remain deterministic

Adoption SHALL capture a non-mutating immutable plan, revalidate volatile inputs before effects and reserve by explicit project plus canonical checkout identity under existing locking/catalog boundaries. Two simultaneous preparations SHALL NOT create two active environments for the same checkout. A repeat against a ready matching environment SHALL return the same UUID without another backup download, restore or dependency mutation. Different source/base/options SHALL conflict; incomplete or cleanup-failed records SHALL report recovery instead of being overwritten.

#### Scenario: Response was lost after successful adoption

- **WHEN** the caller repeats adoption with identical captured project/checkout/source/base inputs
- **THEN** it recovers the same ready environment and performs no second restore

#### Scenario: Checkout changes after preview

- **WHEN** path identity, repository identity, HEAD, manifest, port or source evidence changes between command construction and execution
- **THEN** execution rejects the stale plan before the first new mutation rather than rebuilding against changed inputs

#### Scenario: Existing environment has normal development edits

- **WHEN** an already adopted environment contains subsequent code edits or commits on its recorded branch and the caller inspects it
- **THEN** those changes are reported as Git context without re-adopting, resetting, or treating normal edits as replaced checkout identity

#### Scenario: Retry after ordinary development edits

- **WHEN** identical adoption inputs identify a ready existing environment on the same recorded checkout/branch after normal edits or commits
- **THEN** the existing UUID is returned without mutation before applying clean-tree/base-HEAD preconditions that apply only to first adoption

### Requirement: Adopted environments remain usable through core lifecycle surfaces

Existing environment get/list, cwd resolution, configuration rebasing, sync, runtime selection, diagnostics, inventory and removal SHALL support external checkout paths and explicit core project identity. They SHALL NOT infer the project solely from the external Git common directory or infer artifact ownership from `worktree_path.parent`. Runtime startup SHALL require an available matching code checkout. Missing/replaced code SHALL be diagnosable without losing the environment UUID or independently proven cleanup evidence.

#### Scenario: Core runtime uses adopted code and isolated data

- **WHEN** the caller explicitly starts an adopted environment by UUID
- **THEN** Odoo runs with the recorded borrowed checkout, SDK-owned generated configuration and that environment's COPY database/filestore

#### Scenario: Main-project inventory finds adopted environment

- **WHEN** the caller lists environments for the configured core project
- **THEN** the adopted environment remains in the project even if Multica used an independent Git clone

#### Scenario: External checkout was replaced

- **WHEN** a different repository appears at the recorded path
- **THEN** diagnostics report stale identity and startup/sync refuse to operate on that code; removal of separately proven owned data remains available

### Requirement: Selected global user root
The SDK SHALL resolve its global user root through the central path provider. An absent selector SHALL mean canonical `~/.odcli`; a trusted launcher's explicit absolute selector SHALL be normalized without consulting or replacing `HOME`, and every global configuration, catalogue, backup, environment, project, lock, pgAdmin, bug-report, storage-migration, and update path SHALL descend from that root. Repository-local `<checkout>/.odcli` SHALL remain beneath the linked checkout and SHALL NOT move into the global root.

#### Scenario: Alternate root reaches all global providers
- **WHEN** `odcli-3` selects `~/.odcli-3` or `odcli-fix-42` selects `~/.odcli-fix-42`
- **THEN** every SDK-owned global provider returns a descendant only of that selected root while `HOME` remains unchanged

#### Scenario: Numbered project state and interpreter stay linked
- **WHEN** `odcli-N` operates in its recorded independent checkout
- **THEN** `.odcli/project.toml`, private environment/configuration, filestore, logs, and runtime files remain under that checkout, while its recorded SDK-owned Python environment resolves beneath the selected numbered root and is not shared with any canonical, numbered, or hot-fix identity

### Requirement: Noncanonical roots do not adopt legacy storage
Startup storage migration SHALL run legacy platformdirs discovery, copy, path rewriting, and source cleanup only for canonical default state. With an explicit noncanonical selector, startup SHALL create or use that root independently and SHALL NOT inspect, copy, rewrite, lock, or delete canonical `~/.odcli`, any legacy root, or a neighboring alternate root.

#### Scenario: Empty alternate root starts beside populated legacy storage
- **WHEN** a numbered or hot-fix command first starts while canonical and legacy storage contain data
- **THEN** its root begins independently without copied catalogue, configuration, paths, or migration history and all pre-existing roots remain unchanged

#### Scenario: Canonical migration remains compatible
- **WHEN** ordinary `odcli` starts with legacy storage and no explicit selector
 - **THEN** the existing canonical legacy migration contract remains in force

### Requirement: Adoption compares one canonical repository identity

Environment adoption SHALL compare configured and caller-owned checkout remotes through one shared strict repository-identity normalizer before any Odoo, catalogue, filesystem, database, or environment mutation. The normalizer SHALL treat scp-like `git@host:path` and `ssh://git@host/path` forms as the same SSH repository when their normalized host, optional port, user `git`, and path are equal. It SHALL retain transport, host, port, and repository-path distinctions; it SHALL reject credentials other than the allowed SSH `git` user, query/fragment data, control or whitespace characters, unsupported transports, and relative paths. Numbered checkout coordination SHALL consume the same normalizer rather than own a second implementation.

#### Scenario: Transport-equivalent SSH origins are accepted
- **WHEN** the selected project origin is `ssh://git@host/owner/repository.git` and the caller-owned checkout origin is `git@host:owner/repository.git`, or the two forms are reversed
- **THEN** adoption SHALL treat them as one repository identity and continue with the existing base, cleanliness, source, and provisioning checks

#### Scenario: Different repositories remain rejected
- **WHEN** normalized origins differ by host, explicit port, repository path, or transport
- **THEN** adoption SHALL raise the existing repository-identity conflict before mutation and preserve both checkouts and all project resources

#### Scenario: Unsafe remote syntax remains rejected
- **WHEN** either remote contains embedded credentials, query or fragment data, control or whitespace characters, an unsupported transport, or an unqualified relative path
- **THEN** adoption SHALL fail closed without echoing secret-bearing input or weakening the independent-clone repository check

### Requirement: Explicit COPY sources restore only into the local project target

For named-remote and retained-backup COPY checkout or adoption, only backup acquisition SHALL access the selected remote source. Target preflight, auxiliary Database Manager startup or reuse, restore, the single captured PostgreSQL before/after probe pair, generated filestore, catalogue binding, and compensation SHALL resolve from the configured local project runtime and PostgreSQL cluster. The source kind SHALL NOT disable the local auxiliary restore lifecycle or redirect target mutation to the backup source.

When the target environment owns a Python environment that has not yet been created, the local auxiliary Database Manager SHALL use the configured source project's available Python interpreter. It SHALL NOT attempt to launch through the future target interpreter. An unavailable source interpreter SHALL fail before creating the target environment's owned artifacts.

#### Scenario: Named remote provisions a local adopted environment
- **WHEN** adoption selects a named remote, an absent local target database, and a free or exactly-owned local auxiliary endpoint
- **THEN** the backup SHALL be acquired from that named remote, restored through the bounded local auxiliary Database Manager, proven by the captured local PostgreSQL after-probe, and bound to the adopted environment with an isolated filestore

#### Scenario: Retained backup provisions a local adopted environment
- **WHEN** adoption selects an exact retained backup UUID and an absent local target database
- **THEN** it SHALL skip remote acquisition, restore through the same bounded local auxiliary Database Manager, and apply the same local target and cleanup postconditions as named-remote adoption

#### Scenario: Source Python starts auxiliary Odoo before target venv exists
- **WHEN** a COPY checkout will create an owned target Python environment and the local auxiliary Database Manager must start first
- **THEN** the auxiliary Odoo uses the configured source project's available interpreter, while the eventual environment runtime uses its distinct owned target interpreter

#### Scenario: Source Python is unavailable
- **WHEN** the configured source project interpreter is missing during auxiliary planning
- **THEN** COPY checkout fails before creating an owned target environment or claiming a ready numbered identity

#### Scenario: Local target postcondition fails closed
- **WHEN** restore returns without the captured local PostgreSQL after-probe finding the exact target
- **THEN** adoption SHALL remain non-ready, retain truthful COPY journal and recovery evidence, remove only proven partial owned resources, and publish no numbered launcher or ready manifest

### Requirement: Shared project dependency input discovery

Primary venv preparation, managed `env checkout --create-venv`, and unhashed `env sync` SHALL use one dependency-input discovery implementation. For each configured addon root it SHALL recursively and deterministically find module directories containing `__manifest__.py`, consider `requirements.txt` in each module and its immediate parent, then consider `requirements.txt` beside configured `odoo-bin` and explicitly configured requirement files. It SHALL canonicalize paths, retain the first occurrence, ignore absent discovered candidates, reject a missing or non-file explicit input with a typed error before mutation, and expose the ordered result in immutable plans. Managed callers SHALL rebase repository-local inputs to their worktree before canonicalization.

#### Scenario: Nested module and parent requirements are discovered

- **WHEN** configured addon roots contain modules at arbitrary nesting depths and requirements in module or immediate-parent directories
- **THEN** every existing candidate is included once in deterministic root and traversal order

#### Scenario: Odoo and explicit requirements follow addon discovery

- **WHEN** Odoo-core and explicit requirement inputs exist
- **THEN** they follow discovered addon inputs and a canonical duplicate remains only at its first occurrence

#### Scenario: Missing explicit input fails before mutation

- **WHEN** an explicitly configured requirement is missing or is not a regular file
- **THEN** planning raises a typed error naming that input before venv, lock, or manifest mutation

#### Scenario: Missing discovered candidate is ignored

- **WHEN** a module, its parent, or the Odoo-bin directory lacks `requirements.txt`
- **THEN** discovery omits that candidate without error

#### Scenario: Managed discovery uses worktree paths

- **WHEN** shared discovery plans a managed checkout or sync
- **THEN** repository-local addon roots, Odoo bin, and explicit requirements are rebased into that worktree

### Requirement: Primary checkout Python environment preparation

The public SDK SHALL provide one immutable primary-checkout venv command builder and convenience operation accepting a Python executable or uv selector and a venv path. The same private preparation owner SHALL also supply every create, validate, dependency, origin, interpreter, and lock step used by opt-in project initialization; init SHALL NOT implement a second preparation path or construct a preparation command during execution. Preparation SHALL resolve a relative venv from the project root, create a missing venv through the existing uv process boundary, resolve the platform-specific venv interpreter, jointly compile non-empty shared dependency inputs and install them into the selected venv using existing uv planning and locking, refresh an existing valid venv without recreating it, and atomically persist the interpreter and trusted origin only after all preparation processes succeed. A non-empty staged dependency lock SHALL be published only after successful synchronization and preparation persistence, with previous manifest, origin, and lock bytes restored if publication fails. An empty input set SHALL create or validate the venv without dependency compilation. Dry-run SHALL expose the redacted immutable plan and perform no filesystem, process, lock, or manifest mutation.

#### Scenario: Missing venv is created and prepared
- **WHEN** primary preparation targets a missing venv with non-empty discovered inputs
- **THEN** the plan creates the venv, jointly compiles and installs the inputs, and persists its interpreter and trusted origin after success

#### Scenario: Existing venv is refreshed
- **WHEN** primary preparation targets an existing valid venv
- **THEN** it skips creation, refreshes dependencies through the same planned inputs, and persists that venv interpreter without claiming replacement by the requested selector

#### Scenario: Empty dependency input set
- **WHEN** shared discovery returns no requirement files
- **THEN** preparation creates or validates the venv and persists its interpreter and trusted origin without compiling, installing, or publishing a dependency lock

#### Scenario: Process failure preserves persisted state
- **WHEN** venv creation, validation, dependency compilation, or installation fails
- **THEN** preparation fails without publishing a new interpreter, trusted origin, or dependency lock

#### Scenario: Persistence failure restores prior bytes
- **WHEN** manifest, trusted-origin, or dependency-lock publication fails after preparation processes succeed
- **THEN** the previous manifest, origin, and dependency lock are restored and staged files are removed

#### Scenario: Init and standalone preparation share one owner
- **WHEN** standalone preparation and integrated init receive the same captured project config, Python selector, and venv path
- **THEN** their preparation portions contain the same ordered inputs, process argv, locks, validation, persistence actions, and failure behavior

#### Scenario: Dry-run is mutation-free
- **WHEN** primary preparation is previewed standalone or within init
- **THEN** it reports Python, venv, interpreter, ordered inputs, uv argv, origin/manifest/lock actions, and following lifecycle steps without mutation or secret exposure

#### Scenario: Failure preserves manifest

- **WHEN** venv creation, validation, dependency compilation, or installation fails
- **THEN** preparation fails without persisting a new interpreter

### Requirement: COPY preparation preserves the running primary
COPY checkout and adoption SHALL use the independent auxiliary Database Manager endpoint contract when a helper must be spawned. They SHALL NOT require stopping the primary Odoo merely because its HTTP port is occupied. Existing target database, filestore, HTTP port, ownership and compensation guarantees SHALL remain unchanged.

#### Scenario: Adopt alongside active primary
- **WHEN** COPY adoption requires a helper while the configured primary is listening
- **THEN** preparation uses an independent helper endpoint, preserves the primary and prepares the target under existing COPY isolation and cleanup rules

### Requirement: COPY restore uses and verifies the target filestore binding

Ordinary COPY checkout and caller-owned COPY adoption SHALL capture one verified target `data_dir` in the immutable checkout plan. The generated environment configuration and every auxiliary Odoo configuration that can execute `/web/database/backup` or `/web/database/restore` for that checkout SHALL use that captured binding. Source backup SHALL read only `filestore/<source_database>` and target restore SHALL write only `filestore/<target_database>`; neither path SHALL alter source filestore files or stop the running primary Odoo. Existing independent helper-port, backup ownership, recovery, and cleanup contracts SHALL remain in force.

After restore existence and neutralization postconditions, but before the catalogue can record `READY`, checkout SHALL query the target database for every non-empty file-backed `ir.attachment.store_fname` and verify that each normalized value resolves to a regular contained file beneath `<data_dir>/filestore/<target_database>`. A target with no file-backed attachments SHALL satisfy this postcondition. An unreadable query, unsafe path, or missing/non-regular file SHALL fail checkout before finalization and SHALL preserve the existing recovery and borrowed-backup rules.

#### Scenario: Ordinary COPY restores into the environment filestore

- **WHEN** ordinary COPY checkout backs up a source with a file-backed attachment and restores a new target
- **THEN** the helper reads the source file from the captured data root, writes the restored file below the target database directory, leaves the source file unchanged, and records `READY` only after the target file is verified

#### Scenario: Adoption uses the same target binding

- **WHEN** caller-owned COPY adoption restores a retained or named-remote backup
- **THEN** its auxiliary restore server, generated environment configuration, attachment postcondition, and cleanup use the same captured target `data_dir` contract as ordinary checkout

#### Scenario: Missing restored file blocks readiness

- **WHEN** target `ir.attachment` contains a non-empty `store_fname` whose contained regular file is absent after restore
- **THEN** checkout does not record `READY` and follows the existing failed or cleanup-failed recovery path without deleting a borrowed backup

#### Scenario: Database without file-backed attachments is valid

- **WHEN** the restored target contains no `ir.attachment` row with a non-empty `store_fname`
- **THEN** the filestore postcondition succeeds without requiring a fabricated marker file

#### Scenario: Running primary remains available

- **WHEN** COPY requires an auxiliary Database Manager while the primary Odoo is listening on its configured port
- **THEN** checkout uses the existing distinct helper port and does not stop, reconfigure, or replace the primary process

### Requirement: Recover an interrupted caller-owned COPY in place

`EnvironmentResource.recover_command()` and `odcli env recover` SHALL finish an already restored caller-owned COPY whose state is `failed`, `cleanup_failed`, or `ready`. The operation SHALL revalidate the adopted project, clean exact commit, private configuration, restore journal, database OID, and cluster ownership before mutation. It SHALL neutralize the captured database through the selected `odoo13` or `odoo13_extended` profile and SHALL publish `ready`, restored journal stage, and applied settings only after SQL read-back and filestore checks succeed. It SHALL NOT restore another archive, DROP the target, change Git, start Odoo, or publish `ready` after a failed check. A repeated run SHALL use a fresh command snapshot. Checkout filestore verification SHALL remain strict. Recovery MAY accept only the explicitly captured `aa/<40 lowercase hex>` missing-file manifest; every unlisted, unsafe, or unreadable attachment path SHALL still fail without deleting attachment rows or files.

#### Scenario: Proven interrupted COPY becomes ready

- **WHEN** a stopped caller-owned COPY still has its restored target and passes recovery revalidation
- **THEN** the same environment becomes `ready` without a new restore, DROP, Git change, or Odoo startup

#### Scenario: Drift does not publish ready

- **WHEN** identity, neutralization, filestore, configuration, or checkout evidence drifts
- **THEN** recovery fails and leaves the previous lifecycle state and restore journal unchanged
