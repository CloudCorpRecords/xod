"""
Xod's supervision of the Underkeel inference server — the engine Xod is powered by.

Underkeel is its own program with its own server (OpenAI-shaped, plus a native
/api/status that names the engine, the model it holds, and that model's weight
size). Xod's relationship to it, in order:

  1. ADOPT: a server already answering on Underkeel's port — started by the
     person, or by the standalone managed Underkeel service — is used as it is.
     Adoption is recorded (the engine's status says the answering server is an
     external instance) and logged. Xod never starts a second one on the same
     port, and never kills a server it didn't start (stopping one only unloads
     its model).
  2. START: nothing answering and Xod needs it (Underkeel is the chosen
     provider): start it from the configured binary (the "underkeel_path"
     setting, XOD_UNDERKEEL_PATH, or the usual install places) with the chosen
     model, under the memory budget, and wait until it answers. The start
     decision is serialized twice over: an in-process lock, and an OS file
     lock (DATA_DIR/underkeel-spawn.lock) that every Xod backend process on
     the machine contends for, so a double launch, a restart that overlaps
     the old backend, or two backends at once still start exactly one server.
     A child Xod already started is never started over: while it is alive,
     ensure_running() waits for it to answer instead of spawning another.
  3. KEEP: while Underkeel is Xod's engine, watch it. A server that dies is
     started again — the chat path and autoconnect's check both come through
     ensure_running().
  4. STOP: the person can turn it off (services/local_servers.py). That choice
     sticks: the "underkeel_off" setting records it, and nothing starts the
     server again until the person picks Underkeel again
     (services/setup_wizard.py's choose() clears it). Turning it off never
     strands Xod: every other provider keeps working exactly as before. And
     when the backend itself shuts down (app/main.py's shutdown hook), it
     stops only a server it started; an adopted one is left running.

What the server holds is the loaded model's weights (its /api/status reports
weight_bytes); a server Xod started also has a process family whose RSS is the
truer number. Both feed services/model_budget.py (engine "underkeel"), so the
RAM budget sees Underkeel like the other engines.
"""
import asyncio
import hashlib
import logging
import os
import re
import shutil
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, Optional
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

# The cross-process start lock: every Xod backend on this machine takes it before
# starting an Underkeel, so exactly one of them ever does (see _spawn_guard).
SPAWN_LOCK = DATA_DIR / "underkeel-spawn.lock"


def _version_family(version: Any) -> Optional[str]:
    """The family a version string belongs to: its major number ("0.4.2" -> "0").
    None when there is no usable version string."""
    if not version:
        return None
    head = str(version).strip().split(".", 1)[0]
    return head or None


_BINARY_FAMILY: Any = ...  # ... = not looked up yet; None = looked up, unknown


def _binary_family() -> Optional[str]:
    """The version family of the Underkeel binary Xod would start, looked up once.
    None when there is no binary or it won't say: adoption then goes by name alone."""
    global _BINARY_FAMILY
    if _BINARY_FAMILY is ...:
        _BINARY_FAMILY = None
        binary = binary_path()
        if binary:
            try:
                out = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=5)
                m = re.search(r"\d+\.\d+(?:\.\d+)?", out.stdout or "")
                if m:
                    _BINARY_FAMILY = _version_family(m.group(0))
            except Exception:
                pass
    return _BINARY_FAMILY


def _adoptable(st: Dict[str, Any]) -> bool:
    """A probed status worth adopting: Underkeel by name (probe() already checks)
    and, when both the answering server and the binary Xod would start report a
    version, from the same family. A different family's server on the port is
    never silently used, and never a reason to start a second one on top of it."""
    fam = _version_family(st.get("version"))
    if fam is None:
        return True
    bfam = _binary_family()
    return bfam is None or fam == bfam


@contextmanager
def _spawn_guard() -> Iterator[bool]:
    """One starter at a time, across every Xod backend process on this machine:
    an OS file lock on SPAWN_LOCK, the same idiom as services/run_checkpoint.py's
    lease(). Yields False instead of waiting when another backend already holds
    it — that backend is starting the server this one wanted, and the caller
    probes for it instead. The lock releases when the handle closes, so a
    crashed backend never wedges it."""
    SPAWN_LOCK.parent.mkdir(parents=True, exist_ok=True)
    handle = SPAWN_LOCK.open("a+b")
    try:
        locked = False
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                handle.write(b"1")
                handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except OSError:
            locked = False
        yield locked
    finally:
        handle.close()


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


# Optional Windows CPU distribution. The ordinary distribution has no engine
# directory. Do not scan for arbitrary executables or infer trust from a filename.
BUNDLED_CPU = "underkeel-0.4.3-491dc8e-windows-x64-cpu.exe"
PREVIOUS_CPU = "underkeel-0.4.3-290393d-windows-x64-cpu.exe"
BUNDLED_CPU_SHA256 = "4a1a4ad6c851377abedd8f9243cf5966899c5c37d76788791b47734bd8bcf1b9"
PREVIOUS_CPU_SHA256 = "b6377fb0cba4c708fcd5851a2ba1a92bed7a6d3aa75ff005c5c596f880062fc2"


