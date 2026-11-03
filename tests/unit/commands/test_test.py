from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from odoo_instance_sdk import OdooClient, OdooClientConfig
from odoo_instance_sdk.cli import cli
from odoo_instance_sdk.commands.context import ResolvedContext, RuntimeSource
from odoo_instance_sdk.commands.test import (
    project_execution_result,
    resolve_module_test_selection,
    run_module_tests,
)
from odoo_instance_sdk.execution import Command, ExecutionPlan
from odoo_instance_sdk.internal.address import AddressState
from odoo_instance_sdk.internal.test_selection import _ChangedSelection, _ChangedSelectionError
from odoo_instance_sdk.models import (
    CommandResult,
    OdooTestProfile,
    OdooTestProfileEntry,
    OdooTestResult,
    OdooTestSpec,
    StartConfig,
)
from odoo_instance_sdk.project import ProjectConfig
from odoo_instance_sdk.resources.instance import OdooInstance


def _environment(worktree: Path) -> SimpleNamespace:
    return SimpleNamespace(
        id="env-1",
        project_id="project_env",
        name="demo",
        worktree_path=str(worktree),
        base_ref="main",
        http_interface="127.0.0.1",
        http_port=18069,
    )


def _instance(worktree: Path) -> SimpleNamespace:
    return SimpleNamespace(
        config=SimpleNamespace(
            start_config=StartConfig(addons_path=["addons"]),
            default_cwd=worktree,
            configured_database_names=("demo",),
            db_host="127.0.0.1",
            db_port=5432,
            db_user="odoo",
            db_password=None,
        )
    )


def _resolved_context(source: object, instance: object) -> ResolvedContext:
    return ResolvedContext(
        client=cast("OdooClient", None),
        source=cast("RuntimeSource", source),
        instance=cast("OdooInstance", instance),
        provenance="explicit",
    )


def _addon(worktree: Path, name: str) -> None:
    module = worktree / "addons" / name
    module.mkdir(parents=True)
    (module / "__manifest__.py").write_text("{}\n")
    (module / "tests").mkdir()
    (module / "tests" / "test_order.py").write_text("# test\n")


def _result_command(value: object) -> Command[object]:
    return Command.create(ExecutionPlan(), lambda _context: value)


def test_invalid_combinations_fail_before_environment_resolution(tmp_path: Path) -> None:
    cases = (
        ["test", "sale", "--changed"],
        ["test", "--base", "main"],
        ["test", "--dry-run"],
        ["test", "test_order.py", "--tags", "/sale"],
    )
    with patch("odoo_instance_sdk.commands.test.cli_context.ready_instance") as ready:
        for args in cases:
            result = CliRunner().invoke(cli, args)
            assert result.exit_code == 2, args
            assert result.stdout == "", args
    ready.assert_not_called()


def test_executed_result_contains_only_native_execution_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _addon(tmp_path, "sale")
    monkeypatch.chdir(tmp_path)
    env = _environment(tmp_path)
    instance = _instance(tmp_path)
    typed = OdooTestResult(
        counts={"tests": 2, "successful": 2, "failed": 0, "errors": 0, "skipped": 0},
        failures=False,
        zero_tests=False,
        exit_code=0,
    )
    calls: list[str] = []

    def preflight(*_args: object, **_kwargs: object) -> None:
        calls.append("preflight")

    def runner(*_args: object, **_kwargs: object) -> Command[object]:
        calls.append("runner")
        return _result_command((typed, None))

    with (
        patch(
            "odoo_instance_sdk.commands.test.cli_context.ready_instance",
            return_value=_resolved_context(env, instance),
        ),
        patch("odoo_instance_sdk.commands.test.preflight_installed_modules", side_effect=preflight),
        patch("odoo_instance_sdk.commands.test.run_odoo_tests_command", side_effect=runner),
    ):
        result = CliRunner().invoke(
            cli, ["test", "sale", "--tags", ":TestSale.test_order", "--format", "json"]
        )

    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    payload = document["result"]
    assert payload["modules"] == ["sale"]
    assert payload["test_tags"] == ":TestSale.test_order"
    assert payload["counts"] == typed.counts
    assert payload["failures"] is False
    assert payload["zero_tests"] is False
    assert "profile" not in payload
    assert calls == ["preflight", "runner"]


