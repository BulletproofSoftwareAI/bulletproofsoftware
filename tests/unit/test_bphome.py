"""Offline tests for home/bphome, the home app (Task 1.7 S2, plan Revision 6; since
Milestone 3, slice S1, a service of the -python-services image in its own container).

The app runs here with FastAPI's test client and fake sources, so the rules that do not
need a stack are pinned in the required ``offline`` check: the read-only routes, one light
per service, the render model (cache, "checking", "stale" after 30 s, never waiting on a
source), the /healthz and /healthz/home split, reasons that never carry a secret, and
pages with no script or style of their own. tests/container/test_home.py runs the same
rules against the real stack.
"""

from __future__ import annotations

import asyncio
import html as htmllib
import json
import os
import random
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "home"))

from bphome import app as home_app  # noqa: E402
from bphome import probes  # noqa: E402
from bphome.collector import Collector, Result, Source  # noqa: E402
from bphome.gate import Gate  # noqa: E402
from bphome import lights as lights_module  # noqa: E402
from bphome.lights import LIGHTS, WORDS  # noqa: E402
from bphome.project import BAND_ENTRY, SCHEMA as PROJECT_SCHEMA, ProjectCache, normalize  # noqa: E402
from bphome.sanitize import sanitize  # noqa: E402
from bphome.secrets import SecretStore  # noqa: E402
from bphome.store import AdminRecord, Store  # noqa: E402

# The compose services without a light, and why (plan Revision 6, call 4): the one-shots.
EXEMPT = {"init": "one-shot: it runs once at start and exits; it has no service to light",
          # Task 2.1, spec call 8. Its outcome is the first-start light below, which reads
          # the markers it writes, not the container.
          "firststart": "one-shot: it runs the store steps once at start and exits; it has no "
                        "service to light",
          # Task 2.2, M6. Its outcome is memory's light: memory's check runs the initialiser's
          # --check for both stores, so it stays red until the setup has completed (M7).
          "memory-setup": "one-shot: it sets up memory's stores once at start and exits; it has "
                          "no service to light",
          # v1.0.8: agent-economics waits for it, so its outcome is that light's.
          "economics-setup": "one-shot: it applies agent-economics' migrations once at start and "
                             "exits; it has no service to light",
          # Task 8.1, review 1, finding 1. init's twin with the argument early: it holds the
          # version check that init holds, and runs no step on older data.
          "pre-init": "one-shot: it checks the data's version once at start and exits; it has "
                      "no service to light",
          # Task 4.1 (M4 slice S3): the Claude Code installer. Its outcome shows on the
          # terminal's light (slice S9: "Terminal", the workspace container's), which checks
          # the installed version against the lock.
          "claude-install": "one-shot: it installs Claude Code once per release and exits; it has "
                            "no service to light",
          # Marc's ruling (6), 2026-11-20: it makes bphome-data's judge/ on an older volume. Its
          # outcome shows on the terminal's light: workspace waits for it to complete, so a
          # refusal leaves the terminal down.
          "judge-dir": "one-shot: it makes bphome-data's judge/ when it is missing and exits; it "
                       "has no service to light"}
# Task 8.1, review 1, finding 1: the services that wait for pre-init in place of init, so
# that they can run for the backup before an upgrade (tests/unit/test_compose_config.py,
# BEFORE_THE_GATE). pre-init runs the same version check as init and refuses a downgrade.
BEFORE_INIT = {"pre-init", "postgres", "qdrant"}
# One-shots nothing waits for yet, and the slice whose service will. Empty since M4 slice S9:
# the terminal (workspace) waits for claude-install to complete.
UNWAITED_ONE_SHOTS: dict[str, str] = {}
# Lights that are not a container (plan Revision 8, step A): first-start is green only when
# every store step the init image ships has its marker on the state volume, so /healthz is
# never 200 on a half-initialised stack, even when the front door is started by hand.
NOT_A_CONTAINER = {"first-start"}
# The lights that are not part of the stack at all: the user's own Ollama, at the address
# setup stored (Task 3.5), and Code Hardener, its own compose project (the owner's ruling,
# 2026-11-30; tests/unit/test_bphome_codehardener.py). Each has a row on the page and is left
# out of /healthz, the stack's own answer (tests/unit/test_bphome_health.py).
OUTSIDE = {"ollama", "codehardener", "agentxdr"}
WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE", "OPTIONS")
NAMES = [spec.name for spec in LIGHTS]
# The bar's count is the stack's (app.page): the lights outside it, the user's Ollama and Code
# Hardener, are shown and not counted.
STACK = [spec.name for spec in LIGHTS if spec.stack]
# The lights /healthz counts: the stack's own.
STACK_LIGHTS = [spec.name for spec in LIGHTS if spec.stack]
# The exporter's answer with no run in /work (Task 1.8).
EMPTY_RUN = {"schema": PROJECT_SCHEMA, "current": None, "other_runs": 0, "more_runs": False,
             "skipped": [], "skipped_total": 0}


class Clock:
    def __init__(self, t: float = 1_800_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


class Fake:
    """A source whose next answer the test sets: a dict of results, or an exception."""

    def __init__(self, lights: tuple[str, ...], answer=None):
        self.lights = lights
        self.answer = answer if answer is not None else {
            n: Result("green", f"{n}: ok: fake") for n in lights}
        self.calls = 0

    async def __call__(self) -> dict[str, Result]:
        self.calls += 1
        if isinstance(self.answer, BaseException):
            raise self.answer
        if callable(self.answer):
            return await self.answer()
        return self.answer


def fake_sources() -> dict[str, Fake]:
    """One fake per source of the app: a light each, and (M4 slice S8) the band's own source,
    whose one entry, BAND_ENTRY, is the band's and not a light."""
    return {"first-start": Fake(("first-start",)), "postgres": Fake(("postgres",)),
            "qdrant": Fake(("qdrant",)),
            "valkey": Fake(("valkey",)), "event-router": Fake(("event-router",)),
            "a2a-gateway": Fake(("a2a-gateway",)), "egress": Fake(("egress",)),
            "authz-broker": Fake(("authz-broker",)),
            "markdown-for-agents": Fake(("markdown-for-agents",)),
            "project-state": Fake(("project-state",)), BAND_ENTRY: Fake((BAND_ENTRY,)),
            "runtime-security": Fake(("runtime-security",)),
            "metrics-engine": Fake(("metrics-engine",)),
            "compliance": Fake(("compliance",)),
            "docs-portal": Fake(("docs-portal",)),
            "agent-economics": Fake(("agent-economics",)), "memory": Fake(("memory",)),
            "memory-dashboard": Fake(("memory-dashboard",)),
            "memory-mcp": Fake(("memory-mcp",)),
            "ollama-relay": Fake(("ollama-relay",)),
            "bphome": Fake(("bphome",)),
            "front": Fake(("front",)), "workspace": Fake(("workspace",)),
            "ollama": Fake(("ollama",)), "codehardener": Fake(("codehardener",)),
            "agentxdr": Fake(("agentxdr",))}


@pytest.fixture
def secrets_dir(tmp_path) -> Path:
    d = tmp_path / "bphome"
    d.mkdir()
    # Shaped like the real files: 43 base64url characters, and a dotted token.
    (d / "postgres-bp-health").write_text("P" * 20 + "-pg-probe-value-EXAMPLE")
    (d / "postgres-bp-health").chmod(0o640)  # the reader's rule (review 4)
    (d / "valkey-health").write_text("V" * 20 + "-vk-probe-value-EXAMPLE")
    (d / "valkey-health").chmod(0o640)  # the reader's rule (review 4)
    (d / "qdrant-token").write_text("EXAMPLEhead.EXAMPLEclaims.EXAMPLEsignature-qd")
    (d / "qdrant-token").chmod(0o640)  # the reader's rule (review 4)
    return d


def example_admin() -> AdminRecord:
    """A bp-admin/1 record shaped like a real one and plainly not real."""
    return AdminRecord(
        admin_id="EXAMPLE-admin-id-22chr", created="2026-11-17T12:00:00Z",
        password_hash=("$argon2id$v=19$m=65536,t=3,p=4$" + "EXAMPLEsalt" * 2 + "$"
                       + "EXAMPLEhash" * 3 + "EXAMPLEha+"),
        totp_secret="EXAMPLEKEYEXAMPLEKEYEXAMPLEKEY22")


def mark_steps(marks: Path, names=probes.FIRSTSTART_STEPS) -> None:
    """Mark first-start steps done, as the runner does: a regular file <name>.done."""
    for name in names:
        (marks / f"{name}.done").write_text("2026-11-17T12:00:00Z\n")


def open_gate(tmp_path: Path) -> Gate:
    """A gate whose setup is complete (Task 3.1): an admin record in a data directory and
    every first-start step marked, so the pages these tests read are served. The gate itself
    is tested in tests/unit/test_bphome_gate.py."""
    data, marks = tmp_path / "gate-data", tmp_path / "gate-marks"
    data.mkdir(mode=0o700)
    marks.mkdir()
    Store(data).publish_admin(example_admin())
    mark_steps(marks)
    return Gate(Store(data), str(marks))


def cheap_hasher() -> PasswordHasher:
    """argon2 at a small cost, so that building an app is quick. The app takes it only
    through create_app's argument; its default is the production hasher (auth.py)."""
    return PasswordHasher(time_cost=1, memory_cost=8, parallelism=1, hash_len=32, salt_len=16)


def session_of(app, clock) -> str:
    """A bp_session value of the example admin, issued by the app's own session table.
    Sign-in itself (the form, the password, the code) is tested in test_bphome_login.py."""
    return app.state.sessions.issue(example_admin().admin_id, clock())


def signed_in(app, clock) -> TestClient:
    """A test client that carries a session (Task 3.2: every page needs one)."""
    client = TestClient(app)
    client.cookies.set("bp_session", session_of(app, clock))
    return client


def secret_values(d: Path) -> list[str]:
    return [p.read_text().strip() for p in d.iterdir()]


@pytest.fixture
def home(secrets_dir, tmp_path):
    """(client, collector, clock, fakes): the app with fake sources and a fake clock. The
    band's source fills the band's cache (collector.project) as the real one does:
    with the summary of a /work that holds no run, unless a test sets another."""
    clock = Clock()
    fakes = fake_sources()
    project = ProjectCache()
    project.next = dict(EMPTY_RUN)

    async def band():
        # As the real source: the answer is checked and its secrets redacted.
        project.summary = normalize(project.next, SecretStore(secrets_dir).values())
        project.fetched_at = clock()
        return {BAND_ENTRY: Result("green", f"{BAND_ENTRY}: ok: fake")}

    fakes[BAND_ENTRY].answer = band
    sources = [Source(key, fake.lights, fake) for key, fake in fakes.items()]
    collector = Collector(sources, SecretStore(secrets_dir), clock=clock)
    collector.project = project
    app = home_app.create_app(collector, clock=clock, start_collector=False, project=project,
                              gate=open_gate(tmp_path), hasher=cheap_hasher())
    return signed_in(app, clock), collector, clock, fakes


def run_round(collector: Collector) -> None:
    asyncio.run(collector.run_round())


def lights_of(html: str) -> dict[str, dict[str, str]]:
    """Per light: its word and reason, read from the page's data attributes and text."""
    out = {}
    for m in re.finditer(r'<li class="light" data-light="([a-z0-9-]+)" data-state="([a-z]+)">'
                         r'(.*?)</li>', html, re.S):
        body = m.group(3)
        word = re.search(r'<span class="word">(.*?)</span>', body).group(1)
        reason = re.search(r'<span class="reason">(.*?)</span>', body).group(1)
        out[m.group(1)] = {"state": m.group(2), "word": word, "reason": reason, "body": body}
    return out


# --- one light per service (call 4) ----------------------------------------------------


def compose_services() -> dict[str, dict]:
    proc = subprocess.run(["docker", "compose", "--env-file", "dev.env", "-f", "compose.yaml",
                           "config", "--format", "json"], cwd=REPO_ROOT, capture_output=True,
                          text=True, timeout=120,
                          env={k: v for k, v in os.environ.items()
                               if not k.startswith(("BP_", "COMPOSE_"))})
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)["services"]


