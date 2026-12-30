"""A new isolated chat backend, reusing only the fixture's running Chrome and DB."""
import asyncio
import json
import os
from pathlib import Path
import sys
import httpx

sys.path.insert(0,os.environ.get("XOD_BENCH_BACKEND",str(Path(__file__).resolve().parents[2])))


async def run():
    msg=json.load(sys.stdin)
    assert os.environ["XOD_DATA_DIR"]==msg["root"]
    from app import main
    from app.services import browser_sandbox as bs,storage,run_mode,application_reply as reply,llm
    storage.init_db()
    run_mode.desktop_state(True)
    sb=bs.BrowserSandboxService(port=msg["port"],data_dir=str(Path(msg["root"])/"chrome"))
    bs.browser_sandbox_service=sb
    bs.load_user_profile=lambda: {}
    attempts=[]
    async def reject(**kwargs):
        attempts.append(kwargs.get("task"))
        raise AssertionError("Do not send a field answer to inference")
    llm.llm_service.chat_completion=reject
    sid=msg["sid"]
    owner="chat:"+sid
    old=reply._saved_chat(owner)
    assert old and old["tab"]!=msg["decoy"] and not sb.latest_mission
    sb.active_tab_id=msg["decoy"]
    assert not getattr(sb,"application_question",None)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url="http://127.0.0.1") as client:
        res=await asyncio.wait_for(client.post("/api/chat",json={"session_id":sid,
             "messages":[{"role":"user","content":msg["answer"]}]}),40)
        res.raise_for_status()
    assert not attempts,attempts
    answer=storage.get_session_messages(sid)[-1]["content"]
    assert "memory_pending" not in res.text and msg["answer"] not in answer
    if msg["reject"]:
        assert "original field" in answer,answer[:150]
        print("PASS replacement backend rejected changed draft")
        return
    if msg["invalid"]:
        assert "valid date" in answer and "2030-01-01" in answer and "2030-12-31" in answer,answer[:150]
    else:
        assert "same draft" in answer,answer[:150]
    assert sb.active_tab_id==old["tab"]
    assert not reply._claim_answer(owner,old["token"])
    saved=reply._saved_chat(owner)
    if msg["last"]:
        assert not saved
    else:
        assert saved and saved["token"]!=old["token"]
    print("PASS new backend selected original tab, consumed one receipt and used no inference")


if __name__=="__main__":
    asyncio.run(run())
