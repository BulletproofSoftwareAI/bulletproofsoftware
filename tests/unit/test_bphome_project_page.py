"""The project status page, /project (home/bphome/projectpage.py, templates/project.html): what
the reader sees in each state, the charts' geometry and their tables, and that the workspace's
text stays text. The numbers behind it: test_bphome_project_status.py.

Offline: the page is rendered by the app from a normalized summary and a recorded history.
"""

from __future__ import annotations

import html
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_bphome import home, home_app, run_round, secrets_dir  # noqa: E402,F401
from test_bphome_band import CONTROL, HOSTILE  # noqa: E402
from test_bphome_project_status import (DAY, NOW, at, finished, mockup_tasks, page,  # noqa: E402
                                        recorded, request, summary, task)

from bphome import projectpage  # noqa: E402
from bphome.project import band_view, normalize  # noqa: E402
from bphome.projectpage import page_view, picked  # noqa: E402

TEMPLATE = Path(home_app.STATIC_DIR).with_name("templates") / "project.html"


def drawn(doc, history=None, query=None, now=NOW, approvals=(), **kwargs) -> str:
    """The page's own part, rendered from a summary as the app renders it."""
    from test_bphome_project_status import band
    b = band(doc, now, **kwargs)
    status = page(doc, history, now, approvals, **kwargs)
    return home_app._TEMPLATES.get_template("project.html").render(
        nav=home_app.NAV, current="/project", title="Project", lights=[], healthy=1, total=1,
        overall="green", sign_out=None, band=b, band_empty=home_app.BAND_EMPTY, project_status=status,
        view=page_view(status, b, picked(query or {}), now))


def plain(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]*>", " ", text)))


def panel(text: str, name: str) -> str:
    m = re.search(rf'<section class="panel[^"]*"[^>]* data-panel="{name}".*?</section>', text, re.S)
    assert m, (name, re.findall(r'data-panel="([^"]*)"', text))
    return m.group(0)


def panels(text: str) -> set[str]:
    return set(re.findall(r'<section class="panel[^"]*"[^>]* data-panel="([a-z-]+)"', text))


LIVE = {"project", "glance", "waits", "blockers", "progress", "areas", "timeline", "decisions",
        "events", "releases"}
MOCK = {"decisions": [{"id": "D-7", "text": "Which provider?", "open": True, "blocking": True,
                       "date": at("2026-03-10")},
                      {"id": "D-6", "text": "Add reports?", "open": False,
                       "date": at("2026-03-09"), "choice": "Yes, a small set",
                       "decided_by": "the owner"}],
        "decisions_total": 2,
        "releases": [{"version": "1.0"}, {"version": "0.2", "released_at": at("2026-03-07"),
                                          "summary": "Accounts"}],
        "releases_total": 2}


def mock(**more) -> dict:
    tasks = mockup_tasks()
    tasks[-1].update(state="blocked", blocked_reason="No keys yet", waiting_for="D-7",
                     blocked_since=at("2026-03-10"))
    return summary(tasks, **{**MOCK, **more})


# --- the states --------------------------------------------------------------------------


def test_a_run_shows_every_section():
    text = drawn(mock(), approvals=[request(1)])
    assert panels(text) == LIVE
    glance = plain(panel(text, "glance"))
    assert "Complete 57%" in glance and "80 of 140 estimated hours, 28 of 46 tasks" in glance
    assert "Likely finish 24 Mar" not in glance or "Between" in glance
    assert "at the pace of the last 14 days" in glance
    assert "Waiting for you 2" in glance and "1 decision, 1 approval" in glance
    assert "Blocked 1 task" in glance
    assert "not predicted" in plain(panel(text, "progress"))
    assert "Last change" in plain(text) and "UTC" in plain(text)


def test_no_project_says_how_to_start_one_and_what_will_appear():
    text = drawn(summary() | {"current": None})
    assert panels(text) == {"project", "next", "decisions"}
    said = plain(text)
    assert "No run yet" in said and "/conductor-dev:conduct" in said
    assert "at least five finished tasks" in said and 'href="/terminal"' in panel(text, "next")


@pytest.mark.parametrize("kwargs, title", [
    ({"checked": NOW - 200, "fetched": NOW - 200}, "The current status is not known"),
    ({"state": "red", "reason": "project-state: no answer", "fetched": NOW - 200},
     "The project cannot be read")])
def test_old_data_is_never_drawn_as_live(kwargs, title):
    doc = mock()
    text = drawn(doc, recorded((doc["current"], NOW - DAY), (doc["current"], NOW - 200)),
                 approvals=[request(1)], **kwargs)
    assert panels(text) == {"project", "state", "progress"}
    said = plain(text)
    assert title in said and "Last good:" in said and "Fix:" in said
    assert "Progress, recorded until 12 Mar, 14:08" in said
    assert "1 approval waits for you" in said and 'href="/approvals"' in panel(text, "state")
    for hidden in ("Likely", "Waiting for you", "Which provider", "Booking", "%", "forecast"):
        assert hidden not in plain(panel(text, "state") + panel(text, "progress")), hidden


