"""The Code hardener view, its overview panel and its light (the owner's ruling, 2026-11-30:
"Own stack, auto-joined"), offline.

Code Hardener runs as its own compose project; the home app asks its API, codehardener:4000,
GET /health and GET /api/v1/dashboard/summary, with the read-only key its pairing step writes
to /secrets/bphome/codehardener-read-key, sent as "Authorization: ApiKey <key>" on the summary
only. Here a local HTTP server stands in for that API (as test_bphome_memory.py's does for
memory's dashboard), so the three states are pinned without a stack:

  - not installed: no key file (its pairing writes it); the light, the view and the panel read
    "Not installed" in grey, never amber or red, and show the one command that adds it;
    nothing is asked;
  - not reachable: the key is there and a request fails; the reason names the request and
    its HTTP status or the kind of error, never a trace; the light is red;
  - live: Code Hardener's own figures and newest scans, escaped; the light is green.

No state shows the preview label or sample data, the light is outside the stack (/healthz
does not count it), and the key is in no page, header or log line.
"""

from __future__ import annotations

import asyncio
import copy
import html as htmllib
import http.server
import json
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "home"))

from bphome import app as home_app  # noqa: E402
from bphome import codehardener  # noqa: E402
from bphome.collector import Collector  # noqa: E402
from bphome.lights import BY_NAME  # noqa: E402
from bphome.project import ProjectCache  # noqa: E402
from bphome.secrets import SecretStore  # noqa: E402
from test_bphome import cheap_hasher, open_gate, signed_in  # noqa: E402

KEY = "bpch_" + "K" * 24 + "-read-key-EXAMPLE"
SUMMARY_PATH = "/api/v1/dashboard/summary"
# Shaped as Code Hardener v0.2.2's getDashboardSummary answers (dashboard.controller.ts).
SUMMARY = {"success": True, "data": {
    "qualityScore": 842, "qualityScoreLevel": "good",
    "qualityScoreCoverage": {"evaluated": True, "gapCount": 0, "ceilingApplied": False,
                             "explanation": "EXPLANATION-TEXT must never show"},
    "scoreTrend": "up", "projectCount": 3,
    "openFindings": {"total": 41, "critical": 1, "high": 4, "medium": 13, "low": 21, "info": 2,
                     "actionable": 39, "informational": 2},
    "scansThisMonth": 12, "scanLimit": None,
    "scoreHistory": [{"score": 800, "date": "2026-11-20T10:00:00.000Z", "project": "atlas-api"}],
    "recentScans": [
        {"id": "s2", "projectId": "p2", "projectName": "<b>harbor</b> & co", "status": "running",
         "score": None, "scoreRaw": None, "qualityLevel": None,
         "createdAt": "2026-11-30T09:15:42.120Z",
         "findingsCount": {"critical": 0, "high": 0, "medium": 0, "low": 0, "info": 0}},
        {"id": "s3", "projectId": "p3", "projectName": "ledger-sync", "status": "failed",
         "score": None, "scoreRaw": None, "qualityLevel": None,
         "createdAt": "2026-11-28T17:02:00.000Z",
         "findingsCount": {"critical": 0, "high": 0, "medium": 0, "low": 0, "info": 0}},
        {"id": "s1", "projectId": "p1", "projectName": "atlas-api", "status": "completed",
         "score": 842, "scoreRaw": 842, "qualityLevel": "good",
         "createdAt": "2026-11-29T08:00:00.000Z",
         "findingsCount": {"critical": 1, "high": 4, "medium": 13, "low": 21, "info": 2}}],
    "recentProjects": [{"id": "p1", "name": "atlas-api", "lastScore": 842}],
    "criticalFindings": [{"id": "f1", "title": "FINDING-TITLE must never show",
                          "severity": "critical", "project": {"id": "p1", "name": "atlas-api"}}]}}
# Fictional sample data the preview showed; none of it may remain.
SAMPLE_WORDS = ("harbor-checkout", "field-notes", "tide-tables", "Scan now",
                "All 4 projects · up 5 since the last scan", home_app.PREVIEW)


