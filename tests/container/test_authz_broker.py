"""The AAB release (2026-12-09, for v1.0.4): authz-broker in its own container, and
a2a-gateway v1.2.17 enforcing its decisions.

bulletproof-authz-broker v0.2.2 runs non-root on 127.0.0.1:8440 inside -authz-broker, a
container of the -python-services image, as its own user 7111 (the image's services table).
Its gateway, stack-gateway, is the entrypoint and the container's only listener (relay
:8180, health :8099), accepting only the peers BP_GATEWAY_ALLOW names: a2a-gateway (its
policy enforcement point) and bphome (the light). Its node seed and its two tokens come from
/secrets/authz-broker, its only secrets directory; its ledger, policy and public node id are
on authz-broker-data. a2a-gateway reads init's copy of the pep token and pins the node id
from the broker's public directory, mounted read-only at /aab. Secrets are read only into
this process's memory and are never printed: assertion messages carry statuses and bodies,
never headers or values.

The checks every service container gets (Revision 8, step B, call 10 f): the health check
passes and auth is enforced; `id -u` is the table's uid; `ls /secrets` shows only its own
directory; its loopback port refuses another container; its relay answers its peers and
closes on a container the allow-list does not name. And the one this component exists for:
a2a-gateway's own authorization code, in its own container, gets a decision from the broker
whose signature verifies against the pinned node id, and the decision lands in the ledger.
"""

from __future__ import annotations

import json
import re
import subprocess
import time

import pytest

from compose_harness import HarnessError, healthz_answer, signal_service

pytestmark = pytest.mark.container

SECRET = "/opt/bp/lib/secret"
SERVICE = "authz-broker"
UID = "7111"
# test_runtime_security.py's count, with the AAB release's own light.
LIGHTS = 20
LIGHT = re.compile(r'<li class="light" data-light="authz-broker" data-state="([a-z]+)">'
                   r'(.*?)</li>', re.S)
ADMIN = "/opt/bp/libexec/authz-broker-admin"
DID_KEY = re.compile(r"did:key:z[1-9A-HJ-NP-Za-km-z]{40,60}")


def secret(stack, name: str) -> str:
    proc = stack.run("init", ["authz-broker", name], entrypoint=SECRET)
    assert proc.returncode == 0, f"secret authz-broker {name} failed (stderr withheld)"
    value = proc.stdout.strip()
    assert len(value) >= 43, f"authz-broker/{name} is shorter than 43 characters"
    return value


def light(stack) -> tuple[str, str]:
    status, page = stack.http("/system")
    assert status == 200, status
    m = LIGHT.search(page)
    assert m, "no authz-broker light on /system"
    reason = re.search(r'<span class="reason">(.*?)</span>', m.group(2)).group(1)
    return m.group(1), reason


def wait_light(stack, state: str, needle: str, timeout_s: float = 60) -> str:
    deadline = time.monotonic() + timeout_s
    while True:
        got, reason = light(stack)
        if got == state and needle in reason:
            return reason
        if time.monotonic() >= deadline:
            raise HarnessError(f"the authz-broker light did not read {state} with {needle!r} "
                               f"(last: {got}, {reason!r})")
        time.sleep(2)


def wait_for_body(stack, path: str, want: str, timeout_s: float = 60) -> str:
    deadline = time.monotonic() + timeout_s
    while True:
        status, body = stack.http(path)
        if body == want or time.monotonic() >= deadline:
            return body
        time.sleep(2)


