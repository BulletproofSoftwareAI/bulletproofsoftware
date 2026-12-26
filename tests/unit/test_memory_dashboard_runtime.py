"""memory-dashboard's runtime pieces on the -python-services image, offline (Task 2.2, M8).

- memory-dashboard-serve, the launcher: four credentials from the container's one directory,
  /secrets/memory-dashboard (its session secret and read token, init's copy of memory's
  Postgres password and its derived read-only Qdrant token), each read first through the
  real /opt/bp/lib/secret, then handed to the dashboard only as *_FILE paths; the decisions
  pool is memory's database too, so /health's "decisions_db" means a connection; the
  Memgraph probe is off; every endpoint is a constant; the venv's Python runs uvicorn on
  127.0.0.1:8092 with an environment built only from constants, stdin /dev/null.
- data/check: green only when /health reports the stores connected and Memgraph off, the
  session gate refuses a request without a credential and one with a wrong token, and the
  dashboard holds the stack's read token (GET /health with it answers 403: the token is
  known and kept to its three routes). The token goes only to the dashboard's own endpoint.
- the relay probe: the dashboard's unauthenticated /health, whose "claude_memory_pg" no other
  service's answer carries.
- W12 (2026-11-23): the dashboard runs under /memory, read-only, with the trusted-header
  sign-in on with exactly these settings: the image's root-owned file holding X-Bp-User
  (home/bphome/identity.py's header), DASHBOARD_USER=admin, uvicorn's --no-proxy-headers, no
  FORWARDED_ALLOW_IPS anywhere, compose's environment naming none of them, and the gateway's
  allow list exactly front and bphome; mutants that widen any of it are each named.
The tests reach their fakes through copies of the scripts whose constant lines (HELPER,
PYTHON, SECRETS, ENDPOINT) name the fakes; the image never ships such a copy.
tests/container/test_memory_dashboard.py runs the same pieces in the image.
"""

from __future__ import annotations

import http.server
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
ROOTFS = REPO / "images" / "python-services" / "rootfs"
SERVICE_DIR = ROOTFS / "opt" / "bp" / "services" / "memory-dashboard"
CHECK = SERVICE_DIR / "data" / "check"
RUN = SERVICE_DIR / "run"
PROBE = SERVICE_DIR / "data" / "probe"
SERVE = ROOTFS / "opt" / "bp" / "libexec" / "memory-dashboard-serve"
GATEWAY = ROOTFS / "opt" / "bp" / "libexec" / "stack-gateway"
INIT_SECRET = REPO / "images" / "init" / "rootfs" / "opt" / "bp" / "lib" / "secret"
PLACEHOLDERS = REPO / "images" / "init" / "rootfs" / "opt" / "bp" / "etc" / "placeholders.txt"

SESSION = "s" * 43
READ_TOKEN = "r" * 43
PG_PASSWORD = "p" * 43
# A fixture with the shape of lib/qdrant-token's tokens: header.claims.signature.
QDRANT_TOKEN = ".".join(("FIXTUREheader", "FIXTUREclaims", "q" * 43))
AUDIT_KEY = "a" * 43
ALL_VALUES = (SESSION, READ_TOKEN, PG_PASSWORD, QDRANT_TOKEN, AUDIT_KEY)
FILES = {"session-secret": SESSION, "read-token": READ_TOKEN,
         "memory-pg-password": PG_PASSWORD, "qdrant-token": QDRANT_TOKEN,
         "memory-audit-key": AUDIT_KEY}

SHIPPED_HELPER = 'HELPER = "/opt/bp/lib/secret"\n'
SHIPPED_PYTHON = 'PYTHON = "/opt/bp/memory-dashboard/venv/bin/python3"\n'
SHIPPED_SECRETS = 'SECRETS = "/secrets/memory-dashboard"\n'
SHIPPED_ENDPOINT = 'ENDPOINT = ("127.0.0.1", 8092)\n'

