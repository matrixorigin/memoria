import pytest

from memoria.exceptions import MemoriaResponseError


@pytest.mark.parametrize("fields", [{}, {"memory_id": None}, {"memory_id": ""}, {"memory_id": 7}])
def test_store_requires_usable_memory_id(sync_client, httpx_mock, fields):
    httpx_mock.add_response(json={"content": "saved", **fields})
    with pytest.raises(MemoriaResponseError, match="memory_id"):
        sync_client.memories.store(content="saved")
    assert len(httpx_mock.get_requests()) == 1
