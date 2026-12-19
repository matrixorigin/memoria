"""Unit tests for SnapshotsResource (sync)."""

from __future__ import annotations

import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaResponseError, MemoriaValidationError
from memoria.models import Snapshot
from tests.conftest import API_KEY, BASE_URL, SNAPSHOT_STUB


@pytest.fixture
def client() -> MemoriaClient:
    return MemoriaClient(base_url=BASE_URL, api_key=API_KEY, max_retries=0)


def test_create_snapshot(httpx_mock: HTTPXMock, client: MemoriaClient) -> None:
    httpx_mock.add_response(json=SNAPSHOT_STUB)
    snap = client.snapshots.create(name="requested", description="test")
    assert isinstance(snap, Snapshot)
    assert snap.name == "snap-1"


def test_list_snapshots(httpx_mock: HTTPXMock, client: MemoriaClient) -> None:
    httpx_mock.add_response(json=[SNAPSHOT_STUB, SNAPSHOT_STUB])
    snaps = client.snapshots.list(limit=10)
    assert len(snaps) == 2
    assert all(isinstance(s, Snapshot) for s in snaps)


def test_rollback(httpx_mock: HTTPXMock, client: MemoriaClient) -> None:
    httpx_mock.add_response(status_code=200, json={"status": "ok"})
    client.snapshots.rollback("snap-1")  # should not raise


def test_delete_single(httpx_mock: HTTPXMock, client: MemoriaClient) -> None:
    httpx_mock.add_response(status_code=204)
    client.snapshots.delete("snap-1")  # should not raise


def test_delete_bulk_names(httpx_mock: HTTPXMock, client: MemoriaClient) -> None:
    httpx_mock.add_response(status_code=200, json={"deleted": 2})
    client.snapshots.delete(names=["snap-1", "snap-2"])


@pytest.mark.parametrize("names", ["jan,feb", {"jan": True}, ["jan", None], [42, "feb"]])
@pytest.mark.parametrize("asynchronous", [False, True])
async def test_delete_rejects_malformed_names_before_dispatch(
    sync_client, async_client, httpx_mock, names, asynchronous
):
    httpx_mock.add_response(is_optional=True, json={"result": "ok"})
    with pytest.raises(MemoriaValidationError, match="names"):
        if asynchronous:
            await async_client.snapshots.delete(names=names)
        else:
            sync_client.snapshots.delete(names=names)
    assert not httpx_mock.get_requests()


@pytest.mark.parametrize("names", [[], ["jan,feb"]])
@pytest.mark.parametrize("asynchronous", [False, True])
async def test_delete_preserves_explicit_name_array(
    sync_client, async_client, httpx_mock, names, asynchronous
):
    httpx_mock.add_response(
        method="POST",
        url=f"{BASE_URL}/v1/snapshots/delete",
        match_json={"names": names},
        json={"result": "ok"},
    )
    if asynchronous:
        await async_client.snapshots.delete(names=names)
    else:
        sync_client.snapshots.delete(names=names)


def test_delete_prefix(httpx_mock: HTTPXMock, client: MemoriaClient) -> None:
    httpx_mock.add_response(status_code=200, json={"deleted": 5})
    client.snapshots.delete(prefix="pre_")


def test_delete_older_than(httpx_mock: HTTPXMock, client: MemoriaClient) -> None:
    httpx_mock.add_response(status_code=200, json={"deleted": 3})
    client.snapshots.delete(older_than="2026-01-01")


def test_delete_no_selector_raises(client: MemoriaClient) -> None:
    with pytest.raises(MemoriaValidationError, match="must provide"):
        client.snapshots.delete()


def test_delete_multiple_selectors_raises(client: MemoriaClient) -> None:
    with pytest.raises(MemoriaValidationError, match="mutually exclusive"):
        client.snapshots.delete("snap-1", prefix="pre_")


@pytest.mark.parametrize("prefix", ["", "   "])
def test_delete_empty_prefix_raises_without_request(
    httpx_mock: HTTPXMock, client: MemoriaClient, prefix: str
) -> None:
    with pytest.raises(MemoriaValidationError, match="prefix must not be empty"):
        client.snapshots.delete(prefix=prefix)
    assert httpx_mock.get_requests() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("prefix", ["", "   "])
