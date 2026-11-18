"""The System view's task-outcomes row (Task 2.5), offline.

docs/dashboard.md, System: "event flow, metrics and runtime security detail inside",
from metrics-engine. The home app reads GET /api/outcomes?period=7d through the gateway
of metrics-engine's own container (metrics-engine:8180, plan Revision 8) with its copy of
metrics-engine's API token, every 10 s in the collector, and renders from the cache:
never waiting on the source, never a
number older than 30 s shown as live, a red row with the reason, the last-good time and a
fix when the source is down, the token in no response. The row lives on /system; the
overview's panels are unchanged.
"""

from __future__ import annotations

import asyncio
import html as htmllib
import json
import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "home"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bphome import app as home_app  # noqa: E402
from bphome import outcomes, probes  # noqa: E402
from bphome.collector import Collector, Result, Source  # noqa: E402
from bphome.lights import LIGHTS  # noqa: E402
from bphome.project import ProjectCache  # noqa: E402
from bphome.secrets import SecretStore  # noqa: E402
from test_bphome import (Clock, Fake, FakeServer, cheap_hasher, free_port, http,  # noqa: E402
                         lights_of, open_gate, signed_in)

TOKEN = "M" * 20 + "-metrics-api-EXAMPLE"


def answer(total=12, completed=10, value=0.8333, first_pass=0.9, median=252.0, samples=12,
           recovered=1, failed=2) -> dict:
    """Shaped like metrics-engine 1.3.0's GET /api/outcomes (app/collectors/outcome.py)."""
    return {
        "completion_rate": {"metric": "completion_rate", "period": "7d", "value": value,
                            "completed": completed, "total": total},
        "ttr": {"metric": "ttr", "period": "7d", "median_sec": median, "p95_sec": median,
                "mean_sec": median, "samples": samples},
        "first_pass_rate": {"metric": "first_pass_rate", "period": "7d", "value": first_pass,
                            "first_pass": 9, "completed": completed},
        "rework_frequency": {"metric": "rework_frequency", "period": "7d", "mean": 0.1,
                             "samples": completed},
        "quality_trend": {"metric": "quality_trend", "period": "7d", "series": []},
        "recovery_rate": {"metric": "recovery_rate", "period": "7d", "value": 0.5,
                          "recovered": recovered, "failed_initially": failed},
        "context_efficiency": {"metric": "context_efficiency", "period": "7d", "value": 0.2,
                               "input_tokens": 100, "output_tokens": 25},
        "cost_per_outcome": {"metric": "cost_per_outcome", "period": "7d",
                             "cents_per_outcome": 3.0, "usd_per_outcome": 0.03,
                             "total_cost_cents": 30.0, "successful_outcomes": completed},
    }


@pytest.fixture
def store(tmp_path) -> SecretStore:
    d = tmp_path / "bphome"
    d.mkdir()
    # 0640: the one reader (secretfile.py, step A review 4) refuses a secret others can read.
    for name, value in (("metrics-engine-api-token", TOKEN),
                        ("valkey-health", "V" * 20 + "-vk-probe-value-EXAMPLE")):
        (d / name).write_text(value)
        (d / name).chmod(0o640)
    return SecretStore(d)


@pytest.fixture
def home(store, tmp_path):
    """(client, collector, clock, fakes, cache): every light green, the outcomes source fake."""
    clock = Clock()
    cache = outcomes.OutcomesCache()
    nxt = {"doc": answer()}

    async def fetch():
        cache.figures = outcomes.normalize(nxt["doc"])
        cache.fetched_at = clock()
        return {outcomes.KEY: Result("green", f"{outcomes.KEY}: ok: fake")}

    light_names = tuple(s.name for s in LIGHTS)
    fakes = {"lights": Fake(light_names), outcomes.KEY: Fake((outcomes.KEY,), fetch)}
    sources = [Source(k, f.lights, f) for k, f in fakes.items()]
    collector = Collector(sources, store, clock=clock)
    # Milestone 3: the pages are served once setup is complete, with a session.
    gate = open_gate(tmp_path)
    app = home_app.create_app(collector, clock=clock, start_collector=False,
                              project=ProjectCache(), outcomes=cache, gate=gate,
                              hasher=cheap_hasher())
    fakes["next"] = nxt
    return signed_in(app, clock), collector, clock, fakes, cache


