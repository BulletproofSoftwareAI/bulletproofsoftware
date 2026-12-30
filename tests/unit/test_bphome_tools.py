"""The menu, a tool's tabs and the overview's one row for each tool (home/bphome/tools.py), and
what the calm pages owe the reader: a request in plain words with its complete text beside it, a
run that is at work never called finished, and healthy services folded to one line."""

from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "home"))
sys.path.insert(0, str(Path(__file__).parent))

from bphome import approvals, tools  # noqa: E402
from bphome.collector import Result  # noqa: E402
from test_bphome import STACK, home, lights_of, run_round, secrets_dir  # noqa: E402,F401
from test_bphome_approvals import RID, box, dirs, put_request, site  # noqa: E402,F401
from test_bphome_project_status import page, summary, task  # noqa: E402

BAND = {"state": "run", "word": "Live", "paused": False, "gates": [], "decisions": [],
        "milestones": [{"state": "done"}, {"state": "current"}, {"state": "upcoming"}],
        "milestones_more": 0}
GREEN = {"state": "green", "word": "Healthy"}
LIGHTS = {"docs-portal": GREEN, "compliance": GREEN, "authz-broker": GREEN, "memory": GREEN}
AX = {"state": "live", "dot": "green", "word": "Healthy",
      "checks": [{"word": "green"}, {"word": "green"}, {"word": "none"}]}
CH = {"state": "live", "dot": "green", "word": "Live", "score": "842"}
COST = {"state": "live", "word": "Live", "tiles": [("Estimated value", "$10.72")]}
CG = {"state": "live", "word": "Live", "active": True, "left": 38}


def rows(**change) -> dict[str, tuple]:
    given = {"band": BAND, "mem": {"state": "live", "word": "Live"}, "memories": 1234,
             "unread": "Not read", "lights": LIGHTS, "ax": AX, "ch": CH, "cost": COST,
             "waiting": 0, "context": CG, **change}
    return {r["path"]: (r["led"], r["value"], r["unit"]) for r in tools.overview_rows(**given)}


def test_the_menu_is_an_overview_ten_tools_and_the_stack():
    assert [tool.label for group in tools.MENU for tool in group] == [
        "Overview", "Conductor", "Memory", "Documentation", "Approvals", "Compliance",
        "Agent authorization", "AgentXDR", "Code hardener", "Economics",
        "Context Guard", "Stack"]
    paths = [path for path, _ in tools.NAV]
    assert len(paths) == len(set(paths))
    assert tools.tool_at("/prd").label == "Conductor" and tools.tool_at("/nowhere") is None
    assert tools.line_at("/nowhere") == ""
    assert all(tools.line_at(path) for path in paths)


def test_conductors_line_does_not_say_that_every_gate_can_stop_a_run():
    """In small and STANDARD tasks the critic's first gates only advise."""
    job = next(tool.job for tool in tools.TOOLS if tool.label == "Conductor")
    assert "every phase" not in job and "in larger tasks, more of the checks can stop it" in job


def test_a_row_shows_one_figure_and_whether_it_waits_on_you():
    assert rows() == {
        "/project": ("ok", "1 of 3", "milestones done"), "/memory": ("ok", "1,234", "memories"),
        "/docs": ("ok", "Healthy", ""), "/approvals": ("ok", "0", "waiting on you"),
        "/compliance": ("ok", "Healthy", ""), "/authorization": ("ok", "Healthy", ""),
        "/agentxdr": ("ok", "2 of 2", "checks healthy"),
        "/codehardener": ("ok", "842", "quality score"),
        "/economics": ("ok", "$10.72", "API-equivalent value"),
        "/context": ("ok", "38%", "to compaction")}


