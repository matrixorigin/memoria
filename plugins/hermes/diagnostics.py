"""Local outbox inspection/recovery. Does not load Hermes or print captured conversation text."""

import argparse
import json
import sqlite3
from pathlib import Path

PAGE_SIZE = 100


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, required=True, help="Active profile's HERMES_HOME")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--retry", metavar="EVENT_ID", help="Requeue one failed/uncertain event")
    actions.add_argument("--discard", metavar="EVENT_ID", help="Discard an unsent/failed event")
    actions.add_argument("--after", metavar="EVENT_ID", help="Continue after a previous page's ID")
    parser.add_argument("--acknowledge-duplicate-risk", action="store_true")
    args = parser.parse_args(argv)
    if args.retry == "":
        parser.error("--retry requires a non-empty event ID")
    if args.discard == "":
        parser.error("--discard requires a non-empty event ID")
    path = args.home.resolve() / "plugin-data" / "memoria" / "outbox.sqlite3"
    if not path.exists():
        if args.retry is not None or args.discard is not None or args.after is not None:
            parser.error("Outbox is not initialized; cannot resolve event ID")
        print(json.dumps({"status": "not_initialized", "queue": {}}))
        return
    mode = "rw" if args.retry or args.discard else "ro"
    db = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=1)
    db.row_factory = sqlite3.Row
    try:
        columns = {r["name"] for r in db.execute("PRAGMA table_info(events)")}
        with db:
            if mode == "ro":
                # The connection context alone does not start a transaction for SELECTs.
                # Keep queue counts, the cursor, and attention rows in one read snapshot.
                db.execute("BEGIN")
            if args.retry or args.discard:
                if __package__:
                    from .outbox import expire_inflight
                else:  # Standalone diagnostics.py without a Hermes installation.
                    from outbox import expire_inflight

                db.execute("BEGIN IMMEDIATE")
                event = args.retry or args.discard
                # A dormant binding has no worker to expire an interrupted request.
                if "claim_token" in columns:
                    expire_inflight(db, event, by_id=True)
                allowed = ("pending", "failed", "uncertain")
                row = db.execute("SELECT * FROM events WHERE id=?", (event,)).fetchone()
                if row is None or row["state"] not in allowed:
                    parser.error("Event not found or state does not allow this operation")
                kind = (
                    row["failure_kind"]
                    if "failure_kind" in columns
                    else {"connection_failed": "not_sent", "rate_limited": "rejected"}.get(
                        row["error"], ""
                    )
                )
                safe = row["state"] != "uncertain" and kind in {"not_sent", "rejected"}
                if args.retry and not safe and not args.acknowledge_duplicate_risk:
                    parser.error(
                        "Retry can duplicate a remotely committed write. Inspect Cloud "
                        "first, then pass --acknowledge-duplicate-risk."
                    )
                extra = ", claim_token='', next_attempt_at=0" if "claim_token" in columns else ""
                if args.retry:
                    db.execute(
                        "UPDATE events SET state='pending', attempts=0, error='manual_retry' "
                        + extra
                        + " WHERE id=?",
                        (event,),
                    )
                else:
                    db.execute(
                        "UPDATE events SET state='discarded', payload='', error='manual_discard' "
                        + extra
                        + " WHERE id=?",
                        (event,),
                    )
            queue = [
                dict(r)
                for r in db.execute(
                    "SELECT binding, state, COUNT(*) count FROM events GROUP BY binding, state"
                )
            ]
            # Keep a stable position even when the cursor event is completed or discarded.
            cursor = ()
            if args.after is not None:
                anchor = db.execute(
                    "SELECT created, rowid FROM events WHERE id=?", (args.after,)
                ).fetchone()
                if anchor is None:
                    parser.error("Cursor event not found")
                cursor = tuple(anchor)
            attention = [
                dict(r)
                for r in db.execute(
                    "SELECT id, binding, state, attempts, error, created"
                    + (", next_attempt_at, failure_kind" if "next_attempt_at" in columns else "")
                    + " FROM events "
                    "WHERE state NOT IN ('done', 'discarded') "
                    + ("AND (created, rowid) > (?, ?) " if cursor else "")
                    + "ORDER BY created, rowid LIMIT ?",
                    (*cursor, PAGE_SIZE + 1),
                )
            ]
        result = {"queue": queue, "needs_attention": attention[:PAGE_SIZE]}
        if len(attention) > PAGE_SIZE:
            result["next_after"] = attention[PAGE_SIZE - 1]["id"]
        print(json.dumps(result, indent=2))
    finally:
        db.close()


if __name__ == "__main__":
    main()
