from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import textwrap
import uuid
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock, patch

import msgspec
import pytest

from odoo_instance_sdk.config import InstanceConfig
from odoo_instance_sdk.exceptions import (
    BackupCorruptError,
    BackupInsufficientDiskError,
    BackupNotAvailableError,
    ConfigError,
    DatabaseAlreadyExistsError,
    EnvironmentConflictError,
    EnvironmentNotFoundError,
    InstanceConfigurationError,
    SecretStoreCorruptError,
    SecretStoreRecordError,
    StalePlanError,
    UnplannedStepError,
)
from odoo_instance_sdk.execution import Command, JsonValue, ProcessStep
from odoo_instance_sdk.internal.applied_settings import (
    LEGACY_UNKNOWN_APPLIED_SETTINGS_JSON,
    decode_applied_settings,
)
from odoo_instance_sdk.internal.dbprep import source as source_module
from odoo_instance_sdk.internal.proc import (
    PreparedProcess,
    PreparedStep,
    ProcessHandle,
    ProcessResult,
    ProcessTimeoutError,
    RecordingExecutor,
    StepObserver,
)
from odoo_instance_sdk.internal.secret_store import SecretStore
from odoo_instance_sdk.models import (
    Backup,
    BackupFormat,
    BackupFreshness,
    BackupProvenanceComparison,
    BackupProvenanceStatus,
    Database,
    DatabasePreparationAction,
    DatabaseRefreshOptions,
    NoBackup,
    StartConfig,
)
from odoo_instance_sdk.resources.environment import (
    DevelopmentEnvironment,
    EnvironmentCheckoutOptions,
    EnvironmentDatabaseMode,
    EnvironmentState,
)
from odoo_instance_sdk.resources.environment.checkout_filestore import verify_copy_filestore
from odoo_instance_sdk.resources.environment.checkout_planning import _CHECKOUT_WORKTREE_TIMEOUT
from odoo_instance_sdk.resources.environment.checkout_source_runtime import _source_auxiliary_python
from odoo_instance_sdk.resources.instance import InstanceFactory, OdooInstance

FIXED_NOW = datetime(2026, 9, 26, 21, 30, tzinfo=UTC)


def test_copy_filestore_verifier_keeps_contained_regular_file_intact(tmp_path: Path) -> None:
    from_result = ProcessResult((), 0, "6173736574", "", 0.0, None, ())
    target = tmp_path / "data" / "filestore" / "target"
    target.mkdir(parents=True)
    (target / "asset").write_bytes(b"restored")

    verify_copy_filestore(from_result, tmp_path / "data", "target")
    assert (target / "asset").read_bytes() == b"restored"


@pytest.mark.parametrize(
    "rows", ("6d697373696e67", "2e2e2f657363617065"), ids=("missing", "traversal")
)
def test_copy_filestore_verification_rejects_missing_and_traversal(
    tmp_path: Path, rows: str
) -> None:
    target = tmp_path / "data" / "filestore" / "target"
    target.mkdir(parents=True)
    result = ProcessResult((), 0, rows, "", 0.0, None, ())

    with pytest.raises(InstanceConfigurationError):
        verify_copy_filestore(result, tmp_path / "data", "target")


def _make_symlink_entry(target: Path, entry: Path) -> str:
    (target / "regular-asset").write_bytes(b"restored")
    entry.symlink_to(target / "regular-asset")
    return "asset"


def _make_intermediate_symlink_entry(target: Path, _entry: Path) -> str:
    outside = target / "outside"
    outside.mkdir()
    (outside / "asset").write_bytes(b"restored")
    (target / "sub").symlink_to(outside, target_is_directory=True)
    return "sub/asset"


def _make_fifo_entry(_target: Path, entry: Path) -> str:
    os.mkfifo(entry)
    return "asset"


@pytest.mark.parametrize(
    "make_entry",
    (_make_symlink_entry, _make_intermediate_symlink_entry, _make_fifo_entry),
    ids=("file-symlink", "intermediate-symlink", "fifo"),
)
def test_copy_filestore_verification_rejects_symlinked_and_non_regular_targets(
    tmp_path: Path, make_entry: Callable[[Path, Path], str]
) -> None:
    target = tmp_path / "data" / "filestore" / "target"
    target.mkdir(parents=True)
    entry = target / "asset"
    store_fname = make_entry(target, entry)
    result = ProcessResult(
        argv=(),
        returncode=0,
        stdout=store_fname.encode().hex(),
        stderr="",
        duration=0.0,
        cwd=None,
        environment=(),
    )
    with pytest.raises(InstanceConfigurationError):
        verify_copy_filestore(result, tmp_path / "data", "target")


def _symlink_filestore_root(data: Path, external: Path) -> None:
    filestore = data / "filestore"
    filestore.mkdir(parents=True)
    filestore.rmdir()
    filestore.symlink_to(external, target_is_directory=True)


def _symlink_database_root(data: Path, external: Path) -> None:
    filestore = data / "filestore"
    filestore.mkdir(parents=True)
    (filestore / "target").symlink_to(external / "target", target_is_directory=True)


def _make_public_filestore_root_symlink(data: Path, target_db: str) -> None:
    alternate = data / "filestore-alternate"
    target = alternate / target_db
    target.mkdir(parents=True, exist_ok=True)
    (target / "asset").write_bytes(b"restored")
    filestore = data / "filestore"
    if filestore.is_symlink():
        filestore.unlink()
    elif filestore.exists():
        shutil.rmtree(filestore)
    filestore.symlink_to(alternate, target_is_directory=True)


def _make_public_database_root_symlink(data: Path, target_db: str) -> None:
    alternate = data / "filestore-alternate"
    target = alternate / target_db
    target.mkdir(parents=True, exist_ok=True)
    (target / "asset").write_bytes(b"restored")
    filestore = data / "filestore"
    filestore.mkdir(parents=True, exist_ok=True)
    target_link = filestore / target_db
    if target_link.is_symlink() or target_link.is_file():
        target_link.unlink()
    elif target_link.exists():
        shutil.rmtree(target_link)
    target_link.symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize(
    "make_root",
    (_symlink_filestore_root, _symlink_database_root),
    ids=("filestore-root", "database-root"),
)
def test_copy_filestore_verification_rejects_symlinked_roots(
    tmp_path: Path, make_root: Callable[[Path, Path], None]
) -> None:
    data = tmp_path / "data"
    external = tmp_path / "external"
    target = external / "target"
    target.mkdir(parents=True)
    (target / "asset").write_bytes(b"restored")
    make_root(data, external)
    result = ProcessResult((), 0, "6173736574", "", 0.0, None, ())
    with pytest.raises(InstanceConfigurationError):
        verify_copy_filestore(result, data, "target")


def _prepare_credential_hit(store: SecretStore) -> None:
    store.create_remote_odoo("https://staging.example", "encrypted-secret")


def _prepare_credential_absence(_store: SecretStore) -> None:
    pass


def _prepare_broken_credential_store(store: SecretStore) -> None:
    _prepare_credential_hit(store)
    store.key_path.unlink()


def _prepare_invalid_credential_record(store: SecretStore) -> None:
    _prepare_credential_hit(store)
    driver = __import__("sqlcipher3.dbapi2", fromlist=["connect"])
    connection = driver.connect(str(store.store_path))
    connection.execute(f"PRAGMA key = \"x'{store.key_path.read_bytes().hex()}'\"")
    connection.execute("UPDATE remote_odoo_secret SET master_password = ''")
    connection.commit()
    connection.close()


def test_copy_source_manager_uses_existing_project_python_before_owned_venv(
    tmp_path: Path,
) -> None:
    source_python = tmp_path / "source-python"
    source_python.write_text("#!/bin/sh\n", encoding="utf-8")
    source_python.chmod(0o700)
    plan = cast(
        "Any",
        SimpleNamespace(
            python_owned=True,
            python_path=str(tmp_path / "not-created" / "venv" / "bin" / "python"),
            project=SimpleNamespace(python=str(source_python)),
            repo_root=tmp_path,
        ),
    )

    assert _source_auxiliary_python(plan) == str(source_python)
    assert not Path(plan.python_path).exists()


if TYPE_CHECKING:
    from odoo_instance_sdk import OdooClient
    from odoo_instance_sdk.project import ProjectConfig
    from odoo_instance_sdk.resources.environment import EnvironmentResource


@pytest.fixture(autouse=True)
def _restore_instance_factory() -> object:
    from odoo_instance_sdk.resources.instance import InstanceFactory

    original = InstanceFactory.from_config
    yield
    InstanceFactory.from_config = original  # type: ignore[method-assign]


def _copy_instance(env_client: OdooClient, *, target_exists: bool = False) -> Any:
    """Return a real instance with only its database boundary doubled."""
    backup = Backup(
        id=uuid.uuid4(),
        source_base_url="http://127.0.0.1:8069",
        database_name="comerta",
        format=BackupFormat.ZIP,
        filestore_requested=True,
        path=str(Path("/tmp") / f"{uuid.uuid4()}.zip"),
        filename="comerta.zip",
        size_bytes=1,
        sha256="a" * 64,
        downloaded_at=FIXED_NOW,
    )
    Path(backup.path).write_bytes(b"backup")
    lifecycle_client = MagicMock()
    lifecycle_client.unregister_process.return_value = (None, None)
    instance = OdooInstance(
        config=InstanceConfig(
            base_url="http://127.0.0.1:0",
            start_config=StartConfig(http_port=0),
            command_prefix=("/usr/bin/python", "/project/odoo-bin"),
            default_cwd=Path.cwd(),
            db_host="localhost",
            db_port=5432,
            db_user="odoo",
        ),
        _client=lifecycle_client,
    )
    instance.databases = MagicMock()
    instance.databases.list.return_value = (Database(name="comerta", backup=NoBackup()),)
    instance.databases.names.return_value = ("comerta",)
    instance.databases.backup.return_value = backup
    instance.databases.exists.return_value = target_exists
    return instance


def _record_backup(env_client: OdooClient, backup: Backup) -> None:
    catalog = env_client.get_catalog()
    catalog.start_download(
        str(backup.id),
        backup.source_base_url,
        backup.database_name,
        backup.format.value,
        backup.filestore_requested,
        Path(backup.path),
        source_git_branch=backup.source_git_branch,
        source_name=backup.source_name,
    )
    catalog.success_download(
        str(backup.id),
        backup.filename,
        backup.size_bytes,
        backup.sha256,
        downloaded_at=backup.downloaded_at,
    )


def _record_restored_provenance(env_client: OdooClient, tmp_path: Path, branch: str) -> Backup:
    backup = _valid_retained_backup(tmp_path, branch=branch)
    _record_backup(env_client, backup)
    env_client.get_catalog().record_restore("localhost", 5432, "comerta", str(backup.id))
    return backup


def _select_checkout_provenance_ref(project_manifest: Path, *, origin: bool) -> None:
    git = ["git", "-C", str(project_manifest)]
    subprocess.run([*git, "update-ref", "-d", "refs/remotes/origin/main"], check=False)
    if origin:
        subprocess.run([*git, "update-ref", "refs/remotes/origin/main", "HEAD"], check=True)


def _add_test_instance_config(
    project_manifest: Path,
    *,
    default_base_ref: str | None = None,
    git_branch: str | None = None,
) -> None:
    manifest = project_manifest / ".odcli" / "project.toml"
    extra = ""
    if default_base_ref is not None:
        extra += f'default_base_ref = "{default_base_ref}"\n'
    branch = f'git_branch = "{git_branch}"\n' if git_branch is not None else ""
    manifest.write_text(
        manifest.read_text()
        + extra
        + "\n[test_instance]\n"
        + 'base_url = "https://example.test"\n'
        + 'database = "comerta"\n'
        + branch
    )


def _add_named_remote_config(project_manifest: Path, *, database: str = "staging_db") -> None:
    manifest = project_manifest / ".odcli" / "project.toml"
    manifest.write_text(
        manifest.read_text()
        + "\n[remote_instances.staging]\n"
        + 'base_url = "https://staging.example"\n'
        + f'database = "{database}"\n'
        + 'git_branch = "main"\n'
    )


def _add_compose_config(project_manifest: Path) -> None:
    manifest = project_manifest / ".odcli" / "project.toml"
    manifest.write_text(
        manifest.read_text()
        + "\n[postgres]\n"
        + 'mode = "compose"\n'
        + 'image = "postgres:16"\n'
        + "port = 5432\n"
    )


def _valid_retained_backup(tmp_path: Path, *, branch: str = "main") -> Backup:
    path = tmp_path / "retained.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"db_name": "comerta", "version": "19.0"}))
        archive.writestr("dump.sql", "select 1;\n")
        archive.writestr("filestore/comerta/asset", b"payload")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return Backup(
        id=uuid.uuid4(),
        source_base_url="https://staging.example",
        database_name="comerta",
        format=BackupFormat.ZIP,
        filestore_requested=True,
        path=str(path),
        filename=path.name,
        size_bytes=path.stat().st_size,
        sha256=digest,
        downloaded_at=FIXED_NOW,
        source_git_branch=branch,
        source_name="staging",
    )


@dataclass(slots=True)
class _PublicCopyCredentialSetup:
    command: Command[DevelopmentEnvironment]
    remote: MagicMock
    remote_factory: MagicMock
    backup: Backup
    restore_call: MagicMock


def _prepare_public_copy_credential_setup(
    env_client: OdooClient,
    project_manifest: Path,
    fake_python: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    prepare_store: Callable[[SecretStore], None],
    *,
    branch: str,
    target_database: str,
) -> _PublicCopyCredentialSetup:
    from odoo_instance_sdk.resources.instance import InstanceFactory

    _add_named_remote_config(project_manifest)
    local = _copy_instance(env_client)
    retained = _valid_retained_backup(project_manifest, branch="main")
    backup = Backup(
        id=retained.id,
        source_base_url=retained.source_base_url,
        database_name="staging_db",
        format=retained.format,
        filestore_requested=retained.filestore_requested,
        path=retained.path,
        filename=retained.filename,
        size_bytes=retained.size_bytes,
        sha256=retained.sha256,
        downloaded_at=retained.downloaded_at,
        source_git_branch=retained.source_git_branch,
        source_name="staging",
    )
    remote = MagicMock()

    def record_remote_backup(*_args: object, **_kwargs: object) -> Backup:
        _record_backup(env_client, backup)
        return backup

    remote.databases.backup.side_effect = record_remote_backup
    marker = tmp_path / "psql-database-created"

    def restore_after_absence(selected: Backup, target: str, **_kwargs: object) -> None:
        marker.touch()
        env_client.get_catalog().record_restore("localhost", 5432, target, str(selected.id))

    restore_call = MagicMock(side_effect=restore_after_absence)
    monkeypatch.setattr(local.databases, "_restore_after_verified_absence", restore_call)
    remote_factory = MagicMock(return_value=remote)
    monkeypatch.setattr(InstanceFactory, "from_config", MagicMock(return_value=local))
    monkeypatch.setattr(InstanceFactory, "__call__", remote_factory)
    monkeypatch.setenv("ODCLI_REMOTE_STAGING_MASTER_PASSWORD", "legacy-secret")
    store = SecretStore(user_root=tmp_path / "store")
    prepare_store(store)
    monkeypatch.setattr(source_module, "SecretStore", lambda user_root=None: store)

    psql = tmp_path / "psql"
    psql.write_text(
        "#!/bin/sh\n"
        'case "$*" in *convert_to*store_fname*) '
        'if [ -n "${ODCLI_TEST_PSQL_ATTACHMENT_ROW:-}" ]; then '
        'printf "%s\\n" "$ODCLI_TEST_PSQL_ATTACHMENT_ROW"; fi; exit 0 ;; esac\n'
        f'if [ -f "{marker}" ]; then printf "1\\n"; fi\n'
    )
    psql.chmod(0o755)
    monkeypatch.setattr(
        "odoo_instance_sdk.internal.pg.builder.resolve_psql_executable", lambda: str(psql)
    )
    command = env_client.environments.checkout_command(
        project_manifest,
        branch,
        options=EnvironmentCheckoutOptions(
            python=str(fake_python),
            db_mode=EnvironmentDatabaseMode.COPY,
            remote_name="staging",
            target_database=target_database,
        ),
    )
    return _PublicCopyCredentialSetup(command, remote, remote_factory, backup, restore_call)


