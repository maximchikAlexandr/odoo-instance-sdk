from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Callable
from pathlib import Path

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from alembic.util.exc import CommandError

import odoo_instance_sdk.storage.catalog_migrate as catalog_migrate
from odoo_instance_sdk.exceptions import BackupCatalogError
from odoo_instance_sdk.execution import JsonValue
from odoo_instance_sdk.internal.applied_settings import (
    LEGACY_UNKNOWN_APPLIED_SETTINGS_JSON,
    encode_applied_settings,
)
from odoo_instance_sdk.internal.repo_key import repo_key
from odoo_instance_sdk.storage.backup_catalog import BackupCatalog
from odoo_instance_sdk.storage.catalog_migrate import (
    CATALOG_REVISION,
    _alembic_config,
    _assert_single_head,
    _check_expressions,
    _ddl_fingerprint,
    _generated_column_definitions,
    _historical_ddl_fingerprint,
    _is_pre_project_ownership_schema,
    _normalize_ddl_sql,
    _repair_known_v16_catalog,
    assert_schema_metadata_matches_revision,
    catalog_revision,
    ensure_catalog_migrated,
    verify_schema_equivalence,
)
from odoo_instance_sdk.storage.catalog_schema import CATALOG_INDEXES, CATALOG_TABLES
from tests.unit.monitor_support import make_env
from tests.unit.storage.catalog_alpha_fixture import write_alpha_catalog

V16_CATALOG_FIXTURE = Path(__file__).parents[2] / "fixtures" / "catalog_v16.sql"
V15_CATALOG_FIXTURE = Path(__file__).parents[2] / "fixtures" / "catalog_v15.sql"
PRE_SOURCE_NEUTRAL_CATALOG_FIXTURE = (
    Path(__file__).parents[2] / "fixtures" / "catalog_pre_source_neutral.sql"
)
MAIN_0016_CATALOG_FIXTURE = """
-- DDL captured from alembic upgrade head at main 339bbd15e7e576c83e570cb1ad5c24440ed92ecc.
-- Only tables touched by 0017 are included; alembic_version records the real 0016 head.
CREATE TABLE alembic_version (
    version_num VARCHAR(32) NOT NULL PRIMARY KEY
);
INSERT INTO alembic_version VALUES ('0016');
CREATE TABLE environments (
    id TEXT NOT NULL, name TEXT NOT NULL, repository_root TEXT NOT NULL,
    git_common_dir TEXT NOT NULL, branch TEXT NOT NULL, base_ref TEXT NOT NULL,
    worktree_path TEXT NOT NULL, generated_config_path TEXT NOT NULL,
    python_environment_path TEXT NOT NULL, python_environment_owned INTEGER NOT NULL,
    dependency_lock_path TEXT NOT NULL, db_mode TEXT NOT NULL, source_db_name TEXT,
    target_db_name TEXT, backup_id TEXT, runtime_json TEXT NOT NULL, state TEXT NOT NULL,
    created_at TEXT NOT NULL, last_used_at TEXT, removed_at TEXT, last_error TEXT,
    recovery_json TEXT, project_id TEXT, checkout_repository_root TEXT,
    checkout_git_common_dir TEXT, checkout_commit_sha TEXT,
    code_ownership TEXT DEFAULT 'unknown' NOT NULL
        CHECK (code_ownership IN ('sdk_owned', 'caller_owned', 'unknown')),
    artifact_root TEXT, adoption_input_fingerprint TEXT,
    applied_settings_json TEXT DEFAULT '{"components":{"addons":{"status":"unknown"},"dependencies":{"status":"unknown"},"git":{"status":"unknown"},"odoo":{"status":"unknown"},"python":{"status":"unknown"}},"version":1}' NOT NULL,
    db_copy_strategy TEXT, target_filestore_path TEXT, PRIMARY KEY (id),
    FOREIGN KEY(backup_id) REFERENCES backups (id),
    FOREIGN KEY(project_id) REFERENCES projects (project_id)
);
CREATE TABLE restores (
    sequence INTEGER NOT NULL, db_host TEXT NOT NULL, db_port INTEGER NOT NULL,
    database_name TEXT NOT NULL, backup_id TEXT,
    source_kind TEXT NOT NULL CHECK (source_kind IN ('catalogue', 'local_archive')),
    source_sha256 TEXT, restored_at TEXT NOT NULL, cluster_id TEXT, data_directory TEXT,
    state TEXT DEFAULT 'complete' NOT NULL CHECK (state IN ('complete', 'incomplete')),
    database_oid INTEGER, PRIMARY KEY (sequence),
    CHECK (
        (source_kind = 'catalogue' AND backup_id IS NOT NULL AND source_sha256 IS NULL)
        OR (source_kind = 'local_archive' AND backup_id IS NULL AND source_sha256 IS NOT NULL
            AND length(source_sha256) = 64 AND source_sha256 NOT GLOB '*[^0-9a-f]*')
    ),
    FOREIGN KEY(backup_id) REFERENCES backups (id)
);
"""
FEATURE_0016_CATALOG_FIXTURE = """
-- DDL captured from alembic upgrade head at feature da77d09c386e796e9946a6ba753e67b9f2e7d6ac.
-- Only tables touched by 0017 are included; alembic_version records the real 0016 head.
CREATE TABLE alembic_version (
    version_num VARCHAR(32) NOT NULL PRIMARY KEY
);
INSERT INTO alembic_version VALUES ('0016');
CREATE TABLE environments (
    id TEXT NOT NULL, name TEXT NOT NULL, repository_root TEXT NOT NULL,
    git_common_dir TEXT NOT NULL, branch TEXT NOT NULL, base_ref TEXT NOT NULL,
    worktree_path TEXT NOT NULL, generated_config_path TEXT NOT NULL,
    python_environment_path TEXT NOT NULL, python_environment_owned INTEGER NOT NULL,
    dependency_lock_path TEXT NOT NULL, db_mode TEXT NOT NULL, source_db_name TEXT,
    target_db_name TEXT, backup_id TEXT, runtime_json TEXT NOT NULL, state TEXT NOT NULL,
    created_at TEXT NOT NULL, last_used_at TEXT, removed_at TEXT, last_error TEXT,
    recovery_json TEXT, project_id TEXT, checkout_repository_root TEXT,
    checkout_git_common_dir TEXT, checkout_commit_sha TEXT,
    code_ownership TEXT DEFAULT 'unknown' NOT NULL
        CHECK (code_ownership IN ('sdk_owned', 'caller_owned', 'unknown')),
    artifact_root TEXT, adoption_input_fingerprint TEXT,
    applied_settings_json TEXT DEFAULT '{"components":{"addons":{"status":"unknown"},"dependencies":{"status":"unknown"},"git":{"status":"unknown"},"odoo":{"status":"unknown"},"python":{"status":"unknown"}},"version":1}' NOT NULL,
    PRIMARY KEY (id), FOREIGN KEY(backup_id) REFERENCES backups (id),
    FOREIGN KEY(project_id) REFERENCES projects (project_id)
);
CREATE TABLE restores (
    sequence INTEGER NOT NULL, db_host TEXT NOT NULL, db_port INTEGER NOT NULL,
    database_name TEXT NOT NULL, backup_id TEXT,
    source_kind TEXT NOT NULL CHECK (source_kind IN ('catalogue', 'local_archive')),
    source_sha256 TEXT, restored_at TEXT NOT NULL, cluster_id TEXT, data_directory TEXT,
    state TEXT DEFAULT 'complete' NOT NULL CHECK (state IN ('complete', 'incomplete')),
    database_oid INTEGER,
    post_restore_checkpoint TEXT
        CHECK (post_restore_checkpoint IN ('reset_pending', 'reset_complete', 'reset_not_requested')),
    PRIMARY KEY (sequence),
    CHECK (
        (source_kind = 'catalogue' AND backup_id IS NOT NULL AND source_sha256 IS NULL)
        OR (source_kind = 'local_archive' AND backup_id IS NULL AND source_sha256 IS NOT NULL
            AND length(source_sha256) = 64 AND source_sha256 NOT GLOB '*[^0-9a-f]*')
    ),
    FOREIGN KEY(backup_id) REFERENCES backups (id)
);
"""


