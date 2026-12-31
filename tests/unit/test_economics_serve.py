"""economics-serve and economics-setup: agent-economics' narrow door and its migrations (v1.0.8).

The component's API gives recording only to its admin role, so no other container gets one of
its tokens: economics-serve takes one kind of record (measured token counts, no text), checks a
token that can do nothing else, and forwards. These tests run the door against a stand-in API,
which keeps one row per record as the table's unique index does (economics-db.cjs); the
container tier runs the real one.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import importlib.machinery
import importlib.util
import json
import re
import shutil
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BP = REPO_ROOT / "images" / "node-services" / "rootfs" / "opt" / "bp"
TOKEN = "t" * 43
SIGNING = "s" * 43
STORE_KEY = "v" * 43
DATABASE_URL = "postgresql://economics:P@postgres:5432/economics"
RECORD = {"id": "0" * 32, "session": "a" * 32, "kind": "main", "model": "claude-opus-4-8",
          "input_tokens": 1200, "output_tokens": 340, "cache_read_tokens": 9000}


def load(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


class StandIn(ThreadingHTTPServer):
    """The component's API: remembers what it got, keeps one row per record name, and does what
    `mode` says: "ok"; "refused" (400, no row); "before" (500, no row); "after" (the row, then
    500, as with Valkey down); "hang" (the row, then no answer in time, as with a hanging
    Valkey)."""
    daemon_threads = True

    def __init__(self):
        self.got: list[tuple[str, str, dict]] = []
        self.rows: list[dict] = []
        self.mode = "ok"
        self.late = threading.Event()
        super().__init__(("127.0.0.1", 0), StandInRequest)

    def store(self, event: dict) -> int:
        if self.mode in ("refused", "before"):
            return 400 if self.mode == "refused" else 500
        name = event.get("override_by")
        if name is not None and name in [row.get("override_by") for row in self.rows]:
            return 500  # the unique index refuses the whole transaction
        self.rows.append(event)
        if self.mode == "hang":
            self.late.wait(5)
        return 201 if self.mode == "ok" else 500


class StandInRequest(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.got.append((self.path, self.headers["Authorization"], body))
        status = self.server.store(body)
        out = json.dumps({"recorded": status == 201, "event_id": "e"}).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
        except OSError:
            pass  # the door has stopped waiting


class Valkey:
    """Valkey's port: "ok" answers a sign-in and a PING, "refuse" the sign-in only with an
    error, "hang" takes the connection and says nothing, "down" is a closed port."""

    def __init__(self, mode: str = "ok"):
        self.mode, self.got = mode, []
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.address = self.sock.getsockname()
        self.held: list[socket.socket] = []
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.held.append(conn)
            if self.mode == "hang":
                continue
            try:
                self.got.append(conn.recv(1024))
                conn.sendall(b"+OK\r\n+PONG\r\n" if self.mode == "ok"
                             else b"-WRONGPASS no\r\n-NOAUTH no\r\n")
                conn.close()
            except OSError:
                pass

    def close(self):
        self.mode = "hang"
        # A close alone does not wake accept() everywhere.
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


@pytest.fixture()
def valkey():
    server = Valkey()
    yield server
    server.close()


def open_door(serve):
    server = serve.Door(("127.0.0.1", 0), SIGNING, STORE_KEY, DATABASE_URL)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture()
def door(monkeypatch, valkey):
    serve = load("economics_serve", BP / "libexec" / "economics-serve")
    api = StandIn()
    threading.Thread(target=api.serve_forever, daemon=True).start()
    monkeypatch.setattr(serve, "API", api.server_address)
    monkeypatch.setattr(serve, "secret", lambda name: TOKEN if name == "ingest-token" else None)
    monkeypatch.setattr(serve, "VALKEY", valkey.address, raising=False)
    monkeypatch.setattr(serve, "API_TIMEOUT_S", 0.5)
    # The database's own answer: whether a row of this name is there.
    monkeypatch.setattr(serve, "is_recorded", lambda name, url: url == DATABASE_URL and name in [
        row.get("override_by") for row in api.rows], raising=False)
    server = open_door(serve)
    server.serve, server.api = serve, api
    yield server
    api.late.set()
    for s in (server, api):
        s.shutdown()
        s.server_close()


def ask(server, body=None, *, method="POST", path="/usage", token: str | None = TOKEN):
    conn = http.client.HTTPConnection(*server.server_address, timeout=5)
    headers = {} if token is None else {"Authorization": f"Bearer {token}"}
    raw = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
    conn.request(method, path, body=raw, headers=headers)
    resp = conn.getresponse()
    out = resp.status, resp.read()
    conn.close()
    return out


def test_a_record_reaches_the_api_with_a_short_lived_token_of_its_own(door):
    status, body = ask(door, RECORD)
    assert (status, json.loads(body)) == (200, {"result": "recorded"})
    [(path, auth, event)] = door.api.got
    assert path == "/economics/events"
    assert event == {"agent_id": "claude-code", "session_id": "a" * 32, "project_id": "workspace",
                     "model": "claude-opus-4-8", "routed_tier": "opus", "event_type": "llm_call",
                     "input_tokens": 1200, "output_tokens": 340, "cache_read_tokens": 9000,
                     "override_by": "bp-usage:" + "0" * 32}
    head, claims, signature = auth.removeprefix("Bearer ").split(".")
    want = hmac.new(SIGNING.encode(), f"{head}.{claims}".encode(), hashlib.sha256).digest()
    assert base64.urlsafe_b64decode(signature + "=") == want
    held = json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))
    assert held["iss"] == "agent-economics" and held["exp"] - held["iat"] == 60
    assert TOKEN not in auth


@pytest.mark.parametrize("token", [None, "", "x" * 43, TOKEN + "t"])
@pytest.mark.parametrize(("method", "path"), [("POST", "/usage"), ("GET", "/"),
                                              ("GET", "/economics/budgets")])
def test_without_the_token_every_request_gets_the_one_refusal(door, token, method, path):
    assert ask(door, method=method, path=path, token=token) == (401, b"bp-economics: refused\n")
    assert door.api.got == []


@pytest.mark.parametrize(("method", "path"), [
    ("GET", "/usage"), ("POST", "/economics/events"), ("PUT", "/economics/budgets"),
    ("GET", "/economics/summary"), ("POST", "/usage/"), ("DELETE", "/usage")])
def test_the_token_opens_nothing_but_the_one_request(door, method, path):
    assert ask(door, RECORD, method=method, path=path)[0] == 404
    assert door.api.got == []


@pytest.mark.parametrize("change", [
    {"prompt": "text"}, {"project_id": "my-project"}, {"file": "a.py"}, {"id": "short"},
    {"session": "/home/bp/projects/secret-plan"}, {"kind": "other"}, {"kind": ["main"]},
    {"model": "claude-opus\nx"}, {"model": "my prompt text"}, {"input_tokens": -1},
    {"input_tokens": 1.5}, {"output_tokens": True}, {"cache_read_tokens": 2**31},
    {"output_tokens": "12"}])
def test_a_record_with_a_text_or_a_wrong_value_is_refused(door, change):
    assert ask(door, {**RECORD, **change})[0] == 400
    assert door.api.got == []


@pytest.mark.parametrize("body", [b"", b"[]", b"null", b"{", b"\xff", b"[" * 2000,
                                  b" " * 2049, {k: v for k, v in RECORD.items() if k != "id"}])
def test_a_body_that_is_no_record_is_refused(door, body):
    assert ask(door, body)[0] == 400
    assert door.api.got == []


@pytest.mark.parametrize("model", ["claude-next-9", "claude-opus-sonnet-1", "claude-opusx-1"])
def test_a_model_without_a_known_price_is_not_recorded_under_a_guess(door, model):
    assert ask(door, {**RECORD, "model": model})[0] == 422
    assert door.api.got == []


@pytest.mark.parametrize(("model", "tier"), [
    ("claude-haiku-4-5-20251001", "haiku"), ("claude-3-5-sonnet-20241022", "sonnet"),
    ("claude-opus-5-6", "opus"), ("claude-fable-5", "fable")])
def test_the_family_in_the_model_id_names_the_price(door, model, tier):
    assert ask(door, {**RECORD, "model": model})[0] == 200
    assert door.api.got[0][2]["routed_tier"] == tier


# --- an id is counted once, whatever fails ---------------------------------------------------


def test_a_repeated_id_is_recorded_once_also_by_a_door_that_was_restarted(door):
    assert json.loads(ask(door, RECORD)[1]) == {"result": "recorded"}
    assert ask(door, RECORD)[0] == 200
    again = open_door(door.serve)
    try:
        assert ask(again, RECORD)[0] == 200
    finally:
        again.shutdown()
        again.server_close()
    assert len(door.api.rows) == 1


@pytest.mark.parametrize("mode", ["after", "hang"])
def test_a_store_that_fails_after_the_row_was_written_does_not_make_a_second_one(door, mode):
    """Valkey fails (after) or hangs once the component has committed the row: the database is
    asked, so the sender hears "recorded" and does not send it again; a repeat adds nothing."""
    door.api.mode = mode
    answers = [ask(door, RECORD) for _ in range(3)]
    assert len(door.api.rows) == 1
    assert [status for status, _ in answers] == [200, 200, 200]


def test_a_lost_answer_about_the_row_is_safe_to_send_again(door, monkeypatch):
    """The database does not answer either: "send it again", and the index keeps one row."""
    door.api.mode = "after"
    known = getattr(door.serve, "is_recorded", None)
    monkeypatch.setattr(door.serve, "is_recorded", lambda name, url: False, raising=False)
    assert ask(door, RECORD)[0] == 503
    door.api.mode = "ok"
    assert ask(door, RECORD)[0] == 503 and len(door.api.rows) == 1
    monkeypatch.setattr(door.serve, "is_recorded", known)
    assert ask(door, RECORD)[0] == 200 and len(door.api.rows) == 1


def test_a_failure_before_the_row_is_not_reported_as_recorded_and_can_be_sent_again(door):
    door.api.mode = "before"
    assert ask(door, RECORD)[0] == 503
    door.api.mode = "ok"
    assert json.loads(ask(door, RECORD)[1]) == {"result": "recorded"}
    assert len(door.api.rows) == 1


@pytest.mark.parametrize("mode", ["down", "hang", "refuse"])
def test_while_valkey_does_not_work_nothing_is_written_and_the_record_waits(door, valkey, mode):
    if mode == "down":
        valkey.close()
    valkey.mode = mode
    began = time.monotonic()
    assert ask(door, RECORD)[0] == 503
    assert time.monotonic() - began < 4 and door.api.got == []


def test_valkey_is_asked_as_the_door_s_own_user(door, valkey):
    assert ask(door, RECORD)[0] == 200
    assert valkey.got == [f"AUTH economics {STORE_KEY}\r\nPING\r\n".encode()]


def test_the_door_answers_before_the_reporter_stops_waiting():
    serve = load("economics_serve", BP / "libexec" / "economics-serve")
    report = (REPO_ROOT / "images/workspace/rootfs/opt/bp/libexec/bp-usage-report").read_text()
    waits = float(re.search(r"^TIMEOUT_S = ([0-9.]+)", report, re.M).group(1))
    # Valkey's connection and its answer, the API, the database.
    assert 2 * serve.VALKEY_TIMEOUT_S + serve.API_TIMEOUT_S + serve.ASK_TIMEOUT_S < waits


@pytest.mark.parametrize(("code", "said"), [(0, True), (3, False), (1, False), (None, False)])
def test_the_database_is_asked_for_the_record_by_name(monkeypatch, capsys, code, said):
    serve = load("economics_serve", BP / "libexec" / "economics-serve")
    seen = []

    def run(argv, **kwargs):
        seen.append({"argv": argv, **kwargs})
        if code is None:
            raise subprocess.TimeoutExpired(argv, 1)
        return subprocess.CompletedProcess(argv, code, "", "")

    monkeypatch.setattr(serve.subprocess, "run", run)
    assert serve.is_recorded("bp-usage:" + "0" * 32, DATABASE_URL) is said
    [call] = seen
    assert call["argv"] == ["/usr/bin/node", "/opt/bp/libexec/economics-db.cjs", "recorded"]
    assert call["input"] == "bp-usage:" + "0" * 32 and call["timeout"] == serve.ASK_TIMEOUT_S
    assert set(call["env"]) == {"PATH", "HOME", "NODE_ENV", "DATABASE_URL"}
    assert "economics:P" not in "".join(capsys.readouterr())


# --- a record that can never be taken --------------------------------------------------------


def test_a_model_id_longer_than_the_table_s_column_is_refused_for_good(door):
    fits = "claude-opus-" + "x" * 38
    assert len(fits) == 50 and ask(door, {**RECORD, "model": fits})[0] == 200
    assert ask(door, {**RECORD, "id": "1" * 32, "model": fits + "x"})[0] == 422
    assert len(door.api.got) == 1


def test_a_record_the_component_calls_wrong_is_refused_for_good(door):
    door.api.mode = "refused"
    assert ask(door, RECORD)[0] == 422 and door.api.rows == []


def test_the_api_s_environment_is_constants_and_its_own_four_secrets(door, monkeypatch):
    monkeypatch.setenv("NODE_OPTIONS", "--require=/tmp/x")
    held = {"pg-password": "P", "jwt-secret": "J", "valkey-economics": "V",
            "event-router-token": "E"}
    env = door.serve.api_env(held)
    assert set(held) == set(door.serve.API_SECRETS)
    assert env["ECONOMICS_BIND_HOST"] == "127.0.0.1"
    assert env["DATABASE_URL"] == "postgresql://economics:P@postgres:5432/economics"
    assert env["REDIS_URL"] == "redis://economics:V@valkey:6379/0"
    assert "NODE_OPTIONS" not in env and "ingest" not in json.dumps(env)


def test_the_probe_and_the_check_name_the_door_s_refusal(door):
    probe = (BP / "services/agent-economics/data/probe").read_text().splitlines()
    marker = next(line.removeprefix("contains ") for line in probe if line.startswith("contains "))
    check = load("economics_check", BP / "services/agent-economics/data/check")
    assert marker + "\n" == door.serve.REFUSED.decode() == check.REFUSED.decode()
    assert (check.ENDPOINT, check.API[1]) == (door.serve.ENDPOINT, 8097)
    assert set(check.HELD) == {"ingest-token", *door.serve.API_SECRETS}


@pytest.mark.parametrize(("mode", "why"), [("ok", None), ("hang", "Valkey"), ("refuse", "Valkey")])
def test_the_check_needs_valkey_s_answer_not_only_its_port(monkeypatch, capsys, valkey, mode, why):
    check = load("economics_check", BP / "services/agent-economics/data/check")
    valkey.mode = mode
    answers = iter([(401, check.REFUSED), (200, b'{"service": "agent-economics"}')])
    monkeypatch.setattr(check, "get", lambda *a: next(answers))
    monkeypatch.setattr(check, "postgres_problem", lambda key: None)
    monkeypatch.setattr(check, "VALKEY", valkey.address, raising=False)
    monkeypatch.setattr(check, "usable", lambda name: None)
    monkeypatch.setattr(check, "secret", lambda name: (STORE_KEY, None), raising=False)
    assert check.main() == (0 if why is None else 1)
    out = capsys.readouterr().out
    assert STORE_KEY not in out and ("ok:" in out if why is None else why in out)


# The pg module's client as economics-db.cjs uses it, against the stand-in's port: it connects
# when the server has said something, and an answer other than "ready" is its refusal.
PORT_PG = """
const net = require('node:net');
exports.Client = class {
  connect() {
    return new Promise((done, failed) => {
      this.socket = net.connect(PORT, '127.0.0.1', () => this.socket.write('hello'));
      this.socket.on('data', (d) => (String(d) === 'ready' ? done() : failed(new Error('no'))));
      this.socket.on('error', failed);
    });
  }
  async query(q) { if (q.text !== 'SELECT 1') throw new Error('not the question'); }
  async end() { this.socket.destroy(); }
};
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
@pytest.mark.parametrize(("status", "body", "postgres_says", "why"), [
    (200, b'{"service": "agent-economics", "status": "ok"}', b"ready", None),
    (200, b'{"service": "agent-economics", "status": "ok"}', b"too many clients", "Postgres"),
    (200, b'{"service": "agent-economics", "status": "ok"}', b"", "Postgres"),
    (200, b'{"service": "agent-economics", "status": "ok"}', None, "Postgres"),
    (503, b'{"service": "agent-economics", "status": "down"}', b"ready", None),
    (503, b'{"service": "agent-economics", "status": "down"}', b"too many clients", "Postgres"),
    (503, b'{"service": "agent-economics", "status": "down"}', b"", "Postgres"),
    (503, b'{"service": "agent-economics", "status": "down"}', None, "Postgres"),
    (503, b'{"service": "other"}', b"ready", "the API behind it"),
    (500, b'{"service": "agent-economics"}', b"ready", "the API behind it")])
