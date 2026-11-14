"""Task 1.5 (Revision 2/3): event-router in -python-services under s6, behind -front.

event-router runs non-root under s6-overlay on 127.0.0.1:8085 inside
-python-services, with its token from the secret -init wrote and its database
on the event-router-data volume. -front (Caddy, :8080) routes
/api/event-router/* to it through the container's stack-gateway, which accepts
only the front container; since Task 1.7, /healthz is the whole stack's answer
from the home app's lights, which read -python-services' per-service checks. The token is read only into this process's memory and is
never printed: assertion messages carry statuses and bodies, never headers.
"""

from __future__ import annotations

import json
import time
import uuid

import pytest

from compose_harness import HarnessError

pytestmark = pytest.mark.container

SECRET = "/opt/bp/lib/secret"
S6_SVC = "/command/s6-svc"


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
    assert health["version"] == "1.1.3", health  # components.lock tag v1.1.3
    assert health["taxonomy_loaded"] is True and health["routes_loaded"] is True, health
    status, body = stack.http("/healthz")
    assert (status, body) == (200, "healthz: ok: 7 of 7 services healthy\n")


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
    db = stack.exec("python-services", ["sh", "-c", "stat -c '%u %s' /data/event-router/dlq.sqlite"])
    assert db.returncode == 0, db.stderr
    uid, size = db.stdout.split()
    assert uid == "7100" and int(size) > 0, db.stdout

    assert token not in stack.logs(), "the event-router token appears in the stack's logs"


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


def test_front_healthz_follows_python_services_check(stack):
    """/healthz is the function-level check, not "the front door is up": stopping
    event-router inside -python-services turns it 503 with the reason (from the
    home app's lights since Task 1.7), and starting it again turns it back to 200."""
    stack.wait_healthy()
    down = stack.exec("python-services", [S6_SVC, "-wD", "-T", "20000", "-d",
                                          "/run/service/event-router"])
    assert down.returncode == 0, down.stderr
    body = wait_for(stack, "/healthz", 503)
    lines = body.splitlines()
    assert lines[0].startswith("healthz: 5 of 7 services healthy; not healthy: "), body
    assert any(line.startswith("event-router: down: event-router: GET /health failed")
               for line in lines[1:]), body
    status, _ = stack.http("/api/event-router/health")
    assert status == 502, status
    up = stack.exec("python-services", [S6_SVC, "-u", "/run/service/event-router"])
    assert up.returncode == 0, up.stderr
    assert wait_for(stack, "/healthz", 200) == "healthz: ok: 7 of 7 services healthy\n"


SERVICES_FROM_FRONT = ("import http.client as h; c = h.HTTPConnection('python-services', 8099, "
                       "timeout=10); c.request('GET', '/healthz/services'); r = c.getresponse(); "
                       "print(r.status); print(r.read().decode())")


def services_report(stack) -> tuple[int, dict]:
    proc = stack.exec("front", ["python3", "-I", "-c", SERVICES_FROM_FRONT])
    assert proc.returncode == 0, proc.stderr
    status, body = proc.stdout.split("\n", 1)
    return int(status), json.loads(body)


def test_healthz_services_reports_each_service_from_front(stack):
    """Plan Revision 6, call 5: -front reads one entry per s6 service from the gateway;
    with event-router stopped, every service still has its own entry and reason."""
    stack.wait_healthy()
    status, report = services_report(stack)
    assert status == 200, report
    assert report["schema"] == "bp-service-health/1"
    assert [(s["name"], s["state"]) for s in report["services"]] == [
        ("event-router", "green"), ("stack-gateway", "green")], report
    assert report["services"][0]["reason"].startswith("event-router: ok: version 1.1.3"), report

    down = stack.exec("python-services", [S6_SVC, "-wD", "-T", "20000", "-d",
                                          "/run/service/event-router"])
    assert down.returncode == 0, down.stderr
    status, report = services_report(stack)
    assert status == 503, report
    by_name = {s["name"]: s for s in report["services"]}
    assert sorted(by_name) == ["event-router", "stack-gateway"], report
    assert by_name["event-router"]["state"] == "red"
    assert by_name["event-router"]["reason"].startswith("event-router: GET /health failed"), report
    # The gateway's own check goes through the relay to event-router, so it is red
    # too, with its own reason: the report did not stop at the first failure.
    assert by_name["stack-gateway"]["state"] == "red"
    assert by_name["stack-gateway"]["reason"].startswith("stack-gateway: the relay"), report

    up = stack.exec("python-services", [S6_SVC, "-u", "/run/service/event-router"])
    assert up.returncode == 0, up.stderr
    deadline = time.monotonic() + 60
    while (status := services_report(stack)[0]) != 200 and time.monotonic() < deadline:
        time.sleep(2)
    assert status == 200


def test_python_services_runs_non_root_under_s6(stack):
    stack.wait_healthy()
    proc = stack.exec("python-services", ["sh", "-c",
                                          "cat /proc/1/comm; for s in /proc/[0-9]*/status; do "
                                          "awk '/^Uid:/ {print $2, $3, $4, $5}' \"$s\" 2>/dev/null; "
                                          "done | sort -u"])
    assert proc.returncode == 0, proc.stderr
    comm, *uids = proc.stdout.split("\n")
    assert comm == "s6-svscan", proc.stdout
    assert [u for u in uids if u] == ["7100 7100 7100 7100"], proc.stdout
    procs = stack.exec("python-services", ["ps", "-o", "user,args"]).stdout
    assert "event-router-serve" in procs and "stack-gateway" in procs, procs


def test_event_router_listens_on_loopback_and_only_front_reaches_it(stack):
    stack.wait_healthy()
    # LISTEN sockets (st 0A) in python-services: 8085 (1F95) on 127.0.0.1 only.
    proc = stack.exec("python-services", ["sh", "-c", "awk '$4 == \"0A\" {print $2}' /proc/net/tcp"])
    listening = set(proc.stdout.split())
    assert "0100007F:1F95" in listening, listening
    assert not [a for a in listening if a.endswith(":1F95") and a != "0100007F:1F95"], listening

    probe = ('exec 3<>/dev/tcp/python-services/{port} || exit 7; '
             'printf "GET /health HTTP/1.0\\r\\n\\r\\n" >&3; timeout 5 head -c 12 <&3')
    # A store on the same network: 8085 refuses, the gateway closes without an answer.
    direct = stack.exec("qdrant", ["bash", "-c", probe.format(port=8085)])
    assert direct.returncode == 7 and "Connection refused" in direct.stderr, direct
    relayed = stack.exec("qdrant", ["bash", "-c", probe.format(port=8180)])
    assert relayed.stdout == "", relayed.stdout
    assert "refused a connection from" in stack.logs("python-services")
    # The front container is allowed.
    front = stack.exec("front", ["python3", "-I", "-c",
                                 "import http.client as h; c = h.HTTPConnection('python-services', "
                                 "8180, timeout=5); c.request('GET', '/health'); "
                                 "print(c.getresponse().status)"])
    assert front.stdout.strip() == "200", front


def test_token_not_in_any_argv_or_environment(stack):
    stack.wait_healthy()
    token = router_token(stack)
    proc = stack.exec("python-services", ["sh", "-c",
                                          "for p in /proc/[0-9]*; do cat $p/cmdline $p/environ "
                                          "2>/dev/null; echo; done"])
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip(), "read no process data"
    assert token not in proc.stdout, "the token is in a process argv or environment"
    inspect = stack.compose("config", "--format", "json", check=True).stdout
    assert token not in inspect
