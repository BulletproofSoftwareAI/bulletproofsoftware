"""-python-services' own runtime pieces, offline on loopback (Task 1.5; plan Revision 8).

Since Revision 8 the image has no s6: every container of the image runs one service, and
stack-gateway is the entrypoint that starts it (calls 1 to 3).
- stack-gateway: refuses a service the image does not ship; starts the one service named
  by BP_SERVICE as its one child, restarts it with backoff and reports restarts and the
  last exit; forwards SIGTERM; the relay, /healthz from the health command (200 / 503 with
  its reason), /healthz/services with one entry, 404 / 405 / 400, and the peer allow-list;
- the event-router check against a fake event-router: green only when the function
  works, red with one line of reason otherwise, and never the token;
- the gateway self-check and /opt/bp/bin/healthcheck, which runs BP_SERVICE's check
  and then the self-check;
- the image layout: the services table, one directory per service, no s6 anywhere.
The same scripts run in the image; tests/container/test_event_router.py covers them there.
"""

from __future__ import annotations

import asyncio
import http.client
import http.server
import importlib.machinery
import importlib.util
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

IMAGE = Path(__file__).resolve().parents[2] / "images" / "python-services"
ROOTFS = IMAGE / "rootfs"
GATEWAY = ROOTFS / "opt" / "bp" / "libexec" / "stack-gateway"
SELF_CHECK = ROOTFS / "opt" / "bp" / "libexec" / "stack-gateway-check"
HEALTHCHECK = ROOTFS / "opt" / "bp" / "bin" / "healthcheck"
SERVICES_DIR = ROOTFS / "opt" / "bp" / "services"
SERVICES_TABLE = ROOTFS / "opt" / "bp" / "etc" / "services"
ROUTER_CHECK = SERVICES_DIR / "event-router" / "data" / "check"
ROUTER_PROBE = SERVICES_DIR / "event-router" / "data" / "probe"
RUN_BOUNDED = ROOTFS / "opt" / "bp" / "libexec" / "run-bounded"
INIT_RUN_BOUNDED = IMAGE.parent / "init" / "rootfs" / "opt" / "bp" / "lib" / "run-bounded"
ROUTER_RUN = SERVICES_DIR / "event-router" / "run"
TOKEN = "t" * 43


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeRouter(http.server.BaseHTTPRequestHandler):
    """Answers like event-router; ``behaviour`` switches individual answers."""

    behaviour: dict = {}

    def log_message(self, *args) -> None:  # quiet
        pass

    def reply(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        b = self.behaviour
        if self.path == "/health" and b.get("plain"):
            self.reply(200, {"status": "ok"})  # some other service's /health
        elif self.path == "/health":
            self.reply(b.get("health_status", 200), {"status": b.get("status", "ok"), "version": "1.1.2",
                                                      "taxonomy_loaded": b.get("taxonomy", True),
                                                      "routes_loaded": True, "dlq_pending": 0})
        elif self.path.startswith("/events"):
            auth = self.headers.get("Authorization", "")
            if b.get("gate_off") or auth == f"Bearer {b.get('token', TOKEN)}":
                self.reply(200, {"events": [], "count": 0})
            else:
                self.reply(401, {"detail": "Unauthorized"})
        else:
            self.reply(404, {"detail": "Not Found"})


@pytest.fixture
def router():
    FakeRouter.behaviour = {}
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeRouter)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv.server_address[1], FakeRouter.behaviour
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def secret_helper(tmp_path):
    def make(token: str = TOKEN, rc: int = 0, stderr: str = "") -> Path:
        p = tmp_path / f"secret-{rc}"
        p.write_text(f"#!/bin/sh\n[ \"$1 $2\" = 'event-router token' ] || exit 9\n"
                     f"printf '%s\\n' '{token}'\nprintf '%s\\n' '{stderr}' >&2\nexit {rc}\n")
        p.chmod(0o755)
        return p
    return make


def run_check(script: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(script)], capture_output=True, text=True,
                          timeout=30, env={"PATH": os.environ["PATH"], **env})


# --- event-router data/check ------------------------------------------------------


def test_router_check_green_only_when_everything_works(router, secret_helper):
    port, _ = router
    proc = run_check(ROUTER_CHECK, {"BP_EVENT_ROUTER_URL": f"http://127.0.0.1:{port}",
                                    "BP_SECRET": str(secret_helper())})
    assert proc.returncode == 0, proc.stdout
    assert proc.stdout == ("event-router: ok: version 1.1.2, token enforced, routing log readable, "
                           "0 DLQ entries pending\n")
    assert TOKEN not in proc.stdout + proc.stderr


@pytest.mark.parametrize("behaviour, needle", [
    ({"health_status": 500}, "GET /health answered 500"),
    ({"status": "degraded"}, "GET /health reports status 'degraded'"),
    ({"taxonomy": False}, "GET /health reports taxonomy_loaded = False"),
    ({"gate_off": True}, "the token gate is off: GET /events without a token answered 200"),
    ({"token": "s" * 43}, "GET /events with the token answered 401"),
])
def test_router_check_red_with_a_reason(router, secret_helper, behaviour, needle):
    port, b = router
    b.update(behaviour)
    proc = run_check(ROUTER_CHECK, {"BP_EVENT_ROUTER_URL": f"http://127.0.0.1:{port}",
                                    "BP_SECRET": str(secret_helper())})
    assert proc.returncode == 1
    assert proc.stdout == f"event-router: {needle}\n"
    assert TOKEN not in proc.stdout + proc.stderr


def test_router_check_red_when_the_token_is_refused_or_down(router, secret_helper):
    port, _ = router
    helper = secret_helper(rc=3, stderr="secret: placeholder secret refused: event-router/token")
    proc = run_check(ROUTER_CHECK, {"BP_EVENT_ROUTER_URL": f"http://127.0.0.1:{port}",
                                    "BP_SECRET": str(helper)})
    assert (proc.returncode, proc.stdout) == (
        1, "event-router: the token is not usable: secret: placeholder secret refused: "
           "event-router/token\n")
    proc = run_check(ROUTER_CHECK, {"BP_EVENT_ROUTER_URL": f"http://127.0.0.1:{free_port()}",
                                    "BP_SECRET": str(secret_helper())})
    assert proc.returncode == 1 and "GET /health failed: ConnectionRefusedError" in proc.stdout
    proc = run_check(ROUTER_CHECK, {"BP_EVENT_ROUTER_URL": "http://example.invalid:8085"})
    assert proc.returncode == 1 and "not http on loopback" in proc.stdout


