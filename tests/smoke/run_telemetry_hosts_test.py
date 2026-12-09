"""
Telemetry records and hosts registry (TELEMETRY-SPEC + DEVICE-ROUTING-SPEC,
slice 1, Dec 9 2026):

- build_record produces every spec field, takes token counts and speeds
  from the serving response (OpenAI-style usage and the native
  prompt_eval/eval shape), computes decode_tps as
  eval_count / eval_duration seconds for the native shape, and leaves the
  fields no source can split (cached_tokens, fresh_tokens, queue_ms) null
  rather than estimating them.
- record_call appends exactly one JSON line per record to
  telemetry/requests.jsonl in the app data dir.
- The hosts registry import builds entries from a fixture configuration
  (configured cloud backend with a key, plus the local Underkeel serve),
  marks the configured backend active, stores only a credential reference
  (never the key), is idempotent, and never overwrites a user rename.

Each scenario runs in a fresh interpreter with an isolated XOD_DATA_DIR and
the file keyring, so no real data and no real Keychain is ever touched.

  python tests/smoke/run_telemetry_hosts_test.py
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
os.environ.setdefault("XOD_SPEECH", "off")  # tests never reach the speakers

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS {name}")
    else:
        failed += 1
        print(f"  FAIL {name}")


def run_child(code, env_extra=None):
    tmp = tempfile.mkdtemp(prefix="xod-telemetry-hosts-")
    env = dict(os.environ)
    env.update({
        "XOD_DATA_DIR": tmp,
        "XOD_SPEECH": "off",
        "XOD_REPO_ROOT": str(ROOT),
        "PYTHON_KEYRING_BACKEND": "tests.support.filekeyring.FileKeyring",
    })
    for k in ("LLM_PROVIDER", "LLM_BASE_URL", "LLM_MODEL"):
        env.pop(k, None)
    if env_extra:
        env.update(env_extra)
    r = subprocess.run([sys.executable, "-c", code], env=env,
                       capture_output=True, text=True, timeout=180)
    if r.returncode != 0:
        print(r.stdout)
        print(r.stderr, file=sys.stderr)
        raise SystemExit(f"child failed rc={r.returncode}")
    lines = [ln for ln in r.stdout.splitlines() if ln.strip().startswith("RESULT ")]
    assert lines, f"child printed no RESULT line:\n{r.stdout}"
    return json.loads(lines[-1][len("RESULT "):]), tmp


TELEMETRY_CHILD = r"""
import json, os, sys
sys.path.insert(0, os.environ["XOD_REPO_ROOT"])
from app.services import telemetry

meta = {"engine_version": "underkeel 0.4.2", "model_quant": "Q4_K_M",
        "server_device": "test-mac"}
info = {"provider": "underkeel", "model": "phi4:mini",
        "base_url": "http://127.0.0.1:11435/v1"}

# OpenAI-style usage, as Underkeel's /v1 endpoint returns it.
r1 = telemetry.build_record(
    info=info,
    usage={"prompt_tokens": 729, "completion_tokens": 9, "prefill_ms": 1210.0,
           "tokens_per_second": 49.9},
    started=1000.0, first_token_at=1001.84, ended=1002.02,
    finish_reason="stop", error=None, engine_meta=meta)
# Native generate usage: decode_tps = eval_count / (eval_duration seconds).
r2 = telemetry.build_record(
    info=info,
    usage={"prompt_eval_count": 100, "eval_count": 50,
           "prompt_eval_duration": 500_000_000, "eval_duration": 2_000_000_000},
    started=2000.0, first_token_at=2000.5, ended=2002.5,
    finish_reason="length", error=None, engine_meta=meta)
# Cloud usage: only totals, so speeds and prefill stay null.
r3 = telemetry.build_record(
    info={"provider": "openai", "model": "gpt-x", "base_url": "https://api.openai.com/v1"},
    usage={"prompt_tokens": 10, "completion_tokens": 5},
    started=3000.0, first_token_at=3000.25, ended=3001.0,
    finish_reason="stop", error=None,
    engine_meta={"server_device": "openai", "model_quant": None})
# A failed call still gets a record, with the error and no invented counts.
r4 = telemetry.build_record(
    info=info, usage=None, started=4000.0, first_token_at=None, ended=4000.1,
    finish_reason="error", error="connect failed", engine_meta=meta)

telemetry.record_call(r1)
telemetry.record_call(r2)
path = telemetry.telemetry_path()
lines = path.read_text(encoding="utf-8").strip().splitlines() if path.exists() else []

