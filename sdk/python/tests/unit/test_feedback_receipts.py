"""Feedback must not silently accept a receipt for another write."""

from __future__ import annotations

import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaResponseError

RECEIPT = {"feedback_id": "fb-1", "memory_id": "mem-1", "signal": "useful"}


@pytest.mark.parametrize("use_async", [False, True])
@pytest.mark.parametrize(
    "body",
    [
        {"error": "not recorded"},
        {**RECEIPT, "success": False},
        {**RECEIPT, "error": "not recorded"},
        {**RECEIPT, "success": False, "error": "not recorded"},
        {**RECEIPT, "success": True, "error": {"code": "not_recorded"}},
        [],
        False,
        {**RECEIPT, "feedback_id": 42},
        {**RECEIPT, "feedback_id": "  "},
        {**RECEIPT, "memory_id": "other"},
        {**RECEIPT, "signal": "wrong"},
        {**RECEIPT, "signal": None},
    ],
)
async def test_feedback_rejects_invalid_receipt_without_replay(
    httpx_mock: HTTPXMock, use_async: bool, body: object
) -> None:
    httpx_mock.add_response(method="POST", status_code=201, json=body)
    with pytest.raises(MemoriaResponseError, match="feedback"):
        if use_async:
            async with AsyncMemoriaClient("https://memoria.test", "test-key") as client:
                await client.memories.feedback("mem-1", signal="useful")
        else:
            with MemoriaClient("https://memoria.test", "test-key") as sync:
                sync.memories.feedback("mem-1", signal="useful")
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("use_async", [False, True])
@pytest.mark.parametrize(
    "body",
    [
        RECEIPT,
        {"feedback_id": "fb-1"},
        {**RECEIPT, "success": True, "error": None},
        {**RECEIPT, "error": ""},
        None,
    ],
)
async def test_feedback_accepts_matching_or_legacy_response(
    httpx_mock: HTTPXMock,
    sync_client: MemoriaClient,
    async_client: AsyncMemoriaClient,
    use_async: bool,
    body: object,
) -> None:
    if body is None:
        httpx_mock.add_response(status_code=204)
    else:
        httpx_mock.add_response(status_code=201, json=body)
    if use_async:
        result = await async_client.memories.feedback("mem-1", signal="useful")
    else:
        result = sync_client.memories.feedback("mem-1", signal="useful")
    assert result is None