def _load_historical_catalog_fixture(db: Path, fixture: str) -> None:
    with sqlite3.connect(str(db)) as conn:
        conn.executescript(fixture)


def _assert_current_revision(conn: sqlite3.Connection) -> None:
    assert catalog_revision(conn) == CATALOG_REVISION


def test_runtime_launch_identity_migration_is_idempotent_and_reversible(
    tmp_path: Path,
) -> None:
    db = tmp_path / "catalog.sqlite3"
    config = _alembic_config(db)
    command.upgrade(config, "head")
    conn = sqlite3.connect(str(db))
    assert "launch_identity_json" in {row[1] for row in conn.execute("PRAGMA table_info(runtime)")}
    command.upgrade(config, "head")
    command.downgrade(config, "0003")
    assert "launch_identity_json" not in {
        row[1] for row in conn.execute("PRAGMA table_info(runtime)")
    }
    conn.close()


def test_fresh_catalog_reaches_single_current_head_with_both_0016_changes(
    tmp_path: Path,
) -> None:
    db = tmp_path / "catalog-current-head.sqlite3"
    config = _alembic_config(db)

    assert ScriptDirectory.from_config(config).get_heads() == ["0017"]
    command.upgrade(config, "head")

    with sqlite3.connect(str(db)) as conn:
        assert catalog_revision(conn) == "0017"
        environment_columns = {row[1] for row in conn.execute("PRAGMA table_info(environments)")}
        restore_columns = {row[1] for row in conn.execute("PRAGMA table_info(restores)")}
    assert {"db_copy_strategy", "target_filestore_path"} <= environment_columns
    assert "post_restore_checkpoint" in restore_columns


def test_template_clone_migration_0015_to_0016_preserves_rows_and_blocks_downgrade(
    tmp_path: Path,
) -> None:
    db = tmp_path / "catalog-template-clone.sqlite3"
    config = _alembic_config(db)
    command.upgrade(config, "0015")
    conn = sqlite3.connect(str(db))
    conn.executemany(
        "INSERT INTO environments "
        "(id, name, repository_root, git_common_dir, branch, base_ref, worktree_path, "
        "generated_config_path, python_environment_path, python_environment_owned, "
        "dependency_lock_path, db_mode, runtime_json, state, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            (
                "shared-env",
                "shared",
                "/repo",
                "/repo/.git",
                "main",
                "main",
                "/wt",
                "/wt/odoo.conf",
                "/venv",
                0,
                "/lock",
                "shared",
                "{}",
                "ready",
                "2026-11-16",
            ),
            (
                "copy-env",
                "copy",
                "/repo",
                "/repo/.git",
                "copy",
                "main",
                "/wt-copy",
                "/wt-copy/odoo.conf",
                "/venv",
                0,
                "/lock",
                "copy",
                "{}",
                "ready",
                "2026-11-16",
            ),
        ),
    )
    conn.commit()
    conn.close()

    command.upgrade(config, "0016")
    conn = sqlite3.connect(str(db))
    assert conn.execute(
        "SELECT db_copy_strategy, target_filestore_path FROM environments WHERE id='shared-env'"
    ).fetchone() == (None, None)
    assert conn.execute(
        "SELECT db_copy_strategy, target_filestore_path FROM environments WHERE id='copy-env'"
    ).fetchone() == ("backup", None)
    conn.execute(
        "UPDATE environments SET db_copy_strategy='template', "
        "target_filestore_path='/data/filestore/beta' WHERE id='copy-env'"
    )
    conn.commit()
    conn.close()
    with pytest.raises(RuntimeError, match="cannot downgrade while a template environment exists"):
        command.downgrade(config, "0015")

    conn = sqlite3.connect(str(db))
    conn.execute("UPDATE environments SET db_copy_strategy='backup' WHERE id='copy-env'")
    conn.commit()
    conn.close()
    command.downgrade(config, "0015")
    conn = sqlite3.connect(str(db))
    names = {row[1] for row in conn.execute("PRAGMA table_info(environments)")}
    assert "db_copy_strategy" not in names
    assert "target_filestore_path" not in names
    assert (
        conn.execute("SELECT db_mode FROM environments WHERE id='copy-env'").fetchone()[0] == "copy"
    )
    conn.close()
    command.upgrade(config, "head")
    conn = sqlite3.connect(str(db))
    verify_schema_equivalence(conn)
    assert catalog_revision(conn) == CATALOG_REVISION == "0017"
    assert "post_restore_checkpoint" in {
        row[1] for row in conn.execute("PRAGMA table_info(restores)")
    }
    conn.close()


def test_main_0016_catalog_upgrades_to_post_restore_0017(tmp_path: Path) -> None:
    db = tmp_path / "catalog-main-0016.sqlite3"
    config = _alembic_config(db)
    _load_historical_catalog_fixture(db, MAIN_0016_CATALOG_FIXTURE)
    with sqlite3.connect(str(db)) as conn:
        conn.execute(
            "INSERT INTO restores "
            "(db_host,db_port,database_name,backup_id,source_kind,source_sha256,restored_at) "
            "VALUES ('localhost',5432,'main-legacy',NULL,'local_archive',?,'before')",
            ("d" * 64,),
        )
        environment_columns = {row[1] for row in conn.execute("PRAGMA table_info(environments)")}
        restore_columns = {row[1] for row in conn.execute("PRAGMA table_info(restores)")}

        assert catalog_revision(conn) == "0016"
        assert {"db_copy_strategy", "target_filestore_path"} <= environment_columns
        assert "post_restore_checkpoint" not in restore_columns
        assert conn.execute("SELECT database_name,source_kind FROM restores").fetchone() == (
            "main-legacy",
            "local_archive",
        )

    command.upgrade(config, "head")

    with sqlite3.connect(str(db)) as conn:
        assert catalog_revision(conn) == CATALOG_REVISION == "0017"
        assert "post_restore_checkpoint" in {
            row[1] for row in conn.execute("PRAGMA table_info(restores)")
        }
        assert conn.execute(
            "SELECT state,post_restore_checkpoint FROM restores WHERE database_name='main-legacy'"
        ).fetchone() == ("complete", None)


