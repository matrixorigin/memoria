"""A valid snapshot name cannot override an explicit creation failure."""

import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaResponseError
from tests.conftest import API_KEY, BASE_URL


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    "fields",
    [
        {"success": False},
        {"ok": False},
        {"ok": False, "success": True},
        {"error": "not created"},
        {"success": False, "error": "not created"},
        {"success": True, "error": {"code": "not_created"}},
    ],
)
async def test_create_rejects_explicit_failure_without_replay(
    httpx_mock: HTTPXMock, asynchronous: bool, fields: dict
) -> None:
    httpx_mock.add_response(
        method="POST",
        url=f"{BASE_URL}/v1/snapshots",
        status_code=201,
        json={"name": "backup", **fields},
    )
    with pytest.raises(MemoriaResponseError, match="snapshot creation"):
        if asynchronous:
            async with AsyncMemoriaClient(BASE_URL, API_KEY) as client:
                await client.snapshots.create("backup")
        else:
            with MemoriaClient(BASE_URL, API_KEY) as sync:
                sync.snapshots.create("backup")
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    "fields", [{}, {"ok": True}, {"success": True, "error": None}, {"error": ""}]
)
async def test_create_preserves_server_selected_name(
    httpx_mock: HTTPXMock,
    sync_client: MemoriaClient,
    async_client: AsyncMemoriaClient,
    asynchronous: bool,
    fields: dict,
) -> None:
    httpx_mock.add_response(status_code=201, json={"name": "backup-1", **fields})
    if asynchronous:
        snapshot = await async_client.snapshots.create("backup")
    else:
        snapshot = sync_client.snapshots.create("backup")
    assert snapshot.name == "backup-1"