def expected_lights() -> set[str]:
    """Every long-running compose service, minus EXEMPT (plan Revision 8, call 6: one light
    per long-running container; there is no s6 bundle to expand and nothing is covered by
    another light), plus the first-start light."""
    return set(compose_services()) - set(EXEMPT) | NOT_A_CONTAINER | OUTSIDE


def test_every_service_has_a_light(home):
    services = compose_services()
    # The exemption is a rule about one-shots, not a free pass: each must be one. A one-shot
    # never restarts and has no health check. Since Task 3.1 nothing built so far waits for
    # firststart (the home app shows its progress instead), so what makes it a one-shot is
    # that it is the init image's second run: restart "no", no health check, one command.
    # memory-setup (Task 2.2, M6), on the Node image, turns off the health check its anchor
    # carries (healthcheck: {disable: true}): no health check runs either way. Each one-shot
    # is still waited for to complete by some container (Milestone 2's rule; in the merged
    # stack memory's containers wait for firststart and memory-setup, everyone for init),
    # except one named in UNWAITED_ONE_SHOTS, which nothing may wait for, in any way.
    for name in EXEMPT:
        assert services[name].get("restart") == "no", name
        assert services[name].get("healthcheck", {"disable": True}) == {"disable": True}, name
        waits = [d.get("condition") for s in services.values()
                 for k, d in (s.get("depends_on") or {}).items() if k == name]
        if name in UNWAITED_ONE_SHOTS:
            assert waits == [], (name, waits)
        else:
            # Some container waits for it (Milestone 2's rule), and whoever waits for a
            # one-shot waits for it to complete, never to start (M4 slice S9).
            assert "service_completed_successfully" in waits, (name, waits)
            assert set(waits) <= {"service_completed_successfully"}, (name, waits)
    assert [n for n, s in services.items() if "claude-install" in (s.get("depends_on") or {})] \
        == ["workspace"]
    # Every container waits for init to complete, except BEFORE_INIT, which waits for
    # pre-init instead (Task 8.1), and egress, which needs nothing init writes (Task 4.10: no
    # volume, no secret; DEPENDS in tests/unit/test_compose_config.py).
    assert all(s.get("depends_on", {}).get("init", {}).get("condition")
               == "service_completed_successfully" for n, s in services.items()
               if n not in BEFORE_INIT | {"init", "egress"})
    assert not services["egress"].get("depends_on")
    assert all(services[n]["depends_on"]["pre-init"]["condition"]
               == "service_completed_successfully" for n in BEFORE_INIT - {"pre-init"})
    assert services["pre-init"]["image"] == services["init"]["image"]
    assert services["pre-init"]["command"] == ["early"]
    assert services["firststart"]["image"] == services["init"]["image"]
    assert services["firststart"]["command"] == ["stores"]
    assert set(NAMES) == expected_lights()
    assert len(NAMES) == len(set(NAMES))
    assert set(NAMES) - set(STACK_LIGHTS) == OUTSIDE and not OUTSIDE & set(services)
    assert not hasattr(lights_module, "COVERED_BY")
    # Each service container's light is filled by its own source, of its own name.
    for spec in LIGHTS:
        assert spec.source == spec.name, spec
    client, collector, _, _ = home
    run_round(collector)
    page = client.get("/")
    assert set(lights_of(page.text)) == set(NAMES)
    assert set(lights_of(client.get("/system").text)) == set(NAMES)


# --- render model (call 6) ---------------------------------------------------------------


def test_checking_before_the_first_result(home):
    client, _, _, _ = home
    lights = lights_of(client.get("/").text)
    assert {v["state"] for v in lights.values()} == {"checking"}
    assert {v["word"] for v in lights.values()} == {"Checking"}
    page = client.get("/").text
    assert f"0 of {len(STACK)} healthy" in page


def test_no_stale_as_live(home):
    """A result older than 30 s reads "Stale" with its last-good time, never its old word."""
    client, collector, clock, _ = home
    run_round(collector)
    good_at = clock.t
    lights = lights_of(client.get("/").text)
    assert {v["word"] for v in lights.values()} == {"Healthy"}
    clock.t += 30
    assert lights_of(client.get("/").text)["valkey"]["word"] == "Healthy"
    clock.t += 1
    page = client.get("/").text
    lights = lights_of(page)
    for name, light in lights.items():
        assert (light["state"], light["word"]) == ("stale", "Stale"), name
        assert "no result for 31 s" in light["reason"], light
        assert home_app.when(good_at) in light["body"], light
        assert "Healthy" not in light["body"]
    assert f"0 of {len(STACK)} healthy" in page
    assert client.get("/healthz").status_code == 503


def test_last_good_time_survives_a_failure_then_goes_stale(home):
    client, collector, clock, fakes = home
    run_round(collector)
    good_at = clock.t
    clock.t += 10
    fakes["valkey"].answer = ConnectionRefusedError(111, "Connection refused")
    run_round(collector)
    light = lights_of(client.get("/").text)["valkey"]
    assert (light["state"], light["word"]) == ("red", "Down")
    assert light["reason"] == "valkey: not reachable: connection refused"
    assert f"Last good: {home_app.when(good_at)}" in light["body"]
    assert "Fix: " in light["body"]
    clock.t += 31
    light = lights_of(client.get("/").text)["valkey"]
    assert light["word"] == "Stale" and f"Last good: {home_app.when(good_at)}" in light["body"]


def test_panel_isolated_when_source_down(home):
    """One source down: its light reads not reachable with the last-good time and a fix
    line; the others are unchanged; the page answers in under 2 s while a source hangs."""
    client, collector, clock, fakes = home
    run_round(collector)
    before = lights_of(client.get("/").text)
    good_at = clock.t
    for key, fake in fakes.items():
        clock.t += 10
        saved = fake.answer
        fake.answer = OSError(f"[Errno -2] Name does not resolve: {key}")
        if key == "event-router":
            fake.answer = socket.gaierror(-2, "Name does not resolve")
        run_round(collector)
        lights = lights_of(client.get("/").text)
        for name in fake.lights:
            if name == BAND_ENTRY:
                # The band's own source (M4 slice S8) is no light: with it down the band
                # says so (tests/unit/test_bphome_band.py) and every light is unchanged,
                # which the loop below checks for all of NAMES.
                assert name not in lights and name not in NAMES
                continue
            assert lights[name]["word"] == "Down", (key, lights[name])
            assert lights[name]["reason"].startswith(f"{name}: not reachable"), lights[name]
            assert f"Last good: {home_app.when(good_at)}" in lights[name]["body"]
            assert re.search(r"Fix: \S", lights[name]["body"])
        for name in set(NAMES) - set(fake.lights):
            assert lights[name]["word"] == before[name]["word"] == "Healthy", (key, name)
            assert lights[name]["reason"] == before[name]["reason"]
        fake.answer = saved
        run_round(collector)
        good_at = clock.t

    # A source that never answers: the page does not wait for it.
    hang = asyncio.Event()

    async def never():
        await hang.wait()
        return {}

    fakes["qdrant"].answer = never
    clock.t += 10
    worker = threading.Thread(target=run_round, args=(collector,), daemon=True)
    worker.start()
    try:
        began = time.monotonic()
        page = client.get("/")
        assert page.status_code == 200
        assert time.monotonic() - began < 2
        assert lights_of(page.text)["valkey"]["word"] == "Healthy"
    finally:
        worker.join(timeout=10)
    assert not worker.is_alive()
    light = lights_of(client.get("/").text)["qdrant"]
    assert (light["word"], light["reason"]) == ("Down", "qdrant: no answer within 4 s")


def test_a_source_that_omits_a_light_marks_it_red(home):
    client, collector, _, fakes = home
    fakes["event-router"].answer = {}
    run_round(collector)
    light = lights_of(client.get("/").text)["event-router"]
    assert light["word"] == "Down"
    assert light["reason"] == "event-router: the source event-router reported nothing for it"
    fakes["event-router"].answer = {"event-router": Result("purple", "event-router: ok")}
    run_round(collector)
    lights = lights_of(client.get("/").text)
    assert (lights["event-router"]["word"], lights["event-router"]["reason"]) == (
        "Down", "event-router: the source event-router reported an unknown state")
    assert lights["valkey"]["word"] == "Healthy"


def test_lights_outside_the_stack_do_not_set_the_bar(home):
    # An install without the optional Code Hardener (its light grey, "Not installed"), or with
    # it down (red), is a healthy stack: the bar's dot and count are the stack's alone. The
    # light is still shown, with its own state. (An amber Ollama is felt through memory, a stack
    # light that follows it: test_bphome_health.py. Every tool that is not installed:
    # test_bphome_not_installed.py.)
    client, collector, _, fakes = home
    # As Code Hardener's own source, this fake may say "not installed" (collector.ABSENT).
    collector.sources = [Source(s.key, s.lights, s.fn, s.cap, decides_presence=True)
                         if s.key == "codehardener" else s for s in collector.sources]
    for state, reason in (("absent", "codehardener: not installed: there is no read key"),
                          ("red", "codehardener: GET /health answered HTTP 502")):
        fakes["codehardener"].answer = {"codehardener": Result(state, reason)}
        run_round(collector)
        page = client.get("/").text
        assert f"{len(STACK)} of {len(STACK)} healthy" in page, state
        assert '<p class="health" data-state="green">' in page, state
        assert lights_of(page)["codehardener"]["state"] == state


def test_amber_reads_degraded(home):
    client, collector, _, fakes = home
    fakes["valkey"].answer = {"valkey": Result("amber", "valkey: degraded: slow")}
    run_round(collector)
    page = client.get("/").text
    assert lights_of(page)["valkey"]["word"] == "Degraded"
    assert f"{len(STACK) - 1} of {len(STACK)} healthy" in page   # valkey amber


# --- /healthz and /healthz/home (call 9; Milestone 3, slice S1) ---------------------------


