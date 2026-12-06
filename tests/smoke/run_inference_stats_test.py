"""
Inference stats (1.1.74): the AI models panel's live numbers come from the
serving engine's own /api/status, normalized by llm.underkeel_live_stats —
and ONLY from there. A stub server stands in for Underkeel:

  - a split-GGUF loaded name resolves to the model's base name;
  - context % is the server's kv_pos over its max_ctx;
  - decode/prefill pass through (rounded), weights are the server's bytes;
  - the fields the server does not report are named in not_reported, never
    invented;
  - a server that does not name itself "underkeel", or does not answer,
    yields available=False with a plain reason.

  ~/xod-light-venv/bin/python tests/smoke/run_inference_stats_test.py
"""
import asyncio
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(tempfile.mkdtemp(prefix="xod-infstats-"))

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


STATUS = {
    "ok": True, "engine": "underkeel", "version": "0.4.0",
    "gpu_backend": "metal", "gpu_name": "Apple Silicon Metal",
    "loaded_model": "Qwen4-35B-A3B-Q4_K_M-00002-of-00003",
    "loading_model": None, "arch": "qwen4exp", "quant": "Q4_K_M",
    "weight_bytes": 2483627264, "kv_fmt": "f32",
    "kv_pos": 493, "max_ctx": 16384,
    "last_tok_s": 111.46632401092988, "last_prefill_ms": 405.392083,
    "busy": True, "prefix_hits": 3, "kv_shifts": 1,
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/api/status":
            body = json.dumps(STATUS).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *a):
        pass


async def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    os.environ["XOD_UNDERKEEL_URL"] = f"http://127.0.0.1:{port}"

    from app.services.llm import llm_service

    s = await llm_service.underkeel_live_stats()
    check("available when the engine answers", s.get("available") is True, str(s))
    check("engine identity passes through", s.get("engine") == "underkeel" and s.get("engine_version") == "0.4.0")
    check("split loaded name resolves to the base model",
          s.get("model") == "Qwen4-35B-A3B-Q4_K_M", str(s.get("model")))
    check("context % is kv_pos over max_ctx", s.get("context_pct") == 3.0, str(s.get("context_pct")))
    check("decode speed passes through rounded", s.get("last_decode_tok_s") == 111.5, str(s.get("last_decode_tok_s")))
    check("prefill passes through rounded", s.get("last_prefill_ms") == 405, str(s.get("last_prefill_ms")))
    check("weights are the server's bytes", s.get("weights_gb") == 2.31, str(s.get("weights_gb")))
    check("busy passes through", s.get("busy") is True)
    check("unreported fields are named, not invented",
          "time to first token" in (s.get("not_reported") or []) and "ttft" not in s and "load_ms" not in s)

    STATUS["engine"] = "something-else"
    s2 = await llm_service.underkeel_live_stats()
    check("a server that is not Underkeel yields available=False",
          s2.get("available") is False and "not Underkeel" in (s2.get("reason") or ""), str(s2))
    STATUS["engine"] = "underkeel"

    server.shutdown()
    s3 = await llm_service.underkeel_live_stats()
    check("a silent server yields available=False with a plain reason",
          s3.get("available") is False and "not answering" in (s3.get("reason") or ""), str(s3))

    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    if failed:
        print("FAILED:", *failed, sep="\n  ")
        sys.exit(1)
    print("SUMMARY: PASS")


if __name__ == "__main__":
    asyncio.run(main())
