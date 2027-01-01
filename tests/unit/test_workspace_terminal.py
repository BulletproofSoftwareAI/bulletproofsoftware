"""The browser terminal (Task 4.4, M4 slice S9), offline: the workspace service's run script,
data/check and data/probe against fakes, and the home app's Terminal page and script.

- run (sh): a copy with its constants pointed at fakes (a fake check, seed, plugins and ttyd
  that record their argv and environment) shows the order, the exact ttyd argv and
  environment, what stops the terminal (a wrong uid, a wrong Claude Code: the script holds
  and records the reason) and what does not (no Claude Code, a seed or plugins failure).
- data/check (Python): loaded as a module and run with Settings pointing at a temporary
  install, a fake lock read by the installer's own reader, and a fake ttyd on loopback.
- data/probe: the gateway's own reader accepts it, and its marker is ttyd's measured answer.
- /terminal: the home app's own page, script and ghostty-web, under its own policy.
tests/container/test_terminal.py runs the same against the built image (not run in S9).
"""

from __future__ import annotations

import hashlib
import http.server
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
WS = REPO_ROOT / "images" / "workspace" / "rootfs" / "opt" / "bp"
SERVICE = WS / "services" / "workspace"
RUN = SERVICE / "run"
LOGIN_SHELL = WS / "libexec" / "bp-login-shell"
CHECK = SERVICE / "data" / "check"
PROBE = SERVICE / "data" / "probe"
INSTALLER = WS / "libexec" / "bp-claude-install"
GATEWAY = REPO_ROOT / "images" / "python-services" / "rootfs" / "opt" / "bp" / "libexec" / "stack-gateway"
HOME = REPO_ROOT / "home" / "bphome"
TERMINAL_JS = HOME / "static" / "terminal.js"
TERMINAL_HTML = HOME / "templates" / "terminal.html"

TTYD_ARGV = ["-i", "127.0.0.1", "-p", "7681", "-b", "/terminal", "-W", "-O", "-m", "2", "-w"]
# bp-login-shell, which resets SIGPIPE and joins or starts the one lasting session (ruling 46).
TTYD_COMMAND = ["/opt/bp/libexec/bp-login-shell"]
TTYD_ENV = {"HOME": "/home/bp", "CLAUDE_CONFIG_DIR": "/data/claude",
            "PATH": "/usr/local/bin:/usr/bin:/bin", "TERM": "xterm-256color", "LANG": "C.UTF-8",
            "SHELL": "/bin/bash"}
STEP_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
# The constants of the run script, each on a line of its own; a test copy replaces them.
RUN_CONSTANTS = ("BP_UID", "BP_GID", "STATE", "CHECK", "SEED", "PLUGINS", "MCP", "BPC",
                 "USAGE", "RECORD", "TTYD", "WORK")


def load(path: Path, name: str):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    sys.modules[name] = module
    loader.exec_module(module)
    return module


# --- the run script -----------------------------------------------------------------------


def recorder(path: Path, name: str, out: Path, code: int = 0, stdout: str = "",
             stderr: str = "") -> Path:
    """A fake program: writes its argv, environment and working directory as JSON to OUT/NAME,
    prints STDOUT and STDERR, and exits CODE."""
    path.write_text(
        f"#!{sys.executable} -I\n"
        "import json, os, sys\n"
        f"open({str(out / name)!r}, 'w').write(json.dumps({{'argv': sys.argv[1:], "
        "'env': dict(os.environ), 'cwd': os.getcwd()}))\n"
        f"sys.stdout.write({stdout!r}); sys.stderr.write({stderr!r})\n"
        f"sys.exit({code})\n")
    path.chmod(0o755)
    return path


@pytest.fixture
def staged(tmp_path):
    """A copy of run with every constant pointed into TMP_PATH, and fakes that succeed."""
    out = tmp_path / "out"
    out.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    fakes = tmp_path / "fakes"
    fakes.mkdir()

    def make(uid: int | None = None, gid: int | None = None, check=(0, "workspace: ok\n"),
             seed=(0, "", ""), plugins=(0, "", ""), mcp=(0, "", ""),
             bpc=(0, "", "")) -> tuple[Path, Path, Path]:
        recorder(fakes / "check", "check", out, check[0], check[1])
        recorder(fakes / "seed", "seed", out, *seed)
        recorder(fakes / "plugins", "plugins", out, *plugins)
        recorder(fakes / "mcp", "mcp", out, *mcp)
        recorder(fakes / "bpc", "bpc", out, *bpc)
        recorder(fakes / "usage", "usage", out)
        recorder(fakes / "record", "record", out)
        recorder(fakes / "ttyd", "ttyd", out)
        values = {"BP_UID": str(os.getuid() if uid is None else uid),
                  "BP_GID": str(os.getgid() if gid is None else gid),
                  "STATE": str(tmp_path / "state"), "CHECK": str(fakes / "check"),
                  "SEED": str(fakes / "seed"), "PLUGINS": str(fakes / "plugins"),
                  "MCP": str(fakes / "mcp"), "BPC": str(fakes / "bpc"),
                  "USAGE": str(fakes / "usage"), "RECORD": str(fakes / "record"),
                  "TTYD": str(fakes / "ttyd"), "WORK": str(work)}
        text = RUN.read_text()
        for key in RUN_CONSTANTS:
            line = re.search(rf"^{key}=(\S+)$", text, re.M)
            assert line and text.count(line.group(0) + "\n") == 1, key
            text = text.replace(line.group(0) + "\n", f"{key}={values[key]}\n", 1)
        script = tmp_path / "run"
        script.write_text(text)
        script.chmod(0o755)
        return script, out, tmp_path / "state"

    return make


def run_to_end(script: Path, timeout: float = 30) -> subprocess.CompletedProcess:
    return subprocess.run([str(script)], capture_output=True, text=True, timeout=timeout,
                          stdin=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin",
                                                         "BP_SERVICE": "workspace",
                                                         "HOME": "/nonexistent"})


def run_until_held(script: Path, state: Path, timeout: float = 20) -> str:
    """Start SCRIPT, which must hold (not exit) and write STATE/stopped; returns that text."""
    proc = subprocess.Popen([str(script)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, start_new_session=True,
                            env={"PATH": "/usr/bin:/bin"})
    try:
        deadline = time.monotonic() + timeout
        while not (state / "stopped").exists():
            assert proc.poll() is None, (proc.returncode, proc.communicate())
            assert time.monotonic() < deadline, "the script did not record a stop"
            time.sleep(0.05)
        time.sleep(0.3)
        assert proc.poll() is None, "the script exited instead of holding"
        return (state / "stopped").read_text()
    finally:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)


# macOS itself adds this variable to every process it starts (CoreFoundation's text
# encoding); Linux adds none. It is not the script's, so the recorder leaves it out.
HOST_ADDED = {"__CF_USER_TEXT_ENCODING"}


def recorded(out: Path, name: str) -> dict | None:
    path = out / name
    if not path.exists():
        return None
    doc = json.loads(path.read_text())
    doc["env"] = {k: v for k, v in doc["env"].items() if k not in HOST_ADDED}
    return doc


def test_run_checks_seeds_installs_then_execs_ttyd_with_a_constant_argv_and_environment(staged):
    script, out, state = staged()
    proc = run_to_end(script)
    assert proc.returncode == 0, proc.stderr
    names = ("check", "seed", "plugins", "mcp", "bpc", "ttyd")
    check, seed, plugins, mcp, bpc, ttyd = (recorded(out, n) for n in names)
    assert check["argv"] == ["--start"]
    work = str(Path(script).parent / "work")
    assert ttyd["argv"] == [*TTYD_ARGV, work, *TTYD_COMMAND]
    assert ttyd["env"] == TTYD_ENV, "ttyd's environment is not exactly the run script's constants"
    assert os.path.realpath(ttyd["cwd"]) == os.path.realpath(work)
    for step in (seed, plugins, mcp, bpc):
        assert step["argv"] == [] and step["env"] == STEP_ENV
    assert (state / "phase").read_text() == "ready\n"
    assert (state / "seed").read_text() == "ok\n" and (state / "plugins").read_text() == "ok\n"
    assert (state / "mcp").read_text() == "ok\n" and (state / "bpc").read_text() == "ok\n"
    assert stat.S_IMODE(state.stat().st_mode) == 0o700 and not (state / "stopped").exists()
    # The order: the check, the seed, the plugins, memory's MCP server (F3), bpc's link,
    # ttyd.
    times = [(out / n).stat().st_mtime_ns for n in names]
    assert times == sorted(times)


