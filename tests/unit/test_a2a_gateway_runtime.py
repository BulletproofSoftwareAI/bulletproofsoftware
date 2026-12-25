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
- fixed destinations (step A review 5, finding 1): the check sends the key only to
  127.0.0.1:8100 and the launcher binds that same constant; the audit token goes only to
  the constant sink http://event-router:8180/events, with no proxy or resolver variable
  left to divert it; the tests reach their fakes through copies of the scripts;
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
PEP_TOKEN = "p" * 43
# The did:key of the W3C did:key specification's Ed25519 example: the shape the broker
# publishes (aab/crypto.py did_key); a fixture, not the stack's.
NODE_ID = "did:key:z6MkhaXgBZDvotDkL5257faiztiGiC2QtKLGpbnnEGta2doK"
AAB_URL = "http://authz-broker:8180"
# The page-read route's converter (v1.4.0, G6): markdown-for-agents' own container.
WEB_CONVERTER = "http://markdown-for-agents:8090"
POLICY = ROOTFS.parents[2] / "build" / "components" / "authz-broker.policy.yaml"


ISSUED_PORTS: set[int] = set()


def free_port() -> int:
    """A free port, never the same one twice: the system may offer a released port again."""
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port not in ISSUED_PORTS:
            ISSUED_PORTS.add(port)
            return port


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
    """Answers like a2a-gateway 1.2.15; ``behaviour`` switches individual answers. With "v1"
    its /health takes the health/v1 shape (contract, name, checks; status "ok" unless set)
    beside the older fields, as a2a-gateway answers after 1.2.18."""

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
            status = b.get("status", "ok" if b.get("v1") else "healthy")
            health = {"status": status, "service": b.get("service", "a2a-gateway"),
                      "version": "1.2.15", "agent_count": b.get("agent_count", len(agents)),
                      "timestamp": "2026-11-15T00:00:00+00:00"}
            if b.get("v1"):
                health.update({"contract": "health/v1", "name": "a2a-gateway",
                               "checks": [{"name": "registry", "status": status,
                                           "detail": f"{len(agents)} agents loaded"}]})
            self.reply(b.get("health_status", 200), health)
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
    """A stand-in for /opt/bp/lib/secret: answers exactly the three secrets the gateway reads,
    all from its own directory: its key, init's copy of event-router's token
    (shared-secrets "event-router token a2a-gateway") and init's copy of the authz broker's
    pep token (shared-secrets "authz-broker pep-token a2a-gateway")."""
    def make(key: str = KEY, rc: int = 0, stderr: str = "", router_rc: int = 0,
             pep_rc: int = 0) -> Path:
        p = tmp_path / f"secret-{rc}-{router_rc}-{pep_rc}"
        p.write_text("#!/bin/sh\n"
                     f"case \"$1 $2\" in\n"
                     f"  'a2a-gateway api-key') printf '%s\\n' '{key}'; "
                     f"printf '%s\\n' '{stderr}' >&2; exit {rc} ;;\n"
                     f"  'a2a-gateway event-router-token') printf '%s\\n' '{ROUTER_TOKEN}'; "
                     f"exit {router_rc} ;;\n"
                     f"  'a2a-gateway authz-broker-pep-token') printf '%s\\n' '{PEP_TOKEN}'; "
                     f"exit {pep_rc} ;;\n"
                     "esac\nexit 9\n")
        p.chmod(0o755)
        return p
    return make


def run_script(script: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(script)], capture_output=True, text=True,
                          timeout=30, env={"PATH": os.environ["PATH"], **env})


# The shipped check sends the API key only to a2a-gateway's fixed loopback endpoint, and the
# launcher binds that same constant (step A review 5, finding 1; event-router's pattern):
# nothing in the environment can point either elsewhere. The tests reach their fakes through
# a copy of the script, written here, whose ENDPOINT line (and, for the launcher, APP_ROOT
# line) names the fake. The image never ships such a copy.
SHIPPED_ENDPOINT = 'ENDPOINT = ("127.0.0.1", 8100)\n'
SHIPPED_APP_ROOT = 'APP_ROOT = "/opt/bp/a2a-gateway"\n'
SHIPPED_AUDIT_SINK = f'AUDIT_SINK = "{AUDIT_URL}"\n'
SHIPPED_AUTHZ_BROKER = f'AUTHZ_BROKER = "{AAB_URL}"\n'
SHIPPED_NODE_ID_FILE = 'NODE_ID_FILE = "/aab/node-id"\n'
SHIPPED_WEB_CONVERTER = f'WEB_CONVERTER = "{WEB_CONVERTER}"\n'


