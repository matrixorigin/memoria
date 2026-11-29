"""Empty purge arrays must not conflict with an explicit deletion scope."""

import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaValidationError
from tests.conftest import BASE_URL

VALID = [
    {"memory_ids": [], "session_id": "session-1", "memory_types": ["working"]},
    {"memory_ids": [], "topic": "old notes", "memory_types": []},
    {"memory_ids": ["m1"], "memory_types": []},
    {"memory_ids": []},  # Explicit empty ID list is a server-side no-op.
]

INVALID = [
    {},
    {"memory_ids": ["m1"], "session_id": "session-1"},
    {"topic": "old notes", "memory_types": ["working"]},
]


@pytest.mark.parametrize("args", VALID)
def test_sync_purge_forwards_exact_scope(
    sync_client: MemoriaClient, httpx_mock: HTTPXMock, args: dict
) -> None:
    httpx_mock.add_response(
        method="POST",
        url=f"{BASE_URL}/v1/memories/purge", match_json=args, json={"purged": 0}
    )
    assert sync_client.memories.purge(**args).purged == 0


@pytest.mark.parametrize("args", VALID)
async def test_async_purge_forwards_exact_scope(
    async_client: AsyncMemoriaClient, httpx_mock: HTTPXMock, args: dict
) -> None:
    httpx_mock.add_response(
        method="POST",
        url=f"{BASE_URL}/v1/memories/purge", match_json=args, json={"purged": 0}
    )
    assert (await async_client.memories.purge(**args)).purged == 0


@pytest.mark.parametrize("args", INVALID)
async def test_purge_rejects_invalid_scope_before_sending(
    sync_client: MemoriaClient, async_client: AsyncMemoriaClient, httpx_mock: HTTPXMock, args: dict
) -> None:
    with pytest.raises(MemoriaValidationError):
        sync_client.memories.purge(**args)
    with pytest.raises(MemoriaValidationError):
        await async_client.memories.purge(**args)
    assert not httpx_mock.get_requests()
