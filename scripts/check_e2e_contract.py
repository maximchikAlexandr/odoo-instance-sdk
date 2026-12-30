#!/usr/bin/env python3
"""Generate and verify the CLI and architectural output reports."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from odoo_instance_sdk.cli import cli  # noqa: E402
from tests.fixtures.output_writes import render_output_document  # noqa: E402
from tests.integration.real_odoo.contracts import (  # noqa: E402
    ContractError,
    render_matrix_document,
)
from tests.unit.test_cli_output_modes import PUBLIC_LEAF_CASES  # noqa: E402

REPORTS = ROOT / ".artifacts/cli-contracts"


def command_matrix() -> str:
    return render_matrix_document(PUBLIC_LEAF_CASES, cli)


def check_report(path: Path, expected: bytes) -> None:
    if not path.is_file() or path.read_bytes() != expected:
        raise ContractError(f"missing or stale report: {path}. Run with --write")


def check_reports(directory: Path, *, write: bool = False) -> None:
    reports = {
        "command-matrix.md": command_matrix(),
        "output-writes.md": render_output_document(),
    }
    if write:
        directory.mkdir(parents=True, exist_ok=True)
    for name, content in reports.items():
        path = directory / name
        expected = content.encode("utf-8")
        if write:
            path.write_bytes(expected)
        check_report(path, expected)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help=f"generate reports in {REPORTS}")
    args = parser.parse_args()
    check_reports(REPORTS, write=args.write)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
