"""Offline tests for sign-in through the home app's routes (Milestone 3 spec 2.3 and 2.4,
Task 3.2): GET and POST /login, POST /logout, the session every page needs, the form
checks (origin, token, body) and the audit lines.

tests/unit/test_bphome_auth.py tests the library these routes call (the hash, the code, the
session table, the counter). Here every request goes straight to the ASGI app, as uvicorn
would hand it over, so nothing between the test and the app tidies a header, a cookie or a
body. tests/container/test_login.py asks the same through Caddy on a running stack.
"""

from __future__ import annotations

import ast
import asyncio
import io
import os
import re
import sys
import urllib.parse
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "home"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bphome import app as home_app  # noqa: E402
from bphome import admin, csrf, totp  # noqa: E402
from bphome import auth as auth_module  # noqa: E402
from bphome.audit import Audit  # noqa: E402
from bphome.auth import Auth  # noqa: E402
from bphome.collector import Collector  # noqa: E402
from bphome.ratelimit import RateLimit  # noqa: E402
from bphome.secrets import SecretStore  # noqa: E402
from bphome.sessions import Sessions  # noqa: E402
from bphome.store import Store  # noqa: E402
from test_bphome import cheap_hasher, secrets_dir  # noqa: E402,F401
from test_bphome_gate import STEPS, World  # noqa: E402

# What a person might type; plainly not a real credential.
PASSPHRASE = "EXAMPLE typed passphrase 1"
OTHER_PASSPHRASE = "EXAMPLE other passphrase 2"
# A session key shaped like init's (43 base64url characters) and plainly not one.
SITE_KEY = b"EXAMPLE-session-key-for-tests-only-0000000A"
HOST = "bphome:8180"
ORIGIN = f"http://{HOST}"
IP = "192.0.2.7"  # TEST-NET-1 (RFC 5737): documentation only
FORM = "application/x-www-form-urlencoded"
WRONG = "That password or code is not right."
EXPIRED = "This form expired. Reload the page and try again."
SESSION_COOKIE = re.compile(r"bp_session=([A-Za-z0-9_-]{43}\.[A-Za-z0-9_-]{43}); HttpOnly; "
                            r"SameSite=Strict; Path=/; Max-Age=43200")
CSRF_COOKIE = re.compile(r"bp_csrf=([A-Za-z0-9_-]{43}); HttpOnly; SameSite=Strict; Path=/")
CSRF_FIELD = re.compile(r'<input type="hidden" name="csrf" value="([A-Za-z0-9_-]{43})">')
AUDIT_LINE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z bphome "
                        r"[a-z-]+( reason=[a-z-]+)? ip=([0-9a-f.:]+|invalid)\n")


class Answer:
    def __init__(self, status: int, headers: list[tuple[str, str]], body: str, received: int):
        self.status, self.pairs, self.body, self.received = status, headers, body, received
        self.headers = dict(headers)

    def cookies(self) -> list[str]:
        return [value for name, value in self.pairs if name == "set-cookie"]

    def cookie(self, pattern: re.Pattern[str]) -> str | None:
        found = [m.group(1) for m in map(pattern.fullmatch, self.cookies()) if m]
        assert len(found) <= 1, self.cookies()
        return found[0] if found else None


async def asked(app, method: str, raw: str, headers: list[tuple[str, str]] | None = None,
                messages: list[dict] | None = None) -> Answer:
    """One request, straight to the ASGI app. ``headers`` are sent as given (a name may
    repeat); ``messages`` are what the server would hand over for the body, in order."""
    raw_path, _, query = raw.partition("?")
    pairs = list(headers or [])
    if not any(name.lower() == "host" for name, _ in pairs):
        pairs.insert(0, ("Host", HOST))
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": method, "scheme": "http", "path": urllib.parse.unquote(raw_path),
             "raw_path": raw_path.encode(), "query_string": query.encode(), "root_path": "",
             "headers": [(k.lower().encode(), v.encode()) for k, v in pairs],
             "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 8001)}
    queue = list(messages if messages is not None
                 else [{"type": "http.request", "body": b"", "more_body": False}])
    sent: list[dict] = []
    received = 0

    async def receive():
        nonlocal received
        received += 1
        return queue.pop(0) if queue else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    await app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return Answer(start["status"], [(k.decode().lower(), v.decode()) for k, v in start["headers"]],
                  body.decode("utf-8", "replace"), received)


def ask(app, method: str, raw: str, headers: list[tuple[str, str]] | None = None,
        messages: list[dict] | None = None) -> Answer:
    """``asked``, alone in a loop of its own."""
    return asyncio.run(asked(app, method, raw, headers, messages))


class CountingHasher:
    """The cheap hasher, counting each hash and each verification."""

    def __init__(self):
        self.inner = cheap_hasher()
        self.hashed = self.verified = 0

    def hash(self, password):
        self.hashed += 1
        return self.inner.hash(password)

    def verify(self, hash, password):
        self.verified += 1
        return self.inner.verify(hash, password)


class Site(World):
    """The app with an admin who can sign in: a password and a TOTP key the test knows."""

    def __init__(self, tmp_path: Path, secrets: Path, set_up: bool = True, **app_args):
        self.hasher = CountingHasher()
        self.out = io.StringIO()
        super().__init__(tmp_path, secrets, **{"hasher": self.hasher, "audit_stream": self.out,
                                               "session_key": SITE_KEY, **app_args})
        self.secret = self.record = None
        if set_up:
            auth = self.app.state.auth
            enrollment = auth.begin_enrollment(PASSPHRASE)
            self.secret = enrollment.totp_secret
            # Set up two minutes ago, so that every code around now is still unused.
            self.record = auth.finish_enrollment(
                enrollment, totp.code(self.secret, totp.step_at(self.clock()) - 4),
                self.clock() - 120)
            self.steps(*STEPS)
        self.hasher.hashed = self.hasher.verified = 0

    def code(self, offset: int = 0) -> str:
        return totp.code(self.secret, totp.step_at(self.clock()) + offset)

    def form(self, path: str = "/login", cookie: str | None = None) -> tuple[str, str]:
        """GET a form: (its bp_csrf cookie, its token)."""
        answer = ask(self.app, "GET", path, [("Cookie", cookie)] if cookie else None)
        assert answer.status == 200, (path, answer.status, answer.body[:200])
        value, token = answer.cookie(CSRF_COOKIE), CSRF_FIELD.search(answer.body)
        assert value and token, answer.cookies()
        return value, token.group(1)

    def posting(self, path: str, fields: dict[str, str] | bytes, cookie: str | None = None,
                ip: str | None = IP, origin: str | None = ORIGIN,
                content_type: str | None = FORM,
                extra: list[tuple[str, str]] | None = None):
        """A form post, not yet sent: await it (two of them can run in one loop)."""
        body = fields if isinstance(fields, bytes) else urllib.parse.urlencode(fields).encode()
        headers = [("Content-Length", str(len(body)))]
        if content_type is not None:
            headers.append(("Content-Type", content_type))
        if origin is not None:
            headers.append(("Origin", origin))
        if cookie is not None:
            headers.append(("Cookie", cookie))
        if ip is not None:
            headers.append(("X-Bp-Client-Ip", ip))
        return asked(self.app, "POST", path, headers + list(extra or []),
                     [{"type": "http.request", "body": body, "more_body": False}])

    def post(self, path: str, fields: dict[str, str] | bytes, cookie: str | None = None,
             **how) -> Answer:
        return asyncio.run(self.posting(path, fields, cookie, **how))

    def sign_in(self, password: str = PASSPHRASE, code: str | None = None, **how) -> Answer:
        cookie, token = self.form()
        return self.post("/login", {"csrf": token, "password": password,
                                    "code": self.code() if code is None else code},
                         f"bp_csrf={cookie}", **how)

    def session(self) -> str:
        """Sign in and return the Cookie header of the session. Each call needs a code of
        its own (a code works once), so the clock moves one step on."""
        answer = self.sign_in()
        value = answer.cookie(SESSION_COOKIE)
        assert answer.status == 303 and value, (answer.status, answer.body[:300])
        self.clock.t += 30
        return f"bp_session={value}"

    def get(self, path: str, cookie: str | None = None) -> Answer:  # type: ignore[override]
        return ask(self.app, "GET", path, [("Cookie", cookie)] if cookie else None)

    def log_lines(self) -> list[str]:
        path = self.data / "audit.log"
        return path.read_text().splitlines(keepends=True) if path.exists() else []

    def failures(self) -> str:
        path = self.data / "login-failures.json"
        return path.read_text() if path.exists() else ""


