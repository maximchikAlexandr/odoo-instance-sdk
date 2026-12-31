from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from odoo_instance_sdk.execution import JsonValue
    from odoo_instance_sdk.models.debug import DebugSnapshot

type PlanJsonValue = (
    bool | int | float | str | list[PlanJsonValue] | dict[str, PlanJsonValue] | None
)


class OdooInstanceSdkError(Exception):
    """Base exception for all SDK errors."""


class BackupPolicyError(OdooInstanceSdkError):
    """Base for typed backup validation/restore preflight failures.

    Each subclass carries a stable ``code`` and a secret-free ``details``
    mapping so the CLI transports (Rich/JSON/TOON) can distinguish error
    kinds without re-deriving them.
    """

    code: str = "backup_policy"

    def __init__(self, message: str, *, details: Mapping[str, PlanJsonValue] | None = None) -> None:
        self.details: dict[str, PlanJsonValue] = dict(details or {})
        super().__init__(message)


class BackupCorruptError(BackupPolicyError):
    """Malformed ZIP or CRC failure (``backup_corrupt``)."""

    code = "backup_corrupt"


class BackupUnsafeError(BackupPolicyError):
    """Path traversal, duplicate/encrypted/unsupported members, or a non-
    ``dump.sql`` member whose compression ratio exceeds 100 (``backup_unsafe``)."""

    code = "backup_unsafe"


class BackupOperatorLimitError(BackupPolicyError):
    """Archive exceeds ``backup.max_uncompressed_bytes`` (``backup_operator_limit``)."""

    code = "backup_operator_limit"


class BackupInsufficientDiskError(BackupPolicyError):
    """Restore preflight found insufficient local disk space (``backup_insufficient_disk``)."""

    code = "backup_insufficient_disk"


class BackupUnsupportedFormatError(BackupPolicyError):
    """Recognized local backup format that this source cannot restore."""

    code = "backup_unsupported_format"

    def __init__(self) -> None:
        super().__init__(
            "unsupported local backup format: PostgreSQL custom dump",
            details={"format": "postgres_custom_dump"},
        )


class BackupUnknownFormatError(BackupPolicyError):
    """Unrecognized local backup content."""

    code = "backup_unknown_format"

    def __init__(self) -> None:
        super().__init__(
            "unrecognized local backup format",
            details={"format": "unknown"},
        )


class BackupDiskInspectionError(BackupPolicyError):
    """Restore preflight could not inspect the destination filesystem."""

    code = "backup_disk_inspection"

    def __init__(
        self,
        *,
        requested_path: str,
        inspection_path: str | None,
        reason: str,
    ) -> None:
        details: dict[str, PlanJsonValue] = {
            "requested_path": requested_path,
            "reason": reason,
        }
        if inspection_path is not None:
            details["inspection_path"] = inspection_path
        super().__init__("restore disk inspection failed", details=details)


class ConfigError(OdooInstanceSdkError):
    """Invalid configuration."""  # ponytail: spec-mandated, not yet raised in this slice


class CommandTimeoutError(OdooInstanceSdkError):
    """CLI command exceeded timeout."""  # ponytail: spec-mandated, not yet raised in this slice


class PlanError(OdooInstanceSdkError):
    """Base class for an expected command-planning failure."""

    code = "plan_error"

    def __init__(
        self,
        message: str,
        *,
        details: Mapping[str, PlanJsonValue] | None = None,
    ) -> None:
        self.details: dict[str, PlanJsonValue] = dict(details or {})
        super().__init__(message)


class PlanValidationError(PlanError):
    """Captured inputs do not satisfy the operation's planning contract."""

    code = "plan_validation"


class ScaffoldError(PlanError):
    """A scaffold plan was rejected or the native renderer failed."""

    code = "scaffold_failed"

    def __init__(
        self,
        message: str,
        *,
        code: str = "scaffold_failed",
        details: Mapping[str, PlanJsonValue] | None = None,
    ) -> None:
        super().__init__(message, details=details)
        self.code = code


class ProjectRemovalError(PlanError):
    """A project removal plan or one of its guarded actions failed."""

    code = "project_removal_failed"


class PublicationError(PlanError):
    """A publication setting, runtime, or owned-route operation failed."""

    code = "publication_failed"


class ModuleOperationInProgressError(PlanError):
    """Odoo rejected an update because another module operation is active."""

    code = "module_operation_in_progress"


