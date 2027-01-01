from __future__ import annotations

import socket
import sys
import types
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from odoo_instance_sdk.http import app as serve
from odoo_instance_sdk.models import (
    ClusterContainer,
    ClusterEndpoint,
    ClusterMetrics,
    ClusterSnapshot,
    DatabaseFootprint,
    EnvironmentArtifacts,
    EnvironmentSnapshot,
    EnvironmentState,
    GitActivity,
    GitActivityState,
    PgAdminEligibility,
    PgAdminEligibilityState,
    PidScope,
    PostgresClusterState,
    ProjectStorageFootprint,
    ProjectSummary,
    PythonEnvFootprint,
    RuntimeMetrics,
    RuntimeState,
    Snapshot,
    SnapshotObservation,
    SnapshotSectionObservation,
    StorageFootprint,
)


# This module exercises the built-in FastAPI server.  Core CI deliberately
# installs no dashboard extras; command-level missing-extra behavior is covered
# separately in test_cli_monitor.py.
@pytest.mark.dashboard
def test_dashboard_dependencies_are_installed() -> None:
    import fastapi  # noqa: F401
    import psutil  # noqa: F401
    import uvicorn  # noqa: F401


# --------------------------------------------------------------------- _select_port
def _occupy(port: int) -> socket.socket:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", port))
    s.listen(1)
    return s


def test_select_port_explicit_free() -> None:
    # Use an unlikely-to-be-occupied high port.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]
    assert serve._select_port("127.0.0.1", free) == free


def test_select_port_ipv6_loopback_free() -> None:
    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
        probe.bind(("::1", 0))
        free = probe.getsockname()[1]
    assert serve._select_port("::1", free) == free


def test_select_port_explicit_occupied() -> None:
    s = _occupy(0)
    occupied = s.getsockname()[1]
    try:
        with pytest.raises(SystemExit) as exc:
            serve._select_port("127.0.0.1", occupied)
        assert str(occupied) in str(exc.value)
    finally:
        s.close()