def test_down_before_anything_was_recorded_has_no_empty_chart():
    text = drawn(None, state="red", reason="no answer")
    assert panels(text) == {"project", "state"}
    assert "has not recorded any progress yet" in plain(text)


def test_checking_promises_nothing():
    text = drawn(None)
    assert "Asking for the current status" in text
    assert "progress" not in panels(text) and "glance" not in panels(text)
    assert "%" not in plain(panel(text, "project"))
    assert "Not known" in panel(text, "decisions") and "No run" not in panel(text, "decisions")


def test_an_older_exporter_keeps_the_decisions_and_says_why_the_rest_is_missing():
    doc = summary()
    doc["current"].update(progress=None, decisions_total=1, decisions=[
        {"text": "Pick a database", "id": None, "status": None, "owner": None, "blocking": False}])
    text = drawn(doc)
    assert panels(text) == {"project", "state", "decisions"}
    assert "different versions" in plain(panel(text, "state"))
    assert "Pick a database" in panel(text, "decisions")


def test_without_estimates_everything_is_counted_by_tasks():
    text = drawn(summary(mockup_tasks(estimates=False), **MOCK))
    glance = plain(panel(text, "glance"))
    assert "61%" in glance and "28 of 46 tasks" in glance and "timeline" not in panels(text)
    assert "Likely finish No forecast Tasks have no hour estimates." in glance
    assert plain(text).count("hour estimate") == 1, "said once"
    some = plain(panel(drawn(summary([*mockup_tasks(), task("new")])), "glance"))
    assert "some have no hour estimate" in some and "Needs an hour estimate on every task" in some
    assert "forecast" not in plain(panel(text, "progress")).lower()
    for name in panels(text) - {"project"}:
        assert not re.search(r"\d hours?\b", plain(panel(text, name))), name


def test_too_little_finished_work_says_so():
    text = drawn(summary([*finished(4, 1), task("open", hours=3)]))
    glance = plain(panel(text, "glance"))
    assert "Not known" in glance and "Not enough finished work yet" in glance
    assert "timeline" not in panels(text)


def test_no_date_says_whether_there_is_no_pace_or_too_much_left():
    idle = plain(panel(drawn(summary([*finished(6, 30), task("o", hours=3)])), "glance"))
    assert "No finished hours are recorded for the last 14 days" in idle
    far = plain(panel(drawn(summary([*finished(6, 1, 0.01), task("o", hours=9000)])),
                      "glance"))
    assert "more than ten years" in far


def test_a_week_without_work_leaves_the_latest_date_open_in_words():
    text = drawn(summary([*finished(1, 20), *finished(6, 1), task("o", hours=30)]))
    glance = plain(panel(text, "glance"))
    assert "at the earliest" in glance
    assert "None" not in plain(text).replace("None recorded", "")


def test_a_project_younger_than_a_week_gets_a_date_without_a_range():
    text = drawn(summary([*finished(6, 1), task("o", hours=30)]))
    glance = plain(panel(text, "glance"))
    assert "At the pace of the last 2 days" in glance and "need a week of work" in glance
    chart = panel(text, "progress")
    assert "Likely" in chart and "Earliest to latest" not in chart and 'class="fan"' not in chart
    assert "None" not in plain(text).replace("None recorded", "")


def test_finished_work_without_a_date_is_named_beside_the_recent_work():
    old = [{**t, "completed_at": None} for t in finished(3, 1)]
    glance = plain(panel(drawn(summary([*old, task("o", hours=3)])), "glance"))
    assert "0 hours finished" in glance and "3 finished tasks without a date" in glance


def test_unfinished_tasks_without_hours_left_get_no_date():
    glance = plain(panel(drawn(summary([*finished(6, 1), task("o", hours=0)])), "glance"))
    assert "Likely finish Not known" in glance and "no hours to count" in glance


def test_a_finished_project():
    text = drawn(summary(finished(6, 1)))
    glance = plain(panel(text, "glance"))
    assert "Complete 100%" in glance and "Likely finish Finished" in glance
    assert "Nothing waits" in plain(panel(text, "waits"))
    assert "Nothing is blocked" in plain(panel(text, "blockers"))
    assert "timeline" in panels(text)
    assert "predicted" not in text and "Forecast" not in panel(text, "timeline")


def test_a_partial_summary_says_so_before_any_number():
    doc = summary(mockup_tasks(), tasks_total=1200, partial=True)
    text = drawn(doc)
    said, glance = plain(text), plain(panel(text, "glance"))
    assert said.index("could be read") < said.index("Complete Not known")
    assert "Of the listed tasks: 80 of 140 estimated hours" in glance
    assert not re.search(r"\d%", re.sub(r"<svg.*?</svg>", "", panel(text, "glance"), flags=re.S))
    areas = panel(text, "areas")
    assert "Not known" in plain(areas) and "meter-line" not in areas
    assert "None of the listed tasks is blocked" in plain(panel(text, "blockers"))


