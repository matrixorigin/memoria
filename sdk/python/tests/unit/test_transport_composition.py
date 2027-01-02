"""Composed retry policies share one budget and preserve request identity."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from memoria import (
    AsyncMemoriaClient,
    MemoriaClient,
    MemoriaConnectionError,
    MemoriaResponseError,
    MemoriaServerError,
    _http,
)
from tests.conftest import API_KEY, BASE_URL, MEMORY_STUB


@pytest.fixture(params=[False, True], ids=["sync", "async"])
def client_call(request, monkeypatch):
    delays = []
    on_wait = []

    def record(delay):
        delays.append(delay)
        for cb in on_wait:
            cb()

    async def async_record(delay):
        record(delay)

    monkeypatch.setattr(_http, "time", SimpleNamespace(sleep=record, time=lambda: 1_800_000_000))
    monkeypatch.setattr(asyncio, "sleep", async_record)

    async def call(resource, operation, args=(), kwargs=None, **options):
        opts = dict(base_url=BASE_URL, api_key=API_KEY, **options)
        kwargs = kwargs or {}
        if request.param:
            async with AsyncMemoriaClient(**opts) as client:
                return await getattr(getattr(client, resource), operation)(*args, **kwargs)
        with MemoriaClient(**opts) as client:
            return getattr(getattr(client, resource), operation)(*args, **kwargs)

    return call, delays, on_wait


@pytest.mark.parametrize("operation", ["list", "query"])
async def test_memory_page_retries_zero_byte_json(httpx_mock, client_call, operation):
    call, delays, _ = client_call
    kwargs = {"cursor": "b" * 32, "trust_tier": "T3", "limit": 1}
    httpx_mock.add_response(headers={"Content-Type": "application/json"})
    row = {**MEMORY_STUB, "memory_id": "a" * 32}
    httpx_mock.add_response(json={"items": [row], "next_cursor": row["memory_id"]})

    page = await call("memories", operation, kwargs=kwargs, max_retries=1)

    assert [item.memory_id for item in page.items] == [row["memory_id"]]
    assert page.next_cursor == row["memory_id"]
    first, retry = httpx_mock.get_requests()
    assert (retry.method, retry.url, retry.content) == (first.method, first.url, first.content)
    assert delays == [0.5]


@pytest.mark.parametrize("operation", ["list", "query"])
async def test_memory_page_json_null_is_not_retried(httpx_mock, client_call, operation):
    call, delays, _ = client_call
    httpx_mock.add_response(headers={"Content-Type": "application/json"}, content=b"null")
    with pytest.raises(MemoriaResponseError):
        await call("memories", operation, kwargs={"trust_tier": "T3"}, max_retries=1)
    assert len(httpx_mock.get_requests()) == 1
    assert delays == []


@pytest.mark.parametrize("operation", ["list", "query"])
async def test_memory_page_zero_byte_json_exhausts_budget(httpx_mock, client_call, operation):
    call, delays, _ = client_call
    httpx_mock.add_response(headers={"Content-Type": "application/json"}, is_reusable=True)
    with pytest.raises(MemoriaConnectionError) as caught:
        await call("memories", operation, kwargs={"trust_tier": "T3"}, max_retries=1)
    assert isinstance(caught.value.__cause__, json.JSONDecodeError)
    assert len(httpx_mock.get_requests()) == 2
    assert delays == [0.5]


@pytest.mark.parametrize("budget", [1, 2])
async def test_snapshot_retry_after_then_empty_json_shares_budget(httpx_mock, client_call, budget):
    call, delays, _ = client_call
    httpx_mock.add_response(status_code=503, headers={"Retry-After": "3"})
    httpx_mock.add_response(status_code=200, headers={"Content-Type": "application/json"})
    if budget == 2:
        httpx_mock.add_response(json={"snapshots": [{"name": "fixture"}]})
        result = await call("snapshots", "list", max_retries=budget)
        assert [record.name for record in result] == ["fixture"]
    else:
        with pytest.raises(MemoriaConnectionError, match="Invalid JSON"):
            await call("snapshots", "list", max_retries=budget)
    requests = httpx_mock.get_requests()
    assert delays == ([3, 1.0] if budget == 2 else [3])
    assert len(requests) == budget + 1
    assert all(r.method == "GET" and r.url == requests[0].url for r in requests)


@pytest.mark.parametrize("resource", ["branches", "snapshots", "memories"])
@pytest.mark.parametrize(
    "status,body,expected",
    [
        (202, {"status": "pending"}, "202"),
        (200, {"success": False}, "delete"),
    ],
)
async def test_unconfirmed_delete_stops_after_pre_send_retry(
    httpx_mock, client_call, resource, status, body, expected
):
    call, delays, _ = client_call
    httpx_mock.add_exception(httpx.ConnectTimeout("not sent"))
    httpx_mock.add_response(status_code=status, json=body)
    with pytest.raises(MemoriaResponseError, match=expected):
        await call(resource, "delete", ("fixture",), max_retries=3, retry_unsafe_writes=True)
    requests = httpx_mock.get_requests()
    assert delays == [0.5]
    assert len(requests) == 2
    assert all(r.method == "DELETE" and r.url == requests[0].url for r in requests)


async def test_retry_after_preserves_idempotent_store_payload(httpx_mock, client_call):
    call, delays, on_wait = client_call
    metadata = {"labels": ["original"]}
    on_wait.append(lambda: metadata["labels"].append("changed during wait"))
    httpx_mock.add_response(status_code=503, headers={"Retry-After": "3"})
    httpx_mock.add_response(status_code=201, json=MEMORY_STUB)
    await call(
        "memories",
        "store",
        kwargs={
            "content": "fixture",
            "idempotency_key": "fixture-request",
            "branch": "main",
            "extra_metadata": metadata,
        },
        max_retries=1,
    )
    requests = httpx_mock.get_requests()
    assert delays == [3]
    assert len(requests) == 2
    assert requests[0].content == requests[1].content


async def test_retry_after_does_not_enable_store_with_omitted_branch(httpx_mock, client_call):
    call, delays, _ = client_call
    httpx_mock.add_response(status_code=503, headers={"Retry-After": "3"})
    with pytest.raises(MemoriaServerError):
        await call(
            "memories",
            "store",
            kwargs={"content": "fixture", "idempotency_key": "fixture-request"},
            max_retries=1,
        )
    assert len(httpx_mock.get_requests()) == 1
    assert delays == []