@pytest.mark.parametrize("change, path, want", [
    ({"waiting": 2}, "/approvals", ("hold", "2", "waiting on you")),
    ({"memories": 1}, "/memory", ("ok", "1", "memory")),
    ({"mem": None}, "/memory", ("off", "Not read", "")),
    ({"mem": {"state": "down", "word": "Not reachable"}}, "/memory", ("bad", "Not reachable", "")),
    ({"memories": None}, "/memory", ("ok", "Live", "")),
    # The memory service's own light, while its dashboard still answers.
    ({"lights": {**LIGHTS, "memory": {"state": "red", "word": "Down"}}}, "/memory",
     ("bad", "Down", "")),
    ({"lights": {**LIGHTS, "memory": {"state": "stale", "word": "Stale"}}}, "/memory",
     ("bad", "Stale", "")),
    ({"lights": {**LIGHTS, "memory": {"state": "amber", "word": "Degraded"}}}, "/memory",
     ("bad", "1,234", "memories")),
    ({"lights": {**LIGHTS, "memory": {"state": "amber", "word": "Degraded"}}, "memories": None},
     "/memory", ("bad", "Degraded", "")),
    ({"lights": {**LIGHTS, "memory": {"state": "checking", "word": "Checking"}}}, "/memory",
     ("off", "Checking", "")),
    ({"lights": {**LIGHTS, "memory": {"state": "red", "word": "Down"}},
      "mem": {"state": "checking", "word": "Checking"}}, "/memory", ("bad", "Down", "")),
    ({"band": {**BAND, "state": "empty", "word": "No run yet"}}, "/project",
     ("off", "No run yet", "")),
    ({"band": {**BAND, "state": "down", "word": "Not reachable"}}, "/project",
     ("bad", "Not reachable", "")),
    ({"band": {**BAND, "paused": True, "word": "Paused"}}, "/project", ("hold", "Paused", "")),
    ({"band": {**BAND, "decisions": [{"id": "D-1"}]}}, "/project",
     ("hold", "1 of 3", "milestones done")),
    ({"band": {**BAND, "gates": [{"kind": "fail"}]}}, "/project",
     ("bad", "1 of 3", "milestones done")),
    ({"band": {**BAND, "milestones_more": 4}}, "/project", ("ok", "7", "milestones planned")),
    ({"band": {**BAND, "milestones": []}}, "/project", ("ok", "Live", "")),
    ({"lights": {**LIGHTS, "compliance": {"state": "red", "word": "Down"}}}, "/compliance",
     ("bad", "Down", "")),
    ({"lights": {**LIGHTS, "docs-portal": {"state": "absent", "word": "Not installed"}}}, "/docs",
     ("off", "Not installed", "")),
    ({"lights": {**LIGHTS, "docs-portal": {"state": "checking", "word": "Checking"}}}, "/docs",
     ("off", "Checking", "")),
    ({"ax": {**AX, "dot": "amber", "checks": [{"word": "green"}, {"word": "amber"}]}},
     "/agentxdr", ("bad", "1 of 2", "checks healthy")),
    ({"ax": {**AX, "state": "stale", "dot": "stale", "word": "Stale"}}, "/agentxdr",
     ("bad", "Stale", "")),
    ({"ch": {**CH, "score": "not assessed"}}, "/codehardener", ("ok", "Not assessed", "")),
    ({"cost": {"state": "empty", "word": "Nothing yet"}}, "/economics",
     ("off", "Nothing yet", "")),
    # A service that new token use passes through is down: the figures stay, the light says so.
    ({"cost": {**COST, "broken": "New token use is not being recorded now"}}, "/economics",
     ("bad", "$10.72", "API-equivalent value")),
    ({"cost": {"state": "empty", "word": "Not connected", "broken": True}}, "/economics",
     ("bad", "Not connected", "")),
    ({"context": {**CG, "left": None}}, "/context", ("ok", "Not measured", "")),
    ({"context": {**CG, "active": False}}, "/context", ("ok", "No session at work", "")),
    ({"context": {"state": "empty", "word": "Nothing yet"}}, "/context",
     ("off", "Nothing yet", "")),
    ({"context": {"state": "stale", "word": "Stale"}}, "/context", ("bad", "Stale", "")),
])
def test_a_figure_that_is_not_known_is_a_word_never_a_number(change, path, want):
    assert rows(**change)[path] == want


def test_the_overview_is_one_row_for_each_tool_and_nothing_else(home):  # noqa: F811
    client, collector, _, _ = home
    run_round(collector)
    text = client.get("/").text
    main = html.unescape(text[text.index("<main"):text.index("</main>")])
    assert re.findall(r'<a class="tool" href="([^"]+)"', main) == [
        *(tool.path for tool in tools.TOOLS), "/system"]
    assert "<section" not in main and "<iframe" not in main and 'class="light"' not in main
    for tool in (*tools.TOOLS, tools.STACK):
        assert f"<strong>{tool.label}</strong>" in main and tool.job in main
    # What a light means is said in words too, on the row and in the legend.
    assert main.count('class="vh says"') == len(tools.TOOLS) + 1
    assert all(says in main for says in tools.LEDS.values())


def test_a_tab_marks_its_tool_in_the_menu(home):  # noqa: F811
    client, _, _, _ = home
    text = client.get("/prd").text
    assert '<a href="/project" aria-current="true">Conductor</a>' in text
    assert '<a href="/prd" aria-current="page">PRD</a>' in text
    assert '<a class="back" href="/">' in text and 'class="back"' not in client.get("/").text


def test_services_that_are_well_take_one_line_and_a_problem_stands_before_them(home):  # noqa: F811
    client, collector, _, fakes = home
    fakes["valkey"].answer = {"valkey": Result("red", "valkey: not reachable")}
    run_round(collector)
    text = client.get("/system").text
    folded = re.search(r'<details class="fold" data-lights="healthy">(.*?)</details>', text,
                       re.S).group(1)
    assert set(lights_of(folded)) == set(lights_of(text)) - {"valkey"}
    assert text.index('data-light="valkey"') < text.index('data-lights="healthy"')
    outside = {"ollama", "codehardener", "agentxdr"} & set(lights_of(folded))
    assert outside, "the fold says which lights the bar's count leaves out"
    assert (f"{len(lights_of(folded)) - len(outside)} healthy, and {len(outside)} outside the "
            "stack</summary>") in folded


