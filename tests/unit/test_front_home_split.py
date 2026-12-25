"""The front door as two containers (Milestone 3, slice S1; owner ruling 2026-11-15: "split
Caddy and the dashboard app at Milestone 3"), offline.

- front: the -front image is Caddy alone. No supervisor, no venv, no fonts and no home app
  are left in its Dockerfile or its rootfs; Caddy is the entrypoint.
- bphome: the home app is a service of the -python-services image, like every other Python
  service (plan Revision 8, call 10): /opt/bp/services/bphome/{run,data/check,data/probe},
  its launcher in /opt/bp/libexec, its venv built from home/requirements.txt in the image's
  builder stage, and its row in the services table.
- bphome's data/check asks one fixed loopback endpoint, the one the app binds (step A
  review 5's rule for every check), and is green only while the home app answers
  /healthz/home with its own line.
tests/unit/test_compose_config.py pins the two compose blocks, tests/unit/test_front_routes.py
Caddy's routes, and tests/container/test_home.py the running containers.
"""

from __future__ import annotations

import http.server
import os
import re
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
FRONT = REPO_ROOT / "images" / "front"
PY = REPO_ROOT / "images" / "python-services"
PY_ROOTFS = PY / "rootfs"
SERVICE_DIR = PY_ROOTFS / "opt" / "bp" / "services" / "bphome"
CHECK = SERVICE_DIR / "data" / "check"
PROBE = SERVICE_DIR / "data" / "probe"
RUN = SERVICE_DIR / "run"
LAUNCHER = PY_ROOTFS / "opt" / "bp" / "libexec" / "bphome-serve"
APP = REPO_ROOT / "home" / "bphome" / "app.py"


