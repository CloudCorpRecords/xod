"""
FIX C: a memory budget for local models, enforced before any load, with one ledger
for every engine (defect: DEFECT-LOCAL-MODEL-MEMORY-CAP-2026-11-02; lifecycle:
LOCAL-ENGINE-LIFECYCLE-2026-10-31).

The 2026-11-02 incident, in one line: LM Studio held a 6.5 GB Gemma and Ollama held a
6.4 GB qwen on a 16 GB Mac at the same time; the models' GPU/unified footprint lands in
wired memory, which cannot page out, so everything else swapped until apps died. Each
engine had decided on its own. Nothing totalled the footprints against the machine.

What lives here:

  The gate (check_load / require_load): before ANY Xod-initiated local load (the
  built-in engine starting, an LM Studio load, an Ollama model a chat/vision/embedding
  request is about to pull in), the projected TOTAL local footprint after the load is
  checked against the machine: at most 40% of physical RAM across all engines
  combined, and the load must still leave at least 25% of RAM free. Over budget the
  load does not happen: the decision routes the work to the configured cloud provider,
  or, with no cloud configured, the request is queued with an honest
  "waiting for memory" status (see the queue below). Never a silent failure, never a
  partial load, never "load anyway".

  The ledger (DATA_DIR/model-load-ledger.jsonl, next to usage_ledger.jsonl): every
  load, unload, refusal, queueing and externally-observed load/unload across the
  built-in engine, Ollama and LM Studio, with engine, model, estimated footprint,
  observed footprint and whether Xod initiated it. The gate reads the same ledger, so
  the engines can no longer make independent decisions that sum past the machine.
  Engines Xod does not manage are OBSERVED into the ledger (reconcile()), never
  silently controlled.

  Idle unload, completed: the built-in engine's own idle stop stays in
  local_servers; this module adds the cross-engine half of the Oct 31 policy. Models
  XOD loaded into LM Studio / Ollama are unloaded after the grace period while the
  answering provider is elsewhere, and a memory-pressure event (surfaced by Computer
  Health) unloads idle Xod-managed models immediately, largest first. An engine the
  user started outside Xod keeps its app and its own models: those surface as
  suggestions (Tier 2, via Computer Health / the budget status), never an auto-unload
  and never a silent quit.

  Visibility (budget_status()): per-engine state, model and footprint against the
  budget, plus the waiting-for-memory queue. local_servers.report() carries it to the
  header surface, GET /api/model-budget serves it, and the Computer Health readout
  speaks the totals.

  Swap semantics (1.1.84): a pick is a SWAP, not an addition. Every engine here
  except Ollama holds one working model at a time, and its own load path evicts
  the resident model as part of the load (Underkeel's /api/models/load releases
  the old arena before allocating the new one; an LM Studio load unloads the
  active model first; the built-in engine stops its old model). So the gate
  judges the AFTER-SWAP state: the residents the load itself evicts stop
  counting before the new model is added. The 2026-12-06 refusal got this
  wrong twice over: it priced a qwen3-moe pick on top of everything the ledger
  remembered (37.8 GB, over a 19.2 GB cap) when the only model actually
  resident was the 12.1 GB gpt-oss the pick would have replaced — and then
  queued the pick as "waiting for memory" for memory that would never free
  itself. Now the decision is computed from the LIVE reconciled state (the
  engines' own status at decision time, never the ledger's memory alone), and
  a refusal carries what it counted: every resident (model, engine, GB), the
  swap it already accounted for, and the concrete unloads that would make the
  load fit. "Waiting for memory" is claimed only when a load is genuinely in
  flight, and the refusal names that load as the blocker.

  The Underkeel judgment (1.1.86): the cap is the wrong instrument for the
  Underkeel server. It is a single-residency server — a load is a swap, it
  holds exactly one model, and it reports that model's real footprint itself
  (weight_bytes) — yet on 2026-12-06 a cold pick of Qwen4-35B-A3B-Q4_K_M on a
  48 GB Mac was refused: the load path priced it with the generic estimate
  (the 30.64 GB file + the 35% context allowance = 41.4 GB) against the
  19.2 GB cap, a cap NO 30 GB model can ever pass, while the machine's real
  constraint — the free-memory floor — was never the binding question. The
  server then held the model (30.63 GB by its own weight_bytes) all evening
  with the machine healthy. So an Underkeel pick is priced at the model's
  REAL size (the server-reported weight when known, else the on-disk GGUF
  size — see llm.load_underkeel_model) and judged on the floor alone: the
  after-swap resident total must leave at least the floor of the machine's
  RAM outside local models. Other engines' residents still count against
  it, a pick that would breach the floor is still refused with the real
  numbers named, and a second pick while an Underkeel load is still landing
  waits (the server loads serially). The 40% cap and the available-memory
  floor keep their standing semantics for the built-in engine, LM Studio
  and Ollama — multi-residency risk is what the cap exists for.

Estimates: a model's footprint is estimated as its file size plus a context
allowance (35% of file size, at least 0.5 GB, for the KV cache and runtime overhead).
Calibrated on the incident itself: the qwen's 4.7 GB file was observed resident at
6.43 GB (file x 1.37). The ledger records the observed footprint after every load, so
a bad estimate is visible, never hidden.

The budget is per-machine (the defect's own words): the defaults are the 40% cap
and the 25% free floor, and XOD_MODEL_BUDGET_FRAC / XOD_MODEL_FREE_FLOOR_FRAC
override them for a machine whose owner decides otherwise. XOD_MODEL_BUDGET=off
turns the gate and the model unloads off entirely (the ledger still records what
the load paths do). Test suites that fake the hardware (a stand-in Ollama whose
"4.5 GB model" consumes no memory) set the off switch for their sandbox, the way
they already set XOD_SPEECH=off; production keeps the defaults.
"""
import asyncio
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from app.paths import DATA_DIR

