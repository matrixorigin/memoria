"""snapshots resource — sync and async."""

from __future__ import annotations

import builtins
import operator
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from ..exceptions import MemoriaConnectionError, MemoriaResponseError, MemoriaValidationError
from ..models import Snapshot

if TYPE_CHECKING:
    from .._http import _HttpTransport


def _strip_none(d: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in d.items() if v is not None}


def _snapshot_path(name: str, suffix: str = "") -> str:
    # A snapshot selector is one literal segment, never URL navigation or a query.
    encoded = quote(name, safe="")
    if name in {".", ".."}:
        encoded = "%2E" * len(name)
    return f"/v1/snapshots/{encoded}{suffix}"


def _validate_delete_filters(names: list[str] | None, prefix: str | None) -> None:
    # The server splits scalar names on commas and ignores non-string array
    # entries. Reject malformed input before it can select a different set.
    if names is not None and (
        not isinstance(names, list) or any(not isinstance(name, str) for name in names)
    ):
        raise MemoriaValidationError("delete: names must be a list of strings")
    # The API implements prefix deletion with starts_with(). An empty prefix
    # therefore matches every visible snapshot instead of acting as a no-op.
    if prefix is not None and not prefix.strip():
        raise MemoriaValidationError("delete: prefix must not be empty")


def _validate_delete_names(name: str | None, names: list[str] | None) -> None:
    # Both DELETE and bulk POST reach a server selector that trims each
    # name. Never let padding silently redirect a delete to another name.
    targets = [name] if name is not None else names
    if isinstance(targets, list):
        for target in targets:
            if isinstance(target, str) and (not target or target != target.strip()):
                raise MemoriaValidationError(
                    "delete: snapshot names must be non-empty without surrounding whitespace"
                )


def _parse_created_snapshot(data: Any) -> Snapshot:
    if isinstance(data, dict):
        if data.get("success") is False or data.get("ok") is False or data.get("error"):
            raise MemoriaResponseError("Invalid snapshot creation response: explicit failure")
        name = data.get("name")
        if not isinstance(name, str) or not name.strip():
            raise MemoriaResponseError(
                "Invalid snapshot creation response: expected a non-blank name"
            )
    return Snapshot.from_dict(data)


def _check_bulk_delete_response(data: Any) -> None:
    # Bulk deletion uses POST and is not covered by the transport's DELETE checks.
    if isinstance(data, dict) and (
        data.get("success") is False or data.get("ok") is False or data.get("error")
    ):
        raise MemoriaResponseError("Invalid snapshot bulk delete response: server reported failure")


def _check_rollback_response(data: Any, name: str) -> None:
    # Preserve legacy acknowledgements. The transport maps 204, empty bodies
    # and JSON null to None. A named receipt must confirm this exact snapshot.
    if data is None or data == {"status": "ok"}:
        return
    if data != {"result": f"Rolled back to snapshot '{name}'"}:
        raise MemoriaResponseError(
            "Invalid snapshot rollback response; verify state before retrying"
        )


def _snapshot_list_params(
    limit: int, offset: int, include_safety: bool | None, resolve_memory_counts: bool | None
) -> dict[str, int | bool]:
    for name, value in (("limit", limit), ("offset", offset)):
        if isinstance(value, bool) or not isinstance(value, int) or not -2**63 <= value < 2**63:
            raise MemoriaValidationError(f"snapshot list: {name} must be a signed 64-bit integer")
    # HTTPX calls str() on query values. Integer enums can display a name instead of digits.
    params: dict[str, int | bool] = {
        "limit": operator.index(limit),
        "offset": operator.index(offset),
    }
    for name, flag in (
        ("include_safety", include_safety),
        ("resolve_memory_counts", resolve_memory_counts),
    ):
        if flag is not None:
            if not isinstance(flag, bool):
                raise MemoriaValidationError(f"snapshot list: {name} must be a boolean")
            params[name] = flag
    return params


def _parse_snapshot_list(data: Any) -> builtins.list[Snapshot]:
    """Accept supported list envelopes; never mistake a malformed response for empty."""
    if data is None:  # 204 No Content
        return []
    if isinstance(data, dict):
        if data.get("error") or data.get("success") is False or data.get("ok") is False:
            raise MemoriaConnectionError("snapshot list response reported a failure")
        # An explicitly empty snapshots field is authoritative. Do not fall
        # back to stale compatibility items just because [] is falsey.
        if "snapshots" in data:
            items = data["snapshots"]
        elif "items" in data:
            items = data["items"]
        else:
            raise MemoriaConnectionError("snapshot list response missing snapshots/items")
    else:
        items = data  # Legacy plain-list envelope.

    if items is None:  # Older servers may return an explicit null list.
        return []
    if not isinstance(items, builtins.list):
        raise MemoriaConnectionError("snapshot list response must be a list")
    if any(
        not isinstance(item, dict)
        or not isinstance(item.get("name"), str)
        or not item["name"].strip()
        for item in items
    ):
        raise MemoriaConnectionError("snapshot list response contains an invalid snapshot")
    try:
        return [Snapshot.from_dict(item) for item in items]
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise MemoriaConnectionError("snapshot list response contains an invalid snapshot") from exc


