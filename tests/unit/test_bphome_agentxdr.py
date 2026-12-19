"""The AgentXDR light and its overview panel, offline.

AgentXDR runs as its own compose project beside BPS.ai, installed by the picker
(bulletproof-install.sh, catalog entry "agentxdr"). When the dashboard is installed too, the
picker joins AgentXDR to the stack's `xdr` network as `agentxdr` (agentxdr/agentxdr.bps.yaml),
and the home app asks it GET /health on agentxdr:8701: no auth, the health/v1 document, HTTP
200 while ok or degraded, 503 when down (bulletproof-agentxdr, src/agentxdr/server.py). Here a
local HTTP server stands in for AgentXDR (as test_bphome_codehardener.py's does for Code
Hardener), so every state is pinned without a stack:

  - not installed: BP_TOOLS_NOT_INSTALLED names agentxdr; the light and the panel read "Not
    installed" in grey, never amber or red, and show the one command that adds it; nothing is
    asked;
  - green: status ok; amber: status degraded, the degraded checks named in the reason;
  - red: status down, a 503, no answer, a slow answer, an answer of the wrong shape or of
    another contract, or one that holds a credential; the reason is short and never a trace;
  - the panel: the version, the overall status, the mode and one row per check (its name, its
    status word and its detail), each cleaned, cut and escaped.

Alerts (/v1/alerts) need a reader token and are not shown. The light is outside the stack
(/healthz does not count it).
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
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bphome import agentxdr  # noqa: E402
from bphome import app as home_app  # noqa: E402
from bphome import probes  # noqa: E402
from bphome.collector import Collector  # noqa: E402
from bphome.lights import ABSENT, BY_NAME, add_line  # noqa: E402
from bphome.project import ProjectCache  # noqa: E402
from bphome.secrets import SecretStore  # noqa: E402
from test_bphome import cheap_hasher, open_gate, signed_in  # noqa: E402

SECRET = "bphome-session-key-EXAMPLE-0123456789"
# Shaped as AgentXDR 0.4.4's GET /health answers (server.py, ControlPlane.health).
HEALTH = {"contract": "health/v1", "name": "agentxdr", "version": "0.4.4", "status": "ok",
          "checks": [{"name": "ledger", "status": "ok", "detail": "128 records"},
                     {"name": "judge", "status": "off", "detail": "not configured"},
                     {"name": "broker_feed", "status": "off", "detail": "not configured"},
                     {"name": "router_feed", "status": "ok", "detail": "cursor 42"},
                     {"name": "containment", "status": "off",
                      "detail": "alert-only (no broker link)"},
                     {"name": "alert_webhook", "status": "off", "detail": "not configured"}],
          "ok": True, "mode": "shadow"}
# What the installer's tools.env says while it has joined AgentXDR to the stack.
JOINED = {"BP_TOOLS_JOINED": "agentxdr"}


class Clock:
    def __init__(self, t: float = 1_797_000_000.0):  # 2026-12-11T14:40:00Z
        self.t = t

    def __call__(self) -> float:
        return self.t


class FakeAgentXDR(http.server.BaseHTTPRequestHandler):
    """AgentXDR's API as an anonymous caller sees it: /health open, everything else 401."""
    answer: tuple = (200, HEALTH)
    seen: list = []
    delay: float = 0.0

    def log_message(self, *a):
        pass

    def do_GET(self):
        FakeAgentXDR.seen.append(("GET", self.path, self.headers.get("authorization")))
        if FakeAgentXDR.delay:
            time.sleep(FakeAgentXDR.delay)
        if self.path == "/health":
            status, body = FakeAgentXDR.answer
        else:
            status, body = 401, {"detail": "a token is required"}
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def api():
    FakeAgentXDR.answer = (200, copy.deepcopy(HEALTH))
    FakeAgentXDR.seen = []
    FakeAgentXDR.delay = 0.0
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeAgentXDR)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def secrets_dir(tmp_path) -> Path:
    d = tmp_path / "bphome"
    d.mkdir()
    (d / "session-key").write_text(SECRET + "\n")
    (d / "session-key").chmod(0o640)
    return d


def answer(http: int = 200, **changes) -> tuple:
    return (http, {**copy.deepcopy(HEALTH), **changes})


