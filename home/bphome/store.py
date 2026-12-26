"""The home app's data directory, /data/bphome (Milestone 3 spec 2.3, slice S2).

The directory is the bphome-data volume: owned by the home app's uid, mode 0700, and
written by nothing else. It holds the admin record and the small files sign-in needs
(the last accepted TOTP step, the failed sign-in counter, the audit log). This module is
the only code that touches it, so the rules live in one place:

- Reading goes through secretfile.read, the stack's one secret reader: the path is walked
  from "/" without following a link, the file must be a regular file with no permission
  bit for others and no group write, and it is read through the descriptor that was
  checked, up to a size cap. An absent file reads as None; a refused one is a StoreError.
- Writing is atomic and private. The content goes into a temp file in the same directory,
  named .<name>.<16 base64url characters>, created exclusively; its mode is set before
  any content goes in; it is synced, then renamed over the name, then the directory is
  synced. A reader sees the old file or the new one, never half of either, and a crash
  cannot empty a file. A temp file a killed write leaves behind is removed by sweep(),
  which the app calls once at start, before anything else writes here.
- Three subdirectories. prd/ and design/ (0700) hold the documents of the PRD page and the
  Design page (prd.py, design.py).
  judge/ (0750; Marc's ruling, 2026-11-20) holds the setup form's choice of
  validation-gate's judge model, judge/model.json (0640), which the terminal's container
  reads through the home app's group from its read-only mount of that subdirectory alone
  (compose.yaml, bphome-data subpath judge). directory() makes it (or opens it without
  following a link) and gives a Store of it, with every rule above (setupform.py removes
  the choice, as admin.py removes reset's files: no call here deletes a file).
- The admin record, admin.json (schema bp-admin/1, mode 0400), is the commit point of
  setup (spec 2.2): setup is complete exactly when it exists. It is published once, with
  os.link from a temp file, which fails when the name exists, whatever holds it. Nothing
  here renames over it, truncates it, appends to it or deletes it; there is no call that
  could. A record that is present but cannot be read or does not parse is CorruptRecord,
  never "absent": a damaged record must close setup and sign-in, not reopen setup
  (open call 8: only the documented reset command removes the file, in admin.py).

The TOTP key sits in the record in plain text (open call 13a): the file is readable by
this uid alone, and a key to encrypt it with would sit on the same host. No error here
quotes a file's content.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import re
import secrets
import stat
import threading
from pathlib import Path

from . import secretfile

DATA_DIR = "/data/bphome"
MAX_BYTES = 8192
PRIVATE = 0o600

ADMIN_FILE = "admin.json"
ADMIN_MODE = 0o400
ADMIN_SCHEMA = "bp-admin/1"
# The record's fixed TOTP settings (spec 2.3). totp.py computes codes with these.
TOTP_ALGORITHM = "SHA1"
TOTP_DIGITS = 6
TOTP_PERIOD = 30

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_TEMP = re.compile(r"\.[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.[A-Za-z0-9_-]{16}")
# 16 random bytes as base64url without padding.
_ADMIN_ID = re.compile(r"[A-Za-z0-9_-]{22}")
_CREATED = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
# An argon2id string with a 16-byte salt and a 32-byte hash (spec 2.3), as argon2-cffi
# writes it. The costs are checked by the code that verifies, not here.
_ARGON2ID = re.compile(r"\$argon2id\$v=19\$m=[1-9][0-9]{0,9},t=[1-9][0-9]{0,9},p=[1-9][0-9]{0,9}"
                       r"\$[A-Za-z0-9+/]{22}\$[A-Za-z0-9+/]{43}")
# 20 random bytes as base32 without padding.
_TOTP_SECRET = re.compile(r"[A-Z2-7]{32}")
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)


class StoreError(Exception):
    """The data directory refused a read or a write. The reason names the file, never
    its content."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class AlreadySetUp(StoreError):
    """admin.json exists: setup has been completed, or something else holds the name."""


class CorruptRecord(StoreError):
    """admin.json is present but cannot be read or is not a bp-admin/1 record."""


@dataclasses.dataclass(frozen=True)
class AdminRecord:
    """The one admin (bp-admin/1). The hash and the TOTP key are left out of repr, so a
    record that reaches a log line or a traceback shows neither."""

    admin_id: str
    created: str
    password_hash: str = dataclasses.field(repr=False)
    totp_secret: str = dataclasses.field(repr=False)

    def to_json(self) -> bytes:
        doc = {"schema": ADMIN_SCHEMA, "admin_id": self.admin_id, "created": self.created,
               "password": self.password_hash,
               "totp": {"secret": self.totp_secret, "algorithm": TOTP_ALGORITHM,
                        "digits": TOTP_DIGITS, "period": TOTP_PERIOD}}
        return json.dumps(doc, separators=(",", ":")).encode("ascii") + b"\n"


def _corrupt(why: str) -> CorruptRecord:
    return CorruptRecord(f"the admin record cannot be read: {why}")


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """json's default keeps the last of two equal keys; a record that says two things is
    refused instead."""
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def _text(doc: dict[str, object], key: str, shape: re.Pattern[str], where: str) -> str:
    value = doc[key]
    if type(value) is not str or not shape.fullmatch(value):
        raise _corrupt(f"{where} is malformed")
    return value


