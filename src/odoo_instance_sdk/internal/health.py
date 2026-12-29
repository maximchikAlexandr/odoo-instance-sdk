from __future__ import annotations

import json
import time
from collections.abc import Callable
from http import HTTPStatus
from typing import cast

from odoo_instance_sdk.exceptions import (
    ProcessExitedBeforeReady,
    ReadinessTimeoutError,
)
from odoo_instance_sdk.execution import JsonValue
from odoo_instance_sdk.internal.transport import TransportError, TransportProtocolError
from odoo_instance_sdk.internal.transport.base import HttpClient, StreamingResponse
from odoo_instance_sdk.internal.transport.factory import open_odoo_http_client
from odoo_instance_sdk.internal.urls import assert_local
from odoo_instance_sdk.models import ModuleJsonValue, ReadinessResult


def _readiness_status(
    data: dict[str, ModuleJsonValue],
    *,
    version_info: bool,
    database_manager: bool,
    legacy: bool = False,
) -> str | None:
    if database_manager:
        return "pass" if isinstance(data.get("result"), list) else None
    if version_info:
        result = data.get("result")
        if legacy and (
            not isinstance(result, dict)
            or str(result.get("server_version", "")).split(".")[0] != "13"
        ):
            return None
        return "pass" if isinstance(result, dict) and result.get("server_version") else None
    status = data.get("status")
    return status if isinstance(status, str) else None


def _request_readiness(
    http: HttpClient, url: str, *, version_info: bool, database_manager: bool
) -> StreamingResponse:
    if database_manager:
        return http.post(
            url,
            json=cast("JsonValue", {"jsonrpc": "2.0", "method": "call", "params": {}}),
        )
    if version_info:
        return http.post(url, json={})
    return http.get(url)


def probe_health(http: HttpClient, base_url: str) -> bool:
    """One health observation, including the Odoo 13 missing-route fallback."""
    response = http.get(f"{base_url.rstrip('/')}/web/health?db_server_status=true")
    legacy = response.status_code == HTTPStatus.NOT_FOUND
    if legacy:
        response = http.post(f"{base_url.rstrip('/')}/web/webclient/version_info", json={})
    if response.status_code != HTTPStatus.OK:
        return False
    payload = response.json()
    return (
        isinstance(payload, dict)
        and _readiness_status(payload, version_info=legacy, database_manager=False, legacy=legacy)
        == "pass"
    )


def poll_health(
    base_url: str,
    *,
    timeout: float = 60.0,
    poll_interval: float = 1.0,
    alive_check: Callable[[], bool] | None = None,
    version_info: bool = False,
    database_manager: bool = False,
) -> ReadinessResult:
    assert_local(base_url)
    start = time.perf_counter()
    attempts = 0
    last_status: str | None = None
    if database_manager:
        health_url = f"{base_url.rstrip('/')}/web/database/list"
    elif version_info:
        health_url = f"{base_url.rstrip('/')}/web/webclient/version_info"
    else:
        health_url = f"{base_url.rstrip('/')}/web/health?db_server_status=true"

    with open_odoo_http_client(base_url, timeout=timeout) as http:
        while True:
            elapsed = time.perf_counter() - start

            if elapsed >= timeout:
                raise ReadinessTimeoutError(timeout=timeout, last_status=last_status)

            if alive_check is not None and not alive_check():
                raise ProcessExitedBeforeReady("Linked process exited before readiness was reached")

            attempts += 1

            try:
                response = _request_readiness(
                    http,
                    health_url,
                    version_info=version_info,
                    database_manager=database_manager,
                )
                # Odoo 13 predates /web/health. Only a missing route may use
                # its existing version endpoint; never mask a server error.
                legacy = False
                if (
                    not version_info
                    and not database_manager
                    and response.status_code == HTTPStatus.NOT_FOUND
                ):
                    response = _request_readiness(
                        http,
                        f"{base_url.rstrip('/')}/web/webclient/version_info",
                        version_info=True,
                        database_manager=False,
                    )
                    legacy = True
                if response.status_code == HTTPStatus.OK:
                    data = cast("dict[str, ModuleJsonValue]", response.json())
                    status = _readiness_status(
                        data,
                        version_info=version_info or legacy,
                        legacy=legacy,
                        database_manager=database_manager,
                    )
                    if status == "pass":
                        return ReadinessResult(
                            ok=True,
                            elapsed=time.perf_counter() - start,
                            attempts=attempts,
                            final_status=status,
                        )
                    last_status = status
            except (TransportError, TransportProtocolError, json.JSONDecodeError, ValueError):
                pass

            time.sleep(poll_interval)