def test_lists_that_could_not_all_be_read_do_not_look_empty_or_complete():
    doc = summary(mockup_tasks())
    doc["current"]["progress"]["unread"] = ["decisions", "releases"]
    text = drawn(doc)
    assert "Not readable" in panel(text, "decisions")
    assert "no releases" not in panel(text, "releases")
    for name in ("waits", "releases"):
        assert "could not be read" in plain(panel(text, name)), name
    doc = mock()
    doc["current"]["progress"]["unread"] = ["decisions"]
    decisions = plain(panel(drawn(doc), "decisions"))
    assert "Which provider?" in decisions and "not complete" in decisions


def test_a_run_without_tasks():
    text = drawn(summary())
    assert "Complete Not known" in plain(panel(text, "glance"))
    assert "None" not in plain(text).replace("None recorded", "")


def test_an_unchanged_project_names_the_days():
    text = drawn(summary(mockup_tasks(), updated=NOW - 5 * DAY))
    assert "Last change 5 days ago" in plain(text) and "glance" in panels(text)


# --- the charts --------------------------------------------------------------------------


def tables(text: str) -> list[list[list[str]]]:
    return [[[plain(c).strip() for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.S)]
             for row in re.findall(r"<tr>(.*?)</tr>", t, re.S)]
            for t in re.findall(r"<table.*?</table>", text, re.S)]


def test_every_chart_has_a_table_and_a_name():
    text = drawn(mock())
    for name in ("progress", "areas", "timeline"):
        part = panel(text, name)
        assert "<details" in part and "Show as a table" in part and tables(part), name
        # The timeline is a list with its names and dates as text; only its bars are a drawing.
        name_of = r'<ul aria-label="[^"]{20,}"' if name == "timeline" else \
            r'role="img" aria-label="[^"]{20,}"'
        assert re.search(name_of, part), name
        assert 'role="region"' in part and "<caption" in part, name
    progress = tables(panel(text, "progress"))[0]
    assert progress[0] == ["Day", "Hours done", "Hours planned"]
    assert progress[1] == ["12 Mar", "80", "140"], "the newest day first"
    assert len(progress) == 1 + len(page(mock())["chart"]["days"])
    areas = tables(panel(text, "areas"))[0]
    assert areas[0] == ["Area", "Complete", "Hours", "Tasks", "Blocked"]
    assert areas[1][:4] == ["Accounts", "100%", "80 of 80", "28 of 28"]
    timeline = tables(panel(text, "timeline"))[0]
    assert timeline[0] == ["Area", "Start", "Finish"]
    assert timeline[1] == ["Accounts", "23 Feb", "12 Mar"]
    assert timeline[2] == ["Booking", "Not known", "14 Mar (forecast)"], "started, but not when"
    assert timeline[3] == ["Payments", "14 Mar (forecast)", "18 Mar (forecast)"]


def numbers(value) -> list[float]:
    """Every coordinate in a chart's geometry."""
    if isinstance(value, dict):
        return [n for v in value.values() for n in numbers(v)]
    if isinstance(value, list):
        return [n for v in value for n in numbers(v)]
    if isinstance(value, float):
        return [value]
    if isinstance(value, str) and re.fullmatch(r"[MLHVZ0-9. -]+", value):
        return [float(n) for n in re.findall(r"-?[0-9.]+", value)]
    return []


def chart(doc, history=None, now=NOW, **kwargs):
    status = page(doc, history, now, **kwargs)
    return projectpage.progress_chart(status, now), projectpage.timeline_chart(status, now)


def test_the_progress_chart_ends_at_the_latest_date():
    c, _ = chart(mock())
    assert c["forecast"]["fan"] and c["today"] < c["forecast"]["likely"]["x"] <= 100
    assert c["marks"][-1]["reading"] == "12 Mar: 80 hours done, 140 planned"
    assert c["ticks"][0]["label"] and 3 <= len(c["ticks"]) <= 8
    assert c["rows"][0]["label"] == "0" and 3 <= len(c["rows"]) <= 7


@pytest.mark.parametrize("tasks, history", [
    ([task("one", "done", 0.01, completed_at=NOW - 5)], None),
    ([task("big", "todo", 9000)] * 3, None),
    ([*finished(6, 1), task("o", hours=9000)], None),          # years ahead
    ([*finished(6, 390), *finished(6, 1), task("o", hours=5)], None),
    ([task("old", "in_progress", 5, started_at=1), *finished(6, 1)], None),
    ([task("future", "done", 5, completed_at=NOW + 900 * DAY), *finished(6, 1)], None),
    (mockup_tasks(), None), (mockup_tasks(False), None)])
def test_the_geometry_stays_inside_the_chart(tasks, history):
    for drawing in chart(summary([dict(t) for t in tasks]), history):
        if drawing is None:
            continue
        found = numbers(drawing)
        assert found and all(-0.01 <= n <= 1000.01 for n in found), sorted(found)[:3] + sorted(found)[-3:]
        for tick in (drawing["ticks"], [r for r in drawing["rows"] if "label" in r]):
            assert len(tick) <= 9 and len({t["label"] for t in tick}) == len(tick), tick


def test_a_single_known_day_is_a_dash_and_not_nothing():
    assert projectpage.lines([None, (50.0, 9.0), None, (100.0, 5.0)], True) == \
        "M485.0 9.0H515.0M985.0 5.0H1000.0"


