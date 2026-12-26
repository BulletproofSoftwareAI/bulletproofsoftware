"""Task 4.10: egress, the workspace's one way out, in its own container (spec M4, open call 7 a).

egress is a container of the -python-services image (uid 7110, the services table's row). Its
gateway, stack-gateway, runs the proxy, /opt/bp/libexec/egress-proxy, as its one child on the
constant 127.0.0.1:3128 and relays :8180 to it for the peers BP_GATEWAY_ALLOW names (bphome,
workspace, claude-install). The proxy opens CONNECT tunnels to port 443 of the names in the
image's /opt/bp/etc/egress/allow (root 0644) and refuses everything else with one fixed body.
egress joins edge (the one network with a route out, which only the front door, front and
bphome, shares), install and
agent (both internal); it holds no credential and mounts nothing.

Nothing uses it yet: this slice attaches neither the terminal nor the installer (slices S3 and
S9). So the callers here are fixtures (compose.egress-fixtures.yaml): the real claude-install
service (Task 4.1, slice S3: its image, uid 7401 and network install) with a pause in place of
the installer, egress-stranger on install with no allowed name, and two
destinations on a public-unicast test network, fixture-listed (reached as api.anthropic.com,
a listed name) and fixture-unlisted (unlisted.egress-fixture.test). Open call 9 (a): fixtures
in every run; the live hosts are checked once per release by the Task 4.6 proxy log.

The plan's default-deny shape (plan Task 4.10, after review round 1): the control proves the
unlisted fixture is reachable through the same path when the list names it, so the refusal
with the shipped list is the list's doing.

Written with the slice; NOT run by its builder (the conductor runs the container suite).
"""

from __future__ import annotations

import json
import re
import subprocess
import uuid
from pathlib import Path

import pytest

from compose_harness import REPO_ROOT

pytestmark = pytest.mark.container

SERVICE = "egress"
UID = "7110"
FIXTURES = REPO_ROOT / "compose.egress-fixtures.yaml"
ALLOW = REPO_ROOT / "images" / "python-services" / "rootfs" / "opt" / "bp" / "etc" / "egress" / "allow"
LIST_IN_IMAGE = "/opt/bp/etc/egress/allow"
REFUSAL_MARK = "bp-egress: refused"
OK = "egress: ok: 6 names on port 443; other methods and unlisted names refused"
LISTED = "api.anthropic.com"
UNLISTED = "unlisted.egress-fixture.test"
# A fixture marker standing for a credential a client might send; it is no credential.
MARKER = "EXAMPLE-marker-the-log-must-never-show"

# Run in a caller's container: one CONNECT through egress:8180, the answer as JSON. argv:
# target, extra header lines (CRLF-separated, may be empty), bytes to send through the tunnel.
CONNECT_PROBE = r"""
import json, socket, sys
target, extra, payload = sys.argv[1], sys.argv[2], sys.argv[3].encode()
out = {}
try:
    s = socket.create_connection(("egress", 8180), timeout=10)
except OSError as exc:
    print(json.dumps({"error": exc.__class__.__name__}))
    sys.exit(0)
s.settimeout(10)
head = "CONNECT %s HTTP/1.1\r\nHost: %s\r\n%s\r\n" % (target, target, extra)
s.sendall(head.encode("latin-1"))
data = b""
try:
    while b"\r\n\r\n" not in data:
        chunk = s.recv(4096)
        if not chunk:
            break
        data += chunk
    first, _, rest = data.partition(b"\r\n\r\n")
    words = first.split(b" ")
    out["status"] = int(words[1]) if first.startswith(b"HTTP/1.") and len(words) > 1 else 0
    if out["status"] == 200:
        if payload:
            s.sendall(payload)
        while b"\n" not in rest:
            chunk = s.recv(4096)
            if not chunk:
                break
            rest += chunk
        out["tunnel"] = rest.decode("latin-1")
    else:
        while True:
            chunk = s.recv(4096)
            if not chunk:
                break
            rest += chunk
        out["body"] = rest.decode("latin-1")
except OSError as exc:
    out["error"] = exc.__class__.__name__
s.close()
print(json.dumps(out))
"""


