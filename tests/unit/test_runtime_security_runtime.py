"""runtime-security's runtime pieces in its -python-services container, offline on loopback
(Task 2.8; plan Revision 8: its own container, no s6).

- data/check against a fake runtime-security: green only when the service answers its
  health, refuses an anonymous request (401, never 503: the token is set) and serves
  the security dashboard with the token; red with one line of reason otherwise; the
  line carries the dashboard's figures; the token never appears;
- runtime-security-serve, the launcher, against a fake app and a fake uvicorn: both
  secrets come from the secret helper, reach the app only at import, are gone from the
  environment before it serves, and the audit forwarder (an outbound HTTP client) is
  switched off; an unusable secret stops it with the helper's reason and never the value;
- fixed destinations (step A review 5, finding 1): the check sends the token only to
  127.0.0.1:8093, the launcher binds that same constant and imports from a constant root,
  so no variable moves either; the tests reach their fakes through copies of the scripts;
- the service directory /opt/bp/services/runtime-security/{run,data/check,data/probe},
  which the gateway runs as its one child, its row (uid 7102) in the image's services
  table, and its data on its volume;
- its relay probe (data/probe, step A review 1) and the real stack-gateway's one verdict
  (review 4): green only when the relay reaches runtime-security's own /health;
- the one secret reader (review 4): the check and the launcher read through the real
  /opt/bp/lib/secret, so a secret under a mode, type or link the reader refuses is never
  used.
tests/container/test_runtime_security.py runs the same pieces in the image.
"""

from __future__ import annotations

import http.client
import http.server
import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOTFS = Path(__file__).resolve().parents[2] / "images" / "python-services" / "rootfs"
SVC = ROOTFS / "opt" / "bp" / "services" / "runtime-security"
SERVICES_TABLE = ROOTFS / "opt" / "bp" / "etc" / "services"
# Plan Revision 8, call 2: runtime-security's uid (= gid) in the python-services image.
UID = "7102"
CHECK = SVC / "data" / "check"
SERVE = ROOTFS / "opt" / "bp" / "libexec" / "runtime-security-serve"
# Shaped like the real values (43 base64url characters); fixtures, not secrets.
ADMIN = "A" * 36 + "EXAMPLE"
JWT = "J" * 36 + "EXAMPLE"
FROM_ENV = "EXAMPLE-value-in-the-start-environment"
# runtime-security 2.0.9's /health lists its components (app/main.py, health()).
COMPONENTS = ("behavioral_monitor", "identity_lifecycle", "memory_integrity",
              "coordination_scorer", "threat_detection", "guardian_agent")


ISSUED_PORTS: set[int] = set()


def free_port() -> int:
    """A free port, never the same one twice: the system may offer a released port again."""
    import socket
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port not in ISSUED_PORTS:
            ISSUED_PORTS.add(port)
            return port


def threat(severity: str) -> dict:
    return {"threat_id": "t", "type": "PROMPT_INJECTION", "severity": severity}


class FakeRuntimeSecurity(http.server.BaseHTTPRequestHandler):
    """Answers like runtime-security v2.0.9; ``behaviour`` switches individual answers. With
    "v1" its /health takes the health/v1 shape (contract, name, checks) beside the older
    fields."""

    behaviour: dict = {}
    seen: list = []

    def log_message(self, *args) -> None:  # quiet
        pass

    def reply(self, status: int, body) -> None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        b = self.behaviour
        self.seen.append((self.path, dict(self.headers)))
        if self.path == "/health":
            health = {"status": b.get("status", "ok"),
                      "service": b.get("service", "runtime-security"), "version": "2.0.9",
                      "components": list(COMPONENTS), "autonomy": "advisory",
                      "audit_forwarder": {"enabled": b.get("forwarding", False)}}
            if b.get("v1"):
                health.update({"contract": "health/v1", "name": "runtime-security",
                               "checks": [{"name": "database", "status": health["status"],
                                           "detail": "security tables readable"}]})
            self.reply(b.get("health_status", 200), health)
        elif self.path == "/api/security/dashboard":
            if b.get("unset"):
                self.reply(503, {"detail": "the admin token is not set"})
            elif b.get("gate_off") or self.headers.get("X-Security-Token") == b.get("token", ADMIN):
                if "raw" in b:
                    self.reply(200, b["raw"])
                    return
                self.reply(b.get("dash_status", 200), b.get("dashboard", {
                    "active_sessions": b.get("sessions", 0), "sessions_sample": [],
                    "recent_threats_24h": b.get("threats", []),
                    "quarantine_count": b.get("quarantined", 0), "quarantine_sample": [],
                    "guardian_actions_recent": [], "autonomy_level": "advisory",
                    "refresh_interval_sec": 30}))
            else:
                self.reply(401, {"detail": "Unauthorized"})
        else:
            self.reply(404, {"detail": "Not Found"})