def test_changed_dry_run_omits_execution_fields_and_does_not_run(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    instance = _instance(tmp_path)
    plan = SimpleNamespace(
        base_source="explicit",
        requested_base="main",
        resolved_base="base-sha",
        merge_base="merge-sha",
        head="head-sha",
        changed_files=("addons/sale/tests/test_order.py",),
        modules=("sale",),
        ignored_paths=(),
        unmapped_paths=(),
    )
    with (
        patch(
            "odoo_instance_sdk.commands.test.cli_context.ready_instance",
            return_value=_resolved_context(env, instance),
        ),
        patch("odoo_instance_sdk.commands.test.resolve_changed_selection", return_value=plan),
        patch("odoo_instance_sdk.commands.test.preflight_installed_modules") as preflight,
        patch(
            "odoo_instance_sdk.commands.test.run_odoo_tests_command",
            return_value=_result_command((None, None)),
        ) as runner,
    ):
        result = CliRunner().invoke(
            cli, ["test", "--changed", "--dry-run", "--profile", "--format", "json"]
        )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)["result"]
    assert payload["dry_run"] is True
    assert payload["modules"] == ["sale"]
    assert payload["base_source"] == "explicit"
    assert "profile" not in payload
    for key in ("test_tags", "reload_tests", "allow_empty", "counts", "failures", "zero_tests"):
        assert key not in payload
    preflight.assert_not_called()
    runner.assert_called_once()
    assert runner.call_args.args[1].profile is True


def test_target_profile_is_projected_only_when_requested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _addon(tmp_path, "sale")
    monkeypatch.chdir(tmp_path)
    env = _environment(tmp_path)
    instance = _instance(tmp_path)
    profile = OdooTestProfile(
        total_duration=1.25,
        total_query_count=3,
        entries=(OdooTestProfileEntry(test_id="sale.test_sale", duration=1.25, query_count=3),),
    )
    typed = OdooTestResult(
        counts={"tests": 1, "successful": 1, "failed": 0, "errors": 0, "skipped": 0},
        failures=False,
        zero_tests=False,
        exit_code=0,
        profile=profile,
    )

    def runner(_instance: object, spec: OdooTestSpec, **_kwargs: object) -> Command[object]:
        result = (
            typed
            if spec.profile
            else OdooTestResult(
                counts=dict(typed.counts),
                failures=typed.failures,
                zero_tests=typed.zero_tests,
                exit_code=typed.exit_code,
            )
        )
        return _result_command((result, None))

    with (
        patch(
            "odoo_instance_sdk.commands.test.cli_context.ready_instance",
            return_value=_resolved_context(env, instance),
        ),
        patch("odoo_instance_sdk.commands.test.preflight_installed_modules"),
        patch(
            "odoo_instance_sdk.commands.test.run_odoo_tests_command",
            side_effect=runner,
        ) as runner,
    ):
        rich = CliRunner().invoke(
            cli,
            ["test", "sale", "--profile", "--format", "rich"],
            env={"COLUMNS": "160"},
        )
        profiled = CliRunner().invoke(cli, ["test", "sale", "--profile", "--format", "json"])
        toon = CliRunner().invoke(cli, ["test", "sale", "--profile", "--format", "toon"])
        ordinary = CliRunner().invoke(cli, ["test", "sale", "--format", "json"])

    assert rich.exit_code == profiled.exit_code == toon.exit_code == ordinary.exit_code == 0
    assert "Native profile" in rich.stdout and "1.25" in rich.stdout
    profiled_result = json.loads(profiled.stdout)["result"]
    toon_result = _decode_test_document(toon.stdout, "toon")["result"]
    ordinary_result = json.loads(ordinary.stdout)["result"]
    assert profiled_result == toon_result
    assert profiled_result["profile"] == {
        "total_duration": 1.25,
        "total_query_count": 3,
        "entries": [{"test_id": "sale.test_sale", "duration": 1.25, "query_count": 3}],
    }
    assert "profile" not in ordinary_result
    assert runner.call_count == 4
    assert runner.call_args_list[0].args[1].profile is True
    assert runner.call_args_list[1].args[1].profile is True
    assert runner.call_args_list[2].args[1].profile is True
    assert runner.call_args_list[3].args[1].profile is False


