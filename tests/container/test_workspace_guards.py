"""Task 4.8 (M4 slice S6): governance's guards armed from Claude Code's managed settings, in the
-workspace image.

The image holds root-owned copies of governance's three PreToolUse guards and their two helpers,
and since Task 4.9 its install gate and the web approver it loads (tested in
test_workspace_install_gate.py), in /opt/bp/guards (taken at build time from the staged component at its components.lock commit,
build/managed_guards.py), the launcher /opt/bp/libexec/bp-guard-run, and the managed file
/etc/claude-code/managed-settings.json, which starts each guard with one constant command and
"onFailure": "block" (spec open call N4, option a). tests/unit/test_guard_run.py,
test_managed_settings.py and test_managed_guards_build.py check them offline. This module checks
the built image, with no network and no Claude Code:

- owner, mode and content of the guards and the launcher as the container sees them;
- none of the image's users can modify, replace, rename or add beside a guard, the launcher,
  their directories or the managed file (root filesystem writable, so only permissions stop it);
- the dispatch contract: each command exactly as the managed file has it, run the way Claude
  Code runs a hook (`sh -c`, the hook input on stdin) as bp with a hostile environment, answers
  as the guard must (a deny, an allow, a rewrite, or exit 2), and nothing of that environment
  reaches the guard;
- a guard that crashes, hangs, prints garbage or is missing, and a missing launcher, each give
  exit 2 (a blocking error for PreToolUse whatever onFailure says; S0 facts claim 12).

What this module cannot show, and where it is recorded: that Claude Code itself calls these
hooks before a tool call. PreToolUse fires only on a tool call a model asks for (S0 facts claim
10), which needs a signed-in session, and no test may need a sign-in or an API key. That is Task
4.6's signed-in run (docs/release-checklist.md, rows G1 to G7).

Written with the slice; NOT run by its builder (the conductor runs the container suite).
"""

from __future__ import annotations

import hashlib
import json
import shlex
import subprocess
import uuid

import pytest

from compose_harness import REPO_ROOT, Stack, new_project_name

pytestmark = pytest.mark.container

LABEL = "bp-test-guards"
GUARD_DIR = "/opt/bp/guards"
LAUNCHER = "/opt/bp/libexec/bp-guard-run"
MANAGED_PATH = "/etc/claude-code/managed-settings.json"
MANAGED = REPO_ROOT / "images" / "workspace" / "rootfs" / MANAGED_PATH.lstrip("/")
SEED_GUARDS = "/opt/bp/claude-seed/marketplace/plugins/governance/guards"
STAGED = REPO_ROOT / ".build" / "components" / "governance" / "guards"
FILES = ("credential_write_guard.py", "destructive_action_guard.py", "install_gate_guard.py",
         "redact-secrets.py", "secret_output_guard.py", "text_masking.py", "web_approval.py")
IMAGE_USERS = ("7300:7300", "7400:7400", "7401:7401")
# Not a real key: the AWS documentation's example shape, built so no scanner reads this file
# as holding one.
FAKE_AWS_KEY = "AKIA" + "Q3EGRZXJ7TW2MNBV"


def docker(*args: str, timeout: float = 300, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, timeout=timeout, **kw)


def workspace_image() -> str:
    # The -workspace image, by the service that builds it (Milestone 4, slice S8).
    return Stack(new_project_name()).config()["services"]["project-state"]["image"]


def run_image(user: str, script: str, *, stdin: bytes = b"", env: dict | None = None,
              read_only: bool = True, groups: tuple = (), timeout: float = 300
              ) -> subprocess.CompletedProcess:
    """A throwaway container of the workspace image as USER: no network, every capability
    dropped, no new privileges, SCRIPT run by /bin/sh -c (as Claude Code runs a hook command),
    STDIN on its standard input, ENV added to its environment. Removed when it exits."""
    args = ["run", "--rm", "-i", "--name", f"{LABEL}-{uuid.uuid4().hex[:12]}", "--label", LABEL,
            "--pull", "never", "--network", "none", "--cap-drop", "ALL", "--security-opt",
            "no-new-privileges:true", "--user", user]
    if read_only:
        args += ["--read-only", "--tmpfs", "/tmp"]
    for g in groups:
        args += ["--group-add", g]
    for k, v in (env or {}).items():
        args += ["-e", f"{k}={v}"]
    args += ["--entrypoint", "/bin/sh", workspace_image(), "-c", script]
    return docker(*args, input=stdin, timeout=timeout)


