"""Task 3.1: the setup-only gate against the running stack (Milestone 3 spec 2.2).

Until setup is complete (first start done, an admin record on bphome-data) the front door
answers the setup page, /healthz, the static files and Caddy's own /healthz/front, and
nothing else: every other path is 302 /setup, the service API is 503, an unknown Host is
421 and /auth/* is 404. The home app decides the same way when Caddy is not in between.
These tests start the stack without completing setup (``wait_healthy(setup=False)``), ask,
then complete it the way every other test does (``complete_setup`` and, since Task 3.2,
``login``: a page needs a session) and ask again. tests/unit/test_bphome_gate.py and test_front_routes.py pin
the same rules offline.
"""

from __future__ import annotations

import json
import subprocess
import time
import uuid

import pytest

from compose_harness import HarnessError, healthz_answer
from test_a2a_gateway import gateway_key
from test_compliance import summary_token
from test_docs_portal import portal_token
from test_event_router import JSON, event, router_token
from test_metrics_engine import read_secret
from test_runtime_security import secret as runtime_secret
from test_first_start import (STEPS, STEPS_IN_ORDER, assert_closed, blocked_first_start,
                              container, step_words, wait_setup_page)
from test_home import EVENTS_PATH, assert_opened, home_routes

pytestmark = pytest.mark.container

WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE", "OPTIONS")
# Spellings Caddy's matchers and the home app's router could read differently. (//setup is
# not here: Caddy's matcher takes it for /setup, and whether the home app then sees /setup,
# the open page itself, or //setup, the gate's 302, was not measured.)
ODD = ("/no-such-page", "//system", "/SYSTEM", "/%2Fsystem", "/system/", "/static/../system",
       "/static/%2e%2e/system", "/static/nope.css", "/Static/bphome.css", "/SETUP", "/setup/",
       "/setup/../system", "/healthz/home", "/HEALTHZ", "/login", "/auth",
       "/api/a2a-gateway/health", "/api/event-router")
FORGED = {"X-Forwarded-Uri": "/static/x", "X-Forwarded-Method": "GET",
          "X-Bp-Client-Ip": "127.0.0.1", "Cookie": "bp_session=anything"}
# The four signed-in service APIs (owner's ruling of 2026-11-19, "Sign-in on 4, keep 2"): the
# service, then a method and path that its own token check leaves open (health, readiness,
# the backfill route) or closes (its API), the spellings Caddy's matcher takes for them, and
# paths that climb out of event-router's prefix into theirs (Caddy's matcher cleans "..",
# encoded or not, so the signed-in route is the one that answers). The service is named,
# not read from the path, so every pair is sent with that service's own token too.
SIGNED_IN_APIS = (("runtime-security", "GET", "/api/runtime-security/health"),
                  ("runtime-security", "GET", "/api/runtime-security/api/security/dashboard"),
                  ("metrics-engine", "GET", "/api/metrics-engine/health"),
                  ("metrics-engine", "GET", "/api/metrics-engine/api/outcomes?period=24h"),
                  ("metrics-engine", "POST", "/api/metrics-engine/api/backfill/costs"),
                  ("docs-portal", "GET", "/docs/healthz"),
                  ("docs-portal", "GET", "/docs/"),
                  ("compliance", "GET", "/api/compliance/readyz"),
                  ("compliance", "GET", "/api/compliance/v1/summary"),
                  ("runtime-security", "GET", "/API/Runtime-Security/health"),
                  ("metrics-engine", "GET", "//api/metrics-engine/health"),
                  ("docs-portal", "GET", "/docs//healthz"),
                  ("compliance", "GET", "/api/%63ompliance/readyz"),
                  ("runtime-security", "GET", "/api/event-router/../runtime-security/health"),
                  ("runtime-security", "GET",
                   "/api/event-router/%2e%2e/runtime-security/health"),
                  ("metrics-engine", "POST",
                   "/api/event-router/../metrics-engine/api/backfill/costs"))
