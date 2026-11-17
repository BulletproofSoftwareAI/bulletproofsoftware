"""The front door's routes to the home app (Task 1.7 S2, plan Revision 6, calls 9 and 11;
Milestone 3, slice S1: Caddy and the home app are two containers).

Caddy sends exactly the home app's routes, plus /static/*, to bphome's own container,
through that container's stack-gateway relay (bphome:8180), and answers 405 with
"Allow: GET, HEAD" to any other method there itself. /healthz is the home app's, from its
lights. /healthz/front is Caddy's own answer: the front container's Docker health check and
the home app's front light ask it, and it says nothing about the home app.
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


def block_of(text: str, opening: str) -> str:
    """The site-level block that starts with ``opening``, without its closing brace."""
    start = text.index(opening)
    return text[start:text.index("\n\t}\n", start)]


def test_caddy_sends_exactly_the_home_routes_to_bphome():
    text = CADDYFILE.read_text()
    m = re.search(r"^\s*@home path (.+)$", text, re.M)
    assert m, "no @home matcher in the Caddyfile"
    assert set(m.group(1).split()) == {*home_app.FRONT_ROUTES, "/static/*"}
    # The home app's own check is asked only inside its container, and /healthz/front is
    # Caddy's own answer: neither is sent to bphome.
    assert not {"/healthz/home", "/healthz/front"} & set(m.group(1).split())
    block = block_of(text, "handle @home {")
    assert "@write not method GET HEAD" in block
    assert re.search(r'^\t\theader @write Allow "GET, HEAD"$', block, re.M)
    assert re.search(r'respond @write "method not allowed" 405', block)
    assert block.rstrip().endswith("reverse_proxy bphome:8180")
    # The home app is in another container: nothing is proxied to this container's loopback,
    # to bphome's loopback port, or to any gateway's health listener.
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "127.0.0.1" not in code and ":8001" not in code, code
    assert not re.search(r"reverse_proxy \S+:8099", text), "/healthz still goes to a gateway"
    assert set(re.findall(r"reverse_proxy (\S+)", code)) == {
        "bphome:8180", "event-router:8180", "a2a-gateway:8180"}


def test_caddy_answers_healthz_front_itself():
    """Milestone 3, slice S1: /healthz/front is answered by Caddy alone (GET and HEAD, 405 to
    anything else), with no upstream, so the front container's health is Caddy's own and
    not the home app's; the route comes before the home routes."""
    text = CADDYFILE.read_text()
    assert re.search(r"^\t@front_health path /healthz/front$", text, re.M)
    block = block_of(text, "handle @front_health {")
    assert [line.strip() for line in block.splitlines()] == [
        "handle @front_health {",
        "@write not method GET HEAD",
        'header @write Allow "GET, HEAD"',
        'respond @write "method not allowed" 405',
        'respond "front: ok: caddy answers" 200',
    ], block
    assert text.index("handle @front_health {") < text.index("handle @home {")
    code =[line for line in text.splitlines() if not line.lstrip().startswith("#")]
    assert [line.strip() for line in code if "/healthz/front" in line] == [
        "@front_health path /healthz/front"]


def test_each_service_api_goes_to_its_own_gateway():
    """Plan Revision 8, call 9: /api/<svc>/* goes to that service's own container, through its
    gateway's relay on :8180 (the prefix is stripped); no route names the old shared
    container."""
    text = CADDYFILE.read_text()
    routes = re.findall(r"^\thandle_path /api/([a-z0-9-]+)/\* \{\n\t\treverse_proxy (\S+)\n\t\}$",
                        text, re.M)
    assert routes == [("event-router", "event-router:8180")], routes
    assert "python-services" not in text


def test_front_health_check_asks_healthz_front():
    text = HEALTHCHECK.read_text()
    assert re.search(r'^DEFAULT_URL = "http://127\.0\.0\.1:8080/healthz/front"$', text, re.M)
