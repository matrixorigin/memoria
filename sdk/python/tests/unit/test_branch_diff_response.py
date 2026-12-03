"""Branch comparisons must return a JSON object or a typed SDK error."""

import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaResponseError
from tests.conftest import API_KEY, BASE_URL


@pytest.mark.parametrize("operation", ["diff", "diff_items"])
@pytest.mark.parametrize("async_client", [False, True])
@pytest.mark.parametrize("body", [b"null", b"[]", b'"unavailable"'])
@pytest.mark.asyncio
async def test_branch_diff_rejects_non_object(
    httpx_mock: HTTPXMock, operation: str, async_client: bool, body: bytes
) -> None:
    httpx_mock.add_response(content=body, headers={"Content-Type": "application/json"})
    with pytest.raises(MemoriaResponseError, match="expected a JSON object"):
        if async_client:
            async with AsyncMemoriaClient(BASE_URL, API_KEY) as client:
                await getattr(client.branches, operation)("experiment")
        else:
            with MemoriaClient(BASE_URL, API_KEY) as sync_client:
                getattr(sync_client.branches, operation)("experiment")
