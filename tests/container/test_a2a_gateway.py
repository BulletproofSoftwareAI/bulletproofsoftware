"""Task 2.7, plan Revision 8: a2a-gateway in its own container, behind -front.

a2a-gateway v1.4.1 (v1.4.0 for G6; v1.2.17 before) runs non-root (uid 7101, the services table's row) on 127.0.0.1:8100
inside -a2a-gateway, a container of the -python-services image. Its gateway,
stack-gateway, is the entrypoint: it starts a2a-gateway as its one child (Docker's own
init is PID 1), restarts it with backoff, and is the container's only listener (relay
:8180, health :8099), accepting only the peers BP_GATEWAY_ALLOW names (front). Its one
secrets directory, /secrets/a2a-gateway (group 7008), holds the API key init generated
and init's copy of event-router's token, which the gateway sends with its audit events
to event-router's own container (http://event-router:8180/events; event-router's
allow-list names a2a-gateway). The stack's registry lists no agent until Milestone 4
(build/components/a2a-gateway.registry.yaml says why).

-front routes only the gateway's key-checked routes (/api/a2a-gateway/api/v1/agents,
.../api/v1/agents/<id>/invoke, .../api/v1/jobs/<id>, .../mcp), and only requests that
carry X-API-Key, to a2a-gateway:8180. Every other path under the prefix, the gateway's
key-free /health and agent card included, is Caddy's own 404. Its System light ("Agent
gateway") comes from its own gateway's /healthz/services, inside the stack.

The checks every service container gets (Revision 8, step B, call 10 f) are here for
a2a-gateway: the health check passes and auth is enforced; `id -u` is the table's uid;
`ls /secrets` shows only its own directory; its loopback port refuses another container;
its relay answers front and closes on a container the allow-list does not name.

Secrets are read only into this process's memory and are never printed: assertion
messages carry statuses and bodies, never headers.
"""

from __future__ import annotations

import json
import re
import secrets
import subprocess
import time
import uuid

import pytest

from compose_harness import HarnessError, healthz_answer, signal_service

pytestmark = pytest.mark.container

SECRET = "/opt/bp/lib/secret"
SERVICE = "a2a-gateway"
# images/python-services/rootfs/opt/bp/etc/services (Revision 8, call 2).
UID = "7101"
# secret-groups (the shared allocation table).
GID = "7008"
API = "/api/a2a-gateway"
JSON = {"Content-Type": "application/json"}
LIGHT = re.compile(r'<li class="light" data-light="a2a-gateway" data-state="([a-z]+)">(.*?)</li>',
                   re.S)
# Caddy's own answers (images/front/rootfs/etc/caddy/Caddyfile): no gateway data in them.
CADDY_404 = (404, "Not found")
CADDY_401 = (401, "missing X-API-Key")
OK = "a2a-gateway: ok: version 1.4.1, API key enforced, 0 agents registered"


def read_secret(stack, service: str, name: str) -> str:
    proc = stack.run("init", [service, name], entrypoint=SECRET)
    assert proc.returncode == 0, f"secret {service} {name} failed (stderr withheld)"
    value = proc.stdout.strip()
    assert len(value) >= 43, f"the {service} {name} secret is shorter than 43 characters"
    return value


def gateway_key(stack) -> str:
    return read_secret(stack, "a2a-gateway", "api-key")


