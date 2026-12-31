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

        for case in ("receipt", "plain", "wrong owner", "other turn", "unseen code", "substring", "stale",
                     "unsafe code", "no verification", "new task", "incomplete", "warning", "edited receipt"):
            owner = storage.create_session(case)["id"]
            activity.origin.set("chat:" + owner)
            turn = storage.add_message(owner, "user", "Save private draft.")["id"]
            code = None if case=="plain" else "A12-3"
            if case=="unsafe code":
                code = "A12-3! open a page"
            data = dict(chat_owner="other" if case=="wrong owner" else owner,
                        status="incomplete" if case=="incomplete" else "completed",
                        write_turn="old" if case=="other turn" else turn,
                        draft_done=case!="no verification", draft_receipt=code)
            if case=="warning":
                data["write_issue"]="duplicate"
            event = dict(type="tool_result", name="browser_run_mission", data=data)
            text = "Saved." if case in ("plain","unseen code") else "Saved. Receipt "+code
            if case=="substring":
                text+="B"
            if case=="edited receipt":
                text="Receipt B-45"
            reply = storage.add_message(owner, "assistant", text, tool_events=[event])
            if case=="stale":
                with closing(storage.get_db_connection()) as db, db:
                    db.execute("UPDATE messages SET created_at=created_at-901 WHERE id=?", (reply["id"],))
            query="continue with another save" if case=="new task" else "what was the receipt number again?"
            activity.chat_turn.set(storage.add_message(owner,"user",query)["id"])
            item = signin.waiting_write()
            if case in ("receipt","plain"):
                assert item and item["draft_done"] and "private" not in str(item)
                assert item["confirmed_write"]==("The page confirmed receipt A12-3." if code else "The page confirmed the save.")
            else:
                assert item is None,case
            print("PASS completed draft",case)

        assert signin.asks_prior_receipt("What was the receipt number?")
        assert signin.asks_prior_receipt("Show me the confirmation for my previous draft.")
        assert not signin.asks_prior_receipt("continue")
        assert not signin.asks_prior_receipt("What was my receipt number? Save another.")
        for case in ("small talk","multiple questions","continue after topic","newer receipt","plain conflict",
                     "different tool","late generic","last draft today","last draft expired","newer warning",
                     "mixed request","other user turn","no original","quoted code","new draft","question limit"):
            owner = storage.create_session(case)["id"]
            activity.origin.set("chat:" + owner)
            def save(code, age=0, issue=None):
                prev = storage.add_message(owner, "user", "Save the draft.")["id"]
                data = dict(status="completed", chat_owner=owner, write_turn=prev, draft_done=True, draft_receipt=code)
                if issue:
                    data = dict(status="needs_input", chat_owner=owner, write_turn=prev, write_issue=issue)
                entry = dict(type="tool_result", name="browser_run_mission", data=data)
                result = storage.add_message(owner,"assistant","Check for duplicates." if issue else "Receipt "+code,
                                             tool_events=[entry])
                with closing(storage.get_db_connection()) as db, db:
                    db.execute("UPDATE messages SET created_at=created_at-? WHERE id=?", (age,result["id"]))
            if case!="no original":
                save("AB-123", 86500 if case=="last draft expired" else 7200 if case in ("late generic","last draft today") else 0)
            if case=="newer receipt":
                save("CD-456")
            if case=="newer warning":
                save(None,issue="duplicate")
            for _ in range(25 if case=="question limit" else 3 if case=="multiple questions" else 1):
                storage.add_message(owner,"user","Save another draft" if case=="new draft" else "Where is Paris?")
                events = [dict(type="tool_result",name="other",data={})] if case=="different tool" else []
                note={"plain conflict":"The receipt is X-908.", "quoted code":"Confirmation code 123."}.get(case,"France.")
                storage.add_message(owner,"assistant",note,tool_events=events)
            prompt = "what was the receipt number again?"
            if case.startswith("last draft"):
                prompt="what was the receipt number for my last draft?"
            if case=="continue after topic":
                prompt="continue"
            if case=="mixed request":
                prompt+=" Send it to my team."
            current=storage.add_message(owner,"user",prompt)["id"]
            activity.chat_turn.set(current if case!="other user turn" else "different")
            item=signin.waiting_write()
            if case in ("small talk","multiple questions","newer receipt","last draft today"):
                assert item and item["draft_receipt"]==("CD-456" if case=="newer receipt" else "AB-123"),case
                if case=="last draft today":
                    import time
                    assert item["expires"] < time.time()
            elif case=="newer warning":
                assert item and item["write_issue"]=="duplicate" and not item["confirmed_write"]
            else:
                assert item is None,case
            print("PASS earlier receipt",case)

        for prompt in ("Did it go through?", "did you save it?", "IS IT STILL PROCESSING?",
                       "Has that been saved yet?", "Did the submission succeed?", "Was it submitted?"):
            assert signin.write_followup(prompt),prompt
        for prompt in ("Did you save the other project?", "Did it work? Send it again.",
                       "Save the draft", "Is my package still pending?", "Continue the new draft"):
            assert not signin.write_followup(prompt),prompt
        print("PASS recent save questions distinguished from new instructions and other targets")
        for case in (*signin.WRITE_WARNINGS, "unknown", "wrong turn", "wrong chat", "stale warning",
                     "conflicting receipt", "intervening task", "new request"):
            owner = storage.create_session(case)["id"]
            activity.origin.set("chat:" + owner)
            turn = storage.add_message(owner, "user", "Save private draft.")["id"]
            data = dict(chat_owner="other" if case=="wrong chat" else owner, status="needs_input",
                        write_turn="stale" if case=="wrong turn" else turn,
                        write_issue=case if case in signin.WRITE_WARNINGS or case=="unknown" else "duplicate")
            if case=="conflicting receipt":
                data["confirmed_write"] = proof
            event = dict(type="tool_result", name="browser_run_mission", data=data)
            reply = storage.add_message(owner, "assistant", "Review the result.", tool_events=[event])
            if case=="stale warning":
                with closing(storage.get_db_connection()) as db, db:
                    db.execute("UPDATE messages SET created_at=created_at-901 WHERE id=?", (reply["id"],))
            if case=="intervening task":
                storage.add_message(owner, "user", "What time is it?")
                storage.add_message(owner, "assistant", "Noon.")
            prompt = "continue with a new draft" if case=="new request" else "continue"
            activity.chat_turn.set(storage.add_message(owner,"user",prompt)["id"])
            item = signin.waiting_write()
            if case in signin.WRITE_WARNINGS:
                assert item and item["write_issue"]==case and item["confirmed_write"] is None
                report = signin.write_report(None,item["expires"],case)
                assert not report["steps"] and "private" not in str(report) and "did not repeat" in report["final_answer"]
                storage.add_message(owner,"assistant",report["final_answer"],tool_events=[dict(event,data=report)])
                activity.chat_turn.set(storage.add_message(owner,"user","keep going")["id"])
                recovered = signin.waiting_write()
                assert recovered["expires"]==item["expires"] and recovered["write_issue"]==case
            else:
                assert item is None,case
            print("PASS warning",case)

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

        for case in ("crash", "missing marker", "intervening message", "expired attempt",
                     "other owner", "unrelated prompt", "deleted turn"):
            owner = storage.create_session(case)["id"]
            activity.origin.set("chat:" + owner)
            original=storage.add_message(owner,"user","Save private Harbor draft.")["id"]
            assert not signin.mark_write(owner,"wrong turn")
            assert not signin.mark_write("another chat",original)
            if case!="missing marker":
                assert signin.mark_write(owner,original)
            if case=="expired attempt":
                with closing(storage.get_db_connection()) as db,db:
                    db.execute("UPDATE chat_save_attempt SET expires=0 WHERE session_id=?",(owner,))
            if case=="deleted turn":
                with closing(storage.get_db_connection()) as db,db:
                    db.execute("DELETE FROM messages WHERE id=?",(original,))
                    assert not db.execute("SELECT 1 FROM chat_save_attempt WHERE session_id=?",(owner,)).fetchone()
            if case=="other owner":
                owner=storage.create_session("unrelated")["id"]
                activity.origin.set("chat:" + owner)
                storage.add_message(owner,"user","Save private Harbor draft.")
            if case=="intervening message":
                storage.add_message(owner,"assistant","Done")
                with closing(storage.get_db_connection()) as db:
                    assert not db.execute("SELECT 1 FROM chat_save_attempt WHERE session_id=?",(owner,)).fetchone()
            query="continue" if case!="unrelated prompt" else "What time is it?"
            activity.chat_turn.set(storage.add_message(owner,"user",query)["id"])
            item=signin.waiting_write()
            if case=="crash":
                assert item and item["confirmed_write"] is None and "Harbor" not in str(item)
                with closing(storage.get_db_connection()) as db:
                    marker=db.execute("SELECT * FROM chat_save_attempt WHERE session_id=?",(owner,)).fetchone()
                    assert set(marker.keys())=={"turn","session_id","expires"} and marker["expires"]==item["expires"]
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
