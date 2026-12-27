"""Real SQLite recovery regressions; scripted agents, no model or desktop calls."""
import asyncio
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
HOME = tempfile.TemporaryDirectory(prefix="xod-worker-recovery-")
os.environ.update(HOME=HOME.name, XOD_DATA_DIR=HOME.name,
                  XDG_CONFIG_HOME=str(Path(HOME.name) / "config"),
                  XDG_DATA_HOME=str(Path(HOME.name) / "share"), XOD_SPEECH="off",
                  PYTHON_KEYRING_BACKEND="tests.support.filekeyring.FileKeyring")
from app.services import workers as W, resources as R, task_queue as TQ, orchestrator as O


class WorkerRecovery(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=HOME.name)
        self.db = patch.object(TQ, "DB_PATH", Path(self.tmp.name) / "tasks.db")
        self.db.start()
        # The live reader restores workspace scope from the persisted parent
        # even when a test supplies its request via a mocked task_queue.get.
        TQ._init()
        c = TQ._conn()
        c.execute("INSERT INTO tasks (id,created_at,updated_at,title,request,status) VALUES(?,?,?,?,?,?)",
                  ("parent", time.time(), time.time(), "Fixture", "Check the source", "working"))
        c.commit()
        c.close()
        self.calls = []
        self.original_agent, self.original_synth = W.agent, W.synthesize
        self.original_events, self.original_runs = W._done_events, W._runs
        self.original_changed = R._changed
        W._done_events, W._runs, R._changed = {}, {}, None

        async def agent(brief, wid):
            self.calls.append(wid)
            yield {"type": "tool_result", "name": "web_search",
                   "data": {"success": True, "content": "fixture source"}}
            yield {"type": "content", "content": "Confirmed value: 42, source https://example.test"}

        async def synth(job, results):
            return " | ".join(r["report"] for r in results)

        W.agent, W.synthesize = agent, synth

    async def asyncTearDown(self):
        for run in W._runs.values():
            if not run.done():
                run.cancel()
        await asyncio.gather(*W._runs.values(), return_exceptions=True)
        W.agent, W.synthesize = self.original_agent, self.original_synth
        W._done_events, W._runs = self.original_events, self.original_runs
        R._changed = self.original_changed
        self.db.stop()
        self.tmp.cleanup()

    async def until(self, predicate, seconds=1.5):
        async with asyncio.timeout(seconds):
            while not predicate():
                await asyncio.sleep(.01)

    async def coordinated(self, spec, reuse=None, parent="parent"):
        return await W.coordinate(parent, "Check the source", [spec], timeout=2, reuse_from=reuse)

    async def test_read_retry_bounds_and_policy(self):
        from unittest.mock import AsyncMock
        from app.agent import tools
        W.agent = W._default_agent
        task = "Read /fixture/input.txt and report the release code"
        busy = {"success": False, "transient_read": True, "error": "busy"}
        for extra, attempts, success in [({}, 3, True), ({}, 3, False), ({"refused": True}, 1, False),
                                         ({"needs_approval": True}, 1, False),
                                         ({"embedded_instructions": True}, 1, False),
                                         ({"transient_read": False}, 1, False)]:
            replies = [dict(busy, **extra)] * (2 if success else 3)
            replies.append({"success": True, "content": "Code R1123"})
            execute = AsyncMock(side_effect=replies)
            answer = AsyncMock(return_value="Confirmed code R1123.")
            with self.subTest(extra=extra, success=success), patch.object(
                    TQ.task_queue, "get", return_value={"request": task}), patch.object(
                    tools, "execute_tool", execute), patch.object(W, "_answer_file", answer):
                result = await W.coordinate("parent", task, [{"task": task}], timeout=6)
                self.assertEqual(execute.await_count, attempts)
                self.assertEqual(answer.await_count, int(success))
                self.assertEqual(result["outcome"], "done" if success else "failed")
                worker = W.get(result["workers"][0]["id"])
                reads = [f for f in worker["result"]["failures"] if f["tool"] == "computer_read_file"]
                self.assertEqual(len(reads), attempts - int(success))

    def test_chat_lookup_is_one_read_only_question(self):
        from app.agent import record_lookup
        self.assertEqual(record_lookup.plan("What's the tracking number for order #0042 AND team is west in jobs.csv?"),
                         ("jobs.csv", "Read jobs.csv and return the exact tracking number where order=0042 and team is west."))
        for question in ("Get ID for order 42 in ../jobs.csv", "Get ID for order 42 in /jobs.json",
                         "Get ID for order 42 in jobs.csv and mail.tsv", "Get ID for order 42 in jobs.csv and email it",
                         "Find ID for order 42 or 43 in jobs.csv", "Delete ID for order 42 in jobs.csv",
                         "Find ID and SKU for order 42 in jobs.csv"):
            self.assertIsNone(record_lookup.plan(question), question)

    def test_independent_comparison_requires_explicit_sources(self):
        from app.agent import record_lookup
        prefix = "Do the tracking numbers for order #0042 match across "
        jobs = record_lookup.comparison(prefix + "a.csv, b.json, and c.tsv?")
        self.assertEqual([j[0] for j in jobs], ["a.csv", "b.json", "c.tsv"])
        self.assertIn("tracking number where order=0042", jobs[1][1])
        for names in ("a.csv", "a.csv and A.CSV", "a.csv or b.tsv", "a.csv and ../b.tsv",
                      "a.csv and b.tsv and send it", "a.csv, b.tsv, c.json, d.csv, e.csv, f.csv, g.csv"):
            self.assertIsNone(record_lookup.comparison(prefix + names), names)

    async def test_incomplete_comparison_never_discloses_partial_answers(self):
        from app.agent import record_lookup
        from unittest.mock import AsyncMock
        jobs = record_lookup.comparison("Do the IDs for order #0042 match in a.csv and b.tsv?")
        folder = Path(self.tmp.name).resolve()
        first = dict(success=True, filepath=str(folder / "a.csv"), content="order,id\n0042,PRIVATE")
        last = dict(success=True, filepath=str(folder / "b.tsv"), content="order\tid\n0042\tSECRET")
        for change in ({"refused": True}, {"needs_approval": True}, {"is_truncated": True},
                       {"embedded_instructions": True}, {"filepath": first["filepath"]},
                       {"content": "order\tid\n42\tSECRET"}, {"content": "order\tid\n0042\tA\n0042\tB"}):
            read = AsyncMock(side_effect=[first, dict(last, **change)])
            events = [e async for e in record_lookup.compare(jobs, str(folder), read)]
            self.assertNotIn("PRIVATE", str(events))
            self.assertNotIn("SECRET", str(events))
            self.assertIn("b.tsv", events[-2]["content"])
            self.assertNotIn("values differ", str(events))
            self.assertEqual(read.await_count, 2)

    async def test_chat_record_scope_and_denials(self):
        from app.agent import record_lookup
        from app.services.llm import llm_service
        from unittest.mock import AsyncMock
        folder = Path(self.tmp.name).resolve()
        plan = record_lookup.plan("Find ID for order 42 in jobs.csv")
        good = {"success": True, "filepath": str(folder / "jobs.csv"), "content": "order,id\n42,PRIVATE"}
        with patch.object(llm_service, "chat_completion", AsyncMock()) as model:
            for change in ({"needs_approval": True}, {"refused": True}, {"is_truncated": True},
                           {"filepath": str(folder.parent / "jobs.csv")}, {"embedded_instructions": True},
                           {"sliced_range": "1-2"}, {"error": "unavailable"}):
                read = AsyncMock(return_value=dict(good, **change))
                events = [e async for e in record_lookup.stream(plan, str(folder), read)]
                self.assertNotIn("PRIVATE", str(events))
                self.assertEqual(read.await_count, 1)
            read = AsyncMock()
            events = [e async for e in record_lookup.stream(plan, None, read)]
            self.assertIn("Select the folder", str(events))
            read.assert_not_awaited()
            model.assert_not_awaited()

    async def test_chat_record_retries_busy_and_redacts(self):
        from app.agent import record_lookup
        from app.services.llm import llm_service
        from unittest.mock import AsyncMock
        folder = Path(self.tmp.name).resolve()
        plan = record_lookup.plan("Find ID for order 42 in jobs.csv")
        read = AsyncMock(side_effect=[{"success": False, "error": "busy", "transient_read": True},
            {"success": True, "filepath": str(folder / "jobs.csv"), "content": "order,id\n042,PRIVATE\n42,AB37"}])
        with patch.object(llm_service, "chat_completion", AsyncMock(return_value={"content": '{"answer":"AB37"}'})) as model:
            events = [e async for e in record_lookup.stream(plan, str(folder), read)]
            self.assertEqual(read.await_count, 2)
            model.assert_not_awaited()
            self.assertIn("AB37", str(events))
            self.assertNotIn("PRIVATE", str(events) + str(model.await_args))
            self.assertEqual(len({e["id"] for e in events if e["type"] == "tool_call"}), 2)

    def test_record_lookup_preserves_literal_keys(self):
        from app.services.file_fields import identifier_evidence
        path = "/work/cases.csv"
        text = ('\ufefforder_id,team,Tracking Number,notes\n'
                '42,"Red and Blue",wrong1,a\n'
                '0042,"red and blue",wrong2,b\n'
                '0042,"Red and Blue",TTL-002,"private, unrelated"\n')
        for condition in ('where order ID is 0042 and team = "Red and Blue"',
                          'for team: "Red and Blue" AND order_id=0042'):
            task = f"Inspect {path} and find the tracking number {condition}."
            self.assertEqual(identifier_evidence(task, path, text),
                             ("TTL-002", {"tracking number": "TTL-002"}))

    def test_lookup_by_plain_reference(self):
        from app.services.file_fields import identifier_evidence, FieldVerificationError
        path = "/work/dispatch.csv"
        text = "invoice_id,tracking_number\nINV-0037,ZX008\nINV-37,ZX031"
        task = f"Read {path} and find the tracking number for invoice ID INV-0037."
        self.assertEqual(identifier_evidence(task, path, text), ("ZX008", {"tracking number": "ZX008"}))
        with self.assertRaises(FieldVerificationError):
            identifier_evidence(task.replace("ID INV", "ID not INV"), path, text)

    def test_record_lookup_rejects_ambiguous_selection(self):
        from app.services.file_fields import requested_identifier, FieldVerificationError
        for ext, source, reason in [
            ("csv", "order,id\n42,A\n42,A", "Multiple records"),
            ("csv", "order,id\n042,A", "No record"),
            ("csv", "order,id\n42,A\n43", "malformed"),
            ("csv", "order,Order,id\n42,43,A", "Duplicate"),
            ("tsv", "order\tid\n42\tB\n42\tA", "Multiple records"),
            ("json", '[{"order":42,"order":"43","id":"B"}]', "Duplicate"),
            ("json", '[{"order":42,"id":"B"},{"id":"A"}]', "lookup field"),
            ("json", '[{"order":true,"id":"A"}]', "lookup field"),
            ("json", '[{"order":42,"id":["A"]}]', "Expected one"),
        ]:
            path = "/work/data." + ext
            with self.subTest(source=source), self.assertRaisesRegex(FieldVerificationError, reason):
                requested_identifier(f"Read {path} and return the ID where order=42", path, source)

    async def test_uncertain_selection_stops_before_model(self):
        from app.services.llm import llm_service
        from app.services.file_fields import FieldVerificationError
        from unittest.mock import AsyncMock
        path = str(Path(self.tmp.name).resolve() / "cases.csv")
        data = {"content": "region,ticket_id\nwest,A\nwest,B\neast,C"}
        with patch.object(llm_service, "chat_completion", AsyncMock()) as chat:
            for condition in ("region is west", "region is north", "region=east and region=west",
                              "region=east or region=west", "region=east and", "missing=123"):
                task = f"Read {path} and return the ticket ID where {condition}."
                with self.subTest(condition=condition), self.assertRaises(FieldVerificationError):
                    await W._answer_file(task, path, data)
            chat.assert_not_awaited()

    def test_quoted_sources_are_complete_and_unambiguous(self):
        for path in (r"C:\Sales data (Q1)\invoices.csv", "/Sales data (Q1)/invoices.csv"):
            for quote in ("'", '"'):
                task = f"Read {quote}{path}{quote} and report the invoice ID."
                self.assertTrue(W._local_read(task))
                self.assertEqual(W._single_source(task), path)
                for bad in (task + " and /other.txt", task + " and tail it",
                            task.replace(quote + " and", " and"),
                            task.replace("invoices", "../invoices"),
                            task.replace("invoices", "invoices.txt" + quote + "more")):
                    self.assertIsNone(W._single_source(bad), bad)

    def test_full_requested_source_only(self):
        for request in ('Read "/work/q1.csv notes.csv".', "Read '/work/q1.csv notes.csv'."):
            self.assertFalse(W._requested_source(request, "/work/q1.csv"))
            self.assertTrue(W._requested_source(request, "/work/q1.csv notes.csv"))
        self.assertTrue(W._requested_source("Read /work/q1.csv.", "/work/q1.csv"))
        self.assertFalse(W._requested_source("Read /work/q1.csv.bak", "/work/q1.csv"))
        self.assertFalse(W._requested_source('Read "/work/q1.csv', "/work/q1.csv"))

    def test_exact_identifier_sources(self):
        from app.services.file_fields import requested_identifier
        for ext, source in [("json", '{"old_id":"ab13","order_id":"Ab-0013"}'),
                            ("csv", 'old id,Order ID\n"ab,13",Ab-0013\n'),
                            ("tsv", "order_id\told id\nAb-0013\tab13"),
                            ("txt", "old id=ab13\nORDER-ID = Ab-0013"),
                            ("md", "* **Order ID:** Ab-0013\n- Old ID: ab13")]:
            with self.subTest(ext=ext):
                path = "/work/file." + ext
                task = f"Read {path} and give me the exact order ID."
                self.assertEqual(requested_identifier(task, path, source), "Ab-0013")
                self.assertIsNone(requested_identifier(task + " Explain the history.", path, source))
                self.assertIsNone(requested_identifier(f"Read {path} and report ID and order ID", path, source))

    def test_ambiguous_or_missing_record_never_selects_a_neighbor(self):
        from app.services.file_fields import requested_identifier
        for ext, source in [("json", '{"id":1,"id":2}'), ("json", '{"id":false}'),
                            ("json", '{"id":{"id":"A"}}'), ("json", '{"id":null}'),
                            ("json", '[{"id":5}]'), ("json", '{"id":"A"'),
                            ("csv", "id,id\nold,new"), ("csv", "id\n001\n002"),
                            ("csv", "id,sibling\n123"), ("txt", "ID: A\nID: B"),
                            ("txt", "old ID: 21"), ("md", "ID: N/A"), ("md", "**ID:** A**B")]:
            path = "/work/file." + ext
            with self.subTest(source=source), self.assertRaises(ValueError):
                requested_identifier(f"Read {path} and return the ID", path, source)

    async def test_unsupported_identifier_never_reaches_synthesis(self):
        from app.agent import tools
        from app.services.llm import llm_service
        from unittest.mock import AsyncMock
        W.agent = W._default_agent
        path = str(Path(self.tmp.name).resolve() / "receipt.csv")
        task = f"Read {path} and report the payment reference"
        read = AsyncMock(return_value={"success": True, "content": "payment_reference,backup\n0012,12"})
        chat = AsyncMock(return_value={"content": '{"answer":"12","missing":""}'})
        synth = AsyncMock(return_value="unexpected")
        with patch.object(TQ.task_queue, "get", return_value={"request": task}), patch.object(
                tools, "execute_tool", read), patch.object(llm_service, "chat_completion", chat), patch.object(
                W, "synthesize", synth):
            answer = await W._answer_file(task, path, read.return_value)
            self.assertEqual(answer, f"**Confirmed:** 0012\nSource: [{path}]({Path(path).as_uri()})")
            chat.assert_not_awaited()
            read.return_value = {"success": True, "content": "payment_reference,payment reference\n0012,12"}
            result = await W.coordinate("parent", "Check payment", [{"task": task}], timeout=6)
            self.assertEqual(result["outcome"], "failed")
            self.assertFalse(result["synthesis"])
            self.assertIn("absent or conflicting", result["failures"][0]["why"])
            self.assertNotIn("crashed", result["failures"][0]["why"])
            self.assertEqual(read.await_count, 1)
            chat.assert_not_awaited()
            synth.assert_not_awaited()

    def test_explicit_file_order_requires_unambiguous_sources(self):
        def item(path, code):
            return {"task": f"Read {path}", "outcome": "done",
                    "report": f"**Confirmed:** {code}\nSource: [{path}](file://{path})",
                    "evidence": [{"tool": "computer_read_file", "args": {"filepath": path}}]}
        rows = [item("/a/north.txt", "N44"), item("/b/south.txt", "S15")]
        job = "List the ticket IDs in this order: South and North."
        result = W._ordered_file_reports(job, rows)
        self.assertLess(result.index("S15"), result.index("N44"))
        self.assertIn("South — **Confirmed:** S15", result)
        for invalid in ("Compare the ticket IDs", "List tickets in order: north, north",
                        "List tickets in order: east, south"):
            self.assertIsNone(W._ordered_file_reports(invalid, rows))
        for change in ({"caveat": "unknown"}, {"outcome": "unverified"}, {"evidence": []},
                       {"task": "Read /a/west.txt"}):
            self.assertIsNone(W._ordered_file_reports(job, [dict(rows[0], **change), rows[1]]))

    async def test_recheck_before_reusing_analysis(self):
        from unittest.mock import AsyncMock
        from app.agent import tools
        W.agent = W._default_agent
        task = "Read /fixture/input.txt and report the release code"
        spec = {"task": task}
        original = {"success": True, "content": "X" * 900 + " R1444"}
        execute = AsyncMock(return_value=original)
        answer = AsyncMock(return_value="Confirmed R1444.")
        with patch.object(TQ.task_queue, "get", return_value={"request": task}), patch.object(
                tools, "execute_tool", execute), patch.object(W, "_answer_file", answer):
            first = await self.coordinated(spec)
            wid = first["workers"][0]["id"]
            cid = first["coordinator"]
            same = await self.coordinated(spec, cid)
            self.assertEqual(same["reused_analyses"], [wid])
            self.assertEqual(answer.await_count, 1)
            self.assertEqual(execute.await_count, 2)
            for denial in ({"needs_approval": True}, {"refused": True}, {"file_missing": True}):
                execute.return_value = dict(success=False, error="unavailable", **denial)
                blocked = await self.coordinated(spec, cid)
                self.assertEqual(blocked["outcome"], "failed")
                self.assertNotIn("R1444", json.dumps(blocked))
                self.assertFalse(blocked["reused_analyses"])
            self.assertEqual(answer.await_count, 1)
            self.assertEqual(execute.await_count, 5)
            execute.return_value = {"success": True, "content": "X" * 900 + " R1445"}
            answer.return_value = "Confirmed R1445."
            changed = await self.coordinated(spec, cid)
            self.assertEqual(changed["synthesis"], "Confirmed R1445.")
            self.assertFalse(changed["reused_analyses"])
            self.assertEqual(answer.await_count, 2)
            old = W.get(wid)["result"]
            del old["file_digest"]
            W._save(wid, result_json=old)
            execute.return_value = original
            answer.return_value = "Confirmed R1444."
            legacy = await self.coordinated(spec, cid)
            self.assertEqual(legacy["outcome"], "done")
            self.assertFalse(legacy["reused_analyses"])
            self.assertEqual(answer.await_count, 3)

    async def test_inherited_ids_require_same_task(self):
        foreign = await self.coordinated({"task": "check beta"}, parent="other")
        first = await self.coordinated({"task": "check alpha"})
        wid = foreign["workers"][0]["id"]
        W._save(first["coordinator"], result_json={"reused": [None, {}, "missing", wid, wid]})
        result = await self.coordinated({"task": "check beta"}, first["coordinator"])
        self.assertEqual(result["reused"], [])

    def seed(self, state="done", result=None):
        wid = "wrk-persisted"
        now = time.time()
        c = W._conn()
        c.execute("INSERT INTO workers "
                  "(id,parent_id,parent_type,role,brief,envelope,state,created_at,last_activity_at,result_json) "
                  "VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (wid, "parent", "task", "worker", "fixture", "read_only", state, now, now,
                   json.dumps(result) if result else None))
        c.commit()
        c.close()
        return wid

    async def test_resume_refreshes_changed_search_and_never_falls_back_to_stale_results(self):
        from app.services.filesystem import filesystem_service
        folder = Path(self.tmp.name)
        note = folder / "receipt.txt"
        note.write_text("Delivery reference 3041")
        calls = []

        async def agent(brief, wid):
            data = filesystem_service.search_filesystem(str(folder), "Delivery reference")
            calls.append(wid)
            if not data["results"]:
                yield {"type":"error", "content":"Receipt unavailable"}
                return
            yield {"type":"tool_result", "name":"fs_search_workspace", "data":data}
            yield {"type":"content", "content":data["results"][0]["snippet"]}

        W.agent = agent
        spec = {"task":"Check the delivery reference"}
        before = await self.coordinated(spec)
        self.assertIn("3041", before["synthesis"])
        note.write_text("Delivery reference 6823")
        after = await self.coordinated(spec, before["coordinator"])
        self.assertIn("6823", after["synthesis"])
        self.assertEqual(after["reused"], [])
        note.unlink()
        gone = await self.coordinated(spec, after["coordinator"])
        self.assertEqual(gone["outcome"], "failed")
        self.assertNotIn("6823", str(gone))
        self.assertEqual(len(calls), 3)

    def test_resume_research_freshness(self):
        prior = {"finished_at":time.time(),"result":{"evidence":[{"tool":"web_search","ok":True}]}}
        spec = {"task":"Check the source"}
        self.assertTrue(W._reusable_report(prior,"Research",spec))
        self.assertFalse(W._reusable_report(dict(prior,finished_at=time.time()-301),"Research",spec))
        for extra in ({"task":"Read today's updates"}, {"constraints":["Use https://example.test"]},
                      {"facts":["live calendar"]}, {"outcome":"current price"}):
            self.assertFalse(W._reusable_report(prior,"Research",dict(spec,**extra)))
        for tool in ("memory_search","computer_list_jobs","fs_read_workspace_file","other"):
            prior["result"]["evidence"] = [{"tool":tool,"ok":True}]
            self.assertFalse(W._reusable_report(prior,"Research",spec))

    async def test_long_synthesis_preserves_qualifications_and_each_source(self):
        from app.agent import planner_context as pc
        from app.services.llm import llm_service
        from unittest.mock import AsyncMock
        reports = [dict(id=str(i),task=f"Check reference for {name}",outcome="done",
                        report=("old note 🌲\n"*800 + f"{name} reference {code}\n" + "old note\n"*500))
                   for i,(name,code) in enumerate((("Cedar","6823"),("Maple","7824")))]
        reports[0].update(outcome="unverified",caveat="No independent confirmation")
        chat = AsyncMock(return_value={"content":"ok"})
        with patch.object(pc,"limits",return_value=(1024,192,192,True)), patch.object(
                llm_service,"chat_completion",chat):
            await W._default_synth("Compare delivery references",reports)
            kw = chat.call_args.kwargs
            text = kw["messages"][0]["content"]
            for required in ("6823","7824","unverified","No independent confirmation"):
                self.assertIn(required,text)
            self.assertLessEqual(pc.cost(kw["messages"])+kw["max_tokens"]+192,1024)
            with self.assertRaises(ValueError):
                await W._default_synth("huge goal "*3000,reports)
            self.assertEqual(chat.await_count,1)

    async def test_identical_complete_brief_reuses_once(self):
        spec = {"task": "Check source", "outcome": "A sourced value",
                "facts": ["region alpha"], "constraints": ["Use supplied source"], "needs": []}
        first = await self.coordinated(spec)
        second = await self.coordinated(copy.deepcopy(spec), first["coordinator"])
        self.assertEqual(second["reused"], [first["workers"][0]["id"]])
        self.assertEqual(len(self.calls), 1)

    async def test_two_interruptions_reuse_old_and_new_results(self):
        jobs = [{"task": f"Check source {n}"} for n in range(3)]
        original = W.agent
        phase = 0

        async def agent(brief, wid):
            n = int(W._task_from_brief(brief).split()[-1])
            if n > phase:
                await asyncio.Event().wait()
            async for event in original(brief, wid):
                yield event

        W.agent = agent
        previous = None
        finished = []
        for phase in range(2):
            run = asyncio.create_task(W.coordinate("parent", "Sources", jobs, reuse_from=previous))
            await self.until(lambda: len(self.calls) >= phase + 1)
            current = W.list_workers("parent")[-1]["id"]
            await self.until(lambda: any(w["state"] == "done" for w in W.list_workers(current)))
            finished.append(next(w["id"] for w in W.list_workers(current) if w["state"] == "done"))
            run.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await run
            self.assertEqual(W.get(current)["state"], "interrupted")
            previous = current
        phase = 2
        final = await W.coordinate("parent", "Sources", jobs, reuse_from=previous, timeout=3)
        self.assertEqual(final["reused"], finished)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(final["outcome"], "done")

    async def test_another_file_does_not_cover_a_failed_read(self):
        def item(path):
            return {"tool": "computer_read_file", "args": {"filepath": path}, "summary": "result"}
        result = {"report":"Confirmed 42", "failures":[item("first.txt")], "evidence":[item("second.txt")]}
        self.assertEqual(W._evaluate_worker_result("Read both files", "done", result, False)[0], "failed")
        result["evidence"].append(item("first.txt"))
        self.assertEqual(W._evaluate_worker_result("Read both files", "done", result, False)[0], "done")

    async def test_different_range_cannot_confirm_failed_read(self):
        def item(start):
            return {"tool": "computer_read_file", "args": {"filepath": "a.txt", "start_line": start}}
        result = {"report": "Confirmed 42", "failures": [item(10)], "evidence": [item(1)]}
        self.assertEqual(W._evaluate_worker_result("Read lines", "done", result, False)[0], "failed")
        result["evidence"].append(item(10))
        self.assertEqual(W._evaluate_worker_result("Read lines", "done", result, False)[0], "done")

    async def test_changed_brief_fields_do_not_reuse(self):
        spec = {"task": "Check source", "outcome": "A sourced value",
                "facts": ["region alpha"], "constraints": ["Use supplied source"], "needs": []}
        first = await self.coordinated(spec)
        for field, value in (("task", "Check another source"), ("outcome", "A quoted value"),
                             ("facts", ["region beta"]), ("constraints", ["Use latest source"]),
                             ("needs", ["research-slot"])):
            with self.subTest(field=field):
                changed = {**spec, field: value}
                result = await self.coordinated(changed, first["coordinator"])
                self.assertEqual(result["reused"], [])
                self.assertNotEqual(result["workers"][0]["id"], first["workers"][0]["id"])

    async def test_legacy_or_unverifiable_reuse_is_refused(self):
        spec = {"task": "Check source"}
        for changes in ({"job_key": "Check source"}, {"brief": "partial legacy brief"},
                        {"needs": None}, {"needs": "not-json"},
                        {"result_json": {"outcome": "done", "report": ""}},
                        {"envelope": "full"}):
            with self.subTest(changes=changes):
                first = await self.coordinated(spec)
                W._save(first["workers"][0]["id"], **changes)
                result = await self.coordinated(spec, first["coordinator"])
                self.assertEqual(result["reused"], [])

    async def test_reuse_cannot_cross_parent_ownership(self):
        first = await self.coordinated({"task": "Check source"})
        result = await self.coordinated({"task": "Check source"}, first["coordinator"], parent="other")
        self.assertEqual(result["reused"], [])

    async def test_duplicate_subtasks_do_not_share_one_reused_worker(self):
        spec = {"task": "Check source"}
        first = await self.coordinated(spec)
        result = await W.coordinate("parent", "Two checks", [spec, spec], timeout=2,
                                    reuse_from=first["coordinator"])
        ids = [w["id"] for w in result["workers"]]
        self.assertEqual(len(set(ids)), 2)
        self.assertEqual(len(result["reused"]), 1)

    async def test_steered_result_is_not_reused_as_original_brief(self):
        started, finish = asyncio.Event(), asyncio.Event()
        async def agent(brief, wid):
            started.set()
            await finish.wait()
            yield {"type": "content", "content": "Confirmed value 42."}
        W.agent = agent
        original = asyncio.create_task(self.coordinated({"task": "Check source"}))
        await started.wait()
        worker = next(w for w in W.list_workers() if w["role"] == "worker")
        W.steer(worker["id"], "Use revised input instead")
        finish.set()
        first = await original
        result = await self.coordinated({"task": "Check source"}, first["coordinator"])
        self.assertEqual(result["reused"], [])

    async def test_terminal_persisted_worker_without_event_returns_promptly(self):
        for state in ("done", "failed", "interrupted"):
            with self.subTest(state=state):
                if W.get("wrk-persisted"):
                    W._save("wrk-persisted", state=state)
                    wid = "wrk-persisted"
                else:
                    wid = self.seed(state)
                result = await asyncio.wait_for(W.wait([wid]), .25)
                self.assertEqual(result[wid]["state"], state)

    async def test_missing_worker_and_empty_wait_return_promptly(self):
        self.assertEqual(await asyncio.wait_for(W.wait([]), .25), {})
        self.assertEqual(await asyncio.wait_for(W.wait(["missing"]), .25), {"missing": {}})

    async def test_lost_event_during_active_work_is_recreated(self):
        gate = asyncio.Event()
        async def agent(brief, wid):
            await gate.wait()
            yield {"type": "content", "content": "The value is 42."}
        W.agent = agent
        wid = W.spawn("parent", "Check source")
        W._done_events.pop(wid)
        waiter = asyncio.create_task(W.wait([wid]))
        await asyncio.sleep(.02)
        gate.set()
        result = await asyncio.wait_for(waiter, .5)
        self.assertEqual(result[wid]["state"], "done")

    async def test_running_persisted_worker_reconciles_without_event_notification(self):
        wid = self.seed("running")
        waiter = asyncio.create_task(W.wait([wid]))
        await asyncio.sleep(.02)
        W._save(wid, state="interrupted")
        result = await asyncio.wait_for(waiter, 1.5)
        self.assertEqual(result[wid]["state"], "interrupted")

    async def test_timeout_does_not_stop_worker_or_poison_later_wait(self):
        gate = asyncio.Event()
        async def agent(brief, wid):
            await gate.wait()
            yield {"type": "content", "content": "The value is 42."}
        W.agent = agent
        wid = W.spawn("parent", "Check source")
        result = await W.wait([wid], timeout=.02)
        self.assertEqual(result[wid]["state"], "running")
        self.assertFalse(W._runs[wid].done())
        gate.set()
        self.assertEqual((await W.wait([wid], timeout=1))[wid]["state"], "done")

    async def test_stale_signalled_event_does_not_spin(self):
        wid = self.seed("running")
        W._done_events[wid] = asyncio.Event()
        W._done_events[wid].set()
        with patch.object(W, "get", wraps=W.get) as get:
            result = await W.wait([wid], timeout=.05)
            self.assertEqual(result[wid]["state"], "running")
            self.assertLess(get.call_count, 6)

    async def test_cancelled_waiter_does_not_stop_worker(self):
        gate = asyncio.Event()
        async def agent(brief, wid):
            await gate.wait()
            yield {"type": "content", "content": "The value is 42."}
        W.agent = agent
        wid = W.spawn("parent", "Check source")
        waiter = asyncio.create_task(W.wait([wid]))
        await asyncio.sleep(.02)
        waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        self.assertFalse(W._runs[wid].done())
        gate.set()
        self.assertEqual((await W.wait([wid], timeout=1))[wid]["state"], "done")

    async def test_cancel_while_resource_queued_never_starts_tools(self):
        R.acquire("busy", "other-holder")
        wid = W.spawn("parent", "Check source", needs=["first", "busy"])
        holder = f"worker:{wid}"
        await self.until(lambda: any(c["holder_id"] == holder for c in R.status("busy")[0]["queue"]))
        reply = W.steer(wid, "Stop now", kind="cancel")
        await self.until(lambda: W.get(wid)["state"] == "interrupted")
        self.assertEqual(self.calls, [])
        self.assertEqual(O.inbox(wid, state="applied")[0]["id"], reply["steer_id"])
        for name in ("first", "busy"):
            status = R.status(name)[0]
            self.assertFalse(any(c["holder_id"] == holder for c in status["holders"] + status["queue"]))
        R.release_holder("other-holder")
        await asyncio.sleep(.02)
        self.assertEqual(self.calls, [])

    async def test_cancel_before_resource_grant_never_starts_agent(self):
        wid = W.spawn("parent", "Check source", needs=["available"])
        W.steer(wid, "Stop now", kind="cancel")
        result = await W.wait([wid], timeout=1)
        self.assertEqual(result[wid]["state"], "interrupted")
        self.assertEqual(self.calls, [])

    async def test_direct_interrupt_cleans_resource_wait_and_prior_claims(self):
        R.acquire("busy", "other-holder")
        wid = W.spawn("parent", "Check source", needs=["first", "busy"])
        holder = f"worker:{wid}"
        await self.until(lambda: any(c["holder_id"] == holder for c in R.status("busy")[0]["queue"]))
        self.assertTrue(await W.interrupt(wid))
        self.assertEqual(W.get(wid)["state"], "interrupted")
        for name in ("first", "busy"):
            status = R.status(name)[0]
            self.assertFalse(any(c["holder_id"] == holder for c in status["holders"] + status["queue"]))
        self.assertEqual(self.calls, [])

    async def test_cancel_while_waiting_for_worker_slot_never_starts_agent(self):
        from app.services import runtime_limits
        with patch.object(runtime_limits, "worker_limit", return_value=1):
            async with runtime_limits.slot("workers", 1):
                wid = W.spawn("parent", "Check source")
                await self.until(lambda: W.get(wid)["last_activity"] == "queued for a worker slot")
                W.steer(wid, "Stop now", kind="cancel")
                result = await W.wait([wid], timeout=1.5)
                self.assertEqual(result[wid]["state"], "interrupted")
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
