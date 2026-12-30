from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from msgspec.structs import replace

from odoo_instance_sdk.exceptions import BackupCatalogError, ConfigError, InstanceConfigurationError
from odoo_instance_sdk.internal.applied_settings import LEGACY_UNKNOWN_APPLIED_SETTINGS_JSON
from odoo_instance_sdk.internal.proc import ProcessResult, RecordingExecutor
from odoo_instance_sdk.internal.repo_key import repo_key
from odoo_instance_sdk.models.backup import (
    DevelopmentEnvironment,
    EnvironmentCodeOwnership,
    EnvironmentDatabaseMode,
    EnvironmentState,
)
from odoo_instance_sdk.resources.environment import EnvironmentResource
from odoo_instance_sdk.resources.environment.checkout_filestore import verify_copy_filestore
from odoo_instance_sdk.resources.environment.neutralize13 import neutralization_sql
from odoo_instance_sdk.storage.backup_catalog import CopyJournalStage
from tests.unit.resources.test_environment_adoption_lifecycle import (
    _adoption_retained_backup,
    _record_backup,
)


def result(stdout: str = "", returncode: int = 0) -> ProcessResult:
    return ProcessResult(
        argv=(),
        returncode=returncode,
        stdout=stdout,
        stderr="",
        duration=0,
        cwd=None,
        environment=(),
    )


@pytest.mark.parametrize("entry", ["missing", "symlink", "directory", "traversal"])
def test_missing_manifest_never_allows_unsafe_entries(tmp_path, entry):
    data = tmp_path / "data"
    root = data / "filestore/copy/aa"
    root.mkdir(parents=True)
    name = "aa/" + "a" * 40
    target = root / ("a" * 40)
    if entry == "symlink":
        target.symlink_to(tmp_path / "absent")
    elif entry == "directory":
        target.mkdir()
    elif entry == "traversal":
        name = "../outside"
    probe = result(name.encode().hex())
    if entry == "missing":
        with pytest.raises(InstanceConfigurationError):
            verify_copy_filestore(probe, data, "copy")
        assert verify_copy_filestore(probe, data, "copy", allowed_missing=frozenset({name})) == (
            name,
        )
    else:
        with pytest.raises(InstanceConfigurationError):
            verify_copy_filestore(probe, data, "copy", allowed_missing=frozenset({name}))


