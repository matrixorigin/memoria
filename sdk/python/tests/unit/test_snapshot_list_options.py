"""Snapshot list clients must forward the optional server-side listing controls."""

import pytest


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"include_safety": False},
        {"resolve_memory_counts": False},
        {"include_safety": True, "resolve_memory_counts": False},
    ],
)
@pytest.mark.parametrize("use_async", [False, True])
async def test_snapshot_list_options(sync_client, async_client, httpx_mock, options, use_async):
    httpx_mock.add_response(json={"snapshots": []})
    if use_async:
        result = await async_client.snapshots.list(limit=5, offset=10, **options)
    else:
        result = sync_client.snapshots.list(limit=5, offset=10, **options)
    assert result == []
    params = dict(httpx_mock.get_request().url.params)
    assert params == {
        "limit": "5",
        "offset": "10",
        **{key: str(value).lower() for key, value in options.items()},
    }
