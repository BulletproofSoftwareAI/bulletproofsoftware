"""Task 2.2 (M8, M10, M11, M12, M14): memory-dashboard in its own container, and what the user
sees of it.

memory v1.1.22's dashboard runs non-root (uid 7106, the -python-services image's table) on
127.0.0.1:8092 inside -memory-dashboard. Its gateway, stack-gateway, is the entrypoint: it
starts the dashboard as its one child and is the container's only listener (relay :8180,
health :8099), accepting only bphome (since the merge of Milestone 3). Its one secrets directory, /secrets/memory-dashboard
(group 7010), holds its session secret and read token (both generated there), init's copy of
memory's Postgres password and the read-only Qdrant token first start derives for it; the
launcher hands all four to the dashboard only as *_FILE. The Memgraph probe is off and no one
can log in (no password hash; the front door routes none of its pages).

The checks every service container gets (Revision 8, step B, call 10 f): the health check
passes and auth is enforced; `id -u` is the table's uid; `ls /secrets` shows only its own
directory; its loopback port refuses another container; its relay answers bphome and gives a
container the allow-list does not name nothing. Then the home app: the Memory dashboard
light (M12) and the Memory panel with its two "off" lines (M11), and the Ollama relay (its own container since the merge),
off by default (M10).

Secrets are read only into this process's memory and never printed or put in an argv: the
read token goes to the in-stack client on stdin.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
import uuid

import pytest

from compose_harness import OLLAMA_STUB_FILE, OLLAMA_STUB_URL, HarnessError, signal_service
from test_home import OLLAMA_LIGHT, wait_light
from test_lights import with_required_models

pytestmark = pytest.mark.container

SECRET = "/opt/bp/lib/secret"
SERVICE = "memory-dashboard"
UID, GID = "7106", "7010"
OK = ("memory-dashboard: ok: Qdrant, memory's Postgres and the decisions pool connected; "
      "read token held; Memgraph probe off")
LIGHT = re.compile(r'<li class="light" data-light="memory-dashboard" data-state="([a-z]+)">(.*?)</li>',
                   re.S)
PANEL = re.compile(r'<section class="grid" data-panel="memory" data-state="([a-z]+)"[^>]*>'
                   r'(.*?)</section>', re.S)


@pytest.fixture
def ollama_stack(stack_factory, tmp_path):
    """A stack with the stub Ollama on edge listing every model this release needs
    (test_lights.with_required_models), set up through the real form, as test_lights'
    set_up_stack: ollama.json holds the stub's address, so the Ollama light can be green.
    Only the tests that read memory's light take it; the others keep the plain stack."""
    stack = stack_factory(extra_files=[OLLAMA_STUB_FILE, with_required_models(tmp_path)])
    stack.wait_healthy(setup=False)
    stack.setup_through_form()
    return stack


def read_secret(stack, service: str, name: str) -> str:
    proc = stack.run("init", [service, name], entrypoint=SECRET)
    assert proc.returncode == 0, f"secret {service} {name} failed (stderr withheld)"
    value = proc.stdout.strip()
    assert len(value) >= 43, f"the {service} {name} secret is shorter than 43 characters"
    return value


