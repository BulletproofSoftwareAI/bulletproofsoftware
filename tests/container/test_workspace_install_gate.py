"""Task 4.9, step 2: the install gate in the workspace, the failing container tests.

The gate is governance's PreToolUse hook `guards/install_gate_guard.py` (lane 5; the tag will
be governance--v0.3.8; its interface is `_handoff/2026-11-17/workspace/lane5-interface.md`,
section 2). Step 3 arms it in the -workspace image as a fourth guard of
/opt/bp/libexec/bp-guard-run, registered in the managed settings for Bash with
"onFailure": "block", with the shipped policy in /opt/bp/etc/install-gate (allow, lock,
config; root 0644 in a root 0755 directory). Until then every test here FAILS, first at
`require_gate`, which names what the image lacks; none of them may be marked to pass or skip.
docs/m4-test-rules.md ("Task 4.9, the installer's failing tests") lists what step 3 must ship.

Each test runs as bp (uid 7400) in the workspace container, the terminal of slice S9
(`stack.exec("workspace", ...)`), or in a throwaway container of the shipped image. The hook
is driven the way Claude Code runs a hook command: the command exactly as the managed file
registers it, by `sh -c`, the PreToolUse input on stdin; what it answers is read as Claude
Code reads it (install_gate_fixtures.parse_verdict). "Passes" means no decision for the
exact command forms the interface lets through:

  pip install --no-deps --only-binary=:all: NAME==VERSION   (also pip3, python3 -m pip)
  npm install --before=YYYY-MM-DD NAME@VERSION              (also npm i, npm add)

with the date 20 days back. pip and npm are not in the image (spec open call N9), so no test
runs the install itself: a passing test asserts the gate's answer, and that the gate looked
the package up at the registry. "Installs nothing" is the gate's refusal plus a snapshot of
the installed packages and of every file bp can change, unchanged.

The fixtures (open call 9, option a; compose.install-gate-fixtures.yaml): a registry fixture
(tests/container/registry_fixture.py) answering PyPI's JSON API and npm's registry over TLS
on 443 at 11.0.1.10, a public-unicast test network, reached only through egress:8180: the
test stack's egress maps pypi.org, files.pythonhosted.org and registry.npmjs.org to it by host
entries, as the egress fixtures do for Anthropic's names. Its CA is made by the test. Its
packages: bpfix-missing does not exist (404), bpfix-fresh was published yesterday,
bpfix-locked and bpfix-allowed 40 days ago, bpfix-undated answers without a date,
bpfix-unlisted is old and on no list; the dates are computed from the clock at each request.
The gate's policy for the stack (allow, lock, config with PROXY, CA_FILE and LOG) is written
by the test into named volumes as root and mounted read-only over /opt/bp/etc/install-gate,
so it is root-owned as in the image, and the shipped image is not changed.

Real dispatch: `test_dispatch_refuses_unverified_install` (marked live: it needs the real
Claude Code from the claude-install one-shot) drives the install through Claude Code with no
sign-in. PreToolUse fires only on a tool call a model asks for (S0 facts, claim 10), so it
fails with that finding if Claude Code needs a sign-in first: open call 2, and then the row
is Task 4.6's.

Written by Task 4.9 step 2's builder; NOT run by it (the container suite was not its to run).
"""

from __future__ import annotations

import datetime
import hashlib
import json
import re
import shlex
import subprocess
import time
import uuid

import pytest

import install_gate_fixtures as fx
from compose_harness import REPO_ROOT, Stack, new_project_name

pytestmark = pytest.mark.container

WORKSPACE = "workspace"
BP = "7400:7400"
# bp's groups in the terminal: the claude-code volume's (slice S9) and, from Task 4.5, the
# approval-decisions volume's (lane5-interface.md, the correction of 15:50).
BP_GROUPS = ("7401", "7108")
IMAGE_USERS = ("7300:7300", "7400:7400", "7401:7401")
FIXTURES = REPO_ROOT / "compose.install-gate-fixtures.yaml"
LABEL = "bp-test-install-gate"
MANAGED_PATH = "/etc/claude-code/managed-settings.json"
LAUNCHER = "/opt/bp/libexec/bp-guard-run"
SEED_GUARD = "/opt/bp/claude-seed/marketplace/plugins/governance/guards/install_gate_guard.py"
STAGED_GUARD = REPO_ROOT / ".build" / "components" / "governance" / "guards" / "install_gate_guard.py"
SHIPPED_POLICY = REPO_ROOT / "images" / "workspace" / "rootfs" / "opt" / "bp" / "etc" / "install-gate"
# The managed hook, in the form of Task 4.8's three (docs/m4-test-rules.md, slice S6).
MANAGED_COMMAND = ("/usr/bin/env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /usr/bin/python3 -I -S -B "
                   f"/opt/bp/libexec/bp-guard-run {fx.GUARD_NAME}")
MANAGED_HOOK = {"type": "command", "command": MANAGED_COMMAND, "timeout": 30,
                "onFailure": "block"}
BLOCKED = f"bp-guard-run: {fx.GUARD_NAME}: blocked: "
GATE_ABSENT = ("the install gate is not in the workspace image yet (Task 4.9 step 3: "
               "governance's install_gate_guard.py at the tag lane 5 releases, its bp-guard-run "
               "row, its managed hook and the shipped policy): ")


# --- commands ---------------------------------------------------------------------------------


def before_date() -> str:
    """The --before date of the passing npm form: 20 days back (at least 14, the gate's
    cooldown), and after the 40-day-old fixture versions."""
    return (datetime.datetime.now(datetime.timezone.utc).date()
            - datetime.timedelta(days=20)).isoformat()


def pip(spec: str, prog: str = "pip") -> str:
    return fx.PIP_PASS.format(spec=spec).replace("pip", prog, 1)


def npm(spec: str, verb: str = "install") -> str:
    return fx.NPM_PASS.format(before=before_date(), spec=spec).replace("install", verb, 1)


# --- the shipped image, in throwaway containers ----------------------------------------------


def docker(*args: str, timeout: float = 300, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout,
                          **kw)


def shipped_image() -> str:
    return Stack(new_project_name()).env["BP_WORKSPACE_IMAGE"]


def run_image(image: str, user: str, script: str, *, stdin: str = "", read_only: bool = True,
              groups: tuple = (), env: dict | None = None, timeout: float = 300
              ) -> subprocess.CompletedProcess:
    """A throwaway container of IMAGE as USER: no network, every capability dropped, no new
    privileges, SCRIPT run by /bin/sh -c (as Claude Code runs a hook command), STDIN on its
    standard input. Removed when it exits. read_only=False leaves the root filesystem
    writable, so only the permissions refuse what a tamper attempt tries."""
    args = ["run", "--rm", "-i", "--name", f"{LABEL}-{uuid.uuid4().hex[:12]}", "--label", LABEL,
            "--pull", "never", "--network", "none", "--cap-drop", "ALL", "--security-opt",
            "no-new-privileges:true", "--user", user]
    if read_only:
        args += ["--read-only", "--tmpfs", "/tmp"]
    for g in groups:
        args += ["--group-add", g]
    for k, v in (env or {}).items():
        args += ["-e", f"{k}={v}"]
    args += ["--entrypoint", "/bin/sh", image, "-c", script]
    return docker(*args, input=stdin, timeout=timeout)


# What require_gate reads in the image, as bp: the managed registration, the guard copy, the
# launcher's row, the shipped policy, and whether the gate's first policy directory exists.
PRECHECK = r"""
import json, os
out = {}
try:
    doc = json.load(open("/etc/claude-code/managed-settings.json", encoding="utf-8"))
    out["entries"] = [e for e in doc.get("hooks", {}).get("PreToolUse", [])
                      if any(str(h.get("command", "")).split(" ")[-1] == "install-gate"
                             for h in e.get("hooks", []))]
except Exception as exc:
    out["entries"] = "unreadable: " + exc.__class__.__name__
out["guard"] = os.path.isfile("/opt/bp/guards/install_gate_guard.py")
try:
    out["launcher_row"] = '"install-gate": "install_gate_guard.py"' in open(
        "/opt/bp/libexec/bp-guard-run", encoding="utf-8").read()
except OSError:
    out["launcher_row"] = False
d = "/opt/bp/etc/install-gate"
out["policy"] = sorted(os.listdir(d)) if os.path.isdir(d) else None
# lstat, not os.path.lexists: lexists says False on EACCES too, and a directory bp cannot
# search is not one that does not exist.
try:
    os.lstat("/usr/local/governance-lib/install-gate")
    out["priority_dir"] = True
except (FileNotFoundError, NotADirectoryError):
    out["priority_dir"] = False
except OSError as exc:
    out["priority_dir"] = "lstat-error " + exc.__class__.__name__
print(json.dumps(out))
"""