@pytest.fixture
def service():
    FakeRuntimeSecurity.behaviour = {}
    FakeRuntimeSecurity.seen = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeRuntimeSecurity)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv.server_address[1], FakeRuntimeSecurity.behaviour
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def secret_helper(tmp_path):
    """A stand-in for /opt/bp/lib/secret: the values for runtime-security's two names."""
    def make(admin: str = ADMIN, jwt: str = JWT, rc: int = 0, stderr: str = "") -> Path:
        p = tmp_path / f"secret-{rc}-{len(list(tmp_path.iterdir()))}"
        p.write_text("#!/bin/sh\n"
                     "[ \"$1\" = runtime-security ] || exit 9\n"
                     f"case $2 in admin-token) v='{admin}' ;; jwt-secret) v='{jwt}' ;; *) exit 9 ;; esac\n"
                     f"[ {rc} -eq 0 ] || {{ printf '%s\\n' '{stderr}' >&2; exit {rc}; }}\n"
                     "printf '%s\\n' \"$v\"\n")
        p.chmod(0o755)
        return p
    return make


def run_script(script: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(script)], capture_output=True, text=True,
                          timeout=30, env={"PATH": os.environ["PATH"], **env})


# The shipped check sends the admin token only to runtime-security's fixed loopback endpoint,
# and the launcher binds that same constant (step A review 5, finding 1; event-router's
# pattern): nothing in the environment can point either elsewhere. The tests reach their
# fakes through a copy of the script, written here, whose ENDPOINT line (the check) or
# APP_ROOT line (the launcher, whose uvicorn is a fake) names the fake. The image never ships
# such a copy.
SHIPPED_ENDPOINT = 'ENDPOINT = ("127.0.0.1", 8093)\n'
SHIPPED_APP_ROOT = 'APP_ROOT = "/opt/bp/runtime-security"\n'


def copy_at(script: Path, dest: Path, port: int | None = None,
            app_root: Path | None = None) -> Path:
    """A test copy of ``script`` whose one ENDPOINT line and/or APP_ROOT line names a fake."""
    text = script.read_text()
    if port is not None:
        assert text.count(SHIPPED_ENDPOINT) == 1, f"{script.name}'s fixed endpoint line moved"
        text = text.replace(SHIPPED_ENDPOINT, f'ENDPOINT = ("127.0.0.1", {port})\n')
    if app_root is not None:
        assert text.count(SHIPPED_APP_ROOT) == 1, f"{script.name}'s fixed app root line moved"
        text = text.replace(SHIPPED_APP_ROOT, f"APP_ROOT = {str(app_root)!r}\n")
    dest.write_text(text)
    dest.chmod(0o755)
    return dest


@pytest.fixture
def run_check(tmp_path):
    """run_check(port, env): the check, as a copy whose ENDPOINT is the fake's port."""
    def run(port: int, env: dict[str, str]) -> subprocess.CompletedProcess:
        return run_script(copy_at(CHECK, tmp_path / f"check-{port}", port=port), env)
    return run


def check_env(helper: Path) -> dict[str, str]:
    return {"BP_SECRET": str(helper)}


# --- data/check ----------------------------------------------------------------------


def test_check_green_only_when_everything_works(service, secret_helper, run_check):
    port, _ = service
    proc = run_check(port, check_env(secret_helper()))
    assert (proc.returncode, proc.stdout) == (0, (
        "runtime-security: ok: version 2.0.9, token enforced, autonomy advisory, audit "
        "forwarding off; 0 active sessions, 0 threats in the last 24 h, 0 writes quarantined\n"))
    assert ADMIN not in proc.stdout + proc.stderr
    # The token travels in the header the service documents, never in the path.
    sent = [(path, h.get("X-Security-Token")) for path, h in FakeRuntimeSecurity.seen]
    assert sent == [("/health", None), ("/api/security/dashboard", None),
                    ("/api/security/dashboard", ADMIN)]


def test_check_green_with_a_health_v1_body(service, secret_helper, run_check):
    port, b = service
    b["v1"] = True
    proc = run_check(port, check_env(secret_helper()))
    assert (proc.returncode, proc.stdout) == (0, (
        "runtime-security: ok: version 2.0.9, token enforced, autonomy advisory, audit "
        "forwarding off; 0 active sessions, 0 threats in the last 24 h, 0 writes quarantined\n"))
    assert ADMIN not in proc.stdout + proc.stderr


