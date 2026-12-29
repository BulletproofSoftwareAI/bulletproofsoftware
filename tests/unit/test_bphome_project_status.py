"""The data of the project status page (home/bphome/projectstatus.py; docs/project-status-data.md):
the history the home app keeps on its own volume, and status_page(), the one pure function
that gives the page everything.

Offline. The summaries come from the shipped exporter over tmp_path, or are written in its form
and go through project.normalize, as the band's source does.
"""

from __future__ import annotations

import asyncio
import calendar
import json
import os
import random
import sys
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "home"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bphome import probes, project, projectstatus  # noqa: E402
from bphome.approvals import Request  # noqa: E402
from bphome.audit import ROTATE_BYTES  # noqa: E402
from bphome.collector import Entry  # noqa: E402
from bphome.project import BAND_ENTRY, ProjectCache, band_source, band_view, normalize  # noqa: E402
from bphome.projectstatus import (MAX_DAYS, MAX_EVENTS, SLOTS, ProjectHistory, advance,  # noqa: E402
                                  approval_events, approval_log, status_page)
from bphome.secrets import SecretStore  # noqa: E402
from bphome.store import Store, StoreError  # noqa: E402

from test_project_state import load, put  # noqa: E402

DAY = 86400
SECRET = "EXAMPLE-secret-value-9731"


def at(text: str) -> int:
    return calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M" if "T" in text else "%Y-%m-%d"))


NOW = at("2026-03-12T14:12")
BASE = {"schema": "bp-project-state/1", "other_runs": 0, "more_runs": False, "skipped": [],
        "skipped_total": 0}


def summary(tasks=(), folder="p", name="Example", updated=NOW - 60, gates=None, secrets=(),
            **progress) -> dict:
    """One summary, checked as the band's source checks it."""
    tasks = list(tasks)
    return normalize({**BASE, "current": {
        "folder": folder, "updated_at": updated, "name": name, "tasks": {},
        "gates": [{"name": k, "value": v} for k, v in gates.items()] if gates else None,
        "gates_total": len(gates or {}),
        "progress": {"tasks": tasks, "tasks_total": len(tasks), "partial": False,
                     "decisions": [], "decisions_total": 0, "releases": [], "releases_total": 0,
                     "phases": [], "plan": None, "unread": [], "problems": [], **progress}}}, list(secrets))


def cur(*args, **kwargs) -> dict:
    return summary(*args, **kwargs)["current"]


def task(name, state="todo", hours=None, **more) -> dict:
    row = {"name": name, "state": state, **more}
    if hours is not None:
        row["estimate_hours"] = hours
    return row


def when(t):
    return "never" if t is None else str(int(t))


def band(doc: dict | None, now=NOW, checked=None, state="green", reason="ok", fetched=None):
    checked = now - 5 if checked is None else checked
    entry = Entry(state=state, reason=reason, fix="", checked_at=checked, last_good_at=fetched)
    cache = ProjectCache(doc, None if doc is None else (checked if fetched is None else fetched))
    return band_view(entry, cache, now, when, "Run the fix")


def page(doc, history=None, now=NOW, approvals=(), log="", **kwargs):
    return status_page(band(doc, now, **kwargs), history, list(approvals), log, now)


def recorded(*steps) -> dict:
    """The history after a run of (summary, time)."""
    doc = None
    for current, now in steps:
        doc = advance(doc, current, now)
    return doc


def texts(doc: dict, kind: str | None = None) -> list[str]:
    return [e["text"] for e in doc["events"] if kind in (None, e["kind"])]


@pytest.fixture
def store(tmp_path) -> Store:
    d = tmp_path.resolve() / "data"
    d.mkdir(mode=0o700)
    return Store(d)


# --- the approved mock-up's numbers ------------------------------------------------------

DONE = [0, 2, 5, 8, 10, 12, 15, 18, 20, 24, 28, 31, 37, 44, 50, 58, 66, 74, 80]
LEFT = {"Booking": (8, 4), "Payments": (19, 5), "Reminders": (11, 4), "Reports": (22, 5)}


def mockup_tasks(estimates=True) -> list[dict]:
    """28 tasks done over 18 days (80 h) and 18 to do (60 h), as in the approved mock-up."""
    rows = []
    for i in range(1, len(DONE)):
        hours, day = DONE[i] - DONE[i - 1], at("2026-02-22") + i * DAY + 3600
        parts = [1, hours - 1] if i <= 10 else [hours]
        rows += [task(f"done {i}.{n}", "done", h, area="Accounts", started_at=day - 1800,
                      completed_at=day) for n, h in enumerate(parts)]
    for area, (hours, n) in LEFT.items():
        rows += [task(f"{area} {i}", "in_progress" if area == "Booking" and i == 0 else "todo",
                      1 if i else hours - n + 1, area=area) for i in range(n)]
    if not estimates:
        for row in rows:
            del row["estimate_hours"]
    return rows


def test_the_approved_mock_up_s_numbers():
    live = page(summary(mockup_tasks()))["live"]
    assert live["basis"] == "hours"
    assert live["complete"] == {"percent": 57, "percent_by_tasks": 61, "hours_done": 80,
                                "hours_total": 140, "tasks_done": 28, "tasks_total": 46,
                                "partial": False}
    assert live["forecast"] == {"state": "known", "likely": "2026-03-24", "earliest": "2026-03-21",
                                "latest": "2026-04-01", "hours_left": 60, "hours_per_day": 5,
                                "pace_days": 14}
    assert live["recent"] == {"last_7_days": {"hours": 49, "tasks": 7},
                              "7_days_before": {"hours": 21, "tasks": live["recent"][
                                  "7_days_before"]["tasks"]}, "undated": 0}
    assert [(a["name"], a["likely"]) for a in live["areas"]] == [
        ("Accounts", None), ("Booking", "2026-03-14"), ("Payments", "2026-03-18"),
        ("Reminders", "2026-03-20"), ("Reports", "2026-03-24")]
    assert live["timeline"] == [
        {"area": "Accounts", "start": "2026-02-23", "finish": "2026-03-12", "state": "done"},
        {"area": "Booking", "start": None, "finish": "2026-03-14", "state": "started"},
        {"area": "Payments", "start": "2026-03-14", "finish": "2026-03-18", "state": "planned"},
        {"area": "Reminders", "start": "2026-03-18", "finish": "2026-03-20", "state": "planned"},
        {"area": "Reports", "start": "2026-03-20", "finish": "2026-03-24", "state": "planned"}]


def test_the_chart_goes_back_to_the_recorded_times():
    """Every finished task has a recorded time, so the days before the history are filled."""
    chart = page(summary(mockup_tasks()))["chart"]
    assert chart["unit"] == "hours" and chart["recorded_until"] is None
    assert [p["done"] for p in chart["days"]] == DONE[1:]
    assert chart["days"][0] == {"day": "2026-02-23", "done": 2, "planned": None}
    assert chart["days"][-1] == {"day": "2026-03-12", "done": 80, "planned": 140}


# --- completion --------------------------------------------------------------------------


def test_one_missing_estimate_counts_by_tasks_and_forecasts_nothing():
    rows = mockup_tasks()
    del rows[-1]["estimate_hours"]
    for tasks in (rows, mockup_tasks(estimates=False)):
        got = page(summary(tasks))
        live = got["live"]
        assert live["basis"] == "tasks" and live["complete"]["percent"] == 61
        assert live["complete"]["hours_total"] is None and live["complete"]["hours_done"] is None
        assert live["forecast"] == {"state": "no_estimates", "likely": None, "earliest": None,
                                    "latest": None, "hours_left": None, "hours_per_day": None,
                                    "pace_days": 14}
        assert live["timeline"] is None and all(a["likely"] is None for a in live["areas"])
        assert got["chart"]["unit"] == "tasks" and got["chart"]["days"][-1]["done"] == 28


def test_skipped_tasks_are_no_work():
    live = page(summary([task("a", "done", 1), task("b", "skipped"), task("c", hours=1)]))["live"]
    assert live["complete"]["percent"] == 50 and live["complete"]["tasks_total"] == 2
    assert live["task_states"] == {"done": 1, "in_progress": 0, "blocked": 0, "failed": 0,
                                   "todo": 1, "skipped": 1}


