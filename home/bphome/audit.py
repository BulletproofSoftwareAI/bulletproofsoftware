"""The sign-in audit line (Milestone 3 spec 2.4, slice S2).

One line per event, to stdout (so `docker compose logs bphome` shows it) and to
audit.log in the data directory (0600, appended and synced, rotated once at 256 KiB to
audit.log.1):

    <UTC time> bphome <event> ip=<address>

A line is built from three things only, so no text a client typed can reach it:
- the time, an argument (seconds since 1970), printed as 2026-11-17T12:00:00Z;
- the event, which must be one of the fixed strings in EVENTS, word for word. Anything
  else is refused, and the refusal does not repeat it;
- the client address, re-printed by ipaddress.ip_address. Whatever is not exactly one
  address prints as "invalid". A scoped IPv6 address (fe80::1%eth0) is "invalid" too: the
  part after the % is free text that ip_address keeps as it is, line breaks included.

There is no user agent, path, field value or reason text. The events are the spec's,
plus two: login-failures-reset reason=corrupt, written by ratelimit.py when the failed
sign-in counter could not be read and was started again, and admin-reset, written by the
reset command (admin.py) before it removes the admin record.

Task 5.2 adds the governance approvals. A decision's line also names the request and the
admin who decided, each checked against its fixed shape (a request id is 32 hex digits, an
admin id the store's 22 characters), so it is still no text a client typed:

    <UTC time> bphome approval-approve id=<request id> by=<admin id> ip=<address>

The PRD page's and the Design page's lines (prd.py, design.py) are written the same way, with the
document's id, also 32 hex digits. An approval, a withdrawal, a deletion, an archiving and a restoring also name the version
and its SHA-256 (the newest version's for the last three):

    <UTC time> bphome prd-approve id=<id> version=<n> sha256=<64 hex digits> by=<admin id> ip=<address>

A scan started on the Code hardener view is named the same way, with the project's id (a UUID
without its dashes) in place of the request's:

    <UTC time> bphome codehardener-scan-start id=<project id> by=<admin id> ip=<address>
"""

from __future__ import annotations

import ipaddress
import re
import sys
import time
from typing import TextIO

from .store import Store

SERVICE = "bphome"
LOG_FILE = "audit.log"
ROTATE_BYTES = 256 * 1024
INVALID_IP = "invalid"