@pytest.fixture
def site(tmp_path, secrets_dir) -> Site:  # noqa: F811
    return Site(tmp_path, secrets_dir)


def masked(body: str) -> str:
    return CSRF_FIELD.sub("<csrf>", body)


def assert_no_session(answer: Answer) -> None:
    assert not [c for c in answer.cookies() if c.startswith("bp_session=")], answer.cookies()


# ------------------------------------------------------------------ the form


def test_login_page_is_the_form_and_nothing_else(site):
    """GET /login: the existing look, one form with a label on each field, the browser's
    own password and one-time-code filling, and nothing to click through to."""
    answer = site.get("/login")
    page = answer.body
    assert answer.status == 200 and answer.headers["content-type"].startswith("text/html")
    assert answer.headers["cache-control"] == "no-store"
    assert "<h1>Sign in</h1>" in page
    assert re.findall(r"<form\b[^>]*>", page) == ['<form method="post" action="/login" class="form">']
    assert re.findall(r"<input\b[^>]*>", page)[1:] == [
        '<input id="password" name="password" type="password" autocomplete="current-password" '
        'required>',
        '<input id="code" name="code" type="text" inputmode="numeric" '
        'autocomplete="one-time-code" maxlength="7" required aria-describedby="code-hint">']
    assert '<label for="password">Admin password</label>' in page
    assert '<label for="code">6-digit code</label>' in page
    assert re.findall(r"<button\b[^>]*>([^<]*)</button>", page) == ["Dark theme", "Sign in"]
    assert re.findall(r"<script\b[^>]*>", page, re.I) == ['<script src="/static/theme.js">']
    assert '<link rel="stylesheet" href="/static/bphome.css">' in page
    assert "<nav" not in page and 'action="/logout"' not in page
    # Without the navigation list the rail is marked, so a narrow window shows the brand
    # name in it (test_bphome_look.py); a page with the list is not marked.
    assert '<aside class="rail bare">' in page and "<b>BulletproofSoftware.ai</b>" in page
    assert not re.findall(r'<a href="(?!#main")', page), "the sign-in page links somewhere"
    assert not re.search(r"<style\b|\sstyle\s*=|\son[a-z]+\s*=", page, re.I)
    assert 'role="alert"' not in page
    assert_no_session(answer)
    # HEAD answers like GET, without the body.
    head = ask(site.app, "HEAD", "/login")
    assert (head.status, head.body) == (200, "")


def test_login_before_setup_goes_to_setup_and_tells_nothing(tmp_path, secrets_dir):  # noqa: F811
    """GET /login before there is an admin is sent to /setup. POST /login is not: it answers
    as for a wrong password, after the same work, so it does not say whether an admin
    exists (spec review focus, "Enumeration and oracles")."""
    site = Site(tmp_path, secrets_dir, set_up=False)
    site.steps(*STEPS)
    answer = site.get("/login")
    assert (answer.status, answer.headers.get("location"), answer.body) == (302, "/setup", "")
    assert answer.cookies() == []
    # A token for the post: the same key signs it, whichever page served the cookie.
    cookie = csrf.new_cookie()
    answer = site.post("/login", {"csrf": csrf.token(SITE_KEY, cookie), "password": PASSPHRASE,
                                  "code": "123456"}, f"bp_csrf={cookie}")
    assert answer.status == 401 and WRONG in answer.body
    assert site.hasher.verified == 1, "no hash was spent without an admin"
    assert_no_session(answer)


# ------------------------------------------------------------------ the two factors


def test_login_requires_totp(site):
    """Plan.md:658 and the release guard (plan.md:114), through the routes: the right
    password with a wrong, an empty or an already used code signs nobody in, nor does a
    wrong password with the right code; every wrong mix gets the same page; the right pair
    gets a session and lands on /, always."""
    def code_for(kind: str) -> str:
        right = site.code()
        return {"wrong": "000000" if right != "000000" else "111111", "empty": "",
                "short": right[:5], "right": right, "two steps ago": site.code(-2),
                "two steps ahead": site.code(2)}[kind]

    pages = []
    for password, kind in ((PASSPHRASE, "wrong"), (PASSPHRASE, "empty"), (PASSPHRASE, "short"),
                           (OTHER_PASSPHRASE, "right"), (OTHER_PASSPHRASE, "wrong"),
                           ("", "empty"), (PASSPHRASE, "two steps ago"),
                           (PASSPHRASE, "two steps ahead")):
        site.clock.t += 901  # each attempt in a fresh window: this test is not the limit's
        code = code_for(kind)
        answer = site.sign_in(password, code)
        assert answer.status == 401, (password == PASSPHRASE, kind, answer.status)
        assert f'<p class="alert" role="alert">{WRONG}</p>' in answer.body
        assert_no_session(answer)
        assert "location" not in answer.headers
        # Nothing typed comes back.
        assert PASSPHRASE not in answer.body and OTHER_PASSPHRASE not in answer.body
        assert not re.search(r'name="(password|code)"[^>]* value=', answer.body)
        pages.append(masked(answer.body))
    assert len(set(pages)) == 1, "the page differs between the wrong mixes"
    assert ask(site.app, "GET", "/").status == 302

    site.clock.t += 901
    used = site.code()
    answer = site.sign_in(PASSPHRASE, used)
    assert (answer.status, answer.headers.get("location"), answer.body) == (303, "/", "")
    session = answer.cookie(SESSION_COOKIE)
    assert session
    assert site.get("/", f"bp_session={session}").status == 200
    # The same code again, even with the right password, is refused (a code works once).
    again = site.sign_in(PASSPHRASE, used)
    assert again.status == 401 and WRONG in again.body
    assert_no_session(again)
    # "123 456", as an app shows it, is the same code.
    site.clock.t += 30
    code = site.code()
    assert site.sign_in(PASSPHRASE, f"{code[:3]} {code[3:]}").status == 303