def test_a_run_in_an_open_phase_is_not_finished_when_its_listed_tasks_are():
    """Conductor lists the tasks of a phase when the phase begins (seen in a real run)."""
    done = [task("a", "done", 5, completed_at=NOW - DAY)]
    first = {"label": "1", "name": "Plan", "started_at": NOW - DAY, "completed_at": NOW - 60}
    second = {"label": "2", "name": "Design", "started_at": NOW - 60}
    live = page(summary(done, phases=[first, second]))["live"]
    assert live["forecast"]["state"] == "goes_on"
    assert live["complete"]["percent"] is None and live["complete"]["percent_by_tasks"] is None
    assert (live["complete"]["tasks_done"], live["complete"]["tasks_total"]) == (1, 1)
    # Work that is left keeps its share, and a closed last phase is the end.
    half = page(summary([*done, task("b", hours=5)], phases=[first, second]))["live"]
    assert half["complete"]["percent"] == 50 and half["forecast"]["state"] != "goes_on"
    ended = page(summary(done, phases=[first, {**second, "completed_at": NOW}]))["live"]
    assert ended["complete"]["percent"] == 100 and ended["forecast"]["state"] == "finished"
    # Between two phases none is open, but the gates ahead say that the run goes on.
    gap = page(summary(done, phases=[first], gates={"post_qa": "pending"}))["live"]
    assert gap["forecast"]["state"] == "goes_on" and gap["complete"]["percent"] is None
    past = page(summary(done, phases=[first], gates={"post_qa": "pass"}))["live"]
    assert past["forecast"]["state"] == "finished"
    started = page(summary(done, phases=[first], gates={"post_qa": "in_progress"}))["live"]
    assert started["forecast"]["state"] == "goes_on"
    # The conductor's own word that the run is over counts more than a phase it left open.
    over = page(summary(done, ended="finished", phases=[first, second]))["live"]
    assert over["forecast"]["state"] == "finished" and over["complete"]["percent"] == 100
    # A run that failed or was stopped is over, and never finished.
    for left in ({}, {"phases": [first]}, {"phases": [first, second]}):
        off = page(summary(done, ended="stopped", **left))["live"]
        assert off["forecast"]["state"] == "stopped" and off["complete"]["percent"] is None
        assert off["timeline"]
    # Only the exporter's two words count.
    for odd in (True, 1, "Finished", ["finished"], {}):
        assert page(summary(done, phases=[second], ended=odd))["live"]["ended"] is None
    # An earlier phase whose end was never written says nothing once a later one has ended.
    early = page(summary(done, phases=[{**first, "completed_at": None},
                                       {**second, "completed_at": NOW}]))["live"]
    assert early["forecast"]["state"] == "finished"
    # A phase without a start says nothing.
    unknown = page(summary(done, phases=[{"name": "Design"}]))["live"]
    assert unknown["forecast"]["state"] == "finished"


def test_a_waiting_gate_without_phases_counts_until_the_run_has_ended():
    done = [task("a", "done", 5, completed_at=NOW - DAY)]
    going = page(summary(done, gates={"qa": "pending"}))["live"]
    assert going["gates_ahead"] == 1 and going["forecast"]["state"] == "goes_on"
    ended = page(summary(done, ended="finished", gates={"qa": "pending"}))["live"]
    assert ended["gates_ahead"] == 0 and ended["forecast"]["state"] == "finished"


def test_a_run_that_says_finished_is_not_while_a_gate_waits():
    """The first completed step of phase 7 already gives "finished"."""
    done = [task("a", "done", 5, completed_at=NOW - DAY)]
    phases = [{"label": "7", "name": "Final Validation", "started_at": NOW - DAY}]
    for value in ("pending", "in_progress", "ambiguous"):
        live = page(summary(done, ended="finished", phases=phases,
                            gates={"post_deployment": value}))["live"]
        assert live["ended"] == "finished" and live["open_phase"] is None, value
        assert live["gates_ahead"] == 1 and live["forecast"]["state"] == "goes_on", value
        assert live["complete"]["percent"] is None, value
    over = page(summary(done, ended="finished", phases=phases,
                        gates={"post_deployment": "pass"}))["live"]
    assert over["forecast"]["state"] == "finished" and over["complete"]["percent"] == 100
    off = page(summary(done, ended="stopped", phases=phases,
                       gates={"post_deployment": "pending"}))["live"]
    assert off["forecast"]["state"] == "stopped" and off["gates_ahead"] == 0


def between_phases(ps, root: Path, **fields) -> dict:
    """The live part of a run as the exporter sends it: phase 1 has closed, phase 2 has not begun,
    and every task that is listed is done."""
    doc = {"project_name": "Shop", "current_phase": {"number": 1, "name": "Plan"},
           "current_step": {"number": 3, "name": "Requirements", "status": "completed"},
           "phase_history": [{"phase": 1, "name": "Plan", "started_at": "2026-03-10T08:00:00Z",
                              "completed_at": "2026-03-11T08:00:00Z"}],
           "verification_status": {"post_architect": None},
           "completed_tasks": [{"step": 1, "name": "Write the requirements",
                                "completed_at": "2026-03-11T07:00:00Z"}],
           "phases_planned": {"1": "Plan", "2": "Design", "3": "Build"}, **fields}
    put(root, "shop", {k: v for k, v in doc.items() if v is not None}, mtime=NOW - 60)
    return page(normalize(ps.scan(root), []))["live"]


def test_a_run_with_planned_phases_is_finished_only_when_it_says_so(tmp_path):
    ps = load()
    live = between_phases(ps, tmp_path)
    assert live["forecast"]["state"] == "goes_on" and live["plan_open"] == "later_phases"
    assert live["complete"]["percent"] is None
    listed = between_phases(ps, tmp_path, phases_planned=[
        {"number": n, "name": w} for n, w in ((1, "Plan"), (2, "Design"))])
    assert listed["plan_open"] == "later_phases" and listed["forecast"]["state"] == "goes_on"
    # In its last planned phase, or with a plan that cannot be used, it has not recorded its end.
    for plan in ({"1": "Plan"}, {"8": "Other"}, {}, "Plan, then build"):
        got = between_phases(ps, tmp_path, phases_planned=plan)
        assert got["plan_open"] == "no_end" and got["forecast"]["state"] == "goes_on", plan
    # A recorded end is the end when no later phase is planned, or when the plan cannot be used.
    for plan in ({"1": "Plan"}, {"8": "Other"}, {}, "Plan, then build"):
        over = between_phases(ps, tmp_path, workflow_complete=True, phases_planned=plan)
        assert over["forecast"]["state"] == "finished" and over["complete"]["percent"] == 100, plan
        assert over["plan_open"] is None, plan
    # A stopped run stays stopped, whatever its plan says.
    off = between_phases(ps, tmp_path, workflow_status="failed")
    assert off["forecast"]["state"] == "stopped" and off["plan_open"] is None
    # An older state file, without the plan, is read as before.
    old = between_phases(ps, tmp_path, phases_planned=None)
    assert old["forecast"]["state"] == "finished" and old["complete"]["percent"] == 100


def test_a_finished_phase_7_is_not_the_end_while_phase_8_is_planned(tmp_path):
    ps = load()
    plan = {"5": "Documentation", "7": "Final Validation", "8": "Release"}
    last = {"current_phase": {"number": 7, "name": "Final Validation"}}
    for end in ({}, {"workflow_complete": True}, {"workflow_status": "completed"}):
        live = between_phases(ps, tmp_path, phases_planned=plan, **last, **end)
        assert live["ended"] == "finished" and live["plan_open"] == "later_phases", end
        assert live["forecast"]["state"] == "goes_on" and live["complete"]["percent"] is None, end
    # Without phase 8, or without a plan, it is.
    for planned in ({"5": "Documentation", "7": "Final Validation"}, None):
        live = between_phases(ps, tmp_path, phases_planned=planned, **last)
        assert live["forecast"]["state"] == "finished" and live["complete"]["percent"] == 100


def test_100_percent_only_when_every_task_is_done():
    almost = [task("a", "done", 999), task("b", hours=1)]
    assert page(summary(almost))["live"]["complete"]["percent"] == 99
    # The hours are all done, one task without any is not.
    zero = [task("a", "done", 5), task("b", hours=0)]
    assert page(summary(zero))["live"]["complete"]["percent"] == 99
    done = [task("a", "done", 5, completed_at=NOW - DAY), task("b", "skipped", 9)]
    live = page(summary(done))["live"]
    assert live["complete"]["percent"] == 100
    assert (live["forecast"]["state"], live["forecast"]["likely"]) == ("finished", None)
    assert live["areas"][0]["finished"] == "2026-03-11"


def test_a_project_without_tasks_has_no_percentage():
    got = page(summary())
    live = got["live"]
    assert live["basis"] is None and live["complete"]["percent"] is None
    assert live["forecast"]["state"] == "no_tasks" and live["areas"] == [] and got["chart"] is None


def test_estimates_of_zero_for_everything_count_by_tasks():
    live = page(summary([task("a", "done", 0), task("b", hours=0)]))["live"]
    assert live["basis"] == "tasks" and live["complete"]["percent"] == 50


# --- the forecast ------------------------------------------------------------------------


def finished(n, day, hours=2):
    return [task(f"{day} {i}", "done", hours, completed_at=NOW - day * DAY) for i in range(n)]


