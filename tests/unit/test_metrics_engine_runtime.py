"""metrics-engine on the -python-services image (Task 2.5), offline on loopback.

- its data/check against a fake metrics-engine and a fake event-router: green only when
  the service answers, enforces its token and reads its store, and its copy of the
  router's token is accepted; exit 0 with degraded text when only the pull from
  event-router is broken; red with one line of reason otherwise; never a token in the
  output;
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


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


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
    """Answers like metrics-engine 1.3.0 (app/main.py, app/api_auth.py)."""

    behaviour: dict = {}

    def do_GET(self) -> None:  # noqa: N802
        b = self.behaviour
        if self.path == "/health":
            self.reply(b.get("health_status", 200), {
                "status": b.get("status", "ok"), "service": b.get("service", "metrics-engine"),
                "version": "1.3.0", "prds": METRICS_PRDS})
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


def run_check(env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(CHECK)], capture_output=True, text=True,
                          timeout=30, env={"PATH": os.environ["PATH"], **env})


def check_env(upstreams, helper_path: Path) -> dict[str, str]:
    mport, _, rport, _ = upstreams
    return {"BP_METRICS_ENGINE_URL": f"http://127.0.0.1:{mport}",
            "BP_EVENT_ROUTER_URL": f"http://127.0.0.1:{rport}", "BP_SECRET": str(helper_path)}


# --- data/check ---------------------------------------------------------------------


def test_check_green_only_when_everything_works(upstreams, helper):
    proc = run_check(check_env(upstreams, helper()))
    assert (proc.returncode, proc.stdout) == (
        0, "metrics-engine: ok: version 1.3.0, token enforced, outcomes readable (2 tasks "
           "finished in 24 h), pulling from event-router\n")
    assert TOKEN not in proc.stdout + proc.stderr and ROUTER_TOKEN not in proc.stdout + proc.stderr


@pytest.mark.parametrize("behaviour, needle", [
    ({"health_status": 500}, "GET /health answered 500"),
    ({"status": "degraded"}, "GET /health reports status 'degraded'"),
    ({"service": "event-router"}, "GET /health is not metrics-engine's (service 'event-router')"),
    ({"gate_off": True}, "the token gate is off: GET /api/outcomes without a token answered 200"),
    ({"no_token": True}, "the service runs without its API token (GET /api/outcomes answered "
                         "503)"),
    ({"token": "x" * 43}, "GET /api/outcomes with the token answered 401"),
    ({"outcomes": {"completion_rate": "none"}}, "GET /api/outcomes did not return the outcome "
                                                "metrics"),
    ({"outcomes": "not json"}, "GET /api/outcomes did not return the outcome metrics"),
])
def test_check_red_with_a_reason(upstreams, helper, behaviour, needle):
    _, b, _, _ = upstreams
    b.update(behaviour)
    proc = run_check(check_env(upstreams, helper()))
    assert (proc.returncode, proc.stdout) == (1, f"metrics-engine: {needle}\n")
    assert TOKEN not in proc.stdout + proc.stderr


def test_check_reports_degraded_text_with_exit_0_when_only_the_pull_is_broken(upstreams, helper):
    """metrics-engine still serves its numbers but cannot pull new events. That is
    degraded, reported green with the degraded text (shared-allocations: an exit of 2
    makes the container unhealthy and stops front from starting, until Task 3.5)."""
    _, _, _, router = upstreams
    router["token"] = "y" * 43
    proc = run_check(check_env(upstreams, helper()))
    assert (proc.returncode, proc.stdout) == (
        0, "metrics-engine: degraded: version 1.3.0 serves its outcomes but cannot pull events: "
           "event-router refused metrics-engine's copy of its token (HTTP 401)\n")
    env = {**check_env(upstreams, helper()), "BP_EVENT_ROUTER_URL": f"http://127.0.0.1:{free_port()}"}
    proc = run_check(env)
    assert (proc.returncode, proc.stdout) == (
        0, "metrics-engine: degraded: version 1.3.0 serves its outcomes but cannot pull events: "
           "event-router is not reachable (ConnectionRefusedError)\n")
    assert ROUTER_TOKEN not in proc.stdout + proc.stderr


def test_check_never_exits_2():
    """No path of the check returns the amber exit code (see the test above)."""
    assert "return 2" not in CHECK.read_text() and "exit(2)" not in CHECK.read_text()


def test_check_red_when_a_secret_is_not_usable_or_the_service_is_down(upstreams, helper):
    env = check_env(upstreams, helper(api=("changeme", 3, "secret: placeholder secret refused: "
                                                         "metrics-engine/api-token")))
    proc = run_check(env)
    assert (proc.returncode, proc.stdout) == (
        1, "metrics-engine: the API token is not usable: secret: placeholder secret refused: "
           "metrics-engine/api-token\n")
    env = check_env(upstreams, helper(router=("", 4, "secret: secret metrics-engine/"
                                                     "event-router-token is absent")))
    proc = run_check(env)
    assert (proc.returncode, proc.stdout) == (
        1, "metrics-engine: its copy of event-router's token is not usable: secret: secret "
           "metrics-engine/event-router-token is absent\n")
    env = {**check_env(upstreams, helper()), "BP_METRICS_ENGINE_URL": f"http://127.0.0.1:{free_port()}"}
    proc = run_check(env)
    assert proc.returncode == 1
    assert proc.stdout.startswith("metrics-engine: GET /health failed: ConnectionRefusedError"), \
        proc.stdout


@pytest.mark.parametrize("var, url, needle", [
    ("BP_METRICS_ENGINE_URL", "http://example.invalid:8086", "not http on loopback"),
    # metrics-engine is checked in its own container, on its own loopback only.
    ("BP_METRICS_ENGINE_URL", "http://event-router:8180", "not http on loopback"),
    ("BP_EVENT_ROUTER_URL", "http://example.invalid:8180", "not http on loopback or "
                                                           "event-router's gateway"),
    # event-router's gateway is its relay :8180, never another port of that container.
    ("BP_EVENT_ROUTER_URL", "http://event-router:8085", "not http on loopback or "
                                                        "event-router's gateway"),
    ("BP_EVENT_ROUTER_URL", "https://event-router:8180", "not http on loopback or "
                                                         "event-router's gateway"),
])
def test_check_refuses_a_url_elsewhere(upstreams, helper, var, url, needle):
    env = {**check_env(upstreams, helper()), var: url}
    proc = run_check(env)
    assert proc.returncode == 1 and needle in proc.stdout, proc.stdout


def load_check():
    loader = importlib.machinery.SourceFileLoader("metrics_engine_check", str(CHECK))
    spec = importlib.util.spec_from_loader("metrics_engine_check", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_check_pulls_through_event_router_s_gateway_by_default(monkeypatch):
    """Plan Revision 8: by default the check asks event-router where metrics-engine's ingest
    does, its own container's gateway relay (the run script's EVENT_ROUTER_URL), and
    metrics-engine itself on this container's loopback."""
    check = load_check()
    monkeypatch.delenv("BP_EVENT_ROUTER_URL", raising=False)
    monkeypatch.delenv("BP_METRICS_ENGINE_URL", raising=False)
    assert check.router_target(1.5) == ("event-router", 8180, 1.5)
    assert check.target("BP_METRICS_ENGINE_URL", "http://127.0.0.1:8086", 1.5) == (
        "127.0.0.1", 8086, 1.5)
    run = (SERVICE / "run").read_text()
    assert f"EVENT_ROUTER_URL={check.ROUTER_DEFAULT}" in run.splitlines()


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
    Caddy answers itself (404): it loads Chart.js from a CDN."""
    text = CADDYFILE.read_text()
    m = re.search(r"^\thandle_path /api/metrics-engine/\* \{\n\t\t@ui path /\n"
                  r"\t\trespond @ui \"Not found\" 404\n"
                  r"\t\treverse_proxy metrics-engine:8180\n\t\}$", text, re.M)
    assert m, "no /api/metrics-engine/* route to metrics-engine:8180 in the Caddyfile"
    route = text[text.index("handle_path /api/metrics-engine/*"):]
    route = route[:route.index("\n\t}\n")]
    assert "header" not in route and "Authorization" not in route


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
    assert 'host = os.environ.get("BP_METRICS_ENGINE_HOST", "127.0.0.1")' in text
    assert 'int(os.environ.get("BP_METRICS_ENGINE_PORT", "8086"))' in text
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
    # (its 127.0.0.1:8085 is that container's own loopback).
    for line in ("SQLITE_PATH=/data/metrics-engine/metrics.sqlite",
                 "EVENT_ROUTER_URL=http://event-router:8180",
                 "exec /opt/bp/libexec/metrics-engine-serve"):
        assert line in run.splitlines(), line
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
    env = {**check_env(upstreams, INIT_SECRET), **reader_env(root)}
    proc = run_check(env)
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