print("RESULT " + json.dumps({
    "r1": r1, "r2": r2, "r3": r3, "r4": r4,
    "jsonl_lines": len(lines),
    "jsonl_first_ok": bool(lines) and json.loads(lines[0])["request_id"] == r1["request_id"],
    "speed": telemetry.median_decode_tps(provider="underkeel"),
}))
"""

recs, _ = run_child(TELEMETRY_CHILD)
r1, r2, r3, r4 = recs["r1"], recs["r2"], recs["r3"], recs["r4"]
SPEC_FIELDS = ["ts", "request_id", "client", "client_device", "server_device",
               "route", "provider", "engine_version", "model", "model_quant",
               "endpoint", "prompt_tokens", "cached_tokens", "fresh_tokens",
               "ttft_ms", "prefill_ms", "decode_tps", "output_tokens",
               "total_ms", "queue_ms", "finish_reason", "error"]
check("record carries every spec field", all(f in r1 for f in SPEC_FIELDS))
check("openai-style prompt tokens", r1["prompt_tokens"] == 729)
check("openai-style output tokens", r1["output_tokens"] == 9)
check("openai-style prefill ms", r1["prefill_ms"] == 1210.0)
check("openai-style decode tps from response", r1["decode_tps"] == 49.9)
check("endpoint is the path hit", r1["endpoint"] == "/v1/chat/completions")
check("route is local_engine", r1["route"] == "local_engine")
check("ttft measured backend-side", r1["ttft_ms"] == 1840)
check("total measured backend-side", r1["total_ms"] == 2020)
check("cache split stays null, never estimated",
      r1["cached_tokens"] is None and r1["fresh_tokens"] is None)
check("queue stays null", r1["queue_ms"] is None)
check("native prompt tokens", r2["prompt_tokens"] == 100)
check("native output tokens", r2["output_tokens"] == 50)
check("native prefill ms from ns duration", r2["prefill_ms"] == 500.0)
check("native decode tps = eval_count / eval_duration s", r2["decode_tps"] == 25.0)
check("finish reason passes through", r2["finish_reason"] == "length")
check("cloud route", r3["route"] == "cloud")
check("cloud server_device is the provider", r3["server_device"] == "openai")
check("cloud decode tps null when unreported", r3["decode_tps"] is None)
check("cloud prefill null when unreported", r3["prefill_ms"] is None)
check("error record keeps the error", r4["finish_reason"] == "error" and r4["error"] == "connect failed")
check("error record invents no counts", r4["prompt_tokens"] is None and r4["decode_tps"] is None)
check("one JSONL line per record", recs["jsonl_lines"] == 2)
check("JSONL line parses back to the record", recs["jsonl_first_ok"])
check("median recent speed from history", recs["speed"] in (37.4, 37.45, 37.5))

HOSTS_CHILD = r"""
import json, os, sys
sys.path.insert(0, os.environ["XOD_REPO_ROOT"])
from app.services.storage import init_db, set_setting
init_db()
set_setting("llm_provider", "openai")
set_setting("llm_model", "gpt-x")
set_setting("llm_base_url", "")
from app.services import secret_store
secret_store.save("openai_api_key", "sk-fixture-not-real")

from app.services import hosts
reg = hosts.load_registry()
entries = reg["hosts"]
cloud = [e for e in entries if e["kind"] == "cloud" and e["engine"] == "openai"]
local = [e for e in entries if e["kind"] == "local_engine" and e["engine"] == "underkeel"]
active = next((e for e in entries if e["host_id"] == reg["active_host_id"]), None)
blob = json.dumps(reg)

# Rename the cloud entry, reload: import must not duplicate or overwrite.
if cloud:
    cloud[0]["display_name"] = "My renamed cloud"
    hosts._save(reg)
reg2 = hosts.load_registry()
cloud2 = [e for e in reg2["hosts"] if e["kind"] == "cloud" and e["engine"] == "openai"]

