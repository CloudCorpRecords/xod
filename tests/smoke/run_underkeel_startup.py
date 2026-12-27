"""Measure cold and warm Xod inference using an isolated CPU Underkeel process."""
import asyncio
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
binary = Path(sys.argv[1]).resolve(strict=True)
if "cpu" not in binary.name.lower():
    raise SystemExit("Pass the CPU-only Underkeel executable")
tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    base = f"http://127.0.0.1:{sock.getsockname()[1]}"
os.environ.update(XOD_DATA_DIR=tmp.name, UNDERKEEL_CPU="1", XOD_UNDERKEEL_PATH=str(binary),
                  XOD_UNDERKEEL_URL=base, XOD_SPEECH="off", XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
from app.services import storage, setup_wizard, model_budget
from app.services.llm import llm_service
from app.services.underkeel_engine import underkeel_engine as engine
from app.config import settings

storage.init_db()
model = os.getenv("XOD_TEST_MODEL", "llama3.2:1b")
settings.fixed_inference = True
assert setup_wizard.choose("underkeel", model, base + "/v1", how="you")["success"]
assert llm_service.get_endpoint_info()["base_url"] == base + "/v1"


async def main():
    start = time.perf_counter()

    def stamp(label, duration):
        print(f"{time.perf_counter()-start:.3f} {label} {duration:.3f}s", flush=True)

    def timed(fn):
        async def wrapper(*args, **kwargs):
            before = time.perf_counter()
            try:
                return await fn(*args, **kwargs)
            finally:
                stamp(fn.__name__, time.perf_counter()-before)
        return wrapper

    try:
        with (patch.object(engine, "probe", timed(engine.probe)),
              patch.object(engine, "ensure_running", timed(engine.ensure_running)),
              patch.object(llm_service, "_gate_local_chat_or_cloud", timed(llm_service._gate_local_chat_or_cloud)),
              patch.object(model_budget.model_budget, "require_load", timed(model_budget.model_budget.require_load)),
              patch.object(llm_service, "_ensure_local_or_route", timed(llm_service._ensure_local_or_route))):
            for run in ("cold", "warm"):
                before = time.perf_counter()
                reply = await llm_service.chat_completion(messages=[{"role":"user","content":"Reply with only YES."}],
                                                           think=False, temperature=0, max_tokens=4)
                elapsed = time.perf_counter()-before
                assert reply["_provider"] == "underkeel" and reply["content"].strip()
                assert engine.ours_running() and engine.restarts == 0
                status = await engine.probe()
                assert status["execution_path"] == "cpu" and status["loaded_model"]
                if run == "warm" and "--verify-cache" in sys.argv:
                    from app.services import usage_ledger
                    totals = usage_ledger.summary("today")["totals"]
                    recorded = [json.loads(line) for line in usage_ledger.LEDGER.read_text(encoding="utf8").splitlines()]
                    assert len(recorded) == 2 and all(row["tokens_source"] == "api" for row in recorded)
                    warm = recorded[-1]
                    assert warm["cached_tokens"] == status["prefix_hits"] == warm["prompt_tokens"] - 1 > 0
                    assert totals["cached_tokens"] == warm["cached_tokens"] and totals["cache_hit_rate"] > 0
                    print("PASS engine and Xod usage totals agree", totals["cached_tokens"])
                print("PASS", run, json.dumps(dict(seconds=round(elapsed,3), prefill_ms=status.get("last_prefill_ms"),
                                                  tokens_s=status.get("last_tok_s"), answer=reply["content"])), flush=True)
    finally:
        if engine.ours_running():
            await engine.stop()


if __name__ == "__main__":
    asyncio.run(main())
