"""Task 2.5, plan Revision 8: metrics-engine in its own container, behind -front.

metrics-engine v1.3.1 runs non-root on 127.0.0.1:8086 inside -metrics-engine, a container
of the -python-services image, as its own user 7103. Its gateway, stack-gateway, is the
entrypoint: it starts metrics-engine as its one child (Docker's own init is PID 1),
restarts it with backoff, and is the container's only listener (relay :8180, health
:8099), accepting only front (BP_GATEWAY_ALLOW). Its one secrets directory,
/secrets/metrics-engine (group 7012), holds the API token init generated and init's copy
of event-router's token, which its pull of the routing log sends to event-router's own
container through that container's gateway, event-router:8180 (which lets metrics-engine
through). Its SQLite store is the metrics-engine-data volume. -front routes
/api/metrics-engine/* to its relay (prefix stripped), except its own screen at
/api/metrics-engine/, which Caddy answers 404 (it loads Chart.js from a CDN). Its System
light comes from its own gateway's /healthz/services; the System view's task-outcomes
panel reads GET /api/outcomes?period=7d with bphome's copy of the API token.

The checks every service container gets (Revision 8, step B, call 10 f) are here for
metrics-engine: the health check passes and auth is enforced; `id -u` is the table's uid;
`ls /secrets` shows only its own directory; its loopback port refuses another container;
its relay answers front and closes on a container the allow-list does not name.

The tokens are read only into this process's memory and are never printed: assertion
messages carry statuses and bodies, never headers.
"""

from __future__ import annotations

import json
import re
import secrets
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from compose_harness import HarnessError, healthz_answer, signal_service

pytestmark = pytest.mark.container

SECRET = "/opt/bp/lib/secret"
SERVICE = "metrics-engine"
# images/python-services/rootfs/opt/bp/etc/services (Revision 8, call 2).
UID = "7103"
# images/init/rootfs/opt/bp/etc/secret-groups.
GID = "7012"
API = "/api/metrics-engine"
JSON = {"Content-Type": "application/json"}
CADDY_404 = (404, "Not found")
OK = re.compile(r"metrics-engine: ok: version 1\.3\.1, token enforced, outcomes readable "
                r"\(\d+ tasks? finished in 24 h\), pulling from event-router")
LIGHT = re.compile(r'<li class="light" data-light="metrics-engine" data-state="([a-z]+)">(.*?)</li>',
                   re.S)
PANEL = re.compile(r'<section class="panel outcomes" data-panel="outcomes"[^>]*>(.*?)</section>',
                   re.S)
WORD = re.compile(r'<span class="word" data-state="([a-z]+)">(.*?)</span>')
FIX = ('<span class="fix">Fix: Run docker compose logs metrics-engine to see why, then docker '
       'compose up -d metrics-engine</span>')
# A value from the shipped placeholder list (images/init/rootfs/opt/bp/etc/placeholders.txt).
PLACEHOLDER = "dev-secret-change-in-production"


def read_secret(stack, service: str, name: str) -> str:
    proc = stack.run("init", [service, name], entrypoint=SECRET)
    assert proc.returncode == 0, f"secret {service} {name} failed (stderr withheld)"
    value = proc.stdout.strip()
    assert len(value) >= 43, f"{service}/{name} is shorter than 43 characters"
    return value


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def agent_event(kind: str, cid: str) -> bytes:
    """An event of the stack's taxonomy (event-router config.example/taxonomy.yaml) that
    metrics-engine maps to a task event (app/ingest.py EVENT_TYPE_MAP)."""
    payload = ({"agent": "bp-test", "task": "count this task"} if kind == "dispatch"
               else {"agent": "bp-test", "duration_ms": 1200})
    return json.dumps({"category": "agent", "type": kind, "source": "bp-test",
                       "correlation_id": cid, "payload": payload}).encode()