def test_sign_in_always_lands_on_the_overview(site):
    """Open call 19: there is no "next". A field or a query that names another address is
    not followed: an extra field refuses the form, a query is ignored."""
    cookie, token = site.form()
    fields = {"csrf": token, "password": PASSPHRASE, "code": site.code()}
    answer = site.post("/login", {**fields, "next": "/system"}, f"bp_csrf={cookie}")
    assert answer.status == 403 and EXPIRED in answer.body
    assert_no_session(answer)
    answer = site.post("/login?next=//example.invalid/", fields, f"bp_csrf={cookie}")
    assert (answer.status, answer.headers.get("location")) == (303, "/")


# ------------------------------------------------------------------ the limit


def test_rate_limit_after_5_failures(site, tmp_path, secrets_dir):  # noqa: F811
    """Plan.md:659, spec 2.4: five failed sign-ins from one address inside 15 minutes; the
    sixth is answered 429 with the minutes and without a hash, even with the right
    password and code; another address is not locked; the counter is on disk, so a new
    process on the same data keeps the lock; it lifts when the oldest failure is 15
    minutes old."""
    start = site.clock.t
    for n in range(5):
        site.clock.t = start + 10 * n
        assert site.sign_in(OTHER_PASSPHRASE).status == 401, n
    assert site.hasher.verified == 5
    site.clock.t = start + 60
    answer = site.sign_in()  # the right password and code
    assert answer.status == 429
    assert ('<p class="alert" role="alert">Too many failed sign-ins. Try again in 14 minutes.'
            "</p>") in answer.body
    assert answer.headers["retry-after"] == "840"
    assert_no_session(answer)
    assert site.hasher.verified == 5, "a locked-out attempt ran a hash"
    assert WRONG not in answer.body
    # Another address signs in meanwhile.
    assert site.sign_in(ip="192.0.2.8").status == 303
    # A restart: a new app on the same data directory.
    again = Site.__new__(Site)
    again.__dict__.update(site.__dict__)
    again.hasher = CountingHasher()
    again.app = home_app.create_app(site.collector, clock=site.clock, start_collector=False,
                                    gate=site.gate, hasher=again.hasher, session_key=SITE_KEY,
                                    audit_stream=io.StringIO())
    again.clock.t = start + 120
    locked = again.sign_in()
    assert locked.status == 429 and "Try again in 13 minutes." in locked.body
    assert again.hasher.verified == 0
    # One second before the oldest failure is 15 minutes old, and then at that second.
    again.clock.t = start + 899
    assert again.sign_in().status == 429
    again.clock.t = start + 900
    assert again.sign_in().status == 303


def test_forged_client_ip_header_ignored(site):
    """Spec 2.4: the address is the one Caddy sets in X-Bp-Client-Ip (after removing any
    copy a client sent: tests/unit/test_front_routes.py pins that statement first). Nothing
    else a client sends chooses the bucket: other forwarding headers change nothing, and a
    request with two copies of the header, none, or text that is not one address is
    counted in the shared bucket "invalid", never let through uncounted."""
    for n in range(5):
        forged = [("X-Forwarded-For", f"198.51.100.{n}"), ("X-Real-Ip", f"198.51.100.{n}"),
                  ("Forwarded", f"for=198.51.100.{n}"), ("Client-Ip", f"198.51.100.{n}")]
        assert site.sign_in(OTHER_PASSPHRASE, extra=forged).status == 401, n
    assert site.sign_in(extra=[("X-Forwarded-For", "203.0.113.9")]).status == 429
    assert set(re.findall(r" ip=(\S+)", site.out.getvalue())) == {IP}
    assert '"192.0.2.7"' in site.failures() and "198.51.100" not in site.failures()
    # No header, two headers, or two addresses in one: one shared bucket.
    for how in ({"ip": None}, {"ip": None, "extra": [("X-Bp-Client-Ip", "192.0.2.50"),
                                                      ("X-Bp-Client-Ip", "192.0.2.51")]},
                {"ip": "192.0.2.60, 192.0.2.61"}, {"ip": "localhost"}, {"ip": ""}):
        assert site.sign_in(OTHER_PASSPHRASE, **how).status == 401, how
    assert site.out.getvalue().count("login-failed reason=credentials ip=invalid\n") == 5
    assert site.sign_in(ip=None).status == 429, "the shared bucket is not limited"
    for text in ("192.0.2.50", "192.0.2.51", "192.0.2.60", "localhost"):
        assert text not in site.failures() and text not in site.out.getvalue(), text


# ------------------------------------------------------------------ sessions


def test_session_expires_after_12h(site):
    """Plan.md:660, with a frozen clock, through the app: a session is good until one
    second before 12 hours from sign-in and gone at 12 hours, for the pages and for Caddy's
    question alike; using it does not extend it."""
    start = site.clock.t
    answer = site.sign_in()
    cookie = f"bp_session={answer.cookie(SESSION_COOKIE)}"
    for at in (start, start + 3600, start + 43199):
        site.clock.t = at
        assert site.get("/system", cookie).status == 200, at - start
        assert site.get("/auth/check", cookie).status == 204, at - start
    site.clock.t = start + 43200
    for path in ("/system", "/", "/auth/check"):
        answer = site.get(path, cookie)
        assert (answer.status, answer.headers.get("location")) == (302, "/login"), path
    # And it does not come back when the clock is set back.
    site.clock.t = start + 100
    assert site.get("/system", cookie).status == 302


def test_cookie_attributes(site):
    """Spec 2.3: bp_session is HttpOnly, SameSite=Strict, Path=/, Max-Age=43200, with no
    Domain (host-only) and no Secure (plain HTTP on 127.0.0.1 in release one; D8); the
    pre-session bp_csrf cookie likewise, without Max-Age. Every served form gets a new
    bp_csrf, whatever cookie the request brought."""
    answer = site.sign_in()
    site.clock.t += 30
    assert answer.status == 303
    assert len(answer.cookies()) == 1 and SESSION_COOKIE.fullmatch(answer.cookies()[0])
    for cookie in answer.cookies():
        assert "secure" not in cookie.lower() and "domain" not in cookie.lower(), cookie
    first = site.get("/login")
    assert len(first.cookies()) == 1 and CSRF_COOKIE.fullmatch(first.cookies()[0])
    assert "max-age" not in first.cookies()[0].lower()
    brought = first.cookie(CSRF_COOKIE)
    second = site.get("/login", f"bp_csrf={brought}")
    assert second.cookie(CSRF_COOKIE) not in (None, brought)
    assert CSRF_FIELD.search(first.body).group(1) != CSRF_FIELD.search(second.body).group(1)
    # A page behind the session sets no cookie at all.
    session = site.session()
    assert site.get("/", session).cookies() == []
    # The wrong-password page and the locked-out page serve a new form too.
    wrong = site.sign_in(OTHER_PASSPHRASE)
    assert wrong.status == 401 and wrong.cookie(CSRF_COOKIE)