def test_healthz_is_the_whole_stack_and_healthz_home_is_the_home_app(home):
    """/healthz/home is what /healthz/front was while Caddy and the home app shared a
    container: 200 while the home app answers and its collector runs. bphome's own check
    and its gateway's relay probe ask it; Caddy answers /healthz/front itself now, so the
    app has no such route."""
    client, collector, clock, fakes = home
    # Before the first round: nothing is known, so the stack is not green.
    r = client.get("/healthz")
    assert r.status_code == 503
    assert r.text.splitlines()[0] == "healthz: 0 of 22 services healthy; not healthy: " + \
        ", ".join(STACK_LIGHTS)
    collector.round_started_at = clock.t
    assert client.get("/healthz/home").status_code == 200
    assert client.get("/healthz/front").status_code == 404
    run_round(collector)
    r = client.get("/healthz")
    assert (r.status_code, r.text) == (200, "healthz: ok: 22 of 22 services healthy\n")
    assert r.headers["content-type"].startswith("text/plain")
    fakes["valkey"].answer = {"valkey": Result("red", "valkey: PING did not answer PONG")}
    fakes["event-router"].answer = {"event-router": Result(
        "red", "event-router: not running: exited with code 1; restarted 3 times; next start in 8 s")}
    # Degraded-but-up is reported green with the degraded text (shared-allocations, until
    # Task 3.5), so it counts as healthy here.
    fakes["metrics-engine"].answer = {"metrics-engine": Result(
        "green", "metrics-engine: degraded: version 1.3.0 serves its outcomes but cannot pull "
                 "events: event-router is not reachable")}
    run_round(collector)
    r = client.get("/healthz")
    assert r.status_code == 503
    # One line, names only (Milestone 3 spec, open call 10): the route is open, so the
    # reasons stay on the System page.
    assert r.text == "healthz: 20 of 22 services healthy; not healthy: valkey, event-router\n"
    assert "PING did not answer PONG" in htmllib.unescape(client.get("/system").text)
    # The home app's own check does not follow the other services...
    own = client.get("/healthz/home")
    assert own.status_code == 200, own.text
    assert own.text == ("bphome: ok: the home app answers; the collector started a round "
                        "0 s ago\n")
    assert client.head("/healthz/home").status_code == 200
    # ...but it does follow the collector: a stalled collector fails it.
    clock.t += 31
    own = client.get("/healthz/home")
    assert own.status_code == 503
    assert own.text == "bphome: the collector has not started a round for 31 s\n"


def test_healthz_is_not_200_until_first_start_is_complete(home):
    """Plan Revision 8, step A: with every container green, /healthz is still 503 while the
    first-start light is red, and names it first."""
    client, collector, _, fakes = home
    fakes["first-start"].answer = {"first-start": Result(
        "red", "first-start: not complete: 1 of 2 store steps done; not done: "
               "qdrant-health-collection")}
    run_round(collector)
    r = client.get("/healthz")
    assert r.status_code == 503
    assert r.text == "healthz: 21 of 22 services healthy; not healthy: first-start\n"
    light = lights_of(client.get("/system").text)["first-start"]
    assert (light["state"], light["word"]) == ("red", "Down"), light
    assert f"Fix: {lights_module.BY_NAME['first-start'].fix}" in htmllib.unescape(light["body"])


def test_healthz_is_not_200_while_memory_s_setup_is_incomplete(home):
    """Task 2.2, M7: memory's own check runs the initialiser's --check for both stores, so a
    memory started by hand after a killed memory-setup is red with the check's reason (through
    its gateway's verdict), and /healthz is not 200, though every other light is green. Since
    the merge of Milestone 3, /healthz names memory and the reason is on the System page."""
    client, collector, _, fakes = home
    reason = ("memory: memory-setup has not completed: qdrant: missing collection episodes")
    fakes["memory"].answer = {"memory": Result("red", reason)}
    run_round(collector)
    r = client.get("/healthz")
    assert r.status_code == 503
    assert r.text == "healthz: 21 of 22 services healthy; not healthy: memory\n"
    assert reason not in r.text
    light = lights_of(client.get("/system").text)["memory"]
    assert (light["state"], light["word"], light["reason"]) == ("red", "Down", reason), light
    assert "Fix: Run docker compose logs memory-setup" in htmllib.unescape(light["body"])
    fakes["memory"].answer = {"memory": Result("green", "memory: ok: ...")}
    run_round(collector)
    assert client.get("/healthz").status_code == 200


def test_healthz_home_fails_before_the_collector_runs(home):
    client, _, _, _ = home
    r = client.get("/healthz/home")
    assert (r.status_code, r.text) == (503, "bphome: the collector has not started\n")


class EndsAtOnce(Collector):
    async def run_forever(self) -> None:
        await self.run_round()


def test_healthz_home_fails_when_the_collector_task_ends(secrets_dir):
    clock = Clock()
    fakes = fake_sources()
    collector = EndsAtOnce([Source(k, f.lights, f) for k, f in fakes.items()],
                           SecretStore(secrets_dir), clock=clock)
    with TestClient(home_app.create_app(collector, clock=clock)) as client:
        deadline = time.monotonic() + 10
        while collector.round_started_at is None and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.2)
        r = client.get("/healthz/home")
        assert (r.status_code, r.text) == (503, "bphome: the collector stopped\n")
        assert client.get("/healthz").status_code == 200


def test_head_never_carries_a_body():
    """ReadOnly drops the body of a HEAD response itself, whatever the app sends (the
    test client and uvicorn would also drop it; this does not rely on them)."""
    sent = []

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-length", b"5")]})
        await send({"type": "http.response.body", "body": b"hello"})

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    for method, body in (("HEAD", b""), ("GET", b"hello")):
        sent.clear()
        asyncio.run(home_app.ReadOnly(app)({"type": "http", "method": method, "path": "/"},
                                          receive, send))
        assert sent[1]["body"] == body, method
        assert (b"cache-control", b"no-store") in sent[0]["headers"], method


# --- read-only (call 11) --------------------------------------------------------------------