class SnapshotsResource:
    def __init__(self, client: _HttpTransport) -> None:
        self._client = client

    def create(self, name: str, *, description: str | None = None) -> Snapshot:
        body = _strip_none({"name": name, "description": description})
        data = self._client._request("POST", "/v1/snapshots", json=body)
        return _parse_created_snapshot(data)

    def list(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        include_safety: bool | None = None,
        resolve_memory_counts: bool | None = None,
    ) -> list[Snapshot]:
        """List snapshots, optionally excluding safety snapshots or skipping count backfill."""
        params = _snapshot_list_params(limit, offset, include_safety, resolve_memory_counts)
        data = self._client._request("GET", "/v1/snapshots", params=params, reject_empty_json=True)
        return _parse_snapshot_list(data)

    def rollback(self, name: str) -> None:
        data = self._client._request("POST", _snapshot_path(name, "/rollback"), json={})
        _check_rollback_response(data, name)

    def delete(
        self,
        name: str | None = None,
        *,
        names: builtins.list[str] | None = None,
        prefix: str | None = None,
        older_than: str | None = None,
    ) -> None:
        """Delete snapshot(s).

        Single form:  delete(name="snap1")
        Bulk form:    delete(names=["s1","s2"]) | delete(prefix="pre_") | delete(older_than="…")

        Ambiguous failures are not retried by default: a snapshot can be
        recreated with the same name before the client retries.
        """
        _validate_delete_filters(names, prefix)
        selectors = sum(
            [
                1 if name is not None else 0,
                1 if names is not None else 0,
                1 if prefix is not None else 0,
                1 if older_than is not None else 0,
            ]
        )
        if selectors == 0:
            raise MemoriaValidationError(
                "delete: must provide name, names, prefix, or older_than"
            )
        if selectors > 1:
            raise MemoriaValidationError(
                "delete: name, names, prefix, older_than are mutually exclusive"
            )
        _validate_delete_names(name, names)
        if name is not None:
            # A retry after a lost response could delete a replacement snapshot.
            self._client._request("DELETE", _snapshot_path(name), idempotent=False)
        else:
            body = _strip_none({"names": names, "prefix": prefix, "older_than": older_than})
            data = self._client._request("POST", "/v1/snapshots/delete", json=body)
            _check_bulk_delete_response(data)


class AsyncSnapshotsResource:
    def __init__(self, client: _HttpTransport) -> None:
        self._client = client

    async def create(self, name: str, *, description: str | None = None) -> Snapshot:
        body = _strip_none({"name": name, "description": description})
        data = await self._client._arequest("POST", "/v1/snapshots", json=body)
        return _parse_created_snapshot(data)

    async def list(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        include_safety: bool | None = None,
        resolve_memory_counts: bool | None = None,
    ) -> list[Snapshot]:
        """List snapshots, optionally excluding safety snapshots or skipping count backfill."""
        params = _snapshot_list_params(limit, offset, include_safety, resolve_memory_counts)
        data = await self._client._arequest(
            "GET", "/v1/snapshots", params=params, reject_empty_json=True
        )
        return _parse_snapshot_list(data)

    async def rollback(self, name: str) -> None:
        data = await self._client._arequest("POST", _snapshot_path(name, "/rollback"), json={})
        _check_rollback_response(data, name)

    async def delete(
        self,
        name: str | None = None,
        *,
        names: builtins.list[str] | None = None,
        prefix: str | None = None,
        older_than: str | None = None,
    ) -> None:
        """Delete snapshots; ambiguous failures are not retried by default."""
        _validate_delete_filters(names, prefix)
        selectors = sum(
            [
                1 if name is not None else 0,
                1 if names is not None else 0,
                1 if prefix is not None else 0,
                1 if older_than is not None else 0,
            ]
        )
        if selectors == 0:
            raise MemoriaValidationError(
                "delete: must provide name, names, prefix, or older_than"
            )
        if selectors > 1:
            raise MemoriaValidationError(
                "delete: name, names, prefix, older_than are mutually exclusive"
            )
        _validate_delete_names(name, names)
        if name is not None:
            # A retry after a lost response could delete a replacement snapshot.
            await self._client._arequest("DELETE", _snapshot_path(name), idempotent=False)
        else:
            body = _strip_none({"names": names, "prefix": prefix, "older_than": older_than})
            data = await self._client._arequest("POST", "/v1/snapshots/delete", json=body)
            _check_bulk_delete_response(data)