print("RESULT " + json.dumps({
    "n_entries": len(entries),
    "n_cloud_openai": len(cloud),
    "n_local_underkeel": len(local),
    "active_is_openai": bool(active) and active["kind"] == "cloud" and active["engine"] == "openai",
    "cred_ref": cloud[0]["credential_ref"] if cloud else None,
    "key_leaked": "sk-fixture-not-real" in blob,
    "cloud_models": cloud[0].get("models") if cloud else None,
    "uk_candidates": local[0]["address_candidates"] if local else None,
    "after_reload_entries": len(reg2["hosts"]),
    "after_reload_cloud": len(cloud2),
    "rename_kept": bool(cloud2) and cloud2[0]["display_name"] == "My renamed cloud",
    "host_ids_stable": bool(cloud and cloud2) and cloud[0]["host_id"] == cloud2[0]["host_id"],
}))
"""

h, _ = run_child(HOSTS_CHILD)
check("import creates the configured cloud entry", h["n_cloud_openai"] == 1)
check("import creates the local Underkeel entry", h["n_local_underkeel"] == 1)
check("configured backend marked active", h["active_is_openai"])
check("credential stored as reference only", bool(h["cred_ref"]) and not h["key_leaked"])
check("configured model imported", h["cloud_models"] == ["gpt-x"])
check("underkeel candidate is the native base",
      bool(h["uk_candidates"]) and h["uk_candidates"][0].endswith(":11435"))
check("second load adds no duplicates",
      h["after_reload_entries"] == h["n_entries"] and h["after_reload_cloud"] == 1)
check("user rename survives re-import", h["rename_kept"])
check("host_id stable across loads", h["host_ids_stable"])

CLOUD_GATE_CHILD = r"""
import asyncio, json, os, sys
sys.path.insert(0, os.environ["XOD_REPO_ROOT"])
from app.services.storage import init_db, set_setting, get_setting
init_db()
set_setting("llm_provider", "underkeel")
set_setting("llm_model", "")
set_setting("llm_base_url", "")

from app.services import hosts

reg = hosts.load_registry()
cloud = {e["engine"]: e for e in reg["hosts"] if e["kind"] == "cloud"}
unkeyed = sorted(p for p, e in cloud.items() if not e.get("credential_ref"))

async def probe():
    payload = await hosts.list_hosts_with_state()
    rows = {h["engine"]: h for h in payload["hosts"]}
    refused = await hosts.set_active(cloud["groq"]["host_id"])
    return payload, rows, refused

payload, rows, refused = asyncio.run(probe())
provider_after_refusal = get_setting("llm_provider")
active_after_refusal = hosts.load_registry()["active_host_id"]

from app.services import secret_store
secret_store.save("groq_api_key", "sk-groq-test")

async def probe2():
    payload2 = await hosts.list_hosts_with_state()
    rows2 = {h["engine"]: h for h in payload2["hosts"]}
    switched = await hosts.set_active(cloud["groq"]["host_id"])
    return rows2, switched

rows2, switched = asyncio.run(probe2())

print("RESULT " + json.dumps({
    "cloud_providers_listed": sorted(cloud.keys()),
    "unkeyed_providers": unkeyed,
    "kind_groq": rows["groq"].get("kind") if "groq" in rows else None,
    "kind_underkeel": rows["underkeel"].get("kind") if "underkeel" in rows else None,
    "label_groq": rows["groq"].get("kind_label") if "groq" in rows else None,
    "label_underkeel": rows["underkeel"].get("kind_label") if "underkeel" in rows else None,
    "groq_has_key_before": rows["groq"].get("has_key") if "groq" in rows else None,
    "refused_ok": refused.get("ok"),
    "refused_error": refused.get("error"),
    "provider_after_refusal": provider_after_refusal,
    "active_unchanged_after_refusal": active_after_refusal == payload["active_host_id"],
    "groq_has_key_after": rows2["groq"].get("has_key") if "groq" in rows2 else None,
    "switch_ok": switched.get("ok"),
    "provider_after_switch": get_setting("llm_provider"),
}))
"""

g, _ = run_child(CLOUD_GATE_CHILD)
check("unkeyed cloud providers are listed, not invisible",
      g["cloud_providers_listed"] == ["anthropic", "fireworks", "gemini", "groq", "openai", "openrouter"])
check("unkeyed providers carry no credential reference", len(g["unkeyed_providers"]) == 6)
check("payload marks cloud and local kinds distinctly",
      g["kind_groq"] == "cloud" and g["kind_underkeel"] == "local_engine"
      and bool(g["label_groq"]) and bool(g["label_underkeel"]) and g["label_groq"] != g["label_underkeel"])
check("unkeyed row reports has_key false", g["groq_has_key_before"] is False)
check("unkeyed provider refused as active",
      g["refused_ok"] is False and "No API key" in (g["refused_error"] or ""))
check("refusal changes nothing",
      g["provider_after_refusal"] == "underkeel" and g["active_unchanged_after_refusal"])
check("keyed row reports has_key true", g["groq_has_key_after"] is True)
check("keyed cloud provider can be set active",
      g["switch_ok"] is True and g["provider_after_switch"] == "groq")

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
