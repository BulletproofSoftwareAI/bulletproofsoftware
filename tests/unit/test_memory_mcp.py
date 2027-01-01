"""F3: memory's MCP server for the terminal's Claude Code, offline.

memory v3.1.0 speaks MCP on stdio only. The memory-mcp container (-node-services, uid 7501)
runs /opt/bp/libexec/memory-mcp-serve on 127.0.0.1:5682: for each connection its gateway
relays that opens with "bp-memory-mcp/1 <memory-mcp token>\\n" it starts memory's own server
with the connection as stdin and stdout; anything else gets one fixed 401 and is closed. The
terminal's side is /opt/bp/libexec/bp-memory-mcp (-workspace), the one command the managed
settings allow: it reads bp's copy of the token and pipes stdio to memory-mcp:8180.

Here, without Docker images:
- the launcher's behaviour, run as a process with a stand-in secret reader and a stand-in
  `node` (a JSON-RPC server that lists five tools, answers every request with what it got,
  and reports its own environment and argv and the calls it has seen): refusals, a
  session, the server's environment (the store credentials only as *_FILE, never the
  governance key, no proof engine state), the token never in an argv or environment, the
  relay's tool allow-list (security review of PR #132) and its keepalive;
- the client's behaviour against a stand-in relay: the preface, both directions, the
  refusal, a token file the stack's reader refuses, the keepalive both ways;
- the gateway allow-lists and networks in compose (the trust boundary): memory-mcp lets in
  workspace and bphome only, memory's own governance bridge still lets in bphome alone, and
  the workspace reaches no other memory container;
- the secret tables: who holds which copy.
tests/container/test_workspace_memory_mcp.py runs the same through the real stack.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import socket
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_compose_config import base, config, read_table, services  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
NODE_ROOT = REPO_ROOT / "images" / "node-services" / "rootfs"
SERVE = NODE_ROOT / "opt/bp/libexec/memory-mcp-serve"
CHECK = NODE_ROOT / "opt/bp/services/memory-mcp/data/check"
WS_ROOT = REPO_ROOT / "images" / "workspace" / "rootfs"
CLIENT = WS_ROOT / "opt/bp/libexec/bp-memory-mcp"
TOKEN = "t" * 43
PG = "p" * 43
QD = "q" * 43
AK = "a" * 43
GOOD = b"bp-memory-mcp/1 " + TOKEN.encode() + b"\n"
REFUSED_BODY = b"bp-memory-mcp: refused\n"
ALLOWED = ["memory_recall", "memory_store", "memory_forget"]
STAND_IN_TOOLS = ["memory_recall", "memory_organize", "memory_store", "memory_prune",
                  "memory_forget", "sessions_search", "sessions_list", "sessions_read"]


def rpc(msg_id, method: str, params: dict | None = None) -> bytes:
    msg = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        msg["params"] = params
    return json.dumps(msg).encode() + b"\n"


def call(msg_id, name: str, arguments: dict) -> bytes:
    return rpc(msg_id, "tools/call", {"name": name, "arguments": arguments})


def answers(got: bytes) -> dict:
    """The JSON-RPC answers in got, by id (the keepalive's empty lines skipped)."""
    out = {}
    for line in got.splitlines():
        if line.strip():
            msg = json.loads(line)
            out[msg.get("id")] = msg
    return out


def load(path: Path, name: str):
    lib = str(WS_ROOT / "opt/bp/lib")
    if lib not in sys.path:
        sys.path.insert(0, lib)   # the client's `import secretfile`, as in the image
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


ISSUED_PORTS: set[int] = set()


def free_port() -> int:
    """A free port, never the same one twice: the system may offer a released port again."""
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port not in ISSUED_PORTS:
            ISSUED_PORTS.add(port)
            return port


# --- the launcher, as a process ----------------------------------------------------------


# The serve fixture's variants (indirect parametrization): the default has no session folder
# (SESSIONS_DIR points at a path that does not exist, whatever the test host has at /sessions).
SESSIONS_READ_ONLY = "read-only"   # a folder there, and read_only() reports its mount read-only
SESSIONS_WRITABLE = "writable"     # a folder there, on this host's writable temporary folder
SESSION_TOOLS = ["sessions_search", "sessions_list", "sessions_read"]
# memory's own words for a missing grant (its access-control.ts and accessDeniedResult).
DENIED = 'AccessDenied: principal "local" has no "forget" grant (memory_forget)'
# The same for include_all_projects: true, which needs "all_projects" besides the tool's own grant
# (access-control.ts at v4.0.0, toolAccessRequest and authorize; the tool's name is put in).
DENIED_ALL = 'AccessDenied: principal "local" has no "all_projects" grant ({tool})'


class Access(str):
    """A serve variant: the value of BP_MEMORY_ACCESS (the plain fixture has it unset)."""


class SessionsAccess(Access):
    """The same, with the read-only session folder."""


@pytest.fixture
def serve(tmp_path, request):
    """memory-mcp-serve on a free loopback port, with a stand-in reader and node."""
    variant = getattr(request, "param", None)
    env = {k: v for k, v in os.environ.items() if k != "BP_MEMORY_ACCESS"}
    if isinstance(variant, Access):
        env["BP_MEMORY_ACCESS"] = str(variant)
        variant = SESSIONS_READ_ONLY if isinstance(variant, SessionsAccess) else None
    sessions = tmp_path / ("sessions" if variant else "no-sessions")
    if variant:
        sessions.mkdir()
    helper = tmp_path / "secret"
    helper.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import sys
        values = {{"token": {TOKEN!r}, "memory-pg-password": {PG!r}, "qdrant-api-key": {QD!r},
                  "memory-audit-key": {AK!r}}}
        if sys.argv[1:2] != ["memory-mcp"] or sys.argv[2] not in values:
            sys.exit(4)
        print(values[sys.argv[2]])
        """))
    helper.chmod(0o755)
    node = tmp_path / "node"
    node.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import json, os, sys
        seen = []
        for line in sys.stdin:
            msg = json.loads(line)   # a line that is not one JSON message ends this server
            method = msg.get("method")
            args = (msg.get("params") or {{}}).get("arguments") or {{}}
            if method == "tools/call":
                seen.append(msg["params"]["name"])
            if method == "tools/list":
                result = {{"tools": [{{"name": n}} for n in {STAND_IN_TOOLS!r}]}}
            elif method == "tools/call" and args.get("query") == "env":
                result = {{"env": dict(os.environ), "argv": sys.argv}}
            elif method == "tools/call" and args.get("query") == "seen":
                result = {{"seen": seen}}
            elif method == "tools/call" and args.get("query") == "quote":
                result = {{"content": [{{"type": "text", "text": json.dumps({{"error": {DENIED!r}}})}}]}}
            elif (method == "tools/call" and args.get("mode") == "delete"
                  and os.environ.get("BPM_ACCESS_DEFAULT") != "admin"):
                result = {{"isError": True, "content": [{{"type": "text", "text": json.dumps(
                    {{"success": False, "error": {DENIED!r}}}, indent=2)}}]}}
            elif (method == "tools/call" and args.get("include_all_projects") is True
                  and os.environ.get("BPM_ACCESS_DEFAULT") != "admin"):
                result = {{"isError": True, "content": [{{"type": "text", "text": json.dumps(
                    {{"success": False, "error": {DENIED_ALL!r}.format(tool=msg["params"]["name"])}},
                    indent=2)}}]}}
            else:
                result = {{"got": msg}}
            if "id" in msg:
                print(json.dumps({{"jsonrpc": "2.0", "id": msg["id"], "result": result}}),
                      flush=True)
        """))
    node.chmod(0o755)
    port = free_port()
    runner = tmp_path / "run.py"
    runner.write_text(textwrap.dedent(f"""\
        import importlib.machinery, importlib.util, sys
        loader = importlib.machinery.SourceFileLoader("serve", {str(SERVE)!r})
        spec = importlib.util.spec_from_loader("serve", loader)
        m = importlib.util.module_from_spec(spec)
        loader.exec_module(m)
        m.HELPER = {str(helper)!r}
        m.NODE = {str(node)!r}
        m.ENDPOINT = ("127.0.0.1", {port})
        m.PREFACE_TIMEOUT_S = 2.0
        m.MAX_SESSIONS = 2
        m.KEEPALIVE_S = 0.5
        m.SESSIONS_DIR = {str(sessions)!r}
        if {variant == SESSIONS_READ_ONLY!r}:
            m.read_only = lambda path: path == m.SESSIONS_DIR
        sys.exit(m.main())
        """))
    # -B, as every child Python of this file: loading the image's scripts writes no bytecode
    # beside them (tests/conftest.py sets that for this process only; the offline guard fails
    # a run that leaves untracked files in images/).
    proc = subprocess.Popen([sys.executable, "-B", str(runner)], stderr=subprocess.PIPE, text=True,
                            env=env)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.05)
    else:
        proc.kill()
        pytest.fail("memory-mcp-serve did not listen: " + proc.stderr.read())
    yield port
    proc.terminate()
    _, err = proc.communicate(timeout=10)
    assert TOKEN not in err and PG not in err and QD not in err, "a value reached the log"