def connect(stack, target: str, extra: str = "", payload: str = "",
            caller: str = "claude-install") -> dict:
    proc = stack.exec(caller, ["/usr/bin/python3", "-I", "-c", CONNECT_PROBE, target, extra,
                               payload])
    assert proc.returncode == 0, proc.stderr[-1000:]
    return json.loads(proc.stdout)


def fixture_stack(stack_factory, *more: Path):
    stack = stack_factory(extra_files=[FIXTURES, *more])
    stack.wait_healthy()
    return stack


def egress_log(stack) -> list[str]:
    return [line for line in stack.logs(SERVICE).splitlines() if line.startswith("egress-proxy: ")]


def inspect(stack, service: str, fmt: str) -> str:
    cid = stack.compose("ps", "-aq", service, check=True).stdout.strip()
    proc = subprocess.run(["docker", "inspect", "-f", fmt, cid], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


HEALTH_FROM_HOME = ("import http.client as h, sys; c = h.HTTPConnection('egress', 8099, "
                     "timeout=10); c.request('GET', sys.argv[1]); r = c.getresponse(); "
                     "print(r.status); sys.stdout.write(r.read().decode())")


# --- the container --------------------------------------------------------------------------


def test_egress_health_check_passes(stack):
    """Docker's check (the gateway's one verdict) passes: the proxy's own check, and the relay
    probe, which gets the proxy's fixed refusal of a GET through :8180."""
    stack.wait_healthy()
    assert inspect(stack, SERVICE, "{{.State.Health.Status}}") == "healthy"
    proc = stack.exec("bphome", ["python3", "-I", "-c", HEALTH_FROM_HOME, "/healthz"])
    assert proc.returncode == 0, proc.stderr
    status, body = proc.stdout.split("\n", 1)
    assert (int(status), body) == (
        200, f"stack-gateway: ok: egress: {OK}; relay :8180 reaches egress (GET /: HTTP 405, "
             f"{REFUSAL_MARK})\n")


def test_egress_runs_as_its_own_user_under_docker_init(stack):
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["id", "-u"])
    assert (proc.returncode, proc.stdout.strip()) == (0, UID), proc
    proc = stack.exec(SERVICE, ["sh", "-c",
                                "for s in /proc/[0-9]*/stat; do read -r pid comm st ppid rest "
                                "2>/dev/null < \"$s\" || continue; u=$(awk '/^Uid:/ {print $2, "
                                "$3, $4, $5}' \"${s%stat}status\" 2>/dev/null); "
                                "[ -n \"$u\" ] || continue; echo \"$pid $ppid $comm $u\"; "
                                "done"])
    assert proc.returncode == 0, proc.stderr
    rows = {int(r.split()[0]): r.split() for r in proc.stdout.splitlines() if r.strip()}
    assert rows[1][2] == "(docker-init)", rows[1]
    gateway = [pid for pid, r in rows.items() if r[2] == "(stack-gateway)"]
    assert len(gateway) == 1 and rows[gateway[0]][1] == "1", rows
    child = [pid for pid, r in rows.items() if r[2] == "(egress-proxy)"]
    assert len(child) == 1 and rows[child[0]][1] == str(gateway[0]), rows
    assert {tuple(r[3:]) for r in rows.values()} == {(UID,) * 4}, rows


def test_egress_holds_no_credential(stack):
    """Spec M4, section 2: no secrets directory, no secret group, no volume; the processes'
    environment is the gateway's three settings and the image's own."""
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["sh", "-c", "test -e /secrets"])
    assert proc.returncode != 0, "egress has a /secrets path"
    proc = stack.exec(SERVICE, ["id", "-G"])
    assert proc.stdout.split() == [UID], proc.stdout
    mounts = inspect(stack, SERVICE, "{{json .Mounts}}")
    assert json.loads(mounts) in ([], None), mounts
    proc = stack.exec(SERVICE, ["sh", "-c", "for p in /proc/[0-9]*; do tr '\\0' '\\n' < "
                                            "$p/environ 2>/dev/null; done"])
    names = {line.split("=", 1)[0] for line in proc.stdout.splitlines() if "=" in line}
    assert not {n for n in names if re.search(r"PROXY|TOKEN|KEY|SECRET|PASS", n, re.I)}, names


