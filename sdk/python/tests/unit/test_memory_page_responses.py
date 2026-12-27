"""Malformed successful responses must not silently terminate pagination."""

import pytest

from memoria import MemoriaResponseError
from tests.conftest import MEMORY_STUB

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
