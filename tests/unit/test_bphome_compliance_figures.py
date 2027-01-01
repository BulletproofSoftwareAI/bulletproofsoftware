"""The Compliance figures on the Compliance page and the Overview, offline.

bpcd (bulletproof-compliance v0.4.2) answers GET /v1/summary for its read-only summary token
and GET /readyz for anyone. A local HTTP server stands in for it here, with answers in those
shapes. Pinned: the figures and where each comes from, "Not measured" for one that was not
sent, every trouble by its own word and never as a number, the redaction and escaping of a
project's name, and the Overview's row.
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
from test_bphome import Clock, cheap_hasher, open_gate, signed_in  # noqa: E402

from bphome import app as home_app  # noqa: E402
from bphome import compliance, probes  # noqa: E402
from bphome.collector import Collector, Result, Source  # noqa: E402
from bphome.project import ProjectCache  # noqa: E402
from bphome.secrets import SecretStore  # noqa: E402

TOKEN = "bpcr_EXAMPLE-summary-token-0123456789"


def controls(total, have, satisfied, risk=0, stale=0, failing=0, none=0) -> dict:
    return {"total": total, "with_current_evidence": have, "satisfied": satisfied,
            "risk_accepted": risk, "stale": stale, "failing": failing, "no_population": none}


SUMMARY = {
    "as_of": "2026-12-11T14:39:50Z", "controls_version": "2026.1", "stale": False,
    "projects": [
        {"id": "alpha", "name": "Alpha", "records": 1200, "open_gates": 0,
         "controls": controls(40, 36, 35, 1, 2, 1, 1)},
        {"id": "beta", "name": "Beta", "records": 34, "open_gates": 2,
         "controls": controls(40, 10, 10, 0, 5, 5, 20)}],
    "totals": {"projects": 2, "records": 1234, "open_gates": 2,
               "controls": controls(80, 46, 45, 1, 7, 6, 21)}}
READY = {"ok": True, "origin": "bpcd/example", "ledger": "readable", "timestamping": "off",
         "checkpoint": {"size": 1234, "signature": "valid"}}


class FakeBpcd(http.server.BaseHTTPRequestHandler):
    answers: dict = {}
    seen: list = []
    delay: dict = {}

    def log_message(self, *a):
        pass

    def do_GET(self):
        FakeBpcd.seen.append((self.path, self.headers.get("authorization")))
        time.sleep(FakeBpcd.delay.get(self.path, 0))
        status, body = FakeBpcd.answers.get(self.path, (404, {}))
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def bpcd():
    FakeBpcd.answers = {"/v1/summary": (200, copy.deepcopy(SUMMARY)),
                        "/readyz": (200, copy.deepcopy(READY))}
    FakeBpcd.seen, FakeBpcd.delay = [], {}
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeBpcd)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


class World:
    def __init__(self, tmp_path: Path, port: int, token: str | None = TOKEN):
        self.dir = tmp_path / "bphome"
        self.dir.mkdir()
        for name, value in (("session-key", "bphome-session-key-EXAMPLE-0123456789"),
                            (compliance.TOKEN_FILE, token)):
            if value is not None:
                (self.dir / name).write_text(value + "\n")
                (self.dir / name).chmod(0o640)
        self.clock, self.store = Clock(), SecretStore(self.dir)
        self.cache = compliance.ComplianceCache()
        self.light = Result("green", "compliance: ok")

        async def lit():
            return {"compliance": self.light}

        self.collector = Collector(
            [Source("compliance", ("compliance",), lit),
             compliance.compliance_source(self.store, self.cache, clock=self.clock,
                                          host="127.0.0.1", port=port)],
            self.store, clock=self.clock)
        gate = open_gate(Path(tempfile.mkdtemp(dir=tmp_path)))
        self.client = signed_in(home_app.create_app(
            self.collector, clock=self.clock, start_collector=False, project=ProjectCache(),
            figures=self.cache, gate=gate, hasher=cheap_hasher()), self.clock)

    def round(self) -> None:
        asyncio.run(self.collector.run_round())

    def page(self, path: str = "/compliance") -> str:
        r = self.client.get(path)
        assert r.status_code == 200
        return r.text

    def figures(self) -> str:
        """The figures' part of the page: from their first mark to the light's panel."""
        return self.page().split("own-figures", 1)[1].split('<details class="fold">', 1)[0]

    def row(self) -> str:
        return text_of(re.search(r'<a[^>]*href="/compliance"[^>]*>(?:(?!</a>).)*evidence.*?</li>',
                                 self.page("/"), re.S).group(0))


@pytest.fixture
def world(tmp_path, bpcd) -> World:
    w = World(tmp_path, bpcd)
    w.round()
    return w


def text_of(html: str) -> str:
    return htmllib.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)))


def test_the_figures_are_bpcd_s_own(world):
    html = world.figures()
    text = text_of(html)
    assert "Controls with current evidence 46 of 80 In 2 projects" in text
    assert "Gates waiting for a decision 2 Decide them in Compliance's own pages" in text
    assert "Evidence records 1,234" in text
    assert "The newest checkpoint covers 1,234 records and has a valid signature." in text
    assert "Timestamping is off." in text
    assert f"Checked: {home_app.when(world.clock.t)}" in text
    assert re.search(r'<rect class="fill" width="57\.5%"', html)
    # What waits comes first, then the share of each project.
    assert re.findall(r'<th scope="row">([^<]+)</th>', html) == ["Beta", "Alpha"]
    assert "Beta 10 of 40 2 34" in text and "Alpha 36 of 40 0 1,200" in text
    counts = re.findall(r'<li><span class="tag"[^>]*>([^<]+)</span>', html)
    assert counts == ["45", "1", "7", "6", "21"]


def test_the_token_goes_to_the_summary_only_and_never_to_the_page(world):
    assert sorted(FakeBpcd.seen, key=str) == sorted(
        [("/v1/summary", f"Bearer {TOKEN}"), ("/readyz", None)], key=str)
    assert TOKEN not in world.page() + world.page("/")


def test_the_portal_stays_framed_below_the_figures(world):
    page = world.page()
    assert page.index("own-figures") < page.index("<iframe")


def test_a_figure_that_was_not_sent_is_not_measured(tmp_path, bpcd):
    doc = copy.deepcopy(SUMMARY)
    del doc["totals"]["open_gates"], doc["totals"]["controls"]["with_current_evidence"]
    doc["totals"]["records"] = "many"
    doc["projects"][0]["records"] = True
    FakeBpcd.answers["/v1/summary"] = (200, doc)
    FakeBpcd.answers["/readyz"] = (500, b"no")
    w = World(tmp_path, bpcd)
    w.round()
    text = text_of(w.figures())
    assert "Controls with current evidence Not measured" in text
    assert "Gates waiting for a decision Not measured Evidence records Not measured" in text
    assert "Signed checkpoint: not measured." in text
    assert "Alpha 36 of 40 0 Not measured" in text


def test_a_status_this_page_does_not_know_is_counted(tmp_path, bpcd):
    doc = copy.deepcopy(SUMMARY)
    doc["totals"]["controls"]["total"] = 83
    FakeBpcd.answers["/v1/summary"] = (200, doc)
    w = World(tmp_path, bpcd)
    w.round()
    assert "3 Another status" in text_of(w.figures())


@pytest.mark.parametrize("answer, word", [
    ((401, {}), "Refused"), ((403, {}), "Refused"), ((500, {}), "Not readable"),
    ((200, b"<html>"), "Not readable"), ((200, {"projects": []}), "Not readable"),
    ((200, b"[" * 100_000), "Not readable"),
    ((200, b" " * (compliance.MAX_ANSWER + 1)), "Not readable"),
    ((200, {**SUMMARY, "controls_version": TOKEN}), "Not readable")])
def test_trouble_is_named_and_no_figure_stands(tmp_path, bpcd, answer, word):
    FakeBpcd.answers["/v1/summary"] = answer
    w = World(tmp_path, bpcd)
    w.round()
    text = text_of(w.figures())
    assert word in text and "Last good: never" in text and "Fix: " in text
    assert "46 of 80" not in text and "Evidence records" not in text and TOKEN not in text
    # The Overview falls back to the light.
    assert "Healthy" in w.row()


def test_no_answer_and_no_token(tmp_path, bpcd, monkeypatch):
    monkeypatch.setattr(compliance, "CALL_S", 0.2)
    FakeBpcd.delay = {"/v1/summary": 0.6}
    w = World(tmp_path, bpcd)
    w.round()
    assert "Not reachable GET /v1/summary had no answer within 0.2 s." in text_of(w.figures())
    (w.dir / compliance.TOKEN_FILE).unlink()
    FakeBpcd.seen = []
    w.round()
    assert "Not connected" in text_of(w.figures()) and FakeBpcd.seen == []


def test_a_slow_readyz_costs_no_figure(tmp_path, bpcd, monkeypatch):
    monkeypatch.setattr(compliance, "CALL_S", 0.4)
    FakeBpcd.delay = {"/v1/summary": 0.25, "/readyz": 0.8}
    w = World(tmp_path, bpcd)
    w.round()
    text = text_of(w.figures())
    assert "46 of 80" in text and "Signed checkpoint: not measured." in text


def test_counting_keeps_fresh_figures_and_says_so_without_them(tmp_path, bpcd):
    FakeBpcd.answers["/v1/summary"] = (503, {})
    w = World(tmp_path, bpcd)
    w.round()
    text = text_of(w.figures())
    assert "Counting" in text and "0 of" not in text
    FakeBpcd.answers["/v1/summary"] = (200, SUMMARY)
    w.round()
    FakeBpcd.answers["/v1/summary"] = (503, {})
    w.clock.t += 10
    w.round()
    assert "46 of 80" in text_of(w.figures())


def test_counting_without_an_end_is_named_and_a_new_count_waits_again(tmp_path, bpcd):
    FakeBpcd.answers["/v1/summary"] = (503, {})
    w = World(tmp_path, bpcd)
    for _ in range(14):  # up to 130 s: bpcd may still be at it
        w.round()
        assert "They appear here in a moment" in text_of(w.figures())
        w.clock.t += 10
    w.round()
    text = text_of(w.figures())
    assert "No figures" in text and "not coming by themselves" in text and "moment" not in text
    assert "Run docker compose logs compliance" in text
    w.clock.t += 60  # Compliance was away, and counts from the start
    w.round()
    assert "They appear here in a moment" in text_of(w.figures())
    FakeBpcd.answers["/v1/summary"] = (200, SUMMARY)
    w.round()
    assert "46 of 80" in text_of(w.figures()) and w.cache.counting_since is None


def test_old_figures_are_stale_never_live(world):
    world.clock.t += 31
    text = text_of(world.figures())
    assert "Stale" in text and "46 of 80" not in text


def test_before_the_first_answer_it_is_checking(tmp_path, bpcd):
    assert "Checking" in text_of(World(tmp_path, bpcd).figures())


def test_no_project_is_said_and_is_not_zero_of_zero(tmp_path, bpcd):
    FakeBpcd.answers["/v1/summary"] = (200, {**SUMMARY, "projects": [],
                                             "totals": {"projects": 0, "records": 0,
                                                        "open_gates": 0,
                                                        "controls": controls(0, 0, 0)}})
    w = World(tmp_path, bpcd)
    w.round()
    text = text_of(w.figures())
    assert "No project yet" in text and "0 of 0" not in text


@pytest.mark.parametrize("doc, status, said, wrong", [
    ({**READY, "checkpoint": {"size": 9, "signature": "invalid"}, "ok": False}, 503,
     "covers 9 records and has a signature that does not hold", True),
    ({"ok": False, "ledger": "unreadable"}, 503, "cannot read its evidence ledger", True),
    ({**READY, "checkpoint": None, "timestamping": "on"}, 200,
     "No signed checkpoint yet. Timestamping is on.", False)])
def test_the_ledger_s_state(tmp_path, bpcd, doc, status, said, wrong):
    FakeBpcd.answers["/readyz"] = (status, doc)
    w = World(tmp_path, bpcd)
    w.round()
    assert said in text_of(w.figures())
    assert ("Ledger problem" in w.row()) is wrong


def test_a_project_s_name_is_cleaned_cut_and_escaped_and_the_list_is_bounded(tmp_path, bpcd):
    doc = copy.deepcopy(SUMMARY)
    doc["projects"] = [{**copy.deepcopy(SUMMARY["projects"][0]), "name": f"P{n:02}"}
                       for n in range(14)]
    doc["projects"][0].update(name="<script>alert(1)</script>\u202e" + "x" * 200, open_gates=1)
    FakeBpcd.answers["/v1/summary"] = (200, doc)
    w = World(tmp_path, bpcd)
    w.round()
    html = w.figures()
    names = re.findall(r'<th scope="row">([^<]+)</th>', html)
    assert len(names) == compliance.MAX_PROJECTS
    assert names[0].startswith("&lt;script&gt;") and len(htmllib.unescape(names[0])) == 60
    assert "\u202e" not in html and "<script" not in html
    assert "The other 2 are in Compliance's own pages" in text_of(html)


def test_the_overview_shows_what_waits_or_the_share(world):
    assert "2 gates waiting on you" in world.row()
    doc = copy.deepcopy(SUMMARY)
    doc["totals"]["open_gates"] = 0
    FakeBpcd.answers["/v1/summary"] = (200, doc)
    world.round()
    assert "46 of 80 controls with evidence" in world.row()
    world.light = Result("red", "compliance: down")
    world.round()
    assert "46 of 80" not in world.row()


def test_the_sources_and_the_absent_tool(tmp_path):
    store, cache = SecretStore(tmp_path), compliance.ComplianceCache()

    def keys(environ):
        return [s.key for s in probes.default_sources(store, ProjectCache(), figures=cache,
                                                       environ=environ)]

    assert compliance.KEY in keys({})
    assert compliance.KEY not in keys({"BP_TOOLS_NOT_INSTALLED": "compliance"})
    assert compliance.KEY not in [
        s.key for s in probes.default_sources(store, ProjectCache(), environ={})]


def test_figures_page_has_no_script_style_or_form(world):
    html = world.figures()
    for tag in ("<script", "style=", "<form", "<button", "<img"):
        assert tag not in html