def test_fewer_than_5_finished_tasks_is_not_enough():
    rows = [*finished(4, 1), task("left", hours=8)]
    assert page(summary(rows))["live"]["forecast"]["state"] == "not_enough"
    rows = [*finished(5, 1), task("left", hours=8)]
    assert page(summary(rows))["live"]["forecast"]["state"] == "known"


def test_no_finished_work_in_14_days_gives_no_date():
    known = page(summary([*finished(5, 13), task("left", hours=8)]))["live"]["forecast"]
    assert known["state"] == "known"
    old = page(summary([*finished(5, 14), task("left", hours=8)]))["live"]["forecast"]
    assert old["state"] == "no_recent_work" and old["likely"] is None


def test_a_week_without_work_leaves_the_latest_date_open():
    # 10 h in the last days: 14 h left at 10/14 a day; the best 7 days had all 10.
    got = page(summary([*finished(5, 2), *finished(1, 20), task("left", hours=14)]))["live"]["forecast"]
    assert (got["likely"], got["earliest"], got["latest"]) == ("2026-04-01", "2026-03-22", None)


def test_a_date_beyond_ten_years_is_not_a_date():
    got = page(summary([*finished(5, 2, 0.01), task("left", hours=10000)]))["live"]["forecast"]
    assert (got["state"], got["likely"]) == ("no_recent_work", None)


# --- what waits for whom, blockers, decisions --------------------------------------------


def request(n=1, created="2026-03-12T10:00:00Z") -> Request:
    return Request(id=f"{n:032x}", created=created, expires="2026-03-12T20:00:00Z", tool="Bash",
                   summary="git push", requester="agent", request_sha256="0" * 64)


def test_what_waits_for_whom():
    doc = summary(
        [task("Pay", "blocked", 14, id="T1", area="Payments", waiting_for="d-7",
              blocked_reason="No provider", blocked_since=NOW - 2 * DAY),
         task("Refund", "todo", 5, waiting_for="D-7"),
         task("Texts", "blocked", 3, waiting_for="Phone company", blocked_since=NOW - DAY),
         task("Colours", "blocked", 1, waiting_for="Owner"),
         task("Tests", "blocked", 2, blocked_reason="Flaky", blocked_since=NOW - 9 * DAY),
         task("Build", "in_progress", 6, area="Booking", started_at=NOW - 3600)],
        decisions=[{"id": "D-7", "text": "Which provider?", "open": True, "date": NOW - 3 * DAY},
                   {"id": "D-1", "text": "Old", "open": False, "choice": "x"}],
        decisions_total=2)
    live = page(doc, approvals=[request()])["live"]
    assert [(w["who"], w["kind"], w["title"], w["since"], w["tasks"], w["hours"])
            for w in live["waits"]["items"]] == [
        ("you", "decision", "Which provider?", NOW - 3 * DAY, 2, 19),
        ("you", "approval", "An agent wants to run a command", at("2026-03-12T10:00"), 0, 0),
        ("you", "task", "Colours", None, 1, 1),
        ("agent", "task", "Build", NOW - 3600, 1, 6),
        ("other", "task", "Texts", NOW - DAY, 1, 3)]
    assert live["waits"]["counts"] == {"you": 3, "agent": 1, "other": 1}
    assert live["waits"]["items"][-1]["detail"] == "Phone company"
    assert [(b["title"], b["reason"], b["since"], b["days"], b["waiting_for"])
            for b in live["blockers"]["items"]] == [
        ("Tests", "Flaky", NOW - 9 * DAY, 9, None), ("Pay", "No provider", NOW - 2 * DAY, 2, "d-7"),
        ("Texts", None, NOW - DAY, 1, "Phone company"), ("Colours", None, None, None, "Owner")]
    assert live["blockers"]["total"] == 4
    assert [d["id"] for d in live["decisions"]["items"]] == ["D-7", "D-1"]


def test_a_task_does_not_wait_for_a_decision_that_is_made():
    doc = summary([task("Build", "in_progress", 1, waiting_for="D-1"),
                   task("Later", "todo", 1, waiting_for="D-1")],
                  decisions=[{"id": "D-1", "text": "Old", "open": False}], decisions_total=1)
    waits = page(doc)["live"]["waits"]
    assert waits["counts"] == {"you": 0, "agent": 1, "other": 0}
    assert waits["items"][0]["title"] == "Build"


def test_long_lists_are_cut_and_say_so():
    rows = [task(f"b{i}", "blocked", 1, area=f"a{i}") for i in range(80)]
    live = page(summary(rows))["live"]
    assert len(live["blockers"]["items"]) == 50 and live["blockers"]["total"] == 80
    # The areas past the limit are one more area, so the sum stays right.
    assert len(live["areas"]) == 24 and live["areas"][-1]["name"] == "Other areas"
    assert sum(a["tasks_total"] for a in live["areas"]) == 80


# --- the states of "Empty, old and failed data" ------------------------------------------


def test_no_project():
    got = page({**BASE, "current": None}, approvals=[request()])
    assert (got["state"], got["word"], got["live"], got["chart"]) == ("empty", "No run yet",
                                                                     None, None)
    assert got["approvals_waiting"] == 1


@pytest.mark.parametrize("kwargs, state, word", [
    ({"checked": NOW - 31}, "stale", "Stale"), ({"fetched": NOW - 31}, "stale", "Stale"),
    ({"state": "red", "reason": "no route"}, "down", "Not reachable")])
def test_old_data_is_never_shown_as_live(kwargs, state, word):
    doc = summary(mockup_tasks())
    history = {**recorded((doc["current"], NOW - 600)), "seen_at": NOW - 40}
    got = page(doc, history, **kwargs)
    assert (got["state"], got["word"], got["live"]) == (state, word, None)
    assert got["line"] and got["fix"] and got["last_good"]
    # Only the recorded chart stays, and says until when.
    assert got["chart"]["recorded_until"] == NOW - 40 and got["chart"]["days"][-1]["done"] == 80
    assert got["title"] == "Example"
    text = json.dumps({**got, "chart": None})
    assert "Booking" not in text and "2026-03-24" not in text


def test_not_reachable_before_anything_was_recorded():
    got = page(None, state="red", reason="no route")
    assert (got["state"], got["live"], got["chart"], got["title"]) == ("down", None, None, None)


def test_checking_shows_nothing_yet():
    got = status_page(band_view(None, ProjectCache(), NOW, when, ""), None, [], "", NOW)
    assert (got["state"], got["live"], got["chart"]) == ("checking", None, None)


@pytest.mark.parametrize("ago, days, text", [
    (60, 0, "Last change 1 min ago"), (5 * DAY + 5, 5, "Last change 5 days ago"),
    (-500, 0, "Last change just now")])
def test_an_unchanged_project_is_a_normal_page_with_its_age(ago, days, text):
    got = page(summary(mockup_tasks(), updated=NOW - ago))
    assert got["state"] == "run"
    assert got["live"]["last_change"] == {"at": NOW - ago, "days": days, "text": text}


def test_the_plan_file_s_time_counts_as_a_change():
    got = page(summary([task("a")], updated=NOW - 9 * DAY, plan={"updated_at": NOW - DAY}))
    assert got["live"]["last_change"]["days"] == 1


def test_an_older_exporter_keeps_the_page_working():
    """No progress, or one this version cannot read: the band's own fields still work and the
    page says why it has no more."""
    for progress in (None, 5, [], {"tasks": "x"}, {"tasks": [{"state": "done"}]},
                     {"tasks": [], "tasks_total": -1}):
        raw = {**BASE, "current": {"folder": "p", "updated_at": NOW, "tasks": {}, "name": "E",
                                   "progress": progress}}
        doc = normalize(raw, [])
        assert doc["current"]["progress"] is None and doc["current"]["name"] == "E"
        got = page(doc)
        assert (got["state"], got["live"]) == ("run", None)
        assert "different versions" in got["line"] and got["fix"]


def test_a_newer_exporter_s_unknown_fields_and_states_are_harmless():
    doc = summary([{**task("a", "paused", 1), "colour": "red"}], future={"x": 1})
    assert doc["current"]["progress"]["tasks"][0]["state"] == "todo"
    assert "colour" not in doc["current"]["progress"]["tasks"][0]


def test_a_partial_summary_is_shown_and_marked_and_not_recorded(store):
    doc = summary([task("a", "done", 1)], tasks_total=1200, partial=True, problems=["why"])
    history = ProjectHistory(store)
    history.record(doc["current"], NOW)
    assert history.view("p") is None and os.listdir(store.root) == []
    live = page(doc)["live"]
    assert live["problems"] == ["why"]
    assert live["partial"] == {"listed": 1, "total": 1200, "text": (
        "Only 1 of 1,200 tasks could be read. The numbers here cover those tasks only.")}


