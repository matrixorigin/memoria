"""memories resource — sync and async."""

from __future__ import annotations

import builtins
import json
import math
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from ..exceptions import MemoriaResponseError, MemoriaValidationError
from ..models import Memory, MemoryPage, PurgeResult, RetrieveResult

if TYPE_CHECKING:
    from .._http import _HttpTransport

# Public REST contract. Keep these values synchronized with the exported
# constants in `memoria-storage/src/store.rs`.
_EXTRA_METADATA_FILTER_MAX_FIELDS = 16
_EXTRA_METADATA_FILTER_MAX_KEY_BYTES = 64
_EXTRA_METADATA_FILTER_MAX_VALUE_BYTES = 1024
_FULLTEXT_QUERY_MAX_BYTES = 4096
_FULLTEXT_SEARCH_DEFAULT_LIMIT = 20
_FULLTEXT_SEARCH_MAX_LIMIT = 100
_MEMORY_CURSOR_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")

_MEMORY_TYPE_NAMES = {
    "semantic",
    "working",
    "episodic",
    "profile",
    "tool_result",
    "procedural",
}


def _strip_none(d: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in d.items() if v is not None}


def _validate_write_branch(branch: object, *, operation: str | None = None) -> None:
    # The API trims names and treats blanks as omitted. That can silently
    # redirect a write, even by ID when two branches share the same memory.
    if branch is not None and (
        not isinstance(branch, str) or not branch or branch != branch.strip()
    ):
        message = "branch must be a non-empty string without surrounding whitespace"
        raise MemoriaValidationError(
            f"{operation}: {message}" if operation else f"{message} or None"
        )


def _validate_batch_write(items: list[dict[str, Any]], branch: str | None) -> int:
    """Validate the batch before dispatch and return the expected receipt count."""
    if not isinstance(items, (list, tuple)):
        raise MemoriaValidationError("store_batch: items must be a list or tuple of dictionaries")
    count = len(items)
    if count > 100:
        raise MemoriaValidationError("store_batch: items must not exceed 100")
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise MemoriaValidationError(f"store_batch: items[{index}] must be a dictionary")

    # Match the API's validate_batch_write_fields, including its field order.
    # A JSON null is equivalent to omission. Zero and empty strings are explicit.
    for field in ("idempotency_key", "observed_at", "initial_confidence"):
        if any(item.get(field) is not None for item in items):
            raise MemoriaValidationError(f"store_batch: {field} requires memories.store()")
    _validate_write_branch(branch)
    for item in items:
        _validate_write_branch(item.get("branch"))
    return count


def _parse_memory_list(data: Any, expected_count: int) -> builtins.list[Memory]:
    """Parse a batch-store response, which must be a JSON array of memories."""
    if not isinstance(data, list):
        raise MemoriaResponseError(
            "Invalid store_batch response: expected a JSON array, got "
            + ("an empty body" if data is None else type(data).__name__)
        )
    if len(data) != expected_count:
        raise MemoriaResponseError(
            f"Invalid store_batch response: expected {expected_count} memories, got {len(data)}"
        )
    return [Memory.from_dict(m) for m in data]


def _validate_feedback_receipt(data: object, memory_id: str, signal: str) -> None:
    # Older servers can return no body or only a feedback_id. When present,
    # the echoed fields must describe this write. Never replay it on mismatch.
    if data is None:
        return
    if not isinstance(data, dict):
        raise MemoriaResponseError("Invalid feedback response: expected an object")
    if data.get("success") is False or data.get("ok") is False or data.get("error"):
        raise MemoriaResponseError("Invalid feedback response: explicit failure")
    feedback_id = data.get("feedback_id")
    if not isinstance(feedback_id, str) or not feedback_id.strip():
        raise MemoriaResponseError("Invalid feedback response: expected a non-blank feedback_id")
    if "memory_id" in data and data["memory_id"] != memory_id:
        raise MemoriaResponseError("Invalid feedback response: memory_id mismatch")
    if "signal" in data and data["signal"] != signal:
        raise MemoriaResponseError("Invalid feedback response: signal mismatch")


def _memory_path(memory_id: str, suffix: str = "") -> str:
    # IDs are literal selectors, not query strings, fragments, or navigation.
    # Match the branch/snapshot boundary, including httpx dot normalization.
    encoded = quote(memory_id, safe="")
    if memory_id in {".", ".."}:
        encoded = "%2E" * len(memory_id)
    return f"/v1/memories/{encoded}{suffix}"


def _parse_memory_page(data: Any, cursor: str | None) -> MemoryPage:
    page = MemoryPage.from_dict(data)
    if cursor is not None and page.next_cursor == cursor:
        raise MemoriaResponseError("Invalid memory page: next_cursor repeats the request cursor")
    return page


