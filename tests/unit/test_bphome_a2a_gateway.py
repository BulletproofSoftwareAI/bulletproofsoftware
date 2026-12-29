"""The Agent gateway light on the dashboard (Task 2.7), offline.

docs/dashboard.md: the agent gateway never appears as a place to go, only as a System
light. So Task 2.7's dashboard work is that light: one row in the System panel (and
the overview's System card), filled from a2a-gateway's own container (plan Revision 8,
call 6): its gateway's /healthz/services entry, with the check's reason, the word beside
the colour, and a fix line naming that container when it is not green.
tests/container/test_a2a_gateway.py (test_home_shows_a2a_gateway) checks the same
against the running stack.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_bphome import NAMES, home, lights_of, run_round, secrets_dir  # noqa: E402,F401

from bphome import probes  # noqa: E402
from bphome.collector import Result  # noqa: E402
from bphome.lights import BY_NAME  # noqa: E402

OK = "a2a-gateway: ok: version 1.2.15, API key enforced, 0 agents registered"
FIX = ("Run docker compose logs a2a-gateway to see why, then docker compose up -d "
       "a2a-gateway")


def a2a(result: Result) -> dict[str, Result]:
    return {"a2a-gateway": result}


def test_home_shows_a2a_gateway(home):
    client, collector, _, fakes = home
    fakes["a2a-gateway"].answer = a2a(Result("green", OK))
    run_round(collector)
    for path in ("/system",):
        page = client.get(path).text
        light = lights_of(page)["a2a-gateway"]
        assert (light["state"], light["word"], light["reason"]) == ("green", "Healthy", OK), path
        assert '<span class="name">Agent gateway</span>' in light["body"], path
        assert "Fix: " not in light["body"], path
        # Its place: with the other Python service lights, after event-router.
        order = re.findall(r'data-light="([a-z0-9-]+)"', page)
        assert order.index("a2a-gateway") == order.index("event-router") + 1, path
    spec = BY_NAME["a2a-gateway"]
    # Its own source, its own container's gateway (no light covers another).
    assert (spec.label, spec.source, spec.fix) == ("Agent gateway", "a2a-gateway", FIX)
    assert probes.gateway_target("a2a-gateway") == ("a2a-gateway", 8099)
    assert "a2a-gateway" in NAMES


def test_a2a_gateway_light_red_with_its_reason_and_fix_and_the_rest_unchanged(home):
    client, collector, _, fakes = home
    run_round(collector)
    before = lights_of(client.get("/system").text)
    reason = "a2a-gateway: the API key gate is off: GET /api/v1/agents without a key answered 200"
    fakes["a2a-gateway"].answer = a2a(Result("red", reason))
    run_round(collector)
    lights = lights_of(client.get("/system").text)
    light = lights["a2a-gateway"]
    assert (light["state"], light["word"], light["reason"]) == ("red", "Down", reason)
    assert f'<span class="fix">Fix: {FIX}</span>' in light["body"]
    for name in set(NAMES) - {"a2a-gateway"}:
        assert lights[name]["word"] == before[name]["word"] == "Healthy", name
    r = client.get("/healthz")
    assert r.status_code == 503
    # /healthz names the light and no reason (Milestone 3 spec, open call 10).
    assert r.text == "healthz: 21 of 22 services healthy; not healthy: a2a-gateway\n"


def test_a2a_gateway_light_red_while_its_gateway_restarts_it(home):
    """Plan Revision 8, call 3: while the service is down its gateway answers red with the
    restart count and the last exit, and the light shows that reason."""
    client, collector, _, fakes = home
    reason = ("a2a-gateway: not running: exited with code 1; restarted 2 times; next start "
              "in 4 s")
    fakes["a2a-gateway"].answer = a2a(Result("red", reason))
    run_round(collector)
    light = lights_of(client.get("/system").text)["a2a-gateway"]
    assert (light["state"], light["word"], light["reason"]) == ("red", "Down", reason)


def test_a2a_gateway_amber_reads_degraded(home):
    """The gateway's check has no amber state today; if its gateway reports one, the light
    says Degraded in words, like every other light."""
    client, collector, _, fakes = home
    fakes["a2a-gateway"].answer = a2a(Result("amber", "a2a-gateway: slow"))
    run_round(collector)
    light = lights_of(client.get("/system").text)["a2a-gateway"]
    assert (light["state"], light["word"]) == ("amber", "Degraded")
