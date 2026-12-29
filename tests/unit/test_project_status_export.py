"""The status page's part of the project-state exporter (docs/project-status-data.md):
``current.progress``, the tasks, decisions, releases and phases of the current run, and the
optional plan file /work/<project>/project-plan.json.

Offline, as tests/unit/test_project_state.py: the shipped script, run over tmp_path. Both
files are untrusted, so most of these tests are about what a hostile or broken file cannot do.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_project_state import (CONTROLS, FIXTURES, STATE, bounded, load,  # noqa: E402
                                put, strings)

PLAN = "project-plan.json"
WIDE = "\U0001F600" * 400
EMPTY = {"tasks": [], "tasks_total": 0, "partial": False, "decisions": [], "decisions_total": 0,
         "releases": [], "releases_total": 0, "phases": [], "ended": None, "plan": None,
         "unread": [],
         "problems": []}


@pytest.fixture(scope="module")
def ps():
    return load()


def put_plan(root: Path, folder: str, doc, mtime: float | None = None) -> Path:
    target = root / folder / PLAN
    target.write_bytes(doc if isinstance(doc, bytes) else json.dumps(doc).encode())
    if mtime is not None:
        os.utime(target, (mtime, mtime))
    return target


def plan(*tasks) -> dict:
    return {"schema": "bp-project-plan/1", "tasks": list(tasks)}


def progress(ps, tmp_path, doc, plan_doc=None) -> dict:
    put(tmp_path, "p", doc, mtime=1000)
    if plan_doc is not None:
        put_plan(tmp_path, "p", plan_doc, mtime=2000)
    return ps.scan(tmp_path)["current"]["progress"]


def by_name(progress: dict) -> dict:
    return {t["name"]: t for t in progress["tasks"]}


# --- old state files ---------------------------------------------------------------------


def test_a_state_without_the_new_fields_gives_empty_ones(ps, tmp_path):
    assert progress(ps, tmp_path, {"project_name": "p"}) == EMPTY


def test_the_rest_of_the_summary_is_what_it_was(ps, tmp_path):
    """The new block is one more key: every field an older dashboard reads is untouched, even
    when the new fields are out of form."""
    doc = json.loads((FIXTURES / STATE).read_text(encoding="utf-8"))
    before = ps.summarize(doc)
    doc["completed_tasks"][0]["estimate_hours"] = "many"
    doc["releases"], doc["decisions"] = 7, 7
    put(tmp_path, "p", doc, mtime=1000)
    put_plan(tmp_path, "p", b"{")
    out = ps.scan(tmp_path)
    cur = out["current"]
    assert out["schema"] == "bp-project-state/1" and cur["updated_at"] == 1000
    assert {k: cur[k] for k in before} == before
    assert set(cur) == set(before) | {"folder", "updated_at", "pause", "progress"}


@pytest.mark.parametrize("doc, over", [
    ({"workflow_complete": True}, "finished"), ({"workflow_status": "Completed"}, "finished"),
    ({"status": "cancelled"}, "stopped"), ({"workflow_status": "failed"}, "stopped"),
    ({"workflow_status": "stopped", "workflow_complete": True}, "stopped"),
    ({"current_phase": {"number": 7}, "current_step": {"status": "completed"}}, "finished"),
    ({"current_phase": "7", "current_step": {"status": "completed"}}, "finished"),
    ({"current_phase": {"number": 6}, "current_step": {"status": "completed"}}, None),
    ({"current_phase": {"number": 7}, "current_step": "7.1-release"}, None),
    ({"current_phase": True, "current_step": {"status": "completed"}}, None),
    ({"workflow_complete": "yes", "workflow_status": ["completed"]}, None),
    ({"workflow_status": "in_progress"}, None)])
def test_the_conductor_s_own_word_says_that_a_run_is_over(ps, tmp_path, doc, over):
    assert progress(ps, tmp_path, doc)["ended"] is over


def test_an_old_state_s_tasks_are_counted_without_estimates(ps, tmp_path):
    doc = json.loads((FIXTURES / STATE).read_text(encoding="utf-8"))
    out = progress(ps, tmp_path, doc)
    assert out["tasks_total"] == len(out["tasks"]) >= len(doc["completed_tasks"])
    assert not any("estimate_hours" in t or "area" in t for t in out["tasks"])
    assert out["partial"] is False and out["problems"] == []
    done = [t for t in out["tasks"] if t["state"] == "done"]
    assert len(done) >= len(doc["completed_tasks"])


# --- tasks of the state ------------------------------------------------------------------


def test_a_task_carries_the_new_fields(ps, tmp_path):
    out = progress(ps, tmp_path, {
        "task_queue": [{"step": 1, "name": "Pay", "agent": "a", "status": "blocked",
                        "area": "Payments", "estimate_hours": 5}],
        "completed_tasks": [{"name": "Sign in", "area": "Accounts", "estimate_hours": 2.5,
                             "started_at": "2026-12-01T08:00:00Z",
                             "completed_at": "2026-12-01T12:00:00+02:00"}],
        "blocked_tasks": [{"step": 1, "name": "Pay", "blocked_reason": "No keys",
                           "blocked_since": "2026-12-02", "waiting_for": "D-7"}]})
    assert out["tasks"] == [
        {"name": "Pay", "state": "blocked", "area": "Payments", "estimate_hours": 5,
         "blocked_reason": "No keys", "blocked_since": 1796169600, "waiting_for": "D-7"},
        {"name": "Sign in", "state": "done", "area": "Accounts", "estimate_hours": 2.5,
         "started_at": 1796112000, "completed_at": 1796119200}]


@pytest.mark.parametrize("status, state", [
    ("pending", "todo"), ("in_progress", "in_progress"), ("completed", "done"),
    ("blocked", "blocked"), ("failed", "failed"), ("partial", "in_progress"),
    ("skipped", "skipped"), ("completed_unvalidated", "in_progress"), ("In-Progress", "in_progress"),
    ("something else", "todo"), (None, "todo"), (7, "todo")])
def test_a_queue_status_is_one_of_six_states(ps, tmp_path, status, state):
    out = progress(ps, tmp_path, {"task_queue": [{"step": 1, "name": "t", "agent": "a",
                                                  "status": status}]})
    assert out["tasks"] == [{"name": "t", "state": state}]


def test_one_task_in_two_lists_is_one_task_in_its_furthest_state(ps, tmp_path):
    """The queue keeps an entry the conductor has also moved: it is counted once. By id, else
    by name, whatever the case; a plain string names either."""
    out = progress(ps, tmp_path, {
        "task_queue": [{"id": "T1", "description": "One", "status": "in_progress"},
                       {"id": "T2", "description": "Two", "status": "pending"},
                       {"step": 3, "name": "Three", "agent": "a", "status": "in_progress"},
                       {"id": "T4", "description": "Four", "status": "failed"}],
        "completed_tasks": ["t1", {"step": 3, "name": "THREE"}],
        "blocked_tasks": [{"step": 3, "name": "Three", "blocked_reason": "old"}, {"id": "T2"}],
        "failed_tasks": ["Four"]})
    assert [(t.get("id"), t["name"], t["state"]) for t in out["tasks"]] == [
        ("T1", "One", "done"), ("T2", "Two", "blocked"), (None, "Three", "done"),
        ("T4", "Four", "failed")]
    # A finished task no longer says why it was blocked.
    assert "blocked_reason" not in out["tasks"][2]
    assert out["partial"] is False and out["problems"] == []


def test_tasks_of_different_steps_are_never_one(ps, tmp_path):
    """"Code review" of step 2 is done, that of step 5 is not: 1 of 2, not 1 of 1."""
    out = progress(ps, tmp_path, {
        "task_queue": [{"step": 5, "name": "Code review", "agent": "a", "status": "pending"}],
        "completed_tasks": [{"step": 2, "name": "Code review"}]})
    assert out["tasks"] == [{"name": "Code review", "state": "todo"},
                            {"name": "Code review", "state": "done"}]
    assert out["tasks_total"] == 2 and out["partial"] is False and out["problems"] == []


def test_the_steps_of_one_list_and_of_the_plan_are_kept_apart(ps, tmp_path):
    out = progress(ps, tmp_path, {
        "completed_tasks": [{"step": 2, "name": "Tests"}, {"step": "4", "name": "tests"},
                            {"step": 4, "name": "Tests"}]},
        plan({"step": 4, "name": "Tests", "estimate_hours": 3},
             {"step": 6, "name": "Tests", "estimate_hours": 5}))
    assert [(t["state"], t.get("estimate_hours")) for t in out["tasks"]] == [
        ("done", None), ("done", 3), ("todo", 5)]
    assert out["partial"] is False and out["problems"] == []


@pytest.mark.parametrize("doc", [
    # One name, two states, and no id or step on both sides to say whether it is one task.
    {"task_queue": [{"step": 5, "name": "Review", "agent": "a", "status": "pending"}],
     "completed_tasks": ["Review"]},
    {"task_queue": ["Review"], "completed_tasks": ["Review"]},
    {"task_queue": [{"id": "a", "description": "Review", "status": "pending"}],
     "blocked_tasks": [{"step": 1, "name": "Review"}]},
    # Two tasks it could be.
    {"task_queue": [{"step": 2, "name": "Review", "agent": "a", "status": "completed"},
                    {"step": 5, "name": "Review", "agent": "a", "status": "pending"}],
     "completed_tasks": ["Review"]},
    {"completed_tasks": [{"id": "a", "name": "Review"}, {"id": "b", "name": "Review"}],
     "failed_tasks": ["Review"]}])
def test_a_match_that_only_a_name_makes_marks_the_summary_partial(ps, tmp_path, doc):
    out = progress(ps, tmp_path, doc)
    assert out["partial"] is True
    assert len(out["problems"]) == 1 and "by name alone" in out["problems"][0]


def test_a_plan_s_name_alone_is_enough_when_only_one_task_has_it(ps, tmp_path):
    """The plan's status is not used, so nothing is claimed; with two tasks of the name it is
    not known whose estimate it is."""
    one = {"completed_tasks": [{"step": 2, "name": "Review"}]}
    out = progress(ps, tmp_path, one, plan({"name": "review", "estimate_hours": 2}))
    assert out["tasks"] == [{"name": "Review", "state": "done", "estimate_hours": 2}]
    assert out["partial"] is False
    one["completed_tasks"].append({"step": 5, "name": "Review"})
    out = progress(ps, tmp_path, one, plan({"name": "review", "estimate_hours": 2}))
    assert out["tasks_total"] == 2 and out["partial"] is True


def test_tasks_already_joined_are_not_joined_again(ps, tmp_path):
    out = progress(ps, tmp_path, {"task_queue": ["b"], "blocked_tasks": ["2", {"id": "2",
                                                                               "name": "b"}]})
    assert len(out["tasks"]) == out["tasks_total"]


def test_many_tasks_of_one_name_are_read_quickly(ps, tmp_path):
    rows = [{"step": i, "name": "x"} for i in range(1000)]
    doc = {"task_queue": rows, "completed_tasks": [{**r, "id": f"i{r['step']}"} for r in rows],
           "failed_tasks": [{"step": 5000 + i, "name": "x"} for i in range(1000)],
           "blocked_tasks": [{"id": f"b{i}", "name": "x"} for i in range(1000)]}
    start = time.perf_counter()
    progress(ps, tmp_path, doc, plan(*({"step": 9000 + i, "name": "x"} for i in range(1000))))
    assert time.perf_counter() - start < 2


def test_two_tasks_with_one_name_and_two_ids_stay_two(ps, tmp_path):
    out = progress(ps, tmp_path, {"completed_tasks": [{"id": "a", "name": "Tests"},
                                                      {"id": "b", "name": "Tests"}]})
    assert out["tasks_total"] == 2


def test_tasks_without_a_name_are_still_counted(ps, tmp_path):
    out = progress(ps, tmp_path, {"completed_tasks": [{}, {"step": 4}, {"x": 1}, "", {"id": "T"}]})
    assert [t["name"] for t in out["tasks"]] == ["unnamed", "Step 4", "unnamed", "unnamed", "T"]


@pytest.mark.parametrize("field", ["task_queue", "completed_tasks", "blocked_tasks",
                                   "failed_tasks"])
@pytest.mark.parametrize("value", [{}, "x", 3, [1], [None], [["x"]]])
def test_a_task_list_out_of_form_makes_the_block_partial(ps, tmp_path, field, value):
    """The other lists are still read, and the dashboard is told that tasks are missing, so
    it never takes them for removed."""
    other = "failed_tasks" if field != "failed_tasks" else "blocked_tasks"
    out = progress(ps, tmp_path, {field: value, other: ["kept"]})
    assert out["partial"] is True and [t["name"] for t in out["tasks"]] == ["kept"]
    assert out["problems"] == [f"{field}: not a list of tasks"]


# --- values out of form ------------------------------------------------------------------


@pytest.mark.parametrize("raw", ["NaN", "Infinity", "-Infinity", "1e999", "-1", "10001", "true",
                                 '"5"', "[5]", "{}", "9" * 400])
def test_an_estimate_that_is_no_number_of_hours_is_left_out(ps, tmp_path, raw):
    data = '{"completed_tasks": [{"name": "t", "estimate_hours": %s}]}' % raw
    out = progress(ps, tmp_path, data.encode())
    assert out["tasks"] == [{"name": "t", "state": "done"}]
    assert out["problems"] == ["estimate_hours: left out where it is not a number from 0 to "
                               "10000 (1)"]
    assert out["partial"] is False


def test_the_summary_is_always_plain_json(ps, tmp_path):
    put(tmp_path, "p", b'{"completed_tasks": [{"name": "t", "estimate_hours": NaN}]}')

    def refuse(word):
        raise AssertionError(word)
    json.loads(ps.encode(ps.scan(tmp_path)), parse_constant=refuse)


@pytest.mark.parametrize("value", [
    "yesterday", "", "2026-13-01", "2026-12-01T25:00:00Z", "1999-12-31", "2100-01-01",
    "0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-14:00", "２０２６-12-01", 1796112000, True,
    [], {}, "2026-12-01\n", "2026-W49-2", "9" * 5000])
def test_a_time_out_of_form_is_left_out(ps, tmp_path, value):
    out = progress(ps, tmp_path, {"completed_tasks": [{"name": "t", "completed_at": value}]})
    assert out["tasks"] == [{"name": "t", "state": "done"}]
    assert len(out["problems"]) == 1 and out["problems"][0].startswith("completed_at: ")


@pytest.mark.parametrize("value, seconds", [
    ("2026-12-01T10:00:00Z", 1796119200), ("2026-12-01T10:00:00", 1796119200),
    ("2026-12-01 10:00", 1796119200), ("2026-12-01T10:00:00.123456Z", 1796119200),
    ("2026-12-01T05:00:00-0500", 1796119200), ("2026-12-01", 1796083200)])
def test_the_times_that_are_read(ps, value, seconds):
    assert ps.moment(value) == seconds


def test_null_is_absent_not_a_problem(ps, tmp_path):
    item = {k: None for k in ("area", "estimate_hours", "started_at", "completed_at",
                              "blocked_reason", "blocked_since", "waiting_for")}
    out = progress(ps, tmp_path, {"completed_tasks": [{"name": "t", **item}]})
    assert out["tasks"] == [{"name": "t", "state": "done"}] and out["problems"] == []


def test_new_text_is_cleaned_and_cut(ps, tmp_path):
    bad = CONTROLS + "x" + CONTROLS + "y" * 5000
    item = {"id": bad, "name": bad, "area": bad, "blocked_reason": bad, "waiting_for": bad}
    out = progress(ps, tmp_path, {
        "blocked_tasks": [item],
        "decisions": {bad: {"question": bad, "choice": bad, "decided_by": bad}},
        "releases": [{"version": bad, "summary": bad}],
        "phase_history": [{"phase": bad, "name": bad}]})
    for text in strings(out):
        assert len(text) <= 300 and not set(CONTROLS.replace("[31m", "")) & set(text)
    assert len(out["tasks"][0]["area"]) == ps.MAX_LABEL == 120


@pytest.mark.parametrize("field", ["area", "blocked_reason", "waiting_for"])
@pytest.mark.parametrize("value", [5, True, ["x"], {"x": "y"}])
def test_text_that_is_no_text_is_left_out(ps, tmp_path, field, value):
    out = progress(ps, tmp_path, {"blocked_tasks": [{"name": "t", field: value}]})
    assert out["tasks"] == [{"name": "t", "state": "blocked"}]
    assert out["problems"] == [f"{field}: left out where it is not text (1)"]


# --- limits ------------------------------------------------------------------------------


def test_at_most_1000_tasks_of_a_list_are_read(ps, tmp_path):
    out = progress(ps, tmp_path, {"completed_tasks": [f"t{i}" for i in range(1200)]})
    assert ps.MAX_LISTED == 1000
    assert len(out["tasks"]) == 1000 and out["tasks_total"] == 1200 and out["partial"] is True


def test_the_summary_stays_under_its_limit_whatever_the_files_hold(ps, tmp_path):
    task = {"name": WIDE, "area": WIDE, "blocked_reason": WIDE, "waiting_for": WIDE}
    notes = {"question": WIDE, "status": WIDE, "owner": WIDE, "choice": WIDE, "decided_by": WIDE}
    doc = {"project_name": WIDE, "phases_planned": [{"number": WIDE, "name": WIDE}] * 60,
           "current_step": {"name": WIDE, "status": WIDE},
           "verification_status": {f"{i}{WIDE}": "pass" for i in range(60)},
           "open_decisions": [{**notes, "id": f"{i}{WIDE}"} for i in range(40)],
           "decisions": [{**notes, "id": f"d{i}{WIDE}"} for i in range(60)],
           "releases": [{"version": f"{i}{WIDE}", "summary": WIDE} for i in range(60)],
           "phase_history": [{"phase": i, "name": WIDE} for i in range(60)],
           "blocked_tasks": [{**task, "id": f"{i}{WIDE}"} for i in range(60)]}
    put(tmp_path, "p", json.dumps(doc, ensure_ascii=False).encode())
    put_plan(tmp_path, "p", json.dumps(plan(*({**task, "id": f"p{i}{WIDE}"} for i in range(200))),
                                       ensure_ascii=False).encode())
    out = ps.scan(tmp_path)
    body = ps.encode(out)
    assert "error" not in json.loads(body) and len(body) <= ps.MAX_BODY == 512 * 1024
    got = out["current"]["progress"]
    assert got["tasks_total"] == 260 > len(got["tasks"]) > 0 and got["partial"] is True
    assert len(json.dumps(got, ensure_ascii=False).encode()) < 260 * 1024


def test_an_ordinary_project_of_1000_tasks_fits(ps, tmp_path):
    tasks = [{"id": f"T-{i}", "name": f"Build the part number {i} of the example application",
              "area": "Foundation", "estimate_hours": 2, "started_at": "2026-12-01T10:00:00Z",
              "completed_at": "2026-12-02T10:00:00Z"} for i in range(1000)]
    out = progress(ps, tmp_path, {"completed_tasks": tasks})
    assert len(out["tasks"]) == 1000 and out["partial"] is False


# --- decisions, releases, phases ---------------------------------------------------------


def test_decisions_open_first_then_the_newest(ps, tmp_path):
    out = progress(ps, tmp_path, {
        "open_decisions": ["Which colour?", {"id": "D-7", "question": "Which provider?",
                                             "raised_at": "2026-12-01T10:00:00Z", "owner": "me",
                                             "blocking": True}],
        "decisions": [{"id": "D-3", "question": "Password?", "choice": "Link",
                       "date": "2026-11-01", "decided_by": "owner"},
                      {"id": "D-5", "question": "Texts?", "choice": "No", "date": "2026-11-20"},
                      {"id": "D-8", "question": "Later?", "status": "open"}]})
    assert out["decisions"] == [
        {"text": "Which colour?", "open": True},
        {"id": "D-7", "text": "Which provider?", "open": True, "owner": "me", "blocking": True,
         "date": 1796119200},
        {"id": "D-8", "text": "Later?", "open": True, "status": "open"},
        {"id": "D-5", "text": "Texts?", "open": False, "choice": "No", "date": 1795132800},
        {"id": "D-3", "text": "Password?", "open": False, "choice": "Link", "date": 1793491200,
         "decided_by": "owner"}]
    assert out["decisions_total"] == 5 and out["problems"] == []


def test_a_decision_with_a_choice_is_decided_wherever_it_stands(ps, tmp_path):
    out = progress(ps, tmp_path, {
        "open_decisions": [{"id": "D-1", "question": "A?", "choice": "yes"},
                           {"id": "D-2", "question": "B?"}],
        "decisions": {"d-2": {"question": "B?", "choice": "no"}, "D-3": "Use one database"}})
    assert [(d["id"], d["open"], d.get("choice")) for d in out["decisions"]] == [
        ("D-1", False, "yes"), ("D-2", False, "no"), ("D-3", False, None)]
    assert out["decisions"][2]["text"] == "Use one database"


@pytest.mark.parametrize("value", [5, "x", [1], {"D": 3}])
def test_decisions_out_of_form_are_a_problem_not_a_crash(ps, tmp_path, value):
    out = progress(ps, tmp_path, {"decisions": value, "completed_tasks": ["t"]})
    assert out["decisions"] == [] and len(out["tasks"]) == 1
    assert out["problems"] == ["decisions: not a list or an object of decisions"]


def test_releases_planned_first_then_the_newest(ps, tmp_path):
    out = progress(ps, tmp_path, {"releases": [
        {"version": "0.1", "released_at": "2026-12-01", "summary": "Foundation"},
        {"version": "0.2", "released_at": "2026-12-05T10:00:00Z"}, {"version": "1.0"}, "2.0",
        {"summary": "no version"}]})
    assert out["releases"] == [
        {"version": "1.0"}, {"version": "2.0"}, {"version": "0.2", "released_at": 1796464800},
        {"version": "0.1", "released_at": 1796083200, "summary": "Foundation"}]
    assert out["releases_total"] == 4
    assert out["problems"] == ["releases: an entry without a version is left out (1)"]
    bad = progress(ps, tmp_path / "b", {"releases": {"1.0": {}}})
    assert bad["releases"] == [] and bad["problems"] == ["releases: not a list of releases"]


def test_phases_carry_their_recorded_times(ps, tmp_path):
    out = progress(ps, tmp_path, {"phase_history": [
        {"phase": 1, "name": "Plan", "started_at": "2026-12-01T10:00:00Z",
         "completed_at": "2026-12-02"},
        {"phase": "2.5", "started_at": "2026-12-02", "completed_at": None}, {"field": 1}, "text"]})
    assert out["phases"] == [
        {"label": "1", "name": "Plan", "started_at": 1796119200, "completed_at": 1796169600},
        {"label": "2.5", "started_at": 1796169600}]
    assert out["problems"] == []


# --- the plan file -----------------------------------------------------------------------


def test_the_plan_adds_tasks_and_fills_gaps_only(ps, tmp_path):
    """The state wins for every field it has; the plan's status is used only for a task the
    state does not name."""
    out = progress(ps, tmp_path, {
        "task_queue": [{"id": "T1", "description": "One", "status": "in_progress",
                        "estimate_hours": 3}],
        "completed_tasks": ["T2"]},
        plan({"id": "t1", "name": "Another name", "estimate_hours": 9, "area": "Booking",
              "status": "completed"},
             {"id": "T2", "name": "Two", "estimate_hours": 4, "status": "pending"},
             {"name": "Write the manual", "estimate_hours": 6, "area": "Manual"},
             {"name": "Order the sign", "status": "blocked", "waiting_for": "The sign maker"}))
    assert out["tasks"] == [
        {"id": "T1", "name": "One", "state": "in_progress", "area": "Booking",
         "estimate_hours": 3},
        {"id": "T2", "name": "Two", "state": "done", "estimate_hours": 4},
        {"name": "Write the manual", "state": "todo", "area": "Manual", "estimate_hours": 6},
        {"name": "Order the sign", "state": "blocked", "waiting_for": "The sign maker"}]
    assert out["plan"] == {"updated_at": 2000} and out["partial"] is False


@pytest.mark.parametrize("doc, reason", [
    (b'{"schema": "bp-project-plan/1", "tas', "not valid JSON"), (b"", "not valid JSON"),
    (b"\xff\xfe", "not UTF-8"), (b"[]", "not a JSON object"),
    (b"[" * 200_000, "nested too deeply"),
    ({"tasks": []}, 'schema is not "bp-project-plan/1"'),
    ({"schema": "bp-project-plan/2", "tasks": []}, 'schema is not "bp-project-plan/1"'),
    ({"schema": "bp-project-plan/1"}, "tasks is not a list of tasks"),
    ({"schema": "bp-project-plan/1", "tasks": [3]}, "tasks is not a list of tasks"),
    (b" " * (2 * 1024 * 1024 + 1), "larger than 2 MB")])
def test_a_plan_that_cannot_be_used_is_named_and_the_state_still_shown(ps, tmp_path, doc, reason):
    out = progress(ps, tmp_path, {"completed_tasks": ["t"]}, doc)
    assert [t["name"] for t in out["tasks"]] == ["t"]
    assert out["problems"] == [f"{PLAN}: {reason}; not used"]
    # Its tasks are missing, not removed: the dashboard records nothing from this summary.
    assert out["partial"] is True and out["plan"] is None


def test_a_plan_that_is_no_plain_file_is_refused(ps, tmp_path):
    outside = tmp_path / "outside"
    outside.write_text(json.dumps(plan({"name": "stolen"})))
    root = tmp_path / "work"
    kinds = {"link": lambda p: p.symlink_to(outside), "hard": lambda p: os.link(outside, p),
             "fifo": os.mkfifo, "folder": lambda p: p.mkdir()}
    want = {"link": "a symbolic link", "hard": "more than one hard link",
            "fifo": "not a regular file", "folder": "not a regular file"}
    for kind, make in kinds.items():
        base = root / kind
        put(base, "p", {"completed_tasks": ["t"]})
        make(base / "p" / PLAN)
        out = bounded(ps.scan, base)["current"]["progress"]
        assert out["problems"] == [f"{PLAN}: {want[kind]}; not used"], kind
        assert "stolen" not in json.dumps(out)


def test_only_the_current_run_s_plan_is_read(ps, tmp_path):
    put(tmp_path, "old", {"completed_tasks": ["a"]}, mtime=1000)
    put_plan(tmp_path, "old", plan({"name": "not this one"}))
    put(tmp_path, "new", {"completed_tasks": ["b"]}, mtime=2000)
    out = ps.scan(tmp_path)["current"]
    assert out["folder"] == "new" and [t["name"] for t in out["progress"]["tasks"]] == ["b"]


def test_a_changed_plan_is_read_again_and_the_cache_is_never_altered(ps, tmp_path):
    cache: dict = {}
    put(tmp_path, "p", {"completed_tasks": ["t"]}, mtime=1000)
    put_plan(tmp_path, "p", plan({"name": "t", "area": "A"}, {"name": "one"}), mtime=1000)
    first = ps.scan(tmp_path, cache)["current"]["progress"]
    assert ps.scan(tmp_path, cache)["current"]["progress"] == first
    put_plan(tmp_path, "p", plan({"name": "two"}), mtime=3000)
    assert [t["name"] for t in ps.scan(tmp_path, cache)["current"]["progress"]["tasks"]] == [
        "t", "two"]
    (tmp_path / "p" / PLAN).unlink()
    assert ps.scan(tmp_path, cache)["current"]["progress"]["tasks"] == [
        {"name": "t", "state": "done"}]


def test_a_half_written_state_file_is_skipped_as_before(ps, tmp_path):
    put(tmp_path, "p", b'{"completed_tasks": [{"name": "t"')
    out = ps.scan(tmp_path)
    assert out["current"] is None and out["skipped"] == [{"folder": "p",
                                                          "reason": "not valid JSON"}]


# --- tasks that cannot be told apart -----------------------------------------------------

SHARED = "tasks without an id that share a name count as one, so the total can be too low"


def test_tasks_that_share_a_name_in_one_list_are_named_as_a_problem(ps, tmp_path):
    """The total may be wrong, so the page must be able to say so. The same task in two
    lists is the ordinary case, and so is one id twice: no problem line."""
    out = progress(ps, tmp_path, {
        "task_queue": [{"name": "Tests", "status": "pending"}, {"name": "Deploy"}],
        "completed_tasks": ["Tests", "tests", {"name": "Tests"}, "Other"],
        "failed_tasks": [{"id": "T1", "name": "x"}, {"id": "t1", "name": "y"}]})
    assert [t["name"] for t in out["tasks"]] == ["Tests", "Deploy", "Other", "x"]
    assert f"completed_tasks: {SHARED} (2)" in out["problems"] and out["partial"] is True


def test_tasks_that_share_a_name_in_the_plan_are_named_too(ps, tmp_path):
    out = progress(ps, tmp_path, {"completed_tasks": ["Tests"]},
                   plan({"name": "Tests"}, {"name": "Manual"}, {"name": "manual"}))
    assert out["tasks_total"] == 2 and out["problems"] == [f"{PLAN}: {SHARED} (1)"]
    assert out["partial"] is True


def test_two_ids_or_no_name_are_not_a_shared_name(ps, tmp_path):
    out = progress(ps, tmp_path, {"completed_tasks": [
        {"id": "a", "name": "Tests"}, {"id": "b", "name": "Tests"}, {}, {}, ""]})
    assert out["tasks_total"] == 5 and out["problems"] == []


# --- after the review of 2026-12-24 -------------------------------------------------------


@pytest.mark.parametrize("doc, unread", [
    ({"open_decisions": 7}, ["decisions"]), ({"open_decisions": ["Which?", 7]}, ["decisions"]),
    ({"decisions": "x"}, ["decisions"]), ({"decisions": [7]}, ["decisions"]),
    ({"releases": {}}, ["releases"]), ({"releases": [{"summary": "x"}]}, ["releases"]),
    ({"open_decisions": [], "decisions": {}, "releases": []}, [])])
def test_a_list_out_of_form_is_named_as_unread(ps, tmp_path, doc, unread):
    """Empty and unreadable are not the same: the dashboard must not take the entries for gone."""
    assert progress(ps, tmp_path, doc)["unread"] == unread


@pytest.mark.parametrize("mtime, sent", [(-86400, 0), (5_000_000_000, 4102444800)])
def test_the_plan_s_time_is_kept_within_what_the_dashboard_reads(ps, tmp_path, mtime, sent):
    put(tmp_path, "p", {}, mtime=1000)
    put_plan(tmp_path, "p", plan({"name": "a"}), mtime=mtime)
    current = ps.scan(tmp_path)["current"]
    assert current["progress"]["plan"] == {"updated_at": sent}


def test_plan_tasks_that_were_not_read_are_counted(ps, tmp_path):
    out = progress(ps, tmp_path, {"completed_tasks": ["a"]},
                   plan(*({"name": f"t{i}"} for i in range(1005))))
    assert out["tasks_total"] == 1006 and out["partial"] is True


def test_a_plan_that_was_replaced_is_read_again(ps, tmp_path):
    """The cache knows a file by its inode, time and size: one of them is enough."""
    cache: dict = {}

    def tasks():
        return [t["name"] for t in ps.scan(tmp_path, cache)["current"]["progress"]["tasks"]]
    put(tmp_path, "p", {}, mtime=1000)
    path = put_plan(tmp_path, "p", plan({"name": "a"}), mtime=2000)
    assert tasks() == ["a"]
    put_plan(tmp_path, "p", plan({"name": "b"}), mtime=2001)  # another time
    assert tasks() == ["b"]
    put_plan(tmp_path, "p", plan({"name": "cc"}), mtime=2001)  # another size
    assert tasks() == ["cc"]
    other = tmp_path / "other"
    other.write_text(json.dumps(plan({"name": "dd"})))
    os.utime(other, (2001, 2001))
    other.rename(path)  # another file
    assert tasks() == ["dd"]


# --- the second review: finished decisions, repeated names -------------------------------


@pytest.mark.parametrize("status", [
    "resolved", "Resolved: the owner chose the second one", "closed (not needed)", "decided",
    "answered", "DONE", "superseded by D-9", " - closed"])
def test_a_finished_decision_among_the_open_ones_is_decided(ps, tmp_path, status):
    """The files keep an answered question in open_decisions and only change its status."""
    out = progress(ps, tmp_path, {"open_decisions": [
        {"id": "D-1", "question": "A?", "status": status, "raised_at": "2026-11-01",
         "resolved": "2026-11-08", "resolution": "The second"}, {"id": "D-2", "question": "B?"}]})
    assert [(d["id"], d["open"]) for d in out["decisions"]] == [("D-2", True), ("D-1", False)]
    assert out["decisions"][1]["choice"] == "The second"
    assert out["decisions"][1]["date"] == ps.moment("2026-11-08")
    assert out["decisions"][1]["status"] == ps.clean(status)


@pytest.mark.parametrize("status", [
    "open", "largely resolved (one part left)", "unresolved", "not resolved", "escalated",
    "partially_resolved", "Text 565", "\u00fcberfl\u00fcssig", "", "?"])
def test_any_other_status_word_keeps_a_decision_open_and_is_sent(ps, tmp_path, status):
    out = progress(ps, tmp_path, {"open_decisions": [
        {"id": "D-1", "question": "A?", "status": status}]})
    assert out["decisions_total"] == 1 and out["decisions"][0]["open"] is True
    assert out["decisions"][0].get("status", "") == status


def test_a_resolution_without_a_status_decides_and_under_an_open_one_does_not(ps, tmp_path):
    out = progress(ps, tmp_path, {"open_decisions": [
        {"id": "D-1", "question": "A?", "resolution": "Yes"},
        {"id": "D-2", "question": "B?", "resolved": True},
        {"id": "D-3", "question": "C?", "resolved": "2026-11-08T10:00:00Z"},
        {"id": "D-4", "question": "D?", "status": "open", "resolution": "Perhaps yes"},
        {"id": "D-5", "question": "E?", "resolved": False, "resolution": 7}]})
    assert {d["id"]: (d["open"], d.get("choice")) for d in out["decisions"]} == {
        "D-1": (False, "Yes"), "D-2": (False, None), "D-3": (False, None),
        "D-4": (True, None), "D-5": (True, None)}


def test_the_day_a_question_was_raised_is_not_the_day_it_was_decided(ps, tmp_path):
    out = progress(ps, tmp_path, {"open_decisions": [
        {"id": "D-1", "question": "A?", "status": "resolved", "raised_at": "2026-11-01"}]})
    assert out["decisions"][0]["open"] is False and "date" not in out["decisions"][0]


def test_a_taken_record_keeps_no_open_status_and_no_raised_date(ps, tmp_path):
    """The same decision in both lists: the record of the choice has neither field."""
    asked = {"id": "D-1", "question": "A?", "status": "open", "raised_at": "2026-11-01",
             "owner": "Ann"}
    taken = {"id": "D-1", "question": "A?", "choice": "The second"}
    out = progress(ps, tmp_path, {"open_decisions": [asked], "decisions": [taken]})
    assert out["decisions_total"] == 1
    decision = out["decisions"][0]
    assert (decision["open"], decision["choice"], decision["owner"]) == (False, "The second", "Ann")
    assert "status" not in decision and "date" not in decision
    told = {**taken, "status": "decided", "date": "2026-11-08"}
    decision = progress(ps, tmp_path, {"open_decisions": [asked], "decisions": [told]})[
        "decisions"][0]
    assert (decision["status"], decision["date"]) == ("decided", ps.moment("2026-11-08"))


def test_an_open_record_after_the_choice_adds_no_status_and_no_raised_date(ps, tmp_path):
    """The other order: the first list has the choice, the second still has the question."""
    out = progress(ps, tmp_path, {
        "open_decisions": [{"id": "D-1", "question": "A?", "choice": "Blue"}],
        "decisions": [{"id": "D-1", "question": "A?", "status": "pending", "owner": "Ann",
                       "raised_at": "2026-11-01"}]})
    assert out["decisions_total"] == 1
    decision = out["decisions"][0]
    assert (decision["open"], decision["choice"], decision["owner"]) == (False, "Blue", "Ann")
    assert "status" not in decision and "date" not in decision


@pytest.mark.parametrize("status", ["open", "largely resolved", "escalated"])
def test_a_time_or_a_choice_does_not_settle_what_the_status_leaves_open(ps, tmp_path, status):
    out = progress(ps, tmp_path, {"open_decisions": [
        {"id": "D-1", "question": "A?", "status": status, "resolution": "In part",
         "resolved": "2026-11-08", "raised_at": "2026-11-01"}]})
    decision = out["decisions"][0]
    assert decision["open"] is True and decision["status"] == status and "choice" not in decision
    assert decision["date"] == ps.moment("2026-11-01")


def test_an_open_record_among_the_decisions_is_open_by_its_first_word(ps, tmp_path):
    out = progress(ps, tmp_path, {"decisions": [
        {"id": "D-1", "question": "A?", "status": "open: asked again"},
        {"id": "D-2", "question": "B?", "status": "pending"},
        {"id": "D-3", "question": "C?", "status": "ratified"}]})
    assert [(d["id"], d["open"], d["status"]) for d in out["decisions"]] == [
        ("D-1", True, "open: asked again"), ("D-2", True, "pending"), ("D-3", False, "ratified")]


@pytest.mark.parametrize("doc, states", [
    ({"completed_tasks": ["Plan", "Build", "Build"]}, ["done", "done"]),
    ({"completed_tasks": ["Build", {"step": 3, "name": "Build"}], "task_queue": ["Ship"]},
     ["todo", "done"]),
    ({"failed_tasks": [{"name": "Build", "area": "api", "failed_at": "2026-12-01"}],
      "completed_tasks": [{"name": "Build", "area": "API", "completed_at": "2026-12-03"}]},
     ["done"]),
    ({"failed_tasks": [{"name": "Build", "completed_at": "2026-12-01"}],
      "completed_tasks": [{"name": "Build", "completed_at": "2026-12-03"}]}, ["done"])])
def test_a_name_finished_twice_or_after_a_failure_keeps_the_numbers(ps, tmp_path, doc, states):
    """At worst finished work is counted too low. The doubt is still named."""
    out = progress(ps, tmp_path, doc)
    assert [t["state"] for t in out["tasks"]] == states and out["partial"] is False
    assert len(out["problems"]) == 1 and "name" in out["problems"][0]


@pytest.mark.parametrize("doc", [
    {"task_queue": ["Build", "Build"]},  # two tasks left may be counted as one
    {"failed_tasks": ["Build", "Build"]},
    {"completed_tasks": ["Build"], "blocked_tasks": ["Build"]},
    {"completed_tasks": ["Build"], "task_queue": [{"name": "Build", "status": "pending"}]},
    # The step of one of them: the other may be another step of the name.
    {"failed_tasks": [{"step": 2, "name": "Build"}], "completed_tasks": ["Build"]},
    {"failed_tasks": ["Build"], "completed_tasks": [{"id": "T5", "name": "Build"}]},
    # Which of the two is meant is not known.
    {"completed_tasks": [{"id": "T1", "name": "Build"}, {"id": "T2", "name": "Build"}, "Build"]},
    # It failed after it was finished.
    {"failed_tasks": [{"name": "Build", "started_at": "2026-12-03"}],
     "completed_tasks": [{"name": "Build", "completed_at": "2026-12-01"}]}])
def test_a_name_that_may_hide_work_left_still_makes_the_summary_partial(ps, tmp_path, doc):
    out = progress(ps, tmp_path, doc)
    assert out["partial"] is True and out["problems"]


FAILED = {"name": "Build", "area": "api", "failed_at": "2026-12-01"}
FINISHED = {"name": "Build", "area": "api", "completed_at": "2026-12-03"}


@pytest.mark.parametrize("failed, finished", [
    ("Build", "Build"),  # nothing says which came first
    ({**FAILED, "area": "web"}, FINISHED), ({**FAILED, "area": None}, FINISHED),
    ({**FAILED, "failed_at": "2026-12-05"}, FINISHED),
    ({**FAILED, "failed_at": "2026-12-03"}, FINISHED),
    ({**FAILED, "started_at": "2026-12-04"}, FINISHED),
    ({**FAILED, "failed_at": None}, FINISHED),
    (FAILED, {**FINISHED, "completed_at": None}),
    ({**FAILED, "step": 2}, FINISHED), (FAILED, {**FINISHED, "id": "T5"})])
def test_a_failed_task_is_not_hidden_by_a_finished_one_of_its_name(ps, tmp_path, failed, finished):
    out = progress(ps, tmp_path, {"failed_tasks": [failed], "completed_tasks": [finished]})
    assert sorted(t["state"] for t in out["tasks"]) == ["done", "failed"]
    assert out["tasks_total"] == 2 and out["partial"] is True and "name" in out["problems"][0]
    assert not {"failed_at", "failed"} & {key for t in out["tasks"] for key in t}


def test_a_retry_keeps_the_time_it_was_finished(ps, tmp_path):
    out = progress(ps, tmp_path, {
        "task_queue": [{**FAILED, "status": "failed", "completed_at": "2026-12-01"}],
        "completed_tasks": [FINISHED]})
    assert [t["completed_at"] for t in out["tasks"]] == [ps.moment("2026-12-03")]


@pytest.mark.parametrize("day, state", [("2026-12-05", "failed"), ("2026-12-01", "done")])
def test_a_task_with_an_id_that_failed_after_its_finish_is_failed(ps, tmp_path, day, state):
    out = progress(ps, tmp_path, {
        "failed_tasks": [{**FAILED, "id": "T1", "failed_at": day}],
        "completed_tasks": [{**FINISHED, "id": "T1"}]})
    assert [t["state"] for t in out["tasks"]] == [state] and out["partial"] is False


@pytest.mark.parametrize("failed_at, completed_at, states", [
    ("2026-12-03T11:00Z", "2026-12-03", ["done", "failed"]),  # a day alone is not midnight
    ("2026-12-03", "2026-12-03T11:00Z", ["done", "failed"]),
    ("2026-12-03", "2026-12-03", ["done", "failed"]),
    ("2026-12-03T11:00Z", "2026-12-03T11:00Z", ["done", "failed"]),
    (None, "2026-12-03", ["done", "failed"]), ("2026-12-03", None, ["done", "failed"]),
    ("2026-12-03", "2026-12-04", ["done"]), ("2026-12-03", "2026-12-04T00:30Z", ["done"]),
    ("2026-12-04T00:30Z", "2026-12-03", ["failed"]),
    ("2026-12-03T11:00Z", "2026-12-03T11:01Z", ["done"])])
@pytest.mark.parametrize("ident", [{"id": "T1"}, {"step": 2}])
def test_both_entries_stay_when_nothing_shows_which_came_last(
        ps, tmp_path, ident, failed_at, completed_at, states):
    out = progress(ps, tmp_path, {
        "failed_tasks": [{**FAILED, **ident, "failed_at": failed_at}],
        "completed_tasks": [{**FINISHED, **ident, "completed_at": completed_at}]})
    assert [t["state"] for t in out["tasks"]] == states
    assert out["partial"] is (len(states) == 2) and len(out["problems"]) == len(states) - 1


def attempt(day: int | None, state: str) -> dict:
    time = None if day is None else f"2026-12-0{day}T10:00Z"
    return {"id": "T1", "name": "Build", "status": state,
            "failed_at" if state == "failed" else "completed_at": time}


@pytest.mark.parametrize("failures, finishes, state, day", [
    ([1, 5], [3], "failed", None), ([5, 1], [3], "failed", None),
    ([3], [1, 5], "done", 5), ([3], [5, 1], "done", 5), ([1, 3], [2, 4], "done", 4),
    ([], [1, 5], "done", 5), ([], [5, 1], "done", 5)])
@pytest.mark.parametrize("queued", ["failed", "completed", "both"])
def test_the_last_of_several_attempts_counts(ps, tmp_path, failures, finishes, state, day, queued):
    lists = {"failed": [attempt(d, "failed") for d in failures],
             "completed": [attempt(d, "completed") for d in finishes]}
    doc = {"task_queue": [t for kind, rows in lists.items() if queued in (kind, "both")
                          for t in rows]}
    doc |= {f"{kind}_tasks": rows for kind, rows in lists.items() if queued not in (kind, "both")}
    out = progress(ps, tmp_path, doc)
    assert [t["state"] for t in out["tasks"]] == [state] and out["partial"] is False
    assert out["tasks"][0].get("completed_at") == (
        ps.moment(f"2026-12-0{day}T10:00Z") if day else None)


def test_finished_tasks_that_share_only_a_name_keep_the_first_time(ps, tmp_path):
    """They can be the reviews of three stages, so no later time is the right one."""
    out = progress(ps, tmp_path, {"completed_tasks": [
        {"name": "Review", "completed_at": f"2026-12-0{day}"} for day in (1, 5, 3)]})
    assert [t["completed_at"] for t in out["tasks"]] == [ps.moment("2026-12-01")]


def test_a_dated_failure_shows_beside_an_undated_one(ps, tmp_path):
    failures, finish = [attempt(None, "failed"), attempt(5, "failed")], attempt(3, "completed")
    out = progress(ps, tmp_path, {"task_queue": failures, "completed_tasks": [finish]})
    assert [t["state"] for t in out["tasks"]] == ["failed"] and out["partial"] is False
    # The undated one comes after the finish here, and stays on its own.
    out = progress(ps, tmp_path, {"completed_tasks": [finish], "failed_tasks": failures})
    assert [t["state"] for t in out["tasks"]] == ["failed", "failed"] and out["partial"] is True


def test_the_time_of_a_failure_is_not_the_time_of_the_finish(ps, tmp_path):
    out = progress(ps, tmp_path, {"task_queue": [
        {"id": "T1", "name": "Build", "status": "failed", "completed_at": "2026-12-01"},
        {"id": "T1", "name": "Build", "status": "completed"}]})
    assert ["completed_at" in t for t in out["tasks"]] == [False, False]


def test_a_later_finish_in_the_plan_does_not_replace_the_one_of_the_state(ps, tmp_path):
    out = progress(ps, tmp_path, {"completed_tasks": [attempt(1, "completed")]},
                   {"schema": ps.PLAN_SCHEMA, "tasks": [attempt(5, "completed")]})
    assert out["tasks"][0]["completed_at"] == ps.moment("2026-12-01T10:00Z")


def test_a_plain_name_tied_to_one_id_is_not_joined_to_a_second(ps, tmp_path):
    out = progress(ps, tmp_path, {"completed_tasks": [
        "T1", {"id": "T9", "name": "T1"}, {"id": "T1", "name": "Other"}]})
    assert sorted((t["id"], t["name"]) for t in out["tasks"]) == [("T1", "Other"), ("T9", "T1")]


@pytest.mark.parametrize("status, is_open", [
    ("resolved", False), (" Closed. ", False), ("closed 2026-11-14: delivered, suite green", False),
    ("resolved: Ann 2026-11-10 kept the source build (Recommended)", False),
    ("superseded by D-006", False), ("resolved (see D-3)", False), ("closed 2026-11-14", False),
    ("closed for now, reopen", True), ("closed -> reopened", True), ("done?", True),
    ("answered partly, one part open", True), ("approved pending legal", True),
    ("completed_unvalidated", True), ("closed: reopened by Ann", True),
    ("resolved: partly", True), ("resolved: not yet", True), ("not resolved", True),
    ("closed: " + "x" * 300 + " reopened", True),
    # In an explanation only a doubt that begins it counts, or that it was reopened.
    ("resolved: Ann chose open source", False), ("resolved: not to split it", False),
    ("closed: part of D-3", False), ("closed: no longer pending", False),
    ("rejected: not worth it", False), ("resolved: Ann asked 'why two?' and chose one", False),
    ("resolved: https://x.example/a?b=1", False), ("resolved: open source", False),
    ("resolved: partial refunds only", False), ("resolved: to be safe, keep both", False),
    ("resolved: waiting list first", False), ("resolved:", False),
    ("closed 2026-11-14T10:00:30Z: delivered", False),
    ("resolved: to be confirmed", True), ("closed: awaiting owner", True),
    ("approved: subject to legal", True), ("done: waiting for Ann", True),
    ("closed: revisit in January", True), ("resolved (tentative)", True),
    ("resolved: on hold", True), ("approved: under review", True), ("resolved: ?", True),
    ("resolved: open", True), ("resolved: open, ask Ann", True), ("resolved: TBD", True),
    ("resolved: partially", True), ("resolved (see D-3): to be confirmed", True),
    ("closed 2026-11-14T10:00:30Z: to be confirmed", True), ("resolved - not decided", True),
    ("closed (temporarily)", True), ("closed: temporarily.", True), ("resolved: ask Ann", True),
    ("resolved: unknown yet", True), ("closed: temporary tokens only", False),
    ("resolved: ask before each delete", False), ("resolved: unknown keys are refused", False),
    ("resolved: Ann will ask Ben", False)])
def test_only_a_status_that_is_a_finished_word_decides(ps, tmp_path, status, is_open):
    out = progress(ps, tmp_path, {"open_decisions": [
        {"id": "D-1", "question": "A?", "status": status}]})
    assert out["decisions"][0]["open"] is is_open


@pytest.mark.parametrize("fields", [
    {"resolution": "TBD"}, {"resolution": "pending"}, {"resolution": "none yet"},
    {"resolution": "-"}, {"resolved": False, "resolution": "Yes"}, {"choice": "TBD"},
    {"resolved": "2026-11-08", "resolution": "not decided"}, {"resolution": "to be decided"},
    {"resolution": "n/a"}, {"resolution": "waiting for Ann"}, {"choice": "pending legal"},
    {"status": "resolved", "resolution": "to be confirmed"},
    {"resolved": False, "status": "resolved"}, {"status": "resolved", "resolution": "TBD"},
    {"resolution": "ask Ann"}, {"resolution": "Ask the owner."}, {"resolution": "unknown yet"}])
def test_a_placeholder_is_not_a_decision(ps, tmp_path, fields):
    out = progress(ps, tmp_path, {"open_decisions": [{"id": "D-1", "question": "A?", **fields}]})
    assert out["decisions"][0]["open"] is True and "choice" not in out["decisions"][0]


@pytest.mark.parametrize("fields, is_open", [
    ({}, False), ({"status": "active"}, False), ({"resolved": False}, True),
    ({"choice": "TBD"}, True), ({"status": "approved pending legal"}, True),
    ({"status": "ratified, open source"}, False), ({"status": "active until 2027"}, False),
    ({"status": "accepted: open source licence"}, False), ({"status": "not decided"}, True),
    ({"status": "largely resolved"}, False), ({"status": "approved by Ann"}, False),
    ({"status": "approved by Ann: to be confirmed"}, True), ({"status": "undecided"}, True)])
def test_a_record_among_the_decisions_is_taken_unless_it_says_otherwise(
        ps, tmp_path, fields, is_open):
    out = progress(ps, tmp_path, {"decisions": [{"id": "D-1", "question": "A?", **fields}]})
    assert out["decisions"][0]["open"] is is_open


def test_a_failed_task_is_not_joined_when_several_have_its_name(ps, tmp_path):
    out = progress(ps, tmp_path, {"completed_tasks": [FINISHED], "failed_tasks": [
        {**FAILED, "failed_at": "2026-12-05"}, FAILED]})
    assert [t["state"] for t in out["tasks"]] == ["done", "failed", "failed"]


def test_the_kept_plan_is_not_changed_by_a_summary(ps):
    plan = ps.plan_of({"schema": ps.PLAN_SCHEMA, "tasks": [
        "T1", {"id": "T1", "name": "Build", "area": "api"}]})
    before = copy.deepcopy(plan)
    ps.fitted(ps.progress_of({}), plan, None)
    assert plan == before


@pytest.mark.parametrize("field", ["choice", "resolution"])
@pytest.mark.parametrize("text", ["None of the two", "Not needed", "Open source", "Reopen it"])
def test_a_real_choice_may_begin_like_a_placeholder(ps, tmp_path, field, text):
    out = progress(ps, tmp_path, {"open_decisions": [{"id": "D-1", "question": "A?", field: text}]})
    assert out["decisions"][0]["choice"] == text and out["decisions"][0]["open"] is False


def test_a_state_file_renamed_to_the_plan_is_not_read_from_the_cache_as_one(ps, tmp_path):
    """Its inode, time and size are the same, so the cache's key needs the name."""
    cache: dict = {}
    put(tmp_path, "p", {"completed_tasks": ["One"], "schema": "x"}, mtime=1000)
    ps.scan(tmp_path, cache)
    (tmp_path / "p" / "conductor-state.json").rename(tmp_path / "p" / PLAN)
    put(tmp_path, "p", {"completed_tasks": ["Two"]}, mtime=1000)
    out = ps.scan(tmp_path, cache)["current"]["progress"]
    assert [t["name"] for t in out["tasks"]] == ["Two"] and out["partial"] is True
    assert any(PLAN in line for line in out["problems"])