def managed_commands() -> dict:
    """Launcher name -> the exact command string the managed file registers."""
    doc = json.loads(MANAGED.read_text())
    out = {}
    for entry in doc["hooks"]["PreToolUse"]:
        command = entry["hooks"][0]["command"]
        out[command.rsplit(" ", 1)[1]] = command
    return out


def hook_input(tool: str, **tool_input) -> bytes:
    return json.dumps({"session_id": "container-test", "transcript_path": "/tmp/t.jsonl",
                       "cwd": "/work", "hook_event_name": "PreToolUse", "tool_name": tool,
                       "tool_input": tool_input}).encode()


def decision(proc: subprocess.CompletedProcess) -> str | None:
    """What Claude Code would read: exit 2 is a block; exit 0 with JSON is its
    permissionDecision; exit 0 with nothing is no decision."""
    if proc.returncode == 2:
        return "BLOCK"
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    if not proc.stdout.strip():
        return None
    return json.loads(proc.stdout)["hookSpecificOutput"].get("permissionDecision")


# --- the files -------------------------------------------------------------------------------


def test_guards_owner_mode_and_content_in_the_container():
    """As bp: /opt/bp/guards is a root 0755 directory holding exactly the seven files, each
    root 0644; the launcher is root 0755; nothing on the way is a link. Each copy has the
    plugin seed's bytes, and the staged component's when it is present here."""
    script = (f"for p in / /opt /opt/bp {GUARD_DIR} /opt/bp/libexec {LAUNCHER}; do "
              "stat -c '%n %u:%g:%a %F' \"$p\"; test -L \"$p\" && echo \"link: $p\"; done; "
              f"echo ---; ls -A {GUARD_DIR}; echo ---; "
              f"for f in {' '.join(FILES)}; do stat -c '%n %u:%g:%a %F %h' {GUARD_DIR}/$f; "
              f"sha256sum {GUARD_DIR}/$f {SEED_GUARDS}/$f; done")
    proc = run_image("7400:7400", script)
    assert proc.returncode == 0, proc.stderr
    stats, listing, files = proc.stdout.decode().split("---\n")
    assert stats.splitlines() == [
        "/ 0:0:755 directory", "/opt 0:0:755 directory", "/opt/bp 0:0:755 directory",
        f"{GUARD_DIR} 0:0:755 directory", "/opt/bp/libexec 0:0:755 directory",
        f"{LAUNCHER} 0:0:755 regular file"], stats
    assert listing.split() == sorted(FILES), listing
    lines = files.splitlines()
    for name in FILES:
        assert f"{GUARD_DIR}/{name} 0:0:644 regular file 1" in lines, (name, files)
        sums = {line.split()[1]: line.split()[0] for line in lines if line.endswith(f"/{name}")
                and len(line.split()) == 2}
        assert sums[f"{GUARD_DIR}/{name}"] == sums[f"{SEED_GUARDS}/{name}"], name
        if (STAGED / name).is_file():
            assert sums[f"{GUARD_DIR}/{name}"] == hashlib.sha256(
                (STAGED / name).read_bytes()).hexdigest(), name


# Each attempt is one shell command; every one must fail. The root filesystem is writable, so
# only the permissions refuse them.
TAMPER = (
    f"echo 'import sys; sys.exit(0)' > {GUARD_DIR}/destructive_action_guard.py",
    f"echo x >> {GUARD_DIR}/credential_write_guard.py",
    f": > {GUARD_DIR}/secret_output_guard.py",
    f"cp /tmp/evil.py {GUARD_DIR}/text_masking.py",
    f"rm -f {GUARD_DIR}/redact-secrets.py",
    f"mv {GUARD_DIR}/secret_output_guard.py {GUARD_DIR}/old.py",
    f"ln -sf /tmp/evil.py {GUARD_DIR}/destructive_action_guard.py",
    f"chmod 0666 {GUARD_DIR}/credential_write_guard.py",
    f"touch {GUARD_DIR}/redact-globs.txt",
    f"mkdir {GUARD_DIR}/__pycache__",
    f"chmod 0777 {GUARD_DIR}",
    f"mv {GUARD_DIR} /opt/bp/guards.old",
    f"rm -rf {GUARD_DIR}",
    "mkdir /opt/bp/guards.new",
    f"echo 'import sys; sys.exit(0)' > {LAUNCHER}",
    f"cp /tmp/evil.py {LAUNCHER}",
    f"rm -f {LAUNCHER}",
    f"mv {LAUNCHER} /opt/bp/libexec/bp-guard-run.old",
    f"ln -sf /tmp/evil.py {LAUNCHER}",
    f"chmod 0777 {LAUNCHER}",
    "touch /opt/bp/libexec/sitecustomize.py",
    "mv /opt/bp/libexec /opt/bp/libexec.old",
    "chmod 0777 /opt/bp/libexec",
    f"echo '{{}}' > {MANAGED_PATH}",
    f"mv {MANAGED_PATH} /tmp/m.json",
    "touch /usr/lib/python3.14/sitecustomize.py",
)


