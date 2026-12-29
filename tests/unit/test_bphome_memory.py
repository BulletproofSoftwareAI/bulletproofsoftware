"""The Memory panel on the overview (Task 2.2, M11), offline.

The home app reads memory's dashboard, memory-dashboard:8180 (its gateway's relay, which
lets front through), with the dashboard's read-only token (bphome's copy,
memory-dashboard-read-token) as a Bearer header, on exactly GET /api/stats, /api/recent and
/api/decisions; bphome is GET-only, so there is no search. The panel keeps counts, the tiers,
the type, project and day of the newest memories (never their text) and the newest decision
titles (checked, redacted, escaped). Two "off" lines are always said: Rekor publication and
the Memgraph probe, green with their text until Task 3.5 maps amber (shared allocations).
Every failure (a refused token, a backend error such as the dashboard's "credential in
answer" refusal, a malformed answer, an answer that holds a credential, no answer) is an
error state of the panel with a fixed line and a fix: never a crash, never the backend's
text on the page. The panel's source has no light of its own: /healthz is the lights'.
"""

from __future__ import annotations

import asyncio
import http.server
import json
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "home"))

from bphome import app as home_app  # noqa: E402
from bphome import probes  # noqa: E402
from bphome.collector import Collector  # noqa: E402
from bphome.project import ProjectCache  # noqa: E402
from bphome.secrets import SecretStore  # noqa: E402
from test_bphome import cheap_hasher, open_gate, signed_in  # noqa: E402

try:
    from bphome import memory  # noqa: E402
except ImportError:  # before M11's commit: every test below fails on its own
    memory = None

TOKEN = "R" * 20 + "-read-token-EXAMPLE-value"
TODAY = "2026-11-17"


class Clock:
    def __init__(self, t: float = 1_794_916_800.0):  # 2026-11-17T12:00:00Z, TODAY
        self.t = t

    def __call__(self) -> float:
        return self.t


STATS = {"tier_counts": {"hot": 3, "warm": 2, "cold": 1, "long_term": 7, "short_term": 0,
                         "working": 1},
         "conflict_count": 2, "timeline": [["2026-11-16", 4], [TODAY, 5]],
         "top_accessed": [{"content": "TOP-ACCESSED-CONTENT must never show", "access_count": 9}],
         "counts": {"long_term": 7}}
RECENT = {"memories": [
    {"id": i, "content": f"MEMORY-CONTENT-{i} must never show", "type": "decision" if i % 2 else "fact",
     "project": "bps", "created_at": f"2026-11-1{i}T10:00:00Z"} for i in range(6)]}
DECISIONS = {"total": 7, "decisions": [
    {"id": i, "title": f"Decision {i}", "decision": f"DECISION-TEXT-{i} must never show",
     "project": "bps", "decided_at": f"2026-11-{10 + i:02d}T09:00:00Z"} for i in range(7)]}


class FakeDashboard(http.server.BaseHTTPRequestHandler):
    """memory v1.1.22's dashboard behind its gateway, as the read token sees it."""
    answers: dict = {}
    seen: list = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        FakeDashboard.seen.append((self.command, self.path, self.headers.get("authorization")))
        path = self.path.split("?", 1)[0]
        if self.headers.get("authorization") != f"Bearer {TOKEN}":
            return self.reply(401, b'{"error": "Unauthorized"}')
        status, body = FakeDashboard.answers.get(path, (404, b'{"error": "Not found"}'))
        self.reply(status, body if isinstance(body, bytes) else json.dumps(body).encode())

    def do_POST(self):
        FakeDashboard.seen.append(("POST", self.path, None))
        self.reply(405, b"{}")

    def reply(self, status: int, body: bytes):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def dashboard():
    FakeDashboard.answers = {"/api/stats": (200, STATS), "/api/recent": (200, RECENT),
                             "/api/decisions": (200, DECISIONS)}
    FakeDashboard.seen = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeDashboard)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], FakeDashboard.answers
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def secrets_dir(tmp_path) -> Path:
    d = tmp_path / "bphome"
    d.mkdir()
    (d / "memory-dashboard-read-token").write_text(TOKEN)
    (d / "memory-dashboard-read-token").chmod(0o640)
    return d


