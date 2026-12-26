"""The setup-only gate and the sign-in gate (Milestone 3 spec 2.2 and 2.3, Tasks 3.1 and 3.2).

Setup is complete when the admin record exists (store.py: /data/bphome/admin.json reads as a
bp-admin/1 record) and every first-start step this release ships is marked done (probes.py:
a regular file /state/firststart/<name>.done). There is no flag beside them: both are read
on every request, so a record the reset command removes, or a marker that goes away, closes
the app again at once. A record that is present but cannot be read or parsed is "corrupt",
which is neither "no admin" (that would reopen setup) nor "complete".

Until setup is complete the app answers only OPEN_PATHS and the files under /static/; every
other path gets 302 to the constant SETUP_PATH. Once it is complete, every other path needs
a session: the bp_session cookie must be a live session of the current admin record
(sessions.py), and a request without one gets 302 to the constant LOGIN_PATH. Caddy asks
the same question before it relays a browser path (forward_auth to /auth/check) or a service
API path (/auth/ready), but Caddy's path matcher ignores case and merges slashes
(docs/base-images.md, "The gate"), so the exemptions it grants are not trusted here:
GateMiddleware decides on the exact path the app received. The decision reads the app's own
files and, of the request, its path and its bp_session cookie: no forwarded header, no
query.

/login is open so that it can be reached without a session; /logout is not (signing out
needs the session it ends). Both Location values are constants: nothing a client sends
chooses where a redirect goes.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from typing import Callable

from . import probes
from . import sessions as sessions_module
from .sessions import Sessions
from .store import AdminRecord, CorruptRecord, Store

SETUP_PATH = "/setup"
LOGIN_PATH = "/login"
LOGOUT_PATH = "/logout"
# Task 5.2: an approval or a denial of a governance request. Like /logout it needs a
# session, so it is not an open path; app.py asks for the session again.
DECIDE_PATH = "/approvals/decide"
# The PRD page's posts (prdpage.py): a document's text, and its approval or withdrawal. They
# need a session in the same way.
PRD_SAVE_PATH = "/prd/save"
PRD_APPROVE_PATH = "/prd/approve"
# The Design page's (docs/design/design-tool.md): the text, the images, and the approval.
DESIGN_SAVE_PATH = "/design/save"
DESIGN_IMAGES_PATH = "/design/images"
DESIGN_DECIDE_PATH = "/design/decide"
# The Code hardener view's "Start scan". It needs a session, as DECIDE_PATH does.
SCAN_PATH = "/codehardener/scan"
# This container's own health (data/check and the gateway's relay probe ask it; Caddy does
# not route it) and the whole stack's one-line health.
HEALTH_PATHS = ("/healthz", "/healthz/home")
# Answered whatever the state of setup and without a session. The /auth/ answers
# (AUTH_PATHS) are not here: they pass the middleware because they give the gate's own
# answer (app.py), never a page. /login answers 302 SETUP_PATH itself until setup is
# complete (app.py).
OPEN_PATHS = (SETUP_PATH, LOGIN_PATH, *HEALTH_PATHS)
# The only paths that take a POST (app.ReadOnly); every other path is GET and HEAD.
FORM_PATHS = (SETUP_PATH, LOGIN_PATH, LOGOUT_PATH, DECIDE_PATH, SCAN_PATH, PRD_SAVE_PATH,
              PRD_APPROVE_PATH, DESIGN_SAVE_PATH, DESIGN_IMAGES_PATH, DESIGN_DECIDE_PATH)
AUTH_CHECK = "/auth/check"
AUTH_READY = "/auth/ready"
# The question Caddy asks before it relays /docs/* (Task 3.4 and W12, docs/trust.md): the
# same decision as AUTH_CHECK, and with a session the 204 carries docs-portal's token for
# Caddy to put on the relayed request. Its own path, so the app knows which route asks
# without reading a forwarded header.
AUTH_DOCS_PORTAL = "/auth/docs-portal"
# The questions Caddy asks before it relays the full views (the owner's ruling W12,
# 2026-11-23; identity.py): the same decision as AUTH_CHECK, and with a session the 204 says
# who is signed in, for that one route. /memory/* asks AUTH_IDENTITY (X-Bp-User),
# /compliance/* AUTH_COMPLIANCE (the signed X-Bp-Identity). AUTH_CHECK's own answer never
# carries either.
AUTH_IDENTITY = "/auth/identity"
AUTH_COMPLIANCE = "/auth/compliance"
AUTH_PATHS = (AUTH_CHECK, AUTH_READY, AUTH_DOCS_PORTAL, AUTH_IDENTITY, AUTH_COMPLIANCE)
STATIC_PREFIX = "/static/"

# The states of setup, in the order /setup shows them.
CORRUPT = "corrupt"          # the admin record is there and cannot be read
FIRST_START = "first-start"  # a store step is not marked done yet
NO_ADMIN = "no-admin"        # first start is done; nobody has set the stack up
COMPLETE = "complete"


class Gate:
    """Where setup stands, read from the data directory and the first-start markers."""

    def __init__(self, store: Store | None = None, marks: str | None = None,
                 steps: tuple[str, ...] | None = None):
        self.store = store if store is not None else Store()
        self.marks = marks if marks is not None else probes.FIRSTSTART_MARKS
        self.steps = tuple(steps) if steps is not None else probes.FIRSTSTART_STEPS

    def step_marks(self) -> list[tuple[str, bool]]:
        """Each first-start step with whether its marker is there."""
        return probes.step_marks(self.marks, self.steps)

    def status(self) -> tuple[str, AdminRecord | None]:
        """The state of setup and, when it is COMPLETE, the admin record it was read from
        (one read of the record for both, so the two cannot disagree)."""
        try:
            admin = self.store.read_admin()
        except CorruptRecord:
            return CORRUPT, None
        if not all(done for _, done in self.step_marks()):
            return FIRST_START, None
        return (NO_ADMIN, None) if admin is None else (COMPLETE, admin)

    def state(self) -> str:
        return self.status()[0]

    def complete(self) -> bool:
        return self.state() == COMPLETE


def cookie_values(scope, name: str) -> list[str]:
    """Every value of the cookie ``name`` in the request, in the order sent, from every
    Cookie header of the ASGI ``scope``. The one cookie parser of the app: cookie below and
    csrf.cookie_values both read through it."""
    found: list[str] = []
    for key, value in scope.get("headers") or ():
        if key.lower() != b"cookie":
            continue
        for part in value.decode("latin-1").split(";"):
            cookie_name, sep, cookie_value = part.strip().partition("=")
            if sep and cookie_name == name:
                found.append(cookie_value)
    return found


def cookie(scope, name: str) -> str | None:
    """The value of the cookie ``name`` in the request, or None when it is absent or the
    request names it more than once (two values for one name: neither is trusted)."""
    found = cookie_values(scope, name)
    return found[0] if len(found) == 1 else None


class Access:
    """Who may see what: the gate's state, then the session. One per app."""

    def __init__(self, gate: Gate, sessions: Sessions, clock: Callable[[], float]):
        self.gate = gate
        self.sessions = sessions
        self.clock = clock

    def session(self, scope) -> tuple[str, str] | None:
        """(session id, admin id) when setup is complete and the request's bp_session cookie
        is a live session of the current admin; None otherwise. Reads the cookie and nothing
        else of the request."""
        state, admin = self.gate.status()
        if state != COMPLETE or admin is None:
            return None
        session_id = self.sessions.check(cookie(scope, sessions_module.COOKIE_NAME),
                                         admin.admin_id, self.clock())
        return None if session_id is None else (session_id, admin.admin_id)

    def redirect(self, scope) -> str | None:
        """Where a request for a closed path is sent: SETUP_PATH until setup is complete,
        LOGIN_PATH without a session, None when it may pass. /auth/check gives this answer
        to Caddy for every path it asks about."""
        state, admin = self.gate.status()
        if state != COMPLETE or admin is None:
            return SETUP_PATH
        if self.sessions.check(cookie(scope, sessions_module.COOKIE_NAME), admin.admin_id,
                               self.clock()) is None:
            return LOGIN_PATH
        return None


