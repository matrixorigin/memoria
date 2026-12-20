"""Batch writes cannot carry fields reserved for individual memory imports."""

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
