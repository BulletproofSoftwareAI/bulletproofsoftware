"""AgentXDR's alerts on its page, one alert's own view and the Overview's row, offline.

AgentXDR (bulletproof-agentxdr v0.5.2) answers GET /v1/alerts and GET /v1/catalog for a token
with a reading role; the stand-in of test_bphome_agentxdr.py answers here in those shapes.
The rule this file pins above all: "no alerts" is said only when AgentXDR answered so.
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_bphome import cheap_hasher, open_gate, signed_in  # noqa: E402
from test_bphome_agentxdr import HEALTH, JOINED, Clock, secrets_dir  # noqa: E402,F401

from bphome import agentxdr, agentxdr_alerts as xa, probes  # noqa: E402
from bphome import app as home_app  # noqa: E402
from bphome.collector import Collector  # noqa: E402
from bphome.project import ProjectCache  # noqa: E402
from bphome.secrets import SecretStore  # noqa: E402

TOKEN = "agentxdr-EXAMPLE-auditor-0123456789"
NEW = xa.ALERTS + "&status=new"


def alert(n: int, severity: str = "medium", status: str = "new", signal: str = "secret_egress",
          **more) -> dict:
    """Shaped as v0.5.2's alert: the record of a detection with its triage."""
    return {"seq": n, "record_id": f"0198aa00-0000-7000-8000-{n:012d}",
            "ts": f"2026-12-11T13:{n % 60:02d}:00.000Z", "trace_id": f"run-{n}",
            "agent_id": "builder", "mode": "enforce", "signals": [signal], "severity": severity,
            "detections": [{"signal": signal, "severity": severity, "tier": 1, "tiers": [1],
                            "maps_to": "OWASP LLM02", "note": f"note number {n}",
                            "catalog_version": "7"}],
            "alert_id": f"al-{n}", "triage": {"status": status}, **more}


CATALOG = {"version": "7", "detections": [
    {"id": "secret_egress", "behavior": "Secret leaves the machine", "tier": 1,
     "severity": "high", "maps_to": "OWASP LLM02", "params": {},
     "description": "A step sent text shaped like a credential.",
     "response_hint": "Rotate the credential, then read the session."}]}


class FakeAPI(http.server.BaseHTTPRequestHandler):
    alerts: list = []
    answer: tuple | None = None   # instead of the list of alerts
    catalog: tuple = (200, CATALOG)
    seen: list = []
    delay: float = 0.0

    def log_message(self, *a):
        pass

    def do_GET(self):
        FakeAPI.seen.append(self.path)
        if self.path == "/health":
            status, body = 200, HEALTH
        elif self.headers.get("authorization") != f"Bearer {TOKEN}":
            status, body = 401, {"detail": "a token is required"}
        elif self.path == xa.CATALOG:
            status, body = FakeAPI.catalog
        else:
            time.sleep(FakeAPI.delay)
            items = [a for a in FakeAPI.alerts if not isinstance(a, dict)
                     or self.path != NEW or a["triage"]["status"] == "new"]
            status, body = FakeAPI.answer or (200, {"alerts": items[-xa.LIMIT:]})
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def api():
    FakeAPI.alerts = [alert(1, "low", "acknowledged"), alert(2, "high"), alert(3)]
    FakeAPI.answer, FakeAPI.catalog, FakeAPI.seen, FakeAPI.delay = None, (200, CATALOG), [], 0.0
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeAPI)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


class World:
    def __init__(self, secrets_dir: Path, port: int, token: str | None = TOKEN,
                 environ: dict = JOINED):
        self.dir = secrets_dir
        if token is not None:
            (secrets_dir / xa.TOKEN_FILE).write_text(token + "\n")
            (secrets_dir / xa.TOKEN_FILE).chmod(0o640)
        self.clock, self.store = Clock(), SecretStore(secrets_dir)
        self.ax, self.cache = agentxdr.AgentXDRCache(), xa.AlertsCache()
        at = {"clock": self.clock, "host": "127.0.0.1", "port": port}
        sources = [agentxdr.agentxdr_source(self.store, self.ax, environ=environ, **at)]
        if xa.installed(environ):
            sources.append(xa.alerts_source(self.store, self.cache, **at))
        self.collector = Collector(sources, self.store, clock=self.clock)
        gate = open_gate(Path(tempfile.mkdtemp(dir=secrets_dir.parent)))
        self.client = signed_in(home_app.create_app(
            self.collector, clock=self.clock, start_collector=False, project=ProjectCache(),
            agentxdr=self.ax, alerts=self.cache, gate=gate, hasher=cheap_hasher()), self.clock)

    def round(self) -> "World":
        asyncio.run(self.collector.run_round())
        return self

    def page(self, path: str = "/agentxdr", status: int = 200) -> str:
        r = self.client.get(path)
        assert r.status_code == status
        return r.text

    def panel(self) -> str:
        return re.search(r'<section class="panel" data-panel="xdr-alerts".*?</section>',
                         self.page(), re.S).group(0)

    def row(self) -> str:
        return text_of(re.search(r'<a[^>]*href="/agentxdr"[^>]*>(?:(?!</a>).)*</a>\s*</li>',
                                 self.page("/").split("<main", 1)[1], re.S).group(0))


