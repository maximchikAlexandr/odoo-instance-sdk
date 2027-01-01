"""Record proven post-import restore progress."""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
from sqlalchemy.engine import Connection

revision: str = "0017"
down_revision: str | Sequence[str] | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _reconcile_catalog_schema(bind: Connection) -> None:
    columns = {str(row[1]) for row in bind.exec_driver_sql("PRAGMA table_info(environments)")}
    if "db_copy_strategy" not in columns:
        bind.exec_driver_sql("ALTER TABLE environments ADD COLUMN db_copy_strategy TEXT")
    if "target_filestore_path" not in columns:
        bind.exec_driver_sql("ALTER TABLE environments ADD COLUMN target_filestore_path TEXT")
    bind.exec_driver_sql(
        "UPDATE environments SET db_copy_strategy = 'backup' "
        "WHERE db_mode = 'copy' AND db_copy_strategy IS NULL"
    )
    restore_columns = {str(row[1]) for row in bind.exec_driver_sql("PRAGMA table_info(restores)")}
    if "post_restore_checkpoint" not in restore_columns:
        bind.exec_driver_sql(
            "ALTER TABLE restores ADD COLUMN post_restore_checkpoint TEXT "
            "CHECK (post_restore_checkpoint IN "
            "('reset_pending', 'reset_complete', 'reset_not_requested'))"
        )


def upgrade() -> None:
    bind = op.get_bind()
    assert isinstance(bind, Connection)
    # A prior feature build also stamped 0016, without the mainline template columns.
    _reconcile_catalog_schema(bind)


def downgrade() -> None:
    """Keep the checkpoint column owned by the catalogue baseline schema."""
