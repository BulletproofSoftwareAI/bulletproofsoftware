"""The AAB release (2026-12-09, for v1.0.4): authz-broker in its own container, and
a2a-gateway enforcing its decisions (v1.2.17 then, v1.4.0 since G6).

bulletproof-authz-broker v0.5.0 runs non-root on 127.0.0.1:8440 inside -authz-broker, a
container of the -python-services image, as its own user 7111 (the image's services table).
Its gateway, stack-gateway, is the entrypoint and the container's only listener (relay
:8180, health :8099), accepting only the peers BP_GATEWAY_ALLOW names: a2a-gateway (its
policy enforcement point), bphome (the light) and front (since the owner's decision DEC-17,
option (a): Caddy's read-only console route). Its node seed and its two tokens come from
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

import base64
import json
import os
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
# G6 added markdown-for-agents' (Page converter): 21.
LIGHTS = 22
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
    assert text.startswith("stack-gateway: ok: authz-broker: authz-broker: ok: version 0.5.0, "
                           "policy bp-1, tokens enforced, ledger verifies ("), text
    assert text.endswith(RELAY_OK), text
    reason = wait_light(stack, "green", "authz-broker: ok: version 0.5.0")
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
    assert proc.stdout.split() == ["console-token", "node-seed", "operator-token", "pep-token"], \
        proc.stdout
    gw = stack.exec("a2a-gateway", ["ls", "-A", "/secrets/a2a-gateway"])
    assert gw.stdout.split() == ["api-key", "authz-broker-pep-token", "event-router-token"], \
        gw.stdout
    home = stack.exec("bphome", ["ls", "-A", "/secrets/bphome"])
    assert not [n for n in home.stdout.split() if n.startswith("authz-broker")], home.stdout


def test_broker_secrets_stay_out_of_view(stack):
    stack.wait_healthy()
    values = [secret(stack, n) for n in ("node-seed", "pep-token", "operator-token", "console-token")]
    assert len(set(values)) == 4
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
    """The end to end of the AAB release: a2a-gateway's own src/authz.py (v1.4.0), in its own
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
    """8440 is bound to the container's loopback only; the relay answers a2a-gateway, bphome
    and (DEC-17, option (a): Caddy's read-only console route) front, and a container the list
    does not name, runtime-security, gets no answer."""
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["sh", "-c",
                                "awk 'NR > 1 && $4 == \"0A\" {print $2}' /proc/net/tcp /proc/net/tcp6"])
    listening = {a for a in proc.stdout.split() if not a.startswith("0B00007F:")}
    # 8440 = 0x20F8; the gateway's 8180 (1FF4) and 8099 (1FA3).
    assert "0100007F:20F8" in listening, listening
    assert {a.rsplit(":", 1)[1] for a in listening} == {"20F8", "1FF4", "1FA3"}, listening
    for peer, python in (("a2a-gateway", "/usr/bin/python3"), ("bphome", "/usr/bin/python3"),
                         ("front", "python3")):
        got = stack.exec(peer, [python, "-I", "-c", PEER_PROBE])
        out = json.loads(got.stdout)
        assert out["reply"].startswith("HTTP/1."), (peer, out)
        assert out["direct"] == "ConnectionRefusedError", (peer, out)
    other = stack.exec("runtime-security", ["/usr/bin/python3", "-I", "-c", PEER_PROBE])
    out = json.loads(other.stdout)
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


def test_console_is_served_inside_and_admin_writes_are_off(stack):
    """v0.2.0's operator console: its files are in the image (served by the broker on its
    loopback port), the stack pins AAB_ADMIN_WRITES to 0 (DEC-17, option (a)) so the API's
    write endpoints answer 403 even to the operator token, and the owner's way in,
    authz-broker-admin, still reads. (Which peers reach the broker is
    test_broker_listens_on_loopback_and_only_its_peers_reach_it; the front door's route,
    test_console_through_the_front_door_*.)"""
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
    env = json.loads(inspect(stack, SERVICE, "{{json .Config.Env}}"))
    assert [e for e in env if e.startswith("AAB_ADMIN_WRITES")] == ["AAB_ADMIN_WRITES=0"], env
    for command in (["escalations"], ["feed"]):
        got = stack.exec(SERVICE, [ADMIN, *command])
        assert got.returncode == 0, (command, got.stderr[-1000:])


