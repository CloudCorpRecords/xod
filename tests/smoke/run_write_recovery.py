"""Verify chat-bound receipt recovery without a model, browser or personal data."""
import os
import sys
import tempfile
from contextlib import closing
from pathlib import Path


def run():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as root:
        os.environ.update(XOD_DATA_DIR=root, XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                          PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
        sys.path.insert(0, os.getenv("XOD_BENCH_BACKEND", str(Path(__file__).resolve().parents[2])))
        from app import paths
        paths.DEV_ENV_PATH = Path(root) / "absent.env"
        from app.services import activity, browser_signin as signin, storage
        storage.init_db()
        proof = "The page confirmed receipt R-123."
        for case in ("valid", "other chat", "changed goal", "missing receipt", "wrong tool",
                     "another turn", "expired", "wrong user turn", "completed", "plain text"):
            owner = storage.create_session(case)["id"]
            activity.origin.set("chat:" + owner)
            original = "Save a draft and review the notes."
            storage.add_message(owner, "user", original)
            data = dict(chat_owner="other" if case=="other chat" else owner,
                        status="completed" if case=="completed" else "needs_input",
                        goal="another goal" if case=="changed goal" else original,
                        confirmed_write=proof, account_return=True)
            event = dict(type="tool_result", name="other" if case=="wrong tool" else "browser_run_mission",
                         data=data)
            reply = storage.add_message(owner, "assistant", "missing" if case=="missing receipt" else proof,
                                        tool_events=[] if case=="plain text" else [event])
            if case=="expired":
                with closing(storage.get_db_connection()) as db, db:
                    db.execute("UPDATE messages SET created_at=created_at-901 WHERE id=?", (reply["id"],))
            if case=="another turn":
                storage.add_message(owner, "user", "What's next?")
                storage.add_message(owner, "assistant", proof)
            turn = storage.add_message(owner, "user", "continue")
            activity.chat_turn.set("other" if case=="wrong user turn" else turn["id"])
            result = signin.waiting_write()
            if case=="valid":
                assert result and result["confirmed_write"]==proof and original not in result["goal"]
                report = signin.write_report(proof, result["expires"])
                storage.add_message(owner, "assistant", report["final_answer"], tool_events=[dict(event, data=report)])
                activity.chat_turn.set(storage.add_message(owner, "user", "resume")["id"])
                assert signin.waiting_write()["expires"] == result["expires"]
            else:
                assert result is None, case
            print("PASS", case)


if __name__ == "__main__":
    run()