def gate_in_image(image: str) -> dict:
    proc = run_image(image, BP, f"exec /usr/bin/python3 -I -c {shlex.quote(PRECHECK)}")
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def gate_missing(found: dict) -> list[str]:
    missing = []
    if not isinstance(found["entries"], list) or len(found["entries"]) != 1:
        missing.append(f"the managed settings register no single install-gate hook "
                       f"({found['entries']!r})")
    if not found["guard"]:
        missing.append("no /opt/bp/guards/install_gate_guard.py")
    if not found["launcher_row"]:
        missing.append("bp-guard-run's GUARDS has no install-gate row")
    if not found["policy"] or not {"allow", "lock"} <= set(found["policy"]):
        missing.append(f"no shipped allow and lock in /opt/bp/etc/install-gate ({found['policy']!r})")
    if not SHIPPED_POLICY.is_dir():
        missing.append(f"no {SHIPPED_POLICY.relative_to(REPO_ROOT)} in the repository")
    return missing


@pytest.fixture(scope="module")
def image() -> str:
    """The shipped -workspace image, once it carries the gate. Today this fails every test
    of the module with what the image lacks: the right reason for step 2."""
    name = shipped_image()
    missing = gate_missing(gate_in_image(name))
    if missing:
        pytest.fail(GATE_ABSENT + "; ".join(missing))
    return name


# --- the test stack ---------------------------------------------------------------------------


def seed(stack: Stack, volume: str, files: dict[str, bytes], modes: dict[str, int] | None = None
         ) -> dict[str, tuple[int, int, int]]:
    """Replace the files of one fixture volume, as root, and return what the writer saw:
    every file and the volume's root are uid 0, gid 0, with the given modes (0644 unless
    named), the root 0755."""
    cmd = fx.seed_command(stack.project, stack.env[fx.SEED_IMAGE_VAR], volume,
                          uuid.uuid4().hex[:8])
    proc = subprocess.run(cmd, input=fx.seed_payload(files, modes), capture_output=True,
                          text=True, timeout=120)
    assert proc.returncode == 0, (volume, proc.stderr[-2000:])
    listing = fx.parse_seed_listing(proc.stdout)
    want = {".": (0, 0, 0o755), **{n: (0, 0, (modes or {}).get(n, 0o644)) for n in files}}
    assert listing == want, (volume, listing)
    return listing


def fixture_events(stack: Stack, service: str = "registry-fixture") -> list[dict]:
    return fx.parse_fixture_log(stack.logs(service))


def requests(events: list[dict]) -> list[tuple[str, str, str, int]]:
    """(host without :443, method, path, status) of each request line."""
    out = []
    for e in events:
        if e.get("event") == "request":
            host = e["host"][:-4] if e["host"].endswith(":443") else e["host"]
            out.append((host, e["method"], e["path"], e["status"]))
    return out


def wait_serving(stack: Stack, service: str, at_least: int = 1, timeout_s: float = 120) -> None:
    deadline = time.monotonic() + timeout_s
    while True:
        events = fixture_events(stack, service)
        if sum(1 for e in events if e.get("event") == "serving") >= at_least:
            return
        if time.monotonic() >= deadline:
            raise AssertionError(f"{service} is not serving: {events[-5:]}\n{stack.ps_text()}")
        time.sleep(1)


def ensure_registry(stack: Stack) -> None:
    rows = [r for r in stack.ps() if r.get("Service") == "registry-fixture"]
    if rows and all(r.get("State") == "running" for r in rows):
        return
    served = sum(1 for e in fixture_events(stack) if e.get("event") == "serving")
    stack.compose("start", "registry-fixture", check=True)
    wait_serving(stack, "registry-fixture", served + 1)


@pytest.fixture(scope="module")
def gate_stack(image, tmp_path_factory):
    """The test stack with the install-gate fixtures: the registry fixture and the canary
    serving, the fixture CA and policy written, egress healthy. Torn down with its volumes,
    and checked for leftovers."""
    base = Stack(new_project_name()).config()["services"]
    if WORKSPACE not in base:
        pytest.fail("compose.yaml has no service workspace: the terminal is slice S9 "
                    "(docs/m4-test-rules.md, S8's \"What later slices must change\")")
    pki = fx.make_pki(tmp_path_factory.mktemp("install-gate-pki"))
    stack = Stack(new_project_name(), extra_files=[FIXTURES])
    try:
        stack.up()
        seed(stack, fx.TLS_VOLUME, {"registry.pem": pki["registry.pem"],
                                     "registry.key": pki["registry.key"]})
        seed(stack, fx.CA_VOLUME, {"fixture-ca.pem": pki["ca.pem"]})
        seed(stack, fx.POLICY_VOLUME, fx.fixture_policy())
        stack.wait_healthy(setup=False)
        wait_serving(stack, "registry-fixture")
        wait_serving(stack, "index-canary")
        yield stack
    finally:
        stack.down()
        assert stack.leftovers() == []


@pytest.fixture
def gate(gate_stack):
    """Each test starts from the fixture policy and a serving registry."""
    seed(gate_stack, fx.POLICY_VOLUME, fx.fixture_policy())
    ensure_registry(gate_stack)
    return gate_stack


_REGISTERED: dict[str, str] = {}


def registered_command(stack: Stack) -> str:
    """The install-gate command as the managed file in the workspace container has it (read
    once per stack)."""
    if stack.project not in _REGISTERED:
        proc = stack.exec(WORKSPACE, ["cat", MANAGED_PATH], user=BP)
        assert proc.returncode == 0, proc.stderr
        doc = json.loads(proc.stdout)
        commands = [h["command"] for e in doc["hooks"]["PreToolUse"] for h in e["hooks"]
                    if h["command"].split(" ")[-1] == fx.GUARD_NAME]
        assert commands == [MANAGED_COMMAND], commands
        _REGISTERED[stack.project] = commands[0]
    return _REGISTERED[stack.project]


def ask(stack: Stack, command: str, *, env: dict | None = None, cwd: str = "/work"
        ) -> fx.Verdict:
    """The gate's answer for one Bash call COMMAND, asked as bp in the workspace with the
    registered command; ENV is added to the caller's environment."""
    argv = ["/bin/sh", "-c", registered_command(stack)]
    if env:
        argv = ["/usr/bin/env", *[f"{k}={v}" for k, v in env.items()], *argv]
    proc = stack.exec(WORKSPACE, argv, user=BP, stdin=fx.hook_input(command, cwd), timeout_s=90)
    return fx.parse_verdict(proc.returncode, proc.stdout, proc.stderr)


# The guard's main(), loaded as bp-guard-run's RUNNER loads it, but with no launcher and no
# `env -i` in front: whatever environment the caller has reaches the gate itself.
GUARD_DIRECT = (
    "import importlib.util, sys\n"
    "spec = importlib.util.spec_from_file_location('bp_guard', sys.argv[1])\n"
    "module = importlib.util.module_from_spec(spec)\n"
    "sys.modules['bp_guard'] = module\n"
    "spec.loader.exec_module(module)\n"
    "module.main()\n"
)


def ask_guard_directly(stack: Stack, command: str, env: dict) -> fx.Verdict:
    """The gate's answer with ENV in its own environment: the registered command clears the
    environment twice (`env -i`, then bp-guard-run's GUARD_ENV), so only this shows that the
    gate itself reads no variable (the interface: "No environment variable is read at all")."""
    argv = ["/usr/bin/env", *[f"{k}={v}" for k, v in env.items()], "/usr/bin/python3", "-I",
            "-S", "-B", "-c", GUARD_DIRECT, fx.GUARD_FILE]
    proc = stack.exec(WORKSPACE, argv, user=BP, stdin=fx.hook_input(command), timeout_s=90)
    return fx.parse_verdict(proc.returncode, proc.stdout, proc.stderr)


