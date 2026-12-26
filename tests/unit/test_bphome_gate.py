"""Offline tests for the home app's setup-only gate (Milestone 3 spec 2.2, Task 3.1).

Until setup is complete (an admin record exists and every first-start step is marked done)
the app answers nothing but /setup, /healthz, its own /healthz/home and the files under
/static/: every other path is 302 to the constant /setup, decided on the exact path the app
received, so a path Caddy matches loosely (/SETUP, //system, /static/../system) gets the
gate's answer, not a page. Requests are sent straight to the ASGI app with the path as
uvicorn would hand it over (percent-decoded in "path", as sent in "raw_path"), so no client
library tidies a path first. tests/container/test_gate.py asks the same through Caddy.
"""

from __future__ import annotations

import asyncio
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
from bphome import codehardener_scans  # noqa: E402
from bphome import gate as gate_module  # noqa: E402
from bphome import probes  # noqa: E402
from bphome.collector import Collector, Result, Source  # noqa: E402
from bphome.gate import Gate  # noqa: E402
from bphome.secrets import SecretStore  # noqa: E402
from bphome.store import Store  # noqa: E402
from test_bphome import (Clock, WRITE_METHODS, cheap_hasher, example_admin,  # noqa: E402
                         fake_sources, mark_steps, secrets_dir, session_of)  # noqa: F401

STEPS = probes.FIRSTSTART_STEPS
OPEN = ("/setup", "/healthz", "/healthz/home")
# What a request may not get before setup: any of these means a page or a route answered.
PAGE_MARKS = ("<html", "<!doctype", "data-light", "healthy")
# Paths Caddy's matchers and the app's router could read differently (spec 2.2, "Bypass
# resistance"; measured on Caddy 2.11.7: its path matcher ignores case and merges slashes).
ODD_PATHS = ("/no-such-page", "//system", "/SYSTEM", "/System", "/%2Fsystem", "/%2fsystem",
             "/system/", "/static/../system", "/static/%2e%2e/system", "/static/..%2fsystem",
             "/static/./../system", "/static", "/static/", "/static/nope.css", "/static//bphome.css",
             "/Static/bphome.css", "/STATIC/bphome.css", "/SETUP", "/Setup", "/setup/",
             "/setup/x", "/setup/../system", "//setup", "/HEALTHZ", "/healthz/", "/healthz/front",
             "/healthz/home/", "/auth", "/auth/", "/auth/check/", "/auth/other", "/login",
             "/LOGIN", "/login/", "/logout/", "/LOGOUT",
             "/api/event-router/health", "/..", "/.", "/%00", "/system%00", "/system;x")


def call(app, method: str, raw: str, headers: dict[str, str] | None = None
         ) -> tuple[int, dict[str, str], str]:
    """One request, straight to the ASGI app: (status, headers, body)."""
    raw_path, _, query = raw.partition("?")
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": method, "scheme": "http", "path": urllib.parse.unquote(raw_path),
             "raw_path": raw_path.encode(), "query_string": query.encode(), "root_path": "",
             "headers": [(k.lower().encode(), v.encode()) for k, v in
                         {"host": "bphome:8180", **(headers or {})}.items()],
             "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 8001)}
    sent: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return (start["status"], {k.decode().lower(): v.decode() for k, v in start["headers"]},
            body.decode("utf-8", "replace"))


