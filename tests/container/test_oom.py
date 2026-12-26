"""Task 2.11 (Review Focus 4; plan Revision 8): an OOM-killed service is reported, not hidden.

"Docker has too little memory and a service is OOM-killed. The supervisor must not hide a crash
loop: the light turns red with 'out of memory'." Each service container's gateway reads the
container's own cgroup v2 memory.events (no Docker socket): a child that dies by SIGKILL while
oom_kill rose in its run is "out of memory" in /healthz/services, and so on its light on the
System page (the home app's /healthz names the light only, Milestone 3). `bp status` is Task
8.2's ("prints every light"); until then the light is the status text, and these tests read it
where `bp status` will.

The memory limit is set only on this test's stack, on the target's own container, by an
override passed to the harness (compose.test.yaml is shared by every test stack). Swap is
limited to the same value (memswap_limit), so the kernel kills instead of swapping.

Two variants (both retry a kernel race on a fresh stack, below):
- test_oom_killed_service_reported: the limit is well below what the service needs to start
  and above what the gateway and a Docker health check need together, so the service itself
  is killed during every start (a crash loop), by its own allocations. The child sets its own
  oom_score_adj 1000 above the gateway's before its run starts, so the child, not the gateway,
  is the kernel's choice whatever its size (with 500, written by the gateway after the start, train
  2c's first suite on 2026-11-20 saw the gateway taken once). Each data/check is started the
  same way, and Docker's health check raises its own score to 1000 first, so neither sits at
  the gateway's score beside it. Measured on Docker Desktop (cgroup v2,
  private cgroup namespace, :dev-t211): the gateway's RSS is 27 MB, event-router's 65 MB
  (45 MB anonymous). At 48m, 12 kills in two 60 s runs, every one event-router's (kernel
  log: oom_score_adj 500), the gateway never, RestartCount 0. At 64m, where event-router
  just fits, Docker's health-check exec tipped the container over and the kernel killed
  event-router, then the gateway 0.2 ms later, then the exec (3 runs of 3): a limit that
  barely fits is not deterministic, so this test does not use one.
- test_oom_kill_of_another_process_is_a_note: the service runs within its limit; first the
  scores are read: Docker's init (PID 1) and the gateway at the container's base score, the
  gateway's children (the service, a data/check) and a running Docker health check at 1000.
  Then a process exec'd into the container raises its own oom_score_adj to 1000 (allowed
  without a capability) and allocates until the kernel kills it. The service survives: its
  light stays green and carries the note with the count, so the kill is visible. The kernel
  can take a second victim in the same episode (train 7, 2026-11-22: two kills 2.2 ms apart,
  the second the service; F-OOM): every attempt's report is checked for what it counts
  (oom_outcome.py), and the scenario runs again on a fresh stack, up to NOTE_ATTEMPTS times,
  until one kill is the only one. Each attempt that is not is a warning in the run's log.
No allocation endpoint is shipped in the image: the allocator is the test's own exec.
"""

from __future__ import annotations

import html
import json
import re
import subprocess
import time
import warnings
from contextlib import contextmanager
from pathlib import Path

import pytest

from compose_harness import HarnessError
from oom_outcome import ISO, check_note_outcome, check_restarts, note_pattern

pytestmark = pytest.mark.container

# The plan's example is metrics-engine, which arrives with Task 2.5; event-router is the one
# service container on this branch. One constant, so the target moves in one line.
SERVICE = "event-router"
# Measured on the -python-services image (docs/plan.md, Task 2.11 "As built"): the gateway
# and a health check fit in START_LIMIT, the service cannot start in it, and runs in NOTE_LIMIT.
START_LIMIT = "48m"
NOTE_LIMIT = "256m"
PYTHON = "/usr/bin/python3"
ALLOCATE = ("open('/proc/self/oom_score_adj', 'w').write('1000')\n"
            "chunks = []\n"
            "while True:\n"
            "    chunks.append(bytearray(16 << 20))\n")
SERVICES_FROM_FRONT = ("import http.client as h; c = h.HTTPConnection('" + SERVICE + "', 8099, "
                       "timeout=10); c.request('GET', '/healthz/services'); r = c.getresponse(); "
                       "print(r.status); print(r.read().decode())")
