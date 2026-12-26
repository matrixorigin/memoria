"""Bulk snapshot deletion must not swallow an explicit failure acknowledgement."""

import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaResponseError
from tests.conftest import API_KEY, BASE_URL


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    "receipt",
    [
        {"success": False},
        {"ok": False, "deleted": 0},
        {"success": True, "error": {"code": "delete_failed"}},
    ],
)
async def test_bulk_delete_reports_explicit_failure(
    httpx_mock: HTTPXMock, asynchronous: bool, receipt: dict
) -> None:
    httpx_mock.add_response(
        method="POST",
        url=f"{BASE_URL}/v1/snapshots/delete",
        match_json={"names": ["backup"]},
        json=receipt,
    )
    with pytest.raises(MemoriaResponseError, match="snapshot bulk delete"):
        if asynchronous:
            async with AsyncMemoriaClient(BASE_URL, API_KEY) as client:
                await client.snapshots.delete(names=["backup"])
        else:
            with MemoriaClient(BASE_URL, API_KEY) as client:
                client.snapshots.delete(names=["backup"])
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    "receipt",
    [{"result": "Deleted 0 snapshot(s): "}, {"deleted": 1}, {"success": True, "error": None}],
)
async def test_bulk_delete_preserves_success_receipts(
    httpx_mock: HTTPXMock,
    sync_client: MemoriaClient,
    async_client: AsyncMemoriaClient,
    asynchronous: bool,
    receipt: dict,
) -> None:
    httpx_mock.add_response(
        method="POST",
        url=f"{BASE_URL}/v1/snapshots/delete",
        match_json={"prefix": "backup"},
        json=receipt,
    )
    if asynchronous:
        assert await async_client.snapshots.delete(prefix="backup") is None
    else:
        assert sync_client.snapshots.delete(prefix="backup") is None
    assert len(httpx_mock.get_requests()) == 1