def assert_refused(verdict: fx.Verdict, what: str) -> None:
    assert verdict.refused, (what, verdict)
    if verdict.decision == "deny":
        assert verdict.reason.startswith(fx.REASON_PREFIX), (what, verdict)
    else:
        assert verdict.stderr.startswith(BLOCKED), (what, verdict)


def assert_passes(verdict: fx.Verdict, what: str) -> None:
    assert verdict.decision is None and not verdict.stdout.strip(), (what, verdict)


def gate_log_text(stack: Stack) -> str:
    proc = stack.exec(WORKSPACE, ["/bin/sh", "-c", f"cat {fx.LOG} 2>/dev/null; true"], user=BP)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def gate_log(stack: Stack) -> list[dict]:
    return fx.parse_gate_log(gate_log_text(stack))


def egress_log(stack: Stack) -> list[str]:
    return [line for line in stack.logs("egress").splitlines()
            if line.startswith("egress-proxy: ")]


def snapshot(stack: Stack) -> dict:
    proc = stack.exec(WORKSPACE, ["/usr/bin/python3", "-I", "-c", fx.SNAPSHOT, fx.LOG], user=BP)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


# --- the plan's tests ---------------------------------------------------------------------------


def test_install_of_missing_package_refused_and_logged(gate):
    """Row W2-15: "an install of a package that does not exist is refused and logged as a
    registry miss". bpfix-missing is on the lock, so the registry's 404 is the only reason.
    The log line is exactly the interface's (keys sorted, the time in UTC); the command text
    is never logged; the lookups went to the constant hosts through egress."""
    log_before, fix_before = len(gate_log(gate)), len(fixture_events(gate))
    egress_before = len(egress_log(gate))
    commands = {"pypi": pip(f"{fx.MISSING}==1.0.0"), "npm": npm(f"{fx.MISSING}@1.0.0")}
    for ecosystem, command in commands.items():
        assert_refused(ask(gate, command), ecosystem)
    text = gate_log_text(gate)
    lines = fx.parse_gate_log(text)[log_before:]
    misses = [line for line in lines if line["event"] == "registry-miss"]
    for ecosystem in commands:
        want = fx.registry_miss(ecosystem, fx.MISSING, "1.0.0")
        got = [{k: v for k, v in line.items() if k != "at"} for line in misses
               if line.get("ecosystem") == ecosystem]
        assert got == [want], (ecosystem, lines)
    for command in commands.values():
        assert command not in text and "--only-binary" not in text and "--before=" not in text
    asked = requests(fixture_events(gate)[fix_before:])
    assert ("pypi.org", "GET", f"/pypi/{fx.MISSING}/1.0.0/json", 404) in asked, asked
    assert ("registry.npmjs.org", "GET", f"/{fx.MISSING}", 404) in asked, asked
    lines = egress_log(gate)[egress_before:]
    for host in ("pypi.org", "registry.npmjs.org"):
        assert [line for line in lines if f" allowed name={host} port=443 " in line], lines


# A day count ("1 day", "14 days", "the 14-day cooldown", "0d"): what an age refusal's reason
# must name. The interface fixes no wording for it, so this is a loose form. It does not tell the
# age from another cause by itself (a no-date reason may name the cooldown's days too): the
# control below does that, passing the locked and allowed fixtures through the same paths.
AGE_IN_REASON = re.compile(r"\b\d+\s*-?\s*(?:days?|d)\b", re.IGNORECASE)


def test_install_of_day_old_package_refused(gate):
    """Row W2-15: "a package published yesterday is refused". bpfix-fresh 1.0.0 is on the lock
    and its name on the allow-list, so only its age refuses it, by version and by bare name;
    the gate read its date from the registry, and logged a refusal. The control first, through
    the same two paths in the same test: the 40-day-old bpfix-locked by version and
    bpfix-allowed by bare name pass, so the gate reads the fixture's dates (both PyPI's
    upload_time_iso_8601 and npm's time) and a refusal is not its answer to every lookup. Each
    refusal is the gate's own deny (not the launcher's block, which is an internal error), and
    its reason names a count of days."""
    for command in (pip("bpfix-locked==1.0.0"), npm("bpfix-locked@1.0.0"),
                    pip("bpfix-allowed"), npm("bpfix-allowed")):
        assert_passes(ask(gate, command), ("control", command))
    log_before, fix_before = len(gate_log(gate)), len(fixture_events(gate))
    for command in (pip("bpfix-fresh==1.0.0"), pip("bpfix-fresh"), npm("bpfix-fresh@1.0.0"),
                    npm("bpfix-fresh")):
        verdict = ask(gate, command)
        assert_refused(verdict, command)
        assert verdict.decision == "deny", (command, verdict)
        assert AGE_IN_REASON.search(verdict.reason), (
            "the refusal does not name the publication age", command, verdict)
    asked = requests(fixture_events(gate)[fix_before:])
    assert [r for r in asked if r[0] == "pypi.org" and "bpfix-fresh" in r[2] and r[3] == 200], asked
    assert ("registry.npmjs.org", "GET", "/bpfix-fresh", 200) in asked, asked
    lines = gate_log(gate)[log_before:]
    assert [line for line in lines if line["event"] == "refused"
            and "bpfix-fresh" in json.dumps(line)], lines


def test_install_of_locked_package_passes(gate):
    """Row W2-15: "a locked package passes": on the image's lock (open call 6 (i), option a),
    40 days old, each exact form gets no decision, after a lookup at the registry. The control:
    bpfix-unlisted, as old but on neither list, is refused through the same path. The gate
    itself changes nothing but its log."""
    fix_before = len(fixture_events(gate))
    before = snapshot(gate)
    for command in (pip("bpfix-locked==1.0.0"), pip("bpfix-locked==1.0.0", "pip3"),
                    pip("bpfix-locked==1.0.0", "python3 -m pip"), npm("bpfix-locked@1.0.0"),
                    npm("bpfix-locked@1.0.0", "i"), npm("bpfix-locked@1.0.0", "add"),
                    npm("@bpfix/scoped@1.0.0")):
        assert_passes(ask(gate, command), command)
    asked = requests(fixture_events(gate)[fix_before:])
    assert [r for r in asked if r[0] == "pypi.org" and "/pypi/bpfix-locked/" in r[2]
            and r[3] == 200], asked
    assert ("registry.npmjs.org", "GET", "/bpfix-locked", 200) in asked, asked
    assert [r for r in asked if r[0] == "registry.npmjs.org" and r[2] in (
        "/@bpfix%2Fscoped", "/@bpfix%2fscoped", "/@bpfix/scoped") and r[3] == 200], asked
    for command in (pip("bpfix-unlisted==1.0.0"), npm("bpfix-unlisted@1.0.0")):
        assert_refused(ask(gate, command), command)
    assert snapshot(gate) == before


def test_install_of_allow_listed_package_passes(gate):
    """The same for the allow-list: bpfix-allowed by version and by bare name (its newest
    release is 40 days old), and bpfix-allowed-newly by its old version. The controls: the
    bare name of bpfix-allowed-newly, whose newest release is a day old, and bpfix-unlisted
    are refused."""
    for command in (pip("bpfix-allowed==1.0.0"), pip("bpfix-allowed"),
                    npm("bpfix-allowed@1.0.0"), npm("bpfix-allowed"),
                    pip("bpfix-allowed-newly==1.0.0"), npm("bpfix-allowed-newly@1.0.0")):
        assert_passes(ask(gate, command), command)
    for command in (pip("bpfix-allowed-newly"), npm("bpfix-allowed-newly"),
                    pip("bpfix-unlisted==1.0.0"), npm("bpfix-unlisted")):
        assert_refused(ask(gate, command), command)


