"""governance resource — sync and async.

Covers governance.run / consolidate / reflect.
Each method maps to a dedicated REST endpoint.

Cooldown behaviour (server-enforced):
  run()         — 1-hour cooldown, bypassed with force=True
  consolidate() — 30-minute cooldown, bypassed with force=True
  reflect()     — 2-hour cooldown when mode != "candidates"; force=True bypasses it.
                  mode="candidates" NEVER has a cooldown and always returns immediately.

When on cooldown the server returns HTTP 200 with {"skipped": true, "cooldown_remaining_s": N}.
SDK returns a GovernanceResult with .skipped=True; callers should check this before
reading operational fields.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..exceptions import MemoriaResponseError, MemoriaValidationError
from ..models import GovernanceResult

if TYPE_CHECKING:
    from .._http import _HttpTransport


def _force_body(force: bool) -> dict[str, bool]:
    if not isinstance(force, bool):
        raise MemoriaValidationError("force must be a boolean")
    return {"force": True} if force else {}


def _reflect_body(mode: str, force: bool) -> dict[str, Any]:
    # Only the exact "candidates" mode guarantees a read-only preview.
    if not isinstance(mode, str) or mode not in ("auto", "candidates", "internal"):
        raise MemoriaValidationError("reflect: mode must be auto, candidates, or internal")
    return {**_force_body(force), "mode": mode}


def _decode_governance(data: Any) -> GovernanceResult:
    # Partial results and cooldown fields cannot override an explicit failure.
    if isinstance(data, dict) and (
        data.get("success") is False or data.get("ok") is False or data.get("error")
    ):
        raise MemoriaResponseError("Invalid governance response: server reported failure")
    return GovernanceResult.from_dict(data)


def _decode_reflection(data: Any, mode: str) -> GovernanceResult:
    result = _decode_governance(data)
    # Only the read-only preview guarantees a list, even when no clusters exist.
    if mode == "candidates":
        if result.skipped:
            raise MemoriaResponseError(
                "Invalid reflect response: candidates mode cannot be skipped"
            )
        if "candidates" not in data:
            raise MemoriaResponseError("Invalid reflect response: missing candidates array")
    return result


class GovernanceResource:
    def __init__(self, client: _HttpTransport) -> None:
        self._client = client

    def run(self, *, force: bool = False) -> GovernanceResult:
        body = _force_body(force)
        data = self._client._request("POST", "/v1/governance", json=body)
        return _decode_governance(data)

    def consolidate(self, *, force: bool = False) -> GovernanceResult:
        body = _force_body(force)
        data = self._client._request("POST", "/v1/consolidate", json=body)
        return _decode_governance(data)

    def reflect(self, *, force: bool = False, mode: str = "auto") -> GovernanceResult:
        body = _reflect_body(mode, force)
        data = self._client._request(
            "POST", "/v1/reflect", json=body, idempotent=(mode == "candidates")
        )
        return _decode_reflection(data, mode)


class AsyncGovernanceResource:
    def __init__(self, client: _HttpTransport) -> None:
        self._client = client

    async def run(self, *, force: bool = False) -> GovernanceResult:
        body = _force_body(force)
        data = await self._client._arequest("POST", "/v1/governance", json=body)
        return _decode_governance(data)

    async def consolidate(self, *, force: bool = False) -> GovernanceResult:
        body = _force_body(force)
        data = await self._client._arequest("POST", "/v1/consolidate", json=body)
        return _decode_governance(data)

    async def reflect(self, *, force: bool = False, mode: str = "auto") -> GovernanceResult:
        body = _reflect_body(mode, force)
        data = await self._client._arequest(
            "POST", "/v1/reflect", json=body, idempotent=(mode == "candidates")
        )
        return _decode_reflection(data, mode)
