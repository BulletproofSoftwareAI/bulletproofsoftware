"""The admin's password and sign-in (Milestone 3 spec 2.3 and 2.4, Task 3.2, slice S2).

Library code: nothing here is a route. There is one admin, and two things prove it is
them: a password (argon2id) and a time-based code (totp.py).

Setup is two calls, because a code must be confirmed before anything is stored (D5; the
plan's create_admin, split):
- begin_enrollment(password) checks the password, hashes it and makes the TOTP key. It
  writes nothing: a setup that is abandoned or killed leaves no admin behind.
- finish_enrollment(enrollment, code, now) checks one code against that key, publishes
  the admin record (store.publish_admin: once, by link; AlreadySetUp when a record is
  there) and records the code's step as used, so the setup code cannot sign in again.
  When the step cannot be written after the record was published it raises
  StepNotRecorded, and the method's own text says what is refused then and what is not.

verify(password, code, now) is the sign-in check. It ALWAYS runs one argon2
verification and one TOTP comparison, whatever is wrong: a wrong password, a wrong or
malformed code, both, a password that could never be stored. So the time an answer takes
does not say which of the two failed. With no admin record (or one that cannot be read)
it still spends a verification, against a stand-in hash made once at start with the same
costs, and answers False. The last used step is read on every call too. The code's step
is used up only when everything else is right, and when it cannot be recorded the answer
is False. verify_admin is the same check and names who passed it: the admin id of the
record the password and the code were checked against. The step is used up only while
that record is still the one in the directory (totp.commit reads it again under the lock
that writes the step), so a record that was reset or replaced during the check signs
nobody in, and a session is issued for that id and no other (app.py).

argon2id through argon2-cffi, at the RFC 9106 second profile: 3 passes, 64 MiB, 4 lanes,
a 32-byte hash and a 16-byte salt. The costs are constants in this file; no setting or
environment variable changes them (tests pass a cheaper hasher to the constructor). One
hash at a time, behind a lock, so parallel sign-ins cannot use more than 64 MiB.

The password is NFC-normalised, so a letter typed with a combining accent is the same
password as its composed form, and is 12 to 1024 characters long. It must not be a known
default: equal to a line of the placeholder list the caller passes in (the image's
placeholders.txt), ignoring case and surrounding blanks, the rule of images/init's
lib/secret (open call 15a). Blank lines and # lines of the list are not placeholders.

sign_in is the order a route follows: a locked address is answered before any hash and a
failure is counted, each with its audit line. A right password and code are ended by the
route, which looks at the record once more: accept_sign_in (the count is cleared, login-ok) where
it issues the session, refuse_sign_in (a counted failure, like any other) when it issues none.

Every refusal is its own exception with a fixed sentence. No message, repr or log line
here holds a password, a code, the TOTP key or a hash; argon2's own errors are not
passed on.
"""

from __future__ import annotations

import dataclasses
import secrets
import threading
import time
import unicodedata
from collections.abc import Iterable

import argon2
from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error

from . import audit, totp
from .audit import Audit
from .ratelimit import RateLimit
from .store import AdminRecord, Store, StoreError

MIN_PASSWORD = 12
MAX_PASSWORD = 1024
TIME_COST = 3
MEMORY_COST = 65536  # KiB: 64 MiB
PARALLELISM = 4
HASH_LEN = 32
SALT_LEN = 16
ADMIN_ID_BYTES = 16
# The key the code is compared against when there is no admin: twenty zero bytes. No
# code "matches" it for anyone, since without a record the answer is already no.
_NO_SECRET = "A" * 32


class PasswordError(ValueError):
    """A password that setup refuses. ``message`` is the sentence for the form."""

    message = "The password cannot be used."

    def __init__(self) -> None:
        super().__init__(self.message)


class PasswordTooShort(PasswordError):
    message = "The password needs at least 12 characters."


class PasswordTooLong(PasswordError):
    message = "The password is longer than 1024 characters."


class PasswordIsPlaceholder(PasswordError):
    message = "That password is a known default. Choose another."


class PasswordNotText(PasswordError):
    message = "The password holds characters that cannot be used."


class WrongCode(Exception):
    """The code typed at setup is not one of the new key's codes for this time."""

    message = "That code is not right. Check the time on your phone and try again."

    def __init__(self) -> None:
        super().__init__(self.message)


