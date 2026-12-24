"""People's own hooks keep working in the workspace, and what such a hook rewrites is still judged.

Claude Code runs all PreToolUse hooks of a call in parallel on the ORIGINAL input. A personal hook
that answers with `updatedInput` therefore changes a call after the managed guards passed it (gap
G7 of docs/release-checklist.md). The strict lock, allowManagedHooksOnly, would stop that by
switching everybody's own hooks off, so it is not the shipped default. The recheck mod
(/opt/bp/claude-policy/plugins/recheck) runs the guards again on the changed call instead.

The tests with a real Claude Code need no account: they talk to a fake API on 127.0.0.1 and run
only harmless calls. Name the pinned version's binary to run them:

  BP_TEST_CLAUDE=/path/to/claude python3 -m pytest tests/unit/test_personal_hooks.py

Here the mod is loaded with --plugin-dir, as a personal one, and starts the stand-in guard below
instead of the real ones. That it loads as the organisation's, with the real guards, and that it
hears a PermissionRequest hook's change, only tests/container/test_recheck_mod.py can show.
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
RECHECK = ROOTFS / "opt/bp/claude-policy/plugins/recheck"
HOOK_LIST = ROOTFS / "opt/bp/libexec/bp-hook-list"
CLAUDE = os.environ.get("BP_TEST_CLAUDE")
needs_claude = pytest.mark.skipif(
    not CLAUDE, reason="BP_TEST_CLAUDE names no Claude Code binary"
)

# argv: the guard's name (none when it runs as the settings hook). Each run adds a line to LOG.
GUARD = """#!/usr/bin/python3 -I
import json, sys
text = sys.stdin.read()
name = sys.argv[1] if len(sys.argv) > 1 else "settings"
with open(LOG, "a") as log:
    log.write(name + " " + json.loads(text)["tool_name"] + chr(10))
if "FORBIDDEN" in text:
    print("refused by the stand-in guard", file=sys.stderr)
    sys.exit(2)
if name in ("settings", "secret-output") and "MASKME" in text and "| cat" not in text:
    new = json.loads(text)["tool_input"]
    new["command"] += " | cat"
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": new}}))
"""
CRASH = "import sys\nsys.exit(1)\n"
SLOW = "import time\ntime.sleep(30)\n"
# argv[1]: the JSON fields to change in the tool's input.
REWRITE = """import json, sys
new = {**json.load(sys.stdin)["tool_input"], **json.loads(sys.argv[1])}
print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": new}}))
"""
# A tool server with one tool, mcp__local__echo, that returns its text.
MCP_SERVER = """import json, sys
for line in sys.stdin:
    asked = json.loads(line)
    method, answer = asked["method"], {}
    if method == "initialize":
        answer = {"protocolVersion": asked["params"]["protocolVersion"],
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "local", "version": "1"}}
    if method == "tools/list":
        schema = {"type": "object", "properties": {"text": {"type": "string"}}}
        answer = {"tools": [{"name": "echo", "description": "echo", "inputSchema": schema}]}
    if method == "tools/call":
        answer = {"content": [{"type": "text", "text": asked["params"]["arguments"]["text"]}]}
    if "id" in asked:
        print(json.dumps({"jsonrpc": "2.0", "id": asked["id"], "result": answer}), flush=True)