# What the dashboard gets, and nothing else: the stack's compose names and ports, memory's
# role and database (step 30-memory-postgres) for both pools, the relay for Ollama.
DASHBOARD_ENV = {
    "PATH": "/usr/bin:/bin",
    "HOME": "/nonexistent",
    "CONFIG_PATH": "/opt/bp/memory-dashboard/config.yaml",
    "QDRANT_URL": "http://qdrant:6333",
    "OLLAMA_URL": "http://ollama-relay:8180",
    "MEMPG_HOST": "postgres",
    "MEMPG_PORT": "5432",
    "MEMPG_USER": "memory",
    "MEMPG_DB": "memory",
    "DECISIONS_PG_HOST": "postgres",
    "DECISIONS_PG_PORT": "5432",
    "DECISIONS_PG_USER": "memory",
    "DECISIONS_PG_DB": "memory",
    "MEMGRAPH_PROBE_ENABLED": "false",
    "DASHBOARD_BASE_PATH": "/memory",
    "DASHBOARD_READ_ONLY": "true",
    "DASHBOARD_USER": "admin",
    "DASHBOARD_TRUSTED_HEADER_FILE": "/opt/bp/etc/memory-dashboard/trusted-header",
    "BPM_REQUIRED_VARS": "SESSION_SECRET DASHBOARD_READ_TOKEN QDRANT_API_KEY MEMPG_PASSWORD "
                         "DECISIONS_PG_PASSWORD BPM_AUDIT_KEY MEMPG_USER MEMPG_DB "
                         "DECISIONS_PG_USER DECISIONS_PG_DB",
}
ARGV_TAIL = ["-I", "-B", "-m", "uvicorn", "--app-dir", "/opt/bp/memory-dashboard/app",
             "--host", "127.0.0.1", "--port", "8092", "--workers", "1", "--no-proxy-headers",
             "--no-server-header", "--log-level", "info", "main:app"]
# A start environment that tries every way to move a credential or load other code.
HOSTILE = {
    "HTTP_PROXY": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9",
    "ALL_PROXY": "http://127.0.0.1:9", "NO_PROXY": "", "SSL_CERT_FILE": "/tmp/ca",
    "LOCALDOMAIN": "evil.example", "RES_OPTIONS": "ndots:9", "HOSTALIASES": "/tmp/aliases",
    "PYTHONPATH": "/tmp", "PYTHONSTARTUP": "/tmp/evil.py", "PYTHONHOME": "/tmp",
    "CONFIG_PATH": "/tmp/config.yaml", "QDRANT_URL": "http://evil:6333",
    "OLLAMA_URL": "http://evil:11434", "MEMPG_HOST": "evil", "MEMPG_PORT": "9",
    "DECISIONS_PG_HOST": "evil", "MEMGRAPH_HOST": "evil", "MEMGRAPH_PROBE_ENABLED": "true",
    "N8N_HEALTH_URL": "http://evil/healthz", "QDRANT_API_KEY_ALLOWED_HOSTS": "evil",
    "MEMPG_PASSWORD_ALLOWED_HOSTS": "evil", "QDRANT_API_KEY": "x" * 43,
    "SESSION_SECRET": "x" * 43, "DASHBOARD_PASS_HASH": "x" * 43,
    "PGHOST": "evil", "PGPASSFILE": "/tmp/pgpass", "PGSSLMODE": "disable",
    "UVICORN_HOST": "0.0.0.0", "UVICORN_PORT": "9", "FORWARDED_ALLOW_IPS": "*",
    "DASHBOARD_TRUSTED_HEADER_FILE": "/tmp/header", "DASHBOARD_TRUSTED_HEADER": "X-User",
    "BP_SECRET": "/tmp/evil-helper", "BP_SECRETS_DIR": "/tmp", "BP_PYTHON": "/tmp/evil-python",
    "BP_PLACEHOLDERS": "/dev/null",
}
# Set inside the fake Python itself (PEP 538 locale coercion; CoreFoundation on macOS).
ADDED_INSIDE_THE_FAKE = ("LC_CTYPE", "__CF_USER_TEXT_ENCODING")

FAKE_PYTHON = '''#!{python} -I
import json, os, stat, sys
st0, dn = os.fstat(0), os.stat("/dev/null")
with open({log!r}, "a") as f:
    f.write(json.dumps({{"argv": sys.argv, "env": dict(os.environ),
                        "stdin_devnull": stat.S_ISCHR(st0.st_mode) and st0.st_rdev == dn.st_rdev}}) + "\\n")
'''


def write_secrets(root: Path, files: dict[str, str], odd: str | None = None,
                  odd_mode: int | None = None) -> None:
    d = root / "memory-dashboard"
    d.mkdir(parents=True, exist_ok=True)
    d.chmod(0o750)
    for name, value in files.items():
        p = d / name
        p.write_text(value + "\n")
        p.chmod(odd_mode if name == odd and odd_mode is not None else 0o440)


