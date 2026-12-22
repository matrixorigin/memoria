"""Recover a useful top hit when the requested set exceeds the HTTP response limit."""

import json

import httpx
import pytest
from test_provider import call

QUERY = "Where is our office located?"


@pytest.mark.parametrize("mode", ["search", "cold", "warm"])
def test_oversized_retrieval_preserves_top_hit_and_scope(factory, mode):
    make, server = factory
    provider = make(branch="notes", top_k=20)
    first = {
        "subject_id": provider._subject,
        "memory_id": "a" * 32,
        "memory_type": "semantic",
        "content": "Our office is in Tokyo.",
    }
    rows = [first] + [
        {
            **first,
            "memory_id": f"{i:032x}",
            "content": "x" * 31000,
            "extra_metadata": {"note": "m" * 28000},
        }
        for i in range(19)
    ]
    server.retrieve_handler = lambda r, body: httpx.Response(200, json=rows[: body["top_k"]])
    if mode == "search":
        raw = provider.handle_tool_call("memoria_search", {"query": QUERY}, session_id="s2")
        assert json.loads(raw) == {"success": True, "result": [first], "truncated": True}
    else:
        if mode == "warm":
            provider.queue_prefetch(QUERY, session_id="s2")
            worker = provider._warm_threads[-1]
            worker.join(5)
            assert not worker.is_alive()
        context = provider.prefetch(QUERY, session_id="s2")
        assert first["content"] in context and first["memory_id"] in context
        assert provider.recall_status().count == 1
        assert provider.prefetch(QUERY, session_id="s2") == context

    expected = {
        "query": QUERY,
        "session_id": "s2",
        "subject_id": provider._subject,
        "branch": "notes",
    }
    assert server.calls == [
        ("POST", "/v1/memories/retrieve", {**expected, "top_k": k}, {}) for k in (20, 1)
    ]


@pytest.mark.parametrize(
    "top_k,status,attempts,error",
    [
        (1, 200, [1], "response_too_large"),
        (5, 200, [5, 1], "response_too_large"),
        (5, 503, [5], "http_503"),
    ],
)
def test_retrieval_only_reduces_a_multi_hit_size_error_once(
    factory, top_k, status, attempts, error
):
    make, server = factory
    provider = make()
    server.retrieve_handler = lambda r, body: httpx.Response(status, content=b"x" * (1024**2 + 1))
    response = call(provider, "search", query=QUERY, top_k=top_k)
    assert response["success"] is False
    assert response["error"] == error
    assert [body["top_k"] for _, _, body, _ in server.calls] == attempts
