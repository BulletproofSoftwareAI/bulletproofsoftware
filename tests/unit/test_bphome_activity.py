"""The activity feed (home/bphome/activity.py), on the System view and the overview.

Each line is a record this app already reads: the sign-in audit log, the approvals, the
project history, memory's newest records and Code Hardener's newest scans, each with the
record's own time. What cannot be read is named with what to do. The records are made up.
"""

from __future__ import annotations

import asyncio
import html as htmllib
import io
import json
import re
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_bphome import (Clock, Fake, cheap_hasher, fake_sources, home_app, open_gate,  # noqa: E402
                         secrets_dir, signed_in)  # noqa: F401
from test_bphome_codehardener import SUMMARY  # noqa: E402
from test_bphome_memory import DECISIONS, RECENT, STATS  # noqa: E402
from test_bphome_project_status import cur, task  # noqa: E402

from bphome import audit, codehardener, memory  # noqa: E402
from bphome.approvals import Approvals, Request  # noqa: E402
from bphome.collector import Collector, Result, Source  # noqa: E402
from bphome.project import ProjectCache  # noqa: E402
from bphome.projectstatus import ProjectHistory  # noqa: E402
from bphome.secrets import SecretStore  # noqa: E402
from bphome.store import Store  # noqa: E402

try:
    from bphome import activity  # noqa: E402
except ImportError:  # before the feed was built: every test below fails on its own
    activity = None

NOW = 1_796_040_000.0  # 2026-11-30T12:00:00Z
RID = "ab12cd34" + "0" * 24
LIVE = {"state": "live"}
SCANS = {"state": "live", "scans": [], "scan_times": []}


def iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def line(event: str, before: float = 60, rid: str | None = None) -> str:
    who = f" id={rid} by=EXAMPLE-admin-id-22chr" if rid else ""
    return f"{iso(NOW - before)} bphome {event}{who} ip=203.0.113.9\n"


def feed(audit_log="", waiting=(), history=None, mem=LIVE, records=(), scans=SCANS, lights=()):
    return activity.feed(NOW, audit_log, list(waiting), history, mem, list(records), scans,
                         list(lights))


def texts(out: dict) -> list[tuple[str, str]]:
    return [(r["source"], r["text"]) for r in out["rows"]]


# --- the lines ---------------------------------------------------------------------------


def test_every_audit_event_has_plain_words():
    assert set(activity.WORDS) == audit.EVENTS - audit.DECISIONS
    for words in activity.WORDS.values():
        assert words[0].isupper() and "=" not in words and not words.endswith(".")


def test_the_audit_log_in_plain_words_without_the_address():
    out = feed(line(audit.LOGIN_OK, 60) + line(audit.LOGIN_FAILED_CREDENTIALS, 120)
               + "not a line\n" + line("made-up-event", 5))
    assert texts(out) == [("Dashboard", "Signed in"),
                          ("Dashboard", "Sign-in refused: wrong password or code")]
    assert "203.0.113.9" not in json.dumps(out)
    assert out["rows"][0]["when"] == "2026-11-30 11:59 UTC"
    assert out["rows"][0]["iso"] == "2026-11-30T11:59:00Z" and out["rows"][0]["age"] == "1 min ago"


def test_every_line_the_audit_log_writes_is_in_the_feed(tmp_path):
    """The log's own lines, so a line that names a thing (id=, by=) is read as it is written."""
    folder = tmp_path / "data"
    folder.mkdir()
    log = audit.Audit(Store(folder), stream=io.StringIO())
    for event in sorted(audit.EVENTS - audit.DECISIONS):
        named = {"rid": RID, "by": "EXAMPLE-admin-id-22chr"} if event in audit.NAMED else {}
        if event in audit.VERSIONED:
            named.update(version=12, sha256="ab" * 32)
        out = feed(log.write(event, "203.0.113.9", NOW - 60, **named))
        source = ("Code hardener" if event.startswith("codehardener-") else
                  "PRD" if event.startswith("prd-") else
                  "Design" if event.startswith("design-") else
                  "Approvals" if event.startswith("approval-") else "Dashboard")
        assert texts(out) == [(source, activity.WORDS[event])], event
        assert "EXAMPLE-admin" not in json.dumps(out) and RID not in json.dumps(out)