def test_catalog_settings_migration_0014_to_0015_is_reversible_and_preserves_rows(
    tmp_path: Path,
) -> None:
    db = tmp_path / "catalog-settings-round-trip.sqlite3"
    config = _alembic_config(db)
    command.upgrade(config, "0014")
    conn = sqlite3.connect(str(db))
    conn.execute(
        "INSERT INTO backups "
        "(id, source_base_url, database_name, format, filestore_requested, state, started_at) "
        "VALUES ('existing-backup', 'https://example.test', 'existing', 'zip', 0, 'available', '2026-10-26T00:00:00+00:00')"
    )
    conn.commit()
    before = tuple(conn.execute("SELECT * FROM backups"))
    conn.close()

    command.upgrade(config, "0015")
    conn = sqlite3.connect(str(db))
    conn.execute(
        "INSERT INTO settings(key,value_json,revision,created_at,updated_at) "
        "VALUES ('feature.enabled','true',1,'created','updated')"
    )
    conn.commit()
    assert conn.execute("SELECT key,value_json FROM settings").fetchall() == [
        ("feature.enabled", "true")
    ]
    conn.close()

    command.downgrade(config, "0014")
    conn = sqlite3.connect(str(db))
    assert tuple(conn.execute("SELECT * FROM backups")) == before
    assert "settings" not in {
        row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert catalog_revision(conn) == "0014"
    conn.close()


def test_post_restore_checkpoint_migration_preserves_existing_bindings_as_null(
    tmp_path: Path,
) -> None:
    db = tmp_path / "post-restore-checkpoint.sqlite3"
    config = _alembic_config(db)
    command.upgrade(config, "0015")
    conn = sqlite3.connect(str(db))
    conn.execute(
        "INSERT INTO restores "
        "(db_host,db_port,database_name,backup_id,source_kind,source_sha256,restored_at,"
        "cluster_id,data_directory,state,database_oid) "
        "VALUES ('localhost',5432,'legacy',NULL,'local_archive',?, 'before',NULL,NULL,"
        "'incomplete',NULL)",
        ("d" * 64,),
    )
    conn.commit()
    conn.close()

    command.upgrade(config, "head")
    conn = sqlite3.connect(str(db))
    assert catalog_revision(conn) == CATALOG_REVISION == "0017"
    assert conn.execute(
        "SELECT state,post_restore_checkpoint FROM restores WHERE database_name='legacy'"
    ).fetchone() == ("incomplete", None)
    assert {"db_copy_strategy", "target_filestore_path"} <= {
        row[1] for row in conn.execute("PRAGMA table_info(environments)")
    }
    conn.close()

    command.downgrade(config, "0016")
    conn = sqlite3.connect(str(db))
    assert "post_restore_checkpoint" in {
        row[1] for row in conn.execute("PRAGMA table_info(restores)")
    }
    assert conn.execute(
        "SELECT state,post_restore_checkpoint FROM restores WHERE database_name='legacy'"
    ).fetchone() == ("incomplete", None)
    assert {"db_copy_strategy", "target_filestore_path"} <= {
        row[1] for row in conn.execute("PRAGMA table_info(environments)")
    }
    conn.close()


def test_published_feature_0016_catalog_upgrades_without_losing_checkpoint_or_clone_state(
    tmp_path: Path,
) -> None:
    db = tmp_path / "catalog-published-feature-0016.sqlite3"
    config = _alembic_config(db)
    _load_historical_catalog_fixture(db, FEATURE_0016_CATALOG_FIXTURE)
    with sqlite3.connect(str(db)) as conn:
        conn.execute(
            "INSERT INTO environments "
            "(id, name, repository_root, git_common_dir, branch, base_ref, worktree_path, "
            "generated_config_path, python_environment_path, python_environment_owned, "
            "dependency_lock_path, db_mode, runtime_json, state, created_at) "
            "VALUES ('copy-env', 'copy', '/repo', '/repo/.git', 'copy', 'main', '/wt', "
            "'/wt/odoo.conf', '/venv', 0, '/lock', 'copy', '{}', 'ready', '2026-11-16')"
        )
        conn.execute(
            "INSERT INTO restores "
            "(db_host,db_port,database_name,backup_id,source_kind,source_sha256,restored_at,"
            "cluster_id,data_directory,state,database_oid,post_restore_checkpoint) "
            "VALUES ('localhost',5432,'legacy-feature',NULL,'local_archive',?,'before',NULL,NULL,"
            "'incomplete',NULL,'reset_complete')",
            ("d" * 64,),
        )
        environment_columns = {row[1] for row in conn.execute("PRAGMA table_info(environments)")}
        restore_columns = {row[1] for row in conn.execute("PRAGMA table_info(restores)")}
        assert catalog_revision(conn) == "0016"
        assert not {"db_copy_strategy", "target_filestore_path"} & environment_columns
        assert "post_restore_checkpoint" in restore_columns
        assert conn.execute(
            "SELECT state,post_restore_checkpoint FROM restores WHERE database_name='legacy-feature'"
        ).fetchone() == ("incomplete", "reset_complete")

    command.upgrade(config, "head")

    with sqlite3.connect(str(db)) as conn:
        assert catalog_revision(conn) == CATALOG_REVISION == "0017"
        assert conn.execute(
            "SELECT db_copy_strategy, target_filestore_path FROM environments WHERE id='copy-env'"
        ).fetchone() == ("backup", None)
        assert conn.execute(
            "SELECT post_restore_checkpoint FROM restores WHERE database_name='legacy-feature'"
        ).fetchone() == ("reset_complete",)


def test_restore_state_migration_backfills_and_downgrades_to_legacy_shape(
    tmp_path: Path,
) -> None:
    db = tmp_path / "restore-state.sqlite3"
    config = _alembic_config(db)
    command.upgrade(config, "0004")
    conn = sqlite3.connect(str(db))
    conn.execute(
        "INSERT INTO backups "
        "(id, source_base_url, database_name, format, filestore_requested, state, started_at) "
        "VALUES ('backup', 'https://example.test', 'source', 'zip', 0, 'available', datetime('now'))"
    )
    conn.execute(
        "INSERT INTO restores "
        "(db_host, db_port, database_name, backup_id, source_kind, restored_at) "
        "VALUES ('localhost', 5432, 'target', 'backup', 'catalogue', datetime('now'))"
    )
    conn.commit()
    conn.close()

    command.upgrade(config, "head")
    conn = sqlite3.connect(str(db))
    assert conn.execute("SELECT state FROM restores").fetchone()[0] == "complete"
    conn.execute("UPDATE restores SET state='incomplete'")
    conn.commit()
    command.downgrade(config, "0004")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(restores)")}
    assert "state" not in columns
    assert conn.execute(
        "SELECT db_host, db_port, database_name, backup_id, source_kind FROM restores"
    ).fetchone() == ("localhost", 5432, "target", "backup", "catalogue")
    conn.close()


def test_legacy_0002_runtime_row_upgrades_with_null_launch_identity(
    tmp_path: Path,
) -> None:
    db = tmp_path / "catalog.sqlite3"
    config = _alembic_config(db)
    command.upgrade(config, "head")
    command.downgrade(config, "0003")

    conn = sqlite3.connect(str(db))
    assert "launch_identity_json" not in {
        row[1] for row in conn.execute("PRAGMA table_info(runtime)")
    }
    conn.execute(
        """INSERT INTO runtime
           (owner_kind, owner_id, root_pid, create_time, started_at, checkout_branch,
            commit_sha, http_url, http_port, database_name, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            "environment",
            "legacy-environment",
            4242,
            12.5,
            "2026-01-01T00:00:00+00:00",
            "main",
            "abc123",
            "http://127.0.0.1:8069",
            8069,
            "mydb",
            "2026-01-01T00:00:00+00:00",
        ),
    )
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM runtime").fetchone()[0] == 1
    conn.close()

    command.upgrade(config, "head")

    conn = sqlite3.connect(str(db))
    assert catalog_revision(conn) == CATALOG_REVISION
    assert (
        conn.execute(
            "SELECT launch_identity_json FROM runtime WHERE owner_id = ?",
            ("legacy-environment",),
        ).fetchone()[0]
        is None
    )
    conn.close()


def test_fresh_install_creates_current_schema_directly(tmp_path: Path) -> None:
    durable = tmp_path / "catalog.sqlite3"
    catalog = BackupCatalog(db_path=durable)
    _assert_current_revision(catalog._conn)
    backup_columns = {row[1] for row in catalog._conn.execute("PRAGMA table_info(backups)")}
    assert "source_git_branch" in backup_columns
    assert "project_id" in backup_columns
    environment_columns = {
        row[1] for row in catalog._conn.execute("PRAGMA table_info(environments)")
    }
    assert "applied_settings_json" in environment_columns
    assert "recovery_json" in environment_columns
    tables = {
        row[0] for row in catalog._conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert set(CATALOG_TABLES) <= tables
    assert "runtime" in tables
    for child_table in ("environment_events", "environment_copy_journal"):
        environment_foreign_keys = {
            (foreign_key[3], foreign_key[2], foreign_key[4])
            for foreign_key in catalog._conn.execute(f"PRAGMA foreign_key_list({child_table})")
        }
        assert ("environment_id", "environments", "id") in environment_foreign_keys
    indexes = {row[1] for row in catalog._conn.execute("PRAGMA index_list(backups)")}
    assert "backups_point_order_idx" in indexes
    catalog.close()


def _downgrade_to_stamped_0012(db: Path) -> None:
    command.downgrade(_alembic_config(db), "0012")
    with sqlite3.connect(str(db)) as conn:
        conn.execute("ALTER TABLE projects DROP COLUMN purge_completed_at")
        conn.commit()


def _downgrade_to_stamped_0013(db: Path) -> None:
    command.downgrade(_alembic_config(db), "0013")


def _assert_0012_predecessor_schema(conn: sqlite3.Connection) -> None:
    assert "purge_completed_at" not in {
        row[1] for row in conn.execute("PRAGMA table_info(projects)")
    }


def _assert_0013_predecessor_schema(conn: sqlite3.Connection) -> None:
    assert "purge_completed_at" in {row[1] for row in conn.execute("PRAGMA table_info(projects)")}


def _assert_backup_catalog_opens_stamped_purge_predecessor_without_losing_rows(
    tmp_path: Path,
    *,
    predecessor: str,
    prepare_predecessor: Callable[[Path], None],
    assert_predecessor_schema: Callable[[sqlite3.Connection], None],
) -> None:
    db = tmp_path / f"catalog-{predecessor}.sqlite3"
    root = tmp_path / "registered-project"
    root.mkdir()
    common = root / ".git"
    project_id = f"project_{repo_key(root, common)}"
    catalog = BackupCatalog(db_path=db)
    catalog._register_project(project_id, root, common)
    catalog.create_environment(
        {
            "id": "preserved-environment",
            "name": "preserved-environment",
            "repository_root": str(root),
            "git_common_dir": str(common),
            "branch": "main",
            "base_ref": "HEAD",
            "worktree_path": str(root / "worktree"),
            "generated_config_path": str(root / "odoo.conf"),
            "python_environment_path": str(root / ".venv"),
            "python_environment_owned": False,
            "dependency_lock_path": str(root / "requirements.lock"),
            "db_mode": "shared",
            "runtime_json": "{}",
            "state": "ready",
            "created_at": "2026-01-01T00:00:00Z",
            "project_id": project_id,
        }
    )
    assert catalog.forget_project(project_id)
    catalog.close()

    prepare_predecessor(db)
    with sqlite3.connect(str(db)) as conn:
        assert catalog_revision(conn) == predecessor
        assert_predecessor_schema(conn)

    reopened = BackupCatalog(db_path=db)
    assert catalog_revision(reopened._conn) == CATALOG_REVISION
    project = reopened.get_project(project_id)
    assert project is not None
    assert Path(str(project["repository_root"])) == root.resolve()
    assert Path(str(project["git_common_dir"])) == common.resolve()
    assert project["registration_state"] == "forgotten"
    environment = reopened.get_environment("preserved-environment")
    assert environment is not None
    assert environment["project_id"] == project_id
    assert environment["state"] == "ready"
    assert "purge_completed_at" not in {
        row[1] for row in reopened._conn.execute("PRAGMA table_info(projects)")
    }
    assert reopened._conn.execute("PRAGMA foreign_key_check").fetchall() == []
    verify_schema_equivalence(reopened._conn)
    reopened.close()


def test_backup_catalog_opens_stamped_0012_purge_predecessor_without_losing_rows(
    tmp_path: Path,
) -> None:
    _assert_backup_catalog_opens_stamped_purge_predecessor_without_losing_rows(
        tmp_path,
        predecessor="0012",
        prepare_predecessor=_downgrade_to_stamped_0012,
        assert_predecessor_schema=_assert_0012_predecessor_schema,
    )


def test_backup_catalog_opens_stamped_0013_purge_predecessor_without_losing_rows(
    tmp_path: Path,
) -> None:
    _assert_backup_catalog_opens_stamped_purge_predecessor_without_losing_rows(
        tmp_path,
        predecessor="0013",
        prepare_predecessor=_downgrade_to_stamped_0013,
        assert_predecessor_schema=_assert_0013_predecessor_schema,
    )


def test_backup_catalog_rejects_unknown_future_revision(tmp_path: Path) -> None:
    db = tmp_path / "future-catalog.sqlite3"
    catalog = BackupCatalog(db_path=db)
    catalog.close()
    with sqlite3.connect(str(db)) as conn:
        conn.execute("UPDATE alembic_version SET version_num = '9999'")
        conn.commit()

    with pytest.raises(CommandError):
        BackupCatalog(db_path=db)

    with sqlite3.connect(str(db)) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "9999"


def test_backup_catalog_rejects_stamped_0013_with_unconfirmed_schema_drift(
    tmp_path: Path,
) -> None:
    db = tmp_path / "drifted-0013-catalog.sqlite3"
    catalog = BackupCatalog(db_path=db)
    catalog.close()
    config = _alembic_config(db)
    command.downgrade(config, "0013")
    with sqlite3.connect(str(db)) as conn:
        conn.execute("ALTER TABLE projects DROP COLUMN purge_completed_at")
        conn.commit()

    with pytest.raises(RuntimeError, match="missing its legacy projects column"):
        BackupCatalog(db_path=db)

    with sqlite3.connect(str(db)) as conn:
        assert catalog_revision(conn) == "0013"


@pytest.mark.parametrize("prior_revision", ["0001", "0002"])
def test_prior_catalog_revisions_upgrade_to_current_schema(
    tmp_path: Path, prior_revision: str
) -> None:
    db = tmp_path / f"catalog-{prior_revision}.sqlite3"
    command.upgrade(_alembic_config(db), prior_revision)
    ensure_catalog_migrated(db)

    conn = sqlite3.connect(str(db))
    try:
        _assert_current_revision(conn)
        assert "recovery_json" in {
            row[1] for row in conn.execute("PRAGMA table_info(environments)")
        }
        backups = {row[1]: row for row in conn.execute("PRAGMA table_info(backups)")}
        assert backups["source_name"][3] == 0
        assert backups["pinned"][3] == 1
        assert str(backups["pinned"][4]) in {"0", "'0'"}
        journal = {
            row[1]: row for row in conn.execute("PRAGMA table_info(environment_copy_journal)")
        }
        assert journal["backup_ownership"][3] == 0
        assert str(journal["backup_ownership"][4]) == "'unknown'"
        event_sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'backup_events'"
        ).fetchone()[0]
        assert "'pin_set'" in event_sql
        verify_schema_equivalence(conn)
    finally:
        conn.close()


def test_current_catalog_has_one_head_and_metadata_equivalence(tmp_path: Path) -> None:
    config = _alembic_config(tmp_path / "catalog.sqlite3")
    assert ScriptDirectory.from_config(config).get_heads() == [CATALOG_REVISION]
    assert_schema_metadata_matches_revision()


def test_historical_fingerprints_share_common_omissions_but_keep_version_differences() -> None:
    v16_tables, v16_indexes, _, _, _ = _historical_ddl_fingerprint("v16")
    legacy_tables, legacy_indexes, _, _, _ = _historical_ddl_fingerprint("pre_source_neutral")
    v16_by_name = {table: columns for table, columns, *_rest in v16_tables}
    legacy_by_name = {table: columns for table, columns, *_rest in legacy_tables}

    for table in ("restores", "database_events"):
        assert "source_kind" not in {column[0] for column in v16_by_name[table]}
        assert "source_kind" not in {column[0] for column in legacy_by_name[table]}
    assert "launch_identity_json" not in {column[0] for column in v16_by_name["runtime"]}
    assert "launch_identity_json" not in {column[0] for column in legacy_by_name["runtime"]}
    assert "recovery_json" not in {column[0] for column in v16_by_name["environments"]}
    assert "recovery_json" not in {column[0] for column in legacy_by_name["environments"]}
    assert "state" not in {column[0] for column in v16_by_name["restores"]}
    assert "state" in {column[0] for column in legacy_by_name["restores"]}
    assert "environments_one_active_branch" not in {index[0] for index in v16_indexes}
    assert "environments_one_active_branch" in {index[0] for index in legacy_indexes}


def test_ddl_parsers_fail_closed_on_quoted_and_unbalanced_sql() -> None:
    assert _normalize_ddl_sql("CREATE TABLE x (name TEXT DEFAULT 'it''s')") == (
        "CREATE TABLE x (name TEXT DEFAULT 'it''s')"
    )
    assert _normalize_ddl_sql("CREATE TABLE x (name TEXT DEFAULT 'unterminated") == (
        "CREATE TABLE x (name TEXT DEFAULT 'unterminated"
    )
    assert _check_expressions(None) == ()
    assert _check_expressions("CHECK") == ()
    assert _check_expressions("CHECK (value > 0") == ()
    assert _generated_column_definitions("value AS (left + (right)) STORED") == (
        "AS(left +(right))STORED",
    )
    assert _generated_column_definitions("value AS (left + (right)") == ()


def test_alpha_catalogue_is_backed_up_stamped_and_preserves_rows(tmp_path: Path) -> None:
    db = tmp_path / "catalog.sqlite3"
    backup_id, environment_id, project_id = write_alpha_catalog(db)
    backup_copy = db.with_suffix(f"{db.suffix}.pre-alembic.backup")
    assert not backup_copy.exists()

    catalog = BackupCatalog(db_path=db)
    _assert_current_revision(catalog._conn)
    assert backup_copy.exists()
    row = catalog.get_by_id(backup_id)
    assert row is not None
    assert row["project_id"] == project_id
    assert (
        catalog._conn.execute(
            "SELECT COUNT(*) FROM backup_events WHERE backup_id = ?", (backup_id,)
        ).fetchone()[0]
        == 1
    )
    assert catalog.get_environment(environment_id) is not None
    catalog.close()


def test_real_v16_catalogue_is_repaired_stamped_and_preserves_rows(tmp_path: Path) -> None:
    db = tmp_path / "catalog.sqlite3"
    conn = sqlite3.connect(str(db))
    conn.executescript(V16_CATALOG_FIXTURE.read_text())
    before = {
        table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in CATALOG_TABLES
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
    }
    conn.close()

    catalog = BackupCatalog(db_path=db)

    _assert_current_revision(catalog._conn)
    after = {
        table: catalog._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in CATALOG_TABLES
        if table in before
    }
    assert after == before
    assert catalog.get_by_id("backup-v16") is not None
    assert catalog.get_environment("environment-v16") is not None
    assert catalog._conn.execute(
        "SELECT 1 FROM runtime WHERE owner_kind = 'environment' AND owner_id = 'environment-v16'"
    ).fetchone()
    assert (
        catalog._conn.execute(
            "SELECT state FROM restores WHERE database_name = 'alpha_copy'"
        ).fetchone()[0]
        == "complete"
    )
    indexes = {
        row[0]
        for row in catalog._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%'"
        )
    }
    assert "environments_one_active_branch" in indexes
    catalog.close()


def test_real_v15_catalogue_upgrades_and_preserves_related_rows(tmp_path: Path) -> None:
    db = tmp_path / "catalog.sqlite3"
    conn = sqlite3.connect(str(db))
    conn.executescript(V15_CATALOG_FIXTURE.read_text())
    conn.execute(
        "INSERT INTO projects VALUES (?, ?, ?, ?, ?)",
        ("project-v15", "/repo", "/repo/.git", "2026-01-01", "2026-01-01"),
    )
    conn.execute(
        """INSERT INTO backups
           (id, source_base_url, database_name, format, filestore_requested, state, started_at)
           VALUES ('backup-v15', 'https://example.test', 'alpha', 'zip', 1, 'available',
                   '2026-01-01')"""
    )
    conn.execute(
        """INSERT INTO backup_events (backup_id, event_type, occurred_at)
           VALUES ('backup-v15', 'download_succeeded', '2026-01-01')"""
    )
    conn.execute(
        """INSERT INTO restores (db_host, db_port, database_name, backup_id, restored_at)
           VALUES ('127.0.0.1', 5432, 'alpha_copy', 'backup-v15', '2026-01-01')"""
    )
    conn.execute(
        """INSERT INTO environments
           (id, name, repository_root, git_common_dir, branch, base_ref, worktree_path,
            generated_config_path, python_environment_path, python_environment_owned,
            dependency_lock_path, db_mode, backup_id, runtime_json, state, created_at)
           VALUES ('environment-v15', 'alpha', '/repo', '/repo/.git', 'feature-1', 'main',
                   '/worktree', '/worktree/odoo.conf', '/venv', 0, '/lock', 'copy',
                   'backup-v15', '{}', 'ready', '2026-01-01')"""
    )
    conn.commit()
    conn.close()

    catalog = BackupCatalog(db_path=db)
    _assert_current_revision(catalog._conn)
    verify_schema_equivalence(catalog._conn)
    assert catalog._conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert (
        catalog._conn.execute("SELECT project_id FROM backups WHERE id='backup-v15'").fetchone()[0]
        == "project-v15"
    )
    assert catalog._conn.execute("SELECT state FROM restores").fetchone()[0] == "complete"
    assert catalog._conn.execute("SELECT COUNT(*) FROM backup_events").fetchone()[0] == 1
    assert catalog.get_environment("environment-v15") is not None
    catalog.close()

    reopened = BackupCatalog(db_path=db)
    _assert_current_revision(reopened._conn)
    reopened.close()


def test_unrecognized_v15_catalogue_is_not_rewritten(tmp_path: Path) -> None:
    db = tmp_path / "catalog.sqlite3"
    conn = sqlite3.connect(str(db))
    conn.executescript(V15_CATALOG_FIXTURE.read_text())
    conn.execute("ALTER TABLE backups ADD COLUMN unexpected TEXT")
    conn.close()

    with pytest.raises(BackupCatalogError, match="schema is not equivalent"):
        BackupCatalog(db_path=db)

    conn = sqlite3.connect(str(db))
    assert catalog_revision(conn) is None
    assert "project_id" not in {row[1] for row in conn.execute("PRAGMA table_info(backups)")}
    conn.close()


def test_v15_repair_rolls_back_when_foreign_keys_are_invalid(tmp_path: Path) -> None:
    db = tmp_path / "catalog.sqlite3"
    conn = sqlite3.connect(str(db))
    conn.executescript(V15_CATALOG_FIXTURE.read_text())
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute(
        """INSERT INTO backup_events (backup_id, event_type, occurred_at)
           VALUES ('missing', 'download_succeeded', '2026-01-01')"""
    )
    conn.commit()
    conn.close()

    with pytest.raises(BackupCatalogError, match="invalid foreign key references"):
        BackupCatalog(db_path=db)

    conn = sqlite3.connect(str(db))
    assert catalog_revision(conn) is None
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 15
    assert "project_id" not in {row[1] for row in conn.execute("PRAGMA table_info(backups)")}
    assert conn.execute("SELECT COUNT(*) FROM backup_events").fetchone()[0] == 1
    conn.close()


def test_real_pre_source_neutral_catalogue_is_stamped_upgraded_and_preserves_rows(
    tmp_path: Path,
) -> None:
    db = tmp_path / "catalog.sqlite3"
    conn = sqlite3.connect(str(db))
    conn.executescript(PRE_SOURCE_NEUTRAL_CATALOG_FIXTURE.read_text())
    before = {
        table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in CATALOG_TABLES
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
    }
    assert _ddl_fingerprint(conn) == _historical_ddl_fingerprint("pre_source_neutral")
    conn.close()

    backup_copy = db.with_suffix(f"{db.suffix}.pre-alembic.backup")
    catalog = BackupCatalog(db_path=db)

    _assert_current_revision(catalog._conn)
    assert backup_copy.exists()
    after = {
        table: catalog._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in CATALOG_TABLES
        if table in before
    }
    assert after == before
    assert catalog.get_by_id("backup-legacy") is not None
    assert catalog.get_environment("environment-legacy") is not None
    assert (
        catalog._conn.execute(
            "SELECT state FROM restores WHERE database_name = 'alpha_copy'"
        ).fetchone()[0]
        == "complete"
    )
    assert "source_name" in {row[1] for row in catalog._conn.execute("PRAGMA table_info(backups)")}
    assert "launch_identity_json" in {
        row[1] for row in catalog._conn.execute("PRAGMA table_info(runtime)")
    }
    assert "artifact_root" in {
        row[1] for row in catalog._conn.execute("PRAGMA table_info(environments)")
    }
    catalog.close()


def test_real_v16_catalogue_rejects_duplicate_active_branch(tmp_path: Path) -> None:
    db = tmp_path / "catalog.sqlite3"
    conn = sqlite3.connect(str(db))
    conn.executescript(V16_CATALOG_FIXTURE.read_text())
    conn.execute(
        """INSERT INTO environments
           SELECT 'environment-v16-duplicate', 'duplicate', repository_root, git_common_dir,
                  branch, base_ref, '/worktree-duplicate', '/worktree-duplicate/odoo.conf',
                  python_environment_path, python_environment_owned, dependency_lock_path,
                  db_mode, source_db_name, 'alpha_copy_duplicate', backup_id, runtime_json,
                  state, created_at, last_used_at, removed_at, last_error, applied_settings_json
           FROM environments WHERE id = 'environment-v16'"""
    )
    conn.commit()
    conn.close()

    with pytest.raises(
        BackupCatalogError,
        match="multiple active environments for the same branch",
    ):
        BackupCatalog(db_path=db)

    conn = sqlite3.connect(str(db))
    assert catalog_revision(conn) is None
    assert (
        conn.execute(
            "SELECT count(*) FROM sqlite_master "
            "WHERE type='index' AND name='environments_one_active_branch'"
        ).fetchone()[0]
        == 0
    )
    conn.close()


def test_known_v16_ddl_mismatch_is_not_repaired(tmp_path: Path) -> None:
    db = tmp_path / "catalog-v16-mismatch.sqlite3"
    conn = sqlite3.connect(str(db))
    conn.executescript(V16_CATALOG_FIXTURE.read_text())
    conn.close()
    _rewrite_catalog_object_sql(
        db,
        object_type="table",
        name="backups",
        old="format IN ('zip', 'dump')",
        new="format IN ('zip', 'tar')",
    )
    conn = sqlite3.connect(str(db))
    assert not _repair_known_v16_catalog(conn)
    assert catalog_revision(conn) is None
    conn.close()


def test_reopen_stamped_catalog_is_idempotent(tmp_path: Path) -> None:
    db = tmp_path / "catalog.sqlite3"
    catalog = BackupCatalog(db_path=db)
    catalog.close()
    reopened = BackupCatalog(db_path=db)
    _assert_current_revision(reopened._conn)
    reopened.close()


def test_schema_verification_failure_does_not_stamp(tmp_path: Path) -> None:
    db = tmp_path / "catalog.sqlite3"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE backups (
            id TEXT PRIMARY KEY,
            source_base_url TEXT NOT NULL,
            database_name TEXT NOT NULL,
            state TEXT NOT NULL
        );
        """
    )
    conn.commit()
    conn.close()

    with pytest.raises(BackupCatalogError, match="schema is not equivalent"):
        BackupCatalog(db_path=db)

    conn = sqlite3.connect(str(db))
    assert catalog_revision(conn) is None
    conn.close()


def _rewrite_catalog_object_sql(
    db: Path, *, object_type: str, name: str, old: str, new: str
) -> None:
    conn = sqlite3.connect(str(db))
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = ? AND name = ?",
        (object_type, name),
    ).fetchone()
    assert row is not None and old in str(row[0])
    conn.execute("PRAGMA writable_schema = ON")
    conn.execute(
        "UPDATE sqlite_master SET sql = ? WHERE type = ? AND name = ?",
        (str(row[0]).replace(old, new, 1), object_type, name),
    )
    schema_version = int(conn.execute("PRAGMA schema_version").fetchone()[0])
    conn.execute(f"PRAGMA schema_version = {schema_version + 1}")
    conn.commit()
    conn.execute("PRAGMA writable_schema = OFF")
    conn.close()