# event-router's token-free routes, closed by Caddy: the paths, a trailing slash, other
# cases, doubled slashes, encoded letters (Caddy's path matcher reads the decoded path) and
# dot segments, plain or encoded, that land on them (the matcher cleans the path).
ROUTER_CLOSED = ("/api/event-router/metrics", "/api/event-router/metrics/",
                 "/api/event-router/metrics?format=json", "/api/event-router/static",
                 "/api/event-router/static/", "/api/event-router/static/x",
                 "/API/Event-Router/METRICS", "/api/event-router/Static/x",
                 "/api/event-router//metrics", "//api/event-router/metrics",
                 "/api/event-router//static/x", "/api/event-router/%6detrics",
                 "/api/event-router/%6Detrics%2F", "/api/event-router%2Fmetrics",
                 "/api/event-router/%73tatic/x", "/api/event-router/./metrics",
                 "/api/event-router/x/../metrics", "/api/event-router/static/../metrics",
                 "/api/event-router/static/%2e%2e/metrics",
                 "/api/event-router/static/%2E%2E/metrics")
CADDY_404 = (404, "Not found")


def wait_open(stack, timeout_s: float = 60) -> None:
    """Sign in (Task 3.2) and wait until the overview answers the session."""
    stack.login()
    deadline = time.monotonic() + timeout_s
    while stack.http("/")[0] != 200:
        if time.monotonic() >= deadline:
            raise HarnessError(f"GET / is not 200 within {timeout_s}s of completing setup")
        time.sleep(1)


def test_all_paths_redirect_to_setup_before_complete(stack):
    """The release guard (plan.md:114): through Caddy, before an admin exists, every route,
    every unknown path and every odd spelling answers 302 /setup for GET and HEAD, and 302 or
    405 for a write method, never a page, whatever headers the client forges. Completing
    setup opens the same routes (so the redirect is the gate's, not a broken stack's)."""
    stack.wait_healthy(setup=False)
    pages = [p for p in home_routes() if p != "/healthz"]
    assert "/" in pages and "/system" in pages and EVENTS_PATH in pages
    for target in (*pages, *ODD, "/system?next=/static/x"):
        for method in ("GET", "HEAD"):
            for headers in ({}, FORGED, {"Accept": "text/event-stream"}):
                status, got, body = stack.raw(method, target, headers)
                assert (status, got.get("location"), body) == (302, "/setup", ""), \
                    (method, target, status, body[:200])
                assert "set-cookie" not in got, target
        for method in WRITE_METHODS:
            status, got, body = stack.raw(method, target, FORGED)
            if (method, target) in (("POST", "/login"), ("POST", "/setup")):
                # Task 3.2 and 3.3: a form's own path takes a post; without this origin's
                # token it is refused, signs nobody in and sets nothing up.
                assert status == 403 and "set-cookie" not in got, (status, got)
                continue
            assert status in (302, 405), (method, target, status)
            assert got.get("location") == "/setup" if status == 302 else \
                got.get("allow") in ("GET, HEAD", "GET, HEAD, POST"), (method, target, got)
            assert "<html" not in body.lower(), (method, target)
    # What stays open: the setup page (first start is done, nobody has set the stack up, so
    # it is the setup form, Task 3.3), the one-line health, the static files, Caddy's own
    # check.
    status, page = stack.http("/setup")
    assert status == 200 and "<h1>Set up BPS.ai</h1>" in page, page[-1500:]
    assert "Not installed in this build" not in page and step_words(page) == {}
    assert '<form method="post" action="/setup" class="form">' in page
    assert 'http-equiv="refresh"' not in page
    assert stack.http("/healthz") == healthz_answer(19)
    assert stack.http("/static/bphome.css")[0] == 200
    assert stack.http("/healthz/front") == (200, "front: ok: caddy answers")
    for method in WRITE_METHODS:
        status, got, body = stack.raw(method, "/setup")
        if method == "POST":
            # The form's own path takes a post; without this origin's token it is refused.
            assert status == 403 and "set-cookie" not in got, (status, got)
        else:
            assert (status, got.get("allow")) == (405, "GET, HEAD, POST"), (method, status, got)

    stack.complete_setup()
    wait_open(stack)
    for path in pages:
        status, headers, body = stack.fetch("GET", path)
        assert_opened(path, status, headers, body)
    # Setup is over: /setup sends the browser on to the sign-in page, or to the overview
    # when it carries the session.
    status, headers, body = stack.fetch("GET", "/setup", session=False)
    assert (status, dict(headers).get("Location"), body) == (303, "/login", "")
    status, headers, body = stack.fetch("GET", "/setup")
    assert (status, dict(headers).get("Location"), body) == (303, "/", "")
    # The odd spellings are no way around anything now either. Without a session each is
    # 302 /login (Task 3.2); with one each is a 404. (//system may be the System page
    # itself, which this set-up stack serves to a session: Caddy's matcher takes it for
    # /system, and the spelling it relays was not measured. /login is the open form.)
    for target in ODD:
        if target == "/login":
            continue
        status, got, body = stack.raw("GET", target)
        assert (status, got.get("location"), body) == (302, "/login", ""), (target, status)
        status, got, body = stack.raw("GET", target, session=True)
        if target == "//system":
            assert status in (200, 404), status
        else:
            assert status == 404 and "<html" not in body.lower(), (target, status)