def test_the_light_is_postgres_own_answer(tmp_path, monkeypatch, capsys, valkey, status, body,
                                          postgres_says, why):
    """v1.2.0's health answer repeats how its last query went, and an idle stack makes none, so
    the check asks Postgres itself whatever it says, and needs the answer: one that hangs (b""
    here) or has no session left still takes connections. None is a closed port."""
    check = load("economics_check", BP / "services/agent-economics/data/check")
    postgres = socket.create_server(("127.0.0.1", 0))
    address = postgres.getsockname()
    if postgres_says is None:
        postgres.close()

    def serve():
        while postgres_says:
            try:
                conn = postgres.accept()[0]
                if conn.recv(64):
                    conn.sendall(postgres_says)
            except OSError:
                return

    threading.Thread(target=serve, daemon=True).start()
    (tmp_path / "pg.cjs").write_text(PORT_PG.replace("PORT", str(address[1])))
    program = tmp_path / "economics-db.cjs"
    program.write_text((BP / "libexec" / "economics-db.cjs").read_text().replace(
        "/opt/bp/agent-economics/node_modules/pg", str(tmp_path / "pg.cjs")))
    monkeypatch.setattr(check, "NODE", shutil.which("node"), raising=False)
    monkeypatch.setattr(check, "DATABASE", str(program), raising=False)
    answers = iter([(401, check.REFUSED), (status, body)])
    monkeypatch.setattr(check, "get", lambda *a: next(answers))
    monkeypatch.setattr(check, "STORES", (("Postgres", address),), raising=False)
    monkeypatch.setattr(check, "VALKEY", valkey.address)
    monkeypatch.setattr(check, "usable", lambda name: None)
    monkeypatch.setattr(check, "secret", lambda name: (STORE_KEY, None))
    try:
        assert check.main() == (0 if why is None else 1)
    finally:
        postgres.close()
    out = capsys.readouterr().out
    assert STORE_KEY not in out and ("ok:" in out if why is None else why in out)


