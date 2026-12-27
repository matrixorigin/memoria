"""Validate memory IDs in branch apply selections and receipts."""

import json

import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaResponseError, MemoriaValidationError
from memoria.models import ApplyResult

_FIELDS = (
    "applied_adds",
    "applied_updates",
    "applied_removes",
    "applied_conflicts",
    "skipped_adds",
    "skipped_updates",
    "skipped_removes",
    "skipped_conflicts",
)


@pytest.mark.parametrize("field_name", _FIELDS)
@pytest.mark.parametrize(
    "invalid",
    ["memory-123", {"memory-123": True}, [123], [None], None, True, 12],
)
def test_apply_receipt_rejects_malformed_id_arrays(field_name: str, invalid: object) -> None:
    receipt = {name: [] for name in _FIELDS}
    receipt[field_name] = invalid
    with pytest.raises(MemoriaResponseError, match=field_name):
        ApplyResult.from_dict(receipt)


@pytest.mark.parametrize("field_name", _FIELDS)
def test_apply_receipt_preserves_id_arrays_without_aliasing(field_name: str) -> None:
    values = ["memory-1", "memory-2"]
    receipt = {name: [] for name in _FIELDS}
    receipt[field_name] = values
    result = ApplyResult.from_dict(receipt)
    assert getattr(result, field_name) == values
    assert getattr(result, field_name) is not values


@pytest.mark.parametrize("field_name", _FIELDS)
def test_apply_receipt_requires_every_result_array(field_name: str) -> None:
    receipt = {name: [] for name in _FIELDS}
    del receipt[field_name]
    with pytest.raises(MemoriaResponseError, match=field_name):
        ApplyResult.from_dict(receipt)


def test_apply_receipt_accepts_complete_empty_result() -> None:
    receipt = {name: [] for name in _FIELDS}
    result = ApplyResult.from_dict(receipt)
    assert all(getattr(result, field_name) == [] for field_name in _FIELDS)


def test_sync_apply_rejects_incomplete_success_receipt(
    sync_client: MemoriaClient, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(method="POST", json={"applied_adds": ["memory-1"]})
    with pytest.raises(MemoriaResponseError, match="applied_updates"):
        sync_client.branches.apply("feature", adds=["memory-1"])


async def test_async_apply_rejects_incomplete_success_receipt(
    async_client: AsyncMemoriaClient, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(method="POST", json={"applied_adds": ["memory-1"]})
    with pytest.raises(MemoriaResponseError, match="applied_updates"):
        await async_client.branches.apply("feature", adds=["memory-1"])


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    "field, entries",
    [
        ("adds", ["m1", ""]),
        ("removes", [""]),
        ("removes", "m2"),
        ("adds", ["m1", None]),
        ("accept_branch_conflicts", [""]),
        ("updates", [{"old_id": "", "new_id": "m2"}]),
        ("updates", [{"old_id": "m2", "new_id": ""}]),
        ("updates", [{"old_id": "m2"}]),
        ("updates", [None]),
    ],
)
async def test_apply_rejects_empty_ids_before_any_partial_write(
    sync_client, async_client, httpx_mock, use_async, field, entries
):
    selection = {"adds": ["m1"], field: entries}
    receipt = {name: [] for name in _FIELDS}
    receipt["applied_adds"] = ["m1"]
    httpx_mock.add_response(json=receipt, is_optional=True)
    with pytest.raises(MemoriaValidationError, match=field):
        if use_async:
            await async_client.branches.apply("feature", **selection)
        else:
            sync_client.branches.apply("feature", **selection)
    assert not httpx_mock.get_requests()


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    "selection",
    [
        {},
        {"adds": [], "removes": [], "updates": [], "accept_branch_conflicts": []},
        {
            "adds": ["m1", "m2"],
            "removes": ["m3"],
            "updates": [{"old_id": "m4", "new_id": "m5"}],
            "accept_branch_conflicts": ["m6"],
        },
    ],
)
async def test_apply_preserves_valid_selections(
    sync_client, async_client, httpx_mock, use_async, selection
):
    httpx_mock.add_response(json={name: [] for name in _FIELDS})
    if use_async:
        await async_client.branches.apply("feature", **selection)
    else:
        sync_client.branches.apply("feature", **selection)
    assert json.loads(httpx_mock.get_request().content) == selection


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    "failure",
    [{"success": False}, {"ok": False}, {"error": {"reason": "rolled back"}}],
    ids=["success-false", "ok-false", "error"],
)
async def test_apply_rejects_explicit_failure_receipt(
    use_async: bool,
    failure: dict[str, object],
    sync_client: MemoriaClient,
    async_client: AsyncMemoriaClient,
    httpx_mock: HTTPXMock,
) -> None:
    receipt = {name: [] for name in _FIELDS}
    receipt["applied_adds"] = ["memory-1"]
    receipt.update(failure)
    httpx_mock.add_response(method="POST", json=receipt)

    with pytest.raises(MemoriaResponseError, match="server reported a failure"):
        if use_async:
            await async_client.branches.apply("feature", adds=["memory-1"])
        else:
            sync_client.branches.apply("feature", adds=["memory-1"])
