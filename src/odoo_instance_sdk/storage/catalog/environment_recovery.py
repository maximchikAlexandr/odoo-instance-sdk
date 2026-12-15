"""Atomic catalogue publication for proven caller-owned COPY recovery."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from odoo_instance_sdk.exceptions import BackupCatalogError
from odoo_instance_sdk.internal.applied_settings import decode_applied_settings
from odoo_instance_sdk.storage.catalog.helpers import _translate_sqlite_error


class _EnvironmentRecoveryMixin:
    """Publish a recovered COPY without replacing its restore ownership."""

    if TYPE_CHECKING:
        _conn: sqlite3.Connection

    @_translate_sqlite_error
    def _finalize_environment_recovery(
        self,
        environment_id: str,
        applied_settings_json: str,
        evidence_json: str,
        *,
        expected_state: str,
    ) -> None:
        """Publish a proven recovery atomically, retaining restore ownership."""
        decode_applied_settings(applied_settings_json)
        with self._conn:
            journal = self._conn.execute(
                "SELECT stage FROM environment_copy_journal WHERE environment_id=?",
                (environment_id,),
            ).fetchone()
            if journal is None or journal["stage"] not in {"restore_pending", "restored"}:
                raise BackupCatalogError("COPY recovery journal changed")
            cursor = self._conn.execute(
                "UPDATE environments SET state='ready',last_error=NULL,applied_settings_json=? "
                "WHERE id=? AND state=? AND code_ownership='caller_owned' AND db_mode='copy'",
                (applied_settings_json, environment_id, expected_state),
            )
            if cursor.rowcount != 1:
                raise BackupCatalogError("COPY recovery registration changed")
            self._conn.execute(
                "UPDATE environment_copy_journal SET stage='restored',updated_at=datetime('now') "
                "WHERE environment_id=?",
                (environment_id,),
            )
            self._conn.execute(
                "INSERT INTO environment_events "
                "(environment_id,operation,outcome,occurred_at,message) "
                "VALUES (?,'checkout','succeeded',datetime('now'),?)",
                (environment_id, evidence_json),
            )
