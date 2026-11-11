"""Checked baseline for the execution-boundary migration.

The architecture tests compare current AST/source findings with this snapshot.
Each migration phase must remove its entries instead of silently growing a
second, undocumented exception list.
"""

from __future__ import annotations

from typing import Final

SourceLocation = tuple[str, int]

ALTERNATE_LIFECYCLE_MODULE: Final = "src/odoo_instance_sdk/internal/alternate_tool.py"
ALTERNATE_COORDINATOR_MODULE: Final = "src/odoo_instance_sdk/internal/agent_checkout.py"
ALTERNATE_COORDINATOR_MECHANICS: Final[frozenset[str]] = frozenset(
    {"fcntl.flock(", "lifecycle_lock(", "os.replace(", "shutil.rmtree(", "tempfile."}
)
ALTERNATE_POLICY_SURFACES: Final[frozenset[str]] = frozenset(
    {
        "scripts/odcli_agent_tools/fix_tool.py",
        "scripts/odcli_agent_tools/numbered_tool.py",
    }
)
ALTERNATE_LIFECYCLE_MECHANIC_TOKENS: Final[frozenset[str]] = frozenset(
    {
        "UV_TOOL_DIR",
        "UV_TOOL_BIN_DIR",
        "direct_url.json",
        "lifecycle.lock",
        "render_launcher(",
        "_provenance(",
        "_probe(",
        "lifecycle_lock(",
        "fcntl.flock(",
        "shutil.rmtree(",
        "os.replace(",
        "tempfile.",
    }
)


DIRECT_SUBPROCESS_LAUNCHES: Final[frozenset[SourceLocation]] = frozenset({})


# One reviewed exception per call. The expression includes the receiver and arguments.
OutputWrite = tuple[str, str, str]  # module path, qualified scope, normalized call
OUTPUT_WRITE_REASONS: Final[dict[OutputWrite, str]] = {
    (
        "src/odoo_instance_sdk/commands/backup.py",
        "_emit_validation_failure",
        "Console(stderr=True).print(_rich_validation(document), markup=False, soft_wrap=True)",
    ): "shared Rich validation boundary. Remove only if validation gains a replacement centralized emitter.",
    (
        "src/odoo_instance_sdk/commands/cli_parts/registration.py",
        "_version_callback",
        "click.echo(f'odcli, version {_installed_version_with_vcs()}', color=ctx.color)",
    ): "documented `--version` metadata flag transport. Remove only if `--version` gains a replacement centralized emitter.",
    (
        "src/odoo_instance_sdk/commands/logs.py",
        "register_log_commands.logs",
        "sys.stdout.write(line)",
    ): "Raw logs stream. Remove when the stream has a bounded transport.",
    (
        "src/odoo_instance_sdk/commands/logs.py",
        "register_log_commands.logs",
        "sys.stdout.flush()",
    ): "Raw logs stream. Remove when the stream has a bounded transport.",
    (
        "src/odoo_instance_sdk/commands/logs.py",
        "register_log_commands.cursor",
        "click.echo(value.cursor)",
    ): "Cursor token for shell substitution. Remove when the shared emitter supports a bare token.",
    (
        "src/odoo_instance_sdk/commands/logs.py",
        "_jsonl",
        "sys.stdout.write(json.dumps(payload, ensure_ascii=False, separators=(',', ':')) + '\\n')",
    ): "Structured logs search JSONL stream. Remove when the stream has a bounded transport.",
    (
        "src/odoo_instance_sdk/commands/logs.py",
        "_jsonl",
        "sys.stdout.flush()",
    ): "Structured logs search JSONL stream. Remove when the stream has a bounded transport.",
    (
        "src/odoo_instance_sdk/commands/output.py",
        "render_rich_text",
        "Console(file=output, color_system=None, force_terminal=False, width=width).print(renderable)",
    ): "in-memory Rich serialization boundary. It writes only to an in-memory buffer and never to terminal output.",
    (
        "src/odoo_instance_sdk/commands/output.py",
        "rich_print",
        "Console().print(rendered, markup=False, soft_wrap=True, end=end)",
    ): "shared Rich output boundary. Remove only if the output library gains a replacement emitter.",
    (
        "src/odoo_instance_sdk/commands/output.py",
        "emit",
        "click.echo(json.dumps(payload, ensure_ascii=False, indent=2))",
    ): "shared JSON emitter. Remove only with a replacement centralized serializer.",
    (
        "src/odoo_instance_sdk/commands/output.py",
        "emit",
        "click.echo(_encode_toon_payload(payload))",
    ): "shared TOON emitter. Remove only with a replacement centralized serializer.",
    (
        "src/odoo_instance_sdk/commands/output.py",
        "emit",
        "click.echo(sanitize_diagnostic(rendered), err=True)",
    ): "shared diagnostic emitter. Remove only when diagnostics have another centralized stderr adapter.",
    (
        "src/odoo_instance_sdk/commands/output.py",
        "emit",
        "click.echo(sanitize_diagnostic(diagnostic), err=True)",
    ): "shared diagnostic emitter. Remove only when diagnostics have another centralized stderr adapter.",
    (
        "src/odoo_instance_sdk/commands/plain_line.py",
        "emit_plain_line",
        "click.echo(line)",
    ): "plain stdout for one description piped into `odcli git commit -`. Remove when that pipe uses the shared output boundary.",
    (
        "src/odoo_instance_sdk/internal/alternate_tool.py",
        "main",
        "print(json.dumps(_cli_manifest(args).to_json(), sort_keys=True))",
    ): "shared alternate-tool JSON transport used by the canonical-interpreter bootstrap.",
    (
        "src/odoo_instance_sdk/internal/alternate_tool.py",
        "main",
        "print(json.dumps(list_alternate_tools(args.kind), sort_keys=True))",
    ): "shared alternate-tool JSON transport used by the canonical-interpreter bootstrap.",
    (
        "src/odoo_instance_sdk/internal/alternate_tool.py",
        "main",
        "print(json.dumps(inspect_alternate_tool(identity(args.kind, args.identifier)), sort_keys=True))",
    ): "shared alternate-tool JSON transport used by the canonical-interpreter bootstrap.",
    (
        "src/odoo_instance_sdk/internal/alternate_tool.py",
        "main",
        "print(json.dumps(_provenance(Path(sys.executable), dict(os.environ)), sort_keys=True))",
    ): "shared alternate-tool JSON transport used by the canonical-interpreter bootstrap.",
    (
        "src/odoo_instance_sdk/internal/alternate_tool.py",
        "main",
        "print(json.dumps({'removed': True, 'kind': args.kind, 'identifier': args.identifier}))",
    ): "shared alternate-tool JSON transport used by the canonical-interpreter bootstrap. Remove these entries only when lifecycle delegation has a centralized machine-output adapter.",
    (
        "src/odoo_instance_sdk/internal/git_askpass.py",
        "main",
        "print(value)",
    ): "Git askpass child transport. The value is selected from the owner-only credential channel and is never emitted by the public SDK boundary.",
    (
        "src/odoo_instance_sdk/internal/git_credential_helper.py",
        "main",
        "print(f'username={login}')",
    ): "Git credential protocol child transport.",
    (
        "src/odoo_instance_sdk/internal/git_credential_helper.py",
        "main",
        "print(f'password={token}')",
    ): "Git credential protocol child transport.",
    (
        "src/odoo_instance_sdk/internal/git_credential_helper.py",
        "main",
        "print(f'username={credential.login}')",
    ): "Git credential protocol child transport.",
    (
        "src/odoo_instance_sdk/internal/git_credential_helper.py",
        "main",
        "print(f'password={credential._token}')",
    ): "Git credential protocol child transport.",
    (
        "src/odoo_instance_sdk/internal/self_update.py",
        "run_maintenance",
        "sys.stdout.write(json.dumps(msgspec.to_builtins(result), indent=2, sort_keys=True))",
    ): "maintenance child JSON stdout transport.",
    (
        "src/odoo_instance_sdk/internal/self_update.py",
        "run_maintenance",
        "sys.stdout.write('\\n')",
    ): "maintenance child JSON stdout transport.",
    (
        "src/odoo_instance_sdk/internal/self_update.py",
        "run_maintenance",
        "sys.stdout.flush()",
    ): "maintenance child JSON stdout transport.",
    (
        "src/odoo_instance_sdk/resources/instance/foreground_runtime.py",
        "clear_foreground_runtime",
        "print(f'failed to clear environment runtime: {error}', file=sys.stderr)",
    ): "lifecycle cleanup diagnostic transport. Remove when cleanup diagnostics have an explicit logger/diagnostic adapter without changing native cleanup behavior.",
}


