"""
Role slots (1.1.78): the Seeing slot states the actual case, from what is
really installed — never the flat "nothing can see images yet".

Verified on the M4 (2026-12-06): no vision model in any local store
(Underkeel: text GGUFs only, no projectors; LM Studio: two text LLMs, all
typed "llm"; Ollama: empty), the chat model can't see, and memory search
answers live through LM Studio's nomic embedding model. The cases:

  - the chat model sees            -> "the chat model sees"
  - an Ollama vision helper exists -> it is named as the describer
  - a VLM sits in LM Studio        -> installed, but Xod's seeing runs
                                      through Ollama, so it can't use it yet
  - a VL model sits in Underkeel   -> installed, but Underkeel can't take
                                      image input
  - nothing anywhere               -> "no vision model installed" + the
                                      catalog pick that would work

  ~/xod-light-venv/bin/python tests/smoke/run_role_slots_test.py
"""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(tempfile.mkdtemp(prefix="xod-roles-"))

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
    from app.config import settings
    from app.services import model_hub, vision
    from app.services.llm import llm_service

    orig = (vision.main_sees, vision.model, llm_service.get_lmstudio_status,
            llm_service.get_underkeel_status, settings.llm_provider, settings.llm_model)

    def stub(sees, helper, lms_models, uk_models):
        async def main_sees():
            return sees

        async def vmodel():
            return helper

        async def lms(with_models=True):
            return {"online": True, "models": lms_models, "loaded_model": None}

        async def uk(with_models=True):
            return {"online": True, "models": uk_models, "loaded_model": None}

        vision.main_sees, vision.model = main_sees, vmodel
        llm_service.get_lmstudio_status, llm_service.get_underkeel_status = lms, uk

    try:
        settings.llm_provider, settings.llm_model = "underkeel", "gpt-oss-20b-MXFP4"

        stub(True, None, [], [])
        s = asyncio.run(model_hub.roles())["seeing"]
        check("chat model sees", s["state"] == "chat_sees" and s["how"] == "the chat model sees", str(s))

        stub(False, "qwen3-vl:4b", [], [])
        s = asyncio.run(model_hub.roles())["seeing"]
        check("ollama helper named", s["state"] == "helper" and s["model"] == "qwen3-vl:4b"
              and "describes images" in s["how"], str(s))

        stub(None, None, [{"key": "gemma-4-12b", "type": "vlm"}, {"key": "gpt-oss-20b", "type": "llm"}], [])
        s = asyncio.run(model_hub.roles())["seeing"]
        check("LM Studio VLM is installed-but-unservable, said plainly",
              s["state"] == "installed_unservable" and "gemma-4-12b" in s["how"]
              and "LM Studio" in s["how"] and "Ollama" in s["how"], str(s))

        stub(None, None, [], [{"key": "Qwen2.5-VL-7B-Q4_K_M"}])
        s = asyncio.run(model_hub.roles())["seeing"]
        check("Underkeel VL model is installed-but-unservable, said plainly",
              s["state"] == "installed_unservable" and "Underkeel" in s["how"]
              and "can't take image input" in s["how"], str(s))

        stub(None, None, [{"key": "gpt-oss-20b", "type": "llm"}],
             [{"key": "gpt-oss-20b-MXFP4"}, {"key": "Qwen4-35B-A3B-Q4_K_M"}])
        s = asyncio.run(model_hub.roles())["seeing"]
        check("nothing installed says so, and what would work",
              s["state"] == "none_installed" and s["how"].startswith("no vision model installed")
              and "Qwen3-VL 4B" in s["how"] and "Ollama" in s["how"]
              and "nothing can see" not in s["how"], str(s))

        r = asyncio.run(model_hub.roles())
        check("chat + memory slots still report", r["chat"]["model"] == "gpt-oss-20b-MXFP4"
              and r["memory"]["model"] == "nomic-embed-text", str(r))

        # The role rows are doors: role_choices() is what sits behind them.
        from app.services import ollama_hub
        orig_installed = ollama_hub.installed

        async def no_ollama():
            return []

        async def with_vision():
            return [{"name": "qwen3-vl:4b", "vision": True, "embedding": False, "size_gb": 3.1}]

        async def with_embeddings():
            return [{"name": "mxbai-embed-large", "vision": False, "embedding": True, "size_gb": 0.7}]

        try:
            stub(None, None, [{"key": "gpt-oss-20b", "type": "llm"}], [{"key": "gpt-oss-20b-MXFP4"}])
            ollama_hub.installed = no_ollama
            c = asyncio.run(model_hub.role_choices("seeing"))
            states = {row["model"]: row["state"] for row in c["rows"]}
            check("seeing door on an empty machine: catalog offers, honestly not installed",
                  states.get("qwen3-vl:4b") == "not_installed" and c["seeing"]["state"] == "none_installed", str(c))

            ollama_hub.installed = with_vision
            c = asyncio.run(model_hub.role_choices("seeing"))
            row = next((x for x in c["rows"] if x["model"] == "qwen3-vl:4b"), {})
            check("seeing door: an installed Ollama vision model can serve now",
                  row.get("state") == "ready", str(c))

            stub(None, "qwen3-vl:4b", [], [])
            c = asyncio.run(model_hub.role_choices("seeing"))
            row = next((x for x in c["rows"] if x["model"] == "qwen3-vl:4b"), {})
            check("seeing door: the active helper reads as serving",
                  row.get("state") == "serving", str(c))
            stub(None, None, [], [])

            # The engine's unified scan lists the Ollama VL model too (with
            # source "ollama"): it must NOT be flagged unservable — it is
            # the one serving.
            stub(None, "qwen3-vl:4b", [], [{"key": "qwen3-vl:4b", "source": "ollama"}])
            ollama_hub.installed = with_vision
            c = asyncio.run(model_hub.role_choices("seeing"))
            vl_rows = [x for x in c["rows"] if x["model"] == "qwen3-vl:4b"]
            check("the serving VL model is not also flagged unservable",
                  len(vl_rows) == 1 and vl_rows[0]["state"] == "serving", str(c))
            stub(None, None, [], [])

            ollama_hub.installed = with_embeddings
            stub(None, None, [{"key": "text-embedding-nomic-embed-text-v1.5", "type": "embeddings"}], [])
            c = asyncio.run(model_hub.role_choices("memory"))
            by_model = {row["model"]: row for row in c["rows"]}
            check("memory door: nomic serves via LM Studio, others carry the re-index truth",
                  by_model["nomic-embed-text"]["state"] == "serving"
                  and by_model["nomic-embed-text"]["provider"] == "lm_studio"
                  and by_model["mxbai-embed-large"]["state"] == "installed"
                  and "re-index" in by_model["mxbai-embed-large"]["note"], str(c))
        finally:
            ollama_hub.installed = orig_installed
    finally:
        (vision.main_sees, vision.model, llm_service.get_lmstudio_status,
         llm_service.get_underkeel_status, settings.llm_provider, settings.llm_model) = orig

    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