class Panel:
    def __init__(self, secrets_dir: Path, port: int):
        self.clock = Clock()
        self.store = SecretStore(secrets_dir)
        self.cache = memory.MemoryCache()
        self.source = memory.memory_source(self.store, self.cache, clock=self.clock,
                                           host="127.0.0.1", port=port)
        collector = Collector([], self.store, clock=self.clock)
        # Milestone 3: the pages are served once setup is complete, with a session.
        gate = open_gate(Path(tempfile.mkdtemp(dir=secrets_dir.parent)))
        app = home_app.create_app(collector, clock=self.clock, start_collector=False,
                                  project=ProjectCache(), memory=self.cache, gate=gate,
                                  hasher=cheap_hasher())
        self.client = signed_in(app, self.clock)

    def ask(self) -> None:
        assert asyncio.run(self.source.fn()) == {}

    def html(self) -> str:
        page = self.client.get("/memory").text
        m = re.search(r'<section class="grid" data-panel="memory".*?</section>', page, re.S)
        assert m, page
        return m.group(0)


@pytest.fixture
def panel(secrets_dir, dashboard):
    port, _ = dashboard
    return Panel(secrets_dir, port)


def said(line: str, html: str) -> bool:
    """The page says ``line`` (Jinja2's autoescape writes an apostrophe as &#39;)."""
    import markupsafe
    return str(markupsafe.escape(line)) in html


def state_of(html: str) -> str:
    return re.search(r'data-panel="memory" data-state="([a-z]+)"', html).group(1)


def plain(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", html))


def pairs(html: str, name: str) -> dict[str, str]:
    part = re.search(rf'<ul class="{name}".*?</ul>', html, re.S).group(0)
    return dict(re.findall(r'<li[^>]*>(?:<i[^>]*></i>)?<span>([^<]*)</span> <b>([^<]*)</b></li>',
                           part))


def rows_of(html: str) -> dict[str, str]:
    return pairs(html, "facts")


def tiers_of(html: str) -> dict[str, str]:
    return pairs(html, "tiers")


def recents_of(html: str) -> list[tuple[str, str, str]]:
    return re.findall(r'<li class="recent"><span class="kind">([^<]*)</span> <span class="txt">'
                      r'([^<]*)</span> <span class="age">([^<]*)</span></li>', html)


def test_the_page_is_a_store_panel_and_a_recent_panel(panel):
    panel.ask()
    html = panel.html()
    assert re.findall(r'<div class="panel (c\d+)">', html) == ["c4", "c8"]
    assert re.findall(r"<h2>([^<]*)</h2>", html) == ["Store", "Recent"]
    assert "Browse and search every memory" in panel.client.get("/memory").text


def test_the_bar_has_one_part_for_each_tier_that_holds_memories(panel):
    panel.ask()
    bar = re.search(r'<svg class="tier-bar".*?</svg>', panel.html(), re.S).group(0)
    parts = re.findall(r'<rect data-tier="([a-z_]+)" x="([\d.]+)%" y="0" width="([\d.]+)%"', bar)
    assert [p[0] for p in parts] == ["hot", "warm", "cold", "long_term", "working"]
    at = 0.0
    for _, x, width in parts:  # each part starts where the one before it ends
        assert abs(float(x) - at) < 0.05
        at = float(x) + float(width)
    assert abs(at - 100) < 0.05
    assert 'role="img"' not in bar and 'aria-hidden="true"' in bar  # the legend says it


def test_an_empty_store_has_a_total_of_0_and_no_bar(panel, dashboard):
    _, answers = dashboard
    answers["/api/stats"] = (200, {"tier_counts": {}, "conflict_count": 0, "timeline": []})
    answers["/api/recent"] = (200, {"memories": []})
    answers["/api/decisions"] = (200, {"total": 0, "decisions": []})
    panel.ask()
    html = panel.html()
    assert '<p class="total"><b>0</b> memories</p>' in html and "tier-bar" not in html
    assert "No memory stored yet." in html and "No decision recorded yet." in html


def test_a_memory_without_a_project_or_a_usable_time_says_only_what_is_known(panel, dashboard):
    _, answers = dashboard
    answers["/api/recent"] = (200, {"memories": [
        {"type": "fact", "created_at": "2026-11-17T11:30:00Z"},
        {"type": "context", "project": "<b>x</b>", "created_at": "someday, later"}, {}]})
    panel.ask()
    assert recents_of(panel.html()) == [
        ("context", "&lt;b&gt;x&lt;/b&gt;", "someday, l"), ("fact", "No project", "30 min ago"),
        ("unknown", "No project", "")]


def test_a_decision_shows_its_title_and_age(panel):
    panel.ask()
    assert ('<li class="decision"><span class="txt">Decision 6</span> '
            '<span class="age">1 day ago</span></li>') in panel.html()


def test_a_time_in_the_future_is_a_date_not_just_now(panel, dashboard):
    """A minute of clock skew is still "just now"."""
    _, answers = dashboard

    def at(seconds: int) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(panel.clock() + seconds))

    answers["/api/recent"] = (200, {"memories": [
        {"type": "fact", "project": "bps", "created_at": at(s)} for s in (86400, 61, 60)]})
    answers["/api/decisions"] = (200, {"total": 1, "decisions": [
        {"id": 1, "title": "Later", "decided_at": at(86400)}]})
    panel.ask()
    html = panel.html()
    assert [age for _, _, age in recents_of(html)] == [at(86400)[:10], at(61)[:10], "just now"]
    assert f'<span class="txt">Later</span> <span class="age">{at(86400)[:10]}</span>' in html