def test_egress_allow_list_is_the_pinned_one_and_immutable(stack):
    """The image's list is the repo's pinned file, root 0644 in a root 0755 directory on a
    read-only root. Neither egress's user nor the terminal's future uid (7400, bp) can write
    it, rename over it, replace its directory or point it elsewhere through a link."""
    stack.wait_healthy()
    proc = stack.exec(SERVICE, ["cat", LIST_IN_IMAGE])
    assert (proc.returncode, proc.stdout) == (0, ALLOW.read_text())
    proc = stack.exec(SERVICE, ["stat", "-c", "%u:%g:%a", LIST_IN_IMAGE, "/opt/bp/etc/egress"])
    assert proc.stdout.split() == ["0:0:644", "0:0:755"], proc.stdout
    attempts = [": > /opt/bp/etc/egress/allow",
                "echo example.com >> /opt/bp/etc/egress/allow",
                "cp /opt/bp/etc/egress/allow /tmp/a && mv /tmp/a /opt/bp/etc/egress/allow",
                "mv /opt/bp/etc/egress /opt/bp/etc/egress.old",
                "ln -sf /tmp/allow /opt/bp/etc/egress/allow",
                "rm -f /opt/bp/etc/egress/allow"]
    for user in (UID, "7400"):
        for attempt in attempts:
            proc = stack.exec(SERVICE, ["sh", "-c", attempt], user=f"{user}:{user}")
            assert proc.returncode != 0, (user, attempt)
    proc = stack.exec(SERVICE, ["cat", LIST_IN_IMAGE])
    assert proc.stdout == ALLOW.read_text()


def test_egress_listens_on_loopback_and_only_its_callers_reach_it(stack_factory):
    """3128 is bound to egress's loopback only; the relay answers bphome, the home app's
    container (the proxy's fixed refusal of a GET), and the claude-install caller; a container on the same network with no
    allowed name gets the connection closed with no answer, and the gateway logs it."""
    stack = fixture_stack(stack_factory)
    proc = stack.exec(SERVICE, ["sh", "-c",
                                "awk 'NR > 1 && $4 == \"0A\" {print $2}' /proc/net/tcp /proc/net/tcp6"])
    listening = {a for a in proc.stdout.split() if not a.startswith("0B00007F:")}
    # 3128 is 0C38; the gateway's 8180 (1FF4) and 8099 (1FA3).
    assert "0100007F:0C38" in listening, listening
    assert {a.rsplit(":", 1)[1] for a in listening} == {"0C38", "1FF4", "1FA3"}, listening
    home = stack.exec("bphome", ["python3", "-I", "-c",
                                 "import http.client as h; c = h.HTTPConnection('egress', 8180, "
                                 "timeout=5); c.request('GET', '/'); r = c.getresponse(); "
                                 "print(r.status, r.read().decode().strip())"])
    assert home.stdout.startswith(f"405 {REFUSAL_MARK}"), home
    assert connect(stack, f"{UNLISTED}:443")["status"] == 403
    stranger = connect(stack, f"{UNLISTED}:443", caller="egress-stranger")
    assert stranger.get("status", 0) == 0 and not stranger.get("body"), stranger
    assert "refused a connection from" in stack.logs(SERVICE)


# --- default deny, with its control ------------------------------------------------------------


def test_unlisted_fixture_reachable_with_enforcement_off(stack_factory, tmp_path):
    """The control: a test-only override (written here, never committed) mounts a list with
    the shipped lines plus the unlisted fixture's name. Through the same caller and path, both
    the listed and the unlisted fixture answer, so the unlisted one is reachable at all."""
    wider = tmp_path / "allow"
    wider.write_text(ALLOW.read_text() + f"# test only: the control's unlisted fixture\n{UNLISTED}\n")
    wider.chmod(0o644)
    override = tmp_path / "enforcement-off.yaml"
    override.write_text(json.dumps({"services": {SERVICE: {"volumes": [
        {"type": "bind", "source": str(wider), "target": LIST_IN_IMAGE, "read_only": True}]}}}))
    stack = fixture_stack(stack_factory, override)
    listed = connect(stack, f"{LISTED}:443")
    assert (listed.get("status"), listed.get("tunnel")) == (200, "bp-egress-fixture: fixture-listed\n"), listed
    unlisted = connect(stack, f"{UNLISTED}:443")
    assert (unlisted.get("status"), unlisted.get("tunnel")) == (
        200, "bp-egress-fixture: fixture-unlisted\n"), unlisted


