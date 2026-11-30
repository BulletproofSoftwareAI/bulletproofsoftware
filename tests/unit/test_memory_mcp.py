"""F3: memory's MCP server for the terminal's Claude Code, offline.

memory v1.1.28 speaks MCP on stdio only. The memory-mcp container (-node-services, uid 7501)
runs /opt/bp/libexec/memory-mcp-serve on 127.0.0.1:5682: for each connection its gateway
relays that opens with "bp-memory-mcp/1 <memory-mcp token>\\n" it starts memory's own server
with the connection as stdin and stdout; anything else gets one fixed 401 and is closed. The
terminal's side is /opt/bp/libexec/bp-memory-mcp (-workspace), the one command the managed
settings allow: it reads bp's copy of the token and pipes stdio to memory-mcp:8180.

Here, without Docker images:
- the launcher's behaviour, run as a process with a stand-in secret reader and a stand-in
  `node` (an echo server that also reports its own environment and argv): refusals, a
  session, the server's environment (the store credentials only as *_FILE, never the
  governance key, no proof engine state), and the token never in an argv or environment;
- the client's behaviour against a stand-in relay: the preface, both directions, the
  refusal, a token file the stack's reader refuses;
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

from test_compose_config import base, read_table, services  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
NODE_ROOT = REPO_ROOT / "images" / "node-services" / "rootfs"
SERVE = NODE_ROOT / "opt/bp/libexec/memory-mcp-serve"
CHECK = NODE_ROOT / "opt/bp/services/memory-mcp/data/check"
WS_ROOT = REPO_ROOT / "images" / "workspace" / "rootfs"
CLIENT = WS_ROOT / "opt/bp/libexec/bp-memory-mcp"
TOKEN = "t" * 43
PG = "p" * 43
QD = "q" * 43
GOOD = b"bp-memory-mcp/1 " + TOKEN.encode() + b"\n"
REFUSED_BODY = b"bp-memory-mcp: refused\n"


def load(path: Path, name: str):
    lib = str(WS_ROOT / "opt/bp/lib")
    if lib not in sys.path:
        sys.path.insert(0, lib)   # the client's `import secretfile`, as in the image
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# --- the launcher, as a process ----------------------------------------------------------


@pytest.fixture
def serve(tmp_path):
    """memory-mcp-serve on a free loopback port, with a stand-in reader and node."""
    helper = tmp_path / "secret"
    helper.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import sys
        values = {{"token": {TOKEN!r}, "memory-pg-password": {PG!r}, "qdrant-api-key": {QD!r}}}
        if sys.argv[1:2] != ["memory-mcp"] or sys.argv[2] not in values:
            sys.exit(4)
        print(values[sys.argv[2]])
        """))
    helper.chmod(0o755)
    node = tmp_path / "node"
    node.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import json, os, sys
        for line in sys.stdin:
            if line.strip() == "env":
                print(json.dumps({{"env": dict(os.environ), "argv": sys.argv}}), flush=True)
            else:
                print("echo " + line.strip(), flush=True)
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
        sys.exit(m.main())
        """))
    # -B, as every child Python of this file: loading the image's scripts writes no bytecode
    # beside them (tests/conftest.py sets that for this process only; the offline guard fails
    # a run that leaves untracked files in images/).
    proc = subprocess.Popen([sys.executable, "-B", str(runner)], stderr=subprocess.PIPE, text=True)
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


def test_the_token_opens_a_session_with_memory_s_server_on_the_connection(serve):
    got = exchange(serve, GOOD + b"hello\nenv\n")
    lines = got.decode().splitlines()
    assert lines[0] == "echo hello", got[:200]
    report = json.loads(lines[1])
    env, argv = report["env"], report["argv"]
    assert argv[1:] == ["/opt/bp/memory/dist/index.js"]
    assert TOKEN not in json.dumps(report) and PG not in json.dumps(report) \
        and QD not in json.dumps(report), "a value reached the server's argv or environment"
    assert env["CLAUDE_MEMORY_PG_PASSWORD_FILE"] == "/secrets/memory-mcp/memory-pg-password"
    assert env["QDRANT_API_KEY_FILE"] == "/secrets/memory-mcp/qdrant-api-key"
    assert not any(k.startswith("GOVERNANCE") for k in env), "memory-mcp starts a bridge"
    assert "PROOF_STATE_DIR" not in env
    assert env["REKOR_ENABLED"] == "false"
    assert env["OLLAMA_URL"] == "http://ollama-relay:8180"
    assert {k for k in env if k.endswith("_FILE")} == {"CLAUDE_MEMORY_PG_PASSWORD_FILE",
                                                       "QDRANT_API_KEY_FILE"}
    serve_mod = load(SERVE, "memory_mcp_serve")
    assert set(env) - {"PWD", "LC_CTYPE", "__CF_USER_TEXT_ENCODING"} == set(serve_mod.SERVER_ENV)


def test_sessions_are_capped(serve):
    """MAX_SESSIONS (2 here) run at once; one more is refused, the open ones keep working."""
    conns = []
    try:
        for _ in range(2):
            c = socket.create_connection(("127.0.0.1", serve), timeout=3)
            c.sendall(GOOD + b"up\n")
            assert c.recv(100) == b"echo up\n"
            conns.append(c)
        got = exchange(serve, GOOD)
        assert got.endswith(REFUSED_BODY), got
        conns[0].sendall(b"still\n")
        assert conns[0].recv(100) == b"echo still\n"
    finally:
        for c in conns:
            c.close()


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
    text = SERVE.read_text()
    assert "os.environ" not in text and "getenv" not in text
    check = load(CHECK, "memory_mcp_check")
    assert check.ENDPOINT == m.ENDPOINT and check.REFUSAL == REFUSED_BODY
    probe = (NODE_ROOT / "opt/bp/services/memory-mcp/data/probe").read_text()
    assert "\nstatus 401\n" in probe and "\ncontains bp-memory-mcp: refused\n" in probe


# --- the terminal's client ------------------------------------------------------------------


def client_with(tmp_path, port: int, token_mode: int = 0o440):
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
                                "BP_GATEWAY_ALLOW": "bphome,workspace"}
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
    assert reached == ["egress", "memory-mcp", "ollama-relay"]
    assert "memory-mcp" in allow(svcs["ollama-relay"])


def test_who_holds_memory_mcp_s_secrets():
    secrets_rows = read_table("secrets")
    shared = read_table("shared-secrets")
    groups = dict(read_table("secret-groups"))
    assert ["memory-mcp", "token"] in secrets_rows
    assert groups["memory-mcp"] == "7016"
    assert sorted(r for r in shared if r[2] == "memory-mcp") == [
        ["memory", "pg-password", "memory-mcp"], ["qdrant", "api-key", "memory-mcp"]]
    assert sorted(r for r in shared if r[2] == "workspace") == [
        ["memory-mcp", "token", "workspace"]]
    assert [r for r in shared if r[0] == "memory-mcp"] == [["memory-mcp", "token", "workspace"]]
    assert not [r for r in shared if r[:2] == ["memory", "governance-key"]]
