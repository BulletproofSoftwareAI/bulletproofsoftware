"""Plan task G5: memory hands a task to another agent, over memory's HTTP bridge, a2a-gateway and
the authz broker, only after the owner switched it on (docs/install.md, "Memory hands tasks to
other agents").

One stack, in the owner's order: the default install, the override file, the enrollment, the
override file gone again. The calls are what a real caller sends: POST /tools/call with memory's
governance key, from inside memory's container, the one place that has both the key and the port.

It needs memory 3.4.0 or later in the node-services image (components.lock).

What the gateway answered is read from its own access log: 202 to memory's signed call, 401 to
the same call from a memory whose signing key was taken away.

A release has no agent to hand a task to: the gateway's registry is a file of its image that lists
none, and its launcher sets no command that would run one. So from AGENT_STEP on, this test, and
nothing else, mounts a registry with one test agent and a copy of the launcher with one line more.

No secret is printed or put in an argv.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from compose_harness import up_args

from test_memory import SERVICE, embedding_stack  # noqa: F401 (a fixture)

pytestmark = pytest.mark.container

ROOT = Path(__file__).resolve().parents[2]
SWITCH = ROOT / "compose.delegation.yaml"
PAIR = (SERVICE, "a2a-gateway")
ADMIN = "/opt/bp/libexec/authz-broker-admin"
REGISTRY_IN_IMAGE = "/opt/bp/a2a-gateway/registry/capabilities.yaml"
LAUNCHER = "/opt/bp/libexec/a2a-gateway-serve"
EXECUTOR_LINE = '    os.environ["A2A_INVOKER_EXECUTOR"] = "subprocess"\n'
AGENT = "bp-test:reader"
MARKER = "g5-marker-text"
# The test agent: reads the prompt on stdin, says who it is and whether the task reached it.
COMMAND = ("/usr/bin/python3 -I -c 'import sys; "
           f'print("{{agent_id}} saw the task:", "{MARKER}" in sys.stdin.read())\'')
ANSWER = f"{AGENT} saw the task: True"
SIGNED = re.compile(r"A2A gateway calls signed as AAB class memory \((did:key:z[A-Za-z0-9]+)\)")

# In memory's container, as its user. argv: a list of requests' arguments. Prints [status, body]
# for each. memory waits up to 6 minutes for an agent, so this waits longer.
CALL = r"""
import http.client, json, sys
def call(port, key, args):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=400)
    c.request("POST", "/tools/call", json.dumps({"tool": "a2a_protocol", "args": args}),
              {"content-type": "application/json", "x-api-key": key})
    r = c.getresponse()
    return [r.status, r.read().decode()]
with open("/secrets/memory/governance-key") as fh:
    operator = fh.read().strip()
"""
AS_OPERATOR = CALL + "print(json.dumps(call(5681, operator, json.loads(sys.argv[1]))))\n"

# A second memory process beside the running one, with its environment (``env``, which the code
# that follows changes), on a port and in a state directory of its own. ``ask_second(calls)``
# starts it, makes the calls {name: (key, args)}, stops it and prints {name: [status, body]}.
SECOND = CALL + r"""
import os, secrets, subprocess, time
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
state = "/tmp/bp-test-" + secrets.token_hex(4)
os.mkdir(state, 0o700)
env, args = running(), json.loads(sys.argv[1])
env.update(GOVERNANCE_HTTP_PORT="5682", PROOF_STATE_DIR=state)
def ask_second(calls):
    with open(state + "/log", "wb") as log:
        proc = subprocess.Popen(["/usr/bin/node", INDEX], stdin=subprocess.DEVNULL, stdout=log,
                                stderr=log, env=env, cwd="/")
    out, deadline = {}, time.monotonic() + 180
    try:
        for name, (key, args) in calls.items():
            while name not in out:
                try:
                    out[name] = call(5682, key, args)
                except ConnectionRefusedError:
                    if proc.poll() is not None or time.monotonic() > deadline:
                        with open(state + "/log", errors="replace") as fh:
                            sys.exit("the second memory did not answer: " + fh.read()[-2000:])
                    time.sleep(1)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
    print(json.dumps(out))
"""

# The stack gives nobody a key without the admin grant, so here an access policy names such a
# caller. The answers to that caller, to an unknown key and (the control) to the operator.
WITHOUT_ADMIN = SECOND + r"""
writer = secrets.token_urlsafe(48)
with open(state + "/policy.json", "x") as fh:
    os.fchmod(fh.fileno(), 0o600)
    json.dump({"version": 1, "principals": {"writer": {
        "grants": ["read", "write", "all_projects"], "key_env": "WRITER_KEY"}}}, fh)