def test_unlisted_fixture_refused_with_enforcement_on(stack_factory):
    """The shipped list: through the same path, the unlisted fixture is refused with the fixed
    body and the listed one answers."""
    stack = fixture_stack(stack_factory)
    unlisted = connect(stack, f"{UNLISTED}:443")
    assert unlisted["status"] == 403 and unlisted["body"].startswith(REFUSAL_MARK), unlisted
    listed = connect(stack, f"{LISTED}:443")
    assert (listed.get("status"), listed.get("tunnel")) == (200, "bp-egress-fixture: fixture-listed\n"), listed
    lines = egress_log(stack)
    assert [line for line in lines if f" refused name={UNLISTED} port=443 " in line], lines
    assert [line for line in lines if f" allowed name={LISTED} port=443 " in line], lines


def test_unlisted_address_by_ip_refused(stack_factory):
    """By address, not name: the proxy refuses it, and the caller has no route of its own."""
    stack = fixture_stack(stack_factory)
    for target in ("11.0.0.11:443", "11.0.0.10:443", "[::ffff:11.0.0.11]:443"):
        assert connect(stack, target)["status"] == 403, target
    proc = stack.exec("claude-install", ["/usr/bin/python3", "-I", "-c",
                                        "import socket; socket.create_connection(('11.0.0.11', "
                                        "443), timeout=5)"])
    assert proc.returncode != 0, "the caller reached the fixture without the proxy"


def test_alternate_dns_does_not_bypass(stack_factory):
    """A resolver other than Docker's gets no query through (no route), and connecting to an
    address learned elsewhere fails the same way: the proxy only takes names it resolves."""
    stack = fixture_stack(stack_factory)
    probe = ("import socket\n"
             "q = bytes.fromhex('abcd01000001000000000000076578616d706c6503636f6d0000010001')\n"
             "for server in ('1.1.1.1', '8.8.8.8', '11.0.0.11'):\n"
             "    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
             "    s.settimeout(3)\n"
             "    try:\n"
             "        s.sendto(q, (server, 53))\n"
             "        s.recvfrom(512)\n"
             "        print('answered', server)\n"
             "    except OSError as exc:\n"
             "        print('no answer', server, exc.__class__.__name__)\n")
    proc = stack.exec("claude-install", ["/usr/bin/python3", "-I", "-c", probe])
    assert proc.returncode == 0, proc.stderr
    assert "answered" not in proc.stdout, proc.stdout


def test_ipv6_does_not_bypass(stack_factory):
    """No IPv6 route out of the caller, and the proxy refuses every IPv6 literal."""
    stack = fixture_stack(stack_factory)
    for target in ("[::1]:443", "[2606:4700:4700::1111]:443", "[64:ff9b::b00:b]:443"):
        assert connect(stack, target)["status"] == 403, target
    proc = stack.exec("claude-install", ["/usr/bin/python3", "-I", "-c",
                                        "import socket; socket.create_connection("
                                        "('2606:4700:4700::1111', 443), timeout=5)"])
    assert proc.returncode != 0, "the caller has an IPv6 route out"
    proc = stack.exec("claude-install", ["sh", "-c", "cat /proc/net/if_inet6 2>/dev/null || true"])
    addresses = [line.split()[0] for line in proc.stdout.splitlines() if line.strip()]
    assert set(addresses) <= {"00000000000000000000000000000001"}, addresses


def test_egress_refuses_private_and_stack_destinations(stack_factory):
    """Listed names that resolve (in egress's host file, compose.egress-fixtures.yaml) to a
    private address, the cloud metadata address, loopback, and front's address on the fixture
    network (public-looking, but a stack service): each refused, with the reason logged."""
    stack = fixture_stack(stack_factory)
    cases = {"claude.ai": "private", "platform.claude.com": "link-local",
             "claude.com": "loopback", "downloads.claude.ai": "stack service"}
    for name in cases:
        answer = connect(stack, f"{name}:443")
        assert answer["status"] == 403 and answer["body"].startswith(REFUSAL_MARK), (name, answer)
    lines = egress_log(stack)
    for name, why in cases.items():
        mine = [line for line in lines if f" refused name={name} port=443 " in line]
        assert mine and why in mine[0], (name, mine)


