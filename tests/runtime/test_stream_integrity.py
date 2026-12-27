"""Transport fault injection at the model boundary, with real XOD stream parsing."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(XOD_DATA_DIR=tmp.name, HOME=tmp.name, XOD_NO_UPDATE_CHECK="1",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
from app.config import settings
from app.services.llm import LLMService

DONE = "data: [DONE]\n\n"


def frame(delta, reason=None):
    return "data: " + json.dumps({"choices": [{"delta": delta, "finish_reason": reason}]}) + "\n\n"


def call(name="read", args='{"path":"a"}', index=0, ident="item"):
    return frame({"tool_calls": [{"index": index, "id": ident,
                  "function": {"name": name, "arguments": args}}]})


class Integrity(unittest.IsolatedAsyncioTestCase):
    async def run_stream(self, *responses, provider="fireworks", chat=False):
        settings.inference_paused = False
        service = LLMService()
        info = dict(provider=provider, model="fixture", base_url="http://127.0.0.1:1/v1", api_key="fixture")
        self.requests = []

        async def send(client, request, **kwargs):
            body = responses[min(len(self.requests), len(responses) - 1)]
            self.requests.append(json.loads(request.content))
            return httpx.Response(200, content=body.encode(), request=request)

        with patch.object(httpx.AsyncClient, "send", send), patch("asyncio.sleep", AsyncMock()), \
             patch.object(service, "_ensure_local_or_route", AsyncMock(return_value=(info, None))):
            stream = service.stream_chat_completion if chat else service.deliberate_stream
            return [ev async for ev in stream([dict(role="user", content="read a file")], endpoint_override=info)]

    async def test_only_underkeel_gets_disconnect_opt_in_after_routing(self):
        settings.inference_paused = False
        service = LLMService()
        sent = []

        async def send(client, request, **kwargs):
            sent.append(json.loads(request.content))
            return httpx.Response(200, request=request, json={"choices": [
                {"message": {"role": "assistant", "content": "OK"}, "finish_reason": "stop"}]})

        initial = dict(provider="underkeel", model="fixture", base_url="http://127.0.0.1:1/v1", api_key="fixture")
        for provider in ("fireworks", "underkeel"):
            routed = dict(initial, provider=provider)
            with patch.object(httpx.AsyncClient, "send", send), patch.object(
                    service, "_ensure_local_or_route", AsyncMock(return_value=(routed, None))):
                await service.chat_completion([{"role": "user", "content": "Test"}], endpoint_override=initial)
        self.assertEqual(len(sent), 2)
        self.assertNotIn("cancel_on_disconnect", sent[0])
        self.assertIs(sent[1]["cancel_on_disconnect"], True)

    async def test_clean_eof_without_terminal_discards_whole_attempt(self):
        for provider in ("fireworks", "underkeel"):
            with self.subTest(provider=provider):
                events = await self.run_stream(call("wrong"), call()+DONE, provider=provider)
                self.assertEqual(len(self.requests), 2)
                self.assertEqual(self.requests[0], self.requests[1])
                self.assertEqual([e["type"] for e in events], ["deliberation_complete"])
                self.assertEqual([c["function"]["name"] for c in events[0]["tool_calls"]], ["read"])

    async def test_corrupt_batch_cannot_release_first_call(self):
        for bad in (call("write", '{"x":', 1, "other"), "data: broken\n\n",
                    call("write", "{}", 1), frame({}, "length"), frame({}, "content_filter")):
            with self.subTest(bad=bad):
                events = await self.run_stream(call()+bad+DONE)
                self.assertEqual([e["type"] for e in events], ["error"])
                self.assertLessEqual(len(self.requests), 3)

    async def test_empty_decision_is_retried(self):
        events = await self.run_stream(DONE, frame({"content":"ready"}, "stop")+DONE)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(events[-1]["content"], "ready")

    async def test_provider_error_does_not_release_a_pending_call(self):
        events = await self.run_stream(call()+"event: error\n"+DONE)
        self.assertEqual([e["type"] for e in events], ["error"])
        self.assertEqual(len(self.requests), 1)

    async def test_exhausted_retries_never_dispatch(self):
        for chat in (True, False):
            events = await self.run_stream(frame({"role":"assistant"}), chat=chat)
            self.assertEqual(len(self.requests), 3)
            self.assertEqual([e["type"] for e in events], ["error"])

    async def test_invalid_sibling_arguments(self):
        for args in ('{"path":"a","path":"b"}', '{"price":NaN}', "null", "[]"):
            events = await self.run_stream(call()+call("write", args, 1, "other")+DONE)
            self.assertEqual([e["type"] for e in events], ["error"])

    async def test_cannot_append_an_action_after_finish(self):
        events = await self.run_stream(frame({}, "stop")+call()+DONE)
        self.assertEqual([e["type"] for e in events], ["error"])

    async def test_no_replay_after_visible_output(self):
        for chat in (False, True):
            with self.subTest(chat=chat):
                events = await self.run_stream(frame({"content":"partial"}), call()+DONE, chat=chat)
                self.assertEqual(len(self.requests), 1)
                self.assertEqual([e["type"] for e in events if e["type"] in ("content","error")],
                                 ["content","error"])

    async def test_no_space_and_interleaved_calls_with_usage(self):
        body = (call("read", '{"path":') + call("list", "{}", 1, "two") +
                call("", '"a"}', 0, "") + frame({}, "tool_calls") +
                'data: {"choices":[],"usage":{"total_tokens":9}}\n\n')
        events = await self.run_stream(body.replace("data: ", "data:"))
        self.assertEqual(len(self.requests), 1)
        self.assertEqual([json.loads(c["function"]["arguments"]) for c in events[-1]["tool_calls"]],
                         [{"path":"a"}, {}])


if __name__ == "__main__":
    unittest.main()