def run_round(collector: Collector) -> None:
    asyncio.run(collector.run_round())


def row(page: str) -> str:
    m = re.search(r'<section class="panel outcomes" data-panel="outcomes"[^>]*>(.*?)</section>',
                  page, re.S)
    assert m, "no outcomes row on the page"
    return m.group(1)


def word(body: str) -> str:
    return re.search(r'<span class="word" data-state="[a-z]+">(.*?)</span>', body).group(1)


def text(body: str) -> str:
    return " ".join(htmllib.unescape(re.sub(r"<[^>]+>", " ", body)).split())


# --- the source ----------------------------------------------------------------------


def collect(source: Source, store: SecretStore):
    collector = Collector([source], store, clock=Clock())
    asyncio.run(collector.run_round())
    return collector.entries[outcomes.KEY]


def test_the_source_reads_the_outcomes_with_the_token(store):
    cache = outcomes.OutcomesCache()
    ok = FakeServer(lambda d: http(200, json.dumps(answer())))
    try:
        entry = collect(outcomes.outcomes_source(store, cache, Clock(), "127.0.0.1", ok.port), store)
        assert (entry.state, entry.reason) == (
            "green", "metrics-outcomes: ok: metrics-engine answered the last 7 days (12 tasks "
                     "finished)")
        request = ok.received[0].decode()
        assert request.startswith("GET /api/outcomes?period=7d HTTP/1.0\r\n")
        assert f"\r\nAuthorization: Bearer {TOKEN}\r\n" in request
        assert cache.figures["total"] == 12 and cache.fetched_at == Clock().t
    finally:
        ok.close()


@pytest.mark.parametrize("reply, reason, has_fix", [
    (http(401, '{"detail":"missing or invalid bearer token"}', "Unauthorized"),
     "metrics-outcomes: metrics-engine refused the home app's token", True),
    (http(503, '{"detail":"API disabled: METRICS_API_TOKEN not set"}', "Service Unavailable"),
     "metrics-outcomes: metrics-engine runs without its API token", False),
    (http(500, "boom", "Internal Server Error"),
     "metrics-outcomes: GET /api/outcomes answered 500", False),
    (http(200, '{"completion_rate": {"total": -1}}'),
     "metrics-outcomes: the outcomes were refused: completion_rate.total is not a count", False),
    (http(200, "not json"),
     "metrics-outcomes: the outcomes were refused: not JSON", False),
])
def test_the_source_turns_red_with_a_reason(store, reply, reason, has_fix):
    cache = outcomes.OutcomesCache()
    srv = FakeServer(lambda d: reply)
    try:
        entry = collect(outcomes.outcomes_source(store, cache, Clock(), "127.0.0.1", srv.port), store)
        assert (entry.state, entry.reason) == ("red", reason)
        assert (entry.fix == outcomes.TOKEN_FIX) is has_fix
        assert cache.figures is None
        assert TOKEN not in entry.reason
    finally:
        srv.close()
    entry = collect(outcomes.outcomes_source(store, cache, Clock(), "127.0.0.1", free_port()),
                    store)
    assert entry.reason == "metrics-outcomes: not reachable: connection refused"


@pytest.mark.parametrize("path, bad", [
    (("completion_rate", "value"), 1.5), (("completion_rate", "value"), float("nan")),
    (("completion_rate", "completed"), True), (("completion_rate", "total"), "12"),
    (("first_pass_rate", "value"), -0.1), (("ttr", "median_sec"), -1),
    (("ttr", "median_sec"), "4 min"), (("ttr", "samples"), 1.5),
    (("recovery_rate", "recovered"), None), (("recovery_rate", "failed_initially"), -2),
])
def test_normalize_refuses_a_field_out_of_shape(path, bad):
    doc = answer()
    doc[path[0]][path[1]] = bad
    with pytest.raises(ValueError, match=re.escape(".".join(path))):
        outcomes.normalize(doc)
    doc = answer()
    del doc[path[0]][path[1]]
    with pytest.raises(ValueError, match=re.escape(".".join(path))):
        outcomes.normalize(doc)
    with pytest.raises(ValueError):
        outcomes.normalize(["not", "an", "object"])
    # More completed than finished is not a count metrics-engine produces.
    with pytest.raises(ValueError, match="completion_rate"):
        outcomes.normalize(answer(total=3, completed=4))


