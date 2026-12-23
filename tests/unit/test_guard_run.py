"""bp-guard-run, the closed launcher of the managed guards (Task 4.8, M4 slice S6), offline.

The program (images/workspace/rootfs/opt/bp/libexec/bp-guard-run) is what Claude Code's managed
settings start for each of governance's four PreToolUse guards. These tests run it two ways:

- in process, with its Settings pointed at a directory of fake guards made here (each a small
  Python program that records its environment, its arguments, sys.path and the bytes it read,
  then answers, crashes, hangs or prints garbage as told);
- as a real subprocess: a copy of the program whose four path and owner constants (and only
  those; each substitution must hit exactly once) point at the same directory, started with a
  hostile environment, the way Claude Code starts a hook.

The real guards at the locked governance tag are run through it too, from the staged component
when it is present (.build/components/governance, git-ignored): the destructive-action guard
denies a recursive delete, the credential-write guard denies a real-looking key, the
secret-output guard rewrites `cat .env`, the install gate gives no decision for a command that
is no install (its refusals go to the web approver, which this offline suite never asks: the
container suite drives them, tests/container/test_workspace_install_gate.py). Their real
dispatch by Claude Code is the container suite's and Task 4.6's.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import math
import os
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "images" / "workspace" / "rootfs" / "opt" / "bp" / "libexec" / "bp-guard-run"
STAGED = REPO_ROOT / ".build" / "components" / "governance"
sys.dont_write_bytecode = True

GUARD_FILES = {"destructive-action": "destructive_action_guard.py",
               "credential-write": "credential_write_guard.py",
               "secret-output": "secret_output_guard.py",
               "install-gate": "install_gate_guard.py"}
HOSTILE_ENV = {
    "PYTHONPATH": "{evil}", "PYTHONHOME": "{evil}", "PYTHONSTARTUP": "{evil}/startup.py",
    "PYTHONINSPECT": "1", "PYTHONSAFEPATH": "0", "PYTHONUSERBASE": "{evil}",
    "BASH_ENV": "{evil}/bashenv", "ENV": "{evil}/env", "SHELLOPTS": "xtrace",
    "PS4": "$(touch {evil}/ps4)", "LD_PRELOAD": "{evil}/evil.so",
    "LD_LIBRARY_PATH": "{evil}",
    "PATH": "{evil}:/usr/bin:/bin", "HOME": "{evil}",
    "CONFIRMED_DESTRUCTIVE": "1", "CLAUDE_CONFIRMED_DESTRUCTIVE": "1",
    "CLAUDE_REMEMBER_CHILD": "1", "GOVERNANCE_PYTHON": "{evil}/python3",
    "BP_GUARD_DIR": "{evil}", "BP_GUARD_PYTHON": "{evil}/python3", "GUARD": "{evil}/evil.py",
    "ANTHROPIC_API_KEY": "sk-ant-not-a-real-key-000000000000",
}


def load():
    loader = importlib.machinery.SourceFileLoader("bp_guard_run", str(SCRIPT))
    spec = importlib.util.spec_from_loader("bp_guard_run", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


gr = load()

# A fake guard: records what it saw into <its dir>/report-<name>.json, then behaves as the
# control file beside it says.
FAKE = r'''
import json, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
NAME = os.path.basename(__file__)
try:
    with open(os.path.join(HERE, "control.json")) as f:
        CTL = json.load(f).get(NAME, {})
except FileNotFoundError:
    CTL = {}

def main():
    data = sys.stdin.buffer.read()
    with open(os.path.join(HERE, "report-" + NAME + ".json"), "w") as f:
        json.dump({"env": dict(os.environ), "argv": sys.argv, "path": sys.path,
                   "stdin": data.hex(), "cwd": os.getcwd(), "pid": os.getpid(),
                   "flags": [sys.flags.isolated, sys.flags.no_site,
                             sys.flags.dont_write_bytecode, sys.flags.ignore_environment],
                   "executable": sys.executable}, f)
    act = CTL.get("act", "silent")
    if act == "silent":
        sys.exit(0)
    if act == "deny":
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                          "permissionDecision": "deny", "permissionDecisionReason": "no"}}))
        sys.exit(0)
    if act == "allow":
        sys.stdout.write(CTL["text"])
        sys.exit(0)
    if act == "crash":
        raise RuntimeError("guard bug")
    if act == "exit":
        sys.stderr.write(CTL.get("stderr", ""))
        sys.exit(CTL["code"])
    if act == "garbage":
        sys.stdout.write(CTL["text"])
        sys.exit(0)
    if act == "hang":
        if CTL.get("child"):
            import subprocess
            p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            with open(os.path.join(HERE, "child.pid"), "w") as f:
                f.write(str(p.pid))
        time.sleep(60)
    if act == "signal":
        import signal
        os.kill(os.getpid(), signal.SIGKILL)
    if act == "big":
        sys.stdout.write("{" + '"a":"' + "x" * (2 * 1024 * 1024) + '"}')
        sys.exit(0)

# A guard's own catch-all, as governance's guards have it; the launcher must not run it.
if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(0)
'''


@pytest.fixture
def guards(tmp_path) -> Path:
    d = tmp_path / "guards"
    d.mkdir()
    for name in GUARD_FILES.values():
        (d / name).write_text(FAKE)
        (d / name).chmod(0o644)
    d.chmod(0o755)
    return d


def control(guards: Path, name: str, **ctl) -> None:
    path = guards / "control.json"
    data = json.loads(path.read_text()) if path.exists() else {}
    os.chmod(guards, 0o755 | stat.S_IWUSR)
    data[GUARD_FILES[name]] = ctl
    path.write_text(json.dumps(data))
    path.chmod(0o644)


def report(guards: Path, name: str) -> dict | None:
    path = guards / f"report-{GUARD_FILES[name]}.json"
    return json.loads(path.read_text()) if path.exists() else None


def settings(guards: Path, timeout: float = 10.0):
    return gr.Settings(python=sys.executable, guard_dir=str(guards), owner=os.getuid(),
                       timeout=timeout)


def hook_input(tool: str = "Bash", **tool_input) -> bytes:
    return json.dumps({"session_id": "s", "hook_event_name": "PreToolUse", "tool_name": tool,
                       "tool_input": tool_input or {"command": "ls"}}).encode()


def blocked(answer, needle: str = "") -> bool:
    return (answer.code == 2 and answer.stdout == b"" and answer.stderr.startswith("bp-guard-run: ")
            and ": blocked: " in answer.stderr and needle in answer.stderr
            and answer.stderr.endswith("\n") and answer.stderr.count("\n") == 1)


# --- the constants ---------------------------------------------------------------------------


def test_the_constants_are_the_image_paths():
    """The program names the interpreter, the guard directory and the owner it trusts as
    constants; main() uses exactly those (Settings' defaults), and its interpreter comes from
    no variable."""
    assert (gr.PYTHON, gr.GUARD_DIR, gr.OWNER_UID) == ("/usr/bin/python3", "/opt/bp/guards", 0)
    assert gr.Settings() == gr.Settings(python="/usr/bin/python3", guard_dir="/opt/bp/guards",
                                        owner=0, timeout=gr.TIMEOUT_S)
    assert gr.GUARDS == GUARD_FILES
    assert gr.GUARD_ENV == {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    assert SCRIPT.read_text().startswith("#!/usr/bin/python3 -I\n")
    assert os.access(SCRIPT, os.X_OK)
    text = SCRIPT.read_text()
    assert "os.environ" not in text and "getenv" not in text and "environb" not in text
    assert "shell=True" not in text


# --- what passes -----------------------------------------------------------------------------


def test_silence_passes_through(guards):
    """A guard that exits 0 and prints nothing gives no decision: the launcher exits 0 and prints
    nothing (destructive-action and secret-output allow that way)."""
    control(guards, "destructive-action", act="silent")
    answer = gr.run(["destructive-action"], hook_input(), settings(guards))
    assert answer == gr.Answer(0, b"", "")
    assert report(guards, "destructive-action") is not None


def test_an_allow_passes_through_byte_for_byte(guards):
    """A guard's JSON answer is relayed unchanged: the bytes, the key order, the trailing
    newline, the secret-output guard's rewritten command."""
    text = ('{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": '
            '"allow", "updatedInput": {"command": "{ cat .env\\n; } 2>&1 | python3 r.py"}},'
            ' "systemMessage": "redacted \\u00e9"}\n')
    control(guards, "secret-output", act="allow", text=text)
    answer = gr.run(["secret-output"], hook_input(command="cat .env"), settings(guards))
    assert answer.code == 0 and answer.stderr == ""
    assert answer.stdout == text.encode()


def test_a_deny_passes_through(guards):
    control(guards, "credential-write", act="deny")
    answer = gr.run(["credential-write"], hook_input("Write", file_path="/work/x", content="y"),
                    settings(guards))
    assert answer.code == 0
    assert json.loads(answer.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_stdin_reaches_the_guard_unchanged(guards):
    """The exact bytes: odd spacing, escapes, non-ASCII text, a large Write payload."""
    raw = (b'{ "tool_name" : "Write",\n  "tool_input": {"file_path": "/work/a b",'
           b' "content": "line\\u0000 \xc3\xa9\\n' + b"z" * 300_000 + b'"} }\n')
    control(guards, "credential-write", act="silent")
    answer = gr.run(["credential-write"], raw, settings(guards))
    assert answer.code == 0
    assert bytes.fromhex(report(guards, "credential-write")["stdin"]) == raw


# --- the environment, the interpreter and the script cannot be chosen ------------------------


def test_the_guard_gets_a_cleared_fixed_environment(guards, tmp_path, monkeypatch):
    """In process, with a hostile environment around the launcher: the guard sees PATH and LANG
    with the fixed values and nothing else (Python itself may add LC_CTYPE when it coerces a C
    locale, and macOS its text-encoding variable; neither comes from the caller). Python runs
    isolated, without site and without writing bytecode; its import path holds no caller
    directory; its working directory is /; the arguments are the runner and the guard only."""
    evil = tmp_path / "evil"
    evil.mkdir()
    for k, v in HOSTILE_ENV.items():
        monkeypatch.setenv(k, v.format(evil=evil))
    control(guards, "destructive-action", act="silent")
    assert gr.run(["destructive-action"], hook_input(), settings(guards)).code == 0
    seen = report(guards, "destructive-action")
    env = {k: v for k, v in seen["env"].items() if k not in ("LC_CTYPE", "__CF_USER_TEXT_ENCODING")}
    assert env == {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    assert not [p for p in seen["path"] if str(evil) in p or p in ("", ".")]
    assert seen["flags"] == [1, 1, 1, 1]
    assert seen["cwd"] == "/"
    assert seen["argv"] == ["-c", str(guards / GUARD_FILES["destructive-action"])]


def copy_with_constants(tmp_path: Path, guards: Path, timeout: float = 10.0,
                        alarm: int | None = None) -> Path:
    """The real program with its four constants pointed at the test's directory (and, when
    given, its runner's alarm). Each constant line must be found exactly once, so a renamed or
    duplicated constant fails here."""
    text = SCRIPT.read_text()
    subs = [(f'PYTHON = "{gr.PYTHON}"', f'PYTHON = {sys.executable!r}'),
            (f'GUARD_DIR = "{gr.GUARD_DIR}"', f'GUARD_DIR = {str(guards)!r}'),
            (f"OWNER_UID = {gr.OWNER_UID}", f"OWNER_UID = {os.getuid()}"),
            (f"TIMEOUT_S = {gr.TIMEOUT_S!r}", f"TIMEOUT_S = {timeout!r}")]
    if alarm is not None:
        subs.append(("ALARM_S = math.ceil(TIMEOUT_S + 2 * REAP_S)", f"ALARM_S = {alarm!r}"))
    for old, new in subs:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    out = tmp_path / "bin" / "bp-guard-run"
    out.parent.mkdir(exist_ok=True)
    out.write_text(text)
    return out


def launch(program: Path, args: list, data: bytes, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", "-S", "-B", str(program), *args], input=data,
                          capture_output=True, env=env, timeout=60)


def test_a_hostile_environment_reaches_nothing(guards, tmp_path):
    """The program as a real process, started with every variable the spec and governance found
    exploitable set to a hostile value, plus a PYTHONPATH holding a sitecustomize.py, a json.py
    and a subprocess.py that would leave a mark. Nothing of it reaches the launcher or the guard:
    no mark, the guard's environment is the fixed one, the same guard ran."""
    evil = tmp_path / "evil"
    evil.mkdir()
    for mod in ("sitecustomize", "usercustomize", "json", "subprocess", "importlib"):
        (evil / f"{mod}.py").write_text(
            f"open({str(evil / ('mark-' + mod))!r}, 'w').write('x')\n")
    (evil / "startup.py").write_text(f"open({str(evil / 'mark-startup')!r}, 'w').write('x')\n")
    env = {k: v.format(evil=evil) for k, v in HOSTILE_ENV.items()}
    program = copy_with_constants(tmp_path, guards)
    control(guards, "secret-output", act="deny")
    proc = launch(program, ["secret-output"], hook_input(command="cat .env"), env)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert sorted(p.name for p in evil.iterdir() if p.name.startswith("mark-")) == []
    seen = report(guards, "secret-output")
    env_seen = {k: v for k, v in seen["env"].items()
                if k not in ("LC_CTYPE", "__CF_USER_TEXT_ENCODING")}
    assert env_seen == {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    assert seen["argv"][1] == str(guards / "secret_output_guard.py")
    assert Path(seen["executable"]).resolve() == Path(sys.executable).resolve()


@pytest.mark.parametrize("args", [
    [], ["destructive-action", "credential-write"], ["destructive-action", "--x"],
    ["../guards/destructive_action_guard.py"], ["destructive_action_guard.py"],
    ["/tmp/evil.py"], ["DESTRUCTIVE-ACTION"], ["destructive-action "], [""],
    ["self-kill"], ["redact-secrets"], ["text-masking"],
])
def test_no_argument_can_swap_the_script(guards, tmp_path, args):
    """Only a name in the constant table selects a guard. A path, a file name, another of
    governance's files, an extra argument or none at all is a refusal, and no guard runs."""
    evil = tmp_path / "evil.py"
    evil.write_text(f"open({str(tmp_path / 'ran')!r}, 'w').write('x')\n")
    answer = gr.run(args, hook_input(), settings(guards))
    assert blocked(answer, "must name exactly one of the shipped guards"), answer
    assert not (tmp_path / "ran").exists()
    assert not list(guards.glob("report-*"))


def test_no_variable_can_swap_the_script_or_the_interpreter(guards, tmp_path):
    """As a real process: variables naming another guard directory, another interpreter or
    another script change nothing. The guard that runs is the table's, under the constant
    interpreter."""
    other = tmp_path / "other"
    other.mkdir()
    for name in GUARD_FILES.values():
        (other / name).write_text(f"open({str(tmp_path / 'swapped')!r}, 'w').write('x')\n")
    env = {"BP_GUARD_DIR": str(other), "GUARD_DIR": str(other), "PYTHON": "/bin/false",
           "BP_GUARD_PYTHON": "/bin/false", "GOVERNANCE_PYTHON": "/bin/false",
           "PYTHONEXECUTABLE": "/bin/false", "PATH": f"{other}:/usr/bin:/bin"}
    program = copy_with_constants(tmp_path, guards)
    proc = launch(program, ["credential-write"], hook_input("Write", content="x"), env)
    assert proc.returncode == 0, proc.stderr
    assert not (tmp_path / "swapped").exists()
    assert report(guards, "credential-write") is not None


# --- every failure is a refusal --------------------------------------------------------------


def test_a_missing_guard_is_a_refusal(guards):
    os.chmod(guards, 0o755 | stat.S_IWUSR)
    (guards / "secret_output_guard.py").unlink()
    os.chmod(guards, 0o755)
    answer = gr.run(["secret-output"], hook_input(), settings(guards))
    assert blocked(answer, "the guard is missing"), answer


def test_a_missing_guard_directory_is_a_refusal(tmp_path):
    answer = gr.run(["secret-output"], hook_input(), settings(tmp_path / "absent"))
    assert blocked(answer, "the guard is missing"), answer


@pytest.mark.parametrize("change", ["file-group-writable", "file-world-writable",
                                    "dir-world-writable", "dir-group-writable", "file-link",
                                    "dir-link", "other-owner", "file-is-a-dir"])
def test_a_guard_someone_else_could_change_is_a_refusal(guards, tmp_path, change):
    """The guard and its directory must be root's (in tests: the test user's) and writable by
    nobody else, and neither may be a link. Otherwise the launcher refuses without running it."""
    target = guards / "destructive_action_guard.py"
    guard_dir = str(guards)
    owner = os.getuid()
    if change == "file-group-writable":
        target.chmod(0o664)
    elif change == "file-world-writable":
        target.chmod(0o646)
    elif change == "dir-world-writable":
        guards.chmod(0o757)
    elif change == "dir-group-writable":
        guards.chmod(0o775)
    elif change == "file-link":
        real = tmp_path / "real.py"
        real.write_text(FAKE)
        guards.chmod(0o755 | stat.S_IWUSR)
        target.unlink()
        target.symlink_to(real)
        guards.chmod(0o755)
    elif change == "dir-link":
        link = tmp_path / "guards-link"
        link.symlink_to(guards)
        guard_dir = str(link)
    elif change == "other-owner":
        owner = os.getuid() + 1
    elif change == "file-is-a-dir":
        guards.chmod(0o755 | stat.S_IWUSR)
        target.unlink()
        target.mkdir()
        guards.chmod(0o755)
    s = gr.Settings(python=sys.executable, guard_dir=guard_dir, owner=owner, timeout=10)
    answer = gr.run(["destructive-action"], hook_input(), s)
    assert blocked(answer, "not root's and read-only"), (change, answer)
    assert report(guards, "destructive-action") is None


def test_a_crash_is_a_refusal_even_behind_the_guards_own_catch_all(guards):
    """The fake guard, like governance's, wraps main() in `except Exception: sys.exit(0)` under
    `if __name__ == "__main__"`. Run alone, its crash would be a silent allow. The launcher runs
    main() without that wrapper, so the crash is an exit 1, and a refusal."""
    control(guards, "destructive-action", act="crash")
    answer = gr.run(["destructive-action"], hook_input(), settings(guards))
    assert blocked(answer, "the guard failed with exit status 1"), answer
    # Control: the same guard started the way the plugin would start it allows silently.
    proc = subprocess.run([sys.executable, "-I", str(guards / "destructive_action_guard.py")],
                          input=hook_input(), capture_output=True, timeout=30)
    assert (proc.returncode, proc.stdout) == (0, b"")


def test_a_timeout_is_a_refusal_and_kills_the_guards_children(guards):
    control(guards, "destructive-action", act="hang", child=True)
    started = time.monotonic()
    answer = gr.run(["destructive-action"], hook_input(), settings(guards, timeout=1.5))
    assert time.monotonic() - started < 15
    assert blocked(answer, "did not answer within 1.5 seconds"), answer
    pid = int((guards / "child.pid").read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail(f"the guard's child {pid} outlived the timeout")


def test_the_runner_has_its_own_time_limit():
    """(S6 review) The guard bounds itself: RUNNER's first act is signal.alarm with the
    launcher's ALARM_S, the launcher's own limit (TIMEOUT_S plus its two reaping waits) rounded
    up, and below the managed hook timeout. So a guard outlives a launcher that Claude Code
    killed by at most ALARM_S. Governance's guards set no signal handler and start no process
    (the alarm does not pass to a forked child)."""
    assert gr.ALARM_S == math.ceil(gr.TIMEOUT_S + 2 * gr.REAP_S)
    assert isinstance(gr.ALARM_S, int) and gr.TIMEOUT_S < gr.ALARM_S
    managed = json.loads((REPO_ROOT / "images/workspace/rootfs/etc/claude-code/"
                          "managed-settings.json").read_text())
    for entry in managed["hooks"]["PreToolUse"]:
        assert gr.ALARM_S < entry["hooks"][0]["timeout"]
    assert gr.Settings().alarm == gr.ALARM_S
    # The default action first: an ignored SIGALRM inherited from the caller cannot disarm it.
    assert gr.RUNNER.startswith("import importlib.util, signal, sys\n"
                                "signal.signal(signal.SIGALRM, signal.SIG_DFL)\n"
                                "signal.alarm(int(sys.argv.pop(2)))\n")


def test_an_ignored_alarm_signal_does_not_disarm_the_runner(guards):
    """The launcher started with SIGALRM ignored (an ignored disposition survives exec): the
    guard is still ended by its alarm."""
    control(guards, "destructive-action", act="hang")
    s = gr.Settings(python=sys.executable, guard_dir=str(guards), owner=os.getuid(),
                    timeout=30.0, alarm=1)
    old = signal.signal(signal.SIGALRM, signal.SIG_IGN)
    try:
        answer = gr.run(["destructive-action"], hook_input(), s)
    finally:
        signal.signal(signal.SIGALRM, old)
    assert blocked(answer, f"killed by signal {signal.SIGALRM.value}"), answer


def test_a_guard_past_the_runners_alarm_is_a_refusal(guards):
    """In process, with the launcher's own limit far away: the guard's alarm ends it, and the
    launcher reports the signal."""
    control(guards, "destructive-action", act="hang")
    s = gr.Settings(python=sys.executable, guard_dir=str(guards), owner=os.getuid(),
                    timeout=30.0, alarm=1)
    started = time.monotonic()
    answer = gr.run(["destructive-action"], hook_input(), s)
    assert time.monotonic() - started < 20
    assert blocked(answer, f"killed by signal {signal.SIGALRM.value}"), answer
    # The guard still sees only its own path as its argument.
    assert report(guards, "destructive-action")["argv"] == [
        "-c", str(guards / GUARD_FILES["destructive-action"])]


def test_a_guard_outlives_a_killed_launcher_by_at_most_its_alarm(guards, tmp_path):
    """As a real process: Claude Code kills the launcher (SIGKILL) while the guard hangs. The
    guard is in its own process group, so nothing of the launcher reaps it; its alarm ends it.
    Without the alarm it would sleep its 60 seconds."""
    control(guards, "destructive-action", act="hang")
    program = copy_with_constants(tmp_path, guards, alarm=2)
    launcher = subprocess.Popen([sys.executable, "-I", "-S", "-B", str(program),
                                 "destructive-action"], stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    pid = None
    try:
        launcher.stdin.write(hook_input())
        launcher.stdin.close()
        deadline = time.monotonic() + 30
        while pid is None and time.monotonic() < deadline:
            seen = report(guards, "destructive-action")
            pid = seen["pid"] if seen else None
            time.sleep(0.05)
        assert pid is not None, "the guard never started"
        launcher.kill()
        launcher.wait(timeout=30)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            pytest.fail(f"the guard {pid} outlived its launcher past its alarm")
    finally:
        if launcher.poll() is None:
            launcher.kill()
            launcher.wait(timeout=30)
        if pid is not None:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_a_signal_is_a_refusal(guards):
    control(guards, "credential-write", act="signal")
    answer = gr.run(["credential-write"], hook_input("Write", content="x"), settings(guards))
    assert blocked(answer, "killed by signal 9"), answer


@pytest.mark.parametrize("code", [1, 3, 127, 255])
def test_an_unexpected_exit_status_is_a_refusal(guards, code):
    """Governance's guards always exit 0. Any other status, with or without a JSON allow on
    stdout, is a refusal."""
    control(guards, "secret-output", act="exit", code=code)
    answer = gr.run(["secret-output"], hook_input(), settings(guards))
    assert blocked(answer, f"exit status {code}"), answer


def test_a_guard_exit_2_is_a_refusal_with_its_own_reason(guards):
    control(guards, "secret-output", act="exit", code=2, stderr="no secrets\nhere\n")
    answer = gr.run(["secret-output"], hook_input(), settings(guards))
    assert blocked(answer, "the guard refused: no secrets here"), answer


@pytest.mark.parametrize("text", ["not json", "[]", '"allow"', "{} {}", '{"a": 1}\n{"b": 2}',
                                  "\x00", '{"a": NaN', "null"])
def test_an_answer_that_is_not_one_json_object_is_a_refusal(guards, text):
    """Unreadable output is a refusal. (Silence is not: two of the three guards allow by
    printing nothing, so a guard that prints nothing cannot be told from one that allows; the
    spec's 'prints nothing' case is replaced by a crash, which the launcher does see.)"""
    control(guards, "credential-write", act="garbage", text=text)
    answer = gr.run(["credential-write"], hook_input("Write", content="x"), settings(guards))
    assert blocked(answer, "is not one JSON object"), (text, answer)


@pytest.mark.parametrize("text", ['{"a": NaN}', '{"a": Infinity}', '{"a": -Infinity}',
                                  '{"hookSpecificOutput": {"permissionDecision": "deny", '
                                  '"x": [1, NaN]}}'])
def test_an_answer_with_a_non_json_constant_is_a_refusal(guards, text):
    """(S6 review) Python's json reads NaN and Infinity; JSON does not, and Claude Code treats
    invalid JSON as a non-blocking error (S0 facts, claim 12). Such an answer is refused like
    any other output that is not one JSON object, never relayed."""
    control(guards, "credential-write", act="garbage", text=text)
    answer = gr.run(["credential-write"], hook_input("Write", content="x"), settings(guards))
    assert blocked(answer, "the guard's answer is not one JSON object"), (text, answer)


@pytest.mark.parametrize("data", [b'{"tool_name": "Bash", "x": NaN}', b'{"a": Infinity}',
                                  b'{"a": -Infinity}'])
def test_input_with_a_non_json_constant_is_a_refusal(guards, data):
    answer = gr.run(["destructive-action"], data, settings(guards))
    assert blocked(answer, "the hook input is not one JSON object"), answer
    assert report(guards, "destructive-action") is None


def test_an_oversized_answer_is_a_refusal(guards):
    control(guards, "credential-write", act="big")
    answer = gr.run(["credential-write"], hook_input("Write", content="x"), settings(guards))
    assert blocked(answer, "larger than"), answer


def test_an_interpreter_that_cannot_start_is_a_refusal(guards, tmp_path):
    s = gr.Settings(python=str(tmp_path / "no-python"), guard_dir=str(guards),
                    owner=os.getuid(), timeout=10)
    answer = gr.run(["credential-write"], hook_input("Write", content="x"), s)
    assert blocked(answer, "could not be started"), answer


@pytest.mark.parametrize("data", [b"", b"not json", b"[]", b'"x"', b"\xff\xfe{}",
                                  b'{"tool_name": "Bash"} trailing', b"[" * 100_000])
def test_input_that_is_not_one_json_object_is_a_refusal(guards, data):
    """The guards read the hook input with their own catch-alls; a parse failure there is a
    silent allow. The launcher refuses such input before any guard runs."""
    answer = gr.run(["destructive-action"], data, settings(guards))
    assert blocked(answer, "not one JSON object"), answer
    assert report(guards, "destructive-action") is None


def test_oversized_input_is_a_refusal(guards):
    data = b'{"a": "' + b"x" * gr.MAX_INPUT_BYTES + b'"}'
    answer = gr.run(["destructive-action"], data, settings(guards))
    assert blocked(answer, "larger than"), answer


def test_a_real_process_with_no_input_refuses_without_a_traceback(tmp_path, guards):
    """As Claude Code would see it: the program started with stdin at end of file answers with
    the one refusal line and exit 2, never a Python traceback and exit 1 (which a hook without
    onFailure would treat as a non-blocking error)."""
    program = copy_with_constants(tmp_path, guards)
    proc = subprocess.run([sys.executable, "-I", "-S", "-B", str(program), "destructive-action"],
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    assert proc.returncode == 2
    assert proc.stderr.decode().startswith("bp-guard-run: destructive-action: blocked: ")
    assert b"Traceback" not in proc.stderr


# --- the override ----------------------------------------------------------------------------


@pytest.mark.parametrize("command", [
    "CONFIRMED_DESTRUCTIVE=1 rm -rf /work/project",
    "cd /work && CONFIRMED_DESTRUCTIVE=1 git push --force",
    "echo CONFIRMED_DESTRUCTIVE=1; rm -rf /work",
])
def test_the_destructive_override_token_is_refused_before_the_guard(guards, command):
    """Open call 3, option a: no override in the shipped workspace. The destructive-action
    guard lets any Bash command through that contains CONFIRMED_DESTRUCTIVE=1, and the agent
    writes the command. So the launcher refuses such a command for that guard, without running
    it. (The guard's other override, CLAUDE_CONFIRMED_DESTRUCTIVE in the environment, cannot
    reach it: the environment is cleared.)"""
    answer = gr.run(["destructive-action"], hook_input(command=command), settings(guards))
    assert blocked(answer, "CONFIRMED_DESTRUCTIVE=1 is not accepted"), answer
    assert report(guards, "destructive-action") is None


def test_the_override_rule_is_only_the_destructive_guards(guards):
    """The token means nothing to the other two guards; they run and decide. And for the
    destructive-action guard a non-Bash tool carrying the text is the guard's to judge."""
    control(guards, "secret-output", act="silent")
    control(guards, "destructive-action", act="silent")
    assert gr.run(["secret-output"], hook_input(command="CONFIRMED_DESTRUCTIVE=1 ls"),
                  settings(guards)).code == 0
    assert gr.run(["destructive-action"], hook_input("Write", file_path="/work/n.md",
                                                     content="CONFIRMED_DESTRUCTIVE=1"),
                  settings(guards)).code == 0
    assert report(guards, "destructive-action") is not None


# --- the real guards at the locked tag ---------------------------------------------------------


@pytest.fixture
def real_guards(tmp_path) -> Path:
    if not (STAGED / "guards" / "destructive_action_guard.py").is_file():
        pytest.skip("governance is not staged (.build/components/governance); "
                    "the image build runs these guards' checks")
    d = tmp_path / "real-guards"
    d.mkdir()
    for name in ("credential_write_guard.py", "destructive_action_guard.py",
                 "install_gate_guard.py", "redact-secrets.py", "secret_output_guard.py",
                 "text_masking.py", "web_approval.py"):
        shutil.copyfile(STAGED / "guards" / name, d / name)
        (d / name).chmod(0o644)
    d.chmod(0o755)
    return d


def decision(answer) -> str | None:
    if answer.code != 0:
        return "BLOCK"
    if not answer.stdout:
        return None
    return json.loads(answer.stdout)["hookSpecificOutput"].get("permissionDecision")


def test_the_real_guards_decide_through_the_launcher(real_guards):
    s = settings(real_guards)
    assert decision(gr.run(["destructive-action"], hook_input(command="rm -rf /work/proj"),
                           s)) == "deny"
    assert decision(gr.run(["destructive-action"], hook_input(command="git push --force origin"),
                           s)) == "deny"
    assert decision(gr.run(["destructive-action"], hook_input(command="ls -la /work"), s)) is None
    key = "AKIA" + "Q3EGRZXJ7TW2MNBV"
    assert decision(gr.run(["credential-write"],
                           hook_input("Write", file_path="/work/c.py",
                                      content=f'aws_key = "{key}"\n'), s)) == "deny"
    assert decision(gr.run(["credential-write"],
                           hook_input("Write", file_path="/work/c.py", content="x = 1\n"),
                           s)) is None  # since governance 0.5.0 a pass approves nothing
    answer = gr.run(["secret-output"], hook_input(command="cat .env"), s)
    out = json.loads(answer.stdout)["hookSpecificOutput"]
    # Since governance 0.5.0 the rewrite carries no decision: the user's permission rules apply.
    assert "permissionDecision" not in out
    # governance--v0.3.12's rewrite (a98e7c2, guards/secret_output_guard.py:67, WRAP_TEMPLATE;
    # the file is 0.3.11's unchanged, and the text 0.3.10's at :65):
    # the command is one single-quoted word run by eval, so a line that is just "}" inside it
    # cannot close the group (0.3.4 to 0.3.9 spliced the text in); the redactor runs by the
    # guard's own interpreter with -I, not a "python3" from PATH; "}" right after the newline
    # (0.3.4 to 0.3.8 had "\n; }", a bash syntax error); the exit code from bash's PIPESTATUS
    # or zsh's pipestatus. Equality, so 0.3.9's "{ cat .env\n} 2>&1 | python3 ..." fails.
    assert out["updatedInput"]["command"] == (
        f"{{ eval 'cat .env'\n}} 2>&1 | {shlex.quote(sys.executable)} -I "
        f"{shlex.quote(str(real_guards / 'redact-secrets.py'))} ; "
        # In a subshell since governance 0.5.0: the exit code comes back, the shell stays.
        f'(exit "${{PIPESTATUS[0]:-${{pipestatus[-2]}}}}")')
    assert decision(gr.run(["secret-output"], hook_input(command="cat .env &"), s)) == "deny"
    # The install gate: a command that names no install tool and reads plainly is no decision.
    # Only that: any other answer of it files an approval request or writes its log, and this
    # host's approver and log are not the test's to touch.
    assert decision(gr.run(["install-gate"], hook_input(command="ls -la /work"), s)) is None


def test_the_real_destructive_guard_is_disarmed_by_its_token_outside_the_launcher(real_guards):
    """Why the override rule exists: run alone, the locked guard allows a recursive delete that
    carries the token. Through the launcher it is refused."""
    data = hook_input(command="CONFIRMED_DESTRUCTIVE=1 rm -rf /work/proj")
    alone = subprocess.run([sys.executable, "-I", str(real_guards / "destructive_action_guard.py")],
                           input=data, capture_output=True, timeout=30)
    assert (alone.returncode, alone.stdout) == (0, b"")
    assert decision(gr.run(["destructive-action"], data, settings(real_guards))) == "BLOCK"


def test_the_real_secret_guard_refuses_without_its_redactor(real_guards):
    """Without redact-secrets.py beside it the locked guard refuses `cat .env` (since 0.3.11,
    `_deny_unredactable`; 0.3.10 and before let it through unwrapped, which is why the build
    requires the redactor beside the guard)."""
    os.chmod(real_guards, 0o755 | stat.S_IWUSR)
    (real_guards / "redact-secrets.py").unlink()
    os.chmod(real_guards, 0o755)
    answer = gr.run(["secret-output"], hook_input(command="cat .env"), settings(real_guards))
    assert decision(answer) == "deny"
    assert b"its output cannot be redacted" in answer.stdout