def test_home_is_read_only(home):
    client, collector, _, _ = home
    run_round(collector)
    collector.round_started_at = collector.clock()
    # Task 5.2 adds /approvals/events, the approvals list as server-sent events.
    assert set(home_app.ROUTES) == {"/", "/system", "/healthz", "/healthz/home",
                                    "/approvals/events", *(path for path, _ in home_app.NAV)}
    # What Caddy sends (tests/unit/test_front_routes.py): every route but the app's own
    # check, which is asked only inside bphome's container.
    assert home_app.HEALTH_ROUTE == "/healthz/home"
    assert set(home_app.FRONT_ROUTES) == set(home_app.ROUTES) - {"/healthz/home"}
    for path in (*home_app.ROUTES, "/no-such-page", "/static/x.css"):
        for method in WRITE_METHODS:
            r = client.request(method, path)
            assert r.status_code == 405, (method, path, r.status_code)
            assert r.headers["allow"] == "GET, HEAD", (method, path)
            assert "set-cookie" not in r.headers
    for path in home_app.ROUTES:
        get = client.get(path)
        head = client.head(path)
        assert get.status_code in (200, 503) and head.status_code == get.status_code, path
        assert get.content and head.content == b"", path
        assert "set-cookie" not in get.headers and "set-cookie" not in head.headers, path
        assert get.headers["cache-control"] == "no-store", path
    # Task 3.2 (spec 2.2 b): a form post is taken on exactly these paths, by the exact
    # path; every other method there, and a post on any other spelling, is still 405.
    # Task 5.2 adds the fourth, an approval or a denial, POST only like /logout; the PRD page
    # adds two (tests/unit/test_bphome_prd_page.py) and the Design page three
    # (tests/unit/test_bphome_design_page.py).
    assert home_app.FORM_METHODS == {"/setup": ("GET", "HEAD", "POST"),
                                     "/login": ("GET", "HEAD", "POST"), "/logout": ("POST",),
                                     "/approvals/decide": ("POST",),
                                     "/prd/save": ("POST",), "/prd/approve": ("POST",),
                                     "/design/save": ("POST",), "/design/images": ("POST",),
                                     "/design/decide": ("POST",),
                                     "/codehardener/scan": ("GET", "HEAD", "POST")}
    for path, allowed in home_app.FORM_METHODS.items():
        for method in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            r = client.request(method, path)
            if method in allowed:
                assert r.status_code != 405 or path == "/setup", (method, path)
            else:
                assert r.status_code == 405, (method, path, r.status_code)
                assert r.headers["allow"] == ", ".join(allowed), (method, path)
    for path in ("/LOGIN", "/Login", "/login/", "//login", "/login/x", "/SETUP", "/setup/",
                 "/LOGOUT", "/logout/", "/", "/system", "/auth/check", "/approvals",
                 "/approvals/events", "/APPROVALS/DECIDE", "/approvals/decide/"):
        r = client.post(path)
        assert (r.status_code, r.headers["allow"]) == (405, "GET, HEAD"), path
    # No API documentation, no schema.
    for path in ("/docs/", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
        assert client.get(path).status_code == 404, path
    # /docs is this app's frame page (W12): the portal itself is the front door's /docs/*.
    assert '<iframe class="component" src="/docs/"' in client.get("/docs").text


THEME_SCRIPT = '<script src="/static/theme.js"></script>'
# Task 5.2: the pages that show the approvals list keep it live with their own script file.
APPROVALS_SCRIPT = '<script src="/static/approvals.js" defer></script>'
LIVE_LIST_PAGES = ("/", "/approvals")
# The Project page's own script file: the keyboard for its progress chart.
PROJECT_SCRIPT = '<script src="/static/project.js" defer></script>'
THEME_BUTTON = '<button type="button" id="theme" class="theme" hidden>'
# Task 3.2: the one form on a signed-in page is the sign-out control in the rail, with its
# token and its button; nothing else posts.
SIGN_OUT_FORM = '<form method="post" action="/logout" class="signout">'
SIGN_OUT_BUTTON = '<button type="submit" class="theme">'
CSRF_FIELD = r'<input type="hidden" name="csrf" value="[A-Za-z0-9_-]{43}">'
# M4 slice S9: the Terminal page's own files and its one button. Since the owner's ruling W2
# its one script is terminal.js, an ES module that imports ghostty-web from /static/ghostty/.
TERMINAL_SCRIPTS = ['<script type="module" src="/static/terminal.js"></script>']
TERMINAL_BUTTON = '<button type="button" class="action" id="terminal-reconnect">'


def test_pages_have_no_inline_script_style_form_or_action(home):
    """The strict content security policy (Revision 6, call 12) allows no inline script or
    style. The one script is the theme file; the buttons are the theme switch (call 21) and
    sign-out, whose form is the only form (Task 3.2); call 22: no other action button, no
    search box, no version line but the System view's, beside each light
    (tests/unit/test_bphome_versions.py)."""
    client, collector, _, _ = home
    run_round(collector)
    for path in home_app.ROUTES:
        if path.startswith("/healthz") or path == home_app.EVENTS_PATH:
            continue  # not pages (the event stream is text/event-stream: test_bphome_approvals)
        html = client.get(path).text
        lower = html.lower()
        # The overview and Approvals (Task 5.2) add the live list's script; the Terminal page
        # (M4 slice S9) adds its own module script, which imports ghostty-web, each a file of
        # this app's /static, and its Reconnect button.
        scripts = [THEME_SCRIPT, APPROVALS_SCRIPT] if path in LIVE_LIST_PAGES else [THEME_SCRIPT]
        if path == home_app.TERMINAL_PATH:
            scripts += TERMINAL_SCRIPTS
        if path == home_app.PROJECT_PATH:
            scripts.append(PROJECT_SCRIPT)
        assert re.findall(r"<script\b[^>]*>.*?</script\b[^>]*>", html, re.S | re.I) == scripts, path
        assert html.index(THEME_SCRIPT) < html.index("</head>"), path
        assert "<style" not in lower, path
        assert not re.search(r"\sstyle\s*=", lower), path
        assert not re.search(r"\son[a-z]+\s*=", lower), path
        buttons = [SIGN_OUT_BUTTON, THEME_BUTTON]
        if path == home_app.TERMINAL_PATH:
            buttons.append(TERMINAL_BUTTON)
        assert re.findall(r"<button\b[^>]*>", html) == buttons, path
        assert re.findall(r"<form\b[^>]*>", html) == [SIGN_OUT_FORM], path
        inputs = re.findall(r"<input\b[^>]*>", html)
        assert len(inputs) == 1 and re.fullmatch(CSRF_FIELD, inputs[0]), (path, inputs)
        assert f"{SIGN_OUT_FORM}{inputs[0]}{SIGN_OUT_BUTTON}Sign out</button></form>" in html
        assert '<link rel="stylesheet" href="/static/bphome.css">' in html, path
        # W12: the three frame pages hold exactly one iframe, their component (FRAMES).
        tags = ("<textarea", "<select", "<object", "<embed", "<base") + (
            () if path in home_app.FRAMES else ("<iframe",))
        for tag in tags:
            assert tag not in lower, (path, tag)
        if path in home_app.FRAMES:
            assert re.findall(r"<iframe\b[^>]*>", html) == [
                f"<iframe class=\"component\" src=\"{home_app.FRAMES[path]}\" title=\"{dict(home_app.NAV)[path]}\" "
                "referrerpolicy=\"same-origin\">"], path
        # The PRD and the Design page speak of a document's versions, and System of the services'.
        assert "version" not in lower or path in ("/system", home_app.PRD_PATH,
                                                  home_app.DESIGN_PATH), path
        assert "<!doctype html>" in lower and '<html lang="en">' in lower
        # Every navigation entry is a link to its own path on this origin.
        for nav_path, label in home_app.NAV:
            assert f'<a href="{nav_path}"' in html, (path, nav_path)
            assert f">{label}</a>" in html


def test_every_other_panel_tells_the_truth(home):
    """Revision 6, call 18: no view says "not installed"; the band (Task 1.8) says no run is
    in /work; no panel holds sample data. Code hardener is live (the owner's ruling,
    2026-11-30; tests/unit/test_bphome_codehardener.py): before its summary is read it says
    so."""
    client, collector, _, _ = home
    run_round(collector)
    page = client.get("/").text
    panels = dict(re.findall(r'<section class="panel(?: [a-z0-9 -]+)?" data-panel="([a-z-]+)"'
                             r'[^>]*>(.*?)</section>', page, re.S))
    assert set(panels) == {"project", "needs-you", "activity", "memory", "codehardener",
                           "agentxdr", "compliance", "docs", "authz", "economics", "system"}
    # DEC-17, option (a): Agent authorization is live, the broker's own light in full (like
    # Documentation and Compliance), and Open is the broker's read-only console through the
    # front door, the one Open link that is not this app's page.
    assert home_app.LIVE_PANELS["authz"] == "authz-broker"
    assert [p for p in home_app.PANELS if p[0] == "authz"] == [
        ("authz", "Agent authorization", None, home_app.AUTHZ_GAP, "c4")]
    assert '<a class="open" href="/authz/console/" aria-label="Open Agent authorization">' \
        in panels["authz"]
    assert home_app.AUTHZ_GAP in htmllib.unescape(panels["authz"])
    assert "authz-broker-admin" in home_app.AUTHZ_GAP
    # The security review (G4): the browser gets the auditor-only console token, never the
    # owner's operator token.
    assert "docker compose exec -T authz-broker /opt/bp/lib/secret authz-broker console-token" \
        in home_app.AUTHZ_GAP
    assert "console token" in home_app.AUTHZ_GAP and "operator" not in home_app.AUTHZ_GAP
    assert re.search(r'<span class="dot" data-state="[a-z]+" aria-hidden="true"></span>'
                     r'<h2>Agent authorization</h2>', panels["authz"])
    assert "sample data" not in panels["authz"]
    assert '<span class="word" data-state="empty">No run yet</span>' in panels["project"]
    assert home_app.BAND_EMPTY in panels["project"]
    # The Documentation and Compliance panels and views are live (test_bphome_docs.py,
    # test_bphome_compliance.py); Needs you is live since Task 5.2. Memory is part of this
    # build: this app has no reader for it, and its panel says that, never "not installed"
    # (test_bphome_memory.py). Activity and Economics show what is recorded
    # (test_bphome_activity.py, test_bphome_economics.py): here, nothing yet.
    assert '<span class="word" data-state="none">Not read by this page</span>' \
        in panels["memory"]
    assert '<span class="word" data-state="checking">Checking</span>' in panels["codehardener"]
    assert "sample data" not in panels["codehardener"]
    # AgentXDR's panel (tests/unit/test_bphome_agentxdr.py) is live the same way.
    assert '<span class="word" data-state="checking">Checking</span>' in panels["agentxdr"]
    assert "sample data" not in panels["agentxdr"]
    assert '<span class="word" data-state="none">Nothing yet</span>' in panels["activity"]
    assert '<span class="word" data-state="checking">Checking</span>' in panels["economics"]
    assert "Not installed in this build" not in page
    # Task 5.2: governance approvals are part of this build. With none waiting the panel
    # says so; tests/unit/test_bphome_approvals.py has the list itself.
    assert '<span class="word" data-state="empty">Nothing waits on you</span>' \
        in panels["needs-you"]
    # Every navigation entry opens a page: built (the Terminal, M4 slice S9:
    # tests/unit/test_workspace_terminal.py; Approvals, Task 5.2:
    # tests/unit/test_bphome_approvals.py), a component's own pages in the frame (W12), or Code hardener's own summary
    # (tests/unit/test_bphome_codehardener.py), or the PRD tool
    # (tests/unit/test_bphome_prd_page.py), or the Design tool
    # (tests/unit/test_bphome_design_page.py). None is a placeholder; none says "not installed".
    assert {path for path, _ in home_app.NAV} == {
        "/", "/system", home_app.TERMINAL_PATH, "/approvals", "/project", *home_app.FRAMES,
        home_app.CODEHARDENER_PATH, home_app.ECONOMICS_PATH, home_app.PRD_PATH,
        home_app.DESIGN_PATH}
    for path, label in home_app.NAV:
        view = client.get(path)
        assert view.status_code == 200, path
        assert "Not installed in this build" not in view.text, path
        assert f"<h1>{label}</h1>" in view.text, path
    # No number on the page but the health count and the lights' own times.
    assert "sample data" not in page
    text = htmllib.unescape(re.sub(r"<[^>]+>", " ", page))
    numbers = set(re.findall(r"\b\d+\b", text))
    allowed = {str(len(STACK))} | set(re.findall(r"\d+", " ".join(
        home_app.when(collector.entries[n].checked_at) for n in NAMES)))
    assert numbers <= allowed | {"0"}, numbers - allowed


# form-action is 'self' since Task 3.2 (spec D14): the sign-in, setup and sign-out forms post
# to this origin; a form that posts anywhere else is still blocked by the browser.
CSP = "default-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'"
PAGE_CSP = {"/terminal": "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; "
                         "frame-ancestors 'self'; base-uri 'none'; form-action 'self'",
            # An uploaded image, opened by itself, may load and run nothing.
            "/design/image": "default-src 'none'; frame-ancestors 'none'; sandbox"}


def test_every_response_carries_the_strict_csp(home):
    """Revision 6, call 12: the policy on every bphome response, whatever the status. One
    exact path differs (M4 slice S9): the Terminal page, whose policy adds script-src 'self'
    'wasm-unsafe-eval' for ghostty-web's WebAssembly and nothing else (PAGE_CSP; the owner's
    ruling W2; docs/base-images.md, "The Terminal page's policy")."""
    client, collector, _, _ = home
    run_round(collector)
    seen = 0
    for path in (*home_app.ROUTES, "/static/bphome.css", "/static/theme.js", "/nowhere",
                 "/static/nothing.css", "/login", "/logout", "/setup", "/auth/check"):
        for method in ("GET", "HEAD", "POST"):
            r = client.request(method, path)
            # The page's own policy is the page's: a refusal (POST, 405) keeps the strict one.
            want = PAGE_CSP.get(path, CSP) if method in ("GET", "HEAD") else CSP
            assert r.headers.get("content-security-policy") == want, (method, path, r.status_code)
            assert r.headers["x-content-type-options"] == "nosniff", (method, path)
            # same-origin, never no-referrer: under no-referrer a browser posts a form
            # with "Origin: null", which the CSRF check refuses (docs/m3-test-rules.md).
            assert r.headers["referrer-policy"] == "same-origin", (method, path)
            assert r.headers["cache-control"] == "no-store", (method, path)
            seen += 1
    assert seen == 3 * (len(home_app.ROUTES) + 8)


def test_static_files_are_served_read_only(home):
    client, _, _, _ = home
    css = client.get("/static/bphome.css")
    assert css.status_code == 200 and css.headers["content-type"].startswith("text/css")
    assert css.text == (REPO_ROOT / "home" / "bphome" / "static" / "bphome.css").read_text()
    js = client.get("/static/theme.js")
    assert js.status_code == 200 and js.headers["content-type"].startswith("text/javascript")
    head = client.head("/static/theme.js")
    assert head.status_code == 200 and head.content == b""
    for path in ("/static/", "/static", "/static/../app.py", "/static/%2e%2e/app.py",
                 "/static/fonts/", "/static/nothing.woff2", "/static/templates/base.html"):
        assert client.get(path).status_code == 404, path
    assert client.post("/static/bphome.css").status_code == 405


def test_the_page_speaks_to_an_owner_not_to_the_plan(home):
    """No user-facing line cites the build plan (tasks, milestones, revisions)."""
    client, collector, clock, fakes = home
    plan = re.compile(r"\b(?:Task|Milestone|Revision|Slice)\s*\d|\bplan\b", re.I)
    lines = [spec.fix for spec in LIGHTS] + [probes.POSTGRES_ROLE_FIX, probes.QDRANT_FIX,
                                             home_app.STALE_FIX]
    lines += [spec.label for spec in LIGHTS]
    lines += [line for _, _, _, line, _ in home_app.PANELS]
    for line in lines:
        assert not plan.search(line), line
        assert line[0].isupper(), line
    for answer in (None, ConnectionRefusedError(111, "refused"), "stale"):
        if answer == "stale":
            clock.t += 31
        else:
            for fake in fakes.values():
                if answer is not None:
                    fake.answer = answer
            run_round(collector)
        for path in home_app.ROUTES:
            text = htmllib.unescape(re.sub(r"<[^>]+>", " ", client.get(path).text))
            assert not plan.search(text), (path, plan.search(text).group(0))
    assert home_app.STALE_FIX in htmllib.unescape(client.get("/system").text)


def test_reasons_are_escaped(home):
    client, collector, _, fakes = home
    fakes["valkey"].answer = {"valkey": Result("red", 'valkey: <script>alert("x")</script> & co')}
    run_round(collector)
    page = client.get("/").text
    assert "<script>" not in page
    assert "valkey: &lt;script&gt;alert(&#34;x&#34;)&lt;/script&gt; &amp; co" in page


# --- secrets (Revision 4, Revision 6 call 1) ---------------------------------------------


def test_reason_has_no_secret(home, secrets_dir):
    """A source error that carries a secret, its URL-encoded form or a URL with
    credentials never reaches the page or /healthz."""
    client, collector, _, fakes = home
    pg, vk, qd = (secrets_dir / n for n in ("postgres-bp-health", "valkey-health", "qdrant-token"))
    pg_value, vk_value, qd_value = pg.read_text(), vk.read_text(), qd.read_text()
    fakes["postgres"].answer = RuntimeError(f"login as bp_health with {pg_value} failed")
    fakes["valkey"].answer = {"valkey": Result(
        "red", f"valkey: redis://health:{urllib.parse.quote(vk_value + '/x')}@valkey:6379 refused")}
    fakes["qdrant"].answer = OSError(f"api-key {qd_value[:30]}{qd_value[30:]} rejected; "
                                     f"Bearer {urllib.parse.quote_plus(qd_value)}")
    run_round(collector)
    page = client.get("/").text
    health = client.get("/healthz").text
    for value in (pg_value, vk_value, qd_value):
        for form in (value, urllib.parse.quote(value), urllib.parse.quote_plus(value),
                     value[:16], value[-16:]):
            assert form not in page and form not in health, "a credential form reached a response"
    lights = lights_of(page)
    assert lights["postgres"]["reason"] == "postgres: not reachable: login as bp_health with " \
                                           "[redacted] failed"
    assert "redis://[redacted]@valkey:6379" in lights["valkey"]["reason"]
    assert lights["qdrant"]["reason"].count("[redacted]") == 2


def test_sanitize_rules():
    values = ["s3cr3t-value-EXAMPLE-0123456789"]
    assert sanitize("x s3cr3t-value-EXAMPLE-0123456789 y", values) == "x [redacted] y"
    assert sanitize("https://u:p@host/x", []) == "https://[redacted]@host/x"
    assert sanitize("line one\nline two\x1b[0m", []) == "line one line two [0m"
    assert len(sanitize("a" * 1000, [])) == 240
    # A value the store cannot redact on its own: too short to be a credential is
    # still redacted when it is a loaded value.
    assert sanitize("pw=abc", ["abc"]) == "pw=[redacted]"
    odd = "a/b+c=d e&f"
    for form in (urllib.parse.quote(odd, safe=""), urllib.parse.quote(odd),
                 urllib.parse.quote_plus(odd)):
        assert sanitize(f"x {form} y", [odd]) == "x [redacted] y", form


# The rule for a user name and password in an address, written plainly: right, but slow on a
# long text. sanitize() must give the same text.
PLAIN_USERINFO = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)[^\s@/?#]*(?:[/?#][^\s@]*)?@")


def test_sanitize_hides_all_that_the_plain_rule_hides(monkeypatch):
    monkeypatch.setattr("bphome.sanitize.MAX_LEN", 10**6)
    parts = ["a", "Z", "9", "+", ".", "-", ":", "/", "//", "://", "a://", "9a+://", "@", "@", "?",
             "#", " ", "\t", "\u00a0", "\u2028", "\u00e9", "%40", "[", "u:p", "https://u:p@h/x"]
    pick = random.Random(108)
    hidden = 0
    for _ in range(20000):
        text = "".join(pick.choice(parts) for _ in range(pick.randrange(1, 16)))
        plain = PLAIN_USERINFO.sub(lambda m: f"{m[1]}[redacted]@", text)
        hidden += plain != text
        assert sanitize(text, []) == " ".join(plain.split()), repr(text)
    assert hidden > 2000


@pytest.mark.parametrize("part", ["a", "9", "a://", "a://b/", "://", "a@", "a://b@"])
def test_sanitize_is_quick_on_the_longest_answer(part):
    """A gateway's reason can fill a whole answer, and every other page waits meanwhile."""
    text = (part * probes.MAX_RESPONSE)[:probes.MAX_RESPONSE]
    began = time.process_time()
    sanitize(text, [])
    assert time.process_time() - began < 0.5


def test_no_service_token_in_browser(home, secrets_dir):
    """Every value under /secrets/bphome: in no response body or header of any route,
    in any light state."""
    client, collector, clock, fakes = home
    values = secret_values(secrets_dir)
    for answer in (None, ConnectionRefusedError(111, "refused")):
        for fake in fakes.values():
            if answer is not None:
                fake.answer = answer
        run_round(collector)
        collector.round_started_at = clock.t
        for path in (*home_app.ROUTES, "/nope"):
            for method in ("GET", "HEAD", "POST"):
                r = client.request(method, path)
                blob = r.text + json.dumps(dict(r.headers))
                for value in values:
                    assert value not in blob, (path, method)
                    assert value[:16] not in blob, (path, method)


def test_secret_store_reads_only_regular_files(secrets_dir, tmp_path):
    store = SecretStore(secrets_dir)
    assert store.read("valkey-health") == (secrets_dir / "valkey-health").read_text()
    (tmp_path / "elsewhere").write_text("EXAMPLE-not-a-bphome-secret-value")
    (secrets_dir / "linked").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(probes.ProbeError, match="cannot read the credential linked"):
        store.read("linked")
    (secrets_dir / "empty").write_text("\n")
    (secrets_dir / "empty").chmod(0o640)  # the reader's rule (review 4)
    with pytest.raises(probes.ProbeError, match="the credential empty is empty"):
        store.read("empty")
    with pytest.raises(probes.ProbeError, match="cannot read the credential absent"):
        store.read("absent")
    (secrets_dir / "folder").mkdir()
    with pytest.raises(probes.ProbeError, match="credential folder: not a regular file"):
        store.read("folder")
    (secrets_dir / "huge").write_text("x" * 9000)
    (secrets_dir / "huge").chmod(0o640)  # the reader's rule (review 4)
    with pytest.raises(probes.ProbeError, match="credential huge: larger than 8192 bytes"):
        store.read("huge")
    (secrets_dir / "accented").write_bytes(b"caf\xc3\xa9-EXAMPLE")
    (secrets_dir / "accented").chmod(0o640)  # the reader's rule (review 4)
    with pytest.raises(probes.ProbeError, match="credential accented: not ASCII"):
        store.read("accented")
    for bad in ("../valkey-health", ".hidden", ""):
        with pytest.raises(probes.ProbeError, match="not a plain file name"):
            store.read(bad)
    # Every readable value is one to redact; the link is not followed, and what
    # cannot be read is skipped.
    assert sorted(store.values()) == sorted(
        [(secrets_dir / n).read_text() for n in ("postgres-bp-health", "valkey-health",
                                                 "qdrant-token")])


# --- probes against fake servers --------------------------------------------------------


class FakeServer:
    """A TCP server on loopback that answers each connection with ``reply(data)``."""

    def __init__(self, reply):
        self.reply = reply
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.received: list[bytes] = []
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(10)
                data = b""
                try:
                    while b"\r\n\r\n" not in data and not data.endswith(b"PING\r\n"):
                        chunk = conn.recv(4096)
                        if not chunk:
                            break
                        data += chunk
                    self.received.append(data)
                    answer = self.reply(data)
                    if answer is None:
                        time.sleep(6)
                    else:
                        conn.sendall(answer)
                except OSError:
                    pass

    def close(self):
        self.sock.close()


def http(status: int, body: str, reason: str = "OK") -> bytes:
    data = body.encode()
    return (f"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n").encode() + data


def collect(source: Source, store: SecretStore) -> dict[str, Result]:
    collector = Collector([source], store, clock=Clock())
    asyncio.run(collector.run_round())
    return {n: collector.entries[n] for n in source.lights}


def test_valkey_probe(secrets_dir):
    store = SecretStore(secrets_dir)
    ok = FakeServer(lambda data: b"+OK\r\n+PONG\r\n")
    refused = FakeServer(lambda data: b"-WRONGPASS invalid username-password pair\r\n")
    silent = FakeServer(lambda data: None)
    noperm = FakeServer(lambda data: b"+OK\r\n-NOPERM this user has no permissions to run "
                                     b"the 'ping' command\r\n")
    odd = FakeServer(lambda data: b"+OK\r\n:1\r\n")
    notok = FakeServer(lambda data: b"+QUEUED\r\n+PONG\r\n")
    try:
        r = collect(probes.valkey_source(store, "127.0.0.1", ok.port), store)["valkey"]
        assert (r.state, r.reason) == ("green", "valkey: ok: the probe user health got PONG")
        sent = ok.received[0]
        assert sent.startswith(b"*3\r\n$4\r\nAUTH\r\n$6\r\nhealth\r\n")
        assert sent.endswith(b"*1\r\n$4\r\nPING\r\n")
        r = collect(probes.valkey_source(store, "127.0.0.1", refused.port), store)["valkey"]
        assert (r.state, r.reason) == ("red", "valkey: the probe user health was refused: "
                                              "WRONGPASS invalid username-password pair")
        r = collect(probes.valkey_source(store, "127.0.0.1", silent.port), store)["valkey"]
        assert (r.state, r.reason) == ("red", "valkey: no answer within 4 s")
        r = collect(probes.valkey_source(store, "127.0.0.1", noperm.port), store)["valkey"]
        assert (r.state, r.reason) == ("red", "valkey: PING was refused: NOPERM this user has no "
                                              "permissions to run the 'ping' command")
        r = collect(probes.valkey_source(store, "127.0.0.1", odd.port), store)["valkey"]
        assert (r.state, r.reason) == ("red", "valkey: PING did not answer PONG")
        r = collect(probes.valkey_source(store, "127.0.0.1", notok.port), store)["valkey"]
        assert (r.state, r.reason) == ("red", "valkey: AUTH did not answer OK")
    finally:
        for s in (ok, refused, silent, noperm, odd, notok):
            s.close()


def test_qdrant_probe(secrets_dir):
    """Task 2.1, spec call 9: the light reads the collection first start creates,
    GET /collections/bp_health with the read-only token (scoped to that collection)."""
    store = SecretStore(secrets_dir)
    token = (secrets_dir / "qdrant-token").read_text()
    ok = FakeServer(lambda d: http(200, '{"result":{"status":"green","points_count":0,'
                                        '"config":{}},"status":"ok"}'))
    missing = FakeServer(lambda d: http(404, '{"status":{"error":"Not found: Collection '
                                             '`bp_health` doesn\'t exist!"}}', "Not Found"))
    refused = FakeServer(lambda d: http(403, "InvalidSignature", "Forbidden"))
    junk = FakeServer(lambda d: http(200, "not json"))
    notdict = FakeServer(lambda d: http(200, '{"result":["bp_health"]}'))
    broken = FakeServer(lambda d: http(500, "panic", "Internal Server Error"))
    try:
        r = collect(probes.qdrant_source(store, "127.0.0.1", ok.port), store)["qdrant"]
        assert (r.state, r.reason, r.fix) == (
            "green", "qdrant: ok: the read-only token reads the bp_health collection", None)
        request = ok.received[0].decode()
        assert request.startswith("GET /collections/bp_health HTTP/1.0\r\n")
        assert f"\r\napi-key: {token}\r\n" in request
        r = collect(probes.qdrant_source(store, "127.0.0.1", missing.port), store)["qdrant"]
        assert (r.state, r.reason, r.fix) == (
            "red", "qdrant: the bp_health collection does not exist yet", probes.QDRANT_FIX)
        assert "docker compose --env-file images.lock up -d" in probes.QDRANT_FIX
        r = collect(probes.qdrant_source(store, "127.0.0.1", refused.port), store)["qdrant"]
        assert (r.state, r.reason) == ("red", "qdrant: the read-only token was refused: "
                                              "HTTP 403 InvalidSignature")
        for server in (junk, notdict):
            r = collect(probes.qdrant_source(store, "127.0.0.1", server.port), store)["qdrant"]
            assert (r.state, r.reason) == ("red", "qdrant: GET /collections/bp_health did not "
                                                  "answer the collection")
        r = collect(probes.qdrant_source(store, "127.0.0.1", broken.port), store)["qdrant"]
        assert (r.state, r.reason) == ("red", "qdrant: GET /collections/bp_health answered 500")
    finally:
        for s in (ok, missing, refused, junk, notdict, broken):
            s.close()


def gateway_report(*entries, error=None) -> str:
    body = {"schema": "bp-service-health/1",
            "services": [{"name": n, "state": s, "reason": r} for n, s, r in entries]}
    if error:
        body["error"] = error
    return json.dumps(body)


def test_gateway_probe_fills_one_light_per_service_container(secrets_dir):
    """Plan Revision 8, call 6: one gateway source per service container, named after it, on
    the container's own name and :8099. Its light is the gateway's one entry: the service's
    check, or, while the service is down, the gateway's red with the restart count and the
    last exit. An entry for another service, or none, is red; so is no answer."""
    store = SecretStore(secrets_dir)
    green = FakeServer(lambda d: http(200, gateway_report(
        ("event-router", "green", "event-router: ok: version 1.1.3"))))
    down = FakeServer(lambda d: http(503, gateway_report(
        ("event-router", "red", "event-router: not running: exited with code 1; restarted 2 "
                                "times; next start in 4 s")), "Service Unavailable"))
    amber = FakeServer(lambda d: http(503, gateway_report(
        ("event-router", "amber", "event-router: degraded")), "Service Unavailable"))
    empty = FakeServer(lambda d: http(503, gateway_report(error="BP_SERVICE is not set"),
                                      "Service Unavailable"))
    other = FakeServer(lambda d: http(200, gateway_report(
        ("event-router", "green", "event-router: ok")).replace("bp-service-health/1",
                                                               "bp-service-health/2")))
    wrong = FakeServer(lambda d: http(200, gateway_report(
        ("a2a-gateway", "green", "a2a-gateway: ok"))))
    try:
        source = probes.gateway_source(store, "event-router", "127.0.0.1", green.port)
        assert (source.key, source.lights) == ("event-router", ("event-router",))
        r = collect(source, store)
        assert {n: (x.state, x.reason) for n, x in r.items()} == {
            "event-router": ("green", "event-router: ok: version 1.1.3")}
        assert green.received[0].startswith(b"GET /healthz/services HTTP/1.0\r\n")
        r = collect(probes.gateway_source(store, "event-router", "127.0.0.1", down.port), store)
        assert {n: (x.state, x.reason) for n, x in r.items()} == {
            "event-router": ("red", "event-router: not running: exited with code 1; restarted 2 "
                                    "times; next start in 4 s")}
        r = collect(probes.gateway_source(store, "event-router", "127.0.0.1", amber.port), store)
        assert r["event-router"].state == "amber"
        r = collect(probes.gateway_source(store, "event-router", "127.0.0.1", empty.port), store)
        assert {n: (x.state, x.reason) for n, x in r.items()} == {
            "event-router": ("red", "event-router: BP_SERVICE is not set")}
        r = collect(probes.gateway_source(store, "event-router", "127.0.0.1", other.port), store)
        assert {n: (x.state, x.reason) for n, x in r.items()} == {
            "event-router": ("red", "event-router: GET /healthz/services did not answer the "
                                    "service list (HTTP 200)")}
        r = collect(probes.gateway_source(store, "event-router", "127.0.0.1", wrong.port), store)
        assert {n: (x.state, x.reason) for n, x in r.items()} == {
            "event-router": ("red", "event-router: the gateway reported no entry for it")}
        port = free_port()
        r = collect(probes.gateway_source(store, "event-router", "127.0.0.1", port), store)
        assert {n: x.reason for n, x in r.items()} == {
            "event-router": "event-router: not reachable: connection refused"}
    finally:
        for s in (green, down, amber, empty, other, wrong):
            s.close()


def test_every_service_light_reads_its_own_container():
    """The default sources ask each service container by its compose name on :8099, the one
    health port every gateway has (plan Revision 8, call 3). The home app's own light
    (Milestone 3, slice S1) is its own container's gateway, asked on loopback: that gateway
    lets in only front and loopback, and the app is neither front nor a peer of itself."""
    sources = {s.key: s for s in probes.default_sources(None, ProjectCache())}
    for spec in LIGHTS:
        if spec.name in probes.OWN_PROBES:
            continue
        host = "127.0.0.1" if spec.name == "bphome" else spec.name
        assert probes.gateway_target(spec.name) == (host, 8099), spec.name
        assert sources[spec.name].lights == (spec.name,)
    assert probes.SELF == "bphome" and "bphome" not in probes.OWN_PROBES
    # M4 slice S8: the exporter's container is a service container like the others (it runs
    # under stack-gateway), so its light is its gateway's verdict, not a probe of the app's own.
    # G6: markdown-for-agents runs its own release image, with no gateway: its own probe.
    assert set(probes.OWN_PROBES) == {"first-start", "postgres", "qdrant", "valkey", "front",
                                      "ollama", "codehardener", "agentxdr",
                                      "markdown-for-agents"}
    assert probes.gateway_target("project-state") == ("project-state", 8099)
    spec = next(s for s in LIGHTS if s.name == "project-state")
    assert (spec.label, spec.source, spec.stack) == ("Project state", "project-state", True)
    assert spec.fix == ("Run docker compose logs project-state to see why, then docker compose "
                        "up -d project-state")
    # M4 slice S9: "workspace" is the terminal's container again, and its light is its
    # gateway's verdict, named after it; its fix line names that container.
    assert probes.gateway_target("workspace") == ("workspace", 8099)
    spec = next(s for s in LIGHTS if s.name == "workspace")
    assert (spec.label, spec.source, spec.stack) == ("Terminal", "workspace", True)
    assert spec.fix == ("Run docker compose logs workspace to see why, then docker compose "
                        "up -d workspace")


def test_home_shows_bphome(home):
    """Milestone 3, slice S1 (plan Revision 8, call 10 e): the home app's own container has
    its light, "Dashboard", from its own gateway's verdict; the front light beside it is
    Caddy's alone. Each names its own container in its fix line, so neither sends the owner
    to the other's log."""
    client, collector, _, fakes = home
    ok = "bphome: ok: the home app answers; the collector started a round 2 s ago"
    fakes["bphome"].answer = {"bphome": Result("green", ok)}
    run_round(collector)
    for path in ("/", "/system"):
        page = client.get(path).text
        light = lights_of(page)["bphome"]
        assert (light["state"], light["word"], light["reason"]) == ("green", "Healthy", ok), path
        assert '<span class="name">Dashboard</span>' in light["body"], path
        order = re.findall(r'data-light="([a-z0-9-]+)"', page)
        # Task 3.5: the lights outside the stack, the user's Ollama and (the owner's ruling,
        # 2026-11-30) Code Hardener, then AgentXDR, come after them; M4 slice S9's Terminal
        # light just before.
        assert order[-6:] == ["bphome", "front", "workspace", "ollama", "codehardener",
                              "agentxdr"], path
    spec = lights_module.BY_NAME["bphome"]
    assert (spec.label, spec.source, spec.fix) == (
        "Dashboard", "bphome",
        "Run docker compose logs bphome to see why, then docker compose up -d bphome")
    front = lights_module.BY_NAME["front"]
    assert (front.label, front.source, front.fix) == (
        "Front door", "front",
        "Run docker compose logs front to see why, then docker compose up -d front")
    # A stale light means the collector, which runs in bphome, has stopped refreshing.
    assert home_app.STALE_FIX == ("This light has not been refreshed. Run docker compose logs "
                                  "bphome, then docker compose restart bphome")
    reason = "bphome: not running: exited with code 1; restarted 2 times; next start in 4 s"
    fakes["bphome"].answer = {"bphome": Result("red", reason)}
    run_round(collector)
    light = lights_of(client.get("/system").text)["bphome"]
    assert (light["state"], light["word"], light["reason"]) == ("red", "Down", reason)
    assert f"Fix: {spec.fix}" in htmllib.unescape(light["body"])


# --- the first-start light (plan Revision 8, step A; Revision 7, calls 5 to 7) ---------------


def store_step_names() -> list[str]:
    """The store steps the init image ships, named as the runner names them: the file name
    without NN- and .sh (images/init/rootfs/opt/bp/bin/init, run_stores)."""
    d = REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "lib" / "firststart-stores"
    return [re.fullmatch(r"\d\d-([a-z0-9][a-z0-9-]*)\.sh", p.name).group(1)
            for p in sorted(d.glob("[0-9][0-9]-*.sh"))]


def test_first_start_steps_are_the_init_image_s_store_steps():
    """The home app carries the names of the store steps its release's init image runs, so
    "complete" means complete for this image version: an image that adds a step reads red until
    first start has run that step."""
    assert list(probes.FIRSTSTART_STEPS) == store_step_names()
    # Task 2.2, M5: memory's step 30-memory-postgres is the third; v1.0.8 added step 40,
    # agent-economics' database, and Task 2.10 step 90, process-knowledge-mcp's collection.
    assert probes.FIRSTSTART_STEPS == ("postgres-health-role", "qdrant-health-collection",
                                       "memory-postgres", "economics-postgres",
                                       "process-knowledge-collection")
    assert probes.FIRSTSTART_MARKS == "/state/firststart"


def first_start(marks: Path, steps: tuple[str, ...] = ("alpha", "beta")) -> tuple[str, str]:
    source = probes.firststart_source(str(marks), steps)
    assert (source.key, source.lights) == ("first-start", ("first-start",))
    r = asyncio.run(source.fn())["first-start"]
    return r.state, r.reason


def test_first_start_light_reads_the_store_step_markers(tmp_path):
    """Green only when every store step has its marker, a regular file
    (/state/firststart/<name>.done, Revision 7 call 5). No marker directory (first start never
    ran), a missing marker (killed inside a step, or a step failed), a step the image added
    since the last first start, or a marker that is not a regular file: red, naming what is
    missing. A marker for a step the image no longer ships changes nothing."""
    marks = tmp_path / "firststart"
    assert first_start(marks) == (
        "red", "first-start: first start has not run: there is no marker directory")
    marks.mkdir()
    (marks / "log").write_text("2026-11-16T00:00:00Z alpha start\n")
    assert first_start(marks) == (
        "red", "first-start: not complete: 0 of 2 store steps done; not done: alpha, beta")
    (marks / "alpha.done").write_text("2026-11-16T00:00:01Z\n")
    (marks / ".beta.done.tmp.42").write_text("2026-11-16T00:00:02Z\n")
    assert first_start(marks) == (
        "red", "first-start: not complete: 1 of 2 store steps done; not done: beta")
    (marks / "beta.done").mkdir()
    assert first_start(marks)[0] == "red"
    (marks / "beta.done").rmdir()
    (marks / "beta.done").symlink_to(marks / "alpha.done")
    assert first_start(marks) == (
        "red", "first-start: not complete: 1 of 2 store steps done; not done: beta")
    (marks / "beta.done").unlink()
    (marks / "beta.done").write_text("2026-11-16T00:00:03Z\n")
    (marks / "retired-step.done").write_text("2026-11-16T00:00:04Z\n")
    assert first_start(marks) == ("green", "first-start: complete: 2 of 2 store steps done")
    # An upgrade whose image adds a store step: red until first start has run it.
    assert first_start(marks, ("alpha", "beta", "gamma")) == (
        "red", "first-start: not complete: 2 of 3 store steps done; not done: gamma")
    # A marker directory that is not a directory, or that this user cannot read.
    other = tmp_path / "not-a-dir"
    other.write_text("")
    assert first_start(other) == (
        "red", "first-start: the marker directory is not a directory")
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "alpha.done").write_text("x\n")
    locked.chmod(0o000)
    try:
        if os.access(locked, os.X_OK):
            pytest.skip("running as a user that ignores directory modes")
        assert first_start(locked) == (
            "red", "first-start: cannot read the markers: permission denied")
    finally:
        locked.chmod(0o755)