def static_file(folder: str | os.PathLike, path: str) -> bool:
    """Whether ``path`` is /static/<plain segments> naming a regular file inside ``folder``,
    with no link on the way: what the static mount serves, and nothing a dot segment, an
    empty segment or a link could turn into another path."""
    if not path.startswith(STATIC_PREFIX) or "\x00" in path or "\\" in path:
        return False
    parts = path[len(STATIC_PREFIX):].split("/")
    if any(part in ("", ".", "..") for part in parts):
        return False
    here = Path(folder)
    try:
        for part in parts[:-1]:
            here = here / part
            if not stat.S_ISDIR(os.lstat(here).st_mode):
                return False
        return stat.S_ISREG(os.lstat(here / parts[-1]).st_mode)
    except (OSError, ValueError):
        return False


class GateMiddleware:
    """Before routing, on the exact path: the open paths and real static files pass; so do
    the /auth answers; everything else passes only when setup is complete and the
    request carries a session, and is otherwise 302 to SETUP_PATH or LOGIN_PATH with no
    body."""

    def __init__(self, app, access: Access, static_dir: str | os.PathLike):
        self.app = app
        self.access = access
        self.static_dir = static_dir

    def redirect(self, scope) -> str | None:
        path = scope["path"]
        if path in OPEN_PATHS or path in AUTH_PATHS:
            return None
        if static_file(self.static_dir, path):
            return None
        return self.access.redirect(scope)

    async def __call__(self, scope, receive, send):
        location = None if scope["type"] != "http" else self.redirect(scope)
        if location is None:
            await self.app(scope, receive, send)
            return
        await send({"type": "http.response.start", "status": 302, "headers": [
            (b"location", location.encode()), (b"content-length", b"0")]})
        await send({"type": "http.response.body", "body": b""})