# One kill is the claim; a second victim in the same OOM episode is retried on a fresh stack.
NOTE_ATTEMPTS = 3
# The same race can take the gateway right after the service (oom_outcome.py). One crash loop
# has several kills, so several chances for it: 2 of 5 runs on the worst runner seen.
KILLED_ATTEMPTS = 5
# Every process's oom_score_adj in the container, read from /proc by an exec'd scan (its own
# pid left out): PID 1, the gateway (PID 1's child whose argv holds the gateway's path), the
# gateway's children, and the Python that Docker's health check runs (python3 run-bounded,
# then stack-gateway-check), waited for up to 30 s (it runs every 10 s). The health check's
# sh itself and a child still in the scoring wrapper's sh, or not yet past the fork (it
# still has the gateway's argv), are left out: each writes its score as its first step, so
# a scan can catch it a moment before (review oom-gateway, round 1 LOW 1-2, round 2 LOW 3).
# Prints one JSON line.
SCORES = r'''
import json, os, time
me = os.getpid()
GATEWAY = "/opt/bp/libexec/stack-gateway"
def rows():
    for name in os.listdir("/proc"):
        if not name.isdigit() or int(name) == me:
            continue
        try:
            with open(f"/proc/{name}/cmdline", "rb") as f:
                argv = f.read().decode("utf-8", "replace").split("\0")
            with open(f"/proc/{name}/oom_score_adj") as f:
                adj = int(f.read())
            with open(f"/proc/{name}/stat") as f:
                ppid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        yield int(name), ppid, adj, argv
def scoring(argv):
    return argv[:2] == ["/bin/sh", "-c"] and len(argv) > 2 and "oom_score_adj" in argv[2]
checks = []
deadline = time.monotonic() + 30
while time.monotonic() < deadline and not checks:
    checks = [adj for _, _, adj, argv in rows()
              if any(a.endswith(("/run-bounded", "/stack-gateway-check")) for a in argv)]
    time.sleep(0.005)
table = list(rows())
gateway = [(pid, adj) for pid, ppid, adj, argv in table if ppid == 1 and GATEWAY in argv]
pid1 = [adj for pid, _, adj, _ in table if pid == 1]
gw_pid = gateway[0][0] if len(gateway) == 1 else None
print(json.dumps({"pid1": pid1, "gateway": [adj for _, adj in gateway],
                  "children": sorted({adj for _, ppid, adj, argv in table
                                      if ppid == gw_pid and not scoring(argv)
                                      and GATEWAY not in argv}),
                  "checks": sorted(set(checks))}))
'''


def memory_override(tmp_path: Path, limit: str) -> Path:
    """A compose override (JSON is YAML) that limits only SERVICE's container, swap included."""
    path = tmp_path / "compose.oom.yaml"
    # metrics-engine and agent-economics wait for a healthy event-router (compose.yaml). With
    # SERVICE unable to start, `up` would fail on that wait before the test sees anything, so
    # here they wait only for SERVICE's container to have started. Nothing else changes.
    path.write_text(json.dumps({"services": {
        SERVICE: {"mem_limit": limit, "memswap_limit": limit},
        **{waiting: {"depends_on": {SERVICE: {"condition": "service_started"}}}
           for waiting in ("metrics-engine", "agent-economics")}}}))
    return path


def services_report(stack) -> tuple[int, dict]:
    proc = stack.exec("front", ["python3", "-I", "-c", SERVICES_FROM_FRONT])
    assert proc.returncode == 0, proc.stderr
    status, body = proc.stdout.split("\n", 1)
    return int(status), json.loads(body)