def inspect(stack, service: str, fmt: str) -> str:
    cid = stack.compose("ps", "-aq", service, check=True).stdout.strip()
    proc = subprocess.run(["docker", "inspect", "-f", fmt, cid], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


HEALTH_FROM_FRONT = ("import http.client as h, sys; c = h.HTTPConnection('metrics-engine', "
                     "8099, timeout=10); c.request('GET', sys.argv[1]); r = c.getresponse(); "
                     "print(r.status); sys.stdout.write(r.read().decode())")
# The relay probe's line in the gateway's verdict (data/probe, step A review 1).
RELAY_OK = ("relay :8180 reaches metrics-engine (GET /health: HTTP 200, "
            "15-outcome-measurement)")


def gateway_health(stack, path: str) -> tuple[int, str]:
    """GET <path> on metrics-engine's health listener, from front (the one allowed peer)."""
    proc = stack.exec("front", ["python3", "-I", "-c", HEALTH_FROM_FRONT, path])
    assert proc.returncode == 0, proc.stderr
    status, body = proc.stdout.split("\n", 1)
    return int(status), body


def services_report(stack) -> tuple[int, dict]:
    status, body = gateway_health(stack, "/healthz/services")
    return status, json.loads(body)


def me_light(stack) -> tuple[str, str]:
    status, html = stack.http("/system")
    assert status == 200, status
    m = LIGHT.search(html)
    assert m, "no metrics-engine light on /system"
    return m.group(1), m.group(2)


def wait_light(stack, want: str, needle: str = "", timeout_s: float = 60) -> str:
    """The metrics-engine light's body once it is ``want`` and holds ``needle``."""
    deadline = time.monotonic() + timeout_s
    while True:
        state, body = me_light(stack)
        if state == want and needle in body:
            return body
        if time.monotonic() >= deadline:
            raise HarnessError(f"the metrics-engine light did not turn {want} with {needle!r} "
                               f"within {timeout_s}s; last: {state}")
        time.sleep(1)


# --- the health check, and auth through the front door ----------------------------------


def test_metrics_engine_health_check_passes(stack):
    """Call 10 f: Docker's health check of the container (the gateway self-check, a client
    of the gateway's one verdict, step A review 4) passes, and its gateway reports the one
    service green to front, with its pull from event-router's own container working (not
    degraded). The verdict's line shows that the relay reached THIS service: GET /health
    through :8180 answered with metrics-engine's own marker (data/probe)."""
    stack.wait_healthy()
    assert inspect(stack, SERVICE, "{{.State.Health.Status}}") == "healthy"
    last = json.loads(inspect(stack, SERVICE, "{{json .State.Health.Log}}"))[-1]
    assert (last["ExitCode"], last["Output"].strip()) == (
        0, "healthcheck: ok: metrics-engine stack-gateway"), last
    status, text = gateway_health(stack, "/healthz")
    assert status == 200, text
    m = re.fullmatch(r"stack-gateway: ok: metrics-engine: (.*); (relay .*)\n", text)
    assert m and OK.fullmatch(m.group(1)) and m.group(2) == RELAY_OK, text
    status, report = services_report(stack)
    assert status == 200, report
    assert report["schema"] == "bp-service-health/1"
    assert [(s["name"], s["state"], s["restarts"], s["last_exit"])
            for s in report["services"]] == [("metrics-engine", "green", 0, None)], report
    assert OK.fullmatch(report["services"][0]["reason"]), report


def test_metrics_engine_health_and_token_gate(stack):
    """Through the front door: /health answers without a token; every API route needs
    the token init generated (none or a wrong one is metrics-engine's 401); its own
    screen is Caddy's 404. Since the owner's ruling of 2026-11-19 all of it needs the
    admin's session first: without one, with the token or not, /health, the API and the
    backfill route are the sign-in gate's 302 /login."""
    stack.wait_healthy()
    token = read_secret(stack, "metrics-engine", "api-token")

    status, body = stack.request("GET", f"{API}/health")
    assert status == 200, f"/health: {status} {body[:200]}"
    health = json.loads(body)
    assert (health["service"], health["status"], health["version"]) == (
        "metrics-engine", "ok", "1.3.1"), health  # components.lock tag v1.3.1

    for headers in ({}, bearer(secrets.token_urlsafe(32))):
        status, body = stack.request("GET", f"{API}/api/outcomes?period=24h", headers)
        assert status == 401, f"outcomes without the token: {status} {body[:200]}"
        status, body = stack.request("POST", f"{API}/api/sync", headers, b"")
        assert status == 401, f"sync without the token: {status} {body[:200]}"
    status, body = stack.request("GET", f"{API}/api/outcomes?period=24h", bearer(token))
    assert status == 200, f"outcomes with the token: {status} {body[:300]}"
    assert json.loads(body)["completion_rate"]["metric"] == "completion_rate"
    # The backfill route is open in the component but off here (no HMAC secret).
    status, body = stack.request("POST", f"{API}/api/backfill/costs", JSON, b"{}")
    assert status == 503, f"backfill: {status} {body[:200]}"
    for headers in ({}, bearer(token)):
        for method, path in (("GET", "/health"), ("GET", "/api/outcomes?period=24h"),
                             ("POST", "/api/sync"), ("POST", "/api/backfill/costs"),
                             ("GET", "/")):
            status, got, body = stack.fetch(method, f"{API}{path}", {**JSON, **headers},
                                            b"{}" if method == "POST" else None, session=False)
            assert (status, dict(got).get("Location"), body) == (302, "/login", ""), \
                (method, path, sorted(headers), status)

    for path in ("/", "/?x=1"):
        got = stack.request("GET", f"{API}{path}")
        assert got == CADDY_404, f"GET {API}{path}: {got[0]} {got[1][:200]}"

    assert token not in stack.logs(), "the metrics-engine token appears in the stack's logs"


def test_event_reaches_metrics(stack):
    """The plan's test: a task's events, posted to event-router, reach metrics-engine's
    outcomes through its pull of the routing log (across containers, through event-router's
    gateway), and the System view's panel shows them as live figures."""
    stack.wait_healthy()
    router = read_secret(stack, "event-router", "token")
    token = read_secret(stack, "metrics-engine", "api-token")
    cid = f"bp-test-{uuid.uuid4().hex}"
    for kind in ("dispatch", "complete"):
        status, body = stack.request("POST", "/api/event-router/events/sync",
                                     {**JSON, **bearer(router)}, agent_event(kind, cid))
        assert status == 200, f"event-router {kind}: {status} {body[:300]}"
        # Stored in the routing log either way (app/main.py: 200 for both).
        assert json.loads(body).get("status") in ("routed", "no_handlers"), body[:300]

    # The pull runs every minute; POST /api/sync runs it now.
    status, body = stack.request("POST", f"{API}/api/sync", bearer(token), b"")
    assert status == 200, f"sync: {status} {body[:300]}"
    status, body = stack.request("GET", f"{API}/api/outcomes?period=24h", bearer(token))
    assert status == 200, f"outcomes: {status} {body[:300]}"
    rate = json.loads(body)["completion_rate"]
    assert rate["total"] >= 1 and rate["completed"] >= 1, rate

    deadline = time.monotonic() + 60
    while True:
        status, html = stack.http("/system")
        assert status == 200, status
        m = PANEL.search(html)
        assert m, "no outcomes panel on /system"
        word = WORD.search(m.group(1))
        if word and word.group(2) == "Live":
            break
        if time.monotonic() >= deadline:
            raise HarnessError(f"the outcomes panel did not read Live within 60 s; last: "
                               f"{word.group(2) if word else 'no word'}")
        time.sleep(2)
    finished = re.search(r"<dt>Tasks finished</dt><dd><b>(\d+)</b>", m.group(1))
    assert finished and int(finished.group(1)) >= 1, m.group(1)[:500]
    assert token not in html and router not in html


# --- its own user, its own secrets -----------------------------------------------------------


def test_metrics_engine_runs_as_its_own_user_under_docker_init(stack):
    """Calls 1 and 2: `id -u` is the table's 7103; PID 1 is Docker's init, the gateway is its
    child and metrics-engine the gateway's; every process is 7103, nothing of s6 runs, and
    its store is on its own volume, owned by that uid."""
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
    # The kernel keeps 15 characters of the script's name: metrics-engine-serve.
    child = [pid for pid, r in rows.items() if r[2] == "(metrics-engine-)"]
    assert len(child) == 1 and rows[child[0]][1] == str(gateway[0]), rows
    assert {tuple(r[3:]) for r in rows.values()} == {(UID,) * 4}, rows
    assert not [r for r in rows.values() if "s6" in r[2]], rows
    assert inspect(stack, SERVICE, "{{json .HostConfig.Init}}") == "true"
    store = stack.exec(SERVICE, ["stat", "-c", "%u %g %a", "/data/metrics-engine",
                                 "/data/metrics-engine/metrics.sqlite"])
    assert store.returncode == 0, store.stderr
    lines = store.stdout.splitlines()
    assert lines[0].split() == [UID, UID, "750"], lines
    assert lines[1].split()[:2] == [UID, UID], lines


def test_metrics_engine_sees_only_its_own_secrets(stack):
    """Call 5: exactly one /secrets/<own> per container. metrics-engine's holds its API token
    and init's copy of event-router's token, both 440 in group 7012 and read-only for the
    service; event-router's container sees only its own directory, and bphome (the home app's
    container) only its own, which holds the copy of the API token for the outcomes panel."""
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["ls", "-A", "/secrets"])
    assert (proc.returncode, proc.stdout.split()) == (0, ["metrics-engine"]), proc
    proc = stack.exec(SERVICE, ["ls", "-A", "/secrets/metrics-engine"])
    assert (proc.returncode, proc.stdout.split()) == (0, ["api-token", "event-router-token"]), \
        proc.stdout
    for name in ("api-token", "event-router-token"):
        meta = stack.exec(SERVICE, ["stat", "-c", "%a %g", f"/secrets/metrics-engine/{name}"])
        assert (meta.returncode, meta.stdout.split()) == (0, ["440", GID]), (name, meta)
        write = stack.exec(SERVICE, ["sh", "-c", f": > /secrets/metrics-engine/{name}"])
        assert write.returncode != 0, f"the service could write its {name} file"
    proc = stack.exec("event-router", ["ls", "-A", "/secrets"])
    assert (proc.returncode, proc.stdout.split()) == (0, ["event-router"]), proc
    # Milestone 3, slice S1: the home app is bphome's container; front mounts no secret.
    # W12c (2026-11-23): beside it, the step-up share it writes for compliance (docs/trust.md).
    proc = stack.exec("bphome", ["ls", "-A", "/secrets"])
    assert (proc.returncode, proc.stdout.split()) == (0, ["bphome", "step-up"]), proc
    for container in ("front", "bphome", "workspace", "project-state", "event-router"):
        proc = stack.exec(container, ["sh", "-c", "test -e /secrets/metrics-engine"])
        assert proc.returncode != 0, f"{container} mounts metrics-engine's secrets"
    # The copies equal their sources: read by init, compared here in memory only.
    assert read_secret(stack, "metrics-engine", "event-router-token") == \
        read_secret(stack, "event-router", "token"), "the router copy differs from its source"
    assert read_secret(stack, "bphome", "metrics-engine-api-token") == \
        read_secret(stack, "metrics-engine", "api-token"), "bphome's copy differs from its source"