def parse_admin(data: bytes) -> AdminRecord:
    """The record in ``data``; CorruptRecord unless every field is present, of the right
    type and shape, and nothing else is there."""
    try:
        doc = json.loads(data.decode("ascii"), object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError):  # UnicodeDecodeError is a ValueError
        raise _corrupt("not a JSON object of ASCII text with each field once") from None
    if type(doc) is not dict or set(doc) != {"schema", "admin_id", "created", "password", "totp"}:
        raise _corrupt("not an object with exactly the bp-admin/1 fields")
    if type(doc["schema"]) is not str or doc["schema"] != ADMIN_SCHEMA:
        raise _corrupt(f"the schema is not {ADMIN_SCHEMA}")
    admin_id = _text(doc, "admin_id", _ADMIN_ID, "admin_id")
    created = _text(doc, "created", _CREATED, "created")
    try:
        dt.datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise _corrupt("created is not a time") from None
    password_hash = _text(doc, "password", _ARGON2ID, "password")
    totp = doc["totp"]
    if type(totp) is not dict or set(totp) != {"secret", "algorithm", "digits", "period"}:
        raise _corrupt("totp is not an object with exactly its four fields")
    secret = _text(totp, "secret", _TOTP_SECRET, "totp.secret")
    # type() and not isinstance(): True == 1 and 6.0 == 6 in Python, and neither is the record.
    if type(totp["algorithm"]) is not str or totp["algorithm"] != TOTP_ALGORITHM \
            or type(totp["digits"]) is not int or totp["digits"] != TOTP_DIGITS \
            or type(totp["period"]) is not int or totp["period"] != TOTP_PERIOD:
        raise _corrupt(f"totp is not {TOTP_ALGORITHM}, {TOTP_DIGITS} digits, "
                       f"{TOTP_PERIOD} seconds")
    return AdminRecord(admin_id=admin_id, created=created, password_hash=password_hash,
                       totp_secret=secret)


def _why(exc: OSError) -> str:
    return exc.strerror or exc.__class__.__name__


