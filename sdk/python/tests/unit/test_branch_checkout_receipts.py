"""An unconfirmed checkout must not look safe for subsequent implicit-branch writes."""

from __future__ import annotations

import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaResponseError
from tests.conftest import API_KEY, BASE_URL


@pytest.mark.parametrize("use_async", [False, True])
@pytest.mark.parametrize(
    "response",
    [
        {"text": "<html>Sign in</html>"},
        {"status_code": 204},
        {"json": {}},
        {"json": {"error": "checkout failed"}},
        {"json": {"status": "ok", "error": "checkout failed"}},
        {"json": {"status": "ok", "name": "main"}},
        {"json": {"status": "ok", "instance_id": "test", "db": True}},
        {"json": {"status": "ok", "branch": "main"}},
        {"json": {"status": "ok", "success": False}},
        {"json": {"result": "Switched to branch 'topic'", "branch": "main"}},
        {"json": {"result": "Switched to branch 'topic'", "success": False}},
        {"json": {"status": "error", "result": "Switched to branch 'topic'"}},
        {"json": {"result": "Switched to branch 'main'"}},
        {"json": {"result": "Switched to branch 'topic'. Checkout failed."}},
        {"json": {"result": ["Switched to branch 'topic'"]}},
    ],
)
async def test_checkout_rejects_unconfirmed_switch_without_replay(
    httpx_mock: HTTPXMock, use_async: bool, response: dict
) -> None:
    httpx_mock.add_response(method="POST", url=f"{BASE_URL}/v1/branches/topic/checkout", **response)
    with pytest.raises(MemoriaResponseError, match="branch checkout"):
        if use_async:
            async with AsyncMemoriaClient(BASE_URL, API_KEY) as client:
                await client.branches.checkout("topic")
        else:
            with MemoriaClient(BASE_URL, API_KEY) as sync_client:
                sync_client.branches.checkout("topic")
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize(
    ("name", "receipt"),
    [
        ("main", {"result": "Switched to branch 'main'"}),
        ("a.[x]主", {"result": "Switched to branch 'a.[x]主'. 3 memories on this branch."}),
        ("topic", {"status": "ok"}),
    ],
)
async def test_checkout_accepts_server_and_legacy_receipts(
    httpx_mock: HTTPXMock,
    sync_client: MemoriaClient,
    async_client: AsyncMemoriaClient,
    name: str,
    receipt: dict,
) -> None:
    httpx_mock.add_response(json=receipt)
    httpx_mock.add_response(json=receipt)
    assert sync_client.branches.checkout(name) is None
    assert await async_client.branches.checkout(name) is None
