from __future__ import annotations

import importlib
import importlib.metadata
import inspect
import json
import shlex
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import ANY, MagicMock, patch

import click
import pytest
import rich_click
from click.testing import CliRunner, Result

from odoo_instance_sdk import OdooClient
from odoo_instance_sdk.cli import cli
from odoo_instance_sdk.commands.context import CliContext, ResolvedContext, RuntimeSource
from odoo_instance_sdk.commands.output import OutputMode, build_envelope
from odoo_instance_sdk.execution import Command, ExecutionPlan, ProcessStep
from odoo_instance_sdk.internal.context import resolve_environment, resolve_project
from odoo_instance_sdk.internal.database_preparation import DatabasePreparationCoordinator
from odoo_instance_sdk.internal.proc import PreparedStep, RecordingExecutor, RunContext
from odoo_instance_sdk.models import CheckoutInventory
from odoo_instance_sdk.project import ProjectConfig
from odoo_instance_sdk.resources.backup import BackupResource
from odoo_instance_sdk.resources.database import DatabaseResource
from odoo_instance_sdk.resources.environment import EnvironmentResource
from odoo_instance_sdk.resources.instance import OdooInstance
from odoo_instance_sdk.resources.monitor import EnvironmentMonitor
from odoo_instance_sdk.resources.postgres import PostgresCluster
from odoo_instance_sdk.storage.backup_catalog import BackupCatalog
from tests.unit.test_cli_output_modes import PUBLIC_LEAF_CASES

ROOT_HELP_DESCRIPTIONS = (
    "Prepare and reset project databases.",
    "Verify Python and add-on dependencies.",
    "Diagnose project, runtime, and PostgreSQL.",
    "Inspect retained local resources and findings.",
    "Manage isolated development environments.",
    "Evaluate a Python expression in Odoo.",
    "Execute a Python script in Odoo.",
    "Create or update the project manifest.",
    "Read or follow retained Odoo logs.",
    "Discover, test, and upgrade Odoo modules.",
    "Start the observability monitor (FastAPI + React UI).",
    "Inspect and manage project PostgreSQL.",
    "Start resolved Odoo in the foreground or detached.",
    "Open an interactive Odoo shell.",
    "Select and run Odoo tests.",
    "Export Odoo module translations.",
    "Generate VS Code launch configuration.",
    "Debug a local Odoo process.",
    "Generate and safely synchronize Odoo Git workflows.",
)


def _command(path: tuple[str, ...]) -> click.Command:
    command: click.Command = cli
    for name in path:
        assert isinstance(command, click.Group)
        command = command.commands[name]
    return command


def _option_names(command: click.Command) -> set[str]:
    return {option for param in command.params for option in param.opts}


def _passthrough_instance(
    instance: object,
    args: list[str],
    *,
    input_text: str = "",
) -> Result:
    project = ProjectConfig(repository_root=Path("/tmp/odcli-passthrough"), python="python3")
    with patch(
        "odoo_instance_sdk.cli.cli_context.ready_instance",
        return_value=_resolved_context(MagicMock(), project, instance),
    ):
        return CliRunner().invoke(cli, args, input=input_text)


def _resolved_context(client: object, source: object, instance: object) -> ResolvedContext:
    return ResolvedContext(
        client=cast("OdooClient", client),
        source=cast("RuntimeSource", source),
        instance=cast("OdooInstance", instance),
        provenance="explicit",
    )


def _stub_command(callback: Callable[[], int]) -> Command[int]:
    """Build a valid command-contract double for native passthrough tests."""
    return Command.create(ExecutionPlan(), lambda _context: callback(), ())


def _captured_raw_command(
    leaf: str,
) -> tuple[Command[int], RecordingExecutor, list[str], MagicMock]:
    executor = RecordingExecutor()
    effects: list[str] = []
    prepared = PreparedStep(
        step_id=f"instance.{leaf}",
        argv=("odoo", "--stop-after-init"),
        mutating=False,
    )

    def callback(_context: RunContext[int]) -> int:
        effects.append("run")
        return 0

    command = Command.create(
        ExecutionPlan(
            steps=(
                ProcessStep(
                    step_id=f"instance.{leaf}",
                    argv=prepared.argv,
                    display="odoo --stop-after-init",
                    executable="odoo",
                ),
            )
        ),
        callback,
        (prepared,),
        executor=executor,
    )
    instance = MagicMock()
    if leaf == "run":
        instance.run_foreground_command.return_value = command
    else:
        instance.shell_command.return_value = command
    return command, executor, effects, instance


def test_cli_import_and_console_script_surface_are_stable() -> None:
    module = importlib.import_module("odoo_instance_sdk.cli")
    assert module.cli is cli
    assert cli.name == "cli"

    entrypoints = importlib.metadata.entry_points(group="console_scripts")
    odcli = next(entry for entry in entrypoints if entry.name == "odcli")
    assert odcli.value == "odoo_instance_sdk.cli:cli"
    assert odcli.load() is cli


