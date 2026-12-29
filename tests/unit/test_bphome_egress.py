"""The Outbound proxy light on the dashboard (Task 4.10), offline.

egress is a long-running container, so it has a System light like every other (plan
Revision 8, call 6): one row in the System panel and the overview's System card, filled from
egress's own gateway (its /healthz/services entry: the proxy's check and the relay probe), the
word beside the colour, and a fix line naming that container when it is not green. Its gateway
lets bphome, the home app's container, through for that, as every service's does (tests/unit/test_compose_config.py REACH).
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

OK = "egress: ok: 6 names on port 443; other methods and unlisted names refused"
FIX = "Run docker compose logs egress to see why, then docker compose up -d egress"


def egress(result: Result) -> dict[str, Result]:
    return {"egress": result}


def test_home_shows_the_outbound_proxy(home):
    client, collector, _, fakes = home
    fakes["egress"].answer = egress(Result("green", OK))
    run_round(collector)
    for path in ("/system",):
        page = client.get(path).text
        light = lights_of(page)["egress"]
        assert (light["state"], light["word"], light["reason"]) == ("green", "Healthy", OK), path
        assert '<span class="name">Outbound proxy</span>' in light["body"], path
        assert "Fix: " not in light["body"], path
        # Its place: with the other Python service lights, after the agent gateway and,
        # since the AAB release, the gateway's authorization broker.
        order = re.findall(r'data-light="([a-z0-9-]+)"', page)
        assert order.index("authz-broker") == order.index("a2a-gateway") + 1, path
        # G6: the Page converter (markdown-for-agents) sits between them.
        assert order.index("egress") == order.index("markdown-for-agents") + 1, path
    spec = BY_NAME["egress"]
    assert (spec.label, spec.source, spec.fix) == ("Outbound proxy", "egress", FIX)
    assert probes.gateway_target("egress") == ("egress", 8099)
    assert "egress" in NAMES


def test_outbound_proxy_light_red_with_its_reason_and_fix_and_the_rest_unchanged(home):
    client, collector, _, fakes = home
    run_round(collector)
    before = lights_of(client.get("/system").text)
    reason = "egress: an unlisted name was not refused: CONNECT answered 200"
    fakes["egress"].answer = egress(Result("red", reason))
    run_round(collector)
    lights = lights_of(client.get("/system").text)
    light = lights["egress"]
    assert (light["state"], light["word"], light["reason"]) == ("red", "Down", reason)
    assert f'<span class="fix">Fix: {FIX}</span>' in light["body"]
    for name in set(NAMES) - {"egress"}:
        assert lights[name]["word"] == before[name]["word"] == "Healthy", name
    r = client.get("/healthz")
    assert r.status_code == 503
    # /healthz names the light and no reason (Milestone 3 spec, open call 10); the reason is on
    # the System page, asserted above.
    assert r.text == "healthz: 21 of 22 services healthy; not healthy: egress\n"
