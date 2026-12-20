"""Explicit profile filters must survive HTTP serialization or fail locally."""

from __future__ import annotations

import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaValidationError

PROFILE = {"user_id": "user_1", "profile": "Concise", "stats": {"total": 1}}


@pytest.mark.parametrize("use_async", [False, True])
@pytest.mark.parametrize("field", ["subject_id", "branch"])
@pytest.mark.parametrize("value", ["", " \t", "\u3000", [], ["tenant"], {}, False, 0])
async def test_invalid_profile_filter_never_sends_request(
    sync_client: MemoriaClient,
    async_client: AsyncMemoriaClient,
    httpx_mock: HTTPXMock,
    use_async: bool,
    field: str,
    value: object,
) -> None:
    options = {"subject_id": "customer/a", "branch": "qa", field: value}
    httpx_mock.add_response(json=PROFILE, is_optional=True)

    with pytest.raises(MemoriaValidationError, match=field):
        if use_async:
            await async_client.profile.me(**options)
        else:
            sync_client.profile.me(**options)

    assert httpx_mock.get_requests() == []


@pytest.mark.parametrize("use_async", [False, True])
@pytest.mark.parametrize(
    "options, expected",
    [
        ({"subject_id": None, "branch": None}, {}),
        ({"subject_id": " 客户/a ", "branch": None}, {"subject_id": " 客户/a "}),
        ({"subject_id": None, "branch": " qa & dev "}, {"branch": " qa & dev "}),
    ],
)
async def test_profile_omits_only_none(
    sync_client: MemoriaClient,
    async_client: AsyncMemoriaClient,
    httpx_mock: HTTPXMock,
    use_async: bool,
    options: dict[str, str | None],
    expected: dict[str, str],
) -> None:
    httpx_mock.add_response(json=PROFILE)
    if use_async:
        await async_client.profile.me(**options)
    else:
        sync_client.profile.me(**options)

    request = httpx_mock.get_request()
    assert request is not None
    assert dict(request.url.params) == expected
