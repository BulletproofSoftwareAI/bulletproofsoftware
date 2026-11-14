"""The home app: the overview at /, the System view, the navigation views, /healthz
and /healthz/front (plan Revision 6, calls 6, 9, 11, 18 and 22).

Every page renders from the collector's cache and never waits on a source. A
light with no result yet reads "Checking"; a result older than 30 s reads "Stale"
with its last-good time, never its old word. Every other panel and navigation
view says truthfully that it is not installed (or, for the current-project band
and Activity, not connected) in this build. Every route answers GET and HEAD
only; any other method gets 405 before routing. Pages carry no script, no style
and no form, and every value from a source is escaped by Jinja2's autoescape.

/healthz is the whole stack: 200 only when every light is green and fresh.
/healthz/front is the front container's own Docker health check: the home app
answers and its collector started a round within the last 30 s.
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
from fastapi.responses import HTMLResponse, PlainTextResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .collector import Collector
from .lights import HEALTHZ_WORDS, LIGHTS, WORDS

STALE_AFTER_S = 30
HOST = "127.0.0.1"
PORT = 8001
ALLOWED = ("GET", "HEAD")
COMMON_HEADERS = [(b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff"),
                  (b"referrer-policy", b"no-referrer")]

NAV: tuple[tuple[str, str], ...] = (
    ("/", "Overview"), ("/project", "Project"), ("/memory", "Memory"),
    ("/codehardener", "Code hardener"), ("/compliance", "Compliance"), ("/docs", "Documentation"),
    ("/economics", "Economics"), ("/approvals", "Approvals"), ("/terminal", "Terminal"),
    ("/system", "System"),
)

# The navigation views that have nothing to show yet: what each will hold, and the
# part of the plan (docs/plan.md) that brings it.
ABSENT = {
    "/project": "The current project, its step and its gates, from the project-state exporter.",
    "/memory": "Memory's pages: totals, recent decisions, conflicts and search.",
    "/codehardener": "Code hardener's findings, quality score and scans.",
    "/compliance": "The compliance portal: controls, evidence and gates.",
    "/docs": "The documentation portal.",
    "/economics": "Agent economics: the value figure, its trend and anomalies.",
    "/approvals": "Governance approvals and decisions that wait on you.",
    "/terminal": "A browser terminal into the workspace.",
}
ARRIVES_WITH = {"/project": "Task 1.8", "/memory": "Task 2.2", "/codehardener": "Milestone 7",
                "/compliance": "Task 2.3", "/docs": "Task 2.10", "/economics": "Task 2.6",
                "/approvals": "Task 5.2", "/terminal": "Task 4.4"}

# The overview's panels other than System: (key, heading, word, what appears here).
NOT_INSTALLED = "Not installed in this build"
NOT_CONNECTED = "Not connected in this build"
PANELS = (
    ("project", "Current project", NOT_CONNECTED,
     "The current project, its step and its gates appear here once the project-state "
     "exporter is connected."),
    ("needs-you", "Needs you", NOT_INSTALLED,
     "Approvals and decisions that wait on you are collected here once governance approvals "
     "are installed."),
    ("activity", "Activity", NOT_CONNECTED,
     "One feed of what every component did appears here once the front door has a read token "
     "for the event router."),
    ("memory", "Memory", NOT_INSTALLED,
     "Totals, today's additions and recent decisions appear here once memory is installed."),
    ("codehardener", "Code hardener", NOT_INSTALLED,
     "The quality score and open findings appear here once code hardener is installed."),
    ("compliance", "Compliance", NOT_INSTALLED,
     "Controls with current evidence and open gates appear here once compliance is "
     "installed."),
    ("docs", "Documentation", NOT_INSTALLED,
     "Recently changed documents appear here once the documentation portal is installed."),
    ("economics", "Economics", NOT_INSTALLED,
     "The value figure for this month appears here once agent economics is installed."),
)

ROUTES: tuple[str, ...] = ("/", "/system", "/healthz", "/healthz/front",
                           *(path for path, _ in NAV if path not in ("/", "/system")))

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
                         fix="the collector has not refreshed this light; run docker compose "
                             "logs front")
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
               start_collector: bool = True) -> FastAPI:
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
    app.add_middleware(ReadOnly)

    def page(template: str, current: str, title: str, **extra) -> HTMLResponse:
        lights = view(collector, clock())
        html = _TEMPLATES.get_template(template).render(
            nav=NAV, current=current, title=title, lights=lights,
            healthy=sum(1 for light in lights if light["state"] == "green"), total=len(lights),
            **extra)
        return HTMLResponse(html)

    def route(path: str):
        def register(fn):
            app.add_api_route(path, fn, methods=list(ALLOWED), include_in_schema=False)
            return fn
        return register

    @route("/")
    async def overview() -> HTMLResponse:
        return page("overview.html", "/", "Overview", panels=PANELS)

    @route("/system")
    async def system() -> HTMLResponse:
        return page("system.html", "/system", "System")

    def absent_view(path: str, label: str):
        async def absent() -> HTMLResponse:
            return page("absent.html", path, label, word=NOT_INSTALLED, holds=ABSENT[path],
                        arrives=ARRIVES_WITH[path])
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
        lines = [f"healthz: {healthy} of {len(lights)} services healthy; not healthy: "
                 + ", ".join(light["name"] for light in bad)]
        lines += [f"{light['name']}: {HEALTHZ_WORDS[light['state']]}: {light['reason']}"
                  for light in bad]
        return PlainTextResponse("\n".join(lines) + "\n", status_code=503)

    @route("/healthz/front")
    async def healthz_front(request: Request) -> PlainTextResponse:
        task = request.app.state.collector_task
        started = collector.round_started_at
        if task is not None and task.done():
            return PlainTextResponse("healthz/front: the collector stopped\n", status_code=503)
        if started is None:
            return PlainTextResponse("healthz/front: the collector has not started\n",
                                     status_code=503)
        age = clock() - started
        if age > STALE_AFTER_S:
            return PlainTextResponse(f"healthz/front: the collector has not started a round for "
                                     f"{int(age)} s\n", status_code=503)
        return PlainTextResponse(f"healthz/front: ok: the home app answers; the collector started "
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
    collector = Collector(default_sources(store), store)
    uvicorn.run(create_app(collector), host=HOST, port=PORT, workers=1, proxy_headers=False,
                server_header=False, access_log=False, log_level="info", lifespan="on")
    return 0