def _catalog_backup(
    tmp_path: Path,
    *,
    name: str,
    branch: str | None,
    downloaded_at: datetime,
) -> Backup:
    path = tmp_path / f"{name}.zip"
    path.write_bytes(b"backup")
    return Backup(
        id=uuid.uuid4(),
        source_base_url="https://example.test",
        database_name="comerta",
        format=BackupFormat.ZIP,
        filestore_requested=True,
        path=str(path),
        filename=path.name,
        size_bytes=6,
        sha256="a" * 64,
        downloaded_at=downloaded_at,
        source_git_branch=branch,
    )


@pytest.mark.parametrize(
    ("requested", "preferred_state", "expected"),
    [
        (None, "free", 8168),
        (None, "occupied", 8000),
        (None, "unknown", 8000),
        (19069, "free", 19069),
    ],
)
def test_checkout_http_port_selection(
    env_client: OdooClient,
    project_manifest: Path,
    fake_python: Path,
    monkeypatch: pytest.MonkeyPatch,
    requested: int | None,
    preferred_state: str,
    expected: int,
) -> None:
    from odoo_instance_sdk.internal.address import AddressState

    manifest = project_manifest / ".odcli" / "project.toml"
    manifest.write_text(manifest.read_text() + "preferred_http_port = 8168\n")
    monkeypatch.setattr("odoo_instance_sdk.internal.port_allocation._HTTP_RANGE_START", 8000)
    monkeypatch.setattr("odoo_instance_sdk.internal.port_allocation._HTTP_RANGE_END", 9000)
    monkeypatch.setattr(
        "odoo_instance_sdk.internal.port_allocation.probe_address",
        lambda _host, port: AddressState(preferred_state) if port == 8168 else AddressState.FREE,
    )
    env = env_client.environments.checkout(
        project_manifest,
        "feat/http-port",
        options=EnvironmentCheckoutOptions(
            python=str(fake_python),
            source_database="comerta",
            http_port=requested,
        ),
    )
    assert env.http_port == expected


def _pin_current_commit(project: Path) -> str:
    return subprocess.check_output(
        ["git", "-C", str(project), "rev-parse", "HEAD"], text=True
    ).strip()


def _pin_parent_commit(project: Path) -> str:
    subprocess.run(
        ["git", "-C", str(project), "commit", "--allow-empty", "-m", "tip"],
        check=True,
        capture_output=True,
    )
    return subprocess.check_output(
        ["git", "-C", str(project), "rev-parse", "HEAD~1"], text=True
    ).strip()


def _recorded_commitish(project: Path) -> str:
    return "main^{commit}"


def _recorded_parent_commitish(project: Path) -> str:
    subprocess.run(
        ["git", "-C", str(project), "commit", "--allow-empty", "-m", "tip"],
        check=True,
        capture_output=True,
    )
    return "main~1"


