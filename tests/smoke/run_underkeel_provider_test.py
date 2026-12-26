"""
Underkeel as a first-class provider (services/underkeel_engine.py, llm.py, setup_wizard.py,
autoconnect.py, local_servers.py, model_budget.py):

  - the registry knows it by name, with its default endpoint, and a fresh config defaults to it
  - a running server is discovered by name (its /api/status must say engine "underkeel" —
    something else squatting on the port is not adopted)
  - the switcher lists it first among the local engines, and switching is a runtime act:
    Underkeel -> Ollama -> Underkeel, in one process, no restart
  - the supervisor adopts a running server instead of starting a second one, starts one
    when absent (a stand-in executable), stops only its own, and a deliberate OFF sticks:
    ensure_running refuses until the user picks Underkeel again
  - the RAM broker accounts its resident model from the server's own weight_bytes
  - feature #3/#4: the picker lists the server's catalog with sizes and its actual
    resident model; picking a model drives the server's /api/models/load; and the
    OFF -> ON round-trip (unload, pick again, chat) loads the pick and answers
    locally — a budget refusal after the person's own pick is stated, never a
    silent cloud reroute

The server is stood in for by a small stand-in speaking its real API shape (probed live
2026-12-04). Throwaway data folder and keyring; the budget fractions are widened by env
so the lifecycle mechanics are what is under test (the gate math has its own suites).
  .venv/bin/python tests/smoke/run_underkeel_provider_test.py
"""
import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(tempfile.mkdtemp(prefix="xod-underkeel-"))


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _closed_port() -> int:
    return _free_port()


os.environ.setdefault("XOD_SPEECH", "off")
os.environ.update({"XOD_DATA_DIR": str(TMP / "data"), "PYTHON_KEYRING_BACKEND": "tests.support.filekeyring.FileKeyring",
                   "XOD_TEST_KEYRING_FILE": str(TMP / "keys.json"), "XOD_NO_UPDATE_CHECK": "1",
                   "OLLAMA_HOST": f"127.0.0.1:{_closed_port()}",
                   "XOD_MODEL_BUDGET_FRAC": "1.0", "XOD_MODEL_FREE_FLOOR_FRAC": "0"})
for k in ("LLM_PROVIDER", "LLM_MODEL", "LLM_BASE_URL", "ANTHROPIC_API_KEY", "OPENAI_API_KEY",
          "GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY", "FIREWORKS_API_KEY"):
    os.environ.pop(k, None)
(TMP / "data").mkdir(parents=True)
sys.path.insert(0, str(ROOT))

results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"  {'PASS' if ok else 'FAIL'} {name}" + (f"  {detail}" if detail and not ok else ""), flush=True)


FAKE = r'''
import json, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

args = sys.argv[1:]
def opt(name, default=None):
    return args[args.index(name) + 1] if name in args else default
PORT = int(opt("--port", args[0] if args and args[0].isdigit() else "0"))
ENGINE = opt("--engine", "underkeel")
STATE = opt("--state", "")
LOADED = [opt("--model", "phi4:mini")]
MODELS = [
    {"name": "phi4:mini", "size_bytes": 2483627264, "ctx_len": 16384},
    {"name": "gemma3:4b", "size_bytes": 2489758112, "ctx_len": 131072},
]
def status():
    return {"engine": ENGINE, "ok": True, "loaded_model": LOADED[0],
            "weight_bytes": 2483627264 if LOADED[0] else 0,
            "max_ctx": 16384, "port": PORT}
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        if self.path == "/api/status": self._json(status())
        elif self.path == "/api/models":
            self._json({"models": [dict(m, loaded=(m["name"] == LOADED[0])) for m in MODELS]})
        elif self.path == "/v1/models":
            self._json({"data": [{"id": m["name"]} for m in MODELS]})
        else: self._json({"error": "nope"}, 404)
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        if self.path == "/api/models/unload":
            LOADED[0] = None
            if STATE: open(STATE, "a").write("unload\n")
            self._json(status())
        elif self.path == "/api/models/load":
            try: LOADED[0] = json.loads(body or b"{}").get("model")
            except Exception: LOADED[0] = None
            if STATE: open(STATE, "a").write("load\n")
            self._json(status())
        else: self._json({"error": "nope"}, 404)
ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
'''


def start_fake(port, engine="underkeel", state=""):
    script = TMP / f"fake-{port}.py"
    script.write_text(FAKE)
    p = subprocess.Popen([sys.executable, str(script), "--port", str(port),
                          "--engine", engine, "--state", state])
    for _ in range(50):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=1) as r:
                if r.status == 200:
                    return p
        except Exception:
            time.sleep(0.1)
    raise SystemExit(f"fake server on {port} never came up")


