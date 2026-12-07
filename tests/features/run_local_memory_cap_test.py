"""
FIX C: the local-model memory budget gate (defect: DEFECT-LOCAL-MODEL-MEMORY-CAP-2026-11-02).

Reproduces the 2026-11-02 shape in miniature and proves the fix, failing-first:
on the pristine tree this suite still runs its pre-fix control (C) and then fails,
because the gate does not exist there; with FIX C every part passes.

  A  the budget math itself: 40%-of-RAM cap and the 25% free floor, replace
     semantics, and the file-size + context-allowance estimate calibrated on the
     incident (a 4.7 GB file was observed resident at 6.43 GB)
  B  the gate: a first 6 GB-class load is allowed and ledgered; a SECOND 6 GB-class
     load in another engine is refused, the ledger names the budget as the reason,
     and with no cloud configured it is queued as waiting for memory; with a cloud
     configured the same refusal routes to cloud instead of queueing
  C  the control: an UNGATED loader (what the old load paths did) proceeds with
     the second load on identical state - the defect, reproduced
  D  pressure: a memory-pressure unload frees idle Xod-managed models largest
     first, spares the answering model, and never touches a model Xod did not
     load (it comes back as a suggestion instead)
  E  the grace timer: a Xod-loaded model idle past the grace period while the
     answering provider is elsewhere is unloaded; a recently used one stays
  F  cloud-unaffected proof: a cloud-brain session's only contact with the gate
     layer (reconcile + status) writes zero load events to the ledger and leaves
     a resident local model exactly as it found it
  G  the wiring: llm_service reroutes a budget-refused built-in chat to the
     configured cloud endpoint (and raises the honest refusal with none), and
     load_lmstudio_model refuses at the gate before touching LM Studio
  H  the probe-free quick gate used on hot paths (embeddings)
  I  swap semantics (1.1.84): a pick is judged on the after-swap state (the
     2026-12-06 M4 refusal replayed: gpt-oss alone resident in Underkeel, a
     qwen3-moe pick in the same engine); a pick too big even after the swap
     refuses with every counted resident named and the concrete unload that
     would make it fit (exercised under LM Studio since 1.1.86: it keeps
     the cap judgment, while an Underkeel pick is floor-judged — section J);
     stale ledger records lose to the engines' live status at decision time;
     and the one honest "waiting for memory" is a refusal behind a load
     genuinely in flight, with the blocker named
  J  the Underkeel judgment (1.1.86): the second 2026-12-06 refusal replayed
     at the gate — a 48 GB machine, an EMPTY Underkeel server, the Qwen4
     cold pick at its real 30.63 GB — allowed under the free-floor judgment
     though it can never pass the 19.2 GB cap; a pick that would breach the
     floor refused with the floor's real numbers; other engines' residents
     still count against an Underkeel pick; and LM Studio keeps the cap
     judgment for the very same pick

The engines are fakes: an in-memory "world" the observer reads and the unloder
edits, on a fake 16 GB machine - the incident's machine. No real model loads.

Run: .venv/bin/python tests/features/run_local_memory_cap_test.py
"""
import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
os.environ["XOD_DATA_DIR"] = os.environ.get("XOD_TEST_DATA_DIR") or tempfile.mkdtemp(prefix="xod-memcap-")
sys.path.insert(0, str(ROOT))

from app.paths import DATA_DIR  # noqa: E402

RUN = DATA_DIR / "test_runs" / "model_cap"
RUN.mkdir(parents=True, exist_ok=True)
results = []


def report(name, ok, detail=""):
    results.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}", flush=True)


class World:
    """The fake machine's engines, as the engines' own APIs would report them."""

    def __init__(self):
        self.engines = {"builtin": {}, "lm_studio": {}, "ollama": {}}
        self.answering = {"provider": "", "model": ""}
        self.unloaded = []

    def total(self):
        return round(sum(gb for models in self.engines.values() for gb in models.values()), 2)

    def snapshot(self):
        return {"answering": dict(self.answering),
                "engines": {e: {"running": bool(models),
                                "models": [{"model": m, "gb": gb,
                                            "in_use": self.answering["provider"] == e}
                                           for m, gb in models.items()]}
                            for e, models in self.engines.items()}}


def ungated_load(world, engine, model, gb):
    """What the pre-fix load paths did: load, unconditionally (defect control)."""
    world.engines[engine][model] = gb


