"""
The backend watches its own memory footprint, so a leak can never again swap
the machine to death quietly.

2026-12-10: the backend leaked to a 40.3 GB physical footprint over 17.6
hours (see services/objc_pool.py) and nothing said a word; RSS looked innocent
at about 400 MB because nearly all of it was in swap. RSS is therefore the
wrong number: on macOS this reads the physical footprint (task_info
TASK_VM_INFO, the same number `footprint` prints, swap included). Elsewhere it
falls back to RSS, which is at least honest about resident growth.

Budgets are growth over a startup baseline, not absolutes, because a healthy
fresh backend already carries a large flat block (measured the same day: about
1.3 GB of IOAccelerator graphics regions present within the first minute and
flat after, footprint about 2.0 GB total). The first check, a minute in, is
the baseline. Then, every two minutes:

  +750 MB   warn, once per episode, in the log and in status()
  +1.5 GB   shed the Grok Bot watcher AND the Muse chat-options watcher
            (round 2: the 2026-12-10 soak proved options was the biggest
            remaining leaker and this guardrail never shed it, so the slope
            only halved when Grok Bot went)
  +2.5 GB   also shed Muse observer bursts (its 30s backstop still runs)
  8 GB abs  shed everything whatever the baseline was

Shedding stops the growth; it cannot hand leaked memory back, which is why the
pool fix is the real repair and this is the guardrail behind it. Watchers come
back on their own when the footprint falls below the warn line again (a
restart resets everything). Local only: the numbers live in this process, the
log, and status(); nothing is sent anywhere.
"""
import asyncio
import ctypes
import ctypes.util
import logging
import os
import sys
import time
from typing import Any, Dict, Optional

logger = logging.getLogger("xod.footprint")

CHECK_EVERY_SEC = 120.0
FIRST_CHECK_SEC = 60.0          # let startup allocations land before the baseline
WARN_GROWTH = 750 * 1024 ** 2
SHED_WATCHERS_GROWTH = 1536 * 1024 ** 2
SHED_GROKBOT_GROWTH = SHED_WATCHERS_GROWTH   # old name, kept for readers
SHED_BURSTS_GROWTH = 2560 * 1024 ** 2
ABSOLUTE_SHED = 8 * 1024 ** 3

_SHED_LABELS = {"grokbot": "Grok Bot cards", "muse_options": "Muse chat options",
                "muse_bursts": "Muse card bursts (the slow backstop still runs)"}

_state: Dict[str, Any] = {"baseline": None, "current": None, "checked_at": None,
                          "warned": False, "shed": set(), "task": None}


def phys_footprint() -> Optional[int]:
    """This process's physical footprint in bytes (macOS, swap included), or
    RSS where there is no footprint to read. None when even that fails."""
    if sys.platform == "darwin":
        try:
            libc = ctypes.CDLL(ctypes.util.find_library("c"))
            buf = ctypes.create_string_buffer(512)
            count = ctypes.c_uint(128)
            # TASK_VM_INFO = 22; phys_footprint sits at offset 144 in
            # task_vm_info_data_t (virtual_size, region_count, page_size, then
            # sixteen uint64 fields). Verified against `footprint` live.
            if libc.task_info(libc.mach_task_self(), 22, buf, ctypes.byref(count)) == 0:
                value = ctypes.c_uint64.from_buffer(buf, 144).value
                if value:
                    return int(value)
        except Exception:
            pass
    try:
        import psutil
        return int(psutil.Process(os.getpid()).memory_info().rss)
    except Exception:
        return None


def evaluate(current: Optional[int], now: Optional[float] = None) -> Dict[str, Any]:
    """One guardrail decision from one reading. Split from the loop so tests
    can drive it with numbers instead of a real leak."""
    now = time.time() if now is None else now
    if current is None:
        return status()
    _state["current"], _state["checked_at"] = int(current), now
    if _state["baseline"] is None:
        _state["baseline"] = int(current)
        logger.info(f"Memory guardrail: startup footprint {current / 1024 ** 3:.2f} GB is the baseline")
        return status()
    growth = int(current) - int(_state["baseline"])
    shed = set()
    if growth >= SHED_WATCHERS_GROWTH or current >= ABSOLUTE_SHED:
        shed.update(("grokbot", "muse_options"))
    if growth >= SHED_BURSTS_GROWTH or current >= ABSOLUTE_SHED:
        shed.add("muse_bursts")
    if growth < WARN_GROWTH and current < ABSOLUTE_SHED:
        if _state["shed"] or _state["warned"]:
            logger.info("Memory guardrail: footprint back inside budget; watchers restored")
        _state["warned"] = False
        shed = set()
    elif growth >= WARN_GROWTH and not _state["warned"]:
        _state["warned"] = True
        logger.warning(
            f"Memory guardrail: backend footprint {current / 1024 ** 3:.2f} GB, "
            f"{growth / 1024 ** 3:.2f} GB over its startup baseline. Something is "
            f"leaking; watchers shed themselves if it keeps growing, and a restart "
            f"of Xod hands the memory back.")
    if shed != _state["shed"]:
        newly = shed - _state["shed"]
        if newly:
            logger.warning(f"Memory guardrail: shedding {', '.join(sorted(newly))} "
                           f"(footprint {current / 1024 ** 3:.2f} GB) to stop the growth")
        _state["shed"] = shed
    return status()


def shed(name: str) -> bool:
    """True while the named watcher is shed (see module docstring)."""
    return name in (_state.get("shed") or set())


def status() -> Dict[str, Any]:
    base, cur = _state.get("baseline"), _state.get("current")
    return {"baseline_bytes": base, "footprint_bytes": cur,
            "growth_bytes": (cur - base) if (base is not None and cur is not None) else None,
            "checked_at": _state.get("checked_at"), "warned": bool(_state.get("warned")),
            "shed": sorted(_state.get("shed") or []),
            "shed_labels": [_SHED_LABELS.get(n, n) for n in sorted(_state.get("shed") or [])]}


async def _loop() -> None:
    await asyncio.sleep(FIRST_CHECK_SEC)
    while True:
        try:
            evaluate(phys_footprint())
        except Exception as e:
            logger.debug(f"memory guardrail check skipped: {e}")
        await asyncio.sleep(CHECK_EVERY_SEC)


def start() -> None:
    t = _state.get("task")
    if t is None or t.done():
        _state["task"] = asyncio.get_running_loop().create_task(_loop())