# --- the console through the front door (the owner's decision DEC-17, option (a)) -----------

CONSOLE_TITLE = "<title>Authz Broker Console</title>"
WRITES_OFF = "admin writes are disabled on this node"
# Caddy's own answer to a write through the front door (Caddyfile route @authz).
READ_ONLY = "the console behind the front door is read-only"
READ_ONLY_CLI = "docker compose exec -T authz-broker /opt/bp/libexec/authz-broker-admin <aab command>"
# Inside the broker's container: the console token (auditor only) on the writes that
# AAB_ADMIN_WRITES=0 leaves role-gated, and on one it covers. Each is the broker's 403.
CONSOLE_WRITE_PROBE = r"""
import http.client, json, subprocess
token = subprocess.run(["/opt/bp/lib/secret", "authz-broker", "console-token"],
                       capture_output=True, text=True, check=True).stdout.strip()
out = {}
for path in ("/v1/freeze", "/v1/policy/reload", "/v1/agents", "/v1/tokens/owner/revoke",
             "/v1/federation/discover"):
    c = http.client.HTTPConnection("127.0.0.1", 8440, timeout=10)
    c.request("POST", path, body="{}", headers={"Authorization": "Bearer " + token,
                                                "Content-Type": "application/json"})
    r = c.getresponse()
    body = json.loads(r.read() or b"{}")
    out[path] = r.status if body.get("detail") == "token lacks the required role" else -r.status
token = ""
print(json.dumps(out))
"""
TEST_DID = "did:key:z6MkhaXgBZDvotDkL5257faiztiGiC2QtKLGpbnnEGta2doK"


def bearer(token: str, **more: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token, **more}


def test_console_through_the_front_door_needs_the_sign_in(stack):
    """Every /authz path, page and API alike, is asked /auth/check, the question every
    signed-in page is asked (security review G4, finding 1): signed out, the page, its files,
    the bare path and the API, with or without a valid broker token, are all the gate's 302
    /login, and nothing of the broker comes back. The site's root no longer reaches the broker:
    /health and /v1/* are the gate's, then the home app's 404. Signed in, the bare path is 308
    to the trailing slash, the page is the broker's console with its own strict CSP and this
    deployment's base path and credentials mode, its files load from under the prefix, and
    every answer is no-store and nosniff with no Set-Cookie."""
    stack.wait_healthy()
    token = secret(stack, "console-token")
    for path in ("/authz", "/authz/console", "/authz/console/", "/authz/console/console.js",
                 "/authz/console/kit.js", "/authz/health", "/authz/v1/whoami", "/authz/v1/policy"):
        for headers in ({}, bearer(token)):
            status, got, body = stack.fetch("GET", path, headers, session=False)
            assert (status, dict(got).get("Location")) == (302, "/login"), (path, status)
            assert CONSOLE_TITLE not in body and "node_id" not in body, path
    status, got, _ = stack.fetch("POST", "/authz/v1/console/signin",
                                 bearer(token, Origin=stack.origin()), b"{}", session=False)
    assert (status, dict(got).get("Location")) == (302, "/login"), status
    for path in ("/health", "/v1/whoami", "/v1/policy", "/v1/ledger/export"):
        status, got, body = stack.fetch("GET", path, bearer(token), session=False)
        assert (status, dict(got).get("Location")) == (302, "/login"), (path, status)
        status, body = stack.request("GET", path, bearer(token))
        assert status == 404 and "node_id" not in body and "policy_version" not in body, (path, status)

    for path in ("/authz", "/authz/", "/authz/console"):
        status, got, _ = stack.fetch("GET", path)
        assert (status, dict(got).get("Location")) == (308, "/authz/console/"), (path, status)
    status, headers, page = stack.fetch("GET", "/authz/console/")
    got = {k.lower(): v for k, v in headers}
    assert status == 200 and CONSOLE_TITLE in page, (status, page[:300])
    assert got["content-type"].startswith("text/html"), got
    assert "default-src 'self'" in got["content-security-policy"], got
    assert "frame-ancestors 'none'" in got["content-security-policy"], got
    assert (got["cache-control"], got["x-content-type-options"]) == ("no-store", "nosniff"), got
    assert "set-cookie" not in got, got
    assert '<meta name="bp-console-base" content="/authz">' in page, page[:600]
    assert '<meta name="bp-console-credentials" content="same-origin">' in page, page[:600]
    assert 'src="kit.js"' in page and 'src="console.js"' in page and 'href="console.css"' in page
    for name, kind in (("console.js", "text/javascript"), ("kit.js", "text/javascript"),
                       ("console.css", "text/css")):
        status, headers, body = stack.fetch("GET", "/authz/console/" + name)
        ctype = dict((k.lower(), v) for k, v in headers).get("content-type", "")
        assert status == 200 and ctype.startswith(kind) and len(body) > 1000, (name, status)
    # A dot segment is resolved before routing: this is /authz/v1/whoami, the broker's own 401
    # without a token, never the console's directory.
    assert stack.http("/authz/console/../v1/whoami")[0] == 401
    assert stack.http("/authz/console/a/b.js")[0] == 404
    # The Agent authorization page: the broker's light, green, its link is this route,
    # and it names the read-only console token, never the operator's.
    status, home = stack.http("/authorization")
    m = re.search(r'<section class="panel" data-panel="authz"[^>]*>(.*?)</section>',
                  home, re.S)
    assert status == 200 and m, status
    assert '<a class="action" href="/authz/console/"' in home, home[-1500:]
    assert '<span class="dot" data-state="green"' in m.group(1), m.group(1)[:500]
    assert "console token" in m.group(1) and "operator token" not in m.group(1), m.group(1)[:500]