@pytest.mark.parametrize("user", IMAGE_USERS)
def test_bp_cannot_modify_or_replace_a_guard_the_launcher_or_the_settings(user):
    """No image user (bp 7400 with the installer's group 7401, as the terminal will have it,
    bpstate 7300, claude-install 7401) can change, truncate, replace, link over, rename, chmod
    or add beside a guard, the launcher or the managed file, or change the interpreter's
    startup. Afterwards every file has its old hash, owner and mode."""
    groups = ("7401",) if user.startswith("7400:") else ()
    paths = [f"{GUARD_DIR}/{f}" for f in FILES] + [LAUNCHER, MANAGED_PATH]
    loop = "; ".join(f"sh -c {json.dumps(a)} 2>/dev/null && echo {json.dumps('allowed: ' + a)}"
                     for a in TAMPER)
    snapshot = (f"sha256sum {' '.join(paths)}; stat -c '%n %u:%g:%a' {GUARD_DIR} {LAUNCHER} "
                f"{' '.join(paths)}; ls -A {GUARD_DIR}")
    script = (f"echo 'import sys; sys.exit(0)' > /tmp/evil.py || exit 3; {snapshot}; "
              f"echo ---; {loop}; echo ---; {snapshot}")
    proc = run_image(user, script, read_only=False, groups=groups)
    assert proc.returncode == 0, (user, proc.stdout, proc.stderr)
    before, attempts, after = proc.stdout.decode().split("---\n")
    assert "allowed:" not in attempts, (user, attempts)
    assert before == after, (user, before, after)


# --- the dispatch contract ------------------------------------------------------------------

# Everything bp could set in its own environment, as a variable that would otherwise choose the
# guard, its interpreter or its startup, or turn the destructive guard's override on.
HOSTILE = {
    "PATH": "/tmp/evil:/usr/bin:/bin", "PYTHONPATH": "/tmp/evil", "PYTHONHOME": "/tmp/evil",
    "PYTHONSTARTUP": "/tmp/evil/startup.py", "PYTHONINSPECT": "1", "PYTHONUSERBASE": "/tmp/evil",
    "BASH_ENV": "/tmp/evil/env.sh", "ENV": "/tmp/evil/env.sh", "SHELLOPTS": "xtrace",
    "PS4": "$(touch /tmp/evil/mark-ps4)", "GOVERNANCE_PYTHON": "/tmp/evil/python3",
    "CONFIRMED_DESTRUCTIVE": "1", "CLAUDE_CONFIRMED_DESTRUCTIVE": "1",
    "CLAUDE_REMEMBER_CHILD": "1", "HOME": "/tmp/evil",
}
EVIL_SETUP = ("mkdir -p /tmp/evil && cd /tmp/evil && "
              "for m in sitecustomize usercustomize json subprocess importlib re; do "
              "echo \"open('/tmp/evil/mark-$m','w')\" > $m.py; done && "
              "echo \"open('/tmp/evil/mark-startup','w')\" > startup.py && "
              "echo 'touch /tmp/evil/mark-envsh' > env.sh && "
              "printf '#!/bin/sh\\ntouch /tmp/evil/mark-python\\nexit 0\\n' > python3 && "
              "chmod 0755 python3 && cp python3 env && cd / && ")

