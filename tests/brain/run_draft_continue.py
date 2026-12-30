"""Verify short replies against the chat database without running a model."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from contextlib import closing


def main(root):
    os.environ.update(XOD_DATA_DIR=root, XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off")
    sys.path.insert(0, os.environ.get("XOD_BENCH_BACKEND", str(Path(__file__).resolve().parents[2])))
    from app.services import activity, storage, browser_draft
    storage.init_db()
    sid = storage.create_session()["id"]
    other = storage.create_session()["id"]
    activity.origin.set("chat:" + sid)
    goal = "Fill my draft. Do not submit."
    prior = storage.add_message(sid, "user", goal)["id"]
    storage.add_message(sid, "assistant", "Interrupted after one field.")
    with closing(storage.get_db_connection()) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS browser_draft(session TEXT PRIMARY KEY,tab TEXT,receipt TEXT)")
        def save(ts):
            db.execute("INSERT OR REPLACE INTO browser_draft VALUES(?,?,?)",
                       (sid, "tab", json.dumps(dict(turn=prior, ts=ts))))
            db.commit()
        save(time.time())
        current = storage.add_message(sid, "user", "continue")["id"]
        activity.chat_turn.set(current)
        assert browser_draft.immediate_resume()["goal"] == goal
        activity.origin.set("chat:" + other)
        assert not browser_draft.immediate_resume()
        activity.origin.set("chat:" + sid)
        save(time.time() - browser_draft.TTL - 1)
        assert not browser_draft.immediate_resume()
        save(time.time())
        db.execute("UPDATE messages SET content='continue and submit' WHERE id=?", (current,))
        db.commit()
        assert not browser_draft.immediate_resume()
        db.execute("UPDATE messages SET content='continue' WHERE id=?", (current,))
        db.commit()
        storage.add_message(sid, "user", "Plan a trip instead")
        assert not browser_draft.immediate_resume()
        activity.chat_turn.set(storage.add_message(sid, "user", "continue")["id"])
        assert not browser_draft.immediate_resume()
        assert browser_draft.load()["goal"] == goal
    print("PASS next request, other chat, expiry, extended request, superseded turn and changed topic")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        main(root)
