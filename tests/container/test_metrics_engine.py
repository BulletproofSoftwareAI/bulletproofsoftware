"""Task 2.5: metrics-engine in -python-services under s6, behind -front.

metrics-engine v1.3.0 runs non-root under s6-overlay on 127.0.0.1:8086 inside
-python-services, with the API token bulletproofsoftware-init generated in its own
secrets directory (/secrets/metrics-engine, group 7012), a copy of event-router's token
in the same directory for its pull of the routing log, and its SQLite store on the
metrics-engine-data volume. -front routes /api/metrics-engine/* to it through the
stack-gateway's relay on 8204 (prefix stripped), except its own screen at
/api/metrics-engine/, which Caddy answers 404 (it loads Chart.js from a CDN). Its System
light comes from its own data/check through the gateway's /healthz/services; the System
view's task-outcomes panel reads GET /api/outcomes?period=7d with bphome's copy of the
API token.

The tokens are read only into this process's memory and are never printed: assertion
messages carry statuses and bodies, never headers.

Service-level tests (they keep when the service moves to its own container, plan
Revision 8): health, the token gate, the routing log reaching the outcomes, the uid, the
loopback listener, the tokens kept out of argv and environments, and a placeholder
token refused. The relay port, the in-container s6 commands and the python-services
container name are the wiring that move with it.
"""

from __future__ import annotations

import json
import re
import secrets
import time
import uuid

import pytest

from compose_harness import HarnessError

pytestmark = pytest.mark.container

SECRET = "/opt/bp/lib/secret"
S6_SVC = "/command/s6-svc"
API = "/api/metrics-engine"
JSON = {"Content-Type": "application/json"}
CADDY_404 = (404, "Not found")
LIGHT = re.compile(r'<li class="light" data-light="metrics-engine" data-state="([a-z]+)">(.*?)</li>',
                   re.S)
PANEL = re.compile(r'<section class="panel outcomes" data-panel="outcomes"[^>]*>(.*?)</section>',
                   re.S)
WORD = re.compile(r'<span class="word" data-state="([a-z]+)">(.*?)</span>')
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


def test_metrics_engine_health_and_token_gate(stack):
    """Through the front door: /health answers without a token; every API route needs
    the token init generated (none or a wrong one is metrics-engine's 401); its own
    screen is Caddy's 404."""
    stack.wait_healthy()
    token = read_secret(stack, "metrics-engine", "api-token")

    status, body = stack.request("GET", f"{API}/health")
    assert status == 200, f"/health: {status} {body[:200]}"
    health = json.loads(body)
    assert (health["service"], health["status"], health["version"]) == (
        "metrics-engine", "ok", "1.3.0"), health  # components.lock tag v1.3.0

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

    for path in ("/", "/?x=1"):
        got = stack.request("GET", f"{API}{path}")
        assert got == CADDY_404, f"GET {API}{path}: {got[0]} {got[1][:200]}"

    assert token not in stack.logs(), "the metrics-engine token appears in the stack's logs"


def test_event_reaches_metrics(stack):
    """The plan's test: a task's events, posted to event-router, reach metrics-engine's
    outcomes through its pull of the routing log, and the System view's panel shows them
    as live figures."""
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


def test_metrics_engine_runs_as_the_service_user_on_loopback(stack):
    stack.wait_healthy()
    proc = stack.exec("python-services", ["sh", "-c",
                                          "for p in /proc/[0-9]*; do "
                                          "if tr '\\0' ' ' < $p/cmdline 2>/dev/null | "
                                          "grep -q metrics-engine-serve; then "
                                          "awk '/^Uid:|^Gid:/ {print $2}' $p/status; fi; done"])
    assert proc.returncode == 0, proc.stderr
    ids = proc.stdout.split()
    assert ids and set(ids) == {"7100"}, proc.stdout
    # LISTEN sockets (st 0A): 8086 (1F96) on 127.0.0.1 only; the relay 8204 (200C) on all.
    proc = stack.exec("python-services", ["sh", "-c", "awk '$4 == \"0A\" {print $2}' /proc/net/tcp"])
    listening = set(proc.stdout.split())
    assert "0100007F:1F96" in listening, listening
    assert not [a for a in listening if a.endswith(":1F96") and a != "0100007F:1F96"], listening
    assert "00000000:200C" in listening, listening
    probe = ('exec 3<>/dev/tcp/python-services/{port} || exit 7; '
             'printf "GET /health HTTP/1.0\\r\\n\\r\\n" >&3; timeout 5 head -c 12 <&3')
    direct = stack.exec("qdrant", ["bash", "-c", probe.format(port=8086)])
    assert direct.returncode == 7 and "Connection refused" in direct.stderr, direct
    relayed = stack.exec("qdrant", ["bash", "-c", probe.format(port=8204)])
    assert relayed.stdout == "", relayed.stdout
    # Its store is on its own volume, written by the service's uid.
    store = stack.exec("python-services", ["stat", "-c", "%u %a", "/data/metrics-engine"])
    assert store.stdout.split() == ["7100", "750"], store


def test_metrics_engine_tokens_not_in_any_argv_or_environment(stack):
    """The API token is set only inside the service's own process (the component reads
    it from os.environ on each request); neither it nor the router token is in any
    argv, any start environment or the compose configuration."""
    stack.wait_healthy()
    token = read_secret(stack, "metrics-engine", "api-token")
    router = read_secret(stack, "event-router", "token")
    proc = stack.exec("python-services", ["sh", "-c",
                                          "for p in /proc/[0-9]*; do cat $p/cmdline $p/environ "
                                          "2>/dev/null; echo; done"])
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip(), "read no process data"
    assert token not in proc.stdout, "the API token is in a process argv or start environment"
    assert router not in proc.stdout, "the router token is in a process argv or start environment"
    config = stack.compose("config", "--format", "json", check=True).stdout
    assert token not in config and router not in config


def test_placeholder_api_token_is_refused(stack):
    """A placeholder in metrics-engine's token file stops its start: the launcher reads
    the token through the secret helper, which refuses it, and the light turns red."""
    stack.wait_healthy()
    put = stack.run("init", ["-c", "f=/secrets/metrics-engine/api-token && rm -f \"$f\" && "
                                   f"printf '%s\\n' '{PLACEHOLDER}' > \"$f\" && chgrp 7012 \"$f\" && "
                                   "chmod 0440 \"$f\""], entrypoint="/bin/sh")
    assert put.returncode == 0, put.stderr
    restart = stack.exec("python-services", [S6_SVC, "-r", "/run/service/metrics-engine"])
    assert restart.returncode == 0, restart.stderr

    want = ("metrics-engine-serve: the API token is not usable: secret: placeholder secret "
            "refused: metrics-engine/api-token")
    deadline = time.monotonic() + 60
    while want not in stack.logs("python-services"):
        if time.monotonic() >= deadline:
            raise HarnessError("the launcher did not refuse the placeholder within 60 s")
        time.sleep(2)
    deadline = time.monotonic() + 60
    while True:
        status, html = stack.http("/system")
        m = LIGHT.search(html)
        assert status == 200 and m, status
        if m.group(1) == "red":
            break
        if time.monotonic() >= deadline:
            raise HarnessError(f"the metrics-engine light did not turn red; last: {m.group(1)}")
        time.sleep(2)
    assert '<span class="fix">Fix: ' in m.group(2), m.group(2)
    assert PLACEHOLDER not in stack.logs(), "the placeholder value appears in the logs"
