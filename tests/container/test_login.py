"""Task 3.2: sign-in against the running stack (Milestone 3 spec 2.3 and 2.4).

Through Caddy on the published port, with the admin the harness seeds (a real argon2id
hash and TOTP key, compose_harness.new_admin) and codes computed by the harness's own RFC
6238 lines: the password and the code are both needed, five failures lock the address
out, sessions end on sign-out and on a restart of the home app, a form post from another
origin is refused, and no secret reaches a command line, an environment or a log.
tests/unit/test_bphome_login.py pins the same rules offline, straight on the app.

Not run in the lane that wrote them (no stack may be started there): they were written
against the offline behaviour and parse; the first run on a stack is their real test.
"""

from __future__ import annotations

import json
import re
import time

import pytest

from compose_harness import (CSRF_COOKIE, SESSION_COOKIE, HarnessError, cookie_from, healthz_problem,
                             totp_code)
from test_first_start import container
from test_home import EVENTS_PATH, assert_opened, home_routes

pytestmark = pytest.mark.container

WRONG = "That password or code is not right."
EXPIRED = "This form expired. Reload the page and try again."
AUDIT_LINE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z bphome "
                        r"[a-z-]+( reason=[a-z-]+)? ip=([0-9a-f.:]+|invalid)$")
# A password that is plainly not the stack's admin's (that one is random per stack).
NOT_THE_PASSWORD = "EXAMPLE other passphrase 2"


def attempt(stack, password: str, code: str, headers: dict[str, str] | None = None):
    """One POST /login as a browser on this origin: (status, headers, page)."""
    cookie, token = stack.form("/login")
    return stack.post_form("/login", {"csrf": token, "password": password, "code": code},
                           f"{CSRF_COOKIE}={cookie}", headers)


