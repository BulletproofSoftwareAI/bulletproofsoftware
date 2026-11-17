"""Task 1.7 S2 (plan Revision 6, calls 3, 4, 6, 9 and 11): the home app in -front.

s6-overlay runs Caddy and bphome as uid 7200. bphome answers on 127.0.0.1:8001 only,
behind Caddy, and renders one light per long-running container from its collector's
live, authenticated probes; a service container's light is its gateway's one
/healthz/services entry (plan Revision 8, call 3). These tests run the real stack: a
stopped or frozen service
turns its light red with a reason and a fix line while the other lights stay
green and the page keeps answering; every bphome route is GET and HEAD only,
through Caddy and directly; no value under /secrets/bphome reaches a response.
Assertion messages never carry a credential: only names, statuses and paths.
"""

from __future__ import annotations

import json
import re
import secrets
import subprocess
import time
import urllib.parse

import pytest

from compose_harness import REPO_ROOT, HarnessError, signal_service

pytestmark = pytest.mark.container

SECRET = "/opt/bp/lib/secret"
S6_SVC = "/command/s6-svc"
# Plan Revision 8: one light per long-running container (the python-services light is gone),
# plus first-start, which reads the store steps' markers (step A).
LIGHT_NAMES = ["first-start", "postgres", "qdrant", "valkey", "event-router", "a2a-gateway",
               "runtime-security", "metrics-engine", "compliance", "docs-portal",
               "memory", "memory-dashboard", "workspace", "front"]
# Lights whose own check uses a store (Task 2.2, M7: memory runs the initialiser's --check for
# both stores; M8: memory-dashboard's check needs its /health to see both connected), so
# they go red with their own reason while that store is stopped.
USES_STORE = {"postgres": ["memory", "memory-dashboard"], "qdrant": ["memory", "memory-dashboard"]}
WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE", "OPTIONS")
LIGHT = re.compile(r'<li class="light" data-light="([a-z0-9-]+)" data-state="([a-z]+)">(.*?)</li>',
                   re.S)


def home_routes() -> list[str]:
    """The paths Caddy sends to bphome (tests/unit/test_bphome.py ties them to the app)."""
    text = (REPO_ROOT / "images" / "front" / "rootfs" / "etc" / "caddy" / "Caddyfile").read_text()
    paths = re.search(r"^\s*@home path (.+)$", text, re.M).group(1).split()
    return [p for p in paths if not p.endswith("*")]


def parse_lights(html: str) -> dict[str, dict[str, str]]:
    out = {}
    for name, state, body in LIGHT.findall(html):
        out[name] = {"state": state, "body": body,
                     "word": re.search(r'<span class="word">(.*?)</span>', body).group(1),
                     "reason": re.search(r'<span class="reason">(.*?)</span>', body).group(1)}
    return out


# Lights that read Degraded (amber) while the keyed service is stopped, and why.
DEGRADED_WITHOUT = {"event-router": ("metrics-engine",)}


def page_lights(stack) -> tuple[float, dict[str, dict[str, str]]]:
    began = time.monotonic()
    status, html = stack.http("/")
    took = time.monotonic() - began
    assert status == 200, f"GET / answered {status}"
    return took, parse_lights(html)


def wait_light(stack, name: str, word: str, timeout_s: float = 60) -> dict[str, dict[str, str]]:
    deadline = time.monotonic() + timeout_s
    while True:
        _, lights = page_lights(stack)
        if lights[name]["word"] == word:
            return lights
        if time.monotonic() >= deadline:
            raise HarnessError(f"the {name} light did not read {word} within {timeout_s}s; "
                               f"last: {lights[name]['word']}: {lights[name]['reason']}")
        time.sleep(1)


def wait_all_healthy(stack, timeout_s: float = 90) -> None:
    deadline = time.monotonic() + timeout_s
    while True:
        _, lights = page_lights(stack)
        bad = {n: f"{v['word']}: {v['reason']}" for n, v in lights.items() if v["word"] != "Healthy"}
        if not bad:
            return
        if time.monotonic() >= deadline:
            raise HarnessError(f"lights not healthy within {timeout_s}s: {bad}")
        time.sleep(1)


