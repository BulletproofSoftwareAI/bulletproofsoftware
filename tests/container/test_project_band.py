"""Task 1.8 against the real stack: the project-state exporter and the current-project
band (plan Revision 6, calls 2, 8, 15, 16, 17, 19 and 20; docs/dashboard.md checks 2 to 6).

Milestone 4, slice S8: the exporter runs in its own container, project-state (the
-workspace image, uid 7300), as the one child of stack-gateway. It binds 127.0.0.1:8300
inside that container; the gateway relays project-state:8180 to it and lets only bphome
in, and answers the container's health on :8099, which is the light "Project state". The
band's own request (GET /v1/summary through the relay, with the token) is the band's entry
"project-band".

/work is seeded through a throwaway container from the locally built init image
(Stack.seed_work), as the terminal's user will write it from Milestone 4 on. The band
is read from GET / through the front door; the exporter is asked directly from bphome's
container (the home app, Milestone 3, slice S1), from a throwaway container on the work
network, and from -event-router and -front, which are not on it.
Assertion messages never carry a token: only names, statuses and reasons.
"""

from __future__ import annotations

import base64
import html as htmllib
import json
import re
import shlex
import subprocess
import time
import uuid

import pytest

from compose_harness import REPO_ROOT, HarnessError, stopped_reason_ok

pytestmark = pytest.mark.container

SECRET = "/opt/bp/lib/secret"
FIXTURE = REPO_ROOT / "tests" / "unit" / "fixtures" / "project-state" / "conductor-state.json"
STATE = "conductor-state.json"
BAND = re.compile(r'<section class="panel band" data-panel="project" data-state="([a-z]+)"'
                  r'[^>]*>(.*?)</section>', re.S)
BAND_EMPTY = ("No project yet. A conductor run appears here as soon as a project folder in "
              "the workspace holds its conductor-state.json.")
HOSTILE = '<script>alert(1)</script><img src=x onerror=alert(2)><a href="javascript:alert(3)">x</a>'

# Runs in the seeding container (python3 -I -c): writes the entries on stdin under /work.
SEED = r'''
import base64, json, os, sys
entries = json.load(sys.stdin)
for e in entries:
    p = os.path.join("/work", e["path"])
    os.makedirs(os.path.dirname(p), exist_ok=True)
    kind = e["kind"]
    if kind == "file":
        with open(p, "wb") as f:
            f.write(base64.b64decode(e["data"]))
    elif kind == "big":
        with open(p, "wb") as f:
            f.write(b'{"project_name": "' + b"z" * e["size"] + b'"}')
    elif kind == "symlink":
        os.symlink(e["target"], p)
    elif kind == "fifo":
        os.mkfifo(p)
    elif kind == "hardlink":
        os.link(os.path.join("/work", e["target"]), p)
    if "mtime" in e:
        os.utime(p, (e["mtime"], e["mtime"]), follow_symlinks=False)
print("seeded", len(entries))
'''

# Runs in a container (python3 -I -c): GET /v1/summary on project-state:8180, the relay of
# the exporter's gateway, with the token on stdin (or none), as raw HTTP, and prints JSON
# {label: first line or the error}. "direct" is the exporter's own port from outside its
# container, where nothing may listen: the exporter binds its own loopback only.
ASK = r'''
import json, socket, sys
token = sys.stdin.read().strip()
out = {}
try:
    socket.create_connection(("project-state", 8300), timeout=8).close()
    out["direct"] = ["connected", ""]
except OSError as exc:
    out["direct"] = ["error", exc.__class__.__name__]
for label, header in (("token", f"Authorization: Bearer {token}\r\n"), ("none", ""),
                      ("wrong", "Authorization: Bearer not-the-token\r\n")):
    try:
        s = socket.create_connection(("project-state", 8180), timeout=8)
        s.sendall(f"GET /v1/summary HTTP/1.1\r\nHost: project-state\r\n{header}\r\n".encode())
        data = b""
        try:
            while chunk := s.recv(65536):
                data += chunk
        except ConnectionResetError:
            pass
        s.close()
        head, _, body = data.partition(b"\r\n\r\n")
        out[label] = [head.split(b"\r\n")[0].decode("latin-1"), body[:4000].decode("utf-8", "replace")]
    except OSError as exc:
        out[label] = ["error", exc.__class__.__name__]
print(json.dumps(out))
'''