def test_the_newest_decisions_are_chosen_by_time_not_by_its_text(panel, dashboard):
    _, answers = dashboard
    times = ["someday"] + ["2026-11-17T10:00:00+05:00"] * 4 + [
        "2026-11-17T06:00:00Z", "2026-11-17T06:00:00.5Z"]
    answers["/api/decisions"] = (200, {"total": 7, "decisions": [
        {"id": i, "title": f"D{i}", "decided_at": t} for i, t in enumerate(times)]})

    def titles() -> list[str]:
        panel.ask()
        return re.findall(r'<li class="decision"><span class="txt">([^<]*)<', panel.html())

    assert titles() == ["D6", "D5", "D1", "D2", "D3"]
    del answers["/api/decisions"][1]["decisions"][2:]
    assert titles() == ["D1", "D0"]


def test_the_two_notes_are_under_a_closed_more(panel):
    panel.ask()
    page = panel.html()
    more = re.search(r'<details class="more">(.*?)</details>', page, re.S).group(1)
    assert more.count('class="note"') == page.count('class="note"') == 2


def test_the_source_reads_the_dashboard_with_the_read_token_on_three_gets_only():
    assert (memory.HOST, memory.PORT) == ("memory-dashboard", 8180)
    assert memory.READ_CREDENTIAL_FILE == "memory-dashboard-read-token"
    assert memory.PATHS == ("/api/stats", f"/api/recent?limit={memory.MAX_RECENT}",
                            "/api/decisions")


