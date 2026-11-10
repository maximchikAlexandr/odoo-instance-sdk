from __future__ import annotations

import contextlib
import os
import shutil
import stat
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

import msgspec
import psutil

from odoo_instance_sdk.exceptions import (
    InstanceConfigurationError,
    LockConflictError,
)
from odoo_instance_sdk.internal.locks import exclusive_lock, shared_lock
from odoo_instance_sdk.internal.logs.launch import ForegroundRun
from odoo_instance_sdk.internal.proc import (
    PreparedAction,
    PreparedStep,
    ProcessExecutor,
    ProcessHandle,
    ProcessResult,
    SubprocessExecutor,
    is_process_group_alive,
    terminate,
    wait_foreground,
)
from odoo_instance_sdk.internal.process_env import captured_child_environment
from odoo_instance_sdk.internal.server import (
    _write_secret_config,
    cleanup_secret_config,
)
from odoo_instance_sdk.internal.supervisor_runtime import (
    WINDOWS_MESSAGE,
    abort_launch,
    activate_program,
    finish_launch,
    follow_program,
    launch_steps,
    owned_program_name,
    production_executor,
    skip_launch,
    windows_unsupported,
)
from odoo_instance_sdk.models import CommandResult, OdooProcess, StartConfig
from odoo_instance_sdk.resources.database import DatabaseResource
from odoo_instance_sdk.resources.instance.auxiliary_restore import (
    _assert_http_port_free,
    _build_shell_script_step,
    _child_secret_values,
    _command_plan,
    _command_result,
    _http_port_observation,
    _snapshot_start_inputs,
    _validate_runtime_args,
    resolve_runtime_argv_extra,
)
from odoo_instance_sdk.resources.instance.foreground_runtime import (
    clear_foreground_runtime,
    persist_foreground_runtime,
)
from odoo_instance_sdk.resources.instance.runtime import (
    T,
    _canonical_runtime_path,
    _decode_launch_identity,
    _iter_logfile,
    _project_runtime_argv,
    _runtime_argv_mismatch_components,
    _runtime_config_arg,
    _RuntimeBinding,
    _RuntimeCatalog,
    _RuntimeIdentity,
    resolve_effective_logfile,
)

if TYPE_CHECKING:
    from odoo_instance_sdk.client import OdooClient
    from odoo_instance_sdk.config import InstanceConfig
    from odoo_instance_sdk.execution import Command
    from odoo_instance_sdk.internal.proc import PrivateJsonValue, RunContext
    from odoo_instance_sdk.models import BrowserLoginUser
    from odoo_instance_sdk.resources.git import GitResource
    from odoo_instance_sdk.resources.inspector import OdooInspector
    from odoo_instance_sdk.resources.instance import OdooInstance
    from odoo_instance_sdk.resources.module import ModuleResource
    from odoo_instance_sdk.resources.postgres import PostgresCluster


@dataclass(frozen=True, slots=True, repr=False)
class _BrowserSessionCredential:
    sid: str

    def __repr__(self) -> str:
        return "_BrowserSessionCredential(sid=<redacted>)"


