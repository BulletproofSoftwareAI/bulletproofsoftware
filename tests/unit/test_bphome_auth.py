"""Offline tests for the home app's sign-in core (Milestone 3 spec, slice S2).

The modules under test are library code, not yet wired to a route: the data directory
(store.py) first, then the modules built on it. Every clock is an argument, so nothing here
patches time. No test needs a stack; tests/container pins the same rules through the pages
in a later slice.
"""

from __future__ import annotations

import ast
import base64
import datetime as dt
import hmac
import inspect
import io
import json
import os
import re
import secrets
import stat
import sys
import threading
import time
import unicodedata
from pathlib import Path

import argon2
import pytest
from argon2 import PasswordHasher
from argon2.exceptions import HashingError, InvalidHashError, VerificationError

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "home"))

from bphome import audit, auth, csrf, ratelimit, sessions  # noqa: E402
from bphome import store as store_module  # noqa: E402
from bphome import totp  # noqa: E402
from bphome.audit import Audit  # noqa: E402
from bphome.auth import Auth  # noqa: E402
from bphome.ratelimit import RateLimit  # noqa: E402
from bphome.sessions import Sessions  # noqa: E402
from bphome.store import AdminRecord, AlreadySetUp, CorruptRecord, Store, StoreError  # noqa: E402

NOW = 1_800_000_000.0
TEMP_NAME = re.compile(r"\.[A-Za-z0-9][A-Za-z0-9._-]*\.[A-Za-z0-9_-]{16}")
# Shaped like the real values and plainly not real: an argon2id string and a base32 key.
EXAMPLE_HASH = ("$argon2id$v=19$m=65536,t=3,p=4$" + "EXAMPLEsalt" * 2 + "$" + "EXAMPLEhash" * 3
                + "EXAMPLEha+")
EXAMPLE_KEY = "EXAMPLEKEYEXAMPLEKEYEXAMPLEKEY22"


def example_record(**changes) -> AdminRecord:
    fields = {"admin_id": "EXAMPLE-admin-id-22chr", "created": "2026-11-17T12:00:00Z",
              "password_hash": EXAMPLE_HASH, "totp_secret": EXAMPLE_KEY}
    fields.update(changes)
    return AdminRecord(**fields)


def example_document() -> dict:
    return {"schema": "bp-admin/1", "admin_id": "EXAMPLE-admin-id-22chr",
            "created": "2026-11-17T12:00:00Z", "password": EXAMPLE_HASH,
            "totp": {"secret": EXAMPLE_KEY, "algorithm": "SHA1", "digits": 6, "period": 30}}


@pytest.fixture
def data(tmp_path) -> Store:
    root = tmp_path / "bphome"
    root.mkdir(mode=0o700)
    return Store(root)


