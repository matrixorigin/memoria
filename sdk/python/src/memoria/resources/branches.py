"""branches resource — sync and async."""

from __future__ import annotations

import builtins
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from ..exceptions import MemoriaConnectionError, MemoriaResponseError, MemoriaValidationError
from ..models import ApplyResult, Branch, _require_memory_result, _require_object

if TYPE_CHECKING:
    from .._http import _HttpTransport


_PICK_SELECTOR_FIELDS = {
    "key_list": {"type", "keys"},
    "snapshot_range": {"type", "from_snapshot", "to_snapshot"},
    "retrieve": {"type", "query", "top_k", "min_score"},
}


def _pick_target(target: str) -> str:
    # Omitting the argument defaults to main. Do not let _strip_none turn
    # an explicitly missing destination into a write to main.
    if not isinstance(target, str) or not target:
        raise MemoriaValidationError("pick: target must be a non-empty string")
    return target


def _pick_selector(selector: dict[str, Any]) -> dict[str, Any]:
    # The API ignores unknown selector fields. A nested dry_run would turn a
    # preview into a write, and a misplaced limit would leave top_k at five.
    if not isinstance(selector, dict):
        raise MemoriaValidationError("pick: selector must be an object")
    fields = selector.copy()
    kind = fields.get("type")
    if not isinstance(kind, str) or kind not in _PICK_SELECTOR_FIELDS:
        raise MemoriaValidationError(
            "pick: selector type must be key_list, snapshot_range or retrieve"
        )
    if "dry_run" in fields:
        raise MemoriaValidationError("pick: pass dry_run as a separate argument outside selector")
    if kind == "retrieve":
        # A blank query can still rank and apply changes without a search match.
        query = fields.get("query")
        if not isinstance(query, str) or not query.strip():
            raise MemoriaValidationError("pick: retrieve selector query must be a non-blank string")
    if not fields.keys() <= _PICK_SELECTOR_FIELDS[kind]:
        allowed = ", ".join(sorted(_PICK_SELECTOR_FIELDS[kind]))
        raise MemoriaValidationError(f"pick: {kind} selector only accepts {allowed}")
    if kind == "key_list":
        # The server trims keys and drops blank entries before applying changes.
        keys = fields.get("keys")
        if not isinstance(keys, (list, tuple)) or not keys:
            raise MemoriaValidationError("pick: selector keys must be a non-empty array")
        keys = list(keys)
        if any(not isinstance(key, str) or not key or key != key.strip() for key in keys):
            raise MemoriaValidationError(
                "pick: selector keys must be non-empty strings without surrounding whitespace"
            )
        fields["keys"] = keys
    return fields


def _strip_none(d: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in d.items() if v is not None}


def _validate_branch_name(name: str) -> None:
    if not isinstance(name, str) or not name:
        raise MemoriaValidationError("branch name must be a non-empty string")


def _branch_path(name: str, suffix: str = "") -> str:
    # Display names are data, not URL syntax. Preserve literal percent signs
    # and dot-only names that httpx would otherwise normalize as navigation.
    _validate_branch_name(name)
    encoded = quote(name, safe="")
    if name in {".", ".."}:
        encoded = "%2E" * len(name)
    return f"/v1/branches/{encoded}{suffix}"


def _parse_diff_items(data: Any) -> dict[str, Any]:
    preview = _require_object(data, "branch diff-items")
    # Older responses may omit categories. A present category contains rows,
    # never a summary count or null standing in for an empty array.
    for category in ("added", "updated", "removed", "conflicts", "behind_main"):
        if category not in preview:
            continue
        rows = preview[category]
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise MemoriaResponseError(
                f"Invalid branch diff-items response: {category} must be an array of objects"
            )
    return preview


def _diff_items_params(limit: int | None, cursor: str | None) -> dict[str, Any]:
    # The REST endpoint only accepts a per-category limit. Sending a cursor
    # would silently retrieve the same bounded preview, not the requested page.
    if cursor is not None:
        raise MemoriaValidationError("diff_items: cursor pagination is not supported")
    # The server clamps the limit, so a request for zero can return one item per category.
    if limit is not None and (type(limit) is not int or not 1 <= limit <= 500):
        raise MemoriaValidationError("diff_items: limit must be an integer between 1 and 500")
    return _strip_none({"limit": limit})