class World:
    def __init__(self, tmp_path: Path):
        self.tmp = tmp_path
        self.log = tmp_path / "python.log"
        self.root = tmp_path / "secrets"
        self.root.mkdir()
        self.python = tmp_path / "fake-python"
        self.python.write_text(FAKE_PYTHON.format(python=sys.executable, log=str(self.log)))
        self.python.chmod(0o755)
        self.helper = tmp_path / "secret"
        self.helper.write_text(f"#!/bin/sh\nBP_SECRETS_DIR='{self.root}' "
                               f"BP_PLACEHOLDERS='{PLACEHOLDERS}' exec '{INIT_SECRET}' \"$@\"\n")
        self.helper.chmod(0o755)

    def calls(self) -> list[dict]:
        if not self.log.exists():
            return []
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        for call in calls:
            for name in ADDED_INSIDE_THE_FAKE:
                call["env"].pop(name, None)
        return calls

    def copy(self, script: Path, port: int | None = None) -> Path:
        text = script.read_text()
        for line in (SHIPPED_HELPER, SHIPPED_SECRETS):
            assert text.count(line) == 1, f"{script.name}: the constant line {line!r} moved"
        text = text.replace(SHIPPED_HELPER, f"HELPER = {str(self.helper)!r}\n")
        text = text.replace(SHIPPED_SECRETS,
                            f"SECRETS = {str(self.root / 'memory-dashboard')!r}\n")
        if SHIPPED_PYTHON in text:
            text = text.replace(SHIPPED_PYTHON, f"PYTHON = {str(self.python)!r}\n")
        if port is not None:
            assert text.count(SHIPPED_ENDPOINT) == 1, f"{script.name}: the endpoint line moved"
            text = text.replace(SHIPPED_ENDPOINT, f'ENDPOINT = ("127.0.0.1", {port})\n')
        dest = self.tmp / f"{script.name}-copy"
        dest.write_text(text)
        dest.chmod(0o755)
        return dest

    def run(self, script: Path, env: dict[str, str] | None = None,
            stdin=subprocess.DEVNULL) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-I", str(script)], capture_output=True,
                              text=True, timeout=60, stdin=stdin,
                              env={"PATH": os.environ["PATH"], **(env or {})})


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def no_value_in(*texts: str) -> None:
    for text in texts:
        for value in ALL_VALUES:
            assert value not in text


# --- the launcher ----------------------------------------------------------------------


def test_launcher_starts_uvicorn_with_files_constants_and_stdin_dev_null(world):
    write_secrets(world.root, FILES)
    r, w = os.pipe()
    try:
        proc = world.run(world.copy(SERVE), HOSTILE, stdin=r)
    finally:
        os.close(r)
        os.close(w)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    (call,) = world.calls()
    assert call["argv"] == [str(world.python), *ARGV_TAIL]
    assert call["stdin_devnull"]
    own = world.root / "memory-dashboard"
    assert call["env"] == {**DASHBOARD_ENV,
                           "SESSION_SECRET_FILE": str(own / "session-secret"),
                           "DASHBOARD_READ_TOKEN_FILE": str(own / "read-token"),
                           "QDRANT_API_KEY_FILE": str(own / "qdrant-token"),
                           "MEMPG_PASSWORD_FILE": str(own / "memory-pg-password"),
                           "DECISIONS_PG_PASSWORD_FILE": str(own / "memory-pg-password"),
                           "BPM_AUDIT_KEY_FILE": str(own / "memory-audit-key")}
    no_value_in(proc.stdout, proc.stderr, json.dumps(call).replace(str(world.root), ""))


@pytest.mark.parametrize("odd", sorted(FILES))
@pytest.mark.parametrize("mode, value, reason", [
    (0o440, "changeme", "placeholder"),
    (0o660, None, "mode 0660"),
    (0o440, "a,b c", "not one"),
])
def test_launcher_refuses_an_unusable_secret_before_the_dashboard_runs(world, odd, mode, value,
                                                                       reason):
    files = dict(FILES)
    if value is not None:
        files[odd] = value
    write_secrets(world.root, files, odd=odd, odd_mode=mode)
    proc = world.run(world.copy(SERVE))
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert world.calls() == []
    assert f"memory-dashboard-serve: the memory-dashboard {odd} secret is not usable" in proc.stderr
    assert reason in proc.stderr, proc.stderr
    no_value_in(proc.stdout, proc.stderr)


