"""The diff preview must respect the requested per-category limit."""

from __future__ import annotations

from typing import Any

import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaValidationError


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("limit", [0, -1, 501, True, False, 1.5, "10", []])
async def test_invalid_diff_limit_never_dispatches(
    httpx_mock: HTTPXMock,
    sync_client: MemoriaClient,
    async_client: AsyncMemoriaClient,
    use_async: bool,
    limit: Any,
) -> None:
    httpx_mock.add_response(json={"added": [{"memory_id": "m1"}]}, is_optional=True)
    with pytest.raises(MemoriaValidationError, match="diff_items: limit"):
        if use_async:
            await async_client.branches.diff_items("experiment", limit=limit)
        else:
            sync_client.branches.diff_items("experiment", limit=limit)
    assert not httpx_mock.get_requests()


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("limit", [None, 1, 500])
async def test_diff_limit_preserves_default_and_boundaries(
    httpx_mock: HTTPXMock,
    sync_client: MemoriaClient,
    async_client: AsyncMemoriaClient,
    use_async: bool,
    limit: int | None,
) -> None:
    preview = {"added": [{"memory_id": "m1"}], "behind_main": []}
    httpx_mock.add_response(json=preview)
    if use_async:
        result = await async_client.branches.diff_items("experiment", limit=limit)
    else:
        result = sync_client.branches.diff_items("experiment", limit=limit)
    assert result == preview
    request = httpx_mock.get_request()
    assert request is not None
    assert request.url.path == "/v1/branches/experiment/diff-items"
    assert dict(request.url.params) == ({} if limit is None else {"limit": str(limit)})