def _mutate_check(db: Path) -> None:
    _rewrite_catalog_object_sql(
        db,
        object_type="table",
        name="backups",
        old="format IN ('zip', 'dump')",
        new="format IN ('zip', 'tar')",
    )


def _mutate_default(db: Path) -> None:
    _rewrite_catalog_object_sql(
        db,
        object_type="table",
        name="backups",
        old="pinned INTEGER DEFAULT '0' NOT NULL",
        new="pinned INTEGER DEFAULT '1' NOT NULL",
    )


def _mutate_foreign_key(db: Path) -> None:
    _rewrite_catalog_object_sql(
        db,
        object_type="table",
        name="environments",
        old="REFERENCES projects (project_id)",
        new="REFERENCES backups (id)",
    )


def _mutate_view_sql(db: Path) -> None:
    conn = sqlite3.connect(str(db))
    view_sql = str(
        conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'view' AND name = ?",
            ("environment_runtime",),
        ).fetchone()[0]
    )
    conn.execute("DROP VIEW environment_runtime")
    conn.execute(view_sql.replace("owner_kind = 'environment'", "owner_kind = 'project'", 1))
    conn.commit()
    conn.close()


def _mutate_non_unique_index(db: Path) -> None:
    conn = sqlite3.connect(str(db))
    conn.execute("DROP INDEX backups_state_idx")
    conn.execute("CREATE INDEX backups_state_idx ON backups (database_name)")
    conn.commit()
    conn.close()


