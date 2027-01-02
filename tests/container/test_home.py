"""Task 1.7 S2 (plan Revision 6, calls 4, 6, 9 and 11): the home app behind the front door.

Milestone 3, slice S1: the front door is two containers. front runs Caddy alone as uid
7200; bphome, a service of the -python-services image, runs the home app as uid 7108
under its gateway. bphome answers on 127.0.0.1:8001 only, inside its own container,
behind its gateway's relay, which lets in only front; it renders one light per
long-running container from its collector's
live, authenticated probes; a service container's light is its gateway's one
/healthz/services entry (plan Revision 8, call 3). These tests run the real stack: a
stopped or frozen service
turns its light red with a reason and a fix line while the other lights stay
green and the page keeps answering; every bphome route is GET and HEAD only,
through Caddy and directly (inside bphome's container); no value under /secrets/bphome
reaches a response.
Assertion messages never carry a credential: only names, statuses and paths.
"""

from __future__ import annotations

import html
import json
import re
import secrets
import subprocess
import time
import urllib.parse

import pytest

from compose_harness import (EXPECTED_AMBER, EXPECTED_OUTSIDE_ABSENT,
                             REPO_ROOT, SESSION_COOKIE, HarnessError, healthz_answer,
                             signal_service, stopped_reason_ok)

pytestmark = pytest.mark.container

SECRET = "/opt/bp/lib/secret"
# Plan Revision 8: one light per long-running container (the python-services light is gone),
# plus first-start, which reads the store steps' markers (step A). Milestone 3, slice S1:
# bphome, the home app's own container, has its light ("Dashboard") beside front's.
# Milestone 4, slice S8: the exporter's container and its light are project-state (they were
# workspace, the name slice S9 gives the terminal). Slice S9: the terminal's light, workspace
# ("Terminal"), after front. A test stack has no Claude Code (claude-install is scaled to 0), so
# that light is amber by design with the reason EXPECTED_AMBER names (compose_harness.py);
# HEALTHY_LIGHTS are the ones that must read Healthy in a whole stack.
# G6: markdown-for-agents ("Page converter"), after authz-broker. v1.0.8: agent-economics
# ("Token use records"), after docs-portal.
LIGHT_NAMES = ["first-start", "postgres", "qdrant", "valkey", "event-router", "a2a-gateway",
               "authz-broker", "markdown-for-agents", "egress", "project-state", "runtime-security", "metrics-engine", "compliance",
               "docs-portal", "agent-economics", "memory", "memory-mcp", "memory-dashboard",
               "ollama-relay", "bphome", "front", "workspace"]
TERMINAL_LIGHT = "workspace"
HEALTHY_LIGHTS = [name for name in LIGHT_NAMES if name not in EXPECTED_AMBER]
# Lights whose own check uses a store (Task 2.2, M7: memory runs the initialiser's --check for
# both stores; M8: memory-dashboard's check needs its /health to see both connected; v1.0.8:
# agent-economics' check asks Postgres and Valkey, since a record needs both), so
# they go red with their own reason while that store is stopped.
USES_STORE = {"postgres": ["memory", "memory-dashboard", "agent-economics"],
              "qdrant": ["memory", "memory-dashboard"], "valkey": ["agent-economics"]}
# Task 3.5: the one light outside the stack, the user's Ollama. These stacks are set up by
# seeding the admin record (wait_healthy), so no address is stored and the light reads
# "Degraded", not set yet; /healthz does not count it. tests/container/test_lights.py sets a
# stack up through the form, against the stub, and sees it green.
OLLAMA_LIGHT = "ollama"
# The lights that need the Ollama (home/bphome/lights.py, NEEDS): green on their own check,
# they read what the Ollama light reads, with its fix line. memory has been in the stack since
# the merge of Milestone 2 and Milestone 3, so its row of the table acts; /healthz still
# counts it by its own check.
NEEDS_OLLAMA = ("memory",)
BPHOME_UID = "7108"
WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE", "OPTIONS")
LIGHT = re.compile(r'<li class="light" data-light="([a-z0-9-]+)" data-state="([a-z]+)">(.*?)</li>',
                   re.S)