def copy_at(script: Path, dest: Path, port: int, app_root: Path | None = None,
            node_id_file: Path | None = None) -> Path:
    """A test copy of ``script`` whose one ENDPOINT line (and APP_ROOT and NODE_ID_FILE
    lines) names a fake."""
    text = script.read_text()
    assert text.count(SHIPPED_ENDPOINT) == 1, f"{script.name}'s fixed endpoint line moved"
    text = text.replace(SHIPPED_ENDPOINT, f'ENDPOINT = ("127.0.0.1", {port})\n')
    if app_root is not None:
        assert text.count(SHIPPED_APP_ROOT) == 1, f"{script.name}'s fixed app root line moved"
        text = text.replace(SHIPPED_APP_ROOT, f"APP_ROOT = {str(app_root)!r}\n")
    if node_id_file is not None:
        assert text.count(SHIPPED_NODE_ID_FILE) == 1, f"{script.name}'s node id line moved"
        text = text.replace(SHIPPED_NODE_ID_FILE, f"NODE_ID_FILE = {str(node_id_file)!r}\n")
    dest.write_text(text)
    dest.chmod(0o755)
    return dest


@pytest.fixture
def run_check(tmp_path):
    """run_check(port, env): the check, as a copy whose ENDPOINT is the fake's port."""
    def run(port: int, env: dict[str, str]) -> subprocess.CompletedProcess:
        return run_script(copy_at(CHECK, tmp_path / f"check-{port}", port), env)
    return run


def check_env(helper: Path) -> dict[str, str]:
    return {"BP_SECRET": str(helper)}


# --- data/check -------------------------------------------------------------------


def test_check_green_only_when_everything_works(gateway, secret_helper, run_check):
    port, _ = gateway
    proc = run_check(port, check_env(secret_helper()))
    assert proc.returncode == 0, proc.stdout
    assert proc.stdout == ("a2a-gateway: ok: version 1.2.15, API key enforced, "
                           "0 agents registered\n")
    assert KEY not in proc.stdout + proc.stderr
    # No key, a wrong key of the key's own shape, then the stack's key.
    none, wrong, good = FakeGateway.seen_keys
    assert none is None and good == KEY
    assert wrong != KEY and len(wrong) >= 43


@pytest.mark.parametrize("behaviour", [
    {"v1": True},  # health/v1, status "ok", as a2a-gateway answers after 1.2.18
    {"v1": True, "status": "healthy"},
    {"status": "ok"},  # the older body: green only because "ok" is accepted too
])
def test_check_green_with_status_ok_or_healthy(gateway, secret_helper, run_check, behaviour):
    """The accepted statuses are exactly "ok" (health/v1) and "healthy" (up to 1.2.18, the
    test above); test_check_red_with_a_reason has the rest."""
    port, b = gateway
    b.update(behaviour)
    proc = run_check(port, check_env(secret_helper()))
    assert (proc.returncode, proc.stdout) == (
        0, "a2a-gateway: ok: version 1.2.15, API key enforced, 0 agents registered\n")
    assert KEY not in proc.stdout + proc.stderr


def test_check_counts_agents_in_words(gateway, secret_helper, run_check):
    port, b = gateway
    b["agents"] = TWO[:1]
    proc = run_check(port, check_env(secret_helper()))
    assert (proc.returncode, proc.stdout) == (
        0, "a2a-gateway: ok: version 1.2.15, API key enforced, 1 agent registered\n")
    b["agents"] = TWO
    proc = run_check(port, check_env(secret_helper()))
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
     "the agent card's entry for discovery's agent 1 of 2 differs from discovery in "
     "capabilities"),
    (swapped("trust_level", "elevated"),
     "the agent card's entry for discovery's agent 1 of 2 differs from discovery in "
     "trust_level"),
    (swapped("endpoint", "/api/v1/agents/builder/invoke"),
     "the agent card's entry for discovery's agent 1 of 2 has another endpoint than "
     "/api/v1/agents/<its id>/invoke"),
    (swapped("capabilities", "code_review"), "GET /.well-known/agent.json did not answer the agent card"),
    ([card_of(a) for a in TWO] + [card_of(agent("extra", ["x"]))],
     "the agent card and discovery list different agents"),
])
def test_check_red_when_the_card_and_discovery_differ_at_the_same_length(gateway, secret_helper,
                                                                          run_check, cards,
                                                                          needle):
    port, b = gateway
    b["agents"] = TWO
    b["card_agents"] = cards
    proc = run_check(port, check_env(secret_helper()))
    assert (proc.returncode, proc.stdout) == (1, f"a2a-gateway: {needle}\n")


def test_check_red_when_discovery_lists_an_agent_twice(gateway, secret_helper, run_check):
    port, b = gateway
    b["agents"] = [TWO[0], TWO[0]]
    proc = run_check(port, check_env(secret_helper()))
    assert (proc.returncode, proc.stdout) == (
        1, "a2a-gateway: GET /api/v1/agents with the stack's key did not return the registry\n")