def inspect(stack, fmt: str) -> str:
    rows = [r for r in stack.ps() if r.get("Service") == SERVICE]
    assert len(rows) == 1, rows
    proc = subprocess.run(["docker", "inspect", "--format", fmt, rows[0]["Name"]],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


LIGHT = re.compile(r'<li class="light" data-light="' + re.escape(SERVICE)
                   + r'" data-state="([a-z]+)">(.*?)</li>', re.S)
REASON = re.compile(r'<span class="reason">([^<]*)</span>')


def light_line(stack) -> str:
    """SERVICE's light on the System page ("<state>: <reason>"), or "". Since Milestone 3
    /healthz is one line of names only (open call 10); the reason is on the page."""
    try:
        status, page = stack.http("/system")
    except HarnessError:
        return ""
    m = LIGHT.search(page) if status == 200 else None
    reason = REASON.search(m.group(2)) if m else None
    return f"{m.group(1)}: {html.unescape(reason.group(1))}" if reason else ""


def sign_in(stack, deadline: float) -> None:
    """The System page is behind setup and sign-in (Tasks 3.1 and 3.2). This stack never
    turns /healthz 200 (SERVICE cannot start), so wait_healthy cannot do it: seed the admin
    record, then sign in once first start is done and the login form answers."""
    stack.complete_setup()
    while True:
        try:
            stack.login()
            return
        except HarnessError as exc:
            assert time.monotonic() < deadline, f"could not sign in: {exc}"
            time.sleep(2)


@contextmanager
def container_ends(path: Path):
    """Docker's "die" events of SERVICE's containers, from before the stack exists: yields a
    function that gives the exit codes of one project's. Docker keeps only the last few hundred
    events, and the health checks of a whole stack fill that quickly, so they are read live."""
    with path.open("w") as out:
        proc = subprocess.Popen(
            ["docker", "events", "--since", str(int(time.time())), "--filter", "type=container",
             "--filter", "event=die", "--filter", f"label=com.docker.compose.service={SERVICE}",
             "--format", '{{index .Actor.Attributes "com.docker.compose.project"}} '
                         "{{.Actor.Attributes.exitCode}}"],
            stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)

    def ends(project: str) -> list[int]:
        assert proc.poll() is None, f"docker events ended: {path.read_text()[-500:]}"
        rows = [line.split() for line in path.read_text().splitlines()]
        return [int(row[1]) for row in rows if len(row) == 2 and row[0] == project]

    try:
        yield ends
    finally:
        proc.terminate()
        proc.wait(timeout=30)


def killed_attempt(stack_factory, tmp_path: Path, attempt: int) -> tuple[object, str]:
    """One run of the crash loop on a fresh stack. Whatever the kernel took, the light and the
    report must say "out of memory". Returns the stack and check_restarts' outcome."""
    with container_ends(tmp_path / f"ends.{attempt}") as ends:
        stack = stack_factory(extra_files=[memory_override(tmp_path, START_LIMIT)])
        deadline = time.monotonic() + 300
        sign_in(stack, deadline)
        line = ""
        while not re.match(rf"red: {SERVICE}: not running: out of memory \(", line):
            assert time.monotonic() < deadline, (
                f"the {SERVICE} light never read down with out of memory; last: {line!r}\n"
                f"{stack.logs(SERVICE)[-3000:]}")
            time.sleep(2)
            line = light_line(stack)
        # The gateway's own report, as front reads it: red while down, the last exit, the count.
        # A gateway that Docker is starting again does not answer, or has seen no exit yet.
        deadline = time.monotonic() + 120
        report, unanswered = None, ""
        while True:
            try:
                status, report = services_report(stack)
                entry = report["services"][0]
                if entry["state"] == "red" and entry["last_exit"]:
                    break
            except AssertionError as exc:
                report = unanswered = f"no answer: {exc}"
            assert time.monotonic() < deadline, report
            time.sleep(1)
        assert status == 503 and entry["name"] == SERVICE, report
        assert entry["last_exit"].startswith("out of memory ("), entry
        oom = entry["oom"]
        assert oom["counter"] == "/sys/fs/cgroup/memory.events" and oom["unknown"] is None, oom
        assert oom["service_kills"] >= 1 and oom["kills"] >= oom["service_kills"], oom
        assert re.fullmatch(ISO, oom["last_at"]), oom
        assert f"stack-gateway: {SERVICE} out of memory (" in stack.logs(SERVICE)
        running, page = inspect(stack, "{{.State.Running}}"), stack.http("/system")[1]
        # Read last, so that a kill during the reads above counts too.
        outcome = check_restarts(int(inspect(stack, "{{.RestartCount}}")), ends(stack.project),
                                 unanswered)
        if outcome == "single":
            assert running == "true"
            assert "out of memory" in page
        return stack, outcome


def test_oom_killed_service_reported(stack_factory, tmp_path):
    # The claim: Docker never restarted the container, so the gateway was not the victim.
    for attempt in range(1, KILLED_ATTEMPTS + 1):
        stack, outcome = killed_attempt(stack_factory, tmp_path, attempt)
        if outcome == "single":
            break
        warnings.warn(f"OOM report: attempt {attempt}: the container itself ended by SIGKILL (137; "
                      "who sent it is not checked), so run again on a fresh stack")
        down = stack.down()
        assert down.returncode == 0, f"down before the next attempt: {down.stderr.strip()}"
    else:
        pytest.fail(f"the container ended by SIGKILL in each of {KILLED_ATTEMPTS} attempts")


def note_attempt(stack_factory, tmp_path: Path) -> tuple[object, str, dict]:
    """One run of the note scenario on a fresh stack: the scores, the allocator's kill, then
    the gateway's report once the note is there. Returns the stack, the outcome
    ("single"/"multi", oom_outcome.check_note_outcome) and the entry."""
    stack = stack_factory(extra_files=[memory_override(tmp_path, NOTE_LIMIT)])
    stack.wait_healthy()
    started = inspect(stack, "{{.State.StartedAt}}")
    # The gateway and Docker's init stay at the base score (as does any docker exec, this
    # scan's included), nothing lowers a score, and the gateway's children and the health
    # check's Python are at 1000.
    proc = stack.exec(SERVICE, [PYTHON, "-I", "-c", SCORES], timeout_s=60)
    assert proc.returncode == 0, proc.stderr[-500:]
    scores = json.loads(proc.stdout.strip().splitlines()[-1])
    assert len(scores["pid1"]) == 1 and len(scores["gateway"]) == 1, scores
    assert scores["pid1"] == scores["gateway"] and scores["gateway"][0] < 1000, scores
    assert scores["children"] == [1000] and scores["checks"] == [1000], scores
    proc = stack.exec(SERVICE, [PYTHON, "-I", "-c", ALLOCATE], timeout_s=120)
    assert proc.returncode == 137, (proc.returncode, proc.stderr[-500:])
    deadline = time.monotonic() + 30
    while True:
        status, report = services_report(stack)
        entry = report["services"][0]
        if "note: out of memory" in entry["reason"]:
            break
        assert time.monotonic() < deadline, report
        time.sleep(1)
    outcome = check_note_outcome(SERVICE, status, entry)
    if outcome == "single":
        # A kill counted after that read (a late second victim) must not pass as one: read
        # again once the gateway has polled memory.events (OOM_POLL_S 1 s) and settled
        # (OOM_SETTLE_S 0.25 s), and require the same report (review oomnote round 1, LOW 2).
        time.sleep(3)
        again_status, report = services_report(stack)
        again = report["services"][0]
        if check_note_outcome(SERVICE, again_status, again) != "single":
            outcome, entry = "multi", again
        else:
            keys = ("state", "restarts", "last_exit")
            assert ({k: again[k] for k in keys}, again["oom"]["kills"],
                    again["oom"]["service_kills"]) == ({k: entry[k] for k in keys},
                                                      entry["oom"]["kills"],
                                                      entry["oom"]["service_kills"]), (
                entry, again)
    # Whatever the kernel took, the gateway was not among it: the container never restarted.
    assert inspect(stack, "{{.State.StartedAt}}") == started, "the container restarted"
    assert inspect(stack, "{{.RestartCount}}") == "0"
    return stack, outcome, entry


def test_oom_kill_of_another_process_is_a_note(stack_factory, tmp_path):
    seen = []
    for attempt in range(1, NOTE_ATTEMPTS + 1):
        stack, outcome, entry = note_attempt(stack_factory, tmp_path)
        oom = entry["oom"]
        seen.append(f"attempt {attempt}: {outcome}, kills {oom['kills']}, service_kills "
                    f"{oom['service_kills']}, {entry['state']}: {entry['reason']}")
        if outcome == "single":
            break
        warnings.warn(f"OOM note: more than one victim, so run again on a fresh stack: "
                      f"{seen[-1]}")
        down = stack.down()
        assert down.returncode == 0, f"down before the next attempt: {down.stderr.strip()}"
    else:
        pytest.fail(f"no attempt of {NOTE_ATTEMPTS} had the allocator as the only victim:\n"
                    + "\n".join(seen))
    if attempt > 1:
        warnings.warn(f"OOM note passed on attempt {attempt}: " + " | ".join(seen))
    # The claim itself, as before the retry: one kill, not the service's, the service green.
    assert (entry["state"], entry["restarts"], entry["last_exit"]) == ("green", 0, None), entry
    assert re.search(note_pattern(1, 0), entry["reason"]), entry
    assert (entry["oom"]["kills"], entry["oom"]["service_kills"]) == (1, 0), entry
    stack.wait_healthy(timeout_s=60)
