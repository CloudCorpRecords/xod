"""
Xod's supervision of the Underkeel inference server — the engine Xod is powered by.

Underkeel is its own program with its own server (OpenAI-shaped, plus a native
/api/status that names the engine, the model it holds, and that model's weight
size). Xod's relationship to it, in order:

  1. ADOPT: a server already answering on Underkeel's port — started by the
     person, or by the standalone managed Underkeel service — is used as it is.
     Xod never starts a second one on the same port, and never kills a server
     it didn't start (stopping one only unloads its model).
  2. START: nothing answering and Xod needs it (Underkeel is the chosen
     provider): start it from the configured binary (the "underkeel_path"
     setting, XOD_UNDERKEEL_PATH, or the usual install places) with the chosen
     model, under the memory budget, and wait until it answers.
  3. KEEP: while Underkeel is Xod's engine, watch it. A server that dies is
     started again — the chat path and autoconnect's check both come through
     ensure_running().
  4. STOP: the person can turn it off (services/local_servers.py). That choice
     sticks: the "underkeel_off" setting records it, and nothing starts the
     server again until the person picks Underkeel again
     (services/setup_wizard.py's choose() clears it). Turning it off never
     strands Xod: every other provider keeps working exactly as before.

What the server holds is the loaded model's weights (its /api/status reports
weight_bytes); a server Xod started also has a process family whose RSS is the
truer number. Both feed services/model_budget.py (engine "underkeel"), so the
RAM budget sees Underkeel like the other engines.
"""
import asyncio
import logging
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import httpx

from app.paths import DATA_DIR

logger = logging.getLogger("xod.underkeel")

OFF_KEY = "underkeel_off"
OFF_MESSAGE = ("Underkeel is turned off. Pick Underkeel in the model menu to turn it back on, "
               "or choose another model.")
DEFAULT_BASE = "http://127.0.0.1:11435/v1"

# The server's own log, for the same reason as the built-in engine's: a pipe nobody
# reads fills up and freezes the process mid-task.
SERVER_LOG = DATA_DIR / "underkeel.log"


def native_base() -> str:
    from app.services.llm import llm_service
    return llm_service.get_underkeel_native_base()


def _port() -> int:
    return urlparse(native_base()).port or 11435


def user_off() -> bool:
    """The person turned Underkeel off: supervision leaves it off until it's picked again."""
    from app.services.storage import get_setting
    return get_setting(OFF_KEY, "") == "1"


def set_user_off(off: bool) -> None:
    from app.services.storage import set_setting
    set_setting(OFF_KEY, "1" if off else "")


def binary_path() -> Optional[str]:
    """The Underkeel program, where Xod can start it: a configured path first, then the usual places."""
    from app.services.storage import get_setting
    for cand in (get_setting("underkeel_path", ""), os.environ.get("XOD_UNDERKEEL_PATH", "")):
        if cand and Path(cand).is_file():
            return cand
    home = Path.home()
    for cand in (home / "underkeel-main" / "target" / "release" / "underkeel",
                 home / ".underkeel" / "bin" / "underkeel",
                 Path("/usr/local/bin/underkeel"), Path("/opt/homebrew/bin/underkeel")):
        if cand.is_file():
            return str(cand)
    return shutil.which("underkeel")


_STORES = ("~/.underkeel/models", "~/.lmstudio/models", "~/.cache/gguf-models")


def _model_file_gb(model: str) -> Optional[float]:
    """The model's size on disk, from the stores the server itself scans (the same
    ones its /api/models lists). Its ids are names for the files — phi4:mini for the
    Phi-4-mini GGUF — so the match is on the name with separators removed. None
    when no file matches."""
    import re
    raw = Path(model).stem if "/" in (model or "") else (model or "")
    want = re.sub(r"[^a-z0-9]", "", raw.lower())
    if not want:
        return None
    best: Optional[float] = None
    for store in _STORES:
        d = Path(store).expanduser()
        if not d.is_dir():
            continue
        for f in d.rglob("*.gguf"):
            name = re.sub(r"[^a-z0-9]", "", f.stem.lower())
            if want in name:
                try:
                    gb = f.stat().st_size / 1024 ** 3
                except OSError:
                    continue
                if best is None or gb < best:
                    best = gb
    return best


def _estimate_gb(model: str) -> float:
    """The footprint to gate a start on, before the server exists to ask: the model's
    real file size when it can be found on disk (phi4:mini is 2.5 GB — a blind guess
    would overstate it past a small Mac's whole budget and refuse a start that fits),
    else LM Studio's unknown-size fallback. The file size IS the price: the server's
    resident footprint for a GGUF is its weights (its own weight_bytes matches the
    file size once loaded), so the generic file+35% estimate is never added on top —
    it priced a 30.64 GB Qwen4 file at 41.4 GB and refused a load the machine holds.
    reconcile() corrects the ledger with the server's own weight_bytes once it
    answers."""
    gb = _model_file_gb(model)
    if gb:
        return round(gb, 2)
    return 7.0


def _log_tail(chars: int = 600) -> str:
    try:
        with open(SERVER_LOG, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - chars))
            return f.read().decode(errors="replace").strip()
    except OSError:
        return ""