@pytest.mark.parametrize("stdout", ["", '{"result":{"tests":1}}'], ids=["missing", "incomplete"])
def test_profiled_cli_process_failure_preserves_sanitized_diagnostic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stdout: str
) -> None:
    _addon(tmp_path, "sale")
    monkeypatch.chdir(tmp_path)
    config_path = tmp_path / "odoo.conf"
    config_path.write_text(
        "[options]\nhttp_port = 8069\nhttp_interface = 127.0.0.1\n"
        f"addons_path = {tmp_path / 'addons'}\nadmin_passwd = x\n",
        encoding="utf-8",
    )
    instance = OdooClient(config=OdooClientConfig(executable="odoo")).instance.from_config(
        config_path
    )
    env = _environment(tmp_path)

    def failed_process(_self: object, _source: str, **kwargs: Any) -> Command[object]:
        process_result = CommandResult(
            args=[],
            returncode=2,
            stdout=stdout,
            stderr="native runner failed password=top-secret",
            duration=0.0,
        )
        converter = kwargs["result_converter"]
        assert callable(converter)
        value = converter(process_result)
        return _result_command(value)

    with (
        patch(
            "odoo_instance_sdk.commands.test.cli_context.ready_instance",
            return_value=_resolved_context(env, instance),
        ),
        patch("odoo_instance_sdk.commands.test.preflight_installed_modules"),
        patch(
            "odoo_instance_sdk.internal.automation.probe_address", return_value=AddressState.FREE
        ),
        patch.object(type(instance), "_shell_script_command", failed_process),
    ):
        result = CliRunner().invoke(cli, ["test", "sale", "--profile", "--format", "json"])

    assert result.exit_code == 1, result.output
    document = json.loads(result.stdout)
    assert "result" in document, result.output
    assert document["result"]["exit_code"] == 1
    assert document["result"].get("profile") is None
    assert "native runner failed" in result.output
    assert "top-secret" not in result.output


@pytest.mark.parametrize(
    "profile_payload",
    [
        {},
        {"profile": [{"test_id": "sale.test_sale", "duration": "invalid", "query_count": 1}]},
    ],
    ids=["absent-profile", "malformed-profile"],
)
@pytest.mark.parametrize(
    ("failed", "errors"),
    [(1, 0), (0, 1)],
    ids=["failed-count", "error-count"],
)
def test_profiled_cli_native_failures_preserve_result_when_profile_invalid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    profile_payload: dict[str, object],
    failed: int,
    errors: int,
) -> None:
    _addon(tmp_path, "sale")
    monkeypatch.chdir(tmp_path)
    config_path = tmp_path / "odoo.conf"
    config_path.write_text(
        "[options]\nhttp_port = 8069\nhttp_interface = 127.0.0.1\n"
        f"addons_path = {tmp_path / 'addons'}\nadmin_passwd = x\n",
        encoding="utf-8",
    )
    instance = OdooClient(config=OdooClientConfig(executable="odoo")).instance.from_config(
        config_path
    )
    env = _environment(tmp_path)
    payload = {
        "result": {
            "tests": 1,
            "successful": 1 - failed - errors,
            "failed": failed,
            "errors": errors,
            "skipped": 0,
            **profile_payload,
        }
    }

    def failed_test_run(_self: object, _source: str, **kwargs: Any) -> Command[object]:
        process_result = CommandResult(
            args=[],
            returncode=0,
            stdout=(
                f"__ODCLI_PAYLOAD__deadbeefdeadbeef__ {json.dumps(payload)} "
                "__END_PAYLOAD__deadbeefdeadbeef__"
            ),
            stderr="native test failure password=top-secret",
            duration=0.0,
        )
        converter = kwargs["result_converter"]
        assert callable(converter)
        return _result_command(converter(process_result))

    with (
        patch(
            "odoo_instance_sdk.commands.test.cli_context.ready_instance",
            return_value=_resolved_context(env, instance),
        ),
        patch("odoo_instance_sdk.commands.test.preflight_installed_modules"),
        patch(
            "odoo_instance_sdk.internal.automation.probe_address", return_value=AddressState.FREE
        ),
        patch.object(type(instance), "_shell_script_command", failed_test_run),
    ):
        result = CliRunner().invoke(cli, ["test", "sale", "--profile", "--format", "json"])

    assert result.exit_code == 1, result.output
    document = json.loads(result.stdout)
    assert "result" in document, result.output
    assert document["result"]["counts"]["failed"] == failed
    assert document["result"]["counts"]["errors"] == errors
    assert document["result"]["failures"] is True
    assert document["result"]["exit_code"] == 1
    assert "profile" not in document["result"]
    assert "native test failure" in result.output
    assert "top-secret" not in result.output


