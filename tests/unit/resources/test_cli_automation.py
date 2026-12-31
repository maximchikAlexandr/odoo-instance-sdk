from __future__ import annotations

import ast
import base64
import io
import json
import shutil
import socket
import struct
import textwrap
from contextlib import redirect_stdout
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock, patch

import pytest

from odoo_instance_sdk.cli import _shell_payload, cli
from odoo_instance_sdk.exceptions import ConfigError
from odoo_instance_sdk.execution import Command, ExecutionPlan
from odoo_instance_sdk.internal.address import AddressState
from odoo_instance_sdk.internal.automation import (
    _update_modules_source,
    eval_expression,
    exec_script,
    export_translations,
    list_modules,
    plan_module_update,
    run_odoo_tests,
    update_modules,
    verify_deps,
)
from odoo_instance_sdk.internal.server import _build_shell_wrapper, parse_payload
from odoo_instance_sdk.models import (
    CommandResult,
    OdooTestProfile,
    OdooTestProfileEntry,
    OdooTestSpec,
)
from odoo_instance_sdk.resources.environment import (
    EnvironmentCheckoutOptions,
    EnvironmentDatabaseMode,
)

if TYPE_CHECKING:
    from odoo_instance_sdk import OdooClient
    from odoo_instance_sdk.execution import JsonValue
    from odoo_instance_sdk.resources.instance import OdooInstance


def _payload_stdout(payload: dict[str, Any], nonce: str = "deadbeefdeadbeef") -> str:
    marker_open = f"__ODCLI_PAYLOAD__{nonce}__"
    marker_close = f"__END_PAYLOAD__{nonce}__"
    return f"noise\n{marker_open} {json.dumps(payload)} {marker_close}\nmore\n"


def _command_result(
    value: CommandResult, nonce: str = "deadbeefdeadbeef"
) -> Command[CommandResult]:
    from odoo_instance_sdk.internal.proc import PreparedStep, RecordingExecutor

    step = PreparedStep(step_id="instance.shell_script", argv=("odoo",), wrapper_nonce=nonce)
    return Command.create(
        ExecutionPlan(steps=(step.public_projection(),)),
        lambda context: context.process(step.step_id),
        (step,),
        executor=RecordingExecutor(results={step.step_id: value}),
    )


def _make_instance(tmp_path: Path) -> OdooInstance:
    from odoo_instance_sdk import OdooClient, OdooClientConfig

    client = OdooClient(config=OdooClientConfig(executable="odoo"))
    cfg = tmp_path / "odoo.conf"
    cfg.write_text(
        "[options]\nhttp_port = 8069\nhttp_interface = 127.0.0.1\n"
        f"addons_path = {tmp_path / 'wt'}\nadmin_passwd = x\n"
    )
    return client.instance.from_config(cfg)


def _stub_run_shell_script(
    payload: dict[str, Any] | None = None,
    *,
    returncode: int = 0,
    stderr_override: str = "",
    stdout_override: str | None = None,
    captured_source: list[str] | None = None,
    captured_argv: list[list[str]] | None = None,
    captured_commit: list[bool] | None = None,
) -> Any:
    def _impl(
        self: Any,
        source: str,
        *,
        argv: tuple[str, ...] = (),
        timeout: float | None = None,
        commit: bool = False,
        **kwargs: Any,
    ) -> Command[CommandResult | Any]:
        if captured_source is not None:
            captured_source.append(source)
        if captured_argv is not None:
            captured_argv.append(list(argv))
        if captured_commit is not None:
            captured_commit.append(commit)
        if stdout_override is not None:
            result = CommandResult(
                args=[],
                returncode=returncode,
                stdout=stdout_override,
                stderr=stderr_override,
                duration=0.0,
            )
        else:
            out = _payload_stdout(payload or {})
            if (
                kwargs.get("result_converter") is not None
                and "_odcli_exports" in source
                and isinstance((payload or {}).get("result"), dict)
            ):
                out = _payload_stdout({"result": [(payload or {})["result"]]})
            result = CommandResult(
                args=[], returncode=returncode, stdout=out, stderr=stderr_override, duration=0.0
            )
        converter = kwargs.get("result_converter")
        value = converter(result) if converter is not None else result
        return _command_result(value)

    return _impl


class _ShellCursor:
    def __init__(
        self,
        *,
        commit_error: BaseException | None = None,
        rollback_error: BaseException | None = None,
    ) -> None:
        self.commit_error = commit_error
        self.rollback_error = rollback_error
        self.calls: list[str] = []
        self.writes = 0

    def commit(self) -> None:
        self.calls.append("commit")
        if self.commit_error is not None:
            raise self.commit_error

    def rollback(self) -> None:
        self.calls.append("rollback")
        if self.rollback_error is not None:
            raise self.rollback_error

    def write(self) -> None:
        self.writes += 1


class _ShellEnvironment:
    def __init__(self, cursor: _ShellCursor) -> None:
        self.cr = cursor


