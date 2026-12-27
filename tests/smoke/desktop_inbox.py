"""Run inbox smoke prompts through a real Electron window, capturing its actual SSE responses."""
import asyncio
import json
import os
from pathlib import Path
import socket
import sys

import httpx
import uvicorn


class DesktopInbox:
    def __init__(self, app, folder):
        index = sys.argv.index("--desktop")
        self.binary, self.shell = [str(Path(a).resolve(strict=True)) for a in sys.argv[index+1:index+3]]
        self.folder = folder
        self.server = uvicorn.Server(uvicorn.Config(app, lifespan="off", timeout_keep_alive=1,
                                                    timeout_graceful_shutdown=15,
                                                    access_log=False, log_level="warning"))
        self.node = self.task = None
        self.expected = []

    async def start(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        profile = os.environ["XOD_DATA_DIR"]
        env = dict(os.environ, XOD_PORT=str(sock.getsockname()[1]), HOME=profile, USERPROFILE=profile)
        self.task = asyncio.create_task(self.server.serve(sockets=[sock]))
        while not self.server.started:
            if self.task.done():
                await self.task
                raise RuntimeError("Test backend failed to start")
            await asyncio.sleep(.1)
        self.node = await asyncio.create_subprocess_exec(
            "node", str(Path(__file__).with_name("desktop_chat.cjs")), self.binary, self.shell,
            str(self.folder), "--inbox", env=env, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, limit=4*1024*1024)

    async def __aenter__(self):
        if self.node is None:
            await self.start()
        return self

    async def __aexit__(self, *exc):
        pass  # Keep this window alive across all three turns.

    async def post(self, path, **kwargs):
        payload = kwargs["json"]
        assert path == "/api/chat" and payload["active_workspace_path"] == str(self.folder)
        # Only send the new user text. The renderer supplies its own history, session and workspace.
        request = dict(prompt=payload["messages"][-1]["content"], session=payload.get("session_id"),
                       expected=self.expected, restore=getattr(self, "restore", None),
                       reloadAt=getattr(self, "reload_at", 1))
        self.node.stdin.write((json.dumps(request)+"\n").encode())
        await self.node.stdin.drain()
        async with asyncio.timeout(360):
            while line := await self.node.stdout.readline():
                if line.startswith(b"TURN "):
                    print("PASS desktop send, workspace, session and visible result", self.expected)
                    return httpx.Response(200, text=json.loads(line[5:]), request=httpx.Request("POST", path))
                print(line.decode(errors="replace").rstrip())
        raise RuntimeError("Electron closed before returning the stream")

    async def close(self):
        try:
            if self.node:
                self.node.stdin.close()
                code = await asyncio.wait_for(self.node.wait(), timeout=25)
                assert code == 0, code
        finally:
            if self.task:
                self.server.should_exit = True
                await asyncio.wait_for(self.task, timeout=25)
                assert not self.server.server_state.tasks and not self.server.server_state.connections
                print("PASS desktop test server drained")