def test_setup_shows_progress(stack_factory, tmp_path):
    """Milestone 3 spec 2.2, "Progress view": with first start held inside the Qdrant step
    (the kill test's override), /setup is the progress page: the Postgres step "Done", the
    Qdrant step "Waiting", the two stores' lights, the refresh. Once first start has
    finished the same page shows both steps "Done" and stops refreshing. With memory
    installed `up` waits for first start (owner ruling 2026-11-18), so the stack's `up` runs
    in the background and has returned, failed, after the kill, before the next one."""
    with blocked_first_start(stack_factory, tmp_path) as (stack, up):
        page = wait_setup_page(stack, f"1 of {len(STEPS_IN_ORDER)} steps done")
        assert "<h1>Setting up BPS.ai</h1>" in page
        assert ("<p>First start is preparing the databases. This page refreshes every 5 seconds."
                "</p>") in page
        assert page.count('<meta http-equiv="refresh" content="5">') == 1
        assert step_words(page) == {s: "Done" if s == "postgres-health-role" else "Waiting"
                                    for s in STEPS_IN_ORDER}, page[-1500:]
        assert "<p>If nothing changes for 5 minutes, run docker compose logs firststart.</p>" in page
        for light in ("postgres", "qdrant"):
            assert f'<li class="light" data-light="{light}" data-state="' in page, light
        assert page.count('data-light="') == 2 and "<nav" not in page and "<form" not in page.lower()
        assert_closed(stack, "first start is blocked")
        # Task 3.3 (spec 2.2): no setup is taken while first start runs, whatever is posted.
        status, got, body = stack.raw("POST", "/setup")
        assert (status, body) == (409, "First start has not finished.\n"), (status, body[:200])

        kill = subprocess.run(["docker", "kill", container(stack, "firststart")],
                              capture_output=True, text=True, timeout=60)
        assert kill.returncode == 0, kill.stderr
        assert up.wait(120) != 0, up.output()[-2000:]
        stack.up()
        assert stack.wait_exited("firststart") == 0, stack.logs("firststart")
        # Both steps done: the progress page is over and /setup is the setup form (Task 3.3).
        page = wait_setup_page(stack, 'data-setup="password"')
        assert step_words(page) == {} and "steps done" not in page, page[-1500:]
        assert 'http-equiv="refresh"' not in page and "Not installed in this build" not in page
        assert '<form method="post" action="/setup" class="form">' in page
        assert stack.raw("POST", "/setup")[0] == 403
        assert_closed(stack, "first start is done, nobody has set the stack up")