def code_of(text: str) -> str:
    """The text without its comment lines."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def tracked(folder: Path) -> list[str]:
    """The files git tracks or would add under ``folder``, relative to it."""
    proc = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "--",
                           str(folder)], cwd=REPO_ROOT, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return sorted(str((REPO_ROOT / line).relative_to(folder)) for line in proc.stdout.splitlines()
                  if (REPO_ROOT / line).exists())


# --- front: Caddy alone ---------------------------------------------------------------------


def test_front_image_is_caddy_alone():
    """The -front image builds Caddy and ships it with its Caddyfile and its health check,
    and nothing else: no s6-overlay, no venv, no fonts, no home app, no launcher. Caddy is
    the entrypoint, so a container of the image runs one process (under Docker's init)."""
    assert tracked(FRONT) == ["Dockerfile", "rootfs/etc/caddy/Caddyfile",
                              "rootfs/opt/bp/bin/healthcheck"]
    code = code_of((FRONT / "Dockerfile").read_text())
    for banned in ("s6", "/init", "venv", "woff2", "plex", "bphome", "home-builder",
                   "pip install", "requirements"):
        assert banned not in code, [line for line in code.splitlines() if banned in line]
    froms = re.findall(r"^FROM (?:--platform=\$BUILDPLATFORM )?\S+(?: AS (\S+))?$", code, re.M)
    assert froms == ["builder", ""], froms
    assert re.findall(r"^(?:ENTRYPOINT|CMD) .*$", code, re.M) == [
        'ENTRYPOINT ["/usr/bin/caddy", "run", "--config", "/etc/caddy/Caddyfile", '
        '"--adapter", "caddyfile"]', "CMD []"]
    assert re.findall(r"^USER (\S+)$", code, re.M) == ["7200:7200"]
    # Caddy still keeps nothing outside the /tmp tmpfs (read-only root).
    env = re.search(r"^ENV (.+)$", re.sub(r"\\\n", " ", code), re.M).group(1)
    for setting in ("HOME=/tmp", "XDG_CONFIG_HOME=/tmp/caddy/config",
                    "XDG_DATA_HOME=/tmp/caddy/data"):
        assert setting in env, setting
    assert "S6_" not in env


def test_front_health_check_needs_no_home_app():
    """The check asks Caddy's own /healthz/front on loopback and reads no secret."""
    text = (FRONT / "rootfs" / "opt" / "bp" / "bin" / "healthcheck").read_text()
    assert "/secrets" not in text
    assert sorted(set(re.findall(r"os\.environ(?:\.get)?[\[(]\s*[\"']([A-Z0-9_]+)", text))) == [
        "BP_CHECK_TIMEOUT", "BP_FRONT_HEALTH_URL"]
    assert 'LOOPBACK = {"127.0.0.1", "::1", "localhost"}' in text


# --- bphome: a service of the -python-services image ------------------------------------------


def test_bphome_service_files():
    """Plan Revision 8, call 10 a: run, data/check and data/probe in /opt/bp/services/bphome,
    which stack-gateway starts as its one child, and the launcher beside the other
    services' launchers. The run script names where the probe credentials are and holds no
    value."""
    assert sorted(p.relative_to(SERVICE_DIR).as_posix() for p in SERVICE_DIR.rglob("*")
                  if p.is_file()) == ["data/check", "data/probe", "run"]
    for path in (RUN, CHECK, LAUNCHER):
        assert os.access(path, os.X_OK), path
    run = RUN.read_text()
    assert run.startswith("#!/bin/sh\n")
    lines = [line for line in run.splitlines() if line and not line.startswith("#")]
    assert lines == ["exec 2>&1", "BP_HOME_SECRETS=/secrets/bphome", "PYTHONDONTWRITEBYTECODE=1",
                     "export BP_HOME_SECRETS PYTHONDONTWRITEBYTECODE",
                     "exec /opt/bp/libexec/bphome-serve"], lines
    launcher = LAUNCHER.read_text()
    assert launcher.startswith("#!/opt/bp/bphome/venv/bin/python3 -I\n")
    assert 'sys.path.insert(0, "/opt/bp/bphome/app")' in launcher
    assert "from bphome.app import serve" in launcher
    assert "os.environ" not in launcher
    table = (PY_ROOTFS / "opt" / "bp" / "etc" / "services").read_text().splitlines()
    assert "bphome 7108" in table


def test_bphome_is_built_into_the_python_services_image():
    """The venv (hash-pinned wheels only, pip removed), the app and the self-hosted fonts are
    built in the image's builder stage from the named context "bphome" (home/), and only
    /opt/bp/bphome and the fonts' licences reach the runtime stage."""
    text = (PY / "Dockerfile").read_text()
    builder, runtime = text.split("\n# --- runtime ", 1)
    for needle in (
            "--mount=type=bind,from=bphome,source=requirements.txt,target=/tmp/bp-home/requirements.txt",
            "python3 -I -m venv /opt/bp/bphome/venv",
            "--require-hashes --only-binary=:all: --no-deps -r /tmp/bp-home/requirements.txt",
            '"$py" -I -m pip check', '"$py" -I -m pip uninstall --yes pip',
            "pip is still in the venv",
            # Task 3.3: cffi's setuptools hook is removed from the venv, so the leftover
            # check needs no exception (the image did not build with it there).
            "rm -f /opt/bp/bphome/venv/lib/python3.14/site-packages/cffi/setuptools_ext.py",
            "COPY --from=bphome bphome /opt/bp/bphome/app/bphome",
            'fetch_verified.py /tmp/bp-build/third-party.lock plex-sans "$TARGETARCH"',
            'fetch_verified.py /tmp/bp-build/third-party.lock plex-sans-condensed "$TARGETARCH"',
            "SIL OPEN FONT LICENSE Version 1.1", "expected 5 fonts",
            "import argon2, cffi, segno, bphome.app, bphome.admin, bphome.setupform, fastapi, "
            "jinja2, pg8000, uvicorn"):
        assert needle in builder, needle
    # Task 3.2: sign-in's native wheels are imported and used once, in the builder and again
    # in the runtime stage (another base layer could lack what they load). Task 3.3: so is
    # segno, which draws the setup page's QR code, and the admin command imports; the
    # runtime stage also reads the placeholder list the app does not start without.
    for stage in (builder, runtime):
        assert stage.count("import argon2, cffi, segno, bphome.app, bphome.admin, bphome.setupform") == 1
        assert stage.count("assert h.verify(h.hash('import check'), 'import check')") == 1
        assert stage.count("assert bphome.setupform.qr_svg('otpauth://totp/import:check')") == 1
    assert "assert bphome.setupform.read_placeholders()" in runtime
    assert "/opt/bp/libexec/bphome-admin; do" in runtime
    for needle in ("COPY --from=builder /opt/bp/bphome /opt/bp/bphome",
                   "COPY --from=builder /fonts/licenses/ /usr/share/licenses/",
                   "/opt/bp/bphome/venv/bin/python3", "/opt/bp/libexec/bphome-serve"):
        assert needle in runtime, needle
    assert "pip install" not in code_of(runtime)
    assert not (FRONT / "rootfs" / "opt" / "bp" / "libexec").exists()
    compose = (REPO_ROOT / "compose.yaml").read_text()
    router = compose[compose.index("\n  event-router:\n"):compose.index("\n  a2a-gateway:\n")]
    assert "        bphome: ./home\n" in router
    assert compose.count("bphome: ./home") == 1


# --- bphome's check: one fixed endpoint, the app's own line ------------------------------------

SHIPPED_ENDPOINT = 'ENDPOINT = ("127.0.0.1", 8001)\n'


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


class FakeHome(http.server.BaseHTTPRequestHandler):
    """Answers GET with the status and body the test sets; records each path."""

    answer: tuple[int, str] = (200, "")
    paths: list[str] = []

    def log_message(self, *args) -> None:  # quiet
        pass

    def do_GET(self) -> None:  # noqa: N802
        FakeHome.paths.append(self.path)
        status, body = FakeHome.answer
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def fake_home():
    FakeHome.paths = []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeHome)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def check_at(tmp_path: Path, port: int) -> Path:
    """A test copy of the shipped check whose one ENDPOINT line names the fake's port (the
    pattern of router_check_at in test_python_services_runtime.py); the image ships no such
    copy."""
    text = CHECK.read_text()
    assert text.count(SHIPPED_ENDPOINT) == 1, "the check's fixed endpoint line moved"
    dest = tmp_path / f"bphome-check-{port}"
    dest.write_text(text.replace(SHIPPED_ENDPOINT, f'ENDPOINT = ("127.0.0.1", {port})\n'))
    dest.chmod(0o755)
    return dest


