"""F3: memory from the terminal's Claude Code, through memory-mcp's gateway only.

memory-mcp (-node-services, uid 7501, group 7016) runs /opt/bp/libexec/memory-mcp-serve on
127.0.0.1:5682 behind its gateway's relay :8180, which lets in workspace and bphome only. A
connection that opens with "bp-memory-mcp/1 <memory-mcp token>\\n" gets memory's own MCP server
on stdio; anything else gets one fixed 401 and is closed. In the terminal's container,
/opt/bp/libexec/bp-memory-mcp is that connection's other end: the one command the managed
settings allow, registered at user scope as "bulletproof-memory" by bp-claude-mcp when the
terminal starts, reading bp's copy of the token from /secrets/workspace.

The checks every service container gets (Revision 8, step B, call 10 f) are here for
memory-mcp, with the session that is its function:
- the health check passes; `id -u` is the table's uid; `ls /secrets` shows only its own
  directory, which holds no governance key;
- as bp in the terminal's container, through bp-memory-mcp (stdio, as Claude Code starts it):
  initialize, the tool list, memory_store, then in a NEW session memory_recall finds it;
- the trust boundary: the terminal reaches memory's server only through memory-mcp's gateway
  (not memory's own bridge, not the loopback port, not with a wrong token), and a container
  the gateway does not name (front, also on agent) gets nothing;
- live (the real Claude Code, downloaded by claude-install; no sign-in): after the terminal
  starts with it, `claude mcp list` as bp shows bulletproof-memory connected.

Values are read only into this process's memory and never printed.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
import uuid

import pytest

from compose_harness import REPO_ROOT
from test_memory import OLLAMA_STUB, stub_requests, wait_for

pytestmark = pytest.mark.container

SECRET = "/opt/bp/lib/secret"
SERVICE = "memory-mcp"
UID, GID = "7501", "7016"
BP = "7400"
PAST_SESSION = "6f0c2b1e-4a57-4d0e-9a53-0d8a4f5b7c21"
PAST_PROJECT = "/work/aviary"
CLIENT = "/opt/bp/libexec/bp-memory-mcp"
OK = ("memory-mcp: ok: the token is enforced; memory's MCP server starts per session with the "
      "store credentials only")

# An MCP client over the stdio of bp-memory-mcp, started as Claude Code starts a stdio server
# (an environment of constants only). argv[1]: a JSON list of [tool, arguments] calls, where
# ["__quiet__", {"s": N}] sends nothing for N seconds. Prints one JSON line: the tool names and
# each call's result. Each answer may take up to 240 s.
MCP_AS_CLAUDE = r"""
import json, os, selectors, subprocess, sys, threading, time
calls = json.loads(sys.argv[1])
proc = subprocess.Popen(["/opt/bp/libexec/bp-memory-mcp"], stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        env={"PATH": "/usr/bin:/bin", "HOME": "/home/bp"}, cwd="/work")
errors = []
threading.Thread(target=lambda: errors.extend(proc.stderr), daemon=True).start()
sel = selectors.DefaultSelector()
sel.register(proc.stdout, selectors.EVENT_READ)
pending = b""
def send(msg):
    proc.stdin.write((json.dumps(msg) + "\n").encode())
    proc.stdin.flush()
def reply(msg_id, deadline):
    global pending
    while time.monotonic() < deadline:
        while b"\n" in pending:
            line, pending = pending.split(b"\n", 1)
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("id") == msg_id:
                return msg
        if sel.select(timeout=1):
            chunk = os.read(proc.stdout.fileno(), 65536)
            if not chunk:
                break
            pending += chunk
    tail = b"".join(errors[-20:]).decode("utf-8", "replace")
    sys.exit(f"no answer to request {msg_id} through bp-memory-mcp; its stderr ends: {tail}")
deadline = time.monotonic() + 240
send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
      "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                 "clientInfo": {"name": "bp-memory-mcp-test", "version": "1"}}})
