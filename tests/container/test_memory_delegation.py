"""Plan task G5: memory's agent-to-agent calls, signed and sent through a2a-gateway and the
authz broker.

memory 3.1.1 offers its delegation tool (a2a_protocol) neither on its HTTP bridge nor to the
terminal, and the shipped registry lists no agent, so nobody can delegate in a user's stack
yet (docs/trust.md). This test brings both missing parts itself: a registry with one test agent
(an override written here, never committed, mounted over the shipped registry), and a second
memory process in memory's own container, spoken to over stdio, where memory has the tool. That
process gets the environment memory-serve gave the running server, read from it, less what two
servers cannot share (the bridge's port and the proof engine's state). Everything between it and
the test agent is as shipped: the key file, the API key's copy, the relay's allow list, the
gateway, the broker and its policy.

The answer memory got is read from the record it keeps of each delegation (invoke_http_status).
The agent itself cannot run (the gateway's container has no agent runtime), so a delegation the
gateway accepted (202) still ends as a failed job; this test is about the 202.

No secret is printed or put in an argv; memory's environment holds file names, not values.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from test_memory import SERVICE, embedding_stack  # noqa: F401 (a fixture)

pytestmark = pytest.mark.container

ADMIN = "/opt/bp/libexec/authz-broker-admin"
REGISTRY_IN_IMAGE = "/opt/bp/a2a-gateway/registry/capabilities.yaml"
AGENT = "bp-test:reader"
SIGNED = re.compile(r"A2A gateway calls signed as AAB class memory \((did:key:z[A-Za-z0-9]+)\)")

# In memory's container, as its user. argv: the arguments of a2a_protocol, and the changes to
# the environment (null removes a name). Prints the tool's answer, the HTTP status memory
# recorded for the invoke, and the line memory logged about signing.
DELEGATE = r"""
import http.client, json, os, selectors, subprocess, sys, threading, time
args, changes = json.loads(sys.argv[1]), json.loads(sys.argv[2])
INDEX = "/opt/bp/memory/dist/index.js"
def running():
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                argv = fh.read().split(b"\0")
            if INDEX.encode() in argv:
                with open(f"/proc/{pid}/environ", "rb") as fh:
                    return dict(p.split("=", 1) for p in fh.read().decode().split("\0") if "=" in p)
        except OSError:
            continue
    sys.exit("memory's server is not running")
env = running()
for name in ("GOVERNANCE_API_KEY_FILE", "PROOF_STATE_DIR"):
    env.pop(name, None)
env["BPM_REQUIRED_VARS"] = env["BPM_REQUIRED_VARS"].replace("GOVERNANCE_API_KEY ", "")
for name, value in changes.items():
    env.pop(name, None)
    if value is not None:
        env[name] = value
proc = subprocess.Popen(["/usr/bin/node", INDEX], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE, env=env, cwd="/")
log = []
threading.Thread(target=lambda: log.extend(proc.stderr), daemon=True).start()
sel = selectors.DefaultSelector()
sel.register(proc.stdout, selectors.EVENT_READ)
pending = b""
def text():
    return b"".join(log).decode("utf-8", "replace")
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
    sys.exit(f"no answer to request {msg_id} from memory over stdio; its log ends: {text()[-2000:]}")
try:
    deadline = time.monotonic() + 240
    send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
          "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                     "clientInfo": {"name": "bp-delegation", "version": "1"}}})
    reply(1, deadline)
    send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    send({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
          "params": {"name": "a2a_protocol", "arguments": args}})
    answer = json.loads(reply(2, deadline)["result"]["content"][0]["text"])
finally:
    proc.stdin.close()
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
with open("/secrets/memory/qdrant-api-key") as fh:
    key = fh.read().strip()
c = http.client.HTTPConnection("qdrant", 6333, timeout=10)
c.request("POST", "/collections/a2a_tasks/points", headers={"api-key": key,
          "Content-Type": "application/json"},
          body=json.dumps({"ids": [answer["task_id"]], "with_payload": ["invoke_http_status"]}))
points = json.loads(c.getresponse().read())["result"]
print(json.dumps({"answer": answer, "http": [p["payload"]["invoke_http_status"] for p in points],
                  "signing": [line for line in text().splitlines() if "A2A gateway calls" in line]}))
"""

# From any container with a python: does a2a-gateway's relay answer this container?
RELAY = r"""
import json, socket
s = socket.create_connection(("a2a-gateway", 8180), timeout=10)
s.settimeout(10)
out = {"ip": s.getsockname()[0]}
try:
    s.sendall(b"GET /api/v1/agents HTTP/1.0\r\nHost: a2a-gateway\r\n\r\n")
    out["reply"] = s.recv(12).decode("latin-1")
