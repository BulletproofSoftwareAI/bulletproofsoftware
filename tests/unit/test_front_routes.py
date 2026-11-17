"""The front door's routes to the home app (Task 1.7 S2, plan Revision 6, calls 9 and 11).

Caddy sends exactly the home app's routes, plus /static/*, to bphome on
127.0.0.1:8001, and answers 405 with "Allow: GET, HEAD" to any other method there
itself. /healthz is no longer the gateway's: bphome answers it from its lights.
The front container's own Docker health check asks /healthz/front.
tests/container/test_home.py checks the same through the running stack.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "home"))

from bphome import app as home_app  # noqa: E402

FRONT = REPO_ROOT / "images" / "front" / "rootfs"
CADDYFILE = FRONT / "etc" / "caddy" / "Caddyfile"
HEALTHCHECK = FRONT / "opt" / "bp" / "bin" / "healthcheck"


def test_caddy_sends_exactly_the_home_routes_to_bphome():
    text = CADDYFILE.read_text()
    m = re.search(r"^\s*@home path (.+)$", text, re.M)
    assert m, "no @home matcher in the Caddyfile"
    assert set(m.group(1).split()) == {*home_app.ROUTES, "/static/*"}
    block = text[text.index("handle @home {"):]
    block = block[:block.index("\n\t}\n")]
    assert "@write not method GET HEAD" in block
    assert re.search(r'^\t\theader @write Allow "GET, HEAD"$', block, re.M)
    assert re.search(r'respond @write "method not allowed" 405', block)
    assert block.rstrip().endswith("reverse_proxy 127.0.0.1:8001")
    assert not re.search(r"reverse_proxy \S+:8099", text), "/healthz still goes to a gateway"


def test_each_service_api_goes_to_its_own_gateway():
    """Plan Revision 8, call 9: /api/<svc>/* goes to that service's own container, through its
    gateway's relay on :8180 (the prefix is stripped); no route names the old shared
    container."""
    text = CADDYFILE.read_text()
    routes = re.findall(r"^\thandle_path /api/([a-z0-9-]+)/\* \{\n\t\treverse_proxy (\S+)\n\t\}$",
                        text, re.M)
    assert routes == [("event-router", "event-router:8180"),
                      ("runtime-security", "runtime-security:8180"),
                      ("docs-portal", "docs-portal:8180")], routes
    assert "python-services" not in text


def test_front_health_check_asks_healthz_front():
    text = HEALTHCHECK.read_text()
    assert re.search(r'^DEFAULT_URL = "http://127\.0\.0\.1:8080/healthz/front"$', text, re.M)
