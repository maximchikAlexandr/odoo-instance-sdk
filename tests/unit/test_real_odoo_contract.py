from __future__ import annotations

import ast
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import click
import pytest

from scripts.check_e2e_contract import check_report, check_reports, command_matrix
from scripts.real_odoo_pins import (
    E2E_PINS,
    PHASE_BUDGETS,
    PrerequisiteError,
    budget_for,
    classify_cache,
    normalize_platform,
    pin_manifest_dict,
    prerequisite_manifest,
    require_prerequisites,
    validate_pins,
    validate_platform,
)
from tests.integration.real_odoo.contracts import (
    CANONICAL_INVENTORY_BASE,
    ORIGINAL_AUDIT_BASE,
    ContractError,
    render_matrix_document,
)
from tests.unit.test_cli_output_modes import PUBLIC_LEAF_CASES


def test_odoo19_probe_tags_are_class_level_selectors() -> None:
    fixture = Path("tests/fixtures/addons/odcli_e2e_probe/tests/test_probe.py").read_text(
        encoding="utf-8"
    )
    module = ast.parse(fixture)
    tagged_classes: dict[str, ast.ClassDef] = {}
    tagged_names: list[str] = []

    def is_tagged(decorator: ast.expr) -> bool:
        return (
            isinstance(decorator, ast.Call)
            and isinstance(decorator.func, ast.Name)
            and decorator.func.id == "tagged"
        )

    for node in ast.walk(module):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            assert not any(map(is_tagged, node.decorator_list)), (
                "Odoo 19 tagged selectors must not decorate methods"
            )
    for node in module.body:
        if not isinstance(node, ast.ClassDef):
            continue
        for decorator in node.decorator_list:
            if not is_tagged(decorator):
                continue
            assert isinstance(decorator, ast.Call)
            values = [arg.value for arg in decorator.args if isinstance(arg, ast.Constant)]
            custom_tags = [
                value for value in values if isinstance(value, str) and value != "-standard"
            ]
            assert len(custom_tags) == 1 and values == ["-standard", custom_tags[0]]
            tagged_names.append(custom_tags[0])
            tagged_classes[custom_tags[0]] = node

    actual = {
        tag: (
            cls.name,
            tuple(
                member.name
                for member in cls.body
                if isinstance(member, ast.FunctionDef) and member.name.startswith("test_")
            ),
        )
        for tag, cls in tagged_classes.items()
    }
    expected = {
        "odcli_e2e_pass": ("TestOdcliE2eProbePass", ("test_result_pass",)),
        "odcli_e2e_fail": ("TestOdcliE2eProbeFail", ("test_result_fail",)),
        "odcli_e2e_error": ("TestOdcliE2eProbeError", ("test_result_error",)),
    }
    assert len(tagged_names) == len(expected)
    assert set(tagged_names) == set(expected)
    assert actual == expected
    assert any(
        isinstance(node, ast.ClassDef)
        and node.name == "TestOdcliE2eProbe"
        and any(
            isinstance(member, ast.FunctionDef)
            and member.name == "test_deterministic_record_and_filestore_attachment"
            for member in node.body
        )
        for node in module.body
    )


def test_generated_matrix_matches_canonical_inventory(tmp_path: Path) -> None:
    check_reports(tmp_path, write=True)
    path = tmp_path / "command-matrix.md"
    actual = path.read_bytes()
    check_reports(tmp_path)
    assert actual == path.read_bytes()
    lines = [line for line in actual.decode().splitlines() if line.startswith("| `")]
    for line, case in zip(lines, PUBLIC_LEAF_CASES, strict=True):
        evidence = " / ".join(case.e2e_evidence)
        assert line.split(" | ") == [
            f"| `{' '.join(case.path)}`",
            case.classification,
            "yes" if case.requires_dry_run or "--dry-run" in case.args else "no",
            case.e2e_disposition,
            (f"{evidence}: " if evidence else "") + case.e2e_rationale + " |",
        ]
    scenarios = Path("tests/integration/real_odoo/scenario-coverage.md")
    assert actual.endswith(scenarios.read_bytes())
    module_test = next(case for case in PUBLIC_LEAF_CASES if case.path == ("module", "test"))
    assert module_test.e2e_evidence == ("E2E-FC-08",)
    assert "tagged Odoo 19 pass/fail/error result counts" in module_test.e2e_rationale
    assert "E2E-FC-08 covers alias equivalence and tagged Odoo 19" in scenarios.read_text(
        encoding="utf-8"
    )


@pytest.mark.parametrize("filename", ["command-matrix.md", "output-writes.md"])
def test_missing_or_changed_report_fails_closed(tmp_path: Path, filename: str) -> None:
    path = tmp_path / filename
    expected = b"# Report\n"
    path.write_bytes(b"# Report\r\n")
    with pytest.raises(ContractError, match=filename):
        check_report(path, expected)
    path.unlink()
    with pytest.raises(ContractError, match=filename):
        check_report(path, expected)