def test_default_first_start_source_reads_the_mounted_markers(tmp_path, monkeypatch):
    """The default source reads FIRSTSTART_MARKS (bphome's read-only mount of the state
    volume's firststart directory) for FIRSTSTART_STEPS, each read when the probe runs."""
    marks = tmp_path / "firststart"
    marks.mkdir()
    monkeypatch.setattr(probes, "FIRSTSTART_MARKS", str(marks))
    sources = {s.key: s for s in probes.default_sources(None, ProjectCache())}
    fn = sources["first-start"].fn
    assert asyncio.run(fn())["first-start"].state == "red"
    for name in probes.FIRSTSTART_STEPS:
        (marks / f"{name}.done").write_text("2026-11-16T00:00:00Z\n")
    # Four shipped steps: 10 and 20 (Task 2.1), 30 (Task 2.2), 90 (Task 2.10).
    assert asyncio.run(fn())["first-start"] == Result(
        "green", "first-start: complete: 5 of 5 store steps done")


def test_front_probe(secrets_dir):
    """Milestone 3, slice S1: the front light asks Caddy, in its own container, by its compose
    name: GET front:8080/healthz/front, which Caddy answers itself."""
    assert probes.FRONT_HEALTH == ("front", 8080)
    sources = {s.key: s for s in probes.default_sources(None, ProjectCache())}
    assert sources["front"].lights == ("front",)
    store = SecretStore(secrets_dir)
    ok = FakeServer(lambda d: http(200, "front: ok: caddy answers"))
    bad = FakeServer(lambda d: http(502, "", "Bad Gateway"))
    garbled = FakeServer(lambda d: b"HTTP/1.1 OK fine\r\n\r\nbody")
    banner = FakeServer(lambda d: b"SSH-2.0-OpenSSH_9.9\r\n")
    try:
        r = collect(probes.front_source(store, "127.0.0.1", ok.port), store)["front"]
        assert (r.state, r.reason) == ("green", "front: ok: caddy answers")
        assert ok.received[0].startswith(b"GET /healthz/front HTTP/1.0\r\n")
        r = collect(probes.front_source(store, "127.0.0.1", bad.port), store)["front"]
        assert (r.state, r.reason) == ("red", "front: GET /healthz/front answered 502")
        for server in (garbled, banner):
            r = collect(probes.front_source(store, "127.0.0.1", server.port), store)["front"]
            assert (r.state, r.reason) == ("red", "front: GET /healthz/front did not answer HTTP")
    finally:
        for server in (ok, bad, garbled, banner):
            server.close()