# --- economics-setup -----------------------------------------------------------------------


@pytest.fixture()
def setup(monkeypatch):
    module = load("economics_setup", BP / "libexec" / "economics-setup")
    module.pauses = []
    monkeypatch.setattr(module, "PAUSE", module.pauses.append)
    monkeypatch.setattr(module, "owner_password", lambda: "O" * 43)
    return module


def runs(module, monkeypatch, codes: list[int]) -> list[dict]:
    seen: list[dict] = []

    def run(argv, **kwargs):
        seen.append({"argv": argv, **kwargs})
        return type("Done", (), {"returncode": codes[len(seen) - 1]})()

    monkeypatch.setattr(module.subprocess, "run", run)
    return seen


def test_the_migrations_run_as_the_owning_role_with_the_password_in_no_argument(
        setup, monkeypatch):
    monkeypatch.setenv("NODE_OPTIONS", "--require=/tmp/x")
    seen = runs(setup, monkeypatch, [0, 0])
    assert setup.main() == 0
    # After the tables, the rule that one record is one row.
    assert [run["argv"] for run in seen] == [
        ["/usr/bin/node", "/opt/bp/agent-economics/dist/run-migrations.js"],
        ["/usr/bin/node", "/opt/bp/libexec/economics-db.cjs", "once"]]
    for run in seen:
        assert run["env"]["DATABASE_URL"] == (
            f"postgresql://economics_owner:{'O' * 43}@postgres:5432/economics")
        assert set(run["env"]) == {"PATH", "HOME", "NODE_ENV", "DATABASE_URL"}