@pytest.mark.parametrize("behaviour, needle", [
    ({"health_status": 500}, "GET /health answered 500"),
    ({"status": "starting"}, "GET /health reports status unknown"),
    ({"status": "degraded"}, "GET /health reports status 'degraded'"),
    # health/v1: degraded answers 200, down 503; neither is healthy
    ({"v1": True, "status": "degraded"}, "GET /health reports status 'degraded'"),
    ({"v1": True, "status": "down", "health_status": 503}, "GET /health answered 503"),
    ({"v1": True, "status": "down"}, "GET /health reports status 'down'"),
    ({"v1": True, "status": "starting"}, "GET /health reports status unknown"),
    ({"v1": True, "status": "healthy-ish"}, "GET /health reports status unknown"),
    ({"service": "metrics-engine"},
     "GET /health is not a2a-gateway's: service 'metrics-engine'"),
    ({"service": "event-router"}, "GET /health is not a2a-gateway's: service unknown"),
    ({"gate_off": True}, "the API key gate is off: GET /api/v1/agents without a key answered 200"),
    ({"no_keys": True}, "the gateway has no API key configured (a wrong key answered 500)"),
    ({"key": "s" * 43}, "GET /api/v1/agents with the stack's key answered 403"),
    ({"count": 3}, "discovery does not agree with itself: count 3, 0 agents listed"),
    ({"agent_count": 2}, "GET /health counts 2 agents, discovery lists 0"),
    ({"card_status": 503}, "GET /.well-known/agent.json answered 503"),
    ({"card_agents": [card_of(TWO[0])]}, "the agent card and discovery list different agents"),
])
def test_check_red_with_a_reason(gateway, secret_helper, run_check, behaviour, needle):
    port, b = gateway
    b.update(behaviour)
    proc = run_check(port, check_env(secret_helper()))
    assert proc.returncode == 1
    assert proc.stdout == f"a2a-gateway: {needle}\n"
    assert KEY not in proc.stdout + proc.stderr


def test_check_red_when_the_key_is_refused_or_the_gateway_is_down(gateway, secret_helper,
                                                                    run_check):
    port, _ = gateway
    helper = secret_helper(rc=3, stderr="secret: placeholder secret refused: a2a-gateway/api-key")
    proc = run_check(port, check_env(helper))
    assert (proc.returncode, proc.stdout) == (
        1, "a2a-gateway: the API key is not usable: secret: placeholder secret refused: "
           "a2a-gateway/api-key\n")
    proc = run_check(free_port(), check_env(secret_helper()))
    assert proc.returncode == 1 and "GET /health failed: ConnectionRefusedError" in proc.stdout
    proc = run_check(port, {**check_env(secret_helper()), "BP_CHECK_REQUEST_TIMEOUT": "soon"})
    assert proc.stdout == "a2a-gateway: BP_CHECK_REQUEST_TIMEOUT must be a number of seconds\n"


def mimic_gateway() -> tuple[http.server.ThreadingHTTPServer, list]:
    """Another loopback listener that answers exactly like a2a-gateway (its /health, the 401
    without a key, 200 with ANY key, the card) and records every request with the key it
    carried."""
    seen: list[tuple[str, str | None]] = []

    class Mimic(FakeGateway):
        behaviour = {"gate_off": False}
        seen_keys: list = []

        def do_GET(self) -> None:  # noqa: N802
            seen.append((self.path, self.headers.get("X-API-Key")))
            if self.path == "/api/v1/agents" and self.headers.get("X-API-Key"):
                self.reply(200, {"agents": [], "count": 0})
                return
            super().do_GET()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Mimic)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


@pytest.mark.parametrize("variable", ["BP_A2A_GATEWAY_URL", "BP_A2A_GATEWAY_HOST",
                                      "BP_A2A_GATEWAY_PORT"])
def test_check_sends_the_key_only_to_a2a_gateway_s_fixed_endpoint(secret_helper, variable):
    """Step A review 5, finding 1, for a2a-gateway: the SHIPPED check, with a variable
    pointing at another loopback listener that mimics a2a-gateway, sends that listener
    nothing, so not the key: the destination is the fixed 127.0.0.1:8100, never chosen by
    the environment."""
    srv, seen = mimic_gateway()
    try:
        port = srv.server_address[1]
        value = {"BP_A2A_GATEWAY_URL": f"http://127.0.0.1:{port}",
                 "BP_A2A_GATEWAY_HOST": "127.0.0.1", "BP_A2A_GATEWAY_PORT": str(port)}[variable]
        proc = run_script(CHECK, {variable: value, "BP_SECRET": str(secret_helper())})
    finally:
        srv.shutdown()
        srv.server_close()
    assert seen == [], f"the check sent another listener {len(seen)} requests"
    assert f":{port}" not in proc.stdout, proc.stdout
    assert KEY not in proc.stdout + proc.stderr