@pytest.mark.parametrize("name", ["usage", "record"])
def test_run_starts_the_reporters_beside_the_terminal(staged, name):
    """bp-usage-report (v1.0.8) and bp-agent-record run in the background with the steps'
    constant environment; ttyd starts while they still run."""
    script, out, state = staged()
    fake, end = Path(script).parent / "fakes" / name, out / f"{name}-end"
    fake.write_text(fake.read_text().replace("import json, os, sys\n",
                                             "import json, os, sys, time\n", 1)
                    .replace("sys.exit(0)", "time.sleep(1.5)\n"
                             f"open({str(end)!r}, 'w').close()\nsys.exit(0)"))
    proc = subprocess.Popen([str(script)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin"})
    assert proc.wait(timeout=30) == 0
    assert recorded(out, "ttyd") is not None and not end.exists()
    deadline = time.monotonic() + 10
    while not end.exists():
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert recorded(out, name)["argv"] == [] and recorded(out, name)["env"] == STEP_ENV


def test_run_makes_its_state_fresh_at_every_start(staged):
    script, out, state = staged()
    state.mkdir(mode=0o755)
    (state / "stopped").write_text("an old stop\n")
    (state / "claude").write_text("{}")
    assert run_to_end(script).returncode == 0
    assert sorted(p.name for p in state.iterdir() if not p.name.endswith((".out", ".err"))) == [
        "bpc", "mcp", "phase", "plugins", "seed"]
    assert stat.S_IMODE(state.stat().st_mode) == 0o700


def test_without_claude_code_the_terminal_still_starts_and_the_plugins_wait(staged):
    """A test stack scales claude-install to 0: the start check exits 2 (absent), the seed
    still runs, the plugins are skipped (they need Claude Code), and ttyd starts."""
    script, out, state = staged(check=(2, "workspace: Claude Code is not installed (x)\n"))
    assert run_to_end(script).returncode == 0
    assert recorded(out, "seed") is not None and recorded(out, "plugins") is None
    assert recorded(out, "mcp") is None and recorded(out, "ttyd") is not None
    assert recorded(out, "bpc") is not None, "bpc needs no Claude Code"
    assert (state / "plugins").read_text() == "skipped: Claude Code is not installed\n"
    assert (state / "mcp").read_text() == "skipped: Claude Code is not installed\n"


@pytest.mark.parametrize("code", [1, 3, 127])
def test_a_wrong_claude_code_stops_the_terminal_and_holds_with_the_reason(staged, code):
    script, out, state = staged(check=(code, "workspace: /opt/claude-code/current points at "
                                             "versions/9.9.9, not versions/2.1.317\n"))
    stopped = run_until_held(script, state)
    assert stopped == ("/opt/claude-code/current points at versions/9.9.9, not "
                       "versions/2.1.317\n")
    assert recorded(out, "seed") is None and recorded(out, "ttyd") is None


@pytest.mark.parametrize("uid_off, gid_off", [(1, 0), (0, 1)])
def test_any_user_but_bp_is_refused_before_anything_runs(staged, tmp_path, uid_off, gid_off):
    script, out, state = staged(uid=os.getuid() + uid_off, gid=os.getgid() + gid_off)
    state.mkdir()  # so the held script can record why
    stopped = run_until_held(script, state)
    assert stopped.startswith(f"runs as uid {os.getuid()} gid {os.getgid()}, not bp")
    assert not [n for n in ("check", "seed", "plugins", "ttyd") if recorded(out, n)]


def test_a_seed_failure_is_recorded_with_its_line_and_the_terminal_starts(staged):
    script, out, state = staged(seed=(1, "", "\nbp-claude-seed: /data/claude/settings.json "
                                             "is a symbolic link: refused\nmore\n"))
    proc = run_to_end(script)
    assert proc.returncode == 0
    assert (state / "seed").read_text() == ("failed: bp-claude-seed: /data/claude/settings.json "
                                            "is a symbolic link: refused\n")
    assert "is a symbolic link" in proc.stderr, "the program's own lines reach the log"
    assert recorded(out, "plugins") is not None and recorded(out, "ttyd") is not None


def test_a_silent_plugins_failure_names_its_exit_code(staged):
    script, out, state = staged(plugins=(1, "bp-claude-plugins: stage 2\n", ""))
    assert run_to_end(script).returncode == 0
    assert (state / "plugins").read_text() == "failed: exited with code 1\n"
    assert recorded(out, "ttyd") is not None


def test_run_reads_no_variable_and_never_passes_an_option_that_moves_ttyd():
    """The script uses only its own constants and locals: no variable of the environment the
    gateway passes on can choose what runs, where or how. ttyd's options are the measured
    design's; -I (another page), -a (client arguments), -c (credentials in argv), -t, -H, -u,
    -g, -S and -B never appear (docs/base-images.md, "What can make it serve something else")."""
    text = RUN.read_text()
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    used = set(re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", code))
    assigned = set(re.findall(r"^\s*([A-Za-z_][A-Za-z0-9_]*)=", code, re.M))
    assert used <= assigned | {"1", "2"}, used - assigned
    assert set(RUN_CONSTANTS) <= assigned
    exec_line = re.sub(r"\\\n\s*", " ", code[code.rindex("\nexec "):]).split()
    assert exec_line[:3] == ["exec", "/usr/bin/env", "-i"]
    env = [w for w in exec_line[3:] if "=" in w]
    assert dict(w.split("=", 1) for w in env) == TTYD_ENV
    rest = exec_line[3 + len(env):]
    assert rest == ['"$TTYD"', *TTYD_ARGV, '"$WORK"', '"$LOGIN"']
    assert re.search(r"^LOGIN=/opt/bp/libexec/bp-login-shell$", text, re.M)
    for flag in ("-I", "-a", "-c", "-t", "-H", "-u", "-g", "-S", "-B"):
        assert flag not in rest, flag
    assert re.search(r"^TTYD=/opt/bp/libexec/ttyd$", text, re.M)
    assert re.search(r"^WORK=/work$", text, re.M) and re.search(r"^BP_UID=7400$", text, re.M)
    assert re.search(r"^BP_GID=7400$", text, re.M)
    assert re.search(r"^STATE=/tmp/bp-workspace$", text, re.M)
    assert re.search(r"^CHECK=/opt/bp/services/workspace/data/check$", text, re.M)
    assert re.search(r"^SEED=/opt/bp/libexec/bp-claude-seed$", text, re.M)
    assert re.search(r"^PLUGINS=/opt/bp/libexec/bp-claude-plugins$", text, re.M)
    assert re.search(r"^MCP=/opt/bp/libexec/bp-claude-mcp$", text, re.M)
    assert re.search(r"^BPC=/opt/bp/libexec/bp-bpc-link$", text, re.M)
    assert text.startswith("#!/bin/sh\n") and os.access(RUN, os.X_OK)


# --- bp-login-shell, ttyd's command ------------------------------------------------------------


@pytest.fixture(autouse=True)
def _signals_as_they_were():
    """bp-login-shell's main() sets SIGPIPE, SIGXFSZ, SIGINT and SIGQUIT in this process (review
    w34 r2): put all four back after every test, so Ctrl-C still stops pytest cleanly."""
    sigs = (signal.SIGPIPE, signal.SIGXFSZ, signal.SIGINT, signal.SIGQUIT)
    saved = {sig: signal.getsignal(sig) for sig in sigs}
    yield
    for sig, handler in saved.items():
        signal.signal(sig, handler)
# ttyd ignores SIGPIPE (libwebsockets) and resets nothing before it execs its command, so the
# shell and everything run from it would inherit SIGPIPE ignored (the W2 trial's long check).
# tests/container/test_terminal.py measures it in the real terminal; these pin the program.


SESSION = "/opt/bp/libexec/bp-terminal-session"


def seed_runs(shell, monkeypatch, result=None):
    """Record each subprocess.run of SHELL (the --judge-only seed); RESULT is what it returns
    or, an exception, raises (default: exit 0, nothing on stderr)."""
    runs = []

    def fake_run(argv, **kw):
        runs.append((list(argv), kw))
        if isinstance(result, BaseException):
            raise result
        return result or subprocess.CompletedProcess(argv, 0, None, b"")

    monkeypatch.setattr(shell.subprocess, "run", fake_run)
    monkeypatch.setattr(shell.os, "isatty", lambda fd: False)   # whatever pytest runs under
    return runs


def test_login_shell_resets_sigpipe_and_joins_or_starts_the_one_session(monkeypatch):
    shell = load(LOGIN_SHELL, "bp_login_shell")
    seed_runs(shell, monkeypatch)
    monkeypatch.setattr(shell.os, "isatty", lambda fd: True)
    calls = []
    monkeypatch.setattr(shell.os, "execv", lambda path, argv: calls.append((path, list(argv))))
    monkeypatch.setattr(shell.sys, "argv", [str(LOGIN_SHELL)])
    saved = {sig: signal.getsignal(sig) for sig in (signal.SIGPIPE, signal.SIGXFSZ)}
    try:
        for sig in saved:
            signal.signal(sig, signal.SIG_IGN)
        shell.main()
        after = {sig: signal.getsignal(sig) for sig in saved}
    finally:
        for sig, handler in saved.items():
            signal.signal(sig, handler)
    assert after == {signal.SIGPIPE: signal.SIG_DFL, signal.SIGXFSZ: signal.SIG_DFL}
    assert calls[0] == (SESSION, [SESSION])


def test_without_a_terminal_on_stdin_the_login_bash_itself_runs(monkeypatch):
    """docker compose exec -T and scripts: no page to lose, so no lasting session."""
    shell = load(LOGIN_SHELL, "bp_login_shell")
    calls = []
    seed_runs(shell, monkeypatch)
    monkeypatch.setattr(shell.os, "isatty", lambda fd: False)
    monkeypatch.setattr(shell.os, "execv", lambda path, argv: calls.append((path, list(argv))))
    monkeypatch.setattr(shell.sys, "argv", [str(LOGIN_SHELL)])
    shell.main()
    assert calls == [("/bin/bash", ["/bin/bash", "-l"])]


def test_a_session_program_that_cannot_run_gives_a_plain_login_bash_and_a_line(monkeypatch, capsys):
    shell = load(LOGIN_SHELL, "bp_login_shell")
    seed_runs(shell, monkeypatch)
    monkeypatch.setattr(shell.os, "isatty", lambda fd: True)
    calls = []

    def execv(path, argv):
        if path == SESSION:
            raise PermissionError(13, "no")
        calls.append((path, list(argv)))

    monkeypatch.setattr(shell.os, "execv", execv)
    monkeypatch.setattr(shell.sys, "argv", [str(LOGIN_SHELL)])
    shell.main()
    assert calls == [("/bin/bash", ["/bin/bash", "-l"])]
    assert capsys.readouterr().err == (f"bp-login-shell: cannot run {SESSION} (PermissionError); "
                                       "this shell ends with its connection\n")


def test_login_shell_refuses_any_argument_and_is_a_constant_program(monkeypatch, capsys):
    shell = load(LOGIN_SHELL, "bp_login_shell")
    calls = []
    runs = seed_runs(shell, monkeypatch)
    monkeypatch.setattr(shell.os, "execv", lambda path, argv: calls.append(path))
    monkeypatch.setattr(shell.sys, "argv", [str(LOGIN_SHELL), "-c", "id"])
    assert shell.main() == 2 and calls == [] and runs == []
    assert "takes no arguments" in capsys.readouterr().err
    text = LOGIN_SHELL.read_text()
    assert text.startswith("#!/usr/bin/python3 -I\n") and os.access(LOGIN_SHELL, os.X_OK)
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    # F2: the one use of the environment is a write, Code Hardener's key for the shell (cleared,
    # then set from the secret file); no variable is ever read.
    for write in ("    os.environ.pop(CH_KEY_VAR, None)\n",
                  "        os.environ[CH_KEY_VAR] = value.decode(\"ascii\")\n"):
        assert code.count(write) == 1, write
        code = code.replace(write, "")
    code = code.split('"""', 2)[2]   # the module's note may say "environment"
    assert "environ" not in code and "getenv" not in code



# W34 (2026-11-24): each session first applies the judge chosen at setup (bp-claude-seed
# --judge-only), bounded, and the shell starts whatever that run does.


def test_login_shell_applies_the_judge_choice_before_the_shell_with_a_fixed_argv(monkeypatch):
    shell = load(LOGIN_SHELL, "bp_login_shell")
    order = []
    runs = seed_runs(shell, monkeypatch)
    monkeypatch.setattr(shell.os, "execv", lambda path, argv: order.append(("exec", len(runs))))
    monkeypatch.setattr(shell.sys, "argv", [str(LOGIN_SHELL)])
    shell.main()
    assert order == [("exec", 1)]
    argv, kw = runs[0]
    assert argv == ["/opt/bp/libexec/bp-claude-seed", "--judge-only"]
    assert kw["env"] == {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    assert kw["timeout"] == 5 and kw["check"] is False
    assert kw["stdin"] == subprocess.DEVNULL and kw["stdout"] == subprocess.DEVNULL
    assert kw["stderr"] == subprocess.PIPE
    assert (shell.SEED_ARGV, shell.SEED_TIMEOUT_S) == (
        ["/opt/bp/libexec/bp-claude-seed", "--judge-only"], 5)


@pytest.mark.parametrize("result, line", [
    (subprocess.CompletedProcess([], 1, None,
                                 b"\nbp-claude-seed: refused: /data/setup/judge/model.json is "
                                 b"not a bp-judge/1 object; validation-gate's judge uses claude "
                                 b"-p\nsecond line\n"),
     "bp-login-shell: bp-claude-seed: refused: /data/setup/judge/model.json is not a bp-judge/1 "
     "object; validation-gate's judge uses claude -p\n"),
    (subprocess.CompletedProcess([], 2, None, b""),
     "bp-login-shell: /opt/bp/libexec/bp-claude-seed exited with code 2\n"),
    (subprocess.TimeoutExpired(["x"], 5),
     "bp-login-shell: the judge chosen at setup may not have been applied: the run took over 5 "
     "s; the next session tries again\n"),
    (FileNotFoundError(2, "No such file or directory"),
     "bp-login-shell: cannot run /opt/bp/libexec/bp-claude-seed (FileNotFoundError); this "
     "session keeps the judge's config as it was\n"),
    (RuntimeError("anything"),
     "bp-login-shell: cannot run /opt/bp/libexec/bp-claude-seed (RuntimeError); this session "
     "keeps the judge's config as it was\n"),
])
def test_whatever_the_judge_run_does_the_shell_starts_after_one_line(monkeypatch, capsys,
                                                                       result, line):
    shell = load(LOGIN_SHELL, "bp_login_shell")
    calls = []
    seed_runs(shell, monkeypatch, result)
    monkeypatch.setattr(shell.os, "execv", lambda path, argv: calls.append((path, list(argv))))
    monkeypatch.setattr(shell.sys, "argv", [str(LOGIN_SHELL)])
    shell.main()
    assert calls == [("/bin/bash", ["/bin/bash", "-l"])]
    assert capsys.readouterr().err == line



def test_ctrl_c_and_ctrl_backslash_cannot_end_the_session_before_its_shell(monkeypatch, capsys):
    """Review w34 r1 (Medium): SIGINT and SIGQUIT are ignored while the judge's run goes on (the
    seed inherits that), and at their defaults again at the exec; even a KeyboardInterrupt
    out of the run still ends in the shell."""
    shell = load(LOGIN_SHELL, "bp_login_shell")
    seen = {}

    def fake_run(argv, **kw):
        seen["during"] = (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGQUIT))
        raise KeyboardInterrupt

    def fake_exec(path, argv):
        seen["exec"] = (path, signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGQUIT))

    monkeypatch.setattr(shell.subprocess, "run", fake_run)
    monkeypatch.setattr(shell.os, "execv", fake_exec)
    monkeypatch.setattr(shell.sys, "argv", [str(LOGIN_SHELL)])
    saved = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGQUIT)}
    try:
        shell.main()
    finally:
        for sig, handler in saved.items():
            signal.signal(sig, handler)
    assert seen["during"] == (signal.SIG_IGN, signal.SIG_IGN)
    assert seen["exec"] == ("/bin/bash", signal.SIG_DFL, signal.SIG_DFL)
    assert "(KeyboardInterrupt)" in capsys.readouterr().err


