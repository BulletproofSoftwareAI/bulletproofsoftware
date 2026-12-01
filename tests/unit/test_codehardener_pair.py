"""F2: codehardener-pair, offline (owner ruling 2026-11-30, "Own stack, auto-joined").

codehardener-pair (init image, /opt/bp/libexec) connects Code Hardener to the BPS stack: it
waits for Code Hardener's /ready, signs in as its service account (registering it the first
time), and keeps or makes two API keys, stored through /opt/bp/lib/secret --put as
workspace/codehardener-api-key (the conductor) and bphome/codehardener-read-key (the BPS Code
Hardener page). Here it runs as a process against a stand-in Code Hardener API (the routes and
answers of Code Hardener 0.2.2: auth/register, auth/login, api-keys, and a GET per key that
checks the key's permissions) and a stand-in secret helper (files in a temporary directory).
tests/container/test_codehardener.py runs the real thing beside a real stack.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PAIR = REPO_ROOT / "images/init/rootfs/opt/bp/libexec/codehardener-pair"
CONDUCTOR = ["projects:read", "projects:write", "scans:read", "scans:write", "findings:read",
             "reports:read", "reports:write"]
READER = ["projects:read", "scans:read", "findings:read", "reports:read", "dashboard:read"]


class StandIn:
    """Code Hardener 0.2.2's answers for the routes pair uses."""

    def __init__(self) -> None:
        self.users: dict[str, str] = {}
        self.keys: dict[str, list[str]] = {}
        self.calls: list[tuple[str, str]] = []
        self.refuse_register = False
        self.n = 0

    def handle(self, method: str, path: str, auth: str | None, body: dict) -> tuple[int, dict]:
        self.calls.append((method, path))
        if path == "/ready":
            return 200, {"status": "ready"}
        if path == "/api/v1/auth/register" and method == "POST":
            if self.refuse_register or body.get("email") in self.users:
                return 409, {"success": False, "error": {"message": "exists"}}
            self.users[body["email"]] = body["password"]
            return 201, {"success": True, "data": {"tokens": {"accessToken": "jwt-1"}}}
        if path == "/api/v1/auth/login" and method == "POST":
            if self.users.get(body.get("email")) != body.get("password"):
                return 401, {"success": False}
            return 200, {"success": True, "data": {"tokens": {"accessToken": "jwt-2"}}}
        if path == "/api/v1/api-keys" and method == "POST":
            if not (auth or "").startswith("Bearer jwt-"):
                return 403, {"success": False}
            self.n += 1
            key = f"ah_{self.n:08x}_" + "0" * 48
            self.keys[key] = list(body["permissions"])
            return 201, {"success": True, "data": {"key": key, "name": body["name"]}}
        need = {"/api/v1/projects": "projects:read",
                "/api/v1/dashboard/summary": "dashboard:read"}.get(path)
        if need and method == "GET":
            key = (auth or "").removeprefix("ApiKey ")
            if need in self.keys.get(key, []):
                return 200, {"success": True, "data": {}}
            return 401, {"success": False}
        return 404, {"success": False}


@pytest.fixture
def api():
    stand_in = StandIn()

    class Handler(BaseHTTPRequestHandler):
        def _go(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
            status, doc = stand_in.handle(self.command, self.path, self.headers.get("Authorization"),
                                          body)
            raw = json.dumps(doc).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        do_GET = do_POST = _go

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stand_in.url = f"http://127.0.0.1:{server.server_address[1]}"
    yield stand_in
    server.shutdown()


@pytest.fixture
def run(tmp_path, api):
    secrets_dir = tmp_path / "secrets"
    helper = tmp_path / "secret"
    helper.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import pathlib, sys
        root = pathlib.Path({str(secrets_dir)!r})
        if sys.argv[1] == "--put":
            path = root / sys.argv[2] / sys.argv[3]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(sys.stdin.read().strip() + "\\n")
            sys.stderr.write("secret: stored\\n")
            sys.exit(0)
        path = root / sys.argv[1] / sys.argv[2]
        if not path.exists():
            sys.exit(4)
        print(path.read_text().strip())
        """))
    helper.chmod(0o755)
    runner = tmp_path / "run.py"
    runner.write_text(textwrap.dedent(f"""\
        import importlib.machinery, importlib.util, sys
        loader = importlib.machinery.SourceFileLoader("pair", {str(PAIR)!r})
        spec = importlib.util.spec_from_loader("pair", loader)
        m = importlib.util.module_from_spec(spec)
        loader.exec_module(m)
        m.API = {api.url!r}
        m.HELPER = {str(helper)!r}
        m.STATE = {str(tmp_path / "pair" / "account.json")!r}
        m.READY_S = 5.0
        sys.exit(m.main())
        """))

    def go() -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-B", str(runner)], capture_output=True, text=True,
                              timeout=60)

    go.secrets = secrets_dir
    go.state = tmp_path / "pair" / "account.json"
    return go


def stored(run, service: str, name: str) -> str:
    return (run.secrets / service / name).read_text().strip()


def test_the_first_run_registers_and_makes_both_keys(run, api):
    proc = run()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    conductor = stored(run, "workspace", "codehardener-api-key")
    reader = stored(run, "bphome", "codehardener-read-key")
    assert api.keys[conductor] == CONDUCTOR and api.keys[reader] == READER
    assert "registered the service account" in proc.stdout
    account = json.loads(run.state.read_text())
    assert account["email"].endswith(".invalid") and len(account["password"]) >= 32
    assert oct(run.state.stat().st_mode & 0o777) == "0o600"
    for value in (conductor, reader, account["password"], "jwt-1"):
        assert value not in proc.stdout + proc.stderr, "a value reached the output"


def test_a_second_run_keeps_working_keys_and_signs_in_to_nothing(run, api):
    assert run().returncode == 0
    before = (stored(run, "workspace", "codehardener-api-key"),
              stored(run, "bphome", "codehardener-read-key"))
    api.calls.clear()
    proc = run()
    assert proc.returncode == 0, proc.stdout
    assert proc.stdout.count("kept ") == 2
    assert (stored(run, "workspace", "codehardener-api-key"),
            stored(run, "bphome", "codehardener-read-key")) == before
    assert not any(path.startswith("/api/v1/auth/") or path == "/api/v1/api-keys"
                   for _, path in api.calls), api.calls


def test_a_key_that_stopped_working_is_replaced_after_signing_in(run, api):
    assert run().returncode == 0
    old = stored(run, "workspace", "codehardener-api-key")
    del api.keys[old]   # revoked in Code Hardener
    proc = run()
    assert proc.returncode == 0, proc.stdout
    new = stored(run, "workspace", "codehardener-api-key")
    assert new != old and api.keys[new] == CONDUCTOR
    assert "signed in as the service account" in proc.stdout
    assert "kept bphome/codehardener-read-key" in proc.stdout


def test_a_refused_registration_fails_with_exit_1_and_stores_nothing(run, api):
    api.refuse_register = True
    proc = run()
    assert proc.returncode == 1
    assert "registering the service account was refused (HTTP 409)" in proc.stdout
    assert not run.secrets.exists() and not run.state.exists()


def test_the_constants():
    text = PAIR.read_text()
    assert 'API = "http://backend:4000"' in text
    # The one use of the environment: the resolver's variables are removed (RESOLVER).
    assert text.count("os.environ") == 1 and "os.environ.pop(name, None)" in text
    assert "getenv" not in text
    for host in ("bulletproofsoftware.ai", "bulletproofsoftware.tech", "platinumgoose",
                 "codehardener.com"):
        assert host not in text
