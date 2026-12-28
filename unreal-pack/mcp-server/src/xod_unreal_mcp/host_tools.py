"""Windows host recovery tools for the Xod Unreal Pack MCP server.

These tools operate on the WINDOWS HOST the server runs on (the editor
machine), not inside Unreal. They exist because editor work keeps hitting the
same three walls: a wedged editor whose MCP endpoint stops answering, modal
dialogs that block every MCP call ("showing a modal dialog"), and GPU-driver
crashes that need evidence mined after the fact. Everything here is
ON-DEMAND: nothing in this module runs on a timer or in the background
(standing order, 2026-12-14: no watchdogs).

Design rules, all learned the hard way on the TreeWorld project:
- Kill/launch must run in the interactive session. A plain SSH-session
  Stop-Process cannot kill an interactive-session editor; when this server
  runs as a desktop process on the host, taskkill works. (Pass 27.)
- NEVER launch the editor hidden (-WindowStyle Hidden): a windowless editor
  never finishes initializing its UI. Visible launch boots clean. (L67.)
- Move Saved/Autosaves aside before relaunch so the "Restore Packages"
  modal does not block MCP on boot. (L67.)
- TreeUEAgent is NOT the editor launcher (its step script is a desktop
  screenshot as of Pass 25/27); launch UnrealEditor.exe directly. (Pass 27.)
- The `shot` console screenshot does NOT composite UMG; UI proof uses
  desktop capture. Menus are proven with desktop_screenshot. (Pass 27.)
- Modal dismissal route: EnumWindows on the editor pid, PostMessage
  WM_CLOSE (0x0010) to the dialog HWND — rect-based clicking is unreliable
  with multi-monitor negative coordinates. (L67.) Button BM_CLICK is the
  gentler first try when a real button exists (keeps default answers).

Non-Windows hosts: every tool returns {"ok": false,
"error": "windows_host_required", ...} — the contract the tests pin.
"""
from __future__ import annotations

import base64
import json
import os
import platform
import subprocess
import sys
import tempfile
import time

IS_WINDOWS = platform.system() == "Windows"

DEFAULT_PROJECT = os.path.join(os.path.expanduser("~"), r"Documents\Unreal Projects\TreeWorld\TreeWorld.uproject")
DEFAULT_EDITOR_EXE = r"C:\UE\UE_5.9\Engine\Binaries\Win64\UnrealEditor.exe"
DEFAULT_SHOT_DIR = os.path.join(os.path.expanduser("~"), r"tree-ue\shots\recovery")


def _not_windows(tool: str) -> dict:
    return {"ok": False, "tool": tool, "error": "windows_host_required",
            "detail": "this tool operates on the Windows host running the editor; "
                      "the MCP server is currently running on " + platform.system()}


def _run_ps(script: str, timeout: float = 60.0) -> dict:
    """Write a PowerShell script to a temp file and run it with -File
    (here-strings and Add-Type C# do not survive -Command quoting)."""
    fd, path = tempfile.mkstemp(suffix=".ps1", prefix="xod_host_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(script)
        p = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", path],
            capture_output=True, text=True, timeout=timeout)
        out = (p.stdout or "").strip()
        try:
            data = json.loads(out) if out else {}
        except Exception:
            data = {"raw_stdout": out[:2000]}
        if p.returncode != 0:
            data.setdefault("ok", False)
            data["stderr"] = (p.stderr or "")[:800]
            data["exit_code"] = p.returncode
        return data
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "powershell_timeout", "timeout_s": timeout}
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


_PS_ENUM_WINDOWS = r"""
Add-Type @"
using System;
using System.Text;
using System.Runtime.InteropServices;
public class WinEnum {
  public delegate bool EnumProc(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr l);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetClassName(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  public struct RECT { public int Left, Top, Right, Bottom; }
}
"@
$rows = New-Object System.Collections.ArrayList
$cb = [WinEnum+EnumProc]{
  param($h, $l)
  $t = New-Object System.Text.StringBuilder 512
  [void][WinEnum]::GetWindowText($h, $t, 512)
  $c = New-Object System.Text.StringBuilder 256
  [void][WinEnum]::GetClassName($h, $c, 256)
  $pid2 = 0
  [void][WinEnum]::GetWindowThreadProcessId($h, [ref]$pid2)
  $r = New-Object WinEnum+RECT
  [void][WinEnum]::GetWindowRect($h, [ref]$r)
  [void]$rows.Add([ordered]@{
    hwnd = ('0x{0:X}' -f $h.ToInt64()); title = $t.ToString(); class = $c.ToString();
    pid = $pid2; visible = [WinEnum]::IsWindowVisible($h);
    rect = @($r.Left, $r.Top, $r.Right, $r.Bottom) })
  return $true
}
[void][WinEnum]::EnumWindows($cb, [IntPtr]::Zero)
"""