def inspect(stack, service: str, fmt: str) -> str:
    cid = stack.compose("ps", "-aq", service, check=True).stdout.strip()
    proc = subprocess.run(["docker", "inspect", "-f", fmt, cid], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


HEALTH_FROM_BPHOME = ("import http.client as h, sys; c = h.HTTPConnection('memory-dashboard', 8099, "
                     "timeout=10); c.request('GET', sys.argv[1]); r = c.getresponse(); "
                     "print(r.status); sys.stdout.write(r.read().decode())")
# A request through the dashboard's relay, from bphome, with the read token from stdin as a
# Bearer header (empty stdin: none).
DASHBOARD_FROM_BPHOME = """
import http.client as h, sys
token = sys.stdin.read().strip()
method, path = sys.argv[1], sys.argv[2]
headers = {"Authorization": "Bearer " + token} if token else {}
body = b"{}" if method == "POST" else None
if method == "POST":
    headers["Content-Type"] = "application/json"
c = h.HTTPConnection("memory-dashboard", 8180, timeout=30)
c.request(method, path, body=body, headers=headers)
r = c.getresponse()
print(r.status)
print(r.getheader("location") or "")
sys.stdout.write(r.read(200000).decode("utf-8", "replace"))
"""


def gateway_health(stack, path: str) -> tuple[int, str]:
    proc = stack.exec("bphome", ["python3", "-I", "-c", HEALTH_FROM_BPHOME, path])
    assert proc.returncode == 0, proc.stderr
    status, body = proc.stdout.split("\n", 1)
    return int(status), body


def dashboard(stack, method: str, path: str, token: str = "") -> tuple[int, str, str]:
    proc = stack.exec("bphome", ["python3", "-I", "-c", DASHBOARD_FROM_BPHOME, method, path],
                      stdin=token)
    assert proc.returncode == 0, proc.stderr[-500:]
    status, location, body = proc.stdout.split("\n", 2)
    return int(status), location, body


RELAY_STATUS_FROM_BPHOME = (
    "import http.client as h; c = h.HTTPConnection('ollama-relay', 8180, timeout=10); "
    "c.request('GET', '/relay/status'); r = c.getresponse(); print(r.status); "
    "print(r.read().decode().strip())")


def test_the_ollama_relay_uses_the_address_setup_stored(ollama_stack):
    """W12, option (a) (2026-11-23): set up through the real form with the stub's address
    and no BP_OLLAMA_URL, the relay reads /settings/ollama-url (bphome's 0440 copy of
    ollama.json's address) and is on (setup), relaying the stub. BP_OLLAMA_URL would
    override it (tests/unit/test_ollama_relay.py)."""
    stack = ollama_stack
    want = f"ollama-relay: on (setup): relaying {OLLAMA_STUB_URL} on :11434"
    deadline = time.monotonic() + 60
    while want not in stack.logs("ollama-relay") and time.monotonic() < deadline:
        time.sleep(2)
    assert want in stack.logs("ollama-relay"), stack.logs("ollama-relay")[-2000:]
    listing = stack.exec("bphome", ["ls", "-ln", "/settings"])
    assert listing.returncode == 0, listing.stderr
    assert re.search(r"^-r--r----- +1 +7108 +7019 .* ollama-url$", listing.stdout, re.M), \
        listing.stdout
    reply = stack.exec("bphome", ["python3", "-I", "-c", RELAY_STATUS_FROM_BPHOME])
    assert reply.returncode == 0, reply.stderr[-500:]
    assert reply.stdout.split("\n")[:2] == ["200", "ollama-relay: on (setup)"], reply.stdout


def test_memory_dashboard_health_check_passes(stack):
    """Call 10 f: Docker's health check passes, the gateway's one verdict is green with the
    dashboard's own check line, and the relay reached the dashboard itself (its marker)."""
    stack.wait_healthy()
    assert inspect(stack, SERVICE, "{{.State.Health.Status}}") == "healthy"
    last = json.loads(inspect(stack, SERVICE, "{{json .State.Health.Log}}"))[-1]
    assert (last["ExitCode"], last["Output"].strip()) == (
        0, "healthcheck: ok: memory-dashboard stack-gateway"), last
    assert gateway_health(stack, "/healthz") == (
        200, f"stack-gateway: ok: memory-dashboard: {OK}; relay :8180 reaches memory-dashboard "
             f"(GET /health: HTTP 200, claude_memory_pg)\n")
    status, body = gateway_health(stack, "/healthz/services")
    report = json.loads(body)
    assert status == 200, report
    assert [(s["name"], s["state"], s["reason"], s["restarts"]) for s in report["services"]] == [
        ("memory-dashboard", "green", OK, 0)], report
    status, _, body = dashboard(stack, "GET", "/health")
    health = json.loads(body)
    assert status == 200 and health["status"] == "ok", health
    assert (health["memgraph"], health["decisions_db"], health["claude_memory_pg"],
            health["qdrant"]) == ("disabled", "ok", "ok", "ok"), health


def test_memory_dashboard_takes_the_read_token_on_its_three_routes_only(stack):
    """M8 and M11: no credential is 401; the read token opens GET /api/stats, /api/recent and
    /api/decisions and is 403 on any other route or method; nobody can log in. W12: the
    trusted-header mode is on, so the password form is refused outright (memory v1.1.25,
    packages/dashboard/app/main.py:681-682: 403, "Password sign-in is off")."""
    stack.wait_healthy()
    token = read_secret(stack, SERVICE, "read-token")
    assert dashboard(stack, "GET", "/api/stats")[0] == 401
    for path in ("/api/stats", "/api/recent?limit=5", "/api/decisions"):
        status, _, body = dashboard(stack, "GET", path, token)
        assert status == 200, (path, status, body[:200])
        assert isinstance(json.loads(body), dict), path
    for method, path in (("GET", "/api/memories"), ("GET", "/api/audit"), ("POST", "/api/search"),
                         ("GET", "/"), ("GET", "/health")):
        assert dashboard(stack, method, path, token)[0] == 403, (method, path)
    # The trusted-header mode refuses every password sign-in, whatever is sent.
    proc = stack.exec("bphome", ["python3", "-I", "-c",
                                "import http.client as h, urllib.parse as u; "
                                "c = h.HTTPConnection('memory-dashboard', 8180, timeout=10); "
                                "c.request('POST', '/login', body=u.urlencode({'username': 'admin', "
                                "'password': 'x'}), headers={'Content-Type': "
                                "'application/x-www-form-urlencoded'}); r = c.getresponse(); "
                                "print(r.status, r.getheader('location')); "
                                "print(r.read().decode())"])
    status_line, body = proc.stdout.split("\n", 1)
    assert status_line.split() == ["403", "None"], proc.stdout
    assert "Password sign-in is off" in body, proc.stdout
    assert token not in stack.logs(), "the read token appears in the stack's logs"


def test_memory_dashboard_runs_as_its_user_and_sees_only_its_own_secrets(stack):
    """Calls 2 and 5: uid 7106; its directory holds its five files, 440 in group 7010; the
    copy equals memory's Postgres password, bphome's copy equals the read token, and the
    Qdrant credential is the derived token, not Qdrant's key."""
    stack.wait_healthy()
    assert stack.exec(SERVICE, ["id", "-u"]).stdout.strip() == UID
    proc = stack.exec(SERVICE, ["ls", "-A", "/secrets"])
    assert (proc.returncode, proc.stdout.split()) == (0, ["memory-dashboard"]), proc
    proc = stack.exec(SERVICE, ["ls", "-A", "/secrets/memory-dashboard"])
    names = ["memory-audit-key", "memory-pg-password", "qdrant-token", "read-token",
             "session-secret"]
    assert proc.stdout.split() == names, proc.stdout
    for name in names:
        meta = stack.exec(SERVICE, ["stat", "-c", "%a %g", f"/secrets/memory-dashboard/{name}"])
        assert meta.stdout.split() == ["440", GID], (name, meta)
        assert stack.exec(SERVICE, ["sh", "-c", f": > /secrets/memory-dashboard/{name}"]).returncode != 0
    assert read_secret(stack, SERVICE, "memory-pg-password") == read_secret(stack, "memory",
                                                                            "pg-password")
    assert read_secret(stack, "bphome", "memory-dashboard-read-token") == \
        read_secret(stack, SERVICE, "read-token")
    assert read_secret(stack, SERVICE, "qdrant-token") != read_secret(stack, "qdrant", "api-key")
    for container in ("front", "workspace", "project-state", "event-router", "a2a-gateway",
                      "memory"):
        proc = stack.exec(container, ["sh", "-c", "test -e /secrets/memory-dashboard"])
        assert proc.returncode != 0, f"{container} mounts memory-dashboard's secrets"


QDRANT_WITH_TOKEN = """
import http.client as h
token = open("/secrets/memory-dashboard/qdrant-token").read().strip()
out = []
for method, path, body in (("GET", "/collections", None),
                           ("POST", "/collections/claude_memories/points/count", b"{}"),
                           ("PUT", "/collections/bp_dashboard_write_probe",
                            b'{"vectors": {"size": 4, "distance": "Cosine"}}'),
                           ("POST", "/collections/claude_memories/points/delete",
                            b'{"points": [1]}')):
    c = h.HTTPConnection("qdrant", 6333, timeout=10)
    c.request(method, path, body=body, headers={"api-key": token, "Content-Type": "application/json"})
    out.append(c.getresponse().status)
print(" ".join(map(str, out)))
"""


def test_the_dashboard_s_qdrant_token_reads_every_collection_and_writes_none(stack):
    """M8 and M9: the derived token (global read access) lists the collections and counts
    points, and Qdrant refuses it a new collection and a delete."""
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["python3", "-I", "-c", QDRANT_WITH_TOKEN])
    assert proc.returncode == 0, proc.stderr[-500:]
    assert proc.stdout.split() == ["200", "200", "403", "403"], proc.stdout