def test_select_port_none_uses_default_when_free(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(serve, "_is_port_free", lambda _h, p: p == serve._DEFAULT_PORT)
    assert serve._select_port("127.0.0.1", None) == serve._DEFAULT_PORT


def test_select_port_none_scans_when_default_occupied(monkeypatch: pytest.MonkeyPatch) -> None:
    free = serve._SCAN_START + 3

    def is_free(_h: str, p: int) -> bool:
        return p == free

    monkeypatch.setattr(serve, "_is_port_free", is_free)
    assert serve._select_port("127.0.0.1", None) == free


def test_select_port_never_uses_8070_8099(monkeypatch: pytest.MonkeyPatch) -> None:
    chosen: list[int] = []

    def is_free(_h: str, p: int) -> bool:
        chosen.append(p)
        return p == 8080  # inside the forbidden range

    monkeypatch.setattr(serve, "_is_port_free", is_free)
    with pytest.raises(SystemExit):
        serve._select_port("127.0.0.1", None)
    # The forbidden range is never probed.
    assert all(p < 8070 or p > 8099 for p in chosen)


def test_select_port_none_all_occupied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(serve, "_is_port_free", lambda _h, _p: False)
    with pytest.raises(SystemExit) as exc:
        serve._select_port("127.0.0.1", None)
    assert "8069" in str(exc.value)
    assert "8100-8120" in str(exc.value)


# --------------------------------------------------------------------- import guard
def test_run_server_missing_dashboard_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("odoo_instance_sdk.http.app.importlib.util.find_spec", lambda _name: None)
    with pytest.raises(SystemExit) as exc:
        serve.run_server(headless=True)
    msg = str(exc.value)
    assert "dashboard" in msg
    assert "pip install odoo-instance-sdk[dashboard]" in msg


@pytest.mark.parametrize("missing", ["fastapi", "uvicorn"])
def test_run_server_missing_each_dashboard_dependency(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    import importlib.util
    from importlib.machinery import ModuleSpec

    real_find = importlib.util.find_spec

    def fake_find(name: str, package: str | None = None) -> ModuleSpec | None:
        if name == missing:
            return None
        return real_find(name, package)

    monkeypatch.setattr("odoo_instance_sdk.http.app.importlib.util.find_spec", fake_find)
    with pytest.raises(SystemExit) as exc:
        serve.run_server(headless=True)
    # ``SystemExit(<message>)`` is a process exit status of 1 while retaining
    # the actionable installation hint on stderr.
    assert exc.value.code != 0
    assert "pip install odoo-instance-sdk[dashboard]" in str(exc.value)


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.10", "example.test"])
def test_run_server_rejects_unauthenticated_network_bind(host: str) -> None:
    with pytest.raises(SystemExit, match="loopback"):
        serve.run_server(host=host, headless=True)


def test_monitor_child_external_mode_registers_panel_and_disables_uvicorn_proxy_trust(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}
    settings = types.SimpleNamespace(
        panel_host_label="panel",
        domain_suffix="example.test",
        trusted_proxy_addresses=("10.0.0.2",),
    )
    fake_uvicorn = types.ModuleType("uvicorn")
    setattr(fake_uvicorn, "run", lambda app, **kwargs: captured.update(kwargs))
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    from odoo_instance_sdk.internal import monitor_program

    monkeypatch.setattr(monitor_program, "uvicorn", fake_uvicorn)
    monkeypatch.setattr(
        monitor_program,
        "create_app",
        lambda **kwargs: captured.update(app=kwargs) or object(),
    )
    monkeypatch.setattr(
        "odoo_instance_sdk.resources.publication.PublicationSettings.load",
        classmethod(lambda cls, path=None: settings),
    )
    monkeypatch.setattr(
        monitor_program,
        "monitor_route_command",
        lambda endpoint, *, settings: types.SimpleNamespace(
            run=lambda: captured.update(route=(endpoint, settings))
        ),
    )
    opened: list[str] = []

    def remember(url: str) -> None:
        opened.append(url)

    monkeypatch.setattr("webbrowser.open", remember)

    monitor_program.serve(
        host="127.0.0.1",
        port=8123,
        headless=False,
        settings=Path("/tmp/publication.toml"),
    )

    assert captured["route"] == ("http://127.0.0.1:8123", settings)
    configured_proxy = captured["app"]["external_proxy"]
    assert configured_proxy.allowed_hosts == ("panel.example.test",)
    assert configured_proxy.trusted_proxy_addresses == ("10.0.0.2",)
    assert configured_proxy.instance_hosts == ()
    assert opened == []
    assert captured["proxy_headers"] is False
    assert captured["forwarded_allow_ips"] == ""


@pytest.mark.dashboard
def test_monitor_child_uses_real_app_factory_for_external_host_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from odoo_instance_sdk.internal import monitor_program, publication_routes

    settings = types.SimpleNamespace(
        panel_host_label="panel",
        domain_suffix="example.test",
        trusted_proxy_addresses=("10.0.0.2",),
    )
    routes = (
        types.SimpleNamespace(owner_kind="environment", external_url="https://owned.example.test"),
        types.SimpleNamespace(
            owner_kind="panel", external_url="https://ignored-panel.example.test"
        ),
    )
    monkeypatch.setattr(publication_routes, "read_owned_routes", lambda: routes)
    monkeypatch.setattr(
        "odoo_instance_sdk.resources.publication.PublicationSettings.load",
        classmethod(lambda cls, path=None: settings),
    )
    monkeypatch.setattr(
        monitor_program,
        "monitor_route_command",
        lambda *_args, **_kwargs: types.SimpleNamespace(run=lambda: "registered"),
    )
    captured: dict[str, Any] = {}

    def run(app: Any, **kwargs: Any) -> None:
        captured.update(kwargs)
        with TestClient(app, client=("10.0.0.2", 1234)) as client:
            headers = {
                "x-forwarded-proto": "https",
                "x-forwarded-host": "owned.example.test",
            }
            captured["owned"] = client.get(
                "/healthz", headers={**headers, "host": "owned.example.test"}
            ).status_code
            captured["panel"] = client.get(
                "/healthz",
                headers={
                    "x-forwarded-proto": "https",
                    "x-forwarded-host": "ignored-panel.example.test",
                    "host": "ignored-panel.example.test",
                },
            ).status_code
            captured["unknown"] = client.get(
                "/healthz",
                headers={
                    "x-forwarded-proto": "https",
                    "x-forwarded-host": "unknown.example.test",
                    "host": "unknown.example.test",
                },
            ).status_code
        with TestClient(app, client=("127.0.0.1", 1234)) as direct_client:
            captured["direct"] = direct_client.get(
                "/healthz",
                headers={
                    "x-forwarded-proto": "https",
                    "x-forwarded-host": "owned.example.test",
                    "host": "owned.example.test",
                },
            ).status_code

    fake_uvicorn = types.ModuleType("uvicorn")
    setattr(fake_uvicorn, "run", run)
    monkeypatch.setattr(monitor_program, "uvicorn", fake_uvicorn)
    monitor_program.serve(
        host="127.0.0.1", port=8123, headless=True, settings=Path("/canonical/publication.toml")
    )

    assert captured["owned"] == 200
    assert captured["panel"] == 400
    assert captured["unknown"] == 400
    assert captured["direct"] == 400
    assert captured["proxy_headers"] is False
    assert captured["forwarded_allow_ips"] == ""


def test_run_server_rejects_non_loopback_external_bind() -> None:
    from odoo_instance_sdk.http.app import ExternalProxyConfig

    proxy = ExternalProxyConfig(
        allowed_hosts=("panel.example.test",),
        trusted_proxy_addresses=("10.0.0.2",),
    )
    with pytest.raises(SystemExit, match="loopback"):
        serve.run_server(host="0.0.0.0", external_proxy=proxy, headless=True)


# --------------------------------------------------------------------- FastAPI routes
def _client(headless: bool, monitor: Any = None):  # type: ignore[no-untyped-def]
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    return TestClient(
        serve.create_app(headless=headless, monitor=monitor), base_url="http://localhost"
    )


@pytest.mark.dashboard
def test_healthz() -> None:
    with _client(headless=True) as client:
        resp = client.get("/healthz")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}


@pytest.mark.dashboard
def test_untrusted_host_is_rejected() -> None:
    with _client(headless=True) as client:
        response = client.get("/healthz", headers={"host": "attacker.example"})
    assert response.status_code == 400


@pytest.mark.dashboard
def test_external_proxy_allows_owned_and_configured_instance_hosts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from odoo_instance_sdk.http import app as http_app
    from odoo_instance_sdk.http.app import ExternalProxyConfig
    from odoo_instance_sdk.internal import publication_routes

    monkeypatch.setattr(
        publication_routes,
        "read_owned_routes",
        lambda: (
            types.SimpleNamespace(
                owner_kind="instance",
                external_url="https://instance.example.test",
            ),
            types.SimpleNamespace(
                owner_kind="panel",
                external_url="https://ignored.example.test",
            ),
        ),
    )
    app = http_app.create_app(
        headless=True,
        external_proxy=ExternalProxyConfig(
            allowed_hosts=("panel.example.test",),
            trusted_proxy_addresses=("10.0.0.2",),
            instance_hosts=("configured.example.test",),
        ),
    )
    from fastapi.testclient import TestClient

    with TestClient(app, client=("10.0.0.2", 1234)) as client:
        accepted = client.get(
            "/healthz",
            headers={
                "host": "instance.example.test",
                "x-forwarded-host": "instance.example.test",
                "x-forwarded-proto": "https",
            },
        )
        configured = client.get(
            "/healthz",
            headers={
                "host": "configured.example.test",
                "x-forwarded-host": "configured.example.test",
                "x-forwarded-proto": "https",
            },
        )
        rejected = client.get(
            "/healthz",
            headers={
                "host": "unknown.example.test",
                "x-forwarded-host": "unknown.example.test",
                "x-forwarded-proto": "https",
            },
        )
    assert accepted.status_code == 200
    assert configured.status_code == 200
    assert rejected.status_code == 400


@pytest.mark.parametrize("host", ["[::1]", "[::1]:8069", "::1"])
@pytest.mark.dashboard
def test_ipv6_loopback_host_is_accepted(host: str) -> None:
    with _client(headless=True) as client:
        response = client.get("/healthz", headers={"host": host})
    assert response.status_code == 200


@pytest.mark.dashboard
def test_snapshot_ok() -> None:
    with _client(headless=True) as client:
        resp = client.get("/api/v1/snapshot")
        assert resp.status_code == 200
        payload = resp.json()
        assert "schema_version" in payload
        assert "projects" in payload
        assert "environments" in payload


@pytest.mark.dashboard
def test_snapshot_initializes_a_fresh_default_catalog_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The default monitor remains usable before any mutable root exists."""
    data_root = tmp_path / "xdg-data"
    from odoo_instance_sdk.internal import paths

    def get_data_root(*, ensure_exists: bool = True) -> Path:
        if ensure_exists:
            data_root.mkdir(parents=True, exist_ok=True)
        return data_root

    monkeypatch.setattr(paths, "get_data_root", get_data_root)

    def get_catalog_path(*, ensure_exists: bool = True) -> Path:
        return paths.get_data_root(ensure_exists=ensure_exists) / "catalog.sqlite3"

    monkeypatch.setattr(paths, "get_catalog_path", get_catalog_path)
    assert not data_root.exists()

    with _client(headless=True) as client:
        response = client.get("/api/v1/snapshot")

    assert response.status_code == 200, response.text
    assert data_root.is_dir()


@pytest.mark.dashboard
def test_snapshot_reuses_injected_monitor_and_forwards_filter() -> None:
    class Monitor:
        def __init__(self) -> None:
            self.calls: list[str | None] = []

        def snapshot(self, project_id: str | None = None) -> Snapshot:
            self.calls.append(project_id)
            return Snapshot(
                schema_version=3,
                generated_at=datetime.now(UTC),
                projects=(),
                environments=(),
            )

    monitor = Monitor()
    with _client(headless=True, monitor=monitor) as client:
        assert client.get("/api/v1/snapshot?project_id=project_x").status_code == 200
        assert client.get("/api/v1/snapshot").status_code == 200
    assert monitor.calls == ["project_x", None]


@pytest.mark.dashboard
def test_snapshot_server_round_trips_v3_observation_metadata() -> None:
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

    with _client(headless=True, monitor=Monitor()) as client:
        response = client.get("/api/v1/snapshot?project_id=project_x")

    assert response.status_code == 200
    payload = response.json()
    assert payload["schema_version"] == 3
    assert payload["observation"]["requested_sections"] == ["catalogue", "runtime"]
    assert payload["observation"]["unknown_sections"] == ["runtime"]
    assert payload["observation"]["sections"][1] == {
        "section": "runtime",
        "observed_at": "2026-08-24T00:00:00Z",
        "source_age_seconds": None,
        "complete": False,
        "reason": "runtime observation unavailable",
    }


@pytest.mark.dashboard
def test_snapshot_has_exact_json_content_type_and_body() -> None:
    class Monitor:
        def snapshot(self, project_id: str | None = None) -> Snapshot:
            assert project_id == "project_x"
            return Snapshot(
                schema_version=3,
                generated_at=datetime(2026, 8, 24, tzinfo=UTC),
                projects=(
                    ProjectSummary(
                        storage=ProjectStorageFootprint(total_bytes=None, complete=False),
                        id="project_x",
                        name="x",
                        display_hint="x",
                        repository_root="/tmp/x",
                        environment_count=1,
                        cluster=ClusterSnapshot(
                            mode="compose",
                            owned=True,
                            state=PostgresClusterState.HEALTHY,
                            endpoint=ClusterEndpoint(host="127.0.0.1", port=5432),
                            container=ClusterContainer(
                                id="container",
                                name="postgres",
                                image="postgres:16",
                                pid=7,
                                pid_scope=PidScope.DOCKER_VM,
                            ),
                            metrics=ClusterMetrics(
                                cpu_percent=2.5,
                                memory_usage_bytes=1,
                                memory_limit_bytes=2,
                                volume_usage_bytes=None,
                                sampled_at=None,
                            ),
                            unavailability_reason=None,
                            sampled_at=None,
                        ),
                        runtime=None,
                    ),
                ),
                environments=(
                    EnvironmentSnapshot(
                        id="env_x",
                        project_id="project_x",
                        name="x",
                        branch="main",
                        short_sha="abc1234",
                        db_mode="shared",
                        database="db_x",
                        lifecycle_state=EnvironmentState.READY,
                        allocated_http_port=8069,
                        observed_port=None,
                        artifacts=EnvironmentArtifacts(
                            worktree_exists=True,
                            worktree_registered=True,
                            config_exists=True,
                            python_exists=True,
                            python_contained=True,
                            dependency_lock_exists=True,
                            backup_exists=None,
                        ),
                        runtime=RuntimeMetrics(
                            state=RuntimeState.READY,
                            root_pid=1,
                            child_pids=(2, 3),
                            process_count=3,
                            cpu_percent=1.5,
                            memory_bytes=1024,
                            started_at=None,
                            http_url="http://127.0.0.1:8069",
                            http_port=8069,
                            database_name="db_x",
                            commit_sha="abc",
                            branch="main",
                        ),
                        git=GitActivity(
                            default_branch="main",
                            head_sha="abc",
                            short_sha="abc",
                            branch="main",
                            ahead=0,
                            behind=0,
                            diff=None,
                            state=GitActivityState.CLEAN,
                        ),
                        storage=StorageFootprint(
                            total_bytes=3,
                            complete=True,
                            worktree_bytes=1,
                            python_environment=PythonEnvFootprint(owned=True, bytes=1),
                            database=DatabaseFootprint(
                                owned=False,
                                postgres_bytes=None,
                                filestore_bytes=None,
                                total_bytes=None,
                            ),
                            other_files_bytes=1,
                        ),
                        pgadmin=PgAdminEligibility(state=PgAdminEligibilityState.ELIGIBLE),
                    ),
                ),
            )

    with _client(headless=True, monitor=Monitor()) as client:
        response = client.get("/api/v1/snapshot?project_id=project_x")
    assert response.headers["content-type"] == "application/json"
    payload = response.json()
    payload["generated_at"] = "<generated_at>"
    assert payload == {
        "schema_version": 3,
        "generated_at": "<generated_at>",
        "projects": [
            {
                "id": "project_x",
                "name": "x",
                "display_hint": "x",
                "repository_root": "/tmp/x",
                "environment_count": 1,
                "runtime": None,
                "storage": {"total_bytes": None, "complete": False, "backup_bytes": None},
                "cluster": {
                    "mode": "compose",
                    "owned": True,
                    "state": "healthy",
                    "endpoint": {"host": "127.0.0.1", "port": 5432},
                    "container": {
                        "id": "container",
                        "name": "postgres",
                        "image": "postgres:16",
                        "pid": 7,
                        "pid_scope": "docker_vm",
                    },
                    "metrics": {
                        "cpu_percent": 2.5,
                        "memory_usage_bytes": 1,
                        "memory_limit_bytes": 2,
                        "volume_usage_bytes": None,
                        "sampled_at": None,
                    },
                    "unavailability_reason": None,
                    "sampled_at": None,
                    "server": None,
                    "server_unavailability_reason": None,
                },
                "publication": {
                    "state": "unpublished",
                    "external_url": None,
                    "reason": None,
                    "route_identity": None,
                },
                "backup_freshness": {"downloaded_at": None, "age_seconds": None},
            }
        ],
        "environments": [
            {
                "id": "env_x",
                "project_id": "project_x",
                "name": "x",
                "branch": "main",
                "short_sha": "abc1234",
                "db_mode": "shared",
                "database": "db_x",
                "lifecycle_state": "ready",
                "allocated_http_port": 8069,
                "observed_port": None,
                "artifacts": {
                    "worktree_exists": True,
                    "worktree_registered": True,
                    "config_exists": True,
                    "python_exists": True,
                    "python_contained": True,
                    "dependency_lock_exists": True,
                    "backup_exists": None,
                },
                "runtime": {
                    "state": "ready",
                    "root_pid": 1,
                    "child_pids": [2, 3],
                    "process_count": 3,
                    "cpu_percent": 1.5,
                    "memory_bytes": 1024,
                    "started_at": None,
                    "http_url": "http://127.0.0.1:8069",
                    "http_port": 8069,
                    "database_name": "db_x",
                    "commit_sha": "abc",
                    "branch": "main",
                    "create_time": None,
                    "cpu_seconds": None,
                    "sampled_at": None,
                },
                "publication": {
                    "state": "unpublished",
                    "external_url": None,
                    "reason": None,
                    "route_identity": None,
                },
                "git": {
                    "default_branch": "main",
                    "head_sha": "abc",
                    "short_sha": "abc",
                    "branch": "main",
                    "ahead": 0,
                    "behind": 0,
                    "diff": None,
                    "state": "clean",
                },
                "storage": {
                    "total_bytes": 3,
                    "complete": True,
                    "worktree_bytes": 1,
                    "python_environment": {"owned": True, "bytes": 1},
                    "database": {
                        "owned": False,
                        "postgres_bytes": None,
                        "filestore_bytes": None,
                        "total_bytes": None,
                    },
                    "other_files_bytes": 1,
                },
                "pgadmin": {"state": "eligible"},
                "backup_freshness": {"downloaded_at": None, "age_seconds": None},
            }
        ],
        "observation": None,
    }


@pytest.mark.dashboard
def test_snapshot_project_filter_unknown() -> None:
    with _client(headless=True) as client:
        resp = client.get("/api/v1/snapshot?project_id=does-not-exist")
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["projects"] == []
        assert payload["environments"] == []


@pytest.mark.dashboard
def test_snapshot_legacy_monitor_error_500(monkeypatch: pytest.MonkeyPatch) -> None:
    from odoo_instance_sdk.exceptions import MonitorError
    from odoo_instance_sdk.resources import monitor as monitor_mod

    def boom(self: Any, project_id: str | None = None) -> Any:
        raise MonitorError("boom-with-secret-/abs/path")

    monkeypatch.setattr(monitor_mod.EnvironmentMonitor, "snapshot", boom)
    with _client(headless=True) as client:
        resp = client.get("/api/v1/snapshot")
        assert resp.status_code == 500
        body = resp.json()
        assert body["code"] == "monitor_snapshot_failed"
        assert body["message"] == "monitor snapshot failed"
        # Redacted: no secrets/paths leak.
        assert "/abs/path" not in resp.text
        assert "boom" not in resp.text


@pytest.mark.dashboard
def test_snapshot_monitor_error_500(monkeypatch: pytest.MonkeyPatch) -> None:
    from odoo_instance_sdk.exceptions import MonitorError
    from odoo_instance_sdk.resources import monitor as monitor_mod

    def boom(self: Any, project_id: str | None = None) -> Any:
        raise MonitorError("process metrics unavailable")

    monkeypatch.setattr(monitor_mod.EnvironmentMonitor, "snapshot", boom)
    with _client(headless=True) as client:
        resp = client.get("/api/v1/snapshot")
        assert resp.status_code == 500
        body = resp.json()
        assert body == {
            "code": "monitor_snapshot_failed",
            "message": "monitor snapshot failed",
        }


@pytest.mark.dashboard
def test_headless_no_static_mount() -> None:
    with _client(headless=True) as client:
        # No SPA mount in headless mode: "/" is not a static file.
        resp = client.get("/")
        assert resp.status_code == 404


@pytest.mark.dashboard
def test_ui_no_dist_fails_actionably(monkeypatch: pytest.MonkeyPatch) -> None:
    """UI mode must never silently become an API-only service."""
    monkeypatch.setattr(serve, "_WEB_DIST", Path("/nonexistent/dist-xyz"))
    with pytest.raises(RuntimeError, match="SPA assets are missing"):
        serve.create_app(headless=False)
    with _client(headless=True) as client:
        assert client.get("/healthz").status_code == 200