def desktop_window_inventory(only_visible: bool = True, title_contains: str = "",
                             pid: int = 0) -> dict:
    """List top-level windows on the host desktop (hwnd, title, class, pid,
    visibility, rect). The first move in any 'what is on the screen / what is
    blocking the editor' diagnosis — a process list does not prove what is on
    the desktop (Pass 26/27 lesson)."""
    if not IS_WINDOWS:
        return _not_windows("desktop_window_inventory")
    script = _PS_ENUM_WINDOWS + "\n$rows | ConvertTo-Json -Depth 4\n"
    data = _run_ps(script, timeout=60)
    wins = data if isinstance(data, list) else data.get("windows", data)
    if isinstance(wins, dict):
        wins = [wins]
    if not isinstance(wins, list):
        return {"ok": False, "error": "inventory_parse_failed", "raw": str(data)[:500]}
    out = []
    for w in wins:
        if only_visible and not w.get("visible"):
            continue
        if title_contains and title_contains.lower() not in (w.get("title") or "").lower():
            continue
        if pid and int(w.get("pid") or 0) != int(pid):
            continue
        out.append(w)
    return {"ok": True, "tool": "desktop_window_inventory", "count": len(out), "windows": out}


def desktop_screenshot(path: str = "") -> dict:
    """Capture the host's full virtual-screen desktop to a PNG. This is the
    proof route for anything Slate/UMG (menus, dialogs) — the editor's `shot`
    console command renders the scene target WITHOUT the UI overlay."""
    if not IS_WINDOWS:
        return _not_windows("desktop_screenshot")
    if not path:
        path = os.path.join(DEFAULT_SHOT_DIR, time.strftime("shot_%Y%m%d_%H%M%S.png"))
    script = r"""
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$vs = [System.Windows.Forms.SystemInformation]::VirtualScreen
$bmp = New-Object System.Drawing.Bitmap $vs.Width, $vs.Height
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($vs.Location, [System.Drawing.Point]::Empty, $vs.Size)
$dir = Split-Path -Parent '__PATH__'
if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
$bmp.Save('__PATH__', [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose(); $bmp.Dispose()
$f = Get-Item '__PATH__'
[ordered]@{ ok = $true; path = $f.FullName; bytes = $f.Length; width = $vs.Width; height = $vs.Height } | ConvertTo-Json
""".replace("__PATH__", path.replace("'", "''"))
    data = _run_ps(script, timeout=60)
    if isinstance(data, dict) and data.get("path"):
        data["tool"] = "desktop_screenshot"
        return data
    return {"ok": False, "tool": "desktop_screenshot", "error": "capture_failed", "raw": str(data)[:500]}