def test_memory_dashboard_credentials_are_in_no_argv_environment_or_log(stack):
    stack.wait_healthy()
    values = [read_secret(stack, SERVICE, n) for n in ("session-secret", "read-token",
                                                       "memory-pg-password", "qdrant-token",
                                                       "memory-audit-key")]
    proc = stack.exec(SERVICE, ["sh", "-c", "for p in /proc/[0-9]*; do cat $p/cmdline "
                                "$p/environ 2>/dev/null; echo; done"])
    assert proc.returncode == 0 and proc.stdout.strip(), proc.stderr
    environ = proc.stdout
    config = stack.compose("config", "--format", "json", check=True).stdout
    logs = stack.logs()
    for value in values:
        assert value not in environ, "a credential is in a process argv or environment"
        assert value not in config and value not in logs
    assert "SESSION_SECRET_FILE=/secrets/memory-dashboard/session-secret" in environ
    assert "QDRANT_API_KEY_FILE=/secrets/memory-dashboard/qdrant-token" in environ
    assert "BPM_AUDIT_KEY_FILE=/secrets/memory-dashboard/memory-audit-key" in environ
    assert "MEMGRAPH_PROBE_ENABLED=false" in environ and "DASHBOARD_PASS_HASH" not in environ


def test_memory_dashboard_listens_on_loopback_and_only_bphome_reaches_it(stack):
    """Calls 3 and 4: 8092 is bound to the container's loopback only; the relay answers
    bphome (and, since W12, front, for /memory/*) and a store on the same network gets no
    answer."""
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["sh", "-c",
                                "awk 'NR > 1 && $4 == \"0A\" {print $2}' /proc/net/tcp /proc/net/tcp6"])
    listening = {a for a in proc.stdout.split() if not a.startswith("0B00007F:")}
    assert "0100007F:1F9C" in listening, listening
    assert {a.rsplit(":", 1)[1] for a in listening} == {"1F9C", "1FF4", "1FA3"}, listening
    probe = ('exec 3<>/dev/tcp/memory-dashboard/{port} || exit 7; '
             'printf "GET /health HTTP/1.0\\r\\n\\r\\n" >&3; timeout 5 head -c 12 <&3')
    direct = stack.exec("qdrant", ["bash", "-c", probe.format(port=8092)])
    assert direct.returncode == 7 and "Connection refused" in direct.stderr, direct
    relayed = stack.exec("qdrant", ["bash", "-c", probe.format(port=8180)])
    assert relayed.stdout == "", relayed.stdout
    assert "refused a connection from" in stack.logs(SERVICE)
    assert dashboard(stack, "GET", "/health")[0] == 200


