"""A tool that is not installed reads "Not installed" (grey), offline.

Each Bulletproof tool installs on its own, so a dashboard may run beside any subset of them.
A light that belongs to a tool (lights.LightSpec.tool) reads "Not installed" when its source
finds that tool not there, from what is actually present: the host configured for its
container (its id in BP_TOOLS_NOT_INSTALLED, which compose.yaml passes to the home app from
the env file or the shell; probes.not_installed) or, for Code Hardener, the read key its pairing
writes (tests/unit/test_bphome_codehardener.py). These tests pin the rules:

  - a tool that is not installed is never red or amber, on the light or on its panel;
  - /healthz does not count it, the bar does not count it, and bp status does not fail on it;
  - it turns no other light amber (lights.NEEDS), and no other light turns it amber;
  - its light and its panel show the one line that adds it:
    "Not installed — add it with bulletproof-install.sh --add <tool>";
  - a tool that is installed and down is still red, and counted;
  - only the setting says "not installed": a container that does not answer is red, an id
    the setting names that is no light's tool changes nothing, and a light of the dashboard's
    own (no tool) that says "not installed" is red;
  - the setting chooses no address: compose passes it through, and nothing else.

Every tool is covered alone, and all of them at once.
"""

from __future__ import annotations

import asyncio
import dataclasses
import html as htmllib
import io
import re
import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_bphome import STACK, Fake, home, lights_of, run_round, secrets_dir  # noqa: E402,F401
from test_bphome_look import themes  # noqa: E402
from test_compose_config import DEV_ENV, config, services  # noqa: E402

from bphome import app as home_app  # noqa: E402
from bphome import codehardener, health, probes, status  # noqa: E402
from bphome import lights as lights_module  # noqa: E402
from bphome.collector import Collector, Result, Source  # noqa: E402
from bphome.lights import ABSENT, LIGHTS  # noqa: E402
from bphome.memory import MemoryCache  # noqa: E402
from bphome.project import ProjectCache  # noqa: E402
from bphome.secrets import SecretStore  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
CSS = (REPO_ROOT / "home" / "bphome" / "static" / "bphome.css").read_text()

# tool -> its lights, from the table itself: no list of tools is kept here.
TOOLS: dict[str, list[str]] = {}
for _spec in LIGHTS:
    if _spec.tool:
        TOOLS.setdefault(_spec.tool, []).append(_spec.name)
TOOL_LIGHTS = [name for names in TOOLS.values() for name in names]
CORE_STACK = [spec.name for spec in LIGHTS if spec.stack and spec.tool is None]
# The panels that read a tool's container: the overview's (by data-panel) and the System
# view's task outcomes.
OVERVIEW_PANELS = {"memory": "memory", "docs": "docs-portal", "compliance": "compliance",
                   "codehardener": "codehardener"}


def add_line(tool: str) -> str:
    return f"Not installed — add it with bulletproof-install.sh --add {tool}"


def not_installed(names) -> dict[str, dict[str, Result]]:
    """Each light's answer as its source gives it for a tool that is not installed."""
    return {name: {name: Result(ABSENT, probes.not_installed_reason(
        name, lights_module.BY_NAME[name].tool))} for name in names}


def set_absent(fakes, names) -> None:
    for name, answer in not_installed(names).items():
        fakes[name].answer = answer


@pytest.fixture
def app_home(home):
    """test_bphome's app, whose fake sources stand in for the sources that decide presence
    (probes.absent_source, Code Hardener's): each may report "not installed"."""
    client, collector, clock, fakes = home
    collector.sources = [dataclasses.replace(source, decides_presence=True)
                         for source in collector.sources]
    return client, collector, clock, fakes


def bp_status(collector, clock) -> tuple[int, list[str]]:
    out, err = io.StringIO(), io.StringIO()
    code = status.main(["bp", "status"], out, err, collector=collector, clock=clock,
                       run_round=False)
    assert err.getvalue() == ""
    return code, out.getvalue().splitlines()


def panel(page: str, key: str) -> str:
    m = re.search(rf'<section class="panel [a-z0-9 ]*" data-panel="{key}".*?</section>', page,
                  re.S)
    assert m, key
    return m.group(0)


