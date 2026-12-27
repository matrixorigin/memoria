"""Check the /health acknowledgement through both public clients."""

import httpx
import pytest

from memoria import MemoriaConnectionError, MemoriaResponseError, MemoriaServerError
from tests.conftest import BASE_URL


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    "response",
    [
        {"text": "ok"},
        {"text": "ok\n"},
        {"json": {"status": "ok", "instance_id": "test"}},
        {"json": {"status": "ok", "ok": True}},
        {"json": {"status": "ok", "component": {"ok": False}}},
        {"json": {"status": "ok", "success": True, "error": None}},
        {"json": {"status": "ok", "error": ""}},
        {"status_code": 204},
        {"content": b""},
        {"content": b"null", "headers": {"content-type": "application/json"}},
    ],
)
async def test_ping_accepts_health_acknowledgement(
    sync_client, async_client, httpx_mock, asynchronous, response
):
    httpx_mock.add_response(method="GET", url=f"{BASE_URL}/health", **response)
    result = await async_client.ping() if asynchronous else sync_client.ping()
    assert result is True


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    "response",
    [
        {"text": "<html>Welcome</html>"},
        {"json": {"error": "unavailable"}},
        {"json": {"status": "ok", "ok": False}},
        {"json": {"status": "ok", "ok": False, "success": True}},
        {"json": {"status": "ok", "success": False}},
        {"json": {"status": "ok", "error": "unavailable"}},
        {"json": {"status": "ok", "success": False, "error": "unavailable"}},
        {"json": {"status": "ok", "success": True, "error": {"code": "degraded"}}},
        {"json": {"status": "error"}},
        {"json": {"status": True}},
        {"json": ["ok"]},
    ],
)
async def test_ping_rejects_unrecognized_success(
    sync_client, async_client, httpx_mock, asynchronous, response
):
    httpx_mock.add_response(**response)
    with pytest.raises(MemoriaResponseError, match="health"):
        if asynchronous:
            await async_client.ping()
        else:
            sync_client.ping()
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_ping_preserves_http_and_connection_errors(
    sync_client, async_client, httpx_mock, asynchronous
):
    httpx_mock.add_response(status_code=503, json={"status": "degraded"})
    httpx_mock.add_exception(httpx.ConnectError("offline"))
    for error in (MemoriaServerError, MemoriaConnectionError):
        with pytest.raises(error):
            if asynchronous:
                await async_client.ping()
            else:
                sync_client.ping()