class Home:
    """The app with AgentXDR's own source, and nothing else, against ``port``."""

    def __init__(self, secrets_dir: Path, port: int, environ: dict | None = None):
        self.clock = Clock()
        self.store = SecretStore(secrets_dir)
        self.cache = agentxdr.AgentXDRCache()
        self.source = agentxdr.agentxdr_source(self.store, self.cache, clock=self.clock,
                                               host="127.0.0.1", port=port,
                                               environ=JOINED if environ is None
                                               else environ)
        self.collector = Collector([self.source], self.store, clock=self.clock)
        gate = open_gate(Path(tempfile.mkdtemp(dir=secrets_dir.parent)))
        app = home_app.create_app(self.collector, clock=self.clock, start_collector=False,
                                  project=ProjectCache(), agentxdr=self.cache, gate=gate,
                                  hasher=cheap_hasher())
        self.client = signed_in(app, self.clock)

    def round(self) -> None:
        asyncio.run(self.collector.run_round())

    def light(self):
        return self.collector.entries[agentxdr.LIGHT]

    def page(self) -> str:
        r = self.client.get("/")
        assert r.status_code == 200
        return r.text

    def panel(self) -> str:
        m = re.search(r'<section class="panel c4" data-panel="agentxdr".*?</section>',
                      self.page(), re.S)
        assert m
        return m.group(0)

    def row(self) -> str:
        system = self.client.get("/system").text
        return re.search(r'<li class="light" data-light="agentxdr".*?</li>', system,
                         re.S).group(0)


def text_of(html: str) -> str:
    return htmllib.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)))


def checks_of(panel: str) -> list[str]:
    return [text_of(c).strip() for c in re.findall(r'<li class="check"[^>]*>(.*?)</li>', panel,
                                                   re.S)]


# --- the table ---------------------------------------------------------------------------


def test_the_light_is_agentxdr_s_outside_the_stack():
    spec = BY_NAME[agentxdr.LIGHT]
    assert (spec.name, spec.label, spec.source, spec.tool, spec.stack) == (
        "agentxdr", "AgentXDR", "agentxdr", "agentxdr", False)
    # The address is a constant, never a setting.
    assert (agentxdr.HOST, agentxdr.PORT, agentxdr.PATH) == ("agentxdr", 8701, "/health")
    assert agentxdr.CALL_S <= 3 and agentxdr.CALL_S < agentxdr.ASK_S < 4
    assert agentxdr.LIGHT in probes.OWN_PROBES
    # The panel sits beside Code hardener's, the same width.
    keys = [p[0] for p in home_app.PANELS]
    assert keys[keys.index("codehardener") + 1] == "agentxdr"
    spans = {p[0]: p[4] for p in home_app.PANELS}
    assert spans["agentxdr"] == spans["codehardener"] == "c4"
    assert "agentxdr" not in home_app.PANEL_PREVIEWS


def test_default_sources_ask_agentxdr_only_while_it_is_installed(secrets_dir):
    store = SecretStore(secrets_dir)
    installed = {s.key: s for s in probes.default_sources(store, ProjectCache(), environ=JOINED)}
    assert installed["agentxdr"].lights == ("agentxdr",)
    assert installed["agentxdr"].decides_presence
    assert asyncio.run(installed["agentxdr"].fn())["agentxdr"].state != ABSENT
    left_out = {s.key: s for s in probes.default_sources(
        store, ProjectCache(), environ={"BP_TOOLS_NOT_INSTALLED": "event-router,agentxdr"})}
    result = asyncio.run(left_out["agentxdr"].fn())["agentxdr"]
    assert (result.state, result.reason) == (
        ABSENT, "agentxdr: not installed: BP_TOOLS_NOT_INSTALLED names agentxdr")


# --- the states --------------------------------------------------------------------------


def test_ok_is_green_and_the_panel_shows_version_status_mode_and_each_check(secrets_dir, api):
    home = Home(secrets_dir, api)
    home.round()
    light = home.light()
    assert (light.state, light.reason, light.fix) == (
        "green", "agentxdr: ok: AgentXDR 0.4.4 answers; mode shadow; 6 checks", None)
    # One request, no credential, nothing else.
    assert FakeAgentXDR.seen == [("GET", "/health", None)]
    panel = home.panel()
    assert 'data-state="live"' in panel and '<span class="dot" data-state="green"' in panel
    text = text_of(panel)
    for line in ("Healthy", "Version 0.4.4", "Status ok", "Mode shadow",
                 "Checked: 2026-12-11 14:40:00 UTC"):
        assert line in text, line
    assert checks_of(panel) == ["ledger ok 128 records", "judge off not configured",
                                "broker_feed off not configured", "router_feed ok cursor 42",
                                "containment off alert-only (no broker link)",
                                "alert_webhook off not configured"]
    # Alerts need a reader token: never asked, never shown.
    assert "alert" not in text.lower().replace("alert_webhook", "").replace("alert-only", "")
    for tag in ("<form", "<button", "<input", "<script", "<iframe", "<img", " style=", "<a "):
        assert tag not in panel.lower(), tag
    row = home.row()
    assert 'data-state="green"' in row and "AgentXDR" in row
    # Outside the stack: /healthz never names it.
    assert "agentxdr" not in home.client.get("/healthz").text