@pytest.mark.parametrize("behaviour, figures", [
    ({"sessions": 1, "threats": [threat("high")], "quarantined": 1},
     "1 active session, 1 threat in the last 24 h, 1 write quarantined"),
    ({"sessions": 3, "threats": [threat("critical"), threat("high"), threat("critical")],
      "quarantined": 2},
     "3 active sessions, 3 threats in the last 24 h (2 critical), 2 writes quarantined"),
    ({"threats": [threat("high")] * 50},
     "0 active sessions, 50 or more threats in the last 24 h, 0 writes quarantined"),
    ({"forwarding": True}, None),
])
def test_check_reports_the_dashboard_figures(service, secret_helper, run_check, behaviour,
                                             figures):
    port, b = service
    b.update(behaviour)
    proc = run_check(port, check_env(secret_helper()))
    assert proc.returncode == 0, proc.stdout
    if figures is None:
        assert "audit forwarding on;" in proc.stdout
    else:
        assert proc.stdout.endswith(f"; {figures}\n"), proc.stdout


@pytest.mark.parametrize("behaviour, needle", [
    ({"health_status": 500}, "GET /health answered 500"),
    ({"status": "degraded"}, "GET /health reports status 'degraded'"),
    # health/v1: degraded answers 200, down 503; neither is healthy
    ({"v1": True, "status": "degraded"}, "GET /health reports status 'degraded'"),
    ({"v1": True, "status": "down", "health_status": 503}, "GET /health answered 503"),
    ({"v1": True, "status": "down"}, "GET /health reports status 'down'"),
    # whole-branch review 2, finding 2: a service name prints only when it is one of the
    # stack's (event-router's /health has none)
    ({"service": "metrics-engine"}, "GET /health is not runtime-security's (service 'metrics-engine')"),
    ({"service": "event-router"}, "GET /health is not runtime-security's (service unknown)"),
    ({"unset": True}, "the admin token is not set: GET /api/security/dashboard answered 503"),
    ({"gate_off": True}, "the token gate is off: GET /api/security/dashboard without a token "
                         "answered 200"),
    ({"token": "S" * 36 + "EXAMPLE"}, "GET /api/security/dashboard with the token answered 401"),
    ({"raw": b"not json"}, "GET /api/security/dashboard did not return the security dashboard"),
    ({"dashboard": {"active_sessions": "3"}},
     "GET /api/security/dashboard did not return the security dashboard"),
    ({"dashboard": {"active_sessions": True, "recent_threats_24h": [], "quarantine_count": 0}},
     "GET /api/security/dashboard did not return the security dashboard"),
])
def test_check_red_with_a_reason(service, secret_helper, run_check, behaviour, needle):
    port, b = service
    b.update(behaviour)
    proc = run_check(port, check_env(secret_helper()))
    assert (proc.returncode, proc.stdout) == (1, f"runtime-security: {needle}\n")
    assert ADMIN not in proc.stdout + proc.stderr


def test_check_red_when_the_token_is_refused_or_the_service_is_down(service, secret_helper,
                                                                     run_check):
    port, _ = service
    helper = secret_helper(rc=3, stderr="secret: placeholder secret refused: "
                                        "runtime-security/admin-token")
    proc = run_check(port, check_env(helper))
    assert (proc.returncode, proc.stdout) == (
        1, "runtime-security: the admin token is not usable: secret: placeholder secret "
           "refused: runtime-security/admin-token\n")
    proc = run_check(free_port(), check_env(secret_helper()))
    assert proc.returncode == 1
    assert proc.stdout.startswith("runtime-security: GET /health failed: ConnectionRefusedError")
    proc = run_check(port, {"BP_CHECK_REQUEST_TIMEOUT": "soon"})
    assert proc.stdout == ("runtime-security: BP_CHECK_REQUEST_TIMEOUT must be a number of "
                           "seconds\n")


def mimic_service() -> tuple[http.server.ThreadingHTTPServer, list]:
    """Another loopback listener that answers exactly like runtime-security (its /health, the
    401 without a token, the dashboard with ANY token) and records every request with the
    token it carried."""
    seen: list[tuple[str, str | None]] = []

    class Mimic(FakeRuntimeSecurity):
        behaviour: dict = {}

        def do_GET(self) -> None:  # noqa: N802
            seen.append((self.path, self.headers.get("X-Security-Token")))
            if self.path == "/api/security/dashboard" and self.headers.get("X-Security-Token"):
                self.behaviour = {"gate_off": True}
            super().do_GET()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Mimic)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