@pytest.mark.parametrize(
    ("paths", "error"),
    [
        (("one",), "missing=.*two"),
        (("one", "two", "extra"), "extra=.*extra"),
        (("one", "other"), "missing=.*two.*extra=.*other"),
        (("one", "one"), "duplicate paths"),
    ],
)
def test_matrix_validates_actual_click_paths(paths: tuple[str, ...], error: str) -> None:
    group = click.Group("root", commands=[click.Command("one"), click.Command("two")])
    cases = [replace(PUBLIC_LEAF_CASES[0], path=(name,)) for name in paths]
    with pytest.raises(ContractError, match=error):
        render_matrix_document(cases, group)


def test_matrix_grows_with_registered_commands() -> None:
    group = click.Group("root")
    cases = []
    for name in ("one", "two"):
        group.add_command(click.Command(name))
        cases.append(replace(PUBLIC_LEAF_CASES[0], path=(name,)))
        matrix = render_matrix_document(cases, group)
        assert matrix.count("| `") == len(cases)
        assert f"| `{name}` |" in matrix


def test_new_leaf_without_metadata_fails_closed() -> None:
    incomplete = replace(
        PUBLIC_LEAF_CASES[0], e2e_disposition=None, e2e_evidence=(), e2e_rationale=""
    )
    with pytest.raises(ContractError, match="missing E2E disposition"):
        from tests.integration.real_odoo.contracts import validate_leaf_metadata

        validate_leaf_metadata((incomplete,))


def test_new_leaf_without_sdk_boundary_fails_closed() -> None:
    source = PUBLIC_LEAF_CASES[0]
    incomplete = SimpleNamespace(
        path=source.path,
        sdk_primitive=None,
        cli_only_reason=None,
        e2e_disposition=source.e2e_disposition,
        e2e_evidence=source.e2e_evidence,
        e2e_rationale=source.e2e_rationale,
    )
    with pytest.raises(ContractError, match="sdk_primitive or cli_only_reason"):
        from tests.integration.real_odoo.contracts import validate_leaf_metadata

        validate_leaf_metadata((incomplete,))


def test_pins_are_exact_and_immutable() -> None:
    validate_pins()
    assert E2E_PINS.__dataclass_params__.frozen  # type: ignore[attr-defined]
    assert pin_manifest_dict()["odoo_source_commit"] == "cd992ceebbaf343c03e1941d39cfe423d35ba6c6"
    assert pin_manifest_dict()["pip_audit"] == "pip-audit==2.10.1"
    with pytest.raises((AttributeError, TypeError)):
        E2E_PINS.odoo_image = "latest"  # type: ignore[misc]
    with pytest.raises(PrerequisiteError, match="image pin"):
        validate_pins(replace(E2E_PINS, odoo_image="docker.io/library/odoo:latest"))
    with pytest.raises(PrerequisiteError, match="audit must be pinned"):
        validate_pins(replace(E2E_PINS, odoo_python_audit_sha256="not-a-sha"))
    with pytest.raises(PrerequisiteError, match=r"pip-audit==2\.10\.1"):
        validate_pins(replace(E2E_PINS, pip_audit="pip-audit==2.10.0"))


@pytest.mark.parametrize("text", ["unrelated prose", "## Scenario coverage\n\n"])
def test_matrix_requires_reviewed_scenarios(
    text: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenarios = tmp_path / "scenarios.md"
    scenarios.write_text(text, encoding="utf-8")
    monkeypatch.setattr("tests.integration.real_odoo.contracts._SCENARIOS", scenarios)
    with pytest.raises(ContractError, match="scenario coverage"):
        command_matrix()


def test_matrix_provenance_uses_both_reviewed_bases() -> None:
    matrix = command_matrix()
    assert f"canonical-inventory base `{CANONICAL_INVENTORY_BASE}`" in matrix
    assert f"full-change audit base remains `{ORIGINAL_AUDIT_BASE}`" in matrix


def test_platforms_and_phase_budgets_are_normalized(monkeypatch: pytest.MonkeyPatch) -> None:
    assert normalize_platform("Linux", "x86_64") == "linux/amd64"
    assert normalize_platform("linux", "aarch64") == "linux/arm64"
    assert normalize_platform("Darwin", "arm64") == "linux/arm64"
    assert validate_platform("LINUX/AMD64") == "linux/amd64"
    assert budget_for("smoke", "cold").setup_seconds == 360
    assert budget_for("full", "warm").setup_seconds == 420
    assert classify_cache(source_hit=True, uv_hit=True) == "warm"
    assert classify_cache(source_hit=True, uv_hit=False) == "cold"
    with pytest.raises(PrerequisiteError, match="unsupported platform"):
        validate_platform("darwin/arm64")
    with pytest.raises(PrerequisiteError, match="unsupported platform"):
        normalize_platform("Darwin", "x86_64")
    monkeypatch.setattr("platform.system", lambda: "Darwin")
    monkeypatch.setattr("platform.machine", lambda: "arm64")
    assert prerequisite_manifest({"docker": True}) == {
        "platform": "linux/arm64",
        "missing": [],
        "ok": True,
    }
    with pytest.raises(TypeError):
        PHASE_BUDGETS[("smoke", "cold")] = budget_for("smoke", "cold")  # type: ignore[index]


def test_missing_prerequisites_report_machine_readable_failure() -> None:
    with pytest.raises(PrerequisiteError, match=r'"missing": \["docker"\]'):
        require_prerequisites({"docker": False, "compose": True}, platform="linux/amd64")
