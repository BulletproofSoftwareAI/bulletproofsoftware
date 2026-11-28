"""Task 2.3, plan Revision 8: compliance's bpcd (bulletproof-compliance v0.1.0.dev11) in its
own container.

The compliance container runs the -python-services image as uid 7104 with BP_SERVICE
compliance: stack-gateway, the entrypoint, starts /opt/bp/services/compliance/run as its
one child. run sets bpcd up with /opt/bp/libexec/compliance-init from compliance's own
secret files on every start (resuming a setup a kill interrupted), then serves on
127.0.0.1:8740. A local test run is recorded as a declared evidence record carrying the
JUnit file, with the default project's ingest token. Timestamping is off, and the light
says so. The call 10 (f) checks are here for compliance: the health check and the summary
gate; `id -u` is 7104; `ls /secrets` shows only compliance; 8740 refuses other containers;
the relay answers front and closes on a container the allow-list does not name.

Written by the builder and not run there; the conductor runs them. Tokens are read only
inside the container, by the scripts below, and never printed.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
import uuid

import pytest

pytestmark = pytest.mark.container

API = "/api/compliance"
CADDY_404 = (404, "Not found")
SECRET = "/opt/bp/lib/secret"
PY = "/opt/bp/compliance/venv/bin/python3"
LIGHT = re.compile(r'<li class="light" data-light="compliance" data-state="([a-z]+)">(.*?)</li>', re.S)
SERVICE = "compliance"
# images/python-services/rootfs/opt/bp/etc/services (Revision 8, call 2).
UID = "7104"

# Runs inside the compliance container: posts with the ingest token read from its file and
# prints statuses and bpcd's record count only.
INGEST = r'''
import base64, hashlib, json, sys, urllib.error, urllib.request
JUNIT = (b'<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="pytest" tests="1" '
         b'failures="0" errors="0" skipped="0"><testcase classname="t" name="a"/></testsuite>'
         b'</testsuites>')
token = open("/secrets/compliance/ingest-token").read().strip()
H = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
def call(method, path, body=None):
    req = urllib.request.Request("http://127.0.0.1:8740" + path, method=method, headers=H,
                                 data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as exc:
        return exc.code, None
attrs = {"name": "pytest", "sha256": hashlib.sha256(JUNIT).hexdigest(), "size": len(JUNIT),
         "source": "local", "format": "junit", "status": "passed"}
out = {}
out["evidence"] = call("POST", "/v1/projects/default/records",
                       {"type": "evidence", "idempotency_key": sys.argv[1], "attrs": attrs,
                        "payload_b64": base64.b64encode(JUNIT).decode()})[0]
out["again"] = call("POST", "/v1/projects/default/records",
                    {"type": "evidence", "idempotency_key": sys.argv[1], "attrs": attrs,
                     "payload_b64": base64.b64encode(JUNIT).decode()})[0]
# Only a GitHub OIDC token may claim a test_run (ci_verified): the ingest token may not.
out["test_run"] = call("POST", "/v1/projects/default/records",
                       {"type": "test_run", "idempotency_key": sys.argv[1] + "-tr",
                        "attrs": {"name": "pytest"}})[0]
status, body = call("GET", "/v1/projects/default/status")
out["status"], out["records"] = status, (body or {}).get("records")
token = ""
print(json.dumps(out))
'''

# Runs in a throwaway compliance container: a copy of the shipped compliance-init whose one
# DATA= line names a scratch directory (the shipped one is the constant /data/compliance,
# which the running container owns), killed at several points of a first setup, then run to
# the end; bpcd init --check must then pass.
RESUME = r'''
set -u
for delay in 0.2 0.5 1 2 3; do
  d=/tmp/resume-$delay
  mkdir -p "$d"
  sed "s|^DATA=/data/compliance\$|DATA=$d|" /opt/bp/libexec/compliance-init > /tmp/ci-$delay
  grep -qx "DATA=$d" /tmp/ci-$delay || { echo "the DATA= line moved"; exit 9; }
  sh /tmp/ci-$delay >/dev/null 2>&1 &
  pid=$!
  sleep "$delay"
  # Its children first (bpcd under the venv Python), then the script itself.
  for c in $(awk -v p="$pid" '$4 == p {print $1}' /proc/[0-9]*/stat 2>/dev/null); do
    kill -KILL "$c" 2>/dev/null
  done
  kill -KILL "$pid" 2>/dev/null
  wait "$pid" 2>/dev/null
  sh /tmp/ci-$delay >/dev/null 2>&1
  rc=$?
  /opt/bp/compliance/venv/bin/python3 -I -m bpc.server.cli --data-dir "$d/bpcd" init --check >/dev/null 2>&1
  echo "delay=$delay rerun=$rc check=$?"
done
'''


# Runs inside compliance: its gateway's /healthz/services, status and report, whatever the
# status (urlopen raises on a 503 and would print no report).
SERVICES_REPORT = ("import http.client, json; c = http.client.HTTPConnection('127.0.0.1', 8099, "
                   "timeout=15); c.request('GET', '/healthz/services'); r = c.getresponse(); "
                   "print(json.dumps({'status': r.status, 'report': json.loads(r.read())}))")


def gateway_report(stack) -> dict:
    """compliance's gateway's /healthz/services report. The gateway answers it with 200 when
    the entry is green and 503 otherwise (stack-gateway's docstring), the same JSON either
    way, so a red entry is read too, and the status must agree with the entry. While the
    gateway does not answer, the exec prints nothing and this raises ValueError."""
    answer = json.loads(stack.exec(SERVICE, ["/usr/bin/python3", "-I", "-c",
                                             SERVICES_REPORT]).stdout)
    report = answer["report"]
    green = [s.get("state") for s in report.get("services") or []] == ["green"]
    assert answer["status"] == (200 if green else 503), answer
    return report


def summary_token(stack) -> str:
    """bpcd's summary token, from the secret helper (read into this process only)."""
    proc = stack.run("init", ["compliance", "summary-token"], entrypoint=SECRET)
    assert proc.returncode == 0, "secret compliance summary-token failed (stderr withheld)"
    token = proc.stdout.strip()
    assert len(token) >= 43, "the compliance summary token is shorter than 43 characters"
    return token


def test_compliance_healthz(stack):
    """bpcd's own check is green through its gateway and says timestamping is off; the
    System page's Compliance light says the same; bpcd runs as 7104 on loopback only, with
    no secret in any argv."""
    stack.wait_healthy()
    report = gateway_report(stack)
    assert [s["name"] for s in report["services"]] == [SERVICE], report
    entry = report["services"][0]
    assert (entry["state"], entry["restarts"]) == ("green", 0), report
    assert re.search(r"compliance: ok: ledger readable, checkpoint size \d+, 1 project\(s\), "
                     r"\d+ record\(s\), summary gate on, timestamping off", entry["reason"]), report
    page = stack.http("/system")[1]
    m = LIGHT.search(page)
    assert m and m.group(1) == "green", page[:2000]
    assert "timestamping off" in m.group(2)
    procs = stack.exec(SERVICE, ["ps", "-o", "user,args"]).stdout
    line = next(ln for ln in procs.splitlines() if "bpc.server.cli" in ln and " serve " in ln)
    # The image's ps cuts a user name to eight characters ("complian"); the numeric uid of every
    # process is checked exactly in test_compliance_runs_as_its_own_user_with_only_its_own_secrets.
    assert line.split()[0] in (UID, "compliance", "compliance"[:8]), line
    assert line.split(None, 1)[1].strip() == (
        f"{PY} -I -m bpc.server.cli --data-dir /data/compliance/bpcd serve --host 127.0.0.1 "
        "--port 8740 --base-path /compliance --frame-ancestors self "
        "--identity-key-file /secrets/compliance/identity-key --identity-user admin@localhost "
        "--step-up-totp-secret-file /secrets/step-up/totp-secret"), line
    assert "bpci_" not in procs and "bpcr_" not in procs


def test_front_gives_bpcd_s_two_read_paths_and_nothing_else(stack):
    """Caddy's /api/compliance/ routes (Task 2.3 S4): readyz and the summary, GET and HEAD
    only, through compliance's own relay; the summary gate holds at the front door; every
    other bpcd path, the ingest route and the portal included, is Caddy's 404. Since the
    owner's ruling of 2026-11-19 both paths ask for the admin's session first: without one,
    with the summary token or not, they are the sign-in gate's 302 /login; with one, the
    summary is bpcd's 401 without its token and its totals with it."""
    stack.wait_healthy()
    status, body = stack.http(f"{API}/readyz")
    assert status == 200, body[:300]
    ready = json.loads(body)
    assert (ready["ok"], ready["ledger"], ready["timestamping"]) == (True, "readable", "off")
    assert re.fullmatch(r"bulletproofsoftware\.local/[0-9a-f]{32}", ready["origin"])
    assert stack.http(f"{API}/v1/summary")[0] == 401
    token = summary_token(stack)
    status, body = stack.request("GET", f"{API}/v1/summary", {"Authorization": f"Bearer {token}"})
    assert status == 200, (status, body[:300])
    totals = json.loads(body)["totals"]
    assert isinstance(totals["records"], int) and isinstance(totals["projects"], int), totals
    for headers in ({}, {"Authorization": f"Bearer {token}"}):
        for path in ("/readyz", "/v1/summary"):
            status, got, body = stack.fetch("GET", f"{API}{path}", headers, session=False)
            assert (status, dict(got).get("Location"), body) == (302, "/login", ""), \
                (path, sorted(headers), status)
    assert token not in stack.logs(), "the compliance summary token appears in the stack's logs"
    for method in ("POST", "PUT", "DELETE"):
        status, headers, _ = stack.fetch(method, f"{API}/readyz")
        assert status == 405, (method, status)
        assert ("allow", "GET, HEAD") in [(k.lower(), v) for k, v in headers], headers
    for path in ("/v1/projects/default/status", "/v1/projects/default/records", "/healthz",
                 "/", "/login", "/.well-known/jwks.json"):
        assert stack.http(f"{API}{path}") == CADDY_404, path


def test_compliance_ingest_test_run(stack):
    """A local test run, sent with the default project's generated ingest token, is stored
    as a declared evidence record and found in the ledger; a replay is not a second record;
    the same token may not claim a CI test_run."""
    stack.wait_healthy()
    proc = stack.exec(SERVICE, [PY, "-I", "-", "bp-test-local-run"], stdin=INGEST)
    assert proc.returncode == 0, proc.stderr[-2000:]
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["evidence"] == 201, out
    assert out["again"] == 200, out
    assert out["test_run"] == 403, out
    assert out["status"] == 200 and out["records"] >= 1, out


def test_compliance_init_resumes_after_kill(stack):
    """A setup killed at any point finishes on the next compliance-init (run, on the next
    start), and bpcd init --check then passes."""
    stack.wait_healthy()
    proc = stack.run(SERVICE, ["-c", RESUME], entrypoint="/bin/sh", timeout_s=600)
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
    lines = proc.stdout.strip().splitlines()
    assert len(lines) == 5, proc.stdout
    for line in lines:
        assert line.endswith("rerun=0 check=0"), lines


def test_compliance_comes_back_after_a_restart(stack):
    """A second start runs compliance-init again on the finished setup (a no-op) and keeps
    the ledger: the origin survives, and the setup line names it again."""
    stack.wait_healthy()
    origin = stack.exec(SERVICE, ["cat", "/data/compliance/origin"]).stdout.strip()
    assert re.fullmatch(r"bulletproofsoftware\.local/[0-9a-f]{32}", origin), origin
    stack.compose("restart", SERVICE)
    stack.wait_healthy()
    assert stack.exec(SERVICE, ["cat", "/data/compliance/origin"]).stdout.strip() == origin
    assert stack.logs(SERVICE).count("compliance-init: ok: " + origin) >= 2
    assert gateway_report(stack)["services"][0]["state"] == "green"


# compliance-init's one line when the ingest token is not the one bpcd registered (t23 review,
# finding 1; tests/unit/test_compliance_runtime.py pins it too).
ROTATED = ("compliance-init: compliance/ingest-token is not the ingest token bpcd registered "
           "at the first start: rotating the compliance ingest seed is not supported in "
           "release one (bpcd cannot revoke the old token, which would stay valid); put the "
           "previous compliance/ingest-seed and compliance/ingest-token back from a backup of "
           "the secrets volume")
# Runs in a throwaway init container: a new ingest seed, as a rotation would leave it.
ROTATE_SEED = ("f=/secrets/compliance/ingest-seed; chmod 0640 $f && head -c 32 /dev/urandom | "
               "base64 | tr '+/' '-_' | tr -d '=\\n' > $f && chmod 0440 $f")
# Inside compliance: does anything serve on bpcd's port (with either token)?
LISTENING = ("import socket\ntry:\n    socket.create_connection(('127.0.0.1', 8740), timeout=5).close()\n"
             "    print('connected')\nexcept OSError as exc:\n    print(exc.__class__.__name__)\n")


def test_a_rotated_ingest_seed_is_refused_and_bpcd_does_not_serve(stack):
    """t23 review, finding 1: bpcd v0.1.0.dev11 cannot revoke an ingest token, so a rotated
    seed must not lead to a second registered token while the old one stays valid. After a
    rotation and init's rerun (which writes the new bpci_ file), the next start of compliance
    is refused by compliance-init with its one line (exit 6): bpcd never serves, so neither
    token is accepted, and the gateway and the Compliance light are red with that exit.
    Without the refusal bpcd would register the new token and turn green: this fails."""
    stack.wait_healthy()
    rotate = stack.run("init", ["-c", ROTATE_SEED], entrypoint="/bin/sh")
    assert rotate.returncode == 0, rotate.stderr
    rerun = stack.run("init", [])
    assert rerun.returncode == 0, rerun.stderr
    assert "secret: replaced compliance/ingest-token" in rerun.stderr, rerun.stderr
    stack.compose("restart", SERVICE)
    deadline = time.monotonic() + 180
    entry: dict = {}
    while time.monotonic() < deadline:
        try:  # the gateway may not answer yet while the container restarts
            entry = (gateway_report(stack).get("services") or [{}])[0]
        except ValueError:
            entry = {}
        # Red while it waits in backoff (a retry's own short run reads amber "starting").
        if (entry.get("state"), entry.get("last_exit")) == ("red", "exited with code 6") \
                and entry.get("restarts", 0) >= 1:
            break
        time.sleep(3)
    assert entry.get("state") == "red" and entry.get("last_exit") == "exited with code 6", entry
    assert entry["reason"].startswith("compliance: not running: exited with code 6;"), entry
    logs = stack.logs(SERVICE)
    assert ROTATED in logs.splitlines(), logs[-3000:]
    assert "bpci_" not in logs and "bpcr_" not in logs
    probe = stack.exec(SERVICE, [PY, "-I", "-c", LISTENING])
    assert probe.stdout.strip() == "ConnectionRefusedError", probe
    deadline = time.monotonic() + 90
    light = None
    while time.monotonic() < deadline:
        light = LIGHT.search(stack.http("/system")[1])
        if light and light.group(1) == "red" and "exited with code 6" in light.group(2):
            break
        time.sleep(3)
    assert light and light.group(1) == "red" and "exited with code 6" in light.group(2), \
        light and light.groups()


def test_compliance_runs_as_its_own_user_with_only_its_own_secrets(stack):
    """Calls 2 and 5: every process is the table's uid 7104 under Docker's init, and the
    container sees exactly two secrets directories: compliance's own, and (W12c) the step-up
    share holding bphome's 0440 copy of the admin's TOTP key, read-only; bpcd's data
    directory is its own, owner only (bpcd refuses anything wider)."""
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["id", "-u"])
    assert (proc.returncode, proc.stdout.strip()) == (0, UID), proc
    proc = stack.exec(SERVICE, ["sh", "-c", "for s in /proc/[0-9]*/status; do "
                                "awk '/^Uid:/ {print $2, $3, $4, $5}' \"$s\" 2>/dev/null "
                                "|| continue; done"])
    assert proc.returncode == 0 and {tuple(r.split()) for r in proc.stdout.splitlines()} == \
        {(UID,) * 4}, proc.stdout
    proc = stack.exec(SERVICE, ["ls", "-A", "/secrets"])
    assert (proc.returncode, proc.stdout.split()) == (0, [SERVICE, "step-up"]), proc
    # A seeded admin record is not synced until bphome next starts, so the share may be empty
    # here; what it may hold is the one copy (tests/container/test_frames.py checks it).
    proc = stack.exec(SERVICE, ["ls", "-A", "/secrets/step-up"])
    assert proc.returncode == 0 and set(proc.stdout.split()) <= {"totp-secret"}, proc.stdout
    # Read-only in compliance (compose.yaml mounts it read_only): bpcd can write nothing there.
    proc = stack.exec(SERVICE, ["sh", "-c", "touch /secrets/step-up/probe 2>/dev/null; echo $?"])
    assert proc.stdout.strip() not in ("", "0"), proc.stdout
    proc = stack.exec(SERVICE, ["ls", "-A", "/secrets/compliance"])
    assert proc.returncode == 0 and sorted(proc.stdout.split()) == [
        "admin-password", "identity-key", "ingest-seed", "ingest-token", "summary-seed",
        "summary-token", "totp-secret"], "unexpected files in /secrets/compliance (names only were compared)"
    proc = stack.exec(SERVICE, ["stat", "-c", "%a %u", "/data/compliance/bpcd"])
    assert proc.stdout.split() == ["700", UID], proc.stdout