env.update(WRITER_KEY=writer, BPM_ACCESS_POLICY=state + "/policy.json")
ask_second({"writer": (writer, args), "unknown": (secrets.token_urlsafe(48), args),
            "operator": (operator, args)})
"""

# The same memory with its signing key taken away and all else left: it still has the gateway's
# address and API key, so it calls, unsigned. (memory-serve itself starts memory with all of
# delegation or none, tests/unit/test_memory_runtime.py: without the seed no call is made.)
WITHOUT_AGENT_KEY = SECOND + r"""
del env["AAB_AGENT_KEY_FILE"], env["AAB_AGENT_CLASS"]
ask_second({"operator": (operator, args)})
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
PROBE = ["/usr/bin/python3", "-I", "-c", RELAY]


def last_json(proc):
    assert proc.returncode == 0, proc.stderr[-2000:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


def in_memory(stack, code: str, args: dict):
    return last_json(stack.exec(SERVICE, ["/usr/bin/python3", "-I", "-c", code, json.dumps(args)],
                                timeout_s=600))


def ask(stack, args: dict) -> dict:
    """The tool's answer to memory's own key, which the bridge accepted."""
    status, body = in_memory(stack, AS_OPERATOR, args)
    assert status == 200, (status, body[:1000])
    return json.loads(json.loads(body)["content"][0]["text"])


def invokes(stack) -> list[str]:
    """a2a-gateway's access log lines of the invoke calls it answered, oldest first."""
    return [line.strip() for line in stack.logs("a2a-gateway").splitlines()
            if '"POST /api/v1/agents/' in line and "/invoke HTTP/" in line]


def task(task_type: str, agent: str = AGENT) -> dict:
    """``task_type`` differs per call: memory refuses a second one like it while the first is
    still open."""
    return {"operation": "delegate", "agent_id": agent, "task_type": task_type,
            "payload": {"text": MARKER}}


def restart(stack, *overrides: Path) -> None:
    """docs/install.md's `up -d memory a2a-gateway`, with or without the override file."""
    stack.files = [*stack.default_files, *overrides]
    stack.compose(*up_args(PAIR), check=True)
    stack.wait_healthy()


def refused_by_the_relay(stack, peer: dict, allowed: str) -> None:
    assert peer["reply"] in ("", "error: ConnectionResetError"), peer
    assert (f"refused a connection from {peer['ip']} (allowed: {allowed}"
            in stack.logs("a2a-gateway")), peer


def assert_off(stack) -> None:
    status, body = in_memory(stack, AS_OPERATOR, task("switched-off"))
    assert status == 400 and "Unsupported tool: a2a_protocol" in body, (status, body[:1000])
    seen = last_json(stack.exec(SERVICE, ["/usr/bin/python3", "-I", "-c", (
        "import json, os; print(json.dumps([os.path.exists(p) for p in "
        "('/secrets/memory-delegation', '/tmp/memory-agent.pem')]))")]))
    assert seen == [False, False], seen
    assert "A2A gateway calls signed" not in stack.logs(SERVICE)
    refused_by_the_relay(stack, last_json(stack.exec(SERVICE, PROBE)), "front, bphome and loopback)")


def with_an_agent(tmp_path: Path) -> Path:
    """The test's own agent: a registry that lists it, and the launcher plus the command."""
    registry = tmp_path / "capabilities.yaml"
    registry.write_text(json.dumps({"version": "1.0.0", "agents": [
        {"agent_id": AGENT, "description": "Test agent of tests/container/test_memory_delegation.py",
         "capabilities": ["reading"]}]}) + "\n")
    registry.chmod(0o644)
    text = (ROOT / "images/python-services/rootfs" / LAUNCHER.lstrip("/")).read_text()
    assert text.count(EXECUTOR_LINE) == 1
    launcher = tmp_path / "a2a-gateway-serve"
    launcher.write_text(text.replace(
        EXECUTOR_LINE, f'{EXECUTOR_LINE}    os.environ["A2A_INVOKER_TEMPLATE"] = {COMMAND!r}\n'))
    launcher.chmod(0o755)
    override = tmp_path / "compose.test-agent.yaml"
    override.write_text(json.dumps({"services": {"a2a-gateway": {"volumes": [
        {"type": "bind", "source": str(source), "target": target, "read_only": True}
        for source, target in ((registry, REGISTRY_IN_IMAGE), (launcher, LAUNCHER))]}}}) + "\n")
    return override


def test_a_task_goes_to_an_agent_and_back_only_when_the_owner_switched_it_on(
        embedding_stack, tmp_path):  # noqa: F811
    stack, _ = embedding_stack
    stack.default_files = list(stack.files)

    # The default install.
    assert_off(stack)

    # The override file: memory signs and reaches the gateway, whose own registry lists no agent.
    restart(stack, SWITCH)
    log = stack.logs(SERVICE)
    signed = SIGNED.search(log)
    assert signed and "without delegation" not in log, log[-2000:]
    mode = stack.exec(SERVICE, ["stat", "-c", "%a %u", "/tmp/memory-agent.pem"])
    assert mode.stdout.split() == ["600", "7500"], mode
    none = ask(stack, task("shipped-registry"))
    assert none["success"] is False and "A2A_TARGET_NOT_FOUND" in json.dumps(none), none

    # Only the memory service gained a way in. A one-off container of memory has the same
    # secrets, but not the service's name.
    assert last_json(stack.exec(SERVICE, PROBE))["reply"] == "HTTP/1.1 401"
    others = [last_json(stack.exec(s, PROBE)) for s in ("memory-mcp", "memory-dashboard")]
    others.append(last_json(stack.run(SERVICE, PROBE[1:], entrypoint=PROBE[0])))
    for peer in others:
        refused_by_the_relay(stack, peer, "front, bphome, memory and loopback)")

    # AGENT_STEP: with an agent, but memory not enrolled: the broker denies.
    agent = with_an_agent(tmp_path)
    restart(stack, SWITCH, agent)
    denied = ask(stack, task("not-enrolled"))
    assert denied["success"] is False and "A2A_TRUST_DENIED" in json.dumps(denied), denied

    # The owner's two commands, with the did:key memory logged: the same request now goes to the
    # agent, and its answer comes back, also to a later poll.
    enrolled = stack.exec("authz-broker", [ADMIN, "enroll-memory", signed.group(1)])
    assert enrolled.returncode == 0 and '"enrolled": "memory"' in enrolled.stdout, enrolled
    reloaded = stack.exec("authz-broker", [ADMIN, "reload"])
    assert reloaded.returncode == 0, reloaded
    before = len(invokes(stack))
    done = ask(stack, task("enrolled"))
    assert (done["success"], done["status"]) == (True, "completed"), done
    assert done["result"]["output"].strip() == ANSWER, done
    signed_calls = invokes(stack)[before:]
    print("signed:", signed_calls)
    assert len(signed_calls) == 1 and '" 202' in signed_calls[0], signed_calls

    # The signing key taken away, the rest as it was, the enrollment too: the gateway refuses the
    # call before it asks the broker, and no agent runs. With the key the next call passes again.
    before = len(invokes(stack))
    status, body = in_memory(stack, WITHOUT_AGENT_KEY, task("key-removed"))["operator"]
    unsigned_calls = invokes(stack)[before:]
    print("without the key:", unsigned_calls, status, body)
    assert len(unsigned_calls) == 1 and '" 401' in unsigned_calls[0], unsigned_calls
    assert status == 200, (status, body[:1000])
    unsigned = json.loads(json.loads(body)["content"][0]["text"])
    assert unsigned["success"] is False and "A2A_AUTH_REJECTED" in json.dumps(unsigned), unsigned
    # The gateway still took its API key (memory read the agent list with it), so the 401 is about
    # the missing signature. memory does not pass on the gateway's own words.
    assert "target resolved from the gateway registry" in json.dumps(unsigned), unsigned
    assert ANSWER not in body, body[:1000]
    again = ask(stack, task("key-back"))
    assert (again["success"], again["status"]) == (True, "completed"), again

    poll = {"operation": "poll", "task_id": done["task_id"]}
    polled = ask(stack, poll)
    assert polled["status"] == "completed", polled
    assert polled["result"]["output"].strip() == ANSWER, polled

    # Enrolled, and still: an agent nobody registered, a caller without the admin grant, a key
    # nobody has.
    unknown = ask(stack, task("unknown-agent", "bp-test:nobody"))
    assert unknown["success"] is False and "A2A_TARGET_NOT_FOUND" in json.dumps(unknown), unknown
    answers = in_memory(stack, WITHOUT_ADMIN, poll)
    assert answers["writer"][0] == 403 and "AccessDenied" in answers["writer"][1], answers
    assert ANSWER not in answers["writer"][1], answers
    assert answers["unknown"][0] == 401, answers
    assert answers["operator"][0] == 200 and ANSWER in answers["operator"][1], answers

    # The override file gone (the enrollment stays): as before.
    restart(stack)
    assert_off(stack)