_PS_DISMISS = r"""
param()
Add-Type @"
using System;
using System.Text;
using System.Runtime.InteropServices;
public class WinAct {
  public delegate bool EnumProc(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr l);
  [DllImport("user32.dll")] public static extern bool EnumChildWindows(IntPtr h, EnumProc cb, IntPtr l);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetClassName(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern IntPtr SendMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
  [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
}
"@
$matchTitle = '__TITLE__'
$matchPid = __PID__
$buttonText = '__BUTTON__'
$found = New-Object System.Collections.ArrayList
$cb = [WinAct+EnumProc]{
  param($h, $l)
  $t = New-Object System.Text.StringBuilder 512
  [void][WinAct]::GetWindowText($h, $t, 512)
  $c = New-Object System.Text.StringBuilder 256
  [void][WinAct]::GetClassName($h, $c, 256)
  $p2 = 0
  [void][WinAct]::GetWindowThreadProcessId($h, [ref]$p2)
  $isDlg = ($c.ToString() -eq '#32770') -or ($t.ToString() -match 'Error|Warning|Crash|Restore|Compilation')
  if ($isDlg -and [WinAct]::IsWindowVisible($h)) {
    if (($matchTitle -eq '' -or $t.ToString().Contains($matchTitle)) -and ($matchPid -eq 0 -or $p2 -eq $matchPid)) {
      [void]$found.Add([ordered]@{ hwnd = $h; title = $t.ToString(); class = $c.ToString(); pid = $p2 })
    }
  }
  return $true
}
[void][WinAct]::EnumWindows($cb, [IntPtr]::Zero)
$results = @()
foreach ($w in $found) {
  $acted = 'none'
  # 1) try BM_CLICK on a matching child button (gentle: keeps default answer)
  $btn = [IntPtr]::Zero
  $bcb = [WinAct+EnumProc]{
    param($h, $l)
    $t = New-Object System.Text.StringBuilder 256
    [void][WinAct]::GetWindowText($h, $t, 256)
    $c = New-Object System.Text.StringBuilder 128
    [void][WinAct]::GetClassName($h, $c, 128)
    if ($c.ToString() -eq 'Button') {
      $txt = $t.ToString()
      if (($buttonText -ne '' -and $txt.Contains($buttonText)) -or
          ($buttonText -eq '' -and $txt -match 'OK|Close|Yes|Skip|No|Continue|Dismiss')) {
        $script:btn = $h
        return $false
      }
    }
    return $true
  }
  [void][WinAct]::EnumChildWindows($w.hwnd, $bcb, [IntPtr]::Zero)
  if ($btn -ne [IntPtr]::Zero) {
    [void][WinAct]::SendMessage($btn, 0x00F5, [IntPtr]::Zero, [IntPtr]::Zero)  # BM_CLICK
    $acted = 'bm_click'
    Start-Sleep -Milliseconds 700
  }
  # 2) verify gone; else WM_CLOSE (the L67 route)
  $still = $false
  $vcb = [WinAct+EnumProc]{ param($h, $l) if ($h -eq $w.hwnd) { $script:still = $true }; return $true }
  [void][WinAct]::EnumWindows($vcb, [IntPtr]::Zero)
  if ($still) {
    [void][WinAct]::PostMessage($w.hwnd, 0x0010, [IntPtr]::Zero, [IntPtr]::Zero)  # WM_CLOSE
    $acted = $acted + '+wm_close'
    Start-Sleep -Milliseconds 700
  }
  $script:still = $false
  [void][WinAct]::EnumWindows($vcb, [IntPtr]::Zero)
  $results += [ordered]@{ title = $w.title; class = $w.class; pid = $w.pid; action = $acted; dismissed = (-not $script:still) }
}
[ordered]@{ ok = $true; matched = $found.Count; results = $results } | ConvertTo-Json -Depth 4
"""


def dialog_dismiss(title_contains: str = "", pid: int = 0, button_text: str = "") -> dict:
    """Dismiss modal dialogs (the MCP-blocking kind: Blueprint compile-error
    popups, crash reporters, Restore Packages). Tries BM_CLICK on a real
    button first, falls back to WM_CLOSE, and verifies the window is gone."""
    if not IS_WINDOWS:
        return _not_windows("dialog_dismiss")
    script = (_PS_DISMISS.replace("__TITLE__", title_contains.replace("'", "''"))
              .replace("__PID__", str(int(pid or 0)))
              .replace("__BUTTON__", button_text.replace("'", "''")))
    data = _run_ps(script, timeout=90)
    if isinstance(data, dict):
        data["tool"] = "dialog_dismiss"
        return data
    return {"ok": False, "tool": "dialog_dismiss", "error": "dismiss_failed", "raw": str(data)[:500]}


def _editor_processes() -> list:
    script = r"""
$p = Get-Process UnrealEditor -ErrorAction SilentlyContinue |
  Select-Object Id, StartTime, Responding, CPU, WorkingSet64
if ($p) { $p | ConvertTo-Json -Depth 3 } else { '[]' }
"""
    data = _run_ps(script, timeout=30)
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and data.get("Id"):
        return [data]
    return []


def _gpu_line() -> str:
    try:
        p = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw",
                            "--format=csv,noheader"], capture_output=True, text=True, timeout=15)
        return (p.stdout or "").strip()
    except Exception as e:
        return f"nvidia-smi unavailable: {e}"


