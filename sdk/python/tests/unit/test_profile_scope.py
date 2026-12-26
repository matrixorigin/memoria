"""Profile lookups preserve the server's subject and branch isolation."""

from __future__ import annotations

import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient
from memoria.exceptions import MemoriaResponseError
from tests.conftest import API_KEY, BASE_URL

PROFILE_STUB = {
    "user_id": "user_1",
    "profile": "Prefers concise answers",
    "stats": {"total": 1},
}


def test_sync_profile_forwards_subject_and_branch(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(json=PROFILE_STUB)

    with MemoriaClient(BASE_URL, API_KEY, max_retries=0) as client:
        profile = client.profile.me(subject_id="customer/a", branch="release & qa")

    request = httpx_mock.get_request()
    assert request is not None
    assert dict(request.url.params) == {
        "subject_id": "customer/a",
        "branch": "release & qa",
    }
    assert profile.user_id == "user_1"


async def test_async_profile_forwards_subject_and_branch(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(json=PROFILE_STUB)

    async with AsyncMemoriaClient(BASE_URL, API_KEY, max_retries=0) as client:
        profile = await client.profile.me(subject_id="customer/a", branch="release & qa")

    request = httpx_mock.get_request()
    assert request is not None
    assert dict(request.url.params) == {
        "subject_id": "customer/a",
        "branch": "release & qa",
    }
    assert profile.user_id == "user_1"


def test_sync_profile_omits_unspecified_scope(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(json=PROFILE_STUB)

    with MemoriaClient(BASE_URL, API_KEY, max_retries=0) as client:
        client.profile.me()

    request = httpx_mock.get_request()
    assert request is not None
    assert not request.url.params


async def test_async_profile_omits_unspecified_scope(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(json=PROFILE_STUB)

    async with AsyncMemoriaClient(BASE_URL, API_KEY, max_retries=0) as client:
        await client.profile.me()

    request = httpx_mock.get_request()
    assert request is not None
    assert not request.url.params


@pytest.mark.parametrize("body", [
    {}, {"error": "lookup failed"}, {**PROFILE_STUB, "profile": None},
    {**PROFILE_STUB, "user_id": 17}, {**PROFILE_STUB, "stats": []},
])
def test_profile_rejects_malformed_success(httpx_mock: HTTPXMock, body: dict) -> None:
    httpx_mock.add_response(json=body)
    with MemoriaClient(BASE_URL, API_KEY) as client:
        with pytest.raises(MemoriaResponseError):
            client.profile.me()


async def test_async_profile_distinguishes_missing_from_empty(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(json={"user_id": "u", "stats": {}})
    httpx_mock.add_response(json={"user_id": "u", "profile": "", "stats": {}})
    async with AsyncMemoriaClient(BASE_URL, API_KEY) as client:
        with pytest.raises(MemoriaResponseError):
            await client.profile.me()
        assert (await client.profile.me()).profile == ""


@pytest.mark.parametrize("use_async", [False, True])
@pytest.mark.parametrize("failure", [
    {"success": False},
    {"ok": False},
    {"success": True, "ok": False},
    {"error": "profile lookup failed"},
    {"success": True, "error": {"message": "profile lookup failed"}},
])
async def test_profile_rejects_contradictory_failure_receipt(
    httpx_mock: HTTPXMock, use_async: bool, failure: dict
) -> None:
    httpx_mock.add_response(json={**PROFILE_STUB, **failure})
    with pytest.raises(MemoriaResponseError):
        if use_async:
            async with AsyncMemoriaClient(BASE_URL, API_KEY, max_retries=0) as client:
                await client.profile.me()
        else:
            with MemoriaClient(BASE_URL, API_KEY, max_retries=0) as client:
                client.profile.me()


@pytest.mark.parametrize("use_async", [False, True])
@pytest.mark.parametrize("metadata", [
    {}, {"success": True}, {"ok": True}, {"error": None}, {"error": ""},
])
async def test_profile_accepts_empty_text_and_non_failure_metadata(
    httpx_mock: HTTPXMock, use_async: bool, metadata: dict
) -> None:
    httpx_mock.add_response(json={**PROFILE_STUB, "profile": "", **metadata})
    if use_async:
        async with AsyncMemoriaClient(BASE_URL, API_KEY, max_retries=0) as client:
            result = await client.profile.me()
    else:
        with MemoriaClient(BASE_URL, API_KEY, max_retries=0) as client:
            result = client.profile.me()
    assert result.user_id == PROFILE_STUB["user_id"]
    assert result.profile == ""
    assert result.stats == PROFILE_STUB["stats"]
