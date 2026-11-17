"""memory's runtime pieces on the -node-services image, offline (Task 2.2, M4, M6, M7).

- memory-setup (M6), the one-shot: for postgres, then qdrant, `bulletproof-memory-init
  <store> --check`; a store already complete is not applied again; a missing one is applied
  and must then pass --check; any other answer stops the run with its status. Both
  credentials come from memory-setup's own directory (copies of memory's Postgres password
  and Qdrant's key; never the governance key), are read first through the real
  /opt/bp/lib/secret, then handed to memory only as *_FILE paths, never as a value.
- memory-serve (M4), the server's launcher: the governance key, memory's Postgres password
  and its copy of Qdrant's key, read through the reader, handed over as *_FILE; Rekor off,
  the proof engine's state on the memory-data volume, every endpoint a constant; started as
  `node dist/index.js` (the bin's target) with stdin /dev/null.
- data/check (M4, M7): green only when the governance HTTP enforces its key and answers
  with the proof engine on, AND the initialiser's --check passes for both stores, so memory
  stays red until memory-setup has completed.
- One environment, built from constants (owner ruling: no variable may choose a host, port,
  URL, interpreter or script used with a credential): no variable of the start
  environment, a proxy, a resolver or NODE_OPTIONS included, reaches Node or the reader,
  and none of the three scripts reads a variable but the check's time limit.
The tests reach their fakes through copies of the scripts whose constant lines (HELPER,
NODE, SECRETS, ENDPOINT) name the fakes; the image never ships such a copy.
tests/container/test_memory.py runs the same pieces in the image.
"""

from __future__ import annotations

import http.server
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
ROOTFS = REPO / "images" / "node-services" / "rootfs"
SERVICE_DIR = ROOTFS / "opt" / "bp" / "services" / "memory"
CHECK = SERVICE_DIR / "data" / "check"
RUN = SERVICE_DIR / "run"
PROBE = SERVICE_DIR / "data" / "probe"
SERVE = ROOTFS / "opt" / "bp" / "libexec" / "memory-serve"
SETUP = ROOTFS / "opt" / "bp" / "libexec" / "memory-setup"
INIT_SECRET = REPO / "images" / "init" / "rootfs" / "opt" / "bp" / "lib" / "secret"
PLACEHOLDERS = REPO / "images" / "init" / "rootfs" / "opt" / "bp" / "etc" / "placeholders.txt"
GATEWAY = REPO / "images" / "python-services" / "rootfs" / "opt" / "bp" / "libexec" / "stack-gateway"

PG_PASSWORD = "p" * 43
QDRANT_KEY = "q" * 43
GOVERNANCE_KEY = "g" * 43
ALL_VALUES = (PG_PASSWORD, QDRANT_KEY, GOVERNANCE_KEY)

# The shipped constant lines a test copy replaces.
SHIPPED_HELPER = 'HELPER = "/opt/bp/lib/secret"\n'
SHIPPED_NODE = 'NODE = "/usr/bin/node"\n'
SHIPPED_ENDPOINT = 'ENDPOINT = ("127.0.0.1", 5681)\n'
SETUP_SECRETS = 'SECRETS = "/secrets/memory-setup"\n'
MEMORY_SECRETS = 'SECRETS = "/secrets/memory"\n'
INIT_JS = "/opt/bp/memory/dist/store-init.js"
SERVER_JS = "/opt/bp/memory/dist/index.js"

