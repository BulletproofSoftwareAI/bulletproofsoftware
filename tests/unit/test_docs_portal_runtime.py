"""docs-portal's runtime pieces in the -python-services image, offline on loopback (Task 2.10).

- data/check against a fake docs-portal: green only when the portal answers its health,
  refuses a request without the token and lists DOCS_ROOT with it; red with one line of
  reason otherwise; never the token;
- docs-portal-serve with a stand-in app and uvicorn: the token reaches the app at import
  only, through lib/secret, and is gone from the environment afterwards; PDF fetching is
  forced off; the portal binds 127.0.0.1:8094 and reads /work;
- the service directory /opt/bp/services/docs-portal/{run,data/check} (plan Revision 8,
  call 1): docs-portal's own container's gateway starts run as its one child and runs
  data/check for the light and the container's health check.
tests/container/test_docs_portal.py runs the same scripts in the image.
"""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOTFS = Path(__file__).resolve().parents[2] / "images" / "python-services" / "rootfs"
RC = ROOTFS / "opt" / "bp" / "services" / "docs-portal"
CHECK = RC / "data" / "check"
SERVE = ROOTFS / "opt" / "bp" / "libexec" / "docs-portal-serve"
TOKEN = "d" * 20 + "-docs-portal-EXAMPLE-0"


class FakePortal(http.server.BaseHTTPRequestHandler):
    """Answers like docs-portal v0.2.6; ``behaviour`` switches individual answers."""

    behaviour: dict = {}

    def log_message(self, *args) -> None:
        pass

    def reply(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        b = self.behaviour
        if self.path == "/healthz":
            body = json.dumps({"status": b.get("status", "ok"), "version": "0.2.6"}).encode()
            self.reply(b.get("health_status", 200), body, "application/json")
            return
        token = self.headers.get("X-Docs-Token", "")
        if not b.get("gate_off") and token != b.get("token", TOKEN):
            self.reply(401, b'{"detail":"Unauthorized"}', "application/json")
            return
        if self.path == "/":
            n = b.get("projects", 2)
            html = b.get("html", f'<!doctype html><div class="card"><h2>Projects ({n})</h2>'
                                 f'</div>').encode()
            self.reply(b.get("index_status", 200), html, b.get("ctype", "text/html; charset=utf-8"))
            return
        self.reply(404, b'{"detail":"Not Found"}', "application/json")


@pytest.fixture
def portal():
    FakePortal.behaviour = {}
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakePortal)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv.server_address[1], FakePortal.behaviour
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def helper(tmp_path):
    def make(token: str = TOKEN, rc: int = 0, stderr: str = "") -> Path:
        p = tmp_path / f"secret-{rc}"
        p.write_text(f"#!/bin/sh\n[ \"$1 $2\" = 'docs-portal token' ] || exit 9\n"
                     f"printf '%s\\n' '{token}'\nprintf '%s\\n' '{stderr}' >&2\nexit {rc}\n")
        p.chmod(0o755)
        return p
    return make


def check(port: int, helper_path: Path, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(CHECK)], capture_output=True, text=True,
                          timeout=30, env={"PATH": os.environ["PATH"],
                                           "BP_DOCS_PORTAL_URL": f"http://127.0.0.1:{port}",
                                           "BP_SECRET": str(helper_path), **env})


def test_check_green_only_when_everything_works(portal, helper):
    port, _ = portal
    proc = check(port, helper())
    assert (proc.returncode, proc.stdout) == (
        0, "docs-portal: ok: token enforced; 2 projects with documentation in /work\n")
    assert TOKEN not in proc.stdout + proc.stderr


def test_check_counts_one_project_in_the_singular(portal, helper):
    port, b = portal
    b["projects"] = 1
    assert check(port, helper()).stdout.endswith("1 project with documentation in /work\n")


@pytest.mark.parametrize("behaviour, needle", [
    ({"health_status": 500}, "docs-portal: GET /healthz answered 500"),
    ({"status": "starting"}, "docs-portal: GET /healthz reports status 'starting'"),
    ({"gate_off": True}, "docs-portal: the token gate is off: GET / without a token answered 200"),
    ({"token": "another-token-entirely-EXAMPLE"}, "docs-portal: the token was refused: GET / "
                                                  "answered 401"),
    ({"index_status": 500}, "docs-portal: GET / answered 500: the portal cannot list /work"),
    ({"ctype": "application/json"}, "docs-portal: GET / did not answer the project list"),
    ({"html": "<h2>Something else</h2>"}, "docs-portal: GET / did not answer the project list"),
])
def test_check_red_with_a_reason(portal, helper, behaviour, needle):
    port, b = portal
    b.update(behaviour)
    proc = check(port, helper())
    assert proc.returncode == 1
    assert proc.stdout.splitlines() == [needle], proc.stdout
    assert TOKEN not in proc.stdout + proc.stderr


