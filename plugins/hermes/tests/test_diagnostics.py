import json

import pytest
from memoria_hermes.diagnostics import main
from memoria_hermes.outbox import Outbox


def test_diagnostics_never_prints_payload_and_retry_requires_ack(tmp_path, capsys):
    box = Outbox(tmp_path / "plugin-data" / "memoria")
    box.enqueue("binding", {"content": "private conversation"}, "history")
    row = box.claim("binding")
    event = row["id"]
    box.finish(event, "uncertain", "network_result_unknown", claim_token=row["claim_token"])
    main(["--home", str(tmp_path)])
    output = capsys.readouterr().out
    assert "private conversation" not in output
    assert json.loads(output)["needs_attention"][0]["state"] == "uncertain"
    with pytest.raises(SystemExit):
        main(["--home", str(tmp_path), "--retry", event])
    assert box.counts("binding") == {"uncertain": 1}
    main(["--home", str(tmp_path), "--retry", event, "--acknowledge-duplicate-risk"])
    assert box.counts("binding") == {"pending": 1}
    main(["--home", str(tmp_path), "--discard", event])
    assert box.counts("binding") == {"discarded": 1}
    # Discard retains the receipt, so a duplicate callback doesn't resurrect it.
    assert not box.enqueue("binding", {"content": "private conversation"}, "history")


def test_diagnostics_can_reach_failed_event_behind_a_full_page(tmp_path, capsys):
    box = Outbox(tmp_path / "plugin-data" / "memoria")
    for i in range(100):
        box.enqueue("old", {"content": "private conversation"}, str(i))
    args = ["--home", str(tmp_path)]

    def inspect(*extra):
        main([*args, *extra])
        output = capsys.readouterr().out
        assert "private conversation" not in output
        return json.loads(output)

    assert inspect().get("next_after") is None
    box.enqueue("new", {"content": "private conversation"}, "last")
    row = box.claim("new")
    box.finish(
        row["id"],
        "failed",
        "permission_denied",
        claim_token=row["claim_token"],
        failure_kind="rejected",
    )
    with box.db() as db:
        db.execute("UPDATE events SET created=1")  # Same timestamp across the page boundary.
    first = inspect()
    assert len(first["needs_attention"]) == 100
    cursor = first["needs_attention"][-1]["id"]
    assert first.get("next_after") == cursor
    # The cursor receipt remains valid even if its state changes between reads.
    inspect("--discard", cursor)
    last = inspect("--after", cursor)
    assert [entry["id"] for entry in last["needs_attention"]] == [row["id"]]
    assert last.get("next_after") is None
    assert box.counts("new") == {"failed": 1}
    inspect("--retry", row["id"])
    assert box.counts("new") == {"pending": 1}


def test_diagnostics_rejects_unknown_cursor(tmp_path, capsys):
    Outbox(tmp_path / "plugin-data" / "memoria")
    with pytest.raises(SystemExit) as exc:
        main(["--home", str(tmp_path), "--after", "missing"])
    assert exc.value.code == 2
    assert "Cursor event not found" in capsys.readouterr().err


@pytest.mark.parametrize("action", ["--retry", "--discard"])
@pytest.mark.parametrize("initialized", [False, True])
def test_diagnostics_rejects_empty_action_event_id(action, initialized, tmp_path, capsys):
    box = Outbox(tmp_path / "plugin-data" / "memoria") if initialized else None
    if box is not None:
        box.enqueue("binding", {"content": "fixture"}, "history")

    with pytest.raises(SystemExit) as exc:
        main(["--home", str(tmp_path), action, ""])
    assert exc.value.code == 2
    result = capsys.readouterr()
    assert result.out == ""
    assert f"{action} requires a non-empty event ID" in result.err

    main(["--home", str(tmp_path)])
    listed = json.loads(capsys.readouterr().out)
    if box is not None:
        assert box.counts("binding") == {"pending": 1}
        assert len(listed["needs_attention"]) == 1
    else:
        assert listed["status"] == "not_initialized"


@pytest.mark.parametrize("action", ["--retry", "--discard", "--after"])
def test_diagnostics_rejects_event_id_when_outbox_not_initialized(action, tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--home", str(tmp_path), action, "missing"])
    assert exc.value.code == 2
    result = capsys.readouterr()
    assert result.out == ""
    assert "Outbox is not initialized" in result.err
    assert not (tmp_path / "plugin-data").exists()

    main(["--home", str(tmp_path)])
    assert json.loads(capsys.readouterr().out) == {"status": "not_initialized", "queue": {}}
    assert not (tmp_path / "plugin-data").exists()


def test_diagnostics_reads_counts_and_attention_from_one_snapshot(tmp_path, capsys, monkeypatch):
    import sqlite3

    box = Outbox(tmp_path / "plugin-data" / "memoria")
    box.enqueue("binding", {"content": "fixture"}, "history")
    row = box.claim("binding")
    # WAL allows the real worker to finish while the diagnostic reader is active.
    # This is test-only; the plugin does not change the database journal mode.
    with box.db() as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"

    original_connect = sqlite3.connect
    completed = []

    class InterleavedReader(sqlite3.Connection):
        def execute(self, sql, parameters=()):
            if "WHERE state NOT IN" in sql and not completed:
                # Deterministically finish after the aggregate query, before the detail query.
                completed.append(box.finish(row["id"], "done", claim_token=row["claim_token"]))
            return super().execute(sql, parameters)

    def connect(database, *args, **kwargs):
        if isinstance(database, str) and database.endswith("?mode=ro"):
            kwargs["factory"] = InterleavedReader
        return original_connect(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)
    main(["--home", str(tmp_path)])
    report = json.loads(capsys.readouterr().out)
    assert completed == [True]
    assert report["queue"] == [{"binding": "binding", "state": "inflight", "count": 1}]
    assert [(event["id"], event["state"]) for event in report["needs_attention"]] == [
        (row["id"], "inflight")
    ]
    # A subsequent fresh inspection now sees the completed event consistently.
    main(["--home", str(tmp_path)])
    report = json.loads(capsys.readouterr().out)
    assert report["queue"] == [{"binding": "binding", "state": "done", "count": 1}]
    assert report["needs_attention"] == []