# Runs in bphome (python3 -I -c): the exporter's gateway's health report, as the light reads it.
HEALTH = r'''
import http.client
conn = http.client.HTTPConnection("project-state", 8099, timeout=8)
conn.request("GET", "/healthz/services")
print(conn.getresponse().read().decode())
'''


def file_entry(path: str, doc, mtime: float | None = None) -> dict:
    data = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
    entry = {"kind": "file", "path": path, "data": base64.b64encode(data).decode()}
    if mtime is not None:
        entry["mtime"] = mtime
    return entry


def seed(stack, entries: list[dict]) -> None:
    stack.seed_work(f"exec python3 -I -c {shlex.quote(SEED)}", json.dumps(entries).encode())


def band(stack) -> tuple[str, str]:
    status, html = stack.http("/project")
    assert status == 200, f"GET /project answered {status}"
    m = BAND.search(html)
    assert m, "no band on the page"
    return m.group(1), m.group(2)


def wait_band(stack, state: str, contains: str = "", timeout_s: float = 60) -> str:
    deadline = time.monotonic() + timeout_s
    while True:
        got, body = band(stack)
        if got == state and contains in body:
            return body
        if time.monotonic() >= deadline:
            raise HarnessError(f"the band did not read {state!r} with {contains[:60]!r} within "
                               f"{timeout_s}s; last: {got}: {re.sub(r'<[^>]+>', ' ', body)[:600]}")
        time.sleep(2)


def wait_band_stopped(stack, timeout_s: float = 60) -> str:
    """The band reads down with one of the two reasons of a stopped container's source
    (compose_harness.stopped_reason_ok), on its one "now" line."""
    deadline = time.monotonic() + timeout_s
    while True:
        got, body = band(stack)
        now = [htmllib.unescape(r) for r in re.findall(r'<p class="now">([^<]*)</p>', body)]
        if got == "down" and len(now) == 1 and stopped_reason_ok("project-band", now[0]):
            return body
        if time.monotonic() >= deadline:
            raise HarnessError(f"the band did not read 'down' with a stopped container's reason "
                               f"within {timeout_s}s; last: {got}: {now}")
        time.sleep(2)


def light(stack, name: str) -> tuple[str, str]:
    _, html = stack.http("/system")
    m = re.search(rf'<li class="light" data-light="{name}" data-state="([a-z]+)">(.*?)</li>',
                  html, re.S)
    assert m, f"no {name} light"
    return m.group(1), m.group(2)


def wait_light(stack, name: str, contains: str, timeout_s: float = 60) -> tuple[str, str]:
    """light() once its reason holds ``contains``: the light is the collector's verdict of
    its last round (its "Checked:" time), not a read made for the page."""
    deadline = time.monotonic() + timeout_s
    while True:
        state, reason = light(stack, name)
        if contains in reason:
            return state, reason
        if time.monotonic() >= deadline:
            raise HarnessError(f"the {name} light did not read {contains!r} within "
                               f"{timeout_s}s; last: {state}: "
                               f"{re.sub(r'<[^>]+>', ' ', reason)[:600]}")
        time.sleep(2)


def read_secret(stack, service: str, name: str) -> str:
    proc = stack.run("init", [service, name], entrypoint=SECRET)
    assert proc.returncode == 0, f"secret {service} {name}: exit {proc.returncode}"
    return proc.stdout.strip()


# --- the band -----------------------------------------------------------------------------