def _mutate_trigger(db: Path) -> None:
    conn = sqlite3.connect(str(db))
    conn.execute(
        """CREATE TRIGGER injected_catalogue_trigger
           AFTER INSERT ON backups
           BEGIN DELETE FROM backups WHERE id = NEW.id; END"""
    )
    conn.commit()
    conn.close()


def _mutate_primary_key_conflict_policy(db: Path) -> None:
    _rewrite_catalog_object_sql(
        db,
        object_type="table",
        name="backups",
        old="PRIMARY KEY (id)",
        new="PRIMARY KEY (id) ON CONFLICT REPLACE",
    )


def _mutate_primary_key_order(db: Path) -> None:
    _rewrite_catalog_object_sql(
        db,
        object_type="table",
        name="backups",
        old="PRIMARY KEY (id)",
        new="PRIMARY KEY (id DESC)",
    )


def _catalogue_state(conn: sqlite3.Connection) -> tuple[object, ...]:
    data = tuple(
        (
            table,
            int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]),
            tuple(tuple(row) for row in conn.execute(f"SELECT * FROM {table}")),
        )
        for table in CATALOG_TABLES
    )
    return _ddl_fingerprint(conn), data


@pytest.mark.parametrize(
    "mutation",
    [
        pytest.param(_mutate_check, id="check"),
        pytest.param(_mutate_default, id="default"),
        pytest.param(_mutate_foreign_key, id="foreign-key"),
        pytest.param(_mutate_view_sql, id="view-sql"),
        pytest.param(_mutate_non_unique_index, id="non-unique-index"),
        pytest.param(_mutate_trigger, id="trigger"),
        pytest.param(_mutate_primary_key_conflict_policy, id="primary-key-conflict-policy"),
        pytest.param(_mutate_primary_key_order, id="primary-key-order"),
    ],
)
def test_known_catalogue_ddl_mutations_fail_before_stamp(
    tmp_path: Path, mutation: Callable[[Path], None]
) -> None:
    db = tmp_path / f"catalog-{mutation.__name__}.sqlite3"
    write_alpha_catalog(db)
    mutation(db)

    conn = sqlite3.connect(str(db))
    before = _catalogue_state(conn)
    conn.close()

    with pytest.raises(BackupCatalogError, match="schema is not equivalent"):
        BackupCatalog(db_path=db)

    conn = sqlite3.connect(str(db))
    assert _catalogue_state(conn) == before
    assert catalog_revision(conn) is None
    conn.close()


