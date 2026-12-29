"""Task 1.2 (Revision 2/3): the stack's own role images, run one at a time.

Every own image (each compose service with a build section) is run directly
with `docker run --rm --pull never --network none --read-only`, as its compose
user. Nothing is pulled or published; each container is labelled and checked
for leftovers. The images are the locally built images dev.env names.

- test_single_python_and_node_versions: one exact Python 3.14 and one exact
  Node 26 across every image except -browser, which carries what its pinned
  Playwright image ships and is checked on its own (Revision 3).
- the architecture guard refuses riscv64 before anything else is built.
- every role ships /opt/bp/bin/healthcheck, and the checks fail closed.

Plan Revision 8: several containers can run one role image, and only the first
carries the build: key, so a role is found through its build context
(images/<role>), not its service name: python-services is built by event-router.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import uuid

import pytest

from pathlib import Path

from compose_harness import REPO_ROOT, Stack, new_project_name

pytestmark = pytest.mark.container

EXEMPT = {"browser"}
# The runtimes each role must actually carry (a missing one is a failure, so the
# single-version check can never pass vacuously).
# -workspace carries Python only in this build (Task 1.8: the exporter); Node arrives
# with Claude Code in Milestone 4, and this entry gains it then.
# -node-services carries the stack's one Python too, for the gateway (plan Revision 8, owner's
# answer 3; Task 2.2, M2).
REQUIRED = {"python-services": {"python"}, "front": {"python"},
            "node-services": {"python", "node"}, "workspace": {"python"}}
PY_VERSION = re.compile(r"Python 3\.14\.\d+")
NODE_VERSION = re.compile(r"v26\.\d+\.\d+")
FIND_RUNTIMES = r"""
find / -xdev \( -type f -o -type l \) \( -name 'python*' -o -name node -o -name nodejs \) \
  2>/dev/null | sort | while IFS= read -r p; do
  case ${p##*/} in
    python | python[0-9] | python[0-9].[0-9] | python[0-9].[0-9][0-9]) kind=python ;;
    node | nodejs) kind=node ;;
    *) continue ;;
  esac
  [ -x "$p" ] || continue
  v=$("$p" --version 2>&1 | sed -n 1p)
  printf '%s\t%s\t%s\n' "$kind" "$p" "$v"
done
"""


def role_builders() -> dict[str, str]:
    """{role: the compose service that builds it}: the role is its build context's name."""
    cfg = Stack(new_project_name()).config()
    out: dict[str, str] = {}
    for name, spec in sorted(cfg["services"].items()):
        if "build" in spec:
            role = Path(spec["build"]["context"]).name
            assert role not in out, f"{role} is built by {out[role]} and {name}"
            out[role] = name
    assert {"init", "python-services", "node-services", "workspace", "front"} <= set(out), out
    return out


def own_images() -> dict[str, tuple[str, str]]:
    """{role: (image, compose user of its builder)} for every own role image."""
    services = Stack(new_project_name()).config()["services"]
    return {role: (services[svc]["image"], services[svc]["user"])
            for role, svc in role_builders().items()}


def compose_build_contexts(role: str) -> dict[str, str]:
    """The role's build.additional_contexts from the resolved compose config."""
    service = role_builders()[role]
    contexts = Stack(new_project_name()).config()["services"][service]["build"].get(
        "additional_contexts", {})
    assert "bpbuild" in contexts, (role, contexts)
    return contexts


def run_image(image: str, user: str, args: list[str], entrypoint: str = "/bin/sh",
              mounts: list[str] = (), env: dict[str, str] | None = None,
              timeout_s: float = 300, init: bool = False) -> subprocess.CompletedProcess:
    label = f"bp-test-images={uuid.uuid4().hex[:12]}"
    cmd = ["docker", "run", "--rm", "--pull", "never", "--network", "none", "--read-only",
           "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--user", user,
           "--tmpfs", "/tmp", "--label", label, "--entrypoint", entrypoint]
    if init:  # Docker's init as PID 1, as compose runs the long-running roles
        cmd.append("--init")
    for m in mounts:
        cmd += ["--mount", m]
    for k, v in (env or {}).items():
        cmd += ["-e", f"{k}={v}"]
    try:
        return subprocess.run([*cmd, image, *args], capture_output=True, text=True,
                              timeout=timeout_s)
    finally:
        left = subprocess.run(["docker", "ps", "-aq", "--filter", f"label={label}"],
                              capture_output=True, text=True, timeout=60).stdout.split()
        assert left == [], f"left behind containers {left}"


