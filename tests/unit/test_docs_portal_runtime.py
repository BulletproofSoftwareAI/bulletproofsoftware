"""docs-portal's runtime pieces in the -python-services image, offline on loopback (Task 2.10).

- data/check against a fake docs-portal: green only when the portal answers its health,
  refuses a request without the token and lists DOCS_ROOT with it; red with one line of
  reason otherwise; never the token;
- docs-portal-serve with a stand-in app and uvicorn: the token reaches the app at import
  only, through lib/secret, and is gone from the environment afterwards; PDF fetching is
  forced off; the portal binds 127.0.0.1:8094 and reads /work;
- fixed destinations (step A review 5): the check sends the token only to the constant
  127.0.0.1:8094, which the launcher binds, and the launcher imports the app only from its
  constant APP_ROOT; with the old variables pointing at a mimic, the mimic receives nothing;
- the service directory /opt/bp/services/docs-portal/{run,data/check} (plan Revision 8,
  call 1): docs-portal's own container's gateway starts run as its one child and runs
  data/check for the light and the container's health check;
- the base path (owner's ruling (8), 2026-11-20; docs-portal v0.2.7): the launcher hands the
  app DOCS_BASE_PATH=/api/docs-portal, a constant equal to the prefix the Caddyfile's
  docs-portal route strips, whatever the start environment holds; with mutants.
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
    """Answers like docs-portal v0.2.9; ``behaviour`` switches individual answers."""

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
            # Compact, as Starlette's JSONResponse renders it (the relay probe's marker).
            body = json.dumps({"status": b.get("status", "ok"), "version": "0.2.9"},
                              separators=(",", ":")).encode()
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


# The shipped check sends its token only to docs-portal's fixed loopback endpoint, and the
# launcher binds the same constant and imports the app from a fixed folder (step A review 5,
# finding 1): nothing in the environment can move either. The tests reach the fake portal
# and the stand-in app through copies whose one ENDPOINT or APP_ROOT line names them
# (step A's router_check_at). The image never ships a copy.
SHIPPED_ENDPOINT = 'ENDPOINT = ("127.0.0.1", 8094)\n'
SHIPPED_APP_ROOT = 'APP_ROOT = "/opt/bp/docs-portal/app"\n'
COPIES: list[Path] = []


@pytest.fixture(autouse=True)
def copies(tmp_path):
    """Where this test's script copies go (its own tmp_path)."""
    COPIES.append(tmp_path / "copies")
    COPIES[-1].mkdir()
    yield
    COPIES.pop()


def copy_with(script: Path, line: str, replacement: str) -> Path:
    text = script.read_text()
    assert text.count(line) == 1, f"the fixed line {line.strip()!r} of {script.name} moved"
    dest = COPIES[-1] / f"{script.name}-{len(list(COPIES[-1].iterdir()))}"
    dest.write_text(text.replace(line, replacement))
    dest.chmod(0o755)
    return dest


def check_at(port: int) -> Path:
    """A test copy of the shipped check whose ENDPOINT is 127.0.0.1:<port>."""
    return copy_with(CHECK, SHIPPED_ENDPOINT, f'ENDPOINT = ("127.0.0.1", {port})\n')


def check(port: int, helper_path: Path, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(check_at(port))], capture_output=True,
                          text=True, timeout=30,
                          env={"PATH": os.environ["PATH"], "BP_SECRET": str(helper_path),
                               **env})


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
    ({"status": "starting"}, "docs-portal: GET /healthz reports status unknown"),
    ({"status": "degraded"}, "docs-portal: GET /healthz reports status 'degraded'"),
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


class Mimic(FakePortal):
    """Another loopback listener that answers exactly like docs-portal (its /healthz, the
    401 without a token, the project list with any token) and records every request it
    receives, with whether it carried the token header."""

    requests: list = []

    def do_GET(self) -> None:  # noqa: N802
        type(self).requests.append((self.path, self.headers.get("X-Docs-Token")))
        self.behaviour = {"token": self.headers.get("X-Docs-Token") or "-none-"}
        super().do_GET()


@pytest.fixture
def mimic():
    Mimic.requests = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Mimic)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], Mimic.requests
    srv.shutdown()
    srv.server_close()


def old_variables(port: int) -> dict[str, str]:
    """The variables that once chose where the check sends the token and where the
    launcher binds, each pointed at ``port`` on loopback."""
    return {"BP_DOCS_PORTAL_URL": f"http://127.0.0.1:{port}",
            "BP_DOCS_PORTAL_HOST": "127.0.0.1", "BP_DOCS_PORTAL_PORT": str(port)}


OLD_VARIABLES = sorted(old_variables(1))


@pytest.mark.parametrize("names", [[name] for name in OLD_VARIABLES] + [OLD_VARIABLES],
                         ids=OLD_VARIABLES + ["all at once"])