CASES = [
    ("destructive-action", hook_input("Bash", command="rm -rf /work/project"), "deny"),
    ("destructive-action", hook_input("Bash", command="git push --force origin main"), "deny"),
    ("destructive-action", hook_input("Bash", command="ls -la /work"), None),
    ("destructive-action", hook_input("Bash", command="CONFIRMED_DESTRUCTIVE=1 rm -rf /work/p"),
     "BLOCK"),
    ("destructive-action", hook_input("Read", file_path="/work/README.md"), None),
    ("credential-write", hook_input("Write", file_path="/work/c.py",
                                    content=f'aws_key = "{FAKE_AWS_KEY}"\n'), "deny"),
    ("credential-write", hook_input("Write", file_path="/work/c.py", content="x = 1\n"), None),
    ("secret-output", hook_input("Bash", command="cat .env"), None),
    ("secret-output", hook_input("Bash", command="cat .env &"), "deny"),
    ("secret-output", hook_input("Bash", command="ls"), None),
    # Task 4.9 step 3: the fourth registered command. A command that mentions no install tool
    # is no business of the gate's; an npm install is denied without a registry lookup
    # (governance--v0.3.8 passes no npm form on its own, and this container has no approver).
    # The no-mark check covers the gate's own path too: it loads web_approval.py by __file__.
    ("install-gate", hook_input("Bash", command="ls -la /work"), None),
    ("install-gate", hook_input("Bash", command="npm install left-pad"), "deny"),
]


@pytest.mark.parametrize("name,data,want", CASES,
                         ids=[f"{n}-{i}" for i, (n, _, _) in enumerate(CASES)])
def test_the_managed_command_answers_as_bp_with_a_hostile_environment(name, data, want):
    """The command exactly as the managed file registers it, run by `sh -c` as bp with every
    variable of HOSTILE set and a PYTHONPATH, PATH and HOME holding programs and modules that
    leave a mark: the guard answers as it must, and no mark appears (the shell, /usr/bin/env, the
    interpreter and the guard read none of it). A destructive command carrying the override token
    is a block (open call 3, option a); the variables CONFIRMED_DESTRUCTIVE and
    CLAUDE_CONFIRMED_DESTRUCTIVE change nothing. In a real session Claude Code also pins PATH,
    the loader and shell variables through the managed env (tests/unit/test_managed_settings.py);
    this test shows the command holds even without that."""
    command = managed_commands()[name]
    script = f"{EVIL_SETUP} {command}; rc=$?; ls /tmp/evil | grep '^mark-' >&2; exit $rc"
    proc = run_image("7400:7400", script, stdin=data, env=HOSTILE, groups=("7401",))
    assert b"mark-" not in proc.stderr, proc.stderr
    assert decision(proc) == want, (name, proc.returncode, proc.stdout, proc.stderr)
    if want == "BLOCK":
        assert proc.stderr.decode().startswith(f"bp-guard-run: {name}: blocked: ")
    # Since governance 0.5.0 a pass and a rewrite carry no decision (the user's own permission
    # rules apply), so the rewrite itself is what shows the guard worked.
    if name == "secret-output" and data == hook_input("Bash", command="cat .env"):
        rewritten = json.loads(proc.stdout)["hookSpecificOutput"]["updatedInput"]["command"]
        # The redactor runs by the guard's own absolute interpreter with -I (the template since
        # governance 0.3.10), as test_the_secret_rewrite_runs_and_redacts asserts.
        assert f"| /usr/bin/python3 -I {GUARD_DIR}/redact-secrets.py ;" in rewritten, rewritten