def _bundled_cpu(resources: Path) -> Optional[str]:
    folder = resources / "underkeel"
    binary = folder / BUNDLED_CPU
    try:
        expected = BUNDLED_CPU_SHA256
        # Keep the previous package usable during backend-only updates.
        # Never silently downgrade on a broken link or a failed integrity check.
        if not binary.exists() and not binary.is_symlink():
            binary = folder / PREVIOUS_CPU
            expected = PREVIOUS_CPU_SHA256
        if (not binary.is_file() or binary.is_symlink() or folder.is_symlink()
                or binary.resolve().parent != resources.resolve() / "underkeel"):
            return None
        with binary.open("rb") as stream:
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(131072), b""):
                digest.update(chunk)
        if digest.hexdigest() == expected:
            return str(binary)
        logger.warning("Ignoring bundled Underkeel CPU server: checksum mismatch")
    except (OSError, RuntimeError):
        logger.warning("Cannot verify bundled Underkeel CPU server")
    return None


def binary_path() -> Optional[str]:
    """The Underkeel program, where Xod can start it: a configured path first, then the usual places."""
    from app.services.storage import get_setting
    for cand in (get_setting("underkeel_path", ""), os.environ.get("XOD_UNDERKEEL_PATH", "")):
        if cand and Path(cand).is_file():
            return cand
    if os.name == "nt" and os.environ.get("XOD_PACKAGED") == "1":
        bundled = _bundled_cpu(Path(__file__).resolve().parents[3])
        if bundled:
            return bundled
    home = Path.home()
    name = "underkeel.exe" if os.name == "nt" else "underkeel"
    for cand in (home / "underkeel-main" / "target" / "release" / name,
                 home / ".underkeel" / "bin" / name,
                 Path("/usr/local/bin/underkeel"), Path("/opt/homebrew/bin/underkeel")):
        if cand.is_file():
            return str(cand)
    return shutil.which("underkeel")


_STORES = ("~/.underkeel/models", "~/.lmstudio/models", "~/.cache/gguf-models")


def models_folder() -> str:
    """Use an existing install's model store consistently across list, serve and pull."""
    from app.services.storage import get_setting
    folder = os.environ.get("UNDERKEEL_MODELS") or get_setting("underkeel_models_dir", "")
    if folder and Path(folder).is_absolute() and Path(folder).is_dir():
        return str(folder)
    return ""


def launch_options(server_binary: Optional[str] = None) -> Dict[str, Any]:
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    folder = models_folder()
    overrides = {}
    if server_binary and Path(server_binary).name in (BUNDLED_CPU, PREVIOUS_CPU):
        overrides["UNDERKEEL_CPU"] = "1"
    if folder:
        overrides["UNDERKEEL_MODELS"] = folder
    # On Windows the 0.4.2 CUDA server can exit during batched prompt prefill.
    # Apply the smaller batch only to that server, respecting explicit tuning.
    if (server_binary and os.name == "nt" and "LLM_PREFILL_BATCH" not in os.environ
            and Path(server_binary).name.lower() == "underkeel-0.4.2-windows-x64-cuda.exe"):
        overrides["LLM_PREFILL_BATCH"] = "2"
    if overrides:
        options["env"] = {**os.environ, **overrides}
    return options