def test_launcher_refuses_a_missing_secret(world):
    files = dict(FILES)
    del files["read-token"]
    write_secrets(world.root, files)
    proc = world.run(world.copy(SERVE))
    assert proc.returncode == 1 and world.calls() == []
    assert "the memory-dashboard read-token secret is not usable" in proc.stderr


# --- W12: the trusted-header sign-in is on, with exactly these settings ---------------------
# memory's dashboard (packages/dashboard/app/trusted_header.py, v1.1.22, kept by v1.1.24) signs
# a loopback request in from a header once DASHBOARD_TRUSTED_HEADER_FILE names a root-owned file
# holding the header's name; with the mode on, FORWARDED_ALLOW_IPS refuses the start, and a bare
# DASHBOARD_TRUSTED_HEADER is always refused. The owner's ruling W12 (2026-11-23) turns it on for
# the dashboard inside the home app's frame. So: the launcher names the setting once, with the
# image's file; the file holds the home app's X-Bp-User; DASHBOARD_USER is admin; uvicorn keeps
# --no-proxy-headers and nothing names its forwarders; compose's environment names none of these
# (the launcher's constants alone decide); and the gateway lets in front and bphome only, since
# every relayed request reaches the dashboard from 127.0.0.1.
IDENTITY = REPO / "home" / "bphome" / "identity.py"
HEADER_FILE = "/opt/bp/etc/memory-dashboard/trusted-header"
HEADER_FILE_IN_ROOTFS = ROOTFS / HEADER_FILE.lstrip("/")
FORWARDERS = re.compile(r"FORWARDED_ALLOW_IPS|forwarded-allow-ips|--proxy-headers\b")
HEADER_MODE = re.compile(r"DASHBOARD_TRUSTED_HEADER\w*|DASHBOARD_USER|FORWARDED_ALLOW_IPS"
                         r"|forwarded-allow-ips|--proxy-headers\b")
SHIPPED_HEADER_LINE = 'TRUSTED_HEADER_FILE = "/opt/bp/etc/memory-dashboard/trusted-header"\n'
SHIPPED_ENV_LINE = '    "DASHBOARD_TRUSTED_HEADER_FILE": TRUSTED_HEADER_FILE,\n'


def header_mode_problems(launcher: str, compose_env: dict[str, str], header_file: str) -> list[str]:
    """Every way the launcher, the image's header file or compose's environment for
    memory-dashboard departs from the one shape of the mode W12 turns on; [] when none does."""
    problems = [f"the launcher names {m.group(0)}" for m in FORWARDERS.finditer(launcher)]
    if "--no-proxy-headers" not in launcher:
        problems.append("the launcher does not run uvicorn with --no-proxy-headers")
    if launcher.count(SHIPPED_HEADER_LINE) != 1 or launcher.count(SHIPPED_ENV_LINE) != 1:
        problems.append("the launcher does not name the image's header file exactly once")
    if len(re.findall(r"DASHBOARD_TRUSTED_HEADER\w*", launcher)) != 2:  # the docstring and the env
        problems.append("the launcher names a trusted-header setting other than the file's")
    if launcher.count('    "DASHBOARD_USER": "admin",\n') != 1:
        problems.append("the launcher does not set DASHBOARD_USER to admin")
    if header_file != "X-Bp-User\n":
        problems.append(f"the launcher's header file holds {header_file!r}, not the home app's X-Bp-User")
    for key, value in compose_env.items():
        for m in HEADER_MODE.finditer(f"{key}={value}"):
            problems.append(f"compose's memory-dashboard environment names {m.group(0)}")
    if compose_env.get("BP_GATEWAY_ALLOW") != "front,bphome":
        problems.append("compose lets in more than front and bphome: "
                        f"{compose_env.get('BP_GATEWAY_ALLOW')!r}")
    return problems


def compose_dashboard_env() -> dict[str, str]:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_compose_config import base, services
    return dict(services(base())["memory-dashboard"]["environment"])


def test_the_header_file_is_the_home_app_s_header():
    """The file the image ships names X-Bp-User, home/bphome/identity.py's USER_HEADER, the one
    header /auth/identity hands Caddy (compared through the source: the module is the home
    app's)."""
    assert HEADER_FILE_IN_ROOTFS.read_text() == "X-Bp-User\n"
    source = IDENTITY.read_text()
    assert 'USER_HEADER = "x-bp-user"' in source and 'USER = "admin"' in source


