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

        for case in ("unverified", "unverified stale", "different chat", "unverified edited",
                     "contradictory", "unverified sign-in", "unverified other task", "missing flag"):
            owner = storage.create_session(case)["id"]
            activity.origin.set("chat:" + owner)
            original = "Save the Harbor draft."
            storage.add_message(owner, "user", original)
            data = dict(chat_owner="other" if case=="different chat" else owner,
                        goal="changed" if case=="unverified edited" else original,
                        account_return=True, status="needs_input", unverified_account_write=case!="missing flag")
            if case=="contradictory":
                data["confirmed_write"] = proof
            if case=="unverified sign-in":
                data["awaiting_signin"] = True
            event = dict(type="tool_result", name="browser_run_mission", data=data)
            reply = storage.add_message(owner, "assistant", "Check your account.", tool_events=[event])
            if case=="unverified stale":
                with closing(storage.get_db_connection()) as db, db:
                    db.execute("UPDATE messages SET created_at=created_at-901 WHERE id=?", (reply["id"],))
            query = "please continue" if case!="unverified other task" else "continue with a different task"
            activity.chat_turn.set(storage.add_message(owner, "user", query)["id"])
            item = signin.waiting_write()
            if case=="unverified":
                assert item and item["confirmed_write"] is None and original not in item["goal"]
                report = signin.write_report(None,item["expires"])
                assert not report["steps"] and "did not repeat" in report["final_answer"]
                storage.add_message(owner, "assistant", report["final_answer"], tool_events=[dict(event,data=report)])
                activity.chat_turn.set(storage.add_message(owner,"user","resume")["id"])
                assert signin.waiting_write()["expires"]==item["expires"]
            else:
                assert item is None,case
            print("PASS",case)

        for case in ("new wording", "old wording", "not a sign-in pause"):
            owner = storage.create_session(case)["id"]
            activity.origin.set("chat:" + owner)
            goal = "Open the project, name it Harbor and save the draft."
            original = storage.add_message(owner, "user", goal)
            activity.chat_turn.set(original["id"])
            signin.remember_account(dict(previous=dict(chat_owner=owner, goal=goal), instance="chrome",
                target=(9222, "tab", None, "test@example.test"), url="https://example.test",
                form="test snapshot", write_attempted=False))
            data = dict(chat_owner=owner, account_return=True, status="needs_input", goal=goal)
            if case!="old wording":
                data["awaiting_signin"] = case=="new wording"
            event = dict(type="tool_result", name="browser_run_mission", data=data)
            answer = ("Sign in again." if case=="new wording" else "Return to the same tab and say Continue within 15 minutes.")
            storage.add_message(owner, "assistant", answer, tool_events=[event])
            activity.chat_turn.set(storage.add_message(owner, "user", "continue")["id"])
            item = signin.waiting_account()
            if case=="not a sign-in pause":
                assert item is None
            else:
                assert item and item["goal"]==goal
            print("PASS", case)


if __name__ == "__main__":
    run()