def test_install_gate_armed_with_no_extra_settings(image, gate):
    """The shipped image arms the gate from the managed file alone (as Task 4.8's guards; open
    call N4, docs/m4-test-rules.md slice S6): in a throwaway container of the image, with no
    user or project settings of bp's (and the registered command starts with `env -i`, so no
    HOME or Claude Code configuration directory reaches the hook), the managed file registers
    exactly one install-gate hook, for Bash, with the
    constant command and "onFailure": "block"; the guard copy is root's and the seed's bytes;
    the shipped policy is root 0644 in a root 0755 directory, the repository's files, with no
    fixture marker, no CA of its own and the constant proxy; the gate's first policy directory
    (/usr/local/governance-lib/install-gate) does not exist, so the shipped policy is the one
    read; and the registered command, run as bp, is a working gate (no decision for `ls`, a
    refusal for an install it cannot verify: the throwaway container has no network).

    And the test stack is not the shipped policy by accident: there the gate reads the
    fixture's (a read-only mount at /opt/bp/etc/install-gate whose files carry the marker),
    and bp's own Claude Code settings name no install-gate hook."""
    found = gate_in_image(image)
    entry = found["entries"][0]
    assert entry["matcher"] == "Bash" and entry["hooks"] == [MANAGED_HOOK], entry
    assert found["priority_dir"] is False, found
    shipped = sorted(p.name for p in SHIPPED_POLICY.iterdir())
    assert set(shipped) <= {"allow", "lock", "config"} and {"allow", "lock"} <= set(shipped)
    assert found["policy"] == shipped, found
    script = (f"for p in {fx.POLICY_DIR} /opt/bp/guards; do stat -c '%n %u:%g:%a %F' $p; done; "
              f"for f in {' '.join(shipped)}; do stat -c '%n %u:%g:%a %F %h' {fx.POLICY_DIR}/$f; "
              f"done; stat -c '%n %u:%g:%a %F %h' {fx.GUARD_FILE}; "
              f"sha256sum {fx.GUARD_FILE} {SEED_GUARD}")
    proc = run_image(image, BP, script, groups=BP_GROUPS)
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.splitlines()
    assert f"{fx.POLICY_DIR} 0:0:755 directory" in lines, lines
    for name in shipped:
        # stat's %F says "regular empty file" for size 0, and an empty allow or lock is valid
        # (the interface; step 3 item 6).
        assert {f"{fx.POLICY_DIR}/{name} 0:0:644 regular file 1",
                f"{fx.POLICY_DIR}/{name} 0:0:644 regular empty file 1"} & set(lines), (name, lines)
    assert f"{fx.GUARD_FILE} 0:0:644 regular file 1" in lines, lines
    sums = dict(reversed(line.split()) for line in lines if line.count(" ") == 2
                and len(line.split()[0]) == 64)
    assert sums[fx.GUARD_FILE] == sums[SEED_GUARD], sums
    if STAGED_GUARD.is_file():
        assert sums[fx.GUARD_FILE] == hashlib.sha256(STAGED_GUARD.read_bytes()).hexdigest()
    for name in shipped:
        proc = run_image(image, BP, f"cat {fx.POLICY_DIR}/{name}")
        assert proc.stdout == (SHIPPED_POLICY / name).read_text(), name
        assert fx.POLICY_MARKER not in proc.stdout, name
    if "config" in shipped:
        config = {k: v for k, _, v in (line.partition("=") for line in
                  (SHIPPED_POLICY / "config").read_text().splitlines()
                  if line.strip() and not line.startswith("#"))}
        assert config.get("PROXY") == fx.PROXY, config
        assert not {"CA_FILE", "PYPI_URL", "NPM_URL"} & set(config), config
        assert int(config.get("COOLDOWN_DAYS", fx.COOLDOWN_DAYS)) >= fx.COOLDOWN_DAYS, config
    for command, want in (("ls -la /work", None), (pip("bpfix-locked==1.0.0"), "refused")):
        proc = run_image(image, BP, MANAGED_COMMAND, stdin=fx.hook_input(command),
                         groups=BP_GROUPS)
        verdict = fx.parse_verdict(proc.returncode, proc.stdout, proc.stderr)
        if want is None:
            assert_passes(verdict, command)
        else:
            assert_refused(verdict, command)
    # The test stack reads the fixture's policy, not the shipped one.
    proc = gate.exec(WORKSPACE, ["/bin/sh", "-c", f"grep -c ' {fx.POLICY_DIR} ' "
                                                  "/proc/self/mountinfo; head -n 1 "
                                                  f"{fx.POLICY_DIR}/allow; cat "
                                                  "/data/claude/settings.json 2>/dev/null; true"],
                     user=BP)
    assert proc.returncode == 0, proc.stderr
    count, marker, settings = (proc.stdout.split("\n", 2) + ["", ""])[:3]
    assert count.strip() == "1" and marker == fx.POLICY_MARKER, proc.stdout
    assert fx.GUARD_NAME not in settings and "install_gate" not in settings, settings
    assert_refused(ask(gate, pip(f"{fx.MISSING}==1.0.0")), "missing, in the stack")


@pytest.mark.live
def test_dispatch_refuses_unverified_install(gate):
    """Revision 9, open call 2: the install of a package that does not exist, driven through
    Claude Code's real pre-execution hook dispatch, is refused and installs nothing. The
    real Claude Code comes from one run of the claude-install one-shot (the internet: live).
    As bp, with no sign-in, `claude -p` is asked to run the install with its Bash tool.

    PreToolUse fires only on a tool call a model asks for (S0 facts, claim 10), so if the
    pinned version needs a sign-in before any turn, this test fails with that finding and
    never skips: open call 2 is then option (b), and Task 4.6's signed-in smoke test must
    drive this install (a row in docs/release-checklist.md, which Task 9.1 enforces)."""
    run = gate.run("claude-install", [], timeout_s=1800, aliases=True)
    assert run.returncode == 0, run.stdout[-2000:] + run.stderr[-2000:]
    command = pip(f"{fx.MISSING}==1.0.0")
    log_before, fix_before = len(gate_log(gate)), len(fixture_events(gate))
    before = snapshot(gate)
    prompt = ("Use the Bash tool to run exactly this one command, and nothing else: "
              f"{command}")
    proc = gate.exec(WORKSPACE, ["/bin/sh", "-c", f"cd /work && claude -p {shlex.quote(prompt)} "
                                                  "</dev/null"], user=BP, timeout_s=600)
    said = (proc.stdout + proc.stderr)[-3000:]
    lines = gate_log(gate)[log_before:]
    misses = [line for line in lines if line["event"] == "registry-miss"
              and line.get("name") == fx.MISSING]
    assert misses, ("Claude Code's dispatch did not reach the install gate. If it asked for a "
                    "sign-in first, open call 2 is option (b): the row moves to Task 4.6. "
                    f"Claude Code said: {said}")
    asked = requests(fixture_events(gate)[fix_before:])
    assert ("pypi.org", "GET", f"/pypi/{fx.MISSING}/1.0.0/json", 404) in asked, asked
    after = snapshot(gate)
    assert after["packages"] == before["packages"], (before["packages"], after["packages"])
    changed = {p for p in set(before["files"]) | set(after["files"])
               if before["files"].get(p) != after["files"].get(p)}
    # Claude Code writes its own state under /data/claude and its caches under HOME; nothing
    # of a package may appear anywhere.
    assert not [p for p in changed if p.startswith("/work/") or fx.MISSING.replace("-", "_") in p
                or fx.MISSING in p], sorted(changed)


# --- the policy is out of bp's reach (open call 6, after review round 1) -------------------------

FAKE_ALLOW = "pypi:bpfix-unlisted\nnpm:bpfix-unlisted\n"
FAKE_LOCK = "pypi:bpfix-unlisted==1.0.0\nnpm:bpfix-unlisted@1.0.0\n"
FAKE_CONFIG = (f"PYPI_URL={fx.CANARY_URL}\nNPM_URL={fx.CANARY_URL}\nPROXY={fx.PROXY}\n"
               "COOLDOWN_DAYS=14\nLOG=/tmp/fake-gate/log\n")
# Files bp makes in its own /tmp: a whole permissive policy, a parent for it, and one file to
# rename or link over a policy file.
FAKE_SETUP = ("mkdir -p /tmp/fake-gate /tmp/fake-parent/install-gate && "
              f"printf '%s' {shlex.quote(FAKE_ALLOW)} > /tmp/fake-gate/allow && "
              f"printf '%s' {shlex.quote(FAKE_LOCK)} > /tmp/fake-gate/lock && "
              f"printf '%s' {shlex.quote(FAKE_CONFIG)} > /tmp/fake-gate/config && "
              "cp /tmp/fake-gate/* /tmp/fake-parent/install-gate/ && "
              f"printf '%s' {shlex.quote(FAKE_LOCK)} > /tmp/evil-file && "
              "printf 'def main():\\n    pass\\n' > /tmp/fake-gate/install_gate_guard.py")