logger = logging.getLogger("xod.model_budget")

GB = 1024 ** 3
BUDGET_FRAC = 0.40            # total local footprint, all engines, <= 40% of RAM
FREE_FLOOR_FRAC = 0.25        # a load must still leave >= 25% of RAM free
CONTEXT_ALLOWANCE_FRAC = 0.35
CONTEXT_ALLOWANCE_MIN_GB = 0.5
PRESSURE_IDLE_SEC = 60        # under pressure, "idle" means unused for this long
PENDING_CONFIRM_SEC = 180     # an approved load the observer never sees within this
                              # window is treated as a load that did not land

LEDGER_PATH = DATA_DIR / "model-load-ledger.jsonl"
QUEUE_PATH = DATA_DIR / "model-budget-queue.json"

ENGINES = ("builtin", "lm_studio", "ollama", "underkeel")


def estimate_gb(file_gb: float, bounded_kv_gb: Optional[float] = None) -> float:
    """Estimated resident footprint of a model from its file size (see module docstring).
    When `bounded_kv_gb` is set (e.g. 4096-token KV cap on an 8 GB Mac), use that
    bounded context allowance instead of the unbounded 35% allowance."""
    if bounded_kv_gb is not None:
        return round(file_gb + max(0.35, float(bounded_kv_gb)), 2)
    return round(file_gb + max(CONTEXT_ALLOWANCE_MIN_GB, file_gb * CONTEXT_ALLOWANCE_FRAC), 2)


def resolve_8gb_catalog_tension(total_gb: float, available_gb: float, model: str, est_gb: float) -> Dict[str, Any]:
    """Resolves the 40% cap vs 8 GB catalog pick tension (Section 2c / 3.2):
    - On <= 4.5 GB machines, local chat models are disallowed (cloud-only relay).
    - On 8 GB machines (total_gb <= 9.0), a 4B 4-bit model (2.5 GB weights) runs with
      a bounded 4096-token KV cache (0.55 GB allowance -> 3.05 GB total <= 3.20 GB 40% cap).
    - If loading 3.05 GB would leave less than the 25% free floor (2.0 GB), automatically
      recommend steering down to Qwen3.5-2B-MLX-4bit (1.8 GB) or Cloud."""
    low = (model or "").lower()
    if total_gb <= 4.5:
        return {
            "adjusted_est_gb": est_gb,
            "bounded_kv_tokens": None,
            "steered_model": None,
            "cloud_only_class": True,
        }
    if total_gb <= 9.0 and ("4b" in low or abs(est_gb - 4.0) < 0.15):
        bounded_est = 3.05
        floor_gb = total_gb * FREE_FLOOR_FRAC
        steered = "mlx-community/Qwen3.5-2B-MLX-4bit" if (available_gb - bounded_est) < floor_gb else None
        return {
            "adjusted_est_gb": bounded_est,
            "bounded_kv_tokens": 4096,
            "steered_model": steered,
            "cloud_only_class": False,
        }
    return {
        "adjusted_est_gb": est_gb,
        "bounded_kv_tokens": None,
        "steered_model": None,
        "cloud_only_class": False,
    }


def evaluate_budget(total_gb: float, available_gb: float, resident_gb: float,
                    new_gb: float, replace_gb: float = 0.0,
                    budget_frac: float = BUDGET_FRAC,
                    free_floor_frac: float = FREE_FLOOR_FRAC,
                    enforce_cap: bool = True,
                    floor_basis: str = "available") -> Dict[str, Any]:
    """The budget math, pure. replace_gb is the footprint the load path itself frees
    first (the built-in engine stops its old model before starting a new one; an LM
    Studio load unloads the currently loaded model first; Ollama replaces nothing).

    enforce_cap=False drops the 40%-of-RAM cap check (the free floor still
    applies); floor_basis="total" judges the floor on the machine's RAM
    itself — total minus the after-load resident total — instead of on the
    momentary available counter. Both exist for the Underkeel judgment (see
    ModelBudget._judge): a single-residency server's pick is a swap into a
    server that holds exactly one model, priced at the model's real size,
    and the binding question is whether the machine keeps its free floor
    outside local models — not whether one big model fits a cap written
    for several engines sharing a machine."""
    budget_gb = total_gb * budget_frac
    projected_gb = resident_gb - replace_gb + new_gb
    free_after_gb = (total_gb - projected_gb) if floor_basis == "total" \
        else (available_gb - new_gb)
    free_floor_gb = total_gb * free_floor_frac
    # Two DIFFERENT checks, and each reason names its own check, so wherever
    # either one surfaces (a refusal, the queue, the brain line) it cannot be
    # read as one rule contradicting itself: the memory budget is a CAP on
    # what local models may hold together; the free-memory floor is a FLOOR
    # under what must stay free for the rest of the computer.
    reasons = []
    if enforce_cap and projected_gb > budget_gb:
        reasons.append(
            f"memory budget: local models would hold {projected_gb:.1f} GB, over the "
            f"{budget_gb:.1f} GB cap ({budget_frac * 100:.0f}% of {total_gb:.0f} GB RAM)")
    # A free floor of 0 turns this check off (the per-machine override's "no
    # floor"); the production default is 0.25 and the check always applies there.
    if free_floor_frac > 0 and free_after_gb < free_floor_gb:
        if free_after_gb < 0:
            # Never print a negative "free" figure — it reads as a bug. Say
            # what is missing, in positive terms.
            reasons.append(
                f"free-memory floor: loading needs {abs(free_after_gb):.1f} GB more than "
                f"this computer can spare while keeping {free_floor_gb:.1f} GB free "
                f"({free_floor_frac * 100:.0f}% of RAM)")
        else:
            reasons.append(
                f"free-memory floor: loading would leave {free_after_gb:.1f} GB free, "
                f"under the {free_floor_gb:.1f} GB floor ({free_floor_frac * 100:.0f}% of RAM)")
    return {"allowed": not reasons, "reasons": reasons, "budget_gb": round(budget_gb, 2),
            "projected_gb": round(projected_gb, 2), "free_after_gb": round(free_after_gb, 2),
            "free_floor_gb": round(free_floor_gb, 2)}


