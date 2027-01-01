from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from odoo_instance_sdk.cli import cli
from odoo_instance_sdk.models import Snapshot, SnapshotObservation, SnapshotSectionObservation


@pytest.mark.unit
def test_monitor_headless_passes_flags_and_exits_clean(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def fake_run_server(**kwargs: Any) -> None:
        captured.update({key: kwargs[key] for key in ("host", "port", "headless", "no_open")})

    monkeypatch.setattr(
        "odoo_instance_sdk.commands.cli_parts.monitor.serve_monitor", fake_run_server
    )
    result = CliRunner().invoke(cli, ["monitor", "--headless", "--no-open"])
    assert result.exit_code == 0, result.output
    assert captured == {
        "host": "127.0.0.1",
        "port": None,
        "headless": True,
        "no_open": True,
    }


@pytest.mark.unit
def test_monitor_port_and_host_pass_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def fake_run_server(**kwargs: Any) -> None:
        captured.update({key: kwargs[key] for key in ("host", "port", "headless", "no_open")})

    monkeypatch.setattr(
        "odoo_instance_sdk.commands.cli_parts.monitor.serve_monitor", fake_run_server
    )
    result = CliRunner().invoke(cli, ["monitor", "--host", "127.0.0.1", "--port", "8111"])
    assert result.exit_code == 0, result.output
    assert captured["port"] == 8111
    assert captured["host"] == "127.0.0.1"
    assert captured["headless"] is False
    assert captured["no_open"] is False


@pytest.mark.dashboard
def test_monitor_cli_server_boundary_preserves_v3_observation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    observed_at = datetime(2026, 8, 24, tzinfo=UTC)

    class Monitor:
        def snapshot(self, project_id: str | None = None) -> Snapshot:
            assert project_id == "project_x"
            return Snapshot(
                schema_version=3,
                generated_at=observed_at,
                projects=(),
                environments=(),
                observation=SnapshotObservation(
                    schema_version=3,
                    observed_at=observed_at,
                    requested_sections=("catalogue", "runtime"),
                    completed_sections=("catalogue",),
                    unknown_sections=("runtime",),
                    sections=(
                        SnapshotSectionObservation(section="catalogue", observed_at=observed_at),
                        SnapshotSectionObservation(
                            section="runtime",
                            observed_at=observed_at,
                            complete=False,
                            reason="runtime observation unavailable",
                        ),
                    ),
                ),
            )

    def fake_run_server(**_: Any) -> None:
        from odoo_instance_sdk.http.app import create_app

        with TestClient(
            create_app(headless=True, monitor=Monitor()), base_url="http://localhost"
        ) as client:
            response = client.get("/api/v1/snapshot?project_id=project_x")
        assert response.status_code == 200
        assert response.json()["observation"]["unknown_sections"] == ["runtime"]

    monkeypatch.setattr(
        "odoo_instance_sdk.commands.cli_parts.monitor.serve_monitor", fake_run_server
    )
    result = CliRunner().invoke(cli, ["monitor", "--headless", "--no-open"])
    assert result.exit_code == 0, result.output


@pytest.mark.unit
def test_monitor_missing_dashboard_extra_exits_one_with_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def raising_run_server(**_kwargs: Any) -> None:
        raise SystemExit(
            "monitor command requires the dashboard extra: "
            "pip install odoo-instance-sdk[dashboard] (no module named 'uvicorn')"
        )

    monkeypatch.setattr(
        "odoo_instance_sdk.commands.cli_parts.monitor.serve_monitor", raising_run_server
    )
    result = CliRunner().invoke(cli, ["monitor", "--headless"])
    # SystemExit raised inside the command propagates as exit 1.
    assert result.exit_code == 1
    assert "pip install odoo-instance-sdk[dashboard]" in result.output


@pytest.mark.unit
def test_monitor_missing_extra_hint_in_exception_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The hint must appear in the CLI output (stderr or stdout) so a human
    # running without the extra sees the actionable install command.
    def raising_run_server(**_kwargs: Any) -> None:
        raise SystemExit("pip install odoo-instance-sdk[dashboard] (missing uvicorn)")

    monkeypatch.setattr(
        "odoo_instance_sdk.commands.cli_parts.monitor.serve_monitor", raising_run_server
    )
    result = CliRunner().invoke(cli, ["monitor"])
    assert result.exit_code == 1
    assert "[dashboard]" in result.output


@pytest.mark.unit
def test_monitor_external_forwards_settings_to_the_public_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}
    from odoo_instance_sdk.internal import monitor_lifecycle

    canonical_settings = Path("/owner/config/publication.toml")
    monkeypatch.setattr(monitor_lifecycle, "_require_dashboard_extra", lambda: None)
    monkeypatch.setattr(
        monitor_lifecycle, "_resolve_endpoint", lambda _host, _port: ("127.0.0.1", 8123)
    )
    monkeypatch.setattr(
        monitor_lifecycle, "monitor_argv", lambda **kwargs: captured.update(argv=kwargs) or ()
    )

    def fake_run_server(**kwargs: Any) -> None:
        monitor_lifecycle.serve_monitor_command(**kwargs)

    monkeypatch.setattr(
        "odoo_instance_sdk.commands.cli_parts.monitor.serve_monitor", fake_run_server
    )
    result = CliRunner().invoke(
        cli,
        [
            "monitor",
            "--external",
            "--settings",
            str(canonical_settings),
            "--headless",
            "--no-open",
        ],
    )

    assert result.exit_code == 0, result.output
    assert captured["argv"]["settings"] == canonical_settings
    assert captured["argv"]["headless"] is True