def test_logout_ends_session(site):
    """Spec 2.3 "Logout": the sign-out control is a small form in the rail of a signed-in
    page, bound to the session; posting it forgets the session in the table, tells the
    browser to drop the cookie and goes to /login. The old cookie is then worth nothing."""
    session = site.session()
    other = site.session()
    page = site.get("/system", session).body
    form = re.search(r'<form method="post" action="/logout" class="signout">'
                     r'<input type="hidden" name="csrf" value="([A-Za-z0-9_-]{43})">'
                     r'<button type="submit" class="theme">Sign out</button></form>', page)
    assert form, "no sign-out control on a signed-in page"
    token = form.group(1)
    assert page.index('action="/logout"') > page.index('<aside class="rail">')
    assert page.index('action="/logout"') < page.index('<div class="main">')
    # Refused: no token, another session's token, a login form's token, another origin.
    login_cookie, login_token = site.form()
    other_token = CSRF_FIELD.search(site.get("/", other).body).group(1)
    assert other_token != token
    for fields, how in (({}, {}), ({"csrf": other_token}, {}), ({"csrf": login_token}, {}),
                        ({"csrf": token}, {"origin": "http://example.invalid"}),
                        ({"csrf": token}, {"origin": None}),
                        ({"csrf": token, "x": "1"}, {})):
        refused = site.post("/logout", fields, f"{session}; bp_csrf={login_cookie}", **how)
        assert refused.status == 403 and EXPIRED in refused.body, (fields, how)
        assert refused.cookies() == []
        assert site.get("/system", session).status == 200, "a refused sign-out ended the session"
    answer = site.post("/logout", {"csrf": token}, session)
    assert (answer.status, answer.headers.get("location"), answer.body) == (303, "/login", "")
    assert answer.cookies() == ["bp_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"]
    for path in ("/system", "/auth/check"):
        gone = site.get(path, session)
        assert (gone.status, gone.headers.get("location")) == (302, "/login"), path
    # The other browser's session is untouched, and signing out twice is just the gate.
    assert site.get("/system", other).status == 200
    twice = site.post("/logout", {"csrf": token}, session)
    assert (twice.status, twice.headers.get("location")) == (302, "/login")
    assert site.out.getvalue().count(" bphome logout ip=192.0.2.7\n") == 1
    # /logout takes a post only.
    for method in ("GET", "HEAD"):
        answer = ask(site.app, method, "/logout", [("Cookie", other)])
        assert (answer.status, answer.headers.get("allow")) == (405, "POST")


def test_signed_in_admin_is_sent_home_from_the_open_forms(site):
    """Someone who is signed in has nothing to do on the sign-in form or on /setup (which is
    over): GET and HEAD of /login, and any request to /setup, with a live session of the
    current admin, are 303 to the constant "/", with no body and no cookie. Nothing of the
    request chooses the address. Without such a session the answers are as before: /login is
    the form, /setup is 303 /login. A POST to /login is an attempt like any other."""
    session = site.session()
    for method in ("GET", "HEAD"):
        for path in ("/login", "/setup", "/login?next=//elsewhere.example/",
                     "/setup?next=/system"):
            answer = ask(site.app, method, path, [("Cookie", session)])
            assert (answer.status, answer.headers.get("location"), answer.body) == (
                303, "/", ""), (method, path, answer.status)
            assert answer.cookies() == [], (method, path)
    home = site.get("/", session)
    assert home.status == 200 and "location" not in home.headers  # no loop
    # A post to /setup with the session: still refused, still logged, and sent home too.
    posted = site.post("/setup", {"csrf": "x", "step": "password"}, session)
    assert (posted.status, posted.headers.get("location"), posted.body) == (303, "/", "")
    assert posted.cookies() == []
    assert site.log_lines()[-1].endswith(f" bphome setup-refused reason=already-done ip={IP}\n")

    # No session, or one that is not live: exactly the answers of before.
    value = session.split("=", 1)[1]
    spoiled = value[:-1] + ("A" if value[-1] != "A" else "B")
    for cookie in (None, "bp_session=anything", f"bp_session={spoiled}",
                   f"{session}; {session}", f"bp_csrf={value}"):
        form = site.get("/login", cookie)
        assert form.status == 200 and 'action="/login"' in form.body, cookie and cookie[:24]
        assert "location" not in form.headers
        over = site.get("/setup", cookie)
        assert (over.status, over.headers.get("location"), over.body) == (303, "/login", "")
        posted = site.post("/setup", {"csrf": "x", "step": "password"}, cookie)
        assert (posted.status, posted.headers.get("location")) == (303, "/login")
    # A post to /login with a session is still one attempt: a wrong password is 401.
    cookie, token = site.form()
    wrong = site.post("/login", {"csrf": token, "password": OTHER_PASSPHRASE,
                                 "code": site.code()}, f"{session}; bp_csrf={cookie}")
    assert wrong.status == 401 and "location" not in wrong.headers
    # Signed out, or 12 hours on, the session sends nobody anywhere.
    other = site.session()
    token = CSRF_FIELD.search(site.get("/", other).body).group(1)
    assert site.post("/logout", {"csrf": token}, other).status == 303
    assert site.get("/login", other).status == 200
    assert site.get("/setup", other).headers.get("location") == "/login"
    site.clock.t += 12 * 3600
    assert site.get("/login", session).status == 200
    assert site.get("/setup", session).headers.get("location") == "/login"


def test_restart_ends_sessions(site):
    """Spec 2.6 and D9: the session table is memory only. A new process on the same data
    directory, with the same session key, accepts no cookie of the old one; the admin, the
    used code and the failure counter are still there."""
    used = site.code()
    answer = site.sign_in(code=used)
    session = f"bp_session={answer.cookie(SESSION_COOKIE)}"
    assert site.get("/system", session).status == 200
    assert site.sign_in(OTHER_PASSPHRASE, ip="192.0.2.9").status == 401
    counted = site.failures()
    assert sorted(os.listdir(site.data)) == ["admin.json", "audit.log", "login-failures.json",
                                             "totp-last-step"]
    restarted = home_app.create_app(site.collector, clock=site.clock, start_collector=False,
                                    gate=site.gate, hasher=cheap_hasher(), session_key=SITE_KEY,
                                    audit_stream=io.StringIO())
    old = ask(restarted, "GET", "/system", [("Cookie", session)])
    assert (old.status, old.headers.get("location")) == (302, "/login")
    assert ask(restarted, "GET", "/auth/check", [("Cookie", session)]).status == 302
    site.app = restarted
    assert site.failures() == counted and '"192.0.2.9"' in counted
    assert site.sign_in(code=used).status == 401, "a used code worked after the restart"
    site.clock.t += 30
    assert site.sign_in().status == 303