def inspect(stack, service: str, fmt: str) -> str:
    cid = stack.compose("ps", "-aq", service, check=True).stdout.strip()
    proc = subprocess.run(["docker", "inspect", "-f", fmt, cid], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


HEALTH_FROM_FRONT = ("import http.client as h, sys; c = h.HTTPConnection('a2a-gateway', 8099, "
                     "timeout=10); c.request('GET', sys.argv[1]); r = c.getresponse(); "
                     "print(r.status); sys.stdout.write(r.read().decode())")


def gateway_health(stack, path: str) -> tuple[int, str]:
    """GET <path> on a2a-gateway's health listener, from front (an allowed peer)."""
    proc = stack.exec("front", ["python3", "-I", "-c", HEALTH_FROM_FRONT, path])
    assert proc.returncode == 0, proc.stderr
    status, body = proc.stdout.split("\n", 1)
    return int(status), body


def services_report(stack) -> tuple[int, dict]:
    status, body = gateway_health(stack, "/healthz/services")
    return status, json.loads(body)


# --- the health check, and auth through the front door ----------------------------------


def test_a2a_gateway_health_check_passes(stack):
    """Call 10 f: Docker's health check of the container (the gateway self-check, a client
    of the gateway's one verdict, step A review 4) passes, and its gateway reports the one
    service green to front. The verdict's line shows that the relay reached THIS service:
    GET /health through :8180 answered with a2a-gateway's own marker (data/probe)."""
    stack.wait_healthy()
    assert inspect(stack, SERVICE, "{{.State.Health.Status}}") == "healthy"
    last = json.loads(inspect(stack, SERVICE, "{{json .State.Health.Log}}"))[-1]
    assert (last["ExitCode"], last["Output"].strip()) == (
        0, "healthcheck: ok: a2a-gateway stack-gateway"), last
    assert gateway_health(stack, "/healthz") == (
        200, f"stack-gateway: ok: a2a-gateway: {OK}; relay :8180 reaches a2a-gateway (GET "
             f"/health: HTTP 200, agent_count)\n")
    status, report = services_report(stack)
    assert status == 200, report
    assert report["schema"] == "bp-service-health/1"
    assert [(s["name"], s["state"], s["reason"], s["restarts"], s["last_exit"])
            for s in report["services"]] == [("a2a-gateway", "green", OK, 0, None)], report


def test_a2a_authenticated_route(stack):
    """The plan's test: through the front door, discovery and invocation need the key
    init generated; no key is Caddy's 401, a wrong key the gateway's 403."""
    stack.wait_healthy()
    key = gateway_key(stack)

    status, body = stack.request("GET", f"{API}/api/v1/agents")
    assert (status, body) == CADDY_401, f"no key: {status} {body[:200]}"
    status, body = stack.request("GET", f"{API}/api/v1/agents",
                                 {"X-API-Key": secrets.token_urlsafe(32)})
    assert status == 403, f"wrong key: {status} {body[:200]}"
    invoke = json.dumps({"prompt": "hello", "caller_id": "bp-test"}).encode()
    status, body = stack.request("POST", f"{API}/api/v1/agents/example-reviewer/invoke", JSON,
                                 invoke)
    assert (status, body) == CADDY_401, f"invoke without a key: {status} {body[:200]}"

    good = {"X-API-Key": key}
    status, body = stack.request("GET", f"{API}/api/v1/agents", good)
    assert status == 200, f"with the key: {status} {body[:300]}"
    assert json.loads(body) == {"agents": [], "count": 0}
    # The component's example agents are not shipped: an invocation finds no agent.
    status, body = stack.request("POST", f"{API}/api/v1/agents/example-reviewer/invoke",
                                 {**JSON, **good}, invoke)
    assert status == 404, f"invoke of an example agent: {status} {body[:300]}"
    assert (status, body) != CADDY_404, "the invocation did not reach the gateway"
    # The MCP bridge answers behind the same key, with no tool.
    rpc = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
    status, body = stack.request("POST", f"{API}/mcp", JSON, rpc)
    assert (status, body) == CADDY_401, f"MCP without a key: {status}"
    status, body = stack.request("POST", f"{API}/mcp", {**JSON, **good}, rpc)
    assert status == 200, f"MCP with the key: {status} {body[:300]}"
    assert json.loads(body)["result"]["tools"] == []

    assert key not in stack.logs(), "the a2a-gateway key appears in the stack's logs"


def test_a2a_gateway_answers_nothing_on_the_front_door_without_its_key(stack):
    """Review finding 2: an unauthenticated caller of the published port gets no
    gateway data on any path under the prefix, only Caddy's 404 or 401. A key, even
    the right one, does not open the key-free routes."""
    stack.wait_healthy()
    key = gateway_key(stack)
    unrouted = ("/health", "/.well-known/agent.json", "/anything", "/", "/docs", "/redoc",
                "/openapi.json", "/api/v1/agents/", "/api/v1/agents/a/b/invoke", "/mcp/",
                "/api/v1/jobs/..%2f..%2fhealth")
    for path in unrouted:
        for headers in ({}, {"X-API-Key": secrets.token_urlsafe(32)}, {"X-API-Key": key}):
            for method in ("GET", "POST"):
                got = stack.request(method, f"{API}{path}", headers)
                assert got == CADDY_404, f"{method} {path}: {got[0]} {got[1][:200]}"
    for method, path in (("GET", "/api/v1/agents"), ("POST", "/api/v1/agents/x/invoke"),
                         ("GET", "/api/v1/jobs/x"), ("POST", "/mcp")):
        got = stack.request(method, f"{API}{path}", JSON, b"{}")
        assert got == CADDY_401, f"{method} {path} without a key: {got[0]} {got[1][:200]}"


# --- its own user, its own secrets ---------------------------------------------------------


def test_a2a_gateway_runs_as_its_own_user_under_docker_init(stack):
    """Calls 1 and 2: `id -u` is the table's 7101; PID 1 is Docker's init, the gateway is its
    child and a2a-gateway the gateway's; every process is 7101, and nothing of s6 runs."""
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
    # The kernel keeps 15 characters of the script's name: a2a-gateway-serve.
    child = [pid for pid, r in rows.items() if r[2] == "(a2a-gateway-ser)"]
    assert len(child) == 1 and rows[child[0]][1] == str(gateway[0]), rows
    assert {tuple(r[3:]) for r in rows.values()} == {(UID,) * 4}, rows
    assert not [r for r in rows.values() if "s6" in r[2]], rows
    assert inspect(stack, SERVICE, "{{json .HostConfig.Init}}") == "true"


def test_a2a_gateway_sees_only_its_own_secrets(stack):
    """Call 5: exactly one /secrets/<own> per container. a2a-gateway's holds its key and
    init's copies of event-router's token and of authz-broker's pep token (the AAB
    release), all 440 in group 7008 and read-only for the service; event-router's
    container sees only its own directory, and neither front nor workspace mounts
    a2a-gateway's."""
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["ls", "-A", "/secrets"])
    assert (proc.returncode, proc.stdout.split()) == (0, ["a2a-gateway"]), proc
    proc = stack.exec(SERVICE, ["ls", "-A", "/secrets/a2a-gateway"])
    assert (proc.returncode, proc.stdout.split()) == \
        (0, ["api-key", "authz-broker-pep-token", "event-router-token"]), proc.stdout
    for name in ("api-key", "authz-broker-pep-token", "event-router-token"):
        meta = stack.exec(SERVICE, ["stat", "-c", "%a %g", f"/secrets/a2a-gateway/{name}"])
        assert (meta.returncode, meta.stdout.split()) == (0, ["440", GID]), (name, meta)
        write = stack.exec(SERVICE, ["sh", "-c", f": > /secrets/a2a-gateway/{name}"])
        assert write.returncode != 0, f"the service could write its {name} file"
    proc = stack.exec("event-router", ["ls", "-A", "/secrets"])
    assert (proc.returncode, proc.stdout.split()) == (0, ["event-router"]), proc
    for container in ("front", "bphome", "project-state", "event-router"):
        proc = stack.exec(container, ["sh", "-c", "test -e /secrets/a2a-gateway"])
        assert proc.returncode != 0, f"{container} mounts a2a-gateway's secrets"
    # The copies are event-router's token and authz-broker's pep token: read by init in
    # both directories, compared here in memory only.
    assert read_secret(stack, "a2a-gateway", "event-router-token") == \
        read_secret(stack, "event-router", "token"), "the copy differs from its source"
    assert read_secret(stack, "a2a-gateway", "authz-broker-pep-token") == \
        read_secret(stack, "authz-broker", "pep-token"), "the pep token copy differs from its source"


