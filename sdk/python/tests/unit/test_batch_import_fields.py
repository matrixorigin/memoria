"""Batch writes require an array of objects without single-store import fields."""

from __future__ import annotations

import json

import pytest
from pytest_httpx import HTTPXMock

from memoria import (
    AsyncMemoriaClient,
    MemoriaClient,
    MemoriaUnprocessableError,
    MemoriaValidationError,
)
from tests.conftest import API_KEY, BASE_URL, MEMORY_STUB


async def _store_batch(use_async: bool, items: list[dict]) -> None:
    if use_async:
        async with AsyncMemoriaClient(BASE_URL, API_KEY, max_retries=0) as client:
            await client.memories.store_batch(items, branch="main")
    else:
        with MemoriaClient(BASE_URL, API_KEY, max_retries=0) as sync_client:
            sync_client.memories.store_batch(items, branch="main")


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    ("items", "message"),
    [
        (None, "items must be"),
        ({"content": "one"}, "items must be"),
        ([{"content": "one"}, "two"], r"items\[1\] must be"),
        ([{"content": "one"}, b"two"], r"items\[1\] must be"),
    ],
)
async def test_invalid_batch_shape_fails_before_dispatch(
    httpx_mock: HTTPXMock, use_async: bool, items: object, message: str
) -> None:
    httpx_mock.add_response(status_code=422, text="invalid batch", is_optional=True)
    with pytest.raises(MemoriaValidationError, match=f"store_batch: {message}"):
        await _store_batch(use_async, items)  # type: ignore[arg-type]
    assert not httpx_mock.get_requests()


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
async def test_batch_tuple_still_sends_an_array(httpx_mock: HTTPXMock, use_async: bool) -> None:
    items = ({"content": "one"}, {"content": "two"})
    httpx_mock.add_response(status_code=201, json=[MEMORY_STUB, MEMORY_STUB])
    await _store_batch(use_async, items)  # type: ignore[arg-type]
    request = httpx_mock.get_request()
    assert request is not None
    assert json.loads(request.content) == {"memories": list(items), "branch": "main"}


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("idempotency_key", "import-1"),
        ("idempotency_key", ""),
        ("observed_at", "2024-02-03T04:05:06Z"),
        ("observed_at", ""),
        ("initial_confidence", 0),
        ("initial_confidence", 0.42),
        ("initial_confidence", float("nan")),
    ],
)
async def test_single_store_fields_reject_whole_batch_before_dispatch(
    httpx_mock: HTTPXMock, use_async: bool, field: str, value: object
) -> None:
    items = [{"content": "first"}, {"content": "second", field: value}]
    with pytest.raises(MemoriaValidationError, match=field):
        await _store_batch(use_async, items)
    assert not httpx_mock.get_requests()


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
async def test_batch_preserves_nulls_and_nested_metadata(
    httpx_mock: HTTPXMock, use_async: bool
) -> None:
    items = [
        {
            "content": "ordinary",
            "idempotency_key": None,
            "observed_at": None,
            "initial_confidence": None,
            "extra_metadata": {"observed_at": "imported", "initial_confidence": 0.5},
        }
    ]
    expected = json.dumps(items, sort_keys=True)
    httpx_mock.add_response(status_code=201, json=[MEMORY_STUB])
    await _store_batch(use_async, items)
    request = httpx_mock.get_request()
    assert request is not None
    assert json.loads(request.content) == {"memories": json.loads(expected), "branch": "main"}
    assert json.dumps(items, sort_keys=True) == expected


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
async def test_batch_preserves_server_validation_errors(
    httpx_mock: HTTPXMock, use_async: bool
) -> None:
    httpx_mock.add_response(status_code=422, json={"detail": "invalid memory type"})
    with pytest.raises(MemoriaUnprocessableError, match="invalid memory type"):
        await _store_batch(use_async, [{"content": "fact", "memory_type": "unknown"}])
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("location", ["batch", "second_item"])
@pytest.mark.parametrize("invalid", ["", "\u3000", " release", "release\t", False])
async def test_batch_rejects_ambiguous_branch_before_any_write(
    httpx_mock, sync_client, async_client, use_async, location, invalid
):
    items = [{"content": "first"}, {"content": "second"}]
    branch = "release"
    if location == "batch":
        branch = invalid
    else:
        items[1]["branch"] = invalid
    httpx_mock.add_response(status_code=201, json=[MEMORY_STUB, MEMORY_STUB], is_optional=True)

    with pytest.raises(MemoriaValidationError, match="branch"):
        if use_async:
            await async_client.memories.store_batch(items, branch=branch)
        else:
            sync_client.memories.store_batch(items, branch=branch)
    assert not httpx_mock.get_requests()


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("branch", [None, "release 分支"])
async def test_batch_preserves_exact_branch_and_unrelated_metadata(
    httpx_mock, sync_client, async_client, use_async, branch
):
    items = [
        {"content": "first", "branch": None},
        {"content": "second", "branch": branch, "extra_metadata": {"branch": " padded "}},
    ]
    expected = json.loads(json.dumps({"memories": items}))
    if branch is not None:
        expected["branch"] = branch
    httpx_mock.add_response(status_code=201, json=[MEMORY_STUB, MEMORY_STUB])

    if use_async:
        await async_client.memories.store_batch(items, branch=branch)
    else:
        sync_client.memories.store_batch(items, branch=branch)
    assert json.loads(httpx_mock.get_request().content) == expected
    assert items == expected["memories"]