def test_home_enforces_sessions_without_caddy(site):
    """Spec 2.2 "Bypass resistance" (a): the app applies the session rule itself, on every
    route, so a request that reaches it without Caddy's question gets the same answer. A
    cookie is a session only when this process signed it and still holds it, for the
    admin record that is there now."""
    good = site.session()
    value = good.split("=", 1)[1]
    ident, signature = value.split(".")
    elsewhere = Sessions(b"EXAMPLE-another-key-for-tests-only-00000000B").issue(
        site.record.admin_id, site.clock())
    unknown = site.app.state.sessions.issue("EXAMPLE-other-admin-22", site.clock())
    forged = [None, "bp_session=", "bp_session=anything", f"bp_session={ident}",
              f"bp_session={ident}.{'A' * 43}", f"bp_session={'A' * 43}.{signature}",
              f"bp_session={elsewhere}", f"bp_session={unknown}",
              f"bp_session={value}; bp_session={value}", f"bp_session=x; bp_session={value}",
              f"BP_SESSION={value}", f"bp_csrf={value}", f"bp_session={value}x"]
    gated = [p for p in home_app.ROUTES if p not in ("/healthz", "/healthz/home")]
    for cookie in forged:
        for path in (*gated, "/no-such-page", "//system", "/SYSTEM", "/auth/check"):
            for method in ("GET", "HEAD"):
                answer = ask(site.app, method, path, [("Cookie", cookie)] if cookie else None)
                assert (answer.status, answer.headers.get("location"), answer.body) == (
                    302, "/login", ""), (cookie and cookie[:24], method, path)
                assert answer.cookies() == []
    for path in gated:
        assert site.get(path, good).status == 200, path
    # Two Cookie headers that agree on nothing else still carry one bp_session: accepted.
    two = ask(site.app, "GET", "/system", [("Cookie", "theme=dark"), ("Cookie", good)])
    assert two.status == 200
    # The record is replaced (reset, then setup again): the old session is another admin's.
    os.unlink(site.data / "admin.json")
    assert site.get("/system", good).headers.get("location") == "/setup"
    auth = site.app.state.auth
    enrollment = auth.begin_enrollment(PASSPHRASE)
    auth.finish_enrollment(enrollment, totp.code(enrollment.totp_secret,
                                                 totp.step_at(site.clock())), site.clock())
    answer = site.get("/system", good)
    assert (answer.status, answer.headers.get("location")) == (302, "/login")


# ------------------------------------------------------------------ the form checks


def test_csrf_refused_cross_origin(site):
    """Spec 2.3 "CSRF": a post is acted on only with this origin (Origin equal to http://
    + Host, or no Origin and Sec-Fetch-Site: same-origin), the token of the bp_csrf cookie
    it carries, and a URL-encoded body. Anything else is 403 with one sentence, before any
    hash, and counts as no sign-in failure."""
    cookie, token = site.form()
    other_cookie, other_token = site.form()
    good = {"csrf": token, "password": PASSPHRASE, "code": site.code()}
    jar = f"bp_csrf={cookie}"
    body = urllib.parse.urlencode(good).encode()
    refused = [
        ("another origin", good, jar, {"origin": "http://example.invalid"}),
        ("this host, another port", good, jar, {"origin": "http://bphome:8181"}),
        ("this host over https", good, jar, {"origin": f"https://{HOST}"}),
        ("a null origin", good, jar, {"origin": "null"}),
        ("no origin, no fetch metadata", good, jar, {"origin": None}),
        ("no origin, cross-site", good, jar,
         {"origin": None, "extra": [("Sec-Fetch-Site", "cross-site")]}),
        ("no origin, same-site", good, jar,
         {"origin": None, "extra": [("Sec-Fetch-Site", "same-site")]}),
        ("a wrong origin with same-origin metadata", good, jar,
         {"origin": "http://example.invalid", "extra": [("Sec-Fetch-Site", "same-origin")]}),
        ("two origins", good, jar, {"extra": [("Origin", ORIGIN)]}),
        ("no token", {k: v for k, v in good.items() if k != "csrf"}, jar, {}),
        ("an empty token", {**good, "csrf": ""}, jar, {}),
        ("another cookie's token", {**good, "csrf": other_token}, jar, {}),
        ("the cookie as the token", {**good, "csrf": cookie}, jar, {}),
        ("no cookie", good, None, {}),
        ("another cookie", good, f"bp_csrf={other_cookie}", {}),
        # Blocker 0: two values of which one is the token's are accepted
        # (test_bphome_setup.py::test_a_stale_csrf_cookie_does_not_block_sign_in); two of
        # which neither is are not.
        ("two cookies, neither the token's", good,
         f"bp_csrf={other_cookie}; bp_csrf={csrf.new_cookie()}", {}),
        ("multipart", good, jar, {"content_type": "multipart/form-data; boundary=x"}),
        ("text/plain", good, jar, {"content_type": "text/plain"}),
        ("json", good, jar, {"content_type": "application/json"}),
        ("no content type", good, jar, {"content_type": None}),
        ("two content types", good, jar, {"extra": [("Content-Type", FORM)]}),
        ("a field twice", body + b"&code=000000", jar, {}),
        ("a field without a value sign", body + b"&x", jar, {}),
        ("a field too many", {**good, "remember": "1"}, jar, {}),
        ("a field missing", {k: v for k, v in good.items() if k != "code"}, jar, {}),
        ("bytes that are not ASCII", body + "&x=é".encode(), jar, {}),
    ]
    for what, fields, cookies, how in refused:
        answer = site.post("/login", fields, cookies, **how)
        assert answer.status == 403, (what, answer.status)
        assert f"<strong>{EXPIRED}</strong>" in answer.body, what
        assert answer.cookies() == [] and "location" not in answer.headers, what
        assert PASSPHRASE not in answer.body, what
    assert site.hasher.verified == 0, "a refused form reached the password check"
    assert site.failures() == "", "a refused form was counted as a failed sign-in"
    lines = site.out.getvalue().splitlines(keepends=True)
    assert len(lines) == len(refused) and all(AUDIT_LINE.fullmatch(line) for line in lines)
    assert {line.split(" bphome ")[1] for line in lines} == {
        f"login-failed reason=csrf ip={IP}\n", f"login-failed reason=malformed ip={IP}\n"}
    assert lines[0].endswith(f"login-failed reason=csrf ip={IP}\n")
    assert lines[-1].endswith(f"login-failed reason=malformed ip={IP}\n")
    # The same form from this origin is accepted, with Origin or, without it, with the
    # browser's own same-origin mark.
    assert site.post("/login", good, jar,
                     origin=None, extra=[("Sec-Fetch-Site", "same-origin")]).status == 303
    site.clock.t += 30
    assert site.post("/login", {**good, "code": site.code()}, jar).status == 303