# --- the first run on real projects ------------------------------------------------------


@pytest.mark.parametrize("item, text, choice", [
    ({"id": "R-1", "topic": "Bot", "ruling": "Reuse the old one"}, "Bot", "Reuse the old one"),
    ({"id": "R-2", "ruling": "Accept the risk"}, "Accept the risk", None),
    ({"id": "R-3", "text": "Fix the path"}, "Fix the path", None),
    ({"id": "R-4", "topic": "Bot", "text": "Which bot?"}, "Bot", None),
    ({"id": "R-5", "text": "Which bot?", "ruling": "The old one"}, "Which bot?", "The old one"),
    ({"id": "R-6", "question": "Which?", "topic": "Bot", "choice": "B", "ruling": "A"},
     "Which?", "B"),
    ({"id": "R-7", "detail": "Why", "topic": "Bot"}, "Why", None),
    ({"id": "R-8", "topic": " ", "text": 7, "ruling": "Yes"}, "Yes", None),
    ({"id": "R-9"}, "R-9", None)])
def test_a_decision_is_never_only_its_id_when_it_has_a_text(ps, tmp_path, item, text, choice):
    doc = {"decisions": [item]}
    row, = progress(ps, tmp_path, doc)["decisions"]
    assert (row["text"], row.get("choice"), row["open"]) == (text, choice, False)
    row, = ps.summarize({"open_decisions": [item]})["decisions"]  # the band's own list
    assert row["text"] == text


