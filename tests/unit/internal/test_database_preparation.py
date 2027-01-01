from __future__ import annotations  # noqa: I001 -- keep database preparation fixture aliases grouped; remove when Ruff supports grouped aliases.

import contextlib
import hashlib
import io
import os
import shutil
import subprocess
import uuid
import warnings
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from pathlib import Path
from types import SimpleNamespace, TracebackType
from typing import TYPE_CHECKING, cast
from unittest.mock import MagicMock

import pytest

from odoo_instance_sdk.exceptions import (
    BackupCorruptError,
    BackupUnknownFormatError,
    BackupUnsupportedFormatError,
    ConfigError,
    InstanceConfigurationError,
    LockConflictError,
    MasterPasswordRequiredError,
    OmittedStepError,
    UnplannedStepError,
    BackupUnsafeError,
)
from odoo_instance_sdk.execution import Command
from odoo_instance_sdk.internal.proc import PreparedStep, RecordingExecutor
from odoo_instance_sdk.models import (
    Backup,
    BackupBranchOrigin,
    BackupFormat,
    BackupFreshness,
    BackupProvenanceStatus,
    DatabasePreparationResult,
    DatabaseRefreshOptions,
    LocalArchiveRestoreSource,
    RestoreState,
    StartConfig,
)
from odoo_instance_sdk.project import (
    PostgresProjectConfig,
    ProjectConfig,
    RemoteSourceConfig,
    TestInstanceProjectConfig as ConfigTestInstance,
)

FIXED_NOW = datetime(2026, 12, 31, tzinfo=UTC)

if TYPE_CHECKING:
    from odoo_instance_sdk.resources.instance import OdooInstance


@pytest.fixture(autouse=True)
def _approved_test_instance_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ODCLI_TEST_INSTANCE_ORIGIN_PINS", "https://example.test:443")


def _project(tmp_path: Path, *, branch: str | None = "develop") -> ProjectConfig:
    return ProjectConfig(
        repository_root=tmp_path,
        test_instance=ConfigTestInstance(
            base_url="https://example.test",
            database="remote_test",
            git_branch=branch,
        ),
        default_source_database="source",
    )


def _backup(tmp_path: Path, *, downloaded_at: datetime) -> Backup:
    path = tmp_path / "backup.zip"
    path.write_bytes(b"backup")
    return Backup(
        id=uuid.uuid4(),
        source_base_url="https://example.test",
        database_name="remote_test",
        format=BackupFormat.ZIP,
        filestore_requested=True,
        path=str(path),
        filename=path.name,
        size_bytes=6,
        sha256="a" * 64,
        downloaded_at=downloaded_at,
        source_git_branch="develop",
    )


def test_runtime_binding_accepts_non_executable_odoo_bin(tmp_path: Path) -> None:
    from odoo_instance_sdk.internal.database_preparation import resolve_runtime_binding

    python = tmp_path / "python"
    python.write_text("#!/bin/sh\n")
    python.chmod(0o755)
    odoo_bin = tmp_path / "odoo-bin"
    odoo_bin.write_text("from odoo.cli import main\nmain()\n")
    project = ProjectConfig(repository_root=tmp_path, python=python, odoo_bin=odoo_bin)

    binding = resolve_runtime_binding(project, tmp_path)

    assert binding.odoo_bin == str(odoo_bin)


def test_preparation_command_captures_restore_process_manifest_before_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Restore planning exposes Git, compose, and psql children in one snapshot."""
    from odoo_instance_sdk.internal.database_preparation import DatabasePreparationCoordinator

    monkeypatch.setattr(
        "odoo_instance_sdk.internal.pg.builder.shutil.which",
        lambda _name: "/usr/bin/psql",
    )
    source = tmp_path / "odoo.conf"
    source.write_text(
        "[options]\n"
        "http_interface = 127.0.0.1\n"
        "http_port = 8069\n"
        "db_host = 127.0.0.1\n"
        "db_port = 5432\n"
        "db_user = odoo\n"
        "db_password = private\n"
    )
    project = ProjectConfig(
        repository_root=tmp_path,
        source_config=source,
        postgres=PostgresProjectConfig(
            mode="compose", image="postgres:16", port=55432, user="odoo"
        ),
        test_instance=ConfigTestInstance(base_url="https://example.test", database="remote"),
    )

    command = DatabasePreparationCoordinator(MagicMock()).prepare_command(
        project,
        options=DatabaseRefreshOptions(restore=True),
    )

    process_ids = tuple(step.step_id for step in command.plan.process_steps)
    assert process_ids[:2] == (
        "database.prepare.git.toplevel",
        "database.prepare.git.common-dir",
    )
    assert process_ids[2:10] == (
        "postgres.ensure.image.pull",
        "postgres.ensure.image.inspect",
        "postgres.ensure.status.ps",
        "postgres.ensure.status.health",
        "postgres.ensure.config",
        "postgres.ensure.up",
        "postgres.ensure.final.ps",
        "postgres.ensure.final.health",
    )
    assert process_ids[-3:] == (
        "database.restore.exists-reservation",
        "database.restore.exists-before",
        "database.restore.exists-after",
    )


def test_selected_native_dump_uses_pg_restore_process_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from odoo_instance_sdk.internal.backup_validation import DumpValidationResult
    from odoo_instance_sdk.internal.database_preparation import (
        build_selected_backup_restore_steps,
        capture_selected_backup_restore,
    )

    dump_path = tmp_path / "production.dump"
    dump_path.write_bytes(b"PGDMP\x01production-format")
    backup = Backup(
        id=uuid.uuid4(),
        source_base_url="https://example.test",
        database_name="remote_test",
        format=BackupFormat.DUMP,
        filestore_requested=False,
        path=str(dump_path),
        filename=dump_path.name,
        size_bytes=dump_path.stat().st_size,
        sha256=hashlib.sha256(dump_path.read_bytes()).hexdigest(),
        downloaded_at=FIXED_NOW,
    )
    monkeypatch.setattr(
        "odoo_instance_sdk.internal.backup_validation.validate_dump",
        lambda *_args, **_kwargs: DumpValidationResult(valid=True),
        raising=False,
    )
    monkeypatch.setattr(
        "odoo_instance_sdk.internal.dbprep.source.shutil.which",
        lambda name: "/usr/bin/pg_restore" if name == "pg_restore" else "/usr/bin/psql",
    )
    monkeypatch.setattr(
        "odoo_instance_sdk.internal.pg.builder.shutil.which",
        lambda name: "/usr/bin/pg_restore" if name == "pg_restore" else "/usr/bin/psql",
    )
    payload = capture_selected_backup_restore(backup)
    instance = SimpleNamespace(
        _postgres_cluster=SimpleNamespace(
            endpoint_host="127.0.0.1", endpoint_port=5432, _user="odoo"
        ),
        config=SimpleNamespace(db_user="odoo", db_password="secret", default_cwd=tmp_path),
    )

    create, validate, restore = build_selected_backup_restore_steps(
        cast("OdooInstance", instance),
        target_database="copy_target",
        dump_path=payload.dump_path,
        backup_format=payload.format,
    )

    assert create.step_id == "database.replace.restore.create"
    assert validate.step_id == "database.replace.restore.validate"
    assert restore.step_id == "database.replace.restore.pg-restore"
    assert restore.argv[0] == "/usr/bin/pg_restore"
    assert restore.argv[1:3] == ("--exit-on-error", "--single-transaction")


def test_selected_native_dump_uses_verified_snapshot_after_source_path_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal.backup_validation import DumpValidationResult
    from odoo_instance_sdk.internal.dbprep import source as database_preparation

    dump_path = tmp_path / "production.dump"
    replacement_path = tmp_path / "replacement.dump"
    original = b"PGDMP\x01verified-native"
    dump_path.write_bytes(original)
    replacement_path.write_bytes(b"PGDMP\x01substituted-native")
    backup = Backup(
        id=uuid.uuid4(),
        source_base_url="https://example.test",
        database_name="remote_test",
        format=BackupFormat.DUMP,
        filestore_requested=False,
        path=str(dump_path),
        filename=dump_path.name,
        size_bytes=len(original),
        sha256=hashlib.sha256(original).hexdigest(),
        downloaded_at=FIXED_NOW,
    )
    monkeypatch.setattr(
        "odoo_instance_sdk.internal.backup_validation.validate_dump",
        lambda *_args, **_kwargs: DumpValidationResult(valid=True),
        raising=False,
    )
    payload = database_preparation.capture_selected_backup_restore(backup)
    real_open = os.open
    swapped = False

    def open_source_once(path: str | os.PathLike[str], flags: int, *args: int) -> int:
        nonlocal swapped
        descriptor = real_open(path, flags, *args)
        if Path(path) == dump_path and not swapped:
            swapped = True
            dump_path.unlink()
            replacement_path.rename(dump_path)
        return descriptor

    monkeypatch.setattr(os, "open", open_source_once)
    database_preparation.materialize_selected_backup_dump(payload)

    assert payload.dump_path.read_bytes() == original


@pytest.mark.skipif(shutil.which("pg_restore") is None, reason="PostgreSQL client is required")
def test_native_pg_restore_rejects_odoo_plain_sql_fixture(tmp_path: Path) -> None:
    """The native archive transport must never be used for an Odoo SQL dump."""
    plain_sql = tmp_path / "dump.sql"
    plain_sql.write_text("CREATE TABLE replacement_probe (id integer);\n")

    result = subprocess.run(
        [str(shutil.which("pg_restore")), "--list", str(plain_sql)],
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )

    assert result.returncode != 0


@pytest.mark.skipif(shutil.which("psql") is None, reason="PostgreSQL client is required")
def test_selected_odoo_zip_executes_real_psql_plain_sql_transport(tmp_path: Path) -> None:
    """A supported Odoo ZIP selects real psql with bounded SQL-file input."""
    from odoo_instance_sdk.internal.database_preparation import (
        _preparation_process_steps,
        capture_selected_backup_restore,
        materialize_selected_backup_dump,
    )

    archive_path = tmp_path / "odoo.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("manifest.json", '{"db_name": "remote_test", "db_version": "19.0"}')
        archive.writestr("dump.sql", "CREATE TABLE replacement_probe (id integer);\n")
        archive.writestr("filestore/remote_test/marker", "fixture")
    backup = Backup(
        id=uuid.uuid4(),
        source_base_url="https://example.test",
        database_name="remote_test",
        format=BackupFormat.ZIP,
        filestore_requested=True,
        path=str(archive_path),
        filename=archive_path.name,
        size_bytes=archive_path.stat().st_size,
        sha256=hashlib.sha256(archive_path.read_bytes()).hexdigest(),
        downloaded_at=FIXED_NOW,
    )
    payload = capture_selected_backup_restore(backup)
    materialize_selected_backup_dump(payload)
    instance = SimpleNamespace(
        _postgres_cluster=SimpleNamespace(endpoint_host="127.0.0.1", endpoint_port=1, _user="odoo"),
        config=SimpleNamespace(db_user="odoo", db_password=None, default_cwd=tmp_path),
    )
    _, validate, restore = _preparation_process_steps(
        tmp_path,
        options=DatabaseRefreshOptions(restore=True),
        restore_inputs=("copy_target", payload.dump_path),
        selected_environment=MagicMock(repository_root=tmp_path),
        selected_instance=cast("OdooInstance", instance),
        selected_restore=payload,
    )

    assert validate.step_id == "database.replace.restore.validate"
    assert restore.step_id == "database.replace.restore.psql"
    restore = cast("PreparedStep", restore)
    assert restore.argv[0] == str(shutil.which("psql"))
    assert "ON_ERROR_STOP=1" in restore.argv
    assert restore.argv[-2:] == ("--file", str(payload.dump_path))
    result = subprocess.run(
        list(restore.argv),
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    assert result.returncode != 0


def test_selected_odoo_zip_rejects_manifest_database_mismatch(tmp_path: Path) -> None:
    from odoo_instance_sdk.internal.database_preparation import capture_selected_backup_restore

    archive_path = tmp_path / "incompatible.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("manifest.json", '{"db_name": "not-the-catalogue-database"}')
        archive.writestr("dump.sql", "\\connect not-the-catalogue-database\n")
        archive.writestr("filestore/not-the-catalogue-database/marker", "fixture")
    backup = Backup(
        id=uuid.uuid4(),
        source_base_url="https://example.test",
        database_name="remote_test",
        format=BackupFormat.ZIP,
        filestore_requested=True,
        path=str(archive_path),
        filename=archive_path.name,
        size_bytes=archive_path.stat().st_size,
        sha256=hashlib.sha256(archive_path.read_bytes()).hexdigest(),
        downloaded_at=FIXED_NOW,
    )

    with pytest.raises(ConfigError, match="database name does not match"):
        capture_selected_backup_restore(backup)


def test_validate_zip_rejects_duplicate_members(tmp_path: Path) -> None:
    from odoo_instance_sdk.internal import backup_validation

    archive_path = tmp_path / "duplicate.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("manifest.json", '{"db_name":"remote_test"}')
        archive.writestr("dump.sql", "select 1;\n")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            archive.writestr("dump.sql", "select 2;\n")

    duplicate = backup_validation.validate_zip(archive_path)
    assert not duplicate.valid
    assert any("Duplicate ZIP member" in error for error in duplicate.errors)


def test_validate_zip_counts_duplicate_central_directory_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal import backup_validation

    archive_path = tmp_path / "member-count.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("manifest.json", '{"db_name":"remote_test"}')
        archive.writestr("dump.sql", "select 1;\n")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            archive.writestr("dump.sql", "select 2;\n")
    monkeypatch.setattr(backup_validation, "_MAX_ZIP_ENTRIES", 2)

    result = backup_validation.validate_zip(archive_path)

    assert not result.valid
    assert "ZIP contains too many members" in result.errors
    assert not any("Duplicate ZIP member" in error for error in result.errors)


def test_validate_zip_bounds_policy_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal import backup_validation

    archive_path = tmp_path / "diagnostics.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("manifest.json", '{"db_name":"remote_test"}')
        archive.writestr("dump.sql", "select 1;\n")
        for index in range(40):
            archive.writestr(f"member-{index}", b"payload")
    monkeypatch.setattr(backup_validation, "_SUPPORTED_ZIP_COMPRESSION", set())

    result = backup_validation.validate_zip(archive_path)

    assert not result.valid
    assert len(result.errors) == backup_validation._MAX_ZIP_DIAGNOSTICS


def test_validate_zip_rejects_compression_ratio_independently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal import backup_validation

    archive_path = tmp_path / "compression-ratio.zip"
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", '{"db_name":"remote_test"}')
        archive.writestr("dump.sql", "select 1;\n")
        archive.writestr("filestore/remote_test/big.bin", b"\x00" * 4096)
    monkeypatch.setattr(backup_validation, "_MAX_ZIP_COMPRESSION_RATIO", 1)

    result = backup_validation.validate_zip(archive_path)

    assert not result.valid
    assert any("compression ratio is unsafe" in error for error in result.errors)
    assert result.error_code == backup_validation.BACKUP_UNSAFE


def test_validate_zip_dump_sql_high_ratio_is_not_unsafe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal import backup_validation

    dump = zipfile.ZipInfo("dump.sql")
    dump.file_size = 4096
    dump.compress_size = 1
    dump.compress_type = zipfile.ZIP_DEFLATED
    manifest = zipfile.ZipInfo("manifest.json")
    manifest.file_size = 42
    manifest.compress_size = 42
    manifest.compress_type = zipfile.ZIP_DEFLATED
    manifest_blob = b'{"db_name":"remote_test","version":"19.0","major_version":"19"}'

    class HighRatioZip:
        def __enter__(self) -> HighRatioZip:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def infolist(self) -> list[zipfile.ZipInfo]:
            return [manifest, dump]

        def open(self, name: str | zipfile.ZipInfo, *_args: object) -> io.BytesIO:
            resolved = name if isinstance(name, str) else name.filename
            if resolved == "manifest.json":
                return io.BytesIO(manifest_blob)
            return io.BytesIO(b"\x00" * dump.file_size)

    monkeypatch.setattr(zipfile, "is_zipfile", lambda _path: True)
    monkeypatch.setattr(zipfile, "ZipFile", lambda _path: HighRatioZip())
    monkeypatch.setattr(backup_validation, "_MAX_ZIP_COMPRESSION_RATIO", 1)

    result = backup_validation.validate_zip(tmp_path / "dump-high-ratio.zip")
    assert result.valid is True


def test_validate_zip_rejects_oversized_manifest_before_json_decode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal import backup_validation

    archive_path = tmp_path / "manifest-limit.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("manifest.json", '{"db_name":"' + ("x" * 128) + '"}')
        archive.writestr("dump.sql", "select 1;\n")
    monkeypatch.setattr(backup_validation, "_MAX_MANIFEST_BYTES", 32, raising=False)
    monkeypatch.setattr(
        zipfile.ZipFile,
        "read",
        lambda *_args, **_kwargs: pytest.fail("manifest must be streamed"),
    )

    result = backup_validation.validate_zip(archive_path)

    assert not result.valid
    assert any("manifest.json is too large" in error for error in result.errors)


@pytest.mark.parametrize("attribute", ["flag_bits", "compress_type"])
def test_validate_zip_rejects_encrypted_or_unsupported_members(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, attribute: str
) -> None:
    from copy import copy

    from odoo_instance_sdk.internal import backup_validation

    archive_path = tmp_path / "policy.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("manifest.json", '{"db_name":"remote_test"}')
        archive.writestr("dump.sql", "select 1;\n")

    original_infolist = zipfile.ZipFile.infolist

    def modified_infolist(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
        infos = [copy(info) for info in original_infolist(archive)]
        if attribute == "flag_bits":
            infos[-1].flag_bits |= 0x1
        else:
            infos[-1].compress_type = 99
        return infos

    monkeypatch.setattr(zipfile.ZipFile, "infolist", modified_infolist)
    result = backup_validation.validate_zip(archive_path)
    assert not result.valid
    expected = "Encrypted ZIP member" if attribute == "flag_bits" else "Unsupported ZIP compression"
    assert any(expected in error for error in result.errors)


def test_validate_zip_rejects_when_restore_disk_space_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from odoo_instance_sdk.internal import backup_validation

    archive_path = tmp_path / "space.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("manifest.json", '{"db_name":"remote_test"}')
        archive.writestr("dump.sql", "select 1;\n")
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda _path: SimpleNamespace(free=0),
    )
    result = backup_validation.validate_zip(archive_path)
    assert result.valid is False
    assert result.error_code == "backup_insufficient_disk"


def test_selected_dump_stream_counter_cleans_up_lying_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal.dbprep import source as database_preparation

    archive_path = tmp_path / "lying.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("manifest.json", '{"db_name":"remote_test"}')
        archive.writestr("dump.sql", "select 1;\n")
        archive.writestr("filestore/remote_test/marker", b"fixture")
    backup = Backup(
        id=uuid.uuid4(),
        source_base_url="https://example.test",
        database_name="remote_test",
        format=BackupFormat.ZIP,
        filestore_requested=True,
        path=str(archive_path),
        filename=archive_path.name,
        size_bytes=archive_path.stat().st_size,
        sha256=hashlib.sha256(archive_path.read_bytes()).hexdigest(),
        downloaded_at=FIXED_NOW,
    )
    payload = database_preparation.capture_selected_backup_restore(backup)
    real_open = database_preparation._open_verified_zip

    class LyingZip:
        def __enter__(self) -> LyingZip:
            self.archive = real_open(archive_path)
            self.archive.__enter__()
            return self

        def __exit__(
            self,
            exc_type: type[BaseException] | None,
            exc_value: BaseException | None,
            traceback: TracebackType | None,
        ) -> None:
            self.archive.__exit__(exc_type, exc_value, traceback)

        def open(self, _name: str) -> io.BytesIO:
            return io.BytesIO(b"select 1;\nextra bytes")

    monkeypatch.setattr(database_preparation, "_open_verified_zip", lambda _path: LyingZip())
    with pytest.raises(ConfigError, match=r"exceeds|size changed"):
        database_preparation.materialize_selected_backup_dump(payload)
    assert not payload.dump_path.exists()


def test_selected_filestore_stream_counter_removes_partial_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal.dbprep import source as database_preparation

    archive_path = tmp_path / "lying-filestore.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("manifest.json", '{"db_name":"remote_test"}')
        archive.writestr("dump.sql", "select 1;\n")
        archive.writestr("filestore/remote_test/marker", b"fixture")
    backup = Backup(
        id=uuid.uuid4(),
        source_base_url="https://example.test",
        database_name="remote_test",
        format=BackupFormat.ZIP,
        filestore_requested=True,
        path=str(archive_path),
        filename=archive_path.name,
        size_bytes=archive_path.stat().st_size,
        sha256=hashlib.sha256(archive_path.read_bytes()).hexdigest(),
        downloaded_at=FIXED_NOW,
    )
    payload = database_preparation.capture_selected_backup_restore(backup)
    real_open = database_preparation._open_verified_zip

    class LyingZip:
        def __enter__(self) -> LyingZip:
            self.archive = real_open(payload.verified_snapshot_path)
            self.archive.__enter__()
            return self

        def __exit__(
            self,
            exc_type: type[BaseException] | None,
            exc_value: BaseException | None,
            traceback: TracebackType | None,
        ) -> None:
            self.archive.__exit__(exc_type, exc_value, traceback)

        def namelist(self) -> list[str]:
            return self.archive.namelist()

        def getinfo(self, name: str) -> zipfile.ZipInfo:
            return self.archive.getinfo(name)

        def open(self, _info: zipfile.ZipInfo) -> io.BytesIO:
            return io.BytesIO(b"fixture plus unexpected bytes")

    monkeypatch.setattr(database_preparation, "_open_verified_zip", lambda _path: LyingZip())
    destination = tmp_path / "filestore"

    with pytest.raises(ConfigError, match=r"exceeds|size changed"):
        database_preparation.materialize_selected_backup_filestore(destination, payload)

    assert not destination.exists()


def test_selected_restore_consumes_verified_snapshot_after_source_path_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A path replacement after the final source open cannot alter restore bytes."""
    from odoo_instance_sdk.internal import database_preparation

    archive_path = tmp_path / "snapshot.zip"
    replacement_path = tmp_path / "replacement.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("manifest.json", '{"db_name":"remote_test"}')
        archive.writestr("dump.sql", "select 'original';\n")
        archive.writestr("filestore/remote_test/marker", b"original")
    with zipfile.ZipFile(replacement_path, "w") as archive:
        archive.writestr("manifest.json", '{"db_name":"remote_test"}')
        archive.writestr("dump.sql", "select 'substituted';\n")
        archive.writestr("filestore/remote_test/marker", b"substituted")
    backup = Backup(
        id=uuid.uuid4(),
        source_base_url="https://example.test",
        database_name="remote_test",
        format=BackupFormat.ZIP,
        filestore_requested=True,
        path=str(archive_path),
        filename=archive_path.name,
        size_bytes=archive_path.stat().st_size,
        sha256=hashlib.sha256(archive_path.read_bytes()).hexdigest(),
        downloaded_at=FIXED_NOW,
    )
    payload = database_preparation.capture_selected_backup_restore(backup)
    real_open = os.open
    swapped = False

    def open_source_once(path: str | os.PathLike[str], flags: int, *args: int) -> int:
        nonlocal swapped
        descriptor = real_open(path, flags, *args)
        if Path(path) == archive_path and not swapped:
            swapped = True
            archive_path.unlink()
            replacement_path.rename(archive_path)
        return descriptor

    monkeypatch.setattr(os, "open", open_source_once)
    database_preparation.materialize_selected_backup_dump(payload)
    filestore = tmp_path / "filestore"
    database_preparation.materialize_selected_backup_filestore(filestore, payload)

    assert payload.dump_path.read_text() == "select 'original';\n"
    assert (filestore / "marker").read_bytes() == b"original"


