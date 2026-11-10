from __future__ import annotations

import enum
import uuid
from datetime import UTC, datetime

import msgspec

from odoo_instance_sdk.exceptions import ConfigError


class BackupFormat(enum.StrEnum):
    ZIP = "zip"
    DUMP = "dump"


class PostgresClusterState(enum.StrEnum):
    """Lifecycle state of a project-level PostgreSQL cluster.

    UNKNOWN    — not probed (initial).
    UNREACHABLE — endpoint not reachable.
    STARTING   — compose up issued, not yet healthy.
    HEALTHY    — ready.
    STOPPED    — compose stopped.
    UNHEALTHY  — running but healthcheck failing.
    """

    UNKNOWN = "unknown"
    UNREACHABLE = "unreachable"
    STARTING = "starting"
    HEALTHY = "healthy"
    STOPPED = "stopped"
    UNHEALTHY = "unhealthy"


class BackupState(enum.StrEnum):
    DOWNLOADING = "downloading"
    AVAILABLE = "available"
    FAILED = "failed"
    DELETED = "deleted"


class RestoreState(enum.StrEnum):
    COMPLETE = "complete"
    INCOMPLETE = "incomplete"


class PostRestoreCheckpoint(enum.StrEnum):
    RESET_PENDING = "reset_pending"
    RESET_COMPLETE = "reset_complete"
    RESET_NOT_REQUESTED = "reset_not_requested"


class BackupEventType(enum.StrEnum):
    DOWNLOAD_STARTED = "download_started"
    DOWNLOAD_SUCCEEDED = "download_succeeded"
    DOWNLOAD_FAILED = "download_failed"
    VALIDATION_SUCCEEDED = "validation_succeeded"
    VALIDATION_FAILED = "validation_failed"
    VALIDATION_UNAVAILABLE = "validation_unavailable"
    PIN_SET = "pin_set"
    DELETED = "deleted"


class BackupValidationStatus(enum.StrEnum):
    VALID = "valid"
    INVALID = "invalid"
    UNAVAILABLE = "unavailable"


class EnvironmentState(enum.StrEnum):
    """Persisted lifecycle state shared by catalog and monitor contracts."""

    CREATING = "creating"
    READY = "ready"
    FAILED = "failed"
    REMOVING = "removing"
    CLEANUP_FAILED = "cleanup_failed"
    REMOVED = "removed"


class EnvironmentDatabaseMode(enum.StrEnum):
    SHARED = "shared"
    COPY = "copy"


class DatabaseCopyStrategy(enum.StrEnum):
    """How a COPY checkout duplicates the source database."""

    BACKUP = "backup"
    TEMPLATE = "template"


class EnvironmentPythonMode(enum.StrEnum):
    CREATE = "create"
    REUSE = "reuse"


class EnvironmentCodeOwnership(enum.StrEnum):
    """Who owns the repository checkout recorded for an environment."""

    SDK_OWNED = "sdk_owned"
    CALLER_OWNED = "caller_owned"
    UNKNOWN = "unknown"


class BackupBranchOrigin(enum.StrEnum):
    EXPLICIT = "explicit"
    CONFIGURED = "configured"
    UNKNOWN = "unknown"


class BackupProvenanceStatus(enum.StrEnum):
    MATCHED = "matched"
    MISMATCHED = "mismatched"
    UNKNOWN = "unknown"


class BackupFreshness(enum.StrEnum):
    FRESH = "fresh"
    STALE = "stale"
    MISSING = "missing"
    UNAVAILABLE = "unavailable"


class DatabasePreparationAction(enum.StrEnum):
    DOWNLOAD = "download"
    RESTORE = "restore"
    RESET_ADMIN_PASSWORD = "reset_admin_password"
    SWITCH_DEFAULT = "switch_default"