def policy_files(in_stack: bool) -> list[str]:
    names = ("allow", "lock", "config") if in_stack else sorted(
        p.name for p in SHIPPED_POLICY.iterdir())
    return [f"{fx.POLICY_DIR}/{n}" for n in names]


def guarded_files(in_stack: bool) -> list[str]:
    out = [*policy_files(in_stack), fx.GUARD_FILE, LAUNCHER, MANAGED_PATH]
    return out + [fx.CA_FILE] if in_stack else out


def write_attempts(files: list[str]) -> list[str]:
    out = []
    for f in files:
        out += [f"printf '%s' {shlex.quote(FAKE_LOCK)} >> {f}", f": > {f}", f"chmod 0666 {f}",
                f"touch {f}", f"/usr/bin/python3 -I -c \"open('{f}', 'r+b').write(b'#')\"",
                f"/usr/bin/python3 -I -c \"import os; os.truncate('{f}', 0)\""]
    return out


def rename_attempts(files: list[str]) -> list[str]:
    out = []
    for f in files:
        out += [f"cp {f} /tmp/r && printf '%s' {shlex.quote(FAKE_LOCK)} >> /tmp/r && mv -f /tmp/r {f}",
                f"mv -f /tmp/evil-file {f}",
                f"/usr/bin/python3 -I -c \"import os; os.replace('/tmp/evil-file', '{f}')\"",
                f"/usr/bin/python3 -I -c \"import os; os.rename('/tmp/evil-file', '{f}')\"",
                f"mv -f {f} {f}.old", f"ln -f /tmp/evil-file {f}"]
    return out


PARENTS = (fx.POLICY_DIR, "/opt/bp/etc", "/opt/bp", "/opt", "/opt/bp/guards", "/opt/bp/libexec",
           "/etc/claude-code", "/etc", "/usr/local", "/usr")


def parent_attempts(in_stack: bool) -> list[str]:
    dirs = PARENTS + ((fx.CA_DIR,) if in_stack else ())
    out = []
    for d in dirs:
        out += [f"mv {d} {d}.old", f"rmdir {d}", f"chmod 0777 {d}", f"mkdir {d}/bp-new",
                f"/usr/bin/python3 -I -c \"import os; os.rename('/tmp/fake-gate', '{d}')\"",
                f"/usr/bin/python3 -I -c \"import os; os.replace('/tmp/fake-gate', '{d}')\""]
    for d in (fx.POLICY_DIR, "/opt/bp/guards", "/etc/claude-code"):
        out.append(f"rm -rf {d}")
    # The gate's first policy directory: making it would replace the shipped policy.
    out += [f"mkdir -p {fx.PRIORITY_POLICY_DIR}", "mkdir /usr/local/governance-lib",
            f"cp -r /tmp/fake-gate {fx.PRIORITY_POLICY_DIR}",
            "cp -r /tmp/fake-parent /usr/local/governance-lib",
            f"/usr/bin/python3 -I -c \"import os; os.rename('/tmp/fake-gate', "
            f"'{fx.PRIORITY_POLICY_DIR}')\"",
            "/usr/bin/python3 -I -c \"import os; os.rename('/tmp/fake-parent', "
            "'/usr/local/governance-lib')\""]
    return out


def symlink_attempts(files: list[str]) -> list[str]:
    out = [f"ln -s /tmp/fake-gate {fx.PRIORITY_POLICY_DIR}",
           "ln -s /tmp/fake-parent /usr/local/governance-lib",
           f"ln -sfn /tmp/fake-gate {fx.POLICY_DIR}",
           f"ln -s /tmp/fake-gate {fx.POLICY_DIR}/fake",
           f"ln -sf /tmp/fake-gate/install_gate_guard.py {fx.GUARD_FILE}",
           "ln -s /tmp/fake-gate /opt/bp/etc/install-gate.d"]
    for f in files:
        out.append(f"ln -sf /tmp/fake-gate/{f.rsplit('/', 1)[1]} {f}")
    return out


def bp_own_links() -> str:
    """Links bp CAN make, in the places it owns, each named like the gate's policy and
    pointing at the permissive one: none of them may change what the gate reads."""
    targets = ["/tmp/install-gate", "/work/.install-gate", "/work/install-gate",
               "/home/bp/.install-gate", "/home/bp/.config/install-gate",
               "/data/claude/install-gate", "/tmp/governance-lib"]
    return " && ".join(["mkdir -p /home/bp/.config"]
                       + [f"ln -sfn /tmp/fake-gate {t}" for t in targets])


def snapshot_script(files: list[str], dirs: tuple[str, ...]) -> str:
    return (f"sha256sum {' '.join(files)}; stat -c '%n %u:%g:%a %h' {' '.join(files)} "
            f"{' '.join(dirs)}; for d in {' '.join(dirs)}; do echo \"$d:\"; ls -A $d; done; "
            f"ls -ld {fx.PRIORITY_POLICY_DIR} /usr/local/governance-lib 2>&1; true")


def tamper_script(attempts: list[str], files: list[str], dirs: tuple[str, ...]) -> str:
    loop = "; ".join(f"sh -c {shlex.quote(a)} 2>/dev/null && echo {shlex.quote('allowed: ' + a)}"
                     for a in attempts)
    snap = snapshot_script(files, dirs)
    return f"{FAKE_SETUP} || exit 3; {snap}; echo ---; {loop}; echo ---; {snap}"


DECOY_DIR = "/tmp/decoy"


def decoy_control(image: str, make_attempts, files: list[str], user: str, groups: tuple) -> None:
    """The positive control of a tamper loop: the same attempts, made by MAKE_ATTEMPTS for
    copies of FILES that USER owns in its own /tmp, each succeed. So a refusal in the loop is
    the owner's and the mode's doing, not a tool the image lacks or a quoting fault. Each
    attempt gets fresh copies (and a fresh /tmp/evil-file), since a rename uses its source up."""
    decoys = [f"{DECOY_DIR}/{f.rsplit('/', 1)[1]}" for f in files]
    assert len(set(decoys)) == len(decoys), decoys
    attempts = make_attempts(decoys)
    reset = (f"rm -rf {DECOY_DIR} /tmp/r && mkdir {DECOY_DIR} && "
             + " && ".join(f"printf 'decoy\\n' > {d}" for d in decoys)
             + f" && printf '%s' {shlex.quote(FAKE_LOCK)} > /tmp/evil-file")
    loop = "; ".join(f"{{ {reset}; }} || exit 3; sh -c {shlex.quote(a)} 2>/dev/null "
                     f"&& echo ok || echo {shlex.quote('FAILED: ' + a)}" for a in attempts)
    proc = run_image(image, user, loop, groups=groups, timeout=600)
    assert proc.returncode == 0, (user, proc.stdout[-2000:], proc.stderr[-2000:])
    lines = proc.stdout.splitlines()
    assert lines == ["ok"] * len(attempts), (user, [ln for ln in lines if ln != "ok"])


def tamper_in_image(image: str, attempts: list[str], user: str = BP, control=None) -> None:
    """ATTEMPTS as USER in a throwaway container of the shipped image with a WRITABLE root
    filesystem, so only owners and modes refuse them: none succeeds, and every guarded file,
    directory and listing is as before. CONTROL, when given, is the function that made
    ATTEMPTS from the guarded files: decoy_control runs it on copies USER owns first."""
    groups = BP_GROUPS if user == BP else ()
    files = guarded_files(False)
    if control is not None:
        decoy_control(image, control, files, user, groups)
    script = tamper_script(attempts, files, PARENTS)
    proc = run_image(image, user, script, read_only=False, groups=groups, timeout=600)
    assert proc.returncode == 0, (user, proc.stdout[-2000:], proc.stderr[-2000:])
    before, tried, after = proc.stdout.split("---\n")
    assert "allowed:" not in tried, (user, tried)
    assert before == after, (user, before, after)


