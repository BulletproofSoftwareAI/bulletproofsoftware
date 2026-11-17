"""ollama_stub.py: a stand-in for Ollama's model list, for the container tests.

    python3 -I ollama_stub.py PORT [MODEL ...]

Answers GET /api/tags with {"models": [{"name": MODEL}, ...]} for the plain names on its
command line, and 404 for every other path or method. Standard library only, so it runs in
the locally built init image.

No test runs it yet. Task 3.3 wires it (Milestone 3 spec, section 4): slice S3's container
test test_ollama_check_reaches_the_stub_through_edge, through a compose.ollama-stub.yaml
override that puts it on the edge network, and then slice S5's harness
(Stack.complete_setup), which drives the setup form against it.
"""

from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def handler(names: list[str]) -> type[BaseHTTPRequestHandler]:
    listing = json.dumps({"models": [{"name": name} for name in names]}).encode()

    class Stub(BaseHTTPRequestHandler):
        def answer(self, status: int, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/api/tags":
                self.answer(200, listing)
            else:
                self.answer(404, b"{}")

        def refuse(self) -> None:
            self.answer(404, b"{}")

        do_POST = do_PUT = do_DELETE = do_PATCH = refuse

        def log_message(self, *args) -> None:
            """Quiet: the test reads the answer, not a log."""

    return Stub


def main(argv: list[str]) -> int:
    if len(argv) < 2 or not argv[1].isdigit():
        print("usage: ollama_stub.py PORT [MODEL ...]", file=sys.stderr)
        return 2
    ThreadingHTTPServer(("0.0.0.0", int(argv[1])), handler(argv[2:])).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