def exchange(port: int, send: bytes, wait_s: float = 3.0) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=wait_s) as conn:
        conn.sendall(send)
        conn.shutdown(socket.SHUT_WR)
        got = b""
        while True:
            chunk = conn.recv(4096)
            if not chunk:
                return got
            got += chunk


def test_a_connection_without_the_token_gets_the_one_refusal(serve):
    for send in (b"bp-memory-mcp/1 " + b"x" * 43 + b"\n",   # a wrong token
                 b"GET / HTTP/1.1\r\nHost: memory-mcp\r\n\r\n",  # the relay probe's shape
                 b"bp-memory-mcp/1 \n",                       # an empty token
                 b"bp-memory-mcp/2 " + TOKEN.encode() + b"\n",  # another version
                 TOKEN.encode() + b"\n",                      # the token with no preface
                 b"A" * 400 + b"\n",                          # longer than any preface
                 GOOD[:-1]):                                  # no newline, then EOF
        got = exchange(serve, send)
        assert got.startswith(b"HTTP/1.0 401 ") and got.endswith(REFUSED_BODY), (send[:20], got)
        assert b"echo" not in got


def test_a_preface_sent_a_byte_at_a_time_must_still_end_within_the_limit(serve):
    """PREFACE_TIMEOUT_S (2 s here) covers the whole line: a byte every half second does not
    hold a connection open past it (security review of PR #132: the limit was per byte)."""
    with socket.create_connection(("127.0.0.1", serve), timeout=10) as conn:
        start = time.monotonic()
        got = b""
        for b in GOOD[:12]:
            try:
                conn.sendall(bytes([b]))
            except OSError:
                break
            time.sleep(0.5)
            conn.setblocking(False)
            try:
                got += conn.recv(4096)
            except BlockingIOError:
                pass
            conn.setblocking(True)
            if got:
                break
        assert got.startswith(b"HTTP/1.0 401 "), got
        assert time.monotonic() - start < 4.5


