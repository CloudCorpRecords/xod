"""Opt-in Windows control for a covered but focused Chrome Guest document."""
import asyncio
import os
from pathlib import Path
import sys
import tempfile


async def run():
    import visible_profiles
    from app.services import storage
    from app.services.browser_sandbox import BrowserSandboxService
    storage.init_db()
    sb = BrowserSandboxService()
    with visible_profiles.pair(sb._get_chrome_path(), sb.sandbox_port) as profiles:
        draft, cover = profiles["blue"], profiles["red"]
        target = draft.tabs()[0]["id"]
        for profile, x, size in ((draft, 90, 650), (cover, 10, 850)):
            window = profile.call("Browser.getWindowForTarget")["windowId"]
            profile.call("Browser.setWindowBounds", windowId=window,
                         bounds=dict(left=x,top=x,width=size,height=size-200))
        draft.call("Runtime.evaluate", expression="""document.body.innerHTML=
            '<label>Neighborhood <input id="field"></label>';
            window.edits=0;field.oninput=()=>edits++;true""")
        draft.call("Page.bringToFront")
        def state():
            return draft.call("Runtime.evaluate", returnByValue=True, expression=
                "[document.visibilityState,document.hasFocus(),field.value,edits]")["result"]["value"]
        expected = ["hidden", True, "", 0]
        for _ in range(60):
            if state()==expected:
                break
            await asyncio.sleep(.1)
        assert state()==expected, ("Fixture did not reach focused occlusion", state())
        assert (await sb.adopt_user_chrome(draft.port))["success"]
        assert sb.attached_identity["pid"] == draft.proc.pid
        assert (await sb.claim_tab(target,owner="mission:covered-test"))["success"]
        try:
            guard = {}
            observed = await sb.observe(draft_guard=guard)
            field, = [el for el in observed["elements"] if el["tag"]=="input"]
            assert state()==expected, state()
            guard["background_only"]=True
            result = await sb.interact_by_index(index=field["index"],action="type",
                                                text="Cedar",draft_guard=guard)
            assert result.get("handoff") and not result["success"], result
            assert state()==expected, state()
            print("PASS occluded focused tab stopped before entry, zero input events")
        finally:
            sb.release_tab_claim()
            sb.detach_user_chrome()


if __name__ == "__main__":
    if sys.platform!="win32" or sys.argv[1:]!=["--live"]:
        raise SystemExit("Run on Windows with --live to launch two temporary Guest windows.")
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root/"tests/brain"),os.environ.get("XOD_BENCH_BACKEND",str(root))]
    with tempfile.TemporaryDirectory(prefix="xod-covered-",ignore_cleanup_errors=True) as data:
        os.environ.update(XOD_DATA_DIR=data,XOD_SPEECH="off",XOD_NO_UPDATE_CHECK="1",
                          PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
        from app import paths
        paths.DEV_ENV_PATH=Path(data)/"absent.env"
        asyncio.run(run())