def _list_params(limit: int, cursor: str | None, **filters: str | None) -> dict[str, Any]:
    if type(limit) is not int:
        raise MemoriaValidationError("list: limit must be an integer")
    if limit < 1 or limit > 500:
        raise MemoriaValidationError("list: limit must be between 1 and 500")
    _validate_memory_cursor(cursor, "list")
    # A blank filter can disappear during server normalization. HTTPX also
    # drops empty sequences, turning an explicit selector into an omitted one.
    for name, value in filters.items():
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise MemoriaValidationError(f"list: {name} must be a non-empty string when provided")
    # HTTPX calls str() on query parameters. For a str-backed Enum this can
    # send the member name instead of the stored memory type.
    memory_type = filters.get("memory_type")
    if memory_type is not None:
        filters["memory_type"] = str.__str__(memory_type)
    return _strip_none({"limit": limit, "cursor": cursor, **filters})


def _validate_memory_cursor(cursor: str | None, operation: str) -> None:
    if cursor is not None and (
        not isinstance(cursor, str)
        or len(cursor) != 32
        or any(char not in _MEMORY_CURSOR_HEX_DIGITS for char in cursor)
    ):
        raise MemoriaValidationError(
            f"{operation}: cursor must be a 32-character hexadecimal memory_id"
        )


def _normalize_query_memory_types(
    memory_types: list[str] | None,
) -> list[str] | None:
    if memory_types is None:
        return None
    if not isinstance(memory_types, list):
        raise MemoriaValidationError("query: memory_types must be a list")
    if not memory_types:
        raise MemoriaValidationError(
            "query: memory_types must contain at least one value when provided"
        )
    normalized: list[str] = []
    seen: set[str] = set()
    for value in memory_types:
        if not isinstance(value, str):
            raise MemoriaValidationError("query: memory_types entries must be strings")
        value = value.strip()
        if not value:
            raise MemoriaValidationError("query: memory_types entries must not be empty")
        if value not in _MEMORY_TYPE_NAMES:
            raise MemoriaValidationError(f"query: unknown memory type: {value}")
        if value not in seen:
            seen.add(value)
            normalized.append(value)
    return normalized or None


def _validate_structured_query(
    *,
    extra_metadata_filter: dict[str, Any] | None,
    subject_id: str | None,
    memory_types: list[str] | None,
    session_id: str | None,
    trust_tier: str | None,
    branch: str | None,
    limit: int,
) -> tuple[
    list[str] | None,
    str | None,
    str | None,
    str | None,
    str | None,
]:
    if type(limit) is not int:
        raise MemoriaValidationError("query: limit must be an integer")
    if limit < 1 or limit > 500:
        raise MemoriaValidationError("query: limit must be between 1 and 500")
    if extra_metadata_filter is not None and not isinstance(extra_metadata_filter, dict):
        raise MemoriaValidationError("query: extra_metadata_filter must be a dictionary")
    for name, value in [
        ("subject_id", subject_id),
        ("session_id", session_id),
        ("trust_tier", trust_tier),
        ("branch", branch),
    ]:
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise MemoriaValidationError(f"query: {name} must be a non-empty string when provided")
    subject_id = subject_id.strip() if subject_id is not None else None
    session_id = session_id.strip() if session_id is not None else None
    trust_tier = trust_tier.strip() if trust_tier is not None else None
    branch = branch.strip() if branch is not None else None
    memory_types = _normalize_query_memory_types(memory_types)
    has_selector = any(
        [
            bool(extra_metadata_filter),
            bool(subject_id and subject_id.strip()),
            bool(memory_types),
            bool(session_id and session_id.strip()),
            bool(trust_tier and trust_tier.strip()),
            bool(branch and branch.strip()),
        ]
    )
    if not has_selector:
        raise MemoriaValidationError("query: at least one filter selector is required")
    if extra_metadata_filter is not None:
        if len(extra_metadata_filter) > 16:
            raise MemoriaValidationError(
                "query: extra_metadata_filter must not contain more than 16 fields"
            )
        for key, value in extra_metadata_filter.items():
            if not isinstance(key, str):
                raise MemoriaValidationError("query: extra_metadata_filter keys must be strings")
            try:
                key_bytes = len(key.encode("utf-8"))
            except UnicodeEncodeError as error:
                raise MemoriaValidationError(
                    "query: extra_metadata_filter keys must be valid UTF-8"
                ) from error
            valid_key = (
                bool(key)
                and key_bytes <= 64
                and (key[0].isascii() and (key[0].isalpha() or key[0] == "_"))
                and all(char.isascii() and (char.isalnum() or char == "_") for char in key[1:])
            )
            if not valid_key:
                raise MemoriaValidationError(
                    "query: extra_metadata_filter keys must start with an ASCII letter or "
                    "underscore, contain only ASCII letters, digits, or underscore, and "
                    "must not exceed 64 bytes"
                )
            if not isinstance(value, (str, int, float, bool)):
                raise MemoriaValidationError(
                    "query: extra_metadata_filter values must be strings, numbers, or booleans"
                )
            if isinstance(value, float) and not math.isfinite(value):
                raise MemoriaValidationError(
                    "query: extra_metadata_filter numeric values must be finite"
                )
            try:
                encoded_value = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode(
                    "utf-8"
                )
            except (ValueError, UnicodeEncodeError) as error:
                raise MemoriaValidationError(
                    "query: extra_metadata_filter values must be valid JSON scalars "
                    "encoded as UTF-8"
                ) from error
            if len(encoded_value) > 1024:
                raise MemoriaValidationError(
                    "query: extra_metadata_filter values must not exceed 1024 bytes"
                )
    return memory_types, subject_id, session_id, trust_tier, branch