def _model_file_gb(model: str) -> Optional[float]:
    """The model's size on disk, from the stores the server itself scans (the same
    ones its /api/models lists). Its ids are names for the files — phi4:mini for the
    Phi-4-mini GGUF — so the match is on the name with separators removed. None
    when no file matches."""
    raw = Path(model).stem if "/" in (model or "") else (model or "")
    want = re.sub(r"[^a-z0-9]", "", raw.lower())
    if not want:
        return None
    best: Optional[float] = None
    for store in (models_folder(), *_STORES):
        if not store:
            continue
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
        self.adopted = False                     # the answering server is external: not Xod's to stop
        self.adopted_version: Optional[str] = None
        self._lock: Optional[asyncio.Lock] = None

    # ------------------------------------------------------------ finding it

    async def probe(self, timeout: float = 1.5) -> Optional[Dict[str, Any]]:
        """The server's own status, if what answers on its port is Underkeel. Anything
        else on the port is not adopted (the port is Underkeel's by configuration, but
        the name check is what makes adoption safe)."""
        try:
            from app.services import engine_probe
            base = native_base()
            async with httpx.AsyncClient(**engine_probe.options(base, timeout)) as client:
                res = await client.get(f"{base}/api/status")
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

    def _note_answering(self, st: Dict[str, Any]) -> Dict[str, Any]:
        """Record who the answering server belongs to. Ours (this process started
        it) is supervision as before; anyone else's is an adopted external
        instance: used as it is, never started over, never stopped by Xod. The
        adoption is logged once, when it is first noticed."""
        if self.ours_running():
            self.adopted = False
        else:
            if not self.adopted:
                logger.info(f"Underkeel adopted on port {_port()} (external instance, version "
                            f"{st.get('version') or 'unknown'}, model "
                            f"{st.get('loaded_model') or 'none loaded'}): Xod did not start "
                            "it and will not stop it")
            self.adopted = True
            self.adopted_version = st.get("version") or self.adopted_version
        self.model = st.get("loaded_model") or self.model
        return st

    def _checked(self, st: Dict[str, Any]) -> Dict[str, Any]:
        """An answering server, adopted if it may be: a different version family
        is an honest refusal, never a reason to start a second one on its port."""
        if not self.ours_running() and not _adoptable(st):
            raise RuntimeError(f"An Underkeel from a different version family "
                               f"({st.get('version')}) is already serving on port {_port()}. "
                               "Xod won't use it, and won't start a second one on the same "
                               "port: stop it, or point Xod at the matching Underkeel.")
        return self._note_answering(st)

    async def _wait_for_ours(self, timeout: float = 60) -> Optional[Dict[str, Any]]:
        """Our own server process is alive but has not answered a probe yet (still
        loading, or the machine is busy). Wait for it: starting a second one over
        it is how duplicate servers pile up. Returns its status, or None when the
        process died while waiting (the caller then makes a fresh start decision).
        Raises when it stays alive but silent past the timeout."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            st = await self.probe(timeout=3.0)
            if st is not None:
                return self._note_answering(st)
            if not self.ours_running():
                self.restarts += 1          # ours died: the next start is a restart
                self.proc = None
                return None
            await asyncio.sleep(1)
        raise RuntimeError("Underkeel (started by Xod) is running but not answering; "
                           "Xod won't start a second one over it.")

    async def ensure_running(self, model: Optional[str] = None) -> Dict[str, Any]:
        """Underkeel answering, starting it if it isn't (and it wasn't turned off).
        Returns its status. Raises RuntimeError with the honest reason when it can't."""
        self.last_used = time.time()
        from app.services.inference_control import require_enabled
        require_enabled()
        if user_off():
            raise RuntimeError(OFF_MESSAGE)
        st = await self.probe()
        if st is not None:
            return self._checked(st)       # adopted: already there, whoever started it
        async with self._lk():
            while True:
                if self.ours_running():
                    st = await self._wait_for_ours()
                    if st is not None:
                        return st
                    continue                # ours died while waiting: fresh decision below
                st = await self.probe()
                if st is not None:
                    return self._checked(st)
                # A managed service may be mid-restart: one more look before starting our own.
                await asyncio.sleep(1.0)
                st = await self.probe()
                if st is not None:
                    return self._checked(st)
                # Another Xod backend on this machine may be starting the server
                # right now. The spawn lock serializes that decision across
                # processes: whoever holds it starts (or has started) the one
                # server; everyone else probes for it and adopts it.
                deadline = time.time() + 240
                while True:
                    with _spawn_guard() as locked:
                        if locked:
                            return await self._start_locked(model)
                    st = await self.probe(timeout=3.0)
                    if st is not None:
                        return self._checked(st)
                    if time.time() > deadline:
                        raise RuntimeError("Another Xod process is starting Underkeel and it "
                                           "still isn't answering; Xod won't start a second "
                                           "one on the same port.")
                    await asyncio.sleep(1.0)

    async def _start_locked(self, model: Optional[str] = None) -> Dict[str, Any]:
        """Start the one server, and wait until it answers. The caller holds the
        in-process lock and the cross-process spawn guard, and has just probed:
        nothing is answering. Raises RuntimeError with the honest reason."""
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
        # A managed service can finish starting while the memory gate runs.
        # Check again inside the cross-process lease before launching a child.
        from app.services.inference_control import require_enabled
        existing = await self.probe()
        require_enabled()
        if user_off():
            raise RuntimeError(OFF_MESSAGE)
        if existing is not None:
            return self._checked(existing)
        cmd = [binary, "serve", "--port", str(_port())]
        if model:
            cmd += ["--model", model]
        SERVER_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(SERVER_LOG, "wb") as log:     # the child keeps its own handle; a fresh log each start
            self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=log,
                                         cwd=str(Path.home()), **launch_options(binary))
        self.model = model
        deadline = time.time() + 240
        while time.time() < deadline:
            st = await self.probe(timeout=3.0)
            if st is not None:
                self.started_at = time.time()
                self.last_error = None
                self.adopted = False
                self.model = st.get("loaded_model") or model
                logger.info(f"Underkeel serving on port {_port()} (started by Xod, "
                            f"pid {self.proc.pid if self.proc else 'unknown'})")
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
        kill: services/local_servers.py unloads its model instead, and a backend
        shutdown (app/main.py) leaves it running for the same reason."""
        p, self.proc = self.proc, None
        if p and p.poll() is None:
            p.terminate()
            try:
                await asyncio.to_thread(p.wait, 8)
            except Exception:
                p.kill()
        elif self.adopted:
            logger.info(f"Underkeel on port {_port()} is an adopted external instance: "
                        "leaving it running")
        self.adopted = False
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
                "last_used": self.last_used, "user_off": user_off(), "binary": binary_path(),
                "adopted": self.adopted, "adopted_version": self.adopted_version,
                "child_pid": self.proc.pid if self.proc else None}


underkeel_engine = UnderkeelEngine()
