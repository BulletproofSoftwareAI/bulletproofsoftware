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

import base64
import http.server
import json
import os
import re
import stat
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
AUDIT_KEY = "k" * 43
# Plan task G5: the bytes 0 to 31 as memory's agent seed, and init's copy of the gateway's key.
AGENT_SEED = base64.urlsafe_b64encode(bytes(range(32))).rstrip(b"=").decode()
A2A_KEY = "a" * 43
ALL_VALUES = (PG_PASSWORD, QDRANT_KEY, GOVERNANCE_KEY, AUDIT_KEY, AGENT_SEED, A2A_KEY)
# RFC 8410: an Ed25519 private key as PKCS#8 is this prefix and the 32 raw bytes.
PKCS8_ED25519 = bytes.fromhex("302e020100300506032b657004220420")

# The shipped constant lines a test copy replaces.
SHIPPED_HELPER = 'HELPER = "/opt/bp/lib/secret"\n'
SHIPPED_NODE = 'NODE = "/usr/bin/node"\n'
SHIPPED_ENDPOINT = 'ENDPOINT = ("127.0.0.1", 5681)\n'
SETUP_SECRETS = 'SECRETS = "/secrets/memory-setup"\n'
MEMORY_SECRETS = 'SECRETS = "/secrets/memory"\n'
SHIPPED_AGENT_KEY = 'AGENT_KEY_FILE = "/tmp/memory-agent.pem"\n'
SHIPPED_DELEGATION = 'DELEGATION = "/secrets/memory-delegation"\n'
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
    "OLLAMA_URL": "http://ollama-relay:8180",
    "OLLAMA_HOST": "http://ollama-relay:8180",
    "RERANK_ENABLED": "false",
    "BPM_REQUIRED_VARS": "GOVERNANCE_API_KEY CLAUDE_MEMORY_PG_PASSWORD QDRANT_API_KEY "
                         "BPM_AUDIT_KEY CLAUDE_MEMORY_PG_USER CLAUDE_MEMORY_PG_DB",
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
    "A2A_GATEWAY_API_KEY": "x" * 43, "A2A_GATEWAY_API_KEY_ALLOWED_HOSTS": "evil",
    "AAB_AGENT_KEY_FILE": "/tmp/evil", "AAB_AGENT_CLASS": "evil", "BPM_A2A_OVER_HTTP": "true",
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
        self.helper_log = tmp_path / "helper.log"  # each read's service and name, no value
        self.helper.write_text(f"#!/bin/sh\necho \"$*\" >> '{self.helper_log}'\n"
                               f"BP_SECRETS_DIR='{self.root}' "
                               f"BP_PLACEHOLDERS='{PLACEHOLDERS}' exec '{INIT_SECRET}' \"$@\"\n")
        self.helper.chmod(0o755)
        self.pause_log = tmp_path / "pauses.log"
        self.agent_key = tmp_path / "memory-agent.pem"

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

    def reads(self) -> list[str]:
        """The reader's invocations, in order: `<service> <name>`."""
        return self.helper_log.read_text().splitlines() if self.helper_log.exists() else []

    def pauses(self) -> list[float]:
        """The pauses a setup copy asked for, in seconds, in order (none was slept)."""
        if not self.pause_log.exists():
            return []
        return [float(s) for s in self.pause_log.read_text().split()]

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
        if script == SERVE:  # the signing key goes to tmp_path, never to this machine's /tmp
            assert text.count(SHIPPED_AGENT_KEY) == 1, f"{script.name}: the agent key line moved"
            text = text.replace(SHIPPED_AGENT_KEY, f"AGENT_KEY_FILE = {str(self.agent_key)!r}\n")
            assert text.count(SHIPPED_DELEGATION) == 1, f"{script.name}: the switch line moved"
            text = text.replace(SHIPPED_DELEGATION,
                                f"DELEGATION = {str(self.root / 'memory-delegation')!r}\n")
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