@pytest.fixture
def recovery_setup(env_client, project_manifest, tmp_path, monkeypatch):
    from odoo_instance_sdk.internal.paths import get_environments_root
    from odoo_instance_sdk.resources.postgres import PostgresCluster

    cat = env_client.get_catalog()
    backup = _adoption_retained_backup(tmp_path)
    _record_backup(env_client, backup)
    ident = uuid.uuid4()
    common = project_manifest / ".git"
    artifact = get_environments_root() / repo_key(project_manifest, common) / str(ident)
    artifact.mkdir(parents=True)
    cfg = artifact / "odoo.conf"
    data = project_manifest / ".odcli/filestore"
    (data / "filestore/copy").mkdir(parents=True)
    cfg.write_text(
        f"[options]\ndb_host=127.0.0.1\ndb_port=5432\ndb_user=odoo\ndb_password=private-value\ndb_name=copy\nhttp_interface=127.0.0.1\nhttp_port=8123\ndata_dir={data}\n"
    )
    env = DevelopmentEnvironment(
        id=ident,
        name="copy",
        repository_root=str(project_manifest),
        git_common_dir=str(common),
        branch="main",
        base_ref="main",
        worktree_path=str(project_manifest),
        generated_config_path=str(cfg),
        python_environment_path="/usr/bin/python",
        python_environment_owned=False,
        dependency_lock_path=str(artifact / "requirements.lock"),
        http_interface="127.0.0.1",
        http_port=8123,
        db_mode=EnvironmentDatabaseMode.COPY,
        source_db_name="source",
        target_db_name="copy",
        backup_id=backup.id,
        state=EnvironmentState.CLEANUP_FAILED,
        created_at=datetime.now(UTC),
        project_id=f"project_{repo_key(project_manifest, common)}",
        checkout_repository_root=str(project_manifest),
        checkout_git_common_dir=str(common),
        checkout_commit_sha="a" * 40,
        code_ownership=EnvironmentCodeOwnership.CALLER_OWNED,
        artifact_root=str(artifact),
        adoption_input_fingerprint="captured",
    )
    cat._register_project(f"project_{repo_key(project_manifest, common)}", project_manifest, common)
    cat.create_environment(
        {
            "id": str(ident),
            "name": "copy",
            "repository_root": str(project_manifest),
            "git_common_dir": str(common),
            "branch": "main",
            "base_ref": "main",
            "worktree_path": str(project_manifest),
            "generated_config_path": str(cfg),
            "python_environment_path": "/usr/bin/python",
            "python_environment_owned": False,
            "dependency_lock_path": env.dependency_lock_path,
            "db_mode": "copy",
            "source_db_name": "source",
            "target_db_name": "copy",
            "backup_id": str(backup.id),
            "runtime_json": "{}",
            "state": "cleanup_failed",
            "created_at": env.created_at.isoformat(),
            "project_id": f"project_{repo_key(project_manifest, common)}",
            "checkout_repository_root": str(project_manifest),
            "checkout_git_common_dir": str(common),
            "checkout_commit_sha": "a" * 40,
            "code_ownership": "caller_owned",
            "artifact_root": str(artifact),
            "adoption_input_fingerprint": "captured",
        }
    )
    cat.upsert_copy_journal(
        str(ident),
        target_database="copy",
        db_host="127.0.0.1",
        db_port=5432,
        db_user="odoo",
        backup_id=str(backup.id),
        stage=CopyJournalStage.RESTORE_PENDING,
        backup_ownership="borrowed",
    )
    cat.record_restore("127.0.0.1", 5432, "copy", str(backup.id), database_oid=1234)
    cluster = SimpleNamespace(
        endpoint_host="127.0.0.1",
        endpoint_port=5432,
        owned=False,
        _project_id=repo_key(project_manifest, common),
        _repository_root=project_manifest,
    )
    monkeypatch.setattr(PostgresCluster, "from_project", lambda *args, **kwargs: cluster)
    monkeypatch.setattr(EnvironmentResource, "get", lambda self, selector: env)
    executor = RecordingExecutor(
        results={
            "recover.git.head": result("a" * 40),
            "recover.git.branch": result("main"),
            "recover.git.common": result(str(common)),
            "recover.identity": result("1234"),
            "recover.verify": result("true\n0\n0\n"),
        }
    )
    return env_client.environments, env, cat, executor, cfg


def test_recovery_preview_failure_and_repeat_preserve_database(recovery_setup, project_manifest):
    resource, env, cat, executor, _cfg = recovery_setup
    command = resource.recover_command(
        str(env.id), project=project_manifest, expected_commit="a" * 40, executor=executor
    )
    assert not executor.executed
    assert "private-value" not in repr(command.plan)
    value = command.run()
    assert value["neutralized"] is True
    assert cat.get_environment(str(env.id))["state"] == "ready"
    assert cat.get_copy_journal(str(env.id))["stage"] == "restored"
    assert not any("drop" in s.step_id for s in executor.executed)
    with pytest.raises(ConfigError, match="snapshot changed"):
        command.run()


def test_finalize_recovery_rejects_missing_journal_without_mutating_environment(recovery_setup):
    _resource, env, cat, _executor, _cfg = recovery_setup
    environment_id = str(env.id)
    cat._conn.execute(
        "DELETE FROM environment_copy_journal WHERE environment_id=?", (environment_id,)
    )
    cat._conn.commit()
    events_before = cat._conn.execute(
        "SELECT COUNT(*) FROM environment_events WHERE environment_id=?", (environment_id,)
    ).fetchone()[0]

    with pytest.raises(BackupCatalogError, match="COPY recovery journal changed"):
        cat._finalize_environment_recovery(
            environment_id,
            LEGACY_UNKNOWN_APPLIED_SETTINGS_JSON,
            "{}",
            expected_state=env.state.value,
        )

    assert cat.get_environment(environment_id)["state"] == "cleanup_failed"
    assert cat.get_copy_journal(environment_id) is None
    assert (
        cat._conn.execute(
            "SELECT COUNT(*) FROM environment_events WHERE environment_id=?", (environment_id,)
        ).fetchone()[0]
        == events_before
    )