try:
    from app.services import model_budget as MB
    HAVE_GATE = True
except ImportError:
    HAVE_GATE = False


def make_budget(world, machine, cloud=False, name="b"):
    async def observer():
        return world.snapshot()

    async def unloder(engine, model):
        world.engines.get(engine, {}).pop(model, None)
        world.unloaded.append((engine, model))
        return True

    return MB.ModelBudget(machine_fn=lambda: dict(machine), observer=observer,
                          unloder=unloder, cloud_fn=lambda: cloud,
                          ledger_path=RUN / f"{name}.jsonl",
                          queue_path=RUN / f"{name}-queue.json")


def ledger_kinds(budget):
    try:
        return [json.loads(x)["kind"] for x in budget._ledger_path.read_text().splitlines() if x.strip()]
    except OSError:
        return []


async def gated_load(budget, world, engine, model, est, observed):
    d = await budget.check_load(engine, model, est, "test")
    if d["allowed"]:
        world.engines[engine][model] = observed
        budget.note_loaded(engine, model, observed, "test")
    return d


async def amain():
    # ---------------------------------------------------------------- A: the math
    v = MB.evaluate_budget(16.0, 13.0, 0.0, 6.0)
    report("A a single 6 GB-class load on a fresh 16 GB machine is allowed",
           v["allowed"], f"{v}")
    v = MB.evaluate_budget(16.0, 9.0, 6.43, 6.89)
    report("A the incident shape is refused on BOTH the cap and the free floor",
           not v["allowed"] and len(v["reasons"]) == 2
           and "budget" in v["reasons"][0] and "floor" in v["reasons"][1], f"{v['reasons']}")
    v = MB.evaluate_budget(16.0, 10.5, 6.0, 6.0, replace_gb=6.0)
    report("A a same-engine swap that frees its predecessor first is allowed",
           v["allowed"], f"{v}")
    est = MB.estimate_gb(4.7)
    report("A the estimate is file size + context allowance (incident-calibrated)",
           4.7 < est and abs(est - 6.43) < 0.25, f"est={est} for the 4.7 GB file observed at 6.43 GB")

    # ---------------------------------------------------------------- B: the gate
    world, machine = World(), {"total_gb": 16.0, "available_gb": 13.0}
    b = make_budget(world, machine, name="gate")
    d = await gated_load(b, world, "ollama", "qwen2.5-coder-7b", 6.0, 6.43)
    report("B first 6 GB-class load allowed and ledgered",
           d["allowed"] and world.total() == 6.43
           and "load_allowed" in ledger_kinds(b) and "loaded" in ledger_kinds(b),
           f"kinds={ledger_kinds(b)}")
    machine["available_gb"] = 9.0
    d = await gated_load(b, world, "lm_studio", "gemma-4-12b", MB.estimate_gb(5.1), 6.5)
    q = b._queue_read()
    report("B second 6 GB-class load in another engine is refused, nothing loads",
           not d["allowed"] and "gemma-4-12b" not in world.engines["lm_studio"]
           and any("budget" in r for r in d["reasons"]), f"{d['reasons']}")
    report("B with no cloud configured it queues as waiting for memory",
           d["route"] == "queue" and d["queued"] and len(q) == 1
           and q[0]["status"] == "waiting_for_memory"
           and "load_refused" in ledger_kinds(b) and "queued" in ledger_kinds(b),
           f"queue={q}")
    st = b.budget_status()
    report("B budget status names resident, budget and the queue",
           st["resident_gb"] == 6.43 and st["budget_gb"] == 6.4 and len(st["queue"]) == 1
           and st["engines"][2]["state"] == "resident", f"{st['summary']}")

    bc = make_budget(world, machine, cloud=True, name="gate-cloud")
    d = await bc.check_load("lm_studio", "gemma-4-12b", MB.estimate_gb(5.1), "test")
    report("B with a cloud configured the same refusal routes to cloud, not the queue",
           not d["allowed"] and d["route"] == "cloud" and not d["queued"]
           and bc._queue_read() == [], f"route={d['route']}")

    w2, m2 = World(), {"total_gb": 16.0, "available_gb": 10.5}
    w2.engines["lm_studio"]["old-model"] = 6.0
    b2 = make_budget(w2, m2, name="gate-replace")
    d = await b2.check_load("lm_studio", "new-model", 6.0, "test")
    report("B an LM Studio load that unloads its predecessor first is allowed",
           d["allowed"] and d["projected_gb"] == 6.0, f"projected={d.get('projected_gb')}")
    d = await b.check_load("ollama", "qwen2.5-coder-7b", 6.0, "test")
    report("B an already-resident model is not a load and is always allowed",
           d["allowed"] and d.get("already_resident"), f"{d}")

    # ---------------------------------------------------------------- D: pressure
    w3, m3 = World(), {"total_gb": 16.0, "available_gb": 5.0}
    w3.answering = {"provider": "builtin", "model": "builtin-repo"}
    w3.engines["builtin"]["builtin-repo"] = 7.0
    w3.engines["ollama"].update({"managed-idle": 6.0, "someone-elses": 5.0})
    w3.engines["lm_studio"]["managed-lms"] = 4.0
    b3 = make_budget(w3, m3, name="pressure")
    for eng, mod, gb in (("builtin", "builtin-repo", 7.0), ("ollama", "managed-idle", 6.0),
                         ("lm_studio", "managed-lms", 4.0)):
        b3.note_loaded(eng, mod, gb, "test")
    await b3.reconcile()                     # folds in the unmanaged model as observed
    for key in ("ollama|managed-idle", "lm_studio|managed-lms"):
        b3._resident[key]["last_used_at"] = time.time() - 3600
    res = await b3.pressure_unload()
    report("D pressure unloads idle Xod-managed models, largest first",
           [a["model"] for a in res["actions"]] == ["managed-idle", "managed-lms"]
           and all(a["ok"] for a in res["actions"])
           and "managed-idle" not in w3.engines["ollama"]
           and "managed-lms" not in w3.engines["lm_studio"], f"actions={res['actions']}")
    report("D the answering model and the model Xod did not load are untouched",
           "builtin-repo" in w3.engines["builtin"] and "someone-elses" in w3.engines["ollama"]
           and [s["model"] for s in res["suggestions"]] == ["someone-elses"],
           f"suggestions={res['suggestions']}")
    kinds = ledger_kinds(b3)
    report("D the ledger records the pressure unloads and the suggestion",
           kinds.count("unloaded") >= 2 and "pressure_suggestion" in kinds, f"kinds={kinds}")

    # ---------------------------------------------------------------- E: grace timer
    w4, m4 = World(), {"total_gb": 16.0, "available_gb": 11.0}
    w4.answering = {"provider": "openai", "model": "gpt-4o"}
    w4.engines["lm_studio"]["idle-lms"] = 4.0
    w4.engines["ollama"]["fresh-ollama"] = 3.0
    b4 = make_budget(w4, m4, name="idle")
    b4.note_loaded("lm_studio", "idle-lms", 4.0, "test")
    b4.note_loaded("ollama", "fresh-ollama", 3.0, "test")
    await b4.reconcile()
    b4._resident["lm_studio|idle-lms"]["last_used_at"] = time.time() - 3600
    acts = await b4.check_idle_unloads(15)
    report("E a Xod-loaded model idle past the grace period is unloaded; a fresh one stays",
           [a["model"] for a in acts] == ["idle-lms"]
           and "idle-lms" not in w4.engines["lm_studio"]
           and "fresh-ollama" in w4.engines["ollama"], f"actions={acts}")

    # ---------------------------------------------------------------- F: cloud proof
    w5, m5 = World(), {"total_gb": 16.0, "available_gb": 9.0}
    w5.answering = {"provider": "openai", "model": "gpt-4o"}
    w5.engines["ollama"]["resident-from-before"] = 6.0
    b5 = make_budget(w5, m5, name="cloud")
    await b5.reconcile()                     # all a cloud session ever does here
    st = b5.budget_status()
    kinds = ledger_kinds(b5)
    report("F a cloud-brain session writes zero load events and disturbs nothing",
           kinds == ["observed_load"] and w5.total() == 6.0
           and st["resident_gb"] == 6.0
           and st["engines"][2]["models"][0]["managed"] is False, f"kinds={kinds}")

    # ---------------------------------------------------------------- G: the wiring
    from app.services import llm as llm_mod
    from app.services.local_engine import local_engine
    # R11 fixture note: part G drives local chats through the shared funnel.
    # Under the cloud-first policy a fresh data dir defaults local inference
    # OFF; this suite models an install that opted in, so the budget gate —
    # the thing under test here — is what decides.
    from app.services import inference_policy
    inference_policy.set_allowed(True, source="test_fixture")
    svc = llm_mod.llm_service
    saved = (svc.get_available_tiers, svc._build_endpoint, local_engine.ensure_running)
    decision = {"allowed": False, "engine": "builtin", "model": "m", "est_gb": 7.0,
                "route": "queue", "queued": True,
                "reasons": ["local models would hold 13.0 GB, over the 6.4 GB budget (40% of 16 GB RAM)"]}

    async def refuse(repo):
        raise MB.ModelBudgetRefused(decision)

    try:
        local_engine.ensure_running = refuse
        svc.get_available_tiers = lambda: {"cloud_ready": True, "cloud_options":
                                           [{"provider": "openai", "model": "gpt-4o"}]}
        svc._build_endpoint = lambda provider, model=None, **kw: {
            "provider": provider, "model": model,
            "base_url": "https://api.openai.com/v1", "api_key": "k"}
        info, _ = await svc._ensure_local_or_route(
            {"provider": "xod", "model": "m", "base_url": "http://127.0.0.1", "api_key": "x"})
        report("G a budget-refused built-in chat reroutes to the configured cloud",
               info["provider"] == "openai", f"provider={info['provider']}")
        svc.get_available_tiers = lambda: {"cloud_ready": False, "cloud_options": []}
        raised = False
        try:
            await svc._ensure_local_or_route(
                {"provider": "xod", "model": "m", "base_url": "http://127.0.0.1", "api_key": "x"})
        except MB.ModelBudgetRefused:
            raised = True
        report("G with no cloud configured the refusal raises, honestly", raised)

        async def fake_status():
            return {"online": True, "loaded_model": None,
                    "models": [{"key": "big-model", "size_gb": 5.0, "type": "llm",
                                "is_loaded": False}]}
        w6 = World()
        w6.engines["ollama"]["qwen2.5-coder-7b"] = 6.0
        single = MB.model_budget
        saved_single = (single._machine_fn, single._observer, single._cloud_fn,
                        svc.get_lmstudio_status)
        single._machine_fn = lambda: {"total_gb": 16.0, "available_gb": 9.0}

        async def obs6():
            return w6.snapshot()
        single._observer = obs6
        single._cloud_fn = lambda: False
        svc.get_lmstudio_status = fake_status
        try:
            r = await svc.load_lmstudio_model("big-model")
        finally:
            (single._machine_fn, single._observer, single._cloud_fn,
             svc.get_lmstudio_status) = saved_single
        report("G load_lmstudio_model refuses at the gate before touching LM Studio",
               r.get("success") is False and r.get("budget_refused") is True,
               f"{r.get('message', '')[:110]}")
    finally:
        svc.get_available_tiers, svc._build_endpoint, local_engine.ensure_running = saved

    # ------------------------------------------------- header surface carries it
    from app.services import local_servers
    rep = await local_servers.report()
    report("G the header report carries the budget block",
           isinstance(rep.get("budget"), dict) and "summary" in rep["budget"],
           f"{(rep.get('budget') or {}).get('summary')}")

    # ---------------------------------------------------------------- H: quick gate
    w7, m7 = World(), {"total_gb": 16.0, "available_gb": 13.0}
    b7 = make_budget(w7, m7, name="quick")
    b7.note_loaded("ollama", "resident", 6.0, "test")
    d1 = b7.quick_check("ollama", "another-big-one", 6.5, "test")
    d2 = b7.quick_check("ollama", "resident", 6.0, "test")
    report("H the probe-free quick gate refuses a second big load, passes a resident one",
           not d1["allowed"] and d1["queued"] and d2["allowed"] and d2.get("already_resident"),
           f"d1_route={d1['route']}")

    # ---------------------------------------------------------------- I: swap semantics (1.1.84)
    # The 2026-12-06 M4 refusal, replayed at the gate: on a 48 GB machine the
    # only model actually resident anywhere is gpt-oss (12.1 GB) in Underkeel,
    # and the pick is qwen3-moe:30b (17.35 GB) in the same engine. The pick
    # REPLACES gpt-oss — Underkeel's load releases the old model first — so
    # the gate judges 17.35 GB against the 19.2 GB cap, not 12.1 + 17.35,
    # and the pick is allowed instead of queued forever.
    w8, m8 = World(), {"total_gb": 48.0, "available_gb": 35.0}
    w8.engines["underkeel"] = {"gpt-oss-20b-MXFP4": 12.1}
    w8.answering = {"provider": "underkeel", "model": "gpt-oss-20b-MXFP4"}
    b8 = make_budget(w8, m8, name="swap")
    d = await b8.check_load("underkeel", "qwen3-moe:30b", 17.35, "test")
    report("I a pick that only fits as a swap is allowed, not queued",
           d["allowed"] and d["projected_gb"] == 17.35 and not d["queued"]
           and b8._queue_read() == []
           and d["swap"]["freed_gb"] == 12.1
           and [r["model"] for r in d["swap"]["replaces"]] == ["gpt-oss-20b-MXFP4"]
           and [r["model"] for r in d["residents"]] == ["gpt-oss-20b-MXFP4"],
           f"projected={d.get('projected_gb')} swap={d.get('swap')}")

    # Too big even after the swap: another engine's resident keeps the
    # after-swap total over the cap. The refusal names every resident it
    # counted and the concrete unload that would make the pick fit — and
    # once that unload happens, the same pick is allowed. Since 1.1.86
    # this is exercised under LM Studio, which keeps the cap judgment;
    # an Underkeel pick in this same shape is floor-judged instead and
    # fits (27.35 GB leaves 20.65 GB of a 48 GB machine outside local
    # models) — that judgment is section J's subject.
    w9, m9 = World(), {"total_gb": 48.0, "available_gb": 30.0}
    w9.engines["lm_studio"] = {"gpt-oss-20b-MXFP4": 12.1}
    w9.engines["ollama"] = {"big-ollama": 10.0}
    w9.answering = {"provider": "lm_studio", "model": "gpt-oss-20b-MXFP4"}
    b9 = make_budget(w9, m9, name="swap-blocked")
    d = await b9.check_load("lm_studio", "qwen3-moe:30b", 17.35, "test")
    q9 = b9._queue_read()
    report("I a pick too big even after the swap refuses with its residents named",
           not d["allowed"] and d["projected_gb"] == 27.35
           and {(r["engine"], r["model"], r["gb"]) for r in d["residents"]}
               == {("lm_studio", "gpt-oss-20b-MXFP4", 12.1), ("ollama", "big-ollama", 10.0)}
           and [(u["engine"], u["model"]) for u in d["suggested_unloads"]] == [("ollama", "big-ollama")]
           and d["transient"] is False
           and len(q9) == 1 and q9[0]["suggested_unloads"] == d["suggested_unloads"]
           and q9[0]["residents"] == d["residents"] and q9[0]["transient"] is False,
           f"suggested={d.get('suggested_unloads')}")
    row9 = q9[0] if q9 else {}
    w9.engines["ollama"].pop("big-ollama")
    d = await b9.check_load("lm_studio", "qwen3-moe:30b", 17.35, "test")
    report("I after the named unload, the same pick is allowed",
           d["allowed"] and d["projected_gb"] == 17.35,
           f"projected={d.get('projected_gb')}")

    # The ledger's memory is not the truth: load records for models no
    # engine holds any more must not count. Reconciliation at decision time
    # takes the engines' live status over the ledger's stale records.
    (RUN / "stale.jsonl").write_text("\n".join(json.dumps(e) for e in [
        {"kind": "loaded", "engine": "underkeel", "model": "stale-model",
         "est_gb": 9.0, "observed_gb": 9.0, "managed": True, "at": time.time() - 86400},
        {"kind": "loaded", "engine": "lm_studio", "model": "ghost-model",
         "est_gb": 8.0, "observed_gb": 8.0, "managed": True, "at": time.time() - 86400},
    ]) + "\n")
    w10, m10 = World(), {"total_gb": 48.0, "available_gb": 35.0}
    w10.engines["underkeel"] = {"gpt-oss-20b-MXFP4": 12.1}
    b10 = make_budget(w10, m10, name="stale")
    d = await b10.check_load("underkeel", "small-pick", 3.0, "test")
    report("I live engine status overrules stale ledger records at decision time",
           d["allowed"]
           and d["residents"] == [{"engine": "underkeel", "model": "gpt-oss-20b-MXFP4", "gb": 12.1}]
           and {e["model"] for e in b10.resident()} == {"gpt-oss-20b-MXFP4", "small-pick"},
           f"residents={d.get('residents')} resident_gb={b10.resident_gb()}")

    # The one honest "waiting for memory": a refusal while another load is
    # genuinely in flight. The decision and the queue row say the wait is
    # transient and name the load that blocks it.
    w11, m11 = World(), {"total_gb": 48.0, "available_gb": 35.0}
    w11.engines["underkeel"] = {}
    b11 = make_budget(w11, m11, name="swap-transient")
    await b11.check_load("underkeel", "landing-model", 5.0, "test")   # approved, still landing
    d = await b11.check_load("underkeel", "huge-model", 30.0, "test")
    q11 = b11._queue_read()
    report("I a refusal behind a load in flight is transient and names the blocker",
           not d["allowed"] and d["transient"] is True
           and d["blocked_by"] == [{"engine": "underkeel", "model": "landing-model"}]
           and len(q11) == 1 and q11[0].get("transient") is True
           and q11[0].get("blocked_by") == d["blocked_by"],
           f"blocked_by={d.get('blocked_by')}")
    row11 = q11[0] if q11 else {}

    # The brain note for each kind of queue row: a standing refusal names
    # the residents and the unload that frees it (never a bare wait); a
    # transient one names the load it waits on; a legacy row (written
    # before the gate recorded any of this) keeps the old sentence.
    from app.services import setup_wizard
    saved_bs = MB.budget_status
    try:
        MB.budget_status = lambda: {"queue": [row9]}
        note = setup_wizard._pick_block_note("lm_studio", "qwen3-moe:30b")
        report("I the brain note for a standing refusal names residents and the unload",
               bool(note) and "gpt-oss-20b-MXFP4" in note and "big-ollama" in note
               and "Unloading" in note and "waiting for memory" not in note, str(note))
        MB.budget_status = lambda: {"queue": [row11]}
        note = setup_wizard._pick_block_note("underkeel", "huge-model")
        report("I the brain note for a transient refusal names the load it waits on",
               bool(note) and "landing-model" in note and "waiting for memory" in note,
               str(note))
        MB.budget_status = lambda: {"queue": [
            {"engine": "underkeel", "model": "qwen3-moe:30b", "status": "waiting_for_memory",
             "reasons": ["memory budget: local models would hold 37.8 GB, over the "
                         "19.2 GB cap (40% of 48 GB RAM)"]}]}
        note = setup_wizard._pick_block_note("underkeel", "qwen3-moe:30b")
        report("I a legacy queue row keeps the old note",
               bool(note) and "waiting for memory" in note, str(note))
    finally:
        MB.budget_status = saved_bs

    # And the picker vocabulary: a standing-refused pick is "blocked",
    # not "waiting" — waiting is only for the transient kind.
    choices = [{"provider": "underkeel", "model": "qwen3-moe:30b",
                "current": True, "loaded": False}]
    setup_wizard._annotate_choice_states(
        choices, {"provider": "underkeel", "answering_model": "phi4:mini",
                  "state": "not_loaded", "model": "qwen3-moe:30b"},
        set(), {("underkeel", "qwen3-moe:30b")})
    report("I a standing-refused pick is 'blocked', not 'waiting'",
           choices[0]["state"] == "blocked", str(choices))

    # ---------------------------------------------------------------- J: the Underkeel judgment (1.1.86)
    # The second 2026-12-06 refusal, replayed at the gate: a 48 GB machine,
    # an EMPTY Underkeel server, 41.16 GB available. The cold pick of
    # Qwen4-35B-A3B-Q4_K_M was refused because the load path priced it with
    # the generic estimate — the 30.64 GB file plus the 35% context
    # allowance = 41.4 GB — against the 19.2 GB cap, a cap no 30 GB model
    # can ever pass. The server then held the model all evening at its real
    # 30.63 GB (its own weight_bytes) with the machine healthy. Underkeel
    # is a single-residency server: priced at the real size and judged on
    # the free-memory floor against the machine's RAM after the swap, the
    # pick is allowed — 48 - 30.63 = 17.37 GB stays outside local models,
    # above the 12 GB floor.
    report("J the generic estimate is what inflated the pick (30.64 GB file -> 41.36 GB)",
           MB.estimate_gb(30.64) == 41.36, f"est={MB.estimate_gb(30.64)}")
    w12, m12 = World(), {"total_gb": 48.0, "available_gb": 41.16}
    w12.engines["underkeel"] = {}
    b12 = make_budget(w12, m12, name="uk-floor")
    d = await b12.check_load("underkeel", "Qwen4-35B-A3B-Q4_K_M", 30.63, "test")
    report("J the Qwen4 cold pick on an empty server is allowed under the floor judgment",
           d["allowed"] and d["projected_gb"] == 30.63 and d["projected_gb"] > d["budget_gb"]
           and d["free_after_gb"] == 17.37 and d["judged_by"] == "free_floor"
           and not d["queued"] and b12._queue_read() == [],
           f"projected={d.get('projected_gb')} free_after={d.get('free_after_gb')}")

    # A genuinely impossible pick: 37 GB into a 48 GB machine leaves
    # 11.0 GB outside local models, under the 12 GB floor. Refused on the
    # floor alone, with the real numbers named — and no unload can fix a
    # pick that does not fit an empty machine.
    w13, m13 = World(), {"total_gb": 48.0, "available_gb": 44.0}
    w13.engines["underkeel"] = {}
    b13 = make_budget(w13, m13, name="uk-impossible")
    d = await b13.check_load("underkeel", "too-big-37b", 37.0, "test")
    report("J a pick that would breach the free floor is refused with real numbers",
           not d["allowed"] and d["free_after_gb"] == 11.0 and d["free_floor_gb"] == 12.0
           and any("floor" in r for r in d["reasons"])
           and not any("budget" in r for r in d["reasons"])
           and d["suggested_unloads"] == [] and d["transient"] is False,
           f"{d['reasons']}")

    # Other engines' residents still count against an Underkeel pick:
    # Ollama holding 20 GB plus a 20 GB Underkeel pick leaves 8 GB —
    # refused, and the refusal names the unload that would make it fit.
    w14, m14 = World(), {"total_gb": 48.0, "available_gb": 26.0}
    w14.engines["underkeel"] = {}
    w14.engines["ollama"] = {"big-ollama": 20.0}
    b14 = make_budget(w14, m14, name="uk-crowded")
    d = await b14.check_load("underkeel", "big-pick", 20.0, "test")
    report("J an Underkeel pick crowded out by another engine refuses, naming the unload",
           not d["allowed"] and d["free_after_gb"] == 8.0
           and [(u["engine"], u["model"]) for u in d["suggested_unloads"]] == [("ollama", "big-ollama")],
           f"suggested={d.get('suggested_unloads')}")

    # And the cap still binds the engines that keep it: the very same
    # 30.63 GB pick under LM Studio on the same machine is refused on the
    # cap — the budget was not weakened, it was aimed.
    w15, m15 = World(), {"total_gb": 48.0, "available_gb": 41.16}
    b15 = make_budget(w15, m15, name="lms-cap-kept")
    d = await b15.check_load("lm_studio", "Qwen4-35B-A3B-Q4_K_M", 30.63, "test")
    report("J LM Studio keeps the cap judgment for the same pick",
           not d["allowed"] and any("budget" in r for r in d["reasons"])
           and d["judged_by"] == "cap_and_floor", f"{d['reasons']}")


def main():
    # --- C runs either way: the pre-fix shape --------------------------------
    w = World()
    ungated_load(w, "lm_studio", "gemma-4-12b", 6.5)
    ungated_load(w, "ollama", "qwen2.5-coder-7b", 6.43)
    report("C control: an ungated loader proceeds with the second 6 GB-class load",
           w.total() > 12.9, f"total resident {w.total()} GB on a 16 GB machine (the 2026-11-02 defect)")
    if not HAVE_GATE:
        report("the FIX C gate exists (app.services.model_budget)", False,
               "ImportError on this tree: the second load has nothing to stop it")
    else:
        asyncio.run(amain())
    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed", flush=True)
    if failed:
        print("FAILED:", "; ".join(failed), flush=True)
        sys.exit(1)
    print("ALL LOCAL MEMORY CAP TESTS PASSED", flush=True)


if __name__ == "__main__":
    main()
