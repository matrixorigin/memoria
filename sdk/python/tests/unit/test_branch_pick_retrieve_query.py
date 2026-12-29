"""A retrieval pick needs a query before it can select changes to apply."""

import json

import pytest

from memoria import MemoriaValidationError


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("dry_run", [None, {}], ids=["apply", "preview"])
@pytest.mark.parametrize(
    "fields", [{}, {"query": None}, {"query": 1}, {"query": ""}, {"query": " \t\u3000"}]
)
async def test_pick_rejects_missing_or_blank_query_before_dispatch(
    asynchronous, dry_run, fields, sync_client, async_client, httpx_mock
):
    selector = {"type": "retrieve", **fields}
    httpx_mock.add_response(json={"result": "ok"}, is_optional=True)
    with pytest.raises(MemoriaValidationError, match="query"):
        if asynchronous:
            await async_client.branches.pick("topic", selector=selector, dry_run=dry_run)
        else:
            sync_client.branches.pick("topic", selector=selector, dry_run=dry_run)
    assert not httpx_mock.get_requests()


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
async def test_pick_preserves_nonblank_retrieval_query(
    asynchronous, sync_client, async_client, httpx_mock
):
    query = "  发布说明 🌏  "
    selector = {"type": "retrieve", "query": query, "top_k": 2, "min_score": 0.3}
    httpx_mock.add_response(json={"result": "ok"})
    if asynchronous:
        await async_client.branches.pick("topic", selector=selector)
    else:
        sync_client.branches.pick("topic", selector=selector)
    assert json.loads(httpx_mock.get_request().content)["selector"] == {
        "type": "retrieve",
        "query": query,
        "top_k": 2,
        "min_score": 0.3,
    }
