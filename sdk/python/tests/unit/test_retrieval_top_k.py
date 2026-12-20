"""Check retrieval limits at the sync and async SDK boundary."""

from __future__ import annotations

import json

import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaValidationError


@pytest.mark.parametrize("method", ["retrieve", "search"])
@pytest.mark.parametrize("use_async", [False, True])
@pytest.mark.parametrize("value", [0, -1, 101, True, False, 1.0, 1.5, "5", None, float("nan")])
async def test_invalid_top_k_never_dispatches(
    httpx_mock: HTTPXMock,
    sync_client: MemoriaClient,
    async_client: AsyncMemoriaClient,
    method: str,
    use_async: bool,
    value: object,
) -> None:
    httpx_mock.add_response(json={"results": []}, is_optional=True)
    with pytest.raises(MemoriaValidationError, match=f"{method}: top_k"):
        if use_async:
            await getattr(async_client.memories, method)("example", top_k=value)
        else:
            getattr(sync_client.memories, method)("example", top_k=value)

    assert httpx_mock.get_requests() == []


@pytest.mark.parametrize("method, default", [("retrieve", 5), ("search", 10)])
@pytest.mark.parametrize("use_async", [False, True])
@pytest.mark.parametrize("options", [{}, {"top_k": 1}, {"top_k": 100}])
async def test_top_k_boundaries_and_defaults(
    httpx_mock: HTTPXMock,
    sync_client: MemoriaClient,
    async_client: AsyncMemoriaClient,
    method: str,
    default: int,
    use_async: bool,
    options: dict[str, int],
) -> None:
    httpx_mock.add_response(json={"results": []})
    if use_async:
        await getattr(async_client.memories, method)("example", **options)
    else:
        getattr(sync_client.memories, method)("example", **options)

    request = httpx_mock.get_request()
    assert request is not None
    assert request.url.path == f"/v1/memories/{method}"
    assert json.loads(request.content) == {
        "query": "example",
        "top_k": options.get("top_k", default),
    }