# memory-setup's pause between attempts and the clock of a step's time limit: a setup copy
# replaces both, so no test sleeps. Each pause asked for is logged and moves the copy's clock
# on by as much, as a real pause would.
SHIPPED_PAUSE = "PAUSE = time.sleep\n"
SHIPPED_CLOCK = "CLOCK = time.monotonic\n"
SHIPPED_CHECK_TIMEOUT = "CHECK_TIMEOUT_S = 120\n"
FAKE_PAUSE = '''_PAUSED = []


def PAUSE(seconds):
    _PAUSED.append(seconds)
    with open({log!r}, "a") as f:
        f.write(f"{{seconds}}\\n")
'''
FAKE_CLOCK = "def CLOCK():\n    return time.monotonic() + sum(_PAUSED)\n"
ATTEMPTS = 5
PAUSES_S = (2, 4, 8, 16)
RETRY_LINE = re.compile(r"^memory-setup: .* \(attempt \d+ of \d+\); .*$", re.M)


def setup_world(world: World, check_timeout: int | None = None, **kw) -> Path:
    write_secrets(world.root, "memory-setup", {"memory-pg-password": PG_PASSWORD,
                                               "qdrant-api-key": QDRANT_KEY}, **kw)
    script = world.copy(SETUP, SETUP_SECRETS)
    text = script.read_text()
    for line in (SHIPPED_PAUSE, SHIPPED_CLOCK, SHIPPED_CHECK_TIMEOUT):
        assert text.count(line) == 1, f"memory-setup: the constant line {line!r} moved"
    text = text.replace(SHIPPED_PAUSE, FAKE_PAUSE.format(log=str(world.pause_log)))
    text = text.replace(SHIPPED_CLOCK, FAKE_CLOCK)
    if check_timeout is not None:
        text = text.replace(SHIPPED_CHECK_TIMEOUT, f"CHECK_TIMEOUT_S = {check_timeout}\n")
    script.write_text(text)
    return script


def steps(calls: list[dict]) -> list[str]:
    return [" ".join(c["argv"][2:]) for c in calls]


def setup_env(world: World, store: str) -> dict[str, str]:
    """What memory-setup gives each initialiser run for `store`: constants and one file."""
    own = world.root / "memory-setup"
    if store == "postgres":
        return {**STORE_ENV, "CLAUDE_MEMORY_PG_PASSWORD_FILE": str(own / "memory-pg-password"),
                "BPM_REQUIRED_VARS": "CLAUDE_MEMORY_PG_PASSWORD CLAUDE_MEMORY_PG_USER "
                                     "CLAUDE_MEMORY_PG_DB"}
    return {**STORE_ENV, "QDRANT_API_KEY_FILE": str(own / "qdrant-api-key"),
            "BPM_REQUIRED_VARS": "QDRANT_API_KEY"}


def retry_lines(proc: subprocess.CompletedProcess) -> list[str]:
    return RETRY_LINE.findall(proc.stdout + proc.stderr)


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


@pytest.mark.parametrize("plan, want_steps, rc, last", [
    ({"postgres --check": [[2, "", 0]]}, ["postgres --check"], 2,
     "postgres: the check before the run exited 2; nothing was applied"),
    ({"postgres --check": [[4, "", 0]]}, ["postgres --check"], 4,
     "postgres: the check before the run exited 4; nothing was applied"),
    ({"postgres --check": [[0, "", 0]], "qdrant --check": [[137, "", 0]]},
     ["postgres --check", "qdrant --check"], 137,
     "qdrant: the check before the run exited 137; nothing was applied"),
    ({"postgres --check": [[1, "", 0]], "postgres": [[1, "", 0]]},
     ["postgres --check", "postgres"], 1, "postgres: the initialiser exited 1"),
    ({"postgres --check": [[1, "", 0]], "postgres": [[2, "", 0]]},
     ["postgres --check", "postgres"], 2, "postgres: the initialiser exited 2"),
    ({"postgres --check": [[1, "", 0]], "postgres": [[4, "", 0]]},
     ["postgres --check", "postgres"], 4, "postgres: the initialiser exited 4"),
    ({"postgres --check": [[1, "", 0], [1, "postgres: missing table memory.x", 0]]},
     ["postgres --check", "postgres", "postgres --check"], 1,
     "postgres: still incomplete after the run (the check exited 1)"),
    ({"postgres --check": [[1, "", 0], [2, "", 0]]},
     ["postgres --check", "postgres", "postgres --check"], 2,
     "postgres: still incomplete after the run (the check exited 2)"),
    ({"postgres --check": [[0, "", 0]], "qdrant --check": [[1, "", 0], [1, "", 0]]},
     ["postgres --check", "qdrant --check", "qdrant", "qdrant --check"], 1,
     "qdrant: still incomplete after the run (the check exited 1)"),
])
def test_setup_stops_at_the_first_store_that_fails(world, plan, want_steps, rc, last):
    """Any status but the initialiser's 3 (a store error) is final at once: a refusal (2),
    a check that still finds something missing (1), an unknown status; no retry, no pause."""
    script = setup_world(world)
    world.plan(plan)
    proc = world.run(script)
    assert proc.returncode == rc, proc.stdout + proc.stderr
    assert steps(world.calls()) == want_steps
    assert "done" not in proc.stdout
    assert proc.stderr.strip().splitlines()[-1] == f"memory-setup: {last}"
    assert world.pauses() == []
    assert retry_lines(proc) == []


