"""a2a-gateway's runtime pieces on the -python-services image, offline on loopback (Task 2.7).

- data/check against a fake a2a-gateway: green only when the gateway answers, the
  API key gate is on (401 without a key, 403 with a wrong one), the stack's key is
  accepted and discovery, /health and the public agent card agree; red with one line
  of reason otherwise, and never the key;
- the launcher, a2a-gateway-serve, with a fake app package: the key and the audit
  token come from the secret helper into the process only (never an argv, never the
  start environment), both from a2a-gateway's own directory (the token is init's copy
  of event-router's, plan Revision 8, call 5), every other gateway secret variable is
  cleared, the executor is pinned, and a refused secret stops the start;
- the service files in /opt/bp/services/a2a-gateway (plan Revision 8, call 1): no s6,
  and the audit sink is event-router's own container, through its gateway;
- its relay probe (data/probe, step A review 1) and the real stack-gateway's one verdict
  (review 4): green only when the relay reaches a2a-gateway's own /health;
- the one secret reader (review 4): the check and the launcher read through the real
  /opt/bp/lib/secret, so a secret under a mode, type or link the reader refuses is never
  used;
- the way in from the front door: Caddy sends only the gateway's key-checked routes to
  a2a-gateway's own container's relay (a2a-gateway:8180, the one forward pair 8180:8100
  that tests/unit/test_compose_config.py pins), with the prefix stripped and only when
  the request carries a key.
tests/container/test_a2a_gateway.py runs the same pieces in the image.
"""

from __future__ import annotations

import http.client
import http.server
import importlib.machinery
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOTFS = Path(__file__).resolve().parents[2] / "images" / "python-services" / "rootfs"
SERVICE_DIR = ROOTFS / "opt" / "bp" / "services" / "a2a-gateway"
CHECK = SERVICE_DIR / "data" / "check"
RUN = SERVICE_DIR / "run"
SERVE = ROOTFS / "opt" / "bp" / "libexec" / "a2a-gateway-serve"
CADDYFILE = (Path(__file__).resolve().parents[2] / "images" / "front" / "rootfs" / "etc" / "caddy"
             / "Caddyfile")
# The audit sink: event-router's own container, through its gateway's relay (plan Revision 8,
# call 5), whose allow-list names a2a-gateway (call 4).
AUDIT_URL = "http://event-router:8180/events"
KEY = "k" * 43
ROUTER_TOKEN = "r" * 43


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def agent(agent_id: str, capabilities: list[str], trust_level: str = "standard") -> dict:
    """One entry of GET /api/v1/agents, shaped as the component's list_agents()."""
    return {"agent_id": agent_id, "description": f"{agent_id} agent", "capabilities": capabilities,
            "allowed_tools": ["Read"], "max_tokens": 16384, "trust_level": trust_level,
            "externally_callable": True}


def card_of(entry: dict) -> dict:
    """The public card of one agent, shaped as the component's agent_card()."""
    return {"id": entry["agent_id"], "name": entry["agent_id"], "description": entry["description"],
            "capabilities": entry["capabilities"],
            "endpoint": f"/api/v1/agents/{entry['agent_id']}/invoke",
            "trust_level": entry["trust_level"], "rate_limit": {"requests_per_minute": 60}}


