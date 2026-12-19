"""Regression tests for the deduplicated observe endpoint."""

from __future__ import annotations

import json

import httpx
import pytest
from pytest_httpx import HTTPXMock

from memoria import (
    AsyncMemoriaClient,
    MemoriaClient,
    MemoriaUnprocessableError,
    MemoriaValidationError,
)
from tests.conftest import API_KEY, BASE_URL

MESSAGES = [{"role": "user", "content": "Remember this preference"}]
OBSERVE_RESPONSE = {"memories": [{"memory_id": "mem_1"}]}


def test_observe_deduplicated_forwards_exclusions(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(json=OBSERVE_RESPONSE)

    with MemoriaClient(base_url=BASE_URL, api_key=API_KEY, max_retries=0) as client:
        result = client.observe_deduplicated(
            MESSAGES,
            exclude_memory_ids=["mem_explicit"],
            session_id="session-1",
            subject_id="subject-1",
            branch="feature-1",
        )

    assert result.memories == OBSERVE_RESPONSE["memories"]
    request = httpx_mock.get_request()
    assert request is not None
    assert request.url.path == "/v1/observe/deduplicated"
    assert json.loads(request.content) == {
        "messages": MESSAGES,
        "exclude_memory_ids": ["mem_explicit"],
        "session_id": "session-1",
        "subject_id": "subject-1",
        "branch": "feature-1",
    }


def test_observe_default_body_is_unchanged(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(json=OBSERVE_RESPONSE)

    with MemoriaClient(base_url=BASE_URL, api_key=API_KEY, max_retries=0) as client:
        client.observe(MESSAGES)

    request = httpx_mock.get_request()
    assert request is not None
    assert json.loads(request.content) == {"messages": MESSAGES}


@pytest.mark.asyncio
async def test_async_observe_deduplicated_forwards_exclusions(
    httpx_mock: HTTPXMock,
) -> None:
    httpx_mock.add_response(json=OBSERVE_RESPONSE)

    async with AsyncMemoriaClient(base_url=BASE_URL, api_key=API_KEY, max_retries=0) as client:
        result = await client.observe_deduplicated(
            MESSAGES,
            exclude_memory_ids=["mem_explicit"],
            session_id="session-1",
            subject_id="subject-1",
            branch="feature-1",
        )

    assert result.memories == OBSERVE_RESPONSE["memories"]
    request = httpx_mock.get_request()
    assert request is not None
    assert request.url.path == "/v1/observe/deduplicated"
    assert json.loads(request.content) == {
        "messages": MESSAGES,
        "exclude_memory_ids": ["mem_explicit"],
        "session_id": "session-1",
        "subject_id": "subject-1",
        "branch": "feature-1",
    }


@pytest.mark.asyncio
async def test_async_observe_default_body_is_unchanged(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(json=OBSERVE_RESPONSE)

    async with AsyncMemoriaClient(base_url=BASE_URL, api_key=API_KEY, max_retries=0) as client:
        await client.observe(MESSAGES)

    request = httpx_mock.get_request()
    assert request is not None
    assert json.loads(request.content) == {"messages": MESSAGES}


async def _observe_with_ids(use_async: bool, ids: list[str], *, retries: int = 0) -> None:
    if use_async:
        async with AsyncMemoriaClient(BASE_URL, API_KEY, max_retries=retries) as client:
            await client.observe_deduplicated(MESSAGES, exclude_memory_ids=ids)
    else:
        with MemoriaClient(BASE_URL, API_KEY, max_retries=retries) as sync_client:
            sync_client.observe_deduplicated(MESSAGES, exclude_memory_ids=ids)


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    "ids",
    [
        pytest.param([], id="empty"),
        pytest.param(["id"] * 101, id="too-many"),
        pytest.param(["valid", ""], id="empty-second-id"),
        pytest.param(["a" * 201], id="too-long"),
        pytest.param(["id\n"], id="newline"),
        pytest.param(["a.b"], id="punctuation"),
        pytest.param(["é"], id="non-ascii"),
        pytest.param(["\ud800"], id="unpaired-surrogate"),
        pytest.param([123], id="number"),
        pytest.param("id", id="string-instead-of-array"),
        pytest.param(None, id="missing"),
    ],
)
async def test_reject_invalid_exclusions_before_dispatch(
    httpx_mock: HTTPXMock, use_async: bool, ids: list[str]
) -> None:
    httpx_mock.add_response(status_code=422, text="invalid observe exclusions", is_optional=True)
    with pytest.raises(MemoriaValidationError, match="exclude_memory_ids"):
        await _observe_with_ids(use_async, ids)
    assert not httpx_mock.get_requests()


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
async def test_preserve_exclusion_boundaries_and_duplicates(
    httpx_mock: HTTPXMock, use_async: bool
) -> None:
    ids = ["A", "m_2-" * 50] + ["a"] * 98
    original = ids.copy()
    httpx_mock.add_response(json=OBSERVE_RESPONSE)
    await _observe_with_ids(use_async, ids)
    request = httpx_mock.get_request()
    assert request is not None
    assert json.loads(request.content) == {"messages": MESSAGES, "exclude_memory_ids": original}
    assert ids == original


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
async def test_valid_exclusions_preserve_service_validation_errors(
    httpx_mock: HTTPXMock, use_async: bool
) -> None:
    httpx_mock.add_response(status_code=422, text="observe exclusions require a configured LLM")
    with pytest.raises(MemoriaUnprocessableError, match="configured LLM"):
        await _observe_with_ids(use_async, ["valid-ID"])
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
async def test_connect_retry_preserves_exclusions(
    httpx_mock: HTTPXMock, monkeypatch: pytest.MonkeyPatch, use_async: bool
) -> None:
    ids = ["mem_1"]

    def disconnect(request: httpx.Request) -> httpx.Response:
        ids.clear()
        raise httpx.ConnectError("simulated connect error", request=request)

    monkeypatch.setattr("memoria._http._backoff", lambda attempt: 0)
    httpx_mock.add_callback(disconnect)
    httpx_mock.add_response(json=OBSERVE_RESPONSE)
    await _observe_with_ids(use_async, ids, retries=1)
    sent = [json.loads(req.content)["exclude_memory_ids"] for req in httpx_mock.get_requests()]
    assert sent == [["mem_1"], ["mem_1"]]