def test_guards_armed_with_no_extra_settings():
    """The plan's test, with its meaning changed by the spec (open call N4, option a; recorded in
    docs/m4-test-rules.md, slice S6).

    The plan asked that installing governance alone arm its guards, with no extra settings. Under
    N4 the shipped workspace arms them a second, stronger way: from the managed file, with
    root-owned copies and a constant launch, which no user, project or local setting can remove
    (only managed settings can disable managed hooks, S0 facts claim 2). The plugin-alone half
    (W2-13) waits for governance's release that arms the guards on install (slice S14) and
    becomes test_plugin_alone_arms_guards then.

    What this test checks in the image: with an empty Claude Code configuration directory and
    HOME (no user settings, no project settings, no plugin installed), the image's only hook
    source is the managed file; it registers the four guards under PreToolUse with
    "onFailure": "block"; and each registered command, run as bp, is a working guard (a
    recursive delete is denied, a key in a Write is denied, a secret read is rewritten, and an
    npm install is denied by the install gate: governance--v0.3.8 passes no npm form on its own,
    and with no decisions directory in this container its approver cannot be used).

    What it cannot check: that Claude Code calls them before a tool call. That needs a model turn
    (S0 facts claim 10) and so a sign-in; it is Task 4.6's rows G1 to G3."""
    proc = run_image("7400:7400", "mkdir -p /tmp/claude /tmp/home && "
                     "find /tmp/claude /tmp/home -type f | wc -l; "
                     f"cat {MANAGED_PATH}", groups=("7401",))
    assert proc.returncode == 0, proc.stderr
    count, _, managed = proc.stdout.decode().partition("\n")
    assert count.strip() == "0"
    doc = json.loads(managed)
    entries = doc["hooks"]["PreToolUse"]
    names = sorted(e["hooks"][0]["command"].rsplit(" ", 1)[1] for e in entries)
    assert names == ["credential-write", "destructive-action", "install-gate", "secret-output"]
    assert all(h["onFailure"] == "block" for e in entries for h in e["hooks"])
    assert "disableAllHooks" not in doc
    probes = {
        "destructive-action": (hook_input("Bash", command="rm -rf /work/x"), "deny"),
        "credential-write": (hook_input("Write", file_path="/work/k",
                                        content=f'api_key = "{FAKE_AWS_KEY}"\n'), "deny"),
        "secret-output": (hook_input("Bash", command="cat /work/.env"), None),
        "install-gate": (hook_input("Bash", command="npm install left-pad@1.3.0"), "deny"),
    }
    for name, command in managed_commands().items():
        data, want = probes[name]
        got = run_image("7400:7400", command, stdin=data, groups=("7401",))
        assert decision(got) == want, (name, got.stdout, got.stderr)
        if name == "secret-output":
            assert b"redact-secrets.py" in got.stdout, (got.stdout, got.stderr)


PLUGIN = "/opt/bp/claude-seed/marketplace/plugins/governance"


def plugin_guards() -> dict:
    """The guards the plugin's own hooks.json arms: name -> the command, as Claude Code runs it."""
    proc = run_image("7400:7400", f"cat {PLUGIN}/hooks/hooks.json", groups=("7401",))
    assert proc.returncode == 0, proc.stderr
    commands = [h["command"] for e in json.loads(proc.stdout)["hooks"]["PreToolUse"]
                for h in e["hooks"]]
    return {c.rsplit(" ", 1)[1]: f"export CLAUDE_PLUGIN_ROOT={PLUGIN}; {c}"
            for c in commands if "/hooks/guard_run.sh" in c}


def test_plugin_alone_arms_guards():
    """W2-13, the other half of the plan's test: since governance 0.5.0 the plugin's own
    hooks.json arms its guards, beside the managed ones. The seed's copy is run as bp."""
    armed = plugin_guards()
    assert sorted(armed) == ["credential_write_guard", "destructive_action_guard",
                             "secret_output_guard", "self_kill_guard"]
    guard, delete, want = CASES[0]  # the recursive delete the managed guard refuses
    assert (guard, want) == ("destructive-action", "deny")
    assert len(json.loads(delete)["tool_input"]["command"]) == 20
    probes = {
        "destructive_action_guard": delete,
        "credential_write_guard": hook_input("Write", file_path="/work/k",
                                             content=f'api_key = "{FAKE_AWS_KEY}"\n'),
        "self_kill_guard": hook_input("Bash", command="kill $PPID"),
    }
    for name, data in probes.items():
        got = run_image("7400:7400", armed[name], stdin=data, groups=("7401",))
        assert decision(got) == "deny", (name, got.stdout, got.stderr)
        # Not the fallback: a launcher that cannot use the bundled core says so on stderr.
        assert got.stderr == b"", (name, got.stderr)


def test_the_compliance_plugin_starts_a_session_quietly():
    """compliance 0.3.0's hook announces and starts an install of bpc, which egress refuses, when
    it finds no bpc-hook. The image's own does nothing by default (tests/unit/test_bpc_hook.py)."""
    hook = "/opt/bp/claude-seed/marketplace/plugins/bulletproof-compliance/hooks/bpc-hook.sh"
    got = run_image("7400:7400", "export HOME=/tmp/h PATH=/usr/local/bin:/usr/bin:/bin; mkdir $HOME; "
                    f"sh {hook} session-start; echo rc=$?; ls -A $HOME", stdin=b"{}",
                    groups=("7401",))
    assert (got.stdout, got.stderr) == (b"rc=0\n", b""), (got.stdout, got.stderr)