def test_the_token_opens_a_session_with_memory_s_server_on_the_connection(serve):
    got = exchange(serve, GOOD + rpc(1, "initialize", {}) + call(2, "memory_recall",
                                                                  {"query": "env"}))
    by_id = answers(got)
    assert by_id[1]["result"]["got"]["method"] == "initialize", got[:300]
    report = by_id[2]["result"]
    env, argv = report["env"], report["argv"]
    assert argv[1:] == ["/opt/bp/memory/dist/index.js"]
    assert TOKEN not in json.dumps(report) and PG not in json.dumps(report) \
        and QD not in json.dumps(report) and AK not in json.dumps(report), "a value reached the server's argv or environment"
    assert env["CLAUDE_MEMORY_PG_PASSWORD_FILE"] == "/secrets/memory-mcp/memory-pg-password"
    assert env["QDRANT_API_KEY_FILE"] == "/secrets/memory-mcp/qdrant-api-key"
    # memory v3.3.0: the same key as memory's own server and the dashboard, or the
    # fingerprints of the terminal's entries match nobody else's.
    assert env["BPM_AUDIT_KEY_FILE"] == "/secrets/memory-mcp/memory-audit-key"
    assert "BPM_AUDIT_KEY" in env["BPM_REQUIRED_VARS"].split()
    assert not any(k.startswith("GOVERNANCE") for k in env), "memory-mcp starts a bridge"
    assert "PROOF_STATE_DIR" not in env
    assert env["REKOR_ENABLED"] == "false"
    assert env["OLLAMA_URL"] == "http://ollama-relay:8180"
    assert {k for k in env if k.endswith("_FILE")} == {"CLAUDE_MEMORY_PG_PASSWORD_FILE",
                                                       "QDRANT_API_KEY_FILE",
                                                       "BPM_AUDIT_KEY_FILE"}
    serve_mod = load(SERVE, "memory_mcp_serve")
    assert set(env) - {"PWD", "LC_CTYPE", "__CF_USER_TEXT_ENCODING"} == (
        set(serve_mod.SERVER_ENV) | {"BPM_ACCESS_DEFAULT"})   # written at start, always


def test_sessions_are_capped(serve):
    """MAX_SESSIONS (2 here) run at once; one more is refused, the open ones keep working."""
    conns = []
    try:
        for i in range(2):
            c = socket.create_connection(("127.0.0.1", serve), timeout=3)
            c.sendall(GOOD + rpc(i, "ping"))
            assert answers(c.recv(4096))[i]["result"]["got"]["method"] == "ping"
            conns.append(c)
        got = exchange(serve, GOOD)
        assert got.endswith(REFUSED_BODY), got
        conns[0].sendall(rpc(7, "ping"))
        assert 7 in answers(conns[0].recv(4096))
    finally:
        for c in conns:
            c.close()


