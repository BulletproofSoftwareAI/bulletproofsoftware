"""a2a-gateway's runtime pieces in -python-services, offline on loopback (Task 2.7).

- data/check against a fake a2a-gateway: green only when the gateway answers, the
  API key gate is on (401 without a key, 403 with a wrong one), the stack's key is
  accepted and discovery, /health and the public agent card agree; red with one line
  of reason otherwise, and never the key;
- the launcher, a2a-gateway-serve, with a fake app package: the key and the audit
  token come from the secret helper into the process only (never an argv, never the
  start environment), every other gateway secret variable is cleared, the executor
  is pinned, and a refused secret stops the start;
- the s6 service files and the user bundle.
tests/container/test_a2a_gateway.py runs the same pieces in the image.
"""

from __future__ import annotations

import http.server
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
RC = ROOTFS / "etc" / "s6-overlay" / "s6-rc.d"
BUNDLE = ROOTFS / "etc" / "s6-overlay" / "user-bundles.d" / "user" / "contents.d"
CHECK = RC / "a2a-gateway" / "data" / "check"
RUN = RC / "a2a-gateway" / "run"
SERVE = ROOTFS / "opt" / "bp" / "libexec" / "a2a-gateway-serve"
KEY = "k" * 43
ROUTER_TOKEN = "r" * 43


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeGateway(http.server.BaseHTTPRequestHandler):
    """Answers like a2a-gateway 1.2.15; ``behaviour`` switches individual answers."""

    behaviour: dict = {}
    seen_keys: list = []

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
        agents = b.get("agents", [])
        if self.path == "/health":
            self.reply(b.get("health_status", 200),
                       {"status": b.get("status", "healthy"), "service": b.get("service", "a2a-gateway"),
                        "version": "1.2.15", "agent_count": b.get("agent_count", len(agents)),
                        "timestamp": "2026-11-15T00:00:00+00:00"})
        elif self.path == "/api/v1/agents":
            key = self.headers.get("X-API-Key")
            self.seen_keys.append(key)
            if b.get("gate_off"):
                self.reply(200, {"agents": agents, "count": len(agents)})
            elif key is None:
                self.reply(401, {"detail": "Missing X-API-Key header"})
            elif b.get("no_keys"):
                self.reply(500, {"detail": "No API keys configured on server"})
            elif key != b.get("key", KEY):
                self.reply(403, {"detail": "Invalid API key"})
            else:
                self.reply(200, {"agents": agents, "count": b.get("count", len(agents))})
        elif self.path == "/.well-known/agent.json":
            card = b.get("card", len(agents))
            self.reply(b.get("card_status", 200),
                       {"name": "A2A Agent Interoperability Gateway", "version": "1.2.15",
                        "authentication": {"type": "api_key", "header": "X-API-Key"},
                        "agents": [{"id": f"a{i}"} for i in range(card)]})
        else:
            self.reply(404, {"detail": "Not Found"})


@pytest.fixture
def gateway():
    FakeGateway.behaviour = {}
    FakeGateway.seen_keys = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeGateway)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv.server_address[1], FakeGateway.behaviour
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def secret_helper(tmp_path):
    """A stand-in for /opt/bp/lib/secret: answers exactly the two secrets the gateway reads."""
    def make(key: str = KEY, rc: int = 0, stderr: str = "", router_rc: int = 0) -> Path:
        p = tmp_path / f"secret-{rc}-{router_rc}"
        p.write_text("#!/bin/sh\n"
                     f"case \"$1 $2\" in\n"
                     f"  'a2a-gateway api-key') printf '%s\\n' '{key}'; "
                     f"printf '%s\\n' '{stderr}' >&2; exit {rc} ;;\n"
                     f"  'event-router token') printf '%s\\n' '{ROUTER_TOKEN}'; exit {router_rc} ;;\n"
                     "esac\nexit 9\n")
        p.chmod(0o755)
        return p
    return make


def run_check(env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(CHECK)], capture_output=True, text=True,
                          timeout=30, env={"PATH": os.environ["PATH"], **env})


def check_env(port: int, helper: Path) -> dict[str, str]:
    return {"BP_A2A_GATEWAY_URL": f"http://127.0.0.1:{port}", "BP_SECRET": str(helper)}


# --- data/check -------------------------------------------------------------------


def test_check_green_only_when_everything_works(gateway, secret_helper):
    port, _ = gateway
    proc = run_check(check_env(port, secret_helper()))
    assert proc.returncode == 0, proc.stdout
    assert proc.stdout == ("a2a-gateway: ok: version 1.2.15, API key enforced, "
                           "0 agents registered\n")
    assert KEY not in proc.stdout + proc.stderr
    # No key, a wrong key of the key's own shape, then the stack's key.
    none, wrong, good = FakeGateway.seen_keys
    assert none is None and good == KEY
    assert wrong != KEY and len(wrong) >= 43


