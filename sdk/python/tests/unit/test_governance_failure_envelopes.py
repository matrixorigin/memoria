"""Explicit failures must not be presented as completed governance operations."""

from __future__ import annotations

import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaResponseError
from tests.conftest import BASE_URL

failed_receipts = pytest.mark.parametrize(
    ("operation", "endpoint", "receipt"),
    [
        ("run", "governance", {"success": False, "quarantined": 3}),
        ("run", "governance", {"error": "failed", "skipped": True, "cooldown_remaining_s": 5}),
        ("consolidate", "consolidate", {"error": {"code": "failed"}, "status": "done"}),
        ("reflect", "reflect", {"ok": False, "candidates": [{"signal": "stale"}]}),
        # A positive flag cannot override another explicit failure in the same receipt.
        ("run", "governance", {"ok": True, "success": False, "quarantined": 3}),
        (
            "consolidate",
            "consolidate",
            {"ok": True, "success": True, "error": "failed", "status": "done"},
        ),
        (
            "reflect",
            "reflect",
            {"success": True, "ok": False, "candidates": [{"signal": "stale"}]},
        ),
    ],
)


@failed_receipts
def test_failed_governance_receipt(
    sync_client: MemoriaClient,
    httpx_mock: HTTPXMock,
    operation: str,
    endpoint: str,
    receipt: dict[str, object],
) -> None:
    httpx_mock.add_response(method="POST", url=f"{BASE_URL}/v1/{endpoint}", json=receipt)
    with pytest.raises(MemoriaResponseError):
        if operation == "reflect":
            sync_client.governance.reflect(mode="candidates")
        else:
            getattr(sync_client.governance, operation)()


@failed_receipts
async def test_failed_governance_receipt_async(
    async_client: AsyncMemoriaClient,
    httpx_mock: HTTPXMock,
    operation: str,
    endpoint: str,
    receipt: dict[str, object],
) -> None:
    httpx_mock.add_response(method="POST", url=f"{BASE_URL}/v1/{endpoint}", json=receipt)
    with pytest.raises(MemoriaResponseError):
        if operation == "reflect":
            await async_client.governance.reflect(mode="candidates")
        else:
            await getattr(async_client.governance, operation)()


def test_consolidation_warnings_are_not_failures(
    sync_client: MemoriaClient, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(
        json={"status": "done", "warnings": ["partial coverage"], "error": None, "ok": True}
    )
    result = sync_client.governance.consolidate()
    assert result.status == "done"
    assert result.warnings == ["partial coverage"]


async def test_candidate_data_is_not_a_failure_envelope(
    async_client: AsyncMemoriaClient, httpx_mock: HTTPXMock
) -> None:
    candidates = [{"signal": "build failed", "error": "timeout"}]
    httpx_mock.add_response(json={"success": True, "candidates": candidates})
    assert (await async_client.governance.reflect(mode="candidates")).candidates == candidates