class Clock:
    def __init__(self, t: float = 1_796_029_200.0):  # 2026-11-30T09:00:00Z
        self.t = t

    def __call__(self) -> float:
        return self.t


class FakeCodeHardener(http.server.BaseHTTPRequestHandler):
    """Code Hardener's API as the read-only key sees it: /health open, the summary behind
    the key, every write refused."""
    answers: dict = {}
    seen: list = []
    delay: float = 0.0

    def log_message(self, *a):
        pass

    def do_GET(self):
        FakeCodeHardener.seen.append(("GET", self.path, self.headers.get("authorization")))
        if FakeCodeHardener.delay and self.path == SUMMARY_PATH:
            time.sleep(FakeCodeHardener.delay)
        if self.path == "/health":
            status, body = FakeCodeHardener.answers["/health"]
        elif self.path == SUMMARY_PATH:
            if self.headers.get("authorization") != f"ApiKey {KEY}":
                status, body = 401, {"success": False, "error": {"code": "UNAUTHORIZED"}}
            else:
                status, body = FakeCodeHardener.answers[SUMMARY_PATH]
        else:
            status, body = 404, {"success": False}
        self.reply(status, body if isinstance(body, bytes) else json.dumps(body).encode())

    def do_POST(self):
        FakeCodeHardener.seen.append(("POST", self.path, self.headers.get("authorization")))
        self.reply(403, b'{"success": false}')

    def reply(self, status: int, body: bytes):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def api():
    FakeCodeHardener.answers = {"/health": (200, {"success": True,
                                                  "data": {"status": "healthy"}}),
                                SUMMARY_PATH: (200, copy.deepcopy(SUMMARY))}
    FakeCodeHardener.seen = []
    FakeCodeHardener.delay = 0.0
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeCodeHardener)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], FakeCodeHardener.answers
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def secrets_dir(tmp_path) -> Path:
    d = tmp_path / "bphome"
    d.mkdir()
    (d / codehardener.KEY_FILE).write_text(KEY + "\n")
    (d / codehardener.KEY_FILE).chmod(0o640)
    return d


class Home:
    """The app with Code hardener's own source, and nothing else, against ``port``."""

    def __init__(self, secrets_dir: Path, port: int):
        self.clock = Clock()
        self.store = SecretStore(secrets_dir)
        self.cache = codehardener.CodeHardenerCache()
        self.source = codehardener.codehardener_source(self.store, self.cache, clock=self.clock,
                                                       host="127.0.0.1", port=port)
        self.collector = Collector([self.source], self.store, clock=self.clock)
        gate = open_gate(Path(tempfile.mkdtemp(dir=secrets_dir.parent)))
        app = home_app.create_app(self.collector, clock=self.clock, start_collector=False,
                                  project=ProjectCache(), codehardener=self.cache, gate=gate,
                                  hasher=cheap_hasher())
        self.client = signed_in(app, self.clock)

    def round(self) -> None:
        asyncio.run(self.collector.run_round())

    def light(self):
        return self.collector.entries[codehardener.LIGHT]

    def view(self) -> str:
        r = self.client.get(home_app.CODEHARDENER_PATH)
        assert r.status_code == 200
        main = r.text[r.text.index('<main id="main"'):r.text.index("</main>")]
        return main

    def panel(self) -> str:
        page = self.client.get("/").text
        m = re.search(r'<section class="panel c4" data-panel="codehardener".*?</section>', page,
                      re.S)
        assert m, page
        return m.group(0)


def text_of(html: str) -> str:
    return htmllib.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)))


def assert_no_key(home: Home, capsys, *pages: str) -> None:
    """The key is in no page, header or log line (in whole or in part)."""
    logs = capsys.readouterr()
    shown = [*pages, logs.out, logs.err]
    for path in ("/", home_app.CODEHARDENER_PATH, "/system", "/healthz"):
        r = home.client.get(path)
        shown += [r.text, json.dumps(dict(r.headers))]
    shown += [home.light().reason, home.light().fix or ""]
    for blob in shown:
        assert KEY not in blob and KEY[:16] not in blob and KEY[-16:] not in blob


