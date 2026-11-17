"""Offline tests for the home app's sign-in core (Milestone 3 spec, slice S2).

The modules under test are library code, not yet wired to a route: the data directory
(store.py) first, then the modules built on it. Every clock is an argument, so nothing here
patches time. No test needs a stack; tests/container pins the same rules through the pages
in a later slice.
"""

from __future__ import annotations

import json
import os
import re
import stat
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "home"))

from bphome import store as store_module  # noqa: E402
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
