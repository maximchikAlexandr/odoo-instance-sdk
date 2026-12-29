"""Offline, transactional neutralization for restored Odoo 13 databases."""

from __future__ import annotations

import re

from odoo_instance_sdk.exceptions import ConfigError


def neutralization_sql(database: str, oid: int, profile: str) -> str:
    """Disable automatic external effects before publishing a neutralized marker."""
    if profile not in {"odoo13", "odoo13_extended"}:
        raise ConfigError("unsupported neutralization profile")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", database) or oid <= 0:
        raise ConfigError("invalid captured COPY identity")
    tables = [
        ("base_automation", "active", "false", "active"),
        ("ir_cron", "active", "false", "active"),
        ("ir_mail_server", "active", "false", "active"),
        ("fetchmail_server", "active", "false", "active"),
        ("mail_mail", "state", "'cancel'", "state = 'outgoing'"),
        ("payment_acquirer", "state", "'disabled'", "state <> 'disabled'"),
        (
            "queue_job",
            "state",
            "'cancelled'",
            "state IN ('pending','enqueued','started','wait_dependencies')",
        ),
    ]
    if profile == "odoo13_extended":
        tables.append(("sms_provider", "active", "false", "active"))
    mutations = []
    for table, column, value, predicate in tables:
        mutations.append(f"""
        IF to_regclass('public.{table}') IS NOT NULL THEN
            EXECUTE $sql$UPDATE public.{table} SET {column} = {value} WHERE {predicate}$sql$;
            EXECUTE $sql$SELECT count(*) FROM public.{table} WHERE {predicate}$sql$ INTO remaining;
            IF remaining <> 0 THEN RAISE EXCEPTION 'neutralization verification failed: {table}'; END IF;
        END IF;""")
    custom = ""
    if profile == "odoo13_extended":
        custom = """
        UPDATE public.ir_config_parameter SET value = ''
        WHERE key IN ('bcrm.lime_survey_url', 'bcrm.lime_survey_auth_name',
                      'bcrm.lime_survey_auth_pass');
        IF EXISTS (SELECT 1 FROM public.ir_config_parameter
                   WHERE key IN ('bcrm.lime_survey_url', 'bcrm.lime_survey_auth_name',
                                 'bcrm.lime_survey_auth_pass') AND value <> '') THEN
            RAISE EXCEPTION 'survey neutralization failed';
        END IF;
        """
    return f"""BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
DO $neutralize$
DECLARE remaining bigint;
BEGIN
    IF current_database() <> '{database}' OR
       (SELECT d.oid FROM pg_database d WHERE d.datname = current_database()) <> {oid} THEN
        RAISE EXCEPTION 'COPY database identity changed';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_stat_activity
               WHERE datname=current_database() AND pid<>pg_backend_pid()) THEN
        RAISE EXCEPTION 'COPY database has other connections';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.ir_module_module
                   WHERE name='base' AND state='installed' AND latest_version LIKE '13.0%') THEN
        RAISE EXCEPTION 'neutralization requires installed Odoo 13 base';
    END IF;
    IF NOT pg_try_advisory_xact_lock(1329876563, {oid}) THEN
        RAISE EXCEPTION 'COPY neutralization is already running';
    END IF;
    {"".join(mutations)}
    {custom}
    INSERT INTO public.ir_config_parameter (key,value)
    VALUES ('database.is_neutralized','true')
    ON CONFLICT (key) DO UPDATE SET value=excluded.value;
    IF NOT EXISTS (SELECT 1 FROM public.ir_config_parameter
                   WHERE key='database.is_neutralized' AND value='true') THEN
        RAISE EXCEPTION 'neutralization marker verification failed';
    END IF;
END $neutralize$;
COMMIT;
"""