def test_no_percentage_of_a_partial_summary_looks_complete():
    """A plan file that could not be used: how many tasks are missing is not known."""
    rows = [{**t, "state": "done"} for t in mockup_tasks()]
    got = page(summary(rows, partial=True), recorded((cur(rows), NOW - 60)))
    live = got["live"]
    assert live["partial"] == {"listed": 46, "total": None, "text": (
        "Some tasks could not be read or told apart. The numbers here cover the 46 tasks "
        "listed.")}
    assert live["complete"]["partial"] is True
    assert live["complete"]["percent"] is live["complete"]["percent_by_tasks"] is None
    assert live["complete"]["tasks_done"] == 46
    assert {a["percent"] for a in live["areas"]} == {None}
    assert {a["state"] for a in live["areas"]} == {"started"}
    # Hours that are missing would make any date too early.
    assert (live["forecast"]["state"], live["forecast"]["likely"]) == ("partial", None)
    assert live["timeline"] is None
    # The chart is the recorded one, as nothing of this summary is recorded.
    assert got["chart"]["recorded_until"] == NOW - 60
    assert page(summary(rows))["live"]["partial"] is None


@pytest.mark.parametrize("field, percent, state", [
    ("completed_tasks", 100, "finished"), ("task_queue", None, "partial")])
def test_tasks_that_share_a_name_are_named_on_the_page(tmp_path, field, percent, state):
    """Finished ones hide no work, so the numbers stay; two that are left can be one or two."""
    exporter = load()
    put(tmp_path, "p", {field: ["Tests", "Tests"]}, mtime=NOW - 60)
    live = page(normalize(exporter.scan(tmp_path), []))["live"]
    assert live["complete"]["tasks_total"] == 1 and live["complete"]["percent"] == percent
    assert live["forecast"]["state"] == state and "share a name" in live["problems"][0]


@pytest.mark.parametrize("field, value", [
    ("estimate_hours", "5"), ("estimate_hours", True), ("estimate_hours", -1),
    ("estimate_hours", 10 ** 400), ("estimate_hours", float("nan")), ("completed_at", 1.5),
    ("completed_at", 10 ** 30), ("completed_at", -5), ("name", None), ("area", 5)])
def test_the_home_app_checks_the_exporter_s_answer_again(field, value):
    assert summary([{**task("a", "done", 1), field: value}])["current"]["progress"] is None


def test_secrets_are_redacted_before_anything_is_stored_or_shown(store):
    doc = summary([task(f"use {SECRET}", "blocked", 1, area=SECRET, blocked_reason=SECRET,
                        waiting_for=SECRET)], secrets=[SECRET],
                  decisions=[{"text": SECRET, "open": True, "owner": SECRET}], decisions_total=1,
                  releases=[{"version": SECRET, "summary": SECRET}], releases_total=1,
                  phases=[{"name": SECRET}], problems=[SECRET])
    history = ProjectHistory(store)
    history.record(doc["current"], NOW)
    stored = (store.root / "project-history-0.json").read_text()
    assert SECRET not in stored and "[redacted]" in stored
    assert SECRET not in json.dumps(page(doc, history.view("p")))


# --- the history: what changed between two summaries -------------------------------------


def test_the_first_summary_is_a_starting_point_not_news():
    doc = recorded((cur(mockup_tasks()), NOW))
    assert doc["events"] == [] and doc["began_at"] == NOW
    assert doc["days"] == [{"day": "2026-03-12", "tasks_done": 28, "tasks_total": 46,
                            "hours_done": 80, "hours_total": 140}]


def test_task_changes_are_events():
    before = [task("a"), task("b", "in_progress"), task("c", "blocked"), task("d", "in_progress"),
              task("e", "done"), task("f", "todo"), task("g", "in_progress")]
    after = [task("a", "in_progress"), task("b", "done"), task("c", "in_progress"),
             task("d", "blocked", blocked_reason="No keys"), task("e", "in_progress"),
             task("f", "skipped"), task("g", "failed")]
    doc = recorded((cur(before), NOW - 60), (cur(after), NOW))
    assert sorted((e["kind"], e["text"]) for e in doc["events"]) == [
        ("blocked", "Blocked: d. No keys"), ("done", "Finished: b"), ("failed", "Failed: g"),
        ("reopened", "Opened again: e"), ("skipped", "Skipped: f"), ("started", "Started: a"),
        ("unblocked", "No longer blocked: c")]
    assert {e["at"] for e in doc["events"]} == {NOW}


def test_a_task_is_the_same_by_id_and_by_name():
    """A task that gains an id, is renamed or changes case is neither new nor removed."""
    doc = recorded((cur([task("Sign in"), task("Old name", id="T2")]), NOW - 60),
                   (cur([task("sign in", id="T1"), task("New name", id="t2")]), NOW))
    assert doc["events"] == []


def test_tasks_without_a_name_do_not_come_and_go():
    doc = recorded((cur([task("unnamed"), task("unnamed")]), NOW - 60),
                   (cur([task("unnamed"), task("unnamed")]), NOW))
    assert doc["events"] == []


def test_a_changed_plan_says_what_it_did_to_the_percentage():
    before = [task("a", "done", 5), task("b", hours=5)]
    doc = recorded((cur(before), NOW - 120), (cur([*before, task("c", hours=10)]), NOW - 60),
                   (cur([before[0], task("c", hours=20)]), NOW))
    assert texts(doc, "plan") == [
        "1 task added (20 h planned, before 10 h). Complete: 25%, before 50%",
        "1 task removed, 1 estimate changed (25 h planned, before 20 h). Complete: 20%, "
        "before 25%"]


def test_a_finished_task_that_leaves_the_file_is_no_change_of_plan():
    doc = recorded((cur([task("a", "done", 5), task("b", hours=5)]), NOW - 60),
                   (cur([task("b", hours=5)]), NOW))
    assert doc["events"] == []


def test_decision_gate_and_release_events():
    before = cur([task("a")], gates={"tests": "pending"}, decisions_total=2,
                 decisions=[{"id": "D-1", "text": "Which?", "open": True},
                            {"id": "D-2", "text": "Other?", "open": True}],
                 releases=[{"version": "0.1", "released_at": NOW - DAY}, {"version": "0.2"}],
                 releases_total=2)
    after = cur([task("a")], gates={"tests": "pass", "review": "fail"}, decisions_total=2,
                decisions=[{"id": "D-3", "text": "New?", "open": True},
                           {"id": "D-1", "text": "Which?", "open": False, "choice": "This one"}],
                releases=[{"version": "0.2", "released_at": NOW - 5},
                          {"version": "0.1", "released_at": NOW - DAY}], releases_total=2)
    doc = recorded((before, NOW - 60), (after, NOW))
    assert sorted((e["kind"], e["text"]) for e in doc["events"]) == [
        ("decision", "Decided: Which? Choice: This one"),
        ("decision", "New open decision: New?"), ("decision", "No longer open: Other?"),
        ("gate", "Gate review: fail"), ("gate", "Gate tests: pass, before pending"),
        ("release", "Released: 0.2")]
    assert next(e["at"] for e in doc["events"] if e["kind"] == "release") == NOW - 5


def test_many_changes_at_once_do_not_fill_the_list():
    rows = [task(f"t{i}") for i in range(300)]
    doc = recorded((cur(rows), NOW - 60), (cur([{**r, "state": "done"} for r in rows]), NOW))
    assert len(texts(doc, "done")) == 11 and texts(doc, "done")[-1] == "Finished: 290 more tasks"


def test_the_events_and_days_are_bounded():
    doc = None
    start = NOW - 500 * DAY
    for i in range(500):
        doc = advance(doc, cur([task("a", "done" if i % 2 else "todo", 1)]), start + i * DAY)
    assert len(doc["events"]) == MAX_EVENTS == 200 and len(doc["days"]) == MAX_DAYS == 400
    assert doc["days"][-1]["day"] == projectstatus.day_of(start + 499 * DAY)
    assert [e["at"] for e in doc["events"]] == sorted(e["at"] for e in doc["events"])


def test_the_time_a_task_was_finished():
    """The recorded time; else the first time it was seen finished; unknown for a task that
    was finished before the history began. A time in the future is not believed."""
    doc = recorded((cur([task("old", "done"), task("a"), task("b"), task("c")]), NOW - DAY),
                   (cur([task("old", "done"), task("a", "done"), task("c", "done",
                         completed_at=NOW + 9 * DAY),
                         task("b", "done", completed_at=NOW - 7200)]), NOW - 3600),
                   (cur([task("old", "done"), task("a", "done"), task("c", "done"),
                         task("b", "done")]), NOW))
    done = {t["name"]: t["done_at"] for t in doc["tasks"]}
    assert done == {"old": None, "a": NOW - 3600, "b": NOW - 7200, "c": NOW - 3600}


