"""Fresh process for the practice-site sign-in test. Never receives demo credentials."""
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import sys
import httpx

sys.path.insert(0,os.environ.get("XOD_BENCH_BACKEND",str(Path(__file__).resolve().parents[2])))


async def exercise():
    msg=json.load(sys.stdin)
    assert os.environ["XOD_DATA_DIR"]==msg["root"]
    from app import main
    from app.services import browser_sandbox as bs,storage,run_mode,llm
    assert Path(bs.__file__).resolve().parents[2]==Path(sys.path[0]).resolve()
    print("Replacement backend",bs.__file__,flush=True)
    run_mode.desktop_state(True)
    storage.init_db()
    sb=bs.BrowserSandboxService(port=msg["port"],data_dir=msg["folder"])
    bs.browser_sandbox_service=sb
    bs.load_user_profile=lambda: {}
    bs.credential_vault.describe_login=lambda *args: None
    attempts=[]
    async def reject(**kwargs):
        attempts.append(True)
        raise AssertionError("Unexpected inference during sign-in handoff")
    llm.llm_service.chat_completion=reject
    sb.active_tab_id=msg["decoy"]
    assert not sb.latest_mission and not getattr(sb,"_signin_return",None)
    if msg.get("interleaved"):
        other = storage.create_session("Other chat")["id"]
        sb.latest_mission = dict(chat_owner=other, status="completed", goal="Read another page")
    reply = "I'm signed in now" if msg.get("terse") else "I'm signed in now, continue"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url="http://127.0.0.1") as client:
        response=await asyncio.wait_for(client.post("/api/chat",json={"session_id":msg["sid"],
            "messages":[{"role":"user","content":reply}]}),60)
        response.raise_for_status()
    last=storage.get_session_messages(msg["sid"])[-1]["content"]
    assert not attempts and not sb.claimed_tab_id
    if msg["changed"]:
        assert "original tab" in last and sb.active_tab_id!=msg["tab"],last[:140]
        print("PASS changed destination rejected after restart")
        return
    assert sb.active_tab_id==msg["tab"] and sb.current_url=="https://the-internet.herokuapp.com/secure",last[:140]
    assert "secure area" in last.lower() and sb.latest_mission["status"]=="completed"
    with closing(storage.get_db_connection()) as db:
        assert not db.execute("SELECT 1 FROM chat_signin_wait WHERE session_id=?", (msg["sid"],)).fetchone()
    print("PASS replacement backend resumed signed-in tab, read protected heading and consumed checkpoint")


if __name__=="__main__":
    asyncio.run(exercise())
