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
import uuid

import pytest

pytestmark = pytest.mark.container

API = "/api/compliance"
CADDY_404 = (404, "Not found")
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


def gateway_report(stack) -> dict:
    return json.loads(stack.exec(SERVICE, ["/usr/bin/python3", "-I", "-c",
                                           "import urllib.request; print(urllib.request.urlopen("
                                           "'http://127.0.0.1:8099/healthz/services', timeout=15)"
                                           ".read().decode())"]).stdout)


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
        "--port 8740"), line
    assert "bpci_" not in procs and "bpcr_" not in procs


def test_front_gives_bpcd_s_two_read_paths_and_nothing_else(stack):
    """Caddy's /api/compliance/ routes (Task 2.3 S4): readyz and the summary, GET and HEAD
    only, through compliance's own relay; the summary gate holds at the front door; every
    other bpcd path, the ingest route and the portal included, is Caddy's 404."""
    stack.wait_healthy()
    status, body = stack.http(f"{API}/readyz")
    assert status == 200, body[:300]
    ready = json.loads(body)
    assert (ready["ok"], ready["ledger"], ready["timestamping"]) == (True, "readable", "off")
    assert re.fullmatch(r"bulletproofsoftware\.local/[0-9a-f]{32}", ready["origin"])
    assert stack.http(f"{API}/v1/summary")[0] == 401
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


def test_compliance_runs_as_its_own_user_with_only_its_own_secrets(stack):
    """Calls 2 and 5: every process is the table's uid 7104 under Docker's init, and the
    container sees exactly one secrets directory, compliance's; bpcd's data directory is
    its own, owner only (bpcd v0.1.0.dev11 refuses anything wider)."""
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["id", "-u"])
    assert (proc.returncode, proc.stdout.strip()) == (0, UID), proc
    proc = stack.exec(SERVICE, ["sh", "-c", "for s in /proc/[0-9]*/status; do "
                                "awk '/^Uid:/ {print $2, $3, $4, $5}' \"$s\"; done"])
    assert proc.returncode == 0 and {tuple(r.split()) for r in proc.stdout.splitlines()} == \
        {(UID,) * 4}, proc.stdout
    proc = stack.exec(SERVICE, ["ls", "-A", "/secrets"])
    assert (proc.returncode, proc.stdout.split()) == (0, [SERVICE]), proc
    proc = stack.exec(SERVICE, ["ls", "-A", "/secrets/compliance"])
    assert proc.returncode == 0 and sorted(proc.stdout.split()) == [
        "admin-password", "ingest-seed", "ingest-token", "summary-seed", "summary-token",
        "totp-secret"], "unexpected files in /secrets/compliance (names only were compared)"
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
                                      f"(allowed: front and loopback)"), refused