# What every Node process of memory gets, and nothing else (the stack's compose names and
# ports, memory's own role and database from step 30-memory-postgres).
STORE_ENV = {
    "PATH": "/usr/bin:/bin",
    "HOME": "/nonexistent",
    "NODE_ENV": "production",
    "BPM_INIT_ALLOWED_HOSTS": "postgres,qdrant",
    "QDRANT_URL": "http://qdrant:6333",
    "CLAUDE_MEMORY_PG_HOST": "postgres",
    "CLAUDE_MEMORY_PG_PORT": "5432",
    "CLAUDE_MEMORY_PG_USER": "memory",
    "CLAUDE_MEMORY_PG_DB": "memory",
}
SERVER_ENV = {
    **{k: v for k, v in STORE_ENV.items() if k != "BPM_INIT_ALLOWED_HOSTS"},
    "GOVERNANCE_BIND_ADDR": "127.0.0.1",
    "GOVERNANCE_HTTP_PORT": "5681",
    "REKOR_ENABLED": "false",
    "PROOF_STATE_DIR": "/data/memory",
    "OLLAMA_URL": "http://front:11434",
    "OLLAMA_HOST": "http://front:11434",
    "RERANK_ENABLED": "false",
    "BPM_REQUIRED_VARS": "GOVERNANCE_API_KEY CLAUDE_MEMORY_PG_PASSWORD QDRANT_API_KEY "
                         "CLAUDE_MEMORY_PG_USER CLAUDE_MEMORY_PG_DB",
}
# A start environment that tries every way to move a credential or load other code.
HOSTILE = {
    "HTTP_PROXY": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9",
    "ALL_PROXY": "http://127.0.0.1:9", "NO_PROXY": "", "NODE_USE_ENV_PROXY": "1",
    "LOCALDOMAIN": "evil.example", "RES_OPTIONS": "ndots:9", "HOSTALIASES": "/tmp/aliases",
    "NODE_OPTIONS": "--require /tmp/evil.js", "NODE_PATH": "/tmp", "NODE_EXTRA_CA_CERTS": "/tmp/ca",
    "QDRANT_URL": "http://evil:6333", "CLAUDE_MEMORY_PG_HOST": "evil",
    "BPM_INIT_ALLOWED_HOSTS": "evil", "OLLAMA_URL": "http://evil:11434",
    "OLLAMA_HOST": "http://evil:11434", "GOVERNANCE_BIND_ADDR": "0.0.0.0",
    "GOVERNANCE_HTTP_PORT": "9", "REKOR_ENABLED": "true", "REKOR_URL": "http://evil",
    "PROOF_STATE_DIR": "/tmp", "GOVERNANCE_API_KEY": "x" * 43, "QDRANT_API_KEY": "x" * 43,
    "A2A_GATEWAY_URL": "http://evil", "RERANK_URL": "http://evil",
    "BP_SECRET": "/tmp/evil-helper", "BP_SECRETS_DIR": "/tmp", "BP_PYTHON": "/tmp/evil-python",
    "BP_PLACEHOLDERS": "/dev/null",
}

# Set inside the fake node itself, not by the script that started it: Python's own locale
# coercion (PEP 538) and, on macOS, CoreFoundation. HOSTILE sets neither, so a script that
# passed its environment on is still caught by every other name.
ADDED_INSIDE_THE_FAKE = ("LC_CTYPE", "__CF_USER_TEXT_ENCODING")

FAKE_NODE = '''#!{python} -I
import json, os, stat, sys, time
LOG = {log!r}
PLAN = {plan!r}
st0, dn = os.fstat(0), os.stat("/dev/null")
rec = {{"argv": sys.argv, "env": dict(os.environ),
       "stdin_devnull": stat.S_ISCHR(st0.st_mode) and st0.st_rdev == dn.st_rdev}}
with open(LOG, "a") as f:
    f.write(json.dumps(rec) + "\\n")
plan = json.load(open(PLAN)) if os.path.exists(PLAN) else {{}}
key = " ".join(sys.argv[2:]) or "server"
steps = plan.get(key, [[0, "", 0]])
step = steps[0]
if len(steps) > 1:
    plan[key] = steps[1:]
    with open(PLAN, "w") as f:
        json.dump(plan, f)
rc, out, sleep = step
if out:
    print(out, flush=True)
time.sleep(sleep)
sys.exit(rc)
'''


def write_secrets(root: Path, service: str, files: dict[str, str], mode: int = 0o440,
                  odd: str | None = None, odd_mode: int | None = None) -> None:
    d = root / service
    d.mkdir(parents=True, exist_ok=True)
    d.chmod(0o750)
    for name, value in files.items():
        p = d / name
        p.write_text(value + "\n")
        p.chmod(odd_mode if name == odd and odd_mode is not None else mode)


