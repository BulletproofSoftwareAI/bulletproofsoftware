"""metrics-engine on the -python-services image (Task 2.5), offline on loopback.

- its data/check against a fake metrics-engine and a fake event-router: green only when
  the service answers, enforces its token and reads its store, and its copy of the
  router's token is accepted; exit 2 (amber) with degraded text when only the pull from
  event-router is broken; red with one line of reason otherwise; never a token in the
  output;
- its fixed destinations (step A review 5): the check, the launcher and the component's
  pull send a token only to constants (127.0.0.1:8086, event-router:8180); with the old
  address or a proxy variable pointing at a mimic listener, the mimic receives nothing;
- the front door's route to metrics-engine's own container, through its gateway's relay
  :8180 (plan Revision 8), except its own page;
- its launcher's preparation: both secrets through the secret helper (so a missing,
  malformed or placeholder value stops the start), the API token in the process's own
  environment only, and the variables it must never pass on;
- the one secret reader (step A review 4): the check, the launcher and the component's
  pull from event-router (its router token, read again on every sync) read through the
  real /opt/bp/lib/secret, so a secret under a mode, type or link the reader refuses is
  never used; the component's own plain read of EVENT_ROUTER_TOKEN_FILE never runs;
- its relay probe (data/probe, step A review 1) and the real stack-gateway's one verdict
  (review 4): green only when the relay reaches metrics-engine's own /health;
- its service directory (plan Revision 8: /opt/bp/services/metrics-engine, no s6), its row
  in the image's uid table and the tables it relies on.
The same scripts run in the image; tests/container/test_metrics_engine.py covers them there.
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
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ROOTFS = REPO_ROOT / "images" / "python-services" / "rootfs"
SERVICE = ROOTFS / "opt" / "bp" / "services" / "metrics-engine"
SERVICES_TABLE = ROOTFS / "opt" / "bp" / "etc" / "services"
CHECK = SERVICE / "data" / "check"
LAUNCHER = ROOTFS / "opt" / "bp" / "libexec" / "metrics-engine-serve"
CADDYFILE = REPO_ROOT / "images" / "front" / "rootfs" / "etc" / "caddy" / "Caddyfile"
ETC = REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "etc"
TOKEN = "m" * 43
ROUTER_TOKEN = "r" * 43
# metrics-engine 1.3.0's /health (app/main.py), and event-router 1.1.3's, as its data/check
# reads it: what a relay pointed at the wrong container's port would bring back.
METRICS_PRDS = ["15-outcome-measurement", "16-predictive-scaling"]
ROUTER_HEALTH = {"status": "ok", "version": "1.1.3", "taxonomy_loaded": True,
                 "routes_loaded": True, "dlq_pending": 0}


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


class Fake(http.server.BaseHTTPRequestHandler):
    behaviour: dict = {}
    seen: list = []  # the Authorization headers it was sent

    def log_message(self, *args) -> None:
        pass

    def parse_request(self) -> bool:
        ok = super().parse_request()
        if ok and self.headers.get("Authorization"):
            type(self).seen.append(self.headers["Authorization"])
        return ok

    def reply(self, status: int, body: object) -> None:
        data = (body if isinstance(body, str) else json.dumps(body)).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class FakeMetrics(Fake):
    """Answers like metrics-engine 1.3.0 (app/main.py, app/api_auth.py). With "v1" its
    /health takes the health/v1 shape (contract, name, checks) beside the older fields."""

    behaviour: dict = {}

    def do_GET(self) -> None:  # noqa: N802
        b = self.behaviour
        if self.path == "/health":
            health = {"status": b.get("status", "ok"),
                      "service": b.get("service", "metrics-engine"), "version": "1.3.0",
                      "prds": METRICS_PRDS}
            if b.get("v1"):
                health.update({"contract": "health/v1", "name": "metrics-engine",
                               "checks": [{"name": "store", "status": health["status"],
                                           "detail": "outcome store readable"}]})
            self.reply(b.get("health_status", 200), health)
        elif self.path == "/api/outcomes?period=24h":
            if b.get("no_token"):
                self.reply(503, {"detail": "API disabled: METRICS_API_TOKEN not set"})
            elif b.get("gate_off") or self.headers.get("Authorization") == \
                    f"Bearer {b.get('token', TOKEN)}":
                self.reply(200, b.get("outcomes", {
                    "completion_rate": {"metric": "completion_rate", "period": "24h",
                                        "value": 0.5, "completed": 1, "total": 2}}))
            else:
                self.reply(401, {"detail": "missing or invalid bearer token"})
        else:
            self.reply(404, {"detail": "Not Found"})


class FakeRouter(Fake):
    behaviour: dict = {}

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/events?limit=1":
            ok = self.headers.get("Authorization") == \
                f"Bearer {self.behaviour.get('token', ROUTER_TOKEN)}"
            self.reply(200 if ok else 401, {"events": [], "count": 0} if ok
                       else {"detail": "Unauthorized"})
        elif self.path == "/health":
            self.reply(200, ROUTER_HEALTH)
        else:
            self.reply(404, {"detail": "Not Found"})


def serve(handler):
    handler.behaviour = {}
    handler.seen = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture
def upstreams():
    metrics, router = serve(FakeMetrics), serve(FakeRouter)
    yield metrics.server_address[1], FakeMetrics.behaviour, router.server_address[1], \
        FakeRouter.behaviour
    for srv in (metrics, router):
        srv.shutdown()
        srv.server_close()


@pytest.fixture
def helper(tmp_path):
    """A stand-in for /opt/bp/lib/secret: answers the two metrics-engine secrets."""
    def make(api=(TOKEN, 0, ""), router=(ROUTER_TOKEN, 0, "")) -> Path:
        p = tmp_path / "secret"
        lines = ["#!/bin/sh", 'case "$1 $2" in']
        for key, (value, rc, err) in (("metrics-engine api-token", api),
                                      ("metrics-engine event-router-token", router)):
            lines.append(f"  '{key}') printf '%s\\n' '{value}'; printf '%s\\n' '{err}' >&2; "
                         f"exit {rc} ;;")
        lines += ["  *) exit 9 ;;", "esac"]
        p.write_text("\n".join(lines) + "\n")
        p.chmod(0o755)
        return p
    return make


def run_check(env: dict[str, str], script: Path = CHECK) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(script)], capture_output=True, text=True,
                          timeout=30, env={"PATH": os.environ["PATH"], **env})


# The shipped check sends its two tokens only to fixed destinations (step A review 5,
# finding 1): its API token to metrics-engine on this container's 127.0.0.1:8086
# (ENDPOINT), its copy of event-router's token to event-router's gateway relay,
# event-router:8180 (ROUTER_ENDPOINT, a compose name and port). Nothing in the environment
# can move either. The tests reach their fakes through a copy of the check whose two
# endpoint lines name the fakes (step A's router_check_at). The image never ships a copy.
SHIPPED_ENDPOINT = 'ENDPOINT = ("127.0.0.1", 8086)\n'
SHIPPED_ROUTER_ENDPOINT = 'ROUTER_ENDPOINT = ("event-router", 8180)\n'


def check_at(tmp_path: Path, engine_port: int, router_port: int) -> Path:
    """A test copy of the shipped check: metrics-engine at 127.0.0.1:<engine_port>,
    event-router at 127.0.0.1:<router_port>."""
    text = CHECK.read_text()
    assert text.count(SHIPPED_ENDPOINT) == 1, "the check's fixed endpoint line moved"
    assert text.count(SHIPPED_ROUTER_ENDPOINT) == 1, "the check's fixed router endpoint moved"
    text = text.replace(SHIPPED_ENDPOINT, f'ENDPOINT = ("127.0.0.1", {engine_port})\n')
    text = text.replace(SHIPPED_ROUTER_ENDPOINT,
                        f'ROUTER_ENDPOINT = ("127.0.0.1", {router_port})\n')
    dest = tmp_path / f"check-{engine_port}-{router_port}"
    dest.write_text(text)
    dest.chmod(0o755)
    return dest


def at(tmp_path: Path, upstreams) -> Path:
    """The check copy that asks the two fakes."""
    mport, _, rport, _ = upstreams
    return check_at(tmp_path, mport, rport)


def check_env(helper_path: Path) -> dict[str, str]:
    return {"BP_SECRET": str(helper_path)}


# --- data/check ---------------------------------------------------------------------


def test_check_green_only_when_everything_works(upstreams, helper, tmp_path):
    proc = run_check(check_env(helper()), at(tmp_path, upstreams))
    assert (proc.returncode, proc.stdout) == (
        0, "metrics-engine: ok: version 1.3.0, token enforced, outcomes readable (2 tasks "
           "finished in 24 h), pulling from event-router\n")
    assert TOKEN not in proc.stdout + proc.stderr and ROUTER_TOKEN not in proc.stdout + proc.stderr


def test_check_green_with_a_health_v1_body(upstreams, helper, tmp_path):
    _, b, _, _ = upstreams
    b["v1"] = True
    proc = run_check(check_env(helper()), at(tmp_path, upstreams))
    assert (proc.returncode, proc.stdout) == (
        0, "metrics-engine: ok: version 1.3.0, token enforced, outcomes readable (2 tasks "
           "finished in 24 h), pulling from event-router\n")
    assert TOKEN not in proc.stdout + proc.stderr and ROUTER_TOKEN not in proc.stdout + proc.stderr


@pytest.mark.parametrize("behaviour, needle", [
    ({"health_status": 500}, "GET /health answered 500"),
    ({"status": "degraded"}, "GET /health reports status 'degraded'"),
    # health/v1: degraded answers 200, down 503; neither is healthy
    ({"v1": True, "status": "degraded"}, "GET /health reports status 'degraded'"),
    ({"v1": True, "status": "down", "health_status": 503}, "GET /health answered 503"),
    ({"v1": True, "status": "down"}, "GET /health reports status 'down'"),
    # whole-branch review 2, finding 2: a service name prints only when it is one of the
    # stack's (event-router's /health has none)
    ({"service": "runtime-security"}, "GET /health is not metrics-engine's (service 'runtime-security')"),
    ({"service": "event-router"}, "GET /health is not metrics-engine's (service unknown)"),
    ({"gate_off": True}, "the token gate is off: GET /api/outcomes without a token answered 200"),
    ({"no_token": True}, "the service runs without its API token (GET /api/outcomes answered "
                         "503)"),
    ({"token": "x" * 43}, "GET /api/outcomes with the token answered 401"),
    ({"outcomes": {"completion_rate": "none"}}, "GET /api/outcomes did not return the outcome "
                                                "metrics"),
    ({"outcomes": "not json"}, "GET /api/outcomes did not return the outcome metrics"),
])
def test_check_red_with_a_reason(upstreams, helper, tmp_path, behaviour, needle):
    _, b, _, _ = upstreams
    b.update(behaviour)
    proc = run_check(check_env(helper()), at(tmp_path, upstreams))
    assert (proc.returncode, proc.stdout) == (1, f"metrics-engine: {needle}\n")
    assert TOKEN not in proc.stdout + proc.stderr


def test_check_reports_degraded_with_exit_2_when_only_the_pull_is_broken(upstreams, helper,
                                                                              tmp_path):
    """metrics-engine still serves its numbers but cannot pull new events. That is
    degraded: the health contract's exit 2, which the gateway reports as amber. (Review of
    this branch: an exit of 0 left the light green while nothing new was counted.)"""
    mport, _, _, router = upstreams
    router["token"] = "y" * 43
    proc = run_check(check_env(helper()), at(tmp_path, upstreams))
    assert (proc.returncode, proc.stdout) == (
        2, "metrics-engine: degraded: version 1.3.0 serves its outcomes but cannot pull events: "
           "event-router refused metrics-engine's copy of its token (HTTP 401)\n")
    proc = run_check(check_env(helper()), check_at(tmp_path, mport, free_port()))
    assert (proc.returncode, proc.stdout) == (
        2, "metrics-engine: degraded: version 1.3.0 serves its outcomes but cannot pull events: "
           "event-router is not reachable (ConnectionRefusedError)\n")
    assert ROUTER_TOKEN not in proc.stdout + proc.stderr


def test_check_exits_2_only_for_the_broken_pull():
    """Amber has one cause in this check: the degraded branch."""
    text = CHECK.read_text()
    assert text.count("return 2") == 1 and "exit(2)" not in text
    assert text.index("if degraded:") < text.index("return 2")


def test_check_red_when_a_secret_is_not_usable_or_the_service_is_down(upstreams, helper,
                                                                      tmp_path):
    mport, _, rport, _ = upstreams
    env = check_env(helper(api=("changeme", 3, "secret: placeholder secret refused: "
                                               "metrics-engine/api-token")))
    proc = run_check(env, at(tmp_path, upstreams))
    assert (proc.returncode, proc.stdout) == (
        1, "metrics-engine: the API token is not usable: secret: placeholder secret refused: "
           "metrics-engine/api-token\n")
    env = check_env(helper(router=("", 4, "secret: secret metrics-engine/"
                                          "event-router-token is absent")))
    proc = run_check(env, at(tmp_path, upstreams))
    assert (proc.returncode, proc.stdout) == (
        1, "metrics-engine: its copy of event-router's token is not usable: secret: secret "
           "metrics-engine/event-router-token is absent\n")
    proc = run_check(check_env(helper()), check_at(tmp_path, free_port(), rport))
    assert proc.returncode == 1
    assert proc.stdout.startswith("metrics-engine: GET /health failed: ConnectionRefusedError"), \
        proc.stdout


class Mimic(Fake):
    """Another loopback listener that answers like metrics-engine (its /health, the 401
    without a credential and 200 with any) and like event-router's GET /events (200 with
    any credential), so any check or pull pointed at it would hand it a token. It records
    every request it receives, with the credential it carried."""

    requests: list = []

    def parse_request(self) -> bool:
        ok = super().parse_request()
        if ok:
            type(self).requests.append((self.path, self.headers.get("Authorization")))
        return ok

    def do_GET(self) -> None:  # noqa: N802
        auth = self.headers.get("Authorization")
        if self.path == "/health":
            self.reply(200, {"status": "ok", "service": "metrics-engine", "version": "1.3.0",
                             "prds": METRICS_PRDS})
        elif self.path.startswith("/api/outcomes"):
            self.reply(200 if auth else 401, {"completion_rate": {"total": 0}} if auth
                       else {"detail": "missing or invalid bearer token"})
        elif self.path.startswith("/events"):
            self.reply(200 if auth else 401, {"events": [], "count": 0} if auth
                       else {"detail": "Unauthorized"})
        else:
            self.reply(404, {"detail": "Not Found"})


@pytest.fixture
def mimic():
    Mimic.requests = []
    srv = serve(Mimic)
    yield srv.server_address[1], Mimic.requests
    srv.shutdown()
    srv.server_close()


def old_variables(port: int) -> dict[str, str]:
    """Every variable that once chose, or could choose, where the check, the launcher or
    the component sends a credential, each pointed at ``port`` on loopback."""
    url = f"http://127.0.0.1:{port}"
    return {"BP_METRICS_ENGINE_URL": url, "BP_METRICS_ENGINE_HOST": "127.0.0.1",
            "BP_METRICS_ENGINE_PORT": str(port), "BP_EVENT_ROUTER_URL": url,
            "EVENT_ROUTER_URL": url, "http_proxy": url, "HTTP_PROXY": url, "ALL_PROXY": url}


OLD_VARIABLES = sorted(old_variables(1))


@pytest.mark.parametrize("names", [[name] for name in OLD_VARIABLES] + [OLD_VARIABLES],
                         ids=OLD_VARIABLES + ["all at once"])
def test_check_sends_nothing_to_a_listener_an_old_variable_names(mimic, helper, names):
    """Step A review 5, finding 1, for metrics-engine: the SHIPPED check, with the old
    variables (or a proxy variable) pointing at another loopback listener that mimics
    metrics-engine and event-router, sends that listener nothing, so no token: its
    destinations are the constants 127.0.0.1:8086 and event-router:8180."""
    port, requests = mimic
    env = {name: value for name, value in old_variables(port).items() if name in names}
    proc = run_check({**env, **check_env(helper())})
    assert requests == [], f"the check sent another listener {len(requests)} requests"
    assert f":{port}" not in proc.stdout, proc.stdout
    out = proc.stdout + proc.stderr
    assert TOKEN not in out and ROUTER_TOKEN not in out


def test_check_sends_the_router_token_only_to_its_router_endpoint(upstreams, mimic, helper,
                                                                 tmp_path):
    """The same with the check passing its own service and reaching the pull: with every
    old variable at the mimic, metrics-engine's API token goes only to ENDPOINT, the
    router's token only to ROUTER_ENDPOINT (here a closed port: degraded, not reachable),
    and the mimic receives nothing."""
    mport, _, _, _ = upstreams
    port, requests = mimic
    proc = run_check({**old_variables(port), **check_env(helper())},
                     check_at(tmp_path, mport, free_port()))
    assert requests == [], f"the check sent another listener {len(requests)} requests"
    assert (proc.returncode, proc.stdout) == (
        2, "metrics-engine: degraded: version 1.3.0 serves its outcomes but cannot pull events: "
           "event-router is not reachable (ConnectionRefusedError)\n")
    assert FakeMetrics.seen == [f"Bearer {TOKEN}"]


def env_reads(text: str) -> list[str]:
    """Every environment variable a Python script reads by name: os.environ[...] or
    .get(...) on os.environ or on the mapping the launcher passes around (env)."""
    return sorted(set(re.findall(
        r"(?:os\.environ|\benv)(?:\.get\(|\.pop\(|\[)\s*[\"']([A-Za-z0-9_]+)[\"']\s*[,)\]]"
        r"(?!\s*=[^=])", text)))


def test_check_and_launcher_have_fixed_endpoints():
    """Finding 1, by construction. The check's two destinations are one constant line each;
    the launcher binds the same ENDPOINT and gives the component event-router's address
    from the same ROUTER_ENDPOINT; neither reads a variable that could move either. The
    check reads only BP_SECRET (where the secret helper is) and BP_CHECK_REQUEST_TIMEOUT;
    the launcher only BP_SECRET; the run script sets no address at all."""
    check = CHECK.read_text()
    assert check.count(SHIPPED_ENDPOINT) == 1 and check.count(SHIPPED_ROUTER_ENDPOINT) == 1
    assert env_reads(check) == ["BP_CHECK_REQUEST_TIMEOUT", "BP_SECRET"], env_reads(check)
    for name in ("getenv", "urlsplit", "BP_METRICS_ENGINE_URL", "BP_EVENT_ROUTER_URL"):
        assert name not in check, name
    serve = LAUNCHER.read_text()
    assert serve.count(SHIPPED_ENDPOINT) == 1, "the launcher does not bind the endpoint"
    assert serve.count(SHIPPED_ROUTER_ENDPOINT) == 1
    assert env_reads(serve) == ["BP_SECRET"], env_reads(serve)
    for name in ("getenv", "BP_METRICS_ENGINE_HOST", "BP_METRICS_ENGINE_PORT"):
        assert name not in serve, name
    assert "host=ENDPOINT[0], port=ENDPOINT[1]" in serve
    assert 'ROUTER_URL = f"http://{ROUTER_ENDPOINT[0]}:{ROUTER_ENDPOINT[1]}"' in serve
    assert 'env["EVENT_ROUTER_URL"] = ROUTER_URL' in serve
    run = (SERVICE / "run").read_text()
    assert not re.search(r"(?m)^\s*[A-Za-z0-9_]*(URL|HOST|PORT|proxy|PROXY)=", run), run


def test_launcher_gives_the_component_event_router_s_fixed_address(helper, mimic):
    """The component (metrics-engine 1.3.0) takes its event-router address from
    EVENT_ROUTER_URL (app/config.py, read once at import) and sends its copy of the
    router's token there from httpx, which also honours the *_proxy variables. The
    launcher sets EVENT_ROUTER_URL from ROUTER_ENDPOINT whatever it was given, and removes
    every *_proxy variable, before the app is imported."""
    mod = load_launcher()
    port, _ = mimic
    env = {**check_env(helper()), **old_variables(port), "https_proxy": "http://127.0.0.1:9",
           "no_proxy": "", "Http_Proxy": "http://127.0.0.1:9"}
    assert mod.prepare(env) == 0
    assert env["EVENT_ROUTER_URL"] == mod.ROUTER_URL == "http://event-router:8180"
    assert [name for name in env if name.lower().endswith("_proxy")] == []


HTTPX_GET = """
import sys, httpx
with httpx.Client(timeout=3, headers={"Authorization": "Bearer %s"},
                  follow_redirects=False) as client:
    try:
        client.get(sys.argv[1])
    except httpx.HTTPError as exc:
        print(type(exc).__name__)