PEER_PROBE = """
import json, socket
out = {}
s = socket.create_connection(("memory-dashboard", 8180), timeout=5)
out["ip"] = s.getsockname()[0]
s.sendall(b"GET /health HTTP/1.0\\r\\n\\r\\n")
s.settimeout(5)
try:
    out["reply"] = s.recv(64).decode("latin-1")
except OSError as exc:
    out["reply"] = "error: " + exc.__class__.__name__
s.close()
print(json.dumps(out))
"""


def test_memory_dashboard_gateway_refuses_a_container_not_in_its_allow_list(stack):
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
    refused = [line for line in stack.logs(SERVICE).splitlines()
               if re.search(rf"refused a connection from {re.escape(out['ip'])} ", line)]
    assert refused == [f"stack-gateway: refused a connection from {out['ip']} (allowed: front, "
                       f"bphome and loopback)"], refused


def light(stack) -> tuple[str, str]:
    status, html = stack.http("/system")
    assert status == 200, status
    m = LIGHT.search(html)
    assert m, "no memory-dashboard light on /system"
    return m.group(1), m.group(2)


def wait_light_state(stack, want: str, timeout_s: float = 60) -> str:
    deadline = time.monotonic() + timeout_s
    while True:
        state, body = light(stack)
        if state == want:
            return body
        if time.monotonic() >= deadline:
            raise HarnessError(f"the memory-dashboard light did not turn {want} within "
                               f"{timeout_s}s; last: {state}")
        time.sleep(1)


