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
    from app.services import browser_sandbox as browser
    from unittest.mock import AsyncMock
    import tempfile
    with tempfile.TemporaryDirectory() as profile:
        service=browser.BrowserSandboxService(port=40200,data_dir=profile,fresh_profile=True)
        with patch.object(service,"_probe_devtools",return_value="refused"), \
             patch.object(service,"_get_chrome_path",return_value="unused"), \
             patch.object(service,"_wait_for_devtools",AsyncMock(return_value=True)), \
             patch.object(browser,"_end_with_xod"),patch.object(browser.subprocess,"Popen"), \
             patch.object(browser,"_kill_own_browser",return_value=0) as scan:
            await service.ensure_browser_running()
            scan.assert_not_called()
            service.proc=None
            await service.ensure_browser_running()
            scan.assert_called_once_with(data_dir=profile,port=40200)
    print("PASS skip process scan only for first launch of new temporary profile")
    print("PASS event loop can answer during slow mission scans and evidence lookups")

asyncio.run(test())

def test_census_fairness():
    from app.services import computer_health as health
    records = [object() for _ in range(6)]
    for platform in ("win32","darwin"):
        with patch.object(health.psutil,"process_iter",return_value=iter(records)) as scan, \
             patch.object(health.sys,"platform",platform), \
             patch.object(health.time,"monotonic",side_effect=[n*.02 for n in range(20)]), \
             patch.object(health.time,"sleep") as pause:
            assert list(health._census_processes()) == records
            assert scan.call_args.args[0] == ["pid","ppid","name","cmdline","create_time","memory_info","cpu_times"]
            assert pause.call_count == (len(records) if platform=="win32" else 0)
    print("PASS Windows scan yields without dropping records or changing non-Windows scans")

test_census_fairness()