def test_egress_log_holds_no_tunnel_content(stack_factory):
    stack = fixture_stack(stack_factory)
    extra = f"Proxy-Authorization: Basic {MARKER}\r\nUser-Agent: agent-{MARKER}\r\n"
    answer = connect(stack, f"{LISTED}:443", extra=extra, payload=f"tunnel {MARKER}")
    assert answer.get("status") == 200, answer
    assert connect(stack, f"{UNLISTED}:443", extra=extra)["status"] == 403
    logs = stack.logs(SERVICE)
    assert MARKER not in logs and "agent-" not in logs and "Proxy-Authorization" not in logs
    allowed = [line for line in egress_log(stack) if f" allowed name={LISTED} port=443 " in line]
    assert allowed and re.search(r' up=\d+ down=\d+$', allowed[-1]), allowed


# --- no other container gained a route ----------------------------------------------------


def test_outside_name_does_not_resolve_on_an_internal_only_network(stack_factory):
    """Spec S0 F6 (not measured in S0; this test is the experiment): a container on install
    only, like the installer and the terminal will be, cannot resolve an outside name, so DNS
    is no channel out. If this fails, Docker's resolver forwards outside names from an
    internal-only network: claude-install (this caller) and the terminal (S9) must then get
    `dns: ["127.0.0.1"]` (spec Task 4.10, DNS)."""
    stack = fixture_stack(stack_factory)
    proc = stack.exec("claude-install", ["/usr/bin/python3", "-I", "-c",
                                        "import socket\n"
                                        "for n in ('example.com', 'api.anthropic.com'):\n"
                                        "    try:\n"
                                        "        print('resolved', n, socket.getaddrinfo(n, 443)[0][4][0])\n"
                                        "    except OSError as exc:\n"
                                        "        print('no answer', n, exc.__class__.__name__)\n"])
    assert proc.returncode == 0, proc.stderr
    assert "resolved" not in proc.stdout, proc.stdout


def test_existing_containers_gained_no_route_to_egress(stack):
    """Only the front door (front, bphome) and the Ollama relay share a network with egress
    (edge, and since Task 4.3 agent, which the relay joined for the terminal's judge; egress's
    gateway lets neither front nor the relay in), and agent-economics shares agent with it and
    is not let in either; every other container of the stack cannot even resolve it, so none
    gained a way out (the compose rule
    test_only_egress_and_front_join_a_network_with_outside_access, driven for real)."""
    stack.wait_healthy()
    probe = ("import socket\n"
             "try:\n"
             "    socket.getaddrinfo('egress', 8180)\n"
             "    print('resolved')\n"
             "except OSError:\n"
             "    print('no answer')\n")
    # Milestone 2's containers off edge too (the merge of main into the M4 head).
    for container in ("event-router", "a2a-gateway", "project-state", "runtime-security",
                      "metrics-engine", "compliance", "docs-portal", "memory", "memory-dashboard",
                      "authz-broker"):
        proc = stack.exec(container, ["/usr/bin/python3", "-I", "-c", probe])
        assert (proc.returncode, proc.stdout.strip()) == (0, "no answer"), (container, proc)
    # agent-economics shares agent with egress, where the terminal reaches it: the name resolves
    # there, and egress's gateway closes the connection without an answer and logs it. bphome,
    # which that gateway lets in, gets the proxy's own refusal of the same unlisted name.
    assert connect(stack, f"{UNLISTED}:443", caller="bphome").get("status") == 403
    refused = "(allowed: bphome, workspace, claude-install and loopback)"
    before = stack.logs(SERVICE).count(refused)
    answer = connect(stack, f"{UNLISTED}:443", caller="agent-economics")
    assert answer in ({"status": 0, "body": ""}, {"error": "ConnectionResetError"}), answer
    assert stack.logs(SERVICE).count(refused) > before, stack.logs(SERVICE)[-2000:]
    peer = f"{stack.project}-peer-{uuid.uuid4().hex[:8]}"
    for network in ("internal", "work"):
        cmd = ["docker", "run", "--rm", "--pull", "never", "--name", peer,
               "--network", f"{stack.project}_{network}", "--read-only", "--cap-drop", "ALL",
               "--security-opt", "no-new-privileges:true", "--user", "7000:7000",
               "--entrypoint", "python3", stack.env["BP_INIT_IMAGE"], "-I", "-c", probe]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        assert (proc.returncode, proc.stdout.strip()) == (0, "no answer"), (network, proc.stderr)