def test_band_shows_latest_run(stack):
    stack.wait_healthy()
    now = time.time()
    doc = json.loads(FIXTURE.read_text())
    seed(stack, [file_entry(f"older/{STATE}", {"project_name": "an older run"}, now - 86400),
                 file_entry(f"sample/{STATE}", doc, now - 3 * 3600),
                 {"kind": "file", "path": "notes/readme.txt",
                  "data": base64.b64encode(b"not a run").decode()}])
    body = wait_band(stack, "run", "sample-project")
    assert '<h2 id="band-title">sample-project</h2>' in body
    assert "an older run" not in body and "1 other run in the workspace." in body
    assert "Now: step 10, Step name (in progress). Last update 3 h ago." in body
    states = re.findall(r'<li data-state="([a-z]+)"', body)
    assert states == ["done", "current"] + ["upcoming"] * 9, states
    assert "Tasks: 30 done, 0 blocked, 0 failed" in body  # completed_tasks and task_queue
    assert ('<span class="gname" title="spec_alignment">spec alignment</span> '
            '<span class="stamp" data-kind="ok">pass</span>') in body
    # workflow_initiator holds free text, not a status: not a gate, and no chip for it.
    assert "workflow_initiator" not in body and "Text 325" not in body
    # The band is read for each page; the light is the collector's last round, which can
    # predate the seed: wait for a round that saw it.
    state, reason = wait_light(stack, "project-state", "(a current run")
    # The light is the gateway's one verdict (child, the exporter's own check, relay probe);
    # green, its reason is the check's line.
    assert state == "green", reason
    assert "project-state: ok: the exporter read /work (a current run, 0 skipped)" in reason, reason

    # The older run becomes the newest: the band follows within a collector round or two.
    seed(stack, [file_entry(f"older/{STATE}", {"project_name": "an older run"}, time.time())])
    body = wait_band(stack, "run", "an older run", timeout_s=40)
    assert '<h2 id="band-title">an older run</h2>' in body and "sample-project" not in body


def test_band_empty_state_without_run(stack):
    stack.wait_healthy()
    seed(stack, [{"kind": "file", "path": "a-project/README.md",
                  "data": base64.b64encode(b"no state file here").decode()}])
    body = wait_band(stack, "empty")
    assert '<span class="word" data-state="empty">No run yet</span>' in body
    assert BAND_EMPTY in body
    state, reason = light(stack, "project-state")
    assert state == "green" and "(no run yet" in reason, reason