# G6: the Page converter light, markdown-for-agents' own GET /health (no gateway).
MFA_OK = {"status": "ok", "version": "1.2.1", "injection": "on", "envelope": "on",
          "trusted_hosts": [], "documents": "off", "playwright": "disabled"}


def test_markdown_for_agents_probe(secrets_dir):
    """G6: the Page converter light asks markdown-for-agents:8090/health (over web-health) and
    is green only for 200 with status ok, the envelope on and no trusted host, the test of its
    Docker health check. Each way it can fail is red and named: the envelope off, a trusted
    host, a status but ok, an HTTP error, an answer that is no health document, and no
    answer at all. The answer's own text is never shown."""
    assert probes.MFA_HEALTH == ("markdown-for-agents", 8090)
    sources = {s.key: s for s in probes.default_sources(None, ProjectCache())}
    assert sources["markdown-for-agents"].lights == ("markdown-for-agents",)
    spec = lights_module.BY_NAME["markdown-for-agents"]
    assert (spec.label, spec.source, spec.stack, spec.tool) == (
        "Page converter", "markdown-for-agents", True, "a2a-gateway")
    assert spec.fix == ("Run docker compose logs markdown-for-agents to see why, then docker "
                        "compose up -d markdown-for-agents")
    store = SecretStore(secrets_dir)
    cases = [
        (http(200, json.dumps(MFA_OK)), "green",
         "markdown-for-agents: ok: envelope on, no trusted host"),
        (http(200, json.dumps({**MFA_OK, "injection": "off"})), "red",
         "markdown-for-agents: GET /health: injection detection is not on"),
        (http(200, json.dumps({**MFA_OK, "envelope": "off"})), "red",
         "markdown-for-agents: GET /health: the untrusted-web-content envelope is not on"),
        (http(200, json.dumps({**MFA_OK, "trusted_hosts": ["docs.example.com"]})), "red",
         "markdown-for-agents: GET /health: it names a trusted host"),
        (http(200, json.dumps({**MFA_OK, "status": "degraded"})), "red",
         "markdown-for-agents: GET /health: its status is not ok"),
        (http(503, json.dumps({**MFA_OK, "status": "down"}), "Service Unavailable"), "red",
         "markdown-for-agents: GET /health: HTTP 503; its status is not ok"),
        (http(200, json.dumps({**MFA_OK, "envelope": "off", "trusted_hosts": "*"})), "red",
         "markdown-for-agents: GET /health: the untrusted-web-content envelope is not on; it "
         "names a trusted host"),
        (http(200, "<html>secret-looking text</html>"), "red",
         "markdown-for-agents: GET /health did not answer its health document (HTTP 200)"),
        (http(200, "[]"), "red",
         "markdown-for-agents: GET /health did not answer its health document (HTTP 200)"),
    ]
    servers = [FakeServer(lambda d, a=answer: a) for answer, _, _ in cases]
    try:
        for server, (_, state, reason) in zip(servers, cases):
            r = collect(probes.markdown_for_agents_source(store, "127.0.0.1", server.port),
                        store)["markdown-for-agents"]
            assert (r.state, r.reason) == (state, reason)
            assert server.received[0].startswith(b"GET /health HTTP/1.0\r\n")
            assert "secret-looking" not in r.reason
    finally:
        for server in servers:
            server.close()
    # No answer: nothing listens on the port.
    closed = socket.create_server(("127.0.0.1", 0))
    port = closed.getsockname()[1]
    closed.close()
    r = collect(probes.markdown_for_agents_source(store, "127.0.0.1", port),
                store)["markdown-for-agents"]
    assert r.state == "red" and r.reason.startswith("markdown-for-agents: not reachable"), r
    # a2a-gateway not installed: the Page converter is grey with it, and nothing is asked.
    sources = {s.key: s for s in probes.default_sources(
        None, ProjectCache(), environ={"BP_TOOLS_NOT_INSTALLED": "a2a-gateway"})}
    r = collect(sources["markdown-for-agents"], store)["markdown-for-agents"]
    assert (r.state, r.reason) == (
        "absent", "markdown-for-agents: not installed: BP_TOOLS_NOT_INSTALLED names a2a-gateway")