def test_a2a_key_and_token_not_in_any_argv_or_environment(stack):
    stack.wait_healthy()
    key = gateway_key(stack)
    token = read_secret(stack, "a2a-gateway", "event-router-token")
    proc = stack.exec(SERVICE, ["sh", "-c",
                                "for p in /proc/[0-9]*; do cat $p/cmdline $p/environ "
                                "2>/dev/null; echo; done"])
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip(), "read no process data"
    assert key not in proc.stdout, "the key is in a process argv or start environment"
    assert token not in proc.stdout, "the audit token is in a process argv or start environment"
    config = stack.compose("config", "--format", "json", check=True).stdout
    assert key not in config and token not in config
    logs = stack.logs()
    assert key not in logs and token not in logs, "a secret appears in the stack's logs"


# --- who reaches it, and whom it reaches ------------------------------------------------------


def test_a2a_gateway_listens_on_loopback_and_only_front_reaches_it(stack):
    """Calls 3 and 4 (a) and (b): 8100 is bound to the container's loopback only, so no other
    container reaches it; the relay answers front, and a store on the same network gets no
    answer."""
    stack.wait_healthy()
    # LISTEN sockets (st 0A): 8100 (1FA4) on 127.0.0.1 only; the gateway's 8180 and 8099.
    proc = stack.exec(SERVICE, ["sh", "-c",
                                "awk 'NR > 1 && $4 == \"0A\" {print $2}' /proc/net/tcp /proc/net/tcp6"])
    # Docker's own resolver on 127.0.0.11 (0B00007F, a random port) is put in the namespace
    # by Docker, not by this image, and is left out.
    listening = {a for a in proc.stdout.split() if not a.startswith("0B00007F:")}
    assert "0100007F:1FA4" in listening, listening
    assert not [a for a in listening if a.endswith(":1FA4") and a != "0100007F:1FA4"], listening
    assert {a.rsplit(":", 1)[1] for a in listening} == {"1FA4", "1FF4", "1FA3"}, listening

    probe = ('exec 3<>/dev/tcp/a2a-gateway/{port} || exit 7; '
             'printf "GET /health HTTP/1.0\\r\\n\\r\\n" >&3; timeout 5 head -c 12 <&3')
    direct = stack.exec("qdrant", ["bash", "-c", probe.format(port=8100)])
    assert direct.returncode == 7 and "Connection refused" in direct.stderr, direct
    relayed = stack.exec("qdrant", ["bash", "-c", probe.format(port=8180)])
    assert relayed.stdout == "", relayed.stdout
    assert "refused a connection from" in stack.logs(SERVICE)
    # Inside the stack the front container reaches the key-free /health through the relay
    # (bphome's light reads the gateway's /healthz/services, not this), and is refused on
    # 8100 like anyone.
    front = stack.exec("front", ["python3", "-I", "-c",
                                 "import http.client as h; c = h.HTTPConnection('a2a-gateway', "
                                 "8180, timeout=5); c.request('GET', '/health'); "
                                 "print(c.getresponse().status)"])
    assert front.stdout.strip() == "200", front
    front_direct = stack.exec("front", ["python3", "-I", "-c",
                                        "import socket; socket.create_connection(('a2a-gateway', "
                                        "8100), timeout=5)"])
    assert front_direct.returncode != 0 and "ConnectionRefusedError" in front_direct.stderr, \
        front_direct