TWO = [agent("reviewer", ["code_review", "testing"]), agent("builder", ["refactoring"], "elevated")]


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
            # As the component builds it (src/main.py agent_card): one card per agent,
            # unless the test replaces the list.
            card = b.get("card_agents", [card_of(a) for a in agents])
            self.reply(b.get("card_status", 200),
                       {"name": "A2A Agent Interoperability Gateway", "version": "1.2.15",
                        "authentication": {"type": "api_key", "header": "X-API-Key"},
                        "agents": card})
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
    """A stand-in for /opt/bp/lib/secret: answers exactly the two secrets the gateway reads,
    both from its own directory: its key, and init's copy of event-router's token
    (shared-secrets "event-router token a2a-gateway")."""
    def make(key: str = KEY, rc: int = 0, stderr: str = "", router_rc: int = 0) -> Path:
        p = tmp_path / f"secret-{rc}-{router_rc}"
        p.write_text("#!/bin/sh\n"
                     f"case \"$1 $2\" in\n"
                     f"  'a2a-gateway api-key') printf '%s\\n' '{key}'; "
                     f"printf '%s\\n' '{stderr}' >&2; exit {rc} ;;\n"
                     f"  'a2a-gateway event-router-token') printf '%s\\n' '{ROUTER_TOKEN}'; "
                     f"exit {router_rc} ;;\n"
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
    b["agents"] = TWO[:1]
    proc = run_check(check_env(port, secret_helper()))
    assert (proc.returncode, proc.stdout) == (
        0, "a2a-gateway: ok: version 1.2.15, API key enforced, 1 agent registered\n")
    b["agents"] = TWO
    proc = run_check(check_env(port, secret_helper()))
    assert (proc.returncode, proc.stdout) == (
        0, "a2a-gateway: ok: version 1.2.15, API key enforced, 2 agents registered\n")


def swapped(field: str, value) -> list[dict]:
    """TWO's cards with ``field`` of the first card replaced: same length as discovery."""
    cards = [card_of(a) for a in TWO]
    cards[0] = {**cards[0], field: value}
    return cards


@pytest.mark.parametrize("cards, needle", [
    # Same number of agents, different identities: a length check alone passed these.
    ([card_of(TWO[0]), card_of(agent("intruder", ["refactoring"], "elevated"))],
     "the agent card and discovery list different agents"),
    (swapped("id", "reviewer2"), "the agent card and discovery list different agents"),
    (swapped("id", "builder"), "GET /.well-known/agent.json did not answer the agent card"),
    (swapped("capabilities", ["code_review"]),
     "the agent card's 'reviewer' differs from discovery in capabilities"),
    (swapped("trust_level", "elevated"),
     "the agent card's 'reviewer' differs from discovery in trust_level"),
    (swapped("endpoint", "/api/v1/agents/builder/invoke"),
     "the agent card's 'reviewer' has endpoint '/api/v1/agents/builder/invoke', not "
     "'/api/v1/agents/reviewer/invoke'"),
    (swapped("capabilities", "code_review"), "GET /.well-known/agent.json did not answer the agent card"),
    ([card_of(a) for a in TWO] + [card_of(agent("extra", ["x"]))],
     "the agent card and discovery list different agents"),
])
def test_check_red_when_the_card_and_discovery_differ_at_the_same_length(gateway, secret_helper,
                                                                          cards, needle):
    port, b = gateway
    b["agents"] = TWO
    b["card_agents"] = cards
    proc = run_check(check_env(port, secret_helper()))
    assert (proc.returncode, proc.stdout) == (1, f"a2a-gateway: {needle}\n")


def test_check_red_when_discovery_lists_an_agent_twice(gateway, secret_helper):
    port, b = gateway
    b["agents"] = [TWO[0], TWO[0]]
    proc = run_check(check_env(port, secret_helper()))
    assert (proc.returncode, proc.stdout) == (
        1, "a2a-gateway: GET /api/v1/agents with the stack's key did not return the registry\n")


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
    ({"card_agents": [card_of(TWO[0])]}, "the agent card and discovery list different agents"),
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
           "A2A_AUDIT_EVENT_ROUTER_URL": AUDIT_URL,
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
    assert seen["audit_url_at_import"] == AUDIT_URL
    assert KEY not in " ".join(seen["argv"]) and ROUTER_TOKEN not in " ".join(seen["argv"])
    assert KEY not in out and ROUTER_TOKEN not in out


@pytest.mark.parametrize("helper_args, needle", [
    ({"rc": 3, "stderr": "secret: placeholder secret refused: a2a-gateway/api-key"},
     "a2a-gateway-serve: the a2a-gateway api-key secret is not usable: secret: placeholder "
     "secret refused: a2a-gateway/api-key"),
    ({"router_rc": 4}, "a2a-gateway-serve: the a2a-gateway event-router-token secret is not "
                       "usable: exit code 4"),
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


# --- the service files --------------------------------------------------------------


def test_service_files():
    """Plan Revision 8, call 1: run, data/check and data/probe (step A's relay probe) in
    /opt/bp/services/a2a-gateway, which stack-gateway starts as its one child; no s6 file of
    the service is left."""
    assert sorted(p.relative_to(SERVICE_DIR).as_posix() for p in SERVICE_DIR.rglob("*")
                  if p.is_file()) == ["data/check", "data/probe", "run"]
    assert not (ROOTFS / "etc" / "s6-overlay").exists()
    run = RUN.read_text()
    assert run.startswith("#!/bin/sh\n")
    for line in ("A2A_REGISTRY_PATH=/opt/bp/a2a-gateway/registry/capabilities.yaml",
                 f"A2A_AUDIT_EVENT_ROUTER_URL={AUDIT_URL}",
                 "A2A_INVOKER_EXECUTOR=subprocess", "RATE_LIMIT_RPM=60",
                 "exec /opt/bp/libexec/a2a-gateway-serve"):
        assert line in run.splitlines(), line
    # No secret, and no path to one, in what the gateway starts the service with.
    code = "\n".join(ln for ln in run.splitlines() if not ln.lstrip().startswith("#"))
    assert "/secrets/" not in code and "KEY" not in code
    proc = subprocess.run(["shellcheck", "-s", "sh", str(RUN)], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_the_service_reads_only_its_own_secrets_directory():
    """Plan Revision 8, call 5: a2a-gateway's container mounts only /secrets/a2a-gateway, so
    the launcher reads both of its secrets there (the audit token as init's copy,
    event-router-token), and nothing it ships names event-router's directory or its
    loopback port, which no other container can reach."""
    serve = SERVE.read_text()
    assert 'read_secret("a2a-gateway", "api-key")' in serve
    assert 'read_secret("a2a-gateway", "event-router-token")' in serve
    assert 'read_secret("event-router"' not in serve
    for script in (RUN, SERVE, CHECK):
        text = script.read_text()
        assert "/secrets/event-router" not in text, script
        assert "8085" not in text, script


def test_scripts_are_executable_with_the_image_interpreters():
    for script, shebang in ((CHECK, "#!/usr/bin/python3 -I\n"),
                            (SERVE, "#!/opt/bp/a2a-gateway/venv/bin/python3 -I\n"),
                            (RUN, "#!/bin/sh\n")):
        assert script.read_text().startswith(shebang), script
        assert os.access(script, os.X_OK), script


# --- the relay probe and the one verdict (plan Revision 8, step A reviews 1 and 4) -------

PROBE = SERVICE_DIR / "data" / "probe"
GATEWAY = ROOTFS / "opt" / "bp" / "libexec" / "stack-gateway"
ROUTER_PROBE = ROOTFS / "opt" / "bp" / "services" / "event-router" / "data" / "probe"
# event-router 1.1.3's /health, as its data/check reads it: what a relay pointed at the
# wrong container's port would bring back.
ROUTER_HEALTH = {"status": "ok", "version": "1.1.3", "taxonomy_loaded": True,
                 "routes_loaded": True, "dlq_pending": 0}


def load_gateway():
    loader = importlib.machinery.SourceFileLoader("stack_gateway_a2a", str(GATEWAY))
    spec = importlib.util.spec_from_loader("stack_gateway_a2a", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_relay_probe_asks_a2a_gateway_s_own_health():
    """The gateway's verdict sends GET /health through the relay and is green only on 200
    with agent_count in the body: a key of a2a-gateway's key-free /health (the one its
    data/check reads), not of event-router's /health nor a word every /health holds."""
    mod = load_gateway()
    probe = mod.read_probe(PROBE)
    assert probe == mod.Probe("/health", (200,), "agent_count")
    assert probe.contains != mod.read_probe(ROUTER_PROBE).contains
    assert probe.contains not in json.dumps(ROUTER_HEALTH)
    assert 'health.get("agent_count")' in CHECK.read_text()


class FakeRouter(http.server.BaseHTTPRequestHandler):
    """event-router's /health: another service on the wrong end of the relay."""

    def log_message(self, *args) -> None:  # quiet
        pass

    def do_GET(self) -> None:  # noqa: N802
        found = self.path == "/health"
        data = json.dumps(ROUTER_HEALTH if found else {"detail": "Not Found"}).encode()
        self.send_response(200 if found else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def fake_router():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeRouter)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def health_get(port: int, path: str) -> tuple[int, str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        return resp.status, resp.read().decode()
    finally:
        conn.close()


@pytest.fixture
def a2a_verdict(tmp_path):
    """verdict(target) -> (relay port, /healthz status, its text, the /healthz/services
    entry): the real stack-gateway runs a2a-gateway with the image's own data/probe (a child
    that sleeps and a data/check that passes, so the relay alone decides), relaying to
    127.0.0.1:<target>."""
    procs: list[subprocess.Popen] = []

    def verdict(target: int) -> tuple[int, int, str, dict]:
        services = tmp_path / f"services-{len(procs)}"
        data = services / "a2a-gateway" / "data"
        data.mkdir(parents=True)
        (data / "probe").write_text(PROBE.read_text())
        for path, body in ((services / "a2a-gateway" / "run", "exec sleep 600"),
                           (data / "check", "echo 'a2a-gateway: ok: fine'")):
            path.write_text(f"#!/bin/sh\n{body}\n")
            path.chmod(0o755)
        relay, health = free_port(), free_port()
        env = {"PATH": os.environ["PATH"], "BP_SERVICE": "a2a-gateway",
               "BP_GATEWAY_FORWARD": f"{relay}:{target}", "BP_GATEWAY_HEALTH": str(health),
               "BP_GATEWAY_LISTEN": "127.0.0.1", "BP_GATEWAY_ALLOW": "front.invalid",
               "BP_SERVICES_DIR": str(services), "BP_GATEWAY_SETTLE": "0"}
        log = tmp_path / f"gateway-{len(procs)}.log"
        with log.open("w") as err:
            proc = subprocess.Popen([sys.executable, "-I", str(GATEWAY)], env=env, stderr=err,
                                    stdout=subprocess.DEVNULL)
        procs.append(proc)
        deadline = time.monotonic() + 15
        while "started a2a-gateway (pid" not in log.read_text():
            if proc.poll() is not None or time.monotonic() > deadline:
                pytest.fail(f"the gateway did not start: {log.read_text()}")
            time.sleep(0.05)
        status, text = health_get(health, "/healthz")
        _, report = health_get(health, "/healthz/services")
        return relay, status, text, json.loads(report)["services"][0]

    yield verdict
    for proc in procs:
        proc.terminate()
        assert proc.wait(timeout=20) == 0, "the gateway did not stop cleanly on SIGTERM"


def test_verdict_green_only_when_the_relay_reaches_a2a_gateway(a2a_verdict, gateway,
                                                               fake_router):
    """Step A review 4: the gateway's verdict is the one health judge. With the relay on
    a2a-gateway (the fake gateway's /health) it is green; with the relay on event-router's
    /health or on nothing, it is red, though a2a-gateway's own check passes."""
    port, _ = gateway
    relay, status, text, entry = a2a_verdict(port)
    assert (status, entry["state"]) == (200, "green"), (text, entry)
    assert text == (f"stack-gateway: ok: a2a-gateway: a2a-gateway: ok: fine; relay :{relay} "
                    f"reaches a2a-gateway (GET /health: HTTP 200, agent_count)\n"), text
    relay, status, text, entry = a2a_verdict(fake_router)
    assert (status, entry["state"]) == (503, "red"), (text, entry)
    assert entry["reason"] == (
        f"stack-gateway: the relay :{relay} does not reach a2a-gateway: GET /health answered "
        f"HTTP 200, but the answer does not hold agent_count (is BP_GATEWAY_FORWARD's target "
        f"a2a-gateway's port?)"), entry
    relay, status, text, entry = a2a_verdict(free_port())
    assert (status, entry["state"]) == (503, "red"), (text, entry)
    assert entry["reason"].startswith(f"stack-gateway: the relay on 127.0.0.1:{relay} gave no "
                                      f"HTTP answer to GET /health"), entry


INIT_ETC = ROOTFS.parents[1] / "init" / "rootfs" / "opt" / "bp"
INIT_SECRET = INIT_ETC / "lib" / "secret"
PLACEHOLDERS = INIT_ETC / "etc" / "placeholders.txt"
MODE_CASES = [
    ("file", 0o444, "secret: secret a2a-gateway/{name} can be read or written by others "
                    "(mode 0444); refused"),
    ("file", 0o660, "secret: secret a2a-gateway/{name} can be written by its group "
                    "(mode 0660); refused"),
    ("link", 0o440, "secret: secret a2a-gateway/{name} is a symbolic link; refused"),
    ("fifo", 0o440, "secret: secret a2a-gateway/{name} is not a regular file"),
    ("file", 0o640, None),
    ("file", 0o440, None),
]


def secrets_dir(tmp_path: Path, odd: str, kind: str, mode: int) -> Path:
    """/secrets as init leaves it for a2a-gateway (both files 0440), except ``odd``, which
    is written as ``kind`` with ``mode``. Returns the root for BP_SECRETS_DIR."""
    root = tmp_path / "secrets"
    d = root / "a2a-gateway"
    d.mkdir(parents=True)
    d.chmod(0o750)
    for name, value in (("api-key", KEY), ("event-router-token", ROUTER_TOKEN)):
        path = d / name
        if name != odd or kind == "file":
            path.write_text(value + "\n")
            path.chmod(mode if name == odd else 0o440)
        elif kind == "link":
            real = tmp_path / f"elsewhere-{name}"
            real.write_text(value + "\n")
            real.chmod(mode)
            path.symlink_to(real)
        else:
            os.mkfifo(path, mode)
    return root


@pytest.mark.parametrize("kind, mode, refused", MODE_CASES)
def test_check_sends_the_key_only_under_the_mode_rule(gateway, tmp_path, kind, mode, refused):
    """Step A review 4, finding 2: data/check reads the API key through the real
    /opt/bp/lib/secret, so through the one reader (secretfile.py): a key others can read
    (0444) or its group can write (0660), a link or a file that is not regular is refused
    before a byte is sent; group read (0640, 0440 as init writes it) is allowed."""
    port, _ = gateway
    root = secrets_dir(tmp_path, "api-key", kind, mode)
    proc = run_check({"BP_A2A_GATEWAY_URL": f"http://127.0.0.1:{port}",
                      "BP_SECRET": str(INIT_SECRET), "BP_SECRETS_DIR": str(root),
                      "BP_PLACEHOLDERS": str(PLACEHOLDERS)})
    assert KEY not in proc.stdout + proc.stderr
    if refused is None:
        assert proc.returncode == 0, proc.stdout
        assert proc.stdout.startswith("a2a-gateway: ok: "), proc.stdout
        assert FakeGateway.seen_keys[-1] == KEY
    else:
        assert (proc.returncode, proc.stdout) == (
            1, f"a2a-gateway: the API key is not usable: {refused.format(name='api-key')}\n"), \
            proc.stdout
        assert KEY not in FakeGateway.seen_keys


@pytest.mark.parametrize("name", ["api-key", "event-router-token"])
@pytest.mark.parametrize("kind, mode, refused", MODE_CASES)
def test_launcher_reads_both_secrets_only_under_the_mode_rule(fake_app, tmp_path, name, kind,
                                                              mode, refused):
    """The launcher reads its key and its copy of the audit token through the real
    /opt/bp/lib/secret: either one under a mode, type or link the reader refuses stops the
    start with the reader's reason; at 0640 and 0440 the app starts with both values."""
    root = secrets_dir(tmp_path, name, kind, mode)
    port = free_port()
    proc = start_serve(fake_app, INIT_SECRET, port, {
        "BP_SECRETS_DIR": str(root), "BP_PLACEHOLDERS": str(PLACEHOLDERS)})
    if refused is None:
        try:
            seen = wait_get(port, proc)
        finally:
            proc.terminate()
            out, _ = proc.communicate(timeout=15)
        assert (seen["env"]["API_KEYS"], seen["env"]["A2A_AUDIT_EVENT_ROUTER_TOKEN"]) == (
            KEY, ROUTER_TOKEN)
    else:
        out, _ = proc.communicate(timeout=30)
        assert proc.returncode == 1, out
        assert out.strip().splitlines()[-1] == (
            f"a2a-gateway-serve: the a2a-gateway {name} secret is not usable: "
            f"{refused.format(name=name)}"), out
    assert KEY not in out and ROUTER_TOKEN not in out


# --- the way in: the front door's route --------------------------------------------

# The gateway's routes that check X-API-Key themselves (src/main.py, src/adapters/
# mcp_bridge.py at v1.2.15). Its key-free routes, /health and /.well-known/agent.json,
# are not among them: until Milestone 3's login, nothing of the gateway may answer on the
# published port without the key (review finding 2).
KEYED_PATHS = ["/api/a2a-gateway/api/v1/agents", "/api/a2a-gateway/api/v1/agents/*/invoke",
               "/api/a2a-gateway/api/v1/jobs/*", "/api/a2a-gateway/mcp"]


def a2a_blocks(text: str) -> tuple[str, str]:
    """The Caddyfile's a2a-gateway route and its catch-all, as text."""
    start = text.index("\t@a2a_keyed path ")
    route = text[start:text.index("\n\t}\n", start)]
    start = text.index("\thandle /api/a2a-gateway/* {")
    rest = text[start:text.index("\n\t}\n", start)]
    return route, rest


def test_caddy_routes_only_the_key_checked_gateway_api_and_only_with_a_key():
    """/api/a2a-gateway/ reaches the gateway, through its own container's stack-gateway relay
    (a2a-gateway:8180) with the prefix stripped, only for the routes that check the key
    themselves, and only when the request carries an X-API-Key header at all: without one
    Caddy answers 401
    itself. Caddy never compares, rewrites or logs the value (the gateway checks it);
    every other path under the prefix, /health and the agent card included, is 404 at
    Caddy. The home app's light reads the gateway's health server-side through
    a2a-gateway:8099 (/healthz/services), never through this route."""
    text = CADDYFILE.read_text()
    assert "handle_path /api/a2a-gateway/*" not in text, "the whole gateway is published"
    route, rest = a2a_blocks(text)
    lines = [ln.strip() for ln in route.splitlines()]
    assert lines[0].split()[2:] == KEYED_PATHS
    assert lines[1:] == [
        "handle @a2a_keyed {",
        "@a2a_no_key not header X-API-Key *",
        'respond @a2a_no_key "missing X-API-Key" 401',
        "uri strip_prefix /api/a2a-gateway",
        "reverse_proxy a2a-gateway:8180",
    ], lines
    assert [ln.strip() for ln in rest.splitlines()] == [
        "handle /api/a2a-gateway/* {", 'respond "Not found" 404']
    # The route comes before the catch-all, and both before the stack's own catch-all.
    assert text.index("@a2a_keyed path") < text.index("handle /api/a2a-gateway/*") \
        < text.index("\thandle {\n")
    assert not re.search(r"^\s*log\b", text, re.M), "an access log would hold request headers"
    assert "/health" not in route and "agent.json" not in route


def test_the_home_app_never_reads_the_gateway_through_the_front_door():
    probes = (Path(__file__).resolve().parents[2] / "home" / "bphome" / "probes.py").read_text()
    assert "/api/a2a-gateway" not in probes
    # Plan Revision 8, call 6: each service container's light reads its own gateway, on the
    # container's compose name and :8099.
    assert re.search(r"^def gateway_target\(service: str\) -> tuple\[str, int\]:\n(?:    .*\n)*?"
                     r"    return service, GATEWAY_HEALTH_PORT$", probes, re.M)
    assert re.search(r"^GATEWAY_HEALTH_PORT = 8099$", probes, re.M)