def test_a_ruling_that_only_says_there_is_none_leaves_the_decision_open(ps, tmp_path):
    rows = progress(ps, tmp_path, {"decisions": [
        {"id": "R-1", "topic": "Bot", "ruling": "TBD"},
        {"id": "R-2", "topic": "Key", "ruling": "Rotate it"}]})["decisions"]
    assert {r["id"]: (r["open"], r.get("choice")) for r in rows} == \
        {"R-1": (True, None), "R-2": (False, "Rotate it")}


def test_task_id_is_an_id(ps, tmp_path):
    out = progress(ps, tmp_path, {
        "task_queue": [{"id": "T-1", "name": "Build", "status": "pending"},
                       {"id": "T-3", "task_id": "other", "name": "Ship", "status": "pending"}],
        "completed_tasks": [{"task_id": "T-1", "name": "Build it"}, {"task_id": "T-2"},
                            {"task_id": 7, "name": "Test"}]})
    assert [(t.get("id"), t["name"], t["state"]) for t in out["tasks"]] == [
        ("T-1", "Build", "done"), ("T-3", "Ship", "todo"), ("T-2", "T-2", "done"),
        ("7", "Test", "done")]


def test_task_is_a_name_after_the_other_ones(ps, tmp_path):
    out = progress(ps, tmp_path, {
        "task_queue": ["Plan", {"id": "T-1", "task": "Build", "status": "pending"},
                       {"task": 3, "title": "Ship"}],
        "completed_tasks": [{"task": "Plan"}, {"task": "Read", "name": "Study"},
                            {"task": "Fix", "commit": "a"}, {"task": "Fix", "commit": "b"},
                            {"task": 4}]})
    assert [(t["name"], t["state"]) for t in out["tasks"]] == [
        ("Plan", "done"), ("Build", "todo"), ("Ship", "todo"), ("Study", "done"),
        ("Fix", "done"), ("unnamed", "done")]


@pytest.mark.parametrize("swap", [False, True])
def test_task_that_is_another_tasks_id_is_that_task(ps, tmp_path, swap):
    lists = [{"id": "T3", "name": "Build"}, {"task": "T3", "status": "completed"}]
    out = progress(ps, tmp_path, {"task_queue": lists[::-1] if swap else lists})
    assert [(t["id"], t["name"], t["state"]) for t in out["tasks"]] == [("T3", "Build", "done")]