@pytest.mark.parametrize("kind, name", [("PRD", "PRD"), ("DESIGN", "Design")])
def test_a_decision_on_a_document_that_was_not_saved_is_not_listed_as_made(tmp_path, kind, name):
    """Its line is written before it takes effect; the one after it says it did not."""
    folder = tmp_path / "data"
    folder.mkdir()
    log = audit.Audit(Store(folder), stream=io.StringIO())
    by = {"by": "EXAMPLE-admin-id-22chr"}
    seal = {"version": 2, "sha256": "ab" * 32}
    other = "f" * 32

    def event(what):
        return getattr(audit, f"{kind}_{what}")

    lines = (log.write(event("APPROVE"), "203.0.113.9", NOW - 90, rid=RID, **by, **seal)
             + log.write(event("ARCHIVE"), "203.0.113.9", NOW - 80, rid=other, **by, **seal)
             + log.write(event("WITHDRAW"), "203.0.113.9", NOW - 70, rid=RID, **by, **seal)
             + log.write(event("NOT_SAVED"), "203.0.113.9", NOW - 60, rid=RID, **by))
    assert texts(feed(lines)) == [
        (name, f"{name} decision not made: it could not be saved"), (name, f"{name} archived"),
        (name, f"{name} version approved")]


def test_a_decision_is_listed_once_and_a_waiting_request_too():
    request = Request(RID, iso(NOW - 30), iso(NOW + 300), "send_email", "To: a customer", "agent",
                      "0" * 64)
    out = feed(line(audit.APPROVAL_APPROVE, 90, RID), [request])
    assert texts(out) == [
        ("Approvals", "Waits for your answer: send_email: To: a customer"),
        ("Approvals", "Approval granted: request ab12cd34")]


def test_rows_are_newest_first_whatever_their_source():
    out = feed(line(audit.LOGIN_OK, 200),
               history={"events": [{"at": NOW - 100, "kind": "done", "text": "Finished: Sign in"}]},
               records=[{"at": NOW - 300, "text": "Memory stored: fact"}],
               scans={"state": "live", "scan_times": [NOW - 50], "scans": [
                   {"project": "atlas", "status": "completed", "when": "x", "findings": "2 high"}]})
    assert texts(out) == [("Code hardener", "Scan of atlas: completed, 2 high"),
                          ("Project", "Finished: Sign in"), ("Dashboard", "Signed in"),
                          ("Memory", "Memory stored: fact")]


def test_a_scan_that_is_not_over_has_no_count():
    view = codehardener.normalize(SUMMARY, [])
    assert [t for _, t in texts(feed(scans={"state": "live", **view}))] == [
        "Scan of <b>harbor</b> & co: running", "Scan of atlas-api: completed, 41 open findings",
        "Scan of ledger-sync: failed"]


def test_the_same_line_in_a_row_is_counted():
    out = feed("".join(line(audit.LOGIN_FAILED_CREDENTIALS, 60 + i) for i in range(4)))
    assert [(r["text"], r["times"]) for r in out["rows"]] == [
        ("Sign-in refused: wrong password or code", 4)]


def test_a_time_ahead_of_the_clock_did_not_happen():
    out = feed(records=[{"at": NOW + 5000, "text": "later"}, {"at": NOW + 30, "text": "now"}])
    assert [r["text"] for r in out["rows"]] == ["now"]


def test_the_feed_is_cut_and_says_how_much_is_left_out():
    out = feed(records=[{"at": NOW - i, "text": f"{i} " + "x" * 900} for i in range(80)])
    assert len(out["rows"]) == activity.MAX_ROWS and out["more"] == 80 - activity.MAX_ROWS
    assert all(len(r["text"]) <= activity.MAX_TEXT for r in out["rows"])


# --- what is not in it -------------------------------------------------------------------


def test_what_cannot_be_read_is_named_with_what_to_do():
    out = feed()
    assert out["rows"] == []
    notes = {n["name"]: n for n in out["notes"]}
    assert set(notes) == {"Project", "Event router", "Compliance"}
    assert notes["Event router"]["word"] == "Not connected"
    assert "docker compose logs event-router" in notes["Event router"]["line"]


def test_a_source_that_is_down_or_absent_adds_no_old_line_and_says_why():
    down = {"state": "down", "word": "Not reachable", "line": "No answer.", "fix": "restart it"}
    gone = {"state": "absent", "word": "Not installed",
            "add": {"lead": "Add it:", "command": "add me"}}
    out = feed(mem=down, records=[{"at": NOW, "text": "old"}], scans=gone, history={"events": []},
               lights=[{"name": "compliance", "add": {"lead": "Add:", "command": "add compliance"}}])
    assert out["rows"] == []
    notes = {n["name"]: (n["word"], n["line"], n["command"]) for n in out["notes"]}
    assert notes["Memory"] == ("Not reachable", "No answer. Fix: restart it", None)
    assert notes["Code hardener"] == ("Not installed", "Add it:", "add me")
    assert notes["Compliance"] == ("Not installed", "Add:", "add compliance")
    assert "Project" not in notes


# --- the records' own sources ------------------------------------------------------------