def test_the_relay_lists_and_calls_only_the_allowed_tools(serve):
    """memory-mcp-serve, not Claude Code, holds the line (security review of PR #132): the
    agent user can reach memory-mcp from a script, so a tool Claude Code would refuse must
    be refused here too. Refused messages never reach memory's server."""
    six = [f"id-{i}" for i in range(6)]
    got = exchange(serve, GOOD + b"".join([
        rpc(1, "tools/list"),
        call(2, "memory_organize", {"operation": "prune", "criteria": {"superseded": False},
                                    "dry_run": False}),
        call(3, "memory_prune", {}),
        call(4, "data_sovereignty", {"operation": "cascading_delete"}),
        call(5, "memory_forget", {"mode": "delete", "memory_ids": six, "confirm": True}),
        call(6, "memory_forget", {"mode": "delete", "memory_ids": six[:5], "confirm": True}),
        call(7, "memory_forget", {"mode": "search", "query": "x"}),
        call(8, "memory_store", {"content": "kept"}),
        rpc(9, "resources/list"),
        b'[{"jsonrpc":"2.0","id":10,"method":"tools/call","params":{"name":"memory_prune"}}]\n',
        b"not json\n",
        b"\n",                                                     # a keepalive
        # A duplicate key: memory gets the re-serialized message, the name that was checked.
        b'{"jsonrpc":"2.0","id":11,"method":"tools/call","params":{"name":"memory_organize",'
        b'"name":"memory_recall","arguments":{}}}\n',
        b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n',
        call(12, "memory_recall", {"query": "seen"}),
    ]))
    by_id = answers(got)
    assert [t["name"] for t in by_id[1]["result"]["tools"]] == [
        "memory_recall", "memory_store", "memory_forget"]
    for refused in (2, 3, 4, 5):
        assert by_id[refused]["error"]["code"] == -32602, by_id[refused]
        assert "memory-mcp: " in by_id[refused]["error"]["message"]
    assert "not available in the terminal" in by_id[2]["error"]["message"]
    assert "at most 5" in by_id[5]["error"]["message"]
    assert by_id[9]["error"]["code"] == -32601
    assert by_id[None]["error"]["code"] in (-32600, -32700)
    assert 10 not in by_id
    for passed in (6, 7, 8, 11):
        assert "result" in by_id[passed], by_id[passed]
    assert by_id[12]["result"]["seen"] == ["memory_forget", "memory_forget", "memory_store",
                                           "memory_recall", "memory_recall"]


# --- BP_MEMORY_ACCESS: what a session may do ------------------------------------------------


def access_exchange(port: int) -> dict:
    return answers(exchange(port, GOOD + b"".join([
        call(1, "memory_recall", {"query": "env"}),
        call(2, "memory_forget", {"mode": "delete", "memory_ids": ["id-1"], "confirm": True}),
        call(3, "memory_recall", {"query": "quote"}),
        rpc(4, "tools/list"),
        call(5, "memory_forget", {"mode": "delete", "memory_ids": ["x"] * 6, "confirm": True}),
    ])))


@pytest.mark.parametrize("serve", [None, Access(""), Access("agent")], indirect=True,
                         ids=["unset", "empty", "agent"])
def test_by_default_a_session_is_an_agent_and_a_refused_delete_names_the_suite_s_setting(serve):
    by_id = access_exchange(serve)
    env = by_id[1]["result"]["env"]
    assert env["BPM_ACCESS_DEFAULT"] == "agent" and "BP_MEMORY_ACCESS" not in env
    refusal = by_id[2]["result"]
    assert refusal["isError"] is True and len(refusal["content"]) == 1
    said = json.loads(refusal["content"][0]["text"])
    assert said["success"] is False and said["error"].startswith(DENIED + ". ")
    assert "BP_MEMORY_ACCESS=admin" in said["error"] and "docs/install.md" in said["error"]
    # A recalled text that quotes such a refusal is not one: it arrives as memory sent it.
    assert json.loads(by_id[3]["result"]["content"][0]["text"]) == {"error": DENIED}
    # memory_forget stays listed: its search is a read, which an agent may do.
    assert [t["name"] for t in by_id[4]["result"]["tools"]] == ALLOWED


@pytest.mark.parametrize("serve", [Access("admin")], indirect=True)
def test_admin_reaches_memory_and_the_relay_s_own_limits_stay(serve):
    by_id = access_exchange(serve)
    assert by_id[1]["result"]["env"]["BPM_ACCESS_DEFAULT"] == "admin"
    assert by_id[2]["result"]["got"]["params"]["arguments"]["memory_ids"] == ["id-1"]
    assert [t["name"] for t in by_id[4]["result"]["tools"]] == ALLOWED
    assert by_id[5]["error"]["code"] == -32602


@pytest.mark.parametrize("value, mode", [(None, "agent"), ("", "agent"), ("agent", "agent"),
                                         ("admin", "admin")])
def test_the_start_logs_the_access_in_force_in_one_line(monkeypatch, capsys, value, mode):
    m = load(SERVE, "memory_mcp_serve_access")
    monkeypatch.delenv("BP_MEMORY_ACCESS", raising=False)
    if value is not None:
        monkeypatch.setenv("BP_MEMORY_ACCESS", value)
    monkeypatch.setattr(m, "read_secret", lambda name: None)   # main stops right after
    assert m.main() == 1
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1 and lines[0].startswith(
        f"memory-mcp-serve: memory access: {mode} (BP_MEMORY_ACCESS): "), lines
    assert m.SERVER_ENV["BPM_ACCESS_DEFAULT"] == mode