class Store:
    """The files of one data directory. One Store per process: sweep() removes every temp
    file, so it must run before any write, not beside one."""

    def __init__(self, root: str | os.PathLike = DATA_DIR):
        self.root = Path(root)
        self._append_lock = threading.Lock()

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _check_name(name: str, written: bool = False) -> None:
        if type(name) is not str or not _NAME.fullmatch(name):
            raise StoreError("not a plain file name in the data directory")
        if written and name == ADMIN_FILE:
            raise StoreError(f"{ADMIN_FILE} is written once, by publish_admin only")

    def _open_dir(self) -> int:
        """A descriptor for the data directory, reached from / without following a link
        (the reader's walk); every write below names its files relative to it."""
        try:
            secretfile.check_directory(self.root, "the data directory")
            return os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | _CLOEXEC)
        except secretfile.SecretFileError as exc:
            raise StoreError(exc.reason) from None
        except OSError as exc:
            raise StoreError(f"cannot open the data directory: {_why(exc)}") from None

    @staticmethod
    def _temp(dfd: int, name: str, data: bytes, mode: int) -> str:
        """Write ``data`` to a new temp file for ``name`` and sync it; returns its name."""
        temp = f".{name}.{secrets.token_urlsafe(12)}"
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | _CLOEXEC,
                     mode, dir_fd=dfd)
        try:
            os.fchmod(fd, mode)  # exactly this mode whatever the umask, before any content
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        except BaseException:
            os.close(fd)
            Store._discard(dfd, temp)
            raise
        os.close(fd)
        return temp

    @staticmethod
    def _discard(dfd: int, temp: str) -> None:
        try:
            os.unlink(temp, dir_fd=dfd)
        except OSError:
            pass  # sweep() removes it at the next start

    # ------------------------------------------------------------------ files

    def read(self, name: str, max_bytes: int = MAX_BYTES) -> bytes | None:
        """The bytes of ``name``; None when it is absent; StoreError when the reader's
        rule refuses it (a link, not a regular file, a loose mode, too large)."""
        self._check_name(name)
        try:
            return secretfile.read(self.root / name, name, max_bytes)
        except secretfile.SecretFileError as exc:
            if exc.code == secretfile.ABSENT:
                return None
            raise StoreError(exc.reason) from None

    def write(self, name: str, data: bytes, mode: int = PRIVATE) -> None:
        """Replace ``name`` with ``data``, atomically. Whatever held the name, a link
        included, is replaced, never written through."""
        self._check_name(name, written=True)
        dfd = self._open_dir()
        try:
            temp = self._temp(dfd, name, data, mode)
            try:
                os.rename(temp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
            except BaseException:
                self._discard(dfd, temp)
                raise
            os.fsync(dfd)
        except OSError as exc:
            raise StoreError(f"cannot write {name}: {_why(exc)}") from None
        finally:
            os.close(dfd)

    def append(self, name: str, data: bytes, rotate_bytes: int) -> None:
        """Add ``data`` to the end of ``name`` (made 0600 when absent) and sync it. When
        the file would grow past ``rotate_bytes`` it first becomes ``<name>.1``, replacing
        the one before: one old generation is kept."""
        self._check_name(name, written=True)
        self._check_name(f"{name}.1", written=True)
        with self._append_lock:
            dfd = self._open_dir()
            try:
                fd = self._open_append(dfd, name)
                try:
                    size = os.fstat(fd).st_size
                    if size and size + len(data) > rotate_bytes:
                        os.close(fd)
                        fd = -1
                        os.rename(name, f"{name}.1", src_dir_fd=dfd, dst_dir_fd=dfd)
                        fd = self._open_append(dfd, name)
                    view = memoryview(data)
                    while view:
                        view = view[os.write(fd, view):]
                    os.fsync(fd)
                finally:
                    if fd >= 0:
                        os.close(fd)
            except OSError as exc:
                raise StoreError(f"cannot append to {name}: {_why(exc)}") from None
            finally:
                os.close(dfd)

    @staticmethod
    def _open_append(dfd: int, name: str) -> int:
        """``name`` open for appending: an existing file must keep the reader's rule (a
        regular file, no link, no loose mode); an absent one is made 0600."""
        flags = os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK | _CLOEXEC
        try:
            fd = os.open(name, flags, dir_fd=dfd)
        except FileNotFoundError:
            fd = os.open(name, flags | os.O_CREAT | os.O_EXCL, PRIVATE, dir_fd=dfd)
            try:
                os.fchmod(fd, PRIVATE)
                os.fsync(dfd)
            except BaseException:
                os.close(fd)
                raise
            return fd
        info = os.fstat(fd)
        problem = None if stat.S_ISREG(info.st_mode) else "is not a regular file"
        problem = problem or secretfile.mode_problem(info.st_mode)
        if problem:
            os.close(fd)
            raise StoreError(f"{name} {problem}; refused")
        return fd

    def directory(self, name: str, mode: int) -> Store:
        """The Store of the subdirectory ``name`` of this one: made with exactly ``mode`` when
        it is absent, opened without following a link either way (a link or a file there is a
        StoreError). Its files keep every rule of this module."""
        self._check_name(name, written=True)
        dfd = self._open_dir()
        try:
            try:
                os.mkdir(name, mode, dir_fd=dfd)
                made = True
            except FileExistsError:
                made = False
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | _CLOEXEC,
                         dir_fd=dfd)
            try:
                if made:
                    os.fchmod(fd, mode)  # exactly this mode whatever the umask
                    os.fsync(dfd)
            finally:
                os.close(fd)
        except OSError as exc:
            raise StoreError(f"cannot open the directory {name}: {_why(exc)}") from None
        finally:
            os.close(dfd)
        return Store(self.root / name)

    def sweep(self) -> list[str]:
        """Remove the temp files a killed write left behind; returns their names. Only
        regular files named like this module's temp files go; nothing else is touched."""
        dfd = self._open_dir()
        removed = []
        try:
            for name in sorted(os.listdir(dfd)):
                if not _TEMP.fullmatch(name):
                    continue
                try:
                    if stat.S_ISREG(os.stat(name, dir_fd=dfd, follow_symlinks=False).st_mode):
                        os.unlink(name, dir_fd=dfd)
                        removed.append(name)
                except FileNotFoundError:
                    continue
            if removed:
                os.fsync(dfd)
        except OSError as exc:
            raise StoreError(f"cannot sweep the data directory: {_why(exc)}") from None
        finally:
            os.close(dfd)
        return removed

    # ------------------------------------------------------------------ the admin record

    def publish_admin(self, record: AdminRecord) -> None:
        """Write ``record`` as admin.json, once. AlreadySetUp when the name exists; the
        existing file is not touched. os.link is the commit: it is atomic and refuses an
        existing name, so of two setups finishing together exactly one wins."""
        data = record.to_json()
        if parse_admin(data) != record:  # never publish what read_admin would refuse
            raise _corrupt("the record does not read back as written")
        dfd = self._open_dir()
        try:
            temp = self._temp(dfd, ADMIN_FILE, data, ADMIN_MODE)
            try:
                os.link(temp, ADMIN_FILE, src_dir_fd=dfd, dst_dir_fd=dfd)
            except FileExistsError:
                raise AlreadySetUp("the admin record already exists") from None
            finally:
                self._discard(dfd, temp)
            os.fsync(dfd)
        except OSError as exc:
            raise StoreError(f"cannot write {ADMIN_FILE}: {_why(exc)}") from None
        finally:
            os.close(dfd)

    def read_admin(self) -> AdminRecord | None:
        """The admin record; None when there is none (setup is open); CorruptRecord when
        the file is there but refused by the reader or not a bp-admin/1 record."""
        try:
            data = self.read(ADMIN_FILE)
        except StoreError as exc:
            raise _corrupt(exc.reason) from None
        if data is None:
            return None
        return parse_admin(data)