class World:
    """The app with fake sources, its data directory and its marker directory."""

    def __init__(self, tmp_path: Path, secrets: Path, **app_args):
        self.data = tmp_path / "data"
        self.data.mkdir(mode=0o700)
        self.marks = tmp_path / "marks"
        self.marks.mkdir()
        self.clock = Clock()
        self.fakes = fake_sources()
        self.collector = Collector([Source(k, f.lights, f) for k, f in self.fakes.items()],
                                   SecretStore(secrets), clock=self.clock)
        self.gate = Gate(Store(self.data), str(self.marks), STEPS)
        self.app = home_app.create_app(self.collector, clock=self.clock, start_collector=False,
                                       gate=self.gate,
                                       **{"hasher": cheap_hasher(), **app_args})

    def admin(self) -> None:
        Store(self.data).publish_admin(example_admin())

    def steps(self, *names: str) -> None:
        mark_steps(self.marks, names)

    def round(self) -> None:
        asyncio.run(self.collector.run_round())

    def get(self, path: str, headers: dict[str, str] | None = None):
        return call(self.app, "GET", path, headers)

    def session(self) -> dict[str, str]:
        """The Cookie header of a signed-in browser (Task 3.2): a session of the example
        admin from the app's own table. test_bphome_login.py signs in through the form."""
        return {"Cookie": f"bp_session={session_of(self.app, self.clock)}"}


@pytest.fixture
def world(tmp_path, secrets_dir) -> World:  # noqa: F811
    return World(tmp_path, secrets_dir)


def assert_sent_to_setup(answer: tuple[int, dict[str, str], str], what) -> None:
    status, headers, body = answer
    assert status == 302, (what, status, body[:200])
    assert headers.get("location") == "/setup", (what, headers)
    assert body == "", (what, body[:200])
    assert "set-cookie" not in headers, what
    assert headers.get("cache-control") == "no-store", what


# Every way of being short of "setup complete": (an admin record?, the steps marked done).
NOT_COMPLETE = [(False, ()), (False, STEPS[:1]), (False, STEPS), (True, ()), (True, STEPS[:1]),
                (True, STEPS[1:])]


@pytest.mark.parametrize("admin, done", NOT_COMPLETE)
def test_all_paths_redirect_to_setup_before_complete(world, admin, done):
    """Spec 2.2 and the release guard (plan.md:114): before setup is complete every route,
    every unknown path and every variant of a path answers 302 /setup (GET and HEAD) or 405
    (any other method), never a page; a forged X-Forwarded-Uri or -Method changes nothing."""
    if admin:
        world.admin()
    world.steps(*done)
    world.round()
    gated = [p for p in home_app.ROUTES if p not in OPEN]
    # Every navigation view, and (Task 5.2) the approvals event stream.
    assert "/" in gated and "/system" in gated and "/approvals/events" in gated
    assert len(gated) == len(home_app.NAV) + 1
    forged = {"X-Forwarded-Uri": "/static/x", "X-Forwarded-Method": "GET",
              "X-Bp-Client-Ip": "127.0.0.1", "Cookie": "bp_session=anything"}
    for path in (*gated, *ODD_PATHS, "/auth/check", "/system?next=/static/x"):
        for method in ("GET", "HEAD"):
            for headers in (None, forged, {"X-Forwarded-Uri": "/setup"}):
                answer = call(world.app, method, path, headers)
                assert_sent_to_setup(answer, (method, path, headers))
        for method in WRITE_METHODS:
            status, headers, body = call(world.app, method, path, forged)
            if (method, path) == ("POST", "/login"):
                # Task 3.2: the one closed-stack path that takes a post. Without this
                # origin's token it is refused, and it never signs anybody in.
                assert status == 403 and home_app.FORM_EXPIRED in body, (status, body[:200])
                assert "set-cookie" not in headers and "data-light" not in body
                continue
            allow = "GET, HEAD, POST" if path == "/login" else "GET, HEAD"
            assert (status, headers.get("allow")) == (405, allow), (method, path, status)
            assert not any(mark in body.lower() for mark in PAGE_MARKS), (method, path)
    # /logout takes a post only, and a post without a session is sent to setup like the rest.
    for method in ("GET", "HEAD", "PUT", "DELETE"):
        status, headers, _ = call(world.app, method, "/logout", forged)
        assert (status, headers.get("allow")) == (405, "POST"), method
    assert_sent_to_setup(call(world.app, "POST", "/logout", forged), "POST /logout")
    # The four open answers stay open, and none of them is a page of the dashboard.
    assert world.get("/setup")[0] == 200
    assert world.get("/healthz")[0] in (200, 503)
    assert world.get("/healthz/home")[0] in (200, 503)
    status, headers, body = world.get("/static/bphome.css")
    assert status == 200 and headers["content-type"].startswith("text/css") and body
    assert world.get("/static/theme.js")[0] == 200
    for method in WRITE_METHODS:
        status, headers, body = call(world.app, method, "/setup")
        if method != "POST":
            assert (status, headers.get("allow")) == (405, "GET, HEAD, POST"), method
        elif set(done) != set(STEPS):
            # Task 3.3 (spec 2.2): no setup is taken before first start has finished.
            assert (status, body) == (409, "First start has not finished.\n"), (status, body)
        elif admin:
            raise AssertionError("an admin and every step done is not a closed state")
        else:
            # First start is done and nobody has set the stack up: the form is open, and a
            # post without this origin's token is refused.
            assert status == 403 and home_app.FORM_EXPIRED in body, (status, body[:200])
        assert "set-cookie" not in headers, method
    # The answer for the service API routes (spec open call 16): closed.
    status, headers, body = world.get("/auth/ready", forged)
    assert (status, body) == (503, "setup is not complete\n")
    assert "location" not in headers


