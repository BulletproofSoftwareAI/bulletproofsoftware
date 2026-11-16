"""runtime-security's runtime pieces in its -python-services container, offline on loopback
(Task 2.8; plan Revision 8: its own container, no s6).

- data/check against a fake runtime-security: green only when the service answers its
  health, refuses an anonymous request (401, never 503: the token is set) and serves
  the security dashboard with the token; red with one line of reason otherwise; the
  line carries the dashboard's figures; the token never appears;
- runtime-security-serve, the launcher, against a fake app and a fake uvicorn: both
  secrets come from the secret helper, reach the app only at import, are gone from the
  environment before it serves, and the audit forwarder (an outbound HTTP client) is
  switched off; it binds loopback only; an unusable secret stops it with the helper's
  reason and never the value;
- the service directory /opt/bp/services/runtime-security/{run,data/check}, which the
  gateway runs as its one child, its row (uid 7102) in the image's services table, and its
  data on its volume.
tests/container/test_runtime_security.py runs the same pieces in the image.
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


def free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def threat(severity: str) -> dict:
    return {"threat_id": "t", "type": "PROMPT_INJECTION", "severity": severity}


class FakeRuntimeSecurity(http.server.BaseHTTPRequestHandler):
    """Answers like runtime-security v2.0.9; ``behaviour`` switches individual answers."""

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
            self.reply(b.get("health_status", 200), {
                "status": b.get("status", "ok"), "service": b.get("service", "runtime-security"),
                "version": "2.0.9", "autonomy": "advisory",
                "audit_forwarder": {"enabled": b.get("forwarding", False)}})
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


def run_check(env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(CHECK)], capture_output=True, text=True,
                          timeout=30, env={"PATH": os.environ["PATH"], **env})


def check_env(port: int, helper: Path) -> dict[str, str]:
    return {"BP_RUNTIME_SECURITY_URL": f"http://127.0.0.1:{port}", "BP_SECRET": str(helper)}


# --- data/check ----------------------------------------------------------------------


def test_check_green_only_when_everything_works(service, secret_helper):
    port, _ = service
    proc = run_check(check_env(port, secret_helper()))
    assert (proc.returncode, proc.stdout) == (0, (
        "runtime-security: ok: version 2.0.9, token enforced, autonomy advisory, audit "
        "forwarding off; 0 active sessions, 0 threats in the last 24 h, 0 writes quarantined\n"))
    assert ADMIN not in proc.stdout + proc.stderr
    # The token travels in the header the service documents, never in the path.
    sent = [(path, h.get("X-Security-Token")) for path, h in FakeRuntimeSecurity.seen]
    assert sent == [("/health", None), ("/api/security/dashboard", None),
                    ("/api/security/dashboard", ADMIN)]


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
def test_check_reports_the_dashboard_figures(service, secret_helper, behaviour, figures):
    port, b = service
    b.update(behaviour)
    proc = run_check(check_env(port, secret_helper()))
    assert proc.returncode == 0, proc.stdout
    if figures is None:
        assert "audit forwarding on;" in proc.stdout
    else:
        assert proc.stdout.endswith(f"; {figures}\n"), proc.stdout


@pytest.mark.parametrize("behaviour, needle", [
    ({"health_status": 500}, "GET /health answered 500"),
    ({"status": "degraded"}, "GET /health reports status 'degraded'"),
    ({"service": "event-router"}, "GET /health is not runtime-security's (service 'event-router')"),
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
def test_check_red_with_a_reason(service, secret_helper, behaviour, needle):
    port, b = service
    b.update(behaviour)
    proc = run_check(check_env(port, secret_helper()))
    assert (proc.returncode, proc.stdout) == (1, f"runtime-security: {needle}\n")
    assert ADMIN not in proc.stdout + proc.stderr


def test_check_red_when_the_token_is_refused_or_the_service_is_down(service, secret_helper):
    port, _ = service
    helper = secret_helper(rc=3, stderr="secret: placeholder secret refused: "
                                        "runtime-security/admin-token")
    proc = run_check(check_env(port, helper))
    assert (proc.returncode, proc.stdout) == (
        1, "runtime-security: the admin token is not usable: secret: placeholder secret "
           "refused: runtime-security/admin-token\n")
    proc = run_check(check_env(free_port(), secret_helper()))
    assert proc.returncode == 1
    assert proc.stdout.startswith("runtime-security: GET /health failed: ConnectionRefusedError")
    proc = run_check({"BP_RUNTIME_SECURITY_URL": "http://example.invalid:8093"})
    assert proc.returncode == 1 and "not http on loopback" in proc.stdout
    proc = run_check({"BP_RUNTIME_SECURITY_URL": "http://127.0.0.1:8093",
                      "BP_CHECK_REQUEST_TIMEOUT": "soon"})
    assert proc.stdout == ("runtime-security: BP_CHECK_REQUEST_TIMEOUT must be a number of "
                           "seconds\n")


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
    env = {"PATH": os.environ["PATH"], "BP_SECRET": str(helper),
           "BP_RUNTIME_SECURITY_ROOT": str(root), **(extra or {})}
    return subprocess.run([sys.executable, "-I", str(SERVE)], capture_output=True, text=True,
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


@pytest.mark.parametrize("host", ["0.0.0.0", "10.0.0.5", "::", "example.invalid"])
def test_launcher_refuses_a_listener_off_loopback(fake_root, secret_helper, host):
    proc = run_serve(fake_root, secret_helper(), {"BP_RUNTIME_SECURITY_HOST": host})
    assert proc.returncode == 2
    assert proc.stderr.strip() == (f"runtime-security-serve: refusing to listen on {host!r}: "
                                   "only 127.0.0.1 or ::1")
    assert "FAKE-UVICORN" not in proc.stdout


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
    """Plan Revision 8, call 1: the gateway starts /opt/bp/services/<svc>/run; nothing of s6
    (type, dependencies.d, a bundle entry) is left for it."""
    files = sorted(str(p.relative_to(SVC)) for p in SVC.rglob("*") if p.is_file())
    assert files == ["data/check", "run"], files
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