def inspect(stack, service: str, fmt: str) -> str:
    cid = stack.compose("ps", "-aq", service, check=True).stdout.strip()
    proc = subprocess.run(["docker", "inspect", "-f", fmt, cid], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


HEALTH_FROM_HOME = ("import http.client as h, sys; c = h.HTTPConnection('authz-broker', "
                    "8099, timeout=10); c.request('GET', sys.argv[1]); r = c.getresponse(); "
                    "print(r.status); sys.stdout.write(r.read().decode())")
RELAY_OK = ('; relay :8180 reaches authz-broker (GET /health: HTTP 200, "service":"aab")\n')


def gateway_health(stack, path: str) -> tuple[int, str]:
    """GET <path> on the broker's health listener, from bphome (an allowed peer)."""
    proc = stack.exec("bphome", ["/usr/bin/python3", "-I", "-c", HEALTH_FROM_HOME, path])
    assert proc.returncode == 0, proc.stderr
    status, body = proc.stdout.split("\n", 1)
    return int(status), body


def broker_health(stack) -> dict:
    proc = stack.exec(SERVICE, ["/usr/bin/python3", "-I", "-c",
                                "import http.client as h; c = h.HTTPConnection('127.0.0.1', "
                                "8440, timeout=10); c.request('GET', '/health'); "
                                "print(c.getresponse().read().decode())"])
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_broker_healthy_and_its_check_is_green(stack):
    """The Docker health check passes; the gateway's verdict carries the check's line (the
    node id is the published one, the token gate and the pep token's role hold, the ledger
    verifies) and the relay part; the light is green with that line."""
    stack.wait_healthy()
    last = json.loads(inspect(stack, SERVICE, "{{json .State.Health.Log}}"))[-1]
    assert (last["ExitCode"], last["Output"].strip()) == (
        0, "healthcheck: ok: authz-broker stack-gateway"), last
    status, text = gateway_health(stack, "/healthz")
    assert status == 200, text
    assert text.startswith("stack-gateway: ok: authz-broker: authz-broker: ok: version 0.2.0, "
                           "policy bp-1, tokens enforced, ledger verifies ("), text
    assert text.endswith(RELAY_OK), text
    reason = wait_light(stack, "green", "authz-broker: ok: version 0.2.0")
    assert "tokens enforced, ledger verifies" in reason


def test_broker_runs_as_its_own_user_under_docker_init(stack):
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["id", "-u"])
    assert (proc.returncode, proc.stdout.strip()) == (0, UID), proc
    proc = stack.exec(SERVICE, ["sh", "-c",
                                "for s in /proc/[0-9]*/stat; do read -r pid comm st ppid rest "
                                "2>/dev/null < \"$s\" || continue; u=$(awk '/^Uid:/ {print $2, "
                                "$3, $4, $5}' \"${s%stat}status\" 2>/dev/null); "
                                "[ -n \"$u\" ] || continue; echo \"$pid $ppid $comm $u\"; "
                                "done"])
    assert proc.returncode == 0, proc.stderr
    rows = {int(r.split()[0]): r.split() for r in proc.stdout.splitlines() if r.strip()}
    assert rows[1][2] == "(docker-init)", rows[1]
    gateway = [pid for pid, r in rows.items() if r[2] == "(stack-gateway)"]
    assert len(gateway) == 1 and rows[gateway[0]][1] == "1", rows
    # The kernel keeps 15 characters of the launcher's name, authz-broker-serve.
    child = [pid for pid, r in rows.items() if r[2] == "(authz-broker-se)"]
    assert len(child) == 1 and rows[child[0]][1] == str(gateway[0]), rows
    assert {tuple(r[3:]) for r in rows.values()} == {(UID,) * 4}, rows
    assert inspect(stack, SERVICE, "{{json .HostConfig.Init}}") == "true"


def test_broker_sees_only_its_own_secrets_and_the_gateway_only_its_copy(stack):
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["ls", "-A", "/secrets"])
    assert (proc.returncode, proc.stdout.split()) == (0, ["authz-broker"]), proc
    proc = stack.exec(SERVICE, ["ls", "-A", "/secrets/authz-broker"])
    assert proc.stdout.split() == ["node-seed", "operator-token", "pep-token"], proc.stdout
    gw = stack.exec("a2a-gateway", ["ls", "-A", "/secrets/a2a-gateway"])
    assert gw.stdout.split() == ["api-key", "authz-broker-pep-token", "event-router-token"], \
        gw.stdout
    home = stack.exec("bphome", ["ls", "-A", "/secrets/bphome"])
    assert not [n for n in home.stdout.split() if n.startswith("authz-broker")], home.stdout


def test_broker_secrets_stay_out_of_view(stack):
    stack.wait_healthy()
    values = [secret(stack, n) for n in ("node-seed", "pep-token", "operator-token")]
    assert len(set(values)) == 3
    for container in (SERVICE, "a2a-gateway"):
        proc = stack.exec(container, ["sh", "-c",
                                      "for p in /proc/[0-9]*; do cat $p/cmdline $p/environ "
                                      "2>/dev/null; echo; done"])
        assert proc.returncode == 0 and proc.stdout.strip(), proc.stderr
        for value in values:
            assert value not in proc.stdout, f"an authz-broker secret is in {container}'s argv/environ"
    # Nothing of the key or the token list is left on the broker's /tmp.
    tmp = stack.exec(SERVICE, ["sh", "-c", "ls -A /tmp"])
    assert tmp.stdout.strip() == "", tmp.stdout
    config = stack.compose("config", "--format", "json", check=True).stdout
    logs = stack.logs()
    for value in values:
        assert value not in logs and value not in config