def test_the_label_of_the_last_day_is_clear_of_a_planned_line_close_to_it():
    end = chart(summary(finished(6, 1)))[0]["end"]
    assert end["dy"] == -10
    end = chart(summary([*finished(1, 1, 95), task("o", hours=5)]))[0]["end"]
    assert -30 < end["dy"] < -10


def test_a_long_history_keeps_every_day_in_the_table_and_bounds_the_marks():
    doc = summary([*finished(6, 399), task("o", hours=5)])
    c, _ = chart(doc)
    assert len(c["table"]) == 400 and len(c["marks"]) <= projectpage.MAX_MARKS
    assert c["marks"][-1]["reading"].startswith("12 Mar:")


def test_a_day_without_an_estimate_breaks_the_line_and_says_not_known():
    a = summary(mockup_tasks())["current"]
    mixed = summary([*mockup_tasks(), task("new")])["current"]
    history = recorded((a, NOW - 2 * DAY), (mixed, NOW - DAY), (a, NOW - 60))
    c, _ = chart(mock(), history)
    assert ["11 Mar", "Not known", "Not known"] in c["table"]
    assert "None" not in str(c["done"]) + str(c["planned"])


# --- filters -----------------------------------------------------------------------------


def test_the_filters_are_plain_links_and_only_known_choices_count():
    text = drawn(mock(), approvals=[request(1)], query={"waits": "you", "decisions": "open"})
    waits = panel(text, "waits")
    assert "Which provider?" in waits and "Booking 0" not in waits
    assert re.search(r'<a [^>]*href="/project\?waits=you&amp;decisions=open#waits"[^>]*'
                     r'aria-current="true"', waits), waits[:900]
    assert 'href="/project?decisions=open#waits"' in waits
    decisions = panel(text, "decisions")
    assert "Which provider?" in decisions and "Add reports?" not in decisions
    wild = '"><script>alert(1)</script>'
    text = drawn(mock(), query={"waits": wild, "events": "none", "decisions": wild, wild: "x"})
    assert "alert(1)" not in text and "Booking 0" in panel(text, "waits")


def test_the_events_filter_tells_tasks_from_the_rest():
    rows = [task("a", hours=2), task("b", hours=2)]
    later = [task("a", "blocked", 2), task("b", hours=2), task("c", hours=1)]
    releases = {"releases": [{"version": "0.2", "released_at": NOW - 90}], "releases_total": 1}
    history = recorded(
        (summary(rows, gates={"Review": "pending"})["current"], NOW - DAY),
        (summary(later, gates={"Review": "passed"}, **releases)["current"], NOW - 60))
    assert {e["kind"] for e in history["events"]} >= {"plan", "blocked", "gate", "release"}
    shown = {k: panel(drawn(mock(), history, {"events": k}), "events") for k in ("tasks", "rest")}
    assert ">Blocked</p>" in shown["tasks"] and ">Plan</p>" in shown["tasks"]
    assert ">Release</p>" in shown["rest"] and ">Gate</p>" in shown["rest"]
    assert not re.search(">(Release|Gate|Decision)</p>", shown["tasks"])
    assert not re.search(">(Blocked|Plan|Done)</p>", shown["rest"])


def test_every_kind_of_task_event_is_in_the_tasks_filter():
    from bphome import projectstatus
    assert set(projectstatus.WORDS) | {"plan"} == set(projectpage.TASK_EVENTS)


def test_a_filter_with_nothing_in_it_says_so():
    text = drawn(summary(mockup_tasks()), query={"waits": "other", "events": "tasks",
                                                 "decisions": "decided"})
    assert "Nothing waits for anybody by name" in plain(panel(text, "waits"))


# --- the workspace's text ----------------------------------------------------------------


class Tags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found: list[tuple[str, dict]] = []

    def handle_starttag(self, tag, attrs):
        self.found.append((tag, dict(attrs)))

    handle_startendtag = handle_starttag


MARK = "HOSTILE-MARK"
WILD = f'{MARK}" onfocus=x autofocus x="{HOSTILE}{{{{7*7}}}}</section></svg>&#34;'


def hostile() -> dict:
    tasks = [task(f"{WILD}{i}", state, 2, area=f"{i % 3}{WILD}", id=f"{i}{WILD}",
                  started_at=NOW - 3 * DAY, blocked_reason=WILD, waiting_for=who,
                  blocked_since=NOW - DAY)
             for i, (state, who) in enumerate([("in_progress", None), ("blocked", WILD),
                                               ("blocked", "owner"), ("todo", None)])]
    return summary([*finished(6, 1), *tasks], name=WILD, gates={WILD: WILD},
                   decisions=[{"id": WILD, "text": WILD, "open": o, "blocking": True,
                               "status": WILD, "owner": WILD, "choice": None if o else WILD,
                               "decided_by": WILD, "date": NOW - DAY} for o in (True, False)],
                   decisions_total=2,
                   releases=[{"version": WILD, "summary": WILD, "released_at": NOW - DAY},
                             {"version": WILD}], releases_total=2,
                   phases=[{"label": WILD, "name": WILD, "started_at": NOW - DAY}],
                   problems=[WILD])


