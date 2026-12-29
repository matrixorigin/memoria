"""Cancellation must stop an asynchronous read without consuming another retry."""

import asyncio

import pytest
import trio
from trio.testing import MockClock

from memoria import AsyncMemoriaClient, _http

BASE_URL = "https://memoria.invalid"
PROFILE_URL = f"{BASE_URL}/v1/profiles/me"
PROFILE = {"user_id": "synthetic-user", "profile": "Release notes"}


def test_trio_deadline_cancels_only_the_current_read_backoff(httpx_mock):
    url = f"{BASE_URL}/v1/memories"
    httpx_mock.add_response(method="GET", url=f"{url}?limit=2", status_code=503)

    async def run():
        async with AsyncMemoriaClient(BASE_URL, "synthetic-key", max_retries=1) as client:
            # The caller's deadline expires during the first 0.5 s backoff.
            with trio.move_on_after(0.2) as deadline:
                await client.memories.list(limit=2)
            assert deadline.cancelled_caught
            assert len(httpx_mock.get_requests()) == 1

            # A new read on the same client still has its own retry available.
            httpx_mock.add_response(method="GET", url=f"{url}?limit=1", status_code=503)
            httpx_mock.add_response(
                method="GET",
                url=f"{url}?limit=1",
                json={"items": [{"memory_id": "m1", "content": "Recovered note"}]},
            )
            with trio.fail_after(5):
                page = await client.memories.list(limit=1)
            assert [item.content for item in page.items] == ["Recovered note"]

    # Advance virtual time without replacing the SDK's sleep or retry logic.
    trio.run(run, clock=MockClock(autojump_threshold=0))
    assert [request.url.params["limit"] for request in httpx_mock.get_requests()] == ["2", "1", "1"]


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
