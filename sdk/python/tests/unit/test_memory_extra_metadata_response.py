import pytest

from memoria.exceptions import MemoriaResponseError


@pytest.mark.parametrize("metadata", [[], [["source", "chat"]], "chat", False, 0])
def test_store_rejects_non_object_metadata(sync_client, httpx_mock, metadata):
    httpx_mock.add_response(json={"memory_id": "m1", "content": "hi", "extra_metadata": metadata})
    with pytest.raises(MemoriaResponseError, match="extra_metadata"):
        sync_client.memories.store(content="hi")


async def test_list_rejects_invalid_metadata_in_page(async_client, httpx_mock):
    item = {"memory_id": "m1", "content": "hi", "extra_metadata": ["chat"]}
    httpx_mock.add_response(json={"items": [item]})
    with pytest.raises(MemoriaResponseError, match="extra_metadata"):
        await async_client.memories.list()


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"extra_metadata": None},
        {"extra_metadata": {}},
        {"extra_metadata": {"source": ["chat", {"id": 2}]}},
    ],
)
async def test_list_preserves_optional_metadata(async_client, httpx_mock, fields):
    httpx_mock.add_response(json={"items": [{"memory_id": "m1", "content": "hi", **fields}]})
    page = await async_client.memories.list()
    assert page.items[0].extra_metadata == fields.get("extra_metadata")