# Keep only deliberate, line-specific exceptions in this checked inventory so
# every future regression reports its exact file and line instead of being
# hidden by a broad allowlist.
MODULE_LOCAL_SUBPROCESS_PATCHES: Final[frozenset[SourceLocation]] = frozenset(
    {
        ("tests/unit/resources/test_database_resource.py", 1058),
        ("tests/unit/test_monitor_cache_and_docker.py", 119),
        ("tests/unit/test_cluster_resources.py", 188),
        ("tests/unit/test_real_odoo_ci_components.py", 40),
        ("tests/unit/test_real_odoo_ci_components.py", 109),
        ("tests/unit/test_real_odoo_ci_components.py", 151),
        ("tests/unit/test_real_odoo_foundation.py", 606),
        ("tests/unit/test_real_odoo_foundation.py", 629),
        ("tests/unit/test_real_odoo_foundation.py", 648),
        ("tests/unit/test_mutmut_results.py", 32),
        ("tests/unit/test_mutmut_results.py", 47),
        ("tests/unit/test_odcli_autonomous_skill.py", 178),
        ("tests/unit/project/test_prepare_venv.py", 271),
    }
)


PUBLIC_PROCESS_METHODS: Final[dict[str, int]] = {}


DIRECT_HTTPX_USAGE: Final[frozenset[SourceLocation]] = frozenset(
    {
        ("src/odoo_instance_sdk/internal/transport/base.py", 205),
        ("src/odoo_instance_sdk/internal/transport/base.py", 210),
        ("src/odoo_instance_sdk/internal/transport/base.py", 235),
        ("src/odoo_instance_sdk/internal/transport/base.py", 237),
        ("src/odoo_instance_sdk/internal/transport/gitlab.py", 33),
        ("src/odoo_instance_sdk/internal/transport/gitlab.py", 35),
        ("src/odoo_instance_sdk/internal/transport/odoo.py", 77),
        ("src/odoo_instance_sdk/internal/transport/odoo.py", 79),
        ("src/odoo_instance_sdk/internal/transport/odoo.py", 156),
        ("src/odoo_instance_sdk/internal/transport/odoo.py", 158),
        ("src/odoo_instance_sdk/internal/transport/odoo.py", 159),
        ("src/odoo_instance_sdk/internal/transport/odoo.py", 210),
        ("src/odoo_instance_sdk/internal/transport/odoo.py", 213),
        ("src/odoo_instance_sdk/internal/transport/odoo.py", 215),
    }
)
