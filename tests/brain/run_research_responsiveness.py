"""Regression checks for event-loop stalls during research and mission polling."""
import asyncio
import threading
from unittest.mock import patch
from run_web_watch import tmp, chat_work
from app.services import missions,web_research

async def test():
    loop_thread = threading.get_ident()
    calls = []

    def wait_on_disk(*args, **kwargs):
        calls.append(threading.get_ident())
        ready.set()
        if not resume.wait(3):
            raise TimeoutError("event loop blocked by synchronous polling")
        return []

    async def exercise(coro):
        task = asyncio.create_task(coro)
        try:
            for _ in range(500):
                if ready.is_set():
                    break
                await asyncio.sleep(.005)
            assert ready.is_set() and calls[-1] != loop_thread
        finally:
            resume.set()
        return task

    ready,resume=threading.Event(),threading.Event()
    with patch.object(missions,"_missions_needing_drive",wait_on_disk), patch.object(chat_work,"recover",lambda:None):
        task=await exercise(missions._driver())
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)
    ready,resume=threading.Event(),threading.Event()
    def read(*args):
        wait_on_disk()
        return "saved evidence"
    with patch.object(web_research,"followup",read):
        task=await exercise(chat_work.followup("test","turn","Verify the findings"))
        assert await task=="saved evidence"
    print("PASS event loop can answer during slow mission scans and evidence lookups")

asyncio.run(test())
