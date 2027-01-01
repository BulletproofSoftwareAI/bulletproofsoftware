"""The home app: the overview at /, each tool's pages, the stack's pages, /healthz
and /healthz/home (plan Revision 6, calls 6, 9, 11, 18 and 22; Milestone 3, slice S1), the
setup-only gate of Task 3.1 (/setup, /auth/check and /auth/ready; gate.py), since Task 3.2
sign-in (/login and /logout, and a session for every page) and since Task 3.3 the setup
form on /setup.

Every page renders from the collector's cache and never waits on a source, but the Code
hardener view: its projects, scans and findings are asked for while it is made, each request cut
off after 3 s (codehardener_scans.py). A
light with no result yet reads "Checking"; a result older than 30 s reads "Stale"
with its last-good time, never its old word. The current-project band (Task 1.8)
renders the project-state exporter's summary from the same cache, under the same
30 s rule (project.py), and so does the task-outcomes panel on /system from
metrics-engine (outcomes.py, Task 2.5). The Code hardener view shows Code
Hardener's own summary, or that it is not installed or not reachable, from the same cache
(codehardener.py; the owner's ruling, 2026-11-30). /agentxdr shows AgentXDR's own
health document, or that it is not installed or not reachable, from the same cache
(agentxdr.py, C5.3), and its alerts (agentxdr_alerts.py). The /memory, /compliance and /docs views frame
each component's own pages (W12, FRAMES and templates/frame.html), with what this app itself
knows of the component above them (for Compliance its figures, compliance.py), or, when the component's
tool is not installed (FRAME_LIGHTS), say so with the one command that adds it and frame
nothing. /authorization shows the broker's light and leads to its console. The Economics view
shows the cost events metrics-engine recorded and the current run's own figures
(economics.py), /context and /gates what context-guard and the governance gates recorded in
the workspace (agentrecord.py), and /activity the records this app reads (activity.py);
what is not measured or not connected says so. The overview is one row for each tool, made from those same views
(tools.py, which also holds the menu and the tabs). No page shows sample data. Every route answers GET and HEAD
only, and any other method gets 405 before routing, except that exactly the paths of
gate.FORM_PATHS take a form post. Pages carry no inline script and no style of their own, and
every value from a source is escaped by Jinja2's autoescape.

The PRD page (/prd; docs/design/prd-tool.md, prd.py, prdpage.py) writes, imports, compares and
approves product requirements documents. They live in this app's data directory; an approved
version is also written for the workspace, beside the governance decisions.

The Design page (/design; docs/design/design-tool.md, design.py, designpage.py, pictures.py) does
the same for designs, each a text with reference images, and compares the text with the
requirements of the PRD it is linked to. /design/image gives one stored image, never as a page.

/healthz is the whole stack: 200 only when every light of the stack is green and fresh (the
user's Ollama is outside it and is not counted: health.py, Task 3.5). It is open
(Caddy relays it without asking, and the gate lets it through before setup), so it is one
line: how many lights are healthy and the names of those that are not. The reasons are on
/system, behind the gate (Milestone 3 spec, open call 10).
/healthz/home is this container's own health: the home app answers and its collector
started a round within the last 30 s. Since Milestone 3 (slice S1) the app runs in its
own container, bphome, behind stack-gateway; that container's check (data/check) and
the gateway's relay probe ask /healthz/home, and Caddy, in the front container, does not
route it. /healthz/front is Caddy's own answer now, so the app has no such route.

Until setup is complete (an admin record, and every first-start step marked done) every
path but /setup, the two health routes and the files under /static answers 302 /setup:
GateMiddleware decides on the exact path, whatever Caddy matched. /setup shows first
start's progress, then the setup form (Milestone 3 spec 2.5), in two steps. Step 1 takes the
admin password, twice, and the address Ollama answers on; the address is checked from this
container (ollama.py) and an address that does not answer blocks setup. Step 2, in the same
answer, shows the new authenticator key once, as a QR code drawn here and as text, and what
the Ollama has, with the pull line for each required model it lacks; a 6-digit code then
finishes setup: ollama.json is written, then the admin record (its link is the commit), and
the browser gets a session. Between the steps the new hash and key live in this process's
memory only (setupform.PendingTable), so a killed setup leaves no admin, and of two browsers
that finish together exactly one makes the admin; the other is sent to /login.
/auth/check and /auth/ready give Caddy's forward_auth the same decision; Caddy answers 404
for /auth/* from outside. /auth/docs-portal (Task 3.4) is /auth/check's decision for the
documentation portal's route, and with a session its 204 carries that portal's token, which
Caddy hands to the portal only (docs/trust.md).

Once setup is complete every page needs a session (Milestone 3 spec 2.3 and 2.4): the
bp_session cookie, checked by the same middleware on the exact path, and without one the
answer is 302 /login. POST /login takes the password and a 6-digit code and answers one
sentence for every wrong mix of the two; five failures in 15 minutes from one address lock
that address out before any hash is run; a success always lands on / (there is no "next"
address to redirect to). A request that already carries a live session gets 303 / from GET
/login and from /setup, which is over, instead of the sign-in form. Each form is served with a new bp_csrf cookie and a token bound to
it; a post must carry the token, come from this origin and be a URL-encoded body of at most
8 KiB that arrived whole (csrf.py). A form page fetched as anything but a document is 204
with no cookie, and a post that carries bp_csrf twice is bound to the one value its token
validates (csrf.py, release-one blocker 0). The client address is the one Caddy reports in
X-Bp-Client-Ip, after removing any copy a client sent; a request that carries it twice or
not at all shares the bucket "invalid". The session key is read once at start (serve) and
the app does not start without it. Sessions live in this process's memory: a restart signs
everyone out.

The look (S3, calls 12, 13, 14, 21): one stylesheet and the theme script under
/static (fonts there too, in the image), and the strict content security policy
on every response, so nothing on the page loads from outside the stack.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import os
import secrets as random
import sys
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Callable, TextIO

import unicodedata

import jinja2
import markupsafe
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.staticfiles import StaticFiles

from . import agentxdr_alerts as xdr_alerts
from . import approvals as approvals_module
from . import codehardener_scans as ch_scans
from . import compliance as compliance_figures
from . import (audit, csrf, designpage, identity, ollama, prdpage, setupform, shares,
               totp)
from . import activity, agentrecord, economics
from . import gate as gates
from . import health
from . import sessions as session_cookies
from .approvals import Approvals, DecisionRefused
from .audit import Audit
from .auth import (Auth, HashFailed, PasswordError, StepNotRecorded, WrongCode,
                   accept_sign_in, refuse_sign_in, sign_in)
from .agentxdr import LIGHT as AGENTXDR_LIGHT
from .agentxdr import AgentXDRCache
from .agentxdr import panel_view as agentxdr_view
from .codehardener import LIGHT as CODEHARDENER_LIGHT
from .codehardener import CodeHardenerCache
from .codehardener import panel_view as codehardener_view
from .collector import STATES, Collector, ProbeError
from .design import Designs
from .gate import (AUTH_CHECK, AUTH_COMPLIANCE, AUTH_DOCS_PORTAL, AUTH_IDENTITY, AUTH_READY, DECIDE_PATH, LOGIN_PATH,
                   DESIGN_DECIDE_PATH, DESIGN_IMAGES_PATH, DESIGN_SAVE_PATH, LOGOUT_PATH,
                   PRD_APPROVE_PATH, PRD_SAVE_PATH, SCAN_PATH, SETUP_PATH, Access, Gate,
                   GateMiddleware)
from .lights import ABSENT, BY_NAME, LIGHTS, WORDS, absent_view, add_view, reason_fix
from .memory import HOST as MEMORY_LIGHT
from .memory import MemoryCache
from .memory import panel_view as memory_panel_view
from .outcomes import HOST as OUTCOMES_LIGHT
from .outcomes import KEY as OUTCOMES_KEY
from .outcomes import OutcomesCache, panel_view
from .prd import PrdRefused, Prds
from .project import BAND_ENTRY, ProjectCache, band_view
from .projectpage import page_view, picked
from .projectstatus import ProjectHistory, approval_log, status_page
from .ratelimit import RateLimit
from .sessions import Sessions
from .store import AlreadySetUp, Store, StoreError
from .tools import LEDS, MENU, NAV, WIDE, line_at, overview_rows, stack_row, tool_at

STALE_AFTER_S = 30
# The lights whose version is the program's own, not the release of the suite's image.
OWN_VERSIONS = frozenset({"postgres", AGENTXDR_LIGHT})
# The collector that refreshes the lights runs in this app, in bphome's container.
STALE_FIX = ("This light has not been refreshed. Run docker compose logs bphome, then docker "
             "compose restart bphome")
HOST = "127.0.0.1"
PORT = 8001
ALLOWED = ("GET", "HEAD")
# The methods of the form paths (gate.FORM_PATHS); every other path is ALLOWED.
FORM_METHODS = {SETUP_PATH: ("GET", "HEAD", "POST"), LOGIN_PATH: ("GET", "HEAD", "POST"),
                LOGOUT_PATH: ("POST",), DECIDE_PATH: ("POST",),
                PRD_SAVE_PATH: ("POST",), PRD_APPROVE_PATH: ("POST",),
                DESIGN_SAVE_PATH: ("POST",), DESIGN_IMAGES_PATH: ("POST",),
                DESIGN_DECIDE_PATH: ("POST",),
                SCAN_PATH: ("GET", "HEAD", "POST")}
# form-action 'self' since Task 3.2 (spec D14): the forms post to this origin, nowhere else.
CSP = "default-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'"
STATIC_DIR = Path(__file__).with_name("static")
# The C resolver's (glibc) own variables: every probe sends its credential to a compose
# name (postgres, qdrant, valkey, project-state, metrics-engine, memory-dashboard), so serve()
# removes them before any source is built (whole-branch review, findings 1-3).
RESOLVER = ("LOCALDOMAIN", "RES_OPTIONS", "HOSTALIASES", "RESOLV_HOST_CONF")
# Referrer-Policy is same-origin, not no-referrer: under no-referrer a browser sends
# "Origin: null" with a form post, even to the page's own origin (Fetch, "serializing a
# request origin"; measured on Chrome), and csrf.check_origin rightly refuses that, so no
# form of this app could be posted from a real browser. Under same-origin the browser names
# its origin to this origin and still sends no referrer, and no Origin but null, anywhere
# else.
REFERRER_POLICY = "same-origin"
COMMON_HEADERS = [(b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff"),
                  (b"referrer-policy", REFERRER_POLICY.encode()),
                  (b"content-security-policy", CSP.encode())]
# The Terminal page (Task 4.4, M4 slice S9; the owner's ruling W2): this app's own page,
# script and ghostty-web; only its WebSocket, /terminal/ws, goes to the workspace container
# (the Caddyfile). Its policy is CSP with one relaxation, script-src 'self' 'wasm-unsafe-eval',
# on this exact path and no other: ghostty-web compiles its WebAssembly engine
# (/static/ghostty/ghostty-vt.wasm, fetched from this origin: default-src 'self' admits it)
# with WebAssembly.compile, which a policy without 'wasm-unsafe-eval' refuses. Scripts are
# still this origin's files only: 'wasm-unsafe-eval' allows no eval of JavaScript. Styles stay
# 'self': xterm.js 6.0.0 needed style-src 'unsafe-inline' (measured 2026-11-18,
# docs/base-images.md, "The Terminal page's policy"), and ghostty-web 0.4.0 builds no <style>
# element and sets no style attribute (it styles through the CSS object model, which
# style-src does not govern; read from the file, not yet measured in a browser). The
# same-origin socket needs no connect-src: default-src 'self' admits it (measured).
TERMINAL_PATH = "/terminal"
TERMINAL_CSP = ("default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; frame-ancestors 'self'; "
                "base-uri 'none'; form-action 'self'")
# The policy per exact path, where it differs from CSP.
# An uploaded image opened by its own address: nothing in it runs or loads anything, whatever a
# browser takes it for.
DESIGN_IMAGE_PATH = "/design/image"
IMAGE_CSP = "default-src 'none'; frame-ancestors 'none'; sandbox"
PAGE_CSP = {TERMINAL_PATH: TERMINAL_CSP, DESIGN_IMAGE_PATH: IMAGE_CSP}

# The full views inside this frame (the owner's ruling W12, 2026-11-23): each component's
# own pages from its front-door route (the Caddyfile's step 7), on this origin. The exact
# paths stay this app's; the frame loads the prefix with its trailing slash (memory's
# dashboard answers 404 without it).
FRAMES = {"/memory": "/memory/", "/compliance": "/compliance/", "/docs": "/docs/"}
# The light that says whether each framed component is installed: a tool that is not
# installed (lights.ABSENT) gets its add line in place of the frame, never a frame of a
# route with nothing behind it.
FRAME_LIGHTS = {"/memory": MEMORY_LIGHT, "/compliance": "compliance", "/docs": "docs-portal"}
# The Economics view: recorded token use and its API-equivalent value (economics.py).
ECONOMICS_PATH = "/economics"
# The Code hardener view (the owner's ruling, 2026-11-30): Code Hardener's own summary, read by
# codehardener.py.
CODEHARDENER_PATH = "/codehardener"
# AgentXDR's own health (agentxdr.py, C5.3) and its alerts (agentxdr_alerts.py), which need a
# reader token the owner stores.
AGENTXDR_PATH = "/agentxdr"
AUTHORIZATION_PATH = "/authorization"
ACTIVITY_PATH = "/activity"

# The Memory page of an app made without memory's reader (tests; serve() always passes one).
MEMORY_UNREAD = "Not read by this page"
# A service panel shows its service's light from the same cache, in full, then a line
# of help when the service needs one: above the framed pages of Documentation (docs-portal's own check: its token
# gate and its listing of /work) and of Compliance (bpcd's own check: the ledger, the summary
# gate, timestamping off), and on Agent authorization (the owner's decision DEC-17, option (a),
# 2026-12-17: the broker's own check, its node id, its token gate, the ledger verified).
AUTHZ_GAP = ("The console is the broker's own, read-only: sign in there with the broker's "
             "read-only console token (auditor), printed by docker compose exec -T "
             "authz-broker /opt/bp/lib/secret authz-broker console-token. Every change stays "
             "on authz-broker-admin in the broker's container.")
SERVICE_PANELS = {"/docs": ("docs", "docs-portal", None),
                  "/compliance": ("compliance", "compliance", None),
                  AUTHORIZATION_PATH: ("authz", "authz-broker", AUTHZ_GAP)}
# The broker's console behind the front door (the Caddyfile's /authz/console/), signed into with
# the broker's own token, so this app holds no broker token and reads no feed. It is not this
# app's page and refuses to be framed (frame-ancestors 'none'), so it opens on its own.
AUTHZ_CONSOLE = "/authz/console/"
# Task 5.2: the governance approvals that wait, listed live (approvals_list.html).
APPROVALS_NONE = ("Nothing waits on you",
                  "A governance approval appears here as soon as the workspace asks for one, and "
                  "stays until it is answered or expires.")
# The band without a run (Task 1.8): what makes one appear. The line names the file the
# conductor writes, which a run started in the Terminal creates.
BAND_EMPTY = ("No project yet. A conductor run appears here as soon as a project folder in "
              "the workspace holds its conductor-state.json.")

# This container's own health, asked on loopback by data/check and through the relay by
# the gateway's probe; never sent here by Caddy.
HEALTH_ROUTE = "/healthz/home"
PROJECT_PATH = "/project"
PRD_PATH = "/prd"
DESIGN_PATH = "/design"
UPLOAD_TOO_LARGE = ("The images are too large to send together. Send at most 8 MiB at once, and "
                    "2 MiB for one image.")
PRD_OLD_FORM = ("You signed in again after this form was opened, so nothing was saved. Read your "
                "text through and save it again: your text is still here.")
PRD_NOT_SAVED = ("The home app cannot write its data directory. Nothing was changed. Run docker "
                 "compose logs bphome.")
# Task 5.2: the approvals view's list and the overview's count are kept live: server-sent
# events. A browser's EventSource asks with "Accept: text/event-stream" and gets the list,
# then each change, for at most STREAM_SECONDS (the gateway's relay drops a connection
# that sends nothing for 300 s one way; EventSource opens a new one after RETRY_MS); any
# other GET gets the list once and the answer ends.
APPROVALS_PATH = "/approvals"
EVENTS_PATH = "/approvals/events"
STREAM_SECONDS = 120.0
STREAM_POLL_S = 2.0
KEEPALIVE_S = 15.0
RETRY_MS = 3000
APPROVALS_TITLE = "Approvals"
DECISION_NOT_SAVED = ("The decision could not be recorded: the home app cannot write its data "
                      "directory. Nothing was decided. Run docker compose logs bphome.")
DECISION_NOT_SYNCED = ("The decision was saved and takes effect, but the home app could not "
                       "flush the decisions directory to disk, and it does not try again. "
                       "Until the system writes it out, a power loss can lose the decision. "
                       "Run docker compose logs bphome.")
# The audit reason of each refusal by approvals.decide (DecisionRefused.kind).
REFUSAL_EVENTS = {"malformed": audit.APPROVAL_REFUSED_MALFORMED,
                  "not-waiting": audit.APPROVAL_REFUSED_STALE,
                  "changed": audit.APPROVAL_REFUSED_CHANGED,
                  "not-saved": audit.APPROVAL_REFUSED_NOT_SAVED}
NOT_A_DECISION = "That is not an approval or a denial."
# The routes Caddy sends to this app (tests/unit/test_front_routes.py pins its matcher to
# these), and every route the app answers.
FRONT_ROUTES: tuple[str, ...] = ("/", "/system", "/healthz",
                                 *(path for path, _ in NAV if path not in ("/", "/system")),
                                 EVENTS_PATH)
ROUTES: tuple[str, ...] = (*FRONT_ROUTES, HEALTH_ROUTE)

# /setup (Milestone 3 spec 2.2 and 2.5). While first start runs: the progress view, with
# the two stores' lights. After it, with no admin: the setup form. With an admin record
# that cannot be read: one sentence (open call 8; the README has the reset command, and no
# other page names it). The sentences are the spec's, word for word.
SETUP_PROGRESS_TITLE = "Setting up BPS.ai"
SETUP_TITLE = "Set up BPS.ai"
# What each step of first start prepares, in plain words (probes.FIRSTSTART_STEPS).
SETUP_STEP_LABELS = {"postgres-health-role": "Database access",
                     "qdrant-health-collection": "Vector store access",
                     "memory-postgres": "Memory", "economics-postgres": "Economics",
                     "process-knowledge-collection": "Process knowledge"}
SETUP_CODE_TITLE = "Scan this code with your authenticator app"
SETUP_STORE_LIGHTS = ("postgres", "qdrant")
CORRUPT_ADMIN = "The admin record cannot be read. Run the reset command in the README."
SETUP_FIRST_START = "First start has not finished."
PASSWORD_HINT = "At least 12 characters."
# The example address is here, not in the template: a host and a port read like a model tag
# to the check that keeps those out of templates (tests/unit/test_no_private_mockup_strings.py).
OLLAMA_HINT = ("The address your Ollama answers on, for example "
               "http://host.docker.internal:11434")
PASSWORDS_DIFFER = "The two passwords differ."
SETUP_TIMED_OUT = "Setup timed out. Start again."
# A setup that ended between its steps: the heading, and what to do next.
SETUP_INTERRUPTED = "Setup was interrupted."
SETUP_INTERRUPTED_NEXT = ("The page with the authenticator code is shown once. Start again to "
                          "get a new one.")
# A setup that a GET of /setup met and kept: it has not ended, so the page does not say so.
SETUP_STILL_OPEN = "Setup is still open."
SETUP_STILL_OPEN_NEXT = ("Finish it on the page where you started it. Start again only if "
                         "that page is lost.")
SETUP_NOT_SAVED = ("Setup could not be saved: the home app cannot write its data directory. "
                   "Run docker compose logs bphome.")
HASH_FAILED = ("The password could not be hashed. Try again; if it happens again, run docker "
               "compose logs bphome.")
# The setup form's posts, by their hidden "step" field: the fields each must carry, exactly.
SETUP_STEPS = {"password": frozenset({"csrf", "step", "password", "password2", "ollama"}),
               "code": frozenset({"csrf", "step", "code", "judge"}),
               "restart": frozenset({"csrf", "step"})}

# Sign-in (Milestone 3 spec 2.3 and 2.4). The sentences are the spec's, word for word.
LOGIN_TITLE = "Sign in"
WRONG_SIGN_IN = "That password or code is not right."
LOCKED_OUT = "Too many failed sign-ins. Try again in {minutes} minutes."
FORM_EXPIRED = "This form expired. Reload the page and try again."
FORM_TOO_LARGE = "That form is too large."
FORM_CUT_SHORT = "The form did not arrive whole. Reload the page and try again."
FORM_LATE = ("The form did not arrive in time, so nothing was changed. The connection was too slow, "
             "or it stopped. Check it, go back and try again.")
UPLOAD_LATE = ("The images did not arrive in time, so none was added. The connection was too slow, or "
               "it stopped. Add fewer images at a time or smaller ones, or use a faster connection.")
SIGN_IN_UNAVAILABLE = ("Sign-in is not available: the home app cannot write its data "
                       "directory. Run docker compose logs bphome.")
# Where a successful sign-in lands: always here (open call 19), never an address a request
# names.
AFTER_SIGN_IN = "/"
# The header Caddy sets to the peer address, after removing every X-Bp-* header a client
# sent (the Caddyfile); only front reaches this app, through its gateway.
CLIENT_IP_HEADER = "x-bp-client-ip"
# The session key's file under /secrets/bphome (images/init's etc/secrets).
KEY_FILE = "session-key"
# Task 3.4 (docs/trust.md, option 1 through the front door): docs-portal's token, init's copy
# in this app's own directory (shared-secrets), and the header its /auth/docs-portal answer
# carries it in. Caddy copies that header onto the request it relays to docs-portal and
# removes it from every response, so no browser is ever sent it.
DOCS_PORTAL_TOKEN_FILE = "docs-portal-token"
DOCS_TOKEN_HEADER = "x-docs-token"
# Unreadable or unfit for a header: the answer names neither the file's content nor its path.
DOCS_TOKEN_UNAVAILABLE = "the documentation portal's token cannot be read\n"
# compliance's identity key (W12): init makes it in compliance's directory, shared-secrets
# copies it here; /auth/compliance signs X-Bp-Identity with it (identity.py).
COMPLIANCE_IDENTITY_KEY_FILE = "compliance-identity-key"
IDENTITY_KEY_UNAVAILABLE = "compliance's identity key cannot be read\n"

_TEMPLATES = jinja2.Environment(
    loader=jinja2.FileSystemLoader(Path(__file__).with_name("templates")),
    autoescape=True, undefined=jinja2.StrictUndefined, trim_blocks=True, lstrip_blocks=True)
# The menu, and a page's tool with its tabs: the same on every page (tools.py).
_TEMPLATES.globals.update(menu=MENU, tool_at=tool_at, line_at=line_at, wide=WIDE,
                          stack_row=stack_row)


def when(t: float | None) -> str:
    if t is None:
        return "never"
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(t))


def version_words(name: str, version: str | None) -> str:
    """The version a light's last answer named. A service of the suite names the release its
    image was built as (its gateway reads /opt/bp/etc/version); others name their own."""
    if version is None:
        return "Version not measured"
    return f"{'Version' if name in OWN_VERSIONS else 'Release'} {version}"


def view(collector: Collector, now: float) -> list[dict]:
    """Each light as the page shows it, computed now from the cache. A tool's light that is
    not installed carries ``add``, the line that adds the tool (lights.add_view), and no
    fix: nothing is wrong. A light of the dashboard's own (no tool) is always installed, so
    a source that says otherwise reads red."""
    out = []
    for spec in LIGHTS:
        entry = collector.entries.get(spec.name)
        light = {"name": spec.name, "label": spec.label, "checked": None, "last_good": None,
                 "fix": None, "add": None, "version": None}
        if entry is None:
            light.update(state="checking", reason=f"{spec.name}: no result yet")
        elif now - entry.checked_at > STALE_AFTER_S:
            light.update(state="stale",
                         reason=f"{spec.name}: no result for {int(now - entry.checked_at)} s",
                         checked=when(entry.checked_at), last_good=when(entry.last_good_at),
                         fix=STALE_FIX)
        elif entry.state == ABSENT and spec.tool is not None:
            light.update(state=ABSENT, reason=entry.reason, checked=when(entry.checked_at),
                         add=add_view(spec.tool))
        elif entry.state == ABSENT:
            light.update(state="red", checked=when(entry.checked_at),
                         reason=f"{spec.name}: reported not installed, but it is part of the "
                                f"dashboard itself", last_good=when(entry.last_good_at),
                         fix=spec.fix)
        else:
            light.update(state=entry.state, reason=entry.reason, checked=when(entry.checked_at))
            if entry.state != "green":
                light.update(last_good=when(entry.last_good_at),
                             fix=entry.fix or reason_fix(spec.name, entry.reason) or spec.fix)
        light["word"] = WORDS[light["state"]]
        if light["state"] in STATES:
            light["version"] = version_words(spec.name, entry.version)
        out.append(light)
    # Task 3.5: what /healthz counts, and amber for a light whose service needs an amber one.
    return health.finish(out)


def absent_panel(collector: Collector, light: str, now: float, **empty) -> dict | None:
    """What a panel that reads ``light``'s container shows when that tool is not installed
    (lights.absent_view, with ``empty``: the panel's other fields, empty), from the light's
    fresh result; None while it is installed."""
    entry = collector.entries.get(light)
    tool = BY_NAME[light].tool
    if entry is None or tool is None or entry.state != ABSENT \
            or now - entry.checked_at > STALE_AFTER_S:
        return None
    return {**empty, **absent_view(tool)}


class FormRefused(Exception):
    """A form post that is not acted on. ``kind`` is "csrf" (the origin or the token) or
    "malformed" (the body or its fields); ``status`` and ``line`` are the answer. ``form`` is
    what was sent when only its token is not good: this origin sent it, so the PRD editor may
    show it again."""

    def __init__(self, kind: str, status: int = 403, line: str = FORM_EXPIRED,
                 form: dict[str, str] | None = None):
        super().__init__(kind)
        self.kind, self.status, self.line, self.form = kind, status, line, form or {}


def header_value(value: object) -> bool:
    """Whether ``value`` is a non-empty run of visible ASCII (no space, no control
    character): a token that can travel as one header value and nothing more."""
    return (isinstance(value, str) and bool(value)
            and all("!" <= ch <= "~" for ch in value))


def client_ip(request: Request) -> str | None:
    """The address Caddy reported, as sent; None unless the header is there exactly once.
    audit.client_ip re-prints it (or says "invalid") before it is logged or counted."""
    values = request.headers.getlist(CLIENT_IP_HEADER)
    return values[0] if len(values) == 1 else None


class ReadOnly:
    """GET and HEAD only, on every path, before routing (plan Revision 6, call 11), and a
    form post on exactly the paths of FORM_METHODS, by the exact path;
    the common headers on every response; no body on HEAD."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        method = scope["method"]
        allowed = FORM_METHODS.get(scope["path"], ALLOWED)
        if method not in allowed:
            body = b"method not allowed\n"
            await send({"type": "http.response.start", "status": 405, "headers": [
                (b"content-type", b"text/plain; charset=utf-8"),
                (b"allow", ", ".join(allowed).encode()),
                (b"content-length", str(len(body)).encode()), *COMMON_HEADERS]})
            await send({"type": "http.response.body", "body": body})
            return
        names = {name for name, _ in COMMON_HEADERS}
        common = COMMON_HEADERS
        if scope["path"] in PAGE_CSP:
            common = [(k, v) for k, v in COMMON_HEADERS if k != b"content-security-policy"]
            common.append((b"content-security-policy", PAGE_CSP[scope["path"]].encode()))

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", [])
                           if k.lower() not in names]
                message = {**message, "headers": headers + common}
            elif message["type"] == "http.response.body" and method == "HEAD":
                message = {**message, "body": b""}
            await send(message)

        await self.app(scope, receive, send_with_headers)


