"""A record ID or an empty observation must not hide an explicit failure."""

import pytest

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaResponseError
from tests.conftest import API_KEY, BASE_URL, MEMORY_STUB

MESSAGES = [{"role": "user", "content": "remember this"}]
FAILED = {**MEMORY_STUB, "error": {"message": "private detail"}}
FIRST = {"memory_id": "first", "content": "one"}


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    "call,body",
    [
        (lambda c: c.memories.store("two"), FAILED),
        (
            lambda c: c.memories.store("two", idempotency_key="key", branch="main"),
            {**MEMORY_STUB, "ok": False},
        ),
        (
            lambda c: c.memories.store_batch([{"content": "one"}, {"content": "two"}]),
            [FIRST, FAILED],
        ),
        (
            lambda c: c.memories.correct("old", new_content="two"),
            {**MEMORY_STUB, "success": False},
        ),
        (lambda c: c.memories.correct_by_query("old", new_content="two"), FAILED),
        (lambda c: c.memories.retrieve("one"), [FIRST, FAILED]),
        (lambda c: c.memories.list(), {"items": [FIRST, FAILED]}),
        (lambda c: c.observe(MESSAGES), {"error": "private detail"}),
        (lambda c: c.observe(MESSAGES), {"memories": [], "success": False}),
        (
            lambda c: c.observe_deduplicated(MESSAGES, exclude_memory_ids=["old"]),
            {"memories": [FIRST], "ok": False},
        ),
        (lambda c: c.observe(MESSAGES), {"memories": [FIRST, FAILED]}),
    ],
)
async def test_failure_is_surfaced_without_replay(httpx_mock, asynchronous, call, body):
    httpx_mock.add_response(json=body)
    options = dict(base_url=BASE_URL, api_key=API_KEY, max_retries=2, retry_unsafe_writes=True)
    with pytest.raises(MemoriaResponseError) as exc:
        if asynchronous:
            async with AsyncMemoriaClient(**options) as client:
                await call(client)
        else:
            with MemoriaClient(**options) as client:
                call(client)
    assert "private detail" not in str(exc.value)
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("error", [None, False, "", {}])
def test_preserve_success_and_nested_metadata(sync_client, httpx_mock, error):
    metadata = {"error": "user data", "ok": False, "success": False}
    record = {**MEMORY_STUB, "extra_metadata": metadata, "error": error, "ok": True}
    httpx_mock.add_response(json=record)
    assert sync_client.memories.store("two").extra_metadata == metadata
    httpx_mock.add_response(json={"memories": [record], "warning": "fallback", "success": True})
    result = sync_client.observe(MESSAGES)
    assert result.memories == [record]
    assert result.warning == "fallback"
