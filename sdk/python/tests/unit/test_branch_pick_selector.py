"""A misplaced preview option or selection limit must not reach a branch write."""

import json
from unittest.mock import patch

import pytest

from memoria import MemoriaValidationError

KEYS = {"type": "key_list", "keys": ["m1"]}
SNAPSHOTS = {"type": "snapshot_range", "from_snapshot": "before", "to_snapshot": "after"}
RETRIEVE = {"type": "retrieve", "query": "release notes"}


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    "selector",
    [
        {**KEYS, "dry_run": {}},
        {**SNAPSHOTS, "keys": ["m1"]},
        {**RETRIEVE, "limit": 1},
        {**RETRIEVE, "minScore": 0.8},
        {"type": ["retrieve"], "query": "release notes"},
        {"type": "unknown"},
        None,
    ],
)
async def test_pick_rejects_ignored_selector_fields_before_dispatch(
    asynchronous, selector, sync_client, async_client
):
    client = async_client if asynchronous else sync_client
    method = "_arequest" if asynchronous else "_request"
    with patch.object(client, method, return_value={"result": "Picked changes"}) as request:
        with pytest.raises(MemoriaValidationError, match="selector"):
            if asynchronous:
                await client.branches.pick("topic", selector=selector)
            else:
                client.branches.pick("topic", selector=selector)
        request.assert_not_called()


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("dry_run", [None, {}, {"limit": 1}])
@pytest.mark.parametrize(
    "selector", [KEYS, SNAPSHOTS, RETRIEVE, {**RETRIEVE, "top_k": 1, "min_score": 0.8}]
)
async def test_pick_preserves_selector_and_top_level_preview(
    asynchronous, dry_run, selector, sync_client, async_client, httpx_mock
):
    expected = {"selector": selector.copy(), "target": "main", "strategy": "fail"}
    if dry_run is not None:
        expected["dry_run"] = dry_run.copy()
    httpx_mock.add_response(json={"result": "ok"})
    if asynchronous:
        await async_client.branches.pick("topic", selector=selector, dry_run=dry_run)
    else:
        sync_client.branches.pick("topic", selector=selector, dry_run=dry_run)
    assert json.loads(httpx_mock.get_request().content) == expected


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("target", [None, "", False, ["release"]])
@pytest.mark.parametrize("dry_run", [None, {}], ids=["write", "preview"])
async def test_pick_rejects_invalid_target_before_dispatch(
    asynchronous, target, dry_run, sync_client, async_client
):
    client = async_client if asynchronous else sync_client
    method = "_arequest" if asynchronous else "_request"
    with patch.object(client, method, return_value={"result": "ok"}) as request:
        with pytest.raises(MemoriaValidationError, match="target"):
            if asynchronous:
                await client.branches.pick("topic", selector=KEYS, target=target, dry_run=dry_run)
            else:
                client.branches.pick("topic", selector=KEYS, target=target, dry_run=dry_run)
        request.assert_not_called()


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
async def test_pick_preserves_explicit_target(asynchronous, sync_client, async_client, httpx_mock):
    target = " release/实验 "
    httpx_mock.add_response(json={"result": "ok"})
    if asynchronous:
        await async_client.branches.pick("topic", selector=KEYS, target=target)
    else:
        sync_client.branches.pick("topic", selector=KEYS, target=target)
    assert json.loads(httpx_mock.get_request().content)["target"] == target