def create_app(collector: Collector, clock: Callable[[], float] = time.time,
               start_collector: bool = True, project: ProjectCache | None = None,
               outcomes: OutcomesCache | None = None,
               costs: economics.CostCache | None = None,
               memory: MemoryCache | None = None,
               codehardener: CodeHardenerCache | None = None,
               scans: ch_scans.Client | None = None,
               agentxdr: AgentXDRCache | None = None,
               history: ProjectHistory | None = None,
               gate: Gate | None = None, session_key: bytes | None = None,
               placeholders: Iterable[str] = (), hasher=None,
               audit_stream: TextIO | None = None,
               ollama_check: Callable[[str], ollama.OllamaAnswer] = ollama.check,
               approvals: Approvals | None = None,
               docs_portal_token: Callable[[], str] | None = None,
               compliance_identity_key: Callable[[], str] | None = None,
               share_files: bool = False,
               figures: compliance_figures.ComplianceCache | None = None,
               alerts: xdr_alerts.AlertsCache | None = None) -> FastAPI:
    """The app. ``memory``: the Memory panel's cache (Task 2.2, M11), filled by its source;
    None keeps the panel "Not read by this page". ``session_key`` signs sessions and
    form tokens: serve() passes the stack's
    own; without one a random key is made for this process, which is as good while it runs
    (sessions do not outlive the process anyway). ``placeholders`` are the lines of the
    placeholder list (serve() reads the image's; a password equal to one is refused at
    setup) and ``hasher`` argon2 at another cost: tests pass a cheap one, and the default is
    the production hasher (auth.py). ``ollama_check`` is the setup form's address check;
    tests pass one that needs no network. ``approvals`` holds the two approvals
    directories (approvals.py); the default is the stack's. ``docs_portal_token`` reads
    docs-portal's token (serve() reads bphome's copy at every call, so a rotated value is
    picked up); None, the default, and /auth/docs-portal never opens (503, Task 3.4).
    ``codehardener`` is the Code hardener view's cache, filled by its source with its light
    (codehardener.py); None makes an empty one, so the view says "Checking". ``scans``
    asks Code Hardener for that view's projects, scans and findings and starts a scan
    (codehardener_scans.py); None, and the view shows the summary alone. ``agentxdr`` is
    the AgentXDR panel's cache, filled by its source with its light (agentxdr.py); None makes
    an empty one, so the panel says "Checking". ``history`` is what the band's source recorded
    of each project (projectstatus.py); None, and the Project view has no recorded days.
    ``figures`` is the Compliance figures' cache (compliance.py) and ``alerts`` that of AgentXDR's
    alerts (agentxdr_alerts.py), each filled by its source; None makes an empty one."""
    figures = figures if figures is not None else compliance_figures.ComplianceCache()
    alerts = alerts if alerts is not None else xdr_alerts.AlertsCache()
    project = project if project is not None else ProjectCache()
    codehardener = codehardener if codehardener is not None else CodeHardenerCache()
    agentxdr = agentxdr if agentxdr is not None else AgentXDRCache()
    approvals = approvals if approvals is not None else Approvals()
    approvals.sweep()
    outcomes = outcomes if outcomes is not None else OutcomesCache()
    costs = costs if costs is not None else economics.CostCache()
    # The real data directory and markers unless a test names others: never "no gate".
    gate = gate if gate is not None else Gate()
    store = gate.store
    prds = Prds(store, approvals.decisions_dir, clock)
    designs = Designs(store, approvals.decisions_dir, clock)

    def sync_prds() -> None:
        """The workspace's copies of the approved PRDs and designs follow the data directory
        (prd.py, design.py)."""
        for kept in (prds, designs):
            try:
                kept.sync()
            except StoreError as exc:
                print(f"bphome: {exc.reason}", file=sys.stderr)

    def publish_shares() -> None:
        """W12c and W12 (shares.py): the step-up TOTP copy and the Ollama address follow the
        data directory. serve() turns it on; a problem is one line in the log, and setup or
        sign-in never fails on it (the step-up and the relay then say what is missing)."""
        if share_files:
            for line in shares.sync(store):
                print(f"bphome: {line}", file=sys.stderr)
    # Once, before anything here writes: a temp file a killed write left is removed.
    try:
        store.sweep()
    except StoreError as exc:
        # No data directory (yet): every read then says "no admin" or "cannot be read" and
        # every write fails, so nothing opens; the line says why in the container's log.
        print(f"bphome: {exc.reason}", file=sys.stderr)
    key = session_key if session_key is not None else random.token_bytes(32)
    sessions = Sessions(key)
    access = Access(gate, sessions, clock)
    log = Audit(store, audit_stream)
    limiter = RateLimit(store, log)
    auth = Auth(store, placeholders, hasher)
    # One sign-in at a time is checked (auth.py hashes one at a time anyway): the others
    # wait here, not in threads of their own.
    one_sign_in = asyncio.Semaphore(1)
    # Setups between their two steps (memory only), and the lock under which one of them
    # becomes the admin: two that finish together are decided one after the other.
    pending = setupform.PendingTable()
    one_finish = asyncio.Lock()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        # A recreated volume or a changed record is repaired at the next start (shares.py).
        await asyncio.to_thread(publish_shares)
        await asyncio.to_thread(sync_prds)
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
    app.state.sessions = sessions
    app.state.auth = auth
    app.state.pending = pending
    app.state.approvals = approvals
    # Added first, so it runs inside ReadOnly: a write method is 405 before the gate, and
    # the gate's own redirect carries the common headers.
    app.add_middleware(GateMiddleware, access=access, static_dir=STATIC_DIR)
    app.add_middleware(ReadOnly)
    # The stylesheet, the theme script and (in the image) the fonts; no directory listing,
    # no link followed out of the folder.
    app.mount("/static", StaticFiles(directory=STATIC_DIR, follow_symlink=False), name="static")

    def page(template: str, current: str, title: str, nav=NAV, status: int = 200,
             request: Request | None = None, **extra) -> HTMLResponse:
        # The sign-out control: only on a page served to a session, with a token bound to
        # that session's id.
        session = access.session(request.scope) if request is not None else None
        extra.setdefault("sign_out", csrf.token(key, session[0]) if session else None)
        lights = view(collector, clock())
        # The bar's dot and its count are the stack's, as /healthz's: the lights outside it
        # (the user's Ollama, Code Hardener: ``counted`` False, health.py) are shown but not
        # counted, so an install without the optional Code Hardener is not amber for good.
        # The Ollama is still felt here: memory, a stack light, follows it (lights.NEEDS).
        stack = [light for light in lights if light["counted"]]
        healthy = sum(1 for light in stack if light["state"] == "green")
        states = {light["state"] for light in stack}
        # The bar's dot: green only when every stack light is; red when any is down or stale.
        overall = ("green" if healthy == len(stack) else
                   "red" if states & {"red", "stale"} else "amber")
        html = _TEMPLATES.get_template(template).render(
            nav=nav, current=current, title=title, lights=lights, healthy=healthy,
            total=len(stack), overall=overall, **extra)
        return HTMLResponse(html, status_code=status)

    def route(path: str):
        def register(fn):
            app.add_api_route(path, fn, methods=list(ALLOWED), include_in_schema=False)
            return fn
        return register

    def form_page(template: str, path: str, title: str, request: Request, status: int = 200,
                  **extra) -> Response:
        """A page with a form, served with a new bp_csrf cookie and the token bound to it:
        never a cookie the request brought, which another local port could have planted
        (csrf.py). Only to a document (csrf.is_document): a request that says it fetches an
        image, a script, a frame or anything else is answered 204 with no cookie, so the
        browser keeps the cookie of the form on its screen (release-one blocker 0)."""
        if not csrf.is_document(request.headers.items()):
            return Response(status_code=204, headers={"cache-control": "no-store"})
        value = csrf.new_cookie()
        response = page(template, path, title, nav=(), status=status,
                        csrf=csrf.token(key, value), **extra)
        # A document GET that brought bp_csrf more than once: the stale ones under the
        # form routes' own paths are expired first, then the new Path=/ cookie replaces the
        # one under / (csrf.py).
        if request.method in ("GET", "HEAD") and len(csrf.cookie_values(request.scope)) > 1:
            for stale_path in csrf.STALE_PATHS:
                response.raw_headers.append(
                    (b"set-cookie", csrf.expire_cookie(stale_path).encode()))
        response.raw_headers.append((b"set-cookie", csrf.set_cookie(value).encode()))
        return response

    def setup_form(request: Request, message: str | None = None, address: str = "",
                   status: int = 200, interrupted: bool = False) -> Response:
        """Step 1 of setup (or, after an interruption, the one button that starts again).
        ``address`` is the Ollama address as ollama.parse_url rewrote it, or nothing: text
        that did not parse is never shown again (it may hold a credential), and neither is
        a password."""
        return form_page("setup_form.html", SETUP_PATH, SETUP_TITLE, request, status=status,
                         message=message, address=address, interrupted=interrupted,
                         interrupted_line=SETUP_INTERRUPTED,
                         interrupted_next=SETUP_INTERRUPTED_NEXT, password_hint=PASSWORD_HINT,
                         ollama_hint=OLLAMA_HINT)

    def code_page(bound: str, entry: setupform.Pending, show: bool = False,
                  message: str | None = None, status: int = 200,
                  preselect: str | None = None) -> HTMLResponse:
        """Step 2 of setup, bound to the cookie the setup is kept under (no new cookie).
        With ``show``, the one answer that carries the new key: as a QR code and as text,
        with what the Ollama check found. Without it, only the code field again. Both carry
        the judge select, built from ``entry``'s own Ollama check alone, with ``preselect``
        selected only when it is one of that check's names (Marc's ruling, 2026-11-20)."""
        extra: dict = {"qr": None, "key_groups": None, "ollama": None}
        if show:
            extra = {"qr": markupsafe.Markup(setupform.qr_svg(entry.enrollment.uri)),
                     "key_groups": setupform.grouped(entry.enrollment.totp_secret),
                     "ollama": setupform.report(entry.ollama)}
        return page("setup_totp.html", SETUP_PATH, SETUP_CODE_TITLE, nav=(), status=status,
                    csrf=csrf.token(key, bound), message=message, pull_line=setupform.PULL_LINE,
                    judge=setupform.judge_view(entry.ollama.models, preselect), **extra)

    def notice(status: int, title: str, line: str, link: str, link_label: str) -> HTMLResponse:
        return page("notice.html", link, title, nav=(), status=status, line=line, link=link,
                    link_label=link_label)

    async def read_form(request: Request, bound: str | None,
                        fields: frozenset[str] | dict[str, frozenset[str]],
                        limit: int = csrf.MAX_BODY) -> dict[str, str]:
        """The fields of a form post, when it comes from this origin, arrived whole, is
        exactly ``fields`` (or, for a table of them, the set its "step" field names) and
        carries the token of ``bound`` (the session id, for the sign-out control and a
        decision). FormRefused otherwise; nothing is acted on."""
        form, _bound = await bound_form(
            request, fields,
            lambda submitted: bound if csrf.check_token(key, bound, submitted) else None, limit)
        return form

    async def read_cookie_form(request: Request,
                               fields: frozenset[str] | dict[str, frozenset[str]],
                               ) -> tuple[dict[str, str], str]:
        """read_form for a form bound to the bp_csrf cookie: (the fields, the cookie value
        they are bound to). A request may carry the cookie more than once (a stale one the
        browser keeps beside the new one); the value is the one distinct value whose token
        the form carries (csrf.match_cookie), and FormRefused when none is or more than one
        is."""
        values = csrf.cookie_values(request.scope)
        return await bound_form(request, fields,
                                lambda submitted: csrf.match_cookie(key, values, submitted))

    async def bound_form(request: Request, fields: frozenset[str] | dict[str, frozenset[str]],
                         bind: Callable[[object], str | None],
                         limit: int = csrf.MAX_BODY) -> tuple[dict[str, str], str]:
        """The checks of read_form, in its order: (the fields, the value their token is bound
        to). ``bind`` gives, for the form's csrf field, that value, or None for a token that
        is not good."""
        if not csrf.check_origin(request.headers.items()):
            raise FormRefused("csrf")
        try:
            body = await csrf.read_body(request.scope["headers"], request.receive, limit)
        except csrf.BodyRefused as refused:
            raise FormRefused("malformed", refused.status, {
                413: FORM_TOO_LARGE, 408: FORM_LATE}.get(refused.status, FORM_CUT_SHORT)) from None
        types = request.headers.getlist("content-type")
        try:
            form = csrf.parse_form(types[0] if len(types) == 1 else None, body, limit,
                                   max(csrf.MAX_FIELDS, len(fields)))
        except csrf.FormError:
            raise FormRefused("malformed") from None
        bound = bind(form.get("csrf"))
        if bound is None:
            raise FormRefused("csrf", form=form)
        if isinstance(fields, dict):
            fields = fields.get(form.get("step", ""), frozenset())
        if not fields or set(form) != fields:
            raise FormRefused("malformed")
        return form, bound

    def note(event: str, ip: str | None, now: float) -> None:
        """An audit line for a refusal. The line reaches the container's log first; when
        the file cannot be appended to, the refusal still stands."""
        with contextlib.suppress(StoreError):
            log.write(event, ip, now)

    def band_now() -> dict:
        return band_view(collector.entries.get(BAND_ENTRY), project, clock(), when,
                         BY_NAME["project-state"].fix)

    def cost_now() -> dict:
        return (absent_panel(collector, OUTCOMES_LIGHT, clock())
                or economics.cost_view(collector.entries.get(economics.KEY), costs, clock(), when,
                                       service=collector.entries.get(economics.SERVICE),
                                       reporter=collector.entries.get(economics.REPORTER),
                                       router=collector.entries.get(economics.ROUTER),
                                       engine=collector.entries.get(OUTCOMES_LIGHT)))

    def memory_now() -> dict | None:
        return (absent_panel(collector, MEMORY_LIGHT, clock(), notes=())
                or (memory_panel_view(memory, clock(), when) if memory is not None else None))

    def codehardener_now() -> dict:
        return codehardener_view(collector.entries.get(CODEHARDENER_LIGHT), codehardener, clock(),
                                 when)

    def agentxdr_now() -> dict:
        return agentxdr_view(collector.entries.get(AGENTXDR_LIGHT), agentxdr, clock(), when)

    def compliance_now() -> dict:
        return (absent_panel(collector, FRAME_LIGHTS["/compliance"], clock())
                or compliance_figures.figures_view(figures, clock(), when))

    def alerts_now() -> dict | None:
        """AgentXDR's alerts; None while it is not installed, which its own panel says."""
        return (None if agentxdr_now()["state"] == "absent"
                else xdr_alerts.alerts_view(alerts, clock(), when))

    def record_now() -> tuple[dict, dict]:
        """What context-guard and the gates recorded, as (context, gates) (agentrecord.py)."""
        now, hidden = clock(), collector.store.values()
        record = agentrecord.read(approvals.requests_dir, now)
        return (agentrecord.context_view(record, now, when, hidden),
                agentrecord.gates_view(record, now, when, hidden))

    async def feed_now(waiting) -> dict:
        """The activity feed, from files and caches only (activity.py)."""
        mem = memory_now() or {"state": "down", "word": MEMORY_UNREAD, "line": "It has no reader.",
                               "fix": "none"}

        def read() -> dict:
            now = clock()
            return activity.feed(now, approval_log(store), waiting,
                                 history.view(None, now) if history else None, mem,
                                 memory.feed if memory is not None else [], codehardener_now(),
                                 view(collector, now), *record_now())
        return await asyncio.to_thread(read)

    @route("/")
    async def overview(request: Request) -> HTMLResponse:
        # A tool that is not installed: its row says so and its page how to add it, never red.
        waiting = await asyncio.to_thread(approvals.pending)
        context, _ = await asyncio.to_thread(record_now)
        mem, shown = memory_now(), view(collector, clock())
        rows = overview_rows(
            band=band_now(), mem=mem, unread=MEMORY_UNREAD, ax=agentxdr_now(),
            memories=memory.view["stats"]["total"] if mem and mem["state"] == "live" else None,
            lights={light["name"]: light for light in shown}, ch=codehardener_now(),
            cost=cost_now(), waiting=len(waiting), compliance=compliance_now(),
            alerts=alerts_now(), context=context)
        return page("overview.html", "/", "Overview", request=request, heading="Tools",
                    rows=rows, leds=LEDS)

    async def approvals_page(request: Request, message: str | None = None,
                             status: int = 200) -> HTMLResponse:
        """The requests that wait, each with Approve and Deny (a form bound to the session,
        as sign-out is)."""
        session = access.session(request.scope)
        waiting = await asyncio.to_thread(approvals.pending)
        decided, whole = await asyncio.to_thread(approvals.decided)
        # One that lapsed or was answered between the two reads stands in the first list only.
        shown = {r.id for r in waiting}
        decided = [d for d in decided if d.id not in shown]
        return page("approvals.html", APPROVALS_PATH, APPROVALS_TITLE, status=status,
                    request=request, nothing=APPROVALS_NONE, waiting=waiting, message=message,
                    decided=decided, decided_whole=whole,
                    decide_token=csrf.token(key, session[0]) if session else None)

    @route(APPROVALS_PATH)
    async def approvals_view(request: Request) -> HTMLResponse:
        return await approvals_page(request)

    @route(EVENTS_PATH)
    async def approval_events(request: Request) -> Response:
        if access.session(request.scope) is None:  # the gate has answered this already
            return Response(status_code=302, headers={"location": LOGIN_PATH})
        first = await asyncio.to_thread(approvals.pending)
        live = request.method == "GET" and any(
            "text/event-stream" in value for value in request.headers.getlist("accept"))
        if not live:
            return Response(approvals_module.as_event(first), media_type="text/event-stream")

        async def stream():
            yield f"retry: {RETRY_MS}\n\n" + approvals_module.as_event(first)
            last, started = first, time.monotonic()
            quiet = started
            while time.monotonic() - started < STREAM_SECONDS:
                await asyncio.sleep(STREAM_POLL_S)
                # Signed out (or the admin record replaced) since: the stream ends, and the
                # reconnect meets the gate.
                if access.session(request.scope) is None:
                    return
                now_waiting = await asyncio.to_thread(approvals.pending)
                if now_waiting != last:
                    last, quiet = now_waiting, time.monotonic()
                    yield approvals_module.as_event(now_waiting)
                elif time.monotonic() - quiet >= KEEPALIVE_S:
                    quiet = time.monotonic()
                    yield ": waiting\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.post(DECIDE_PATH, include_in_schema=False)
    async def decide(request: Request) -> Response:
        """One approval or denial, by the signed-in admin. The audit line is written before
        the decision is published (approvals.decide's ``record``): a decision that cannot be
        logged is not made."""
        session = access.session(request.scope)
        if session is None:  # the gate has answered this already; never trust one check
            return Response(status_code=302, headers={"location": LOGIN_PATH})
        ip, now = client_ip(request), clock()
        try:
            form = await read_form(request, session[0],
                                   frozenset({"csrf", "id", "sha", "decision"}))
        except FormRefused as refused:
            note(audit.APPROVAL_REFUSED_CSRF if refused.kind == "csrf"
                 else audit.APPROVAL_REFUSED_MALFORMED, ip, now)
            return notice(refused.status, APPROVALS_TITLE, refused.line, APPROVALS_PATH,
                          "Open the approvals")
        if form["decision"] not in ("approve", "deny"):
            note(audit.APPROVAL_REFUSED_MALFORMED, ip, now)
            return notice(400, APPROVALS_TITLE, NOT_A_DECISION, APPROVALS_PATH,
                          "Open the approvals")
        approve = form["decision"] == "approve"
        event = audit.APPROVAL_APPROVE if approve else audit.APPROVAL_DENY

        def record() -> None:
            log.write(event, ip, now, rid=form["id"], by=session[1])

        try:
            synced = await asyncio.to_thread(approvals.decide, form["id"], approve,
                                             session[1], form["sha"], record)
        except DecisionRefused as refused:
            if refused.recorded:
                # The decision's own line is in the log: say that it was not saved.
                with contextlib.suppress(StoreError, ValueError):
                    log.write(audit.APPROVAL_NOT_SAVED, ip, now, rid=form["id"], by=session[1])
            else:
                note(REFUSAL_EVENTS.get(refused.kind, audit.APPROVAL_REFUSED_STALE), ip, now)
            status = 503 if refused.kind == "not-saved" else 400 if refused.kind == "malformed" \
                else 409
            return await approvals_page(request, message=refused.line, status=status)
        except StoreError:
            return await approvals_page(request, message=DECISION_NOT_SAVED, status=503)
        if not synced:
            # Made, but not yet safe on disk: the log and the page say so.
            with contextlib.suppress(StoreError, ValueError):
                log.write(audit.APPROVAL_NOT_SYNCED, ip, now, rid=form["id"], by=session[1])
            return await approvals_page(request, message=DECISION_NOT_SYNCED)
        return Response(status_code=303, headers={"location": APPROVALS_PATH})

    @route("/system")
    async def system(request: Request) -> HTMLResponse:
        panel = (absent_panel(collector, OUTCOMES_LIGHT, clock(), note=None, checked=None)
                 or panel_view(collector.entries.get(OUTCOMES_KEY),
                               collector.entries.get(OUTCOMES_LIGHT), outcomes, clock(), when))
        return page("system.html", "/system", dict(NAV)["/system"], request=request,
                    outcomes=panel)

    @route(ACTIVITY_PATH)
    async def activity_page(request: Request) -> HTMLResponse:
        waiting = await asyncio.to_thread(approvals.pending)
        return page("activity.html", ACTIVITY_PATH, dict(NAV)[ACTIVITY_PATH], request=request,
                    feed=await feed_now(waiting))

    @route(AGENTXDR_PATH)
    async def agentxdr_page(request: Request) -> HTMLResponse:
        ax, listed = agentxdr_now(), alerts_now()
        if "alert" in request.query_params and listed is not None:
            one, status = xdr_alerts.alert_view(alerts, request.query_params["alert"], clock(),
                                                when)
            return page("agentxdr_alert.html", AGENTXDR_PATH, dict(NAV)[AGENTXDR_PATH],
                        request=request, status=status, a=one)
        return page("agentxdr.html", AGENTXDR_PATH, dict(NAV)[AGENTXDR_PATH], request=request,
                    ax=ax, al=listed, connect=xdr_alerts.CONNECT)

    @route(AUTHORIZATION_PATH)
    async def authorization_page(request: Request) -> HTMLResponse:
        return page("authorization.html", AUTHORIZATION_PATH, dict(NAV)[AUTHORIZATION_PATH],
                    request=request, service=SERVICE_PANELS[AUTHORIZATION_PATH],
                    console=AUTHZ_CONSOLE)

    @route(ECONOMICS_PATH)
    async def economics_page(request: Request) -> HTMLResponse:
        return page("economics.html", ECONOMICS_PATH, dict(NAV)[ECONOMICS_PATH], request=request,
                    cost=cost_now(), run=economics.run_view(band_now()), basis=economics.BASIS,
                    counted=economics.COUNTED,
                    command=economics.COUNT_COMMAND)

    @route(agentrecord.CONTEXT_PATH)
    async def context_page(request: Request) -> HTMLResponse:
        context, _ = await asyncio.to_thread(record_now)
        return page("context.html", agentrecord.CONTEXT_PATH, "Context Guard", request=request,
                    cg=context, basis=agentrecord.CONTEXT_BASIS,
                    open_rows=agentrecord.OPEN_ROWS)

    @route(agentrecord.GATES_PATH)
    async def gates_page(request: Request) -> HTMLResponse:
        _, verdicts = await asyncio.to_thread(record_now)
        return page("gates.html", agentrecord.GATES_PATH, "Gate records", request=request,
                    gates=verdicts, basis=agentrecord.GATES_BASIS,
                    open_rows=agentrecord.OPEN_ROWS)

    def frame_view(path: str, label: str):
        async def framed(request: Request) -> HTMLResponse:
            absent = absent_panel(collector, FRAME_LIGHTS[path], clock())
            return page("frame.html", path, label, request=request, src=FRAMES[path],
                        absent=absent, service=SERVICE_PANELS.get(path),
                        fig=compliance_now() if path == "/compliance" and not absent else None,
                        mem=(memory_now() or {"state": "none", "dot": "none",
                                              "word": MEMORY_UNREAD, "notes": ()})
                        if path == "/memory" else None)
        framed.__name__ = f"frame_{label.lower().replace(' ', '_')}"
        return framed

    for path, label in NAV:
        if path in FRAMES:
            route(path)(frame_view(path, label))

    @route(CODEHARDENER_PATH)
    async def codehardener_page(request: Request) -> HTMLResponse:
        query = request.query_params
        if scans is None or not ("scan" in query or "finding" in query):
            return await scans_page(request)
        template, values, status = await ch_scans.chosen_view(
            scans, query, when(codehardener.fetched_at), clock())
        return page(template, CODEHARDENER_PATH, dict(NAV)[CODEHARDENER_PATH], request=request,
                    status=status, scan_token=scan_token(request), **values)

    def scan_token(request: Request) -> str | None:
        session = access.session(request.scope)
        return csrf.token(key, session[0]) if session else None

    async def scans_page(request: Request, message: str | None = None, status: int = 200,
                         project_id: str = "", kind: str = "") -> HTMLResponse:
        """The view with its summary, the "Start scan" form and the scans. ``project_id`` and
        ``kind`` are what a refused start had chosen."""
        ch = codehardener_view(collector.entries.get(CODEHARDENER_LIGHT), codehardener, clock(),
                               when)
        work = None
        if scans is not None and ch["state"] == "live":
            work = await ch_scans.index_view(scans, request.query_params, project_id, kind)
        return page("codehardener.html", CODEHARDENER_PATH, dict(NAV)[CODEHARDENER_PATH],
                    request=request, status=status, ch=ch, work=work, message=message,
                    scan_token=scan_token(request))

    @route(SCAN_PATH)
    async def scan_form_address() -> Response:
        """A refused start is answered at the form's address: opened again, it is the page."""
        return Response(status_code=303, headers={"location": CODEHARDENER_PATH})

    @app.post(SCAN_PATH, include_in_schema=False)
    async def start_scan(request: Request) -> Response:
        """Start one scan, for the signed-in admin. The audit line is written before Code
        Hardener is asked: a start that cannot be logged is not made."""
        session = access.session(request.scope)
        if session is None:  # the gate has answered this already; never trust one check
            return Response(status_code=302, headers={"location": LOGIN_PATH})
        ip, now, title = client_ip(request), clock(), dict(NAV)[CODEHARDENER_PATH]
        try:
            form = await read_form(request, session[0], frozenset({"csrf", "project", "kind"}))
        except FormRefused as refused:
            note(audit.SCAN_REFUSED_CSRF if refused.kind == "csrf"
                 else audit.SCAN_REFUSED_MALFORMED, ip, now)
            return notice(refused.status, title, refused.line, CODEHARDENER_PATH,
                          "Open Code hardener")
        chosen, kind = form["project"], form["kind"]
        if scans is None or not ch_scans.UUID.fullmatch(chosen) or kind not in ch_scans.KIND_KEYS:
            note(audit.SCAN_REFUSED_MALFORMED, ip, now)
            return notice(400, title, ch_scans.UNKNOWN_CHOICE, CODEHARDENER_PATH,
                          "Open Code hardener")
        wait = scans.starts.wait(now)
        if wait:
            note(audit.SCAN_REFUSED_RATE_LIMITED, ip, now)
            return await scans_page(
                request, f"The scan was not started: this page starts at most {ch_scans.STARTS} "
                f"scans in {ch_scans.STARTS_WINDOW_S // 60} minutes. Try again in "
                f"{ch_scans.span(wait)}.", 429, chosen, kind)
        named = {"rid": chosen.replace("-", ""), "by": session[1]}
        try:
            log.write(audit.SCAN_START, ip, now, **named)
        except StoreError:
            return await scans_page(request, ch_scans.NOT_LOGGED, 503, chosen, kind)
        try:
            made = await scans.start(chosen, kind)
        except ch_scans.NotStarted as refused:
            # The start's own line is in the log: say what became of it.
            with contextlib.suppress(StoreError, ValueError):
                log.write(audit.SCAN_NOT_CONFIRMED if refused.unconfirmed
                          else audit.SCAN_NOT_STARTED, ip, now, **named)
            return await scans_page(request, refused.line, 502, chosen, kind)
        return Response(status_code=303, headers={"location": ch_scans.address(made)})

    # The Project view (the owner's ruling W12, 2026-11-23): the current run in full, from
    # the same cache as the overview's row (the exporter's summary, never /work): the band
    # itself, then the project's status (projectstatus.status_page has the data,
    # projectpage.page_view what is drawn of it). Untrusted text throughout. The query only
    # chooses among the lists' known filters.
    @route(PROJECT_PATH)
    async def project_view(request: Request) -> HTMLResponse:
        band = band_view(collector.entries.get(BAND_ENTRY), project, clock(), when,
                         BY_NAME["project-state"].fix)

        def status() -> dict:
            run = band.get("run")
            recorded = history.view(run["folder"] if run else None, clock()) if history else None
            return status_page(band, recorded, approvals.pending(), approval_log(store), clock())
        project_status = await asyncio.to_thread(status)
        return page("project.html", PROJECT_PATH, "Project", request=request, band=band,
                    heading=band["title"] if band["state"] == "run" else "Project",
                    band_empty=BAND_EMPTY, project_status=project_status,
                    view=page_view(project_status, band, picked(request.query_params), clock()))

    # The PRD page (docs/design/prd-tool.md): prd.py keeps the documents, prdpage.py makes what
    # is drawn. One text is rendered or compared at a time: a large one takes a while.
    one_prd = asyncio.Semaphore(1)

    def prd_refused(line: str, status: int, rid: str = "") -> HTMLResponse:
        known = rid and status != 404
        return notice(status, dict(NAV)[PRD_PATH], line,
                      f"{PRD_PATH}?id={rid}" if known else PRD_PATH,
                      "Open the PRD" if known else "Open the PRDs")

    def linked_designs(rid: str) -> dict:
        try:
            return designpage.linked_to(designs, rid)
        except StoreError:
            return {"docs": [], "damaged": 0, "unread": True}

    @route(PRD_PATH)
    async def prd_view(request: Request) -> Response:
        session = access.session(request.scope)
        if session is None:  # the gate has answered this already
            return Response(status_code=302, headers={"location": LOGIN_PATH})
        try:
            want = prdpage.asked(request.query_params.multi_items())
            async with one_prd:
                fields = await asyncio.to_thread(prdpage.view, prds, want, session[1])
        except PrdRefused as refused:
            status = prdpage.STATUS.get(refused.kind, 400)
            if refused.fields is not None:  # a damaged version: the page leads to the others
                return page("prd_damaged.html", PRD_PATH, dict(NAV)[PRD_PATH], request=request,
                            status=status, token=csrf.token(key, session[0]), **refused.fields)
            return prd_refused(refused.line, status,
                               want.id if refused.kind == "archived" else "")
        except StoreError:
            return prd_refused("The home app cannot read its data directory. Run docker compose "
                               "logs bphome.", 503)
        if want.template == "prd_document.html":
            fields["designs"] = await asyncio.to_thread(linked_designs, want.id)
        return page(want.template, PRD_PATH, dict(NAV)[PRD_PATH], request=request,
                    token=csrf.token(key, session[0]), **fields)

    async def prd_form(request: Request, fields: frozenset[str],
                       limit: int = csrf.MAX_BODY) -> tuple[tuple[str, str], dict[str, str]]:
        """(the session, the form) of a post by the PRD page; FormRefused, with its audit line,
        for one that is not acted on."""
        session = access.session(request.scope)
        if session is None:  # the gate has answered this already; never trust one check
            raise FormRefused("csrf", 302)
        try:
            return session, await read_form(request, session[0], fields, limit)
        except FormRefused as refused:
            note(audit.PRD_REFUSED_CSRF if refused.kind == "csrf"
                 else audit.PRD_REFUSED_MALFORMED, client_ip(request), clock())
            raise

    def prd_typed(form: dict[str, str]) -> dict:
        """The editor with the typed text, when the data directory cannot be used."""
        base, was = prdpage.began(form)
        return prdpage.editor(
            **{name: form[name] for name in ("title", "folder", "note", "text")},
            base=base, was=was, rid=form["id"], message=PRD_NOT_SAVED)

    @app.post(PRD_SAVE_PATH, include_in_schema=False)
    async def prd_save(request: Request) -> Response:
        """The editor's form: the typed text again with its preview, or a new version. A refused
        save shows the typed text again too: nothing that was written is lost."""
        ip, now = client_ip(request), clock()
        try:
            session, form = await prd_form(request, prdpage.SAVE_FIELDS, prdpage.MAX_FORM)
        except FormRefused as refused:
            if refused.status == 302:
                return Response(status_code=302, headers={"location": LOGIN_PATH})
            session, form = access.session(request.scope), refused.form
            if session is None or set(form) != prdpage.SAVE_FIELDS or not prdpage.known(form):
                return prd_refused(refused.line, refused.status)
            # The form of an earlier sign-in: nothing is saved, and the text is shown again.
            status, message = refused.status, PRD_OLD_FORM
            try:
                async with one_prd:
                    _none, fields, _kind = await asyncio.to_thread(
                        prdpage.save, prds, {**form, "step": "preview"}, session[1])
            except StoreError:
                status, message = 503, PRD_NOT_SAVED
                fields = prd_typed(form)
            return page("prd_editor.html", PRD_PATH, dict(NAV)[PRD_PATH], request=request,
                        status=status, token=csrf.token(key, session[0]),
                        **{**fields, "message": message})
        if not prdpage.known(form):
            note(audit.PRD_REFUSED_MALFORMED, ip, now)
            return prd_refused(FORM_EXPIRED, 400)
        try:
            async with one_prd:
                saved, fields, kind = await asyncio.to_thread(prdpage.save, prds, form, session[1])
        except StoreError:
            note(audit.PRD_REFUSED_NOT_SAVED, ip, now)
            saved, kind = None, "damaged"
            fields = prd_typed(form)
        else:
            if kind:
                note(audit.PRD_REFUSED_CHANGED if kind in ("conflict", "archived")
                     else audit.PRD_REFUSED_MALFORMED, ip, now)
        if saved is None:
            return page("prd_editor.html", PRD_PATH, dict(NAV)[PRD_PATH], request=request,
                        status=prdpage.STATUS.get(kind, 400) if kind else 200,
                        token=csrf.token(key, session[0]), **fields)
        with contextlib.suppress(StoreError):  # the version is saved; the line is in the log
            log.write(audit.PRD_SAVED, ip, now, rid=saved.id, by=session[1])
        return Response(status_code=303, headers={"location": prdpage.address(saved)})

    @app.post(PRD_APPROVE_PATH, include_in_schema=False)
    async def prd_approve(request: Request) -> Response:
        """The approval of one version or its withdrawal, or the deleting, archiving or restoring
        of a PRD, by the signed-in admin. The audit line is written first: what cannot be logged
        is not done."""
        ip, now = client_ip(request), clock()
        try:
            session, form = await prd_form(request, prdpage.APPROVE_FIELDS)
        except FormRefused as refused:
            if refused.status == 302:
                return Response(status_code=302, headers={"location": LOGIN_PATH})
            return prd_refused(refused.line, refused.status)
        recorded = False

        def record() -> None:
            nonlocal recorded
            # Only now, once the store has found this very version, are the two fields known.
            log.write(f"prd-{form['decision']}", ip, now, rid=form["id"], by=session[1],
                      version=int(form["version"].partition(" ")[0]), sha256=form["sha"])
            recorded = True

        try:
            doc = await asyncio.to_thread(prdpage.decide, prds, form, session[1], record)
        except PrdRefused as refused:
            note(audit.PRD_REFUSED_MALFORMED if refused.kind == "malformed"
                 else audit.PRD_REFUSED_CHANGED, ip, now)
            return prd_refused(refused.line, prdpage.STATUS.get(refused.kind, 400),
                               form["id"] if refused.kind in ("changed", "archived") else "")
        except StoreError:
            if recorded:  # its line is in the log: say that it was not done
                with contextlib.suppress(StoreError):
                    log.write(audit.PRD_NOT_SAVED, ip, now, rid=form["id"], by=session[1])
            else:
                note(audit.PRD_REFUSED_NOT_SAVED, ip, now)
            return prd_refused(PRD_NOT_SAVED, 503)
        return Response(status_code=303, headers={
            "location": PRD_PATH if form["decision"] == "delete" else prdpage.address(doc)})

    # The Design page (docs/design/design-tool.md): design.py keeps the designs, designpage.py
    # makes what is drawn. Its routes follow those of the PRD page.
    one_design = asyncio.Semaphore(1)

    def design_refused(line: str, status: int, rid: str = "") -> HTMLResponse:
        known = rid and status != 404
        return notice(status, dict(NAV)[DESIGN_PATH], line,
                      f"{DESIGN_PATH}?id={rid}" if known else DESIGN_PATH,
                      "Open the design" if known else "Open the designs")

    @route(DESIGN_PATH)
    async def design_view(request: Request) -> Response:
        session = access.session(request.scope)
        if session is None:  # the gate has answered this already
            return Response(status_code=302, headers={"location": LOGIN_PATH})
        try:
            want, prd = designpage.asked(request.query_params.multi_items())
            async with one_design:
                fields = await asyncio.to_thread(designpage.view, designs, prds, want, prd,
                                                 session[1])
        except PrdRefused as refused:
            status = designpage.STATUS.get(refused.kind, 400)
            if refused.fields is not None:  # a damaged version: the page leads to the others
                return page("design_damaged.html", DESIGN_PATH, dict(NAV)[DESIGN_PATH],
                            request=request, status=status, token=csrf.token(key, session[0]),
                            **refused.fields)
            return design_refused(refused.line, status,
                                  want.id if refused.kind == "archived" else "")
        except StoreError:
            return design_refused("The home app cannot read its data directory. Run docker "
                                  "compose logs bphome.", 503)
        if want.template == "design.html":
            fields["running"] = designpage.running(band_view(
                collector.entries.get(BAND_ENTRY), project, clock(), when,
                BY_NAME["project-state"].fix))
        return page(want.template, DESIGN_PATH, dict(NAV)[DESIGN_PATH], request=request,
                    token=csrf.token(key, session[0]), **fields)

    @route(DESIGN_IMAGE_PATH)
    async def design_image(request: Request) -> Response:
        """An uploaded image, with the type that its content has (pictures.py), never one that
        came with it. The headers of every answer add nosniff and IMAGE_CSP."""
        try:
            image, data = await asyncio.to_thread(designpage.image, designs,
                                                  request.query_params.multi_items())
        except PrdRefused as refused:
            return design_refused(refused.line, designpage.STATUS.get(refused.kind, 400))
        except StoreError:
            return design_refused("The home app cannot read its data directory. Run docker "
                                  "compose logs bphome.", 503)
        return Response(data, media_type=image.type, headers={
            "content-disposition": f'inline; filename="{image.name}"',
            "cross-origin-resource-policy": "same-origin"})

    def design_malformed(refused: FormRefused, request: Request) -> None:
        note(audit.DESIGN_REFUSED_CSRF if refused.kind == "csrf"
             else audit.DESIGN_REFUSED_MALFORMED, client_ip(request), clock())

    async def design_form(request: Request, fields: frozenset[str],
                          limit: int = csrf.MAX_BODY) -> tuple[tuple[str, str], dict[str, str]]:
        """prd_form for the Design page."""
        session = access.session(request.scope)
        if session is None:  # the gate has answered this already; never trust one check
            raise FormRefused("csrf", 302)
        try:
            return session, await read_form(request, session[0], fields, limit)
        except FormRefused as refused:
            design_malformed(refused, request)
            raise

    def design_form_refused(refused: FormRefused) -> Response:
        if refused.status == 302:
            return Response(status_code=302, headers={"location": LOGIN_PATH})
        return design_refused(refused.line, refused.status)

    def design_typed(form: dict[str, str]) -> dict:
        """prd_typed for the Design page."""
        base, was = designpage.began(form)
        return designpage.editor(
            prds, **{name: form[name] for name in ("title", "folder", "prd", "note", "text")},
            base=base, was=was, rid=form["id"], message=PRD_NOT_SAVED)

    @app.post(DESIGN_SAVE_PATH, include_in_schema=False)
    async def design_save(request: Request) -> Response:
        """The editor's form: the typed text again with its preview, or a new version. A refused
        save shows the typed text again too: nothing that was written is lost."""
        ip, now = client_ip(request), clock()
        try:
            session, form = await design_form(request, designpage.SAVE_FIELDS,
                                              designpage.MAX_FORM)
        except FormRefused as refused:
            session, form = access.session(request.scope), refused.form
            if session is None or set(form) != designpage.SAVE_FIELDS \
                    or not designpage.known(form):
                return design_form_refused(refused)
            # The form of an earlier sign-in: nothing is saved, and the text is shown again.
            status, message = refused.status, PRD_OLD_FORM
            try:
                async with one_design:
                    _none, fields, _kind = await asyncio.to_thread(
                        designpage.save, designs, prds, {**form, "step": "preview"}, session[1])
            except StoreError:
                status, message = 503, PRD_NOT_SAVED
                fields = await asyncio.to_thread(design_typed, form)
            return page("design_editor.html", DESIGN_PATH, dict(NAV)[DESIGN_PATH],
                        request=request, status=status,
                        token=csrf.token(key, session[0]), **{**fields, "message": message})
        if not designpage.known(form):
            note(audit.DESIGN_REFUSED_MALFORMED, ip, now)
            return design_refused(FORM_EXPIRED, 400)
        try:
            async with one_design:
                saved, fields, kind = await asyncio.to_thread(designpage.save, designs, prds,
                                                              form, session[1])
        except StoreError:
            note(audit.DESIGN_REFUSED_NOT_SAVED, ip, now)
            saved, kind = None, "damaged"
            fields = await asyncio.to_thread(design_typed, form)
        else:
            if kind:
                note(audit.DESIGN_REFUSED_CHANGED if kind in ("conflict", "archived")
                     else audit.DESIGN_REFUSED_MALFORMED, ip, now)
        if saved is None:
            return page("design_editor.html", DESIGN_PATH, dict(NAV)[DESIGN_PATH],
                        request=request,
                        status=designpage.STATUS.get(kind, 400) if kind else 200,
                        token=csrf.token(key, session[0]), **fields)
        with contextlib.suppress(StoreError):  # the version is saved; the line is in the log
            log.write(audit.DESIGN_SAVED, ip, now, rid=saved.id, by=session[1])
        return Response(status_code=303, headers={"location": designpage.address(saved)})

    @app.post(DESIGN_IMAGES_PATH, include_in_schema=False)
    async def design_images(request: Request) -> Response:
        """The upload form: a new version with the images added, all of them or none. The session
        and the origin are checked before the body is read, the token before a file is looked at."""
        ip, now = client_ip(request), clock()
        session = access.session(request.scope)
        if session is None:  # the gate has answered this already; never trust one check
            return Response(status_code=302, headers={"location": LOGIN_PATH})

        def check(submitted: str) -> None:
            if not csrf.check_token(key, session[0], submitted):
                raise FormRefused("csrf")

        try:
            if not csrf.check_origin(request.headers.items()):
                raise FormRefused("csrf")
            try:
                body = await csrf.read_body(request.scope["headers"], request.receive,
                                            designpage.MAX_UPLOAD)
            except csrf.BodyRefused as refused:
                raise FormRefused("malformed", refused.status, {
                    413: UPLOAD_TOO_LARGE, 408: UPLOAD_LATE}.get(refused.status,
                                                                 FORM_CUT_SHORT)) from None
            types = request.headers.getlist("content-type")
            async with one_design:
                saved = await asyncio.to_thread(designpage.attach, designs,
                                                types[0] if len(types) == 1 else "", body,
                                                session[1], check)
        except FormRefused as refused:
            design_malformed(refused, request)
            return design_refused(refused.line, refused.status)
        except PrdRefused as refused:
            note(audit.DESIGN_REFUSED_CHANGED if refused.kind in ("conflict", "archived")
                 else audit.DESIGN_REFUSED_MALFORMED, ip, now)
            return design_refused(refused.line, designpage.STATUS.get(refused.kind, 400), refused.id)
        except StoreError:
            note(audit.DESIGN_REFUSED_NOT_SAVED, ip, now)
            return design_refused(PRD_NOT_SAVED, 503)
        with contextlib.suppress(StoreError):  # the version is saved; the line is in the log
            log.write(audit.DESIGN_SAVED, ip, now, rid=saved.id, by=session[1])
        return Response(status_code=303, headers={
            "location": designpage.address(saved) + "#images"})

    @app.post(DESIGN_DECIDE_PATH, include_in_schema=False)
    async def design_decide(request: Request) -> Response:
        """prd_approve for a design, and the removal of an image (a new version, so its line is
        that of a save)."""
        ip, now = client_ip(request), clock()
        try:
            session, form = await design_form(request, designpage.DECIDE_FIELDS)
        except FormRefused as refused:
            return design_form_refused(refused)
        recorded = False

        def record() -> None:
            nonlocal recorded
            log.write(f"design-{form['decision']}", ip, now, rid=form["id"], by=session[1],
                      version=int(form["version"].partition(" ")[0]), sha256=form["sha"])
            recorded = True

        try:
            doc = await asyncio.to_thread(designpage.decide, designs, form, session[1], record)
        except PrdRefused as refused:
            note(audit.DESIGN_REFUSED_MALFORMED if refused.kind == "malformed"
                 else audit.DESIGN_REFUSED_CHANGED, ip, now)
            return design_refused(refused.line, designpage.STATUS.get(refused.kind, 400),
                                  form["id"] if refused.kind in ("changed", "conflict", "archived")
                                  else "")
        except StoreError:
            if recorded:  # its line is in the log: say that it was not done
                with contextlib.suppress(StoreError):
                    log.write(audit.DESIGN_NOT_SAVED, ip, now, rid=form["id"], by=session[1])
            else:
                note(audit.DESIGN_REFUSED_NOT_SAVED, ip, now)
            return design_refused(PRD_NOT_SAVED, 503)
        if form["decision"] == "remove":
            with contextlib.suppress(StoreError):
                log.write(audit.DESIGN_SAVED, ip, now, rid=doc.id, by=session[1])
        return Response(status_code=303, headers={
            "location": DESIGN_PATH if form["decision"] == "delete" else designpage.address(doc)})

    @route(TERMINAL_PATH)
    async def terminal(request: Request) -> HTMLResponse:
        # Task 4.4: the screen is this app's own files (terminal.html, terminal.js, ghostty-web);
        # only its WebSocket, /terminal/ws, goes to the workspace container (the Caddyfile).
        return page("terminal.html", TERMINAL_PATH, "Terminal", request=request)

    @route("/healthz")
    async def healthz() -> PlainTextResponse:
        # The stack's own lights, each by its own check (Task 3.5): the user's Ollama is
        # outside the stack, and its outage degrades the stack without taking it down.
        lights = [light for light in view(collector, clock()) if light["counted"]]
        bad = [light for light in lights if not light["healthy"]]
        healthy = len(lights) - len(bad)
        if not bad:
            return PlainTextResponse(f"healthz: ok: {healthy} of {len(lights)} services healthy\n")
        # One line, names only: this route is open, and a reason can name a host, a port or
        # an error text. The System page has each light's reason.
        return PlainTextResponse(
            f"healthz: {healthy} of {len(lights)} services healthy; not healthy: "
            + ", ".join(light["name"] for light in bad) + "\n", status_code=503)

    def setup_state_page(state: str) -> HTMLResponse:
        """/setup while first start runs (its progress) or with an admin record that cannot
        be read (one sentence). No navigation: every link would only come back here."""
        steps = gate.step_marks()
        return page("setup.html", SETUP_PATH,
                    SETUP_PROGRESS_TITLE if state == gates.FIRST_START else SETUP_TITLE,
                    nav=(), status=503 if state == gates.CORRUPT else 200, state=state,
                    steps=steps, done=sum(1 for _, marked in steps if marked),
                    store_lights=SETUP_STORE_LIGHTS, corrupt_line=CORRUPT_ADMIN,
                    step_labels=SETUP_STEP_LABELS)

    def setup_over(request: Request) -> Response:
        """The answer on /setup once setup is complete: the sign-in page, or the overview
        for a request that carries a live session of the admin (the sign-in page would only
        ask them to sign in again). Both addresses are constants."""
        if access.session(request.scope) is not None:
            return Response(status_code=303, headers={"location": AFTER_SIGN_IN})
        return Response(status_code=303, headers={"location": LOGIN_PATH})

    @route(SETUP_PATH)
    async def setup(request: Request) -> Response:
        state = gate.state()
        if state == gates.COMPLETE:
            return setup_over(request)
        if state != gates.NO_ADMIN:
            return setup_state_page(state)
        # The setup in progress under each distinct bp_csrf value the request brought (a
        # stale cookie may sit beside the one the setup is kept under; csrf.py).
        now = clock()
        held = [value for value in csrf.candidates(csrf.cookie_values(request.scope))
                if pending.get(value, now) is not None]
        if not held:
            return setup_form(request)
        navigation = request.method == "GET" and csrf.is_navigation(request.headers.items())
        if len(held) > 1:
            # Two setups in one browser's request should not happen. A navigation of the
            # browser's own drops them all; anything else is told nothing and gets no cookie.
            if navigation:
                for value in held:
                    pending.discard(value)
                return setup_form(request, interrupted=True)
            return Response(status_code=204, headers={"cache-control": "no-store"})
        bound = held[0]
        # A setup between its steps, met again by a GET. Its key was shown once and is not
        # shown again; the page offers "Start again" and says which of the two happened.
        if navigation:
            # The browser's own navigation (a reload, the back button, the address typed
            # in): the setup is dropped here, the page says it was interrupted, and the
            # button leads to a new form.
            pending.discard(bound)
            return setup_form(request, interrupted=True)
        # Anything else that carries the cookie leaves the setup alone: an image, a frame
        # or a window of a page on another local port (the cookie reaches every port of the
        # host), or a client that sends no Sec-Fetch header. No new cookie either, which
        # would spoil the token of the page with the code. "Start again" is bound to the
        # cookie the setup is kept under, as that page's own is; it drops the setup, and
        # an untouched setup ends by itself (setupform.PENDING_S). The setup has not ended,
        # so the page says it is still open where it was started, not that it was
        # interrupted.
        return page("setup_form.html", SETUP_PATH, SETUP_TITLE, nav=(),
                    csrf=csrf.token(key, bound), interrupted=True,
                    interrupted_line=SETUP_STILL_OPEN,
                    interrupted_next=SETUP_STILL_OPEN_NEXT)

    def setup_closed(state: str, request: Request, ip: str | None,
                     now: float) -> Response | None:
        """The answer to a setup post in ``state``, with its audit line, when that state
        takes no setup; None when it does (first start is done and there is no admin).
        Both looks at the state give this answer: the route's first one, and step 2's own
        just before it makes the admin."""
        if state == gates.COMPLETE:
            note(audit.SETUP_REFUSED_ALREADY_DONE, ip, now)
            return setup_over(request)
        if state == gates.CORRUPT:
            return setup_state_page(state)
        if state == gates.FIRST_START:
            # A front door started by hand before first start has finished takes no setup.
            note(audit.SETUP_REFUSED_FIRST_START, ip, now)
            return PlainTextResponse(f"{SETUP_FIRST_START}\n", status_code=409)
        return None

    @app.post(SETUP_PATH, include_in_schema=False)
    async def setup_post(request: Request) -> Response:
        ip, now = client_ip(request), clock()
        closed = setup_closed(gate.state(), request, ip, now)
        if closed is not None:
            return closed
        try:
            # The bp_csrf value the token is bound to: with a stale cookie beside it, the
            # one that validates, and the setup in progress is kept under that one.
            form, bound = await read_cookie_form(request, SETUP_STEPS)
        except FormRefused as refused:
            note(audit.SETUP_REFUSED_CSRF, ip, now)
            return notice(refused.status, SETUP_TITLE, refused.line, SETUP_PATH, "Open setup")
        if form["step"] == "restart":
            pending.discard(bound)
            return Response(status_code=303, headers={"location": SETUP_PATH})
        if form["step"] == "password":
            return await setup_password(request, form, bound, now)
        return await setup_code(request, form, bound, ip, now)

    async def setup_password(request: Request, form: dict[str, str], bound: str,
                             now: float) -> Response:
        """Step 1: the checks in the order the form names them, then the Ollama check; on
        success the hash and a new key are kept in memory and step 2 is the answer."""
        try:
            address = ollama.parse_url(form["ollama"]).display
        except ollama.UrlRefused:
            address = ""
        try:
            text = auth.check_password(form["password"])
        except PasswordError as refused:
            return setup_form(request, refused.message, address, 400)
        if unicodedata.normalize("NFC", form["password2"]) != text:
            return setup_form(request, PASSWORDS_DIFFER, address, 400)
        # In a thread: the check waits up to 5 s for the address to answer.
        answer = await asyncio.to_thread(ollama_check, form["ollama"])
        if not answer.ok:
            reason = (f" Reason: {answer.category}." if answer.kind == ollama.NOT_ALLOWED
                      and answer.category else "")
            return setup_form(request, answer.message + reason, address, 400)
        try:
            async with one_sign_in:
                enrollment = await asyncio.to_thread(auth.begin_enrollment, form["password"])
        except HashFailed:
            return setup_form(request, HASH_FAILED, address, 503)
        pending.put(bound, enrollment, answer, now)
        entry = pending.get(bound, now)
        # Defensive: not reachable through PendingTable today. A full table makes way before
        # put stores the new setup, never after; put and get run back to back on the event
        # loop, with no await between them and no thread using the table; and get's `now`
        # is put's, so the 10 minutes cannot have run out. Kept so that a change to the
        # table cannot turn a missing setup into an error.
        if entry is None:
            return setup_form(request, SETUP_TIMED_OUT, status=400)
        # A choice stored before (a reset reopens setup and keeps judge/) is pre-selected
        # only while this check lists it.
        stored = await asyncio.to_thread(setupform.read_judge, store)
        return code_page(bound, entry, show=True, preselect=stored)

    async def setup_code(request: Request, form: dict[str, str], bound: str,
                         ip: str | None, now: float) -> Response:
        """Step 2: a right code makes the admin. ollama.json is written first, then the
        judge's choice, and the admin record last: its link is the commit, so a kill in
        between leaves setup open. Once the record is linked setup is complete, whatever
        fails after it. The judge field is checked first, against this setup's own Ollama
        check: a name not in it is refused before the code is looked at, and costs no try."""
        entry = pending.get(bound, now)
        if entry is None:
            return setup_form(request, SETUP_TIMED_OUT, status=400)
        try:
            choice = setupform.judge_choice(form["judge"], entry.ollama.models)
        except setupform.JudgeRefused as refused:
            return code_page(bound, entry, message=refused.message, status=400)
        async with one_finish:
            if totp.match(entry.enrollment.totp_secret, form["code"], now) is None:
                note(audit.SETUP_REFUSED_CODE, ip, now)
                if pending.wrong_code(bound):
                    return setup_form(request, SETUP_TIMED_OUT, status=400)
                return code_page(bound, entry, message=WrongCode.message, status=400,
                                 preselect=choice)
            # The state again, under the lock: it may have changed since the route read it.
            # Another browser finished first (its ollama.json is not replaced), or the
            # record or a first-start marker changed underneath: the state's own answer.
            state = gate.state()
            closed = setup_closed(state, request, ip, now)
            if closed is not None:
                if state == gates.COMPLETE:
                    pending.discard(bound)
                return closed
            try:
                setupform.write_ollama(store, entry.ollama, now)
                setupform.write_judge(store, choice, entry.ollama.models)
                record = auth.finish_enrollment(entry.enrollment, form["code"], now)
            except AlreadySetUp:
                pending.discard(bound)
                note(audit.SETUP_REFUSED_ALREADY_DONE, ip, now)
                return setup_over(request)
            except StepNotRecorded:
                # The admin record is published, so setup is complete and is logged as
                # complete; only the used code's step is not on disk. No session is issued
                # on a code whose use was not recorded: the admin signs in with the next
                # code (auth.finish_enrollment says what the app refuses meanwhile). The
                # answer is the one of a finished setup; this admin's id was made in this
                # call, so no request can carry a session of theirs yet and it is /login.
                pending.clear()
                note(audit.SETUP_COMPLETE, ip, now)
                publish_shares()
                return setup_over(request)
            except StoreError:
                return notice(503, SETUP_TITLE, SETUP_NOT_SAVED, SETUP_PATH, "Open setup")
            except WrongCode:
                return code_page(bound, entry, message=WrongCode.message, status=400,
                                 preselect=choice)
            pending.clear()
        note(audit.SETUP_COMPLETE, ip, now)
        publish_shares()
        value = sessions.issue(record.admin_id, now)
        return Response(status_code=303, headers={
            "location": AFTER_SIGN_IN, "set-cookie": session_cookies.set_cookie(value)})

    @route(LOGIN_PATH)
    async def login_form(request: Request) -> Response:
        if not gate.complete():
            # Nobody can sign in yet (no admin, or first start still runs): setup first.
            return Response(status_code=302, headers={"location": SETUP_PATH})
        if access.session(request.scope) is not None:
            # Signed in already: the form would only ask again.
            return Response(status_code=303, headers={"location": AFTER_SIGN_IN})
        return form_page("login.html", LOGIN_PATH, LOGIN_TITLE, request, message=None)

    @app.post(LOGIN_PATH, include_in_schema=False)
    async def login(request: Request) -> Response:
        """One attempt. The answer does not depend on whether setup is complete: with no
        admin the same checks run against a stand-in and fail (auth.verify), so this route
        does not say whether there is an admin."""
        ip, now = client_ip(request), clock()
        try:
            form, _bound = await read_cookie_form(request,
                                                  frozenset({"csrf", "password", "code"}))
        except FormRefused as refused:
            note(audit.LOGIN_FAILED_CSRF if refused.kind == "csrf"
                 else audit.LOGIN_FAILED_MALFORMED, ip, now)
            return notice(refused.status, LOGIN_TITLE, refused.line, LOGIN_PATH,
                          "Open the sign-in page")
        try:
            async with one_sign_in:
                # In a thread: a hash takes a noticeable part of a second and must not
                # stop the lights. Locked out, nothing is hashed (auth.sign_in).
                result = await asyncio.to_thread(sign_in, auth, limiter, log, form["password"],
                                                 form["code"], ip, now)
            # The session is for the admin whose password and code were checked, and only
            # while that record is still the current one: a record reset or replaced since
            # (bphome-admin reset, a new setup) signs nobody in, and that attempt is a
            # failed sign-in like any other: counted, logged as one, with the one answer.
            # login-ok is written, and the address's count cleared, only here, where the
            # session is issued. Nothing is awaited from this look at the record to the
            # session, so no setup of this process comes in between.
            value = None
            if result.ok:
                admin = gate.status()[1]
                if admin is not None and result.admin_id is not None \
                        and admin.admin_id == result.admin_id:
                    accept_sign_in(limiter, log, ip, now)
                    value = sessions.issue(result.admin_id, now)
                else:
                    result = refuse_sign_in(limiter, log, ip, now)
        except StoreError:
            # The attempt could not be counted or logged: nobody is signed in.
            return notice(503, LOGIN_TITLE, SIGN_IN_UNAVAILABLE, LOGIN_PATH,
                          "Open the sign-in page")
        if result.retry_after:
            minutes = math.ceil(result.retry_after / 60)
            response = form_page("login.html", LOGIN_PATH, LOGIN_TITLE, request, status=429,
                                 message=LOCKED_OUT.format(minutes=minutes))
            response.headers["retry-after"] = str(result.retry_after)
            return response
        if value is None:
            return form_page("login.html", LOGIN_PATH, LOGIN_TITLE, request, status=401,
                             message=WRONG_SIGN_IN)
        return Response(status_code=303, headers={
            "location": AFTER_SIGN_IN, "set-cookie": session_cookies.set_cookie(value)})

    @app.post(LOGOUT_PATH, include_in_schema=False)
    async def logout(request: Request) -> Response:
        session = access.session(request.scope)
        if session is None:  # the gate has answered this already; never trust one check
            return Response(status_code=302, headers={"location": LOGIN_PATH})
        try:
            await read_form(request, session[0], frozenset({"csrf"}))
        except FormRefused as refused:
            return notice(refused.status, "Sign out", refused.line, "/", "Back to the overview")
        sessions.end(gates.cookie(request.scope, session_cookies.COOKIE_NAME))
        note(audit.LOGOUT, client_ip(request), clock())
        return Response(status_code=303, headers={
            "location": LOGIN_PATH, "set-cookie": session_cookies.clear_cookie()})

    # Caddy's forward_auth asks these before it relays a request (the Caddyfile); it
    # answers 404 itself for /auth/* from outside. None of them reads anything of the request
    # that a client chooses but the session cookie: the decision is the gate's state and
    # the session table (gate.Access), and each Location is a constant.
    @route(AUTH_CHECK)
    async def auth_check(request: Request) -> Response:
        location = access.redirect(request.scope)
        if location is None:
            return Response(status_code=204)
        return Response(status_code=302, headers={"location": location})

    # Task 3.4 and W12: the question in front of /docs/*. The same decision as
    # /auth/check, from the same state; only with a session does the 204 carry docs-portal's
    # token, which Caddy copies onto the relayed request (copy_headers) and never to a
    # client. A token that cannot be read, or is not one header value, keeps the route
    # closed (503): the request is never relayed without it.
    @route(AUTH_DOCS_PORTAL)
    async def auth_docs_portal(request: Request) -> Response:
        location = access.redirect(request.scope)
        if location is not None:
            return Response(status_code=302, headers={"location": location})
        try:
            if docs_portal_token is None:
                raise ProbeError("no reader for the documentation portal's token")
            token = docs_portal_token()
        except ProbeError as exc:
            print(f"bphome: {exc}", file=sys.stderr)
            return PlainTextResponse(DOCS_TOKEN_UNAVAILABLE, status_code=503)
        if not header_value(token):
            print("bphome: the documentation portal's token is not one header value",
                  file=sys.stderr)
            return PlainTextResponse(DOCS_TOKEN_UNAVAILABLE, status_code=503)
        return Response(status_code=204, headers={DOCS_TOKEN_HEADER: token})

    # W12 (identity.py): the question in front of /memory/*. The same decision as /auth/check;
    # only with a session does the 204 say who is signed in, for Caddy to copy onto that one
    # route. There is one admin, so the value is a constant.
    @route(AUTH_IDENTITY)
    async def auth_identity(request: Request) -> Response:
        location = access.redirect(request.scope)
        if location is not None:
            return Response(status_code=302, headers={"location": location})
        return Response(status_code=204, headers={identity.USER_HEADER: identity.USER})

    # W12 (identity.py): the question in front of /compliance/*. As /auth/identity, but the
    # 204 carries the signed assertion bpcd verifies. A key that cannot be read, or is not
    # 32 bytes of base64url, keeps the route closed (503): it is never relayed unsigned.
    @route(AUTH_COMPLIANCE)
    async def auth_compliance(request: Request) -> Response:
        location = access.redirect(request.scope)
        if location is not None:
            return Response(status_code=302, headers={"location": location})
        try:
            if compliance_identity_key is None:
                raise ProbeError("no reader for compliance's identity key")
            key = identity.key_of(compliance_identity_key())
        except (ProbeError, ValueError) as exc:
            print(f"bphome: {exc}", file=sys.stderr)
            return PlainTextResponse(IDENTITY_KEY_UNAVAILABLE, status_code=503)
        return Response(status_code=204,
                        headers={identity.COMPLIANCE_HEADER: identity.assertion(key, clock())})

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
    for name in RESOLVER:
        os.environ.pop(name, None)
    import uvicorn

    from .probes import default_sources
    from .secrets import SecretStore

    store = SecretStore(os.environ.get("BP_HOME_SECRETS", "/secrets/bphome"))
    # The session key, once, before anything is served (Milestone 3 spec 2.3): absent or
    # refused by the reader, the app does not start, and the gateway's light is red with
    # this line in the container's log. The reason names the file, never its content.
    try:
        key = store.read(KEY_FILE).encode("ascii")
        if len(key) < session_cookies.MIN_KEY_BYTES:
            raise ProbeError(f"the credential {KEY_FILE} is shorter than "
                             f"{session_cookies.MIN_KEY_BYTES} characters")
    except ProbeError as exc:
        print(f"bphome: {exc}; the home app does not start without its session key",
              file=sys.stderr)
        return 1
    # The placeholder list (the image's copy of init's): a password equal to one of its
    # lines is refused at setup, so setup does not run without it.
    try:
        placeholders = setupform.read_placeholders()
    except OSError as exc:
        print(f"bphome: cannot read {setupform.PLACEHOLDERS_FILE}: "
              f"{exc.strerror or exc.__class__.__name__}; the home app does not start "
              f"without the placeholder list", file=sys.stderr)
        return 1
    project = ProjectCache()
    outcomes = OutcomesCache()
    costs = economics.CostCache()
    memory_cache = MemoryCache()
    codehardener = CodeHardenerCache()
    agentxdr = AgentXDRCache()
    history = ProjectHistory(Store())
    figures, alerts = compliance_figures.ComplianceCache(), xdr_alerts.AlertsCache()
    collector = Collector(default_sources(store, project, outcomes=outcomes, memory=memory_cache,
                                          codehardener=codehardener, agentxdr=agentxdr,
                                          history=history, costs=costs, figures=figures,
                                          alerts=alerts),
                          store)
    app = create_app(collector, project=project, outcomes=outcomes, memory=memory_cache,
                     codehardener=codehardener, scans=ch_scans.Client(store),
                     agentxdr=agentxdr, history=history, costs=costs,
                     session_key=key, placeholders=placeholders,
                     docs_portal_token=lambda: store.read(DOCS_PORTAL_TOKEN_FILE),
                     compliance_identity_key=lambda: store.read(COMPLIANCE_IDENTITY_KEY_FILE),
                     share_files=True, figures=figures, alerts=alerts)
    uvicorn.run(app, host=HOST, port=PORT, workers=1, proxy_headers=False,
                server_header=False, access_log=False, log_level="info", lifespan="on")
    return 0