def test_hostile_text_is_text_everywhere():
    doc = hostile()
    history = recorded((summary(name="x")["current"], NOW - DAY), (doc["current"], NOW - 60))
    text = drawn(doc, history, approvals=[request(1)])
    for name in LIVE - {"project", "glance", "progress"}:
        assert MARK in panel(text, name), name
    assert "49" not in re.findall(r"\{\{.*?\}\}|onfocus=x autofocus x=.{0,3}49", text)
    ours = Tags()
    ours.feed(text)
    base = Tags()
    base.feed(drawn(mock(), history, approvals=[request(1)]))
    assert {t for t, _ in ours.found} <= {t for t, _ in base.found}, "a tag from the workspace"
    for tag, attrs in ours.found:
        assert not {k for k in attrs if k.startswith("on")} and "style" not in attrs, (tag, attrs)
        assert "autofocus" not in attrs
        for key, value in attrs.items():
            assert MARK not in (value or ""), (tag, key)
        if "href" in attrs:
            assert re.fullmatch(r"(/[a-z.-]*)+(\?[a-z=&]+)?(#[a-z]+)?|#main", attrs["href"]), attrs


def test_control_and_direction_characters_do_not_reach_the_page():
    text = drawn(summary([task(f"name{CONTROL}", "in_progress", 1, area=f"area{CONTROL}")]))
    assert not re.search("[\x00-\x08\x1b\x85\u2028\u202e]", text)


def test_the_page_has_no_inline_style_or_script():
    text = TEMPLATE.read_text()
    assert not re.search(r"<style\b|\sstyle\s*=|\son[a-z]+\s*=", text, re.I)
    assert "|safe" not in text.replace(" ", "") and "Markup" not in text
    ids = re.findall(r'\sid="([^"]*)"', drawn(mock()))
    assert len(ids) == len(set(ids)), "an id twice"


def test_the_page_is_read_only():
    text = drawn(mock(), approvals=[request(1)])
    main = text[text.index('<main'):]
    assert "<form" not in main and "<input" not in main and "<button" not in main


# --- through the app ---------------------------------------------------------------------


def test_the_app_serves_the_page_with_its_filters(home, tmp_path):
    client, collector, clock, _ = home
    collector.project.next = {"schema": "bp-project-state/1", "other_runs": 0,
                              "more_runs": False, "skipped": [], "skipped_total": 0,
                              "current": {"folder": "p", "updated_at": clock.t, "name": "Demo",
                                          "tasks": {}, "progress": {
                                              "tasks": [{"name": "Write it", "state": "in_progress"},
                                                        {"name": "Ask", "state": "blocked",
                                                         "waiting_for": "the bank"}],
                                              "tasks_total": 2, "partial": False}}}
    run_round(collector)
    answer = client.get("/project")
    assert answer.status_code == 200
    assert answer.headers["content-security-policy"] == home_app.CSP
    assert "Write it" in panel(answer.text, "waits")
    other = client.get("/project?waits=other&waits=you&x=%00").text
    assert "/project?waits=" in other
    only = panel(client.get("/project?waits=other").text, "waits")
    assert "Ask" in only and "Write it" not in only


def test_the_chart_script_only_moves_a_mark():
    js = (Path(home_app.STATIC_DIR) / "project.js").read_text()
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", js, flags=re.S)
    for banned in ("innerHTML", "eval(", "fetch(", "XMLHttpRequest", "localStorage", "cookie",
                   "document.write", ".style", "http:", "https:", "new Function", "href"):
        assert banned not in code, banned
    for key in ("ArrowLeft", "ArrowRight", "Home", "End"):
        assert key in code
    assert "aria-valuetext" in code


# --- the second review -------------------------------------------------------------------


def test_a_doubtful_name_is_not_called_unread():
    text = drawn(summary(mockup_tasks(), partial=True))
    assert "Not everything could be read or told apart" in plain(panel(text, "partial"))
    assert "could not be read or told apart" in plain(panel(text, "glance"))
    assert not re.search(r"could (not )?be read(?! or told apart)", plain(text))


def test_on_a_partial_page_every_number_that_can_be_too_low_says_so():
    doc = mock(tasks_total=1200, partial=True)
    glance = panel(drawn(doc), "glance")
    tiles = {re.search(r'class="lab">([^<]*)', t).group(1): plain(t)
             for t in glance.split('<div class="tile')[1:]}
    for name in ("Waiting for you", "Blocked", "Last 7 days"):
        assert "Listed tasks only, may be incomplete" in tiles[name], name
    text = drawn(doc)
    for name in ("waits", "blockers"):
        assert "may be incomplete" in plain(panel(text, name)), name
    assert "46 listed tasks by state" in plain(panel(text, "areas"))
    assert "incomplete" not in plain(drawn(mock()))
    doc = mock(unread=["decisions"])
    assert "Some decisions could not be read" in plain(panel(drawn(doc), "glance"))


