"""No network calls. Exercise console-free probes and Windows process discovery."""
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.environ.get("XOD_BENCH_BACKEND",str(Path(__file__).resolve().parents[2])))
from app.services import home_post, muse_backends, muse_chrome, taildrop, xod_network as xn

with patch.object(subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True), \
        patch.object(home_post, "_tailscale_cli", return_value="test.exe"), \
        patch.object(subprocess, "run") as run, patch.object(subprocess,"Popen") as start:
    run.return_value.returncode = 0
    run.return_value.stdout = '{"Self":{"UserID":12},"UserProfile":{"ID":12}}'
    assert xn._status_json()["Self"]["UserID"] == 12
    assert xn._caller("127.0.0.1")["same_account"]
    assert home_post._run(["test.exe"]) == run.return_value.stdout
    assert taildrop._run(["file","cp","--targets"]).returncode == 0
    with patch.object(xn,"status",return_value={"signed_in":False}), patch.object(xn,"_login",{"proc":None}):
        start.return_value.stdout = ["https://login.tailscale.com/a/example"]
        start.return_value.poll.return_value = 0
        xn.sign_in(open_browser=False)
    assert run.call_count == 5 and start.call_count == 1
    for call in run.call_args_list + start.call_args_list:
        assert call.kwargs["creationflags"] == 0x08000000
    print("PASS no terminal for status, caller, login, local address and transfer CLI")

if sys.platform == "win32":
    import win32ts
    session = win32ts.ProcessIdToSessionId(os.getpid())
    rows = [(session+1,1,"chrome.exe",None), (session,2,"Chrome.EXE",None),
            (session,3,"Muse.exe",None), (session,4,"Muse.Root.exe",None)]
    with patch.object(subprocess,"run") as run:
        assert muse_backends._windows_image_pid(Path(sys.executable).name)
        with patch.object(win32ts,"WTSEnumerateProcesses",return_value=rows):
            assert muse_chrome._chrome_pid() == 2
            assert muse_backends._windows_image_pid("Muse.Root.exe","Muse.exe") == 4
            assert muse_backends._windows_image_pid("absent.exe") is None
        run.assert_not_called()
        with patch.object(win32ts,"WTSEnumerateProcesses",side_effect=OSError):
            run.return_value.stdout = '"chrome.exe","89"'
            assert muse_chrome._chrome_pid() == 89
            assert run.call_args.kwargs["creationflags"] == subprocess.CREATE_NO_WINDOW
    print("PASS native process lookup, session filtering, process priority and silent fallback")
