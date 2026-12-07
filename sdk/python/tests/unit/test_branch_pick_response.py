import pytest

from memoria import MemoriaResponseError

SELECTOR = {"type": "key_list", "keys": ["memory-1"]}


@pytest.mark.parametrize("body", [None, [], "Picked 1"])
def test_pick_rejects_non_object_without_replaying_write(sync_client, httpx_mock, body):
    httpx_mock.add_response(json=body)
    with pytest.raises(MemoriaResponseError, match="branch pick"):
        sync_client.branches.pick("topic", selector=SELECTOR)
    assert len(httpx_mock.get_requests()) == 1


async def test_pick_preview_requires_object(async_client, httpx_mock):
    httpx_mock.add_response(json=[])
    with pytest.raises(MemoriaResponseError, match="branch pick"):
        await async_client.branches.pick("topic", selector=SELECTOR, dry_run={})
    preview = {"candidates": [], "summary": {}, "future_field": True}
    httpx_mock.add_response(json=preview)
    assert await async_client.branches.pick("topic", selector=SELECTOR, dry_run={}) == preview