def test_metrics_engine_tokens_not_in_any_argv_or_environment(stack):
    """The API token is set only inside the service's own process (the component reads
    it from os.environ on each request); neither it nor the router token is in any
    argv, any start environment, the compose configuration or a log."""
    stack.wait_healthy()
    token = read_secret(stack, "metrics-engine", "api-token")
    router = read_secret(stack, "event-router", "token")
    proc = stack.exec(SERVICE, ["sh", "-c",
                                "for p in /proc/[0-9]*; do cat $p/cmdline $p/environ "
                                "2>/dev/null; echo; done"])
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip(), "read no process data"
    assert token not in proc.stdout, "the API token is in a process argv or start environment"
    assert router not in proc.stdout, "the router token is in a process argv or start environment"
    config = stack.compose("config", "--format", "json", check=True).stdout
    assert token not in config and router not in config
    logs = stack.logs()
    assert token not in logs and router not in logs, "a token appears in the stack's logs"


# --- who reaches it, and whom it reaches ------------------------------------------------------


def test_metrics_engine_listens_on_loopback_and_only_front_reaches_it(stack):
    """Calls 3 and 4 (a) and (b): 8086 is bound to the container's loopback only, so no other
    container reaches it; the relay answers front, and a store on the same network gets no
    answer."""
    stack.wait_healthy()
    # LISTEN sockets (st 0A): 8086 (1F96) on 127.0.0.1 only; the gateway's 8180 and 8099.
    proc = stack.exec(SERVICE, ["sh", "-c",
                                "awk 'NR > 1 && $4 == \"0A\" {print $2}' /proc/net/tcp /proc/net/tcp6"])
    # Docker's own resolver on 127.0.0.11 (0B00007F, a random port) is left out.
    listening = {a for a in proc.stdout.split() if not a.startswith("0B00007F:")}
    assert "0100007F:1F96" in listening, listening
    assert not [a for a in listening if a.endswith(":1F96") and a != "0100007F:1F96"], listening
    assert {a.rsplit(":", 1)[1] for a in listening} == {"1F96", "1FF4", "1FA3"}, listening

    probe = ('exec 3<>/dev/tcp/metrics-engine/{port} || exit 7; '
             'printf "GET /health HTTP/1.0\\r\\n\\r\\n" >&3; timeout 5 head -c 12 <&3')
    direct = stack.exec("qdrant", ["bash", "-c", probe.format(port=8086)])
    assert direct.returncode == 7 and "Connection refused" in direct.stderr, direct
    relayed = stack.exec("qdrant", ["bash", "-c", probe.format(port=8180)])
    assert relayed.stdout == "", relayed.stdout
    assert "refused a connection from" in stack.logs(SERVICE)
    front = stack.exec("front", ["python3", "-I", "-c",
                                 "import http.client as h; c = h.HTTPConnection('metrics-engine', "
                                 "8180, timeout=5); c.request('GET', '/health'); "
                                 "print(c.getresponse().status)"])
    assert front.stdout.strip() == "200", front
    front_direct = stack.exec("front", ["python3", "-I", "-c",
                                        "import socket; socket.create_connection(('metrics-engine', "
                                        "8086), timeout=5)"])
    assert front_direct.returncode != 0 and "ConnectionRefusedError" in front_direct.stderr, \
        front_direct