def panel(stack) -> tuple[str, str]:
    status, html = stack.http("/memory")
    assert status == 200, status
    m = PANEL.search(html)
    assert m, "no summary on the Memory page"
    return m.group(1), m.group(2)


def wait_panel(stack, want: str, timeout_s: float = 60) -> str:
    deadline = time.monotonic() + timeout_s
    while True:
        state, body = panel(stack)
        if state == want:
            return body
        if time.monotonic() >= deadline:
            raise HarnessError(f"the Memory panel did not turn {want} within {timeout_s}s; "
                               f"last: {state}")
        time.sleep(1)


NOTES = ['<li class="note" data-state="green">Rekor publication: off. Proofs stay in this stack.</li>',
         '<li class="note" data-state="green">Memgraph probe: off. This stack runs no graph tier.</li>']


def test_home_shows_memory_dashboard(ollama_stack):
    """M11 and M12: the System panel's Memory dashboard light is green with the dashboard's
    own check line; the Memory page's summary is live with its two off lines. Frozen
    (SIGSTOP), the light turns red with a fix line and the panel turns to its error state
    with a fixed line and the dashboard's fix, never the dashboard's text, while memory's
    light stays green; both recover. memory needs a model from the user's Ollama
    (home/bphome/lights.py, NEEDS), so the stack is set up through the real form against the
    stub Ollama listing every required model (ollama_stack), and the Ollama light is green
    before memory's is read."""
    stack = ollama_stack
    body = wait_light_state(stack, "green")
    assert '<span class="name">Memory dashboard</span>' in body, body
    assert f'<span class="reason">{OK.replace(chr(39), "&#39;")}</span>' in body, body
    live = wait_panel(stack, "live")
    assert re.search(r'<p class="total"><b>[\d,]+</b> memor(y|ies)</p>', live), live
    for row in ("Added today", "Disagreements to look at"):
        assert re.search(rf"<span>{row}</span> <b>[\d,]+</b>", live), live
    for note in NOTES:
        assert note in live, live
    token = read_secret(stack, "bphome", "memory-dashboard-read-token")
    assert token not in stack.http("/")[1] and token not in stack.http("/memory")[1]
    wait_light(stack, OLLAMA_LIGHT, "Healthy")
    assert signal_service(stack, SERVICE, "STOP")
    try:
        body = wait_light_state(stack, "red")
        assert ('<span class="fix">Fix: Run docker compose logs memory-dashboard to see why, '
                'then docker compose up -d memory-dashboard</span>') in body, body
        down = wait_panel(stack, "down")
        # Frozen, the dashboard accepts and never answers: the panel's 3.5 s cap or the
        # read's own 3.5 s timeout ends the ask, whichever fires first; both are fixed lines.
        assert re.search(r"<p>The memory dashboard (did not answer within 3\.5 s|is not "
                         r"reachable: [^<]{1,120})\.</p>", down), down
        assert "docker compose logs memory-dashboard" in down
        for note in NOTES:
            assert note in down, down
        status, html = stack.http("/system")
        assert re.search(r'data-light="memory" data-state="green"', html), "memory"
    finally:
        assert signal_service(stack, SERVICE, "CONT")
    wait_light_state(stack, "green")
    wait_panel(stack, "live")