def test_the_trusted_header_mode_is_on_with_exactly_these_settings(world):
    launcher = SERVE.read_text()
    env = compose_dashboard_env()
    header_file = HEADER_FILE_IN_ROOTFS.read_text()
    assert header_mode_problems(launcher, env, header_file) == [], \
        header_mode_problems(launcher, env, header_file)
    assert set(env) == {"BP_SERVICE", "BP_GATEWAY_FORWARD", "BP_GATEWAY_ALLOW"}, env
    # A start environment that tries to move or widen the mode reaches the dashboard without it.
    assert {"DASHBOARD_TRUSTED_HEADER_FILE", "DASHBOARD_TRUSTED_HEADER",
            "FORWARDED_ALLOW_IPS"} <= set(HOSTILE)
    write_secrets(world.root, FILES)
    r, w = os.pipe()
    try:
        proc = world.run(world.copy(SERVE), {**HOSTILE, "DASHBOARD_USER": "root",
                                             "DASHBOARD_BASE_PATH": "/evil",
                                             "DASHBOARD_READ_ONLY": "false"}, stdin=r)
    finally:
        os.close(r)
        os.close(w)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    (call,) = world.calls()
    # What the dashboard was really started with (PR 64 review, Low 1: not the test's own
    # constants): exactly the image's file, the one user, the prefix and read-only mode; no
    # forwarder anywhere; uvicorn with --no-proxy-headers.
    started = call["env"]
    assert started["DASHBOARD_TRUSTED_HEADER_FILE"] == HEADER_FILE
    assert started["DASHBOARD_USER"] == "admin"
    assert started["DASHBOARD_BASE_PATH"] == "/memory" and started["DASHBOARD_READ_ONLY"] == "true"
    assert "DASHBOARD_TRUSTED_HEADER" not in started
    assert not [f"{k}={v}" for k, v in started.items() if FORWARDERS.search(f"{k}={v}")], started
    assert not [a for a in call["argv"] if HEADER_MODE.search(a)], call["argv"]
    assert "--no-proxy-headers" in call["argv"], call["argv"]


@pytest.mark.parametrize("where, mutate", [
    ("launcher", lambda t, e, f: (t.replace('    "MEMGRAPH_PROBE_ENABLED": "false",\n',
                                            '    "MEMGRAPH_PROBE_ENABLED": "false",\n'
                                            '    "FORWARDED_ALLOW_IPS": "127.0.0.1",\n'), e, f)),
    ("launcher", lambda t, e, f: (t.replace('"--no-proxy-headers"', '"--proxy-headers"'), e, f)),
    ("launcher", lambda t, e, f: (t.replace('"--no-proxy-headers"',
                                            '"--forwarded-allow-ips", "*", "--no-proxy-headers"'), e, f)),
    ("launcher", lambda t, e, f: (t.replace(SHIPPED_HEADER_LINE,
                                            'TRUSTED_HEADER_FILE = "/tmp/header"\n'), e, f)),
    ("launcher", lambda t, e, f: (t.replace('    "DASHBOARD_USER": "admin",\n',
                                            '    "DASHBOARD_USER": "root",\n'), e, f)),
    ("launcher", lambda t, e, f: (t.replace('    "MEMGRAPH_PROBE_ENABLED": "false",\n',
                                            '    "MEMGRAPH_PROBE_ENABLED": "false",\n'
                                            '    "DASHBOARD_TRUSTED_HEADER": "X-User",\n'), e, f)),
    ("header file", lambda t, e, f: (t, e, "X-Forwarded-User\n")),
    ("compose", lambda t, e, f: (t, {**e, "DASHBOARD_TRUSTED_HEADER_FILE": "/opt/bp/h"}, f)),
    ("compose", lambda t, e, f: (t, {**e, "FORWARDED_ALLOW_IPS": "*"}, f)),
    ("compose", lambda t, e, f: (t, {**e, "DASHBOARD_USER": "root"}, f)),
    ("compose", lambda t, e, f: (t, {**e, "BP_GATEWAY_ALLOW": "front,bphome,workspace"}, f)),
])
def test_the_rule_fails_when_the_mode_is_widened(where, mutate):
    """Mutants: each widens the mode (another file, header or user, a forwarded peer, another
    caller through the gateway) in one place, and the rule names it."""
    launcher, env = SERVE.read_text(), compose_dashboard_env()
    header_file = HEADER_FILE_IN_ROOTFS.read_text()
    mutated, mutated_env, mutated_file = mutate(launcher, env, header_file)
    assert (mutated, mutated_env, mutated_file) != (launcher, env, header_file), \
        "the mutant changed nothing"
    problems = header_mode_problems(mutated, mutated_env, mutated_file)
    assert problems and all(where in p for p in problems), problems


