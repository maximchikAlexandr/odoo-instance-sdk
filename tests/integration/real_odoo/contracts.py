"""Small, test-only contracts shared by real-Odoo verification tests."""

from __future__ import annotations

import importlib
import re
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, Final, Literal

import click

E2EDisposition = Literal["critical", "focused", "smoke", "not-applicable"]
E2E_DISPOSITIONS = frozenset({"critical", "focused", "smoke", "not-applicable"})
_EVIDENCE_ID = re.compile(r"E2E-(?:SM|CP|FC|REC|SEC)-\d{2}\Z")

# Insert new SDK entries alphabetically to keep unrelated edits apart.
_CLASS_MODULES: Final[dict[str, str]] = {
    "BackupResource": "odoo_instance_sdk.resources.backup",
    "DatabaseResource": "odoo_instance_sdk.resources.database",
    "DebugResource": "odoo_instance_sdk.resources.debug",
    "EnvironmentMonitor": "odoo_instance_sdk.resources.monitor",
    "EnvironmentResource": "odoo_instance_sdk.resources.environment",
    "GitResource": "odoo_instance_sdk.resources.git",
    "ModuleResource": "odoo_instance_sdk.resources.module",
    "OdooInstance": "odoo_instance_sdk.resources.instance",
    "OdooInspector": "odoo_instance_sdk.resources.inspector",
    "PostgresCluster": "odoo_instance_sdk.resources.postgres",
    "ProjectResource": "odoo_instance_sdk.resources.project",
    "ScaffoldResource": "odoo_instance_sdk.resources.scaffold",
}

_FUNCTION_MODULES: Final[tuple[str, ...]] = (
    "odoo_instance_sdk.bug_report",
    "odoo_instance_sdk.cli",
    "odoo_instance_sdk.internal.automation",
    "odoo_instance_sdk.internal.doctor",
    "odoo_instance_sdk.internal.self_update",
    "odoo_instance_sdk.project_init",
    "odoo_instance_sdk.resources.deps",
    "odoo_instance_sdk.resources.mail",
    "odoo_instance_sdk.resources.monitor",
    "odoo_instance_sdk.resources.publication",
    "odoo_instance_sdk.resources.testing",
    "odoo_instance_sdk.scaffold_config",
)


class ContractError(ValueError):
    """Raised when a test contract is incomplete or inconsistent."""


def _resolve_sdk_primitive(reference: str) -> object:
    """Resolve one recorded SDK primitive to an importable public callable."""
    ref = reference.strip()
    if not ref:
        raise ContractError("empty sdk_primitive")
    if "." in ref:
        class_name, attr = ref.rsplit(".", 1)
        module_path = _CLASS_MODULES.get(class_name)
        if module_path is None:
            raise ContractError(f"unknown sdk_primitive class {class_name!r} in {ref!r}")
        module = importlib.import_module(module_path)
        obj = getattr(module, class_name, None)
        if obj is None or not hasattr(obj, attr):
            raise ContractError(f"sdk_primitive {ref!r} is not importable")
        return getattr(obj, attr)
    for module_path in _FUNCTION_MODULES:
        module = importlib.import_module(module_path)
        if hasattr(module, ref):
            return getattr(module, ref)
    raise ContractError(f"sdk_primitive {ref!r} is not an importable public name")


def _validate_sdk_boundary(case: Any) -> None:
    has_sdk = bool(getattr(case, "sdk_primitive", None))
    has_cli_only = bool(getattr(case, "cli_only_reason", None))
    if has_sdk == has_cli_only:
        raise ContractError(
            f"leaf {' '.join(case.path)} requires exactly one of sdk_primitive or cli_only_reason"
        )
    if has_sdk:
        _resolve_sdk_primitive(str(case.sdk_primitive))
    if has_cli_only and not str(case.cli_only_reason).strip():
        raise ContractError(f"empty cli_only_reason for {' '.join(case.path)}")