def _validate_fulltext_metadata_filter(
    extra_metadata_filter: dict[str, Any] | None,
) -> None:
    if extra_metadata_filter is None:
        return
    if not isinstance(extra_metadata_filter, dict):
        raise MemoriaValidationError("extra_metadata_filter must be a dictionary")
    if len(extra_metadata_filter) > _EXTRA_METADATA_FILTER_MAX_FIELDS:
        raise MemoriaValidationError(
            "extra_metadata_filter must not contain more than "
            f"{_EXTRA_METADATA_FILTER_MAX_FIELDS} fields"
        )
    for key, value in extra_metadata_filter.items():
        if not isinstance(key, str):
            raise MemoriaValidationError("extra_metadata_filter keys must be strings")
        try:
            key_bytes = len(key.encode("utf-8"))
        except UnicodeEncodeError as error:
            raise MemoriaValidationError(
                "extra_metadata_filter keys must be valid UTF-8"
            ) from error
        valid_key = (
            bool(key)
            and key_bytes <= _EXTRA_METADATA_FILTER_MAX_KEY_BYTES
            and (key[0].isascii() and (key[0].isalpha() or key[0] == "_"))
            and all(char.isascii() and (char.isalnum() or char == "_") for char in key[1:])
        )
        if not valid_key:
            raise MemoriaValidationError(
                "extra_metadata_filter keys must start with an ASCII letter or underscore "
                "and contain only ASCII letters, digits, or underscore, and must not "
                f"exceed {_EXTRA_METADATA_FILTER_MAX_KEY_BYTES} bytes"
            )
        if not isinstance(value, (str, int, float, bool)):
            raise MemoriaValidationError(
                "extra_metadata_filter values must be strings, numbers, or booleans"
            )
        if isinstance(value, float) and not math.isfinite(value):
            raise MemoriaValidationError("extra_metadata_filter numeric values must be finite")
        try:
            encoded_value = json.dumps(
                value, ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
        except (ValueError, UnicodeEncodeError) as error:
            raise MemoriaValidationError(
                "extra_metadata_filter values must be valid JSON scalars encoded as UTF-8"
            ) from error
        if len(encoded_value) > _EXTRA_METADATA_FILTER_MAX_VALUE_BYTES:
            raise MemoriaValidationError(
                "extra_metadata_filter values must not exceed "
                f"{_EXTRA_METADATA_FILTER_MAX_VALUE_BYTES} bytes"
            )


def _normalize_fulltext_memory_types(
    memory_types: list[str] | None,
) -> list[str] | None:
    if memory_types is None:
        return None
    if not isinstance(memory_types, list):
        raise MemoriaValidationError("fulltext_search: memory_types must be a list")
    normalized: list[str] = []
    seen: set[str] = set()
    for value in memory_types:
        if not isinstance(value, str):
            raise MemoriaValidationError(
                "fulltext_search: memory_types entries must be strings"
            )
        value = value.strip()
        if not value:
            raise MemoriaValidationError(
                "fulltext_search: memory_types entries must not be empty when provided"
            )
        if value not in _MEMORY_TYPE_NAMES:
            raise MemoriaValidationError(f"fulltext_search: unknown memory type: {value}")
        if value not in seen:
            seen.add(value)
            normalized.append(value)
    return normalized or None


def _validate_retrieval_options(
    operation: str, query: str, top_k: int, subject_id: str | None, branch: str | None
) -> None:
    if not isinstance(query, str):
        raise MemoriaValidationError(f"{operation}: query must be a string")
    try:
        query.encode("utf-8")
    except UnicodeEncodeError as error:
        raise MemoriaValidationError(f"{operation}: query must be valid UTF-8") from error
    if type(top_k) is not int or not 1 <= top_k <= 100:
        raise MemoriaValidationError(f"{operation}: top_k must be an integer between 1 and 100")
    # The API drops a blank subject and resolves a blank branch to the active branch.
    for name, value in (("subject_id", subject_id), ("branch", branch)):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise MemoriaValidationError(f"{operation}: {name} must be a non-empty string")


def _validate_fulltext_search(
    query: str,
    extra_metadata_filter: dict[str, Any] | None,
    limit: int,
    *,
    subject_id: str | None,
    session_id: str | None,
    trust_tier: str | None,
    branch: str | None,
    memory_types: list[str] | None,
) -> list[str] | None:
    if type(limit) is not int or limit < 1 or limit > _FULLTEXT_SEARCH_MAX_LIMIT:
        raise MemoriaValidationError(
            f"fulltext_search: limit must be between 1 and {_FULLTEXT_SEARCH_MAX_LIMIT}"
        )
    if not isinstance(query, str):
        raise MemoriaValidationError("fulltext_search: query must be a string")
    try:
        query_bytes = len(query.encode("utf-8"))
    except UnicodeEncodeError as error:
        raise MemoriaValidationError(
            "fulltext_search: query must be valid UTF-8"
        ) from error
    if query_bytes > _FULLTEXT_QUERY_MAX_BYTES:
        raise MemoriaValidationError(
            f"fulltext_search: query must not exceed {_FULLTEXT_QUERY_MAX_BYTES} bytes"
        )
    # Python isalnum misses cased symbols such as ⓐ that Rust treats as alphabetic.
    # Leave ambiguous Unicode terms to the server, but non-ASCII whitespace
    # cannot turn an underscore-only separator into a searchable term.
    if ("_" not in query or all(c.isascii() or c.isspace() for c in query)) and not any(
        char.isalnum() or char.islower() or char.isupper() for char in query
    ):
        raise MemoriaValidationError(
            "fulltext_search: query must contain at least one Unicode letter or number"
        )
    for name, value in [
        ("subject_id", subject_id),
        ("session_id", session_id),
        ("trust_tier", trust_tier),
        ("branch", branch),
    ]:
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise MemoriaValidationError(
                f"fulltext_search: {name} must be a non-empty string when provided"
            )
    try:
        _validate_fulltext_metadata_filter(extra_metadata_filter)
    except MemoriaValidationError as error:
        raise MemoriaValidationError(f"fulltext_search: {error}") from error
    return _normalize_fulltext_memory_types(memory_types)


def _validate_correction_filters(
    subject_id: str | None,
    memory_types: list[str] | None,
    branch: str | None,
) -> None:
    _validate_write_branch(branch, operation="correct_by_query")
    # The server drops blank filters before picking a single memory to overwrite.
    # An explicit [] already means unrestricted types, just like omission.
    if isinstance(subject_id, str) and not subject_id.strip():
        raise MemoriaValidationError("correct_by_query: subject_id must not be blank")
    _checked_retrieval_types("correct_by_query", memory_types)


def _checked_retrieval_types(operation: str, memory_types: list[str] | None) -> list[str] | None:
    # Both lookup endpoints expect a JSON string array. Tuples also encode as arrays.
    if operation in ("retrieve", "search") and memory_types is not None:
        if not isinstance(memory_types, (list, tuple)) or any(
            not isinstance(value, str) for value in memory_types
        ):
            raise MemoriaValidationError(f"{operation}: memory_types must be an array of strings")
    # The API drops blank entries. A non-empty filter must not become unrestricted.
    if (
        isinstance(memory_types, (list, tuple))
        and memory_types
        and all(isinstance(value, str) and not value.strip() for value in memory_types)
    ):
        raise MemoriaValidationError(f"{operation}: memory_types must not be all blank")
    return memory_types


def _validate_purge_selectors(
    memory_ids: list[str] | None,
    topic: str | None,
    session_id: str | None,
    memory_types: list[str] | None,
    branch: str | None,
) -> None:
    # The API trims these selectors and resolves a blank branch to the active
    # one. Never let that redirect a purge to a different set of memories.
    for field, value in (("branch", branch), ("topic", topic), ("session_id", session_id)):
        if value is not None and (
            not isinstance(value, str) or not value or value != value.strip()
        ):
            raise MemoriaValidationError(
                f"purge: {field} must be a non-empty string without surrounding whitespace"
            )
    if memory_ids is None and topic is None and session_id is None:
        raise MemoriaValidationError(
            "purge: must specify at least one of memory_ids, topic, or session_id"
        )
    # The API ignores empty arrays. Keep the explicit [] in the request so a
    # purge with only an empty ID list retains its no-op semantics.
    if sum((bool(memory_ids), topic is not None, session_id is not None)) > 1:
        raise MemoriaValidationError(
            "purge: memory_ids, topic, and session_id are mutually exclusive"
        )
    if memory_types and session_id is None:
        raise MemoriaValidationError("purge: memory_types requires session_id")


def _validate_store_confidence(value: float | None) -> None:
    # Match the service's probability range before JSON encoding can fail on NaN or infinity.
    if value is not None and (
        isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1
    ):
        raise MemoriaValidationError(
            "store: initial_confidence must be a finite number between 0 and 1"
        )


def _replay_safe_store(idempotency_key: str | None, branch: str | None) -> bool | None:
    """Return ``True`` only when a keyed store may be replayed automatically.

    The idempotent receipt is scoped to the resolved branch. An omitted or
    blank branch resolves to the caller's active branch per request, which can
    change between attempts, so only an explicit non-blank branch makes the
    replay identity stable. ``None`` keeps the client's default write policy.
    """
    if idempotency_key is None or branch is None or not branch.strip():
        return None
    return True


class MemoriesResource:
    def __init__(self, client: _HttpTransport) -> None:
        self._client = client

    def store(
        self,
        content: str,
        *,
        memory_type: str = "semantic",
        session_id: str | None = None,
        subject_id: str | None = None,
        trust_tier: str | None = None,
        extra_metadata: dict[str, Any] | None = None,
        observed_at: str | None = None,
        initial_confidence: float | None = None,
        branch: str | None = None,
        idempotency_key: str | None = None,
    ) -> Memory:
        """Store one memory, optionally with retry-safe write identity.

        When ``idempotency_key`` is provided, the request uses the server's
        atomic idempotent-store endpoint. Reusing a key with a different
        payload is rejected by the server.

        The server scopes the receipt identity to the owner and the resolved
        branch. Ambiguous failures are therefore replayed automatically only
        when ``branch`` is an explicit, non-blank name: with an omitted or
        blank branch the server resolves the caller's *current* active branch
        on every attempt, so a checkout between attempts would create a
        second memory. Without an explicit branch a keyed store follows the
        normal (non-replaying) write policy.
        """
        _validate_store_confidence(initial_confidence)
        body = _strip_none(
            {
                "content": content,
                "memory_type": memory_type,
                "session_id": session_id,
                "subject_id": subject_id,
                "trust_tier": trust_tier,
                "extra_metadata": extra_metadata,
                "observed_at": observed_at,
                "initial_confidence": initial_confidence,
                "branch": branch,
                "idempotency_key": idempotency_key,
            }
        )
        path = "/v1/memories/idempotent" if idempotency_key is not None else "/v1/memories"
        data = self._client._request(
            "POST", path, json=body, idempotent=_replay_safe_store(idempotency_key, branch)
        )
        return Memory.from_dict(data)

    def store_batch(
        self,
        items: list[dict[str, Any]],
        *,
        branch: str | None = None,
        subject_id: str | None = None,
    ) -> list[Memory]:
        expected_count = _validate_batch_write(items, branch)
        # Server field name is "memories", not "items"
        body: dict[str, Any] = {"memories": items}
        if branch is not None:
            body["branch"] = branch
        if subject_id is not None:
            body["subject_id"] = subject_id
        data = self._client._request("POST", "/v1/memories/batch", json=body)
        return _parse_memory_list(data, expected_count)

    def retrieve(
        self,
        query: str,
        *,
        top_k: int = 5,
        session_id: str | None = None,
        session_scope: str | None = None,
        subject_id: str | None = None,
        memory_types: list[str] | None = None,
        explain: bool | str = False,
        branch: str | None = None,
    ) -> RetrieveResult:
        if session_scope is not None and session_id is None:
            raise MemoriaValidationError("retrieve: session_scope requires session_id")
        _validate_retrieval_options("retrieve", query, top_k, subject_id, branch)
        body = _strip_none(
            {
                "query": query,
                "top_k": top_k,
                "session_id": session_id,
                "session_scope": session_scope,
                "subject_id": subject_id,
                "memory_types": _checked_retrieval_types("retrieve", memory_types),
                "explain": explain if explain is not False else None,
                "branch": branch,
            }
        )
        data = self._client._request("POST", "/v1/memories/retrieve", json=body)
        return RetrieveResult.from_dict(data)

    def search(
        self,
        query: str,
        *,
        top_k: int = 10,
        session_id: str | None = None,
        session_scope: str | None = None,
        subject_id: str | None = None,
        memory_types: list[str] | None = None,
        explain: bool | str = False,
        branch: str | None = None,
    ) -> RetrieveResult:
        if session_scope is not None and session_id is None:
            raise MemoriaValidationError("search: session_scope requires session_id")
        _validate_retrieval_options("search", query, top_k, subject_id, branch)
        body = _strip_none(
            {
                "query": query,
                "top_k": top_k,
                "session_id": session_id,
                "session_scope": session_scope,
                "subject_id": subject_id,
                "memory_types": _checked_retrieval_types("search", memory_types),
                "explain": explain if explain is not False else None,
                "branch": branch,
            }
        )
        data = self._client._request("POST", "/v1/memories/search", json=body)
        return RetrieveResult.from_dict(data)

    def fulltext_search(
        self,
        query: str,
        *,
        extra_metadata_filter: dict[str, Any] | None = None,
        subject_id: str | None = None,
        memory_types: list[str] | None = None,
        session_id: str | None = None,
        trust_tier: str | None = None,
        branch: str | None = None,
        limit: int = _FULLTEXT_SEARCH_DEFAULT_LIMIT,
    ) -> RetrieveResult:
        """Run pure full-text search with exact structured pre-filters.

        ``session_id`` matches only that session; unlike retrieve/search session
        scoping, unscoped memories are not included. Metadata equality preserves
        JSON type families: number ``2`` may equal ``2.0`` but not string ``"2"``.
        """
        memory_types = _validate_fulltext_search(
            query,
            extra_metadata_filter,
            limit,
            subject_id=subject_id,
            session_id=session_id,
            trust_tier=trust_tier,
            branch=branch,
            memory_types=memory_types,
        )
        body = _strip_none(
            {
                "query": query,
                "extra_metadata_filter": extra_metadata_filter,
                "subject_id": subject_id,
                "memory_types": memory_types,
                "session_id": session_id,
                "trust_tier": trust_tier,
                "branch": branch,
                "limit": limit,
            }
        )
        data = self._client._request(
            "POST", "/v1/memories/fulltext-search", json=body, idempotent=True
        )
        return RetrieveResult.from_dict(data)

    def list(
        self,
        *,
        limit: int = 100,
        cursor: str | None = None,
        memory_type: str | None = None,
        session_id: str | None = None,
        subject_id: str | None = None,
        trust_tier: str | None = None,
        branch: str | None = None,
    ) -> MemoryPage:
        params = _list_params(
            limit,
            cursor,
            memory_type=memory_type,
            session_id=session_id,
            subject_id=subject_id,
            trust_tier=trust_tier,
            branch=branch,
        )
        data = self._client._request(
            "GET", "/v1/memories", params=params, reject_empty_json=True
        )
        return _parse_memory_page(data, cursor)

    def query(
        self,
        *,
        extra_metadata_filter: dict[str, Any] | None = None,
        subject_id: str | None = None,
        memory_types: builtins.list[str] | None = None,
        session_id: str | None = None,
        trust_tier: str | None = None,
        branch: str | None = None,
        limit: int = 100,
        cursor: str | None = None,
    ) -> MemoryPage:
        """Run an exact structured query without vector or keyword retrieval."""
        memory_types, subject_id, session_id, trust_tier, branch = _validate_structured_query(
            extra_metadata_filter=extra_metadata_filter,
            subject_id=subject_id,
            memory_types=memory_types,
            session_id=session_id,
            trust_tier=trust_tier,
            branch=branch,
            limit=limit,
        )
        _validate_memory_cursor(cursor, "query")
        body = _strip_none(
            {
                "extra_metadata_filter": extra_metadata_filter,
                "subject_id": subject_id,
                "memory_types": memory_types,
                "session_id": session_id,
                "trust_tier": trust_tier,
                "branch": branch,
                "limit": limit,
                "cursor": cursor,
            }
        )
        data = self._client._request(
            "POST", "/v1/memories/query", json=body, idempotent=True, reject_empty_json=True
        )
        return _parse_memory_page(data, cursor)

    def correct(
        self,
        id: str,
        *,
        new_content: str,
        reason: str | None = None,
        branch: str | None = None,
    ) -> Memory:
        _validate_write_branch(branch)
        body = _strip_none({"new_content": new_content, "reason": reason, "branch": branch})
        # PUT, but not idempotent: the server mints a replacement record and
        # supersedes the original, so a replay 404s or creates a second one.
        data = self._client._request(
            "PUT", _memory_path(id, "/correct"), json=body, idempotent=False
        )
        return Memory.from_dict(data)

    def correct_by_query(
        self,
        query: str,
        *,
        new_content: str,
        reason: str | None = None,
        session_id: str | None = None,
        session_scope: str | None = None,
        subject_id: str | None = None,
        memory_types: builtins.list[str] | None = None,
        branch: str | None = None,
    ) -> Memory:
        if session_scope is not None and session_id is None:
            raise MemoriaValidationError("correct_by_query: session_scope requires session_id")
        _validate_correction_filters(subject_id, memory_types, branch)
        body = _strip_none(
            {
                "query": query,
                "new_content": new_content,
                "reason": reason,
                "session_id": session_id,
                "session_scope": session_scope,
                "subject_id": subject_id,
                "memory_types": memory_types,
                "branch": branch,
            }
        )
        data = self._client._request("POST", "/v1/memories/correct", json=body)
        return Memory.from_dict(data)

    def delete(
        self,
        id: str,
        *,
        reason: str | None = None,
        branch: str | None = None,
    ) -> None:
        # A retry may follow an active-branch change or delete a restored memory.
        # Only pre-send failures are safe to retry without explicit opt-in.
        _validate_write_branch(branch)
        params = _strip_none({"reason": reason, "branch": branch})
        self._client._request("DELETE", _memory_path(id), params=params, idempotent=False)

    def purge(
        self,
        *,
        memory_ids: builtins.list[str] | None = None,
        topic: str | None = None,
        session_id: str | None = None,
        memory_types: builtins.list[str] | None = None,
        reason: str | None = None,
        branch: str | None = None,
    ) -> PurgeResult:
        """Purge an exact scope. Omit branch to use the active branch."""
        _validate_purge_selectors(memory_ids, topic, session_id, memory_types, branch)
        body = _strip_none(
            {
                "memory_ids": memory_ids,
                "topic": topic,
                "session_id": session_id,
                "memory_types": memory_types,
                "reason": reason,
                "branch": branch,
            }
        )
        data = self._client._request("POST", "/v1/memories/purge", json=body)
        return PurgeResult.from_dict(data)

    def feedback(
        self,
        id: str,
        *,
        signal: str,
        context: str | None = None,
    ) -> None:
        body = _strip_none({"signal": signal, "context": context})
        data = self._client._request("POST", _memory_path(id, "/feedback"), json=body)
        _validate_feedback_receipt(data, id, signal)


class AsyncMemoriesResource:
    def __init__(self, client: _HttpTransport) -> None:
        self._client = client

    async def store(
        self,
        content: str,
        *,
        memory_type: str = "semantic",
        session_id: str | None = None,
        subject_id: str | None = None,
        trust_tier: str | None = None,
        extra_metadata: dict[str, Any] | None = None,
        observed_at: str | None = None,
        initial_confidence: float | None = None,
        branch: str | None = None,
        idempotency_key: str | None = None,
    ) -> Memory:
        """Store one memory, optionally with retry-safe write identity.

        See :meth:`MemoriesResource.store` for the retry and replay contract;
        automatic replay requires both ``idempotency_key`` and an explicit,
        non-blank ``branch``.
        """
        _validate_store_confidence(initial_confidence)
        body = _strip_none(
            {
                "content": content,
                "memory_type": memory_type,
                "session_id": session_id,
                "subject_id": subject_id,
                "trust_tier": trust_tier,
                "extra_metadata": extra_metadata,
                "observed_at": observed_at,
                "initial_confidence": initial_confidence,
                "branch": branch,
                "idempotency_key": idempotency_key,
            }
        )
        path = "/v1/memories/idempotent" if idempotency_key is not None else "/v1/memories"
        data = await self._client._arequest(
            "POST", path, json=body, idempotent=_replay_safe_store(idempotency_key, branch)
        )
        return Memory.from_dict(data)

    async def store_batch(
        self,
        items: list[dict[str, Any]],
        *,
        branch: str | None = None,
        subject_id: str | None = None,
    ) -> list[Memory]:
        expected_count = _validate_batch_write(items, branch)
        # Server field name is "memories", not "items"
        body: dict[str, Any] = {"memories": items}
        if branch is not None:
            body["branch"] = branch
        if subject_id is not None:
            body["subject_id"] = subject_id
        data = await self._client._arequest("POST", "/v1/memories/batch", json=body)
        return _parse_memory_list(data, expected_count)

    async def retrieve(
        self,
        query: str,
        *,
        top_k: int = 5,
        session_id: str | None = None,
        session_scope: str | None = None,
        subject_id: str | None = None,
        memory_types: list[str] | None = None,
        explain: bool | str = False,
        branch: str | None = None,
    ) -> RetrieveResult:
        if session_scope is not None and session_id is None:
            raise MemoriaValidationError("retrieve: session_scope requires session_id")
        _validate_retrieval_options("retrieve", query, top_k, subject_id, branch)
        body = _strip_none(
            {
                "query": query,
                "top_k": top_k,
                "session_id": session_id,
                "session_scope": session_scope,
                "subject_id": subject_id,
                "memory_types": _checked_retrieval_types("retrieve", memory_types),
                "explain": explain if explain is not False else None,
                "branch": branch,
            }
        )
        data = await self._client._arequest("POST", "/v1/memories/retrieve", json=body)
        return RetrieveResult.from_dict(data)

    async def search(
        self,
        query: str,
        *,
        top_k: int = 10,
        session_id: str | None = None,
        session_scope: str | None = None,
        subject_id: str | None = None,
        memory_types: list[str] | None = None,
        explain: bool | str = False,
        branch: str | None = None,
    ) -> RetrieveResult:
        if session_scope is not None and session_id is None:
            raise MemoriaValidationError("search: session_scope requires session_id")
        _validate_retrieval_options("search", query, top_k, subject_id, branch)
        body = _strip_none(
            {
                "query": query,
                "top_k": top_k,
                "session_id": session_id,
                "session_scope": session_scope,
                "subject_id": subject_id,
                "memory_types": _checked_retrieval_types("search", memory_types),
                "explain": explain if explain is not False else None,
                "branch": branch,
            }
        )
        data = await self._client._arequest("POST", "/v1/memories/search", json=body)
        return RetrieveResult.from_dict(data)

    async def fulltext_search(
        self,
        query: str,
        *,
        extra_metadata_filter: dict[str, Any] | None = None,
        subject_id: str | None = None,
        memory_types: list[str] | None = None,
        session_id: str | None = None,
        trust_tier: str | None = None,
        branch: str | None = None,
        limit: int = _FULLTEXT_SEARCH_DEFAULT_LIMIT,
    ) -> RetrieveResult:
        """Run pure full-text search with exact structured pre-filters.

        ``session_id`` matches only that session; unlike retrieve/search session
        scoping, unscoped memories are not included. Metadata equality preserves
        JSON type families: number ``2`` may equal ``2.0`` but not string ``"2"``.
        """
        memory_types = _validate_fulltext_search(
            query,
            extra_metadata_filter,
            limit,
            subject_id=subject_id,
            session_id=session_id,
            trust_tier=trust_tier,
            branch=branch,
            memory_types=memory_types,
        )
        body = _strip_none(
            {
                "query": query,
                "extra_metadata_filter": extra_metadata_filter,
                "subject_id": subject_id,
                "memory_types": memory_types,
                "session_id": session_id,
                "trust_tier": trust_tier,
                "branch": branch,
                "limit": limit,
            }
        )
        data = await self._client._arequest(
            "POST", "/v1/memories/fulltext-search", json=body, idempotent=True
        )
        return RetrieveResult.from_dict(data)

    async def list(
        self,
        *,
        limit: int = 100,
        cursor: str | None = None,
        memory_type: str | None = None,
        session_id: str | None = None,
        subject_id: str | None = None,
        trust_tier: str | None = None,
        branch: str | None = None,
    ) -> MemoryPage:
        params = _list_params(
            limit,
            cursor,
            memory_type=memory_type,
            session_id=session_id,
            subject_id=subject_id,
            trust_tier=trust_tier,
            branch=branch,
        )
        data = await self._client._arequest(
            "GET", "/v1/memories", params=params, reject_empty_json=True
        )
        return _parse_memory_page(data, cursor)

    async def query(
        self,
        *,
        extra_metadata_filter: dict[str, Any] | None = None,
        subject_id: str | None = None,
        memory_types: builtins.list[str] | None = None,
        session_id: str | None = None,
        trust_tier: str | None = None,
        branch: str | None = None,
        limit: int = 100,
        cursor: str | None = None,
    ) -> MemoryPage:
        """Run an exact structured query without vector or keyword retrieval."""
        memory_types, subject_id, session_id, trust_tier, branch = _validate_structured_query(
            extra_metadata_filter=extra_metadata_filter,
            subject_id=subject_id,
            memory_types=memory_types,
            session_id=session_id,
            trust_tier=trust_tier,
            branch=branch,
            limit=limit,
        )
        _validate_memory_cursor(cursor, "query")
        body = _strip_none(
            {
                "extra_metadata_filter": extra_metadata_filter,
                "subject_id": subject_id,
                "memory_types": memory_types,
                "session_id": session_id,
                "trust_tier": trust_tier,
                "branch": branch,
                "limit": limit,
                "cursor": cursor,
            }
        )
        data = await self._client._arequest(
            "POST", "/v1/memories/query", json=body, idempotent=True, reject_empty_json=True
        )
        return _parse_memory_page(data, cursor)

    async def correct(
        self,
        id: str,
        *,
        new_content: str,
        reason: str | None = None,
        branch: str | None = None,
    ) -> Memory:
        _validate_write_branch(branch)
        body = _strip_none({"new_content": new_content, "reason": reason, "branch": branch})
        # PUT, but not idempotent — see the sync path.
        data = await self._client._arequest(
            "PUT", _memory_path(id, "/correct"), json=body, idempotent=False
        )
        return Memory.from_dict(data)

    async def correct_by_query(
        self,
        query: str,
        *,
        new_content: str,
        reason: str | None = None,
        session_id: str | None = None,
        session_scope: str | None = None,
        subject_id: str | None = None,
        memory_types: builtins.list[str] | None = None,
        branch: str | None = None,
    ) -> Memory:
        if session_scope is not None and session_id is None:
            raise MemoriaValidationError("correct_by_query: session_scope requires session_id")
        _validate_correction_filters(subject_id, memory_types, branch)
        body = _strip_none(
            {
                "query": query,
                "new_content": new_content,
                "reason": reason,
                "session_id": session_id,
                "session_scope": session_scope,
                "subject_id": subject_id,
                "memory_types": memory_types,
                "branch": branch,
            }
        )
        data = await self._client._arequest("POST", "/v1/memories/correct", json=body)
        return Memory.from_dict(data)

    async def delete(
        self,
        id: str,
        *,
        reason: str | None = None,
        branch: str | None = None,
    ) -> None:
        # A retry may follow an active-branch change or delete a restored memory.
        # Only pre-send failures are safe to retry without explicit opt-in.
        _validate_write_branch(branch)
        params = _strip_none({"reason": reason, "branch": branch})
        await self._client._arequest(
            "DELETE", _memory_path(id), params=params, idempotent=False
        )

    async def purge(
        self,
        *,
        memory_ids: builtins.list[str] | None = None,
        topic: str | None = None,
        session_id: str | None = None,
        memory_types: builtins.list[str] | None = None,
        reason: str | None = None,
        branch: str | None = None,
    ) -> PurgeResult:
        """Purge an exact scope. Omit branch to use the active branch."""
        _validate_purge_selectors(memory_ids, topic, session_id, memory_types, branch)
        body = _strip_none(
            {
                "memory_ids": memory_ids,
                "topic": topic,
                "session_id": session_id,
                "memory_types": memory_types,
                "reason": reason,
                "branch": branch,
            }
        )
        data = await self._client._arequest("POST", "/v1/memories/purge", json=body)
        return PurgeResult.from_dict(data)

    async def feedback(
        self,
        id: str,
        *,
        signal: str,
        context: str | None = None,
    ) -> None:
        body = _strip_none({"signal": signal, "context": context})
        data = await self._client._arequest("POST", _memory_path(id, "/feedback"), json=body)
        _validate_feedback_receipt(data, id, signal)