def test_finalize_recovery_rejects_stale_registration_without_mutating_environment(recovery_setup):
    _resource, env, cat, _executor, _cfg = recovery_setup
    environment_id = str(env.id)
    events_before = cat._conn.execute(
        "SELECT COUNT(*) FROM environment_events WHERE environment_id=?", (environment_id,)
    ).fetchone()[0]

    with pytest.raises(BackupCatalogError, match="COPY recovery registration changed"):
        cat._finalize_environment_recovery(
            environment_id,
            LEGACY_UNKNOWN_APPLIED_SETTINGS_JSON,
            "{}",
            expected_state="ready",
        )

    assert cat.get_environment(environment_id)["state"] == "cleanup_failed"
    assert cat.get_copy_journal(environment_id)["stage"] == CopyJournalStage.RESTORE_PENDING.value
    assert (
        cat._conn.execute(
            "SELECT COUNT(*) FROM environment_events WHERE environment_id=?", (environment_id,)
        ).fetchone()[0]
        == events_before
    )


@pytest.mark.parametrize(
    "failure",
    ["oid", "neutralize", "verify", "config", "dirty", "primary", "runtime", "new-missing"],
)
def test_recovery_refuses_drift_and_never_publishes_ready(
    recovery_setup, project_manifest, monkeypatch, failure
):
    resource, env, cat, executor, cfg = recovery_setup
    if failure == "primary":
        monkeypatch.setattr(
            EnvironmentResource, "get", lambda *args: replace(env, target_db_name="source")
        )
        with pytest.raises(ConfigError, match="isolated"):
            resource.recover_command(
                str(env.id), project=project_manifest, expected_commit="a" * 40, executor=executor
            )
        return
    command = resource.recover_command(
        str(env.id), project=project_manifest, expected_commit="a" * 40, executor=executor
    )
    if failure == "oid":
        executor.results["recover.identity"] = result("999")
    elif failure == "neutralize":
        executor.results["recover.neutralize"] = result(returncode=1)
    elif failure == "verify":
        executor.results["recover.verify"] = result("false\n0\n0\n")
    elif failure == "dirty":
        executor.results["recover.git.status"] = result(" M tracked.py")
    elif failure == "config":
        cfg.write_text(cfg.read_text().replace("http_port=8123", "http_port=9999"))
    elif failure == "runtime":
        monkeypatch.setattr(type(cat), "get_environment_runtime", lambda *args: {"pid": 123})
    elif failure == "new-missing":
        executor.results["recover.attachments"] = result(("aa/" + "a" * 40).encode().hex())
    with pytest.raises((ConfigError, InstanceConfigurationError)):
        command.run()
    assert cat.get_environment(str(env.id))["state"] == "cleanup_failed"
    assert cat.get_copy_journal(str(env.id))["stage"] == "restore_pending"


def test_neutralization_requires_identity_and_disables_before_marker():
    sql = neutralization_sql("copy", 1234, "odoo13_extended")
    assert "current_database() <> 'copy'" in sql and "<> 1234" in sql
    assert sql.index("UPDATE public.ir_cron") < sql.index(
        "VALUES ('database.is_neutralized','true')"
    )
    assert "UPDATE public.sms_provider" in sql and "bcrm.lime_survey_url" in sql
    assert "DROP " not in sql and "DELETE " not in sql
    with pytest.raises(ConfigError):
        neutralization_sql("copy'; drop database source;--", 1234, "odoo13")
