"""Sign-in sessions: a signed id in a cookie and a table in memory (Milestone 3 spec 2.3,
open call 3a).

The cookie is bp_session=<id>.<sig>: the id is 32 random bytes as base64url, the
signature is HMAC-SHA256 with the session key over "bp-session/1|<id>|<admin_id>|<expires>",
as base64url. A session is valid only when BOTH hold:
- the signature is right (compared with hmac.compare_digest), so nothing is looked up
  for a value this app did not sign; and
- the id is in this process's table, with that admin and that expiry, so a sign-out
  really ends the session, and the session key alone (a leaked secret file) signs
  nothing the table accepts.

The table is never written to disk: a restart of the home app signs everyone out (D9),
and there is no file of live credentials to steal. It holds at most 16 sessions; a
17th sign-in drops the oldest. The expiry is absolute, 12 hours from sign-in,
checked on every use against the time the caller passes; using a session does not
extend it. A session also names its admin: when that is not the id of the current admin
record (the record was reset and setup run again), it is invalid.

Cookie attributes: HttpOnly; SameSite=Strict; Path=/; Max-Age=43200. No Domain, so the
browser sends the cookie to this host only. See COOKIE_SECURE for Secure.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import threading

COOKIE_NAME = "bp_session"
LIFETIME = 43200  # seconds: 12 hours from sign-in
MAX_SESSIONS = 16
ID_BYTES = 32
MIN_KEY_BYTES = 32
# Secure is never set in release one, and this is a constant in code, never a setting
# (D8): the stack serves plain HTTP on 127.0.0.1 only, and Secure is for cookies that
# travel over HTTPS; remote access over TLS (plan Task 3.7) is out of the release.
# Whoever adds TLS changes this line and its test together.
COOKIE_SECURE = False
_ATTRIBUTES = "HttpOnly; SameSite=Strict; Path=/" + ("; Secure" if COOKIE_SECURE else "")

_PART = r"[A-Za-z0-9_-]{43}"  # 32 bytes as base64url without padding
_VALUE = re.compile(rf"({_PART})\.({_PART})")
_ADMIN_ID = re.compile(r"[A-Za-z0-9_-]{22}")
# What is signed for an id the table does not hold, so that the same work is done for a
# known and an unknown id. No admin id is empty, so no real signature equals this one.
_NOBODY = ("", 0)


def set_cookie(value: str) -> str:
    """The Set-Cookie header value that gives the browser the session ``value``."""
    if type(value) is not str or not _VALUE.fullmatch(value):
        raise ValueError("not a session cookie value")
    return f"{COOKIE_NAME}={value}; {_ATTRIBUTES}; Max-Age={LIFETIME}"


def clear_cookie() -> str:
    """The Set-Cookie header value that makes the browser drop the session (sign-out)."""
    return f"{COOKIE_NAME}=; {_ATTRIBUTES}; Max-Age=0"


class Sessions:
    """The sessions of this process. Every time is an argument, seconds since 1970."""

    def __init__(self, key: bytes):
        if type(key) is not bytes or len(key) < MIN_KEY_BYTES:
            raise ValueError("the session key must be at least 32 bytes")
        self._key = key
        # id -> (admin_id, expires), oldest sign-in first (a dict keeps insertion order).
        self._table: dict[str, tuple[str, int]] = {}
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._table)

    def _sign(self, session_id: str, admin_id: str, expires: int) -> str:
        text = f"bp-session/1|{session_id}|{admin_id}|{expires}".encode("ascii")
        digest = hmac.new(self._key, text, hashlib.sha256).digest()
        return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")

    def _known(self, value: object) -> str | None:
        """The id in the cookie ``value`` when its signature is right and the table holds
        it; None otherwise."""
        match = _VALUE.fullmatch(value) if type(value) is str else None
        if match is None:
            return None
        session_id, signature = match.groups()
        entry = self._table.get(session_id)
        right = hmac.compare_digest(self._sign(session_id, *(entry or _NOBODY)), signature)
        return session_id if entry is not None and right else None

    def issue(self, admin_id: str, now: float) -> str:
        """Start a session for ``admin_id`` at ``now``; returns the cookie value."""
        if type(admin_id) is not str or not _ADMIN_ID.fullmatch(admin_id):
            raise ValueError("not an admin id")
        with self._lock:
            # The first entry is the oldest sign-in and, with one lifetime for all, the
            # first to expire: dropping it never keeps a dead session over a live one.
            while len(self._table) >= MAX_SESSIONS:
                del self._table[next(iter(self._table))]
            session_id = secrets.token_urlsafe(ID_BYTES)
            expires = int(now) + LIFETIME
            self._table[session_id] = (admin_id, expires)
            return f"{session_id}.{self._sign(session_id, admin_id, expires)}"

    def check(self, value: object, admin_id: str | None, now: float) -> str | None:
        """The session id when the cookie ``value`` is a live session of the admin
        ``admin_id`` (the current record's id; None when there is no record) at ``now``;
        None otherwise. The id is what a signed-in form's CSRF token is bound to."""
        with self._lock:
            session_id = self._known(value)
            if session_id is None:
                return None
            owner, expires = self._table[session_id]
            if now >= expires:
                del self._table[session_id]
                return None
            if admin_id is None or owner != admin_id:
                return None
            return session_id

    def end(self, value: object) -> None:
        """Sign out: forget the session of the cookie ``value``. A value whose signature
        is wrong ends nothing."""
        with self._lock:
            session_id = self._known(value)
            if session_id is not None:
                del self._table[session_id]