def test_the_light_is_outside_the_stack():
    spec = BY_NAME[codehardener.LIGHT]
    assert (spec.label, spec.source, spec.stack) == ("Code hardener", "codehardener", False)
    assert (codehardener.HOST, codehardener.PORT) == ("codehardener", 4000)
    assert codehardener.CALL_S <= 3
    assert "/codehardener" not in home_app.PREVIEWS


ZERO = {"critical": 0, "high": 0, "medium": 0, "low": 0, "info": 0}


@pytest.mark.parametrize("change, said", [
    ({"status": "completed", "qualityLevel": "good"}, "0 open findings"),
    ({"status": "completed", "qualityLevel": "unknown"}, "findings not measured"),
    ({"status": "completed", "qualityLevel": None}, "findings not measured"),
    ({"status": "completed", "qualityLevel": None, "findingsCount": {**ZERO, "high": 2}},
     "2 open findings"),
    ({"status": "running"}, ""), ({"status": "queued"}, ""), ({"status": "pending"}, ""),
    ({"status": "failed"}, ""), ({"status": "cancelled"}, ""), ({"status": "paused"}, ""),
    ({"status": "failed", "findingsCount": {**ZERO, "high": 2}}, "")])
def test_only_a_completed_scan_has_a_count_and_no_tool_is_not_measured(change, said):
    """Code Hardener's summary sends 0 for every scan. Its verdict on one in which no tool
    finished is "unknown"."""
    doc = copy.deepcopy(SUMMARY)
    doc["data"]["recentScans"] = [{**doc["data"]["recentScans"][0], "findingsCount": ZERO,
                                   **change}]
    assert codehardener.normalize(doc, [])["scans"][0]["findings"] == said


def test_open_findings_nobody_measured_are_not_zero(secrets_dir, api):
    """No completed scan, or one in which no tool finished: the verdict is "unknown"."""
    port, answers = api
    data = answers[SUMMARY_PATH][1]["data"]
    data.update(qualityScoreLevel="unknown", openFindings={**ZERO, "total": 0})
    home = Home(secrets_dir, port)
    home.round()
    view, panel = text_of(home.view()), text_of(home.panel())
    assert "Open findings not measured" in view and "findings not measured" in panel
    assert "0 Critical" not in view and "0 Critical" not in panel
    assert "0 open findings" not in view + panel + home.light().reason
    data["qualityScoreLevel"] = "good"
    home.round()
    assert "0 Critical" in text_of(home.view())
    assert "0 open findings" in text_of(home.panel())


def test_live_shows_code_hardener_s_own_figures_and_newest_scans(secrets_dir, api, capsys):
    port, _ = api
    home = Home(secrets_dir, port)
    home.round()
    light = home.light()
    assert (light.state, light.reason) == (
        "green", "codehardener: ok: Code hardener answers; 3 projects, 41 open findings")
    # Two requests: /health without the key, the summary with it; nothing else, no write.
    assert sorted(FakeCodeHardener.seen) == sorted([("GET", "/health", None),
                                                    ("GET", SUMMARY_PATH, f"ApiKey {KEY}")])
    view = home.view()
    text = text_of(view)
    assert 'data-panel="ch-summary" data-state="live"' in view
    for line in ("Quality score 842 of 1000 good", "Projects 3", "Scans this month 12",
                 "Open findings 41 2 informational", "1 Critical", "4 High", "13 Medium",
                 "21 Low", "Newest scans", "Checked: 2026-11-30 09:00:00 UTC"):
        assert line in text, line
    # Newest first: project, status, time, the open findings of a completed one; the names
    # escaped.
    scans = re.findall(r'<li class="scan">(.*?)</li>', view)
    assert [text_of(s).strip() for s in scans] == [
        "<b>harbor</b> & co running · 2026-11-30 09:15 UTC",
        "atlas-api completed · 2026-11-29 08:00 UTC · 41 open findings",
        "ledger-sync failed · 2026-11-28 17:02 UTC"]
    assert "&lt;b&gt;harbor&lt;/b&gt; &amp; co" in view and "<b>harbor</b>" not in view
    panel = home.panel()
    assert 'data-state="live"' in panel and '<span class="dot" data-state="green"' in panel
    assert "Quality score 842 of 1000 (good)" in text_of(panel)
    assert "3 projects · 12 scans this month · 41 open findings" in text_of(panel)
    assert '<a class="open" href="/codehardener" aria-label="Open Code hardener">Open</a>' in panel
    for page in (view, panel):
        for word in (*SAMPLE_WORDS, "must never show", 'class="sample"', "preview"):
            assert word not in page, word
        for tag in ("<form", "<button", "<input", "<script", "<iframe", "<img", " style="):
            assert tag not in page.lower(), tag
    assert_no_key(home, capsys, view, panel)