PEER_PROBE = """
import json, socket
out = {}
s = socket.create_connection(("a2a-gateway", 8180), timeout=5)
out["ip"] = s.getsockname()[0]
s.sendall(b"GET /health HTTP/1.0\\r\\n\\r\\n")
s.settimeout(5)
try:
    out["reply"] = s.recv(64).decode("latin-1")
except OSError as exc:
    out["reply"] = "error: " + exc.__class__.__name__
s.close()
try:
    socket.create_connection(("a2a-gateway", 8100), timeout=5).close()
    out["direct"] = "connected"
except OSError as exc:
    out["direct"] = exc.__class__.__name__
print(json.dumps(out))
"""


def test_gateway_refuses_a_container_not_in_its_allow_list(stack):
    """Call 4 (b): a throwaway container on internal whose name is not in a2a-gateway's
    BP_GATEWAY_ALLOW gets no answer from the relay (the connection is closed), is refused on
    8100, and the gateway logs exactly one "refused" line for its address."""
    stack.wait_healthy()
    peer = f"{stack.project}-peer-{uuid.uuid4().hex[:8]}"
    cmd = ["docker", "run", "--rm", "-i", "--pull", "never", "--name", peer,
           "--network", f"{stack.project}_internal", "--read-only", "--cap-drop", "ALL",
           "--security-opt", "no-new-privileges:true", "--user", "7000:7000",
           "--entrypoint", "python3", stack.env["BP_INIT_IMAGE"], "-I", "-c", PEER_PROBE]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-1000:]
    out = json.loads(proc.stdout)
    assert out["reply"] == "", out
    assert out["direct"] == "ConnectionRefusedError", out
    refused = [line for line in stack.logs(SERVICE).splitlines()
               if re.search(rf"refused a connection from {re.escape(out['ip'])} ", line)]
    assert len(refused) == 1, refused
    # bphome, the home app's container, is allowed for the light (Milestone 3, slice S1); memory
    # for its signed agent-to-agent calls (plan task G5).
    assert refused[0] == (f"stack-gateway: refused a connection from {out['ip']} (allowed: front, "
                          f"bphome, memory and loopback)"), refused


