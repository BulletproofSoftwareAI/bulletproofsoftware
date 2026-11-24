"""The full views inside the home app's frame (the owner's ruling W12, 2026-11-23), on a
running stack: memory's dashboard at /memory/*, bpcd's portal at /compliance/* and the docs
portal at /docs/*, each through the front door's frame route (images/front/rootfs/etc/caddy/
Caddyfile, step 7; tests/unit/test_front_routes.py pins the statements).

- Without a session every one is the sign-in gate's 302 /login, whatever identity header the
  client sends (Caddy removes X-Bp-* first; the identity comes only from the home app).
- With a session each answers its own page, framable by this origin only (frame-ancestors
  'self', X-Frame-Options SAMEORIGIN).
- The coordinator's conditions for the compliance POST check (2026-11-23): a POST with no
  Origin, Origin "null", another port or a lookalike host is Caddy's 403; the exact Origin
  passes, with Origin removed before bpcd (bpcd then accepts the form's CSRF token, which it
  would refuse beside a port it was not told); and without the CSRF token bpcd itself refuses.
"""

from __future__ import annotations

import base64
import re
import secrets
import time

import pytest

from compose_harness import OLLAMA_STUB_FILE, SESSION_COOKIE, totp_code
from test_lights import with_required_models

FORBIDDEN_ORIGIN = "forbidden origin"
NOT_FROM_PORTAL = "This decision was not submitted from the portal."
CSRF_FIELD = re.compile(r'name="csrf" value="([A-Za-z0-9_-]{20,})"')
BPC_COOKIE = re.compile(r"bpc_session=([A-Za-z0-9_-]{20,})")


def framed(headers) -> bool:
    got = {k.lower(): v for k, v in (headers.items() if hasattr(headers, "items") else headers)}
    return (got.get("x-frame-options") == "SAMEORIGIN"
            and "frame-ancestors 'self'" in got.get("content-security-policy", ""))


def origin_of(stack) -> tuple[str, str]:
    _, port = stack.front()
    return f"localhost:{port}", f"http://localhost:{port}"


def gate_refuses_forged_identities(stack, paths) -> None:
    """The TRUST HEADER GATE's part 1 (docs/trust.md): without a home session every path is
    the gate's 302 /login, with or without a forged identity header."""
    stack.wait_healthy()
    for path in paths:
        status, headers, body = stack.fetch("GET", path, session=False)
        assert (status, dict(headers).get("Location")) == (302, "/login"), (path, status)
        # A forged identity header is removed before the question: still the gate.
        for forged in ({"X-Bp-User": "admin"}, {"X-Bp-Identity": "v1.9999999999.YQ.x"}):
            status, headers, _ = stack.fetch("GET", path, forged, session=False)
            assert (status, dict(headers).get("Location")) == (302, "/login"), (path, forged)


def test_memory_dashboard_rejects_forged_header_from_outside(stack):
    gate_refuses_forged_identities(stack, ("/memory/", "/memory/static/vendor/README.md",
                                           "/memory/api/stats"))


def test_compliance_rejects_forged_header_from_outside(stack):
    gate_refuses_forged_identities(stack, ("/compliance/", "/compliance/policies"))


def test_docs_portal_frame_needs_the_home_session(stack):
    gate_refuses_forged_identities(stack, ("/docs/",))


def test_memory_dashboard_reachable_after_home_login_without_second_login(stack):
    """The dashboard's pages under /memory/, read-only, with no dashboard sign-in."""
    stack.wait_healthy()
    status, headers, body = stack.fetch("GET", "/memory/")
    assert status == 200, (status, body[:300])
    assert framed(headers), headers
    assert not [v for k, v in headers if k.lower() == "set-cookie"], headers
    # Every link and script the dashboard writes stays under the prefix.
    links = re.findall(r'(?:href|src)="(/[^"]*)"', body)
    assert links and all(link.startswith("/memory/") or link == "/memory" for link in links), links
    status, _, _ = stack.fetch("GET", "/memory/static/vendor/README.md")
    assert status == 200
    # Read-only: a write method is Caddy's 405, and memory's search takes a POST only from
    # this origin.
    status, _, _ = stack.fetch("DELETE", "/memory/api/memories/x")
    assert status == 405
    host, origin = origin_of(stack)
    status, _, body = stack.raw("POST", "/memory/api/search",
                                {"Host": host, "Origin": "http://evil.example",
                                 "Content-Type": "application/json"}, session=True, body=b"{}")
    assert (status, body.strip()) == (403, FORBIDDEN_ORIGIN)


