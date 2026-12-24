"""The SDK must preserve the server's ranking and per-candidate explanation."""

import json

import pytest

from memoria import AsyncMemoriaClient, MemoriaClient

BASE_URL = "https://memoria.invalid"
QUERY = "release notes"
ROWS = [
    {"memory_id": "b" * 32, "content": "Release notes\nLine 2", "retrieval_score": 0.9},
    {"memory_id": "f" * 32, "content": "中文  记录", "retrieval_score": 0.5},
    {"memory_id": "a" * 32, "content": "Another relevant note", "retrieval_score": 0.5},
]
# Match the public RetrievalExplain/CandidateScore response shape. The two
# tied scores deliberately appear in non-ID order; server ranking is authoritative.
EXPLANATION = {
    "level": "verbose",
    "path": "hybrid",
    "vector_attempted": True,
    "vector_hit": True,
    "fulltext_attempted": True,
    "fulltext_hit": True,
    "graph_attempted": False,
    "graph_hit": False,
    "graph_candidates": 0,
    "result_count": 3,
    "embedding_ms": 1.2,
    "vector_ms": 2.3,
    "fulltext_ms": 0.5,
    "graph_ms": 0.0,
    "total_ms": 4.0,
    "candidate_scores": [
        {
            "memory_id": row["memory_id"],
            "rank": i,
            "final_score": row["retrieval_score"],
            "vector_score": row["retrieval_score"],
            "keyword_score": 0.2,
            "temporal_score": 0.1,
            "confidence_score": 0.8,
        }
        for i, row in enumerate(ROWS, start=1)
    ],
}


def prepare_response(httpx_mock, operation, shape):
    url = f"{BASE_URL}/v1/memories/{operation}"
    payload = ROWS if shape == "legacy" else {shape: ROWS, "explain": EXPLANATION}
    httpx_mock.add_response(method="POST", url=url, json=payload)


def assert_ranking(result, httpx_mock, shape):
    assert [(m.memory_id, m.content, m.retrieval_score) for m in result.items] == [
        (row["memory_id"], row["content"], row["retrieval_score"]) for row in ROWS
    ]
    if shape == "legacy":
        assert result.explain is None
    else:
        assert result.explain == EXPLANATION
        assert [
            (candidate["memory_id"], candidate["rank"], candidate["final_score"])
            for candidate in result.explain["candidate_scores"]
        ] == [
            (memory.memory_id, rank, memory.retrieval_score)
            for rank, memory in enumerate(result.items, start=1)
        ]
    requests = httpx_mock.get_requests()
    assert len(requests) == 1
    body = json.loads(requests[0].content)
    assert body["query"] == QUERY
    assert body["top_k"] == 3
    if shape == "legacy":
        assert "explain" not in body
    else:
        assert body["explain"] == "verbose"


@pytest.mark.parametrize("operation", ["retrieve", "search"])
@pytest.mark.parametrize("shape", ["results", "items", "legacy"])
def test_sync_preserves_ranked_memory_explanations(httpx_mock, operation, shape):
    prepare_response(httpx_mock, operation, shape)
    with MemoriaClient(base_url=BASE_URL, api_key="synthetic-key", max_retries=0) as client:
        result = getattr(client.memories, operation)(
            QUERY, top_k=3, explain=False if shape == "legacy" else "verbose"
        )
    assert_ranking(result, httpx_mock, shape)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["retrieve", "search"])
@pytest.mark.parametrize("shape", ["results", "items", "legacy"])
async def test_async_preserves_ranked_memory_explanations(httpx_mock, operation, shape):
    prepare_response(httpx_mock, operation, shape)
    async with AsyncMemoriaClient(
        base_url=BASE_URL, api_key="synthetic-key", max_retries=0
    ) as client:
        result = await getattr(client.memories, operation)(
            QUERY, top_k=3, explain=False if shape == "legacy" else "verbose"
        )
    assert_ranking(result, httpx_mock, shape)