def test_degraded_is_amber_and_names_the_degraded_checks(secrets_dir, api):
    checks = copy.deepcopy(HEALTH["checks"])
    checks[1] = {"name": "judge", "status": "degraded",
                 "detail": "last call failed; tier 3 is skipped until it answers"}
    checks[5] = {"name": "alert_webhook", "status": "degraded", "detail": "last delivery failed"}
    FakeAgentXDR.answer = answer(status="degraded", checks=checks)
    home = Home(secrets_dir, api)
    home.round()
    light = home.light()
    assert light.state == "amber"
    assert light.reason == "agentxdr: degraded: judge, alert_webhook"
    assert light.fix == agentxdr.DEGRADED_FIX
    panel = home.panel()
    assert '<span class="dot" data-state="amber"' in panel and 'data-state="live"' in panel
    assert "Degraded" in text_of(panel) and "Status degraded" in text_of(panel)
    assert "judge degraded last call failed; tier 3 is skipped until it answers" in \
        checks_of(panel)
    assert '<li class="check" data-state="amber">' in panel


def test_the_panel_shows_one_document_while_the_round_that_kept_it_is_not_published(
        secrets_dir, api):
    home = Home(secrets_dir, api)
    home.round()
    assert home.light().state == "green"
    # AgentXDR turns degraded. The probe keeps the new document at once; the collector publishes
    # the round's entry only once every source has answered. A page in between still shows one
    # document: its heading, line and fix with its own status and checks.
    checks = copy.deepcopy(HEALTH["checks"])
    checks[1] = {"name": "judge", "status": "degraded", "detail": "last call failed"}
    FakeAgentXDR.answer = answer(status="degraded", checks=checks)
    asyncio.run(home.source.fn())
    assert home.light().state == "green"
    panel = home.panel()
    text = text_of(panel)
    assert '<span class="word" data-state="amber">Degraded</span>' in panel
    assert "Healthy" not in text and "answers; mode shadow" not in text
    assert "agentxdr: degraded: judge" in text and "Status degraded" in text
    assert f"Fix: {agentxdr.DEGRADED_FIX}" in text
    assert "judge degraded last call failed" in checks_of(panel)