def test_a_signal_ignored_when_the_session_started_stays_ignored_in_the_shell(monkeypatch):
    """Review w34 r2: as an exec leaves it. If ttyd had SIGQUIT ignored, the shell still has it
    ignored; SIGINT, which Python catches, is at its default."""
    shell = load(LOGIN_SHELL, "bp_login_shell")
    seen = {}
    seed_runs(shell, monkeypatch)
    monkeypatch.setattr(shell.os, "execv", lambda path, argv: seen.update(
        exec=(signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGQUIT))))
    monkeypatch.setattr(shell.sys, "argv", [str(LOGIN_SHELL)])
    signal.signal(signal.SIGINT, signal.default_int_handler)
    signal.signal(signal.SIGQUIT, signal.SIG_IGN)
    shell.main()
    assert seen["exec"] == (signal.SIG_DFL, signal.SIG_IGN)


def test_a_real_sigint_during_the_judge_run_still_starts_the_shell(tmp_path):
    """For real, in a process: the seed stand-in sends SIGINT to its whole process group (what
    Ctrl-C on the pty does) and exits 0; the login shell goes on to exec its shell (here a
    stand-in that prints a marker)."""
    stand_in = tmp_path / "seed"
    stand_in.write_text("#!/bin/sh\nkill -INT 0\nkill -QUIT 0\nexit 0\n")
    stand_in.chmod(0o755)
    drive = tmp_path / "drive.py"
    drive.write_text(
        "import importlib.machinery, importlib.util, sys\n"
        f"loader = importlib.machinery.SourceFileLoader('s', {str(LOGIN_SHELL)!r})\n"
        "m = importlib.util.module_from_spec(importlib.util.spec_from_loader('s', loader))\n"
        "loader.exec_module(m)\n"
        f"m.SEED_ARGV = [{str(stand_in)!r}, '--judge-only']\n"
        "m.SHELL = '/bin/sh'\n"
        "m.ARGV = ['/bin/sh', '-c', 'echo SHELL-STARTED']\n"
        "sys.argv = ['bp-login-shell']\n"
        "m.main()\n")
    # -B: the driver loads bp-login-shell from images/, and a .pyc written beside it would be
    # copied into the workspace image (the 1.0.0 dry run of 2026-11-26 found one).
    proc = subprocess.run([sys.executable, "-I", "-B", str(drive)], capture_output=True,
                          text=True, timeout=30, start_new_session=True)
    assert proc.stdout == "SHELL-STARTED\n", (proc.returncode, proc.stdout, proc.stderr)
    assert proc.returncode == 0 and proc.stderr == "", proc.stderr