# --- the image layout (calls 1 and 2) -----------------------------------------------


def services_table() -> dict[str, str]:
    rows = [line.split() for line in SERVICES_TABLE.read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")]
    assert all(len(r) == 2 for r in rows), rows
    table = dict(rows)
    assert len(table) == len(rows), "a service is listed twice"
    return table


def test_services_table_lists_every_shipped_service_with_its_own_uid():
    """Call 2: one row per service, ``<service> <uid>``, in the Python image's 7100 range,
    no uid twice, and exactly the services that ship a directory under /opt/bp/services."""
    table = services_table()
    assert table == {"event-router": "7100"}
    assert len(set(table.values())) == len(table)
    for name, uid in table.items():
        assert re.fullmatch(r"[a-z0-9][a-z0-9-]*", name), name
        assert uid.isdigit() and 7100 <= int(uid) <= 7199, (name, uid)
    shipped = sorted(p.name for p in SERVICES_DIR.iterdir())
    assert shipped == sorted(table)


def test_each_service_ships_its_run_and_its_check():
    """Call 1: /opt/bp/services/<svc>/{run,data/check}, both executable, and data/probe,
    the relay probe (step A review); nothing else of s6's (no type file, no dependencies.d)."""
    for name in services_table():
        d = SERVICES_DIR / name
        files = sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file())
        assert files == ["data/check", "data/probe", "run"], (name, files)
        for f in ("run", "data/check"):
            assert os.access(d / f, os.X_OK), (name, f)
    assert ROUTER_RUN.read_text().splitlines()[-1] == "exec /opt/bp/libexec/event-router-serve"


def test_the_image_has_no_s6():
    """Call 1: the image drops s6-overlay; front keeps its own (tests/unit/test_dockerfiles.py
    and tests/container/test_images.py)."""
    assert not (ROOTFS / "etc" / "s6-overlay").exists()
    text = (IMAGE / "Dockerfile").read_text()
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "s6" not in code.lower(), [line for line in code.splitlines() if "s6" in line.lower()]
    for path in ROOTFS.rglob("*"):
        if path.is_file():
            body = path.read_text()
            assert "s6-overlay" not in body and "s6-rc" not in body, path


def test_dockerfile_creates_every_user_from_the_table_and_checks_every_uid():
    """Call 2: the users come from opt/bp/etc/services, the ownership check loops over every
    uid in it, and the entrypoint is the gateway (call 1)."""
    text = re.sub(r"\\\n", " ", (IMAGE / "Dockerfile").read_text())
    runs = [line for line in text.splitlines() if line.startswith("RUN ")]
    users = [r for r in runs if "adduser" in r]
    assert len(users) == 1, users
    assert "/opt/bp/etc/services" in users[0] and "while read" in users[0], users[0]
    assert re.search(r"addgroup -S -g \"\$uid\" \"\$svc\"", users[0]), users[0]
    assert re.search(r"adduser -S -D -H -u \"\$uid\" -G \"\$svc\"", users[0]), users[0]
    owner = [r for r in runs if "writable by" in r]
    assert len(owner) == 1, owner
    assert "/opt/bp/etc/services" in owner[0] and "-user \"$uid\"" in owner[0], owner[0]
    assert "-group \"$uid\" -perm -0020" in owner[0], owner[0]
    assert re.search(r'^ENTRYPOINT \["/opt/bp/libexec/stack-gateway"\]$', text, re.M)
    # Every service declares its relay probe; the build fails without one.
    assert '[ -f "/opt/bp/services/$svc/data/probe" ]' in users[0], users[0]
    assert re.search(r"^USER 7100:7100$", text, re.M)


def test_scripts_are_executable_with_the_image_interpreters():
    for script, shebang in ((GATEWAY, "#!/usr/bin/python3 -I\n"), (ROUTER_CHECK, "#!/usr/bin/python3 -I\n"),
                            (SELF_CHECK, "#!/usr/bin/python3 -I\n"), (HEALTHCHECK, "#!/bin/sh\n"),
                            (RUN_BOUNDED, "#!/usr/bin/python3 -I\n"),
                            (ROUTER_RUN, "#!/bin/sh\n"),
                            (ROOTFS / "opt" / "bp" / "libexec" / "event-router-serve",
                             "#!/opt/bp/event-router/venv/bin/python3 -I\n")):
        assert script.read_text().startswith(shebang), script
        assert os.access(script, os.X_OK), script


# --- stack-gateway: in-process pieces -------------------------------------------------


def load_gateway():
    loader = importlib.machinery.SourceFileLoader("stack_gateway", str(GATEWAY))
    spec = importlib.util.spec_from_loader("stack_gateway", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_allow_list_accepts_loopback_and_resolved_names_only(monkeypatch):
    gw_mod = load_gateway()

    async def go() -> list[bool]:
        gw = gw_mod.Gateway(["front"], 8085, ["true"], 5)
        loop = asyncio.get_running_loop()

        async def fake_getaddrinfo(name, *args, **kwargs):
            if name == "front":
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.9.0.5", 0))]
            raise OSError("unknown host")

        monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)
        return [await gw.allowed(p) for p in
                ("127.0.0.1", "::1", "10.9.0.5", "10.9.0.6", "not-an-ip", "")]

    assert asyncio.run(go()) == [True, True, True, False, False, False]


def test_health_has_its_own_connection_limit():
    gw_mod = load_gateway()
    assert (gw_mod.FORWARD_CONNECTIONS, gw_mod.HEALTH_CONNECTIONS) == (256, 16)


def test_restart_backoff_doubles_to_30_s_and_resets_after_a_stable_run():
    """Call 3: 1 s, then 2, 4 and so on up to 30 s. A run of STABLE_RUN_S or longer starts
    the next wait at 1 s again, so a service that fails once a day is not held back."""
    gw_mod = load_gateway()
    delays, delay = [], None
    for _ in range(8):
        delay = gw_mod.next_delay(delay, ran_for=0.1)
        delays.append(delay)
    assert delays == [1, 2, 4, 8, 16, 30, 30, 30]
    assert gw_mod.STABLE_RUN_S == 60
    assert gw_mod.next_delay(30, ran_for=59.9) == 30
    assert gw_mod.next_delay(30, ran_for=60) == 1


@pytest.mark.parametrize("returncode, want", [
    (0, "exited with code 0"), (3, "exited with code 3"),
    (-9, "killed by signal 9 (SIGKILL)"), (-15, "killed by signal 15 (SIGTERM)"),
])
def test_exit_reasons_name_the_code_or_the_signal(returncode, want):
    assert load_gateway().describe_exit(returncode) == want