def test_the_history_after_a_clock_that_went_back_holds_no_future():
    doc = recorded((cur([task("a")]), NOW + 5 * DAY), (cur([task("a")]), NOW))
    assert [d["day"] for d in doc["days"]] == ["2026-03-12"]


def test_the_history_alone_gives_a_forecast_and_a_chart():
    """No recorded times in the state: the days come from what the home app saw."""
    names = [f"t{i}" for i in range(20)]
    history = None
    for i in range(11):
        rows = [task(n, "done" if k < i else "todo", 2) for k, n in enumerate(names)]
        history = advance(history, cur(rows), NOW - (10 - i) * DAY)
    got = page(summary(rows), history)
    assert got["live"]["forecast"]["state"] == "known"
    assert got["live"]["recent"]["last_7_days"] == {"hours": 14, "tasks": 7}
    assert [p["done"] for p in got["chart"]["days"]] == [2 * i for i in range(11)]
    assert got["live"]["events"]["items"][0]["text"] == "Finished: t9"


def test_days_the_home_app_was_off_repeat_the_day_before():
    rows = [task("a", "done", 1), task("b", hours=1)]
    history = recorded((cur(rows), NOW - 3 * DAY), (cur([*rows, task("c", hours=1)]), NOW))
    days = page(summary([*rows, task("c", hours=1)]), history)["chart"]["days"]
    assert [(d["done"], d["planned"]) for d in days] == [(1, 2), (1, 2), (1, 2), (1, 3)]


def test_the_history_of_another_project_is_not_used():
    history = recorded((cur([task("a", "done")], folder="other"), NOW - DAY))
    assert len(page(summary([task("a", "done")]), history)["chart"]["days"]) == 1


# --- the history on the data volume ------------------------------------------------------


def files(store: Store) -> list[str]:
    return sorted(os.listdir(store.root))


def test_the_history_survives_a_restart_and_is_private(store):
    history = ProjectHistory(store)
    history.record(cur([task("a")]), NOW - DAY)
    history.record(cur([task("a", "done")]), NOW)
    assert files(store) == ["project-history-0.json"]
    assert (store.root / files(store)[0]).stat().st_mode & 0o777 == 0o600
    again = ProjectHistory(store).view("p")
    assert again["days"] == history.view("p")["days"] and len(again["days"]) == 2
    assert texts(again) == ["Finished: a"] and again["seen_at"] == NOW


def test_nothing_is_written_while_nothing_changes(store, monkeypatch):
    writes = []
    real = store.write
    monkeypatch.setattr(store, "write", lambda *a: (writes.append(a[0]), real(*a)))
    history = ProjectHistory(store)
    morning = at("2026-03-12T01:00")
    for i in range(50):
        history.record(cur([task("a")]), morning + i * 10)
    assert len(writes) == 1 and history.view("p")["seen_at"] == morning + 490
    history.record(cur([task("a")]), morning + DAY)  # a new day has its own total
    assert len(writes) == 2


def test_each_project_has_its_own_file_and_the_oldest_makes_room(store):
    history = ProjectHistory(store)
    for i in range(SLOTS + 1):
        history.record(cur([task("a")], folder=f"p{i}"), NOW + i)
    assert files(store) == [f"project-history-{i}.json" for i in range(SLOTS)] and SLOTS == 8
    assert history.view("p0") is None and history.view("p8")["folder"] == "p8"
    assert history.view(None)["folder"] == "p8"
    assert ProjectHistory(store).view(None)["folder"] == "p8"


@pytest.mark.parametrize("content", [
    b"", b"{", b"[]", b"[" * 100_000, b"\xff", b'{"schema": "bp-project-history/1"}',
    b'{"schema": "bp-project-history/1", "folder": "p", "title": "p", "began_at": 1, '
    b'"recorded_at": 1, "days": [{"day": 5}], "events": [], "tasks": [], "decisions": [], '
    b'"gates": {}, "releases": []}'])
def test_a_damaged_file_is_named_kept_and_never_stops_the_page(store, capsys, content):
    store.write("project-history-0.json", content)
    history = ProjectHistory(store)
    history.record(cur([task("a")]), NOW)
    assert "project-history-0.json" in capsys.readouterr().err
    assert history.view("p")["folder"] == "p"
    assert (store.root / "project-history-0.json").read_bytes() == content
    assert files(store) == ["project-history-0.json", "project-history-1.json"]


def test_a_newer_version_s_files_are_left_alone(store):
    """After a way back to this version: unknown files are neither read nor replaced."""
    for i in range(SLOTS):
        store.write(f"project-history-{i}.json", b'{"schema": "bp-project-history/2"}')
    history = ProjectHistory(store)
    history.record(cur([task("a")]), NOW)
    assert history.view("p") is None
    assert all((store.root / n).read_bytes() == b'{"schema": "bp-project-history/2"}'
               for n in files(store))


def test_a_failed_write_loses_no_event_and_is_logged_once(store, monkeypatch, capsys):
    history = ProjectHistory(store)
    history.record(cur([task("a")]), NOW - 60)
    real = store.write

    def full(*args):
        raise StoreError("cannot write: no space")
    monkeypatch.setattr(store, "write", full)
    for i in range(3):
        history.record(cur([task("a", "done")]), NOW - 50 + i)
    assert capsys.readouterr().err.count("no space") == 1
    monkeypatch.setattr(store, "write", real)
    history.record(cur([task("a", "done")]), NOW)
    assert texts(ProjectHistory(store).view("p")) == ["Finished: a"]


def test_a_crash_while_writing_leaves_the_old_file(store, monkeypatch):
    history = ProjectHistory(store)
    history.record(cur([task("a")]), NOW - 60)
    before = (store.root / "project-history-0.json").read_bytes()

    class Killed(BaseException):
        pass

    def die(*args, **kwargs):
        raise Killed
    monkeypatch.setattr("bphome.store.os.rename", die)
    with pytest.raises(Killed):
        history.record(cur([task("a", "done")]), NOW)
    assert (store.root / "project-history-0.json").read_bytes() == before


def test_the_largest_history_stays_within_one_file(store):
    wide = "\U0001F600" * 100
    rows = [task(f"{i}{wide}", hours=1, area=wide, id=f"{i}{wide}") for i in range(1000)]
    history = ProjectHistory(store)
    history.record(cur(rows), NOW - 60)
    for i in range(30):
        flip = [{**r, "state": "done" if (i + k) % 2 else "todo"} for k, r in enumerate(rows)]
        history.record(cur(flip), NOW + i)
    size = (store.root / "project-history-0.json").stat().st_size
    assert size <= projectstatus.MAX_FILE == 2 * 1024 * 1024
    assert ProjectHistory(store).view("p")["days"] == history.view("p")["days"]


# --- approvals in the events --------------------------------------------------------------


def decided(event: str, rid: str, second: int = 0) -> str:
    return (f"2026-03-10T09:00:{second:02d}Z bphome {event} id={rid} by={'x' * 22} "
            "ip=10.0.0.1\n")


def test_a_decision_not_saved_takes_back_the_latest_one_of_its_request_only():
    a, b = "a" * 32, "b" * 32
    log = (decided("approval-not-saved", a) + decided("approval-approve", a, 1)
           + decided("approval-deny", b, 2) + decided("approval-deny", a, 3)
           + decided("approval-approve", b, 4) + decided("approval-not-saved", a, 5))
    assert [e["text"] for e in approval_events(log)] == [
        "Approval granted: request aaaaaaaa", "Approval denied: request bbbbbbbb",
        "Approval granted: request bbbbbbbb"]
    log += decided("approval-not-saved", a, 6) + decided("approval-not-saved", a, 7)
    assert [e["text"] for e in approval_events(log)] == [
        "Approval denied: request bbbbbbbb", "Approval granted: request bbbbbbbb"]


def test_a_full_audit_log_of_decisions_not_saved_is_read_quickly():
    line = len(decided("approval-approve", "0" * 32))
    n = 4 * ROTATE_BYTES // line // 2
    log = "".join(decided("approval-approve", f"{i:032x}") for i in range(n)) \
        + "".join(decided("approval-not-saved", f"{n + i:032x}") for i in range(n))
    began = time.process_time()
    assert len(approval_events(log)) == n
    assert time.process_time() - began < 0.5


