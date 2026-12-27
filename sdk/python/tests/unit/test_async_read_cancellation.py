"""Cancellation must stop an asynchronous read without consuming another retry."""

import asyncio

import pytest

from memoria import AsyncMemoriaClient, _http

BASE_URL = "https://memoria.invalid"
PROFILE_URL = f"{BASE_URL}/v1/profiles/me"
PROFILE = {"user_id": "synthetic-user", "profile": "Release notes"}


async def cancel_after_entering(task, entered):
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_cancel_profile_during_retry_after_backoff(httpx_mock, monkeypatch):
    entered = asyncio.Event()
    exited = asyncio.Event()

    async def wait_for_retry(delay):
        assert delay == 3
        entered.set()
        try:
            await asyncio.Future()
        finally:
            exited.set()

    monkeypatch.setattr(_http, "_async_sleep", wait_for_retry)
    httpx_mock.add_response(
        method="GET", url=PROFILE_URL, status_code=503, headers={"Retry-After": "3"}
    )
    httpx_mock.add_response(method="GET", url=PROFILE_URL, json=PROFILE)

    async with AsyncMemoriaClient(
        base_url=BASE_URL, api_key="synthetic-key", timeout=5, max_retries=2
    ) as client:
        task = asyncio.create_task(client.profile.me())
        await cancel_after_entering(task, entered)
        assert exited.is_set()
        assert task.cancelled()
        assert len(httpx_mock.get_requests()) == 1

        # Cancellation stops precisely the cancelled operation; a later explicit
        # read with the same client remains possible and uses its own request.
        result = await client.profile.me()
        assert result.profile == PROFILE["profile"]
        assert len(httpx_mock.get_requests()) == 2


@pytest.mark.asyncio
async def test_cancel_profile_while_waiting_for_response(httpx_mock):
    entered = asyncio.Event()
    exited = asyncio.Event()

    async def blocked_response(request):
        assert request.method == "GET"
        entered.set()
        try:
            await asyncio.Future()
        finally:
            exited.set()

    httpx_mock.add_callback(blocked_response, method="GET", url=PROFILE_URL)
    httpx_mock.add_response(method="GET", url=PROFILE_URL, json=PROFILE)

    async with AsyncMemoriaClient(
        base_url=BASE_URL, api_key="synthetic-key", max_retries=2
    ) as client:
        task = asyncio.create_task(client.profile.me())
        await cancel_after_entering(task, entered)
        assert exited.is_set()
        assert task.cancelled()
        assert len(httpx_mock.get_requests()) == 1

        result = await client.profile.me()
        assert result.profile == PROFILE["profile"]
        assert len(httpx_mock.get_requests()) == 2
