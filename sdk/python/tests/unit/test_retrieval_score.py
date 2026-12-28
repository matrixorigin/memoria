"""Search results must expose usable numeric scores to callers ranking memories."""

import pytest

from memoria import MemoriaResponseError
from tests.conftest import BASE_URL, MEMORY_STUB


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


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("bad_score", [True, "0.6"])
async def test_fulltext_rejects_bad_score_after_a_valid_hit(
    sync_client, async_client, httpx_mock, asynchronous, bad_score
):
    # True would outrank 0.75 in Python, and a string would break numeric comparisons.
    httpx_mock.add_response(
        method="POST",
        url=f"{BASE_URL}/v1/memories/fulltext-search",
        json=[
            {"memory_id": "first", "content": "Release notes", "retrieval_score": 0.75},
            {"memory_id": "second", "content": "Older notes", "retrieval_score": bad_score},
        ],
    )
    with pytest.raises(MemoriaResponseError, match="retrieval_score"):
        if asynchronous:
            await async_client.memories.fulltext_search("notes")
        else:
            sync_client.memories.fulltext_search("notes")
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
async def test_fulltext_distinguishes_zero_from_unscored_hits(
    sync_client, async_client, httpx_mock, asynchronous
):
    httpx_mock.add_response(
        method="POST",
        url=f"{BASE_URL}/v1/memories/fulltext-search",
        json=[
            {"memory_id": "first", "content": "Release notes", "retrieval_score": 1.25},
            {"memory_id": "second", "content": "Older notes", "retrieval_score": 0},
            {"memory_id": "third", "content": "Other notes", "retrieval_score": None},
        ],
    )
    if asynchronous:
        result = await async_client.memories.fulltext_search("notes")
    else:
        result = sync_client.memories.fulltext_search("notes")
    assert [(hit.memory_id, hit.retrieval_score) for hit in result.items] == [
        ("first", 1.25),
        ("second", 0),
        ("third", None),
    ]
    # Equality alone would also accept False in place of the zero score.
    assert type(result.items[1].retrieval_score) in (int, float)
