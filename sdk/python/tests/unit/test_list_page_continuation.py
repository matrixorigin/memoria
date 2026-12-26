"""The server's list-page cursor, not the page size, determines continuation."""

import httpx
import pytest

from memoria import AsyncMemoriaClient, MemoriaClient

BASE_URL = "https://memoria.invalid"
LIST_URL = f"{BASE_URL}/v1/memories"
LIMIT = 2

PAGE_ROWS = [
    [
        {"memory_id": "f" * 32, "content": "Release notes", "memory_type": "semantic"},
        {"memory_id": "e" * 32, "content": "中文记录", "memory_type": "episodic"},
    ],
    [{"memory_id": "d" * 32, "content": "Short page", "memory_type": "working"}],
    [
        {"memory_id": "c" * 32, "content": "Final page, first", "memory_type": "procedural"},
        {"memory_id": "b" * 32, "content": "Final page, last", "memory_type": "semantic"},
    ],
]
# The second page is shorter than requested but has a continuation cursor.
# The final page is full but is explicitly terminal.
# Keep the same hexadecimal IDs but vary the spelling so rebuilding a cursor
# from the final row or normalizing its case cannot pass unnoticed.
NEXT_CURSORS = ["eE" * 16, "Dd" * 16, None]


def prepare_pages(httpx_mock):
    cursor = None
    for rows, next_cursor in zip(PAGE_ROWS, NEXT_CURSORS):
        params = {"limit": str(LIMIT)}
        if cursor is not None:
            params["cursor"] = cursor
        httpx_mock.add_response(
            method="GET",
            url=httpx.URL(LIST_URL, params=params),
            json={"items": rows, "next_cursor": next_cursor},
        )
        cursor = next_cursor


def assert_page(page, index):
    assert [(item.memory_id, item.content, item.memory_type) for item in page.items] == [
        (row["memory_id"], row["content"], row["memory_type"]) for row in PAGE_ROWS[index]
    ]
    assert page.next_cursor == NEXT_CURSORS[index]


def assert_requests(httpx_mock):
    assert [dict(request.url.params) for request in httpx_mock.get_requests()] == [
        {"limit": "2"},
        {"limit": "2", "cursor": NEXT_CURSORS[0]},
        {"limit": "2", "cursor": NEXT_CURSORS[1]},
    ]


def test_sync_list_preserves_server_page_continuations(httpx_mock):
    prepare_pages(httpx_mock)
    with MemoriaClient(base_url=BASE_URL, api_key="synthetic-key", max_retries=0) as client:
        cursor = None
        for index in range(len(PAGE_ROWS)):
            page = client.memories.list(limit=LIMIT, cursor=cursor)
            assert_page(page, index)
            cursor = page.next_cursor
        assert cursor is None
    assert_requests(httpx_mock)


@pytest.mark.asyncio
async def test_async_list_preserves_server_page_continuations(httpx_mock):
    prepare_pages(httpx_mock)
    async with AsyncMemoriaClient(
        base_url=BASE_URL, api_key="synthetic-key", max_retries=0
    ) as client:
        cursor = None
        for index in range(len(PAGE_ROWS)):
            page = await client.memories.list(limit=LIMIT, cursor=cursor)
            assert_page(page, index)
            cursor = page.next_cursor
        assert cursor is None
    assert_requests(httpx_mock)