class GitWorkflowError(PlanError):
    """Base class for expected Git workflow planning failures."""

    code = "git_workflow_error"


class GitScopeError(GitWorkflowError):
    """The staged index cannot be reduced to one safe Odoo scope."""

    code = "git_scope_error"


class GitAbsorbNotFoundError(GitWorkflowError):
    """The optional git-absorb executable is not installed."""

    code = "git_absorb_not_found"

    def __init__(self) -> None:
        super().__init__(
            "git-absorb was not found; install it with your system package manager and retry"
        )


class GitCheckFailedError(GitWorkflowError):
    """Git history validation found one or more violations."""

    code = "git_check_failed"


class GitSyncError(GitWorkflowError):
    """Git synchronization cannot safely continue."""

    code = "git_sync_failed"


class GitLabCredentialError(PlanError):
    """Credential configuration is absent, malformed, or unsafe."""

    code = "gitlab_credential_error"


class GitLabIdentityError(PlanError):
    """The selected GitLab token did not prove the configured identity."""

    code = "gitlab_identity_error"


class GitLabPublicationError(PlanError, ValueError):
    """A GitLab merge-request or project-upload operation failed safely."""

    code = "gitlab_publication_error"


class GitRepositoryError(PlanError):
    """A generic repository cannot be resolved or safely revalidated."""

    code = "git_repository_error"


class GitRepositoryChangedError(GitRepositoryError):
    """Repository evidence changed after an immutable snapshot was captured."""

    code = "git_repository_changed"


class StalePlanError(PlanError):
    """A captured precondition changed before execution began."""

    code = "stale_plan"

    def __init__(
        self,
        message: str = "captured execution precondition changed",
        *,
        expected: PlanJsonValue | None = None,
        actual: PlanJsonValue | None = None,
    ) -> None:
        self.expected = expected
        self.actual = actual
        details: dict[str, PlanJsonValue] = {}
        if expected is not None:
            details["expected"] = expected
        if actual is not None:
            details["actual"] = actual
        super().__init__(message, details=details)


class UnplannedStepError(PlanError):
    """Execution requested a step absent from the immutable snapshot."""

    code = "unplanned_step"

    def __init__(self, step_id: str, *, reason: str = "step is not in the plan") -> None:
        self.step_id = step_id
        super().__init__(f"Unplanned execution step {step_id!r}: {reason}")


class DuplicateStepError(PlanError):
    """Execution requested one captured step more than once."""

    code = "duplicate_step"

    def __init__(self, step_id: str) -> None:
        self.step_id = step_id
        super().__init__(f"Execution step {step_id!r} was consumed more than once")


class OmittedStepError(PlanError):
    """The operation callback completed without consuming all captured steps."""

    code = "omitted_step"

    def __init__(self, step_ids: tuple[str, ...]) -> None:
        self.step_ids = step_ids
        super().__init__(f"Execution omitted planned steps: {', '.join(step_ids)}")


class ProcessNotFoundError(OdooInstanceSdkError):
    """Process ID not found in registry."""


class ProcessExitedBeforeReady(OdooInstanceSdkError):
    """Linked process exited before readiness was reached."""


class ReadinessTimeoutError(OdooInstanceSdkError):
    """Readiness polling timed out."""

    def __init__(self, timeout: float, last_status: str | None = None) -> None:
        self.timeout = timeout
        self.last_status = last_status
        super().__init__(
            f"Readiness not reached within {timeout}s"
            + (f"; last status: {last_status}" if last_status else "")
        )


class InvalidBaseUrlError(OdooInstanceSdkError):
    """Invalid base URL format."""


class InstanceConfigurationError(OdooInstanceSdkError):
    """Invalid or incomplete instance configuration."""


class DetachedLaunchCleanupError(InstanceConfigurationError):
    """Readiness failed and the process created by detached launch survived cleanup."""

    code = "detached_cleanup_failed"

    def __init__(self, pid: int, owner_kind: str, owner_id: str, reason: str) -> None:
        self.pid = pid
        self.owner_kind = owner_kind
        self.owner_id = owner_id
        self.reason = reason
        super().__init__(
            f"detached readiness cleanup failed; surviving owned process "
            f"pid={pid} owner={owner_kind}:{owner_id}: {reason}"
        )