def test_project_changed_without_base_fails_before_database_or_odoo_work(tmp_path: Path) -> None:
    project = ProjectConfig(
        repository_root=tmp_path,
        python=sys.executable,
        odoo_bin=Path(sys.executable),
    )
    (tmp_path / "addons").mkdir()
    instance = _instance(tmp_path)
    with (
        patch(
            "odoo_instance_sdk.commands.test.cli_context.ready_instance",
            return_value=_resolved_context(project, instance),
        ),
        patch("odoo_instance_sdk.commands.test.preflight_installed_modules") as preflight,
        patch("odoo_instance_sdk.commands.test.run_odoo_tests_command") as runner,
    ):
        result = CliRunner().invoke(cli, ["test", "--changed", "--format", "json"])

    assert result.exit_code == 1, result.output
    assert "requires --base REF" in result.output
    preflight.assert_not_called()
    runner.assert_not_called()


def _decode_test_document(document: str, mode: str) -> dict[str, object]:
    if mode == "json":
        return cast("dict[str, object]", json.loads(document))
    from toon import DecodeOptions, decode

    return cast("dict[str, object]", decode(document, DecodeOptions(indent=2, strict=True)))


@pytest.mark.parametrize("owner_kind", ["environment", "project"])
@pytest.mark.parametrize("state", ["executed", "changed-no-op", "changed-dry-run"])
def test_changed_test_owner_and_machine_format_matrix(
    tmp_path: Path,
    owner_kind: str,
    state: str,
) -> None:
    source: object
    if owner_kind == "project":
        source = ProjectConfig(
            repository_root=tmp_path,
            python=sys.executable,
            odoo_bin=Path(sys.executable),
            default_base_ref="configured-base",
        )
    else:
        source = _environment(tmp_path)
    instance = _instance(tmp_path)
    modules = () if state == "changed-no-op" else ("sale",)
    plan = SimpleNamespace(
        base_source=owner_kind,
        requested_base="configured-base",
        resolved_base="base-sha",
        merge_base="merge-sha",
        head="head-sha",
        changed_files=("README.md",) if not modules else ("addons/sale/__manifest__.py",),
        modules=modules,
        test_tags="/sale" if modules else None,
        ignored_paths=("README.md",) if not modules else (),
        unmapped_paths=(),
    )
    typed = OdooTestResult(
        counts={"tests": 1, "successful": 1, "failed": 0, "errors": 0, "skipped": 0},
        failures=False,
        zero_tests=False,
        exit_code=0,
    )
    documents: list[dict[str, object]] = []
    for mode in ("json", "toon"):
        with (
            patch(
                "odoo_instance_sdk.commands.test.cli_context.ready_instance",
                return_value=_resolved_context(source, instance),
            ),
            patch("odoo_instance_sdk.commands.test.resolve_changed_selection", return_value=plan),
            patch(
                "odoo_instance_sdk.commands.test.run_odoo_tests_command",
                return_value=_result_command((typed, None)),
            ),
        ):
            args = ["test", "--changed"]
            if state == "changed-dry-run":
                args.append("--dry-run")
            args.extend(["--format", mode])
            result = CliRunner().invoke(cli, args)

        assert result.exit_code == 0, result.output
        documents.append(_decode_test_document(result.stdout, mode))

    assert documents[0] == documents[1]
    payload = documents[0]["result"]
    assert isinstance(payload, dict)
    assert payload["owner_kind"] == owner_kind
    assert payload["project_id"].startswith("project_")
    assert payload["environment_id"] == ("env-1" if owner_kind == "environment" else None)
    assert payload["environment_name"] == ("demo" if owner_kind == "environment" else None)
    assert payload["worktree_root"] == str(tmp_path)
    assert payload["selection"] == {"kind": "changed", "value": None}
    assert payload["modules"] == list(modules)
    assert payload["base_source"] == owner_kind
    if state == "executed":
        assert payload["test_tags"] == "/sale"
        assert payload["counts"] == typed.counts
    elif state == "changed-no-op":
        assert payload["reason"] == "no_addon_changes"
        assert "test_tags" not in payload
        assert "counts" not in payload
    else:
        assert payload["dry_run"] is True
        assert "test_tags" not in payload
        assert "counts" not in payload