def text_of(html: str) -> str:
    return htmllib.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)))


NO_COUNT = ("No alerts", "No alert waits", "Not reviewed", "raised none")


def says_no_count(w: World) -> None:
    text = text_of(w.page())
    assert not [s for s in NO_COUNT if s in text], text
    assert "to review" not in w.row()


def test_the_list_newest_first_with_what_happened(secrets_dir, api):
    w = World(secrets_dir, api).round()
    page, panel = w.page(), w.panel()
    assert re.findall(r'href="/agentxdr\?alert=([^"]+)"', panel) == ["al-3", "al-2", "al-1"]
    first = text_of(re.search(r"<li>.*?</li>", panel, re.S).group(0))
    assert first.split() == ("Severity: Medium Secret leaves the machine note number 3 Agent "
                             f"builder {home_app.when(1796994180.0)} Not reviewed").split()
    total = text_of(page.split('data-panel="xdr-total"', 1)[1].split("</section>", 1)[0])
    assert "Not reviewed 2 Review them" in total and "Of these, high severity 1" in total
    assert "Reviewed lately (1)" in panel and "Acknowledged" in panel
    # AgentXDR's own checks stay, below.
    assert page.index('data-panel="xdr-alerts"') < page.index('data-panel="agentxdr"')
    assert "2 alerts to review" in w.row()


def test_one_alert_s_own_view(secrets_dir, api):
    FakeAPI.alerts[1]["triage"] = {"status": "escalated", "actor": "owner", "note": "line one\ntwo",
                                   "ts": "2026-12-11T14:00:00.000Z"}
    FakeAPI.alerts[1]["detections"][0].update(tier=3, tiers=[1, 3], confidence=88)
    w = World(secrets_dir, api).round()
    html = w.page("/agentxdr?alert=al-2")
    text = text_of(html)
    for said in ("Secret leaves the machine", "Severity: High", "What happened note number 2",
                 "A step sent text shaped like a credential.",
                 "AgentXDR suggests Rotate the credential, then read the session.",
                 "A fixed rule on one step, a local model's judgement, 88% sure",
                 "Relates to OWASP LLM02", "Escalated by owner", "line one two", "Agent builder",
                 "Mode at the time Enforce: it may stop a step", "Session run-2", xa.CONSOLE):
        assert said in text, said
    assert '<a href="/agentxdr">All alerts</a>' in html
    for tag in ("<form", "<iframe", "<img", "style="):
        assert tag not in html.split("<main", 1)[1]
    assert "Nobody has reviewed this alert." in text_of(w.page("/agentxdr?alert=al-3"))


def test_an_unknown_alert_and_one_that_cannot_be_shown(secrets_dir, api):
    w = World(secrets_dir, api).round()
    for ident in ("al-99", "", "%3Cscript%3E"):
        page = w.page(f"/agentxdr?alert={ident}", 404)
        assert "No such alert" in page and "<script>" not in page.split("<main", 1)[1]
    w.clock.t += xa.STALE_AFTER_S + 1
    page = text_of(w.page("/agentxdr?alert=al-2", 503))
    assert "This alert cannot be shown now" in page and "No such alert" not in page


def test_no_token_is_not_connected_never_no_alerts(secrets_dir, api):
    w = World(secrets_dir, api, token=None).round()
    text = text_of(w.panel())
    assert "Not connected" in text and "it cannot say whether there are any" in text
    for _, command in xa.CONNECT:
        assert command in text
    says_no_count(w)
    assert FakeAPI.seen == ["/health"]


def test_the_steps_to_connect_are_the_guide_s():
    guide = (Path(__file__).resolve().parents[2] / "docs/dashboard.md").read_text()
    for _, command in xa.CONNECT:
        assert f"`{command}`" in guide
    assert f"--put bphome {xa.TOKEN_FILE}" in xa.CONNECT[1][1]


