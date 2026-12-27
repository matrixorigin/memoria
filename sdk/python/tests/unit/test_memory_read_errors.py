"""An explicit read failure must not look like an empty result or the last page."""

import pytest

from memoria import MemoriaResponseError
from tests.conftest import MEMORY_STUB

READS = [
    ("retrieve", {"query": "fact"}, "results"),
    ("search", {"query": "fact"}, "items"),
    ("fulltext_search", {"query": "fact"}, "results"),
    ("query", {"subject_id": "alice"}, "items"),
    ("list", {}, "items"),
]


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("operation,kwargs,key", READS)
@pytest.mark.parametrize(
    "items,failure",
    [
        ([], {"error": "upstream failed"}),
        ([MEMORY_STUB], {"error": {"message": "partial lookup"}}),
        ([], {"success": False}),
        ([MEMORY_STUB], {"ok": False}),
    ],
)
async def test_reject_failed_read_without_replaying(
    sync_client, async_client, httpx_mock, asynchronous, operation, kwargs, key, items, failure
):
    httpx_mock.add_response(json={key: items, **failure})
    with pytest.raises(MemoriaResponseError) as exc:
        if asynchronous:
            await getattr(async_client.memories, operation)(**kwargs)
        else:
            getattr(sync_client.memories, operation)(**kwargs)
    assert "upstream failed" not in str(exc.value)
    assert "partial lookup" not in str(exc.value)
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("operation,kwargs,key", READS)
@pytest.mark.parametrize("error", [None, False, "", {}])
def test_preserve_successful_read_envelopes(sync_client, httpx_mock, operation, kwargs, key, error):
    httpx_mock.add_response(json={key: [], "error": error, "success": True, "future_field": 1})
    assert getattr(sync_client.memories, operation)(**kwargs).items == []
