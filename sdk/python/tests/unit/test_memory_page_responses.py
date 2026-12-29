"""Malformed successful responses must not silently terminate pagination."""

import json

import pytest

from memoria import MemoriaResponseError
from tests.conftest import BASE_URL, MEMORY_STUB

INVALID_PAGES = [{}, {"items": {}}, {"items": ""}, {"items": None}, [], "oops", 42]
INVALID_PAGES += [
    {"items": [MEMORY_STUB], "next_cursor": cursor}
    for cursor in [False, True, 0, 1, 1.5, [], {}, "", "abc", "g" * 32, "０" * 32]
]


@pytest.mark.parametrize("payload", INVALID_PAGES)
@pytest.mark.parametrize("operation", ["list", "query"])
def test_invalid_page_sync(sync_client, httpx_mock, payload, operation):
    httpx_mock.add_response(json=payload)
    kwargs = {"subject_id": "subject"} if operation == "query" else {}
    with pytest.raises(MemoriaResponseError, match="memory page"):
        getattr(sync_client.memories, operation)(**kwargs)
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("payload", INVALID_PAGES)
@pytest.mark.parametrize("operation", ["list", "query"])
async def test_invalid_page_async(async_client, httpx_mock, payload, operation):
    httpx_mock.add_response(json=payload)
    kwargs = {"subject_id": "subject"} if operation == "query" else {}
    with pytest.raises(MemoriaResponseError, match="memory page"):
        await getattr(async_client.memories, operation)(**kwargs)
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("items", [[], [MEMORY_STUB]])
@pytest.mark.parametrize("cursor_fields", [{}, {"next_cursor": None}, {"next_cursor": "a" * 32}])
@pytest.mark.parametrize("operation", ["list", "query"])
def test_valid_page_sync(sync_client, httpx_mock, items, cursor_fields, operation):
    httpx_mock.add_response(json={"items": items, **cursor_fields, "future_field": True})
    kwargs = {"subject_id": "subject"} if operation == "query" else {}
    page = getattr(sync_client.memories, operation)(**kwargs)
    assert [m.memory_id for m in page.items] == [m["memory_id"] for m in items]
    assert page.next_cursor == cursor_fields.get("next_cursor")


@pytest.mark.parametrize("items", [[], [MEMORY_STUB]])
@pytest.mark.parametrize("cursor_fields", [{}, {"next_cursor": None}, {"next_cursor": "a" * 32}])
@pytest.mark.parametrize("operation", ["list", "query"])
async def test_valid_page_async(async_client, httpx_mock, items, cursor_fields, operation):
    httpx_mock.add_response(json={"items": items, **cursor_fields, "future_field": True})
    kwargs = {"subject_id": "subject"} if operation == "query" else {}
    page = await getattr(async_client.memories, operation)(**kwargs)
    assert [m.memory_id for m in page.items] == [m["memory_id"] for m in items]
    assert page.next_cursor == cursor_fields.get("next_cursor")


@pytest.mark.parametrize("operation", ["list", "query"])
def test_repeated_page_cursor_sync(sync_client, httpx_mock, operation):
    cursor = "a" * 32
    httpx_mock.add_response(json={"items": [MEMORY_STUB], "next_cursor": cursor})
    with pytest.raises(MemoriaResponseError, match="next_cursor"):
        getattr(sync_client.memories, operation)(subject_id="subject", cursor=cursor)
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("operation", ["list", "query"])
async def test_repeated_page_cursor_async(async_client, httpx_mock, operation):
    cursor = "a" * 32
    httpx_mock.add_response(json={"items": [], "next_cursor": cursor})
    with pytest.raises(MemoriaResponseError, match="next_cursor"):
        await getattr(async_client.memories, operation)(subject_id="subject", cursor=cursor)
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("operation", ["list", "query"])
@pytest.mark.parametrize("next_cursor", [None, "a" * 32])
def test_page_cursor_advances_or_ends(sync_client, httpx_mock, operation, next_cursor):
    httpx_mock.add_response(json={"items": [MEMORY_STUB], "next_cursor": next_cursor})
    page = getattr(sync_client.memories, operation)(subject_id="subject", cursor="b" * 32)
    assert page.next_cursor == next_cursor


@pytest.mark.parametrize("operation", ["list", "query"])
@pytest.mark.parametrize("next_cursor", [None, "a" * 32])
async def test_async_page_cursor_advances_or_ends(async_client, httpx_mock, operation, next_cursor):
    httpx_mock.add_response(json={"items": [MEMORY_STUB], "next_cursor": next_cursor})
    page = await getattr(async_client.memories, operation)(subject_id="subject", cursor="b" * 32)
    assert page.next_cursor == next_cursor
    assert [memory.memory_id for memory in page.items] == [MEMORY_STUB["memory_id"]]
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
async def test_filtered_query_can_resume_after_a_repeated_page(
    sync_client, async_client, httpx_mock, asynchronous
):
    url = f"{BASE_URL}/v1/memories/query"
    filters = {"scene": "复盘", "archived": False, "revision": 0}
    cursor = "f" * 32
    first_row = {"memory_id": cursor, "content": "最新记录"}
    last_row = {"memory_id": "d" * 32, "content": "上一条记录"}

    async def query(token=None):
        kwargs = {"extra_metadata_filter": filters, "limit": 1, "cursor": token}
        if asynchronous:
            return await async_client.memories.query(**kwargs)
        return sync_client.memories.query(**kwargs)

    # The second response repeats the entire first page, including its cursor.
    for _ in range(2):
        httpx_mock.add_response(
            method="POST", url=url, json={"items": [first_row], "next_cursor": cursor}
        )
    first = await query()
    assert first.next_cursor == cursor
    with pytest.raises(MemoriaResponseError, match="next_cursor"):
        await query(first.next_cursor)
    assert len(httpx_mock.get_requests()) == 2

    # Only the caller resumes from the last valid cursor.
    httpx_mock.add_response(method="POST", url=url, json={"items": [last_row], "next_cursor": None})
    last = await query(first.next_cursor)
    assert last.next_cursor is None
    assert [item.memory_id for item in first.items + last.items] == [cursor, last_row["memory_id"]]

    requests = [json.loads(request.content) for request in httpx_mock.get_requests()]
    assert [body.get("cursor") for body in requests] == [None, cursor, cursor]
    for body in requests:
        assert body["limit"] == 1
        metadata = body["extra_metadata_filter"]
        assert metadata["scene"] == "复盘"
        assert metadata["archived"] is False
        assert type(metadata["revision"]) is int and metadata["revision"] == 0