def test_form_body_is_read_whole_or_not_at_all(site):
    """The app's own 8 KiB limit (Caddy relays about 8000 bytes of a larger body before it
    answers 413 itself: docs/base-images.md). A Content-Length over the limit is refused
    before a byte is read; a body that ends short of its length, or runs past it, or has
    no plain length, is refused before anything is parsed. Nothing is hashed or counted."""
    cookie, token = site.form()
    good = urllib.parse.urlencode({"csrf": token, "password": PASSPHRASE,
                                   "code": site.code()}).encode()
    base = [("Content-Type", FORM), ("Origin", ORIGIN), ("Cookie", f"bp_csrf={cookie}"),
            ("X-Bp-Client-Ip", IP)]

    def send(length: str | None, messages: list[dict], extra=()) -> "Answer":
        headers = base + ([("Content-Length", length)] if length is not None else [])
        return ask(site.app, "POST", "/login", headers + list(extra), messages)

    whole = [{"type": "http.request", "body": good, "more_body": False}]
    answer = send("8193", whole)
    assert answer.status == 413 and "That form is too large." in answer.body
    assert answer.received == 0, "a body declared too large was read"
    answer = send("99999", whole)
    assert answer.status == 413 and answer.received == 0
    cut = [{"type": "http.request", "body": good[:40], "more_body": True}]  # then a disconnect
    for what, length, messages, extra in (
            ("cut short", str(len(good)), cut, ()),
            ("shorter than declared", str(len(good) + 1), whole, ()),
            ("longer than declared", str(len(good) - 1), whole, ()),
            ("no length", None, whole, ()),
            ("chunked", str(len(good)), whole, [("Transfer-Encoding", "chunked")]),
            ("two lengths", str(len(good)), whole, [("Content-Length", str(len(good)))]),
            ("a signed length", f"+{len(good)}", whole, ()),
            ("a length that is no number", "0x10", whole, ())):
        answer = send(length, messages, extra)
        assert answer.status == 400, (what, answer.status)
        assert "The form did not arrive whole." in answer.body, what
        assert answer.cookies() == []
    assert site.hasher.verified == 0 and site.failures() == ""
    assert site.out.getvalue().count("login-failed reason=malformed") == 10
    # A body of exactly the limit is read (and then refused for what it is).
    padded = good + b"&pad=" + b"a" * (8192 - len(good) - 5)
    answer = send("8192", [{"type": "http.request", "body": padded[:5000], "more_body": True},
                           {"type": "http.request", "body": padded[5000:], "more_body": False}])
    assert answer.status == 403 and site.hasher.verified == 0
    # And the good one, in two pieces, signs in.
    answer = send(str(len(good)), [{"type": "http.request", "body": good[:30], "more_body": True},
                                   {"type": "http.request", "body": good[30:], "more_body": False}])
    assert answer.status == 303


# ------------------------------------------------------------------ the audit lines


def test_failed_login_logged(site, capsys):
    """Plan.md:661, spec 2.4: each outcome leaves one line, on the stream that is the
    container's log and in audit.log on the data volume, built from the time, a fixed
    event and the re-printed address; never the password or the code."""
    code = site.code()
    assert site.sign_in(OTHER_PASSPHRASE, code).status == 401
    line = f"2027-01-15T08:00:00Z bphome login-failed reason=credentials ip={IP}\n"
    assert site.out.getvalue() == line and site.log_lines() == [line]
    assert site.sign_in(PASSPHRASE, code).status == 303
    for _ in range(5):
        site.sign_in(OTHER_PASSPHRASE, "999 999")
    assert site.sign_in().status == 429
    events = [text.split(" bphome ")[1].split(" ip=")[0] for text in site.log_lines()]
    assert events == ["login-failed reason=credentials", "login-ok",
                      *["login-failed reason=credentials"] * 5,
                      "login-failed reason=rate-limited"]
    assert site.out.getvalue() == "".join(site.log_lines())
    assert all(AUDIT_LINE.fullmatch(text) for text in site.log_lines())
    assert oct(os.stat(site.data / "audit.log").st_mode & 0o777) == "0o600"
    for text in (site.out.getvalue(), (site.data / "audit.log").read_text()):
        for typed in (PASSPHRASE, OTHER_PASSPHRASE, code, "999", site.secret,
                      site.record.password_hash, SITE_KEY.decode()):
            assert typed not in text
    # With the default stream the line goes to the process's stdout (docker compose logs).
    plain = Site.__new__(Site)
    plain.__dict__.update(site.__dict__)
    plain.app = home_app.create_app(site.collector, clock=site.clock, start_collector=False,
                                    gate=site.gate, hasher=cheap_hasher(), session_key=SITE_KEY)
    capsys.readouterr()
    assert plain.sign_in(OTHER_PASSPHRASE, ip="192.0.2.10").status == 401
    assert capsys.readouterr().out == (
        "2027-01-15T08:00:00Z bphome login-failed reason=credentials ip=192.0.2.10\n")


def test_no_secret_in_argv_environment_or_logs(site, capsys):
    """Spec section 6, first point, the offline half: after failed and good sign-ins and a
    sign-out, neither the password, the code, the TOTP key, the hash, the session key nor a
    session cookie is in a page, an audit line or anything printed; and no security value
    reaches the app through an argument or the environment (the container test reads
    /proc and the container's log on a running stack)."""
    capsys.readouterr()
    seen = []
    code = site.code()
    for answer in (site.get("/login"), site.sign_in(OTHER_PASSPHRASE, code),
                   site.sign_in(PASSPHRASE, "000 000")):
        seen.append(answer)
    answer = site.sign_in(PASSPHRASE, code)
    session = answer.cookie(SESSION_COOKIE)
    assert answer.status == 303 and session
    for path in (*home_app.ROUTES, "/setup", "/login", "/nowhere"):
        seen.append(site.get(path, f"bp_session={session}"))
    token = CSRF_FIELD.search(site.get("/", f"bp_session={session}").body).group(1)
    seen.append(site.post("/logout", {"csrf": token}, f"bp_session={session}"))
    printed = capsys.readouterr()
    texts = [a.body + repr(a.pairs) for a in seen] + [site.out.getvalue(), printed.out,
                                                      printed.err, "".join(site.log_lines())]
    secrets_ = {"the password": PASSPHRASE, "the other password": OTHER_PASSPHRASE,
                "the code": code, "the TOTP key": site.secret,
                "the hash": site.record.password_hash, "the session key": SITE_KEY.decode(),
                "the session": session, "the session id": session.split(".")[0]}
    for text in texts:
        for what, value in secrets_.items():
            assert value not in text, what
    # The session cookie is in exactly one answer: the sign-in's Set-Cookie.
    assert f"bp_session={session}" in answer.cookies()[0]
    # Nothing but the secrets folder's place comes from the environment, and only in serve.
    # The one other use (Milestone 2, whole-branch review findings 1-3) removes the C
    # resolver's variables, the names of app.RESOLVER, before any source is built.
    tree = ast.parse((REPO_ROOT / "home" / "bphome" / "app.py").read_text())
    env_reads = [ast.unparse(node) for node in ast.walk(tree)
                 if isinstance(node, ast.Call) and "environ" in ast.unparse(node.func)]
    assert env_reads == ["os.environ.pop(name, None)",
                         "os.environ.get('BP_HOME_SECRETS', '/secrets/bphome')"]
    assert "    for name in RESOLVER:\n        os.environ.pop(name, None)\n" in (
        REPO_ROOT / "home" / "bphome" / "app.py").read_text()
    for name in ("gate", "setupform"):
        path = REPO_ROOT / "home" / "bphome" / f"{name}.py"
        if path.exists():
            assert "environ" not in path.read_text() and "getenv" not in path.read_text(), name
    serve = (REPO_ROOT / "images/python-services/rootfs/opt/bp/libexec/bphome-serve").read_text()
    run = (REPO_ROOT / "images/python-services/rootfs/opt/bp/services/bphome/run").read_text()
    assert "sys.argv" not in serve and "environ" not in serve
    assert re.findall(r"^export (.+)$", run, re.M) == ["BP_HOME_SECRETS PYTHONDONTWRITEBYTECODE"]
    assert run.rstrip().endswith("exec /opt/bp/libexec/bphome-serve")