def test_the_default_sources_read_metrics_engine_through_the_gateway(store):
    sources = probes.default_sources(store, ProjectCache(), outcomes.OutcomesCache())
    keys = [s.key for s in sources]
    assert outcomes.KEY in keys
    src = next(s for s in sources if s.key == outcomes.KEY)
    assert src.lights == (outcomes.KEY,)
    assert (outcomes.HOST, outcomes.PORT) == ("metrics-engine", 8180)
    assert outcomes.KEY not in {spec.name for spec in LIGHTS}
    # The file it reads (the store fixture above) is the copy init writes into bphome's
    # directory: secret --copy metrics-engine api-token bphome writes
    # metrics-engine-api-token (shared-secrets).
    shared = (REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "etc" /
              "shared-secrets").read_text().split("\n")
    assert "metrics-engine api-token bphome" in [" ".join(line.split()) for line in shared]
    assert 'store.read("metrics-engine-api-token")' in Path(outcomes.__file__).read_text()


# --- the row -------------------------------------------------------------------------


def test_the_row_shows_live_figures_on_system_only(home):
    client, collector, clock, _, _ = home
    run_round(collector)
    page = client.get("/system").text
    body = row(page)
    assert word(body) == "Live"
    said = text(body)
    for line in ("Task outcomes, last 7 days", "Tasks finished 12", "Completed 83% 10 of 12",
                 "First pass 90%", "Median time to result 4 min 12 s",
                 "Recovered after a failure 1 of 2", f"Checked: {home_app.when(clock.t)}"):
        assert line in said, (line, said)
    # A value figure belongs to economics; this row never shows a cost.
    assert "$" not in said and "cent" not in said.lower() and "cost" not in said.lower()
    # The overview's panels are unchanged: the row is a detail of System.
    assert 'data-panel="outcomes"' not in client.get("/").text
    # Every light is still there.
    assert set(lights_of(page)) == {s.name for s in LIGHTS}


def test_the_row_before_the_first_answer_says_checking(home):
    client, _, _, _, _ = home
    body = row(client.get("/system").text)
    assert word(body) == "Checking"
    assert not re.search(r"\d", text(body).replace("7 days", "")), text(body)


def test_no_tasks_yet_is_said_without_numbers(home):
    client, collector, _, fakes, _ = home
    fakes["next"]["doc"] = answer(total=0, completed=0, value=0.0, first_pass=0.0, median=None,
                                  samples=0, recovered=0, failed=0)
    run_round(collector)
    body = row(client.get("/system").text)
    assert word(body) == "No tasks yet"
    assert outcomes.EMPTY in text(body)
    assert "Tasks finished" not in text(body)


def test_figures_that_were_not_measured_say_so(home):
    client, collector, _, fakes, _ = home
    fakes["next"]["doc"] = answer(total=2, completed=0, value=0.0, first_pass=0.0, median=None,
                                  samples=0, recovered=0, failed=0)
    run_round(collector)
    said = text(row(client.get("/system").text))
    assert "Completed 0% 0 of 2" in said
    assert "First pass not measured" in said
    assert "Median time to result not measured" in said
    assert "Recovered after a failure no failures" in said


@pytest.mark.parametrize("seconds, said", [
    (0.4, "under 1 s"), (45.2, "45 s"), (252.0, "4 min 12 s"), (3600.0, "1 h 0 min"),
    (7500.0, "2 h 5 min"), (2 * 86400 + 5.0, "2 days"), (86400.0, "1 day"),
])
def test_durations_read_as_words(seconds, said):
    assert outcomes.duration(seconds) == said


def test_no_stale_figures_as_live(home):
    """Revision 6, call 17, for this row: older than 30 s reads Stale with its last-good
    time and shows none of the figures."""
    client, collector, clock, fakes, _ = home
    run_round(collector)
    good_at = clock.t
    clock.t += 30
    assert word(row(client.get("/system").text)) == "Live"
    clock.t += 1
    body = row(client.get("/system").text)
    assert word(body) == "Stale"
    said = text(body)
    assert f"Last good: {home_app.when(good_at)}" in said
    assert "Tasks finished" not in said and "83%" not in said
    assert "Fix: " in said
    # A source that answers again is live again.
    run_round(collector)
    assert word(row(client.get("/system").text)) == "Live"


