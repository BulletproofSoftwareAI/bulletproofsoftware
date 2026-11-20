"""Process limits (owner ruling 2026-11-20, "Limit workspace + claude-install"): compose gives the
terminal (workspace) pids_limit 2048 and the installer (claude-install) 512, and no other
service one. The offline half is tests/unit/test_compose_config.py (pids_limit_violations, rule
"pids", and its mutants). A test stack scales claude-install to 0 (compose.test.yaml), so the
terminal's limit is the one exercised here.

The loop runs as bp (uid 7400), the terminal's user and so the agent's, through `docker compose
exec`: an exec'd process is in the container's pids cgroup. It forks children that exec
`sleep` until fork fails. While the container is at its limit no `docker exec` can enter it
(runc needs a task too), so the loop itself frees a few slots after the hold, and the test then
kills the loop's whole process group from a second exec.

The pids files are the container's own cgroup's (PIDS_DIR): cgroup v2 (cgroup.controllers at
/sys/fs/cgroup), the path of /proc/self/cgroup's "0::" line, and its pids.max under
/sys/fs/cgroup, else /sys/fs/cgroup/pids.max itself (a private cgroup namespace). The test first
fails, naming what it looked for, when there is none.

The hold's checks are timed: no part of the hold goes unchecked longer than GAP_MAX_S (12 s),
and at least MIN_CHECKS checks fall in it. One check (/healthz, then `docker compose ps`) is
timed before the loop starts; a stack too slow for that bound fails at once with that reason,
and the bound is never widened.

Every step is bounded: the loop forks for at most FORK_S and to at most CAP children, holds for
HOLD_S, then waits at most WAIT_S for the test's kill before it kills its own children and exits
3; each child's sleep ends on its own (SLEEP_S); the host side waits for each line with a
timeout and, on a failure path, kills the loop's group inside the container, then its docker
client. The stack is torn down by the fixture.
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
# /healthz's timeout in a check: the harness default (Stack.http).
HTTP_S = 10
# Between checks the test waits up to LINE_WAIT_S for the loop's next line.
LINE_WAIT_S = 3
# The longest the hold may go unchecked (from the LIMIT line to the first check, between two
# checks, from the last check to the ROOM line): GAP_MAX_S, never more (round 2's bound, 40%
# of the hold). One check is timed before the loop starts; a stack whose check needs more than
# that (3 times the check plus the line wait) fails early as too slow to prove the hold, and the
# window is never widened. At least MIN_CHECKS checks fall in the hold.
GAP_MAX_S = 12
MIN_CHECKS = -(-HOLD_S // GAP_MAX_S) + 1


def needed_gap(check_s: float) -> float:
    return 3 * check_s + LINE_WAIT_S


SLEEP_S = FORK_S + HOLD_S + WAIT_S + 60

# The container's own cgroup directory for the pids files, or None and what was looked for.
PIDS_DIR = r"""
def pids_dir():
    root = "/sys/fs/cgroup"
    if not os.path.isfile(root + "/cgroup.controllers"):
        return None, f"no {root}/cgroup.controllers (not cgroup v2)"
    path = None
    with open("/proc/self/cgroup") as f:
        for line in f:
            if line.startswith("0::"):
                path = line[3:].strip()
    if path is None:
        return None, "no 0:: line in /proc/self/cgroup"
    own = root + path.rstrip("/")
    for d in (own, root):
        if os.path.isfile(d + "/pids.max"):
            return d, None
    return None, f"neither {own}/pids.max nor {root}/pids.max exists (0::{path})"
"""

# argv: hold_s wait_s room cap sleep_s. Prints "LIMIT <json>" when fork fails (or CAP is
# reached), "ROOM <json>" after freeing ROOM slots, and "UNKILLED" if the test never killed it;
# "ERROR <why>" at once, before any fork, when it cannot find the pids files.
LOOP = r"""
import errno, json, os, signal, sys, time
""" + PIDS_DIR + r"""
try:
    PIDS, why = pids_dir()
except Exception as e:
    PIDS, why = None, f"pids_dir failed: {type(e).__name__}: {e}"
if PIDS is None:
    print("ERROR " + why, flush=True)
    sys.exit(5)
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

def cgroup(name):
    if PIDS is None:
        return None
    try:
        with open(PIDS + "/" + name) as f:
            return f.read().strip()
    except OSError:
        return None

children, failure = [], None
deadline = time.monotonic() + FORK_S
while len(children) < cap and time.monotonic() < deadline:
    try:
        pid = os.fork()
    except OSError as e:
        failure = e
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
    "pids_current": cgroup("pids.current"), "pgid": os.getpgrp()}),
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
GROUP_LEFT = r"""
import json, os, sys
""" + PIDS_DIR + r"""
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
pids, why = pids_dir()
current = open(pids + "/pids.current").read().strip() if pids else None
print(json.dumps({"left": left, "pids_current": current, "why": why}))
"""

# The pre-check: the directory the loop and GROUP_LEFT read, or why there is none.
PIDS_FOUND = "import json, os\n" + PIDS_DIR + (
    "\nd, why = pids_dir()\nprint(json.dumps({'dir': d, 'why': why}))")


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


def others_up(stack, config: dict) -> list[str]:
    """What is wrong with /healthz and every service but the terminal, which the loop may
    turn red; the terminal's container must still be running."""
    problems = []
    status, body = stack.http("/healthz", timeout_s=HTTP_S)
    wrong = healthz_problem(config, status, body)
    if wrong is not None:
        problems.append(f"/healthz: {wrong}")
    rows = stack.ps()
    others = {**config, "services": {n: s for n, s in config["services"].items() if n != SERVICE}}
    problems += stack_problems(others, [r for r in rows if r.get("Service") != SERVICE])
    terminal = [r.get("State") for r in rows if r.get("Service") == SERVICE]
    if terminal != ["running"]:
        problems.append(f"{SERVICE}: states {terminal}, expected one running container")
    return problems