RELAY_FROM = """
import socket, sys
s = socket.create_connection(("ollama-relay", 8180), timeout=5)
s.sendall(b"GET /api/tags HTTP/1.1\\r\\nHost: ollama-relay\\r\\n\\r\\n")
s.settimeout(10)
out = b""
try:
    while chunk := s.recv(65536):
        out += chunk
except OSError:
    pass
print(out.decode("latin-1")[:400])
"""


def test_the_ollama_relay_is_off_by_default(stack):
    """M10: with no BP_OLLAMA_URL and no address stored by setup (this stack's admin is
    seeded, so ollama.json and /settings/ollama-url are absent) the relay, in its own
    container since the merge of Milestone 3, says it is off and answers every Ollama route 503 with a fixed body, so
    memory and the dashboard reach no Ollama (the dashboard's /health reports it
    unreachable). The relay's container stays healthy (off is a state it was set to) and so
    does the rest of the stack. A container its gateway does not let in (metrics-engine)
    gets no answer, and the relay's own port is not on the network."""
    stack.wait_healthy()
    logs = stack.logs("ollama-relay")
    assert ("ollama-relay: off: no Ollama address is set (BP_OLLAMA_URL is empty, and setup "
            "has stored none); on :11434 every request but /relay/status is answered 503"
            in logs), logs[-2000:]
    reply = stack.exec(SERVICE, ["python3", "-I", "-c", RELAY_FROM])
    assert reply.returncode == 0, reply.stderr[-1000:]
    assert reply.stdout.startswith("HTTP/1.1 503 "), reply.stdout
    assert "the relay is off: no usable Ollama address is set (BP_OLLAMA_URL)" in reply.stdout
    outsider = stack.exec("metrics-engine", ["python3", "-I", "-c", RELAY_FROM])
    assert outsider.returncode == 0 and outsider.stdout.strip() == "", outsider.stdout
    direct = stack.exec(SERVICE, ["python3", "-I", "-c",
                                  "import socket\ntry:\n    socket.create_connection(("
                                  "'ollama-relay', 11434), timeout=5)\n    print('open')\n"
                                  "except OSError as e:\n    print(type(e).__name__)"])
    assert direct.stdout.strip() == "ConnectionRefusedError", direct.stdout
    health = json.loads(dashboard(stack, "GET", "/health")[2])
    assert health["ollama"] == "unreachable" and health["status"] == "ok", health


# --- Task 3.4: trust between the front door and the dashboard (docs/trust.md) -------------
# Not built. components.lock pins memory v1.1.23 (7b0653b; v1.1.22 from Task 3.4, coordinator
# ruling 2026-11-20, whose trusted-header code v1.1.23 keeps), whose dashboard has cookie login and a trusted-header sign-in
# (packages/dashboard/app/main.py:601-695, app/trusted_header.py): on only when
# DASHBOARD_TRUSTED_HEADER_FILE names a root-owned file that holds the header's name; the
# header is honoured only from a loopback peer and only for DASHBOARD_USER, which must be set;
# in that mode password login and cookies are refused; with it on, FORWARDED_ALLOW_IPS in the
# environment refuses the start, and uvicorn runs with --no-proxy-headers. In the stack the mode
# is OFF (tests/unit/test_memory_dashboard_runtime.py pins it) and the front door routes none of
# the dashboard's pages. Owner's ruling, 2026-11-20 (Q2, "Not in release one"): the front door
# routes neither the memory dashboard's UI nor bpcd's portal UI in release one; the home
# page's panels cover both. Routing, and sub-path support for the dashboard, go to release
# two (the record of 2026-11-20; W12 supersedes it, below).



# W12 (2026-11-23) routes the dashboard: the two tests this section held as skipped
# scaffolding are tests/container/test_frames.py's, under the same names.
