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
# The dashboard reads, and starts scans (its Code hardener page); it changes nothing else.
READER = ["projects:read", "scans:read", "scans:write", "findings:read", "reports:read",
          "dashboard:read"]


class StandIn:
    """Code Hardener 0.2.2's answers for the routes pair uses."""

    def __init__(self) -> None:
        self.users: dict[str, str] = {}
        self.keys: dict[str, list[str]] = {}
        self.ids: dict[str, tuple[str, str]] = {}   # key id -> (key, name)
        self.calls: list[tuple[str, str]] = []
        self.refuse_register = False
        self.probe_status: int | None = None        # set: every key probe answers this
        self.state_at_register: list[bool] = []     # was account.json there at each register
        self.state_path = None
        self.n = 0
        self.started = 0                            # scans really started (a body with a project)
        self.scan_answer = (422, {"success": False, "error": {"code": "VALIDATION_ERROR"}})

    def handle(self, method: str, path: str, auth: str | None, body: dict) -> tuple[int, dict]:
        self.calls.append((method, path))
        if path == "/ready":
            return 200, {"status": "ready"}
        if path == "/api/v1/auth/register" and method == "POST":
            self.state_at_register.append(self.state_path is not None and self.state_path.exists())
            if self.refuse_register:
                return 403, {"success": False, "error": {"message": "registration closed"}}
            if body.get("email") in self.users:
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
            key_id = f"00000000-0000-4000-8000-{self.n:012x}"
            self.keys[key] = list(body["permissions"])
            self.ids[key_id] = (key, body["name"])
            return 201, {"success": True, "data": {"id": key_id, "key": key, "name": body["name"]}}
        if path.startswith("/api/v1/api-keys") and (auth or "").startswith("Bearer jwt-"):
            if method == "GET":
                rows = [{"id": i, "name": n} for i, (_, n) in self.ids.items()]
                return 200, {"success": True, "data": {"data": rows, "pagination": {}}}
            if method == "DELETE":
                key_id = path.rsplit("/", 1)[1]
                if key_id not in self.ids:
                    return 404, {"success": False}
                key, _ = self.ids.pop(key_id)
                self.keys.pop(key, None)
                return 200, {"success": True, "data": {}}
        if path == "/api/v1/scans" and method == "POST":
            # The order of Code Hardener's own checks: key, permission, limits, body.
            key = (auth or "").removeprefix("ApiKey ")
            if key not in self.keys:
                return 401, {"success": False}
            if "scans:write" not in self.keys[key]:
                return 403, {"success": False, "error": {
                    "code": "FORBIDDEN",
                    "message": "API key lacks the required permission: scans:write"}}
            self.started += bool(body.get("projectId"))
            return self.scan_answer
        need = {"/api/v1/projects": "projects:read",
                "/api/v1/dashboard/summary": "dashboard:read"}.get(path)
        if need and method == "GET":
            if self.probe_status is not None:
                return self.probe_status, {"success": False}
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

        do_GET = do_POST = do_DELETE = _go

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
    api.state_path = go.state
    go.runner = runner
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


def test_a_refused_registration_fails_with_exit_1_and_stores_no_key(run, api):
    api.refuse_register = True
    proc = run()
    assert proc.returncode == 1
    assert "registering the service account was refused (HTTP 403)" in proc.stdout
    assert not run.secrets.exists()


def test_the_account_is_saved_before_it_is_registered(run, api):
    # A run cut off right after register still holds the password, so the next signs in.
    assert run().returncode == 0
    assert api.state_at_register == [True]
    for name in ("workspace/codehardener-api-key", "bphome/codehardener-read-key"):
        (run.secrets / name).unlink()
    proc = run()
    assert proc.returncode == 0, proc.stdout
    assert "signed in as the service account" in proc.stdout
    assert api.state_at_register == [True]   # no second register


def test_an_account_code_hardener_has_but_pair_lost_says_how_to_start_over(run, api):
    api.users["bps-conductor@bps.invalid"] = "a password pair never had"
    proc = run()
    assert proc.returncode == 1
    assert "Code Hardener already has bps-conductor@bps.invalid" in proc.stdout
    assert "down -v" in proc.stdout and "codehardener-setup.sh again" in proc.stdout
    assert not run.secrets.exists()


def test_a_probe_that_is_not_a_refusal_changes_nothing(run, api):
    assert run().returncode == 0
    before = stored(run, "workspace", "codehardener-api-key")
    api.probe_status = 500
    api.calls.clear()
    proc = run()
    assert proc.returncode == 1, proc.stdout
    assert "answered HTTP 500" in proc.stdout and "nothing was changed" in proc.stdout
    assert stored(run, "workspace", "codehardener-api-key") == before
    assert not any(path.startswith("/api/v1/auth/") or path.startswith("/api/v1/api-keys")
                   for _, path in api.calls), api.calls