def test_typed_cli_seam_and_reusable_resolvers_have_no_click_context_parameter() -> None:
    assert CliContext.__slots__ == ("project", "env")
    assert set(OutputMode) == {OutputMode.RICH, OutputMode.JSON, OutputMode.TOON}
    assert "click.Context" not in str(inspect.signature(resolve_project))
    assert "click.Context" not in str(inspect.signature(resolve_environment))
    envelope = build_envelope(
        ok=True,
        command="characterization",
        result={"value": 1},
    )
    assert envelope["result"] == envelope["data"] == {"value": 1}
    assert json.dumps(envelope, indent=2) == (
        '{\n  "schema_version": 1,\n  "ok": true,\n  "command": "characterization",\n'
        '  "context": {},\n  "provenance": {},\n  "dry_run": false,\n'
        '  "warnings": [],\n  "result": {\n    "value": 1\n  },\n'
        '  "data": {\n    "value": 1\n  }\n}'
    )


def test_cli_tree_help_and_root_selectors_are_stable() -> None:
    result = CliRunner().invoke(cli, ["--help"])

    assert result.exit_code == 0
    assert {param.name for param in cli.params} == {"project", "env_selector", "version"}
    assert set(cli.list_commands(click.Context(cli))) == {
        "init",
        "prepare-venv",
        "scaffold",
        "config",
        "env",
        "backup",
        "bug-report",
        "db",
        "run",
        "logs",
        "shell",
        "doctor",
        "remote",
        "stop",
        "publish",
        "unpublish",
        "update",
        "eval",
        "exec",
        "test",
        "module",
        "git",
        "translations",
        "deps",
        "vscode",
        "debug",
        "postgres",
        "psql",
        "mail",
        "monitor",
        "resource",
        "ps",
        "remove",
        "inspect",
    }
    assert "--project" in result.output
    assert "--env" in result.output


def test_rich_click_help_covers_root_nested_and_typed_leaf() -> None:
    runner = CliRunner()
    root_help = runner.invoke(cli, ["--help"]).output
    assert "\x1b[" not in root_help
    assert "Manage local Odoo projects, environments, databases, and tooling." in root_help
    assert all(description in root_help for description in ROOT_HELP_DESCRIPTIONS)
    nested_help = runner.invoke(cli, ["module", "--help"]).output
    assert "Discover, test, and upgrade Odoo modules." in nested_help
    assert all(leaf in nested_help for leaf in ("list", "test", "update"))
    typed_help = runner.invoke(cli, ["module", "test", "--help"]).output
    assert "Run tests for selected Odoo modules." in typed_help
    assert "--test-tags" in typed_help
    assert "TEXT" in typed_help
    assert "[required]" in typed_help
    assert "--format" in typed_help
    assert "[rich|json|toon]" in typed_help
    assert "--json" not in typed_help


def test_rich_click_help_uses_bounded_panels_without_ansi_when_redirected() -> None:
    result = CliRunner().invoke(cli, ["--help"], color=True)

    assert result.exit_code == 0
    assert "╭" in result.output
    assert "Project" in result.output
    assert "Runtime" in result.output
    assert "Data" in result.output
    assert "Development" in result.output
    assert "Options" in result.output
    assert "\x1b[" not in result.output


def test_rich_click_run_help_documents_delimiter_passthrough() -> None:
    result = CliRunner().invoke(cli, ["run", "--help"])

    assert result.exit_code == 0
    assert "Usage: cli run [OPTIONS] [ODOO_ARGS]..." in result.output
    assert "Native Odoo arguments must follow a literal `--` delimiter." in result.output


def _registered_command_paths(
    command: click.Command = cli, parent: tuple[str, ...] = ()
) -> tuple[tuple[str, ...], ...]:
    if not isinstance(command, click.Group):
        return ()
    return tuple(
        path
        for name, child in command.commands.items()
        for path in ((*parent, name), *_registered_command_paths(child, (*parent, name)))
    )


SHORT_HELP_PATHS = ((), *_registered_command_paths())


@pytest.mark.parametrize("path", SHORT_HELP_PATHS, ids=lambda path: ".".join(path) or "root")
def test_short_help_covers_the_command_tree_without_runtime_resolution(
    path: tuple[str, ...],
) -> None:
    with patch(
        "odoo_instance_sdk.cli.cli_context.ready_instance",
        side_effect=AssertionError("help must not resolve a runtime"),
    ):
        result = CliRunner().invoke(cli, [*path, "-h"])

    assert result.exit_code == 0, (path, result.output)
    assert "Usage:" in result.output


@pytest.mark.parametrize(
    ("path", "argv", "parameter", "expected"),
    [
        pytest.param(("run",), ("--", "-h"), "odoo_args", ("-h",), id="run"),
        pytest.param(("exec",), ("-", "--", "-h"), "script_args", ("-h",), id="exec-stdin"),
    ],
)
def test_short_help_passthrough_is_preserved(
    path: tuple[str, ...],
    argv: tuple[str, ...],
    parameter: str,
    expected: tuple[str, ...],
) -> None:
    with (
        cli.make_context("odcli", [], resilient_parsing=True) as parent,
        _command(path).make_context(path[0], list(argv), parent=parent) as context,
    ):
        assert context.params[parameter] == expected