def _parse_diff_summary(data: Any) -> dict[str, Any]:
    summary = _require_object(data, "branch diff")
    # Count-only summaries omit result. The REST handler uses text even for no changes.
    if "result" in summary and not isinstance(summary["result"], str):
        raise MemoriaResponseError("Invalid branch diff response: result must be text")
    return summary


def _branch_creation_response(data: Any, name: str) -> Branch:
    """Reject malformed success responses rather than reporting a phantom branch."""
    if (
        isinstance(data, dict)
        and "error" not in data
        and data.get("success") is not False
        and data.get("ok") is not False
    ):
        if "name" in data:
            if data["name"] == name and "result" not in data:
                return Branch.from_dict(data)
        elif data.get("result") == f"Created branch '{name}'":
            return Branch(name=name)
    raise MemoriaConnectionError("Invalid branch creation response")


def _validate_checkout_response(data: Any, name: str) -> None:
    # Subsequent writes without an explicit branch use the server's active branch.
    receipt = _require_object(data, "branch checkout")
    # Keep the legacy acknowledgement exact: health endpoints also return status=ok.
    if receipt == {"status": "ok"}:
        return
    result = receipt.get("result")
    if (
        receipt.keys() == {"result"}
        and isinstance(result, str)
        and re.fullmatch(
            rf"Switched to branch '{re.escape(name)}'(?:\. [0-9]+ memories on this branch\.)?",
            result,
        )
    ):
        return
    raise MemoriaResponseError("Invalid branch checkout response: switch not confirmed")


def _apply_body(
    adds: list[str] | None,
    removes: list[str] | None,
    updates: list[dict[str, str]] | None,
    accept_branch_conflicts: list[str] | None,
) -> dict[str, Any]:
    # The server drops empty IDs and incomplete update pairs before applying
    # the remaining changes. They never appear among the skipped IDs.
    def valid_id(value: object) -> bool:
        return isinstance(value, str) and bool(value)

    body: dict[str, Any] = {}
    for field, ids in (
        ("adds", adds),
        ("removes", removes),
        ("accept_branch_conflicts", accept_branch_conflicts),
    ):
        if ids is None:
            continue
        if not isinstance(ids, (list, tuple)) or not all(map(valid_id, ids)):
            raise MemoriaValidationError(f"apply: {field} must contain non-empty IDs")
        body[field] = ids
    if updates is not None:
        if not isinstance(updates, (list, tuple)) or any(
            not isinstance(pair, dict)
            or not valid_id(pair.get("old_id"))
            or not valid_id(pair.get("new_id"))
            for pair in updates
        ):
            raise MemoriaValidationError("apply: updates require non-empty old_id and new_id")
        body["updates"] = updates
    return body


def _parse_branch_list(data: Any) -> list[Branch]:
    if isinstance(data, dict):
        _require_memory_result(data, "branch list")
        if "branches" not in data:
            raise MemoriaResponseError("Invalid branch list: missing branches field")
        data = data["branches"]
    if data is None:  # No content or a legacy null list.
        return []
    if not isinstance(data, list):
        raise MemoriaResponseError("Invalid branch list: expected an array")
    return [Branch.from_dict(item) for item in data]