# ------------------------------------------------------------------ start


def test_session_key_is_read_at_start_or_the_app_does_not_start(tmp_path, monkeypatch, capsys):
    """Spec 2.3 "Session key": the app reads /secrets/bphome/session-key once at start,
    through the stack's secret reader; absent, refused or too short, it exits with one line
    that names the file and never its content, and nothing is served."""
    import uvicorn

    started = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: started.append((app, kw)))
    folder = tmp_path / "bphome"
    folder.mkdir()
    monkeypatch.setenv("BP_HOME_SECRETS", str(folder))
    # The image's placeholder list (Task 3.3): here, a list of this test's own.
    from bphome import setupform

    assert setupform.PLACEHOLDERS_FILE == "/opt/bp/etc/placeholders.txt"
    listed = tmp_path / "placeholders.txt"
    listed.write_text("EXAMPLE-placeholder-line\n")
    monkeypatch.setattr(setupform, "PLACEHOLDERS_FILE", str(listed))
    assert home_app.KEY_FILE == "session-key"
    assert home_app.serve() == 1
    err = capsys.readouterr().err
    assert err == ("bphome: cannot read the credential session-key: absent; the home app "
                   "does not start without its session key\n") or (
        err.startswith("bphome: cannot read the credential session-key: ")
        and err.endswith("; the home app does not start without its session key\n")), err
    value = SITE_KEY.decode()
    key = folder / "session-key"
    for content, mode in ((value, 0o644), (value, 0o660), ("short", 0o640), ("", 0o640)):
        key.write_text(content)
        key.chmod(mode)
        assert home_app.serve() == 1, (len(content), oct(mode))
        err = capsys.readouterr().err
        assert "session-key" in err and value not in err, err
    key.unlink()
    (tmp_path / "elsewhere").write_text(value)
    key.symlink_to(tmp_path / "elsewhere")
    assert home_app.serve() == 1
    assert value not in capsys.readouterr().err
    assert started == [], "the app was served without its session key"
    key.unlink()
    key.write_text(value + "\n")
    key.chmod(0o440)
    # With its key and without the placeholder list the app does not start either: setup
    # would accept a known default.
    monkeypatch.setattr(setupform, "PLACEHOLDERS_FILE", str(tmp_path / "absent.txt"))
    assert home_app.serve() == 1
    err = capsys.readouterr().err
    assert err.startswith(f"bphome: cannot read {tmp_path / 'absent.txt'}: ") and err.endswith(
        "; the home app does not start without the placeholder list\n"), err
    assert started == [] and value not in err
    monkeypatch.setattr(setupform, "PLACEHOLDERS_FILE", str(listed))
    assert home_app.serve() == 0
    assert len(started) == 1
    app, how = started[0]
    # The list reached the app: a password equal to one of its lines is refused.
    from bphome.auth import PasswordIsPlaceholder

    with pytest.raises(PasswordIsPlaceholder):
        app.state.auth.check_password(" example-PLACEHOLDER-line ")
    assert (how["host"], how["port"], how["workers"]) == ("127.0.0.1", 8001, 1)
    assert how["access_log"] is False and how["proxy_headers"] is False
    # The app that would be served signs with that key: a session another process made
    # with the same key is still not accepted (the table is this process's own).
    foreign = Sessions(SITE_KEY).issue("EXAMPLE-admin-id-22chr", 1_800_000_000.0)
    assert app.state.sessions.check(foreign, "EXAMPLE-admin-id-22chr", 1_800_000_000.0) is None
    assert value not in capsys.readouterr().err


def test_leftover_temp_files_are_swept_once_at_start(tmp_path, secrets_dir):  # noqa: F811
    """Spec 2.3: a temp file a killed write left in the data directory is removed when the
    app starts, before anything is written; nothing else there is touched."""
    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    (data / ".admin.json.AAAAAAAAAAAAAAAA").write_text("half a record")
    (data / ".login-failures.json.BBBBBBBBBBBBBBBB").write_text("{")
    (data / "ollama.json").write_text("{}")
    (data / ".keep").write_text("not a temp file of the store")
    from bphome.gate import Gate
    marks = tmp_path / "marks"
    marks.mkdir()
    clock = lambda: 1_800_000_000.0  # noqa: E731
    home_app.create_app(Collector([], SecretStore(secrets_dir), clock=clock), clock=clock,
                        start_collector=False, gate=Gate(Store(data), str(marks)),
                        hasher=cheap_hasher(), audit_stream=io.StringIO())
    assert sorted(os.listdir(data)) == [".keep", "ollama.json"]
    code = (REPO_ROOT / "home" / "bphome" / "app.py").read_text()
    assert code.count("store.sweep()") == 1
    assert code.index("store.sweep()") < code.index("Sessions(key)") < code.index("Audit(store")


# ------------------------------------------------------------------ the record changes under a sign-in


def reset_admin(site: Site) -> None:
    """bphome-admin reset from another process, as an owner runs it while the app is up."""
    out, err = io.StringIO(), io.StringIO()
    code = admin.main([admin.NAME, "reset"], io.StringIO("reset\n"), out, err,
                      store=Store(site.data), clock=site.clock)
    assert (code, err.getvalue()) == (0, ""), err.getvalue()


def new_admin(site: Site) -> tuple[str, str]:
    """A new setup finished on the site's data directory with this step's code:
    (the new record's admin id, its TOTP key)."""
    other = Auth(Store(site.data), hasher=cheap_hasher())
    enrollment = other.begin_enrollment(OTHER_PASSPHRASE)
    record = other.finish_enrollment(
        enrollment, totp.code(enrollment.totp_secret, totp.step_at(site.clock())), site.clock())
    return record.admin_id, enrollment.totp_secret


def once_after(monkeypatch, module, name: str, action) -> list[int]:
    """Run ``action`` once, right after the first call of ``module.name`` has returned: a
    fixed point inside one request, with no thread racing another. The list is empty
    until it ran."""
    real, ran = getattr(module, name), []

    def hooked(*args, **kwargs):
        result = real(*args, **kwargs)
        if not ran:
            ran.append(1)
            action()
        return result

    monkeypatch.setattr(module, name, hooked)
    return ran


def events(site: Site) -> list[str]:
    return [text.split(" bphome ")[1].split(" ip=")[0] for text in site.log_lines()]


def assert_failed_sign_in(site: Site, answer: Answer) -> None:
    """The one answer of a failed sign-in, with its audit line and its counted failure."""
    assert answer.status == 401 and "location" not in answer.headers
    assert f'<p class="alert" role="alert">{WRONG}</p>' in answer.body
    assert_no_session(answer)
    assert len(site.app.state.sessions) == 0, "a session was put in the table"
    assert site.log_lines()[-1].endswith(f" bphome login-failed reason=credentials ip={IP}\n")
    assert site.failures() == f'{{"{IP}":[{int(site.clock())}]}}\n'