LOGIN_OK = "login-ok"
LOGIN_FAILED_CREDENTIALS = "login-failed reason=credentials"
LOGIN_FAILED_RATE_LIMITED = "login-failed reason=rate-limited"
LOGIN_FAILED_CSRF = "login-failed reason=csrf"
LOGIN_FAILED_MALFORMED = "login-failed reason=malformed"
LOGOUT = "logout"
SETUP_COMPLETE = "setup-complete"
SETUP_REFUSED_ALREADY_DONE = "setup-refused reason=already-done"
SETUP_REFUSED_FIRST_START = "setup-refused reason=first-start"
SETUP_REFUSED_CSRF = "setup-refused reason=csrf"
SETUP_REFUSED_CODE = "setup-refused reason=code"
OLLAMA_URL_SET = "ollama-url-set"
LOGIN_FAILURES_RESET = "login-failures-reset reason=corrupt"
ADMIN_RESET = "admin-reset"
APPROVAL_APPROVE = "approval-approve"
APPROVAL_DENY = "approval-deny"
APPROVAL_REFUSED_CSRF = "approval-refused reason=csrf"
APPROVAL_REFUSED_MALFORMED = "approval-refused reason=malformed"
APPROVAL_REFUSED_STALE = "approval-refused reason=not-waiting"
APPROVAL_REFUSED_CHANGED = "approval-refused reason=changed"
APPROVAL_REFUSED_NOT_SAVED = "approval-refused reason=not-saved"
# A decision whose line was written and which then could not be saved: this line follows
# it, naming the same request and admin, so the log never shows a decision that was not
# made without saying so.
APPROVAL_NOT_SAVED = "approval-not-saved"
# A decision that was published but whose directory could not be synced: it takes effect,
# and a power loss before the disk catches up can still lose it.
APPROVAL_NOT_SYNCED = "approval-not-synced"
# The PRD page: a version saved (written after the save), the decisions about a PRD (written
# before they take effect), and one of those that then could not be saved.
PRD_SAVED = "prd-saved"
PRD_APPROVE = "prd-approve"
PRD_WITHDRAW = "prd-withdraw"
PRD_DELETE = "prd-delete"
PRD_ARCHIVE = "prd-archive"
PRD_RESTORE = "prd-restore"
PRD_NOT_SAVED = "prd-not-saved"
PRD_REFUSED_CSRF = "prd-refused reason=csrf"
PRD_REFUSED_MALFORMED = "prd-refused reason=malformed"
PRD_REFUSED_CHANGED = "prd-refused reason=changed"
PRD_REFUSED_NOT_SAVED = "prd-refused reason=not-saved"
# The Design page's, the same way. An image added or removed is a version saved.
DESIGN_SAVED = "design-saved"
DESIGN_APPROVE = "design-approve"
DESIGN_WITHDRAW = "design-withdraw"
DESIGN_DELETE = "design-delete"
DESIGN_ARCHIVE = "design-archive"
DESIGN_RESTORE = "design-restore"
DESIGN_NOT_SAVED = "design-not-saved"
DESIGN_REFUSED_CSRF = "design-refused reason=csrf"
DESIGN_REFUSED_MALFORMED = "design-refused reason=malformed"
DESIGN_REFUSED_CHANGED = "design-refused reason=changed"
DESIGN_REFUSED_NOT_SAVED = "design-refused reason=not-saved"
# The decisions about a request; their line names it and the admin (write(..., rid=, by=)).
DECISIONS = frozenset({APPROVAL_APPROVE, APPROVAL_DENY, APPROVAL_NOT_SAVED,
                       APPROVAL_NOT_SYNCED})
# The decisions about a PRD or a design: their line also names the version and its SHA-256
# (write(..., version=, sha256=)).
VERSIONED = frozenset({PRD_APPROVE, PRD_WITHDRAW, PRD_DELETE, PRD_ARCHIVE, PRD_RESTORE,
                       DESIGN_APPROVE, DESIGN_WITHDRAW, DESIGN_DELETE, DESIGN_ARCHIVE,
                       DESIGN_RESTORE})
_SHA = re.compile(r"[0-9a-f]{64}")
# Starting a scan on the Code hardener view. The first line is written before Code Hardener is
# asked; the second follows it when the scan was not started, the third when nobody can say.
SCAN_START = "codehardener-scan-start"
SCAN_NOT_STARTED = "codehardener-scan-not-started"
SCAN_NOT_CONFIRMED = "codehardener-scan-not-confirmed"
SCAN_REFUSED_CSRF = "codehardener-scan-refused reason=csrf"
SCAN_REFUSED_MALFORMED = "codehardener-scan-refused reason=malformed"
SCAN_REFUSED_RATE_LIMITED = "codehardener-scan-refused reason=rate-limited"
# Every event whose line names a thing and the admin: DECISIONS a request, the
# PRD and the Design page's a document, the others the project the scan is of.
NAMED = DECISIONS | VERSIONED | {PRD_SAVED, PRD_NOT_SAVED, DESIGN_SAVED, DESIGN_NOT_SAVED,
                                 SCAN_START, SCAN_NOT_STARTED, SCAN_NOT_CONFIRMED}
_REQUEST_ID = re.compile(r"[0-9a-f]{32}")
_ADMIN_ID = re.compile(r"[A-Za-z0-9_-]{22}")