def run_check(script: Path, env: dict[str, str] | None = None) -> tuple[int, str, str]:
    proc = subprocess.run([sys.executable, "-I", str(script)], capture_output=True, text=True,
                          timeout=30, env={"PATH": os.environ["PATH"], **(env or {})})
    return proc.returncode, proc.stdout, proc.stderr


def test_bphome_check_green_only_while_the_home_app_answers(fake_home, tmp_path):
    """The plan's health contract: exit 0 when the function works, 1 when it is broken, one
    line of reason on stdout. The function is the home app answering /healthz/home with its
    own line while its collector runs; any other status, or a 200 from something that is
    not the home app, is red."""
    check = check_at(tmp_path, fake_home)
    ok = "bphome: ok: the home app answers; the collector started a round 3 s ago"
    FakeHome.answer = (200, ok + "\n")
    assert run_check(check) == (0, ok + "\n", "")
    assert FakeHome.paths == ["/healthz/home"]
    FakeHome.answer = (503, "bphome: the collector stopped\n")
    assert run_check(check) == (1, "bphome: the collector stopped\n", "")
    FakeHome.answer = (503, "")
    assert run_check(check) == (1, "bphome: GET /healthz/home answered 503\n", "")
    # Something else on the port: an HTTP 200 that is not the home app's line.
    FakeHome.answer = (200, '{"status": "ok"}')
    assert run_check(check) == (
        1, "bphome: GET /healthz/home answered 200 without the home app's line\n", "")
    FakeHome.answer = (404, "not found\n")
    assert run_check(check) == (1, "bphome: GET /healthz/home answered 404\n", "")
    code, out, err = run_check(check_at(tmp_path, free_port()))
    assert code == 1 and err == ""
    assert out.startswith("bphome: GET /healthz/home failed: ConnectionRefusedError"), out
    assert out.rstrip().endswith("(is it running?)") and out.count("\n") == 1
    code, out, _ = run_check(check, {"BP_CHECK_REQUEST_TIMEOUT": "soon"})
    assert (code, out) == (1, "bphome: BP_CHECK_REQUEST_TIMEOUT must be a number of seconds\n")


def test_bphome_check_and_app_have_one_fixed_endpoint(fake_home, tmp_path):
    """Step A review 5's rule, for this service: the check's destination is one constant
    line, the app binds the same address, and no variable can move either. The check reads
    only its time limit; the app only where its secrets directory is (a source)."""
    check = CHECK.read_text()
    assert check.count(SHIPPED_ENDPOINT) == 1
    names = sorted(set(re.findall(r"os\.environ(?:\.get)?[\[(]\s*[\"']([A-Z0-9_]+)", check)))
    assert names == ["BP_CHECK_REQUEST_TIMEOUT"], names
    assert "getenv" not in check and "/secrets" not in check and "BP_SECRET" not in check
    app = APP.read_text()
    assert re.search(r'^HOST = "127\.0\.0\.1"$', app, re.M) and re.search(r"^PORT = 8001$", app, re.M)
    assert "host=HOST, port=PORT" in app
    assert sorted(set(re.findall(r"os\.environ(?:\.get)?[\[(]\s*[\"']([A-Z0-9_]+)", app))) == [
        "BP_HOME_SECRETS"]
    # A variable that names another listener changes nothing: the SHIPPED check, with each
    # pointing at a fake that would answer green, sends that fake no request.
    FakeHome.answer = (200, "bphome: ok: fake\n")
    env = {"BP_HOME_URL": f"http://127.0.0.1:{fake_home}", "BP_HOME_PORT": str(fake_home),
           "BP_GATEWAY_FORWARD": f"8180:{fake_home}", "PORT": str(fake_home)}
    _, out, err = run_check(CHECK, env)
    assert FakeHome.paths == [], f"the check sent another listener {len(FakeHome.paths)} requests"
    assert f":{fake_home}" not in out + err, out


def test_bphome_relay_probe_asks_the_home_app_s_own_line():
    """The gateway's relay probe (step A review): GET /healthz/home through the relay must
    answer 200 with the text only the home app's healthy answer holds, so a relay that
    reaches anything else is red. tests/unit/test_bphome.py pins that text in the app."""
    lines = [line for line in PROBE.read_text().splitlines()
             if line.strip() and not line.startswith("#")]
    assert lines == ["path /healthz/home", "status 200", "contains bphome: ok"], lines
    app = APP.read_text()
    assert 'HEALTH_ROUTE = "/healthz/home"' in app
    assert 'f"bphome: ok: the home app answers; ' in app
