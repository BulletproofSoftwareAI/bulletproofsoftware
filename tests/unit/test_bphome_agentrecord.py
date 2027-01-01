"""The Context Guard page and the gate records (home/bphome/agentrecord.py): what is shown of the
workspace's record, what is said when there is none, and that nothing in it is trusted. The
program that writes the record is tests/unit/test_agent_record.py's."""

from __future__ import annotations

import html
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "home"))
sys.path.insert(0, str(Path(__file__).parent))

from bphome import activity, agentrecord  # noqa: E402
from test_agent_record import load, policy, real_records, session, store  # noqa: E402
from test_bphome import secrets_dir  # noqa: E402,F401
from test_bphome_approvals import NOW, RID, box, dirs, iso, put_request, site  # noqa: E402,F401

MARKUP = "<script>alert(1)</script>"


def when(t: float) -> str:
    return iso(t)


def verdict(before: float = 60, **change) -> dict:
    return {"at": iso(NOW - before), "gate": "pre_tool_check", "tool": "Bash", "allowed": False,
            "action": "deny", "reason": "The tier does not allow Bash", "request": False, **change}


def record(**change) -> dict:
    return {"format": "bp-agent-record/1", "written": iso(NOW - 5), "context": {
        "state": "read",
        "sessions": [{"id": "ab12cd34", "at": iso(NOW - 40), "folder": "shop", "model": "Opus",
                      "used": 62, "left": 38, "to_compaction": 18, "window": 167000, "tokens": 103540, "level": 2,
                      "calls": 45, "saved": iso(NOW - 300)},
                     {"id": "ffff0000", "at": iso(NOW - 90_000), "folder": None, "model": None,
                      "used": None, "left": None, "to_compaction": None, "window": None, "tokens": None, "level": 0,
                      "calls": None, "saved": None}],
        "warnings": [{"at": iso(NOW - 200), "id": "ab12cd34", "level": 2,
                      "trigger": "new-escalation", "tokens": 100000, "model": "Opus"}],
        "compactions": [{"at": iso(NOW - 4000), "id": "ab12cd34", "kind": "auto", "model": "Opus",
                         "window": "167K", "left": 2, "saved": False}]},
        "gates": {"audit": "read", "installs": "read", "whole": True,
                  "gates_left_out": 0,
                  "day": [{"gate": "pre_tool_check", "allowed": 1210, "refused": 2},
                          {"gate": "install_gate", "allowed": 4, "refused": 1}],
                  "allowed": [verdict(30, tool="Read", allowed=True, action="allow",
                                      reason=None)],
                  "refused": [verdict(), verdict(90, gate="approval_gate", reason=None,
                                                 tool="mcp__mail__send", request=True)]}, **change}


def put(directory: Path, doc) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / agentrecord.RECORD_NAME
    path.write_text(doc if isinstance(doc, str) else json.dumps(doc))
    return path


def views(directory, doc=None, secrets=()) -> tuple[dict, dict]:
    if doc is not None:
        put(directory, doc)
    got = agentrecord.read(str(directory), NOW)
    return (agentrecord.context_view(got, NOW, when, secrets),
            agentrecord.gates_view(got, NOW, when, secrets))


def panel(text: str, name: str) -> str:
    found = re.search(rf'<section[^>]*data-panel="{name}".*?</section>', text, re.S)
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", found.group(0))))


# --- the pages ----------------------------------------------------------------------------


def test_the_context_page_shows_what_context_guard_recorded(site, dirs):  # noqa: F811
    put(dirs[0], record())
    text = site[0].get("/context").text
    now = panel(text, "context-now")
    assert "To compaction 18% 103.5 K of 167 K tokens used" in now
    assert "Warning level Level 2 of 4" in now and "45 tool calls since its last compaction" in now
    sessions = panel(text, "context-sessions")
    assert "shop" in sessions and "18% to compaction · 103.5 K" in sessions and "State saved" in sessions
    assert "No project folder Model not recorded" in sessions and "Not measured" in sessions
    assert "0% to" not in sessions.replace("18% to", ""), "a figure that is not known is no zero"
    assert "Level 2" in panel(text, "context-warnings")
    assert "Not saved Automatic compaction 2% of the window left" in panel(text, "context-compactions")
    assert '<rect class="fill" width="62%"' in text