EVENTS = frozenset({
    LOGIN_OK, LOGIN_FAILED_CREDENTIALS, LOGIN_FAILED_RATE_LIMITED, LOGIN_FAILED_CSRF,
    LOGIN_FAILED_MALFORMED, LOGOUT, SETUP_COMPLETE, SETUP_REFUSED_ALREADY_DONE,
    SETUP_REFUSED_FIRST_START, SETUP_REFUSED_CSRF, SETUP_REFUSED_CODE, OLLAMA_URL_SET,
    LOGIN_FAILURES_RESET, ADMIN_RESET, APPROVAL_APPROVE, APPROVAL_DENY, APPROVAL_REFUSED_CSRF,
    APPROVAL_REFUSED_MALFORMED, APPROVAL_REFUSED_STALE, APPROVAL_REFUSED_CHANGED,
    APPROVAL_REFUSED_NOT_SAVED, APPROVAL_NOT_SAVED, APPROVAL_NOT_SYNCED, PRD_SAVED,
    PRD_APPROVE, PRD_WITHDRAW, PRD_DELETE, PRD_ARCHIVE, PRD_RESTORE, PRD_NOT_SAVED,
    PRD_REFUSED_CSRF, PRD_REFUSED_MALFORMED,
    PRD_REFUSED_CHANGED, PRD_REFUSED_NOT_SAVED, DESIGN_SAVED, DESIGN_APPROVE, DESIGN_WITHDRAW,
    DESIGN_DELETE, DESIGN_ARCHIVE, DESIGN_RESTORE, DESIGN_NOT_SAVED, DESIGN_REFUSED_CSRF,
    DESIGN_REFUSED_MALFORMED, DESIGN_REFUSED_CHANGED, DESIGN_REFUSED_NOT_SAVED,
    SCAN_START,
    SCAN_NOT_STARTED, SCAN_NOT_CONFIRMED, SCAN_REFUSED_CSRF, SCAN_REFUSED_MALFORMED,
    SCAN_REFUSED_RATE_LIMITED})


def client_ip(text: object) -> str:
    """``text`` re-printed as one IP address in its canonical form, or "invalid"."""
    if type(text) is not str:  # ip_address also takes integers and packed bytes
        return INVALID_IP
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return INVALID_IP
    if address.version == 6 and address.scope_id is not None:
        return INVALID_IP
    return str(address)


class Audit:
    """Writes audit lines for one data directory. ``stream`` is where the copy for the
    container's log goes; None means the process's stdout at the time of each line."""

    def __init__(self, store: Store, stream: TextIO | None = None):
        self.store = store
        self.stream = stream

    def write(self, event: str, ip: object, now: float, rid: str | None = None,
              by: str | None = None, version: int | None = None,
              sha256: str | None = None) -> str:
        """Write one line and return it. ValueError when ``event`` is not in EVENTS, or
        when ``rid`` and ``by`` are not given exactly for an event that is NAMED, or
        ``version`` and ``sha256`` exactly for one of VERSIONED, in their fixed shapes;
        StoreError when the log file cannot be appended to (the line has reached the
        stream by then)."""
        if type(event) is not str or event not in EVENTS:
            raise ValueError("not an audit event")
        named = what = ""
        if event in VERSIONED:
            if type(version) is not int or not 0 < version < 1000 \
                    or type(sha256) is not str or not _SHA.fullmatch(sha256):
                raise ValueError("this line needs the version and its SHA-256")
            what = f" version={version} sha256={sha256}"
        elif version is not None or sha256 is not None:
            raise ValueError("this line names no version")
        if event in NAMED:
            if type(rid) is not str or not _REQUEST_ID.fullmatch(rid) \
                    or type(by) is not str or not _ADMIN_ID.fullmatch(by):
                raise ValueError("this event's line needs an id and the admin id")
            named = f" id={rid}{what} by={by}"
        elif rid is not None or by is not None:
            raise ValueError("this event's line names nothing")
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
        line = f"{stamp} {SERVICE} {event}{named} ip={client_ip(ip)}\n"
        stream = sys.stdout if self.stream is None else self.stream
        stream.write(line)
        stream.flush()
        self.store.append(LOG_FILE, line.encode("ascii"), ROTATE_BYTES)
        return line