class FakePg:
    """Stands in for pg8000.native.Connection; records what the probe passed."""

    calls: list[dict] = []
    behaviour: object = None

    def __init__(self, **kwargs):
        FakePg.calls.append(kwargs)
        if isinstance(FakePg.behaviour, BaseException):
            raise FakePg.behaviour

    rows: object = None

    def run(self, sql):
        if FakePg.rows is not None:
            return FakePg.rows
        return [[1]] if sql == "SELECT 1" else []

    def close(self):
        pass


def test_postgres_probe(secrets_dir, monkeypatch):
    import pg8000.exceptions
    import pg8000.native
    monkeypatch.setattr(pg8000.native, "Connection", FakePg)
    store = SecretStore(secrets_dir)
    password = (secrets_dir / "postgres-bp-health").read_text()
    FakePg.calls, FakePg.behaviour, FakePg.rows = [], None, None
    r = collect(probes.postgres_source(store, "db.invalid", 5432), store)["postgres"]
    assert (r.state, r.reason) == ("green", "postgres: ok: bp_health logged in and ran SELECT 1")
    assert FakePg.calls == [{"user": "bp_health", "password": password, "host": "db.invalid",
                             "port": 5432, "database": "postgres", "timeout": 3.5,
                             "application_name": "bphome-light"}]
    FakePg.behaviour = pg8000.exceptions.DatabaseError(
        {"S": "FATAL", "C": "28P01", "M": 'password authentication failed for user "bp_health"'})
    r = collect(probes.postgres_source(store, "db.invalid", 5432), store)["postgres"]
    assert r.state == "red"
    assert r.reason == ('postgres: bp_health was refused: password authentication failed for '
                        'user "bp_health"')
    # Task 2.1, spec call 9: first start reconciles the role, so the fix reruns it (the
    # install command, as for Qdrant) and never deletes the database.
    assert r.fix == probes.POSTGRES_ROLE_FIX
    assert "docker compose --env-file images.lock up -d" in r.fix
    assert "volume rm" not in r.fix and "delete" not in r.fix
    FakePg.behaviour = pg8000.exceptions.InterfaceError(
        "Can't create a connection to host db.invalid and port 5432")
    r = collect(probes.postgres_source(store, "db.invalid", 5432), store)["postgres"]
    assert (r.state, r.reason) == ("red", "postgres: not reachable: Can't create a connection to "
                                          "host db.invalid and port 5432")
    FakePg.behaviour = pg8000.exceptions.DatabaseError(
        {"S": "FATAL", "C": "53300", "M": "too many connections for role \"bp_health\""})
    r = collect(probes.postgres_source(store, "db.invalid", 5432), store)["postgres"]
    assert (r.state, r.reason, r.fix) == (
        "red", 'postgres: SELECT 1 failed: too many connections for role "bp_health"', None)
    FakePg.behaviour, FakePg.rows = None, [[2]]
    r = collect(probes.postgres_source(store, "db.invalid", 5432), store)["postgres"]
    assert (r.state, r.reason) == ("red", "postgres: SELECT 1 did not answer 1")
    FakePg.rows = None


ISSUED_PORTS: set[int] = set()


def free_port() -> int:
    """A free port, never the same one twice: the system may offer a released port again."""
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port not in ISSUED_PORTS:
            ISSUED_PORTS.add(port)
            return port


def test_default_sources_cover_every_light(secrets_dir):
    sources = probes.default_sources(SecretStore(secrets_dir), ProjectCache())
    # metrics-outcomes fills the System view's task-outcomes panel (Task 2.5) and
    # metrics-cost-events the Economics view; neither is a light.
    panels_only = {"metrics-outcomes", "metrics-cost-events"}
    covered = [n for s in sources for n in s.lights if n not in panels_only]
    # M4 slice S8: one more source fills no light. The band's summary request has its own
    # entry, BAND_ENTRY, which the band reads and no page lists as a light (view() walks LIGHTS).
    assert BAND_ENTRY == "project-band" and BAND_ENTRY not in NAMES
    assert sorted(covered) == sorted([*NAMES, BAND_ENTRY])
    assert {s.key for s in sources} == {"first-start", "postgres", "qdrant", "valkey",
                                        "event-router", "a2a-gateway", "authz-broker", "egress",
                                        "markdown-for-agents", "project-state",
                                        BAND_ENTRY, "runtime-security", "metrics-engine",
                                        "compliance", "docs-portal", "agent-economics", "memory",
                                        "memory-dashboard", "memory-mcp", "ollama-relay", "bphome", "front", "workspace",
                                        "ollama", "codehardener", "agentxdr",
                                        "metrics-outcomes", "metrics-cost-events"}
    band = next(s for s in sources if s.key == BAND_ENTRY)
    assert band.lights == (BAND_ENTRY,)
    assert set(WORDS) == {"green", "amber", "red", "checking", "stale", "absent"}


# --- Task 2.11: an out-of-memory service (Review Focus 4) -----------------------------------


