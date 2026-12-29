import pytest

from memoria.exceptions import MemoriaResponseError
from tests.conftest import BASE_URL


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


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
async def test_fulltext_keeps_distinct_hits_with_identical_text(
    sync_client, async_client, httpx_mock, asynchronous
):
    # Full-text search orders ties by descending ID. Identical snippets can
    # refer to different releases, each with its own metadata.
    hits = [
        ("a" * 32, "release notes", 1.25, {"version": "1.1"}),
        ("f" * 32, "release", 0.75, {"version": "1.0"}),
        ("c" * 32, "release", 0.75, {"version": "1.2"}),
    ]
    httpx_mock.add_response(
        method="POST",
        url=f"{BASE_URL}/v1/memories/fulltext-search",
        json=[
            {
                "memory_id": memory_id,
                "content": content,
                "retrieval_score": score,
                "extra_metadata": metadata,
            }
            for memory_id, content, score, metadata in hits
        ],
    )

    if asynchronous:
        result = await async_client.memories.fulltext_search("release notes")
    else:
        result = sync_client.memories.fulltext_search("release notes")

    assert [
        (hit.memory_id, hit.content, hit.retrieval_score, hit.extra_metadata)
        for hit in result.items
    ] == hits