def test_check_counts_agents_in_words(gateway, secret_helper):
    port, b = gateway
    b["agents"] = [{"agent_id": "one"}]
    proc = run_check(check_env(port, secret_helper()))
    assert (proc.returncode, proc.stdout) == (
        0, "a2a-gateway: ok: version 1.2.15, API key enforced, 1 agent registered\n")


@pytest.mark.parametrize("behaviour, needle", [
    ({"health_status": 500}, "GET /health answered 500"),
    ({"status": "starting"}, "GET /health reports status 'starting'"),
    ({"service": "event-router"}, "GET /health is not a2a-gateway's: service 'event-router'"),
    ({"gate_off": True}, "the API key gate is off: GET /api/v1/agents without a key answered 200"),
    ({"no_keys": True}, "the gateway has no API key configured (a wrong key answered 500)"),
    ({"key": "s" * 43}, "GET /api/v1/agents with the stack's key answered 403"),
    ({"count": 3}, "discovery does not agree with itself: count 3, 0 agents listed"),
    ({"agent_count": 2}, "GET /health counts 2 agents, discovery lists 0"),
    ({"card_status": 503}, "GET /.well-known/agent.json answered 503"),
    ({"card": 1}, "the agent card lists 1 agents, discovery lists 0"),
])
def test_check_red_with_a_reason(gateway, secret_helper, behaviour, needle):
    port, b = gateway
    b.update(behaviour)
    proc = run_check(check_env(port, secret_helper()))
    assert proc.returncode == 1
    assert proc.stdout == f"a2a-gateway: {needle}\n"
    assert KEY not in proc.stdout + proc.stderr


def test_check_red_when_the_key_is_refused_or_the_gateway_is_down(gateway, secret_helper):
    port, _ = gateway
    helper = secret_helper(rc=3, stderr="secret: placeholder secret refused: a2a-gateway/api-key")
    proc = run_check(check_env(port, helper))
    assert (proc.returncode, proc.stdout) == (
        1, "a2a-gateway: the API key is not usable: secret: placeholder secret refused: "
           "a2a-gateway/api-key\n")
    proc = run_check(check_env(free_port(), secret_helper()))
    assert proc.returncode == 1 and "GET /health failed: ConnectionRefusedError" in proc.stdout
    proc = run_check({"BP_A2A_GATEWAY_URL": "http://example.invalid:8100"})
    assert proc.returncode == 1 and "not http on loopback" in proc.stdout
    proc = run_check({**check_env(port, secret_helper()), "BP_CHECK_REQUEST_TIMEOUT": "soon"})
    assert proc.stdout == "a2a-gateway: BP_CHECK_REQUEST_TIMEOUT must be a number of seconds\n"


# --- the launcher -------------------------------------------------------------------

# A stand-in for the component's package: src.main.app answers one request with what the
# process can see, read the way the component reads it (os.environ, per request).
FAKE_MAIN = '''
import json, os
AUDIT_URL_AT_IMPORT = os.environ.get("A2A_AUDIT_EVENT_ROUTER_URL")

async def app(scope, receive, send):
    if scope["type"] != "http":
        return
    names = ("API_KEYS", "ELEVATED_API_KEYS", "A2A_AUDIT_EVENT_ROUTER_TOKEN",
             "A2A_INVOKER_TEMPLATE", "A2A_INVOKER_EXECUTOR", "A2A_GATEWAY_ENV_FILE",
             "A2A_REGISTRY_PATH")
    body = json.dumps({"env": {n: os.environ.get(n) for n in names},
                       "audit_url_at_import": AUDIT_URL_AT_IMPORT,
                       "argv": __import__("sys").argv}).encode()
    await send({"type": "http.response.start", "status": 200,
                "headers": [(b"content-type", b"application/json")]})
    await send({"type": "http.response.body", "body": body})
'''


@pytest.fixture
def fake_app(tmp_path) -> Path:
    root = tmp_path / "a2a-gateway"
    (root / "src").mkdir(parents=True)
    (root / "src" / "__init__.py").write_text("")
    (root / "src" / "main.py").write_text(FAKE_MAIN)
    return root


def start_serve(fake_app: Path, helper: Path, port: int, extra: dict[str, str] | None = None):
    env = {"PATH": os.environ["PATH"], "BP_SECRET": str(helper),
           "BP_A2A_GATEWAY_ROOT": str(fake_app), "BP_A2A_GATEWAY_PORT": str(port),
           "A2A_AUDIT_EVENT_ROUTER_URL": "http://127.0.0.1:8085/events",
           "A2A_REGISTRY_PATH": "/opt/bp/a2a-gateway/registry/capabilities.yaml",
           **(extra or {})}
    return subprocess.Popen([sys.executable, "-I", str(SERVE)], env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)