@pytest.mark.parametrize("variable", ["BP_RUNTIME_SECURITY_URL", "BP_RUNTIME_SECURITY_HOST",
                                      "BP_RUNTIME_SECURITY_PORT"])
def test_check_sends_the_token_only_to_runtime_security_s_fixed_endpoint(secret_helper,
                                                                         variable):
    """Step A review 5, finding 1, for runtime-security: the SHIPPED check, with a variable
    pointing at another loopback listener that mimics runtime-security, sends that listener
    nothing, so not the admin token: the destination is the fixed 127.0.0.1:8093, never
    chosen by the environment."""
    srv, seen = mimic_service()
    try:
        port = srv.server_address[1]
        value = {"BP_RUNTIME_SECURITY_URL": f"http://127.0.0.1:{port}",
                 "BP_RUNTIME_SECURITY_HOST": "127.0.0.1",
                 "BP_RUNTIME_SECURITY_PORT": str(port)}[variable]
        proc = run_script(CHECK, {variable: value, "BP_SECRET": str(secret_helper())})
    finally:
        srv.shutdown()
        srv.server_close()
    assert seen == [], f"the check sent another listener {len(seen)} requests"
    assert f":{port}" not in proc.stdout, proc.stdout
    assert ADMIN not in proc.stdout + proc.stderr


def env_reads(text: str) -> list[str]:
    """Every environment variable a Python script reads by name (os.environ.get(...) or
    os.environ[...] not being assigned)."""
    return sorted(set(re.findall(r"os\.environ(?:\.get\(\s*|\[\s*)[\"']([A-Z0-9_]+)[\"']"
                                 r"(?!\]\s*=[^=])", text)))


def test_check_and_launcher_have_one_fixed_endpoint():
    """Finding 1, by construction: the check's destination is one constant line, the
    launcher binds the same constant and imports from a constant root, and neither reads a
    variable that could move either. The check reads only BP_SECRET (where the secret helper
    is) and BP_CHECK_REQUEST_TIMEOUT; the launcher only BP_SECRET (it removes the audit
    forwarder's two settings and the secrets it set, by the names in its tuples)."""
    check = CHECK.read_text()
    assert check.count(SHIPPED_ENDPOINT) == 1
    assert env_reads(check) == ["BP_CHECK_REQUEST_TIMEOUT", "BP_SECRET"], env_reads(check)
    serve = SERVE.read_text()
    assert serve.count(SHIPPED_ENDPOINT) == 1, "the launcher does not bind the endpoint"
    assert serve.count(SHIPPED_APP_ROOT) == 1
    assert env_reads(serve) == ["BP_SECRET"], env_reads(serve)
    assert "sys.path.insert(0, APP_ROOT)" in serve
    assert "uvicorn.run(app, host=ENDPOINT[0], port=ENDPOINT[1]," in serve
    for text in (check, serve):
        for name in ("getenv", "BP_RUNTIME_SECURITY_URL", "BP_RUNTIME_SECURITY_HOST",
                     "BP_RUNTIME_SECURITY_PORT", "BP_RUNTIME_SECURITY_ROOT", "urlsplit"):
            assert name not in text, name


# --- the launcher ---------------------------------------------------------------------


FAKE_MAIN = """\
import os
SECURITY_ADMIN_TOKEN = os.environ.get("RUNTIME_SECURITY_ADMIN_TOKEN", "")
JWT_SECRET = os.environ.get("RUNTIME_SECURITY_JWT_SECRET", "")
SEEN_AT_IMPORT = {k: os.environ.get(k) for k in (
    "GOVERNANCE_AUDIT_INGEST_URL", "GOVERNANCE_AUDIT_INGEST_HMAC_SECRET")}
app = object()
"""
FAKE_UVICORN = """\
import json, os
import app.main as m

def run(app, **kwargs):
    out = {"kwargs": kwargs, "app_is_the_app": app is m.app,
           "admin_at_import": m.SECURITY_ADMIN_TOKEN, "jwt_at_import": m.JWT_SECRET,
           "forwarder_at_import": m.SEEN_AT_IMPORT,
           "env_now": sorted(k for k in os.environ if k.startswith(("RUNTIME_SECURITY_",
                                                                     "GOVERNANCE_AUDIT_")))}
    print("FAKE-UVICORN " + json.dumps(out), flush=True)
"""


