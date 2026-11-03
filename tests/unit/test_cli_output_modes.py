from __future__ import annotations

import ast
import inspect
import json
import re
import sys
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Literal, NoReturn, TypeVar, cast
from unittest.mock import MagicMock, patch

import click
import msgspec
import pytest
from click.testing import CliRunner, Result

if TYPE_CHECKING:
    from rich.console import Console

import odoo_instance_sdk.commands.cli_parts.callbacks as _cli_callbacks  # noqa: F401
from odoo_instance_sdk.cli import _rich_shell_projection, cli
from odoo_instance_sdk.commands import (
    backup as _backup_commands,
    backup_retention as _backup_retention_commands,
    output as output_commands,
    remote as _remote_commands,
)
from odoo_instance_sdk.commands.cli_parts.registration import _LazyCommand
from odoo_instance_sdk.commands.context import ResolvedContext
from odoo_instance_sdk.commands.output import (
    JsonValue,
    OutputDocument,
    OutputError,
    OutputMode,
    action_command,
    build_envelope,
    emit,
    emit_json_envelope,
    fail,
    failure_document,
    model_to_dict,
    output_options,
    resolve_output_mode,
    rich_print,
    run_or_preview,
    run_rich_bounded,
    success_document,
)
from odoo_instance_sdk.execution import (
    ActionStep,
    Command,
    ExecutionPlan,
    ProcessStep,
    SemanticPlanObservation,
)
from odoo_instance_sdk.internal.doctor import CheckResult, DoctorReport
from odoo_instance_sdk.internal.pg.drop import DatabaseDropResult
from odoo_instance_sdk.internal.proc import (
    PreparedAction,
    PreparedStep,
    PrivateJsonValue,
    RecordingExecutor,
    RunContext,
)
from odoo_instance_sdk.internal.resource_inventory import ResourceInventory
from odoo_instance_sdk.models import (
    AdminPasswordResetResult,
    BackupFreshness,
    BackupProvenanceComparison,
    BackupProvenanceStatus,
    CheckoutInventory,
    ClusterEndpoint,
    ClusterSnapshot,
    CommandResult,
    DatabaseFootprint,
    DatabaseInventoryItem,
    DatabaseInventoryResult,
    DatabasePreparationAction,
    DatabasePreparationResult,
    DepsDistributionDetail,
    DepsMissingImport,
    DepsVerifyResult,
    DevelopmentEnvironment,
    EnvironmentArtifacts,
    EnvironmentCheckoutPlan,
    EnvironmentCodeOwnership,
    EnvironmentPythonMode,
    EnvironmentSnapshot,
    GitActivity,
    GitActivityState,
    GitDiff,
    OdooTestResult,
    PgAdminEligibility,
    PgAdminEligibilityState,
    PortObservation,
    PostgresClusterState,
    ProcessInventory,
    ProjectRemovalResult,
    ProjectStorageFootprint,
    ProjectSummary,
    PythonEnvFootprint,
    RuntimeMetrics,
    RuntimeState,
    Snapshot,
    StartConfig,
    StorageFootprint,
)
from odoo_instance_sdk.project import ProjectConfig
from odoo_instance_sdk.resources.environment import EnvironmentDatabaseMode, EnvironmentState
from odoo_instance_sdk.resources.postgres import PostgresCluster
from tests.integration.real_odoo.contracts import cli_leaf_paths, validate_leaf_metadata

T = TypeVar("T")


def _resolved_context(client: object, source: object, instance: object) -> ResolvedContext:
    return ResolvedContext(
        client=cast("Any", client),
        source=cast("DevelopmentEnvironment", source),
        instance=cast("Any", instance),
        provenance="explicit",
    )


def _emit_plan(command: Command[T], *, command_name: str, mode: OutputMode) -> int:
    return emit(
        success_document(
            command=command_name,
            result=model_to_dict(command.plan),
            dry_run=True,
        ),
        mode,
    )


CliLeafClass = Literal[
    "bounded-read-only",
    "process-previewable-read-only",
    "mutating-or-spawning",
    "native-passthrough",
    "rich-live",
    "jsonl-stream",
]


@dataclass(frozen=True)
class PublicLeafCase:
    """Test-owned characterization row for one registered public CLI leaf."""

    path: tuple[str, ...]
    args: tuple[str, ...]
    classification: CliLeafClass = "bounded-read-only"
    requires_dry_run: bool = False
    sdk_primitive: str | None = None
    cli_only_reason: str | None = None
    aliases: tuple[tuple[str, ...], ...] = ()
    exception_reason: str | None = None
    variants: tuple[CliLeafClass, ...] = ()
    e2e_disposition: Literal["critical", "focused", "smoke", "not-applicable"] | None = None
    e2e_evidence: tuple[str, ...] = ()
    e2e_rationale: str = ""
    success_suffix: tuple[str, ...] = ()
    failure_suffix: tuple[str, ...] = ()
    success_path_argument: bool = False
    failure_args: tuple[str, ...] | None = None
    interactive: bool = False

    @property
    def is_bounded(self) -> bool:
        return self.classification in {
            "bounded-read-only",
            "process-previewable-read-only",
            "mutating-or-spawning",
        }