def test_project_state_is_untrusted(stack):
    """docs/dashboard.md check 4 and call 16: markup, control characters and a
    javascript: link in every field render as inert text; a 5 MB file, a symbolic link
    to the exporter's own token, a linked folder, a FIFO and a hard link are skipped with
    their reasons, and the exporter keeps answering."""
    stack.wait_healthy()
    token = read_secret(stack, "project-state", "token")
    text = HOSTILE + "\x00\x1b[31m\u202e" + "y" * 400
    hostile = {"project_name": text, "phases_planned": [{"number": 1, "name": text}, text],
               "current_phase": 1, "current_step": {"number": 2, "name": text, "status": text},
               "completed_tasks": [text], "blocked_tasks": [{"name": text}],
               "failed_tasks": [text], "verification_status": {text: "pass", "free": text},
               "open_decisions": [{"detail": text}, text]}
    now = time.time()
    seed(stack, [
        file_entry(f"hostile/{STATE}", hostile, now),
        {"kind": "big", "path": f"huge/{STATE}", "size": 5 * 1024 * 1024, "mtime": now + 60},
        {"kind": "symlink", "path": f"tokenlink/{STATE}", "target": "/secrets/project-state/token"},
        {"kind": "symlink", "path": "etclink", "target": "/etc"},
        {"kind": "fifo", "path": f"fifo/{STATE}"},
        file_entry(f"real/{STATE}", {"project_name": "linked twice"}, now - 60),
        {"kind": "hardlink", "path": f"hard/{STATE}", "target": f"real/{STATE}"},
    ])
    body = wait_band(stack, "run", "alert(1)")
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    assert "<script" not in body.lower() and "<img" not in body.lower()
    # The one link is the band's own Open (W12, on /), never one from the state file.
    assert re.findall(r"<a\b[^>]*>", body) == [
        '<a class="open" href="/project" aria-label="Open Project">'], body
    assert "&lt;a href=&#34;javascript:alert(3)&#34;&gt;" in body
    assert "javascript:" not in body.replace("&#34;javascript:alert(3)&#34;", "")
    assert "\x00" not in body and "\x1b" not in body and "\u202e" not in body
    assert "y" * 300 not in body
    # The hostile gate name is shown as text beside its status; the hostile value is no gate.
    assert re.findall(r'<span class="stamp" data-kind="([a-z]+)">([^<]*)</span>', body) == [
        ("ok", "pass")]
    assert '<span class="gname">free</span>' not in body
    status, page = stack.http("/project")
    # The page's own scripts only (theme.js; project.js), from this origin; the
    # hostile project state added none.
    assert [t.lower() for t in re.findall(r"<script\b", page, re.I)] == ["<script"] * 2
    assert re.findall(r'<script src="([^"]*)"', page) == ["/static/theme.js", "/static/project.js"]
    assert not [h for h in re.findall(r'href="([^"]*)"', page) if not h.startswith(("/", "#main"))]
    skipped = dict(re.findall(r"<li>([a-z]+): ([^<]+)</li>", body))
    assert skipped == {"huge": "larger than 2 MB", "tokenlink": "a symbolic link",
                       "etclink": "a symbolic link", "fifo": "not a regular file",
                       "hard": "more than one hard link", "real": "more than one hard link"}, skipped
    assert "Not read (6):" in body
    assert token not in page and token[:16] not in page
    assert light(stack, "project-state")[0] == "green"


def test_no_stale_as_live(stack):
    """Call 17 for the band: the exporter frozen (paused), the band never shows the run as
    live again; it says why at once, and from 30 s on it is never "run"."""
    stack.wait_healthy()
    seed(stack, [file_entry(f"p/{STATE}", {"project_name": "paused run"}, time.time())])
    wait_band(stack, "run", "paused run")
    stack.compose("pause", "project-state", check=True, timeout_s=60)
    try:
        paused_at = time.monotonic()
        seen = []
        while (elapsed := time.monotonic() - paused_at) < 45:
            state, body = band(stack)
            seen.append((round(elapsed), state))
            if elapsed >= 30:
                assert state in ("down", "stale") and "paused run" not in body, seen
            time.sleep(2)
        assert seen[-1][1] == "down", seen
        assert "project-band: no answer within 4 s" in body, body[:400]
        assert re.search(r"Last good: \d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC", body)
    finally:
        stack.compose("unpause", "project-state", check=True, timeout_s=60)
    wait_band(stack, "run", "paused run")


def test_band_says_when_the_exporter_is_down(stack):
    """docs/dashboard.md check 2 for the band: project-state stopped, the band says so
    with a fix line that names that container, its light reads Down, the other lights stay
    green and the page answers in under 2 s."""
    stack.wait_healthy()
    seed(stack, [file_entry(f"p/{STATE}", {"project_name": "visible run"}, time.time())])
    wait_band(stack, "run", "visible run")
    stack.compose("stop", "project-state", check=True, timeout_s=120)
    try:
        body = wait_band_stopped(stack)
        assert "visible run" not in body
        assert ("Fix: Run docker compose logs project-state to see why, then docker compose "
                "up -d project-state") in body
        assert light(stack, "project-state")[0] == "red"
        began = time.monotonic()
        status, html = stack.http("/")
        assert status == 200 and time.monotonic() - began < 2
        for name in ("postgres", "qdrant", "valkey", "event-router", "a2a-gateway", "egress",
                     "authz-broker", "markdown-for-agents", "runtime-security", "metrics-engine", "compliance", "docs-portal",
                     "memory-dashboard", "memory-mcp", "agent-economics", "bphome", "front"):
            assert light(stack, name)[0] == "green", name
        # memory needs a model from the user's Ollama (lights.NEEDS), and a seeded stack
        # stores no Ollama address, so its light follows the Ollama light: amber.
        assert light(stack, "memory")[0] == "amber"
    finally:
        stack.compose("start", "project-state", check=True, timeout_s=300)
    wait_band(stack, "run", "visible run", timeout_s=120)