def test_a_sign_in_is_for_the_admin_it_verified_or_for_nobody(site, monkeypatch):
    """Audit of the sign-in code, Medium: the password and the code were checked against the
    record read at the start, and the session was issued for whatever record was there at
    the end. Here the record is replaced in between (bphome-admin reset, then a new setup),
    after the old admin's password and code were found right and before the code's step is
    used up. The old admin's code is for the next step, which is later than the step the
    new setup recorded, so nothing but the record's identity can refuse it. The attempt is
    a failed sign-in like any other: the one page, the one audit line, one counted
    failure, no session; and the new admin's last step is as their setup left it, so
    their next code still signs in."""
    step = totp.step_at(site.clock())
    old_code = site.code(1)
    made: list[tuple[str, str]] = []

    def replace() -> None:
        reset_admin(site)
        made.append(new_admin(site))

    ran = once_after(monkeypatch, auth_module.totp, "match", replace)
    answer = site.sign_in(PASSPHRASE, old_code)
    assert ran and made, "the record was not replaced inside the attempt"
    new_id, new_key = made[0]
    assert new_id != site.record.admin_id and site.gate.store.read_admin().admin_id == new_id
    assert_failed_sign_in(site, answer)
    assert events(site) == ["admin-reset", "login-failed reason=credentials"]
    assert (site.data / "totp-last-step").read_text() == f"{step}\n", \
        "the old admin's step was written over the new admin's"
    # The same page as a wrong password gets.
    ordinary = site.sign_in("EXAMPLE wrong passphrase 3", "000000")
    assert masked(ordinary.body) == masked(answer.body)
    # The new admin's next code was not used up for them, and the session it gives is theirs.
    signed = site.sign_in(OTHER_PASSPHRASE, totp.code(new_key, step + 1), ip="192.0.2.8")
    assert signed.status == 303
    assert site.get("/", f"bp_session={signed.cookie(SESSION_COOKIE)}").status == 200
    assert site.app.state.sessions.check(signed.cookie(SESSION_COOKIE), site.record.admin_id,
                                         site.clock()) is None


def test_a_sign_in_overtaken_by_a_reset_is_a_failed_sign_in(site, monkeypatch):
    """The same point, and a reset alone: when the right password and code are found right
    there is no admin any more. It is a failed sign-in (it used to be logged login-ok and
    to clear the address's count), and the removed admin's step is not written back into
    the directory the reset emptied."""
    ran = once_after(monkeypatch, auth_module.totp, "match", lambda: reset_admin(site))
    answer = site.sign_in()
    assert ran, "the reset did not run inside the attempt"
    assert_failed_sign_in(site, answer)
    assert events(site) == ["admin-reset", "login-failed reason=credentials"]
    assert sorted(os.listdir(site.data)) == ["audit.log", "login-failures.json"]


def test_the_route_issues_a_session_for_the_verified_admin_only(site, monkeypatch):
    """The route's own look at the record, after the password and the code were found right
    and the code's step was used up: the record is replaced before the session is issued.
    No session is issued for the new admin, who typed nothing, nor for the old one, who is
    gone; and the new admin's step is as their setup left it.

    Review of this fix, Low 1: that attempt was answered as a failed sign-in and logged
    login-ok, with the address's count cleared and no failure counted (this test pinned
    ["login-ok", "admin-reset"]). An attempt that gets no session is a failed sign-in in
    every respect: login-ok is written, and the count cleared, where the session is issued
    and nowhere else, so here the line is login-failed reason=credentials, one failure is
    counted, and no login-ok line exists."""
    step = totp.step_at(site.clock())
    made: list[tuple[str, str]] = []

    def replace() -> None:
        reset_admin(site)
        made.append(new_admin(site))

    ran = once_after(monkeypatch, home_app, "sign_in", replace)
    answer = site.sign_in()
    assert ran and made, "the record was not replaced inside the attempt"
    assert_failed_sign_in(site, answer)
    assert events(site) == ["admin-reset", "login-failed reason=credentials"]
    assert (site.data / "totp-last-step").read_text() == f"{step}\n"
    # The same page as a wrong password gets.
    ordinary = site.sign_in("EXAMPLE wrong passphrase 3", "000000", ip="192.0.2.8")
    assert masked(ordinary.body) == masked(answer.body)
    # A reset alone at that point: nobody to sign in, and the same failed sign-in.
    site.clock.t += 60
    once_after(monkeypatch, home_app, "sign_in", lambda: reset_admin(site))
    gone = site.sign_in(OTHER_PASSPHRASE, totp.code(made[0][1], totp.step_at(site.clock())))
    assert_failed_sign_in(site, gone)
    assert events(site)[-2:] == ["admin-reset", "login-failed reason=credentials"]
    assert "login-ok" not in events(site)


def test_login_ok_is_written_where_the_session_is_issued(site, monkeypatch):
    """The other side of the rule above. auth.sign_in alone, with the right password and
    code, writes no line and leaves the address's count alone: it is not a sign-in until
    the route has looked at the record again. The route then clears the count, writes
    login-ok once and issues the session, in that order, so when the line cannot be
    written nobody is signed in."""
    assert site.sign_in(OTHER_PASSPHRASE).status == 401
    counted = site.failures()
    assert counted == f'{{"{IP}":[{int(site.clock())}]}}\n'
    state = site.app.state
    log = Audit(Store(site.data), io.StringIO())
    result = auth_module.sign_in(state.auth, RateLimit(Store(site.data), log), log, PASSPHRASE,
                                 site.code(), IP, site.clock())
    assert (result.ok, result.admin_id) == (True, site.record.admin_id)
    assert events(site) == ["login-failed reason=credentials"] and site.failures() == counted
    # Through the route: the count is cleared and the line written, once, with the session.
    site.clock.t += 30
    order: list[str] = []
    real_write, real_issue = Audit.write, Sessions.issue
    monkeypatch.setattr(Audit, "write", lambda self, event, *a: (
        order.append(event), real_write(self, event, *a))[1])
    monkeypatch.setattr(Sessions, "issue", lambda self, *a: (
        order.append("session"), real_issue(self, *a))[1])
    signed = site.sign_in()
    assert signed.status == 303 and signed.cookie(SESSION_COOKIE)
    assert order == ["login-ok", "session"]
    assert events(site) == ["login-failed reason=credentials", "login-ok"]
    assert IP not in site.failures()
    # The line cannot be written: 503, no session, nothing in the table but the one above.
    site.clock.t += 30
    os.chmod(site.data / "audit.log", 0o400)
    try:
        refused = site.sign_in()
    finally:
        os.chmod(site.data / "audit.log", 0o600)
    assert refused.status == 503 and home_app.SIGN_IN_UNAVAILABLE in refused.body
    assert_no_session(refused)
    assert len(state.sessions) == 1 and events(site)[-1] == "login-ok"
    assert events(site).count("login-ok") == 1