@pytest.mark.parametrize(
    ("path", "examples", "required_help"),
    (
        (
            ("init",),
            (("--dry-run",), ("--venv", ".venv", "--dry-run")),
            ("prepare-venv", "optional"),
        ),
        (
            ("env", "create"),
            (
                ("PROJ-123", "--dry-run"),
                ("PROJ-123", "--create-venv", "--dry-run"),
            ),
            ("optional", "owned"),
        ),
        (("env", "show"), ((), ("PROJ-123",)), ("positional", "working directory")),
        (
            ("db", "restore"),
            (
                ("01234567-89ab-cdef-0123-456789abcdef", "--dry-run"),
                ("--file", "./backup.zip", "--target", "restored_db", "--dry-run"),
            ),
            ("exactly one", "--yes"),
        ),
        (
            ("run",),
            (("--dry-run",), ("--dry-run", "--", "--stop-after-init")),
            ("literal `--`", "--dry-run"),
        ),
        (
            ("exec",),
            (("./script.py", "--dry-run"), ("-", "--dry-run")),
            ("stdin", "literal `--`", "--dry-run"),
        ),
        (
            ("test",),
            (
                ("--dry-run",),
                ("./addons/my_module", "--tags", "/my_module", "--dry-run"),
            ),
            ("--changed", "--base"),
        ),
    ),
)
def test_named_command_help_examples_parse_and_state_constraints(
    path: tuple[str, ...],
    examples: tuple[tuple[str, ...], ...],
    required_help: tuple[str, ...],
) -> None:
    result = CliRunner().invoke(cli, [*path, "-h"])
    assert result.exit_code == 0
    assert "Examples:" in result.output
    assert all(text in result.output for text in required_help)

    command = _command(path)
    help_text = " ".join(result.output.split())
    for example in examples:
        rendered = "odcli " + " ".join(shlex.quote(value) for value in (*path, *example))
        assert rendered in help_text
        context = command.make_context("odcli", list(example), resilient_parsing=True)
        context.close()


def test_exec_invalid_utf8_is_classified_before_runtime_or_child(
    tmp_path: Path,
) -> None:
    source = tmp_path / "invalid.py"
    source.write_bytes(b"print('secret-\xff-source')")

    with patch(
        "odoo_instance_sdk.cli.cli_context.ready_instance",
        side_effect=AssertionError("invalid source must fail before runtime resolution"),
    ):
        result = CliRunner().invoke(cli, ["exec", str(source)])

    assert result.exit_code == 1
    assert "Traceback" not in result.output
    assert "secret-" not in result.output
    assert "not valid UTF-8" in result.stderr
    assert "save it as UTF-8" in result.stderr


def _decode_toon_document(output: str) -> dict[str, object]:
    from toon import DecodeOptions, decode

    return cast("dict[str, object]", decode(output, DecodeOptions(indent=2, strict=True)))


@pytest.mark.parametrize(
    ("mode", "args", "decode_document"),
    [
        pytest.param("json", ("--format", "json"), json.loads, id="json"),
        pytest.param("toon", ("--format", "toon"), _decode_toon_document, id="toon"),
    ],
)
def test_exec_invalid_utf8_machine_errors_are_secret_free_before_runtime_or_child(
    tmp_path: Path,
    mode: str,
    args: tuple[str, ...],
    decode_document: Callable[[str], dict[str, object]],
) -> None:
    source = tmp_path / "invalid.py"
    source.write_bytes(b"print('secret-\xff-source')")

    with patch(
        "odoo_instance_sdk.cli.cli_context.ready_instance",
        side_effect=AssertionError("invalid source must fail before runtime resolution"),
    ):
        result = CliRunner().invoke(cli, ["exec", str(source), *args])

    document = decode_document(result.stdout)
    error = cast("dict[str, str]", document["error"])
    assert result.exit_code == 1
    assert result.stderr == ""
    assert "Traceback" not in result.output
    assert "secret-" not in result.output
    assert error["code"] == "exec_invalid_encoding"
    assert "not valid UTF-8" in error["message"]


def _denied_update_cli_result(args: tuple[str, ...]) -> Result:
    update_cli = importlib.import_module("odoo_instance_sdk.commands.update")

    def denied(**_kwargs: object) -> object:
        raise PermissionError("/private/secret/update/journal.json")

    with patch.object(update_cli, "_select_update_command", denied):
        return CliRunner().invoke(cli, ["update", "--check", *args])


def test_cli_update_permission_denial_is_actionable_and_sanitized() -> None:
    result = _denied_update_cli_result(())

    assert result.exit_code == 1
    assert "Traceback" not in result.output
    assert "/private/secret" not in result.output
    assert "check ODCLI_USER_ROOT permissions" in result.output
    assert result.stdout == ""
    assert "check ODCLI_USER_ROOT permissions" in result.stderr


@pytest.mark.parametrize(
    ("mode", "args", "decode_document"),
    [
        pytest.param("json", ("--format", "json"), json.loads, id="json"),
        pytest.param("toon", ("--format", "toon"), _decode_toon_document, id="toon"),
    ],
)
def test_cli_update_permission_denial_machine_errors_are_sanitized(
    mode: str,
    args: tuple[str, ...],
    decode_document: Callable[[str], dict[str, object]],
) -> None:
    result = _denied_update_cli_result(args)
    document = decode_document(result.stdout)
    error = cast("dict[str, str]", document["error"])

    assert result.exit_code == 1
    assert result.stderr == ""
    assert "Traceback" not in result.output
    assert "/private/secret" not in result.output
    assert "check ODCLI_USER_ROOT permissions" in error["message"]
    assert error["code"] == "update_state_access_denied"