# --- who can read /work and the summary (calls 8 and 19; check 5) --------------------------


def test_home_cannot_read_work(stack):
    stack.wait_healthy()
    for service in ("bphome", "front", "event-router"):
        cid = stack.compose("ps", "-q", service, check=True).stdout.strip()
        mounts = json.loads(subprocess.run(["docker", "inspect", "-f", "{{json .Mounts}}", cid],
                                           capture_output=True, text=True, timeout=60).stdout)
        assert not [m for m in mounts if m["Destination"].startswith("/work")
                    or m.get("Name", "").endswith("_work")], (service, mounts)
        assert not [m for m in mounts if "docker.sock" in m.get("Source", "")], service
        proc = stack.exec(service, ["sh", "-c", "ls /work; ls /var/run/docker.sock"])
        assert proc.returncode != 0, service
    # The exporter's own view is read-only.
    proc = stack.exec("project-state", ["sh", "-c", "touch /work/x"])
    assert proc.returncode != 0 and "Read-only file system" in proc.stderr, proc.stderr
    proc = stack.exec("project-state", ["id", "-u"])
    assert proc.stdout.strip() == "7300"
    # M4 slice S8: one process tree, the gateway's, all of it as 7300: docker-init, the
    # gateway and its one child, the exporter (and nothing else: no shell left from run).
    proc = stack.exec("project-state", ["sh", "-c", PROCESSES])
    assert proc.returncode == 0, proc.stderr
    seen = [line.split(" ", 1) for line in proc.stdout.splitlines()]
    assert {uid for uid, _ in seen} == {"7300"}, seen
    commands = sorted(cmd for _, cmd in seen)
    # (A Docker health check may be running beside them; it is the gateway's healthcheck.)
    # Whole command lines, not suffixes: with init: true (Task 4.4) docker-init's own line,
    # "/sbin/docker-init -- /opt/bp/libexec/stack-gateway", also ends with the gateway's path,
    # so a suffix counted two (container suite m38-s44).
    for expected in ("/sbin/docker-init -- /opt/bp/libexec/stack-gateway",
                     "/usr/bin/python3 -I /opt/bp/libexec/stack-gateway",
                     "/usr/bin/python3 -I /opt/bp/libexec/bp-project-state"):
        assert commands.count(expected) == 1, (expected, commands)
    # And no other gateway or exporter by another spelling: the suffix counts are exactly
    # those two lines and the one exporter (the health check's stack-gateway-check ends
    # otherwise).
    assert len([c for c in commands if c.endswith("/opt/bp/libexec/stack-gateway")]) == 2, commands
    assert len([c for c in commands if c.endswith("/opt/bp/libexec/bp-project-state")]) == 1, \
        commands
    # Its environment holds the gateway's three settings and no other of the stack's.
    proc = stack.exec("project-state", ["sh", "-c", "tr '\\0' '\\n' < /proc/1/environ | "
                                                    "cut -d= -f1 | sort"])
    names = proc.stdout.split()
    assert [n for n in names if n.startswith("BP_")] == [
        "BP_GATEWAY_ALLOW", "BP_GATEWAY_FORWARD", "BP_SERVICE"], names
    assert not [n for n in names if "STATE" in n or "PROXY" in n.upper()], names


