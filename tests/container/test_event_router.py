"""Task 1.5 (Revision 2/3), plan Revision 8: event-router in its own container, behind -front.

event-router runs non-root on 127.0.0.1:8085 inside -event-router, a container of the
-python-services image. Its gateway, stack-gateway, is the entrypoint: it starts
event-router as its one child (Docker's own init is PID 1), restarts it with backoff, and is
the container's only listener (relay :8180, health :8099), accepting only the peers
BP_GATEWAY_ALLOW names (front; bphome, the home app's container, for the light; and
a2a-gateway). The token comes from the secret -init wrote and the
database is on the event-router-data volume. -front (Caddy, :8080) routes
/api/event-router/* to the relay; /healthz is the whole stack's answer from the home app's
lights, which read the gateway's /healthz/services. The token is read only into this
process's memory and is never printed: assertion messages carry statuses and bodies, never
headers.

The checks every service container gets (Revision 8, step B, call 10 f) are here for
event-router: the health check passes and auth is enforced; `id -u` is the table's uid;
`ls /secrets` shows only its own directory; its loopback port refuses another container; its
relay answers front and closes on a container the allow-list does not name.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from compose_harness import (EXPECTED_AMBER, EXPECTED_OUTSIDE_ABSENT,
                             REPO_ROOT, HarnessError, Stack, healthz_answer, signal_service,
                             up_args)

pytestmark = pytest.mark.container

SECRET = "/opt/bp/lib/secret"
SERVICE = "event-router"
# images/python-services/rootfs/opt/bp/etc/services (Revision 8, call 2).
UID = "7100"
# One light per long-running container, plus first-start (plan Revision 8, step A); Task 2.7
# added a2a-gateway's, Task 2.5 metrics-engine's, Task 2.10 docs-portal's, Task 2.8
# runtime-security's, Task 2.3 compliance's, Task 2.2 memory's and memory-dashboard's:
# 8 + 3 + 1 + 2 = 14. Milestone 3, slice S1 added bphome's (the home app's own container):
# 15; the merge of Milestone 3 the Ollama relay's (its own container): 16; Task 4.10
# egress's (Outbound proxy): 17. M4 slice S8 the exporter's own container's (Project state):
# 18; slice S9 moved the light "Workspace" to the terminal ("Terminal"), the same count. The
# user's Ollama light is not one of the stack's, and /healthz does not count it.
# The AAB release (2026-12-09) added authz-broker's (Agent authorization): 20.
# G6 added markdown-for-agents' (Page converter): 21.
# v1.0.8 added agent-economics' (Token use records): 22.
LIGHTS = 22


def router_token(stack) -> str:
    proc = stack.run("init", ["event-router", "token"], entrypoint=SECRET)
    assert proc.returncode == 0, "secret event-router token failed (stderr withheld)"
    token = proc.stdout.strip()
    assert len(token) >= 43, "the event-router token is shorter than 43 characters"
    return token


def event(correlation_id: str) -> bytes:
    return json.dumps({"category": "session", "type": "start", "source": "bp-test",
                       "payload": {"session_id": "bp-test", "working_directory": "/work"},
                       "correlation_id": correlation_id}).encode()


JSON = {"Content-Type": "application/json"}


def test_event_router_health(stack):
    stack.wait_healthy()
    status, body = stack.http("/api/event-router/health")
    assert status == 200, body
    health = json.loads(body)
    assert health["status"] == "ok", health
    assert health["version"] == "1.1.4", health  # components.lock tag v1.1.4
    assert health["taxonomy_loaded"] is True and health["routes_loaded"] is True, health
    status, body = stack.http("/healthz")
    assert (status, body) == healthz_answer(LIGHTS)


def test_event_router_requires_token(stack):
    stack.wait_healthy()
    token = router_token(stack)
    cid = f"bp-test-{uuid.uuid4().hex}"

    status, body = stack.request("POST", "/api/event-router/events/sync", JSON, event(cid))
    assert status == 401, f"no token: {status} {body[:200]}"
    wrong = {**JSON, "Authorization": "Bearer " + "x" * 43}
    status, body = stack.request("POST", "/api/event-router/events/sync", wrong, event(cid))
    assert status == 401, f"wrong token: {status} {body[:200]}"
    status, body = stack.request("GET", f"/api/event-router/events?correlation_id={cid}")
    assert status == 401, f"no token on the routing log: {status}"

    good = {**JSON, "Authorization": f"Bearer {token}"}
    status, body = stack.request("POST", "/api/event-router/events/sync", good, event(cid))
    assert status == 200, f"with the token: {status} {body[:300]}"
    routed = json.loads(body)
    assert routed["status"] == "routed" and routed["matched_rules"] == ["*"], routed

    # The event is in the routing log, which lives in the DLQ database on the volume.
    status, body = stack.request("GET", f"/api/event-router/events?correlation_id={cid}",
                                 {"X-Router-Token": token})
    assert status == 200, f"routing log with the token: {status}"
    log = json.loads(body)
    assert log["count"] == 1 and log["events"][0]["correlation_id"] == cid, log
    db = stack.exec(SERVICE, ["sh", "-c", "stat -c '%u %s' /data/event-router/dlq.sqlite"])
    assert db.returncode == 0, db.stderr
    uid, size = db.stdout.split()
    assert uid == UID and int(size) > 0, db.stdout

    assert token not in stack.logs(), "the event-router token appears in the stack's logs"


def wait_for_body(stack, path: str, want: str, timeout_s: float = 60) -> str:
    """GET PATH until its body is WANT (M4 slice S9: /healthz of a test stack is never 200, the
    terminal being amber by design, so the body tells the states apart)."""
    deadline = time.monotonic() + timeout_s
    last = ""
    while True:
        status, body = stack.http(path)
        if body == want:
            return body
        last = f"{status} {body.strip()[:200]}"
        if time.monotonic() >= deadline:
            raise HarnessError(f"GET {path} did not answer {want!r} within {timeout_s}s; last: {last}")
        time.sleep(2)


def wait_for(stack, path: str, want: int, timeout_s: float = 60) -> str:
    deadline = time.monotonic() + timeout_s
    last = ""
    while True:
        status, body = stack.http(path)
        if status == want:
            return body
        last = f"{status} {body.strip()[:200]}"
        if time.monotonic() >= deadline:
            raise HarnessError(f"GET {path} did not answer {want} within {timeout_s}s; last: {last}")
        time.sleep(2)


# Run in bphome's container, where the home app reads it (Milestone 3, slice S1).
SERVICES_FROM_HOME = ("import http.client as h; c = h.HTTPConnection('event-router', 8099, "
                       "timeout=10); c.request('GET', '/healthz/services'); r = c.getresponse(); "
                       "print(r.status); print(r.read().decode())")


def services_report(stack) -> tuple[int, dict]:
    proc = stack.exec("bphome", ["python3", "-I", "-c", SERVICES_FROM_HOME])
    assert proc.returncode == 0, proc.stderr
    status, body = proc.stdout.split("\n", 1)
    return int(status), json.loads(body)


def test_front_healthz_follows_the_event_router_check(stack):
    """/healthz is the function-level check, not "the front door is up": with event-router
    frozen inside its container (SIGSTOP: it accepts and never answers, so its own check times
    out) /healthz turns 503 and names it (one line, no reason: the route is open, Milestone 3
    spec open call 10; the reason is on the System page), and it turns back to
    200 once event-router runs again. The gateway, the container's PID 1 child, keeps
    answering throughout."""
    stack.wait_healthy()
    assert signal_service(stack, SERVICE, "STOP")
    try:
        # metrics-engine pulls its events from event-router, so its own check turns amber
        # (exit 2, "degraded") a moment after event-router stops answering: two lights are
        # not healthy, event-router down and metrics-engine degraded, besides the terminal,
        # amber by design in a test stack (M4 slice S9, healthz_answer), and nothing else.
        # Since Milestone 3 /healthz is one line, names only; the reasons are on the System page.
        want = healthz_answer(LIGHTS, ("event-router", "metrics-engine"))[1]
        body = wait_for_body(stack, "/healthz", want)
        assert body == want, body
        status, page = stack.http("/system")
        assert status == 200 and "event-router: GET /health failed" in page, page[-2000:]
        # The page shows the light's own reason (no "<name>: <word>: " prefix, which only the
        # old /healthz lines had): metrics-engine is amber, by its own degraded check line.
        me = re.search(r'<li class="light" data-light="metrics-engine" data-state="([a-z]+)">'
                       r'(.*?)</li>', page, re.S)
        assert me and me.group(1) == "amber", page[-2000:]
        reason = re.search(r'<span class="reason">([^<]*)</span>', me.group(2))
        assert reason and reason.group(1).startswith("metrics-engine: degraded: "), me.group(2)
        assert "event-router is not reachable" in reason.group(1), me.group(2)
        status, report = services_report(stack)
        assert status == 503 and report["services"][0]["state"] == "red", report
        assert report["services"][0]["restarts"] == 0, report
    finally:
        assert signal_service(stack, SERVICE, "CONT")
    assert wait_for_body(stack, "/healthz", healthz_answer(LIGHTS)[1]) == healthz_answer(LIGHTS)[1]


def test_healthz_services_reports_the_one_service_to_the_home_app(stack):
    """Plan Revision 8, call 3: the home app (in bphome's container since Milestone 3, slice
    S1) reads one entry, named after the container, from its gateway, with the restart
    count and the last exit."""
    stack.wait_healthy()
    status, report = services_report(stack)
    assert status == 200, report
    assert report["schema"] == "bp-service-health/1"
    assert [(s["name"], s["state"], s["restarts"], s["last_exit"])
            for s in report["services"]] == [("event-router", "green", 0, None)], report
    assert report["services"][0]["reason"].startswith("event-router: ok: version 1.1.4"), report


def test_gateway_restarts_event_router_and_reports_it(stack):
    """Call 3 (Task 2.11's in-container knowledge, no Docker socket): event-router killed
    inside its container is restarted by its gateway after 1 s; the container itself is not
    restarted, /healthz/services keeps the restart count and the last exit, and the relay
    answers again."""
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
        assert time.monotonic() < deadline, f"event-router did not come back: {report}"
        time.sleep(1)
    assert (entry["restarts"], entry["last_exit"]) == (1, "killed by signal 9 (SIGKILL)"), entry
    assert inspect(stack, SERVICE, "{{.State.StartedAt}}") == started, "the container restarted"
    assert inspect(stack, SERVICE, "{{.RestartCount}}") == "0"
    logs = stack.logs(SERVICE)
    assert "stack-gateway: event-router killed by signal 9 (SIGKILL); restart 1 in 1 s" in logs
    assert stack.http("/api/event-router/health")[0] == 200
    # SIGCONT is harmless to a running process: it only finds the restarted child's pid.
    again = signal_service(stack, SERVICE, "CONT")
    assert len(again) == 1 and again != killed, "the restarted child has a new pid"


def inspect(stack, service: str, fmt: str) -> str:
    cid = stack.compose("ps", "-aq", service, check=True).stdout.strip()
    proc = subprocess.run(["docker", "inspect", "-f", fmt, cid], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def test_event_router_runs_as_its_own_user_under_docker_init(stack):
    """Calls 1 and 2: PID 1 is Docker's init, the gateway is its child and event-router the
    gateway's; every process is the table's uid 7100, and nothing of s6 runs."""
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
    child = [pid for pid, r in rows.items() if r[2] == "(event-router-se)"]
    assert len(child) == 1 and rows[child[0]][1] == str(gateway[0]), rows
    # Every process of the container (exec'd ones too) is 7100, real, effective, saved, fs.
    assert {tuple(r[3:]) for r in rows.values()} == {(UID,) * 4}, rows
    assert not [r for r in rows.values() if "s6" in r[2]], rows
    assert inspect(stack, SERVICE, "{{json .HostConfig.Init}}") == "true"


def test_event_router_sees_only_its_own_secrets(stack):
    """Call 5: exactly one /secrets/<own> per container."""
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["ls", "-A", "/secrets"])
    assert (proc.returncode, proc.stdout.split()) == (0, ["event-router"]), proc
    proc = stack.exec(SERVICE, ["ls", "-A", "/secrets/event-router"])
    assert proc.returncode == 0 and proc.stdout.split() == ["token"], proc.stdout


PEER_PROBE = """
import json, socket
out = {}
s = socket.create_connection(("event-router", 8180), timeout=5)
out["ip"] = s.getsockname()[0]
s.sendall(b"GET /health HTTP/1.0\\r\\n\\r\\n")
s.settimeout(5)
try:
    out["reply"] = s.recv(64).decode("latin-1")
except OSError as exc:
    out["reply"] = "error: " + exc.__class__.__name__
s.close()
try:
    socket.create_connection(("event-router", 8085), timeout=5).close()
    out["direct"] = "connected"
except OSError as exc:
    out["direct"] = exc.__class__.__name__
print(json.dumps(out))
"""


def test_event_router_listens_on_loopback_and_only_front_reaches_it(stack):
    """Calls 3 and 4 (a) and (b): 8085 is bound to the container's loopback only, so no other
    container reaches it; the relay answers front, and a store on the same network gets no
    answer."""
    stack.wait_healthy()
    # LISTEN sockets (st 0A): 8085 (1F95) on 127.0.0.1 only; the gateway's 8180 and 8099.
    proc = stack.exec(SERVICE, ["sh", "-c",
                                "awk 'NR > 1 && $4 == \"0A\" {print $2}' /proc/net/tcp /proc/net/tcp6"])
    # Docker's own resolver on 127.0.0.11 (0B00007F, a random port) is put in the namespace
    # by Docker, not by this image, and is left out.
    listening = {a for a in proc.stdout.split() if not a.startswith("0B00007F:")}
    assert "0100007F:1F95" in listening, listening
    assert not [a for a in listening if a.endswith(":1F95") and a != "0100007F:1F95"], listening
    assert {a.rsplit(":", 1)[1] for a in listening} == {"1F95", "1FF4", "1FA3"}, listening

    probe = ('exec 3<>/dev/tcp/event-router/{port} || exit 7; '
             'printf "GET /health HTTP/1.0\\r\\n\\r\\n" >&3; timeout 5 head -c 12 <&3')
    direct = stack.exec("qdrant", ["bash", "-c", probe.format(port=8085)])
    assert direct.returncode == 7 and "Connection refused" in direct.stderr, direct
    relayed = stack.exec("qdrant", ["bash", "-c", probe.format(port=8180)])
    assert relayed.stdout == "", relayed.stdout
    assert "refused a connection from" in stack.logs(SERVICE)
    # The front container is allowed through the relay, and refused on 8085 like anyone.
    front = stack.exec("front", ["python3", "-I", "-c",
                                 "import http.client as h; c = h.HTTPConnection('event-router', "
                                 "8180, timeout=5); c.request('GET', '/health'); "
                                 "print(c.getresponse().status)"])
    assert front.stdout.strip() == "200", front
    front_direct = stack.exec("front", ["python3", "-I", "-c",
                                        "import socket; socket.create_connection(('event-router', "
                                        "8085), timeout=5)"])
    assert front_direct.returncode != 0 and "ConnectionRefusedError" in front_direct.stderr, \
        front_direct


def test_gateway_refuses_a_container_not_in_its_allow_list(stack):
    """Call 4 (b) and spec call 12: a throwaway container on internal whose compose name is
    not in BP_GATEWAY_ALLOW gets no answer from the relay (the connection is closed), is
    refused on 8085, and the gateway logs exactly one "refused" line for its address."""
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
    # a2a-gateway is allowed too: its audit events (Task 2.7, plan Revision 8, call 4);
    # metrics-engine: its pull of the routing log (Task 2.5, plan Revision 8, call 4);
    # bphome, the home app's container, for the light (Milestone 3, slice S1); and
    # agent-economics: each recorded estimate (v1.0.8).
    assert refused[0] == (f"stack-gateway: refused a connection from {out['ip']} (allowed: front, "
                          f"bphome, a2a-gateway, metrics-engine, agent-economics and loopback)"), refused


def test_token_not_in_any_argv_or_environment(stack):
    stack.wait_healthy()
    token = router_token(stack)
    proc = stack.exec(SERVICE, ["sh", "-c",
                                "for p in /proc/[0-9]*; do cat $p/cmdline $p/environ "
                                "2>/dev/null; echo; done"])
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip(), "read no process data"
    assert token not in proc.stdout, "the token is in a process argv or environment"
    inspect_out = stack.compose("config", "--format", "json", check=True).stdout
    assert token not in inspect_out


# Task 2.4 and Revision 9, open call 11 (a): no bridge from event-router to agent-economics is
# wired (event-router v1.1.3 cannot send a target its token from a file). Since v1.0.8 the
# service ships, and sends its events to event-router itself.
# Every variable through which the component's router, bridge or hook would reach
# metrics-engine, runtime-security or agent-economics (tests/unit/test_compose_config.py
# BRIDGE_VARIABLES).
BRIDGE_VARIABLES = {"METRICS_ENGINE_BASE_URL", "METRICS_BACKFILL_HMAC_SECRET",
                    "METRICS_BACKFILL_ENABLED", "RUNTIME_SECURITY_URL", "ECONOMICS_EVENTS_URL",
                    "ECONOMICS_TOKEN_PATH", "ECONOMICS_DSN", "EVENT_ROUTER_BASE_URL",
                    "DATA_PLANE_DSN", "N8N_BASE_URL", "CONDUCTOR_STATE_DIR"}
# Longer than the slowest repeating worker of event-router v1.1.3 (the DLQ retry, every 60 s;
# the config reload and the delayed dispatch run every 30 s), so a loop would log in it.
QUIET_WINDOW_S = 65
# The integrated release's 19 stack lights (LIGHTS): the services branch's 11, compliance's
# (Task 2.3), memory's and memory-dashboard's (Task 2.2), bphome's (Milestone 3, slice S1),
# the Ollama relay's (its own container since the merge of Milestone 3), egress's (Task 4.10)
# and project-state's (M4 slice S8: the exporter's own container; slice S9 made workspace the
# terminal's light), and since F3 memory-mcp's (memory's MCP server for the terminal). The
# page's twentieth, ollama, is not a stack light and /healthz does not count it. The AAB
# release (2026-12-09) adds authz-broker's ("Agent authorization"): 20 stack lights. G6 adds
# markdown-for-agents' ("Page converter"): 21; v1.0.8 agent-economics' ("Token use records"): 22.
SHIPPED_LIGHTS = {"first-start", "postgres", "qdrant", "valkey", "event-router", "a2a-gateway",
                  "authz-broker", "markdown-for-agents", "egress", "project-state", "runtime-security", "metrics-engine", "compliance",
                  "docs-portal", "memory", "memory-dashboard", "memory-mcp", "ollama-relay",
                  "workspace", "bphome", "front", "agent-economics"}
ANY_LIGHT = re.compile(r'<li class="light" data-light="([a-z0-9-]+)" data-state="([a-z]+)">')
# The app's own log format (app/main.py: "%(asctime)s %(levelname)s %(name)s %(message)s").
APP_ERROR = re.compile(r"^\S+ \S+ (?:ERROR|CRITICAL) ", re.M)


def cost_event(correlation_id: str) -> bytes:
    """agent-economics' own event (taxonomy cost.recorded), the one a bridge to it would carry."""
    return json.dumps({"category": "cost", "type": "recorded", "source": "bp-test",
                       "correlation_id": correlation_id,
                       "payload": {"agent_id": "bp-test", "session_id": "bp-test",
                                   "project_id": "bp-test", "cost_cents": 1, "model": "bp-test",
                                   "routed_tier": "bp-test"}}).encode()


def test_event_router_runs_without_the_economics_bridge(stack):
    """Open call 11 (a): ECONOMICS_EVENTS_URL stays unset, and so does every other bridge
    variable, in the container's configuration and in every process of it. event-router routes
    agent-economics' own event with no failure and puts nothing in the DLQ; over a window longer
    than its slowest repeating worker it logs no error, no traceback and no line about
    economics; and no light reads red or amber for a service that does not ship: the System
    view has exactly the shipped lights, all green, and Economics says it is not installed."""
    stack.wait_healthy()
    configured = {e.split("=", 1)[0] for e in json.loads(inspect(stack, SERVICE, "{{json .Config.Env}}"))}
    assert not configured & BRIDGE_VARIABLES, sorted(configured & BRIDGE_VARIABLES)
    proc = stack.exec(SERVICE, ["sh", "-c", "for p in /proc/[0-9]*; do tr '\\000' '\\n' "
                                            "< $p/environ 2>/dev/null; done"])
    assert proc.returncode == 0, proc.stderr
    names = {line.split("=", 1)[0] for line in proc.stdout.splitlines() if "=" in line}
    assert "BP_SERVICE" in names, "read no process environment"
    assert not names & BRIDGE_VARIABLES, sorted(names & BRIDGE_VARIABLES)

    # A few seconds early, for a Docker VM clock slightly behind the host's.
    since = str(int(time.time()) - 5)
    token = router_token(stack)
    auth = {**JSON, "Authorization": f"Bearer {token}"}
    cid = f"bp-test-{uuid.uuid4().hex}"
    status, body = stack.request("POST", "/api/event-router/events/sync", auth, cost_event(cid))
    assert status == 200, f"cost.recorded: {status} {body[:300]}"
    routed = json.loads(body)
    assert (routed["status"], routed["failures"]) == ("routed", 0), routed
    # Only the direct handlers run (routing-rules.yaml): no consumer was tried for economics.
    assert routed["matched_rules"] == ["*"] and routed["consumers_targeted"] == 1, routed

    time.sleep(QUIET_WINDOW_S)
    status, body = stack.request("GET", "/api/event-router/dlq", {"X-Router-Token": token})
    assert status == 200, f"dlq: {status} {body[:300]}"
    dlq = json.loads(body)
    assert dlq["pending"] == 0 and not [e for e in dlq["entries"]
                                        if e.get("correlation_id") == cid], dlq
    cid_of = stack.compose("ps", "-aq", SERVICE, check=True).stdout.strip()
    logs = subprocess.run(["docker", "logs", "--since", since, cid_of], capture_output=True,
                          text=True, timeout=60)
    assert logs.returncode == 0, logs.stderr[-500:]
    window = logs.stdout + logs.stderr
    # The log_event handler's own line for this event (app/main.py _dispatch_direct).
    assert f"Direct: cost recorded {cid}" in window, "the window does not hold this event"
    assert not APP_ERROR.findall(window), APP_ERROR.findall(window)[:5]
    assert "Traceback" not in window
    assert "economics" not in window.lower()
    assert token not in window

    status, html = stack.http("/system")
    assert status == 200, status
    lights = dict(ANY_LIGHT.findall(html))
    # F2 (2026-11-30, "Own stack, auto-joined"): Code hardener's light, outside the stack too,
    # is grey "Not installed" in a stack without it (EXPECTED_OUTSIDE_ABSENT).
    assert set(lights) == SHIPPED_LIGHTS | {"ollama", *EXPECTED_OUTSIDE_ABSENT} \
        and len(lights) == LIGHTS + 1 + len(EXPECTED_OUTSIDE_ABSENT), sorted(lights)
    # Since the merge of Milestone 3 the page also shows the user's Ollama (Task 3.5): this
    # stack is set up by seeding the admin record, so no address is stored and it reads amber,
    # "not set yet", and memory, which needs it (lights.NEEDS), reads amber with it; the
    # terminal is amber by design in a test stack (M4 slice S9, EXPECTED_AMBER). Every other
    # light is green.
    assert {name: state for name, state in lights.items() if state != "green"} == {
        "ollama": "amber", "memory": "amber", **{n: "amber" for n in EXPECTED_AMBER},
        **{n: "absent" for n in EXPECTED_OUTSIDE_ABSENT}}, lights
    status, html = stack.http("/economics")
    assert status == 200, status
    # Economics shows recorded data only (v1.0.8), whether an event has reached it yet or not.
    assert "sample data" not in html
    assert "Not installed in this build" not in html
    # The one amber mark is the bar's dot of all the lights (base.html), amber for the two
    # above; nothing on the page is red.
    assert 'data-state="red"' not in html, html[-2000:]
    assert html.count('data-state="amber"') == 1 and '<p class="health" data-state="amber">' in html
    assert stack.http("/healthz") == healthz_answer(LIGHTS)


def test_up_prints_one_line_per_container_and_names_the_orphan(stack_factory, tmp_path):
    """Spec calls 7 and 12, recorded for the README: what `docker compose up -d` prints for
    this stack, and what it prints while the old shared container (python-services, from
    before Revision 8) is still there as an orphan; `--remove-orphans` then removes it. A dev
    stack upgraded from before step A carries exactly such a container. The two outputs are
    printed (run with -rP to read them)."""
    stack = stack_factory(start=False)
    old = f"{stack.project}-python-services"
    override = tmp_path / "old-shared-container.json"
    override.write_text(json.dumps({"services": {"python-services": {
        "image": stack.env["BP_INIT_IMAGE"], "container_name": old, "user": "7000:7000",
        "entrypoint": ["/bin/sh", "-c", "exec sleep 600"], "read_only": True,
        "cap_drop": ["ALL"], "security_opt": ["no-new-privileges:true"], "network_mode": "none",
        "restart": "no"}}}))
    with_old = Stack(stack.project, extra_files=[override])
    with_old.compose(*up_args(["python-services"]), check=True)
    # The harness tears down `stack`, which has no override: its `down --remove-orphans`
    # removes the old container too, whatever happens below.
    first = stack.compose(*up_args())
    first_out = first.stdout + first.stderr
    assert first.returncode == 0, first_out
    assert old in first_out and "orphan" in first_out.lower(), first_out
    # A service the test config scales to 0 (compose.test.yaml's claude-install, Task 4.1) has
    # no container, so `up` names it nowhere; every other service has its line.
    services = stack.config()["services"]
    scaled_out = sorted(name for name, spec in services.items() if spec.get("scale") == 0)
    containers = sorted(name for name in services if name not in scaled_out)
    assert scaled_out == ["claude-install"], scaled_out
    for name in containers:
        assert f"{stack.project}-{name}" in first_out, (name, first_out)
    for name in scaled_out:
        assert f"{stack.project}-{name}" not in first_out, (name, first_out)
    second = stack.compose("up", "-d", "--no-build", "--pull", "never", "--remove-orphans")
    second_out = second.stdout + second.stderr
    assert second.returncode == 0, second_out
    left = subprocess.run(["docker", "ps", "-aq", "--filter", f"name=^/{old}$"],
                          capture_output=True, text=True, timeout=60).stdout.split()
    assert left == [], f"{old} is still there after --remove-orphans"
    stack.wait_healthy()
    third = stack.compose(*up_args())
    third_out = third.stdout + third.stderr
    assert third.returncode == 0 and "orphan" not in third_out.lower(), third_out
    per_container = {name: [line for line in third_out.splitlines()
                            if f"{stack.project}-{name}" in line]
                     for name in containers}
    print("--- docker compose up -d, with the old python-services container left over:")
    print(first_out.replace(stack.project, "bulletproofsoftware"))
    print("--- docker compose up -d --remove-orphans:")
    print(second_out.replace(stack.project, "bulletproofsoftware"))
    print("--- docker compose up -d on the running stack (lines per container: "
          + ", ".join(f"{n} {len(v)}" for n, v in per_container.items()) + "):")
    print(third_out.replace(stack.project, "bulletproofsoftware"))
    assert all(len(v) >= 1 for v in per_container.values()), per_container


def test_the_pid_table_names_a_running_service():
    """signal_service finds the gateway's child by its command line; the table must name
    every service the image ships, so a later service is not signalled by a guess."""
    from compose_harness import SERVICE_COMMANDS
    table = (REPO_ROOT / "images" / "python-services" / "rootfs" / "opt" / "bp" / "etc"
             / "services").read_text()
    shipped = {line.split()[0] for line in table.splitlines()
               if line.strip() and not line.startswith("#")}
    assert shipped <= set(SERVICE_COMMANDS), shipped - set(SERVICE_COMMANDS)
    assert Path(SERVICE_COMMANDS["event-router"].split()[2]).name == "event-router-serve"
