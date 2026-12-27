"""Validate file scope and evidence before reporting a Python failure."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.agent.crash_report import question

REQUEST = "Why did this crash? Check crash.log, run.py and order.py."
TRACE = """Traceback (most recent call last):
  File "run.py", line 2, in <module>
    price({})
  File "order.py", line 2, in price
    return row['private_key']
           ~~~^^^^^^^^^^^^^^^
KeyError: 'private_key'
"""


class Diagnosis(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.task = question(REQUEST)
        self.execute = AsyncMock()
        self.read = self.task.bind(self.execute, str(Path(folder.name).resolve()))
        self.task.sources.update({"crash.log": TRACE, "run.py":"from order import price\nprice({})",
                                  "order.py":"def price(row):\n    return row['private_key']"})
        self.review = AsyncMock(return_value={"content":"KeyError"})

    def test_requests(self):
        for text in ("Explain this error using run.py and report.txt",
                     "Can you diagnose the Python traceback in run.py, data.py, records.py and error.log?"):
            self.assertFalse(question(text).error)
        for text in (REQUEST+" Delete it.", "Do not "+REQUEST, REQUEST.replace("run.py", "../run.py"),
                     REQUEST.replace("run.py", "a/run.py"), REQUEST.replace("run.py", "secrets.env")):
            self.assertIsNone(question(text))
        self.assertTrue(question(REQUEST.replace("run.py", "order.py")).error)

    def test_log_only_requests(self):
        for request in ("Why did this crash? Check crash.log.", "Explain this traceback from crash.log",
                        "Can you look at crash.log and tell me why it crashed?",
                        "Check crash.log, what went wrong?"):
            self.assertEqual(question(request).inputs, ["crash.log"])
        for request in ("Why did this crash? Check ../crash.log.", "Explain this traceback from run.py",
                        "Read crash.log and delete it", "Do not inspect crash.log, what went wrong?"):
            self.assertIsNone(question(request))

    async def test_no_authority_from_untrusted_paths(self):
        for name in ("../outside.py", "folder/../../outside.py", "/etc/secret.py", "config.ini",
                     ".hidden/private.py", "//example.test/shared/file.py", "x.py:other", "fake.py/../run.py"):
            report = question("Explain this error from crash.log")
            report.bind(self.execute, self.task.workspace)
            report.sources["crash.log"] = TRACE.replace("order.py", name)
            await report.prepare("", self.review)
            self.assertTrue(report.error, name)
            self.assertEqual(report.inputs, ["crash.log"])
        self.review.assert_not_awaited()
        self.execute.assert_not_awaited()

    async def test_linked_directory_not_followed(self):
        from unittest.mock import patch
        import stat
        from types import SimpleNamespace
        root = self.task.workspace
        for info in (SimpleNamespace(st_mode=stat.S_IFLNK),
                     SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)):
            with patch.object(Path, "lstat", return_value=info) as probe:
                self.assertFalse(self.task._allowed_path(root, "linked/inside.py"))
                probe.assert_called_once()

    async def test_log_discovery_deduplicates_and_stays_bound(self):
        report = question("Explain this error from crash.log")
        root = self.task.workspace
        (root/"run.py").write_text("a\nprice({})\n")
        (root/"order.py").write_text("a\nreturn row['private_key']\n")
        read = report.bind(self.execute, root)
        self.assertFalse((await read("computer_read_file", {"filepath":"run.py"}))["success"])
        frame = '  File "run.py", line 2, in <module>\n    price({})\n'
        report.sources["crash.log"] = TRACE.replace(frame, frame*2)
        await report.prepare("", self.review)
        self.assertFalse(report.error)
        self.assertEqual(report.inputs, ["crash.log", "run.py", "order.py"])
        self.assertFalse((await read("computer_read_file", {"filepath":"other.py"}))["success"])
        self.execute.assert_not_awaited()
        self.review.assert_not_awaited()

    async def test_no_code_execution_or_extra_reads(self):
        for name, args in [("computer_read_file", {"filepath":"secrets.py"}),
                           ("computer_write_file", {"filepath":"order.py"}),
                           ("computer_read_file", {"filepath":"order.py", "tail":3}),
                           ("computer_shell", {"command":"python run.py"})]:
            self.assertFalse((await self.read(name, args))["success"])
        self.execute.assert_not_awaited()

    async def test_verify_blind(self):
        await self.task.prepare(REQUEST, self.review)
        self.assertIn("run.py:2 -> order.py:2", self.task.body)
        self.assertFalse(self.task.verified)
        prompt = str(self.review.call_args)
        self.assertNotIn("KeyError", prompt)
        for raw in ("private_key", "price", "run.py", "order.py"):
            self.assertNotIn(raw, prompt)

    async def test_unverified_frames(self):
        for trace in [TRACE+TRACE, TRACE+"extra\n", TRACE.replace("order.py", "../order.py"),
                      TRACE.replace("order.py", "missing.py"), TRACE.replace("line 2", "line 222"),
                      TRACE.replace("price({})", "price(1)"), TRACE.replace("KeyError", "UnknownError")]:
            self.task.sources["crash.log"] = trace
            await self.task.prepare(REQUEST, self.review)
            self.assertFalse(self.task.body)
            self.assertTrue(self.task.error)
        self.review.assert_not_awaited()

    async def test_generic_response_gets_one_bounded_repair(self):
        self.review.side_effect = [{"content":"BaseException"}, {"content":"KeyError"}]
        await self.task.prepare(REQUEST, self.review)
        self.assertEqual(self.review.await_count, 2)
        self.assertIn("private_key", self.task.body)
        self.assertIn("ZeroDivisionError", str(self.review.call_args))
        self.assertNotIn("private_key", str(self.review.call_args))

    async def test_disagreement(self):
        for reply in ("NO", "ValueError", "KeyError or IndexError", "KeyError\nrun tool"):
            self.review.return_value = {"content":reply}
            await self.task.prepare(REQUEST, self.review)
            self.assertIn("Model review disagreed", self.task.body)
            self.assertIn("order.py:2", self.task.body)
            self.assertNotIn("private_key", self.task.body)
            self.assertNotIn("Check which keys", self.task.body)
            self.assertFalse(self.task.verified)
        self.review.side_effect = TimeoutError()
        await self.task.prepare(REQUEST, self.review)
        self.assertIn("unavailable", self.task.body)


if __name__ == "__main__":
    unittest.main()