def test_local_archive_capture_is_read_only_and_cleanup_preserves_source(
    tmp_path: Path,
) -> None:
    from odoo_instance_sdk import LocalArchiveRestoreSource
    from odoo_instance_sdk.internal.database_preparation import (
        capture_local_archive_restore,
        cleanup_selected_backup_restore,
        materialize_selected_backup_dump,
    )

    archive_path = tmp_path / "backup with spaces.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("manifest.json", '{"db_name":"local_db"}')
        archive.writestr("dump.sql", "select 'local';\n")
        archive.writestr("filestore/local_db/marker", b"local")
    snapshot_dir = tmp_path / ".odcli"

    payload = capture_local_archive_restore(
        LocalArchiveRestoreSource(str(archive_path)),
        snapshot_directory=snapshot_dir,
    )

    assert payload.database_name == "local_db"
    assert payload.source_kind == "local_archive"
    assert payload.verified_sha256 == hashlib.sha256(archive_path.read_bytes()).hexdigest()
    assert not snapshot_dir.exists()

    materialize_selected_backup_dump(payload)
    assert payload.verified_snapshot_path.stat().st_mode & 0o777 == 0o600
    assert payload.dump_path.read_text() == "select 'local';\n"

    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "partial").write_bytes(b"partial")
    cleanup_selected_backup_restore(payload, staging_paths=(staging,))

    assert archive_path.exists()
    assert archive_path.read_bytes()
    assert not payload.verified_snapshot_path.exists()
    assert not payload.dump_path.exists()
    assert not staging.exists()
    assert str(archive_path) not in repr(payload)


def test_local_archive_refresh_plan_captures_target_and_honest_actions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal.database_preparation import DatabasePreparationCoordinator

    monkeypatch.setattr(
        "odoo_instance_sdk.internal.pg.builder.shutil.which",
        lambda _name: "/usr/bin/psql",
    )
    archive_path = _local_archive(tmp_path / "caller-owned.zip")
    source = tmp_path / "odoo.conf"
    source.write_text(
        "[options]\n"
        "http_interface = 127.0.0.1\n"
        "http_port = 8069\n"
        "db_host = 127.0.0.1\n"
        "db_port = 5432\n"
        "db_user = odoo\n"
        "db_password = private\n"
    )
    project = ProjectConfig(
        repository_root=tmp_path,
        source_config=source,
        postgres=PostgresProjectConfig(
            mode="compose", image="postgres:16", port=55432, user="odoo"
        ),
        default_source_database="old",
    )

    command = DatabasePreparationCoordinator(MagicMock()).refresh_database_command(
        project,
        options=DatabaseRefreshOptions(restore=True),
        restore_source=LocalArchiveRestoreSource(str(archive_path)),
    )

    step_ids = tuple(step.step_id for step in command.plan.steps)
    assert (
        step_ids.index("database.prepare.local-archive.validate")
        < step_ids.index("database.prepare.local-archive.snapshot")
        < step_ids.index("database.prepare.local-archive.cleanup")
    )
    assert "database.prepare.catalogue-backup" not in step_ids
    assert str(archive_path) not in repr(command.plan)
    plan_steps = {step.step_id: step for step in command.plan.steps}
    assert plan_steps["database.prepare.local-archive.validate"].read_only is True
    assert plan_steps["database.prepare.local-archive.snapshot"].mutating is True
    assert plan_steps["database.prepare.local-archive.cleanup"].mutating is True
    reservation = next(
        step for step in command.plan.steps if step.step_id == "database.restore.exists-reservation"
    )
    assert "local_db" in repr(reservation)
    assert not (tmp_path / ".odcli" / "restore").exists()


def test_verified_file_fails_closed_on_same_size_mutation_during_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal.dbprep import source as database_preparation

    archive_path = _local_archive(tmp_path / "mutated.zip")
    original = archive_path.read_bytes()
    original_stat = archive_path.stat()
    state = {"mutated": False}
    real_sha256 = hashlib.sha256

    def mutate_source_once() -> None:
        if state["mutated"]:
            return
        changed = bytearray(original)
        changed[0] ^= 1
        archive_path.write_bytes(changed)
        os.utime(
            archive_path,
            ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns + 1_000_000_000),
        )
        state["mutated"] = True

    class MutatingHash:
        def __init__(self) -> None:
            self._hash = real_sha256()

        def update(self, chunk: bytes) -> None:
            mutate_source_once()
            self._hash.update(chunk)

        def hexdigest(self) -> str:
            return self._hash.hexdigest()

    monkeypatch.setattr(database_preparation, "hashlib", hashlib, raising=False)
    monkeypatch.setattr(hashlib, "sha256", MutatingHash)

    with pytest.raises(ConfigError, match="changed during capture"):
        database_preparation._verified_file(archive_path)

    assert state["mutated"]
    assert archive_path.stat().st_size == len(original)


def test_local_archive_capture_rejects_symlink_without_writing_snapshot(
    tmp_path: Path,
) -> None:
    from odoo_instance_sdk import LocalArchiveRestoreSource
    from odoo_instance_sdk.internal.database_preparation import capture_local_archive_restore

    real_archive = tmp_path / "real.zip"
    real_archive.write_bytes(b"not a zip")
    symlink = tmp_path / "selected.zip"
    symlink.symlink_to(real_archive)
    snapshot_directory = tmp_path / ".odcli"

    with pytest.raises(ConfigError, match="regular file"):
        capture_local_archive_restore(
            LocalArchiveRestoreSource(str(symlink)),
            snapshot_directory=snapshot_directory,
        )

    assert not snapshot_directory.exists()


def test_local_archive_capture_rejects_non_regular_file(tmp_path: Path) -> None:
    from odoo_instance_sdk import LocalArchiveRestoreSource
    from odoo_instance_sdk.internal.database_preparation import capture_local_archive_restore

    archive_path = tmp_path / "directory.zip"
    archive_path.mkdir()

    with pytest.raises(ConfigError, match="regular file"):
        capture_local_archive_restore(
            LocalArchiveRestoreSource(str(archive_path)),
            snapshot_directory=tmp_path / ".odcli",
        )


def test_local_archive_capture_rejects_unreadable_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    from odoo_instance_sdk import LocalArchiveRestoreSource
    from odoo_instance_sdk.internal.database_preparation import capture_local_archive_restore

    archive_path = tmp_path / "unreadable.zip"
    archive_path.write_bytes(b"not readable")
    real_open = os.open

    def deny_archive(path: str | os.PathLike[str], flags: int, *args: int) -> int:
        if Path(path) == archive_path:
            raise PermissionError("permission denied")
        return real_open(path, flags, *args)

    monkeypatch.setattr(os, "open", deny_archive)

    with pytest.raises(ConfigError, match="unavailable"):
        capture_local_archive_restore(
            LocalArchiveRestoreSource(str(archive_path)),
            snapshot_directory=tmp_path / ".odcli",
        )