def test_typed_help_remains_readable_at_narrow_width() -> None:
    result = CliRunner().invoke(cli, ["module", "test", "--help"], terminal_width=40)

    assert result.exit_code == 0
    assert "Run tests for selected Odoo modules." in result.output
    assert "--test-" in result.output
    assert "required" in result.output
    assert "--format" in result.output


def test_rich_click_validation_error_preserves_click_exit_and_is_sanitized() -> None:
    result = CliRunner().invoke(cli, ["eval", "1", "--not-an-option"], color=False)

    assert result.exit_code == 2
    assert result.stdout == ""
    assert "No such option '--not-an-option'." in result.stderr
    assert "Usage:" in result.stderr
    assert "\x1b[" not in result.stderr


def test_cli_command_tree_uses_rich_click_commands_and_groups() -> None:
    def walk(command: click.Command) -> None:
        assert isinstance(command, rich_click.RichCommand)
        if isinstance(command, click.Group):
            for child in command.commands.values():
                walk(child)

    walk(cli)


def test_shell_completion_still_discovers_nested_commands() -> None:
    result = CliRunner().invoke(
        cli,
        [],
        env={
            "_CLI_COMPLETE": "bash_complete",
            "COMP_WORDS": "cli module ",
            "COMP_CWORD": "2",
        },
    )

    assert result.exit_code == 0
    assert "plain,ls" in result.stdout
    assert "plain,list" in result.stdout
    assert "plain,test" in result.stdout
    assert "plain,update" in result.stdout


def test_command_local_json_alias_is_removed() -> None:
    for case in PUBLIC_LEAF_CASES:
        if not case.is_bounded:
            continue
        path = case.path
        command = _command(path)
        assert "--json" not in _option_names(command), path
        help_result = CliRunner().invoke(cli, [*path, "--help"])
        assert help_result.exit_code == 0
        assert "--json" not in help_result.output

    for path in (("logs",), ("monitor",)):
        assert "--json" not in _option_names(_command(path)), path
    for path in (("run",), ("shell",)):
        assert "--dry-run" in _option_names(_command(path)), path
        assert "--json" not in _option_names(_command(path)), path

    root_json = CliRunner().invoke(cli, ["--json", "env", "list"])
    assert root_json.exit_code == 2
    assert root_json.stdout == ""
    assert "No such option" in root_json.stderr


@pytest.mark.parametrize("leaf", ["run", "shell"])
@pytest.mark.parametrize(
    "option",
    [
        ("--format", "rich"),
        ("--format", "json"),
        ("--format", "toon"),
    ],
)
def test_raw_stream_output_options_require_dry_run_before_sdk_resolution(
    leaf: str, option: tuple[str, ...]
) -> None:
    with patch(
        "odoo_instance_sdk.cli.cli_context.ready_instance",
        side_effect=AssertionError("raw option validation must precede SDK resolution"),
    ):
        result = CliRunner().invoke(cli, [leaf, *option])
    assert result.exit_code == 2
    assert "requires --dry-run" in result.stderr


@pytest.mark.parametrize("leaf", ["run", "shell"])
@pytest.mark.parametrize(
    "option",
    [
        (),
        ("--format", "rich"),
        ("--format", "json"),
        ("--format", "toon"),
    ],
)
def test_raw_stream_dry_run_emits_one_captured_command_without_running(
    leaf: str, option: tuple[str, ...]
) -> None:
    from odoo_instance_sdk.execution import Command, ExecutionPlan, ProcessStep
    from odoo_instance_sdk.internal.proc import PreparedStep, RecordingExecutor

    executor = RecordingExecutor()
    effects: list[str] = []
    prepared = PreparedStep(
        step_id=f"instance.{leaf}",
        argv=("odoo", "--stop-after-init"),
        mutating=False,
    )

    def callback(_context: object) -> int:
        effects.append("run")
        return 0

    command = Command.create(
        ExecutionPlan(
            steps=(
                ProcessStep(
                    step_id=f"instance.{leaf}",
                    argv=prepared.argv,
                    display="odoo --stop-after-init",
                    executable="odoo",
                ),
            )
        ),
        callback,
        (prepared,),
        executor=executor,
    )
    instance = MagicMock()
    if leaf == "run":
        instance.run_foreground_command.return_value = command
    else:
        instance.shell_command.return_value = command
    with (
        patch(
            "odoo_instance_sdk.cli.cli_context.ready_instance",
            return_value=_resolved_context(MagicMock(), SimpleNamespace(), instance),
        ),
        patch(
            "odoo_instance_sdk.commands.context.ResolvedContext.check_port_free", return_value=True
        ),
    ):
        result = CliRunner().invoke(cli, [leaf, "--dry-run", *option])
    assert result.exit_code == 0, result.output
    if option in {(), ("--format", "rich")}:
        assert "Plan: " + leaf in result.stdout
        assert "instance." + leaf in result.stdout
    else:
        if option == ("--format", "json"):
            payload = json.loads(result.stdout)
        else:
            from toon import DecodeOptions, decode

            payload = decode(result.stdout, DecodeOptions(indent=2, strict=True))
        assert payload["dry_run"] is True
        assert payload["result"]["steps"][0]["step_id"] == f"instance.{leaf}"
    assert effects == []
    assert executor.executed == []


