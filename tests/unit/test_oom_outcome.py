"""Offline negative controls for tests/container/oom_outcome.py, the checks behind the retries in
test_oom.py (F-OOM, 2026-11-22; the gateway's own kill, 2026-12-24): a report that is right for
its own kill count is "single" or "multi"; one that is wrong fails, so a retry can never turn a
wrong report into a pass. In the same way only a container that was killed runs again."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

HELPER = Path(__file__).resolve().parents[1] / "container" / "oom_outcome.py"
_spec = importlib.util.spec_from_file_location("oom_outcome_under_test", HELPER)
oom_outcome = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(oom_outcome)
check = oom_outcome.check_note_outcome

SVC = "event-router"
AT = "2026-11-23T03:10:01Z"
OOM_EXIT = "out of memory (killed by signal 9 (SIGKILL))"


def note(kills: int, service_kills: int) -> str:
    times = "time" if kills == 1 else "times"
    return (f"; note: out of memory {kills} {times} since the gateway started, "
            f"{service_kills} of them the service; last {AT}")


def entry(state: str, reason: str, kills: int, service_kills: int, restarts: int = 0,
          last_exit: str | None = None) -> dict:
    return {"name": SVC, "state": state, "reason": reason, "restarts": restarts,
            "last_exit": last_exit,
            "oom": {"counter": "/sys/fs/cgroup/memory.events", "unknown": None,
                    "kills": kills, "before_start": 0, "service_kills": service_kills,
                    "last_at": AT}}


GREEN_ONE = entry("green", f"{SVC}: ok" + note(1, 0), 1, 0)
DOWN = f"{SVC}: not running: {OOM_EXIT}; restarted 0 times; next start in 1 s"
# Train 7's report, as the gateway gave it (train7-container.log:73), with the note in full.
RED_TWO = entry("red", DOWN + note(2, 1), 2, 1, 0, OOM_EXIT)


@pytest.mark.parametrize("status, report, outcome", [
    (200, GREEN_ONE, "single"),
    (200, entry("green", f"{SVC}: ok" + note(2, 0), 2, 0), "multi"),
    # A data/check killed for memory beside the allocator: red, and not the service's kill
    # (review oomnote round 1, MEDIUM 1), retried, never failed.
    (503, entry("red", f"{SVC}: the check's kill, not the service's" + note(2, 0), 2, 0),
     "multi"),
    # The service between its SIGKILL and its last exit, or killed under a check's claim.
    (503, entry("red", f"{SVC}: not running: not started yet; restarted 0 times; next start "
                "in 1 s" + note(2, 0), 2, 0), "multi"),
    (503, entry("red", f"{SVC}: not running: killed by signal 9 (SIGKILL); restarted 0 times;"
                " next start in 1 s" + note(2, 0), 2, 0, 0, "killed by signal 9 (SIGKILL)"),
     "multi"),
    (503, RED_TWO, "multi"),
    (503, entry("amber", f"{SVC}: settling" + note(2, 1), 2, 1, 1, OOM_EXIT), "multi"),
    (200, entry("green", f"{SVC}: ok" + note(2, 1), 2, 1, 1, OOM_EXIT), "multi"),
])
def test_a_report_right_for_its_count_is_accepted(status, report, outcome):
    assert check(SVC, status, report) == outcome


WRONG = {
    # The service was killed but the report is green as if it never was.
    "green, service killed, never restarted": (
        200, entry("green", f"{SVC}: ok" + note(2, 1), 2, 1, 0, OOM_EXIT)),
    "green, service killed, no last exit": (
        200, entry("green", f"{SVC}: ok" + note(2, 1), 2, 1, 1, None)),
    # The note leaves out (or miscounts) the service's share.
    "note without 'of them the service'": (
        503, entry("red", DOWN + f"; note: out of memory 2 times since the gateway started; "
                   f"last {AT}", 2, 1, 0, OOM_EXIT)),
    "note says 0 of them, service_kills 1": (
        503, entry("red", DOWN + note(2, 0), 2, 1, 0, OOM_EXIT)),
    "note count differs from kills": (
        503, entry("red", DOWN + note(1, 1), 2, 1, 0, OOM_EXIT)),
    "no note at all": (503, entry("red", DOWN, 2, 1, 0, OOM_EXIT)),
    "two kills, none the service's, note missing": (503, entry("red", DOWN, 2, 0)),
    "two kills, note says one": (503, entry("red", DOWN + note(1, 0), 2, 0)),
    # Down, but the status or the reason hides it.
    "red with status 200": (200, RED_TWO),
    "red without 'not running: out of memory ('": (
        503, entry("red", f"{SVC}: not running: killed by signal 9 (SIGKILL); restarted 0 "
                   "times; next start in 1 s" + note(2, 1), 2, 1, 0, OOM_EXIT)),
    "service killed, last exit not out of memory": (
        503, entry("red", DOWN + note(2, 1), 2, 1, 0, "killed by signal 9 (SIGKILL)")),
    "amber with status 200": (
        200, entry("amber", f"{SVC}: settling" + note(2, 1), 2, 1, 1, OOM_EXIT)),
    # Counts that cannot be: every kill the service's (the allocator exited 137 too), none.
    "all kills the service's": (503, entry("red", DOWN + note(1, 1), 1, 1, 0, OOM_EXIT)),
    "both of two kills the service's": (503, entry("red", DOWN + note(2, 2), 2, 2, 0, OOM_EXIT)),
    "no kill counted": (200, entry("green", f"{SVC}: ok", 0, 0)),
    "kills unknown": (200, entry("green", f"{SVC}: ok" + note(1, 0), None, 0)),
    # The single-kill claim with a wrong state or status.
    "one kill, service survived, but amber": (
        503, entry("amber", f"{SVC}: settling" + note(1, 0), 1, 0)),
    "one kill, green, status 503": (503, GREEN_ONE),
    "one kill, green, restarted": (
        200, entry("green", f"{SVC}: ok" + note(1, 0), 1, 0, 1, None)),
    "another service's entry": (200, {**GREEN_ONE, "name": "metrics-engine"}),
    "unknown state": (503, entry("purple", DOWN + note(2, 1), 2, 1, 1, OOM_EXIT)),
}


@pytest.mark.parametrize("name", sorted(WRONG))
def test_a_wrong_report_fails(name):
    status, report = WRONG[name]
    with pytest.raises(AssertionError):
        check(SVC, status, report)


@pytest.mark.parametrize("count, codes, outcome", [
    (0, [], "single"),
    (1, [137], "gateway"),
    (2, [137, 137], "gateway"),
    # The event is there before Docker counts the restart.
    (0, [137], "gateway"),
    (1, [137, 137], "gateway"),
])
def test_only_a_killed_container_runs_again(count, codes, outcome):
    assert oom_outcome.check_restarts(count, codes) == outcome


@pytest.mark.parametrize("count, codes", [
    (1, []),            # a restart that no event explains
    (1, [1]),           # the gateway gave up by itself
    (1, [0]),
    (1, [143]),         # somebody stopped it
    (2, [137, 1]),      # one of two ends was not a kill
    (2, [137]),         # an end is missing
    (0, [137, 137]),
])
def test_any_other_restart_fails(count, codes):
    with pytest.raises(AssertionError):
        oom_outcome.check_restarts(count, codes)


def test_only_a_restart_excuses_a_failed_report_read():
    with pytest.raises(AssertionError, match="never restarted"):
        oom_outcome.check_restarts(0, [], "no answer: refused")
    assert oom_outcome.check_restarts(1, [137], "no answer: refused") == "gateway"