def faults(html: str) -> list[str]:
    """Every amber or red mark in a piece of a page."""
    return re.findall(r'data-state="(?:amber|red)"', html)


# --- the table ---------------------------------------------------------------------------


def test_the_tools_are_the_optional_services_and_code_hardener():
    """Pinned once, so a light that moves in or out of a tool is a visible change. A light
    with no tool is the dashboard's own: its stores, front door, terminal and first start."""
    assert TOOLS == {"event-router": ["event-router"], "a2a-gateway": ["a2a-gateway"],
                     "authz-broker": ["authz-broker"],
                     "runtime-security": ["runtime-security"],
                     "metrics-engine": ["metrics-engine"], "compliance": ["compliance"],
                     "docs-portal": ["docs-portal"],
                     "memory": ["memory", "memory-mcp", "memory-dashboard", "ollama-relay"],
                     "codehardener": ["codehardener"]}
    assert set(CORE_STACK) == {"first-start", "postgres", "qdrant", "valkey", "egress",
                               "project-state", "bphome", "front", "workspace"}
    assert lights_module.WORDS[ABSENT] == "Not installed"
    for tool in TOOLS:
        assert lights_module.add_line(tool) == add_line(tool)
        assert re.fullmatch(r"[a-z0-9-]+", tool)


# --- each tool alone, and all of them ----------------------------------------------------


@pytest.mark.parametrize("tool", sorted(TOOLS))
def test_each_tool_not_installed_is_grey_uncounted_and_shows_how_to_add_it(app_home, tool):
    client, collector, clock, fakes = app_home
    names = TOOLS[tool]
    set_absent(fakes, names)
    run_round(collector)
    overview, system = client.get("/").text, client.get("/system").text
    for page in (overview, system):
        shown = lights_of(page)
        for name in names:
            light = shown[name]
            assert (light["state"], light["word"]) == ("absent", "Not installed"), name
            assert add_line(tool) in htmllib.unescape(re.sub(r"<[^>]+>", "", light["body"]))
            assert f"<code>bulletproof-install.sh --add {tool}</code>" in light["body"]
            assert "Fix:" not in light["body"] and "Last good" not in light["body"]
        # Every other light is as its own source says: green.
        assert {n: v["state"] for n, v in shown.items() if n not in names} == {
            n: "green" for n in shown if n not in names}
    # /healthz and the bar count the stack's lights that are installed, all green.
    counted = [name for name in STACK if name not in names]
    r = client.get("/healthz")
    assert (r.status_code, r.text) == (
        200, f"healthz: ok: {len(counted)} of {len(counted)} services healthy\n")
    assert f"{len(counted)} of {len(counted)} healthy" in overview
    assert '<p class="health" data-state="green">' in overview
    assert faults(overview) == [] and faults(system) == []
    code, lines = bp_status(collector, clock)
    assert code == 0
    for name in names:
        assert f"{name}: absent (not installed: BP_TOOLS_NOT_INSTALLED names {tool})" in lines


def test_all_tools_not_installed_leaves_the_dashboard_green(app_home):
    client, collector, clock, fakes = app_home
    set_absent(fakes, [n for n in TOOL_LIGHTS if n != "codehardener"])
    fakes["codehardener"].answer = {"codehardener": Result(ABSENT, codehardener.NOT_INSTALLED)}
    run_round(collector)
    overview, system = client.get("/").text, client.get("/system").text
    assert {v["state"] for n, v in lights_of(overview).items() if n in TOOL_LIGHTS} == {"absent"}
    r = client.get("/healthz")
    assert (r.status_code, r.text) == (
        200, f"healthz: ok: {len(CORE_STACK)} of {len(CORE_STACK)} services healthy\n")
    assert f"{len(CORE_STACK)} of {len(CORE_STACK)} healthy" in overview
    # No light and no panel anywhere is amber or red.
    assert faults(overview) == [] and faults(system) == []
    # Every panel that reads a tool's container says it is not installed, with its line.
    for key, light in OVERVIEW_PANELS.items():
        body = panel(overview, key)
        tool = lights_module.BY_NAME[light].tool
        assert 'data-state="absent"' in body, key
        assert add_line(tool) in htmllib.unescape(re.sub(r"<[^>]+>", "", body)), key
        assert "Fix:" not in body and "Last good" not in body, key
    outcomes = re.search(r'<section class="panel outcomes".*?</section>', system, re.S).group(0)
    assert 'data-state="absent"' in outcomes and "Not installed" in outcomes
    assert add_line("metrics-engine") in htmllib.unescape(re.sub(r"<[^>]+>", "", outcomes))
    code, lines = bp_status(collector, clock)
    assert code == 0 and sum(": absent (" in line for line in lines) == len(TOOL_LIGHTS)


