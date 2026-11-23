"""Process limits (owner ruling 2026-11-20, "Limit workspace + claude-install"): compose gives the
terminal (workspace) pids_limit 2048 and the installer (claude-install) 512, and no other
service one. The offline half is tests/unit/test_compose_config.py (pids_limit_violations, rule
"pids", and its mutants). A test stack scales claude-install to 0 (compose.test.yaml), so the
terminal's limit is the one exercised here.

The loop runs as bp (uid 7400), the terminal's user and so the agent's, through `docker compose
exec`: an exec'd process is in the container's pids cgroup. It reads that cgroup's files where
its own cgroup v2 line in /proc/self/cgroup ("0::<path>") puts them under /sys/fs/cgroup: that
is /sys/fs/cgroup itself in a private cgroup namespace, and the container's own directory in
the host's. The test first checks that this directory has a pids.max. The loop forks children
that exec `sleep` until fork fails. While the container is at its limit no `docker exec` can
enter it (runc needs a task too), so the loop itself frees a few slots after the hold, and the
test then kills the loop's whole process group from a second exec.

During the hold the test observes /healthz and `docker compose ps` in turn. For each of the two
it bounds the time nothing was seen: from the start of one observation to the end of the next,
from the LIMIT line to the end of the first, and from the start of the last to the ROOM line,
each at most GAP_MAX_S. A slow observation fails the test, with every observation's duration in
the message; the bound is never widened to fit one.

Every step is bounded: the loop forks for at most FORK_S and to at most CAP children, holds for
HOLD_S, then waits at most WAIT_S for the test's kill before it kills its own children and exits
3; each child's sleep ends on its own (SLEEP_S). The host waits for each line with a timeout,
fails at once when the loop's output ends (its own end-of-output value, never read as "no line
yet"), gives the hold a deadline (HOLD_LATE_S after HOLD_S), and in a finally tries one kill
exec inside the container and kills its docker client. That exec cannot enter while the
container is still at its limit; the loop then ends by itself, as above. The stack is torn
down by the fixture.
"""

from __future__ import annotations

import json
import queue
import subprocess
import tempfile
import threading
import time

import pytest

from compose_harness import healthz_problem, stack_problems

pytestmark = pytest.mark.container

SERVICE = "workspace"
BP = "7400"
LIMIT = 2048
# The container's own tasks besides the loop: docker-init, the gateway and its child (3 in
# m44full1's peak, _handoff/2026-11-17/installer/pids-peaks-m44full1.tsv), with room for the
# gateway's threads and the exec itself.
BASELINE_MAX = 64
FORK_S, HOLD_S, WAIT_S = 120, 30, 120
CAP = LIMIT + 256
# Slots the loop frees before the test's kill exec (runc's init and python3), with room for a
# gateway check or health check that starts in the same moment.
ROOM = 64
# The longest /healthz, and separately `docker compose ps`, may go unseen during the hold: the
# end of one observation minus the start of the one before it, the LIMIT line to the end of the
# first, the start of the last to the ROOM line. 12 s is 40% of the 30 s hold, as in round 2.
# It is a limit the test enforces, not an estimate: observations slower than it fail the test.
GAP_MAX_S = 12
# The longest one /healthz answer may take (the harness's default is 10 s). One /healthz window
# holds two /healthz calls, one `ps` and one line wait, so 5 s fits in GAP_MAX_S only when the
# rest is quick; two slow answers in a row exceed it and fail the test, by design.
HTTP_S = 5
# How long the hold waits for the ROOM line between two rounds of observations.
LINE_WAIT_S = 1
# How long after HOLD_S the ROOM line may come before the test stops waiting for it.
HOLD_LATE_S = 30
SLEEP_S = FORK_S + HOLD_S + WAIT_S + 60
# What the reader puts on the queue when the loop's output ends; never a line.
EOF = object()

# pids_dir(): the pids controller's directory of the calling process's cgroup, from its cgroup
# v2 line in /proc/self/cgroup. ValueError, naming which, when there is no single "0::" line or
# when the directory it names has no pids.max. Shared by PIDS_CHECK, LOOP and GROUP_LEFT.
PIDS_DIR = r"""
import os

def pids_dir():
    with open("/proc/self/cgroup") as f:
        paths = [line.rstrip("\n")[3:] for line in f if line.startswith("0::")]
    if len(paths) != 1:
        raise ValueError(f"{len(paths)} cgroup v2 lines (0::) in /proc/self/cgroup, not 1")
    where = os.path.normpath("/sys/fs/cgroup/" + paths[0].lstrip("/"))
    if not os.path.isfile(os.path.join(where, "pids.max")):
        raise ValueError(f"no pids.max in {where}, the directory of the 0::{paths[0]} line")
    return where
"""

