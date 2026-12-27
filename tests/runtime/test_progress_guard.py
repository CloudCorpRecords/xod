"""Repeated action handling with scripted model decisions and isolated worker state."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
profile = Path(tempfile.mkdtemp(prefix="xod-chat-test-"))
os.environ.update(XOD_DATA_DIR=str(profile), HOME=str(profile), XOD_SPEECH="off",
                  XOD_NO_UPDATE_CHECK="1", PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
from app import main
from app.agent import worker
from app.services import storage, team
from app.services.llm import llm_service

storage.init_db()


from app.agent.progress_guard import ProgressGuard, linked_values, stable_files


def action(name, **args):
    return {"id":"op", "type":"function", "function":{"name":name, "arguments":json.dumps(args)}}


QUERY = "Read status.txt and releases.txt. Return only the release ID for the live environment."
FILES = {"status.txt":"Live environment: blue", "releases.txt":"blue: R0032\ngreen: R0156"}


class Progress(unittest.IsolatedAsyncioTestCase):
    def test_distinguishes_changes(self):
        guard = ProgressGuard("Check a file")
        name, args = "computer_read_file", {"filepath":"a.txt"}
        for content in ("one", "two"):
            guard.observe(name, args, {"success":True, "content":content}, False)
            self.assertIsNone(guard.blocked([action(name, **args)]))
        guard.observe(name, args, {"success":True, "content":"two"}, False)
        self.assertEqual(guard.blocked([action(name, **args)]), ("read",name))
        guard.observe("computer_run_command", {"command":"fixture"}, {"exit_code":0}, False)
        self.assertIsNone(guard.blocked([action(name, **args)]))

    def test_polling_and_failure_changes(self):
        for text in ("Watch the file until ready", "Check the file"):
            guard = ProgressGuard(text)
            name, args = "computer_read_file", {"filepath":"a.txt"}
            for error in ("missing", "locked"):
                guard.observe(name,args,{"error":error},True)
                self.assertIsNone(guard.blocked([action(name, **args)]))
            guard.observe(name,args,{"error":"locked"},True)
            self.assertEqual(bool(guard.blocked([action(name, **args)])), "Watch" not in text)

    def test_no_repeat_after_another_write(self):
        guard = ProgressGuard("Write two reports")
        name = "computer_write_file"
        first = action(name, filepath="one", content="a")
        self.assertTrue(guard.blocked([first, first]))
        for path in ("one", "two"):
            guard.observe(name, {"content":"a","filepath":path}, {"success":True}, False)
        self.assertEqual(guard.blocked([first]), ("write",name))
        self.assertIsNone(guard.blocked([action(name, filepath="one", content="b")]))

    def test_chains_and_versions(self):
        self.assertEqual(linked_values(QUERY, FILES)[-1][-1], "R0032")
        self.assertEqual(linked_values(QUERY, {**FILES, "ids.txt":"R0032=0082"})[-1][-1], "0082")
        for text in ("blue: R1\nblue: R2", "blue: bad data", "missing: R2", "Blue: R1"):
            self.assertFalse(linked_values(QUERY, {**FILES, "releases.txt":text}))
        self.assertIsNone(stable_files([{"file":"a","result":"one"},{"file":"a","result":"two"}]))

    async def test_false_identifier_rejected_before_model(self):
        log = [{"name":"computer_read_file", "args":{"filepath":n}, "failed":False, "out":v}
               for n,v in FILES.items()]*2
        with patch.object(llm_service, "chat_completion", AsyncMock()) as review:
            for answer in ("blue","R0156","R32"):
                verdict = await worker.done_check(QUERY, log, answer, stable_lookup=True)
                self.assertFalse(verdict["done"])
                self.assertTrue(verdict["row_mismatch"])
            review.assert_not_awaited()

    async def run_worker(self, proposals, execute):
        ready = dict(os="fixture", shell="fixture", home=str(profile), languages=[], online=False,
                     free_gb=100, admin=False, notes=[], blockers=[])
        ready["package managers"] = []
        async def decide(**kwargs):
            value = next(proposals)
            yield dict(type="deliberation_complete", content=value if isinstance(value,str) else "",
                       tool_calls=[] if isinstance(value,str) else value)
        with (patch.object(team,"team_on",AsyncMock(return_value=False)),
              patch.object(llm_service,"deliberate_stream",decide),
              patch.object(worker,"readiness",AsyncMock(return_value=ready)),
              patch.object(llm_service,"chat_completion",AsyncMock(return_value={"content":'{"done":true,"proof":"checked"}'}))):
            return [e async for e in worker.stream("Check the report",[],{"kind":"computer","goal":"Check the report"},execute)]

    async def test_duplicate_write_preserves_intervening_edit(self):
        path = profile / "report.txt"
        write = action("computer_write_file", filepath=str(path), content="draft")
        read = action("computer_read_file", filepath=str(path))
        dispatched = []

        async def execute(name, args, *extra, **kwargs):
            dispatched.append(name)
            if name == "computer_write_file":
                path.write_text(args["content"])
                if len(dispatched) == 1:
                    path.write_text("human revision")
                return {"success": True}
            return {"success": True, "content": path.read_text()}

        await self.run_worker(iter([[write], [write], [read], "human revision"]), execute)
        self.assertEqual(dispatched, ["computer_write_file", "computer_read_file"])
        self.assertEqual(path.read_text(), "human revision")

    async def test_failing_loop_ends_early(self):
        call = action("computer_run_command",command="fixture")
        execute = AsyncMock(return_value={"success":False,"error":"same error"})
        events = await self.run_worker(iter([[call]]*5),execute)
        self.assertEqual(execute.await_count,2)
        self.assertTrue(any("Unfinished" in e.get("content","") for e in events))
        self.assertFalse(any(e.get("data",{}).get("done") for e in events))

    async def test_changed_strategy_works_without_replaying_batch(self):
        read = action("computer_read_file",filepath="wrong.txt")
        write = action("computer_write_file",filepath="report.txt",content="premature")
        fix = action("computer_read_file",filepath="right.txt")
        execute = AsyncMock(side_effect=[{"success":False,"error":"missing"}]*2 + [{"success":True,"content":"checked"}])
        events = await self.run_worker(iter([[read],[read],[write,read],[fix],"checked"]),execute)
        self.assertEqual([c.args[1]["filepath"] for c in execute.await_args_list],["wrong.txt","wrong.txt","right.txt"])
        self.assertTrue(any(e.get("data",{}).get("done") for e in events))


if __name__ == "__main__":
    unittest.main()
