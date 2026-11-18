"""The home app: the overview at /, the System view, the navigation views, /healthz
and /healthz/front (plan Revision 6, calls 6, 9, 11, 18 and 22).

Every page renders from the collector's cache and never waits on a source. A
light with no result yet reads "Checking"; a result older than 30 s reads "Stale"
with its last-good time, never its old word. The current-project band (Task 1.8)
renders the project-state exporter's summary from the same cache, under the same
30 s rule (project.py), and so does the System view's task-outcomes panel from
metrics-engine (outcomes.py, Task 2.5). The Documentation panel (Task 2.10) shows
docs-portal's light from the same cache, and the /docs view says the portal's pages
cannot open in this frame yet. Every other panel and navigation view says truthfully that
it is not installed (or, for Activity, not connected) in this build. Every route answers GET and HEAD
only; any other method gets 405 before routing. Pages carry no script, no style
and no form, and every value from a source is escaped by Jinja2's autoescape.

/healthz is the whole stack: 200 only when every light is green and fresh.
/healthz/front is the front container's own Docker health check: the home app
answers and its collector started a round within the last 30 s.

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
from fastapi.responses import HTMLResponse, PlainTextResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.staticfiles import StaticFiles

from .collector import Collector
from .lights import BY_NAME, HEALTHZ_WORDS, LIGHTS, WORDS
from .memory import MemoryCache
from .memory import panel_view as memory_panel_view
from .outcomes import KEY as OUTCOMES_KEY
from .outcomes import OutcomesCache, panel_view
from .project import ProjectCache, band_view

STALE_AFTER_S = 30
STALE_FIX = ("This light has not been refreshed. Run docker compose logs front, then docker "
             "compose restart front")
HOST = "127.0.0.1"
PORT = 8001
ALLOWED = ("GET", "HEAD")
CSP = "default-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'"
STATIC_DIR = Path(__file__).with_name("static")
# The C resolver's (glibc) own variables: every probe sends its credential to a compose
# name (postgres, qdrant, valkey, workspace, metrics-engine, memory-dashboard), so serve()
# removes them before any source is built (whole-branch review, findings 1-3).
RESOLVER = ("LOCALDOMAIN", "RES_OPTIONS", "HOSTALIASES", "RESOLV_HOST_CONF")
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
    "/docs": "The documentation portal's pages: every project's documents, and search.",
    "/economics": "Agent economics: the value figure, its trend and any anomalies.",
    "/approvals": "Governance approvals and sign-offs that wait on you.",
    "/terminal": "A terminal into the workspace, in this browser tab.",
}
ABSENT_NEXT = ("This build does not include it yet. When it does, it opens on this page, "
               "inside this frame, with the same navigation.")
# The documentation portal runs in this build (Task 2.10), but its pages refuse to be
# framed and link from the site root, so /docs stays this app's page and says so.
DOCS_VIEW_WORD = "Not in this frame yet"
DOCS_VIEW_NEXT = ("The documentation portal runs in this build, and its light on the System "
                  "page shows its health. Its pages cannot open inside this frame yet; when "
                  "they can, they open on this page, with the same navigation.")
# compliance's bpcd runs in this build too (Task 2.3), and its portal refuses to be framed
# (frame-ancestors 'none', X-Frame-Options: DENY), so /compliance says the same.
COMPLIANCE_VIEW_NEXT = ("The compliance server runs in this build, and its light on the System "
                        "page shows its health. Its portal cannot open inside this frame yet; "
                        "when it can, it opens on this page, with the same navigation.")
VIEW_WORDS = {"/docs": (DOCS_VIEW_WORD, DOCS_VIEW_NEXT),
              "/compliance": (DOCS_VIEW_WORD, COMPLIANCE_VIEW_NEXT)}

# The overview's panels other than System: (key, heading, word, what appears here, grid
# span). The spans are the mockup's 12-column layout.
NOT_INSTALLED = "Not installed in this build"
NOT_CONNECTED = "Not connected in this build"
# A live panel (Task 2.10) shows its service's light from the same cache, in full, with
# no word of its own: the Documentation panel shows docs-portal's own check (its token
# gate and its listing of /work). The portal offers no list of documents or search
# to this page, so the panel says where those will appear and shows no sample data.
# The Compliance panel (Task 2.3) shows bpcd's own check (the ledger, the summary gate,
# timestamping off); the controls and gates come from bpcd's read-only summary, which this
# app holds no token for in this build, so it says where they will appear.
LIVE_PANELS = {"docs": "docs-portal", "compliance": "compliance"}
DOCS_GAP = ("Recently changed documents and search appear here once the documentation "
            "portal can hand them to this page.")
COMPLIANCE_GAP = ("Controls with current evidence and open gates appear here once the front "
                  "door can read compliance's summary.")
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
    ("compliance", "Compliance", None, COMPLIANCE_GAP, "c4"),
    ("docs", "Documentation", None, DOCS_GAP, "c6"),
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
               outcomes: OutcomesCache | None = None,
               memory: MemoryCache | None = None) -> FastAPI:
    """``memory``: the Memory panel's cache (Task 2.2, M11), filled by its source; None keeps
    the panel "Not installed in this build"."""
    project = project if project is not None else ProjectCache()
    outcomes = outcomes if outcomes is not None else OutcomesCache()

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
    # The stylesheet, the theme script and (in the image) the fonts; no directory listing,
    # no link followed out of the folder.
    app.mount("/static", StaticFiles(directory=STATIC_DIR, follow_symlink=False), name="static")

    def page(template: str, current: str, title: str, **extra) -> HTMLResponse:
        lights = view(collector, clock())
        healthy = sum(1 for light in lights if light["state"] == "green")
        states = {light["state"] for light in lights}
        # The bar's dot: green only when every light is; red when any is down or stale.
        overall = ("green" if healthy == len(lights) else
                   "red" if states & {"red", "stale"} else "amber")
        html = _TEMPLATES.get_template(template).render(
            nav=NAV, current=current, title=title, lights=lights, healthy=healthy,
            total=len(lights), overall=overall, **extra)
        return HTMLResponse(html)

    def route(path: str):
        def register(fn):
            app.add_api_route(path, fn, methods=list(ALLOWED), include_in_schema=False)
            return fn
        return register

    @route("/")
    async def overview() -> HTMLResponse:
        band = band_view(collector.entries.get("workspace"), project, clock(), when,
                         BY_NAME["workspace"].fix)
        mem = memory_panel_view(memory, clock(), when) if memory is not None else None
        return page("overview.html", "/", "Overview", panels=PANELS, opens=OPENS, band=band,
                    band_empty=BAND_EMPTY, live=LIVE_PANELS, mem=mem)

    @route("/system")
    async def system() -> HTMLResponse:
        panel = panel_view(collector.entries.get(OUTCOMES_KEY),
                           collector.entries.get("metrics-engine"), outcomes, clock(), when)
        return page("system.html", "/system", "System", outcomes=panel)

    def absent_view(path: str, label: str):
        word, next_line = VIEW_WORDS.get(path, (NOT_INSTALLED, ABSENT_NEXT))

        async def absent() -> HTMLResponse:
            return page("absent.html", path, label, word=word, holds=ABSENT[path],
                        next_line=next_line)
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
    for name in RESOLVER:
        os.environ.pop(name, None)
    import uvicorn

    from .probes import default_sources
    from .secrets import SecretStore

    store = SecretStore(os.environ.get("BP_HOME_SECRETS", "/secrets/bphome"))
    project = ProjectCache()
    outcomes = OutcomesCache()
    memory_cache = MemoryCache()
    collector = Collector(default_sources(store, project, outcomes=outcomes, memory=memory_cache),
                          store)
    uvicorn.run(create_app(collector, project=project, outcomes=outcomes, memory=memory_cache),
                host=HOST, port=PORT, workers=1, proxy_headers=False,
                server_header=False, access_log=False, log_level="info", lifespan="on")
    return 0