def test_approvals_come_from_the_audit_log(store):
    a, b, by = "a" * 32, "b" * 32, "x" * 22
    old = f"2026-03-10T09:00:00Z bphome approval-approve id={a} by={by} ip=10.0.0.1\n"
    new = (f"2026-03-11T09:00:00Z bphome approval-deny id={b} by={by} ip=10.0.0.1\n"
           "2026-03-11T09:00:01Z bphome login-ok ip=10.0.0.1\nhalf a li\n"
           f"2026-03-11T10:00:00Z bphome approval-approve id={b} by={by} ip=10.0.0.1\n"
           f"2026-03-11T10:00:00Z bphome approval-not-saved id={b} by={by} ip=10.0.0.1\n")
    assert approval_log(store) == ""
    store.write("audit.log.1", old.encode())
    store.write("audit.log", new.encode())
    items = page(summary([task("a")]), log=approval_log(store))["live"]["events"]["items"]
    assert items == [
        {"at": at("2026-03-11T09:00"), "kind": "approval", "text": "Approval denied: request "
         "bbbbbbbb"},
        {"at": at("2026-03-10T09:00"), "kind": "approval", "text": "Approval granted: request "
         "aaaaaaaa"}]
    assert "10.0.0.1" not in json.dumps(items) and by not in json.dumps(items)


# --- from the state file to the page -----------------------------------------------------


@pytest.fixture
def source(monkeypatch, tmp_path, store):
    """(run, history, cache): run(doc, now) is one round of the band's real source."""
    secrets_dir = tmp_path / "bphome"
    secrets_dir.mkdir()
    (secrets_dir / "project-state-token").write_text("EXAMPLE-project-state-token-value")
    (secrets_dir / "project-state-token").chmod(0o640)
    cache, history, box = ProjectCache(), ProjectHistory(store), {}

    async def fake_get(host, port, path, headers=(), limit=65536):
        return 200, json.dumps(box["doc"]).encode()
    monkeypatch.setattr(probes, "http_get", fake_get)
    fetch = band_source(SecretStore(secrets_dir), cache, clock=lambda: box["now"],
                        history=history)

    def run(doc, now):
        box.update(doc=doc, now=now)
        return asyncio.run(fetch.fn())[BAND_ENTRY]
    run.fetch, run.box = fetch.fn, box
    return run, history, cache


def test_from_the_files_to_the_page(source, tmp_path):
    run, history, cache = source
    exporter, work = load(), tmp_path / "work"
    state = {"project_name": "Example", "task_queue": [
        {"id": "T1", "description": "One", "status": "in_progress", "area": "A"}]}
    put(work, "p", state, mtime=NOW - 120)
    (work / "p" / "project-plan.json").write_text(json.dumps({
        "schema": "bp-project-plan/1", "tasks": [{"id": "T1", "estimate_hours": 3},
                                                 {"name": "Manual", "estimate_hours": 1}]}))
    os.utime(work / "p" / "project-plan.json", (NOW - 300, NOW - 300))
    assert run(exporter.scan(work), NOW - 100).state == "green"
    state["task_queue"][0]["status"] = "completed"
    put(work, "p", state, mtime=NOW - 60)
    assert run(exporter.scan(work), NOW).state == "green"
    live = page(cache.summary, history.view("p"))["live"]
    assert live["complete"]["percent"] == 75 and live["last_change"]["at"] == NOW - 60
    assert [e["text"] for e in live["events"]["items"]] == ["Finished: One"]


def test_the_band_does_not_depend_on_the_history(source, store, monkeypatch, capsys):
    run, history, cache = source

    def broken(*args):
        raise RuntimeError("unexpected")
    monkeypatch.setattr(projectstatus, "advance", broken)
    raw = {**BASE, "current": {"folder": "p", "updated_at": NOW, "tasks": {}, "name": "E",
                               "progress": {"tasks": [], "tasks_total": 0}}}
    assert run(raw, NOW).state == "green" and cache.fetched_at == NOW
    assert "RuntimeError" in capsys.readouterr().err


def test_1000_tasks_with_every_secret_are_checked_quickly():
    """The check runs every 10 s: it must stay far below the collector's 4 s."""
    secrets = [f"EXAMPLE-{i:02d}-" + "s" * 40 for i in range(30)]
    rows = [task(f"Build the part number {i} of the example application", "blocked", 1,
                 id=f"T-{i}", area="Foundation", blocked_reason="Waits for the other part",
                 waiting_for="D-1") for i in range(1000)]
    start = time.process_time()
    assert summary(rows, secrets=secrets)["current"]["progress"]["tasks_total"] == 1000
    assert time.process_time() - start < 2


# --- the wiring --------------------------------------------------------------------------


def test_the_project_view_hands_its_page_the_status(tmp_path, monkeypatch):
    """A signed-in GET /project gives the template status_page()'s answer as
    ``project_status``, from the band's cache, the recorded history, the waiting
    approvals and the audit log."""
    from bphome.approvals import Approvals
    from test_bphome_gate import STEPS, World, home_app
    seen = []

    def spy(*args):
        seen.append(status_page(*args))
        return seen[-1]
    monkeypatch.setattr(home_app, "status_page", spy)
    monkeypatch.setattr(Approvals, "pending", lambda self: [request()])
    (tmp_path / "bphome").mkdir()
    doc, cache = summary(mockup_tasks()), ProjectCache()
    data = Store(tmp_path / "data")
    history = ProjectHistory(data)
    world = World(tmp_path, tmp_path / "bphome", project=cache, history=history,
                  approvals=Approvals(tmp_path / "requests", tmp_path / "decisions"))
    world.clock.t = NOW
    world.admin()
    world.steps(*STEPS)
    history.record(cur(mockup_tasks(), gates={"tests": "pending"}), NOW - DAY)
    history.record(cur(mockup_tasks(), gates={"tests": "pass"}), NOW - DAY + 60)
    data.write("audit.log", (f"2026-03-12T09:00:00Z bphome approval-deny id={'b' * 32} "
                             f"by={'x' * 22} ip=10.0.0.1\n").encode())
    cache.summary, cache.fetched_at = doc, NOW - 5
    world.collector.entries[BAND_ENTRY] = Entry(state="green", reason="ok", fix=None,
                                                checked_at=NOW - 5, last_good_at=NOW - 5)
    status, _, _ = world.get("/project", world.session())
    assert status == 200 and len(seen) == 1
    got = seen[0]
    assert got["live"]["complete"]["percent"] == 57 and got["approvals_waiting"] == 1
    assert [e["text"] for e in got["live"]["events"]["items"]] == [
        "Approval denied: request bbbbbbbb", "Gate tests: pass, before pending"]
    assert got["chart"]["days"][-2]["planned"] == 140
    # No answer from the exporter: the recorded chart alone.
    world.clock.t = NOW + 60
    assert world.get("/project", world.session())[0] == 200
    assert (seen[1]["state"], seen[1]["live"]) == ("stale", None)
    assert seen[1]["chart"]["recorded_until"] == NOW - DAY + 60


def test_serve_records_the_history_the_page_reads():
    source = (REPO / "home" / "bphome" / "app.py").read_text()
    assert "history = ProjectHistory(Store())" in source
    assert source.count("history=history") == 2  # the band's source and the app


# --- after the review of 2026-12-24: never more than the data supports -------------------


def test_old_finished_work_without_a_date_is_not_today_s():
    """A plan file adds 50 finished tasks of 8 h: they count as done, and in no day's pace, no
    recent work and no "Finished" event."""
    before = [*finished(5, 3), *finished(1, 20), task("left", hours=40)]
    old = [task(f"old {i}", "done", 8) for i in range(50)]
    history = recorded((cur(before), NOW - 60), (cur([*before, *old]), NOW))
    assert texts(history) == ["50 finished tasks added (452 h planned, before 52 h)"]
    live = page(summary([*before, *old]), history)["live"]
    assert live["complete"]["hours_done"] == 412 and live["complete"]["percent"] == 91
    assert live["recent"]["last_7_days"] == {"hours": 10, "tasks": 5}
    assert live["forecast"]["hours_per_day"] == 0.71


def test_a_task_first_seen_at_work_has_no_time_and_no_event():
    history = recorded((cur([task("a")]), NOW - 60),
                       (cur([task("a"), task("b", "in_progress"), task("c", "done")]), NOW))
    assert texts(history) == ["1 task added, 1 finished task added (3 planned, before 1)"]
    assert [(t["started_at"], t["done_at"]) for t in history["tasks"]] == [(None, None)] * 3


@pytest.mark.parametrize("lost", [{"decisions": [], "decisions_total": 0},
                                  {"releases": [], "releases_total": 0}])
def test_a_list_out_of_form_for_one_summary_makes_no_events(lost):
    full = {"decisions": [{"id": "D-1", "text": "Which?", "open": True}], "decisions_total": 1,
            "releases": [{"version": "0.1", "released_at": NOW - DAY}], "releases_total": 1}
    good, bad = cur([task("a")], **full), cur([task("a")], **{**full, **lost, "unread": [
        next(iter(lost))]})
    assert texts(recorded((good, NOW - 60), (bad, NOW - 30), (good, NOW))) == []
    # Nor when the first summary of all is the one that could not be read.
    assert texts(recorded((bad, NOW - 30), (good, NOW))) == []
    assert page({**BASE, "current": bad})["live"]["unread"] == [next(iter(lost))]