@pytest.fixture
def fake_root(tmp_path) -> Path:
    root = tmp_path / "root"
    (root / "app").mkdir(parents=True)
    (root / "app" / "__init__.py").write_text("")
    (root / "app" / "main.py").write_text(FAKE_MAIN)
    (root / "uvicorn.py").write_text(FAKE_UVICORN)
    return root


def run_serve(root: Path, helper: Path, extra: dict[str, str] | None = None):
    """The launcher, as a copy whose APP_ROOT is the fake root (its app and its uvicorn,
    which prints what it was asked to bind instead of binding)."""
    serve = copy_at(SERVE, root.parent / "serve", app_root=root)
    env = {"PATH": os.environ["PATH"], "BP_SECRET": str(helper), **(extra or {})}
    return subprocess.run([sys.executable, "-I", str(serve)], capture_output=True, text=True,
                          timeout=30, env=env)


def fake_run(proc: subprocess.CompletedProcess) -> dict:
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("FAKE-UVICORN ")]
    assert len(lines) == 1, proc.stdout + proc.stderr
    return json.loads(lines[0][len("FAKE-UVICORN "):])


def test_launcher_hands_both_secrets_to_the_app_only_at_import(fake_root, secret_helper):
    proc = run_serve(fake_root, secret_helper(), {
        "GOVERNANCE_AUDIT_INGEST_URL": "http://receiver.invalid/v1/audit/events",
        "GOVERNANCE_AUDIT_INGEST_HMAC_SECRET": FROM_ENV,
        "RUNTIME_SECURITY_ADMIN_TOKEN": FROM_ENV})
    assert proc.returncode == 0, proc.stderr
    got = fake_run(proc)
    assert got["app_is_the_app"] is True
    # The helper's values win over anything the start environment carried.
    assert (got["admin_at_import"], got["jwt_at_import"]) == (ADMIN, JWT)
    # Gone before the app serves: no child process can inherit them.
    assert got["env_now"] == []
    # Forwarding is off in this build: the app never saw a receiver or its key.
    assert got["forwarder_at_import"] == {"GOVERNANCE_AUDIT_INGEST_URL": None,
                                          "GOVERNANCE_AUDIT_INGEST_HMAC_SECRET": None}
    assert got["kwargs"] == {"host": "127.0.0.1", "port": 8093, "workers": 1,
                             "proxy_headers": False, "server_header": False, "log_level": "info"}
    for value in (ADMIN, JWT, FROM_ENV):
        assert value not in proc.stderr


def test_launcher_gives_its_helpers_none_of_the_start_environments_credentials(fake_root, tmp_path):
    """Review of this branch, HIGH: the forwarder's HMAC value (and any stale copy of the
    service's own two) was still in the launcher's environment when it ran the secret helper,
    so the helper and its reader child inherited it. The helper must see none of them."""
    seen = tmp_path / "helper-environments"
    helper = tmp_path / "recording-helper"
    helper.write_text("#!/bin/sh\n"
                      f"env >> '{seen}'\n"
                      f"case $2 in admin-token) v='{ADMIN}' ;; jwt-secret) v='{JWT}' ;; *) exit 9 ;; esac\n"
                      "printf '%s\\n' \"$v\"\n")
    helper.chmod(0o755)
    stale = {name: FROM_ENV for name in (
        "GOVERNANCE_AUDIT_INGEST_URL", "GOVERNANCE_AUDIT_INGEST_HMAC_SECRET",
        "RUNTIME_SECURITY_ADMIN_TOKEN", "RUNTIME_SECURITY_JWT_SECRET", "SOMETHING_ELSE")}
    proc = run_serve(fake_root, helper, stale)
    assert proc.returncode == 0, proc.stderr
    recorded = seen.read_text()
    assert recorded.count("BP_SECRET=") == 2, "the helper runs once per secret"
    assert FROM_ENV not in recorded, "a helper inherited a value from the start environment"
    names = {line.split("=", 1)[0] for line in recorded.splitlines() if "=" in line}
    assert not {n for n in names if n.startswith(("GOVERNANCE_AUDIT_", "RUNTIME_SECURITY_"))}, names
    # Nor does the second helper call carry the first secret.
    assert ADMIN not in recorded and JWT not in recorded


