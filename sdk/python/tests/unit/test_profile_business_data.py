"""Profile text and measured statistics must remain distinct from unavailable data."""

import pytest

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaResponseError, Profile

BASE_URL = "https://memoria.invalid"
PROFILE_URL = f"{BASE_URL}/v1/profiles/me"
PROFILE_CASES = [
    pytest.param(
        "  Release notes\n中文参考\n",
        {
            "by_type": {"profile": 2, "semantic": 1},
            "total": 3,
            "avg_confidence": 0.75,
            "oldest": "2026-11-10 08:15:00",
            "newest": "2026-12-22 12:30:44",
        },
        id="populated",
    ),
    pytest.param(
        "",
        {
            "by_type": {},
            "total": 0,
            "avg_confidence": 0.0,
            "oldest": None,
            "newest": None,
        },
        id="known-empty",
    ),
    pytest.param("", {}, id="statistics-unavailable"),
]


@pytest.mark.parametrize(
    "failure",
    [
        {"success": False},
        {"ok": False},
        {"success": True, "ok": False},
        {"error": {"message": "profile unavailable"}},
    ],
)
def test_profile_from_dict_rejects_failed_lookup_with_stale_data(failure):
    payload = {"user_id": "demo", "profile": "Old notes", "stats": {"total": 2}, **failure}
    with pytest.raises(MemoriaResponseError, match="Invalid profile response"):
        Profile.from_dict(payload)


@pytest.mark.parametrize("text", ["", "  周报\n第二行  "])
def test_profile_from_dict_preserves_text_and_nested_stats(text):
    stats = {"total": 0, "ok": False, "error": "metric unavailable"}
    payload = {"user_id": "demo", "profile": text, "stats": stats, "error": None}
    assert Profile.from_dict(payload) == Profile(user_id="demo", profile=text, stats=stats)


def prepare_response(httpx_mock, profile_text, stats):
    httpx_mock.add_response(
        method="GET",
        url=PROFILE_URL,
        json={"user_id": "synthetic", "profile": profile_text, "stats": stats},
    )


def assert_profile_data(result, httpx_mock, profile_text, stats):
    # These are business response fields: preserve formatting and the
    # distinction between unavailable statistics ({}) and a measured total of 0.
    assert result.profile == profile_text
    assert result.stats == stats
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("profile_text,stats", PROFILE_CASES)
def test_sync_profile_preserves_text_and_statistics(httpx_mock, profile_text, stats):
    prepare_response(httpx_mock, profile_text, stats)
    with MemoriaClient(base_url=BASE_URL, api_key="synthetic-key", max_retries=0) as client:
        result = client.profile.me()
    assert_profile_data(result, httpx_mock, profile_text, stats)


@pytest.mark.asyncio
@pytest.mark.parametrize("profile_text,stats", PROFILE_CASES)
async def test_async_profile_preserves_text_and_statistics(httpx_mock, profile_text, stats):
    prepare_response(httpx_mock, profile_text, stats)
    async with AsyncMemoriaClient(
        base_url=BASE_URL, api_key="synthetic-key", max_retries=0
    ) as client:
        result = await client.profile.me()
    assert_profile_data(result, httpx_mock, profile_text, stats)
