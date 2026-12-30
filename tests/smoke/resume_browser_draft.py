"""Fresh chat backend for the isolated inbox recovery test. Chrome stays open."""
import asyncio
import json
import logging
import os
from pathlib import Path
import sys

import httpx

sys.path.insert(0, os.environ.get("XOD_BENCH_BACKEND",str(Path(__file__).resolve().parents[2])))


async def main():
    payload = json.load(sys.stdin)
    from app.services import browser_sandbox as bs, llm, storage, run_mode
    from app.config import settings
    from app import main as app_main

    root = Path(os.environ["XOD_DATA_DIR"])
    storage.init_db()
    run_mode.desktop_state(True)
    sb = bs.BrowserSandboxService(port=payload["port"], data_dir=str(root / "chrome"))
    bs.browser_sandbox_service = sb
    sb.active_tab_id = payload["decoy"]
    bs.load_user_profile = lambda: {}
    provider = payload["provider"]
    settings.fixed_inference = True
    if provider == "underkeel":
        from app.services import setup_wizard
        assert setup_wizard.choose(provider, payload["model"], os.environ["XOD_UNDERKEEL_URL"] + "/v1", how="you")["success"]
    elif provider == "fireworks":
        settings.llm_provider = "fireworks"
        settings.llm_model = payload["model"]
        settings.fireworks_api_key = payload["key"]
        settings.llm_base_url = "https://api.fireworks.ai/inference/v1"
    original = llm.llm_service.chat_completion
    used = []

    async def review(messages, **kwargs):
        assert "other@example.test" not in str(messages)
        if payload.get("restart") and kwargs.get("task")=="browser_draft_check":
            evidence=json.loads(messages[-1]["content"])
            assert evidence.get("prior_actions") and evidence.get("matched_user_constraints")
            assert evidence.get("displayed_calculation") == payload["calculation"]
            print("PASS verified previous actions and arithmetic supplied to review",flush=True)
        if provider != "offline":
            response = await original(messages=messages, **kwargs)
            assert response["_provider"] == provider
            if response.get("_model"):
                assert response["_model"].split("/")[-1] == payload["model"].split("/")[-1]
            used.append(kwargs.get("task"))
            return response
        used.append(kwargs.get("task"))
        if kwargs.get("task") == "browser_draft_check":
            return {"content": json.dumps({"done": True, "value": payload["total"]})}
        if str(messages[-1]["content"]).endswith("Answer YES or NO only."):
            assert "1. Fill" in messages[-1]["content"]
            return {"content": "YES"}
        if str(messages[-1]["content"]).endswith("Answer with one digit:"):
            assert "1. Fill" in messages[-1]["content"] and "2. " not in messages[-1]["content"]
            return {"content": "1"}
        elements = (await sb.observe(max_results=70))["elements"]
        blank = next(e for e in elements if e.get("tag") == "input" and not e.get("value"))
        return {"content": json.dumps(dict(action="type", index=blank["index"], text=payload["total"]))}

    llm.llm_service.chat_completion = review
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_main.app), base_url="http://127.0.0.1:8000") as client:
        async def send(query, folder=None):
            response = await client.post("/api/chat", json={"session_id": payload["sid"],
                "messages": [{"role":"user", "content":query}], "active_workspace_path":folder})
            response.raise_for_status()
            return response

        if payload.get("resume_file"):
            from app.services import browser_draft
            folder = root / "project"
            name = "Finish my draft and save it as answers.csv."
            existing = folder / "existing.csv"
            existing.write_text("keep")
            preflight = [(name, None, "Choose a workspace"),
                         (name.replace("answers", "../answers"), str(folder), "Choose a workspace"),
                         (name.replace("answers", "existing"), str(folder), "already exists")]
            if payload.get("original_file"):
                preflight.append(("continue my draft", str(folder), "name a new file"))
            for query, destination, reason in preflight:
                refused = await send(query, destination)
                assert reason in refused.text, refused.text[:350]
                assert not used and sb.active_tab_id == payload["decoy"] and not sb.claimed_tab_id
                assert existing.read_text() == "keep" and not (folder / "answers.csv").exists()
            print("PASS blocked missing folder, traversal and collision before resuming", flush=True)
            response = await send(name, str(folder))
            assert "Saved and reopened answers.csv" in response.text, response.text[-950:]
            assert browser_draft.load() is None
            replay = await send(name.replace("answers", "again"), str(folder))
            assert "verify a saved draft" in replay.text and not (folder / "again.csv").exists()
            print("PASS consumed receipt cannot be replayed", flush=True)
        else:
            query = "continue" if payload.get("bare") else "continue my draft"
            print("Sending recovery request", query, flush=True)
            response = await send(query)
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
    answer = "".join(e["content"] for e in events if e["type"] == "content")
    rec = sb.latest_mission or {}
    print("Recovery process:", used, rec.get("status"), answer[:210], flush=True)
    assert rec.get("status") == "completed" and rec.get("draft_recovery") and "browser_draft_check" in used
    if payload.get("restart"):
        assert answer.count("Verified existing entry")==1 and answer.count("Text entry")==1,answer[:400]
        print("PASS reported one verified prior entry and one new write")
    if payload.get("check_cpu"):
        from app.services.underkeel_engine import underkeel_engine
        assert underkeel_engine.ours_running() and (await underkeel_engine.probe())["execution_path"] == "cpu"
        assert underkeel_engine.restarts == 0
    assert sb.claimed_tab_id is None and sb.active_tab_id != payload["decoy"]
    assert answer and any(m["role"] == "assistant" and m["content"].strip() == answer.strip()
                          for m in storage.get_session_messages(payload["sid"]))
    (root / "recovered.json").write_text(json.dumps(dict(
        status=rec["status"], final_answer=rec["final_answer"], tab=sb.active_tab_id,
        steps=[{key: step.get(key) for key in ("action", "status", "verified", "recovered") if key in step}
               for step in rec["steps"]])))


async def run():
    from app.services.underkeel_engine import underkeel_engine
    try:
        await main()
    finally:
        if underkeel_engine.ours_running():
            await underkeel_engine.stop()


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    asyncio.run(run())
