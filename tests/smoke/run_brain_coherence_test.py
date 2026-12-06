"""
Brain-state coherence (1.1.73): one answer to "which model answers chats",
the Underkeel model list normalized, and provider errors in plain words.

  - llm._normalize_underkeel_models: a split GGUF (Name-00001-of-00003, ...)
    is ONE row under its base name, sizes summed across parts, the first part
    kept as load_key; the same model listed by two of the engine's stores is
    one row (size not doubled); the loaded model resolves by base name —
    including when the engine names a part.
  - setup_wizard.brain_state: pick == loaded -> ready; a different model
    loaded -> not_loaded with answering_model = the loaded one and a problem
    that says so; engine off -> offline. The mismatch case is the M4's live
    state on 2026-12-05 (pick qwen3-moe:30b, phi4:mini loaded) that had the
    header saying "AI offline", Settings saying "in use" and the switcher
    showing both at once.
  - model_scores._human_error: the raw provider refusal (the LM Studio 400
    JSON seen on the M4's gpt-oss card) becomes a plain sentence.

  ~/xod-light-venv/bin/python tests/smoke/run_brain_coherence_test.py
"""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(tempfile.mkdtemp(prefix="xod-brain-"))

os.environ.setdefault("XOD_SPEECH", "off")
os.environ.update({"XOD_DATA_DIR": str(TMP / "data"), "PYTHON_KEYRING_BACKEND": "tests.support.filekeyring.FileKeyring",
                   "XOD_TEST_KEYRING_FILE": str(TMP / "keys.json"), "XOD_NO_UPDATE_CHECK": "1"})
for k in ("LLM_PROVIDER", "LLM_MODEL", "LLM_BASE_URL", "ANTHROPIC_API_KEY", "OPENAI_API_KEY",
          "GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY", "FIREWORKS_API_KEY"):
    os.environ.pop(k, None)
(TMP / "data").mkdir(parents=True)
sys.path.insert(0, str(ROOT))

results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"  {'PASS' if ok else 'FAIL'} {name}" + (f"  {detail}" if detail and not ok else ""), flush=True)