@pytest.mark.parametrize("mode, error, hinted", [
    ("agent", DENIED, True),
    ("agent", 'AccessDenied: principal "local" has no "all_projects" grant (memory_recall)', True),
    ("agent", 'AccessDenied: principal "local" has no "write" grant (global)', True),
    ("agent", "not stored: " + DENIED, False),     # quotes the refusal, is another error
    ("admin", DENIED, False),                      # the setting is not what refused it
])
def test_only_a_refusal_for_a_missing_grant_names_the_setting(mode, error, hinted):
    m = load(SERVE, "memory_mcp_serve_hint")
    m.SERVER_ENV = {**m.SERVER_ENV, "BPM_ACCESS_DEFAULT": mode}
    line = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"isError": True, "content": [
        {"type": "text", "text": json.dumps({"success": False, "error": error})}]}}).encode() + b"\n"
    out = m.Relay.outbound(object.__new__(m.Relay), line)
    if hinted:
        said = json.loads(json.loads(out)["result"]["content"][0]["text"])
        assert said == {"success": False, "error": error + m.ACCESS_HINT}
    else:
        assert out == line


@pytest.mark.parametrize("value", ["Admin", "admin ", " ", "*", "reader", "agent,admin", "1"])
def test_any_other_access_value_stops_the_start_with_one_line(monkeypatch, capsys, value):
    m = load(SERVE, "memory_mcp_serve_access_wrong")
    monkeypatch.setenv("BP_MEMORY_ACCESS", value)

    def not_reached(*args, **kwargs):
        raise AssertionError("the launcher went on")
    monkeypatch.setattr(m, "read_secret", not_reached)
    monkeypatch.setattr(m.socket, "create_server", not_reached)
    assert m.main() == 1
    assert capsys.readouterr().err == (
        "memory-mcp-serve: BP_MEMORY_ACCESS must be agent or admin; it is something else, so "
        "memory-mcp does not start\n")
    assert "BPM_ACCESS_DEFAULT" not in m.SERVER_ENV


@pytest.mark.parametrize("given, want", [(None, "agent"), ("", "agent"), ("agent", "agent"),
                                         ("admin", "admin"), ("wrong", "wrong")])
def test_compose_gives_the_access_setting_to_memory_mcp_only(given, want):
    """A wrong value is passed on as it is: the launcher refuses it and says so."""
    cfg = base() if given is None else config("compose.yaml", BP_MEMORY_ACCESS=given)
    for name, spec in services(cfg).items():
        env = spec.get("environment") or {}
        if name == "memory-mcp":
            assert env == {"BP_SERVICE": "memory-mcp", "BP_GATEWAY_FORWARD": "8180:5682",
                           "BP_GATEWAY_ALLOW": "bphome,workspace", "BP_MEMORY_ACCESS": want}
        else:
            assert "BP_MEMORY_ACCESS" not in json.dumps(spec), name
        assert "BPM_ACCESS_DEFAULT" not in json.dumps(spec), name


def session_exchange(port: int) -> dict:
    return answers(exchange(port, GOOD + b"".join([
        rpc(1, "tools/list"),
        call(2, "sessions_read", {"session_id": "s1"}),
        call(3, "sessions_search", {"query": "x", "include_all_projects": True}),
        call(4, "memory_recall", {"query": "env"}),
        call(5, "sessions_list", {"include_all_projects": True}),
        call(6, "sessions_search", {"query": "x", "project": "/work/one"}),
        call(7, "sessions_list", {"project": "/work/one"}),
    ])))


def test_without_the_session_folder_no_session_tool_and_no_setting(serve):
    """Gap 4, off (the default: no compose.sessions.yaml, so no /sessions): memory gets no
    SESSIONS_JSONL_DIR, tools/list shows no session tool and the relay refuses each one."""
    by_id = session_exchange(serve)
    assert [t["name"] for t in by_id[1]["result"]["tools"]] == ALLOWED
    for refused in (2, 3):
        assert by_id[refused]["error"]["code"] == -32602, by_id[refused]
    assert "SESSIONS_JSONL_DIR" not in by_id[4]["result"]["env"]


@pytest.mark.parametrize("serve", [SESSIONS_WRITABLE], indirect=True)
def test_a_writable_session_folder_leaves_the_tools_off(serve):
    """The negative control: a folder at SESSIONS_DIR on a writable mount (this host's own
    temporary folder, checked with the real statvfs) turns nothing on."""
    by_id = session_exchange(serve)
    assert [t["name"] for t in by_id[1]["result"]["tools"]] == ALLOWED
    for refused in (2, 3):
        assert by_id[refused]["error"]["code"] == -32602, by_id[refused]
    assert "SESSIONS_JSONL_DIR" not in by_id[4]["result"]["env"]


@pytest.mark.parametrize("serve, mode", [(SESSIONS_READ_ONLY, "agent"),
                                         (SessionsAccess("agent"), "agent"),
                                         (SessionsAccess("admin"), "admin")],
                         indirect=["serve"], ids=["unset", "agent", "admin"])