def test_not_installed_shows_its_own_panel_only(secrets_dir, api):
    w = World(secrets_dir, api, environ={"BP_TOOLS_NOT_INSTALLED": "agentxdr"}).round()
    page = w.page()
    assert "xdr-alerts" not in page and "Not installed" in page
    assert "Not installed" in w.page("/agentxdr?alert=al-2")
    assert FakeAPI.seen == []
    says_no_count(w)


@pytest.mark.parametrize("answer, word", [
    ((401, {}), "Refused"), ((403, {}), "Refused"), ((500, {}), "Not readable"),
    ((200, b"<html>"), "Not readable"), ((200, {}), "Not readable"),
    ((200, b"[" * 100_000), "Not readable"),
    ((200, b" " * (xa.MAX_ANSWER + 1)), "Not readable"),
    ((200, {"alerts": [], "more": TOKEN}), "Not readable")])
def test_trouble_is_named_never_counted(secrets_dir, api, answer, word):
    FakeAPI.answer = answer
    w = World(secrets_dir, api).round()
    text = text_of(w.panel())
    assert word in text and "Fix: " in text and "Last good: never" in text
    assert TOKEN not in text
    says_no_count(w)


def test_no_answer_and_stale(secrets_dir, api, monkeypatch):
    w = World(secrets_dir, api)
    assert "Checking" in text_of(w.panel())
    says_no_count(w)
    w.round()
    w.clock.t += xa.STALE_AFTER_S + 1
    assert "Stale" in text_of(w.panel())
    says_no_count(w)
    monkeypatch.setattr(xa, "CALL_S", 0.2)
    FakeAPI.delay = 0.5
    w.round()
    assert "Not reachable" in text_of(w.panel())
    says_no_count(w)


def test_none_is_said_when_agentxdr_said_so(secrets_dir, api):
    FakeAPI.alerts = []
    w = World(secrets_dir, api).round()
    assert "No alerts. AgentXDR answered and has raised none." in text_of(w.panel())
    FakeAPI.alerts = [alert(1, status="false_positive")]
    w.clock.t += xa.ASK_EVERY_S
    w.round()
    text = text_of(w.page())
    assert "No alert waits for a review." in text and "Not reviewed 0" in text
    assert "False alarm" in text and "raised none" not in text


def test_a_full_list_is_that_many_or_more(secrets_dir, api):
    FakeAPI.alerts = [alert(n) for n in range(1, 131)]
    w = World(secrets_dir, api).round()
    text = text_of(w.page())
    assert "Not reviewed 100 or more" in text and "high severity 0 or more" in text
    assert "this page reads the newest 100 of them" in text and "Show 80 more" in text
    assert "100 or more alerts to review" in w.row()


def test_exactly_a_full_list_claims_no_more_than_that(secrets_dir, api):
    FakeAPI.alerts = [alert(n) for n in range(1, xa.LIMIT + 1)]
    text = text_of(World(secrets_dir, api).round().page())
    assert "100 or more alerts are not reviewed" in text and "More than" not in text


def test_a_full_list_of_reviewed_ones_names_its_limit(secrets_dir, api):
    FakeAPI.alerts = [alert(n, status="acknowledged") for n in range(1, 251)] \
        + [alert(n) for n in range(251, 254)]
    text = text_of(World(secrets_dir, api).round().page())
    assert "Not reviewed 3 Review" in text
    assert "Reviewed lately (97 among the newest 100 alerts; there may be older ones)" in text


def test_the_alerts_are_read_once_a_minute_and_the_health_every_round(secrets_dir, api):
    w = World(secrets_dir, api).round()
    first = home_app.when(w.clock.t)
    for _ in range(5):
        w.clock.t += 10
        w.round()
    assert [FakeAPI.seen.count(p) for p in (NEW, xa.ALERTS, "/health")] == [1, 1, 6]
    assert f"Checked: {first}" in text_of(w.page())
    FakeAPI.answer = (500, {})
    for _ in range(6):  # one that fails is not repeated sooner, and stays named
        w.clock.t += 10
        w.round()
        assert "Not readable" in text_of(w.panel())
    assert FakeAPI.seen.count(NEW) == 2


def test_a_token_stored_now_is_used_in_the_next_round(secrets_dir, api):
    w = World(secrets_dir, api).round()
    (secrets_dir / xa.TOKEN_FILE).unlink()
    w.clock.t += 10
    assert "Not connected" in text_of(w.round().panel())
    (secrets_dir / xa.TOKEN_FILE).write_text(TOKEN + "\n")
    (secrets_dir / xa.TOKEN_FILE).chmod(0o640)
    w.clock.t += 10
    assert "note number 3" in text_of(w.round().panel())