def test_a_judge_run_that_succeeds_prints_nothing(monkeypatch, capsys):
    shell = load(LOGIN_SHELL, "bp_login_shell")
    seed_runs(shell, monkeypatch, subprocess.CompletedProcess([], 0, None, b""))
    monkeypatch.setattr(shell.os, "execv", lambda path, argv: None)
    monkeypatch.setattr(shell.sys, "argv", [str(LOGIN_SHELL)])
    shell.main()
    assert capsys.readouterr() == ("", "")


def _ch_shell(monkeypatch, key_file):
    """bp-login-shell with its seed run stubbed, the image's reader on the path, and the Code
    Hardener key file at key_file; returns (module, the environment the shell was given)."""
    shell = load(LOGIN_SHELL, "bp_login_shell")
    seed_runs(shell, monkeypatch, subprocess.CompletedProcess([], 0, None, b""))
    monkeypatch.setattr(shell, "LIB", str(WS / "lib"))
    monkeypatch.setattr(shell, "CH_KEY_FILE", str(key_file))
    seen = {}
    monkeypatch.setattr(shell.os, "execv",
                        lambda path, argv: seen.update(env=dict(shell.os.environ)))
    monkeypatch.setattr(shell.sys, "argv", [str(LOGIN_SHELL)])
    return shell, seen


def test_a_paired_code_hardener_key_reaches_the_shell_and_nothing_is_printed(monkeypatch,
                                                                             capsys, tmp_path):
    """F2: codehardener-pair wrote /secrets/workspace/codehardener-api-key (0440): the login
    shell exports it as CODEHARDENER_API_KEY, where conductor-dev's hardening step reads it."""
    key = tmp_path / "codehardener-api-key"
    key.write_text("ah_0000beef_" + "1" * 48 + "\n")
    key.chmod(0o440)
    shell, seen = _ch_shell(monkeypatch, key)
    shell.main()
    assert seen["env"]["CODEHARDENER_API_KEY"] == "ah_0000beef_" + "1" * 48
    assert capsys.readouterr() == ("", "")
    assert (shell.CH_KEY_VAR, load(LOGIN_SHELL, "bp_login_shell_c").CH_KEY_FILE) == (
        "CODEHARDENER_API_KEY", "/secrets/workspace/codehardener-api-key")


def test_without_code_hardener_the_shell_gets_no_key_and_nothing_is_said(monkeypatch, capsys,
                                                                         tmp_path):
    monkeypatch.setenv("CODEHARDENER_API_KEY", "inherited-from-ttyd")
    shell, seen = _ch_shell(monkeypatch, tmp_path / "absent")
    shell.main()
    assert "CODEHARDENER_API_KEY" not in seen["env"]
    assert capsys.readouterr() == ("", "")


def test_a_key_file_the_reader_refuses_is_one_line_and_the_shell_starts(monkeypatch, capsys,
                                                                        tmp_path):
    key = tmp_path / "codehardener-api-key"
    key.write_text("ah_0000beef_" + "1" * 48 + "\n")
    key.chmod(0o644)   # others may read it: the stack's reader refuses it
    shell, seen = _ch_shell(monkeypatch, key)
    shell.main()
    assert "CODEHARDENER_API_KEY" not in seen["env"]
    err = capsys.readouterr().err
    assert err.startswith("bp-login-shell: Code Hardener's key is not usable (")
    assert err.count("\n") == 1 and "1" * 48 not in err


def test_a_hung_seed_is_killed_at_the_timeout_and_the_shell_still_starts(monkeypatch, tmp_path,
                                                                           capsys):
    """For real: a seed that never ends is killed by subprocess.run's timeout (5 s shipped;
    0.5 s here) and the shell starts."""
    shell = load(LOGIN_SHELL, "bp_login_shell")
    hang = tmp_path / "hang"
    hang.write_text("#!/bin/sh\nexec sleep 60\n")
    hang.chmod(0o755)
    monkeypatch.setattr(shell, "SEED_ARGV", [str(hang), "--judge-only"])
    monkeypatch.setattr(shell, "SEED_TIMEOUT_S", 0.5)
    calls = []
    monkeypatch.setattr(shell.os, "execv", lambda path, argv: calls.append(path))
    monkeypatch.setattr(shell.sys, "argv", [str(LOGIN_SHELL)])
    started = time.monotonic()
    shell.main()
    assert time.monotonic() - started < 3 and calls == ["/bin/bash"]
    assert "the run took over 0.5 s" in capsys.readouterr().err


# --- data/check -----------------------------------------------------------------------------


ISSUED_PORTS: set[int] = set()


def free_port() -> int:
    """A free port, never the same one twice: the system may offer a released port again."""
    import socket
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port not in ISSUED_PORTS:
            ISSUED_PORTS.add(port)
            return port


class FakeTtyd:
    """GET /terminal/token answers ttyd's body; anything else 404."""

    def __init__(self, body: bytes = b'{"token": ""}', status: int = 200):
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                outer.paths.append(self.path)
                ok = self.path == "/terminal/token"
                self.send_response(status if ok else 404)
                self.end_headers()
                self.wfile.write(body if ok else b"no")

        self.paths: list[str] = []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def ck():
    return load(CHECK, "workspace_check")


@pytest.fixture
def install(tmp_path, ck):
    """(settings, binary, ttyd): a Claude Code install at the lock's version, a lock that the
    installer's reader accepts for it, a fake ttyd, and the start's STATE made as run does."""
    inst = load(INSTALLER, "bp_claude_install")
    version = "2.1.317"
    root = tmp_path / "claude-code"
    (root / "versions" / version).mkdir(parents=True)
    binary = root / "versions" / version / "claude"
    binary.write_bytes(b"#!/bin/sh\necho fake claude\n" * 1000)
    # The mode is set, not left to the umask: an earlier test may leave another one.
    binary.chmod(0o644)
    (root / "current").symlink_to(f"versions/{version}")
    link = tmp_path / "usr-local-bin-claude"
    link.symlink_to(root / "current" / "claude")
    data = binary.read_bytes()
    platform = inst.PLATFORMS["aarch64"][1]
    lock = tmp_path / "claude-code.lock"
    lock.write_text(
        f'[claude-code]\nversion = "{version}"\n\n[claude-code.arm64]\n'
        f'url = "{inst.ORIGIN}{version}/{platform}/claude"\n'
        f'sha256 = "{hashlib.sha256(data).hexdigest()}"\nsize = {len(data)}\n')
    lock.chmod(0o644)
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    (state / "phase").write_text("starting\n")
    ttyd = FakeTtyd()
    settings = ck.Settings(uid=os.getuid(), gid=os.getgid(), state=str(state), lock=str(lock),
                           lock_owner=os.getuid(), installer=str(INSTALLER),
                           claude_root=str(root), claude_link=str(link),
                           credentials=str(tmp_path / "claude-config" / ".credentials.json"),
                           ttyd=("127.0.0.1", ttyd.port), machine="aarch64")
    (tmp_path / "claude-config").mkdir(mode=0o700)
    yield settings, binary, ttyd
    ttyd.close()


def answer(ck, settings, argv=(), capsys=None) -> tuple[int, str]:
    code = ck.main(list(argv), settings)
    return code, capsys.readouterr().out