# --- data/check ------------------------------------------------------------------------


HEALTHY = {"status": "ok", "qdrant": "ok", "ollama": "unreachable", "decisions_db": "ok",
           "claude_memory_pg": "ok", "drm_canary": "ok", "memgraph": "disabled",
           "n8n": "disabled"}
READ_ROUTES = ("/api/stats", "/api/recent", "/api/decisions")


class FakeDashboard(http.server.BaseHTTPRequestHandler):
    """memory v1.1.22's dashboard: the read token is classified first (GET on its three
    routes only, 403 elsewhere, /health included); anything else falls to the session check
    (401 on /api/*), /health is public."""
    behaviour: dict = {}
    seen: list = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        b = FakeDashboard.behaviour
        auth = self.headers.get("authorization")
        FakeDashboard.seen.append((self.path, auth))
        path = self.path.split("?", 1)[0]
        token = b.get("token", READ_TOKEN)
        if token and auth == f"Bearer {token}":
            if path in READ_ROUTES:
                return self.reply(200, {"tier_counts": {}})
            return self.reply(403, {"error": "Forbidden"})
        if path == "/health":
            if b.get("health_status"):
                return self.reply(b["health_status"], {"error": "boom"})
            return self.reply(200, {**HEALTHY, **b.get("health", {})})
        if path.startswith("/api/") and not b.get("gate_off"):
            return self.reply(401, {"error": "Unauthorized"})
        self.reply(200, {"tier_counts": {}})

    def reply(self, status: int, body: dict):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def dashboard():
    FakeDashboard.behaviour = {}
    FakeDashboard.seen = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeDashboard)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], FakeDashboard.behaviour
    srv.shutdown()
    srv.server_close()


def check_world(world: World, port: int, **kw) -> Path:
    write_secrets(world.root, FILES, **kw)
    return world.copy(CHECK, port=port)


def test_check_green_only_when_the_stores_are_connected_and_the_token_is_held(world, dashboard):
    port, _ = dashboard
    proc = world.run(check_world(world, port), HOSTILE)
    assert (proc.returncode, proc.stdout) == (
        0, "memory-dashboard: ok: Qdrant, memory's Postgres and the decisions pool connected; "
           "read token held; Memgraph probe off\n"), proc.stdout + proc.stderr
    # The token went only to the dashboard's own endpoint, on /health (refused there), and
    # the wrong token was not the stack's.
    sent = [auth for _, auth in FakeDashboard.seen if auth]
    assert f"Bearer {READ_TOKEN}" in sent
    assert all(a == f"Bearer {READ_TOKEN}" or READ_TOKEN not in a for a in sent)
    no_value_in(proc.stdout, proc.stderr)


@pytest.mark.parametrize("behaviour, needle", [
    ({"health_status": 500}, "GET /health answered 500"),
    ({"health": {"status": "degraded", "qdrant": "unreachable"}}, "Qdrant is unreachable"),
    ({"health": {"status": "degraded", "claude_memory_pg": "unreachable"}},
     "memory's Postgres is unreachable"),
    ({"health": {"status": "degraded", "decisions_db": "unreachable"}},
     "the decisions pool is unreachable"),
    ({"health": {"memgraph": "unreachable"}}, "the Memgraph probe is on"),
    ({"health": {"status": "degraded"}}, "GET /health reports status 'degraded'"),
    ({"gate_off": True}, "the session gate is off"),
    ({"token": None}, "the dashboard does not hold the stack's read token"),
    ({"token": "t" * 43}, "the dashboard does not hold the stack's read token"),
])
def test_check_red_with_one_line_of_reason(world, dashboard, behaviour, needle):
    port, b = dashboard
    b.update(behaviour)
    proc = world.run(check_world(world, port))
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert proc.stdout.startswith("memory-dashboard: ") and proc.stdout.count("\n") == 1
    assert needle in proc.stdout, proc.stdout
    no_value_in(proc.stdout, proc.stderr)