def test_memorys_records_carry_their_times_and_never_their_content():
    rows = memory.feed_of(RECENT, DECISIONS, [])
    assert {"at": activity.iso_seconds("2026-11-16T09:00:00Z"),
            "text": "Decision recorded: Decision 6"} in rows
    assert {"at": activity.iso_seconds("2026-11-14T10:00:00Z"),
            "text": "Memory stored: fact, project bps"} in rows
    assert "must never show" not in json.dumps(rows)


def test_a_decision_and_its_own_memory_are_one_line():
    when = "2026-11-16T09:00:00Z"
    rows = memory.feed_of({"memories": [{"type": "decision", "created_at": when},
                                        {"type": "fact", "created_at": "no time"}]},
                          {"decisions": [{"title": "Use one queue", "decided_at": when}]}, [])
    assert [r["text"] for r in rows] == ["Decision recorded: Use one queue"]


# --- the pages ---------------------------------------------------------------------------


class Page:
    """The app with every source of the feed filled as the real sources fill it."""

    def __init__(self, tmp_path, secrets_dir):
        self.clock = Clock(NOW)
        store = SecretStore(secrets_dir)
        gate = open_gate(tmp_path)
        self.memory, self.scans = memory.MemoryCache(), codehardener.CodeHardenerCache()
        history = ProjectHistory(gate.store)
        for state, before in (("todo", 7200), ("done", 3600)):
            history.record(cur([task("Take <b>payments</b>", state)]), NOW - before)
        fakes = fake_sources()
        sources = [Source(k, f.lights, f) for k, f in fakes.items() if k != "codehardener"]

        async def ch():
            self.scans.view = codehardener.normalize(SUMMARY, [])
            self.scans.fetched_at = self.clock()
            return {"codehardener": Result("green", "codehardener: ok")}
        sources.append(Source("codehardener", ("codehardener",), Fake(("codehardener",), ch)))
        self.collector = Collector(sources, store, clock=self.clock)
        self.memory.view = {"stats": memory.normalize_stats(STATS, "2026-11-30"),
                            "recent": memory.normalize_recent(RECENT, []),
                            "decisions": memory.normalize_decisions(DECISIONS, [])}
        self.memory.feed = memory.feed_of(RECENT, DECISIONS, [])
        self.memory.fetched_at = NOW
        gate.store.write(audit.LOG_FILE, line(audit.LOGIN_OK, 30).encode())
        app = home_app.create_app(self.collector, clock=self.clock, start_collector=False,
                                  project=ProjectCache(), memory=self.memory, history=history,
                                  codehardener=self.scans, gate=gate, hasher=cheap_hasher(),
                                  approvals=Approvals(tmp_path / "r", tmp_path / "d"))
        self.client = signed_in(app, self.clock)
        asyncio.run(self.collector.run_round())

    def section(self, path: str) -> str:
        text = self.client.get(path).text
        return re.search(r'<section class="panel [^"]*"(?: id="activity")? data-panel="activity".*?'
                         r"</section>", text, re.S).group(0)


@pytest.fixture
def page(tmp_path, secrets_dir):
    return Page(tmp_path, secrets_dir)


def test_the_system_view_lists_records_of_every_source(page):
    part = page.section("/system")
    said = htmllib.unescape(re.sub(r"<[^>]+>", " ", part))
    for text in ("Signed in", "Finished: Take <b>payments</b>", "Decision recorded: Decision 6",
                 "Scan of atlas-api: "):
        assert text in said, text
    assert "<b>payments" not in part and "Not in this feed" in part
    assert set(re.findall(r'<li><span class="src">([^<]+)</span><span class="txt">', part)) == {
        "Dashboard", "Project", "Memory", "Code hardener"}
    times = re.findall(r'<time class="when" datetime="([^"]+)"', part)
    assert times == sorted(times, reverse=True) and len(times) >= 10
    assert "Preview" not in part


def test_the_overview_shows_the_newest_and_opens_the_rest(page):
    part = page.section("/")
    assert part.count("<li>") == activity.MAX_SHORT and "Signed in" in part
    assert 'href="/system#activity"' in part and "Event router, Compliance" in part
    assert page.client.get("/system").text.count('id="activity"') == 1


def test_a_new_install_says_nothing_is_recorded(tmp_path, secrets_dir):
    clock = Clock(NOW)
    app = home_app.create_app(Collector([], SecretStore(secrets_dir), clock=clock), clock=clock,
                              start_collector=False, project=ProjectCache(),
                              gate=open_gate(tmp_path), hasher=cheap_hasher())
    client = signed_in(app, clock)
    assert "Nothing is recorded yet." in client.get("/system").text
    assert '<span class="word" data-state="none">Nothing yet</span>' in client.get("/").text
