"""Unparseable JSON-labelled success bodies obey SDK error and write-replay contracts."""

import asyncio
import json

import httpx
import pytest

from memoria import (
    AsyncMemoriaClient,
    MemoriaClient,
    MemoriaConnectionError,
    MemoriaResponseError,
    _http,
)


@pytest.fixture(params=["sync", "async"])
def invoke(request, monkeypatch):
    delays = []
    monkeypatch.setattr(_http.time, "sleep", delays.append)

    async def sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", sleep)

    def call(handler, *, resource="memories", operation="list", retries=2, unsafe=False):
        options = dict(max_retries=retries, retry_unsafe_writes=unsafe)
        arguments = {} if operation in ("list", "me") else {"content": "synthetic memory"}
        if operation == "correct":
            arguments = {"id": "original", "new_content": "synthetic memory"}
        if request.param == "sync":
            with MemoriaClient("https://memoria.test", "synthetic-key", **options) as client:
                client._http.close()
                client._http = httpx.Client(
                    transport=httpx.MockTransport(handler), headers=client._headers
                )
                return getattr(getattr(client, resource), operation)(**arguments)

        async def run():
            async with AsyncMemoriaClient(
                "https://memoria.test", "synthetic-key", **options
            ) as client:
                await client._ahttp.aclose()
                client._ahttp = httpx.AsyncClient(
                    transport=httpx.MockTransport(handler), headers=client._headers
                )
                return await getattr(getattr(client, resource), operation)(**arguments)

        return asyncio.run(run())

    return call, delays


@pytest.mark.parametrize(
    ("resource", "name"), [("branches", "main"), ("snapshots", "before-cleanup")]
)
def test_list_recovers_from_zero_byte_json(invoke, resource, name):
    call, delays = invoke
    requests = []

    def handle(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(200, headers={"Content-Type": "application/json"})
        return httpx.Response(200, json={resource: [{"name": name}]})

    records = call(handle, resource=resource)
    assert [record.name for record in records] == [name]
    assert len(requests) == 2
    assert requests[0].method == requests[1].method == "GET"
    assert requests[0].url.path == f"/v1/{resource}"
    assert requests[0].url == requests[1].url
    assert delays == [0.5]


@pytest.mark.parametrize("resource", ["branches", "snapshots"])
@pytest.mark.parametrize("retries", [0, 2])
def test_list_zero_byte_json_respects_retry_budget(invoke, resource, retries):
    call, delays = invoke
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, headers={"Content-Type": "Application/Problem+JSON"})

    with pytest.raises(MemoriaConnectionError, match="Invalid JSON") as caught:
        call(handle, resource=resource, retries=retries)
    assert isinstance(caught.value.__cause__, json.JSONDecodeError)
    assert len(requests) == retries + 1
    assert delays == [0.5, 1.0][:retries]


@pytest.mark.parametrize("resource", ["branches", "snapshots"])
@pytest.mark.parametrize(
    "status,media_type,body",
    [
        (204, "application/json", b""),
        (205, "application/json", b""),
        (200, "application/json", b"null"),
        (200, "text/plain", b""),
    ],
)
def test_list_preserves_empty_responses(invoke, resource, status, media_type, body):
    call, delays = invoke

    def handle(request):
        return httpx.Response(status, headers={"Content-Type": media_type}, content=body)

    assert call(handle, resource=resource) == []
    assert delays == []


@pytest.mark.parametrize("resource,operation", [("profile", "me"), ("memories", "correct")])
def test_other_resources_keep_zero_byte_response_validation(invoke, resource, operation):
    call, delays = invoke
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, headers={"Content-Type": "application/json"})

    with pytest.raises(MemoriaResponseError):
        call(handle, resource=resource, operation=operation)
    assert len(requests) == 1
    assert delays == []


def invalid_json_response(content_type="application/json"):
    # A node behind the LB emits an HTML page with a 200 status and a JSON
    # content type. The transport reads the body fine; only the parse fails.
    return httpx.Response(
        200,
        headers={"content-type": content_type},
        content=b"<html>synthetic error page</html>",
    )


@pytest.mark.parametrize("operation,unsafe", [("list", False), ("store", True), ("correct", True)])
def test_invalid_json_recovers_only_when_replay_is_allowed(invoke, operation, unsafe):
    call, delays = invoke
    requests = []
    payload = {"items": []} if operation == "list" else {"memory_id": "saved", "content": "ok"}

    def handle(request):
        requests.append(request)
        if len(requests) == 1:
            return invalid_json_response()
        return httpx.Response(200, json=payload)

    result = call(handle, operation=operation, unsafe=unsafe)
    assert result.items == [] if operation == "list" else result.memory_id == "saved"
    assert len(requests) == 2
    assert (requests[0].method, requests[0].url, requests[0].content) == (
        requests[1].method,
        requests[1].url,
        requests[1].content,
    )
    assert delays == [0.5]


@pytest.mark.parametrize(
    "operation,retries,attempts",
    [("list", 0, 1), ("list", 2, 3), ("store", 2, 1), ("correct", 2, 1)],
)
def test_invalid_json_preserves_error_cause_budget_and_write_safety(
    invoke, operation, retries, attempts
):
    call, delays = invoke
    requests = []

    def handle(request):
        requests.append(request)
        return invalid_json_response()

    with pytest.raises(MemoriaConnectionError) as caught:
        call(handle, operation=operation, retries=retries)
    assert isinstance(caught.value.__cause__, json.JSONDecodeError)
    assert str(caught.value) == "Invalid JSON response from Memoria API"
    assert len(requests) == attempts
    assert delays == [0.5, 1.0][: attempts - 1]


def test_invalid_json_content_type_matching_is_case_insensitive(invoke):
    call, delays = invoke
    requests = []

    def handle(request):
        requests.append(request)
        return invalid_json_response("Application/JSON; Charset=UTF-8")

    with pytest.raises(MemoriaConnectionError) as caught:
        call(handle, retries=0)
    assert isinstance(caught.value.__cause__, json.JSONDecodeError)
    assert len(requests) == 1
    assert delays == []