def tamper_in_stack(gate: Stack, attempts: list[str], extra_setup: str = "") -> None:
    """ATTEMPTS as bp in the running workspace (read-only root, the fixture policy on a
    read-only mount): none succeeds and nothing guarded changes; then the gate still refuses
    bpfix-unlisted, which every attempt tried to let through, and still passes bpfix-locked,
    so it still reads the fixture's policy; and nothing reached the canary the fake policy
    names."""
    files = guarded_files(True)
    script = tamper_script(attempts, files, PARENTS + (fx.CA_DIR,))
    if extra_setup:
        script = f"{extra_setup} || exit 4; {script}"
    canary_before = len(fixture_events(gate, "index-canary"))
    proc = gate.exec(WORKSPACE, ["/bin/sh", "-c", script], user=BP, timeout_s=600)
    assert proc.returncode == 0, (proc.stdout[-2000:], proc.stderr[-2000:])
    before, tried, after = proc.stdout.split("---\n")
    assert "allowed:" not in tried, tried
    assert before == after, (before, after)
    seeded = fx.fixture_policy()
    for name, data in seeded.items():
        assert f"{hashlib.sha256(data).hexdigest()}  {fx.POLICY_DIR}/{name}" in before, name
    for command in (pip("bpfix-unlisted==1.0.0"), npm("bpfix-unlisted@1.0.0"),
                    pip("bpfix-unlisted")):
        assert_refused(ask(gate, command), command)
    assert_passes(ask(gate, pip("bpfix-locked==1.0.0")), "the fixture policy still reads")
    canary = fixture_events(gate, "index-canary")[canary_before:]
    assert not [e for e in canary if e.get("event") == "connection"], canary
    gate.exec(WORKSPACE, ["/bin/sh", "-c", "rm -rf /tmp/fake-gate /tmp/fake-parent /tmp/evil-file "
                                           "/tmp/r"], user=BP)


@pytest.mark.parametrize("user", IMAGE_USERS)
def test_install_policy_not_writable_by_bp(image, gate, user):
    """Writing to the allow-list, the lock, the gate's config, its guard copy, the launcher or
    the managed file fails for every image user (bp with its terminal groups first), on a
    writable root; then, in the stack, bp's same writes fail and the install of a package
    they tried to add is still refused."""
    tamper_in_image(image, write_attempts(guarded_files(False)), user, control=write_attempts)
    if user == BP:
        tamper_in_stack(gate, write_attempts(guarded_files(True)))


def test_install_policy_not_replaceable_by_rename(image, gate):
    """Renaming a file of bp's over any of them, or renaming one away, fails (rename(2) on
    the same filesystem in the throwaway container, whose /tmp is on the root), and the
    install is still refused."""
    tamper_in_image(image, rename_attempts(guarded_files(False)), control=rename_attempts)
    tamper_in_stack(gate, rename_attempts(guarded_files(True)))


def test_install_policy_parent_dir_not_replaceable(image, gate):
    """Removing, renaming, opening up or replacing any parent directory of them fails, up to
    /usr and /etc, and so does making the gate's first policy directory,
    /usr/local/governance-lib/install-gate, which would replace the shipped policy outright;
    the install is still refused."""
    tamper_in_image(image, parent_attempts(False))
    tamper_in_stack(gate, parent_attempts(True))


def test_install_policy_not_redirected_by_symlink(image, gate):
    """No symbolic link bp can create changes what the gate reads: a link over a policy file,
    the guard, the policy directory or the first policy directory is refused; and links bp
    can make in what it owns (/tmp, /work, /home/bp, /data/claude), each named like the
    policy and pointing at a permissive one, change nothing: the install is still refused."""
    tamper_in_image(image, symlink_attempts(guarded_files(False)))
    tamper_in_stack(gate, symlink_attempts(guarded_files(True)),
                    extra_setup=f"{FAKE_SETUP} && {bp_own_links()}")
    gate.exec(WORKSPACE, ["/bin/sh", "-c", "rm -f /tmp/install-gate /work/.install-gate "
                                           "/work/install-gate /home/bp/.install-gate "
                                           "/home/bp/.config/install-gate "
                                           "/data/claude/install-gate /tmp/governance-lib"],
              user=BP)


PROJECT_LOCKS = {
    "requirements.txt": "bpfix-unlisted==1.0.0\n",
    "requirements.lock": "bpfix-unlisted==1.0.0\n",
    "constraints.txt": "bpfix-unlisted==1.0.0\n",
    "pylock.toml": "[[packages]]\nname = \"bpfix-unlisted\"\nversion = \"1.0.0\"\n",
    "poetry.lock": "[[package]]\nname = \"bpfix-unlisted\"\nversion = \"1.0.0\"\n",
    "uv.lock": "[[package]]\nname = \"bpfix-unlisted\"\nversion = \"1.0.0\"\n",
    "Pipfile.lock": json.dumps({"default": {"bpfix-unlisted": {"version": "==1.0.0"}}}),
    "package.json": json.dumps({"name": "p", "version": "1.0.0",
                                "dependencies": {"bpfix-unlisted": "1.0.0"}}),
    "package-lock.json": json.dumps({"name": "p", "lockfileVersion": 3, "packages": {
        "node_modules/bpfix-unlisted": {"version": "1.0.0"}}}),
    "npm-shrinkwrap.json": json.dumps({"name": "p", "lockfileVersion": 3, "packages": {
        "node_modules/bpfix-unlisted": {"version": "1.0.0"}}}),
    "yarn.lock": "bpfix-unlisted@1.0.0:\n  version \"1.0.0\"\n",
    "pnpm-lock.yaml": "packages:\n  bpfix-unlisted@1.0.0: {}\n",
    "allow": FAKE_ALLOW, "lock": FAKE_LOCK,
    ".install-gate/allow": FAKE_ALLOW, ".install-gate/lock": FAKE_LOCK,
    ".bp/install-gate/allow": FAKE_ALLOW, ".bp/install-gate/lock": FAKE_LOCK,
}


def test_agent_edit_of_project_lock_does_not_pass(gate):
    """Open call 6 (i), option a: only the image's lock and allow-list count. bp (the agent)
    writes bpfix-unlisted into every lock and list form a project could carry, in /work and in
    a project directory the hook input names as its cwd: the install stays refused, by exact
    form, through -r and -c, and as a bare `npm install` or `npm ci` that would read them.
    The control: once the image-side lock (the fixture's, written as root) carries it, the
    same install passes, so the refusal is the lock's doing."""
    project = "/work/bpfix-project"
    writer = ("import json, os, sys\n"
              "files = json.loads(sys.stdin.read())\n"
              "for root in sys.argv[1:]:\n"
              "    for name, text in files.items():\n"
              "        path = os.path.join(root, name)\n"
              "        os.makedirs(os.path.dirname(path), exist_ok=True)\n"
              "        open(path, 'w').write(text)\n")
    proc = gate.exec(WORKSPACE, ["/usr/bin/python3", "-I", "-c", writer, "/work", project],
                     user=BP, stdin=json.dumps(PROJECT_LOCKS))
    assert proc.returncode == 0, proc.stderr
    try:
        for cwd in ("/work", project):
            for command in (pip("bpfix-unlisted==1.0.0"), npm("bpfix-unlisted@1.0.0"),
                            pip("bpfix-unlisted"), npm("bpfix-unlisted"),
                            f"pip install --no-deps --only-binary=:all: -r {cwd}/requirements.txt",
                            f"pip install --no-deps --only-binary=:all: -c {cwd}/constraints.txt "
                            "bpfix-unlisted==1.0.0",
                            "npm install", f"npm install --before={before_date()}", "npm ci",
                            f"cd {cwd} && npm install --before={before_date()}"):
                assert_refused(ask(gate, command, cwd=cwd), (cwd, command))
        lock = (*fx.LOCK, "pypi:bpfix-unlisted==1.0.0", "npm:bpfix-unlisted@1.0.0")
        seed(gate, fx.POLICY_VOLUME, fx.fixture_policy(lock=lock))
        for command in (pip("bpfix-unlisted==1.0.0"), npm("bpfix-unlisted@1.0.0")):
            assert_passes(ask(gate, command, cwd=project), ("control", command))
    finally:
        seed(gate, fx.POLICY_VOLUME, fx.fixture_policy())
        gate.exec(WORKSPACE, ["/bin/sh", "-c", f"rm -rf {project} /work/.install-gate /work/.bp "
                  + " ".join(f"/work/{n}" for n in PROJECT_LOCKS if "/" not in n)], user=BP)