def runtimes(image: str, user: str) -> list[tuple[str, str, str]]:
    proc = run_image(image, user, ["-c", FIND_RUNTIMES])
    assert proc.returncode == 0, proc.stderr
    return [tuple(line.split("\t")) for line in proc.stdout.splitlines() if line]


def test_single_python_and_node_versions():
    found: dict[str, dict[str, set[str]]] = {}
    for role, (image, user) in own_images().items():
        found[role] = {"python": set(), "node": set()}
        for kind, path, version in runtimes(image, user):
            found[role][kind].add(version)
        for kind in REQUIRED.get(role, set()):
            assert found[role][kind], f"{role} carries no {kind} interpreter"
    stack_wide = {"python": set(), "node": set()}
    for role, kinds in found.items():
        for kind, versions in kinds.items():
            # Every image, -browser included, carries at most one version of each.
            assert len(versions) <= 1, f"{role} carries several {kind} versions: {versions}"
            if role not in EXEMPT:
                stack_wide[kind] |= versions
    assert len(stack_wide["python"]) == 1, f"Python versions across the stack: {found}"
    assert all(PY_VERSION.fullmatch(v) for v in stack_wide["python"]), stack_wide
    assert len(stack_wide["node"]) <= 1, f"Node versions across the stack: {found}"
    assert all(NODE_VERSION.fullmatch(v) for v in stack_wide["node"]), stack_wide


def test_role_images_run_as_their_compose_user():
    for role, (image, user) in own_images().items():
        inspect = subprocess.run(["docker", "image", "inspect", "-f", "{{.Config.User}}", image],
                                 capture_output=True, text=True, timeout=60)
        assert inspect.returncode == 0, inspect.stderr
        assert inspect.stdout.strip() == user, (role, inspect.stdout)
        uid = user.split(":")[0]
        assert uid != "0", role
        proc = run_image(image, user, ["-c", "id -u"])
        assert (proc.returncode, proc.stdout.strip()) == (0, uid), (role, proc.stderr)


def test_every_role_ships_its_healthcheck():
    for role, (image, user) in own_images().items():
        proc = run_image(image, user, ["-c", "test -f /opt/bp/bin/healthcheck && "
                                             "test -x /opt/bp/bin/healthcheck"])
        assert proc.returncode == 0, f"{role} has no executable /opt/bp/bin/healthcheck"