def test_a_warned_sessions_bar_is_amber_and_still_says_so_in_words(site, dirs):  # noqa: F811
    doc = record()
    put(dirs[0], doc)
    text = site[0].get("/context").text
    assert text.count('<svg class="meter-line" data-kind="hold"') == 2, "the tile and the row"
    assert "Warned: level 2 of 4" in panel(text, "context-sessions")
    doc["context"]["sessions"][0]["level"] = 0
    put(dirs[0], doc)
    text = site[0].get("/context").text
    assert text.count('<svg class="meter-line"') == 2 and 'class="meter-line" data-kind' not in text


@pytest.mark.parametrize("path, name, part", [
    ("/gates", "gates-refused", ("gates", "refused")),
    ("/context", "context-warnings", ("context", "warnings")),
    ("/context", "context-compactions", ("context", "compactions"))])
def test_a_long_list_ends_on_a_whole_row_and_says_that_more_follow(site, dirs, path,  # noqa: F811
                                                                   name, part):
    doc = record()
    row = doc[part[0]][part[1]][0]
    for many, more in ((12, None), (40, "Show 28 older")):
        doc[part[0]][part[1]] = [row] * many
        put(dirs[0], doc)
        text = site[0].get(path).text
        section = re.search(rf'<section[^>]*data-panel="{name}".*?</section>', text, re.S).group(0)
        assert section.partition("<details")[0].count("<li>") == 12
        assert section.count("<li>") == many and (more or "") in section
        assert ("<details" in section) is bool(more)
    css = (Path(agentrecord.__file__).parent / "static/bphome.css").read_text()
    assert not re.search(r"\.(?:agent-log|verdicts)\b[^{}]*\{[^}]*(?:max-height|overflow:auto)", css)


@pytest.mark.parametrize("name, words", [
    ("mcp__claude_ai_Gmail__send_message", "Gmail: send message"),
    ("mcp__claude_ai_Google_Calendar__create_event", "Google Calendar: create event"),
    ("mcp__image-library__find_reusable", "image-library: find reusable"),
    # Shapes that are not known stay as they are.
    ("mcp__plugin_context-guard_context-budget__context_budget", None), ("mcp__a__b__c", None),
    ("mcp__claude_ai_Gmail", None), ("mcp____x", None), ("Bash", None), ("npm left-pad 1.0", None)])
def test_a_connectors_tool_is_named_in_words_with_its_exact_name(tmp_path, name, words):
    doc = record()
    doc["gates"]["refused"] = [verdict(tool=name)]
    (row,) = views(tmp_path, doc)[1]["refused"]
    assert (row["tool"], row["exact"]) == ((words, name) if words else (name, None))


def test_the_gate_records_show_gate_tool_verdict_time_and_reason(site, dirs):  # noqa: F811
    put(dirs[0], record())
    text = site[0].get("/gates").text
    assert "Refused 3 In the last 24 hours Allowed 1,214" in panel(text, "gates-day")
    refused = panel(text, "gates-refused")
    assert "Bash" in refused and "Tool policy The tier does not allow Bash" in refused
    assert f"mail: send mcp__mail__send {agentrecord._time(NOW - 90, NOW)['when']} Approval gate " \
           f"{agentrecord.APART}" in refused
    assert "Tool policy 2 1,210" in panel(text, "gates-each")
    allowed = panel(text, "gates-allowed")
    assert f"Read {agentrecord._time(NOW - 30, NOW)['when']} Tool policy" in allowed
    assert agentrecord.UNSAID not in allowed
    # The page is a tab of Approvals, whose name does not stand twice in the strip.
    assert 'class="of"' not in text and 'class="of"' in site[0].get("/activity").text
    assert '<a href="/approvals" aria-current="true">Approvals</a>' in text
    assert '<a href="/gates" aria-current="page">Gate records</a>' in text


def test_the_pages_need_the_session(site, dirs):  # noqa: F811
    client = site[0]
    client.cookies.clear()
    put(dirs[0], record())
    for path in ("/context", "/gates"):
        answer = client.get(path, follow_redirects=False)
        assert answer.status_code in (302, 303, 401) and "shop" not in answer.text


@pytest.mark.parametrize("path, name", [("/context", "context-now"), ("/gates", "gates-day")])
@pytest.mark.parametrize("change, word, line", [
    (None, "Nothing yet", "has not written its record yet"),
    ({"written": iso(NOW - 121)}, "Stale", "The last record is from 2 min ago."),
    ({"written": iso(NOW + 61)}, "Not readable", "not in the form"),
    ({"format": "bp-agent-record/2"}, "Not readable", "not in the form"),
    ({"context": {"state": "none"}, "gates": {"audit": "none", "installs": "none"}},
     "Nothing yet", "yet."),
    ({"context": {"state": "unreadable"}, "gates": {"audit": "unreadable", "installs": "none"}},
     "Not readable", "could not be read"),
    ({"context": [], "gates": "x"}, "Not readable", "could not be read")])