def test_a_score_code_hardener_could_not_assess_is_not_shown_as_a_number(secrets_dir, api):
    port, answers = api
    answers[SUMMARY_PATH][1]["data"]["qualityScoreLevel"] = "unknown"
    home = Home(secrets_dir, port)
    home.round()
    assert home.light().state == "green"
    assert "Quality score not assessed" in text_of(home.view())
    assert "842" not in home.view() and "842" not in home.panel()


def test_not_installed_says_so_and_shows_the_one_command(secrets_dir, api, capsys):
    port, _ = api
    (secrets_dir / codehardener.KEY_FILE).unlink()
    home = Home(secrets_dir, port)
    home.round()
    light = home.light()
    assert (light.state, light.reason, light.fix) == (
        "absent", "codehardener: not installed: there is no read key from Code hardener's "
                  "pairing (codehardener-read-key)", None)
    assert FakeCodeHardener.seen == []  # without the key nothing is asked
    for page in (home.view(), home.panel()):
        text = text_of(page)
        assert 'data-state="absent"' in page
        assert '<span class="dot" data-state="absent"' in page
        assert "Not installed — add it with bulletproof-install.sh --add codehardener" in text
        assert "<code>bulletproof-install.sh --add codehardener</code>" in page
        for word in (*SAMPLE_WORDS, "Not installed in this build", "Not connected", "Traceback",
                     'data-state="amber"', 'data-state="red"', "Fix:"):
            assert word not in page, word
    system = home.client.get("/system").text
    row = re.search(r'<li class="light" data-light="codehardener".*?</li>', system, re.S).group(0)
    assert 'data-state="absent"' in row and "Not installed" in row
    assert "<code>bulletproof-install.sh --add codehardener</code>" in row
    assert "Fix:" not in row and "Last good" not in row
    # Outside the stack: /healthz never names it.
    assert "codehardener" not in home.client.get("/healthz").text
    assert_no_key(home, capsys)


def summary_echoing_the_key():
    return (200, {"success": True, "data": {**SUMMARY["data"], "projectCount": 1,
                                            "note": f"key {KEY}"}})


