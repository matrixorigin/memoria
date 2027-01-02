"""Memory type filters must reach the list endpoint as their stored text."""

from enum import Enum

import httpx
import pytest


class MemoryType(str, Enum):
    SEMANTIC = "semantic"


@pytest.mark.parametrize("use_async", [False, True])
@pytest.mark.parametrize("memory_type", ["semantic", MemoryType.SEMANTIC], ids=["text", "enum"])
async def test_list_filters_by_memory_type_value(
    sync_client, async_client, httpx_mock, use_async, memory_type
):
    row = {"memory_id": "a" * 32, "content": "Release notes", "memory_type": "semantic"}

    def list_matching(request):
        matches = request.url.params["memory_type"] == row["memory_type"]
        return httpx.Response(200, json={"items": [row] if matches else []})

    httpx_mock.add_callback(list_matching, method="GET")
    if use_async:
        page = await async_client.memories.list(memory_type=memory_type)
    else:
        page = sync_client.memories.list(memory_type=memory_type)

    assert httpx_mock.get_request().url.params["memory_type"] == "semantic"
    assert [item.content for item in page.items] == ["Release notes"]