class LogfileAccessError(InstanceConfigurationError):
    """The configured logfile cannot be opened for reading."""

    def __init__(self, path: str, reason: str) -> None:
        self.path = path
        self.reason = reason
        super().__init__(
            f"logfile missing or unreadable: {path} ({reason}); "
            "set logfile in the bound odoo.conf and ensure the file exists"
        )


class LogQueryError(OdooInstanceSdkError):
    """Stable structured-log failure that never includes a filesystem path."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: dict[str, str] | None = None,
    ) -> None:
        self.code = code
        self.details = dict(details or {})
        super().__init__(message)


class LogfileUnwritableError(InstanceConfigurationError):
    """The resolved fallback logfile cannot be created or opened for writing."""

    error_code = "logfile_unwritable"

    def __init__(self, path: str, reason: str) -> None:
        self.path = path
        self.reason = reason
        super().__init__(f"logfile_unwritable: {path} ({reason})")


class MasterPasswordRequiredError(OdooInstanceSdkError):
    """Master password is required for this operation."""


class AdminPasswordRequiredError(OdooInstanceSdkError):
    """A user-supplied administrator password secret is required.

    Raised before any restore/drop mutation when no secret was provided via
    the interactive prompt, ``ODCLI_ADMIN_PASSWORD`` process environment, or
    project ``.odcli/.env``.  The exception text never includes the secret.
    """

    code = "admin_password_required"


class NonLocalInstanceError(OdooInstanceSdkError):
    """Operation not allowed on non-local instance."""


class DatabaseError(OdooInstanceSdkError):
    """Odoo database HTTP endpoint error."""

    def __init__(self, status_code: int, message: str, body: bytes) -> None:
        self.status_code = status_code
        self.message = message
        self.body = body
        super().__init__(message)


class SecretStoreError(OdooInstanceSdkError):
    """Base class for bounded encrypted secret-store failures."""

    code = "secret_store_error"


class SecretStoreUnavailableError(SecretStoreError):
    """The optional SQLCipher support or a required store file is unavailable."""

    code = "secret_store_unavailable"


class SecretStoreCorruptError(SecretStoreError):
    """The encrypted store cannot be safely opened or has an invalid schema."""

    code = "secret_store_corrupt"


class SecretStoreRecordError(SecretStoreError):
    """A present encrypted record is malformed and cannot be used."""

    code = "secret_store_record_invalid"


class SecretStoreIdentityConflictError(SecretStoreRecordError):
    """A proposed secret identity is already owned by another record."""

    code = "secret_store_identity_conflict"


class SecretStoreConflictError(SecretStoreError):
    """A compare-and-swap mutation used a stale record revision."""

    code = "secret_store_conflict"


class SecretStoreBusyError(SecretStoreError):
    """The bounded SQLCipher busy window expired."""

    code = "secret_store_busy"


class BackupCatalogError(OdooInstanceSdkError):
    """Backup catalog operation failed."""


class BackupNotFoundError(OdooInstanceSdkError):
    """Backup not found in catalog."""


class BackupNotAvailableError(OdooInstanceSdkError):
    """Backup file is not available on disk."""


class BackupValidationUnavailableError(OdooInstanceSdkError):
    """Backup validation is not available for this backup."""


class DatabaseAlreadyExistsError(OdooInstanceSdkError):
    """Target database already exists."""


class RestoreFailedError(OdooInstanceSdkError):
    """Database restore failed."""


class DropFailedError(OdooInstanceSdkError):
    """Database drop failed."""


class BackupDownloadError(OdooInstanceSdkError):
    """Backup download failed."""


class DatabaseManagerUnavailableError(OdooInstanceSdkError):
    """Database manager endpoint unavailable or listing disabled."""


class DatabaseReconciliationError(PlanError):
    """A database observation is not safe to reconcile."""

    code = "database_reconciliation"

    def __init__(self, reason: str, message: str | None = None) -> None:
        self.reason = reason
        super().__init__(message or f"database reconciliation refused: {reason}")


class RemoteDatabaseResolutionError(OdooInstanceSdkError):
    """Base for remote database name resolution failures.

    Each subclass carries a stable ``code`` and a secret-free ``details``
    mapping so the CLI transports can distinguish resolution failures.
    """

    code: str = "remote_database_resolution"

    def __init__(self, message: str, *, details: Mapping[str, PlanJsonValue] | None = None) -> None:
        self.details: dict[str, PlanJsonValue] = dict(details or {})
        super().__init__(message)


class RemoteDatabaseNoneError(RemoteDatabaseResolutionError):
    """Instance exposes zero databases (``remote_database_none``)."""

    code = "remote_database_none"


class RemoteDatabaseAmbiguousError(RemoteDatabaseResolutionError):
    """Instance exposes multiple databases (``remote_database_ambiguous``)."""

    code = "remote_database_ambiguous"


class RemoteDatabaseListUnavailableError(RemoteDatabaseResolutionError):
    """Database list could not be obtained (``remote_database_list_unavailable``)."""

    code = "remote_database_list_unavailable"


class PgAdminError(OdooInstanceSdkError):
    """Base for sanitized pgAdmin operation errors."""


class PgAdminEnvironmentNotFoundError(PgAdminError):
    """The requested environment is not present in the catalog."""

    def __init__(self) -> None:
        super().__init__("environment was not found")


class PgAdminNotEligibleError(PgAdminError):
    """The selected environment does not satisfy the pgAdmin preconditions."""

    def __init__(self) -> None:
        super().__init__("pgAdmin is not eligible for this environment")


class PgAdminDatabaseNotFoundError(PgAdminError):
    """The selected environment database is confirmed absent."""

    def __init__(self) -> None:
        super().__init__("selected database was not found")


class PgAdminUnavailableError(PgAdminError):
    """The pgAdmin operation could not safely complete."""

    def __init__(self) -> None:
        super().__init__("pgAdmin is unavailable")


class ProjectManifestNotFoundError(ConfigError):
    """Project manifest `.odcli/project.toml` not found."""

    def __init__(self, project_path: str, *, hint: str = "odcli init") -> None:
        self.project_path = project_path
        super().__init__(
            f"Project manifest not found at {project_path}/.odcli/project.toml — run {hint}"
        )


class VscodeImportError(ConfigError):
    """VS Code launch profile import failed."""


class ProjectContextError(OdooInstanceSdkError):
    """Project context could not be resolved."""


class EnvironmentNotFoundError(OdooInstanceSdkError):
    """Environment not found."""

    def __init__(self, selector: str) -> None:
        self.selector = selector
        super().__init__(f"Environment not found for selector {selector!r}")


class EnvironmentConflictError(OdooInstanceSdkError):
    """Environment conflict (duplicate active env, port, ambiguous selector)."""

    def __init__(
        self, code: str, message: str, *, details: dict[str, JsonValue] | None = None
    ) -> None:
        self.code = code
        self.details = details or {}
        super().__init__(message)


class EnvironmentResolutionError(EnvironmentConflictError):
    """Environment selector could not be resolved unambiguously."""

    def __init__(self, message: str, *, candidates: list[str] | None = None) -> None:
        self.candidates = candidates or []
        super().__init__(
            "environment_resolution",
            message,
            details={"candidates": cast("JsonValue", list(self.candidates))},
        )


class LockConflictError(OdooInstanceSdkError):
    """An flock could not be acquired (held by another process)."""

    def __init__(self, lock_path: str, *, mode: str) -> None:
        self.lock_path = lock_path
        self.mode = mode
        super().__init__(f"Lock conflict on {lock_path} ({mode}): held by another process")


class PostgresClusterError(OdooInstanceSdkError):
    """Base for PostgresCluster lifecycle errors (messages are redacted)."""


class PostgresImageNotTrustedError(PostgresClusterError):
    """A repository-selected image was not explicitly approved by this user."""


class PostgresClusterNotOwnedError(PostgresClusterError):
    """stop() invoked on an externally owned cluster."""


class PostgresClusterUnreachableError(PostgresClusterError):
    """External cluster endpoint is not reachable during ensure_running()."""


class PostgresClusterUnhealthyError(PostgresClusterError):
    """Managed compose cluster is running but healthcheck fails."""


class PostgresClusterStartError(PostgresClusterError):
    """`docker compose up` failed (non-timeout)."""

    def __init__(self, message: str, *, returncode: int) -> None:
        self.returncode = returncode
        super().__init__(message)


class PostgresClusterStopError(PostgresClusterError):
    """`docker compose stop` failed (non-timeout)."""

    def __init__(self, message: str, *, returncode: int) -> None:
        self.returncode = returncode
        super().__init__(message)


class PostgresClusterTimeoutError(PostgresClusterError):
    """ensure_running() timed out before the cluster became healthy."""

    def __init__(self, timeout: float) -> None:
        self.timeout = timeout
        super().__init__(f"Postgres cluster did not become healthy within {timeout}s")


class PostgresComposeUnavailableError(PostgresClusterError):
    """Docker / Docker Compose CLI is not available on PATH."""


class PostgresComposeInvalidError(PostgresClusterError):
    """Generated compose.yaml failed `docker compose config` validation."""


class PostgresPortCollisionError(PostgresClusterError):
    """Configured/persisted port is not free at compose up time."""


class MailError(OdooInstanceSdkError):
    """Base for shared GreenMail and database mail setup failures."""

    code = "mail_failed"


class MailConnectionError(MailError):
    """GreenMail or the selected runtime could not be reached."""

    code = "mail_connection"


class MailTimeoutError(MailError):
    """GreenMail stayed unready until the deadline."""

    code = "mail_timeout"


class MailNotOwnedError(MailError):
    """The named container or network belongs to someone else."""

    code = "mail_not_owned"


class MailRuntimeAmbiguousError(MailError):
    """More than one Odoo container matches the selected HTTP port."""

    code = "mail_runtime_ambiguous"


class MailFetchmailMissingError(MailError):
    """The selected database does not have fetchmail installed."""

    code = "mail_fetchmail_missing"


class MailInboundModelError(MailError):
    """No concrete inbound model is available for the fetchmail server."""

    code = "mail_inbound_model_missing"


class MailSnapshotMissingError(MailError):
    """Undo was requested before this database was configured."""

    code = "mail_snapshot_missing"


class MailCredentialsError(MailError):
    """The owner-only mailbox credential file is missing or empty."""

    code = "mail_credentials_missing"


class MailConfigureError(MailError):
    """The Odoo mail transaction failed without a more specific mail code."""

    code = "mail_configure_failed"


class MonitorError(OdooInstanceSdkError):
    """Monitor snapshot failed (messages are redacted)."""


class BugReportError(OdooInstanceSdkError):
    """Base for typed bug-report draft/submit failures."""

    def __init__(
        self,
        message: str,
        *,
        details: Mapping[str, PlanJsonValue] | None = None,
    ) -> None:
        self.details: dict[str, PlanJsonValue] = dict(details or {})
        super().__init__(message)


class BugReportNotFoundError(BugReportError):
    """The referenced bug-report draft directory does not exist."""

    code = "bug_report_not_found"


class BugReportInvalidError(BugReportError):
    """The draft failed local structure/size/redaction validation."""

    code = "bug_report_invalid"


class BugReportReviewRequiredError(BugReportError):
    """Submission is blocked by a missing or stale independent review."""

    code = "bug_report_review_required"


class BugReportReviewLimitError(BugReportError):
    """Three review rounds returned changes_requested; publish is stopped."""

    code = "bug_report_review_limit"


class BugReportStaleHashError(BugReportError):
    """The approved review hash does not match the current payload."""

    code = "bug_report_stale_hash"


class BugReportOutcomeUnknownError(BugReportError):
    """The ``gh`` create outcome is uncertain after timeout/failure."""

    code = "submit_outcome_unknown"


class UpdateError(OdooInstanceSdkError):
    """Base for typed ``odcli update`` failures."""


class UnsupportedInstallError(UpdateError):
    """The current install cannot be self-updated by ``odcli update``."""

    def __init__(
        self,
        message: str,
        *,
        manual_argv: tuple[str, ...] | None = None,
    ) -> None:
        self.manual_argv = manual_argv
        super().__init__(message)


class PreflightFailedError(UpdateError):
    """A preflight check blocked the update before any mutation."""


class UpdateIncompleteError(UpdateError):
    """The update did not finish; the journal and snapshot are preserved."""


class UpdateRolledBackError(UpdateError):
    """The update failed and the previous revision was restored."""


class DebugError(OdooInstanceSdkError):
    """One stable debug failure, with the latest snapshot when one exists."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        hint: str | None = None,
        state: str | None = None,
        snapshot: DebugSnapshot | None = None,
    ) -> None:
        self.code = code
        self.hint = hint
        self.state = state
        self.snapshot = snapshot
        super().__init__(message)
