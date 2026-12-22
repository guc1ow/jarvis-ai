"""A slow fake of LM Studio's API and a fake Perplexity search for tests of the whole stack. Standard library only."""

import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ANSWER = """To jest **testowa** odpowiedź.

1. Pierwszy punkt
2. Drugi punkt

| Model | Cena |
|---|---|
| testowy | 0 |

```python
print("koniec")
```

Fakt z sieci [1], a tu dwa źródła [1, 2] i jedno zmyślone [7].

![obraz](https://example.com/x.png) <script>window.hacked = 1</script>
"""


RESULTS = [
    {
        "title": "Pierwsza strona",
        "url": "https://a.example/1",
        "snippet": "Tekst pierwszej strony.",
        "date": "2026-12-01",
    },
    {"title": "Druga strona", "url": "https://b.example/2", "snippet": "Tekst drugiej strony."},
]


class Handler(BaseHTTPRequestHandler):
    def _start(self, kind: str) -> None:
        self.send_response(200)
        self.send_header("content-type", kind)
        self.end_headers()

    def do_GET(self) -> None:
        self._start("application/json")
        self.wfile.write(json.dumps({"object": "list", "data": [{"id": "fake", "object": "model"}]}).encode())

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["content-length"]))
        if self.path == "/search":
            self._start("application/json")
            self.wfile.write(json.dumps({"id": "x", "results": RESULTS}).encode())
            return
        if b"web search queries" in body:
            words = ["testowe zapytanie"]
        elif b"private knowledge base" in body:
            words = ["Testowa notatka\nTags: test, notatki\n\nFakt z sieci [1]."]
        else:
            words = ANSWER.split(" ")
        self._start("text/event-stream")
        for i, word in enumerate(words):
            self._send({"choices": [{"index": 0, "delta": {"content": (" " if i else "") + word}}]})
            time.sleep(4 / len(words) if len(words) > 1 else 0)
        self._send({"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}})
        self.wfile.write(b"data: [DONE]\n\n")

    def _send(self, chunk: dict) -> None:
        body = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "fake", **chunk}
        self.wfile.write(f"data: {json.dumps(body)}\n\n".encode())
        self.wfile.flush()


ThreadingHTTPServer(("127.0.0.1", 1234), Handler).serve_forever()