@pytest.mark.parametrize("case, status, body, reason", [
    ("down", 503, {**HEALTH, "status": "down", "ok": False, "checks": [
        {"name": "ledger", "status": "down", "detail": "unreadable (OSError)"}]},
     "agentxdr: down: ledger"),
    ("503 of another shape", 503, b"Service Unavailable",
     "agentxdr: GET /health answered HTTP 503"),
    ("server error", 500, b"Traceback (most recent call last):\n  File \"/app/x.py\"",
     "agentxdr: GET /health answered HTTP 500"),
    ("not json", 200, b"<html>hello</html>",
     "agentxdr: GET /health did not answer the health/v1 document"),
    ("wrong shape", 200, {"status": "ok"},
     "agentxdr: GET /health did not answer the health/v1 document"),
    ("checks not a list", 200, {**HEALTH, "checks": "all fine"},
     "agentxdr: GET /health did not answer the health/v1 document"),
    ("unknown status", 200, {**HEALTH, "status": "great"},
     "agentxdr: GET /health did not answer the health/v1 document"),
    ("unknown check status", 200, {**HEALTH, "checks": [
        {"name": "ledger", "status": "fine", "detail": "x"}]},
     "agentxdr: GET /health did not answer the health/v1 document"),
    ("another contract", 200, {**HEALTH, "contract": "health/v2"},
     "agentxdr: GET /health answered the contract health/v2, not health/v1"),
    ("another service", 200, {**HEALTH, "name": "codehardener"},
     "agentxdr: GET /health did not answer the health/v1 document"),
    ("down with 200", 200, {**HEALTH, "status": "down", "ok": False},
     "agentxdr: down"),
    ("credential", 200, {**HEALTH, "checks": [
        {"name": "ledger", "status": "ok", "detail": f"key {SECRET}"}]},
     "agentxdr: the answer to GET /health held a credential; it was dropped"),
])
def test_down_and_bad_answers_are_red_with_a_short_reason(secrets_dir, api, capsys, case,
                                                          status, body, reason):
    home = Home(secrets_dir, api)
    home.round()
    assert home.light().state == "green"
    FakeAgentXDR.answer = (status, body)
    home.clock.t += 10
    home.round()
    light = home.light()
    assert (light.state, light.reason, light.fix) == ("red", reason, agentxdr.DOWN_FIX), case
    panel = home.panel()
    text = text_of(panel)
    assert 'data-state="down"' in panel and '<span class="dot" data-state="red"' in panel
    assert reason in text and "Down" in text, case
    assert "Last good: 2026-12-11 14:40:00 UTC" in text, case
    assert f"Fix: {agentxdr.DOWN_FIX}" in text, case
    # The last good document is not shown as live, and nothing of the answer is.
    for gone in ("Version 0.4.4", "128 records", "Traceback", "x.py", "hello", "Service "
                 "Unavailable"):
        assert gone not in text, (case, gone)
    logs = capsys.readouterr()
    for blob in (panel, home.row(), logs.out, logs.err, light.reason):
        assert SECRET not in blob and SECRET[:16] not in blob


def test_no_answer_and_a_slow_answer_are_red(secrets_dir, api, monkeypatch):
    closed = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeAgentXDR)
    dead = closed.server_address[1]
    closed.server_close()
    home = Home(secrets_dir, dead)
    home.round()
    assert (home.light().state, home.light().reason) == (
        "red", "agentxdr: not reachable: connection refused")
    monkeypatch.setattr(agentxdr, "CALL_S", 0.3)
    FakeAgentXDR.delay = 1.0
    slow = Home(secrets_dir, api)
    started = time.monotonic()
    slow.round()
    assert time.monotonic() - started < 1.0
    assert (slow.light().state, slow.light().reason) == (
        "red", "agentxdr: GET /health had no answer within 0.3 s")
    assert slow.cache.view is None and 'data-state="down"' in slow.panel()


def test_not_installed_asks_nothing_and_shows_the_one_command(secrets_dir, api):
    home = Home(secrets_dir, api, environ={"BP_TOOLS_NOT_INSTALLED": "agentxdr"})
    assert home.source.decides_presence
    home.round()
    light = home.light()
    assert (light.state, light.reason, light.fix) == (
        ABSENT, "agentxdr: not installed: BP_TOOLS_NOT_INSTALLED names agentxdr", None)
    assert FakeAgentXDR.seen == []
    panel = home.panel()
    text = text_of(panel)
    assert 'data-state="absent"' in panel and '<span class="dot" data-state="absent"' in panel
    assert add_line("agentxdr") in text
    assert "<code>bulletproof-install.sh --add agentxdr</code>" in panel
    for word in ('data-state="amber"', 'data-state="red"', "Fix:", "Last good"):
        assert word not in panel, word
    row = home.row()
    assert 'data-state="absent"' in row and "<code>bulletproof-install.sh --add agentxdr</code>" \
        in row
    assert "agentxdr" not in home.client.get("/healthz").text


def test_another_tool_left_out_changes_nothing(secrets_dir, api):
    home = Home(secrets_dir, api, environ={**JOINED,
                                           "BP_TOOLS_NOT_INSTALLED": "memory,codehardener"})
    home.round()
    assert home.light().state == "green" and FakeAgentXDR.seen


@pytest.mark.parametrize("environ", [{}, {"BP_TOOLS_NOT_INSTALLED": "memory,event-router"},
                                     {"BP_TOOLS_NOT_INSTALLED": "", "BP_TOOLS_JOINED": ""},
                                     {"BP_TOOLS_JOINED": "codehardener"}])