def ready(settings, aged: bool = True, seed="ok\n", plugins="ok\n", mcp="ok\n",
          bpc="ok\n", signed_in: bool = True):
    state = Path(settings.state)
    (state / "phase").write_text("ready\n")
    if aged:
        old = time.time() - 60
        os.utime(state / "phase", (old, old))
    (state / "seed").write_text(seed)
    (state / "plugins").write_text(plugins)
    (state / "mcp").write_text(mcp)
    (state / "bpc").write_text(bpc)
    if signed_in:
        Path(settings.credentials).write_text("not read by the check\n")


def test_start_accepts_the_locked_release_and_records_its_identity(ck, install, capsys):
    settings, binary, _ = install
    code, out = answer(ck, settings, ["--start"], capsys)
    assert (code, out) == (0, f"workspace: Claude Code 2.1.317 is the locked release ({binary})\n")
    record = json.loads((Path(settings.state) / "claude").read_text())
    st = binary.stat()
    assert abs(record.pop("up") - time.monotonic()) < 60
    assert record == {"state": "ok", "version": "2.1.317", "path": str(binary), "dev": st.st_dev,
                      "ino": st.st_ino, "size": st.st_size, "mtime_ns": st.st_mtime_ns,
                      "ctime_ns": st.st_ctime_ns}
    assert stat.S_IMODE((Path(settings.state) / "claude").stat().st_mode) == 0o600
    assert stat.S_IMODE(binary.stat().st_mode) == 0o644, "the start changed the binary's mode"


def test_the_green_line_needs_ttyd_claude_code_and_the_sign_in(ck, install, capsys):
    settings, _, ttyd = install
    assert answer(ck, settings, ["--start"], capsys)[0] == 0
    ready(settings)
    code, out = answer(ck, settings, [], capsys)
    assert (code, out) == (0, f"workspace: ok: ttyd answers on 127.0.0.1:{ttyd.port}; Claude "
                              f"Code 2.1.317, signed in\n")
    assert ttyd.paths == ["/terminal/token"]


def usage(settings, minutes: int = 0, asleep: int = 0, trouble=None, ago: int = 0,
          skipped: int = 0) -> None:
    """The reporter's sign of life, MINUTES old; the computer slept ASLEEP minutes since, which
    the wall clock counts and the monotonic one does not. TROUBLE began AGO seconds ago."""
    wall, up = int(time.time()) - 60 * asleep, int(time.monotonic())
    (Path(settings.state) / "usage").write_text(json.dumps(
        {"time": wall - 60 * minutes, "up": up - 60 * minutes, "trouble": trouble,
         "since": wall - ago if trouble else None, "since_up": up - ago if trouble else None,
         "skipped": skipped}))


def started(settings, minutes: int) -> None:
    """The start's record says the terminal started MINUTES of running time ago."""
    path = Path(settings.state) / "claude"
    path.write_text(json.dumps({**json.loads(path.read_text()),
                                "up": int(time.monotonic()) - 60 * minutes}))


def test_a_usage_reporter_that_stopped_or_cannot_record_is_amber(ck, install, capsys):
    settings, _, _ = install
    assert answer(ck, settings, ["--start"], capsys)[0] == 0
    ready(settings)
    ended = ": token use is not being recorded\n"
    usage(settings, 4)
    assert answer(ck, settings, [], capsys)[0] == 0
    usage(settings, 16)
    code, out = answer(ck, settings, [], capsys)
    assert code == 2 and out.startswith("workspace: the usage reporter has not reported since 20")
    assert out.endswith(" UTC" + ended)
    # A trouble that is new may be over by the next round; one that lasts is said.
    usage(settings, trouble="agent-economics answered 503", ago=60)
    assert answer(ck, settings, [], capsys)[0] == 0
    usage(settings, trouble="agent-economics answered 503", ago=1000)
    assert answer(ck, settings, [], capsys) == (
        2, "workspace: agent-economics answered 503" + ended)
    (Path(settings.state) / "usage").write_text("[")
    assert answer(ck, settings, [], capsys) == (
        2, "workspace: the usage reporter's sign of life is damaged" + ended)


def test_a_computer_that_slept_is_not_a_reporter_that_stopped(ck, install, capsys):
    """The reporter's sleep stands still with the computer, so after a wake-up it still has the
    rest of its round to go: only time the computer ran counts."""
    settings, _, _ = install
    assert answer(ck, settings, ["--start"], capsys)[0] == 0
    ready(settings)
    night = 8 * 60
    usage(settings, 5, asleep=night)
    assert answer(ck, settings, [], capsys)[0] == 0
    usage(settings, 0, asleep=night, trouble="agent-economics answered 503", ago=60)
    assert answer(ck, settings, [], capsys)[0] == 0
    # Asleep before the first report: the wall clock says the terminal started long ago.
    (Path(settings.state) / "usage").unlink()
    old = time.time() - 60 * night
    os.utime(Path(settings.state) / "phase", (old, old))
    started(settings, 5)
    assert answer(ck, settings, [], capsys)[0] == 0
    # One that is late by running time stays late.
    usage(settings, 16, asleep=night)
    code, out = answer(ck, settings, [], capsys)
    assert code == 2 and "has not reported since" in out


def test_a_usage_reporter_that_never_reported_is_amber_after_a_while(ck, install, capsys):
    settings, _, _ = install
    assert answer(ck, settings, ["--start"], capsys)[0] == 0
    ready(settings)
    assert answer(ck, settings, [], capsys)[0] == 0
    old = time.time() - 1000
    os.utime(Path(settings.state) / "phase", (old, old))
    started(settings, 17)
    code, out = answer(ck, settings, [], capsys)
    assert (code, out) == (2, "workspace: the usage reporter has not reported since the terminal "
                              "started: token use is not being recorded\n")
    # Beside another amber reason, which stays last: the light's fix goes by the end.
    Path(settings.credentials).unlink()
    code, out = answer(ck, settings, [], capsys)
    assert code == 2 and "token use is not being recorded; " in out
    assert out.endswith("Claude Code is not signed in: open the terminal and run /login\n")


def test_the_green_line_says_how_many_token_counts_were_skipped(ck, install, capsys):
    settings, _, _ = install
    assert answer(ck, settings, ["--start"], capsys)[0] == 0
    ready(settings)
    usage(settings, skipped=3)
    code, out = answer(ck, settings, [], capsys)
    assert code == 0 and out.endswith("signed in; 3 token counts skipped\n")


def test_an_amber_line_says_how_many_token_counts_were_skipped_too(ck, install, capsys):
    """Before the other reason, whose sentence stays last (lights.reason_fix)."""
    settings, _, _ = install
    assert answer(ck, settings, ["--start"], capsys)[0] == 0
    ready(settings, signed_in=False)
    sign_in = "Claude Code is not signed in: open the terminal and run /login\n"
    usage(settings, skipped=3)
    assert answer(ck, settings, [], capsys) == (
        2, "workspace: 3 token counts skipped; " + sign_in)
    usage(settings, 16, skipped=1)
    code, out = answer(ck, settings, [], capsys)
    assert code == 2 and out.endswith(
        ": token use is not being recorded; 1 token count skipped; " + sign_in)


def test_the_check_waits_for_three_rounds_of_the_reporter(ck):
    report = (WS / "libexec" / "bp-usage-report").read_text()
    every = int(re.search(r"^INTERVAL_S = (\d+)", report, re.M).group(1))
    assert ck.USAGE_LATE_S == 3 * every
    assert f'STATUS = "{ck.Settings().state}/usage"' in report


def test_not_signed_in_is_amber_and_the_credentials_are_never_opened(ck, install, capsys,
                                                                      monkeypatch):
    settings, _, _ = install
    assert answer(ck, settings, ["--start"], capsys)[0] == 0
    ready(settings, signed_in=False)
    assert answer(ck, settings, [], capsys) == (
        2, "workspace: Claude Code is not signed in: open the terminal and run /login\n")
    Path(settings.credentials).write_text("x")
    Path(settings.credentials).chmod(0)
    opened = []
    real_open = os.open
    monkeypatch.setattr(os, "open", lambda p, *a, **k: (opened.append(str(p)), real_open(p, *a, **k))[1])
    assert answer(ck, settings, [], capsys)[0] == 0
    assert settings.credentials not in opened and opened, opened


def test_absent_claude_code_is_amber_after_ttyd_answers(ck, install, capsys):
    settings, _, _ = install
    os.unlink(Path(settings.claude_root) / "current")
    code, out = answer(ck, settings, ["--start"], capsys)
    assert code == 2 and out.startswith("workspace: Claude Code is not installed (")
    ready(settings, plugins="skipped: Claude Code is not installed\n")
    code, out = answer(ck, settings, [], capsys)
    assert code == 2
    assert out.startswith("workspace: Claude Code is not installed (") and out.endswith(
        "run docker compose up claude-install, then docker compose restart workspace\n")