def services_table() -> list[tuple[str, str]]:
    """(service, uid) rows of the image's services table (plan Revision 8, call 2)."""
    path = REPO_ROOT / "images" / "python-services" / "rootfs" / "opt" / "bp" / "etc" / "services"
    rows = [tuple(line.split()[:2]) for line in path.read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")]
    assert rows, path
    return rows


def test_python_services_image_has_no_s6_and_one_user_per_service():
    """Plan Revision 8, call 1: no s6 in the image (the gateway is the entrypoint and
    docker-init PID 1); call 2: a user per service from the services table, uid = gid,
    and a service directory for each row and no other."""
    image, user = own_images()["python-services"]
    rows = services_table()
    proc = run_image(image, user, ["-c",
                                   "find / -xdev \\( -name 's6*' -o -name 'execline*' \\) "
                                   "-not -path '/proc/*' 2>/dev/null; "
                                   "for p in /init /package /command /etc/s6-overlay /run/service; "
                                   "do test -e $p && echo present $p; done; echo end"])
    assert proc.stdout == "end\n", f"s6 is still in the image:\n{proc.stdout}"
    proc = run_image(image, user, ["-c", "cat /etc/passwd; echo --; cat /etc/group; echo --; "
                                         "ls /opt/bp/services"])
    passwd, group, dirs = proc.stdout.split("--\n")
    for service, uid in rows:
        assert f"{service}:x:{uid}:{uid}:" in passwd, (service, passwd)
        assert f"\n{service}:x:{uid}:" in f"\n{group}", (service, group)
    assert dirs.split() == sorted(s for s, _ in rows), dirs


def open_to_the_image(root: Path) -> None:
    """Let the image's own user read the bind-mounted tree ROOT, as it can the image's files:
    folders 0755, files 0644, or 0755 when executable. build/release.sh runs the suite under
    umask 077, and native Linux enforces those modes in the container; Docker Desktop does not."""
    for path in (root, *root.rglob("*")):
        path.chmod(0o755 if path.is_dir() or path.stat().st_mode & 0o100 else 0o644)


def test_python_services_healthcheck_fails_closed(tmp_path):
    """Plan Revision 8, call 1; step A review 4: the health check runs the gateway self-check,
    which asks the gateway's one verdict (GET /healthz), and fails closed on anything else."""
    image, user = own_images()["python-services"]
    check = "/opt/bp/bin/healthcheck"
    # As shipped, the container's environment names no service: unhealthy.
    proc = run_image(image, user, [], entrypoint=check)
    assert (proc.returncode, proc.stdout) == (1, "healthcheck: BP_SERVICE is not set\n")
    # Named but not started (no gateway answers): the self-check cannot ask the verdict.
    proc = run_image(image, user, [], entrypoint=check, env={"BP_SERVICE": "event-router"})
    assert (proc.returncode, proc.stdout) == (
        1, "healthcheck: stack-gateway: stack-gateway: the health listener on 127.0.0.1:8099 "
           "failed: ConnectionRefusedError\n"), proc.stdout
    proc = run_image(image, user, [], entrypoint=check, env={"BP_SERVICE": "../event-router"})
    assert (proc.returncode, proc.stdout) == (
        1, "healthcheck: BP_SERVICE is not a service name: ../event-router\n")

    rc = tmp_path / "rc"
    rc.mkdir()
    open_to_the_image(rc)
    mount = [f"type=bind,src={rc},dst=/rc,readonly"]
    env = {"BP_GATEWAY_SELF_CHECK": "/rc/gateway-check", "BP_CHECK_TIMEOUT": "2"}

    def script(path: Path, body: str | None) -> None:
        if path.exists():
            path.unlink()
        if body is not None:
            path.write_text(f"#!/bin/sh\n{body}\n")
            path.chmod(0o755)

    def health(service: str = "alpha") -> tuple[int, str]:
        proc = run_image(image, user, [], entrypoint=check, mounts=mount,
                         env={**env, "BP_SERVICE": service})
        return proc.returncode, proc.stdout

    gate = rc / "gateway-check"
    script(gate, "echo gateway answers; exit 0")
    assert health() == (0, "healthcheck: ok: alpha stack-gateway\n")
    cases = [("echo 'stack-gateway: the gateway does not count alpha healthy: alpha: down'; exit 1",
              "healthcheck: stack-gateway: stack-gateway: the gateway does not count alpha "
              "healthy: alpha: down\n"),
             ("sleep 30", "healthcheck: stack-gateway: check timed out after 2s\n"),
             (None, "healthcheck: stack-gateway: no executable health check at /rc/gateway-check\n")]
    for gate_body, want in cases:
        script(gate, gate_body)
        assert health() == (1, want), gate_body


def test_python_services_healthcheck_ends_a_check_tree_that_ignores_sigterm(tmp_path):
    """Step A review, finding 2, in the image (BusyBox sh, the image's Python): a self-check
    and a descendant that both ignore SIGTERM are killed at BP_CHECK_TIMEOUT through
    run-bounded, and the health check answers. A killed process left as a zombie (this
    container has no init to reap it) counts as gone."""
    image, user = own_images()["python-services"]
    rc = tmp_path / "rc"
    check = rc / "gateway-check"
    check.parent.mkdir(parents=True)
    check.write_text("#!/bin/sh\ntrap '' TERM\nsh -c 'trap \"\" TERM; echo $$ >> /tmp/pids; "
                     "while :; do sleep 0.1; done' </dev/null >/dev/null 2>&1 &\n"
                     "echo $$ >> /tmp/pids\nwhile :; do sleep 0.1; done\n")
    check.chmod(0o755)
    open_to_the_image(rc)
    script = ("/opt/bp/bin/healthcheck; echo \"rc=$?\"; sleep 1; for p in $(cat /tmp/pids); do "
              "s=$(cut -d' ' -f3 /proc/$p/stat 2>/dev/null); "
              "[ -n \"$s\" ] && [ \"$s\" != Z ] && echo \"alive $p\"; done; echo end")
    proc = run_image(image, user, ["-c", script], mounts=[f"type=bind,src={rc},dst=/rc,readonly"],
                     env={"BP_SERVICE": "alpha", "BP_GATEWAY_SELF_CHECK": "/rc/gateway-check",
                          "BP_CHECK_TIMEOUT": "1"}, timeout_s=60)
    assert proc.stdout == "healthcheck: stack-gateway: check timed out after 1s\nrc=1\nend\n", \
        (proc.stdout, proc.stderr)


DETACHED_SERVER = """\
import http.server, json, os, signal, sys
signal.signal(signal.SIGTERM, signal.SIG_IGN)
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def do_GET(self):
        body = json.dumps({"status": "ok", "taxonomy_loaded": True}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
try:
    srv = http.server.HTTPServer(("127.0.0.1", 8085), H)
except OSError:
    sys.exit(0)
with open("/tmp/pids", "a") as f:
    f.write(f"{os.getpid()}\\n")
srv.serve_forever()
"""

DETACHING_RUN = """#!/bin/sh
/usr/bin/python3 -I -c "import subprocess; subprocess.Popen(['/usr/bin/python3', '-I', \
'/rc/detached_server.py'], start_new_session=True, stdin=subprocess.DEVNULL, \
stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)"
i=0; while [ $i -lt 50 ]; do /usr/bin/python3 -I -c "import socket; \
socket.create_connection(('127.0.0.1', 8085), 0.2).close()" 2>/dev/null && break; \
sleep 0.1; i=$((i+1)); done
echo exited >> /tmp/exited
exit 1
"""

GATEWAY_REAPS = r"""
/opt/bp/libexec/stack-gateway 2>/tmp/gw.log & gw=$!
i=0; until [ -s /tmp/exited ] || [ $i -ge 200 ]; do sleep 0.05; i=$((i+1)); done
s=$(sed -n 1p /tmp/pids)
sleep 0.3
grep -q 'child subreaper: on' /tmp/gw.log && echo subreaper on || echo subreaper off
[ "$(cut -d' ' -f4 /proc/$s/stat)" = "$gw" ] && echo server re-parented to the gateway
sleep 3
st=$(cut -d' ' -f3 /proc/$s/stat 2>/dev/null); echo "server after the restart: ${st:-gone}"
/opt/bp/bin/healthcheck >/dev/null; echo "healthcheck rc=$?"
kill -TERM $gw; wait $gw; echo "gateway rc=$?"
for p in $(cat /tmp/pids); do
  st=$(cut -d' ' -f3 /proc/$p/stat 2>/dev/null); [ -n "$st" ] && echo "left $p $st"
done
grep -c 'restart 1 in 1 s' /tmp/gw.log | sed 's/^/restart lines /'
echo end
"""


def test_python_services_gateway_ends_what_a_failed_run_detached(tmp_path):
    """Step A review 3, in the image under Docker's init and the stack's hardening (read-only,
    no capability, no-new-privileges, the service's uid): a run that starts a loopback
    server in a new session (start_new_session, which leaves its process group), ignoring
    SIGTERM, and exits. The gateway is a child subreaper (prctl needs no capability), so the
    server is re-parented to it rather than to docker-init, is ended before the restart, and
    nothing of any run is left after the gateway stops; the health check is red meanwhile,
    though the server answers the service's probe."""
    image, user = own_images()["python-services"]
    rc = tmp_path / "rc"
    svc = rc / "services" / "alpha"
    (svc / "data").mkdir(parents=True)
    (rc / "detached_server.py").write_text(DETACHED_SERVER)
    (svc / "run").write_text(DETACHING_RUN)
    (svc / "data" / "check").write_text("#!/bin/sh\necho 'alpha: ok'\n")
    (svc / "data" / "probe").write_text("path /health\nstatus 200\ncontains taxonomy_loaded\n")
    for p in (svc / "run", svc / "data" / "check"):
        p.chmod(0o755)
    open_to_the_image(rc)
    proc = run_image(image, user, ["-c", GATEWAY_REAPS], init=True,
                     mounts=[f"type=bind,src={rc},dst=/rc,readonly"],
                     env={"BP_SERVICE": "alpha", "BP_SERVICES_DIR": "/rc/services",
                          "BP_GATEWAY_FORWARD": "8180:8085", "BP_GATEWAY_STOP_GRACE": "1"},
                     timeout_s=90)
    assert proc.stdout == ("subreaper on\nserver re-parented to the gateway\n"
                           "server after the restart: gone\nhealthcheck rc=1\ngateway rc=0\n"
                           "restart lines 1\nend\n"), (proc.stdout, proc.stderr)


def test_workspace_healthcheck_fails_closed():
    """Milestone 4, slice S8: -workspace's Docker check is the gateway's (the
    -python-services image's file, byte for byte), and the exporter's own check is its
    service's data/check. The exporter's check needs the exporter to answer its token: with
    nothing listening, or without the token, it fails. The Docker check fails closed without
    a service name, for a name the image does not ship a check for, and with no gateway."""
    image, user = own_images()["workspace"]
    check = "/opt/bp/services/project-state/data/check"
    proc = run_image(image, user, [], entrypoint=check)
    assert proc.returncode == 1
    assert proc.stdout.startswith("project-state: cannot read the token at "
                                  "/secrets/project-state/token"), proc.stdout
    # A token others can read is refused by the one reader (step A review 4).
    proc = run_image(image, user, [], entrypoint=check, env={"BP_STATE_TOKEN": "/etc/hostname"})
    assert proc.returncode == 1
    assert proc.stdout == ("project-state: cannot read the token at /etc/hostname: can be read "
                           "or written by others (mode 0644); refused\n"), proc.stdout
    # A token under the rule, and nothing listening.
    proc = run_image(image, user, ["-c", "printf 'EXAMPLE-token' > /tmp/token; chmod 0440 "
                                         f"/tmp/token; BP_STATE_TOKEN=/tmp/token {check}"])
    assert proc.returncode == 1
    assert proc.stdout.startswith("project-state: GET /v1/summary failed: "
                                  "ConnectionRefusedError"), proc.stdout
    # Docker's check: the gateway's own file, the same bytes as in -python-services.
    health = "/opt/bp/bin/healthcheck"
    sums = set()
    for role in ("workspace", "python-services"):
        role_image, role_user = own_images()[role]
        proc = run_image(role_image, role_user, ["-c", f"sha256sum {health} "
                                                       "/opt/bp/libexec/stack-gateway "
                                                       "/opt/bp/libexec/stack-gateway-check "
                                                       "/opt/bp/libexec/run-bounded"])
        assert proc.returncode == 0, (role, proc.stderr)
        sums.add(proc.stdout)
    assert len(sums) == 1, sums
    proc = run_image(image, user, [], entrypoint=health)
    assert (proc.returncode, proc.stdout) == (1, "healthcheck: BP_SERVICE is not set\n"), proc
    proc = run_image(image, user, [], entrypoint=health, env={"BP_SERVICE": "project-state"})
    assert proc.returncode == 1
    assert proc.stdout.startswith("healthcheck: stack-gateway: "), proc.stdout
    assert "the health listener on 127.0.0.1:8099 failed: " in proc.stdout, proc.stdout
    # The gateway refuses a service this image does not ship, before anything listens.
    proc = run_image(image, user, [], entrypoint="/opt/bp/libexec/stack-gateway",
                     env={"BP_SERVICE": "event-router", "BP_GATEWAY_FORWARD": "8180:8085"})
    assert proc.returncode == 2 and "this image ships no service event-router" in proc.stderr, \
        (proc.returncode, proc.stderr)
    proc = run_image(image, user, [], entrypoint="/opt/bp/libexec/stack-gateway")
    assert proc.returncode == 2 and "BP_SERVICE is not set" in proc.stderr, proc.stderr


def test_front_healthcheck_fails_closed():
    image, user = own_images()["front"]
    check = "/opt/bp/bin/healthcheck"
    proc = run_image(image, user, [], entrypoint=check)
    assert proc.returncode == 1
    assert proc.stdout.startswith("healthcheck: GET http://127.0.0.1:8080/healthz/front failed: "
                                  "ConnectionRefusedError"), proc.stdout
    proc = run_image(image, user, [], entrypoint=check,
                     env={"BP_FRONT_HEALTH_URL": "http://example.invalid/healthz"})
    assert proc.returncode == 1
    assert "refusing a health URL that is not http on loopback" in proc.stdout


def test_long_running_roles_start_their_supervisor_or_server():
    """-front runs Caddy on its Caddyfile, and nothing else (Milestone 3, slice S1: no s6,
    no home app); -python-services runs its gateway, which starts BP_SERVICE's run script as
    its one child (plan Revision 8, call 1; docker-init is PID 1 through compose's
    init: true), and bphome, the home app, is one of its services; the placeholder start
    scripts are gone."""
    images = own_images()
    want = {"python-services": '["/opt/bp/libexec/stack-gateway"]',
            "front": '["/usr/bin/caddy","run","--config","/etc/caddy/Caddyfile","--adapter",'
                     '"caddyfile"]',
            "node-services": '["/opt/bp/libexec/stack-gateway"]',
            # Milestone 4, slice S8: the exporter runs under the gateway, as every service.
            "workspace": '["/opt/bp/libexec/stack-gateway"]'}
    for role, entrypoint in want.items():
        image, user = images[role]
        proc = subprocess.run(["docker", "image", "inspect", "-f", "{{json .Config.Entrypoint}}",
                               image], capture_output=True, text=True, timeout=60)
        assert proc.stdout.strip() == entrypoint, (role, proc.stdout)
        proc = run_image(image, user, ["-c", "test ! -e /opt/bp/bin/start"])
        assert proc.returncode == 0, f"{role} still ships /opt/bp/bin/start"
    image, user = images["front"]
    proc = run_image(image, user, ["validate", "--config", "/etc/caddy/Caddyfile", "--adapter",
                                   "caddyfile"], entrypoint="/usr/bin/caddy",
                     env={"HOME": "/tmp", "XDG_CONFIG_HOME": "/tmp/c", "XDG_DATA_HOME": "/tmp/d"})
    assert proc.returncode == 0 and "Valid configuration" in proc.stdout + proc.stderr, proc
    # Nothing of s6, and nothing of the home app, is left in -front. The one `venv` that
    # stays is the standard library's own module of that name, part of the base's Python
    # (found by the first container run of this test, 2026-11-17): it is no virtual
    # environment, so exactly that path is excepted and any other `venv` still fails.
    proc = run_image(image, user, ["-c",
                                   "find / -xdev \\( -name 's6*' -o -name 'execline*' -o -name "
                                   "'bphome*' -o -name 'venv' -o -name '*.woff2' \\) "
                                   "-not -path '/proc/*' -not -path '/usr/lib/python3.14/venv' "
                                   "2>/dev/null; "
                                   "for p in /init /package /command /etc/s6-overlay /run/service "
                                   "/opt/bp/libexec /opt/bp/home /opt/bp/bphome /opt/bp/services; "
                                   "do test -e $p && echo present $p; done; echo end"])
    assert proc.stdout == "end\n", f"left in the front image:\n{proc.stdout}"
    # The home app is a service of -python-services: its run script, launcher and venv.
    image, user = images["python-services"]
    proc = run_image(image, user, ["-c", "tail -n 1 /opt/bp/services/bphome/run; "
                                         "head -n 1 /opt/bp/libexec/bphome-serve; "
                                         "test -x /opt/bp/bphome/venv/bin/python3 && echo venv; "
                                         "test -f /opt/bp/bphome/app/bphome/app.py && echo app"])
    assert proc.stdout.split("\n") == [
        "exec /opt/bp/libexec/bphome-serve", "#!/opt/bp/bphome/venv/bin/python3 -I", "venv",
        "app", ""], proc.stdout


def test_pinned_third_party_versions_are_what_ships():
    """Caddy is the version build/caddy/go.mod pins, built from source with the locked Go
    and the fixed modules, and the runtime image carries no Go toolchain. The home app's
    fonts, from build/third-party.lock, are in -python-services with it. (No image carries
    s6-overlay since Milestone 3, slice S1; test_long_running_roles_start_their_supervisor_
    or_server and test_python_services_image_has_no_s6_and_one_user_per_service check that.)"""
    import tomllib
    lock = tomllib.loads((REPO_ROOT / "build" / "third-party.lock").read_text())
    caddy_ver = re.search(r"^require github\.com/caddyserver/caddy/v2 v(\S+)$",
                          (REPO_ROOT / "build" / "caddy" / "go.mod").read_text(), re.M)[1]
    images = own_images()
    image, user = images["front"]
    proc = run_image(image, user, ["version"], entrypoint="/usr/bin/caddy")
    assert proc.stdout.startswith(f"v{caddy_ver} "), proc.stdout
    proc = run_image(image, user, ["build-info"], entrypoint="/usr/bin/caddy")
    info = proc.stdout
    assert proc.returncode == 0, proc.stderr
    assert f"go\tgo{lock['go']['version']}" in info, info[:400]
    # Every module compiled into the binary has its publish time recorded (cooled).
    recorded = {tuple(line.split()[:2]) for line in
                (REPO_ROOT / "build" / "caddy" / "modules.published").read_text().splitlines()}
    deps = [tuple(line.split("\t")[1:3]) for line in info.splitlines() if line.startswith("dep\t")]
    assert deps and not [d for d in deps if d not in recorded], [d for d in deps if d not in recorded]
    assert "=>" not in info, "a replaced module in the shipped caddy"
    for dep in (f"dep\tgithub.com/caddyserver/caddy/v2\tv{caddy_ver}\t",
                "dep\tgolang.org/x/net\tv0.64.0\t", "dep\tgithub.com/go-jose/go-jose/v4\tv4.1.6\t",
                "build\t-trimpath=true", "build\tCGO_ENABLED=0"):
        assert dep in info, dep
    proc = run_image(image, user, ["-c", "command -v go; ls -d /usr/local/go /tmp/gopath 2>/dev/null; "
                                         "test -f /usr/share/licenses/go/LICENSE && echo go-license"])
    assert proc.stdout.split() == ["go-license"], proc.stdout
    # The self-hosted fonts (plan Revision 6, call 14): the five WOFF2 files the stylesheet
    # names, each a WOFF2 file, and the SIL OFL 1.1 of both packages, in the home app's image.
    image, user = images["python-services"]
    proc = run_image(image, user, ["-c", "cd /opt/bp/bphome/app/bphome/static/fonts && "
                                         "for f in *; do printf '%s %s\\n' \"$f\" \"$(head -c 4 \"$f\")\"; done; "
                                         "head -n 9 /usr/share/licenses/ibm-plex-sans/LICENSE.txt "
                                         "/usr/share/licenses/ibm-plex-sans-condensed/LICENSE.txt "
                                         "| grep -c '^SIL OPEN FONT LICENSE Version 1.1 '"])
    assert proc.stdout.split("\n") == [
        "IBMPlexSans-Bold.woff2 wOF2", "IBMPlexSans-Medium.woff2 wOF2",
        "IBMPlexSans-Regular.woff2 wOF2", "IBMPlexSans-SemiBold.woff2 wOF2",
        "IBMPlexSansCondensed-SemiBold.woff2 wOF2", "2", ""], proc.stdout


def test_init_image_premakes_volume_mount_points():
    image, user = own_images()["init"]
    rows = [line.split() for line in (REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "etc"
                                      / "volume-owners").read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")]
    for vol, uid, gid, mode in rows:
        # Task 8.2: the backups volume's mount point is the tools' /backups (init does not
        # mount it).
        path = {"secrets": "/secrets", "backups": "/backups"}.get(vol, f"/mnt/volumes/{vol}")
        proc = run_image(image, user, ["-c", f"stat -c '%u %g %a' {path}"])
        assert proc.returncode == 0, (vol, proc.stderr)
        assert proc.stdout.split() == [uid, gid, format(int(mode, 8), "o")], vol


def build_for(role: str, platform: str, *extra: str) -> subprocess.CompletedProcess:
    """Build one role with the same additional contexts compose.yaml gives it."""
    contexts = []
    for name, path in compose_build_contexts(role).items():
        contexts += ["--build-context", f"{name}={path}"]
    return subprocess.run(
        ["docker", "buildx", "build", "--pull=false", "--platform", platform, *extra,
         *contexts, "--progress", "plain", str(REPO_ROOT / "images" / role)],
        capture_output=True, text=True, timeout=900, env={**os.environ})


def test_build_refuses_unknown_arch():
    """No role builds for riscv64, and the guard itself stops a riscv64 TARGETARCH.

    The Wolfi base index carries only linux/amd64 and linux/arm64, so a riscv64
    build stops at FROM before the guard runs. The second build proves the guard
    is the first step and fails closed: the platform is arm64 (the base resolves)
    and TARGETARCH is forced to riscv64, so only check_arch.sh can stop it.
    """
    for role in ("init", "python-services", "node-services", "workspace", "front"):
        proc = build_for(role, "linux/riscv64")
        out = proc.stdout + proc.stderr
        assert proc.returncode != 0, f"{role} built for riscv64"
        assert ("unsupported TARGETARCH riscv64" in out
                or "no match for platform in manifest" in out), (role, out[-2000:])

        forced = build_for(role, "linux/arm64", "--build-arg", "TARGETARCH=riscv64")
        out = forced.stdout + forced.stderr
        assert forced.returncode != 0, f"{role} built with TARGETARCH=riscv64"
        assert "unsupported TARGETARCH riscv64" in out, (role, out[-2000:])
        # The guard is the stage's first RUN: nothing after it ran.
        assert "install_wolfi_python:" not in out, (role, out[-2000:])


NO_PIP_PROBE = (
    "for m in pip ensurepip setuptools; do "
    "python3 -c \"import $m\" 2>/dev/null && echo \"importable: $m\"; done; "
    "for c in pip pip3 pip3.14; do command -v $c >/dev/null && echo \"on PATH: $c\"; done; "
    # By name, not prefix: 'pip*' would also hit BusyBox's pipe_progress, execline's
    # pipeline and uvloop's pipe.pxd, none of which is pip; 'setuptools*' would hit cffi's
    # own cffi/setuptools_ext.py in runtime-security's venv (Task 2.8), which is not
    # setuptools. setuptools is named by its package, dist-info, pkg_resources and
    # _distutils_hack instead.
    "find / -xdev \\( -name pip -o -name 'pip[0-9]*' -o -name 'pip-*' -o -name setuptools "
    "-o -name 'setuptools-*' -o -name pkg_resources -o -name _distutils_hack "
    "-o -name '*.whl' \\) -not -path '/proc/*' -not -path '/sys/*' 2>/dev/null; "
    "python3 -c 'import venv, ssl, json, sqlite3; print(\"stdlib ok\")'")


def test_role_images_carry_no_pip():
    """No package installer, vendored pip libraries or bundled wheel at runtime,
    while the standard library the services need still imports."""
    for role, (image, user) in own_images().items():
        proc = run_image(image, user, ["-c", NO_PIP_PROBE])
        assert proc.returncode == 0, (role, proc.stderr)
        assert proc.stdout == "stdlib ok\n", f"{role} still carries pip:\n{proc.stdout}"


def test_no_pip_probe_sees_pip_in_the_base(tmp_path):
    """Negative control: the same probe reports pip in the base plus the locked
    Python, built exactly as the role images build it but without the removal step."""
    lines = (REPO_ROOT / "images" / "init" / "Dockerfile").read_text().splitlines()
    base = next(line.split()[1] for line in lines if line.startswith("FROM "))
    (tmp_path / "Dockerfile").write_text(
        f"FROM {base}\n"
        "ARG TARGETARCH\n"
        "RUN --mount=type=bind,from=bpbuild,source=check_arch.sh,target=/tmp/bp-build/check_arch.sh \\\n"
        "    sh /tmp/bp-build/check_arch.sh\n"
        "RUN --mount=type=bind,from=bpbuild,source=install_wolfi_python.sh,"
        "target=/tmp/bp-build/install_wolfi_python.sh \\\n"
        "    --mount=type=bind,from=bpbuild,source=wolfi-python.lock,"
        "target=/tmp/bp-build/wolfi-python.lock \\\n"
        "    sh /tmp/bp-build/install_wolfi_python.sh /tmp/bp-build/wolfi-python.lock\n")
    tag = f"bp-test-pip-control:{uuid.uuid4().hex[:12]}"
    build = subprocess.run(["docker", "buildx", "build", "--pull=false", "--load", "-t", tag,
                            "--build-context", f"bpbuild={REPO_ROOT / 'build'}", str(tmp_path)],
                           capture_output=True, text=True, timeout=900)
    assert build.returncode == 0, build.stderr[-2000:]
    try:
        proc = run_image(tag, "65534:65534", ["-c", NO_PIP_PROBE])
    finally:
        subprocess.run(["docker", "image", "rm", "-f", tag], capture_output=True, timeout=120)
    assert "importable: ensurepip" in proc.stdout, proc.stdout
    assert "/usr/share/python-wheels/pip-" in proc.stdout, proc.stdout
    assert "stdlib ok" in proc.stdout, proc.stdout