def test_a_read_only_session_folder_turns_on_the_three_tools_and_the_setting(serve, mode, tmp_path):
    """All projects at once is memory's to refuse, and with `agent` it does, naming the suite's
    setting; a named project and sessions_read work with both. The `agent` cases are the control
    of the stand-in: if it stops refusing, they fail."""
    by_id = session_exchange(serve)
    assert [t["name"] for t in by_id[1]["result"]["tools"]] == ALLOWED + SESSION_TOOLS
    for passed in (2, 6, 7):
        assert "got" in by_id[passed]["result"], by_id[passed]
    for msg_id, tool in ((3, "sessions_search"), (5, "sessions_list")):
        result = by_id[msg_id]["result"]
        if mode == "admin":
            assert result["got"]["params"]["arguments"]["include_all_projects"] is True
            continue
        assert result.get("isError") is True, result
        said = json.loads(result["content"][0]["text"])
        assert said["success"] is False
        assert said["error"].startswith(DENIED_ALL.format(tool=tool) + ". "), said
        assert "BP_MEMORY_ACCESS=admin" in said["error"]
    env = by_id[4]["result"]["env"]
    assert env["SESSIONS_JSONL_DIR"] == str(tmp_path / "sessions")
    # Still nothing else: the organize and prune tools stay refused.
    got = answers(exchange(serve, GOOD + call(5, "memory_organize", {"operation": "prune"})))
    assert got[5]["error"]["code"] == -32602


def test_the_session_folder_check(tmp_path, monkeypatch):
    m = load(SERVE, "memory_mcp_serve_sessions")
    monkeypatch.setattr(m, "SESSIONS_DIR", str(tmp_path / "absent"))
    assert m.sessions_folder() is None
    monkeypatch.setattr(m, "SESSIONS_DIR", str(tmp_path))
    assert m.read_only(str(tmp_path)) is False          # this host's temporary folder
    assert m.sessions_folder() is None
    monkeypatch.setattr(m, "read_only", lambda path: True)
    assert m.sessions_folder() == str(tmp_path)

    def broken(path):
        raise PermissionError(path)
    monkeypatch.setattr(m, "read_only", broken)
    assert m.sessions_folder() is None


def test_the_relay_sends_a_keepalive_and_drops_the_terminal_s(serve):
    """The gateway closes a relay with nothing on it for 300 s: memory-mcp-serve sends an
    empty line every KEEPALIVE_S (0.5 s here), and drops the client's (the stand-in node
    exits on a line that is not JSON, so a forwarded one would end the session)."""
    with socket.create_connection(("127.0.0.1", serve), timeout=5) as c:
        c.sendall(GOOD + b"\n\n")
        time.sleep(1.3)
        c.sendall(rpc(1, "ping"))
        got = b""
        while b'"id": 1' not in got:
            chunk = c.recv(4096)
            assert chunk, got
            got += chunk
    assert got.startswith(b"\n\n"), got
    assert answers(got)[1]["result"]["got"]["method"] == "ping"


def test_the_launcher_s_constants():
    m = load(SERVE, "memory_mcp_serve_consts")
    assert m.ENDPOINT == ("127.0.0.1", 5682)
    assert (m.HELPER, m.NODE, m.SERVER) == ("/opt/bp/lib/secret", "/usr/bin/node",
                                            "/opt/bp/memory/dist/index.js")
    assert m.SECRETS == "/secrets/memory-mcp" and m.SERVICE == "memory-mcp"
    assert m.REFUSED.endswith(REFUSED_BODY)
    assert f"Content-Length: {len(REFUSED_BODY)}".encode() in m.REFUSED
    assert m.SERVER_ENV["QDRANT_URL"] == "http://qdrant:6333"
    assert m.SERVER_ENV["CLAUDE_MEMORY_PG_HOST"] == "postgres"
    assert m.ALLOWED_TOOLS == tuple(ALLOWED) and m.FORGET_MAX_IDS == 5
    # Gap 4: the opt-in session folder and the three tools it lets through (none by default).
    assert m.SESSIONS_DIR == "/sessions" and m.SESSION_TOOLS == tuple(SESSION_TOOLS)
    assert "SESSIONS_JSONL_DIR" not in m.SERVER_ENV
    assert m.KEEPALIVE_S == 60.0 and load(CLIENT, "bp_memory_mcp_consts").KEEPALIVE_S == 60.0
    assert m.KEEPALIVE_S * 4 < 300  # the gateway's IDLE_TIMEOUT_S
    text = SERVE.read_text()
    # One variable is read, the operator's BP_MEMORY_ACCESS, and never passed on as it is.
    assert text.count("os.environ") == 1 and "os.environ.get(ACCESS_SETTING" in text
    assert "getenv" not in text and m.ACCESS_SETTING == "BP_MEMORY_ACCESS"
    assert list(m.ACCESS_MODES) == ["agent", "admin"]
    check = load(CHECK, "memory_mcp_check")
    assert check.ENDPOINT == m.ENDPOINT and check.REFUSAL == REFUSED_BODY
    probe = (NODE_ROOT / "opt/bp/services/memory-mcp/data/probe").read_text()
    assert "\nstatus 401\n" in probe and "\ncontains bp-memory-mcp: refused\n" in probe


# --- the terminal's client ------------------------------------------------------------------