def _ping_editor(mcp_url: str, timeout_s: float) -> tuple:
    """Ping the editor's MCP endpoint the way the lane scripts do — the ONLY
    route proven against the live editor (Pass 28 correction).

    Tree main's live proof of pack 0.2.0 (2026-12-14 ~23:52 PT) found the
    original ping broken three ways: it defaulted to port 8000 (the editor
    MCP listens on 8123), it called an initialize method UEClient does not
    have (the client method is init), and it called a run_python method the
    client does not have either (the level read goes through the Editor
    facade's run_py). Against a HEALTHY editor it therefore reported
    mcp_responsive:false / "wedged_or_starting".
    The working route: UEClient(url, timeout=...) -> init() -> Editor.run_py
    with a snippet ending in a bare json.dumps(...) expression (the editor
    returns only the last expression's value).

    Returns (responsive, level_or_None, error_or_None). Platform-independent
    (pure loopback HTTP) so the contract tests can exercise it off-Windows
    with a fake client.
    """
    try:
        helpers_dir = os.path.join(os.path.dirname(__file__), "..", "..", "..", "helpers")
        if os.path.normpath(helpers_dir) not in [os.path.normpath(p) for p in sys.path]:
            sys.path.insert(0, helpers_dir)
        from treebridge_helpers.client import UEClient  # type: ignore
        from treebridge_helpers.editor import Editor  # type: ignore
    except Exception as e:
        return (False, None, f"client_import_failed: {type(e).__name__}: {e}"[:300])
    try:
        c = UEClient(mcp_url, timeout=float(timeout_s))
        c.init()
        # Defensive snippet: an in-editor failure must come back as data,
        # not as a silent null level (Pass 28: the first live re-proof
        # round-tripped fine but returned level null with no trace of why).
        r = Editor(c).run_py(
            "import unreal, json, traceback\n"
            "out = {'level': None, 'err': None}\n"
            "try:\n"
            "    w = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()\n"
            "    out['level'] = w.get_path_name() if w else None\n"
            "except Exception:\n"
            "    out['err'] = traceback.format_exc()[-300:]\n"
            "json.dumps(out)\n")
        if isinstance(r, dict) and "level" in r:
            return (True, r.get("level"), r.get("err"))
        return (True, None, f"level_read_unparsed: {str(r)[:200]}")
    except Exception as e:
        return (False, None, f"{type(e).__name__}: {e}"[:300])


def editor_state(mcp_url: str = "http://127.0.0.1:8123/mcp", ping_timeout_s: float = 10.0) -> dict:
    """One-call editor health: process (pid/start/responding/RAM), whether
    the MCP endpoint actually answers (bounded timeout — a wedged editor must
    not hang the caller for 120 s), current level when reachable, GPU line."""
    if not IS_WINDOWS:
        return _not_windows("editor_state")
    procs = _editor_processes()
    state = {"ok": True, "tool": "editor_state", "processes": procs,
             "editor_count": len(procs), "gpu": _gpu_line(), "mcp_responsive": False,
             "level": None}
    responsive, level, error = _ping_editor(mcp_url, ping_timeout_s)
    state["mcp_responsive"] = responsive
    state["level"] = level
    if error:
        # A failed level read on a responsive endpoint is surfaced as its
        # own field — the verdict still tracks MCP responsiveness.
        state["level_error" if responsive else "mcp_error"] = error
    state["verdict"] = ("healthy" if state["mcp_responsive"] else
                        ("wedged_or_starting" if procs else "editor_not_running"))
    return state