def test_a_replaced_key_is_revoked(run, api):
    assert run().returncode == 0
    old = stored(run, "workspace", "codehardener-api-key")
    api.keys[old] = []   # it no longer passes its probe (401), but it is still a key
    proc = run()
    assert proc.returncode == 0, proc.stdout
    assert "revoked an older BPS conductor key" in proc.stdout
    assert old not in api.keys
    names = [n for _, n in api.ids.values()]
    assert names.count("BPS conductor") == 1 and names.count("BPS dashboard") == 1


def test_a_dashboard_key_that_may_only_read_is_replaced_once(run, api):
    """An install from before the dashboard could start scans: its key still reads, so the GET
    alone would keep it. Setup, run again, replaces it and revokes the old one."""
    assert run().returncode == 0
    old = stored(run, "bphome", "codehardener-read-key")
    conductor = stored(run, "workspace", "codehardener-api-key")
    api.keys[old] = [p for p in READER if p != "scans:write"]
    proc = run()
    assert proc.returncode == 0, proc.stdout
    new = stored(run, "bphome", "codehardener-read-key")
    assert new != old and api.keys[new] == READER and old not in api.keys
    assert "may not start scans" in proc.stdout
    assert stored(run, "workspace", "codehardener-api-key") == conductor
    assert run().stdout.count("kept ") == 2
    assert api.started == 0, "the check itself started a scan"


@pytest.mark.parametrize("answer", [
    (429, {"success": False, "error": {"code": "RATE_LIMIT_EXCEEDED", "message": "slow down"}}),
    (403, {"error": "Monthly scan limit reached", "message": "200 of 200 scans used"}),
    (500, {"success": False}),
])
def test_only_the_missing_permission_replaces_a_key_that_reads(run, api, answer):
    assert run().returncode == 0
    before = stored(run, "bphome", "codehardener-read-key")
    api.scan_answer = answer
    proc = run()
    assert proc.returncode == 0, proc.stdout
    assert stored(run, "bphome", "codehardener-read-key") == before


NO_WORD = {"success": False}
OTHER_REASON = {"success": False, "error": {"code": "FORBIDDEN", "message": "Forbidden"}}
# As its middleware/tierEnforcement words it (0.2.2).
LIMIT = {"error": "Monthly scan limit reached",
         "message": "Your free plan allows 20 scans/month. You've used 20. Upgrade for unlimited "
                    "scans."}


@pytest.mark.parametrize("status, doc, unsure", [
    (400, NO_WORD, False), (422, NO_WORD, False), (403, LIMIT, False), (403, OTHER_REASON, True),
    (403, {"message": "Forbidden"}, True), (403, NO_WORD, True),
    (403, {"error": {"message": " "}}, True), (200, NO_WORD, True), (401, NO_WORD, True),
    (404, NO_WORD, True), (405, OTHER_REASON, True), (429, NO_WORD, True),
    (500, NO_WORD, True), (503, NO_WORD, True)])
def test_a_kept_key_is_said_to_work_only_when_the_answer_shows_its_right(run, api, status, doc,
                                                                         unsure):
    """Past the permission: the missing fields (400, 422), or a 403 that names the monthly
    limit. A 403 with any other reason shows nothing."""
    assert run().returncode == 0
    api.scan_answer = (status, doc)
    proc = run()
    assert proc.returncode == 0, proc.stdout
    line = next(x for x in proc.stdout.splitlines() if "kept bphome/codehardener-read-key" in x)
    assert ("(it still works)" in line) is not unsure
    assert (f"HTTP {status}" in line and "run codehardener-setup.sh again" in line) is unsure
    assert "kept workspace/codehardener-api-key (it still works)" in proc.stdout


def test_no_answer_is_exit_1_not_a_storage_failure(run, api, tmp_path):
    text = run.runner.read_text().replace(repr(api.url), repr("http://127.0.0.1:9"))
    text = text.replace("m.READY_S = 5.0", "m.READY_S = 0.5")
    run.runner.write_text(text)
    proc = run()
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "did not answer 200" in proc.stdout
    assert "Traceback" not in proc.stderr


def test_a_helper_that_cannot_run_is_exit_2(run, api):
    text = run.runner.read_text()
    run.runner.write_text(text.replace("m.HELPER = ", "m.HELPER = '/nonexistent/secret' or "))
    proc = run()
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "the secret helper did not run" in proc.stdout
    assert "Traceback" not in proc.stderr


def test_the_constants():
    text = PAIR.read_text()
    assert 'API = "http://backend:4000"' in text
    # The one use of the environment: the resolver's variables are removed (RESOLVER).
    assert text.count("os.environ") == 1 and "os.environ.pop(name, None)" in text
    assert "getenv" not in text
    for host in ("bulletproofsoftware.ai", "bulletproofsoftware.tech", "platinumgoose",
                 "codehardener.com"):
        assert host not in text