def test_the_gateway_pins_the_broker_s_published_node_id(stack):
    """a2a-gateway's /aab is the broker's public directory, read-only: the node id there is
    the one the broker's /health reports, and the gateway cannot write it."""
    stack.wait_healthy()
    node = broker_health(stack)["node_id"]
    assert DID_KEY.fullmatch(node), node
    proc = stack.exec("a2a-gateway", ["sh", "-c", "ls -A /aab; cat /aab/node-id"])
    assert proc.stdout.split() == ["node-id", node], proc.stdout
    write = stack.exec("a2a-gateway", ["sh", "-c", "echo x > /aab/node-id"])
    assert write.returncode != 0 and "Read-only file system" in write.stderr, write


DECIDE = r"""
import asyncio, base64, json, os, subprocess, sys
sys.path.insert(0, "/opt/bp/a2a-gateway")
token = subprocess.run(["/opt/bp/lib/secret", "a2a-gateway", "authz-broker-pep-token"],
                       capture_output=True, text=True, check=True).stdout.strip()
os.environ.update(AAB_URL="http://authz-broker:8180", AAB_REQUIRED="1", AAB_PEP_TOKEN=token,
                  AAB_NODE_ID=open("/aab/node-id").read().strip())
token = ""
from src import authz
principal = {"agent_class": "bp-test-unenrolled", "agent_version": "sha256:" + "0" * 64,
             "agent_instance": "bp-test-1",
             "identity": {"scheme": "did", "subject": "did:key:z6MkhaXgBZDvotDkL5257faiztiGiC2QtKLGpbnnEGta2doK",
                          "proof": "not-a-proof"}}
headers = {"x-aab-principal": base64.urlsafe_b64encode(json.dumps(principal).encode()).decode()}
try:
    asyncio.run(authz.authorize_invoke(headers, "reviewer", "internal"))
    print(json.dumps({"allowed": True}))
except authz.AuthzDenied as exc:
    print(json.dumps({"status": exc.status, "body": exc.body}))
"""


def test_the_gateway_s_own_authorization_verifies_a_broker_decision(stack):
    """The end to end of the AAB release: a2a-gateway v1.2.17's own src/authz.py, in its own
    container, with the settings its launcher sets (pep token from its copy, node id from
    /aab), asks the broker through its relay. An unenrolled class is denied, and the denial
    is the broker's verified decision (a decision that failed verification, or an unreachable
    broker, would read differently), and it is in the ledger."""
    stack.wait_healthy()
    before = broker_health(stack)["ledger"]["seq"]
    proc = stack.exec("a2a-gateway", ["/opt/bp/a2a-gateway/venv/bin/python3", "-I", "-c", DECIDE])
    assert proc.returncode == 0, proc.stderr[-2000:]
    got = json.loads(proc.stdout.strip().splitlines()[-1])
    assert got.get("status") == 403, got
    assert got["body"]["decision"] == "deny", got
    assert got["body"]["reason"] != "decision failed verification", got
    assert got["body"]["decision_id"], got
    after = broker_health(stack)["ledger"]["seq"]
    assert after > before, (before, after)
    verify = stack.exec(SERVICE, [ADMIN, "verify-ledger"])
    assert verify.returncode == 0, verify.stderr
    result = json.loads(verify.stdout)
    assert result["ok"] is True and result["count"] == after, result


def test_admin_refuses_key_and_token_commands(stack):
    stack.wait_healthy()
    for command in ("init", "keygen", "token", "export"):
        proc = stack.exec(SERVICE, [ADMIN, command])
        assert proc.returncode == 2, (command, proc)


PEER_PROBE = """
import json, socket
out = {}
s = socket.create_connection(("authz-broker", 8180), timeout=5)
s.sendall(b"GET /health HTTP/1.0\\r\\n\\r\\n")
s.settimeout(5)
try:
    out["reply"] = s.recv(64).decode("latin-1")
except OSError as exc:
    out["reply"] = "error: " + exc.__class__.__name__
s.close()
try:
    socket.create_connection(("authz-broker", 8440), timeout=5).close()
    out["direct"] = "connected"
except OSError as exc:
    out["direct"] = exc.__class__.__name__
print(json.dumps(out))
"""


