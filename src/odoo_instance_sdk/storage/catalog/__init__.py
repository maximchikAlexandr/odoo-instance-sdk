from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from odoo_instance_sdk.storage.catalog.backup import _BackupMixin
from odoo_instance_sdk.storage.catalog.environment import _EnvironmentMixin
from odoo_instance_sdk.storage.catalog.environment_recovery import _EnvironmentRecoveryMixin
from odoo_instance_sdk.storage.catalog.helpers import *  # noqa: F403
from odoo_instance_sdk.storage.catalog.postgres_cluster import _PostgresClusterMixin
from odoo_instance_sdk.storage.catalog.read import _BackupReadMixin
from odoo_instance_sdk.storage.catalog.restore import _RestoreMixin
from odoo_instance_sdk.storage.catalog.settings import (
    CatalogSetting as CatalogSetting,
    _SettingsMixin,
)


@dataclass(slots=True, kw_only=True)
class BackupCatalog(
    _BackupReadMixin,
    _BackupMixin,
    _RestoreMixin,
    _EnvironmentMixin,
    _EnvironmentRecoveryMixin,
    _PostgresClusterMixin,
    _SettingsMixin,
):
    db_path: Path
    _conn: sqlite3.Connection = field(init=False, repr=False)
    _read_only: bool = field(init=False, default=False, repr=False)