def test_pre_project_schema_rejects_foreign_key_and_view_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tables: tuple[tuple[str, tuple[tuple[str, str, int], ...], frozenset[tuple[str, ...]]], ...] = (
        (
            "environments",
            (
                ("project_id", "TEXT", 1),
                ("recovery_json", "TEXT", 1),
                ("name", "TEXT", 1),
            ),
            frozenset(),
        ),
    )
    foreign_keys: tuple[tuple[str, tuple[tuple[str, str, str], ...]], ...] = (
        ("environment_events", ()),
        ("environment_copy_journal", ()),
        ("backups", ()),
    )
    expected: tuple[
        tuple[tuple[str, tuple[tuple[str, str, int], ...], frozenset[tuple[str, ...]]], ...],
        frozenset[str],
        tuple[tuple[str, tuple[tuple[str, str, str], ...]], ...],
        bool,
    ] = (tables, frozenset(), foreign_keys, True)
    monkeypatch.setattr(catalog_migrate, "_reference_fingerprint", lambda: expected)

    monkeypatch.setattr(
        catalog_migrate,
        "_schema_fingerprint",
        lambda _conn: (tables, frozenset(), (("backups", ()),), False),
    )
    assert not _is_pre_project_ownership_schema(None)  # type: ignore[arg-type]

    monkeypatch.setattr(
        catalog_migrate,
        "_schema_fingerprint",
        lambda _conn: (tables, frozenset(), foreign_keys, False),
    )
    assert not _is_pre_project_ownership_schema(None)  # type: ignore[arg-type]

    monkeypatch.setattr(
        catalog_migrate,
        "_schema_fingerprint",
        lambda _conn: (
            (("environments", (("name", "TEXT", 1),), frozenset()),),
            frozenset(),
            foreign_keys,
            True,
        ),
    )
    assert _is_pre_project_ownership_schema(None)  # type: ignore[arg-type]


