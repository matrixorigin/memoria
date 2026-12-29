"""A supplied type filter must not silently become unrestricted after trimming."""

import json

import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaValidationError


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("method", ["retrieve", "search"])
@pytest.mark.parametrize("types", [[""], ["\t", "\u3000"], (" ",)])
async def test_reject_all_blank_memory_types(
    httpx_mock: HTTPXMock,
    sync_client: MemoriaClient,
    async_client: AsyncMemoriaClient,
    use_async: bool,
    method: str,
    types: list[str] | tuple[str, ...],
) -> None:
    httpx_mock.add_response(json=[], is_optional=True)
    with pytest.raises(MemoriaValidationError, match=f"{method}: memory_types"):
        if use_async:
            await getattr(async_client.memories, method)("hello", memory_types=types)
        else:
            getattr(sync_client.memories, method)("hello", memory_types=types)
    assert not httpx_mock.get_requests()


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("method", ["retrieve", "search"])
@pytest.mark.parametrize("types", [[], [" ", "profile"]])
async def test_preserve_empty_and_partially_populated_type_filters(
    httpx_mock: HTTPXMock,
    sync_client: MemoriaClient,
    async_client: AsyncMemoriaClient,
    use_async: bool,
    method: str,
    types: list[str],
) -> None:
    httpx_mock.add_response(json=[])
    if use_async:
        await getattr(async_client.memories, method)("hello", memory_types=types)
    else:
        getattr(sync_client.memories, method)("hello", memory_types=types)
    request = httpx_mock.get_request()
    assert request is not None
    assert json.loads(request.content)["memory_types"] == types
