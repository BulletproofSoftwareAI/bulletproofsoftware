"""Runs a real Claude Code against a fake API on 127.0.0.1, so a test needs no account.

test_personal_hooks.py imports it. tests/container/test_recheck_mod.py mounts it in the workspace
image and starts it as a program there: stdin is {"command", "cwd", "env", "calls"}, stdout is
{"results", "printed"}. Standard library only, for the image.
"""

import http.server
import json
import subprocess
import sys
import threading


class FakeApi(http.server.BaseHTTPRequestHandler):
    """Asks for the calls of server.calls, one a request, then ends the turn; keeps the results."""

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        blocks = [
            block
            for message in body.get("messages", [])
            if isinstance(message.get("content"), list)
            for block in message["content"]
        ]
        results = [block for block in blocks if block.get("type") == "tool_result"]
        self.server.results.extend(
            json.dumps(block.get("content")) for block in results
        )
        call = not results and body.get("tools") and self.server.calls
        if call:
            name, given = self.server.calls.pop(0)
            number = f"toolu_{len(self.server.calls)}"
            block = {"type": "tool_use", "id": number, "name": name, "input": {}}
            text = json.dumps(given)
            delta = {"type": "input_json_delta", "partial_json": text}
        else:
            block = {"type": "text", "text": ""}
            delta = {"type": "text_delta", "text": "hello"}
        message = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": body.get("model"),
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }
        stop = {
            "stop_reason": "tool_use" if call else "end_turn",
            "stop_sequence": None,
        }
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        for event in (
            {"type": "message_start", "message": message},
            {"type": "content_block_start", "index": 0, "content_block": block},
            {"type": "content_block_delta", "index": 0, "delta": delta},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": stop, "usage": {"output_tokens": 1}},
            {"type": "message_stop"},
        ):
            self.wfile.write(
                f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()
            )


def run_claude(command, cwd, env, calls):
    """Start `command` (claude and its options) with a prompt; the fake model makes `calls`.
    Returns what Claude is told of each call and what Claude Code printed."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeApi)
    server.results, server.calls = [], list(calls)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        done = subprocess.run(
            [*command, "-p", "go", "--model", "claude-sonnet-4-5"],
            cwd=cwd,
            env={
                **env,
                "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}",
                "ANTHROPIC_API_KEY": "dummy",
                "DISABLE_AUTOUPDATER": "1",
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            },
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )
    finally:
        server.shutdown()
        server.server_close()
    return server.results, done.stdout + done.stderr


if __name__ == "__main__":
    results, printed = run_claude(**json.load(sys.stdin))
    print(json.dumps({"results": results, "printed": printed}))