async def idle_relay_then_healthz(gw_mod, check: Path, forward_limit: int,
                                  health_limit: int) -> tuple[int, int, bytes]:
    """Fill every forward slot with an idle relayed connection, queue one more, then
    ask /healthz. Returns (upstream connections, forward connections, /healthz reply)."""
    upstream: list[asyncio.StreamWriter] = []

    async def hold(_r, w):  # an upstream that accepts and never answers
        upstream.append(w)

    up = await asyncio.start_server(hold, "127.0.0.1", 0)
    gw = gw_mod.Gateway([], up.sockets[0].getsockname()[1], [str(check)], 5,
                        forward_limit=forward_limit, health_limit=health_limit)
    fwd = await asyncio.start_server(gw.forward, "127.0.0.1", 0)
    hc = await asyncio.start_server(gw.health, "127.0.0.1", 0)
    clients = []
    try:
        for _ in range(forward_limit + 1):
            clients.append(await asyncio.open_connection("127.0.0.1", fwd.sockets[0].getsockname()[1]))
        for _ in range(100):  # until every slot holds its upstream connection
            if len(upstream) >= forward_limit:
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.2)  # the extra connection must stay queued, not relayed
        held = len(upstream)
        r, w = await asyncio.open_connection("127.0.0.1", hc.sockets[0].getsockname()[1])
        w.write(b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n")
        await w.drain()
        try:
            reply = await asyncio.wait_for(r.read(), timeout=5)
        except asyncio.TimeoutError:
            reply = b""
        w.close()
        return held, len(clients), reply
    finally:
        for _, cw in clients:
            cw.close()
        for uw in upstream:
            uw.close()
        for srv in (fwd, hc, up):
            srv.close()


def test_healthz_answers_while_every_forward_slot_is_held(tmp_path):
    """Idle relayed connections (kept up to IDLE_TIMEOUT_S) cannot starve /healthz."""
    gw_mod = load_gateway()
    check = tmp_path / "check"
    check.write_text("#!/bin/sh\necho 'healthcheck: ok: event-router stack-gateway'\n")
    check.chmod(0o755)
    held, opened, reply = asyncio.run(idle_relay_then_healthz(gw_mod, check, 4, 2))
    assert (held, opened) == (4, 5), "the forward slots were not all held (the 5th must queue)"
    assert reply.startswith(b"HTTP/1.1 200 OK\r\n"), reply
    assert reply.endswith(b"\r\n\r\nhealthcheck: ok: event-router stack-gateway\n"), reply
    # Control: with no health slot at all, the same request gets no answer, so the
    # test would see a starved listener.
    held, _, reply = asyncio.run(idle_relay_then_healthz(gw_mod, check, 4, 0))
    assert held == 4 and reply == b"", reply


# --- stack-gateway: the real process --------------------------------------------------


def write_service(root: Path, name: str, run: str | None, check: str | None = None) -> Path:
    """One service directory as the image ships it: run, and data/check."""
    d = root / name
    (d / "data").mkdir(parents=True)
    if run is not None:
        (d / "run").write_text(f"#!/bin/sh\n{run}\n")
        (d / "run").chmod(0o755)
    if check is not None:
        (d / "data" / "check").write_text(f"#!/bin/sh\n{check}\n")
        (d / "data" / "check").chmod(0o755)
    return d


class Gateway:
    """A running stack-gateway process on loopback ports."""

    def __init__(self, proc: subprocess.Popen, relay: int, health: int, log: Path):
        self.proc, self.relay, self.health, self.log = proc, relay, health, log

    def stderr(self) -> str:
        return self.log.read_text()


@pytest.fixture
def start_gateway(tmp_path):
    """start(service, services_dir, target_port, check=..., **env) -> Gateway; every
    gateway is stopped with SIGTERM afterwards and must exit 0."""
    procs: list[subprocess.Popen] = []

    def start(service: str | None, services: Path, target: int = 1, check: Path | str = "/bin/true",
              wait: bool = True, **extra: str) -> Gateway:
        relay, health = free_port(), free_port()
        env = {"PATH": os.environ["PATH"], "BP_GATEWAY_FORWARD": f"{relay}:{target}",
               "BP_GATEWAY_HEALTH": str(health), "BP_GATEWAY_LISTEN": "127.0.0.1",
               "BP_GATEWAY_ALLOW": "front.invalid", "BP_GATEWAY_CHECK": str(check),
               "BP_SERVICES_DIR": str(services), **extra}
        if service is not None:
            env["BP_SERVICE"] = service
        log = tmp_path / f"gateway-{len(procs)}.log"
        with log.open("w") as err:
            proc = subprocess.Popen([sys.executable, "-I", str(GATEWAY)], env=env, stderr=err,
                                    stdout=subprocess.DEVNULL, text=True)
        procs.append(proc)
        gw = Gateway(proc, relay, health, log)
        if not wait:
            return gw
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                socket.create_connection(("127.0.0.1", health), timeout=1).close()
                return gw
            except OSError:
                if proc.poll() is not None:
                    pytest.fail(f"the gateway exited {proc.returncode}: {log.read_text()}")
                time.sleep(0.1)
        proc.kill()
        pytest.fail("the gateway did not start")

    yield start
    for proc in procs:
        if proc.poll() is None:
            proc.terminate()
            assert proc.wait(timeout=20) == 0, "the gateway did not stop cleanly on SIGTERM"


def get(port: int, path: str, method: str = "GET") -> tuple[int, str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path)
        resp = conn.getresponse()
        return resp.status, resp.read().decode()
    finally:
        conn.close()


def services_report(gw: Gateway) -> tuple[int, dict]:
    status, body = get(gw.health, "/healthz/services")
    return status, json.loads(body)


def wait_until(predicate, timeout_s: float = 20, interval_s: float = 0.05):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval_s)
    pytest.fail(f"condition not met within {timeout_s}s")


