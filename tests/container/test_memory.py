"""Task 2.2 (M4, M6, M7, M14): memory and memory-setup in their own containers.

memory v1.1.20's governance HTTP server runs non-root (uid 7500, the -node-services image's
table) on 127.0.0.1:5681 inside -memory. Its gateway, stack-gateway, is the entrypoint: it
starts the server as its one child (Docker's init is PID 1) and is the container's only
listener (relay :8180, health :8099), accepting only front. Its one secrets directory,
/secrets/memory (group 7009), holds its Postgres password and governance key (both generated
there) and init's copy of Qdrant's key; the launcher hands all three to memory only as
*_FILE. Rekor is off and the proof engine keeps its state on memory-data.

memory-setup, a one-shot of the same image (uid 7502, group 7017, the one-shots table), runs
bulletproof-memory-init for postgres and qdrant, each with --check before and after, from
copies of the two store credentials only, and exits. memory waits for it, and memory's check
runs the same --check for both stores, so memory's light, and the home app's /healthz, stay
red until the setup has completed, even after a hand `docker start` of memory.

The checks every service container gets (Revision 8, step B, call 10 f) are here for memory:
the health check passes and auth is enforced; `id -u` is the table's uid; `ls /secrets`
shows only its own directory; its loopback port refuses another container; its relay
answers front and gives a container the allow-list does not name nothing.

Secrets are read only into this process's memory and never printed or put in an argv: the
governance key goes to the in-stack client on stdin.
"""

from __future__ import annotations

import json
import re
import secrets
import subprocess
import time
import uuid

import pytest

pytestmark = pytest.mark.container

SECRET = "/opt/bp/lib/secret"
SERVICE = "memory"
UID, GID = "7500", "7009"
SETUP_UID, SETUP_GID = "7502", "7017"
OK = ("memory: ok: the governance key is enforced, the proof engine is on (Rekor off), "
      "Postgres and Qdrant are set up")
MEMORY_LIGHT = re.compile(r'<li class="light" data-light="memory" data-state="([a-z]+)">(.*?)</li>',
                          re.S)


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


HEALTH_FROM_FRONT = ("import http.client as h, sys; c = h.HTTPConnection('memory', 8099, "
                     "timeout=10); c.request('GET', sys.argv[1]); r = c.getresponse(); "
                     "print(r.status); sys.stdout.write(r.read().decode())")
# GET /governance/health through memory's relay, from front, with the key read from stdin
# (empty stdin: no key; "wrong": a random key of the stack's shape).
BRIDGE_FROM_FRONT = """
import http.client as h, secrets, sys
key = sys.stdin.read().strip()
if key == "wrong":
    key = secrets.token_urlsafe(32)
c = h.HTTPConnection("memory", 8180, timeout=10)
c.request("GET", "/governance/health", headers={"x-api-key": key} if key else {})
r = c.getresponse()
print(r.status)
sys.stdout.write(r.read().decode())
"""


def gateway_health(stack, path: str) -> tuple[int, str]:
    proc = stack.exec("front", ["python3", "-I", "-c", HEALTH_FROM_FRONT, path])
    assert proc.returncode == 0, proc.stderr
    status, body = proc.stdout.split("\n", 1)
    return int(status), body


def bridge(stack, key: str) -> tuple[int, str]:
    proc = stack.exec("front", ["python3", "-I", "-c", BRIDGE_FROM_FRONT], stdin=key)
    assert proc.returncode == 0, proc.stderr[-500:]
    status, body = proc.stdout.split("\n", 1)
    return int(status), body