def next_line(lines: queue.Queue, timeout_s: float) -> str:
    try:
        return lines.get(timeout=timeout_s)
    except queue.Empty:
        raise AssertionError(f"the loop printed nothing within {timeout_s}s") from None


def test_fork_loop_in_the_terminal_stops_at_the_limit(stack):
    """A fork loop run as bp in workspace stops at pids_limit 2048 (pids.max), fork failing
    with EAGAIN ("Resource temporarily unavailable"); /healthz stays the healthy test stack's
    answer and every other service stays up, during the loop (the whole hold at the limit) and
    after it; the loop's process group is killed and none of its processes is left; nothing
    restarted, the terminal included, and the whole stack is healthy again."""
    stack.wait_healthy(setup=False)
    config = stack.config()
    assert config["services"][SERVICE]["pids_limit"] == LIMIT
    # The loop and the checks read the pids files of the container's own cgroup (PIDS_DIR).
    found = stack.exec(SERVICE, ["python3", "-I", "-c", PIDS_FOUND], user=BP, timeout_s=60)
    assert found.returncode == 0, found.stdout + found.stderr
    where = json.loads(found.stdout)
    assert where["dir"] is not None, (
        "this test needs cgroup v2 with the pids controller in the workspace container: it "
        "looked for /sys/fs/cgroup/cgroup.controllers, the 0:: line of /proc/self/cgroup, and "
        f"pids.max in that cgroup's directory or at /sys/fs/cgroup: {where['why']}")
    # One check, timed before the loop starts: the hold's gap limit follows from it.
    started_check = time.monotonic()
    assert others_up(stack, config) == []
    check_s = time.monotonic() - started_check
    assert needed_gap(check_s) <= GAP_MAX_S, (
        f"stack too slow to prove the hold: one check took {check_s:.1f} s, so it needs "
        f"windows of {needed_gap(check_s):.1f} s, more than the {GAP_MAX_S} s allowed")
    allowed = GAP_MAX_S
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
        for line in proc.stdout:
            lines.put(line.rstrip("\n"))
        lines.put(None)  # the loop's output ended: the host stops waiting at once

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    report = None
    try:
        line = next_line(lines, FORK_S + 60)
        at_limit = time.monotonic()
        assert line is not None, f"the loop ended without a LIMIT line: {said()}"
        assert not line.startswith("ERROR "), (line, said())
        assert line.startswith("LIMIT "), (line, said())
        report = json.loads(line[len("LIMIT "):])
        assert report["errno"] == "EAGAIN", report
        assert report["message"] == "Resource temporarily unavailable", report
        assert report["pids_max"] == str(LIMIT), report
        assert LIMIT - BASELINE_MAX <= report["forked"] < LIMIT, report

        # During the loop: the container stays at its limit for HOLD_S, and every part of the
        # hold is checked: no window longer than GAP_MAX_S goes without a passing check.
        checked, took = [at_limit], []
        room = None
        while room is None:
            begun = time.monotonic()
            problems = others_up(stack, config)
            assert problems == [], f"during the loop: {problems}"
            checked.append(time.monotonic())
            took.append(round(checked[-1] - begun, 1))
            try:
                room = lines.get(timeout=LINE_WAIT_S)
            except queue.Empty:
                pass
        checked.append(time.monotonic())
        gaps = [round(b - a, 1) for a, b in zip(checked, checked[1:])]
        timing = (f"gaps {gaps} s, each check took {took} s, allowed {allowed} s, at least "
                  f"{MIN_CHECKS} checks (the check before the loop took {check_s:.1f} s)")
        assert checked[-1] - at_limit >= HOLD_S - 1, f"the hold ended early: {timing}"
        assert len(took) >= MIN_CHECKS, f"too few checks in the hold: {timing}"
        assert max(gaps) <= allowed, f"a part of the hold went unchecked: {timing}"
        assert room is not None, f"the loop ended without a ROOM line: {said()}"
        assert room.startswith("ROOM "), room

        # The loop is killed: its whole process group, from a second exec as bp.
        kill = stack.exec(SERVICE, ["python3", "-I", "-c", KILL_GROUP, str(report["pgid"])],
                          user=BP, timeout_s=60)
        assert kill.returncode == 0, kill.stdout + kill.stderr
        assert proc.wait(timeout=60) == 137, (proc.returncode, said())
    finally:
        # On a failure path, end the loop inside the container too (it would otherwise hold
        # the workspace at its limit until its own timer), then the host's client.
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
        rest.append(lines.get())
    assert "UNKILLED" not in rest, rest

    # Its processes are gone (docker-init reaps the orphans), and the cgroup is back to the
    # container's own tasks.
    deadline = time.monotonic() + 30
    while True:
        gone = stack.exec(SERVICE, ["python3", "-I", "-c", GROUP_LEFT, str(report["pgid"])],
                          user=BP, timeout_s=60)
        assert gone.returncode == 0, gone.stdout + gone.stderr
        state = json.loads(gone.stdout)
        assert state["pids_current"] is not None, state
        if not state["left"] and int(state["pids_current"]) <= BASELINE_MAX:
            break
        assert time.monotonic() < deadline, f"left after the kill: {state}"
        time.sleep(1)

    # After the loop: the same answers, the whole stack healthy again (the terminal amber
    # "not installed" from its own gateway, as before), and no container restarted.
    assert others_up(stack, config) == []
    stack.wait_healthy(timeout_s=180, setup=False)
    assert started(names) == before