@pytest.mark.parametrize("service, layout, needle", [
    (None, "ok", "BP_SERVICE is not set"),
    ("", "ok", "BP_SERVICE is not set"),
    ("Bad_Name", "ok", "BP_SERVICE is not a service name: 'Bad_Name'"),
    ("../event-router", "ok", "BP_SERVICE is not a service name: '../event-router'"),
    ("other", "ok", "this image ships no service other (no executable {dir}/other/run)"),
    ("svc", "no-run", "this image ships no service svc (no executable {dir}/svc/run)"),
    ("svc", "not-executable", "this image ships no service svc (no executable {dir}/svc/run)"),
])
def test_gateway_refuses_a_service_the_image_does_not_ship(start_gateway, tmp_path, service,
                                                           layout, needle):
    """Call 1: the gateway refuses a name with no /opt/bp/services/<name>/run (exit 2),
    before it listens or starts anything."""
    services = tmp_path / "services"
    marker = tmp_path / "ran"
    write_service(services, "svc", None if layout == "no-run" else f"touch {marker}; exec sleep 60")
    if layout == "not-executable":
        (services / "svc" / "run").chmod(0o644)
    gw = start_gateway(service, services, wait=False)
    assert gw.proc.wait(timeout=15) == 2
    assert f"stack-gateway: {needle.format(dir=services)}" in gw.stderr(), gw.stderr()
    assert not marker.exists()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", gw.health), timeout=1).close()


def test_gateway_runs_its_service_as_its_one_child(start_gateway, tmp_path, router):
    """Call 1: the gateway starts that service's run as its only child, as its own uid,
    and relays to it; the child sees BP_SERVICE."""
    port, _ = router
    services = tmp_path / "services"
    facts = tmp_path / "facts"
    write_service(services, "svc", f'echo "$$ $PPID $(id -u) $BP_SERVICE" >> {facts}; exec sleep 600')
    gw = start_gateway("svc", services, target=port)
    rows = wait_until(lambda: facts.exists() and facts.read_text().splitlines())
    time.sleep(0.5)
    rows = facts.read_text().splitlines()
    assert len(rows) == 1, rows
    pid, ppid, uid, name = rows[0].split()
    assert int(ppid) == gw.proc.pid and int(uid) == os.getuid() and name == "svc", rows
    status, body = get(gw.relay, "/health")
    assert status == 200 and json.loads(body)["status"] == "ok"
    assert "started svc" in gw.stderr(), gw.stderr()


def test_gateway_restarts_its_child_and_reports_it(start_gateway, tmp_path):
    """Call 3 (Task 2.11's in-container knowledge): a child that keeps exiting is restarted
    after 1 s, then 2 s, ...; while it is down, /healthz/services answers 503 with one red
    entry that carries the restart count and the last exit, and the gateway itself stays
    up and answering."""
    services = tmp_path / "services"
    starts = tmp_path / "starts"
    write_service(services, "svc", f"python3 -c 'import time; print(time.monotonic())' >> {starts}; exit 3",
                  check="echo 'svc: ok'")
    gw = start_gateway("svc", services)

    def down_after(n: int):
        status, report = services_report(gw)
        entry = report["services"][0]
        return (status, report) if entry["restarts"] >= n and entry["state"] == "red" else None

    status, report = wait_until(lambda: down_after(2), timeout_s=30)
    assert status == 503
    assert report["schema"] == "bp-service-health/1"
    assert len(report["services"]) == 1
    entry = report["services"][0]
    assert set(entry) == {"name", "state", "reason", "restarts", "last_exit"}
    assert (entry["name"], entry["last_exit"]) == ("svc", "exited with code 3")
    assert re.fullmatch(r"svc: not running: exited with code 3; restarted \d+ times?; next start "
                        r"in \d+ s", entry["reason"]), entry
    times = [float(t) for t in starts.read_text().split()]
    assert len(times) >= 3, times
    gaps = [b - a for a, b in zip(times, times[1:])]
    # 1 s before the first restart, 2 s before the second (small scheduling slack).
    assert gaps[0] >= 0.9 and gaps[1] >= 1.9, gaps
    assert gaps[1] > gaps[0] + 0.5, gaps
    assert gw.proc.poll() is None, "the gateway exited with its child"
    assert re.search(r"svc exited with code 3; restart 1 in 1 s", gw.stderr()), gw.stderr()


def test_gateway_reports_the_last_exit_after_a_restart_that_holds(start_gateway, tmp_path):
    """The first run is killed by a signal, the second stays up: the entry is the service's
    own check again, green, and still says how often and why it was restarted."""
    services = tmp_path / "services"
    runs = tmp_path / "runs"
    write_service(services, "svc", f'echo run >> {runs}; [ "$(wc -l < {runs})" -gt 1 ] || '
                                   f'kill -9 $$; exec sleep 600', check="echo 'svc: ok: fine'")
    gw = start_gateway("svc", services)

    def green():
        status, report = services_report(gw)
        entry = report["services"][0]
        return (status, report) if entry["state"] == "green" and entry["restarts"] else None

    status, report = wait_until(green, timeout_s=20)
    assert status == 200
    assert report["services"] == [{"name": "svc", "state": "green", "reason": "svc: ok: fine",
                                   "restarts": 1, "last_exit": "killed by signal 9 (SIGKILL)"}]
    assert runs.read_text().split() == ["run", "run"]


def test_gateway_forwards_sigterm_to_the_child_then_exits(start_gateway, tmp_path):
    """Call 3: SIGTERM goes to the child, and then the gateway exits 0."""
    services = tmp_path / "services"
    seen = tmp_path / "seen"
    write_service(services, "svc", f"trap 'echo TERM > {seen}; exit 0' TERM; "
                                   f"echo up > {seen}; while :; do sleep 0.1; done")
    gw = start_gateway("svc", services)
    wait_until(lambda: seen.exists() and seen.read_text() == "up\n")
    gw.proc.send_signal(signal.SIGTERM)
    assert gw.proc.wait(timeout=15) == 0
    assert seen.read_text() == "TERM\n"
    assert "restart" not in gw.stderr().split("stopping")[-1], gw.stderr()


def test_gateway_kills_a_child_that_ignores_sigterm(start_gateway, tmp_path):
    """A child that ignores SIGTERM is killed after BP_GATEWAY_STOP_GRACE seconds (default
    8 s, inside Docker's 10 s stop timeout); the gateway still exits 0."""
    services = tmp_path / "services"
    pidfile = tmp_path / "pid"
    write_service(services, "svc", f"trap '' TERM; echo $$ > {pidfile}; while :; do sleep 0.1; done")
    gw = start_gateway("svc", services, BP_GATEWAY_STOP_GRACE="1")
    pid = int(wait_until(lambda: pidfile.exists() and pidfile.read_text().strip()))
    began = time.monotonic()
    gw.proc.send_signal(signal.SIGTERM)
    assert gw.proc.wait(timeout=15) == 0
    assert 0.9 <= time.monotonic() - began < 8
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert load_gateway().DEFAULT_STOP_GRACE_S == 8