@pytest.mark.parametrize("leaf", ["run", "shell"])
def test_raw_stream_format_json_is_stable_on_one_captured_command(leaf: str) -> None:
    _command, executor, effects, instance = _captured_raw_command(leaf)
    suffix = ["--", "--dev"]

    def invoke(options: list[str]) -> Result:
        with (
            patch(
                "odoo_instance_sdk.cli.cli_context.ready_instance",
                return_value=_resolved_context(MagicMock(), SimpleNamespace(), instance),
            ),
            patch(
                "odoo_instance_sdk.commands.context.ResolvedContext.check_port_free",
                return_value=True,
            ),
        ):
            return CliRunner().invoke(cli, [leaf, *options, *suffix])

    format_result = invoke(["--dry-run", "--format", "json"])

    assert format_result.exit_code == 0
    assert json.loads(format_result.stdout)["dry_run"] is True
    assert format_result.stderr == ""
    assert effects == []
    assert executor.executed == []
    method = instance.run_foreground_command if leaf == "run" else instance.shell_command
    assert method.call_count == 1
    expected_args: tuple[str, ...] | list[str] = ("--dev",) if leaf == "run" else ["--dev"]
    expected_kwargs = (
        {"args": expected_args, "env": ANY} if leaf == "run" else {"args": expected_args}
    )
    assert all(call.kwargs == expected_kwargs for call in method.call_args_list)


@pytest.mark.parametrize("leaf", ["run", "shell"])
@pytest.mark.parametrize(
    "options",
    [
        ("--dry-run", "--format", "rich"),
        ("--format", "rich", "--dry-run"),
        ("--dry-run", "--format", "json"),
        ("--format", "json", "--dry-run"),
        ("--dry-run", "--format", "toon"),
        ("--format", "toon", "--dry-run"),
    ],
)
def test_raw_stream_dry_run_option_order_is_stable_and_preserves_shell_args(
    leaf: str, options: tuple[str, ...]
) -> None:
    _command, executor, effects, instance = _captured_raw_command(leaf)
    suffix = ["--", "--dev"] if leaf == "shell" else []
    with (
        patch(
            "odoo_instance_sdk.cli.cli_context.ready_instance",
            return_value=_resolved_context(MagicMock(), SimpleNamespace(), instance),
        ),
        patch(
            "odoo_instance_sdk.commands.context.ResolvedContext.check_port_free", return_value=True
        ),
    ):
        result = CliRunner().invoke(cli, [leaf, *options, *suffix])

    assert result.exit_code == 0, result.output
    assert executor.executed == []
    assert effects == []
    if "--format" in options and options[options.index("--format") + 1] == "rich":
        assert "Plan: " + leaf in result.stdout
    elif "toon" in options:
        from toon import DecodeOptions, decode

        assert decode(result.stdout, DecodeOptions(indent=2, strict=True))["dry_run"] is True
    else:
        assert json.loads(result.stdout)["dry_run"] is True
    if leaf == "shell":
        assert instance.shell_command.call_args.kwargs == {"args": ["--dev"]}