# Prints {"dir": <pids_dir()>} or {"why": <its error>}.
PIDS_CHECK = PIDS_DIR + r"""
import json
try:
    print(json.dumps({"dir": pids_dir()}))
except (OSError, ValueError) as e:
    print(json.dumps({"why": str(e)}))
"""

# argv: hold_s wait_s room cap sleep_s. Prints "LIMIT <json>" when fork fails (or CAP is
# reached), "ROOM <json>" after freeing ROOM slots, and "UNKILLED" if the test never killed it;
# "NOGROUP", or "NOPIDS <json reason>", instead of LIMIT when it cannot start.
LOOP = PIDS_DIR + r"""
import errno, json, os, signal, sys, time
hold_s, wait_s, room, cap, sleep_s = (float(sys.argv[1]), float(sys.argv[2]), int(sys.argv[3]),
                                      int(sys.argv[4]), sys.argv[5])
SLEEP = next(p for p in ("/usr/bin/sleep", "/bin/sleep") if os.access(p, os.X_OK))
# Its own process group, which the test kills whole. setsid refuses a process that already
# leads a group, and such a process's group is already its own.
try:
    os.setsid()
except OSError:
    pass
if os.getpgrp() != os.getpid():
    print("NOGROUP", flush=True)
    sys.exit(4)
try:
    PIDS = pids_dir()
except (OSError, ValueError) as e:
    print("NOPIDS " + json.dumps(str(e)), flush=True)
    sys.exit(5)

def cgroup(name):
    try:
        with open(os.path.join(PIDS, name)) as f:
            return f.read().strip()
    except OSError:
        return None

children, failure, current = [], None, None
deadline = time.monotonic() + FORK_S
while len(children) < cap and time.monotonic() < deadline:
    try:
        pid = os.fork()
    except OSError as e:
        # pids.current at the failed fork itself, before anything else can end.
        failure, current = e, cgroup("pids.current")
        break
    if pid == 0:
        try:
            os.execv(SLEEP, ["sleep", sleep_s])
        finally:
            os._exit(127)
    children.append(pid)
print("LIMIT " + json.dumps({
    "forked": len(children), "errno": errno.errorcode.get(failure.errno) if failure else None,
    "message": failure.strerror if failure else None, "pids_max": cgroup("pids.max"),
    "pids_current": current, "pgid": os.getpgrp()}),
    flush=True)
time.sleep(hold_s)
freed = children[-room:]
del children[-room:]
for pid in freed:
    os.kill(pid, signal.SIGKILL)
for pid in freed:
    os.waitpid(pid, 0)
print("ROOM " + json.dumps({"left": len(children), "pids_current": cgroup("pids.current")}),
      flush=True)
time.sleep(wait_s)
for pid in children:
    os.kill(pid, signal.SIGKILL)
print("UNKILLED", flush=True)
sys.exit(3)
""".replace("FORK_S", str(FORK_S))

KILL_GROUP = "import os, signal, sys\nos.killpg(int(sys.argv[1]), signal.SIGKILL)"

# The processes of process group PGID (argv[1]) still in /proc, zombies included, and
# pids.current.
GROUP_LEFT = PIDS_DIR + r"""
import json, os, sys
pgid = int(sys.argv[1])
left = []
for p in os.listdir("/proc"):
    if not p.isdigit():
        continue
    try:
        stat = open(f"/proc/{p}/stat").read()
    except OSError:
        continue
    fields = stat[stat.rindex(")") + 2:].split()
    if int(fields[2]) == pgid:
        left.append([int(p), fields[0]])
with open(os.path.join(pids_dir(), "pids.current")) as f:
    print(json.dumps({"left": left, "pids_current": f.read().strip()}))
"""


def containers(stack) -> dict[str, str]:
    """Each running container of the stack, by service: its name."""
    return {r["Service"]: r["Name"] for r in stack.ps() if r.get("State") == "running"}


