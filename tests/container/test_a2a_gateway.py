"""Task 2.7: a2a-gateway in -python-services under s6, behind -front.

a2a-gateway v1.2.15 runs non-root under s6-overlay on 127.0.0.1:8100 inside
-python-services, with the API key bulletproofsoftware-init generated in its own
secrets directory (/secrets/a2a-gateway, group 7008) and the stack's registry,
which lists no agent (build/components/a2a-gateway.registry.yaml says why). -front
routes only the gateway's key-checked routes (/api/a2a-gateway/api/v1/agents,
.../api/v1/agents/<id>/invoke, .../api/v1/jobs/<id>, .../mcp), and only requests
that carry X-API-Key, to it through the stack-gateway's relay on 8200, which
accepts only the front container. Every other path under the prefix, the gateway's
key-free /health and agent card included, is Caddy's own 404. Its System light
("Agent gateway") comes from its own data/check through the gateway's
/healthz/services, inside the stack.

The key is read only into this process's memory and is never printed: assertion
messages carry statuses and bodies, never headers.
"""

from __future__ import annotations

import json
import re
import secrets
import time

import pytest

from compose_harness import HarnessError

pytestmark = pytest.mark.container

SECRET = "/opt/bp/lib/secret"
S6_SVC = "/command/s6-svc"
API = "/api/a2a-gateway"
JSON = {"Content-Type": "application/json"}
LIGHT = re.compile(r'<li class="light" data-light="a2a-gateway" data-state="([a-z]+)">(.*?)</li>',
                   re.S)
# Caddy's own answers (images/front/rootfs/etc/caddy/Caddyfile): no gateway data in them.
CADDY_404 = (404, "Not found")
CADDY_401 = (401, "missing X-API-Key")


def gateway_key(stack) -> str:
    proc = stack.run("init", ["a2a-gateway", "api-key"], entrypoint=SECRET)
    assert proc.returncode == 0, "secret a2a-gateway api-key failed (stderr withheld)"
    key = proc.stdout.strip()
    assert len(key) >= 43, "the a2a-gateway key is shorter than 43 characters"
    return key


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


def test_a2a_gateway_listens_on_loopback_and_only_front_reaches_it(stack):
    stack.wait_healthy()
    # LISTEN sockets (st 0A): 8100 (1FA4) on 127.0.0.1 only; the relay 8200 (2008) on all.
    proc = stack.exec("python-services", ["sh", "-c", "awk '$4 == \"0A\" {print $2}' /proc/net/tcp"])
    listening = set(proc.stdout.split())
    assert "0100007F:1FA4" in listening, listening
    assert not [a for a in listening if a.endswith(":1FA4") and a != "0100007F:1FA4"], listening
    assert "00000000:2008" in listening, listening

    probe = ('exec 3<>/dev/tcp/python-services/{port} || exit 7; '
             'printf "GET /health HTTP/1.0\\r\\n\\r\\n" >&3; timeout 5 head -c 12 <&3')
    direct = stack.exec("qdrant", ["bash", "-c", probe.format(port=8100)])
    assert direct.returncode == 7 and "Connection refused" in direct.stderr, direct
    relayed = stack.exec("qdrant", ["bash", "-c", probe.format(port=8200)])
    assert relayed.stdout == "", relayed.stdout
    # Inside the stack the front container reaches the key-free /health (bphome's
    # light reads the gateway's /healthz/services, not this).
    front = stack.exec("front", ["python3", "-I", "-c",
                                 "import http.client as h; c = h.HTTPConnection('python-services', "
                                 "8200, timeout=5); c.request('GET', '/health'); "
                                 "print(c.getresponse().status)"])
    assert front.stdout.strip() == "200", front


def test_a2a_gateway_runs_as_the_service_user(stack):
    stack.wait_healthy()
    proc = stack.exec("python-services", ["sh", "-c",
                                          "for p in /proc/[0-9]*; do "
                                          "if tr '\\0' ' ' < $p/cmdline 2>/dev/null | "
                                          "grep -q a2a-gateway-serve; then "
                                          "awk '/^Uid:|^Gid:/ {print $2}' $p/status; fi; done"])
    assert proc.returncode == 0, proc.stderr
    ids = proc.stdout.split()
    assert ids and set(ids) == {"7100"}, proc.stdout


def test_a2a_key_file_is_read_only_group_7008_and_absent_from_front_and_workspace(stack):
    """What this proves: the key file is 440, group 7008, read-only for the service,
    and not mounted in -front or -workspace. What it does not prove: isolation from
    event-router. In this build both run as uid 7100 in -python-services (plan
    Revision 6, call 3), which has groups 7004 and 7008 and both secrets directories,
    so each can read the other's key. The owner's ruling (plan Revision 8: one
    container per service) removes that; it is not a property tested here."""
    stack.wait_healthy()
    meta = stack.exec("python-services", ["stat", "-c", "%a %g", "/secrets/a2a-gateway/api-key"])
    assert (meta.returncode, meta.stdout.split()) == (0, ["440", "7008"]), meta
    for container in ("front", "workspace"):
        proc = stack.exec(container, ["sh", "-c", "test -e /secrets/a2a-gateway"])
        assert proc.returncode != 0, f"{container} mounts a2a-gateway's secrets"
    # Read-only for the service: it cannot replace its own key.
    write = stack.exec("python-services", ["sh", "-c", ": > /secrets/a2a-gateway/api-key"])
    assert write.returncode != 0, "the service could write its key file"


def test_a2a_key_not_in_any_argv_or_environment(stack):
    stack.wait_healthy()
    key = gateway_key(stack)
    proc = stack.exec("python-services", ["sh", "-c",
                                          "for p in /proc/[0-9]*; do cat $p/cmdline $p/environ "
                                          "2>/dev/null; echo; done"])
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip(), "read no process data"
    assert key not in proc.stdout, "the key is in a process argv or start environment"
    assert key not in stack.compose("config", "--format", "json", check=True).stdout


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
    """Plan Revision 4/5 for Milestone 2: the System panel shows the Agent gateway light,
    green from the gateway's own check. Stopped inside -python-services, it turns red
    with that check's reason and a fix line, and event-router stays green."""
    stack.wait_healthy()
    key = gateway_key(stack)
    body = wait_light_state(stack, "green")
    assert '<span class="name">Agent gateway</span>' in body, body
    assert ('<span class="reason">a2a-gateway: ok: version 1.2.15, API key enforced, '
            '0 agents registered</span>') in body, body
    down = stack.exec("python-services", [S6_SVC, "-wD", "-T", "20000", "-d",
                                          "/run/service/a2a-gateway"])
    assert down.returncode == 0, down.stderr
    try:
        body = wait_light_state(stack, "red")
        assert '<span class="reason">a2a-gateway: GET /health failed' in body, body
        assert '<span class="fix">Fix: Run docker compose logs python-services and look for ' \
               'a2a-gateway' in body, body
        status, html = stack.http("/system")
        assert re.search(r'data-light="event-router" data-state="green"', html), "event-router"
        status, text = stack.http("/healthz")
        assert status == 503 and "a2a-gateway: down: a2a-gateway: GET /health failed" in text, text
        # The front door's keyed route has nothing to reach (the relay closes on a
        # refused upstream).
        assert stack.request("GET", f"{API}/api/v1/agents", {"X-API-Key": key})[0] == 502
    finally:
        up = stack.exec("python-services", [S6_SVC, "-u", "/run/service/a2a-gateway"])
        assert up.returncode == 0, up.stderr
    wait_light_state(stack, "green")
