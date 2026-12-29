from __future__ import annotations

import contextlib
import math
import sys
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from odoo_instance_sdk.exceptions import (
    DetachedLaunchCleanupError,
    InstanceConfigurationError,
)
from odoo_instance_sdk.internal.logs.launch import (
    finish_structured_run,
    logging_argv,
    prepare_structured_run,
    structured_launch,
)
from odoo_instance_sdk.internal.proc import (
    PreparedAction,
    PreparedStep,
    ProcessHandle,
    SubprocessExecutor,
    terminate,
    terminate_pid,
)
from odoo_instance_sdk.internal.process_env import captured_child_environment
from odoo_instance_sdk.internal.server import (
    _write_secret_config,
    cleanup_secret_config,
    get_process_status,
)
from odoo_instance_sdk.internal.supervisor_runtime import (
    WINDOWS_MESSAGE,
    abort_launch,
    activate_program,
    finish_launch,
    launch_steps,
    owned_program_name,
    production_executor,
    program_installed,
    skip_launch,
    stop_program,
    stop_steps,
    supervisor_reachable,
    windows_unsupported,
)
from odoo_instance_sdk.models import (
    DetachedLaunchResult,
    OdooProcess,
    ProcessStatus,
    ReadinessResult,
    StartConfig,
    StopEnvironmentResult,
)
from odoo_instance_sdk.resources.instance.auxiliary_restore import (
    _assert_http_port_free,
    _child_secret_values,
    _command_plan,
    _http_port_observation,
    _runtime_owner,
    _snapshot_start_inputs,
    resolve_runtime_argv_extra,
)
from odoo_instance_sdk.resources.instance.runtime import (
    T,
    _ensure_logfile_writable,
    _RuntimeBinding,
    _RuntimeCatalog,
    _RuntimeIdentity,
    _verify_process_exit,
    resolve_effective_logfile,
)
from odoo_instance_sdk.resources.instance.runtime_identity import _recorded_runtime_pid

if TYPE_CHECKING:
    from odoo_instance_sdk.client import OdooClient
    from odoo_instance_sdk.config import InstanceConfig
    from odoo_instance_sdk.execution import (
        Command,
    )
    from odoo_instance_sdk.internal.proc import RunContext
    from odoo_instance_sdk.resources.instance import OdooInstance


def _owned_program(binding: _RuntimeBinding | None, environment_id: str | None) -> str | None:
    return owned_program_name(
        owner_kind=None if binding is None else binding.owner_kind,
        owner_id=None if binding is None else binding.owner_id,
        environment_id=environment_id,
    )


def _raise_if_exited(exited: bool, handle: ProcessHandle | None = None) -> None:
    if exited:
        tails = handle.drain_tails() if handle is not None else {"stdout": "", "stderr": ""}
        raise InstanceConfigurationError(
            "detached Odoo process exited immediately after spawn; "
            "check the bound logfile for the failure\n"
            f"stdout_tail={tails['stdout']!r}\n"
            f"stderr_tail={tails['stderr']!r}"
        )


