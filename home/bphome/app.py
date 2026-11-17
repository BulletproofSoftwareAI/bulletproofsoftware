"""The home app: the overview at /, the System view, the navigation views, /healthz
and /healthz/home (plan Revision 6, calls 6, 9, 11, 18 and 22; Milestone 3, slice S1), and
since Task 3.1 the setup-only gate: /setup, /auth/check and /auth/ready (gate.py).

Every page renders from the collector's cache and never waits on a source. A
light with no result yet reads "Checking"; a result older than 30 s reads "Stale"
with its last-good time, never its old word. The current-project band (Task 1.8)
renders the project-state exporter's summary from the same cache, under the same
30 s rule (project.py). Every other panel and navigation view says truthfully that
it is not installed (or, for Activity, not connected) in this build. Every route answers GET and HEAD
only; any other method gets 405 before routing. Pages carry no script, no style
and no form, and every value from a source is escaped by Jinja2's autoescape.

/healthz is the whole stack: 200 only when every light is green and fresh. It is open
(Caddy relays it without asking, and the gate lets it through before setup), so it is one
line: how many lights are healthy and the names of those that are not. The reasons are on
the System page, behind the gate (Milestone 3 spec, open call 10).
/healthz/home is this container's own health: the home app answers and its collector
started a round within the last 30 s. Since Milestone 3 (slice S1) the app runs in its
own container, bphome, behind stack-gateway; that container's check (data/check) and
the gateway's relay probe ask /healthz/home, and Caddy, in the front container, does not
route it. /healthz/front is Caddy's own answer now, so the app has no such route.

Until setup is complete (an admin record, and every first-start step marked done) every
path but /setup, the two health routes and the files under /static answers 302 /setup:
GateMiddleware decides on the exact path, whatever Caddy matched. /setup shows first
start's progress, then (in this build) the truthful empty state of the setup form.
/auth/check and /auth/ready give Caddy's forward_auth the same decision; Caddy answers 404
for /auth/* from outside.

The look (S3, calls 12, 13, 14, 21): one stylesheet and the theme script under
/static (fonts there too, in the image), and the strict content security policy
on every response, so nothing on the page loads from outside the stack.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
from pathlib import Path
from typing import Callable

import jinja2
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.staticfiles import StaticFiles

from . import gate as gates
from .collector import Collector
from .gate import AUTH_CHECK, AUTH_READY, SETUP_PATH, Gate, GateMiddleware, session_allows
from .lights import BY_NAME, LIGHTS, WORDS
from .project import ProjectCache, band_view

STALE_AFTER_S = 30
# The collector that refreshes the lights runs in this app, in bphome's container.
STALE_FIX = ("This light has not been refreshed. Run docker compose logs bphome, then docker "
             "compose restart bphome")
HOST = "127.0.0.1"
PORT = 8001
ALLOWED = ("GET", "HEAD")
CSP = "default-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'"
STATIC_DIR = Path(__file__).with_name("static")
COMMON_HEADERS = [(b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff"),
                  (b"referrer-policy", b"no-referrer"),
                  (b"content-security-policy", CSP.encode())]

NAV: tuple[tuple[str, str], ...] = (
    ("/", "Overview"), ("/project", "Project"), ("/memory", "Memory"),
    ("/codehardener", "Code hardener"), ("/compliance", "Compliance"), ("/docs", "Documentation"),
    ("/economics", "Economics"), ("/approvals", "Approvals"), ("/terminal", "Terminal"),
    ("/system", "System"),
)

# The navigation views that have nothing to show yet: what each will hold.
ABSENT = {
    "/project": "The current project, the step it is on, its gates and the decisions that "
                "wait on you.",
    "/memory": "Memory's own pages: totals, recent decisions, conflicts and search.",
    "/codehardener": "Code hardener's findings, its quality score and every scan.",
    "/compliance": "The compliance portal: controls, evidence, gates and documents.",
    "/docs": "The documentation portal: every project's documents, and search.",
    "/economics": "Agent economics: the value figure, its trend and any anomalies.",
    "/approvals": "Governance approvals and sign-offs that wait on you.",
    "/terminal": "A terminal into the workspace, in this browser tab.",
}
ABSENT_NEXT = ("This build does not include it yet. When it does, it opens on this page, "
               "inside this frame, with the same navigation.")

# The overview's panels other than System: (key, heading, word, what appears here, grid
# span). The spans are the mockup's 12-column layout.
NOT_INSTALLED = "Not installed in this build"
NOT_CONNECTED = "Not connected in this build"
PANELS = (
    ("needs-you", "Needs you", NOT_INSTALLED,
     "Approvals and decisions that wait on you are collected here once governance approvals "
     "are part of this build.", "c5"),
    ("activity", "Activity", NOT_CONNECTED,
     "One feed of what every part of BPS.ai did appears here once the front door can read "
     "the event router.", "c7"),
    ("memory", "Memory", NOT_INSTALLED,
     "Totals, today's additions and recent decisions appear here once memory is part of this "
     "build.", "c4"),
    ("codehardener", "Code hardener", NOT_INSTALLED,
     "The quality score and open findings appear here once code hardener is part of this "
     "build.", "c4"),
    ("compliance", "Compliance", NOT_INSTALLED,
     "Controls with current evidence and open gates appear here once compliance is part of "
     "this build.", "c4"),
    ("docs", "Documentation", NOT_INSTALLED,
     "Recently changed documents appear here once the documentation portal is part of this "
     "build.", "c6"),
    ("economics", "Economics", NOT_INSTALLED,
     "The value figure for this month appears here once agent economics is part of this "
     "build.", "c6"),
)
# The band without a run (Task 1.8): what makes one appear. The terminal that would start
# one is not in this build yet, so the line names the file, not the terminal.
BAND_EMPTY = ("No project yet. A conductor run appears here as soon as a project folder in "
              "the workspace holds its conductor-state.json.")
# Where each overview panel's full view opens (a link, not an action).
OPENS = {"needs-you": "/approvals", "memory": "/memory", "codehardener": "/codehardener",
         "compliance": "/compliance", "docs": "/docs", "economics": "/economics",
         "system": "/system"}

# This container's own health, asked on loopback by data/check and through the relay by
# the gateway's probe; never sent here by Caddy.
HEALTH_ROUTE = "/healthz/home"
# The routes Caddy sends to this app (tests/unit/test_front_routes.py pins its matcher to
# these), and every route the app answers.
FRONT_ROUTES: tuple[str, ...] = ("/", "/system", "/healthz",
                                 *(path for path, _ in NAV if path not in ("/", "/system")))
ROUTES: tuple[str, ...] = (*FRONT_ROUTES, HEALTH_ROUTE)

# /setup (Milestone 3 spec 2.2). While first start runs: the progress view, with the two
# stores' lights. After it, with no admin: the setup form's empty state (the form is Task
# 3.3). With an admin record that cannot be read: one sentence (open call 8; the reset
# command is a later task, and no other page names it).
SETUP_PROGRESS_TITLE = "Setting up BPS.ai"
SETUP_TITLE = "Set up BPS.ai"
SETUP_STORE_LIGHTS = ("postgres", "qdrant")
SETUP_NEXT = ("This build does not include it yet. When it does, it opens on this page once "
              "first start is done.")
CORRUPT_ADMIN = "The admin record cannot be read. Run the reset command in the README."
# Where /setup sends a browser once setup is complete. The spec's answer is /login, which
# Task 3.2 adds; until then it is the overview.
AFTER_SETUP = "/"

_TEMPLATES = jinja2.Environment(
    loader=jinja2.FileSystemLoader(Path(__file__).with_name("templates")),
    autoescape=True, undefined=jinja2.StrictUndefined, trim_blocks=True, lstrip_blocks=True)


def when(t: float | None) -> str:
    if t is None:
        return "never"
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(t))


def view(collector: Collector, now: float) -> list[dict]:
    """Each light as the page shows it, computed now from the cache."""
    out = []
    for spec in LIGHTS:
        entry = collector.entries.get(spec.name)
        light = {"name": spec.name, "label": spec.label, "checked": None, "last_good": None,
                 "fix": None}
        if entry is None:
            light.update(state="checking", reason=f"{spec.name}: no result yet")
        elif now - entry.checked_at > STALE_AFTER_S:
            light.update(state="stale",
                         reason=f"{spec.name}: no result for {int(now - entry.checked_at)} s",
                         checked=when(entry.checked_at), last_good=when(entry.last_good_at),
                         fix=STALE_FIX)
        else:
            light.update(state=entry.state, reason=entry.reason, checked=when(entry.checked_at))
            if entry.state != "green":
                light.update(last_good=when(entry.last_good_at), fix=entry.fix or spec.fix)
        light["word"] = WORDS[light["state"]]
        out.append(light)
    return out


class ReadOnly:
    """GET and HEAD only, on every path, before routing (plan Revision 6, call 11);
    the common headers on every response; no body on HEAD."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        method = scope["method"]
        if method not in ALLOWED:
            body = b"method not allowed\n"
            await send({"type": "http.response.start", "status": 405, "headers": [
                (b"content-type", b"text/plain; charset=utf-8"), (b"allow", b"GET, HEAD"),
                (b"content-length", str(len(body)).encode()), *COMMON_HEADERS]})
            await send({"type": "http.response.body", "body": body})
            return
        names = {name for name, _ in COMMON_HEADERS}

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", [])
                           if k.lower() not in names]
                message = {**message, "headers": headers + COMMON_HEADERS}
            elif message["type"] == "http.response.body" and method == "HEAD":
                message = {**message, "body": b""}
            await send(message)

        await self.app(scope, receive, send_with_headers)