@pytest.mark.parametrize("case, change, reason, word", [
    ("health down", {"/health": (503, {"success": False})},
     "codehardener: GET /health answered HTTP 503", "Not reachable"),
    ("key refused", {SUMMARY_PATH: (401, {"success": False})},
     f"codehardener: GET {SUMMARY_PATH} answered HTTP 401: Code hardener refused the home "
     f"app's read key", "Refused"),
    ("forbidden", {SUMMARY_PATH: (403, {"success": False})},
     f"codehardener: GET {SUMMARY_PATH} answered HTTP 403: Code hardener refused the home "
     f"app's read key", "Refused"),
    ("server error", {SUMMARY_PATH: (500, b"Error: at Object.<anonymous> (/app/dist/x.js:1:2)")},
     f"codehardener: GET {SUMMARY_PATH} answered HTTP 500", "Not reachable"),
    ("not json", {SUMMARY_PATH: (200, b"<html>not json</html>")},
     f"codehardener: GET {SUMMARY_PATH} did not answer the expected summary", "Not reachable"),
    ("wrong shape", {SUMMARY_PATH: (200, {"success": True, "data": {"qualityScore": "high"}})},
     f"codehardener: GET {SUMMARY_PATH} did not answer the expected summary", "Not reachable"),
    ("envelope says no", {SUMMARY_PATH: (200, {"success": False, "data": SUMMARY["data"]})},
     f"codehardener: GET {SUMMARY_PATH} did not answer the expected summary", "Not reachable"),
    ("key in answer", "echo",
     f"codehardener: the answer to GET {SUMMARY_PATH} held a credential; it was dropped",
     "Not reachable"),
])
def test_unreachable_names_the_request_and_its_status(secrets_dir, api, capsys, case, change,
                                                       reason, word):
    port, answers = api
    home = Home(secrets_dir, port)
    home.round()
    assert home.light().state == "green"
    answers.update({SUMMARY_PATH: summary_echoing_the_key()} if change == "echo" else change)
    home.clock.t += 10
    home.round()
    light = home.light()
    # A refused key is the key's fault, not the containers': the setup replaces it.
    fix = codehardener.REPAIR_FIX if word == "Refused" else codehardener.DOWN_FIX
    assert (light.state, light.reason, light.fix) == ("red", reason, fix), case
    for page in (home.view(), home.panel()):
        text = text_of(page)
        assert 'data-state="down"' in page, case
        assert word in text and reason in text, case
        assert "Last good: 2026-11-30 09:00:00 UTC" in text, case
        assert f"Fix: {fix}" in text, case
        # The last good figures are not shown as live, and nothing of the answer is shown.
        for gone in ("842", "Newest scans", "anonymous", "dist/x.js", "Traceback",
                     "not json", *SAMPLE_WORDS):
            assert gone not in text, (case, gone)
    assert_no_key(home, capsys)


def test_no_answer_and_a_slow_answer_are_not_reachable(secrets_dir, api, capsys, monkeypatch):
    port, _ = api
    # Nothing listens on the port: the kind of error, not a trace.
    closed = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeCodeHardener)
    dead = closed.server_address[1]
    closed.server_close()
    home = Home(secrets_dir, dead)
    home.round()
    assert (home.light().state, home.light().reason) == (
        "red", "codehardener: not reachable: connection refused")
    assert "Not reachable codehardener: not reachable: connection refused" in text_of(home.view())
    # A summary slower than the per-request limit is cut off at it.
    monkeypatch.setattr(codehardener, "CALL_S", 0.3)
    FakeCodeHardener.delay = 1.0
    slow = Home(secrets_dir, port)
    started = time.monotonic()
    slow.round()
    assert time.monotonic() - started < 1.0
    assert (slow.light().state, slow.light().reason) == (
        "red", f"codehardener: GET {SUMMARY_PATH} had no answer within 0.3 s")
    assert slow.cache.view is None and 'data-state="down"' in slow.view()
    assert_no_key(slow, capsys)


def test_a_key_the_reader_refuses_is_not_reachable_not_not_installed(secrets_dir, api, capsys):
    port, _ = api
    (secrets_dir / codehardener.KEY_FILE).chmod(0o644)
    home = Home(secrets_dir, port)
    home.round()
    assert home.light().state == "red"
    assert home.light().reason == (
        "codehardener: the home app's read key for Code hardener cannot be used: cannot read the "
        "credential codehardener-read-key: can be read or written by others (mode 0644); refused")
    assert FakeCodeHardener.seen == []
    view = home.view()
    assert 'data-state="down"' in view
    # The key is the fault, not the containers: the view says so and sends the user to the
    # setup, which replaces a key that does not work.
    text = text_of(view)
    assert "Key unusable" in text and "Not reachable" not in text
    assert codehardener.REPAIR_FIX in htmllib.unescape(text)
    assert codehardener.DOWN_FIX not in htmllib.unescape(text)