class World:
    """A fake node and a reader wrapper in tmp_path; copies of the scripts point at them."""

    def __init__(self, tmp_path: Path):
        self.tmp = tmp_path
        self.log = tmp_path / "node.log"
        self.plan_file = tmp_path / "plan.json"
        self.root = tmp_path / "secrets"
        self.root.mkdir()
        self.node = tmp_path / "fake-node"
        self.node.write_text(FAKE_NODE.format(python=sys.executable, log=str(self.log),
                                              plan=str(self.plan_file)))
        self.node.chmod(0o755)
        self.helper = tmp_path / "secret"
        self.helper.write_text(f"#!/bin/sh\nBP_SECRETS_DIR='{self.root}' "
                               f"BP_PLACEHOLDERS='{PLACEHOLDERS}' exec '{INIT_SECRET}' \"$@\"\n")
        self.helper.chmod(0o755)

    def plan(self, plan: dict) -> None:
        self.plan_file.write_text(json.dumps(plan))

    def calls(self) -> list[dict]:
        if not self.log.exists():
            return []
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        for call in calls:
            for name in ADDED_INSIDE_THE_FAKE:
                call["env"].pop(name, None)
        return calls

    def copy(self, script: Path, secrets_line: str, port: int | None = None) -> Path:
        text = script.read_text()
        for line in (SHIPPED_HELPER, SHIPPED_NODE, secrets_line):
            assert text.count(line) == 1, f"{script.name}: the constant line {line!r} moved"
        text = text.replace(SHIPPED_HELPER, f"HELPER = {str(self.helper)!r}\n")
        text = text.replace(SHIPPED_NODE, f"NODE = {str(self.node)!r}\n")
        service = secrets_line.split('"')[1].rsplit("/", 1)[1]
        text = text.replace(secrets_line, f"SECRETS = {str(self.root / service)!r}\n")
        if port is not None:
            assert text.count(SHIPPED_ENDPOINT) == 1, f"{script.name}: the endpoint line moved"
            text = text.replace(SHIPPED_ENDPOINT, f'ENDPOINT = ("127.0.0.1", {port})\n')
        dest = self.tmp / f"{script.name}-copy"
        dest.write_text(text)
        dest.chmod(0o755)
        return dest

    def run(self, script: Path, env: dict[str, str] | None = None, timeout: float = 60,
            stdin=subprocess.DEVNULL) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-I", str(script)], capture_output=True,
                              text=True, timeout=timeout, stdin=stdin,
                              env={"PATH": os.environ["PATH"], **(env or {})})


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def setup_world(world: World, **kw) -> Path:
    write_secrets(world.root, "memory-setup", {"memory-pg-password": PG_PASSWORD,
                                               "qdrant-api-key": QDRANT_KEY}, **kw)
    return world.copy(SETUP, SETUP_SECRETS)


def steps(calls: list[dict]) -> list[str]:
    return [" ".join(c["argv"][2:]) for c in calls]


def no_value_in(*texts: str) -> None:
    for text in texts:
        for value in ALL_VALUES:
            assert value not in text


# --- memory-setup (M6) -------------------------------------------------------------------


def test_setup_applies_each_missing_store_and_checks_it_before_and_after(world):
    script = setup_world(world)
    world.plan({"postgres --check": [[1, "postgres: missing schema audit", 0], [0, "", 0]],
                "qdrant --check": [[1, "qdrant: missing collection episodes", 0], [0, "", 0]]})
    proc = world.run(script, HOSTILE)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert steps(world.calls()) == ["postgres --check", "postgres", "postgres --check",
                                    "qdrant --check", "qdrant", "qdrant --check"]
    for call in world.calls():
        assert call["argv"][:2] == [str(world.node), INIT_JS]
        assert call["stdin_devnull"], call["argv"]
    assert "memory-setup: done: postgres and qdrant are set up" in proc.stdout
    no_value_in(proc.stdout, proc.stderr, world.log.read_text().replace(
        str(world.root), ""))


def test_setup_skips_a_store_that_is_already_complete(world):
    script = setup_world(world)
    world.plan({"postgres --check": [[0, "postgres: ok", 0]],
                "qdrant --check": [[1, "", 0], [0, "", 0]]})
    proc = world.run(script)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert steps(world.calls()) == ["postgres --check", "qdrant --check", "qdrant",
                                    "qdrant --check"]
    assert "memory-setup: postgres: already set up" in proc.stdout


@pytest.mark.parametrize("plan, want_steps, rc", [
    ({"postgres --check": [[1, "", 0]], "postgres": [[3, "", 0]]},
     ["postgres --check", "postgres"], 3),
    ({"postgres --check": [[2, "", 0]]}, ["postgres --check"], 2),
    ({"postgres --check": [[3, "", 0]]}, ["postgres --check"], 3),
    ({"postgres --check": [[1, "", 0], [1, "postgres: missing table memory.x", 0]]},
     ["postgres --check", "postgres", "postgres --check"], 1),
    ({"postgres --check": [[0, "", 0]], "qdrant --check": [[1, "", 0], [1, "", 0]]},
     ["postgres --check", "qdrant --check", "qdrant", "qdrant --check"], 1),
])
def test_setup_stops_at_the_first_store_that_fails(world, plan, want_steps, rc):
    script = setup_world(world)
    world.plan(plan)
    proc = world.run(script)
    assert proc.returncode == rc, proc.stdout + proc.stderr
    assert steps(world.calls()) == want_steps
    assert "done" not in proc.stdout
    assert proc.stderr.strip().splitlines()[-1].startswith("memory-setup: ")