def test_a_clock_that_is_early_for_a_moment_costs_no_day(store, capsys):
    history = ProjectHistory(store)
    history.record(cur([task("a")]), NOW - 2 * DAY)
    history.record(cur([task("b")]), NOW)
    before = files(store), history.view("p")["days"]
    for i in range(3):
        history.record(cur([task("c")]), at("2020-01-01") + i)
    assert (files(store), history.view("p")["days"]) == before
    assert capsys.readouterr().err.count("clock") == 1
    history.record(cur([task("c")]), NOW + 60)
    assert len(ProjectHistory(store).view("p")["days"]) == 2


def test_a_clock_that_was_ahead_is_left_after_a_day(store):
    """Until then nothing is recorded, and no day or event of the future is shown."""
    history = ProjectHistory(store)
    history.record(cur([task("a")]), NOW - DAY)
    history.record(cur([task("a", "done")]), NOW + 900 * DAY)
    now = [task("a", "done"), task("b")]
    got = page(summary(now), history.view("p", NOW))
    assert [d["day"] for d in got["chart"]["days"]] == ["2026-03-11", "2026-03-12"]
    assert got["live"]["events"]["items"] == []
    stale = page(None, history.view("p", NOW), state="red")
    assert stale["chart"]["recorded_until"] <= NOW
    history.record(cur(now), NOW)
    assert history.view("p")["days"][-1]["day"] > "2028"
    history.record(cur(now), NOW + DAY)
    doc = ProjectHistory(store).view("p")
    assert [d["day"] for d in doc["days"]] == ["2026-03-11", "2026-03-13"]
    assert all(e["at"] <= NOW + DAY for e in doc["events"])


def test_a_project_of_the_future_makes_room_first_and_is_not_the_last_one(store):
    history = ProjectHistory(store)
    for i in range(SLOTS):
        history.record(cur([task("a")], folder=f"p{i}"), NOW + (900 * DAY if i == 3 else i - 60))
    assert history.view(None, NOW)["folder"] == "p7"
    history.record(cur([task("a")], folder="new"), NOW)
    assert history.view("p3") is None and history.view("p0") is not None


def test_only_dated_work_of_the_14_days_counts_as_five_finished_tasks():
    rows = [*[task(f"old {i}", "done", 2) for i in range(4)], *finished(1, 0),
            task("left", hours=8)]
    end = page(summary(rows))["live"]["forecast"]
    assert (end["state"], end["likely"], end["hours_left"]) == ("not_enough", None, 8)


def test_a_young_project_is_divided_by_its_own_days():
    # 10 h on the first of 10 days: 1 h a day, not 10/14.
    rows = [*finished(5, 9), task("left", hours=10, area="A")]
    live = page(summary(rows))["live"]
    assert live["forecast"] == {"state": "known", "likely": "2026-03-22", "earliest": "2026-03-19",
                                "latest": None, "hours_left": 10, "hours_per_day": 1,
                                "pace_days": 10}
    assert live["areas"][-1]["likely"] == "2026-03-22"


def test_a_project_younger_than_a_week_has_no_earliest_or_latest_date():
    end = page(summary([*finished(5, 1), task("left", hours=10)]))["live"]["forecast"]
    assert (end["likely"], end["earliest"], end["latest"]) == ("2026-03-14", None, None)


def test_finished_work_without_a_date_leaves_the_age_of_a_project_open():
    """The project is older than its dates say, so its pace is not called faster."""
    rows = [*finished(5, 1), task("undated", "done", 1), task("left", hours=10)]
    end = page(summary(rows))["live"]["forecast"]
    assert end["likely"] == "2026-03-26" and end["hours_per_day"] == 0.71


def test_unfinished_tasks_without_hours_left_have_no_date():
    end = page(summary([*finished(5, 1), task("left", "blocked", 0)]))["live"]["forecast"]
    assert (end["state"], end["likely"]) == ("no_hours_left", None)


def test_a_file_dated_in_the_future_is_not_just_now():
    last = page(summary([task("a")], updated=NOW + DAY))["live"]["last_change"]
    assert last["text"] == "The project's files are dated in the future"
    # The other file's time is believed.
    got = page(summary([task("a")], updated=NOW + DAY, plan={"updated_at": NOW - DAY}))
    assert got["live"]["last_change"]["text"] == "Last change 1 day ago"


# The files, when reading them fails.


def test_a_read_error_that_passes_does_not_start_a_project_again(store, capsys):
    ProjectHistory(store).record(cur([task("a")]), NOW - DAY)
    path = store.root / "project-history-0.json"
    path.chmod(0o604)  # refused by the reader's rule, as an I/O error would be
    history = ProjectHistory(store)
    assert history.view("p") is None
    for i in range(3):
        history.record(cur([task("a", "done")]), NOW - 90 + i)
    assert files(store) == ["project-history-0.json"]
    assert capsys.readouterr().err.count("tried again") == 1
    path.chmod(0o600)
    history.record(cur([task("a", "done")]), NOW)
    assert files(store) == ["project-history-0.json"]
    assert len(history.view("p")["days"]) == 2 and texts(history.view("p")) == ["Finished: a"]


def test_a_file_that_stays_unreadable_is_not_waited_for_longer_than_a_day(store):
    (store.root / "project-history-0.json").symlink_to("/dev/null")
    history = ProjectHistory(store)
    history.record(cur([task("a")]), NOW)
    assert history.view("p") is None
    history.record(cur([task("a")]), NOW + DAY)
    assert files(store) == ["project-history-0.json", "project-history-1.json"]
    assert (store.root / "project-history-0.json").is_symlink()


def test_of_two_files_of_one_project_the_newest_is_kept(store):
    old, new = (recorded((cur([task("a")], name=n), t))
                for n, t in (("old", NOW - 9 * DAY), ("new", NOW - DAY)))
    for slot, doc in ((0, old), (5, new)):
        store.write(f"project-history-{slot}.json", json.dumps(doc).encode())
    history = ProjectHistory(store)
    history.record(cur([task("a", "done")], name="new"), NOW)
    assert history.view("p")["began_at"] == NOW - DAY
    assert json.loads((store.root / "project-history-0.json").read_text())["title"] == "old"
    assert ProjectHistory(store).view("p")["days"] == history.view("p")["days"]


def bounded_call(call, seconds=5):
    """The answer of ``call`` in a thread that must end: a lock that waits would hang."""
    out = []
    thread = threading.Thread(target=lambda: out.append(call()), daemon=True)
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), "still waiting"
    return out[0]


def test_neither_the_page_nor_the_collector_waits_for_the_files(store):
    ProjectHistory(store).record(cur([task("a")]), NOW - 60)
    history = ProjectHistory(store)
    with history._lock:
        assert bounded_call(lambda: history.view("p")) is None
        bounded_call(lambda: history.record(cur([task("a", "done")]), NOW))
    assert history.view("p")["events"] == []


def test_an_unexpected_error_leaves_the_page_without_a_history(store, monkeypatch, capsys):
    def broken(*args):
        raise RuntimeError("unexpected")
    monkeypatch.setattr(store, "read", broken)
    assert ProjectHistory(store).view("p") is None
    assert "RuntimeError" in capsys.readouterr().err


# Behaviour that no test noticed when it was changed.


def test_a_new_project_takes_nothing_of_the_one_it_replaces(store):
    history = ProjectHistory(store)
    for i in range(SLOTS):
        history.record(cur([task("a")], folder=f"p{i}"), NOW - 2 * DAY + i)
    history.record(cur([task("a")], folder="new"), NOW)
    doc = history.view("new")
    assert (doc["began_at"], len(doc["days"]), doc["events"]) == (NOW, 1, [])


def test_a_damaged_file_that_is_replaced_is_a_good_one(store):
    store.write("project-history-0.json", b"{")
    history = ProjectHistory(store)
    for i in range(SLOTS):  # the last of them takes the damaged file
        history.record(cur([task("a")], folder=f"p{i}"), NOW - 60 + i)
    history.record(cur([task("a")], folder="new"), NOW)
    assert history.view(f"p{SLOTS - 1}") is not None and history.view("p0") is None


def test_the_band_waits_a_second_at_most_for_the_history(source, monkeypatch):
    _, history, cache = source
    assert project.RECORD_WAIT_S == 1
    monkeypatch.setattr(project, "RECORD_WAIT_S", 0.05)
    release, done = threading.Event(), []

    def slow(*args):
        release.wait(10)
        done.append(True)
    monkeypatch.setattr(history, "record", slow)
    fetch = source[0].fetch

    async def one_round():
        try:
            return (await asyncio.wait_for(fetch(), 5))[BAND_ENTRY].state, list(done)
        finally:
            release.set()
    source[0].box.update(doc={**BASE, "current": {
        "folder": "p", "updated_at": NOW, "tasks": {}, "name": "E",
        "progress": {"tasks": [], "tasks_total": 0}}}, now=NOW)
    assert asyncio.run(one_round()) == ("green", [])


