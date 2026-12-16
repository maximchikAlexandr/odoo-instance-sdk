import pytest

from odoo_instance_sdk.exceptions import PublicationError
from odoo_instance_sdk.models import RuntimeState
from odoo_instance_sdk.resources.monitor.collection_parts.snapshot import _SnapshotMixin
from odoo_instance_sdk.resources.publication import _probe_runtime_health
from tests.fixtures.transport import make_http_client, make_response, patch_open_odoo_http_client


@pytest.mark.parametrize("consumer", ["publication", "monitor"])
@pytest.mark.parametrize(
    ("status", "payload", "version", "ready"),
    [
        (404, {}, "13.0", True),
        (404, {}, "19.0", False),
        (404, {}, "", False),
        (500, {}, "13.0", False),
        (200, {"status": "pass"}, "", True),
        (200, {"status": "fail"}, "", False),
    ],
)
def test_health_compatibility_is_consistent(
    consumer: str, status: int, payload: dict[str, str], version: str, ready: bool
) -> None:
    http = make_http_client()
    http.get.return_value = make_response(status_code=status, json_data=payload)
    http.post.return_value = make_response(json_data={"result": {"server_version": version}})
    with patch_open_odoo_http_client(http):
        if consumer == "publication":
            if ready:
                _probe_runtime_health("http://127.0.0.1:8003")
            else:
                with pytest.raises(PublicationError):
                    _probe_runtime_health("http://127.0.0.1:8003")
        else:
            state = _SnapshotMixin()._probe_readiness("http://127.0.0.1:8003")
            assert state == (RuntimeState.READY if ready else RuntimeState.NOT_READY)
    if status == 404:
        http.post.assert_called_once_with(
            "http://127.0.0.1:8003/web/webclient/version_info", json={}
        )
    else:
        http.post.assert_not_called()