PEER_PROBE = """
import json, socket
out = {}
s = socket.create_connection(("metrics-engine", 8180), timeout=5)
out["ip"] = s.getsockname()[0]
s.sendall(b"GET /health HTTP/1.0\\r\\n\\r\\n")
s.settimeout(5)
try:
    out["reply"] = s.recv(64).decode("latin-1")
except OSError as exc:
    out["reply"] = "error: " + exc.__class__.__name__
s.close()
try:
    socket.create_connection(("metrics-engine", 8086), timeout=5).close()
    out["direct"] = "connected"
except OSError as exc:
    out["direct"] = exc.__class__.__name__
print(json.dumps(out))
"""


def test_gateway_refuses_a_container_not_in_its_allow_list(stack):
    """Call 4 (b): a throwaway container on internal whose compose name is not in
    BP_GATEWAY_ALLOW gets no answer from the relay (the connection is closed), is refused on
    8086, and the gateway logs exactly one "refused" line for its address."""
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
    assert refused[0] == (f"stack-gateway: refused a connection from {out['ip']} (allowed: front, "
                          f"bphome and loopback)"), refused


ROUTER_PROBE = """
import http.client, json, socket
out = {}
c = http.client.HTTPConnection("event-router", 8180, timeout=5)
c.request("GET", "/health")
r = c.getresponse()
out["relay"] = [r.status, json.loads(r.read()).get("status")]
try:
    socket.create_connection(("event-router", 8085), timeout=5).close()
    out["direct"] = "connected"
except OSError as exc:
    out["direct"] = exc.__class__.__name__
s = socket.create_connection(("event-router", 8180), timeout=5)
out["ip"] = s.getsockname()[0]
s.close()
print(json.dumps(out))
"""