PUBLIC_METHOD_EXPECTATIONS = (
    (
        EnvironmentResource,
        (
            "adopt",
            "adopt_command",
            "checkout",
            "checkout_command",
            "checkout_inventory",
            "checkout_inventory_command",
            "checkout_with_plan",
            "get",
            "list",
            "list_command",
            "open_pgadmin",
            "open_pgadmin_command",
            "open_pgadmin_phase",
            "open_pgadmin_phase_command",
            "plan_checkout",
            "record_use",
            "recover",
            "recover_command",
            "refresh_database",
            "refresh_database_command",
            "remove",
            "remove_command",
            "replace_copy_database",
            "replace_copy_database_command",
            "sync_python",
            "sync_python_command",
        ),
    ),
    (
        EnvironmentMonitor,
        (
            "checkout_inventory",
            "checkout_inventory_command",
            "processes",
            "processes_command",
            "snapshot",
            "snapshot_command",
            "watch",
        ),
    ),
    (
        PostgresCluster,
        (
            "approve_image",
            "approve_image_command",
            "ensure_running",
            "ensure_running_command",
            "execute_ensure_running_plan",
            "from_project",
            "resolve_image_digest",
            "resolve_image_digest_command",
            "resource_snapshot",
            "resource_snapshot_command",
            "status",
            "status_command",
            "stop",
            "stop_command",
            "to_diagnostic_dict",
        ),
    ),
    (
        DatabaseResource,
        (
            "backup",
            "backup_command",
            "bloat",
            "bloat_command",
            "current",
            "current_command",
            "drop",
            "drop_command",
            "execute_sql",
            "execute_sql_command",
            "exists",
            "exists_command",
            "init_monitoring",
            "init_monitoring_command",
            "list",
            "list_inventory",
            "list_inventory_command",
            "locks",
            "locks_command",
            "names",
            "observe",
            "observe_command",
            "observe_exists",
            "psql",
            "psql_command",
            "reconcile_databases",
            "reconcile_databases_command",
            "reset_admin_password",
            "reset_admin_password_command",
            "restore",
            "restore_command",
            "stats",
            "stats_command",
        ),
    ),
    (
        BackupResource,
        (
            "delete",
            "delete_command",
            "delete_owned",
            "history",
            "inspect",
            "inspect_command",
            "latest",
            "list",
            "prune",
            "prune_command",
            "retention",
            "set_pinned",
            "set_pinned_command",
            "set_retention",
            "set_retention_command",
            "validate",
            "validate_command",
        ),
    ),
    (
        DatabasePreparationCoordinator,
        (
            "prepare",
            "prepare_command",
            "refresh_database",
            "refresh_database_command",
        ),
    ),
    (
        OdooInstance,
        (
            "create_browser_session_command",
            "create_log_mark_command",
            "delete_log_mark_command",
            "iter_log_events",
            "iter_logs",
            "iter_run_logs",
            "list_browser_login_users_command",
            "list_log_marks",
            "log_cursor",
            "resolve_log_mark",
            "run",
            "run_command",
            "run_detached",
            "run_detached_command",
            "run_foreground",
            "run_foreground_command",
            "run_shell_script",
            "run_shell_script_command",
            "search_log_events",
            "shell",
            "shell_command",
            "show_log_mark",
            "start",
            "start_command",
            "status",
            "stop",
            "stop_command",
            "stop_environment",
            "stop_environment_command",
            "stop_runtime",
            "stop_runtime_command",
            "structured_odoo_logs",
            "wait_ready",
        ),
    ),
    (
        BackupCatalog,
        (
            "active_environment_for",
            "add_environment_event",
            "adopt_environment_replacement_recovery",
            "adopted_environment_for",
            "clear_environment_runtime",
            "close",
            "create_environment",
            "create_setting",
            "current_backup_provenance",
            "current_database_backup_provenance",
            "delete_setting",
            "deletion_protection_reason",
            "distinct_restored_database_names",
            "fail_download",
            "forget_project",
            "get_backup_history",
            "get_by_id",
            "get_copy_journal",
            "get_environment",
            "get_environment_runtime",
            "get_project",
            "get_project_for_lifecycle",
            "get_runtime",
            "get_setting",
            "has_tracked_database",
            "is_owned_copy_backup",
            "latest_backup",
            "latest_current_backup_provenance",
            "latest_restore",
            "latest_restore_provenance",
            "list_backup_events",
            "list_backup_summaries",
            "list_backups",
            "list_environment_history",
            "list_environment_runtimes",
            "list_environments",
            "list_environments_with_runtimes",
            "list_incomplete_operations",
            "list_projects",
            "list_registered_projects",
            "list_settings",
            "reactivate_project",
            "reconcile_databases_dropped",
            "record_database_dropped",
            "record_databases_dropped",
            "record_deletion",
            "record_environment_replacement_failure",
            "record_environment_use",
            "record_restore",
            "record_validation",
            "relink_backup_project",
            "retention_revalidate",
            "retention_snapshot",
            "set_pinned",
            "start_download",
            "success_download",
            "update_environment",
            "update_environment_state",
            "update_path",
            "update_setting",
            "upsert_copy_journal",
            "upsert_environment_runtime",
            "verify_identity",
        ),
    ),
)


@pytest.mark.parametrize(("cls", "expected"), PUBLIC_METHOD_EXPECTATIONS)
def test_discovered_public_methods(cls: type[object], expected: tuple[str, ...]) -> None:
    discovered = tuple(
        name
        for name, value in inspect.getmembers(cls, inspect.isroutine)
        if not name.startswith("_")
    )
    assert discovered == expected, (cls.__name__, expected, discovered)


def _assert_envelope_keys(envelope: dict[str, object], *, success: bool) -> None:
    common = {"schema_version", "ok", "command", "context", "provenance", "dry_run", "warnings"}
    expected = common | ({"result", "data"} if success else {"error"})
    assert set(envelope) == expected
    assert envelope["schema_version"] == 1
    assert envelope["ok"] is success
    assert envelope["context"] == {}
    assert envelope["warnings"] == []
    if success:
        assert envelope["result"] == envelope["data"]


def test_json_success_envelope_v1_is_complete_and_result_equals_data(tmp_path: Path) -> None:
    result = CliRunner().invoke(
        cli,
        [
            "init",
            "--no-input",
            "--allow-partial",
            "--dry-run",
            "--format",
            "json",
            "--odoo-bin",
            "/opt/odoo/odoo-bin",
            "--project",
            str(tmp_path),
        ],
    )

    assert result.exit_code == 0
    assert result.stderr == ""
    envelope = json.loads(result.stdout)
    _assert_envelope_keys(envelope, success=True)
    assert envelope["command"] == "init"
    assert envelope["dry_run"] is True
    assert envelope["provenance"] == {
        "option": ["odoo_bin"],
        "vscode": [],
        "discovery": [],
        "default": [],
    }