def test_check_red_when_the_dashboard_is_down(world):
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    proc = world.run(check_world(world, port))
    assert proc.returncode == 1
    assert proc.stdout.startswith("memory-dashboard: GET /health failed: ")


@pytest.mark.parametrize("mode", [0o660, 0o444])
def test_check_red_and_sends_nothing_when_the_read_token_is_unusable(world, dashboard, mode):
    port, _ = dashboard
    proc = world.run(check_world(world, port, odd="read-token", odd_mode=mode))
    assert proc.returncode == 1
    assert proc.stdout.startswith("memory-dashboard: the read token is not usable: ")
    assert [a for _, a in FakeDashboard.seen if a and READ_TOKEN in a] == []


# --- the scripts' rules ------------------------------------------------------------------


def env_reads(text: str) -> list[str]:
    return sorted(set(re.findall(r"os\.environ(?:\.get\(\s*|\[\s*)[\"']([A-Z0-9_]+)[\"']", text)))


def test_no_script_reads_a_variable_that_could_choose_where_a_credential_goes():
    """Owner ruling: the interpreter (PYTHON), the reader (HELPER), the app and every
    endpoint are constants; the launcher reads no variable, the check only its time limit,
    and no script passes its own environment on."""
    for script, reads in ((SERVE, []), (CHECK, ["BP_CHECK_REQUEST_TIMEOUT"])):
        text = script.read_text()
        assert env_reads(text) == reads, (script.name, env_reads(text))
        assert "getenv" not in text and "environ.copy" not in text and "**os.environ" not in text
        assert text.count(SHIPPED_HELPER) == 1 and text.count(SHIPPED_SECRETS) == 1, script.name
    assert SERVE.read_text().count(SHIPPED_PYTHON) == 1
    assert SERVE.read_text().count(SHIPPED_ENDPOINT) == 1
    assert CHECK.read_text().count(SHIPPED_ENDPOINT) == 1
    for script in (SERVE, CHECK, RUN):
        text = script.read_text()
        for other in ("/secrets/qdrant", "/secrets/memory\"", "/secrets/memory/", "/secrets/bphome"):
            assert other not in text, (script.name, other)


def test_service_files_and_interpreters():
    assert sorted(p.relative_to(SERVICE_DIR).as_posix() for p in SERVICE_DIR.rglob("*")
                  if p.is_file()) == ["data/check", "data/probe", "run"]
    run = RUN.read_text()
    assert "exec /opt/bp/libexec/memory-dashboard-serve" in run.splitlines()
    code = "\n".join(ln for ln in run.splitlines() if not ln.lstrip().startswith("#"))
    assert "/secrets/" not in code and "export" not in code
    for script, shebang in ((CHECK, "#!/usr/bin/python3 -I\n"), (SERVE, "#!/usr/bin/python3 -I\n"),
                            (RUN, "#!/bin/sh\n")):
        assert script.read_text().startswith(shebang), script
        assert os.access(script, os.X_OK), script
    proc = subprocess.run(["shellcheck", "-s", "sh", str(RUN)], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_the_build_proves_uvicorn_takes_the_launcher_s_options():
    """The launcher's options exist in the locked uvicorn: the install script asks its --help
    for each, so a uvicorn that dropped one fails the build, not the first start."""
    script = (REPO / "build" / "components" / "memory-dashboard.sh").read_text()
    (loop,) = [ln for ln in script.splitlines() if ln.startswith("for option in ")]
    assert '"$PY" -I -m uvicorn --help' in script and 'die "uvicorn has no option' in script
    asked = loop.removeprefix("for option in ").removesuffix("; do").split()
    assert sorted(asked) == sorted(a for a in ARGV_TAIL if a.startswith("--")), asked


def load_gateway():
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("stack_gateway_dashboard", str(GATEWAY))
    spec = importlib.util.spec_from_loader("stack_gateway_dashboard", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_relay_probe_asks_the_dashboard_s_own_public_health():
    """The relay probe carries no credential: the dashboard's /health is public, and its
    "claude_memory_pg" field is in no other service's answer, so a relay that reaches
    anything else is red."""
    probe = load_gateway().read_probe(PROBE)
    assert (probe.path, probe.statuses, probe.contains) == ("/health", (200,), "claude_memory_pg")
