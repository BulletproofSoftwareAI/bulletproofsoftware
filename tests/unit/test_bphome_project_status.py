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
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "home"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bphome import probes, projectstatus  # noqa: E402
from bphome.approvals import Request  # noqa: E402
from bphome.collector import Entry  # noqa: E402
from bphome.project import BAND_ENTRY, ProjectCache, band_source, band_view, normalize  # noqa: E402
from bphome.projectstatus import (MAX_DAYS, MAX_EVENTS, SLOTS, ProjectHistory, advance,  # noqa: E402
                                  approval_log, status_page)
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
                     "phases": [], "plan": None, "problems": [], **progress}}}, list(secrets))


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
                                "latest": "2026-04-01", "hours_left": 60, "hours_per_day": 5}
    assert live["recent"] == {"last_7_days": {"hours": 49, "tasks": 7},
                              "7_days_before": {"hours": 21, "tasks": live["recent"][
                                  "7_days_before"]["tasks"]}}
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
                                    "latest": None, "hours_left": None, "hours_per_day": None}
        assert live["timeline"] is None and all(a["likely"] is None for a in live["areas"])
        assert got["chart"]["unit"] == "tasks" and got["chart"]["days"][-1]["done"] == 28


def test_skipped_tasks_are_no_work():
    live = page(summary([task("a", "done", 1), task("b", "skipped"), task("c", hours=1)]))["live"]
    assert live["complete"]["percent"] == 50 and live["complete"]["tasks_total"] == 2
    assert live["task_states"] == {"done": 1, "in_progress": 0, "blocked": 0, "failed": 0,
                                   "todo": 1, "skipped": 1}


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
    got = page(summary([*finished(5, 2), task("left", hours=14)]))["live"]["forecast"]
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
        ("you", "approval", "Bash", at("2026-03-12T10:00"), 0, 0),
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
        "Only 1 of 1200 tasks could be read. The numbers here cover those tasks only.")}


def test_no_percentage_of_a_partial_summary_looks_complete():
    """A plan file that could not be used: how many tasks are missing is not known."""
    rows = [{**t, "state": "done"} for t in mockup_tasks()]
    got = page(summary(rows, partial=True), recorded((cur(rows), NOW - 60)))
    live = got["live"]
    assert live["partial"] == {"listed": 46, "total": None, "text": (
        "Some tasks could not be read. The numbers here cover the 46 that could.")}
    assert live["complete"]["partial"] is True
    assert live["complete"]["percent"] == live["complete"]["percent_by_tasks"] == 99
    assert {a["percent"] for a in live["areas"]} == {99}
    assert {a["state"] for a in live["areas"]} == {"started"}
    # Hours that are missing would make any date too early.
    assert (live["forecast"]["state"], live["forecast"]["likely"]) == ("partial", None)
    assert live["timeline"] is None
    # The chart is the recorded one, as nothing of this summary is recorded.
    assert got["chart"]["recorded_until"] == NOW - 60
    assert page(summary(rows))["live"]["partial"] is None


def test_tasks_that_share_a_name_are_named_on_the_page(tmp_path):
    exporter = load()
    put(tmp_path, "p", {"completed_tasks": ["Tests", "Tests"]}, mtime=NOW - 60)
    live = page(normalize(exporter.scan(tmp_path), []))["live"]
    assert live["complete"]["tasks_total"] == 1
    assert "share a name" in live["problems"][0]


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


def test_a_clock_that_went_back_drops_the_future():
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