# One store error (the initialiser's exit 3) on one step, then a clean answer: the step is
# run again after the first pause, and the store's other steps run as they would have.
@pytest.mark.parametrize("plan, want_steps, label", [
    ({"postgres --check": [[3, "", 0], [0, "", 0]]},
     ["postgres --check", "postgres --check", "qdrant --check"],
     "postgres: the check before the run"),
    ({"postgres --check": [[3, "", 0], [1, "", 0], [0, "", 0]]},
     ["postgres --check", "postgres --check", "postgres", "postgres --check", "qdrant --check"],
     "postgres: the check before the run"),
    ({"postgres --check": [[1, "", 0], [0, "", 0]], "postgres": [[3, "", 0], [0, "", 0]]},
     ["postgres --check", "postgres", "postgres", "postgres --check", "qdrant --check"],
     "postgres: the run"),
    ({"postgres --check": [[1, "", 0], [3, "", 0], [0, "", 0]]},
     ["postgres --check", "postgres", "postgres --check", "postgres --check", "qdrant --check"],
     "postgres: the check after the run"),
    ({"qdrant --check": [[1, "", 0], [0, "", 0]], "qdrant": [[3, "", 0], [0, "", 0]]},
     ["postgres --check", "qdrant --check", "qdrant", "qdrant", "qdrant --check"],
     "qdrant: the run"),
])
def test_setup_retries_a_store_error_once_then_completes(world, plan, want_steps, label):
    script = setup_world(world)
    world.plan(plan)
    proc = world.run(script, HOSTILE)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert steps(world.calls()) == want_steps
    assert retry_lines(proc) == [
        f"memory-setup: {label} exited 3 (attempt 1 of {ATTEMPTS}); trying again in 2 s"]
    assert world.pauses() == [2]
    assert "memory-setup: done: postgres and qdrant are set up" in proc.stdout
    # Each secret is read once, before any store; a retry reads none again and gets the same
    # constants and the same one file, never a value.
    assert world.reads() == ["memory-setup memory-pg-password", "memory-setup qdrant-api-key"]
    for call in world.calls():
        store = call["argv"][2]
        assert call["env"] == setup_env(world, store), call["argv"]
        assert call["argv"][:2] == [str(world.node), INIT_JS] and call["stdin_devnull"]
    no_value_in(proc.stdout, proc.stderr, world.log.read_text().replace(str(world.root), ""))