def test_catalogue_head_and_stamp_guards_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    class NoHeads:
        def get_heads(self) -> list[str]:
            return []

    monkeypatch.setattr(ScriptDirectory, "from_config", lambda _config: NoHeads())
    with pytest.raises(BackupCatalogError, match="exactly one Alembic head"):
        _assert_single_head()

    monkeypatch.setattr(catalog_migrate, "_assert_single_head", lambda: "wrong")
    with pytest.raises(BackupCatalogError, match="does not match Alembic head"):
        assert_schema_metadata_matches_revision()

    monkeypatch.setattr(catalog_migrate, "_assert_single_head", lambda: CATALOG_REVISION)
    monkeypatch.setattr(command, "upgrade", lambda _config, _revision: None)
    monkeypatch.setattr(catalog_migrate, "verify_schema_equivalence", lambda _conn: None)
    monkeypatch.setattr(catalog_migrate, "catalog_revision", lambda _conn: None)
    with pytest.raises(BackupCatalogError, match="did not stamp revision"):
        assert_schema_metadata_matches_revision()


def test_foreign_keys_and_indexes_exist_after_fresh_install(tmp_path: Path) -> None:
    catalog = BackupCatalog(db_path=tmp_path / "catalog.sqlite3")
    indexes = {
        row[0]
        for row in catalog._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%'"
        )
    }
    assert set(CATALOG_INDEXES) <= indexes
    foreign_keys = {
        (item[3], item[2], item[4])
        for item in catalog._conn.execute("PRAGMA foreign_key_list(backups)")
    }
    assert ("project_id", "projects", "project_id") in foreign_keys
    view = catalog._conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='view' AND name='environment_runtime'"
    ).fetchone()
    assert view is not None
    catalog.close()


def test_data_writes_after_alpha_upgrade(tmp_path: Path) -> None:
    db = tmp_path / "catalog.sqlite3"
    backup_id, environment_id, _project_id = write_alpha_catalog(db)
    catalog = BackupCatalog(db_path=db)
    catalog.start_download(
        str(uuid.uuid4()),
        "https://example.test",
        "fresh",
        "zip",
        True,
        tmp_path / "fresh.zip",
        project_id="project_alpha-fixture",
    )
    catalog.add_environment_event(environment_id, "use", "succeeded", message="after upgrade")
    assert (
        catalog._conn.execute(
            "SELECT COUNT(*) FROM backup_events WHERE backup_id = ?", (backup_id,)
        ).fetchone()[0]
        == 1
    )
    assert (
        catalog._conn.execute(
            "SELECT COUNT(*) FROM environment_events WHERE environment_id = ?",
            (environment_id,),
        ).fetchone()[0]
        == 2
    )
    catalog.close()


def test_environment_methods_exist(tmp_path: Path) -> None:
    durable = tmp_path / "catalog.sqlite3"
    catalog = BackupCatalog(db_path=durable)
    env_id = str(uuid.uuid4())
    catalog.create_environment(
        {
            "id": env_id,
            "name": "test",
            "repository_root": "/repo",
            "git_common_dir": "/repo/.git",
            "branch": "main",
            "base_ref": "HEAD",
            "worktree_path": "/wt",
            "generated_config_path": "/wt/odoo.conf",
            "python_environment_path": "/venv",
            "python_environment_owned": False,
            "dependency_lock_path": "/lock",
            "db_mode": "shared",
            "source_db_name": "mydb",
            "target_db_name": None,
            "backup_id": None,
            "runtime_json": "{}",
            "state": "creating",
            "created_at": "2026-01-01T00:00:00",
            "last_used_at": None,
            "removed_at": None,
            "last_error": None,
        }
    )
    row = catalog.get_environment(env_id)
    assert row is not None
    assert row["name"] == "test"
    catalog.add_environment_event(env_id, "checkout", "started", message="begin")
    catalog.update_environment_state(env_id, "ready")
    assert catalog.active_environment_for("/repo/.git", "main") is not None
    envs = catalog.list_environments()
    assert len(envs) == 1
    catalog.close()


@pytest.mark.parametrize(
    "document",
    [
        17,
        "{}",
        '{"version": 99, "components": {}}',
        '{"version": 1, "components": {"python": {"status": "unknown"}, "dependencies": {"status": "unknown"}, "odoo": {"status": "known", "values": {"admin_passwd": "raw-secret"}}, "addons": {"status": "unknown"}, "git": {"status": "unknown"}}}',
    ],
)
def test_create_environment_rejects_unsafe_applied_settings(
    tmp_path: Path, document: JsonValue
) -> None:
    catalog = BackupCatalog(db_path=tmp_path / "catalog.sqlite3")
    environment: dict[str, JsonValue] = {
        "id": str(uuid.uuid4()),
        "name": "unsafe",
        "repository_root": "/repo",
        "git_common_dir": "/repo/.git",
        "branch": "main",
        "base_ref": "HEAD",
        "worktree_path": "/wt",
        "generated_config_path": "/wt/odoo.conf",
        "python_environment_path": "/venv",
        "python_environment_owned": False,
        "dependency_lock_path": "/lock",
        "db_mode": "shared",
        "source_db_name": None,
        "target_db_name": None,
        "backup_id": None,
        "runtime_json": "{}",
        "applied_settings_json": document,
        "state": "creating",
        "created_at": "2026-01-01T00:00:00",
        "last_used_at": None,
        "removed_at": None,
        "last_error": None,
    }
    with pytest.raises(BackupCatalogError, match="invalid applied_settings_json"):
        catalog.create_environment(environment)
    assert catalog._conn.execute("SELECT COUNT(*) FROM environments").fetchone()[0] == 0
    catalog.close()