def assert_sent_to_login(answer: tuple[int, dict[str, str], str], what) -> None:
    status, headers, body = answer
    assert status == 302, (what, status, body[:200])
    assert headers.get("location") == "/login", (what, headers)
    assert body == "", (what, body[:200])
    assert "set-cookie" not in headers, what
    assert headers.get("cache-control") == "no-store", what


def test_setup_complete_unlocks_routes(world):
    """The other half, so the test above cannot pass on an app that redirects always (spec
    S5, plan.md:674). With a record and every step marked: every route is 200 with a
    session and 302 /login without one; /auth/check says 204 with a session and 302 /login
    without; /auth/ready says 204 either way (the service API has its own tokens); /setup is
    over, 303 /login."""
    world.admin()
    world.steps(*STEPS)
    world.round()
    session = world.session()
    forged = {"X-Forwarded-Uri": "/setup", "X-Forwarded-Method": "POST"}
    gated = [p for p in home_app.ROUTES if p not in OPEN]
    for path in home_app.ROUTES:
        status, headers, body = world.get(path, session)
        assert status == 200 and body, (path, status)
        assert "location" not in headers and "set-cookie" not in headers, path
    for path in (*gated, *(p for p in ODD_PATHS if p != "/login"), "/system?next=/static/x"):
        for method in ("GET", "HEAD"):
            for headers in (None, forged, {"Cookie": "bp_session=anything"},
                            {"X-Bp-Client-Ip": "127.0.0.1", "X-Forwarded-Uri": "/static/x"}):
                answer = call(world.app, method, path, headers)
                if path.startswith("/static//"):
                    continue  # the static mount tidies a doubled slash; the gate does not
                assert_sent_to_login(answer, (method, path, headers))
    for headers in (session, {**session, **forged}):
        status, got, body = call(world.app, "GET", "/auth/check", headers)
        assert (status, body) == (204, ""), (status, body)
        assert "location" not in got and "set-cookie" not in got
    for headers in (None, forged):
        assert_sent_to_login(call(world.app, "GET", "/auth/check", headers), headers)
        status, got, body = call(world.app, "GET", "/auth/ready", headers)
        assert (status, body) == (204, ""), (status, body)
        assert "location" not in got and "set-cookie" not in got
    for path in ("/auth/check", "/auth/ready"):
        assert call(world.app, "POST", path, session)[0] == 405
    # /setup is over: the sign-in page without a session, the overview with one.
    for headers, location in ((None, "/login"), (session, "/")):
        status, got, body = world.get("/setup", headers)
        assert (status, got.get("location"), body) == (303, location, "")
    # With a session, unknown paths are the app's plain 404 again, and odd spellings never
    # become a page.
    for path in ODD_PATHS:
        if path == "/login":
            continue
        status, _, body = world.get(path, session)
        # (The static mount tidies a doubled slash itself and serves the stylesheet.)
        assert status == 404 or (status == 200 and path.startswith("/static/")), (path, status)
        assert "<html" not in body.lower(), path
    # Taking a marker or the record away closes the app again at once: nothing is cached,
    # and the session opens nothing.
    os.unlink(world.marks / f"{STEPS[0]}.done")
    assert_sent_to_setup(world.get("/system", session), "a marker went away")
    assert world.get("/auth/ready")[0] == 503
    assert_sent_to_setup(world.get("/auth/check", session), "a marker went away")