class BranchesResource:
    def __init__(self, client: _HttpTransport) -> None:
        self._client = client

    def create(self, name: str) -> Branch:
        _validate_branch_name(name)
        data = self._client._request("POST", "/v1/branches", json={"name": name})
        return _branch_creation_response(data, name)

    def list(self) -> list[Branch]:
        data = self._client._request("GET", "/v1/branches", reject_empty_json=True)
        return _parse_branch_list(data)

    def checkout(self, name: str) -> None:
        data = self._client._request("POST", _branch_path(name, "/checkout"), json={})
        _validate_checkout_response(data, name)

    def diff(self, name: str) -> dict[str, Any]:
        """Return high-level diff statistics (no pagination)."""
        data = self._client._request("GET", _branch_path(name, "/diff"))
        return _parse_diff_summary(data)

    def diff_items(
        self,
        name: str,
        *,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Return a bounded per-category diff; cursor pagination is not supported."""
        params = _diff_items_params(limit, cursor)
        data = self._client._request("GET", _branch_path(name, "/diff-items"), params=params)
        return _parse_diff_items(data)

    def merge(self, name: str, *, strategy: str = "accept") -> None:
        self._client._request("POST", _branch_path(name, "/merge"), json={"strategy": strategy})

    def delete(self, name: str) -> None:
        """Delete a branch; ambiguous failures are not retried by default.

        A later branch may reuse the name, so retrying could delete it instead.
        """
        # A different branch may be created with the same name after deletion.
        self._client._request("DELETE", _branch_path(name), idempotent=False)

    def apply(
        self,
        name: str,
        *,
        adds: builtins.list[str] | None = None,
        removes: builtins.list[str] | None = None,
        updates: builtins.list[dict[str, str]] | None = None,
        accept_branch_conflicts: builtins.list[str] | None = None,
    ) -> ApplyResult:
        body = _apply_body(adds, removes, updates, accept_branch_conflicts)
        data = self._client._request("POST", _branch_path(name, "/apply"), json=body)
        return ApplyResult.from_dict(data)

    def pick(
        self,
        name: str,
        *,
        selector: dict[str, Any],
        strategy: str = "fail",
        target: str = "main",
        dry_run: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body = _strip_none(
            {
                "selector": _pick_selector(selector),
                "strategy": strategy,
                "target": _pick_target(target),
                "dry_run": dry_run,
            }
        )
        return _require_object(
            self._client._request(
                "POST", _branch_path(name, "/pick"), json=body, idempotent=dry_run is not None
            ),
            "branch pick",
        )


class AsyncBranchesResource:
    def __init__(self, client: _HttpTransport) -> None:
        self._client = client

    async def create(self, name: str) -> Branch:
        _validate_branch_name(name)
        data = await self._client._arequest("POST", "/v1/branches", json={"name": name})
        return _branch_creation_response(data, name)

    async def list(self) -> list[Branch]:
        data = await self._client._arequest("GET", "/v1/branches", reject_empty_json=True)
        return _parse_branch_list(data)

    async def checkout(self, name: str) -> None:
        data = await self._client._arequest("POST", _branch_path(name, "/checkout"), json={})
        _validate_checkout_response(data, name)

    async def diff(self, name: str) -> dict[str, Any]:
        data = await self._client._arequest("GET", _branch_path(name, "/diff"))
        return _parse_diff_summary(data)

    async def diff_items(
        self,
        name: str,
        *,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Return a bounded per-category diff; cursor pagination is not supported."""
        params = _diff_items_params(limit, cursor)
        data = await self._client._arequest("GET", _branch_path(name, "/diff-items"), params=params)
        return _parse_diff_items(data)

    async def merge(self, name: str, *, strategy: str = "accept") -> None:
        await self._client._arequest(
            "POST", _branch_path(name, "/merge"), json={"strategy": strategy}
        )

    async def delete(self, name: str) -> None:
        """Delete a branch; ambiguous failures are not retried by default."""
        # A retry after a lost response could delete a replacement branch.
        await self._client._arequest("DELETE", _branch_path(name), idempotent=False)

    async def apply(
        self,
        name: str,
        *,
        adds: builtins.list[str] | None = None,
        removes: builtins.list[str] | None = None,
        updates: builtins.list[dict[str, str]] | None = None,
        accept_branch_conflicts: builtins.list[str] | None = None,
    ) -> ApplyResult:
        body = _apply_body(adds, removes, updates, accept_branch_conflicts)
        data = await self._client._arequest("POST", _branch_path(name, "/apply"), json=body)
        return ApplyResult.from_dict(data)

    async def pick(
        self,
        name: str,
        *,
        selector: dict[str, Any],
        strategy: str = "fail",
        target: str = "main",
        dry_run: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body = _strip_none(
            {
                "selector": _pick_selector(selector),
                "strategy": strategy,
                "target": _pick_target(target),
                "dry_run": dry_run,
            }
        )
        return _require_object(
            await self._client._arequest(
                "POST", _branch_path(name, "/pick"), json=body, idempotent=dry_run is not None
            ),
            "branch pick",
        )