def home_routes() -> list[str]:
    """The app's routes Caddy sends to bphome: the pages (@home, behind the gate) and
    /healthz (among the open paths since Task 3.1); tests/unit/test_front_routes.py ties both
    matchers to the app. /setup, the other open path, has its own tests (test_gate.py)."""
    text = (REPO_ROOT / "images" / "front" / "rootfs" / "etc" / "caddy" / "Caddyfile").read_text()
    paths = re.search(r"^\s*@home path (.+)$", text, re.M).group(1).split()
    opened = re.search(r"^\s*@open path (.+)$", text, re.M).group(1).split()
    assert "/healthz" in opened, opened
    return [p for p in paths if not p.endswith("*")] + ["/healthz"]


# Task 5.2: the approvals list (home/bphome/app.py EVENTS_PATH), one of the gate's @home
# paths. It is server-sent events, not a page: a GET without "Accept: text/event-stream"
# gets the list once as one event and the answer ends.
EVENTS_PATH = "/approvals/events"


def assert_opened(path: str, status: int, headers: list[tuple[str, str]], body: str) -> None:
    """PATH, asked with the session after setup, answers as it does when it is open: a page
    (200, HTML), or for EVENTS_PATH the pending list (200, text/event-stream)."""
    if path == EVENTS_PATH:
        ctype = {k.lower(): v for k, v in headers}.get("content-type", "")
        assert status == 200 and ctype.startswith("text/event-stream"), (path, status, ctype)
        # One event, its data a JSON list (the pending requests), and nothing else.
        head, _, data = body.partition("\ndata: ")
        assert head == "event: pending" and data.endswith("\n\n"), (path, body[:200])
        assert isinstance(json.loads(data), list), (path, body[:200])
    else:
        assert status == 200 and "<html" in body.lower(), (path, status)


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
    status, html = stack.http("/system")
    took = time.monotonic() - began
    assert status == 200, f"GET /system answered {status}"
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


def light_as_expected(name: str, light: dict[str, str], ollama: str,
                      outside: dict[str, tuple[str, str]] = EXPECTED_OUTSIDE_ABSENT) -> bool:
    """The word a whole test stack shows for NAME: ``ollama`` for the Ollama light, Degraded
    with the expected reason for a light amber by design (the terminal without Claude Code,
    M4 slice S9), Not installed (grey) with its reason and add line and no fix line for a tool
    the stack runs without (F2: Code hardener, OUTSIDE), Healthy for every other. The lights
    that need the Ollama (NEEDS_OLLAMA) read what it reads."""
    if name in (OLLAMA_LIGHT, *NEEDS_OLLAMA):
        return light["word"] == ollama
    if name in EXPECTED_AMBER:
        return (light["word"] == "Degraded"
                and html.unescape(light["reason"]).startswith(EXPECTED_AMBER[name]))
    if name in outside:
        reason, add = outside[name]
        lead, command = add.split(" with ", 1)
        body = html.unescape(light["body"])
        return (light["state"] == "absent" and light["word"] == "Not installed"
                and html.unescape(light["reason"]) == reason
                and f'<span class="add">{lead} with <code>{command}</code></span>' in body
                and '<span class="fix">' not in body)
    return light["word"] == "Healthy"


def wait_all_healthy(stack, timeout_s: float = 90, ollama: str = "Degraded",
                     outside: dict[str, tuple[str, str]] = EXPECTED_OUTSIDE_ABSENT) -> None:
    """Every light of the stack reads Healthy, but the terminal's, amber by design in a test
    stack (EXPECTED_AMBER), and the Ollama light reads ``ollama``: "Degraded" in a stack with
    no stored address, "Healthy" after setup against the stub. The lights that need the
    Ollama (NEEDS_OLLAMA) read what it reads. F2: Code hardener's light is grey "Not
    installed" (OUTSIDE, EXPECTED_OUTSIDE_ABSENT); a stack paired with it passes {}."""
    deadline = time.monotonic() + stack.patience(timeout_s)
    while True:
        _, lights = page_lights(stack)
        bad = {n: f"{v['word']}: {v['reason']}" for n, v in lights.items()
               if not light_as_expected(n, v, ollama, outside)}
        if not bad:
            return
        if time.monotonic() >= deadline:
            raise HarnessError(f"lights not healthy within {timeout_s}s: {bad}")
        time.sleep(1)