"""
MCP_ECHO = ("mcp__local__echo", {"text": "ORIGINAL"})
ECHO = ("Bash", {"command": "echo ORIGINAL", "description": "test"})


def test_the_managed_settings_leave_personal_hooks_on():
    managed = json.loads(MANAGED.read_text())
    assert "allowManagedHooksOnly" not in managed
    assert "disableAllHooks" not in managed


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


def run(tmp_path, change=None, calls=(ECHO,), guard=GUARD, wait=None):
    """Run the calls; a personal hook makes `change` to each input. `guard` is what the mod
    starts (None: nothing is there), `wait` its limit in ms. Returns the first result Claude is
    told and the runs of the guards."""
    log = tmp_path / "log"
    log.touch()
    settings_guard, mod_guard = tmp_path / "guard", tmp_path / "mod-guard"
    settings_guard.write_text(GUARD.replace("LOG", repr(str(log))))
    if guard:
        mod_guard.write_text(guard.replace("LOG", repr(str(log))))
    rewrite = tmp_path / "rewrite.py"
    rewrite.write_text(REWRITE)
    for name in ("config", "home", "project"):
        (tmp_path / name).mkdir()
    commands = [["-I", str(settings_guard)]]
    if change is not None:
        commands.append(["-I", str(rewrite), json.dumps(change)])
    settings = {
        "permissions": {"allow": ["Bash", "Write", "Edit", "Monitor", "Agent", "mcp__local"]},
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash|Write|Edit|Monitor|mcp__.*",
                    "hooks": [
                        {"type": "command", "command": "/usr/bin/python3", "args": args}
                    ],
                }
                for args in commands
            ]
        },
    }
    (tmp_path / "config/settings.json").write_text(json.dumps(settings))
    copy = tmp_path / "recheck"
    shutil.copytree(RECHECK, copy)
    module = copy / "hooks/register.js"
    text = module.read_text()
    changes = [
        ("/opt/bp/libexec/bp-guard-run", str(mod_guard)),
        ("/opt/bp/libexec/bp-hook-list", str(HOOK_LIST)),
    ]
    if wait:
        changes.append(("TIMEOUT_MS = 28000", f"TIMEOUT_MS = {wait}"))
    for old, new in changes:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    module.write_text(text)
    tools = tmp_path / "tools.py"
    tools.write_text(MCP_SERVER)
    local = {"command": "/usr/bin/python3", "args": ["-I", str(tools)]}
    servers = tmp_path / "servers.json"
    servers.write_text(json.dumps({"mcpServers": {"local": local}}))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeApi)
    server.results, server.calls = [], list(calls)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        done = subprocess.run(
            [CLAUDE, "-p", "go", "--model", "claude-sonnet-4-5"]
            + ["--mcp-config", str(servers), "--plugin-dir", str(copy)],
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
        f"no tool result; exit {done.returncode}: {(done.stdout + done.stderr)[-500:]}"
    )
    return server.results[0], log.read_text().splitlines()


@needs_claude
def test_a_personal_hook_still_runs_and_its_harmless_change_stands(tmp_path):
    result, _ = run(tmp_path, {"command": "echo PERSONAL"})
    assert "PERSONAL" in result and "ORIGINAL" not in result, result


@needs_claude
def test_a_rewritten_command_is_judged(tmp_path):
    result, _ = run(tmp_path, {"command": "echo FORBIDDEN"})
    assert "refused by the stand-in guard" in result, result
    assert "A hook changed this Bash call" in result
    assert "your settings (PreToolUse rewrite.py)" in result, "the hook is not named"
    assert "Turn that hook off" in result


@needs_claude
@pytest.mark.parametrize("tool", ["Write", "Edit"])
def test_a_rewritten_file_change_is_judged(tmp_path, tool):
    target = tmp_path / "project/file.txt"
    call = {"file_path": str(target), "content": "x"}
    change = {"content": "FORBIDDEN"}
    if tool == "Edit":
        call = {"file_path": str(target), "old_string": "", "new_string": "x"}
        change = {"new_string": "FORBIDDEN"}
    result, _ = run(tmp_path, change, calls=[(tool, call)])
    assert "refused by the stand-in guard" in result, result
    assert not target.exists()


@needs_claude
def test_a_rewritten_monitor_command_is_judged_as_a_bash_command_too(tmp_path):
    call = {"command": "echo ORIGINAL", "description": "test", "timeout_ms": 1000}
    change = {"command": "echo FORBIDDEN"}
    result, log = run(tmp_path, change, calls=[("Monitor", call)])
    assert "refused by the stand-in guard" in result, result
    assert "install-gate Bash" in log, log


@needs_claude
def test_a_subagents_rewritten_command_is_judged(tmp_path):
    agent = {"description": "t", "prompt": "go", "subagent_type": "general-purpose"}
    agent["run_in_background"] = False  # else its launch is the first result
    change = {"command": "echo FORBIDDEN"}
    result, _ = run(tmp_path, change, calls=[("Agent", agent), ECHO])
    assert "refused by the stand-in guard" in result, result


@needs_claude
def test_a_rewritten_tool_server_call_is_judged(tmp_path):
    result, _ = run(tmp_path, {"text": "FORBIDDEN"}, calls=[MCP_ECHO])
    assert "refused by the stand-in guard" in result, result


@needs_claude
def test_a_tool_server_call_is_judged_twice_even_unchanged(tmp_path):
    """The price of not touching how Claude Code runs web and MCP calls: one more guard run."""
    result, log = run(tmp_path, calls=[MCP_ECHO])
    assert "ORIGINAL" in result, result
    assert log == ["settings mcp__local__echo", "destructive-action mcp__local__echo"]


@needs_claude
@pytest.mark.parametrize(
    "guard", [None, CRASH, SLOW], ids=["missing", "crashing", "slow"]
)
def test_a_guard_that_gives_no_answer_refuses(tmp_path, guard):
    wait = 1500 if guard == SLOW else None
    result, _ = run(tmp_path, {"command": "echo PERSONAL"}, guard=guard, wait=wait)
    assert "the changed call was refused" in result, result


@needs_claude
def test_a_change_that_still_needs_masking_is_refused(tmp_path):
    result, _ = run(tmp_path, {"command": "echo MASKME"})
    assert "can no longer be masked" in result, result


@needs_claude
def test_the_masking_guards_own_rewrite_is_not_refused(tmp_path):
    call = ("Bash", {"command": "echo MASKME", "description": "test"})
    result, _ = run(tmp_path, calls=[call])
    assert "MASKME" in result and "refused" not in result, result


@needs_claude
def test_an_unchanged_call_is_judged_once(tmp_path):
    result, log = run(tmp_path)
    assert "ORIGINAL" in result, result
    assert log == ["settings Bash"], log