def cli_leaf_paths(command: click.Command, prefix: tuple[str, ...] = ()) -> set[tuple[str, ...]]:
    if not isinstance(command, click.Group):
        return {prefix}
    paths = {
        leaf_path
        for name, child in command.commands.items()
        for leaf_path in cli_leaf_paths(child, (*prefix, name))
    }
    # Bare monitor delegates to monitor start. Bare logs has its own transport.
    if prefix and command.invoke_without_command and prefix != ("monitor",):
        paths.add(prefix)
    return paths


def validate_leaf_metadata(
    cases: Iterable[Any],
    *,
    registered_paths: set[tuple[str, ...]] | None = None,
) -> tuple[Any, ...]:
    """Validate complete, one-row-per-leaf E2E metadata at collection time."""
    rows = tuple(cases)
    paths = tuple(case.path for case in rows)
    if len(paths) != len(set(paths)):
        raise ContractError("PUBLIC_LEAF_CASES contains duplicate paths")
    if registered_paths is not None and set(paths) != registered_paths:
        missing = sorted(registered_paths - set(paths))
        extra = sorted(set(paths) - registered_paths)
        raise ContractError(f"leaf inventory drift: missing={missing!r}, extra={extra!r}")

    for case in rows:
        _validate_sdk_boundary(case)
        if case.e2e_disposition not in E2E_DISPOSITIONS:
            raise ContractError(f"missing E2E disposition for {' '.join(case.path)}")
        if not case.e2e_evidence and case.e2e_disposition != "not-applicable":
            raise ContractError(f"missing E2E evidence for {' '.join(case.path)}")
        if any(not _EVIDENCE_ID.fullmatch(identifier) for identifier in case.e2e_evidence):
            raise ContractError(f"invalid E2E evidence for {' '.join(case.path)}")
        if not case.e2e_rationale.strip():
            raise ContractError(f"missing E2E rationale for {' '.join(case.path)}")
    return rows


def matrix_row(case: Any) -> str:
    """Render one deterministic row in canonical inventory order."""
    path = " ".join(case.path)
    dry_run = "yes" if "--dry-run" in case.args or case.requires_dry_run else "no"
    evidence = " / ".join(case.e2e_evidence)
    evidence_column = f"{evidence}: " if evidence else ""
    return (
        f"| `{path}` | {case.classification} | {dry_run} | "
        f"{case.e2e_disposition} | {evidence_column}{case.e2e_rationale} |"
    )


_MATRIX_PREFIX = "# Public CLI traceability matrix\n\n"
CANONICAL_INVENTORY_BASE = "af9e1b3e8d127145b9488f11ec79519f9442db46"
ORIGINAL_AUDIT_BASE = "0ff164636617c03a51277055af45cef009277368"
_SCENARIOS = Path(__file__).with_name("scenario-coverage.md")
_MATRIX_PROVENANCE = (
    "Generated from `tests/unit/test_cli_output_modes.py::PUBLIC_LEAF_CASES` at "
    f"canonical-inventory base `{CANONICAL_INVENTORY_BASE}`. The original "
    f"full-change audit base remains `{ORIGINAL_AUDIT_BASE}`. "
    "`smoke` covers PR smoke and full runs. `critical` covers the full critical path. "
    "`focused` covers a full-tier case around that path. "
    "`not-applicable` requires the recorded reason."
)
_MATRIX_HEADER = (
    "| Public leaf | Existing class | Dry-run | E2E disposition | Evidence / rationale |\n"
    "| --- | --- | ---: | --- | --- |"
)


def render_matrix_document(cases: Sequence[Any], command: click.Command) -> str:
    """Project the exact public Click tree in reviewed inventory order."""
    rows = validate_leaf_metadata(cases, registered_paths=cli_leaf_paths(command))
    scenarios = _SCENARIOS.read_text(encoding="utf-8")
    header, _, body = scenarios.partition("\n")
    if header != "## Scenario coverage" or not body.strip():
        raise ContractError("command matrix is missing its scenario coverage section")
    table = "\n".join((_MATRIX_HEADER, *(matrix_row(case) for case in rows)))
    return _MATRIX_PREFIX + _MATRIX_PROVENANCE + "\n\n" + table + "\n\n" + scenarios
