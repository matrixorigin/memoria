"""A memory ID may refer to different rows on different branches."""

import json

import pytest

from memoria import MemoriaValidationError


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("operation", ["correct", "delete"])
@pytest.mark.parametrize("branch", ["", " \t", " main", "release\u3000", [], False])
async def test_rejects_ambiguous_memory_branch_before_dispatch(
    asynchronous, operation, branch, sync_client, async_client, httpx_mock
):
    kwargs = {"new_content": "replacement"} if operation == "correct" else {}
    with pytest.raises(MemoriaValidationError, match="branch"):
        if asynchronous:
            await getattr(async_client.memories, operation)("m1", branch=branch, **kwargs)
        else:
            getattr(sync_client.memories, operation)("m1", branch=branch, **kwargs)
    assert not httpx_mock.get_requests()


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("branch", [None, "main", "release & 验证"])
async def test_memory_branch_is_preserved_or_omitted(
    asynchronous, branch, sync_client, async_client, httpx_mock
):
    httpx_mock.add_response(method="PUT", json={"memory_id": "m2", "content": "replacement"})
    httpx_mock.add_response(method="DELETE", status_code=204)
    if asynchronous:
        await async_client.memories.correct("m1", new_content="replacement", branch=branch)
        await async_client.memories.delete("m2", branch=branch)
    else:
        sync_client.memories.correct("m1", new_content="replacement", branch=branch)
        sync_client.memories.delete("m2", branch=branch)

    correction, deletion = httpx_mock.get_requests()
    expected = {} if branch is None else {"branch": branch}
    assert json.loads(correction.content) == {"new_content": "replacement", **expected}
    assert dict(deletion.url.params) == expected
