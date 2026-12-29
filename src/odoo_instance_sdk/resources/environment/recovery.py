"""Inspectable in-place recovery of restored, caller-owned COPY environments."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, cast

from odoo_instance_sdk.exceptions import ConfigError
from odoo_instance_sdk.internal.applied_settings import encode_applied_settings
from odoo_instance_sdk.internal.locks import (
    environment_lock_path,
    exclusive_lock,
    provisioning_lock_path,
)
from odoo_instance_sdk.internal.odoo_config import parse_odoo_config
from odoo_instance_sdk.internal.pg.adopted_drop import validate_adopted_copy_claim
from odoo_instance_sdk.internal.pg.builder import build_psql_specification
from odoo_instance_sdk.internal.pg.drop_types import (
    AdoptedCopyDatabaseClaim,
    catalog_database_in_use,
)
from odoo_instance_sdk.internal.proc import (
    PreparedAction,
    PreparedStep,
    SubprocessExecutor,
    prepared_command,
)
from odoo_instance_sdk.models import EnvironmentCodeOwnership
from odoo_instance_sdk.models.backup import (
    DevelopmentEnvironment,
    EnvironmentDatabaseMode,
    EnvironmentState,
)
from odoo_instance_sdk.project import ProjectConfig
from odoo_instance_sdk.resources.environment.checkout_artifacts import _has_symlink_component
from odoo_instance_sdk.resources.environment.checkout_filestore import verify_copy_filestore
from odoo_instance_sdk.resources.environment.failed_copy_recovery import (
    validate_copy_journal_ownership,
)
from odoo_instance_sdk.resources.environment.neutralize13 import neutralization_sql
from odoo_instance_sdk.resources.postgres import PostgresCluster

if TYPE_CHECKING:
    from odoo_instance_sdk.client import OdooClient
    from odoo_instance_sdk.execution import Command, JsonValue
    from odoo_instance_sdk.internal.proc import ProcessExecutor, ProcessResult, RunContext


def _text(result: ProcessResult) -> str:
    if result.returncode:
        raise ConfigError("COPY recovery subprocess failed; lifecycle remains unchanged")
    return result.stdout.decode() if isinstance(result.stdout, bytes) else str(result.stdout or "")


def _validate_recovery_environment(env: DevelopmentEnvironment, project: ProjectConfig) -> None:
    if (
        env.code_ownership is not EnvironmentCodeOwnership.CALLER_OWNED
        or env.db_mode is not EnvironmentDatabaseMode.COPY
        or env.state
        not in {EnvironmentState.FAILED, EnvironmentState.CLEANUP_FAILED, EnvironmentState.READY}
        or not env.target_db_name
        or env.target_db_name in {env.source_db_name, project.default_source_database}
        or not env.backup_id
        or not env.adoption_input_fingerprint
        or Path(env.repository_root).resolve() != project.repository_root.resolve()
    ):
        raise ConfigError("recovery requires an isolated, restored caller-owned COPY")


class _RecoveryMixin:
    if TYPE_CHECKING:
        _client: OdooClient

        def get(self, selector: str) -> DevelopmentEnvironment: ...

    def recover_command(  # noqa: C901 -- immutable snapshot and locked recovery share one operation
        self,
        selector: str,
        *,
        project: Path,
        expected_commit: str,
        neutralization_profile: str = "odoo13",
        allowed_missing: frozenset[str] = frozenset(),
        executor: ProcessExecutor | None = None,
    ) -> Command[dict[str, JsonValue]]:
        """Recover an existing COPY without restoring, deleting, or starting Odoo.

        Missing files are tolerated only when individually authorized in the
        immutable project-scoped manifest. Unsafe paths are always rejected.
        """
        from odoo_instance_sdk.execution import Command, ExecutionPlan

        if not re.fullmatch(r"[0-9a-f]{40}", expected_commit):
            raise ConfigError("recovery requires an exact expected commit")
        if len(allowed_missing) > 100000 or any(
            not re.fullmatch(r"[0-9a-f]{2}/[0-9a-f]{40}", p) for p in allowed_missing
        ):
            raise ConfigError("invalid allowed-missing attachment manifest")
        env = self.get(selector)
        project_cfg = ProjectConfig.load(project.resolve())
        _validate_recovery_environment(env, project_cfg)
        cfg_path = Path(env.generated_config_path)
        cfg = parse_odoo_config(cfg_path)
        db = env.target_db_name
        assert db is not None
        if cfg.get("db_name") != db:
            raise ConfigError("COPY configuration database changed")
        if cfg.get("smtp_server", "localhost") not in {"localhost", "127.0.0.1", "::1"}:
            raise ConfigError("COPY has an external SMTP fallback; neutralize config first")
        data_dir = Path(cfg.get("data_dir") or "")
        if not data_dir.is_absolute() or data_dir != Path(env.worktree_path) / ".odcli/filestore":
            raise ConfigError("COPY data_dir is not bound to the adopted checkout")
        cluster = PostgresCluster.from_project(project.resolve())
        catalog = self._client.get_catalog()
        row = catalog.get_environment(str(env.id))
        if row is None:
            raise ConfigError("COPY registration disappeared")
        if row["recovery_json"]:
            raise ConfigError("COPY has unresolved replacement rollback artifacts")
        captured_row = dict(row)
        journal = catalog.get_copy_journal(str(env.id))
        if journal is None or journal["stage"] not in {"restore_pending", "restored"}:
            raise ConfigError("COPY recovery requires retained restore evidence")
        captured_journal = dict(journal)
        binding = catalog._latest_restore_binding(
            cfg.get("db_host"), int(cfg.get("db_port") or 5432), db
        )
        if (
            binding is None
            or binding["backup_id"] != str(env.backup_id)
            or binding["state"] != "complete"
            or not binding["database_oid"]
        ):
            raise ConfigError("COPY has no matching restored database identity")
        captured_binding = dict(binding)
        oid = int(binding["database_oid"])
        script = neutralization_sql(db, oid, neutralization_profile)
        config_values = dict(cfg)  # Private equality check, never included in a fingerprint.

        def validate() -> None:
            current = catalog.get_environment(str(env.id))
            current_journal = catalog.get_copy_journal(str(env.id))
            current_binding = catalog._latest_restore_binding(
                cfg.get("db_host"), int(cfg.get("db_port") or 5432), db
            )
            if (
                current is None
                or dict(current) != captured_row
                or current_journal is None
                or dict(current_journal) != captured_journal
                or current_binding is None
                or dict(current_binding) != captured_binding
                or parse_odoo_config(cfg_path) != config_values
            ):
                raise ConfigError("COPY recovery snapshot changed; rebuild the command")
            if catalog.get_environment_runtime(str(env.id)) is not None or catalog_database_in_use(
                catalog, db, allow_environment_id=str(env.id)
            ):
                raise ConfigError("COPY has a recorded runtime or another consumer")
            if any(_has_symlink_component(p) for p in (cfg_path, data_dir)):
                raise ConfigError("COPY config or filestore path is unsafe")
            artifact = Path(env.artifact_root or "")
            from odoo_instance_sdk.internal import paths
            from odoo_instance_sdk.internal.repo_key import repo_key

            if (
                cfg_path != artifact / "odoo.conf"
                or artifact
                != paths.get_environments_root()
                / repo_key(Path(env.repository_root), Path(env.git_common_dir))
                / str(env.id)
            ):
                raise ConfigError("COPY artifacts are not environment-owned")
            instance = self._client.instance.from_config(cfg_path)
            validate_copy_journal_ownership(env, current_journal, instance)
            validate_adopted_copy_claim(
                catalog,
                instance,
                cluster,
                db,
                AdoptedCopyDatabaseClaim(
                    environment_id=str(env.id),
                    database=db,
                    endpoint_host=cfg.get("db_host") or "127.0.0.1",
                    endpoint_port=int(cfg.get("db_port") or 5432),
                    project_id=env.project_id or "",
                    checkout_repository_root=env.checkout_repository_root or "",
                    checkout_git_common_dir=env.checkout_git_common_dir or "",
                    adoption_input_fingerprint=env.adoption_input_fingerprint or "",
                ),
            )
            claim = cluster._cluster_claim() if cluster.owned else None
            if cluster.owned and (claim is None or str(claim.cluster_id) != binding["cluster_id"]):
                raise ConfigError("COPY restore cluster ownership changed")

        steps: list[PreparedStep | PreparedAction] = [
            PreparedAction(
                step_id="environment.recover",
                description="Validate ownership and recover existing COPY without DROP",
                details={
                    "environment_id": str(env.id),
                    "database": db,
                    "expected_commit": expected_commit,
                    "neutralization_profile": neutralization_profile,
                    "allowed_missing": tuple(sorted(allowed_missing)),
                },
                mutating=True,
            )
        ]
        worktree = env.worktree_path
        for name, args in (
            ("head", ("rev-parse", "HEAD")),
            ("branch", ("branch", "--show-current")),
            ("status", ("status", "--porcelain")),
            ("common", ("rev-parse", "--git-common-dir")),
            (
                "lineage",
                (
                    "merge-base",
                    "--is-ancestor",
                    env.checkout_commit_sha or env.base_ref,
                    expected_commit,
                ),
            ),
        ):
            steps.append(
                PreparedStep(
                    step_id=f"recover.git.{name}",
                    argv=("git", "-C", worktree, *args),
                    timeout=30,
                    read_only=True,
                )
            )

        def psql(name: str, query: str, *, mutating: bool = False) -> PreparedStep:
            return build_psql_specification(
                step_id=f"recover.{name}",
                host=cfg.get("db_host"),
                port=int(cfg.get("db_port") or 5432),
                user=cfg.get("db_user"),
                password=cfg.get("db_password"),
                database=db,
                stdin=query.encode(),
                _trusted_args=("-q", "-t", "-A", "-v", "ON_ERROR_STOP=1"),
                timeout=60,
                max_output_bytes=10000000,
                _read_only=not mutating,
                _mutating=mutating,
            ).prepared_step

        steps.extend(
            (
                psql("identity", "SELECT oid FROM pg_database WHERE datname=current_database();"),
                psql(
                    "attachments",
                    "SELECT DISTINCT encode(convert_to(store_fname,'UTF8'),'hex') FROM ir_attachment WHERE store_fname IS NOT NULL AND store_fname<>'' ORDER BY 1 LIMIT 100001;",
                ),
                psql("neutralize", script, mutating=True),
                psql(
                    "verify",
                    "SELECT value FROM ir_config_parameter WHERE key='database.is_neutralized'; SELECT count(*) FROM ir_cron WHERE active; SELECT count(*) FROM ir_mail_server WHERE active;",
                ),
                PreparedAction(
                    step_id="recover.finalize",
                    description="Publish validated COPY recovery evidence and lifecycle",
                    mutating=True,
                ),
            )
        )

        def run(context: RunContext[dict[str, JsonValue]]) -> dict[str, JsonValue]:
            with (
                exclusive_lock(provisioning_lock_path()),
                exclusive_lock(environment_lock_path(str(env.id))),
            ):
                context.action("environment.recover")
                validate()

                def process(name: str) -> ProcessResult:
                    return cast("ProcessResult", context.process(name))

                if (
                    _text(process("recover.git.head")).strip() != expected_commit
                    or _text(process("recover.git.branch")).strip() != env.branch
                    or _text(process("recover.git.status")).strip()
                ):
                    raise ConfigError("adopted checkout branch, commit or cleanliness changed")
                common = Path(_text(process("recover.git.common")).strip())
                if not common.is_absolute():
                    common = Path(worktree) / common
                if common.resolve() != Path(env.git_common_dir).resolve():
                    raise ConfigError("adopted Git common directory changed")
                _text(process("recover.git.lineage"))
                if _text(process("recover.identity")).strip() != str(oid):
                    raise ConfigError("restored COPY database OID changed")
                attachments = process("recover.attachments")
                raw = _text(attachments)
                if len(raw.splitlines()) > 100000:
                    raise ConfigError("attachment reference safety limit exceeded")
                missing = verify_copy_filestore(
                    attachments, data_dir, db, allowed_missing=allowed_missing
                )
                validate()
                _text(process("recover.neutralize"))
                if _text(process("recover.verify")).split() != ["true", "0", "0"]:
                    raise ConfigError("COPY neutralization verification failed")
                validate()
                context.action("recover.finalize")
                result: dict[str, JsonValue] = {
                    "environment_id": str(env.id),
                    "database": db,
                    "commit_sha": expected_commit,
                    "neutralized": True,
                    "neutralization_profile": neutralization_profile,
                    "missing_attachment_paths": list(missing),
                    "missing_attachment_count": len(missing),
                    "attachment_reference_count": len(raw.splitlines()),
                    "runtime_started": False,
                    "state": "ready",
                }
                applied = encode_applied_settings(
                    python={
                        "path": env.python_environment_path,
                        "owned": env.python_environment_owned,
                    },
                    managed_config={
                        k: cfg[k] for k in ("db_name", "data_dir", "http_port") if k in cfg
                    },
                    addons=tuple(
                        x.strip() for x in cfg.get("addons_path", "").split(",") if x.strip()
                    ),
                    git={"ticket": env.branch, "branch": env.branch, "base": expected_commit},
                )
                catalog._finalize_environment_recovery(
                    str(env.id), applied, json.dumps(result), expected_state=env.state.value
                )
                context.complete_action("recover.finalize")
                context.complete_action("environment.recover")
                return result

        frozen = tuple(steps)
        plan = ExecutionPlan(steps=tuple(s.public_projection() for s in frozen)).with_fingerprint()
        return Command.from_prepared(
            plan, prepared_command(run, frozen, executor=executor or SubprocessExecutor())
        )

    def recover(
        self,
        selector: str,
        *,
        project: Path,
        expected_commit: str,
        neutralization_profile: str = "odoo13",
        allowed_missing: frozenset[str] = frozenset(),
    ) -> dict[str, JsonValue]:
        """Execute the same immutable command exposed by recover_command."""
        return self.recover_command(
            selector,
            project=project,
            expected_commit=expected_commit,
            neutralization_profile=neutralization_profile,
            allowed_missing=allowed_missing,
        ).run()