# Runs in project-state (sh -c): "<uid> <command line>" of every process but this shell, its
# own children and any process whose command line is empty (one that exited mid-scan, or a
# zombie), from /proc (the image has no ps).
PROCESSES = r'''
for d in /proc/[0-9]*; do
  pid=${d#/proc/}
  [ "$pid" = "$$" ] && continue
  ppid=$(sed 's/.*) [A-Za-z] \([0-9]*\) .*/\1/' "$d/stat" 2>/dev/null) || continue
  [ "$ppid" = "$$" ] && continue
  uid=$(stat -c %u "$d" 2>/dev/null) || continue
  cmd=$(tr '\0' ' ' 2>/dev/null < "$d/cmdline" | sed 's/ *$//')
  [ -n "$cmd" ] || continue
  printf '%s %s\n' "$uid" "$cmd"
done
'''


def test_the_exporter_answers_bphome_only(stack):
    """Call 19 (Milestone 3, slice S1: the home app is bphome's container; M4 slice S8: the
    list is the gateway's): from bphome through the relay with the token, 200; without it or
    with a wrong one, 401. From another container on the work network, with the right
    token, no answer at all, and the gateway logs the refusal; from -event-router and from
    front (Caddy), which are not on that network, the name does not even resolve. The
    exporter's own port, 8300, is refused for everyone outside its container, bphome
    included: it listens on that container's loopback only."""
    stack.wait_healthy()
    token = read_secret(stack, "project-state", "token")
    proc = stack.exec("bphome", ["sh", "-c", f"python3 -I -c {shlex.quote(ASK)} "
                                             "< /secrets/bphome/project-state-token"])
    assert proc.returncode == 0, proc.stderr[-1000:]
    out = json.loads(proc.stdout)
    assert out["token"][0] == "HTTP/1.1 200 OK", out["token"][0]
    assert json.loads(out["token"][1])["schema"] == "bp-project-state/1"
    assert out["none"][0] == out["wrong"][0] == "HTTP/1.1 401 Unauthorized", out
    assert out["none"][1] == out["wrong"][1] == "bp-project-state: token refused\n", out
    assert out["direct"] == ["error", "ConnectionRefusedError"], out["direct"]
    # The gateway's health listener answers bphome too (the light), and nobody's token.
    health = stack.exec("bphome", ["python3", "-I", "-c", HEALTH])
    assert health.returncode == 0, health.stderr[-1000:]
    report = json.loads(health.stdout)
    assert [(e["name"], e["state"]) for e in report["services"]] == [("project-state", "green")]

    peer = f"{stack.project}-peer-{uuid.uuid4().hex[:8]}"
    cmd = ["docker", "run", "--rm", "-i", "--pull", "never", "--name", peer,
           "--network", f"{stack.project}_work", "--read-only", "--cap-drop", "ALL",
           "--security-opt", "no-new-privileges:true", "--user", "7000:7000",
           "--entrypoint", "python3", stack.env["BP_INIT_IMAGE"], "-I", "-c", ASK]
    other = subprocess.run(cmd, input=token, capture_output=True, text=True, timeout=120)
    assert other.returncode == 0, other.stderr[-1000:]
    refused = json.loads(other.stdout)
    for label in ("token", "none", "wrong"):
        assert refused[label] == ["", ""], (label, refused[label][0])
    assert refused["direct"] == ["error", "ConnectionRefusedError"], refused["direct"]
    assert "stack-gateway: refused a connection from" in stack.logs("project-state")

    for off_network in ("event-router", "front"):
        proc = stack.exec(off_network, ["python3", "-I", "-c", ASK], stdin="")
        assert proc.returncode == 0, (off_network, proc.stderr[-1000:])
        assert set(map(tuple, json.loads(proc.stdout).values())) == {("error", "gaierror")}, \
            off_network
    logs = stack.logs("project-state")
    assert token not in logs and token[:16] not in logs
    # A wrong token is logged by the exporter; the relay probe's request, which carries none,
    # is not (one line per probe would bury everything else).
    assert "bp-project-state: refused a request: wrong token" in logs
    assert logs.count("bp-project-state: refused a request") < 20, "the probe is being logged"
