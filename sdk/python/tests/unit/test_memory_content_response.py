import pytest

from memoria.exceptions import MemoriaResponseError


@pytest.mark.parametrize("fields", [{}, {"content": None}, {"content": {"text": "hello"}}])
def test_store_requires_text_content(sync_client, httpx_mock, fields):
    httpx_mock.add_response(json={"memory_id": "m1", **fields})
    with pytest.raises(MemoriaResponseError, match="content"):
        sync_client.memories.store(content="hello")
    assert len(httpx_mock.get_requests()) == 1


async def test_list_preserves_empty_text(async_client, httpx_mock):
    httpx_mock.add_response(json={"items": [{"memory_id": "m1", "content": ""}]})
    page = await async_client.memories.list()
    assert page.items[0].content == ""