def client_with(tmp_path, port: int, token_mode: int = 0o440, keepalive: float = 60.0):
    tok = tmp_path / "memory-mcp-token"
    tok.write_text(TOKEN + "\n")
    tok.chmod(token_mode)
    runner = tmp_path / "client.py"
    runner.write_text(textwrap.dedent(f"""\
        import importlib.machinery, importlib.util, sys
        sys.path.insert(0, {str(WS_ROOT / 'opt/bp/lib')!r})
        loader = importlib.machinery.SourceFileLoader("client", {str(CLIENT)!r})
        spec = importlib.util.spec_from_loader("client", loader)
        m = importlib.util.module_from_spec(spec)
        loader.exec_module(m)
        m.TOKEN = {str(tok)!r}
        m.ADDRESS = ("127.0.0.1", {port})
        m.KEEPALIVE_S = {keepalive!r}
        sys.exit(m.main([]))
        """))
    return runner


def stand_in_relay(answer):
    """A one-connection server: returns (port, the bytes it received)."""
    srv = socket.create_server(("127.0.0.1", 0))
    port = srv.getsockname()[1]
    received = bytearray()

    def run():
        conn, _ = srv.accept()
        with conn:
            answer(conn, received)
        srv.close()

    threading.Thread(target=run, daemon=True).start()
    return port, received


def test_the_client_sends_the_preface_then_pipes_both_ways(tmp_path):
    def echo(conn, received):
        buf = b""
        while True:
            chunk = conn.recv(4096)
            if not chunk:
                break
            buf += chunk
            received.extend(chunk)
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                if not line.startswith(b"bp-memory-mcp/1 "):
                    conn.sendall(b"echo " + line + b"\n")

    port, received = stand_in_relay(echo)
    proc = subprocess.run([sys.executable, "-B", str(client_with(tmp_path, port))],
                          input=b'{"jsonrpc":"2.0"}\nsecond\n', capture_output=True, timeout=20)
    assert proc.returncode == 0, proc.stderr
    assert bytes(received).startswith(GOOD)
    assert proc.stdout == b'echo {"jsonrpc":"2.0"}\necho second\n'
    assert TOKEN.encode() not in proc.stdout + proc.stderr


def test_the_client_keeps_the_connection_alive_and_drops_memory_mcp_s_keepalives(tmp_path):
    """Quiet for KEEPALIVE_S (0.3 s here) after a whole line: one empty line to memory-mcp.
    memory-mcp's empty lines never reach stdout, even split across reads."""
    def relay(conn, received):
        conn.sendall(b"\n")
        conn.sendall(b'{"a":')                # a message split across two sends
        time.sleep(0.1)
        conn.sendall(b'1}\n\n\n')
        conn.settimeout(5)
        while True:
            chunk = conn.recv(4096)
            if not chunk:
                break
            received.extend(chunk)

    port, received = stand_in_relay(relay)
    proc = subprocess.Popen([sys.executable, "-B", str(client_with(tmp_path, port,
                                                                    keepalive=0.3))],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE)
    proc.stdin.write(b'{"jsonrpc":"2.0"}\n')
    proc.stdin.flush()
    time.sleep(1.2)
    proc.stdin.close()
    out, err = proc.communicate(timeout=20)
    assert proc.returncode == 0, err
    assert out == b'{"a":1}\n', out
    sent = bytes(received)
    assert sent.startswith(GOOD + b'{"jsonrpc":"2.0"}\n\n'), sent[:200]
    assert 2 <= sent.count(b"\n\n") <= 6, sent


def test_empty_lines_are_dropped_across_reads():
    m = load(CLIENT, "bp_memory_mcp_lines")
    assert m.without_empty_lines(b"\n\n{}\n", True) == (b"{}\n", True)
    assert m.without_empty_lines(b"{", True) == (b"{", False)
    assert m.without_empty_lines(b"\n}\n\n", False) == (b"\n}\n", True)
    assert m.without_empty_lines(b"", True) == (b"", True)


def test_the_client_exits_1_on_memory_mcp_s_refusal(tmp_path):
    serve_mod = load(SERVE, "memory_mcp_serve_refusal")

    def refuse(conn, received):
        # As memory-mcp's launcher refuses: the fixed answer, a half-close, then a drain, so
        # the refusal is never lost to a reset (serve_mod.refuse, the launcher's own).
        received.extend(conn.recv(4096))
        serve_mod.refuse(conn, "a stand-in's refusal")

    port, _ = stand_in_relay(refuse)
    proc = subprocess.run([sys.executable, "-B", str(client_with(tmp_path, port))], input=b"x\n",
                          capture_output=True, timeout=20)
    assert proc.returncode == 1
    assert b"refused" in proc.stderr and proc.stdout == b""