# Invocation arguments, variants, and E2E evidence are deliberately test-only.
_PUBLIC_LEAF_DATA: tuple[PublicLeafCase, ...] = (
    PublicLeafCase(
        ("init",),
        (
            "init",
            "--no-input",
            "--allow-partial",
            "--odoo-bin",
            "/opt/odoo/odoo-bin",
            "--dry-run",
            "--project",
        ),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="init_project_command",
        e2e_disposition="smoke",
        e2e_evidence=(
            "E2E-SM-01",
            "E2E-CP-01",
        ),
        e2e_rationale="manifest/target project, resumable Compose postconditions, and truthful no-op metadata",
        success_path_argument=True,
        failure_args=("init", "--no-input"),
    ),
    PublicLeafCase(
        ("prepare-venv",),
        (
            "prepare-venv",
            "--python",
            sys.executable,
            "--venv",
            ".venv",
            "--dry-run",
            "--project",
        ),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="prepare_venv_command",
        e2e_disposition="focused",
        e2e_evidence=("E2E-FC-12",),
        e2e_rationale="primary project venv creation and refresh",
        success_path_argument=True,
        failure_args=("prepare-venv", "--python", sys.executable, "--venv", ".venv", "--dry-run"),
    ),
    PublicLeafCase(
        ("scaffold",),
        (
            "scaffold",
            "sale_extension",
            "--dry-run",
            "--manifest",
            "author=Matrix Author",
            "--project",
        ),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="ScaffoldResource.create_command",
        e2e_disposition="not-applicable",
        e2e_rationale="native addon scaffolding is covered by the focused real-Odoo scaffold test",
        success_path_argument=True,
        failure_args=(
            "scaffold",
            "sale_extension",
            "--dry-run",
            "--manifest",
            "author=Matrix Author",
            "--project",
            "/no/such/odcli/project",
        ),
    ),
    PublicLeafCase(
        ("config", "path"),
        ("config", "path"),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="user_config_path",
        e2e_disposition="not-applicable",
        e2e_rationale="user config path is a local filesystem projection",
    ),
    PublicLeafCase(
        ("remove",),
        ("remove", "--project-id", "project-test", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="ProjectResource.remove_command",
        aliases=(("rm",),),
        e2e_disposition="critical",
        e2e_evidence=("E2E-CP-16",),
        e2e_rationale="public forget, re-init, exact-token purge, and full-id retry lifecycle",
        failure_args=("remove", "--project-id", "project-test", "--purge", "--dry-run"),
    ),
    PublicLeafCase(
        ("doctor",),
        ("doctor",),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="run_doctor",
        e2e_disposition="critical",
        e2e_evidence=("E2E-CP-14",),
        e2e_rationale="final project diagnosis",
    ),
    PublicLeafCase(
        ("stop",),
        ("stop", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="OdooInstance.stop_runtime_command",
        e2e_disposition="critical",
        e2e_evidence=("E2E-CP-13",),
        e2e_rationale="owned target process stop and repeat",
    ),
    PublicLeafCase(
        ("publish",),
        ("publish", "--project", "/tmp/project", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="publish_command",
        e2e_disposition="not-applicable",
        e2e_rationale="Caddy-backed publication is covered by focused publication resource tests",
    ),
    PublicLeafCase(
        ("unpublish",),
        ("unpublish", "--project", "/tmp/project", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="unpublish_command",
        e2e_disposition="not-applicable",
        e2e_rationale="Caddy-backed unpublication is covered by focused publication resource tests",
    ),
    PublicLeafCase(
        ("resource", "ls"),
        ("resource", "ls"),
        exception_reason="CLI-only resource inventory projection without a public SDK type",
        classification="bounded-read-only",
        requires_dry_run=False,
        cli_only_reason="CLI-only resource inventory projection without a public SDK type",
        e2e_disposition="critical",
        e2e_evidence=("E2E-CP-12",),
        e2e_rationale="run-owned inventory",
        success_suffix=("--all-projects",),
        failure_suffix=(),
    ),
    PublicLeafCase(
        ("resource", "doctor"),
        ("resource", "doctor"),
        exception_reason="CLI-only resource doctor projection without a public SDK type",
        classification="bounded-read-only",
        requires_dry_run=False,
        cli_only_reason="CLI-only resource doctor projection without a public SDK type",
        e2e_disposition="smoke",
        e2e_evidence=(
            "E2E-SM-05",
            "E2E-CP-12",
        ),
        e2e_rationale="ownership and health",
    ),
    PublicLeafCase(
        ("env", "create"),
        ("env", "create", "PROJ-123", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="EnvironmentResource.checkout_command",
        e2e_disposition="critical",
        e2e_evidence=("E2E-CP-02",),
        e2e_rationale="pinned source, explicit owned venv, and audited hash-lock first install",
    ),
    PublicLeafCase(
        ("env", "ls"),
        ("env", "ls", "--all-projects"),
        variants=("rich-live",),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="EnvironmentResource.checkout_inventory_command",
        e2e_disposition="critical",
        e2e_evidence=("E2E-CP-03",),
        e2e_rationale="registered environment identity",
    ),
    PublicLeafCase(
        ("env", "path"),
        ("env", "path", "env-1"),
        exception_reason="CLI-only worktree path resolution for shell substitution",
        classification="bounded-read-only",
        requires_dry_run=False,
        cli_only_reason="CLI-only worktree path resolution for shell substitution",
        e2e_disposition="critical",
        e2e_evidence=("E2E-CP-03",),
        e2e_rationale="worktree/config/venv paths",
    ),
    PublicLeafCase(
        ("env", "show"),
        ("env", "show", "env-1"),
        exception_reason="CLI-only Rich environment detail rendering",
        classification="bounded-read-only",
        requires_dry_run=False,
        cli_only_reason="CLI-only Rich environment detail rendering",
        e2e_disposition="not-applicable",
        e2e_rationale="upstream environment inspection is covered by focused command tests",
    ),
    PublicLeafCase(
        ("env", "rm"),
        ("env", "rm", "env-1", "--yes"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="EnvironmentResource.remove_command",
        e2e_disposition="critical",
        e2e_evidence=("E2E-CP-15",),
        e2e_rationale="exact owned cleanup and repeat",
    ),
    PublicLeafCase(
        ("env", "sync"),
        ("env", "sync", "env-1"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="EnvironmentResource.sync_python_command",
        e2e_disposition="critical",
        e2e_evidence=("E2E-CP-04",),
        e2e_rationale="public `--hash-lock`/digest sync, `--require-hashes`, and idempotency",
    ),
    PublicLeafCase(
        ("env", "recover"),
        ("env", "recover", "env-1", "--expected-commit", "a" * 40),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="EnvironmentResource.recover_command",
        e2e_disposition="not-applicable",
        e2e_rationale=(
            "requires a retained failed caller-owned Odoo 13 COPY, unlike the disposable Odoo 19 suite; "
            "covered by recorded-executor recovery tests and the UNI-114 source-backed recovery evidence"
        ),
    ),
    PublicLeafCase(
        ("remote", "ls"),
        ("remote", "ls"),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="list_remote_sources",
        e2e_disposition="not-applicable",
        e2e_rationale="offline project manifest projection",
    ),
    PublicLeafCase(
        ("remote", "add"),
        (
            "remote",
            "add",
            "staging",
            "--url",
            "https://staging.example.test",
            "--database",
            "staging",
            "--branch",
            "staging",
            "--dry-run",
        ),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="configure_remote_source_command",
        e2e_disposition="not-applicable",
        e2e_rationale="manifest-only configuration mutation",
    ),
    PublicLeafCase(
        ("remote", "update"),
        (
            "remote",
            "update",
            "staging",
            "--branch",
            "release",
            "--dry-run",
        ),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="configure_remote_source_command",
        e2e_disposition="not-applicable",
        e2e_rationale="manifest-only configuration mutation",
    ),
    PublicLeafCase(
        ("remote", "remove"),
        ("remote", "remove", "staging", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="remove_remote_source_command",
        e2e_disposition="not-applicable",
        e2e_rationale="manifest-only configuration mutation",
    ),
    PublicLeafCase(
        ("backup", "ls"),
        ("backup", "ls"),
        exception_reason="CLI-only catalogue pagination and project-scope selection",
        classification="bounded-read-only",
        requires_dry_run=False,
        cli_only_reason="CLI-only catalogue pagination and project-scope selection",
        e2e_disposition="critical",
        e2e_evidence=("E2E-CP-09",),
        e2e_rationale="downloaded catalog row",
        success_suffix=("--all-projects",),
        failure_suffix=(),
    ),
    PublicLeafCase(
        ("backup", "retention"),
        ("backup", "retention", "--days", "14", "--auto", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="BackupResource.set_retention_command",
        e2e_disposition="not-applicable",
        e2e_rationale="user-level policy projection is outside the Odoo fixture",
    ),
    PublicLeafCase(
        ("backup", "pin"),
        ("backup", "pin", "00000000-0000-0000-0000-000000000007", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="BackupResource.set_pinned_command",
        e2e_disposition="not-applicable",
        e2e_rationale="catalogue retention policy is covered by focused tests",
    ),
    PublicLeafCase(
        ("backup", "unpin"),
        ("backup", "unpin", "00000000-0000-0000-0000-000000000007", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="BackupResource.set_pinned_command",
        e2e_disposition="not-applicable",
        e2e_rationale="catalogue retention policy is covered by focused tests",
    ),
    PublicLeafCase(
        ("backup", "prune"),
        ("backup", "prune", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="BackupResource.prune_command",
        e2e_disposition="not-applicable",
        e2e_rationale="catalogue retention policy is covered by focused tests",
    ),
    PublicLeafCase(
        ("backup", "inspect"),
        ("backup", "inspect", "00000000-0000-0000-0000-000000000007"),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="BackupResource.inspect_command",
        e2e_disposition="critical",
        e2e_evidence=("E2E-CP-09",),
        e2e_rationale="exact size/SHA/source identity",
    ),
    PublicLeafCase(
        ("backup", "validate"),
        ("backup", "validate", "00000000-0000-0000-0000-000000000007"),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="BackupResource.validate_command",
        e2e_disposition="smoke",
        e2e_evidence=(
            "E2E-SM-03",
            "E2E-CP-09",
        ),
        e2e_rationale="ZIP plus filestore validation",
    ),
    PublicLeafCase(
        ("backup", "rm"),
        ("backup", "rm", "00000000-0000-0000-0000-000000000007", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="BackupResource.delete_command",
        e2e_disposition="focused",
        e2e_evidence=("E2E-FC-09",),
        e2e_rationale="owned artifact deletion and repeat",
    ),
    PublicLeafCase(
        ("db", "refresh"),
        ("db", "refresh"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="EnvironmentResource.refresh_database_command",
        e2e_disposition="smoke",
        e2e_evidence=(
            "E2E-SM-02",
            "E2E-CP-08",
        ),
        e2e_rationale="real remote download and restore",
    ),
    PublicLeafCase(
        ("db", "restore"),
        ("db", "restore", "00000000-0000-0000-0000-000000000007", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="EnvironmentResource.refresh_database_command",
        e2e_disposition="focused",
        e2e_evidence=("E2E-FC-05",),
        e2e_rationale="exact catalog restore, occupied/repeat cases, and incomplete-target recovery",
    ),
    PublicLeafCase(
        ("db", "ls"),
        ("db", "ls"),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="DatabaseResource.list_inventory_command",
        e2e_disposition="smoke",
        e2e_evidence=(
            "E2E-SM-04",
            "E2E-CP-10",
        ),
        e2e_rationale="restored DB visible",
    ),
    PublicLeafCase(
        ("db", "reset-admin-password"),
        ("db", "reset-admin-password"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="DatabaseResource.reset_admin_password_command",
        e2e_disposition="focused",
        e2e_evidence=("E2E-FC-06",),
        e2e_rationale="target Odoo shell reset and redaction",
    ),
    PublicLeafCase(
        ("db", "rm"),
        ("db", "rm", "demo", "--dry-run"),
        exception_reason="Guarded PostgreSQL drop uses internal.pg.drop.build_database_drop_command; HTTP drop_command semantics stay separate",
        classification="mutating-or-spawning",
        requires_dry_run=True,
        cli_only_reason="CLI-only database removal confirmation and lifecycle composition",
        e2e_disposition="focused",
        e2e_evidence=("E2E-FC-10",),
        e2e_rationale="owned DB deletion, foreign DB refusal, and exact incomplete-binding reconciliation",
    ),
    PublicLeafCase(
        ("eval",),
        ("eval", "1"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="eval_expression_command",
        e2e_disposition="critical",
        e2e_evidence=("E2E-CP-11",),
        e2e_rationale="restored model/attachment assertion",
    ),
    PublicLeafCase(
        ("exec",),
        ("exec", "-"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="exec_script_command",
        e2e_disposition="focused",
        e2e_evidence=("E2E-FC-07",),
        e2e_rationale="framed script result and non-zero failure",
        interactive=True,
    ),
    PublicLeafCase(
        ("test",),
        ("test", "--changed", "--dry-run", "--profile"),
        classification="process-previewable-read-only",
        requires_dry_run=True,
        sdk_primitive="run_odoo_tests_command",
        e2e_disposition="critical",
        e2e_evidence=("E2E-CP-07",),
        e2e_rationale="probe module native runner report",
    ),
    PublicLeafCase(
        ("inspect", "model"),
        ("inspect", "model", "res.partner", "--format", "json"),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="OdooInspector.model_command",
        e2e_disposition="focused",
        e2e_evidence=("E2E-FC-13",),
        e2e_rationale="live bounded registry model metadata and missing-model behavior",
    ),
    PublicLeafCase(
        ("inspect", "field"),
        ("inspect", "field", "res.partner", "email", "--format", "json"),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="OdooInspector.field_command",
        e2e_disposition="focused",
        e2e_evidence=("E2E-FC-13",),
        e2e_rationale="live bounded field metadata without record values",
    ),
    PublicLeafCase(
        ("inspect", "ref"),
        ("inspect", "ref", "base.user_admin", "--format", "json"),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="OdooInspector.ref_command",
        e2e_disposition="focused",
        e2e_evidence=("E2E-FC-13",),
        e2e_rationale="live XML-ID resolution with bounded display metadata",
    ),
    PublicLeafCase(
        ("module", "ls"),
        ("module", "ls", "sale"),
        classification="process-previewable-read-only",
        requires_dry_run=True,
        sdk_primitive="list_modules_command",
        e2e_disposition="critical",
        e2e_evidence=("E2E-CP-05",),
        e2e_rationale="probe discovery/install state",
    ),
    PublicLeafCase(
        ("module", "update"),
        ("module", "update", "sale", "--yes"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="ModuleResource.update_command",
        e2e_disposition="critical",
        e2e_evidence=("E2E-CP-06",),
        e2e_rationale="deterministic update and repeat",
    ),
    PublicLeafCase(
        ("module", "test"),
        ("module", "test", "sale", "--test-tags", "/sale"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="run_odoo_tests_command",
        e2e_disposition="focused",
        e2e_evidence=("E2E-FC-08",),
        e2e_rationale="alias equivalence and tagged Odoo 19 pass/fail/error result counts",
    ),
    PublicLeafCase(
        ("module", "info"),
        ("module", "info", "sale"),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="ModuleResource.info",
        e2e_disposition="not-applicable",
        e2e_rationale="upstream module inspection is covered by focused command tests",
    ),
    PublicLeafCase(
        ("module", "context"),
        ("module", "context"),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="ModuleResource.context",
        e2e_disposition="not-applicable",
        e2e_rationale="repository-aware read-only module facts are covered offline",
    ),
    PublicLeafCase(
        ("module", "where"),
        ("module", "where", "sale"),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="ModuleResource.where",
        e2e_disposition="not-applicable",
        e2e_rationale="upstream filesystem inspection is outside the lifecycle fixture",
    ),
    PublicLeafCase(
        ("module", "deps"),
        ("module", "deps", "sale"),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="ModuleResource.dependencies",
        e2e_disposition="not-applicable",
        e2e_rationale="upstream dependency inspection is covered offline",
    ),
    PublicLeafCase(
        ("module", "install-order"),
        ("module", "install-order", "sale"),
        classification="process-previewable-read-only",
        requires_dry_run=True,
        sdk_primitive="ModuleResource.install_order_command",
        e2e_disposition="not-applicable",
        e2e_rationale="upstream planning leaf is outside the lifecycle fixture",
    ),
    PublicLeafCase(
        ("translations", "export"),
        ("translations", "export", "--module", "sale", "--language", "fr_FR"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="export_translations_command",
        e2e_disposition="not-applicable",
        e2e_rationale="Browser/localization/business behavior is outside the `base`-only fixture; existing command-plan tests remain authoritative",
    ),
    PublicLeafCase(
        ("deps", "verify"),
        ("deps", "verify"),
        classification="process-previewable-read-only",
        requires_dry_run=True,
        sdk_primitive="verify_deps_command",
        e2e_disposition="critical",
        e2e_evidence=("E2E-CP-04",),
        e2e_rationale="owned Python/Odoo dependency preflight",
    ),
    PublicLeafCase(
        ("vscode", "generate"),
        ("vscode", "generate"),
        exception_reason="CLI-only VS Code launch.json artifact writer",
        classification="mutating-or-spawning",
        requires_dry_run=True,
        cli_only_reason="CLI-only editor configuration file generation boundary",
        e2e_disposition="not-applicable",
        e2e_rationale="Editor artifact generation is orthogonal to the server/database lifecycle and remains covered offline",
    ),
    PublicLeafCase(
        ("debug", "start"),
        ("debug", "start", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="DebugResource.start_command",
        e2e_disposition="not-applicable",
        e2e_rationale="real Odoo is optional manual smoke; serial integration covers debugpy offline",
    ),
    PublicLeafCase(
        ("debug", "context"),
        ("debug", "context", "--dry-run"),
        classification="bounded-read-only",
        requires_dry_run=True,
        sdk_primitive="DebugResource.context_command",
        e2e_disposition="not-applicable",
        e2e_rationale="real Odoo is optional manual smoke; serial integration covers debugpy offline",
    ),
    PublicLeafCase(
        ("debug", "continue"),
        ("debug", "continue", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="DebugResource.continue_session_command",
        e2e_disposition="not-applicable",
        e2e_rationale="real Odoo is optional manual smoke; serial integration covers debugpy offline",
    ),
    PublicLeafCase(
        ("debug", "step"),
        ("debug", "step", "over", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="DebugResource.step_command",
        e2e_disposition="not-applicable",
        e2e_rationale="real Odoo is optional manual smoke; serial integration covers debugpy offline",
    ),
    PublicLeafCase(
        ("debug", "pause"),
        ("debug", "pause", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="DebugResource.pause_command",
        e2e_disposition="not-applicable",
        e2e_rationale="real Odoo is optional manual smoke; serial integration covers debugpy offline",
    ),
    PublicLeafCase(
        ("debug", "eval"),
        ("debug", "eval", "1", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="DebugResource.eval_command",
        e2e_disposition="not-applicable",
        e2e_rationale="real Odoo is optional manual smoke; serial integration covers debugpy offline",
    ),
    PublicLeafCase(
        ("debug", "restart"),
        ("debug", "restart", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="DebugResource.restart_command",
        e2e_disposition="not-applicable",
        e2e_rationale="real Odoo is optional manual smoke; serial integration covers debugpy offline",
    ),
    PublicLeafCase(
        ("debug", "stop"),
        ("debug", "stop", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="DebugResource.stop_command",
        e2e_disposition="not-applicable",
        e2e_rationale="real Odoo is optional manual smoke; serial integration covers debugpy offline",
    ),
    PublicLeafCase(
        ("postgres", "approve-image"),
        (
            "postgres",
            "approve-image",
            "--image-digest",
            "docker.io/library/postgres@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        ),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="PostgresCluster.approve_image_command",
        e2e_disposition="critical",
        e2e_evidence=("E2E-CP-01",),
        e2e_rationale="exact trusted image digest",
    ),
    PublicLeafCase(
        ("postgres", "ps"),
        ("postgres", "ps"),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="PostgresCluster.status_command",
        e2e_disposition="critical",
        e2e_evidence=("E2E-CP-01",),
        e2e_rationale="health/ownership snapshot",
    ),
    PublicLeafCase(
        ("postgres", "up"),
        ("postgres", "up"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="PostgresCluster.ensure_running_command",
        e2e_disposition="critical",
        e2e_evidence=("E2E-CP-01",),
        e2e_rationale="public owned cluster start",
    ),
    PublicLeafCase(
        ("postgres", "stop"),
        ("postgres", "stop"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="PostgresCluster.stop_command",
        e2e_disposition="critical",
        e2e_evidence=("E2E-CP-15",),
        e2e_rationale="public stop plus harness volume cleanup",
    ),
    PublicLeafCase(
        ("db", "locks"),
        ("db", "locks", "demo"),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="DatabaseResource.locks_command",
        e2e_disposition="focused",
        e2e_evidence=("E2E-FC-11",),
        e2e_rationale="bounded real PostgreSQL diagnostics",
    ),
    PublicLeafCase(
        ("db", "stats"),
        ("db", "stats", "demo"),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="DatabaseResource.stats_command",
        e2e_disposition="focused",
        e2e_evidence=("E2E-FC-11",),
        e2e_rationale="restored DB statistics",
    ),
    PublicLeafCase(
        ("db", "bloat"),
        ("db", "bloat", "demo"),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="DatabaseResource.bloat_command",
        e2e_disposition="focused",
        e2e_evidence=("E2E-FC-11",),
        e2e_rationale="bounded estimate mode",
    ),
    PublicLeafCase(
        ("db", "init-monitoring"),
        ("db", "init-monitoring", "demo", "--yes", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="DatabaseResource.init_monitoring_command",
        e2e_disposition="focused",
        e2e_evidence=("E2E-FC-11",),
        e2e_rationale="extension/setup idempotency",
    ),
    PublicLeafCase(
        ("psql",),
        ("psql", "--dry-run", "-c", "SELECT 1"),
        exception_reason="normal execution owns inherited native psql streams; dry-run uses the shared plan",
        classification="native-passthrough",
        requires_dry_run=True,
        cli_only_reason="native psql terminal passthrough boundary",
        e2e_disposition="focused",
        e2e_evidence=("E2E-FC-12",),
        e2e_rationale="inherited stream and dry-run plan",
    ),
    PublicLeafCase(
        ("run",),
        ("run",),
        exception_reason="normal execution owns inherited Odoo TTY streams; dry-run is still required",
        classification="native-passthrough",
        requires_dry_run=True,
        cli_only_reason="native Odoo process passthrough boundary",
        e2e_disposition="critical",
        e2e_evidence=(
            "E2E-CP-07",
            "E2E-CP-13",
        ),
        e2e_rationale="HTTP-ready lifecycle and SIGINT",
    ),
    PublicLeafCase(
        ("logs",),
        ("logs", "--follow"),
        exception_reason="read-only logfile subscription has no finite child-process or mutation plan",
        classification="jsonl-stream",
        requires_dry_run=False,
        cli_only_reason="JSONL streaming process output boundary",
        e2e_disposition="focused",
        e2e_evidence=("E2E-FC-13",),
        e2e_rationale="bounded subscription/cancellation and redaction",
    ),
    PublicLeafCase(
        ("logs", "search"),
        ("logs", "search"),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="OdooInstance.search_log_events",
        variants=("jsonl-stream",),
        exception_reason="JSONL follow is a streaming transport over the same bounded page",
        e2e_disposition="not-applicable",
        e2e_rationale="structured search is covered by unit tests",
    ),
    PublicLeafCase(
        ("logs", "cursor"),
        ("logs", "cursor"),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="OdooInstance.log_cursor",
        e2e_disposition="not-applicable",
        e2e_rationale="cursor tokens are covered by unit tests",
    ),
    PublicLeafCase(
        ("logs", "mark", "create"),
        ("logs", "mark", "create", "checkpoint", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="OdooInstance.create_log_mark_command",
        e2e_disposition="not-applicable",
        e2e_rationale="mark creation is covered by unit tests",
    ),
    PublicLeafCase(
        ("logs", "mark", "show"),
        ("logs", "mark", "show", "checkpoint"),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="OdooInstance.show_log_mark",
        e2e_disposition="not-applicable",
        e2e_rationale="mark reads are covered by unit tests",
    ),
    PublicLeafCase(
        ("logs", "mark", "list"),
        ("logs", "mark", "list"),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="OdooInstance.list_log_marks",
        e2e_disposition="not-applicable",
        e2e_rationale="mark reads are covered by unit tests",
    ),
    PublicLeafCase(
        ("logs", "mark", "delete"),
        ("logs", "mark", "delete", "checkpoint", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="OdooInstance.delete_log_mark_command",
        e2e_disposition="not-applicable",
        e2e_rationale="mark deletion is covered by unit tests",
    ),
    PublicLeafCase(
        ("shell",),
        ("shell",),
        exception_reason="normal execution owns interactive Odoo streams; dry-run is still required",
        classification="native-passthrough",
        requires_dry_run=True,
        cli_only_reason="interactive shell terminal passthrough boundary",
        e2e_disposition="focused",
        e2e_evidence=("E2E-FC-06",),
        e2e_rationale="exact target database and exit semantics",
    ),
    PublicLeafCase(
        ("monitor", "start"),
        ("monitor", "start", "--headless", "--no-open"),
        exception_reason="long-running monitor server has no finite bounded output plan",
        classification="native-passthrough",
        requires_dry_run=False,
        cli_only_reason="live monitor terminal presentation boundary",
        e2e_disposition="not-applicable",
        e2e_rationale="Long-running dashboard service is a separate CI/dashboard concern and does not validate Odoo 19 lifecycle",
    ),
    PublicLeafCase(
        ("monitor", "stop"),
        ("monitor", "stop", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="stop_monitor_command",
        e2e_disposition="not-applicable",
        e2e_rationale="Supervisor monitor stop is outside the disposable Odoo fixture",
    ),
    PublicLeafCase(
        ("monitor", "restart"),
        ("monitor", "restart", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="restart_monitor_command",
        e2e_disposition="not-applicable",
        e2e_rationale="Supervisor monitor restart is outside the disposable Odoo fixture",
    ),
    PublicLeafCase(
        ("monitor", "status"),
        ("monitor", "status"),
        classification="bounded-read-only",
        sdk_primitive="monitor_status_command",
        e2e_disposition="not-applicable",
        e2e_rationale="Supervisor monitor status is outside the disposable Odoo fixture",
    ),
    PublicLeafCase(
        ("monitor", "logs"),
        ("monitor", "logs"),
        classification="bounded-read-only",
        sdk_primitive="monitor_logs_command",
        e2e_disposition="not-applicable",
        e2e_rationale="Supervisor monitor logs are outside the disposable Odoo fixture",
    ),
    PublicLeafCase(
        ("git", "commit"),
        ("git", "commit", "fixture", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="GitResource.commit_command",
        e2e_disposition="not-applicable",
        e2e_rationale="upstream Git workflow is outside the disposable Odoo fixture",
    ),
    PublicLeafCase(
        ("git", "clone"),
        (
            "git",
            "clone",
            "https://gitlab.example/team/repo",
            "./repo",
            "--branch",
            "dev",
            "--member-id",
            "11111111-1111-4111-8111-111111111111",
            "--dry-run",
        ),
        "mutating-or-spawning",
        True,
        sdk_primitive="GitResource.clone_command",
        e2e_disposition="not-applicable",
        e2e_rationale="authenticated GitLab clone is covered by generic Git contract tests and private E2E",
    ),
    PublicLeafCase(
        ("git", "check"),
        ("git", "check"),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="GitResource.check_command",
        e2e_disposition="not-applicable",
        e2e_rationale="upstream Git policy inspection is covered by unit contracts",
    ),
    PublicLeafCase(
        ("git", "rename-branch"),
        ("git", "rename-branch", "ICODE-91", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="GitResource.rename_branch_command",
        e2e_disposition="not-applicable",
        e2e_rationale="isolated numbered Git rename is verified by the independent GRB walkthrough, outside the Odoo lifecycle matrix",
    ),
    PublicLeafCase(
        ("git", "absorb"),
        ("git", "absorb", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="GitResource.absorb_command",
        e2e_disposition="not-applicable",
        e2e_rationale="upstream Git mutation is outside the disposable Odoo fixture",
    ),
    PublicLeafCase(
        ("git", "sync"),
        ("git", "sync", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="GitResource.sync_command",
        e2e_disposition="not-applicable",
        e2e_rationale="upstream remote Git publication is intentionally outside E2E",
    ),
    PublicLeafCase(
        ("git", "mr", "create"),
        (
            "git",
            "mr",
            "create",
            "--repo",
            "./repo",
            "--member-id",
            "11111111-1111-4111-8111-111111111111",
            "--target",
            "main",
            "--title",
            "Add feature",
            "--description-file",
            "description.md",
            "--dry-run",
        ),
        "mutating-or-spawning",
        True,
        sdk_primitive="GitResource.merge_request_command",
        e2e_disposition="not-applicable",
        e2e_rationale="GitLab merge-request publication is covered by focused transport tests and private E2E",
    ),
    PublicLeafCase(
        ("ps",),
        ("ps",),
        variants=("rich-live",),
        classification="bounded-read-only",
        requires_dry_run=False,
        sdk_primitive="EnvironmentMonitor.processes_command",
        e2e_disposition="critical",
        e2e_evidence=("E2E-CP-12",),
        e2e_rationale="single-snapshot process/resource inventory",
    ),
    PublicLeafCase(
        ("bug-report", "init"),
        (
            "bug-report",
            "init",
            "--title",
            "stop does not stop foreground run",
            "--kind",
            "bug",
            "--dry-run",
        ),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="bug_report_init_command",
        e2e_disposition="not-applicable",
        e2e_rationale="local offline draft creation is covered by focused command tests and publishes no GitHub issue",
    ),
    PublicLeafCase(
        ("bug-report", "submit"),
        ("bug-report", "submit", "00000000-0000-0000-0000-000000000014", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="bug_report_submit_command",
        e2e_disposition="not-applicable",
        e2e_rationale="publishes GitHub issues via gh and is intentionally outside the disposable Odoo lifecycle fixture",
    ),
    PublicLeafCase(
        ("mail", "up"),
        ("mail", "up", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="mail_up_command",
        e2e_disposition="not-applicable",
        e2e_rationale="GreenMail is an optional local Docker fixture covered by unit tests and is outside the disposable Odoo lifecycle",
    ),
    PublicLeafCase(
        ("mail", "status"),
        ("mail", "status", "--dry-run"),
        classification="process-previewable-read-only",
        requires_dry_run=True,
        sdk_primitive="mail_status_command",
        e2e_disposition="not-applicable",
        e2e_rationale="GreenMail status only inspects the optional local Docker fixture and is outside the disposable Odoo lifecycle",
    ),
    PublicLeafCase(
        ("mail", "down"),
        ("mail", "down", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="mail_down_command",
        e2e_disposition="not-applicable",
        e2e_rationale="Stopping GreenMail is an optional local Docker fixture covered by unit tests and is outside the disposable Odoo lifecycle",
    ),
    PublicLeafCase(
        ("mail", "configure"),
        ("mail", "configure", "--dry-run"),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="mail_configure_command",
        e2e_disposition="not-applicable",
        e2e_rationale="Database mail setup targets the optional GreenMail fixture and is covered by unit tests outside the disposable Odoo lifecycle",
    ),
    PublicLeafCase(
        ("update",),
        ("update", "--dry-run"),
        variants=("process-previewable-read-only",),
        classification="mutating-or-spawning",
        requires_dry_run=True,
        sdk_primitive="update_command",
        e2e_disposition="not-applicable",
        e2e_rationale=(
            "mutates the operator uv tool outside the disposable Odoo fixture; "
            "`update --check` is the process-previewable-read-only variant"
        ),
    ),
)

PUBLIC_LEAF_CASES = tuple(_PUBLIC_LEAF_DATA)


def test_cli_fixture_covers_registered_inventory_exactly() -> None:
    assert {case.path for case in PUBLIC_LEAF_CASES} == cli_leaf_paths(cli)


def _matrix_environment() -> SimpleNamespace:
    return SimpleNamespace(
        id="env-1",
        project_id="project-1",
        name="demo",
        state="ready",
        branch="main",
        base_ref="main",
        db_mode=EnvironmentDatabaseMode.SHARED,
        http_interface="127.0.0.1",
        http_port=8069,
        worktree_path="/worktree",
        python_environment_path="/venv",
        generated_config_path="/worktree/odoo.conf",
        backup_id=None,
        source_db_name=None,
        target_db_name="demo",
    )


validate_leaf_metadata(
    PUBLIC_LEAF_CASES,
    registered_paths=cli_leaf_paths(cli),
)


def test_public_leaf_inventory_is_complete_and_classified() -> None:
    paths = [case.path for case in PUBLIC_LEAF_CASES]
    assert len(paths) == len(set(paths))
    assert set(paths) == cli_leaf_paths(cli)
    valid_classes = {
        "bounded-read-only",
        "process-previewable-read-only",
        "mutating-or-spawning",
        "native-passthrough",
        "rich-live",
        "jsonl-stream",
    }
    assert all(case.classification in valid_classes for case in PUBLIC_LEAF_CASES)
    validate_leaf_metadata(PUBLIC_LEAF_CASES)
    assert all(variant in valid_classes for case in PUBLIC_LEAF_CASES for variant in case.variants)
    assert all(
        case.exception_reason is not None
        for case in PUBLIC_LEAF_CASES
        if not case.is_bounded and not case.requires_dry_run
    )
    assert all(
        case.requires_dry_run or case.exception_reason is not None
        for case in PUBLIC_LEAF_CASES
        if case.classification in {"mutating-or-spawning", "process-previewable-read-only"}
    )


_FORBIDDEN_PARALLEL_DOMAIN_CALLS = frozenset(
    {
        "build_database_inventory_command",
        "build_copy_replacement_command",
        "_stop_runtime_command",
    }
)


def test_sdk_first_leaves_do_not_call_parallel_internal_domain_builders() -> None:
    """Reject Click callbacks that bypass public SDK primitives."""
    from pathlib import Path

    repo_root = Path(__file__).parents[2]
    commands_root = repo_root / "src" / "odoo_instance_sdk" / "commands"
    sdk_paths = {case.path for case in PUBLIC_LEAF_CASES if case.sdk_primitive}
    violations: list[str] = []
    for path in sorted(commands_root.rglob("*.py")):
        module = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(module):
            if not isinstance(node, ast.Call):
                continue
            name = None
            if isinstance(node.func, ast.Name):
                name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                name = node.func.attr
            if name in _FORBIDDEN_PARALLEL_DOMAIN_CALLS:
                violations.append(f"{path.relative_to(repo_root)}:{node.lineno}:{name}")
    assert not violations, "parallel internal domain execution at " + ", ".join(violations)
    assert sdk_paths  # inventory documents SDK-backed leaves


def _sdk_primitive_call_names(reference: str) -> frozenset[str]:
    if "." in reference:
        _, attr = reference.rsplit(".", 1)
        names = {attr}
        if attr.endswith("_command"):
            names.add(attr.removesuffix("_command"))
        return frozenset(names)
    return frozenset({reference})


def _callback_source_calls_primitive(source: str, names: frozenset[str]) -> bool:
    module = ast.parse(source)
    for node in ast.walk(module):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name) and node.func.id in names:
            return True
        if isinstance(node.func, ast.Attribute) and node.func.attr in names:
            return True
        if (
            isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value in names
        ):
            return True
    return False


def test_sdk_primitive_recorded_in_leaf_callback() -> None:
    """Recorded SDK primitives must appear in the leaf callback module."""
    from pathlib import Path

    missing: list[str] = []
    for case in PUBLIC_LEAF_CASES:
        if not case.sdk_primitive:
            continue
        callback = _command(case.path).callback
        assert callback is not None
        module_path = Path(inspect.getsourcefile(inspect.unwrap(callback)) or "")
        source = module_path.read_text(encoding="utf-8")
        names = _sdk_primitive_call_names(case.sdk_primitive)
        if not _callback_source_calls_primitive(source, names):
            missing.append(f"{' '.join(case.path)} -> {case.sdk_primitive} ({sorted(names)})")
    assert not missing, "missing SDK primitive calls in " + ", ".join(missing)


def test_bounded_catalogue_list_inventory_is_explicit() -> None:
    assert {
        case.path
        for case in PUBLIC_LEAF_CASES
        if case.path
        in {
            ("backup", "ls"),
            ("db", "ls"),
            ("resource", "ls"),
            ("module", "ls"),
            ("env", "ls"),
        }
    } == {
        ("backup", "ls"),
        ("db", "ls"),
        ("resource", "ls"),
        ("module", "ls"),
        ("env", "ls"),
    }


def _invoke_backup_pin_preview_helper(
    spy: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    *,
    pinned: bool,
) -> None:
    monkeypatch.setattr(_backup_retention_commands, "run_or_preview", spy)
    monkeypatch.setattr(_backup_commands, "_catalog", MagicMock)
    monkeypatch.setattr(
        _backup_commands,
        "_backup_resource",
        lambda _catalog: (MagicMock(), MagicMock()),
    )
    _backup_retention_commands._run_backup_pin(
        "backup-id",
        pinned=pinned,
        dry_run=True,
        output_format=None,
        json_output=False,
    )


def _invoke_remote_update_preview_helper(
    spy: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    *,
    command_name: str,
) -> None:
    monkeypatch.setattr(_remote_commands, "run_or_preview", spy)
    _remote_commands._run_remote_update(
        command=cast("Any", MagicMock()),
        command_name=command_name,
        dry_run=True,
        output_format=None,
        json_output=False,
    )


_PREVIEW_HELPER_INVOCATIONS: dict[
    tuple[str, ...], Callable[[MagicMock, pytest.MonkeyPatch], None]
] = {
    ("backup", "pin"): lambda spy, monkeypatch: _invoke_backup_pin_preview_helper(
        spy, monkeypatch, pinned=True
    ),
    ("backup", "unpin"): lambda spy, monkeypatch: _invoke_backup_pin_preview_helper(
        spy, monkeypatch, pinned=False
    ),
    ("remote", "add"): lambda spy, monkeypatch: _invoke_remote_update_preview_helper(
        spy, monkeypatch, command_name="remote.add"
    ),
    ("remote", "update"): lambda spy, monkeypatch: _invoke_remote_update_preview_helper(
        spy, monkeypatch, command_name="remote.update"
    ),
    ("remote", "remove"): lambda spy, monkeypatch: _invoke_remote_update_preview_helper(
        spy, monkeypatch, command_name="remote.remove"
    ),
}


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(case, id=".".join(case.path))
        for case in PUBLIC_LEAF_CASES
        if case.requires_dry_run and case.path in _PREVIEW_HELPER_INVOCATIONS
    ],
)
def test_every_eligible_leaf_uses_the_shared_preview_or_run_helper(
    case: PublicLeafCase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spy = MagicMock(return_value=(1, None))
    _PREVIEW_HELPER_INVOCATIONS[case.path](spy, monkeypatch)
    spy.assert_called_once()


def _matrix_checkout_plan(*, name: str = "demo") -> EnvironmentCheckoutPlan:
    return EnvironmentCheckoutPlan(
        name=name,
        branch="main",
        effective_base_ref="HEAD",
        db_mode=EnvironmentDatabaseMode.SHARED,
        source_database=None,
        target_database=None,
        python_mode=EnvironmentPythonMode.REUSE,
        provenance=BackupProvenanceComparison(
            status=BackupProvenanceStatus.UNKNOWN,
            expected_base_ref="HEAD",
            recorded_branch=None,
        ),
        freshness=BackupFreshness.MISSING,
        preparation_actions=(),
        warnings=(),
    )


def _matrix_public_environment(*, name: str = "demo") -> DevelopmentEnvironment:
    return DevelopmentEnvironment(
        id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
        name=name,
        repository_root="/project",
        git_common_dir="/project/.git",
        branch="main",
        base_ref="HEAD",
        worktree_path="/worktree",
        generated_config_path="/worktree/odoo.conf",
        python_environment_path="/venv",
        python_environment_owned=False,
        dependency_lock_path="/project/uv.lock",
        http_interface="127.0.0.1",
        http_port=8069,
        db_mode=EnvironmentDatabaseMode.SHARED,
        state=EnvironmentState.READY,
        code_ownership=EnvironmentCodeOwnership.SDK_OWNED,
        created_at=datetime(2020, 1, 1, tzinfo=UTC),
    )


def _matrix_snapshot_selection() -> object:
    """Build one typed environment view for the public ``env show`` leaf."""
    from odoo_instance_sdk.resources.monitor import SnapshotSelection

    cluster = ClusterSnapshot(
        mode="external",
        owned=False,
        state=PostgresClusterState.HEALTHY,
        endpoint=ClusterEndpoint(host="127.0.0.1", port=5432),
        container=None,
        metrics=None,
        unavailability_reason=None,
        sampled_at=datetime(2020, 1, 1, tzinfo=UTC),
    )
    environment = EnvironmentSnapshot(
        id="env-1",
        project_id="project-1",
        name="demo",
        branch="main",
        short_sha="deadbeef",
        db_mode="shared",
        database="demo",
        lifecycle_state=EnvironmentState.READY,
        allocated_http_port=8069,
        observed_port=PortObservation.OCCUPIED,
        artifacts=EnvironmentArtifacts(
            worktree_exists=True,
            worktree_registered=True,
            config_exists=True,
            python_exists=True,
            python_contained=True,
            dependency_lock_exists=True,
            backup_exists=None,
        ),
        runtime=RuntimeMetrics(
            state=RuntimeState.READY,
            root_pid=None,
            child_pids=(),
            process_count=0,
            cpu_percent=None,
            memory_bytes=None,
            started_at=None,
            http_url="http://127.0.0.1:8069",
            http_port=8069,
            database_name="demo",
            commit_sha="deadbeef",
            branch="main",
        ),
        git=GitActivity(
            default_branch="main",
            head_sha="deadbeef",
            short_sha="deadbeef",
            branch="main",
            ahead=0,
            behind=0,
            diff=GitDiff(added=0, deleted=0),
            state=GitActivityState.CLEAN,
        ),
        storage=StorageFootprint(
            total_bytes=0,
            complete=True,
            worktree_bytes=0,
            python_environment=PythonEnvFootprint(owned=False, bytes=0),
            database=DatabaseFootprint(
                owned=False, postgres_bytes=0, filestore_bytes=0, total_bytes=0
            ),
            other_files_bytes=0,
        ),
        pgadmin=PgAdminEligibility(state=PgAdminEligibilityState.CLUSTER_NOT_OWNED),
    )
    project = ProjectSummary(
        storage=ProjectStorageFootprint(total_bytes=None, complete=False),
        id="project-1",
        name="demo",
        display_hint="demo",
        repository_root="/tmp/demo",
        environment_count=1,
        cluster=cluster,
        runtime=None,
    )
    return SnapshotSelection(environment=environment, project=project, cluster=cluster)


def _payload_stdout(payload: dict[str, Any], nonce: str = "deadbeefdeadbeef") -> str:
    return f"__ODCLI_PAYLOAD__{nonce}__ {json.dumps(payload)} __END_PAYLOAD__{nonce}__\n"


def _command_result(returncode: int, payload: dict[str, Any]) -> CommandResult:
    return CommandResult(
        args=[],
        returncode=returncode,
        stdout=_payload_stdout(payload),
        stderr="",
        duration=0.0,
    )


def _matrix_command(  # noqa: C901
    value: T,
    *,
    error: BaseException | None = None,
    private_projection: EnvironmentCheckoutPlan | None = None,
    wrapper_nonce: str | None = None,
    public_plan: ExecutionPlan | None = None,
    execution_calls: list[str] | None = None,
) -> Command[T]:
    if wrapper_nonce is not None:
        step = PreparedStep(
            step_id="instance.shell_script",
            argv=("odoo",),
            wrapper_nonce=wrapper_nonce,
        )

        def run(context: object) -> T:
            if error is not None:
                raise error
            if execution_calls is not None:
                execution_calls.append("run")
            return cast("T", cast("Any", context).process(step.step_id))

        return Command.create(
            ExecutionPlan(
                steps=(step.public_projection(),),
                observations=(
                    SemanticPlanObservation(
                        kind="semantic",
                        goal="Preview the bounded operation",
                    ),
                ),
            ),
            run,
            steps=(step,),
            executor=RecordingExecutor(results={step.step_id: value}),
            private_projection=private_projection,
        )

    private_steps: tuple[PreparedStep | PreparedAction, ...] = ()
    if public_plan is not None:
        private_steps = tuple(
            PreparedStep(
                step_id=step.step_id,
                argv=step.argv,
                cwd=step.cwd,
                environment_policy=step.environment_policy,
                environment_overrides=step.environment_overrides,
                public_input_preview=step.input_preview,
                timeout=step.timeout,
                mode=step.mode,
                read_only=step.read_only,
                mutating=step.mutating,
                interactive=step.interactive,
                long_running=step.long_running,
            )
            if isinstance(step, ProcessStep)
            else PreparedAction(
                step_id=step.step_id,
                action=step.action,
                description=step.description,
                details=cast("PrivateJsonValue", step.details),
                read_only=step.read_only,
                mutating=step.mutating,
            )
            for step in public_plan.steps
        )

    def consume_steps(context: object) -> None:
        run_context = cast("Any", context)
        for step in private_steps:
            if isinstance(step, PreparedStep):
                run_context.process(step.step_id)
            else:
                run_context.action(step.step_id)
                run_context.complete_action(step.step_id)

    def run_with_ledger(context: object) -> T:
        if error is not None:
            raise error
        consume_steps(context)
        if execution_calls is not None:
            execution_calls.append("run")
        return value

    return Command.create(
        public_plan or ExecutionPlan(),
        run_with_ledger,
        steps=private_steps,
        executor=RecordingExecutor(),
        private_projection=private_projection,
    )


def _patch_leaf_external(  # noqa: C901
    monkeypatch: pytest.MonkeyPatch,
    case: PublicLeafCase,
    *,
    failing: bool,
    tmp_path: Path,
) -> None:
    """Give one public leaf an isolated operation seam for the parity matrix."""

    def fail_operation(*_args: object, **_kwargs: object) -> NoReturn:
        raise RuntimeError("isolated external operation failed")

    path = case.path
    if path == ("env", "recover"):
        client = MagicMock()
        client.environments.recover_command.return_value = _matrix_command(
            {"state": "ready", "neutralized": True},
            error=RuntimeError("isolated external operation failed") if failing else None,
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.env.recovery.OdooClient", lambda **_kwargs: client
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.env.recovery.resolve_project_path", lambda _ctx: tmp_path
        )
        return
    if path == ("init",):
        return
    if path == ("prepare-venv",):
        project_path = tmp_path
        (project_path / ".odcli").mkdir(parents=True, exist_ok=True)
        (project_path / ".odcli" / "project.toml").write_text("[project]\n", encoding="utf-8")
        if failing:
            monkeypatch.setattr(
                "odoo_instance_sdk.commands.prepare_venv.prepare_venv_command", fail_operation
            )
        return
    if path == ("scaffold",):
        binary = tmp_path / "odoo-bin"
        binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        binary.chmod(0o755)
        manifest_dir = tmp_path / ".odcli"
        manifest_dir.mkdir(parents=True, exist_ok=True)
        (manifest_dir / "project.toml").write_text(
            f'[project]\nodoo_bin = "{binary}"\n',
            encoding="utf-8",
        )
        monkeypatch.setenv("ODCLI_USER_ROOT", str(tmp_path / "user-root"))
        monkeypatch.chdir(tmp_path)
        return
    if path == ("config", "path"):
        if failing:
            monkeypatch.setattr(
                "odoo_instance_sdk.commands.config.user_config_path",
                fail_operation,
            )
        return
    if path == ("remove",):

        def remove_command(*_args: object, **_kwargs: object) -> object:
            if failing:
                fail_operation()
            return _matrix_command(
                ProjectRemovalResult(
                    project_id="project-test",
                    mode="purge",
                    registration_state="registered",
                )
            )

        monkeypatch.setattr(
            "odoo_instance_sdk.resources.project.ProjectResource.remove_command",
            remove_command,
        )
        return
    if path == ("doctor",):
        project_cfg = ProjectConfig(
            repository_root=tmp_path,
            python=sys.executable,
            odoo_bin=Path(sys.executable),
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.cli.cli_context._ready_instance_for_doctor",
            lambda _ctx: ResolvedContext(
                client=cast("Any", MagicMock()),
                source=project_cfg,
                instance=cast("Any", MagicMock()),
                provenance="explicit",
            ),
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.internal.doctor.run_doctor",
            fail_operation
            if failing
            else lambda *_args, **_kwargs: DoctorReport(
                checks=[CheckResult(name="catalogue", status="ok", detail="ready")]
            ),
        )
        return

    if path == ("env", "show"):

        def resolve_catalogue(selector: str | None, *, cwd: Path) -> tuple[str, str]:
            assert selector == "env-1"
            assert cwd == Path.cwd()
            return "env-1", "project-1"

        class FakeMonitor:
            def snapshot(self, *, project_id: str | None = None) -> SimpleNamespace:
                assert project_id == "project-1"
                return SimpleNamespace(generated_at=datetime(2020, 1, 1, tzinfo=UTC))

        monkeypatch.setattr(
            "odoo_instance_sdk.commands.env.checkout.EnvironmentMonitor",
            FakeMonitor,
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.env.checkout._resolve_env_show_catalogue",
            resolve_catalogue,
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.env.checkout.select_snapshot_environment",
            fail_operation if failing else lambda *_args, **_kwargs: _matrix_snapshot_selection(),
        )
        return

    if path == ("stop",):
        instance = MagicMock()
        env = _matrix_environment()
        if failing:
            instance.stop_runtime_command.side_effect = fail_operation
        else:
            command = _matrix_command(
                {
                    "status": "stopped",
                    "owner_kind": "environment",
                    "owner_id": str(env.id),
                    "project_id": "project-1",
                    "environment_id": str(env.id),
                }
            )
            instance.stop_runtime_command.return_value = command
        monkeypatch.setattr(
            "odoo_instance_sdk.cli.cli_context.ready_instance",
            lambda _ctx: _resolved_context(MagicMock(), env, instance),
        )
        return

    if path in {("publish",), ("unpublish",)}:

        class FakePublication:
            def publish_command(self, target: object, *, settings: object) -> Command[Any]:
                if failing:
                    raise RuntimeError("isolated external operation failed")
                return _matrix_command({"status": "published", "target": str(target)})

            def unpublish_command(self, target: object, *, settings: object) -> Command[Any]:
                if failing:
                    raise RuntimeError("isolated external operation failed")
                return _matrix_command({"status": "unpublished", "target": str(target)})

        fake_client = SimpleNamespace(publication=FakePublication())
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.publication._client", lambda _ctx: fake_client
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.publication.PublicationSettings.load",
            classmethod(lambda cls, path=None: object()),
        )
        return

    if path[:1] == ("resource",):
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.resource._resource_command",
            lambda **_kwargs: _matrix_command(
                ResourceInventory(resources=(), findings=(), complete=True),
                error=RuntimeError("isolated external operation failed") if failing else None,
            ),
        )
        return

    if path[:1] == ("remote",):
        from odoo_instance_sdk.project import RemoteSourceConfig

        manifest_dir = tmp_path / ".odcli"
        manifest_dir.mkdir(exist_ok=True)
        project_cfg = ProjectConfig(
            repository_root=tmp_path,
            python=sys.executable,
            odoo_bin=Path(sys.executable),
            remote_instances=(
                RemoteSourceConfig(
                    name="staging",
                    base_url="https://staging.example.test",
                    database="staging",
                    git_branch="staging",
                ),
            ),
        )
        (manifest_dir / "project.toml").write_text(project_cfg.to_manifest(), encoding="utf-8")
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.remote.resolve_project_path", lambda _ctx: tmp_path
        )
        if failing:
            monkeypatch.setattr(
                "odoo_instance_sdk.commands.remote.list_remote_sources", fail_operation
            )
            monkeypatch.setattr(
                "odoo_instance_sdk.commands.remote.configure_remote_source_command",
                fail_operation,
            )
            monkeypatch.setattr(
                "odoo_instance_sdk.commands.remote.remove_remote_source_command", fail_operation
            )
        return

    if path[:2] == ("env", "create"):
        from odoo_instance_sdk.internal.ticket_branch_allocation import TicketAllocation

        ticket = path[2] if len(path) > 2 else "PROJ-123"
        plan = _matrix_checkout_plan()
        checkout_command: Command[Any] = _matrix_command(
            _matrix_public_environment(),
            private_projection=plan,
            error=RuntimeError("isolated external operation failed") if failing else None,
        )
        allocation = TicketAllocation(
            ticket=ticket,
            branch=ticket,
            repo_root=tmp_path,
            git_common_dir=tmp_path / ".git",
            base_ref="main",
            local_heads=(),
            catalogue_heads=(),
            remote_heads=(),
        )

        def build_ticket_checkout(
            *_args: object, **_kwargs: object
        ) -> tuple[Command[Any], TicketAllocation]:
            if failing:
                raise RuntimeError("isolated external operation failed")
            return checkout_command, allocation

        monkeypatch.setattr(
            "odoo_instance_sdk.commands.env.checkout._build_ticket_checkout_command",
            build_ticket_checkout,
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.env.checkout.resolve_project_path", lambda _ctx: tmp_path
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.env.checkout.OdooClient", lambda **_kwargs: MagicMock()
        )
        return

    if path == ("db", "refresh"):
        client = MagicMock()
        client.environments.refresh_database_command.return_value = _matrix_command(
            DatabasePreparationResult(mode=DatabasePreparationAction.DOWNLOAD),
            error=RuntimeError("isolated external operation failed") if failing else None,
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.db.resolve_project_path", lambda _ctx: tmp_path
        )
        monkeypatch.setattr("odoo_instance_sdk.commands.db.OdooClient", lambda **_kwargs: client)
        return

    if path[:1] == ("backup",):
        from zipfile import ZipFile

        from odoo_instance_sdk.commands import backup as backup_commands
        from odoo_instance_sdk.storage.backup_catalog import BackupCatalog

        manifest_dir = tmp_path / ".odcli"
        manifest_dir.mkdir(exist_ok=True)
        project_cfg = ProjectConfig(
            repository_root=tmp_path,
            python=sys.executable,
            odoo_bin=Path(sys.executable),
        )
        (manifest_dir / "project.toml").write_text(project_cfg.to_manifest(), encoding="utf-8")
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.backup.resolve_project_path", lambda _ctx: tmp_path
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.internal.backup_retention.retention_path",
            lambda: tmp_path / "user.toml",
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.resources.backup._project_id", lambda _project: "project_test"
        )

        if failing:
            monkeypatch.setattr(backup_commands, "_catalog", fail_operation)
            return
        db_path = tmp_path / "backup-catalog.sqlite3"
        backup_path = tmp_path / "backup.zip"
        with ZipFile(backup_path, "w") as archive:
            archive.writestr("manifest.json", '{"db_name": "demo"}')
            archive.writestr("dump.sql", "-- test")
        catalog = BackupCatalog(db_path=db_path)
        backup_id = "00000000-0000-0000-0000-000000000007"
        if catalog.get_by_id(backup_id) is None:
            catalog.start_download(
                backup_id,
                "http://localhost:8069",
                "demo",
                "zip",
                True,
                backup_path,
            )
            catalog.success_download(backup_id, "backup.zip", backup_path.stat().st_size, "")
        catalog.close()
        monkeypatch.setattr(
            backup_commands._catalog_path_provider,
            "provider",
            lambda: db_path,
        )
        return

    if path == ("db", "reset-admin-password"):
        instance = MagicMock()
        instance.config.configured_database_names = ("demo",)
        instance.databases.reset_admin_password_command.return_value = _matrix_command(
            AdminPasswordResetResult(database="demo", completed=True, xml_id="base.user_admin"),
            error=RuntimeError("isolated external operation failed") if failing else None,
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.db.resolve_project_path", lambda _ctx: tmp_path
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.internal.admin_password.resolve_admin_password_secret",
            lambda **_kwargs: ("matrix-admin-secret", "environment"),
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.db.ready_instance",
            lambda _ctx: _resolved_context(MagicMock(), _matrix_environment(), instance),
        )
        return

    if path == ("db", "restore"):
        client = MagicMock()
        if failing:
            client.environments.refresh_database_command.side_effect = fail_operation
        else:
            client.environments.refresh_database_command.return_value = _matrix_command(
                DatabasePreparationResult(
                    mode=DatabasePreparationAction.RESTORE,
                    restored_database="demo_copy",
                )
            )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.db.resolve_project_path", lambda _ctx: tmp_path
        )
        monkeypatch.setattr("odoo_instance_sdk.commands.db.OdooClient", lambda **_kwargs: client)
        return

    if path == ("db", "ls"):
        instance = MagicMock()
        inventory = DatabaseInventoryResult(
            cluster="127.0.0.1:5432",
            databases=(
                DatabaseInventoryItem(
                    cluster="127.0.0.1:5432",
                    cluster_id=None,
                    name="demo",
                    logical_size_bytes=10,
                    active_sessions=0,
                    is_default=True,
                ),
            ),
        )
        instance.databases.list_inventory_command = (
            fail_operation if failing else lambda *_args, **_kwargs: _matrix_command(inventory)
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.pg._database_instance",
            lambda _ctx: (None, instance),
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.db.resolve_project_path", lambda _ctx: tmp_path
        )
        return

    if path == ("db", "rm"):
        instance = MagicMock()
        instance._postgres_cluster = SimpleNamespace(endpoint="127.0.0.1:5432")
        drop_command = _matrix_command(
            DatabaseDropResult(database="demo", cluster="127.0.0.1:5432"),
            error=RuntimeError("isolated external operation failed") if failing else None,
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.db.resolve_project_path", lambda _ctx: tmp_path
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.pg._database_instance",
            lambda _ctx: (None, instance),
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.internal.pg.drop.build_database_drop_command",
            fail_operation if failing else lambda *_args, **_kwargs: drop_command,
        )
        return

    if path[:2] == ("env", "ls"):
        from odoo_instance_sdk.internal.checkout_inventory import build_checkout_inventory

        snapshot = Snapshot(
            schema_version=3,
            generated_at=datetime(2020, 1, 1, tzinfo=UTC),
            projects=(
                ProjectSummary(
                    storage=ProjectStorageFootprint(total_bytes=None, complete=False),
                    id="project-1",
                    name="demo",
                    display_hint="demo",
                    repository_root="/tmp/demo",
                    environment_count=0,
                    cluster=None,
                    runtime=None,
                ),
            ),
            environments=(),
        )
        checkout_inventory = build_checkout_inventory(
            snapshot,
            git_collector=lambda _p, _r: GitActivity(
                default_branch="main",
                head_sha="abc",
                short_sha="abc",
                branch="main",
                ahead=0,
                behind=0,
                diff=None,
                state=GitActivityState.CLEAN,
            ),
        )

        def inventory_operation(**_kwargs: object) -> CheckoutInventory:
            if failing:
                raise RuntimeError("isolated external operation failed")
            return checkout_inventory

        client = MagicMock()
        client.environments.checkout_inventory.side_effect = inventory_operation
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.env.checkout.OdooClient",
            lambda *_args, **_kwargs: client,
        )
        return

    if path == ("ps",):
        ps_inventory = ProcessInventory(
            schema_version=1,
            generated_at=datetime(2020, 1, 1, tzinfo=UTC),
            sample_time=datetime(2020, 1, 1, tzinfo=UTC),
            project_id=None,
        )

        class FakePsMonitor:
            def processes_command(self, project_id: str | None = None) -> Command[ProcessInventory]:
                if failing:
                    return _matrix_command(
                        ps_inventory,
                        error=RuntimeError("isolated external operation failed"),
                    )
                return _matrix_command(ps_inventory)

            def processes(self, project_id: str | None = None) -> ProcessInventory:
                return self.processes_command(project_id=project_id).run()

        monkeypatch.setattr("odoo_instance_sdk.commands.ps.EnvironmentMonitor", FakePsMonitor)
        return

    if path[:2] == ("env", "path"):
        worktree = tmp_path / "worktree"
        worktree.mkdir(exist_ok=True)
        path_environment = _matrix_environment()
        path_environment.worktree_path = str(worktree)
        monkeypatch.setattr("odoo_instance_sdk.client.OdooClient", lambda **_kwargs: MagicMock())
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.env.checkout.resolve_environment",
            fail_operation if failing else lambda *_args, **_kwargs: path_environment,
        )
        return

    if path[:2] in {("env", "rm"), ("env", "sync")}:
        client = MagicMock()
        env = _matrix_environment()
        client.environments.get.return_value = env
        client.environments.remove_command.return_value = _matrix_command(
            None,
            error=RuntimeError("isolated external operation failed") if failing else None,
        )
        client.environments.sync_python_command.return_value = _matrix_command(
            env,
            error=RuntimeError("isolated external operation failed") if failing else None,
        )
        if failing and path[1] == "rm":
            client.environments.get.side_effect = fail_operation
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.env.list.resolve_project_path", lambda _ctx: tmp_path
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.env.list.OdooClient", lambda **_kwargs: client
        )
        return

    if path[0:2] in {
        ("module", "info"),
        ("module", "context"),
        ("module", "where"),
        ("module", "deps"),
        ("module", "install-order"),
    }:
        instance = MagicMock()
        module = __import__("odoo_instance_sdk.models", fromlist=["Module"]).Module(
            name="sale",
            path=str(tmp_path / "sale"),
            manifest_path=str(tmp_path / "sale" / "__manifest__.py"),
            manifest={"version": "1.0"},
        )
        if failing:
            instance.modules.info.side_effect = fail_operation
            instance.modules.context.side_effect = fail_operation
            instance.modules.where.side_effect = fail_operation
            instance.modules.deps.side_effect = fail_operation
            instance.modules.dependencies.side_effect = fail_operation
            instance.modules.install_order.side_effect = fail_operation
        instance.modules.info.return_value = module
        instance.modules.context.return_value = __import__(
            "odoo_instance_sdk.models", fromlist=["ModuleContext"]
        ).ModuleContext(
            modules=(module,),
            database=__import__(
                "odoo_instance_sdk.models", fromlist=["ModuleAvailability"]
            ).ModuleAvailability(state="unavailable", reason="database is not selected"),
        )
        instance.modules.where.return_value = tmp_path / "sale"
        deps_result = __import__(
            "odoo_instance_sdk.models", fromlist=["ModuleDependencies"]
        ).ModuleDependencies(
            module=module,
            dependencies=(
                __import__(
                    "odoo_instance_sdk.models", fromlist=["ModuleDependency"]
                ).ModuleDependency(name="base", path=str(tmp_path / "base")),
            ),
        )
        instance.modules.deps.return_value = deps_result
        instance.modules.dependencies.return_value = deps_result
        instance.modules.install_order.return_value = __import__(
            "odoo_instance_sdk.models", fromlist=["ModuleInstallOrder"]
        ).ModuleInstallOrder(modules=("base", "sale"))
        monkeypatch.setattr(
            "odoo_instance_sdk.cli.cli_context.ready_instance",
            lambda _ctx: _resolved_context(MagicMock(), _matrix_public_environment(), instance),
        )
        return

    if path[:1] == ("git",):
        resource = MagicMock()
        if failing:
            resource.commit_command.side_effect = fail_operation
            resource.generic_commit_command.side_effect = fail_operation
            resource.clone_command.side_effect = fail_operation
            resource.absorb_command.side_effect = fail_operation
            resource.sync_command.side_effect = fail_operation
            resource.generic_sync_command.side_effect = fail_operation
            resource.merge_request_command.side_effect = fail_operation
            resource.rename_branch_command.side_effect = fail_operation
        else:
            resource.commit_command.return_value = _matrix_command(
                _command_result(0, {"result": {"status": "committed"}})
            )
            resource.generic_commit_command.return_value = _matrix_command(
                _command_result(0, {"result": {"status": "committed"}})
            )
            resource.clone_command.return_value = _matrix_command(
                _command_result(0, {"result": {"status": "cloned"}})
            )
            resource.rename_branch_command.return_value = _matrix_command(
                __import__(
                    "odoo_instance_sdk.models", fromlist=["GitBranchRenameResult"]
                ).GitBranchRenameResult(
                    previous_branch="feature", selected_branch="ICODE-91", renamed=True
                )
            )
        resource.check_command.return_value = _matrix_command(
            __import__("odoo_instance_sdk.models", fromlist=["GitCheckResult"]).GitCheckResult(
                base="main", branch="feature", valid=True
            ),
            error=RuntimeError("isolated external operation failed") if failing else None,
        )
        resource.absorb_command.return_value = _matrix_command(
            _command_result(0, {"result": {"status": "absorbed"}})
        )
        resource.sync_command.return_value = _matrix_command(
            _command_result(0, {"result": {"status": "synced"}})
        )
        resource.generic_sync_command.return_value = _matrix_command(
            _command_result(0, {"result": {"status": "synced"}})
        )
        resource.merge_request_command.return_value = _matrix_command(
            _command_result(0, {"result": {"status": "published"}})
        )
        monkeypatch.setattr("odoo_instance_sdk.commands.git._resource", lambda _ctx: resource)
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.git._generic_resource", lambda *_args: resource
        )
        return

    if (
        path in {("eval",), ("exec",)}
        or path[:1] == ("module",)
        or path[:1] == ("test",)
        or path[:1] == ("inspect",)
        or path[:1]
        in {
            ("translations",),
            ("deps",),
            ("vscode",),
        }
    ):
        instance = MagicMock()
        env = _matrix_environment()
        monkeypatch.setattr(
            "odoo_instance_sdk.cli.cli_context.ready_instance",
            lambda _ctx: _resolved_context(MagicMock(), env, instance),
        )

    if path == ("eval",):
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.cli_parts.callbacks.eval_expression_command",
            fail_operation
            if failing
            else lambda *_args, **_kwargs: _matrix_command(
                _command_result(0, {"result": 42}), wrapper_nonce="deadbeefdeadbeef"
            ),
        )
        return

    if path == ("exec",):
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.cli_parts.callbacks.exec_script_command",
            fail_operation
            if failing
            else lambda *_args, **_kwargs: _matrix_command(
                _command_result(0, {"returncode": 0, "stdout": "", "stderr": ""}),
                wrapper_nonce="deadbeefdeadbeef",
            ),
        )
        return

    if path == ("module", "ls"):
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.module.list_modules_command",
            fail_operation
            if failing
            else lambda *_args, **_kwargs: _matrix_command(
                _command_result(
                    0,
                    {"result": [{"name": "sale", "state": "installed"}]},
                )
            ),
        )
        return

    if path == ("test",):
        selection_plan = SimpleNamespace(
            base_source="explicit",
            requested_base="main",
            resolved_base="base-sha",
            merge_base="merge-sha",
            head="head-sha",
            changed_files=("addons/sale/tests/test_sale.py",),
            modules=("sale",),
            ignored_paths=(),
            unmapped_paths=(),
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.test.resolve_changed_selection",
            fail_operation if failing else lambda *_args, **_kwargs: selection_plan,
        )
        if not failing:
            monkeypatch.setattr(
                "odoo_instance_sdk.commands.test.run_odoo_tests_command",
                lambda *_args, **_kwargs: _matrix_command(
                    (
                        OdooTestResult(
                            counts={
                                "tests": 1,
                                "successful": 1,
                                "failed": 0,
                                "errors": 0,
                                "skipped": 0,
                            },
                            failures=False,
                            zero_tests=False,
                            exit_code=0,
                        ),
                        None,
                    )
                ),
            )
        return

    if path[:1] == ("inspect",):
        from odoo_instance_sdk.models import OdooFieldInfo, OdooModelInfo, OdooRefInfo

        inspector = MagicMock()
        failure = RuntimeError("isolated external operation failed") if failing else None
        inspector.model_command.return_value = _matrix_command(
            OdooModelInfo(
                name="res.partner",
                exists=True,
                description="Contact",
                table="res_partner",
                abstract=False,
                transient=False,
                auto=True,
                field_count=7,
            ),
            error=failure,
        )
        inspector.field_command.return_value = _matrix_command(
            OdooFieldInfo(
                model="res.partner",
                name="email",
                exists=True,
                label="Email",
                type="char",
                required=False,
                readonly=False,
                store=True,
                index=False,
                relation=None,
                related=False,
                computed=False,
            ),
            error=failure,
        )
        inspector.ref_command.return_value = _matrix_command(
            OdooRefInfo(
                xmlid="base.user_admin",
                exists=True,
                model="res.users",
                record_id=1,
                display_name="Administrator",
            ),
            error=failure,
        )
        instance = MagicMock()
        instance.inspector = inspector
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.inspect.cli_context.ready_instance",
            lambda _ctx: _resolved_context(MagicMock(), _matrix_environment(), instance),
        )
        return

    if path == ("module", "update"):
        from odoo_instance_sdk.models import ModuleUpdatePlan

        instance = MagicMock()
        instance.modules.plan_update.return_value = ModuleUpdatePlan(modules=("sale",))
        instance.modules.update_command.side_effect = (
            fail_operation
            if failing
            else lambda *_args, **_kwargs: _matrix_command(
                _command_result(0, {"result": {"updated": ["sale"]}})
            )
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.cli.cli_context.ready_instance",
            lambda _ctx: _resolved_context(MagicMock(), _matrix_public_environment(), instance),
        )
        return

    if path == ("module", "test"):
        (tmp_path / "sale").mkdir(exist_ok=True)
        monkeypatch.setattr(
            "odoo_instance_sdk.cli.resolve_module_test_selection",
            lambda *_args, **_kwargs: (
                SimpleNamespace(
                    modules=("sale",),
                    provenance=SimpleNamespace(
                        kind="module",
                        value="sale",
                        module_path=tmp_path / "sale",
                        file_path=None,
                    ),
                ),
            ),
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.module.run_odoo_tests_command",
            fail_operation
            if failing
            else lambda *_args, **_kwargs: _matrix_command(
                (
                    OdooTestResult(
                        counts={
                            "tests": 1,
                            "successful": 1,
                            "failed": 0,
                            "errors": 0,
                            "skipped": 0,
                        },
                        failures=False,
                        zero_tests=False,
                        exit_code=0,
                    ),
                    None,
                )
            ),
        )
        return

    if path == ("translations", "export"):
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.translations.export_translations_command",
            fail_operation if failing else lambda *_args, **_kwargs: _matrix_command([]),
        )
        return

    if path == ("deps", "verify"):
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.cli_parts.callbacks.verify_deps_command",
            fail_operation if failing else lambda **_kwargs: _matrix_command(DepsVerifyResult()),
        )
        return

    if path == ("vscode", "generate"):
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.cli_parts.callbacks.build_launch_profile",
            fail_operation if failing else lambda *_args, **_kwargs: {"name": "demo"},
        )
        return

    if path[:1] == ("debug",):
        from odoo_instance_sdk.models.debug import DebugSnapshot, DebugValue

        payload: DebugSnapshot | DebugValue = (
            DebugValue(expression="1", value="1", type="int")
            if path == ("debug", "eval")
            else DebugSnapshot(session_id="session-1", environment_id="env-1", state="stopped")
        )

        def debug_command(*_args: object, **_kwargs: object) -> Command[DebugSnapshot | DebugValue]:
            if failing:
                raise RuntimeError("isolated external operation failed")
            return _matrix_command(payload)

        resource = MagicMock()
        for method in (
            "start_command",
            "context_command",
            "continue_session_command",
            "step_command",
            "pause_command",
            "eval_command",
            "restart_command",
            "stop_command",
        ):
            setattr(resource, method, debug_command)
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.debug.ready_instance",
            lambda _ctx: _resolved_context(MagicMock(), _matrix_environment(), MagicMock()),
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.debug.DebugResource",
            lambda *_args, **_kwargs: resource,
        )
        return

    if path[:2] in {("db", "locks"), ("db", "stats"), ("db", "bloat"), ("db", "init-monitoring")}:
        resource = MagicMock()
        result = CommandResult(args=[], returncode=0, stdout="", stderr="", duration=0.0)
        db_command: Command[CommandResult] = _matrix_command(
            result,
            error=RuntimeError("isolated external operation failed") if failing else None,
        )
        resource.locks_command.return_value = db_command
        resource.stats_command.return_value = db_command
        resource.bloat_command.return_value = db_command
        resource.init_monitoring_command.return_value = db_command
        if failing and path == ("db", "init-monitoring"):
            resource.init_monitoring_command.side_effect = fail_operation
        environment = _matrix_public_environment()
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.pg._database_resource",
            lambda _ctx, _database: (environment, resource, "demo"),
        )
        return

    if path == ("update",):
        from odoo_instance_sdk.exceptions import UpdateError
        from odoo_instance_sdk.internal.proc import PreparedStep
        from odoo_instance_sdk.models.update import UpdateResult

        odcli_path = tmp_path / "odcli"
        odcli_path.write_text("#!/bin/sh\n", encoding="utf-8")
        odcli_path.chmod(0o755)
        install = PreparedStep(
            step_id="update.install",
            argv=(
                "uv",
                "tool",
                "install",
                "--force",
                "odoo-instance-sdk @ git+https://github.com/maximchikAlexandr/odoo-instance-sdk.git@main",
            ),
            mutating=True,
        )
        migrate = PreparedStep(
            step_id="update.migrate",
            argv=(str(odcli_path), "update", "--format", "json"),
            mutating=True,
        )
        update_plan = ExecutionPlan(
            steps=(
                ActionStep(
                    step_id="update.inspect",
                    action="inspect",
                    description="Inspect installed OdCLI provenance",
                    read_only=True,
                ),
                ActionStep(
                    step_id="update.preflight",
                    action="preflight",
                    description="Verify free space, schema, and migration path",
                    read_only=True,
                ),
                ActionStep(
                    step_id="update.quiesce",
                    action="quiesce",
                    description="Acquire the exclusive update lock",
                    mutating=False,
                ),
                ActionStep(
                    step_id="update.snapshot",
                    action="snapshot",
                    description="Snapshot affected metadata for rollback",
                    mutating=True,
                ),
                install.public_projection(),
                migrate.public_projection(),
                ActionStep(
                    step_id="update.verify",
                    action="verify",
                    description="Verify the new executable, schema, and journal",
                    read_only=True,
                ),
                ActionStep(
                    step_id="update.commit",
                    action="commit",
                    description="Mark success and clear the snapshot",
                    mutating=True,
                ),
            ),
        )

        def build_update_command(**_kwargs: object) -> Command[UpdateResult]:
            if failing:
                raise UpdateError("isolated external operation failed")
            return _matrix_command(
                UpdateResult(
                    outcome="updated",
                    snapshot_state="absent",
                    journal_state="absent",
                ),
                public_plan=update_plan,
            )

        monkeypatch.setattr(
            "odoo_instance_sdk.commands.update.update_command",
            build_update_command,
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.update.preflight_update_command",
            lambda **_kwargs: Command.create(
                ExecutionPlan(),
                lambda _context: UpdateResult(
                    outcome="updated", snapshot_state="absent", journal_state="absent"
                ),
            ),
        )
        return

    if path == ("psql",):
        resource = MagicMock()
        resource.psql_command.return_value = _matrix_command(
            0,
            error=RuntimeError("isolated external operation failed") if failing else None,
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.pg._database_resource",
            lambda _ctx, _database: (_matrix_public_environment(), resource, "demo"),
        )
        return

    if path[0] == "mail":
        from odoo_instance_sdk.models.mail import MailConfigureResult, MailStatus

        status = MailStatus(
            state="running",
            reused=True,
            container_name="odcli-greenmail",
            owner="matrix",
            bind_host="127.0.0.1",
            smtp=None,
            imap=None,
            api=None,
            docker_hostname="odcli-greenmail",
            docker_network="odcli-greenmail",
            image="greenmail/standalone:2.1.15",
            limitation="GreenMail accepts mail locally and does not validate provider delivery, SPF, DKIM, or DMARC.",
        )
        configured = MailConfigureResult(
            database="demo",
            mailbox="odcli-demo@example.test",
            credentials_path="/tmp/odcli-mail.json",
            smtp_host="127.0.0.1",
            smtp_port=13025,
            imap_host="127.0.0.1",
            imap_port=13143,
            placement="host",
            undone=False,
            limitation=status.limitation,
        )
        primitive = {
            ("mail", "up"): "mail_up_command",
            ("mail", "status"): "mail_status_command",
            ("mail", "down"): "mail_down_command",
            ("mail", "configure"): "mail_configure_command",
        }[(path[0], path[1])]
        value = configured if path == ("mail", "configure") else status
        if path == ("mail", "configure"):
            monkeypatch.setattr(
                "odoo_instance_sdk.commands.mail.ready_instance",
                lambda _ctx: SimpleNamespace(instance=MagicMock()),
            )
        monkeypatch.setattr(
            f"odoo_instance_sdk.commands.mail.{primitive}",
            fail_operation if failing else lambda *_args, **_kwargs: _matrix_command(value),
        )
        return

    if path[:1] == ("postgres",):

        class FakeCluster:
            mode = "external"
            owned = False
            endpoint = "127.0.0.1:5432"
            endpoint_host = "127.0.0.1"
            endpoint_port = 5432

            @staticmethod
            def _command(operation: Callable[[], T]) -> Command[T]:
                return Command.create(ExecutionPlan(), lambda _context: operation(), ())

            def approve_image_command(self, *_args: object, **_kwargs: object) -> Command[None]:
                def operation() -> None:
                    if failing:
                        raise RuntimeError("isolated external operation failed")

                return self._command(operation)

            def status_command(self) -> Command[PostgresClusterState]:
                def operation() -> PostgresClusterState:
                    if failing:
                        raise RuntimeError("isolated external operation failed")
                    return PostgresClusterState.HEALTHY

                return self._command(operation)

            def ensure_running_command(self, *, timeout: float) -> Command[None]:
                _ = timeout

                def operation() -> None:
                    if failing:
                        raise RuntimeError("isolated external operation failed")

                return self._command(operation)

            def stop_command(self, *, timeout: float) -> Command[None]:
                _ = timeout

                def operation() -> None:
                    if failing:
                        raise RuntimeError("isolated external operation failed")

                return self._command(operation)

            def to_diagnostic_dict(self) -> dict[str, object]:
                return {
                    "mode": self.mode,
                    "owned": self.owned,
                    "endpoint": self.endpoint,
                    "image": "postgres:16",
                }

        cluster = FakeCluster()
        monkeypatch.setattr(PostgresCluster, "from_project", staticmethod(lambda _path: cluster))
        monkeypatch.setattr(
            "odoo_instance_sdk.internal.postgres_cli.cluster_snapshot",
            lambda _cluster, state: ClusterSnapshot(
                mode="external",
                owned=False,
                state=state,
                endpoint=ClusterEndpoint(host="127.0.0.1", port=5432),
                container=None,
                metrics=None,
                unavailability_reason="external_not_owned",
                sampled_at=None,
            ),
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.internal.postgres_cli.resolve_project_path", lambda _ctx: tmp_path
        )
        return

    if path == ("bug-report", "init"):
        from odoo_instance_sdk.models.bug_report import BugReportInitResult

        draft_dir = tmp_path / "bug-report-draft"
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.bug_report.bug_report_init_command",
            fail_operation
            if failing
            else lambda **_kwargs: _matrix_command(
                BugReportInitResult(
                    report_id="00000000-0000-0000-0000-000000000014",
                    directory=str(draft_dir),
                    report_path=str(draft_dir / "report.md"),
                    metadata_path=str(draft_dir / "metadata.json"),
                    reviews_dir=str(draft_dir / "reviews"),
                    kind="bug",
                    title="matrix draft",
                )
            ),
        )
        return

    if path == ("bug-report", "submit"):
        from odoo_instance_sdk.models.bug_report import BugReportSubmitResult

        preview = BugReportSubmitResult(
            report_id="00000000-0000-0000-0000-000000000014",
            report_valid=True,
            submit_ready=False,
            repository="maximchikAlexandr/odoo-instance-sdk",
            title="matrix draft",
            body="REPORT_ID: 00000000-0000-0000-0000-000000000014\n",
            labels=("bug",),
            payload_sha256="0" * 64,
            submit_blockers=("missing independent review (round 1..3 required)",),
            outcome="dry_run",
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.bug_report.bug_report_submit_command",
            fail_operation if failing else lambda *_args, **_kwargs: _matrix_command(preview),
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.bug_report.bug_report_submit_preview",
            fail_operation if failing else lambda _report_id: preview,
        )
        return

    if path[:1] == ("logs",) and path != ("logs",):
        from odoo_instance_sdk.models.logs import (
            LogCursor,
            LogEvent,
            LogMark,
            LogMarkDeletion,
            LogMarkList,
            LogPage,
        )

        event = LogEvent(
            schema_version=1,
            source="odoo",
            timestamp=None,
            level="ERROR",
            message="deadlock detected",
            project_id="project",
            environment_id="env",
            run_id="run",
            pid=None,
            database=None,
            logger=None,
            parsed=True,
            attributes={},
            cursor="cursor-token",
        )
        page = LogPage(
            events=(event,),
            next_cursor="cursor-token",
            has_more=False,
            window_end_cursor="cursor-token",
            complete=True,
        )
        mark = LogMark(
            name="checkpoint",
            cursor="cursor-token",
            created_at="2020-01-01T00:00:00.000Z",
            environment_id="env",
            run_id="run",
            project_id="project",
        )
        instance = MagicMock()
        instance.search_log_events.return_value = page
        instance.log_cursor.return_value = LogCursor(cursor="cursor-token", run_id="run")
        instance.show_log_mark.return_value = mark
        instance.list_log_marks.return_value = LogMarkList(marks=(mark,))
        instance.create_log_mark_command.return_value = _matrix_command(mark)
        instance.delete_log_mark_command.return_value = _matrix_command(
            LogMarkDeletion(name="checkpoint", deleted=True)
        )
        if failing:
            instance.search_log_events.side_effect = fail_operation
            instance.log_cursor.side_effect = fail_operation
            instance.show_log_mark.side_effect = fail_operation
            instance.list_log_marks.side_effect = fail_operation
            instance.create_log_mark_command.side_effect = fail_operation
            instance.delete_log_mark_command.side_effect = fail_operation
        monkeypatch.setattr(
            "odoo_instance_sdk.cli.cli_context.ready_instance",
            lambda _ctx: _resolved_context(MagicMock(), _matrix_public_environment(), instance),
        )
        return

    if path == ("monitor", "stop"):
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.cli_parts.monitor.stop_monitor_command",
            fail_operation
            if failing
            else lambda: _matrix_command({"status": "stopped", "program": "odcli-monitor"}),
        )
        return
    if path == ("monitor", "restart"):
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.cli_parts.monitor.restart_monitor_command",
            fail_operation
            if failing
            else lambda: _matrix_command({"status": "restarted", "program": "odcli-monitor"}),
        )
        return
    if path == ("monitor", "status"):
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.cli_parts.monitor.monitor_status_command",
            fail_operation
            if failing
            else lambda: _matrix_command({"status": "STOPPED", "program": "odcli-monitor"}),
        )
        return
    if path == ("monitor", "logs"):
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.cli_parts.monitor.monitor_logs_command",
            fail_operation
            if failing
            else lambda: _matrix_command({"status": "ok", "program": "odcli-monitor", "log": ""}),
        )
        return

    raise AssertionError(f"missing matrix setup for {path}")


def _decode_document(document: str, mode: str) -> object:
    if mode == "json":
        return json.loads(document)
    from toon import DecodeOptions, decode

    return decode(document, DecodeOptions(indent=2, strict=True))


def _leaf_matrix_args(
    case: PublicLeafCase, tmp_path: Path, *, failing: bool
) -> tuple[tuple[str, ...], str | None]:
    if failing and case.failure_args is not None:
        args = case.failure_args
    else:
        suffix = case.failure_suffix if failing else case.success_suffix
        args = (*case.args, *suffix)
        if not failing and case.success_path_argument:
            args = (*args, str(tmp_path))
    return args, "pass\n" if case.interactive else None


@pytest.mark.parametrize(
    "case",
    [case for case in PUBLIC_LEAF_CASES if case.is_bounded],
    ids=lambda case: ".".join(case.path),
)
def test_public_cli_leaf_matrix_has_json_toon_parity(
    case: PublicLeafCase, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Exercise every bounded leaf through Click with only its operation mocked."""

    runner = CliRunner()
    success_documents: list[tuple[object, int, str]] = []
    failure_documents: list[tuple[object, int, str]] = []
    for mode in ("json", "toon"):
        with monkeypatch.context() as isolated:
            args, input_text = _leaf_matrix_args(case, tmp_path, failing=False)
            _patch_leaf_external(isolated, case, failing=False, tmp_path=tmp_path)
            success = runner.invoke(
                cli,
                [*args, "--format", mode],
                input=input_text,
            )
            assert success.exit_code == 0, success.output
            assert success.stderr == ""
            assert success.stdout.strip()
            assert "\x1b" not in success.stdout
            assert "odcli_test_master_password" not in success.stdout.lower()
            assert "Would you like" not in success.stdout
            assert "Progress" not in success.stdout
            success_documents.append(
                (_decode_document(success.stdout, mode), success.exit_code, success.stderr)
            )

        with monkeypatch.context() as isolated:
            args, input_text = _leaf_matrix_args(case, tmp_path, failing=True)
            _patch_leaf_external(isolated, case, failing=True, tmp_path=tmp_path)
            failure = runner.invoke(
                cli,
                [*args, "--format", mode],
                input=input_text,
            )
            assert failure.exit_code == 1, failure.output
            assert failure.stderr == ""
            assert failure.stdout.strip()
            assert "\x1b" not in failure.stdout
            assert "odcli_test_master_password" not in failure.stdout.lower()
            assert "Would you like" not in failure.stdout
            assert "Progress" not in failure.stdout
            failure_documents.append(
                (_decode_document(failure.stdout, mode), failure.exit_code, failure.stderr)
            )

    assert success_documents[0] == success_documents[1]
    assert failure_documents[0] == failure_documents[1]
    assert success_documents[0][0]["ok"] is True  # type: ignore[index]
    assert failure_documents[0][0]["ok"] is False  # type: ignore[index]
    assert success_documents[0][0]["dry_run"] is ("--dry-run" in case.args)  # type: ignore[index]
    failure_dry_run = "--dry-run" in case.args and case.path != ("init",)
    assert failure_documents[0][0]["dry_run"] is failure_dry_run  # type: ignore[index]


def _assert_rich_process_inventory(output: str) -> None:
    assert "Process inventory" in output


def _assert_json_process_inventory(output: str) -> None:
    assert _decode_document(output, "json")["ok"] is True  # type: ignore[index]


def _assert_toon_process_inventory(output: str) -> None:
    assert _decode_document(output, "toon")["ok"] is True  # type: ignore[index]


@pytest.mark.parametrize(
    ("mode", "assert_output"),
    [
        ("rich", _assert_rich_process_inventory),
        ("json", _assert_json_process_inventory),
        ("toon", _assert_toon_process_inventory),
    ],
)
def test_ps_formats_execute_one_captured_process_inventory(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    assert_output: Callable[[str], None],
) -> None:
    counters = {"commands": 0, "runs": 0, "snapshots": 0, "backend_samples": 0}
    inventory = ProcessInventory(
        schema_version=1,
        generated_at=datetime(2020, 1, 1, tzinfo=UTC),
        sample_time=datetime(2020, 1, 1, tzinfo=UTC),
        project_id=None,
    )

    def make_command() -> Command[ProcessInventory]:
        def execute(_context: object) -> ProcessInventory:
            counters["runs"] += 1
            counters["snapshots"] += 1
            counters["backend_samples"] += 1
            return inventory

        return Command.create(ExecutionPlan(), execute)

    class FakePsMonitor:
        def processes_command(self, project_id: str | None = None) -> Command[ProcessInventory]:
            counters["commands"] += 1
            return make_command()

        def processes(self, project_id: str | None = None) -> ProcessInventory:
            raise AssertionError("CLI must not use the legacy second-sampling path")

    monkeypatch.setattr("odoo_instance_sdk.commands.ps.EnvironmentMonitor", FakePsMonitor)
    monkeypatch.setattr(
        "odoo_instance_sdk.commands.ps.resolve_monitor_project_id", lambda *_args: None
    )

    result = CliRunner().invoke(cli, ["ps", "--format", mode])
    assert result.exit_code == 0, result.output
    assert counters["commands"] == 1
    assert counters["runs"] == 1
    assert counters["snapshots"] == 1
    assert counters["backend_samples"] == 1
    assert_output(result.stdout)


def _rich_case_args(case: PublicLeafCase, tmp_path: Path) -> list[str]:
    args = list(case.args)
    if case.path in {("prepare-venv",), ("scaffold",)}:
        args.append(str(tmp_path))
    if case.path in (("backup", "ls"), ("resource", "ls")):
        args.append("--all-projects")
    if case.path == ("init",):
        args.append(str(tmp_path))
    if (
        case.requires_dry_run
        and case.path != ("module", "install-order")
        and "--dry-run" not in args
    ):
        args.append("--dry-run")
    return args


def _invoke_rich_leaf(
    case: PublicLeafCase,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> tuple[Result, list[str]]:
    runner = CliRunner()
    with monkeypatch.context() as isolated:
        original_matrix_command = _matrix_command
        execution_calls: list[str] = []
        original_projection = output_commands._rich_plan_projection

        def validating_projection(
            result: JsonValue,
            *,
            command: str,
            warnings: tuple[str, ...] = (),
        ) -> str:
            rendered = original_projection(result, command=command, warnings=warnings)
            if isinstance(result, dict):
                steps = result.get("steps")
                displays = (
                    tuple(
                        str(item["display"])
                        for item in steps
                        if isinstance(item, dict)
                        and item.get("kind") == "process"
                        and isinstance(item.get("display"), str)
                    )
                    if isinstance(steps, list)
                    else ()
                )
                assert all(display in rendered for display in displays), rendered
            return rendered

        def rich_matrix_command(value: Any, **kwargs: Any) -> Command[Any]:
            if kwargs.get("wrapper_nonce") is None:
                kwargs["public_plan"] = _rich_contract_process_plan()
            kwargs["execution_calls"] = execution_calls
            return original_matrix_command(value, **kwargs)

        isolated.setattr(sys.modules[__name__], "_matrix_command", rich_matrix_command)
        isolated.setattr(
            "odoo_instance_sdk.commands.output._rich_plan_projection",
            validating_projection,
        )
        _patch_leaf_external(isolated, case, failing=False, tmp_path=tmp_path)
        invoked = runner.invoke(cli, [*_rich_case_args(case, tmp_path), "--format", "rich"])
    return invoked, execution_calls


@pytest.mark.parametrize(
    "case",
    [case for case in PUBLIC_LEAF_CASES if case.is_bounded],
    ids=lambda case: ".".join(case.path),
)
def test_public_cli_leaf_rich_transport_is_safe_and_deterministic(
    case: PublicLeafCase, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    outputs = [_invoke_rich_leaf(case, monkeypatch, tmp_path)[0].stdout for _ in range(2)]

    assert outputs[0] == outputs[1]
    assert outputs[0].strip()
    assert "\x1b[" not in outputs[0]
    assert '"result"' not in outputs[0]
    assert '"steps"' not in outputs[0]
    assert not re.search(r"\}\s*\n\s*\{", outputs[0])
    assert not re.search(r"\]\s*\n\s*\[", outputs[0])


@pytest.mark.parametrize(
    "case",
    [case for case in PUBLIC_LEAF_CASES if case.path in {("env", "show"), ("env", "ls")}],
    ids=lambda case: ".".join(case.path),
)
def test_public_cli_leaf_rich_environment_expectations(
    case: PublicLeafCase, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    invoked, _execution_calls = _invoke_rich_leaf(case, monkeypatch, tmp_path)

    assert invoked.exit_code == 0, invoked.output
    expectations: dict[tuple[str, ...], tuple[str, ...]] = {
        ("env", "show"): ("Environment", "Name", "demo"),
        ("env", "ls"): ("Project demo", "STATE", "DETAILS", "worktree=/tmp/demo"),
    }
    assert all(label in invoked.stdout for label in expectations[case.path])


@pytest.mark.unit
def test_public_cli_leaf_rich_scalar_path_remains_unwrapped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    case = next(case for case in PUBLIC_LEAF_CASES if case.path == ("env", "path"))
    invoked, _execution_calls = _invoke_rich_leaf(case, monkeypatch, tmp_path)

    assert invoked.exit_code == 0, invoked.output
    assert invoked.stdout == str(tmp_path / "worktree") + "\n"


@pytest.mark.parametrize(
    "case",
    [
        case
        for case in PUBLIC_LEAF_CASES
        if (case.is_bounded and case.requires_dry_run and case.path != ("module", "install-order"))
    ],
    ids=lambda case: ".".join(case.path),
)
def test_public_cli_leaf_rich_dry_run_does_not_execute(
    case: PublicLeafCase, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    invoked, execution_calls = _invoke_rich_leaf(case, monkeypatch, tmp_path)

    assert invoked.exit_code == 0, invoked.output
    assert execution_calls == []


def _rich_contract_process_plan() -> ExecutionPlan:
    from odoo_instance_sdk.internal.proc import PreparedStep

    step = PreparedStep(
        step_id="rich.contract.process",
        argv=("odoo", "--database", "demo"),
        cwd="/worktree",
        read_only=True,
    )
    return ExecutionPlan(
        steps=(step.public_projection(),),
        observations=(
            SemanticPlanObservation(
                kind="semantic",
                goal="Preview the bounded operation",
                targets=("demo",),
            ),
        ),
    )


@pytest.mark.parametrize("mode", ["rich", "json", "toon"])
@pytest.mark.parametrize(
    ("case", "expected_ok", "expected_exit"),
    [
        (DepsVerifyResult(), True, 0),
        (
            DepsVerifyResult(
                pip_check_ok=False,
                distributions=(
                    DepsDistributionDetail(detail="package requires password='pip-secret'"),
                ),
            ),
            False,
            1,
        ),
        (
            DepsVerifyResult(
                missing_imports=(DepsMissingImport(module="sale", import_name="missing_pkg"),),
            ),
            False,
            1,
        ),
        (
            DepsVerifyResult(
                pip_check_ok=False,
                distributions=(DepsDistributionDetail(detail="conflict"),),
                missing_imports=(DepsMissingImport(module="sale", import_name="missing_pkg"),),
            ),
            False,
            1,
        ),
    ],
    ids=["success", "distribution-conflict", "missing-import", "combined-failure"],
)
def test_deps_verify_uses_one_success_predicate_across_formats(
    mode: str,
    case: DepsVerifyResult,
    expected_ok: bool,
    expected_exit: int,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    context = SimpleNamespace(
        source=SimpleNamespace(python=None),
        instance=SimpleNamespace(config=SimpleNamespace()),
        python_path=lambda: tmp_path / "venv" / "bin" / "python",
        worktree_path=lambda: tmp_path,
    )
    monkeypatch.setattr("odoo_instance_sdk.cli.cli_context.ready_instance", lambda _ctx: context)
    monkeypatch.setattr(
        "odoo_instance_sdk.commands.cli_parts.callbacks.verify_deps_command",
        lambda **_kwargs: _matrix_command(case),
    )

    invoked = CliRunner().invoke(cli, ["deps", "verify", "--format", mode])

    assert invoked.exit_code == expected_exit, invoked.output
    combined = invoked.stdout + invoked.stderr
    assert "pip-secret" not in combined
    if mode in {"json", "toon"}:
        document = _decode_document(invoked.stdout, mode)
        assert document["ok"] is expected_ok  # type: ignore[index]
        if expected_ok:
            assert document["data"]["pip_check_ok"] is True  # type: ignore[index]
        else:
            assert document["error"]["code"] == "deps_verify_failed"  # type: ignore[index]
            assert document["error"]["details"]["pip_check_ok"] is case.pip_check_ok  # type: ignore[index]
    elif expected_ok:
        assert "pip check: ok" in combined
    else:
        assert "pip check: issues" in combined
        assert "missing_pkg" in combined or "conflict" in combined or "package requires" in combined


def test_deps_verify_dry_run_preserves_configured_uv_argv(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    uv_executable = tmp_path / "tools" / "uv"
    uv_executable.parent.mkdir()
    uv_executable.write_text("")
    uv_executable.chmod(0o755)
    context = SimpleNamespace(
        source=SimpleNamespace(python="3.12"),
        instance=SimpleNamespace(
            config=SimpleNamespace(deferred_runtime=SimpleNamespace(uv_executable=uv_executable))
        ),
        python_path=lambda: tmp_path / "venv" / "bin" / "python",
        worktree_path=lambda: tmp_path,
    )
    captured: dict[str, object] = {}

    def make_command(**kwargs: object) -> Command[DepsVerifyResult]:
        captured.update(kwargs)
        return _matrix_command(DepsVerifyResult())

    monkeypatch.setattr("odoo_instance_sdk.cli.cli_context.ready_instance", lambda _ctx: context)
    monkeypatch.setattr(
        "odoo_instance_sdk.commands.cli_parts.callbacks.verify_deps_command", make_command
    )

    invoked = CliRunner().invoke(cli, ["deps", "verify", "--dry-run", "--format", "json"])

    assert invoked.exit_code == 0, invoked.output
    assert captured["uv_executable"] == uv_executable
    assert json.loads(invoked.stdout)["dry_run"] is True


@pytest.mark.parametrize(
    "stdout",
    [
        "__ODCLI_PAYLOAD__foreignnonce1234__ {} __END_PAYLOAD__foreignnonce1234__",
        "__ODCLI_PAYLOAD__deadbeefdeadbeef__ {malformed} __END_PAYLOAD__deadbeefdeadbeef__",
    ],
)
def test_shell_zero_exit_without_valid_bound_frame_is_startup_failure(stdout: str) -> None:
    from odoo_instance_sdk.cli import _run_shell_command, _ShellCommandFailure

    command = _matrix_command(
        CommandResult(args=[], returncode=0, stdout=stdout, stderr="", duration=0.0),
        wrapper_nonce="deadbeefdeadbeef",
    )
    with pytest.raises(_ShellCommandFailure) as caught:
        _run_shell_command(
            command_name="eval",
            build_command=lambda: command,
            mode=OutputMode.JSON,
            dry_run=False,
            project_result=lambda _value, payload: payload,
            commit=False,
        )
    assert caught.value.error_code == "eval_startup_failed"
    assert caught.value.details is None


def test_public_cli_leaf_matrix_rejects_env_list_watch_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "odoo_instance_sdk.commands.env.checkout.EnvironmentMonitor.snapshot",
        lambda *_args, **_kwargs: pytest.fail("watch rejection must precede collection"),
    )
    result = CliRunner().invoke(cli, ["env", "ls", "--watch", "--format", "json"])
    assert result.exit_code == 2
    assert result.stdout == ""
    assert "--watch is only available with Rich output" in result.stderr


def test_postgres_cli_diagnostic_formats_share_one_typed_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource = MagicMock()
    result = CommandResult(
        args=[],
        returncode=0,
        stdout="",
        stderr="",
        duration=0.0,
    )
    resource.stats_command.return_value = _matrix_command(result)
    monkeypatch.setattr(
        "odoo_instance_sdk.commands.pg._database_resource",
        lambda _ctx, _database: (_matrix_public_environment(), resource, "demo"),
    )
    documents: list[object] = []
    for mode in ("json", "toon"):
        invoked = CliRunner().invoke(cli, ["db", "stats", "demo", "--format", mode])
        assert invoked.exit_code == 0, invoked.output
        documents.append(_decode_document(invoked.stdout, mode))
    assert documents[0] == documents[1]
    assert resource.stats_command.call_count == 2


def test_init_monitoring_machine_mode_requires_yes_before_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "odoo_instance_sdk.commands.pg._database_resource",
        lambda *_args, **_kwargs: pytest.fail("confirmation must precede resolution"),
    )
    result = CliRunner().invoke(cli, ["db", "init-monitoring", "--format", "json"])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]["code"] == "confirmation_required"


@pytest.mark.parametrize("args", [["--format", "json"], ["--format", "toon"]])
def test_machine_db_drop_requires_yes_before_project_resolution(args: list[str]) -> None:
    with patch(
        "odoo_instance_sdk.commands.pg._database_instance",
        side_effect=AssertionError("confirmation must precede database resolution"),
    ):
        result = CliRunner().invoke(cli, ["db", "rm", "demo", *args])

    assert result.exit_code == 1, result.output
    assert "confirmation_required" in result.output


def test_db_drop_dry_run_emits_plan_without_running_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    command = _matrix_command(None)
    instance = MagicMock()
    instance._postgres_cluster.endpoint = "127.0.0.1:5432"
    builder = MagicMock(return_value=command)
    monkeypatch.setattr(
        "odoo_instance_sdk.commands.pg._database_instance", lambda _ctx: (None, instance)
    )
    monkeypatch.setattr(
        "odoo_instance_sdk.commands.db.resolve_project_path", lambda _ctx: Path.cwd()
    )
    monkeypatch.setattr("odoo_instance_sdk.internal.pg.drop.build_database_drop_command", builder)

    result = CliRunner().invoke(cli, ["db", "rm", "demo", "--dry-run", "--format", "json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["dry_run"] is True
    builder.assert_called_once()


def test_psql_cli_keeps_native_args_and_rejects_document_mode_without_dry_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource = MagicMock()
    resource.psql_command.return_value = _matrix_command(17)
    resolve_resource = MagicMock(return_value=(_matrix_public_environment(), resource, "demo"))
    monkeypatch.setattr("odoo_instance_sdk.commands.pg._database_resource", resolve_resource)
    invoked = CliRunner().invoke(cli, ["psql", "-c", "SELECT 1"])
    assert invoked.exit_code == 17
    assert invoked.stdout == ""
    resource.psql_command.assert_called_once_with(("-c", "SELECT 1"))

    resolved_before_rejection = resolve_resource.call_count
    for args in (("--format", "json"),):
        rejected = CliRunner().invoke(cli, ["psql", *args])
        assert rejected.exit_code == 2
        assert "No such option" in rejected.stderr
        assert "Usage: cli psql" in rejected.stderr
    assert resolve_resource.call_count == resolved_before_rejection
    assert resource.psql_command.call_count == 1

    help_result = CliRunner().invoke(cli, ["psql", "--help"])
    assert help_result.exit_code == 0
    assert "--dry-run" in help_result.stdout
    assert "--format" not in help_result.stdout
    assert "--json" not in help_result.stdout


def _command(path: tuple[str, ...]) -> click.Command:
    command: click.Command = cli
    for name in path:
        assert isinstance(command, click.Group)
        command = command.commands[name]
    return command._loader() if isinstance(command, _LazyCommand) else command


def _option_names(command: click.Command) -> set[str]:
    return {option for param in command.params for option in param.opts}


@dataclass(frozen=True)
class UsageErrorCase:
    leaf: PublicLeafCase
    argv: tuple[str, ...]
    expected_exit: int = 2
    expected_code: str = "usage_error"


def _usage_error_cases() -> tuple[UsageErrorCase, ...]:
    cases: list[UsageErrorCase] = []
    for case in PUBLIC_LEAF_CASES:
        if not case.is_bounded:
            continue
        command = _command(case.path)
        for param in command.params:
            if isinstance(param.type, click.IntRange):
                option = next((name for name in param.opts if name.startswith("--")), None)
                if option is None:
                    continue
                cases.append(UsageErrorCase(case, (option, "not-a-number")))
                if param.type.min is not None:
                    out_of_range = param.type.min - 1
                elif param.type.max is not None:
                    out_of_range = param.type.max + 1
                else:
                    continue
                cases.append(UsageErrorCase(case, (f"{option}={out_of_range}",)))
            if param.required:
                cases.append(UsageErrorCase(case, ()))
            if param.name == "field_selection":
                cases.append(UsageErrorCase(case, ("--fields", "__unknown_field__")))
    return tuple(cases)


@pytest.mark.parametrize(
    "case",
    _usage_error_cases(),
    ids=lambda value: f"{'.'.join(value.leaf.path)}:{' '.join(value.argv) or 'missing'}",
)
def test_supported_machine_usage_errors_have_json_toon_parity(
    case: UsageErrorCase,
) -> None:
    documents: list[object] = []
    for mode in ("json", "toon"):
        invoked = CliRunner().invoke(cli, [*case.leaf.path, *case.argv, "--format", mode])
        assert invoked.exit_code == case.expected_exit, invoked.output
        assert invoked.stderr == ""
        assert invoked.stdout
        assert "\x1b" not in invoked.stdout
        document = _decode_document(invoked.stdout, mode)
        assert document["ok"] is False  # type: ignore[index]
        assert document["error"]["code"] == case.expected_code  # type: ignore[index]
        documents.append(document)
    assert documents[0] == documents[1]


@pytest.mark.parametrize(
    "case",
    [
        case
        for case in PUBLIC_LEAF_CASES
        if case.is_bounded and any(param.required for param in _command(case.path).params)
    ],
    ids=lambda case: ".".join(case.path),
)
def test_missing_required_arguments_use_supported_machine_usage_error(
    case: PublicLeafCase,
) -> None:
    documents: list[object] = []
    for mode in ("json", "toon"):
        invoked = CliRunner().invoke(cli, [*case.path, "--format", mode])
        assert invoked.exit_code == 2, invoked.output
        assert invoked.stderr == ""
        document = _decode_document(invoked.stdout, mode)
        assert document["error"]["code"] == "usage_error"  # type: ignore[index]
        documents.append(document)
    assert documents[0] == documents[1]


def test_env_create_missing_ticket_has_actionable_public_machine_error() -> None:
    invoked = CliRunner().invoke(cli, ["env", "create", "--format", "json"])

    assert invoked.exit_code == 2
    document = json.loads(invoked.stdout)
    assert document["ok"] is False
    assert document["error"]["code"] == "usage_error"
    assert "TICKET" in document["error"]["message"]


def test_format_options_are_local_to_exactly_the_bounded_leaves() -> None:
    for case in PUBLIC_LEAF_CASES:
        if not case.is_bounded:
            continue
        path = case.path
        command = _command(path)
        options = _option_names(command)
        assert "--format" in options, path
        assert "--json" not in options, path

    for path in (("logs",), ("monitor",)):
        options = _option_names(_command(path))
        assert "--format" not in options, path
        assert "--json" not in options, path
    for path in (
        ("db", "locks"),
        ("db", "stats"),
        ("db", "bloat"),
        ("postgres", "ps"),
    ):
        assert "--dry-run" not in _option_names(_command(path)), path
    assert "--dry-run" in _option_names(_command(("db", "init-monitoring")))
    assert "--dry-run" in _option_names(_command(("psql",)))
    for path in (("run",), ("shell",)):
        options = _option_names(_command(path))
        assert "--dry-run" in options, path
        assert "--format" in options, path
        assert "--json" not in options, path

    root_result = CliRunner().invoke(cli, ["--format", "json", "env", "ls"])
    assert root_result.exit_code == 2
    assert root_result.stdout == ""
    assert "No such option" in root_result.stderr


def test_format_resolution_uses_explicit_format_and_rejects_removed_alias() -> None:
    assert resolve_output_mode(None, False) is OutputMode.RICH
    assert resolve_output_mode("json", False) is OutputMode.JSON
    with pytest.raises(click.UsageError, match="removed"):
        resolve_output_mode(None, True)


def test_invalid_format_uses_native_click_parse_failure() -> None:
    result = CliRunner().invoke(cli, ["env", "ls", "--format", "invalid"])
    assert result.exit_code == 2
    assert "Invalid value for '--format'" in result.stderr


def test_json_and_toon_emit_the_same_sanitized_envelope(capsys: pytest.CaptureFixture[str]) -> None:
    result: dict[str, JsonValue] = {
        "message": "secret=***",
        "items": [],
        "enabled": True,
        "value": None,
    }
    emit_json_envelope(ok=True, command="test", result=result, mode=OutputMode.JSON)
    json_document = capsys.readouterr().out
    emit_json_envelope(ok=True, command="test", result=result, mode=OutputMode.TOON)
    toon_document = capsys.readouterr().out

    from toon import DecodeOptions, decode

    json_value = json.loads(json_document)
    toon_value = decode(toon_document, DecodeOptions(indent=2, strict=True))
    assert toon_value == json_value
    assert "\033[" not in json_document + toon_document
    failure = cast(
        "dict[str, dict[str, JsonValue]]",
        build_envelope(ok=False, command="test", error_message="token=hidden"),
    )
    assert failure["error"]["message"] == "<redacted>"


def test_toon_nested_object_lists_preserve_structured_values(
    capsys: pytest.CaptureFixture[str],
) -> None:
    result: dict[str, JsonValue] = {
        "argv": ["--workers=2", "--database=odoo"],
        "rows": [
            {"label": "plain"},
            {"values": [{"name": "nested"}]},
            {"values": ["first", "second"], "label": "primitive-list", "extra": {"ok": True}},
        ],
    }

    emit_json_envelope(ok=True, command="test", result=result, mode=OutputMode.TOON)
    toon_document = capsys.readouterr().out

    assert "argv[2]:" in toon_document
    assert '- "--workers=2"' in toon_document
    assert '- "--database=odoo"' in toon_document
    assert "rows[3]:" in toon_document
    assert "- label: plain" in toon_document
    assert "values[1,]{name}:" in toon_document
    assert "nested" in toon_document
    assert "values[2]: first,second" in toon_document


def test_eval_payload_fields_round_trip_in_json_and_toon(
    capsys: pytest.CaptureFixture[str],
) -> None:
    result: dict[str, JsonValue] = {
        "result": None,
        "user_stdout": "\u0434\u043e\n\u043f\u043e\u0441\u043b\u0435\n",
        "user_error": {
            "type": "ValueError",
            "message": "failure",
            "source": {"file": "<odcli-shell-script>", "line": 1, "text": "raise ValueError()"},
        },
        "truncated": True,
    }
    emit_json_envelope(ok=True, command="eval", result=result, mode=OutputMode.JSON)
    json_document = capsys.readouterr().out
    emit_json_envelope(ok=True, command="eval", result=result, mode=OutputMode.TOON)
    toon_document = capsys.readouterr().out

    from toon import DecodeOptions, decode

    json_value = json.loads(json_document)
    toon_value = decode(toon_document, DecodeOptions(indent=2, strict=True))
    assert toon_value == json_value
    assert json_value["data"]["result"] is None
    assert json_value["data"]["user_stdout"] == "\u0434\u043e\n\u043f\u043e\u0441\u043b\u0435\n"
    assert json_value["data"]["truncated"] is True


def test_shell_failure_details_round_trip_and_rich_parity(
    capsys: pytest.CaptureFixture[str],
) -> None:
    details: dict[str, JsonValue] = {
        "result": None,
        "user_stdout": "before\n",
        "user_error": {
            "type": "ValueError",
            "message": "failure",
            "source": {"file": "<odcli-shell-script>", "line": 2, "text": "raise ValueError()"},
        },
        "truncated": False,
    }
    emit_json_envelope(
        ok=False,
        command="eval",
        error_code="eval_user_code_failed",
        error_message="ValueError: failure",
        error_details=details,
        mode=OutputMode.JSON,
    )
    json_document = capsys.readouterr().out
    emit_json_envelope(
        ok=False,
        command="eval",
        error_code="eval_user_code_failed",
        error_message="ValueError: failure",
        error_details=details,
        mode=OutputMode.TOON,
    )
    toon_document = capsys.readouterr().out

    from toon import DecodeOptions, decode

    json_value = json.loads(json_document)
    toon_value = decode(toon_document, DecodeOptions(indent=2, strict=True))
    assert toon_value == json_value
    assert json_value["ok"] is False
    assert "result" not in json_value
    assert "data" not in json_value
    assert set(json_value["error"]["details"]) == {
        "result",
        "user_stdout",
        "user_error",
        "truncated",
    }
    rendered = _rich_shell_projection(
        failure_document(
            command="eval",
            dry_run=False,
            error_code="eval_user_code_failed",
            error_message="ValueError: failure",
            error_details=details,
        )
    )
    assert "Result: null" in rendered
    assert "Output:" in rendered and "before" in rendered
    assert "Error: ValueError: failure" in rendered


def test_typed_output_documents_are_frozen_and_keep_v1_shape() -> None:
    success = success_document(
        command="typed",
        result={"secret": "password=hidden\x00", "items": [1, True]},
        dry_run=True,
    )
    failure = failure_document(
        command="typed",
        dry_run=False,
        error_code="stale_plan",
        error_message="token=hidden",
    )
    assert isinstance(success, OutputDocument)
    assert isinstance(failure.error, OutputError)
    success_builtins = cast("dict[str, dict[str, JsonValue]]", msgspec.to_builtins(success))
    failure_builtins = cast("dict[str, dict[str, JsonValue]]", msgspec.to_builtins(failure))
    assert success_builtins["result"]["secret"] == r"password=hidden\x00"
    assert failure_builtins["error"]["code"] == "stale_plan"
    assert "details" not in failure_builtins["error"]
    with pytest.raises(AttributeError):
        success.ok = False  # type: ignore[misc]


@pytest.mark.parametrize("dry_run", [False, True])
def test_shared_failure_boundary_requires_and_preserves_resolved_dry_run(
    dry_run: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:
        fail(
            OutputMode.JSON,
            "representative.failure",
            "precondition failed",
            dry_run=dry_run,
        )

    assert caught.value.code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["dry_run"] is dry_run
    assert payload["error"]["code"] == "representative_failure_failed"


def _preview_command_builder() -> tuple[
    Callable[[], Command[str]], RecordingExecutor, list[int], list[str]
]:
    from odoo_instance_sdk.execution import ActionStep, Command, ExecutionPlan
    from odoo_instance_sdk.internal.proc import PreparedAction, RecordingExecutor

    executor = RecordingExecutor()
    builds = [0]
    confirmations: list[str] = []

    def build() -> Command[str]:
        builds[0] += 1
        action = PreparedAction("typed.action", action="inspect", description="inspect")

        def callback(context: RunContext[str]) -> str:
            context.action("typed.action")
            return "done"

        return Command.create(
            ExecutionPlan(
                steps=(ActionStep(step_id="typed.action", action="inspect", description="inspect"),)
            ),
            callback,
            (action,),
            executor=executor,
        )

    return build, executor, builds, confirmations


def test_run_or_preview_builds_once_for_the_dry_run_path(
    capsys: pytest.CaptureFixture[str],
) -> None:
    build, executor, builds, confirmations = _preview_command_builder()

    status, value = run_or_preview(
        build,
        command_name="typed",
        mode=OutputMode.JSON,
        dry_run=True,
        result=lambda item: {"value": item},
        confirm=lambda: confirmations.append("confirmed"),
    )
    assert (status, value, builds[0], confirmations, executor.executed) == (0, None, 1, [], [])
    assert json.loads(capsys.readouterr().out)["dry_run"] is True


def test_run_or_preview_builds_once_and_runs_the_normal_path() -> None:
    build, _executor, builds, confirmations = _preview_command_builder()

    status, value = run_or_preview(
        build,
        command_name="typed",
        mode=OutputMode.JSON,
        dry_run=False,
        result=lambda item: {"value": item},
        confirm=lambda: confirmations.append("confirmed"),
    )
    assert status == 0
    assert value == "done"
    assert builds[0] == 1
    assert confirmations == ["confirmed"]


def test_rich_bounded_runner_is_sparse_and_reports_reliable_units(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from odoo_instance_sdk.internal.proc import StepEvent

    def run(observer: Callable[[StepEvent], None]) -> str:
        observer(StepEvent(step_id="download", kind="started"))
        observer(
            StepEvent(
                step_id="download",
                kind="progress",
                elapsed=0.25,
                completed_units=5,
                total_units=10,
            )
        )
        observer(StepEvent(step_id="download", kind="completed", elapsed=0.5))
        return "ok"

    class NonTerminalConsole:
        is_terminal = False

    assert run_rich_bounded(run, console=cast("Console", NonTerminalConsole())) == "ok"
    output = capsys.readouterr().out
    assert "[download] started elapsed=" in output
    assert "[download] progress units=5/10 (50%) elapsed=0.250s" in output
    assert "[download] completed elapsed=0.500s" in output


def test_rich_bounded_runner_exposes_a_slow_step_before_completion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from odoo_instance_sdk.internal.proc import StepEvent

    emitted: list[str] = []
    monkeypatch.setattr(
        "odoo_instance_sdk.commands.output.rich_print",
        lambda value, **_kwargs: emitted.append(value),
    )

    class NonTerminalConsole:
        is_terminal = False

    def run(observer: Callable[[StepEvent], None]) -> str:
        observer(StepEvent(step_id="slow", kind="started", elapsed=0.0))
        assert emitted == ["[slow] started elapsed=0.000s"]
        observer(StepEvent(step_id="slow", kind="progress", elapsed=0.25))
        observer(StepEvent(step_id="slow", kind="completed", elapsed=0.5))
        return "done"

    assert run_rich_bounded(run, console=cast("Console", NonTerminalConsole())) == "done"
    assert emitted[-1] == "[slow] completed elapsed=0.500s"


def test_rich_bounded_runner_is_deterministic_and_omits_unknown_percentage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from odoo_instance_sdk.internal.proc import StepEvent

    class NonTerminalConsole:
        is_terminal = False

    def render() -> list[str]:
        emitted: list[str] = []
        monkeypatch.setattr(
            "odoo_instance_sdk.commands.output.rich_print",
            lambda value, **_kwargs: emitted.append(value),
        )

        def run(observer: Callable[[StepEvent], None]) -> None:
            observer(StepEvent(step_id="probe", kind="started", elapsed=0.0))
            observer(
                StepEvent(
                    step_id="probe",
                    kind="progress",
                    elapsed=0.25,
                    completed_units=3,
                )
            )
            observer(StepEvent(step_id="probe", kind="completed", elapsed=0.5))

        run_rich_bounded(run, console=cast("Console", NonTerminalConsole()))
        return emitted

    first = render()
    second = render()
    assert first == second
    assert first[1] == "[probe] progress units=3 elapsed=0.250s"
    assert "%" not in first[1]


def test_rich_bounded_runner_closes_tty_live_on_ctrl_c(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from odoo_instance_sdk.internal.proc import StepEvent

    class TerminalConsole:
        is_terminal = True

    instances: list[object] = []

    class FakeLive:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            self.exited = False
            instances.append(self)

        def __enter__(self) -> FakeLive:
            return self

        def __exit__(self, *_args: object) -> Literal[False]:
            self.exited = True
            return False

        def update(self, _value: object, *, refresh: bool = False) -> None:
            assert refresh is True

    monkeypatch.setattr("rich.live.Live", FakeLive)

    def run(observer: Callable[[StepEvent], None]) -> None:
        observer(StepEvent(step_id="slow", kind="started", elapsed=0.0))
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_rich_bounded(run, console=cast("Console", TerminalConsole()))
    assert len(instances) == 1
    assert getattr(instances[0], "exited") is True


@pytest.mark.parametrize(
    ("command", "result", "expected"),
    [
        (
            "exec",
            {"database": "demo", "modules": ["sale", "stock"], "commit": True},
            'status=success database=demo modules=["sale","stock"] transaction=commit',
        ),
        (
            "exec",
            {"commit": False},
            "status=success transaction=rollback",
        ),
        (
            "test",
            {"database": "demo", "http_url": "http://localhost:8069", "modules": ["sale"]},
            'status=success database=demo url=http://localhost:8069 modules=["sale"]',
        ),
        ("postgres.up", {"value": "done"}, "status=success"),
    ],
    ids=["exec-commit", "exec-rollback", "test-summary", "no-summary"],
)
def test_rich_success_has_one_common_completion_line(
    command: str,
    result: dict[str, JsonValue],
    expected: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    emit(
        success_document(command=command, result=result),
        OutputMode.RICH,
        rich=lambda _document: "existing projection",
    )
    lines = capsys.readouterr().out.splitlines()
    assert lines.count(expected) == 1
    assert sum(line.startswith("status=success") for line in lines) == 1


@pytest.mark.parametrize("mode", [OutputMode.JSON, OutputMode.TOON])
def test_rich_completion_does_not_change_machine_document(
    mode: OutputMode,
    capsys: pytest.CaptureFixture[str],
) -> None:
    result: dict[str, JsonValue] = {"database": "demo", "commit": True}
    emit(success_document(command="exec", result=result), mode)
    output = capsys.readouterr().out
    document = _decode_document(output, mode.value)
    assert document["result"] == result  # type: ignore[index]
    assert "status=success" not in output


def test_action_postcondition_failure_emits_failed_without_completion() -> None:
    from odoo_instance_sdk.internal.proc import StepEvent

    events: list[StepEvent] = []

    def operation() -> None:
        raise RuntimeError("postcondition failed")

    with pytest.raises(RuntimeError, match="postcondition failed"):
        action_command("restore", operation).run(observer=events.append)
    assert [(event.step_id, event.kind) for event in events] == [
        ("restore", "started"),
        ("restore", "failed"),
    ]


@pytest.mark.parametrize(
    "operation",
    [
        "db.refresh",
        "db.restore",
        "env.lifecycle",
        "test",
        "module.update",
        "eval",
        "exec",
        "translations.export",
        "postgres.up",
    ],
)
def test_progress_inventory_is_identified_and_machine_silent(
    operation: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from odoo_instance_sdk.internal.proc import StepEvent

    events: list[StepEvent] = []
    command = action_command(operation, lambda: "done")

    def run(observer: Callable[[StepEvent], None]) -> str:
        def observe(event: StepEvent) -> None:
            events.append(event)
            observer(event)

        return command.run(observer=observe)

    class NonTerminalConsole:
        is_terminal = False

    result = run_rich_bounded(run, console=cast("Console", NonTerminalConsole()))
    captured = capsys.readouterr().out

    assert result == "done"
    assert [event.kind for event in events] == ["started", "completed"]
    assert all(event.step_id and event.operation and event.target for event in events)
    # Rich receives identified lifecycle events and no bare lifecycle line.
    assert f"[{operation}] started" in captured
    assert f"[{operation}] completed" in captured

    run_or_preview(
        lambda: action_command(operation, lambda: "done"),
        command_name=operation,
        mode=OutputMode.JSON,
        dry_run=False,
        result=lambda value: {"value": value},
        progress=True,
    )
    machine_output = capsys.readouterr().out
    assert "started" not in machine_output
    assert "completed" not in machine_output


def test_run_or_preview_maps_ctrl_c_to_exit_130() -> None:
    def operation() -> None:
        raise KeyboardInterrupt

    with pytest.raises(click.exceptions.Exit) as caught:
        run_or_preview(
            lambda: action_command("slow", operation),
            command_name="slow",
            mode=OutputMode.RICH,
            dry_run=False,
            progress=True,
        )
    assert caught.value.exit_code == 130


def test_rich_plan_projection_preserves_ordered_steps_and_multiline_input(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Rich is a pure, readable projection of the same redacted plan."""
    from odoo_instance_sdk.execution import Command, ExecutionPlan
    from odoo_instance_sdk.internal.proc import PreparedAction, PreparedStep

    private_process = PreparedStep(
        step_id="instance.shell_script",
        argv=("odoo", "--config", "password=top secret"),
        stdin=b"password=top secret\nprint('ready')\n",
        public_input_preview="password=top secret\nprint('ready')\n",
        secret_values=("top secret",),
        cwd="/private/worktree",
        environment=(("DB_PASSWORD", "top secret"),),
        mutating=True,
    )
    private_action = PreparedAction(
        "instance.commit",
        action="commit",
        description="Commit transaction",
        mutating=True,
    )
    plan = ExecutionPlan(
        steps=(private_process.public_projection(), private_action.public_projection()),
        observations=({"probe": "git", "read_only": True, "executed_during_planning": True},),
        warnings=("rollback remains available",),
    ).with_fingerprint(secrets=("top secret",))

    def callback(context: RunContext[None]) -> None:
        context.process("instance.shell_script")
        context.action("instance.commit")

    command = Command.create(plan, callback, steps=(private_process, private_action))
    assert _emit_plan(command, command_name="instance.shell", mode=OutputMode.RICH) == 0
    rendered = capsys.readouterr().out
    assert "1. process instance.shell_script [mutating]" in rendered
    assert "2. action instance.commit [mutating]" in rendered
    assert "stdin: |" in rendered
    assert "print('ready')" in rendered
    assert "classification: mutating" in rendered
    assert "top secret" not in rendered
    assert "observations:" in rendered
    assert "warnings:" in rendered
    assert plan.fingerprint in rendered


def test_plan_machine_transports_are_equal_for_one_frozen_redacted_plan(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from odoo_instance_sdk.execution import Command, ExecutionPlan

    plan = ExecutionPlan(
        observations=({"token": "<redacted>", "read_only": True},),
        warnings=("secret remains redacted",),
    ).with_fingerprint(secrets=("token-value",))
    command = Command.create(plan, lambda _context: None)

    _emit_plan(command, command_name="probe", mode=OutputMode.JSON)
    json_document = capsys.readouterr().out
    _emit_plan(command, command_name="probe", mode=OutputMode.TOON)
    toon_document = capsys.readouterr().out
    from toon import DecodeOptions, decode

    assert decode(toon_document, DecodeOptions(indent=2, strict=True)) == json.loads(json_document)


def test_semantic_plan_projection_hides_private_execution_details(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from odoo_instance_sdk.execution import (
        Command,
        ExecutionPlan,
        PlanPrecondition,
        SemanticPlanObservation,
    )

    plan = ExecutionPlan(
        observations=(
            SemanticPlanObservation(
                kind="semantic",
                goal="Update the module",
                targets=("demo",),
                mutations=("write module files",),
                preconditions=(
                    PlanPrecondition(
                        name="http-port-free",
                        status="failed",
                        detail="127.0.0.1:8069 is occupied",
                    ),
                ),
                warnings=("preview only",),
            ),
        ),
    ).with_fingerprint()
    command = Command.create(plan, lambda _context: None)

    assert _emit_plan(command, command_name="module.update", mode=OutputMode.RICH) == 0
    rendered = capsys.readouterr().out
    assert "Goal: Update the module" in rendered
    assert "Preconditions:" in rendered
    assert "127.0.0.1:8069 is occupied" in rendered
    assert "fingerprint" not in rendered


def _assert_actual_builder_rich_preview(
    command: Command[Any],
    *,
    command_name: str,
    capsys: pytest.CaptureFixture[str],
    executor: Any | None = None,
) -> None:
    """Project a real builder's captured plan without invoking its callback."""
    from odoo_instance_sdk.execution import PlanPrecondition, SemanticPlanObservation

    displays = tuple(step.display for step in command.plan.process_steps)
    assert displays, f"{command_name} must capture at least one process"
    semantic_plan = msgspec.structs.replace(
        command.plan,
        observations=(
            SemanticPlanObservation(
                kind="semantic",
                goal=f"Preview {command_name}",
                preconditions=(
                    PlanPrecondition(name="preflight", status="failed", detail="preview only"),
                ),
            ),
        ),
    )
    status, value = run_or_preview(
        lambda: command,
        command_name=command_name,
        mode=OutputMode.RICH,
        dry_run=True,
        preview=lambda _command: model_to_dict(semantic_plan),
    )
    rendered = capsys.readouterr().out
    assert (status, value) == (0, None)
    positions: list[int] = []
    offset = 0
    for display in displays:
        position = rendered.index(display, offset)
        positions.append(position)
        offset = position + len(display)
    assert positions == sorted(positions)
    assert "preflight: failed" in rendered
    assert "fingerprint:" not in rendered
    for private_field in ("argv:", "executable:", "cwd:", "timeout:", "environment:", "stdin:"):
        assert private_field not in rendered
    if executor is not None:
        assert executor.executed == []


@pytest.mark.parametrize(
    "branch",
    [
        "run",
        "project.run",
        "environment.run",
        "module.update",
        "translations.export",
        "test",
        "postgres.up",
        "postgres.stop",
        "environment.sync",
        "environment.remove",
    ],
)
def test_rich_dry_run_uses_real_command_builders(
    branch: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Actual leaf builders retain their process displays in a zero-execution preview."""
    from odoo_instance_sdk.config import InstanceConfig
    from odoo_instance_sdk.internal import proc as proc_module
    from odoo_instance_sdk.internal.address import AddressState
    from odoo_instance_sdk.internal.automation import (
        export_translations_command,
        run_odoo_tests_command,
    )
    from odoo_instance_sdk.internal.proc import RecordingExecutor
    from odoo_instance_sdk.models import ModuleUpdatePlan, OdooTestSpec, StartConfig
    from odoo_instance_sdk.resources.environment import EnvironmentResource
    from odoo_instance_sdk.resources.instance import OdooInstance
    from odoo_instance_sdk.resources.instance.runtime import _RuntimeBinding
    from odoo_instance_sdk.resources.postgres import PostgresCluster

    instance = OdooInstance(
        config=InstanceConfig(
            base_url="http://127.0.0.1:8069",
            start_config=StartConfig(http_port=0, addons_path=[str(tmp_path / "addons")]),
            command_prefix=("python", "odoo-bin"),
            default_cwd=tmp_path,
            configured_database_names=("demo",),
            db_host="127.0.0.1",
            db_port=5432,
            db_user="odoo",
        ),
        _client=MagicMock(),
    )
    executor = RecordingExecutor()
    monkeypatch.setattr("odoo_instance_sdk.internal.proc.SubprocessExecutor", lambda: executor)
    command: Command[Any]
    if branch in {"run", "project.run", "environment.run"}:
        if branch == "project.run":
            instance._runtime_binding = _RuntimeBinding(
                owner_kind="project",
                owner_id="project",
                project_id="project",
                repository_root=tmp_path,
                git_common_dir=tmp_path / ".git",
            )
        elif branch == "environment.run":
            instance._environment_id = "environment"
        command = instance.run_foreground_command(args=("--stop-after-init",))
    elif branch == "module.update":
        command = instance.modules.update_command(
            ("sale",), selection=ModuleUpdatePlan(modules=("sale",))
        )
    elif branch == "translations.export":
        command = export_translations_command(
            instance, ("sale",), ("en_US",), worktree_root=tmp_path
        )
    elif branch == "test":
        monkeypatch.setattr(
            "odoo_instance_sdk.internal.automation.probe_address",
            lambda *_args, **_kwargs: AddressState.FREE,
        )
        command = run_odoo_tests_command(
            instance,
            OdooTestSpec(modules=("sale",), test_tags="/sale"),
            http_interface="127.0.0.1",
            http_port=0,
        )
    elif branch in {"postgres.up", "postgres.stop"}:
        postgres_root = tmp_path / "postgres"
        postgres_root.mkdir()
        (postgres_root / "compose.yaml").write_text("services: {}\n")
        monkeypatch.setattr(
            "odoo_instance_sdk.internal.paths.get_project_postgres_dir",
            lambda _project_id: postgres_root,
        )
        cluster = PostgresCluster(
            _repository_root=tmp_path,
            _project_id="rich-preview",
            _mode="compose",
            _endpoint_host="127.0.0.1",
            _endpoint_port=5432,
            _image="postgres:16",
            _user="odoo",
        )
        command = (
            cluster.ensure_running_command(executor=executor)
            if branch == "postgres.up"
            else cluster.stop_command(executor=executor)
        )
    else:
        root = tmp_path / "project"
        worktree = root / "worktree"
        (root / ".odcli").mkdir(parents=True)
        worktree.mkdir()
        (root / ".odcli" / "project.toml").write_text(
            '[project]\nrequirements = ["requirements.txt"]\n'
        )
        (root / "requirements.txt").write_text("httpx\n")
        environment = _matrix_public_environment()
        environment = msgspec.structs.replace(
            environment,
            repository_root=str(root),
            worktree_path=str(worktree),
            dependency_lock_path=str(worktree / "uv.lock"),
            python_environment_path=str(worktree / ".venv"),
            generated_config_path=str(worktree / "odoo.conf"),
        )
        resource = EnvironmentResource(_client=MagicMock())
        if branch == "environment.sync":
            monkeypatch.setattr(proc_module, "SubprocessExecutor", lambda: executor)
            command = resource.sync_python_command(environment)
        else:
            command = resource.remove_command(environment, executor=executor)

    _assert_actual_builder_rich_preview(
        command, command_name=branch, capsys=capsys, executor=executor
    )


def test_rich_dry_run_uses_actual_environment_checkout_builder(
    env_client: Any,
    project_manifest: Path,
    fake_python: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from odoo_instance_sdk.internal import proc as proc_module
    from odoo_instance_sdk.internal.proc import RecordingExecutor
    from odoo_instance_sdk.resources.environment import EnvironmentCheckoutOptions

    executor = RecordingExecutor()
    monkeypatch.setattr(proc_module, "SubprocessExecutor", lambda: executor)

    command = env_client.environments.checkout_command(
        project_manifest,
        "feature/rich-preview",
        options=EnvironmentCheckoutOptions(python=str(fake_python), source_database="comerta"),
    )

    _assert_actual_builder_rich_preview(
        command, command_name="env.checkout", capsys=capsys, executor=executor
    )


def test_capture_boundary_corpus_is_secret_free_in_all_public_surfaces(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """One captured private step must stay safe in plans, results, and failures."""
    from odoo_instance_sdk.internal.proc import (
        PreparedStep,
        ProcessResult,
        ProcessSpawnError,
        ProcessTimeoutError,
        SubprocessExecutor,
    )
    from odoo_instance_sdk.resources.instance.auxiliary_restore import _command_result

    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyIn0.signature"
    cookie = "session=oauth-cookie-value"
    bearer = "bearer-oauth-value"
    uri_password = "uri-password-value"
    client_secret = "client-secret-value"
    refresh_token = "refresh-token-value"
    database_url = "postgresql://db-user:database-url-password@example.test/app"
    private = PreparedStep(
        step_id="security.corpus",
        argv=(
            "tool",
            "--profile=staging",
            "--client-secret",
            client_secret,
            f"--refresh-token={refresh_token}",
            "--header",
            f"Authorization: Bearer {bearer}",
            "--cookie",
            cookie,
            f"https://oauth:{uri_password}@example.test/callback",
            jwt,
        ),
        environment=(
            ("DATABASE_URL", database_url),
            ("OAUTH_COOKIE", cookie),
            ("LANG", "C"),
        ),
        environment_snapshot=(
            ("DATABASE_URL", database_url),
            ("OAUTH_COOKIE", cookie),
            ("INHERITED_PRIVATE", "inherited-secret"),
        ),
        environment_overrides=(
            ("DATABASE_URL", database_url),
            ("OAUTH_COOKIE", cookie),
            ("LANG", "C"),
        ),
        stdin=b'password = "quoted\nmultiline-secret"\n',
        public_input_preview=None,
        secret_values=(
            client_secret,
            refresh_token,
            bearer,
            cookie,
            uri_password,
            jwt,
            database_url,
            "inherited-secret",
            "multiline-secret",
        ),
        timeout=0.01,
    )
    command: Command[ProcessResult] = Command.create(
        ExecutionPlan(steps=(private.public_projection(),)).with_fingerprint(
            secrets=private.secret_values
        ),
        lambda context: context.process(private.step_id),
        steps=(private,),
    )
    raw_values = (*private.secret_values, "quoted")

    for mode in (OutputMode.RICH, OutputMode.JSON, OutputMode.TOON):
        _emit_plan(command, command_name="security.corpus", mode=mode)
        rendered = capsys.readouterr().out
        for value in raw_values:
            assert value not in rendered
    assert "--profile=staging" in private.public_projection().argv

    result = _command_result(
        ProcessResult(
            argv=private.argv,
            returncode=9,
            stdout=f"jwt={jwt}\n{database_url}\n{cookie}\n",
            stderr=f"Authorization: Bearer {bearer}; uri={uri_password}\n",
            duration=0.01,
            cwd=private.cwd,
            environment=private.environment,
        ),
        private.timeout,
        private,
    )
    result_text = repr(result)
    for value in raw_values:
        assert value not in result_text

    missing = PreparedStep(
        step_id="security.spawn",
        argv=("/definitely/missing", "--client-secret", client_secret),
        secret_values=(client_secret,),
    )
    with pytest.raises(ProcessSpawnError) as spawn:
        SubprocessExecutor().execute(missing)
    assert client_secret not in str(spawn.value)

    timeout_step = PreparedStep(
        step_id="security.timeout",
        argv=(sys.executable, "-c", "import time; time.sleep(1)", "--token", jwt),
        secret_values=(jwt,),
        timeout=0.01,
    )
    with pytest.raises(ProcessTimeoutError) as timed_out:
        SubprocessExecutor().execute(timeout_step)
    assert jwt not in str(timed_out.value)


@pytest.mark.parametrize("source", ["direct", "imported", "catalog"])
def test_public_success_result_sources_are_sanitized_before_json_and_toon(
    source: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    payload = "\x00\x1f\n\x1b[2J\x7f\x80\x9b31m"

    def invoke(mode: str) -> object:
        with monkeypatch.context() as isolated:
            if source == "direct":
                args = [
                    "init",
                    "--no-input",
                    "--allow-partial",
                    "--dry-run",
                    "--odoo-bin",
                    "/opt/odoo/odoo-bin",
                    "--python",
                    f"python-{payload}",
                    "--project",
                    str(tmp_path),
                ]
            elif source == "imported":
                launch = tmp_path / "launch.json"
                launch.write_text(
                    json.dumps(
                        {
                            "configurations": [
                                {
                                    "name": "Odoo malicious",
                                    "type": "debugpy",
                                    "request": "launch",
                                    "program": "${workspaceFolder}/odoo-bin",
                                    "python": f"python-{payload}",
                                    "args": [f"--dev={payload}"],
                                }
                            ]
                        }
                    ),
                    encoding="utf-8",
                )
                args = [
                    "init",
                    "--no-input",
                    "--allow-partial",
                    "--dry-run",
                    "--from-vscode",
                    str(launch),
                    "--launch-name",
                    "Odoo malicious",
                    "--project",
                    str(tmp_path),
                ]
            else:
                from odoo_instance_sdk.internal.checkout_inventory import build_checkout_inventory

                snapshot = Snapshot(
                    schema_version=3,
                    generated_at=datetime(2020, 1, 1, tzinfo=UTC),
                    projects=(
                        ProjectSummary(
                            storage=ProjectStorageFootprint(total_bytes=None, complete=False),
                            id="project",
                            name=payload,
                            display_hint=payload,
                            repository_root="/tmp/demo",
                            environment_count=0,
                            cluster=None,
                            runtime=None,
                        ),
                    ),
                    environments=(),
                )
                inventory = build_checkout_inventory(
                    snapshot,
                    git_collector=lambda _p, _r: GitActivity(
                        default_branch="main",
                        head_sha="abc",
                        short_sha="abc",
                        branch="main",
                        ahead=0,
                        behind=0,
                        diff=None,
                        state=GitActivityState.CLEAN,
                    ),
                )
                env_client = MagicMock()
                env_client.environments.checkout_inventory.return_value = inventory
                isolated.setattr(
                    "odoo_instance_sdk.commands.env.checkout.OdooClient",
                    lambda *_args, **_kwargs: env_client,
                )
                args = ["env", "ls", "--all-projects"]
            result = CliRunner().invoke(cli, [*args, "--format", mode])
            assert result.exit_code == 0, result.output
            assert result.stderr == ""
            document = result.stdout
            assert document.strip()
            assert not any(
                (ord(char) < 0x20 and char not in "\n") or 0x7F <= ord(char) <= 0x9F
                for char in document
            )
            return _decode_document(document, mode)

    json_value = invoke("json")
    toon_value = invoke("toon")
    assert toon_value == json_value
    assert json_value["ok"] is True  # type: ignore[index]
    result_value = json_value["result"]  # type: ignore[index]
    assert payload not in json.dumps(result_value)
    assert any(
        escaped in json.dumps(result_value) for escaped in (r"\x00", r"\x1b", r"\x9b", r"\x7f")
    )


@pytest.mark.parametrize("mode", ["json", "toon"])
def test_doctor_machine_mode_outside_project_emits_one_failure_document(
    mode: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(cli, ["doctor", "--format", mode])

    assert result.exit_code == 1
    assert result.stderr == ""
    assert result.stdout.count("\n") >= 1
    document = _decode_document(result.stdout, mode)
    assert document["ok"] is False  # type: ignore[index]
    assert document["command"] == "doctor"  # type: ignore[index]
    assert document["error"]["code"] == "doctor_failed"  # type: ignore[index]
    assert "Project" not in result.stdout


def test_output_options_is_a_click_option_composition_helper() -> None:
    @output_options
    @click.command()
    def command(output_format: str | None, json_output: bool) -> None:
        click.echo(resolve_output_mode(output_format, json_output).value)

    runner = CliRunner()
    assert runner.invoke(command, ["--format", "json"]).output == "json\n"
    removed = runner.invoke(command, ["--json"])
    assert removed.exit_code == 2
    assert "No such option '--json'" in removed.output


@pytest.mark.parametrize("mode", ["rich", "json", "toon"])
def test_project_module_update_keeps_confirmation_and_output_contract(
    mode: str, tmp_path: Path
) -> None:
    project = ProjectConfig(
        repository_root=tmp_path,
        python=sys.executable,
        odoo_bin=Path(sys.executable),
    )
    modules = MagicMock()
    from odoo_instance_sdk.models import ModuleUpdatePlan

    modules.plan_update.return_value = ModuleUpdatePlan(modules=("sale",))
    instance = SimpleNamespace(
        config=SimpleNamespace(
            start_config=StartConfig(db_name="project_db"),
            command_prefix=(sys.executable, str(tmp_path / "odoo-bin")),
        ),
        modules=modules,
    )
    resolved = ResolvedContext(
        client=cast("Any", object()),
        source=cast("Any", project),
        instance=cast("Any", instance),
        provenance="cwd",
    )
    command = _matrix_command(_command_result(0, {"result": {"updated": ["sale"]}}))
    modules.update_command.return_value = command
    with patch("odoo_instance_sdk.cli.cli_context.ready_instance", return_value=resolved):
        result = CliRunner().invoke(
            cli,
            ["module", "update", "sale", "--yes", "--format", mode],
        )

    assert result.exit_code == 0, result.output
    modules.update_command.assert_called_once()
    assert modules.update_command.call_args[0][0] == ("sale",)
    if mode == "rich":
        assert "Updated modules:" in result.output
        assert "sale" in result.output
    else:
        if mode == "json":
            payload = json.loads(result.stdout)
        else:
            from toon import DecodeOptions, decode

            payload = decode(result.stdout, DecodeOptions(indent=2, strict=True))
        assert payload["result"] == payload["data"]
        assert payload["result"]["modules"] == ["sale"]
        assert payload["result"]["updated"] == ["sale"]


def test_project_module_update_incomplete_result_is_a_failure_document(tmp_path: Path) -> None:
    project = ProjectConfig(
        repository_root=tmp_path,
        python=sys.executable,
        odoo_bin=Path(sys.executable),
    )
    incomplete = _command_result(0, {"result": {"updated": []}})
    from odoo_instance_sdk.models import ModuleUpdatePlan

    modules = MagicMock()
    modules.plan_update.return_value = ModuleUpdatePlan(modules=("sale",))
    modules.update_command.return_value = _matrix_command(incomplete)

    instance = SimpleNamespace(
        config=SimpleNamespace(start_config=StartConfig(db_name="project_db")),
        modules=modules,
    )
    resolved = ResolvedContext(
        client=cast("Any", object()),
        source=cast("Any", project),
        instance=cast("Any", instance),
        provenance="cwd",
    )
    with patch("odoo_instance_sdk.cli.cli_context.ready_instance", return_value=resolved):
        result = CliRunner().invoke(
            cli,
            ["module", "update", "sale", "--yes", "--format", "json"],
        )

    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert "updated" not in result.stdout
    assert "did not confirm" in payload["error"]["message"]


def test_env_list_toon_is_one_machine_document(monkeypatch: pytest.MonkeyPatch) -> None:
    from odoo_instance_sdk.internal.checkout_inventory import build_checkout_inventory

    snapshot = Snapshot(
        schema_version=3,
        generated_at=datetime.now(UTC),
        projects=(),
        environments=(),
    )
    inventory = build_checkout_inventory(
        snapshot,
        git_collector=lambda _p, _r: GitActivity(
            default_branch="main",
            head_sha="abc",
            short_sha="abc",
            branch="main",
            ahead=0,
            behind=0,
            diff=None,
            state=GitActivityState.CLEAN,
        ),
    )
    client = MagicMock()
    client.environments.checkout_inventory.return_value = inventory
    monkeypatch.setattr(
        "odoo_instance_sdk.commands.env.checkout.OdooClient",
        lambda *_args, **_kwargs: client,
    )
    result = CliRunner().invoke(cli, ["env", "ls", "--all-projects", "--format", "toon"])
    assert result.exit_code == 0, result.output
    from toon import DecodeOptions, decode

    decoded = decode(result.stdout, DecodeOptions(indent=2, strict=True))
    assert decoded["schema_version"] == 1
    assert decoded["result"] == decoded["data"]


@pytest.mark.parametrize("mode", ["json", "toon"])
def test_resource_machine_projection_is_read_only_and_one_document(
    mode: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The real resource source may inspect a catalogue but never rewrite it."""
    from odoo_instance_sdk.storage.backup_catalog import BackupCatalog

    catalog_path = tmp_path / "backup-catalog.sqlite3"
    catalog = BackupCatalog(db_path=catalog_path)
    catalog.close()
    before = catalog_path.read_bytes()
    monkeypatch.setattr(
        "odoo_instance_sdk.commands.resource._catalog_path_provider.provider",
        lambda: catalog_path,
    )
    monkeypatch.setattr(
        "odoo_instance_sdk.commands.resource.get_data_root",
        lambda *, ensure_exists=False: tmp_path / "data",
    )
    monkeypatch.setattr(
        "odoo_instance_sdk.commands.resource.get_backups_dir",
        lambda **_kwargs: tmp_path / "backups",
    )

    result = CliRunner().invoke(cli, ["resource", "ls", "--all-projects", "--format", mode])

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert result.stdout.count("schema_version") == 1
    document = _decode_document(result.stdout, mode)
    assert document["ok"] is True  # type: ignore[index]
    assert document["result"] == document["data"]  # type: ignore[index]
    assert catalog_path.read_bytes() == before


def test_resource_rich_projections_are_bounded_and_deterministic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    empty = ResourceInventory(resources=(), findings=(), complete=True)
    monkeypatch.setattr(
        "odoo_instance_sdk.commands.resource._resource_command",
        lambda **_kwargs: _matrix_command(empty),
    )
    runner = CliRunner()

    first = runner.invoke(cli, ["resource", "ls", "--all-projects"])
    second = runner.invoke(cli, ["resource", "ls", "--all-projects"])
    doctor = runner.invoke(cli, ["resource", "doctor"])

    assert first.exit_code == second.exit_code == doctor.exit_code == 0
    assert first.output == second.output
    assert "Identity" in first.output
    assert "No resource findings." in doctor.output
    assert "\x1b[" not in first.output + doctor.output


@pytest.mark.parametrize(
    ("command", "render", "result", "headers"),
    [
        pytest.param(
            "backup.list",
            "odoo_instance_sdk.commands.backup._rich_table",
            {
                "backups": [
                    {
                        "id": "backup-1",
                        "source_base_url": "https://odoo.example",
                        "database_name": "demo",
                        "state": "available",
                        "file_present": True,
                        "recorded_bytes": 1024,
                        "catalogue_time": "2026-01-01T00:00:00+00:00",
                    }
                ],
                "next_cursor": None,
            },
            ("UUID", "Source", "Database", "State", "Bytes"),
            id="backup-list",
        ),
        pytest.param(
            "db.list",
            "odoo_instance_sdk.commands.db._list_rich",
            {
                "cluster": "127.0.0.1:5432",
                "databases": [
                    {
                        "cluster": "127.0.0.1:5432",
                        "name": "demo",
                        "logical_size_bytes": 1024,
                        "active_sessions": 2,
                        "is_default": True,
                        "origin": "unknown",
                    }
                ],
            },
            ("Database", "Size", "Sessions", "Default", "Origin"),
            id="db-list",
        ),
        pytest.param(
            "resource.list",
            "odoo_instance_sdk.commands.resource._rich_list",
            {
                "resources": [
                    {
                        "stable_identity": "file:demo",
                        "type": "backup",
                        "name": "demo.zip",
                        "ownership_confidence": "proven",
                        "measured_bytes": 1024,
                        "completeness": "complete",
                        "reclaimable": True,
                    }
                ]
            },
            ("Identity", "Type", "Name", "Measured"),
            id="resource-list",
        ),
    ],
)
def test_catalogue_rich_lists_use_single_human_table(
    command: str,
    render: str,
    result: dict[str, object],
    headers: tuple[str, ...],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """List leaves keep machine integers while Rich renders human bytes."""
    module = __import__(render.rsplit(".", 1)[0], fromlist=[render.rsplit(".", 1)[1]])
    rich_renderer = getattr(module, render.rsplit(".", 1)[1])
    rendered = rich_renderer(success_document(command=command, result=cast("Any", result)))

    assert capsys.readouterr().out == ""
    assert rendered.strip()
    assert all(header in rendered for header in headers)
    assert "1.0 KiB" in rendered
    if command == "db.list":
        assert rendered.count("Cluster: 127.0.0.1:5432") == 1
        assert "cluster=" not in rendered
    assert '"recorded_bytes"' not in rendered
    assert '"logical_size_bytes"' not in rendered
    assert '"measured_bytes"' not in rendered


def test_module_rich_list_uses_single_table() -> None:
    from odoo_instance_sdk.commands.module import _rich_module_list

    result = success_document(
        command="module.list",
        result={
            "modules": [
                {
                    "name": "sale",
                    "state": "installed",
                    "installed_version": "19.0",
                    "latest_version": None,
                }
            ]
        },
    )
    rendered = _rich_module_list(result)
    assert rendered.strip()
    assert all(header in rendered for header in ("NAME", "STATE", "VERSION"))
    assert "sale" in rendered
    assert '"modules"' not in rendered


@pytest.mark.parametrize(
    ("render", "command", "result", "labels"),
    [
        (
            "odoo_instance_sdk.commands.backup._rich_detail",
            "backup.show",
            {
                "id": "backup-1",
                "database_name": "demo",
                "state": "available",
                "recorded_bytes": 1024,
            },
            ("Backup", "Database Name", "1.0 KiB"),
        ),
        (
            "odoo_instance_sdk.commands.backup._rich_delete",
            "backup.delete",
            {"plan": {"backup_id": "backup-1", "path": "/safe/backup.zip", "state": "available"}},
            ("Delete plan:", "Backup Id", "/safe/backup.zip"),
        ),
        (
            "odoo_instance_sdk.commands.db._restore_rich",
            "db.restore",
            {"restored_database": "demo_copy", "backup": {"id": "backup-1"}},
            ("Database restore", "demo_copy", "backup-1"),
        ),
        (
            "odoo_instance_sdk.commands.resource._rich_doctor",
            "resource.doctor",
            {"findings": [{"severity": "warning", "code": "stale", "message": "inspect"}]},
            ("Severity", "warning", "stale"),
        ),
        (
            "odoo_instance_sdk.commands.module._rich_module_update",
            "module.update",
            {"modules": ["sale"], "updated": ["sale"]},
            ("Module update", "sale", "updated"),
        ),
        (
            "odoo_instance_sdk.commands.translations._rich_translation_export",
            "translations.export",
            {
                "exports": [
                    {
                        "module": "sale",
                        "requested_lang": "fr_FR",
                        "actual_filename": "sale.po",
                        "bytes_written": 1024,
                    }
                ]
            },
            ("Translation export", "fr_FR", "1.0 KiB"),
        ),
        (
            "odoo_instance_sdk.commands.pg._monitoring_rich",
            "db.init-monitoring",
            {"installed": ["pg_stat_statements"], "already_present": [], "skipped": []},
            ("PostgreSQL monitoring", "Installed", "pg_stat_statements"),
        ),
        (
            "odoo_instance_sdk.commands.pg._cluster_rich",
            "postgres.status",
            {"mode": "compose", "owned": True, "state": "healthy", "endpoint": "127.0.0.1:5432"},
            ("PostgreSQL cluster", "Endpoint", "127.0.0.1:5432"),
        ),
        (
            "odoo_instance_sdk.cli._rich_vscode_generate",
            "vscode.generate",
            {"profile": {"name": "Odoo", "program": "odoo-bin"}},
            ("VS Code launch", "Name", "Odoo"),
        ),
    ],
)
def test_bounded_rich_leaf_renderers_use_labelled_summaries(
    render: str,
    command: str,
    result: dict[str, object],
    labels: tuple[str, ...],
) -> None:
    module_name, function_name = render.rsplit(".", 1)
    renderer = getattr(__import__(module_name, fromlist=[function_name]), function_name)
    rendered = renderer(success_document(command=command, result=cast("Any", result)))

    assert rendered.strip()
    assert all(label in rendered for label in labels)
    assert '"restored_database"' not in rendered
    assert '"bytes_written"' not in rendered
    assert "=" not in rendered


def test_env_list_format_json_emits_v1_envelope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from odoo_instance_sdk.internal.checkout_inventory import build_checkout_inventory

    snapshot = Snapshot(
        schema_version=3,
        generated_at=datetime.now(UTC),
        projects=(),
        environments=(),
    )
    inventory = build_checkout_inventory(
        snapshot,
        git_collector=lambda _p, _r: GitActivity(
            default_branch="main",
            head_sha="abc",
            short_sha="abc",
            branch="main",
            ahead=0,
            behind=0,
            diff=None,
            state=GitActivityState.CLEAN,
        ),
    )
    client = MagicMock()
    client.environments.checkout_inventory.return_value = inventory
    monkeypatch.setattr(
        "odoo_instance_sdk.commands.env.checkout.OdooClient",
        lambda *_args, **_kwargs: client,
    )
    result = CliRunner().invoke(cli, ["env", "ls", "--all-projects", "--format", "json"])
    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert document["schema_version"] == 1
    assert document["result"] == document["data"]


def test_conflicting_machine_alias_is_rejected_before_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = False

    def snapshot(*_args: object, **_kwargs: object) -> Snapshot:
        nonlocal called
        called = True
        raise AssertionError("conflicting mode must fail before operation")

    monkeypatch.setattr(
        "odoo_instance_sdk.commands.env.checkout.OdooClient",
        lambda *_args, **_kwargs: pytest.fail("conflicting mode must fail before operation"),
    )
    result = CliRunner().invoke(cli, ["env", "ls", "--json", "--format", "toon"])
    assert result.exit_code == 2
    assert result.stdout == ""
    assert "No such option '--json'" in result.stderr
    assert not called


@pytest.mark.parametrize("args", [["--format", "json"], ["--format", "toon"]])
def test_machine_env_remove_requires_yes_without_prompt_or_operation(
    args: list[str], tmp_path: object
) -> None:
    env = SimpleNamespace(
        id="env-1",
        name="demo",
        state="ready",
        branch="main",
        db_mode="shared",
        http_port=8069,
        worktree_path="/worktree",
    )
    client = MagicMock()
    client.environments.get.return_value = env
    with (
        patch("odoo_instance_sdk.commands.env.list.OdooClient", return_value=client),
        patch("odoo_instance_sdk.commands.env.list.resolve_project_path", return_value=tmp_path),
        patch("odoo_instance_sdk.commands.env.list.click.confirm") as confirm,
    ):
        result = CliRunner().invoke(cli, ["env", "rm", "env-1", *args])

    assert result.exit_code == 1, result.output
    assert result.stderr == ""
    assert result.output.count("schema_version") == 1
    assert "confirmation_required" in result.output
    assert "requires --yes" in result.output
    confirm.assert_not_called()
    client.environments.remove.assert_not_called()


@pytest.mark.parametrize("args", [["--format", "json"], ["--format", "toon"]])
def test_machine_env_remove_with_yes_calls_remove_once(args: list[str], tmp_path: object) -> None:
    env = SimpleNamespace(
        id="env-1",
        name="demo",
        state="removed",
        branch="main",
        db_mode="shared",
        http_port=8069,
        worktree_path="/worktree",
    )
    client = MagicMock()
    client.environments.get.return_value = env
    client.environments.remove_command.return_value = _matrix_command(None)
    with (
        patch("odoo_instance_sdk.commands.env.list.OdooClient", return_value=client),
        patch("odoo_instance_sdk.commands.env.list.resolve_project_path", return_value=tmp_path),
        patch("odoo_instance_sdk.commands.env.list.click.confirm") as confirm,
    ):
        result = CliRunner().invoke(cli, ["env", "rm", "env-1", "--yes", *args])

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert result.output.count("schema_version") == 1
    client.environments.remove_command.assert_called_once_with(env, force_connections=False)
    client.environments.remove.assert_not_called()
    confirm.assert_not_called()


@pytest.mark.parametrize("args", [["--format", "json"], ["--format", "toon"]])
def test_machine_env_remove_with_force_connections_threads_flag(
    args: list[str], tmp_path: object
) -> None:
    env = SimpleNamespace(
        id="env-1",
        name="demo",
        state="removed",
        branch="main",
        db_mode="shared",
        http_port=8069,
        worktree_path="/worktree",
    )
    client = MagicMock()
    client.environments.get.return_value = env
    client.environments.remove_command.return_value = _matrix_command(None)
    with (
        patch("odoo_instance_sdk.commands.env.list.OdooClient", return_value=client),
        patch("odoo_instance_sdk.commands.env.list.resolve_project_path", return_value=tmp_path),
        patch("odoo_instance_sdk.commands.env.list.click.confirm") as confirm,
    ):
        result = CliRunner().invoke(
            cli, ["env", "rm", "env-1", "--yes", "--force-connections", *args]
        )

    assert result.exit_code == 0, result.output
    client.environments.remove_command.assert_called_once_with(env, force_connections=True)
    confirm.assert_not_called()


def test_rich_env_remove_retains_confirmation_prompt(tmp_path: object) -> None:
    env = SimpleNamespace(
        id="env-1",
        name="demo",
        state="ready",
        branch="main",
        db_mode="shared",
        http_port=8069,
        worktree_path="/worktree",
    )
    client = MagicMock()
    client.environments.get.return_value = env
    with (
        patch("odoo_instance_sdk.commands.env.list.OdooClient", return_value=client),
        patch("odoo_instance_sdk.commands.env.list.resolve_project_path", return_value=tmp_path),
    ):
        result = CliRunner().invoke(cli, ["env", "rm", "env-1"], input="n\n")

    assert result.exit_code == 0, result.output
    assert "Aborted." in result.output
    client.environments.remove.assert_not_called()


def test_rich_env_checkout_execution_projects_final_public_plan(tmp_path: Path) -> None:
    plan = EnvironmentCheckoutPlan(
        name="demo",
        branch="feature",
        effective_base_ref="main",
        db_mode=EnvironmentDatabaseMode.SHARED,
        source_database="comerta",
        target_database="comerta",
        python_mode=EnvironmentPythonMode.CREATE,
        provenance=BackupProvenanceComparison(
            status=BackupProvenanceStatus.MATCHED,
            expected_base_ref="main",
            recorded_branch="main",
        ),
        freshness=BackupFreshness.STALE,
        preparation_actions=(
            DatabasePreparationAction.DOWNLOAD,
            DatabasePreparationAction.RESTORE,
            DatabasePreparationAction.SWITCH_DEFAULT,
        ),
        warnings=("backup is stale and will be refreshed",),
    )
    client = MagicMock()
    client.environments.checkout_command.return_value = _matrix_command(
        _matrix_public_environment(), private_projection=plan
    )

    with (
        patch("odoo_instance_sdk.commands.env.checkout.OdooClient", return_value=client),
        patch(
            "odoo_instance_sdk.commands.env.checkout.resolve_project_path", return_value=tmp_path
        ),
    ):
        result = CliRunner().invoke(cli, ["env", "create", "PROJ-123"])

    assert result.exit_code == 0, result.output
    assert "Environment demo" in result.output
    assert "Checkout plan" in result.output
    assert (
        'provenance: {"backup_id": null, "database_name": null, "expected_base_ref": "main"'
        in result.output
    )
    assert 'freshness: "stale"' in result.output
    assert 'preparation_actions: ["download", "restore", "switch_default"]' in result.output
    assert "backup is stale and will be refreshed" in result.output
    for private_field in (
        "project",
        "options",
        "worktree_argv",
        "config_values",
        "python_selector",
    ):
        assert f"{private_field}:" not in result.output


def _build_env_checkout_command(
    callback: Callable[[RunContext[DevelopmentEnvironment]], DevelopmentEnvironment],
    *,
    executor: RecordingExecutor,
) -> tuple[Command[DevelopmentEnvironment], PreparedStep]:
    domain_plan = _matrix_checkout_plan()
    private_process = PreparedStep(
        step_id="checkout.worktree",
        argv=("git", "-C", "/project", "worktree", "add", "secret-target"),
        secret_values=("secret-target",),
        mutating=True,
    )
    private_action = PreparedAction(
        step_id="checkout.cleanup",
        action="cleanup_on_failure",
        description="Remove owned checkout artifacts if execution fails",
        mutating=True,
    )
    public_plan = ExecutionPlan(
        steps=(
            private_process.public_projection(),
            private_action.public_projection(),
        ),
        observations=(
            {
                "argv": ["git", "--version"],
                "returncode": 0,
                "read_only": True,
                "executed_during_planning": True,
            },
        ),
        warnings=("secret-target will remain redacted",),
    ).with_fingerprint(secrets=("secret-target",))
    return (
        Command.create(
            public_plan,
            callback,
            steps=(private_process, private_action),
            executor=executor,
            private_projection=domain_plan,
        ),
        private_process,
    )


def _invoke_env_checkout(
    tmp_path: Path,
    command: Command[DevelopmentEnvironment],
    *,
    dry_run: bool,
) -> tuple[Result, MagicMock]:
    client = MagicMock()
    client.environments.checkout_command.return_value = command
    args = ["env", "create", "PROJ-123"]
    if dry_run:
        args.extend(["--dry-run", "--format", "json"])

    with (
        patch("odoo_instance_sdk.commands.env.checkout.OdooClient", return_value=client),
        patch(
            "odoo_instance_sdk.commands.env.checkout.resolve_project_path", return_value=tmp_path
        ),
    ):
        result = CliRunner().invoke(cli, args)
    return result, client


def test_env_checkout_cli_dry_run_inspects_one_command_without_execution(tmp_path: Path) -> None:
    dry_effects: list[str] = []
    dry_executor = RecordingExecutor()

    def dry_callback(_context: RunContext[DevelopmentEnvironment]) -> DevelopmentEnvironment:
        dry_effects.append("run")
        return _matrix_public_environment()

    dry_command, _private_process = _build_env_checkout_command(dry_callback, executor=dry_executor)
    dry_result, client = _invoke_env_checkout(tmp_path, dry_command, dry_run=True)

    assert dry_result.exit_code == 0, dry_result.output
    dry_payload = json.loads(dry_result.stdout)["result"]
    assert dry_payload == json.loads(json.dumps(model_to_dict(dry_command.plan)))
    assert dry_payload["steps"][0]["argv"][-1] == "<redacted>"
    assert dry_payload["observations"][0]["executed_during_planning"] is True
    assert dry_payload["fingerprint"] == dry_command.plan.fingerprint
    assert dry_effects == []
    assert dry_executor.executed == []
    client.environments.checkout_command.assert_called_once()
    client.environments.checkout_with_plan.assert_not_called()


def test_env_checkout_cli_execution_uses_one_inspected_command(tmp_path: Path) -> None:
    run_executor = RecordingExecutor()
    run_effects: list[str] = []

    def run_callback_with_steps(
        context: RunContext[DevelopmentEnvironment],
    ) -> DevelopmentEnvironment:
        context.process("checkout.worktree")
        context.action("checkout.cleanup")
        run_effects.append("run")
        return _matrix_public_environment()

    run_command, private_process = _build_env_checkout_command(
        run_callback_with_steps, executor=run_executor
    )
    run_result, client = _invoke_env_checkout(tmp_path, run_command, dry_run=False)

    assert run_result.exit_code == 0, run_result.output
    assert run_effects == ["run"]
    assert run_executor.executed == [private_process]
    assert msgspec.to_builtins(run_command.plan.steps[0]) == msgspec.to_builtins(
        private_process.public_projection()
    )
    client.environments.checkout_command.assert_called_once()
    client.environments.checkout_with_plan.assert_not_called()


def test_rich_print_sanitizes_by_default_and_preserves_document_line_feeds(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rich_print("first\n\x1b[31msecond")
    safe_output = capsys.readouterr().out
    assert "\x1b" not in safe_output
    assert r"first\x0a\x1b[31msecond" in safe_output

    rich_print("first\nsecond", preserve_newlines=True)
    assert capsys.readouterr().out == "first\nsecond\n"


@pytest.mark.parametrize("command", ["checkout", "remove", "sync", "doctor"])
def test_public_human_callbacks_neutralize_terminal_controls(
    command: str,
    tmp_path: Path,
) -> None:
    c0 = "\x00"
    esc_csi = "\x1b[2J"
    c1_csi = "\x9b31m"
    delete = "\x7f"
    payload = f"{c0}{esc_csi}{c1_csi}{delete}"
    env = SimpleNamespace(
        id="env-1",
        name=f"evil-{payload}",
        state="ready",
        branch="main",
        db_mode=EnvironmentDatabaseMode.SHARED,
        http_port=8069,
        worktree_path="/worktree",
    )
    client = MagicMock()
    runner = CliRunner()

    if command == "doctor":
        report = DoctorReport(
            checks=[
                CheckResult(
                    name=f"check-{payload}",
                    status="ok",
                    detail=f"detail-{payload}",
                    environment_id=f"id-{payload}",
                    environment_name=f"name-{payload}",
                )
            ]
        )
        with (
            patch(
                "odoo_instance_sdk.cli.cli_context._ready_instance_for_doctor",
                return_value=ResolvedContext(
                    client=cast("Any", client),
                    source=ProjectConfig(
                        repository_root=tmp_path,
                        python=sys.executable,
                        odoo_bin=Path(sys.executable),
                    ),
                    instance=cast("Any", MagicMock()),
                    provenance="explicit",
                ),
            ),
            patch(
                "odoo_instance_sdk.internal.doctor.run_doctor",
                return_value=report,
            ),
        ):
            result = runner.invoke(cli, ["doctor"])
    else:
        client.environments.get.return_value = env
        if command == "checkout":
            plan = _matrix_checkout_plan(name=f"evil-{payload}")
            client.environments.checkout_command.return_value = _matrix_command(
                _matrix_public_environment(name=f"evil-{payload}"), private_projection=plan
            )
        elif command == "remove":
            client.environments.remove_command.return_value = _matrix_command(None)
        else:
            client.environments.sync_python_command.return_value = _matrix_command(env)
        with (
            patch("odoo_instance_sdk.commands.env.checkout.OdooClient", return_value=client),
            patch("odoo_instance_sdk.commands.env.list.OdooClient", return_value=client),
            patch(
                "odoo_instance_sdk.commands.env.checkout.resolve_project_path",
                return_value=tmp_path,
            ),
            patch(
                "odoo_instance_sdk.commands.env.list.resolve_project_path", return_value=tmp_path
            ),
        ):
            args = {
                "checkout": ["env", "create", "PROJ-123"],
                "remove": ["env", "rm", "env-1", "--yes"],
                "sync": ["env", "sync", "env-1"],
            }[command]
            result = runner.invoke(cli, args)

    assert result.exit_code == 0, result.output
    assert "\x00" not in result.output
    assert "\x1b" not in result.output
    assert "\x7f" not in result.output
    assert "\x9b" not in result.output
    assert r"\x00" in result.output
    assert r"\x1b[2J" in result.output
    assert r"\x9b31m" in result.output
    assert r"\x7f" in result.output