@pytest.mark.parametrize("owner_kind", ["environment", "project"])
@pytest.mark.parametrize("state", ["executed", "changed-no-op", "changed-dry-run"])
def test_changed_test_rich_owner_matrix(tmp_path: Path, owner_kind: str, state: str) -> None:
    source: object = (
        ProjectConfig(
            repository_root=tmp_path,
            python=sys.executable,
            odoo_bin=Path(sys.executable),
            default_base_ref="configured-base",
        )
        if owner_kind == "project"
        else _environment(tmp_path)
    )
    instance = _instance(tmp_path)
    modules = () if state == "changed-no-op" else ("sale",)
    plan = SimpleNamespace(
        base_source=owner_kind,
        requested_base="configured-base",
        resolved_base="base-sha",
        merge_base="merge-sha",
        head="head-sha",
        changed_files=(),
        modules=modules,
        test_tags="/sale" if modules else None,
        ignored_paths=(),
        unmapped_paths=(),
    )
    typed = OdooTestResult(
        counts={"tests": 1, "successful": 1, "failed": 0, "errors": 0, "skipped": 0},
        failures=False,
        zero_tests=False,
        exit_code=0,
    )
    with (
        patch(
            "odoo_instance_sdk.commands.test.cli_context.ready_instance",
            return_value=_resolved_context(source, instance),
        ),
        patch("odoo_instance_sdk.commands.test.resolve_changed_selection", return_value=plan),
        patch(
            "odoo_instance_sdk.commands.test.run_odoo_tests_command",
            return_value=_result_command((typed, None)),
        ),
    ):
        args = ["test", "--changed"]
        if state == "changed-dry-run":
            args.append("--dry-run")
        result = CliRunner().invoke(cli, [*args, "--format", "rich"])

    assert result.exit_code == 0, result.output
    assert "Owner" in result.output
    assert owner_kind in result.output
    assert (
        "demo (env-1)" in result.output
        if owner_kind == "environment"
        else ("none" in result.output)
    )
    assert ("Tests" in result.output) is (state == "executed")