def test_setup_gives_node_only_constants_and_one_credential_file_per_store(world):
    script = setup_world(world)
    world.plan({"postgres --check": [[0, "", 0]], "qdrant --check": [[0, "", 0]]})
    proc = world.run(script, HOSTILE)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    pg, qd = world.calls()
    own = world.root / "memory-setup"
    assert pg["env"] == {**STORE_ENV,
                         "CLAUDE_MEMORY_PG_PASSWORD_FILE": str(own / "memory-pg-password"),
                         "BPM_REQUIRED_VARS": "CLAUDE_MEMORY_PG_PASSWORD CLAUDE_MEMORY_PG_USER "
                                              "CLAUDE_MEMORY_PG_DB"}
    assert qd["env"] == {**STORE_ENV, "QDRANT_API_KEY_FILE": str(own / "qdrant-api-key"),
                         "BPM_REQUIRED_VARS": "QDRANT_API_KEY"}


@pytest.mark.parametrize("odd, value, mode, reason", [
    ("memory-pg-password", "changeme", 0o440, "placeholder"),
    ("qdrant-api-key", QDRANT_KEY, 0o444, "mode 0444"),
    ("qdrant-api-key", "short", 0o440, "not one base64url key"),
    ("memory-pg-password", None, 0o440, "memory-setup memory-pg-password"),
])
def test_setup_refuses_an_unusable_secret_before_node_runs(world, odd, value, mode, reason):
    files = {"memory-pg-password": PG_PASSWORD, "qdrant-api-key": QDRANT_KEY}
    if value is None:
        del files[odd]
    else:
        files[odd] = value
    write_secrets(world.root, "memory-setup", files, odd=odd, odd_mode=mode)
    proc = world.run(world.copy(SETUP, SETUP_SECRETS))
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert world.calls() == []
    assert reason in proc.stderr, proc.stderr
    no_value_in(proc.stdout, proc.stderr)


# --- memory-serve (M4) -------------------------------------------------------------------


def serve_world(world: World, **kw) -> Path:
    write_secrets(world.root, "memory", {"governance-key": GOVERNANCE_KEY,
                                         "pg-password": PG_PASSWORD,
                                         "qdrant-api-key": QDRANT_KEY}, **kw)
    return world.copy(SERVE, MEMORY_SECRETS)


def test_launcher_starts_the_server_with_files_constants_and_stdin_dev_null(world):
    script = serve_world(world)
    r, w = os.pipe()  # a pipe on stdin would make the server an MCP client's: it must not see it
    try:
        proc = world.run(script, HOSTILE, stdin=r)
    finally:
        os.close(r)
        os.close(w)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    (call,) = world.calls()
    assert call["argv"] == [str(world.node), SERVER_JS]
    assert call["stdin_devnull"]
    own = world.root / "memory"
    assert call["env"] == {**SERVER_ENV,
                           "GOVERNANCE_API_KEY_FILE": str(own / "governance-key"),
                           "CLAUDE_MEMORY_PG_PASSWORD_FILE": str(own / "pg-password"),
                           "QDRANT_API_KEY_FILE": str(own / "qdrant-api-key")}
    no_value_in(proc.stdout, proc.stderr, json.dumps(call["env"]).replace(str(world.root), ""))


@pytest.mark.parametrize("odd", ["governance-key", "pg-password", "qdrant-api-key"])
@pytest.mark.parametrize("mode, value, reason", [
    (0o440, "changeme", "placeholder"),
    (0o660, None, "mode 0660"),
    (0o440, "a,b c", "not one base64url key"),
])
def test_launcher_refuses_an_unusable_secret_before_node_runs(world, odd, mode, value, reason):
    files = {"governance-key": GOVERNANCE_KEY, "pg-password": PG_PASSWORD,
             "qdrant-api-key": QDRANT_KEY}
    if value is not None:
        files[odd] = value
    write_secrets(world.root, "memory", files, odd=odd, odd_mode=mode)
    proc = world.run(world.copy(SERVE, MEMORY_SECRETS))
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert world.calls() == []
    assert f"memory-serve: the memory {odd} secret is not usable" in proc.stderr
    assert reason in proc.stderr, proc.stderr
    no_value_in(proc.stdout, proc.stderr)