def test_gateway_exits_for_its_own_failure_before_starting_the_child(start_gateway, tmp_path):
    """Call 3: the gateway exits only for its own failures (here: its health port is taken),
    and then Docker restarts the container; the child is never started."""
    services = tmp_path / "services"
    marker = tmp_path / "ran"
    write_service(services, "svc", f"touch {marker}; exec sleep 60")
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        relay = free_port()
        env = {"PATH": os.environ["PATH"], "BP_GATEWAY_FORWARD": f"{relay}:1",
               "BP_GATEWAY_HEALTH": str(busy.getsockname()[1]), "BP_GATEWAY_LISTEN": "127.0.0.1",
               "BP_SERVICE": "svc", "BP_SERVICES_DIR": str(services)}
        proc = subprocess.run([sys.executable, "-I", str(GATEWAY)], env=env, capture_output=True,
                              text=True, timeout=15)
    assert proc.returncode == 1, proc.stderr
    assert "stack-gateway: cannot listen on 127.0.0.1:" in proc.stderr, proc.stderr
    assert not marker.exists()


@pytest.mark.parametrize("target", ["relay", "health"])
def test_gateway_refuses_to_relay_to_its_own_listener(tmp_path, target):
    """Step A review: BP_GATEWAY_FORWARD=8180:8099 would relay to the gateway's own health
    listener (or 8180:8180 to itself), and front's route would reach no service. The
    gateway refuses it at start (exit 2), before it listens or starts the child."""
    services = tmp_path / "services"
    marker = tmp_path / "ran"
    write_service(services, "svc", f"touch {marker}; exec sleep 60")
    relay, health = free_port(), free_port()
    forward = f"{relay}:{relay if target == 'relay' else health}"
    env = {"PATH": os.environ["PATH"], "BP_SERVICE": "svc", "BP_SERVICES_DIR": str(services),
           "BP_GATEWAY_LISTEN": "127.0.0.1", "BP_GATEWAY_HEALTH": str(health),
           "BP_GATEWAY_FORWARD": forward}
    proc = subprocess.run([sys.executable, "-I", str(GATEWAY)], env=env, capture_output=True,
                          text=True, timeout=15)
    assert proc.returncode == 2, proc.stderr
    which = "relay" if target == "relay" else "health"
    assert (f"stack-gateway: BP_GATEWAY_FORWARD {forward} targets the gateway's own {which} "
            f"listener") in proc.stderr, proc.stderr
    assert not marker.exists()


@pytest.mark.parametrize("value", [None, "", "8180", "8180:8085:1", "8180:x", "0:8085"])
def test_gateway_needs_one_forward_pair(tmp_path, value):
    """Call 3: BP_GATEWAY_FORWARD stays a single LISTEN:TARGET pair, and compose always sets
    it (no default that would quietly point at another service's port)."""
    services = tmp_path / "services"
    write_service(services, "svc", "exec sleep 60")
    env = {"PATH": os.environ["PATH"], "BP_SERVICE": "svc", "BP_SERVICES_DIR": str(services),
           "BP_GATEWAY_LISTEN": "127.0.0.1", "BP_GATEWAY_HEALTH": str(free_port())}
    if value is not None:
        env["BP_GATEWAY_FORWARD"] = value
    proc = subprocess.run([sys.executable, "-I", str(GATEWAY)], env=env, capture_output=True,
                          text=True, timeout=15)
    assert proc.returncode != 0
    assert "BP_GATEWAY_FORWARD" in proc.stderr, proc.stderr


@pytest.fixture
def relay_gateway(start_gateway, router, tmp_path):
    """A gateway relaying to the fake router, with a fake child and a switchable check."""
    port, _ = router
    services = tmp_path / "services"
    write_service(services, "svc", "exec sleep 600", check="echo 'svc: ok: fine'")
    (services / "svc" / "data" / "probe").write_text(ROUTER_PROBE.read_text())
    check = tmp_path / "check"
    check.write_text("#!/bin/sh\n[ -f \"$0.fail\" ] && { echo 'healthcheck: svc: down'; exit 1; }\n"
                     "echo 'healthcheck: ok: svc stack-gateway'\n")
    check.chmod(0o755)
    return start_gateway("svc", services, target=port, check=check), check


def test_gateway_relays_to_the_service(relay_gateway):
    gw, _ = relay_gateway
    status, body = get(gw.relay, "/health")
    assert status == 200 and json.loads(body)["status"] == "ok"


def test_gateway_healthz_reports_the_check(relay_gateway):
    gw, check = relay_gateway
    assert get(gw.health, "/healthz") == (200, "healthcheck: ok: svc stack-gateway\n")
    Path(f"{check}.fail").write_text("")
    assert get(gw.health, "/healthz") == (503, "healthcheck: svc: down\n")
    assert get(gw.health, "/") == (404, "not found\n")
    assert get(gw.health, "/healthz", "POST")[0] == 405
    assert get(gw.health, "/healthz", "HEAD") == (503, "")


# --- GET /healthz/services: one entry, named BP_SERVICE (call 3) ------------------------


def one_entry_gateway(start_gateway, tmp_path, check: str | None) -> Gateway:
    services = tmp_path / "services"
    write_service(services, "svc", "exec sleep 600", check=check)
    gw = start_gateway("svc", services)
    # The child is started right after the listeners; wait until it is running.
    wait_until(lambda: "started svc" in gw.stderr())
    return gw


@pytest.mark.parametrize("check, status, state, reason", [
    ("echo 'svc: ok: fine'", 200, "green", "svc: ok: fine"),
    ("echo 'svc: degraded'; exit 2", 503, "amber", "svc: degraded"),
    ("echo 'svc: down'; echo 'second line'; exit 1", 503, "red", "svc: down"),
    ("exit 7", 503, "red", "svc: check failed with exit code 7"),
    ("exit 0", 200, "green", "svc: ok"),
])
def test_healthz_services_answers_the_one_service(start_gateway, tmp_path, check, status, state,
                                                  reason):
    gw = one_entry_gateway(start_gateway, tmp_path, check)
    got_status, report = services_report(gw)
    assert got_status == status, report
    assert report == {"schema": "bp-service-health/1", "services": [
        {"name": "svc", "state": state, "reason": reason, "restarts": 0, "last_exit": None}]}