@pytest.mark.parametrize("tool", sorted(TOOLS))
def test_a_tool_installed_and_down_is_still_red(app_home, tool):
    client, collector, clock, fakes = app_home
    names = TOOLS[tool]
    for name in names:
        fakes[name].answer = {name: Result("red", f"{name}: not reachable: connection refused")}
    run_round(collector)
    shown = lights_of(client.get("/system").text)
    for name in names:
        assert (shown[name]["state"], shown[name]["word"]) == ("red", "Down")
        assert "bulletproof-install.sh" not in shown[name]["body"]
    stack = [name for name in names if name in STACK]
    r = client.get("/healthz")
    if stack:
        assert r.status_code == 503
        assert r.text == (f"healthz: {len(STACK) - len(stack)} of {len(STACK)} services "
                          f"healthy; not healthy: {', '.join(stack)}\n")
    else:  # Code Hardener: outside the stack, installed or not.
        assert r.status_code == 200
    assert bp_status(collector, clock)[0] == 1


def test_a_light_of_the_dashboard_s_own_cannot_be_not_installed(app_home):
    """Only a tool is optional: a source that says a store is not installed is wrong, and
    the light reads red, counted, with its own fix line."""
    client, collector, _, fakes = app_home
    fakes["valkey"].answer = {"valkey": Result(ABSENT, "valkey: not installed")}
    run_round(collector)
    light = lights_of(client.get("/system").text)["valkey"]
    assert light["state"] == "red"
    assert light["reason"] == ("valkey: reported not installed, but it is part of the "
                               "dashboard itself")
    assert "bulletproof-install.sh" not in light["body"]
    assert lights_module.BY_NAME["valkey"].fix in htmllib.unescape(light["body"])
    r = client.get("/healthz")
    assert r.status_code == 503 and r.text.endswith("not healthy: valkey\n")


def test_only_a_source_that_decides_presence_may_say_not_installed(secrets_dir):
    """A service's gateway (or any other source) that answers "absent" is an unknown state and
    red: a tool that is installed and down never drops out of /healthz by saying it."""
    gateway = probes.gateway_source(SecretStore(secrets_dir), "memory")
    assert gateway.decides_presence is False
    assert probes.absent_source("memory", "memory: not installed").decides_presence is True
    assert codehardener.codehardener_source(SecretStore(secrets_dir),
                                            codehardener.CodeHardenerCache()).decides_presence

    async def says_absent():
        return {"memory": Result(ABSENT, "memory: child exited 1")}

    collector = Collector([Source("memory", ("memory",), says_absent)], SecretStore(secrets_dir))
    asyncio.run(collector.run_round())
    entry = collector.entries["memory"]
    assert (entry.state, entry.reason) == ("red", "memory: the source memory reported an "
                                                  "unknown state")
    light = next(v for v in home_app.view(collector, entry.checked_at) if v["name"] == "memory")
    assert light["counted"] and not light["healthy"] and light["add"] is None
    # The same answer from a source that decides presence is "Not installed".
    allowed = Collector([Source("memory", ("memory",), says_absent, decides_presence=True)],
                        SecretStore(secrets_dir))
    asyncio.run(allowed.run_round())
    assert allowed.entries["memory"].state == ABSENT


