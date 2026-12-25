"""What the two tests in test_oom.py accept, as pure functions, so a unit test can hand them wrong
reports (tests/unit/test_oom_outcome.py). check_note_outcome is for
test_oom_kill_of_another_process_is_a_note, check_restarts for test_oom_killed_service_reported.

The test's allocator raises its own oom_score_adj to 1000 and is killed (exit 137). Usually
that is the only kill. But the kernel can take a second victim in the same episode
(mm/oom_kill.c, v7.0, oom_evaluate_task: a victim whose mm is already MMF_OOM_SKIP is skipped,
and the next-highest is chosen while its pages are still charged to the cgroup). The next at
1000 is the service, its checks or the health check's Python; the gateway, at the base score,
is below them all (docs/plan.md Task 2.11, "The gateway as the victim"). Train 7's suite saw
two kills 2.2 ms apart (F-OOM, 2026-11-22). The plan promises the gateway's survival and a
correct report, not a single victim, so:

- one kill ("single"): the service survived: 200, green, no restart, no last exit, and the
  note "1 time ..., 0 of them the service". This is the claim the test exists for.
- more than one ("multi"): the counts must still be right, and the note must carry them. If
  none of them was counted as the service's, the state is NOT checked: a correct gateway can
  be red then (a data/check killed for memory is red, "the check's kill, not the service's";
  the service caught between its SIGKILL and its last exit; or the service killed while a
  check's claim covered the rise, so its exit is a plain SIGKILL; review oomnote round 1,
  MEDIUM 1), and the attempt is retried whatever its state. If the service was counted:
  its last exit is "out of memory (" (stack-gateway sets the count and the exit in one step,
  exit_reason), the note names how many were the service, and the state follows the
  gateway's restart cycle: red and 503 while down (reason "<svc>: not running: out of
  memory (" ...), amber and 503 while the new run settles, green and 200 only after a
  restart (restarts >= 1).

check_note_outcome raises AssertionError on any report that is wrong for its own kill count,
and otherwise returns "single" or "multi". Only "single" passes the container test; "multi"
is logged and the scenario runs again on a fresh stack.

check_restarts tells the same kernel race in the other test (amd64 run of 2026-12-24, then 2 of 20
repeats, with the kernel's log): the service is killed for memory and, 1 to 4 ms later, before its
pages are given back, a process that is not scored up (runc for Docker's health check, or the
gateway itself) asks for a page. The service is already marked, so only the gateway is left to
choose. Its container ends with 137 and Docker starts it again. Only when each of Docker's "die"
events for the container is a 137 is it "gateway", which runs again on a fresh stack; a restart with
any other exit code, or one without an event, fails. A 137 says SIGKILL, not who sent it or why: a
gateway that only sometimes outgrows the limit by itself would be repeated too. One that always does
fails, because every attempt ends that way.
"""

from __future__ import annotations

import re

ISO = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"


def check_restarts(restart_count: int, exit_codes: list[int], unanswered: str = "") -> str:
    """"single" if the container never ended (the claim), "gateway" if each of its ends was a
    SIGKILL (137); AssertionError for any other end or for a restart no event explains.
    A count one behind the events is a container that is just being started again.
    unanswered is the last report read that failed: only a restart excuses one."""
    if restart_count == 0 and not exit_codes:
        assert not unanswered, f"the gateway never restarted, but did not answer: {unanswered}"
        return "single"
    seen = f"RestartCount {restart_count}, exit codes {exit_codes}"
    assert exit_codes, f"the container restarted, and no event says why: {seen}"
    assert set(exit_codes) == {137}, f"the container ended other than by SIGKILL: {seen}"
    assert len(exit_codes) - 1 <= restart_count <= len(exit_codes), seen
    return "gateway"


def note_pattern(kills: int, service_kills: int) -> str:
    """The note the gateway appends to the reason after any rise (stack-gateway oom_report)."""
    times = "time" if kills == 1 else "times"
    return (rf"; note: out of memory {kills} {times} since the gateway started, "
            rf"{service_kills} of them the service; last {ISO}$")


def check_note_outcome(service: str, status: int, entry: dict) -> str:
    """Validate one attempt's /healthz/services entry after the allocator's kill (see the
    module docstring). Returns "single" or "multi"; raises AssertionError if the report is
    wrong for the kills it counts."""
    assert entry.get("name") == service, entry
    oom = entry.get("oom")
    assert isinstance(oom, dict), entry
    kills, service_kills = oom.get("kills"), oom.get("service_kills")
    assert isinstance(kills, int) and isinstance(service_kills, int), oom
    # The allocator's own kill is one of them (it exited 137), so at least one kill is not
    # the service's.
    assert kills >= 1 and 0 <= service_kills <= kills - 1, oom
    reason = entry.get("reason", "")
    assert re.search(note_pattern(kills, service_kills), reason), entry
    state, restarts, last_exit = entry.get("state"), entry.get("restarts"), entry.get("last_exit")
    if kills == 1:
        # The claim: the allocator was the only victim, so the service is green, never
        # restarted, nothing exited.
        assert (status, state, restarts, last_exit) == (200, "green", 0, None), entry
        return "single"
    if service_kills == 0:
        # More than one kill, none counted as the service's: retried whatever the state.
        return "multi"
    # The service was one of the victims: it must be reported, never hidden.
    assert isinstance(last_exit, str) and last_exit.startswith("out of memory ("), entry
    if state == "red":
        assert status == 503, entry
        assert reason.startswith(f"{service}: not running: out of memory ("), entry
    elif state == "amber":
        assert status == 503 and isinstance(restarts, int) and restarts >= 1, entry
    elif state == "green":
        assert status == 200 and isinstance(restarts, int) and restarts >= 1, entry
    else:
        raise AssertionError(f"unknown state {state!r}: {entry}")
    return "multi"
