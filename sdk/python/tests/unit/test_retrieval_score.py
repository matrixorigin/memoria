"""Search results must expose usable numeric scores to callers ranking memories."""

import pytest

from memoria import MemoriaResponseError
from tests.conftest import MEMORY_STUB


@pytest.mark.parametrize("score", [True, False, "0.8", [], {}, 10**400])
def test_search_rejects_invalid_score(sync_client, httpx_mock, score):
    httpx_mock.add_response(json=[{**MEMORY_STUB, "retrieval_score": score}])
    with pytest.raises(MemoriaResponseError, match="retrieval_score"):
        sync_client.memories.search(query="memory")


@pytest.mark.parametrize("score", ["1e999", "-1e999"])
async def test_retrieve_rejects_nonfinite_score(async_client, httpx_mock, score):
    body = '[{"memory_id":"m","content":"x","retrieval_score":' + score + "}]"
    httpx_mock.add_response(text=body, headers={"content-type": "application/json"})
    with pytest.raises(MemoriaResponseError, match="retrieval_score"):
        await async_client.memories.retrieve(query="memory")


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"retrieval_score": None},
        {"retrieval_score": -1},
        {"retrieval_score": 1.75},
        {"retrieval_score": 0},
    ],
)
def test_search_preserves_optional_score(sync_client, httpx_mock, fields):
    httpx_mock.add_response(json=[{**MEMORY_STUB, **fields}])
    score = sync_client.memories.search(query="memory").items[0].retrieval_score
    assert score == fields.get("retrieval_score")
