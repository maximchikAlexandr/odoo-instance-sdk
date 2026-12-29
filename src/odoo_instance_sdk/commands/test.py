"""Click adapter for local Odoo test selection and execution."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    import click
else:
    import rich_click as click

from odoo_instance_sdk.commands import context as cli_context
from odoo_instance_sdk.commands.context import CliContext, RuntimeView, pass_cli_context
from odoo_instance_sdk.commands.output import (
    OutputMode,
    bordered_table,
    emit,
    fail,
    model_to_dict,
    output_options,
    render_rich_text,
    resolve_output_mode,
    run_or_preview,
    run_rich_bounded,
    success_document,
)

if TYPE_CHECKING:
    from odoo_instance_sdk.execution import JsonValue
    from odoo_instance_sdk.internal.proc import StepObserver
    from odoo_instance_sdk.models.command import OdooTestResult
    from odoo_instance_sdk.resources.instance import OdooInstance
from odoo_instance_sdk.exceptions import ConfigError
from odoo_instance_sdk.internal.cli_format import rich_cell
from odoo_instance_sdk.internal.test_selection import (
    _ChangedSelection,
    _ChangedSelectionError,
    _TestSelection,
    preflight_installed_modules,
    resolve_changed_selection,
    resolve_test_selection,
)
from odoo_instance_sdk.models.command import OdooTestResult, OdooTestSpec
from odoo_instance_sdk.models.config import StartConfig
from odoo_instance_sdk.models.testing import TestCommandSnapshot
from odoo_instance_sdk.resources.testing import run_odoo_tests_command


def _looks_like_file_target(target: str) -> bool:
    return "/" in target or "\\" in target or target.endswith(".py")


def _validate_options(
    target: str | None,
    *,
    changed: bool,
    base: str | None,
    dry_run: bool,
    tags: str | None,
) -> None:
    if changed and target is not None:
        raise click.UsageError("TARGET cannot be combined with --changed")
    if base is not None and not changed:
        raise click.UsageError("--base requires --changed")
    if dry_run and not changed:
        raise click.UsageError("--dry-run requires --changed")
    if tags is not None and not tags.strip():
        raise click.UsageError("--tags must not be blank")
    if target is not None and tags is not None and _looks_like_file_target(target):
        raise click.UsageError("a test-file target cannot be combined with --tags")


def _selection_dict(
    selection: _TestSelection | tuple[_TestSelection, ...] | dict[str, JsonValue],
) -> dict[str, JsonValue]:
    if isinstance(selection, dict):
        return dict(selection)
    if isinstance(selection, tuple):
        single = selection[0] if len(selection) == 1 else None
        if single is None:
            return {"kind": "module", "value": None, "module_path": None, "file_path": None}
        provenance = single.provenance
        return {
            "kind": "module",
            "value": provenance.value,
            "module_path": str(provenance.module_path),
            "file_path": str(provenance.file_path) if provenance.file_path is not None else None,
        }
    provenance = selection.provenance
    return {
        "kind": provenance.kind,
        "value": provenance.value,
        "module_path": str(provenance.module_path),
        "file_path": str(provenance.file_path) if provenance.file_path is not None else None,
    }


def _common_result(
    runtime: RuntimeView,
    *,
    selection: dict[str, JsonValue],
    modules: tuple[str, ...],
    exit_code: int,
) -> dict[str, JsonValue]:
    return {
        "owner_kind": runtime.owner_kind,
        "project_id": runtime.project_id,
        "environment_id": runtime.environment_id,
        "environment_name": runtime.environment_name,
        "worktree_root": str(runtime.root),
        "database": runtime.database,
        "http_url": runtime.http_url,
        "command_prefix": list(runtime.command_prefix),
        "selection": selection,
        "modules": list(modules),
        "exit_code": exit_code,
    }


def _changed_result(plan: _ChangedSelection, result: dict[str, JsonValue]) -> dict[str, JsonValue]:
    result.update(
        {
            "base_source": plan.base_source,
            "requested_base": plan.requested_base,
            "resolved_base": plan.resolved_base,
            "merge_base": plan.merge_base,
            "head": plan.head,
            "changed_files": list(plan.changed_files),
            "ignored_paths": list(plan.ignored_paths),
            "unmapped_paths": list(plan.unmapped_paths),
        }
    )
    return result


def project_execution_result(
    runtime: RuntimeView,
    selection: _TestSelection | tuple[_TestSelection, ...] | dict[str, JsonValue],
    spec: OdooTestSpec,
    typed: OdooTestResult,
) -> dict[str, JsonValue]:
    """Project every executed test entry point through one result shape."""
    result = _common_result(
        runtime,
        selection=_selection_dict(selection),
        modules=spec.modules,
        exit_code=typed.exit_code,
    )
    result.update(
        {
            "test_tags": spec.test_tags,
            "reload_tests": spec.reload_tests,
            "allow_empty": spec.allow_empty,
            "counts": dict(typed.counts),
            "failures": typed.failures,
            "zero_tests": typed.zero_tests,
        }
    )
    if typed.profile is not None:
        result["profile"] = model_to_dict(typed.profile)
    return result


def _emit_result(
    *,
    mode: OutputMode,
    command: str,
    result: dict[str, JsonValue],
    dry_run: bool,
    diagnostic: str | None = None,
) -> None:
    emit(
        success_document(
            command=command,
            result=result,
            dry_run=dry_run,
        ),
        mode,
        rich=lambda _document: rich_test_result(result),
        diagnostic=diagnostic,
    )


def rich_test_result(result: dict[str, JsonValue]) -> str:
    """Render the shared owner-neutral test result for Rich output."""
    selection = result.get("selection")
    selection_kind = (
        str(selection.get("kind", "unknown")) if isinstance(selection, dict) else "unknown"
    )
    modules = result.get("modules")
    module_text = ", ".join(str(item) for item in modules) if isinstance(modules, list) else "none"
    environment_id = result.get("environment_id")
    environment_name = result.get("environment_name")
    table = bordered_table("Field", "Value", title="Odoo test result")
    table.add_row("Owner", rich_cell(f"{result['owner_kind']} ({result['project_id']})"))
    table.add_row(
        "Environment",
        rich_cell(
            f"{environment_name} ({environment_id})"
            if environment_id is not None and environment_name is not None
            else "none"
        ),
    )
    table.add_row("Selection", rich_cell(selection_kind))
    table.add_row("Modules", rich_cell(module_text or "none"))
    if "test_tags" in result:
        counts = result.get("counts")
        counts = counts if isinstance(counts, dict) else {}
        table.add_row(
            "Tests",
            rich_cell(
                f"{counts.get('tests', 0)} total; "
                f"{counts.get('successful', 0)} successful; "
                f"{counts.get('failed', 0)} failed; "
                f"{counts.get('errors', 0)} errors; "
                f"{counts.get('skipped', 0)} skipped"
            ),
        )
    elif result.get("reason") == "no_addon_changes":
        table.add_row("Reason", "no_addon_changes")
    elif result.get("dry_run"):
        table.add_row("Mode", "dry-run")
    table.add_row("Exit code", rich_cell(result["exit_code"]))
    profile = result.get("profile")
    if isinstance(profile, dict):
        entries = profile.get("entries")
        summary = (
            f"{profile.get('total_duration', 0)}s; {profile.get('total_query_count', 0)} queries"
        )
        table.add_row("Native profile", rich_cell(summary))
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict):
                    table.add_row(
                        rich_cell(entry.get("test_id", "")),
                        rich_cell(
                            f"{entry.get('duration', 0)}s; {entry.get('query_count', 0)} queries"
                        ),
                    )
    return render_rich_text(table)


def _execute_selection(
    instance: OdooInstance,
    runtime: RuntimeView,
    selection: _TestSelection,
    *,
    reload_tests: bool,
    allow_empty: bool,
    tags: str | None,
    profile: bool = False,
    observer: StepObserver | None = None,
) -> tuple[dict[str, JsonValue], str | None]:
    spec = OdooTestSpec(
        modules=selection.modules,
        test_tags=selection.test_tags if tags is None else tags,
        reload_tests=reload_tests,
        allow_empty=allow_empty,
        profile=profile,
    )
    preflight_installed_modules(instance, spec.modules)
    command = run_odoo_tests_command(
        instance,
        spec,
        http_interface=runtime.http_interface,
        http_port=runtime.http_port,
    )
    if observer is None:
        typed, diagnostic = command.run()
    else:
        typed, diagnostic = command.run(observer=observer, observe_output=True)
    return project_execution_result(runtime, selection, spec, typed), diagnostic


def resolve_module_test_selection(
    worktree_path: str | Path,
    start_config: StartConfig,
    modules: tuple[str, ...],
    test_tags: str,
) -> tuple[_TestSelection, ...]:
    """Resolve legacy plural modules against the registered worktree only."""
    if not modules:
        raise ConfigError("module test requires at least one module")
    if not test_tags:
        raise ConfigError("module test requires --test-tags")
    selected = tuple(sorted(set(modules)))
    return tuple(
        resolve_test_selection(
            worktree_path,
            start_config,
            target=module,
            cwd=worktree_path,
            tags=test_tags,
        )
        for module in selected
    )


@click.command(
    "test",
    help=(
        "Select and run Odoo tests.\n\n"
        "Examples:\n"
        "  odcli test --dry-run\n"
        "  odcli test ./addons/my_module --tags /my_module --dry-run\n"
        "  odcli test sale --profile\n\n"
        "Use --dry-run to inspect selection without running tests. --changed selects "
        "changed add-ons and accepts --base for its Git baseline. "
        "--profile adds native Odoo 19 duration/query statistics without changing the ordinary result."
    ),
)
@click.argument("target", required=False)
@click.option("--tags", "tags", default=None, help="Native Odoo test tags.")
@click.option("--reload-tests", is_flag=True, default=False)
@click.option("--allow-empty", is_flag=True, default=False)
@click.option("--changed", is_flag=True, default=False, help="Select directly changed addons.")
@click.option("--base", default=None, help="Git baseline used with --changed.")
@click.option("--dry-run", is_flag=True, default=False, help="Select and report without running.")
@click.option(
    "--profile",
    is_flag=True,
    default=False,
    help="Include native per-test time and SQL query statistics.",
)
@output_options
@pass_cli_context
def test_command(  # noqa: C901
    ctx: CliContext,
    target: str | None,
    tags: str | None,
    reload_tests: bool,
    allow_empty: bool,
    changed: bool,
    base: str | None,
    dry_run: bool,
    profile: bool,
    output_format: str | None,
    json_output: bool,
) -> None:
    mode = resolve_output_mode(output_format, json_output)
    _validate_options(target, changed=changed, base=base, dry_run=dry_run, tags=tags)
    try:
        runtime_context = cli_context.ready_instance(ctx)
        runtime = runtime_context.runtime
        instance = runtime_context.instance
        start_config = runtime.start_config
        if changed:
            plan = resolve_changed_selection(
                runtime.root,
                start_config,
                base=base,
                environment_base=runtime.base_ref,
                context_kind=runtime.owner_kind,
                tags=tags,
            )
            result = _common_result(
                runtime,
                selection={"kind": "changed", "value": None},
                modules=plan.modules,
                exit_code=0,
            )
            _changed_result(plan, result)
            if plan.unmapped_paths:
                result["exit_code"] = 1
                _emit_result(mode=mode, command="test", result=result, dry_run=dry_run)
                raise click.exceptions.Exit(1)  # noqa: TRY301
            if not plan.modules:
                result["modules"] = []
                result["reason"] = "no_addon_changes"
                if dry_run:
                    result["dry_run"] = True
                _emit_result(mode=mode, command="test", result=result, dry_run=dry_run)
                raise click.exceptions.Exit(0)  # noqa: TRY301
            spec = OdooTestSpec(
                modules=plan.modules,
                test_tags=getattr(plan, "test_tags", None)
                or ",".join(f"/{module}" for module in plan.modules),
                reload_tests=reload_tests,
                allow_empty=allow_empty,
                profile=profile,
            )
            command = run_odoo_tests_command(
                instance,
                spec,
                http_interface=runtime.http_interface,
                http_port=runtime.http_port,
                selection_snapshot=TestCommandSnapshot(
                    worktree=runtime.root,
                    git_head=getattr(plan, "head", None),
                    git_base=getattr(plan, "resolved_base", None),
                    changed_files=tuple(plan.changed_files),
                    modules=tuple(plan.modules),
                    database_names=tuple(getattr(instance.config, "configured_database_names", ())),
                    database_identity=(
                        getattr(instance.config, "db_host", None),
                        getattr(instance.config, "db_port", None),
                        getattr(instance.config, "db_user", None),
                    ),
                    interface=runtime.http_interface,
                    port=runtime.http_port,
                ),
            )
            if dry_run:
                result["plan"] = model_to_dict(command.plan)
                result["dry_run"] = True
                run_or_preview(
                    lambda: command,
                    command_name="test",
                    mode=mode,
                    dry_run=True,
                    preview=lambda _command: result,
                    rich=lambda _document: rich_test_result(result),
                )
                raise click.exceptions.Exit(0)  # noqa: TRY301
            if mode is OutputMode.RICH:
                typed, diagnostic = run_rich_bounded(
                    lambda observer: command.run(observer=observer, observe_output=True)
                )
            else:
                typed, diagnostic = command.run()
            result = project_execution_result(
                runtime,
                {"kind": "changed", "value": None},
                spec,
                typed,
            )
            _changed_result(plan, result)
            _emit_result(
                mode=mode, command="test", result=result, dry_run=False, diagnostic=diagnostic
            )
            raise click.exceptions.Exit(typed.exit_code)  # noqa: TRY301

        selection = resolve_test_selection(
            runtime.root,
            start_config,
            target=target,
            cwd=Path.cwd(),
            tags=tags,
        )
        if mode is OutputMode.RICH and not dry_run:
            result, diagnostic = run_rich_bounded(
                lambda observer: _execute_selection(
                    instance,
                    runtime,
                    selection,
                    reload_tests=reload_tests,
                    allow_empty=allow_empty,
                    tags=tags,
                    profile=profile,
                    observer=observer,
                )
            )
        else:
            result, diagnostic = _execute_selection(
                instance,
                runtime,
                selection,
                reload_tests=reload_tests,
                allow_empty=allow_empty,
                tags=tags,
                profile=profile,
            )
        _emit_result(mode=mode, command="test", result=result, dry_run=False, diagnostic=diagnostic)
        raise click.exceptions.Exit(cast("int", result["exit_code"]))  # noqa: TRY301
    except (click.exceptions.Exit, SystemExit):
        raise
    except _ChangedSelectionError as exc:
        result = _common_result(
            runtime,
            selection={"kind": "changed", "value": None},
            modules=exc.plan.modules,
            exit_code=1,
        )
        _changed_result(exc.plan, result)
        _emit_result(mode=mode, command="test", result=result, dry_run=dry_run, diagnostic=str(exc))
        raise click.exceptions.Exit(1) from exc
    except Exception as exc:
        fail(mode, "test", str(exc), dry_run=dry_run)


def run_module_tests(
    instance: OdooInstance,
    selection: tuple[_TestSelection, ...],
    spec: OdooTestSpec,
    *,
    http_interface: str,
    http_port: int,
) -> tuple[OdooTestResult, str | None]:
    """Compatibility adapter for an already-resolved legacy module selection."""
    if tuple(item.modules[0] for item in selection) != spec.modules:
        raise ConfigError("module test selection does not match requested modules")
    preflight_installed_modules(instance, spec.modules)
    typed, diagnostic = run_odoo_tests_command(
        instance,
        spec,
        http_interface=http_interface,
        http_port=http_port,
    ).run()
    return typed, diagnostic


__all__ = [
    "project_execution_result",
    "resolve_module_test_selection",
    "rich_test_result",
    "run_module_tests",
    "test_command",
]