def test_no_figure_is_shown_when_there_is_no_live_record(site, dirs, path, name,  # noqa: F811
                                                         change, word, line):
    if change is not None:
        put(dirs[0], record(**change))
    shown = panel(site[0].get(path).text, name)
    assert word in shown and line in shown and not re.search(r"18%|1,214", shown)


def test_the_overview_and_the_activity_feed_tell_of_it_once(site, dirs):  # noqa: F811
    put(dirs[0], record())
    client = site[0]
    row = re.search(r'<a class="tool" href="/context".*?</a>', client.get("/").text, re.S)
    assert "<b>18%</b><span>to compaction</span>" in row.group(0)
    feed = html.unescape(client.get("/activity").text)
    assert "Tool policy refused Bash. The tier does not allow Bash" in feed
    assert "Automatic compaction, state not saved (2% of the window left · Opus · session ab12cd34)" in feed
    assert "mail: send" not in feed, "a request's verdict is the approvals' line"


def test_the_record_beside_the_requests_is_no_request(site, dirs, box):  # noqa: F811
    put_request(dirs[0])
    put(dirs[0], record())
    assert [r.id for r in box[0].pending()] == [RID]
    assert (dirs[0] / agentrecord.RECORD_NAME).exists()


# --- the record is not trusted ------------------------------------------------------------


def test_every_text_of_the_record_is_escaped_and_redacted(site, dirs, secrets_dir):  # noqa: F811
    held = next(p.read_text().strip() for p in sorted(secrets_dir.rglob("*"))
                if p.is_file() and len(p.read_text().strip()) > 20)
    doc = record()
    for row in (doc["context"]["sessions"][0], doc["context"]["warnings"][0],
                doc["context"]["compactions"][0], *doc["gates"]["refused"],
                *doc["gates"]["allowed"]):
        for key in ("id", "folder", "model", "tool", "reason", "gate"):
            if key in row:
                row[key] = f"{MARKUP} {held} \u202e\x1b[31m"
    doc["gates"]["day"][0]["gate"] = MARKUP
    put(dirs[0], doc)
    for path in ("/", "/context", "/gates", "/activity"):
        text = site[0].get(path).text
        assert MARKUP not in text and held not in text and "\u202e" not in text, path
    assert "&lt;script&gt;" in site[0].get("/gates").text


@pytest.mark.parametrize("bad", ["38", -1, 101, True, 1.5, None, [], {}])
def test_a_figure_of_another_type_or_range_is_not_measured(tmp_path, bad):
    doc = record()
    doc["context"]["sessions"][0].update(left=bad, to_compaction=bad, window=-1 if bad == 101 else bad, calls=bad
                                         if bad != 101 else None, level=bad)
    context, _ = views(tmp_path, doc)
    s = context["sessions"][0]
    assert (s["left"], s["used"], s["tokens_word"]) == (None, None, "tokens not measured")
    assert s["calls"] is None and s["level"] == 0
    assert context["tiles"][0]["value"] == "Not measured"


def test_rows_that_do_not_fit_are_left_out_and_lists_are_cut(tmp_path):
    doc = record()
    doc["gates"]["refused"] = [
        "x", verdict(allowed="no"), verdict(at="yesterday"), verdict(-3600)] + [
        verdict(n) for n in range(100)]
    doc["gates"]["day"] += [{"gate": "x", "allowed": "1", "refused": 2}, 7]
    doc["context"]["sessions"] = doc["context"]["sessions"][:1] * 30
    doc["context"]["warnings"] = [{"at": iso(NOW), "level": 9}, {"at": iso(NOW), "level": 0}]
    context, gates = views(tmp_path, doc)
    assert len(gates["refused"]) == agentrecord.MAX_ROWS - 4 and len(gates["day"]) == 2
    assert len(context["sessions"]) == agentrecord.MAX_SESSIONS and context["warnings"] == []


def test_a_link_a_pipe_or_an_oversized_file_is_not_read(tmp_path):
    real = put(tmp_path / "elsewhere", record())
    for make in (lambda p: p.symlink_to(real), os.mkfifo,
                 lambda p: p.write_text(json.dumps(record()) + " " * agentrecord.MAX_RECORD),
                 lambda p: p.write_text("[" * 100_000), lambda p: p.write_bytes(b"\xff\xfe")):
        path = tmp_path / "requests" / agentrecord.RECORD_NAME
        path.parent.mkdir(exist_ok=True)
        path.unlink(missing_ok=True)
        make(path)
        assert agentrecord.read(str(path.parent), NOW)["state"] == "damaged"


