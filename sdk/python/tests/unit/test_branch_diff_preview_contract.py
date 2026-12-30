"""Read-only branch previews preserve the API's five independent diff categories."""

import pytest

from memoria import MemoriaResponseError


@pytest.fixture
def classified_preview():
    # Match branch_diff_items_payload in memoria-api/src/routes/snapshots.rs.
    # The bounded preview is not an ordinary items/cursor page.
    def row(memory_id, content, author_id):
        return {
            "memory_id": memory_id,
            "content": content,
            "memory_type": "semantic",
            "author_id": author_id,
        }

    return {
        "branch": "experiment",
        "against": "main",
        "added": [row("added-2", "第二条", None), row("added-1", "first", "author-a")],
        "updated": [
            {
                **row("new-id", "updated fact", "author-b"),
                "old_memory_id": "old-id",
                "old_content": "original fact",
            }
        ],
        "removed": [row("removed-id", "removed fact", None)],
        "conflicts": [
            {
                "memory_id": "conflict-id",
                "branch": {
                    "content": "branch text",
                    "is_active": False,
                    "superseded_by": "branch-successor",
                    "superseded_by_content": "branch replacement",
                    "author_id": "author-b",
                },
                "main": {
                    "content": "main text",
                    "is_active": True,
                    "superseded_by": None,
                    "superseded_by_content": None,
                    "author_id": None,
                },
            }
        ],
        "behind_main": [row("upstream-id", "main-only fact", "author-a")],
    }


@pytest.mark.parametrize("use_async", [False, True])
@pytest.mark.parametrize("limit", [None, 2])
async def test_classified_branch_preview_preserves_lossless_read_contract(
    sync_client, async_client, httpx_mock, classified_preview, use_async, limit
):
    httpx_mock.add_response(json=classified_preview)

    if use_async:
        result = await async_client.branches.diff_items("experiment", limit=limit)
    else:
        result = sync_client.branches.diff_items("experiment", limit=limit)

    # A consumer must be able to distinguish pending changes from main-only
    # changes, display old versus new values, and show both sides of a conflict.
    assert result == classified_preview
    assert [row["memory_id"] for row in result["added"]] == ["added-2", "added-1"]
    request = httpx_mock.get_request()
    assert request is not None
    assert request.method == "GET"
    assert request.url.path == "/v1/branches/experiment/diff-items"
    assert dict(request.url.params) == ({} if limit is None else {"limit": str(limit)})
    assert request.content == b""
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("use_async", [False, True])
@pytest.mark.parametrize(
    "category, malformed",
    [
        ("conflicts", None),
        ("added", 3),
        ("updated", {"memory_id": "single"}),
        ("removed", "none"),
        ("behind_main", [{"memory_id": "valid"}, None]),
    ],
)
async def test_diff_items_rejects_malformed_categories(
    sync_client, async_client, httpx_mock, classified_preview, use_async, category, malformed
):
    classified_preview[category] = malformed
    httpx_mock.add_response(json=classified_preview)

    with pytest.raises(MemoriaResponseError, match=category):
        if use_async:
            await async_client.branches.diff_items("experiment")
        else:
            sync_client.branches.diff_items("experiment")
    assert len(httpx_mock.get_requests()) == 1