# Runs in -front with `python3 -I -c` (code only in the argv): sends each (method,
# path) from stdin straight to bphome on 127.0.0.1:8001, past Caddy, and prints
# JSON [method, path, status, headers, body] per request.
DIRECT = r'''
import http.client, json, sys
out = []
for method, path in json.loads(sys.stdin.read()):
    c = http.client.HTTPConnection("127.0.0.1", 8001, timeout=10)
    c.request(method, path)
    r = c.getresponse()
    out.append([method, path, r.status, r.getheaders(), r.read().decode("utf-8", "replace")])
    c.close()
print(json.dumps(out))
'''


def direct(stack, requests: list[tuple[str, str]]) -> list[list]:
    proc = stack.exec("front", ["python3", "-I", "-c", DIRECT], stdin=json.dumps(requests))
    assert proc.returncode == 0, proc.stderr[-2000:]
    return json.loads(proc.stdout)


def front_health(stack) -> dict:
    """Docker's health state of the front container, with its recent check results."""
    cid = stack.compose("ps", "-q", "front", check=True).stdout.strip()
    assert re.fullmatch(r"[0-9a-f]{12,64}", cid), cid
    out = subprocess.run(["docker", "inspect", "-f", "{{json .State.Health}}", cid],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


# --- s6 and the listeners (call 3) ---------------------------------------------------


def test_front_runs_caddy_and_bphome_under_s6_as_7200(stack):
    stack.wait_healthy()
    proc = stack.exec("front", ["sh", "-c",
                                "cat /proc/1/comm; for s in /proc/[0-9]*/status; do "
                                "awk '/^Uid:/ {print $2, $3, $4, $5}' \"$s\" 2>/dev/null; "
                                "done | sort -u"])
    assert proc.returncode == 0, proc.stderr
    comm, *uids = proc.stdout.split("\n")
    assert comm == "s6-svscan", proc.stdout
    assert [u for u in uids if u] == ["7200 7200 7200 7200"], proc.stdout
    procs = stack.exec("front", ["ps", "-o", "user,args"]).stdout
    assert "/usr/bin/caddy run --config /etc/caddy/Caddyfile" in procs, procs
    assert "/opt/bp/libexec/bphome-serve" in procs, procs
    # Task 2.2, M10: the Ollama relay is front's third longrun (off by default: it runs and
    # listens on nothing, so the listener check below is unchanged).
    assert "/opt/bp/libexec/ollama-relay" in procs, procs
    for svc in ("caddy", "bphome", "ollama-relay"):
        stat = stack.exec("front", ["/command/s6-svstat", f"/run/service/{svc}"])
        assert stat.returncode == 0 and stat.stdout.startswith("up "), (svc, stat.stdout)
    # bphome listens on loopback only (port 8001 = 1F41 in /proc/net/tcp*; state 0A
    # is LISTEN); Caddy's :8080 is the container's one outside listener.
    tables = stack.exec("front", ["cat", "/proc/net/tcp", "/proc/net/tcp6"]).stdout
    listeners = [line.split()[1] for line in tables.splitlines()[1:]
                 if len(line.split()) > 3 and line.split()[3] == "0A"]
    on_8001 = [addr for addr in listeners if addr.endswith(":1F41")]
    assert on_8001 == ["0100007F:1F41"], listeners
    # Besides Docker's own resolver on 127.0.0.11 (0B00007F, a random port, put in
    # the namespace by Docker, not by this image): only bphome and Caddy.
    ours = sorted(addr.rsplit(":", 1)[1] for addr in listeners
                  if not addr.startswith("0B00007F:"))
    assert ours == ["1F41", "1F90"], listeners
    # s6 restarts bphome when it dies, and the page comes back.
    kill = stack.exec("front", [S6_SVC, "-k", "/run/service/bphome"])
    assert kill.returncode == 0, kill.stderr
    deadline = time.monotonic() + 60
    while True:
        try:
            if stack.http("/healthz/front")[0] == 200:
                break
        except HarnessError:
            pass
        assert time.monotonic() < deadline, "bphome did not come back after a kill"
        time.sleep(1)


# --- lights (calls 4 and 6) ------------------------------------------------------------


def test_light_red_when_service_stopped(stack):
    """event-router frozen inside its container (SIGSTOP; plan Revision 8 has no s6 to
    stop it, and a killed one is restarted by its gateway): its light turns red with the
    reason from its own check, as its gateway reports it, and a fix line; every other
    light stays green. /healthz is 503 while /healthz/front, the front container's own
    Docker check, passes."""
    stack.wait_healthy()
    wait_all_healthy(stack)
    _, lights = page_lights(stack)
    assert sorted(lights) == sorted(LIGHT_NAMES)
    assert signal_service(stack, "event-router", "STOP")
    try:
        lights = wait_light(stack, "event-router", "Down")
        er = lights["event-router"]
        assert er["state"] == "red", er
        assert er["reason"].startswith("event-router: GET /health failed"), er
        assert re.search(r'<span class="last-good">Last good: \d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC',
                         er["body"]), er
        assert '<span class="fix">Fix: ' in er["body"], er
        # metrics-engine still serves its numbers without event-router but cannot pull new
        # events: its check exits 2, so its light is amber, "Degraded", and names the cause.
        me = wait_light(stack, "metrics-engine", "Degraded")["metrics-engine"]
        assert me["state"] == "amber", me
        assert "event-router is not reachable" in me["reason"], me
        _, lights = page_lights(stack)
        for name in sorted(set(LIGHT_NAMES) - {"event-router", "metrics-engine"}):
            assert lights[name]["word"] == "Healthy", (name, lights[name])

        status, body = stack.http("/healthz")
        assert status == 503, body
        assert "event-router: down: event-router: GET /health failed" in body, body
        status, body = stack.http("/healthz/front")
        assert status == 200 and body.startswith("healthz/front: ok: "), (status, body)
        # Docker's next check of -front reads /healthz/front, so it passes now.
        before = front_health(stack)["Log"][-1]["Start"]
        deadline = time.monotonic() + 40
        while (last := front_health(stack)["Log"][-1])["Start"] == before:
            assert time.monotonic() < deadline, "no new Docker health check of -front"
            time.sleep(2)
        assert last["ExitCode"] == 0, last
        assert last["Output"].startswith("healthcheck: ok: healthz/front: ok: "), last
        assert stack.http("/healthz")[0] == 503
    finally:
        assert signal_service(stack, "event-router", "CONT")
    wait_light(stack, "event-router", "Healthy")
    wait_all_healthy(stack)
    assert stack.http("/healthz") == (200, "healthz: ok: 14 of 14 services healthy\n")


def test_panel_isolated_when_source_down(stack):
    """Each source stopped in turn: its lights read Down, "not reachable", with the
    last-good time and a fix line; every other light is unchanged; the page answers
    in under 2 s throughout."""
    stack.wait_healthy()
    wait_all_healthy(stack)
    # Plan Revision 8: each container is its own source, with its own one light.
    covers = {"postgres": ["postgres"], "qdrant": ["qdrant"], "valkey": ["valkey"],
              "event-router": ["event-router"], "a2a-gateway": ["a2a-gateway"],
              "runtime-security": ["runtime-security"],
              "metrics-engine": ["metrics-engine"], "compliance": ["compliance"],
              "docs-portal": ["docs-portal"],
              "memory": ["memory"], "memory-dashboard": ["memory-dashboard"],
              "workspace": ["workspace"]}
    for service, names in covers.items():
        stack.compose("stop", service, check=True, timeout_s=120)
        try:
            lights = wait_light(stack, names[0], "Down")
            took, lights = page_lights(stack)
            assert took < 2, f"GET / took {took:.2f}s with {service} stopped"
            for name in names:
                light = lights[name]
                assert light["word"] == "Down", (service, name, light)
                assert light["reason"].startswith(f"{name}: not reachable: "), (service, light)
                assert re.search(r"Last good: \d{4}-", light["body"]), (service, light)
                assert '<span class="fix">Fix: ' in light["body"], (service, light)
            # The one dependency between lights: metrics-engine pulls from event-router, so
            # with event-router stopped it reads Degraded (amber), never Down, never Healthy.
            dependents = DEGRADED_WITHOUT.get(service, ())
            for name in dependents:
                light = wait_light(stack, name, "Degraded")[name]
                assert f"{service} is not reachable" in light["reason"], (service, name, light)
            # A stopped store turns the lights whose own check uses it Down, with their own
            # reason (Task 2.2).
            store_users = USES_STORE.get(service, [])
            for name in store_users:
                light = wait_light(stack, name, "Down")[name]
                assert light["reason"].startswith(f"{name}: "), (service, light)
            if dependents or store_users:
                _, lights = page_lights(stack)
            for name in set(LIGHT_NAMES) - set(names) - set(dependents) - set(store_users):
                assert lights[name]["word"] == "Healthy", (service, name, lights[name])
        finally:
            stack.compose("start", service, check=True, timeout_s=300)
        wait_all_healthy(stack, timeout_s=180)


def test_no_stale_as_live(stack):
    """A frozen source (valkey paused: it accepts the connection and never answers)
    turns red through the 4 s cap; from 30 s on its light is never green."""
    stack.wait_healthy()
    wait_all_healthy(stack)
    stack.compose("pause", "valkey", check=True, timeout_s=60)
    try:
        paused_at = time.monotonic()
        seen = []
        while (elapsed := time.monotonic() - paused_at) < 45:
            took, lights = page_lights(stack)
            assert took < 2, f"GET / took {took:.2f}s with valkey frozen"
            seen.append((round(elapsed), lights["valkey"]["word"], lights["valkey"]["reason"]))
            if elapsed >= 30:
                assert lights["valkey"]["state"] != "green", seen
                assert lights["valkey"]["word"] == "Down", seen
            time.sleep(2)
        assert seen[-1][2] == "valkey: no answer within 4 s", seen
        status, body = stack.http("/healthz")
        assert status == 503 and "valkey: down: valkey: no answer within 4 s" in body, body
    finally:
        stack.compose("unpause", "valkey", check=True, timeout_s=60)
    wait_light(stack, "valkey", "Healthy")


# --- read-only (call 11) ---------------------------------------------------------------


def test_home_is_read_only(stack):
    """GET and HEAD only on every bphome route, through Caddy and directly at
    127.0.0.1:8001; no API documentation; no cookie."""
    stack.wait_healthy()
    routes = home_routes()
    assert {"/", "/system", "/healthz", "/healthz/front"} <= set(routes)
    paths = [*routes, "/static/app.css"]
    for path in paths:
        for method in WRITE_METHODS:
            status, headers, _ = stack.fetch(method, path)
            h = {k.lower(): v for k, v in headers}
            assert status == 405, (method, path, status)
            assert h.get("allow") == "GET, HEAD", (method, path, h)
    for method, path, status, headers, _ in direct(
            stack, [(m, p) for p in [*paths, "/elsewhere"] for m in WRITE_METHODS]):
        h = {k.lower(): v for k, v in headers}
        assert (status, h.get("allow")) == (405, "GET, HEAD"), (method, path, status)
    for path in routes:
        get_status, get_headers, _ = stack.fetch("GET", path)
        head_status, head_headers, head_body = stack.fetch("HEAD", path)
        assert get_status in (200, 503) and head_status == get_status, (path, get_status, head_status)
        assert head_body == "", path
        for headers in (get_headers, head_headers):
            names = {k.lower() for k, _ in headers}
            assert "set-cookie" not in names, path
            assert dict((k.lower(), v) for k, v in headers)["cache-control"] == "no-store", path
    for path in ("/openapi.json", "/redoc", "/docs/oauth2-redirect"):
        assert stack.http(path)[0] == 404, path
    for method, path, status, _, _ in direct(stack, [("GET", "/openapi.json"), ("GET", "/redoc"),
                                                     ("GET", "/docs/")]):
        assert status == 404, (path, status)
    # /docs is the home app's own Documentation view, never FastAPI's API documentation. Since
    # Task 2.10 the view says the portal runs but its pages cannot open in this frame yet
    # (it was the "Not installed in this build" placeholder before).
    status, body = stack.http("/docs")
    assert status == 200 and "<h1>Documentation</h1>" in body, status
    assert "Not in this frame yet" in body and "Not installed in this build" not in body
    assert "swagger" not in body.lower() and "openapi" not in body.lower()


# --- secrets (Revision 4 hard limit; Revision 6, call 1) -----------------------------


def forms(value: str) -> list[str]:
    return [value, value[:16], value[-16:], urllib.parse.quote(value, safe=""),
            urllib.parse.quote_plus(value)]


def test_no_service_token_in_browser(stack_factory):
    """Seeded store credentials, their bphome copies, the derived Qdrant token, the
    project-state exporter's token (Task 1.8), metrics-engine's API token (Task 2.5) and
    memory-dashboard's read token with its bphome copy (Task 2.2): none in any body or
    header of any route, through Caddy or directly, with every light green and with one
    red, nor in the front container's log."""
    stack = stack_factory(start=False)
    seeded = {}
    for service, name in (("postgres", "bp-health"), ("valkey", "health"), ("qdrant", "api-key"),
                          ("project-state", "token"), ("metrics-engine", "api-token")):
        value = secrets.token_urlsafe(32)
        proc = stack.run("init", ["--put", service, name], entrypoint=SECRET, stdin=value)
        assert proc.returncode == 0, f"secret --put {service} {name}: exit {proc.returncode}"
        seeded[f"{service}/{name}"] = value
    stack.up()
    stack.wait_healthy()
    wait_all_healthy(stack)
    listing = stack.exec("front", ["ls", "/secrets/bphome"])
    # Every file the integrated stack puts in bphome's directory, from the tables: the
    # shared-secrets copies to bphome (postgres bp-health, valkey health, project-state's
    # token, Task 2.5's metrics-engine API token for the outcomes panel, Task 2.2's
    # memory-dashboard read token for the Memory panel) and the derived Qdrant token.
    # Compliance (Task 2.3) copies nothing to bphome.
    assert listing.stdout.split() == ["memory-dashboard-read-token", "metrics-engine-api-token",
                                      "postgres-bp-health", "project-state-token",
                                      "qdrant-token", "valkey-health"], listing.stdout
    values = dict(seeded)
    for name in ("postgres-bp-health", "valkey-health", "qdrant-token", "project-state-token",
                 "metrics-engine-api-token", "memory-dashboard-read-token"):
        proc = stack.run("init", ["bphome", name], entrypoint=SECRET)
        assert proc.returncode == 0, f"secret bphome {name}: exit {proc.returncode}"
        values[f"bphome/{name}"] = proc.stdout.strip()
    # memory-dashboard's read token is init's own (not seeded): its source joins the search.
    proc = stack.run("init", ["memory-dashboard", "read-token"], entrypoint=SECRET)
    assert proc.returncode == 0, f"secret memory-dashboard read-token: exit {proc.returncode}"
    values["memory-dashboard/read-token"] = proc.stdout.strip()
    assert values["bphome/postgres-bp-health"] == seeded["postgres/bp-health"], "copy differs"
    assert values["bphome/valkey-health"] == seeded["valkey/health"], "copy differs"
    assert values["bphome/project-state-token"] == seeded["project-state/token"], "copy differs"
    assert values["bphome/metrics-engine-api-token"] == seeded["metrics-engine/api-token"], \
        "copy differs"
    assert values["bphome/memory-dashboard-read-token"] == \
        values["memory-dashboard/read-token"], "copy differs"
    assert len(values["bphome/qdrant-token"].split(".")) == 3, "the token is not a JWT"

    paths = [*home_routes(), "/static/app.css", "/nowhere", "/api/event-router/health"]

    def search(when: str) -> int:
        blobs = []
        for path in paths:
            for method in ("GET", "HEAD", "POST"):
                status, headers, body = stack.fetch(method, path)
                blobs.append((f"{method} {path} via Caddy", body + json.dumps(headers)))
        for method, path, _, headers, body in direct(
                stack, [(m, p) for p in paths for m in ("GET", "HEAD", "POST")]):
            blobs.append((f"{method} {path} direct", body + json.dumps(headers)))
        for label, value in values.items():
            for form in forms(value):
                for where, blob in blobs:
                    assert form not in blob, f"{label} ({when}) in {where}"
        return len(blobs)

    assert search("all green") == 2 * 3 * len(paths)
    # With a light red, its reason comes from an error; still nothing.
    stack.compose("stop", "valkey", check=True, timeout_s=120)
    try:
        wait_light(stack, "valkey", "Down")
        search("valkey stopped")
    finally:
        stack.compose("start", "valkey", check=True, timeout_s=300)
    log = stack.logs("front")
    for label, value in values.items():
        assert value not in log and value[:16] not in log, f"{label} in the front log"