def editor_recover(project_path: str = DEFAULT_PROJECT, editor_exe: str = DEFAULT_EDITOR_EXE,
                   wait_s: float = 120.0) -> dict:
    """The proven recovery sequence (L46/L51/L67 + Pass 27), in order:
    inventory -> dismiss crash-reporter/modals -> if editor alive but MCP
    wedged, taskkill it -> move Saved/Autosaves aside (kills the Restore
    Packages modal) -> relaunch VISIBLE (never hidden) -> poll MCP until it
    answers -> report editor_state. One cycle; if MCP still does not answer
    after wait_s, the result says so plainly instead of looping."""
    if not IS_WINDOWS:
        return _not_windows("editor_recover")
    steps = []
    inv = desktop_window_inventory(only_visible=True)
    steps.append({"step": "inventory", "windows": inv.get("count")})
    crash_wins = [w for w in inv.get("windows", [])
                  if "crash" in (w.get("title") or "").lower() or "UnrealCrashReportClient" in (w.get("class") or "")]
    if crash_wins:
        d = dialog_dismiss(title_contains="Crash")
        steps.append({"step": "dismiss_crash_reporter", "result": d.get("results")})
    st = editor_state()
    steps.append({"step": "state_before", "verdict": st["verdict"], "editor_count": st["editor_count"]})
    if st["mcp_responsive"]:
        return {"ok": True, "tool": "editor_recover", "action": "none_needed", "steps": steps, "state": st}
    if st["editor_count"]:
        try:
            kp = subprocess.run(["taskkill", "/F", "/IM", "UnrealEditor.exe"],
                                capture_output=True, text=True, timeout=60)
            steps.append({"step": "taskkill", "exit_code": kp.returncode,
                          "out": (kp.stdout or kp.stderr or "")[:200]})
        except Exception as e:
            steps.append({"step": "taskkill", "error": f"{type(e).__name__}: {e}"[:200]})
        time.sleep(5)
    proj_dir = os.path.dirname(project_path)
    aside = _run_ps(
        "$src = Join-Path '__DIR__' 'Saved\\Autosaves'\n"
        "if (Test-Path $src) { $dst = Join-Path '__DIR__' ('Saved\\Autosaves_aside_' + (Get-Date -Format 'yyyyMMdd_HHmmss'))\n"
        "  Move-Item $src $dst; [ordered]@{ moved_to = $dst } | ConvertTo-Json } else { [ordered]@{ moved_to = $null } | ConvertTo-Json }"
        .replace("__DIR__", proj_dir.replace("'", "''")), timeout=60)
    steps.append({"step": "autosaves_aside", "result": aside})
    launch = _run_ps(
        "$p = Start-Process -FilePath '__EXE__' -ArgumentList '\"__PROJ__\"' -PassThru\n"
        "[ordered]@{ ok = $true; pid = $p.Id } | ConvertTo-Json"
        .replace("__EXE__", editor_exe.replace("'", "''")).replace("__PROJ__", project_path.replace("'", "''")),
        timeout=60)
    steps.append({"step": "relaunch_visible", "result": launch})
    deadline = time.time() + wait_s
    final = None
    while time.time() < deadline:
        time.sleep(10)
        final = editor_state()
        if final["mcp_responsive"]:
            break
    return {"ok": bool(final and final["mcp_responsive"]), "tool": "editor_recover",
            "action": "recovered" if final and final["mcp_responsive"] else "mcp_still_unresponsive",
            "steps": steps, "state": final}