@pytest.mark.parametrize("operation", ["checkout", "sync"])
def test_applied_settings_publication_rolls_back_with_success_event(
    tmp_path: Path, operation: str
) -> None:
    catalog = BackupCatalog(db_path=tmp_path / f"{operation}.sqlite3")
    environment_id = str(uuid.uuid4())
    catalog.create_environment(make_env(environment_id, state="creating"))
    original = catalog.get_environment(environment_id)
    assert original is not None
    replacement = encode_applied_settings(
        python={"selector": "python3", "path": "/venv", "owned": False},
        dependencies={"requirements.txt": "httpx"},
        managed_config={"http_port": "8069"},
        addons=["/addons"],
        git={"ticket": "PROJ-1", "branch": "PROJ-1", "base": "main"},
    )
    catalog._conn.execute(
        f"""CREATE TRIGGER fail_success_event
            BEFORE INSERT ON environment_events
            WHEN NEW.operation = '{operation}'
            BEGIN SELECT RAISE(ABORT, 'injected success-event failure'); END"""
    )
    catalog._conn.commit()

    with pytest.raises(BackupCatalogError, match="injected"):
        if operation == "checkout":
            catalog._finalize_environment_checkout(environment_id, replacement)
        else:
            catalog._record_environment_sync_success(environment_id, replacement)

    row = catalog.get_environment(environment_id)
    assert row is not None
    assert row["state"] == "creating"
    assert row["applied_settings_json"] == LEGACY_UNKNOWN_APPLIED_SETTINGS_JSON
    assert (
        catalog._conn.execute(
            "SELECT COUNT(*) FROM environment_events WHERE environment_id = ?",
            (environment_id,),
        ).fetchone()[0]
        == 0
    )
    catalog.close()


def test_v13_claim_and_nullable_restore_provenance_are_transactional(tmp_path: Path) -> None:
    catalog = BackupCatalog(db_path=tmp_path / "catalog.sqlite3")
    claim = catalog._ensure_postgres_cluster_pending(
        "project-a", "odcli_pg_project-a", "pgdata_project-a"
    )
    assert claim.state == "pending"
    assert (
        catalog._ensure_postgres_cluster_pending(
            "project-a", "odcli_pg_project-a", "pgdata_project-a"
        ).cluster_id
        == claim.cluster_id
    )

    with pytest.raises(BackupCatalogError, match="active cluster claim"):
        catalog.record_restore(
            "localhost", 5432, "pending-db", str(uuid.uuid4()), cluster_id=claim.cluster_id
        )

    active = catalog._activate_postgres_cluster(
        claim.cluster_id, "project-a", "odcli_pg_project-a", "pgdata_project-a"
    )
    assert active.state == "active"
    backup_id = str(uuid.uuid4())
    path = tmp_path / "backup.zip"
    path.write_bytes(b"archive")
    catalog.start_download(backup_id, "https://example.test", "source", "zip", False, path)
    catalog.success_download(backup_id, "backup.zip", len(b"archive"), "hash")
    catalog.record_restore(
        "localhost",
        5432,
        "managed-db",
        backup_id,
        cluster_id=active.cluster_id,
        data_directory=tmp_path / "data",
    )
    rows = catalog._conn.execute(
        "SELECT cluster_id, data_directory FROM restores UNION ALL "
        "SELECT cluster_id, data_directory FROM database_events WHERE event_type='restored'"
    ).fetchall()
    assert len(rows) == 2
    assert all(row["cluster_id"] == str(active.cluster_id) for row in rows)
    assert all(row["data_directory"] == str(tmp_path / "data") for row in rows)
    catalog.close()


def test_postgres_cluster_claim_rejects_malformed_identity(tmp_path: Path) -> None:
    catalog = BackupCatalog(db_path=tmp_path / "catalog.sqlite3")
    catalog._conn.execute(
        """INSERT INTO postgres_clusters
           (cluster_id, project_id, compose_project, volume_name, state, created_at)
           VALUES ('not-a-uuid', 'project-a', 'odcli_pg_project-a', 'pgdata_project-a',
                   'pending', datetime('now'))"""
    )
    catalog._conn.commit()
    with pytest.raises(BackupCatalogError, match="malformed identity"):
        catalog._get_postgres_cluster("project-a")
    catalog.close()


def test_postgres_cluster_claim_rejects_invalid_state() -> None:
    from odoo_instance_sdk.storage.catalog.helpers import _row_to_cluster_claim

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE claims (cluster_id TEXT, project_id TEXT, compose_project TEXT, "
        "volume_name TEXT, state TEXT, created_at TEXT, activated_at TEXT)"
    )
    conn.execute(
        "INSERT INTO claims VALUES (?, 'project-a', 'odcli_pg_project-a', "
        "'pgdata_project-a', 'broken', datetime('now'), NULL)",
        (str(uuid.uuid4()),),
    )
    row = conn.execute("SELECT * FROM claims").fetchone()
    assert row is not None
    with pytest.raises(BackupCatalogError, match="invalid state"):
        _row_to_cluster_claim(row)


def test_copy_replacement_publishes_backup_and_restore_atomically(tmp_path: Path) -> None:
    catalog = BackupCatalog(db_path=tmp_path / "replacement.sqlite3")
    claim = catalog._ensure_postgres_cluster_pending(
        "project-a", "odcli_pg_project-a", "pgdata_project-a"
    )
    active = catalog._activate_postgres_cluster(
        claim.cluster_id, "project-a", "odcli_pg_project-a", "pgdata_project-a"
    )
    old_path = tmp_path / "old.zip"
    new_path = tmp_path / "new.zip"
    old_path.write_bytes(b"old")
    new_path.write_bytes(b"new")
    old_id = str(uuid.uuid4())
    new_id = str(uuid.uuid4())
    for backup_id, path in ((old_id, old_path), (new_id, new_path)):
        catalog.start_download(backup_id, "https://example.test", "source", "zip", True, path)
        catalog.success_download(backup_id, path.name, path.stat().st_size, "")
    environment_id = str(uuid.uuid4())
    catalog.create_environment(
        make_env(
            environment_id,
            db_mode="copy",
            source_db_name="source",
            target_db_name="copy_target",
            backup_id=old_id,
        )
    )
    catalog.record_restore(
        "localhost",
        5432,
        "copy_target",
        old_id,
        cluster_id=active.cluster_id,
        data_directory=tmp_path / "data",
    )

    catalog._finalize_environment_replacement(
        environment_id,
        new_id,
        db_host="localhost",
        db_port=5432,
        target_database="copy_target",
        cluster_id=active.cluster_id,
        data_directory=tmp_path / "data",
    )

    row = catalog.get_environment(environment_id)
    assert row is not None
    assert row["backup_id"] == new_id
    latest = catalog.latest_restore_provenance("localhost", 5432, "copy_target")
    assert latest is not None
    assert latest.id == uuid.UUID(new_id)
    assert (
        catalog._conn.execute(
            "SELECT operation, outcome FROM environment_events WHERE environment_id=? ORDER BY sequence DESC LIMIT 1",
            (environment_id,),
        ).fetchone()["outcome"]
        == "succeeded"
    )
    catalog.close()


def test_fresh_catalog_keeps_one_active_environment_per_branch(tmp_path: Path) -> None:
    catalog = BackupCatalog(db_path=tmp_path / "catalog.sqlite3")
    env_id = str(uuid.uuid4())
    catalog.create_environment(make_env(env_id, state="ready"))
    with pytest.raises(BackupCatalogError):
        catalog.create_environment(
            make_env(
                str(uuid.uuid4()),
                branch="main",
                worktree_path="/wt2",
                generated_config_path="/wt2/odoo.conf",
                state="creating",
            )
        )
    catalog.close()