@pytest.mark.parametrize("old", [
    {"BP_RUNTIME_SECURITY_HOST": "0.0.0.0"}, {"BP_RUNTIME_SECURITY_HOST": "::"},
    {"BP_RUNTIME_SECURITY_PORT": "9999"}, {"BP_RUNTIME_SECURITY_PORT": "not-a-port"},
    {"BP_RUNTIME_SECURITY_ROOT": "OTHER"},
], ids=["host-any", "host-any6", "port", "port-junk", "root"])
def test_launcher_binds_only_its_fixed_endpoint(fake_root, secret_helper, tmp_path, old):
    """Step A review 5, finding 1: the launcher's address is the constant its check sends the
    token to, and its app root a constant, so the old variables (host, port, root) move
    nothing: it still starts the app from APP_ROOT and binds 127.0.0.1:8093. ``OTHER`` is a
    second root whose app refuses to import."""
    other = tmp_path / "other"
    (other / "app").mkdir(parents=True)
    (other / "app" / "__init__.py").write_text("")
    (other / "app" / "main.py").write_text("raise SystemExit('the app root came from the "
                                           "environment')\n")
    extra = {k: (str(other) if v == "OTHER" else v) for k, v in old.items()}
    proc = run_serve(fake_root, secret_helper(), extra)
    assert proc.returncode == 0, proc.stderr
    got = fake_run(proc)
    assert got["app_is_the_app"] is True
    assert (got["kwargs"]["host"], got["kwargs"]["port"]) == ("127.0.0.1", 8093), got["kwargs"]


def test_launcher_stops_on_an_unusable_secret(fake_root, secret_helper):
    helper = secret_helper(rc=4, stderr="secret: secret runtime-security/admin-token is absent")
    proc = run_serve(fake_root, helper)
    assert proc.returncode == 1
    assert proc.stderr.strip() == ("runtime-security-serve: runtime-security/admin-token is not "
                                   "usable: secret: secret runtime-security/admin-token is absent")
    assert "FAKE-UVICORN" not in proc.stdout
    proc = run_serve(fake_root, secret_helper(jwt=""))
    assert proc.returncode == 1
    assert proc.stderr.strip() == "runtime-security-serve: runtime-security/jwt-secret is empty"


def test_launcher_refuses_two_equal_secrets(fake_root, secret_helper):
    proc = run_serve(fake_root, secret_helper(admin=ADMIN, jwt=ADMIN))
    assert proc.returncode == 1
    assert proc.stderr.strip() == ("runtime-security-serve: runtime-security/admin-token and "
                                   "runtime-security/jwt-secret are equal; each must be its own "
                                   "secret")
    assert ADMIN not in proc.stdout + proc.stderr


# --- the service directory -----------------------------------------------------------


def test_service_directory_holds_only_run_and_its_check():
    """Plan Revision 8, call 1: the gateway starts /opt/bp/services/<svc>/run, and data/probe
    is step A's relay probe; nothing of s6 (type, dependencies.d, a bundle entry) is left for
    it."""
    files = sorted(str(p.relative_to(SVC)) for p in SVC.rglob("*") if p.is_file())
    assert files == ["data/check", "data/probe", "run"], files
    assert not (ROOTFS / "etc" / "s6-overlay").exists()
    for script, shebang in ((SVC / "run", "#!/bin/sh\n"), (CHECK, "#!/usr/bin/python3 -I\n"),
                            (SERVE, "#!/opt/bp/runtime-security/venv/bin/python3 -I\n")):
        assert script.read_text().startswith(shebang), script
        assert os.access(script, os.X_OK), script