def test_check_red_when_the_token_is_unusable_or_the_portal_down(portal, helper, tmp_path):
    port, _ = portal
    proc = check(port, helper(rc=3, stderr="secret: refused docs-portal/token: a placeholder"))
    assert (proc.returncode, proc.stdout) == (
        1, "docs-portal: the token is not usable: secret: refused docs-portal/token: a "
           "placeholder\n")
    proc = check(port, tmp_path / "no-such-helper")
    assert proc.returncode == 1 and "cannot run the secret helper" in proc.stdout
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        dead = s.getsockname()[1]
    proc = check(dead, helper())
    assert proc.returncode == 1
    assert proc.stdout.startswith("docs-portal: GET /healthz failed: ConnectionRefusedError")


@pytest.mark.parametrize("url", ["http://docs-portal:8094", "https://127.0.0.1:8094",
                                 "http://10.0.0.5:8094"])
def test_check_refuses_a_url_that_is_not_loopback_http(helper, url):
    proc = subprocess.run([sys.executable, "-I", str(CHECK)], capture_output=True, text=True,
                          timeout=30, env={"PATH": os.environ["PATH"], "BP_DOCS_PORTAL_URL": url,
                                           "BP_SECRET": str(helper())})
    assert proc.returncode == 1
    assert "refusing a portal URL that is not http on loopback" in proc.stdout


# --- the launcher -----------------------------------------------------------------------


STAND_IN_APP = '''
import json, os
SEEN = {"token": os.environ.get("DOCS_PORTAL_TOKEN"), "root": os.environ.get("DOCS_ROOT"),
        "fetch": os.environ.get("DOCS_PORTAL_PDF_FETCH")}
app = object()
'''
STAND_IN_UVICORN = '''
import json, os, sys
def run(app, **kw):
    import app as m
    out = {"seen": m.SEEN, "kw": kw, "env_token": os.environ.get("DOCS_PORTAL_TOKEN"),
           "env_fetch": os.environ.get("DOCS_PORTAL_PDF_FETCH")}
    with open(os.environ["STAND_IN_OUT"], "w") as fh:
        json.dump(out, fh)
'''


@pytest.fixture
def stand_in(tmp_path):
    root = tmp_path / "app-root"
    root.mkdir()
    (root / "app.py").write_text(STAND_IN_APP)
    (root / "uvicorn.py").write_text(STAND_IN_UVICORN)
    work = tmp_path / "work"
    work.mkdir()
    return root, work, tmp_path / "out.json"


def serve(stand_in, helper_path: Path, **env: str) -> subprocess.CompletedProcess:
    root, work, out = stand_in
    base = {"PATH": os.environ["PATH"], "BP_SECRET": str(helper_path),
            "BP_DOCS_PORTAL_APP": str(root), "DOCS_ROOT": str(work), "STAND_IN_OUT": str(out)}
    return subprocess.run([sys.executable, "-I", str(SERVE)], capture_output=True, text=True,
                          timeout=30, env={**base, **env})


def test_launcher_hands_the_token_to_the_app_only_and_binds_loopback(stand_in, helper):
    proc = serve(stand_in, helper(), DOCS_PORTAL_PDF_FETCH="1")
    assert proc.returncode == 0, proc.stderr
    got = json.loads(stand_in[2].read_text())
    # The app read the token at import, from this process's environment only...
    assert got["seen"] == {"token": TOKEN, "root": str(stand_in[1]), "fetch": None}
    # ...and the variable is gone before the server runs, so no child inherits it.
    assert got["env_token"] is None
    # PDF export never fetches: the opt-in is removed before the app is imported.
    assert got["env_fetch"] is None
    assert got["kw"] == {"host": "127.0.0.1", "port": 8094, "workers": 1, "proxy_headers": False,
                         "server_header": False, "log_level": "info"}
    assert TOKEN not in proc.stdout + proc.stderr


def test_launcher_refuses_an_unusable_token(stand_in, helper):
    proc = serve(stand_in, helper(rc=3, stderr="secret: refused docs-portal/token: a placeholder"))
    assert proc.returncode == 1
    assert proc.stderr.strip() == ("docs-portal-serve: the token is not usable: secret: refused "
                                   "docs-portal/token: a placeholder")
    assert not stand_in[2].exists()