except OSError as exc:
    out["reply"] = "error: " + exc.__class__.__name__
print(json.dumps(out))
"""


@pytest.fixture
def stack_factory(stack_factory, tmp_path):
    """The stacks of this module (embedding_stack starts them) have one agent registered."""
    registry = tmp_path / "capabilities.yaml"
    registry.write_text(json.dumps({"version": "1.0.0", "agents": [
        {"agent_id": AGENT, "description": "Test agent of tests/container/test_memory_delegation.py",
         "capabilities": ["reading"]}]}) + "\n")
    registry.chmod(0o644)
    override = tmp_path / "compose.test-registry.yaml"
    override.write_text(json.dumps({"services": {"a2a-gateway": {"volumes": [
        {"type": "bind", "source": str(registry), "target": REGISTRY_IN_IMAGE,
         "read_only": True}]}}}) + "\n")

    def make(extra_files: tuple[Path, ...] | list[Path] = (), **kwargs):
        return stack_factory(extra_files=[*extra_files, override], **kwargs)

    return make


def last_json(proc) -> dict:
    assert proc.returncode == 0, proc.stderr[-2000:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


def delegate(stack, task_type: str, **changes: str | None) -> dict:
    """``task_type`` differs per call: memory refuses a second one like it while the first is
    still open."""
    args = {"operation": "delegate", "agent_id": AGENT, "task_type": task_type,
            "payload": {"text": "a test task"}}
    return last_json(stack.exec(SERVICE, ["/usr/bin/python3", "-I", "-c", DELEGATE,
                                          json.dumps(args), json.dumps(changes)]))


def admin(stack, *args: str) -> None:
    proc = stack.exec("authz-broker", [ADMIN, *args])
    assert proc.returncode == 0, (proc.stdout[-1000:], proc.stderr[-1000:])


def test_an_enrolled_memory_delegates_and_without_its_key_it_is_refused(embedding_stack):  # noqa: F811
    stack, _ = embedding_stack
    log = stack.logs(SERVICE)
    signed = SIGNED.search(log)
    assert signed and "without delegation" not in log, log[-2000:]

    # Not enrolled yet: signed, and denied by the broker.
    denied = delegate(stack, "before-enrollment")
    assert denied["http"] == [403] and "A2A_TRUST_DENIED" in denied["answer"]["error"], denied

    # The owner's two commands, with the did:key memory logged.
    admin(stack, "enroll-memory", signed.group(1))
    admin(stack, "reload")
    accepted = delegate(stack, "enrolled")
    assert accepted["http"] == [202], accepted
    assert signed.group(1) in accepted["signing"][0], accepted

    # The key removed: the call goes out unsigned.
    unsigned = delegate(stack, "no-key", AAB_AGENT_KEY_FILE=None, AAB_AGENT_CLASS=None)
    assert unsigned["http"] == [401] and "A2A_AUTH_REJECTED" in unsigned["answer"]["error"], unsigned
    assert unsigned["signing"] == [], unsigned

    # The enrolled key under another class name.
    other = delegate(stack, "wrong-class", AAB_AGENT_CLASS="bp-test-other")
    assert other["http"] == [403] and "A2A_TRUST_DENIED" in other["answer"]["error"], other


def test_only_the_memory_service_gains_a_way_to_the_gateway(stack):
    """The running memory gets the gateway's own 401 (no API key sent). memory-mcp, memory's
    dashboard and a one-off container of memory (`docker compose run memory`: the same secrets,
    but not the service's name) get no answer from the relay, which logs each refusal."""
    stack.wait_healthy()
    probe = ["/usr/bin/python3", "-I", "-c", RELAY]
    assert last_json(stack.exec(SERVICE, probe))["reply"] == "HTTP/1.1 401"
    refused = [last_json(stack.exec(service, probe)) for service in ("memory-mcp", "memory-dashboard")]
    refused.append(last_json(stack.run(SERVICE, probe[1:], entrypoint=probe[0])))
    log = stack.logs("a2a-gateway")
    for peer in refused:
        assert peer["reply"] in ("", "error: ConnectionResetError"), peer
        assert f"refused a connection from {peer['ip']} (allowed: front, bphome, memory" in log, peer


def test_memorys_agent_key_file_is_its_own(stack):
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["stat", "-c", "%a %u", "/tmp/memory-agent.pem"])
    assert (proc.returncode, proc.stdout.split()) == (0, ["600", "7500"]), proc