# --- data/check (M4, M7) -----------------------------------------------------------------


class FakeMemory(http.server.BaseHTTPRequestHandler):
    """memory 1.1.20's governance bridge: every route 401 {"error":"Unauthorized"} without
    the key; GET /governance/health 200 {"ok": true, "proof_engine": <bool>} with it."""
    behaviour: dict = {}
    seen_keys: list = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        b = FakeMemory.behaviour
        key = self.headers.get("x-api-key")
        FakeMemory.seen_keys.append(key)
        if b.get("status"):
            return self.reply(b["status"], {"error": "boom"})
        if key != GOVERNANCE_KEY and not b.get("gate_off") and not (
                b.get("any_key") and key):
            return self.reply(401, {"error": "Unauthorized"})
        if self.path != "/governance/health":
            return self.reply(404, {"error": "Not found"})
        self.reply(200, {"ok": b.get("ok", True), "proof_engine": b.get("proof_engine", True)})

    def reply(self, status: int, body: dict):
        data = json.dumps(body, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def memory_http():
    FakeMemory.behaviour = {}
    FakeMemory.seen_keys = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeMemory)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], FakeMemory.behaviour
    srv.shutdown()
    srv.server_close()


def check_world(world: World, port: int, **kw) -> Path:
    write_secrets(world.root, "memory", {"governance-key": GOVERNANCE_KEY,
                                         "pg-password": PG_PASSWORD,
                                         "qdrant-api-key": QDRANT_KEY}, **kw)
    return world.copy(CHECK, MEMORY_SECRETS, port=port)


def test_check_green_only_when_the_bridge_and_both_stores_are_set_up(world, memory_http):
    port, _ = memory_http
    world.plan({"postgres --check": [[0, "postgres: ok", 0]],
                "qdrant --check": [[0, "qdrant: ok", 0]]})
    proc = world.run(check_world(world, port), HOSTILE)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout == ("memory: ok: the governance key is enforced, the proof engine is on "
                           "(Rekor off), Postgres and Qdrant are set up\n")
    assert sorted(steps(world.calls())) == ["postgres --check", "qdrant --check"]
    own = world.root / "memory"
    by_store = {c["argv"][2]: c for c in world.calls()}
    assert by_store["postgres"]["env"] == {
        **STORE_ENV, "CLAUDE_MEMORY_PG_PASSWORD_FILE": str(own / "pg-password"),
        "BPM_REQUIRED_VARS": "CLAUDE_MEMORY_PG_PASSWORD CLAUDE_MEMORY_PG_USER CLAUDE_MEMORY_PG_DB"}
    assert by_store["qdrant"]["env"] == {
        **STORE_ENV, "QDRANT_API_KEY_FILE": str(own / "qdrant-api-key"),
        "BPM_REQUIRED_VARS": "QDRANT_API_KEY"}
    # The key went only with the one request that needs it; a wrong one and none before it.
    assert FakeMemory.seen_keys[0] is None and FakeMemory.seen_keys[-1] == GOVERNANCE_KEY
    assert FakeMemory.seen_keys[1] not in (None, GOVERNANCE_KEY)
    no_value_in(proc.stdout, proc.stderr)


@pytest.mark.parametrize("behaviour, plan, needle", [
    ({"gate_off": True}, {}, "the governance key gate is off"),
    ({"any_key": True}, {}, "a wrong governance key was accepted"),
    ({"proof_engine": False}, {}, "the proof engine is not running"),
    ({"ok": False}, {}, "GET /governance/health does not report ok"),
    ({"status": 500}, {}, "GET /governance/health without a key answered 500"),
    ({}, {"postgres --check": [[1, "postgres: missing table audit.recall_traces", 0]]},
     "memory-setup has not completed: postgres: missing table audit.recall_traces"),
    ({}, {"qdrant --check": [[1, "qdrant: missing collection episodes", 0]]},
     "memory-setup has not completed: qdrant: missing collection episodes"),
    ({}, {"qdrant --check": [[3, "", 0]]}, "qdrant: the store check failed (exit 3)"),
    ({}, {"postgres --check": [[2, "", 0]]}, "postgres: the store check was refused (exit 2)"),
    ({}, {"postgres --check": [[0, "", 30]]}, "postgres: the store check timed out"),
])
def test_check_red_with_one_line_of_reason(world, memory_http, behaviour, plan, needle):
    port, b = memory_http
    b.update(behaviour)
    world.plan(plan)
    started = time.monotonic()
    proc = world.run(check_world(world, port))
    assert time.monotonic() - started < 4.0, "the check must answer inside the gateway's 4 s cap"
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert len(proc.stdout.splitlines()) == 1 and proc.stdout.startswith("memory: ")
    assert needle in proc.stdout, proc.stdout
    no_value_in(proc.stdout, proc.stderr)