def test_metrics_engine_reaches_event_router_only_through_its_gateway(stack):
    """Calls 3 and 4 for the pull: from metrics-engine's container, event-router's gateway
    relay answers (event-router allows metrics-engine), event-router's own port is refused
    (bound to that container's loopback), and event-router's gateway never refuses
    metrics-engine's address."""
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["/usr/bin/python3", "-I", "-c", ROUTER_PROBE])
    assert proc.returncode == 0, proc.stderr[-1000:]
    out = json.loads(proc.stdout)
    assert out["relay"] == [200, "ok"], out
    assert out["direct"] == "ConnectionRefusedError", out
    assert not [line for line in stack.logs("event-router").splitlines()
                if re.search(rf"refused a connection from {re.escape(out['ip'])} ", line)]
    allow = inspect(stack, "event-router", "{{range .Config.Env}}{{println .}}{{end}}")
    # a2a-gateway is allowed too: its audit events (Task 2.7); and bphome, for the light:
    # the home app reads the gateway's health on :8099, and the one allow list covers both
    # listeners (compose.yaml, event-router, since the merge of Milestone 3).
    assert "BP_GATEWAY_ALLOW=front,bphome,a2a-gateway,metrics-engine,agent-economics" in allow.splitlines(), \
        allow


# --- restarts, a refused secret, and the light -------------------------------------------


