"""Regression tests for historical single-memory imports."""

from __future__ import annotations

import json

import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaValidationError
from tests.conftest import API_KEY, BASE_URL, MEMORY_STUB

OBSERVED_AT = "2024-02-03T04:05:06Z"


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("key", [None, "import-key"])
@pytest.mark.parametrize(
    "confidence", [float("nan"), float("inf"), -float("inf"), -0.01, 1.01, True, "0.5", 10**400]
)
async def test_store_rejects_invalid_confidence_before_dispatch(
    sync_client, async_client, httpx_mock, asynchronous, key, confidence
):
    httpx_mock.add_response(is_optional=True, json=MEMORY_STUB)
    kwargs = {"initial_confidence": confidence, "idempotency_key": key, "branch": "main"}
    with pytest.raises(MemoriaValidationError, match="initial_confidence"):
        if asynchronous:
            await async_client.memories.store("fact", **kwargs)
        else:
            sync_client.memories.store("fact", **kwargs)
    assert not httpx_mock.get_requests()


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("confidence", [0, 1])
async def test_store_preserves_confidence_boundaries(
    sync_client, async_client, httpx_mock, asynchronous, confidence
):
    httpx_mock.add_response(json=MEMORY_STUB)
    if asynchronous:
        await async_client.memories.store("fact", initial_confidence=confidence)
    else:
        sync_client.memories.store("fact", initial_confidence=confidence)
    assert json.loads(httpx_mock.get_request().content)["initial_confidence"] == confidence


@pytest.mark.parametrize(
    ("idempotency_key", "expected_path"),
    [(None, "/v1/memories"), ("import-key", "/v1/memories/idempotent")],
)
def test_store_forwards_import_fields(
    httpx_mock: HTTPXMock, idempotency_key: str | None, expected_path: str
) -> None:
    httpx_mock.add_response(json=MEMORY_STUB)

    with MemoriaClient(base_url=BASE_URL, api_key=API_KEY, max_retries=0) as client:
        client.memories.store(
            "historical fact",
            observed_at=OBSERVED_AT,
            initial_confidence=0.42,
            branch="main" if idempotency_key else None,
            idempotency_key=idempotency_key,
        )

    request = httpx_mock.get_request()
    assert request is not None
    assert request.url.path == expected_path
    body = json.loads(request.content)
    assert body["observed_at"] == OBSERVED_AT
    assert body["initial_confidence"] == 0.42


def test_store_preserves_import_field_defaults(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(json=MEMORY_STUB)

    with MemoriaClient(base_url=BASE_URL, api_key=API_KEY, max_retries=0) as client:
        client.memories.store("current fact")

    request = httpx_mock.get_request()
    assert request is not None
    body = json.loads(request.content)
    assert "observed_at" not in body
    assert "initial_confidence" not in body


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("idempotency_key", "expected_path"),
    [(None, "/v1/memories"), ("import-key", "/v1/memories/idempotent")],
)
async def test_async_store_forwards_import_fields(
    httpx_mock: HTTPXMock, idempotency_key: str | None, expected_path: str
) -> None:
    httpx_mock.add_response(json=MEMORY_STUB)

    async with AsyncMemoriaClient(base_url=BASE_URL, api_key=API_KEY, max_retries=0) as client:
        await client.memories.store(
            "historical fact",
            observed_at=OBSERVED_AT,
            initial_confidence=0.42,
            branch="main" if idempotency_key else None,
            idempotency_key=idempotency_key,
        )

    request = httpx_mock.get_request()
    assert request is not None
    assert request.url.path == expected_path
    body = json.loads(request.content)
    assert body["observed_at"] == OBSERVED_AT
    assert body["initial_confidence"] == 0.42


@pytest.mark.asyncio
async def test_async_store_preserves_import_field_defaults(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(json=MEMORY_STUB)

    async with AsyncMemoriaClient(base_url=BASE_URL, api_key=API_KEY, max_retries=0) as client:
        await client.memories.store("current fact")

    request = httpx_mock.get_request()
    assert request is not None
    body = json.loads(request.content)
    assert "observed_at" not in body
    assert "initial_confidence" not in body