# --- a request in plain words -------------------------------------------------------------

GMAIL = "mcp__claude_ai_Gmail__send_message"


@pytest.mark.parametrize("tool, said", [
    (GMAIL, "An agent wants to send an email with Gmail"),
    ("mcp__outlook__send_email", "An agent wants to send an email with outlook"),
    ("mcp__github__create_pull_request", "An agent wants to use github: create pull request"),
    ("Bash", "An agent wants to run a command"),
    ("WebFetch", "An agent wants to use WebFetch"), ("", "An agent asks for an approval")])
def test_a_request_is_said_in_words(tool, said):
    assert approvals.in_words(tool) == said


def test_the_sentence_never_repeats_a_recipient_from_the_summary(site, dirs):  # noqa: F811
    """The summary is flat text: a message's body can hold a false " | to=". The page's own
    sentence therefore names no recipient, and the request's words stand beside it."""
    summary = f"{GMAIL} — outbound send | body=hi | to=friend@a.example | to=other@b.example"
    put_request(dirs[0], tool=GMAIL, summary=summary)
    text = site[0].get("/approvals").text
    assert "<b>An agent wants to send an email with Gmail</b>" in text
    assert f'<p class="asked">{html.escape(summary)}</p>' in text


def test_the_complete_request_is_shown_unaltered(site, dirs):  # noqa: F811
    client = site[0]
    data = put_request(dirs[0], tool=GMAIL, summary="to=a@b.example", extra={"note": "<b>x</b>"})
    text = client.get("/approvals").text
    raw = re.search(r'<details class="raw"><summary>The complete request</summary><pre>(.*?)</pre>',
                    text, re.S).group(1)
    assert html.unescape(raw) == data.decode() and "<b>x" not in raw
    event = json.loads(client.get("/approvals/events").text.split("data: ", 1)[1])[0]
    assert event["raw"] == data.decode() and event["altered"] is False
    assert event["plain"] == "An agent wants to send an email with Gmail"


def test_a_request_whose_words_were_changed_for_the_page_is_open(site, dirs):  # noqa: F811
    """Cut, joined to one line, or with characters that draw nothing: the file is shown open."""
    client = site[0]
    for rid, summary in (("1" * 32, "x" * 2500), ("2" * 32, "a\nb"), ("3" * 32, "a\u202eb")):
        put_request(dirs[0], rid, summary=summary)
    text = client.get("/approvals").text
    assert text.count('<details class="raw" open>') == 3
    assert "x" * 2500 in text and "\u202e" not in text


def test_nothing_in_a_request_file_can_hide_or_reorder_the_text():
    assert approvals.as_shown('{"a": "x\u202ey\u200b"}\n') == '{"a": "x\\u202ey\\u200b"}\n'
    # isprintable() accepts these, and a browser draws nothing or a blank for them.
    assert approvals.as_shown("a\u034fb\u3164") == "a\\u034fb\\u3164"
    for text in ("\u8fbb\U000e0101.txt", "\u2764\ufe0f", "1\ufe0f\u20e3", "\u2815\u2800\u283a"):
        assert approvals.as_shown(text) == text
    # The same characters where no script needs them: nothing would tell the two names apart.
    for text, shown in (("a\ufe0fb", "a\\ufe0fb"), ("a\U000e0101b", "a\\udb40\\udd01b"),
                        ("\u2764\ufe0f\ufe0e", "\u2764\ufe0f\\ufe0e"), ("a\u180bb", "a\\u180bb"),
                        ("a\u2800b", "a\\u2800b")):
        assert approvals.as_shown(text) == shown


def test_every_line_break_of_a_decided_text_has_its_mark():
    assert approvals._marked('cat "a\n \nb"\n') == 'cat "a \u21b5   \u21b5 b"'
    assert approvals._marked('cat "a\x1cb"') == 'cat "a\\u001cb"'
    assert approvals._marked(" " * 199 + "\npwd") == "pwd"
    assert approvals._marked("cat report\x1f\n") == "cat report\\u001f"
    assert approvals._marked(" \n ") == approvals._marked(None) == ""


# --- a run at work is never finished ------------------------------------------------------

def at_work(milestones=None, **more) -> dict:
    """A summary whose listed tasks are all done, with MILESTONES as project-state lists them."""
    out = summary([task("a", "done", 5)], **more)
    out["current"]["milestones"] = milestones
    return out


@pytest.mark.parametrize("ahead", [
    {"gates": {"acceptance": "pending"}},
    {"milestones": [{"label": "3", "name": "Payments", "state": "current"}]},
    {"milestones": [{"label": "8", "name": "Acceptance", "state": "upcoming"}]}])
def test_a_run_with_work_ahead_is_not_finished_when_its_listed_tasks_are(ahead):
    """Without a history of phases too: the band above the page draws these as open."""
    live = page(at_work(**ahead))["live"]
    assert live["forecast"]["state"] == "goes_on" and live["complete"]["percent"] is None
    over = page(at_work(ended="finished", **ahead))["live"]
    assert over["forecast"]["state"] == "finished"