# A store error on every attempt: exactly ATTEMPTS runs of that step, the pauses between
# them, then exit 3 with the message a single failure gave before.
@pytest.mark.parametrize("plan, before, step, label, last", [
    ({"postgres --check": [[3, "", 0]]}, [], "postgres --check",
     "postgres: the check before the run",
     "postgres: the check before the run exited 3; nothing was applied"),
    ({"postgres --check": [[1, "", 0]], "postgres": [[3, "", 0]]}, ["postgres --check"],
     "postgres", "postgres: the run", "postgres: the initialiser exited 3"),
    ({"postgres --check": [[1, "", 0], [3, "", 0]]}, ["postgres --check", "postgres"],
     "postgres --check", "postgres: the check after the run",
     "postgres: still incomplete after the run (the check exited 3)"),
    ({"qdrant --check": [[3, "", 0]]}, ["postgres --check"], "qdrant --check",
     "qdrant: the check before the run",
     "qdrant: the check before the run exited 3; nothing was applied"),
])
def test_setup_gives_up_with_exit_3_after_every_attempt_failed(world, plan, before, step,
                                                               label, last):
    script = setup_world(world)
    world.plan(plan)
    proc = world.run(script, HOSTILE)
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert steps(world.calls()) == before + [step] * ATTEMPTS
    assert world.pauses() == list(PAUSES_S)
    assert retry_lines(proc) == [
        f"memory-setup: {label} exited 3 (attempt {n} of {ATTEMPTS}); trying again in {s} s"
        for n, s in enumerate(PAUSES_S, start=1)]
    assert proc.stderr.strip().splitlines()[-1] == f"memory-setup: {last}"
    assert "done" not in proc.stdout
    assert world.reads() == ["memory-setup memory-pg-password", "memory-setup qdrant-api-key"]
    no_value_in(proc.stdout, proc.stderr, world.log.read_text().replace(str(world.root), ""))


def test_setup_retries_only_within_the_step_s_time_limit(world):
    """The pauses come out of the step's own time limit, never added to it: with 10 s, the
    third pause (8 s, after 2 + 4) would end past it, so the third failure is the last."""
    script = setup_world(world, check_timeout=10)
    world.plan({"postgres --check": [[3, "", 0]]})
    proc = world.run(script)
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert steps(world.calls()) == ["postgres --check"] * 3
    assert world.pauses() == [2, 4]
    assert retry_lines(proc)[-1] == (
        f"memory-setup: postgres: the check before the run exited 3 (attempt 3 of {ATTEMPTS}); "
        "no time is left in this step to try again")
    assert proc.stderr.strip().splitlines()[-1] == (
        "memory-setup: postgres: the check before the run exited 3; nothing was applied")


def test_setup_does_not_retry_a_step_that_ran_out_of_time(world):
    script = setup_world(world, check_timeout=1)
    world.plan({"postgres --check": [[0, "", 5]]})
    proc = world.run(script)
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert steps(world.calls()) == ["postgres --check"]
    assert "memory-setup: postgres: the initialiser did not finish in time" in proc.stderr
    assert world.pauses() == [] and retry_lines(proc) == []


def test_setup_does_not_retry_an_initialiser_it_cannot_run(world):
    script = setup_world(world)
    world.node.unlink()
    proc = world.run(script)
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert "memory-setup: postgres: cannot run the initialiser: FileNotFoundError" in proc.stderr
    assert world.pauses() == [] and retry_lines(proc) == []


