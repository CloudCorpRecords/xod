"""Stopping an SSE browser stream must stop its work and abandon its own queue slot."""
import asyncio
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.environ.get("XOD_BENCH_BACKEND", str(Path(__file__).resolve().parents[2])))
tmp = tempfile.TemporaryDirectory()
os.environ.update(XOD_DATA_DIR=tmp.name, HOME=tmp.name, XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
from app.services import activity, browser_sandbox as bs, resources, storage
from app.agent.researcher import AgenticResearcher

storage.init_db()


class Stop(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.owner = "chat:" + storage.create_session()["id"]
        activity.origin.set(self.owner)
        self.addCleanup(resources.release_holder, self.owner)
        self.sb = bs.BrowserSandboxService(port=0, data_dir=tmp.name + "/test")
        swap = patch.object(bs, "browser_sandbox_service", self.sb)
        swap.start()
        self.addCleanup(swap.stop)
        self.entered = asyncio.Event()
        self.resume = asyncio.Event()
        self.actions = []

        async def stall(goal, *args):
            self.sb.latest_mission = dict(goal=goal, status="running", mission_id="test", now="Thinking", chat_owner=self.owner[5:])
            self.entered.set()
            await self.resume.wait()
            self.actions.append("click")

        self.sb._run_browser_mission_unlocked = stall

    async def start(self):
        stream = AgenticResearcher()._stream_browser_mission("inspect page", "current", False, 4, False)
        for kind in ("plan", "plan_step", "tool_call"):
            self.assertEqual((await anext(stream))["type"], kind)
        return stream

    async def check_stopped(self):
        self.resume.set()
        await asyncio.sleep(0)
        self.assertEqual(self.actions, [])
        self.assertFalse(self.sb.mission_busy)
        self.assertEqual(self.sb.latest_mission["status"], "cancelled")
        next_claim = resources.acquire("browser", "chat:next")
        self.addCleanup(resources.release_holder, "chat:next")
        self.assertTrue(next_claim["granted"])

    async def test_close_at_status(self):
        stream = await self.start()
        self.assertEqual((await anext(stream))["content"], "Thinking")
        await stream.aclose()
        await self.check_stopped()

    async def test_cancel_during_model(self):
        stream = await self.start()
        read = asyncio.create_task(anext(stream))
        await asyncio.wait_for(self.entered.wait(), 3)
        read.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await read
        await self.check_stopped()

    async def test_disconnect_while_sending_chunk(self):
        from app.main import _ChatResponse, _counted
        from contextlib import aclosing

        async def chunks():
            async with aclosing(await self.start()) as stream:
                async for event in stream:
                    yield event["content"]

        async def send(message):
            if message.get("body") == b"Thinking":
                raise OSError("disconnected")

        response = _ChatResponse(_counted(chunks()))
        with self.assertRaises(OSError):
            await response.stream_response(send)
        await self.check_stopped()

    async def test_existing_chat_grant_survives(self):
        prior = resources.acquire("browser", self.owner)
        stream = await self.start()
        await anext(stream)
        await stream.aclose()
        self.assertEqual(resources.status("browser")[0]["holders"][0]["id"], prior["claim_id"])
        self.assertFalse(self.sb.mission_busy)

    async def test_cancel_waiting_for_another_chat(self):
        prior = resources.acquire("browser", "other")
        self.addCleanup(resources.release_holder, "other")
        stream = await self.start()
        await anext(stream)
        read = asyncio.create_task(anext(stream))
        await asyncio.sleep(0.05)
        read.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await read
        self.assertFalse(resources.status("browser")[0]["queue"])
        resources.release(prior["claim_id"])
        self.assertFalse(resources.status("browser")[0]["holders"])

    async def test_stale_approval_does_not_block_next_chat(self):
        stream = AgenticResearcher()._stream_browser_mission(
            "submit form", "current", True, 4, True, approval={"approval_token":"expired"})
        events = [event async for event in stream]
        self.assertTrue(any(e["type"]=="content" for e in events))
        self.assertFalse(self.entered.is_set())
        self.assertEqual(resources.status("browser")[0]["holders"], [])

    async def test_approval_cannot_release_borrowed_grant(self):
        prior = resources.acquire("browser", self.owner)
        pending = {"approval_token":"test", "chat_owner":self.owner[5:]}
        async def staged(**kwargs):
            if not kwargs["allow_submit"]:
                self.sb.pending_submit = pending
                return dict(status="needs_confirmation", steps=[])
            return dict(status="completed", steps=[])
        self.sb.run_browser_mission = staged
        for approve in (False, True):
            stream = AgenticResearcher()._stream_browser_mission(
                "submit form", "current", approve, 4, approve, approval=pending if approve else None)
            async for _ in stream:
                pass
            self.assertNotIn("_mission_claim", pending)
            self.assertEqual(resources.status("browser")[0]["holders"][0]["id"], prior["claim_id"])

    async def test_close_in_queue(self):
        other = resources.acquire("browser", "other")
        self.addCleanup(resources.release_holder, "other")
        stream = await self.start()
        self.assertIn("Waiting", (await anext(stream))["content"])
        await stream.aclose()
        state = resources.status("browser")[0]
        self.assertEqual(state["queue"], [])
        self.assertEqual(state["holders"][0]["id"], other["claim_id"])


if __name__ == "__main__":
    unittest.main()