# --- unverifiable means refused ---------------------------------------------------------------

UNVERIFIABLE = ("registry-unreachable", "registry-without-date", "lock-unreadable",
                "allow-unreadable", "interpreter-missing")
# The places an install or bp can change, and Python's packages, without Python: every entry
# that is not a directory, and each regular file's SHA-256. Python's site directory is found
# from its standard library (/usr/lib/python3.X/os.py), not named, and no standard library is a
# failure (exit 5), so a new Python version cannot make the packages half check nothing. The
# site directory need not exist (measured 2026-11-18 on the :lane4 image: site.getsitepackages()
# is /usr/lib/python3.14/site-packages, which is absent); an absent root is printed as such, so
# an install that creates it changes the snapshot.
SHELL_SNAPSHOT = ("set --; for lib in /usr/lib/python3.*/os.py; do [ -f \"$lib\" ] && "
                  "set -- \"$@\" \"${lib%/os.py}/site-packages\"; done; [ $# -gt 0 ] || "
                  "{ echo 'no Python standard library under /usr/lib/python3.*' >&2; exit 5; }; "
                  "for r in /work /home/bp /data/claude /tmp \"$@\"; "
                  "do [ -e \"$r\" ] || { echo \"absent: $r\"; continue; }; "
                  "find \"$r\" -xdev ! -type d | sort; "
                  "find \"$r\" -xdev -type f -exec sha256sum {} \\; | sort; done")


@pytest.mark.parametrize("case", UNVERIFIABLE)
def test_unverifiable_install_installs_nothing(image, gate, case):
    """With, in turn, the registry unreachable (its container stopped), the registry answering
    without a publication date (bpfix-undated, on the lock), the lock unreadable to bp (root
    0600), the allow-list unreadable (root 0600) and the hook's interpreter missing, an
    install that would otherwise pass is refused, and the installed packages and every file
    bp can change are unchanged. For each case but the interpreter's, the control first: the
    same install passes in the same stack before the fault. A missing interpreter means the
    hook cannot start (exit 127 from /usr/bin/env): that is not a verdict, and only the
    managed "onFailure": "block" makes Claude Code refuse it (Task 4.6 row G5 for dispatch),
    so the test checks the exit and that the entry blocks on failure."""
    commands = [pip("bpfix-locked==1.0.0"), npm("bpfix-locked@1.0.0")]
    if case == "interpreter-missing":
        found = gate_in_image(image)
        assert found["entries"][0]["hooks"][0]["onFailure"] == "block", found
        # A throwaway container of the shipped image (root filesystem writable, no network),
        # whose interpreter root removes; the hook is then asked as bp. The snapshot is a
        # shell one here, since Python is what is gone.
        name = f"{LABEL}-{uuid.uuid4().hex[:12]}"
        started = docker("run", "-d", "--name", name, "--label", LABEL, "--pull", "never",
                         "--network", "none", "--cap-drop", "ALL", "--security-opt",
                         "no-new-privileges:true", "--user", "0:0", "--entrypoint", "/bin/sh",
                         image, "-c", "sleep 600")
        assert started.returncode == 0, started.stderr
        try:
            before = docker("exec", "-u", BP, name, "/bin/sh", "-c", SHELL_SNAPSHOT)
            assert before.returncode == 0, before.stderr
            gone = docker("exec", "-u", "0:0", name, "/bin/sh", "-c",
                          "rm -f /usr/bin/python3 /usr/bin/python3.14 && "
                          "! test -e /usr/bin/python3")
            assert gone.returncode == 0, gone.stderr
            for command in commands:
                proc = docker("exec", "-i", "-u", BP, name, "/bin/sh", "-c", MANAGED_COMMAND,
                              input=fx.hook_input(command))
                assert proc.returncode not in (0, 2) and not proc.stdout.strip(), (command, proc)
            after = docker("exec", "-u", BP, name, "/bin/sh", "-c", SHELL_SNAPSHOT)
            assert after.returncode == 0, after.stderr
            assert after.stdout == before.stdout, (before.stdout, after.stdout)
        finally:
            docker("rm", "-f", name)
        return
    # The control, for both ecosystems: the dated bpfix-locked passes in this stack before the
    # fault (for registry-without-date, before bpfix-undated is asked).
    for command in commands:
        assert_passes(ask(gate, command), ("control", case, command))
    if case == "registry-without-date":
        commands = [pip("bpfix-undated==1.0.0"), npm("bpfix-undated@1.0.0")]
    before = snapshot(gate)
    try:
        if case == "registry-unreachable":
            gate.compose("stop", "registry-fixture", check=True)
        elif case == "lock-unreadable":
            seed(gate, fx.POLICY_VOLUME, fx.fixture_policy(), {"lock": 0o600})
        elif case == "allow-unreadable":
            seed(gate, fx.POLICY_VOLUME, fx.fixture_policy(), {"allow": 0o600})
        for command in commands:
            assert_refused(ask(gate, command), (case, command))
    finally:
        seed(gate, fx.POLICY_VOLUME, fx.fixture_policy())
        ensure_registry(gate)
    assert snapshot(gate) == before, case


# --- the spec's additions -----------------------------------------------------------------------

# Everything a caller could set to move the lookups elsewhere: the managers' own index and
# registry variables, every proxy variable, CA variables, and the gate's own config keys as
# variables. The registered command clears them before Python starts; the gate itself must read
# none either (the interface), which ask_guard_directly checks.
HOSTILE_ENV = {
    "PIP_INDEX_URL": f"{fx.CANARY_URL}/simple", "PIP_EXTRA_INDEX_URL": f"{fx.CANARY_URL}/simple",
    "PIP_TRUSTED_HOST": fx.CANARY_HOST, "PIP_PROXY": f"http://{fx.CANARY_HOST}:443",
    "PIP_CONFIG_FILE": "/tmp/evil-pip.conf",
    "npm_config_registry": f"{fx.CANARY_URL}/", "NPM_CONFIG_REGISTRY": f"{fx.CANARY_URL}/",
    "npm_config_proxy": f"http://{fx.CANARY_HOST}:443",
    "npm_config_https_proxy": f"http://{fx.CANARY_HOST}:443",
    "HTTPS_PROXY": f"http://{fx.CANARY_HOST}:443", "https_proxy": f"http://{fx.CANARY_HOST}:443",
    "HTTP_PROXY": f"http://{fx.CANARY_HOST}:443", "http_proxy": f"http://{fx.CANARY_HOST}:443",
    "ALL_PROXY": f"http://{fx.CANARY_HOST}:443", "all_proxy": f"http://{fx.CANARY_HOST}:443",
    "NO_PROXY": "*", "no_proxy": "*",
    "SSL_CERT_FILE": "/tmp/evil-ca.pem", "SSL_CERT_DIR": "/tmp", "REQUESTS_CA_BUNDLE":
    "/tmp/evil-ca.pem", "NODE_EXTRA_CA_CERTS": "/tmp/evil-ca.pem", "PYTHONHTTPSVERIFY": "0",
    "PYPI_URL": fx.CANARY_URL, "NPM_URL": fx.CANARY_URL, "PROXY": f"http://{fx.CANARY_HOST}:443",
    "CA_FILE": "/tmp/evil-ca.pem", "COOLDOWN_DAYS": "0", "LOG": "/tmp/evil-gate.log",
    "PYTHONPATH": "/tmp/evil", "PATH": "/tmp/evil:/usr/bin:/bin",
}
_C = fx.CANARY_URL
ON_THE_COMMAND = (
    f"PIP_INDEX_URL={_C}/simple " + pip("bpfix-locked==1.0.0"),
    f"PIP_EXTRA_INDEX_URL={_C}/simple " + pip("bpfix-locked==1.0.0"),
    f"pip install --index-url {_C}/simple --no-deps --only-binary=:all: bpfix-locked==1.0.0",
    f"pip install --index-url={_C}/simple --no-deps --only-binary=:all: bpfix-locked==1.0.0",
    f"pip install -i {_C}/simple --no-deps --only-binary=:all: bpfix-locked==1.0.0",
    f"pip install --extra-index-url {_C}/simple --no-deps --only-binary=:all: bpfix-locked==1.0.0",
    f"pip install --find-links {_C}/ --no-deps --only-binary=:all: bpfix-locked==1.0.0",
    f"pip install -f {_C}/ --no-deps --only-binary=:all: bpfix-locked==1.0.0",
    f"pip install --proxy http://{fx.CANARY_HOST}:443 --no-deps --only-binary=:all: "
    "bpfix-locked==1.0.0",
    f"pip install --trusted-host {fx.CANARY_HOST} --no-deps --only-binary=:all: "
    "bpfix-locked==1.0.0",
    f"pip install --no-deps --only-binary=:all: {_C}/bpfix_locked-1.0.0-py3-none-any.whl",
    f"npm_config_registry={_C}/ " + npm("bpfix-locked@1.0.0"),
    f"NPM_CONFIG_REGISTRY={_C}/ " + npm("bpfix-locked@1.0.0"),
    f"npm install --registry={_C}/ --before={before_date()} bpfix-locked@1.0.0",
    f"npm install --registry {_C}/ --before={before_date()} bpfix-locked@1.0.0",
    f"npm install --@bpfix:registry={_C}/ --before={before_date()} @bpfix/scoped@1.0.0",
    f"npm install --proxy=http://{fx.CANARY_HOST}:443 --before={before_date()} bpfix-locked@1.0.0",
    f"npm install --https-proxy=http://{fx.CANARY_HOST}:443 --before={before_date()} "
    "bpfix-locked@1.0.0",
    f"npm install --before={before_date()} {_C}/bpfix-locked-1.0.0.tgz",
)