def main():
    from app.services.llm import _normalize_underkeel_models, underkeel_base_name
    from app.services.model_scores import _human_error

    # ---- split-GGUF naming -------------------------------------------------
    check("base name of a part", underkeel_base_name("Qwen4-35B-A3B-Q2_K-00002-of-00003") == "Qwen4-35B-A3B-Q2_K")
    check("base name of a plain model", underkeel_base_name("qwen3-moe:30b") == "qwen3-moe:30b")
    check("base name of nothing", underkeel_base_name("") == "" and underkeel_base_name(None) == "")

    # ---- the engine's raw list, as the M4's server returned it ------------
    def row(key, size, loaded=False, ctx=4096):
        return {"key": key, "display_name": key, "type": "llm", "size_gb": size,
                "is_loaded": loaded, "context_length": ctx}
    raw = [
        row("gpt-oss-20b-MXFP4", 11.28, ctx=131072),
        row("phi4:mini", 2.32, loaded=True, ctx=131072),
        row("qwen3-moe:30b", 17.35, ctx=32768),
        row("qwen3-moe:30b", 17.35, ctx=32768),                      # second store, same model
        row("Qwen4-35B-A3B-Q2_K-00001-of-00003", 0.01, ctx=1048576),
        row("Qwen4-35B-A3B-Q2_K-00002-of-00003", 21.85),
        row("Qwen4-35B-A3B-Q2_K-00003-of-00003", 4.09),
    ]
    out = _normalize_underkeel_models(raw, "phi4:mini")
    keys = [m["key"] for m in out]
    check("one row per model", keys == ["gpt-oss-20b-MXFP4", "phi4:mini", "qwen3-moe:30b", "Qwen4-35B-A3B-Q2_K"], str(keys))
    q4 = next(m for m in out if m["key"] == "Qwen4-35B-A3B-Q2_K")
    check("split sizes summed", abs(q4["size_gb"] - 25.95) < 0.01, str(q4["size_gb"]))
    check("split parts counted", q4.get("parts") == 3)
    check("split load_key is the first part", q4.get("load_key") == "Qwen4-35B-A3B-Q2_K-00001-of-00003")
    check("split context is the real one", q4.get("context_length") == 1048576)
    q3 = next(m for m in out if m["key"] == "qwen3-moe:30b")
    check("duplicate size not doubled", q3["size_gb"] == 17.35, str(q3["size_gb"]))
    check("loaded flag on the loaded model", next(m for m in out if m["key"] == "phi4:mini")["is_loaded"] is True)
    out2 = _normalize_underkeel_models(raw, "Qwen4-35B-A3B-Q2_K-00002-of-00003")
    check("loaded by a part name marks the group loaded",
          next(m for m in out2 if m["key"] == "Qwen4-35B-A3B-Q2_K")["is_loaded"] is True)

    # ---- provider errors in plain words ------------------------------------
    raw_err = ('400: {"error": {"message": "Failed to load model \\"gpt-oss-20b\\". '
               'Error: Engine protocol startup was aborted.", "type": "invalid_request_error", "param": "model"}')
    check("load failure in plain words", _human_error(raw_err) == "The server couldn't load this model.", _human_error(raw_err))
    check("missing model in plain words", _human_error("404: model 'x' not found") == "The server doesn't have this model.")
    check("unreachable in plain words", _human_error("ConnectError: connection refused") == "Couldn't reach the server.")
    check("opaque error in plain words", _human_error("weird") == "It didn't answer.")

    # ---- brain_state ---------------------------------------------------------
    from app.config import settings
    from app.services import setup_wizard
    from app.services.llm import llm_service

    def stub(online, loaded_key):
        async def fake(with_models=True):
            return {"online": online, "server_url": "http://127.0.0.1:11435",
                    "loaded_model": {"key": loaded_key} if loaded_key else None,
                    "models": [], "total_models": 0, "weight_gb": None}
        return fake

    orig_status = llm_service.get_underkeel_status
    orig_provider, orig_model = settings.llm_provider, settings.llm_model
    try:
        settings.llm_provider, settings.llm_model = "underkeel", "qwen3-moe:30b"

        llm_service.get_underkeel_status = stub(True, "qwen3-moe:30b")
        b = asyncio.run(setup_wizard.brain_state())
        check("ready when pick is loaded", b["state"] == "ready" and b["answering_model"] == "qwen3-moe:30b"
              and b["headline"] == "Underkeel · qwen3-moe:30b · on this computer", str(b))

        llm_service.get_underkeel_status = stub(True, "phi4:mini")   # the M4's live state, 2026-12-05
        b = asyncio.run(setup_wizard.brain_state())
        check("mismatch is not_loaded, answering is the loaded one",
              b["state"] == "not_loaded" and b["answering_model"] == "phi4:mini"
              and "phi4:mini" in (b["problem"] or "") and "qwen3-moe:30b" in (b["problem"] or ""), str(b))

        llm_service.get_underkeel_status = stub(True, None)
        b = asyncio.run(setup_wizard.brain_state())
        check("nothing loaded is not_loaded", b["state"] == "not_loaded" and b["loaded_model"] is None, str(b))

        llm_service.get_underkeel_status = stub(False, None)
        b = asyncio.run(setup_wizard.brain_state())
        check("engine off is offline", b["state"] == "offline" and b["online"] is False, str(b))
    finally:
        llm_service.get_underkeel_status = orig_status
        settings.llm_provider, settings.llm_model = orig_provider, orig_model

    # ---- the 1.1.74 correction: answering is the headline, honest advice ----
    from app.services import local_servers, model_budget

    a = {"provider": "underkeel", "name": "Underkeel", "model": "qwen3-moe:30b", "where": "this computer"}
    out = local_servers._apply_brain(a, {"provider": "underkeel", "model": "qwen3-moe:30b",
                                         "answering_model": "phi4:mini", "state": "not_loaded",
                                         "problem": "mismatch"})
    check("popover answering is the loaded model, not the pick",
          out["model"] == "phi4:mini" and out["pick"] == "qwen3-moe:30b", str(out))
    fresh = {"provider": "underkeel", "name": "Underkeel", "model": "qwen3-moe:30b", "where": "this computer"}
    out2 = local_servers._apply_brain(fresh, {"provider": "lm_studio", "model": "x",
                                              "answering_model": "y", "state": "ready", "problem": None})
    check("brain overlay ignores a different provider", out2["model"] == "qwen3-moe:30b" and "pick" not in out2, str(out2))

    orig_budget_status = model_budget.budget_status
    try:
        model_budget.budget_status = lambda: {"queue": [
            {"engine": "underkeel", "model": "qwen3-moe:30b", "status": "waiting_for_memory",
             "reasons": ["local models would hold 23.4 GB, over the 19.2 GB budget (40% of 48 GB RAM)"]}]}
        note = setup_wizard._pick_block_note("underkeel", "qwen3-moe:30b")
        check("a budget-refused pick explains itself", bool(note) and "memory budget refused" in note
              and "waiting for memory" in note, str(note))
        llm_service.get_underkeel_status = stub(True, "phi4:mini")
        settings.llm_provider, settings.llm_model = "underkeel", "qwen3-moe:30b"
        b = asyncio.run(setup_wizard.brain_state())
        check("brain problem names the budget refusal, not 'pick again'",
              "memory budget refused" in (b["problem"] or "") and "Pick qwen3-moe:30b again" not in (b["problem"] or ""),
              str(b["problem"]))
        model_budget.budget_status = lambda: {"queue": []}
        b = asyncio.run(setup_wizard.brain_state())
        check("without a refusal on record, the advice is pick again",
              "Pick qwen3-moe:30b again to load it." in (b["problem"] or ""), str(b["problem"]))
    finally:
        model_budget.budget_status = orig_budget_status
        llm_service.get_underkeel_status = orig_status
        settings.llm_provider, settings.llm_model = orig_provider, orig_model

    # ---- the 1.1.75 correction: picker vocabulary + budget wording ---------
    from app.services.model_budget import evaluate_budget

    both = evaluate_budget(48, 25.4, 3.3, 23.4, replace_gb=2.3)
    check("both budget checks fire together", len(both["reasons"]) == 2, str(both["reasons"]))
    joined = "; ".join(both["reasons"])
    check("the cap names itself as the memory budget cap",
          "memory budget:" in joined and "cap" in joined, joined)
    check("the floor names itself as the free-memory floor",
          "free-memory floor:" in joined and "would leave 2.0 GB free" in joined, joined)

    neg = evaluate_budget(48, 9.7, 3.3, 15.2)
    check("a shortfall is stated in positive terms",
          len(neg["reasons"]) == 1 and "needs 5.5 GB more than this computer can spare" in neg["reasons"][0]
          and "-5.5" not in neg["reasons"][0] and "leave -" not in neg["reasons"][0], str(neg["reasons"]))

    brain_m = {"provider": "underkeel", "answering_model": "phi4:mini", "state": "not_loaded",
               "model": "gpt-oss-20b-MXFP4"}
    choices = [
        {"provider": "underkeel", "model": "gpt-oss-20b-MXFP4", "current": True, "loaded": False},
        {"provider": "underkeel", "model": "phi4:mini", "current": False, "loaded": True},
        {"provider": "underkeel", "model": "qwen3-moe:30b", "current": False, "loaded": False},
        {"provider": "lm_studio", "model": "gpt-oss-20b", "current": False, "loaded": True},
    ]
    setup_wizard._annotate_choice_states(choices, brain_m, {("underkeel", "gpt-oss-20b-mxfp4")})
    states = {c["model"]: c["state"] for c in choices}
    check("the answering model is 'answering', never the pick",
          states["phi4:mini"] == "answering", str(states))
    check("a queued pick is 'waiting', not 'in use'",
          states["gpt-oss-20b-MXFP4"] == "waiting", str(states))
    check("an uninvolved model has no state", states["qwen3-moe:30b"] is None, str(states))
    check("a loaded non-answering model is 'loaded'", states["gpt-oss-20b"] == "loaded", str(states))
    choices2 = [{"provider": "underkeel", "model": "qwen3-moe:30b", "current": True, "loaded": False}]
    setup_wizard._annotate_choice_states(choices2, brain_m, set())
    check("an unqueued pick is 'pick'", choices2[0]["state"] == "pick", str(choices2))

    orig_bs = model_budget.budget_status
    try:
        model_budget.budget_status = lambda: {"queue": [
            {"engine": "underkeel", "model": "qwen3-moe:30b", "status": "waiting_for_memory",
             "reasons": ["memory budget: local models would hold 24.4 GB, over the 19.2 GB cap (40% of 48 GB RAM)",
                         "free-memory floor: loading would leave 2.0 GB free, under the 12.0 GB floor (25% of RAM)"]}]}
        note = setup_wizard._pick_block_note("underkeel", "qwen3-moe:30b")
        check("the brain note carries BOTH refusal reasons",
              bool(note) and "memory budget:" in note and "free-memory floor:" in note, str(note))
    finally:
        model_budget.budget_status = orig_bs

    # Per-model engine choice (1.1.77): the same model under two engines is
    # ONE picker row with an engines list; Underkeel is the default; a
    # remembered preference sticks; the current pick's engine wins.
    check("engine identity matches across stores",
          setup_wizard._engine_key("gpt-oss-20b-MXFP4") == setup_wizard._engine_key("gpt-oss-20b")
          and setup_wizard._engine_key("qwen3-moe:30b") != setup_wizard._engine_key("qwen3-30b-a3b"))
    pair = [
        {"group": "Underkeel", "provider": "underkeel", "model": "gpt-oss-20b-MXFP4", "label": "gpt-oss-20b-MXFP4",
         "current": False, "loaded": True, "state": "loaded", "size_gb": 11.3},
        {"group": "LM Studio", "provider": "lm_studio", "model": "gpt-oss-20b", "label": "gpt-oss-20b",
         "current": False, "loaded": False, "state": None, "size_gb": None},
        {"group": "Underkeel", "provider": "underkeel", "model": "phi4:mini", "label": "phi4:mini",
         "current": False, "loaded": False, "state": None, "size_gb": 2.5},
    ]
    merged = setup_wizard._merge_engine_choices([dict(c) for c in pair])
    gpt = next((c for c in merged if c.get("engines")), None)
    check("a two-engine model merges into one row, Underkeel default",
          len(merged) == 2 and gpt is not None and gpt["provider"] == "underkeel"
          and [e["provider"] for e in gpt["engines"]] == ["underkeel", "lm_studio"]
          and gpt["label"] == "gpt-oss-20b", str(merged))
    setup_wizard._record_engine_pref("lm_studio", "gpt-oss-20b")
    merged = setup_wizard._merge_engine_choices([dict(c) for c in pair])
    gpt = next(c for c in merged if c.get("engines"))
    check("the remembered engine preference sticks", gpt["provider"] == "lm_studio", str(gpt))
    pair[0]["current"] = True
    merged = setup_wizard._merge_engine_choices([dict(c) for c in pair])
    gpt = next(c for c in merged if c.get("engines"))
    check("the current pick's engine wins over the preference",
          gpt["provider"] == "underkeel" and gpt["current"] is True, str(gpt))
    variants = [
        {"group": "Underkeel", "provider": "underkeel", "model": "Qwen4-35B-A3B-Q2_K", "label": "Qwen4-35B-A3B-Q2_K",
         "current": False, "loaded": False, "state": None, "size_gb": 25.95},
        {"group": "Underkeel", "provider": "underkeel", "model": "Qwen4-35B-A3B-Q4_K_M", "label": "Qwen4-35B-A3B-Q4_K_M",
         "current": False, "loaded": False, "state": None, "size_gb": 30.64},
    ]
    merged_v = setup_wizard._merge_engine_choices([dict(c) for c in variants])
    check("quant variants in ONE store keep their own rows (not engine choices)",
          len(merged_v) == 2 and all("engines" not in c for c in merged_v), str(merged_v))

    # Engine + device labels (1.1.82): every picker row names the engine
    # that would serve it and the device it runs on; a serving network
    # source joins the picker under its own name with its address.
    from app.services import model_sources
    orig_status_fn, orig_discover = setup_wizard.status, model_sources.discover

    async def fake_status():
        return {"cloud_keys": [], "brain": {"provider": "underkeel", "answering_model": "phi4:mini", "state": "ready"},
                "underkeel": {"models": ["phi4:mini", "qwen3-moe:30b"], "sizes": {"phi4:mini": 2.32, "qwen3-moe:30b": 17.35},
                              "loaded": "phi4:mini", "online": True, "execution_path": "keel"},
                "ollama": {"models": [], "online": False},
                "lm_studio": {"models": [], "loaded": None, "online": False},
                "builtin": []}

    async def fake_discover():
        return [
            {"source_id": "razer1", "provider": "local", "name": "Razer", "base_url": "http://razer.ts.net:11434/v1",
             "where": "your network", "online": True, "models": [{"id": "llama3.1"}]},
            {"source_id": "sleep1", "provider": "local", "name": "SleepingPC", "base_url": "http://sleep.ts.net:11434/v1",
             "where": "your network", "online": False, "models": [{"id": "mistral"}]},
            {"source_id": "empty1", "provider": "local", "name": "EmptyPC", "base_url": "http://empty.ts.net:11434/v1",
             "where": "your network", "online": True, "models": []},
        ]

    orig_p2, orig_m2, orig_u2 = settings.llm_provider, settings.llm_model, settings.llm_base_url
    try:
        setup_wizard.status, model_sources.discover = fake_status, fake_discover
        settings.llm_provider, settings.llm_model, settings.llm_base_url = "underkeel", "phi4:mini", "http://127.0.0.1:11435/v1"
        q = asyncio.run(setup_wizard.quick())
        phi = next(c for c in q["choices"] if c["model"] == "phi4:mini")
        check("a local row names its engine and device",
              phi["engine_label"] == "Underkeel" and phi["device_label"] == "on this computer", str(phi))
        q30 = next(c for c in q["choices"] if c["model"] == "qwen3-moe:30b")
        check("loaded Underkeel model surfaces reported execution_path=keel, unloaded model never guesses",
              phi.get("execution_path") == "keel" and q30.get("execution_path") is None,
              f"phi={phi.get('execution_path')} q30={q30.get('execution_path')}")
        raz = next((c for c in q["choices"] if c["model"] == "llama3.1"), None)
        check("a serving network source joins the picker, device named",
              raz is not None and raz["provider"] == "local" and raz["device_label"] == "on Razer"
              and raz["base_url"] == "http://razer.ts.net:11434/v1", str(raz))
        devs = q.get("serving_devices") or []
        dev_labels = [d["label"] for d in devs]
        check("serving_devices offers This computer (local) and answering Razer only",
              dev_labels == ["This computer", "Razer"] and q.get("active_device") == "this_computer", str(devs))
        check("offline or empty network devices are never offered in serving_devices or choices",
              "SleepingPC" not in dev_labels and "EmptyPC" not in dev_labels
              and not any(c.get("model") == "mistral" for c in q["choices"]), str(devs))
        # When active pick is on Razer, active_device points to Razer
        settings.llm_provider, settings.llm_model, settings.llm_base_url = "local", "llama3.1", "http://razer.ts.net:11434/v1"
        q_raz = asyncio.run(setup_wizard.quick())
        check("active_device tracks Razer when serving from Razer",
              q_raz.get("active_device") == "source:razer1"
              and any(d["id"] == "source:razer1" and d["active"] for d in q_raz["serving_devices"]), str(q_raz["serving_devices"]))
    finally:
        setup_wizard.status, model_sources.discover = orig_status_fn, orig_discover
        settings.llm_provider, settings.llm_model, settings.llm_base_url = orig_p2, orig_m2, orig_u2

    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