def test_api_paths_closed_until_setup(world):
    """Spec open call 16, the offline half of tests/container/test_gate.py's test of this
    name: the service API routes are closed until setup is complete. Caddy asks the home
    app's /auth/ready before it relays /api/event-router/* or a keyed a2a-gateway route
    (the first statement of each block), and /auth/ready answers 503 in every state short
    of complete, whatever the request carries, and 204 once it is: with or without a
    session, because those routes have their own tokens."""
    from test_front_routes import ask, statements, to_service

    rows = dict(statements())
    for block in ("route @event_router {", "route @a2a_keyed {"):
        assert rows[block][:4] == ask("/auth/ready"), block
        assert rows[block][-3:] == to_service(rows[block][-3].split()[1]), block
    carried = {"Authorization": "Bearer EXAMPLE-token", "X-API-Key": "EXAMPLE-key",
               "X-Router-Token": "EXAMPLE-token", "Cookie": "bp_session=anything"}
    closed = (503, "setup is not complete\n")
    for admin, done in NOT_COMPLETE:
        for path in ("admin.json",):
            if (world.data / path).exists():
                os.unlink(world.data / path)
        for name in STEPS:
            if (world.marks / f"{name}.done").exists():
                os.unlink(world.marks / f"{name}.done")
        if admin:
            world.admin()
        world.steps(*done)
        for headers in (None, carried):
            status, got, body = world.get("/auth/ready", headers)
            assert (status, body) == closed, (admin, done, status)
            assert "location" not in got and "set-cookie" not in got
    (world.data / "admin.json").chmod(0o644)  # a record that cannot be read: still closed
    world.steps(*STEPS)
    assert world.get("/auth/ready")[:1] == (503,)
    (world.data / "admin.json").chmod(0o400)
    for headers in (None, carried, world.session()):
        status, got, body = world.get("/auth/ready", headers)
        assert (status, body) == (204, ""), (headers is None, status)


def test_the_default_gate_is_the_real_data_directory_and_markers(secrets_dir):  # noqa: F811
    """An app built without a gate argument reads /data/bphome and /state/firststart, which
    do not exist here: closed, not open."""
    gate = Gate()
    assert str(gate.store.root) == "/data/bphome" and gate.marks == "/state/firststart"
    assert gate.steps == STEPS
    assert gate_module.SETUP_PATH == "/setup"
    clock = Clock()
    collector = Collector([], SecretStore(secrets_dir), clock=clock)
    app = home_app.create_app(collector, clock=clock, start_collector=False)
    for path in ("/", "/system", "/auth/check"):
        assert_sent_to_setup(call(app, "GET", path), path)
    assert call(app, "GET", "/auth/ready")[0] == 503


def rows_of(html: str) -> dict[str, str]:
    return dict(re.findall(r'<li class="light step" data-step="([a-z0-9-]+)" '
                           r'data-state="(?:green|checking)"><span class="dot" aria-hidden="true">'
                           r'</span> <span class="name">[^<]+</span> '
                           r'<span class="word">([^<]+)</span></li>', html))


REFRESH = '<meta http-equiv="refresh" content="5">'


