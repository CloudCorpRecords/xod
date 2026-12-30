"""Mail selection after a restart, with no browser or inference required."""
import os
import sys
import tempfile
from pathlib import Path


def run():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as root:
        os.environ.update(XOD_DATA_DIR=root, XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off",
                          PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
        sys.path.insert(0, os.getenv("XOD_BENCH_BACKEND", str(Path(__file__).resolve().parents[2])))
        from app import paths
        paths.DEV_ENV_PATH = Path(root)/"absent.env"
        from app.services import activity, browser_signin as signin, mail_results as mail, storage
        storage.init_db()
        found=[(1,"Night bus survey East",("id","a","east@example.test")),
               (2,"Night bus survey West",("id","b","west@example.test"))]
        goal="Search my email signed in as riley@example.test for a survey about night bus. Open it."
        assert mail.topic_number(found,"night bus") is None
        assert mail.topic_number(found,"west")==2
        assert mail.topic_number(found,"wes") is None
        for case in ("ordinal","sender","topic","continue","ambiguous","changed goal","other chat",
                     "unrelated turn","expired","cleared","wrong tool","extra result","negative","unrelated follow-up"):
            owner=storage.create_session(case)["id"]
            activity.origin.set("chat:"+owner)
            first=storage.add_message(owner,"user",goal)
            activity.chat_turn.set(first["id"])
            signin.remember_account(dict(previous=dict(chat_owner=owner,goal=goal),instance="chrome",
                target=(9222,"tab",None,"riley@example.test"),url="https://mail.google.com/",
                form="stamp",write_attempted=False))
            if case=="cleared":
                from contextlib import closing
                with closing(storage.get_db_connection()) as db,db:
                    db.execute("DELETE FROM chat_chrome_wait WHERE session_id=?",(owner,))
            info=mail.pending(found,"a"*64)
            if case=="expired":
                info["time"]-=601
            result=dict(chat_owner=owner if case!="other chat" else "other",status="needs_input",
                        goal=goal if case!="changed goal" else "different",mail_results=info,mail_turn=first["id"],
                        account_return=True,final_answer=mail.question(found))
            event=dict(type="tool_result", name="other" if case=="wrong tool" else "browser_run_mission",data=result)
            storage.add_message(owner,"assistant",result["final_answer"],tool_events=[event]*(2 if case=="extra result" else 1))
            if case in ("continue","ambiguous","unrelated turn"):
                query={"continue":"okay, continue","ambiguous":"the one about night bus","unrelated turn":"how are you?"}[case]
                activity.chat_turn.set(storage.add_message(owner,"user",query)["id"])
                if case!="unrelated turn":
                    assert mail.needs_reminder(query,signin.waiting_mail()["previous"])
                storage.add_message(owner,"assistant",mail.reminder(2))
            query={"topic":"the west one","sender":"from west@example.test","negative":"do not continue",
                   "unrelated follow-up":"read the news"}.get(case,"the second one")
            activity.chat_turn.set(storage.add_message(owner,"user",query)["id"])
            saved=signin.waiting_mail()
            if case in ("ordinal","sender","topic","continue","ambiguous","expired","cleared"):
                prior=saved["previous"]
                assert not mail.needs_reminder(query,prior)
                choice=mail.reply(query,prior)
                if case in ("expired","cleared"):
                    assert choice=={}
                elif case=="topic":
                    assert choice["topic"]=="west"
                else:
                    assert choice["number"]==2
            else:
                assert saved is None
            print("PASS",case)


if __name__=="__main__":
    run()