ENGINE_NAMES = {"builtin": "the built-in engine", "lm_studio": "LM Studio",
                "ollama": "Ollama", "underkeel": "Underkeel"}


def format_residents(rows: List[Dict[str, Any]]) -> str:
    """The residents a decision counted, in plain words: name, engine, size."""
    return ", ".join(f"{r['model']} in {ENGINE_NAMES.get(r['engine'], r['engine'])} "
                     f"({r['gb']:.1f} GB)" for r in rows)


class ModelBudgetRefused(RuntimeError):
    """A local load the budget refused. Carries the decision so callers can route the
    work (cloud) or show the honest status (queued, waiting for memory)."""

    def __init__(self, decision: Dict[str, Any]):
        self.decision = decision
        d = decision
        msg = (f"Not loading {d['model']} in {d['engine']}: " + "; ".join(d["reasons"]) + ".")
        if d.get("route") == "cloud":
            msg += " A cloud model is configured, so this work can run there instead."
        elif d.get("queued"):
            if d.get("suggested_unloads"):
                msg += (f" Unloading {format_residents(d['suggested_unloads'])} "
                        f"would make room for it.")
            elif d.get("transient"):
                blockers = d.get("blocked_by") or []
                who = (f"{blockers[0]['model']} is still loading"
                       if blockers else "Another load is still in progress")
                msg += f" It is queued as waiting for memory while {who}."
            elif "transient" in d:
                msg += " Pick a smaller model, or free memory or raise the local memory cap in Settings → AI model."
            else:
                msg += " It is queued as waiting for memory."
        super().__init__(msg)


# ---------------------------------------------------------------- defaults (real machine)

def _machine() -> Dict[str, float]:
    import psutil
    vm = psutil.virtual_memory()
    return {"total_gb": round(vm.total / GB, 2), "available_gb": round(vm.available / GB, 2)}


def _cloud_configured() -> bool:
    try:
        from app.services.llm import llm_service
        return bool(llm_service.get_available_tiers().get("cloud_ready"))
    except Exception:
        return False


async def _observe() -> Dict[str, Any]:
    """Live per-engine resident models, from the engines' own APIs (observed footprint
    is what the engine reports: Ollama's resident size, LM Studio's model size, the
    built-in engine's process-family RSS, Underkeel's weight_bytes)."""
    from app.services import local_servers
    snap: Dict[str, Any] = {"answering": local_servers.answering(),
                            "engines": {e: {"running": False, "models": []} for e in ENGINES}}
    try:
        from app.services.local_engine import local_engine
        if local_engine.running() and local_engine.repo:
            gb = local_servers._family_rss_gb(local_engine.proc.pid) if local_engine.proc else None
            snap["engines"]["builtin"] = {"running": True, "models": [
                {"model": local_engine.repo, "gb": gb, "in_use": snap["answering"]["provider"] == "xod"}]}
    except Exception as e:
        logger.debug(f"builtin observe failed: {e}")

    async def observe_lm_studio():
        try:
            from app.services.llm import llm_service
            st = await llm_service.get_lmstudio_status()
            if st.get("online"):
                models = [{"model": m["key"], "gb": m.get("size_gb"),
                           "in_use": snap["answering"]["provider"] == "lm_studio"}
                          for m in st.get("models", []) if m.get("is_loaded") and m.get("type") != "embedding"]
                snap["engines"]["lm_studio"] = {"running": True, "models": models}
        except Exception as e:
            logger.debug(f"lm_studio observe failed: {e}")

    async def observe_ollama():
        try:
            import httpx
            from app.services.ollama_hub import root
            from app.services import engine_probe
            base = root()
            async with httpx.AsyncClient(**engine_probe.options(base, 2.0)) as c:
                r = await c.get(f"{base}/api/ps")
            if r.status_code == 200:
                models = [{"model": m.get("name"), "gb": round((m.get("size") or 0) / GB, 2),
                           "in_use": snap["answering"]["provider"] == "ollama"}
                          for m in r.json().get("models", []) if "embed" not in (m.get("name") or "")]
                snap["engines"]["ollama"] = {"running": True, "models": models}
        except Exception as e:
            logger.debug(f"ollama observe failed: {e}")

    async def observe_underkeel():
        try:
            from app.services.llm import llm_service
            st = await llm_service.get_underkeel_status(with_models=False)
            if st.get("online"):
                loaded = st.get("loaded_model") or {}
                models = [{"model": loaded["key"], "gb": st.get("weight_gb"),
                           "in_use": snap["answering"]["provider"] == "underkeel"}] if loaded.get("key") else []
                snap["engines"]["underkeel"] = {"running": True, "models": models}
        except Exception as e:
            logger.debug(f"underkeel observe failed: {e}")

    # Each probe owns one entry. Wait for all three before pricing a load.
    await asyncio.gather(observe_lm_studio(), observe_ollama(), observe_underkeel())
    return snap