def test_json_failure_envelope_v1_is_complete_and_sanitized() -> None:
    diagnostic = "password='quoted secret' token=token-secret /private/runtime/secret-path"
    with patch(
        "odoo_instance_sdk.cli.cli_context.ready_instance",
        side_effect=RuntimeError(diagnostic),
    ):
        result = CliRunner().invoke(cli, ["eval", "1", "--format", "json"])

    assert result.exit_code == 1
    assert result.stderr == ""
    envelope = json.loads(result.stdout)
    _assert_envelope_keys(envelope, success=False)
    assert envelope["command"] == "eval"
    assert envelope["error"]["code"] == "eval_failed"
    assert "quoted secret" not in result.stdout
    assert "token-secret" not in result.stdout
    assert "/private/runtime/secret-path" not in result.stdout


def test_non_json_failure_is_sanitized_to_stderr_only() -> None:
    diagnostic = "password='quoted secret' /private/runtime/secret-path"
    with patch(
        "odoo_instance_sdk.cli.cli_context.ready_instance",
        side_effect=RuntimeError(diagnostic),
    ):
        result = CliRunner().invoke(cli, ["eval", "1"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "quoted secret" not in result.stderr
    assert "/private/runtime/secret-path" not in result.stderr


def test_click_parse_failure_remains_native_usage_error() -> None:
    result = CliRunner().invoke(cli, ["eval", "1", "--format", "json", "--not-an-option"])

    assert result.exit_code == 2
    assert result.stdout == ""
    assert "No such option '--not-an-option'." in result.stderr
    assert "Usage:" in result.stderr


def test_run_delimiter_preserves_native_values_repetition_and_order() -> None:
    instance = MagicMock()
    instance.run_foreground_command.return_value = _stub_command(lambda: 0)
    native_args = ("--dev=reload", "--log-level", "debug", "--dev=xml")

    with patch(
        "odoo_instance_sdk.commands.context.ResolvedContext.check_port_free", return_value=True
    ):
        result = _passthrough_instance(instance, ["run", "--", *native_args])

    assert result.exit_code == 0, result.output
    instance.run_foreground_command.assert_called_once_with(args=native_args, env=ANY)


@pytest.mark.parametrize("argv", [("run", "--dev=reload"), ("run", "sale")])
def test_run_requires_delimiter_before_sdk_resolution(argv: tuple[str, ...]) -> None:
    with patch(
        "odoo_instance_sdk.cli.cli_context.ready_instance",
        side_effect=AssertionError("SDK resolution must not run on delimiter errors"),
    ):
        result = CliRunner().invoke(cli, list(argv))

    assert result.exit_code == 2
    assert "Usage:" in result.stderr


@pytest.mark.parametrize("command", ["run", "shell"])
def test_passthrough_commands_forward_child_exit_code(command: str) -> None:
    instance = MagicMock()
    child_exit = 17 if command == "run" else 23
    method = instance.run_foreground_command if command == "run" else instance.shell_command
    method.return_value = _stub_command(lambda: child_exit)

    with patch(
        "odoo_instance_sdk.commands.context.ResolvedContext.check_port_free", return_value=True
    ):
        result = _passthrough_instance(
            instance, [command, "--", "--dev"] if command == "shell" else [command]
        )

    assert result.exit_code == child_exit
    expected_args: tuple[str, ...] | list[str] = () if command == "run" else ["--dev"]
    if command == "run":
        method.assert_called_once_with(args=expected_args, env=ANY)
    else:
        method.assert_called_once_with(args=expected_args)
    assert result.stdout == ""
    assert result.stderr == ""


@pytest.mark.parametrize("command", ["run", "shell"])
def test_passthrough_commands_map_keyboard_interrupt_to_130(command: str) -> None:
    instance = MagicMock()

    def raise_interrupt() -> int:
        raise KeyboardInterrupt

    method = instance.run_foreground_command if command == "run" else instance.shell_command
    method.return_value = _stub_command(raise_interrupt)

    with patch(
        "odoo_instance_sdk.commands.context.ResolvedContext.check_port_free", return_value=True
    ):
        result = _passthrough_instance(instance, [command])

    assert result.exit_code == 130
    assert result.stdout == ""
    assert result.stderr == ""


def test_run_native_interrupt_maps_to_130_after_delimiter() -> None:
    instance = MagicMock()

    def raise_interrupt() -> int:
        raise KeyboardInterrupt

    instance.run_foreground_command.return_value = _stub_command(raise_interrupt)
    with patch(
        "odoo_instance_sdk.commands.context.ResolvedContext.check_port_free", return_value=True
    ):
        result = _passthrough_instance(instance, ["run", "--", "--dev=reload"])

    assert result.exit_code == 130
    instance.run_foreground_command.assert_called_once_with(args=("--dev=reload",), env=ANY)


def test_run_native_exit_code_and_streams_remain_unwrapped() -> None:
    instance = MagicMock()

    def run_foreground() -> int:
        sys.stdout.write("native stdout")
        sys.stderr.write("native stderr")
        return 17

    instance.run_foreground_command.return_value = _stub_command(run_foreground)
    with patch(
        "odoo_instance_sdk.commands.context.ResolvedContext.check_port_free", return_value=True
    ):
        result = _passthrough_instance(instance, ["run", "--", "--workers=2"])

    assert result.exit_code == 17
    assert result.stdout == "native stdout"
    assert result.stderr == "native stderr"
    instance.run_foreground_command.assert_called_once_with(args=("--workers=2",), env=ANY)


def _invoke_run_dry_run_format(
    format_name: str,
) -> tuple[Result, RecordingExecutor, MagicMock, MagicMock, tuple[str, ...]]:
    native_args = ("--dev=reload", "space value", "meta;$(touch should-not-run)")
    executor = RecordingExecutor()
    prepared = PreparedStep(
        step_id="instance.foreground",
        argv=("odoo", *native_args),
        mode="foreground",
        long_running=True,
        mutating=False,
        inherit_stdio=True,
        start_new_session=True,
    )
    command = Command.create(
        ExecutionPlan(steps=(prepared.public_projection(),)),
        lambda _context: 0,
        (prepared,),
        executor=executor,
    )
    instance = MagicMock()
    instance.run_foreground_command.return_value = command
    client = MagicMock()

    with (
        patch(
            "odoo_instance_sdk.cli.cli_context.ready_instance",
            return_value=_resolved_context(client, SimpleNamespace(), instance),
        ),
        patch(
            "odoo_instance_sdk.commands.context.ResolvedContext.check_port_free", return_value=True
        ),
    ):
        result = CliRunner().invoke(
            cli, ["run", "--dry-run", "--format", format_name, "--", *native_args]
        )

    return result, executor, client, instance, native_args


def test_run_dry_run_rich_format_uses_single_shared_projection() -> None:
    result, executor, client, instance, native_args = _invoke_run_dry_run_format("rich")

    assert result.exit_code == 0, result.output
    expected_argv = json.dumps(["odoo", *native_args], ensure_ascii=False, separators=(", ", ": "))
    assert result.stdout.count(expected_argv) == 1
    assert "Native argv:" not in result.stdout
    assert executor.executed == []
    client.environments.record_use.assert_not_called()
    instance.run_foreground_command.assert_called_once_with(args=native_args, env=ANY)


@pytest.mark.parametrize("format_name", ["json", "toon"], ids=["json", "toon"])
def test_run_dry_run_structured_formats_use_single_shared_projection(format_name: str) -> None:
    result, executor, client, instance, native_args = _invoke_run_dry_run_format(format_name)

    assert result.exit_code == 0, result.output
    if format_name == "toon":
        from toon import DecodeOptions, decode

        payload = decode(result.stdout, DecodeOptions(indent=2, strict=True))
    else:
        payload = json.loads(result.stdout)
    assert tuple(payload["result"]["steps"][0]["argv"])[-3:] == native_args
    assert executor.executed == []
    client.environments.record_use.assert_not_called()
    instance.run_foreground_command.assert_called_once_with(args=native_args, env=ANY)


def test_passthrough_run_and_shell_preserve_native_streams() -> None:
    run_instance = MagicMock()

    def run_foreground() -> int:
        sys.stdout.write("run stdout")
        sys.stderr.write("run stderr")
        return 0

    run_instance.run_foreground_command.return_value = _stub_command(run_foreground)
    with patch(
        "odoo_instance_sdk.commands.context.ResolvedContext.check_port_free", return_value=True
    ):
        run_result = _passthrough_instance(run_instance, ["run"])
    assert run_result.stdout == "run stdout"
    assert run_result.stderr == "run stderr"

    shell_instance = MagicMock()
    received_stdin: list[str] = []

    def shell(*, args: list[str]) -> int:
        received_stdin.append(sys.stdin.read())
        sys.stdout.write("shell stdout")
        sys.stderr.write("shell stderr")
        assert args == ["--dev"]
        return 0

    def shell_command(*, args: list[str]) -> Command[int]:
        assert args == ["--dev"]
        return _stub_command(lambda: shell(args=args))

    shell_instance.shell_command.side_effect = shell_command
    shell_result = _passthrough_instance(
        shell_instance,
        ["shell", "--", "--dev"],
        input_text="shell stdin",
    )
    assert shell_result.stdout == "shell stdout"
    assert shell_result.stderr == "shell stderr"
    assert received_stdin == ["shell stdin"]


def test_logs_follow_preserves_raw_stdout_and_streaming_arguments() -> None:
    instance = MagicMock()
    raw_lines = ["first\n", "\x1b[31msecond\x1b[0m\n", "unterminated"]
    instance.iter_logs.return_value = iter(raw_lines)

    result = _passthrough_instance(instance, ["logs", "--follow", "--tail", "2"])

    assert result.exit_code == 0
    assert result.stdout == "".join(raw_lines)
    assert result.stderr == ""
    instance.iter_logs.assert_called_once_with(tail=2, follow=True)


def test_outside_project_all_projects_listing_does_not_require_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    now = datetime.now(UTC)
    empty_inventory = CheckoutInventory(
        schema_version=1,
        generated_at=now,
        sample_time=now,
        project_id=None,
        rows=(),
        clusters=(),
    )
    client = MagicMock()
    client.environments.checkout_inventory.return_value = empty_inventory
    with patch(
        "odoo_instance_sdk.commands.env.checkout.OdooClient",
        return_value=client,
    ):
        result = CliRunner().invoke(cli, ["env", "list", "--all-projects", "--format", "json"])

    assert result.exit_code == 0, result.output
    envelope = json.loads(result.stdout)
    assert envelope["provenance"] == {
        "project_source": "null",
        "environment_source": "null",
    }
    client.environments.checkout_inventory.assert_called_once_with(
        project_id=None,
        include_removed=False,
    )
