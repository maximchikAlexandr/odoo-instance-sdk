from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from odoo_instance_sdk.internal import storage_migration
from odoo_instance_sdk.internal.repo_key import repo_key

_USER_ROOT_NAME = ".odcli"
USER_ROOT_ENV = "ODCLI_USER_ROOT"
SECRET_KEY_FILE_ENV = "ODCLI_SECRET_KEY_FILE"


@dataclass(frozen=True, slots=True)
class EnvironmentArtifactPaths:
    """Canonical on-disk locations for one registered environment."""

    env_root: Path
    worktree_path: Path
    generated_config_path: Path
    dependency_lock_path: Path
    python_environment_path: Path


def is_legacy_environment_path(value: str | None) -> bool:
    if value is None:
        return False
    if os.environ.get(USER_ROOT_ENV):
        return False
    legacy_root = storage_migration.legacy_storage_roots(Path.home())["data"] / "environments"
    return Path(value).expanduser().resolve().is_relative_to(legacy_root)


def resolve_environment_artifact_paths(
    *,
    environment_id: str | uuid.UUID,
    repository_root: str | Path,
    git_common_dir: str | Path,
    python_environment_owned: bool,
    python_environment_path: str | Path,
) -> EnvironmentArtifactPaths:
    """Return canonical environment artifact paths below the global ``~/.odcli`` root."""
    repo_root = Path(repository_root).resolve()
    env_root = (
        get_environments_root(ensure_exists=False)
        / repo_key(repo_root, Path(git_common_dir))
        / str(environment_id)
    )
    python_path = (
        env_root / "venv"
        if python_environment_owned
        else Path(python_environment_path).expanduser()
    )
    return EnvironmentArtifactPaths(
        env_root=env_root,
        worktree_path=env_root / "worktree",
        generated_config_path=env_root / "odoo.conf",
        dependency_lock_path=env_root / "requirements.lock",
        python_environment_path=python_path,
    )


def _user_root(*, ensure_exists: bool = True) -> Path:
    """Return the one SDK-owned root without consulting platformdirs."""
    selected = os.environ.get(USER_ROOT_ENV)
    if selected:
        root = Path(selected).expanduser()
        if not root.is_absolute():
            raise ValueError(f"{USER_ROOT_ENV} must be an absolute path")
        root = root.resolve()
    else:
        root = Path.home().expanduser().resolve() / _USER_ROOT_NAME
    if ensure_exists:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(root, 0o700)
    return root


def get_user_root(*, ensure_exists: bool = True) -> Path:
    """Return the canonical global OdCli root (never repository-local ``.odcli``)."""
    return _user_root(ensure_exists=ensure_exists)


def get_user_config_path(*, ensure_exists: bool = False) -> Path:
    """Return the user configuration file without creating it."""

    return get_config_root(ensure_exists=ensure_exists) / "config.toml"


def get_config_root(*, ensure_exists: bool = True) -> Path:
    root = _user_root(ensure_exists=ensure_exists) / "config"
    if ensure_exists:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(root, 0o700)
    return root


def get_publication_config_path(*, ensure_exists: bool = False) -> Path:
    """Return the owner-only publication settings file.

    The file is deliberately not created by this accessor: publication must
    fail closed when an operator has not configured the proxy.
    """
    return get_config_root(ensure_exists=ensure_exists) / "publication.toml"


def get_admin_config_path(*, ensure_exists: bool = False) -> Path:
    """Return the owner-only administrator configuration path.

    The accessor deliberately does not create a credential.  Admin startup
    must fail closed until an operator has written this file explicitly.
    """
    return get_config_root(ensure_exists=ensure_exists) / "admin.toml"


def get_secret_key_path(*, ensure_exists: bool = False) -> Path:
    """Return the SQLCipher key path without accepting key material in env."""
    selected = os.environ.get(SECRET_KEY_FILE_ENV)
    if selected:
        path = Path(selected).expanduser()
        if not path.is_absolute():
            raise ValueError(f"{SECRET_KEY_FILE_ENV} must be an absolute path")
        if ensure_exists:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(path.parent, 0o700)
        return path
    return get_config_root(ensure_exists=ensure_exists) / "secrets.key"


def get_secret_store_path(*, ensure_exists: bool = True) -> Path:
    """Return the encrypted secret store path below the SDK-owned data root."""
    return get_data_root(ensure_exists=ensure_exists) / "secrets.sqlite3"


def get_cache_root(*, ensure_exists: bool = True) -> Path:
    """Compatibility name for the canonical global root.

    Backups now have their own child directory; no platform cache root is used.
    """
    return _user_root(ensure_exists=ensure_exists)


def get_backups_dir(*, ensure_exists: bool = True) -> Path:
    root = _user_root(ensure_exists=ensure_exists) / "backups"
    if ensure_exists:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(root, 0o700)
    return root


def get_data_root(*, ensure_exists: bool = True) -> Path:
    return _user_root(ensure_exists=ensure_exists)


def get_state_root(*, ensure_exists: bool = True) -> Path:
    return _user_root(ensure_exists=ensure_exists)


def get_catalog_path(*, ensure_exists: bool = True) -> Path:
    return _user_root(ensure_exists=ensure_exists) / "catalog.sqlite3"


def get_environments_root(*, ensure_exists: bool = True) -> Path:
    root = _user_root(ensure_exists=ensure_exists) / "environments"
    if ensure_exists:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(root, 0o700)
    return root


def get_locks_dir(*, ensure_exists: bool = True) -> Path:
    root = _user_root(ensure_exists=ensure_exists) / "locks"
    if ensure_exists:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(root, 0o700)
    return root


def get_project_postgres_dir(project_id: str) -> Path:
    """Return a project runtime directory below the canonical user root."""
    return get_data_root(ensure_exists=False) / "projects" / project_id / "postgres"


def get_mail_root(*, ensure_exists: bool = False) -> Path:
    """Return the user-global GreenMail state root."""
    root = get_data_root(ensure_exists=ensure_exists) / "mail"
    if ensure_exists:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(root, 0o700)
    return root


def get_pgadmin_root(*, ensure_exists: bool = False) -> Path:
    """Return the user-global pgAdmin state root without creating it by default."""
    root = get_data_root(ensure_exists=ensure_exists) / "pgadmin"
    if ensure_exists:
        root.mkdir(mode=0o710, parents=True, exist_ok=True)
        os.chmod(root, 0o710)
    return root


def get_pgadmin_private_dir(*, ensure_exists: bool = False) -> Path:
    root = get_pgadmin_root(ensure_exists=ensure_exists)
    private = root / "private"
    if ensure_exists:
        private.mkdir(mode=0o710, exist_ok=True)
        os.chmod(private, 0o710)
    return private


def get_pgadmin_data_dir(*, ensure_exists: bool = False) -> Path:
    root = get_pgadmin_root(ensure_exists=ensure_exists)
    data = root / "data"
    if ensure_exists:
        data.mkdir(mode=0o770, exist_ok=True)
        os.chmod(data, 0o770)
    return data


def get_storage_migration_lock_path() -> Path:
    # Keep the coordinator lock beside, rather than inside, the directory it
    # migrates; a legacy locks directory must be comparable as a whole.
    return _user_root(ensure_exists=False) / ".storage-migration.lock"


def get_storage_migration_journal_path() -> Path:
    return _user_root(ensure_exists=False) / "storage-migration.json"