PEER_PROBE = """
import json, socket
out = {}
s = socket.create_connection(("compliance", 8180), timeout=5)
out["ip"] = s.getsockname()[0]
s.sendall(b"GET /healthz HTTP/1.0\\r\\n\\r\\n")
s.settimeout(5)
try:
    out["reply"] = s.recv(64).decode("latin-1")
except OSError as exc:
    out["reply"] = "error: " + exc.__class__.__name__
s.close()
try:
    socket.create_connection(("compliance", 8740), timeout=5).close()
    out["direct"] = "connected"
except OSError as exc:
    out["direct"] = exc.__class__.__name__
print(json.dumps(out))
"""


def test_bpcd_listens_on_loopback_and_only_front_reaches_it(stack):
    """Calls 3 and 4 (a) and (b): 8740 is bound to the container's loopback only; the relay
    answers front (bpcd's /healthz), and front, like every other container, is refused on
    8740."""
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["sh", "-c",
                                "awk 'NR > 1 && $4 == \"0A\" {print $2}' /proc/net/tcp /proc/net/tcp6"])
    listening = {a for a in proc.stdout.split() if not a.startswith("0B00007F:")}
    # 8740 = 0x2224, 8180 = 0x1FF4, 8099 = 0x1FA3.
    assert "0100007F:2224" in listening, listening
    assert not [a for a in listening if a.endswith(":2224") and a != "0100007F:2224"], listening
    assert {a.rsplit(":", 1)[1] for a in listening} == {"2224", "1FF4", "1FA3"}, listening
    front = stack.exec("front", ["python3", "-I", "-c",
                                 "import http.client as h; c = h.HTTPConnection('compliance', "
                                 "8180, timeout=5); c.request('GET', '/healthz'); r = c.getresponse(); "
                                 "print(r.status, 'bulletproofsoftware.local/' in r.read().decode())"])
    assert front.stdout.split() == ["200", "True"], front
    front_direct = stack.exec("front", ["python3", "-I", "-c",
                                        "import socket; socket.create_connection(('compliance', "
                                        "8740), timeout=5)"])
    assert front_direct.returncode != 0 and "ConnectionRefusedError" in front_direct.stderr, \
        front_direct