def test_launcher_refuses_a_docs_root_that_is_not_a_directory(stand_in, helper, tmp_path):
    proc = serve(stand_in, helper(), DOCS_ROOT=str(tmp_path / "absent"))
    assert proc.returncode == 1
    assert "DOCS_ROOT" in proc.stderr and "is not a directory" in proc.stderr
    assert not stand_in[2].exists()


def test_service_directory_holds_run_and_check_and_reads_work():
    """Plan Revision 8, call 1: run, data/check and data/probe only (no s6 type, dependencies
    or bundle file); run starts the launcher with DOCS_ROOT=/work."""
    files = sorted(str(p.relative_to(RC)) for p in RC.rglob("*") if p.is_file())
    assert files == ["data/check", "data/probe", "run"], files
    assert not (ROOTFS / "etc" / "s6-overlay").exists()
    run = (RC / "run").read_text()
    assert run.startswith("#!/bin/sh\n") and os.access(RC / "run", os.X_OK)
    assert "DOCS_ROOT=/work" in run and "exec /opt/bp/libexec/docs-portal-serve" in run
    code = "\n".join(line for line in run.splitlines() if not line.startswith("#"))
    assert "DOCS_PORTAL_PDF_FETCH" not in code and "DOCS_PORTAL_TOKEN" not in code


def test_relay_probe_asks_the_public_health_route_for_this_release():
    """Plan Revision 8 step A (review fix): each service declares the probe its gateway's
    self-check sends through the relay. docs-portal's one route without the token is
    /healthz, which answers {"status": "ok", "version": <release>} (app.py at v0.2.6) and
    no other service's answer holds docs-portal's version field, so that field, at the
    components.lock release, is the marker. FastAPI renders the dict through Starlette's
    JSONResponse, without spaces, which is what the marker is matched against."""
    import importlib.machinery
    import importlib.util
    import tomllib

    from starlette.responses import JSONResponse

    check = ROOTFS / "opt" / "bp" / "libexec" / "stack-gateway-check"
    loader = importlib.machinery.SourceFileLoader("stack_gateway_check_docs", str(check))
    spec = importlib.util.spec_from_loader("stack_gateway_check_docs", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    probe = mod.read_probe(RC / "data" / "probe")
    lock = tomllib.loads((ROOTFS.parents[2] / "components.lock").read_text())
    version = lock["components"]["docs-portal"]["tag"].removeprefix("v")
    assert probe == mod.Probe("/healthz", (200,), f'"version":"{version}"')
    body = JSONResponse({"status": "ok", "version": version}).body
    assert probe.contains.encode() in body
    # event-router's health answer, which its own probe matches, does not hold it.
    assert probe.contains.encode() not in JSONResponse(
        {"status": "ok", "version": "1.1.3", "taxonomy_loaded": True}).body


def test_scripts_are_executable_with_the_image_interpreters():
    for script, shebang in ((CHECK, "#!/usr/bin/python3 -I\n"),
                            (SERVE, "#!/opt/bp/docs-portal/venv/bin/python3 -I\n")):
        assert script.read_text().startswith(shebang), script
        assert os.access(script, os.X_OK), script


# --- the way in: docs-portal's route (plan Revision 8, call 10 c) -----------------------

import re  # noqa: E402

CADDYFILE = (Path(__file__).resolve().parents[2] / "images" / "front" / "rootfs" / "etc" / "caddy"
             / "Caddyfile")


def test_caddy_routes_the_docs_portal_api_to_its_own_gateway():
    """/api/docs-portal/* reaches the portal with the prefix stripped, through the relay of
    docs-portal's own container (docs-portal:8180, which relays to 127.0.0.1:8094 there).
    Caddy adds and relaxes nothing: the portal enforces its own token (X-Docs-Token or a
    bearer token), which the browser never holds."""
    text = CADDYFILE.read_text()
    m = re.search(r"^\thandle_path /api/docs-portal/\* \{\n\t\treverse_proxy (\S+)\n\t\}$",
                  text, re.M)
    assert m, "no /api/docs-portal/* route in the Caddyfile"
    assert m.group(1) == "docs-portal:8180"
    route = text[text.index("handle_path /api/docs-portal/*"):]
    route = route[:route.index("\n\t}\n")]
    assert "header" not in route and "Docs-Token" not in route
    # /docs stays the home app's page: the portal's own pages are not routed there.
    assert "handle_path /docs" not in text and "handle /docs" not in text