def started(names: dict[str, str]) -> dict[str, tuple[str, str]]:
    """Each container's StartedAt and RestartCount, by service."""
    proc = subprocess.run(["docker", "inspect", "--format",
                           "{{.Name}} {{.State.StartedAt}} {{.RestartCount}}", *names.values()],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    by_name = {}
    for line in proc.stdout.splitlines():
        name, at, restarts = line.split()
        by_name[name.lstrip("/")] = (at, restarts)
    return {svc: by_name[name] for svc, name in names.items()}


def healthz_wrong(stack, config: dict) -> list[str]:
    """What is wrong with /healthz: it must be the healthy test stack's answer, within HTTP_S."""
    status, body = stack.http("/healthz", timeout_s=HTTP_S)
    wrong = healthz_problem(config, status, body)
    return [] if wrong is None else [f"/healthz: {wrong}"]


def services_wrong(stack, config: dict) -> list[str]:
    """What `docker compose ps` shows wrong: every service but the terminal, which the loop
    may turn red, must be up, and the terminal's container must still be running."""
    rows = stack.ps()
    others = {**config, "services": {n: s for n, s in config["services"].items() if n != SERVICE}}
    problems = stack_problems(others, [r for r in rows if r.get("Service") != SERVICE])
    terminal = [r.get("State") for r in rows if r.get("Service") == SERVICE]
    if terminal != ["running"]:
        problems.append(f"{SERVICE}: states {terminal}, expected one running container")
    return problems


def others_up(stack, config: dict) -> list[str]:
    """Both: what is wrong with /healthz and with the services."""
    return healthz_wrong(stack, config) + services_wrong(stack, config)


def next_line(lines: queue.Queue, timeout_s: float, said) -> tuple[float, str]:
    """The loop's next line and when the reader got it. Fails when there is none within
    ``timeout_s`` or the loop's output has ended."""
    try:
        at, line = lines.get(timeout=timeout_s)
    except queue.Empty:
        raise AssertionError(f"the loop printed nothing within {timeout_s}s: {said()}") from None
    assert line is not EOF, f"the loop's output ended: {said()}"
    return at, line


def unseen(at_limit: float, room_at: float, seen: list[tuple[float, float]]) -> list[float]:
    """The windows in which one kind of observation saw nothing during the hold: the LIMIT
    line to the end of the first observation, the start of each to the end of the next, and
    the start of the last to the ROOM line. ``seen`` is each one's (start, end), in order."""
    during = [(start, min(end, room_at)) for start, end in seen if start < room_at]
    starts = [at_limit] + [start for start, _ in during]
    ends = [end for _, end in during] + [room_at]
    return [round(end - start, 1) for start, end in zip(starts, ends)]


def test_fork_loop_in_the_terminal_stops_at_the_limit(stack):
    """A fork loop run as bp in workspace stops at pids_limit 2048 (pids.max), fork failing
    with EAGAIN ("Resource temporarily unavailable"); /healthz stays the healthy test stack's
    answer and every other service stays up, during the loop (the whole hold at the limit) and
    after it; the loop's process group is killed and none of its processes is left; nothing
    restarted, the terminal included, and the whole stack is healthy again."""
    stack.wait_healthy(setup=False)
    config = stack.config()
    assert config["services"][SERVICE]["pids_limit"] == LIMIT
    # The loop and the checks read the pids files of the container's own cgroup v2 directory
    # (PIDS_DIR). Either cause stops the test here, named: no cgroup v2 line, or no pids.max
    # where that line points.
    v2 = stack.exec(SERVICE, ["python3", "-I", "-c", PIDS_CHECK], user=BP, timeout_s=60)
    try:
        where = json.loads(v2.stdout)
    except ValueError:
        where = {"why": f"the check printed {v2.stdout.strip()[-300:]!r}"}
    assert v2.returncode == 0 and "dir" in where, (
        "this test needs the workspace container's pids.max: either the host has no cgroup v2 "
        "(no 0:: line in /proc/self/cgroup), or the directory that line names under "
        "/sys/fs/cgroup has no pids.max (the pids controller is off there, or that path is not "
        f"visible in the container). The check: {where.get('why')!r} (exit {v2.returncode}, "
        f"{v2.stderr.strip()[-300:]!r})")
    names = containers(stack)
    before = started(names)

    # The client's stderr goes to a file, never an unread pipe that could fill and block it.
    errors = tempfile.TemporaryFile(mode="w+")
    proc = subprocess.Popen(
        [*stack.base_cmd(), "exec", "-T", "-u", BP, SERVICE, "python3", "-I", "-c", LOOP,
         str(HOLD_S), str(WAIT_S), str(ROOM), str(CAP), str(SLEEP_S)],
        cwd=stack.root, env=stack.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=errors, text=True)

    def said() -> str:
        errors.seek(0)
        return errors.read()[-1000:]
    lines: queue.Queue = queue.Queue()

    def read() -> None:
        try:
            for line in proc.stdout:
                lines.put((time.monotonic(), line.rstrip("\n")))
        finally:
            lines.put((time.monotonic(), EOF))

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    report = None
    try:
        at_limit, line = next_line(lines, FORK_S + 60, said)
        assert line.startswith("LIMIT "), (line, said())
        report = json.loads(line[len("LIMIT "):])
        assert report["errno"] == "EAGAIN", report
        assert report["message"] == "Resource temporarily unavailable", report
        assert report["pids_max"] == str(LIMIT), report
        # The cgroup itself was full when fork failed, not a per-user limit (RLIMIT_NPROC gives
        # the same EAGAIN); one task may end between the failure and the read.
        assert report["pids_current"] is not None, report
        assert LIMIT - 1 <= int(report["pids_current"]) <= LIMIT, report
        assert LIMIT - BASELINE_MAX <= report["forked"] < LIMIT, report

        # During the loop: the container stays at its limit for HOLD_S, while /healthz and
        # `docker compose ps` are observed in turn until the ROOM line, which has a deadline.
        seen: dict[str, list[tuple[float, float]]] = {"/healthz": [], "ps": []}
        room_at = None
        while room_at is None:
            assert time.monotonic() < at_limit + HOLD_S + HOLD_LATE_S, (
                f"no ROOM line within {HOLD_S + HOLD_LATE_S} s of the LIMIT line: {said()}")
            for kind, wrong in (("/healthz", healthz_wrong), ("ps", services_wrong)):
                began = time.monotonic()
                problems = wrong(stack, config)
                seen[kind].append((began, time.monotonic()))
                assert problems == [], f"during the loop: {problems}"
            try:
                at, line = lines.get(timeout=LINE_WAIT_S)
            except queue.Empty:
                continue
            assert line is not EOF, f"the loop's output ended during the hold: {said()}"
            assert line.startswith("ROOM "), (line, said())
            room_at = at
        assert room_at - at_limit >= HOLD_S - 1, f"the hold ended early: {room_at - at_limit} s"
        # Each kind's windows: with every one at most GAP_MAX_S and the hold at least
        # HOLD_S - 1, each kind was seen at least twice inside the hold.
        for kind, times in seen.items():
            windows = unseen(at_limit, room_at, times)
            took = [round(end - start, 1) for start, end in times]
            assert max(windows) <= GAP_MAX_S, (
                f"{kind} went unseen for more than {GAP_MAX_S} s of the hold: windows {windows}"
                f" s; each observation took {took} s")

        # The loop is killed: its whole process group, from a second exec as bp.
        kill = stack.exec(SERVICE, ["python3", "-I", "-c", KILL_GROUP, str(report["pgid"])],
                          user=BP, timeout_s=60)
        assert kill.returncode == 0, kill.stdout + kill.stderr
        assert proc.wait(timeout=60) == 137, (proc.returncode, said())
    finally:
        # On a failure path, try to end the loop inside the container too, then the host's
        # client. The exec cannot enter while the container is at its limit; the loop then
        # ends by itself after its hold and WAIT_S.
        if report is not None and proc.poll() != 137:
            try:
                stack.exec(SERVICE, ["python3", "-I", "-c", KILL_GROUP, str(report["pgid"])],
                           user=BP, timeout_s=20)
            except subprocess.TimeoutExpired:
                pass
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=30)
        reader.join(timeout=10)
        errors.close()
    rest = []
    while not lines.empty():
        _, line = lines.get()
        if line is not EOF:
            rest.append(line)
    assert "UNKILLED" not in rest, rest

    # Its processes are gone (docker-init reaps the orphans), and the cgroup is back to the
    # container's own tasks.
    deadline = time.monotonic() + 30
    while True:
        gone = stack.exec(SERVICE, ["python3", "-I", "-c", GROUP_LEFT, str(report["pgid"])],
                          user=BP, timeout_s=60)
        assert gone.returncode == 0, gone.stdout + gone.stderr
        state = json.loads(gone.stdout)
        if not state["left"] and int(state["pids_current"]) <= BASELINE_MAX:
            break
        assert time.monotonic() < deadline, f"left after the kill: {state}"
        time.sleep(1)

    # After the loop: the same answers, the whole stack healthy again (the terminal amber
    # "not installed" from its own gateway, as before), and no container restarted.
    assert others_up(stack, config) == []
    stack.wait_healthy(timeout_s=180, setup=False)
    assert started(names) == before