def test_gateway_refuses_a_container_not_in_its_allow_list(stack):
    """Call 4 (b): a throwaway container on internal whose name is not in BP_GATEWAY_ALLOW
    gets no answer from the relay, is refused on 8740, and the gateway logs exactly one
    "refused" line for its address."""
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
    assert refused and refused[0] == (f"stack-gateway: refused a connection from {out['ip']} "
                                      f"(allowed: front, bphome and loopback)"), refused


# --- Task 3.4: trust between the front door and bpcd (docs/trust.md) -------------------------
# Not built. bpcd v0.1.0.dev11's only proxy option, --trusted-proxy, trusts the client
# address, not an identity (src/bpc/server/cli.py:234-236). Owner's rulings, 2026-11-20:
# Q1, "Skip for release one": no compliance v0.1.0.dev12, so bpcd's identity header is out
# of Task 3.4 (Marc's ruling of 2026-11-23, "Pin dev12": the identity-header dev12 Q1 skipped
# was never cut; v0.1.0.dev12 as released, 5dee791, carries only the Code Hardener fixes, and
# components.lock pins it); Q2, "Not in release one": the front door routes neither bpcd's portal UI nor
# the memory dashboard's UI in release one, and the home page's panels cover both. The
# header's name is chosen when the portal is routed (the record of 2026-11-20; W12
# supersedes it, below).

# W12 (2026-11-23) routes the portal: the two tests this section held as skipped scaffolding
# are tests/container/test_frames.py's, under the same names.