# The component's own audit sender, run in a2a-gateway's container with the launcher's fixed
# sink (AUDIT_SINK, step A review 5) and init's copy of the token (read through the secret helper into this process
# only, as a2a-gateway-serve does). It prints the probe results and nothing secret.
AUDIT_PROBE = """
import asyncio, json, logging, os, re, socket, subprocess, sys
serve = open("/opt/bp/libexec/a2a-gateway-serve").read()
url = re.search(r'^AUDIT_SINK = "(\\S+)"$', serve, re.M).group(1)
os.environ["A2A_AUDIT_EVENT_ROUTER_URL"] = url
got = subprocess.run(["/opt/bp/lib/secret", "a2a-gateway", "event-router-token"],
                     capture_output=True, text=True, timeout=15)
if got.returncode != 0:
    print(json.dumps({"error": "secret helper exit %d" % got.returncode}))
    sys.exit(0)
os.environ["A2A_AUDIT_EVENT_ROUTER_TOKEN"] = got.stdout.strip()
logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
sys.path.insert(0, "/opt/bp/a2a-gateway")
from src import audit
asyncio.run(audit.emit_audit_event(category="agent.dispatch", event="invoke_start",
                                   agent_id="bp-test", caller_id="bp-test", job_id=sys.argv[1],
                                   trust_level="standard", extra={"channel": "rest"}))
try:
    socket.create_connection(("event-router", 8085), timeout=5).close()
    direct = "connected"
except OSError as exc:
    direct = exc.__class__.__name__
print(json.dumps({"url": url, "direct": direct}))
"""


def test_audit_events_reach_event_router_through_its_gateway(stack):
    """Calls 4 and 5: a2a-gateway's audit event, sent by the component's own code to the
    launcher's fixed sink (http://event-router:8180/events) and init's copy of the token, is
    accepted by event-router's gateway (its allow-list names a2a-gateway) and lands in
    event-router's routing log; event-router's 8085 refuses a2a-gateway like anyone."""
    stack.wait_healthy()
    cid = f"bp-test-{uuid.uuid4().hex}"
    proc = stack.exec(SERVICE, ["/opt/bp/a2a-gateway/venv/bin/python3", "-I", "-c", AUDIT_PROBE,
                                cid])
    assert proc.returncode == 0, proc.stderr[-1000:]
    out = json.loads(proc.stdout)
    assert out == {"url": "http://event-router:8180/events", "direct": "ConnectionRefusedError"}, out
    assert "audit emission" not in proc.stderr, proc.stderr[-1000:]
    router = {"X-Router-Token": read_secret(stack, "event-router", "token")}
    deadline = time.monotonic() + 30
    while True:
        status, body = stack.request("GET", f"/api/event-router/events?correlation_id={cid}",
                                     router)
        assert status == 200, f"routing log: {status}"
        log = json.loads(body)
        if log["count"]:
            break
        if time.monotonic() >= deadline:
            raise HarnessError(f"the audit event {cid} is not in event-router's routing log")
        time.sleep(1)
    assert log["count"] == 1 and log["events"][0]["correlation_id"] == cid, log
    assert str(log["events"][0]["category"]).startswith("external"), log
    # Not one refused line for a2a-gateway's address in event-router's gateway.
    ip = inspect(stack, SERVICE, "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}")
    assert ip, "a2a-gateway has no address on internal"
    assert not [line for line in stack.logs("event-router").splitlines()
                if f"refused a connection from {ip} " in line], \
        "event-router's gateway refused a2a-gateway"


