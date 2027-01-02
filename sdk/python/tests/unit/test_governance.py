"""Unit tests for GovernanceResource (sync)."""

from __future__ import annotations

import pytest
from pytest_httpx import HTTPXMock

from memoria import MemoriaClient, MemoriaResponseError, MemoriaValidationError
from memoria.models import GovernanceResult
from tests.conftest import API_KEY, BASE_URL


@pytest.fixture
def client() -> MemoriaClient:
    return MemoriaClient(base_url=BASE_URL, api_key=API_KEY, max_retries=0)


def test_governance_run_executes(httpx_mock: HTTPXMock, client: MemoriaClient) -> None:
    httpx_mock.add_response(
        json={"skipped": False, "quarantined": 2, "cleaned_stale": 5, "orphan_graph_cleaned": 0}
    )
    result = client.governance.run()
    assert isinstance(result, GovernanceResult)
    assert result.skipped is False
    assert result.cleaned_stale == 5


def test_governance_run_skipped_on_cooldown(httpx_mock: HTTPXMock, client: MemoriaClient) -> None:
    httpx_mock.add_response(json={"skipped": True, "cooldown_remaining_s": 3540})
    result = client.governance.run()
    assert result.skipped is True
    assert result.cooldown_remaining_s == 3540


def test_governance_run_force(httpx_mock: HTTPXMock, client: MemoriaClient) -> None:
    httpx_mock.add_response(
        json={"skipped": False, "quarantined": 0, "cleaned_stale": 1, "orphan_graph_cleaned": 0}
    )
    result = client.governance.run(force=True)
    assert result.skipped is False
    req = httpx_mock.get_request()
    assert req is not None
    import json

    body = json.loads(req.content)
    assert body.get("force") is True


def test_consolidate_executes(httpx_mock: HTTPXMock, client: MemoriaClient) -> None:
    httpx_mock.add_response(
        json={
            "skipped": False,
            "status": "done",
            "conflicts_detected": 3,
            "promoted": 1,
            "demoted": 0,
        }
    )
    result = client.governance.consolidate()
    assert result.conflicts_detected == 3
    assert result.status == "done"


def test_consolidate_skipped(httpx_mock: HTTPXMock, client: MemoriaClient) -> None:
    httpx_mock.add_response(json={"skipped": True, "cooldown_remaining_s": 1200})
    result = client.governance.consolidate()
    assert result.skipped is True


def test_reflect_auto_executes(httpx_mock: HTTPXMock, client: MemoriaClient) -> None:
    httpx_mock.add_response(json={"skipped": False, "scenes_created": 2, "candidates_found": 4})
    result = client.governance.reflect()
    assert result.scenes_created == 2


def test_reflect_auto_skipped(httpx_mock: HTTPXMock, client: MemoriaClient) -> None:
    httpx_mock.add_response(json={"skipped": True, "cooldown_remaining_s": 7200})
    result = client.governance.reflect()
    assert result.skipped is True


def test_reflect_candidates_mode_never_skipped(
    httpx_mock: HTTPXMock, client: MemoriaClient
) -> None:
    """mode='candidates' never has a cooldown."""
    httpx_mock.add_response(json={"skipped": False, "candidates": [{"id": "c1"}, {"id": "c2"}]})
    result = client.governance.reflect(mode="candidates")
    assert result.skipped is False
    assert len(result.candidates) == 2


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    "receipt",
    [
        {},
        {"scenes_created": 1, "candidates_found": 2},
        {"skipped": True, "cooldown_remaining_s": 45},
        {"skipped": True, "cooldown_remaining_s": 45, "candidates": []},
    ],
)
async def test_reflect_preview_requires_a_completed_candidate_list(
    sync_client, async_client, httpx_mock, asynchronous, receipt
):
    httpx_mock.add_response(json=receipt)
    with pytest.raises(MemoriaResponseError, match="candidates"):
        if asynchronous:
            await async_client.governance.reflect(mode="candidates")
        else:
            sync_client.governance.reflect(mode="candidates")
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    "receipt",
    [
        {"candidates": [], "scenes_created": 0},
        {"candidates": [{"signal": "复盘", "importance": 0, "memories": []}]},
    ],
)
async def test_reflect_preview_preserves_explicit_candidates(
    sync_client, async_client, httpx_mock, asynchronous, receipt
):
    httpx_mock.add_response(json=receipt)
    if asynchronous:
        result = await async_client.governance.reflect(mode="candidates")
    else:
        result = sync_client.governance.reflect(mode="candidates")
    assert result.skipped is False
    assert result.candidates == receipt["candidates"]


@pytest.mark.parametrize("warnings", ["delayed", {"reason": "busy"}, None, ["valid", 1]])
def test_consolidate_rejects_invalid_warnings(httpx_mock, client, warnings):
    httpx_mock.add_response(json={"warnings": warnings})
    with pytest.raises(MemoriaResponseError, match="warnings"):
        client.governance.consolidate()


def test_consolidate_preserves_warning_messages(httpx_mock, client):
    warnings = ["plugin skipped", "budget exhausted"]
    httpx_mock.add_response(json={"warnings": warnings})
    assert client.governance.consolidate().warnings == warnings


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("quarantined", True),
        ("cleaned_stale", "2"),
        ("orphan_graph_cleaned", 1.5),
        ("conflicts_detected", -1),
        ("orphaned_scenes", None),
        ("promoted", []),
        ("demoted", {}),
        ("decision_count", False),
        ("scenes_created", "3"),
        ("candidates_found", -2),
    ],
)
def test_governance_rejects_invalid_counts(httpx_mock, client, field, value):
    httpx_mock.add_response(json={field: value})
    with pytest.raises(MemoriaResponseError, match=field):
        client.governance.run()


@pytest.mark.parametrize("candidates", ["candidate", {"id": "c1"}, None, 1])
def test_reflect_rejects_non_array_candidates(httpx_mock, client, candidates):
    httpx_mock.add_response(json={"candidates": candidates})
    with pytest.raises(MemoriaResponseError, match="candidates"):
        client.governance.reflect(mode="candidates")


@pytest.mark.parametrize("status", [True, 0, [], {"state": "done"}, "", "  "])
@pytest.mark.parametrize("asynchronous", [False, True])
async def test_consolidate_rejects_unusable_status(
    sync_client, async_client, httpx_mock, status, asynchronous
):
    httpx_mock.add_response(json={"status": status})
    with pytest.raises(MemoriaResponseError, match="status"):
        if asynchronous:
            await async_client.governance.consolidate()
        else:
            sync_client.governance.consolidate()
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("status", [None, "future-status"])
def test_consolidate_preserves_optional_status(sync_client, httpx_mock, status):
    httpx_mock.add_response(json={"status": status})
    assert sync_client.governance.consolidate().status == status


@pytest.mark.parametrize("method", ["run", "consolidate", "reflect"])
@pytest.mark.parametrize("force", [None, 0, 1, "", "false", []])
@pytest.mark.parametrize("asynchronous", [False, True])
async def test_invalid_force_never_dispatches(
    sync_client, async_client, httpx_mock, method, force, asynchronous
):
    httpx_mock.add_response(json={"skipped": False}, is_optional=True)
    with pytest.raises(MemoriaValidationError, match="force"):
        if asynchronous:
            await getattr(async_client.governance, method)(force=force)
        else:
            getattr(sync_client.governance, method)(force=force)
    assert not httpx_mock.get_requests()