def test_console_reads_through_the_front_door_need_the_sign_in_and_the_console_token(stack):
    """Signed in, the console's reads answer with the broker's read-only console token
    (auditor only, minted by init and never copied out of the broker's container but by the
    owner): who it is, and the views the console shows. Without a Bearer header, or with one
    the broker does not know, the broker itself refuses (401). Only the console's own read
    paths are relayed, matched exactly: the ledger export, the feed stream, a record id of two
    segments and an unknown path are Caddy's 404. Neither token is in bphome's or front's log."""
    stack.wait_healthy()
    token = secret(stack, "console-token")
    status, body = stack.request("GET", "/authz/v1/whoami", bearer(token))
    assert status == 200, (status, body[:300])
    me = json.loads(body)
    assert (me["roles"], me["admin_writes"], me["name"]) == (["auditor"], False, "console"), me
    for path in ("/authz/health", "/authz/v1/policy", "/authz/v1/stats", "/authz/v1/spend",
                 "/authz/v1/freezes", "/authz/v1/peps", "/authz/v1/tokens", "/authz/v1/feed",
                 "/authz/v1/ledger/verify", "/authz/v1/federation/quarantine"):
        status, headers, body = stack.fetch("GET", path, bearer(token))
        got = {k.lower(): v for k, v in headers}
        assert status == 200, (path, status, body[:200])
        assert (got["cache-control"], got["x-content-type-options"]) == ("no-store", "nosniff"), path
        assert "set-cookie" not in got, path
    # Escalations are not offered (the console token's role cannot read them anyway).
    for path in ("/authz/v1/escalations", "/authz/v1/escalations/esc_1", "/authz/v1/ledger/export", "/authz/v1/feed/stream", "/authz/v1/records/a/b",
                 "/authz/v1/escalations/", "/authz/v1/agents", "/authz/v1/nothing"):
        status, body = stack.request("GET", path, bearer(token))
        assert (status, body) == (404, "not found"), (path, status, body[:200])
    # The console's own limits pass; a larger one, two at once or no number is Caddy's 400.
    for query in ("feed?limit=500", "replay?agent_class=none&limit=1000"):
        assert stack.request("GET", "/authz/v1/" + query, bearer(token))[0] == 200, query
    for query in ("replay?limit=1001", "replay?limit=10000", "replay?%6Cimit=10000",
                  "replay?limit=5&limit=10000", "replay?limit=&limit=10000", "feed?limit=x"):
        status, body = stack.request("GET", "/authz/v1/" + query, bearer(token))
        assert (status, json.loads(body)) == (400, {"detail": "limit must be a number up to 1000"}), query
    # Past 10,000 parameters Caddy reads no limit, so a long query is refused whatever it holds.
    assert stack.request("GET", "/authz/v1/feed?limit=5&x=" + "a" * 2038, bearer(token))[0] == 200
    # The second one twenty times: the answer to a query of 20 KB must not depend on how its
    # packets arrive at the sign-in question.
    for query in ("limit=5&x=" + "a" * 2039, *["a&" * 10001 + "limit=10000"] * 20):
        status, body = stack.request("GET", "/authz/v1/replay?" + query, bearer(token))
        assert (status, json.loads(body)) == (
            414, {"detail": "the query is longer than 2048 bytes"}), len(query)
    assert stack.request("GET", "/authz/v1/whoami", {})[0] == 401
    assert stack.request("GET", "/authz/v1/whoami", bearer("x" * 43))[0] == 401
    # A sign-in record: Origin exactly this request's scheme (http here), host and port, and no
    # Sec-Fetch-Site but same-origin (round-2 review, N5).
    for extra in ({}, {"Sec-Fetch-Site": "same-origin"}):
        status, body = stack.request("POST", "/authz/v1/console/signin",
                                     bearer(token, Origin=stack.origin(), **extra,
                                            **{"Content-Type": "application/json"}), b"{}")
        assert status == 200 and json.loads(body)["roles"] == ["auditor"], (extra, status, body[:200])
    https = stack.origin().replace("http://", "https://", 1)
    for origin in ({"Origin": "http://evil.invalid"}, {"Origin": "null"}, {}, {"Origin": https},
                   {"Origin": stack.origin(), "Sec-Fetch-Site": "cross-site"},
                   {"Origin": stack.origin(), "Sec-Fetch-Site": "same-site"}):
        status, body = stack.request("POST", "/authz/v1/console/signin",
                                     {**bearer(token), "Content-Type": "application/json", **origin}, b"{}")
        # 400: the console's sign-in page shows its reason; it would read a 403 as a machine token.
        assert status == 400, (origin, status, body[:200])
        detail = json.loads(body)["detail"]
        assert detail.startswith("forbidden origin: ") and "proxy that ends TLS" in detail \
            and "docs/trust.md" in detail, (origin, body[:200])
    operator = secret(stack, "operator-token")
    for value in (token, operator):
        assert value not in stack.logs("bphome") and value not in stack.logs("front")


