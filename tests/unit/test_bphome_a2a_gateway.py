"""The Agent gateway light on the dashboard (Task 2.7), offline.

docs/dashboard.md: the agent gateway never appears as a place to go, only as a System
light. So Task 2.7's dashboard work is that light: one row in the System panel (and
the overview's System card), filled from -python-services' /healthz/services entry for
the s6 service a2a-gateway, with its check's reason, the word beside the colour, and a
fix line when it is not green. tests/container/test_a2a_gateway.py
(test_home_shows_a2a_gateway) checks the same against the running stack.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_bphome import NAMES, home, lights_of, run_round, secrets_dir  # noqa: E402,F401

from bphome.collector import Result  # noqa: E402
from bphome.lights import BY_NAME  # noqa: E402

OK = "a2a-gateway: ok: version 1.2.15, API key enforced, 0 agents registered"
FIX = ("Run docker compose logs python-services and look for a2a-gateway; docker compose "
       "restart python-services restarts it")


def python_services(a2a: Result) -> dict[str, Result]:
    return {"python-services": Result("green", "stack-gateway: ok: relays"),
            "event-router": Result("green", "event-router: ok: version 1.1.3"),
            "a2a-gateway": a2a}


def test_home_shows_a2a_gateway(home):
    client, collector, _, fakes = home
    fakes["python-services"].answer = python_services(Result("green", OK))
    run_round(collector)
    for path in ("/", "/system"):
        page = client.get(path).text
        light = lights_of(page)["a2a-gateway"]
        assert (light["state"], light["word"], light["reason"]) == ("green", "Healthy", OK), path
        assert '<span class="name">Agent gateway</span>' in light["body"], path
        assert "Fix: " not in light["body"], path
        # Its place: with the other -python-services lights, after event-router.
        order = re.findall(r'data-light="([a-z0-9-]+)"', page)
        assert order.index("a2a-gateway") == order.index("event-router") + 1, path
    spec = BY_NAME["a2a-gateway"]
    assert (spec.label, spec.source, spec.fix) == ("Agent gateway", "python-services", FIX)
    assert "a2a-gateway" in NAMES


def test_a2a_gateway_light_red_with_its_reason_and_fix_and_the_rest_unchanged(home):
    client, collector, _, fakes = home
    run_round(collector)
    before = lights_of(client.get("/").text)
    reason = "a2a-gateway: the API key gate is off: GET /api/v1/agents without a key answered 200"
    fakes["python-services"].answer = python_services(Result("red", reason))
    run_round(collector)
    lights = lights_of(client.get("/system").text)
    light = lights["a2a-gateway"]
    assert (light["state"], light["word"], light["reason"]) == ("red", "Down", reason)
    assert f'<span class="fix">Fix: {FIX}</span>' in light["body"]
    for name in set(NAMES) - {"a2a-gateway", "python-services", "event-router"}:
        assert lights[name]["word"] == before[name]["word"] == "Healthy", name
    assert lights["event-router"]["word"] == "Healthy"
    r = client.get("/healthz")
    assert r.status_code == 503
    assert f"a2a-gateway: down: {reason}" in r.text.splitlines()


def test_a2a_gateway_amber_reads_degraded(home):
    """The gateway's check has no amber state today; if python-services reports one, the
    light says Degraded in words, like every other light."""
    client, collector, _, fakes = home
    fakes["python-services"].answer = python_services(Result("amber", "a2a-gateway: slow"))
    run_round(collector)
    light = lights_of(client.get("/").text)["a2a-gateway"]
    assert (light["state"], light["word"]) == ("amber", "Degraded")