def test_no_proxy_setting_is_read(secrets_dir, api, monkeypatch):
    """The requests go to the constant address on a plain socket: a proxy setting in the
    environment changes nothing."""
    port, _ = api
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy",
                 "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    home = Home(secrets_dir, port)
    home.round()
    assert home.light().state == "green"
    assert sorted(path for _, path, _ in FakeCodeHardener.seen) == sorted(["/health",
                                                                         SUMMARY_PATH])


def test_stale_and_checking_are_never_shown_as_live(secrets_dir, api):
    port, _ = api
    home = Home(secrets_dir, port)
    assert 'data-state="checking"' in home.view() and "Checking" in text_of(home.panel())
    home.round()
    assert 'data-state="live"' in home.view()
    home.clock.t += 31
    for page in (home.view(), home.panel()):
        text = text_of(page)
        assert 'data-state="stale"' in page and "Stale" in text
        assert "842" not in text and "Last good: 2026-11-30 09:00:00 UTC" in text


def test_the_answer_s_text_is_checked_and_cut(secrets_dir, api):
    port, answers = api
    data = answers[SUMMARY_PATH][1]["data"]
    data["recentScans"] = [dict(data["recentScans"][2], projectName="p\x1b[31m" + "x" * 80)]
    home = Home(secrets_dir, port)
    home.round()
    scan = text_of(re.search(r'<li class="scan">(.*?)</li>', home.view()).group(1))
    project = scan.split(" completed")[0].strip()
    assert "\x1b" not in project and len(project) == codehardener.MAX_WORD
    assert project.endswith("…")


def test_postgres_text_times_are_shown_as_code_hardener_0_2_2_sends_them(secrets_dir, api):
    # Code Hardener 0.2.2's summary gives each newest scan's createdAt as Postgres prints a
    # timestamptz ("2026-11-30 23:43:08.487826+00": a space and "+00"), not ISO 8601 (seen
    # live by tests/container/test_codehardener.py); the page shows it like the ISO form, and
    # newest first across both forms.
    port, answers = api
    data = answers[SUMMARY_PATH][1]["data"]
    data["recentScans"] = [dict(data["recentScans"][1], createdAt="2026-11-29 08:00:00.5+00"),
                           dict(data["recentScans"][0], createdAt="2026-11-30 23:43:08.487826+00"),
                           dict(data["recentScans"][2], createdAt="2026-11-30T09:15:42.120Z")]
    home = Home(secrets_dir, port)
    home.round()
    assert home.light().state == "green", home.light().reason
    scans = [text_of(s).strip() for s in re.findall(r'<li class="scan">(.*?)</li>', home.view())]
    assert [s.split(" · ")[1] for s in scans] == [
        "2026-11-30 23:43 UTC", "2026-11-30 09:15 UTC", "2026-11-29 08:00 UTC"], scans


def test_a_time_with_another_offset_is_shown_and_sorted_in_utc(secrets_dir, api):
    # A database whose TimeZone is not UTC prints its own offset: 08:00+05:30 is 02:30 UTC,
    # older than 09:15 UTC, though it reads later as text.
    port, answers = api
    data = answers[SUMMARY_PATH][1]["data"]
    data["recentScans"] = [dict(data["recentScans"][0], createdAt="2026-11-30 08:00:00+05:30"),
                           dict(data["recentScans"][1], createdAt="2026-11-30T09:15:00Z")]
    home = Home(secrets_dir, port)
    home.round()
    scans = [text_of(s).strip() for s in re.findall(r'<li class="scan">(.*?)</li>', home.view())]
    assert [s.split(" · ")[1] for s in scans] == ["2026-11-30 09:15 UTC", "2026-11-30 02:30 UTC"]


@pytest.mark.parametrize("value", ["2026-11-30 23:43", "30/11/2026 23:43", "", "2026-11-30",
                                   "2026-13-45 25:61"])
def test_a_time_in_no_known_form_is_refused(value):
    if value == "2026-11-30 23:43":
        assert codehardener.moment(value) == "2026-11-30 23:43"   # no zone: shown without UTC
        return
    with pytest.raises(codehardener.Shape):
        codehardener.moment(value)
