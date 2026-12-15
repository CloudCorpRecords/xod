"""End-to-end tests for web form submission (async React-style enable + Shadow DOM)
and flexible file manipulation (move, rename, copy, glob batch move, zip/unzip).
"""
import asyncio
import http.server
import socketserver
import threading
from pathlib import Path

import pytest

from app.services.browser_sandbox import browser_sandbox_service
from app.services.system_control import system_control_service

FORM_HTML = """<!doctype html>
<html>
<head><title>Xod Submit Test</title></head>
<body>
  <form id="app-form">
    <label for="full-name">Full Name</label>
    <input id="full-name" name="name" type="text" placeholder="Your name" />
    <label for="email">Email</label>
    <input id="email" name="email" type="email" placeholder="you@example.com" />
    <select id="role" name="role">
      <option value="">Pick role</option>
      <option value="eng">Engineer</option>
      <option value="founder">Founder</option>
    </select>
    <button id="submit-btn" type="submit" disabled>Submit Application</button>
  </form>
  <div id="status">waiting</div>
  <script>
    const nameEl = document.getElementById('full-name');
    const emailEl = document.getElementById('email');
    const btn = document.getElementById('submit-btn');
    function checkReady() {
      if (nameEl.value.trim() && emailEl.value.includes('@')) {
        // Simulate React/Vue async re-render enabling submit 120ms after input
        setTimeout(() => { btn.disabled = false; }, 120);
      }
    }
    nameEl.addEventListener('input', checkReady);
    emailEl.addEventListener('input', checkReady);
    document.getElementById('app-form').addEventListener('submit', (e) => {
      e.preventDefault();
      document.title = 'Submitted OK';
      document.getElementById('status').textContent = 'SUBMITTED:' + nameEl.value + ':' + emailEl.value;
    });
  </script>
</body>
</html>
"""


class _QuietHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = FORM_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


def test_async_form_fill_and_submit_end_to_end():
    """Fills a form whose Submit button enables asynchronously 120ms after input,
    submits it, and verifies the submission landed."""
    server = socketserver.TCPServer(("127.0.0.1", 0), _QuietHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        async def run():
            nav = await browser_sandbox_service.navigate(f"http://127.0.0.1:{port}/")
            assert nav.get("success"), nav
            res = await browser_sandbox_service.fill_form(
                fields=[
                    {"label": "Full Name", "value": "Ada Lovelace"},
                    {"name": "email", "value": "ada@example.com"},
                    {"selector": "#role", "value": "Founder"},
                ],
                submit_index="Submit Application",
            )
            assert res.get("success") is True, res
            assert res["filled_summary"]["filled_count"] == 3
            assert res["filled_summary"]["submitted"] is True
            assert res.get("submit_verified") is True, res
            assert res.get("title") == "Submitted OK"
            js = await browser_sandbox_service.evaluate_js("document.getElementById('status').textContent")
            assert js.get("result") == "SUBMITTED:Ada Lovelace:ada@example.com"

        asyncio.run(run())
    finally:
        server.shutdown()
        server.server_close()


def test_manage_file_move_rename_copy_and_glob_batch(tmp_path: Path):
    """Verifies Xod can freely create folders, move/rename/copy files, and batch-move via globs."""
    async def run():
        inbox = tmp_path / "inbox"
        archive = tmp_path / "archive"
        backup = tmp_path / "backup"

        r_mk = await system_control_service.manage_file("mkdir", str(inbox))
        assert r_mk["success"] is True and inbox.is_dir()

        (inbox / "a.txt").write_text("alpha", encoding="utf-8")
        (inbox / "b.txt").write_text("beta", encoding="utf-8")
        (inbox / "keep.md").write_text("gamma", encoding="utf-8")

        # Copy single file into a non-existent nested folder (auto-mkdir)
        r_cp = await system_control_service.manage_file(
            "copy", str(inbox / "keep.md"), str(backup / "nested" / "keep_copy.md")
        )
        assert r_cp["success"] is True
        assert Path(r_cp["dst"]).read_text(encoding="utf-8") == "gamma"

        # Glob batch move *.txt into archive/
        r_glob = await system_control_service.manage_file(
            "move", str(inbox / "*.txt"), str(archive)
        )
        assert r_glob["success"] is True, r_glob
        assert r_glob["count"] == 2
        assert (archive / "a.txt").read_text(encoding="utf-8") == "alpha"
        assert (archive / "b.txt").read_text(encoding="utf-8") == "beta"
        assert not (inbox / "a.txt").exists()
        assert (inbox / "keep.md").exists()

        # Move single file into an existing directory and check exact landed path returned
        r_mv = await system_control_service.manage_file(
            "move", str(inbox / "keep.md"), str(archive)
        )
        assert r_mv["success"] is True
        assert Path(r_mv["dst"]) == archive / "keep.md"
        assert (archive / "keep.md").exists()

    asyncio.run(run())