def test_a_decision_with_a_named_owner_waits_for_that_name():
    """The reader may be the one it names, so the page says the name and never "others"."""
    doc = summary(mockup_tasks(), decisions=[
        {"id": "D-1", "text": "Which key?", "open": True, "owner": "Security team"}],
        decisions_total=1)
    text = drawn(doc, query={"waits": "other"})
    said = plain(panel(text, "decisions"))
    assert "Waits for you" not in said and "Waits for Security team" in said
    assert "others" not in plain(text).lower()
    assert "Owner: Security team" in said
    glance = plain(panel(text, "glance"))
    assert "Waiting for you 0" in glance and "1 decision waits for a named owner" in glance
    assert 'href="/project?waits=other#waits"' in panel(text, "glance")
    waits = panel(text, "waits")
    assert "Which key?" in waits and "Named Decision D-1. Waits for Security team" in plain(waits)
    assert "Answer in the terminal" not in waits
    waits = plain(panel(drawn(doc, query={"waits": "you"}), "waits"))
    assert "Nothing waits for you." not in waits
    assert "Nothing is marked as waiting for you. 1 decision waits for a named owner." in waits


def test_the_named_decisions_are_counted_beside_yours():
    doc = summary(mockup_tasks(), decisions=[
        {"id": f"D-{i}", "text": f"Question {i}?", "open": True, "owner": owner}
        for i, owner in enumerate(["Ann", "Ben", None])], decisions_total=3)
    glance = plain(panel(drawn(doc), "glance"))
    assert "Waiting for you 1 1 decision" in glance
    assert "2 more decisions wait for a named owner" in glance
    assert "named owner" not in plain(drawn(summary(mockup_tasks())))


def test_a_long_or_hostile_owner_is_shortened_and_escaped():
    doc = summary(mockup_tasks(), decisions=[
        {"id": "D-1", "text": "A?", "open": True, "owner": "Ann " + "x" * 90},
        {"id": "D-2", "text": "B?", "open": True, "owner": "<b>Ben</b>"}], decisions_total=2)
    text = panel(drawn(doc), "decisions")
    assert "Waits for Ann " + "x" * 19 + "\u2026<" in text and "Owner: Ann " + "x" * 90 in text
    assert "Waits for &lt;b&gt;Ben&lt;/b&gt;" in text and "<b>Ben" not in text


def test_decisions_of_an_older_exporter_are_listed_not_assigned():
    """It sends the entries of open_decisions with any status, so nobody is said to wait."""
    doc = summary()
    doc["current"]["progress"] = None
    doc["current"]["decisions"] = [{"text": "A?", "id": "D-1", "status": "resolved",
                                    "owner": None, "blocking": True}]
    said = plain(panel(drawn(doc), "decisions"))
    assert "Listed as open" in said and "Status: resolved" in said and "Waits for" not in said


def test_a_release_dated_in_the_future_is_planned():
    doc = summary(mockup_tasks(), releases=[{"version": "9.0", "released_at": NOW + 3 * DAY},
                                            {"version": "0.2", "released_at": NOW - DAY}],
                  releases_total=2)
    text = drawn(doc)
    said = plain(panel(text, "releases"))
    assert "9.0 Planned 15 Mar" in said and "0.2 Released 11 Mar" in said
    assert "9.0" not in panel(text, "timeline") and "0.2" in panel(text, "timeline")


def test_all_tasks_skipped_is_not_a_run_without_tasks():
    text = drawn(summary([task("a", "skipped", 2), task("b", "skipped", 1)]))
    said = plain(text)
    assert "lists no tasks yet" not in said and "first tasks" not in said
    assert "All 2 tasks of the run are skipped" in plain(panel(text, "glance"))


@pytest.mark.parametrize("tasks, more", [
    ([], {}), ([], {"tasks_total": 3}), ([task("a", "skipped", 2)], {})],
    ids=["none listed", "none of three listed", "one skipped"])
def test_tasks_that_could_not_be_read_are_not_a_run_without_tasks(tasks, more):
    text = drawn(summary(tasks, partial=True, **more))
    said = plain(panel(text, "glance"))
    assert "Some tasks could not be read" in said and "so a date would be wrong" in said
    assert "lists no tasks yet" not in said and "only task of the run" not in said
    for name, rest in (("progress", "no progress to draw"), ("areas", "no area has work to count")):
        said = plain(panel(text, name))
        assert "Not everything could be read" in said and rest in said, said
        assert "Every task is skipped" not in said and "first tasks of the run" not in said


