"""Regression tests for filter scoping on memory list requests."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaValidationError
from tests.conftest import API_KEY, BASE_URL

EMPTY_PAGE = {"items": [], "next_cursor": None}


def test_list_forwards_subject_id(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(json=EMPTY_PAGE)

    with MemoriaClient(base_url=BASE_URL, api_key=API_KEY, max_retries=0) as client:
        client.memories.list(subject_id="subject/one")

    request = httpx_mock.get_request()
    assert request is not None
    assert request.url.path == "/v1/memories"
    assert request.url.params["subject_id"] == "subject/one"


def test_list_preserves_default_params(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(json=EMPTY_PAGE)

    with MemoriaClient(base_url=BASE_URL, api_key=API_KEY, max_retries=0) as client:
        client.memories.list()

    request = httpx_mock.get_request()
    assert request is not None
    assert dict(request.url.params) == {"limit": "100"}


@pytest.mark.asyncio
async def test_async_list_forwards_subject_id(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(json=EMPTY_PAGE)

    async with AsyncMemoriaClient(base_url=BASE_URL, api_key=API_KEY, max_retries=0) as client:
        await client.memories.list(subject_id="subject/one")

    request = httpx_mock.get_request()
    assert request is not None
    assert request.url.path == "/v1/memories"
    assert request.url.params["subject_id"] == "subject/one"


@pytest.mark.asyncio
async def test_async_list_preserves_default_params(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(json=EMPTY_PAGE)

    async with AsyncMemoriaClient(base_url=BASE_URL, api_key=API_KEY, max_retries=0) as client:
        await client.memories.list()

    request = httpx_mock.get_request()
    assert request is not None
    assert dict(request.url.params) == {"limit": "100"}


@pytest.mark.parametrize(
    "field", ["subject_id", "session_id", "memory_type", "branch", "trust_tier"]
)
@pytest.mark.parametrize("invalid", ["", " \t\u3000", []])
def test_list_rejects_ambiguous_filter(field: str, invalid: object) -> None:
    with MemoriaClient(base_url=BASE_URL, api_key=API_KEY, max_retries=0) as client:
        with patch.object(client, "_request", return_value=EMPTY_PAGE) as request:
            with pytest.raises(MemoriaValidationError, match=field):
                client.memories.list(**{field: invalid})
            request.assert_not_called()


@pytest.mark.parametrize(
    "field", ["subject_id", "session_id", "memory_type", "branch", "trust_tier"]
)
@pytest.mark.parametrize("invalid", ["", " \t\u3000", []])
async def test_async_list_rejects_ambiguous_filter(field: str, invalid: object) -> None:
    async with AsyncMemoriaClient(base_url=BASE_URL, api_key=API_KEY, max_retries=0) as client:
        with patch.object(client, "_arequest", return_value=EMPTY_PAGE) as request:
            with pytest.raises(MemoriaValidationError, match=field):
                await client.memories.list(**{field: invalid})
            request.assert_not_called()


async def test_list_preserves_combined_filters_and_pagination(httpx_mock: HTTPXMock) -> None:
    filters = {
        "subject_id": "组 A/1",
        "session_id": "s+1",
        "memory_type": "semantic",
        "branch": "feature/b",
        "trust_tier": "T2",
        "cursor": "ab" * 16,
    }
    httpx_mock.add_response(json=EMPTY_PAGE)
    httpx_mock.add_response(json=EMPTY_PAGE)
    with MemoriaClient(base_url=BASE_URL, api_key=API_KEY, max_retries=0) as sync:
        sync.memories.list(limit=7, **filters)
    async with AsyncMemoriaClient(base_url=BASE_URL, api_key=API_KEY, max_retries=0) as client:
        await client.memories.list(limit=7, **filters)
    requests = httpx_mock.get_requests()
    assert len(requests) == 2
    for request in requests:
        assert dict(request.url.params) == {"limit": "7", **filters}