async def main() -> None:
    from app.config import settings, Settings
    from app.services import llm as llm_mod
    from app.services.llm import llm_service
    from app.services import autoconnect, setup_wizard, local_servers, model_budget
    from app.services import underkeel_engine as ue
    from app.services.storage import set_setting

    llm = llm_service

    # ---- the registry and the fresh-config default
    check("underkeel in LOCAL_PROVIDERS", "underkeel" in llm_mod.LOCAL_PROVIDERS)
    check("display name is Underkeel", llm_mod.PROVIDER_NAMES.get("underkeel") == "Underkeel")
    check("Underkeel listed first in PROVIDER_NAMES", list(llm_mod.PROVIDER_NAMES)[0] == "underkeel")
    check("underkeel streams end with [DONE]", "underkeel" in llm_mod.ENDS_WITH_DONE)
    fresh = Settings()
    check("fresh config defaults to Underkeel",
          (fresh.llm_provider, fresh.llm_base_url, fresh.llm_model)
          == ("underkeel", "http://127.0.0.1:11435/v1", "phi4:mini"),
          f"got {(fresh.llm_provider, fresh.llm_base_url, fresh.llm_model)}")

    # ---- endpoints
    pa, pb = _free_port(), _free_port()
    base_a = f"http://127.0.0.1:{pa}/v1"
    settings.llm_provider, settings.llm_base_url, settings.llm_model = "underkeel", base_a, "phi4:mini"
    ep = llm._build_endpoint("underkeel", "gemma3:4b")
    check("endpoint uses the configured base + key", ep["base_url"] == base_a and ep["api_key"] == "underkeel")
    check("endpoint passes the model through", ep["model"] == "gemma3:4b")
    ep2 = llm._build_endpoint("underkeel", "accounts/fireworks/models/glm-5p3-flash")
    check("a cloud-shaped saved id falls back to phi4:mini", ep2["model"] == "phi4:mini", ep2["model"])
    check("native base strips /v1", llm.get_underkeel_native_base() == f"http://127.0.0.1:{pa}")

    settings.llm_provider = "openai"
    check("tier fallback names Underkeel as the local provider",
          llm.get_available_tiers()["local_provider"] == "underkeel")
    settings.llm_provider = "underkeel"

    # ---- discovery by name, against the stand-in server
    state_a = str(TMP / "state-a.txt")
    fake_a = start_fake(pa, state=state_a)
    fake_b = start_fake(pb, engine="not-underkeel")
    try:
        st = await llm.get_underkeel_status()
        check("status: online with the resident model", st["online"] and (st["loaded_model"] or {}).get("key") == "phi4:mini")
        check("status: catalog carries sizes", any(m["key"] == "gemma3:4b" and (m.get("size_gb") or 0) > 2 for m in st["models"]))
        check("status: weight from weight_bytes", abs((st.get("weight_gb") or 0) - 2.31) < 0.05, str(st.get("weight_gb")))

        settings.llm_base_url = f"http://127.0.0.1:{pb}/v1"
        st_b = await llm.get_underkeel_status()
        check("a different engine on the port is not Underkeel", st_b["online"] is False)
        settings.llm_base_url = base_a

        entries = await autoconnect.discover()
        uk_entries = [e for e in entries if e.get("provider") == "underkeel"]
        check("autoconnect discovers Underkeel by name",
              bool(uk_entries) and uk_entries[0]["name"] == "Underkeel"
              and uk_entries[0]["models"] and uk_entries[0]["models"][0]["id"] == "phi4:mini")

        w = await setup_wizard._underkeel()
        check("wizard probe sees it loaded", w["online"] and w["loaded"] == "phi4:mini" and "gemma3:4b" in w["models"])

        out = await setup_wizard.quick()
        groups = [c["group"] for c in out["choices"]]
        check("switcher has an Underkeel group", "Underkeel" in groups)
        first_uk = groups.index("Underkeel") if "Underkeel" in groups else 99
        check("Underkeel precedes Ollama and LM Studio in the switcher",
              all(first_uk < groups.index(g) for g in ("Ollama", "LM Studio") if g in groups))
        cur = [c for c in out["choices"] if c["group"] == "Underkeel" and c["model"] == "phi4:mini"]
        check("the running model is the current choice", bool(cur) and cur[0]["current"] is True)
        check("quick() reports underkeel_online", out.get("underkeel_online") is True)
        js = (ROOT / "app/static/js/model_switcher.js").read_text()
        check("frontend group order puts Underkeel right after In use",
              '"In use", "Underkeel", "Online"' in js)

        # ---- switching is a runtime act: Underkeel -> Ollama -> Underkeel
        r = setup_wizard.choose("underkeel", "phi4:mini", base_a)
        check("choose Underkeel", r["success"] and settings.llm_provider == "underkeel")
        r = setup_wizard.choose("ollama", "llama3.1", None)
        check("switch away to Ollama at runtime", r["success"] and settings.llm_provider == "ollama")
        r = setup_wizard.choose("underkeel", "phi4:mini", None)
        check("switch back to Underkeel", r["success"] and settings.llm_provider == "underkeel")
        check("switching back restores the default base URL",
              settings.llm_base_url == "http://127.0.0.1:11435/v1", settings.llm_base_url)
        setup_wizard.choose("underkeel", "phi4:mini", base_a)

        # ---- the supervisor: adopt, never duplicate
        eng = ue.underkeel_engine
        st = await eng.ensure_running("phi4:mini")
        check("ensure_running adopts the running server", (st or {}).get("loaded_model") == "phi4:mini")
        check("adoption starts no second process", eng.ours_running() is False)

        # ---- stop from the panel: adopted server is unloaded, off sticks
        rep = await local_servers.report()
        uk_entry = next((s for s in rep["servers"] if s["id"] == "underkeel"), {})
        check("local-servers report carries an Underkeel entry", bool(uk_entry))
        check("report: running, stoppable, memory accounted",
              uk_entry.get("running") and uk_entry.get("can_stop")
              and abs((uk_entry.get("memory_gb") or 0) - 2.31) < 0.2,
              json.dumps(uk_entry)[:200])
        res = await local_servers.stop("underkeel")
        check("stop succeeds against the adopted server", res["success"] is True, res.get("message", ""))
        check("stop unloaded the model (the server itself keeps running)",
              Path(state_a).exists() and "unload" in Path(state_a).read_text()
              and (await eng.probe() or {}).get("engine") == "underkeel")
        check("a deliberate off is recorded", ue.user_off() is True)
        try:
            await eng.ensure_running("phi4:mini")
            check("supervision does not resurrect a server turned off on purpose", False)
        except RuntimeError as e:
            check("supervision does not resurrect a server turned off on purpose", "turned off" in str(e))
        r = setup_wizard.choose("underkeel", "phi4:mini", base_a)
        check("picking Underkeel again turns it back on", r["success"] and ue.user_off() is False)

        # ---- the broker accounts it
        with urllib.request.urlopen(urllib.request.Request(
                f"http://127.0.0.1:{pa}/api/models/load",
                data=json.dumps({"model": "phi4:mini"}).encode(),
                headers={"Content-Type": "application/json"}), timeout=5):
            pass
        check("underkeel is a broker engine", "underkeel" in model_budget.ENGINES)
        check("budget status lists the engine",
              any(e["engine"] == "underkeel" for e in model_budget.budget_status()["engines"]))
        snap = await model_budget.model_budget.reconcile()
        uk_models = snap["engines"]["underkeel"]["models"]
        check("broker observes the resident model at its real weight",
              bool(uk_models) and uk_models[0]["model"] == "phi4:mini"
              and abs((uk_models[0]["gb"] or 0) - 2.31) < 0.05, json.dumps(uk_models)[:200])


        # ---- feature #3/#4: the pick drives the load; OFF -> ON round-trips
        out = await setup_wizard.quick()
        uk_rows = {c["model"]: c for c in out["choices"] if c["group"] == "Underkeel"}
        check("picker catalog lists the server's models with sizes",
              (uk_rows.get("phi4:mini") or {}).get("size_gb") == 2.31
              and (uk_rows.get("gemma3:4b") or {}).get("size_gb", 0) > 2,
              json.dumps(uk_rows)[:200])
        check("picker marks the resident model loaded, the other not",
              (uk_rows.get("phi4:mini") or {}).get("loaded") is True
              and (uk_rows.get("gemma3:4b") or {}).get("loaded") is False)

        res = await llm.load_underkeel_model("gemma3:4b")
        check("load drives the server's own /api/models/load",
              res.get("success") is True, res.get("message", ""))
        check("the picked model is resident (the old one evicted)",
              (await eng.probe() or {}).get("loaded_model") == "gemma3:4b")
        out = await setup_wizard.quick()
        uk_rows = {c["model"]: c for c in out["choices"] if c["group"] == "Underkeel"}
        check("the picker reflects the server's actual resident model",
              (uk_rows.get("gemma3:4b") or {}).get("loaded") is True
              and (uk_rows.get("phi4:mini") or {}).get("loaded") is False)
        res = await llm.load_underkeel_model("phi4:mini")
        check("switching back loads phi4:mini", res.get("success") is True
              and (await eng.probe() or {}).get("loaded_model") == "phi4:mini")
        loads_before = Path(state_a).read_text().count("load")
        res = await llm.load_underkeel_model("phi4:mini")
        check("loading the resident model is a no-op success",
              res.get("success") is True and "already loaded" in res.get("message", "")
              and Path(state_a).read_text().count("load") == loads_before)

        # The OFF -> ON round-trip through the chat path: unload (the state a
        # deliberate OFF leaves behind), then a chat must load the pick and
        # proceed locally. The 1.1.68 acceptance gap was this exact sequence
        # ending in a cloud answer nobody asked for.
        res = await llm.unload_underkeel_model()
        check("unload empties the server (it keeps running)",
              res.get("success") is True and (await eng.probe() or {}).get("loaded_model") is None)
        info, _ = await llm._ensure_local_or_route(llm._build_endpoint("underkeel", "phi4:mini"))
        check("chat after OFF -> ON proceeds on Underkeel (no reroute)",
              info["provider"] == "underkeel", info["provider"])
        check("the chat path loaded the picked model",
              (await eng.probe() or {}).get("loaded_model") == "phi4:mini")

        # A deliberate OFF still sticks through the chat path.
        ue.set_user_off(True)
        try:
            await llm._ensure_local_or_route(llm._build_endpoint("underkeel", "phi4:mini"))
            check("chat path honours a deliberate off", False)
        except RuntimeError as e:
            check("chat path honours a deliberate off", "turned off" in str(e))
        r = setup_wizard.choose("underkeel", "phi4:mini", base_a)
        check("picking Underkeel again clears the off for the chat path",
              r["success"] and ue.user_off() is False)

        # A budget refusal after the person's own pick is stated, never a
        # silent cloud reroute — even with a cloud model configured. A pick
        # Xod made by itself keeps the designed reroute.
        await llm.unload_underkeel_model()
        orig_check_load = model_budget.model_budget.check_load
        orig_cloud = llm._budget_cloud_endpoint

        async def refuse_load(engine, model, est_gb, source, replace_gb=None):
            return {"allowed": False, "engine": engine, "model": model, "est_gb": est_gb,
                    "route": "cloud", "queued": False, "reasons": ["test refusal"]}

        model_budget.model_budget.check_load = refuse_load
        llm._budget_cloud_endpoint = lambda: {"provider": "fireworks", "model": "test-cloud",
                                              "base_url": "http://127.0.0.1:9/v1", "api_key": "k"}
        try:
            await llm._ensure_local_or_route(llm._build_endpoint("underkeel", "phi4:mini"))
            check("a refusal after an explicit pick raises instead of rerouting", False)
        except model_budget.ModelBudgetRefused as e:
            check("a refusal after an explicit pick raises instead of rerouting",
                  "test refusal" in str(e))
        res = await llm.load_underkeel_model("phi4:mini")
        check("the load states a budget refusal (no silent fallback)",
              res.get("success") is False and res.get("budget_refused") is True
              and "test refusal" in res.get("message", ""), res.get("message", ""))
        set_setting("model_chosen_by", "auto")
        info, _ = await llm._ensure_local_or_route(llm._build_endpoint("underkeel", "phi4:mini"))
        check("a pick Xod made itself keeps the designed cloud reroute",
              info["provider"] == "fireworks", info["provider"])
        model_budget.model_budget.check_load = orig_check_load
        llm._budget_cloud_endpoint = orig_cloud
        set_setting("model_chosen_by", "you")
        res = await llm.load_underkeel_model("phi4:mini")
        check("the round-trip ends with the picked model resident",
              res.get("success") is True
              and (await eng.probe() or {}).get("loaded_model") == "phi4:mini")

        # ---- start-if-absent, with a stand-in executable; stop kills only our own
        fake_a.terminate()
        fake_a.wait(timeout=10)
        fakebin = TMP / "fake-underkeel"
        fakebin.write_text(f"#!{sys.executable}\n" + FAKE)
        fakebin.chmod(0o755)
        set_setting("underkeel_path", str(fakebin))
        if os.name == "nt":
            # Windows does not execute a Python shebang. Launch just this fixture
            # with the test interpreter, preserving the real process lifecycle.
            from unittest.mock import patch
            import subprocess
            launch = subprocess.Popen
            def start_fixture(cmd, *args, **kwargs):
                if cmd[0] == str(fakebin):
                    cmd = [sys.executable, *cmd]
                return launch(cmd, *args, **kwargs)
            with patch.object(subprocess, "Popen", start_fixture):
                st = await eng.ensure_running("phi4:mini")
        else:
            st = await eng.ensure_running("phi4:mini")
        check("ensure_running starts the server when absent", (st or {}).get("loaded_model") == "phi4:mini")
        check("the started server is ours", eng.ours_running() is True)
        await eng.stop()
        check("stop ends our server and nothing answers", eng.ours_running() is False and await eng.probe() is None)
    finally:
        for p in (fake_a, fake_b):
            try:
                p.terminate()
            except Exception:
                pass


if __name__ == "__main__":
    asyncio.run(main())
    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed")
    raise SystemExit(1 if failed else 0)