def test_memory_health_check_passes(stack):
    """Call 10 f: Docker's health check passes, the gateway's one verdict is green with
    memory's own check line, and the relay reached memory itself (its 401 marker)."""
    stack.wait_healthy()
    assert inspect(stack, SERVICE, "{{.State.Health.Status}}") == "healthy"
    last = json.loads(inspect(stack, SERVICE, "{{json .State.Health.Log}}"))[-1]
    assert (last["ExitCode"], last["Output"].strip()) == (
        0, "healthcheck: ok: memory stack-gateway"), last
    assert gateway_health(stack, "/healthz") == (
        200, f"stack-gateway: ok: memory: {OK}; relay :8180 reaches memory (GET "
             f'/governance/health: HTTP 401, {{"error":"Unauthorized"}})\n')
    status, body = gateway_health(stack, "/healthz/services")
    report = json.loads(body)
    assert status == 200, report
    assert [(s["name"], s["state"], s["reason"], s["restarts"]) for s in report["services"]] == [
        ("memory", "green", OK, 0)], report
    assert inspect(stack, "memory-setup", "{{.State.ExitCode}}") == "0"
    assert "memory-setup: done: postgres and qdrant are set up" in stack.logs("memory-setup")
    page = stack.http("/system")[1]
    assert MEMORY_LIGHT.search(page).group(1) == "green", page[:500]


def test_memory_bridge_enforces_its_key(stack):
    """M4: the governance bridge answers only with the key init generated: no key and a
    wrong key are 401; the stack's key gets ok with the proof engine on."""
    stack.wait_healthy()
    key = read_secret(stack, "memory", "governance-key")
    assert bridge(stack, "") == (401, '{"error":"Unauthorized"}')
    assert bridge(stack, "wrong") == (401, '{"error":"Unauthorized"}')
    status, body = bridge(stack, key)
    assert (status, json.loads(body)) == (200, {"ok": True, "proof_engine": True}), status
    assert key not in stack.logs(), "the governance key appears in the stack's logs"


def test_memory_runs_as_its_user_with_rekor_off_and_its_proof_state_on_its_volume(stack):
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["id", "-u"])
    assert proc.stdout.strip() == UID, proc
    proc = stack.exec(SERVICE, ["sh", "-c", "stat -c '%u %g %a' /data/memory "
                                "/data/memory/keys /data/memory/keys/ed25519-private.pem"])
    assert proc.stdout.split("\n")[:3] == [f"{UID} {UID} 750", f"{UID} {UID} 700",
                                           f"{UID} {UID} 600"], proc.stdout
    logs = stack.logs(SERVICE)
    assert "Proof-of-Guardrail engine initialized (Rekor publication off)" in logs, logs[-2000:]
    assert "rekor.sigstore.dev" not in logs
    assert "Governance HTTP server listening on 127.0.0.1:5681" in logs


def test_memory_and_its_setup_see_only_their_own_secrets(stack):
    """Call 5: memory's directory holds its three files, 440 in group 7009; the setup's holds
    only the two copies, 440 in group 7017, never the governance key; each copy equals its
    source."""
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["ls", "-A", "/secrets"])
    assert (proc.returncode, proc.stdout.split()) == (0, ["memory"]), proc
    proc = stack.exec(SERVICE, ["ls", "-A", "/secrets/memory"])
    assert proc.stdout.split() == ["governance-key", "pg-password", "qdrant-api-key"], proc.stdout
    for name in ("governance-key", "pg-password", "qdrant-api-key"):
        meta = stack.exec(SERVICE, ["stat", "-c", "%a %g", f"/secrets/memory/{name}"])
        assert meta.stdout.split() == ["440", GID], (name, meta)
        assert stack.exec(SERVICE, ["sh", "-c", f": > /secrets/memory/{name}"]).returncode != 0
    proc = stack.run("memory-setup", ["-c", "id -u; ls -A /secrets; ls -A /secrets/memory-setup; "
                                      "stat -c '%a %g' /secrets/memory-setup/*"],
                     entrypoint="sh")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == [SETUP_UID, "memory-setup", "memory-pg-password",
                                   "qdrant-api-key", "440", SETUP_GID, "440", SETUP_GID], \
        proc.stdout
    assert "governance" not in proc.stdout
    assert read_secret(stack, "memory-setup", "memory-pg-password") == \
        read_secret(stack, "memory", "pg-password")
    assert read_secret(stack, "memory-setup", "qdrant-api-key") == \
        read_secret(stack, "qdrant", "api-key") == read_secret(stack, "memory", "qdrant-api-key")
    for container in ("front", "workspace", "event-router", "a2a-gateway"):
        proc = stack.exec(container, ["sh", "-c", "test -e /secrets/memory"])
        assert proc.returncode != 0, f"{container} mounts memory's secrets"