def crash_diagnose(project_path: str = DEFAULT_PROJECT, hours: float = 24.0) -> dict:
    """Mine the newest crash folder + logs + GPU-driver evidence and return a
    structured diagnosis: crash type, error line, callstack head, whether the
    nvlddmkm driver signature is present, and recent driver/editor event-log
    entries. Evidence first; the caller decides what to do with it."""
    if not IS_WINDOWS:
        return _not_windows("crash_diagnose")
    proj_dir = os.path.dirname(project_path)
    script = r"""
$proj = '__DIR__'
$out = [ordered]@{}
$crashRoot = Join-Path $proj 'Saved\Crashes'
if (Test-Path $crashRoot) {
  $dirs = Get-ChildItem $crashRoot -Directory | Sort-Object LastWriteTime -Descending | Select-Object -First 3
  $out.crash_folders = @($dirs | ForEach-Object { [ordered]@{ name = $_.Name; modified = $_.LastWriteTime.ToString('o') } })
  if ($dirs) {
    $ctx = Get-ChildItem $dirs[0].FullName -Filter '*.runtime-xml' | Select-Object -First 1
    if (-not $ctx) { $ctx = Get-ChildItem $dirs[0].FullName -Filter '*.xml' | Select-Object -First 1 }
    if ($ctx) {
      $xml = Get-Content $ctx.FullName -Raw
      $out.crash_context_file = $ctx.Name
      if ($xml -match '<CrashType>([^<]*)</CrashType>') { $out.crash_type = $Matches[1] }
      if ($xml -match '<ErrorMessage>([^<]*)</ErrorMessage>') { $out.error_message = $Matches[1] }
      if ($xml -match '<GameName>([^<]*)</GameName>') { $out.game = $Matches[1] }
      $cs = [regex]::Matches($xml, '<CallStack>(.*?)</CallStack>', 'Singleline')
      if ($cs.Count -gt 0) { $out.callstack_head = ($cs[0].Groups[1].Value -split "`n" | Select-Object -First 12) -join "`n" }
    }
    $mini = Get-ChildItem $dirs[0].FullName -Filter '*.dmp' | Select-Object -First 1
    if ($mini) { $out.minidump = $mini.Name; $out.minidump_bytes = $mini.Length }
  }
} else { $out.crash_folders = @() }
$logDir = Join-Path $proj 'Saved\Logs'
if (Test-Path $logDir) {
  $log = Get-ChildItem $logDir -Filter '*.log' | Sort-Object LastWriteTime -Descending | Select-Object -First 1
  if ($log) {
    $out.latest_log = $log.Name
    $tail = Get-Content $log.FullName -Tail 4000
    $out.driver_hits = @($tail | Select-String -Pattern 'nvlddmkm|gpudmp|GPU Crash|Device Removed|DXGI_ERROR' | Select-Object -First 10 | ForEach-Object { $_.Line.Trim() })
    $out.error_hits = @($tail | Select-String -Pattern 'LogWindows: Error:|Infinite loop|Runaway loop|Fatal error' | Select-Object -First 10 | ForEach-Object { $_.Line.Trim() })
  }
}
$out | ConvertTo-Json -Depth 5
""".replace("__DIR__", proj_dir.replace("'", "''"))
    data = _run_ps(script, timeout=90)
    if not isinstance(data, dict):
        return {"ok": False, "tool": "crash_diagnose", "error": "diagnose_failed", "raw": str(data)[:500]}
    data["tool"] = "crash_diagnose"
    data.setdefault("ok", True)
    sig = []
    if data.get("driver_hits"):
        sig.append("gpu_driver_signature_present")
    if data.get("error_message"):
        sig.append("crash_context_error: " + str(data["error_message"])[:160])
    data["signals"] = sig
    data["summary"] = ("Latest crash folder: " + (data.get("crash_folders") or [{}])[0].get("name", "none") +
                       "; type: " + str(data.get("crash_type")) +
                       "; driver-signature hits in log: " + str(len(data.get("driver_hits") or [])))
    return data