def test_without_the_installers_join_it_is_grey_whatever_the_list_says(secrets_dir, api,
                                                                         environ):
    # A stack managed by hand keeps its own list of tools left out (the README's example names
    # memory and event-router), from before AgentXDR had a light: AgentXDR stays "Not
    # installed", and is not asked, until the installer's tools.env says it joined it.
    home = Home(secrets_dir, api, environ=environ)
    home.round()
    light = home.light()
    assert (light.state, light.reason, light.fix) == (
        ABSENT, "agentxdr: not installed: BP_TOOLS_JOINED does not name agentxdr", None)
    assert FakeAgentXDR.seen == [] and 'data-state="absent"' in home.panel()
    assert agentxdr.joined({"BP_TOOLS_JOINED": " AgentXDR,codehardener "}) == {
        "agentxdr", "codehardener"}


def test_every_string_is_cleaned_cut_and_escaped(secrets_dir, api):
    FakeAgentXDR.answer = answer(version="0.4.4<script>", mode="<b>enforce</b>", checks=[
        {"name": "led\x1b[31mger", "status": "ok", "detail": "<img src=x>" + "y" * 400},
        {"name": "n" * 90, "status": "off", "detail": "line\nbreak"}])
    home = Home(secrets_dir, api)
    home.round()
    assert home.light().state == "green"
    panel = home.panel()
    assert "<script>" not in panel and "<img" not in panel and "<b>enforce" not in panel
    assert "&lt;b&gt;enforce&lt;/b&gt;" in panel
    rows = checks_of(panel)
    assert "\x1b" not in rows[0] and rows[0].startswith("led [31mger ok <img src=x>")
    name = rows[1].split(" off ")[0]
    assert len(name) == agentxdr.MAX_WORD and name.endswith("…")
    detail = rows[0].split(" ok ", 1)[1]
    assert len(detail) == agentxdr.MAX_DETAIL and detail.endswith("…")
    assert rows[1].endswith("off line break")
    # Only the fields kept: nothing else of the document reaches the cache.
    assert set(home.cache.view) == {"version", "status", "mode", "checks"}
    assert all(set(c) == {"name", "status", "word", "detail"} for c in home.cache.view["checks"])


def test_too_many_checks_are_cut(secrets_dir, api):
    FakeAgentXDR.answer = answer(checks=[{"name": f"c{i}", "status": "ok", "detail": "d"}
                                         for i in range(40)])
    home = Home(secrets_dir, api)
    home.round()
    assert len(checks_of(home.panel())) == agentxdr.MAX_CHECKS


def test_a_long_check_list_is_cleaned_only_as_far_as_it_is_kept(monkeypatch):
    """normalize runs in the event loop, out of reach of the probe's timeout: a document of
    hundreds of small checks costs it the cleaning (and redaction) of MAX_CHECKS of them, plus
    the version and the mode. Every check's shape is still checked."""
    cleaned = []
    real = agentxdr.clean_text
    monkeypatch.setattr(agentxdr, "clean_text",
                        lambda value, secrets: cleaned.append(value) or real(value, secrets))
    doc = {**copy.deepcopy(HEALTH),
           "checks": [{"name": f"c{i}", "status": "ok", "detail": "d"} for i in range(500)]}
    view = agentxdr.normalize(doc, [SECRET])
    assert [c["name"] for c in view["checks"]] == [f"c{i}" for i in range(agentxdr.MAX_CHECKS)]
    assert len(cleaned) == 2 * agentxdr.MAX_CHECKS + 2
    for bad in ({"name": 7, "status": "ok", "detail": "d"},
                {"name": "x", "status": "ok", "detail": None},
                {"name": "x", "status": "fine", "detail": "d"}, "x"):
        with pytest.raises(agentxdr.Shape):
            agentxdr.normalize({**doc, "checks": doc["checks"] + [bad]}, [SECRET])


def test_stale_and_checking_are_never_shown_as_live(secrets_dir, api):
    home = Home(secrets_dir, api)
    assert 'data-state="checking"' in home.panel() and "Checking" in text_of(home.panel())
    home.round()
    assert 'data-state="live"' in home.panel()
    home.clock.t += 31
    panel = home.panel()
    assert 'data-state="stale"' in panel and "Stale" in text_of(panel)
    assert "Version 0.4.4" not in text_of(panel)
    assert "Last good: 2026-12-11 14:40:00 UTC" in text_of(panel)


def test_no_proxy_setting_is_read(secrets_dir, api, monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy",
                 "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    home = Home(secrets_dir, api)
    home.round()
    assert home.light().state == "green" and FakeAgentXDR.seen == [("GET", "/health", None)]
