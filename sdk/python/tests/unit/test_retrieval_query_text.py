"""Query text must survive JSON encoding before retrieval can run."""

import json

import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaValidationError


@pytest.mark.parametrize("method", ["retrieve", "search"])
@pytest.mark.parametrize("use_async", [False, True])
async def test_retrieval_query_text(
    httpx_mock: HTTPXMock,
    sync_client: MemoriaClient,
    async_client: AsyncMemoriaClient,
    method: str,
    use_async: bool,
) -> None:
    async def lookup(query: object) -> None:
        if use_async:
            await getattr(async_client.memories, method)(query)
        else:
            getattr(sync_client.memories, method)(query)

    for invalid in ("topic\ud800", None, ["topic"]):
        with pytest.raises(MemoriaValidationError, match=f"{method}: query"):
            await lookup(invalid)
    assert httpx_mock.get_requests() == []

    httpx_mock.add_response(json=[])
    await lookup("话题 🔎")
    assert json.loads(httpx_mock.get_request().content)["query"] == "话题 🔎"
