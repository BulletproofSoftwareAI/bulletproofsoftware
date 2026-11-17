"""The setup-only gate (Milestone 3 spec 2.2, Task 3.1).

Setup is complete when the admin record exists (store.py: /data/bphome/admin.json reads as a
bp-admin/1 record) and every first-start step this release ships is marked done (probes.py:
a regular file /state/firststart/<name>.done). There is no flag beside them: both are read
on every request, so a record the reset command removes, or a marker that goes away, closes
the app again at once. A record that is present but cannot be read or parsed is "corrupt",
which is neither "no admin" (that would reopen setup) nor "complete".

Until setup is complete the app answers only OPEN_PATHS and the files under /static/; every
other path gets 302 to the constant SETUP_PATH. Caddy asks the same question before it
relays a browser path (forward_auth to /auth/check) or a service API path (/auth/ready), but
Caddy's path matcher ignores case and merges slashes (docs/base-images.md, "The gate"), so
the exemptions it grants are not trusted here: GateMiddleware decides on the exact path the
app received. The decision reads the app's own files and nothing of the request but its
path: no forwarded header, no query.

session_allows() is the one place the sign-in check of the next task goes; today a
completed setup opens the pages to whoever reaches the front door, as before this task.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from . import probes
from .store import CorruptRecord, Store

SETUP_PATH = "/setup"
# This container's own health (data/check and the gateway's relay probe ask it; Caddy does
# not route it) and the whole stack's one-line health.
HEALTH_PATHS = ("/healthz", "/healthz/home")
# Answered whatever the state of setup. /auth/check and /auth/ready are not here: they pass
# the middleware because they give the gate's own answer (app.py), never a page.
OPEN_PATHS = (SETUP_PATH, *HEALTH_PATHS)
AUTH_CHECK = "/auth/check"
AUTH_READY = "/auth/ready"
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

    def state(self) -> str:
        try:
            admin = self.store.read_admin()
        except CorruptRecord:
            return CORRUPT
        if not all(done for _, done in self.step_marks()):
            return FIRST_START
        return NO_ADMIN if admin is None else COMPLETE

    def complete(self) -> bool:
        return self.state() == COMPLETE


def session_allows(scope) -> bool:
    """Whether this request may see the pages once setup is complete. Task 3.2 puts the
    session check here (the cookie, and nothing else of the request); until then there is no
    sign-in, and a completed setup opens the pages."""
    return True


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
    the two /auth answers; everything else passes only when setup is complete and
    session_allows() says so, and is otherwise 302 to SETUP_PATH with no body."""

    def __init__(self, app, gate: Gate, static_dir: str | os.PathLike):
        self.app = app
        self.gate = gate
        self.static_dir = static_dir

    def allows(self, scope) -> bool:
        path = scope["path"]
        if path in OPEN_PATHS or path in (AUTH_CHECK, AUTH_READY):
            return True
        if static_file(self.static_dir, path):
            return True
        return self.gate.complete() and session_allows(scope)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or self.allows(scope):
            await self.app(scope, receive, send)
            return
        await send({"type": "http.response.start", "status": 302, "headers": [
            (b"location", SETUP_PATH.encode()), (b"content-length", b"0")]})
        await send({"type": "http.response.body", "body": b""})
