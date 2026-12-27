"""Retries must not pick up changes to caller-owned collections during backoff."""

from __future__ import annotations

import json

import httpx
import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient
from tests.conftest import API_KEY, BASE_URL, MEMORY_STUB


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("operation", ["purge", "store"])
async def test_retry_keeps_original_json(
    httpx_mock: HTTPXMock, monkeypatch: pytest.MonkeyPatch, asynchronous: bool, operation: str
) -> None:
    types = ["working"]
    metadata = {"tags": ["原始"]}
    if operation == "purge":
        # The API treats an empty memory_types array as an unrestricted session purge.
        payload = {"session_id": "s1", "memory_types": types}
        httpx_mock.add_exception(httpx.ConnectTimeout("not sent"))
        httpx_mock.add_response(json={"purged": 1})
    else:
        payload = {
            "content": "test content",
            "branch": "main",
            "idempotency_key": "store-1",
            "extra_metadata": metadata,
        }
        httpx_mock.add_response(status_code=503)
        httpx_mock.add_response(status_code=201, json=MEMORY_STUB)

    def backoff(attempt: int) -> float:
        assert attempt == 0
        types.clear()
        metadata["tags"].append("later")
        return 0

    monkeypatch.setattr("memoria._http._backoff", backoff)
    if asynchronous:
        async with AsyncMemoriaClient(BASE_URL, API_KEY, max_retries=1) as client:
            await getattr(client.memories, operation)(**payload)
    else:
        with MemoriaClient(BASE_URL, API_KEY, max_retries=1) as sync_client:
            getattr(sync_client.memories, operation)(**payload)

    first, retry = httpx_mock.get_requests()
    original = json.loads(first.content)
    if operation == "purge":
        assert original == {"session_id": "s1", "memory_types": ["working"]}
    else:
        assert original["idempotency_key"] == "store-1"
        assert original["extra_metadata"] == {"tags": ["原始"]}
    assert retry.headers["content-type"] == "application/json"
    assert retry.content == first.content