@pytest.mark.parametrize("damage, reason", [
    ("bytes", "is not the locked Claude Code 2.1.317 (its SHA-256 differs)"),
    ("size", "bytes, not the locked"),
    ("current", "points at versions/9.9.9, not versions/2.1.317"),
    ("link", "resolves to"),
    ("lock", "the image's Claude Code lock is refused"),
    ("missing", "cannot be opened (ENOENT)"),
])
def test_a_wrong_claude_code_is_refused_at_the_start_and_red_after(ck, install, capsys,
                                                                    damage, reason):
    settings, binary, _ = install
    if damage == "bytes":
        data = bytearray(binary.read_bytes())
        data[0] ^= 1
        binary.write_bytes(bytes(data))
    elif damage == "size":
        binary.write_bytes(binary.read_bytes() + b"x")
    elif damage == "current":
        os.unlink(Path(settings.claude_root) / "current")
        os.symlink("versions/9.9.9", Path(settings.claude_root) / "current")
    elif damage == "link":
        os.unlink(settings.claude_link)
        os.symlink(binary.parent, settings.claude_link)
    elif damage == "lock":
        Path(settings.lock).chmod(0o666)
    elif damage == "missing":
        binary.unlink()
    code, out = answer(ck, settings, ["--start"], capsys)
    assert code == 1 and reason in out, out
    ready(settings)
    code, later = answer(ck, settings, [], capsys)
    assert code == 1 and later.startswith("workspace: the terminal is stopped: ") and reason in later


def test_claude_code_changed_after_the_start_is_red(ck, install, capsys):
    settings, binary, _ = install
    assert answer(ck, settings, ["--start"], capsys)[0] == 0
    ready(settings)
    replacement = binary.with_name("claude.new")
    replacement.write_bytes(binary.read_bytes())
    os.replace(replacement, binary)
    code, out = answer(ck, settings, [], capsys)
    assert code == 1 and "changed since the terminal started" in out
    assert out.endswith("run docker compose restart workspace\n")


def test_while_the_start_runs_the_light_is_amber(ck, install, capsys):
    settings, _, _ = install
    assert answer(ck, settings, [], capsys) == (
        2, "workspace: starting: checking Claude Code, merging the seed settings and "
           "installing the plugins\n")


def test_ttyd_not_answering_is_amber_briefly_then_red(ck, install, capsys):
    settings, _, ttyd = install
    assert answer(ck, settings, ["--start"], capsys)[0] == 0
    ttyd.close()
    ready(settings, aged=False)
    code, out = answer(ck, settings, [], capsys)
    assert code == 2 and "ttyd is not answering" in out
    ready(settings)
    code, out = answer(ck, settings, [], capsys)
    assert code == 1 and out.startswith(f"workspace: ttyd does not answer on 127.0.0.1:{ttyd.port}")


def test_another_listener_is_not_ttyd(ck, install, capsys, tmp_path):
    settings, _, _ = install
    other = FakeTtyd(body=b"<html>not ttyd</html>")
    try:
        import dataclasses
        moved = dataclasses.replace(settings, ttyd=("127.0.0.1", other.port))
        assert answer(ck, moved, ["--start"], capsys)[0] == 0
        ready(moved)
        code, out = answer(ck, moved, [], capsys)
        assert code == 1 and "not ttyd's token" in out
    finally:
        other.close()


@pytest.mark.parametrize("name, line, reason", [
    ("seed", "failed: bp-claude-seed: refused\n",
     "workspace: the seed settings were not merged: bp-claude-seed: refused\n"),
    ("plugins", "failed: exited with code 1\n",
     "workspace: the Bulletproof plugins are not installed: exited with code 1\n"),
    ("mcp", "failed: bp-claude-mcp: claude mcp add failed\n",
     "workspace: memory's MCP server is not registered: bp-claude-mcp: claude mcp add failed\n"),
    ("bpc", "failed: bp-bpc-link: cannot make the link x\n",
     "workspace: the compliance plugin's bpc is not set up: bp-bpc-link: cannot make the link x\n"),
])
def test_a_start_program_failure_is_amber_with_its_line(ck, install, capsys, name, line, reason):
    settings, _, _ = install
    assert answer(ck, settings, ["--start"], capsys)[0] == 0
    ready(settings, **{name: line})
    assert answer(ck, settings, [], capsys) == (2, reason)


def test_a_recorded_stop_is_red_with_its_reason(ck, install, capsys):
    settings, _, _ = install
    (Path(settings.state) / "stopped").write_text("cannot enter /work\n")
    assert answer(ck, settings, [], capsys) == (
        1, "workspace: the terminal is stopped: cannot enter /work\n")


@pytest.mark.parametrize("damage", ["missing", "link", "mode"])
def test_a_state_directory_that_is_not_the_run_script_s_is_red(ck, install, capsys, tmp_path,
                                                               damage):
    import dataclasses
    settings, _, _ = install
    if damage == "missing":
        settings = dataclasses.replace(settings, state=str(tmp_path / "none"))
    elif damage == "link":
        (tmp_path / "linked").symlink_to(settings.state)
        settings = dataclasses.replace(settings, state=str(tmp_path / "linked"))
    else:
        Path(settings.state).chmod(0o755)
    code, out = answer(ck, settings, [], capsys)
    assert code == 1, out


def test_any_user_but_bp_is_red(ck, install, capsys):
    import dataclasses
    settings = dataclasses.replace(install[0], uid=os.getuid() + 1)
    for argv in ([], ["--start"]):
        code, out = answer(ck, settings, argv, capsys)
        assert code == 1 and f"runs as uid {os.getuid()}" in out and "not bp" in out


def test_an_unknown_argument_is_refused(ck, install, capsys):
    assert answer(ck, install[0], ["--start", "x"], capsys) == (1, "workspace: usage: check [--start]\n")