def test_changed_execution_uses_default_tags_and_preflight_before_runner(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    instance = _instance(tmp_path)
    plan = SimpleNamespace(
        base_source="environment",
        requested_base="main",
        resolved_base="base-sha",
        merge_base="merge-sha",
        head="head-sha",
        changed_files=("addons/stock/__manifest__.py", "addons/sale/__manifest__.py"),
        modules=("sale", "stock"),
        test_tags="/sale,/stock",
        ignored_paths=(),
        unmapped_paths=(),
    )
    typed = OdooTestResult(
        counts={"tests": 2, "successful": 2, "failed": 0, "errors": 0, "skipped": 0},
        failures=False,
        zero_tests=False,
        exit_code=0,
    )
    calls: list[str] = []

    def preflight(*_args: object, **_kwargs: object) -> None:
        calls.append("preflight")

    def runner(*_args: object, **_kwargs: object) -> Command[object]:
        calls.append("runner")
        return _result_command((typed, None))

    with (
        patch(
            "odoo_instance_sdk.commands.test.cli_context.ready_instance",
            return_value=_resolved_context(env, instance),
        ),
        patch("odoo_instance_sdk.commands.test.resolve_changed_selection", return_value=plan),
        patch("odoo_instance_sdk.commands.test.preflight_installed_modules", side_effect=preflight),
        patch(
            "odoo_instance_sdk.commands.test.run_odoo_tests_command", side_effect=runner
        ) as execute,
    ):
        result = CliRunner().invoke(cli, ["test", "--changed", "--format", "json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)["result"]
    assert payload["modules"] == ["sale", "stock"]
    assert payload["test_tags"] == "/sale,/stock"
    assert calls == ["runner"]
    assert execute.call_args.args[1].test_tags == "/sale,/stock"


def test_changed_no_addon_is_successful_noop_without_runner(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    instance = _instance(tmp_path)
    plan = SimpleNamespace(
        base_source="environment",
        requested_base="main",
        resolved_base="base-sha",
        merge_base="merge-sha",
        head="head-sha",
        changed_files=("README.md",),
        modules=(),
        ignored_paths=("README.md",),
        unmapped_paths=(),
    )
    with (
        patch(
            "odoo_instance_sdk.commands.test.cli_context.ready_instance",
            return_value=_resolved_context(env, instance),
        ),
        patch("odoo_instance_sdk.commands.test.resolve_changed_selection", return_value=plan),
        patch("odoo_instance_sdk.commands.test.preflight_installed_modules") as preflight,
        patch("odoo_instance_sdk.commands.test.run_odoo_tests_command") as runner,
    ):
        result = CliRunner().invoke(cli, ["test", "--changed", "--format", "json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)["result"]
    assert payload["reason"] == "no_addon_changes"
    assert payload["modules"] == []
    for key in ("test_tags", "reload_tests", "allow_empty", "counts", "failures", "zero_tests"):
        assert key not in payload
    preflight.assert_not_called()
    runner.assert_not_called()


def test_changed_unmapped_path_returns_provenance_and_nonzero(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    instance = _instance(tmp_path)
    plan = SimpleNamespace(
        base_source="explicit",
        requested_base="main",
        resolved_base="base-sha",
        merge_base="merge-sha",
        head="head-sha",
        changed_files=("addons/unsafe/file.py",),
        modules=(),
        ignored_paths=(),
        unmapped_paths=("addons/unsafe/file.py",),
    )
    with (
        patch(
            "odoo_instance_sdk.commands.test.cli_context.ready_instance",
            return_value=_resolved_context(env, instance),
        ),
        patch("odoo_instance_sdk.commands.test.resolve_changed_selection", return_value=plan),
        patch("odoo_instance_sdk.commands.test.preflight_installed_modules") as preflight,
        patch("odoo_instance_sdk.commands.test.run_odoo_tests_command") as runner,
    ):
        result = CliRunner().invoke(cli, ["test", "--changed", "--format", "toon"])

    assert result.exit_code == 1
    assert "addons/unsafe/file.py" in result.stdout
    preflight.assert_not_called()
    runner.assert_not_called()


def test_changed_git_failure_returns_partial_sanitized_provenance(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    instance = _instance(tmp_path)
    plan = _ChangedSelection(
        base_source="explicit",
        requested_base="origin/dev",
        resolved_base=None,
        merge_base=None,
        head=None,
        changed_files=(),
        modules=(),
        ignored_paths=(),
        unmapped_paths=(),
        test_tags=None,
    )
    with (
        patch(
            "odoo_instance_sdk.commands.test.cli_context.ready_instance",
            return_value=_resolved_context(env, instance),
        ),
        patch(
            "odoo_instance_sdk.commands.test.resolve_changed_selection",
            side_effect=_ChangedSelectionError(
                "git failed password='secret' /private/runtime/git.log",
                plan,
            ),
        ),
    ):
        result = CliRunner().invoke(
            cli,
            ["test", "--changed", "--base", "origin/dev", "--format", "json"],
        )

    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)["result"]
    assert payload["requested_base"] == "origin/dev"
    assert payload["resolved_base"] is None
    assert payload["changed_files"] == []
    assert "secret" not in result.stderr
    assert "/private/runtime/git.log" not in result.stderr


def test_module_alias_deduplicates_and_sorts_before_typed_preflight(tmp_path: Path) -> None:
    _addon(tmp_path, "sale")
    _addon(tmp_path, "stock")
    instance = _instance(tmp_path)
    typed = OdooTestResult(
        counts={"tests": 1, "successful": 1, "failed": 0, "errors": 0, "skipped": 0},
        failures=False,
        zero_tests=False,
        exit_code=0,
    )
    selection = resolve_module_test_selection(
        tmp_path,
        instance.config.start_config,
        ("stock", "sale", "stock"),
        "/sale,/stock",
    )
    executed_spec = OdooTestSpec(modules=("sale", "stock"), test_tags="/sale,/stock")
    with (
        patch("odoo_instance_sdk.commands.test.preflight_installed_modules") as preflight,
        patch(
            "odoo_instance_sdk.commands.test.run_odoo_tests_command",
            return_value=_result_command((typed, None)),
        ) as runner,
    ):
        result, diagnostic = run_module_tests(
            cast("OdooInstance", instance),
            selection,
            executed_spec,
            http_interface="127.0.0.1",
            http_port=18069,
        )

    assert diagnostic is None
    assert result.exit_code == 0
    assert result.counts["tests"] == 1
    preflight.assert_called_once_with(instance, ("sale", "stock"))
    runner_spec = runner.call_args.args[1]
    assert runner_spec is executed_spec
    assert runner_spec.modules == ("sale", "stock")


def test_module_alias_projects_registered_worktree_selection_provenance(tmp_path: Path) -> None:
    _addon(tmp_path, "sale")
    env = _environment(tmp_path)
    instance = _instance(tmp_path)
    typed = OdooTestResult(
        counts={"tests": 1, "successful": 1, "failed": 0, "errors": 0, "skipped": 0},
        failures=False,
        zero_tests=False,
        exit_code=0,
    )
    with (
        patch(
            "odoo_instance_sdk.cli.cli_context.ready_instance",
            return_value=_resolved_context(env, instance),
        ),
        patch(
            "odoo_instance_sdk.commands.module.run_odoo_tests_command",
            return_value=_result_command((typed, None)),
        ) as runner,
        patch(
            "odoo_instance_sdk.commands.module.project_execution_result",
            wraps=project_execution_result,
        ) as projector,
    ):
        result = CliRunner().invoke(
            cli,
            [
                "module",
                "test",
                "sale",
                "--test-tags",
                "/sale",
                "--format",
                "json",
            ],
        )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)["result"]
    assert payload["selection"] == {
        "kind": "module",
        "value": "sale",
        "module_path": str(tmp_path / "addons" / "sale"),
        "file_path": None,
    }
    runner.assert_called_once()
    executed_spec = runner.call_args.args[1]
    assert executed_spec.modules == ("sale",)
    projector.assert_called_once()
    assert projector.call_args.args[2] is executed_spec


@pytest.mark.parametrize("owner_kind", ["environment", "project"])
@pytest.mark.parametrize("mode", ["rich", "json", "toon"])
@pytest.mark.parametrize("alias", [False, True])
def test_direct_and_module_test_share_owner_and_format_contracts(
    tmp_path: Path,
    owner_kind: str,
    mode: str,
    alias: bool,
) -> None:
    source: object = (
        ProjectConfig(
            repository_root=tmp_path,
            python=sys.executable,
            odoo_bin=Path(sys.executable),
        )
        if owner_kind == "project"
        else _environment(tmp_path)
    )
    instance = _instance(tmp_path)
    selection = SimpleNamespace(
        modules=("sale",),
        test_tags="/sale",
        provenance=SimpleNamespace(
            kind="module",
            value="sale",
            module_path=tmp_path / "addons" / "sale",
            file_path=None,
        ),
    )
    typed = OdooTestResult(
        counts={"tests": 1, "successful": 1, "failed": 0, "errors": 0, "skipped": 0},
        failures=False,
        zero_tests=False,
        exit_code=0,
    )
    with (
        patch(
            "odoo_instance_sdk.cli.cli_context.ready_instance",
            return_value=_resolved_context(source, instance),
        ),
        patch("odoo_instance_sdk.cli.resolve_module_test_selection", return_value=(selection,)),
        patch("odoo_instance_sdk.commands.test.resolve_test_selection", return_value=selection),
        patch(
            "odoo_instance_sdk.commands.test.preflight_installed_modules",
            return_value=None,
        ),
        patch(
            "odoo_instance_sdk.commands.test.run_odoo_tests_command",
            return_value=_result_command((typed, None)),
        ),
        patch(
            "odoo_instance_sdk.commands.module.run_odoo_tests_command",
            return_value=_result_command((typed, None)),
        ),
    ):
        args = ["module", "test", "sale", "--test-tags", "/sale"] if alias else ["test", "sale"]
        result = CliRunner().invoke(cli, [*args, "--format", mode])

    assert result.exit_code == 0, result.output
    if mode == "rich":
        assert "Owner" in result.output
        assert owner_kind in result.output
        return
    payload = _decode_test_document(result.stdout, mode)["result"]
    assert isinstance(payload, dict)
    assert payload["owner_kind"] == owner_kind
    assert payload["environment_id"] == ("env-1" if owner_kind == "environment" else None)
    assert payload["environment_name"] == ("demo" if owner_kind == "environment" else None)
    assert payload["selection"]["kind"] == "module"
    assert payload["modules"] == ["sale"]
    assert payload["test_tags"] == "/sale"


@pytest.mark.parametrize(
    ("counts", "diagnostic"),
    [
        pytest.param(
            {"tests": 1, "successful": 0, "failed": 1, "errors": 0, "skipped": 0},
            "native failure diagnostic",
            id="failure",
        ),
        pytest.param(
            {"tests": 1, "successful": 0, "failed": 0, "errors": 1, "skipped": 0},
            "native error diagnostic",
            id="error",
        ),
    ],
)
def test_test_commands_serialize_native_failure_and_error_results(
    tmp_path: Path, counts: dict[str, int], diagnostic: str
) -> None:
    _addon(tmp_path, "sale")
    env = _environment(tmp_path)
    instance = _instance(tmp_path)
    selection = SimpleNamespace(
        modules=("sale",),
        test_tags="/sale",
        provenance=SimpleNamespace(
            kind="module",
            value="sale",
            module_path=tmp_path / "addons" / "sale",
            file_path=None,
        ),
    )
    typed = OdooTestResult(counts=counts, failures=True, zero_tests=False, exit_code=1)
    command = _result_command((typed, diagnostic))

    with (
        patch(
            "odoo_instance_sdk.cli.cli_context.ready_instance",
            return_value=_resolved_context(env, instance),
        ),
        patch("odoo_instance_sdk.cli.resolve_module_test_selection", return_value=(selection,)),
        patch("odoo_instance_sdk.commands.test.resolve_test_selection", return_value=selection),
        patch("odoo_instance_sdk.commands.test.preflight_installed_modules"),
        patch("odoo_instance_sdk.commands.test.run_odoo_tests_command", return_value=command),
        patch("odoo_instance_sdk.commands.module.run_odoo_tests_command", return_value=command),
    ):
        direct = CliRunner().invoke(cli, ["test", "sale", "--tags", "/sale", "--format", "json"])
        alias = CliRunner().invoke(
            cli,
            ["module", "test", "sale", "--test-tags", "/sale", "--format", "json"],
        )

    assert direct.exit_code == alias.exit_code == 1
    direct_result = json.loads(direct.stdout)["result"]
    alias_result = json.loads(alias.stdout)["result"]
    for payload in (direct_result, alias_result):
        assert payload["counts"] == counts
        assert payload["failures"] is True
        assert payload["exit_code"] == 1
    assert direct_result["counts"] == alias_result["counts"]
    assert direct_result["failures"] == alias_result["failures"]
    assert diagnostic in direct.stderr
    assert diagnostic in alias.stderr