def test_healthz_services_red_without_a_check(start_gateway, tmp_path):
    gw = one_entry_gateway(start_gateway, tmp_path, None)
    status, report = services_report(gw)
    assert status == 503
    check = tmp_path / "services" / "svc" / "data" / "check"
    assert report["services"][0]["reason"] == f"svc: no executable health check at {check}"


def test_healthz_services_caps_the_check_and_kills_its_group(start_gateway, tmp_path):
    """A check that hangs is red after 4 s, and it and the child it started are gone."""
    pids = tmp_path / "pids"
    gw = one_entry_gateway(start_gateway, tmp_path,
                           f"echo $$ >> {pids}; sleep 30 & echo $! >> {pids}; wait")
    began = time.monotonic()
    status, report = services_report(gw)
    elapsed = time.monotonic() - began
    assert status == 503
    assert report["services"][0]["reason"] == "svc: check timed out after 4s"
    assert 4 <= elapsed < 7, elapsed
    started = [int(p) for p in pids.read_text().split()]
    assert len(started) == 2

    def alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    deadline = time.monotonic() + 5
    while any(alive(p) for p in started) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not [p for p in started if alive(p)], "a timed-out check was left running"


def test_healthz_services_head_methods_and_shared_runs(start_gateway, tmp_path):
    runs = tmp_path / "runs"
    gw = one_entry_gateway(start_gateway, tmp_path, f"echo run >> {runs}; sleep 1; "
                                                    "echo 'svc: ok: fine'")
    results: list[tuple[int, str]] = []
    threads = [threading.Thread(target=lambda: results.append(get(gw.health, "/healthz/services")))
               for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
    assert [s for s, _ in results] == [200, 200, 200], results
    # Concurrent requests share one run of the check.
    assert runs.read_text().split() == ["run"]
    assert get(gw.health, "/healthz/services", "HEAD") == (200, "")
    assert get(gw.health, "/healthz/services", "POST")[0] == 405
    assert get(gw.health, "/healthz/services?x=1")[0] == 200
    assert get(gw.health, "/healthz/servicesx")[0] == 404


# --- the gateway self-check (call 3) ---------------------------------------------------


def self_env(gw: Gateway, services: Path, **extra: str) -> dict[str, str]:
    return {"BP_GATEWAY_FORWARD": f"{gw.relay}:1", "BP_GATEWAY_HEALTH": str(gw.health),
            "BP_SERVICE": "svc", "BP_SERVICES_DIR": str(services), **extra}


def test_self_check_green_only_with_this_service_s_answer(relay_gateway, router, tmp_path):
    """Step A review: the relay must reach THIS service. GET <path> from the service's own
    data/probe must come back with one of its statuses and a body that holds its marker; any
    other answer (the gateway's own 404, a 503, another service's /health) is red."""
    gw, _ = relay_gateway
    _, b = router
    services = tmp_path / "services"
    proc = run_check(SELF_CHECK, self_env(gw, services))
    assert (proc.returncode, proc.stdout) == (
        0, f"stack-gateway: ok: relay :{gw.relay} reaches svc (GET /health: HTTP 200, "
           f"taxonomy_loaded); health listener :{gw.health} answers\n")
    for behaviour, want in (({"health_status": 503}, "HTTP 503, expected 200"),
                            ({"health_status": 404}, "HTTP 404, expected 200"),
                            ({"plain": True}, "does not hold taxonomy_loaded")):
        b.clear()
        b.update(behaviour)
        proc = run_check(SELF_CHECK, self_env(gw, services))
        assert proc.returncode == 1, (behaviour, proc.stdout)
        assert proc.stdout.startswith(f"stack-gateway: the relay :{gw.relay} does not reach svc: "
                                      f"GET /health answered "), proc.stdout
        assert want in proc.stdout, (behaviour, proc.stdout)


def test_self_check_red_when_the_relay_reaches_the_gateway_s_own_listener(relay_gateway,
                                                                          start_gateway, tmp_path):
    """The reviewed case: a relay whose target is a gateway's health listener answers 404
    "not found"; that is red, though the service's own check (on its loopback port) passes."""
    gw, _ = relay_gateway
    services = tmp_path / "services"
    other = start_gateway("svc", services, target=gw.health)
    proc = run_check(SELF_CHECK, {**self_env(gw, services), "BP_GATEWAY_FORWARD": f"{other.relay}:1",
                                  "BP_GATEWAY_HEALTH": str(other.health)})
    assert proc.returncode == 1, proc.stdout
    assert "GET /health answered HTTP 404, expected 200" in proc.stdout, proc.stdout


@pytest.mark.parametrize("probe, needle", [
    (None, "no relay probe at {path}"),
    ("status 200\ncontains x\n", "{path}: no path line"),
    ("path /health\ncontains x\n", "{path}: no status line"),
    ("path /health\nstatus 200\n", "{path}: no contains line"),
    ("path health\nstatus 200\ncontains x\n", "{path}: line 1: the path must start with /"),
    ("path /health\nstatus 20x\ncontains x\n", "{path}: line 2: statuses are 3-digit codes"),
    ("path /health\nstatus 200\ncontains x\nbogus 1\n", "{path}: line 4: unknown key bogus"),
    ("path /health\npath /other\nstatus 200\ncontains x\n", "{path}: line 2: path given twice"),
])
def test_self_check_needs_a_well_formed_probe_declaration(relay_gateway, tmp_path, probe, needle):
    gw, _ = relay_gateway
    services = tmp_path / "services"
    path = services / "svc" / "data" / "probe"
    if probe is None:
        path.unlink()
    else:
        path.write_text(probe)
    proc = run_check(SELF_CHECK, self_env(gw, services))
    assert proc.returncode == 1, proc.stdout
    assert proc.stdout == f"stack-gateway: {needle.format(path=path)}\n", proc.stdout


def load_self_check():
    loader = importlib.machinery.SourceFileLoader("stack_gateway_check", str(SELF_CHECK))
    spec = importlib.util.spec_from_loader("stack_gateway_check", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_every_service_declares_a_relay_probe_only_it_answers():
    """The rule step B follows: each service directory has data/probe, it parses, it asks a
    path with success statuses only, and its marker is not a word every /health has."""
    mod = load_self_check()
    for name in services_table():
        probe = mod.read_probe(SERVICES_DIR / name / "data" / "probe")
        assert probe.path.startswith("/"), (name, probe)
        assert probe.statuses and all(200 <= s < 300 for s in probe.statuses), (name, probe)
        assert probe.contains and probe.contains.lower() not in {"ok", "status", "health"}, \
            (name, probe)
    assert mod.read_probe(ROUTER_PROBE) == mod.Probe("/health", (200,), "taxonomy_loaded")


def test_self_check_red_when_the_relay_or_the_listener_fails(relay_gateway, start_gateway,
                                                             tmp_path):
    gw, _ = relay_gateway
    # Nothing listens on the relay port.
    proc = run_check(SELF_CHECK, {**self_env(gw, tmp_path / "services"),
                                  "BP_GATEWAY_FORWARD": f"{free_port()}:1"})
    assert proc.returncode == 1 and "stack-gateway: the relay on 127.0.0.1:" in proc.stdout
    # The relay is up but its service is not: the gateway closes without an answer.
    services = tmp_path / "other"
    write_service(services, "svc", "exec sleep 600")
    dead = start_gateway("svc", services, target=free_port())
    proc = run_check(SELF_CHECK, {**self_env(gw, tmp_path / "services"),
                                  "BP_GATEWAY_FORWARD": f"{dead.relay}:1",
                                  "BP_GATEWAY_HEALTH": str(dead.health)})
    assert proc.returncode == 1
    assert proc.stdout.startswith(f"stack-gateway: the relay on 127.0.0.1:{dead.relay} gave no "
                                  f"HTTP answer to GET /health"), proc.stdout
    # The health listener is not the gateway's (it does not answer its own 404).
    proc = run_check(SELF_CHECK, {**self_env(gw, tmp_path / "services"),
                                  "BP_GATEWAY_HEALTH": str(gw.relay)})
    assert proc.returncode == 1 and "expected its own 404" in proc.stdout, proc.stdout
    for bad in ({"BP_GATEWAY_FORWARD": "x", "BP_SERVICE": "svc"},
                {"BP_GATEWAY_FORWARD": f"{gw.relay}:1", "BP_SERVICE": "Bad_Name"}):
        proc = run_check(SELF_CHECK, bad)
        assert proc.returncode == 1 and "malformed" in proc.stdout, (bad, proc.stdout)


# --- /opt/bp/bin/healthcheck: BP_SERVICE's check, then the self-check (call 1) ------------


def run_healthcheck(tmp_path, env: dict[str, str], svc_check: str | None = "echo 'svc: ok'",
                    self_check: str = "echo 'stack-gateway: ok: fine'") -> subprocess.CompletedProcess:
    services = tmp_path / "hc-services"
    if not services.exists():
        write_service(services, "svc", "exec sleep 60", check=svc_check)
    gate = tmp_path / "hc-self-check"
    gate.write_text(f"#!/bin/sh\n{self_check}\n")
    gate.chmod(0o755)
    full = {"PATH": os.environ["PATH"], "BP_SERVICES_DIR": str(services),
            "BP_GATEWAY_SELF_CHECK": str(gate), "BP_CHECK_TIMEOUT": "2",
            "BP_PYTHON": sys.executable, "BP_RUN_BOUNDED": str(RUN_BOUNDED),
            "TMPDIR": str(tmp_path), **env}
    return subprocess.run(["/bin/sh", str(HEALTHCHECK)], capture_output=True, text=True,
                          timeout=30, env=full)


def test_healthcheck_runs_the_service_check_then_the_self_check(tmp_path):
    proc = run_healthcheck(tmp_path, {"BP_SERVICE": "svc"})
    assert (proc.returncode, proc.stdout) == (0, "healthcheck: ok: svc stack-gateway\n"), proc.stderr


@pytest.mark.parametrize("env, svc_check, self_check, want", [
    ({}, "echo ok", "echo ok", "healthcheck: BP_SERVICE is not set\n"),
    ({"BP_SERVICE": "Bad_Name"}, "echo ok", "echo ok",
     "healthcheck: BP_SERVICE is not a service name: Bad_Name\n"),
    ({"BP_SERVICE": "other"}, "echo ok", "echo ok",
     "healthcheck: other: no executable health check at {services}/other/data/check\n"),
    ({"BP_SERVICE": "svc"}, None, "echo ok",
     "healthcheck: svc: no executable health check at {services}/svc/data/check\n"),
    ({"BP_SERVICE": "svc"}, "echo 'svc: database refused the login'; exit 1", "echo ok",
     "healthcheck: svc: svc: database refused the login\n"),
    ({"BP_SERVICE": "svc"}, "echo 'ollama unreachable'; exit 2", "echo ok",
     "healthcheck: svc: degraded: ollama unreachable\n"),
    ({"BP_SERVICE": "svc"}, "sleep 30", "echo ok", "healthcheck: svc: check timed out after 2s\n"),
    ({"BP_SERVICE": "svc"}, "echo ok", "echo 'stack-gateway: the relay failed'; exit 1",
     "healthcheck: stack-gateway: stack-gateway: the relay failed\n"),
    ({"BP_SERVICE": "svc"}, "echo ok", "sleep 30",
     "healthcheck: stack-gateway: check timed out after 2s\n"),
    ({"BP_SERVICE": "svc", "BP_CHECK_TIMEOUT": "0"}, "echo ok", "echo ok",
     "healthcheck: BP_CHECK_TIMEOUT must be a positive whole number of seconds\n"),
    ({"BP_SERVICE": "svc", "BP_PYTHON": "/nonexistent/python3"}, "echo ok", "echo ok",
     "healthcheck: cannot run checks under a time limit: /nonexistent/python3 is missing\n"),
])
def test_healthcheck_fails_closed(tmp_path, env, svc_check, self_check, want):
    proc = run_healthcheck(tmp_path, env, svc_check, self_check)
    services = tmp_path / "hc-services"
    assert (proc.returncode, proc.stdout) == (1, want.format(services=services)), proc.stderr


def test_healthcheck_defaults_are_the_image_paths():
    text = HEALTHCHECK.read_text()
    assert "PYTHON=${BP_PYTHON:-/usr/bin/python3}" in text
    assert "BOUNDED=${BP_RUN_BOUNDED:-/opt/bp/libexec/run-bounded}" in text
    assert "timeout " not in text.split("set -u", 1)[1], "a check still runs under timeout(1)"
    assert "SERVICES=${BP_SERVICES_DIR:-/opt/bp/services}" in text
    assert "SELF_CHECK=${BP_GATEWAY_SELF_CHECK:-/opt/bp/libexec/stack-gateway-check}" in text
    assert "TIMEOUT=${BP_CHECK_TIMEOUT:-4}" in text
    gw = load_gateway()
    assert (gw.DEFAULT_SERVICES_DIR, gw.DEFAULT_CHECK) == ("/opt/bp/services", "/opt/bp/bin/healthcheck")


# --- every check tree is ended (step A review, finding 2) --------------------------------


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def pids_in(path: Path) -> list[int]:
    return [int(p) for p in path.read_text().split()] if path.exists() else []


def ends(pids: list[int], within_s: float = 5) -> list[int]:
    """The pids still alive after waiting up to ``within_s``."""
    deadline = time.monotonic() + within_s
    while time.monotonic() < deadline and any(alive(p) for p in pids):
        time.sleep(0.05)
    return [p for p in pids if alive(p)]


def kill_all(pids: list[int]) -> None:
    for p in pids:
        try:
            os.kill(p, signal.SIGKILL)
        except ProcessLookupError:
            pass


def stubborn(pids: Path) -> str:
    """sh that records its pid and a descendant's, both ignoring SIGTERM, and never ends."""
    return (f"trap '' TERM; sh -c 'trap \"\" TERM; echo $$ >> {pids}; "
            f"while :; do sleep 0.1; done' </dev/null >/dev/null 2>&1 & echo $$ >> {pids}; "
            f"while :; do sleep 0.1; done")


def test_healthz_ends_the_whole_check_tree_at_its_time_limit(start_gateway, tmp_path):
    """A /healthz check and a descendant that both ignore SIGTERM: at the limit the gateway
    sends the check's process group SIGTERM, then SIGKILL, and answers only when the group
    is gone; nothing it started is left. Requests while it runs share that one run."""
    services = tmp_path / "services"
    write_service(services, "svc", "exec sleep 600", check="echo 'svc: ok'")
    pids, runs = tmp_path / "pids", tmp_path / "runs"
    check = tmp_path / "check"
    check.write_text(f"#!/bin/sh\necho run >> {runs}\n{stubborn(pids)}\n")
    check.chmod(0o755)
    gw = start_gateway("svc", services, check=check, BP_GATEWAY_CHECK_TIMEOUT="1")
    try:
        results: list[tuple[int, str]] = []
        threads = [threading.Thread(target=lambda: results.append(get(gw.health, "/healthz")))
                   for _ in range(3)]
        began = time.monotonic()
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=20)
        assert results == [(503, "healthcheck: timed out after 1s\n")] * 3, results
        assert time.monotonic() - began < 6
        assert runs.read_text().split() == ["run"], "concurrent requests started more checks"
        started = pids_in(pids)
        assert len(started) == 2, started
        assert ends(started, within_s=1) == [], "a timed-out check tree was left running"
        # Again: each run is ended before the next, so nothing piles up.
        assert get(gw.health, "/healthz")[0] == 503
        assert len(pids_in(pids)) == 4 and ends(pids_in(pids), within_s=1) == []
    finally:
        kill_all(pids_in(pids))


def test_healthz_ends_what_a_finished_check_left_behind(start_gateway, tmp_path):
    """A check that passes but leaves a process in its group (stdout closed, so nothing waits
    for it): the group is ended when the check exits."""
    services = tmp_path / "services"
    write_service(services, "svc", "exec sleep 600", check="echo 'svc: ok'")
    pids = tmp_path / "pids"
    check = tmp_path / "check"
    check.write_text(f"#!/bin/sh\nsh -c 'trap \"\" TERM; echo $$ >> {pids}; sleep 600' "
                     f"</dev/null >/dev/null 2>&1 &\nsleep 0.3\necho 'healthcheck: ok: svc'\n")
    check.chmod(0o755)
    gw = start_gateway("svc", services, check=check)
    try:
        assert get(gw.health, "/healthz") == (200, "healthcheck: ok: svc\n")
        assert len(pids_in(pids)) == 1
        assert ends(pids_in(pids), within_s=3) == [], "a finished check left a process running"
    finally:
        kill_all(pids_in(pids))


def test_healthz_services_ends_the_check_tree_and_its_leftovers(start_gateway, tmp_path):
    """The service's data/check under /healthz/services: the same rules, SIGTERM then
    SIGKILL at 4 s for a tree that ignores SIGTERM, and a finished check's leftovers."""
    pids = tmp_path / "pids"
    gw = one_entry_gateway(start_gateway, tmp_path, stubborn(pids))
    try:
        status, report = services_report(gw)
        assert (status, report["services"][0]["reason"]) == (503, "svc: check timed out after 4s")
        assert len(pids_in(pids)) == 2 and ends(pids_in(pids), within_s=1) == []
    finally:
        kill_all(pids_in(pids))
    left = tmp_path / "left"
    check = tmp_path / "services" / "svc" / "data" / "check"
    check.write_text(f"#!/bin/sh\nsh -c 'trap \"\" TERM; echo $$ >> {left}; sleep 600' "
                     f"</dev/null >/dev/null 2>&1 &\nsleep 0.3\necho 'svc: ok: fine'\n")
    try:
        status, report = services_report(gw)
        assert (status, report["services"][0]["state"]) == (200, "green"), report
        assert len(pids_in(left)) == 1 and ends(pids_in(left), within_s=3) == []
    finally:
        kill_all(pids_in(left))


def test_healthcheck_ends_a_check_tree_that_ignores_sigterm(tmp_path):
    """/opt/bp/bin/healthcheck (Docker's check, and /healthz's): each check runs under
    run-bounded in a session of its own, so at BP_CHECK_TIMEOUT the check and everything it
    started are killed, whatever they do with SIGTERM."""
    pids = tmp_path / "pids"
    try:
        began = time.monotonic()
        try:
            proc = run_healthcheck(tmp_path, {"BP_SERVICE": "svc", "BP_CHECK_TIMEOUT": "1"},
                                   svc_check=stubborn(pids))
        except subprocess.TimeoutExpired:
            pytest.fail("the healthcheck never returned from a check that ignores SIGTERM")
        assert (proc.returncode, proc.stdout) == (
            1, "healthcheck: svc: check timed out after 1s\n"), proc.stderr
        assert time.monotonic() - began < 5
        assert len(pids_in(pids)) == 2 and ends(pids_in(pids), within_s=1) == []
    finally:
        kill_all(pids_in(pids))


def test_the_bounded_runner_is_init_s():
    """One implementation of "end the whole group" (Task 2.1's lib/run-bounded): the copy
    this image ships is byte for byte the init image's."""
    assert RUN_BOUNDED.read_bytes() == INIT_RUN_BOUNDED.read_bytes()