"""


def test_the_component_s_http_client_sends_nothing_to_a_proxy_the_launcher_removed(helper,
                                                                                   mimic):
    """What the proxy removal is for, with the real httpx (the component's client, with its
    settings: trust_env on): given http_proxy at the mimic, httpx hands the mimic the pull's
    request for event-router:8180 with the router's token (the negative control); with the
    environment the launcher prepared, the same request goes to its own destination (which
    does not resolve here) and the mimic receives nothing."""
    pytest.importorskip("httpx")
    mod = load_launcher()
    port, requests = mimic
    pull = f"{mod.ROUTER_URL}/events?limit=1"
    code = HTTPX_GET % ROUTER_TOKEN
    given = {"PATH": os.environ["PATH"], "http_proxy": f"http://127.0.0.1:{port}"}
    subprocess.run([sys.executable, "-I", "-c", code, pull], env=given, check=True,
                   capture_output=True, timeout=30)
    assert requests == [(pull, f"Bearer {ROUTER_TOKEN}")], requests
    requests.clear()
    prepared = {**given, **check_env(helper())}
    assert mod.prepare(prepared) == 0
    prepared = {k: v for k, v in prepared.items() if k in ("PATH", "http_proxy")}
    assert prepared == {"PATH": os.environ["PATH"]}
    subprocess.run([sys.executable, "-I", "-c", code, pull], env=prepared, check=True,
                   capture_output=True, text=True, timeout=30)
    assert requests == [], f"the proxy received {len(requests)} requests"


def test_nothing_it_ships_reads_event_router_s_directory_or_port():
    """Call 5: one /secrets/<own> per container, so metrics-engine reads only its own copy of
    the router token; call 3: event-router's 8085 is that container's loopback."""
    for path in (SERVICE / "run", CHECK, LAUNCHER):
        text = path.read_text()
        assert "/secrets/event-router" not in text, path
        assert ":8085" not in text, path


# --- the front door's route -----------------------------------------------------------


def test_caddy_routes_the_metrics_engine_api_through_its_relay_but_not_its_page():
    """/api/metrics-engine/* reaches metrics-engine with the prefix stripped, through its own
    container's gateway relay, metrics-engine:8180 (plan Revision 8: the container's only
    listener on the network; compose relays it to 127.0.0.1:8086). Caddy adds and relaxes
    nothing: metrics-engine enforces its own bearer token. Its root page is the one route
    Caddy answers itself (404): it loads Chart.js from a CDN. Since the merge of Milestone 3
    the route first asks the home app (nothing is relayed before setup) and drops the
    browser's Cookie, as every service route does; since the owner's ruling of 2026-11-19 it
    asks /auth/check, so a request needs the admin's session (302 /login without one) and
    then metrics-engine's token."""
    text = CADDYFILE.read_text()
    m = re.search(r"^\t\t@metrics_engine path /api/metrics-engine/\*\n"
                  r"\t\troute @metrics_engine \{\n"
                  r"\t\t\tforward_auth bphome:8180 \{\n\t\t\t\turi /auth/check\n"
                  r"\t\t\t\theader_up X-Bp-Client-Ip \{remote_host\}\n\t\t\t\}\n"
                  r"\t\t\turi strip_prefix /api/metrics-engine\n"
                  r"\t\t\t@metrics_ui path /\n"
                  r"\t\t\trespond @metrics_ui \"Not found\" 404\n"
                  r"\t\t\treverse_proxy metrics-engine:8180 \{\n\t\t\t\theader_up -Cookie\n"
                  r"\t\t\t\}\n\t\t\}$", text, re.M)
    assert m, "no /api/metrics-engine/* route to metrics-engine:8180 in the Caddyfile"
    assert "Authorization" not in m.group(0)
    assert text.count("metrics-engine:8180") == 1


# --- the launcher --------------------------------------------------------------------


def load_launcher():
    loader = importlib.machinery.SourceFileLoader("metrics_engine_serve", str(LAUNCHER))
    spec = importlib.util.spec_from_loader("metrics_engine_serve", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_launcher_prepares_the_environment(helper, tmp_path, capsys):
    mod = load_launcher()
    env = {"BP_SECRET": str(helper()), "BP_SECRETS_DIR": str(tmp_path / "secrets"),
           "EVENT_ROUTER_TOKEN": "from-the-parent", "METRICS_BACKFILL_HMAC_SECRET": "x" * 43,
           "EVENT_ROUTER_TOKEN_FILE": "/elsewhere"}
    assert mod.prepare(env) == 0
    assert env["METRICS_API_TOKEN"] == TOKEN
    # The component is never pointed at a token file it would open itself (step A review 4:
    # the one reader); its router token comes through install_router_token. A token in the
    # environment would win over that; the backfill stays off.
    assert "EVENT_ROUTER_TOKEN_FILE" not in env
    assert "EVENT_ROUTER_TOKEN" not in env and "METRICS_BACKFILL_HMAC_SECRET" not in env
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err and ROUTER_TOKEN not in out.out + out.err


@pytest.mark.parametrize("which, needle", [
    ("api", "metrics-engine-serve: the API token is not usable: secret: placeholder secret "
            "refused: metrics-engine/api-token"),
    ("router", "metrics-engine-serve: its copy of event-router's token is not usable: secret: "
               "placeholder secret refused: metrics-engine/event-router-token"),
])
def test_launcher_refuses_to_start_on_an_unusable_secret(helper, tmp_path, capsys, which, needle):
    mod = load_launcher()
    bad = ("changeme", 3, f"secret: placeholder secret refused: metrics-engine/"
                          f"{'api-token' if which == 'api' else 'event-router-token'}")
    path = helper(**{which: bad})
    env = {"BP_SECRET": str(path), "BP_SECRETS_DIR": str(tmp_path)}
    assert mod.prepare(env) == 1
    assert "METRICS_API_TOKEN" not in env
    err = capsys.readouterr().err
    assert needle in err and TOKEN not in err


def test_launcher_reads_the_api_token_only_into_its_own_process():
    """The component reads METRICS_API_TOKEN from os.environ on every request
    (app/api_auth.py), so it stays set inside the process; it is never in the
    environment the process was started with, and the app starts no child process."""
    text = LAUNCHER.read_text()
    assert text.startswith("#!/opt/bp/metrics-engine/venv/bin/python3 -I\n")
    assert os.access(LAUNCHER, os.X_OK)
    assert "host=ENDPOINT[0], port=ENDPOINT[1]" in text
    assert "proxy_headers=False" in text and "server_header=False" in text
    assert "subprocess.run([helper, \"metrics-engine\", name]" in text


# --- the service directory (plan Revision 8, call 1) -----------------------------------


def test_the_service_directory_has_its_run_and_check_and_its_own_uid():
    """stack-gateway starts /opt/bp/services/metrics-engine/run as its one child; the
    directory holds run, data/check and data/probe (step A's relay probe) only (no s6 type,
    dependencies or bundle), and the image's uid table gives metrics-engine its own user,
    7103 (call 2)."""
    assert sorted(str(p.relative_to(SERVICE)) for p in SERVICE.rglob("*")) == [
        "data", "data/check", "data/probe", "run"]
    assert not (ROOTFS / "etc" / "s6-overlay").exists()
    rows = [line.split() for line in SERVICES_TABLE.read_text().splitlines()
            if line.strip() and not line.startswith("#")]
    assert ["metrics-engine", "7103"] in rows
    run = (SERVICE / "run").read_text()
    assert run.startswith("#!/bin/sh\n") and os.access(SERVICE / "run", os.X_OK)
    # Plan Revision 8: event-router is another container; its gateway relays :8180 to it
    # (its 127.0.0.1:8085 is that container's own loopback). The launcher, not the run
    # script, gives the component that address, from its ROUTER_ENDPOINT (step A review 5).
    for line in ("SQLITE_PATH=/data/metrics-engine/metrics.sqlite",
                 "exec /opt/bp/libexec/metrics-engine-serve"):
        assert line in run.splitlines(), line
    assert "EVENT_ROUTER_URL" not in run
    # Only names and paths: no value, and no token variable at all.
    assert "TOKEN" not in run and "SECRET" not in run
    assert CHECK.read_text().startswith("#!/usr/bin/python3 -I\n") and os.access(CHECK, os.X_OK)


def test_the_secrets_it_reads_are_written_by_init():
    def rows(name: str) -> list[list[str]]:
        return [line.split() for line in (ETC / name).read_text().splitlines()
                if line.strip() and not line.lstrip().startswith("#")]
    assert ["metrics-engine", "api-token"] in rows("secrets")
    # secret --copy event-router token metrics-engine writes metrics-engine/event-router-token.
    assert ["event-router", "token", "metrics-engine"] in rows("shared-secrets")
    for script in (LAUNCHER, CHECK):
        text = script.read_text()
        assert '"api-token"' in text and '"event-router-token"' in text, script


# --- the relay probe and the one verdict (plan Revision 8, step A reviews 1 and 4) -------

PROBE = SERVICE / "data" / "probe"
GATEWAY = ROOTFS / "opt" / "bp" / "libexec" / "stack-gateway"
ROUTER_PROBE = ROOTFS / "opt" / "bp" / "services" / "event-router" / "data" / "probe"
MARKER = "15-outcome-measurement"


def load_gateway():
    loader = importlib.machinery.SourceFileLoader("stack_gateway_metrics", str(GATEWAY))
    spec = importlib.util.spec_from_loader("stack_gateway_metrics", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_relay_probe_asks_metrics_engine_s_own_health():
    """The gateway's verdict sends GET /health through the relay and is green only on 200
    with 15-outcome-measurement in the body: the first of the PRDs metrics-engine's
    token-free /health lists (app/main.py), not a word of event-router's /health nor one
    every /health holds. Its data/check reads the same /health (status and service)."""
    mod = load_gateway()
    probe = mod.read_probe(PROBE)
    assert probe == mod.Probe("/health", (200,), MARKER)
    assert probe.contains != mod.read_probe(ROUTER_PROBE).contains
    assert probe.contains not in json.dumps(ROUTER_HEALTH)
    assert MARKER in METRICS_PRDS
    assert 'health.get("service") != "metrics-engine"' in CHECK.read_text()


def health_get(port: int, path: str) -> tuple[int, str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        return resp.status, resp.read().decode()
    finally:
        conn.close()


@pytest.fixture
def metrics_verdict(tmp_path):
    """verdict(target) -> (relay port, /healthz status, its text, the /healthz/services
    entry): the real stack-gateway runs metrics-engine with the image's own data/probe (a
    child that sleeps and a data/check that passes, so the relay alone decides), relaying
    to 127.0.0.1:<target>."""
    procs: list[subprocess.Popen] = []

    def verdict(target: int) -> tuple[int, int, str, dict]:
        services = tmp_path / f"services-{len(procs)}"
        data = services / "metrics-engine" / "data"
        data.mkdir(parents=True)
        (data / "probe").write_text(PROBE.read_text())
        for path, body in ((services / "metrics-engine" / "run", "exec sleep 600"),
                           (data / "check", "echo 'metrics-engine: ok: fine'")):
            path.write_text(f"#!/bin/sh\n{body}\n")
            path.chmod(0o755)
        relay, health = free_port(), free_port()
        env = {"PATH": os.environ["PATH"], "BP_SERVICE": "metrics-engine",
               "BP_GATEWAY_FORWARD": f"{relay}:{target}", "BP_GATEWAY_HEALTH": str(health),
               "BP_GATEWAY_LISTEN": "127.0.0.1", "BP_GATEWAY_ALLOW": "front.invalid",
               "BP_SERVICES_DIR": str(services), "BP_GATEWAY_SETTLE": "0"}
        log = tmp_path / f"gateway-{len(procs)}.log"
        with log.open("w") as err:
            proc = subprocess.Popen([sys.executable, "-I", str(GATEWAY)], env=env, stderr=err,
                                    stdout=subprocess.DEVNULL)
        procs.append(proc)
        deadline = time.monotonic() + 15
        while "started metrics-engine (pid" not in log.read_text():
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


def test_verdict_green_only_when_the_relay_reaches_metrics_engine(metrics_verdict, upstreams):
    """Step A review 4: the gateway's verdict is the one health judge. With the relay on
    metrics-engine (the fake engine's /health) it is green; with the relay on event-router's
    /health or on nothing, it is red, though metrics-engine's own check passes."""
    mport, _, rport, _ = upstreams
    relay, status, text, entry = metrics_verdict(mport)
    assert (status, entry["state"]) == (200, "green"), (text, entry)
    assert text == (f"stack-gateway: ok: metrics-engine: metrics-engine: ok: fine; relay "
                    f":{relay} reaches metrics-engine (GET /health: HTTP 200, {MARKER})\n"), text
    relay, status, text, entry = metrics_verdict(rport)
    assert (status, entry["state"]) == (503, "red"), (text, entry)
    assert entry["reason"] == (
        f"stack-gateway: the relay :{relay} does not reach metrics-engine: GET /health "
        f"answered HTTP 200, but the answer does not hold {MARKER} (is BP_GATEWAY_FORWARD's "
        f"target metrics-engine's port?)"), entry
    relay, status, text, entry = metrics_verdict(free_port())
    assert (status, entry["state"]) == (503, "red"), (text, entry)
    assert entry["reason"].startswith(f"stack-gateway: the relay on 127.0.0.1:{relay} gave no "
                                      f"HTTP answer to GET /health"), entry


# --- the one secret reader (plan Revision 8, step A review 4) ----------------------------

INIT_OPT = REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp"
INIT_SECRET = INIT_OPT / "lib" / "secret"
PLACEHOLDERS = INIT_OPT / "etc" / "placeholders.txt"
COMPONENT_SCRIPT = REPO_ROOT / "build" / "components" / "metrics-engine.sh"
LABELS = {"api-token": "the API token", "event-router-token": "its copy of event-router's token"}
MODE_CASES = [
    ("file", 0o444, "secret: secret metrics-engine/{name} can be read or written by others "
                    "(mode 0444); refused"),
    ("file", 0o660, "secret: secret metrics-engine/{name} can be written by its group "
                    "(mode 0660); refused"),
    ("link", 0o440, "secret: secret metrics-engine/{name} is a symbolic link; refused"),
    ("fifo", 0o440, "secret: secret metrics-engine/{name} is not a regular file"),
    ("file", 0o640, None),
    ("file", 0o440, None),
]


def secrets_dir(tmp_path: Path, odd: str | None = None, kind: str = "file",
                mode: int = 0o440) -> Path:
    """/secrets as init leaves it for metrics-engine (both files 0440), except ``odd``,
    which is written as ``kind`` with ``mode``. Returns the root for BP_SECRETS_DIR."""
    root = tmp_path / "secrets"
    d = root / "metrics-engine"
    d.mkdir(parents=True)
    d.chmod(0o750)
    for name, value in (("api-token", TOKEN), ("event-router-token", ROUTER_TOKEN)):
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


def reader_env(root: Path) -> dict[str, str]:
    return {"PATH": os.environ["PATH"], "BP_SECRET": str(INIT_SECRET),
            "BP_SECRETS_DIR": str(root), "BP_PLACEHOLDERS": str(PLACEHOLDERS)}


@pytest.mark.parametrize("name", ["api-token", "event-router-token"])
@pytest.mark.parametrize("kind, mode, refused", MODE_CASES)
def test_check_sends_its_tokens_only_under_the_mode_rule(upstreams, tmp_path, name, kind, mode,
                                                         refused):
    """Step A review 4, finding 2: data/check reads both tokens through the real
    /opt/bp/lib/secret, so through the one reader (secretfile.py): a token others can read
    (0444) or its group can write (0660), a link or a file that is not regular is refused
    before a byte is sent, to metrics-engine or to event-router; group read (0640, 0440 as
    init writes it) is allowed."""
    root = secrets_dir(tmp_path, name, kind, mode)
    env = {**check_env(INIT_SECRET), **reader_env(root)}
    proc = run_check(env, at(tmp_path, upstreams))
    out = proc.stdout + proc.stderr
    assert TOKEN not in out and ROUTER_TOKEN not in out
    if refused is None:
        assert proc.returncode == 0, proc.stdout
        assert proc.stdout.startswith("metrics-engine: ok: "), proc.stdout
        assert (FakeMetrics.seen[-1], FakeRouter.seen[-1]) == (
            f"Bearer {TOKEN}", f"Bearer {ROUTER_TOKEN}")
    else:
        assert (proc.returncode, proc.stdout) == (
            1, f"metrics-engine: {LABELS[name]} is not usable: {refused.format(name=name)}\n"), \
            proc.stdout
        sent = TOKEN if name == "api-token" else ROUTER_TOKEN
        assert f"Bearer {sent}" not in FakeMetrics.seen + FakeRouter.seen


@pytest.mark.parametrize("name", ["api-token", "event-router-token"])
@pytest.mark.parametrize("kind, mode, refused", MODE_CASES)
def test_launcher_reads_both_secrets_only_under_the_mode_rule(tmp_path, capsys, name, kind,
                                                              mode, refused):
    """The launcher reads its API token and its copy of event-router's token through the
    real /opt/bp/lib/secret: either one under a mode, type or link the reader refuses stops
    the start with the reader's reason; at 0640 and 0440 it prepares the app."""
    mod = load_launcher()
    env = reader_env(secrets_dir(tmp_path, name, kind, mode))
    if refused is None:
        assert mod.prepare(env) == 0
        assert env["METRICS_API_TOKEN"] == TOKEN
    else:
        assert mod.prepare(env) == 1
        assert "METRICS_API_TOKEN" not in env
        assert capsys.readouterr().err.strip().splitlines()[-1] == (
            f"metrics-engine-serve: {LABELS[name]} is not usable: {refused.format(name=name)}")
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err and ROUTER_TOKEN not in out.out + out.err


def test_check_and_launcher_refuse_a_link_above_their_secrets(upstreams, tmp_path, capsys):
    """Step A review 5, finding 2, for metrics-engine: with the secrets root reached through
    a link above it (BP_SECRETS_DIR=<tmp>/linked/secrets, <tmp>/linked -> <tmp>/real), the
    real /opt/bp/lib/secret refuses the first read, the API token, with the link's place:
    the check sends no token anywhere and the launcher does not prepare the app."""
    real = tmp_path / "real"
    real.mkdir()
    secrets_dir(real)
    (tmp_path / "linked").symlink_to(real)
    root = tmp_path / "linked" / "secrets"
    refused = (f"secret: the path of secret metrics-engine/api-token has a symbolic link or a "
               f"non-directory at {tmp_path / 'linked'}; refused")
    proc = run_check({**check_env(INIT_SECRET), **reader_env(root)}, at(tmp_path, upstreams))
    assert (proc.returncode, proc.stdout) == (
        1, f"metrics-engine: the API token is not usable: {refused}\n"), proc.stdout
    assert FakeMetrics.seen + FakeRouter.seen == [], "a token was sent"
    env = reader_env(root)
    assert load_launcher().prepare(env) == 1
    assert "METRICS_API_TOKEN" not in env
    err = capsys.readouterr().err
    assert err.strip().splitlines()[-1] == f"metrics-engine-serve: the API token is not usable: " \
                                           f"{refused}"
    assert TOKEN not in err and ROUTER_TOKEN not in err


class RouterAuthError(Exception):
    """Stands in for the component's app.ingest.RouterAuthError."""


def fake_ingest() -> types.SimpleNamespace:
    def own_read() -> str:
        raise AssertionError("the component's own read of EVENT_ROUTER_TOKEN_FILE ran")
    return types.SimpleNamespace(RouterAuthError=RouterAuthError, router_token=own_read)


def test_the_pull_reads_the_router_token_through_the_reader_on_every_sync(tmp_path):
    """metrics-engine 1.3.0 reads its router token on every sync (app/ingest.py
    router_token(), so a rotated copy takes effect without a restart) with a plain
    Path.read_text() of EVENT_ROUTER_TOKEN_FILE: no O_NOFOLLOW, no mode rule. The launcher
    replaces that function with a read through /opt/bp/lib/secret, at every call: a rotated
    copy is seen, and a copy the reader refuses raises the component's RouterAuthError with
    the reader's reason (so the sync fails as the component reports a refused token), never
    the value."""
    mod = load_launcher()
    root = secrets_dir(tmp_path)
    env = reader_env(root)
    assert mod.prepare(env) == 0
    ingest = fake_ingest()
    mod.install_router_token(ingest, env)
    assert ingest.router_token() == ROUTER_TOKEN
    copy = root / "metrics-engine" / "event-router-token"
    rotated = "s" * 43
    copy.chmod(0o640)
    copy.write_text(rotated + "\n")
    copy.chmod(0o440)
    assert ingest.router_token() == rotated
    for mode, reason in ((0o444, "can be read or written by others (mode 0444); refused"),
                         (0o660, "can be written by its group (mode 0660); refused")):
        copy.chmod(mode)
        with pytest.raises(RouterAuthError) as err:
            ingest.router_token()
        assert str(err.value) == (
            f"metrics-engine-serve: its copy of event-router's token is not usable: secret: "
            f"secret metrics-engine/event-router-token {reason}")
        assert rotated not in str(err.value)
    copy.unlink()
    copy.symlink_to(tmp_path / "elsewhere")
    (tmp_path / "elsewhere").write_text(rotated + "\n")
    (tmp_path / "elsewhere").chmod(0o440)
    with pytest.raises(RouterAuthError, match="is a symbolic link; refused"):
        ingest.router_token()


def test_the_per_sync_read_never_hands_the_api_token_to_the_helper(tmp_path):
    """By the first sync METRICS_API_TOKEN is in the launcher's own environment (the
    component reads it there); the helper the per-sync read starts gets an environment
    without it, so no child process ever holds the API token."""
    probe = tmp_path / "secret"
    probe.write_text("#!/bin/sh\n"
                     "if [ -n \"${METRICS_API_TOKEN+x}\" ]; then\n"
                     "  echo 'secret: the helper was given METRICS_API_TOKEN' >&2; exit 9\n"
                     "fi\n"
                     f"printf '%s\\n' '{ROUTER_TOKEN}'\n")
    probe.chmod(0o755)
    mod = load_launcher()
    env = {"PATH": os.environ["PATH"], "BP_SECRET": str(probe), "METRICS_API_TOKEN": TOKEN}
    ingest = fake_ingest()
    mod.install_router_token(ingest, env)
    assert ingest.router_token() == ROUTER_TOKEN


def test_the_launcher_installs_the_reader_before_the_app_serves():
    """main() replaces app.ingest.router_token after importing the app and before uvicorn
    runs it, and the component build fails if that function is gone or the pull no longer
    calls it (build/components/metrics-engine.sh, step 5)."""
    text = LAUNCHER.read_text()
    main = text[text.index("def main() -> int:"):]
    assert main.index("from app.main import app") < main.index("from app import ingest") < \
        main.index("install_router_token(ingest, os.environ)") < main.index("uvicorn.run(")
    assert "read_text" not in text and "open(" not in text
    script = COMPONENT_SCRIPT.read_text()
    assert "callable(app.ingest.router_token)" in script
    assert "'token = router_token()' in inspect.getsource(app.ingest.sync_from_router)" in script