@pytest.mark.unit
def test_monitor_external_default_forwards_canonical_settings_to_the_public_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}
    from odoo_instance_sdk.internal import monitor_lifecycle

    canonical_settings = Path("/owner/config/publication.toml")
    monkeypatch.setattr(monitor_lifecycle, "_require_dashboard_extra", lambda: None)
    monkeypatch.setattr(
        monitor_lifecycle, "get_publication_config_path", lambda: canonical_settings
    )
    monkeypatch.setattr(
        monitor_lifecycle, "_resolve_endpoint", lambda _host, _port: ("127.0.0.1", 8123)
    )
    monkeypatch.setattr(
        monitor_lifecycle, "monitor_argv", lambda **kwargs: captured.update(argv=kwargs) or ()
    )

    def fake_run_server(**kwargs: Any) -> None:
        monitor_lifecycle.serve_monitor_command(**kwargs)

    monkeypatch.setattr(
        "odoo_instance_sdk.commands.cli_parts.monitor.serve_monitor", fake_run_server
    )
    result = CliRunner().invoke(cli, ["monitor", "start", "--external", "--headless", "--no-open"])

    assert result.exit_code == 0, result.output
    assert captured["argv"]["settings"] == canonical_settings


@pytest.mark.unit
def test_external_monitor_readiness_uses_tls_panel_auth_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import nullcontext
    from email.message import Message
    from urllib.error import HTTPError

    from odoo_instance_sdk.internal import monitor_lifecycle

    settings = Path("/owner/config/publication.toml")
    publication = type(
        "Settings",
        (),
        {
            "panel_host_label": "panel",
            "domain_suffix": "example.test",
        },
    )()
    monkeypatch.setattr(
        "odoo_instance_sdk.resources.publication.PublicationSettings.load",
        classmethod(lambda cls, path=None: publication),
    )
    monkeypatch.setattr(
        "odoo_instance_sdk.internal.monitor_lifecycle.socket.create_connection",
        lambda *_args, **_kwargs: nullcontext(),
    )
    requested: list[str] = []

    def protected_panel(url: str, *, timeout: float) -> object:
        requested.append(url)
        headers = Message()
        headers["WWW-Authenticate"] = 'Basic realm="panel"'
        raise HTTPError(url, 401, "authentication required", headers, None)

    monkeypatch.setattr(
        "odoo_instance_sdk.internal.monitor_lifecycle.urllib.request.urlopen", protected_panel
    )
    monitor_lifecycle._wait_ready("127.0.0.1", 8123, settings=settings)

    assert requested == ["https://panel.example.test/healthz"]


@pytest.mark.unit
def test_external_monitor_readiness_rejects_an_unauthenticated_panel_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import nullcontext

    from odoo_instance_sdk.exceptions import InstanceConfigurationError
    from odoo_instance_sdk.internal import monitor_lifecycle

    settings = Path("/owner/config/publication.toml")
    publication = type(
        "Settings",
        (),
        {"panel_host_label": "panel", "domain_suffix": "example.test"},
    )()
    monkeypatch.setattr(
        "odoo_instance_sdk.resources.publication.PublicationSettings.load",
        classmethod(lambda cls, path=None: publication),
    )
    monkeypatch.setattr(
        "odoo_instance_sdk.internal.monitor_lifecycle.socket.create_connection",
        lambda *_args, **_kwargs: nullcontext(),
    )
    clock = iter((0.0, 0.0, 31.0))
    monkeypatch.setattr(
        "odoo_instance_sdk.internal.monitor_lifecycle.time.monotonic", lambda: next(clock)
    )
    monkeypatch.setattr(
        "odoo_instance_sdk.internal.monitor_lifecycle.time.sleep", lambda _delay: None
    )
    monkeypatch.setattr(
        "odoo_instance_sdk.internal.monitor_lifecycle.urllib.request.urlopen",
        lambda *_args, **_kwargs: nullcontext(type("Response", (), {"status": 200})()),
    )

    with pytest.raises(InstanceConfigurationError, match="did not require authentication"):
        monitor_lifecycle._wait_ready("127.0.0.1", 8123, settings=settings)


@pytest.mark.unit
def test_monitor_settings_require_explicit_external_mode() -> None:
    result = CliRunner().invoke(cli, ["monitor", "--settings", "/tmp/publication.toml"])
    assert result.exit_code == 2
    assert "requires --external" in result.output
