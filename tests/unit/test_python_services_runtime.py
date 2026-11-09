"""-python-services' own runtime pieces, offline on loopback (Task 1.5).

- stack-gateway: the relay, /healthz from the health command (200 / 503 with
  its reason), 404 / 405 / 400, and the peer allow-list;
- the two data/check scripts against a fake event-router: green only when the
  function works, red with one line of reason otherwise, and never the token.
The same scripts run in the image; tests/container/test_event_router.py covers
them there.
"""

from __future__ import annotations

import asyncio
import http.client
import http.server
import importlib.machinery
import importlib.util
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOTFS = Path(__file__).resolve().parents[2] / "images" / "python-services" / "rootfs"
GATEWAY = ROOTFS / "opt" / "bp" / "libexec" / "stack-gateway"
ROUTER_CHECK = ROOTFS / "etc" / "s6-overlay" / "s6-rc.d" / "event-router" / "data" / "check"
GATEWAY_CHECK = ROOTFS / "etc" / "s6-overlay" / "s6-rc.d" / "stack-gateway" / "data" / "check"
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
        if self.path == "/health":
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


# --- stack-gateway ----------------------------------------------------------------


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


@pytest.fixture
def gateway(router, tmp_path):
    port, _ = router
    relay, health = free_port(), free_port()
    check = tmp_path / "check"
    check.write_text("#!/bin/sh\n[ -f \"$0.fail\" ] && { echo 'healthcheck: event-router: down'; exit 1; }\n"
                     "echo 'healthcheck: ok: event-router stack-gateway'\n")
    check.chmod(0o755)
    env = {"PATH": os.environ["PATH"], "BP_GATEWAY_FORWARD": f"{relay}:{port}",
           "BP_GATEWAY_HEALTH": str(health), "BP_GATEWAY_LISTEN": "127.0.0.1",
           "BP_GATEWAY_ALLOW": "front.invalid", "BP_GATEWAY_CHECK": str(check)}
    proc = subprocess.Popen([sys.executable, "-I", str(GATEWAY)], env=env, stderr=subprocess.PIPE,
                            text=True)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", health), timeout=1).close()
            break
        except OSError:
            time.sleep(0.1)
    else:
        proc.kill()
        pytest.fail("the gateway did not start")
    yield relay, health, check
    proc.terminate()
    assert proc.wait(timeout=10) == 0, "the gateway did not stop cleanly on SIGTERM"


def get(port: int, path: str, method: str = "GET") -> tuple[int, str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path)
        resp = conn.getresponse()
        return resp.status, resp.read().decode()
    finally:
        conn.close()


def test_gateway_relays_to_the_router(gateway):
    relay, _, _ = gateway
    status, body = get(relay, "/health")
    assert status == 200 and json.loads(body)["status"] == "ok"


def test_gateway_healthz_reports_the_check(gateway):
    _, health, check = gateway
    assert get(health, "/healthz") == (200, "healthcheck: ok: event-router stack-gateway\n")
    Path(f"{check}.fail").write_text("")
    assert get(health, "/healthz") == (503, "healthcheck: event-router: down\n")
    assert get(health, "/") == (404, "not found\n")
    assert get(health, "/healthz", "POST")[0] == 405
    assert get(health, "/healthz", "HEAD") == (503, "")


def test_gateway_check_green_and_red(gateway, router):
    relay, health, _ = gateway
    env = {"BP_GATEWAY_FORWARD": f"{relay}:1", "BP_GATEWAY_HEALTH": str(health)}
    proc = run_check(GATEWAY_CHECK, env)
    assert (proc.returncode, proc.stdout) == (
        0, f"stack-gateway: ok: relay :{relay} reaches event-router; health listener :{health} answers\n")
    _, b = router
    b["status"] = "degraded"
    proc = run_check(GATEWAY_CHECK, env)
    assert (proc.returncode, proc.stdout) == (
        1, "stack-gateway: GET /health through the relay did not reach a healthy event-router\n")
    proc = run_check(GATEWAY_CHECK, {"BP_GATEWAY_FORWARD": f"{free_port()}:1",
                                     "BP_GATEWAY_HEALTH": str(health)})
    assert proc.returncode == 1 and "the relay on 127.0.0.1:" in proc.stdout


def test_scripts_are_executable_with_the_image_interpreters():
    for script, shebang in ((GATEWAY, "#!/usr/bin/python3 -I\n"), (ROUTER_CHECK, "#!/usr/bin/python3 -I\n"),
                            (GATEWAY_CHECK, "#!/usr/bin/python3 -I\n"),
                            (ROOTFS / "opt" / "bp" / "libexec" / "event-router-serve",
                             "#!/opt/bp/event-router/venv/bin/python3 -I\n")):
        assert script.read_text().startswith(shebang), script
        assert os.access(script, os.X_OK), script