def test_broker_listens_on_loopback_and_only_its_peers_reach_it(stack):
    """8440 is bound to the container's loopback only; the relay answers a2a-gateway and
    bphome, and front (not on the list: no Caddy route reaches the broker) gets no answer."""
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["sh", "-c",
                                "awk 'NR > 1 && $4 == \"0A\" {print $2}' /proc/net/tcp /proc/net/tcp6"])
    listening = {a for a in proc.stdout.split() if not a.startswith("0B00007F:")}
    # 8440 = 0x20F8; the gateway's 8180 (1FF4) and 8099 (1FA3).
    assert "0100007F:20F8" in listening, listening
    assert {a.rsplit(":", 1)[1] for a in listening} == {"20F8", "1FF4", "1FA3"}, listening
    for peer in ("a2a-gateway", "bphome"):
        got = stack.exec(peer, ["/usr/bin/python3", "-I", "-c", PEER_PROBE])
        out = json.loads(got.stdout)
        assert out["reply"].startswith("HTTP/1."), (peer, out)
        assert out["direct"] == "ConnectionRefusedError", (peer, out)
    front = stack.exec("front", ["python3", "-I", "-c", PEER_PROBE])
    out = json.loads(front.stdout)
    assert out["reply"] == "", out
    assert "refused a connection from" in stack.logs(SERVICE)


def test_broker_light_red_when_frozen(stack):
    stack.wait_healthy()
    assert signal_service(stack, SERVICE, "STOP")
    try:
        reason = wait_light(stack, "red", "authz-broker: GET /health failed")
        assert reason.startswith("authz-broker: GET /health failed"), reason
        red = healthz_answer(LIGHTS, ("authz-broker",))[1]
        assert wait_for_body(stack, "/healthz", red) == red
    finally:
        assert signal_service(stack, SERVICE, "CONT")
    assert wait_for_body(stack, "/healthz", healthz_answer(LIGHTS)[1]) == healthz_answer(LIGHTS)[1]


CONSOLE_PROBE = r"""
import http.client, json, subprocess
token = subprocess.run(["/opt/bp/lib/secret", "authz-broker", "operator-token"],
                       capture_output=True, text=True, check=True).stdout.strip()
def call(method, path, body=None, auth=True):
    c = http.client.HTTPConnection("127.0.0.1", 8440, timeout=10)
    headers = {"Authorization": "Bearer " + token} if auth else {}
    if body is not None:
        headers["Content-Type"] = "application/json"
    c.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
    r = c.getresponse()
    data = r.read()
    return r.status, dict((k.lower(), v) for k, v in r.getheaders()), data
out = {}
for name in ("", "console.js", "console.css"):
    status, headers, data = call("GET", "/console/" + name, auth=False)
    out["/console/" + name] = {"status": status, "type": headers.get("content-type", ""),
                               "csp": headers.get("content-security-policy", ""),
                               "bytes": len(data), "title": b"<title>Authz Broker Console</title>" in data}
status, _, data = call("GET", "/v1/whoami")
out["whoami"] = {"status": status, "admin_writes": json.loads(data).get("admin_writes")}
status, _, data = call("POST", "/v1/agents", {"agent_class": "bp-test-console",
                                              "identity": "did:key:z6MkhaXgBZDvotDkL5257faiztiGiC2QtKLGpbnnEGta2doK"})
out["enroll"] = {"status": status, "body": data.decode()[:300]}
token = ""
print(json.dumps(out))
"""


def test_console_is_served_only_inside_and_admin_writes_are_off(stack):
    """v0.2.0's operator console: its files are in the image (served by the broker on its
    loopback port), the stack sets no AAB_ADMIN_WRITES so the API's write endpoints answer 403
    even to the operator token, and the owner's way in, authz-broker-admin, still reads.
    (That no route or peer outside a2a-gateway and bphome reaches the broker is
    test_broker_listens_on_loopback_and_only_its_peers_reach_it.)"""
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["/usr/bin/python3", "-I", "-c", CONSOLE_PROBE])
    assert proc.returncode == 0, proc.stderr[-2000:]
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    page = out["/console/"]
    assert (page["status"], page["title"]) == (200, True), out
    assert page["type"].startswith("text/html") and "default-src 'self'" in page["csp"], out
    for name, kind in (("console.js", "text/javascript"), ("console.css", "text/css")):
        got = out["/console/" + name]
        assert got["status"] == 200 and got["type"].startswith(kind) and got["bytes"] > 1000, out
    assert out["whoami"] == {"status": 200, "admin_writes": False}, out
    assert out["enroll"]["status"] == 403, out
    assert "admin writes are disabled" in out["enroll"]["body"], out
    env = inspect(stack, SERVICE, "{{json .Config.Env}}")
    assert "AAB_ADMIN_WRITES" not in env, env
    for command in (["escalations"], ["feed"]):
        got = stack.exec(SERVICE, [ADMIN, *command])
        assert got.returncode == 0, (command, got.stderr[-1000:])
