"""Branch listings accept valid empty HTTP responses without leaking TypeError."""

import httpx
import pytest

from memoria import MemoriaResponseError, MemoriaValidationError, _http
from memoria.resources.branches import AsyncBranchesResource, BranchesResource


def branch_response(shape: str) -> httpx.Response:
    if shape == "no-content":
        return httpx.Response(204)
    if shape == "null":
        return httpx.Response(200, json={"branches": None})
    if shape == "empty":
        return httpx.Response(200, json={"branches": []})
    return httpx.Response(200, json={"branches": [{"name": "main", "active": True}]})


@pytest.mark.parametrize("shape", ["no-content", "null", "empty", "populated"])
def test_sync_branch_list_handles_empty_response(shape: str) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/branches"
        assert request.method == "GET"
        return branch_response(shape)

    owner = _http._HttpTransport("https://memoria.test", "test-key", max_retries=0)
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        owner._http = client
        branches = BranchesResource(owner).list()
    assert [branch.name for branch in branches] == ([] if shape != "populated" else ["main"])


@pytest.mark.parametrize("shape", ["no-content", "null", "empty", "populated"])
@pytest.mark.asyncio
async def test_async_branch_list_handles_empty_response(shape: str) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/branches"
        assert request.method == "GET"
        return branch_response(shape)

    owner = _http._HttpTransport("https://memoria.test", "test-key", max_retries=0)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        owner._ahttp = client
        branches = await AsyncBranchesResource(owner).list()
    assert [branch.name for branch in branches] == ([] if shape != "populated" else ["main"])


@pytest.mark.parametrize("payload", [{}, {"result": "ok"}, {"branches": {}}, "", 42])
def test_sync_branch_list_rejects_invalid_envelopes(sync_client, httpx_mock, payload):
    httpx_mock.add_response(json=payload)
    with pytest.raises(MemoriaResponseError, match="branch list"):
        sync_client.branches.list()


async def test_async_branch_list_rejects_missing_branches(async_client, httpx_mock):
    httpx_mock.add_response(json={"result": "ok"})
    with pytest.raises(MemoriaResponseError, match="branch list"):
        await async_client.branches.list()


def test_branch_list_accepts_legacy_array(sync_client, httpx_mock):
    httpx_mock.add_response(json=[{"name": "main"}, {"name": "work"}])
    assert [branch.name for branch in sync_client.branches.list()] == ["main", "work"]


@pytest.mark.parametrize("entry", [{}, {"name": None}, {"name": False}, {"name": 42}])
def test_branch_list_rejects_invalid_name(sync_client, httpx_mock, entry):
    httpx_mock.add_response(json={"branches": [{"name": "main"}, entry]})
    with pytest.raises(MemoriaResponseError, match="name"):
        sync_client.branches.list()


async def test_async_branch_list_rejects_invalid_name(async_client, httpx_mock):
    httpx_mock.add_response(json=[{"name": []}])
    with pytest.raises(MemoriaResponseError, match="name"):
        await async_client.branches.list()


@pytest.mark.parametrize("legacy_active", [True, False])
def test_branch_list_preserves_legacy_empty_name(sync_client, httpx_mock, legacy_active):
    httpx_mock.add_response(
        json={
            "branches": [{"name": "main"}, {"name": "", "active": legacy_active}, {"name": "work"}]
        }
    )
    branches = sync_client.branches.list()
    assert [branch.name for branch in branches] == ["main", "", "work"]
    assert branches[1].active is legacy_active


@pytest.mark.parametrize("legacy_active", [True, False])
async def test_async_branch_list_preserves_empty_legacy_name(
    async_client, httpx_mock, legacy_active
):
    httpx_mock.add_response(json=[{"name": "main"}, {"name": "", "active": legacy_active}])
    branches = await async_client.branches.list()
    assert [branch.name for branch in branches] == ["main", ""]
    assert branches[1].active is legacy_active


def test_branch_list_preserves_display_name(sync_client, httpx_mock):
    httpx_mock.add_response(json={"branches": [{"name": " work "}]})
    assert sync_client.branches.list()[0].name == " work "


@pytest.mark.parametrize("operation", ["create", "checkout"])
def test_empty_requested_branch_name_still_rejected(sync_client, httpx_mock, operation):
    with pytest.raises(MemoriaValidationError, match="name"):
        getattr(sync_client.branches, operation)("")
    assert not httpx_mock.get_requests()


@pytest.mark.parametrize("operation", ["create", "checkout"])
async def test_async_empty_requested_branch_name_still_rejected(
    async_client, httpx_mock, operation
):
    with pytest.raises(MemoriaValidationError, match="name"):
        await getattr(async_client.branches, operation)("")
    assert not httpx_mock.get_requests()


@pytest.mark.parametrize(
    "payload",
    [
        {"success": False, "branches": []},
        {"ok": False, "branches": [{"name": "partial"}]},
        {"error": "listing failed", "branches": None},
    ],
)
def test_branch_list_rejects_failed_reads(sync_client, httpx_mock, payload):
    httpx_mock.add_response(json=payload)
    with pytest.raises(MemoriaResponseError, match="branch list"):
        sync_client.branches.list()
    assert len(httpx_mock.get_requests()) == 1


async def test_async_branch_list_distinguishes_failure_from_empty(async_client, httpx_mock):
    httpx_mock.add_response(json={"ok": False, "branches": []})
    with pytest.raises(MemoriaResponseError, match="branch list"):
        await async_client.branches.list()
    httpx_mock.add_response(json={"ok": True, "error": None, "branches": []})
    assert await async_client.branches.list() == []