class TestCheckoutPreflight:
    @pytest.fixture
    def _fake_auxiliary_lifecycle(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Keep explicit COPY-source tests focused on plan and restore behavior."""
        monkeypatch.setattr(
            "odoo_instance_sdk.resources.instance.auxiliary_restore._assert_http_port_free",
            lambda _config: None,
        )
        monkeypatch.setattr(
            OdooInstance,
            "wait_ready",
            lambda _self, _process, *, timeout, version_info=False, database_manager=False: None,
        )

        def spawn(_executor: object, step: PreparedStep, **_kwargs: object) -> ProcessHandle:
            process = MagicMock()
            process.pid = 123
            return ProcessHandle(
                process=process,
                argv=step.argv,
                process_group_id=123,
                session_id=123,
                inherited_stdio=step.inherit_stdio,
                step=step,
            )

        monkeypatch.setattr("odoo_instance_sdk.internal.proc.run.SubprocessExecutor.spawn", spawn)

    def test_successful_checkout_publishes_complete_applied_snapshot(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        env = env_client.environments.checkout(
            project_manifest,
            "PROJ-123_1",
            options=EnvironmentCheckoutOptions(python=str(fake_python), source_database="comerta"),
        )

        row = env_client.get_catalog().get_environment(str(env.id))
        assert row is not None
        document = decode_applied_settings(row["applied_settings_json"])
        components = cast("dict[str, dict[str, JsonValue]]", document["components"])
        assert set(components) == {"python", "dependencies", "odoo", "addons", "git"}
        assert components["python"]["status"] == "known"
        assert components["dependencies"]["status"] == "known"
        assert components["git"]["status"] == "known"
        assert components["python"]["path"] == env.python_environment_path
        assert components["git"]["branch"] == env.branch
        events = (
            env_client.get_catalog()
            ._conn.execute(
                "SELECT operation, outcome FROM environment_events "
                "WHERE environment_id = ? ORDER BY sequence",
                (str(env.id),),
            )
            .fetchall()
        )
        assert tuple((event["operation"], event["outcome"]) for event in events)[-1] == (
            "checkout",
            "succeeded",
        )

    @pytest.mark.parametrize(
        ("db_mode", "target_database"),
        [
            (EnvironmentDatabaseMode.SHARED, None),
            (EnvironmentDatabaseMode.COPY, "copy-target"),
        ],
    )
    def test_public_checkout_plan_is_typed_and_secret_free(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        db_mode: EnvironmentDatabaseMode,
        target_database: str | None,
    ) -> None:
        plan = env_client.environments.plan_checkout(
            project_manifest,
            "feat/public-plan",
            options=EnvironmentCheckoutOptions(
                python=str(fake_python),
                db_mode=db_mode,
                target_database=target_database,
                source_database="comerta",
            ),
        )

        assert plan.source_database == "comerta"
        assert plan.target_database == target_database
        assert plan.provenance.status is BackupProvenanceStatus.UNKNOWN
        assert plan.freshness.value == "missing"
        fields = {field.name for field in msgspec.structs.fields(plan)}
        assert fields == {
            "name",
            "branch",
            "effective_base_ref",
            "db_mode",
            "source_database",
            "target_database",
            "python_mode",
            "provenance",
            "freshness",
            "preparation_actions",
            "warnings",
        }
        encoded = msgspec.to_builtins(plan)
        assert all(
            secret not in encoded
            for secret in ("config_values", "generated_config", "worktree_argv", "password")
        )
        from odoo_instance_sdk.internal.paths import get_catalog_path

        assert not get_catalog_path().exists()

    def test_named_copy_plan_uses_source_branch_and_exposes_provenance(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        _add_named_remote_config(project_manifest)

        plan = env_client.environments.plan_checkout(
            project_manifest,
            "feat/named-plan",
            options=EnvironmentCheckoutOptions(
                python=str(fake_python),
                db_mode=EnvironmentDatabaseMode.COPY,
                remote_name="staging",
                target_database="staging_copy",
            ),
        )

        assert plan.effective_base_ref == "main"
        assert plan.source_database == "staging_db"
        assert plan.provenance.source_name == "staging"
        assert plan.provenance.source_base_url == "https://staging.example"
        assert plan.provenance.database_name == "staging_db"
        assert plan.provenance.recorded_branch == "main"

    def test_named_copy_without_database_reports_supported_alternative(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        _add_named_remote_config(project_manifest)
        manifest = project_manifest / ".odcli" / "project.toml"
        manifest.write_text(manifest.read_text().replace('database = "staging_db"\n', ""))
        with pytest.raises(ConfigError, match="db refresh --remote first and use --backup"):
            env_client.environments.plan_checkout(
                project_manifest,
                "feat/auto-source",
                options=EnvironmentCheckoutOptions(
                    python=str(fake_python),
                    db_mode=EnvironmentDatabaseMode.COPY,
                    remote_name="staging",
                    target_database="staging_copy",
                ),
            )

    def _explicit_copy_plan_step_ids(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
        options: EnvironmentCheckoutOptions,
        branch: str,
    ) -> tuple[str, ...]:
        from odoo_instance_sdk.resources.instance import InstanceFactory

        local = _copy_instance(env_client)
        monkeypatch.setattr(InstanceFactory, "from_config", MagicMock(return_value=local))
        snapshot = env_client.environments._build_checkout_snapshot(
            project_manifest,
            branch,
            options=options,
        )
        command = env_client.environments._command_from_snapshot(snapshot)
        return tuple(step.step_id for step in command.plan.steps)

    @staticmethod
    def _assert_auxiliary_plan_steps(step_ids: tuple[str, ...]) -> None:
        auxiliary_ids = (
            "database.restore.auxiliary.probe",
            "database.restore.auxiliary.port",
            "database.restore.auxiliary.start",
            "database.restore.auxiliary.ready",
            "database.restore.auxiliary.backup-revalidate",
            "database.restore.auxiliary.restore-revalidate",
            "database.restore.auxiliary.cleanup",
        )
        assert all(step_ids.count(step_id) == 1 for step_id in auxiliary_ids)

    def test_named_remote_copy_plan_keeps_local_auxiliary_lifecycle(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _add_named_remote_config(project_manifest)
        step_ids = self._explicit_copy_plan_step_ids(
            env_client,
            project_manifest,
            fake_python,
            monkeypatch,
            EnvironmentCheckoutOptions(
                python=str(fake_python),
                db_mode=EnvironmentDatabaseMode.COPY,
                remote_name="staging",
                target_database="named_copy",
            ),
            "feat/auxiliary-named",
        )
        self._assert_auxiliary_plan_steps(step_ids)
        assert "database.backup.transfer" in step_ids
        assert "database.backup.wait" in step_ids

    def test_copy_helper_reserves_checkout_http_port(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from odoo_instance_sdk.internal.address import AddressState

        _add_named_remote_config(project_manifest)
        monkeypatch.setattr("odoo_instance_sdk.internal.port_allocation._HTTP_RANGE_START", 8000)
        monkeypatch.setattr("odoo_instance_sdk.internal.port_allocation._HTTP_RANGE_END", 8002)
        monkeypatch.setattr(
            "odoo_instance_sdk.internal.port_allocation.probe_address",
            lambda _host, _port: AddressState.FREE,
        )
        local = _copy_instance(env_client)
        monkeypatch.setattr(InstanceFactory, "from_config", MagicMock(return_value=local))
        command = env_client.environments.checkout_command(
            project_manifest,
            "feat/auxiliary-port",
            options=EnvironmentCheckoutOptions(
                python=str(fake_python),
                db_mode=EnvironmentDatabaseMode.COPY,
                remote_name="staging",
                target_database="port_copy",
                http_port=8000,
            ),
        )
        projection = command.plan
        helper = next(
            step for step in projection.steps if step.step_id == "database.restore.auxiliary.start"
        )
        assert isinstance(helper, ProcessStep)
        helper_port = int(helper.argv[helper.argv.index("--http-port") + 1])
        assert helper_port == 8001

    def test_retained_backup_copy_plan_keeps_local_auxiliary_lifecycle(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        backup = _valid_retained_backup(tmp_path)
        _record_backup(env_client, backup)
        step_ids = self._explicit_copy_plan_step_ids(
            env_client,
            project_manifest,
            fake_python,
            monkeypatch,
            EnvironmentCheckoutOptions(
                python=str(fake_python),
                db_mode=EnvironmentDatabaseMode.COPY,
                backup_id=backup.id,
                target_database="retained_copy",
            ),
            "feat/auxiliary-retained",
        )
        self._assert_auxiliary_plan_steps(step_ids)
        assert "database.backup.transfer" not in step_ids
        assert "database.backup.wait" not in step_ids

    @pytest.mark.parametrize(
        "options",
        [
            pytest.param(
                EnvironmentCheckoutOptions(
                    db_mode=EnvironmentDatabaseMode.COPY,
                    remote_name="staging",
                    backup_id=uuid.uuid4(),
                ),
                id="remote-and-backup",
            ),
            pytest.param(
                EnvironmentCheckoutOptions(
                    db_mode=EnvironmentDatabaseMode.SHARED,
                    remote_name="staging",
                ),
                id="remote-in-shared-mode",
            ),
            pytest.param(
                EnvironmentCheckoutOptions(
                    db_mode=EnvironmentDatabaseMode.COPY,
                    remote_name="staging",
                    source_database="comerta",
                ),
                id="remote-and-explicit-source",
            ),
        ],
    )
    def test_named_copy_rejects_incompatible_selectors(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        options: EnvironmentCheckoutOptions,
    ) -> None:
        _add_named_remote_config(project_manifest)

        with pytest.raises(ConfigError):
            env_client.environments.plan_checkout(
                project_manifest, "feat/invalid-selector", options=options
            )

    def test_retained_uuid_planning_is_offline_and_does_not_fallback(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        backup = _valid_retained_backup(tmp_path)
        _record_backup(env_client, backup)
        factory_call = MagicMock(side_effect=AssertionError("retained UUID must be offline"))
        monkeypatch.setattr(type(env_client.instance), "__call__", factory_call)

        plan = env_client.environments.plan_checkout(
            project_manifest,
            "feat/retained-plan",
            options=EnvironmentCheckoutOptions(
                db_mode=EnvironmentDatabaseMode.COPY,
                backup_id=backup.id,
                target_database="retained_copy",
            ),
        )

        assert plan.effective_base_ref == "main"
        assert plan.provenance.backup_id == backup.id
        assert plan.provenance.source_name == "staging"
        factory_call.assert_not_called()

    def test_named_plan_snapshot_rejects_source_profile_drift(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
    ) -> None:
        _add_named_remote_config(project_manifest)
        options = EnvironmentCheckoutOptions(
            python=str(fake_python),
            db_mode=EnvironmentDatabaseMode.COPY,
            remote_name="staging",
            target_database="staging_copy",
        )
        snapshot = env_client.environments._build_checkout_snapshot(
            project_manifest, "feat/named-stale", options=options
        )
        manifest = project_manifest / ".odcli" / "project.toml"
        manifest.write_text(
            manifest.read_text().replace('database = "staging_db"', 'database = "other_db"')
        )

        with pytest.raises(StalePlanError, match="resolved inputs"):
            env_client.environments._command_from_snapshot(snapshot).run()
        assert env_client.environments.list(project=project_manifest) == []

    def test_named_copy_downloads_once_without_default_switch_and_marks_borrowed(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        _fake_auxiliary_lifecycle: None,
    ) -> None:
        from odoo_instance_sdk.resources.instance import InstanceFactory

        _add_named_remote_config(project_manifest)
        local = _copy_instance(env_client)
        remote_backup = _valid_retained_backup(project_manifest, branch="main")
        remote_backup = Backup(
            id=remote_backup.id,
            source_base_url=remote_backup.source_base_url,
            database_name="staging_db",
            format=remote_backup.format,
            filestore_requested=remote_backup.filestore_requested,
            path=remote_backup.path,
            filename=remote_backup.filename,
            size_bytes=remote_backup.size_bytes,
            sha256=remote_backup.sha256,
            downloaded_at=remote_backup.downloaded_at,
            source_git_branch=remote_backup.source_git_branch,
            source_name="staging",
        )
        remote = MagicMock()
        remote.databases.backup.return_value = remote_backup

        def record_remote_backup(*_args: object, **_kwargs: object) -> Backup:
            _record_backup(env_client, remote_backup)
            return remote_backup

        remote.databases.backup.side_effect = record_remote_backup
        local.databases._restore_after_verified_absence.side_effect = (
            lambda backup, target, **_kwargs: env_client.get_catalog().record_restore(
                "localhost", 5432, target, str(backup.id)
            )
        )
        monkeypatch.setattr(InstanceFactory, "from_config", MagicMock(return_value=local))
        monkeypatch.setattr(InstanceFactory, "__call__", lambda *_args, **_kwargs: remote)
        monkeypatch.setenv("ODCLI_REMOTE_STAGING_MASTER_PASSWORD", "staging-secret")
        psql = tmp_path / "psql"
        marker = tmp_path / "psql-called"
        psql.write_text(
            "#!/bin/sh\n"
            'case "$*" in *convert_to*store_fname*) '
            'if [ -n "${ODCLI_TEST_PSQL_ATTACHMENT_ROW:-}" ]; then '
            'printf "%s\\n" "$ODCLI_TEST_PSQL_ATTACHMENT_ROW"; fi; exit 0 ;; esac\n'
            f'if [ -f "{marker}" ]; then printf "1\\n"; else : > "{marker}"; fi\n'
        )
        psql.chmod(0o755)
        monkeypatch.setattr(
            "odoo_instance_sdk.internal.pg.builder.resolve_psql_executable", lambda: str(psql)
        )

        env = env_client.environments.checkout(
            project_manifest,
            "feat/named-copy",
            options=EnvironmentCheckoutOptions(
                python=str(fake_python),
                db_mode=EnvironmentDatabaseMode.COPY,
                remote_name="staging",
                target_database="staging_copy",
            ),
        )

        remote.databases.backup.assert_called_once()
        local.databases.backup.assert_not_called()
        local.databases._restore_after_verified_absence.assert_called_once_with(
            remote_backup,
            "staging_copy",
            copy=True,
            neutralize_database=True,
        )
        journal = env_client.get_catalog().get_copy_journal(str(env.id))
        assert env.backup_id == remote_backup.id
        assert journal is not None and journal["backup_ownership"] == "borrowed"

    @pytest.mark.parametrize(
        ("prepare_store", "expected_password"),
        [
            (_prepare_credential_hit, "encrypted-secret"),
            (_prepare_credential_absence, "legacy-secret"),
        ],
        ids=["encrypted-hit", "exact-absence"],
    )
    @pytest.mark.dashboard
    def test_public_remote_refresh_uses_encrypted_or_legacy_credential(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        prepare_store: Callable[[SecretStore], None],
        expected_password: str,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        _add_named_remote_config(project_manifest)
        backup = _valid_retained_backup(tmp_path, branch="main")
        remote = MagicMock()
        remote.databases.names.return_value = ("staging_db",)
        remote.databases.backup.return_value = backup
        instance_factory = MagicMock(return_value=remote)
        monkeypatch.setattr(env_client, "instance", instance_factory)
        monkeypatch.setenv("ODCLI_REMOTE_STAGING_MASTER_PASSWORD", "legacy-secret")

        store = SecretStore(user_root=tmp_path / "store")
        prepare_store(store)
        monkeypatch.setattr(source_module, "SecretStore", lambda user_root=None: store)

        command = env_client.environments.refresh_database_command(
            project_manifest,
            options=DatabaseRefreshOptions(remote_name="staging"),
        )
        assert "encrypted-secret" not in repr(command.plan)
        assert "legacy-secret" not in repr(command.plan)
        result = command.run()
        instance_factory.assert_called_once_with(
            "https://staging.example", master_password=expected_password
        )
        assert result.backup == backup
        assert "encrypted-secret" not in repr(result)
        assert "legacy-secret" not in repr(result)
        assert "encrypted-secret" not in caplog.text
        assert "legacy-secret" not in caplog.text

    @pytest.mark.parametrize(
        ("prepare_store", "store_error"),
        [
            (_prepare_broken_credential_store, SecretStoreCorruptError),
            (_prepare_invalid_credential_record, SecretStoreRecordError),
        ],
        ids=["broken-store", "invalid-record"],
    )
    @pytest.mark.dashboard
    def test_public_remote_refresh_fails_closed_for_store_errors(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        prepare_store: Callable[[SecretStore], None],
        store_error: type[Exception],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        _add_named_remote_config(project_manifest)
        _valid_retained_backup(tmp_path, branch="main")
        remote = MagicMock()
        instance_factory = MagicMock(return_value=remote)
        monkeypatch.setattr(env_client, "instance", instance_factory)
        monkeypatch.setenv("ODCLI_REMOTE_STAGING_MASTER_PASSWORD", "legacy-secret")
        store = SecretStore(user_root=tmp_path / "store")
        prepare_store(store)
        monkeypatch.setattr(source_module, "SecretStore", lambda user_root=None: store)
        command = env_client.environments.refresh_database_command(
            project_manifest,
            options=DatabaseRefreshOptions(remote_name="staging"),
        )

        assert "encrypted-secret" not in repr(command.plan)
        assert "legacy-secret" not in repr(command.plan)
        with pytest.raises(store_error) as failure:
            command.run()
        assert "encrypted-secret" not in repr(failure.value)
        assert "legacy-secret" not in repr(failure.value)
        instance_factory.assert_not_called()
        remote.databases.backup.assert_not_called()
        assert "encrypted-secret" not in caplog.text
        assert "legacy-secret" not in caplog.text

    @pytest.mark.parametrize(
        ("prepare_store", "expected_password"),
        [
            (_prepare_credential_hit, "encrypted-secret"),
            (_prepare_credential_absence, "legacy-secret"),
        ],
        ids=["encrypted-hit", "exact-absence"],
    )
    @pytest.mark.dashboard
    def test_public_copy_uses_encrypted_or_legacy_credential(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        _fake_auxiliary_lifecycle: None,
        prepare_store: Callable[[SecretStore], None],
        expected_password: str,
        caplog: pytest.LogCaptureFixture,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        setup = _prepare_public_copy_credential_setup(
            env_client,
            project_manifest,
            fake_python,
            tmp_path,
            monkeypatch,
            prepare_store,
            branch="feat/public-copy-credential-success",
            target_database="staging_copy_credential_success",
        )
        command = setup.command
        assert "encrypted-secret" not in repr(command.plan)
        assert "legacy-secret" not in repr(command.plan)
        env = command.run()

        setup.remote_factory.assert_called_once_with(
            "https://staging.example", master_password=expected_password
        )
        setup.remote.databases.backup.assert_called_once()
        setup.restore_call.assert_called_once()
        assert setup.restore_call.call_args is not None
        assert setup.restore_call.call_args.args == (
            setup.backup,
            "staging_copy_credential_success",
        )
        assert setup.restore_call.call_args.kwargs == {
            "copy": True,
            "neutralize_database": True,
        }
        assert env.backup_id == setup.backup.id
        assert "encrypted-secret" not in repr(env)
        assert "legacy-secret" not in repr(env)
        assert "encrypted-secret" not in caplog.text
        assert "legacy-secret" not in caplog.text

        journal = env_client.get_catalog().get_copy_journal(str(env.id))
        assert journal is not None and journal["backup_ownership"] == "borrowed"
        assert "encrypted-secret" not in repr(journal)
        assert "legacy-secret" not in repr(journal)
        output = capsys.readouterr()
        assert "encrypted-secret" not in output.out + output.err
        assert "legacy-secret" not in output.out + output.err

    @pytest.mark.parametrize(
        ("prepare_store", "store_error"),
        [
            (_prepare_broken_credential_store, SecretStoreCorruptError),
            (_prepare_invalid_credential_record, SecretStoreRecordError),
        ],
        ids=["broken-store", "invalid-record"],
    )
    @pytest.mark.dashboard
    def test_public_copy_fails_closed_for_store_errors(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        _fake_auxiliary_lifecycle: None,
        prepare_store: Callable[[SecretStore], None],
        store_error: type[Exception],
        caplog: pytest.LogCaptureFixture,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        setup = _prepare_public_copy_credential_setup(
            env_client,
            project_manifest,
            fake_python,
            tmp_path,
            monkeypatch,
            prepare_store,
            branch="feat/public-copy-credential-error",
            target_database="staging_copy_credential_error",
        )
        command = setup.command
        assert "encrypted-secret" not in repr(command.plan)
        assert "legacy-secret" not in repr(command.plan)
        with pytest.raises(store_error) as failure:
            command.run()
        assert "encrypted-secret" not in repr(failure.value)
        assert "legacy-secret" not in repr(failure.value)

        setup.remote_factory.assert_not_called()
        setup.remote.databases.backup.assert_not_called()
        setup.restore_call.assert_not_called()
        environments = env_client.environments.list(project=project_manifest)
        assert len(environments) == 1
        assert environments[0].state is EnvironmentState.FAILED
        assert "encrypted-secret" not in repr(environments[0])
        assert "legacy-secret" not in repr(environments[0])
        assert "encrypted-secret" not in caplog.text
        assert "legacy-secret" not in caplog.text
        output = capsys.readouterr()
        assert "encrypted-secret" not in output.out + output.err
        assert "legacy-secret" not in output.out + output.err

    def test_retained_corrupt_archive_fails_before_environment_mutation(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        tmp_path: Path,
    ) -> None:
        path = tmp_path / "corrupt.zip"
        path.write_bytes(b"not-a-zip")
        backup = Backup(
            id=uuid.uuid4(),
            source_base_url="https://staging.example",
            database_name="comerta",
            format=BackupFormat.ZIP,
            filestore_requested=True,
            path=str(path),
            filename=path.name,
            size_bytes=path.stat().st_size,
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            downloaded_at=FIXED_NOW,
            source_git_branch="main",
            source_name="staging",
        )
        _record_backup(env_client, backup)

        with pytest.raises(BackupCorruptError, match="corrupt"):
            env_client.environments.checkout(
                project_manifest,
                "feat/retained-corrupt",
                options=EnvironmentCheckoutOptions(
                    db_mode=EnvironmentDatabaseMode.COPY,
                    backup_id=backup.id,
                    target_database="retained_copy",
                ),
            )

        assert env_client.environments.list(project=project_manifest) == []

    def test_retained_archive_rejects_insufficient_disk_before_mutation(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from odoo_instance_sdk.internal.backup_validation import RestoreDiskPreflight

        backup = _valid_retained_backup(tmp_path)
        _record_backup(env_client, backup)
        monkeypatch.setattr(
            "odoo_instance_sdk.internal.backup_validation.preflight_restore_disk_space",
            lambda _bytes, _data_dir: RestoreDiskPreflight(
                ok=False,
                error_code="backup_insufficient_disk",
                measured_bytes=10,
                available_bytes=1,
                reserve_bytes=1,
            ),
        )

        with pytest.raises(BackupInsufficientDiskError, match="insufficient"):
            env_client.environments.checkout(
                project_manifest,
                "feat/retained-disk",
                options=EnvironmentCheckoutOptions(
                    db_mode=EnvironmentDatabaseMode.COPY,
                    backup_id=backup.id,
                    target_database="retained_copy",
                ),
            )

        assert env_client.environments.list(project=project_manifest) == []

    def test_retained_archive_rejects_changed_input_identity_before_mutation(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        tmp_path: Path,
    ) -> None:
        backup = _valid_retained_backup(tmp_path)
        _record_backup(env_client, backup)
        Path(backup.path).write_bytes(b"replaced input")

        with pytest.raises(BackupNotAvailableError, match="content hash mismatch"):
            env_client.environments.checkout(
                project_manifest,
                "feat/retained-replaced",
                options=EnvironmentCheckoutOptions(
                    db_mode=EnvironmentDatabaseMode.COPY,
                    backup_id=backup.id,
                    target_database="retained_copy",
                ),
            )

        assert env_client.environments.list(project=project_manifest) == []

    def test_retained_uuid_restores_offline_with_isolated_target_filestore(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        _fake_auxiliary_lifecycle: None,
    ) -> None:
        from odoo_instance_sdk.internal.backup_validation import RestoreDiskPreflight
        from odoo_instance_sdk.resources.instance import InstanceFactory

        monkeypatch.setattr(
            "odoo_instance_sdk.internal.backup_validation.preflight_restore_disk_space",
            lambda measured_bytes, _data_dir: RestoreDiskPreflight(
                ok=True,
                measured_bytes=measured_bytes,
                available_bytes=2 * 1024**3,
                reserve_bytes=1024**3,
            ),
        )
        backup = _valid_retained_backup(tmp_path)
        _record_backup(env_client, backup)
        local = _copy_instance(env_client)
        local.databases._restore_after_verified_absence.side_effect = (
            lambda selected, target, **_kwargs: env_client.get_catalog().record_restore(
                "localhost", 5432, target, str(selected.id)
            )
        )
        factory_call = MagicMock(
            side_effect=AssertionError("retained UUID must not use a source HTTP client")
        )
        monkeypatch.setattr(InstanceFactory, "from_config", MagicMock(return_value=local))
        monkeypatch.setattr(InstanceFactory, "__call__", factory_call)
        psql = tmp_path / "psql"
        marker = tmp_path / "psql-called"
        psql.write_text(
            "#!/bin/sh\n"
            'case "$*" in *convert_to*store_fname*) '
            'if [ -n "${ODCLI_TEST_PSQL_ATTACHMENT_ROW:-}" ]; then '
            'printf "%s\\n" "$ODCLI_TEST_PSQL_ATTACHMENT_ROW"; fi; exit 0 ;; esac\n'
            f'if [ -f "{marker}" ]; then printf "1\\n"; else : > "{marker}"; fi\n'
        )
        psql.chmod(0o755)
        monkeypatch.setattr(
            "odoo_instance_sdk.internal.pg.builder.resolve_psql_executable", lambda: str(psql)
        )

        env = env_client.environments.checkout(
            project_manifest,
            "feat/retained-copy",
            options=EnvironmentCheckoutOptions(
                python=str(fake_python),
                db_mode=EnvironmentDatabaseMode.COPY,
                backup_id=backup.id,
                target_database="retained_copy",
            ),
        )

        factory_call.assert_not_called()
        local.databases.backup.assert_not_called()
        local.databases._restore_after_verified_absence.assert_called_once_with(
            backup,
            "retained_copy",
            copy=True,
            neutralize_database=True,
        )
        journal = env_client.get_catalog().get_copy_journal(str(env.id))
        assert env.backup_id == backup.id
        assert journal is not None and journal["backup_ownership"] == "borrowed"

    @pytest.mark.parametrize(
        "db_mode", [EnvironmentDatabaseMode.SHARED, EnvironmentDatabaseMode.COPY]
    )
    def test_known_provenance_mismatch_fails_before_checkout_mutation(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        tmp_path: Path,
        db_mode: EnvironmentDatabaseMode,
    ) -> None:
        _add_test_instance_config(project_manifest, default_base_ref="main")
        backup_path = tmp_path / "provenance.zip"
        backup_path.write_bytes(b"backup")
        backup = Backup(
            id=uuid.uuid4(),
            source_base_url="https://example.test",
            database_name="comerta",
            format=BackupFormat.ZIP,
            filestore_requested=True,
            path=str(backup_path),
            filename=backup_path.name,
            size_bytes=6,
            sha256="a" * 64,
            downloaded_at=FIXED_NOW,
            source_git_branch="develop",
        )
        _record_backup(env_client, backup)
        env_client.get_catalog().record_restore("localhost", 5432, "comerta", str(backup.id))

        with pytest.raises(EnvironmentConflictError, match="does not match"):
            env_client.environments.checkout(
                project_manifest,
                "feat/provenance-mismatch",
                options=EnvironmentCheckoutOptions(
                    python=str(fake_python),
                    db_mode=db_mode,
                    target_database="copy-target"
                    if db_mode is EnvironmentDatabaseMode.COPY
                    else None,
                ),
            )

        assert env_client.environments.list(project=project_manifest) == []
        assert not (project_manifest / ".odcli-refresh").exists()
        branches = subprocess.run(
            ["git", "branch", "--list", "feat/provenance-mismatch"],
            cwd=project_manifest,
            capture_output=True,
            text=True,
            check=True,
        )
        assert branches.stdout.strip() == ""

    @pytest.mark.parametrize(
        ("recorded_branch", "pin_base_factory", "origin"),
        [
            pytest.param("main^{commit}", _pin_current_commit, True, id="origin-head"),
            pytest.param("main^{commit}", _pin_current_commit, False, id="local-head"),
            pytest.param("main~1", _pin_parent_commit, True, id="origin-parent"),
            pytest.param("main~1", _pin_parent_commit, False, id="local-parent"),
            pytest.param("main..x", _pin_current_commit, True, id="origin-range"),
            pytest.param("main..x", _pin_current_commit, False, id="local-range"),
        ],
    )
    def test_checkout_capture_rejects_malformed_pinned_provenance_before_mutation(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        tmp_path: Path,
        recorded_branch: str,
        pin_base_factory: Callable[[Path], str],
        origin: bool,
    ) -> None:
        pinned_base = pin_base_factory(project_manifest)
        head = subprocess.check_output(
            ["git", "-C", str(project_manifest), "rev-parse", "HEAD"], text=True
        ).strip()
        _select_checkout_provenance_ref(project_manifest, origin=origin)
        backup = _record_restored_provenance(env_client, tmp_path, recorded_branch)
        catalog = env_client.get_catalog()

        with pytest.raises(EnvironmentConflictError, match="does not match"):
            env_client.environments.checkout_command(
                project_manifest,
                "feat/malformed-pinned-provenance",
                options=EnvironmentCheckoutOptions(base_ref=pinned_base),
            )

        assert head
        assert env_client.environments.list(project=project_manifest) == []
        latest = catalog.latest_restore_provenance("localhost", 5432, "comerta")
        row = catalog.get_by_id(str(backup.id))
        assert latest is not None and latest.id == backup.id
        assert row is not None and row["state"] == "available"

    @pytest.mark.parametrize(
        "recorded_branch_factory",
        [
            pytest.param(_recorded_commitish, id="commitish"),
            pytest.param(_recorded_parent_commitish, id="parent-commitish"),
        ],
    )
    def test_checkout_capture_rejects_equal_text_malformed_provenance(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        tmp_path: Path,
        recorded_branch_factory: Callable[[Path], str],
    ) -> None:
        recorded_branch = recorded_branch_factory(project_manifest)
        backup = _record_restored_provenance(env_client, tmp_path, recorded_branch)
        catalog = env_client.get_catalog()

        with pytest.raises(EnvironmentConflictError, match="does not match"):
            env_client.environments.checkout_command(
                project_manifest,
                "feat/equal-text-malformed-provenance",
                options=EnvironmentCheckoutOptions(base_ref=recorded_branch),
            )

        assert env_client.environments.list(project=project_manifest) == []
        latest = catalog.latest_restore_provenance("localhost", 5432, "comerta")
        row = catalog.get_by_id(str(backup.id))
        assert latest is not None and latest.id == backup.id
        assert row is not None and row["state"] == "available"

    @pytest.mark.parametrize("origin", [True, False], ids=["origin", "local-fallback"])
    def test_checkout_execution_rejects_changed_provenance_ref_before_mutation(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        tmp_path: Path,
        origin: bool,
    ) -> None:
        _select_checkout_provenance_ref(project_manifest, origin=origin)
        initial = _record_restored_provenance(env_client, tmp_path, "main")
        pinned_base = subprocess.check_output(
            ["git", "-C", str(project_manifest), "rev-parse", "HEAD"], text=True
        ).strip()
        command = env_client.environments.checkout_command(
            project_manifest,
            "feat/provenance-ref-drift",
            options=EnvironmentCheckoutOptions(base_ref=pinned_base),
        )
        prepared_ids = {step.step_id for step in command._prepared().steps}
        assert "checkout.validate.git.branch" in prepared_ids

        changed = _record_restored_provenance(env_client, tmp_path, "main^{commit}")
        catalog = env_client.get_catalog()
        assert changed.id != initial.id

        with pytest.raises(UnplannedStepError):
            command.run()

        assert env_client.environments.list(project=project_manifest) == []
        latest = catalog.latest_restore_provenance("localhost", 5432, "comerta")
        row = catalog.get_by_id(str(changed.id))
        assert latest is not None and latest.id == changed.id
        assert row is not None and row["state"] == "available"

    @pytest.mark.parametrize("origin", [True, False], ids=["origin", "local-fallback"])
    def test_checkout_capture_accepts_literal_slash_provenance_branch(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        tmp_path: Path,
        origin: bool,
    ) -> None:
        subprocess.run(
            ["git", "-C", str(project_manifest), "branch", "features/slash-name", "HEAD"],
            check=True,
        )
        _select_checkout_provenance_ref(project_manifest, origin=origin)
        _record_restored_provenance(env_client, tmp_path, "features/slash-name")
        pinned_base = subprocess.check_output(
            ["git", "-C", str(project_manifest), "rev-parse", "HEAD"], text=True
        ).strip()

        command = env_client.environments.checkout_command(
            project_manifest,
            "feat/literal-slash-provenance",
            options=EnvironmentCheckoutOptions(base_ref=pinned_base),
        )

        branch_probe = next(
            step
            for step in command._prepared().steps
            if step.step_id == "checkout.validate.git.branch"
        )
        assert isinstance(branch_probe, PreparedStep)
        assert branch_probe.argv[-1] == "refs/heads/features/slash-name"

    def test_checkout_with_plan_returns_secret_free_final_plan(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        expected = env_client.environments.plan_checkout(
            project_manifest,
            "feat/public-result",
            options=EnvironmentCheckoutOptions(python=str(fake_python), source_database="comerta"),
        )
        result = env_client.environments.checkout_with_plan(
            project_manifest,
            "feat/public-result",
            options=EnvironmentCheckoutOptions(python=str(fake_python), source_database="comerta"),
        )

        assert result.environment.branch == "feat/public-result"
        assert result.plan == expected

    def test_stale_dry_run_reports_refresh_without_mutation(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _add_test_instance_config(project_manifest, default_base_ref="main", git_branch="main")
        manifest = project_manifest / ".odcli" / "project.toml"
        manifest.write_text(
            manifest.read_text().replace(
                "\n\n[test_instance]", "\nrefresh_after_hours = 1\n\n[test_instance]"
            )
        )
        stale = _catalog_backup(
            tmp_path,
            name="dry-run-stale",
            branch="main",
            downloaded_at=FIXED_NOW - timedelta(hours=2),
        )
        _record_backup(env_client, stale)
        env_client.get_catalog().record_restore("localhost", 5432, "comerta", str(stale.id))
        coordinator = MagicMock()
        monkeypatch.setattr(
            "odoo_instance_sdk.internal.database_preparation.DatabasePreparationCoordinator",
            lambda _client: coordinator,
        )

        plan = env_client.environments.plan_checkout(
            project_manifest,
            "feat/dry-stale",
            options=EnvironmentCheckoutOptions(python=str(fake_python), source_database="comerta"),
        )

        assert plan.freshness.value == "stale"
        assert plan.preparation_actions == (
            DatabasePreparationAction.DOWNLOAD,
            DatabasePreparationAction.RESTORE,
            DatabasePreparationAction.SWITCH_DEFAULT,
        )
        coordinator.prepare.assert_not_called()
        assert 'default_source_database = "comerta"' in manifest.read_text()

    def test_stale_checkout_requires_a_separate_refresh_phase(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _add_test_instance_config(project_manifest, default_base_ref="main", git_branch="main")
        manifest = project_manifest / ".odcli" / "project.toml"
        manifest.write_text(
            manifest.read_text().replace(
                "\n\n[test_instance]", "\nrefresh_after_hours = 1\n\n[test_instance]"
            )
        )
        stale = _catalog_backup(
            tmp_path,
            name="stale",
            branch="main",
            downloaded_at=FIXED_NOW - timedelta(hours=2),
        )
        fresh = _catalog_backup(
            tmp_path,
            name="fresh",
            branch="main",
            downloaded_at=FIXED_NOW,
        )
        _record_backup(env_client, stale)
        _record_backup(env_client, fresh)
        catalog = env_client.get_catalog()
        catalog.record_restore("localhost", 5432, "comerta", str(stale.id))
        catalog.record_restore("localhost", 5432, "fresh_db", str(fresh.id))

        coordinator = MagicMock()

        monkeypatch.setattr(
            "odoo_instance_sdk.internal.database_preparation.DatabasePreparationCoordinator",
            lambda _client: coordinator,
        )

        with pytest.raises(StalePlanError, match="separate phase"):
            env_client.environments.checkout_with_plan(
                project_manifest,
                "feat/replanned",
                options=EnvironmentCheckoutOptions(python=str(fake_python)),
            )

        coordinator.prepare.assert_not_called()
        assert env_client.environments.list(project=project_manifest) == []

    def test_unpinned_project_refresh_fails_before_preparation_mutation(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _add_test_instance_config(project_manifest, default_base_ref="main", git_branch="main")
        manifest = project_manifest / ".odcli" / "project.toml"
        manifest.write_text(
            manifest.read_text().replace(
                "\n\n[test_instance]", "\nrefresh_after_hours = 1\n\n[test_instance]"
            )
        )
        stale = _catalog_backup(
            tmp_path,
            name="unpinned-stale",
            branch="main",
            downloaded_at=FIXED_NOW - timedelta(hours=2),
        )
        _record_backup(env_client, stale)
        env_client.get_catalog().record_restore("localhost", 5432, "comerta", str(stale.id))
        monkeypatch.delenv("ODCLI_TEST_INSTANCE_ORIGIN_PINS", raising=False)
        monkeypatch.setenv("ODCLI_TEST_MASTER_PASSWORD", "remote-secret")
        before = manifest.read_text()

        with pytest.raises(StalePlanError, match="separate phase"):
            env_client.environments.checkout(
                project_manifest,
                "feat/unpinned-refresh",
                options=EnvironmentCheckoutOptions(python=str(fake_python)),
            )

        assert manifest.read_text() == before
        assert env_client.environments.list(project=project_manifest) == []
        branches = subprocess.run(
            ["git", "branch", "--list", "feat/unpinned-refresh"],
            cwd=project_manifest,
            capture_output=True,
            text=True,
            check=True,
        )
        assert branches.stdout.strip() == ""

    def test_checkout_without_freshness_threshold_never_refreshes(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _add_test_instance_config(project_manifest)
        coordinator = MagicMock()
        monkeypatch.setattr(
            "odoo_instance_sdk.internal.database_preparation.DatabasePreparationCoordinator",
            lambda _client: coordinator,
        )

        result = env_client.environments.checkout_with_plan(
            project_manifest,
            "feat/no-age-refresh",
            options=EnvironmentCheckoutOptions(python=str(fake_python), source_database="comerta"),
        )

        coordinator.prepare.assert_not_called()
        assert result.plan.warnings

    def test_failed_stale_preparation_leaves_checkout_untouched(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _add_test_instance_config(project_manifest, default_base_ref="main", git_branch="main")
        manifest = project_manifest / ".odcli" / "project.toml"
        manifest.write_text(
            manifest.read_text().replace(
                "\n\n[test_instance]", "\nrefresh_after_hours = 1\n\n[test_instance]"
            )
        )
        stale = _catalog_backup(
            tmp_path,
            name="failed-stale",
            branch="main",
            downloaded_at=FIXED_NOW - timedelta(hours=2),
        )
        _record_backup(env_client, stale)
        env_client.get_catalog().record_restore("localhost", 5432, "comerta", str(stale.id))
        coordinator = MagicMock()
        coordinator.prepare.side_effect = RuntimeError("preparation failed")
        monkeypatch.setattr(
            "odoo_instance_sdk.internal.database_preparation.DatabasePreparationCoordinator",
            lambda _client: coordinator,
        )

        with pytest.raises(StalePlanError, match="separate phase"):
            env_client.environments.checkout(
                project_manifest,
                "feat/failed-refresh",
                options=EnvironmentCheckoutOptions(
                    python=str(fake_python), source_database="comerta"
                ),
            )

        assert env_client.environments.list(project=project_manifest) == []
        assert 'default_source_database = "comerta"' in manifest.read_text()

    def test_unknown_provenance_requires_current_call_source_database(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        _add_test_instance_config(project_manifest)

        explicit = env_client.environments.plan_checkout(
            project_manifest,
            "feat/explicit-source",
            options=EnvironmentCheckoutOptions(python=str(fake_python), source_database="comerta"),
        )
        assert explicit.provenance.status is BackupProvenanceStatus.UNKNOWN
        assert explicit.warnings == (
            (
                "Backup provenance is unknown for explicit source database 'comerta'; "
                "branch compatibility could not be verified."
            ),
        )

        with pytest.raises(EnvironmentConflictError, match="--source-db"):
            env_client.environments.plan_checkout(
                project_manifest,
                "feat/inferred-source",
                options=EnvironmentCheckoutOptions(python=str(fake_python)),
            )

    def test_unknown_inferred_provenance_without_test_instance_is_rejected(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        with pytest.raises(EnvironmentConflictError, match="--source-db"):
            env_client.environments.plan_checkout(
                project_manifest,
                "feat/inferred-without-test-instance",
                options=EnvironmentCheckoutOptions(python=str(fake_python)),
            )

    @pytest.mark.parametrize("with_legacy_backup", [False, True])
    def test_inferred_unknown_stale_refresh_fails_before_preparation_mutation(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        with_legacy_backup: bool,
    ) -> None:
        _add_test_instance_config(project_manifest, default_base_ref="main")
        manifest = project_manifest / ".odcli" / "project.toml"
        manifest.write_text(
            manifest.read_text().replace(
                "\n\n[test_instance]", "\nrefresh_after_hours = 1\n\n[test_instance]"
            )
        )
        if with_legacy_backup:
            stale = _catalog_backup(
                tmp_path,
                name="legacy-stale",
                branch=None,
                downloaded_at=FIXED_NOW - timedelta(hours=2),
            )
            _record_backup(env_client, stale)
            env_client.get_catalog().record_restore("localhost", 5432, "comerta", str(stale.id))

        coordinator = MagicMock()
        monkeypatch.setattr(
            "odoo_instance_sdk.internal.database_preparation.DatabasePreparationCoordinator",
            lambda _client: coordinator,
        )
        before = manifest.read_text()

        with pytest.raises(EnvironmentConflictError, match="backup provenance is unknown"):
            env_client.environments.checkout(
                project_manifest,
                "feat/inferred-legacy-stale",
                options=EnvironmentCheckoutOptions(python=str(fake_python)),
            )

        coordinator.prepare.assert_not_called()
        assert manifest.read_text() == before
        assert env_client.environments.list(project=project_manifest) == []

    def test_nonfresh_without_test_instance_fails_before_execution_or_dry_run_mutation(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        manifest = project_manifest / ".odcli" / "project.toml"
        manifest.write_text(
            manifest.read_text() + 'default_base_ref = "main"\nrefresh_after_hours = 1\n'
        )
        stale = _catalog_backup(
            tmp_path,
            name="stale-without-test-instance",
            branch="main",
            downloaded_at=FIXED_NOW - timedelta(hours=2),
        )
        _record_backup(env_client, stale)
        env_client.get_catalog().record_restore("localhost", 5432, "comerta", str(stale.id))
        options = EnvironmentCheckoutOptions(python=str(fake_python), source_database="comerta")

        with pytest.raises(ConfigError, match=r"requires \[test_instance\]"):
            env_client.environments.plan_checkout(
                project_manifest, "feat/stale-without-test-instance", options=options
            )

        coordinator = MagicMock()
        monkeypatch.setattr(
            "odoo_instance_sdk.internal.database_preparation.DatabasePreparationCoordinator",
            lambda _client: coordinator,
        )
        with pytest.raises(ConfigError, match=r"requires \[test_instance\]"):
            env_client.environments.checkout(
                project_manifest, "feat/stale-without-test-instance", options=options
            )
        coordinator.prepare.assert_not_called()
        assert env_client.environments.list(project=project_manifest) == []

    def test_inferred_unknown_nonfresh_without_test_instance_is_rejected_first(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        tmp_path: Path,
    ) -> None:
        manifest = project_manifest / ".odcli" / "project.toml"
        manifest.write_text(
            manifest.read_text() + 'default_base_ref = "main"\nrefresh_after_hours = 1\n'
        )
        stale = _catalog_backup(
            tmp_path,
            name="unknown-nonfresh-no-test-instance",
            branch=None,
            downloaded_at=FIXED_NOW - timedelta(hours=2),
        )
        _record_backup(env_client, stale)
        env_client.get_catalog().record_restore("localhost", 5432, "comerta", str(stale.id))

        with pytest.raises(EnvironmentConflictError, match="backup provenance is unknown"):
            env_client.environments.checkout(
                project_manifest,
                "feat/unknown-nonfresh-no-test-instance",
                options=EnvironmentCheckoutOptions(python=str(fake_python)),
            )

    def test_explicit_base_precedes_project_default_and_head_is_fallback(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        manifest = project_manifest / ".odcli" / "project.toml"
        manifest.write_text(manifest.read_text() + 'default_base_ref = "main"\n')

        configured = env_client.environments._plan_checkout(
            project_manifest,
            "feat/configured-base",
            options=EnvironmentCheckoutOptions(python=str(fake_python), source_database="comerta"),
        )
        explicit = env_client.environments._plan_checkout(
            project_manifest,
            "feat/explicit-base",
            options=EnvironmentCheckoutOptions(
                base_ref="HEAD", python=str(fake_python), source_database="comerta"
            ),
        )

        assert configured.base_ref == "main"
        assert explicit.base_ref == "HEAD"

    @pytest.mark.serial
    def test_auto_port_retries_after_os_reserved_default(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import socket

        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        for _ in range(20):
            listener.bind(("127.0.0.1", 0))
            reserved = int(listener.getsockname()[1])
            probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                probe.bind(("127.0.0.1", reserved + 1))
            except OSError:
                listener.close()
                listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                probe.close()
                continue
            probe.close()
            break
        else:
            listener.close()
            pytest.fail("could not find adjacent free ports for allocation test")
        monkeypatch.setattr(
            "odoo_instance_sdk.internal.port_allocation._HTTP_RANGE_START", reserved
        )
        monkeypatch.setattr(
            "odoo_instance_sdk.internal.port_allocation._HTTP_RANGE_END", reserved + 30
        )
        listener.listen()
        try:
            env = env_client.environments.checkout(
                project_manifest,
                "feat/next-port",
                options=EnvironmentCheckoutOptions(
                    python=str(fake_python), source_database="comerta"
                ),
            )
        finally:
            listener.close()
        assert env.http_port == reserved + 1

    @pytest.mark.serial
    def test_second_branch_skips_generated_http_port(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        opts = EnvironmentCheckoutOptions(python=str(fake_python), source_database="comerta")
        first = env_client.environments.checkout(project_manifest, "feat/port-a", options=opts)
        generated = Path(first.generated_config_path)
        generated.write_text("[options]\nhttp_interface = 127.0.0.1\nhttp_port = 8077\n")
        second = env_client.environments.checkout(project_manifest, "feat/port-b", options=opts)
        assert second.http_port != 8077

    def test_missing_venv_interpreter_hints_create_venv(
        self, env_client: OdooClient, project_manifest: Path
    ) -> None:
        opts = EnvironmentCheckoutOptions(python="/nonexistent/python", source_database="comerta")
        with pytest.raises((InstanceConfigurationError, ConfigError)):
            env_client.environments.checkout(project_manifest, "feat/x", options=opts)

    def test_checkout_accepts_non_executable_odoo_bin(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        odoo_bin = fake_python.parent / "odoo-bin"
        odoo_bin.chmod(0o644)

        plan = env_client.environments.plan_checkout(
            project_manifest,
            "feat/non-executable-odoo-bin",
            options=EnvironmentCheckoutOptions(python=str(fake_python), source_database="comerta"),
        )

        assert plan.branch == "feat/non-executable-odoo-bin"

    def test_active_environment_conflict(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        opts = EnvironmentCheckoutOptions(
            python=str(fake_python),
            db_mode=EnvironmentDatabaseMode.SHARED,
            source_database="comerta",
        )
        env_client.environments.checkout(project_manifest, "feat/x", options=opts)
        with pytest.raises(EnvironmentConflictError):
            env_client.environments.checkout(project_manifest, "feat/x", options=opts)

    def test_multiple_db_names_requires_source_db(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path, git_repo: Path
    ) -> None:
        cfg = git_repo / "odoo.conf"
        cfg.write_text(
            "[options]\ndb_name = comerta,test\nhttp_interface = 127.0.0.1\nhttp_port = 8069\n"
        )
        manifest = project_manifest / ".odcli" / "project.toml"
        manifest.write_text(
            textwrap.dedent(f"""\
            [project]
            odoo_bin = "/usr/bin/odoo"
            python = "{fake_python}"
            source_config = "odoo.conf"
        """)
        )
        opts = EnvironmentCheckoutOptions(
            python=str(fake_python), db_mode=EnvironmentDatabaseMode.SHARED, config_path=cfg
        )
        with pytest.raises(ConfigError):
            env_client.environments.checkout(project_manifest, "feat/multi", options=opts)

    def test_dirty_main_does_not_block(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path, git_repo: Path
    ) -> None:
        (git_repo / "dirty.txt").write_text("uncommitted")
        subprocess.run(["git", "add", "dirty.txt"], cwd=git_repo, check=True, capture_output=True)
        opts = EnvironmentCheckoutOptions(
            python=str(fake_python),
            db_mode=EnvironmentDatabaseMode.SHARED,
            source_database="comerta",
        )
        env = env_client.environments.checkout(project_manifest, "feat/dirty", options=opts)
        assert env.state == EnvironmentState.READY


class TestCheckoutShared:
    def test_shared_checkout_success(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path, source_config: Path
    ) -> None:
        opts = EnvironmentCheckoutOptions(
            python=str(fake_python),
            db_mode=EnvironmentDatabaseMode.SHARED,
            config_path=source_config,
            source_database="comerta",
        )
        env = env_client.environments.checkout(project_manifest, "feat/shared", options=opts)
        assert env.state == EnvironmentState.READY
        assert env.db_mode == EnvironmentDatabaseMode.SHARED
        assert env.source_db_name == "comerta"
        assert env.target_db_name is None
        assert env.backup_id is None
        assert Path(env.worktree_path).is_dir()
        assert Path(env.generated_config_path).is_file()

    def test_generated_config_has_correct_db_name(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        opts = EnvironmentCheckoutOptions(
            python=str(fake_python),
            db_mode=EnvironmentDatabaseMode.SHARED,
            source_database="comerta",
        )
        env = env_client.environments.checkout(project_manifest, "feat/cfg", options=opts)
        gen_cfg = Path(env.generated_config_path)
        content = gen_cfg.read_text()
        assert "comerta" in content
        assert f"http_port = {env.http_port}" in content

    def test_managed_compose_shared_checkout_binds_project_filestore(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        source_config: Path,
    ) -> None:
        source_config.write_text(
            source_config.read_text().replace("data_dir = /tmp/odoo_data\n", "")
        )
        _add_compose_config(project_manifest)

        env = env_client.environments.checkout(
            project_manifest,
            "feat/shared-compose-filestore",
            options=EnvironmentCheckoutOptions(
                python=str(fake_python),
                db_mode=EnvironmentDatabaseMode.SHARED,
                source_database="comerta",
            ),
        )

        from odoo_instance_sdk.internal.odoo_config import parse_odoo_config

        config = parse_odoo_config(Path(env.generated_config_path))
        assert env.state is EnvironmentState.READY
        assert Path(config["data_dir"]) == (project_manifest / ".odcli" / "filestore").resolve()

    def test_external_checkout_preserves_explicit_source_filestore(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        env = env_client.environments.checkout(
            project_manifest,
            "feat/external-filestore",
            options=EnvironmentCheckoutOptions(
                python=str(fake_python),
                db_mode=EnvironmentDatabaseMode.SHARED,
                source_database="comerta",
            ),
        )

        from odoo_instance_sdk.internal.odoo_config import parse_odoo_config

        config = parse_odoo_config(Path(env.generated_config_path))
        assert config["data_dir"] == "/tmp/odoo_data"

    def test_unsafe_managed_filestore_fails_before_checkout_state(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        tmp_path: Path,
    ) -> None:
        _add_compose_config(project_manifest)
        outside = tmp_path / "outside-filestore"
        outside.mkdir()
        filestore = project_manifest / ".odcli" / "filestore"
        filestore.rmdir()
        filestore.symlink_to(outside, target_is_directory=True)

        with pytest.raises(
            (InstanceConfigurationError, ConfigError),
            match=r"(regular directory|must not traverse a symlink)",
        ):
            env_client.environments.checkout(
                project_manifest,
                "feat/unsafe-filestore",
                options=EnvironmentCheckoutOptions(
                    python=str(fake_python),
                    db_mode=EnvironmentDatabaseMode.SHARED,
                    source_database="comerta",
                ),
            )

        assert env_client.environments.list(project=project_manifest) == []

    def test_in_repo_managed_filestore_symlink_fails_before_checkout_state(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
    ) -> None:
        _add_compose_config(project_manifest)
        target = project_manifest / "sensitive-filestore"
        target.mkdir()
        filestore = project_manifest / ".odcli" / "filestore"
        filestore.rmdir()
        filestore.symlink_to(target, target_is_directory=True)

        with pytest.raises(
            (InstanceConfigurationError, ConfigError),
            match=r"(regular directory|must not traverse a symlink)",
        ):
            env_client.environments.checkout(
                project_manifest,
                "feat/in-repo-unsafe-filestore",
                options=EnvironmentCheckoutOptions(
                    python=str(fake_python),
                    db_mode=EnvironmentDatabaseMode.SHARED,
                    source_database="comerta",
                ),
            )

        assert env_client.environments.list(project=project_manifest) == []

    def test_managed_filestore_symlink_swap_fails_before_checkout_state(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        tmp_path: Path,
    ) -> None:
        _add_compose_config(project_manifest)
        command = env_client.environments.checkout_command(
            project_manifest,
            "feat/swapped-filestore",
            options=EnvironmentCheckoutOptions(
                python=str(fake_python),
                db_mode=EnvironmentDatabaseMode.SHARED,
                source_database="comerta",
            ),
        )
        outside = tmp_path / "swapped-filestore"
        outside.mkdir()
        filestore = project_manifest / ".odcli" / "filestore"
        filestore.rmdir()
        filestore.symlink_to(outside, target_is_directory=True)

        with pytest.raises(InstanceConfigurationError, match="regular directory"):
            command.run()

        assert env_client.environments.list(project=project_manifest) == []

    def test_applied_snapshot_separates_generated_bindings_and_addons(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        source_config: Path,
    ) -> None:
        source_config.write_text(
            "[options]\n"
            "db_name = comerta\n"
            "http_interface = 127.0.0.1\n"
            "http_port = 8069\n"
            "db_host = localhost\n"
            "db_port = 5432\n"
            "db_user = odoo\n"
            "db_password = secret\n"
            "addons_path = addons,/opt/odoo/addons\n"
            "limit_memory_hard = 2147483648\n",
            encoding="utf-8",
        )
        env = env_client.environments.checkout(
            project_manifest,
            "feat/applied-config-boundaries",
            options=EnvironmentCheckoutOptions(
                python=str(fake_python),
                config_path=source_config,
                db_mode=EnvironmentDatabaseMode.SHARED,
                source_database="comerta",
            ),
        )

        row = env_client.get_catalog().get_environment(str(env.id))
        assert row is not None
        document = decode_applied_settings(row["applied_settings_json"])
        components = cast("dict[str, dict[str, JsonValue]]", document["components"])
        assert components["odoo"] == {
            "status": "known",
            "values": {"limit_memory_hard": "2147483648"},
        }
        assert components["addons"] == {
            "status": "known",
            "paths": sorted(
                [str((Path(env.worktree_path) / "addons").resolve()), "/opt/odoo/addons"]
            ),
        }

    def test_disappeared_dependency_after_apply_rolls_back_checkout_evidence(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        requirements = project_manifest / "requirements.txt"
        requirements.write_text("requests\n", encoding="utf-8")
        subprocess.run(["git", "add", "requirements.txt"], cwd=project_manifest, check=True)
        subprocess.run(
            ["git", "commit", "-m", "checkout requirements"], cwd=project_manifest, check=True
        )
        manifest = project_manifest / ".odcli" / "project.toml"
        manifest.write_text(
            manifest.read_text(encoding="utf-8") + 'requirements = ["requirements.txt"]\n',
            encoding="utf-8",
        )

        from odoo_instance_sdk.internal.proc import run as executor_module

        original_pump = executor_module._run_pump

        def disappear_after_apply(
            step: PreparedStep,
            *,
            timeout: float | None,
            environment_snapshot: tuple[tuple[str, str], ...],
            observer: StepObserver | None,
            observe_output: bool,
            max_output_bytes: int | None = None,
        ) -> tuple[int, bytes, bytes, float]:
            result = original_pump(
                step,
                timeout=timeout,
                environment_snapshot=environment_snapshot,
                observer=observer,
                observe_output=observe_output,
                max_output_bytes=max_output_bytes,
            )
            if "install" in step.argv:
                Path(str(step.cwd), "requirements.txt").unlink()
            return result

        monkeypatch.setattr(executor_module, "_run_pump", disappear_after_apply)
        with pytest.raises(ConfigError, match="dependency input is unavailable"):
            env_client.environments.checkout(
                project_manifest,
                "feat/checkout-missing-input",
                options=EnvironmentCheckoutOptions(
                    python=str(fake_python),
                    db_mode=EnvironmentDatabaseMode.SHARED,
                    source_database="comerta",
                ),
            )

        env = env_client.environments.list(project=project_manifest)[0]
        assert env.state in {EnvironmentState.FAILED, EnvironmentState.CLEANUP_FAILED}
        row = env_client.get_catalog().get_environment(str(env.id))
        assert row is not None
        assert row["applied_settings_json"] == LEGACY_UNKNOWN_APPLIED_SETTINGS_JSON

    def test_shared_remove_does_not_drop_source_db(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        opts = EnvironmentCheckoutOptions(
            python=str(fake_python),
            db_mode=EnvironmentDatabaseMode.SHARED,
            source_database="comerta",
        )
        env = env_client.environments.checkout(project_manifest, "feat/rm", options=opts)
        env_client.environments.remove(env)
        removed = env_client.environments.get(str(env.id))
        assert removed.state == EnvironmentState.REMOVED


class TestCheckoutCopy:
    @pytest.fixture(autouse=True)
    def _fake_psql(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        executable = tmp_path / "psql"
        marker = tmp_path / "psql-called"
        executable.write_text(
            "#!/bin/sh\n"
            'if [ "${ODCLI_TEST_PSQL_FAILURE:-}" = "1" ]; then\n'
            "  printf 'probe failed\\n' >&2\n"
            "  exit 1\n"
            "fi\n"
            'case "$*" in *convert_to*store_fname*) '
            'if [ -n "${ODCLI_TEST_PSQL_ATTACHMENT_ROW:-}" ]; then '
            'printf "%s\\n" "$ODCLI_TEST_PSQL_ATTACHMENT_ROW"; fi; exit 0 ;; esac\n'
            'if [ "${ODCLI_TEST_PSQL_EXISTS_BEFORE:-}" = "1" ]; then\n'
            "  printf '1\\n'\n"
            "  exit 0\n"
            "fi\n"
            f'if [ -f "{marker}" ]; then\n'
            "  printf '1\\n'\n"
            "else\n"
            f'  : > "{marker}"\n'
            "fi\n"
        )
        executable.chmod(0o755)
        monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    @pytest.fixture(autouse=True)
    def _real_auxiliary_lifecycle(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            "odoo_instance_sdk.resources.instance.auxiliary_restore._assert_http_port_free",
            lambda _config: None,
        )
        monkeypatch.setattr(
            OdooInstance,
            "wait_ready",
            lambda _self, _process, *, timeout, version_info=False, database_manager=False: None,
        )

        def spawn(_executor: object, step: PreparedStep, **_kwargs: object) -> ProcessHandle:
            process = MagicMock()
            process.pid = 123
            return ProcessHandle(
                process=process,
                argv=step.argv,
                process_group_id=123,
                session_id=123,
                inherited_stdio=step.inherit_stdio,
                step=step,
            )

        monkeypatch.setattr("odoo_instance_sdk.internal.proc.run.SubprocessExecutor.spawn", spawn)

    def _checkout_copy(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        branch: str,
        instance: OdooInstance,
    ) -> OdooInstance:
        from odoo_instance_sdk.internal.proc import active_context
        from odoo_instance_sdk.resources.instance import InstanceFactory

        restore_method = cast("Any", instance.databases._restore_after_verified_absence)
        if restore_method.side_effect is None:

            def consume_restore_probe(*_args: object, **_kwargs: object) -> None:
                context = active_context()
                assert context is not None
                context.process("database.restore.exists-after")

            restore_method.side_effect = consume_restore_probe

        InstanceFactory.from_config = MagicMock(return_value=instance)  # type: ignore[method-assign]
        opts = EnvironmentCheckoutOptions(
            python=str(fake_python),
            db_mode=EnvironmentDatabaseMode.COPY,
            target_database="copy_target",
            source_database="comerta",
        )
        env_client.environments.checkout(project_manifest, branch, options=opts)
        return instance

    @staticmethod
    def _assert_auxiliary_cleanup(instance: OdooInstance) -> None:
        cast("Any", instance._client.register_process).assert_called_once()
        cast("Any", instance._client.unregister_process).assert_called_once()

    @staticmethod
    def _configure_real_copy_instance(
        instance: OdooInstance,
        monkeypatch: pytest.MonkeyPatch,
        *,
        database_names: tuple[str, ...],
    ) -> MagicMock:
        object.__setattr__(
            instance,
            "config",
            InstanceConfig(
                base_url="http://localhost:8069",
                master_password="admin",
                db_host="localhost",
                db_port=5432,
                db_user="odoo",
            ),
        )
        monkeypatch.setattr(type(instance.databases), "names", lambda _self: database_names)
        restore = MagicMock()
        restore.side_effect = lambda *_args, **_kwargs: (
            __import__("odoo_instance_sdk.internal.proc", fromlist=("active_context",))
            .active_context()
            .process("database.restore.exists-after")
        )
        monkeypatch.setattr(instance.databases, "_restore_after_verified_absence", restore)
        return restore

    @staticmethod
    def _real_copy_result_factory(snapshot: Any) -> Any:
        def result_for(step: PreparedProcess) -> ProcessResult:
            prepared = cast("PreparedStep", step)
            stdout = {
                "checkout.validate.git.toplevel": str(snapshot.private.repo_root),
                "checkout.validate.git.common-dir": snapshot.private.git_common_dir,
                "checkout.validate.git.base": snapshot.private.base_revision,
                "database.restore.exists-after": "1",
            }.get(prepared.step_id, "")
            if prepared.step_id == "checkout.worktree":
                snapshot.private.worktree.mkdir(parents=True)
            return ProcessResult(
                argv=prepared.argv,
                returncode=0,
                stdout=stdout,
                stderr="",
                duration=0.0,
                cwd=prepared.cwd,
                environment=prepared.environment,
            )

        return result_for

    def _real_copy_command(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        *,
        branch: str,
        target_database: str,
        backup_id: uuid.UUID | None = None,
        remote_name: str | None = None,
    ) -> tuple[Command[DevelopmentEnvironment], RecordingExecutor]:
        snapshot = env_client.environments._build_checkout_snapshot(
            project_manifest,
            branch,
            options=EnvironmentCheckoutOptions(
                python=str(fake_python),
                db_mode=EnvironmentDatabaseMode.COPY,
                backup_id=backup_id,
                remote_name=remote_name,
                target_database=target_database,
            ),
        )
        executor = RecordingExecutor(result_factory=self._real_copy_result_factory(snapshot))
        return env_client.environments._command_from_snapshot(snapshot, executor=executor), executor

    @staticmethod
    def _assert_restore_probe_pair(executor: RecordingExecutor) -> None:
        probe_ids = [
            step.step_id
            for step in executor.executed
            if step.step_id.startswith("database.restore.exists-")
        ]
        assert probe_ids == [f"database.restore.exists-{suffix}" for suffix in ("before", "after")]

    def test_selected_backup_real_database_resource_consumes_restore_probes_once(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        backup = _valid_retained_backup(tmp_path)
        _record_backup(env_client, backup)
        instance = env_client.instance("http://localhost:8069", master_password="admin")
        restore = self._configure_real_copy_instance(
            instance, monkeypatch, database_names=("comerta",)
        )
        monkeypatch.setattr(InstanceFactory, "from_config", MagicMock(return_value=instance))
        command, executor = self._real_copy_command(
            env_client,
            project_manifest,
            fake_python,
            branch="feat/real-retained",
            backup_id=backup.id,
            target_database="retained_copy",
        )
        plan_ids = tuple(step.step_id for step in command.plan.steps)
        before_index = plan_ids.index("database.restore.exists-before")
        assert plan_ids.count("database.restore.exists-before") == 1
        assert plan_ids.count("database.restore.exists-after") == 1
        assert plan_ids[before_index : before_index + 2] == (
            "database.restore.exists-before",
            "database.restore.exists-after",
        )
        env = command.run()

        assert env.state is EnvironmentState.READY
        self._assert_restore_probe_pair(executor)
        restore.assert_called_once_with(
            backup,
            "retained_copy",
            copy=True,
            neutralize_database=True,
        )
        assert env.backup_id == backup.id
        assert (journal := env_client.get_catalog().get_copy_journal(str(env.id))) is not None
        assert journal["backup_ownership"] == "borrowed"
        assert (backup_row := env_client.get_catalog().get_by_id(str(backup.id))) is not None
        assert backup_row["state"] == "available"

    def test_selected_backup_existing_target_fails_before_restore_and_preserves_backup(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        backup = _valid_retained_backup(tmp_path)
        _record_backup(env_client, backup)
        instance = env_client.instance("http://localhost:8069", master_password="admin")
        restore = self._configure_real_copy_instance(
            instance, monkeypatch, database_names=("comerta", "retained_copy")
        )
        monkeypatch.setattr(InstanceFactory, "from_config", MagicMock(return_value=instance))
        command, executor = self._real_copy_command(
            env_client,
            project_manifest,
            fake_python,
            branch="feat/real-existing",
            backup_id=backup.id,
            target_database="retained_copy",
        )
        with pytest.raises(DatabaseAlreadyExistsError, match="already exists"):
            command.run()

        assert [step.step_id for step in executor.executed] == [
            "checkout.validate.git.toplevel",
            "checkout.validate.git.common-dir",
            "checkout.validate.git.base",
            "checkout.validate.git.branch",
        ]
        restore.assert_not_called()
        assert env_client.environments.list(project=project_manifest) == []
        backup_row = env_client.get_catalog().get_by_id(str(backup.id))
        assert backup_row is not None and backup_row["state"] == "available"

    def test_named_remote_real_database_resource_consumes_restore_probes_once(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _add_named_remote_config(project_manifest)
        backup = _valid_retained_backup(tmp_path, branch="main")
        backup = Backup(
            id=backup.id,
            source_base_url=backup.source_base_url,
            database_name="staging_db",
            format=backup.format,
            filestore_requested=backup.filestore_requested,
            path=backup.path,
            filename=backup.filename,
            size_bytes=backup.size_bytes,
            sha256=backup.sha256,
            downloaded_at=backup.downloaded_at,
            source_git_branch=backup.source_git_branch,
            source_name="staging",
        )
        remote = MagicMock()

        def record_remote_backup(*_args: object, **_kwargs: object) -> Backup:
            _record_backup(env_client, backup)
            return backup

        remote.databases.backup.side_effect = record_remote_backup
        local = env_client.instance("http://localhost:8069", master_password="admin")
        restore = self._configure_real_copy_instance(
            local, monkeypatch, database_names=("comerta",)
        )
        monkeypatch.setattr(InstanceFactory, "from_config", MagicMock(return_value=local))
        monkeypatch.setattr(InstanceFactory, "__call__", lambda *_args, **_kwargs: remote)
        monkeypatch.setenv("ODCLI_REMOTE_STAGING_MASTER_PASSWORD", "staging-secret")

        command, executor = self._real_copy_command(
            env_client,
            project_manifest,
            fake_python,
            branch="feat/real-named",
            remote_name="staging",
            target_database="staging_copy",
        )
        env = command.run()

        assert env.state is EnvironmentState.READY
        self._assert_restore_probe_pair(executor)
        remote.databases.backup.assert_called_once()
        restore.assert_called_once_with(
            backup,
            "staging_copy",
            copy=True,
            neutralize_database=True,
        )
        assert env.backup_id == backup.id
        assert (journal := env_client.get_catalog().get_copy_journal(str(env.id))) is not None
        assert journal["backup_ownership"] == "borrowed"
        assert (backup_row := env_client.get_catalog().get_by_id(str(backup.id))) is not None
        assert backup_row["state"] == "available"

    def test_copy_success_records_restored_journal(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        instance = _copy_instance(env_client, target_exists=True)
        _record_backup(env_client, instance.databases.backup.return_value)

        self._checkout_copy(
            env_client, project_manifest, fake_python, "feat/copy-success", instance
        )
        self._assert_auxiliary_cleanup(instance)

        env = env_client.environments.list(project=project_manifest)[0]
        journal = env_client.get_catalog().get_copy_journal(str(env.id))
        assert env.state is EnvironmentState.READY
        assert journal is not None and journal["stage"] == "restored"
        assert env.backup_id == instance.databases.backup.return_value.id

    def test_managed_compose_copy_checkout_binds_project_filestore(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        source_config: Path,
    ) -> None:
        source_config.write_text(
            source_config.read_text().replace("data_dir = /tmp/odoo_data\n", "")
        )
        _add_compose_config(project_manifest)
        instance = _copy_instance(env_client, target_exists=True)
        _record_backup(env_client, instance.databases.backup.return_value)

        self._checkout_copy(
            env_client, project_manifest, fake_python, "feat/copy-compose-filestore", instance
        )

        from odoo_instance_sdk.internal.odoo_config import parse_odoo_config

        env = env_client.environments.list(project=project_manifest)[0]
        config = parse_odoo_config(Path(env.generated_config_path))
        assert env.state is EnvironmentState.READY
        assert Path(config["data_dir"]) == (project_manifest / ".odcli" / "filestore").resolve()

    def test_copy_restore_creates_exactly_one_restore_audit_record(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        instance = _copy_instance(env_client, target_exists=True)
        backup = instance.databases.backup.return_value
        _record_backup(env_client, backup)

        def restore_with_database_audit(*_args: object, **_kwargs: object) -> None:
            env_client.get_catalog().record_restore(
                "localhost", 5432, "copy_target", str(backup.id)
            )

        instance.databases._restore_after_verified_absence.side_effect = restore_with_database_audit
        self._checkout_copy(
            env_client, project_manifest, fake_python, "feat/copy-one-audit", instance
        )

        catalog = env_client.get_catalog()
        rows = catalog._conn.execute(
            "SELECT (SELECT COUNT(*) FROM restores WHERE database_name = ? AND backup_id = ?), "
            "(SELECT COUNT(*) FROM database_events WHERE database_name = ? AND backup_id = ? "
            "AND event_type = 'restored')",
            ("copy_target", str(backup.id), "copy_target", str(backup.id)),
        ).fetchone()
        assert rows is not None and tuple(rows) == (1, 1)

    def test_copy_existing_target_rolls_back_artifacts(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        instance = _copy_instance(env_client)
        instance.databases.list.return_value = (
            Database(name="comerta", backup=NoBackup()),
            Database(name="copy_target", backup=NoBackup()),
        )
        instance.databases.names.return_value = ("comerta", "copy_target")

        with pytest.raises(DatabaseAlreadyExistsError, match="already exists"):
            self._checkout_copy(
                env_client, project_manifest, fake_python, "feat/copy-existing", instance
            )
        self._assert_auxiliary_cleanup(instance)

        # Target ownership is rejected before a catalog row, worktree, config,
        # venv, or provisioning lock can be created.
        from odoo_instance_sdk.internal.paths import get_catalog_path

        assert not get_catalog_path().exists()
        assert env_client.environments.list(project=project_manifest) == []

    def test_copy_unavailable_source_rolls_back_artifacts(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        instance = _copy_instance(env_client)
        instance.databases.list.side_effect = OSError("offline")
        instance.databases.names.side_effect = OSError("offline")

        with pytest.raises(InstanceConfigurationError, match="unavailable"):
            self._checkout_copy(
                env_client, project_manifest, fake_python, "feat/copy-offline", instance
            )
        self._assert_auxiliary_cleanup(instance)

        # Endpoint availability is also a COPY precondition, not a failed
        # partially-created environment.
        from odoo_instance_sdk.internal.paths import get_catalog_path

        assert not get_catalog_path().exists()
        assert env_client.environments.list(project=project_manifest) == []

    def test_copy_backup_failure_rolls_back_artifacts(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        instance = _copy_instance(env_client)
        instance.databases.backup.side_effect = OSError("backup failed")

        with pytest.raises(OSError, match="backup failed"):
            self._checkout_copy(
                env_client, project_manifest, fake_python, "feat/copy-backup-fail", instance
            )
        self._assert_auxiliary_cleanup(instance)

        env = env_client.environments.list(project=project_manifest)[0]
        assert env.state is EnvironmentState.FAILED
        assert not Path(env.worktree_path).exists()
        assert not Path(env.generated_config_path).exists()

    def test_copy_restore_failure_preserves_evidence_for_manual_reconciliation(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        instance = _copy_instance(env_client)
        _record_backup(env_client, instance.databases.backup.return_value)
        instance.databases._restore_after_verified_absence.side_effect = OSError("restore failed")
        instance.databases.exists.return_value = False

        with pytest.raises(OSError, match="restore failed"):
            self._checkout_copy(
                env_client, project_manifest, fake_python, "feat/copy-restore-fail", instance
            )
        self._assert_auxiliary_cleanup(instance)

        env = env_client.environments.list(project=project_manifest)[0]
        assert env.state is EnvironmentState.CLEANUP_FAILED
        assert Path(env.worktree_path).exists()
        assert Path(env.generated_config_path).exists()
        backup_row = env_client.get_catalog().get_by_id(
            str(instance.databases.backup.return_value.id)
        )
        assert backup_row is not None and backup_row["state"] == "available"

    def test_copy_base_exception_cleans_owned_runtime_and_preserves_primary_error(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        instance = _copy_instance(env_client)
        instance.databases.backup.side_effect = KeyboardInterrupt("cancelled")
        instance._client.unregister_process.side_effect = OSError("cleanup failed")

        with pytest.raises(KeyboardInterrupt, match="cancelled") as raised:
            self._checkout_copy(
                env_client, project_manifest, fake_python, "feat/copy-cancelled", instance
            )

        self._assert_auxiliary_cleanup(instance)
        assert any("cleanup failed" in note for note in raised.value.__notes__)

    def test_real_database_restore_failure_after_before_probe_preserves_evidence(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from odoo_instance_sdk.resources.instance import InstanceFactory

        backup = Backup(
            id=uuid.uuid4(),
            source_base_url="http://127.0.0.1:8069",
            database_name="comerta",
            format=BackupFormat.ZIP,
            filestore_requested=True,
            path=str(project_manifest / "real-restore-failure.zip"),
            filename="comerta.zip",
            size_bytes=1,
            sha256="a" * 64,
            downloaded_at=FIXED_NOW,
        )
        Path(backup.path).write_bytes(b"backup")
        instance = env_client.instance("http://localhost:8069", master_password="admin")
        object.__setattr__(
            instance,
            "config",
            InstanceConfig(
                base_url="http://localhost:8069",
                master_password="admin",
                db_host="localhost",
                db_port=5432,
                db_user="odoo",
            ),
        )
        database_resource_type = type(instance.databases)
        monkeypatch.setattr(
            database_resource_type,
            "list",
            MagicMock(return_value=(Database(name="comerta", backup=NoBackup()),)),
        )
        monkeypatch.setattr(database_resource_type, "names", MagicMock(return_value=("comerta",)))
        monkeypatch.setattr(database_resource_type, "backup", MagicMock(return_value=backup))
        drop = MagicMock()
        monkeypatch.setattr(database_resource_type, "drop", drop)
        _record_backup(env_client, backup)
        InstanceFactory.from_config = MagicMock(return_value=instance)  # type: ignore[method-assign]

        http_cm = MagicMock()
        http_cm.__enter__.return_value.post.side_effect = OSError("restore transport failed")
        with (
            patch(
                "odoo_instance_sdk.internal.transport.factory.open_odoo_http_client",
                return_value=http_cm,
            ),
            pytest.raises(OSError, match="restore transport failed"),
        ):
            env_client.environments.checkout(
                project_manifest,
                "feat/real-copy-restore-failure",
                options=EnvironmentCheckoutOptions(
                    python=str(fake_python),
                    db_mode=EnvironmentDatabaseMode.COPY,
                    target_database="copy_target",
                    source_database="comerta",
                ),
            )

        env = env_client.environments.list(project=project_manifest)[0]
        journal = env_client.get_catalog().get_copy_journal(str(env.id))
        backup_row = env_client.get_catalog().get_by_id(str(backup.id))
        assert env.state is EnvironmentState.CLEANUP_FAILED
        assert Path(env.worktree_path).exists()
        assert Path(env.generated_config_path).exists()
        assert journal is not None and journal["stage"] == "restore_pending"
        assert backup_row is not None and backup_row["state"] == "available"
        drop.assert_not_called()

    def test_restore_side_effect_then_exception_preserves_target_for_manual_reconciliation(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        instance = _copy_instance(env_client)
        _record_backup(env_client, instance.databases.backup.return_value)
        exists = {"target": False}

        def restore_then_raise(*_args: object, **_kwargs: object) -> None:
            exists["target"] = True
            raise OSError("restore transport failed")

        instance.databases._restore_after_verified_absence.side_effect = restore_then_raise
        instance.databases.exists.side_effect = lambda _target: exists["target"]
        instance.databases.drop.side_effect = lambda _target: exists.__setitem__("target", False)

        with pytest.raises(OSError, match="restore transport failed"):
            self._checkout_copy(
                env_client, project_manifest, fake_python, "feat/copy-uncertain", instance
            )

        instance.databases.drop.assert_not_called()
        assert exists["target"]
        env = env_client.environments.list(project=project_manifest)[0]
        assert env.state is EnvironmentState.CLEANUP_FAILED
        assert Path(env.generated_config_path).exists()

    def test_restore_postcheck_is_owned_by_database_resource(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        instance = _copy_instance(env_client)
        _record_backup(env_client, instance.databases.backup.return_value)
        self._checkout_copy(
            env_client, project_manifest, fake_python, "feat/copy-postcheck-error", instance
        )
        # Environment checkout does not duplicate DatabaseResource.restore's
        # canonical postcondition/audit logic.
        instance.databases.exists.assert_not_called()

    def test_restore_record_failure_preserves_target_for_manual_reconciliation(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        instance = _copy_instance(env_client, target_exists=True)
        _record_backup(env_client, instance.databases.backup.return_value)
        exists = {"target": True}
        instance.databases.exists.side_effect = lambda _target: exists["target"]
        instance.databases.drop.side_effect = lambda _target: exists.__setitem__("target", False)

        def restore_with_audit(*_args: object, **_kwargs: object) -> None:
            env_client.get_catalog().record_restore(
                "localhost", 5432, "copy_target", str(instance.databases.backup.return_value.id)
            )

        instance.databases._restore_after_verified_absence.side_effect = restore_with_audit
        monkeypatch.setattr(
            "odoo_instance_sdk.storage.backup_catalog.BackupCatalog.record_restore",
            lambda *_args: (_ for _ in ()).throw(OSError("catalog unavailable")),
        )

        with pytest.raises(OSError, match="catalog unavailable"):
            self._checkout_copy(
                env_client, project_manifest, fake_python, "feat/copy-record-error", instance
            )

        instance.databases.drop.assert_not_called()
        assert exists["target"]
        env = env_client.environments.list(project=project_manifest)[0]
        assert env.state is EnvironmentState.CLEANUP_FAILED
        assert Path(env.generated_config_path).exists()

    def test_copy_does_not_duplicate_database_restore_postcondition(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        instance = _copy_instance(env_client, target_exists=False)
        _record_backup(env_client, instance.databases.backup.return_value)
        instance.databases.exists.return_value = False

        self._checkout_copy(
            env_client, project_manifest, fake_python, "feat/copy-postcondition", instance
        )
        instance.databases.exists.assert_not_called()

    def test_copy_verifies_target_attachment_files_after_restore(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from odoo_instance_sdk.internal.proc import RunContext

        instance = _copy_instance(env_client)
        _record_backup(env_client, instance.databases.backup.return_value)
        consumed: list[str] = []
        original_process = RunContext.process_prepared

        def process(context: RunContext[object], requested: PreparedStep) -> object:
            step_id = requested.step_id
            if (
                step_id.startswith("database.restore.exists-")
                or step_id == "database.restore.attachments"
            ):
                consumed.append(step_id)
            return original_process(context, requested)

        monkeypatch.setattr(RunContext, "process_prepared", process)
        self._checkout_copy(
            env_client, project_manifest, fake_python, "feat/copy-probes-run", instance
        )

        assert consumed == [
            "database.restore.exists-before",
            "database.restore.exists-after",
            "database.restore.attachments",
        ]
        instance.databases._restore_after_verified_absence.assert_called_once_with(
            instance.databases.backup.return_value,
            "copy_target",
            copy=True,
            neutralize_database=True,
        )
        env = env_client.environments.list(project=project_manifest)[0]
        assert env.state is EnvironmentState.READY

    def test_copy_public_checkout_accepts_empty_attachment_query(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        instance = _copy_instance(env_client)
        _record_backup(env_client, instance.databases.backup.return_value)
        monkeypatch.setenv("ODCLI_TEST_PSQL_ATTACHMENT_ROW", "")

        self._checkout_copy(
            env_client,
            project_manifest,
            fake_python,
            "feat/copy-verified-attachments",
            instance,
        )

        env = env_client.environments.list(project=project_manifest)[0]
        assert env.state is EnvironmentState.READY
        instance.databases._restore_after_verified_absence.assert_called_once_with(
            instance.databases.backup.return_value,
            "copy_target",
            copy=True,
            neutralize_database=True,
        )

    def test_copy_public_checkout_accepts_contained_regular_attachment_file(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        instance = _copy_instance(env_client)
        _record_backup(env_client, instance.databases.backup.return_value)
        monkeypatch.setenv("ODCLI_TEST_PSQL_ATTACHMENT_ROW", "6173736574")
        data_dir = project_manifest / ".odcli" / "filestore"
        monkeypatch.setattr(
            "odoo_instance_sdk.resources.environment.checkout._resolve_checkout_data_dir",
            lambda *_args: data_dir,
        )
        target_file = data_dir / "filestore" / "copy_target" / "asset"
        target_file.parent.mkdir(parents=True)
        target_file.write_bytes(b"restored")

        self._checkout_copy(
            env_client,
            project_manifest,
            fake_python,
            "feat/copy-verified-attachments",
            instance,
        )

        env = env_client.environments.list(project=project_manifest)[0]
        assert env.state is EnvironmentState.READY
        assert target_file.read_bytes() == b"restored"
        instance.databases._restore_after_verified_absence.assert_called_once_with(
            instance.databases.backup.return_value,
            "copy_target",
            copy=True,
            neutralize_database=True,
        )

    def test_copy_public_checkout_rejects_data_dir_symlink_swapped_after_planning(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        from odoo_instance_sdk.resources.environment.checkout_filestore import (
            verify_copy_filestore as verify,
        )

        instance = _copy_instance(env_client)
        _record_backup(env_client, instance.databases.backup.return_value)
        monkeypatch.setenv("ODCLI_TEST_PSQL_ATTACHMENT_ROW", "6173736574")
        data_dir = project_manifest / ".odcli" / "copy-data-dir-swap"
        monkeypatch.setattr(
            "odoo_instance_sdk.resources.environment.checkout._resolve_checkout_data_dir",
            lambda *_args: data_dir,
        )
        outside = tmp_path / "outside-data-dir"
        target = outside / "filestore" / "copy_target"
        target.mkdir(parents=True)
        sentinel = target / "asset"
        sentinel.write_bytes(b"external")

        def swap_data_dir_and_verify(
            result: Any, captured: Path | None, target_db: str
        ) -> tuple[str, ...]:
            assert captured == data_dir
            data_dir.parent.mkdir(parents=True, exist_ok=True)
            data_dir.symlink_to(outside, target_is_directory=True)
            return verify(result, captured, target_db)

        monkeypatch.setattr(
            "odoo_instance_sdk.resources.environment.settings.verify_copy_filestore",
            swap_data_dir_and_verify,
        )

        refusal: InstanceConfigurationError | None = None
        try:
            self._checkout_copy(
                env_client,
                project_manifest,
                fake_python,
                "feat/copy-data-dir-symlink-swap",
                instance,
            )
        except InstanceConfigurationError as exc:
            refusal = exc

        environments = env_client.environments.list(project=project_manifest)
        assert refusal is not None, (
            "public COPY accepted the external data_dir symlink after planning; "
            f"resulting states={[env.state.value for env in environments]}"
        )
        assert "filestore root" in str(refusal) and "unsafe" in str(refusal)
        assert environments and all(env.state is not EnvironmentState.READY for env in environments)
        assert sentinel.read_bytes() == b"external"
        instance.databases._restore_after_verified_absence.assert_called_once_with(
            instance.databases.backup.return_value,
            "copy_target",
            copy=True,
            neutralize_database=True,
        )
        instance.databases.drop.assert_not_called()

    @pytest.mark.parametrize(
        "make_root_symlink",
        (_make_public_filestore_root_symlink, _make_public_database_root_symlink),
        ids=("filestore-root", "target-database-root"),
    )
    def test_copy_public_checkout_rejects_symlinked_filestore_root_before_ready(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
        make_root_symlink: Callable[[Path, str], None],
    ) -> None:
        from odoo_instance_sdk.resources.environment.checkout_filestore import (
            verify_copy_filestore as verify,
        )

        instance = _copy_instance(env_client)
        _record_backup(env_client, instance.databases.backup.return_value)
        monkeypatch.setenv("ODCLI_TEST_PSQL_ATTACHMENT_ROW", "6173736574")
        sandbox_data_dir = project_manifest / ".odcli" / "copy-symlink-data"
        monkeypatch.setattr(
            "odoo_instance_sdk.resources.environment.checkout._resolve_checkout_data_dir",
            lambda *_args: sandbox_data_dir,
        )
        original_verify = verify

        def create_internal_symlink_and_verify(
            context: Any, data_dir: Path | None, target_db: str
        ) -> None:
            assert data_dir is not None
            make_root_symlink(data_dir, target_db)
            original_verify(context, data_dir, target_db)

        monkeypatch.setattr(
            "odoo_instance_sdk.resources.environment.settings.verify_copy_filestore",
            create_internal_symlink_and_verify,
        )

        with pytest.raises(InstanceConfigurationError, match=r"filestore root.*unsafe"):
            self._checkout_copy(
                env_client,
                project_manifest,
                fake_python,
                "feat/copy-symlink-root-refused",
                instance,
            )

        env = env_client.environments.list(project=project_manifest)[0]
        assert env.state is not EnvironmentState.READY

    def test_copy_rejects_failed_restore_probe_before_restore(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        instance = _copy_instance(env_client)
        _record_backup(env_client, instance.databases.backup.return_value)
        monkeypatch.setenv("ODCLI_TEST_PSQL_FAILURE", "1")

        with pytest.raises(InstanceConfigurationError, match="existence probe failed"):
            self._checkout_copy(
                env_client, project_manifest, fake_python, "feat/copy-probe-fail", instance
            )

        instance.databases._restore_after_verified_absence.assert_not_called()
        instance.databases.drop.assert_not_called()
        env = env_client.environments.list(project=project_manifest)[0]
        journal = env_client.get_catalog().get_copy_journal(str(env.id))
        assert journal is not None and journal["stage"] == "backed_up"

    def test_copy_existing_before_probe_never_becomes_restore_owned(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        instance = _copy_instance(env_client)
        _record_backup(env_client, instance.databases.backup.return_value)
        monkeypatch.setenv("ODCLI_TEST_PSQL_EXISTS_BEFORE", "1")

        with pytest.raises(DatabaseAlreadyExistsError, match="already exists"):
            self._checkout_copy(
                env_client, project_manifest, fake_python, "feat/copy-probe-existing", instance
            )

        instance.databases._restore_after_verified_absence.assert_not_called()
        instance.databases.drop.assert_not_called()
        env = env_client.environments.list(project=project_manifest)[0]
        journal = env_client.get_catalog().get_copy_journal(str(env.id))
        assert journal is not None and journal["stage"] == "backed_up"


class TestCheckoutDryRun:
    def test_copy_checkout_rejects_explicit_source_http_port_before_provisioning(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        with pytest.raises(EnvironmentConflictError) as raised:
            env_client.environments.checkout_command(
                project_manifest,
                "feat/copy-source-port-conflict",
                options=EnvironmentCheckoutOptions(
                    python=str(fake_python),
                    db_mode=EnvironmentDatabaseMode.COPY,
                    source_database="comerta",
                    target_database="comerta_copy",
                    http_port=8069,
                ),
            )

        assert raised.value.code == "port_in_use"
        assert raised.value.details["port"] == 8069
        assert env_client.environments.list(project=project_manifest) == []

    def test_checkout_command_captures_secret_free_snapshot(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        command = env_client.environments.checkout_command(
            project_manifest,
            "feat/command",
            options=EnvironmentCheckoutOptions(python=str(fake_python), source_database="comerta"),
        )

        assert isinstance(command, Command)
        assert command.commands
        assert any(step.argv[:2] == ("git", "-C") for step in command.commands)
        for observation in command.plan.observations:
            assert isinstance(observation, dict)
            assert observation["read_only"] is True
            assert observation["executed_during_planning"] is True
        assert not any(token in repr(command).lower() for token in ("admin_passwd", "password"))
        assert not (project_manifest / ".odcli-refresh").exists()

    def test_checkout_command_public_steps_match_private_execution_steps(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        from odoo_instance_sdk import execution as execution_module
        from odoo_instance_sdk.internal.proc import PreparedCommand

        command = env_client.environments.checkout_command(
            project_manifest,
            "feat/step-parity",
            options=EnvironmentCheckoutOptions(
                python=str(fake_python), source_database="comerta", create_venv=True
            ),
        )
        prepared = cast("PreparedCommand[object]", execution_module._COMMANDS[id(command)])

        assert tuple(step.step_id for step in command.plan.steps) == tuple(
            step.step_id for step in prepared.steps
        )
        assert tuple(step.step_id for step in command.plan.steps) == (
            "checkout.validate.git.toplevel",
            "checkout.validate.git.common-dir",
            "checkout.validate.git.base",
            "checkout.catalog",
            "checkout.worktree",
            "checkout.generated_config",
            "checkout.venv",
            "checkout.runtime.preflight",
            "checkout.database",
            "checkout.cleanup.worktree",
            "checkout.cleanup",
        )
        prepared_worktree = next(
            step for step in prepared.steps if step.step_id == "checkout.worktree"
        )
        assert isinstance(prepared_worktree, PreparedStep)
        assert prepared_worktree.timeout == _CHECKOUT_WORKTREE_TIMEOUT == 300.0

    def test_copy_dry_run_keeps_plan_parity_and_starts_before_catalog(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        from odoo_instance_sdk import execution as execution_module
        from odoo_instance_sdk.internal.proc import PreparedCommand

        command = env_client.environments.checkout_command(
            project_manifest,
            "feat/copy-plan-parity",
            options=EnvironmentCheckoutOptions(
                python=str(fake_python),
                db_mode=EnvironmentDatabaseMode.COPY,
                source_database="comerta",
                target_database="comerta_copy",
            ),
        )
        prepared = cast("PreparedCommand[object]", execution_module._COMMANDS[id(command)])
        public_ids = tuple(step.step_id for step in command.plan.steps)
        private_ids = tuple(step.step_id for step in prepared.steps)

        assert public_ids == private_ids
        start_index = public_ids.index("database.restore.auxiliary.start")
        assert public_ids[start_index - 2 : start_index + 3] == (
            "database.restore.auxiliary.probe",
            "database.restore.auxiliary.port",
            "database.restore.auxiliary.start",
            "database.restore.auxiliary.ready",
            "checkout.catalog",
        )
        database_index = public_ids.index("checkout.database")
        assert public_ids[database_index - 2 : database_index + 1] == (
            "database.restore.auxiliary.backup-revalidate",
            "database.restore.auxiliary.restore-revalidate",
            "checkout.database",
        )
        assert public_ids[-1] == "database.restore.auxiliary.cleanup"
        assert env_client.environments.list() == []


class TestOwnedRuntimePreflight:
    @staticmethod
    def _result(
        step_id: str,
        *,
        returncode: int = 0,
        stdout: str = "",
        stderr: str = "",
    ) -> ProcessResult:
        return ProcessResult(
            argv=(step_id,),
            returncode=returncode,
            stdout=stdout,
            stderr=stderr,
            duration=0.0,
            cwd=None,
            environment=(),
        )

    def _run_owned_checkout(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        *,
        branch: str,
        executor: RecordingExecutor,
    ) -> DevelopmentEnvironment:
        resource = env_client.environments
        options = EnvironmentCheckoutOptions(
            python="3.12",
            create_venv=True,
            db_mode=EnvironmentDatabaseMode.SHARED,
            source_database="comerta",
        )
        snapshot = resource._build_checkout_snapshot(project_manifest, branch, options=options)
        executor.results.update(
            {
                "checkout.validate.git.toplevel": self._result(
                    "checkout.validate.git.toplevel", stdout=str(snapshot.private.repo_root)
                ),
                "checkout.validate.git.common-dir": self._result(
                    "checkout.validate.git.common-dir", stdout=snapshot.private.git_common_dir
                ),
                "checkout.validate.git.base": self._result(
                    "checkout.validate.git.base", stdout=snapshot.private.base_revision
                ),
            }
        )
        return resource._command_from_snapshot(snapshot, executor=executor).run()

    def test_owned_checkout_runs_one_immutable_help_preflight_before_ready(
        self,
        env_client: OdooClient,
        project_manifest: Path,
    ) -> None:
        executor = RecordingExecutor()

        env = self._run_owned_checkout(
            env_client,
            project_manifest,
            branch="feat/owned-preflight",
            executor=executor,
        )

        preflight = next(
            step for step in executor.executed if step.step_id == "checkout.runtime.preflight"
        )
        assert preflight.argv[0].endswith("/venv/bin/python")
        assert preflight.argv[1].endswith("/odoo-bin")
        assert tuple(step.step_id for step in executor.executed) == (
            "checkout.validate.git.toplevel",
            "checkout.validate.git.common-dir",
            "checkout.validate.git.base",
            "checkout.worktree",
            "checkout.venv",
            "checkout.runtime.preflight",
        )
        assert preflight.argv[-1] == "--help"
        assert preflight.timeout == 30.0
        assert preflight.read_only is True
        assert env.state is EnvironmentState.READY

    def test_shared_checkout_does_not_add_or_execute_preflight(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
    ) -> None:
        command = env_client.environments.checkout_command(
            project_manifest,
            "feat/shared-no-preflight",
            options=EnvironmentCheckoutOptions(
                python=str(fake_python),
                db_mode=EnvironmentDatabaseMode.SHARED,
                source_database="comerta",
            ),
        )
        assert "checkout.runtime.preflight" not in {step.step_id for step in command.plan.steps}

    @pytest.mark.parametrize(
        ("stderr", "expected"),
        [
            (
                "ImportError: cannot import odoo from /private/project; admin_passwd=secret",
                "ImportError: cannot import odoo from <path> <redacted>",
            ),
            ("odoo-bin --help failed", "odoo-bin --help failed"),
        ],
    )
    def test_preflight_nonzero_is_sanitized_and_rolls_back(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        stderr: str,
        expected: str,
    ) -> None:
        def result_for(step: object) -> ProcessResult:
            step_id = getattr(step, "step_id")
            if step_id == "checkout.validate.git.toplevel":
                return self._result(step_id, stdout=str(project_manifest))
            if step_id == "checkout.validate.git.common-dir":
                return self._result(step_id, stdout=str(project_manifest / ".git"))
            if step_id == "checkout.validate.git.base":
                base = subprocess.check_output(
                    ["git", "-C", str(project_manifest), "rev-parse", "HEAD"], text=True
                )
                return self._result(step_id, stdout=base)
            if step_id == "checkout.runtime.preflight":
                return self._result(step_id, returncode=1, stderr=stderr)
            return self._result(step_id)

        executor = RecordingExecutor(result_factory=result_for)
        with pytest.raises(InstanceConfigurationError, match=expected):
            self._run_owned_checkout(
                env_client,
                project_manifest,
                branch="feat/preflight-failure",
                executor=executor,
            )

        env = env_client.environments.list(project=project_manifest)[0]
        assert env.state is EnvironmentState.FAILED
        row = env_client.get_catalog().get_environment(str(env.id))
        assert row is not None
        assert row["applied_settings_json"] == LEGACY_UNKNOWN_APPLIED_SETTINGS_JSON
        assert expected in (row["last_error"] or "")
        assert "secret" not in (row["last_error"] or "")

    def test_preflight_timeout_uses_process_boundary_and_retains_cleanup(
        self,
        env_client: OdooClient,
        project_manifest: Path,
    ) -> None:
        resource = env_client.environments
        options = EnvironmentCheckoutOptions(
            python="3.12",
            create_venv=True,
            db_mode=EnvironmentDatabaseMode.SHARED,
            source_database="comerta",
        )
        snapshot = resource._build_checkout_snapshot(
            project_manifest, "feat/preflight-timeout", options=options
        )

        def result_for(step: PreparedProcess) -> ProcessResult:
            step_id = step.step_id
            if step_id == "checkout.validate.git.toplevel":
                return self._result(step_id, stdout=str(snapshot.private.repo_root))
            if step_id == "checkout.validate.git.common-dir":
                return self._result(step_id, stdout=snapshot.private.git_common_dir)
            if step_id == "checkout.validate.git.base":
                return self._result(step_id, stdout=snapshot.private.base_revision)
            if step_id == "checkout.worktree":
                snapshot.private.worktree.mkdir(parents=True, exist_ok=True)
            if step_id == "checkout.runtime.preflight":
                raise ProcessTimeoutError(
                    step.argv,
                    30.0,
                    duration=30.0,
                    stderr_tail="admin_passwd=secret /private/project",
                )
            if step_id == "checkout.cleanup.worktree":
                return self._result(step_id, returncode=1, stderr="cleanup failed")
            return self._result(step_id)

        with pytest.raises(ProcessTimeoutError, match=r"timeout after 30\.0s"):
            resource._command_from_snapshot(
                snapshot,
                executor=RecordingExecutor(result_factory=result_for),
            ).run()

        env = env_client.environments.list(project=project_manifest)[0]
        assert env.state is EnvironmentState.CLEANUP_FAILED
        row = env_client.get_catalog().get_environment(str(env.id))
        assert row is not None
        assert row["applied_settings_json"] == LEGACY_UNKNOWN_APPLIED_SETTINGS_JSON
        assert Path(env.worktree_path).is_dir()
        assert "secret" not in (row["last_error"] or "")

    def test_worktree_timeout_cleans_partial_worktree(
        self,
        env_client: OdooClient,
        project_manifest: Path,
    ) -> None:
        resource = env_client.environments
        snapshot = resource._build_checkout_snapshot(
            project_manifest,
            "feat/worktree-timeout",
            options=EnvironmentCheckoutOptions(
                python="3.12",
                create_venv=True,
                db_mode=EnvironmentDatabaseMode.SHARED,
                source_database="comerta",
            ),
        )

        def result_for(step: PreparedProcess) -> ProcessResult:
            step_id = step.step_id
            if step_id == "checkout.validate.git.toplevel":
                return self._result(step_id, stdout=str(snapshot.private.repo_root))
            if step_id == "checkout.validate.git.common-dir":
                return self._result(step_id, stdout=snapshot.private.git_common_dir)
            if step_id == "checkout.validate.git.base":
                return self._result(step_id, stdout=snapshot.private.base_revision)
            if step_id == "checkout.worktree":
                snapshot.private.worktree.mkdir(parents=True, exist_ok=True)
                assert isinstance(step, PreparedStep)
                assert step.timeout == _CHECKOUT_WORKTREE_TIMEOUT
                raise ProcessTimeoutError(
                    step.argv,
                    _CHECKOUT_WORKTREE_TIMEOUT,
                    duration=_CHECKOUT_WORKTREE_TIMEOUT,
                    stderr_tail="git worktree add timed out",
                )
            if step_id == "checkout.cleanup.worktree":
                snapshot.private.worktree.rmdir()
            return self._result(step_id)

        with pytest.raises(
            ProcessTimeoutError,
            match=rf"timeout after {_CHECKOUT_WORKTREE_TIMEOUT:.1f}s",
        ):
            resource._command_from_snapshot(
                snapshot,
                executor=RecordingExecutor(result_factory=result_for),
            ).run()

        env = env_client.environments.list(project=project_manifest)[0]
        assert env.state is EnvironmentState.FAILED
        assert not Path(env.worktree_path).exists()

    def test_copy_checkout_plans_authoritative_restore_probes(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from odoo_instance_sdk import execution as execution_module
        from odoo_instance_sdk.internal.pg import builder as pg_builder
        from odoo_instance_sdk.internal.proc import PreparedCommand

        monkeypatch.setattr(pg_builder, "resolve_psql_executable", lambda: None)
        command = env_client.environments.checkout_command(
            project_manifest,
            "feat/copy-probes",
            options=EnvironmentCheckoutOptions(
                python=str(fake_python),
                db_mode=EnvironmentDatabaseMode.COPY,
                source_database="comerta",
                target_database="comerta_copy",
            ),
        )
        prepared = cast("PreparedCommand[object]", execution_module._COMMANDS[id(command)])

        step_ids = tuple(step.step_id for step in prepared.steps)
        probe_index = step_ids.index("database.restore.exists-before")
        assert step_ids[probe_index : probe_index + 2] == (
            "database.restore.exists-before",
            "database.restore.exists-after",
        )

    def test_checkout_planning_failure_uses_typed_expression_error_branch(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import expression

        resource = env_client.environments
        errors: list[ConfigError] = []
        original_error = expression.Error

        def observe_error(error: ConfigError) -> object:
            errors.append(error)
            return original_error(error)

        def fail_audit(
            self: EnvironmentResource,
            project: ProjectConfig | Path,
            branch: str,
            options: EnvironmentCheckoutOptions,
        ) -> tuple[BackupProvenanceComparison, BackupFreshness, tuple[str, ...]]:
            raise ConfigError("invalid captured checkout inputs")

        monkeypatch.setattr(expression, "Error", observe_error)
        monkeypatch.setattr(type(resource), "_audit_checkout_plan", fail_audit)

        with pytest.raises(ConfigError, match="invalid captured"):
            resource.plan_checkout(
                project_manifest,
                "feat/invalid-plan",
                options=EnvironmentCheckoutOptions(
                    python=str(fake_python), source_database="comerta"
                ),
            )
        assert errors and errors[0].args == ("invalid captured checkout inputs",)

    def test_checkout_command_rejects_changed_base_before_catalog_mutation(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
    ) -> None:
        command = env_client.environments.checkout_command(
            project_manifest,
            "feat/stale-command",
            options=EnvironmentCheckoutOptions(python=str(fake_python), source_database="comerta"),
        )
        (project_manifest / "stale.txt").write_text("changed")
        subprocess.run(["git", "add", "stale.txt"], cwd=project_manifest, check=True)
        subprocess.run(["git", "commit", "-m", "stale command"], cwd=project_manifest, check=True)

        with pytest.raises(StalePlanError):
            command.run()
        assert env_client.environments.list(project=project_manifest) == []

    def test_checkout_command_rejects_changed_git_identity_before_catalog_mutation(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
    ) -> None:
        from odoo_instance_sdk.internal.proc import (
            ProcessResult,
            RecordingExecutor,
        )

        options = EnvironmentCheckoutOptions(python=str(fake_python), source_database="comerta")
        snapshot = env_client.environments._build_checkout_snapshot(
            project_manifest, "feat/stale-identity", options=options
        )

        def result_for(prepared: PreparedProcess) -> ProcessResult:
            prepared = cast("PreparedStep", prepared)
            return ProcessResult(
                argv=prepared.argv,
                returncode=0,
                stdout=str(project_manifest / "another-repository"),
                stderr="",
                duration=0.0,
                cwd=prepared.cwd,
                environment=prepared.environment,
            )

        with pytest.raises(StalePlanError, match="Git identity"):
            env_client.environments._command_from_snapshot(
                snapshot, executor=RecordingExecutor(result_factory=result_for)
            ).run()
        assert env_client.environments.list() == []

    def test_checkout_command_rejects_changed_target_path_before_catalog_mutation(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
    ) -> None:
        options = EnvironmentCheckoutOptions(python=str(fake_python), source_database="comerta")
        snapshot = env_client.environments._build_checkout_snapshot(
            project_manifest, "feat/stale-target", options=options
        )
        snapshot.private.worktree.mkdir(parents=True)

        with pytest.raises(StalePlanError, match="deterministic future path"):
            env_client.environments._command_from_snapshot(snapshot).run()
        assert env_client.environments.list(project=project_manifest) == []

    def test_checkout_command_rejects_changed_selected_port_before_mutation(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from odoo_instance_sdk.resources.environment import checkout_execution as environment_module

        options = EnvironmentCheckoutOptions(python=str(fake_python), source_database="comerta")
        snapshot = env_client.environments._build_checkout_snapshot(
            project_manifest, "feat/stale-port", options=options
        )

        def occupied_port(*_args: object, **_kwargs: object) -> int:
            raise EnvironmentConflictError("port_in_use", "port was claimed")

        monkeypatch.setattr(environment_module, "find_free_port", occupied_port)

        with pytest.raises(EnvironmentConflictError, match="Port"):
            env_client.environments._command_from_snapshot(snapshot).run()
        assert env_client.environments.list(project=project_manifest) == []

    def test_checkout_command_rejects_changed_database_identity_before_mutation(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        resource = env_client.environments
        options = EnvironmentCheckoutOptions(python=str(fake_python), source_database="comerta")
        snapshot = resource._build_checkout_snapshot(
            project_manifest, "feat/stale-database", options=options
        )
        original_resolve_dbs = type(resource)._resolve_dbs

        def changed_database(
            self: EnvironmentResource,
            options: EnvironmentCheckoutOptions,
            project: ProjectConfig,
            cfg: dict[str, str],
            db_mode: str,
            branch: str,
            repo_root: Path,
        ) -> tuple[str | None, str | None]:
            _source, target = original_resolve_dbs(
                self, options, project, cfg, db_mode, branch, repo_root
            )
            return "different-database", target

        monkeypatch.setattr(type(resource), "_resolve_dbs", changed_database)

        with pytest.raises(StalePlanError, match="resolved inputs"):
            resource._command_from_snapshot(snapshot).run()
        assert resource.list(project=project_manifest) == []

    def test_checkout_command_rejects_changed_provenance_before_mutation(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        resource = env_client.environments
        options = EnvironmentCheckoutOptions(python=str(fake_python), source_database="comerta")
        snapshot = resource._build_checkout_snapshot(
            project_manifest, "feat/stale-provenance", options=options
        )
        original_audit = type(resource)._audit_checkout_plan

        def changed_provenance(
            self: EnvironmentResource,
            project: ProjectConfig | Path,
            branch: str,
            options: EnvironmentCheckoutOptions,
            *,
            branch_step_id: str | None = None,
        ) -> tuple[BackupProvenanceComparison, BackupFreshness, tuple[str, ...]]:
            comparison, freshness, warnings = original_audit(
                self, project, branch, options, branch_step_id=branch_step_id
            )
            return (
                BackupProvenanceComparison(
                    status=BackupProvenanceStatus.MATCHED,
                    expected_base_ref=comparison.expected_base_ref,
                    recorded_branch="different-branch",
                ),
                freshness,
                warnings,
            )

        monkeypatch.setattr(type(resource), "_audit_checkout_plan", changed_provenance)

        with pytest.raises(StalePlanError, match="database or provenance"):
            resource._command_from_snapshot(snapshot).run()
        assert resource.list(project=project_manifest) == []

    def test_checkout_command_rejects_changed_deterministic_file_before_mutation(
        self,
        env_client: OdooClient,
        project_manifest: Path,
        fake_python: Path,
    ) -> None:
        options = EnvironmentCheckoutOptions(python=str(fake_python), source_database="comerta")
        snapshot = env_client.environments._build_checkout_snapshot(
            project_manifest, "feat/stale-file", options=options
        )
        lock = snapshot.private.dependency_lock
        lock.parent.mkdir(parents=True)
        lock.write_text("stale lock")

        with pytest.raises(StalePlanError, match="deterministic future path"):
            env_client.environments._command_from_snapshot(snapshot).run()
        assert env_client.environments.list(project=project_manifest) == []

    def test_dry_run_nothing_created(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        opts = EnvironmentCheckoutOptions(
            python=str(fake_python),
            db_mode=EnvironmentDatabaseMode.SHARED,
            source_database="comerta",
        )
        env = env_client.environments._plan_checkout(project_manifest, "feat/dry", options=opts)
        assert not env.worktree.exists()
        assert not env.generated_config.exists()


class TestWorktreeBranchRules:
    def test_existing_local_branch(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path, git_repo: Path
    ) -> None:
        subprocess.run(
            ["git", "branch", "feat/existing"], cwd=git_repo, check=True, capture_output=True
        )
        opts = EnvironmentCheckoutOptions(
            python=str(fake_python),
            db_mode=EnvironmentDatabaseMode.SHARED,
            source_database="comerta",
        )
        env = env_client.environments.checkout(project_manifest, "feat/existing", options=opts)
        assert env.state == EnvironmentState.READY

    def test_absent_branch_created_from_base(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path, git_repo: Path
    ) -> None:
        opts = EnvironmentCheckoutOptions(
            python=str(fake_python),
            db_mode=EnvironmentDatabaseMode.SHARED,
            source_database="comerta",
        )
        env = env_client.environments.checkout(project_manifest, "feat/absent", options=opts)
        assert env.state == EnvironmentState.READY
        result = subprocess.run(
            ["git", "-C", str(git_repo), "branch", "--list", "feat/absent"],
            capture_output=True,
            text=True,
            check=True,
        )
        assert "feat/absent" in result.stdout


class TestGetAndList:
    def test_loaded_project_config_is_accepted_for_list(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        env_client.environments.checkout(
            project_manifest,
            "feat/config-project",
            options=EnvironmentCheckoutOptions(python=str(fake_python), source_database="comerta"),
        )
        from odoo_instance_sdk.project import ProjectConfig

        assert len(env_client.environments.list(project=ProjectConfig.load(project_manifest))) == 1

    def test_get_by_id(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        opts = EnvironmentCheckoutOptions(python=str(fake_python), source_database="comerta")
        env = env_client.environments.checkout(project_manifest, "feat/get", options=opts)
        fetched = env_client.environments.get(str(env.id))
        assert fetched.id == env.id

    def test_get_not_found(self, env_client: OdooClient) -> None:
        with pytest.raises(EnvironmentNotFoundError):
            env_client.environments.get("nonexistent-id")

    def test_list_hides_removed(
        self, env_client: OdooClient, project_manifest: Path, fake_python: Path
    ) -> None:
        opts = EnvironmentCheckoutOptions(python=str(fake_python), source_database="comerta")
        env = env_client.environments.checkout(project_manifest, "feat/list1", options=opts)
        env_client.environments.remove(env)
        envs = env_client.environments.list(project=project_manifest)
        assert all(e.state != EnvironmentState.REMOVED for e in envs)
        envs_all = env_client.environments.list(project=project_manifest, include_removed=True)
        assert any(e.state == EnvironmentState.REMOVED for e in envs_all)