def test_live_counts_tiers_recent_kinds_and_decision_titles(panel):
    panel.ask()
    html = panel.html()
    assert state_of(html) == "live"
    assert '<p class="total"><b>14</b> memories</p>' in html
    assert rows_of(html) == {"Added today": "5", "Disagreements to look at": "2"}
    assert tiers_of(html) == {"Hot": "3", "Warm": "2", "Cold": "1", "Long-term": "7",
                              "Short-term": "0", "Working": "1"}
    # The newest five decision titles, newest first; never a decision's text.
    titles = re.findall(r'<li class="decision"><span class="txt">(.*?)</span>', html)
    assert titles == ["Decision 6", "Decision 5", "Decision 4", "Decision 3", "Decision 2"]
    assert "7 decisions recorded" in html
    # The newest memories by kind, project and age; never their text.
    assert recents_of(html) == [
        ("decision", "bps", "2 days ago"), ("fact", "bps", "3 days ago"),
        ("decision", "bps", "4 days ago"), ("fact", "bps", "5 days ago"),
        ("decision", "bps", "6 days ago")]
    for never in ("MEMORY-CONTENT", "DECISION-TEXT", "TOP-ACCESSED-CONTENT", TOKEN):
        assert never not in panel.client.get("/memory").text, never
    # Exactly the three GETs, each with the read token as a Bearer header.
    assert sorted(FakeDashboard.seen) == sorted(
        ("GET", p, f"Bearer {TOKEN}") for p in memory.PATHS)


# memory v1.1.25 (CHANGELOG "Changed"): /api/stats may answer null for a number it could not
# read, and "unread" names what it could not read. Each null is "could not be read" on the
# page, never 0, and the total is not given while a tier is unknown.
@pytest.mark.parametrize("change, shown, gone", [
    ({"tier_counts": {**STATS["tier_counts"], "hot": None}, "unread": ["the tier counts"]},
     ["Hot could not be read", "Total could not be read", "Added today 5",
      "Disagreements to look at 2", "Warm 2"], ["14 memories", "11 memories", "Hot 0"]),
    ({"tier_counts": {k: None for k in STATS["tier_counts"]}, "unread": ["the tier counts"]},
     ["Hot could not be read", "Working could not be read", "Total could not be read"],
     ["0 memories", "Hot 0"]),
    ({"conflict_count": None, "timeline": [],
      "unread": ["the memories (projects, timeline, meta-memories, stale, conflicts, most accessed)"]},
     ["14 memories", "Added today could not be read",
      "Disagreements to look at could not be read"],
     ["Disagreements to look at 0", "Added today 0"]),
    ({"timeline": [], "unread": ["the memories (projects, timeline, meta-memories, stale, "
                                 "conflicts, most accessed)"]},
     ["Added today could not be read"], ["Added today 0"]),
    ({"conflict_count": None}, ["Disagreements to look at could not be read",
                                "Added today could not be read"],
     ["Disagreements to look at 0"]),
    ({"counts": {"long_term": None}, "pipeline": None, "meta_count": None, "stale_count": None,
      "hot_count": None, "corpora": None, "sensitivity": None, "type_breakdown": None,
      "unread": ["the counts of long_term"]},
     ["14 memories", "Added today 5", "Disagreements to look at 2"], []),
])
def test_a_number_the_dashboard_could_not_read_is_never_shown_as_0(panel, dashboard, change,
                                                                   shown, gone):
    _, answers = dashboard
    answers["/api/stats"] = (200, {**STATS, **change})
    panel.ask()
    html = panel.html()
    assert state_of(html) == "live", html
    words = plain(html)
    for line in shown:
        assert line in words, (line, words)
    for line in gone:
        assert line not in words, (line, words)
    # A bar with a part missing would read as the whole store.
    assert ('class="tier-bar"' in html) == ("Total could not be read" not in words)


@pytest.mark.parametrize("change", [
    {"unread": "the tier counts"}, {"unread": [5]},
    {"tier_counts": {**STATS["tier_counts"], "hot": -1}},
    {"tier_counts": None},
])
def test_null_is_the_one_new_shape(panel, dashboard, change):
    _, answers = dashboard
    answers["/api/stats"] = (200, {**STATS, **change})
    panel.ask()
    assert state_of(panel.html()) == "down"


