"""Contract for the explain metadata returned by retrieval endpoints."""

import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaResponseError


@pytest.mark.parametrize("metadata", ["basic", [], False])
def test_search_rejects_non_object_explain(
    sync_client: MemoriaClient, httpx_mock: HTTPXMock, metadata: object
) -> None:
    httpx_mock.add_response(json={"results": [], "explain": metadata})
    with pytest.raises(MemoriaResponseError, match="explain"):
        sync_client.memories.search("query", explain=True)


async def test_async_retrieve_rejects_non_object_explain(
    async_client: AsyncMemoriaClient, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(json={"results": [], "explain": 1})
    with pytest.raises(MemoriaResponseError, match="explain"):
        await async_client.memories.retrieve("query", explain=True)


@pytest.mark.parametrize("metadata", [None, {}, {"level": "basic"}])
def test_search_preserves_valid_explain(
    sync_client: MemoriaClient, httpx_mock: HTTPXMock, metadata: object
) -> None:
    httpx_mock.add_response(json={"results": [], "explain": metadata})
    assert sync_client.memories.search("query", explain=True).explain == metadata