# --- the gateway restarts it, and the light ---------------------------------------------------


def test_gateway_restarts_a2a_gateway_and_reports_it(stack):
    """Call 3: a2a-gateway killed inside its container is restarted by its gateway after 1 s;
    the container itself is not restarted, /healthz/services keeps the restart count and the
    last exit, and the relay answers again."""
    stack.wait_healthy()
    started = inspect(stack, SERVICE, "{{.State.StartedAt}}")
    killed = signal_service(stack, SERVICE, "KILL")
    assert len(killed) == 1, killed
    deadline = time.monotonic() + 90
    while True:
        status, report = services_report(stack)
        entry = report["services"][0]
        if status == 200 and entry["restarts"] >= 1:
            break
        assert time.monotonic() < deadline, f"a2a-gateway did not come back: {report}"
        time.sleep(1)
    assert (entry["restarts"], entry["last_exit"]) == (1, "killed by signal 9 (SIGKILL)"), entry
    assert inspect(stack, SERVICE, "{{.State.StartedAt}}") == started, "the container restarted"
    assert inspect(stack, SERVICE, "{{.RestartCount}}") == "0"
    logs = stack.logs(SERVICE)
    assert "stack-gateway: a2a-gateway killed by signal 9 (SIGKILL); restart 1 in 1 s" in logs
    status, _ = stack.request("GET", f"{API}/api/v1/agents", {"X-API-Key": gateway_key(stack)})
    assert status == 200, status


def a2a_light(stack) -> tuple[str, str]:
    status, html = stack.http("/system")
    assert status == 200, status
    m = LIGHT.search(html)
    assert m, "no a2a-gateway light on /system"
    return m.group(1), m.group(2)


def wait_light_state(stack, want: str, timeout_s: float = 60) -> str:
    deadline = time.monotonic() + timeout_s
    while True:
        state, body = a2a_light(stack)
        if state == want:
            return body
        if time.monotonic() >= deadline:
            raise HarnessError(f"the a2a-gateway light did not turn {want} within {timeout_s}s; "
                               f"last: {state}")
        time.sleep(1)


def test_home_shows_a2a_gateway(stack):
    """Plan Revision 4/5 for Milestone 2, Revision 8 call 6: the System panel shows the Agent
    gateway light, green from its own container's gateway. Frozen inside its container
    (SIGSTOP: it accepts and never answers, so its check times out) it turns red with that
    check's reason and a fix line naming its container, while event-router stays green; it
    turns green again once a2a-gateway runs again."""
    stack.wait_healthy()
    body = wait_light_state(stack, "green")
    assert '<span class="name">Agent gateway</span>' in body, body
    assert f'<span class="reason">{OK}</span>' in body, body
    assert signal_service(stack, SERVICE, "STOP")
    try:
        body = wait_light_state(stack, "red")
        assert '<span class="reason">a2a-gateway: GET /health failed' in body, body
        assert ('<span class="fix">Fix: Run docker compose logs a2a-gateway to see why, then '
                'docker compose up -d a2a-gateway</span>') in body, body
        status, html = stack.http("/system")
        assert re.search(r'data-light="event-router" data-state="green"', html), "event-router"
        # One line, the light's name and no reason (Milestone 3 spec, open call 10).
        status, text = stack.http("/healthz")
        assert (status, text) == healthz_answer(22, ("a2a-gateway",)), text
    finally:
        assert signal_service(stack, SERVICE, "CONT")
    wait_light_state(stack, "green")