class UnderkeelEngine:
    def __init__(self) -> None:
        self.proc: Optional[subprocess.Popen] = None
        self.model: Optional[str] = None        # the model the answering server holds (last seen)
        self.started_at: Optional[float] = None  # when a server Xod started began answering
        self.last_error: Optional[str] = None
        self.restarts = 0                        # times a server that died was started again
        self.last_used: Optional[float] = None
        self._lock: Optional[asyncio.Lock] = None

    # ------------------------------------------------------------ finding it

    async def probe(self, timeout: float = 1.5) -> Optional[Dict[str, Any]]:
        """The server's own status, if what answers on its port is Underkeel. Anything
        else on the port is not adopted (the port is Underkeel's by configuration, but
        the name check is what makes adoption safe)."""
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                res = await client.get(f"{native_base()}/api/status")
            if res.status_code == 200:
                st = res.json()
                if st.get("engine") == "underkeel":
                    return st
        except Exception:
            pass
        return None

    def ours_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    async def running(self) -> bool:
        return await self.probe() is not None

    async def responsive(self) -> bool:
        """The health check: is the server still answering?"""
        return await self.probe(timeout=3.0) is not None

    def family_rss_gb(self) -> Optional[float]:
        if not self.ours_running():
            return None
        from app.services.local_servers import _family_rss_gb
        return _family_rss_gb(self.proc.pid)  # type: ignore[union-attr]

    # ------------------------------------------------------------ starting and stopping

    def _lk(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    async def ensure_running(self, model: Optional[str] = None) -> Dict[str, Any]:
        """Underkeel answering, starting it if it isn't (and it wasn't turned off).
        Returns its status. Raises RuntimeError with the honest reason when it can't."""
        self.last_used = time.time()
        if user_off():
            raise RuntimeError(OFF_MESSAGE)
        st = await self.probe()
        if st is not None:
            self.model = st.get("loaded_model") or self.model
            return st                       # adopted: already there, whoever started it
        async with self._lk():
            st = await self.probe()
            if st is not None:
                self.model = st.get("loaded_model") or self.model
                return st
            # A managed service may be mid-restart: one more look before starting our own.
            await asyncio.sleep(1.0)
            st = await self.probe()
            if st is not None:
                self.model = st.get("loaded_model") or self.model
                return st
            binary = binary_path()
            if not binary:
                raise RuntimeError("Underkeel isn't running, and Xod couldn't find the Underkeel program "
                                   "to start it. Start Underkeel yourself, or set its path in the "
                                   "\"underkeel_path\" setting.")
            if self.proc is not None and self.proc.poll() is not None:
                self.restarts += 1          # ours died: this start is a restart
                self.proc = None
            if model:
                # The load this start performs goes through the same budget gate as every
                # other engine's (services/model_budget.py), before anything starts. A
                # refusal raises ModelBudgetRefused: no partial start, no silent failure.
                from app.services import model_budget
                await model_budget.model_budget.require_load("underkeel", model, _estimate_gb(model), "underkeel_engine")
            cmd = [binary, "serve", "--port", str(_port())]
            if model:
                cmd += ["--model", model]
            SERVER_LOG.parent.mkdir(parents=True, exist_ok=True)
            with open(SERVER_LOG, "wb") as log:     # the child keeps its own handle; a fresh log each start
                self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=log,
                                             cwd=str(Path.home()))
            self.model = model
            deadline = time.time() + 240
            while time.time() < deadline:
                st = await self.probe(timeout=3.0)
                if st is not None:
                    self.started_at = time.time()
                    self.last_error = None
                    self.model = st.get("loaded_model") or model
                    logger.info(f"Underkeel serving on port {_port()} (started by Xod)")
                    if self.model:
                        try:
                            from app.services import model_budget
                            gb = self.family_rss_gb()
                            if gb is None and st.get("weight_bytes"):
                                gb = round(st["weight_bytes"] / 1024 ** 3, 2)
                            model_budget.model_budget.note_loaded("underkeel", self.model, gb, "underkeel_engine")
                        except Exception:
                            pass
                    return st
                if self.proc is not None and self.proc.poll() is not None:
                    # Our child is gone. Had another Underkeel answered in the meantime, the
                    # probe above would have adopted it; nothing answering means it failed.
                    self.last_error = _log_tail() or f"exit code {self.proc.returncode}"
                    self.proc = None
                    if model:
                        from app.services import model_budget
                        model_budget.model_budget.note_load_failed("underkeel", model, "underkeel_engine")
                    raise RuntimeError(f"Underkeel didn't start: {self.last_error}")
                await asyncio.sleep(1)
            await self.stop()
            if model:
                from app.services import model_budget
                model_budget.model_budget.note_load_failed("underkeel", model, "underkeel_engine")
            raise RuntimeError("Underkeel took too long to start.")

    async def stop(self) -> None:
        """Stops the server Xod started. An adopted server is not Xod's process to
        kill: services/local_servers.py unloads its model instead."""
        p, self.proc = self.proc, None
        if p and p.poll() is None:
            p.terminate()
            try:
                await asyncio.to_thread(p.wait, 8)
            except Exception:
                p.kill()
        self.started_at = None

    async def restart(self, model: Optional[str] = None, why: str = "") -> Dict[str, Any]:
        """Stops Xod's server and starts it again: for one that stopped answering."""
        async with self._lk():
            if self.ours_running():
                logger.warning(f"Restarting Underkeel: {why}")
                self.restarts += 1
                await self.stop()
        return await self.ensure_running(model)

    def status(self) -> Dict[str, Any]:
        return {"ours_running": self.ours_running(), "model": self.model, "port": _port(),
                "since": self.started_at, "last_error": self.last_error, "restarts": self.restarts,
                "last_used": self.last_used, "user_off": user_off(), "binary": binary_path()}


underkeel_engine = UnderkeelEngine()
