"""Thin CLI transport for SDK-owned COPY recovery."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import click
else:
    import rich_click as click

from odoo_instance_sdk.client import OdooClient
from odoo_instance_sdk.commands.context import CliContext, pass_cli_context, resolve_project_path
from odoo_instance_sdk.commands.env.checkout import env_group
from odoo_instance_sdk.commands.output import (
    fail,
    output_options,
    resolve_output_mode,
    run_or_preview,
)
from odoo_instance_sdk.config import OdooClientConfig


@env_group.command(
    "recover", help="Recover a restored caller-owned COPY in place without DROP or Odoo startup."
)
@click.argument("environment")
@click.option("--expected-commit", required=True, help="Exact clean adopted checkout SHA.")
@click.option(
    "--neutralization-profile", type=click.Choice(["odoo13", "odoo13_extended"]), default="odoo13"
)
@click.option(
    "--allow-missing-manifest",
    type=click.Path(exists=True, dir_okay=False),
    help="Explicit project authorization: one historical store_fname per line.",
)
@click.option("--dry-run", is_flag=True, default=False)
@output_options
@pass_cli_context
def env_recover(
    ctx: CliContext,
    environment: str,
    expected_commit: str,
    neutralization_profile: str,
    allow_missing_manifest: str | None,
    dry_run: bool,
    output_format: str | None,
    json_output: bool,
) -> None:
    mode = resolve_output_mode(output_format, json_output)
    try:
        project = resolve_project_path(ctx)
        allowed = (
            frozenset(Path(allow_missing_manifest).read_text().splitlines())
            if allow_missing_manifest
            else frozenset()
        )
        client = OdooClient(config=OdooClientConfig(executable="odoo"))
        command = client.environments.recover_command(
            environment,
            project=project,
            expected_commit=expected_commit,
            neutralization_profile=neutralization_profile,
            allowed_missing=allowed,
        )
        status, _ = run_or_preview(
            lambda: command,
            command_name="env.recover",
            mode=mode,
            dry_run=dry_run,
            result=lambda value: value or {},
            rich=lambda document: (
                "COPY recovery completed." if document.ok else "COPY recovery failed."
            ),
        )
    except Exception as exc:
        fail(mode, "env.recover", exc, dry_run=dry_run)
    raise click.exceptions.Exit(status)