def test_a_missing_conflict_count_is_the_wrong_shape_not_unread(panel, dashboard):
    _, answers = dashboard
    answers["/api/stats"] = (200, {k: v for k, v in STATS.items() if k != "conflict_count"})
    panel.ask()
    assert state_of(panel.html()) == "down"


def test_the_two_off_lines_are_always_said_green_with_their_text(panel):
    for ask in (False, True):
        if ask:
            panel.ask()
        notes = re.findall(r'<li class="note" data-state="([a-z]+)">(.*?)</li>', panel.html())
        assert notes == [("green", "Rekor publication: off. Proofs stay in this stack."),
                         ("green", "Memgraph probe: off. This stack runs no graph tier.")]


def test_the_same_answer_feeds_the_activity_feed_with_times(panel):
    """test_bphome_activity.py has the feed; here, that the source fills its part."""
    panel.ask()
    assert len(panel.cache.feed) >= 5
    assert all(set(row) == {"at", "text"} and row["at"] > 1_700_000_000 for row in panel.cache.feed)
    assert "must never show" not in str(panel.cache.feed)


def test_checking_before_the_first_answer(panel):
    html = panel.html()
    assert state_of(html) == "checking" and "Checking" in html


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_token_is_the_refused_state_with_its_fix(panel, dashboard, status):
    _, answers = dashboard
    answers["/api/decisions"] = (status, b'{"error": "Forbidden: BACKEND-TEXT"}')
    panel.ask()
    html = panel.html()
    assert state_of(html) == "down" and "Refused" in html
    assert said("The memory dashboard refused the home app's read credential.", html)
    assert "docker compose up -d --force-recreate init" in html
    assert "BACKEND-TEXT" not in html


@pytest.mark.parametrize("path, status, body", [
    ("/api/decisions", 502, b'{"error": "Qdrant error: 200 credential in answer (POST '
                            b'/collections/:x/points/scroll) BACKEND-TEXT"}'),
    ("/api/stats", 500, b'{"error": "Internal error BACKEND-TEXT"}'),
    ("/api/recent", 503, b'{"error": "Qdrant is not reachable BACKEND-TEXT"}'),
])
def test_a_backend_error_is_an_error_state_without_the_backend_s_text(panel, dashboard, path,
                                                                      status, body):
    _, answers = dashboard
    answers[path] = (status, body)
    panel.ask()
    html = panel.html()
    assert state_of(html) == "down" and "Not reachable" not in html
    assert f"The memory dashboard answered {status} for GET {path}." in html
    assert "BACKEND-TEXT" not in html and "credential in answer" not in html
    assert "docker compose logs memory-dashboard" in html


@pytest.mark.parametrize("path, body", [
    ("/api/stats", b"not json BACKEND-TEXT"),
    ("/api/stats", json.dumps({**STATS, "tier_counts": {"hot": "BACKEND-TEXT"}}).encode()),
    ("/api/stats", json.dumps({**STATS, "conflict_count": -1}).encode()),
    ("/api/recent", json.dumps({"memories": "BACKEND-TEXT"}).encode()),
    ("/api/recent", json.dumps({"memories": [{"type": 5}]}).encode()),
    ("/api/decisions", json.dumps({"decisions": [{"title": ["BACKEND-TEXT"]}]}).encode()),
    ("/api/decisions", json.dumps([1, 2]).encode()),
])
def test_a_malformed_answer_is_an_error_state_with_a_fixed_line(panel, dashboard, path, body):
    _, answers = dashboard
    answers[path] = (200, body)
    panel.ask()
    html = panel.html()
    assert state_of(html) == "down"
    assert said(f"The memory dashboard's answer to GET {path} was not the expected shape.", html)
    assert "BACKEND-TEXT" not in html