def test_compliance_reachable_after_home_login_without_second_login(stack):
    """bpcd's portal under /compliance/, signed in by the frame's assertion alone."""
    stack.wait_healthy()
    status, headers, body = stack.fetch("GET", "/compliance/")
    assert status == 200, (status, body[:300])
    assert framed(headers), headers
    # Its API and health stay off this route.
    for path in ("/compliance/v1/summary", "/compliance/readyz", "/compliance/healthz"):
        status, _, _ = stack.fetch("GET", path)
        assert status == 404, path
    # A POST outside bpcd's own write paths is 405.
    host, origin = origin_of(stack)
    status, _, _ = stack.raw("POST", "/compliance/login", {"Host": host, "Origin": origin},
                             session=True, body=b"")
    assert status == 405


@pytest.mark.parametrize("origin", [None, "null", "other port", "lookalike host", "suffix",
                                    "https"])
def test_a_compliance_post_needs_exactly_this_origin(stack, origin):
    stack.wait_healthy()
    host, own = origin_of(stack)
    _, port = stack.front()
    value = {None: None, "null": "null", "other port": f"http://localhost:{port + 1}",
             "lookalike host": f"http://localhost.evil.example:{port}",
             "suffix": f"{own}.evil.example", "https": f"https://localhost:{port}"}[origin]
    headers = {"Host": host, "Content-Type": "application/x-www-form-urlencoded"}
    if value is not None:
        headers["Origin"] = value
    status, _, body = stack.raw("POST", "/compliance/gates/no-such-gate/decide", headers,
                                session=True, body=b"decision=approve")
    assert (status, body.strip()) == (403, FORBIDDEN_ORIGIN), (origin, status, body[:200])


def test_the_exact_origin_passes_and_bpcd_still_wants_its_csrf_token(stack):
    stack.wait_healthy()
    host, origin = origin_of(stack)
    form = {"Host": host, "Origin": origin, "Content-Type": "application/x-www-form-urlencoded"}
    # Without bpcd's CSRF token: bpcd's own refusal, not the front door's.
    status, _, body = stack.raw("POST", "/compliance/gates/no-such-gate/decide", form,
                                session=True, body=b"decision=approve")
    assert status == 403 and NOT_FROM_PORTAL in body and FORBIDDEN_ORIGIN not in body, body[:300]
    # With it: past bpcd's form check (its Origin comparison included, which a forwarded
    # Origin on this stack's port would fail), to the gate lookup.
    status, headers, page = stack.fetch("GET", "/compliance/")
    cookie = next((m.group(1) for k, v in headers if k.lower() == "set-cookie"
                   for m in [BPC_COOKIE.search(v)] if m), None)
    token = None
    for path in ("/compliance/", "/compliance/policies", "/compliance/gates"):
        both = f"{SESSION_COOKIE}={stack.session}; bpc_session={cookie}"
        status, _, page = stack.fetch("GET", path, {"Cookie": both} if cookie else None)
        m = CSRF_FIELD.search(page)
        if m:
            token = m.group(1)
            break
    assert cookie and token, "no bpcd session cookie or CSRF field on the portal's pages"
    status, _, body = stack.raw("POST", "/compliance/gates/no-such-gate/decide",
                                {**form, "Cookie": f"{SESSION_COOKIE}={stack.session}; "
                                                    f"bpc_session={cookie}"},
                                body=f"decision=approve&csrf={token}".encode())
    assert status == 404 and "No such gate." in body, (status, body[:300])


def test_the_docs_portal_moved_to_docs(stack):
    stack.wait_healthy()
    status, headers, _ = stack.fetch("GET", "/docs/")
    assert status == 200 and framed(headers), headers
    status, _, _ = stack.fetch("GET", "/api/docs-portal/")
    assert status == 404


# --- Review W12 r1, finding 5: forged identities beside a session, and straight to bpcd ----