def oom_entry(state: str, reason: str, last_exit: str | None) -> str:
    return json.dumps({"schema": "bp-service-health/1", "services": [
        {"name": "event-router", "state": state, "reason": reason, "restarts": 2,
         "last_exit": last_exit,
         "oom": {"counter": "/sys/fs/cgroup/memory.events", "unknown": None, "kills": 2,
                 "before_start": 0, "service_kills": 2, "last_at": "2026-11-17T05:10:03Z"}}]})


def test_an_out_of_memory_service_light_is_red_with_the_reason_and_a_memory_fix(secrets_dir):
    """The light is the gateway's report: red with "out of memory" while the service is down
    after an OOM kill, and its fix line says to give Docker more memory. Once a run holds, the
    light follows the gateway (green) and keeps the note; a plain crash keeps the light's own
    fix line."""
    store = SecretStore(secrets_dir)
    note = ("note: out of memory 2 times since the gateway started, 2 of them the service; "
            "last 2026-11-17T05:10:03Z")
    down = ("event-router: not running: out of memory (killed by signal 9 (SIGKILL)); "
            f"restarted 2 times; next start in 4 s; {note}")
    red = FakeServer(lambda d: http(503, oom_entry("red", down, "out of memory (killed by "
                                                   "signal 9 (SIGKILL))"), "Service Unavailable"))
    held = FakeServer(lambda d: http(200, oom_entry("green", f"event-router: ok; {note}",
                                                    "out of memory (killed by signal 9 "
                                                    "(SIGKILL))")))
    plain = FakeServer(lambda d: http(503, oom_entry(
        "red", "event-router: not running: exited with code 1; restarted 2 times; next start "
               "in 4 s", "exited with code 1"), "Service Unavailable"))
    try:
        r = collect(probes.gateway_source(store, "event-router", "127.0.0.1", red.port), store)
        light = r["event-router"]
        assert (light.state, light.reason) == ("red", down)
        assert light.fix == probes.out_of_memory_fix("event-router")
        assert "out of memory" in light.reason
        assert len(down) <= 240, "a red reason and its note must fit the light whole"
        r = collect(probes.gateway_source(store, "event-router", "127.0.0.1", held.port), store)
        assert (r["event-router"].state, r["event-router"].reason, r["event-router"].fix) == (
            "green", f"event-router: ok; {note}", None)
        r = collect(probes.gateway_source(store, "event-router", "127.0.0.1", plain.port), store)
        assert r["event-router"].state == "red" and r["event-router"].fix is None
    finally:
        for s in (red, held, plain):
            s.close()
    fix = probes.out_of_memory_fix("event-router")
    assert fix[0].isupper() and "memory" in fix and "docker compose up -d event-router" in fix
    assert not re.search(r"\b(?:Task|Milestone|Revision|Slice)\s*\d|\bplan\b", fix, re.I), fix


# --- runtime-security (Task 2.8) -----------------------------------------------------


def test_home_shows_runtime_security(home):
    """Its light, on the overview and on System, carries the figures its own check read from
    the authenticated security dashboard, through its own container's gateway; a red one says
    why, when it was last good and what to run; the other lights are unaffected."""
    client, collector, clock, fakes = home
    figures = ("runtime-security: ok: version 2.0.9, token enforced, autonomy advisory, audit "
               "forwarding off; 2 active sessions, 3 threats in the last 24 h (1 critical), "
               "0 writes quarantined")
    fakes["runtime-security"].answer = {"runtime-security": Result("green", figures)}
    run_round(collector)
    good_at = clock.t
    for path in ("/", "/system"):
        light = lights_of(client.get(path).text)["runtime-security"]
        assert (light["state"], light["word"]) == ("green", "Healthy"), path
        assert light["reason"] == htmllib.escape(figures, quote=True), path
        assert '<span class="name">Runtime security</span>' in light["body"], path
    clock.t += 10
    fakes["runtime-security"].answer = {"runtime-security": Result(
        "red", "runtime-security: the admin token is not set: GET /api/security/dashboard "
               "answered 503")}
    run_round(collector)
    lights = lights_of(client.get("/system").text)
    rs = lights["runtime-security"]
    assert (rs["state"], rs["word"]) == ("red", "Down")
    assert rs["reason"].startswith("runtime-security: the admin token is not set")
    assert home_app.when(good_at) in rs["body"]
    assert ("Fix: Run docker compose logs runtime-security to see why, then docker compose up "
            "-d runtime-security") in htmllib.unescape(rs["body"])
    assert lights["event-router"]["word"] == "Healthy"
    r = client.get("/healthz")
    assert r.status_code == 503
    assert r.text.splitlines()[0] == ("healthz: 21 of 22 services healthy; not healthy: "
                                      "runtime-security")
    # One line, names only since Milestone 3 (open call 10): the reason is on System.
    assert "the admin token is not set" not in r.text
    # Its own container's gateway, by its compose name, fills it (plan Revision 8, call 6).
    assert lights_module.BY_NAME["runtime-security"].source == "runtime-security"
    assert probes.gateway_target("runtime-security") == ("runtime-security", 8099)


def test_runtime_security_figures_never_carry_a_secret(home, secrets_dir):
    """A check line that echoed a credential is cleaned before it is shown: the collector
    redacts every value under /secrets/bphome (front holds no runtime-security secret, so
    this pins the redaction path, not a copy)."""
    client, collector, _, fakes = home
    leaked = (secrets_dir / "valkey-health").read_text()
    fakes["runtime-security"].answer = {"runtime-security": Result(
        "red", f"runtime-security: GET answered 401 for {leaked}")}
    run_round(collector)
    page = client.get("/system").text
    assert leaked not in page
    assert ("runtime-security: GET answered 401 for"
            in lights_of(page)["runtime-security"]["reason"])


def test_prd_and_design_are_staged_in_the_navigation():
    """The owner's ruling W12b (2026-11-23), "Stage links now, build next": PRD and Design are
    navigation entries now, after Documentation, with honest pages; the tools come after the
    four real pages. Both are real tools now: tests/unit/test_bphome_prd_page.py and
    test_bphome_design_page.py. Code hardener shows its own summary (the owner's
    ruling, 2026-11-30): tests/unit/test_bphome_codehardener.py."""
    paths = [path for path, _ in home_app.NAV]
    assert paths.index("/prd") == paths.index("/docs") + 1
    assert paths.index("/design") == paths.index("/prd") + 1
    assert dict(home_app.NAV)["/prd"] == "PRD" and dict(home_app.NAV)["/design"] == "Design"
    assert (home_app.PRD_PATH, home_app.DESIGN_PATH) == ("/prd", "/design")
    caddy = (REPO_ROOT / "images/front/rootfs/etc/caddy/Caddyfile").read_text()
    home_line = next(line for line in caddy.splitlines() if "@home path" in line).split()
    assert "/prd" in home_line and "/design" in home_line


def test_no_page_shows_sample_data(home):
    """The owner's ruling W24 had tools still to come drawn with sample data. Every one of them
    is a tool now, or says what is not connected: no preview label, no preview panel."""
    client, collector, _, _ = home
    run_round(collector)
    for path, _ in home_app.NAV:
        page = client.get(path).text
        assert "Preview · sample data" not in page and 'class="sample"' not in page, path
        assert 'data-state="preview"' not in page and "panel preview" not in page, path


def test_the_real_lights_on_system_stand_before_the_rest(home):
    """The System panel is the lights alone, every one from the collector, as the overview
    shows them; the task outcomes and the activity feed come after it and draw no light."""
    client, collector, _, _ = home
    run_round(collector)
    page = client.get("/system").text
    lights = lights_of(page)
    assert set(lights) == set(NAMES) and page.count('<li class="light" ') == len(NAMES)
    compact = lights_of(client.get("/").text)
    for name in NAMES:
        for field in ("state", "word", "reason"):
            assert lights[name][field] == compact[name][field], (name, field)
    system = re.search(r'<section class="panel" data-panel="system">(.*?)</section>', page,
                       re.S).group(1)
    assert "preview" not in system and "sample" not in system
    assert page.index('data-panel="system"') < page.index('data-panel="outcomes"') \
        < page.index('id="activity"')
    rest = page[page.index('id="activity"'):]
    for word in ("<form", " action=", "formaction", "onclick", "<button", "<input", "<script",
                 'class="light"', 'class="reason"'):
        assert word not in rest.lower(), word


# The Terminal light reads amber until Claude Code is signed in. Its fix line says how to sign
# in, not to read the container's logs and restart it (found in the v1.0.5 dashboard,
# 2026-12-19); any other amber or red reason of the Terminal keeps the logs-and-restart line.
def _workspace_light(reason: str, state: str = "amber") -> dict:
    from bphome.collector import Entry
    now = 1_000_000.0
    collector = Collector([], None)
    collector.entries["workspace"] = Entry(state, reason, None, now, None)
    return next(light for light in home_app.view(collector, now) if light["name"] == "workspace")


def test_the_terminal_light_not_signed_in_says_how_to_sign_in():
    light = _workspace_light("workspace: Claude Code is not signed in: open the terminal and "
                             "run /login")
    assert light["state"] == "amber"
    assert "docker compose" not in light["fix"]
    assert "/login" in light["fix"] and "Terminal" in light["fix"]


def test_the_terminal_light_other_faults_keep_the_logs_and_restart_line():
    light = _workspace_light("workspace: the plugins did not install", state="amber")
    assert light["fix"] == lights_module.BY_NAME["workspace"].fix
    light = _workspace_light("workspace: not reachable: connection refused", state="red")
    assert light["fix"] == lights_module.BY_NAME["workspace"].fix


def test_the_terminal_reason_fix_matches_the_workspace_checks_sentence():
    check = (REPO_ROOT / "images" / "workspace" / "rootfs" / "opt" / "bp" / "services"
             / "workspace" / "data" / "check").read_text()
    sentence = re.search(r'^NOT_SIGNED_IN = "([^"]+)"', check, re.M).group(1)
    assert ("workspace", sentence) in {(n, e) for n, e, _ in lights_module.REASON_FIXES}


def test_serve_gives_the_app_every_cache_its_sources_fill_and_the_scans_client(
        tmp_path, monkeypatch):
    """serve() alone joins the sources to the pages: a cache left out of create_app is an
    empty one there, and the page says "Checking" for good; without ``scans`` the Code
    hardener view cannot start or list a scan. Neither shows in a test of the app."""
    import uvicorn

    from bphome import codehardener_scans, economics, probes, setupform

    folder = tmp_path / "bphome"
    folder.mkdir()
    (folder / home_app.KEY_FILE).write_text("EXAMPLE-" + "k" * 40 + "\n")
    (folder / home_app.KEY_FILE).chmod(0o440)
    listed = tmp_path / "placeholders.txt"
    listed.write_text("EXAMPLE-placeholder-line\n")
    monkeypatch.setenv("BP_HOME_SECRETS", str(folder))
    monkeypatch.setattr(setupform, "PLACEHOLDERS_FILE", str(listed))
    filled, given, served = {}, {}, []
    real = probes.default_sources

    def sources(store, project, **caches):
        filled.update(caches, project=project)
        return real(store, project, **caches)

    monkeypatch.setattr(probes, "default_sources", sources)
    monkeypatch.setattr(home_app, "create_app", lambda collector, **kw: given.update(kw) or "app")
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: served.append(app))
    assert home_app.serve() == 0 and served == ["app"]
    assert type(filled["costs"]) is economics.CostCache
    for name, cache in filled.items():
        assert given.get(name) is cache, f"serve() does not give the app its {name}"
    assert type(given.get("scans")) is codehardener_scans.Client
    assert (given["scans"].host, given["scans"].port) == ("codehardener", 4000)