class TestEvalScalar:
    def test_eval_returns_scalar(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        with patch.object(
            type(inst),
            "run_shell_script_command",
            _stub_run_shell_script({"ok": True, "commit": False, "result": 2}),
        ):
            outcome = eval_expression(inst, "1+1")
        assert outcome.payload is not None
        assert outcome.payload["result"] == 2


class TestEvalRecordset:
    def test_eval_recordset_summary(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        summary = {"model": "res.users", "ids": [1, 7], "count": 2}
        with patch.object(
            type(inst),
            "run_shell_script_command",
            _stub_run_shell_script({"ok": True, "commit": False, "result": summary}),
        ):
            outcome = eval_expression(inst, "env['res.users'].search([])")
        assert outcome.payload is not None
        assert outcome.payload["result"] == summary


class TestEvalUnknownObject:
    def test_eval_unknown_bounded_repr(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        sanitized = "<SomeObject object at 0x1>"
        with patch.object(
            type(inst),
            "run_shell_script_command",
            _stub_run_shell_script({"ok": True, "commit": False, "result": sanitized}),
        ):
            outcome = eval_expression(inst, "object()")
        assert outcome.payload is not None
        assert outcome.payload["result"] == sanitized


class TestExec:
    def test_exec_file_argv(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        captured: list[list[str]] = []
        script = tmp_path / "script.py"
        script.write_text("print('hi')\n")
        with patch.object(
            type(inst),
            "run_shell_script_command",
            _stub_run_shell_script({"ok": True, "commit": False}, captured_argv=captured),
        ):
            outcome = exec_script(inst, script.read_text(), argv=("arg1", "arg2"))
        assert outcome.returncode == 0
        assert captured[0] == ["arg1", "arg2"]

    def test_exec_stdin_dash(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        captured: list[str] = []
        with patch.object(
            type(inst),
            "run_shell_script_command",
            _stub_run_shell_script({"ok": True, "commit": False}, captured_source=captured),
        ):
            exec_script(inst, "x = 1\n")
        assert captured[0] == "x = 1\n"


class TestModuleList:
    def test_module_list(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        payload = {
            "ok": True,
            "commit": False,
            "result": [
                {"name": "base", "state": "installed", "installed_version": "19.0"},
                {"name": "sale", "state": "installed", "installed_version": "19.0"},
            ],
        }
        with patch.object(type(inst), "run_shell_script_command", _stub_run_shell_script(payload)):
            records = list_modules(inst, state="installed")
        assert [r.name for r in records] == ["base", "sale"]
        assert all(r.state == "installed" for r in records)


class TestModuleUpdate:
    def test_update_source_decodes_requested_names_to_a_real_list(self) -> None:
        source = _update_modules_source(("sale", "stock"))

        class FakeModules:
            domain: list[tuple[str, str, object]] | None = None

            def search(self, domain: list[tuple[str, str, object]]) -> FakeModules:
                self.domain = domain
                return self

            def button_immediate_upgrade(self) -> None:
                return None

            def mapped(self, _field: str) -> list[str]:
                return ["sale", "stock"]

        class FakeEnvironment:
            def __init__(self) -> None:
                self.modules = FakeModules()

            def __getitem__(self, model: str) -> FakeModules:
                assert model == "ir.module.module"
                return self.modules

        environment = FakeEnvironment()
        namespace: dict[str, Any] = {"env": environment}
        exec(source, namespace)

        assert environment.modules.domain is not None
        assert environment.modules.domain[0][2] == ["sale", "stock"]
        assert type(environment.modules.domain[0][2]) is list

    def test_empty_selection_is_rejected_before_spawn(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        with (
            patch.object(type(inst), "run_shell_script_command") as read_shell,
            patch.object(type(inst), "_shell_script_command") as write_shell,
            pytest.raises(ConfigError, match="at least one module"),
        ):
            update_modules(inst, ())
        read_shell.assert_not_called()
        write_shell.assert_not_called()

    @pytest.mark.parametrize("updated", [[], ["sale"]])
    def test_incomplete_updated_result_is_not_success(
        self, tmp_path: Path, updated: list[str]
    ) -> None:
        inst = _make_instance(tmp_path)
        installed = {
            "result": [
                {"name": "sale", "state": "installed"},
                {"name": "stock", "state": "installed"},
            ]
        }
        upgrade = {"result": {"updated": updated}}
        with (
            patch.object(type(inst), "run_shell_script_command", _stub_run_shell_script(installed)),
            patch.object(type(inst), "_shell_script_command", _stub_run_shell_script(upgrade)),
            pytest.raises(ConfigError, match="did not confirm all requested modules"),
        ):
            update_modules(inst, ("sale", "stock"))

    def test_update_does_not_reacquire_its_own_environment_lock(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        from odoo_instance_sdk.internal.locks import environment_lock_path

        inst._artifact_lock_path = environment_lock_path("update-no-self-conflict")
        list_payload = {"result": [{"name": "comerta_base", "state": "installed"}]}
        upgrade_payload = {"result": {"updated": ["comerta_base"]}}
        with (
            patch.object(
                type(inst), "run_shell_script_command", _stub_run_shell_script(list_payload)
            ),
            patch.object(
                type(inst), "_shell_script_command", _stub_run_shell_script(upgrade_payload)
            ),
        ):
            assert update_modules(inst, ("comerta_base",), env_id="update-no-self-conflict").payload

    def test_dry_run_plan(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        payload = {
            "ok": True,
            "commit": False,
            "result": [
                {"name": "comerta_base", "state": "installed"},
            ],
        }
        with patch.object(type(inst), "run_shell_script_command", _stub_run_shell_script(payload)):
            plan = plan_module_update(inst, ("comerta_base",))
        assert plan.modules == ["comerta_base"]
        assert plan.not_installed == []

    def test_yes_executes_upgrade(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        list_payload = {
            "ok": True,
            "commit": False,
            "result": [{"name": "comerta_base", "state": "installed"}],
        }
        upgrade_payload = {
            "ok": True,
            "commit": True,
            "result": {"updated": ["comerta_base"]},
        }
        payloads = iter([list_payload, upgrade_payload])

        def _impl(
            self: Any,
            source: str,
            *,
            argv: tuple[str, ...] = (),
            timeout: float | None = None,
            commit: bool = False,
            **kwargs: Any,
        ) -> Command[CommandResult]:
            result = CommandResult(
                args=[],
                returncode=0,
                stdout=_payload_stdout(next(payloads)),
                stderr="",
                duration=0.0,
            )
            converter = kwargs.get("result_converter")
            value = converter(result) if converter is not None else result
            return Command.create(ExecutionPlan(), lambda _context: value)

        with (
            patch.object(type(inst), "_shell_script_command", _impl),
        ):
            outcome = update_modules(inst, ("comerta_base",), env_id="env-1")
        assert outcome.payload is not None
        payload = cast("dict[str, dict[str, list[str]]]", outcome.payload)
        assert payload["result"]["updated"] == ["comerta_base"]

    def test_not_installed_errors(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        payload = {"ok": True, "commit": False, "result": []}
        with (
            patch.object(type(inst), "_shell_script_command", _stub_run_shell_script(payload)),
            pytest.raises(ConfigError, match="not installed"),
        ):
            update_modules(inst, ("missing_mod",), env_id="env-1")


class TestOdooTestRunner:
    @pytest.mark.parametrize(
        ("report", "expected"),
        [
            pytest.param(
                {"testsRun": 1, "failures_count": 1, "errors_count": 0, "skipped": 0},
                {"tests": 1, "successful": 0, "failed": 1, "errors": 0, "skipped": 0},
                id="odoo19-failure",
            ),
            pytest.param(
                {"testsRun": 1, "failures_count": 0, "errors_count": 1, "skipped": 0},
                {"tests": 1, "successful": 0, "failed": 0, "errors": 1, "skipped": 0},
                id="odoo19-error",
            ),
            pytest.param(
                {"testsRun": 3, "failures_count": 1, "errors_count": 1, "skipped": 0},
                {"tests": 3, "successful": 1, "failed": 1, "errors": 1, "skipped": 0},
                id="odoo19-mixed",
            ),
            pytest.param(
                {"testsRun": 1, "failures_count": 0, "errors_count": 0, "skipped": 0},
                {"tests": 1, "successful": 1, "failed": 0, "errors": 0, "skipped": 0},
                id="odoo19-pass-only",
            ),
            pytest.param(
                {
                    "testsRun": 5,
                    "failures_count": 1,
                    "failures": ["legacy failure", "ignored by precedence"],
                    "tests_failed": 3,
                    "errors_count": 2,
                    "errors": ["ignored by precedence"],
                    "tests_errors": 4,
                    "skipped": 0,
                },
                {"tests": 5, "successful": 2, "failed": 1, "errors": 2, "skipped": 0},
                id="odoo19-fields-take-precedence",
            ),
            pytest.param(
                {"testsRun": 5, "failures": 2, "errors": ["error one"], "skipped": ["skipped"]},
                {"tests": 5, "successful": 1, "failed": 2, "errors": 1, "skipped": 1},
                id="legacy-integer-and-list-fallbacks",
            ),
            pytest.param(
                {"testsRun": 0, "failures_count": 0, "errors_count": 0, "skipped": ["skipped"]},
                {"tests": 0, "successful": 0, "failed": 0, "errors": 0, "skipped": 1},
                id="zero-tests-and-skipped-preserved",
            ),
        ],
    )
    def test_generated_runner_normalizes_native_report_shapes(
        self, report: dict[str, object], expected: dict[str, int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import sys
        from types import ModuleType, SimpleNamespace

        from odoo_instance_sdk.internal.automation import _test_runner_source

        calls: list[tuple[object, dict[str, object]]] = []
        config: dict[str, int] = {}
        shell = ModuleType("odoo.tests.shell")
        native_report = SimpleNamespace(**report)

        def run_tests(env: object, **kwargs: object) -> object:
            calls.append((env, kwargs))
            return native_report

        shell.run_tests = run_tests  # type: ignore[attr-defined]
        odoo = ModuleType("odoo")
        odoo.__path__ = []
        tools = ModuleType("odoo.tools")
        tools.config = config  # type: ignore[attr-defined]
        tests = ModuleType("odoo.tests")
        tests.__path__ = []
        tests.shell = shell  # type: ignore[attr-defined]
        odoo.tools = tools  # type: ignore[attr-defined]
        odoo.tests = tests  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "odoo", odoo)
        monkeypatch.setitem(sys.modules, "odoo.tools", tools)
        monkeypatch.setitem(sys.modules, "odoo.tests", tests)
        monkeypatch.setitem(sys.modules, "odoo.tests.shell", shell)

        namespace = {"env": object()}
        exec(_test_runner_source(("sale",), "/sale", True), namespace)

        assert namespace["result"] == expected
        assert calls == [
            (namespace["env"], {"test_tags": "/sale", "modules": ("sale",), "reload_tests": True})
        ]
        assert config == {"workers": 0}

    def test_native_counts_and_single_locked_shell_call(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        payload = {
            "ok": True,
            "commit": False,
            "result": {
                "tests": 7,
                "successful": 3,
                "failed": 1,
                "errors": 2,
                "skipped": 1,
            },
        }
        captured_source: list[str] = []
        captured_commit: list[bool] = []
        with (
            patch.object(
                type(inst),
                "_shell_script_command",
                _stub_run_shell_script(
                    payload,
                    captured_source=captured_source,
                    captured_commit=captured_commit,
                ),
            ),
            patch(
                "odoo_instance_sdk.internal.automation.probe_address",
                return_value=AddressState.FREE,
            ),
        ):
            result, diagnostic = run_odoo_tests(
                inst,
                OdooTestSpec(
                    modules=("sale", "stock"),
                    test_tags="/sale,/stock",
                    reload_tests=True,
                ),
                http_interface="127.0.0.1",
                http_port=18080,
            )

        assert diagnostic is None
        assert result.counts == {
            "tests": 7,
            "successful": 3,
            "failed": 1,
            "errors": 2,
            "skipped": 1,
        }
        assert result.failures is True
        assert result.zero_tests is False
        assert result.exit_code == 1
        assert len(captured_source) == 1
        assert captured_commit == [False]
        assert captured_source[0].count("_odcli_run_tests(") == 1
        assert "_odcli_config['workers'] = 0" in captured_source[0]
        calls = [
            node
            for node in ast.walk(ast.parse(captured_source[0]))
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_odcli_run_tests"
        ]
        assert len(calls) == 1
        arguments = {
            keyword.arg: ast.literal_eval(keyword.value)
            for keyword in calls[0].keywords
            if keyword.arg is not None
        }
        assert arguments == {
            "modules": ("sale", "stock"),
            "test_tags": "/sale,/stock",
            "reload_tests": True,
        }
        assert type(arguments["modules"]) is tuple
        assert type(arguments["test_tags"]) is str
        assert type(arguments["reload_tests"]) is bool

    def test_native_profile_maps_one_runner_stats_in_stable_order(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        payload = {
            "result": {
                "tests": 2,
                "successful": 2,
                "failed": 0,
                "errors": 0,
                "skipped": 0,
                "profile": [
                    {"test_id": "test_b", "duration": 1.0, "query_count": 3},
                    {"test_id": "test_c", "duration": 2.0, "query_count": 4},
                    {"test_id": "test_a", "duration": 1.0, "query_count": 5},
                ],
            }
        }
        source: list[str] = []
        with (
            patch.object(
                type(inst),
                "_shell_script_command",
                _stub_run_shell_script(payload, captured_source=source),
            ),
            patch(
                "odoo_instance_sdk.internal.automation.probe_address",
                return_value=AddressState.FREE,
            ),
        ):
            result, diagnostic = run_odoo_tests(
                inst,
                OdooTestSpec(modules=("sale",), test_tags="/sale", profile=True),
                http_interface="127.0.0.1",
                http_port=18087,
            )

        assert diagnostic is None
        assert result.profile == OdooTestProfile(
            total_duration=4.0,
            total_query_count=12,
            entries=(
                OdooTestProfileEntry(test_id="test_c", duration=2.0, query_count=4),
                OdooTestProfileEntry(test_id="test_a", duration=1.0, query_count=5),
                OdooTestProfileEntry(test_id="test_b", duration=1.0, query_count=3),
            ),
        )
        assert source[0].count("_odcli_run_tests(") == 1
        assert "getattr(_r, 'stats', None)" in source[0]
        assert "odoo.tests.stats" in source[0]

    @pytest.mark.parametrize(
        "stats",
        [
            None,
            [{"test_id": "", "duration": 1.0, "query_count": 1}],
            [{"test_id": "test_a", "duration": float("nan"), "query_count": 1}],
            [{"test_id": "test_a", "duration": 1.0, "query_count": True}],
        ],
    )
    def test_invalid_native_profile_fails_closed(self, tmp_path: Path, stats: Any) -> None:
        inst = _make_instance(tmp_path)
        payload = {
            "result": {
                "tests": 1,
                "successful": 1,
                "failed": 0,
                "errors": 0,
                "skipped": 0,
                "profile": stats,
            }
        }
        with (
            patch.object(type(inst), "_shell_script_command", _stub_run_shell_script(payload)),
            patch(
                "odoo_instance_sdk.internal.automation.probe_address",
                return_value=AddressState.FREE,
            ),
            pytest.raises(ConfigError, match="native Odoo test stats are invalid"),
        ):
            run_odoo_tests(
                inst,
                OdooTestSpec(modules=("sale",), test_tags="/sale", profile=True),
                http_interface="127.0.0.1",
                http_port=18088,
            )

    @pytest.mark.parametrize("profile", [False, True])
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
    def test_native_failure_and_error_counts_drive_sdk_result_with_optional_profile(
        self,
        tmp_path: Path,
        counts: dict[str, int],
        diagnostic: str,
        profile: bool,
    ) -> None:
        inst = _make_instance(tmp_path)
        payload = {"result": {**counts, "profile": []}}
        with (
            patch.object(
                type(inst),
                "_shell_script_command",
                _stub_run_shell_script(payload, stderr_override=diagnostic),
            ),
            patch(
                "odoo_instance_sdk.internal.automation.probe_address",
                return_value=AddressState.FREE,
            ),
        ):
            result, stderr = run_odoo_tests(
                inst,
                OdooTestSpec(modules=("sale",), test_tags="/sale", profile=profile),
                http_interface="127.0.0.1",
                http_port=18084,
            )

        assert result.counts == counts
        assert result.failures is True
        assert result.exit_code == 1
        assert stderr == diagnostic
        if profile:
            assert result.profile == OdooTestProfile(
                total_duration=0, total_query_count=0, entries=()
            )
        else:
            assert result.profile is None

    @pytest.mark.parametrize("allow_empty, expected_exit", [(False, 1), (True, 0)])
    def test_native_zero_tests_respects_allow_empty(
        self, tmp_path: Path, allow_empty: bool, expected_exit: int
    ) -> None:
        inst = _make_instance(tmp_path)
        payload = {"result": {"tests": 0, "successful": 0, "failed": 0, "errors": 0, "skipped": 0}}
        with (
            patch.object(type(inst), "_shell_script_command", _stub_run_shell_script(payload)),
            patch(
                "odoo_instance_sdk.internal.automation.probe_address",
                return_value=AddressState.FREE,
            ),
        ):
            result, diagnostic = run_odoo_tests(
                inst,
                OdooTestSpec(modules=("sale",), test_tags="/sale", allow_empty=allow_empty),
                http_interface="127.0.0.1",
                http_port=18081,
            )
        assert result.zero_tests is True
        assert result.exit_code == expected_exit
        assert diagnostic is None

    def test_process_failure_returns_sanitized_stderr_diagnostic(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        with (
            patch.object(
                type(inst),
                "_shell_script_command",
                _stub_run_shell_script(
                    returncode=2,
                    stderr_override="password='secret' token=hidden /private/runtime/odoo.log",
                ),
            ),
            patch(
                "odoo_instance_sdk.internal.automation.probe_address",
                return_value=AddressState.FREE,
            ),
        ):
            result, diagnostic = run_odoo_tests(
                inst,
                OdooTestSpec(modules=("sale",), test_tags="/sale"),
                http_interface="127.0.0.1",
                http_port=18082,
            )
        assert result.exit_code == 1
        assert diagnostic is not None
        assert "secret" not in diagnostic
        assert "hidden" not in diagnostic
        assert "/private/runtime/odoo.log" not in diagnostic

    def test_exit_uses_native_counts_not_log_words(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        payload = {"result": {"tests": 2, "successful": 2, "failed": 0, "errors": 0, "skipped": 0}}
        with (
            patch.object(
                type(inst),
                "_shell_script_command",
                _stub_run_shell_script(payload, stderr_override="FAILED error 0 tests"),
            ),
            patch(
                "odoo_instance_sdk.internal.automation.probe_address",
                return_value=AddressState.FREE,
            ),
        ):
            result, diagnostic = run_odoo_tests(
                inst,
                OdooTestSpec(modules=("sale",), test_tags="/sale"),
                http_interface="127.0.0.1",
                http_port=18083,
            )
        assert result.exit_code == 0
        assert result.failures is False
        assert diagnostic is None

    def test_port_conflict_does_not_call_shell(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        with (
            patch.object(type(inst), "_shell_script_command") as runner,
            patch(
                "odoo_instance_sdk.internal.automation.probe_address",
                return_value=AddressState.OCCUPIED,
            ),
            pytest.raises(ConfigError, match="port occupied"),
        ):
            run_odoo_tests(
                inst,
                OdooTestSpec(modules=("sale",), test_tags="/sale"),
                http_interface="127.0.0.1",
                http_port=18084,
            )
        runner.assert_not_called()

    def test_unknown_port_probe_fails_closed_without_calling_shell(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        with (
            patch.object(type(inst), "_shell_script_command") as runner,
            patch(
                "odoo_instance_sdk.internal.automation.probe_address",
                return_value=AddressState.UNKNOWN,
            ),
            pytest.raises(ConfigError, match="port unknown"),
        ):
            run_odoo_tests(
                inst,
                OdooTestSpec(modules=("sale",), test_tags="/sale"),
                http_interface="127.0.0.1",
                http_port=18085,
            )
        runner.assert_not_called()

    def test_closed_accepted_port_allows_module_test_preflight(self, tmp_path: Path) -> None:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            client.connect(("127.0.0.1", port))
            accepted, _ = listener.accept()
            accepted.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            client.close()
            accepted.close()
            listener.close()
            inst = _make_instance(tmp_path)
            payload = {"result": {"tests": 1, "successful": 1, "failed": 0, "errors": 0}}
            with patch.object(type(inst), "_shell_script_command", _stub_run_shell_script(payload)):
                result, diagnostic = run_odoo_tests(
                    inst,
                    OdooTestSpec(modules=("sale",), test_tags="/sale"),
                    http_interface="127.0.0.1",
                    http_port=port,
                )
        finally:
            client.close()
            listener.close()

        assert diagnostic is None
        assert result.exit_code == 0
        assert result.zero_tests is False


class TestTranslationsExport:
    @pytest.mark.parametrize(
        ("module", "language"),
        [
            ("komfarm_data_exchange", "ru_RU"),
            ("komfarm_data_exchange", "__new__"),
            ("модуль_аптека", "be_BY"),
        ],
    )
    def test_generated_source_preserves_module_and_language(
        self, module: str, language: str
    ) -> None:
        from odoo_instance_sdk.internal.automation import _build_export_source

        assignments = "\n".join(
            line
            for line in _build_export_source(module, language).splitlines()
            if line.startswith(("_module = ", "_lang = "))
        )
        namespace: dict[str, str] = {}
        exec(assignments, {}, namespace)

        assert namespace == {"_module": module, "_lang": language}

    def test_generated_source_uses_odoo_19_export_wizard_contract(self) -> None:
        from odoo_instance_sdk.internal.automation import _build_export_source

        source = _build_export_source("komfarm_data_exchange", "ru_RU")

        assert "'lang': _lang" in source
        assert "_wiz.act_getfile()" in source
        assert "'filename': _wiz.name" in source
        assert "_b64.b64encode(_b64.b64decode(_wiz.data or b''))" in source
        assert "act_update" not in source

    def test_ru_ru_writes_ru_po(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        po_content = b'msgid ""\nmsgstr ""\n'
        payload = {
            "ok": True,
            "commit": False,
            "result": {
                "iso": "ru",
                "filename": "ru.po",
                "data": base64.b64encode(po_content).decode(),
                "module": "comerta_base",
                "installed": True,
                "lang": "ru_RU",
            },
        }
        worktree = tmp_path / "wt"
        (worktree / "comerta_base" / "i18n").mkdir(parents=True)
        (worktree / "comerta_base" / "__manifest__.py").write_text("{}")
        with patch.object(type(inst), "_shell_script_command", _stub_run_shell_script(payload)):
            results = export_translations(
                inst, ("comerta_base",), ("ru_RU",), worktree_root=worktree
            )
        assert len(results) == 1
        r = results[0]
        assert r.actual_filename == "ru.po"
        assert r.requested_lang == "ru_RU"
        assert r.path.name == "ru.po"
        assert r.path.read_bytes() == po_content

    def test_new_language_writes_module_pot(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        pot_content = b'msgid ""\nmsgstr ""\n'
        payload = {
            "ok": True,
            "commit": False,
            "result": {
                "iso": "__new__",
                "filename": "komfarm_data_exchange.pot",
                "data": base64.b64encode(pot_content).decode(),
                "module": "komfarm_data_exchange",
                "installed": True,
                "lang": "__new__",
            },
        }
        worktree = tmp_path / "wt"
        (worktree / "komfarm_data_exchange" / "i18n").mkdir(parents=True)
        (worktree / "komfarm_data_exchange" / "__manifest__.py").write_text("{}")
        with patch.object(type(inst), "_shell_script_command", _stub_run_shell_script(payload)):
            results = export_translations(
                inst,
                ("komfarm_data_exchange",),
                ("__new__",),
                worktree_root=worktree,
            )

        assert results[0].path.name == "komfarm_data_exchange.pot"
        assert results[0].path.read_bytes() == pot_content

    def test_containment_escape_rejected(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        payload = {
            "ok": True,
            "commit": False,
            "result": {
                "iso": "ru",
                "filename": "../../../../../../../etc/passwd",
                "data": base64.b64encode(b"x").decode(),
                "module": "comerta_base",
                "installed": True,
                "lang": "ru_RU",
            },
        }
        worktree = tmp_path / "wt"
        (worktree / "comerta_base" / "i18n").mkdir(parents=True)
        (worktree / "comerta_base" / "__manifest__.py").write_text("{}")
        with (
            patch.object(type(inst), "_shell_script_command", _stub_run_shell_script(payload)),
            pytest.raises(ConfigError, match="unexpected filename"),
        ):
            export_translations(inst, ("comerta_base",), ("ru_RU",), worktree_root=worktree)

    def test_atomic_write_preserves_mode(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        po_content = b"msgid x\n"
        payload = {
            "ok": True,
            "commit": False,
            "result": {
                "iso": "ru",
                "filename": "ru.po",
                "data": base64.b64encode(po_content).decode(),
                "module": "comerta_base",
                "installed": True,
                "lang": "ru_RU",
            },
        }
        worktree = tmp_path / "wt"
        i18n_dir = worktree / "comerta_base" / "i18n"
        i18n_dir.mkdir(parents=True)
        (worktree / "comerta_base" / "__manifest__.py").write_text("{}")
        existing = i18n_dir / "ru.po"
        existing.write_bytes(b"OLD")
        existing.chmod(0o640)
        with patch.object(type(inst), "_shell_script_command", _stub_run_shell_script(payload)):
            results = export_translations(
                inst, ("comerta_base",), ("ru_RU",), worktree_root=worktree
            )
        assert results[0].path.read_bytes() == po_content
        assert not results[0].path.with_suffix(".po.tmp").exists()

    def test_absent_module_is_rejected_before_creating_i18n(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        payload = {
            "result": {
                "iso": "ru",
                "filename": "ru.po",
                "data": base64.b64encode(b"x").decode(),
                "installed": True,
            }
        }
        worktree = tmp_path / "wt"
        worktree.mkdir()
        with (
            patch.object(type(inst), "_shell_script_command", _stub_run_shell_script(payload)),
            pytest.raises(ConfigError, match="absent"),
        ):
            export_translations(inst, ("not_local",), ("ru_RU",), worktree_root=worktree)
        assert not (worktree / "not_local" / "i18n").exists()

    def test_invalid_base64_is_rejected_before_writing(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        payload = {"result": {"iso": "ru", "filename": "ru.po", "data": "%%%", "installed": True}}
        target = tmp_path / "wt" / "comerta_base" / "i18n" / "ru.po"
        target.parent.mkdir(parents=True)
        (target.parent.parent / "__manifest__.py").write_text("{}")
        target.write_bytes(b"old")
        with (
            patch.object(type(inst), "_shell_script_command", _stub_run_shell_script(payload)),
            pytest.raises(ConfigError, match="invalid base64"),
        ):
            export_translations(inst, ("comerta_base",), ("ru_RU",), worktree_root=tmp_path / "wt")
        assert target.read_bytes() == b"old"

    def test_replace_failure_preserves_old_target_and_removes_temp(self, tmp_path: Path) -> None:
        inst = _make_instance(tmp_path)
        payload = {
            "result": {
                "iso": "ru",
                "filename": "ru.po",
                "data": base64.b64encode(b"new").decode(),
                "installed": True,
            }
        }
        target = tmp_path / "wt" / "comerta_base" / "i18n" / "ru.po"
        target.parent.mkdir(parents=True)
        (target.parent.parent / "__manifest__.py").write_text("{}")
        target.write_bytes(b"old")
        with (
            patch.object(type(inst), "_shell_script_command", _stub_run_shell_script(payload)),
            patch("pathlib.Path.replace", side_effect=OSError("replace denied")),
            pytest.raises(OSError, match="replace denied"),
        ):
            export_translations(inst, ("comerta_base",), ("ru_RU",), worktree_root=tmp_path / "wt")
        assert target.read_bytes() == b"old"
        assert not list(target.parent.glob(".ru.po.*.tmp"))


class TestDepsVerify:
    def test_explicit_python_uses_configured_uv_for_pip_check(self, tmp_path: Path) -> None:
        from odoo_instance_sdk.internal.automation import verify_deps_command
        from odoo_instance_sdk.internal.proc import RecordingExecutor

        python = tmp_path / "venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.write_text("")
        python.chmod(0o755)
        uv = tmp_path / "tools" / "uv"
        uv.parent.mkdir()
        uv.write_text("")
        uv.chmod(0o755)

        command = verify_deps_command(
            recorded_python=python,
            worktree_root=tmp_path,
            uv_executable=uv,
            executor=RecordingExecutor(),
        )

        assert command.plan.process_steps[0].argv == (
            str(uv),
            "pip",
            "check",
            "--python",
            str(python),
        )

    def test_uv_selector_uses_configured_uv_for_check_and_imports(self, tmp_path: Path) -> None:
        from odoo_instance_sdk.internal.automation import verify_deps_command

        uv = tmp_path / "tools" / "uv"
        uv.parent.mkdir()
        uv.write_text("")
        uv.chmod(0o755)
        worktree = tmp_path / "worktree"
        addon = worktree / "myaddon"
        addon.mkdir(parents=True)
        (addon / "__manifest__.py").write_text(
            "{'external_dependencies': {'python': ['requests']}}"
        )

        command = verify_deps_command(
            recorded_python="3.12",
            worktree_root=worktree,
            uv_executable=uv,
        )

        assert command.plan.process_steps[0].argv == (
            str(uv),
            "pip",
            "check",
            "--python",
            "3.12",
        )
        assert command.plan.process_steps[1].argv == (
            str(uv),
            "run",
            "--no-project",
            "--python",
            "3.12",
            "--",
            "python",
            "-c",
            "import requests",
        )

    @pytest.mark.skipif(shutil.which("uv") is None, reason="uv is required")
    def test_uv_selector_captures_native_argv_before_execution(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from odoo_instance_sdk.internal.automation import verify_deps_command

        resolver = MagicMock(side_effect=AssertionError("uv python find must not run"))
        monkeypatch.setattr(
            "odoo_instance_sdk.internal.server.run_command",
            resolver,
        )
        command = verify_deps_command(recorded_python="3.12", worktree_root=tmp_path)

        uv_path = shutil.which("uv")
        assert uv_path is not None
        assert command.plan.process_steps[0].step_id == "deps.verify.pip-check"
        assert command.plan.process_steps[0].argv[:6] == (
            str(Path(uv_path).absolute()),
            "pip",
            "check",
            "--python",
            "3.12",
        )
        assert all(
            step.step_id != "deps.verify.resolve-project-runtime" for step in command.plan.steps
        )
        resolver.assert_not_called()

    @pytest.mark.skipif(shutil.which("uv") is None, reason="uv is required")
    def test_uv_selector_executes_the_captured_probe_steps(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from odoo_instance_sdk.internal.automation import verify_deps_command
        from odoo_instance_sdk.internal.proc import PreparedStep, ProcessResult, RecordingExecutor

        worktree = tmp_path / "wt"
        manifest = worktree / "myaddon"
        manifest.mkdir(parents=True)
        (manifest / "__manifest__.py").write_text(
            "{'external_dependencies': {'python': ['requests']}}"
        )

        def result_for(step: object) -> ProcessResult:
            prepared = cast("PreparedStep", step)
            return ProcessResult(
                argv=prepared.argv,
                returncode=0,
                stdout="",
                stderr="",
                duration=0.0,
                cwd=prepared.cwd,
                environment=prepared.environment,
            )

        executor = RecordingExecutor(result_factory=result_for)

        command = verify_deps_command(
            recorded_python="3.12",
            worktree_root=worktree,
            executor=executor,
        )
        planned = command.plan.process_steps

        assert tuple(step.step_id for step in planned) == (
            "deps.verify.pip-check",
            "deps.verify.import.0",
        )
        uv_path = shutil.which("uv")
        assert uv_path is not None
        assert planned[1].argv[:8] == (
            str(Path(uv_path).absolute()),
            "run",
            "--no-project",
            "--python",
            "3.12",
            "--",
            "python",
            "-c",
        )
        command.run()
        from odoo_instance_sdk.internal.proc.redaction import project_process_step

        assert tuple(step.step_id for step in executor.executed) == tuple(
            step.step_id for step in planned
        )
        assert all(
            project_process_step(actual) == expected
            for actual, expected in zip(executor.executed, planned, strict=True)
        )

    def test_missing_import_reported(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        worktree = tmp_path / "wt"
        mod_dir = worktree / "myaddon"
        mod_dir.mkdir(parents=True)
        (mod_dir / "__manifest__.py").write_text(
            textwrap.dedent("""\
            {
                'name': 'myaddon',
                'external_dependencies': {
                    'python': ['requests'],
                },
            }
            """)
        )
        fake_py = tmp_path / "fakepython"
        fake_py.write_text("#!/bin/sh\nexit 1\n")
        fake_py.chmod(0o755)

        from odoo_instance_sdk.internal.proc import ProcessResult

        def fake_execute(
            _executor: Any,
            step: Any,
            *,
            observer: Any = None,
            observe_output: bool = False,
        ) -> ProcessResult:
            rc = 1 if "-c" in step.argv and "import requests" in " ".join(step.argv) else 0
            return ProcessResult(
                argv=step.argv,
                returncode=rc,
                stdout="",
                stderr="",
                duration=0.0,
                cwd=step.cwd,
                environment=step.environment,
            )

        monkeypatch.setattr(
            "odoo_instance_sdk.internal.proc.run.SubprocessExecutor.execute", fake_execute
        )
        result = verify_deps(recorded_python=fake_py, worktree_root=worktree, uv_executable="uv")
        assert any(
            item.module == "myaddon" and item.import_name == "requests"
            for item in result.missing_imports
        )

    @pytest.mark.parametrize(
        ("pip_check_ok", "missing_imports", "expected"),
        [
            (True, [], True),
            (False, [], False),
            (True, [{"module": "addon", "import": "missing"}], False),
            (False, [{"module": "addon", "import": "missing"}], False),
        ],
    )
    def test_success_predicate_requires_pip_and_imports(
        self,
        pip_check_ok: bool,
        missing_imports: list[dict[str, str]],
        expected: bool,
    ) -> None:
        from odoo_instance_sdk.models import DepsMissingImport, DepsVerifyResult

        result = DepsVerifyResult(
            pip_check_ok=pip_check_ok,
            missing_imports=tuple(
                DepsMissingImport(module=str(item["module"]), import_name=str(item["import"]))
                for item in missing_imports
            ),
        )
        assert result.ok is expected


class TestParsePayload:
    def test_auto_detect_nonce(self) -> None:
        stdout = _payload_stdout({"ok": True, "result": 42}, nonce="abcdef1234567890")
        payload = parse_payload(stdout)
        assert payload is not None
        assert payload["result"] == 42

    def test_explicit_nonce(self) -> None:
        stdout = _payload_stdout({"ok": True}, nonce="1234567890abcdef")
        payload = parse_payload(stdout, nonce="1234567890abcdef")
        assert payload is not None
        assert payload["ok"] is True

    def test_no_payload_returns_none(self) -> None:
        assert parse_payload("no markers here") is None

    def test_returns_payload_dict(self) -> None:
        stdout = _payload_stdout({"ok": True, "result": "x"})
        assert parse_payload(stdout) is not None


class TestShellWrapper:
    @staticmethod
    def _run(
        source: str,
        *,
        startup: str = "",
        commit: bool = False,
        env: Any = None,
    ) -> dict[str, Any]:
        output = io.StringIO()
        output.write(startup)
        try:
            with redirect_stdout(output):
                exec(
                    _build_shell_wrapper(source, [], commit=commit, nonce="abc123"),
                    {"env": env},
                )
        except BaseException:
            pass
        payload = parse_payload(output.getvalue(), nonce="abc123")
        assert payload is not None
        return payload

    def test_wrapper_emits_result_when_defined(self) -> None:
        wrapper = _build_shell_wrapper("result = 5\n", [], commit=False, nonce="abc123")
        assert "_odcli_serialize_result" in wrapper
        assert "'result'" in wrapper
        assert "__ODCLI_PAYLOAD__abc123__" in wrapper

    def test_wrapper_injects_source(self) -> None:
        wrapper = _build_shell_wrapper("x = 1\n", ["--y"], commit=True, nonce="z9")
        assert "x = 1" in wrapper
        assert '"--y"' in wrapper
        assert "True" in wrapper

    def test_wrapper_separates_scalar_result_and_multiline_unicode_output(self) -> None:
        payload = self._run(
            "print('\\u0434\\u043e\\n\\u043f\\u043e\\u0441\\u043b\\u0435')\nresult = 5\n"
        )

        assert payload["result"] == 5
        assert payload["user_stdout"] == "\u0434\u043e\n\u043f\u043e\u0441\u043b\u0435\n"
        assert payload["user_error"] is None
        assert payload["truncated"] is False

    def test_wrapper_keeps_print_only_result_null(self) -> None:
        payload = self._run("print('only output')\n")

        assert payload["result"] is None
        assert payload["user_stdout"] == "only output\n"

    def test_wrapper_retains_structured_user_error_after_long_startup_output(self) -> None:
        payload = self._run(
            "result = 1\nprint('before')\nraise ValueError('failure')\n",
            startup="startup log\n" * 10000,
        )

        assert payload["ok"] is False
        assert payload["result"] is None
        assert payload["user_stdout"] == "before\n"
        assert payload["user_error"] == {
            "type": "ValueError",
            "message": "failure",
            "source": {
                "file": "<odcli-shell-script>",
                "line": 3,
                "text": "raise ValueError('failure')",
            },
        }

    def test_wrapper_marks_bounded_user_output(self) -> None:
        payload = self._run("print('x' * 40000)\n")

        assert payload["truncated"] is True
        assert len(payload["user_stdout"]) == 32768

    def test_cli_payload_projection_redacts_result_and_user_output(self) -> None:
        value = CommandResult(
            args=[],
            returncode=0,
            stdout=_payload_stdout(
                {
                    "result": {"password": "secret", "safe": "ok"},
                    "user_stdout": "password=secret\n",
                    "user_error": {
                        "type": "ValueError",
                        "message": "password=secret",
                        "source": {"text": "token=secret"},
                    },
                    "truncated": False,
                }
            ),
            stderr="",
            duration=0.0,
        )

        payload = parse_payload(value.stdout, nonce="deadbeefdeadbeef")
        assert payload is not None
        projected = _shell_payload(payload)

        assert projected["result"] == {"password": "<redacted>", "safe": "ok"}
        assert projected["user_stdout"] == "password=<redacted>\n"
        assert projected["user_error"] == {
            "type": "ValueError",
            "message": "password=<redacted>",
            "source": {"text": "token=<redacted>"},
        }

    def test_cli_payload_projection_keeps_sanitized_transaction_failures(self) -> None:
        payload = cast(
            "dict[str, JsonValue]",
            {
                "ok": False,
                "commit": True,
                "transaction": "commit",
                "result": {"updated": 1},
                "user_stdout": "done\n",
                "user_error": None,
                "finalization_error": {
                    "type": "RuntimeError",
                    "message": "commit password=secret",
                },
                "truncated": False,
            },
        )

        projected = _shell_payload(payload)

        assert projected["transaction"] == "commit"
        assert projected["result"] == {"updated": 1}
        assert projected["finalization_error"] == {
            "type": "RuntimeError",
            "message": "commit password=<redacted>",
        }

    def test_cli_classifies_finalization_failure_separately(self) -> None:
        from odoo_instance_sdk.cli import _shell_failure

        value = CommandResult(
            args=[],
            returncode=1,
            stdout=_payload_stdout(
                {
                    "ok": False,
                    "transaction": "commit",
                    "result": {"updated": 1},
                    "user_stdout": "done\n",
                    "user_error": None,
                    "finalization_error": {
                        "type": "RuntimeError",
                        "message": "commit password=secret",
                    },
                    "truncated": False,
                }
            ),
            stderr="",
            duration=0.0,
        )

        failure = _shell_failure(value, "exec", parse_payload(value.stdout))

        assert failure.error_code == "exec_transaction_finalization_failed"
        assert str(failure) == "RuntimeError: commit password=<redacted>"
        assert failure.details is not None
        assert failure.details["transaction"] == "commit"
        finalization_error = failure.details["finalization_error"]
        assert isinstance(finalization_error, dict)
        assert finalization_error["message"] == "commit password=<redacted>"

    @pytest.mark.parametrize(
        ("commit", "method", "transaction"),
        [(True, "commit", "commit"), (False, "rollback", "rollback")],
    )
    def test_success_finalizes_requested_transaction(
        self, commit: bool, method: str, transaction: str
    ) -> None:
        cursor = _ShellCursor()
        payload = self._run("result = 7\n", commit=commit, env=_ShellEnvironment(cursor))

        assert payload["ok"] is True
        assert payload["transaction"] == transaction
        assert payload["user_error"] is None
        assert payload["finalization_error"] is None
        assert cursor.calls == [method]

    def test_user_failure_rolls_back_without_committing(self) -> None:
        cursor = _ShellCursor()
        payload = self._run(
            "env.cr.write()\nraise ValueError('user failed')\n",
            commit=True,
            env=_ShellEnvironment(cursor),
        )

        assert payload["ok"] is False
        assert payload["transaction"] == "rollback"
        assert payload["user_error"]["type"] == "ValueError"
        assert payload["finalization_error"] is None
        assert cursor.writes == 1
        assert cursor.calls == ["rollback"]

    def test_commit_failure_is_a_finalization_failure(self) -> None:
        cursor = _ShellCursor(commit_error=RuntimeError("commit password=secret"))
        payload = self._run("result = 'ok'\n", commit=True, env=_ShellEnvironment(cursor))

        assert payload["ok"] is False
        assert payload["user_error"] is None
        assert payload["finalization_error"]["type"] == "RuntimeError"
        assert payload["finalization_error"]["message"] == "<redacted>"
        assert cursor.calls == ["commit"]

    def test_rollback_failure_preserves_user_failure_and_finalization_detail(self) -> None:
        cursor = _ShellCursor(rollback_error=RuntimeError("rollback token=secret"))
        payload = self._run(
            "raise ValueError('user failed')\n",
            commit=True,
            env=_ShellEnvironment(cursor),
        )

        assert payload["ok"] is False
        assert payload["user_error"]["type"] == "ValueError"
        assert payload["finalization_error"]["type"] == "RuntimeError"
        assert payload["finalization_error"]["message"] == "<redacted>"
        assert cursor.calls == ["rollback"]

    def test_successful_non_commit_rollback_failure_is_finalization_failure(self) -> None:
        cursor = _ShellCursor(rollback_error=RuntimeError("rollback failed"))
        payload = self._run("result = 1\n", env=_ShellEnvironment(cursor))

        assert payload["ok"] is False
        assert payload["user_error"] is None
        assert payload["finalization_error"]["message"] == "rollback failed"
        assert cursor.calls == ["rollback"]


class TestCliEval:
    def test_cli_eval_json(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from click.testing import CliRunner

        from odoo_instance_sdk.resources.environment import checkout_execution as environment_module

        def deterministic_port(*_args: object, **_kwargs: object) -> int:
            return 18085

        monkeypatch.setattr(environment_module, "find_free_port", deterministic_port)

        opts = EnvironmentCheckoutOptions(
            python=str(fake_python),
            db_mode=EnvironmentDatabaseMode.SHARED,
            odoo_bin=fake_python.parent / "odoo-bin",
            source_database="comerta",
        )
        env = env_client.environments.checkout(project_manifest, "feat/eval-cli", options=opts)
        runner = CliRunner()
        with (
            patch("odoo_instance_sdk.commands.context.OdooClient", return_value=env_client),
            patch(
                "odoo_instance_sdk.resources.instance.OdooInstance.run_shell_script_command"
            ) as mock_run,
        ):
            mock_run.return_value = _command_result(
                CommandResult(
                    args=[],
                    returncode=0,
                    stdout=_payload_stdout({"ok": True, "commit": False, "result": 2}),
                    stderr="",
                    duration=0.0,
                )
            )
            result = runner.invoke(cli, ["--env", str(env.id), "eval", "1+1", "--format", "json"])
        assert result.exit_code == 0
        envelope = json.loads(result.output)
        assert envelope["ok"] is True
        assert envelope["data"]["result"] == 2

    def test_cli_eval_preserves_user_error_payload_and_nonzero_exit(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from click.testing import CliRunner

        from odoo_instance_sdk.resources.environment import checkout_execution as environment_module

        monkeypatch.setattr(environment_module, "find_free_port", lambda *_args, **_kwargs: 18086)
        opts = EnvironmentCheckoutOptions(
            python=str(fake_python),
            db_mode=EnvironmentDatabaseMode.SHARED,
            odoo_bin=fake_python.parent / "odoo-bin",
            source_database="comerta",
        )
        env = env_client.environments.checkout(project_manifest, "feat/eval-error", options=opts)
        with (
            patch("odoo_instance_sdk.commands.context.OdooClient", return_value=env_client),
            patch(
                "odoo_instance_sdk.resources.instance.OdooInstance.run_shell_script_command"
            ) as mock_run,
        ):
            mock_run.return_value = _command_result(
                CommandResult(
                    args=[],
                    returncode=1,
                    stdout=_payload_stdout(
                        {
                            "ok": False,
                            "result": None,
                            "user_stdout": "before\n",
                            "user_error": {
                                "type": "ValueError",
                                "message": "failure",
                                "source": {
                                    "file": "<odcli-shell-script>",
                                    "line": 1,
                                    "text": "raise ValueError('failure')",
                                },
                            },
                            "truncated": False,
                        }
                    ),
                    stderr="Traceback: startup noise",
                    duration=0.0,
                )
            )
            result = CliRunner().invoke(
                cli, ["--env", str(env.id), "eval", "1", "--format", "json"]
            )

        assert result.exit_code == 1
        envelope = json.loads(result.output)
        assert envelope["ok"] is False
        assert "result" not in envelope
        assert "data" not in envelope
        assert envelope["error"]["code"] == "eval_user_code_failed"
        assert set(envelope["error"]["details"]) == {
            "result",
            "user_stdout",
            "user_error",
            "truncated",
        }
        assert envelope["error"]["details"]["result"] is None
        assert envelope["error"]["details"]["user_stdout"] == "before\n"
        assert envelope["error"]["details"]["user_error"]["type"] == "ValueError"
        assert envelope["error"]["details"]["user_error"]["message"] == "failure"
        assert envelope["error"]["details"]["truncated"] is False

    def test_cli_eval_startup_failure_has_no_fabricated_details(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from click.testing import CliRunner

        from odoo_instance_sdk.resources.environment import checkout_execution as environment_module

        monkeypatch.setattr(environment_module, "find_free_port", lambda *_args, **_kwargs: 18087)
        opts = EnvironmentCheckoutOptions(
            python=str(fake_python),
            db_mode=EnvironmentDatabaseMode.SHARED,
            odoo_bin=fake_python.parent / "odoo-bin",
            source_database="comerta",
        )
        env = env_client.environments.checkout(project_manifest, "feat/eval-startup", options=opts)
        with (
            patch("odoo_instance_sdk.commands.context.OdooClient", return_value=env_client),
            patch(
                "odoo_instance_sdk.resources.instance.OdooInstance.run_shell_script_command",
                return_value=_command_result(
                    CommandResult(
                        args=[],
                        returncode=1,
                        stdout="startup output without a nonce frame",
                        stderr="Odoo failed to start: token=secret",
                        duration=0.0,
                    )
                ),
            ),
        ):
            result = CliRunner().invoke(
                cli, ["--env", str(env.id), "eval", "1", "--format", "json"]
            )

        assert result.exit_code == 1
        envelope = json.loads(result.output)
        assert envelope["ok"] is False
        assert "result" not in envelope
        assert "data" not in envelope
        assert envelope["error"]["code"] == "eval_startup_failed"
        assert "details" not in envelope["error"]
        assert "<redacted>" in envelope["error"]["message"]

    def test_cli_exec_user_error_uses_command_specific_failure_envelope(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        from click.testing import CliRunner

        from odoo_instance_sdk.resources.environment import checkout_execution as environment_module

        monkeypatch.setattr(environment_module, "find_free_port", lambda *_args, **_kwargs: 18088)
        opts = EnvironmentCheckoutOptions(
            python=str(fake_python),
            db_mode=EnvironmentDatabaseMode.SHARED,
            odoo_bin=fake_python.parent / "odoo-bin",
            source_database="comerta",
        )
        env = env_client.environments.checkout(project_manifest, "feat/exec-error", options=opts)
        script = tmp_path / "failing.py"
        script.write_text("print('before')\nraise ValueError('failure')\n")
        with (
            patch("odoo_instance_sdk.commands.context.OdooClient", return_value=env_client),
            patch(
                "odoo_instance_sdk.resources.instance.OdooInstance.run_shell_script_command",
                return_value=_command_result(
                    CommandResult(
                        args=[],
                        returncode=1,
                        stdout=_payload_stdout(
                            {
                                "ok": False,
                                "result": None,
                                "user_stdout": "before\n",
                                "user_error": {
                                    "type": "ValueError",
                                    "message": "failure",
                                    "source": {
                                        "file": "<odcli-shell-script>",
                                        "line": 2,
                                        "text": "raise ValueError('failure')",
                                    },
                                },
                                "truncated": False,
                            }
                        ),
                        stderr="Traceback: startup noise",
                        duration=0.0,
                    )
                ),
            ),
        ):
            result = CliRunner().invoke(
                cli,
                ["--env", str(env.id), "exec", "--format", "json", str(script), "--", "arg1"],
            )

        assert result.exit_code == 1
        envelope = json.loads(result.output)
        assert envelope["ok"] is False
        assert "result" not in envelope
        assert "data" not in envelope
        assert envelope["error"]["code"] == "exec_user_code_failed"
        assert set(envelope["error"]["details"]) == {
            "result",
            "user_stdout",
            "user_error",
            "truncated",
        }

    def test_cli_exec_startup_failure_has_no_details(self) -> None:
        from odoo_instance_sdk.cli import _shell_failure

        value = CommandResult(
            args=[],
            returncode=1,
            stdout="not framed",
            stderr="startup failed",
            duration=0.0,
        )
        failure = _shell_failure(
            value, "exec", parse_payload(value.stdout, nonce="deadbeefdeadbeef")
        )

        assert failure.error_code == "exec_startup_failed"
        assert failure.details is None

    @pytest.mark.parametrize("command", ["eval", "exec"])
    @pytest.mark.parametrize(
        "stdout",
        [
            _payload_stdout({"ok": False, "result": None}, nonce="foreignnonce1234"),
            "__ODCLI_PAYLOAD__deadbeefdeadbeef__ {malformed} __END_PAYLOAD__deadbeefdeadbeef__",
        ],
    )
    def test_foreign_or_malformed_frames_are_startup_failures_without_details(
        self, command: str, stdout: str
    ) -> None:
        from odoo_instance_sdk.cli import _shell_failure

        value = CommandResult(
            args=[],
            returncode=1,
            stdout=stdout,
            stderr="startup noise",
            duration=0.0,
        )
        failure = _shell_failure(
            value, command, parse_payload(value.stdout, nonce="deadbeefdeadbeef")
        )

        assert failure.error_code == f"{command}_startup_failed"
        assert failure.details is None


class TestCliModuleUpdate:
    def test_without_yes_errors(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
    ) -> None:
        from click.testing import CliRunner

        opts = EnvironmentCheckoutOptions(
            python=str(fake_python),
            db_mode=EnvironmentDatabaseMode.SHARED,
            odoo_bin=fake_python.parent / "odoo-bin",
            source_database="comerta",
        )
        env = env_client.environments.checkout(project_manifest, "feat/modupd-cli", options=opts)
        runner = CliRunner()
        with (
            patch("odoo_instance_sdk.commands.context.OdooClient", return_value=env_client),
            patch(
                "odoo_instance_sdk.resources.instance.OdooInstance.run_shell_script_command"
            ) as mock_run,
        ):
            mock_run.return_value = _command_result(
                CommandResult(
                    args=[],
                    returncode=0,
                    stdout=_payload_stdout(
                        {
                            "ok": True,
                            "commit": False,
                            "result": [{"name": "base", "state": "installed"}],
                        }
                    ),
                    stderr="",
                    duration=0.0,
                )
            )
            result = runner.invoke(cli, ["--env", str(env.id), "module", "update", "base"])
        assert result.exit_code == 1
        assert "--yes" in result.output

    def test_dry_run_plan(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
    ) -> None:
        from click.testing import CliRunner

        opts = EnvironmentCheckoutOptions(
            python=str(fake_python),
            db_mode=EnvironmentDatabaseMode.SHARED,
            odoo_bin=fake_python.parent / "odoo-bin",
            source_database="comerta",
        )
        env = env_client.environments.checkout(project_manifest, "feat/modupd-dry", options=opts)
        runner = CliRunner()
        with (
            patch("odoo_instance_sdk.commands.context.OdooClient", return_value=env_client),
            patch(
                "odoo_instance_sdk.resources.instance.OdooInstance.run_shell_script_command"
            ) as mock_run,
        ):
            mock_run.return_value = _command_result(
                CommandResult(
                    args=[],
                    returncode=0,
                    stdout=_payload_stdout(
                        {
                            "ok": True,
                            "commit": False,
                            "result": [{"name": "base", "state": "installed"}],
                        }
                    ),
                    stderr="",
                    duration=0.0,
                )
            )
            result = runner.invoke(
                cli,
                ["--env", str(env.id), "module", "update", "base", "--dry-run", "--format", "json"],
            )
        assert result.exit_code == 0
        env_json = json.loads(result.output)
        assert any(
            step["step_id"] == "instance.shell_script" for step in env_json["data"]["plan"]["steps"]
        )
        assert env_json["dry_run"] is True


class TestCliExecStdin:
    def test_exec_dash_reads_stdin(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
    ) -> None:
        from click.testing import CliRunner

        opts = EnvironmentCheckoutOptions(
            python=str(fake_python),
            db_mode=EnvironmentDatabaseMode.SHARED,
            odoo_bin=fake_python.parent / "odoo-bin",
            source_database="comerta",
        )
        env = env_client.environments.checkout(project_manifest, "feat/exec-cli", options=opts)
        runner = CliRunner()
        with (
            patch("odoo_instance_sdk.commands.context.OdooClient", return_value=env_client),
            patch(
                "odoo_instance_sdk.resources.instance.OdooInstance.run_shell_script_command"
            ) as mock_run,
        ):
            mock_run.return_value = _command_result(
                CommandResult(
                    args=[],
                    returncode=0,
                    stdout=_payload_stdout(
                        {
                            "ok": True,
                            "commit": False,
                            "result": None,
                            "user_stdout": "hi\n",
                            "user_error": None,
                            "truncated": False,
                        }
                    ),
                    stderr="",
                    duration=0.0,
                )
            )
            result = runner.invoke(
                cli,
                ["--env", str(env.id), "exec", "--format", "json", "-", "--", "arg1"],
                input="print('hi')\n",
            )
        assert result.exit_code == 0
        envelope = json.loads(result.output)
        assert envelope["data"]["result"] is None
        assert envelope["data"]["user_stdout"] == "hi\n"
        _src, kwargs = mock_run.call_args
        assert _src[0] == "print('hi')\n"
        assert list(kwargs["argv"]) == ["arg1"]

    def test_exec_startup_failure_is_classified_without_details(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        from click.testing import CliRunner

        from odoo_instance_sdk.resources.environment import checkout_execution as environment_module

        monkeypatch.setattr(environment_module, "find_free_port", lambda *_args, **_kwargs: 18089)
        opts = EnvironmentCheckoutOptions(
            python=str(fake_python),
            db_mode=EnvironmentDatabaseMode.SHARED,
            odoo_bin=fake_python.parent / "odoo-bin",
            source_database="comerta",
        )
        env = env_client.environments.checkout(project_manifest, "feat/exec-startup", options=opts)
        script = tmp_path / "startup.py"
        script.write_text("print('never reached')\n")
        with (
            patch("odoo_instance_sdk.commands.context.OdooClient", return_value=env_client),
            patch(
                "odoo_instance_sdk.resources.instance.OdooInstance.run_shell_script_command",
                return_value=_command_result(
                    CommandResult(
                        args=[],
                        returncode=1,
                        stdout="startup output without a nonce frame",
                        stderr="startup failed",
                        duration=0.0,
                    )
                ),
            ),
        ):
            result = CliRunner().invoke(
                cli,
                ["--env", str(env.id), "exec", "--format", "json", str(script)],
            )

        assert result.exit_code == 1
        envelope = json.loads(result.output)
        assert envelope["ok"] is False
        assert envelope["error"]["code"] == "exec_startup_failed"
        assert "details" not in envelope["error"]


class TestCliModuleList:
    def test_module_list_json(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
    ) -> None:
        from click.testing import CliRunner

        opts = EnvironmentCheckoutOptions(
            python=str(fake_python),
            db_mode=EnvironmentDatabaseMode.SHARED,
            odoo_bin=fake_python.parent / "odoo-bin",
            source_database="comerta",
        )
        env = env_client.environments.checkout(project_manifest, "feat/modlist-cli", options=opts)
        runner = CliRunner()
        with (
            patch("odoo_instance_sdk.commands.context.OdooClient", return_value=env_client),
            patch(
                "odoo_instance_sdk.resources.instance.OdooInstance.run_shell_script_command"
            ) as mock_run,
        ):
            mock_run.return_value = _command_result(
                CommandResult(
                    args=[],
                    returncode=0,
                    stdout=_payload_stdout(
                        {
                            "ok": True,
                            "commit": False,
                            "result": [{"name": "base", "state": "installed"}],
                        }
                    ),
                    stderr="",
                    duration=0.0,
                )
            )
            result = runner.invoke(
                cli,
                [
                    "--env",
                    str(env.id),
                    "module",
                    "list",
                    "--state",
                    "installed",
                    "--format",
                    "json",
                ],
            )
        assert result.exit_code == 0
        env_json = json.loads(result.output)
        assert env_json["data"]["modules"][0]["name"] == "base"


class TestNoNewPublicResources:
    def test_no_module_resource(self) -> None:
        from odoo_instance_sdk import resources as r

        assert hasattr(r, "ModuleResource")

    def test_no_translation_resource(self) -> None:
        from odoo_instance_sdk import resources as r

        assert not hasattr(r, "TranslationResource")

    def test_no_python_resource(self) -> None:
        from odoo_instance_sdk import resources as r

        assert not hasattr(r, "PythonResource")


@pytest.mark.parametrize(
    "relative_path",
    [
        "src/odoo_instance_sdk/internal/automation.py",
        "src/odoo_instance_sdk/internal/dbprep/materialize_steps.py",
        "src/odoo_instance_sdk/resources/database/backup_restore_parts/backup.py",
    ],
)
def test_scripted_consumers_share_instance_shell_wrapper_seam(relative_path: str) -> None:
    source = (Path(__file__).parents[3] / relative_path).read_text(encoding="utf-8")

    assert "_build_shell_wrapper" not in source
    assert any(
        seam in source
        for seam in (
            "run_shell_script_command",
            "_shell_script_command",
            "_run_shell_script_exclusive",
            "_build_shell_script_step",
        )
    )


if __name__ == "__main__":
    pytest.main([__file__])