class StepNotRecorded(StoreError):
    """The admin record was published, and the step of the code that confirmed it could
    not be written afterwards. Setup is complete; see Auth.finish_enrollment."""


class HashFailed(Exception):
    """argon2 could not hash (out of memory, as a rule). Its own text is not kept."""

    def __init__(self) -> None:
        super().__init__("the password could not be hashed")


@dataclasses.dataclass(frozen=True)
class Enrollment:
    """A setup in progress, in memory only: the hash and the key the admin record will
    hold once a code is confirmed. Neither is shown by repr."""

    password_hash: str = dataclasses.field(repr=False)
    totp_secret: str = dataclasses.field(repr=False)

    @property
    def uri(self) -> str:
        """The otpauth address for the setup page's QR code."""
        return totp.uri(self.totp_secret)


@dataclasses.dataclass(frozen=True)
class SignIn:
    """The outcome of one sign-in attempt. ``retry_after`` is above 0 only when the
    address was locked: seconds until it may try again; nothing was checked."""

    ok: bool
    retry_after: int = 0
    # The admin whose password and code were right; None unless ``ok``. A session is
    # issued for this id only.
    admin_id: str | None = None


def production_hasher() -> PasswordHasher:
    return PasswordHasher(time_cost=TIME_COST, memory_cost=MEMORY_COST, parallelism=PARALLELISM,
                          hash_len=HASH_LEN, salt_len=SALT_LEN, type=argon2.Type.ID)


def _normalise(password: object) -> str | None:
    """The password in NFC; None when it is not text that can be hashed."""
    if type(password) is not str:
        return None
    text = unicodedata.normalize("NFC", password)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:  # a lone surrogate
        return None
    return text


class Auth:
    """The admin of one data directory. ``placeholders`` is the lines of the placeholder
    list. ``hasher`` exists for tests; its default is the production one."""

    def __init__(self, store: Store, placeholders: Iterable[str] = (),
                 hasher: PasswordHasher | None = None):
        self.store = store
        self._hasher = production_hasher() if hasher is None else hasher
        # Normalised as the password is, so the two are compared in one form.
        self._placeholders = frozenset(
            unicodedata.normalize("NFC", line).strip().lower() for line in placeholders
            if line.strip() and not line.strip().startswith("#"))
        self._hash_lock = threading.Lock()
        # The step of a setup code whose use could not be written (finish_enrollment);
        # -1, totp.last_step's "none", when there is no such step.
        self._unrecorded_step = -1
        # What verify checks against when there is no admin: the hash of a random value
        # nobody knows, made with the same hasher so it costs what a real one costs.
        self._stand_in = self._hash(secrets.token_urlsafe(32))

    def _hash(self, text: str) -> str:
        with self._hash_lock:
            try:
                return self._hasher.hash(text)
            except Argon2Error:
                raise HashFailed() from None

    def _matches(self, password_hash: str, text: str) -> bool:
        with self._hash_lock:
            try:
                return bool(self._hasher.verify(password_hash, text))
            except (Argon2Error, ValueError):  # a mismatch, or a hash argon2 cannot read
                return False

    def check_password(self, password: object) -> str:
        """``password`` in the form it is hashed in (NFC), when setup may use it. Raises
        the PasswordError that fits; the checks run in the order the form names them.
        Nothing is hashed: the setup form asks this before it spends anything else."""
        text = _normalise(password)
        if text is None:
            raise PasswordNotText()
        if len(text) < MIN_PASSWORD:
            raise PasswordTooShort()
        if len(text) > MAX_PASSWORD:
            raise PasswordTooLong()
        if text.strip().lower() in self._placeholders:
            raise PasswordIsPlaceholder()
        return text

    def begin_enrollment(self, password: str) -> Enrollment:
        """Check and hash ``password`` and make a TOTP key. Nothing is written. Raises
        the PasswordError that fits (check_password)."""
        text = self.check_password(password)
        return Enrollment(password_hash=self._hash(text), totp_secret=totp.new_secret())

    def finish_enrollment(self, enrollment: Enrollment, code: object, now: float) -> AdminRecord:
        """Confirm ``code`` against the enrollment's key and publish the admin record.
        WrongCode when the code is not right (nothing is written); AlreadySetUp when a
        record exists (it is not touched); StoreError when the data directory fails. The
        code's step is recorded after the record is published: before it, a setup that
        loses the race would overwrite the step of the admin that won.

        StepNotRecorded when the record was published and the step then could not be
        written. The admin exists; the caller must not report a setup that failed. This
        object then remembers the step, and verify refuses the setup code and every
        earlier one for as long as this process lives, until a later code records a step
        of its own. What remains possible: nothing on disk says the setup code was used,
        so if the process ends first (or was killed between the two writes, which raises
        nothing), the next process accepts that one code once more at sign-in. That
        needs the admin's password as well, and it ends with the code's own window (one
        step after the code's 30 seconds, so within 60 seconds of them) or with the
        first accepted sign-in, which records a step. Closing it needs the step inside
        the admin record, which is a new record format."""
        step = totp.match(enrollment.totp_secret, code, now)
        if step is None:
            raise WrongCode()
        record = AdminRecord(
            admin_id=secrets.token_urlsafe(ADMIN_ID_BYTES),
            created=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
            password_hash=enrollment.password_hash, totp_secret=enrollment.totp_secret)
        self.store.publish_admin(record)
        try:
            totp.record_step(self.store, step)
        except StoreError as exc:
            self._unrecorded_step = step
            raise StepNotRecorded(exc.reason) from None
        return record

    def verify(self, password: object, code: object, now: float) -> bool:
        """True when ``password`` and ``code`` are the admin's at ``now`` and the code
        was not used before. Both checks run on every call (see the module's text)."""
        return self.verify_admin(password, code, now) is not None

    def verify_admin(self, password: object, code: object, now: float) -> str | None:
        """verify, naming who passed: the admin id of the record ``password`` and
        ``code`` were checked against, or None. The id is returned only when the code's
        step was used up while that record was still the one in the directory."""
        try:
            record = self.store.read_admin()
        except StoreError:  # a record that cannot be read signs nobody in
            record = None
        text = _normalise(password)
        if text is not None and len(text) > MAX_PASSWORD:
            text = None  # never stored, so never right; and not worth hashing at length
        right_password = self._matches(record.password_hash if record else self._stand_in,
                                       text if text is not None else "")
        step = totp.match(record.totp_secret if record else _NO_SECRET, code, now)
        # Read on every call, like the two checks above: whether a code was already used
        # must not show, by the time of a file read, that the password was right.
        try:
            last = totp.last_step(self.store)
        except StoreError:
            last = None
        if record is None or text is None or not right_password or step is None \
                or last is None or step <= max(last, self._unrecorded_step):
            return None
        # For this record only: commit reads the record again under the lock that writes
        # the step, and refuses when it is gone or is another admin's.
        return record.admin_id if totp.commit(self.store, step, record.admin_id) else None