init = reply(1, deadline)
send({"jsonrpc": "2.0", "method": "notifications/initialized"})
send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
tools = [t["name"] for t in reply(2, deadline)["result"]["tools"]]
results = []
for i, (name, args) in enumerate(calls, start=3):
    if name == "__quiet__":
        time.sleep(args["s"])
        results.append({"quiet": args["s"]})
        continue
    send({"jsonrpc": "2.0", "id": i, "method": "tools/call",
          "params": {"name": name, "arguments": args}})
    results.append(reply(i, time.monotonic() + 240))
proc.stdin.close()
code = proc.wait(timeout=30)
print(json.dumps({"server": init["result"].get("serverInfo"), "tools": tools,
                  "results": results, "exit": code}))
"""

# From a container: a raw TCP exchange; prints what came back (or the error), as JSON.
RAW = r"""
import json, socket, sys
host, port, send = sys.argv[1], int(sys.argv[2]), sys.argv[3].encode()
out = {}
try:
    s = socket.create_connection((host, port), timeout=5)
    s.sendall(send)
    s.settimeout(5)
    got = b""
    while True:
        chunk = s.recv(4096)
        if not chunk:
            break
        got += chunk
    out["reply"] = got.decode("latin-1")
except OSError as exc:
    out["error"] = exc.__class__.__name__