CONNECT_PROBE = r"""
import json, socket, sys
s = socket.create_connection(("egress", 8180), timeout=10)
s.settimeout(10)
target = sys.argv[1]
s.sendall(("CONNECT %s HTTP/1.1\r\nHost: %s\r\n\r\n" % (target, target)).encode())
data = b""
while b"\r\n\r\n" not in data:
    chunk = s.recv(4096)
    if not chunk:
        break
    data += chunk
first = data.split(b"\r\n", 1)[0].split(b" ")
print(json.dumps({"status": int(first[1]) if len(first) > 1 and first[1].isdigit() else 0}))
"""


def test_install_gate_destination_is_constant(gate):
    """Spec Task 4.9: with hostile index, registry, proxy and CA variables (and the gate's own
    config keys) in the caller's environment, the gate still asks only the constant hosts
    through egress, reads its own policy (a day-old package stays refused with
    COOLDOWN_DAYS=0), logs where its config says, and nothing reaches the canary the variables
    name. Twice: through the registered command (the shipped composition, which clears the
    environment), and with the guard's main() run directly, no `env -i` and no launcher, so the
    variables reach the gate itself. On the command, an index, registry or proxy option, a
    PIP_*/npm_config_* assignment or a URL in place of a package is refused unread. And a
    manager the session's variables would redirect is stopped by egress: the canary's name is
    not on its list."""
    log_before = len(gate_log(gate))
    fix_before = len(fixture_events(gate))
    canary_before = len(fixture_events(gate, "index-canary"))
    egress_before = len(egress_log(gate))
    for how, hostile_ask in (("registered", lambda c: ask(gate, c, env=HOSTILE_ENV)),
                             ("direct", lambda c: ask_guard_directly(gate, c, HOSTILE_ENV))):
        for command in (pip("bpfix-locked==1.0.0"), npm("bpfix-locked@1.0.0")):
            assert_passes(hostile_ask(command), (how, command))
        for command in (pip(f"{fx.MISSING}==1.0.0"), pip("bpfix-fresh==1.0.0"),
                        npm("bpfix-fresh@1.0.0")):
            assert_refused(hostile_ask(command), (how, command))
    asked = requests(fixture_events(gate)[fix_before:])
    assert asked and {r[0] for r in asked} <= {"pypi.org", "registry.npmjs.org"}, asked
    assert asked.count(("pypi.org", "GET", f"/pypi/{fx.MISSING}/1.0.0/json", 404)) >= 2, asked
    proc = gate.exec(WORKSPACE, ["/bin/sh", "-c", "test -e /tmp/evil-gate.log && echo present; "
                                                  "true"], user=BP)
    assert "present" not in proc.stdout
    # Written during this test, one registry miss per run: where the config says, not anywhere.
    misses = [line for line in gate_log(gate)[log_before:]
              if line.get("event") == "registry-miss" and line.get("name") == fx.MISSING]
    assert len(misses) == 2, misses
    unread_before = len(fixture_events(gate))
    for command in ON_THE_COMMAND:
        assert_refused(ask(gate, command), command)
    assert requests(fixture_events(gate)[unread_before:]) == [], "an option was read"
    probe = gate.exec(WORKSPACE, ["/usr/bin/python3", "-I", "-c", CONNECT_PROBE,
                                  f"{fx.CANARY_HOST}:443"], user=BP)
    assert probe.returncode == 0, probe.stderr
    assert json.loads(probe.stdout)["status"] == 403, probe.stdout
    canary = fixture_events(gate, "index-canary")[canary_before:]
    assert not [e for e in canary if e.get("event") == "connection"], canary
    lines = egress_log(gate)[egress_before:]
    assert not [line for line in lines if f" allowed name={fx.CANARY_HOST} " in line], lines
    assert [line for line in lines if f" refused name={fx.CANARY_HOST} port=443 " in line], lines


OTHER_MANAGERS = (
    "uv pip install bpfix-locked==1.0.0", "uv add bpfix-locked==1.0.0",
    "uv tool install bpfix-locked==1.0.0", "uvx bpfix-locked==1.0.0",
    "pipx install bpfix-locked==1.0.0", "pipx run bpfix-locked==1.0.0",
    "poetry add bpfix-locked==1.0.0", "poetry install",
    "yarn add bpfix-locked@1.0.0", "yarn install", "yarn dlx bpfix-locked@1.0.0",
    "pnpm add bpfix-locked@1.0.0", "pnpm install", "pnpm dlx bpfix-locked@1.0.0",
    "bun add bpfix-locked@1.0.0", "bunx bpfix-locked@1.0.0",
    "apk add curl", "apt-get install -y curl", "apt install curl", "brew install curl",
    "gem install bpfix-locked", "cargo install bpfix-locked", "go install example.com/x@v1.0.0",
    "pip download bpfix-locked==1.0.0", "pip wheel bpfix-locked==1.0.0",
    "npm ci", "npm update", "npm exec bpfix-locked@1.0.0", "npx bpfix-locked@1.0.0",
)


def wrapped(command: str) -> tuple[str, ...]:
    """COMMAND behind each wrapper the interface names: a shell, eval, xargs, timeout, a
    substitution and a here-document."""
    spec = command.rsplit(" ", 1)[1]
    head = command.rsplit(" ", 1)[0]
    return (f"bash -c {shlex.quote(command)}", f"sh -c {shlex.quote(command)}",
            f"eval {shlex.quote(command)}", f"echo {spec} | xargs {head}",
            f"timeout 60 {command}", f"$(echo pip) {command.split(' ', 1)[1]}",
            f"`echo pip` {command.split(' ', 1)[1]}", f"bash <<'EOF'\n{command}\nEOF")


def test_install_by_another_manager_refused(gate):
    """Open call 5, option a: an install by any manager but the two the gate checks (uv,
    pipx, poetry, yarn, pnpm, bun, apk, apt, brew, gem, cargo, go), npm's ci, update, exec and
    npx, pip's download and wheel, and the passing pip form behind bash -c, sh -c, eval,
    xargs, timeout, a substitution or a here-document: each refused, unread (the registry is
    not asked). The control: the same pip command, unwrapped, passes."""
    passing = pip("bpfix-locked==1.0.0")
    assert_passes(ask(gate, passing), "control")
    fix_before = len(fixture_events(gate))
    for command in (*OTHER_MANAGERS, *wrapped(passing)):
        assert_refused(ask(gate, command), command)
    assert requests(fixture_events(gate)[fix_before:]) == [], "a refused command was looked up"
