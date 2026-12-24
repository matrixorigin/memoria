"""Public SDK context managers must release their HTTP connection pools."""

from contextlib import nullcontext

import pytest

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaServerError

BASE_URL = "https://memoria.invalid"
PROFILE_URL = f"{BASE_URL}/v1/profiles/me"
PROFILE = {"user_id": "synthetic-user", "profile": "Release notes"}


def prepare_read(httpx_mock, outcome):
    if outcome == "api_error":
        httpx_mock.add_response(
            method="GET", url=PROFILE_URL, status_code=503, json={"detail": "unavailable"}
        )
        return pytest.raises(MemoriaServerError, match="HTTP 503")
    httpx_mock.add_response(method="GET", url=PROFILE_URL, json=PROFILE)
    if outcome == "caller_error":
        return pytest.raises(RuntimeError, match="caller failure")
    return nullcontext()


def check_read(client, outcome, caught, requests, *, asynchronous=False):
    pool = client._ahttp if asynchronous else client._http
    assert pool.is_closed
    assert len(requests) == 1
    if outcome == "api_error":
        assert caught.value.status_code == 503
        assert caught.value.detail == "unavailable"
    elif outcome == "caller_error":
        assert str(caught.value) == "caller failure"


@pytest.mark.parametrize("outcome", ["success", "api_error", "caller_error"])
def test_sync_context_closes_pool_on_all_exit_paths(httpx_mock, outcome):
    expected = prepare_read(httpx_mock, outcome)
    client = MemoriaClient(base_url=BASE_URL, api_key="synthetic-key", max_retries=0)
    try:
        with expected as caught:
            with client as entered:
                assert entered is client
                assert not client._http.is_closed
                assert entered.profile.me().profile == PROFILE["profile"]
                if outcome == "caller_error":
                    raise RuntimeError("caller failure")
        check_read(client, outcome, caught, httpx_mock.get_requests())
    finally:
        # Clean up even if a regression caused the assertion above to fail.
        client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "api_error", "caller_error"])
async def test_async_context_closes_pool_on_all_exit_paths(httpx_mock, outcome):
    expected = prepare_read(httpx_mock, outcome)
    client = AsyncMemoriaClient(base_url=BASE_URL, api_key="synthetic-key", max_retries=0)
    try:
        with expected as caught:
            async with client as entered:
                assert entered is client
                assert not client._ahttp.is_closed
                assert (await entered.profile.me()).profile == PROFILE["profile"]
                if outcome == "caller_error":
                    raise RuntimeError("caller failure")
        check_read(client, outcome, caught, httpx_mock.get_requests(), asynchronous=True)
    finally:
        await client.aclose()
