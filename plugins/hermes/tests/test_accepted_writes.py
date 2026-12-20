"""HTTP 202 only acknowledges acceptance, even with a plausible write receipt."""

import json

import httpx
import pytest
from conftest import eventually
from test_capture_dedup import write_messages
from test_provider import call


@pytest.mark.parametrize("deduplicated", [False, True])
def test_accepted_capture_keeps_payload_without_replay(factory, deduplicated):
    make, server = factory
    server.observe_handler = lambda request, body: httpx.Response(
        202, json={"memories": []}, headers={"Retry-After": "1"}
    )
    p = make(auto_capture=True)
    messages = write_messages(p._subject) if deduplicated else []
    p.sync_turn("remember this", "okay", messages=messages)
    eventually(lambda: p._outbox.counts(p._binding) in ({"done": 1}, {"uncertain": 1}))
    p.shutdown()

    path = "/v1/observe/deduplicated" if deduplicated else "/v1/observe"
    assert [route for _, route, _, _ in server.calls] == [path]
    with p._outbox.db() as db:
        row = db.execute("SELECT state, failure_kind, payload FROM events").fetchone()
    assert row["state"] == "uncertain"
    assert row["failure_kind"] == "unknown"
    assert json.loads(row["payload"]) == server.calls[0][2]
    restored = make(home=p._home, auto_capture=True)
    restored.sync_turn("remember this", "okay", messages=messages)
    assert restored._outbox.claim(restored._binding) is None
    assert restored._outbox.counts(restored._binding) == {"uncertain": 1}
    assert len(server.calls) == 1


@pytest.mark.parametrize("tool", ["store", "update", "forget", "feedback"])
def test_accepted_tool_write_never_reports_completion(factory, monkeypatch, tool):
    make, server = factory
    p = make()
    saved = call(p, "store", content="original")["result"]
    args = {
        "store": {"content": "new"},
        "update": {"memory_id": saved["memory_id"], "new_content": "updated"},
        "forget": {"memory_id": saved["memory_id"]},
        "feedback": {"memory_id": saved["memory_id"], "signal": "useful"},
    }
    original = type(server).__call__
    writes = []

    def accept(self, request):
        if request.method == "GET":
            return original(self, request)
        writes.append(request.method)
        if request.method == "DELETE":
            return httpx.Response(202)
        return httpx.Response(202, json={"memory_id": "queued", "subject_id": p._subject})

    monkeypatch.setattr(type(server), "__call__", accept)
    result = call(p, tool, **args[tool])
    assert result == {
        "success": False,
        "error": "http_202",
        "result_unknown": True,
        "retry_automatically": False,
    }
    assert len(writes) == 1
