import pytest

from memoria import MemoriaResponseError
from tests.conftest import MEMORY_STUB


@pytest.mark.parametrize("field", ["memory_type", "trust_tier"])
@pytest.mark.parametrize("value", [None, True, 3, [], {}, "", "  "])
def test_search_rejects_invalid_classification(sync_client, httpx_mock, field, value):
    httpx_mock.add_response(json=[{**MEMORY_STUB, field: value}])
    with pytest.raises(MemoriaResponseError, match=field):
        sync_client.memories.search(query="memory")


@pytest.mark.parametrize("field", ["memory_type", "trust_tier"])
async def test_list_rejects_bad_classification_after_valid_item(async_client, httpx_mock, field):
    bad = {**MEMORY_STUB, "memory_id": "bad", field: ["T1"]}
    httpx_mock.add_response(json={"items": [MEMORY_STUB, bad]})
    with pytest.raises(MemoriaResponseError, match=field):
        await async_client.memories.list()


async def test_list_keeps_legacy_defaults_and_future_labels(async_client, httpx_mock):
    legacy = {"memory_id": "legacy", "content": "text"}
    future = {**MEMORY_STUB, "memory_type": "future", "trust_tier": "T5"}
    httpx_mock.add_response(json={"items": [legacy, future]})
    page = await async_client.memories.list()
    assert [(m.memory_type, m.trust_tier) for m in page.items] == [
        ("semantic", "T3"),
        ("future", "T5"),
    ]