def test_the_steps_work_again_after_a_lost_token(secrets_dir, api):
    """AgentXDR refuses a name it has (auth.add_token), and has no command to revoke one."""
    assert re.search(r"--name dashboard-\$\(date \+%Y%m%d-%H%M%S\) ", xa.CONNECT[0][1])
    assert "under a new name" in xa.REFUSED_FIX
    page = text_of(World(secrets_dir, api, token=None).round().panel())
    assert "do the three steps again" in page and "The old token stays valid" in page
    guide = (Path(__file__).resolve().parents[2] / "docs/dashboard.md").read_text()
    assert "no command to revoke one" in guide and "/data/tokens.yaml" in guide


def test_one_alert_that_cannot_be_read_hides_no_other_and_no_zero(secrets_dir, api):
    FakeAPI.alerts.append({**alert(4), "alert_id": "../../etc"})
    w = World(secrets_dir, api).round()
    text = text_of(w.panel())
    assert "1 alert from AgentXDR could not be read" in text and "note number 3" in text
    FakeAPI.alerts = [{**alert(4), "alert_id": None}]
    w.clock.t += xa.ASK_EVERY_S
    w.round()
    text = text_of(w.page())
    assert "raised none" not in text and "Every alert read here" not in text
    assert "1 alert from AgentXDR could not be read" in text


def test_foreign_text_is_cleaned_cut_and_escaped(secrets_dir, api):
    evil = "<script>alert(1)</script>\u202e" + "y" * 400
    bad = alert(5, agent_id=evil, severity="apocalyptic", signal="new_kind_of_thing", ts="soon",
                trace_id=7, mode=None)
    bad["detections"][0].update(note=evil, maps_to=evil, tiers=["x", 9], confidence=True)
    bad["triage"] = {"status": "new", "note": evil * 9, "actor": evil}
    FakeAPI.alerts = [bad]
    w = World(secrets_dir, api).round()
    for path in ("/agentxdr", "/agentxdr?alert=al-5"):
        html = w.page(path).split("<main", 1)[1]
        assert "<script>alert" not in html and "\u202e" not in html and "y" * 1001 not in html
        assert "New kind of thing" in html and "Not rated" in html
    assert "Time not given" in text_of(w.page())
    assert "The note is longer" in w.page("/agentxdr?alert=al-5")


def test_a_notice_about_agentxdr_itself_names_no_agent(secrets_dir, api):
    FakeAPI.alerts = [alert(1, agent_id="unknown", signal="unreadable_feed_row")]
    w = World(secrets_dir, api).round()
    text = text_of(w.panel())
    assert "No agent named" in text and "Unreadable feed row" in text and "Agent unknown" not in text


def test_the_catalog_is_asked_seldom_and_may_be_missing(secrets_dir, api):
    FakeAPI.catalog = (500, {})
    w = World(secrets_dir, api).round()
    assert "Secret egress" in w.panel()
    FakeAPI.catalog = (200, CATALOG)
    for _ in range(3):
        w.clock.t += xa.ASK_EVERY_S
        w.round()
    assert "Secret leaves the machine" in w.panel()
    assert FakeAPI.seen.count(xa.CATALOG) == 2
    w.clock.t += xa.CATALOG_S
    w.round()
    assert FakeAPI.seen.count(xa.CATALOG) == 3


def test_an_alert_reviewed_between_the_two_answers_counts_by_its_newest_word():
    cache, doc = xa.AlertsCache(), copy.deepcopy(alert(1))
    old, _, _ = xa.alerts_of(json.dumps({"alerts": [doc]}).encode(), [])
    doc["triage"] = {"status": "acknowledged"}
    new, _, _ = xa.alerts_of(json.dumps({"alerts": [doc]}).encode(), [])
    cache.alerts = list({a["id"]: a for a in (*old, *new)}.values())
    cache.fetched_at = 0.0
    assert xa.alerts_view(cache, 1.0, home_app.when)["count"] == 0


def test_the_token_reaches_no_page(secrets_dir, api):
    w = World(secrets_dir, api).round()
    assert TOKEN not in w.page() + w.page("/") + w.page("/agentxdr?alert=al-2")


def test_the_source_runs_only_while_agentxdr_is_joined(tmp_path):
    store, cache = SecretStore(tmp_path), xa.AlertsCache()

    def keys(environ):
        return [s.key for s in probes.default_sources(store, ProjectCache(), alerts=cache,
                                                       environ=environ)]

    assert xa.KEY in keys(JOINED)
    assert xa.KEY not in keys({})
    assert xa.KEY not in keys({**JOINED, "BP_TOOLS_NOT_INSTALLED": "agentxdr"})
