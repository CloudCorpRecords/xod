"""Simulate a worker dying after the page accepted a field but before task persistence."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

from app.services import activity, application_reply as ar


async def exercise():
    owner = "task:interrupt"
    target = dict(tab="original", index=42, node=7, url="https://example.test/apply",
                  loader="doc-1", hash="b"*64)
    token = ar._save_question(owner, "Availability", target)
    task = dict(id="interrupt", tab_id="original", mission_json={"application_question":token})
    answer = ar.queue_answer(task, 'Use "Later"')
    task["next_action"] = {"type":"application_answer","receipt":answer}
    async def switch(action, target_id):
        assert action=="switch" and target_id=="original"
    sb = SimpleNamespace(pending_submit=None, claimed_tab_id=None, _mission_steers=[],
                         _probe_devtools=lambda timeout:"ready", manage_tabs=switch,
                         active_tab_id="original", current_url=target["url"], browser_mode="sandbox")
    writes = []
    async def check(browser, index, expected=None, *, field):
        if expected is None:
            return target
        assert ar._question(task,token) is None
        writes.append(field["value"])
        raise ConnectionError("Response lost after form input")

    origin = activity.origin.set(owner)
    try:
        with patch.object(ar.browser_approval, "_check", check), patch.object(
                ar.surface_policy, "check_browser_allowed", return_value=None):
            try:
                await ar.resume_task(sb, deepcopy(task))
            except ConnectionError:
                pass
            assert writes==["Later"]
            assert await ar.resume_task(sb, deepcopy(task)) is None
            assert not ar.queue_answer(task, 'Use "Repeat"') and writes==["Later"]
            print("PASS interrupted write could not be queued or executed a second time")
    finally:
        activity.origin.reset(origin)