def wait_home(stack, timeout_s: float = 120) -> None:
    """After a restart of bphome: wait until the front door answers the sign-in form."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            if stack.http("/login", session=False)[0] == 200:
                return
        except HarnessError:
            stack._front = None
        if time.monotonic() >= deadline:
            raise HarnessError(f"/login did not answer within {timeout_s}s of the restart")
        time.sleep(1)


def audit_lines(stack) -> list[str]:
    proc = stack.exec("bphome", ["cat", "/data/bphome/audit.log"])
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.splitlines()


def test_login_requires_totp(stack):
    """Plan.md:658, the release guard (plan.md:114): the right password with a wrong code,
    and a wrong password with the right code, sign nobody in and get one sentence; the
    right pair gets a session, lands on / and opens the pages; the code does not work a
    second time."""
    stack.wait_healthy(setup=False)
    stack.complete_setup()
    admin = stack.admin
    key = admin.record.totp_secret
    step = int(time.time() // 30)
    wrong_code = "000000" if totp_code(key, step) != "000000" else "111111"
    pages = []
    for password, code in ((admin.password, wrong_code), (admin.password, ""),
                           (NOT_THE_PASSWORD, totp_code(key, step))):
        status, headers, page = attempt(stack, password, code)
        assert status == 401 and WRONG in page, (status, page[-600:])
        assert cookie_from(headers, SESSION_COOKIE) is None
        assert admin.password not in page
        pages.append(re.sub(r'name="csrf" value="[^"]+"', "", page))
    assert len(set(pages)) == 1
    assert stack.http("/")[0] == 302
    value = stack.login()
    assert stack.http("/")[0] == 200 and stack.http("/system")[0] == 200
    assert stack.fetch("GET", "/", session=False)[0] == 302
    # The code that signed in is used up, even with the right password.
    used = totp_code(key, stack._last_step)
    status, headers, page = attempt(stack, admin.password, used)
    assert status == 401 and WRONG in page and cookie_from(headers, SESSION_COOKIE) is None
    assert value not in stack.logs() and admin.password not in stack.logs()


def test_setup_complete_unlocks_routes(stack):
    """Spec S5 (plan.md:674): after setup every page is 200 with the session and 302 /login
    without one, /setup is over (303 /login; 303 / with the session), and the sign-in page
    itself is open (303 / with the session). The approvals list (Task 5.2) is one of them:
    what waits for approval is never readable without a session, live stream or not."""
    stack.wait_healthy()
    pages = [p for p in home_routes() if p != "/healthz"]
    assert EVENTS_PATH in pages
    for path in pages:
        status, headers, body = stack.fetch("GET", path)
        assert_opened(path, status, headers, body)
        for accept in ({}, {"Accept": "text/event-stream"}):
            status, headers, body = stack.fetch("GET", path, accept, session=False)
            assert (status, dict(headers).get("Location"), body) == (302, "/login", ""), \
                (path, accept, status)
            status, headers, body = stack.fetch("GET", path,
                                                {"Cookie": "bp_session=anything", **accept})
            assert (status, dict(headers).get("Location"), body) == (302, "/login", ""), \
                (path, accept, status)
    # /setup is over and the sign-in form is for someone who is not signed in: with the
    # session both send the browser to the overview.
    for session, location in ((True, "/"), (False, "/login")):
        status, headers, body = stack.fetch("GET", "/setup", session=session)
        assert (status, dict(headers).get("Location"), body) == (303, location, "")
    status, body = stack.http("/login", session=False)
    assert status == 200 and 'action="/login"' in body
    status, headers, body = stack.fetch("GET", "/login")
    assert (status, dict(headers).get("Location"), body) == (303, "/", "")
    for target in ("/no-such-page", "//system", "/SYSTEM", "/%2Fsystem", "/static/../system"):
        status, got, body = stack.raw("GET", target)
        assert (status, got.get("location"), body) == (302, "/login", ""), (target, status)
    # Open without a session; M4 slice S9: a whole test stack's answer (the terminal amber).
    assert healthz_problem(stack.config(), *stack.http("/healthz", session=False)) is None
    assert stack.http("/static/bphome.css", session=False)[0] == 200


def test_rate_limit_after_5_failures(stack):
    """Plan.md:659, spec 2.4: the sixth sign-in inside 15 minutes is 429 with the minutes,
    even with the right password and code; the counter is on the data volume, so it holds
    across `docker compose restart bphome`. (Every client of the published port shares one
    address, the one Docker hands host traffic over from: spec 2.4, F4.)"""
    stack.wait_healthy(setup=False)
    stack.complete_setup()
    for n in range(5):
        status, _, page = attempt(stack, NOT_THE_PASSWORD, "000000")
        assert status == 401 and WRONG in page, (n, status)
    status, headers, page = attempt(stack, stack.admin.password, stack.next_code())
    assert status == 429, (status, page[-600:])
    assert re.search(r"Too many failed sign-ins\. Try again in 1[45] minutes\.", page), page[-600:]
    assert cookie_from(headers, SESSION_COOKIE) is None and dict(headers).get("Retry-After")
    counted = stack.exec("bphome", ["cat", "/data/bphome/login-failures.json"]).stdout
    assert len(json.loads(counted)) == 1 and len(next(iter(json.loads(counted).values()))) == 5
    assert stack.compose("restart", "bphome").returncode == 0
    wait_home(stack)
    status, _, page = attempt(stack, stack.admin.password, stack.next_code())
    assert status == 429 and "Too many failed sign-ins." in page, (status, page[-600:])
    events = [line.split(" bphome ")[1].split(" ip=")[0] for line in audit_lines(stack)]
    assert events == ["login-failed reason=credentials"] * 5 + ["login-failed reason=rate-limited"] * 2


def test_failed_login_logged(stack):
    """Plan.md:661: one failed sign-in leaves one line `login-failed reason=credentials
    ip=<address>` in `docker compose logs bphome` and in audit.log on the data volume
    (0600, the home app's uid); neither holds the password or the code."""
    stack.wait_healthy(setup=False)
    stack.complete_setup()
    code = "135790"
    status, _, _ = attempt(stack, NOT_THE_PASSWORD, code)
    assert status == 401
    lines = audit_lines(stack)
    assert len(lines) == 1 and AUDIT_LINE.fullmatch(lines[0]), lines
    assert " bphome login-failed reason=credentials ip=" in lines[0]
    address = lines[0].rsplit("ip=", 1)[1]
    assert address != "invalid", "Caddy did not report the client address"
    logged = [line for line in stack.logs("bphome").splitlines() if " bphome login-" in line]
    assert logged == lines
    for text in (stack.logs(), "\n".join(lines)):
        assert NOT_THE_PASSWORD not in text and code not in text
    stat = stack.exec("bphome", ["stat", "-c", "%u %g %a", "/data/bphome/audit.log"])
    assert stat.stdout.split() == ["7108", "7108", "600"], stat.stdout
    stack.login()
    assert audit_lines(stack)[-1].split(" bphome ")[1] == f"login-ok ip={address}"


def test_forged_client_ip_header_ignored(stack):
    """Spec 2.4: a client-sent X-Bp-Client-Ip (or any other forwarding header) does not
    choose the bucket: Caddy removes it and sets the peer address. Five failures that each
    claim another address still lock the one real address out."""
    stack.wait_healthy(setup=False)
    stack.complete_setup()
    for n in range(5):
        forged = {"X-Bp-Client-Ip": f"198.51.100.{n}", "X-Forwarded-For": f"198.51.100.{n}",
                  "X-Real-Ip": f"198.51.100.{n}"}
        assert attempt(stack, NOT_THE_PASSWORD, "000000", forged)[0] == 401, n
    status, _, page = attempt(stack, stack.admin.password, stack.next_code(),
                              {"X-Bp-Client-Ip": "203.0.113.9"})
    assert status == 429, (status, page[-600:])
    addresses = {line.rsplit("ip=", 1)[1] for line in audit_lines(stack)}
    assert len(addresses) == 1 and not any(a.startswith(("198.51.100.", "203.0.113."))
                                           for a in addresses), addresses
    counted = json.loads(stack.exec("bphome", ["cat", "/data/bphome/login-failures.json"]).stdout)
    assert list(counted) == sorted(addresses)


def test_cookie_attributes(stack):
    """Spec 2.3, as the browser receives them through Caddy: bp_session is HttpOnly,
    SameSite=Strict, Path=/, Max-Age=43200, without Secure (plain HTTP on 127.0.0.1) and
    without Domain; bp_csrf likewise, without Max-Age."""
    stack.wait_healthy(setup=False)
    stack.complete_setup()
    status, headers, _ = stack.fetch("GET", "/login", session=False)
    cookies = [v for k, v in headers if k.lower() == "set-cookie"]
    assert status == 200 and len(cookies) == 1
    assert re.fullmatch(r"bp_csrf=[A-Za-z0-9_-]{43}; HttpOnly; SameSite=Strict; Path=/", cookies[0])
    cookie, token = stack.form("/login")
    status, headers, _ = stack.post_form(
        "/login", {"csrf": token, "password": stack.admin.password, "code": stack.next_code()},
        f"{CSRF_COOKIE}={cookie}")
    cookies = [v for k, v in headers if k.lower() == "set-cookie"]
    assert status == 303 and len(cookies) == 1
    assert re.fullmatch(r"bp_session=[A-Za-z0-9_-]{43}\.[A-Za-z0-9_-]{43}; HttpOnly; "
                        r"SameSite=Strict; Path=/; Max-Age=43200", cookies[0])
    # Nothing else on the origin sets either cookie.
    for path in ("/healthz", "/static/bphome.css", "/healthz/front", "/api/event-router/health"):
        _, headers, _ = stack.fetch("GET", path, session=False)
        assert not [v for k, v in headers if k.lower() == "set-cookie"], path


def sign_out_token(stack) -> str:
    status, page = stack.http("/system")
    token = re.search(r'<form method="post" action="/logout" class="signout">'
                      r'<input type="hidden" name="csrf" value="([A-Za-z0-9_-]{43})">', page)
    assert status == 200 and token, "no sign-out control on a signed-in page"
    return token.group(1)


def test_logout_ends_session(stack):
    """Spec 2.3 "Logout": POST /logout with the session's token forgets the session, clears
    the cookie and goes to /login; the old cookie then opens nothing."""
    stack.wait_healthy()
    session = f"{SESSION_COOKIE}={stack.session}"
    token = sign_out_token(stack)
    # Without the token, or from another origin, nothing is ended.
    for fields, headers in (({}, None), ({"csrf": "A" * 43}, None),
                            ({"csrf": token}, {"Origin": "http://example.invalid"})):
        status, _, page = stack.post_form("/logout", fields, session, headers)
        assert status == 403 and EXPIRED in page, (fields, status)
        assert stack.http("/system")[0] == 200
    status, headers, body = stack.post_form("/logout", {"csrf": token}, session)
    assert (status, dict(headers).get("Location"), body) == (303, "/login", "")
    assert [v for k, v in headers if k.lower() == "set-cookie"] == [
        "bp_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"]
    status, headers, _ = stack.fetch("GET", "/system")  # still sends the old cookie
    assert (status, dict(headers).get("Location")) == (302, "/login")
    assert audit_lines(stack)[-1].split(" bphome ")[1].startswith("logout ip=")
    status, got, _ = stack.raw("GET", "/logout", session=True)
    assert status == 405 and got.get("allow") == "POST"


def test_restart_ends_sessions(stack):
    """Spec 2.6, D9: `docker compose restart bphome` signs everyone out (the table is in
    memory); the admin, the used code and the audit log are still there, and a new sign-in
    works."""
    stack.wait_healthy()
    assert stack.http("/system")[0] == 200
    before = audit_lines(stack)
    assert stack.compose("restart", "bphome").returncode == 0
    wait_home(stack)
    status, headers, _ = stack.fetch("GET", "/system")
    assert (status, dict(headers).get("Location")) == (302, "/login")
    assert audit_lines(stack)[:len(before)] == before
    listing = stack.exec("bphome", ["ls", "-A", "/data/bphome"]).stdout.split()
    assert {"admin.json", "audit.log", "totp-last-step"} <= set(listing), listing
    assert not [name for name in listing if name.startswith(".")], listing
    stack.login()
    assert stack.http("/system")[0] == 200


def test_csrf_refused_cross_origin(stack):
    """Spec 2.3 "CSRF", through Caddy: a sign-in post with a wrong Origin, with no Origin
    and no Sec-Fetch-Site, with a wrong token or with another content type is 403, signs
    nobody in and counts as no failed sign-in."""
    stack.wait_healthy(setup=False)
    stack.complete_setup()
    cookie, token = stack.form("/login")
    jar = f"{CSRF_COOKIE}={cookie}"

    def fields(csrf: str = token, code: str = "000000") -> dict[str, str]:
        # A refused form never reaches the code, so only the last post spends a real one.
        return {"csrf": csrf, "password": stack.admin.password, "code": code}

    refused = [(fields(), jar, {"Origin": "http://example.invalid"}),
               (fields(), jar, {"Origin": "null"}),
               (fields(), jar, {"Origin": ""}),
               (fields("A" * 43), jar, None),
               (fields(), None, None),
               (fields(), f"{CSRF_COOKIE}={'A' * 43}", None),
               (fields(), jar, {"Content-Type": "text/plain"}),
               (fields(), jar, {"Content-Type": "multipart/form-data; boundary=x"})]
    for sent, cookies, headers in refused:
        status, got, page = stack.post_form("/login", sent, cookies, headers)
        assert status == 403 and EXPIRED in page, (headers, status, page[-400:])
        assert cookie_from(got, SESSION_COOKIE) is None
    assert stack.exec("bphome", ["test", "-e", "/data/bphome/login-failures.json"]).returncode == 1
    reasons = {line.split(" bphome ")[1].split(" ip=")[0] for line in audit_lines(stack)}
    assert reasons == {"login-failed reason=csrf", "login-failed reason=malformed"}
    # A body over Caddy's 8 KB is refused before the home app acts on any of it.
    big = {**fields(), "pad": "a" * 9000}
    status, got, _ = stack.post_form("/login", big, jar)
    assert status == 413 and cookie_from(got, SESSION_COOKIE) is None
    # The same form from this origin signs in.
    status, got, _ = stack.post_form("/login", fields(code=stack.next_code()), jar)
    assert status == 303 and cookie_from(got, SESSION_COOKIE)


# Runs in the bphome container: every process's command line and environment, as text.
PROC = ('for d in /proc/[0-9]*; do tr "\\0" "\\n" < "$d/cmdline" 2>/dev/null; '
        'tr "\\0" "\\n" < "$d/environ" 2>/dev/null; done; true')


def test_no_secret_in_argv_environment_or_logs(stack):
    """Spec section 6, first point: after a failed and a good sign-in and a sign-out, the
    session key, the password, the codes, the TOTP key, the hash and the session cookie are
    in no process's command line or environment in bphome or front, and in no container's
    log."""
    stack.wait_healthy(setup=False)
    stack.complete_setup()
    admin = stack.admin
    bad_code = "246801"
    assert attempt(stack, NOT_THE_PASSWORD, bad_code)[0] == 401
    session = stack.login()
    good_code = totp_code(admin.record.totp_secret, stack._last_step)
    token = sign_out_token(stack)
    assert stack.post_form("/logout", {"csrf": token}, f"{SESSION_COOKIE}={session}")[0] == 303
    key = stack.exec("bphome", ["cat", "/secrets/bphome/session-key"])
    assert key.returncode == 0 and len(key.stdout.strip()) == 43
    secrets_ = {"the session key": key.stdout.strip(), "the password": admin.password,
                "the wrong password": NOT_THE_PASSWORD, "a code": good_code,
                "a refused code": bad_code, "the TOTP key": admin.record.totp_secret,
                "the hash": admin.record.password_hash, "the session": session,
                "the sign-out token": token}
    seen = {"the stack's logs": stack.logs()}
    for service in ("bphome", "front"):
        proc = stack.exec(service, ["sh", "-c", PROC])
        assert proc.returncode == 0 and proc.stdout, (service, proc.stderr)
        seen[f"{service}'s processes"] = proc.stdout
    for where, text in seen.items():
        for what, value in secrets_.items():
            assert value not in text, f"{what} is in {where}"
    assert "BP_HOME_SECRETS=/secrets/bphome" in seen["bphome's processes"]


def test_bphome_holds_only_its_credentials(stack):
    """Replaces test_bphome_holds_only_probe_credentials on the running stack: bphome's
    secrets folder holds the copies of the probe credentials, of metrics-engine's API
    token, of memory-dashboard's read token and (Task 3.4) of docs-portal's token
    (shared-secrets), the derived Qdrant token
    (derived-secrets) and its own session key (secrets), each 0440 with group 7005
    (secret-groups), and (W12) of compliance's identity key and summary token, and nothing else; beside
    /secrets/bphome only the step-up share it writes (W12c); no other container has the
    session key."""
    stack.wait_healthy(setup=False)
    listing = stack.exec("bphome", ["sh", "-c", "ls /secrets; echo --; cd /secrets/bphome && "
                                                "stat -c '%n %a %g' *"])
    assert listing.returncode == 0, listing.stderr
    folders, files = listing.stdout.split("--\n")
    assert folders.split() == ["bphome", "step-up"]
    assert files.splitlines() == [f"{name} 440 7005" for name in (
        "compliance-identity-key", "compliance-summary-token", "docs-portal-token",
        "memory-dashboard-read-token",
        "metrics-engine-api-token", "postgres-bp-health",
        "project-state-token", "qdrant-token", "session-key", "valkey-health")]
    for service in ("front", "event-router", "a2a-gateway", "project-state"):
        proc = stack.exec(service, ["sh", "-c", "ls /secrets/bphome 2>/dev/null; true"])
        assert proc.stdout.strip() == "", (service, proc.stdout)
    init = stack.run("init", ["-c", "find /secrets -name session-key"], entrypoint="/bin/sh")
    assert init.stdout.split() == ["/secrets/bphome/session-key"], init.stdout + init.stderr


# Runs in the front container with `python3 -I -c`; the cookie comes on stdin, never in an
# argv. GET each target on the home app's relay, with and without the cookie.
DIRECT = """
import http.client, json, sys
cookie = sys.stdin.read().strip()
out = []
for target in sys.argv[1:]:
    for headers in ({}, {"Cookie": cookie}):
        c = http.client.HTTPConnection("bphome", 8180, timeout=10)
        c.request("GET", target, headers={"X-Forwarded-Uri": "/static/x", **headers})
        r = c.getresponse()
        out.append([target, bool(headers), r.status, r.getheader("Location")])
        r.read()
        c.close()
print(json.dumps(out))
"""


def test_home_enforces_sessions_without_caddy(stack):
    """Spec S5 (test_bphome_enforces_sessions_without_caddy): a request from front's
    container straight to bphome:8180, with no Caddy matcher or forward_auth in between,
    gets 302 /login for every page without the session cookie and the page with it."""
    stack.wait_healthy()
    targets = ("/system", "/", "/memory", "/no-such-page", "//system", "/SYSTEM", "/auth/check")
    proc = stack.exec("front", ["python3", "-I", "-c", DIRECT, *targets],
                      stdin=f"{SESSION_COOKIE}={stack.session}\n")
    assert proc.returncode == 0, proc.stderr[-1500:]
    for target, with_cookie, status, location in json.loads(proc.stdout):
        if not with_cookie:
            assert (status, location) == (302, "/login"), (target, status, location)
        elif target in ("/system", "/", "/memory"):
            assert (status, location) == (200, None), (target, status)
        elif target == "/auth/check":
            assert (status, location) == (204, None), (target, status)
        else:
            assert status == 404, (target, status)
    assert stack.session not in stack.logs()
    assert container(stack, "front")