def test_a_run_in_a_phase_or_between_two_is_not_called_finished():
    text = drawn(summary([task("Set up", "done", completed_at=NOW - DAY)],
                         phases=[{"label": "2", "name": "Design", "started_at": NOW - DAY}]))
    said = plain(panel(text, "glance"))
    assert "Complete Not known" in said and "Of the tasks listed so far: 1 of 1 task" in said
    assert "Likely finish Not known The run is still in phase 2. Later phases can add tasks." in said
    assert "Finished" not in said and "Every task is done" not in said
    assert "percent of tasks listed so far" in plain(panel(text, "areas"))
    text = drawn(summary([task("Set up", "done", completed_at=NOW - DAY)], gates={"qa": "pending"},
                         phases=[{"label": "1", "name": "Plan", "started_at": NOW - DAY,
                                  "completed_at": NOW - 60}]))
    said = plain(panel(text, "glance"))
    assert "The run still has 1 gate ahead. Later phases can add tasks." in said
    assert "Finished" not in said and "100%" not in said
    for state, why in (("upcoming", "still has planned phases ahead"),
                       ("current", "has not recorded its end")):
        doc = summary([task("Set up", "done", completed_at=NOW - DAY)])
        doc["current"]["milestones"] = [{"label": "2", "name": "Design", "state": state}]
        said = plain(panel(drawn(doc), "glance"))
        assert f"Likely finish Not known The run {why}. Later phases can add tasks." in said
        assert "Complete Not known" in said and "Finished" not in said and "100%" not in said
    text = drawn(summary([task("Set up", "done", completed_at=NOW - DAY)], ended="stopped"))
    said = plain(panel(text, "glance"))
    assert "The run failed or was stopped before its end." in said and "Later phases" not in said
    assert "Finished" not in said and "Every task is done" not in said and "100%" not in said


@pytest.mark.parametrize("tasks, more", [
    (mockup_tasks(), {}),
    ([task("a", "done", completed_at=NOW - DAY), task("b", "pending")], {}),
    ([], {}),
    ([task("a", "skipped", 2)], {}),
    (mockup_tasks(), {"partial": True}),
], ids=["tasks left", "no estimates", "no tasks", "skipped", "partial"])
def test_a_stopped_run_has_no_share_and_no_date(tasks, more):
    going = drawn(summary(tasks, **more))
    assert "failed or was stopped" not in plain(going)
    text = drawn(summary(tasks, ended="stopped", **more))
    said = plain(panel(text, "glance"))
    assert "Complete Not known" in said
    assert "Likely finish Not known The run failed or was stopped before its end." in said
    assert "(forecast)" not in plain(text) and 'data-panel="timeline"' not in text


def test_a_time_in_the_future_is_not_the_start_of_a_wait():
    late = NOW + 80 * DAY
    doc = summary([task("Pay", "blocked", 2, blocked_since=late, blocked_reason="No key"),
                   task("Build", "in_progress", 2, started_at=late)],
                  decisions=[{"id": "D-1", "text": "A?", "open": True, "date": late},
                             {"id": "D-2", "text": "B?", "open": False, "date": late}],
                  decisions_total=2, phases=[{"label": "1", "started_at": late}])
    text = drawn(doc)
    assert "No key" in text and "A?" in text
    for name in ("waits", "blockers", "decisions"):
        assert "since" not in plain(panel(text, name)) and "31 May" not in panel(text, name), name


def test_the_timeline_s_dates_say_which_end_is_a_forecast():
    said = plain(panel(drawn(mock()), "timeline"))
    assert "Until 14 Mar (forecast)" in said
    assert "14 Mar to 18 Mar (forecast)" in said
    assert "23 Feb to 12 Mar" in said and "23 Feb to 12 Mar (forecast)" not in said


# --- the first run on real projects ------------------------------------------------------


@pytest.mark.parametrize("more", [{}, {"partial": True}])
def test_the_band_and_the_tiles_count_the_same_tasks(tmp_path, more):
    """A task_queue holds finished and blocked tasks that no other list has."""
    from test_project_state import load, put
    put(tmp_path, "p", {
        "project_name": "p", "completed_tasks": [{"id": f"c{i}", "name": f"c{i}"} for i in range(25)],
        "blocked_tasks": [], "failed_tasks": [], "task_queue": [
            *({"id": f"q{i}", "name": f"q{i}", "status": "completed"} for i in range(6)),
            {"id": "q7", "name": "q7", "status": "blocked"},
            {"id": "q8", "name": "q8", "status": "skipped"},
            {"id": "q9", "name": "q9", "status": "pending"}]}, mtime=NOW - 60)
    raw = load().scan(tmp_path)
    raw["current"]["progress"].update(more)
    text = drawn(normalize(raw, []))
    glance, top = plain(panel(text, "glance")), plain(panel(text, "project"))
    done, total = re.search(r"(\d+) of (\d+) tasks", glance).groups()
    assert (done, total) == ("31", "33")
    blocked = re.search(r"Blocked (\d+) task", glance).group(1)
    assert blocked == "1"
    label = "Listed tasks" if more else "Tasks"
    assert f"{label}: {done} done, {blocked} blocked, 0 failed" in top


def test_large_counts_have_one_number_format(tmp_path):
    from test_project_state import load, put
    put(tmp_path, "p", {"project_name": "p", "task_queue": [
        {"id": f"q{i}", "status": "completed"} for i in range(1000)]}, mtime=NOW - 60)
    text = plain(drawn(normalize(load().scan(tmp_path), [])))
    assert "1,000 of 1,000 tasks" in text and "Tasks: 1,000 done" in text
    assert "1,000 tasks by state" in text and "Done 1,000" in text and "1000" not in text


LONG = "Which of the two providers should take the payments of the first version, and who signs?"


def decided(n: int) -> list[dict]:
    return [{"id": f"D-{i}", "text": f"Decided {i}?", "open": False} for i in range(n)]