def test_setup_shows_progress(world):
    """Spec 2.2, "Progress view": while first start runs, /setup is the progress page: the
    heading, the refresh line (a meta refresh, no script of its own), one row per store step
    with "Done" or "Waiting" from the markers, the Postgres and Qdrant lights from the
    collector, and what to run when nothing moves. A marker that is a link does not count."""
    world.fakes["qdrant"].answer = {"qdrant": Result("red", "qdrant: not reachable")}
    world.round()
    status, headers, page = world.get("/setup")
    assert status == 200 and headers["content-type"].startswith("text/html")
    assert "<h1>Setting up BPS.ai</h1>" in page
    assert ("<p>First start is preparing the databases. This page refreshes every 5 seconds."
            "</p>") in page
    assert page.count(REFRESH) == 1 and page.index(REFRESH) < page.index("</head>")
    assert len(STEPS) == 4, STEPS
    assert f"0 of {len(STEPS)} steps done" in page
    assert rows_of(page) == {name: "Waiting" for name in STEPS}
    assert list(rows_of(page)) == list(STEPS)
    assert ("<p>If nothing changes for 5 minutes, run docker compose logs firststart.</p>"
            in page)
    lights = dict(re.findall(r'<li class="light" data-light="([a-z-]+)" data-state="[a-z]+">'
                             r'.*?<span class="word">([^<]+)</span>', page, re.S))
    assert lights == {"postgres": "Healthy", "qdrant": "Down"}
    # The existing look, and nothing to click through to: no navigation link, the one theme
    # script and the one theme button, no form.
    assert '<link rel="stylesheet" href="/static/bphome.css">' in page
    assert re.findall(r"<script\b[^>]*>", page, re.I) == ['<script src="/static/theme.js">']
    assert len(re.findall(r"<button\b", page)) == 1
    assert not re.findall(r'<a href="(?!#main")', page), "the setup page links somewhere"
    for tag in ("<form", "<input", "<nav"):
        assert tag not in page.lower(), tag
    assert "Not installed in this build" not in page

    world.steps(STEPS[0])
    page = world.get("/setup")[2]
    assert f"1 of {len(STEPS)} steps done" in page and REFRESH in page
    assert rows_of(page) == {name: "Done" if name == STEPS[0] else "Waiting" for name in STEPS}

    # A link named like the second marker, to a real marker: not a regular file, not done.
    os.symlink(world.marks / f"{STEPS[0]}.done", world.marks / f"{STEPS[1]}.done")
    page = world.get("/setup")[2]
    assert f"1 of {len(STEPS)} steps done" in page and rows_of(page)[STEPS[1]] == "Waiting"
    assert_sent_to_setup(world.get("/"), "a linked marker")
    os.unlink(world.marks / f"{STEPS[1]}.done")

    # Every step done and no admin yet: the progress page is over (no refresh, no step
    # list) and /setup is the setup form (Task 3.3; tests/unit/test_bphome_setup.py).
    # All but the last step done: still the progress page.
    world.steps(*STEPS[1:-1])
    page = world.get("/setup")[2]
    assert f"{len(STEPS) - 1} of {len(STEPS)} steps done" in page and REFRESH in page
    world.steps(STEPS[-1])
    status, _, page = world.get("/setup")
    assert status == 200 and "steps done" not in page and rows_of(page) == {}
    assert REFRESH not in page and "refreshes every" not in page
    assert "<h1>Set up BPS.ai</h1>" in page and "Not installed in this build" not in page
    assert '<form method="post" action="/setup" class="form">' in page
    assert_sent_to_setup(world.get("/"), "first start done, no admin")
    # HEAD answers like GET, without the body.
    status, headers, body = call(world.app, "HEAD", "/setup")
    assert (status, body) == (200, "") and headers["content-type"].startswith("text/html")


def test_setup_progress_without_a_marker_directory(tmp_path, secrets_dir):  # noqa: F811
    """Before first start has ever run there may be no marker directory at all (or one this
    uid cannot read): the page still answers, with every step waiting."""
    world = World(tmp_path, secrets_dir)
    world.marks.rmdir()
    status, _, page = world.get("/setup")
    assert status == 200 and f"0 of {len(STEPS)} steps done" in page
    assert rows_of(page) == {name: "Waiting" for name in STEPS}
    assert_sent_to_setup(world.get("/system"), "no marker directory")


