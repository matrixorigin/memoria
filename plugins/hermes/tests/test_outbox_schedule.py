"""Regression coverage for durable capture scheduling, using real temporary SQLite."""

import json
from types import SimpleNamespace

from memoria_hermes import outbox


def test_delayed_capture_does_not_block_ready_events(tmp_path, monkeypatch):
    now = 100.0
    monkeypatch.setattr(outbox, "time", SimpleNamespace(time=lambda: now))
    box = outbox.Outbox(tmp_path / "state")

    assert box.enqueue("binding", {"content": "older"}, "first")
    older = box.claim("binding")
    assert older["attempts"] == 1
    assert box.finish(
        older["id"],
        "pending",
        "rate_limited",
        claim_token=older["claim_token"],
        delay=30,
        failure_kind="rejected",
    )

    now = 101.0
    assert box.enqueue("binding", {"content": "newer"}, "second")
    newer = box.claim("binding")
    assert json.loads(newer["payload"]) == {"content": "newer"}
    assert box.finish(newer["id"], "done", claim_token=newer["claim_token"])

    now = 129.999
    assert box.claim("binding") is None
    assert box.counts("binding") == {"done": 1, "pending": 1}

    # At the exact retry deadline the original event is eligible again, and
    # its original creation time takes priority over a newly arrived event.
    now = 130.0
    assert box.enqueue("binding", {"content": "latest"}, "third")
    retried = box.claim("binding")
    assert retried["id"] == older["id"]
    assert retried["attempts"] == 2
    assert json.loads(retried["payload"]) == {"content": "older"}
    assert box.finish(retried["id"], "done", claim_token=retried["claim_token"])
    latest = box.claim("binding")
    assert json.loads(latest["payload"]) == {"content": "latest"}
    assert box.finish(latest["id"], "done", claim_token=latest["claim_token"])
    assert box.counts("binding") == {"done": 3}


def test_equal_creation_times_are_claimed_in_enqueue_order(tmp_path, monkeypatch):
    monkeypatch.setattr(outbox, "time", SimpleNamespace(time=lambda: 100.0))
    box = outbox.Outbox(tmp_path / "state")
    for value in ("first", "second", "third"):
        assert box.enqueue("binding", {"content": value}, value)

    for value in ("first", "second", "third"):
        row = box.claim("binding")
        assert json.loads(row["payload"]) == {"content": value}
        assert row["attempts"] == 1
        assert box.finish(row["id"], "done", claim_token=row["claim_token"])
    assert box.claim("binding") is None
    assert box.counts("binding") == {"done": 3}
