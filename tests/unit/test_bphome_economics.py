"""The Economics view and the overview's Economics panel (home/bphome/economics.py).

Every figure comes from a record: metrics-engine's cost events and the current run's own
state file. A dollar figure is named an API-equivalent value and never a bill, a figure that
nobody measured says so, and without any event the page says "Connected", nothing recorded yet,
or why agent-economics cannot record, with no zero that looks measured. The events here are made up.
"""

from __future__ import annotations

import asyncio
import html as htmllib
import json
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "home"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bphome import app as home_app  # noqa: E402
from bphome import probes, tools  # noqa: E402
from bphome.collector import Collector, Entry, Result, Source  # noqa: E402
from bphome.lights import ABSENT, LIGHTS  # noqa: E402
from bphome.project import BAND_ENTRY, ProjectCache, normalize  # noqa: E402
from bphome.secrets import SecretStore  # noqa: E402
from test_bphome import (EMPTY_RUN, Clock, Fake, FakeServer, cheap_hasher, free_port,  # noqa: E402
                         http, open_gate, signed_in)

try:
    from bphome import economics  # noqa: E402
except ImportError:  # before this view was built: every test below fails on its own
    economics = None

TOKEN = "M" * 20 + "-metrics-api-EXAMPLE"
NOW = 1_800_000_000.0  # 2027-01-15T08:00:00Z


def event(at="2027-01-15T07:00:00+00:00", agent="backend-builder", put=1000, out=500, cents=12.5,
          **more) -> dict:
    """Shaped like one event of metrics-engine 1.3.1's GET /api/cost-events."""
    return {"event_id": "e-1", "correlation_id": None, "agent_id": agent, "session_id": "s-1",
            "timestamp": at, "cost_cents": cents, "input_tokens": put, "output_tokens": out,
            **more}


EVENTS = [event(), event("2027-01-15T06:00:00Z", "critic", 400_000, 20_000, 160.0),
          event("2027-01-14T23:59:59Z", "backend-builder", 2_600_000, 80_000, 900.0)]


@pytest.fixture
def store(tmp_path) -> SecretStore:
    d = tmp_path / "bphome"
    d.mkdir()
    (d / "metrics-engine-api-token").write_text(TOKEN)
    (d / "metrics-engine-api-token").chmod(0o640)
    return SecretStore(d)


class Home:
    """The app with green lights, a fake cost source and a fake band."""

    def __init__(self, store, tmp_path, absent=()):
        self.recorder = Result("green", "agent-economics: ok: fake")
        self.clock = Clock(NOW)
        self.costs = economics.CostCache()
        self.answer = {"events": EVENTS}
        self.run = dict(EMPTY_RUN)
        project = ProjectCache()

        async def costs():
            self.costs.events = economics.normalize(self.answer, store.values())
            self.costs.fetched_at = self.clock()
            return {economics.KEY: Result("green", f"{economics.KEY}: ok: fake")}

        async def band():
            project.summary = normalize(self.run, store.values())
            project.fetched_at = self.clock()
            return {BAND_ENTRY: Result("green", f"{BAND_ENTRY}: ok: fake")}

        names = tuple(s.name for s in LIGHTS)
        lights = {n: Result("absent" if n in absent else "green", f"{n}: ok: fake")
                  for n in names}
        lights["agent-economics"] = self.recorder
        self.lights = lights
        self.costing = Fake((economics.KEY,), costs)
        self.collector = Collector(
            [Source("lights", names, Fake(names, lights), decides_presence=True),
             Source(economics.KEY, (economics.KEY,), self.costing),
             Source(BAND_ENTRY, (BAND_ENTRY,), Fake((BAND_ENTRY,), band))],
            store, clock=self.clock)
        app = home_app.create_app(self.collector, clock=self.clock, start_collector=False,
                                  project=project, costs=self.costs, gate=open_gate(tmp_path),
                                  hasher=cheap_hasher())
        self.client = signed_in(app, self.clock)

    def round(self) -> None:
        asyncio.run(self.collector.run_round())

    def main(self) -> str:
        page = self.client.get("/economics")
        assert page.status_code == 200
        return page.text[page.text.index('<main id="main"'):page.text.index("</main>")]

    def panel(self) -> str:
        return section(self.main(), "econ-total")