def test_run_script_puts_the_data_on_its_volume_and_sets_no_secret():
    text = (SVC / "run").read_text()
    lines = [ln for ln in text.splitlines() if ln and not ln.startswith("#")]
    assert lines == [
        "exec 2>&1",
        "SQLITE_PATH=/data/runtime-security/runtime_security.sqlite",
        "AUDIT_DB_PATH=/data/runtime-security/audit_bus.sqlite",
        "GUARDIAN_AUTONOMY=advisory",
        "PYTHONDONTWRITEBYTECODE=1",
        "export SQLITE_PATH AUDIT_DB_PATH GUARDIAN_AUTONOMY PYTHONDONTWRITEBYTECODE",
        "exec /opt/bp/libexec/runtime-security-serve",
    ]
    proc = subprocess.run(["shellcheck", "-s", "sh", str(SVC / "run")], capture_output=True,
                          text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_service_has_its_own_uid_in_the_image_table():
    """Plan Revision 8, call 2: one user per service, uid = gid, from the image's table."""
    rows = [line.split() for line in SERVICES_TABLE.read_text().splitlines()
            if line.strip() and not line.startswith("#")]
    assert ["runtime-security", UID] in rows, rows
    assert [r[1] for r in rows].count(UID) == 1, rows


# --- the relay probe and the one verdict (plan Revision 8, step A reviews 1 and 4) -------

PROBE = SVC / "data" / "probe"
GATEWAY = ROOTFS / "opt" / "bp" / "libexec" / "stack-gateway"
ROUTER_PROBE = ROOTFS / "opt" / "bp" / "services" / "event-router" / "data" / "probe"
# event-router 1.1.3's /health, as its data/check reads it: what a relay pointed at the
# wrong container's port would bring back.
ROUTER_HEALTH = {"status": "ok", "version": "1.1.3", "taxonomy_loaded": True,
                 "routes_loaded": True, "dlq_pending": 0}


def load_gateway():
    loader = importlib.machinery.SourceFileLoader("stack_gateway_rs", str(GATEWAY))
    spec = importlib.util.spec_from_loader("stack_gateway_rs", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_relay_probe_asks_runtime_security_s_own_health():
    """The gateway's verdict sends GET /health through the relay and is green only on 200
    with guardian_agent in the body: one of the components runtime-security's token-free
    /health lists, not a key of event-router's /health nor a word every /health holds."""
    mod = load_gateway()
    probe = mod.read_probe(PROBE)
    assert probe == mod.Probe("/health", (200,), "guardian_agent")
    assert probe.contains in COMPONENTS
    assert probe.contains != mod.read_probe(ROUTER_PROBE).contains
    assert probe.contains not in json.dumps(ROUTER_HEALTH)
    # /health is one of the paths the token gate lets through (app/main.py _PUBLIC_PATHS):
    # the check asks it without a token too.
    assert 'request(target, "/health")' in CHECK.read_text()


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
def rs_verdict(tmp_path):
    """verdict(target) -> (relay port, /healthz status, its text, the /healthz/services
    entry): the real stack-gateway runs runtime-security with the image's own data/probe (a
    child that sleeps and a data/check that passes, so the relay alone decides), relaying to
    127.0.0.1:<target>."""
    procs: list[subprocess.Popen] = []

    def verdict(target: int) -> tuple[int, int, str, dict]:
        services = tmp_path / f"services-{len(procs)}"
        data = services / "runtime-security" / "data"
        data.mkdir(parents=True)
        (data / "probe").write_text(PROBE.read_text())
        for path, body in ((services / "runtime-security" / "run", "exec sleep 600"),
                           (data / "check", "echo 'runtime-security: ok: fine'")):
            path.write_text(f"#!/bin/sh\n{body}\n")
            path.chmod(0o755)
        relay, health = free_port(), free_port()
        env = {"PATH": os.environ["PATH"], "BP_SERVICE": "runtime-security",
               "BP_GATEWAY_FORWARD": f"{relay}:{target}", "BP_GATEWAY_HEALTH": str(health),
               "BP_GATEWAY_LISTEN": "127.0.0.1", "BP_GATEWAY_ALLOW": "front.invalid",
               "BP_SERVICES_DIR": str(services), "BP_GATEWAY_SETTLE": "0"}
        log = tmp_path / f"gateway-{len(procs)}.log"
        with log.open("w") as err:
            proc = subprocess.Popen([sys.executable, "-I", str(GATEWAY)], env=env, stderr=err,
                                    stdout=subprocess.DEVNULL)
        procs.append(proc)
        deadline = time.monotonic() + 15
        while "started runtime-security (pid" not in log.read_text():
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


def test_verdict_green_only_when_the_relay_reaches_runtime_security(rs_verdict, service,
                                                                    fake_router):
    """Step A review 4: the gateway's verdict is the one health judge. With the relay on
    runtime-security (the fake service's /health) it is green; with the relay on
    event-router's /health or on nothing, it is red, though runtime-security's own check
    passes."""
    port, _ = service
    relay, status, text, entry = rs_verdict(port)
    assert (status, entry["state"]) == (200, "green"), (text, entry)
    assert text == (f"stack-gateway: ok: runtime-security: runtime-security: ok: fine; relay "
                    f":{relay} reaches runtime-security (GET /health: HTTP 200, "
                    f"guardian_agent)\n"), text
    relay, status, text, entry = rs_verdict(fake_router)
    assert (status, entry["state"]) == (503, "red"), (text, entry)
    assert entry["reason"] == (
        f"stack-gateway: the relay :{relay} does not reach runtime-security: GET /health "
        f"answered HTTP 200, but the answer does not hold guardian_agent (is "
        f"BP_GATEWAY_FORWARD's target runtime-security's port?)"), entry
    relay, status, text, entry = rs_verdict(free_port())
    assert (status, entry["state"]) == (503, "red"), (text, entry)
    assert entry["reason"].startswith(f"stack-gateway: the relay on 127.0.0.1:{relay} gave no "
                                      f"HTTP answer to GET /health"), entry


# --- the one secret reader (plan Revision 8, step A review 4) -----------------------------

INIT_OPT = ROOTFS.parents[1] / "init" / "rootfs" / "opt" / "bp"
INIT_SECRET = INIT_OPT / "lib" / "secret"
PLACEHOLDERS = INIT_OPT / "etc" / "placeholders.txt"
MODE_CASES = [
    ("file", 0o444, "secret: secret runtime-security/{name} can be read or written by others "
                    "(mode 0444); refused"),
    ("file", 0o660, "secret: secret runtime-security/{name} can be written by its group "
                    "(mode 0660); refused"),
    ("link", 0o440, "secret: secret runtime-security/{name} is a symbolic link; refused"),
    ("fifo", 0o440, "secret: secret runtime-security/{name} is not a regular file"),
    ("file", 0o640, None),
    ("file", 0o440, None),
]


def secrets_dir(tmp_path: Path, odd: str, kind: str, mode: int) -> Path:
    """/secrets as init leaves it for runtime-security (both files 0440), except ``odd``,
    which is written as ``kind`` with ``mode``. Returns the root for BP_SECRETS_DIR."""
    root = tmp_path / "secrets"
    d = root / "runtime-security"
    d.mkdir(parents=True)
    d.chmod(0o750)
    for name, value in (("admin-token", ADMIN), ("jwt-secret", JWT)):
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
    """The real helper, reading under ``root``, with the image's placeholder list."""
    return {"BP_SECRETS_DIR": str(root), "BP_PLACEHOLDERS": str(PLACEHOLDERS)}


@pytest.mark.parametrize("kind, mode, refused", MODE_CASES)
def test_check_sends_the_token_only_under_the_mode_rule(service, tmp_path, run_check, kind,
                                                        mode, refused):
    """Step A review 4, finding 2: data/check reads the admin token through the real
    /opt/bp/lib/secret, so through the one reader (secretfile.py): a token others can read
    (0444) or its group can write (0660), a link or a file that is not regular is refused
    before a byte is sent; group read (0640, 0440 as init writes it) is allowed."""
    port, _ = service
    root = secrets_dir(tmp_path, "admin-token", kind, mode)
    proc = run_check(port, {**check_env(INIT_SECRET), **reader_env(root)})
    assert ADMIN not in proc.stdout + proc.stderr
    sent = [h.get("X-Security-Token") for _, h in FakeRuntimeSecurity.seen]
    if refused is None:
        assert proc.returncode == 0, proc.stdout
        assert proc.stdout.startswith("runtime-security: ok: "), proc.stdout
        assert sent[-1] == ADMIN
    else:
        assert (proc.returncode, proc.stdout) == (
            1, f"runtime-security: the admin token is not usable: "
               f"{refused.format(name='admin-token')}\n"), proc.stdout
        assert ADMIN not in sent


@pytest.mark.parametrize("name", ["admin-token", "jwt-secret"])
@pytest.mark.parametrize("kind, mode, refused", MODE_CASES)
def test_launcher_reads_both_secrets_only_under_the_mode_rule(fake_root, tmp_path, name, kind,
                                                              mode, refused):
    """The launcher reads its admin token and its JWT secret through the real
    /opt/bp/lib/secret: either one under a mode, type or link the reader refuses stops the
    start with the reader's reason; at 0640 and 0440 the app gets both values."""
    root = secrets_dir(tmp_path, name, kind, mode)
    proc = run_serve(fake_root, INIT_SECRET, reader_env(root))
    if refused is None:
        assert proc.returncode == 0, proc.stderr
        got = fake_run(proc)
        assert (got["admin_at_import"], got["jwt_at_import"]) == (ADMIN, JWT)
    else:
        assert proc.returncode == 1, proc.stderr
        assert proc.stderr.strip() == (
            f"runtime-security-serve: runtime-security/{name} is not usable: "
            f"{refused.format(name=name)}"), proc.stderr
        assert "FAKE-UVICORN" not in proc.stdout
    # The fake uvicorn prints what the app saw on stdout; the launcher's own lines never
    # carry a value.
    assert ADMIN not in proc.stderr and JWT not in proc.stderr