def test_a_connection_that_fails_at_the_half_close_is_an_error_not_a_clean_end(tmp_path):
    """Once the peer has reset the connection, shutdown(SHUT_WR) fails (ENOTCONN on Linux).
    That is a failed session: pump raises and main exits 1, never 0 (offline CI, PR #132:
    the client once returned 0 here and hid memory-mcp's refusal)."""
    import errno
    m = load(CLIENT, "bp_memory_mcp_reset")
    a, b = socket.socketpair()

    class Reset:
        def fileno(self):
            return a.fileno()

        def recv(self, n):
            return a.recv(n)

        def sendall(self, data):
            a.sendall(data)

        def shutdown(self, how):
            raise OSError(errno.ENOTCONN, "Transport endpoint is not connected")

    stdin_r, stdin_w = os.pipe()
    os.close(stdin_w)
    out = tmp_path / "out"
    with open(out, "wb") as stdout:
        try:
            with pytest.raises(OSError):
                m.pump(Reset(), stdin_r, stdout.fileno())
        finally:
            os.close(stdin_r)
            a.close()
            b.close()
    assert out.read_bytes() == b""


def test_the_client_refuses_a_token_file_others_can_read(tmp_path):
    proc = subprocess.run([sys.executable, "-B", str(client_with(tmp_path, free_port(), 0o444))],
                          input=b"", capture_output=True, timeout=20)
    assert proc.returncode == 1
    assert b"cannot read the memory-mcp token" in proc.stderr
    assert TOKEN.encode() not in proc.stderr


def test_the_client_takes_no_argument_and_reads_no_variable():
    m = load(CLIENT, "bp_memory_mcp")
    assert m.TOKEN == "/secrets/workspace/memory-mcp-token"
    assert m.ADDRESS == ("memory-mcp", 8180)
    assert m.main(["--anything"]) == 2
    text = CLIENT.read_text()
    # It reads no variable; it only removes the resolver's own (test_resolver_variables.py).
    assert "getenv" not in text and text.count("os.environ") == 1
    assert "    for name in RESOLVER:\n        os.environ.pop(name, None)\n" in text


# --- the gateway allow-lists and the networks: the trust boundary ----------------------------


def allow(spec: dict) -> list[str]:
    return spec["environment"]["BP_GATEWAY_ALLOW"].split(",")


def test_memory_mcp_s_gateway_lets_in_workspace_and_bphome_only():
    svcs = services(base())
    m = svcs["memory-mcp"]
    assert m["environment"] == {"BP_SERVICE": "memory-mcp", "BP_GATEWAY_FORWARD": "8180:5682",
                                "BP_GATEWAY_ALLOW": "bphome,workspace",
                                "BP_MEMORY_ACCESS": "agent"}
    assert sorted(m["networks"]) == ["agent", "internal"]
    assert "ports" not in m and "expose" not in m
    assert m["user"] == "7501:7501"
    assert [str(g) for g in m["group_add"]] == ["7016"]
    mounts = [(v["source"], v["target"], v.get("read_only"), (v.get("volume") or {}).get("subpath"))
              for v in m["volumes"]]
    assert mounts == [("secrets", "/secrets/memory-mcp", True, "memory-mcp")]


def test_the_workspace_reaches_no_other_memory_container():
    """memory's governance bridge (its key opens memory's governance tools) stays bphome's
    alone, and neither memory, memory-setup nor memory-dashboard joins the agent network."""
    svcs = services(base())
    assert allow(svcs["memory"]) == ["bphome"]
    assert "workspace" not in allow(svcs["memory-dashboard"])
    for name in ("memory", "memory-setup", "memory-dashboard"):
        assert "agent" not in (svcs[name].get("networks") or []), name
    reached = sorted(n for n, s in svcs.items()
                     if "workspace" in (s.get("environment") or {})
                     .get("BP_GATEWAY_ALLOW", "").split(","))
    # v1.0.8: agent-economics' gateway takes the terminal's token counts.
    assert reached == ["agent-economics", "egress", "memory-mcp", "ollama-relay"]
    assert "memory-mcp" in allow(svcs["ollama-relay"])


def test_the_check_reads_every_secret_memory_mcp_holds():
    """Its own rows in etc/secrets, and init's copies, which are named <role>-<name>."""
    own = [r[1] for r in read_table("secrets") if r[0] == "memory-mcp"]
    copies = [f"{r[0]}-{r[1]}" for r in read_table("shared-secrets") if r[2] == "memory-mcp"]
    assert sorted(load(CHECK, "memory_mcp_check").HELD) == sorted(own + copies)


def test_who_holds_memory_mcp_s_secrets():
    secrets_rows = read_table("secrets")
    shared = read_table("shared-secrets")
    groups = dict(read_table("secret-groups"))
    assert ["memory-mcp", "token"] in secrets_rows
    assert groups["memory-mcp"] == "7016"
    assert sorted(r for r in shared if r[2] == "memory-mcp") == [
        ["memory", "audit-key", "memory-mcp"], ["memory", "pg-password", "memory-mcp"],
        ["qdrant", "api-key", "memory-mcp"]]
    assert sorted(r for r in shared if r[2] == "workspace") == [
        ["agent-economics", "ingest-token", "workspace"], ["memory-mcp", "token", "workspace"]]
    assert [r for r in shared if r[0] == "memory-mcp"] == [["memory-mcp", "token", "workspace"]]
    assert not [r for r in shared if r[:2] == ["memory", "governance-key"]]