def test_setup_retry_constants_are_fixed_in_the_launcher():
    """5 attempts, 2-4-8-16 s apart: 30 s of pauses, a quarter of a check's 120 s limit.
    Constants, never a variable (owner ruling); the existing scan proves no variable is read."""
    import ast
    values = {}
    for node in ast.parse(SETUP.read_text()).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and \
                isinstance(node.targets[0], ast.Name):
            try:
                values[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                pass
    assert values["ATTEMPTS"] == ATTEMPTS
    assert values["PAUSES_S"] == PAUSES_S
    assert len(values["PAUSES_S"]) == values["ATTEMPTS"] - 1
    assert sum(values["PAUSES_S"]) * 4 <= values["CHECK_TIMEOUT_S"] <= values["APPLY_TIMEOUT_S"]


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


def serve_world(world: World, delegation: bool = False) -> Path:
    """memory-serve's copy with its secrets; ``delegation``: with the directory that
    compose.delegation.yaml mounts, the owner's switch (plan task G5)."""
    write_secrets(world.root, "memory", {"governance-key": GOVERNANCE_KEY,
                                         "pg-password": PG_PASSWORD,
                                         "qdrant-api-key": QDRANT_KEY,
                                         "audit-key": AUDIT_KEY})
    if delegation:
        write_secrets(world.root, "memory-delegation", {"agent-seed": AGENT_SEED,
                                                        "a2a-gateway-api-key": A2A_KEY})
    return world.copy(SERVE, MEMORY_SECRETS)


def base_env(world: World) -> dict[str, str]:
    """What memory always gets, and all it gets with delegation off."""
    own = world.root / "memory"
    return {**SERVER_ENV,
            "GOVERNANCE_API_KEY_FILE": str(own / "governance-key"),
            "CLAUDE_MEMORY_PG_PASSWORD_FILE": str(own / "pg-password"),
            "QDRANT_API_KEY_FILE": str(own / "qdrant-api-key"),
            "BPM_AUDIT_KEY_FILE": str(own / "audit-key")}


def delegation_env(world: World) -> dict[str, str]:
    """What the switch adds: the one gateway, the one host its key may go to, the key memory
    signs with, and memory's own switch for its HTTP bridge."""
    return {"A2A_GATEWAY_URL": "http://a2a-gateway:8180",
            "A2A_GATEWAY_API_KEY_ALLOWED_HOSTS": "a2a-gateway",
            "A2A_GATEWAY_API_KEY_FILE": str(world.root / "memory-delegation" / "a2a-gateway-api-key"),
            "AAB_AGENT_KEY_FILE": str(world.agent_key), "AAB_AGENT_CLASS": "memory",
            "BPM_A2A_OVER_HTTP": "true"}


def lines_of(proc: subprocess.CompletedProcess) -> list[str]:
    return [ln for ln in proc.stderr.splitlines() if ln.startswith("memory-serve: ")]


def test_launcher_starts_the_server_with_files_constants_and_stdin_dev_null(world):
    """The default install: delegation is off, no name of it reaches memory, whatever the start
    environment holds, no key file is written, neither secret is read and no line speaks of it."""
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
    assert call["env"] == base_env(world)
    assert not [name for name in call["env"] if "A2A" in name or name.startswith("AAB_")]
    assert not world.agent_key.exists()
    assert world.reads() == [f"memory {n}" for n in ("governance-key", "pg-password",
                                                     "qdrant-api-key", "audit-key")]
    assert lines_of(proc) == []
    no_value_in(proc.stdout, proc.stderr, json.dumps(call["env"]).replace(str(world.root), ""))


def test_the_owner_s_switch_gives_memory_all_it_needs_to_delegate(world):
    script = serve_world(world, delegation=True)
    proc = world.run(script, HOSTILE)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    (call,) = world.calls()
    assert call["argv"] == [str(world.node), SERVER_JS] and call["stdin_devnull"]
    assert call["env"] == {**base_env(world), **delegation_env(world)}
    assert lines_of(proc) == []
    no_value_in(proc.stdout, proc.stderr, json.dumps(call["env"]).replace(str(world.root), ""))


def test_launcher_writes_the_signing_key_as_memory_reads_it(world):
    """Plan task G5. memory takes its agent key as a PKCS#8 PEM only it can read (0600), and
    init's secret is a group-readable seed: the launcher makes the one from the other at every
    start, in place of what is there, and never writes through a link."""
    script = serve_world(world, delegation=True)
    victim = world.tmp / "victim"
    victim.write_text("untouched")
    world.agent_key.symlink_to(victim)
    for _ in range(2):  # the second start finds the first one's file
        proc = world.run(script)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert not world.agent_key.is_symlink()
        assert stat.S_IMODE(world.agent_key.stat().st_mode) == 0o600
        lines = world.agent_key.read_text().splitlines()
        assert [ln.strip("-") for ln in (lines[0], lines[-1])] == ["BEGIN PRIVATE KEY",
                                                                   "END PRIVATE KEY"]
        assert base64.b64decode("".join(lines[1:-1])) == PKCS8_ED25519 + bytes(range(32))
        no_value_in(proc.stdout, proc.stderr)
    assert victim.read_text() == "untouched"


def stays_off(world: World, script: Path) -> str:
    """memory starts with all it had, delegation is wholly off, and one line says why."""
    proc = world.run(script, HOSTILE)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    (call,) = world.calls()
    assert call["env"] == base_env(world)
    (line,) = lines_of(proc)
    prefix = "memory-serve: memory starts without delegation to other agents: "
    assert line.startswith(prefix), line
    no_value_in(proc.stdout, proc.stderr)
    return line.removeprefix(prefix)


@pytest.mark.parametrize("value, mode, reason", [
    (None, 0o440, "memory-delegation agent-seed"),
    (AGENT_SEED, 0o444, "mode 0444"),
    (AGENT_SEED, 0o000, "memory-delegation agent-seed"),
    ("changeme", 0o440, "placeholder"),
    ("not one key", 0o440, "not one base64url key"),
    ("A" * 44, 0o440, "not 32 bytes"),
])
def test_without_a_usable_seed_memory_starts_and_delegation_stays_off(world, value, mode, reason):
    """memory's own work does not depend on the agent key. The key file of an earlier start is
    gone, so a refused seed is not used that way either."""
    if mode == 0 and os.geteuid() == 0:
        pytest.skip("root reads a file of mode 0000")
    script = serve_world(world, delegation=True)
    seed = world.root / "memory-delegation" / "agent-seed"
    seed.unlink()
    if value is not None:
        seed.write_text(value + "\n")
        seed.chmod(mode)
    world.agent_key.write_text("an earlier start's key")
    said = stays_off(world, script)
    assert said.startswith("the memory-delegation agent-seed secret is not usable: "), said
    assert reason in said
    assert not world.agent_key.exists()


def test_a_signing_key_that_cannot_be_written_stops_only_delegation(world):
    script = serve_world(world, delegation=True)
    world.agent_key.mkdir()  # can be neither removed as a file nor replaced
    assert stays_off(world, script).startswith("cannot write the signing key: ")


def test_without_the_gateway_s_key_memory_starts_and_delegation_stays_off(world):
    script = serve_world(world, delegation=True)
    (world.root / "memory-delegation" / "a2a-gateway-api-key").unlink()
    assert stays_off(world, script).startswith(
        "the memory-delegation a2a-gateway-api-key secret is not usable: ")


def test_with_neither_delegation_secret_one_line_names_both(world):
    script = serve_world(world, delegation=True)
    for name in ("agent-seed", "a2a-gateway-api-key"):
        (world.root / "memory-delegation" / name).unlink()
    said = stays_off(world, script)
    assert "agent-seed" in said and "a2a-gateway-api-key" in said


def test_the_terminal_s_memory_server_gets_no_way_to_delegate():
    """memory-mcp runs the same server for the terminal: no agent key, no gateway key or
    address, and the A2A tool is not among the tools it lets through."""
    code = (SERVE.parent / "memory-mcp-serve").read_text()
    for word in ("a2a-gateway", "A2A_", "AAB_", "agent-seed", "memory-delegation"):
        assert word not in code, word
    for name in ("ALLOWED_TOOLS", "SESSION_TOOLS"):
        tools = re.search(rf"^{name} = \((.*?)\)", code, re.M | re.S)
        assert tools and "a2a" not in tools.group(1), name


@pytest.mark.parametrize("odd", ["governance-key", "pg-password", "qdrant-api-key", "audit-key"])
@pytest.mark.parametrize("mode, value, reason", [
    (0o440, "changeme", "placeholder"),
    (0o660, None, "mode 0660"),
    (0o440, "a,b c", "not one base64url key"),
])
def test_launcher_refuses_an_unusable_secret_before_node_runs(world, odd, mode, value, reason):
    files = {"governance-key": GOVERNANCE_KEY, "pg-password": PG_PASSWORD,
             "qdrant-api-key": QDRANT_KEY, "audit-key": AUDIT_KEY}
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
    """memory 1.1.22's governance bridge: every route 401 {"error":"Unauthorized"} without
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
                                         "qdrant-api-key": QDRANT_KEY,
                                         "audit-key": AUDIT_KEY}, **kw)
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
    # The setup never holds the governance key or the audit key (it writes no audit entry);
    # nothing reads another container's directory.
    assert "governance-key" not in SETUP.read_text()
    assert "audit-key" not in SETUP.read_text()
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
    the key 401 {"error":"Unauthorized"} (index.ts governanceRequestHandler at v1.1.22), a
    body no other service of the stack sends, so a relay that reaches anything else is red."""
    probe = load_gateway().read_probe(PROBE)
    assert (probe.path, probe.statuses, probe.contains) == (
        "/governance/health", (401,), '{"error":"Unauthorized"}')