def mode_of(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def names(store: Store) -> list[str]:
    return sorted(os.listdir(store.root))


def put(store: Store, name: str, content: bytes, mode: int = 0o600) -> Path:
    """A file made behind the store's back, as a fault or another process would leave it."""
    path = Path(store.root) / name
    path.write_bytes(content)
    path.chmod(mode)
    return path


# ---------------------------------------------------------------- the data directory

def test_store_write_is_private_and_leaves_no_temp_file(data):
    path = Path(data.root) / "totp-last-step"
    for umask in (0, 0o377):  # the mode must not depend on the process's umask
        old = os.umask(umask)
        try:
            data.write("totp-last-step", b"60000000\n")
        finally:
            os.umask(old)
        assert path.read_bytes() == b"60000000\n"
        assert mode_of(path) == 0o600, oct(umask)
    data.write("totp-last-step", b"60000001\n")  # replaces, never appends
    assert path.read_bytes() == b"60000001\n"
    assert data.read("totp-last-step") == b"60000001\n"
    assert names(data) == ["totp-last-step"]


def test_store_sets_the_mode_before_any_content_and_syncs_file_and_directory(data, monkeypatch):
    seen = {"modes": [], "names": [], "synced": []}
    real_write, real_fsync = os.write, os.fsync

    def write(fd, content):
        info = os.fstat(fd)
        if stat.S_ISREG(info.st_mode) and bytes(content).startswith(b"private"):
            seen["modes"].append(stat.S_IMODE(info.st_mode))
            seen["names"].append(names(data))
        return real_write(fd, content)

    def fsync(fd):
        seen["synced"].append("dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
        return real_fsync(fd)

    monkeypatch.setattr(os, "write", write)
    monkeypatch.setattr(os, "fsync", fsync)
    old = os.umask(0)
    try:
        data.write("counter", b"private content")
    finally:
        os.umask(old)
    assert seen["modes"] == [0o600], "the file was not yet private when content went in"
    # The content goes into a temp file in the same directory; the name appears only after.
    (during,) = seen["names"]
    assert len(during) == 1 and TEMP_NAME.fullmatch(during[0]), during
    assert during[0].startswith(".counter.")
    assert seen["synced"] == ["file", "dir"]


def test_store_removes_its_temp_file_when_a_write_fails(data, monkeypatch):
    def fsync(fd):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(os, "fsync", fsync)
    with pytest.raises(StoreError) as caught:
        data.write("counter", b"value")
    assert "value" not in str(caught.value)
    monkeypatch.undo()
    assert names(data) == []
    assert data.read("counter") is None


def test_store_refuses_links_and_loose_modes(data, tmp_path):
    assert data.read("absent") is None
    put(data, "good", b"kept")
    assert data.read("good") == b"kept"
    for mode in (0o640, 0o440, 0o400):  # the secret reader's rule: the group may read
        put(data, "good", b"kept", mode)
        assert data.read("good") == b"kept"
        os.chmod(Path(data.root) / "good", 0o600)
    for mode in (0o604, 0o644, 0o602, 0o601, 0o620, 0o660, 0o666):
        put(data, "loose", b"value-in-a-loose-file", mode)
        with pytest.raises(StoreError) as caught:
            data.read("loose")
        assert "value-in-a-loose-file" not in str(caught.value)
    # A link, even to a good file, and even a dangling one, is refused, never followed.
    os.symlink(Path(data.root) / "good", Path(data.root) / "link")
    with pytest.raises(StoreError):
        data.read("link")
    os.symlink(tmp_path / "nowhere", Path(data.root) / "dangling")
    with pytest.raises(StoreError):
        data.read("dangling")
    (Path(data.root) / "folder").mkdir()
    with pytest.raises(StoreError):
        data.read("folder")
    os.mkfifo(Path(data.root) / "pipe", 0o600)
    with pytest.raises(StoreError):
        data.read("pipe")  # refused at once: the reader never waits on a FIFO
    put(data, "large", b"x" * 8193)
    with pytest.raises(StoreError):
        data.read("large")
    assert data.read("large", max_bytes=8193) == b"x" * 8193
    # A data directory reached through a link is refused for reads and for writes.
    os.symlink(data.root, tmp_path / "alias")
    linked = Store(tmp_path / "alias")
    with pytest.raises(StoreError):
        linked.read("good")
    with pytest.raises(StoreError):
        linked.write("new", b"value")
    # ... and so is one with a link higher up its path.
    os.symlink(tmp_path, tmp_path / "parent")
    below = Store(tmp_path / "parent" / "bphome")
    with pytest.raises(StoreError):
        below.read("good")
    for call in (lambda: below.write("new", b"value"), lambda: below.append("new", b"v\n", 64),
                 below.sweep, lambda: below.publish_admin(example_record())):
        with pytest.raises(StoreError) as caught:
            call()
        assert not isinstance(caught.value, AlreadySetUp)
    assert names(data) == ["dangling", "folder", "good", "large", "link", "loose", "pipe"]


def test_store_takes_only_plain_names(data, tmp_path):
    for name in ("", ".", "..", ".hidden", "a/b", "../escape", "/etc/passwd", "a\x00b", "x" * 65):
        with pytest.raises(StoreError):
            data.read(name)
        with pytest.raises(StoreError):
            data.write(name, b"value")
        with pytest.raises(StoreError):
            data.append(name, b"line\n", 1024)
    assert names(data) == []
    assert sorted(p.name for p in tmp_path.iterdir()) == ["bphome"]


def test_store_write_replaces_a_link_and_never_writes_through_it(data, tmp_path):
    target = tmp_path / "outside"
    target.write_bytes(b"untouched")
    os.symlink(target, Path(data.root) / "counter")
    data.write("counter", b"new")
    assert target.read_bytes() == b"untouched"
    assert not os.path.islink(Path(data.root) / "counter")
    assert data.read("counter") == b"new"


def test_store_sweeps_leftover_temp_files(data, tmp_path):
    put(data, "totp-last-step", b"1\n")
    put(data, "audit.log.1", b"old\n")
    leftovers = [".admin.json.AAAAAAAAAAAAAAAA", ".login-failures.json.b_-45678901234cd",
                 ".audit.log.1.0123456789abcdef"]
    for name in leftovers:
        put(data, name, b"half written")
    # Not ours: the wrong shape of name, a folder and a link are all left alone.
    put(data, ".admin.json.short", b"kept")
    put(data, ".admin.json.AAAAAAAAAAAAAAAAA", b"kept")  # 17 characters
    put(data, "admin.json.AAAAAAAAAAAAAAAA", b"kept")  # no leading dot
    (Path(data.root) / ".folder.AAAAAAAAAAAAAAAA").mkdir()
    outside = tmp_path / "outside"
    outside.write_bytes(b"untouched")
    os.symlink(outside, Path(data.root) / ".link.AAAAAAAAAAAAAAAA")
    assert data.sweep() == sorted(leftovers)
    assert names(data) == sorted([".admin.json.short", ".admin.json.AAAAAAAAAAAAAAAAA",
                                  "admin.json.AAAAAAAAAAAAAAAA", ".folder.AAAAAAAAAAAAAAAA",
                                  ".link.AAAAAAAAAAAAAAAA", "totp-last-step", "audit.log.1"])
    assert outside.read_bytes() == b"untouched"
    assert data.sweep() == []


def test_store_temp_names_match_the_sweep(data, monkeypatch):
    """A temp file left by a killed write is one the next start's sweep removes."""
    def killed(*args, **kwargs):
        raise KeyboardInterrupt  # stands for the process dying between the write and the rename

    monkeypatch.setattr(os, "rename", killed)
    monkeypatch.setattr(os, "unlink", lambda *a, **k: None)  # a killed process cleans nothing
    with pytest.raises(KeyboardInterrupt):
        data.write("counter", b"value")
    monkeypatch.undo()
    (left,) = names(data)
    assert TEMP_NAME.fullmatch(left) and left.startswith(".counter.")
    assert data.read("counter") is None
    assert data.sweep() == [left]
    assert names(data) == []


def test_store_append_is_private_and_rotates_once(data):
    log = Path(data.root) / "audit.log"
    for umask in (0, 0o377):  # the mode must not depend on the process's umask
        old = os.umask(umask)
        try:
            data.append("audit.log", b"a" * 99 + b"\n", 256)
        finally:
            os.umask(old)
        assert mode_of(log) == 0o600, oct(umask)
        if umask == 0:
            os.unlink(log)
    data.append("audit.log", b"b" * 99 + b"\n", 256)
    assert log.read_bytes() == b"a" * 99 + b"\n" + b"b" * 99 + b"\n"
    assert names(data) == ["audit.log"]
    data.append("audit.log", b"c" * 99 + b"\n", 256)  # 300 bytes would pass 256: rotate first
    assert log.read_bytes() == b"c" * 99 + b"\n"
    assert (Path(data.root) / "audit.log.1").read_bytes() == b"a" * 99 + b"\n" + b"b" * 99 + b"\n"
    assert mode_of(log) == 0o600 and mode_of(Path(data.root) / "audit.log.1") == 0o600
    data.append("audit.log", b"d" * 199 + b"\n", 256)  # one generation is kept, no more
    assert log.read_bytes() == b"d" * 199 + b"\n"
    assert (Path(data.root) / "audit.log.1").read_bytes() == b"c" * 99 + b"\n"
    assert names(data) == ["audit.log", "audit.log.1"]


def test_store_append_refuses_links_and_loose_modes(data, tmp_path):
    target = tmp_path / "outside"
    target.write_bytes(b"untouched")
    target.chmod(0o600)  # a file the mode rule would accept: only the link is wrong
    os.symlink(target, Path(data.root) / "audit.log")
    with pytest.raises(StoreError):
        data.append("audit.log", b"line\n", 1024)
    assert target.read_bytes() == b"untouched"
    os.unlink(Path(data.root) / "audit.log")
    put(data, "audit.log", b"", 0o644)
    with pytest.raises(StoreError):
        data.append("audit.log", b"line\n", 1024)
    assert (Path(data.root) / "audit.log").read_bytes() == b""


# ---------------------------------------------------------------- the admin record

def test_publish_admin_is_write_once(data):
    assert data.read_admin() is None
    first = example_record()
    data.publish_admin(first)
    path = Path(data.root) / "admin.json"
    before = (os.lstat(path).st_ino, path.read_bytes(), mode_of(path))
    assert before[2] == 0o400
    assert json.loads(before[1]) == example_document()
    assert list(json.loads(before[1])) == ["schema", "admin_id", "created", "password", "totp"]
    assert data.read_admin() == first
    assert names(data) == ["admin.json"]

    second = example_record(admin_id="EXAMPLE-other-id-22chr", created="2026-11-17T12:00:05Z")
    with pytest.raises(AlreadySetUp):
        data.publish_admin(second)
    with pytest.raises(AlreadySetUp):
        data.publish_admin(first)  # even the same record again
    assert (os.lstat(path).st_ino, path.read_bytes(), mode_of(path)) == before
    assert data.read_admin() == first
    assert names(data) == ["admin.json"], "the loser's temp file was left behind"


def test_admin_file_has_no_other_writer(data, tmp_path):
    """No store call renames over, truncates, appends to or deletes admin.json."""
    data.publish_admin(example_record())
    path = Path(data.root) / "admin.json"
    before = (os.lstat(path).st_ino, path.read_bytes())
    with pytest.raises(StoreError):
        data.write("admin.json", b"{}")
    with pytest.raises(StoreError):
        data.append("admin.json", b"{}", 1024)
    with pytest.raises(StoreError):
        data.append("admin.json", b"{}", 0)  # would rotate it away
    assert (os.lstat(path).st_ino, path.read_bytes()) == before
    assert not hasattr(data, "remove") and not hasattr(data, "delete")
    # Something else already holds the name (a dangling link, a folder): still write-once.
    for other in ("link", "folder"):
        root = tmp_path / other
        root.mkdir(mode=0o700)
        if other == "link":
            os.symlink(tmp_path / "nowhere", root / "admin.json")
        else:
            (root / "admin.json").mkdir()
        with pytest.raises(AlreadySetUp):
            Store(root).publish_admin(example_record())
        assert sorted(os.listdir(root)) == ["admin.json"]
        assert not (tmp_path / "nowhere").exists()


def test_publish_admin_refuses_a_record_it_could_not_read_back(data):
    for bad in (example_record(admin_id="short"), example_record(totp_secret="not base32!"),
                example_record(password_hash="plain text"), example_record(created="yesterday")):
        with pytest.raises(CorruptRecord):
            data.publish_admin(bad)
    assert names(data) == []


def test_admin_record_repr_hides_the_hash_and_the_key():
    shown = repr(example_record()) + str(example_record())
    assert EXAMPLE_HASH not in shown and EXAMPLE_KEY not in shown
    assert "EXAMPLE-admin-id-22chr" in shown


def corrupt_documents() -> dict[str, bytes]:
    def changed(**changes) -> bytes:
        doc = example_document()
        doc.update(changes)
        return json.dumps(doc).encode()

    def totp(**changes) -> bytes:
        doc = example_document()
        doc["totp"] = {**doc["totp"], **changes}
        return json.dumps(doc).encode()

    def without(key: str) -> bytes:
        doc = example_document()
        del doc[key]
        return json.dumps(doc).encode()

    good = json.dumps(example_document())
    return {
        "empty": b"",
        "not json": b"admin",
        "half written": good[: len(good) // 2].encode(),
        "not ascii": good.replace("EXAMPLE-admin", "EXAMPLÉ-admi").encode(),
        "a list": b"[" + good.encode() + b"]",
        "null": b"null",
        "wrong schema": changed(schema="bp-admin/2"),
        "schema not text": changed(schema=1),
        "no schema": without("schema"),
        "no admin_id": without("admin_id"),
        "no created": without("created"),
        "no password": without("password"),
        "no totp": without("totp"),
        "extra field": changed(role="admin"),
        "duplicate field": good.replace('"created"', '"admin_id": "EXAMPLE-other-id-22chr", '
                                                     '"created"').encode(),
        "admin_id too short": changed(admin_id="EXAMPLE"),
        "admin_id too long": changed(admin_id="EXAMPLE-admin-id-22chr" + "x"),
        "admin_id with a line after it": changed(admin_id="EXAMPLE-admin-id-22chr\n"),
        "password with text after it": changed(password=EXAMPLE_HASH + "$more"),
        "password with text before it": changed(password="x" + EXAMPLE_HASH),
        "totp secret too long": totp(secret=EXAMPLE_KEY + "A"),
        "created with text after it": changed(created="2026-11-17T12:00:00Z tomorrow"),
        "admin_id not b64url": changed(admin_id="EXAMPLE admin id 22chr"),
        "admin_id a number": changed(admin_id=1234567890123456789012),
        "created not UTC ISO": changed(created="2026-11-17 12:00:00"),
        "created impossible": changed(created="2026-13-45T25:61:61Z"),
        "created a number": changed(created=1_800_000_000),
        "password not argon2id": changed(password="$argon2i$v=19$m=65536,t=3,p=4$c2FsdA$aGFzaA"),
        "password plain": changed(password="EXAMPLE-plain-text"),
        "password empty": changed(password=""),
        "password null": changed(password=None),
        "totp not an object": changed(totp=EXAMPLE_KEY),
        "totp secret lower case": totp(secret=EXAMPLE_KEY.lower()),
        "totp secret padded": totp(secret=EXAMPLE_KEY[:-1] + "="),
        "totp secret short": totp(secret=EXAMPLE_KEY[:16]),
        "totp secret a number": totp(secret=12345678),
        "totp algorithm": totp(algorithm="SHA256"),
        "totp digits 8": totp(digits=8),
        "totp digits text": totp(digits="6"),
        "totp digits true": totp(digits=True),
        "totp digits float": totp(digits=6.0),
        "totp period": totp(period=60),
        "totp extra field": totp(window=5),
        "totp missing field": json.dumps({**example_document(),
                                          "totp": {"secret": EXAMPLE_KEY}}).encode(),
    }


def test_corrupt_admin_record_fails_closed(data, tmp_path):
    path = Path(data.root) / "admin.json"
    # The good document parses, so each case below fails for its own one change.
    put(data, "admin.json", json.dumps(example_document()).encode(), 0o400)
    assert data.read_admin() == example_record()
    for why, content in corrupt_documents().items():
        os.unlink(path)
        put(data, "admin.json", content, 0o400)
        with pytest.raises(CorruptRecord) as caught:
            data.read_admin()
        # Present but unreadable is never "absent" (which would reopen setup), and the reason
        # never quotes the file.
        assert EXAMPLE_HASH not in str(caught.value), why
        assert EXAMPLE_KEY not in str(caught.value), why
        # Setup stays closed too: the name is taken.
        with pytest.raises(AlreadySetUp):
            data.publish_admin(example_record())
        assert path.read_bytes() == content, why
    # A good document the reader's rule refuses: a loose mode, a link, a folder, too large.
    os.unlink(path)
    put(data, "admin.json", json.dumps(example_document()).encode(), 0o644)
    with pytest.raises(CorruptRecord):
        data.read_admin()
    os.unlink(path)
    real = put(data, "real.json", json.dumps(example_document()).encode(), 0o400)
    os.symlink(real, path)
    with pytest.raises(CorruptRecord):
        data.read_admin()
    os.unlink(path)
    path.mkdir()
    with pytest.raises(CorruptRecord):
        data.read_admin()
    path.rmdir()
    put(data, "admin.json", json.dumps(example_document()).encode() + b" " * 8192, 0o400)
    with pytest.raises(CorruptRecord):
        data.read_admin()
    assert issubclass(CorruptRecord, StoreError) and issubclass(AlreadySetUp, StoreError)


def test_store_default_directory_is_the_data_volume():
    assert store_module.DATA_DIR == "/data/bphome"
    assert os.fspath(Store().root) == "/data/bphome"


# ---------------------------------------------------------------- TOTP (RFC 6238)

# RFC 6238 Appendix B: the SHA1 key is the ASCII text 12345678901234567890; this is its
# base32. The published codes have 8 digits; a 6-digit code is their last 6.
RFC_KEY = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
RFC_VECTORS = ((59, "94287082"), (1111111109, "07081804"), (1111111111, "14050471"),
               (1234567890, "89005924"), (2000000000, "69279037"), (20000000000, "65353130"))
STEP = int(NOW // 30)


class BrokenStore(Store):
    """A data directory whose disk is full: every write fails."""

    def write(self, name, data, mode=0o600):
        raise StoreError(f"cannot write {name}: No space left on device")


def test_totp_matches_rfc6238_vectors():
    assert base64.b32decode(RFC_KEY) == b"12345678901234567890"
    for when, published in RFC_VECTORS:
        assert totp.step_at(when) == when // 30
        assert totp.code(RFC_KEY, when // 30) == published[-6:], when
        assert totp.match(RFC_KEY, published[-6:], when) == when // 30
        assert totp.match(RFC_KEY, published[:6], when) is None  # the wrong end of the number
    # 59 s is step 1: the counter is 8 bytes, big end first.
    assert totp.code(RFC_KEY, 1) == "287082"
    assert totp.step_at(29.999) == 0 and totp.step_at(30) == 1 and totp.step_at(59.999) == 1
    assert (totp.DIGITS, totp.PERIOD, totp.ALGORITHM, totp.WINDOW) == (6, 30, "SHA1", 1)


def test_totp_window_is_one_step():
    for offset in (-1, 0, 1):
        assert totp.match(EXAMPLE_KEY, totp.code(EXAMPLE_KEY, STEP + offset), NOW) == STEP + offset
    for offset in (-3, -2, 2, 3):
        assert totp.match(EXAMPLE_KEY, totp.code(EXAMPLE_KEY, STEP + offset), NOW) is None, offset
    # The window moves with the clock, to the second.
    edge = STEP * 30
    previous = totp.code(EXAMPLE_KEY, STEP - 2)
    assert totp.match(EXAMPLE_KEY, previous, edge - 0.001) == STEP - 2
    assert totp.match(EXAMPLE_KEY, previous, edge) is None


def test_totp_code_must_be_six_ascii_digits():
    good = totp.code(EXAMPLE_KEY, STEP)
    assert totp.clean(good) == good
    assert totp.clean(f" {good[:3]} {good[3:]} ") == good  # as authenticator apps show it
    assert totp.match(EXAMPLE_KEY, f"{good[:3]} {good[3:]}", NOW) == STEP
    fullwidth = "".join(chr(ord(c) - ord("0") + 0xFF10) for c in good)
    arabic = "".join(chr(ord(c) - ord("0") + 0x0660) for c in good)
    assert fullwidth.isdigit() and arabic.isdigit()  # digits to str.isdigit, not to us
    for bad in ("", " ", good[:5], good + "0", "0" + good, good[:5] + "x", f"{good}\n",
                f"\t{good}", f"+{good[1:]}", f"-{good[1:]}", fullwidth, arabic,
                good[:3] + "\u00a0" + good[3:],  # a no-break space is not a space
                good.encode(), int(good), None, [good]):
        assert totp.clean(bad) is None, repr(bad)
        assert totp.match(EXAMPLE_KEY, bad, NOW) is None, repr(bad)


def test_totp_compares_every_step_in_constant_time(monkeypatch):
    calls = []
    real = hmac.compare_digest

    def compare(a, b):
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(totp.hmac, "compare_digest", compare)
    expected = [totp.code(EXAMPLE_KEY, STEP + offset) for offset in (-1, 0, 1)]
    # Whichever step matches, and when none does or the input is malformed: three comparisons.
    for text in (expected[0], expected[1], expected[2], "000000", "12", "", None):
        calls.clear()
        totp.match(EXAMPLE_KEY, text, NOW)
        assert [a for a, _ in calls] == expected, repr(text)


def use_up(store: Store, text: object, now: float) -> bool:
    """A typed code used up as sign-in does it (Auth.verify_admin): the step it matches,
    then the commit for the admin it was checked for, here the example record's."""
    step = totp.match(EXAMPLE_KEY, text, now)
    return step is not None and totp.commit(store, step, example_record().admin_id)


def test_a_step_is_never_used_up_without_naming_its_admin(data):
    """Review of the sign-in fix, Low 2: totp.commit had an unbound mode (no admin id: the
    record was not looked at) and totp.accept used it. Nothing in the app called either
    that way, and a later sign-in path that did would have brought the audit's finding
    back without a sound. The id is required, None is nobody's id, and accept is gone."""
    data.publish_admin(example_record())
    with pytest.raises(TypeError):
        totp.commit(data, STEP)
    assert totp.commit(data, STEP, None) is False
    assert totp.commit(data, STEP, "") is False
    assert data.read("totp-last-step") is None
    assert not hasattr(totp, "accept")
    assert inspect.signature(totp.commit).parameters["admin_id"].default is inspect.Parameter.empty
    # The one caller is sign-in, and it names the record it checked.
    code = "".join(path.read_text() for path in sorted((REPO_ROOT / "home/bphome").glob("*.py")))
    assert re.findall(r"totp\.commit\((.*?)\)", code) == ["self.store, step, record.admin_id"]
    assert re.findall(r"(?<![.\w])commit\(", code) == ["commit("]  # its definition only
    assert totp.commit(data, STEP, example_record().admin_id) is True


def test_totp_replay_refused(data):
    now_code = totp.code(EXAMPLE_KEY, STEP)
    data.publish_admin(example_record())
    assert data.read("totp-last-step") is None
    assert use_up(data,now_code, NOW) is True
    assert data.read("totp-last-step") == f"{STEP}\n".encode()
    assert mode_of(Path(data.root) / "totp-last-step") == 0o600
    # The same code again: refused, also by a new process on the same directory, and also
    # 30 seconds later when it is still inside the window.
    assert use_up(data,now_code, NOW) is False
    assert use_up(Store(data.root), now_code, NOW + 1) is False
    assert use_up(data,now_code, NOW + 30) is False
    # A later step, then an earlier one that is still in the window.
    assert use_up(data,totp.code(EXAMPLE_KEY, STEP + 1), NOW) is True
    assert use_up(data,now_code, NOW) is False
    assert use_up(data,totp.code(EXAMPLE_KEY, STEP - 1), NOW) is False
    assert data.read("totp-last-step") == f"{STEP + 1}\n".encode()
    # A wrong code changes nothing; the next step's code is accepted when its time comes.
    assert use_up(data,totp.code(EXAMPLE_KEY, STEP + 9), NOW) is False
    assert data.read("totp-last-step") == f"{STEP + 1}\n".encode()
    assert use_up(data,totp.code(EXAMPLE_KEY, STEP + 2), NOW + 60) is True


def test_totp_step_is_written_before_success_and_a_failed_write_refuses(data, monkeypatch):
    good = totp.code(EXAMPLE_KEY, STEP)
    data.publish_admin(example_record())
    broken = BrokenStore(data.root)
    assert use_up(broken, good, NOW) is False
    assert data.read("totp-last-step") is None
    # A last step that cannot be read or is not a number refuses too: which codes were
    # used is unknown.
    for content in (b"", b"\n", b"abc\n", b"-1\n", b"12 34\n", f"{STEP - 5}".encode(),
                    f"{STEP - 5}\n\n".encode(), f"{STEP - 5}.0\n".encode(), b"9" * 16 + b"\n"):
        put(data, "totp-last-step", content)
        assert use_up(data,good, NOW) is False, content
        assert data.read("totp-last-step") == content
    put(data, "totp-last-step", f"{STEP - 5}\n".encode(), 0o644)
    assert use_up(data,good, NOW) is False
    os.unlink(Path(data.root) / "totp-last-step")
    put(data, "totp-last-step", f"{STEP - 5}\n".encode())
    # The write happens inside commit, before it answers.
    order = []
    real_write = Store.write
    monkeypatch.setattr(Store, "write", lambda self, *a, **k: (order.append("write"),
                                                               real_write(self, *a, **k))[1])
    assert use_up(data,good, NOW) is True
    order.append("answered")
    assert order == ["write", "answered"]
    assert data.read("totp-last-step") == f"{STEP}\n".encode()


def test_totp_secret_and_uri(monkeypatch):
    asked = []
    real = secrets.token_bytes
    monkeypatch.setattr(totp.secrets, "token_bytes", lambda n: (asked.append(n), real(n))[1])
    first, second = totp.new_secret(), totp.new_secret()
    assert asked == [20, 20]
    assert first != second
    for secret in (first, second):
        assert re.fullmatch(r"[A-Z2-7]{32}", secret)
        assert len(base64.b32decode(secret)) == 20
    assert totp.uri(EXAMPLE_KEY) == ("otpauth://totp/BPS.ai:admin?secret=" + EXAMPLE_KEY
                                     + "&issuer=BPS.ai&algorithm=SHA1&digits=6&period=30")
    for bad in ("", EXAMPLE_KEY.lower(), EXAMPLE_KEY[:-1], EXAMPLE_KEY + "A",
                EXAMPLE_KEY[:-1] + "=", EXAMPLE_KEY[:-1] + "1", None):
        for call in (lambda: totp.code(bad, STEP), lambda: totp.uri(bad),
                     lambda: totp.match(bad, "000000", NOW)):
            with pytest.raises(ValueError) as caught:
                call()
            assert str(caught.value) == "not a TOTP key of 32 base32 characters"
    assert (totp.DIGITS, totp.PERIOD, totp.ALGORITHM) == (
        store_module.TOTP_DIGITS, store_module.TOTP_PERIOD, store_module.TOTP_ALGORITHM)


# ---------------------------------------------------------------- the audit line

# Spec 2.4, word for word, plus the one line slice S2 adds (the failed sign-in counter
# was unreadable and was started again) and the reset command's line (Task 3.3, spec S6:
# "audit line", for which the spec's list has no event).
SPEC_EVENTS = {
    "login-ok", "login-failed reason=credentials", "login-failed reason=rate-limited",
    "login-failed reason=csrf", "login-failed reason=malformed", "logout", "setup-complete",
    "setup-refused reason=already-done", "setup-refused reason=first-start",
    "setup-refused reason=csrf", "setup-refused reason=code", "ollama-url-set"}
ADDED_EVENTS = {"login-failures-reset reason=corrupt", "admin-reset",
                # Task 5.2: the governance approvals decided in the home app.
                "approval-approve", "approval-deny", "approval-refused reason=csrf",
                "approval-refused reason=malformed", "approval-refused reason=not-waiting",
                "approval-refused reason=changed", "approval-refused reason=not-saved",
                "approval-not-saved",
                # Code Hardener: a decision published whose directory was not synced.
                "approval-not-synced",
                # The PRD page (tests/unit/test_bphome_prd_page.py).
                "prd-saved", "prd-approve", "prd-withdraw", "prd-not-saved",
                "prd-delete", "prd-archive", "prd-restore",
                "prd-refused reason=csrf", "prd-refused reason=malformed",
                "prd-refused reason=changed", "prd-refused reason=not-saved",
                # The Design page (tests/unit/test_bphome_design_page.py).
                "design-saved", "design-approve", "design-withdraw", "design-not-saved",
                "design-delete", "design-archive", "design-restore",
                "design-refused reason=csrf", "design-refused reason=malformed",
                "design-refused reason=changed", "design-refused reason=not-saved",
                # The Code hardener view: a scan asked for, and what became of it.
                "codehardener-scan-start", "codehardener-scan-not-started",
                "codehardener-scan-not-confirmed", "codehardener-scan-refused reason=csrf",
                "codehardener-scan-refused reason=malformed",
                "codehardener-scan-refused reason=rate-limited"}
REQUEST_ID = "0123456789abcdef0123456789abcdef"
ADMIN_ID = "EXAMPLE-admin-id-22chr"
STAMP = "2027-01-15T08:00:00Z"  # NOW
LINE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z bphome "
                  r"[a-z-]+( reason=[a-z-]+)?( id=[0-9a-f]{32}"
                  r"( version=[0-9]{1,3} sha256=[0-9a-f]{64})? by=[A-Za-z0-9_-]{22})? "
                  r"ip=([0-9a-f.:]+|invalid)\n")


def log_lines(store: Store) -> list[str]:
    path = Path(store.root) / "audit.log"
    return path.read_text().splitlines(keepends=True) if path.exists() else []


def test_audit_line_format_goes_to_stdout_and_the_log(data, capsys):
    assert dt.datetime.fromtimestamp(NOW, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") == STAMP
    log = Audit(data)
    assert log.write("login-ok", "172.18.0.1", NOW) == f"{STAMP} bphome login-ok ip=172.18.0.1\n"
    log.write("login-failed reason=credentials", "::1", NOW + 0.999)
    log.write("setup-complete", "192.0.2.7", 0)
    expected = [f"{STAMP} bphome login-ok ip=172.18.0.1\n",
                f"{STAMP} bphome login-failed reason=credentials ip=::1\n",
                "1970-01-01T00:00:00Z bphome setup-complete ip=192.0.2.7\n"]
    assert log_lines(data) == expected
    assert capsys.readouterr().out == "".join(expected)
    assert mode_of(Path(data.root) / "audit.log") == 0o600
    # Another stream instead of stdout, for a caller that has one.
    stream = io.StringIO()
    Audit(data, stream).write("logout", "172.18.0.1", NOW)
    assert stream.getvalue() == f"{STAMP} bphome logout ip=172.18.0.1\n"
    assert capsys.readouterr().out == ""
    assert log_lines(data)[-1] == stream.getvalue()


def test_audit_takes_only_the_fixed_events(data, capsys):
    assert audit.EVENTS == SPEC_EVENTS | ADDED_EVENTS
    log = Audit(data)
    for event in sorted(audit.EVENTS):
        if event in audit.NAMED:   # Task 5.2: the line names the request and the admin
            what, more = "", {}
            if event in audit.VERSIONED:   # and the PRD's version, with its SHA-256
                more = {"version": 12, "sha256": "ab" * 32}
                what = f" version=12 sha256={'ab' * 32}"
                for bad in ({}, {**more, "version": "12"}, {**more, "version": 0},
                            {**more, "version": True}, {**more, "sha256": "x ip=10.0.0.1"}):
                    with pytest.raises(ValueError):
                        log.write(event, "172.18.0.1", NOW, rid=REQUEST_ID, by=ADMIN_ID, **bad)
            else:
                with pytest.raises(ValueError):
                    log.write(event, "172.18.0.1", NOW, rid=REQUEST_ID, by=ADMIN_ID, version=1)
            line = log.write(event, "172.18.0.1", NOW, rid=REQUEST_ID, by=ADMIN_ID, **more)
            assert line == (f"{STAMP} bphome {event} id={REQUEST_ID}{what} by={ADMIN_ID} "
                            "ip=172.18.0.1\n") and LINE.fullmatch(line)
            continue
        line = log.write(event, "172.18.0.1", NOW)
        assert line == f"{STAMP} bphome {event} ip=172.18.0.1\n" and LINE.fullmatch(line)
    count = len(log_lines(data))
    assert count == len(audit.EVENTS)
    for event in ("", "login", "login-ok ", "LOGIN-OK", "login-ok\n", "login-ok ip=10.0.0.1",
                  "login-failed", "login-failed reason=EXAMPLE-typed-text",
                  "login-failed reason=credentials user=admin", b"login-ok", None, 7,
                  ("login-ok",)):
        with pytest.raises(ValueError) as caught:
            log.write(event, "172.18.0.1", NOW)
        assert str(caught.value) == "not an audit event"  # the text itself is not echoed
    assert len(log_lines(data)) == count
    assert capsys.readouterr().out.count("\n") == count


def test_audit_reprints_the_address_or_says_invalid(data, capsys):
    log = Audit(data)
    same = {"127.0.0.1": "127.0.0.1", "::1": "::1", "0:0:0:0:0:0:0:1": "::1",
            "2001:DB8:0:0::00A1": "2001:db8::a1", "::ffff:192.0.2.1": "::ffff:192.0.2.1",
            "255.255.255.255": "255.255.255.255"}
    for given, printed in same.items():
        assert audit.client_ip(given) == printed
        assert log.write("login-ok", given, NOW) == f"{STAMP} bphome login-ok ip={printed}\n"
    # Anything that is not exactly one address, in any way, prints as "invalid": no text a
    # client chose reaches the line. A scoped address carries free text after the %.
    for bad in ("", " ", "localhost", "front", " 127.0.0.1", "127.0.0.1 ", "127.0.0.1\n",
                "127.0.0.1\n2027-01-15T08:00:00Z bphome login-ok ip=10.0.0.1", "127.1",
                "0177.0.0.1",
                "999.1.1.1", "1.2.3.4/32", "1.2.3.4:8080", "[::1]", "fe80::1%eth0",
                "fe80::1%x login-ok ip=10.0.0.1", "fe80::1%a\nb", "EXAMPLE-typed-text", None,
                2130706433,
                b"\x7f\x00\x00\x01", ["127.0.0.1"]):
        assert audit.client_ip(bad) == "invalid", repr(bad)
        assert log.write("login-ok", bad, NOW) == f"{STAMP} bphome login-ok ip=invalid\n", repr(bad)
    for line in log_lines(data):
        assert LINE.fullmatch(line), line
    assert capsys.readouterr().out == "".join(log_lines(data))


def test_audit_log_rotates_once_at_256_kib(data, capsys):
    assert audit.ROTATE_BYTES == 256 * 1024
    line = f"{STAMP} bphome login-ok ip=172.18.0.1\n"
    filler = (256 * 1024 - 2 * len(line)) * b"x" + b"\n"
    put(data, "audit.log", filler)
    log = Audit(data)
    log.write("login-ok", "172.18.0.1", NOW)  # fits: 256 KiB less one line
    assert names(data) == ["audit.log"]
    log.write("login-ok", "172.18.0.1", NOW)  # would pass 256 KiB
    assert names(data) == ["audit.log", "audit.log.1"]
    assert (Path(data.root) / "audit.log.1").read_bytes() == filler + line.encode()
    assert log_lines(data) == [line]
    assert mode_of(Path(data.root) / "audit.log.1") == 0o600


def test_audit_says_so_when_the_log_cannot_be_written(data, capsys):
    put(data, "audit.log", b"", 0o644)  # a mode the store refuses to append to
    with pytest.raises(StoreError):
        Audit(data).write("login-ok", "172.18.0.1", NOW)
    # The line still reached stdout (docker compose logs) before the refusal.
    assert capsys.readouterr().out == f"{STAMP} bphome login-ok ip=172.18.0.1\n"


# ---------------------------------------------------------------- the failed sign-in limit

IP = "172.18.0.1"


@pytest.fixture
def limiter(data) -> RateLimit:
    return RateLimit(data, Audit(data))


def failures_file(store: Store) -> dict:
    return json.loads((Path(store.root) / "login-failures.json").read_text())


def test_rate_limit_window_and_persistence(data, limiter, capsys):
    assert (ratelimit.MAX_FAILURES, ratelimit.WINDOW, ratelimit.MAX_IPS) == (5, 900, 1024)
    assert limiter.locked(IP, NOW) == 0
    assert names(data) == [], "asking is not a failure: nothing is written"
    for n in range(4):
        limiter.record_failure(IP, NOW + n * 60)
        assert limiter.locked(IP, NOW + n * 60) == 0, n
    assert failures_file(data) == {IP: [int(NOW) + n * 60 for n in range(4)]}
    assert mode_of(Path(data.root) / "login-failures.json") == 0o600
    limiter.record_failure(IP, NOW + 240)
    # Locked until the oldest of the five is 15 minutes old: seconds left, rounded up.
    assert limiter.locked(IP, NOW + 240) == 660
    assert limiter.locked(IP, NOW + 240.5) == 660
    assert limiter.locked(IP, NOW + 899) == 1
    assert limiter.locked(IP, NOW + 899.999) == 1
    assert limiter.locked(IP, NOW + 900) == 0
    # Another address is not locked, and locks on its own count.
    assert limiter.locked("172.18.0.2", NOW + 240) == 0
    assert limiter.locked("::1", NOW + 240) == 0
    # A restart keeps the count: a new limiter on the same directory.
    again = RateLimit(Store(data.root), Audit(Store(data.root)))
    assert again.locked(IP, NOW + 240) == 660
    # After the first failure has aged out, four remain: one more locks again, until the
    # second of the old ones is 15 minutes old.
    assert again.locked(IP, NOW + 900) == 0
    again.record_failure(IP, NOW + 900)
    assert again.locked(IP, NOW + 900) == 60
    assert failures_file(data) == {IP: [int(NOW) + 60, int(NOW) + 120, int(NOW) + 180,
                                        int(NOW) + 240, int(NOW) + 900]}
    # A success clears that address only.
    limiter.record_failure("172.18.0.2", NOW + 900)
    limiter.clear(IP, NOW + 901)
    assert limiter.locked(IP, NOW + 901) == 0
    assert failures_file(data) == {"172.18.0.2": [int(NOW) + 900]}
    limiter.clear(IP, NOW + 902)  # nothing to clear
    assert failures_file(data) == {"172.18.0.2": [int(NOW) + 900]}
    assert capsys.readouterr().out == "" and log_lines(data) == []
    assert names(data) == ["login-failures.json"]


def test_rate_limit_keys_are_reprinted_addresses(data, limiter):
    for n in range(5):
        limiter.record_failure("0:0:0:0:0:0:0:1" if n % 2 else "::1", NOW)
    assert limiter.locked("::1", NOW) == 900 and limiter.locked("0::1", NOW) == 900
    # Whatever is not an address shares one bucket: a header that is missing or odd is
    # limited too, it does not get a fresh count for each spelling.
    for odd in ("", "EXAMPLE-typed-text", None, "fe80::1%eth0", "fe80::1%eth1"):
        assert limiter.locked(odd, NOW) == 0
        limiter.record_failure(odd, NOW)
    assert limiter.locked("something else again", NOW) == 900
    assert failures_file(data) == {"::1": [int(NOW)] * 5, "invalid": [int(NOW)] * 5}
    # A failure counted while locked keeps the newest five: the file never outgrows its shape.
    limiter.record_failure("::1", NOW + 1)
    assert failures_file(data)["::1"] == [int(NOW)] * 4 + [int(NOW) + 1]
    assert limiter.locked("::1", NOW + 1) == 899 and log_lines(data) == []


def test_rate_limit_forgets_old_failures_and_keeps_at_most_1024_addresses(data, limiter):
    def address(n: int) -> str:
        return f"10.0.{n // 256}.{n % 256}"

    # 1024 addresses, one failure each, a second apart. 1900 s on, those up to 10.0.3.232
    # (n = 1000) are 15 minutes old or more: a write drops them.
    put(data, "login-failures.json",
        json.dumps({address(n): [int(NOW) + n] for n in range(1024)}).encode())
    assert limiter.locked(address(1000), NOW + 1900) == 0
    limiter.record_failure(IP, NOW + 1900)
    kept = failures_file(data)
    assert sorted(kept) == sorted([address(n) for n in range(1001, 1024)] + [IP])
    # At the cap, the address whose last failure is oldest makes room; never the new one.
    table = {address(n): [int(NOW) - 100] for n in range(1024)}
    table[address(7)] = [int(NOW) - 899, int(NOW) - 898]
    put(data, "login-failures.json", json.dumps(table).encode())
    limiter.record_failure(IP, NOW)
    kept = failures_file(data)
    assert len(kept) == 1024 and kept[IP] == [int(NOW)]
    assert address(7) not in kept and address(6) in kept and address(8) in kept
    # The file stays readable at its largest: 1024 long addresses with five failures each.
    full = {f"2001:db8:aaaa:bbbb:cccc:dddd:eeee:{n:x}": [int(NOW)] * 5
            for n in range(0x1000, 0x1400)}
    put(data, "login-failures.json", json.dumps(full).encode())
    assert limiter.locked("2001:db8:aaaa:bbbb:cccc:dddd:eeee:1000", NOW) == 900
    limiter.record_failure(IP, NOW)
    assert len(failures_file(data)) == 1024 and IP in failures_file(data)
    assert log_lines(data) == [], "a full, valid file was taken for a corrupt one"


def test_rate_limit_corrupt_counter_starts_fresh_and_is_logged(data, limiter, capsys):
    reset = f"{STAMP} bphome login-failures-reset reason=corrupt ip={IP}\n"
    good = json.dumps({IP: [int(NOW)] * 5}).encode()
    corrupt = [b"", b"{", good[:-3], b"[]", b"null", b'{"172.18.0.1": 5}', b'{"172.18.0.1": []}',
               b'{"172.18.0.1": ["1800000000"]}', b'{"172.18.0.1": [1800000000.5]}',
               b'{"172.18.0.1": [true]}', b'{"172.18.0.1": [-1]}',
               b'{"172.18.0.1": [1, 2, 3, 4, 5, 6]}', b'{"172.018.0.1": [1800000000]}',
               b'{"not an address": [1800000000]}', b'{"0:0:0:0:0:0:0:1": [1800000000]}',
               json.dumps({IP: [int(NOW)] * 5, "x": 1}).encode(), good + b"\xff",
               json.dumps({f"10.1.{n // 256}.{n % 256}": [int(NOW)] for n in range(1025)}).encode()]
    for n, content in enumerate(corrupt):
        put(data, "login-failures.json", content)
        # Not locked for ever, and not silently: a fresh count, one audit line.
        assert limiter.locked(IP, NOW) == 0, content
        assert failures_file(data) == {}, content
        assert log_lines(data) == [reset] * (n + 1), content
        assert limiter.locked(IP, NOW) == 0
        assert log_lines(data) == [reset] * (n + 1), "the reset is logged once, not on every read"
    assert capsys.readouterr().out == reset * len(corrupt)
    # The limit still works from the fresh count.
    for _ in range(5):
        limiter.record_failure(IP, NOW)
    assert limiter.locked(IP, NOW) == 900
    # A file the reader refuses (a loose mode, a link) is treated the same way.
    os.chmod(Path(data.root) / "login-failures.json", 0o644)
    assert limiter.locked(IP, NOW) == 0
    assert mode_of(Path(data.root) / "login-failures.json") == 0o600
    limiter.record_failure(IP, NOW)
    assert failures_file(data) == {IP: [int(NOW)]}
    assert len(log_lines(data)) == len(corrupt) + 1
    # A good file is not reset: the valid shape is accepted as it is.
    put(data, "login-failures.json", good)
    assert limiter.locked(IP, NOW) == 900
    assert len(log_lines(data)) == len(corrupt) + 1


def test_rate_limit_survives_a_clock_set_back(data, limiter):
    """Failures stamped after now (the clock was set back) are not counted, so they cannot
    lock anyone out until the old clock's time comes round again; no lock is ever longer
    than 15 minutes."""
    put(data, "login-failures.json", json.dumps({IP: [int(NOW) + 86400] * 5}).encode())
    assert limiter.locked(IP, NOW) == 0
    put(data, "login-failures.json",
        json.dumps({IP: [int(NOW) - 5] * 4 + [int(NOW) + 86400]}).encode())
    assert limiter.locked(IP, NOW) == 0
    limiter.record_failure(IP, NOW)
    assert failures_file(data) == {IP: [int(NOW) - 5] * 4 + [int(NOW)]}
    assert limiter.locked(IP, NOW) == 895


def test_rate_limit_failure_that_cannot_be_recorded_is_an_error(data):
    broken = BrokenStore(data.root)
    with pytest.raises(StoreError):
        RateLimit(broken, Audit(broken)).record_failure(IP, NOW)


# ---------------------------------------------------------------- sessions

# Shaped like init's generated secrets (43 base64url characters), and plainly not one.
SESSION_KEY = b"EXAMPLE-session-key-" + b"x" * 23
OTHER_KEY = b"EXAMPLE-another-key-" + b"y" * 23
ADMIN = "EXAMPLE-admin-id-22chr"
OTHER_ADMIN = "EXAMPLE-other-id-22chr"
COOKIE = re.compile(r"[A-Za-z0-9_-]{43}\.[A-Za-z0-9_-]{43}")
HOUR = 3600


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def mac(key: bytes, text: str) -> str:
    return b64url(hmac.new(key, text.encode(), "sha256").digest())


def flipped(text: str, at: int) -> str:
    """``text`` with one character changed."""
    return text[:at] + ("A" if text[at] != "A" else "B") + text[at + 1:]


def test_session_cookie_is_a_random_id_and_its_signature(monkeypatch):
    asked = []
    real = secrets.token_urlsafe
    monkeypatch.setattr(sessions.secrets, "token_urlsafe", lambda n: (asked.append(n), real(n))[1])
    table = Sessions(SESSION_KEY)
    first, second = table.issue(ADMIN, NOW), table.issue(ADMIN, NOW)
    assert asked == [32, 32]
    assert COOKIE.fullmatch(first) and COOKIE.fullmatch(second)
    sid, sig = first.split(".")
    assert sid != second.split(".")[0]
    assert len(base64.urlsafe_b64decode(sid + "=")) == 32
    # Spec 2.3: HMAC-SHA256 over the id, the admin and the expiry, with the session key.
    assert sig == mac(SESSION_KEY, f"bp-session/1|{sid}|{ADMIN}|{int(NOW) + 43200}")
    assert table.check(first, ADMIN, NOW) == sid
    assert table.check(second, ADMIN, NOW) == second.split(".")[0]
    for key in (b"", b"short", SESSION_KEY[:31], SESSION_KEY.decode(), None):
        with pytest.raises(ValueError) as caught:
            Sessions(key)
        assert str(caught.value) == "the session key must be at least 32 bytes"
    for admin in ("", "short", ADMIN + "x", "EXAMPLE|admin|id|22chr", None):
        with pytest.raises(ValueError):
            table.issue(admin, NOW)


def test_session_expires_after_12h():
    assert sessions.LIFETIME == 12 * HOUR == 43200
    table = Sessions(SESSION_KEY)
    cookie = table.issue(ADMIN, NOW)
    assert table.check(cookie, ADMIN, NOW)
    assert table.check(cookie, ADMIN, NOW + 6 * HOUR)
    assert table.check(cookie, ADMIN, NOW + 12 * HOUR - 1)  # 11:59:59
    # Using a session does not extend it: the expiry is 12 hours from sign-in.
    assert table.check(cookie, ADMIN, NOW + 12 * HOUR) is None  # 12:00:00
    assert table.check(cookie, ADMIN, NOW + 12 * HOUR + 1) is None
    assert table.check(cookie, ADMIN, NOW + 400 * HOUR) is None
    # Another session, checked for the first time long after it ended.
    late = table.issue(ADMIN, NOW)
    assert table.check(late, ADMIN, NOW + 13 * HOUR) is None
    # An ended session stays ended even if the clock is set back.
    assert table.check(late, ADMIN, NOW + 1) is None
    assert len(table) == 0


def test_session_signature_and_table_both_required():
    table = Sessions(SESSION_KEY)
    cookie = table.issue(ADMIN, NOW)
    sid, sig = cookie.split(".")
    assert table.check(cookie, ADMIN, NOW) == sid
    # A known id with a wrong signature, changed anywhere.
    for at in (0, 21, 42):
        assert table.check(f"{sid}.{flipped(sig, at)}", ADMIN, NOW) is None
    assert table.check(f"{sid}.{mac(OTHER_KEY, f'bp-session/1|{sid}|{ADMIN}|{int(NOW) + 43200}')}",
                       ADMIN, NOW) is None
    # A right signature for an id this process never issued (the key leaked, or the app
    # restarted): a table with the same key signs it, ours does not know it.
    elsewhere = Sessions(SESSION_KEY).issue(ADMIN, NOW)
    assert table.check(elsewhere, ADMIN, NOW) is None
    unknown = b64url(b"\x01" * 32)
    forged = f"{unknown}.{mac(SESSION_KEY, f'bp-session/1|{unknown}|{ADMIN}|{int(NOW) + 43200}')}"
    assert table.check(forged, ADMIN, NOW) is None
    # A signature over a later expiry or another admin does not match the table's entry.
    later = mac(SESSION_KEY, f"bp-session/1|{sid}|{ADMIN}|{int(NOW) + 86400}")
    assert table.check(f"{sid}.{later}", ADMIN, NOW) is None
    another = mac(SESSION_KEY, f"bp-session/1|{sid}|{OTHER_ADMIN}|{int(NOW) + 43200}")
    assert table.check(f"{sid}.{another}", OTHER_ADMIN, NOW) is None
    # The session of an admin that is not the current record's (a reset), or no record.
    assert table.check(cookie, OTHER_ADMIN, NOW) is None
    assert table.check(cookie, None, NOW) is None
    assert table.check(cookie, "", NOW) is None
    # Not a cookie of ours at all.
    for bad in ("", ".", sid, sig, f"{sid}.", f".{sig}", f"{sid}.{sig}.", f"{sid}.{sig}.{sig}",
                f"{sid}{sig}", f" {cookie}", f"{cookie} ", f"{cookie}\n", f"{sid}.{sig[:-1]}",
                f"{sid}.{sig}=", cookie.encode(), None, 0, [cookie]):
        assert table.check(bad, ADMIN, NOW) is None, repr(bad)
    # None of that ended the real session.
    assert table.check(cookie, ADMIN, NOW) == sid


def test_session_compares_the_signature_in_constant_time(monkeypatch):
    calls = []
    real = hmac.compare_digest
    monkeypatch.setattr(sessions.hmac, "compare_digest",
                        lambda a, b: (calls.append(1), real(a, b))[1])
    table = Sessions(SESSION_KEY)
    cookie = table.issue(ADMIN, NOW)
    sid, sig = cookie.split(".")
    unknown = b64url(b"\x02" * 32)
    # Once for a known id and once for an unknown one: the work does not say which.
    for value in (cookie, f"{sid}.{flipped(sig, 5)}", f"{unknown}.{sig}"):
        calls.clear()
        table.check(value, ADMIN, NOW)
        assert calls == [1], value


def test_at_most_16_sessions_oldest_dropped():
    assert sessions.MAX_SESSIONS == 16
    table = Sessions(SESSION_KEY)
    cookies = [table.issue(ADMIN, NOW + n) for n in range(16)]
    assert all(table.check(c, ADMIN, NOW + 20) for c in cookies) and len(table) == 16
    cookies.append(table.issue(ADMIN, NOW + 16))
    assert len(table) == 16
    assert table.check(cookies[0], ADMIN, NOW + 20) is None, "the oldest session was kept"
    assert all(table.check(c, ADMIN, NOW + 20) for c in cookies[1:])
    cookies.append(table.issue(ADMIN, NOW + 17))
    assert table.check(cookies[1], ADMIN, NOW + 20) is None
    assert all(table.check(c, ADMIN, NOW + 20) for c in cookies[2:]) and len(table) == 16
    # Sessions that have expired are the ones that make room: no live one is dropped for them.
    fresh = Sessions(SESSION_KEY)
    old = [fresh.issue(ADMIN, NOW) for _ in range(15)]
    live = fresh.issue(ADMIN, NOW + 11 * HOUR)
    newer = [fresh.issue(ADMIN, NOW + 12 * HOUR + n) for n in range(15)]
    assert len(fresh) == 16
    assert all(fresh.check(c, ADMIN, NOW + 12 * HOUR + 20) for c in [live] + newer)
    assert not any(fresh.check(c, ADMIN, NOW + 12 * HOUR + 20) for c in old)


def test_ending_a_session():
    table = Sessions(SESSION_KEY)
    mine, other = table.issue(ADMIN, NOW), table.issue(ADMIN, NOW)
    sid, sig = mine.split(".")
    table.end(f"{sid}.{flipped(sig, 3)}")  # knowing an id is not enough to end its session
    table.end("")
    table.end(None)
    assert table.check(mine, ADMIN, NOW) and len(table) == 2
    table.end(mine)
    assert table.check(mine, ADMIN, NOW) is None
    assert table.check(other, ADMIN, NOW) and len(table) == 1
    table.end(mine)  # twice is harmless


def test_cookie_attributes():
    """Spec 2.3 and D8: HttpOnly, SameSite=Strict, Path=/, Max-Age=43200; no Domain (so
    the cookie is host-only) and no Secure, because release one serves plain HTTP on
    127.0.0.1. Secure is a constant in code, not a setting."""
    assert sessions.COOKIE_SECURE is False
    assert sessions.COOKIE_NAME == "bp_session"
    cookie = Sessions(SESSION_KEY).issue(ADMIN, NOW)
    header = sessions.set_cookie(cookie)
    assert header == f"bp_session={cookie}; HttpOnly; SameSite=Strict; Path=/; Max-Age=43200"
    assert sessions.clear_cookie() == "bp_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"
    for text in (header, sessions.clear_cookie(), csrf.set_cookie(csrf.new_cookie())):
        assert "secure" not in text.lower() and "domain" not in text.lower()
    for bad in ("", "value; Domain=example.com", "a.b", cookie + "; Secure",
                cookie + "\r\nSet-Cookie: x=y", None, cookie.encode()):
        with pytest.raises(ValueError) as caught:
            sessions.set_cookie(bad)
        assert str(caught.value) == "not a session cookie value"


# ---------------------------------------------------------------- CSRF and forms

FORM = "application/x-www-form-urlencoded"


def test_csrf_token_bound_to_cookie_and_origin(monkeypatch):
    # The pre-session cookie: 32 random bytes; HttpOnly, SameSite=Strict, Path=/, no Max-Age.
    asked = []
    real = secrets.token_urlsafe
    monkeypatch.setattr(csrf.secrets, "token_urlsafe", lambda n: (asked.append(n), real(n))[1])
    cookie, other = csrf.new_cookie(), csrf.new_cookie()
    assert asked == [32, 32] and cookie != other
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", cookie)
    assert csrf.COOKIE_NAME == "bp_csrf"
    assert csrf.set_cookie(cookie) == f"bp_csrf={cookie}; HttpOnly; SameSite=Strict; Path=/"
    with pytest.raises(ValueError):
        csrf.set_cookie(cookie + "; Domain=example.com")

    # The token is HMAC-SHA256(session key, "bp-csrf/1|<cookie>"): bound to this cookie
    # and this key, and nothing else passes.
    token = csrf.token(SESSION_KEY, cookie)
    assert token == mac(SESSION_KEY, f"bp-csrf/1|{cookie}")
    assert csrf.check_token(SESSION_KEY, cookie, token) is True
    assert csrf.check_token(SESSION_KEY, other, token) is False
    assert csrf.check_token(OTHER_KEY, cookie, token) is False
    assert csrf.check_token(SESSION_KEY, cookie, csrf.token(SESSION_KEY, other)) is False
    assert csrf.check_token(SESSION_KEY, cookie, csrf.token(OTHER_KEY, cookie)) is False
    for at in (0, 20, 42):
        assert csrf.check_token(SESSION_KEY, cookie, flipped(token, at)) is False
    for bad in ("", token[:-1], token + "A", f" {token}", cookie, "é" * 43, token.encode(),
                None, 0):
        assert csrf.check_token(SESSION_KEY, cookie, bad) is False, repr(bad)
    # No cookie, or one that is not ours, has no valid token at all.
    for absent in (None, "", "short", cookie + "x", cookie.encode(), "é" * 43):
        assert csrf.check_token(SESSION_KEY, absent, token) is False
        assert csrf.check_token(SESSION_KEY, absent, "") is False
        assert csrf.check_token(SESSION_KEY, absent, absent) is False
        with pytest.raises(ValueError):
            csrf.token(SESSION_KEY, absent)
    with pytest.raises(ValueError):
        csrf.token(b"short", cookie)
    assert csrf.check_token(b"short", cookie, token) is False

    # Signed in, the token is bound to the session id the same way (sign-out).
    table = Sessions(SESSION_KEY)
    sid = table.check(table.issue(ADMIN, NOW), ADMIN, NOW)
    signed_in = csrf.token(SESSION_KEY, sid)
    assert signed_in == mac(SESSION_KEY, f"bp-csrf/1|{sid}")
    assert csrf.check_token(SESSION_KEY, sid, signed_in) is True
    assert csrf.check_token(SESSION_KEY, sid, token) is False
    assert csrf.check_token(SESSION_KEY, cookie, signed_in) is False

    # Constant-time comparison, once per check.
    calls = []
    compare = hmac.compare_digest
    monkeypatch.setattr(csrf.hmac, "compare_digest",
                        lambda a, b: (calls.append(1), compare(a, b))[1])
    assert csrf.check_token(SESSION_KEY, cookie, token) is True
    assert csrf.check_token(SESSION_KEY, cookie, flipped(token, 0)) is False
    assert calls == [1, 1]

    # The origin: Origin must be exactly http:// + Host; without Origin, the browser must
    # say the request is same-origin.
    ok = csrf.check_origin
    assert ok({"Host": "localhost:8080", "Origin": "http://localhost:8080"}) is True
    assert ok({"host": "127.0.0.1:8080", "origin": "http://127.0.0.1:8080"}) is True
    assert ok({"HOST": "[::1]:8080", "ORIGIN": "http://[::1]:8080"}) is True
    assert ok({"Host": "front:8080", "Origin": "http://front:8080"}) is True
    assert ok({"Host": "localhost", "Origin": "http://localhost"}) is True
    assert ok({"Host": "localhost:8080", "Sec-Fetch-Site": "same-origin"}) is True
    # A matching Origin is enough, whatever else is sent.
    assert ok({"Host": "localhost:8080", "Origin": "http://localhost:8080",
               "Sec-Fetch-Site": "same-origin", "Referer": "http://localhost:8080/login"}) is True
    refused = [
        {},
        {"Host": "localhost:8080"},
        {"Origin": "http://localhost:8080"},
        {"Sec-Fetch-Site": "same-origin"},
        {"Host": "", "Origin": "http://"},
        {"Host": "localhost:8080", "Origin": "http://evil.example"},
        {"Host": "localhost:8080", "Origin": "http://localhost:8081"},
        {"Host": "localhost:8080", "Origin": "http://localhost"},
        {"Host": "localhost:8080", "Origin": "https://localhost:8080"},
        {"Host": "localhost:8080", "Origin": "http://localhost:8080/"},
        {"Host": "localhost:8080", "Origin": "http://LOCALHOST:8080"},
        {"Host": "localhost:8080", "Origin": "http://localhost:8080.evil.example"},
        {"Host": "localhost:8080", "Origin": "http://localhost:8080 "},
        {"Host": "localhost:8080", "Origin": "null"},
        {"Host": "localhost:8080", "Origin": ""},
        # A wrong Origin is not rescued by Sec-Fetch-Site.
        {"Host": "localhost:8080", "Origin": "http://evil.example",
         "Sec-Fetch-Site": "same-origin"},
        {"Host": "localhost:8080", "Origin": "null", "Sec-Fetch-Site": "same-origin"},
        {"Host": "localhost:8080", "Sec-Fetch-Site": "same-site"},
        {"Host": "localhost:8080", "Sec-Fetch-Site": "cross-site"},
        {"Host": "localhost:8080", "Sec-Fetch-Site": "none"},
        {"Host": "localhost:8080", "Sec-Fetch-Site": "Same-Origin"},
        {"Host": "localhost:8080", "Sec-Fetch-Site": "same-origin, cross-site"},
        {"Host": "localhost:8080", "Sec-Fetch-Site": ""},
        {"Host": "localhost:8080", "Referer": "http://localhost:8080/login"},
        # A Host that could not be a host: nothing is equal to it.
        {"Host": "localhost:8080/x", "Origin": "http://localhost:8080/x"},
        {"Host": "user@localhost:8080", "Origin": "http://user@localhost:8080"},
        {"Host": "local host", "Origin": "http://local host"},
        {"Host": "localhost:8080", "Origin": None},
        {"Host": None, "Sec-Fetch-Site": "same-origin"},
    ]
    for headers in refused:
        assert ok(headers) is False, headers
    # A header sent twice (pairs, as a server hands them over) is refused, not guessed at.
    assert ok([("host", "localhost:8080"), ("origin", "http://localhost:8080")]) is True
    assert ok([("host", "localhost:8080"), ("origin", "http://evil.example"),
               ("origin", "http://localhost:8080")]) is False
    assert ok([("host", "localhost:8080"), ("origin", "http://localhost:8080"),
               ("Origin", "http://evil.example")]) is False
    assert ok([("host", "evil.example"), ("host", "localhost:8080"),
               ("origin", "http://localhost:8080")]) is False
    assert ok([("host", "localhost:8080"), ("sec-fetch-site", "cross-site"),
               ("sec-fetch-site", "same-origin")]) is False


def test_form_parser_is_strict():
    parse = csrf.parse_form
    assert parse(FORM, b"password=EXAMPLE+typed+text&code=123456&csrf=abc") == {
        "password": "EXAMPLE typed text", "code": "123456", "csrf": "abc"}
    assert parse("Application/X-WWW-Form-Urlencoded", b"a=1") == {"a": "1"}
    assert parse(FORM + "; charset=UTF-8", b"a=1") == {"a": "1"}
    assert parse(FORM + ";charset=utf-8", b"a=1") == {"a": "1"}
    assert parse(FORM, b"") == {}
    assert parse(FORM, b"a=") == {"a": ""}  # an empty field is a field
    assert parse(FORM, b"a=%C3%A9%26%3D+%2B") == {"a": "é&= +"}
    eight = b"&".join(b"f%d=v" % n for n in range(8))
    assert parse(FORM, eight) == {f"f{n}": "v" for n in range(8)}
    assert parse(FORM, b"a=" + b"x" * (8192 - 2)) == {"a": "x" * 8190}
    assert csrf.MAX_BODY == 8192 and csrf.MAX_FIELDS == 8

    refused = [
        # Only a URL-encoded form: python-multipart is not installed, and JSON or text
        # posted by a script is not a form.
        (None, b"a=1"), ("", b"a=1"), ("multipart/form-data; boundary=x", b"a=1"),
        ("application/json", b"a=1"), ("text/plain", b"a=1"), (FORM + "x", b"a=1"),
        ("x" + FORM, b"a=1"), (FORM + ", text/plain", b"a=1"), (FORM + "; charset=latin-1", b"a=1"),
        (FORM + "; charset=utf-8; boundary=x", b"a=1"), (FORM + "; boundary=x", b"a=1"),
        (FORM.encode(), b"a=1"),
        # Each field at most once: a second copy is refused, not picked from.
        (FORM, b"code=123456&code=654321"), (FORM, b"a=1&b=2&a=1"),
        # More than 8 fields, more than 8 KiB.
        (FORM, b"&".join(b"f%d=v" % n for n in range(9))),
        (FORM, b"a=" + b"x" * (8192 - 1)),
        # Not well-formed: strict parsing refuses what the default would skip.
        (FORM, b"a"), (FORM, b"a=1&"), (FORM, b"&a=1"), (FORM, b"a=1&&b=2"), (FORM, b"a=1&b"),
        (FORM, b"=1"), (FORM, b"a=1;b=2&a=3"),
        # Not ASCII on the wire, or not UTF-8 once decoded.
        (FORM, "a=é".encode()), (FORM, b"a=%FF"), (FORM, b"a=\xff"), (FORM, b"%FF=1"),
        (FORM, "a=1"), (FORM, None), (FORM, bytearray(b"a=1")),
    ]
    for content_type, body in refused:
        with pytest.raises(csrf.FormError) as caught:
            parse(content_type, body)
        assert str(caught.value) in csrf.FORM_ERRORS, (content_type, body)
        # The reason never repeats the body: it may hold a password.
        assert "123456" not in str(caught.value) and "=" not in str(caught.value)


# ---------------------------------------------------------------- password, enrollment, sign-in

# What a person might type; plainly not a real credential.
PASSWORD = "EXAMPLE typed passphrase 1"
WRONG_PASSWORD = "EXAMPLE other passphrase 2"
PLACEHOLDERS_FILE = REPO_ROOT / "images/init/rootfs/opt/bp/etc/placeholders.txt"


class SpyHasher:
    """argon2 at a small cost, so the tests are quick, counting every call. The code
    under test takes it only through its constructor; its default is the production one."""

    def __init__(self, delay: float = 0.0):
        self.inner = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1, hash_len=32,
                                    salt_len=16)
        self.hashed = 0
        self.verified: list[str] = []
        self.delay = delay
        self.running = 0
        self.most_at_once = 0
        self._count = threading.Lock()

    def _enter(self) -> None:
        with self._count:
            self.running += 1
            self.most_at_once = max(self.most_at_once, self.running)
        time.sleep(self.delay)

    def _leave(self) -> None:
        with self._count:
            self.running -= 1

    def hash(self, password):
        self._enter()
        try:
            self.hashed += 1
            return self.inner.hash(password)
        finally:
            self._leave()

    def verify(self, hash, password):
        self._enter()
        try:
            self.verified.append(hash)
            return self.inner.verify(hash, password)
        finally:
            self._leave()


class Stack:
    """The sign-in core on one data directory, with an admin already set up at NOW."""

    def __init__(self, store: Store, set_up: bool = True):
        self.store = store
        self.hasher = SpyHasher()
        self.auth = Auth(store, hasher=self.hasher)
        self.log = Audit(store)
        self.limiter = RateLimit(store, self.log)
        self.record = None
        self.secret = None
        if set_up:
            enrollment = self.auth.begin_enrollment(PASSWORD)
            self.secret = enrollment.totp_secret
            # Set up two minutes before NOW, so that every code around NOW is still unused.
            self.record = self.auth.finish_enrollment(
                enrollment, totp.code(self.secret, STEP - 4), NOW - 120)
            self.hasher.hashed = 0
            self.hasher.verified.clear()

    def code(self, now: float = NOW, offset: int = 0) -> str:
        return totp.code(self.secret, totp.step_at(now) + offset)

    def sign_in(self, password, code, now: float = NOW, ip: str = IP):
        """One whole attempt, as POST /login makes it: auth.sign_in, and for a right
        password and code the route's own end of it, with the record still this admin's
        (the session is the route's; tests/unit/test_bphome_login.py has the other end)."""
        result = auth.sign_in(self.auth, self.limiter, self.log, password, code, ip, now)
        if result.ok:
            auth.accept_sign_in(self.limiter, self.log, ip, now)
        return result


@pytest.fixture
def stack(data) -> Stack:
    return Stack(data)


def test_argon2_production_constants():
    """Spec 2.3: argon2id, 3 passes, 64 MiB, 4 lanes, a 32-byte hash, a 16-byte salt (the
    RFC 9106 second profile). Constants in code; the tests' small cost reaches the code
    only through the hasher argument."""
    assert (auth.TIME_COST, auth.MEMORY_COST, auth.PARALLELISM, auth.HASH_LEN, auth.SALT_LEN) \
        == (3, 65536, 4, 32, 16)
    hasher = auth.production_hasher()
    assert type(hasher) is PasswordHasher
    assert (hasher.time_cost, hasher.memory_cost, hasher.parallelism, hasher.hash_len,
            hasher.salt_len, hasher.type) == (3, 65536, 4, 32, 16, argon2.Type.ID)
    assert (auth.MIN_PASSWORD, auth.MAX_PASSWORD) == (12, 1024)


def test_auth_uses_the_production_hasher_by_default(data, monkeypatch):
    default = Auth(data)
    enrollment = default.begin_enrollment(PASSWORD)
    assert enrollment.password_hash.startswith("$argon2id$v=19$m=65536,t=3,p=4$")
    salt, digest = enrollment.password_hash.split("$")[4:]
    assert len(base64.b64decode(salt + "==")) == 16 and len(base64.b64decode(digest + "=")) == 32
    assert PasswordHasher().verify(enrollment.password_hash, PASSWORD)
    # With no admin record, a sign-in still costs one production verification.
    spied = []
    real = PasswordHasher.verify
    monkeypatch.setattr(PasswordHasher, "verify",
                        lambda self, h, p: (spied.append(h), real(self, h, p))[1])
    assert default.verify(PASSWORD, "000000", NOW) is False
    assert len(spied) == 1 and spied[0].startswith("$argon2id$v=19$m=65536,t=3,p=4$")


def test_no_security_setting_comes_from_the_environment():
    """Costs, lifetimes, limits and the Secure flag are constants: none of the sign-in
    modules reads an environment variable."""
    for name in ("auth", "totp", "sessions", "csrf", "ratelimit", "audit", "store"):
        tree = ast.parse((REPO_ROOT / "home" / "bphome" / f"{name}.py").read_text())
        used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} \
            | {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        assert not used & {"environ", "environb", "getenv", "getenvb", "putenv"}, name


def test_password_rules(data):
    spy = SpyHasher()
    checker = Auth(data, hasher=spy)
    spy.hashed = 0
    accent = "e\u0301"  # two code points, one character after NFC
    for short in ("", "x", "EXAMPLEshrt", accent * 11, " " * 11):
        with pytest.raises(auth.PasswordTooShort) as caught:
            checker.begin_enrollment(short)
        assert str(caught.value) == "The password needs at least 12 characters."
    # Characters are counted after NFC: a letter typed as a letter and an accent is one.
    assert len(accent * 11) == 22 and len(unicodedata.normalize("NFC", accent * 11)) == 11
    for fine in ("EXAMPLEshrt1", accent * 12, "x" * 1024, " " * 12, PASSWORD):
        assert checker.begin_enrollment(fine).password_hash.startswith("$argon2id$")
    assert len(accent * 1024) == 2048
    assert checker.begin_enrollment(accent * 1024).totp_secret
    with pytest.raises(auth.PasswordTooLong) as caught:
        checker.begin_enrollment("x" * 1025)
    assert str(caught.value) == "The password is longer than 1024 characters."
    for odd in (None, 12345678901234, PASSWORD.encode(), ["EXAMPLE typed"], "EXAMPLE typed \ud800"):
        with pytest.raises(auth.PasswordNotText) as caught:
            checker.begin_enrollment(odd)
        assert str(caught.value) == "The password holds characters that cannot be used."
    for error in (auth.PasswordTooShort, auth.PasswordTooLong, auth.PasswordNotText,
                  auth.PasswordIsPlaceholder):
        assert issubclass(error, auth.PasswordError)
    assert spy.hashed == 6, "a refused password was hashed"
    assert names(data) == [], "enrollment wrote to the data directory before a code was confirmed"


def test_placeholder_passwords_are_refused(data):
    """The rule of images/init's lib/secret (open call 15a): a password equal to a line
    of placeholders.txt, ignoring case and surrounding blanks, is refused; blank and #
    lines of the list are not placeholders."""
    lines = PLACEHOLDERS_FILE.read_text().splitlines()
    assert "changeme-governance-key" in lines and "codehardener_dev" in lines
    checker = Auth(data, placeholders=lines, hasher=SpyHasher())
    for known in ("changeme-governance-key", "ChangeMe-Governance-Key", "CODEHARDENER_DEV",
                  "  changeme-webhook-key  ", "\tdev-secret-change-in-production\r\n",
                  "Bpm-Dev-Local-Key-Change-Me"):
        with pytest.raises(auth.PasswordIsPlaceholder) as caught:
            checker.begin_enrollment(known)
        assert str(caught.value) == "That password is a known default. Choose another."
    # Short placeholders are refused for their length, as the form says first.
    for short in ("changeme", "ChangeMe", " password ", "admin"):
        with pytest.raises(auth.PasswordTooShort):
            checker.begin_enrollment(short)
    # Close to a placeholder is not a placeholder; neither is a comment line of the list.
    comment = next(line for line in lines if line.startswith("#") and len(line) >= 12)
    for fine in ("changeme-governance-key2", "changeme governance key", comment, comment.lower()):
        assert checker.begin_enrollment(fine).totp_secret
    # List lines are trimmed and compared without case, CRLF files included.
    own = Auth(data, placeholders=["  Correct Horse Battery \r\n", "", "   ", "# EXAMPLE comment",
                                   "ÉXAMPLE-DÉFAUT-12"], hasher=SpyHasher())
    for known in ("correct horse battery", "CORRECT HORSE BATTERY", " Correct Horse Battery ",
                  "éxample-défaut-12", "ÉXAMPLE-DÉFAUT-12"):
        with pytest.raises(auth.PasswordIsPlaceholder):
            own.begin_enrollment(known)
    # A list line and a password that spell an accent differently are still equal.
    spelled = Auth(data, placeholders=["café-default-EXAMPLE"], hasher=SpyHasher())
    for known in ("café-default-example", "café-default-example"):
        with pytest.raises(auth.PasswordIsPlaceholder):
            spelled.begin_enrollment(known)
    assert own.begin_enrollment("# EXAMPLE comment").totp_secret
    assert own.begin_enrollment(" " * 12).totp_secret  # a blank list line refuses nothing
    # No list, no placeholder rule: the default refuses nothing.
    assert Auth(data, hasher=SpyHasher()).begin_enrollment("changeme-governance-key").totp_secret


def test_enrollment_confirms_a_code_before_anything_is_stored(data):
    spy = SpyHasher()
    setup = Auth(data, hasher=spy)
    spy.hashed = 0
    enrollment = setup.begin_enrollment(PASSWORD)
    assert spy.hashed == 1 and names(data) == []
    assert re.fullmatch(r"[A-Z2-7]{32}", enrollment.totp_secret)
    assert enrollment.uri == totp.uri(enrollment.totp_secret)
    assert setup.begin_enrollment(PASSWORD).totp_secret != enrollment.totp_secret
    assert setup.begin_enrollment(PASSWORD).password_hash != enrollment.password_hash  # salted
    shown = repr(enrollment) + str(enrollment)
    assert enrollment.totp_secret not in shown and enrollment.password_hash not in shown
    # A wrong code stores nothing, however often.
    for wrong in ("", "000000x", totp.code(enrollment.totp_secret, STEP + 5), None):
        with pytest.raises(auth.WrongCode) as caught:
            setup.finish_enrollment(enrollment, wrong, NOW)
        assert str(caught.value) == ("That code is not right. Check the time on your phone "
                                     "and try again.")
    assert names(data) == []
    # The right code publishes the record and uses the code up.
    good = totp.code(enrollment.totp_secret, STEP + 1)
    record = setup.finish_enrollment(enrollment, f"{good[:3]} {good[3:]}", NOW)
    assert names(data) == ["admin.json", "totp-last-step"]
    assert data.read_admin() == record
    assert mode_of(Path(data.root) / "admin.json") == 0o400
    assert (record.password_hash, record.totp_secret) == (enrollment.password_hash,
                                                          enrollment.totp_secret)
    assert re.fullmatch(r"[A-Za-z0-9_-]{22}", record.admin_id)
    assert record.created == STAMP
    assert data.read("totp-last-step") == f"{STEP + 1}\n".encode()
    assert setup.verify(PASSWORD, good, NOW) is False, "the setup code signed in a second time"
    assert setup.verify(PASSWORD, totp.code(record.totp_secret, STEP + 2), NOW + 30) is True
    # A second setup, by this or another browser, changes nothing.
    before = (Path(data.root) / "admin.json").read_bytes()
    other = setup.begin_enrollment(WRONG_PASSWORD)
    with pytest.raises(AlreadySetUp):
        setup.finish_enrollment(other, totp.code(other.totp_secret, STEP + 3), NOW + 60)
    with pytest.raises(AlreadySetUp):
        setup.finish_enrollment(enrollment, totp.code(enrollment.totp_secret, STEP + 3), NOW + 60)
    assert (Path(data.root) / "admin.json").read_bytes() == before
    assert data.read("totp-last-step") == f"{STEP + 2}\n".encode(), "the loser moved the step"
    assert setup.verify(WRONG_PASSWORD, totp.code(other.totp_secret, STEP + 3), NOW + 60) is False
    assert Auth(data, hasher=spy).begin_enrollment(PASSWORD).totp_secret  # still nothing on disk
    assert names(data) == ["admin.json", "totp-last-step"]


def test_admin_ids_differ_between_setups(tmp_path):
    ids = set()
    for n in range(3):
        root = tmp_path / f"install{n}"
        root.mkdir(mode=0o700)
        ids.add(Stack(Store(root)).record.admin_id)
    assert len(ids) == 3


def test_login_requires_totp(stack):
    check = stack.auth.verify
    # The right password without the right code.
    for code in ("", "000000", stack.code(offset=5), stack.code(offset=-5), stack.code()[:5],
                 PASSWORD, None):
        assert check(PASSWORD, code, NOW) is False, repr(code)
    # The right code without the right password.
    for password in (WRONG_PASSWORD, "", PASSWORD + " ", PASSWORD.upper(), PASSWORD[:-1],
                     stack.code(), "x" * 5000, None):
        assert check(password, stack.code(), NOW) is False, repr(password)[:40]
    assert check(WRONG_PASSWORD, "000000", NOW) is False
    # None of those used the code up; both together sign in, once.
    assert stack.store.read("totp-last-step") == f"{STEP - 4}\n".encode()
    assert check(PASSWORD, stack.code(), NOW) is True
    assert check(PASSWORD, stack.code(), NOW) is False
    assert check(PASSWORD, stack.code(offset=1), NOW) is True

    # The same through sign_in, the order a route follows.
    assert stack.sign_in(PASSWORD, "000000", NOW + 120).ok is False
    assert stack.sign_in(WRONG_PASSWORD, stack.code(NOW + 120), NOW + 120).ok is False
    assert stack.sign_in(PASSWORD, "", NOW + 120).ok is False
    result = stack.sign_in(PASSWORD, stack.code(NOW + 120), NOW + 120)
    assert result.ok is True and result.retry_after == 0


def test_password_typed_with_composed_or_separate_accents_is_one_password(data):
    spy = SpyHasher()
    setup = Auth(data, hasher=spy)
    typed = "mot de passe été EXAMPLE"
    enrollment = setup.begin_enrollment(unicodedata.normalize("NFD", typed))
    setup.finish_enrollment(enrollment, totp.code(enrollment.totp_secret, STEP), NOW)
    for n, form in enumerate(("NFC", "NFD"), start=1):
        code = totp.code(enrollment.totp_secret, STEP + n)
        assert setup.verify(unicodedata.normalize(form, typed), code, NOW + 30 * n) is True, form
    assert setup.verify(typed.replace("é", "e"), totp.code(enrollment.totp_secret, STEP + 3),
                        NOW + 90) is False


def test_verify_runs_both_checks(stack, monkeypatch):
    matched = []
    real_match = totp.match
    monkeypatch.setattr(auth.totp, "match",
                        lambda secret, code, now: (matched.append(secret),
                                                   real_match(secret, code, now))[1])
    reads = []
    real_last = totp.last_step
    monkeypatch.setattr(auth.totp, "last_step",
                        lambda store: (reads.append(1), real_last(store))[1])
    spy = stack.hasher

    def counts(password, code, now=NOW) -> tuple[bool, int, int]:
        spy.verified.clear()
        matched.clear()
        reads.clear()
        answer = stack.auth.verify(password, code, now)
        return answer, len(spy.verified), len(matched)

    shapes = {
        "wrong password, right code": (WRONG_PASSWORD, stack.code()),
        "right password, wrong code": (PASSWORD, "000000"),
        "right password, empty code": (PASSWORD, ""),
        "right password, malformed code": (PASSWORD, "12345a"),
        "right password, no code": (PASSWORD, None),
        "both wrong": (WRONG_PASSWORD, "000000"),
        "empty password": ("", stack.code()),
        "no password": (None, stack.code()),
        "password too long": ("x" * 1025, stack.code()),
        "password that is not text": ("EXAMPLE typed \ud800", stack.code()),
        "everything empty": ("", ""),
    }
    for shape, (password, code) in shapes.items():
        assert counts(password, code) == (False, 1, 1), shape
        # Against the real record each time, not a shortcut.
        assert spy.verified == [stack.record.password_hash], shape
        assert matched == [stack.secret], shape
        # The used-step file is read every time as well, and never written.
        assert reads == [1], shape
        assert stack.store.read("totp-last-step") == f"{STEP - 4}\n".encode(), shape
    # The right pair, and then the same pair again (the code is used up): both checks ran.
    assert counts(PASSWORD, stack.code()) == (True, 1, 1)
    assert counts(PASSWORD, stack.code()) == (False, 1, 1)
    assert reads == [1]
    assert counts(WRONG_PASSWORD, stack.code()) == (False, 1, 1)  # a used code, a wrong password
    assert reads == [1]
    # The step could not be recorded (disk full): refused, after both checks.
    full = Auth(BrokenStore(stack.store.root), hasher=spy)
    spy.verified.clear()
    matched.clear()
    assert full.verify(PASSWORD, stack.code(offset=1), NOW) is False
    assert (len(spy.verified), len(matched)) == (1, 1)


def test_verify_spends_a_hash_when_there_is_no_admin(data, monkeypatch):
    matched = []
    real_match = totp.match
    monkeypatch.setattr(auth.totp, "match",
                        lambda secret, code, now: (matched.append(secret),
                                                   real_match(secret, code, now))[1])
    spy = SpyHasher()
    nobody = Auth(data, hasher=spy)
    assert spy.hashed == 1, "the stand-in hash is made once, at start"
    for password, code in ((PASSWORD, "000000"), ("", ""), (None, None), ("x" * 5000, "123456")):
        spy.verified.clear()
        matched.clear()
        assert nobody.verify(password, code, NOW) is False
        assert len(spy.verified) == 1 and len(matched) == 1
        assert spy.verified[0].startswith("$argon2id$")
    assert spy.hashed == 1 and names(data) == []
    # A record that is there but cannot be read: the same, and never a sign-in.
    working = Stack(data)
    code = working.code()
    os.chmod(Path(data.root) / "admin.json", 0o644)
    with pytest.raises(CorruptRecord):
        data.read_admin()
    working.hasher.verified.clear()
    matched.clear()
    assert working.auth.verify(PASSWORD, code, NOW) is False
    assert len(working.hasher.verified) == 1 and len(matched) == 1
    assert working.hasher.verified[0] != working.record.password_hash
    os.chmod(Path(data.root) / "admin.json", 0o400)
    assert working.auth.verify(PASSWORD, code, NOW) is True


def test_argon2_errors_are_not_passed_on(data):
    """A library error may quote its input; what leaves auth.py is a fixed sentence."""
    class Failing(SpyHasher):
        fail_hash = False
        error = None

        def hash(self, password):
            if self.fail_hash:
                raise HashingError(f"cannot hash {password}")
            return super().hash(password)

        def verify(self, hash, password):
            self.verified.append(hash)
            raise self.error(f"cannot verify {password} against {hash}")

    failing = Failing()
    broken = Auth(data, hasher=failing)
    failing.fail_hash = True
    with pytest.raises(auth.HashFailed) as caught:
        broken.begin_enrollment(PASSWORD)
    assert str(caught.value) == "the password could not be hashed"
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
    for error in (VerificationError, InvalidHashError, ValueError):
        failing.error = error
        failing.verified.clear()
        assert broken.verify(PASSWORD, "000000", NOW) is False
        assert len(failing.verified) == 1


def test_one_hash_at_a_time(data):
    """Spec 2.3: parallel sign-ins must not use more than one 64 MiB hash at once."""
    slow = SpyHasher(delay=0.02)
    busy = Auth(data, hasher=slow)
    enrollment = busy.begin_enrollment(PASSWORD)
    busy.finish_enrollment(enrollment, totp.code(enrollment.totp_secret, STEP), NOW)
    calls = [lambda: busy.verify(WRONG_PASSWORD, "000000", NOW),
             lambda: busy.begin_enrollment(PASSWORD),
             lambda: busy.verify(PASSWORD, "000000", NOW)] * 3
    threads = [threading.Thread(target=call) for call in calls]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert len(slow.verified) == 6 and slow.hashed == 5
    assert slow.most_at_once == 1


def test_rate_limit_after_5_failures(stack):
    spy = stack.hasher
    for n in range(5):
        result = stack.sign_in(WRONG_PASSWORD, stack.code(), NOW + n)
        assert (result.ok, result.retry_after) == (False, 0), n
    assert len(spy.verified) == 5
    # The sixth attempt, with the right password and code: refused without a hash, and
    # the code is not used up.
    spy.verified.clear()
    result = stack.sign_in(PASSWORD, stack.code(NOW + 5), NOW + 5)
    assert (result.ok, result.retry_after) == (False, 895)
    assert spy.verified == [] and spy.hashed == 0
    assert stack.store.read("totp-last-step") == f"{STEP - 4}\n".encode()
    # The counter is on disk: a restarted app (new objects, same directory) is locked too.
    restarted = Stack(Store(stack.store.root), set_up=False)
    restarted.secret = stack.secret
    result = restarted.sign_in(PASSWORD, restarted.code(NOW + 60), NOW + 60)
    assert (result.ok, result.retry_after) == (False, 840)
    assert restarted.hasher.verified == []
    assert stack.sign_in(PASSWORD, stack.code(NOW + 899), NOW + 899).retry_after == 1
    # Another address is not locked.
    assert stack.sign_in(WRONG_PASSWORD, "000000", NOW + 60, ip="172.18.0.9").retry_after == 0
    # It lifts when the oldest of the five is 15 minutes old; a success clears the address.
    result = stack.sign_in(PASSWORD, stack.code(NOW + 900), NOW + 900)
    assert (result.ok, result.retry_after) == (True, 0)
    assert IP not in failures_file(stack.store)
    for n in range(4):
        assert stack.sign_in(WRONG_PASSWORD, "000000", NOW + 901 + n).retry_after == 0
    assert stack.limiter.locked(IP, NOW + 905) == 0, "failures from before the success counted"
    # Every attempt left its line; the locked ones say so.
    lines = [line.split(" ", 2)[2] for line in log_lines(stack.store)]
    assert lines == ([f"login-failed reason=credentials ip={IP}\n"] * 5
                     + [f"login-failed reason=rate-limited ip={IP}\n"] * 3
                     + ["login-failed reason=credentials ip=172.18.0.9\n"]
                     + [f"login-ok ip={IP}\n"]
                     + [f"login-failed reason=credentials ip={IP}\n"] * 4)


def test_audit_line_never_holds_secret_text(data, capsys):
    stack = Stack(data, set_up=False)
    seen: list[str] = []  # every message an error carried

    def refused(error, call):
        with pytest.raises(error) as caught:
            call()
        seen.append(str(caught.value) + repr(caught.value))

    refused(auth.PasswordTooShort, lambda: stack.auth.begin_enrollment(PASSWORD[:11]))
    refused(auth.PasswordTooLong, lambda: stack.auth.begin_enrollment(PASSWORD * 60))
    listed = Auth(data, placeholders=[PASSWORD], hasher=stack.hasher)
    refused(auth.PasswordIsPlaceholder, lambda: listed.begin_enrollment(PASSWORD))
    enrollment = stack.auth.begin_enrollment(PASSWORD)
    stack.secret = enrollment.totp_secret
    wrong_code = stack.code(offset=7)
    refused(auth.WrongCode, lambda: stack.auth.finish_enrollment(enrollment, wrong_code, NOW))
    setup_code = stack.code()
    record = stack.auth.finish_enrollment(enrollment, setup_code, NOW)
    stack.log.write("setup-complete", IP, NOW)
    refused(AlreadySetUp, lambda: stack.auth.finish_enrollment(enrollment, setup_code, NOW))
    stack.log.write("setup-refused reason=already-done", IP, NOW)
    # Sign-ins of every outcome; then a client that sends secrets where an address goes.
    used = {setup_code, wrong_code}
    for n, (password, code) in enumerate([
            (WRONG_PASSWORD, stack.code(NOW + 30)), (PASSWORD, wrong_code),
            (PASSWORD, stack.code(NOW + 90)), (WRONG_PASSWORD, "000000")] + [
            (WRONG_PASSWORD, stack.code(NOW + 150))] * 5 + [(PASSWORD, stack.code(NOW + 180))]):
        stack.sign_in(password, code, NOW + 30 + 30 * n)
        used.add(code)
    used.discard("000000")  # not a code of this key, and no secret
    for smuggled in (PASSWORD, record.password_hash, record.totp_secret, setup_code,
                     f"fe80::1%{PASSWORD}", f"::1%{setup_code}"):
        stack.sign_in(WRONG_PASSWORD, "000000", NOW + 400, ip=smuggled)
        refused(ValueError, lambda: stack.log.write(smuggled, IP, NOW))
        refused(ValueError, lambda: stack.log.write(f"login-ok {smuggled}", IP, NOW))
    out = capsys.readouterr()
    logged = "".join(log_lines(data)) + out.out + out.err + "".join(seen)
    events = {line.split(" ", 2)[2].rsplit(" ip=", 1)[0] for line in log_lines(data)}
    assert events == {"setup-complete", "setup-refused reason=already-done", "login-ok",
                      "login-failed reason=credentials", "login-failed reason=rate-limited"}
    assert "ip=invalid\n" in logged and out.out == "".join(log_lines(data))
    salt, digest = record.password_hash.split("$")[4:]
    secret_text = [PASSWORD, WRONG_PASSWORD, PASSWORD[:11], record.password_hash, salt, digest,
                   record.totp_secret, enrollment.uri]
    for text in secret_text + sorted(used):
        assert text and text not in logged, f"a secret of {len(text)} characters was logged"
    for line in log_lines(data):
        assert LINE.fullmatch(line), line
    # Nor do the small files beside the record hold any of it.
    assert names(data) == ["admin.json", "audit.log", "login-failures.json", "totp-last-step"]
    for name in ("login-failures.json", "totp-last-step"):
        content = (Path(data.root) / name).read_text()
        for text in secret_text:
            assert text not in content, name
    assert repr(record).count(record.admin_id) == 1
    assert record.password_hash not in repr(record) + repr(enrollment)
    assert record.totp_secret not in repr(record) + repr(enrollment)


def test_a_step_is_used_up_for_one_admin_record_only(data, tmp_path):
    """Audit of the sign-in code, Medium. The check names the admin it verified
    (verify_admin, and sign_in's result), and the step is written only while the record
    with that id is the one in the directory: the record is read again under the lock that
    writes the step. Another id, no record or a record that cannot be read writes nothing."""
    stack = Stack(data)
    mine = stack.record.admin_id
    before = f"{STEP - 4}\n".encode()
    assert totp.commit(data, STEP, "EXAMPLE-admin-id-22chr") is False
    assert data.read("totp-last-step") == before
    os.chmod(Path(data.root) / "admin.json", 0o644)  # refused by the reader
    assert totp.commit(data, STEP, mine) is False
    os.chmod(Path(data.root) / "admin.json", 0o400)
    assert data.read("totp-last-step") == before
    assert totp.commit(data, STEP - 4, mine) is False  # a used step, as before
    assert totp.commit(data, STEP - 3, mine) is True
    assert data.read("totp-last-step") == f"{STEP - 3}\n".encode()
    empty = tmp_path / "empty"
    empty.mkdir(mode=0o700)
    assert totp.commit(Store(empty), STEP, mine) is False
    assert os.listdir(empty) == []

    assert stack.auth.verify_admin(WRONG_PASSWORD, stack.code(), NOW) is None
    assert stack.auth.verify_admin(PASSWORD, stack.code(), NOW) == mine
    assert stack.auth.verify_admin(PASSWORD, stack.code(), NOW) is None  # the code is used
    result = stack.sign_in(PASSWORD, stack.code(NOW + 30), NOW + 30)
    assert (result.ok, result.admin_id, result.retry_after) == (True, mine, 0)
    failed = stack.sign_in(WRONG_PASSWORD, stack.code(NOW + 60), NOW + 60)
    assert (failed.ok, failed.admin_id) == (False, None)