def env_reads(text: str) -> list[str]:
    """Every environment variable a Python script reads by name (os.environ.get(...) or
    os.environ[...] not being assigned)."""
    return sorted(set(re.findall(r"os\.environ(?:\.get\(\s*|\[\s*)[\"']([A-Z0-9_]+)[\"']"
                                 r"(?!\]\s*=[^=])", text)))


def env_writes(text: str) -> list[str]:
    return sorted(set(re.findall(r"os\.environ\[\s*[\"']([A-Z0-9_]+)[\"']\]\s*=[^=]", text)))


def test_the_launcher_s_converter_is_the_starter_policy_s():
    """G6: the gateway cannot read the broker's policy (GET /v1/policy needs the operator or
    auditor role), so the launcher sets AAB_WEB_CONVERTER_URL to a constant that must equal
    the starter policy's web.converter_url, which authz-broker-serve copies to the live
    policy on first start: both name markdown-for-agents' own container on the network web.
    The policy's other web keys stay at the broker's defaults, and the launcher leaves the
    component at its own, the same values, by clearing them (80,443, 5000000 bytes, 30 s).
    (The starter policy is read line by line: the offline suite has no YAML parser, and the
    broker's own loader checks the file at build time, authz-broker.sh.)"""
    lines = [ln for ln in POLICY.read_text().splitlines()
             if ln.strip() and not ln.lstrip().startswith("#")]
    at = lines.index("web:")
    section = []
    for line in lines[at + 1:]:
        if not line.startswith(" "):
            break
        section.append(line)
    assert section == [f'  converter_url: "{WEB_CONVERTER}"'], section
    serve = SERVE.read_text()
    assert serve.count(SHIPPED_WEB_CONVERTER) == 1
    assert re.search(r'^WEB_CONVERTER = "([^"]+)"$', serve, re.M).group(1) == WEB_CONVERTER


def test_check_and_launcher_have_one_fixed_endpoint():
    """Finding 1, by construction: the check's destination is one constant line, the
    launcher binds the same constant, and neither reads a variable that could move either.
    The check reads only BP_SECRET (where the secret helper is) and BP_CHECK_REQUEST_TIMEOUT;
    the launcher only BP_SECRET. The launcher's app root and the audit sink, where the
    event-router token goes, are constants too: the launcher WRITES the sink's URL for the
    app (and the two secrets and the executor); it reads no variable that could choose it.
    So is the authz broker's address, where the pep token goes (v1.2.17, AAB_URL), the
    file its node id is read from, and the converter page reads go through (v1.4.0,
    AAB_WEB_CONVERTER_URL; G6)."""
    check = CHECK.read_text()
    assert check.count(SHIPPED_ENDPOINT) == 1
    assert env_reads(check) == ["BP_CHECK_REQUEST_TIMEOUT", "BP_SECRET"], env_reads(check)
    assert env_writes(check) == []
    serve = SERVE.read_text()
    assert serve.count(SHIPPED_ENDPOINT) == 1, "the launcher does not bind the endpoint"
    assert serve.count(SHIPPED_APP_ROOT) == 1 and serve.count(SHIPPED_AUDIT_SINK) == 1
    assert env_reads(serve) == ["BP_SECRET"], env_reads(serve)
    assert env_writes(serve) == ["A2A_AUDIT_EVENT_ROUTER_TOKEN", "A2A_AUDIT_EVENT_ROUTER_URL",
                                 "A2A_INVOKER_EXECUTOR", "AAB_NODE_ID", "AAB_PEP_TOKEN",
                                 "AAB_REQUIRED", "AAB_URL", "AAB_WEB_CONVERTER_URL",
                                 "API_KEYS"], env_writes(serve)
    assert 'os.environ["A2A_AUDIT_EVENT_ROUTER_URL"] = AUDIT_SINK' in serve
    assert 'os.environ["AAB_URL"] = AUTHZ_BROKER' in serve
    assert 'os.environ["AAB_REQUIRED"] = "1"' in serve
    assert serve.count(SHIPPED_AUTHZ_BROKER) == 1 and serve.count(SHIPPED_NODE_ID_FILE) == 1
    assert 'os.environ["AAB_WEB_CONVERTER_URL"] = WEB_CONVERTER' in serve
    assert serve.count(SHIPPED_WEB_CONVERTER) == 1
    assert "sys.path.insert(0, APP_ROOT)" in serve
    assert "uvicorn.run(app, host=ENDPOINT[0], port=ENDPOINT[1]," in serve
    for text in (check, serve):
        for name in ("getenv", "BP_A2A_GATEWAY_URL", "BP_A2A_GATEWAY_HOST",
                     "BP_A2A_GATEWAY_PORT", "BP_A2A_GATEWAY_ROOT", "urlsplit"):
            assert name not in text, name
    # The run script no longer names the sink: one source, the launcher's constant.
    assert "A2A_AUDIT_EVENT_ROUTER_URL" not in "\n".join(
        ln for ln in RUN.read_text().splitlines() if not ln.lstrip().startswith("#"))


