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
        pytest.param({**RECEIPT, "ok": False}, id="ok-false"),
        pytest.param({**RECEIPT, "success": True, "ok": False}, id="contradictory-ok"),
        pytest.param({"feedback_id": "fb-1", "ok": False}, id="id-only-ok-false"),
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
        {**RECEIPT, "ok": True},
        {**RECEIPT, "metadata": {"ok": False}},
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


@pytest.mark.parametrize("use_async", [False, True])
async def test_feedback_rejects_previous_receipt_when_signal_changes(
    httpx_mock: HTTPXMock, use_async: bool
) -> None:
    base_url = "https://memoria.test"
    first = {"signal": "outdated", "context": "旧版本"}
    second = {"signal": "wrong", "context": "数值错误"}
    # Both writes target the same memory, but only the first is acknowledged.
    for body in (first, second):
        httpx_mock.add_response(
            method="POST",
            url=f"{base_url}/v1/memories/mem-1/feedback",
            match_json=body,
            status_code=201,
            json={**RECEIPT, "signal": "outdated"},
        )

    if use_async:
        async with AsyncMemoriaClient(base_url, "test-key") as client:
            await client.memories.feedback("mem-1", **first)
            with pytest.raises(MemoriaResponseError, match="feedback"):
                await client.memories.feedback("mem-1", **second)
    else:
        with MemoriaClient(base_url, "test-key") as sync:
            sync.memories.feedback("mem-1", **first)
            with pytest.raises(MemoriaResponseError, match="feedback"):
                sync.memories.feedback("mem-1", **second)
    assert len(httpx_mock.get_requests()) == 2