def test_a_forged_identity_beside_a_session_is_replaced(stack):
    """With a home session, a forged X-Bp-User or X-Bp-Identity never reaches the component:
    the front door removes X-Bp-* and the home app's answer sets the one value. The
    dashboard honours X-Bp-User only for DASHBOARD_USER (admin), and bpcd only exactly one
    valid assertion, so a forged value that got through (alone or beside the real one)
    would be refused there; the 200s show it did not."""
    stack.wait_healthy()
    for forged in ({"X-Bp-User": "mallory"}, {"X-Bp-User": ""}):
        status, _, body = stack.fetch("GET", "/memory/api/stats", forged)
        assert status == 200, (forged, status, body[:300])
    for forged in ({"X-Bp-Identity": "v1.9999999999.YQ.x"}, {"X-Bp-Identity": ""}):
        status, headers, body = stack.fetch("GET", "/compliance/", forged)
        assert status == 200, (forged, status, dict(headers).get("Location"), body[:300])


# Runs in bphome's container (uid 7108, which holds init's copy of compliance's identity key,
# /secrets/bphome/compliance-identity-key: shared-secrets "compliance identity-key bphome")
# and calls compliance's gateway directly, past the front door: only an exact,
# unexpired assertion for admin@localhost under that key opens bpcd's portal. Prints names
# and statuses only, never the key or an assertion.
DIRECT_IDENTITY = r"""
import base64, hashlib, hmac, http.client, time
raw = open("/secrets/bphome/compliance-identity-key").read().strip()
mac_key = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
def b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()
def mint(subject, exp, k=mac_key, audience="compliance"):
    msg = f"bp-identity/v1\n{audience}\n{exp}\n{subject}".encode()
    return f"v1.{exp}.{b64(subject.encode())}.{b64(hmac.new(k, msg, hashlib.sha256).digest())}"
now = int(time.time())
cases = [("none", None),
         ("unsigned", f"v1.{now + 60}.{b64(b'admin@localhost')}.{b64(bytes(32))}"),
         ("another key", mint("admin@localhost", now + 60, bytes(32))),
         ("another subject", mint("mallory@localhost", now + 60)),
         ("expired", mint("admin@localhost", now - 5)),
         ("another audience", mint("admin@localhost", now + 60, audience="memory")),
         ("good", mint("admin@localhost", now + 60))]
for name, value in cases:
    c = http.client.HTTPConnection("compliance", 8180, timeout=15)
    c.request("GET", "/", headers={"X-Bp-Identity": value} if value else {})
    r = c.getresponse()
    r.read()
    print(f"{name}|{r.status}|{r.getheader('location') or ''}")
"""


def test_bpcd_itself_refuses_an_unsigned_or_wrong_identity(stack):
    """docs/trust.md, W12: the assertion is checked by bpcd, not only kept out by the front
    door. Straight to compliance's gateway from bphome: no header, an unsigned one, one
    under another key, for another subject or another audience, or expired is the sign-in
    redirect; the exact one opens the portal (the positive control)."""
    stack.wait_healthy()
    proc = stack.exec("bphome", ["python3", "-I", "-c", DIRECT_IDENTITY])
    assert proc.returncode == 0, proc.stderr[-500:]
    got = {name: (int(status), location) for name, status, location in
           (line.split("|") for line in proc.stdout.strip().splitlines())}
    assert got.pop("good")[0] == 200, proc.stdout
    assert len(got) == 6, proc.stdout
    for name, (status, location) in got.items():
        assert status == 303 and location.endswith("/login"), (name, status, location)


# --- Review W12 r1, finding 8: one authenticator entry (W12c) ------------------------------

PY = "/opt/bp/compliance/venv/bin/python3"
# Runs in compliance's container as its own user (7104, with the step-up group 7018 the
# compose file adds), through bpcd dev14's own reader and check: reads
# /secrets/step-up/totp-secret as bpcd's step-up does, and checks each code given. Prints
# one word per code, never the file's content.
STEP_UP_CHECK = r"""
import sys
from bpc.server.auth import verify_totp
from bpc.server.secretfile import read_totp_secret_file
step_up_key = read_totp_secret_file("/secrets/step-up/totp-secret", encoding="base32")
for code in sys.argv[1:]:
    print("accepted" if verify_totp(step_up_key, code, last_step=None) is not None else "refused")
"""


@pytest.fixture
def formed_stack(stack_factory, tmp_path):
    """Set up through the real form (as test_memory_dashboard's ollama_stack): setup writes
    the step-up copy, which a seeded admin record alone does not until the next start."""
    stack = stack_factory(extra_files=[OLLAMA_STUB_FILE, with_required_models(tmp_path)])
    stack.wait_healthy(setup=False)
    stack.setup_through_form()
    return stack