def test_a_part_that_is_missing_is_said_beside_what_is_there(tmp_path):
    doc = record()
    doc["context"]["state"] = "partly"
    doc["gates"].update(installs="unreadable", whole=False)
    context, gates = views(tmp_path, doc)
    assert "may be missing" in context["partly"] and "install gate's log" in gates["missing"][0]
    assert gates["tiles"][0]["value"] == "At least 3"
    doc["gates"].update(audit="unreadable", installs="read")
    _, gates = views(tmp_path, doc)
    assert [t["value"] for t in gates["tiles"][:2]] == ["Not measured"] * 2


@pytest.mark.parametrize("change,line", [
    ({"gates_left_out": 2}, "Left out of the totals and of the list by gate: 2 gates with the "
                            "fewest verdicts."),
    ({"gates_left_out": 1}, "Left out of the totals and of the list by gate: 1 gate with the "
                            "fewest verdicts."),
    ({"installs": "unreadable"}, "The install gate's log could not be read: its verdicts are "
                                 "missing."),
])
def test_a_total_that_leaves_something_out_says_at_least(site, dirs, change, line):  # noqa: F811
    doc = record()
    doc["gates"].update(change)
    put(dirs[0], doc)
    day = panel(site[0].get("/gates").text, "gates-day")
    assert "Refused At least 3 In the last 24 hours Allowed At least 1,214" in day and line in day


def test_a_session_that_was_last_seen_long_ago_is_not_at_work(tmp_path):
    doc = record()
    assert views(tmp_path, doc)[0]["active"] is True
    doc["context"]["sessions"].pop(0)
    context, _ = views(tmp_path, doc)
    assert context["active"] is False and context["tiles"][2]["value"] == "Not yet"


def test_the_activity_feed_names_a_record_that_is_not_live(tmp_path):
    context, gates = views(tmp_path, record(written=iso(NOW - 500)))
    out = activity.feed(NOW, "", [], None, {"state": "live"}, [],
                        {"state": "live", "scans": [], "scan_times": []}, [], context, gates)
    assert out["rows"] == []
    notes = {n["name"]: n for n in out["notes"]}
    for name in ("Context Guard", "Governance"):
        assert notes[name]["word"] == "Stale"
        assert "docker compose restart workspace." in notes[name]["line"]


def test_what_the_reporter_writes_is_what_the_pages_read(tmp_path):
    ar = load()
    session(tmp_path / "cg", at=NOW - 30, level="1", calls=3)
    db = store(tmp_path / "gov", [])
    con = sqlite3.connect(db)
    con.execute("INSERT INTO audit_events (timestamp, event_type, tool_name, outcome, detail) "
                "VALUES (?, 'refusal', 'Bash', 'deny', ?)",
                (iso(NOW - 9), json.dumps(policy("deny", "Tool not in agent's permitted_tools"))))
    con.commit()
    con.close()
    doc = {"format": ar.FORMAT, "written": iso(NOW), "context": ar.context(str(tmp_path / "cg")),
           "gates": ar.gates(NOW, str(tmp_path / "gov"))}
    context, gates = views(tmp_path / "requests", doc)
    assert context["tiles"][0]["value"] == "18%" and context["sessions"][0]["used"] == 62
    assert context["sessions"][0]["level"] == 1
    assert [(v["gate"], v["tool"], v["reason"]) for v in gates["refused"]] == [
        ("Tool policy", "Bash", "The agent's manifest does not permit this tool.")]
    assert (agentrecord.FORMAT, agentrecord.RECORD_NAME) == (ar.FORMAT, Path(ar.RECORD).name)


def test_activity_tells_of_every_refusal_that_nobody_was_asked_about(tmp_path):
    """On governance's own rows (fixtures/governance-0.8.0.json)."""
    now, root, asked = real_records(tmp_path / "gov")
    ar = load()
    doc = {"format": ar.FORMAT, "written": iso(now), "context": {"state": "none"},
           "gates": ar.gates(now, root, asked)}
    put(tmp_path / "requests", doc)
    got = agentrecord.gates_view(agentrecord.read(str(tmp_path / "requests"), now), now, when)
    told = [r["text"].partition(". ")[0] for r in agentrecord.feed_rows({}, got)
            if r["text"].startswith("Approval gate")]
    assert sorted(told) == ["Approval gate refused Bash"] + [
        "Approval gate refused Gmail: send message"] * 2 + ["Approval gate refused Write"]