_PS_TEXT_ENTRY = r"""
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type @"
using System;
using System.Runtime.InteropServices;
public class TextEntryNative {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint dx, uint dy, uint data, IntPtr extra);
  [DllImport("user32.dll", SetLastError=true)] public static extern uint SendInput(uint n, INPUT[] inputs, int size);
  [StructLayout(LayoutKind.Sequential)]
  public struct KEYBDINPUT { public ushort wVk; public ushort wScan; public uint dwFlags; public uint time; public IntPtr dwExtraInfo; }
  [StructLayout(LayoutKind.Sequential)]
  public struct MOUSEINPUT { public int dx; public int dy; public uint mouseData; public uint dwFlags; public uint time; public IntPtr dwExtraInfo; }
  [StructLayout(LayoutKind.Explicit)]
  public struct INPUTUNION { [FieldOffset(0)] public KEYBDINPUT ki; [FieldOffset(0)] public MOUSEINPUT mi; }
  [StructLayout(LayoutKind.Sequential)]
  public struct INPUT { public uint type; public INPUTUNION u; }
  public static int SendTextUnicode(string text) {
    var list = new System.Collections.Generic.List<INPUT>();
    foreach (char c in text) {
      var d = new INPUT(); d.type = 1; d.u.ki = new KEYBDINPUT{ wVk=0, wScan=c, dwFlags=0x0004, time=0, dwExtraInfo=IntPtr.Zero };
      var u = new INPUT(); u.type = 1; u.u.ki = new KEYBDINPUT{ wVk=0, wScan=c, dwFlags=0x0006, time=0, dwExtraInfo=IntPtr.Zero };
      list.Add(d); list.Add(u);
    }
    var arr = list.ToArray();
    return (int)SendInput((uint)arr.Length, arr, Marshal.SizeOf(typeof(INPUT)));
  }
  public static void RightClick(int x, int y) {
    SetCursorPos(x, y);
    System.Threading.Thread.Sleep(150);
    mouse_event(0x0008, 0, 0, 0, IntPtr.Zero);
    System.Threading.Thread.Sleep(80);
    mouse_event(0x0010, 0, 0, 0, IntPtr.Zero);
  }
}
"@
$text = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__TEXT_B64__'))
$wantTitle = '__TITLE__'
$wantPid = __PID__
$method = '__METHOD__'
$root = [System.Windows.Automation.AutomationElement]::RootElement

function Find-TargetWindow {
  if ($wantPid -gt 0) {
    $c = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ProcessIdProperty, $wantPid)
    return $root.FindFirst([System.Windows.Automation.TreeScope]::Children, $c)
  }
  if ($wantTitle) {
    $all = $root.FindAll([System.Windows.Automation.TreeScope]::Children,
      (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Window)))
    foreach ($w in $all) { if ($w.Current.Name -like "*$wantTitle*") { return $w } }
    return $null
  }
  $fg = [TextEntryNative]::GetForegroundWindow()
  if ($fg -ne [IntPtr]::Zero) {
    return [System.Windows.Automation.AutomationElement]::FromHandle($fg)
  }
  return $null
}

function Get-FieldValues($win) {
  $vals = New-Object System.Collections.ArrayList
  if (-not $win) { return $vals }
  $types = @([System.Windows.Automation.ControlType]::Edit,
             [System.Windows.Automation.ControlType]::Document,
             [System.Windows.Automation.ControlType]::ComboBox)
  foreach ($ct in $types) {
    $els = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants,
      (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, $ct)))
    foreach ($el in $els) {
      $v = $null
      $vp = $null
      if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) { $v = $vp.Current.Value }
      if ($null -eq $v) {
        $tp = $null
        if ($el.TryGetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern, [ref]$tp)) {
          try { $v = $tp.DocumentRange.GetText(-1) } catch {}
        }
      }
      if ($null -ne $v) { [void]$vals.Add([ordered]@{ type = $ct.ProgrammaticName; value = $v }) }
    }
  }
  return $vals
}

function Test-Landed($win, $text) {
  foreach ($f in (Get-FieldValues $win)) {
    if ($f.value -and $f.value.Contains($text)) {
      $v = $f.value; if ($v.Length -gt 300) { $v = $v.Substring(0, 300) }
      return $v
    }
  }
  return $null
}

$win = Find-TargetWindow
$attempts = New-Object System.Collections.ArrayList
$routeUsed = $null
$readback = $null
if (-not $win) {
  [ordered]@{ ok = $false; error = 'target_window_not_found'; title = $wantTitle; pid = $wantPid } | ConvertTo-Json -Depth 5
  exit
}
try { [void][TextEntryNative]::SetForegroundWindow([IntPtr]$win.Current.NativeWindowHandle) } catch {}
Start-Sleep -Milliseconds 350

$routes = @()
if ($method -eq 'auto') { $routes = @('sendinput', 'uia_value', 'clipboard_paste') } else { $routes = @($method) }
foreach ($route in $routes) {
  $detail = ''
  try {
    if ($route -eq 'sendinput') {
      $sent = [TextEntryNative]::SendTextUnicode($text)
      $detail = "events_accepted=$sent of $($text.Length * 2)"
      Start-Sleep -Milliseconds 500
    } elseif ($route -eq 'uia_value') {
      $el = [System.Windows.Automation.AutomationElement]::FocusedElement
      if (-not $el) { throw 'no focused element' }
      $vp = $null
      if (-not $el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) { throw 'focused element has no ValuePattern' }
      if ($vp.Current.IsReadOnly) { throw 'focused element is read-only' }
      $vp.SetValue($text)
      $detail = 'SetValue on focused element'
      Start-Sleep -Milliseconds 400
    } elseif ($route -eq 'clipboard_paste') {
      Set-Clipboard -Value $text
      Start-Sleep -Milliseconds 250
      $el = [System.Windows.Automation.AutomationElement]::FocusedElement
      if (-not $el) { throw 'no focused element' }
      $r = $el.Current.BoundingRectangle
      if ($r.Width -le 0) { throw 'focused element has no bounds' }
      [TextEntryNative]::RightClick([int]($r.X + $r.Width / 2), [int]($r.Y + $r.Height / 2))
      Start-Sleep -Milliseconds 900
      $nameCond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, 'Paste')
      $cands = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $nameCond)
      $invoked = $false
      foreach ($c in $cands) {
        $ip = $null
        if ($c.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$ip)) {
          $ip.Invoke(); $invoked = $true; break
        }
      }
      if (-not $invoked) { throw 'no invokable Paste element after right-click' }
      $detail = 'clipboard set + Paste invoked'
      Start-Sleep -Milliseconds 500
    }
    $rb = Test-Landed $win $text
    if ($null -ne $rb) {
      [void]$attempts.Add([ordered]@{ route = $route; ok = $true; detail = $detail })
      $routeUsed = $route; $readback = $rb
      break
    }
    [void]$attempts.Add([ordered]@{ route = $route; ok = $false; detail = ($detail + '; text not found in any field after entry') })
  } catch {
    [void]$attempts.Add([ordered]@{ route = $route; ok = $false; detail = $_.Exception.Message })
  }
}
[ordered]@{ ok = ($null -ne $routeUsed); route_used = $routeUsed; verified = ($null -ne $routeUsed);
            readback = $readback; attempts = $attempts;
            window = $win.Current.Name } | ConvertTo-Json -Depth 5
"""