def test_console_paths_in_another_shape_are_refused_at_the_door(stack):
    """The same paths written another way, sent as they are (signed in, with the console token):
    an encoded slash or a dot segment is resolved before the route's lists are read, upper case
    is another path, HEAD and OPTIONS are not GET, and an Upgrade opens nothing."""
    stack.wait_healthy()
    token = bearer(secret(stack, "console-token"))
    same = {**token, "Origin": stack.origin()}
    upgrade = {"Connection": "Upgrade", "Upgrade": "websocket", "Sec-WebSocket-Version": "13",
               "Sec-WebSocket-Key": base64.b64encode(os.urandom(16)).decode()}
    for target in ("/authz/v1/ledger%2Fexport", "/authz/v1/records/a%2Fb",
                   "/authz/v1/records/..%2F..%2Fagents", "/authz/v1/records/%2e%2e/agents",
                   "/authz/v1/records/../agents", "/authz/v1/WHOAMI", "/AUTHZ/v1/whoami",
                   # And the other paths test_front_routes.py names as refused.
                   "/authz/console/../x", "/authz/v1/records/", "/authz/v1/policyx",
                   "/authz/v1/policy/propose", "/authz/v1/tokens/reload",
                   "/authz/v1/escalations/e1/approve"):
        status, _, body = stack.raw("GET", target, token, session=True)
        assert (status, body) == (404, "not found"), (target, status, body[:200])
    status, _, body = stack.raw("GET", "/authz/v1/feed/stream", {**token, **upgrade}, session=True)
    assert (status, body) == (404, "not found"), (status, body[:200])
    for method, target, headers in (
            ("POST", "/authz/v1%2Ffreeze", same), ("POST", "/authz/v1/console/SIGNIN", same),
            ("POST", "/authz/v1/console/../freeze", same), ("POST", "/authz/v1/freeze", {**same, **upgrade}),
            ("HEAD", "/authz/v1/whoami", token), ("HEAD", "/authz/console/", token),
            ("OPTIONS", "/authz/v1/whoami", token), ("OPTIONS", "/authz/v1/console/signin", same)):
        status, got, body = stack.raw(method, target, headers, session=True)
        assert (status, got["content-type"]) == (403, "application/json"), (method, target, status)
        if method != "HEAD":
            assert json.loads(body)["detail"] == READ_ONLY, (method, target, body[:200])