def random_key() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def test_bpcd_checks_step_up_codes_against_the_home_app_s_totp_key(formed_stack):
    """W12c ("One shared secret"): bpcd dev14 reads bphome's 0440 copy (group step-up) with
    its own file rules, and a code of the admin's TOTP key, the one the dashboard's sign-in
    takes, is accepted; a code of another key is refused."""
    stack = formed_stack
    listing = stack.exec("bphome", ["ls", "-ln", "/secrets/step-up"])
    assert listing.returncode == 0, listing.stderr
    assert re.search(r"^-r--r----- +1 +7108 +7018 .* totp-secret$", listing.stdout, re.M), \
        listing.stdout
    mine = stack.next_code()
    theirs = totp_code(random_key(), int(time.time() // 30))
    while theirs == mine:  # one chance in a million: draw again
        theirs = totp_code(random_key(), int(time.time() // 30))
    proc = stack.exec("compliance", [PY, "-I", "-c", STEP_UP_CHECK, mine, theirs])
    assert proc.returncode == 0, proc.stderr[-500:]
    assert proc.stdout.split() == ["accepted", "refused"], proc.stdout


# --- TRUST HEADER GATE security review, finding 3: the dashboard's allow list --------------

# One request to memory-dashboard's gateway with X-Bp-User: admin, as a container would send
# it; prints the status line, or what refused it.
DASHBOARD_AS_ADMIN = r"""
import socket
try:
    s = socket.create_connection(("memory-dashboard", 8180), timeout=5)
    s.sendall(b"GET /api/stats HTTP/1.1\r\nHost: memory-dashboard\r\nX-Bp-User: admin\r\n"
              b"Connection: close\r\n\r\n")
    s.settimeout(10)
    out = b""
    while chunk := s.recv(65536):
        out += chunk
    print(out.split(b"\r\n", 1)[0].decode("latin-1") or "closed")
except OSError as exc:
    print(type(exc).__name__)
"""


def test_only_front_and_bphome_reach_the_dashboard_with_the_header(stack):
    """docs/trust.md, W12: the dashboard honours X-Bp-User from any loopback peer, and every
    relayed request arrives from 127.0.0.1, so its gateway's allow list (front,bphome) is
    the boundary. bphome gets the dashboard's 200 (the positive control); the terminal
    (workspace, the agent's container), a service (metrics-engine) and the relay get no
    answer."""
    stack.wait_healthy()
    inside = stack.exec("bphome", ["python3", "-I", "-c", DASHBOARD_AS_ADMIN])
    assert inside.returncode == 0 and inside.stdout.startswith("HTTP/1.1 200"), inside.stdout
    for service, python in (("workspace", "python3"), ("metrics-engine", "python3"),
                            ("ollama-relay", "/usr/bin/python3")):
        proc = stack.exec(service, [python, "-I", "-c", DASHBOARD_AS_ADMIN])
        assert proc.returncode == 0, (service, proc.stderr[-300:])
        assert not proc.stdout.startswith("HTTP/"), (service, proc.stdout)


def test_the_docs_route_asks_the_gate_before_its_own_404_and_405(stack):
    """Task 3.2's rule on /docs/* as on /memory/* and /compliance/* (coordinator ruling (i),
    2026-11-23): without a session a client learns nothing about the route, so a path outside
    the portal's pages, a POST and an unknown page are all the gate's 302 /login; with one,
    the route's own 404 (a path that is not the portal's) and 405 (any method but GET and
    HEAD) still hold."""
    stack.wait_healthy()
    for path in ("/docs/oauth2-redirect", "/docs/redoc", "/docs/openapi.json", "/docs/p/x"):
        status, headers, _ = stack.fetch("GET", path, session=False)
        assert (status, dict(headers).get("Location")) == (302, "/login"), (path, status)
    status, headers, _ = stack.raw("POST", "/docs/p/x", session=False, body=b"")
    assert (status, headers.get("location")) == (302, "/login"), status
    for path in ("/docs/oauth2-redirect", "/docs/redoc", "/docs/openapi.json"):
        status, _, _ = stack.fetch("GET", path)
        assert status == 404, (path, status)
    status, headers, _ = stack.raw("POST", "/docs/p/x", session=True, body=b"")
    assert status == 405 and headers.get("allow") == "GET, HEAD", (status, headers)

