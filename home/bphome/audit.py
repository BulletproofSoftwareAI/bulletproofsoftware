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
"""

from __future__ import annotations

import ipaddress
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

EVENTS = frozenset({
    LOGIN_OK, LOGIN_FAILED_CREDENTIALS, LOGIN_FAILED_RATE_LIMITED, LOGIN_FAILED_CSRF,
    LOGIN_FAILED_MALFORMED, LOGOUT, SETUP_COMPLETE, SETUP_REFUSED_ALREADY_DONE,
    SETUP_REFUSED_FIRST_START, SETUP_REFUSED_CSRF, SETUP_REFUSED_CODE, OLLAMA_URL_SET,
    LOGIN_FAILURES_RESET, ADMIN_RESET})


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

    def write(self, event: str, ip: object, now: float) -> str:
        """Write one line and return it. ValueError when ``event`` is not in EVENTS;
        StoreError when the log file cannot be appended to (the line has reached the
        stream by then)."""
        if type(event) is not str or event not in EVENTS:
            raise ValueError("not an audit event")
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
        line = f"{stamp} {SERVICE} {event} ip={client_ip(ip)}\n"
        stream = sys.stdout if self.stream is None else self.stream
        stream.write(line)
        stream.flush()
        self.store.append(LOG_FILE, line.encode("ascii"), ROTATE_BYTES)
        return line