def test_a_gateway_that_answers_absent_reads_red(secrets_dir):
    """The real gateway source, end to end: its entry says "absent"; the light is red."""
    import http.server
    import json
    import threading

    class Gateway(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = json.dumps({"schema": probes.SERVICES_SCHEMA, "services": [
                {"name": "memory", "state": "absent", "reason": "memory: child exited 1"}]})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        source = probes.gateway_source(SecretStore(secrets_dir), "memory", "127.0.0.1",
                                       server.server_address[1])
        collector = Collector([source], SecretStore(secrets_dir))
        asyncio.run(collector.run_round())
    finally:
        server.shutdown()
        server.server_close()
    assert collector.entries["memory"].state == "red"


# --- NEEDS -------------------------------------------------------------------------------


def test_a_light_not_installed_turns_nothing_amber(app_home, monkeypatch):
    client, collector, _, fakes = app_home
    # valkey needs event-router; event-router is not installed: valkey stays green.
    monkeypatch.setattr(lights_module, "NEEDS", {"valkey": ("event-router",)})
    set_absent(fakes, ["event-router"])
    run_round(collector)
    shown = lights_of(client.get("/system").text)
    assert shown["valkey"]["state"] == "green" and shown["event-router"]["state"] == "absent"
    assert client.get("/healthz").status_code == 200


def test_a_light_not_installed_is_not_turned_amber_by_what_it_needs(app_home):
    """The real table: memory needs the user's Ollama. With memory not installed, an amber
    Ollama leaves memory grey, and /healthz still answers 200."""
    client, collector, _, fakes = app_home
    assert lights_module.NEEDS == {"memory": ("ollama",)}
    set_absent(fakes, TOOLS["memory"])
    fakes["ollama"].answer = {"ollama": Result("amber", health.NOT_SET, health.FIX_ADDRESS)}
    run_round(collector)
    shown = lights_of(client.get("/system").text)
    assert shown["memory"]["state"] == "absent" and shown["ollama"]["state"] == "amber"
    assert client.get("/healthz").status_code == 200
    assert [light.state for light in health.collect(collector)
            if light.name == "memory"] == ["absent"]


# --- where presence comes from -----------------------------------------------------------


# The tools whose containers this stack runs: their lights are read through a gateway, so
# compose passes each one's setting to the home app (Code Hardener's light reads its key).
STACK_TOOLS = sorted({spec.tool for spec in LIGHTS
                      if spec.tool and spec.name not in probes.OWN_PROBES})


def test_not_installed_reads_the_tool_ids():
    assert probes.not_installed({}) == frozenset()
    assert probes.not_installed({"BP_TOOLS_NOT_INSTALLED": ""}) == frozenset()
    assert probes.not_installed({"BP_TOOLS_NOT_INSTALLED": "memory"}) == {"memory"}
    assert probes.not_installed({"BP_TOOLS_NOT_INSTALLED": " Memory, event-router  authz-broker,"}) \
        == {"memory", "event-router", "authz-broker"}
    # Anything that is not a tool id is left out; it never widens what is grey.
    assert probes.not_installed({"BP_TOOLS_NOT_INSTALLED": "memory:8099,../x,-a,*,memory"}) \
        == {"memory"}


def sources_for(secrets_dir, environ, memory=None):
    return {source.key: source for source in probes.default_sources(
        SecretStore(secrets_dir), ProjectCache(), memory=memory, environ=environ)}


def answers(source) -> dict[str, Result]:
    return asyncio.run(source.fn())


def test_default_sources_take_presence_from_the_setting(secrets_dir):
    every = {"BP_TOOLS_NOT_INSTALLED": ",".join(STACK_TOOLS)}
    sources = sources_for(secrets_dir, every, memory=MemoryCache())
    for tool in STACK_TOOLS:
        for name in TOOLS[tool]:
            assert answers(sources[name]) == {name: Result(
                ABSENT, f"{name}: not installed: BP_TOOLS_NOT_INSTALLED names {tool}")}
    # The panels that read a container of a tool that is not installed are not asked at all.
    assert "metrics-outcomes" not in sources and "memory-panel" not in sources
    # Installed (unset): every source is there, the panels' too, as before.
    installed = sources_for(secrets_dir, {}, memory=MemoryCache())
    assert set(installed) - set(sources) == {"metrics-outcomes", "memory-panel"}
    # One tool named touches its own lights and panels only.
    memory_only = sources_for(secrets_dir, {"BP_TOOLS_NOT_INSTALLED": "memory"},
                              memory=MemoryCache())
    assert set(installed) - set(memory_only) == {"memory-panel"}
    for name in TOOLS["memory"]:
        assert answers(memory_only[name])[name].state == ABSENT, name


def test_an_id_that_is_no_light_s_tool_changes_nothing(secrets_dir):
    """A tool the dashboard shows no light for (here one the catalog may offer), a typo, and
    Code Hardener (whose light reads its pairing key, not this setting) leave every source
    as it is installed."""
    installed = sources_for(secrets_dir, {}, memory=MemoryCache())
    named = sources_for(secrets_dir, {"BP_TOOLS_NOT_INSTALLED": "agentdr,memroy,codehardener"},
                        memory=MemoryCache())
    assert set(named) == set(installed)
    for key in named:
        assert named[key].fn.__qualname__ == installed[key].fn.__qualname__, key


def test_an_installed_tool_whose_container_does_not_answer_is_red_not_absent(secrets_dir,
                                                                           monkeypatch):
    """Only the setting says "not installed": a container that is installed and gone
    (stopped, removed, not answering) is down."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()  # nothing listens there now
    monkeypatch.setattr(probes, "gateway_target", lambda service: ("127.0.0.1", port))
    sources = sources_for(secrets_dir, {"BP_TOOLS_NOT_INSTALLED": "memory"})
    collector = Collector([sources["event-router"]], SecretStore(secrets_dir))
    asyncio.run(collector.run_round())
    entry = collector.entries["event-router"]
    assert (entry.state, entry.reason) == ("red",
                                           "event-router: not reachable: connection refused")


def test_compose_passes_the_setting_and_nothing_else(tmp_path):
    """compose.yaml hands bphome BP_TOOLS_NOT_INSTALLED, empty unless the env file or the
    shell sets it. No address or other value comes from it."""
    env = services(config("compose.yaml"))["bphome"]["environment"]
    assert env == {"BP_SERVICE": "bphome", "BP_GATEWAY_FORWARD": "8180:8001",
                   "BP_GATEWAY_ALLOW": "front", "BP_TOOLS_NOT_INSTALLED": ""}
    assert probes.not_installed(env) == frozenset()
    # From the shell that runs compose.
    shell = services(config("compose.yaml", BP_TOOLS_NOT_INSTALLED="memory"))["bphome"]
    assert shell["environment"]["BP_TOOLS_NOT_INSTALLED"] == "memory"
    # From an env file, as an install writes one.
    env_file = tmp_path / "tools.env"
    env_file.write_text((REPO_ROOT / DEV_ENV).read_text()
                        + "\nBP_TOOLS_NOT_INSTALLED=event-router,metrics-engine\n")
    from_file = services(config("compose.yaml", env_file=env_file))["bphome"]["environment"]
    assert probes.not_installed(from_file) == {"event-router", "metrics-engine"}


# --- the look ----------------------------------------------------------------------------


def test_the_grey_light_is_styled_in_both_themes_and_never_as_a_fault():
    rules = re.findall(r'([^{}]*data-state="absent"[^{}]*)\{([^}]*)\}', CSS)
    selectors = " ".join(selector for selector, _ in rules)
    for needed in ('.dot[data-state="absent"]', '.word[data-state="absent"]',
                   '.light[data-state="absent"]', '.light[data-state="absent"] .dot',
                   '.light[data-state="absent"] .word'):
        assert needed in selectors, needed
    body = " ".join(declarations for _, declarations in rules)
    used = set(re.findall(r"var\(--([a-z0-9-]+)\)", body))
    assert used and used <= {"idle", "idle-wash", "ink-2", "line"}, used
    # The tokens it uses are set in the light theme and again in both dark blocks.
    for theme, tokens in themes().items():
        assert used <= set(tokens), theme
    # A light that is not installed is not lifted to the top as a fault.
    assert re.search(r'\.light\[data-state="absent"\]\{[^}]*order:1', CSS)