CORRUPT_LINE = "The admin record cannot be read. Run the reset command in the README."


@pytest.mark.parametrize("damage", ["garbage", "empty", "other-schema", "loose-mode", "link",
                                    "directory"])
def test_corrupt_admin_record_closes_everything(world, damage):
    """Spec 2.2 and open call 8: an admin record that is there but cannot be read or parsed
    is not "no admin" (which would reopen setup) and not "set up" (which would open the
    pages): everything answers 302 /setup, the API answer stays 503, and /setup says what is
    wrong and nothing else."""
    world.steps(*STEPS)
    world.round()
    record = world.data / "admin.json"
    good = example_admin().to_json()
    if damage == "garbage":
        record.write_bytes(good[:40])
    elif damage == "empty":
        record.write_bytes(b"")
    elif damage == "other-schema":
        record.write_bytes(good.replace(b"bp-admin/1", b"bp-admin/2"))
    elif damage == "loose-mode":
        record.write_bytes(good)
        record.chmod(0o644)
    elif damage == "link":
        (world.data / "real.json").write_bytes(good)
        (world.data / "real.json").chmod(0o400)
        record.symlink_to(world.data / "real.json")
    else:
        record.mkdir()
    if damage in ("garbage", "empty", "other-schema"):
        record.chmod(0o400)
    for path in (*[p for p in home_app.ROUTES if p not in OPEN], *ODD_PATHS, "/auth/check"):
        assert_sent_to_setup(world.get(path), (damage, path))
    assert world.get("/auth/ready")[:1] == (503,)
    status, headers, page = world.get("/setup")
    assert status == 503 and headers["content-type"].startswith("text/html")
    assert f"<strong>{CORRUPT_LINE}</strong>" in page
    assert "Not installed in this build" not in page and REFRESH not in page
    assert "<form" not in page.lower() and "reset command" not in page.replace(CORRUPT_LINE, "")
    # Nothing of the record reaches the page.
    for piece in ("argon2id", "EXAMPLE", "bp-admin", "admin.json"):
        assert piece not in page, piece
    # The sentence is said on /setup and nowhere else in the app.
    assert world.get("/healthz")[2].count("admin") == 0
    templates = REPO_ROOT / "home" / "bphome" / "templates"
    assert [p.name for p in templates.iterdir() if "reset command" in p.read_text()] == []
    assert home_app.CORRUPT_ADMIN == CORRUPT_LINE


def test_static_files_are_open_only_when_the_mount_serves_them(world):
    """/static/ is open before setup for the login and setup pages' stylesheet, script and
    fonts, and only for a regular file inside the static folder, named by plain segments: a
    link, a folder, a dot segment or a file outside it is the gate's 302."""
    static = home_app.STATIC_DIR
    for name in ("bphome.css", "theme.js"):
        assert gate_module.static_file(static, f"/static/{name}"), name
        assert world.get(f"/static/{name}")[0] == 200
    for path in ("/static", "/static/", "/static/.", "/static/..", "/static/../app.py",
                 "/static/../static/bphome.css", "/static//bphome.css", "/static/bphome.css/",
                 "/static/nope.css", "/Static/bphome.css", "/static/fonts", "/static/\x00",
                 "/static/bphome.css\x00", "/staticx/bphome.css"):
        assert not gate_module.static_file(static, path), path


def test_static_gate_refuses_a_link_out_of_the_folder(tmp_path):
    folder = tmp_path / "static"
    (folder / "sub").mkdir(parents=True)
    (folder / "a.css").write_text("a{}")
    (folder / "sub" / "b.css").write_text("b{}")
    (tmp_path / "secret.txt").write_text("x")
    (folder / "out.css").symlink_to(tmp_path / "secret.txt")
    (folder / "linkdir").symlink_to(folder / "sub")
    assert gate_module.static_file(folder, "/static/a.css")
    assert gate_module.static_file(folder, "/static/sub/b.css")
    assert not gate_module.static_file(folder, "/static/out.css")
    assert not gate_module.static_file(folder, "/static/linkdir/b.css")
    assert not gate_module.static_file(folder, "/static/sub")


