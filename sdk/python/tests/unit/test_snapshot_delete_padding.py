"""Snapshot deletion must not silently select a different name after server trimming."""

import json

import pytest

from memoria import MemoriaValidationError


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    "selector",
    [
        {"name": " backup"},
        {"name": "backup\t"},
        {"name": ""},
        {"names": ["first", "backup\u3000"]},
        {"names": ["\nbackup", "last"]},
        {"names": ["backup", " "]},
    ],
)
async def test_rejects_ambiguous_delete_before_dispatch(
    httpx_mock, sync_client, async_client, asynchronous, selector
):
    httpx_mock.add_response(status_code=204, is_optional=True)
    with pytest.raises(MemoriaValidationError, match="snapshot name"):
        if asynchronous:
            await async_client.snapshots.delete(**selector)
        else:
            sync_client.snapshots.delete(**selector)
    assert not httpx_mock.get_requests()


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_preserves_literal_delete_names(httpx_mock, sync_client, async_client, asynchronous):
    httpx_mock.add_response(status_code=204)
    httpx_mock.add_response(json={"deleted": 2})
    names = ["2026,archive", "backup copy"]
    if asynchronous:
        await async_client.snapshots.delete("backup copy")
        await async_client.snapshots.delete(names=names)
    else:
        sync_client.snapshots.delete("backup copy")
        sync_client.snapshots.delete(names=names)

    single, bulk = httpx_mock.get_requests()
    assert single.method == "DELETE"
    assert single.url.raw_path == b"/v1/snapshots/backup%20copy"
    assert bulk.method == "POST"
    assert bulk.url.path == "/v1/snapshots/delete"
    assert json.loads(bulk.content) == {"names": names}
