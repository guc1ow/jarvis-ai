"""The adapters against a fake server that answers in each vendor's wire format."""

import asyncio
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from jarvis.providers.anthropic import AnthropicProvider
from jarvis.providers.base import Done, Message, ProviderError, Request, TextDelta, Usage
from jarvis.providers.openai_compatible import OpenAICompatibleProvider

ASK = Request("m1", "system", [Message("user", "hej")], 100)

CLAUDE = [
    {
        "type": "message_start",
        "message": {
            "id": "x",
            "type": "message",
            "role": "assistant",
            "model": "m1",
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {
                "input_tokens": 5,
                "cache_read_input_tokens": 7,
                "cache_creation_input_tokens": 3,
                "output_tokens": 1,
            },
        },
    },
    {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Cze"}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "ść"}},
    {"type": "content_block_stop", "index": 0},
    {"type": "message_delta", "delta": {"stop_reason": "max_tokens"}, "usage": {"output_tokens": 9}},
    {"type": "message_stop"},
]


def _chunk(choices, usage=None):
    return {
        "id": "x",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "m1",
        "choices": choices,
        "usage": usage,
    }


GPT = [
    _chunk([{"index": 0, "delta": {"role": "assistant", "content": "Cze"}, "finish_reason": None}]),
    _chunk([{"index": 0, "delta": {"content": "ść"}, "finish_reason": "stop"}]),
    _chunk(
        [],
        {
            "prompt_tokens": 10,
            "completion_tokens": 4,
            "total_tokens": 14,
            "prompt_tokens_details": {"cached_tokens": 6},
        },
    ),
]


@pytest.fixture
def server():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self._reply("application/json", json.dumps({"object": "list", "data": self.server.models}).encode())

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            self.server.seen.append((self.path, body))
            if self.server.status != 200:
                self._reply("application/json", b'{"error": {"message": "no", "type": "x"}}')
            elif self.path.endswith("/messages"):
                text = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in CLAUDE)
                self._reply("text/event-stream", text.encode())
            else:
                text = "".join(f"data: {json.dumps(e)}\n\n" for e in GPT) + "data: [DONE]\n\n"
                self._reply("text/event-stream", text.encode())

        def _reply(self, kind, body):
            self.send_response(self.server.status)
            self.send_header("content-type", kind)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    s = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    s.status, s.seen, s.url = 200, [], f"http://127.0.0.1:{s.server_port}"
    s.models = [
        {"id": i, "object": "model", "created": 1, "owned_by": "x"} for i in ("text-embedding-nomic", "qwen-local")
    ]
    Thread(target=s.serve_forever, daemon=True).start()
    yield s
    s.shutdown()


def collect(provider, request=ASK):
    async def _run():
        return [e async for e in provider.stream(request)]

    return asyncio.run(_run())


def test_anthropic(server):
    events = collect(AnthropicProvider("k", base_url=server.url))
    assert events == [TextDelta("Cze"), TextDelta("ść"), Done(Usage(5, 7, 3, 9), "truncated")]
    body = server.seen[0][1]
    assert body["system"] == "system" and body["max_tokens"] == 100
    # Current Claude models reject both of these.
    assert "temperature" not in body and "budget_tokens" not in str(body)


def test_openai(server):
    events = collect(OpenAICompatibleProvider("openai", "k", server.url))
    assert events == [TextDelta("Cze"), TextDelta("ść"), Done(Usage(4, 6, 0, 4), "ok")]
    body = server.seen[0][1]
    assert body["store"] is False and body["max_completion_tokens"] == 100


def test_local_uses_the_first_chat_model(server):
    collect(OpenAICompatibleProvider("local", "k", server.url))
    body = server.seen[0][1]
    assert body["model"] == "qwen-local" and "store" not in body
    assert body["reasoning_effort"] == "none"


def test_local_without_a_loaded_model(server):
    server.models = []
    with pytest.raises(ProviderError, match="unavailable"):
        collect(OpenAICompatibleProvider("local", "k", server.url))


@pytest.mark.parametrize(
    ("status", "code"), [(429, "rate_limited"), (401, "auth"), (529, "unavailable"), (400, "bad_request")]
)
def test_errors_are_mapped_and_hide_the_key(server, status, code):
    server.status = status
    for p in (
        AnthropicProvider("sk-secret", base_url=server.url),
        OpenAICompatibleProvider("openai", "sk-secret", server.url),
    ):
        with pytest.raises(ProviderError) as e:
            collect(p)
        assert e.value.code == code and "sk-secret" not in str(e.value)


def test_server_that_is_off():
    with pytest.raises(ProviderError, match="unavailable"):
        collect(OpenAICompatibleProvider("local", "k", "http://127.0.0.1:9"))