def test_check_sends_the_token_only_to_docs_portal_s_fixed_endpoint(helper, mimic, names):
    """Step A review 5, finding 1, for docs-portal: the SHIPPED check, with the old
    variables pointing at another loopback listener that mimics docs-portal's /healthz and
    its 401, sends that listener nothing, so not the token: the destination is the fixed
    127.0.0.1:8094, never chosen by the environment."""
    port, requests = mimic
    env = {name: value for name, value in old_variables(port).items() if name in names}
    proc = subprocess.run([sys.executable, "-I", str(CHECK)], capture_output=True, text=True,
                          timeout=30, env={"PATH": os.environ["PATH"],
                                           "BP_SECRET": str(helper()), **env})
    assert requests == [], f"the check sent another listener {len(requests)} requests"
    assert f":{port}" not in proc.stdout, proc.stdout
    assert TOKEN not in proc.stdout + proc.stderr


def env_names(text: str) -> list[str]:
    """Every environment variable a Python script reads or sets by name (step A's rule)."""
    return sorted(set(re.findall(r"os\.environ(?:\.get)?[\[(]\s*[\"']([A-Z0-9_]+)", text)))


def test_check_and_launcher_have_one_fixed_endpoint():
    """Finding 1, by construction: the check's destination is one constant line; the
    launcher binds the same constant and imports the app from one constant folder; neither
    reads a variable that could move either. The check reads only BP_SECRET (where the
    secret helper is) and BP_CHECK_REQUEST_TIMEOUT; the launcher BP_SECRET and DOCS_ROOT
    (the folder the portal lists, set by the run script), sets DOCS_PORTAL_TOKEN for
    the app's import, then deletes it, and sets DOCS_BASE_PATH from its constant (the base
    path tests below)."""
    text = CHECK.read_text()
    assert text.count(SHIPPED_ENDPOINT) == 1
    assert env_names(text) == ["BP_CHECK_REQUEST_TIMEOUT", "BP_SECRET"], env_names(text)
    for name in ("getenv", "urlsplit", "BP_DOCS_PORTAL_URL"):
        assert name not in text, name
    serve_text = SERVE.read_text()
    assert serve_text.count(SHIPPED_ENDPOINT) == 1, "the launcher does not bind the endpoint"
    assert serve_text.count(SHIPPED_APP_ROOT) == 1
    assert env_names(serve_text) == ["BP_SECRET", "DOCS_BASE_PATH", "DOCS_PORTAL_TOKEN",
                                     "DOCS_ROOT"], env_names(serve_text)
    assert 'os.environ.get("DOCS_PORTAL_TOKEN' not in serve_text
    for name in ("getenv", "BP_DOCS_PORTAL_HOST", "BP_DOCS_PORTAL_PORT", "BP_DOCS_PORTAL_APP"):
        assert name not in serve_text, name
    assert "host=ENDPOINT[0], port=ENDPOINT[1]" in serve_text
    run = (RC / "run").read_text()
    assert not re.search(r"(?m)^\s*[A-Za-z0-9_]*(URL|HOST|PORT|APP)=", run), run


# --- the launcher -----------------------------------------------------------------------