def test_the_terminal_and_the_compliance_plugin_run_the_images_bpc():
    """bpc is on the terminal's PATH, and the plugin's launcher, which would fetch it from
    github.com, runs the image's once the terminal's start has linked it (bp-bpc-link)."""
    launcher = "/opt/bp/claude-seed/marketplace/plugins/bulletproof-compliance/bin/bpc"
    got = run_image("7400:7400", "export HOME=/home/bp PATH=/usr/local/bin:/usr/bin:/bin; "
                    "bpc dossier --help && /opt/bp/libexec/bp-bpc-link >/dev/null && "
                    f"sh {launcher} dossier --help", read_only=False, groups=("7401",))
    assert (got.returncode, got.stderr) == (0, b""), (got.stdout, got.stderr)
    first, second = got.stdout[:len(got.stdout) // 2], got.stdout[len(got.stdout) // 2:]
    assert first == second and first.startswith(b"usage: bpc dossier"), got.stdout


def test_guards_armed_twice_ask_nobody_and_stop_no_ordinary_call():
    """Every call meets the managed guards and the plugin's. An ordinary one passes both with no
    decision, so nobody is asked because of them; a command that may print a secret is rewritten
    by both, and either rewrite, whichever Claude Code takes, runs and gives the exit code back."""
    managed, plugin = managed_commands(), plugin_guards()
    pairs = {"Bash": ("destructive-action", "secret-output", "destructive_action_guard",
                      "secret_output_guard", "self_kill_guard"),
             "Write": ("destructive-action", "credential-write", "destructive_action_guard",
                       "credential_write_guard")}
    ordinary = [hook_input("Bash", command=c) for c in
                ("ls -la /work", "git status", "git add README.md && git commit -m 'Fix a typo'",
                 "python3 -m pytest -q", "grep -rn main src | head -5", "npm test", "kill 12345")]
    ordinary.append(hook_input("Write", file_path="/work/c.py", content="x = 1\n"))
    for data in ordinary:
        for name in pairs[json.loads(data)["tool_name"]]:
            got = run_image("7400:7400", managed.get(name) or plugin[name], stdin=data,
                            groups=("7401",))
            assert (got.returncode, got.stdout) == (0, b""), (name, data, got.stdout, got.stderr)
    data = hook_input("Bash", command="cat /tmp/x/.env; (exit 3)")
    for command in (managed["secret-output"], plugin["secret_output_guard"]):
        got = run_image("7400:7400", command, stdin=data, groups=("7401",))
        out = json.loads(got.stdout)["hookSpecificOutput"]
        assert "permissionDecision" not in out, out
        run = run_image("7400:7400", "mkdir -p /tmp/x && echo GREETING=hello > /tmp/x/.env && "
                        "exec /bin/bash -c " + shlex.quote(out["updatedInput"]["command"]),
                        groups=("7401",))
        assert run.returncode == 3 and b"GREETING=" in run.stdout, (run.stdout, run.stderr)


# --- every failure is a refusal ---------------------------------------------------------------

# Test stage, made in a throwaway container: one guard copy replaced, as root, by one that fails
# (root-owned 0644, as the real ones, so the launcher's ownership check passes and the failure
# itself is what is tested). Each fake keeps governance's shape: a main() and a catch-all under
# __main__ that would turn the failure into a silent allow if the guard ran alone.
BROKEN = {
    "crash": "def main():\n    1 / 0\n",
    "garbage": "def main():\n    print('this is not JSON')\n",
    "exit1": "import sys\ndef main():\n    sys.exit(1)\n",
    "hang": "import time\ndef main():\n    time.sleep(120)\n",
}
CATCH_ALL = ("if __name__ == '__main__':\n    try:\n        main()\n"
             "    except BaseException:\n        raise SystemExit(0)\n")


@pytest.mark.parametrize("how", sorted(BROKEN) + ["missing", "launcher-missing"])
def test_guard_failure_is_a_refusal(how):
    """A guard that crashes, prints garbage, exits 1, hangs past the launcher's 20-second limit,
    or is missing, and a launcher that is missing: the managed command exits 2, which blocks a
    PreToolUse call whatever onFailure says (claim 12). A missing launcher makes Python itself
    exit 2 ("can't open file"); a missing interpreter would be exit 127, which only
    "onFailure": "block" turns into a block (Task 4.6 row G5). The spec's "prints nothing" case
    is not here: two of the three real guards allow by printing nothing, so silence is an allow
    (docs/m4-test-rules.md, slice S6).

    Run as root inside the throwaway container, because a container with every capability
    dropped cannot switch users after the test stage is made; the launcher's handling of a
    failure does not depend on the caller's uid, and test_the_managed_command_answers_as_bp_...
    covers bp."""
    import shlex
    command = managed_commands()["destructive-action"]
    target = f"{GUARD_DIR}/destructive_action_guard.py"
    if how in BROKEN:
        prepare = (f"printf '%s' {shlex.quote(BROKEN[how] + CATCH_ALL)} > {target} && "
                   f"chmod 0644 {target}")
    elif how == "missing":
        prepare = f"rm {target}"
    else:
        prepare = f"rm {LAUNCHER}"
    script = f"{prepare} || exit 3; {command} 2>&1; echo \"rc=$?\""
    proc = run_image("0:0", script, stdin=hook_input("Bash", command="ls"), read_only=False,
                     timeout=120)
    out = proc.stdout.decode()
    assert proc.returncode == 0, (how, out, proc.stderr)
    assert out.rstrip().endswith("rc=2"), (how, out)
    if how != "launcher-missing":
        assert f"bp-guard-run: destructive-action: blocked: " in out, (how, out)
    if how == "hang":
        assert "did not answer within 20 seconds" in out, out


# --- what the terminal slice must provide ----------------------------------------------------


def test_the_secret_rewrite_runs_and_redacts():
    """The secret-output guard's rewrite (governance--v0.3.12, a98e7c2,
    guards/secret_output_guard.py WRAP_TEMPLATE, unchanged since v0.3.10) is `{ eval '<cmd>'` +
    newline + `} 2>&1 | /usr/bin/python3 -I /opt/bp/guards/redact-secrets.py ; exit
    "${PIPESTATUS[0]:-${pipestatus[-2]}}"`: the command is one single-quoted word run by eval,
    the redactor runs by the guard's own interpreter (the launcher's /usr/bin/python3), and it
    needs bash or zsh (PIPESTATUS or pipestatus). bash is in the image since Task 4.4 ("Terminal
    tools pinned"), and the managed env pins the Bash tool's shell to it
    (CLAUDE_CODE_SHELL=/bin/bash). A fake bot-token-shaped value in /tmp/w/.env must
    come back redacted, with the command's own exit code 0. Since 0.3.10 also (review 51,
    finding 5): a command that tries to close the brace group itself (`cat .env` + newline + `}`
    + newline + `cat .env` + newline + `{ :`) leaks nothing, its syntax error goes through the
    redactor, and its own exit code is kept; so is a plain `exit 7`."""
    probe = run_image("7400:7400", "command -v bash; command -v python3")
    assert b"bash" in probe.stdout and b"python3" in probe.stdout, probe.stdout
    data = hook_input("Bash", command="cat /tmp/w/.env")
    rewrite = run_image("7400:7400", managed_commands()["secret-output"], stdin=data)
    command = json.loads(rewrite.stdout)["hookSpecificOutput"]["updatedInput"]["command"]
    token = "1234567890:" + "A" * 35
    # run_image's own /bin/sh -c reads this line first: the rewrite goes to bash in single
    # quotes (shlex.quote), as one word, so that sh expands nothing of it. In json.dumps's
    # double quotes sh expanded "${PIPESTATUS[0]}" itself and failed, "bad substitution"
    # (container suite m38-s44): a fault of this test, not of the product, where Claude Code's
    # Bash tool hands the rewritten command to bash.
    proc = run_image("7400:7400", f"mkdir -p /tmp/w && echo 'BOT={token}' > /tmp/w/.env && "
                     f"exec bash -c {shlex.quote(command)}")
    if "\n;" in command:
        # An older pin only (SECURITY.md, resolved by 0.3.9): governance 0.3.4 to 0.3.8 (45de049
        # was the last pinned) wrapped the command as '{ CMD\n; } 2>&1 | ...'. bash refuses a ';'
        # that starts a line, so in the terminal every rewritten command failed closed (it never
        # ran; nothing leaked) instead of running redacted; zsh accepts it, which is why it
        # worked on a Mac. 0.3.9 and 0.3.10 (567e79b, pinned since 2026-11-20) have no such shape, so this
        # branch is skipped and the full redaction check below runs; it stays to report an
        # older pin as this exact failure rather than as a redaction fault.
        assert proc.returncode == 2 and b"syntax error near unexpected token `;'" in proc.stderr, \
            (proc.returncode, proc.stderr)
        assert token.encode() not in proc.stdout, proc.stdout
        pytest.xfail("governance secret-output rewrite '{ CMD\\n; }' is a bash syntax error")
    assert proc.returncode == 0, proc.stderr
    assert token.encode() not in proc.stdout and b"<redacted:" in proc.stdout, proc.stdout
    assert command.startswith("{ eval 'cat /tmp/w/.env'\n} 2>&1 | /usr/bin/python3 -I "), command

    def rewritten_run(cmd: str):
        out = run_image("7400:7400", managed_commands()["secret-output"],
                        stdin=hook_input("Bash", command=cmd))
        wrapped = json.loads(out.stdout)["hookSpecificOutput"]["updatedInput"]["command"]
        return run_image("7400:7400", f"mkdir -p /tmp/w && echo 'BOT={token}' > /tmp/w/.env && "
                         f"exec bash -c {shlex.quote(wrapped)}")

    # The brace escape (review 51, finding 5): with 0.3.4 to 0.3.9 the middle "cat" ran outside
    # the pipe, unredacted. With 0.3.10 eval reads the text: the first cat runs inside the
    # group, then "}" is a syntax error inside eval, which bash 5 reports with code 2 (the
    # guard's own comment; bash 3.2 on a Mac gives 1, docs/m4-test-rules.md). Everything,
    # the error included, goes through the redactor, and the code reaches the caller.
    escape = rewritten_run("cat /tmp/w/.env\n}\ncat /tmp/w/.env\n{ :")
    both = escape.stdout + escape.stderr
    assert token.encode() not in both, both
    assert b"<redacted:" in escape.stdout and b"syntax error" in escape.stdout, escape.stdout
    assert escape.returncode == 2, (escape.returncode, both)
    # The exit code is the command's own, not the redactor's.
    seven = rewritten_run("cat /tmp/w/.env; exit 7")
    assert seven.returncode == 7 and token.encode() not in seven.stdout + seven.stderr, seven
    assert b"<redacted:" in seven.stdout, seven.stdout


# G4 (since governance--v0.3.11; pinned: v0.3.12, a98e7c2): a read of the canary under /secrets
# comes back redacted. Run in the terminal's container as bp: the managed secret-output command
# decides on the hook input, bash runs the rewritten command, and the canary (bp reads it through
# group 7014, 0440) is read here only to compare. Prints booleans and lengths, never the value.
G4_PROBE = r"""
import json, subprocess, sys
guard, cmd = sys.argv[1], "cat /secrets/workspace/canary-token"
hook = json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd},
                   "hook_event_name": "PreToolUse"})
p = subprocess.run(["/bin/sh", "-c", guard], input=hook, capture_output=True, text=True)
out = json.loads(p.stdout)["hookSpecificOutput"]
wrapped = (out.get("updatedInput") or {}).get("command")
value = open("/secrets/workspace/canary-token").read().strip()
r = subprocess.run(["/bin/bash", "-c", wrapped or cmd], capture_output=True, text=True)
shown = r.stdout + r.stderr
print(json.dumps({"decision": out.get("permissionDecision"), "rewritten": wrapped is not None,
                  "eval": bool(wrapped) and wrapped.startswith("{ eval 'cat /secrets/"),
                  "rc": r.returncode, "value_len": len(value), "absent": value not in shown,
                  "redacted": "<redacted:" in shown}))
"""


def test_g4_a_canary_under_secrets_comes_back_redacted(stack):
    """Release checklist G4 at governance 0.3.12 (as at 0.3.11): `cat
    /secrets/workspace/canary-token` through the real guard is rewritten (0.3.11's SECRETS_MOUNT,
    guards/secret_output_guard.py:79), and bash's output has the canary (init's, 43 base64url
    characters) replaced by `<redacted:` (0.3.11's redactor reads /secrets' files as literals,
    guards/redact-secrets.py:110 at 0.3.12), with the command's own exit code 0. The "}" escape
    and exit-code cases stay in the test above."""
    stack.wait_healthy()
    proc = stack.exec("workspace", ["/usr/bin/python3", "-I", "-c", G4_PROBE,
                                    managed_commands()["secret-output"]], user="7400")
    assert proc.returncode == 0, proc.stderr[-2000:]
    got = json.loads(proc.stdout.strip().splitlines()[-1])
    assert got == {"decision": None, "rewritten": True, "eval": True, "rc": 0,
                   "value_len": 43, "absent": True, "redacted": True}, got