async def test_async_delete_empty_prefix_raises_without_request(
    httpx_mock: HTTPXMock, prefix: str
) -> None:
    async with AsyncMemoriaClient(
        base_url=BASE_URL, api_key=API_KEY, max_retries=0
    ) as client:
        with pytest.raises(MemoriaValidationError, match="prefix must not be empty"):
            await client.snapshots.delete(prefix=prefix)
    assert httpx_mock.get_requests() == []


@pytest.mark.parametrize("fields, expected", [
    ({"memory_count": 4}, 4),
    ({"memory_count": 0}, 0),
    ({"memory_count": None}, None),
    ({}, None),
])
def test_snapshot_list_preserves_count(httpx_mock, client, fields, expected):
    httpx_mock.add_response(json={"snapshots": [{"name": "backup", **fields}]})
    assert client.snapshots.list()[0].memory_count == expected


@pytest.mark.parametrize("payload", [{}, {"name": None}, {"name": 42}, {"name": "  "}])
def test_create_requires_snapshot_name(
    httpx_mock: HTTPXMock, client: MemoriaClient, payload: dict
) -> None:
    httpx_mock.add_response(status_code=201, json=payload)
    with pytest.raises(MemoriaResponseError):
        client.snapshots.create("requested")
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("payload", [{}, {"name": None}, {"name": 42}, {"name": "  "}])
async def test_async_create_requires_snapshot_name(httpx_mock: HTTPXMock, payload: dict) -> None:
    httpx_mock.add_response(status_code=201, json=payload)
    async with AsyncMemoriaClient(base_url=BASE_URL, api_key=API_KEY) as client:
        with pytest.raises(MemoriaResponseError):
            await client.snapshots.create("requested")
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("params", [
    {"limit": -(2**63) - 1}, {"offset": True}, {"limit": 1.5}, {"offset": 2**63},
])
def test_invalid_snapshot_page_fails_locally(client, httpx_mock, params):
    with pytest.raises(MemoriaValidationError):
        client.snapshots.list(**params)
    assert not httpx_mock.get_requests()


async def test_async_invalid_snapshot_page_fails_locally(async_client, httpx_mock):
    with pytest.raises(MemoriaValidationError):
        await async_client.snapshots.list(offset=False)
    assert not httpx_mock.get_requests()


@pytest.mark.parametrize("limit,offset", [(0, 2**63 - 1), (-1, -(2**63))])
def test_supported_snapshot_page_is_forwarded(client, httpx_mock, limit, offset):
    httpx_mock.add_response(json={"snapshots": []})
    assert client.snapshots.list(limit=limit, offset=offset) == []
    assert dict(httpx_mock.get_request().url.params) == {"limit": str(limit), "offset": str(offset)}


@pytest.mark.parametrize("count", [False, True, "0", 1.5, -1, 2**63])
def test_list_rejects_invalid_memory_count(
    httpx_mock: HTTPXMock, client: MemoriaClient, count: object
) -> None:
    httpx_mock.add_response(json={"snapshots": [{"name": "backup", "memory_count": count}]})
    with pytest.raises(MemoriaResponseError, match="memory_count"):
        client.snapshots.list()


@pytest.mark.asyncio
async def test_async_create_rejects_invalid_memory_count(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(status_code=201, json={"name": "backup", "memory_count": False})
    async with AsyncMemoriaClient(base_url=BASE_URL, api_key=API_KEY) as client:
        with pytest.raises(MemoriaResponseError, match="memory_count"):
            await client.snapshots.create("backup")


@pytest.mark.parametrize("description", [False, 42, [], {}])
def test_invalid_snapshot_description(httpx_mock, client, description):
    httpx_mock.add_response(json={"name": "snap-1", "description": description})
    with pytest.raises(MemoriaResponseError, match="description"):
        client.snapshots.create("snap-1")


async def test_async_invalid_snapshot_list_description(httpx_mock, async_client):
    httpx_mock.add_response(json={"snapshots": [{"name": "snap-1", "description": []}]})
    with pytest.raises(MemoriaResponseError, match="description"):
        await async_client.snapshots.list()
