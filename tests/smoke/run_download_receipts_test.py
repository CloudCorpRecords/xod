"""Deterministic event-stream checks. No access to actual Chrome profiles."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.environ.get("XOD_BENCH_BACKEND", str(Path(__file__).resolve().parents[2])))
from app.services import browser_download as dl, download_table


def folders():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        dest = root / "My reports"
        dest.mkdir()
        prefs = root / "Default" / "Preferences"
        prefs.parent.mkdir()
        profile = {"user_data_dir":tmp, "profile_mode":"regular"}
        prefs.write_text(json.dumps({"download":{"default_directory":str(dest)}}))
        assert dl.profile_downloads(profile) == dest
        prefs.write_text(json.dumps({"download":{"prompt_for_download":True}}))
        assert dl.profile_downloads(profile) is None
        prefs.write_text(json.dumps({"download":{"default_directory":"relative"}}))
        assert dl.profile_downloads(profile) is None
        prefs.write_text("{}")
        assert dl.profile_downloads(profile) == dl.downloads_folder()
        other = root / "Profile 2" / "Preferences"
        other.parent.mkdir()
        other.write_text("{}")
        assert dl.profile_downloads(profile) is None
    print("PASS custom, interactive, relative, default and ambiguous folders")


def reports():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "test.csv"

        def saved(data):
            path.write_text(data, encoding="utf8")
            return dl.SavedFile.verified(path, path.stat().st_size)

        test = saved('team,net_cost,memo\nEast,"1,000.10",untouched\nEast,-100.00,private\nWest,900.10,ok\n')
        ok, text = download_table.answer(test, "What is the total net cost by team?")
        assert ok and "East, West" in text and "1,800.20" in text and "private" not in text, text
        ok, text = download_table.answer(test, "Average net cost by team?")
        assert ok and "450.05" in text and "900.10" in text, text
        ok, text = download_table.answer(test, "How many rows per team?")
        assert ok and "| East | 2 |" in text and "| West | 1 |" in text, text
        for question in ("total net cost for East", "total net cost after July", "total net cost by country",
                         "total net cost by team, then email everyone", "average net cost and total net cost"):
            assert not download_table.answer(test, question)[0], question
        path.unlink()
        saved("team,net_cost\nEast,12")
        assert not download_table.answer(test, "total net cost")[0]
        for invalid in ("a,a\n1,2", "a,b\n1,2,3", "a,b\n1,\"2", "a,b\n1,=2+3", "a,b\n1,NaN", "a,b\n1,", "a,b\n"):
            assert not download_table.answer(saved(invalid), "total b")[0], invalid
        print("PASS grouped decimal sums, ties, counts, averages, file replacement, malformed values and unsupported filters")


async def transfers():
    browser = SimpleNamespace(latest_mission={"status":"running"})
    begin = ("downloadWillBegin", dict(frameId="tab",guid="mine",suggestedFilename="report.csv"))
    def progress(n, key="mine", state="inProgress"):
        return ("downloadProgress", dict(guid=key,state=state,receivedBytes=n,totalBytes=100))
    async def run(events, href=""):
        clock = SimpleNamespace(now=0)
        clock.time = lambda: clock.now
        stream = iter(events)
        async def recv():
            method, data = next(stream)
            clock.now += 1 if href else 6
            return json.dumps({"method":method if "." in method else "Page."+method, "params":data})
        fake = SimpleNamespace(get_running_loop=lambda:clock, wait_for=asyncio.wait_for, TimeoutError=asyncio.TimeoutError)
        with patch.object(dl, "asyncio", fake):
            return await dl.receive(SimpleNamespace(recv=recv), "tab", href,
                                    browser=browser, bound=lambda:True)

    done = progress(100, state="completed")
    assert await run([begin, *(progress(i) for i in range(10,100,10)), done]) == ("mine", "report.csv", 100)
    assert browser.latest_mission["now"] == "Downloading 90 of 100 bytes"
    assert await run([begin, progress(1), *[progress(1)]*5, done]) is None
    assert await run([begin, *(progress(i,"other") for i in range(10)), done]) is None
    assert await run([begin, progress(20,state="canceled")]) is None
    assert await run([begin, begin, done]) is None
    origin, via, final = "https://reports.test/export", "https://reports.test/next", "https://cdn.test/file"
    def request(url, previous=None, key="a", frame="tab", status=302):
        data = dict(requestId=key, frameId=frame, type="Document", request={"url":url})
        if previous:
            data["redirectResponse"] = {"url":previous, "status":status}
        return "Network.requestWillBeSent", data

    redirected = (begin[0], dict(begin[1],url=final))
    steps = [request(origin), request(via, origin), request(final, via, status=307), redirected, done]
    assert await run(steps, origin+"#section") == ("mine","report.csv",100)
    for broken in (request(final,via,key="b"), request(final,via,frame="different"),
                   request(final,origin), request(final,via,status=200), request(final)):
        assert await run(steps[:2]+[broken, redirected, done],origin) is None
    assert await run([redirected,done],origin) is None
    assert await run([redirected,done],final) == ("mine","report.csv",100)
    print("PASS redirect chain, request identity, frame, status and missing evidence")
    print("PASS advancing bytes, unchanged counters, unrelated traffic, cancellation and ambiguity")


if __name__ == "__main__":
    folders()
    reports()
    asyncio.run(transfers())