def test_gateway_restarts_metrics_engine_and_reports_it(stack):
    """Call 3: metrics-engine killed inside its container is restarted by its gateway after
    1 s; the container itself is not restarted, /healthz/services keeps the restart count and
    the last exit, and the relay answers again."""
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
        assert time.monotonic() < deadline, f"metrics-engine did not come back: {report}"
        time.sleep(1)
    assert (entry["restarts"], entry["last_exit"]) == (1, "killed by signal 9 (SIGKILL)"), entry
    assert inspect(stack, SERVICE, "{{.State.StartedAt}}") == started, "the container restarted"
    assert inspect(stack, SERVICE, "{{.RestartCount}}") == "0"
    logs = stack.logs(SERVICE)
    assert "stack-gateway: metrics-engine killed by signal 9 (SIGKILL); restart 1 in 1 s" in logs
    assert stack.request("GET", f"{API}/health")[0] == 200


def test_placeholder_api_token_is_refused(stack):
    """A placeholder in metrics-engine's token file stops its start: the launcher reads
    the token through the secret helper, which refuses it, the gateway keeps restarting it
    with backoff, and the light turns red with the gateway's reason and the fix line."""
    stack.wait_healthy()
    put = stack.run("init", ["-c", "f=/secrets/metrics-engine/api-token && rm -f \"$f\" && "
                                   f"printf '%s\\n' '{PLACEHOLDER}' > \"$f\" && chgrp {GID} \"$f\" && "
                                   "chmod 0440 \"$f\""], entrypoint="/bin/sh")
    assert put.returncode == 0, put.stderr
    assert len(signal_service(stack, SERVICE, "KILL")) == 1

    want = ("metrics-engine-serve: the API token is not usable: secret: placeholder secret "
            "refused: metrics-engine/api-token")
    deadline = time.monotonic() + 60
    while want not in stack.logs(SERVICE):
        if time.monotonic() >= deadline:
            raise HarnessError("the launcher did not refuse the placeholder within 60 s")
        time.sleep(2)
    body = wait_light(stack, "red", "metrics-engine: not running: exited with code 1")
    assert FIX in body, body
    assert PLACEHOLDER not in stack.logs(), "the placeholder value appears in the logs"