def sign_in(auth: Auth, limiter: RateLimit, log: Audit, password: object, code: object,
            ip: object, now: float) -> SignIn:
    """One sign-in attempt from the address ``ip``, in the order spec 2.4 sets: while the
    address is locked nothing is hashed and the answer is no, even for the right
    password and code; otherwise verify decides, and a failure is counted and written
    here (refuse_sign_in).

    A right password and code are not a sign-in yet. The result then names the admin
    (``ok``, ``admin_id``) and nothing is counted, cleared or written: the caller looks
    at the admin record once more and ends the attempt itself, with ``accept_sign_in`` where
    it issues the session, or with ``refuse_sign_in`` when that record is no longer the
    current one. So login-ok is the line of an attempt that got a session, and of no
    other."""
    wait = limiter.locked(ip, now)
    if wait:
        log.write(audit.LOGIN_FAILED_RATE_LIMITED, ip, now)
        return SignIn(False, wait)
    admin_id = auth.verify_admin(password, code, now)
    if admin_id is not None:
        return SignIn(True, admin_id=admin_id)
    return refuse_sign_in(limiter, log, ip, now)


def accept_sign_in(limiter: RateLimit, log: Audit, ip: object, now: float) -> None:
    """The end of an attempt that signs in: the address's count is cleared and login-ok is
    written. The caller issues the session only after this returned (StoreError when the
    count or the line cannot be written: nobody is signed in)."""
    limiter.clear(ip, now)
    log.write(audit.LOGIN_OK, ip, now)


def refuse_sign_in(limiter: RateLimit, log: Audit, ip: object, now: float) -> SignIn:
    """The end of an attempt that signs nobody in, whatever was wrong: one failure counted
    for the address and the one audit line."""
    limiter.record_failure(ip, now)
    log.write(audit.LOGIN_FAILED_CREDENTIALS, ip, now)
    return SignIn(False)