def test_check_red_when_the_bridge_is_down(world):
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    proc = world.run(check_world(world, port))
    assert proc.returncode == 1
    assert proc.stdout.startswith("memory: GET /governance/health failed: "), proc.stdout
    assert world.calls() == []


@pytest.mark.parametrize("odd", ["governance-key", "pg-password", "qdrant-api-key"])
def test_check_red_when_a_secret_is_unusable(world, memory_http, odd):
    port, _ = memory_http
    proc = world.run(check_world(world, port, odd=odd, odd_mode=0o444))
    assert proc.returncode == 1
    assert proc.stdout.startswith(f"memory: the memory {odd} secret is not usable: "), proc.stdout
    assert GOVERNANCE_KEY not in FakeMemory.seen_keys
    assert world.calls() == []


# --- constants and files -----------------------------------------------------------------


def env_reads(text: str) -> list[str]:
    return sorted(set(re.findall(r"os\.environ(?:\.get\(\s*|\[\s*)[\"']([A-Z0-9_]+)[\"']", text)))


def test_no_script_reads_a_variable_that_could_choose_where_a_credential_goes():
    """Owner ruling: endpoints, the interpreter (NODE) and the scripts (HELPER, the package's
    files) are constants; the check reads only its time limit and the two launchers nothing;
    no script passes its own environment on (each child gets one built from constants)."""
    for script, reads in ((SETUP, []), (SERVE, []), (CHECK, ["BP_CHECK_REQUEST_TIMEOUT"])):
        text = script.read_text()
        assert env_reads(text) == reads, (script.name, env_reads(text))
        assert "getenv" not in text and "environ.copy" not in text and "**os.environ" not in text
        assert text.count(SHIPPED_HELPER) == 1 and text.count(SHIPPED_NODE) == 1, script.name
    assert SERVE.read_text().count(SHIPPED_ENDPOINT) == 1
    assert CHECK.read_text().count(SHIPPED_ENDPOINT) == 1
    assert SETUP.read_text().count(SETUP_SECRETS) == 1
    for script in (SERVE, CHECK):
        assert script.read_text().count(MEMORY_SECRETS) == 1, script.name
    # The setup never holds the governance key; nothing reads another container's directory.
    assert "governance-key" not in SETUP.read_text()
    for script in (SETUP, SERVE, CHECK, RUN):
        text = script.read_text()
        for other in ("/secrets/qdrant", "/secrets/postgres", "/secrets/firststart"):
            assert other not in text, (script.name, other)


def test_service_files_and_interpreters():
    assert sorted(p.relative_to(SERVICE_DIR).as_posix() for p in SERVICE_DIR.rglob("*")
                  if p.is_file()) == ["data/check", "data/probe", "run"]
    run = RUN.read_text()
    assert run.startswith("#!/bin/sh\n")
    assert "exec /opt/bp/libexec/memory-serve" in run.splitlines()
    code = "\n".join(ln for ln in run.splitlines() if not ln.lstrip().startswith("#"))
    assert "/secrets/" not in code and "KEY" not in code and "export" not in code
    for script, shebang in ((CHECK, "#!/usr/bin/python3 -I\n"), (SERVE, "#!/usr/bin/python3 -I\n"),
                            (SETUP, "#!/usr/bin/python3 -I\n"), (RUN, "#!/bin/sh\n")):
        assert script.read_text().startswith(shebang), script
        assert os.access(script, os.X_OK), script
    proc = subprocess.run(["shellcheck", "-s", "sh", str(RUN)], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def load_gateway():
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("stack_gateway_memory", str(GATEWAY))
    spec = importlib.util.spec_from_loader("stack_gateway_memory", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_relay_probe_asks_memory_s_own_unauthenticated_answer():
    """The relay probe carries no credential: memory's bridge answers every request without
    the key 401 {"error":"Unauthorized"} (index.ts governanceRequestHandler at v1.1.20), a
    body no other service of the stack sends, so a relay that reaches anything else is red."""
    probe = load_gateway().read_probe(PROBE)
    assert (probe.path, probe.statuses, probe.contains) == (
        "/governance/health", (401,), '{"error":"Unauthorized"}')