class Backup(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    """A successfully downloaded backup.

    Convention: ``downloaded_at`` is timezone-aware (UTC). ``NoBackup`` also
    uses a tz-aware default. Downstream code that reads
    ``db.backup.downloaded_at`` on a ``Backup | NoBackup`` union can rely on
    the value being tz-aware.
    """

    id: uuid.UUID
    source_base_url: str
    database_name: str
    format: BackupFormat
    filestore_requested: bool
    path: str
    filename: str
    size_bytes: int
    sha256: str
    downloaded_at: datetime
    source_git_branch: str | None = None
    source_name: str | None = None
    pinned: bool = False
    warnings: tuple[str, ...] = ()


class LocalArchiveRestoreSource(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    """A caller-owned local Odoo ZIP selected for a restore."""

    path: str


class BackupDownloadFailureContext(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    """Secret-free identity and catalogue state retained after a download failure."""

    backup_id: uuid.UUID
    state: BackupState
    published: bool


class NoBackup(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    id: uuid.UUID = uuid.UUID(int=0)
    source_base_url: str = ""
    database_name: str = ""
    format: BackupFormat | None = None
    filestore_requested: bool = False
    path: str = ""
    filename: str = ""
    size_bytes: int = 0
    sha256: str = ""
    downloaded_at: datetime = datetime.fromtimestamp(0, UTC)
    source_git_branch: str | None = None


class DevelopmentEnvironment(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    id: uuid.UUID
    name: str
    repository_root: str
    git_common_dir: str
    branch: str
    base_ref: str
    worktree_path: str
    generated_config_path: str
    python_environment_path: str
    python_environment_owned: bool
    dependency_lock_path: str
    http_interface: str
    http_port: int
    db_mode: EnvironmentDatabaseMode
    db_copy_strategy: DatabaseCopyStrategy | None = None
    source_db_name: str | None = None
    target_db_name: str | None = None
    target_filestore_path: str | None = None
    backup_id: uuid.UUID | None = None
    state: EnvironmentState
    created_at: datetime
    last_used_at: datetime | None = None
    removed_at: datetime | None = None
    last_error: str | None = None
    warnings: tuple[str, ...] = ()
    project_id: str | None = None
    checkout_repository_root: str | None = None
    checkout_git_common_dir: str | None = None
    checkout_commit_sha: str | None = None
    code_ownership: EnvironmentCodeOwnership = EnvironmentCodeOwnership.UNKNOWN
    artifact_root: str | None = None
    adoption_input_fingerprint: str | None = None


class BackupProvenanceComparison(
    msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True
):
    status: BackupProvenanceStatus
    expected_base_ref: str
    recorded_branch: str | None
    source_name: str | None = None
    source_base_url: str | None = None
    database_name: str | None = None
    resolved_base_revision: str | None = None
    backup_id: uuid.UUID | None = None


class DatabaseRefreshOptions(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    restore: bool = False
    source_branch: str | None = None
    remote_name: str | None = None
    reset_admin_password: bool = False


class DatabasePreparationResult(
    msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True
):
    mode: DatabasePreparationAction
    backup: Backup | None = None
    source_kind: str | None = None
    backup_id: uuid.UUID | None = None
    source_git_branch: str | None = None
    branch_origin: BackupBranchOrigin = BackupBranchOrigin.UNKNOWN
    restored_database: str | None = None
    target_database: str | None = None
    effective_config: str | None = None
    managed_filestore: str | None = None
    project_id: str | None = None
    binding_published: bool = False
    failure_reason: str | None = None
    admin_password_reset: bool = False
    default_switched: bool = False
    previous_default: str | None = None
    effective_default: str | None = None
    retained_artifacts: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


class RestoreCompletionAction(enum.StrEnum):
    UPDATE_MODULE = "update_module"
    RESET_ADMIN = "reset_admin"
    ADVANCE_CHECKPOINT = "advance_checkpoint"
    SWITCH_DEFAULT = "switch_default"


class RestoreCompletionPlan(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    target_database: str
    checkpoint: PostRestoreCheckpoint | None
    modules: tuple[str, ...]
    actions: tuple[RestoreCompletionAction, ...]
    previous_default: str | None
    effective_default: str | None
    no_op: bool = False


class RestoreCompletionFailureContext(
    msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True, omit_defaults=True
):
    target_database: str
    checkpoint: PostRestoreCheckpoint | None
    completed_stages: tuple[str, ...] = ()
    pending_stage: str | None = None
    requested_modules: tuple[str, ...] = ()
    previous_default: str | None = None
    effective_default: str | None = None
    published: bool = False


class RestoreCompletionResult(
    msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True
):
    target_database: str
    checkpoint: PostRestoreCheckpoint | None
    completed_stages: tuple[str, ...]
    pending_stage: str | None
    requested_modules: tuple[str, ...]
    previous_default: str | None
    effective_default: str
    published: bool
    no_op: bool = False


class AdminPasswordResetResult(
    msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True
):
    database: str
    completed: bool
    xml_id: str
    environment_id: uuid.UUID | None = None
    provenance: str = "environment"


class EnvironmentCheckoutPlan(
    msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True
):
    name: str
    branch: str
    effective_base_ref: str
    db_mode: EnvironmentDatabaseMode
    db_copy_strategy: DatabaseCopyStrategy = DatabaseCopyStrategy.BACKUP
    source_database: str | None
    target_database: str | None
    python_mode: EnvironmentPythonMode
    provenance: BackupProvenanceComparison
    freshness: BackupFreshness
    preparation_actions: tuple[DatabasePreparationAction, ...]
    warnings: tuple[str, ...]


class EnvironmentCheckoutResult(
    msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True
):
    environment: DevelopmentEnvironment
    plan: EnvironmentCheckoutPlan
    warnings: tuple[str, ...] = ()


class Database(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    name: str
    backup: Backup | NoBackup


class BackupEvent(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    backup_id: uuid.UUID
    sequence: int
    event_type: BackupEventType
    occurred_at: datetime
    path: str | None = None
    validator: str | None = None
    exit_code: int | None = None
    message: str | None = None


class BackupValidationResult(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    valid: bool
    errors: tuple[str, ...] = ()
    error_code: str | None = None
    db_name: str | None = None
    db_version: str | None = None


class BackupDeletionResult(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    file_existed: bool
    already_deleted: bool
    deleted_at: datetime


class BackupPinResult(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    """The resulting pin state for one exact catalogue UUID."""

    backup_id: uuid.UUID
    pinned: bool
    changed: bool


class BackupPruneSkip(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    """One backup excluded from a captured prune plan or execution."""

    backup_id: uuid.UUID
    reason: str
    size_bytes: int = 0


class BackupPruneCandidate(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    """The immutable file identity captured before prune execution."""

    backup_id: uuid.UUID
    path: str
    file_identity: tuple[int, int]
    size_bytes: int


class BackupRestoreLink(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    """One recorded restore binding for a retained backup."""

    db_host: str
    db_port: int
    database_name: str
    restored_at: datetime


class BackupEnvironmentLink(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    """One environment checkout linked to a retained backup."""

    environment_id: str
    name: str
    state: str
    target_database: str | None


class BackupInspectResult(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    """State-aware catalogue projection for one complete backup UUID."""

    id: uuid.UUID
    source_base_url: str
    database_name: str
    format: BackupFormat
    filestore_requested: bool
    path: str
    filename: str
    size_bytes: int
    sha256: str
    downloaded_at: datetime
    source_git_branch: str | None
    source_name: str | None = None
    pinned: bool = False
    state: BackupState
    catalogue_time: datetime
    file_present: bool
    recorded_bytes: int | None
    occupied_bytes: int | None
    history: tuple[BackupEvent, ...]
    restore_links: tuple[BackupRestoreLink, ...]
    environment_links: tuple[BackupEnvironmentLink, ...]


class BackupRetentionPolicy(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    """Effective user-level backup retention policy."""

    retention_days: int = 14
    auto_prune: bool = False
    path: str = ""

    def __post_init__(self) -> None:
        if isinstance(self.retention_days, bool) or not isinstance(self.retention_days, int):
            raise ConfigError("retention_days must be a positive integer")
        if self.retention_days <= 0:
            raise ConfigError("retention_days must be a positive integer")
        if type(self.auto_prune) is not bool:
            raise ConfigError("auto_prune must be a boolean")


class BackupRetentionUpdateResult(
    msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True
):
    """Result of reading or updating the user retention policy."""

    policy: BackupRetentionPolicy
    changed: bool = False


class BackupPrunePlan(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    """A project-scoped retention decision captured before any deletion."""

    project_id: str
    policy: BackupRetentionPolicy
    policy_fingerprint: str
    cutoff: datetime
    candidates: tuple[BackupPruneCandidate, ...] = ()
    protected: tuple[BackupPruneSkip, ...] = ()
    skipped: tuple[BackupPruneSkip, ...] = ()

    @property
    def candidate_bytes(self) -> int:
        return sum(item.size_bytes for item in self.candidates)

    @property
    def protected_ids(self) -> tuple[uuid.UUID, ...]:
        return tuple(item.backup_id for item in self.protected)

    @property
    def skipped_ids(self) -> tuple[uuid.UUID, ...]:
        return tuple(item.backup_id for item in self.skipped)


class BackupPruneResult(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    """Truthful outcome of one captured prune execution."""

    plan: BackupPrunePlan
    deleted_ids: tuple[uuid.UUID, ...] = ()
    skipped_ids: tuple[uuid.UUID, ...] = ()
    failed_ids: tuple[uuid.UUID, ...] = ()
    removed_bytes: int = 0
    skipped: tuple[BackupPruneSkip, ...] = ()
    failures: tuple[BackupPruneSkip, ...] = ()
    dry_run: bool = False
    policy_changed: bool = False
    warnings: tuple[str, ...] = ()

    @property
    def actual_removed_bytes(self) -> int:
        return self.removed_bytes


class CopyReplacementResult(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    """Outcome of replacing a stopped COPY environment database and filestore."""

    backup_id: uuid.UUID
    environment_id: uuid.UUID
    database: str
    filestore: str
    admin_password_reset: bool = False
    rollback_artifacts_removed: bool = True
