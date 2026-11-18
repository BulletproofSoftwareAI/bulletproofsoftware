"""The admin's second factor: time-based one-time codes, RFC 6238 (Milestone 3 spec 2.3).

Standard library only (open call 11a: about thirty lines, pinned to the RFC's own test
vectors, instead of one more locked package). The settings are the ones every
authenticator app defaults to and the admin record fixes: HMAC-SHA1, 6 digits, a 30
second step.

- The key is 20 random bytes, shown to the admin once as base32 without padding and as
  an otpauth:// address (the setup page's QR code).
- A code is accepted for the current step, the one before and the one after (about
  30 seconds either way; the container uses the host's clock). All three are computed and
  compared on every call with hmac.compare_digest, whatever the input, so the time a
  check takes does not say which step matched or how much of a code was right.
- A code works once. The last accepted step is kept in the data directory
  (totp-last-step, through store.py); a code is accepted only for a later step, so the
  same code again, or an earlier code that is still in the window, is refused. The new
  step is written before success is returned, and when it cannot be written, or the
  stored step cannot be read, the answer is no: a sign-in must never succeed on a code
  whose use was not recorded. At sign-in the step is written only while the admin record
  the code was checked for is still the one in the directory (commit).

Every time is an argument (seconds since 1970), never read here. No message holds a key
or a code.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import threading

from . import store as store_module
from .store import Store, StoreError

ALGORITHM = store_module.TOTP_ALGORITHM
DIGITS = store_module.TOTP_DIGITS
PERIOD = store_module.TOTP_PERIOD
WINDOW = 1  # steps accepted on each side of the current one
SECRET_BYTES = 20
ISSUER = "BPS.ai"
ACCOUNT = "admin"
LAST_STEP_FILE = "totp-last-step"

_SECRET = re.compile(r"[A-Z2-7]{32}")
_CODE = re.compile(r"[0-9]{6}")
_LAST_STEP = re.compile(rb"[0-9]{1,15}\n")
# One read-compare-write of the last step at a time, so two requests carrying the same
# code cannot both find it unused.
_LOCK = threading.Lock()


def new_secret() -> str:
    """A new key: 20 random bytes as 32 base32 characters (20 bytes need no padding)."""
    return base64.b32encode(secrets.token_bytes(SECRET_BYTES)).decode("ascii")


def _key(secret: str) -> bytes:
    if type(secret) is not str or not _SECRET.fullmatch(secret):
        raise ValueError("not a TOTP key of 32 base32 characters")
    return base64.b32decode(secret)


def uri(secret: str) -> str:
    """The address an authenticator app reads from the QR code (spec 2.3, to the letter)."""
    _key(secret)
    return (f"otpauth://totp/{ISSUER}:{ACCOUNT}?secret={secret}&issuer={ISSUER}"
            f"&algorithm={ALGORITHM}&digits={DIGITS}&period={PERIOD}")


def step_at(now: float) -> int:
    """The RFC 6238 time step that holds the time ``now``."""
    return int(now // PERIOD)


def _hotp(key: bytes, step: int) -> str:
    """RFC 4226: HMAC-SHA1 over the 8-byte big-endian counter, dynamic truncation."""
    digest = hmac.new(key, step.to_bytes(8, "big"), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = int.from_bytes(digest[offset:offset + 4], "big") & 0x7FFFFFFF
    return f"{number % 10 ** DIGITS:0{DIGITS}d}"


def code(secret: str, step: int) -> str:
    """The 6-digit code of ``secret`` for one time step."""
    return _hotp(_key(secret), step)


def clean(text: object) -> str | None:
    """The code a person typed, without its spaces ("123 456" is how apps show one);
    None unless what is left is exactly six ASCII digits."""
    if type(text) is not str:
        return None
    text = text.replace(" ", "")
    return text if _CODE.fullmatch(text) else None


def match(secret: str, text: object, now: float) -> int | None:
    """The step in the window around ``now`` whose code is ``text``, or None. Reads and
    writes nothing: whether the step was already used is commit's question."""
    key = _key(secret)
    typed = clean(text) or ""  # never equal to a code, and still compared three times
    current = step_at(now)
    found = None
    for step in range(current - WINDOW, current + WINDOW + 1):
        if step < 0:
            continue
        if hmac.compare_digest(_hotp(key, step), typed):
            found = step
    return found


def last_step(store: Store) -> int:
    """The last accepted step; -1 when none was. StoreError when the file is refused by
    the reader or is not one decimal number."""
    data = store.read(LAST_STEP_FILE)
    if data is None:
        return -1
    if not _LAST_STEP.fullmatch(data):
        raise StoreError(f"{LAST_STEP_FILE} is not one decimal number")
    return int(data)


def record_step(store: Store, step: int) -> None:
    """Record ``step`` as used, whatever was recorded before (setup: a new key starts a
    new history). StoreError when it cannot be written."""
    with _LOCK:
        store.write(LAST_STEP_FILE, f"{step}\n".encode("ascii"))


def commit(store: Store, step: int, admin_id: str | None = None) -> bool:
    """Use up ``step``: True only when it is later than the last accepted step and has
    been written as the new one. Any failure to read or write is a refusal.

    ``admin_id`` is the admin the code was checked for, and sign-in always passes it: the
    step file is one per data directory, not one per admin record, so the record is read
    again here, under the lock, and the step is written only while the record with that
    id is the one there. No record, another admin's, or one that cannot be read: a
    refusal, and nothing is written. Reading it under this lock is what makes the check
    hold against a new setup in this process: setup writes its own step with record_step,
    under the same lock and only after its record is published, so a step written here
    for the old record is written before the new record's first step, which replaces it,
    and never after it. The reset command is another process and no lock here holds it
    back: a reset that lands between this read and the write leaves the removed admin's
    step in the directory until the next setup replaces it (SECURITY.md)."""
    with _LOCK:
        try:
            if admin_id is not None:
                record = store.read_admin()
                if record is None or record.admin_id != admin_id:
                    return False
            if step <= last_step(store):
                return False
            store.write(LAST_STEP_FILE, f"{step}\n".encode("ascii"))
        except StoreError:
            return False
    return True


def accept(store: Store, secret: str, text: object, now: float) -> bool:
    """True when ``text`` is a code of ``secret`` in the window around ``now`` that was
    not used before; it is used up before True is returned."""
    step = match(secret, text, now)
    return step is not None and commit(store, step)