def test_api_paths_closed_until_setup(stack):
    """Spec open call 16: before setup is complete the service API routes answer 503, with or
    without the service's own token or key (Caddy asks the home app's /auth/ready first and
    relays nothing); after it, event-router answers its token as before. The four signed-in
    service APIs ask /auth/check (the owner's ruling of 2026-11-19), so before setup they
    get its answer, 302 /setup, like every page; event-router's closed /metrics is 503 like
    the rest of its route."""
    stack.wait_healthy(setup=False)
    token = router_token(stack)
    good = {**JSON, "Authorization": f"Bearer {token}"}
    cid = f"bp-test-{uuid.uuid4().hex}"
    closed = (503, "setup is not complete\n")
    assert stack.request("POST", "/api/event-router/events/sync", good, event(cid)) == closed
    assert stack.request("POST", "/api/event-router/events/sync", JSON, event(cid)) == closed
    assert stack.http("/api/event-router/health") == closed
    assert stack.request("GET", "/api/a2a-gateway/api/v1/agents", {"X-API-Key": "k" * 43}) == closed
    assert stack.http("/api/a2a-gateway/api/v1/agents") == closed
    assert stack.http("/api/event-router/metrics") == closed
    for _, method, target in SIGNED_IN_APIS:
        for headers in ({}, {"Authorization": "Bearer " + "x" * 43}):
            status, got, body = stack.raw(method, target, headers)
            assert (status, got.get("location"), body) == (302, "/setup", ""), \
                (method, target, status, body[:200])
    # Nothing reached event-router: its routing log has no such event once it is open.
    # (The service API needs setup to be complete, not a session: its own token is its key.)
    stack.complete_setup()
    wait_open(stack)
    status, body = stack.request("GET", f"/api/event-router/events?correlation_id={cid}",
                                 {"X-Router-Token": token})
    assert status == 200 and json.loads(body)["count"] == 0, (status, body[:300])
    status, body = stack.request("POST", "/api/event-router/events/sync", good, event(cid))
    assert status == 200 and json.loads(body)["status"] == "routed", (status, body[:300])
    assert stack.request("POST", "/api/event-router/events/sync", JSON, event(cid))[0] == 401
    assert stack.http("/api/a2a-gateway/api/v1/agents") == (401, "missing X-API-Key")
    assert token not in stack.logs(), "the event-router token appears in the stack's logs"


def test_api_bodies_have_no_front_door_limit(stack):
    """Caddy's 8 KB body limit is the four form paths' own (the Caddyfile, "handle @forms").
    A request to a service API route with a body over 8 KiB gets that service's own answer,
    as before Milestone 3, never Caddy's 413: event-router refuses it without its token
    (401, as it refuses a small one) and routes it with the token; a2a-gateway answers a
    wrong key itself. The same size on a form path is still 413."""
    stack.wait_healthy()
    token = router_token(stack)
    cid = f"bp-test-{uuid.uuid4().hex}"
    big = json.dumps({"category": "session", "type": "start", "source": "bp-test",
                      "payload": {"session_id": "bp-test", "working_directory": "/work",
                                  "note": "a" * 9000},
                      "correlation_id": cid}).encode()
    assert len(big) > 8192 > len(event(cid))
    path = "/api/event-router/events/sync"
    assert stack.request("POST", path, JSON, event(cid))[0] == 401
    status, body = stack.request("POST", path, JSON, big)
    assert status == 401, (status, body[:300])
    status, body = stack.request("POST", path, {**JSON, "Authorization": f"Bearer {token}"}, big)
    assert status != 413, "Caddy's form limit covers the event-router route"
    assert status == 200 and json.loads(body)["status"] == "routed", (status, body[:300])
    # The keyed a2a-gateway route: the gateway's own refusal of a key that is not its key,
    # the same for a small body and a large one.
    wrong = {**JSON, "X-API-Key": "k" * 43}
    small = stack.request("POST", "/api/a2a-gateway/mcp", wrong, b"{}")
    large = stack.request("POST", "/api/a2a-gateway/mcp", wrong,
                          json.dumps({"note": "a" * 9000}).encode())
    assert small[0] in (401, 403), small
    assert large[0] == small[0], (small, large[0], large[1][:300])
    # The limit is still there for a form: the same size on /login is Caddy's 413.
    status, _, _ = stack.raw("POST", "/login",
                             {"Content-Type": "application/x-www-form-urlencoded"},
                             body=b"pad=" + b"a" * 9000)
    assert status == 413, status
    assert token not in stack.logs(), "the event-router token appears in the stack's logs"


