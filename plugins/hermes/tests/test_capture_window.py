"""Exercise the Hermes outbox against the two Memoria extraction windows."""

import json

import httpx
import pytest
from conftest import eventually
from test_capture_dedup import write_messages


@pytest.fixture
def observation(factory, monkeypatch):
    make, server = factory
    calls = []

    def observe(self, request):
        assert request.method == "POST"
        calls.append((request.url.path, json.loads(request.content)))
        return self.observe_handler(request, calls[-1][1])

    monkeypatch.setattr(type(server), "__call__", observe)
    server.observe_handler = lambda request, body: httpx.Response(200, json={"memories": []})
    return make, server, calls


@pytest.mark.parametrize(
    "user,assistant,expected",
    [
        ("界" * 500, "a" * 500, "/v1/observe"),
        ("界" * 500 + "Final correction: use Python.", "", "/v1/observe/complete"),
        ("Hi", "a" * 501, "/v1/observe/complete"),
        # Prefixes and newlines take 23 bytes for the pair, 9 for a lone user.
        ("界" * 1992, "a", "/v1/observe/complete"),
        ("界" * 1992, "ab", "/v1/observe"),
        ("x" * 5991, "", "/v1/observe/complete"),
        ("x" * 5992, "", "/v1/observe"),
    ],
)
def test_capture_selects_the_complete_window_when_it_fits(observation, user, assistant, expected):
    make, _, calls = observation
    provider = make(auto_capture=True, branch="feature")
    provider.sync_turn(user, assistant, session_id="turn-2")
    eventually(lambda: provider._outbox.counts(provider._binding) == {"done": 1})
    messages = [{"role": "user", "content": user}]
    if assistant:
        messages.append({"role": "assistant", "content": assistant})
    [(path, payload)] = calls
    assert path == expected
    assert payload == {
        "messages": messages,
        "session_id": "turn-2",
        "subject_id": provider._subject,
        "branch": "feature",
    }


def test_long_turn_preserves_explicit_write_exclusions(observation):
    make, _, calls = observation
    provider = make(auto_capture=True)
    messages = write_messages(provider._subject)
    messages[0]["content"] += "x" * 501
    provider.sync_turn(messages[0]["content"], "saved", messages=messages)
    eventually(lambda: provider._outbox.counts(provider._binding) == {"done": 1})
    [(path, payload)] = calls
    assert path == "/v1/observe/deduplicated"
    assert payload["exclude_memory_ids"] == ["a" * 32]


@pytest.mark.parametrize("status,state", [(404, "failed"), (503, "uncertain")])
def test_complete_capture_does_not_fall_back_or_replay(observation, status, state):
    make, server, calls = observation
    server.observe_handler = lambda request, body: httpx.Response(status)
    provider = make(auto_capture=True)
    user = "x" * 500 + "Actually, use Python."
    provider.sync_turn(user, "OK")
    eventually(lambda: provider._outbox.counts(provider._binding) == {state: 1})
    provider.shutdown()
    restored = make(home=provider._home, auto_capture=True)
    restored.sync_turn(user, "OK")
    restored.shutdown()
    [(path, payload)] = calls
    assert path == "/v1/observe/complete"
    with restored._outbox.db() as db:
        row = db.execute("SELECT * FROM events").fetchone()
    assert row["state"] == state and row["attempts"] == 1
    assert json.loads(row["payload"]) == payload