def test_a_failed_run_is_tried_again_and_then_reported(setup, monkeypatch, capsys):
    seen = runs(setup, monkeypatch, [1, 0, 1, 0, 0])
    assert setup.main() == 0 and len(seen) == 5 and setup.pauses == [2, 4]
    seen = runs(setup, monkeypatch, [1] * 5)
    assert setup.main() == 1 and len(seen) == 5
    assert "O" * 43 not in "".join(capsys.readouterr())


def test_without_a_usable_password_nothing_runs(setup, monkeypatch):
    seen = runs(setup, monkeypatch, [])
    monkeypatch.setattr(setup, "owner_password", lambda: None)
    assert setup.main() == 1 and seen == []


# --- economics-db.cjs: the three things the suite itself asks of the database --------------------


FAKE_PG = """
exports.Client = class {
  constructor(options) { this.options = options; }
  async connect() { if (process.env.FAIL) throw Object.assign(new Error('postgres://secret'), {code: 'ECONNREFUSED'}); }
  async query(q) {
    process.stdout.write(JSON.stringify(q) + "\\n");
    return { rows: (q.values || []).includes('bp-usage:' + 'a'.repeat(32)) ? [{}] : [] };
  }
  async end() {}
};
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
@pytest.mark.parametrize(("mode", "name", "fail", "code"), [
    ("recorded", "bp-usage:" + "a" * 32, "", 0), ("recorded", "bp-usage:" + "b" * 32, "", 3),
    ("recorded", "bp-usage:" + "a" * 32, "1", 1), ("recorded", "other", "", 2),
    ("once", "", "", 0), ("once", "", "1", 1), ("answers", "", "", 0), ("answers", "", "1", 1),
    ("drop", "", "", 2)])
def test_the_database_program_does_three_things_and_names_no_password(tmp_path, mode, name, fail,
                                                                      code):
    text = (BP / "libexec" / "economics-db.cjs").read_text()
    module = "/opt/bp/agent-economics/node_modules/pg"
    assert text.count(module) == 1
    (tmp_path / "pg.cjs").write_text(FAKE_PG)
    program = tmp_path / "economics-db.cjs"
    program.write_text(text.replace(module, str(tmp_path / "pg.cjs")))
    done = subprocess.run([shutil.which("node"), str(program), mode], input=name, text=True,
                          capture_output=True, timeout=30,
                          env={"DATABASE_URL": DATABASE_URL, "FAIL": fail})
    assert done.returncode == code, done
    assert "secret" not in done.stdout + done.stderr and "P@" not in done.stdout + done.stderr
    if mode == "once" and code == 0:
        assert "CREATE UNIQUE INDEX IF NOT EXISTS" in done.stdout
        assert "ON cost_events (override_by) WHERE override_by LIKE 'bp-usage:%'" in done.stdout
    if mode == "answers" and code == 0:
        assert json.loads(done.stdout) == {"text": "SELECT 1"}
    if mode == "recorded" and code in (0, 3):
        assert json.loads(done.stdout)["values"] == [name]