def wait_get(port: int, proc: subprocess.Popen) -> dict:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            pytest.fail(f"the launcher exited {proc.returncode}: {proc.stdout.read()}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1) as s:
                s.sendall(b"GET / HTTP/1.0\r\nHost: x\r\n\r\n")
                data = b""
                while chunk := s.recv(65536):
                    data += chunk
            return json.loads(data.split(b"\r\n\r\n", 1)[1])
        except OSError:
            time.sleep(0.1)
    pytest.fail("the launcher did not start listening")


def test_launcher_hands_the_secrets_to_the_app_in_process_only(fake_app, secret_helper):
    port = free_port()
    proc = start_serve(fake_app, secret_helper(), port, {
        # Values a careless start environment might carry; the launcher clears them.
        "API_KEYS": "changeme", "ELEVATED_API_KEYS": "changeme", "A2A_INVOKER_TEMPLATE": "sh -c x",
        "A2A_INVOKER_EXECUTOR": "echo", "A2A_GATEWAY_ENV_FILE": "/tmp/.env",
        "A2A_AUDIT_EVENT_ROUTER_TOKEN": "changeme"})
    try:
        seen = wait_get(port, proc)
    finally:
        proc.terminate()
        out, _ = proc.communicate(timeout=15)
    assert seen["env"] == {
        "API_KEYS": KEY, "ELEVATED_API_KEYS": None, "A2A_AUDIT_EVENT_ROUTER_TOKEN": ROUTER_TOKEN,
        "A2A_INVOKER_TEMPLATE": None, "A2A_INVOKER_EXECUTOR": "subprocess",
        "A2A_GATEWAY_ENV_FILE": None,
        "A2A_REGISTRY_PATH": "/opt/bp/a2a-gateway/registry/capabilities.yaml"}
    # The audit sink's URL is read at import, so it must be set before the app loads.
    assert seen["audit_url_at_import"] == "http://127.0.0.1:8085/events"
    assert KEY not in " ".join(seen["argv"]) and ROUTER_TOKEN not in " ".join(seen["argv"])
    assert KEY not in out and ROUTER_TOKEN not in out


@pytest.mark.parametrize("helper_args, needle", [
    ({"rc": 3, "stderr": "secret: placeholder secret refused: a2a-gateway/api-key"},
     "a2a-gateway-serve: the a2a-gateway api-key secret is not usable: secret: placeholder "
     "secret refused: a2a-gateway/api-key"),
    ({"router_rc": 4}, "a2a-gateway-serve: the event-router token secret is not usable: exit code 4"),
    ({"key": "two,keys"}, "a2a-gateway-serve: the a2a-gateway api-key secret is not one "
                          "base64url key"),
])
def test_launcher_refuses_to_start_without_usable_secrets(fake_app, secret_helper, helper_args,
                                                          needle):
    port = free_port()
    proc = start_serve(fake_app, secret_helper(**helper_args), port)
    out, _ = proc.communicate(timeout=30)
    assert proc.returncode == 1
    assert out.strip().splitlines()[-1] == needle
    assert KEY not in out and ROUTER_TOKEN not in out


def test_launcher_listens_on_loopback_8100_by_default():
    text = SERVE.read_text()
    assert 'os.environ.get("BP_A2A_GATEWAY_HOST", "127.0.0.1")' in text
    assert 'os.environ.get("BP_A2A_GATEWAY_PORT", "8100")' in text
    assert "workers=1" in text and "proxy_headers=False" in text and "server_header=False" in text


# --- the s6 service -----------------------------------------------------------------


def test_s6_service_files():
    assert (RC / "a2a-gateway" / "type").read_text() == "longrun\n"
    assert (RC / "a2a-gateway" / "dependencies.d" / "base").is_file()
    assert (BUNDLE / "a2a-gateway").is_file()
    run = RUN.read_text()
    assert run.startswith("#!/bin/sh\n")
    for line in ("A2A_REGISTRY_PATH=/opt/bp/a2a-gateway/registry/capabilities.yaml",
                 "A2A_AUDIT_EVENT_ROUTER_URL=http://127.0.0.1:8085/events",
                 "A2A_INVOKER_EXECUTOR=subprocess", "RATE_LIMIT_RPM=60",
                 "exec /opt/bp/libexec/a2a-gateway-serve"):
        assert line in run.splitlines(), line
    # No secret, and no path to one, in what s6 starts the service with.
    code = "\n".join(ln for ln in run.splitlines() if not ln.lstrip().startswith("#"))
    assert "/secrets/" not in code and "KEY" not in code
    proc = subprocess.run(["shellcheck", "-s", "sh", str(RUN)], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_scripts_are_executable_with_the_image_interpreters():
    for script, shebang in ((CHECK, "#!/usr/bin/python3 -I\n"),
                            (SERVE, "#!/opt/bp/a2a-gateway/venv/bin/python3 -I\n"),
                            (RUN, "#!/bin/sh\n")):
        assert script.read_text().startswith(shebang), script
        assert os.access(script, os.X_OK), script