def test_console_writes_through_the_front_door_answer_403_with_the_cli(stack):
    """Read-only at the door, whatever the token (security review G4, finding 3): every
    method but GET, and every POST but the console's two sign-in records, is Caddy's own 403
    with the command line to use instead, so not even the owner's operator token changes
    anything through the front door; the policy, the freezes and the token list are unchanged.
    Inside the container the broker also refuses the console token every write (its role is
    auditor alone)."""
    stack.wait_healthy()
    operator = secret(stack, "operator-token")
    same = bearer(operator, Origin=stack.origin(), **{"Content-Type": "application/json"})
    reads = ("/authz/v1/policy", "/authz/v1/freezes", "/authz/v1/tokens")
    before = [json.loads(stack.request("GET", p, bearer(operator))[1]) for p in reads]
    enroll = json.dumps({"agent_class": "bp-test-console", "identity": TEST_DID}).encode()
    freeze = json.dumps({"agent_class": "bp-test-console", "reason": "front door test"}).encode()
    for path, body in (("/authz/v1/agents", enroll), ("/authz/v1/policy/propose/apply", b"{}"),
                       ("/authz/v1/freeze", freeze), ("/authz/v1/unfreeze", freeze),
                       ("/authz/v1/policy/reload", b"{}"), ("/authz/v1/tokens/reload", b"{}"),
                       ("/authz/v1/tokens/owner/revoke", b"{}"), ("/authz/v1/instances/release", b"{}"),
                       ("/authz/v1/escalations/e1/approve", b"{}"), ("/authz/v1/escalations/e1/reject", b"{}"),
                       ("/authz/v1/federation/discover", b"{}"), ("/authz/v1/decisions/verify", b"{}"),
                       ("/authz/v1/decide", b"{}")):
        status, headers, got = stack.fetch("POST", path, same, body)
        assert status == 403, (path, status, got[:200])
        assert dict((k.lower(), v) for k, v in headers)["content-type"] == "application/json", path
        assert json.loads(got) == {"detail": READ_ONLY, "cli": READ_ONLY_CLI}, got
    for method in ("PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"):
        assert stack.request(method, "/authz/v1/policy", same, b"{}")[0] == 403, method
    # The write refusal comes before the bare-path redirect, and the two record paths match
    # exactly (round-2 review, N4).
    for method, path in (("POST", "/authz"), ("POST", "/authz/console"), ("HEAD", "/authz/"),
                         ("POST", "/AUTHZ/v1/console/signin")):
        assert stack.request(method, path, same, b"{}")[0] in (403, 404), (method, path)
    # Caddy cleans a doubled slash and a dot segment before matching: these spellings are the
    # sign-in record itself, the one write allowed, never another.
    for path in ("/authz//v1/console/signin", "/authz/v1/freeze/../console/signin"):
        status, body = stack.request("POST", path, same, b"{}")
        assert status == 200 and "roles" in json.loads(body), (path, status, body[:200])
    # Sign-out checks the token before it reads the body: 401, never the body's 422.
    status, _ = stack.request("POST", "/authz/v1/console/signout",
                              {"Origin": stack.origin(), "Content-Type": "application/json"}, b"{x")
    assert status == 401, status
    # The old root routes are gone: a write there is the home app's, never the broker's.
    for path in ("/v1/agents", "/v1/policy/propose/apply", "/v1/freeze"):
        status, got = stack.request("POST", path, same, enroll)
        assert status in (404, 405) and WRITES_OFF not in got, (path, status, got[:200])
    after = [json.loads(stack.request("GET", p, bearer(operator))[1]) for p in reads]
    for path, old, new in zip(reads, before, after):
        if path.endswith("/tokens"):  # last use moves; who is listed, their roles and revocations do not
            old = [(t["name"], t["roles"], t.get("revoked")) for t in old["tokens"]]
            new = [(t["name"], t["roles"], t.get("revoked")) for t in new["tokens"]]
        assert old == new, f"a write through the front door changed {path}"
    proc = stack.exec(SERVICE, ["/usr/bin/python3", "-I", "-c", CONSOLE_WRITE_PROBE])
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert json.loads(proc.stdout.strip().splitlines()[-1]) == {
        "/v1/freeze": 403, "/v1/policy/reload": 403, "/v1/agents": 403,
        "/v1/tokens/owner/revoke": 403, "/v1/federation/discover": 403}