class _PlanningMixin:
    if TYPE_CHECKING:
        config: InstanceConfig
        _client: OdooClient
        _environment_id: str | None
        _runtime_binding: _RuntimeBinding | None

        def _artifact_operation(self, *, exclusive: bool) -> AbstractContextManager[None]: ...
        def _artifact_lock(self) -> AbstractContextManager[None]: ...
        def _read_runtime_identity(self) -> _RuntimeIdentity | None: ...
        @staticmethod
        def _validate_runtime_identity(identity: _RuntimeIdentity) -> None: ...
        def _clear_runtime_identity(self) -> None: ...
        def _dependency_manifest(
            self,
        ) -> tuple[tuple[PreparedStep | PreparedAction, ...], Path | None]: ...
        def _ensure_dependencies_ready(
            self,
            context: RunContext[T] | None = None,
            *,
            dependency_steps: Sequence[PreparedStep | PreparedAction] = (),
            temporary_path: Path | None = None,
        ) -> None: ...
        def _executable_prefix(self) -> tuple[str, ...]: ...
        def _persist_runtime_identity(
            self,
            root_pid: int,
            config: StartConfig,
            cwd: str | Path | None,
            step: PreparedStep,
            executable_prefix_length: int,
            context: RunContext[T] | None = None,
        ) -> None: ...

    def _assert_runtime_identity_unchanged(
        self,
        planned: _RuntimeIdentity | None,
        current: _RuntimeIdentity | None,
    ) -> None:
        if planned is None or current is None:
            if planned is current:
                return
            raise RuntimeError("runtime identity changed after planning")

        owner_fields = (
            "owner_kind",
            "owner_id",
            "project_id",
            "environment_id",
            "root_pid",
            "create_time",
        )
        if any(getattr(planned, field) != getattr(current, field) for field in owner_fields):
            raise RuntimeError("runtime identity changed after planning")
        if planned.launch_identity_json != current.launch_identity_json:
            raise RuntimeError("runtime identity changed after planning")
        if planned.vanished != current.vanished:
            if planned.vanished or not current.vanished:
                raise RuntimeError("runtime identity changed after planning")
            return
        if planned.vanished:
            return

        persisted_fields = (
            "expected_executable",
            "expected_argv",
            "expected_cwd",
            "expected_config_path",
            "expected_sensitive_argv_indices",
            "expected_executable_prefix_length",
        )
        if any(getattr(planned, field) != getattr(current, field) for field in persisted_fields):
            raise RuntimeError("runtime identity changed after planning")
        live_fields = (
            "live_create_time",
            "live_executable",
            "live_argv",
            "live_cwd",
            "live_config_path",
            "process_group_id",
        )
        if any(getattr(planned, field) != getattr(current, field) for field in live_fields):
            raise RuntimeError("runtime identity changed after planning")

    def stop_runtime(self, *, timeout: float = 10.0) -> dict[str, str | None]:
        return self.stop_runtime_command(timeout=timeout).run()

    def stop_environment(self, *, timeout: float = 10.0) -> StopEnvironmentResult:
        payload = self.stop_environment_command(timeout=timeout).run()
        return StopEnvironmentResult(
            status=str(payload["status"]),
            environment_id=str(payload["environment_id"]),
        )

    def stop_environment_command(
        self, *, timeout: float = 10.0, step_prefix: str = ""
    ) -> Command[dict[str, str]]:
        if self._runtime_binding is not None and self._runtime_binding.owner_kind != "environment":
            raise InstanceConfigurationError(
                "stop_environment requires an environment-owned runtime"
            )
        return cast(
            "Command[dict[str, str]]",
            self._stop_runtime_command(
                timeout=timeout, legacy_environment=True, step_prefix=step_prefix
            ),
        )

    def stop_runtime_command(
        self, *, timeout: float = 10.0, step_prefix: str = ""
    ) -> Command[dict[str, str | None]]:
        return self._stop_runtime_command(
            timeout=timeout, legacy_environment=False, step_prefix=step_prefix
        )

    def _finish_supervised_stop(
        self,
        context: RunContext[dict[str, str | None]],
        *,
        owned: str,
        identity: _RuntimeIdentity,
        control: tuple[PreparedStep, ...],
        action_ids: tuple[str, ...],
        step_prefix: str,
        result: Callable[[str, _RuntimeIdentity | None], dict[str, str | None]],
    ) -> dict[str, str | None]:
        """Stop one saved Supervisor program and clear its runtime row."""
        if supervisor_reachable():
            outcome = stop_program(
                context,
                owned,
                expected_argv=identity.expected_argv,
                sensitive_indices=identity.expected_sensitive_argv_indices,
                executable_prefix_length=identity.expected_executable_prefix_length,
                status_step=f"{step_prefix}instance.supervisor.status",
                stop_step=f"{step_prefix}instance.supervisor.stop",
            )
        else:
            for control_step in control:
                context.skip(control_step.step_id)
            outcome = "already_stopped"
        context.skip(action_ids[2])
        context.action(action_ids[3])
        context.complete_action(action_ids[3])
        context.action(action_ids[4])
        with contextlib.suppress(OSError):
            cast("OdooInstance", self)._finish_structured_pid(
                identity.root_pid, state="stale" if outcome == "already_stopped" else "interrupted"
            )
        self._clear_runtime_identity_if_matches(identity)
        context.complete_action(action_ids[4])
        return result(outcome, identity)

    def _stop_runtime_command(  # noqa: C901
        self, *, timeout: float, legacy_environment: bool, step_prefix: str = ""
    ) -> Command[dict[str, str | None]]:
        from odoo_instance_sdk.execution import Command, ExecutionPlan

        def step_id(value: str) -> str:
            return f"{step_prefix}{value}" if step_prefix else value

        def owner_fields(identity: _RuntimeIdentity | None) -> dict[str, str | None]:
            if identity is not None:
                return {
                    "owner_kind": identity.owner_kind,
                    "owner_id": identity.owner_id,
                    "project_id": identity.project_id,
                    "environment_id": identity.environment_id,
                }
            binding = self._runtime_binding
            if binding is not None:
                return {
                    "owner_kind": binding.owner_kind,
                    "owner_id": binding.owner_id,
                    "project_id": binding.project_id,
                    "environment_id": (
                        binding.owner_id if binding.owner_kind == "environment" else None
                    ),
                }
            environment_id = self._environment_id
            return {
                "owner_kind": "environment",
                "owner_id": environment_id,
                "project_id": "",
                "environment_id": environment_id,
            }

        def result(status: str, identity: _RuntimeIdentity | None) -> dict[str, str | None]:
            fields = owner_fields(identity)
            if legacy_environment:
                return {
                    "status": status,
                    "environment_id": fields["environment_id"],
                }
            return {"status": status, **fields}

        with self._artifact_operation(exclusive=False):
            planned_identity = self._read_runtime_identity()

        action_ids = tuple(
            step_id(value)
            for value in (
                "instance.stop.runtime",
                "instance.stop.revalidate",
                "instance.stop.terminate",
                "instance.stop.verify_exit",
                "instance.stop.clear_runtime",
            )
        )
        actions = tuple(
            PreparedAction(
                step_id=step_id,
                action=step_id,
                description=step_id.replace(".", " "),
                read_only=(
                    step_id.removeprefix(step_prefix)
                    in {"instance.stop.revalidate", "instance.stop.verify_exit"}
                ),
                mutating=(
                    step_id.removeprefix(step_prefix)
                    in {"instance.stop.terminate", "instance.stop.clear_runtime"}
                ),
            )
            for step_id in action_ids
        )
        owned = _owned_program(self._runtime_binding, self._environment_id)
        supervisor_owned = (
            owned is not None and program_installed(owned) and not windows_unsupported()
        )
        control: tuple[PreparedStep, ...] = (
            stop_steps(owned, prefix=step_prefix) if supervisor_owned and owned else ()
        )
        command_steps: tuple[PreparedStep | PreparedAction, ...] = (*control, *actions)

        def execute(context: RunContext[dict[str, str | None]]) -> dict[str, str | None]:
            context.action(action_ids[0])
            try:
                with self._artifact_operation(exclusive=True):
                    context.action(action_ids[1])
                    identity = self._read_runtime_identity()
                    self._assert_runtime_identity_unchanged(planned_identity, identity)
                    context.complete_action(action_ids[1])
                    if supervisor_owned and owned is not None and identity is not None:
                        return self._finish_supervised_stop(
                            context,
                            owned=owned,
                            identity=identity,
                            control=control,
                            action_ids=action_ids,
                            step_prefix=step_prefix,
                            result=result,
                        )
                    if control:
                        for control_step in control:
                            if context.planned(control_step.step_id) and not context.consumed(
                                control_step.step_id
                            ):
                                context.skip(control_step.step_id)
                    if identity is None:
                        for step_id in action_ids[2:]:
                            context.skip(step_id)
                        return result("already_stopped", None)
                    if identity.vanished:
                        context.skip(action_ids[2])
                        context.action(action_ids[3])
                        context.complete_action(action_ids[3])
                        context.action(action_ids[4])
                        with contextlib.suppress(OSError):
                            cast("OdooInstance", self)._finish_structured_pid(
                                identity.root_pid, state="stale"
                            )
                        self._clear_runtime_identity_if_matches(identity)
                        context.complete_action(action_ids[4])
                        return result("already_stopped", identity)
                    self._validate_runtime_identity(identity)
                    context.action(action_ids[2])
                    terminate_pid(
                        identity.root_pid,
                        process_group_id=identity.process_group_id,
                        expected_create_time=identity.create_time,
                        timeout=timeout,
                    )
                    context.complete_action(action_ids[2])
                    context.action(action_ids[3])
                    _verify_process_exit(
                        identity.root_pid, expected_create_time=identity.create_time
                    )
                    context.complete_action(action_ids[3])
                    context.action(action_ids[4])
                    with contextlib.suppress(OSError):
                        cast("OdooInstance", self)._finish_structured_pid(
                            identity.root_pid, state="interrupted"
                        )
                    self._clear_runtime_identity_if_matches(identity)
                    context.complete_action(action_ids[4])
                    return result("stopped", identity)
            except BaseException as error:
                context.fail_action(action_ids[0], error)
                raise
            else:
                context.complete_action(action_ids[0])

        return Command.create(
            ExecutionPlan(
                steps=tuple(step.public_projection() for step in command_steps),
            ),
            execute,
            command_steps,
            executor=SubprocessExecutor() if control else None,
        )

    def run_detached(
        self,
        config: StartConfig | None = None,
        *,
        args: Sequence[str] = (),
        cwd: str | Path | None = None,
        env: dict[str, str] | None = None,
        wait_ready: bool = False,
        readiness_timeout: float = 60.0,
        http_port_selection: Literal["explicit", "automatic_reused", "automatic_fallback"]
        | None = None,
        http_port_fallback_reason: Literal["occupied", "unavailable"] | None = None,
    ) -> DetachedLaunchResult:
        if wait_ready or readiness_timeout != 60.0:
            if http_port_selection is None and http_port_fallback_reason is None:
                return self.run_detached_command(
                    config,
                    args=args,
                    cwd=cwd,
                    env=env,
                    wait_ready=wait_ready,
                    readiness_timeout=readiness_timeout,
                ).run()
            return self.run_detached_command(
                config,
                args=args,
                cwd=cwd,
                env=env,
                wait_ready=wait_ready,
                readiness_timeout=readiness_timeout,
                http_port_selection=http_port_selection,
                http_port_fallback_reason=http_port_fallback_reason,
            ).run()
        if http_port_selection is None and http_port_fallback_reason is None:
            return self.run_detached_command(config, args=args, cwd=cwd, env=env).run()
        return self.run_detached_command(
            config,
            args=args,
            cwd=cwd,
            env=env,
            http_port_selection=http_port_selection,
            http_port_fallback_reason=http_port_fallback_reason,
        ).run()

    def run_detached_command(  # noqa: C901
        self,
        config: StartConfig | None = None,
        *,
        args: Sequence[str] = (),
        cwd: str | Path | None = None,
        env: dict[str, str] | None = None,
        wait_ready: bool = False,
        readiness_timeout: float = 60.0,
        http_port_selection: Literal["explicit", "automatic_reused", "automatic_fallback"]
        | None = None,
        http_port_fallback_reason: Literal["occupied", "unavailable"] | None = None,
    ) -> Command[DetachedLaunchResult]:
        if not wait_ready and readiness_timeout != 60.0:
            raise InstanceConfigurationError("readiness_timeout requires wait_ready=True")
        if wait_ready and (
            not isinstance(readiness_timeout, (int, float))
            or isinstance(readiness_timeout, bool)
            or readiness_timeout <= 0
            or not math.isfinite(readiness_timeout)
        ):
            raise InstanceConfigurationError("readiness_timeout must be a finite positive number")
        if config is None:
            config = self.config.start_config
            if config is None:
                raise InstanceConfigurationError(
                    "No StartConfig — pass one explicitly or create instance via from_config()"
                )
        validated_args = resolve_runtime_argv_extra(self.config.default_run_args, args)
        resolved_cwd = cwd if cwd is not None else self.config.default_cwd
        # Resolve the effective logfile and inject ``--logfile {path}`` after
        # the protected-option check above.  An explicit non-empty ``logfile``
        # in the bound ``odoo.conf`` wins; otherwise ``odoo.log`` next to the
        # effective config is chosen.  The user's ``odoo.conf`` is never edited.
        effective_logfile = resolve_effective_logfile(
            config, Path(resolved_cwd) if resolved_cwd is not None else None
        )
        launch = structured_launch(cast("OdooInstance", self), action_id="instance.detached.runlog")
        if launch is not None:
            effective_logfile = launch.logfile
        snapshot, cli_args, secret_path, secrets = _snapshot_start_inputs(config)
        environment_snapshot, environment_overrides = captured_child_environment(
            env, project_environment=self.config.project_environment
        )
        secrets = (*secrets, *_child_secret_values(self.config.project_environment, env))
        executable_prefix = self._executable_prefix()
        step = PreparedStep(
            step_id="instance.detached",
            argv=(
                *executable_prefix,
                *cli_args,
                "--logfile",
                str(effective_logfile),
                *logging_argv(cast("OdooInstance", self)),
                *validated_args,
            ),
            cwd=None if resolved_cwd is None else str(resolved_cwd),
            environment=environment_overrides,
            environment_snapshot=environment_snapshot,
            environment_overrides=environment_overrides,
            mode="long-running",
            secret_values=secrets,
            long_running=True,
            start_new_session=True,
            # ponytail: inherit_stdio=False routes stdout/stderr to PIPE; Odoo
            # writes to the bound logfile so the pipes stay empty.  Redirect to
            # DEVNULL at the proc boundary if a non-logfile Odoo ever blocks.
            inherit_stdio=False,
        )

        dependency_steps, dependency_temporary_path = self._dependency_manifest()
        prepared_steps: tuple[PreparedStep | PreparedAction, ...] = (*dependency_steps, step)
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
        action_ids = (
            "instance.detached.assert_port",
            "instance.detached.spawn",
            "instance.detached.confirm_alive",
            "instance.detached.persist",
        ) + (("instance.detached.readiness", "instance.detached.cleanup") if wait_ready else ())
        actions = tuple(
            PreparedAction(
                step_id=step_id,
                action=step_id,
                description=step_id.replace(".", " "),
                details=(
                    {"timeout": readiness_timeout}
                    if step_id == "instance.detached.readiness"
                    else None
                ),
                read_only=step_id == "instance.detached.assert_port",
                mutating=step_id
                in {
                    "instance.detached.spawn",
                    "instance.detached.persist",
                    "instance.detached.cleanup",
                },
            )
            for step_id in action_ids
        )
        command_steps = (*prepared_steps, *actions)
        if launch is not None:
            command_steps = (
                PreparedAction(
                    step_id=launch.action_id,
                    action=launch.action_id,
                    description="Create the private Odoo run logfile",
                    details={"run_id": launch.run_id, "logfile": str(launch.logfile)},
                    mutating=True,
                ),
                *command_steps,
            )
        owned = _owned_program(self._runtime_binding, self._environment_id)
        unix_owned = owned is not None and not windows_unsupported()
        if unix_owned and owned is not None:
            command_steps = (*command_steps, *launch_steps(owned, follow=False))
        process_executor = SubprocessExecutor()
        logfile_path = str(effective_logfile)

        def execute(context: RunContext[DetachedLaunchResult]) -> DetachedLaunchResult:  # noqa: C901
            if owned and windows_unsupported() and production_executor(process_executor):
                raise InstanceConfigurationError(WINDOWS_MESSAGE)
            if type(process_executor) is SubprocessExecutor and not unix_owned:
                _assert_http_port_free(config)
            run_prepared = False
            if launch is not None:
                context.action(launch.action_id)
                prepare_structured_run(launch)
                run_prepared = True
                context.complete_action(launch.action_id)
            _ensure_logfile_writable(effective_logfile)
            context.action(action_ids[0])
            context.complete_action(action_ids[0])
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
                handle: ProcessHandle | None = None
                runtime_persisted = False
                persisted_identity: _RuntimeIdentity | None = None
                keep_secret = False
                try:
                    context.action(action_ids[1])
                    if unix_owned and owned is not None and production_executor(process_executor):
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
                            skip_launch(context, follow=False)
                        handle = context.spawn(step.step_id)
                        pid = handle.pid
                    context.complete_action(action_ids[1])
                    context.action(action_ids[2])
                    if handle is not None:
                        exited = handle.poll() is not None
                        _raise_if_exited(exited, handle)
                    context.complete_action(action_ids[2])
                    context.action(action_ids[3])
                    if self._runtime_binding is not None or self._environment_id is not None:
                        self._persist_runtime_identity(
                            pid,
                            snapshot,
                            resolved_cwd,
                            step,
                            len(executable_prefix),
                            context=context,
                        )
                        runtime_persisted = True
                        if launch is not None:
                            cast("OdooInstance", self)._record_structured_process(launch, pid)
                        if wait_ready:
                            persisted_identity = self._read_runtime_identity()
                    context.complete_action(action_ids[3])
                    if wait_ready:
                        context.action(action_ids[4])
                        try:
                            self._wait_for_detached_ready(
                                config,
                                step,
                                timeout=readiness_timeout,
                                pid=pid,
                            )
                        except BaseException as error:
                            context.fail_action(action_ids[4], error)
                            raise
                        context.complete_action(action_ids[4])
                        context.skip(action_ids[5])
                    owner_kind, owner_id = _runtime_owner(
                        self._runtime_binding, self._environment_id
                    )
                    if unix_owned and production_executor(process_executor):
                        finish_launch(context)
                        keep_secret = True
                    return DetachedLaunchResult(
                        pid=pid,
                        owner_kind=owner_kind,
                        owner_id=owner_id,
                        http_endpoint=f"http://{config.http_interface}:{config.http_port}",
                        log_path=logfile_path,
                        http_port=config.http_port,
                        http_port_selection=http_port_selection,
                        http_port_fallback_reason=http_port_fallback_reason,
                    )
                except BaseException as error:
                    if launch is not None and run_prepared:
                        with contextlib.suppress(BaseException):
                            finish_structured_run(launch, state="interrupted", exit_code=None)
                    if handle is None and unix_owned and production_executor(process_executor):
                        with contextlib.suppress(BaseException):
                            abort_launch(context)
                    if handle is not None:
                        if wait_ready:
                            owner_kind, owner_id = _runtime_owner(
                                self._runtime_binding, self._environment_id
                            )
                            with contextlib.suppress(BaseException):
                                tails = handle.drain_tails()
                                error.add_note(
                                    f"environment={owner_id if owner_kind == 'environment' else None!r} "
                                    f"database={config.db_name!r} logfile={logfile_path!r} "
                                    f"stdout_tail={tails['stdout']!r} stderr_tail={tails['stderr']!r}"
                                )
                            context.action(action_ids[5])
                            try:
                                terminate(
                                    handle,
                                    process_group_id=handle.process_group_id,
                                    timeout=5.0,
                                )
                                _verify_process_exit(handle.pid)
                                if persisted_identity is not None:
                                    self._clear_runtime_identity_if_matches(persisted_identity)
                            except BaseException as cleanup_error:
                                context.fail_action(action_ids[5], cleanup_error)
                                raise DetachedLaunchCleanupError(
                                    handle.pid,
                                    owner_kind,
                                    owner_id,
                                    str(cleanup_error),
                                ) from error
                            context.complete_action(action_ids[5])
                        elif not wait_ready:
                            with contextlib.suppress(BaseException):
                                terminate(
                                    handle,
                                    process_group_id=handle.process_group_id,
                                    timeout=5.0,
                                )
                            self._clear_runtime_identity()
                    elif not wait_ready and not runtime_persisted:
                        self._clear_runtime_identity()
                    if (
                        wait_ready
                        and context.planned(action_ids[5])
                        and not context.consumed(action_ids[5])
                    ):
                        context.skip(action_ids[5])
                    raise
                finally:
                    if secret_created and not keep_secret:
                        cleanup_secret_config(secret_path)

        from odoo_instance_sdk.execution import Command

        return Command.create(
            _command_plan(
                command_steps,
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
            command_steps,
            executor=process_executor,
        )

    def _wait_for_detached_ready(
        self,
        config: StartConfig,
        step: PreparedStep,
        *,
        timeout: float,
        pid: int,
    ) -> ReadinessResult:
        """Poll health while the exact persisted runtime lives, then prove listener ownership."""
        from odoo_instance_sdk.exceptions import ProcessExitedBeforeReady
        from odoo_instance_sdk.internal.health import poll_health

        expected_cwd = step.cwd

        def process_owned() -> bool:
            return (
                _recorded_runtime_pid(
                    cast("OdooInstance", self),
                    config,
                    require_socket_owner=False,
                    expected_argv=step.argv,
                    expected_cwd=expected_cwd,
                )
                == pid
            )

        if not process_owned():
            raise ProcessExitedBeforeReady("detached runtime identity could not be proven")
        result = poll_health(
            self.config.base_url,
            timeout=timeout,
            alive_check=process_owned,
        )
        if (
            _recorded_runtime_pid(
                cast("OdooInstance", self),
                config,
                require_socket_owner=True,
                expected_argv=step.argv,
                expected_cwd=expected_cwd,
            )
            != pid
        ):
            raise ProcessExitedBeforeReady(
                "detached runtime listener ownership could not be proven"
            )
        return result

    def _clear_runtime_identity_if_matches(self, identity: _RuntimeIdentity) -> None:
        catalog = cast("_RuntimeCatalog", self._client.get_catalog())
        cleared = catalog._clear_runtime_if_matches(
            *identity.owner,
            root_pid=identity.root_pid,
            create_time=identity.create_time,
            launch_identity_json=identity.launch_identity_json,
        )
        if not cleared:
            raise RuntimeError("runtime identity changed before clearing its row")

    def stop(self, proc: OdooProcess, *, timeout: float = 10.0) -> None:
        self.stop_command(proc, timeout=timeout).run()

    def stop_command(self, proc: OdooProcess, *, timeout: float = 10.0) -> Command[None]:
        handle = self._client.get_handle(proc.id)
        steps: list[PreparedStep | PreparedAction] = []
        if handle is not None and sys.platform == "win32":
            steps.append(
                PreparedStep(
                    step_id="instance.stop.taskkill",
                    argv=("taskkill", "/T", "/PID", str(proc.pid), "/F"),
                    timeout=timeout,
                    mode="captured",
                    mutating=True,
                )
            )
        elif handle is not None:
            steps.append(
                PreparedAction(
                    step_id="instance.stop.signal",
                    action="terminate_process_group",
                    description="Terminate the owned POSIX process group",
                    details={"pid": proc.pid, "timeout": timeout},
                    mutating=True,
                )
            )
        if handle is not None:
            steps.append(
                PreparedAction(
                    step_id="instance.stop.cleanup",
                    action="cleanup_secret_config",
                    description="Remove the private process configuration",
                    mutating=True,
                )
            )
        frozen_steps = tuple(steps)

        def execute(context: RunContext[None]) -> None:
            owned, secret_config = self._client.unregister_process(proc.id)
            if owned is None:
                return
            if sys.platform == "win32":
                context.process("instance.stop.taskkill")
            else:
                context.action("instance.stop.signal")
                try:
                    terminate(
                        ProcessHandle(
                            process=owned,
                            argv=(),
                            process_group_id=owned.pid,
                            session_id=owned.pid,
                            inherited_stdio=False,
                        ),
                        process_group_id=owned.pid,
                        timeout=timeout,
                    )
                finally:
                    context.action("instance.stop.cleanup")
                    cleanup_secret_config(secret_config)
                return
            context.action("instance.stop.cleanup")
            cleanup_secret_config(secret_config)

        from odoo_instance_sdk.execution import Command

        return Command.create(
            _command_plan(frozen_steps),
            execute,
            frozen_steps,
            executor=SubprocessExecutor(),
        )

    def status(self, proc: OdooProcess) -> ProcessStatus:
        self._client.get_process(proc.id)
        return get_process_status(self._client.get_handle(proc.id))

    def wait_ready(
        self,
        proc: OdooProcess,
        *,
        timeout: float = 60.0,
        version_info: bool = False,
        database_manager: bool = False,
    ) -> ReadinessResult:
        self._client.get_process(proc.id)
        from odoo_instance_sdk.internal.health import poll_health

        def alive_check() -> bool:
            handle = self._client.get_handle(proc.id)
            return handle is not None and handle.poll() is None

        return poll_health(
            self.config.base_url,
            timeout=timeout,
            alive_check=alive_check,
            version_info=version_info,
            database_manager=database_manager,
        )