@pytest.fixture
def home(store, tmp_path) -> Home:
    return Home(store, tmp_path)


def section(page: str, name: str) -> str:
    m = re.search(rf'<section class="[^"]*" data-panel="{name}".*?</section>', page, re.S)
    assert m, name
    return m.group(0)


def words(html: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", html)))


# --- live figures ------------------------------------------------------------------------


def test_the_figures_are_the_sums_of_the_recorded_events(home):
    home.round()
    main = home.main()
    total = words(section(main, "econ-total"))
    assert "Estimated value $10.72" in total and "Input tokens 3 M" in total
    assert "Output tokens 100.5 K" in total and "from 3 events" in total
    assert "3 recorded events, 2027-01-14 to 2027-01-15." in total
    days = words(section(main, "econ-days"))
    assert "2027-01-15 421.5 K $1.73" in days and "2027-01-14 2.7 M $9.00" in days
    agents = words(section(main, "econ-agents"))
    assert "backend-builder 2.7 M $9.12" in agents and "critic 420 K $1.60" in agents
    assert "sample" not in main.lower() and "Preview" not in main


def test_a_dollar_figure_is_an_equivalent_and_never_a_bill(home):
    home.round()
    for text in (words(home.main()), words(home.panel())):
        assert "not a bill" in text
        for word in ("spent", "you paid", "budget", "invoice"):
            assert word not in text.lower(), word
    text = words(home.main())
    assert "API-equivalent value" in text and "On a subscription you do not pay per token" in text
    assert "An estimate, not a bill." in text
    assert "includes cache reads, which the token figures leave out" in text
    assert "times the price list of the tool that sent it" in text


def test_bars_are_drawn_against_the_largest_row_without_a_style(home):
    home.round()
    main = home.main()
    assert re.findall(r'class="fill" width="([0-9.]+)%"', section(main, "econ-days")) == \
        ["15.7", "100.0"]
    assert " style=" not in main and "<script" not in main


def test_the_newest_200_are_said_not_to_be_everything(home):
    home.answer = {"events": [event()] * 200}
    home.round()
    assert "The newest 200 events, on 2027-01-15. Older ones are not counted here." \
        in words(home.main())


def test_by_day_says_that_it_shows_the_newest_14_days(home):
    home.answer = {"events": [event(at=f"2027-01-{day:02d}T07:00:00+00:00")
                              for day in range(1, 16)]}
    home.round()
    days = words(section(home.main(), "econ-days"))
    assert "2027-01-15" in days and "2027-01-02" in days and "2027-01-01" not in days
    assert economics.MAX_DAYS == 14 and "The newest 14 days with events" in days


def test_more_agents_than_fit_are_folded_and_still_counted(home):
    home.answer = {"events": [event(agent=f"agent-{i}", put=100 + i, out=0, cents=1)
                              for i in range(12)]}
    home.round()
    rows = economics.by_agent(home.costs.events["events"])
    assert len(rows) == economics.MAX_AGENTS and rows[-1]["name"] == "5 other agents"
    assert sum(r["events"] for r in rows) == 12


# --- nothing measured --------------------------------------------------------------------


def test_without_events_the_page_is_connected_and_shows_no_figure(home):
    home.answer = {"events": []}
    home.round()
    main = home.main()
    total = section(main, "econ-total")
    assert '<span class="word" data-state="none">Connected</span>' in total
    assert "Nothing recorded yet." in total and economics.COUNT_COMMAND in total
    for part in (total, home.panel()):
        assert "$" not in part and "<b>0" not in part and "Not connected" not in part
        # What makes a record appear, and that older use is not added.
        assert "While Claude Code works in the dashboard's terminal" in htmllib.unescape(part)
        assert "from before this version was installed is not added" in words(part)
    assert 'data-panel="econ-days"' not in main


def broken(home) -> None:
    home.lights["agent-economics"] = Result(
        "red", "agent-economics: not reachable: connection refused <b>")
    home.round()


def test_without_events_a_recorder_that_is_down_is_not_connected_with_its_fix(home):
    home.answer = {"events": []}
    broken(home)
    for part in (section(home.main(), "econ-total"), home.panel()):
        assert '<span class="word" data-state="none">Not connected</span>' in part
        assert "Nothing recorded yet" not in part and "$" not in part and "<b>" not in part
        text = words(part)
        assert "not being recorded now: agent-economics: not reachable" in text
        assert "Fix: Run docker compose logs economics-setup and docker compose logs " \
               "agent-economics" in text


def test_recorded_figures_stay_and_say_that_new_use_is_not_recorded(home):
    broken(home)
    for part in (section(home.main(), "econ-total"), home.panel()):
        text = words(part)
        assert "$10.72" in text and "New token use is not being recorded now" in text
        assert "Fix: Run docker compose logs economics-setup" in text
        assert "refused <b>" not in part
    home.lights["agent-economics"] = Result("green", "agent-economics: ok: fake")
    home.round()
    assert "not being recorded" not in home.main() + home.panel()


def test_connected_is_said_only_when_the_recorder_was_asked_and_answered():
    cache = economics.CostCache({"events": [], "skipped": 0, "full": False}, NOW)
    source = Entry("green", "ok", None, NOW, None)
    fine = Entry("green", "ok", None, NOW, None)
    def view(service, reporter=fine, router=fine, engine=fine):
        return economics.cost_view(source, cache, NOW, str, service=service, reporter=reporter,
                                   router=router, engine=engine)
    assert view(fine, None)["word"] == "Checking"
    assert view(fine, router=None)["word"] == "Checking"
    assert view(fine, engine=None)["word"] == "Checking"
    assert view(None)["word"] == "Checking"
    assert view(Entry("green", "ok", None, NOW, None))["word"] == "Connected"
    old = view(Entry("green", "ok", None, NOW - economics.STALE_AFTER_S - 1, None))
    assert old["word"] == "Not connected" and "no answer for 31 s" in old["line"]
    assert old["broken"] and not view(fine).get("broken")  # the overview's light reads it


@pytest.mark.parametrize("age", [0, economics.STALE_AFTER_S + 1 if economics else 31])
@pytest.mark.parametrize("count, led, word", [(0, "off", "Connected"), (1, "ok", "Live")])
def test_event_router_not_installed_is_no_fault(tmp_path, count, led, word, age):
    """Left out at the install, its container still runs and passes token use on."""
    name = economics.ROUTER
    source = probes.absent_source(name, probes.not_installed_reason(name, name))
    collector = Collector([source], SecretStore(tmp_path), clock=lambda: NOW - age)
    asyncio.run(collector.run_round())
    router, fine = collector.entries[name], Entry("green", "ok", None, NOW, None)
    assert router.state == ABSENT
    doc = economics.normalize({"events": [event()] * count}, [])
    cost = economics.cost_view(fine, economics.CostCache(doc, NOW), NOW, str, service=fine,
                               reporter=fine, router=router, engine=fine)
    assert cost["word"] == word and not cost.get("broken")
    assert economics.NOT_ARRIVING not in str(cost)
    assert tools._economics(cost)["led"] == led


def test_a_figure_nobody_sent_is_not_measured_and_never_zero(home):
    home.answer = {"events": [event(cents=None), event(put=None, cents=None)]}
    home.round()
    total = words(section(home.main(), "econ-total"))
    assert "Estimated value Not measured" in total and "from 0 of 2 events" in total
    assert "Input tokens 1 K from 1 of 2 events" in total and "$0" not in total


# --- records of less than a cent ---------------------------------------------------------


def test_records_of_less_than_a_cent_never_read_as_zero(home):
    """agent-economics rounds each record down to whole cents: 20 small records carry 0."""
    home.answer = {"events": [event(put=5000, out=300, cents=0) for _ in range(20)]}
    home.round()
    main = home.main()
    total = words(section(main, "econ-total"))
    assert "Estimated value Less than $0.01 a record" in total
    for part in (total, words(home.panel())):
        assert ("20 records of less than $0.01 each are not counted in the value "
                "(106 K input and output tokens).") in part
    assert "$0.00" not in main + home.panel()
    assert "from 0 of 20 events" in total
    assert "< $0.01 each" in words(section(main, "econ-days"))


def test_a_small_record_beside_larger_ones_is_named_and_not_hidden(home):
    home.answer = {"events": [event(cents=12), event(put=900, out=50, cents=0)]}
    home.round()
    total = words(section(home.main(), "econ-total"))
    assert "Estimated value $0.12" in total and "from 1 of 2 events" in total
    assert ("1 record of less than $0.01 is not counted in the value (950 input and output "
            "tokens).") in total
    home.answer = {"events": [event(cents=12)]}
    home.round()
    assert "is not counted in the value" not in home.main() + home.panel()


@pytest.mark.parametrize("events", [[], EVENTS])
def test_the_page_says_what_is_counted_and_that_the_value_is_low(home, events):
    home.answer = {"events": events}
    home.round()
    text = words(home.main())
    assert "Only Claude Code in the dashboard's Terminal is counted" in text
    assert "It runs low: cache writes are priced as plain input" in text
    assert "rounded down to a whole cent" in text


# --- the reporter ------------------------------------------------------------------------


STOPPED = ("workspace: the usage reporter has not reported since 2027-01-15 07:30 UTC: token use "
           "is not being recorded")


@pytest.mark.parametrize("state, reason, said", [
    ("amber", STOPPED, "has not reported since 2027-01-15 07:30 UTC"),
    ("amber", STOPPED + "; Claude Code is not signed in: open the terminal and run /login",
     "has not reported since"),
    ("red", "workspace: not reachable: connection refused", "not reachable: connection refused")])
def test_a_reporter_that_stopped_is_said_with_and_without_events(home, state, reason, said):
    home.lights["workspace"] = Result(state, reason)
    home.round()
    for part in (words(section(home.main(), "econ-total")), words(home.panel())):
        assert "$10.72" in part and "New token use is not being recorded now" in part
        assert said in part and "docker compose logs workspace" in part
    home.answer = {"events": []}
    home.round()
    for part in (section(home.main(), "econ-total"), home.panel()):
        assert '<span class="word" data-state="none">Not connected</span>' in part
        assert said in words(part) and "Nothing recorded yet" not in part


def test_a_terminal_that_is_amber_for_another_reason_still_records(home):
    home.lights["workspace"] = Result("amber", "workspace: Claude Code is not signed in: open the "
                                               "terminal and run /login")
    home.answer = {"events": []}
    home.round()
    assert "Connected" in home.panel() and "Not connected" not in home.panel()


def test_the_page_says_when_usage_last_arrived_and_what_was_skipped(home):
    home.lights["workspace"] = Result("green", "workspace: ok: fake; 3 token counts skipped")
    home.round()
    for part in (words(section(home.main(), "econ-total")), words(home.panel())):
        assert "Newest record: 2027-01-15 07:00:00 UTC." in part
    assert ("3 token counts were skipped: agent-economics cannot take or price them."
            in words(section(home.main(), "econ-total")))


@pytest.mark.parametrize("reason, said", [
    ("workspace: 3 token counts skipped; Claude Code is not signed in: open the terminal and run "
     "/login", "3 token counts were skipped"),
    (STOPPED + "; 1 token count skipped", "1 token count was skipped"),
    (STOPPED + "; 12 token counts skipped; Claude Code is not signed in: open the terminal and "
     "run /login", "12 token counts were skipped")])
def test_what_was_skipped_is_said_while_the_terminal_is_amber(home, reason, said):
    home.lights["workspace"] = Result("amber", reason)
    for events in (EVENTS, []):
        home.answer = {"events": events}
        home.round()
        text = words(section(home.main(), "econ-total"))
        assert said in text and text.count("skipped") == 1
        assert ("has not reported since" in text) == (STOPPED in reason)


# --- the event-router --------------------------------------------------------------------


def test_the_page_always_says_what_a_down_event_router_costs(home):
    for events in (EVENTS, []):
        home.answer = {"events": events}
        home.round()
        assert ("Use recorded while event-router is down never reaches this page, also not after "
                "it is back.") in words(home.main())


def test_an_event_router_that_is_down_is_said_with_and_without_events(home):
    home.lights["event-router"] = Result("red", "event-router: not reachable: connection refused")
    home.round()
    for part in (words(section(home.main(), "econ-total")), words(home.panel())):
        assert "$10.72" in part and "New token use does not reach this page now" in part
        assert "docker compose logs event-router" in part
        assert "not being recorded" not in part
    home.answer = {"events": []}
    home.round()
    for part in (section(home.main(), "econ-total"), home.panel()):
        assert '<span class="word" data-state="none">Not connected</span>' in part
        assert "event-router: not reachable" in words(part)
        assert "Nothing recorded yet" not in part
    home.lights["event-router"] = Result("green", "event-router: ok: fake")
    home.round()
    assert "Connected" in home.panel() and "Not connected" not in home.panel()


@pytest.mark.parametrize("state, reason", [
    ("amber", "event-router: answers late")])
def test_an_event_router_that_is_not_green_is_never_called_connected(home, state, reason):
    home.lights["event-router"] = Result(state, reason)
    home.answer = {"events": []}
    home.round()
    for part in (section(home.main(), "econ-total"), home.panel()):
        assert '<span class="word" data-state="none">Not connected</span>' in part
        assert reason in words(part) and "Nothing recorded yet" not in part


def test_a_metrics_engine_that_takes_no_new_events_is_said_with_and_without_events(home):
    """It still answers with what it has, but reads nothing new from event-router."""
    reason = "metrics-engine: degraded: cannot pull events"
    home.lights["metrics-engine"] = Result("amber", reason)
    home.round()
    for part in (words(section(home.main(), "econ-total")), words(home.panel())):
        assert "$10.72" in part and "New token use does not reach this page now" in part
        assert reason in part and "docker compose logs metrics-engine" in part
    home.answer = {"events": []}
    home.round()
    for part in (section(home.main(), "econ-total"), home.panel()):
        assert '<span class="word" data-state="none">Not connected</span>' in part
        assert reason in words(part) and "Nothing recorded yet" not in part
    home.lights["metrics-engine"] = Result("green", "metrics-engine: ok: fake")
    home.round()
    assert "Connected" in home.panel() and "Not connected" not in home.panel()


def test_conductors_own_count_is_named_with_its_command(home):
    home.round()
    part = words(section(home.main(), "econ-count"))
    assert "Not connected" in part and "/conductor-dev:conduct status" in part


# --- the current run ---------------------------------------------------------------------


def running(**use) -> dict:
    return {**EMPTY_RUN, "current": {"folder": "shop", "updated_at": NOW - 60, "name": "Shop <b>",
                                     "tasks": {}, **({"usage": use} if use else {})}}


def test_a_runs_own_figures_are_an_estimate_and_stand_apart(home):
    home.run = running(input_tokens=1_200_000, output_tokens=None, cost_usd=4.5)
    home.round()
    part = section(home.main(), "econ-run")
    assert "Shop &lt;b&gt;" in part and "<b>Shop" not in part
    text = words(part)
    assert "Input tokens 1.2 M" in text and "Output tokens Not measured" in text
    assert "Estimated value $4.50" in text and "an estimate, not a count" in text
    assert "$10.72" in words(section(home.main(), "econ-total"))


def test_a_run_without_figures_and_no_run_say_so(home):
    home.round()
    assert "No Conductor run is in the workspace." in home.main()
    home.run = running()
    home.round()
    part = section(home.main(), "econ-run")
    assert "holds no token figures" in htmllib.unescape(part) and "<dl" not in part


# --- a source that does not answer -------------------------------------------------------


def test_checking_stale_and_down_show_no_figure(home):
    assert 'data-state="checking"' in home.panel() and "$" not in home.panel()
    home.round()
    home.clock.t += 31
    text = words(home.main())
    assert "Stale" in text and "$10.72" not in text and "Last good: 2027-01-15 08:00:00 UTC" in text
    home.costing.answer = {economics.KEY: Result("red", f"{economics.KEY}: not reachable: "
                                                        "connection refused")}
    home.round()
    text = words(home.main())
    assert "Not reachable" in text and "connection refused" in text and "Fix:" in text
    assert "$10.72" not in text + words(home.panel())


def test_without_metrics_engine_the_page_says_how_to_add_it(store, tmp_path):
    home = Home(store, tmp_path, absent=("metrics-engine",))
    home.round()
    for part in (home.main(), home.panel()):
        assert "Not installed" in part and "$" not in words(part).replace("$PWD", "")


# --- the answer is checked ---------------------------------------------------------------


@pytest.mark.parametrize("doc", [None, [], {}, {"events": {}}, {"events": "x"}])
def test_an_answer_of_another_shape_is_refused(doc):
    with pytest.raises(ValueError):
        economics.normalize(doc, [])


@pytest.mark.parametrize("item", [
    5, None, {}, event(at=None), event(at="soon"), event(at="9" * 100), event(at=5),
    event(put=None, out=None, cents=None), event(put=-1, out="5", cents=float("nan")),
    event(put=True, out=1.5, cents=float("inf")), event(put=10**400, out=None, cents=None)])
def test_a_damaged_event_is_left_out_and_counted(item):
    out = economics.normalize({"events": [event(), item]}, [])
    assert len(out["events"]) == 1 and out["skipped"] == 1


def test_an_agents_name_is_untrusted_text(home):
    home.answer = {"events": [event(agent=f"<img src=x> {TOKEN} " + "y" * 300)]}
    home.round()
    main = home.main()
    assert "<img" not in main and TOKEN not in main and "&lt;img" in main and "y" * 100 not in main


@pytest.mark.parametrize("n, said", [(None, "Not measured"), (0, "0"), (999, "999"),
                                     (1000, "1 K"), (12_400, "12.4 K"), (999_960, "1 M"),
                                     (3_100_000, "3.1 M"), (2 * 10**9, "2 B")])
def test_token_words(n, said):
    assert economics.tokens(n) == said


@pytest.mark.parametrize("cents, said", [(None, "Not measured"), (0, "$0.00"), (0.4, "under $0.01"),
                                         (1072.5, "$10.72"), (123_456_789, "$1,234,567.89")])
def test_dollar_words(cents, said):
    assert economics.dollars(cents) == said


# --- the source --------------------------------------------------------------------------


def ask(store, port) -> tuple[Entry, object]:
    cache = economics.CostCache()
    source = economics.cost_source(store, cache, clock=Clock(NOW), host="127.0.0.1", port=port)
    collector = Collector([source], store, clock=Clock(NOW))
    asyncio.run(collector.run_round())
    return collector.entries[economics.KEY], cache


def test_the_source_asks_metrics_engine_with_the_token(store):
    server = FakeServer(lambda d: http(200, json.dumps({"events": EVENTS})))
    try:
        entry, cache = ask(store, server.port)
    finally:
        server.close()
    assert (entry.state, entry.reason) == (
        "green", "metrics-cost-events: ok: metrics-engine answered 3 cost events")
    assert len(cache.events["events"]) == 3 and cache.fetched_at == NOW
    assert server.received[0].startswith(b"GET /api/cost-events?limit=200 HTTP/1.0\r\n")
    assert f"Authorization: Bearer {TOKEN}".encode() in server.received[0]


@pytest.mark.parametrize("status, body, reason", [
    (401, "{}", "refused the home app's token"), (503, "{}", "runs without its API token"),
    (500, "{}", "answered 500"), (200, "[", "not JSON"), (200, "{}", "no list of events")])
def test_a_bad_answer_is_red_and_keeps_nothing(store, status, body, reason):
    server = FakeServer(lambda d: http(status, body))
    try:
        entry, cache = ask(store, server.port)
    finally:
        server.close()
    assert entry.state == "red" and reason in entry.reason and TOKEN not in entry.reason
    assert cache.events is None


def test_no_answer_is_not_reachable(store):
    entry, _ = ask(store, free_port())
    assert entry.reason == "metrics-cost-events: not reachable: connection refused"