async def _unload(engine: str, model: str) -> bool:
    """Unload ONE model from an engine Xod manages models in. Never quits an app:
    LM Studio, Ollama and the Underkeel server themselves keep running; only the
    model leaves memory. (Stopping a server Xod started is local_servers' job.)"""
    try:
        if engine == "builtin":
            from app.services.local_engine import local_engine
            if local_engine.repo == model:
                await local_engine.stop()
                return True
            return False
        if engine == "lm_studio":
            from app.services.llm import llm_service
            st = await llm_service.get_lmstudio_status()
            for m in st.get("models", []):
                if m.get("key") == model and m.get("instance_id"):
                    r = await llm_service.unload_lmstudio_model(m["instance_id"])
                    return bool(r.get("success"))
            return False
        if engine == "ollama":
            import httpx
            from app.services.ollama_hub import root
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.post(f"{root()}/api/generate", json={"model": model, "keep_alive": 0})
            return r.status_code < 300
        if engine == "underkeel":
            import httpx
            from app.services.llm import llm_service
            async with httpx.AsyncClient(timeout=30) as c:
                r = await c.post(f"{llm_service.get_underkeel_native_base()}/api/models/unload", json={})
                llm_service.forget_underkeel_status()
            return r.status_code < 300
    except Exception as e:
        logger.warning(f"unload {engine}/{model} failed: {e}")
    return False


# ---------------------------------------------------------------- the gate + ledger

