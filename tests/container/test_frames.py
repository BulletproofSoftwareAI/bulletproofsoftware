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

import re

import pytest

from compose_harness import SESSION_COOKIE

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
