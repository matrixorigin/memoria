"""profile resource — sync and async."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..exceptions import MemoriaResponseError, MemoriaValidationError
from ..models import Profile

if TYPE_CHECKING:
    from .._http import _HttpTransport


def _profile_params(subject_id: str | None, branch: str | None) -> dict[str, str]:
    params: dict[str, str] = {}
    for key, value in (("subject_id", subject_id), ("branch", branch)):
        if value is None:
            continue
        if not isinstance(value, str) or not value.strip():
            raise MemoriaValidationError(f"profile.me: {key} must be a non-empty string")
        params[key] = value
    return params


def _decode_profile(data: Any) -> Profile:
    # A valid-looking profile cannot override an explicit failure receipt.
    if isinstance(data, dict) and (
        data.get("success") is False or data.get("ok") is False or data.get("error")
    ):
        raise MemoriaResponseError("Invalid profile response: server reported failure")
    return Profile.from_dict(data)


class ProfileResource:
    def __init__(self, client: _HttpTransport) -> None:
        self._client = client

    def me(
        self,
        *,
        subject_id: str | None = None,
        branch: str | None = None,
    ) -> Profile:
        data = self._client._request(
            "GET", "/v1/profiles/me", params=_profile_params(subject_id, branch)
        )
        return _decode_profile(data)


class AsyncProfileResource:
    def __init__(self, client: _HttpTransport) -> None:
        self._client = client

    async def me(
        self,
        *,
        subject_id: str | None = None,
        branch: str | None = None,
    ) -> Profile:
        data = await self._client._arequest(
            "GET", "/v1/profiles/me", params=_profile_params(subject_id, branch)
        )
        return _decode_profile(data)