# Runs in bphome's container with `python3 -I -c` (code only in the argv): sends each
# (method, path) from stdin straight to the home app on 127.0.0.1:8001, past Caddy and
# past the gateway, and prints JSON [method, path, status, headers, body] per request.
# The Cookie header, when the caller wants one sent, comes on stdin too, never in the argv.
DIRECT = r'''
import http.client, json, sys
plan = json.loads(sys.stdin.read())
headers = {"Cookie": plan["cookie"]} if plan["cookie"] else {}
out = []
for method, path in plan["requests"]:
    c = http.client.HTTPConnection("127.0.0.1", 8001, timeout=10)
    c.request(method, path, headers=headers)
    r = c.getresponse()
    out.append([method, path, r.status, r.getheaders(), r.read().decode("utf-8", "replace")])
    c.close()
print(json.dumps(out))
'''


def direct(stack, requests: list[tuple[str, str]], session: bool = False) -> list[list]:
    """Each (method, path) sent straight to the home app. Without a session by default, as
    before Task 3.2: the gate then answers every closed path 302. ``session=True`` sends
    the stack's session cookie, as ``stack.fetch`` does through Caddy."""
    cookie = f"{SESSION_COOKIE}={stack.session}" if session and stack.session else None
    assert cookie or not session, "the stack has no session to send"
    proc = stack.exec("bphome", ["python3", "-I", "-c", DIRECT],
                      stdin=json.dumps({"cookie": cookie, "requests": requests}))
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


# --- the two containers and their listeners (Milestone 3, slice S1) -------------------

# Per process: pid, parent, command name and the four uids (real, effective, saved, fs).
PROCESSES = ("for s in /proc/[0-9]*/stat; do read -r pid comm st ppid rest "
             "2>/dev/null < \"$s\" || continue; u=$(awk '/^Uid:/ {print $2, "
             "$3, $4, $5}' \"${s%stat}status\" 2>/dev/null); "
             "[ -n \"$u\" ] || continue; echo \"$pid $ppid $comm $u\"; "
             "done")
# LISTEN sockets (state 0A) as ADDRESS:PORT in hex, from /proc/net/tcp and tcp6.
LISTENERS = "awk 'NR > 1 && $4 == \"0A\" {print $2}' /proc/net/tcp /proc/net/tcp6"


