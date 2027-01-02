"""The branch diff summary is text when the server supplies a result field."""

import pytest

from memoria import MemoriaResponseError


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("result", [None, False, 0, [], {}])
async def test_diff_rejects_non_text_summary(
    sync_client, async_client, httpx_mock, use_async, result
):
    httpx_mock.add_response(method="GET", json={"result": result})
    with pytest.raises(MemoriaResponseError, match="branch diff.*result"):
        if use_async:
            await async_client.branches.diff("draft")
        else:
            sync_client.branches.diff("draft")


@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    "summary",
    [
        {"result": "No changes in branch 'draft' vs main."},
        {"result": "Diff 'draft' vs main:\n[new] abcd1234: 周报", "future": []},
        {"added": 0, "removed": 0, "updated": 0},
    ],
)
async def test_diff_preserves_summary(sync_client, async_client, httpx_mock, use_async, summary):
    httpx_mock.add_response(method="GET", json=summary)
    if use_async:
        assert await async_client.branches.diff("draft") == summary
    else:
        assert sync_client.branches.diff("draft") == summary