def test_memory_credentials_are_in_no_argv_environment_or_log(stack):
    stack.wait_healthy()
    values = [read_secret(stack, "memory", n) for n in ("governance-key", "pg-password",
                                                        "qdrant-api-key")]
    proc = stack.exec(SERVICE, ["sh", "-c", "for p in /proc/[0-9]*; do cat $p/cmdline "
                                "$p/environ 2>/dev/null; echo; done"])
    assert proc.returncode == 0 and proc.stdout.strip(), proc.stderr
    environ = proc.stdout
    config = stack.compose("config", "--format", "json", check=True).stdout
    logs = stack.logs()
    for value in values:
        assert value not in environ, "a credential is in a process argv or environment"
        assert value not in config and value not in logs
    # The server got its credentials as files, and only its constants.
    assert "GOVERNANCE_API_KEY_FILE=/secrets/memory/governance-key" in environ
    assert "REKOR_ENABLED=false" in environ and "PROOF_STATE_DIR=/data/memory" in environ


def test_memory_listens_on_loopback_and_only_front_reaches_it(stack):
    """Calls 3 and 4: 5681 is bound to the container's loopback only; the relay answers
    front and a store on the same network gets no answer."""
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["sh", "-c",
                                "awk 'NR > 1 && $4 == \"0A\" {print $2}' /proc/net/tcp /proc/net/tcp6"])
    listening = {a for a in proc.stdout.split() if not a.startswith("0B00007F:")}
    assert "0100007F:1631" in listening, listening
    assert {a.rsplit(":", 1)[1] for a in listening} == {"1631", "1FF4", "1FA3"}, listening
    probe = ('exec 3<>/dev/tcp/memory/{port} || exit 7; '
             'printf "GET /governance/health HTTP/1.0\\r\\n\\r\\n" >&3; timeout 5 head -c 12 <&3')
    direct = stack.exec("qdrant", ["bash", "-c", probe.format(port=5681)])
    assert direct.returncode == 7 and "Connection refused" in direct.stderr, direct
    relayed = stack.exec("qdrant", ["bash", "-c", probe.format(port=8180)])
    assert relayed.stdout == "", relayed.stdout
    assert "refused a connection from" in stack.logs(SERVICE)
    assert bridge(stack, "")[0] == 401


PEER_PROBE = """
import json, socket
out = {}
s = socket.create_connection(("memory", 8180), timeout=5)
out["ip"] = s.getsockname()[0]
s.sendall(b"GET /governance/health HTTP/1.0\\r\\n\\r\\n")
s.settimeout(5)
try:
    out["reply"] = s.recv(64).decode("latin-1")
except OSError as exc:
    out["reply"] = "error: " + exc.__class__.__name__
s.close()
print(json.dumps(out))
"""


def test_memory_gateway_refuses_a_container_not_in_its_allow_list(stack):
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
    assert refused == [f"stack-gateway: refused a connection from {out['ip']} (allowed: front "
                       f"and loopback)"], refused


# Drops one of memory's Qdrant collections, as a replaced or damaged store volume would lose
# it, from firststart's image (it holds a copy of Qdrant's key; the key goes in a header).
DROP_COLLECTION = """
import http.client as h
key = open("/secrets/firststart/qdrant-api-key").read().strip()
c = h.HTTPConnection("qdrant", 6333, timeout=10)
c.request("DELETE", "/collections/episodes", headers={"api-key": key})
print(c.getresponse().status)
"""


def wait_for(predicate, timeout_s: float, what: str):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(2)
    raise AssertionError(f"timed out waiting for {what}")


