"""economics-serve and economics-setup: agent-economics' narrow door and its migrations (v1.0.8).

The component's API gives recording only to its admin role, so no other container gets one of
its tokens: economics-serve takes one kind of record (measured token counts, no text), checks a
token that can do nothing else, and forwards. These tests run the door against a stand-in API;
the container tier runs the real one.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import importlib.machinery
import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BP = REPO_ROOT / "images" / "node-services" / "rootfs" / "opt" / "bp"
TOKEN = "t" * 43
SIGNING = "s" * 43
RECORD = {"id": "0" * 32, "session": "a" * 32, "kind": "main", "model": "claude-opus-4-8",
          "input_tokens": 1200, "output_tokens": 340, "cache_read_tokens": 9000}


def load(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


class StandIn(ThreadingHTTPServer):
    """The component's API: remembers what it got and answers with `status`."""
    daemon_threads = True

    def __init__(self):
        self.got: list[tuple[str, str, dict]] = []
        self.status = 201
        super().__init__(("127.0.0.1", 0), StandInRequest)


class StandInRequest(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.got.append((self.path, self.headers["Authorization"], body))
        out = json.dumps({"recorded": self.server.status == 201, "event_id": "e"}).encode()
        self.send_response(self.server.status)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


@pytest.fixture()
def door(monkeypatch):
    serve = load("economics_serve", BP / "libexec" / "economics-serve")
    api = StandIn()
    threading.Thread(target=api.serve_forever, daemon=True).start()
    monkeypatch.setattr(serve, "API", api.server_address)
    monkeypatch.setattr(serve, "secret", lambda name: TOKEN if name == "ingest-token" else None)
    server = serve.Door(("127.0.0.1", 0), SIGNING)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    server.serve, server.api = serve, api
    yield server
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
                     "input_tokens": 1200, "output_tokens": 340, "cache_read_tokens": 9000}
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


def test_a_repeated_id_is_recorded_once(door):
    assert json.loads(ask(door, RECORD)[1]) == {"result": "recorded"}
    assert json.loads(ask(door, RECORD)[1]) == {"result": "duplicate"}
    assert len(door.api.got) == 1


def test_a_failure_of_the_api_is_not_reported_as_recorded_and_can_be_sent_again(door):
    door.api.status = 500
    assert ask(door, RECORD)[0] == 503
    door.api.status = 201
    assert json.loads(ask(door, RECORD)[1]) == {"result": "recorded"}


def test_the_memory_of_ids_is_bounded(door, monkeypatch):
    monkeypatch.setattr(door.serve, "MAX_IDS", 2)
    for n in range(5):
        assert ask(door, {**RECORD, "id": f"{n:032x}"})[0] == 200
    assert len(door.ids) == 2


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
    seen = runs(setup, monkeypatch, [0])
    assert setup.main() == 0
    [run] = seen
    assert run["argv"] == ["/usr/bin/node", "/opt/bp/agent-economics/dist/run-migrations.js"]
    assert run["env"]["DATABASE_URL"] == (
        f"postgresql://economics_owner:{'O' * 43}@postgres:5432/economics")
    assert set(run["env"]) == {"PATH", "HOME", "NODE_ENV", "DATABASE_URL"}


def test_a_failed_run_is_tried_again_and_then_reported(setup, monkeypatch, capsys):
    seen = runs(setup, monkeypatch, [1, 1, 0])
    assert setup.main() == 0 and len(seen) == 3 and setup.pauses == [2, 4]
    seen = runs(setup, monkeypatch, [1] * 5)
    assert setup.main() == 1 and len(seen) == 5
    assert "O" * 43 not in "".join(capsys.readouterr())


def test_without_a_usable_password_nothing_runs(setup, monkeypatch):
    seen = runs(setup, monkeypatch, [])
    monkeypatch.setattr(setup, "owner_password", lambda: None)
    assert setup.main() == 1 and seen == []