def test_local_archive_source_coercion_keeps_uuid_compatibility(tmp_path: Path) -> None:
    from odoo_instance_sdk import LocalArchiveRestoreSource
    from odoo_instance_sdk.internal.database_preparation import (
        _CatalogueRestoreSource,
        _LocalArchiveRestoreSource,
    )
    from odoo_instance_sdk.internal.dbprep.source_binding import _coerce_restore_source

    backup_id = uuid.uuid4()
    assert _coerce_restore_source(backup_id) == _CatalogueRestoreSource(backup_id)
    local = _coerce_restore_source(LocalArchiveRestoreSource(str(tmp_path / "backup.zip")))
    assert local == _LocalArchiveRestoreSource(tmp_path / "backup.zip")


def _local_archive(
    path: Path,
    *,
    manifest: str = '{"db_name":"local_db"}',
    member: str = "filestore/local_db/marker",
) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", manifest)
        archive.writestr("dump.sql", "select 'local';\n")
        archive.writestr(member, b"local")
    return path


def _missing_archive(_path: Path) -> None:
    return None


def _invalid_archive(path: Path) -> None:
    path.write_bytes(b"PK\x03\x04truncated")


def _incompatible_archive(path: Path) -> None:
    _local_archive(path, manifest='{"db_name":"bad/name"}')


def _unsafe_archive(path: Path) -> None:
    _local_archive(path, member="filestore/../escape")


@dataclass(frozen=True)
class _LocalFormatCase:
    id: str
    content: bytes
    expected: type[Exception]
    code: str


_LOCAL_FORMAT_REJECTIONS = (
    _LocalFormatCase(
        "postgres-custom",
        b"PGDMP\x01caller-owned",
        BackupUnsupportedFormatError,
        "backup_unsupported_format",
    ),
    _LocalFormatCase(
        "malformed-zip-central-directory",
        b"PK\x01\x02truncated",
        BackupCorruptError,
        "backup_corrupt",
    ),
    _LocalFormatCase(
        "unknown",
        b"unknown caller-owned bytes",
        BackupUnknownFormatError,
        "backup_unknown_format",
    ),
)


@pytest.mark.parametrize(
    ("prepare_archive", "expected"),
    [
        pytest.param(_missing_archive, ConfigError, id="missing"),
        pytest.param(_invalid_archive, BackupCorruptError, id="invalid"),
        pytest.param(_incompatible_archive, ConfigError, id="incompatible"),
        pytest.param(_unsafe_archive, BackupUnsafeError, id="unsafe"),
    ],
)
def test_local_archive_capture_rejects_invalid_sources(
    tmp_path: Path,
    prepare_archive: Callable[[Path], None],
    expected: type[Exception],
) -> None:
    from odoo_instance_sdk import LocalArchiveRestoreSource
    from odoo_instance_sdk.internal.database_preparation import capture_local_archive_restore

    archive_path = tmp_path / "selected.zip"
    prepare_archive(archive_path)

    with pytest.raises(expected) as failure:
        capture_local_archive_restore(
            LocalArchiveRestoreSource(str(archive_path)),
            snapshot_directory=tmp_path / ".odcli",
        )

    assert str(archive_path) not in str(failure.value)


def test_local_archive_capture_accepts_valid_zip_before_effects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from odoo_instance_sdk import LocalArchiveRestoreSource
    from odoo_instance_sdk.internal.database_preparation import capture_local_archive_restore

    archive_path = tmp_path / "caller-owned.bin"
    _local_archive(archive_path)
    original = archive_path.read_bytes()
    snapshot_directory = tmp_path / ".odcli" / "restore"
    from odoo_instance_sdk.internal import backup_validation

    monkeypatch.setattr(
        backup_validation,
        "validate_dump",
        lambda *_args, **_kwargs: pytest.fail("local dump probed"),
    )
    payload = capture_local_archive_restore(
        LocalArchiveRestoreSource(str(archive_path)),
        snapshot_directory=snapshot_directory,
    )

    assert payload.database_name == "local_db"
    assert archive_path.read_bytes() == original
    assert not snapshot_directory.exists()


@pytest.mark.parametrize(
    "case",
    [pytest.param(case, id=case.id) for case in _LOCAL_FORMAT_REJECTIONS],
)
def test_local_archive_capture_rejects_formats_before_effects(
    tmp_path: Path,
    case: _LocalFormatCase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from odoo_instance_sdk import LocalArchiveRestoreSource
    from odoo_instance_sdk.internal import backup_validation
    from odoo_instance_sdk.internal.database_preparation import capture_local_archive_restore

    archive_path = tmp_path / "caller-owned.bin"
    archive_path.write_bytes(case.content)
    original = archive_path.read_bytes()
    snapshot_directory = tmp_path / ".odcli" / "restore"
    monkeypatch.setattr(
        backup_validation,
        "validate_dump",
        lambda *_args, **_kwargs: pytest.fail("local dump probed"),
    )

    with pytest.raises(case.expected) as failure:
        capture_local_archive_restore(
            LocalArchiveRestoreSource(str(archive_path)),
            snapshot_directory=snapshot_directory,
        )

    assert getattr(failure.value, "code", None) == case.code
    assert str(archive_path) not in str(failure.value)
    assert original.decode("utf-8", "ignore") not in str(failure.value)
    assert archive_path.read_bytes() == original
    assert not snapshot_directory.exists()


def test_local_archive_capture_rejects_insufficient_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from odoo_instance_sdk import LocalArchiveRestoreSource
    from odoo_instance_sdk.exceptions import BackupInsufficientDiskError
    from odoo_instance_sdk.internal.database_preparation import capture_local_archive_restore

    archive_path = _local_archive(tmp_path / "space.zip")
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(free=0))

    with pytest.raises(BackupInsufficientDiskError):
        capture_local_archive_restore(
            LocalArchiveRestoreSource(str(archive_path)),
            snapshot_directory=tmp_path / ".odcli",
        )


def test_local_archive_capture_uses_configured_restore_data_dir_for_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from odoo_instance_sdk import LocalArchiveRestoreSource
    from odoo_instance_sdk.exceptions import BackupInsufficientDiskError
    from odoo_instance_sdk.internal.dbprep import materialize as preparation

    source_root = tmp_path / "source"
    source_root.mkdir()
    data_dir = source_root / "restore-data"
    data_dir.mkdir()
    (tmp_path / "restore-data").mkdir()
    source_config = source_root / "odoo.conf"
    source_config.write_text(
        "[options]\nhttp_interface = 127.0.0.1\nhttp_port = 8069\ndata_dir = restore-data\n"
    )
    archive_path = _local_archive(source_root / "caller-owned.zip")
    project = ProjectConfig(
        repository_root=tmp_path,
        source_config=source_config,
        default_source_database="old",
    )
    observed: list[Path] = []

    def disk_usage(path: Path) -> SimpleNamespace:
        resolved = path.resolve()
        observed.append(resolved)
        return SimpleNamespace(free=0 if resolved == data_dir.resolve() else 10**12)

    monkeypatch.setattr(shutil, "disk_usage", disk_usage)
    monkeypatch.chdir(tmp_path)

    with pytest.raises(BackupInsufficientDiskError):
        preparation._capture_selected_restore(
            project,
            LocalArchiveRestoreSource(str(archive_path)),
        )

    assert observed == [data_dir.resolve()]