def desktop_text_entry(text: str, title_contains: str = "", pid: int = 0,
                       method: str = "auto") -> dict:
    """Enter text into a desktop field on the Windows host and READ IT BACK.

    Exists because synthetic keyboard input was long recorded as 'does not
    reach desktop apps' on this machine — a verdict Pass 34 retested fairly
    in the interactive session and OVERTURNED: the earlier failures were a
    session artifact (SSH/session-0 processes have no real desktop; clicks
    and window inventory only ever worked interactively, and so does the
    keyboard). Proven routes on Notepad staging (Pass 34, registry L99):

    - sendinput (PRIMARY): user32 SendInput with KEYEVENTF_UNICODE from an
      interactive-session process — layout-independent, works on any
      focused field. 28/28 events accepted, text read back in the document.
    - uia_value (fallback): UI Automation ValuePattern.SetValue on the
      focused element — exact read-back, but only for UIA-exposed fields.
    - clipboard_paste (fallback): Set-Clipboard + right-click + Invoke the
      'Paste' element — proven on the WinUI Notepad flyout/toolbar.
    - NOT viable here: the On-Screen Keyboard (osk.exe) — launching it
      from the lane's non-elevated interactive context fails with
      ERROR_ELEVATION_REQUIRED (740). Recorded so nobody retries it blind.

    Contract: the CALLER focuses the target field first (a mouse click —
    the proven route); this tool foregrounds the target window, enters the
    text via the chosen route(s), then verifies by scanning the window's
    UIA fields for the entered text. ok is true only when the text is
    READ BACK in a field. method: 'auto' tries sendinput -> uia_value ->
    clipboard_paste; a named method tries only that route. On-demand only;
    nothing here runs in the background (no-watchdog rule)."""
    if not IS_WINDOWS:
        return _not_windows("desktop_text_entry")
    if not text:
        return {"ok": False, "tool": "desktop_text_entry", "error": "empty_text"}
    if method not in ("auto", "sendinput", "uia_value", "clipboard_paste"):
        return {"ok": False, "tool": "desktop_text_entry", "error": "bad_method",
                "detail": "method must be auto, sendinput, uia_value, or clipboard_paste"}
    script = (_PS_TEXT_ENTRY
              .replace("__TEXT_B64__", base64.b64encode(text.encode("utf-8")).decode())
              .replace("__TITLE__", title_contains.replace("'", "''"))
              .replace("__PID__", str(int(pid or 0)))
              .replace("__METHOD__", method))
    data = _run_ps(script, timeout=120)
    if isinstance(data, dict) and "ok" in data:
        data["tool"] = "desktop_text_entry"
        return data
    return {"ok": False, "tool": "desktop_text_entry",
            "error": "text_entry_failed", "raw": str(data)[:500]}