def test_auth_answers_never_depend_on_request_headers():
    """Spec 2.2: /auth/check and /auth/ready decide from the app's own state. The exemptions
    live in Caddy's matchers and in the gate's exact paths, so nothing in the gate or the app
    reads X-Forwarded-Uri or X-Forwarded-Method, and every Location is a constant."""
    for name in ("gate.py", "app.py"):
        code = (REPO_ROOT / "home" / "bphome" / name).read_text()
        lower = code.lower()
        assert "x-forwarded" not in lower and "forwarded_" not in lower, name
    gate_code = (REPO_ROOT / "home" / "bphome" / "gate.py").read_text()
    assert re.findall(r'\(b"location", ([^,]+)\),', gate_code) == ["location.encode()"]
    # Every place a redirect can come from returns a constant (or None): no "next", nothing
    # taken from the request (Task 3.2, spec review focus "Open redirect").
    import ast
    tree = ast.parse(gate_code)
    returned = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "redirect":
            for sub in ast.walk(node):
                if isinstance(sub, ast.Return):
                    returned.add(ast.unparse(sub.value))
    assert returned == {"None", "SETUP_PATH", "LOGIN_PATH", "self.access.redirect(scope)"}
    assert (gate_module.SETUP_PATH, gate_module.LOGIN_PATH) == ("/setup", "/login")
    app_code = (REPO_ROOT / "home" / "bphome" / "app.py").read_text()
    locations = set(re.findall(r'"location": ([A-Za-z_.]+)', app_code))
    # Task 5.2: a decision lands back on the approvals view, a constant too. A started scan
    # lands on its own page: the constant path, and the id Code Hardener gave it in the query.
    assert locations == {"location", "SETUP_PATH", "LOGIN_PATH", "AFTER_SIGN_IN",
                         "APPROVALS_PATH", "PRD_PATH", "prdpage.address", "DESIGN_PATH",
                         "designpage.address", "CODEHARDENER_PATH", "ch_scans.address"}, locations
    # The PRD page lands on the document that was saved: a constant and that record's id, which
    # the home app made (tests/unit/test_bphome_prd.py), never the text of a request.
    page_code = (REPO_ROOT / "home" / "bphome" / "prdpage.py").read_text()
    assert '    return f"/prd?id={doc.id}"\n' in page_code
    # And the Design page likewise.
    page_code = (REPO_ROOT / "home" / "bphome" / "designpage.py").read_text()
    assert '    return f"/design?id={doc.id}"\n' in page_code
    assert app_code.count("ch_scans.address(") == 1 == app_code.count("ch_scans.address(made)")
    assert app_code.count("made = await scans.start(chosen, kind)") == 1
    for hostile in ("//evil.example", "https://evil.example/", "\r\nX: 1", "../login"):
        where = codehardener_scans.address(hostile)
        assert re.fullmatch(r"/codehardener\?scan=[A-Za-z0-9%.+_-]+", where), where
    assert home_app.APPROVALS_PATH == "/approvals"
    assert home_app.AFTER_SIGN_IN == "/"
    assert "next" not in re.findall(r'form\["([a-z0-9_]+)"\]', app_code)


def test_healthz_from_outside_is_one_line(world):
    """Spec open call 10: /healthz is open, so it says how many lights are healthy and which
    are not, and no reason; the reasons are on the System page, behind the gate."""
    world.admin()
    world.steps(*STEPS)
    world.fakes["valkey"].answer = {"valkey": Result("red", "valkey: PING did not answer PONG")}
    world.fakes["first-start"].answer = {"first-start": Result(
        "red", "first-start: not complete: 1 of 2 store steps done; not done: "
               "qdrant-health-collection")}
    world.round()
    status, _, body = world.get("/healthz")
    assert status == 503
    assert body == "healthz: 19 of 21 services healthy; not healthy: first-start, valkey\n"
    assert "PONG" in world.get("/system", world.session())[2]