def test_unknown_host_refused(stack):
    """Spec 2.2 and open call 9: a request whose Host is not localhost, 127.0.0.1, ::1 or
    front (any port, any case) is 421 before anything else, so a web page that points its
    own name at 127.0.0.1 cannot reach /setup or anything behind it."""
    stack.wait_healthy(setup=False)
    refused = (421, "misdirected request")
    for host in ("rebind.example", "rebind.example:8080", "localhost.evil.example",
                 "localhost.", "127.0.0.1.:8080", "127.0.0.2", "bphome", "bphome:8180",
                 # W12 r1, finding 7: a port that is not digits (Caddy's header matcher would
                 # read a trailing * of http://{hostport} as a wildcard).
                 "localhost:*", "localhost:80*", "[::1]:*"):
        for target in ("/setup", "/", "/healthz", "/healthz/front", "/static/bphome.css",
                       "/api/event-router/health", "/auth/check"):
            status, _, body = stack.raw("GET", target, {"Host": host})
            assert (status, body) == refused, (host, target, status, body[:100])
    assert stack.raw("POST", "/setup", {"Host": "rebind.example"})[0] == 421
    for host in ("localhost", "LOCALHOST:8080", "127.0.0.1:1", "[::1]:8080", "front:8080"):
        status, _, body = stack.raw("GET", "/healthz/front", {"Host": host})
        assert (status, body) == (200, "front: ok: caddy answers"), (host, status)
        assert stack.raw("GET", "/setup", {"Host": host})[0] == 200, host


def test_auth_paths_not_routable(stack):
    """The home app's /auth/check, /auth/ready and /auth/docs-portal (Task 3.4) are Caddy's
    own questions (forward_auth): from outside, /auth/* is Caddy's 404 in every spelling,
    before and after setup, with no Location: the gate's answer, and docs-portal's token,
    never leave through this path (PR 62 security review, Low 1)."""
    stack.wait_healthy(setup=False)
    targets = ("/auth/check", "/auth/ready", "/auth/", "/auth/x", "//auth/check", "/AUTH/check",
               "/%61uth/ready", "/auth/check?x=1", "/auth/docs-portal", "//auth/docs-portal",
               "/AUTH/Docs-Portal", "/%61uth/docs-portal", "/auth/docs-portal?x=1")
    for done in (False, True):
        for target in targets:
            for method in ("GET", "HEAD", "POST"):
                status, got, body = stack.raw(method, target, {"Cookie": "bp_session=anything"})
                assert status == 404 and "location" not in got, (done, method, target, status)
                assert body in ("Not found", ""), (target, body[:100])
        if not done:
            stack.complete_setup()
            wait_open(stack)


# Runs in the front container with `python3 -I -c`: GET each target on the home app's relay,
# with a forged X-Forwarded-Uri, following nothing.
DIRECT = """
import http.client, json, sys
out = []
for target in sys.argv[1:]:
    c = http.client.HTTPConnection("bphome", 8180, timeout=10)
    c.request("GET", target, headers={"X-Forwarded-Uri": "/static/x", "X-Forwarded-Method": "GET"})
    r = c.getresponse()
    out.append([target, r.status, r.getheader("Location"), r.read().decode("utf-8", "replace")[:200]])
    c.close()
print(json.dumps(out))
"""


def direct(stack, targets: tuple[str, ...]) -> list[list]:
    proc = stack.exec("front", ["python3", "-I", "-c", DIRECT, *targets])
    assert proc.returncode == 0, proc.stderr[-1500:]
    return json.loads(proc.stdout)


def test_home_enforces_the_gate_without_caddy(stack):
    """Spec 2.2, "Bypass resistance" (a): the gate is the home app's own. A request from the
    front container straight to bphome:8180, with no Caddy matcher in between, gets the same
    302 /setup for a page, for the spellings Caddy treats as open (/SETUP, /Static/...) and
    for /auth/check, and 503 from /auth/ready; after setup the same requests, which carry no
    session, are sent to /login (test_login.py asks again with the session)."""
    stack.wait_healthy(setup=False)
    closed = ("/system", "/", "/SETUP", "/Static/bphome.css", "//system", "/static/../system",
              "/no-such-page", "/auth/check")
    for target, status, location, body in direct(stack, closed):
        assert (status, location, body) == (302, "/setup", ""), (target, status, body)
    assert direct(stack, ("/auth/ready",)) == [["/auth/ready", 503, None, "setup is not complete\n"]]
    assert direct(stack, ("/setup",))[0][1] == 200
    stack.complete_setup()
    wait_open(stack)
    for target, status, location, body in direct(stack, ("/system", "/auth/check", "/SETUP")):
        assert (status, location, body) == (302, "/login", ""), (target, status, location)
    assert direct(stack, ("/auth/ready",))[0][1:3] == [204, None]
    assert direct(stack, ("/setup",))[0][1:3] == [303, "/login"]