def test_open_decisions_come_first_and_only_five_decided_ones_are_shown():
    rows = [*decided(8), {"id": "O-1", "text": "Still open?", "open": True}]
    doc = summary(mockup_tasks(), decisions=rows, decisions_total=9)
    part = panel(drawn(doc), "decisions")
    shown, rest = part.split('<details class="more">')
    assert shown.index("Still open?") < shown.index("Decided 0?")
    assert shown.count("<strong>Decided ") == 5
    assert "<summary>Show 3 more</summary>" in rest
    assert all(f"Decided {i}?" in rest for i in (5, 6, 7))
    doc = summary(mockup_tasks(), decisions=decided(5), decisions_total=5)
    assert 'class="more"' not in panel(drawn(doc), "decisions")
    many = [{"id": f"O-{i}", "text": f"Open {i}?", "open": True} for i in range(8)]
    page = drawn(summary(decisions=many, decisions_total=8))
    assert 'class="more"' not in panel(page, "decisions"), "all open"


def test_a_long_list_of_what_waits_folds_and_loses_nothing():
    many = [{"id": f"O-{i}", "text": f"Open {i}?", "open": True} for i in range(8)]
    part = panel(drawn(summary(decisions=many, decisions_total=8)), "waits")
    shown, rest = part.split('<details class="more">')
    assert "<summary>Show 3 more</summary>" in rest
    found = [[i for i in range(8) if f"Open {i}?" in text] for text in (shown, rest)]
    assert [len(f) for f in found] == [5, 3] and sorted(sum(found, [])) == list(range(8))


def test_what_waits_names_no_internal_tool():
    wait = {"kind": "approval", "id": "a", "title": "An agent wants to send an email with Gmail",
            "who": "you", "tasks": 0, "hours": None, "blocking": False, "area": None}
    text = projectpage.wait_text({**wait, "detail": "mcp__mail__send_message — outbound send"},
                                 "task")
    assert text == "Approval asked for by an agent"
    assert projectpage.wait_text({**wait, "detail": "git push origin"}, "task") == \
        "Approval asked for by an agent. git push origin"


def test_a_long_title_takes_two_lines_and_opens_without_a_script():
    doc = summary([task(LONG, "in_progress"), task("Short", "in_progress")], decisions=[
        {"id": "D-1", "text": LONG, "open": True},
        {"id": "D-2", "text": "Short?", "open": False, "choice": "Yes. " + LONG},
        {"id": "D-3", "text": "Shorter?", "open": False, "choice": "No"}], decisions_total=3)
    text = drawn(doc)
    for name, count in (("decisions", 2), ("waits", 2)):
        part = panel(text, name)
        assert part.count('<details class="long">') == count, name
        assert part.count("Show all") == part.count("Show less") == count
        assert LONG in html.unescape(part)
    css = (Path(home_app.STATIC_DIR) / "bphome.css").read_text()
    assert re.search(r"details\.long:not\(\[open\]\)[^{]*\{[^}]*-webkit-line-clamp:2", css)


def test_less_than_two_days_of_history_is_a_sentence_and_no_chart():
    doc = summary([task("a", "done"), task("b")])
    text = drawn(doc, recorded((doc["current"], NOW - 60)))
    part = panel(text, "progress")
    assert "<svg" not in part and "<table" not in part
    assert "1 of 2 tasks done. Recorded since 12 Mar; the chart starts with the second day." \
        in plain(part)
    text = drawn(doc, recorded((doc["current"], NOW - DAY), (doc["current"], NOW - 60)))
    assert "<svg" in panel(text, "progress")
    # Nothing recorded, such as a volume that cannot be written: no date that is not true.
    said = plain(panel(drawn(doc), "progress"))
    assert "1 of 2 tasks done. Nothing is recorded yet" in said and "since" not in said


def test_one_recorded_day_of_a_project_that_does_not_answer():
    bare = summary([task("a", "done", 3), task("b", hours=4)])
    text = drawn(bare, recorded((bare["current"], NOW - 200)), checked=NOW - 200,
                 fetched=NOW - 200)
    part = panel(text, "progress")
    assert "<svg" not in part and "3 of 7 hours done. Recorded since 12 Mar" in plain(part)
    assert "second day" not in part


def columns(text):
    split = re.split(r'<div class="col c([57])">', text)
    return [(width, re.findall(r'<section class="panel[^"]*"[^>]* data-panel="([a-z]+)"', part))
            for width, part in zip(split[1::2], split[2::2])]


def test_the_short_panels_share_a_column():
    assert columns(drawn(mock())) == [
        ("7", ["waits", "progress"]), ("5", ["blockers", "areas", "timeline"]),
        ("7", ["decisions"]), ("5", ["events", "releases"])]
    # Without a timeline between them there is one pair, so a short column leaves no hole.
    bare = drawn(summary([task("a", "done"), task("b")]))
    assert 'data-panel="timeline"' not in bare
    assert columns(bare) == [
        ("7", ["waits", "decisions"]),
        ("5", ["blockers", "progress", "areas", "events", "releases"])]
    css = (Path(home_app.STATIC_DIR) / "bphome.css").read_text()
    assert re.search(r"\.grid\.status\{[^}]*align-items:start", css)