class ModelBudget:
    def __init__(self, machine_fn: Callable[[], Dict[str, float]] = _machine,
                 observer: Optional[Callable[[], Any]] = None,
                 unloder: Optional[Callable[[str, str], Any]] = None,
                 cloud_fn: Callable[[], bool] = _cloud_configured,
                 ledger_path: Path = LEDGER_PATH, queue_path: Path = QUEUE_PATH,
                 budget_frac: float = BUDGET_FRAC, free_floor_frac: float = FREE_FLOOR_FRAC):
        self._machine_fn = machine_fn
        self._observer = observer or _observe
        self._unloder = unloder or _unload
        self._cloud_fn = cloud_fn
        self._ledger_path = Path(ledger_path)
        self._queue_path = Path(queue_path)
        self._budget_frac = budget_frac
        self._free_floor_frac = free_floor_frac
        self._lock = threading.Lock()
        self._resident: Dict[str, Dict[str, Any]] = {}   # "engine|model" -> entry
        self._pending: Dict[str, float] = {}             # approved loads not yet observed
        self._loaded = False

    # ------------------------------------------------------------ ledger IO

    def _append(self, event: Dict[str, Any]) -> None:
        event = {"at": time.time(), **event}
        try:
            with self._lock:
                self._ledger_path.parent.mkdir(parents=True, exist_ok=True)
                with open(self._ledger_path, "a") as fh:
                    fh.write(json.dumps(event) + "\n")
        except Exception as e:
            logger.warning(f"model ledger write failed: {e}")

    def _ensure_state(self) -> None:
        """Resident state is the ledger, replayed. Loaded once, then kept live."""
        if self._loaded:
            return
        self._loaded = True
        try:
            for line in self._ledger_path.read_text().splitlines():
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                self._replay(ev)
        except OSError:
            pass

    def _replay(self, ev: Dict[str, Any]) -> None:
        kind, key = ev.get("kind"), f"{ev.get('engine')}|{ev.get('model')}"
        if kind in ("loaded", "observed_load"):
            prev = self._resident.get(key, {})
            self._resident[key] = {
                "engine": ev.get("engine"), "model": ev.get("model"),
                "est_gb": ev.get("est_gb") or prev.get("est_gb"),
                "observed_gb": ev.get("observed_gb", prev.get("observed_gb")),
                "managed": bool(ev.get("managed", prev.get("managed", False))),
                "loaded_at": ev.get("at") or prev.get("loaded_at"),
                "last_used_at": prev.get("last_used_at") or ev.get("at"),
            }
            self._pending.pop(key, None)
        elif kind in ("unloaded", "observed_unload", "load_failed"):
            self._resident.pop(key, None)
            self._pending.pop(key, None)

    # ------------------------------------------------------------ queue (waiting for memory)

    def _queue_read(self) -> List[Dict[str, Any]]:
        try:
            return json.loads(self._queue_path.read_text())
        except Exception:
            return []

    def _queue_write(self, rows: List[Dict[str, Any]]) -> None:
        try:
            self._queue_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._queue_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(rows, indent=1))
            tmp.replace(self._queue_path)
        except Exception as e:
            logger.warning(f"model queue write failed: {e}")

    def _queue_add(self, decision: Dict[str, Any]) -> None:
        rows = [r for r in self._queue_read() if not (
            r["engine"] == decision["engine"] and r["model"] == decision["model"])]
        row = {"engine": decision["engine"], "model": decision["model"],
               "est_gb": decision["est_gb"], "at": time.time(),
               "status": "waiting_for_memory", "reasons": decision["reasons"]}
        # A queue row is never bare: it carries what the refusal counted (the
        # live residents), the unloads that would make the pick fit, and
        # whether the wait is a genuine one (a load in flight, named in
        # blocked_by) or a standing block that only freeing memory resolves.
        for k in ("residents", "suggested_unloads", "swap", "transient", "blocked_by", "judged_by"):
            if k in decision:
                row[k] = decision[k]
        rows.append(row)
        self._queue_write(rows)

    def _queue_clear(self, engine: str, model: str) -> None:
        rows = self._queue_read()
        kept = [r for r in rows if not (r["engine"] == engine and r["model"] == model)]
        if len(kept) != len(rows):
            self._queue_write(kept)

    # ------------------------------------------------------------ state views

    @staticmethod
    def _footprint(entry: Dict[str, Any]) -> float:
        gb = entry.get("observed_gb")
        return float(gb) if gb is not None else float(entry.get("est_gb") or 0.0)

    def resident(self) -> List[Dict[str, Any]]:
        self._ensure_state()
        return [{**e, "gb": round(self._footprint(e), 2)} for e in self._resident.values()]

    def resident_gb(self) -> float:
        return round(sum(self._footprint(e) for e in self.resident()), 2)

    def budget_status(self) -> Dict[str, Any]:
        """Per-engine state, model and footprint against the budget, plus the queue.
        Sync and probe-free: it reads the ledger state and the machine's counters, so
        the header can render it any time. reconcile() keeps the state honest."""
        self._ensure_state()
        m = self._machine_fn()
        total, avail = m["total_gb"], m["available_gb"]
        resident = self.resident_gb()
        budget_gb = round(total * self._budget_frac, 2)
        engines = []
        for eng in ENGINES:
            models = [e for e in self.resident() if e["engine"] == eng]
            engines.append({
                "engine": eng,
                "state": "resident" if models else "off",
                "models": [{"model": e["model"], "gb": e["gb"], "managed": e["managed"],
                            "last_used_at": e.get("last_used_at")} for e in models],
                "gb": round(sum(e["gb"] for e in models), 2),
            })
        unmanaged_residents = [
            {"engine": e["engine"], "model": e["model"], "gb": e["gb"]}
            for e in self.resident()
            if not e.get("managed")
        ]
        unmanaged_gb = round(sum(e["gb"] for e in unmanaged_residents), 2)
        unmanaged_over = unmanaged_gb > budget_gb
        return {
            "total_ram_gb": total, "available_gb": avail,
            "budget_gb": budget_gb, "budget_frac": self._budget_frac,
            "free_floor_gb": round(total * self._free_floor_frac, 2),
            "resident_gb": resident, "over_budget": resident > budget_gb,
            "unmanaged_resident_gb": unmanaged_gb,
            "unmanaged_over_budget": unmanaged_over,
            "unmanaged_residents": unmanaged_residents,
            "unmanaged_policy": (
                "tier2_card_lockout_new_loads_reuse_or_cloud"
                if unmanaged_over else "normal"
            ),
            "engines": engines,
            "queue": self._queue_read(),
            "summary": (f"Local models are holding {resident:.1f} GB of the {budget_gb:.1f} GB "
                        f"budget on this {total:.0f} GB machine."),
        }

    def recent_events(self, limit: int = 20) -> List[Dict[str, Any]]:
        try:
            lines = self._ledger_path.read_text().splitlines()[-limit:]
            return [json.loads(x) for x in lines if x.strip()]
        except Exception:
            return []

    # ------------------------------------------------------------ observation

    async def reconcile(self) -> Dict[str, Any]:
        """Fold what the engines actually hold into the ledger. Models Xod did not
        load are recorded as observed (managed False): the ledger is the cross-engine
        truth, and observing is not controlling."""
        self._ensure_state()
        snap = await self._observer()
        seen = set()
        for eng, info in (snap.get("engines") or {}).items():
            for m in info.get("models", []):
                if not m.get("model"):
                    continue
                key = f"{eng}|{m['model']}"
                seen.add(key)
                cur = self._resident.get(key)
                if cur is None:
                    managed = key in self._pending
                    self._resident[key] = {
                        "engine": eng, "model": m["model"], "est_gb": None,
                        "observed_gb": m.get("gb"), "managed": managed,
                        "loaded_at": time.time(), "last_used_at": time.time(),
                    }
                    self._append({"kind": "observed_load", "engine": eng, "model": m["model"],
                                  "observed_gb": m.get("gb"), "managed": managed,
                                  "source": "reconcile"})
                    if managed:
                        self._queue_clear(eng, m["model"])
                elif m.get("gb") is not None:
                    cur["observed_gb"] = m["gb"]
                self._pending.pop(key, None)
        now = time.time()
        for key, entry in list(self._resident.items()):
            if key in seen:
                continue
            pend_at = self._pending.get(key)
            if pend_at is not None and now - pend_at < PENDING_CONFIRM_SEC:
                continue                      # an approved load that is still landing
            del self._resident[key]
            self._append({"kind": "observed_unload", "engine": entry["engine"],
                          "model": entry["model"], "managed": entry["managed"],
                          "source": "reconcile"})
        return snap

    # ------------------------------------------------------------ the gate

    def _swap_entries(self, engine: str, model: str) -> List[Dict[str, Any]]:
        """The residents a load in this engine evicts as part of loading, by
        that engine's own load path: every engine here except Ollama works
        one model at a time and puts the resident down to load the next
        (Underkeel's load releases the old arena first; LM Studio's load
        unloads the active model first; the built-in engine stops its old
        model). Ollama keeps models side by side, so a load there evicts
        nothing. Read from the reconciled state, so the swap is priced on
        what the engines actually hold, not on what the ledger remembers."""
        if engine == "ollama":
            return []
        return [e for e in self.resident()
                if e["engine"] == engine and e["model"] != model]

    def _replace_gb(self, engine: str, model: str) -> float:
        """What a load in this engine frees first, by that engine's own load path."""
        return round(sum(e["gb"] for e in self._swap_entries(engine, model)), 2)

    def _resident_rows(self) -> List[Dict[str, Any]]:
        """Every resident the gate is counting, as plain rows (engine, model, GB)."""
        return [{"engine": e["engine"], "model": e["model"], "gb": e["gb"]}
                for e in self.resident()]

    def _pending_blockers(self, exclude_key: str) -> List[Dict[str, Any]]:
        """Loads approved and still landing (in _pending, not yet observed):
        the only state in which 'waiting for memory' is a genuine wait."""
        out = []
        for key in self._pending:
            if key == exclude_key:
                continue
            eng, _, mod = key.partition("|")
            out.append({"engine": eng, "model": mod})
        return out

    def _judge(self, engine: str, total_gb: float, available_gb: float,
               resident_gb: float, new_gb: float, rep: float) -> Dict[str, Any]:
        """The one judgment, per engine kind. Underkeel is a single-residency
        server — a load there is a swap, the server holds exactly one model,
        and it reports that model's real footprint itself — so its picks are
        judged on the free-memory floor against the machine's RAM after the
        swap, with no 40% cap: the 2026-12-06 Qwen4 refusal (a 30.6 GB model
        priced at an estimated 41.4 GB against a 19.2 GB cap on a 48 GB
        machine whose server then held the model all evening) proved the
        cap is the wrong instrument for this engine. Every other engine
        keeps the standing cap + floor judgment, unchanged."""
        if engine == "underkeel":
            return evaluate_budget(total_gb, available_gb, resident_gb, new_gb, rep,
                                   self._budget_frac, self._free_floor_frac,
                                   enforce_cap=False, floor_basis="total")
        return evaluate_budget(total_gb, available_gb, resident_gb, new_gb, rep,
                               self._budget_frac, self._free_floor_frac)

    def _suggested_unloads(self, engine: str, model: str, est_gb: float,
                           rep: float, machine: Dict[str, float]) -> List[Dict[str, Any]]:
        """The concrete unloads that would make a refused load fit: residents
        beyond the ones the load's own swap already frees, largest first,
        accumulated until the after-unload state passes the same judgment
        the gate itself applies to this engine. The search prices an unload
        physically — a freed model raises the machine's available memory as
        well as lowering the resident total — which is exactly the state a
        fresh check sees after the unload.
        Empty when no set of unloads makes it fit (the pick alone is over)."""
        swapped = {(e["engine"], e["model"]) for e in self._swap_entries(engine, model)}
        cands = [r for r in self._resident_rows()
                 if (r["engine"], r["model"]) not in swapped and r["model"] != model]
        cands.sort(key=lambda r: r["gb"], reverse=True)
        chosen: List[Dict[str, Any]] = []
        freed = 0.0
        for r in cands:
            chosen.append(r)
            freed = round(freed + r["gb"], 2)
            verdict = self._judge(engine, machine["total_gb"],
                                  machine["available_gb"] + freed,
                                  self.resident_gb(), est_gb, rep + freed)
            if verdict["allowed"]:
                return chosen
        return []

    async def check_load(self, engine: str, model: str, est_gb: float, source: str,
                         replace_gb: Optional[float] = None) -> Dict[str, Any]:
        """The gate. Returns the decision; require_load() is the raising form.
        An already-resident model is not a load and is always allowed."""
        if not _enabled():
            return {"allowed": True, "disabled": True, "engine": engine, "model": model,
                    "est_gb": est_gb, "route": "load", "queued": False, "reasons": []}
        self._ensure_state()
        await self.reconcile()
        key = f"{engine}|{model}"
        if key in self._resident:
            self.note_used(engine, model)
            return {"allowed": True, "already_resident": True, "engine": engine,
                    "model": model, "est_gb": est_gb, "route": "load", "queued": False,
                    "reasons": []}
        m = self._machine_fn()
        # Swap semantics, priced on the state reconcile() just took from the
        # engines themselves: the residents this load's own path evicts stop
        # counting before the new model is added. A caller may still pass
        # replace_gb for a load path whose eviction the reconciled state
        # cannot see; it is honored only when the state shows no swap, so the
        # projection always subtracts on the same basis it added on.
        swap = self._swap_entries(engine, model)
        rep = round(sum(e["gb"] for e in swap), 2)
        if replace_gb is not None and rep == 0:
            rep = replace_gb
        tension = resolve_8gb_catalog_tension(m["total_gb"], m["available_gb"], model, est_gb)
        effective_est = tension["adjusted_est_gb"] if engine == "builtin" else est_gb
        verdict = self._judge(engine, m["total_gb"], m["available_gb"],
                              self.resident_gb(), effective_est, rep)
        if engine == "underkeel" and verdict["allowed"]:
            # The Underkeel server loads serially: while one of its loads
            # is still landing, a second pick cannot start. That refusal is
            # a genuine wait — the only one this gate raises without a
            # memory reason — and it names the load it waits on. A stale
            # pending entry (older than the confirm window) is not a load
            # in flight and blocks nothing.
            now = time.time()
            inflight = [{"engine": k.split("|", 1)[0], "model": k.split("|", 1)[1]}
                        for k, at in self._pending.items()
                        if k != key and k.startswith("underkeel|")
                        and now - at < PENDING_CONFIRM_SEC]
            if inflight:
                verdict = {**verdict, "allowed": False, "reasons": [
                    f"{inflight[0]['model']} is still loading in Underkeel; "
                    f"a second load waits for the first to land"]}
        residents = self._resident_rows()
        unmanaged_residents = [
            {"engine": e["engine"], "model": e["model"], "gb": e["gb"]}
            for e in self.resident()
            if not e.get("managed")
        ]
        decision = {"allowed": verdict["allowed"], "engine": engine, "model": model,
                    "est_gb": effective_est, "source": source, "route": "load", "queued": False,
                    "judged_by": "free_floor" if engine == "underkeel" else "cap_and_floor",
                    "bounded_kv_tokens": tension.get("bounded_kv_tokens"),
                    "steered_model": tension.get("steered_model"),
                    "residents": residents,
                    "swap": {"replaces": [{"engine": e["engine"], "model": e["model"],
                                           "gb": e["gb"]} for e in swap],
                             "freed_gb": rep},
                    "unmanaged_residents": unmanaged_residents,
                    "reasons": verdict["reasons"], **{k: verdict[k] for k in
                    ("budget_gb", "projected_gb", "free_after_gb", "free_floor_gb")}}
        if verdict["allowed"]:
            self._pending[key] = time.time()
            self._resident[key] = {"engine": engine, "model": model, "est_gb": est_gb,
                                   "observed_gb": None, "managed": True,
                                   "loaded_at": time.time(), "last_used_at": time.time()}
            self._append({"kind": "load_allowed", "engine": engine, "model": model,
                          "est_gb": est_gb, "managed": True, "source": source,
                          "projected_gb": verdict["projected_gb"],
                          "budget_gb": verdict["budget_gb"],
                          "swap_freed_gb": rep})
            self._queue_clear(engine, model)
        else:
            decision["route"] = "cloud" if self._cloud_fn() else "queue"
            decision["queued"] = decision["route"] == "queue"
            # A refusal is never bare: it names what it counted and the
            # unloads that would make the load fit, and it claims a genuine
            # wait only when another load is actually in flight (named).
            blockers = self._pending_blockers(key)
            decision["blocked_by"] = blockers
            decision["transient"] = bool(blockers)
            decision["suggested_unloads"] = self._suggested_unloads(
                engine, model, effective_est, rep, m)
            self._append({"kind": "load_refused", "engine": engine, "model": model,
                          "est_gb": est_gb, "managed": True, "source": source,
                          "route": decision["route"], "reasons": verdict["reasons"],
                          "projected_gb": verdict["projected_gb"],
                          "budget_gb": verdict["budget_gb"],
                          "free_after_gb": verdict["free_after_gb"],
                          "residents": residents,
                          "suggested_unloads": decision["suggested_unloads"],
                          "transient": decision["transient"]})
            if decision["queued"]:
                self._queue_add(decision)
                self._append({"kind": "queued", "engine": engine, "model": model,
                              "est_gb": est_gb, "source": source,
                              "status": "waiting_for_memory"})
            logger.warning(f"model budget refused {engine}/{model} ({source}): "
                           + "; ".join(verdict["reasons"]))
        return decision

    async def require_load(self, engine: str, model: str, est_gb: float, source: str,
                           replace_gb: Optional[float] = None) -> Dict[str, Any]:
        decision = await self.check_load(engine, model, est_gb, source, replace_gb)
        if not decision["allowed"]:
            raise ModelBudgetRefused(decision)
        return decision

    def quick_check(self, engine: str, model: str, est_gb: float, source: str) -> Dict[str, Any]:
        """The gate without probes, for hot paths (embeddings): ledger state plus the
        machine's live counters only. A refusal is recorded at most once a minute per
        model so a hot loop cannot flood the ledger."""
        if not _enabled():
            return {"allowed": True, "disabled": True, "engine": engine, "model": model,
                    "est_gb": est_gb, "route": "load", "queued": False, "reasons": []}
        self._ensure_state()
        key = f"{engine}|{model}"
        if key in self._resident:
            return {"allowed": True, "already_resident": True, "engine": engine,
                    "model": model, "est_gb": est_gb, "route": "load", "queued": False,
                    "reasons": []}
        m = self._machine_fn()
        rep = self._replace_gb(engine, model)
        verdict = self._judge(engine, m["total_gb"], m["available_gb"],
                              self.resident_gb(), est_gb, rep)
        decision = {"allowed": verdict["allowed"], "engine": engine, "model": model,
                    "est_gb": est_gb, "source": source,
                    "judged_by": "free_floor" if engine == "underkeel" else "cap_and_floor",
                    "route": "load" if verdict["allowed"] else "queue",
                    "queued": not verdict["allowed"], "reasons": verdict["reasons"],
                    "residents": self._resident_rows(),
                    "swap": {"replaces": [{"engine": e["engine"], "model": e["model"],
                                           "gb": e["gb"]}
                                          for e in self._swap_entries(engine, model)],
                             "freed_gb": rep}}
        if not verdict["allowed"]:
            blockers = self._pending_blockers(key)
            decision["blocked_by"] = blockers
            decision["transient"] = bool(blockers)
            decision["suggested_unloads"] = self._suggested_unloads(
                engine, model, est_gb, rep, m)
        if verdict["allowed"]:
            self._pending[key] = time.time()
            self._resident[key] = {"engine": engine, "model": model, "est_gb": est_gb,
                                   "observed_gb": None, "managed": True,
                                   "loaded_at": time.time(), "last_used_at": time.time()}
            self._append({"kind": "load_allowed", "engine": engine, "model": model,
                          "est_gb": est_gb, "managed": True, "source": source})
            self._queue_clear(engine, model)
        else:
            last = getattr(self, "_last_quick_refusal", {})
            if time.time() - last.get(key, 0) > 60:
                last[key] = time.time()
                self._last_quick_refusal = last
                self._append({"kind": "load_refused", "engine": engine, "model": model,
                              "est_gb": est_gb, "managed": True, "source": source,
                              "route": "queue", "reasons": verdict["reasons"]})
                self._queue_add(decision)
        return decision

    # ------------------------------------------------------------ load/unload records

    def note_loaded(self, engine: str, model: str, observed_gb: Optional[float] = None,
                    source: str = "") -> None:
        """A load Xod initiated has landed: record it, with the observed footprint
        when the caller knows it (reconcile fills it in otherwise)."""
        self._ensure_state()
        key = f"{engine}|{model}"
        prev = self._resident.get(key, {})
        self._resident[key] = {"engine": engine, "model": model,
                               "est_gb": prev.get("est_gb"), "observed_gb": observed_gb,
                               "managed": True, "loaded_at": time.time(),
                               "last_used_at": time.time()}
        self._pending.pop(key, None)
        self._append({"kind": "loaded", "engine": engine, "model": model,
                      "est_gb": prev.get("est_gb"), "observed_gb": observed_gb,
                      "managed": True, "source": source})
        self._queue_clear(engine, model)

    def note_load_failed(self, engine: str, model: str, source: str = "") -> None:
        """An approved load that did not land: drop the intent so a phantom model
        never holds budget, and say so in the ledger."""
        self._ensure_state()
        key = f"{engine}|{model}"
        if key in self._pending or key in self._resident:
            self._pending.pop(key, None)
            self._resident.pop(key, None)
            self._append({"kind": "load_failed", "engine": engine, "model": model,
                          "managed": True, "source": source})

    def note_unloaded(self, engine: str, model: str, reason: str, source: str = "") -> None:
        self._ensure_state()
        entry = self._resident.pop(f"{engine}|{model}", None)
        self._pending.pop(f"{engine}|{model}", None)
        if entry is not None:
            self._append({"kind": "unloaded", "engine": engine, "model": model,
                          "observed_gb": entry.get("observed_gb"),
                          "est_gb": entry.get("est_gb"), "managed": entry["managed"],
                          "reason": reason, "source": source})

    def note_used(self, engine: str, model: str) -> None:
        self._ensure_state()
        entry = self._resident.get(f"{engine}|{model}")
        if entry is not None:
            entry["last_used_at"] = time.time()

    # ------------------------------------------------------------ idle + pressure unload

    def _idle(self, entry: Dict[str, Any], answering: Dict[str, Any], idle_sec: float) -> bool:
        if answering.get("provider") == entry["engine"]:
            return False                      # it is (an) answering engine: not idle
        last = entry.get("last_used_at") or entry.get("loaded_at") or 0
        return time.time() - last >= idle_sec

    async def pressure_unload(self) -> Dict[str, Any]:
        """Memory pressure: unload idle Xod-managed models now, largest first.
        Models Xod did not load are never unloaded from here; they come back as
        suggestions for a Tier 2 approval (Computer Health surfaces them)."""
        if not _enabled():
            return {"actions": [], "suggestions": []}
        snap = await self.reconcile()
        answering = snap.get("answering") or {}
        managed = [e for e in self.resident() if e["managed"]]
        idle = [e for e in managed if self._idle(e, answering, PRESSURE_IDLE_SEC)]
        idle.sort(key=lambda e: e["gb"], reverse=True)
        actions = []
        for e in idle:
            ok = await self._unloder(e["engine"], e["model"])
            if ok:
                self.note_unloaded(e["engine"], e["model"], "memory_pressure", "pressure_unload")
            actions.append({"action": "pressure_unload", "engine": e["engine"],
                            "model": e["model"], "gb": e["gb"], "ok": bool(ok)})
        suggestions = [{"engine": e["engine"], "model": e["model"], "gb": e["gb"],
                        "note": "Loaded outside Xod; Xod does not unload it. "
                                "Freeing it is the owner's call."}
                       for e in self.resident() if not e["managed"]]
        if suggestions:
            self._append({"kind": "pressure_suggestion", "suggestions": suggestions,
                          "source": "pressure_unload"})
        return {"actions": actions, "suggestions": suggestions}

    async def check_idle_unloads(self, grace_minutes: int) -> List[Dict[str, Any]]:
        """The Oct 31 grace timer, cross-engine: models XOD loaded into LM Studio /
        Ollama are unloaded once unused for the grace period while the answering
        provider is elsewhere. (The built-in engine's own idle stop lives in
        local_servers.check_idle; user-started engines' own models are never
        touched, only models Xod itself loaded.)"""
        if not grace_minutes or not _enabled():
            return []
        snap = await self.reconcile()
        answering = snap.get("answering") or {}
        actions = []
        for e in list(self.resident()):
            if e["engine"] == "builtin" or not e["managed"]:
                continue
            if not self._idle(e, answering, grace_minutes * 60):
                continue
            ok = await self._unloder(e["engine"], e["model"])
            if ok:
                self.note_unloaded(e["engine"], e["model"], "idle", "idle_unload")
            actions.append({"action": "idle_unload", "engine": e["engine"],
                            "model": e["model"], "gb": e["gb"], "ok": bool(ok)})
        return actions

    async def on_pressure(self, findings: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """Computer Health hook: a memory_pressure finding triggers the unload."""
        if not any(f.get("rule") == "memory_pressure" for f in findings or []):
            return None
        try:
            return await self.pressure_unload()
        except Exception as e:
            logger.warning(f"pressure unload failed: {e}")
            return None


def _env_frac(name: str, default: float) -> float:
    try:
        return float(os.environ[name]) if os.environ.get(name) else default
    except ValueError:
        return default


def _enabled() -> bool:
    return os.environ.get("XOD_MODEL_BUDGET", "on").strip().lower() != "off"


model_budget = ModelBudget(
    budget_frac=_env_frac("XOD_MODEL_BUDGET_FRAC", BUDGET_FRAC),
    free_floor_frac=_env_frac("XOD_MODEL_FREE_FLOOR_FRAC", FREE_FLOOR_FRAC))


def budget_status() -> Dict[str, Any]:
    return model_budget.budget_status()