def test_an_answer_that_holds_the_home_app_s_credential_is_refused_whole(panel, dashboard):
    _, answers = dashboard
    leaky = json.loads(json.dumps(DECISIONS))
    leaky["decisions"][6]["title"] = f"see {TOKEN}"
    answers["/api/decisions"] = (200, leaky)
    panel.ask()
    page = panel.client.get("/memory").text
    html = panel.html()
    assert state_of(html) == "down"
    assert said("The memory dashboard's answer to GET /api/decisions held a credential; it was "
                "dropped.", html)
    assert TOKEN not in page and "Decision 5" not in html


def test_a_dashboard_that_is_down_is_not_reachable(secrets_dir):
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    p = Panel(secrets_dir, port)
    p.ask()
    html = p.html()
    assert state_of(html) == "down" and "Not reachable" in html
    assert "The memory dashboard is not reachable: connection refused." in html


def test_an_unreadable_read_token_is_an_error_state_and_nothing_is_sent(secrets_dir, dashboard):
    port, _ = dashboard
    (secrets_dir / memory.READ_CREDENTIAL_FILE).chmod(0o644)
    p = Panel(secrets_dir, port)
    p.ask()
    html = p.html()
    assert state_of(html) == "down"
    assert "cannot read the credential memory-dashboard-read-token" in html
    assert FakeDashboard.seen == []


def test_a_failure_after_a_good_answer_shows_the_last_good_time(panel, dashboard):
    panel.ask()
    _, answers = dashboard
    answers["/api/stats"] = (502, b"{}")
    panel.clock.t += 10
    panel.ask()
    html = panel.html()
    assert state_of(html) == "down" and "Last good answer:" in html
    assert "14 memories" not in plain(html)


def test_an_answer_older_than_30_s_is_stale_never_live(panel):
    panel.ask()
    panel.clock.t += memory.STALE_AFTER_S + 1
    html = panel.html()
    assert state_of(html) == "stale" and "Stale" in html
    assert "14 memories" not in plain(html)


def test_untrusted_titles_are_escaped(panel, dashboard):
    _, answers = dashboard
    hostile = json.loads(json.dumps(DECISIONS))
    hostile["decisions"][6]["title"] = '<script>alert(1)</script>'
    answers["/api/decisions"] = (200, hostile)
    panel.ask()
    html = panel.html()
    assert "<script>" not in html and "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_the_probe_never_raises(panel, dashboard, monkeypatch):
    async def boom(*a, **kw):
        raise RuntimeError("BACKEND-TEXT")
    monkeypatch.setattr(probes, "http_get", boom)
    panel.ask()
    html = panel.html()
    assert state_of(html) == "down" and "BACKEND-TEXT" not in html


def test_without_a_cache_the_panel_says_not_read(secrets_dir, tmp_path):
    store = SecretStore(secrets_dir)
    clock = Clock()
    app = home_app.create_app(Collector([], store, clock=clock), clock=clock,
                              start_collector=False, gate=open_gate(tmp_path),
                              hasher=cheap_hasher())
    page = signed_in(app, clock).get("/memory").text
    assert 'data-panel="memory"' in page, "not the memory page"
    m = re.search(r'data-panel="memory".*?</section>', page, re.S)
    # Memory is part of this build (W12, 2026-11-23): an app without its reader says that
    # it does not read it, never that it is not installed.
    assert "Not read by this page" in m.group(0)
    assert "Not installed in this build" not in m.group(0)


def test_the_panel_source_has_no_light_and_serve_wires_it(secrets_dir):
    store = SecretStore(secrets_dir)
    cache = memory.MemoryCache()
    sources = probes.default_sources(store, ProjectCache(), memory=cache)
    panel_sources = [s for s in sources if s.key == "memory-panel"]
    assert len(panel_sources) == 1 and panel_sources[0].lights == ()
    assert {s.key for s in probes.default_sources(store, ProjectCache())} == \
        {s.key for s in sources} - {"memory-panel"}
    text = (Path(home_app.__file__)).read_text()
    serve = text[text.index("def serve()"):]
    assert "MemoryCache()" in serve and "memory=memory_cache" in serve