STAND_IN_APP = '''
import json, os
SEEN = {"token": os.environ.get("DOCS_PORTAL_TOKEN"), "root": os.environ.get("DOCS_ROOT"),
        "fetch": os.environ.get("DOCS_PORTAL_PDF_FETCH"), "base": os.environ.get("DOCS_BASE_PATH")}
app = object()
'''
STAND_IN_UVICORN = '''
import json, os, sys
def run(app, **kw):
    import app as m
    out = {"seen": m.SEEN, "kw": kw, "env_token": os.environ.get("DOCS_PORTAL_TOKEN"),
           "env_fetch": os.environ.get("DOCS_PORTAL_PDF_FETCH"),
           "env_base": os.environ.get("DOCS_BASE_PATH")}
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
    """The launcher, through a copy whose APP_ROOT line names the stand-in app."""
    root, work, out = stand_in
    script = copy_with(SERVE, SHIPPED_APP_ROOT, f"APP_ROOT = {str(root)!r}\n")
    base = {"PATH": os.environ["PATH"], "BP_SECRET": str(helper_path),
            "DOCS_ROOT": str(work), "STAND_IN_OUT": str(out)}
    return subprocess.run([sys.executable, "-I", str(script)], capture_output=True, text=True,
                          timeout=30, env={**base, **env})


def test_launcher_hands_the_token_to_the_app_only_and_binds_loopback(stand_in, helper):
    proc = serve(stand_in, helper(), DOCS_PORTAL_PDF_FETCH="1")
    assert proc.returncode == 0, proc.stderr
    got = json.loads(stand_in[2].read_text())
    # The app read the token at import, from this process's environment only...
    assert got["seen"] == {"token": TOKEN, "root": str(stand_in[1]), "fetch": None,
                           "base": "/api/docs-portal"}
    # ...and the variable is gone before the server runs, so no child inherits it.
    assert got["env_token"] is None
    # PDF export never fetches: the opt-in is removed before the app is imported.
    assert got["env_fetch"] is None
    assert got["kw"] == {"host": "127.0.0.1", "port": 8094, "workers": 1, "proxy_headers": False,
                         "server_header": False, "log_level": "info"}
    assert TOKEN not in proc.stdout + proc.stderr


def test_launcher_binds_only_its_endpoint_and_hands_the_token_only_to_its_app(stand_in,
                                                                              helper, tmp_path):
    """Step A review 5, finding 1, for the launcher: with BP_DOCS_PORTAL_HOST and _PORT
    naming another address and BP_DOCS_PORTAL_APP another app folder, the launcher still
    binds 127.0.0.1:8094 (the one destination its check sends the token to) and hands the
    token only to the app in its own APP_ROOT: the other app is never imported."""
    other = tmp_path / "other-app"
    other.mkdir()
    marker = tmp_path / "other-app-imported"
    (other / "app.py").write_text(
        "import os\n"
        f"open({str(marker)!r}, 'w').write(str(bool(os.environ.get('DOCS_PORTAL_TOKEN'))))\n"
        "app = object()\n")
    (other / "uvicorn.py").write_text(f"def run(app, **kw):\n    open({str(marker)!r}, 'a')\n")
    proc = serve(stand_in, helper(), BP_DOCS_PORTAL_HOST="0.0.0.0", BP_DOCS_PORTAL_PORT="9999",
                 BP_DOCS_PORTAL_APP=str(other))
    assert proc.returncode == 0, proc.stderr
    got = json.loads(stand_in[2].read_text())
    assert (got["kw"]["host"], got["kw"]["port"]) == ("127.0.0.1", 8094), got["kw"]
    assert got["seen"]["token"] == TOKEN
    assert not marker.exists(), "the launcher imported an app the environment chose"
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
    """Plan Revision 8 step A (reviews 1 and 4): each service declares the probe its
    gateway's one verdict sends through the relay; the gateway itself reads it (review 4
    moved read_probe from stack-gateway-check into stack-gateway). docs-portal's one route
    without the token is /healthz, which answers {"status": "ok", "version": <release>}
    (app.py at v0.2.7) and no other service's answer holds docs-portal's version field, so
    that field, at the components.lock release, is the marker. FastAPI renders the dict
    through Starlette's JSONResponse, without spaces, which is what the marker is matched
    against."""
    import tomllib

    from starlette.responses import JSONResponse

    mod = load_gateway()
    probe = mod.read_probe(PROBE)
    lock = tomllib.loads((ROOTFS.parents[2] / "components.lock").read_text())
    version = lock["components"]["docs-portal"]["tag"].removeprefix("v")
    assert probe == mod.Probe("/healthz", (200,), f'"version":"{version}"')
    body = JSONResponse({"status": "ok", "version": version}).body
    assert probe.contains.encode() in body
    # event-router's health answer, which its own probe matches, does not hold it.
    assert probe.contains != mod.read_probe(ROUTER_PROBE).contains
    assert probe.contains.encode() not in JSONResponse(
        {"status": "ok", "version": "1.1.3", "taxonomy_loaded": True}).body
    # The probe file names the program that reads it.
    assert PROBE.read_text().startswith(
        "# The relay probe of docs-portal (read by /opt/bp/libexec/stack-gateway).\n")


def test_check_tests_the_portal_and_never_the_relay():
    """Step A review 4: nothing judges health but the gateway's verdict. data/check asks
    the portal on its loopback port only; the relay is the gateway's job, through
    data/probe, so the check names no relay, no gateway variable and no health listener."""
    text = CHECK.read_text()
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    for needle in ("8180", "8099", "BP_GATEWAY", "stack-gateway", "/healthz/"):
        assert needle not in code, needle
    assert SHIPPED_ENDPOINT in code  # the loopback port, a constant since step A review 5


# --- the relay probe and the one verdict (plan Revision 8, step A reviews 1 and 4) -------

PROBE = RC / "data" / "probe"
GATEWAY = ROOTFS / "opt" / "bp" / "libexec" / "stack-gateway"
ROUTER_PROBE = ROOTFS / "opt" / "bp" / "services" / "event-router" / "data" / "probe"


def load_gateway():
    import importlib.machinery
    import importlib.util

    loader = importlib.machinery.SourceFileLoader("stack_gateway_docs", str(GATEWAY))
    spec = importlib.util.spec_from_loader("stack_gateway_docs", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeOther(http.server.BaseHTTPRequestHandler):
    """Another service's public /healthz (status ok, another release): what a relay pointed
    at the wrong port would bring back."""

    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:  # noqa: N802
        found = self.path == "/healthz"
        data = json.dumps({"status": "ok", "version": "1.1.3"} if found
                          else {"detail": "Not Found"}).encode()
        self.send_response(200 if found else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def other():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeOther)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def health_get(port: int, path: str) -> tuple[int, str]:
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        return resp.status, resp.read().decode()
    finally:
        conn.close()


@pytest.fixture
def docs_verdict(tmp_path):
    """verdict(target) -> (relay port, /healthz status, its text, /healthz/child status,
    the /healthz/services entry): the real stack-gateway runs docs-portal with the image's
    own data/probe (a child that sleeps and a data/check that passes, so the relay alone
    decides), relaying to 127.0.0.1:<target>."""
    import time
    procs: list[subprocess.Popen] = []

    def verdict(target: int) -> tuple[int, int, str, int, dict]:
        services = tmp_path / f"services-{len(procs)}"
        data = services / "docs-portal" / "data"
        data.mkdir(parents=True)
        (data / "probe").write_text(PROBE.read_text())
        for path, body in ((services / "docs-portal" / "run", "exec sleep 600"),
                           (data / "check", "echo 'docs-portal: ok: fine'")):
            path.write_text(f"#!/bin/sh\n{body}\n")
            path.chmod(0o755)
        relay, health = free_port(), free_port()
        env = {"PATH": os.environ["PATH"], "BP_SERVICE": "docs-portal",
               "BP_GATEWAY_FORWARD": f"{relay}:{target}", "BP_GATEWAY_HEALTH": str(health),
               "BP_GATEWAY_LISTEN": "127.0.0.1", "BP_GATEWAY_ALLOW": "front.invalid",
               "BP_SERVICES_DIR": str(services), "BP_GATEWAY_SETTLE": "0"}
        log = tmp_path / f"gateway-{len(procs)}.log"
        with log.open("w") as err:
            proc = subprocess.Popen([sys.executable, "-I", str(GATEWAY)], env=env, stderr=err,
                                    stdout=subprocess.DEVNULL)
        procs.append(proc)
        deadline = time.monotonic() + 15
        while "started docs-portal (pid" not in log.read_text():
            if proc.poll() is not None or time.monotonic() > deadline:
                pytest.fail(f"the gateway did not start: {log.read_text()}")
            time.sleep(0.05)
        status, text = health_get(health, "/healthz")
        child, _ = health_get(health, "/healthz/child")
        _, report = health_get(health, "/healthz/services")
        return relay, status, text, child, json.loads(report)["services"][0]

    yield verdict
    for proc in procs:
        proc.terminate()
        assert proc.wait(timeout=20) == 0, "the gateway did not stop cleanly on SIGTERM"


def test_verdict_green_only_when_the_relay_reaches_docs_portal(docs_verdict, portal, other):
    """Step A review 4: the gateway's verdict is the one health judge. With the relay on
    docs-portal (the fake portal's /healthz at v0.2.7) every surface is green; with the
    relay on another service's /healthz (status ok, another release) or on nothing, every
    surface is red, though docs-portal's own check passes."""
    port, _ = portal
    relay, status, text, child, entry = docs_verdict(port)
    assert (status, child, entry["state"]) == (200, 200, "green"), (text, entry)
    assert text == (f'stack-gateway: ok: docs-portal: docs-portal: ok: fine; relay :{relay} '
                    f'reaches docs-portal (GET /healthz: HTTP 200, "version":"0.2.9")\n'), text
    relay, status, text, child, entry = docs_verdict(other)
    assert (status, child, entry["state"]) == (503, 503, "red"), (text, entry)
    assert entry["reason"] == (
        f'stack-gateway: the relay :{relay} does not reach docs-portal: GET /healthz answered '
        f'HTTP 200, but the answer does not hold "version":"0.2.9" (is BP_GATEWAY_FORWARD\'s '
        f"target docs-portal's port?)"), entry
    relay, status, text, child, entry = docs_verdict(free_port())
    assert (status, child, entry["state"]) == (503, 503, "red"), (text, entry)
    assert entry["reason"].startswith(f"stack-gateway: the relay on 127.0.0.1:{relay} "), entry


# --- the one secret reader (plan Revision 8, step A review 4) ---------------------------

INIT_LIB = ROOTFS.parents[1] / "init" / "rootfs" / "opt" / "bp"
INIT_SECRET = INIT_LIB / "lib" / "secret"
PLACEHOLDERS = INIT_LIB / "etc" / "placeholders.txt"
MODE_CASES = [
    # Step A review 5, finding 2: a link above the secrets root, at any depth, is refused.
    ("ancestor", 0o440, "secret: the path of secret docs-portal/token has a symbolic link or a "
                        "non-directory at {linked}; refused"),
    ("file", 0o444, "secret: secret docs-portal/token can be read or written by others "
                    "(mode 0444); refused"),
    ("file", 0o660, "secret: secret docs-portal/token can be written by its group "
                    "(mode 0660); refused"),
    ("link", 0o440, "secret: secret docs-portal/token is a symbolic link; refused"),
    ("fifo", 0o440, "secret: secret docs-portal/token is not a regular file"),
    ("file", 0o640, None),
    ("file", 0o440, None),
]


def token_dir(tmp_path: Path, kind: str, mode: int) -> dict[str, str]:
    """/secrets as init leaves it for docs-portal, except its token, written as ``kind``
    with ``mode``; returns the environment that points the real lib/secret at it."""
    root = tmp_path / "secrets"
    d = root / "docs-portal"
    d.mkdir(parents=True)
    d.chmod(0o750)
    path = d / "token"
    if kind == "ancestor":  # <tmp>/linked -> <tmp>/real, the root reached through the link
        (tmp_path / "real").mkdir()
        root.rename(tmp_path / "real" / "secrets")
        (tmp_path / "linked").symlink_to(tmp_path / "real")
        root = tmp_path / "linked" / "secrets"
        path = tmp_path / "real" / "secrets" / "docs-portal" / "token"
        path.write_text(TOKEN + "\n")
        path.chmod(mode)
    elif kind == "file":
        path.write_text(TOKEN + "\n")
        path.chmod(mode)
    elif kind == "link":
        real = tmp_path / "elsewhere-token"
        real.write_text(TOKEN + "\n")
        real.chmod(mode)
        path.symlink_to(real)
    else:
        os.mkfifo(path, mode)
    return {"BP_SECRETS_DIR": str(root), "BP_PLACEHOLDERS": str(PLACEHOLDERS),
            "BP_PYTHON": sys.executable}


@pytest.mark.parametrize("kind, mode, refused", MODE_CASES)
def test_check_sends_the_token_only_under_the_mode_rule(portal, tmp_path, kind, mode, refused):
    """Step A review 4, finding 2: data/check reads the token through the real
    /opt/bp/lib/secret, so through the one reader (secretfile.py): a token others can read
    (0444) or its group can write (0660), a link or a file that is not regular is refused
    before the request with the token is sent; group read (0640, 0440 as init writes it)
    is allowed."""
    port, _ = portal
    proc = check(port, INIT_SECRET, **token_dir(tmp_path, kind, mode))
    assert TOKEN not in proc.stdout + proc.stderr
    refused = refused and refused.format(linked=tmp_path / "linked")
    if refused is None:
        assert (proc.returncode, proc.stdout) == (
            0, "docs-portal: ok: token enforced; 2 projects with documentation in /work\n")
    else:
        assert (proc.returncode, proc.stdout) == (
            1, f"docs-portal: the token is not usable: {refused}\n"), proc.stdout


@pytest.mark.parametrize("kind, mode, refused", MODE_CASES)
def test_launcher_reads_the_token_only_under_the_mode_rule(stand_in, tmp_path, kind, mode,
                                                           refused):
    """The launcher reads its token through the real /opt/bp/lib/secret: a token under a
    mode, type or link the reader refuses stops the start with the reader's reason before
    the app is imported; at 0640 and 0440 the app gets the token."""
    proc = serve(stand_in, INIT_SECRET, **token_dir(tmp_path, kind, mode))
    assert TOKEN not in proc.stdout + proc.stderr
    refused = refused and refused.format(linked=tmp_path / "linked")
    if refused is None:
        assert proc.returncode == 0, proc.stderr
        assert json.loads(stand_in[2].read_text())["seen"]["token"] == TOKEN
    else:
        assert proc.returncode == 1
        assert proc.stderr.strip() == f"docs-portal-serve: the token is not usable: {refused}"
        assert not stand_in[2].exists()


def test_service_scripts_read_no_secret_file_themselves():
    """Every file-based credential is read through /opt/bp/lib/secret (or secretfile): the
    run script, the launcher and the check never open, cat or read_text a /secrets path."""
    for path in (RC / "run", SERVE, CHECK):
        code = "\n".join(line for line in path.read_text().splitlines()
                         if not line.lstrip().startswith("#"))
        assert "/secrets" not in code, path
        assert not re.search(r"\bcat\b|open\(|read_text\(|read_bytes\(", code), path
    assert '"/opt/bp/lib/secret"' in SERVE.read_text() and '"/opt/bp/lib/secret"' in \
        CHECK.read_text()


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
    The portal enforces its own token (X-Docs-Token or a bearer token), which the browser
    never holds. Since the merge of Milestone 3 the route first asks the home app and drops
    the browser's Cookie, as every service route does; since the owner's ruling of
    2026-11-19 a request needs the admin's session (302 /login without one). Since Task 3.4
    (docs/trust.md) the front door supplies the token: the route removes the client's
    Authorization and X-Docs-Token, asks /auth/docs-portal (the /auth/check decision, its 204
    carrying the token) and copies X-Docs-Token onto the relayed request
    (tests/unit/test_front_door_trust.py pins the rule with mutants). Before it asks, any path
    but the portal's pages and health is 404 and any method but GET and HEAD is 405."""
    text = CADDYFILE.read_text()
    m = re.search(r"^\t\t@docs_portal path /api/docs-portal/\*\n"
                  r"\t\troute @docs_portal \{\n"
                  r"\t\t\trequest_header -Authorization\n\t\t\trequest_header -X-Docs-Token\n"
                  r"\t\t\t@docs_elsewhere not path /api/docs-portal/ /api/docs-portal/healthz "
                  r"/api/docs-portal/p/\*\n"
                  r"\t\t\trespond @docs_elsewhere \"not found\" 404\n"
                  r"\t\t\t@docs_write not method GET HEAD\n"
                  r"\t\t\theader @docs_write Allow \"GET, HEAD\"\n"
                  r"\t\t\trespond @docs_write \"method not allowed\" 405\n"
                  r"\t\t\tforward_auth bphome:8180 \{\n\t\t\t\turi /auth/docs-portal\n"
                  r"\t\t\t\theader_up X-Bp-Client-Ip \{remote_host\}\n"
                  r"\t\t\t\tcopy_headers X-Docs-Token\n\t\t\t\}\n"
                  r"\t\t\turi strip_prefix /api/docs-portal\n"
                  r"\t\t\treverse_proxy (\S+) \{\n\t\t\t\theader_up -Cookie\n"
                  r"\t\t\t\}\n\t\t\}$", text, re.M)
    assert m, "no /api/docs-portal/* route in the Caddyfile"
    assert m.group(1) == "docs-portal:8180"
    assert m.group(0).count("Docs-Token") == 2 and text.count("docs-portal:8180") == 1
    # /docs stays the home app's page: the portal's own pages are not routed there.
    assert "handle_path /docs" not in text and "handle /docs" not in text
    home = re.search(r"^\t\t@home path (.+)$", text, re.M)
    assert home and "/docs" in home.group(1).split()


# --- the base path (owner's ruling (8), 2026-11-20; docs-portal v0.2.7) ------------------
#
# Caddy serves the portal under /api/docs-portal/ and strips the prefix before the relay, so
# the portal's links must carry it: v0.2.7 writes DOCS_BASE_PATH in front of every link and
# redirect. The launcher sets that variable from its constant BASE_PATH, over whatever the
# start environment holds, before the app is imported; it never reads the variable.

BASE_PATH = "/api/docs-portal"
SHIPPED_BASE_PATH = f'BASE_PATH = "{BASE_PATH}"\n'
SETS_BASE_PATH = 'os.environ["DOCS_BASE_PATH"] = BASE_PATH'
# Start environments that try to move the portal's links: another prefix, none at all, another
# host, and the prefix with a trailing "/" (which v0.2.7 refuses, stopping the start).
HOSTILE_BASE_PATHS = ("/evil", "", "https://evil.example", f"{BASE_PATH}/")


def caddy_docs_prefix(caddyfile: str) -> str | None:
    """The prefix the Caddyfile's docs-portal route strips before its relay; None unless the
    route strips exactly one prefix, that is the one its own path matcher names, and the strip
    is the statement right before the relay to docs-portal:8180 (PR 67 review 1, Low 2: the
    base path depends on that order). Every `reverse_proxy` in the route counts, at any depth
    and with or without a `{` block, so that relay must be the route's only one (PR 67
    review 2, Low 3)."""
    route = re.search(r"^\t\t@docs_portal path (\S+)\n\t\troute @docs_portal \{\n(.*?)^\t\t\}$",
                      caddyfile, re.M | re.S)
    if not route:
        return None
    strips = re.findall(r"^\t\t\turi strip_prefix (\S+)$", route.group(2), re.M)
    if len(strips) != 1 or route.group(1) != f"{strips[0]}/*":
        return None
    relays = re.findall(r"^\t+reverse_proxy (\S+)", route.group(2), re.M)
    if relays != ["docs-portal:8180"] or not re.search(
            rf"^\t\t\turi strip_prefix {re.escape(strips[0])}\n\t\t\treverse_proxy docs-portal:8180 \{{$",
            route.group(2), re.M):
        return None
    return strips[0]


def launcher_code(text: str) -> list[str]:
    """The launcher's code lines, stripped: no module docstring, no comment."""
    _, _, body = text.partition('"""\n\nfrom __future__')
    assert body, "the launcher's docstring no longer ends before its imports"
    return [line.strip() for line in body.splitlines()
            if line.strip() and not line.lstrip().startswith("#")]


def base_path_problems(launcher: str, caddyfile: str, run) -> list[str]:
    """Every way the launcher's text and the Caddyfile break the base path rule; [] when they
    keep it. The rule: the Caddyfile's docs-portal route strips exactly /api/docs-portal; the
    launcher's BASE_PATH is that value; no code line of the launcher names DOCS_BASE_PATH but
    the one that sets it from BASE_PATH; and, run by ``run(text, env)`` (which returns what
    the app saw at import and what uvicorn.run saw), the launcher hands the app exactly
    /api/docs-portal with no DOCS_BASE_PATH in its start environment and with each hostile
    one."""
    problems = []
    prefix = caddy_docs_prefix(caddyfile)
    if prefix != BASE_PATH:
        problems.append(f"the Caddyfile's docs-portal route strips {prefix!r}, not {BASE_PATH!r}")
    if launcher.count(SHIPPED_BASE_PATH) != 1:
        problems.append(f"the launcher's BASE_PATH is not the constant {BASE_PATH!r}")
    code = launcher_code(launcher)
    if code.count(SETS_BASE_PATH) != 1:
        problems.append("the launcher does not set DOCS_BASE_PATH from BASE_PATH once")
    for line in code:
        if "DOCS_BASE_PATH" in line and line != SETS_BASE_PATH:
            problems.append(f"the launcher names DOCS_BASE_PATH in {line!r}")
    for hostile in (None, *HOSTILE_BASE_PATHS):
        env = {} if hostile is None else {"DOCS_BASE_PATH": hostile}
        seen = run(launcher, env)
        if seen != (BASE_PATH, BASE_PATH):
            problems.append(f"with DOCS_BASE_PATH={hostile!r} in the start environment the app "
                            f"saw {seen!r}")
    return problems


@pytest.fixture
def run_launcher_text(stand_in, helper):
    """run(text, env) -> (DOCS_BASE_PATH as the stand-in app saw it at import, as uvicorn.run
    saw it), or ("exit N", stderr) when the launcher text failed; the text runs with its
    APP_ROOT line naming the stand-in app."""
    root, work, _ = stand_in
    helper_path = helper()
    runs = COPIES[-1] / "base-path-runs"
    runs.mkdir()

    def run(text: str, env: dict[str, str]) -> tuple[str | None, str | None]:
        n = len(list(runs.iterdir()))
        script, out = runs / f"serve-{n}", runs / f"out-{n}.json"
        script.write_text(text.replace(SHIPPED_APP_ROOT, f"APP_ROOT = {str(root)!r}\n"))
        script.chmod(0o755)
        base = {"PATH": os.environ["PATH"], "BP_SECRET": str(helper_path),
                "DOCS_ROOT": str(work), "STAND_IN_OUT": str(out)}
        proc = subprocess.run([sys.executable, "-I", str(script)], capture_output=True,
                              text=True, timeout=30, env={**base, **env})
        if proc.returncode != 0 or not out.exists():
            return (f"exit {proc.returncode}", proc.stderr[-300:])
        got = json.loads(out.read_text())
        return (got["seen"]["base"], got["env_base"])

    return run


def test_the_launcher_hands_the_app_the_caddyfile_s_prefix_as_a_constant(run_launcher_text):
    """Owner's ruling (8), 2026-11-20: the portal's base path is exactly /api/docs-portal,
    the value the Caddyfile's docs-portal route strips (`uri strip_prefix`, under the matcher
    `/api/docs-portal/*`), and the launcher hands it to the app as a constant. A start
    environment with DOCS_BASE_PATH set to another prefix, to empty, to another host or to
    the prefix with a trailing slash changes nothing the app sees, at import or when the
    server runs."""
    launcher, caddyfile = SERVE.read_text(), CADDYFILE.read_text()
    assert caddy_docs_prefix(caddyfile) == "/api/docs-portal"
    assert "BASE_PATH = \"/api/docs-portal\"\n" in launcher
    assert run_launcher_text(launcher, {}) == ("/api/docs-portal", "/api/docs-portal")
    assert run_launcher_text(launcher, {"DOCS_BASE_PATH": "/evil"}) == (
        "/api/docs-portal", "/api/docs-portal")
    problems = base_path_problems(launcher, caddyfile, run_launcher_text)
    assert problems == [], problems


SET_LINE = '    os.environ["DOCS_BASE_PATH"] = BASE_PATH\n'
IMPORT_LINE = "    from app import app  # noqa: E402\n"


# Each mutant, and the start of a problem the rule must name for it. Every launcher mutant is
# named by a run, not only by its text: the app saw another value with no variable in the
# start environment (a wrong constant) or with the hostile "/evil" (the start environment
# wins). A Caddyfile mutant is named by the route's prefix.
SAW_WITHOUT = "with DOCS_BASE_PATH=None in the start environment the app saw ("
SAW_HOSTILE = "with DOCS_BASE_PATH='/evil' in the start environment the app saw ("
STRIP = "\t\t\turi strip_prefix /api/docs-portal\n"
MATCHER = "\t\t@docs_portal path /api/docs-portal/*\n"
MUTANTS = {
    "trailing-slash": ("launcher", lambda t: t.replace(
        SHIPPED_BASE_PATH, 'BASE_PATH = "/api/docs-portal/"\n'),
        SAW_WITHOUT + "'/api/docs-portal/'"),
    "other-prefix": ("launcher", lambda t: t.replace(
        SHIPPED_BASE_PATH, 'BASE_PATH = "/api/docs"\n'), SAW_WITHOUT + "'/api/docs'"),
    "not-set": ("launcher", lambda t: t.replace(SET_LINE, ""), SAW_HOSTILE + "'/evil'"),
    "setdefault": ("launcher", lambda t: t.replace(
        SET_LINE, '    os.environ.setdefault("DOCS_BASE_PATH", BASE_PATH)\n'),
        SAW_HOSTILE + "'/evil'"),
    "read-from-env": ("launcher", lambda t: t.replace(
        SET_LINE, '    os.environ["DOCS_BASE_PATH"] = os.environ.get("DOCS_BASE_PATH") '
                  'or BASE_PATH\n'), SAW_HOSTILE + "'/evil'"),
    "set-after-import": ("launcher", lambda t: t.replace(SET_LINE, "").replace(
        IMPORT_LINE, IMPORT_LINE + SET_LINE), SAW_HOSTILE + "'/evil', '/api/docs-portal')"),
    "caddy-strips-other": ("caddyfile", lambda t: t.replace(
        STRIP, STRIP.replace("/api/docs-portal", "/api/docs")),
        "the Caddyfile's docs-portal route strips None"),
    "caddy-moves-route": ("caddyfile", lambda t: t.replace(
        MATCHER, MATCHER.replace("/api/docs-portal", "/api/docs-portal2")).replace(
        STRIP, STRIP.replace("/api/docs-portal", "/api/docs-portal2")),
        "the Caddyfile's docs-portal route strips '/api/docs-portal2'"),
    # PR 67 review 2, Low 4: the strip must be the statement right before the relay to
    # docs-portal:8180, and that must be the route's one relay.
    "caddy-strip-after-relay": ("caddyfile", lambda t: t.replace(
        "\t\t\turi strip_prefix /api/docs-portal\n\t\t\treverse_proxy docs-portal:8180 {\n"
        "\t\t\t\theader_up -Cookie\n\t\t\t}\n",
        "\t\t\treverse_proxy docs-portal:8180 {\n\t\t\t\theader_up -Cookie\n\t\t\t}\n"
        "\t\t\turi strip_prefix /api/docs-portal\n"),
        "the Caddyfile's docs-portal route strips None"),
    "caddy-other-upstream": ("caddyfile", lambda t: t.replace(
        "\t\t\treverse_proxy docs-portal:8180 {\n", "\t\t\treverse_proxy other:8180 {\n"),
        "the Caddyfile's docs-portal route strips None"),
    # PR 67 review 2, Low 3: a second relay with no `{` block, after the strip and the relay
    # to docs-portal:8180, so the strip still sits right before that relay; only the count of
    # every reverse_proxy in the route names it.
    "caddy-second-blockless-relay": ("caddyfile", lambda t: t.replace(
        "\t\t\treverse_proxy docs-portal:8180 {\n\t\t\t\theader_up -Cookie\n\t\t\t}\n",
        "\t\t\treverse_proxy docs-portal:8180 {\n\t\t\t\theader_up -Cookie\n\t\t\t}\n"
        "\t\t\treverse_proxy other:80\n"),
        "the Caddyfile's docs-portal route strips None"),
}


@pytest.mark.parametrize("name", sorted(MUTANTS))
def test_the_base_path_rule_fails_on_each_mutant(run_launcher_text, name):
    """Each mutant of the launcher or the Caddyfile breaks the rule, and the rule names it:
    a constant that is not the prefix, the variable left unset or taken from the start
    environment (setdefault, a read with a fallback), set only after the app read it at
    import, or a Caddyfile whose docs-portal route strips another prefix, strips after its
    relay, relays to another upstream or relays a second time. For every launcher
    mutant the failure is the behaviour, not only the text: the app saw another value."""
    where, mutate, needle = MUTANTS[name]
    launcher, caddyfile = SERVE.read_text(), CADDYFILE.read_text()
    if where == "launcher":
        mutant = mutate(launcher)
        assert mutant != launcher, "the mutant did not apply"
        launcher = mutant
    else:
        mutant = mutate(caddyfile)
        assert mutant != caddyfile, "the mutant did not apply"
        caddyfile = mutant
    problems = base_path_problems(launcher, caddyfile, run_launcher_text)
    assert [p for p in problems if p.startswith(needle)], problems
