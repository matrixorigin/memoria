"""MemoriaClient (sync) and AsyncMemoriaClient (async).

Both clients expose identical resource attributes:
  .memories   — store / retrieve / search / list / correct / delete / purge / feedback
  .snapshots  — create / list / rollback / delete
  .branches   — create / list / checkout / diff / diff_items / merge / delete / apply / pick
  .profile    — me()
  .governance — run / consolidate / reflect

Top-level helpers:
  .ping()     — checks the /health acknowledgement and raises MemoriaError on failure
  .observe()  — session observation (automatic memory extraction)
  .close() / .aclose()  — explicit connection pool teardown
  Context-manager support: `with` / `async with`
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from ._http import _DEFAULT_MAX_RETRIES, _DEFAULT_TIMEOUT, _build_headers, _HttpTransport
from .exceptions import (
    MemoriaAPIError,
    MemoriaConnectionError,
    MemoriaResponseError,
    MemoriaValidationError,
)
from .models import ObserveResult
from .resources.branches import AsyncBranchesResource, BranchesResource
from .resources.governance import AsyncGovernanceResource, GovernanceResource
from .resources.memories import AsyncMemoriesResource, MemoriesResource
from .resources.profile import AsyncProfileResource, ProfileResource
from .resources.snapshots import AsyncSnapshotsResource, SnapshotsResource


def _strip_none(d: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in d.items() if v is not None}


def _observe_branch(branch: str | None) -> str | None:
    # The API trims branch names and treats a blank name as the active branch.
    if branch is not None and (
        not isinstance(branch, str) or not branch or branch != branch.strip()
    ):
        raise MemoriaValidationError(
            "observe: branch must be a non-empty string without surrounding whitespace"
        )
    return branch


def _observe_exclusions(ids: list[str]) -> list[str]:
    # Snapshot the IDs once so a connection retry sends the values we checked.
    if not isinstance(ids, (list, tuple)):
        raise MemoriaValidationError("exclude_memory_ids must be an array of memory IDs")
    snapshot = list(ids)
    if not 1 <= len(snapshot) <= 100:
        raise MemoriaValidationError("exclude_memory_ids must contain 1 to 100 IDs")
    for memory_id in snapshot:
        if not isinstance(memory_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", memory_id):
            raise MemoriaValidationError(
                "exclude_memory_ids entries must be 1 to 200 ASCII letters, digits, '_' or '-'"
            )
    return snapshot


def _check_health_response(data: Any) -> bool:
    # Preserve the existing empty-success contract (204, empty 200 or JSON null).
    if data is None:
        return True
    if isinstance(data, dict) and (data.get("success") is False or data.get("error")):
        raise MemoriaResponseError("Invalid health response: explicit failure")
    # A proxy can serve its own HTML page with HTTP 200 on an unknown route.
    status = data.get("status") if isinstance(data, dict) else data
    if not isinstance(status, str) or status.strip().lower() != "ok":
        raise MemoriaResponseError("Invalid health response: expected 'ok' or a status of 'ok'")
    return True


# ---------------------------------------------------------------------------
# Sync client
# ---------------------------------------------------------------------------


class MemoriaClient(_HttpTransport):
    """Synchronous Memoria REST API client.

    Usage::

        with MemoriaClient(base_url="http://localhost:8100", api_key="sk-...") as client:
            mem = client.memories.store(content="Hello, Memoria!")
            result = client.memories.retrieve(query="Hello")
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float = _DEFAULT_TIMEOUT,
        max_retries: int = _DEFAULT_MAX_RETRIES,
        retry_unsafe_writes: bool = False,
    ) -> None:
        super().__init__(
            base_url,
            api_key,
            timeout=timeout,
            max_retries=max_retries,
            retry_unsafe_writes=retry_unsafe_writes,
        )
        self._http = httpx.Client(
            headers=_build_headers(api_key),
            timeout=httpx.Timeout(timeout),
        )
        self.memories = MemoriesResource(self)
        self.snapshots = SnapshotsResource(self)
        self.branches = BranchesResource(self)
        self.profile = ProfileResource(self)
        self.governance = GovernanceResource(self)

    # ------------------------------------------------------------------
    # Context-manager support
    # ------------------------------------------------------------------

    def __enter__(self) -> MemoriaClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying httpx connection pool."""
        self._http.close()

    # ------------------------------------------------------------------
    # Top-level helpers
    # ------------------------------------------------------------------

    def ping(self) -> bool:
        """Return True when the Memoria health endpoint acknowledges the request.

        Raises:
            MemoriaConnectionError: network unreachable or timeout.
            MemoriaAPIError: server responded with an HTTP error (e.g. 401, 404).
            MemoriaResponseError: unrecognized health response on HTTP success.
        """
        try:
            data = self._request("GET", "/health")
        except (MemoriaConnectionError, MemoriaAPIError):
            raise
        except Exception as exc:
            raise MemoriaConnectionError(str(exc)) from exc
        return _check_health_response(data)

    def observe(
        self,
        messages: list[dict[str, str]],
        *,
        session_id: str | None = None,
        subject_id: str | None = None,
        branch: str | None = None,
    ) -> ObserveResult:
        """Submit a conversation turn for automatic memory extraction."""
        body = _strip_none(
            {
                "messages": messages,
                "session_id": session_id,
                "subject_id": subject_id,
                "branch": _observe_branch(branch),
            }
        )
        data = self._request("POST", "/v1/observe", json=body)
        return ObserveResult.from_dict(data)

    def observe_deduplicated(
        self,
        messages: list[dict[str, str]],
        *,
        exclude_memory_ids: list[str],
        session_id: str | None = None,
        subject_id: str | None = None,
        branch: str | None = None,
    ) -> ObserveResult:
        """Observe a turn while excluding memories already stored explicitly."""
        body = _strip_none(
            {
                "messages": messages,
                "exclude_memory_ids": _observe_exclusions(exclude_memory_ids),
                "session_id": session_id,
                "subject_id": subject_id,
                "branch": _observe_branch(branch),
            }
        )
        data = self._request("POST", "/v1/observe/deduplicated", json=body)
        return ObserveResult.from_dict(data)


# ---------------------------------------------------------------------------
# Async client
# ---------------------------------------------------------------------------


class AsyncMemoriaClient(_HttpTransport):
    """Asynchronous Memoria REST API client.

    Usage::

        async with AsyncMemoriaClient(base_url="http://localhost:8100", api_key="sk-...") as client:
            mem = await client.memories.store(content="Hello, Memoria!")
            result = await client.memories.retrieve(query="Hello")
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float = _DEFAULT_TIMEOUT,
        max_retries: int = _DEFAULT_MAX_RETRIES,
        retry_unsafe_writes: bool = False,
    ) -> None:
        super().__init__(
            base_url,
            api_key,
            timeout=timeout,
            max_retries=max_retries,
            retry_unsafe_writes=retry_unsafe_writes,
        )
        self._ahttp = httpx.AsyncClient(
            headers=_build_headers(api_key),
            timeout=httpx.Timeout(timeout),
        )
        self.memories = AsyncMemoriesResource(self)
        self.snapshots = AsyncSnapshotsResource(self)
        self.branches = AsyncBranchesResource(self)
        self.profile = AsyncProfileResource(self)
        self.governance = AsyncGovernanceResource(self)

    # ------------------------------------------------------------------
    # Context-manager support
    # ------------------------------------------------------------------

    async def __aenter__(self) -> AsyncMemoriaClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the underlying httpx async connection pool."""
        await self._ahttp.aclose()

    # ------------------------------------------------------------------
    # Top-level helpers
    # ------------------------------------------------------------------

    async def ping(self) -> bool:
        """Return True when the Memoria health endpoint acknowledges the request.

        Raises:
            MemoriaConnectionError: network unreachable or timeout.
            MemoriaAPIError: server responded with an HTTP error (e.g. 401, 404).
            MemoriaResponseError: unrecognized health response on HTTP success.
        """
        try:
            data = await self._arequest("GET", "/health")
        except (MemoriaConnectionError, MemoriaAPIError):
            raise
        except Exception as exc:
            raise MemoriaConnectionError(str(exc)) from exc
        return _check_health_response(data)

    async def observe(
        self,
        messages: list[dict[str, str]],
        *,
        session_id: str | None = None,
        subject_id: str | None = None,
        branch: str | None = None,
    ) -> ObserveResult:
        """Submit a conversation turn for automatic memory extraction."""
        body = _strip_none(
            {
                "messages": messages,
                "session_id": session_id,
                "subject_id": subject_id,
                "branch": _observe_branch(branch),
            }
        )
        data = await self._arequest("POST", "/v1/observe", json=body)
        return ObserveResult.from_dict(data)

    async def observe_deduplicated(
        self,
        messages: list[dict[str, str]],
        *,
        exclude_memory_ids: list[str],
        session_id: str | None = None,
        subject_id: str | None = None,
        branch: str | None = None,
    ) -> ObserveResult:
        """Observe a turn while excluding memories already stored explicitly."""
        body = _strip_none(
            {
                "messages": messages,
                "exclude_memory_ids": _observe_exclusions(exclude_memory_ids),
                "session_id": session_id,
                "subject_id": subject_id,
                "branch": _observe_branch(branch),
            }
        )
        data = await self._arequest("POST", "/v1/observe/deduplicated", json=body)
        return ObserveResult.from_dict(data)