def test_row_isolated_when_metrics_engine_is_down(home):
    """dashboard.md check 2 for this row: the source down, the row says so with the
    last-good time and a fix line; every light and the page itself are unaffected."""
    client, collector, clock, fakes, _ = home
    run_round(collector)
    good_at = clock.t
    before = lights_of(client.get("/system").text)
    clock.t += 10
    fakes[outcomes.KEY].answer = ConnectionRefusedError(111, "Connection refused")
    run_round(collector)
    page = client.get("/system").text
    body = row(page)
    assert word(body) == "Not reachable"
    said = text(body)
    assert "metrics-outcomes: not reachable: connection refused" in said
    assert f"Last good: {home_app.when(good_at)}" in said
    assert f"Fix: {outcomes.FIX}" in said
    assert "Tasks finished" not in said
    assert {n: v["word"] for n, v in lights_of(page).items()} == \
        {n: v["word"] for n, v in before.items()}
    assert client.get("/healthz").status_code == 200, "the row is not a light"
    # A refused token reads as such, with its own fix.
    fakes[outcomes.KEY].answer = {outcomes.KEY: Result(
        "red", f"{outcomes.KEY}: metrics-engine refused the home app's token", outcomes.TOKEN_FIX)}
    run_round(collector)
    body = row(client.get("/system").text)
    assert word(body) == "Refused" and f"Fix: {outcomes.TOKEN_FIX}" in text(body)


DEGRADED = ("metrics-engine: degraded: version 1.3.0 serves its outcomes but cannot pull "
            "events: event-router is not reachable (ConnectionRefusedError)")


@pytest.mark.parametrize("state", ["green", "amber"])
def test_a_degraded_metrics_engine_is_named_beside_the_figures(home, state):
    """A metrics-engine that serves its numbers but cannot pull new events is not
    counting them: the row says so next to its figures, so they are not read as
    complete. Its check reports that amber (exit 2) with the degraded text; a green light
    carrying that text, as the check printed before, is read the same way."""
    client, collector, _, fakes, _ = home
    fakes["lights"].answer = {n: Result("green", f"{n}: ok") for n in fakes["lights"].lights}
    fakes["lights"].answer["metrics-engine"] = Result(state, DEGRADED)
    run_round(collector)
    said = text(row(client.get("/system").text))
    assert "Live" in said and "Tasks finished 12" in said
    assert f"Not counting new events: {DEGRADED}" in said


def test_a_healthy_metrics_engine_adds_no_note(home):
    client, collector, _, fakes, _ = home
    fakes["lights"].answer = {n: Result("green", f"{n}: ok") for n in fakes["lights"].lights}
    run_round(collector)
    assert "Not counting" not in text(row(client.get("/system").text))


def test_the_note_follows_the_checks_degraded_text():
    """The row's note keys on the line the metrics-engine check prints; keep them equal."""
    check = (REPO_ROOT / "images" / "python-services" / "rootfs" / "opt" / "bp" / "services" /
             "metrics-engine" / "data" / "check").read_text()
    assert f'print(f"{outcomes.DEGRADED_PREFIX}' in check


def test_the_token_reaches_no_response(home, store):
    client, collector, clock, fakes, _ = home
    for ans in (None, RuntimeError(f"Bearer {TOKEN} refused")):
        if ans is not None:
            fakes[outcomes.KEY].answer = ans
        run_round(collector)
        collector.round_started_at = clock.t
        for path in (*home_app.ROUTES, "/nope"):
            for method in ("GET", "HEAD"):
                r = client.request(method, path)
                blob = r.text + json.dumps(dict(r.headers))
                assert TOKEN not in blob and TOKEN[:16] not in blob, (path, method)
    assert "[redacted]" in text(row(client.get("/system").text))


def test_the_row_speaks_to_an_owner(home):
    client, collector, clock, fakes, _ = home
    plan = re.compile(r"\b(?:Task|Milestone|Revision|Slice)\s*\d|\bplan\b", re.I)
    for line in (outcomes.FIX, outcomes.TOKEN_FIX, outcomes.STALE_FIX, outcomes.EMPTY):
        assert not plan.search(line) and line[0].isupper(), line
    for step in ("live", "stale", "down"):
        if step == "stale":
            clock.t += 31
        if step == "down":
            fakes[outcomes.KEY].answer = ConnectionRefusedError(111, "refused")
        if step != "stale":
            run_round(collector)
        said = text(row(client.get("/system").text))
        assert not plan.search(said), said
