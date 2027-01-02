"""Memoria SDK response dataclasses.

All models are plain dataclasses — no Pydantic, no extra dependencies.
Each model exposes a ``from_dict`` classmethod that silently ignores unknown fields
so the SDK remains forward-compatible with future API additions.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from .exceptions import MemoriaResponseError


def _require_object(d: Any, what: str) -> dict[str, Any]:
    """Return ``d`` if it is a JSON object, else raise ``MemoriaResponseError``.

    A 2xx response with an empty body (204, zero-length 200, JSON ``null``) reaches
    the parsers as ``None``. Endpoints that promise a JSON object treat that as a
    protocol violation rather than leaking ``AttributeError`` from ``d.get``.
    """
    if not isinstance(d, dict):
        raise MemoriaResponseError(
            f"Invalid {what} response: expected a JSON object, got "
            + ("an empty body" if d is None else type(d).__name__)
        )
    return d


def _require_memory_result(d: Any, what: str) -> dict[str, Any]:
    """Reject explicit failures even when the response includes a record or ID."""
    data = _require_object(d, what)
    if data.get("error") or data.get("success") is False or data.get("ok") is False:
        raise MemoriaResponseError(f"Invalid {what} response: server reported a failure")
    return data


def _parse_dt(value: object) -> datetime | None:
    """Parse an ISO-8601 / RFC-3339 string to a timezone-aware datetime, or return None."""
    if not isinstance(value, str) or not value:
        return None
    try:
        # Python 3.10 accepts only 3 or 6 fractional digits, while the API's
        # RFC 3339 timestamps can contain nanoseconds. Match datetime's newer
        # behavior: retain microseconds and truncate any finer precision.
        normalized = re.sub(
            r"^([0-9]{4}-[0-9]{2}-[0-9]{2}[Tt ][0-9]{2}:[0-9]{2}:[0-9]{2}\.)([0-9]+)",
            lambda match: match[1] + match[2][:6].ljust(6, "0"),
            value,
        )
        # RFC 3339 permits lower-case t and z as well as T and Z.
        if normalized.endswith(("Z", "z")):
            normalized = normalized[:-1] + "+00:00"
        # fromisoformat silently carries invalid offset minutes into hours.
        if re.search(r"[+-][0-9]{2}:?[6-9][0-9]\Z", normalized):
            return None
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


@dataclass
class Memory:
    """A single memory record returned by store / retrieve / search / list."""

    memory_id: str
    content: str
    memory_type: str          # semantic|profile|procedural|working|tool_result|episodic
    trust_tier: str           # T1|T2|T3|T4
    initial_confidence: float
    is_active: bool
    user_id: str
    author_id: str | None = None          # group mode only; None in personal mode
    session_id: str | None = None
    observed_at: datetime | None = None
    created_at: datetime | None = None
    retrieval_score: float | None = None  # populated by retrieve/search, None from list
    # New response fields are appended so existing positional construction keeps
    # the public dataclass field order released by earlier SDK versions.
    subject_id: str | None = None
    extra_metadata: dict[str, Any] | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Memory:
        d = _require_memory_result(d, "memory")
        is_active = d.get("is_active", True)
        if not isinstance(is_active, bool):
            raise MemoriaResponseError("Invalid memory response: is_active must be a boolean")
        memory_id = d.get("memory_id")
        if not isinstance(memory_id, str) or not memory_id.strip():
            raise MemoriaResponseError("Invalid memory response: expected a non-empty memory_id")
        content = d.get("content")
        if not isinstance(content, str):
            raise MemoriaResponseError("Invalid memory response: expected string content")
        memory_type = d.get("memory_type", "semantic")
        trust_tier = d.get("trust_tier", "T3")
        for name, label in (("memory_type", memory_type), ("trust_tier", trust_tier)):
            if not isinstance(label, str) or not label.strip():
                raise MemoriaResponseError(
                    f"Invalid memory response: {name} must be non-empty text"
                )
        if not isinstance(d.get("user_id", ""), str):
            raise MemoriaResponseError("Invalid memory response: user_id must be a string")
        for id_field in ("author_id", "subject_id", "session_id"):
            value = d.get(id_field)
            if value is not None and not isinstance(value, str):
                raise MemoriaResponseError(
                    f"Invalid memory response: {id_field} must be a string or null"
                )
        raw_confidence = d.get("initial_confidence", 0.65)
        error = "Invalid memory response: initial_confidence must be a finite number from 0 to 1"
        if isinstance(raw_confidence, bool):
            raise MemoriaResponseError(error)
        try:
            # Legacy text can round to 1.0 or -0.0 before a float range check.
            if isinstance(raw_confidence, str):
                exact = Decimal(raw_confidence)
                if not exact.is_finite() or not 0 <= exact <= 1:
                    raise MemoriaResponseError(error)
            confidence = float(raw_confidence)
        except (TypeError, ValueError, OverflowError, InvalidOperation) as exc:
            raise MemoriaResponseError(error) from exc
        if not 0 <= confidence <= 1:
            raise MemoriaResponseError(error)
        metadata = d.get("extra_metadata")
        if metadata is not None:
            _require_object(metadata, "memory extra_metadata")
        score = d.get("retrieval_score")
        if score is not None:
            score_error = "Invalid memory response: retrieval_score must be a finite number or null"
            if isinstance(score, bool) or not isinstance(score, (int, float)):
                raise MemoriaResponseError(score_error)
            try:
                score = float(score)
            except OverflowError as exc:
                raise MemoriaResponseError(score_error) from exc
            if not math.isfinite(score):
                raise MemoriaResponseError(score_error)
        return cls(
            memory_id=memory_id,
            content=content,
            memory_type=memory_type,
            trust_tier=trust_tier,
            initial_confidence=confidence,
            is_active=is_active,
            user_id=d.get("user_id", ""),
            author_id=d.get("author_id"),
            subject_id=d.get("subject_id"),
            session_id=d.get("session_id"),
            observed_at=_parse_dt(d.get("observed_at")),
            created_at=_parse_dt(d.get("created_at")),
            retrieval_score=score,
            extra_metadata=metadata,
        )


def _check_read_result(data: dict[str, Any]) -> None:
    # An error envelope may include an empty array or partial results. Neither
    # confirms that the read succeeded or that pagination is complete.
    if data.get("error") or data.get("success") is False or data.get("ok") is False:
        raise MemoriaResponseError("Invalid memory read response: server reported a failure")


@dataclass
class MemoryPage:
    """Paginated list of memories."""

    items: list[Memory]
    next_cursor: str | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> MemoryPage:
        # Missing or non-array items must not look like the end of pagination.
        if not isinstance(d, dict) or not isinstance(d.get("items"), list):
            raise MemoriaResponseError(
                "Invalid memory page: expected an object with an items array"
            )
        _check_read_result(d)
        next_cursor = d.get("next_cursor")
        if next_cursor is not None and (
            not isinstance(next_cursor, str)
            or re.fullmatch(r"[0-9a-fA-F]{32}", next_cursor) is None
        ):
            raise MemoriaResponseError(
                "Invalid memory page: next_cursor must be a 32-character hexadecimal ID or null"
            )
        items = [Memory.from_dict(m) for m in d["items"]]
        return cls(items=items, next_cursor=next_cursor)


@dataclass
class RetrieveResult:
    """Result of retrieve / search, optionally including explain metadata."""

    items: list[Memory]
    explain: dict[str, Any] | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any] | list[dict[str, Any]]) -> RetrieveResult:
        # REST returns either a plain array or {"results": [...], "explain": {...}}
        if isinstance(d, list):
            return cls(items=[Memory.from_dict(m) for m in d])
        d = _require_object(d, "retrieve")
        if "results" in d:
            results = d["results"]
        elif "items" in d:
            results = d["items"]
        else:
            results = None
        if not isinstance(results, list):
            raise MemoriaResponseError(
                "Invalid retrieve response: expected a results or items array"
            )
        _check_read_result(d)
        explain = d.get("explain")
        if explain is not None and not isinstance(explain, dict):
            raise MemoriaResponseError(
                "Invalid retrieve response: explain must be an object or null"
            )
        return cls(
            items=[Memory.from_dict(m) for m in results],
            explain=explain,
        )


@dataclass
class PurgeResult:
    """Result of a bulk purge operation."""

    purged: int
    snapshot_name: str | None = None
    warning: str | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PurgeResult:
        d = _require_memory_result(d, "purge")
        count = d.get("purged")
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            raise MemoriaResponseError("purged must be a non-negative integer")
        for name in ("snapshot_name", "warning"):
            value = d.get(name)
            if value is not None and not isinstance(value, str):
                raise MemoriaResponseError(
                    f"Invalid purge response: {name} must be a string or null"
                )
        return cls(
            purged=count,
            snapshot_name=d.get("snapshot_name"),
            warning=d.get("warning"),
        )


@dataclass
class Snapshot:
    """A named snapshot of memory state."""

    name: str
    created_at: datetime | None = None
    description: str | None = None

    memory_count: int | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Snapshot:
        d = _require_object(d, "snapshot")
        name = d.get("name")
        if not isinstance(name, str) or not name.strip():
            raise MemoriaResponseError("Invalid snapshot response: expected a non-blank name")
        count = d.get("memory_count")
        if count is not None and (
            isinstance(count, bool) or not isinstance(count, int) or not 0 <= count < 2**63
        ):
            raise MemoriaResponseError("snapshot memory_count must be a non-negative i64 or null")
        description = d.get("description")
        if description is not None and not isinstance(description, str):
            raise MemoriaResponseError("snapshot description must be a string or null")
        return cls(
            name=name,
            created_at=_parse_dt(d.get("created_at")),
            description=description,
            memory_count=count,
        )


@dataclass
class Branch:
    """A named memory branch."""

    name: str
    active: bool = False
    created_at: datetime | None = None  # main branch may lack this field

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Branch:
        d = _require_object(d, "branch")
        name = d.get("name")
        # Legacy servers could persist an empty display name. Listing must
        # preserve it without rejecting the other records; write paths still
        # validate their requested names before making a request.
        if not isinstance(name, str):
            raise MemoriaResponseError("Invalid branch response: name must be a string")
        active = d.get("active", False)
        if not isinstance(active, bool):
            raise MemoriaResponseError("Invalid branch response: active must be a boolean")
        return cls(
            name=name,
            active=active,
            created_at=_parse_dt(d.get("created_at")),
        )


def _parse_apply_ids(data: dict[str, Any], field_name: str) -> list[str]:
    """Parse a branch apply receipt without coercing malformed JSON to IDs."""
    value = data.get(field_name)
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise MemoriaResponseError(
            f"Invalid branch apply response: {field_name} must be an array of strings"
        )
    return value.copy()


@dataclass
class ApplyResult:
    """Result of branches.apply — which entries were applied vs skipped."""

    applied_adds: list[str] = field(default_factory=list)
    applied_updates: list[str] = field(default_factory=list)
    applied_removes: list[str] = field(default_factory=list)
    applied_conflicts: list[str] = field(default_factory=list)
    skipped_adds: list[str] = field(default_factory=list)
    skipped_updates: list[str] = field(default_factory=list)
    skipped_removes: list[str] = field(default_factory=list)
    skipped_conflicts: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ApplyResult:
        d = _require_memory_result(d, "branch apply")
        return cls(
            applied_adds=_parse_apply_ids(d, "applied_adds"),
            applied_updates=_parse_apply_ids(d, "applied_updates"),
            applied_removes=_parse_apply_ids(d, "applied_removes"),
            applied_conflicts=_parse_apply_ids(d, "applied_conflicts"),
            skipped_adds=_parse_apply_ids(d, "skipped_adds"),
            skipped_updates=_parse_apply_ids(d, "skipped_updates"),
            skipped_removes=_parse_apply_ids(d, "skipped_removes"),
            skipped_conflicts=_parse_apply_ids(d, "skipped_conflicts"),
        )


@dataclass
class Profile:
    """User memory profile summary."""

    user_id: str
    profile: str          # concatenated text of all profile-type memories
    stats: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Profile:
        d = _require_object(d, "profile")
        # A valid-looking profile cannot override an explicit failure receipt.
        if d.get("success") is False or d.get("ok") is False or d.get("error"):
            raise MemoriaResponseError("Invalid profile response: server reported failure")
        user_id = d.get("user_id")
        profile = d.get("profile")
        stats = d.get("stats", {})
        if not isinstance(user_id, str) or not user_id:
            raise MemoriaResponseError("Invalid profile response: expected a non-empty user_id")
        if not isinstance(profile, str):
            raise MemoriaResponseError("Invalid profile response: expected profile text")
        if not isinstance(stats, dict):
            raise MemoriaResponseError("Invalid profile response: expected a stats object")
        return cls(user_id=user_id, profile=profile, stats=stats)


@dataclass
class GovernanceResult:
    """Unified result for governance.run / consolidate / reflect.

    Check ``.skipped`` first; if True the operation was on cooldown.
    When ``skipped=False`` the relevant fields below are populated
    depending on which method was called.
    """

    skipped: bool = False
    cooldown_remaining_s: int | None = None

    # governance.run
    quarantined: int = 0
    cleaned_stale: int = 0
    orphan_graph_cleaned: int = 0

    # governance.consolidate
    status: str | None = None
    conflicts_detected: int = 0
    orphaned_scenes: int = 0
    promoted: int = 0
    demoted: int = 0
    warnings: list[str] = field(default_factory=list)
    decision_count: int = 0

    # governance.reflect (with LLM)
    scenes_created: int = 0
    candidates_found: int = 0
    # governance.reflect mode="candidates" or no LLM
    candidates: list[Any] = field(default_factory=list)

    @staticmethod
    def _count(data: dict[str, Any], field_name: str) -> int:
        value = data.get(field_name, 0)
        if type(value) is not int or value < 0:
            raise MemoriaResponseError(
                f"Invalid governance response: {field_name} must be a non-negative integer"
            )
        return value

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> GovernanceResult:
        d = _require_object(d, "governance")
        skipped = d.get("skipped", False)
        if not isinstance(skipped, bool):
            raise MemoriaResponseError("Invalid governance response: skipped must be a boolean")
        remaining = d.get("cooldown_remaining_s")
        if (skipped or remaining is not None) and (type(remaining) is not int or remaining < 0):
            raise MemoriaResponseError(
                "Invalid governance response: cooldown_remaining_s must be a non-negative integer"
            )
        status = d.get("status")
        if status is not None and (not isinstance(status, str) or not status.strip()):
            raise MemoriaResponseError(
                "Invalid governance response: status must be non-blank text or null"
            )
        warnings = d.get("warnings", [])
        if not isinstance(warnings, list) or not all(isinstance(w, str) for w in warnings):
            raise MemoriaResponseError(
                "Invalid governance response: warnings must be an array of strings"
            )
        candidates = d.get("candidates", [])
        if not isinstance(candidates, list):
            raise MemoriaResponseError(
                "Invalid governance response: candidates must be an array"
            )
        return cls(
            skipped=skipped,
            cooldown_remaining_s=remaining,
            quarantined=cls._count(d, "quarantined"),
            cleaned_stale=cls._count(d, "cleaned_stale"),
            orphan_graph_cleaned=cls._count(d, "orphan_graph_cleaned"),
            status=status,
            conflicts_detected=cls._count(d, "conflicts_detected"),
            orphaned_scenes=cls._count(d, "orphaned_scenes"),
            promoted=cls._count(d, "promoted"),
            demoted=cls._count(d, "demoted"),
            warnings=list(warnings),
            decision_count=cls._count(d, "decision_count"),
            scenes_created=cls._count(d, "scenes_created"),
            candidates_found=cls._count(d, "candidates_found"),
            candidates=list(candidates),
        )


@dataclass
class ObserveResult:
    """Result of an observe() call."""

    memories: list[dict[str, Any]] = field(default_factory=list)
    warning: str | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ObserveResult:
        d = _require_memory_result(d, "observe")
        memories = d.get("memories")
        if memories is None:  # an explicit null means no memories
            memories = []
        elif not isinstance(memories, list):
            raise MemoriaResponseError(
                "Invalid observe response: memories must be an array, "
                f"got {type(memories).__name__}"
            )
        for memory in memories:
            _require_memory_result(memory, "observe")
        warning = d.get("warning")
        if warning is not None and not isinstance(warning, str):
            raise MemoriaResponseError("Invalid observe response: warning must be a string or null")
        return cls(memories=list(memories), warning=warning)
