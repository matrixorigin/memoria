"""Branch display names must occupy exactly one URL path segment."""

from __future__ import annotations

import httpx
import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaValidationError
from tests.conftest import API_KEY, BASE_URL

NAMES = [
    ("feature/实验", b"feature%2F%E5%AE%9E%E9%AA%8C"),
    ("target?mode=delete", b"target%3Fmode%3Ddelete"),
    ("target#part", b"target%23part"),
    ("literal%2Fname", b"literal%252Fname"),
    (".", b"%2E"),
    ("..", b"%2E%2E"),
    ("simple-name", b"simple-name"),
    (" a ", b"%20a%20"),
]
OPERATIONS = [
    ("checkout", b"/checkout", {}),
    ("diff", b"/diff", {}),
    ("diff_items", b"/diff-items", {"limit": 2}),
    ("merge", b"/merge", {}),
    ("delete", b"", {}),
    ("apply", b"/apply", {"adds": ["memory-1"]}),
    ("pick", b"/pick", {"selector": {"type": "key_list", "keys": ["memory-1"]}}),
]


def assert_branch_request(
    request: httpx.Request, encoded_name: bytes, suffix: bytes
) -> httpx.Response:
    assert request.url.raw_path.split(b"?", 1)[0] == b"/v1/branches/" + encoded_name + suffix
    if suffix == b"/diff-items":
        assert dict(request.url.params) == {"limit": "2"}
    else:
        assert not request.url.query
    if suffix == b"/checkout":
        return httpx.Response(200, json={"status": "ok"})
    if suffix == b"/apply":
        # Keep the path-encoding fixture faithful to the API's required receipt.
        return httpx.Response(
            200,
            json={
                "applied_adds": ["memory-1"],
                "applied_updates": [],
                "applied_removes": [],
                "applied_conflicts": [],
                "skipped_adds": [],
                "skipped_updates": [],
                "skipped_removes": [],
                "skipped_conflicts": [],
            },
        )
    return httpx.Response(200, json={})


@pytest.mark.parametrize("name,encoded_name", NAMES)
@pytest.mark.parametrize("operation,suffix,kwargs", OPERATIONS)
def test_sync_branch_name_is_one_segment(
    httpx_mock: HTTPXMock, name: str, encoded_name: bytes,
    operation: str, suffix: bytes, kwargs: dict,
) -> None:
    httpx_mock.add_callback(lambda request: assert_branch_request(request, encoded_name, suffix))
    with MemoriaClient(base_url=BASE_URL, api_key=API_KEY, max_retries=0) as client:
        getattr(client.branches, operation)(name, **kwargs)
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("name,encoded_name", NAMES)
@pytest.mark.parametrize("operation,suffix,kwargs", OPERATIONS)
async def test_async_branch_name_is_one_segment(
    httpx_mock: HTTPXMock, name: str, encoded_name: bytes,
    operation: str, suffix: bytes, kwargs: dict,
) -> None:
    httpx_mock.add_callback(lambda request: assert_branch_request(request, encoded_name, suffix))
    async with AsyncMemoriaClient(base_url=BASE_URL, api_key=API_KEY, max_retries=0) as client:
        await getattr(client.branches, operation)(name, **kwargs)
    assert len(httpx_mock.get_requests()) == 1


# The engine's diff-items response has five bounded categories, not a cursor.
# A mock that models this contract deliberately ignores query cursor values.
DIFF_PREVIEW = {
    "branch": "experiment",
    "against": "main",
    "added": [
        {"memory_id": "memory-1", "content": "example", "memory_type": "semantic"}
    ],
    "updated": [],
    "removed": [],
    "conflicts": [],
    "behind_main": [],
}


def diff_handler(calls):
    def handle(request):
        calls.append(request)
        return httpx.Response(200, json=DIFF_PREVIEW)
    return handle


@pytest.mark.parametrize("cursor", ["next-page", ""])
def test_sync_diff_items_does_not_report_the_first_page_as_a_later_page(cursor):
    calls = []
    with MemoriaClient(BASE_URL, API_KEY, max_retries=0) as client:
        client._http.close()
        client._http = httpx.Client(transport=httpx.MockTransport(diff_handler(calls)))
        assert client.branches.diff_items("experiment", limit=1) == DIFF_PREVIEW
        assert dict(calls[0].url.params) == {"limit": "1"}
        with pytest.raises(MemoriaValidationError, match="cursor"):
            client.branches.diff_items("experiment", limit=1, cursor=cursor)
    assert len(calls) == 1


@pytest.mark.parametrize("cursor", ["next-page", ""])
async def test_async_diff_items_does_not_report_the_first_page_as_a_later_page(cursor):
    calls = []
    async with AsyncMemoriaClient(BASE_URL, API_KEY, max_retries=0) as client:
        await client._ahttp.aclose()
        client._ahttp = httpx.AsyncClient(transport=httpx.MockTransport(diff_handler(calls)))
        assert await client.branches.diff_items("experiment", limit=1) == DIFF_PREVIEW
        assert dict(calls[0].url.params) == {"limit": "1"}
        with pytest.raises(MemoriaValidationError, match="cursor"):
            await client.branches.diff_items("experiment", limit=1, cursor=cursor)
    assert len(calls) == 1


@pytest.mark.parametrize("operation,suffix,kwargs", [*OPERATIONS, ("create", b"", {})])
@pytest.mark.parametrize("name", ["", None, b"main"])
@pytest.mark.parametrize("asynchronous", [False, True])
async def test_invalid_branch_name_never_sent(
    sync_client, async_client, httpx_mock, operation, suffix, kwargs, name, asynchronous
):
    with pytest.raises(MemoriaValidationError, match="branch name"):
        if asynchronous:
            await getattr(async_client.branches, operation)(name, **kwargs)
        else:
            getattr(sync_client.branches, operation)(name, **kwargs)
    assert not httpx_mock.get_requests()