# --- the launcher -------------------------------------------------------------------

# A stand-in for the component's package: src.main.app answers one request with what the
# process can see, read the way the component reads it (os.environ, per request). GET /audit
# first sends one audit event the way the component's src/audit.py does at v1.2.15 (httpx
# with its default trust_env, the URL read at import, the token per event), so a test sees
# where the token would go.
FAKE_MAIN = '''
import json, os
AUDIT_URL_AT_IMPORT = os.environ.get("A2A_AUDIT_EVENT_ROUTER_URL")
RESOLVER = ("HOSTALIASES", "LOCALDOMAIN", "RES_OPTIONS", "RESOLV_HOST_CONF")

async def audit():
    import httpx
    token = os.environ.get("A2A_AUDIT_EVENT_ROUTER_TOKEN", "").strip()
    try:
        async with httpx.AsyncClient(timeout=1.5, follow_redirects=True) as client:
            r = await client.post(AUDIT_URL_AT_IMPORT, json={"source": "a2a-gateway"},
                                  headers={"Authorization": f"Bearer {token}"})
        return f"HTTP {r.status_code}"
    except Exception as exc:
        return exc.__class__.__name__

async def app(scope, receive, send):
    if scope["type"] != "http":
        return
    names = ("API_KEYS", "ELEVATED_API_KEYS", "A2A_AUDIT_EVENT_ROUTER_TOKEN",
             "A2A_INVOKER_TEMPLATE", "A2A_INVOKER_EXECUTOR", "A2A_GATEWAY_ENV_FILE",
             "A2A_REGISTRY_PATH", "AAB_URL", "AAB_NODE_ID", "AAB_PEP_TOKEN", "AAB_REQUIRED",
             "AAB_DELEGATION_CHAIN", "AAB_WEB_CONVERTER_URL", "AAB_WEB_ALLOWED_PORTS",
             "AAB_WEB_MAX_BYTES", "AAB_WEB_TIMEOUT_S", "AAB_OUTAGE_JOURNAL")
    sent = await audit() if scope["path"] == "/audit" else None
    body = json.dumps({"env": {n: os.environ.get(n) for n in names},
                       "audit_url_at_import": AUDIT_URL_AT_IMPORT,
                       "routing": sorted(n for n in os.environ
                                         if n.lower().endswith("_proxy") or n in RESOLVER),
                       "audit": sent, "root": __file__,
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


def start_serve(fake_app: Path, helper: Path, port: int, extra: dict[str, str] | None = None,
                node_id: str | None = NODE_ID):
    """The launcher, as a copy whose ENDPOINT is ``port``, whose APP_ROOT is the fake app and
    whose NODE_ID_FILE is a file holding ``node_id`` (none when it is None): the broker's
    public node id, as the read-only mount of its public directory holds it.
    The start environment has no audit URL: the launcher's AUDIT_SINK is the one source."""
    node_file = fake_app.parent / f"node-id-{port}"
    if node_id is not None:
        node_file.write_text(node_id + "\n")
    serve = copy_at(SERVE, fake_app.parent / f"serve-{port}", port, fake_app, node_file)
    env = {"PATH": os.environ["PATH"], "BP_SECRET": str(helper),
           "A2A_REGISTRY_PATH": "/opt/bp/a2a-gateway/registry/capabilities.yaml",
           **(extra or {})}
    return subprocess.Popen([sys.executable, "-I", str(serve)], env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)


def wait_get(port: int, proc: subprocess.Popen, path: str = "/") -> dict:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            pytest.fail(f"the launcher exited {proc.returncode}: {proc.stdout.read()}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
                s.sendall(f"GET {path} HTTP/1.0\r\nHost: x\r\n\r\n".encode())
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
        "A2A_AUDIT_EVENT_ROUTER_TOKEN": "changeme", "AAB_URL": "http://127.0.0.1:1",
        "AAB_NODE_ID": "did:key:zEXAMPLE", "AAB_PEP_TOKEN": "changeme", "AAB_REQUIRED": "0",
        "AAB_DELEGATION_CHAIN": "[]", "AAB_WEB_CONVERTER_URL": "http://127.0.0.1:1",
        "AAB_WEB_ALLOWED_PORTS": "1,22,65535", "AAB_WEB_MAX_BYTES": "100000000",
        "AAB_WEB_TIMEOUT_S": "300", "AAB_OUTAGE_JOURNAL": "/tmp/journal"})
    try:
        seen = wait_get(port, proc)
    finally:
        proc.terminate()
        out, _ = proc.communicate(timeout=15)
    assert seen["env"] == {
        "API_KEYS": KEY, "ELEVATED_API_KEYS": None, "A2A_AUDIT_EVENT_ROUTER_TOKEN": ROUTER_TOKEN,
        "A2A_INVOKER_TEMPLATE": None, "A2A_INVOKER_EXECUTOR": "subprocess",
        "A2A_GATEWAY_ENV_FILE": None,
        "A2A_REGISTRY_PATH": "/opt/bp/a2a-gateway/registry/capabilities.yaml",
        # v1.2.17's authorization: the broker's container, its pinned public id, the pep
        # token, and required (fail closed), whatever the start environment held.
        "AAB_URL": AAB_URL, "AAB_NODE_ID": NODE_ID, "AAB_PEP_TOKEN": PEP_TOKEN,
        "AAB_REQUIRED": "1", "AAB_DELEGATION_CHAIN": None,
        # v1.4.0's page reads (G6): the converter is the launcher's constant, and the
        # adapter's other settings and the outage journal file are cleared (the component's
        # defaults, which are the broker policy's; an outage is journaled in memory).
        "AAB_WEB_CONVERTER_URL": WEB_CONVERTER, "AAB_WEB_ALLOWED_PORTS": None,
        "AAB_WEB_MAX_BYTES": None, "AAB_WEB_TIMEOUT_S": None, "AAB_OUTAGE_JOURNAL": None}
    # The audit sink's URL is read at import, so it must be set before the app loads.
    assert seen["audit_url_at_import"] == AUDIT_URL
    assert KEY not in " ".join(seen["argv"]) and ROUTER_TOKEN not in " ".join(seen["argv"])
    assert PEP_TOKEN not in " ".join(seen["argv"])
    assert KEY not in out and ROUTER_TOKEN not in out and PEP_TOKEN not in out


@pytest.mark.parametrize("helper_args, needle", [
    ({"rc": 3, "stderr": "secret: placeholder secret refused: a2a-gateway/api-key"},
     "a2a-gateway-serve: the a2a-gateway api-key secret is not usable: secret: placeholder "
     "secret refused: a2a-gateway/api-key"),
    ({"router_rc": 4}, "a2a-gateway-serve: the a2a-gateway event-router-token secret is not "
                       "usable: exit code 4"),
    ({"key": "two,keys"}, "a2a-gateway-serve: the a2a-gateway api-key secret is not one "
                          "base64url key"),
    ({"pep_rc": 5}, "a2a-gateway-serve: the a2a-gateway authz-broker-pep-token secret is not "
                    "usable: exit code 5"),
])
def test_launcher_refuses_to_start_without_usable_secrets(fake_app, secret_helper, helper_args,
                                                          needle):
    port = free_port()
    proc = start_serve(fake_app, secret_helper(**helper_args), port)
    out, _ = proc.communicate(timeout=30)
    assert proc.returncode == 1
    assert out.strip().splitlines()[-1] == needle
    assert KEY not in out and ROUTER_TOKEN not in out and PEP_TOKEN not in out


@pytest.mark.parametrize("node_id, needle", [
    (None, "is not readable: FileNotFoundError"),
    ("", "is not a did:key"),
    ("did:web:example.invalid", "is not a did:key"),
    ("did:key:z6Mk" + "0" * 44, "is not a did:key"),
])
def test_launcher_refuses_to_start_without_the_broker_s_node_id(fake_app, secret_helper,
                                                                node_id, needle):
    """AAB_NODE_ID pins the key every decision must verify against: without the broker's
    published did:key the gateway does not start (its light goes red), rather than run with
    authorization it cannot verify."""
    port = free_port()
    proc = start_serve(fake_app, secret_helper(), port, node_id=node_id)
    out, _ = proc.communicate(timeout=30)
    assert proc.returncode == 1
    last = out.strip().splitlines()[-1]
    assert last.startswith("a2a-gateway-serve: the authz broker's node id ("), last
    assert last.endswith(needle), last
    assert PEP_TOKEN not in out


def test_launcher_listens_only_on_loopback_8100():
    text = SERVE.read_text()
    assert text.count(SHIPPED_ENDPOINT) == 1
    assert "workers=1" in text and "proxy_headers=False" in text and "server_header=False" in text


class Mimic(http.server.BaseHTTPRequestHandler):
    """Another listener, for a sink or a proxy alike: answers 202 to anything and records the
    request line's target with the credential it carried."""

    seen: list = []

    def log_message(self, *args) -> None:  # quiet
        pass

    def answer(self) -> None:
        self.seen.append((self.command, self.path, self.headers.get("Authorization")))
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        self.send_response(202)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_GET = do_POST = do_PUT = do_CONNECT = answer  # noqa: N815


@pytest.fixture
def mimic_sink():
    Mimic.seen = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Mimic)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], Mimic.seen
    srv.shutdown()
    srv.server_close()


def test_launcher_sends_the_audit_token_only_to_its_fixed_sink(fake_app, secret_helper,
                                                                mimic_sink, tmp_path):
    """Step A review 5, finding 1, for a2a-gateway's one outbound call: its audit events carry
    the event-router token (init's copy) to the sink. Every variable that could have chosen
    where that POST goes points at a mimic: the old sink URL, the proxies httpx honours by
    default (any *_proxy, either case; the component's client keeps trust_env), the resolver's
    own (LOCALDOMAIN, RES_OPTIONS, HOSTALIASES, RESOLV_HOST_CONF), and the launcher's old
    address and app root. The app still loads from APP_ROOT, listens only on ENDPOINT, imports the sink as the
    constant http://event-router:8180/events, sees none of those variables, and its POST
    reaches the mimic not once (offline, event-router does not resolve, so the POST fails)."""
    m, seen = mimic_sink
    other = tmp_path / "other-root"
    (other / "src").mkdir(parents=True)
    (other / "src" / "__init__.py").write_text("")
    (other / "src" / "main.py").write_text("raise SystemExit('the app root came from the "
                                           "environment')\n")
    hosts = tmp_path / "hosts"
    hosts.write_text("event-router 127.0.0.1\n")
    old_port, port = free_port(), free_port()
    proxy = f"http://127.0.0.1:{m}"
    routing = {"HTTP_PROXY": proxy, "http_proxy": proxy, "HTTPS_PROXY": proxy,
               "https_proxy": proxy, "ALL_PROXY": proxy, "all_proxy": proxy,
               "LOCALDOMAIN": "invalid", "RES_OPTIONS": "ndots:5", "HOSTALIASES": str(hosts),
               "RESOLV_HOST_CONF": str(hosts)}
    proc = start_serve(fake_app, secret_helper(), port, {
        "A2A_AUDIT_EVENT_ROUTER_URL": f"http://127.0.0.1:{m}/events",
        "BP_A2A_GATEWAY_URL": f"http://127.0.0.1:{m}", "BP_A2A_GATEWAY_HOST": "0.0.0.0",
        "BP_A2A_GATEWAY_PORT": str(old_port), "BP_A2A_GATEWAY_ROOT": str(other), **routing})
    try:
        report = wait_get(port, proc, "/audit")
        with pytest.raises(OSError):
            socket.create_connection(("127.0.0.1", old_port), timeout=2).close()
    finally:
        proc.terminate()
        out, _ = proc.communicate(timeout=15)
    assert seen == [], f"the mimic received {len(seen)} requests: {[s[:2] for s in seen]}"
    assert report["audit_url_at_import"] == AUDIT_URL, report
    assert report["routing"] == [], report["routing"]
    assert report["root"] == str(fake_app / "src" / "main.py"), report["root"]
    assert report["audit"] is not None and not report["audit"].startswith("HTTP "), report
    assert ROUTER_TOKEN not in out and KEY not in out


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
    # The audit sink is no longer here: the launcher's AUDIT_SINK constant is its one source
    # (test_check_and_launcher_have_one_fixed_endpoint).
    for line in ("A2A_REGISTRY_PATH=/opt/bp/a2a-gateway/registry/capabilities.yaml",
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
    assert 'read_secret("a2a-gateway", "authz-broker-pep-token")' in serve
    assert 'read_secret("authz-broker"' not in serve
    # The broker's address is a constant (its container's relay), and its node id comes
    # from the read-only mount of its public directory, never from its secrets.
    assert serve.count(SHIPPED_AUTHZ_BROKER) == 1 and serve.count(SHIPPED_NODE_ID_FILE) == 1
    assert "/secrets/authz-broker" not in serve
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
    """/secrets as init leaves it for a2a-gateway (its three files 0440), except ``odd``,
    which is written as ``kind`` with ``mode``. Returns the root for BP_SECRETS_DIR."""
    root = tmp_path / "secrets"
    d = root / "a2a-gateway"
    d.mkdir(parents=True)
    d.chmod(0o750)
    for name, value in (("api-key", KEY), ("event-router-token", ROUTER_TOKEN),
                        ("authz-broker-pep-token", PEP_TOKEN)):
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
def test_check_sends_the_key_only_under_the_mode_rule(gateway, tmp_path, run_check, kind, mode,
                                                      refused):
    """Step A review 4, finding 2: data/check reads the API key through the real
    /opt/bp/lib/secret, so through the one reader (secretfile.py): a key others can read
    (0444) or its group can write (0660), a link or a file that is not regular is refused
    before a byte is sent; group read (0640, 0440 as init writes it) is allowed."""
    port, _ = gateway
    root = secrets_dir(tmp_path, "api-key", kind, mode)
    proc = run_check(port, {"BP_SECRET": str(INIT_SECRET), "BP_SECRETS_DIR": str(root),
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


@pytest.mark.parametrize("name", ["api-key", "event-router-token", "authz-broker-pep-token"])
@pytest.mark.parametrize("kind, mode, refused", MODE_CASES)
def test_launcher_reads_its_secrets_only_under_the_mode_rule(fake_app, tmp_path, name, kind,
                                                             mode, refused):
    """The launcher reads its key, its copy of the audit token and its copy of the broker's
    pep token through the real /opt/bp/lib/secret: any one under a mode, type or link the
    reader refuses stops the start with the reader's reason; at 0640 and 0440 the app
    starts with all three values."""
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
        assert (seen["env"]["API_KEYS"], seen["env"]["A2A_AUDIT_EVENT_ROUTER_TOKEN"],
                seen["env"]["AAB_PEP_TOKEN"]) == (KEY, ROUTER_TOKEN, PEP_TOKEN)
    else:
        out, _ = proc.communicate(timeout=30)
        assert proc.returncode == 1, out
        assert out.strip().splitlines()[-1] == (
            f"a2a-gateway-serve: the a2a-gateway {name} secret is not usable: "
            f"{refused.format(name=name)}"), out
    assert KEY not in out and ROUTER_TOKEN not in out and PEP_TOKEN not in out


# --- the way in: the front door's route --------------------------------------------

# The gateway's routes that check X-API-Key themselves (src/main.py, src/adapters/
# mcp_bridge.py at v1.2.15). Its key-free routes, /health and /.well-known/agent.json,
# are not among them: until Milestone 3's login, nothing of the gateway may answer on the
# published port without the key (review finding 2).
KEYED_PATHS = ["/api/a2a-gateway/api/v1/agents", "/api/a2a-gateway/api/v1/agents/*/invoke",
               "/api/a2a-gateway/api/v1/jobs/*", "/api/a2a-gateway/mcp"]


def a2a_route(text: str) -> list[str]:
    """The Caddyfile's a2a-gateway route: its matcher line and the block that uses it."""
    start = text.index("\t\t@a2a_keyed path ")
    return [ln.strip() for ln in text[start:text.index("\n\t\t}\n", start)].splitlines()]


def test_caddy_routes_only_the_key_checked_gateway_api_and_only_with_a_key():
    """/api/a2a-gateway/ reaches the gateway, through its own container's stack-gateway relay
    (a2a-gateway:8180) with the prefix stripped, only for the routes that check the key
    themselves, and only when the request carries an X-API-Key header at all: without one
    Caddy answers 401
    itself. Caddy never compares, rewrites or logs the value (the gateway checks it).
    Task 3.1: before any of that Caddy asks the home app's /auth/ready, so nothing of the
    gateway answers until setup is complete; and every other path under the prefix, /health
    and the agent card included, has no route of its own any more: it falls to the site's
    last statements, the /auth/check question and then 404, like any path that does not
    exist. The home app's light reads the gateway's health server-side through
    a2a-gateway:8099 (/healthz/services), never through this route."""
    text = CADDYFILE.read_text()
    code = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
    assert "handle_path /api/a2a-gateway/*" not in text, "the whole gateway is published"
    lines = a2a_route(text)
    assert lines[0].split()[2:] == KEYED_PATHS
    assert lines[1:] == [
        "route @a2a_keyed {",
        "forward_auth bphome:8180 {",
        "uri /auth/ready",
        "header_up X-Bp-Client-Ip {remote_host}",
        "}",
        "@a2a_no_key not header X-API-Key *",
        'respond @a2a_no_key "missing X-API-Key" 401',
        "uri strip_prefix /api/a2a-gateway",
        "reverse_proxy a2a-gateway:8180 {",
        "header_up -Cookie",
        "}",
    ], lines
    # The only statements that name the gateway's prefix or its container are this route's.
    assert [ln.strip() for ln in code.splitlines() if "a2a-gateway" in ln] == [
        lines[0], "uri strip_prefix /api/a2a-gateway", "reverse_proxy a2a-gateway:8180 {"]
    # The route comes before the site's last question and its catch-all 404.
    assert code.index("@a2a_keyed path") < code.index("uri /auth/check") \
        < code.rindex('respond "Not found" 404')
    assert not re.search(r"^\s*log\b", text, re.M), "an access log would hold request headers"
    assert "/health" not in " ".join(lines) and "agent.json" not in " ".join(lines)


def test_the_home_app_never_reads_the_gateway_through_the_front_door():
    probes = (Path(__file__).resolve().parents[2] / "home" / "bphome" / "probes.py").read_text()
    assert "/api/a2a-gateway" not in probes
    # Plan Revision 8, call 6: each service container's light reads its own gateway, on the
    # container's compose name and :8099.
    assert re.search(r"^def gateway_target\(service: str\) -> tuple\[str, int\]:\n(?:    .*\n)*?"
                     r"    return service, GATEWAY_HEALTH_PORT$", probes, re.M)
    assert re.search(r"^GATEWAY_HEALTH_PORT = 8099$", probes, re.M)
