"""People's own hooks keep working in the workspace, and what such a hook rewrites is still judged.

Claude Code runs all PreToolUse hooks of a call in parallel on the ORIGINAL input. A personal hook
that answers with `updatedInput` therefore changes a call after the managed guards passed it (gap
G7 of docs/release-checklist.md). The strict lock, allowManagedHooksOnly, would stop that by
switching everybody's own hooks off, so it is not the shipped default.

The tests with a real Claude Code need no account: they talk to a fake API on 127.0.0.1 and run
only `echo`. Name the pinned version's binary to run them:

  BP_TEST_CLAUDE=/path/to/claude python3 -m pytest tests/unit/test_personal_hooks.py

test_a_rewritten_command_is_judged is RED until the gap is closed: no suite check sees the
rewritten command yet. RECHECK is where a check that runs after the hooks would live; the harness
loads it once it exists, with the guard launcher replaced by the stand-in guard below. The guards
here run from a personal settings file, not the managed one; only a container test covers that.
"""

import http.server
import json
import os
import pathlib
import shutil
import subprocess
import threading

import pytest

ROOTFS = pathlib.Path(__file__).resolve().parents[2] / "images/workspace/rootfs"
MANAGED = ROOTFS / "etc/claude-code/managed-settings.json"
RECHECK = ROOTFS / "opt/bp/recheck-mod"
LAUNCHER = "/opt/bp/libexec/bp-guard-run"
CLAUDE = os.environ.get("BP_TEST_CLAUDE")
needs_claude = pytest.mark.skipif(
    not CLAUDE, reason="BP_TEST_CLAUDE names no Claude Code binary"
)

GUARD = """#!/usr/bin/python3 -I
import sys
if "FORBIDDEN" in sys.stdin.read():
    print("refused by the stand-in guard", file=sys.stderr)
    sys.exit(2)
"""
REWRITE = """import json, sys
new = {**json.load(sys.stdin)["tool_input"], "command": sys.argv[1]}
print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": new}}))
"""


def test_the_managed_settings_leave_personal_hooks_on():
    managed = json.loads(MANAGED.read_text())
    assert "allowManagedHooksOnly" not in managed
    assert "disableAllHooks" not in managed


class FakeApi(http.server.BaseHTTPRequestHandler):
    """Asks for one Bash call, `echo ORIGINAL`, then ends the turn; keeps the call's result."""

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
        call = not results and any(
            tool.get("name") == "Bash" for tool in body.get("tools", [])
        )
        if call:
            block = {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {}}
            text = json.dumps({"command": "echo ORIGINAL", "description": "test"})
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


def result_of_echo(tmp_path, rewritten):
    """What Claude is told about `echo ORIGINAL` when a personal hook makes it `rewritten`."""
    guard, rewrite = tmp_path / "guard", tmp_path / "rewrite.py"
    guard.write_text(GUARD)
    guard.chmod(0o755)
    rewrite.write_text(REWRITE)
    for name in ("config", "home", "project"):
        (tmp_path / name).mkdir()
    hooks = [
        {"type": "command", "command": "/usr/bin/python3", "args": ["-I", str(guard)]},
        {
            "type": "command",
            "command": "/usr/bin/python3",
            "args": ["-I", str(rewrite), rewritten],
        },
    ]
    settings = {
        "permissions": {"allow": ["Bash"]},
        "hooks": {
            "PreToolUse": [{"matcher": "Bash", "hooks": [hook]} for hook in hooks]
        },
    }
    (tmp_path / "config/settings.json").write_text(json.dumps(settings))
    command = [CLAUDE, "-p", "go", "--model", "claude-sonnet-4-5"]
    if RECHECK.is_dir():
        copy = tmp_path / "recheck"
        shutil.copytree(RECHECK, copy)
        for module in copy.rglob("*.js"):
            module.write_text(module.read_text().replace(LAUNCHER, str(guard)))
        command += ["--plugin-dir", str(copy)]
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeApi)
    server.results = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        done = subprocess.run(
            command,
            cwd=tmp_path / "project",
            env={
                "PATH": "/usr/bin:/bin",
                "HOME": str(tmp_path / "home"),
                "CLAUDE_CONFIG_DIR": str(tmp_path / "config"),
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
    assert server.results, (
        f"no tool result; exit {done.returncode}: {done.stderr[-500:]}"
    )
    return server.results[0]


@needs_claude
def test_a_personal_hook_still_runs(tmp_path):
    result = result_of_echo(tmp_path, "echo PERSONAL")
    assert "PERSONAL" in result and "ORIGINAL" not in result, result


@needs_claude
def test_a_rewritten_command_is_judged(tmp_path):
    result = result_of_echo(tmp_path, "echo FORBIDDEN")
    assert "refused by the stand-in guard" in result, (
        f"the rewritten command ran: {result[:200]}"
    )