def test_memory_stays_red_until_a_killed_setup_has_completed(stack):
    """M7: with a collection gone, memory's check is red with the initialiser's reason; a
    memory-setup killed inside its run and a hand `docker start` of memory leave it red and
    /healthz never 200; the next completed memory-setup brings it back, and only then is
    /healthz 200."""
    stack.wait_healthy()
    proc = stack.run("firststart", ["-I", "-c", DROP_COLLECTION], entrypoint="python3")
    assert proc.stdout.strip() == "200", proc.stdout + proc.stderr[-500:]
    reason = "memory: memory-setup has not completed: qdrant: missing collection episodes"
    wait_for(lambda: reason in gateway_health(stack, "/healthz")[1], 90, "memory's red check")
    # The home app collects the lights on its own clock, so its /healthz follows the
    # gateway's a moment later. From the first 503 on it must never read 200 again.
    wait_for(lambda: stack.http("/healthz")[0] == 503, 60, "/healthz turning 503")

    stack.compose("start", "memory-setup", check=True)
    time.sleep(0.2)
    subprocess.run(["docker", "kill", inspect(stack, "memory-setup", "{{.Id}}")],
                   capture_output=True, text=True, timeout=60, check=True)
    assert inspect(stack, "memory-setup", "{{.State.ExitCode}}") == "137", \
        "the setup completed before it could be killed"
    subprocess.run(["docker", "start", inspect(stack, SERVICE, "{{.Id}}")], capture_output=True,
                   text=True, timeout=60, check=True)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        status, body = stack.http("/healthz")
        assert status != 200, body
        time.sleep(3)
    assert reason in gateway_health(stack, "/healthz")[1]

    stack.compose("up", "-d", "memory-setup", check=True)
    wait_for(lambda: inspect(stack, "memory-setup", "{{.State.Status}}") == "exited", 180,
             "memory-setup to finish")
    assert inspect(stack, "memory-setup", "{{.State.ExitCode}}") == "0", stack.logs("memory-setup")
    assert "memory-setup: qdrant: set up" in stack.logs("memory-setup")
    wait_for(lambda: stack.http("/healthz")[0] == 200, 120, "/healthz to be 200 again")


PLACEHOLDER = "changeme"
# Writes one value into memory's directory as init would leave it (0440, group 7009),
# from init's image, which owns /secrets; the value comes on stdin.
WRITE_SECRET = ("umask 0377; f=/secrets/memory/governance-key; rm -f \"$f\"; cat > \"$f\"; "
                "chgrp 7009 \"$f\"; chmod 0440 \"$f\"")


def test_memory_refuses_placeholder(stack):
    """The plan's test: a placeholder governance key stops memory's start (the reader's
    refusal, before memory reads anything), the light is red with that reason, and a real
    key brings it back."""
    stack.wait_healthy()
    proc = stack.run("init", ["-c", WRITE_SECRET], entrypoint="sh", stdin=PLACEHOLDER + "\n")
    assert proc.returncode == 0, proc.stderr[-500:]
    subprocess.run(["docker", "restart", inspect(stack, SERVICE, "{{.Id}}")],
                   capture_output=True, text=True, timeout=120, check=True)
    wait_for(lambda: "memory-serve: the memory governance-key secret is not usable"
             in stack.logs(SERVICE), 90, "the launcher's refusal")
    assert "placeholder" in stack.logs(SERVICE)
    assert gateway_health(stack, "/healthz")[0] == 503
    # The home app collects the lights on its own clock: its /healthz follows a moment later.
    wait_for(lambda: stack.http("/healthz")[0] == 503, 60, "/healthz turning 503")
    assert "memory: down: " in stack.http("/healthz")[1]

    proc = stack.run("init", ["-c", WRITE_SECRET], entrypoint="sh",
                     stdin=secrets.token_urlsafe(32) + "\n")
    assert proc.returncode == 0, proc.stderr[-500:]
    wait_for(lambda: gateway_health(stack, "/healthz")[0] == 200, 120, "memory to recover")
