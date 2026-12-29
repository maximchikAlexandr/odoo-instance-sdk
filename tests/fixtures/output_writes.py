"""Locate reviewed output calls without tying their identity to line numbers."""

from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path

from tests.fixtures.architecture_inventory import OUTPUT_WRITE_REASONS, OutputWrite

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SOURCE_ROOT = _REPO_ROOT / "src" / "odoo_instance_sdk"
_BUILD_SOURCES = tuple(sorted(_REPO_ROOT.glob("build_*.py")))


def source_modules() -> list[tuple[Path, ast.Module]]:
    modules = [
        (path, ast.parse(path.read_text(encoding="utf-8")))
        for path in sorted(_SOURCE_ROOT.rglob("*.py"))
    ]
    modules.extend((path, ast.parse(path.read_text(encoding="utf-8"))) for path in _BUILD_SOURCES)
    return modules


def _output_call_name(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Name) and func.id == "print":
        return "print"
    if (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == "click"
        and func.attr in {"echo", "secho"}
    ):
        return f"click.{func.attr}"
    if (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Attribute)
        and isinstance(func.value.value, ast.Name)
        and func.value.value.id == "sys"
        and func.value.attr in {"stdout", "stderr"}
        and func.attr in {"write", "flush"}
    ):
        return f"sys.{func.value.attr}.{func.attr}"
    if (
        isinstance(func, ast.Attribute)
        and func.attr == "print"
        and isinstance(func.value, ast.Call)
        and isinstance(func.value.func, ast.Name)
        and func.value.func.id == "Console"
    ):
        return "Console().print"
    return None


def discover_output_writes(
    modules: Iterable[tuple[Path, ast.Module]],
) -> list[tuple[OutputWrite, int]]:
    findings: list[tuple[OutputWrite, int]] = []

    def visit(path: str, node: ast.AST, scope: tuple[str, ...]) -> None:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = (*scope, node.name)
        if isinstance(node, ast.Call) and _output_call_name(node) is not None:
            findings.append(((path, ".".join(scope) or "<module>", ast.unparse(node)), node.lineno))
        for child in ast.iter_child_nodes(node):
            visit(path, child, scope)

    for path, module in modules:
        visit(path.relative_to(_REPO_ROOT).as_posix(), module, ())
    return findings


def validate_output_writes(
    findings: list[tuple[OutputWrite, int]],
    reasons: Mapping[OutputWrite, str] = OUTPUT_WRITE_REASONS,
) -> None:
    counts = Counter(key for key, _ in findings)
    unexpected = [
        f"{path}:{line} {scope} {call}"
        for (path, scope, call), line in findings
        if (path, scope, call) not in reasons or counts[path, scope, call] != 1
    ]
    missing = sorted(reasons.keys() - counts.keys())
    undocumented = [key for key, reason in reasons.items() if not reason.strip()]
    if unexpected or missing or undocumented:
        raise ValueError(f"output drift: {unexpected=}, {missing=}, {undocumented=}")


def render_output_document() -> str:
    findings = discover_output_writes(source_modules())
    validate_output_writes(findings)
    lines = ["# Direct output writes", ""]
    for key, line in sorted(findings):
        path, scope, call = key
        lines.append(f"- `{path}:{line}` — `{scope}` — `{call}` — {OUTPUT_WRITE_REASONS[key]}")
    return "\n".join(lines) + "\n"