def test_four_service_apis_need_the_sign_in(stack):
    """Codex audit run 1 of main (HIGH) and the owner's ruling of 2026-11-19, "Sign-in on 4,
    keep 2". After setup, runtime-security, metrics-engine, docs-portal and compliance answer
    a request without a session with the sign-in gate's 302 /login, as every signed-in path
    does, whatever it carries: none of their health and readiness answers, and not
    metrics-engine's open backfill route. The service's own token alone opens nothing (each
    service file checks that a session without the token is the service's 401 and a session
    with it is 200; docs-portal's, since Task 3.4, that the session alone is 200, the front
    door supplying the token, and that a forged one is stripped). event-router's /metrics and /static/* are Caddy's 404 in every spelling,
    with the token and a session, so they are never relayed. The two token-only APIs still
    answer their token with no session: event-router routes an event, a2a-gateway lists its
    agents."""
    stack.wait_healthy()
    tokens = {"runtime-security": {"X-Security-Token": runtime_secret(stack, "admin-token")},
              "metrics-engine": {"Authorization": "Bearer "
                                 + read_secret(stack, "metrics-engine", "api-token")},
              "docs-portal": {"X-Docs-Token": portal_token(stack)},
              "compliance": {"Authorization": f"Bearer {summary_token(stack)}"}}
    assert {service for service, _, _ in SIGNED_IN_APIS} == set(tokens)
    for service, method, target in SIGNED_IN_APIS:
        own = tokens[service]
        assert own and all(own.values()), (service, target)
        for headers in ({}, {"Cookie": "bp_session=anything"}, own, {**own, **FORGED}):
            status, got, body = stack.raw(method, target, {**JSON, **headers})
            assert (status, got.get("location"), body) == (302, "/login", ""), \
                (method, target, sorted(headers), status, body[:200])
            assert "set-cookie" not in got, (method, target)

    token = router_token(stack)
    good = {**JSON, "Authorization": f"Bearer {token}"}
    for target in ROUTER_CLOSED:
        for headers, session in (({}, False), (good, False), (good, True),
                                 ({"X-Router-Token": token}, True)):
            status, got, body = stack.raw("GET", target, headers, session=session)
            assert (status, body) == CADDY_404, (target, sorted(headers), session, status,
                                                 body[:200])
    # The token-only APIs answer their token without a session, as before.
    cid = f"bp-test-{uuid.uuid4().hex}"
    status, _, body = stack.raw("POST", "/api/event-router/events/sync", good, body=event(cid))
    assert status == 200 and json.loads(body)["status"] == "routed", (status, body[:300])
    status, _, body = stack.raw("GET", f"/api/event-router/events?correlation_id={cid}",
                                {"X-Router-Token": token})
    assert status == 200 and json.loads(body)["count"] == 1, (status, body[:300])
    assert stack.raw("POST", "/api/event-router/events/sync", JSON, body=event(cid))[0] == 401
    status, _, body = stack.raw("GET", "/api/event-router/health")
    assert status == 200 and json.loads(body)["status"] == "ok", (status, body[:300])
    key = gateway_key(stack)
    status, _, body = stack.raw("GET", "/api/a2a-gateway/api/v1/agents", {"X-API-Key": key})
    assert (status, json.loads(body)) == (200, {"agents": [], "count": 0}), (status, body[:300])
    assert stack.raw("GET", "/api/a2a-gateway/api/v1/agents")[0::2] == (401, "missing X-API-Key")
    logs = stack.logs()
    assert token not in logs and key not in logs, "a service token appears in the stack's logs"