def test_local_archive_restore_command_plans_missing_data_dir_without_creating_it(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from odoo_instance_sdk import LocalArchiveRestoreSource, OdooClient, OdooClientConfig

    source_root = git_repo
    data_dir = source_root / "restore" / "nested" / "data"
    source_config = source_root / "odoo.conf"
    source_config.write_text(
        "[options]\n"
        "http_interface = 127.0.0.1\n"
        "http_port = 8069\n"
        "db_host = 127.0.0.1\n"
        "db_port = 5432\n"
        "db_user = odoo\n"
        "db_password = private\n"
        "data_dir = restore/nested/data\n"
    )
    archive_path = _local_archive(source_root / "caller-owned.zip")
    project = ProjectConfig(
        repository_root=source_root,
        source_config=source_config,
        default_source_database="old",
    )

    def disk_usage(path: Path) -> SimpleNamespace:
        return SimpleNamespace(free=2 * 1024**3)

    monkeypatch.setattr(shutil, "disk_usage", disk_usage)
    monkeypatch.setattr(
        "odoo_instance_sdk.internal.pg.builder.shutil.which",
        lambda _name: "/usr/bin/psql",
    )
    executor = RecordingExecutor()
    client = OdooClient(config=OdooClientConfig(executable="odoo"))

    command = client.environments.refresh_database_command(
        project,
        options=DatabaseRefreshOptions(restore=True),
        restore_source=LocalArchiveRestoreSource(str(archive_path)),
        target_database="restored_target",
        executor=executor,
    )

    assert command.plan.fingerprint
    assert command.plan.steps
    with pytest.raises(AttributeError):
        setattr(command.plan, "steps", ())
    assert executor.executed == []
    assert not data_dir.exists()


def test_local_archive_changed_after_capture_fails_before_snapshot_use(tmp_path: Path) -> None:
    from odoo_instance_sdk import LocalArchiveRestoreSource
    from odoo_instance_sdk.internal.database_preparation import (
        capture_local_archive_restore,
        materialize_selected_backup_dump,
    )

    archive_path = _local_archive(tmp_path / "changed.zip")
    payload = capture_local_archive_restore(
        LocalArchiveRestoreSource(str(archive_path)),
        snapshot_directory=tmp_path / ".odcli",
    )
    archive_path.write_bytes(b"replacement")

    with pytest.raises(ConfigError, match="changed"):
        materialize_selected_backup_dump(payload)

    assert not payload.verified_snapshot_path.exists()


def test_local_archive_cleanup_runs_after_cancellation_without_hiding_primary_error(
    tmp_path: Path,
) -> None:
    from odoo_instance_sdk import LocalArchiveRestoreSource
    from odoo_instance_sdk.internal.database_preparation import (
        capture_local_archive_restore,
        cleanup_selected_backup_restore,
        materialize_selected_backup_dump,
    )

    archive_path = _local_archive(tmp_path / "cancelled.zip")
    payload = capture_local_archive_restore(
        LocalArchiveRestoreSource(str(archive_path)),
        snapshot_directory=tmp_path / ".odcli",
    )
    materialize_selected_backup_dump(payload)

    with pytest.raises(KeyboardInterrupt, match="primary"):
        try:
            raise KeyboardInterrupt("primary")
        finally:
            cleanup_selected_backup_restore(payload)

    assert archive_path.exists()
    assert not payload.verified_snapshot_path.exists()
    assert not payload.dump_path.exists()


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv is required")
def test_restore_uv_selector_is_not_resolved_while_planning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal.database_preparation import DatabasePreparationCoordinator

    source = tmp_path / "odoo.conf"
    source.write_text(
        "[options]\nhttp_interface = 127.0.0.1\nhttp_port = 8069\nadmin_passwd = local-secret\n"
    )
    odoo = tmp_path / "odoo-bin"
    odoo.write_text("#!/bin/sh\nexit 0\n")
    odoo.chmod(0o755)
    project = ProjectConfig(
        repository_root=tmp_path,
        python="3.12",
        odoo_bin=odoo,
        source_config=source,
        default_source_database="source",
        test_instance=ConfigTestInstance(base_url="https://example.test", database="remote"),
    )
    uv_resolution = MagicMock(side_effect=AssertionError("uv must run at execution time"))
    monkeypatch.setattr("odoo_instance_sdk.internal.server.run_command", uv_resolution)

    command = DatabasePreparationCoordinator(MagicMock()).refresh_database_command(
        project,
        options=DatabaseRefreshOptions(restore=True, reset_admin_password=True),
        admin_password="test-secret",
    )

    uv_resolution.assert_not_called()
    uv_path = shutil.which("uv")
    assert uv_path is not None
    shell_step = next(
        step for step in command.plan.process_steps if step.step_id == "instance.shell_script"
    )
    assert shell_step.argv[:8] == (
        str(Path(uv_path).absolute()),
        "run",
        "--no-project",
        "--python",
        "3.12",
        "--",
        "python",
        str(odoo),
    )


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv is required")
def test_restore_uv_selector_executes_the_captured_shell_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    command, executor, _project, _backup, _write = _production_restore_command(
        tmp_path,
        monkeypatch,
        python_value="3.12",
    )

    command.run()

    shell_step = next(
        step for step in command.plan.process_steps if step.step_id == "instance.shell_script"
    )
    from odoo_instance_sdk.internal.proc.redaction import project_process_step

    assert project_process_step(executor.executed[-1]) == shell_step
    assert executor.executed[-1].argv[:8] == shell_step.argv[:8]
    assert tuple(step.step_id for step in executor.executed) == tuple(
        step.step_id for step in command.plan.process_steps
    )


def test_preparation_command_runs_captured_git_steps_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real preparation command consumes the exact inspected process inputs."""
    from odoo_instance_sdk.internal.database_preparation import DatabasePreparationCoordinator
    from odoo_instance_sdk.internal.proc import PreparedProcess, ProcessResult, RecordingExecutor

    backup = _backup(tmp_path, downloaded_at=FIXED_NOW)
    remote = MagicMock()
    remote.databases.backup.return_value = backup
    client = MagicMock()
    client.instance.return_value = remote

    def result_for(prepared: PreparedProcess) -> ProcessResult:
        argv = prepared.argv
        return ProcessResult(
            argv=argv,
            returncode=0,
            stdout=str(tmp_path),
            stderr="",
            duration=0.0,
            cwd=None,
            environment=(),
        )

    executor = RecordingExecutor(result_factory=result_for)
    monkeypatch.setenv("ODCLI_TEST_MASTER_PASSWORD", "remote-secret")
    command = DatabasePreparationCoordinator(client).prepare_command(
        _project(tmp_path), executor=executor
    )

    result = command.run()

    assert result.backup == backup
    planned = command.plan.process_steps
    assert tuple(step.step_id for step in executor.executed) == tuple(
        step.step_id for step in planned
    )
    assert len(executor.executed) == len({step.step_id for step in executor.executed})


def _production_restore_command(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    odoo_returncode: int = 0,
    python_value: str | Path | None = None,
    remote_name: str | None = None,
    observed: dict[str, object] | None = None,
    restore_probe_results: tuple[str, str] | None = None,
    reset_admin_password: bool = True,
) -> tuple[
    Command[DatabasePreparationResult],
    RecordingExecutor,
    ProjectConfig,
    Backup,
    MagicMock,
]:
    """Build the public preparation command with real active adapters."""
    import shutil

    from odoo_instance_sdk.internal.database_preparation import (
        RestorePreflight,
        resolve_test_source,
    )
    from odoo_instance_sdk.internal.dbprep import materialize as preparation
    from odoo_instance_sdk.internal.proc import (
        PreparedProcess,
        PreparedStep,
        ProcessResult,
        RecordingExecutor,
        active_context,
    )
    from odoo_instance_sdk.resources.postgres import PostgresCluster

    real_which = shutil.which
    monkeypatch.setattr(
        "odoo_instance_sdk.internal.pg.builder.shutil.which",
        lambda name: "/usr/bin/psql" if name == "psql" else real_which(name),
    )
    source = tmp_path / "odoo.conf"
    source.write_text(
        "[options]\n"
        "http_interface = 127.0.0.1\n"
        "http_port = 8069\n"
        "db_name = source\n"
        "admin_passwd = local-secret\n"
        "db_host = 127.0.0.1\n"
        "db_port = 5432\n"
        "db_user = odoo\n"
        "db_password = db-secret\n"
    )
    python = tmp_path / "python"
    python.write_text("#!/bin/sh\n")
    python.chmod(0o755)
    odoo = tmp_path / "odoo-bin"
    odoo.write_text("#!/bin/sh\n")
    odoo.chmod(0o755)
    project = ProjectConfig(
        repository_root=tmp_path,
        python=python if python_value is None else python_value,
        odoo_bin=odoo,
        source_config=source,
        postgres=PostgresProjectConfig(
            mode="compose", image="postgres:16", port=55432, user="odoo"
        ),
        default_source_database="old",
        test_instance=(
            ConfigTestInstance(base_url="https://example.test", database="remote")
            if remote_name is None
            else None
        ),
        remote_instances=(
            RemoteSourceConfig(
                name=remote_name,
                base_url="https://staging.example",
                database="staging_db",
                git_branch="staging",
            ),
        )
        if remote_name is not None
        else (),
    )
    backup = _backup(tmp_path, downloaded_at=FIXED_NOW)
    if remote_name is not None:
        backup = Backup(
            id=backup.id,
            source_base_url="https://staging.example",
            database_name="staging_db",
            format=backup.format,
            filestore_requested=backup.filestore_requested,
            path=backup.path,
            filename=backup.filename,
            size_bytes=backup.size_bytes,
            sha256=backup.sha256,
            downloaded_at=backup.downloaded_at,
            source_git_branch="staging",
            source_name=remote_name,
        )
    remote = MagicMock()
    remote.databases.backup.return_value = backup
    client = MagicMock()
    client.instance.return_value = remote
    local = MagicMock()
    local.databases.restore.side_effect = _consume_restore_probes
    cluster = PostgresCluster._from_config(
        project,
        repository_root=tmp_path,
        compose_runner=None,
        project_id="<runtime>",
    )
    if observed is not None:
        observed.update(client=client, cluster=cluster, local=local, remote=remote)
    options = DatabaseRefreshOptions(
        restore=True, reset_admin_password=reset_admin_password, remote_name=remote_name
    )
    source_resolution = resolve_test_source(project, options)
    runtime = preparation.resolve_runtime_binding(project, tmp_path)

    @contextlib.contextmanager
    def fake_preflight(
        _client: object,
        _project: object,
        *,
        options: DatabaseRefreshOptions,
        wait_for_lock: bool = True,
        coalesce: bool = False,
        target_database: str | None = None,
        restore_source: object = None,
        remote_password: str | None = None,
        retry_expectation: object = None,
    ) -> Iterator[RestorePreflight]:
        del (
            _client,
            _project,
            wait_for_lock,
            coalesce,
            restore_source,
            remote_password,
            retry_expectation,
        )
        context = active_context()
        assert context is not None
        context.action("database.prepare.lock")
        context.process("database.prepare.git.toplevel")
        context.process("database.prepare.git.common-dir")
        for step in cluster._ensure_running_steps(60.0):
            if isinstance(step, PreparedStep):
                context.process(step.step_id)
        yield RestorePreflight(
            project=project,
            project_id="<runtime>",
            source=source_resolution,
            source_config=source,
            local_instance=local,
            runtime=runtime,
            postgres_cluster=cluster,
            target_database=target_database or "remote_refresh_test",
        )

    def result_for(prepared: PreparedProcess) -> ProcessResult:
        prepared = cast("PreparedStep", prepared)
        probe_output = ""
        if restore_probe_results is not None:
            probe_output = {
                "database.restore.exists-before": restore_probe_results[0],
                "database.restore.exists-after": restore_probe_results[1],
            }.get(prepared.step_id, "")
        return ProcessResult(
            argv=prepared.argv,
            returncode=odoo_returncode if prepared.step_id == "instance.shell_script" else 0,
            stdout=probe_output,
            stderr="odoo failed" if prepared.step_id == "instance.shell_script" else "",
            duration=0.0,
            cwd=prepared.cwd,
            environment=prepared.environment,
        )

    write = MagicMock()
    executor = RecordingExecutor(result_factory=result_for)
    monkeypatch.setattr(preparation, "_restore_preflight", fake_preflight)
    monkeypatch.setattr(ProjectConfig, "load", MagicMock(return_value=project))
    monkeypatch.setattr(preparation, "write_manifest", write, raising=False)
    monkeypatch.setenv(
        "ODCLI_TEST_MASTER_PASSWORD"
        if remote_name is None
        else "ODCLI_REMOTE_STAGING_MASTER_PASSWORD",
        "remote-secret",
    )
    command = preparation.DatabasePreparationCoordinator(client).prepare_command(
        project, options=options, executor=executor, admin_password="test-secret"
    )
    return command, executor, project, backup, write


def _consume_restore_probes(*_args: object, **_kwargs: object) -> MagicMock:
    from odoo_instance_sdk.internal.proc import active_context

    context = active_context()
    assert context is not None
    context.process("database.restore.exists-reservation")
    context.process("database.restore.exists-before")
    context.process("database.restore.exists-after")
    return MagicMock()


def test_production_restore_command_consumes_compose_psql_and_odoo_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    command, executor, _project_config, backup, write = _production_restore_command(
        tmp_path, monkeypatch
    )

    result = command.run()

    assert result.backup == backup
    planned = command.plan.process_steps
    assert tuple(step.step_id for step in executor.executed) == tuple(
        step.step_id for step in planned
    )
    from odoo_instance_sdk.internal.proc.redaction import project_process_step

    recorded_shell = project_process_step(executor.executed[-1])
    planned_shell = planned[-1]
    assert recorded_shell.input_preview == planned_shell.input_preview
    assert recorded_shell.cwd == planned_shell.cwd
    assert recorded_shell.environment_policy == planned_shell.environment_policy
    assert recorded_shell.environment_overrides == planned_shell.environment_overrides
    assert recorded_shell.timeout == planned_shell.timeout
    assert recorded_shell.mutating == planned_shell.mutating
    assert executor.executed[-1].wrapper_nonce is not None
    assert executor.executed[-1].wrapper_nonce.encode() in (executor.executed[-1].stdin or b"")
    assert len(executor.executed) == len({step.step_id for step in executor.executed})
    assert write.called


def test_named_production_restore_uses_named_secret_and_switches_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    observed: dict[str, object] = {}
    command, _executor, project, backup, write = _production_restore_command(
        tmp_path,
        monkeypatch,
        remote_name="staging",
        observed=observed,
    )

    result = command.run()

    client = cast("MagicMock", observed["client"])
    remote = cast("MagicMock", observed["remote"])
    client.instance.assert_called_once_with(
        "https://staging.example", master_password="remote-secret"
    )
    remote.databases.backup.assert_called_once_with(
        "staging_db",
        source_git_branch="staging",
        project_id="project_<runtime>",
        source_name="staging",
    )
    assert result.backup == backup
    assert result.default_switched is True
    assert result.effective_default == result.restored_database
    assert result.branch_origin is BackupBranchOrigin.CONFIGURED
    assert project.default_source_database == "old"
    assert write.called


def test_production_restore_reset_uses_python_selector_from_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    resolved_python = shutil.which("python3")
    if resolved_python is None:
        pytest.skip("python3 is required")

    command, executor, _project_config, _backup_value, _write = _production_restore_command(
        tmp_path,
        monkeypatch,
        python_value="python3",
    )

    command.run()

    assert executor.executed[-1].argv[0] == str(Path(resolved_python).absolute())


def test_production_restore_reset_failure_without_proof_does_not_claim_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    command, executor, project, backup, write = _production_restore_command(
        tmp_path, monkeypatch, odoo_returncode=1
    )

    with pytest.raises(Exception, match="Administrator password reset failed") as failure:
        command.run()

    assert getattr(failure.value, "failure_context").retained_backup_id == backup.id
    context = getattr(failure.value, "failure_context")
    assert context.database_confirmed is False
    assert context.retained_database is None
    assert project.default_source_database == "old"
    write.assert_not_called()
    assert tuple(step.step_id for step in executor.executed) == tuple(
        step.step_id for step in command.plan.process_steps
    )


def test_reset_failure_after_completed_restore_records_completion_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal.dbprep import materialize as preparation
    from odoo_instance_sdk.models import PostRestoreCheckpoint

    observed: dict[str, object] = {}
    command, _executor, project, _backup_value, write = _production_restore_command(
        tmp_path,
        monkeypatch,
        odoo_returncode=1,
        observed=observed,
        restore_probe_results=("false\n", "123\n"),
    )
    monkeypatch.setattr(
        type(observed["cluster"]),
        "_restore_provenance",
        lambda _cluster: ("cluster-id", None),
    )
    source_config = project.source_config
    assert source_config is not None
    source_config.write_text(source_config.read_text() + f"data_dir = {tmp_path / 'data'}\n")
    catalog = cast("MagicMock", observed["client"]).get_catalog.return_value
    catalog._latest_restore_binding.side_effect = lambda _host, _port, database_name: {
        "database_name": database_name,
        "state": RestoreState.COMPLETE.value,
        "post_restore_checkpoint": None,
        "cluster_id": "cluster-id",
        "data_directory": str(tmp_path / "data"),
        "backup_id": str(_backup_value.id),
        "source_kind": "catalogue",
        "source_sha256": None,
        "database_oid": 123,
        "sequence": 7,
    }
    catalog._retain_reset_pending_restore.return_value = True
    from odoo_instance_sdk.internal.dbprep import materialize_steps

    retention_outcomes: list[object] = []
    retain_reset_pending = cast(
        "Callable[..., object]", materialize_steps._retain_reset_pending_restore
    )

    def capture_retention_outcome(*args: object, **kwargs: object) -> object:
        outcome = retain_reset_pending(*args, **kwargs)
        retention_outcomes.append(outcome)
        return outcome

    monkeypatch.setattr(preparation, "_retain_reset_pending_restore", capture_retention_outcome)

    with pytest.raises(Exception, match="Administrator password reset failed") as failure:
        command.run()

    assert getattr(failure.value, "restore_stage_id", None) == "admin_reset"
    context = getattr(failure.value, "failure_context")
    assert context.database_confirmed is True, retention_outcomes
    assert context.post_restore_checkpoint is PostRestoreCheckpoint.RESET_PENDING
    catalog._retain_reset_pending_restore.assert_called_once()
    assert catalog._retain_reset_pending_restore.call_args.kwargs["expected_sequence"] == 7
    assert catalog._retain_reset_pending_restore.call_args.kwargs["database_oid"] == 123
    assert catalog.record_restore.call_count == 0
    assert len(retention_outcomes) == 1
    assert getattr(retention_outcomes[0], "retained") is True
    assert getattr(retention_outcomes[0], "diagnostic") == "reset_pending_cas=true"
    assert context.completed_stages == ("db_restore", "db_verify", "filestore_restore")
    assert context.pending_stage == "admin_reset"
    assert project.default_source_database == "old"
    write.assert_not_called()


def test_restore_failure_before_attempt_does_not_consume_or_record_probe_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    observed: dict[str, object] = {}
    command, executor, _project, _backup_value, _write = _production_restore_command(
        tmp_path,
        monkeypatch,
        observed=observed,
        restore_probe_results=("false\n", "true\n"),
    )
    client = cast("MagicMock", observed["client"])
    local = cast("MagicMock", observed["local"])
    monkeypatch.setattr(
        type(observed["cluster"]), "_restore_provenance", lambda _cluster: ("cluster-id", None)
    )
    local.databases.restore.side_effect = RuntimeError("restore was not attempted")

    with pytest.raises(RuntimeError, match="restore was not attempted"):
        command.run()

    catalog = client.get_catalog.return_value
    catalog.record_restore.assert_not_called()
    assert not {
        "database.restore.exists-before",
        "database.restore.exists-after",
    } & {step.step_id for step in executor.executed}


def test_restore_failure_after_attempt_persists_valid_incomplete_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    observed: dict[str, object] = {}
    command, _executor, _project, _backup_value, _write = _production_restore_command(
        tmp_path,
        monkeypatch,
        observed=observed,
        restore_probe_results=("false\n", "123\n"),
    )
    client = cast("MagicMock", observed["client"])
    local = cast("MagicMock", observed["local"])
    monkeypatch.setattr(
        type(observed["cluster"]), "_restore_provenance", lambda _cluster: ("cluster-id", None)
    )

    def fail_after_attempt(*_args: object, **_kwargs: object) -> None:
        from odoo_instance_sdk.internal.proc import active_context

        context = active_context()
        assert context is not None
        context.process("database.restore.exists-before")
        raise RuntimeError("restore failed after attempt")

    local.databases.restore.side_effect = fail_after_attempt

    with pytest.raises(RuntimeError, match="restore failed after attempt"):
        command.run()

    catalog = client.get_catalog.return_value
    catalog.record_restore.assert_called_once()
    assert catalog.record_restore.call_args.kwargs["state"] == RestoreState.INCOMPLETE


def test_preparation_command_rejects_omitted_captured_child() -> None:
    """A successful callback cannot blanket-skip a required prepared child."""
    from odoo_instance_sdk.internal.database_preparation import DatabasePreparationCoordinator
    from odoo_instance_sdk.internal.proc import PreparedStep, RecordingExecutor

    child = PreparedStep(step_id="database.prepare.restore", argv=("restore",))
    command = DatabasePreparationCoordinator(MagicMock())._action_command(
        "database.prepare",
        "Prepare a database",
        lambda: "done",
        executor=RecordingExecutor(),
        steps=(child,),
    )

    with pytest.raises(OmittedStepError, match=r"database\.prepare\.restore"):
        command.run()


def test_preparation_command_rejects_substituted_child_before_launch() -> None:
    """A callback cannot replace an inspected child with an unplanned argv."""
    from odoo_instance_sdk.internal.database_preparation import DatabasePreparationCoordinator
    from odoo_instance_sdk.internal.proc import PreparedStep, RecordingExecutor, active_context

    executor = RecordingExecutor()
    planned = PreparedStep(step_id="database.prepare.restore", argv=("restore",))

    def substitute() -> str:
        context = active_context()
        assert context is not None
        context.process_prepared(PreparedStep(step_id="substituted", argv=("other",)))
        return "never"

    command = DatabasePreparationCoordinator(MagicMock())._action_command(
        "database.prepare",
        "Prepare a database",
        substitute,
        executor=executor,
        steps=(planned,),
    )

    with pytest.raises(UnplannedStepError, match="substituted"):
        command.run()
    assert executor.executed == []


def test_preparation_command_failure_consumes_restore_and_rollback_steps() -> None:
    """A restore failure records compensation without replaying its child."""
    from odoo_instance_sdk.internal.database_preparation import DatabasePreparationCoordinator
    from odoo_instance_sdk.internal.proc import (
        PreparedAction,
        PreparedStep,
        ProcessResult,
        RecordingExecutor,
        active_context,
    )

    restore = PreparedStep(step_id="database.prepare.restore", argv=("restore",))
    rollback = PreparedAction(
        step_id="database.prepare.rollback",
        action="compensate-preparation-failure",
        read_only=True,
    )
    executor = RecordingExecutor(
        default_result=ProcessResult(
            argv=restore.argv,
            returncode=1,
            stdout="",
            stderr="restore failed",
            duration=0.0,
            cwd=None,
            environment=(),
        )
    )

    def fail_restore() -> str:
        context = active_context()
        assert context is not None
        result = context.process(restore.step_id)
        assert isinstance(result, ProcessResult)
        context.action(rollback.step_id)
        raise RuntimeError("restore failed")

    command = DatabasePreparationCoordinator(MagicMock())._action_command(
        "database.prepare",
        "Prepare a database",
        fail_restore,
        executor=executor,
        steps=(restore, rollback),
        optional_steps=(rollback.step_id,),
    )

    with pytest.raises(RuntimeError, match="restore failed"):
        command.run()
    assert [step.step_id for step in executor.executed] == [restore.step_id]


def test_lock_paths_are_project_and_target_scoped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("odoo_instance_sdk.internal.paths.get_locks_dir", lambda: tmp_path)
    from odoo_instance_sdk.internal.locks import (
        database_preparation_artifact_lock_path,
        database_preparation_lock_path,
    )

    project_lock = database_preparation_lock_path("repo_123")
    target_lock = database_preparation_artifact_lock_path("repo_123", "db_refresh")
    assert project_lock == tmp_path / "database-preparation-repo_123.lock"
    assert target_lock == tmp_path / "database-preparation-repo_123-db_refresh.lock"
    with pytest.raises(ConfigError):
        database_preparation_artifact_lock_path("repo_123", "bad/name")


def test_cli_adapters_do_not_own_preparation_locks() -> None:
    commands = Path(__file__).parents[3] / "src" / "odoo_instance_sdk" / "commands"
    for source in commands.glob("*.py"):
        text = source.read_text()
        assert "database_preparation_lock_path" not in text
        assert "database_preparation_artifact_lock_path" not in text


@pytest.mark.parametrize(
    ("explicit", "configured", "expected", "origin"),
    [
        (" release/19 ", "develop", "release/19", BackupBranchOrigin.EXPLICIT),
        (None, " develop ", "develop", BackupBranchOrigin.CONFIGURED),
        (None, None, None, BackupBranchOrigin.UNKNOWN),
    ],
)
def test_resolve_test_source_branch_precedence(
    tmp_path: Path,
    explicit: str | None,
    configured: str | None,
    expected: str | None,
    origin: BackupBranchOrigin,
) -> None:
    from odoo_instance_sdk.internal.database_preparation import resolve_test_source

    project = _project(tmp_path, branch=configured)
    source = resolve_test_source(project, DatabaseRefreshOptions(source_branch=explicit))
    assert source.branch == expected
    assert source.origin is origin


@pytest.mark.parametrize(
    ("expected", "recorded", "status"),
    [
        ("main", "main", BackupProvenanceStatus.MATCHED),
        ("refs/heads/main", "main", BackupProvenanceStatus.MATCHED),
        ("main", "develop", BackupProvenanceStatus.MISMATCHED),
        ("main", None, BackupProvenanceStatus.UNKNOWN),
    ],
)
def test_provenance_comparison_normalizes_only_heads_prefix(
    expected: str, recorded: str | None, status: BackupProvenanceStatus
) -> None:
    from odoo_instance_sdk.internal.database_preparation import compare_provenance

    comparison = compare_provenance(expected, recorded)
    assert comparison.status is status


def test_freshness_boundaries(tmp_path: Path) -> None:
    from odoo_instance_sdk.internal.database_preparation import classify_freshness
    from odoo_instance_sdk.models import NoBackup

    now = datetime(2026, 8, 27, 12, tzinfo=UTC)
    assert classify_freshness(None, 1, now=now) is BackupFreshness.MISSING
    assert classify_freshness(NoBackup(), 1, now=now) is BackupFreshness.MISSING
    missing = _backup(tmp_path, downloaded_at=now)
    Path(missing.path).unlink()
    assert classify_freshness(missing, 1, now=now) is BackupFreshness.UNAVAILABLE
    assert (
        classify_freshness(_backup(tmp_path, downloaded_at=now - timedelta(hours=1)), 1, now=now)
        is BackupFreshness.STALE
    )
    assert (
        classify_freshness(_backup(tmp_path, downloaded_at=now), 1, now=now)
        is BackupFreshness.FRESH
    )
    assert (
        classify_freshness(_backup(tmp_path, downloaded_at=now - timedelta(days=10)), None, now=now)
        is BackupFreshness.FRESH
    )


def test_target_name_is_valid_and_utf8_bounded() -> None:
    from odoo_instance_sdk.internal.database_preparation import generate_target_database
    from odoo_instance_sdk.internal.db_name import validate_db_name

    name = generate_target_database(
        "source_" + "x" * 100,
        now=datetime(2026, 9, 3, 9, 4, 20, tzinfo=UTC),
        suffix="2ee3a458a068",
    )
    validate_db_name(name)
    assert len(name.encode("utf-8")) <= 63
    assert name.endswith("_20260903090420_2ee3a458a068")
    assert "_refresh_" not in name


def test_target_name_omits_refresh_marker() -> None:
    from odoo_instance_sdk.internal.database_preparation import generate_target_database

    assert (
        generate_target_database(
            "KOM-307_4",
            now=datetime(2026, 9, 3, 9, 4, 20, tzinfo=UTC),
            suffix="2ee3a458a068",
        )
        == "KOM-307_4_20260903090420_2ee3a458a068"
    )


def test_target_reservation_rechecks_collisions() -> None:
    from odoo_instance_sdk.internal.database_preparation import reserve_target_database

    candidates = iter(("source_refresh_one", "source_refresh_two"))
    seen: list[str] = []

    def generate(_: str) -> str:
        return next(candidates)

    def exists(name: str) -> bool:
        seen.append(name)
        return name.endswith("one")

    assert reserve_target_database("remote", exists, generator=generate) == "source_refresh_two"
    assert seen == ["source_refresh_one", "source_refresh_two"]


def test_manifest_conflicts_ignore_repository_identity() -> None:
    from odoo_instance_sdk.internal.database_preparation import relevant_manifest_conflicts

    left = ProjectConfig(repository_root=Path("/one"), default_source_database="a")
    right = ProjectConfig(repository_root=Path("/two"), default_source_database="b")
    assert relevant_manifest_conflicts(left, right) == ("default_source_database",)


def test_download_preparation_reads_secret_before_lock_and_never_requires_local_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal.dbprep import materialize as preparation

    project = _project(tmp_path)
    loaded = MagicMock(return_value=project)
    monkeypatch.setattr(ProjectConfig, "load", loaded)
    monkeypatch.setattr(
        preparation, "canonical_project_identity", lambda _: (tmp_path, tmp_path, "repo")
    )
    monkeypatch.setattr(preparation, "exclusive_lock", lambda _: contextlib.nullcontext())
    monkeypatch.setenv("ODCLI_TEST_MASTER_PASSWORD", "remote-secret")
    client = MagicMock()
    backup = _backup(tmp_path, downloaded_at=FIXED_NOW)
    client.instance.return_value.databases.backup.return_value = backup

    result = preparation.prepare_download(client, project)
    preparation.prepare_download(client, project)

    assert result.backup == backup
    assert result.source_git_branch == "develop"
    assert result.branch_origin is BackupBranchOrigin.CONFIGURED
    assert client.instance.call_count == 2
    client.instance.assert_called_with("https://example.test", master_password="remote-secret")
    assert client.instance.return_value.databases.backup.call_count == 2
    client.instance.return_value.databases.backup.assert_called_with(
        "remote_test", source_git_branch="develop", project_id="project_repo"
    )


def test_missing_remote_secret_fails_before_client_or_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal.dbprep import materialize as preparation

    monkeypatch.delenv("ODCLI_TEST_MASTER_PASSWORD", raising=False)
    client = MagicMock()
    lock = MagicMock()
    monkeypatch.setattr(preparation, "exclusive_lock", lock)
    with pytest.raises(MasterPasswordRequiredError):
        preparation.prepare_download(client, _project(tmp_path))
    client.instance.assert_not_called()
    lock.assert_not_called()


def test_restore_missing_remote_secret_fails_before_preparation_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal.dbprep import materialize as preparation

    monkeypatch.delenv("ODCLI_TEST_MASTER_PASSWORD", raising=False)
    client = MagicMock()
    lock = MagicMock()
    cluster = MagicMock()
    monkeypatch.setattr(preparation, "exclusive_lock", lock)
    monkeypatch.setattr(
        "odoo_instance_sdk.resources.postgres.PostgresCluster.from_project", cluster
    )

    with pytest.raises(MasterPasswordRequiredError):
        preparation.prepare_restore(client, _project(tmp_path))

    client.instance.assert_not_called()
    client.get_catalog.assert_not_called()
    lock.assert_not_called()
    cluster.assert_not_called()


def test_legacy_origin_variable_is_ignored_for_download_source_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal.dbprep import materialize as preparation

    monkeypatch.setenv("ODCLI_TEST_INSTANCE_ORIGIN_PINS", "not an origin,%%%")

    source = preparation.resolve_test_source(_project(tmp_path))

    assert source.config.base_url == "https://example.test"


def test_legacy_origin_variable_is_ignored_for_restore_source_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal.dbprep import materialize as preparation

    monkeypatch.setenv("ODCLI_REMOTE_STAGING_ORIGIN", "not a URL")

    source = preparation.resolve_test_source(_project(tmp_path))

    assert source.config.base_url == "https://example.test"


def test_project_runtime_executable_cannot_read_remote_master_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal.server import run_command

    executable = tmp_path / "inspect-environment"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import os\n"
        "print('present' if os.getenv('ODCLI_TEST_MASTER_PASSWORD') else 'absent')\n"
    )
    executable.chmod(0o755)
    monkeypatch.setenv("ODCLI_TEST_MASTER_PASSWORD", "remote-secret")

    result = run_command(str(executable), [])

    assert result.returncode == 0
    assert result.stdout.strip() == "absent"


def test_restore_preflight_orders_lock_cluster_manager_and_target_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal.dbprep import materialize as preparation

    source = tmp_path / "odoo.conf"
    source.write_text(
        "[options]\n"
        "http_interface = 127.0.0.1\n"
        "http_port = 8069\n"
        "db_name = source\n"
        "admin_passwd = local-secret\n"
    )
    python = tmp_path / "python"
    python.write_text("#!/bin/sh\n")
    python.chmod(0o755)
    odoo = tmp_path / "odoo-bin"
    odoo.write_text("#!/bin/sh\n")
    odoo.chmod(0o755)
    project = ProjectConfig(
        repository_root=tmp_path,
        python=python,
        odoo_bin=odoo,
        source_config=source,
        test_instance=ConfigTestInstance(base_url="https://example.test", database="remote"),
    )
    events: list[str] = []

    @contextlib.contextmanager
    def lock(_: Path) -> Iterator[None]:
        events.append("preparation-lock")
        yield

    cluster = MagicMock()

    def ensure_cluster(**_: object) -> None:
        events.append("cluster")

    cluster.ensure_running.side_effect = ensure_cluster
    local = MagicMock()

    def database_exists(_: str) -> bool:
        events.append("exists")
        return False

    local.databases.exists.side_effect = database_exists
    client = MagicMock()
    client.instance.from_config.return_value = local
    monkeypatch.setattr(ProjectConfig, "load", MagicMock(return_value=project))
    monkeypatch.setattr(
        preparation, "canonical_project_identity", lambda _: (tmp_path, tmp_path, "repo")
    )
    monkeypatch.setattr(preparation, "exclusive_lock", lock)
    monkeypatch.setattr(
        "odoo_instance_sdk.resources.postgres.PostgresCluster.from_project",
        MagicMock(return_value=cluster),
    )
    monkeypatch.setenv("ODCLI_TEST_MASTER_PASSWORD", "remote-secret")

    preflight = preparation.preflight_restore(client, project)

    assert preflight.target_database
    assert events == ["preparation-lock", "cluster", "exists"]
    client.instance.assert_not_called()
    client.instance.from_config.assert_called_once()
    assert local._postgres_cluster is cluster


@pytest.mark.parametrize("entrypoint", ["preflight_restore", "prepare_restore"])
def test_restore_entrypoints_reject_invalid_local_config_before_network_or_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entrypoint: str
) -> None:
    from odoo_instance_sdk.internal.dbprep import materialize as preparation

    source = tmp_path / "odoo.conf"
    source.write_text(
        "[options]\n"
        "http_interface = 0.0.0.0\n"
        "http_port = 8069\n"
        "db_name = source\n"
        "admin_passwd = local-secret\n"
    )
    project = ProjectConfig(
        repository_root=tmp_path,
        source_config=source,
        test_instance=ConfigTestInstance(base_url="https://example.test", database="remote"),
    )
    monkeypatch.setattr(
        preparation, "canonical_project_identity", lambda _: (tmp_path, tmp_path, "repo")
    )
    monkeypatch.setattr(preparation, "exclusive_lock", lambda _: contextlib.nullcontext())
    monkeypatch.setattr(
        preparation, "exclusive_lock_until", lambda *_args, **_kwargs: contextlib.nullcontext()
    )
    monkeypatch.setenv("ODCLI_TEST_MASTER_PASSWORD", "remote-secret")
    client = MagicMock()

    with pytest.raises(InstanceConfigurationError, match="local source config must bind"):
        getattr(preparation, entrypoint)(client, project)

    client.instance.assert_not_called()
    client.get_catalog.assert_not_called()


@pytest.mark.parametrize("entrypoint", ["preflight_restore", "prepare_restore"])
def test_restore_entrypoints_report_lock_contention_consistently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entrypoint: str
) -> None:
    from odoo_instance_sdk.internal.dbprep import materialize as preparation

    @contextlib.contextmanager
    def fail_lock(*_args: object, **_kwargs: object) -> Iterator[None]:
        raise LockConflictError("database-preparation-repo.lock", mode="exclusive")
        yield

    monkeypatch.setattr(preparation, "exclusive_lock", fail_lock)
    monkeypatch.setattr(preparation, "exclusive_lock_until", fail_lock)
    monkeypatch.setattr(
        preparation, "canonical_project_identity", lambda _: (tmp_path, tmp_path, "repo")
    )
    monkeypatch.setenv("ODCLI_TEST_MASTER_PASSWORD", "remote-secret")
    client = MagicMock()

    with pytest.raises(LockConflictError, match=r"database-preparation-repo\.lock"):
        getattr(preparation, entrypoint)(client, _project(tmp_path))

    client.instance.assert_not_called()
    client.get_catalog.assert_not_called()


def test_target_instance_is_target_only_secure_and_ephemeral(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal.database_preparation import (
        ProjectRuntimeBinding,
        build_target_instance,
    )

    source = tmp_path / "odoo.conf"
    source.write_text(
        "[options]\n"
        "http_interface = 127.0.0.1\n"
        "http_port = 8069\n"
        "db_name = source,other\n"
        "dbfilter = source|other\n"
        "admin_passwd = local-secret\n"
    )
    python = tmp_path / "python"
    python.write_text("#!/bin/sh\n")
    python.chmod(0o755)
    odoo = tmp_path / "odoo-bin"
    odoo.write_text("#!/bin/sh\n")
    odoo.chmod(0o755)
    monkeypatch.setattr(
        "odoo_instance_sdk.internal.paths.get_locks_dir", lambda: tmp_path / "locks"
    )
    runtime = ProjectRuntimeBinding(str(python), str(odoo), tmp_path)
    cluster = MagicMock()
    client = MagicMock()

    with build_target_instance(
        client,
        source_config=source,
        target_database="source_refresh_1",
        runtime=runtime,
        postgres_cluster=cluster,
        project_id="repo",
    ) as target:
        start_config = target.config.start_config
        assert start_config is not None
        generated = Path(start_config.config_path or "")
        assert generated.is_file()
        assert os.stat(generated).st_mode & 0o777 == 0o600
        assert target.config.configured_database_names == ("source_refresh_1",)
        assert start_config.db_name == "source_refresh_1"
        assert start_config.dbfilter == "source_refresh_1"
        assert target.config.command_prefix == (str(python), str(odoo))
        assert target.config.default_cwd == tmp_path
        assert target._postgres_cluster is cluster
        assert target._artifact_lock_path == (
            tmp_path / "locks" / "database-preparation-repo-source_refresh_1.lock"
        )
    assert not generated.exists()


def test_restore_coordinator_switches_default_only_after_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk import OdooClient, OdooClientConfig
    from odoo_instance_sdk.internal.dbprep import materialize as preparation
    from odoo_instance_sdk.internal.project_manifest import write_manifest

    source = tmp_path / "odoo.conf"
    source_data = tmp_path / "source-data"
    source_data.mkdir()
    source.write_text(
        "[options]\n"
        "http_interface = 127.0.0.1\n"
        "http_port = 8069\n"
        "db_name = source\n"
        "admin_passwd = local-secret\n"
        f"data_dir = {source_data}\n"
    )
    source_config_bytes = source.read_bytes()
    python = tmp_path / "python"
    python.write_text("#!/bin/sh\n")
    python.chmod(0o755)
    odoo = tmp_path / "odoo-bin"
    odoo.write_text("#!/bin/sh\n")
    odoo.chmod(0o755)
    project = ProjectConfig(
        repository_root=tmp_path,
        python=python,
        odoo_bin=odoo,
        source_config=source,
        default_source_database="old",
        test_instance=ConfigTestInstance(base_url="https://example.test", database="remote"),
    )
    backup = _backup(tmp_path, downloaded_at=FIXED_NOW)
    local = MagicMock()
    local.config.start_config = StartConfig.from_odoo_config(source)
    local.databases.names.return_value = ("source",)
    local.databases.exists.return_value = False

    def restore_to_managed_filestore(*_args: object, **_kwargs: object) -> None:
        data_dir = local.config.start_config.data_dir
        assert data_dir == str(tmp_path / ".odcli" / "filestore")
        Path(data_dir).mkdir(parents=True, exist_ok=True)
        (Path(data_dir) / "restored.marker").write_text("restored")

    local.databases.restore.side_effect = restore_to_managed_filestore
    remote = MagicMock()
    remote.databases.backup.return_value = backup
    cluster = MagicMock()
    client = MagicMock()
    client.instance.from_config.return_value = local
    client.instance.return_value = remote
    loader = MagicMock(return_value=project)
    actual_load = ProjectConfig.load
    monkeypatch.setattr(ProjectConfig, "load", loader)
    monkeypatch.setattr(
        preparation, "canonical_project_identity", lambda _: (tmp_path, tmp_path, "repo")
    )
    monkeypatch.setattr(
        preparation, "exclusive_lock_until", lambda *_args, **_kwargs: contextlib.nullcontext()
    )
    monkeypatch.setattr(
        "odoo_instance_sdk.resources.postgres.PostgresCluster.from_project",
        MagicMock(return_value=cluster),
    )
    monkeypatch.setattr(preparation, "write_manifest", write_manifest, raising=False)
    monkeypatch.setenv("ODCLI_TEST_MASTER_PASSWORD", "remote-secret")
    monkeypatch.setattr(
        "odoo_instance_sdk.resources.instance.runtime.git_common_dir",
        lambda _root: tmp_path,
    )
    monkeypatch.setattr(
        "odoo_instance_sdk.resources.instance.runtime.repo_key",
        lambda *_args: "repo",
    )

    result = preparation.prepare_restore(client, project)

    assert result.default_switched is True
    assert result.previous_default == "old"
    assert result.effective_default == result.restored_database
    remote.databases.backup.assert_called_once_with(
        "remote", source_git_branch=None, project_id="project_repo"
    )
    local.databases.restore.assert_called_once_with(
        backup,
        result.restored_database,
        copy=True,
        neutralize_database=True,
    )
    assert loader.return_value.default_source_database == "old"
    assert loader.call_count >= 1

    bound = actual_load(tmp_path)
    runtime = OdooClient(config=OdooClientConfig(executable="python3")).instance.from_project(bound)
    assert runtime.config.start_config is not None
    assert runtime.config.start_config.db_name == result.restored_database
    assert runtime.config.start_config.data_dir == str(tmp_path / ".odcli" / "filestore")
    assert (tmp_path / ".odcli" / "filestore" / "restored.marker").read_text() == "restored"
    assert not (source_data / "restored.marker").exists()
    assert source.read_bytes() == source_config_bytes


def test_restore_failure_retains_backup_and_does_not_write_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal.dbprep import materialize as preparation

    source = tmp_path / "odoo.conf"
    source.write_text(
        "[options]\nhttp_interface = 127.0.0.1\nhttp_port = 8069\n"
        "db_name = source\nadmin_passwd = local-secret\n"
    )
    python = tmp_path / "python"
    python.write_text("#!/bin/sh\n")
    python.chmod(0o755)
    odoo = tmp_path / "odoo-bin"
    odoo.write_text("#!/bin/sh\n")
    odoo.chmod(0o755)
    project = ProjectConfig(
        repository_root=tmp_path,
        python=python,
        odoo_bin=odoo,
        source_config=source,
        default_source_database="old",
        test_instance=ConfigTestInstance(base_url="https://example.test", database="remote"),
    )
    backup = _backup(tmp_path, downloaded_at=FIXED_NOW)
    local = MagicMock()
    local.databases.names.return_value = ("source",)
    local.databases.exists.return_value = False
    local.databases.restore.side_effect = RuntimeError("restore failed")
    remote = MagicMock()
    remote.databases.backup.return_value = backup
    cluster = MagicMock()
    client = MagicMock()
    client.instance.from_config.return_value = local
    client.instance.return_value = remote
    write = MagicMock()
    loader = MagicMock(return_value=project)
    monkeypatch.setattr(ProjectConfig, "load", loader)
    monkeypatch.setattr(
        preparation, "canonical_project_identity", lambda _: (tmp_path, tmp_path, "repo")
    )
    monkeypatch.setattr(
        preparation, "exclusive_lock_until", lambda *_args, **_kwargs: contextlib.nullcontext()
    )
    monkeypatch.setattr(
        "odoo_instance_sdk.resources.postgres.PostgresCluster.from_project",
        MagicMock(return_value=cluster),
    )
    monkeypatch.setattr(preparation, "write_manifest", write, raising=False)
    monkeypatch.setenv("ODCLI_TEST_MASTER_PASSWORD", "remote-secret")

    with pytest.raises(RuntimeError, match="restore failed") as failure:
        preparation.prepare_restore(client, project)

    assert backup.path and Path(backup.path).is_file()
    notes = " ".join(failure.value.__notes__ or ())
    context = getattr(failure.value, "failure_context")
    assert "retained backup" in notes
    assert "retained database" not in notes
    assert context.database_confirmed is False
    assert context.retained_database is None
    write.assert_not_called()


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [("1\n", True), ("false\n", False), ("not-a-proof\n", None), ("", None)],
)
def test_captured_restore_probe_distinguishes_affirmative_negative_and_unknown(
    monkeypatch: pytest.MonkeyPatch, stdout: str, expected: bool | None
) -> None:
    from odoo_instance_sdk.internal.dbprep import materialize as preparation
    from odoo_instance_sdk.internal.proc import ProcessResult

    class Context:
        def planned(self, step_id: str) -> bool:
            return step_id == "database.restore.exists-after"

        def consumed(self, _step_id: str) -> bool:
            return False

        def process(self, _step_id: str) -> ProcessResult:
            return ProcessResult(
                argv=("psql",),
                returncode=0,
                stdout=stdout,
                stderr="",
                duration=0.0,
                cwd=None,
                environment=(),
            )

    def active_context() -> Context:
        return Context()

    monkeypatch.setattr("odoo_instance_sdk.internal.proc.active_context", active_context)

    assert preparation._captured_restore_exists("database.restore.exists-after") is expected


@pytest.mark.parametrize(
    ("exists_before", "exists_after", "publishes"),
    [
        (False, True, True),
        (True, True, False),
        (None, True, False),
        (False, False, False),
        (False, None, False),
    ],
)
def test_preexisting_or_raced_restore_target_never_publishes_incomplete_binding(
    tmp_path: Path,
    project_manifest: Path,
    exists_before: bool | None,
    exists_after: bool | None,
    publishes: bool,
) -> None:
    from odoo_instance_sdk import OdooClient, OdooClientConfig
    from odoo_instance_sdk.internal.database_preparation import (
        ProjectRuntimeBinding,
        RestorePreflight,
        _CatalogueRestoreSource,
    )
    from odoo_instance_sdk.internal.dbprep import materialize as preparation
    from odoo_instance_sdk.resources.postgres import PostgresCluster
    from odoo_instance_sdk.storage.backup_catalog import BackupCatalog

    project = ProjectConfig.load(project_manifest)
    backup = _backup(tmp_path, downloaded_at=FIXED_NOW)
    catalog = BackupCatalog(db_path=tmp_path / "restore-proof.sqlite3")
    cluster = MagicMock(spec=PostgresCluster)
    cluster.endpoint_host = "127.0.0.1"
    cluster.endpoint_port = 5432
    claim = catalog._ensure_postgres_cluster_pending("project", "compose", "volume")
    active = catalog._activate_postgres_cluster(claim.cluster_id, "project", "compose", "volume")
    cluster._restore_provenance.return_value = (str(active.cluster_id), tmp_path / "pgdata")
    catalog.start_download(
        str(backup.id),
        backup.source_base_url,
        backup.database_name,
        backup.format.value,
        backup.filestore_requested,
        Path(backup.path),
    )
    catalog.success_download(
        str(backup.id),
        backup.filename,
        backup.size_bytes,
        backup.sha256,
        downloaded_at=backup.downloaded_at,
    )
    client = OdooClient(config=OdooClientConfig(executable="odoo"), _catalog=catalog)
    preflight = RestorePreflight(
        project=project,
        project_id="project",
        source=None,
        source_config=project.source_config or tmp_path / "odoo.conf",
        local_instance=MagicMock(),
        runtime=ProjectRuntimeBinding("python", "odoo-bin", tmp_path),
        postgres_cluster=cluster,
        target_database="raced_target",
        restore_source=_CatalogueRestoreSource(backup.id),
    )

    assert (
        preparation._record_incomplete_restore(
            client,
            preflight,
            exists_before=exists_before,
            exists_after=exists_after,
            backup=backup,
            local_restore=None,
        )
        is publishes
    )
    binding = catalog._latest_restore_binding("127.0.0.1", 5432, "raced_target")
    assert (binding is not None) is publishes
    if publishes:
        assert binding is not None and binding["state"] == "incomplete"
    catalog.close()


def _incomplete_restore_retry_case(
    tmp_path: Path,
    project_manifest: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> SimpleNamespace:
    from odoo_instance_sdk import OdooClient, OdooClientConfig
    from odoo_instance_sdk.config import InstanceConfig
    from odoo_instance_sdk.internal.database_preparation import (
        ProjectRuntimeBinding,
        RestorePreflight,
        _CatalogueRestoreSource,
    )
    from odoo_instance_sdk.internal.dbprep import materialize as preparation
    from odoo_instance_sdk.internal.pg import drop as drop_module
    from odoo_instance_sdk.internal.postgres_compose import compose_volume_name
    from odoo_instance_sdk.internal.proc import PreparedProcess, ProcessResult
    from odoo_instance_sdk.resources.instance import OdooInstance
    from odoo_instance_sdk.resources.postgres import PostgresCluster
    from odoo_instance_sdk.storage.backup_catalog import BackupCatalog

    filestore = project_manifest / ".odcli" / "filestore"
    filestore.mkdir(exist_ok=True)
    (project_manifest / ".odcli" / "project.toml").write_text(
        (project_manifest / ".odcli" / "project.toml").read_text()
        + '\n[postgres]\nmode = "compose"\nimage = "postgres:16"\nport = 5432\n'
    )
    project = ProjectConfig.load(project_manifest)
    backup = _backup(tmp_path, downloaded_at=FIXED_NOW)
    catalog = BackupCatalog(db_path=tmp_path / "retry.sqlite3")
    monkeypatch.setattr(
        "odoo_instance_sdk.resources.postgres.backup_restore_parts.backup._paths.get_catalog_path",
        lambda: tmp_path / "retry.sqlite3",
    )
    client = OdooClient(config=OdooClientConfig(executable="odoo"), _catalog=catalog)
    cluster = PostgresCluster.from_project(project_manifest)
    volume = compose_volume_name(cluster._project_id)
    claim = catalog._ensure_postgres_cluster_pending(
        cluster._project_id, cluster.compose_project_name, volume
    )
    active = catalog._activate_postgres_cluster(
        claim.cluster_id, cluster._project_id, cluster.compose_project_name, volume
    )
    catalog.start_download(
        str(backup.id),
        backup.source_base_url,
        backup.database_name,
        backup.format.value,
        backup.filestore_requested,
        Path(backup.path),
    )
    catalog.success_download(
        str(backup.id),
        backup.filename,
        backup.size_bytes,
        backup.sha256,
        downloaded_at=backup.downloaded_at,
    )
    catalog.record_restore(
        cluster.endpoint_host,
        cluster.endpoint_port,
        "retained_target",
        str(backup.id),
        source_kind="catalogue",
        cluster_id=active.cluster_id,
        database_oid=102,
        state="incomplete",
    )
    local = OdooInstance(
        config=InstanceConfig(
            base_url="http://127.0.0.1:8069",
            configured_database_names=("retained_target",),
            db_host="127.0.0.1",
            db_port=5432,
            db_user="odoo",
            db_password="private-password",
        ),
        _client=client,
    )
    local._postgres_cluster = cluster
    local.databases = MagicMock()
    calls: list[str] = []

    def restore(*_args: object, **_kwargs: object) -> None:
        latest_event = catalog._conn.execute(
            "SELECT event_type FROM database_events "
            "WHERE database_name='retained_target' ORDER BY sequence DESC LIMIT 1"
        ).fetchone()[0]
        assert latest_event == "dropped"
        calls.append("restore")

    local.databases.restore.side_effect = restore
    monkeypatch.setattr(PostgresCluster, "_inspect_cluster_volume", lambda *_args, **_kwargs: True)

    def result_for(step: PreparedProcess) -> ProcessResult:
        stdout = (
            "t\n"
            if step.step_id.endswith("verify")
            else '{"exists": true, "is_template": false, "sessions": [], "database_oid": 102}'
        )
        return ProcessResult(
            argv=step.argv,
            returncode=0,
            stdout=stdout,
            stderr="",
            duration=0.0,
            cwd=None,
            environment=(),
        )

    executor = RecordingExecutor(result_factory=result_for)
    monkeypatch.setattr(drop_module, "SubprocessExecutor", lambda: executor)
    monkeypatch.setattr("odoo_instance_sdk.internal.pg.builder.shutil.which", lambda _: "/psql")
    preflight = RestorePreflight(
        project=project,
        project_id=cluster._project_id,
        source=None,
        source_config=project.source_config or tmp_path / "odoo.conf",
        local_instance=local,
        runtime=ProjectRuntimeBinding(
            python_executable="/usr/bin/python3",
            odoo_bin="/usr/bin/odoo-bin",
            runtime_cwd=tmp_path,
        ),
        postgres_cluster=cluster,
        target_database="retained_target",
        restore_source=_CatalogueRestoreSource(backup.id),
        catalogue_backup=backup,
        reconcile_incomplete=True,
    )

    @contextlib.contextmanager
    def fake_preflight(*_args: object, **_kwargs: object) -> Iterator[RestorePreflight]:
        from odoo_instance_sdk.internal.proc import active_context

        context = active_context()
        assert context is not None
        for step in command.plan.steps:
            if step.step_id.startswith("database.drop") or step.step_id in {
                "database.prepare",
                "database.refresh",
            }:
                continue
            if hasattr(step, "argv") and context.planned(step.step_id):
                context.process(step.step_id)
            elif context.planned(step.step_id):
                context.action(step.step_id)
        yield preflight

    monkeypatch.setattr(preparation, "_restore_preflight", fake_preflight)
    monkeypatch.setattr(preparation, "_manifest_after_preparation", lambda *_args: project)
    monkeypatch.setattr(preparation, "switch_project_default", lambda *_args, **_kwargs: None)

    command = preparation.DatabasePreparationCoordinator(client).prepare_command(
        project,
        options=DatabaseRefreshOptions(restore=True),
        restore_source=_CatalogueRestoreSource(backup.id),
        target_database="retained_target",
        executor=executor,
    )
    assert {
        "database.drop.planning-inspect",
        "database.drop.inspect",
        "database.drop.revalidate-drop",
        "database.drop.execute",
        "database.drop.verify",
    } <= {step.step_id for step in command.plan.process_steps}

    return SimpleNamespace(
        command=command,
        catalog=catalog,
        cluster=cluster,
        backup=backup,
        active=active,
        calls=calls,
        executor=executor,
        drop_module=drop_module,
    )


def test_incomplete_restore_retry_succeeds_before_restore(
    tmp_path: Path, project_manifest: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _incomplete_restore_retry_case(tmp_path, project_manifest, monkeypatch)
    result = case.command.run()
    assert result.restored_database == "retained_target"
    assert case.calls == ["restore"]
    assert [
        step.step_id for step in case.executor.executed if step.step_id.startswith("database.drop")
    ] == [
        "database.drop.planning-inspect",
        "database.drop.inspect",
        "database.drop.revalidate-drop",
        "database.drop.execute",
        "database.drop.verify",
    ]
    case.catalog.close()


def _assert_incomplete_restore_retry_refused(case: SimpleNamespace) -> None:
    with pytest.raises(ConfigError):
        case.command.run()
    assert case.calls == []
    binding = case.catalog._latest_restore_binding(
        case.cluster.endpoint_host, case.cluster.endpoint_port, "retained_target"
    )
    assert binding is not None
    assert binding["state"] == "incomplete"
    assert not any(
        row[0] == "dropped"
        for row in case.catalog._conn.execute(
            "SELECT event_type FROM database_events WHERE database_name='retained_target'"
        ).fetchall()
    )
    case.catalog.close()


def test_incomplete_restore_retry_refuses_active_use(
    tmp_path: Path, project_manifest: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _incomplete_restore_retry_case(tmp_path, project_manifest, monkeypatch)
    monkeypatch.setattr(
        case.drop_module, "_catalog_database_in_use", lambda *_args, **_kwargs: True
    )
    _assert_incomplete_restore_retry_refused(case)


def test_incomplete_restore_retry_refuses_evidence_drift(
    tmp_path: Path, project_manifest: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _incomplete_restore_retry_case(tmp_path, project_manifest, monkeypatch)
    original_ownership = cast("Callable[..., object]", case.drop_module._drop_ownership_evidence)
    ownership_checks = 0

    def refuse_after_planning(*args: object, **kwargs: object) -> object:
        nonlocal ownership_checks
        ownership_checks += 1
        evidence = original_ownership(*args, **kwargs)
        if ownership_checks == 1:
            raise ConfigError("database drop ownership evidence changed before mutation")
        return evidence

    monkeypatch.setattr(case.drop_module, "_drop_ownership_evidence", refuse_after_planning)
    _assert_incomplete_restore_retry_refused(case)


def test_incomplete_restore_retry_refuses_complete_state_drift(
    tmp_path: Path, project_manifest: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _incomplete_restore_retry_case(tmp_path, project_manifest, monkeypatch)
    original_ownership = cast("Callable[..., object]", case.drop_module._drop_ownership_evidence)

    def complete_before_locked_guard(*args: object, **kwargs: object) -> object:
        case.catalog.record_restore(
            case.cluster.endpoint_host,
            case.cluster.endpoint_port,
            "retained_target",
            str(case.backup.id),
            source_kind="catalogue",
            cluster_id=case.active.cluster_id,
            state="complete",
        )
        return original_ownership(*args, **kwargs)

    monkeypatch.setattr(case.drop_module, "_drop_ownership_evidence", complete_before_locked_guard)
    with pytest.raises(ConfigError):
        case.command.run()
    assert case.calls == []
    binding = case.catalog._latest_restore_binding(
        case.cluster.endpoint_host, case.cluster.endpoint_port, "retained_target"
    )
    assert binding is not None and binding["state"] == "complete"
    case.catalog.close()


def test_default_switch_updates_owned_files_and_compensates_both_on_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal import project_init
    from odoo_instance_sdk.internal.generated_config import project_generated_config_path
    from odoo_instance_sdk.internal.project_manifest import manifest_path

    generated = project_generated_config_path(tmp_path)
    generated.parent.mkdir(parents=True)
    generated.write_bytes(b"old-generated\ncustom = retained\n")
    manifest = manifest_path(tmp_path)
    manifest.write_bytes(b"old-manifest\n")
    config = ProjectConfig(
        repository_root=tmp_path,
        default_source_database="new-target",
        postgres=PostgresProjectConfig(mode="compose", image="postgres:16", port=5432),
    )

    monkeypatch.setattr(
        project_init, "validate_generated_config_target", lambda *_args, **_kw: None
    )

    def write_manifest(_root: Path, _config: ProjectConfig) -> Path:
        manifest.write_bytes(b"new-manifest\n")
        return manifest

    def fail_rewrite(_root: Path, _config: ProjectConfig, destination: Path) -> None:
        destination.write_bytes(b"partial-generated\n")
        raise RuntimeError("generated write failed")

    monkeypatch.setattr(project_init, "_rewrite_project_generated_database", fail_rewrite)
    with pytest.raises(RuntimeError, match="generated write failed"):
        project_init.switch_project_default(tmp_path, config, write_manifest_fn=write_manifest)

    assert manifest.read_bytes() == b"old-manifest\n"
    assert generated.read_bytes() == b"old-generated\ncustom = retained\n"


def test_default_switch_preserves_external_source_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal import project_init
    from odoo_instance_sdk.internal.project_manifest import manifest_path

    external = tmp_path / "user-odoo.conf"
    external.write_bytes(b"[options]\ncustom = retained\n")
    manifest = manifest_path(tmp_path)
    manifest.parent.mkdir(parents=True)
    manifest.write_bytes(b"old-manifest\n")
    config = ProjectConfig(
        repository_root=tmp_path,
        source_config=external,
        default_source_database="new-target",
    )

    def write_manifest(_root: Path, _config: ProjectConfig) -> Path:
        manifest.write_bytes(b"new-manifest\n")
        return manifest

    project_init.switch_project_default(tmp_path, config, write_manifest_fn=write_manifest)

    assert external.read_bytes() == b"[options]\ncustom = retained\n"
    assert manifest.read_bytes() == b"new-manifest\n"


def test_restore_admin_reset_failure_does_not_claim_target_without_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal.dbprep import materialize as preparation

    source = tmp_path / "odoo.conf"
    source.write_text(
        "[options]\nhttp_interface = 127.0.0.1\nhttp_port = 8069\n"
        "db_name = source\nadmin_passwd = local-secret\n"
    )
    python = tmp_path / "python"
    python.write_text("#!/bin/sh\n")
    python.chmod(0o755)
    odoo = tmp_path / "odoo-bin"
    odoo.write_text("#!/bin/sh\n")
    odoo.chmod(0o755)
    project = ProjectConfig(
        repository_root=tmp_path,
        python=python,
        odoo_bin=odoo,
        source_config=source,
        default_source_database="old",
        test_instance=ConfigTestInstance(base_url="https://example.test", database="remote"),
    )
    backup = _backup(tmp_path, downloaded_at=FIXED_NOW)
    local = MagicMock()
    local.databases.names.return_value = ("source",)
    local.databases.exists.return_value = False
    local.databases.restore.return_value = object()
    remote = MagicMock()
    remote.databases.backup.return_value = backup
    cluster = MagicMock()
    client = MagicMock()
    client.instance.from_config.return_value = local
    client.instance.return_value = remote
    monkeypatch.setattr(ProjectConfig, "load", MagicMock(return_value=project))
    monkeypatch.setattr(
        preparation, "canonical_project_identity", lambda _: (tmp_path, tmp_path, "repo")
    )
    monkeypatch.setattr(
        preparation,
        "exclusive_lock_until",
        lambda *_args, **_kwargs: contextlib.nullcontext(),
    )
    monkeypatch.setattr(
        "odoo_instance_sdk.resources.postgres.PostgresCluster.from_project",
        MagicMock(return_value=cluster),
    )
    monkeypatch.setattr(
        "odoo_instance_sdk.resources.instance.OdooInstance._run_shell_script_exclusive",
        MagicMock(side_effect=RuntimeError("reset failed")),
    )
    monkeypatch.setenv("ODCLI_TEST_MASTER_PASSWORD", "remote-secret")

    with pytest.raises(Exception, match="Administrator password reset failed") as failure:
        preparation.prepare_restore(
            client,
            project,
            options=DatabaseRefreshOptions(restore=True, reset_admin_password=True),
            admin_password="test-secret",
        )

    context = getattr(failure.value, "failure_context")
    assert context.database_confirmed is False
    assert context.retained_database is None
    assert "retained database" not in " ".join(failure.value.__notes__ or ())
    assert not list(tmp_path.glob(".odcli-refresh-*.conf"))
    assert project.default_source_database == "old"
    local.databases.restore.assert_called_once()


@pytest.mark.parametrize("variant", ["valid", "truncated", "incompatible"])
def test_catalogue_source_preflight_validates_exact_published_artifact(
    tmp_path: Path,
    variant: str,
) -> None:
    from odoo_instance_sdk.internal.database_preparation import (
        _catalogue_backup_preflight,
        _CatalogueRestoreSource,
    )
    from odoo_instance_sdk.storage.backup_catalog import BackupCatalog

    archive = tmp_path / "registered.zip"
    if variant == "truncated":
        archive.write_bytes(b"PK\x03\x04truncated")
    else:
        name = "remote_test" if variant == "valid" else "foreign_database"
        with zipfile.ZipFile(archive, "w") as payload:
            payload.writestr("manifest.json", f'{{"db_name": "{name}"}}')
            payload.writestr("dump.sql", "SELECT 1;\n")
    backup_id = str(uuid.uuid4())
    catalog = BackupCatalog(db_path=tmp_path / "catalog.sqlite3")
    catalog.start_download(
        backup_id,
        "https://example.test",
        "remote_test",
        "zip",
        True,
        archive,
    )
    catalog.success_download(backup_id, archive.name, archive.stat().st_size, "")
    project = _project(tmp_path)

    if variant == "valid":
        assert _catalogue_backup_preflight(
            catalog, _CatalogueRestoreSource(uuid.UUID(backup_id)), project
        ).id == uuid.UUID(backup_id)
    elif variant == "truncated":
        from odoo_instance_sdk.exceptions import BackupCorruptError

        with pytest.raises(BackupCorruptError):
            _catalogue_backup_preflight(
                catalog, _CatalogueRestoreSource(uuid.UUID(backup_id)), project
            )
    else:
        with pytest.raises(ConfigError, match=r"archive|database name"):
            _catalogue_backup_preflight(
                catalog, _CatalogueRestoreSource(uuid.UUID(backup_id)), project
            )
    catalog.close()


def test_catalogue_restore_uses_common_restore_stages_without_remote_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal.database_preparation import (
        ProjectRuntimeBinding,
        RestorePreflight,
        _CatalogueRestoreSource,
    )
    from odoo_instance_sdk.internal.dbprep import materialize as preparation

    source_config = tmp_path / "odoo.conf"
    source_config.write_text(
        "[options]\nhttp_interface = 127.0.0.1\nhttp_port = 8069\n"
        "db_name = source\nadmin_passwd = local-secret\n"
    )
    project = ProjectConfig(
        repository_root=tmp_path,
        source_config=source_config,
        default_source_database="old",
        test_instance=ConfigTestInstance(base_url="https://example.test", database="remote_test"),
    )
    backup = _backup(tmp_path, downloaded_at=FIXED_NOW)
    local = MagicMock()
    local.databases.names.return_value = ("source",)
    local.databases.exists.return_value = False
    cluster = MagicMock()
    preflight = RestorePreflight(
        project=project,
        project_id="project",
        source=None,
        source_config=source_config,
        local_instance=local,
        runtime=ProjectRuntimeBinding(
            python_executable="/usr/bin/python3",
            odoo_bin="/usr/bin/odoo-bin",
            runtime_cwd=tmp_path,
        ),
        postgres_cluster=cluster,
        target_database="restored_target",
        restore_source=_CatalogueRestoreSource(backup.id),
        catalogue_backup=backup,
    )

    @contextlib.contextmanager
    def fake_preflight(*_args: object, **_kwargs: object) -> Iterator[RestorePreflight]:
        yield preflight

    client = MagicMock()
    monkeypatch.setattr(preparation, "_restore_preflight", fake_preflight)
    monkeypatch.setattr(preparation, "_manifest_after_preparation", lambda *_args: project)
    monkeypatch.setattr(preparation, "write_manifest", MagicMock(), raising=False)

    result = preparation.prepare_restore(
        client,
        project,
        restore_source=_CatalogueRestoreSource(backup.id),
    )

    assert result.backup == backup
    assert result.source_git_branch == backup.source_git_branch
    assert result.default_switched is True
    client.instance.assert_not_called()
    local.databases.restore.assert_called_once_with(
        backup,
        "restored_target",
        copy=True,
        neutralize_database=True,
    )


def test_local_archive_restore_pipeline_consumes_zip_and_switches_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk import LocalArchiveRestoreSource
    from odoo_instance_sdk.internal.database_preparation import (
        ProjectRuntimeBinding,
        RestorePreflight,
        _LocalArchiveRestoreSource,
        capture_local_archive_restore,
    )
    from odoo_instance_sdk.internal.dbprep import materialize as preparation

    source_config = tmp_path / "odoo.conf"
    source_config.write_text(
        "[options]\nhttp_interface = 127.0.0.1\nhttp_port = 8069\n"
        "db_name = source\nadmin_passwd = local-secret\n"
    )
    archive_path = _local_archive(tmp_path / "caller-owned.zip")
    payload = capture_local_archive_restore(
        LocalArchiveRestoreSource(str(archive_path)),
        snapshot_directory=tmp_path / ".odcli" / "restore",
    )
    project = ProjectConfig(
        repository_root=tmp_path,
        source_config=source_config,
        default_source_database="old",
    )
    local = MagicMock()
    cluster = MagicMock()
    consumed: dict[str, bytes] = {}

    def consume_archive(
        received: object,
        target: str,
        *,
        copy: bool,
        neutralize_database: bool,
    ) -> None:
        assert received is payload
        assert target == "restored_target"
        assert copy is True
        assert neutralize_database is True
        with zipfile.ZipFile(payload.verified_snapshot_path) as archive:
            consumed["dump.sql"] = archive.read("dump.sql")
            consumed["filestore"] = archive.read("filestore/local_db/marker")

    local.databases._restore_local_archive.side_effect = consume_archive
    preflight = RestorePreflight(
        project=project,
        project_id="project",
        source=None,
        source_config=source_config,
        local_instance=local,
        runtime=ProjectRuntimeBinding(
            python_executable="/usr/bin/python3",
            odoo_bin="/usr/bin/odoo-bin",
            runtime_cwd=tmp_path,
        ),
        postgres_cluster=cluster,
        target_database="restored_target",
        restore_source=_LocalArchiveRestoreSource(Path(str(archive_path))),
        selected_restore=payload,
    )

    @contextlib.contextmanager
    def fake_preflight(*_args: object, **_kwargs: object) -> Iterator[RestorePreflight]:
        yield preflight

    client = MagicMock()
    write = MagicMock()
    monkeypatch.setattr(preparation, "_restore_preflight", fake_preflight)
    monkeypatch.setattr(preparation, "_manifest_after_preparation", lambda *_args: project)
    monkeypatch.setattr(preparation, "write_manifest", write, raising=False)

    result = preparation.prepare_restore(
        client,
        project,
        restore_source=LocalArchiveRestoreSource(str(archive_path)),
        selected_restore=payload,
    )

    assert result.backup is None
    assert result.restored_database == "restored_target"
    assert result.default_switched is True
    assert consumed == {"dump.sql": b"select 'local';\n", "filestore": b"local"}
    assert archive_path.exists()
    assert not payload.verified_snapshot_path.exists()
    assert not payload.dump_path.exists()
    local.databases._restore_local_archive.assert_called_once()
    client.get_catalog.assert_not_called()
    write.assert_called_once()


def test_local_archive_restore_vertical_flow_uses_real_preflight_transport_and_catalogue(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk import LocalArchiveRestoreSource, OdooClient, OdooClientConfig
    from odoo_instance_sdk.internal.dbprep import materialize as preparation
    from odoo_instance_sdk.internal.proc import PreparedProcess, ProcessResult, RecordingExecutor
    from odoo_instance_sdk.resources.postgres import PostgresCluster
    from odoo_instance_sdk.storage.backup_catalog import BackupCatalog
    from tests.fixtures.transport import make_response, patch_open_odoo_http_client

    source_config = git_repo / "odoo.conf"
    data_dir = git_repo / "restore-data"
    data_dir.mkdir()
    source_config.write_text(
        "[options]\n"
        "http_interface = 127.0.0.1\n"
        "http_port = 8069\n"
        "db_name = source\n"
        "admin_passwd = local-secret\n"
        "db_host = 127.0.0.1\n"
        "db_port = 5432\n"
        f"data_dir = {data_dir}\n"
    )
    python = git_repo / "python"
    python.write_text("#!/bin/sh\n")
    python.chmod(0o755)
    odoo_bin = git_repo / "odoo-bin"
    odoo_bin.write_text("#!/bin/sh\n")
    odoo_bin.chmod(0o755)
    archive_path = _local_archive(git_repo / "caller-owned.zip")
    expected_sha256 = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    project = ProjectConfig(
        repository_root=git_repo,
        python=python,
        odoo_bin=odoo_bin,
        source_config=source_config,
        default_source_database="old",
    )
    client = OdooClient(config=OdooClientConfig(executable="python3"))
    catalog = BackupCatalog(db_path=git_repo / "catalog.sqlite3")
    client._catalog = catalog
    cluster = SimpleNamespace(
        mode="external",
        ensure_running=MagicMock(),
        _restore_provenance=MagicMock(return_value=(None, None)),
        _ensure_running_steps=MagicMock(return_value=()),
    )
    monkeypatch.setattr(
        PostgresCluster,
        "_from_config",
        classmethod(lambda cls, *_args, **_kwargs: cluster),
    )
    monkeypatch.setattr(
        preparation,
        "_manifest_after_preparation",
        lambda _root, current: current,
    )
    monkeypatch.setattr(preparation, "write_manifest", MagicMock())

    def result_for(step: PreparedProcess) -> ProcessResult:
        prepared = cast("PreparedStep", step)
        stdout = str(git_repo) if prepared.step_id.endswith("toplevel") else ".git"
        return ProcessResult(
            argv=prepared.argv,
            returncode=0,
            stdout=stdout,
            stderr="",
            duration=0.0,
            cwd=prepared.cwd,
            environment=prepared.environment,
        )

    executor = RecordingExecutor(result_factory=result_for)
    http = MagicMock()
    list_calls = 0
    consumed: dict[str, bytes] = {}

    def post(url: str, *args: object, **kwargs: object) -> MagicMock:
        nonlocal list_calls
        del args
        if url.endswith("/list"):
            list_calls += 1
            names = ["source"] if list_calls <= 2 else ["source", "restored_target"]
            return make_response(json_data={"result": names})
        files = cast("dict[str, object]", kwargs["files"])
        upload = cast("tuple[str, object, str]", files["backup_file"])
        stream = cast("io.BufferedIOBase", upload[1])
        with zipfile.ZipFile(stream) as restored:
            consumed["dump.sql"] = restored.read("dump.sql")
            consumed["filestore"] = restored.read("filestore/local_db/marker")
        return make_response(json_data={"result": True})

    http.post.side_effect = post
    command = preparation.DatabasePreparationCoordinator(client).refresh_database_command(
        project,
        options=DatabaseRefreshOptions(restore=True),
        restore_source=LocalArchiveRestoreSource(str(archive_path)),
        target_database="restored_target",
        executor=executor,
    )
    with patch_open_odoo_http_client(http):
        result = command.run()

    assert result.backup is None
    assert result.restored_database == "restored_target"
    assert result.previous_default == "old"
    assert result.effective_default == "restored_target"
    assert consumed == {"dump.sql": b"select 'local';\n", "filestore": b"local"}
    assert catalog.list_backups() == []
    row = catalog._conn.execute(
        "SELECT backup_id, source_kind, source_sha256, data_directory "
        "FROM restores WHERE database_name = ?",
        ("restored_target",),
    ).fetchone()
    assert row is not None
    assert tuple(row) == (
        None,
        "local_archive",
        expected_sha256,
        str(git_repo / ".odcli" / "filestore"),
    )
    assert archive_path.exists()
    assert not list(git_repo.joinpath(".odcli", "restore").glob(".*"))
    catalog.close()


def test_pinned_http_download_reaches_remote_database_operation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal.dbprep import materialize as preparation

    project = ProjectConfig(
        repository_root=tmp_path,
        test_instance=ConfigTestInstance(
            base_url="http://example.test:8069",
            database="remote_test",
        ),
    )
    backup = _backup(tmp_path, downloaded_at=FIXED_NOW)
    client = MagicMock()
    client.instance.return_value.databases.backup.return_value = backup
    monkeypatch.setenv("ODCLI_TEST_MASTER_PASSWORD", "remote-secret")
    monkeypatch.setenv("ODCLI_TEST_INSTANCE_ORIGIN_PINS", "http://example.test:8069")
    monkeypatch.setattr(
        preparation, "canonical_project_identity", lambda _: (tmp_path, tmp_path, "repo")
    )
    monkeypatch.setattr(preparation, "exclusive_lock", lambda _: contextlib.nullcontext())

    result = preparation.prepare_download(client, project)

    assert result.backup == backup
    client.instance.assert_called_once_with(
        "http://example.test:8069", master_password="remote-secret"
    )
    client.instance.return_value.databases.backup.assert_called_once_with(
        "remote_test", source_git_branch=None, project_id="project_repo"
    )


def test_checkout_coalesces_fresh_result_under_preparation_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal.dbprep import materialize as preparation

    source = tmp_path / "odoo.conf"
    source.write_text(
        "[options]\nhttp_interface = 127.0.0.1\nhttp_port = 8069\n"
        "db_host = localhost\ndb_name = old\nadmin_passwd = local-secret\n"
    )
    project = ProjectConfig(
        repository_root=tmp_path,
        source_config=source,
        default_source_database="old",
        refresh_after_hours=1,
        test_instance=ConfigTestInstance(
            base_url="https://example.test", database="remote", git_branch="develop"
        ),
    )
    backup = _backup(tmp_path, downloaded_at=datetime.now(UTC))
    backup = Backup(
        id=backup.id,
        source_base_url=backup.source_base_url,
        database_name="remote",
        format=backup.format,
        filestore_requested=backup.filestore_requested,
        path=backup.path,
        filename=backup.filename,
        size_bytes=backup.size_bytes,
        sha256=backup.sha256,
        downloaded_at=backup.downloaded_at,
        source_git_branch="develop",
    )
    catalog = MagicMock()
    catalog.latest_restore.return_value = backup
    client = MagicMock()
    client.get_catalog.return_value = catalog
    monkeypatch.setattr(
        preparation,
        "_wait_for_preparation_lock",
        lambda *_args, **_kwargs: contextlib.nullcontext(),
    )
    monkeypatch.setattr(
        preparation, "canonical_project_identity", lambda _: (tmp_path, tmp_path, "repo")
    )
    monkeypatch.setenv("ODCLI_TEST_MASTER_PASSWORD", "remote-secret")

    result = preparation.prepare_restore(
        client,
        project,
        options=DatabaseRefreshOptions(restore=True),
        coalesce=True,
    )

    assert result.default_switched is False
    assert result.effective_default == "old"
    client.instance.assert_not_called()


def _compose_restore_tracking_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tracking: str
) -> tuple[Command[DatabasePreparationResult], RecordingExecutor, Path, str, MagicMock]:
    from odoo_instance_sdk.internal.proc import PreparedProcess, ProcessResult
    from odoo_instance_sdk.resources.postgres import PostgresCluster

    (tmp_path / ".git").mkdir()
    generated = tmp_path / ".odcli" / "odoo.conf"
    generated.parent.mkdir()
    original = (
        "[options]\ndb_name = old\nadmin_passwd = retained-secret\n"
        "db_host = 127.0.0.1\ndb_port = 5432\ndb_user = odoo\ndb_password = db-secret\n"
    )
    generated.write_text(original)
    observed: dict[str, object] = {}
    command, executor, _project_config, _backup_record, write = _production_restore_command(
        tmp_path, monkeypatch, observed=observed, reset_admin_password=False
    )
    cluster = PostgresCluster.from_project(tmp_path)
    cluster.password_file.parent.mkdir(parents=True, exist_ok=True)
    cluster.password_file.write_text("database-secret")
    original_factory = executor.result_factory
    assert original_factory is not None

    def result_for(prepared: PreparedProcess) -> ProcessResult:
        prepared = cast("PreparedStep", prepared)
        if prepared.step_id.startswith("database.prepare.default-switch.git."):
            toplevel = prepared.step_id.endswith("toplevel")
            return ProcessResult(
                argv=prepared.argv,
                returncode=0
                if toplevel or tracking == "tracked"
                else (1 if tracking == "untracked" else 128),
                stdout=str(tmp_path / "other" if tracking == "root-drift" else tmp_path)
                if toplevel
                else (".odcli/odoo.conf\n" if tracking == "tracked" else ""),
                stderr="index unavailable" if tracking == "git-error" else "",
                duration=0.0,
                cwd=prepared.cwd,
                environment=prepared.environment,
            )
        return cast("ProcessResult", original_factory(prepared))

    executor.result_factory = result_for
    assert executor.executed == []
    guards = [step for step in command.plan.process_steps if ".default-switch.git." in step.step_id]
    assert len(guards) == 2
    assert [step.argv for step in guards] == [
        ("git", "-C", str(generated.parent), "rev-parse", "--show-toplevel"),
        (
            "git",
            "-C",
            str(tmp_path),
            "ls-files",
            "--cached",
            "--error-unmatch",
            "--",
            ".odcli/odoo.conf",
        ),
    ]
    assert all(step.read_only for step in guards)
    return command, executor, generated, original, write


def test_compose_restore_checks_generated_config_tracking_in_captured_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal.odoo_config import parse_odoo_config

    command, executor, generated, _original, write = _compose_restore_tracking_case(
        tmp_path, monkeypatch, "untracked"
    )
    result = command.run()
    assert result.default_switched is True
    assert parse_odoo_config(generated)["db_name"] == result.restored_database
    assert parse_odoo_config(generated)["admin_passwd"] == "retained-secret"
    assert write.call_args.args[1].default_source_database == result.restored_database
    assert [
        step.step_id for step in executor.executed if ".default-switch.git." in step.step_id
    ] == [
        "database.prepare.default-switch.git.toplevel",
        "database.prepare.default-switch.git.tracked",
    ]


def test_compose_restore_checks_generated_config_tracking_in_captured_plan_tracked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    command, executor, generated, original, write = _compose_restore_tracking_case(
        tmp_path, monkeypatch, "tracked"
    )
    with pytest.raises(InstanceConfigurationError, match=r"tracked|tracking"):
        command.run()
    assert generated.read_text() == original
    write.assert_not_called()
    assert [
        step.step_id for step in executor.executed if ".default-switch.git." in step.step_id
    ] == [
        "database.prepare.default-switch.git.toplevel",
        "database.prepare.default-switch.git.tracked",
    ]


def test_compose_restore_checks_generated_config_tracking_in_captured_plan_git_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    command, executor, generated, original, write = _compose_restore_tracking_case(
        tmp_path, monkeypatch, "git-error"
    )
    with pytest.raises(InstanceConfigurationError, match=r"tracked|tracking"):
        command.run()
    assert generated.read_text() == original
    write.assert_not_called()
    assert [
        step.step_id for step in executor.executed if ".default-switch.git." in step.step_id
    ] == [
        "database.prepare.default-switch.git.toplevel",
        "database.prepare.default-switch.git.tracked",
    ]


def test_compose_restore_checks_generated_config_tracking_in_captured_plan_root_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    command, executor, generated, original, write = _compose_restore_tracking_case(
        tmp_path, monkeypatch, "root-drift"
    )
    with pytest.raises(InstanceConfigurationError, match=r"root|tracking"):
        command.run()
    assert generated.read_text() == original
    write.assert_not_called()
    assert [
        step.step_id for step in executor.executed if ".default-switch.git." in step.step_id
    ] == [
        "database.prepare.default-switch.git.toplevel",
    ]


def test_coalesced_compose_restore_skips_captured_default_publication_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from odoo_instance_sdk.internal.database_preparation import RestorePreflight
    from odoo_instance_sdk.internal.dbprep import materialize as preparation
    from odoo_instance_sdk.internal.dbprep.result_projection import coalesced_restore_result

    (tmp_path / ".git").mkdir()
    generated = tmp_path / ".odcli" / "odoo.conf"
    generated.parent.mkdir()
    content = "[options]\ndb_name = old\nadmin_passwd = local-secret\n"
    generated.write_text(content)
    command, executor, project, backup, write = _production_restore_command(tmp_path, monkeypatch)
    original = cast(
        "Callable[..., contextlib.AbstractContextManager[RestorePreflight]]",
        preparation._restore_preflight,
    )

    @contextlib.contextmanager
    def cached_preflight(*args: object, **kwargs: object) -> Iterator[RestorePreflight]:
        with original(*args, **kwargs) as preflight:
            assert preflight.source is not None
            result = coalesced_restore_result(
                backup, preflight.source, project, project_id=preflight.project_id
            )
            raise preparation._CoalescedRestore(result)
            yield preflight

    monkeypatch.setattr(preparation, "_restore_preflight", cached_preflight)
    result = command.run()

    assert result.default_switched is False
    assert result.effective_default == "old"
    assert generated.read_text() == content
    write.assert_not_called()
    assert len([s for s in command.plan.process_steps if ".default-switch.git." in s.step_id]) == 2
    assert not any(".default-switch.git." in s.step_id for s in executor.executed)