def test_the_check_reads_no_variable_and_its_constants_are_the_design_s(ck):
    import ast
    text = CHECK.read_text()
    tree = ast.parse(text)
    names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} | {
        n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert not names & {"environ", "getenv", "environb", "argparse"}, names
    s = ck.Settings()
    assert (s.uid, s.gid, s.state, s.lock, s.lock_owner, s.installer, s.claude_root, s.claude_link,
            s.credentials, s.ttyd, s.machine) == (
        7400, 7400, "/tmp/bp-workspace", "/opt/bp/etc/claude-code.lock", 0,
        "/opt/bp/libexec/bp-claude-install", "/opt/claude-code", "/usr/local/bin/claude",
        "/data/claude/.credentials.json", ("127.0.0.1", 7681), None)
    # The periodic check stays under the gateway's 4 s: one request of at most 1.5 s.
    assert ck.REQUEST_TIMEOUT_S <= 1.5
    assert text.startswith("#!/usr/bin/python3 -I\n") and os.access(CHECK, os.X_OK)


# --- data/probe ---------------------------------------------------------------------------


def test_the_relay_probe_asks_ttyd_s_own_token_path():
    gateway = load(GATEWAY, "stack_gateway")
    probe = gateway.read_probe(PROBE)
    assert probe == gateway.Probe("/terminal/token", (200,), '{"token": ""}')
    # ttyd's measured answer (docs/base-images.md, "ttyd (Task 4.4)").
    assert "body `{\"token\": \"\"}`" in (REPO_ROOT / "docs" / "base-images.md").read_text()
    assert not os.access(PROBE, os.X_OK)


# --- the Terminal page --------------------------------------------------------------------


def js_code() -> str:
    text = TERMINAL_JS.read_text()
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return "\n".join(line.split("//", 1)[0] if "://" not in line else line
                     for line in text.splitlines())


def test_terminal_js_inserts_nothing_the_socket_sends_as_markup():
    code = js_code()
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(",
                   "new Function", "Function(", "setAttribute", "srcdoc", "createElement",
                   "importScripts", "postMessage", "localStorage", "sessionStorage",
                   "document.cookie"):
        assert banned not in code, banned
    assert re.search(r"setTimeout\(\s*function", code) and not re.search(r"setTimeout\(\s*[\"']", code)
    # Output goes to the terminal, the title to textContent; the preferences are ignored.
    assert "show(data.subarray(1))" in code and code.count("term.write(") == 1
    assert "title.textContent = decoder.decode(data.subarray(1))" in code
    assert "0x32" not in code.replace("// 0x32", "")
    # textContent only, twice: the title, and the closed line's own fixed text when the engine
    # does not start.
    assert re.findall(r"(\w+)\.textContent = ([^;]+);", code) == [
        ("closed", "ENGINE_FAILED_TEXT"), ("title", "decoder.decode(data.subarray(1))")]


def test_terminal_js_opens_one_socket_on_this_origin_with_ttyd_s_protocol():
    code = js_code()
    assert code.count('"/terminal/ws"') == 1
    assert re.findall(r"new window\.WebSocket\(([^;]*)\);", code) == [
        '"ws://" + window.location.host + SOCKET_PATH, ["tty"]']
    assert 'JSON.stringify({ AuthToken: "", columns: term.cols, rows: term.rows })' in code
    assert not re.search(r"https?://|wss://|//[a-z0-9.-]+\.[a-z]{2,}", code.replace('"ws://"', ""))
    assert "fetch(" not in code and "XMLHttpRequest" not in code and "EventSource" not in code
    # No automatic retry: one connect at load, and the button, at most once per RETRY_MS.
    assert code.count("connect();") == 2 and "var RETRY_MS = 5000;" in code
    assert 'send("1", encoder.encode(JSON.stringify({ columns: size.cols, rows: size.rows })))' in code


def connect_body(code: str) -> str:
    start = code.index("function connect() {")
    return code[start:code.index("\n  }\n", start)]


def test_reconnect_resets_the_screen_the_last_program_left():
    """A reconnect joins the running session (the owner's ruling 46), whose last output comes again, so it
    first writes RIS (ESC c) to the screen, clearing the alternate screen and the modes the last
    program set, before the new socket opens; the first connection does not. Terminal.reset()
    is not used: in 0.4.0 it frees the engine the selection manager still holds."""
    code = js_code()
    assert 'var RESET = "\\x1bc";' in code
    body = connect_body(code)
    guard = "if (lastAttempt !== 0) {\n      show(RESET);"
    assert body.count(guard) == 1, body
    assert body.index(guard) < body.index("lastAttempt = Date.now();") < body.index("new window.WebSocket(")
    assert code.count("show(RESET)") == 1 and "term.reset(" not in code


def test_typing_ends_a_selection_and_the_engine_s_own_answers_do_not():
    """ghostty-web does not end a selection when the user types. onData clears it for keys and pastes, but
    not for what the engine itself answers inside term.write (the flag `writing`)."""
    code = js_code()
    assert ("  function show(output) {\n    writing = true;\n    try {\n      term.write(output);\n"
            "    } finally {\n      writing = false;\n    }\n  }\n") in code
    assert ("term.onData(function (data) {\n    if (!writing && term.hasSelection()) {\n"
            "      term.clearSelection();\n    }\n") in code


# terminal.js itself, run in node with stand-ins for the page and for ghostty-web 0.4.0. The
# engine's stand-in does what the real one does with a selection, a paste and a query
# (ghostty-web.js, 0.4.0): write() answers a query through onData before it returns, paste()
# adds the brackets in mode 2004, and the wheel on the alternate screen is arrow keys.
TERMINAL_HARNESS = r"""
import { writeFileSync } from "node:fs";
const seen = { sent: [] };
const screen = { addEventListener(type, handler) { screen[type] = handler; } };
const element = { addEventListener() {}, hidden: true, disabled: false, textContent: "" };
globalThis.document = { getElementById: (id) => (id === "terminal-screen" ? screen : element) };
let socket;
class WebSocket {
  constructor() { socket = this; this.readyState = 1; }
  send(m) { if (typeof m !== "string") seen.sent.push(new TextDecoder().decode(m)); }
}
WebSocket.OPEN = 1;
globalThis.window = { WebSocket, location: { host: "localhost" }, console, addEventListener() {},
                      setTimeout, clearTimeout };
let term;
globalThis.engineParts = {
  Ghostty: { load: async () => ({}) },
  FitAddon: class { fit() {} },
  Terminal: class {
    constructor() { term = this; this.cols = 80; this.rows = 24; this.marked = false; }
    loadAddon() {} open() {} focus() {} onResize() {}
    onData(handler) { this.fire = handler; }
    hasSelection() { return this.marked; }
    clearSelection() { this.marked = false; }
    paste(text) { this.fire("\x1b[200~" + text + "\x1b[201~"); }
    write(bytes) {
      const text = typeof bytes === "string" ? bytes : new TextDecoder().decode(bytes);
      if (text.includes("\x1b[6n")) this.fire("\x1b[1;1R");
      if (text === "broken") throw new Error("broken");
    }
  },
};
await import(TERMINAL);
await new Promise((done) => setTimeout(done, 50));
socket.onopen();
const output = (text) => socket.onmessage({ data: new TextEncoder().encode("0" + text).buffer });
const paste = (text) => screen.paste({ preventDefault() {}, stopImmediatePropagation() {},
                                       clipboardData: { getData: () => text } });
const steps = {
  key: () => term.fire("x"),
  wheel: () => { term.fire("\x1b[A"); term.fire("\x1b[A"); },
  paste: () => paste("one\ntwo\x1b[201~"),
  "empty paste": () => paste(""),
  output: () => output("text"),
  query: () => output("\x1b[6n"),
  "key after a failed write": () => { try { output("broken"); } catch (e) { /* the engine's */ } term.fire("x"); },
};
seen.sent.length = 0;
term.marked = true;
steps[STEP]();
writeFileSync(OUT, JSON.stringify({ sent: seen.sent, marked: term.marked }));
process.exit(0);
"""


@pytest.mark.parametrize("step, sent, marked", [
    ("key", ["0x"], False),
    # In a full-screen program the wheel is arrow keys: the program moves the text away from
    # under the mark, so the mark ends as it does for a typed arrow key.
    ("wheel", ["0\x1b[A", "0\x1b[A"], False),
    ("paste", ["0\x1b[200~one\rtwo\x1b[201~"], False),
    ("empty paste", [], True),
    ("output", [], True),
    ("query", ["0\x1b[1;1R"], True),
    ("key after a failed write", ["0x"], False),
])
def test_what_ends_a_selection_when_the_script_runs(tmp_path, step, sent, marked):
    node = shutil.which("node")
    if not node:
        pytest.skip("no node here to run terminal.js")
    engine = tmp_path / "engine.mjs"
    engine.write_text("export const { Terminal, FitAddon, Ghostty } = globalThis.engineParts;\n")
    code = TERMINAL_JS.read_text()
    path = 'var MODULE_PATH = "/static/ghostty/ghostty-web.js";'
    assert code.count(path) == 1
    script = tmp_path / "terminal.mjs"
    script.write_text(code.replace(path, f"var MODULE_PATH = {json.dumps(engine.as_uri())};"))
    out = tmp_path / "out.json"
    harness = tmp_path / "harness.mjs"
    harness.write_text(TERMINAL_HARNESS.replace("import(TERMINAL)", f"import({json.dumps(script.as_uri())})")
                       .replace("steps[STEP]", f"steps[{json.dumps(step)}]")
                       .replace("writeFileSync(OUT", f"writeFileSync({json.dumps(str(out))}"))
    done = subprocess.run([node, harness], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    assert json.loads(out.read_text()) == {"sent": sent, "marked": marked}


def test_the_screen_follows_its_box_down_as_well_as_up():
    """The box's basis is 0px, not flex:1's 0%, which in a panel with only a min-height means the
    height of the content: the canvas then held the box at its tallest. And fit() ignores calls
    within 50 ms of its last resize, so the last size of a drag is asked for once more."""
    css = (HOME / "static" / "bphome.css").read_text()
    assert ".terminal .screen{flex:1 1 0px;" in css
    code = js_code()
    assert "var REFIT_MS = 100;" in code
    assert ("fitNow();\n    window.clearTimeout(refitTimer);\n"
            "    refitTimer = window.setTimeout(fitNow, REFIT_MS);") in code


def test_an_engine_that_does_not_start_says_so_with_fixed_text_and_no_reconnect():
    """A module or WebAssembly that does not load, or another API: one fixed console line (the
    browser test fails on any console error) and the closed line's own fixed text, with the
    Reconnect button hidden and disabled. Nothing of the error itself is logged or shown."""
    code = js_code()
    assert 'var ENGINE_FAILED = "terminal: the screen engine did not start";' in code
    assert ('var ENGINE_FAILED_TEXT = "The terminal screen could not start. Reload the page to '
            'try again.";') in code
    assert re.findall(r"console\.(\w+)\(([^)]*)\)", code) == [("error", "ENGINE_FAILED")] * 2
    found = re.search(r"\} catch \(err\) \{\s*window\.console\.error\(ENGINE_FAILED\);(.*?)return;",
                      code, re.S)
    assert found, "the engine's catch does not log the fixed line first"
    catch = found.group(1)
    for line in ("again.hidden = true;", "again.disabled = true;",
                 "closed.textContent = ENGINE_FAILED_TEXT;", "closed.hidden = false;"):
        assert line in catch, line
    assert "err." not in code and "String(err" not in code and "+ err" not in code
    # The whole engine, the import included, is inside that one try.
    body = code[code.index("async function engine(screen) {"):code.index("async function start() {")]
    for step in ("await import(MODULE_PATH)", "await mod.Ghostty.load(WASM_PATH)", "term.open(screen);"):
        assert step in body, step
    assert "await engine(screen)" in code


def test_terminal_page_loads_only_this_app_s_files_and_no_inline_script():
    """One module script, terminal.js, which imports ghostty-web from this app; no stylesheet
    of its own and nothing of xterm.js, the recorded fallback (the owner's ruling W2)."""
    html = TERMINAL_HTML.read_text()
    assert re.findall(r'<script type="module" src="([^"]+)"></script>', html) == ["/static/terminal.js"]
    assert html.lower().count("<script") == 1 and "style=" not in html
    assert not re.search(r"\son[a-z]+\s*=", html, re.I), "an inline event handler"
    assert "<link" not in html and "xterm" not in html
    assert "http" not in html and "ws:" not in html


def test_terminal_js_loads_ghostty_web_and_its_wasm_from_this_app_only():
    """ghostty-web's module and its WebAssembly from /static/ghostty/, through Ghostty.load(path)
    and handed to the terminal; never init(), which takes no path and tries the copy inlined
    in ghostty-web.js as a data: URI first. Every behaviour of the xterm.js script is kept."""
    code = js_code()
    assert not re.search(r"^import ", code, re.M), "a static import: its failure would be silent"
    assert 'var MODULE_PATH = "/static/ghostty/ghostty-web.js";' in code
    assert re.findall(r"import\(([^)]*)\)", code) == ["MODULE_PATH"]
    assert 'var WASM_PATH = "/static/ghostty/ghostty-vt.wasm";' in code
    assert "await mod.Ghostty.load(WASM_PATH)" in code and code.count("Ghostty.load(") == 1
    assert "init(" not in code and "data:" not in code and "window.Terminal" not in code
    assert "new mod.Terminal({ cursorBlink: true, ghostty: ghostty })" in code
    for kept in ("term.loadAddon(fit);", "term.open(screen);", "fit.fit();", "term.onData(",
                 "term.onResize(", "term.write(", "term.focus();", "term.cols", "term.rows"):
        assert kept in code, kept
    # ghostty-web has no onBinary: everything it sends is a string through onData.
    assert "onBinary" not in code


def test_a_paste_goes_through_term_paste_with_its_markers_stripped():
    """ghostty-web 0.4.0's paste listener on the element given to term.open() sends the text
    raw, without bracketed-paste markers (ghostty-web.js:963); only term.paste() brackets it
    when the program set mode 2004 (:2408). So one capture-phase listener on the screen, right
    after term.open(screen), stops the event before ghostty-web's listeners see it and sends
    text/plain through term.paste(), with every ESC [200~ and ESC [201~ removed until none is
    left (a paste cannot close the bracket early) and CR LF and LF turned into CR."""
    code = js_code()
    assert 'var PASTE_START = "\\x1b[200~";' in code and 'var PASTE_END = "\\x1b[201~";' in code
    assert 'var PASTE_START_C1 = "\\u009b200~";' in code and 'var PASTE_END_C1 = "\\u009b201~";' in code
    body = code[code.index("async function engine(screen) {"):code.index("async function start() {")]
    found = re.search(r"term\.open\(screen\);\n  screen\.addEventListener\(\"paste\", function \(event\) \{"
                      r"(.*?)\n  \}, true\);\n  return \{ term: term, fit: fit \};", body, re.S)
    assert found, "no capture-phase paste listener on the screen right after term.open(screen)"
    listener = found.group(1)
    for line in ("event.preventDefault();", "event.stopImmediatePropagation();",
                 'var text = event.clipboardData ? event.clipboardData.getData("text/plain") : "";',
                 "if (text) {\n      term.paste(cleanPaste(text));\n    }"):
        assert line in listener, line
    assert listener.index("event.stopImmediatePropagation();") < listener.index("term.paste(")
    # The one paste listener and the one paste; nothing sends the text another way.
    assert code.count('addEventListener("paste"') == 1 and code.count("term.paste(") == 1
    assert code.count("cleanPaste(") == 2 and "term.input(" not in code


# cleanPaste beside the plain rule: right, but slow on markers inside markers. PLAIN takes away
# every marker again and again until none is left; cleanPaste must give the same text.
PASTE_HARNESS = r"""
const MARKERS = ["\x1b[200~", "\x1b[201~", "\u009b200~", "\u009b201~"];
function plain(text) {
  let before;
  do {
    before = text;
    for (const marker of MARKERS) text = text.split(marker).join("");
  } while (text !== before);
  return text.replace(/\r?\n/g, "\r");
}
const parts = [...MARKERS, "\x1b", "\u009b", "[", "2", "0", "1", "~", "00~", "[20", "\x1b[20",
               "\x1b[200", "\u009b20", "\n", "\r\n", "\r", "a", "\u00e9", "\ud83d", "\ude00"];
let seed = 108;
const pick = (n) => (seed = (seed * 48271) % 2147483647) % n;
const wrong = [];
let nested = 0;
for (let i = 0; i < 40000; i++) {
  let text = "";
  for (let k = pick(14) + 1; k > 0; k--) text += parts[pick(parts.length)];
  for (let k = pick(3); k > 0; k--) {  // a marker inside another
    const at = pick(5) + 1, outer = MARKERS[pick(4)];
    text = text.slice(0, pick(9)) + outer.slice(0, at) + text + outer.slice(at) + MARKERS[pick(4)];
  }
  const once = MARKERS.reduce((t, m) => t.split(m).join(""), text);
  if (MARKERS.some((m) => once.includes(m))) nested++;
  if (cleanPaste(text) !== plain(text)) wrong.push(text);
}
const n = 16000;
const began = performance.now();
const left = [cleanPaste("\x1b[200".repeat(n) + "~".repeat(n)),
              cleanPaste("\u009b201".repeat(n) + "~".repeat(n)),
              cleanPaste("\x1b[2".repeat(n) + "01~".repeat(n))];
console.log(JSON.stringify({ wrong: wrong.slice(0, 5), nested, left, ms: performance.now() - began }));
"""


def test_the_pasted_text_keeps_no_marker_and_nested_ones_take_no_time(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("no node here to run terminal.js")
    code = TERMINAL_JS.read_text()
    harness = tmp_path / "paste.mjs"
    harness.write_text(code[code.index("var PASTE_START ="):code.index("async function engine(")]
                       + PASTE_HARNESS)
    done = subprocess.run([node, harness], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    seen = json.loads(done.stdout)
    assert seen["wrong"] == [] and seen["nested"] > 100
    assert seen["left"] == ["", "", ""]
    assert seen["ms"] < 1000


@pytest.fixture
def page_app(tmp_path):
    sys.path.insert(0, str(REPO_ROOT / "home"))
    sys.path.insert(0, str(REPO_ROOT / "tests" / "unit"))
    import test_bphome as tb
    from bphome import app as home_app
    from bphome.collector import Collector
    from bphome.secrets import SecretStore
    secrets = tmp_path / "bphome"
    secrets.mkdir()
    clock = time.time
    collector = Collector([], SecretStore(secrets), clock=clock)
    app = home_app.create_app(collector, clock=clock, start_collector=False,
                              gate=tb.open_gate(tmp_path), hasher=tb.cheap_hasher())
    return tb.signed_in(app, clock), home_app


def test_the_terminal_page_is_the_home_app_s_own_with_its_own_policy(page_app):
    client, home_app = page_app
    r = client.get("/terminal")
    assert r.status_code == 200
    assert r.headers["content-security-policy"] == (
        "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; frame-ancestors 'self'; "
        "base-uri 'none'; form-action 'self'")
    assert home_app.TERMINAL_CSP == home_app.CSP.replace(
        "default-src 'self';", "default-src 'self'; script-src 'self' 'wasm-unsafe-eval';")
    # xterm.js's style-src 'unsafe-inline' went with it (the owner's ruling W2).
    assert "style-src" not in home_app.TERMINAL_CSP and "unsafe-inline" not in home_app.TERMINAL_CSP
    assert home_app.PAGE_CSP == {"/terminal": home_app.TERMINAL_CSP,
                                 home_app.DESIGN_IMAGE_PATH: home_app.IMAGE_CSP}
    body = r.text
    for ref in ('<script type="module" src="/static/terminal.js"></script>', 'id="terminal-screen"',
                'id="terminal-reconnect"'):
        assert ref in body, ref
    assert "/static/xterm/" not in body
    assert '<a href="/terminal" aria-current="page">Terminal</a>' in body
    assert "This build does not include it yet" not in body
    # Every other path keeps the strict policy, the HEAD of the page too.
    for path in ("/", "/system", "/terminal/", "/TERMINAL", "/static/terminal.js"):
        got = client.get(path)
        assert got.headers.get("content-security-policy") == home_app.CSP, path
    assert client.head("/terminal").headers["content-security-policy"] == home_app.TERMINAL_CSP