def create_app(collector: Collector, clock: Callable[[], float] = time.time,
               start_collector: bool = True, project: ProjectCache | None = None,
               gate: Gate | None = None) -> FastAPI:
    project = project if project is not None else ProjectCache()
    # The real data directory and markers unless a test names others: never "no gate".
    gate = gate if gate is not None else Gate()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        task = asyncio.create_task(collector.run_forever()) if start_collector else None
        app.state.collector_task = task
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None,
                  swagger_ui_oauth2_redirect_url=None, redirect_slashes=False, lifespan=lifespan)
    app.state.collector_task = None
    # Added first, so it runs inside ReadOnly: a write method is 405 before the gate, and
    # the gate's own redirect carries the common headers.
    app.add_middleware(GateMiddleware, gate=gate, static_dir=STATIC_DIR)
    app.add_middleware(ReadOnly)
    # The stylesheet, the theme script and (in the image) the fonts; no directory listing,
    # no link followed out of the folder.
    app.mount("/static", StaticFiles(directory=STATIC_DIR, follow_symlink=False), name="static")

    def page(template: str, current: str, title: str, nav=NAV, status: int = 200,
             **extra) -> HTMLResponse:
        lights = view(collector, clock())
        healthy = sum(1 for light in lights if light["state"] == "green")
        states = {light["state"] for light in lights}
        # The bar's dot: green only when every light is; red when any is down or stale.
        overall = ("green" if healthy == len(lights) else
                   "red" if states & {"red", "stale"} else "amber")
        html = _TEMPLATES.get_template(template).render(
            nav=nav, current=current, title=title, lights=lights, healthy=healthy,
            total=len(lights), overall=overall, **extra)
        return HTMLResponse(html, status_code=status)

    def route(path: str):
        def register(fn):
            app.add_api_route(path, fn, methods=list(ALLOWED), include_in_schema=False)
            return fn
        return register

    @route("/")
    async def overview() -> HTMLResponse:
        band = band_view(collector.entries.get("workspace"), project, clock(), when,
                         BY_NAME["workspace"].fix)
        return page("overview.html", "/", "Overview", panels=PANELS, opens=OPENS, band=band,
                    band_empty=BAND_EMPTY)

    @route("/system")
    async def system() -> HTMLResponse:
        return page("system.html", "/system", "System")

    def absent_view(path: str, label: str):
        async def absent() -> HTMLResponse:
            return page("absent.html", path, label, word=NOT_INSTALLED, holds=ABSENT[path],
                        next_line=ABSENT_NEXT)
        absent.__name__ = f"absent_{label.lower().replace(' ', '_')}"
        return absent

    for path, label in NAV:
        if path not in ("/", "/system"):
            route(path)(absent_view(path, label))

    @route("/healthz")
    async def healthz() -> PlainTextResponse:
        lights = view(collector, clock())
        bad = [light for light in lights if light["state"] != "green"]
        healthy = len(lights) - len(bad)
        if not bad:
            return PlainTextResponse(f"healthz: ok: {healthy} of {len(lights)} services healthy\n")
        # One line, names only: this route is open, and a reason can name a host, a port or
        # an error text. The System page has each light's reason.
        return PlainTextResponse(
            f"healthz: {healthy} of {len(lights)} services healthy; not healthy: "
            + ", ".join(light["name"] for light in bad) + "\n", status_code=503)

    @route(SETUP_PATH)
    async def setup() -> Response:
        state = gate.state()
        if state == gates.COMPLETE:
            # The spec's answer is 303 /login; /login arrives with Task 3.2 (AFTER_SETUP).
            return Response(status_code=303, headers={"location": AFTER_SETUP})
        steps = gate.step_marks()
        # No navigation on this page: every link in it would only come back here.
        return page("setup.html", SETUP_PATH,
                    SETUP_PROGRESS_TITLE if state == gates.FIRST_START else SETUP_TITLE,
                    nav=(), status=503 if state == gates.CORRUPT else 200, state=state,
                    steps=steps, done=sum(1 for _, marked in steps if marked),
                    store_lights=SETUP_STORE_LIGHTS, word=NOT_INSTALLED, next_line=SETUP_NEXT,
                    corrupt_line=CORRUPT_ADMIN)

    # Caddy's forward_auth asks these two before it relays a request (the Caddyfile); it
    # answers 404 itself for /auth/* from outside. Neither reads anything of the request
    # that a client chooses: the decision is the gate's state (and, from Task 3.2 on, the
    # session cookie in session_allows), and each Location is a constant.
    @route(AUTH_CHECK)
    async def auth_check(request: Request) -> Response:
        if gate.complete() and session_allows(request.scope):
            return Response(status_code=204)
        return Response(status_code=302, headers={"location": SETUP_PATH})

    @route(AUTH_READY)
    async def auth_ready() -> Response:
        if gate.complete():
            return Response(status_code=204)
        return PlainTextResponse("setup is not complete\n", status_code=503)

    @route(HEALTH_ROUTE)
    async def healthz_home(request: Request) -> PlainTextResponse:
        # Every line starts "bphome: ", the service's name, as a check's reason does; only
        # the healthy one holds "bphome: ok", the relay probe's marker (data/probe).
        task = request.app.state.collector_task
        started = collector.round_started_at
        if task is not None and task.done():
            return PlainTextResponse("bphome: the collector stopped\n", status_code=503)
        if started is None:
            return PlainTextResponse("bphome: the collector has not started\n",
                                     status_code=503)
        age = clock() - started
        if age > STALE_AFTER_S:
            return PlainTextResponse(f"bphome: the collector has not started a round for "
                                     f"{int(age)} s\n", status_code=503)
        return PlainTextResponse(f"bphome: ok: the home app answers; the collector started "
                                 f"a round {max(0, int(age))} s ago\n")

    @app.exception_handler(StarletteHTTPException)
    async def plain_errors(request: Request, exc: StarletteHTTPException) -> PlainTextResponse:
        text = "not found" if exc.status_code == 404 else "error"
        return PlainTextResponse(f"{text}\n", status_code=exc.status_code)

    return app


def serve() -> int:
    """Run the home app on 127.0.0.1:8001 with the live sources (bphome-serve)."""
    import uvicorn

    from .probes import default_sources
    from .secrets import SecretStore

    store = SecretStore(os.environ.get("BP_HOME_SECRETS", "/secrets/bphome"))
    project = ProjectCache()
    collector = Collector(default_sources(store, project), store)
    uvicorn.run(create_app(collector, project=project), host=HOST, port=PORT, workers=1, proxy_headers=False,
                server_header=False, access_log=False, log_level="info", lifespan="on")
    return 0