print(json.dumps(out))
"""


def raw(stack, container: str, host: str, port: int, send: str, user: str | None = None) -> dict:
    proc = stack.exec(container, ["python3", "-I", "-c", RAW, host, str(port), send], user=user)
    assert proc.returncode == 0, proc.stderr[-1000:]
    return json.loads(proc.stdout)


def inspect(stack, service: str, fmt: str) -> str:
    cid = stack.compose("ps", "-aq", service, check=True).stdout.strip()
    proc = subprocess.run(["docker", "inspect", "-f", fmt, cid], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def secret(stack, service: str, name: str) -> str:
    proc = stack.run("init", [service, name], entrypoint=SECRET)
    assert proc.returncode == 0, f"secret {service} {name} failed (stderr withheld)"
    return proc.stdout.strip()


def past_session(folder):
    """A folder of Claude Code session files with one session of yesterday, readable by uid 7501."""
    at = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - 86400))
    file = folder / "-work-aviary" / f"{PAST_SESSION}.jsonl"
    file.parent.mkdir(parents=True)
    file.write_text(json.dumps({
        "type": "user", "sessionId": PAST_SESSION, "timestamp": at, "cwd": PAST_PROJECT,
        "message": {"role": "user", "content": "The zebrafinch sings at dawn."}}) + "\n")
    for path, mode in ((folder, 0o755), (file.parent, 0o755), (file, 0o644)):
        path.chmod(mode)
    return folder


@pytest.fixture
def ollama_stack(stack_factory, request, tmp_path):
    """A stack whose Ollama relay points at the stub Ollama on edge (test_memory's), so
    memory can embed: memory_store and memory_recall need an embedding. A test that gives a
    parameter gets BP_MEMORY_ACCESS with that value (None: unset) and compose.sessions.yaml, with
    one past session in the folder."""
    if hasattr(request, "param"):
        stack = stack_factory(start=False, extra_files=[REPO_ROOT / "compose.sessions.yaml"])
        stack.env["BP_SESSIONS_DIR"] = str(past_session(tmp_path / "sessions"))
        if request.param:
            stack.env["BP_MEMORY_ACCESS"] = request.param
    else:
        stack = stack_factory(start=False)
    stub = f"{stack.project}-ollama-stub"
    stack.env["BP_OLLAMA_URL"] = f"http://{stub}:11434"
    stack.up()
    run = subprocess.run(["docker", "run", "-d", "--rm", "--pull", "never", "--name", stub,
                          "--network", f"{stack.project}_edge", "--read-only",
                          "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
                          "--user", "7000:7000", "--entrypoint", "python3",
                          stack.env["BP_INIT_IMAGE"], "-I", "-u", "-c", OLLAMA_STUB],
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr[-1000:]
    stack.stub = stub
    try:
        stack.wait_healthy()
        yield stack
    finally:
        subprocess.run(["docker", "rm", "-f", stub], capture_output=True, timeout=60)


def mcp_as_bp(stack, calls: list, timeout_s: int = 300) -> dict:
    proc = stack.exec("workspace", ["python3", "-I", "-c", MCP_AS_CLAUDE, json.dumps(calls)],
                      user=BP, timeout_s=timeout_s)
    assert proc.returncode == 0, proc.stdout[-1000:] + proc.stderr[-2000:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


def tool_text(result: dict) -> str:
    assert "error" not in result and not result["result"].get("isError"), result
    return result["result"]["content"][0]["text"]


def test_memory_mcp_runs_as_its_own_user_with_its_own_secrets(stack):
    stack.wait_healthy()
    assert stack.exec(SERVICE, ["id", "-u"]).stdout.strip() == UID
    assert GID in stack.exec(SERVICE, ["id", "-G"]).stdout.split()
    assert stack.exec(SERVICE, ["ls", "/secrets"]).stdout.split() == [SERVICE]
    held = stack.exec(SERVICE, ["ls", f"/secrets/{SERVICE}"]).stdout.split()
    assert sorted(held) == ["memory-audit-key", "memory-pg-password", "qdrant-api-key",
                            "token"], held
    status = inspect(stack, SERVICE, "{{.State.Health.Status}}")
    assert status == "healthy", status
    proc = stack.exec(SERVICE, ["/opt/bp/services/memory-mcp/data/check"])
    assert (proc.returncode, proc.stdout.strip()) == (0, OK), proc.stdout + proc.stderr
    # The terminal holds copies of tokens, and no memory credential.
    proc = stack.exec("workspace", ["ls", "/secrets/workspace"], user=BP)
    assert sorted(proc.stdout.split()) == ["agent-economics-ingest-token", "canary-token",
                                           "memory-mcp-token"], proc.stdout


def test_memory_store_and_recall_from_the_terminal_through_memory_mcp(ollama_stack):
    """As bp in the terminal's container, through bp-memory-mcp started as Claude Code starts
    a stdio server: the server is memory's, its tools include memory_store and memory_recall;
    a memory stored in one session is recalled in a NEW session (a new process, a new
    connection, a new memory server). Each session shows in memory-mcp's log; no value does."""
    stack = ollama_stack
    marker = uuid.uuid4().hex
    content = f"The terminal stored this fact through memory-mcp with marker {marker}."
    first = mcp_as_bp(stack, [["memory_store", {
        "content": content, "type": "fact", "project": "bp-memory-mcp",
        "tags": ["bp-memory-mcp"], "sensitivity": "internal"}],
        # Refused by memory-mcp's relay (security review of PR #132), never reaching memory:
        ["memory_organize", {"operation": "prune", "criteria": {"superseded": False},
                             "dry_run": False}]])
    assert sorted(first["tools"]) == ["memory_forget", "memory_recall", "memory_store"],         first["tools"]
    assert first["exit"] == 0, first
    assert first["results"][1]["error"]["code"] == -32602, first["results"][1]
    stored = json.loads(tool_text(first["results"][0]))
    assert stored["success"] is True and stored["project"] == "bp-memory-mcp", stored

    second = mcp_as_bp(stack, [["memory_recall", {
        "query": f"terminal stored fact marker {marker}", "project": "bp-memory-mcp",
        "limit": 5}]])
    recalled = tool_text(second["results"][0])
    assert marker in recalled and stored["id"] in recalled, recalled[:2000]

    log = stack.logs(SERVICE)
    assert log.count("memory-mcp-serve: session started") >= 2, log[-2000:]
    for name in ("token", "memory-pg-password", "qdrant-api-key", "memory-audit-key"):
        assert secret(stack, SERVICE, name) not in log, f"memory-mcp's {name} is in its log"
    assert len([r for r in stub_requests(stack.stub)
                if (r["method"], r["path"]) == ("POST", "/api/embeddings")]) >= 2


@pytest.mark.parametrize("ollama_stack, mode, home", [(None, "agent", "no-project"),
                                                      ("admin", "admin", "global")],
                         indirect=["ollama_stack"], ids=["default", "admin"])
def test_what_the_terminal_may_do_with_memories(ollama_stack, mode, home):
    """BP_MEMORY_ACCESS at the real memory. Unset is `agent`: the terminal stores and recalls,
    also without a project (in `no-project`), and memory refuses a delete and a store into
    `global`, naming the suite's setting; the memory is still there. `admin`: both work, and a
    memory without a project goes into `global`. Past sessions (compose.sessions.yaml) are found
    in a named project with both, and in all projects at once with `admin` only. memory itself never says that its setting is
    missing: the launchers always give it one."""
    stack = ollama_stack
    assert f"memory-mcp-serve: memory access: {mode} " in stack.logs(SERVICE)
    marker = uuid.uuid4().hex
    fact = {"content": f"A fact without a project, with marker {marker}.", "type": "fact",
            "sensitivity": "internal"}
    other = {"content": f"The office opens at nine, says {uuid.uuid4().hex}.", "type": "fact",
             "sensitivity": "internal", "project": "global"}
    first = mcp_as_bp(stack, [["memory_store", fact], ["memory_store", other]])
    stored = json.loads(tool_text(first["results"][0]))
    assert stored["success"] is True and stored["project"] == home, stored
    delete = ["memory_forget", {"mode": "delete", "memory_ids": [stored["id"]], "confirm": True}]
    recall = ["memory_recall", {"query": f"fact without a project marker {marker}", "limit": 5}]
    second = mcp_as_bp(stack, [recall, delete])
    assert stored["id"] in tool_text(second["results"][0]), second["results"][0]
    after = tool_text(mcp_as_bp(stack, [recall])["results"][0])
    if mode == "agent":
        for answer in (first["results"][1], second["results"][1]):
            text = json.dumps(answer)
            assert "AccessDenied" in text and "BP_MEMORY_ACCESS=admin" in text, text
        assert stored["id"] in after, after[:2000]
    else:
        assert json.loads(tool_text(first["results"][1]))["project"] == "global"
        tool_text(second["results"][1])
        assert stored["id"] not in after, after[:2000]
    words = {"query": "zebrafinch"}
    found = mcp_as_bp(stack, [["sessions_search", {**words, "project": PAST_PROJECT}],
                              ["sessions_list", {"project": PAST_PROJECT}],
                              ["sessions_search", {**words, "include_all_projects": True}],
                              ["sessions_list", {"include_all_projects": True}]])["results"]
    assert "zebrafinch" in tool_text(found[0]), found[0]
    assert PAST_PROJECT in tool_text(found[1]), found[1]
    for answer, tool in ((found[2], "sessions_search"), (found[3], "sessions_list")):
        if mode == "admin":
            assert PAST_PROJECT in tool_text(answer), answer
        else:
            said = json.loads(answer["result"]["content"][0]["text"])["error"]
            assert answer["result"]["isError"] is True and "BP_MEMORY_ACCESS=admin" in said, said
            assert said.startswith('AccessDenied: principal "local" has no "all_projects" grant '
                                   f"({tool})"), said
    for service in (SERVICE, "memory"):
        assert "BPM_ACCESS_DEFAULT is not set" not in stack.logs(service), service


def test_a_quiet_session_outlives_the_gateway_idle_limit(ollama_stack):
    """stack-gateway ends a relayed connection after IDLE_TIMEOUT_S (300 s) with nothing on
    it, and a Claude Code session can sit quiet longer between prompts. bp-memory-mcp and
    memory-mcp-serve each send an empty line after 60 s of quiet and drop the other's
    (security review of PR #132): a call after 330 s of quiet in the same session is
    answered, by the same memory server (one session in memory-mcp's log)."""
    stack = ollama_stack
    before = stack.logs(SERVICE).count("memory-mcp-serve: session started")
    out = mcp_as_bp(stack, [["__quiet__", {"s": 330}],
                            ["memory_recall", {"query": "anything", "limit": 1}]],
                    timeout_s=900)
    assert out["exit"] == 0, out
    tool_text(out["results"][1])
    assert stack.logs(SERVICE).count("memory-mcp-serve: session started") == before + 1


def test_the_terminal_reaches_memory_only_through_memory_mcp_s_gateway(stack):
    """From the terminal's container as bp: memory's own bridge and the other memory
    containers are not on its network (their names do not resolve), memory-mcp's loopback port
    is not reachable, and memory-mcp's relay answers a wrong token, or none, with the one
    refusal. front, also on agent but not in memory-mcp's allow-list, gets no answer at all."""
    stack.wait_healthy()
    for host, port in (("memory", 8180), ("memory-dashboard", 8180), ("memory", 5681),
                       ("memory-mcp", 5682)):
        got = raw(stack, "workspace", host, port, "GET / HTTP/1.0\r\n\r\n", user=BP)
        assert "reply" not in got or got["reply"] == "", (host, port, got)
    for send in ("bp-memory-mcp/1 " + "g" * 43 + "\n", "GET / HTTP/1.0\r\n\r\n"):
        got = raw(stack, "workspace", "memory-mcp", 8180, send, user=BP)
        assert got.get("reply", "").startswith("HTTP/1.0 401 "), got
        assert got["reply"].endswith("bp-memory-mcp: refused\n"), got
    got = raw(stack, "front", "memory-mcp", 8180, "GET / HTTP/1.0\r\n\r\n")
    assert got.get("reply", "") == "", got
    assert "refused a connection" in stack.logs(SERVICE)


# --- live: the real Claude Code, no sign-in ---------------------------------------------------


@pytest.mark.live
def test_mcp_servers_listed(ollama_stack):
    """Plan Task 4.3's test_mcp_servers_listed, for release one's memory server: Claude Code is
    installed by the stack's own claude-install (the pinned release, through egress), the
    terminal is started again so its start registers memory's server (bp-claude-mcp), and
    `claude mcp list` as bp, in the terminal's environment, lists bulletproof-memory with the
    image's command, connected. No sign-in is involved: listing and connecting need none."""
    stack = ollama_stack
    run = stack.run("claude-install", [], timeout_s=1800, aliases=True)
    assert run.returncode == 0, run.stdout[-2000:] + run.stderr[-2000:]
    stack.compose("restart", "workspace", check=True, timeout_s=300)

    def registered():
        proc = stack.exec("workspace", ["cat", "/tmp/bp-workspace/mcp"], user=BP)
        return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else None

    state = wait_for(registered, 600, "the terminal's start to run bp-claude-mcp")
    assert state == "ok", state
    proc = stack.exec("workspace", [
        "/usr/bin/env", "-i", "HOME=/home/bp", "CLAUDE_CONFIG_DIR=/data/claude",
        "PATH=/usr/local/bin:/usr/bin:/bin", "LANG=C.UTF-8", "/bin/sh", "-c",
        "cd /work && claude mcp list"], user=BP, timeout_s=300)
    text = proc.stdout + proc.stderr
    assert proc.returncode == 0, text[-2000:]
    line = next((ln for ln in text.splitlines() if ln.startswith("bulletproof-memory:")), None)
    assert line is not None, text[-2000:]
    assert CLIENT in line and re.search(r"\bConnected\b", line), line
    print(f"claude mcp list: {line}")   # the line docs/install.md quotes
    # No other server connects: the managed list allows memory's command alone (a plugin's
    # own server, context-guard's, may be listed, but not connected).
    connected = [ln.split(":", 1)[0] for ln in text.splitlines()
                 if re.search(r"\bConnected\b", ln) and " - " in ln]
    assert connected == ["bulletproof-memory"], text[-2000:]
    time.sleep(1)
    assert "memory-mcp-serve: session started" in stack.logs(SERVICE)