def inspect(stack, service: str, fmt: str) -> str:
    cid = stack.compose("ps", "-aq", service, check=True).stdout.strip()
    proc = subprocess.run(["docker", "inspect", "-f", fmt, cid], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def processes(stack, service: str) -> dict[int, list[str]]:
    proc = stack.exec(service, ["sh", "-c", PROCESSES])
    assert proc.returncode == 0, proc.stderr
    return {int(r.split()[0]): r.split() for r in proc.stdout.splitlines() if r.strip()}


def listeners(stack, service: str) -> set[str]:
    """The container's listening sockets, without Docker's own resolver on 127.0.0.11
    (0B00007F, a random port, put in the namespace by Docker, not by the image)."""
    proc = stack.exec(service, ["sh", "-c", LISTENERS])
    assert proc.returncode == 0, proc.stderr
    return {a for a in proc.stdout.split() if not a.startswith("0B00007F:")}


def test_front_runs_caddy_alone_as_7200(stack):
    """front is Caddy and nothing else: PID 1 is Docker's init and Caddy its one child, as
    7200; no s6 path, no /init, no home app, venv or launcher is in the container, no Python
    app runs there, and its only listener is :8080. It holds no secret and no volume."""
    stack.wait_healthy()
    rows = processes(stack, "front")
    assert rows[1][2] == "(docker-init)", rows[1]
    caddy = [pid for pid, r in rows.items() if r[2] == "(caddy)"]
    assert len(caddy) == 1 and rows[caddy[0]][1] == "1", rows
    assert {tuple(r[3:]) for r in rows.values()} == {("7200",) * 4}, rows
    assert not [r for r in rows.values() if "s6" in r[2] or r[2] == "(stack-gateway)"], rows
    args = stack.exec("front", ["sh", "-c", "for f in /proc/[0-9]*/cmdline; do "
                                            "tr '\\0' ' ' < \"$f\" 2>/dev/null; echo; done"]).stdout
    assert "/usr/bin/caddy run --config /etc/caddy/Caddyfile --adapter caddyfile" in args, args
    for gone in ("s6-", "bphome", "uvicorn", "stack-gateway"):
        assert gone not in args, (gone, args)
    left = stack.exec("front", ["sh", "-c",
                                "for p in /init /package /command /etc/s6-overlay /run/service "
                                "/opt/bp/libexec /opt/bp/home /opt/bp/bphome /opt/bp/services "
                                "/secrets /state; do [ -e \"$p\" ] && echo \"$p\"; done; echo end"])
    assert left.stdout == "end\n", f"left in the front container:\n{left.stdout}"
    # Caddy's :8080 (1F90) is the container's one listener.
    assert {a.rsplit(":", 1)[1] for a in listeners(stack, "front")} == {"1F90"}
    assert inspect(stack, "front", "{{json .HostConfig.Init}}") == "true"
    mounts = json.loads(inspect(stack, "front", "{{json .Mounts}}"))
    assert mounts == [], mounts
    tmpfs = json.loads(inspect(stack, "front", "{{json .HostConfig.Tmpfs}}"))
    assert tmpfs == {"/tmp": ""}, tmpfs


def test_bphome_runs_under_its_gateway_as_7108(stack):
    """Plan Revision 8, calls 1, 2 and 5 for the home app: PID 1 is Docker's init, the gateway
    its child and the home app the gateway's; every process is the table's uid 7108;
    /secrets/bphome is its secret mount, beside W12's two shares it writes (/secrets/step-up
    for compliance, /settings for the Ollama relay); the app listens on loopback only, and the
    gateway restarts it when it dies."""
    stack.wait_healthy()
    proc = stack.exec("bphome", ["id", "-u"])
    assert (proc.returncode, proc.stdout.strip()) == (0, BPHOME_UID), proc
    rows = processes(stack, "bphome")
    assert rows[1][2] == "(docker-init)", rows[1]
    gateway = [pid for pid, r in rows.items() if r[2] == "(stack-gateway)"]
    assert len(gateway) == 1 and rows[gateway[0]][1] == "1", rows
    child = [pid for pid, r in rows.items() if r[2] == "(bphome-serve)"]
    assert len(child) == 1 and rows[child[0]][1] == str(gateway[0]), rows
    assert {tuple(r[3:]) for r in rows.values()} == {(BPHOME_UID,) * 4}, rows
    assert not [r for r in rows.values() if "s6" in r[2] or r[2] == "(caddy)"], rows
    assert inspect(stack, "bphome", "{{json .HostConfig.Init}}") == "true"
    proc = stack.exec("bphome", ["ls", "-A", "/secrets"])
    assert (proc.returncode, proc.stdout.split()) == (0, ["bphome", "step-up"]), proc
    mounts = sorted((m["Destination"], m["RW"]) for m in
                    json.loads(inspect(stack, "bphome", "{{json .Mounts}}")))
    # Its data (the admin record, Task 3.1) and the approval decisions it writes (Task 5.2,
    # compose.yaml's approval-decisions volume, 7108 7108 0750) are the mounts it can write;
    # bp's requests (Task 4.5, approval-requests) it reads only. W12: it writes the step-up
    # and settings shares (home/bphome/shares.py).
    assert mounts == [("/data/approvals/decisions", True), ("/data/approvals/requests", False),
                      ("/data/bphome", True), ("/secrets/bphome", False),
                      ("/secrets/step-up", True), ("/settings", True),
                      ("/state/firststart", False)], mounts
    proc = stack.exec("bphome", ["stat", "-c", "%u %g %a", "/data/bphome", "/data/bphome/admin.json"])
    assert proc.stdout.split("\n")[:2] == ["7108 7108 700", "7108 7108 400"], proc
    # The home app listens on loopback only (8001 = 1F41); the gateway's relay (8180 =
    # 1FF4) and health listener (8099 = 1FA3) are the container's outside listeners.
    listening = listeners(stack, "bphome")
    assert "0100007F:1F41" in listening, listening
    assert not [a for a in listening if a.endswith(":1F41") and a != "0100007F:1F41"], listening
    assert {a.rsplit(":", 1)[1] for a in listening} == {"1F41", "1FF4", "1FA3"}, listening
    # The gateway restarts the home app when it dies, and it answers again through Caddy.
    # What is waited for is the sign-in form, without a session: the session table is in
    # the home app's memory (sessions.py, D9), so the session of before the kill ended
    # with the process, and a page asked for with it is 302 /login for good, however long
    # the wait (Task 3.2; docs/m3-test-rules.md has the measured start time).
    assert signal_service(stack, "bphome", "KILL") == child
    killed = time.monotonic()
    while True:
        try:
            if stack.http("/login", session=False)[0] == 200:
                break
        except HarnessError:
            pass
        assert time.monotonic() < killed + 90, "bphome did not come back after a kill"
        time.sleep(1)
    print(f"bphome answered again {time.monotonic() - killed:.1f} s after the kill")
    again = [pid for pid, r in processes(stack, "bphome").items() if r[2] == "(bphome-serve)"]
    assert len(again) == 1 and again != child, (child, again)
    # The old session is refused by the new process; a new sign-in brings the page back.
    status, headers, _ = stack.fetch("GET", "/system")
    assert (status, dict(headers).get("Location")) == (302, "/login"), status
    stack.login()
    assert stack.http("/system")[0] == 200


# Runs in another container with `python3 -I -c`: what a peer gets from bphome's relay
# (:8180) and from the home app's own port (:8001).
BPHOME_PEER = """
import json, socket
out = {}
try:
    s = socket.create_connection(("bphome", 8180), timeout=5)
    s.sendall(b"GET /healthz HTTP/1.0\\r\\n\\r\\n")
    s.settimeout(5)
    try:
        out["relay"] = s.recv(64).decode("latin-1")
    except OSError as exc:
        out["relay"] = "error: " + exc.__class__.__name__
    s.close()
except OSError as exc:
    out["relay"] = "connect: " + exc.__class__.__name__
try:
    socket.create_connection(("bphome", 8001), timeout=5).close()
    out["direct"] = "connected"
except OSError as exc:
    out["direct"] = exc.__class__.__name__
print(json.dumps(out))
"""


def test_bphome_reachable_only_through_front(stack):
    """The home app's relay answers front and nobody else: from event-router, a2a-gateway (on
    internal) and project-state (on work), a connection to bphome:8180 is closed without an
    answer (its gateway logs the refusal), and bphome:8001, bound to bphome's own loopback,
    is refused for everyone, front included."""
    stack.wait_healthy()
    for peer in ("event-router", "a2a-gateway", "project-state"):
        proc = stack.exec(peer, ["python3", "-I", "-c", BPHOME_PEER])
        assert proc.returncode == 0, (peer, proc.stderr[-1000:])
        out = json.loads(proc.stdout)
        assert out["relay"] in ("", "error: ConnectionResetError"), (peer, out)
        assert out["direct"] == "ConnectionRefusedError", (peer, out)
    refused = [line for line in stack.logs("bphome").splitlines()
               if "refused a connection from" in line]
    assert len(refused) >= 3, refused
    assert all("(allowed: front and loopback)" in line for line in refused), refused
    proc = stack.exec("front", ["python3", "-I", "-c", BPHOME_PEER])
    assert proc.returncode == 0, proc.stderr[-1000:]
    out = json.loads(proc.stdout)
    assert out["relay"].startswith("HTTP/1.1 "), out
    assert out["direct"] == "ConnectionRefusedError", out
    # Through the published port the home app answers, and its own check is not routed.
    assert stack.http("/system")[0] == 200
    assert stack.http("/healthz/home")[0] == 404


# --- lights (calls 4 and 6) ------------------------------------------------------------


def test_light_red_when_service_stopped(stack):
    """event-router frozen inside its container (SIGSTOP; plan Revision 8 has no s6 to
    stop it, and a killed one is restarted by its gateway): its light turns red with the
    reason from its own check, as its gateway reports it, and a fix line; every other
    light stays green. /healthz is 503 while /healthz/front, the front container's own
    Docker check (Caddy's own answer), passes."""
    stack.wait_healthy()
    wait_all_healthy(stack)
    _, lights = page_lights(stack)
    # F2 (2026-11-30, "Own stack, auto-joined"): Code hardener's light, amber "not installed".
    assert sorted(lights) == sorted([*LIGHT_NAMES, OLLAMA_LIGHT, *EXPECTED_OUTSIDE_ABSENT])
    assert lights[OLLAMA_LIGHT]["reason"] == "ollama: not set yet: no Ollama address is stored"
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
        for name in NEEDS_OLLAMA:
            assert lights[name]["word"] == "Degraded", (name, lights[name])
        for name in sorted(set(HEALTHY_LIGHTS) - {"event-router", "metrics-engine"}
                           - set(NEEDS_OLLAMA)):
            assert lights[name]["word"] == "Healthy", (name, lights[name])
        assert lights["front"]["reason"] == "front: ok: caddy answers", lights["front"]
        assert lights["bphome"]["reason"].startswith("bphome: ok: the home app answers"), \
            lights["bphome"]
        assert '<span class="name">Dashboard</span>' in lights["bphome"]["body"], lights["bphome"]

        # /healthz is open, so it names the light and gives no reason (Milestone 3 spec,
        # open call 10); the reason is on the page, asserted above.
        status, body = stack.http("/healthz")
        # metrics-engine, amber above by its own check, is not healthy either (health.py).
        assert (status, body) == healthz_answer(len(LIGHT_NAMES),
                                                ("event-router", "metrics-engine")), body
        status, body = stack.http("/healthz/front")
        assert (status, body) == (200, "front: ok: caddy answers"), (status, body)
        # Docker's next check of -front reads /healthz/front, so it passes now.
        before = front_health(stack)["Log"][-1]["Start"]
        deadline = time.monotonic() + 40
        while (last := front_health(stack)["Log"][-1])["Start"] == before:
            assert time.monotonic() < deadline, "no new Docker health check of -front"
            time.sleep(2)
        assert last["ExitCode"] == 0, last
        assert last["Output"].startswith("healthcheck: ok: front: ok: caddy answers"), last
        assert stack.http("/healthz")[0] == 503
    finally:
        assert signal_service(stack, "event-router", "CONT")
    wait_light(stack, "event-router", "Healthy")
    wait_all_healthy(stack)
    assert stack.http("/healthz") == healthz_answer(len(LIGHT_NAMES))


def test_panel_isolated_when_source_down(stack):
    """Each source stopped in turn: its lights read Down, with "not reachable: <cause>"
    or "no answer within 4 s" (compose_harness.stopped_reason_ok), the last-good time and a
    fix line; every other light is unchanged; the page answers in under 2 s throughout."""
    stack.wait_healthy()
    wait_all_healthy(stack)
    # Plan Revision 8: each container is its own source, with its own one light.
    covers = {"postgres": ["postgres"], "qdrant": ["qdrant"], "valkey": ["valkey"],
              "event-router": ["event-router"], "a2a-gateway": ["a2a-gateway"],
              "authz-broker": ["authz-broker"],
              "markdown-for-agents": ["markdown-for-agents"],
              "egress": ["egress"],
              "project-state": ["project-state"],
              "runtime-security": ["runtime-security"],
              "metrics-engine": ["metrics-engine"], "compliance": ["compliance"],
              "docs-portal": ["docs-portal"], "agent-economics": ["agent-economics"],
              "memory": ["memory"], "memory-dashboard": ["memory-dashboard"],
              "memory-mcp": ["memory-mcp"]}
    for service, names in covers.items():
        stack.compose("stop", service, check=True, timeout_s=120)
        try:
            lights = wait_light(stack, names[0], "Down")
            took, lights = page_lights(stack)
            assert took < 2, f"GET / took {took:.2f}s with {service} stopped"
            for name in names:
                light = lights[name]
                assert light["word"] == "Down", (service, name, light)
                assert stopped_reason_ok(name, light["reason"]), (service, light)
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
            for name in (set(HEALTHY_LIGHTS) - set(names) - set(dependents) - set(store_users)
                         - set(NEEDS_OLLAMA)):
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
        # agent-economics' own check asks Valkey (USES_STORE).
        assert (status, body) == healthz_answer(len(LIGHT_NAMES),
                                                ("valkey", "agent-economics")), body
    finally:
        stack.compose("unpause", "valkey", check=True, timeout_s=60)
    wait_light(stack, "valkey", "Healthy")


# --- read-only (call 11) ---------------------------------------------------------------


def test_home_is_read_only(stack):
    """GET and HEAD only on every bphome route, through Caddy and directly at
    127.0.0.1:8001 in bphome's container; so too on /healthz/front, which Caddy answers
    itself; no API documentation; no cookie."""
    stack.wait_healthy()
    routes = home_routes()
    assert {"/", "/system", "/healthz"} <= set(routes)
    assert not {"/healthz/front", "/healthz/home"} & set(routes)
    for method in WRITE_METHODS:
        status, headers, _ = stack.fetch(method, "/healthz/front")
        assert (status, {k.lower(): v for k, v in headers}.get("allow")) == (405, "GET, HEAD"), \
            (method, status)
    assert stack.fetch("HEAD", "/healthz/front")[0] == 200
    paths = [*routes, "/static/app.css"]
    for path in paths:
        for method in WRITE_METHODS:
            status, headers, _ = stack.fetch(method, path)
            h = {k.lower(): v for k, v in headers}
            assert status == 405, (method, path, status)
            assert h.get("allow") == "GET, HEAD", (method, path, h)
    for method, path, status, headers, _ in direct(
            stack, [(m, p) for p in [*paths, "/healthz/home", "/elsewhere"] for m in WRITE_METHODS]):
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
    # No API documentation. A path that does not exist is 404 to a session, and without
    # one it is the gate's 302 /login like every closed path (Task 3.2: a client is told
    # what exists only after the gate), through Caddy and directly at the home app.
    # /docs/oauth2-redirect is the docs route's since W12, which asks the gate first too.
    for path in ("/openapi.json", "/redoc", "/docs/oauth2-redirect"):
        assert stack.http(path)[0] == 404, path
        status, headers, _ = stack.fetch("GET", path, session=False)
        assert (status, dict(headers).get("Location")) == (302, "/login"), (path, status)
    undocumented = [("GET", "/openapi.json"), ("GET", "/redoc"), ("GET", "/docs/")]
    for method, path, status, _, _ in direct(stack, undocumented, session=True):
        assert status == 404, (path, status)
    for method, path, status, headers, _ in direct(stack, undocumented):
        location = {k.lower(): v for k, v in headers}.get("location")
        assert (status, location) == (302, "/login"), (path, status, location)
    # /docs is the home app's own Documentation view, never FastAPI's API documentation.
    # Since W12 (2026-11-23) the view frames the portal from the front door's /docs/ (before
    # it said "Not in this frame yet", and "Not installed in this build" before Task 2.10).
    status, body = stack.http("/docs")
    assert status == 200 and "<h1>Documentation</h1>" in body, status
    assert '<iframe class="component" src="/docs/" title="Documentation"' in body, body[-800:]
    assert "Not in this frame yet" not in body and "Not installed in this build" not in body
    assert "swagger" not in body.lower() and "openapi" not in body.lower()


# --- secrets (Revision 4 hard limit; Revision 6, call 1) -----------------------------


def forms(value: str) -> list[str]:
    return [value, value[:16], value[-16:], urllib.parse.quote(value, safe=""),
            urllib.parse.quote_plus(value)]


def test_no_service_token_in_browser(stack_factory):
    """Seeded store credentials, their bphome copies, the derived Qdrant token, the
    project-state exporter's token (Task 1.8), metrics-engine's API token (Task 2.5),
    memory-dashboard's read token with its bphome copy (Task 2.2) and the home app's session
    key (Task 3.2): none in any body or header of any route, through Caddy or directly, with
    every light green and with one red, nor in the log of either front-door container
    (bphome's, where the collector logs, and front's)."""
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
    listing = stack.exec("bphome", ["ls", "/secrets/bphome"])
    # Every file the merged stack puts in bphome's directory, from the tables: the
    # shared-secrets copies to bphome (postgres bp-health, valkey health, project-state's
    # token, Task 2.5's metrics-engine API token for the outcomes panel, Task 2.2's
    # memory-dashboard read token for the Memory panel, Task 3.4's docs-portal token for the
    # front door's /auth/docs-portal answer), the derived Qdrant token and its own session
    # key (Task 3.2), and (W12) compliance's identity key, which signs /auth/compliance's
    # assertion, and its read-only summary token.
    assert listing.stdout.split() == ["compliance-identity-key", "compliance-summary-token",
                                      "docs-portal-token",
                                      "memory-dashboard-read-token",
                                      "metrics-engine-api-token", "postgres-bp-health", "project-state-token",
                                      "qdrant-token", "session-key", "valkey-health"], \
        listing.stdout
    values = dict(seeded)
    # Every file of the listing joins the search, the session key included (the merge of
    # Milestone 3): a file added to bphome's directory later is searched with no edit here.
    for name in listing.stdout.split():
        proc = stack.run("init", ["bphome", name], entrypoint=SECRET)
        assert proc.returncode == 0, f"secret bphome {name}: exit {proc.returncode}"
        values[f"bphome/{name}"] = proc.stdout.strip()
    # memory-dashboard's read token and docs-portal's token are init's own (not seeded):
    # their sources join the search. The search covers the home app's pages only, which
    # never carry the docs-portal copy (it goes to Caddy on /auth/docs-portal alone).
    proc = stack.run("init", ["docs-portal", "token"], entrypoint=SECRET)
    assert proc.returncode == 0, f"secret docs-portal token: exit {proc.returncode}"
    values["docs-portal/token"] = proc.stdout.strip()
    proc = stack.run("init", ["memory-dashboard", "read-token"], entrypoint=SECRET)
    assert proc.returncode == 0, f"secret memory-dashboard read-token: exit {proc.returncode}"
    values["memory-dashboard/read-token"] = proc.stdout.strip()
    proc = stack.run("init", ["compliance", "identity-key"], entrypoint=SECRET)
    assert proc.returncode == 0, f"secret compliance identity-key: exit {proc.returncode}"
    values["compliance/identity-key"] = proc.stdout.strip()
    assert values["bphome/compliance-identity-key"] == values["compliance/identity-key"], \
        "copy differs"
    proc = stack.run("init", ["compliance", "summary-token"], entrypoint=SECRET)
    assert proc.returncode == 0, f"secret compliance summary-token: exit {proc.returncode}"
    values["compliance/summary-token"] = proc.stdout.strip()
    assert values["bphome/compliance-summary-token"] == values["compliance/summary-token"], \
        "copy differs"
    assert values["bphome/postgres-bp-health"] == seeded["postgres/bp-health"], "copy differs"
    assert values["bphome/valkey-health"] == seeded["valkey/health"], "copy differs"
    assert values["bphome/project-state-token"] == seeded["project-state/token"], "copy differs"
    assert values["bphome/metrics-engine-api-token"] == seeded["metrics-engine/api-token"], \
        "copy differs"
    assert values["bphome/memory-dashboard-read-token"] == \
        values["memory-dashboard/read-token"], "copy differs"
    assert values["bphome/docs-portal-token"] == values["docs-portal/token"], "copy differs"
    assert len(values["bphome/qdrant-token"].split(".")) == 3, "the token is not a JWT"

    paths = [*home_routes(), "/static/app.css", "/nowhere", "/api/event-router/health"]

    def search(when: str) -> int:
        blobs = []
        for path in paths:
            for method in ("GET", "HEAD", "POST"):
                status, headers, body = stack.fetch(method, path)
                blobs.append((f"{method} {path} via Caddy", body + json.dumps(headers)))
        for method, path, _, headers, body in direct(
                stack, [(m, p) for p in [*paths, "/healthz/home"] for m in ("GET", "HEAD", "POST")],
                session=True):
            blobs.append((f"{method} {path} direct", body + json.dumps(headers)))
        for label, value in values.items():
            for form in forms(value):
                for where, blob in blobs:
                    assert form not in blob, f"{label} ({when}) in {where}"
        return len(blobs)

    assert search("all green") == 2 * 3 * len(paths) + 3
    # With a light red, its reason comes from an error; still nothing.
    stack.compose("stop", "valkey", check=True, timeout_s=120)
    try:
        wait_light(stack, "valkey", "Down")
        search("valkey stopped")
    finally:
        stack.compose("start", "valkey", check=True, timeout_s=300)
    for service in ("bphome", "front"):
        log = stack.logs(service)
        for label, value in values.items():
            assert value not in log and value[:16] not in log, f"{label} in the {service} log"
