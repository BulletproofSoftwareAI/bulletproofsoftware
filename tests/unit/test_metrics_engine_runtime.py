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
  environment only, the token file path, and the two variables it must never pass on;
- its service directory (plan Revision 8: /opt/bp/services/metrics-engine, no s6), its row
  in the image's uid table and the tables it relies on.
The same scripts run in the image; tests/container/test_metrics_engine.py covers them there.
"""

from __future__ import annotations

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


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Fake(http.server.BaseHTTPRequestHandler):
    behaviour: dict = {}

    def log_message(self, *args) -> None:
        pass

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
                "version": "1.3.0", "prds": []})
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
        else:
            self.reply(404, {"detail": "Not Found"})


def serve(handler):
    handler.behaviour = {}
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
    # The component reads the router token from this file on every sync.
    assert env["EVENT_ROUTER_TOKEN_FILE"] == str(tmp_path / "secrets" / "metrics-engine" /
                                                 "event-router-token")
    # A token in the environment would win over the file; the backfill stays off.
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
    directory holds run and data/check only (no s6 type, dependencies or bundle), and the
    image's uid table gives metrics-engine its own user, 7103 (call 2)."""
    assert sorted(str(p.relative_to(SERVICE)) for p in SERVICE.rglob("*")) == [
        "data", "data/check", "run"]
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
