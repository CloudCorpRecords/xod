#!/usr/bin/env python3
"""Smoke test for Agora Fireworks Flash Voice Screener (_needs_voice_screening + _screen_spoken_reply)."""
import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app import main as app_main


def test_fast_path_skips_clean_short_replies():
    assert app_main._needs_voice_screening("Done.") is False
    assert app_main._needs_voice_screening("Yep, it's live on your Mac.") is False
    # Noisy short replies SHOULD be screened
    assert app_main._needs_voice_screening("Updated /Users/alice/app/main.py — let me know if you need anything else!") is True
    assert app_main._needs_voice_screening("- Step 1: done\n- Step 2: done") is True
    # Long replies SHOULD be screened
    assert app_main._needs_voice_screening("a" * 200) is True


async def test_screener_trims_verbose_draft_and_strips_think():
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "choices": [{
            "message": {
                "content": "<think>cut filler</think>Done — your v1.1.59 release is live on GitHub."
            }
        }]
    }
    fake_client = AsyncMock()
    fake_client.__aenter__.return_value = fake_client
    fake_client.post.return_value = fake_resp

    with patch("app.services.llm.llm_service._build_endpoint", return_value={"api_key": "fw-test", "base_url": "https://api.fireworks.ai/inference/v1"}), \
         patch.object(app_main.httpx, "AsyncClient", return_value=fake_client):
        out = await app_main._screen_spoken_reply(
            "Did the release finish?",
            "Sure! Here's what I found:\n- Built /Users/alice/dist/Xod-1.1.59-arm64.dmg\n- Published to https://github.com/CloudCorpRecords/xod\nLet me know if you'd like me to do anything else!",
        )
    assert out == "Done — your v1.1.59 release is live on GitHub.", f"Unexpected output: {out!r}"


async def test_screener_falls_back_cleanly_without_key():
    raw = "Here's a long answer " + ("with details " * 25)
    with patch("app.services.llm.llm_service._build_endpoint", return_value={"api_key": "", "base_url": ""}):
        out = await app_main._screen_spoken_reply("Explain", raw)
    assert out == raw.strip()


if __name__ == "__main__":
    test_fast_path_skips_clean_short_replies()
    asyncio.run(test_screener_trims_verbose_draft_and_strips_think())
    asyncio.run(test_screener_falls_back_cleanly_without_key())
    print("PASS: all Agora Voice Screener tests passed!")