def test_a_total_above_the_tasks_sent_is_partial_whatever_the_exporter_says():
    assert cur([task("a")], tasks_total=2)["progress"]["partial"] is True
    assert cur([task("a")], tasks_total=1)["progress"]["partial"] is False


def test_a_release_is_news_on_its_day_not_before():
    release = {"releases": [{"version": "1.0", "released_at": NOW}], "releases_total": 1}
    before = recorded((cur([task("a")]), NOW - 120), (cur([task("a")], **release), NOW - 60))
    assert before["events"] == [] and before["releases"] == []
    assert texts(advance(before, cur([task("a")], **release), NOW)) == ["Released: 1.0"]


def test_gates_out_of_form_are_kept_from_the_summary_before():
    good = cur([task("a")], gates={"tests": "pass"})
    doc = recorded((good, NOW - 60), (cur([task("a")]), NOW - 30))
    assert doc["gates"] == {"tests": "pass"}
    assert texts(advance(doc, good, NOW)) == []


def test_a_decision_missing_from_a_cut_list_is_not_closed():
    first = [{"id": f"D-{i}", "text": f"Question {i}?", "open": True} for i in range(2)]
    doc = recorded((cur([task("a")], decisions=first, decisions_total=2), NOW - 60),
                   (cur([task("a")], decisions=first[1:], decisions_total=70), NOW))
    assert texts(doc) == []


def test_two_ids_with_one_name_are_two_tasks_for_the_history_too():
    doc = recorded((cur([task("Tests", id="a")]), NOW - 60),
                   (cur([task("Tests", "done", id="b")]), NOW))
    assert texts(doc, "done") == [] and doc["tasks"][0]["done_at"] is None


def test_a_start_in_the_future_is_not_believed():
    doc = recorded((cur([task("a", "in_progress", started_at=NOW + DAY)]), NOW))
    assert doc["tasks"][0]["started_at"] is None


def test_a_history_too_large_without_events_is_an_error_not_an_endless_loop(monkeypatch):
    doc = recorded((cur([task("a")]), NOW - 60), (cur([task("a", "done")]), NOW))
    assert len(doc["events"]) == 1
    monkeypatch.setattr(projectstatus, "MAX_FILE", 10)
    with pytest.raises(StoreError):
        bounded_error(lambda: projectstatus.encode(doc))


def bounded_error(call):
    """As bounded_call, for a call that must raise."""
    def caught():
        try:
            return call()
        except StoreError as exc:
            return exc
    if isinstance(got := bounded_call(caught), StoreError):
        raise got


def test_the_chart_has_400_days_at_most_and_starts_with_what_was_done_before():
    """Older work is in the first day's number, not lost."""
    history = recorded((cur([task("a", "done", 1), task("b", hours=1)]), NOW - 600 * DAY),
                       (cur([task("a", "done", 1), task("b", hours=1)]), NOW - DAY))
    chart = page(summary([task("a", "done", 1), task("b", hours=1)]), history)["chart"]
    assert len(chart["days"]) == MAX_DAYS and chart["days"][0]["done"] == 1
    rows = [task("a", "done", 1, completed_at=NOW - 600 * DAY),
            task("b", "done", 2, completed_at=NOW - 3 * DAY), task("c", hours=1)]
    days = page(summary(rows))["chart"]["days"]
    assert len(days) == MAX_DAYS and (days[0]["done"], days[-1]["done"]) == (1, 3)


def test_the_days_before_the_history_need_every_task_s_date():
    rows = [task("a", "done", 1, completed_at=NOW - 3 * DAY), task("b", "done", 1),
            task("c", hours=1)]
    assert len(page(summary(rows))["chart"]["days"]) == 1


# --- the second review -------------------------------------------------------------------


def test_the_likely_finish_is_never_outside_its_own_range():
    """Work on both ends of 8 to 13 days is in no 7 days in a row as a whole, so the whole time
    can be faster, or slower, than each of its weeks."""
    rows = [task("a", "done", 30, completed_at=NOW - 7 * DAY),
            *(task(f"b{i}", "done", 6, completed_at=NOW) for i in range(5)), task("c", hours=100)]
    end = page(summary(rows))["live"]["forecast"]
    assert (end["pace_days"], end["likely"]) == (8, "2026-03-26")
    assert (end["earliest"], end["latest"]) == ("2026-03-26", "2026-04-05")


def test_every_forecast_of_random_histories_is_in_order():
    rnd, known, open_end, spans = random.Random(20261224), 0, 0, set()
    for _ in range(1500):
        age = rnd.randint(1, 30)
        rows = [task(f"d{i}", "done", rnd.choice((0.25, 1, 3, 8, 40, 400)),
                     completed_at=NOW - rnd.choice((0, age, rnd.randint(0, age))) * DAY)
                for i in range(rnd.randint(5, 14))]
        rows += [task(f"t{i}", hours=rnd.choice((0.5, 2, 30, 900)), area=f"A{i % 3}")
                 for i in range(rnd.randint(1, 5))]
        live = page(summary(rows))["live"]
        end = live["forecast"]
        if end["state"] != "known":
            continue
        known += 1
        spans.add(end["pace_days"])
        assert (end["earliest"] is None) == (end["pace_days"] < 7), end
        assert end["earliest"] is None or end["earliest"] <= end["likely"], end
        if end["latest"] is None:
            open_end += 1
        else:
            assert end["likely"] <= end["latest"], end
        assert max(a["likely"] for a in live["areas"] if a["likely"]) == end["likely"]
    assert known > 1000 and open_end > 50 and spans == set(range(1, 15))


def test_a_decision_that_names_another_owner_waits_for_that_owner():
    asked = [{"id": f"D-{i}", "text": f"Q{i}", "open": True, **({"owner": o} if o else {})}
             for i, o in enumerate((None, "Owner", "USER", "Security team"))]
    live = page(summary([task("Pay", "blocked", 2, waiting_for="D-3")], decisions=asked,
                        decisions_total=4))["live"]
    assert [(w["who"], w["title"], w["detail"], w["tasks"]) for w in live["waits"]["items"]] == [
        ("you", "Q0", None, 0), ("you", "Q1", "Owner", 0), ("you", "Q2", "USER", 0),
        ("other", "Q3", "Security team", 1)]
    assert live["waits"]["counts"] == {"you": 3, "agent": 0, "other": 1}
    assert [d["who"] for d in live["decisions"]["items"]] == ["you", "you", "you", "other"]


def test_a_history_file_too_large_loses_its_oldest_events_and_nothing_else(monkeypatch):
    doc = recorded((cur([task("a")]), NOW - DAY), (cur([task("a", "done")]), NOW))
    doc["events"] = [{"at": NOW - 100 + i, "kind": "done", "text": f"event {i} " + "x" * 200}
                     for i in range(100)]
    before = json.loads(json.dumps(doc))
    monkeypatch.setattr(projectstatus, "MAX_FILE", 12_000)
    data = projectstatus.encode(doc)
    kept = json.loads(data)
    assert len(data) <= 12_000 and 10 < len(kept["events"]) < 100
    assert kept["events"] == before["events"][-len(kept["events"]):]
    assert {**kept, "events": None} == {**before, "events": None}


@pytest.mark.parametrize("owner, who", [
    (None, "you"), ("Owner", "you"), ("The owner", "you"), ("the user", "you"),
    ("TBD", "you"), ("nobody", "you"), ("none", "you"), ("Agent", "you"), ("-", "you"),
    ("you.", "you"), ("Operator", "you"), ("the operator", "you"), ("the admin", "you"), ("Ann", "other"),
    ("Security team", "other"), ("the owner of the shop", "other")])
def test_an_open_decision_waits_for_the_one_it_names(owner, who):
    doc = summary([task("Build", "todo", 2)], decisions=[
        {"id": "D-1", "text": "Which one?", "open": True, "owner": owner}], decisions_total=1)
    waits = page(doc)["live"]["waits"]
    assert [w["who"] for w in waits["items"]] == [who]
    assert waits["named"] == (who == "other")


def test_too_few_finished_tasks_are_the_reason_even_without_recent_work():
    doc = summary([*finished(3, 40), task("Build", "todo", 5)])
    assert page(doc)["live"]["forecast"]["state"] == "not_enough"


def test_two_entries_of_one_id_are_not_new_in_every_summary():
    rows = [task("Build", "done", 5, id="T1"), task("Build", "failed", 5, id="T1")]
    doc = recorded(*[(summary(rows)["current"], NOW - back * 60) for back in (3, 2, 1)])
    assert texts(doc) == texts(recorded((summary(rows)["current"], NOW - 180)))