def test_the_pull_reads_its_router_token_through_the_one_reader(stack):
    """Step A review 4: the component's pull reads its copy of event-router's token at
    every sync through /opt/bp/lib/secret (the launcher replaces its plain file read), so
    a copy others can read (0444) is refused at the next sync: POST /api/sync answers 503
    and the service log names the reader's reason, never the value. Back at init's 0440 the
    next sync works again."""
    stack.wait_healthy()
    token = read_secret(stack, "metrics-engine", "api-token")
    router = read_secret(stack, "event-router", "token")
    copy = "/secrets/metrics-engine/event-router-token"
    want = ("[ingest] POST /api/sync: metrics-engine-serve: its copy of event-router's token is "
            "not usable: secret: secret metrics-engine/event-router-token can be read or "
            "written by others (mode 0444); refused")
    chmod = stack.run("init", ["-c", f"chmod 0444 {copy}"], entrypoint="/bin/sh")
    assert chmod.returncode == 0, chmod.stderr
    try:
        status, body = stack.request("POST", f"{API}/api/sync", bearer(token), b"")
        assert status == 503, f"sync with a 0444 copy: {status} {body[:300]}"
        deadline = time.monotonic() + 30
        while want not in stack.logs(SERVICE):
            if time.monotonic() >= deadline:
                raise HarnessError("the pull did not refuse the 0444 copy with the reader's "
                                   "reason within 30 s")
            time.sleep(1)
    finally:
        chmod = stack.run("init", ["-c", f"chmod 0440 {copy}"], entrypoint="/bin/sh")
        assert chmod.returncode == 0, chmod.stderr
    status, body = stack.request("POST", f"{API}/api/sync", bearer(token), b"")
    assert status == 200, f"sync with the copy back at 0440: {status} {body[:300]}"
    logs = stack.logs()
    assert token not in logs and router not in logs, "a token appears in the stack's logs"


def test_home_shows_metrics_engine(stack):
    """Plan Revision 4/5 for Milestone 2, Revision 8 call 6: the System panel shows the Metrics
    engine light, green from its own container's gateway. With event-router frozen
    (SIGSTOP) it turns amber with the degraded text (it still serves its numbers but
    counts nothing new) while event-router's light is red. Frozen itself, it turns red with its check's
    reason and a fix line naming its container while event-router stays green; it turns
    green again once it runs again."""
    stack.wait_healthy()
    body = wait_light(stack, "green", "metrics-engine: ok: version 1.3.1")
    assert '<span class="name">Metrics engine</span>' in body, body

    assert signal_service(stack, "event-router", "STOP")
    try:
        body = wait_light(stack, "amber", "metrics-engine: degraded: version 1.3.1 serves its "
                                          "outcomes but cannot pull events")
        _, html = stack.http("/system")
        assert re.search(r'data-light="event-router" data-state="red"', html), "event-router"
    finally:
        assert signal_service(stack, "event-router", "CONT")
    wait_light(stack, "green", "pulling from event-router")

    assert signal_service(stack, SERVICE, "STOP")
    try:
        body = wait_light(stack, "red", "metrics-engine: GET /health failed")
        assert FIX in body, body
        _, html = stack.http("/system")
        assert re.search(r'data-light="event-router" data-state="green"', html), "event-router"
        # One line, names only (Milestone 3 spec, open call 10); the reason is on the light.
        status, text = stack.http("/healthz")
        assert (status, text) == healthz_answer(22, ("metrics-engine",)), text
    finally:
        assert signal_service(stack, SERVICE, "CONT")
    wait_light(stack, "green", "pulling from event-router")


def test_the_pid_table_names_metrics_engine():
    """signal_service finds the gateway's child by its command line, exactly what the run
    script's exec runs (checked in a throwaway container of the image)."""
    from compose_harness import REPO_ROOT, SERVICE_COMMANDS
    assert SERVICE_COMMANDS[SERVICE] == (
        "/opt/bp/metrics-engine/venv/bin/python3 -I /opt/bp/libexec/metrics-engine-serve")
    launcher = (REPO_ROOT / "images" / "python-services" / "rootfs" / "opt" / "bp" / "libexec"
                / "metrics-engine-serve")
    assert launcher.read_text().startswith("#!/opt/bp/metrics-engine/venv/bin/python3 -I\n")
    assert Path(SERVICE_COMMANDS[SERVICE].split()[2]).name == "metrics-engine-serve"
