"""A key-list pick must not silently select a different set of memories."""

from __future__ import annotations

import json

import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaValidationError


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("dry_run", [None, {}], ids=["write", "preview"])
@pytest.mark.parametrize(
    "keys", [[" m1"], ["m1\t"], ["m1", ""], ["m1", "\u3000"], ["m1", 2], [], "m1", None]
)
async def test_pick_rejects_ambiguous_keys_before_dispatch(
    httpx_mock: HTTPXMock,
    sync_client: MemoriaClient,
    async_client: AsyncMemoriaClient,
    use_async: bool,
    dry_run: dict | None,
    keys: object,
) -> None:
    httpx_mock.add_response(json={"result": "Picked changes"}, is_optional=True)
    selector = {"type": "key_list", "keys": keys}
    with pytest.raises(MemoriaValidationError, match="pick: .*keys"):
        if use_async:
            await async_client.branches.pick("topic", selector=selector, dry_run=dry_run)
        else:
            sync_client.branches.pick("topic", selector=selector, dry_run=dry_run)
    assert not httpx_mock.get_requests()


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("keys", [["m1", "m1", "组 A"], ("m1", "m2")])
async def test_pick_preserves_literal_keys(
    httpx_mock: HTTPXMock,
    sync_client: MemoriaClient,
    async_client: AsyncMemoriaClient,
    use_async: bool,
    keys: list[str] | tuple[str, ...],
) -> None:
    expected = list(keys)
    selector = {"type": "key_list", "keys": keys}
    httpx_mock.add_response(json={"result": "Picked changes"})
    if use_async:
        await async_client.branches.pick("topic", selector=selector)
    else:
        sync_client.branches.pick("topic", selector=selector)
    request = httpx_mock.get_request()
    assert request is not None
    assert json.loads(request.content)["selector"]["keys"] == expected
    assert selector["keys"] is keys