class _IdentityMixin:
    if TYPE_CHECKING:
        config: InstanceConfig
        _client: OdooClient
        databases: DatabaseResource
        inspector: OdooInspector
        modules: ModuleResource
        git: GitResource
        _artifact_lock_path: Path | None
        _postgres_cluster: PostgresCluster | None
        _environment_id: str | None
        _runtime_binding: _RuntimeBinding | None

    def __post_init__(self) -> None:
        instance = cast("OdooInstance", self)
        self.databases = DatabaseResource(
            base_url=self.config.base_url,
            master_password=self.config.master_password,
            _instance=instance,
        )
        from odoo_instance_sdk.resources.git import GitResource
        from odoo_instance_sdk.resources.inspector import OdooInspector
        from odoo_instance_sdk.resources.module import ModuleResource

        self.modules = ModuleResource(instance)
        self.inspector = OdooInspector(instance)
        self.git = GitResource(instance)

    def __repr__(self) -> str:
        return f"OdooInstance(base_url={self.config.base_url!r}, databases=<DatabaseResource>)"

    def _dependency_manifest(
        self,
    ) -> tuple[tuple[PreparedStep | PreparedAction, ...], Path | None]:
        if self._postgres_cluster is None:
            return (), None
        from odoo_instance_sdk.resources.postgres import PostgresCluster

        if not isinstance(self._postgres_cluster, PostgresCluster):
            return (), None
        temporary_path: Path | None = None
        if self._postgres_cluster.mode == "compose":
            compose_file = self._postgres_cluster.compose_file
            temporary_path = compose_file.parent / f".compose-{uuid.uuid4().hex}.yaml.tmp"
        steps = self._postgres_cluster._ensure_running_steps(60.0, temporary_path=temporary_path)
        return tuple(steps), temporary_path

    def _ensure_dependencies_ready(
        self,
        context: RunContext[T] | None = None,
        *,
        dependency_steps: Sequence[PreparedStep | PreparedAction] = (),
        temporary_path: Path | None = None,
    ) -> None:
        """Dependency preflight: ensure project PostgresCluster is ready before spawn.

        Called exactly once per public spawn entrypoint. The exclusive shell
        mutator calls it after claiming the artifact lock, so its cluster
        recheck is serialized with other artifact operations. External-mode
        clusters are probed only; compose-mode clusters are started if stopped.
        Manual instances (``instance(base_url=...)`` / ``from_config()``) have
        ``_postgres_cluster is None`` and skip preflight.
        """
        if self._postgres_cluster is None:
            return
        from odoo_instance_sdk.resources.postgres import PostgresCluster

        if isinstance(self._postgres_cluster, PostgresCluster):
            step_ids = {
                step.step_id: step.step_id
                for step in dependency_steps
                if isinstance(step, PreparedStep)
            }
            self._postgres_cluster._ensure_running_impl(
                60.0,
                temporary_path=temporary_path,
                step_ids=step_ids,
            )
            if context is not None:
                self._postgres_cluster._account_optional_steps(context, dependency_steps)
            return
        self._postgres_cluster.ensure_running(timeout=60.0)

    def _executable_prefix(self) -> tuple[str, ...]:
        if self.config.command_prefix is not None:
            return self.config.command_prefix
        if self.config.deferred_runtime is not None:
            return self.config.deferred_runtime.command_prefix()
        return (self._client.config.executable,)

    def run(
        self,
        args: list[str],
        *,
        cwd: str | Path | None = None,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> CommandResult:
        return self.run_command(args, cwd=cwd, env=env, timeout=timeout).run()

    def run_command(
        self,
        args: list[str],
        *,
        cwd: str | Path | None = None,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> Command[CommandResult]:

        argv = (*self._executable_prefix(), *tuple(args))
        environment_snapshot, environment_overrides = captured_child_environment(
            env, project_environment=self.config.project_environment
        )
        child_secrets = _child_secret_values(self.config.project_environment, env)
        step = PreparedStep(
            step_id="instance.run",
            argv=argv,
            cwd=None if cwd is None else str(cwd),
            environment=environment_overrides,
            environment_snapshot=environment_snapshot,
            environment_overrides=environment_overrides,
            secret_values=child_secrets,
            timeout=timeout,
            read_only=True,
        )

        def execute(context: RunContext[CommandResult]) -> CommandResult:
            result = cast("ProcessResult", context.process(step.step_id))
            return _command_result(result, timeout, step)

        from odoo_instance_sdk.execution import Command

        return Command.create(
            _command_plan((step,)),
            execute,
            (step,),
            executor=SubprocessExecutor(),
        )

    def start(
        self,
        config: StartConfig | None = None,
        *,
        cwd: str | Path | None = None,
        env: dict[str, str] | None = None,
    ) -> OdooProcess:
        return self.start_command(config, cwd=cwd, env=env).run()

    def start_command(
        self,
        config: StartConfig | None = None,
        *,
        cwd: str | Path | None = None,
        env: dict[str, str] | None = None,
    ) -> Command[OdooProcess]:
        if config is None:
            config = self.config.start_config
            if config is None:
                raise InstanceConfigurationError(
                    "No StartConfig — pass one explicitly or create instance via from_config()"
                )
        snapshot, cli_args, secret_path, secrets = _snapshot_start_inputs(config)
        argv = (*self._executable_prefix(), *cli_args)
        resolved_cwd = cwd if cwd is not None else self.config.default_cwd
        environment_snapshot, environment_overrides = captured_child_environment(
            env, project_environment=self.config.project_environment
        )
        secrets = (*secrets, *_child_secret_values(self.config.project_environment, env))
        step = PreparedStep(
            step_id="instance.start",
            argv=argv,
            # Environment-owned starts must use the captured runtime cwd when
            # the caller does not override it.  Otherwise the child starts in
            # the caller's directory while the persisted identity records the
            # environment cwd, making a later public stop fail closed.
            cwd=None if resolved_cwd is None else str(resolved_cwd),
            environment=environment_overrides,
            environment_snapshot=environment_snapshot,
            environment_overrides=environment_overrides,
            mode="long-running",
            secret_values=secrets,
            long_running=True,
            start_new_session=True,
            inherit_stdio=True,
        )
        dependency_steps, dependency_temporary_path = self._dependency_manifest()
        prepared_steps: tuple[PreparedStep | PreparedAction, ...] = (
            *dependency_steps,
            step,
        )

        def execute(context: RunContext[OdooProcess]) -> OdooProcess:
            _assert_http_port_free(config)
            self._ensure_dependencies_ready(
                context,
                dependency_steps=dependency_steps,
                temporary_path=dependency_temporary_path,
            )
            secret_created = False
            try:
                if secret_path is not None:
                    _write_secret_config(snapshot, secret_path)
                    secret_created = True
                handle = context.spawn(step.step_id)
                proc = OdooProcess(
                    id=uuid.uuid4().hex,
                    pid=handle.pid,
                    args=list(argv),
                    started_at=time.time(),
                )
                self._client.register_process(proc, handle.process, secret_path)
            except BaseException:
                if secret_created:
                    cleanup_secret_config(secret_path)
                raise
            else:
                return proc

        from odoo_instance_sdk.execution import Command

        return Command.create(
            _command_plan(prepared_steps, secrets=secrets),
            execute,
            prepared_steps,
            executor=SubprocessExecutor(),
        )

    def run_foreground(
        self,
        config: StartConfig | None = None,
        *,
        args: Sequence[str] = (),
        cwd: str | Path | None = None,
        env: dict[str, str] | None = None,
    ) -> int:
        return self.run_foreground_command(config, args=args, cwd=cwd, env=env).run()

    def run_foreground_command(  # noqa: C901
        self,
        config: StartConfig | None = None,
        *,
        args: Sequence[str] = (),
        cwd: str | Path | None = None,
        env: dict[str, str] | None = None,
    ) -> Command[int]:
        if config is None:
            config = self.config.start_config
            if config is None:
                raise InstanceConfigurationError(
                    "No StartConfig — pass one explicitly or create instance via from_config()"
                )
        validated_args = resolve_runtime_argv_extra(self.config.default_run_args, args)
        resolved_cwd = cwd if cwd is not None else self.config.default_cwd
        snapshot, cli_args, secret_path, secrets = _snapshot_start_inputs(config)
        environment_snapshot, environment_overrides = captured_child_environment(
            env, project_environment=self.config.project_environment
        )
        secrets = (*secrets, *_child_secret_values(self.config.project_environment, env))
        executable_prefix = self._executable_prefix()
        logs = ForegroundRun.bind(cast("OdooInstance", self))
        step = PreparedStep(
            step_id="instance.foreground",
            argv=(*executable_prefix, *cli_args, *logs.argv, *validated_args),
            cwd=None if resolved_cwd is None else str(resolved_cwd),
            environment=environment_overrides,
            environment_snapshot=environment_snapshot,
            environment_overrides=environment_overrides,
            mode="foreground",
            secret_values=secrets,
            long_running=True,
            start_new_session=True,
            inherit_stdio=True,
        )
        dependency_steps, dependency_temporary_path = self._dependency_manifest()
        from odoo_instance_sdk.internal.dbprep import bootstrap

        bootstrap_plan = bootstrap.project_bootstrap_tmp_plan(cast("OdooInstance", self))
        prepared_steps: tuple[PreparedStep | PreparedAction, ...] = logs.prefix(
            *dependency_steps,
            *(bootstrap_plan.execution_steps if bootstrap_plan is not None else ()),
            step,
        )
        if (
            self._runtime_binding is not None or self._environment_id is not None
        ) and resolved_cwd is not None:
            target = str(resolved_cwd)
            prepared_steps += (
                PreparedStep(
                    step_id="instance.foreground.git.branch",
                    argv=("git", "-C", target, "rev-parse", "--abbrev-ref", "HEAD"),
                    cwd=target,
                    timeout=10.0,
                    read_only=True,
                ),
                PreparedStep(
                    step_id="instance.foreground.git.commit",
                    argv=("git", "-C", target, "rev-parse", "HEAD"),
                    cwd=target,
                    timeout=10.0,
                    read_only=True,
                ),
            )

        owned = owned_program_name(
            owner_kind=None if self._runtime_binding is None else self._runtime_binding.owner_kind,
            owner_id=None if self._runtime_binding is None else self._runtime_binding.owner_id,
            environment_id=self._environment_id,
        )
        unix_owned = owned is not None and not windows_unsupported()
        if unix_owned and owned is not None:
            prepared_steps = (*prepared_steps, *launch_steps(owned, follow=True))
        process_executor = SubprocessExecutor()

        def execute(context: RunContext[int]) -> int:  # noqa: C901
            # The planning probe is intentionally repeated at this mutation
            # boundary.  A stale preview must never turn into a spawn.
            if owned and windows_unsupported() and production_executor(process_executor):
                raise InstanceConfigurationError(WINDOWS_MESSAGE)
            if type(process_executor) is SubprocessExecutor and not unix_owned:
                _assert_http_port_free(config)
            self._ensure_dependencies_ready(
                context,
                dependency_steps=dependency_steps,
                temporary_path=dependency_temporary_path,
            )
            bootstrap.ensure_project_bootstrap_tmp(
                cast("OdooInstance", self), context, plan=bootstrap_plan
            )
            for dependency_step in dependency_steps:
                if context.planned(dependency_step.step_id) and not context.consumed(
                    dependency_step.step_id
                ):
                    context.skip(dependency_step.step_id)
            # The shared artifact lock is held only for the atomic spawn and
            # runtime-identity registration, then released before waiting so a
            # parallel ``stop`` can acquire the exclusive lock and terminate the
            # registered runtime.  On exit the same shared lock is re-acquired
            # for cleanup/revalidation.  See server-lifecycle spec and #74 item 1.
            handle: ProcessHandle | None = None
            secret_created = False
            client_detached = False
            try:
                with self._artifact_lock():
                    if secret_path is not None:
                        _write_secret_config(snapshot, secret_path)
                        secret_created = True
                    logs.open(context)
                    try:
                        if (
                            unix_owned
                            and owned is not None
                            and production_executor(process_executor)
                        ):
                            context.skip(step.step_id)
                            pid = activate_program(
                                context,
                                program=owned,
                                argv=step.argv,
                                cwd=step.cwd,
                                environment=step.environment,
                                secrets=secrets,
                                before_start=lambda: _assert_http_port_free(config),
                            )
                        else:
                            if unix_owned:
                                skip_launch(context, follow=True)
                            handle = context.spawn(step.step_id)
                            pid = handle.pid
                        if self._runtime_binding is not None or self._environment_id is not None:
                            self._persist_runtime_identity(
                                pid,
                                snapshot,
                                resolved_cwd,
                                step,
                                len(executable_prefix),
                                context=context,
                            )
                        logs.record(pid)
                        if unix_owned and production_executor(process_executor):
                            finish_launch(context)
                    except BaseException:
                        if handle is not None:
                            with contextlib.suppress(BaseException):
                                terminate(
                                    handle,
                                    process_group_id=handle.process_group_id,
                                    timeout=5.0,
                                )
                        elif unix_owned and production_executor(process_executor):
                            with contextlib.suppress(BaseException):
                                abort_launch(context)
                        raise
                # The wait must NOT hold the shared artifact lock; a parallel
                # ``stop`` reads the persisted runtime identity under the
                # exclusive lock and terminates the registered runtime.
                if unix_owned and production_executor(process_executor):
                    exit_code = follow_program(context)
                    logs.exit_code = exit_code
                    client_detached = exit_code == 130
                    return exit_code
                if handle is None:  # pragma: no cover - re-raised above
                    raise RuntimeError("foreground spawn produced no handle")
                try:
                    return logs.wait(handle)
                except BaseException:
                    with contextlib.suppress(BaseException):
                        terminate(
                            handle,
                            process_group_id=handle.process_group_id,
                            timeout=5.0,
                        )
                    raise
            finally:
                # Re-acquire the same shared artifact lock for cleanup and
                # revalidation so the identity row is not left stale.  A
                # parallel ``stop`` may momentarily hold the exclusive lock; the
                # cleanup itself is best-effort, so a transient conflict is
                # retried briefly and otherwise suppressed.
                cleanup_deadline = None if client_detached else time.monotonic() + 5.0
                while cleanup_deadline is not None:
                    try:
                        with self._artifact_lock():
                            logs.close()
                            self._clear_runtime_identity()
                            if secret_created:
                                cleanup_secret_config(secret_path)
                        break
                    except LockConflictError:
                        if time.monotonic() >= cleanup_deadline:
                            break
                        time.sleep(0.05)

        from odoo_instance_sdk.execution import Command

        return Command.create(
            _command_plan(
                prepared_steps,
                secrets=secrets,
                observations=(
                    _http_port_observation(
                        config,
                        environment_id=self._environment_id,
                        client=self._client,
                    ),
                ),
            ),
            execute,
            prepared_steps,
            executor=process_executor,
        )

    def _clear_runtime_identity(self) -> None:
        """Best-effort cleanup of the persisted runtime identity."""
        clear_foreground_runtime(cast("OdooInstance", self))

    def _persist_runtime_identity(
        self,
        root_pid: int,
        config: StartConfig,
        cwd: str | Path | None,
        step: PreparedStep,
        executable_prefix_length: int,
        context: RunContext[T] | None = None,
    ) -> None:
        persist_foreground_runtime(
            cast("OdooInstance", self),
            root_pid,
            config,
            cwd,
            step,
            executable_prefix_length,
            context,
        )

    def iter_logs(self, *, tail: int = 100, follow: bool = False) -> Iterator[str]:
        """Yield the last ``tail`` lines of the bound logfile, optionally following appends."""
        if tail < 1:
            raise InstanceConfigurationError("tail must be >= 1")
        config = self.config.start_config
        if config is None:
            raise InstanceConfigurationError(
                "No StartConfig — create instance via from_config() or from_environment()"
            )
        path = resolve_effective_logfile(config, self.config.default_cwd)
        yield from _iter_logfile(path, tail=tail, follow=follow)

    def shell(self, *, args: Sequence[str] = ()) -> int:
        return self.shell_command(args=args).run()

    def shell_command(self, *, args: Sequence[str] = ()) -> Command[int]:
        config = self.config.start_config
        if config is None:
            raise InstanceConfigurationError(
                "No StartConfig — create instance via from_config() or from_environment()"
            )
        validated_args = _validate_runtime_args(args)
        snapshot, cli_args, secret_path, secrets = _snapshot_start_inputs(config)
        full_args = (*self._executable_prefix(), "shell", *cli_args, *validated_args)
        resolved_cwd = self.config.default_cwd
        environment_snapshot, environment_overrides = captured_child_environment(
            None, project_environment=self.config.project_environment
        )
        secrets = (*secrets, *_child_secret_values(self.config.project_environment))
        step = PreparedStep(
            step_id="instance.shell",
            argv=full_args,
            cwd=None if resolved_cwd is None else str(resolved_cwd),
            environment=environment_overrides,
            environment_snapshot=environment_snapshot,
            environment_overrides=environment_overrides,
            mode="foreground",
            secret_values=secrets,
            interactive=True,
            long_running=True,
            start_new_session=True,
            inherit_stdio=True,
        )
        dependency_steps, dependency_temporary_path = self._dependency_manifest()
        prepared_steps: tuple[PreparedStep | PreparedAction, ...] = (
            *dependency_steps,
            step,
        )

        def execute(context: RunContext[int]) -> int:
            self._ensure_dependencies_ready(
                context,
                dependency_steps=dependency_steps,
                temporary_path=dependency_temporary_path,
            )
            for dependency_step in dependency_steps:
                if context.planned(dependency_step.step_id) and not context.consumed(
                    dependency_step.step_id
                ):
                    context.skip(dependency_step.step_id)
            with self._artifact_lock():
                secret_created = False
                if secret_path is not None:
                    _write_secret_config(snapshot, secret_path)
                    secret_created = True
                try:
                    handle = context.spawn(step.step_id)
                    return wait_foreground(handle)
                finally:
                    if secret_created:
                        cleanup_secret_config(secret_path)

        from odoo_instance_sdk.execution import Command

        return Command.create(
            _command_plan(prepared_steps, secrets=secrets),
            execute,
            prepared_steps,
            executor=SubprocessExecutor(),
        )

    def run_shell_script(
        self,
        source: str,
        *,
        argv: Sequence[str] = (),
        timeout: float | None = None,
        commit: bool = False,
    ) -> CommandResult:
        return self.run_shell_script_command(
            source, argv=argv, timeout=timeout, commit=commit
        ).run()

    def run_shell_script_command(
        self,
        source: str,
        *,
        argv: Sequence[str] = (),
        timeout: float | None = None,
        commit: bool = False,
    ) -> Command[CommandResult]:
        return self._shell_script_command(
            source, argv=argv, timeout=timeout, commit=commit, exclusive=False
        )

    def _shell_script_command(  # noqa: C901
        self,
        source: str,
        *,
        argv: Sequence[str] = (),
        timeout: float | None = None,
        commit: bool = False,
        exclusive: bool,
        result_converter: Callable[[CommandResult], T] | None = None,
        callback_override: Callable[[], T] | None = None,
        context_callback_override: Callable[[RunContext[T]], T] | None = None,
        preflight: Callable[[RunContext[T]], None] | None = None,
        extra_steps: Sequence[PreparedStep | PreparedAction] = (),
        additional_secret_values: Sequence[str] = (),
        post_steps_factory: (
            Callable[
                [PreparedStep, StartConfig, str | None],
                Sequence[PreparedStep | PreparedAction],
            ]
            | None
        ) = None,
        executor: ProcessExecutor | None = None,
    ) -> Command[T]:
        config = self.config.start_config
        if config is None:
            raise InstanceConfigurationError(
                "No StartConfig — create instance via from_config() or from_environment()"
            )
        step, snapshot, secret_path, secrets = _build_shell_script_step(
            config,
            executable_prefix=self._executable_prefix(),
            default_cwd=self.config.default_cwd,
            source=source,
            argv=argv,
            timeout=timeout,
            commit=commit,
            project_environment=self.config.project_environment,
        )
        if additional_secret_values:
            step = replace(
                step,
                secret_values=tuple(
                    dict.fromkeys((*step.secret_values, *additional_secret_values))
                ),
            )
        dependency_steps, dependency_temporary_path = self._dependency_manifest()
        action = PreparedAction(
            step_id="instance.shell_script.transaction",
            action="commit" if commit else "rollback",
            description="Commit or roll back the Odoo shell transaction",
            details={"commit": commit},
            read_only=not commit,
            mutating=commit,
        )

        post_steps = (
            tuple(post_steps_factory(step, snapshot, secret_path))
            if post_steps_factory is not None
            else ()
        )
        captured_steps = (*dependency_steps, *extra_steps, step, *post_steps, action)

        def execute(context: RunContext[T]) -> T:
            # Stale-plan validation is deliberately the first operation.  In
            # particular it must precede readiness, lock acquisition, and
            # secret-config creation so a preview cannot turn into a partial
            # execution when its provenance has changed.
            if preflight is not None:
                preflight(context)

            def run_inside_lock() -> T:
                secret_created = False
                if secret_path is not None:
                    _write_secret_config(snapshot, secret_path)
                    secret_created = True
                try:
                    if context_callback_override is not None:
                        context.action(action.step_id)
                        converted_result = context_callback_override(context)
                        context.complete_action(action.step_id)
                        return converted_result
                    if callback_override is not None:
                        context.action(action.step_id)
                        converted_result = callback_override()
                        context.complete_action(action.step_id)
                        return converted_result
                    context.action(action.step_id)
                    result = cast("ProcessResult", context.process(step.step_id))
                    converted = _command_result(result, timeout, step)
                    converted_result = (
                        result_converter(converted)
                        if result_converter is not None
                        else cast("T", converted)
                    )
                    context.complete_action(action.step_id)
                    return converted_result
                finally:
                    if secret_created:
                        cleanup_secret_config(secret_path)

            if exclusive:
                with self._artifact_operation(exclusive=True):
                    self._ensure_dependencies_ready(
                        context,
                        dependency_steps=dependency_steps,
                        temporary_path=dependency_temporary_path,
                    )
                    return run_inside_lock()
            self._ensure_dependencies_ready(
                context,
                dependency_steps=dependency_steps,
                temporary_path=dependency_temporary_path,
            )
            with self._artifact_lock():
                return run_inside_lock()

        from odoo_instance_sdk.execution import Command

        return Command.create(
            _command_plan(captured_steps, secrets=secrets),
            execute,
            captured_steps,
            executor=executor or SubprocessExecutor(),
        )

    def _run_shell_script_in_context(
        self,
        context: RunContext[PrivateJsonValue],
        source: str,
        *,
        argv: Sequence[str] = (),
        timeout: float | None = None,
        commit: bool = False,
    ) -> CommandResult:
        """Consume a shell step from an already-owned command ledger.

        Database preparation owns the lock and the command snapshot.  Calling
        ``run_shell_script_command().run()`` from that callback would silently
        create a second ledger, so this small adapter deliberately mirrors the
        captured step construction and consumes it on the active context.
        """
        config = self.config.start_config
        if config is None:
            raise InstanceConfigurationError(
                "No StartConfig — create instance via from_config() or from_environment()"
            )
        captured = context.prepared("instance.shell_script")
        runtime_step, snapshot, secret_path, _ = _build_shell_script_step(
            config,
            executable_prefix=self._executable_prefix(),
            default_cwd=self.config.default_cwd,
            source=source,
            argv=argv,
            timeout=timeout,
            commit=commit,
            nonce=captured.wrapper_nonce,
            secret_config_path=captured.secret_config_path,
            project_environment=self.config.project_environment,
        )
        # The active command owns the complete immutable process input.  Even
        # seemingly harmless late binding (argv, cwd, environment, stdin,
        # timeout, or mode) would turn an inspected child into a different
        # child, so reject it before the executor is reached.
        if runtime_step != captured:
            from odoo_instance_sdk.exceptions import UnplannedStepError

            raise UnplannedStepError(captured.step_id, reason="shell inputs changed after capture")
        secret_created = False
        if secret_path is not None:
            _write_secret_config(snapshot, secret_path)
            secret_created = True
        try:
            result = cast("ProcessResult", context.process_prepared(captured))
            return _command_result(result, timeout, captured)
        finally:
            if secret_created:
                cleanup_secret_config(secret_path)

    def _run_shell_script_exclusive(
        self,
        source: str,
        *,
        argv: Sequence[str] = (),
        timeout: float | None = None,
        commit: bool = False,
    ) -> CommandResult:
        """Internal mutator entrypoint; lock choice belongs to this instance only."""
        from odoo_instance_sdk.internal.proc import active_context

        context = active_context()
        if context is not None:
            return self._run_shell_script_in_context(
                context,
                source,
                argv=argv,
                timeout=timeout,
                commit=commit,
            )
        return self._shell_script_command(
            source, argv=argv, timeout=timeout, commit=commit, exclusive=True
        ).run()

    @contextlib.contextmanager
    def _artifact_lock(self) -> Iterator[None]:
        with self._artifact_operation(exclusive=False):
            yield

    @contextlib.contextmanager
    def _artifact_operation(self, *, exclusive: bool) -> Iterator[None]:
        if self._artifact_lock_path is None:
            yield
            return
        lock = exclusive_lock if exclusive else shared_lock
        with lock(self._artifact_lock_path):
            yield

    def _read_runtime_identity(self) -> _RuntimeIdentity | None:  # noqa: C901
        """Read the selected owner's persisted identity and live-process snapshot."""
        binding = self._runtime_binding
        owner_kind: Literal["environment", "project"]
        if binding is not None:
            owner_kind = binding.owner_kind
            owner_id = binding.owner_id
            project_id = binding.project_id
            environment_id = binding.owner_id if owner_kind == "environment" else None
        elif self._environment_id is not None:
            owner_kind = "environment"
            owner_id = self._environment_id
            project_id = ""
            environment_id = self._environment_id
        else:
            raise InstanceConfigurationError(
                "stop requires a project- or environment-owned runtime"
            )
        catalog = cast("_RuntimeCatalog", self._client.get_catalog())
        runtime_row = catalog.get_runtime(owner_kind, owner_id)
        if runtime_row is None:
            return None
        try:
            root_pid = int(str(runtime_row["root_pid"]))
            create_time = float(str(runtime_row["create_time"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError("runtime identity record is unreadable") from exc
        try:
            launch_identity_raw = runtime_row["launch_identity_json"]
        except (KeyError, IndexError):
            launch_identity_raw = None
        launch_identity_json = cast("str | None", launch_identity_raw)

        def vanished_identity() -> _RuntimeIdentity:
            if sys.platform != "win32" and is_process_group_alive(root_pid):
                raise RuntimeError("process group remains alive after leader exit")
            return _RuntimeIdentity(
                owner_kind=owner_kind,
                owner_id=owner_id,
                project_id=project_id,
                environment_id=environment_id,
                launch_identity_json=launch_identity_json,
                root_pid=root_pid,
                create_time=create_time,
                expected_executable="",
                expected_argv=(),
                expected_cwd="",
                expected_config_path="",
                expected_sensitive_argv_indices=(),
                expected_executable_prefix_length=0,
                live_create_time=None,
                live_executable=None,
                live_argv=None,
                live_cwd=None,
                live_config_path=None,
                process_group_id=None,
            )

        try:
            process = psutil.Process(root_pid)
        except psutil.NoSuchProcess:
            return vanished_identity()
        except (
            psutil.AccessDenied,
            psutil.ZombieProcess,
            OSError,
        ) as exc:
            raise RuntimeError("runtime identity is inaccessible") from exc

        try:
            live_create_time = float(process.create_time())
            live_executable = _canonical_runtime_path(process.exe())
            live_argv = tuple(process.cmdline())
            live_cwd = _canonical_runtime_path(process.cwd())
            process_group_id = os.getpgid(root_pid) if sys.platform != "win32" else None
        except psutil.NoSuchProcess:
            return vanished_identity()
        except (
            psutil.AccessDenied,
            psutil.ZombieProcess,
            OSError,
            TypeError,
        ) as exc:
            raise RuntimeError("runtime identity is inaccessible") from exc
        launch_identity = _decode_launch_identity(launch_identity_json)
        live_argv = _project_runtime_argv(
            tuple(process.cmdline()),
            sensitive_argv_indices=launch_identity.sensitive_argv_indices,
            executable_prefix_length=launch_identity.executable_prefix_length,
        )
        return _RuntimeIdentity(
            owner_kind=owner_kind,
            owner_id=owner_id,
            project_id=project_id,
            environment_id=environment_id,
            launch_identity_json=launch_identity_json,
            root_pid=root_pid,
            create_time=create_time,
            expected_executable=launch_identity.executable,
            expected_argv=launch_identity.argv,
            expected_cwd=launch_identity.cwd,
            expected_config_path=launch_identity.config_path,
            expected_sensitive_argv_indices=launch_identity.sensitive_argv_indices,
            expected_executable_prefix_length=launch_identity.executable_prefix_length,
            live_create_time=live_create_time,
            live_executable=live_executable,
            live_argv=live_argv,
            live_cwd=live_cwd,
            live_config_path=(
                _canonical_runtime_path(config_arg)
                if (config_arg := _runtime_config_arg(live_argv)) is not None
                else None
            ),
            process_group_id=process_group_id,
        )

    @staticmethod
    def _validate_runtime_identity(identity: _RuntimeIdentity) -> None:
        if identity.vanished:
            return
        mismatches: list[str] = []
        if identity.live_create_time != identity.create_time:
            mismatches.append("create_time")
        if identity.live_executable != identity.expected_executable:
            mismatches.append("executable")
        mismatches.extend(_runtime_argv_mismatch_components(identity))
        if identity.live_cwd != identity.expected_cwd:
            mismatches.append("cwd")
        if (
            identity.live_config_path != identity.expected_config_path
            and "argv: --config" not in mismatches
        ):
            mismatches.append("config")
        if sys.platform != "win32" and identity.process_group_id != identity.root_pid:
            mismatches.append("process_group")
        if mismatches:
            raise RuntimeError(f"runtime identity mismatch: {', '.join(mismatches)}")

    def list_browser_login_users_command(
        self, query: str = ""
    ) -> Command[tuple[BrowserLoginUser, ...]]:
        """Return a bounded list of active internal non-superuser Odoo users."""
        from odoo_instance_sdk.models import BrowserLoginUser

        if len(query) > 128:
            raise ValueError("browser login search is too long")
        source = """import json, sys
query = sys.argv[1].strip()
domain = [('active', '=', True), ('share', '=', False), ('id', '!=', SUPERUSER_ID)]
if query:
    domain = ['&', '&', '&', ('active', '=', True), ('share', '=', False), ('id', '!=', SUPERUSER_ID), '|', ('login', 'ilike', query), ('name', 'ilike', query)]
users = env['res.users'].sudo().search(domain, limit=100, order='id')
print(json.dumps([{'id': user.id, 'login': user.login, 'name': user.name} for user in users[:100]]))
"""

        def decode(result: CommandResult) -> tuple[BrowserLoginUser, ...]:
            if result.returncode != 0:
                raise RuntimeError("browser login user query failed")
            try:
                return msgspec.json.decode(result.stdout, type=tuple[BrowserLoginUser, ...])
            except (msgspec.DecodeError, msgspec.ValidationError) as exc:
                raise RuntimeError("browser login user query returned invalid data") from exc

        return self._shell_script_command(
            source,
            argv=(query,),
            timeout=30,
            commit=False,
            exclusive=False,
            result_converter=decode,
        )

    def create_browser_session_command(  # noqa: C901
        self, user_id: int
    ) -> Command[_BrowserSessionCredential]:
        """Create a supported Odoo session and keep its SID in a private file."""
        if type(user_id) is not int or user_id <= 0:
            raise ValueError("browser login user id must be positive")
        handoff_dir = Path(tempfile.gettempdir()) / f"odcli-browser-session-{uuid.uuid4().hex}"
        handoff_file = handoff_dir / "sid"
        cleanup_source = """import os, stat, sys
from odoo.http import root
path = sys.argv[1]
expected_uid = int(sys.argv[2])
try:
    directory_info = os.stat(os.path.dirname(path), follow_symlinks=False)
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    try:
        info = os.fstat(descriptor)
        if (not stat.S_ISDIR(directory_info.st_mode) or directory_info.st_mode & 0o077
                or directory_info.st_uid != os.geteuid() or not stat.S_ISREG(info.st_mode)
                or info.st_mode & 0o077 or info.st_uid != os.geteuid()):
            raise RuntimeError('unsafe handoff file')
        sid = os.read(descriptor, 512).decode('ascii')
    finally:
        os.close(descriptor)
    store = root.session_store
    if type(store).__name__ == 'FilesystemSessionStore' and sid:
        session = store.get(sid)
        if session and session.get('db') == env.cr.dbname and session.get('uid') == expected_uid:
            store.delete(session)
except Exception:
    pass
"""
        source = """import os, sys
from odoo.http import root
user = env['res.users'].sudo().browse(int(sys.argv[2])).exists()
if not user or not user.active or user.share or user.id == SUPERUSER_ID:
    raise RuntimeError('selected user is not eligible')
store = root.session_store
if type(store).__name__ != 'FilesystemSessionStore':
    raise RuntimeError('unsupported session store')
session = store.new()
try:
    session.update({
        'db': env.cr.dbname,
        'login': user.login,
        'uid': user.id,
        'context': dict(user.context_get()),
        'session_token': user._compute_session_token(session.sid),
    })
    store.save(session)
    directory = os.path.dirname(os.path.abspath(sys.argv[1]))
    os.mkdir(directory, 0o700)
    descriptor = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'w') as output:
        output.write(session.sid)
except Exception:
    store.delete(session)
    raise
finally:
    if os.path.exists(sys.argv[1]):
        os.chmod(sys.argv[1], 0o600)
"""

        def read_private_handoff() -> str | None:
            try:
                descriptor = os.open(handoff_file, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
                try:
                    directory_info = os.stat(handoff_dir, follow_symlinks=False)
                    info = os.fstat(descriptor)
                    valid_file = (
                        stat.S_ISDIR(directory_info.st_mode)
                        and not directory_info.st_mode & 0o077
                        and directory_info.st_uid == os.geteuid()
                        and stat.S_ISREG(info.st_mode)
                        and not info.st_mode & 0o077
                        and info.st_uid == os.geteuid()
                    )
                    sid = os.read(descriptor, 512).decode("ascii")
                finally:
                    os.close(descriptor)
            except (OSError, UnicodeError):
                return None
            return sid if valid_file and sid and len(sid) <= 256 else None

        def run_creation(
            context: RunContext[_BrowserSessionCredential],
        ) -> _BrowserSessionCredential:
            result = cast("ProcessResult", context.process("instance.shell_script"))
            if result.returncode != 0:
                raise RuntimeError("browser login session creation failed")
            sid = read_private_handoff()
            if sid is None:
                raise RuntimeError("browser login handoff is invalid")
            return _BrowserSessionCredential(sid)

        cleanup_step: PreparedStep | None = None

        def capture_cleanup_step(
            _create_step: PreparedStep,
            snapshot: StartConfig,
            secret_path: str | None,
        ) -> tuple[PreparedStep, ...]:
            nonlocal cleanup_step
            captured_cleanup, _, _, _ = _build_shell_script_step(
                snapshot,
                executable_prefix=self._executable_prefix(),
                default_cwd=self.config.default_cwd,
                source=cleanup_source,
                argv=(str(handoff_file), str(user_id)),
                timeout=15,
                commit=True,
                secret_config_path=secret_path,
                project_environment=self.config.project_environment,
            )
            cleanup_step = replace(
                captured_cleanup,
                step_id="instance.browser_session.cleanup",
                secret_values=tuple(
                    dict.fromkeys((*captured_cleanup.secret_values, str(handoff_file)))
                ),
            )
            return (cleanup_step,)

        def execute(context: RunContext[_BrowserSessionCredential]) -> _BrowserSessionCredential:
            try:
                credential = run_creation(context)
            except Exception as exc:
                sid = read_private_handoff()
                if cleanup_step is not None:
                    with contextlib.suppress(Exception):
                        cleanup_result = cast(
                            "ProcessResult", context.process_prepared(cleanup_step)
                        )
                        if cleanup_result.returncode != 0:
                            raise RuntimeError("browser login session cleanup failed") from None
                error_text = str(exc)
                if str(handoff_file) in error_text or (sid is not None and sid in error_text):
                    if isinstance(exc, TimeoutError):
                        raise TimeoutError("browser login session creation timed out") from None
                    raise RuntimeError("browser login session creation failed") from None
                raise
            else:
                if cleanup_step is not None:
                    context.skip(cleanup_step.step_id)
                return credential
            finally:
                shutil.rmtree(handoff_dir, ignore_errors=True)

        return self._shell_script_command(
            source,
            argv=(str(handoff_file), str(user_id)),
            timeout=30,
            commit=True,
            exclusive=True,
            context_callback_override=execute,
            additional_secret_values=(str(handoff_file),),
            post_steps_factory=capture_cleanup_step,
        )
