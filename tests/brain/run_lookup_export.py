"""Exercise lookup CSV extraction, boundaries and readback without model calls."""
import asyncio
import csv
import hashlib
import io
import os
from pathlib import Path
import sys
import tempfile
import time


async def run(root):
    os.environ.update(XOD_DATA_DIR=root, XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off")
    sys.path.insert(0, os.environ.get("XOD_BENCH_BACKEND", str(Path(__file__).resolve().parents[2])))
    from app.agent import lookup_export as export
    from app.services import activity, storage

    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app.services import browser_labels
    url = "https://project.test/reference/widget"
    page = dict(url=url, name="widget", note="Added in version 2.4.", hint=None)
    browser = SimpleNamespace(current_url=url, claimed_tab_id="one", active_tab_id="one",
                              evaluate_js=AsyncMock(return_value={"result":page}))
    request = "Search for widget, open its module page and tell me which version added it."
    assert await browser_labels.module_version(browser, request) == f"widget was added in version 2.4. See {url}"
    browser.evaluate_js.return_value = {"result":dict(page, note=None, hint="Added in version 2.4.1.")}
    assert await browser_labels.module_version(browser, request) is False
    browser.evaluate_js.side_effect = [{"result":page}, {"result":dict(page, note="Added in version 2.5.")}]
    assert await browser_labels.module_version(browser, request) is False
    assert await browser_labels.module_version(browser, request + " Also explain its classes.") is None
    print("PASS module note, unsupported property evidence, changed page and multi-part request")
    storage.init_db()
    query = "Save those results with source links as research.csv"
    assert export.REQUEST.fullmatch(query)[1] == "research.csv"
    assert not export.REQUEST.fullmatch("Don't " + query)
    for bad in ("https://a.test/x?auth=secret", "https://name:key@a.test/", "file:///draft",
                "https://a.test/#token", "data:text/plain,hello"):
        assert not export.source(bad)
    for bad in ("=1+1", " +123", "\t@SUM()", "-5", "a\0b"):
        assert export.encode([("One", bad, "https://a.test/")]) is None

    def setup(*, status="completed", expired=False, missing=False, broken=False, owner=None):
        sid = storage.create_session()["id"]
        last = None
        for topic in ("Aurora", "Boulder"):
            goal = f'Search for "{topic}" and tell me the opening hours.'
            turn = storage.add_message(sid, "user", goal if not last else "And Boulder?")["id"]
            proof = dict(document="a"*64, stamp="b"*64, turn=turn, at=time.time()-(4000 if expired else 0),
                         lookup_url=None if missing and not last else "https://city.test/" + topic,
                         lookup_parent="wrong" if last and broken else last)
            data = dict(chat_owner=owner or sid, browser_mode="user_chrome", status=status if not last else "completed",
                        goal=goal, chrome_followup=proof, final_answer='9 to 5, "weekdays"\nClosed Sundays')
            storage.add_message(sid, "assistant", "Done", tool_events=[
                dict(type="tool_result", name="browser_run_mission", data=data)])
            last = turn
        current = storage.add_message(sid, "user", query)["id"]
        activity.origin.set("chat:" + sid)
        activity.chat_turn.set(current)
        return sid, current, query

    for change in (dict(status="failed"), dict(expired=True), dict(missing=True), dict(broken=True), dict(owner="other")):
        assert not export.collect(*setup(**change))
    args = setup()
    rows = export.collect(*args)
    assert export.recent() and [r[0] for r in rows] == ["Aurora", "Boulder"]
    body = export.encode(rows)
    assert list(csv.reader(io.StringIO(body)))[1:] == [list(row) for row in rows]
    print("PASS source filtering, formula prevention, quoting, chat, turn, expiry and complete chain")

    output = Path(root) / "research.csv"
    calls = []
    async def fake(tool, args, **kwargs):
        calls.append(tool)
        if tool == "computer_write_file":
            assert args["create_only"]
            with output.open("xb") as f:
                f.write(args["content"].encode())
        return dict(success=True, filepath=str(output.resolve()), verified_on_disk=True,
                    content="different", sha256=hashlib.sha256(body.encode()).hexdigest())

    async def save(filename):
        events = [e async for e in export.stream(query, filename, root, fake)]
        return events[-1]["content"]

    assert "No file" in await save("../research.csv")
    output.write_text("keep")
    assert "already exists" in await save(output.name) and output.read_text() == "keep" and not calls
    output.unlink()
    assert "couldn't verify" in await save(output.name)
    assert calls == ["computer_write_file", "computer_read_file"]
    storage.add_message(args[0], "user", "Stop")
    assert not export.collect(*args)
    print("PASS no overwrite, traversal refusal, mismatched readback and newer request")

    import subprocess
    from unittest.mock import patch
    sid, origin, _ = setup()
    output.write_bytes(b"keep")
    calls.clear()
    reply = "call it comparison.csv instead"
    assert not export.RENAME.fullmatch("delete comparison.csv")

    def follow(events, request):
        marker, = [e for e in events if e["type"] == "lookup_export_retry"]
        assert marker["origin"] == origin and "city.test" not in str(marker) and "Aurora" not in str(marker)
        storage.add_message(sid, "assistant", events[-1]["content"], tool_events=[marker])
        turn = storage.add_message(sid, "user", request)["id"]
        activity.chat_turn.set(turn)
        assert export.pending() == marker
        return marker

    pause = [e async for e in export.stream(query, output.name, root, fake)]
    retry = follow(pause, "try research.csv")
    again = [e async for e in export.stream("try research.csv", output.name, root, fake, retry=retry)]
    marker = follow(again, reply)
    assert marker["at"] == retry["at"]
    turn = activity.chat_turn.get()
    assert not export.collect(sid, turn, reply, retry)
    with patch.object(export.time, "time", return_value=marker["at"] + 901):
        assert not export.collect(sid, turn, reply, marker)
    activity.origin.set("chat:other")
    assert not export.pending()
    activity.origin.set("chat:" + sid)
    blocked = [e async for e in export.stream(reply, "comparison.csv", Path(root).parent, fake, retry=marker)]
    assert "workspace changed" in blocked[-1]["content"] and not calls
    with patch.object(export, "encode", return_value="changed"):
        blocked = [e async for e in export.stream(reply, "comparison.csv", root, fake, retry=marker)]
        assert "couldn't verify" in blocked[-1]["content"] and not calls
    subprocess.run([sys.executable, "-B", "-c", """
import sys
sys.path.insert(0, sys.argv[1])
from app.services import activity, storage
from app.agent import lookup_export
storage.init_db()
activity.origin.set("chat:" + sys.argv[2])
activity.chat_turn.set(sys.argv[3])
marker = lookup_export.pending()
assert marker and len(lookup_export.collect(*sys.argv[2:], marker)) == 2
""", sys.path[0], sid, turn, reply], check=True, timeout=30)
    assert output.read_bytes() == b"keep"
    print("PASS repeated conflicts, fresh process, expiry, changed workspace, chat and content")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        asyncio.run(run(root))
